# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
FastAPI server for the Noust web panel.

Everything security relevant that is not per-endpoint lives here: the
connection middleware (client identification, IP whitelist, HTTPS enforcement,
rate limiting, lockout, WebSocket authentication and Origin checking, response
hardening headers and the audit trail for mutations) and the startup checks
that refuse to run an unsafe configuration.

**Why a raw ASGI middleware and not ``BaseHTTPMiddleware``.** Starlette's
HTTP middleware is only invoked for ``scope["type"] == "http"``. The panel also
serves ``/ws/*``, which streams the root journal and the machine's metrics, so
with an HTTP-only middleware the entire WebSocket surface was outside the IP
whitelist, outside the HTTPS requirement, outside the rate limiter and outside
the lockout. :class:`SecurityMiddleware` speaks ASGI directly, so ``http`` and
``websocket`` connections go through exactly the same checks, and the
WebSocket handshake is authenticated centrally instead of once per handler.

**The console is a static client.** The server renders no pages: it serves
the committed Vite build of ``panel/`` from ``static/`` - hashed chunks under
``/assets`` and ``index.html`` for every other GET outside the machine paths -
and everything the console shows comes from the JSON API, the ``/events``
stream and the two WebSockets, the same surface a script uses.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import ipaddress
import logging
import re
import signal
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from noust.core import deploy_events
from noust.core.audit import bind as bind_audit_context
from noust.core.audit import failclosed
from noust.core.audit.context import request_correlation_id
from noust.core.central_settings import from_the_console
from noust.core.config import Config
from noust.core.deploy_events import DeployEvent, DeployEventKind
from noust.core.exceptions import FleetUnavailableError, SecurityError
from noust.core.net import host_addresses, is_loopback_host, local_address, loopback_access_lines
from noust.core.notifications.composers import (
    compose_backup_failed,
    compose_deploy,
    compose_restore,
)
from noust.core.notifications.context import NotificationContext
from noust.core.notifications.model import Notification
from noust.core.notifier import fresh_config, notify_in_background
from noust.core.sign_in_image import APPEARANCE_PATH, IMAGE_PATH
from noust.core.tls_policy import TLS12_CIPHERS, harden_server_context
from noust.managers.backup_failures import record_failure
from noust.managers.database.backup_notifications import database_job_notification, database_subject
from noust.managers.database.uploads import MAX_CHUNK_BYTES
from noust.validators.sign_in_image import MAX_UPLOAD_CHARS as SIGN_IN_IMAGE_UPLOAD_CHARS
from noust.web.auth import (
    CSRF_HEADER_NAMES,
    SAFE_METHODS,
    SESSION_COOKIE_NAME,
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_RATE_LIMITED,
    WS_CLOSE_UNAUTHORIZED,
    AuditLogger,
    BruteForceProtection,
    ConnectionLimiter,
    FleetCredentialRefused,
    RateLimiter,
    SecurityConfig,
    TokenManager,
    actor_label,
    authenticate_connection,
    bearer_token,
    carries_credentials,
    credential_key,
    ensure_fleet_handshake_allowed,
    get_audit_logger,
    get_client_ip,
    get_security_config,
    ip_matches,
    is_allowed_origin,
    is_secure_request,
    limiter_key,
    open_credential_ledger,
    rate_limit_identity,
    set_audit_logger,
    set_brute_force_protection,
    set_security_config,
    set_token_manager,
    settle_credential_failures,
    shared_address,
)
from noust.web.auth.constants import HOOKS_PATH_PREFIX
from noust.web.config_watch import ConfigWatchMiddleware
from noust.web.console_hsts import header_for_connection
from noust.web.events import (
    AppStatePublisher,
    announce_app_mutation,
    begin_shutdown,
    shutting_down,
)
from noust.web.permissions.enforce import PermissionDenied, check_permission
from noust.web.permissions.websockets import websocket_permissions
from noust.web.versioning import API_VERSION, API_VERSION_HEADER, ApiVersionMiddleware

logger = logging.getLogger(__name__)

#: Where a dump is uploaded in chunks (``PUT .../uploads/{id}``), which may carry
#: one chunk (:data:`~noust.managers.database.uploads.MAX_CHUNK_BYTES`) where every
#: other API request carries at most the panel's ``max_body_bytes``.
IMPORT_UPLOAD_PATH_PREFIX = "/api/databases/imports/uploads/"

#: The picture of the sign-in screen is set with a JSON body that carries it as base64, so this route
#: alone may be as large as a file of the limit makes it (the digits of it, plus the other fields).
SIGN_IN_IMAGE_BODY_BYTES = SIGN_IN_IMAGE_UPLOAD_CHARS + 16 * 1024

#: Prefix of the anonymous rate key forge deliveries are counted under, in
#: front of the client address: a budget apart from the console's own.
HOOKS_RATE_KEY = "hooks|"

#: The server-sent event feed, whose open connections are counted per credential,
#: and the central's relay of a node's feed (``/api/nodes/{node}/events``).
EVENT_STREAM_PATH = "/events"
_NODE_EVENT_STREAM = re.compile(r"/api/nodes/[^/]+/events")


def is_event_stream(path: str) -> bool:
    """
    Tell whether a request path opens an event stream.

    Args:
        path: The request path.

    Returns:
        True for this server's feed and for the relay of a node's.
    """
    return path == EVENT_STREAM_PATH or _NODE_EVENT_STREAM.fullmatch(path) is not None


#: Methods whose body the middleware reads and counts before the app does.
#: Nothing reads a GET's body, so a GET is judged by its declared length only.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: The console's committed Vite build: ``index.html``, the files Vite copies
#: from ``panel/public`` (the favicon) and ``assets/`` with every hashed chunk.
#: The source lives in ``panel/``; nothing here is written by hand.
STATIC_DIR = Path(__file__).parent / "static"
ASSETS_DIR = STATIC_DIR / "assets"
INDEX_HTML = STATIC_DIR / "index.html"

#: Path prefixes that belong to machines, not to the console: the API, the
#: build's assets, the event stream, the WebSockets, the forge webhooks and the
#: health probe. A GET anywhere else is a console address - a bookmark, a
#: reload on a deep link - and answers with the console's ``index.html`` so the
#: client router can draw it. A miss under one of these answers JSON: a script
#: probing ``/api/nope`` must get an error it can parse, not an HTML page with
#: a 200 that reads as success.
MACHINE_PATH_PREFIXES = ("/api", "/assets", "/events", "/ws", "/hooks", "/health")

#: No inline code, no third-party origins, no framing. The panel drives
#: systemd as root, so an injected script is a root shell, and an injected
#: style can exfiltrate what is on screen through attribute selectors.
#:
#: The console is what makes the strict form possible. The Jinja panel needed
#: ``style-src 'unsafe-inline'`` because xterm built its terminal out of inline
#: styles and htmx set them for its indicators; the React console applies
#: styles through the CSSOM, which a policy does not block, Base UI runs with
#: ``disableStyleElements``, and the log viewer is plain spans. The E2E suite
#: (``panel/e2e``) fails on any ``securitypolicyviolation`` in a real browser,
#: which is the only place a policy is enforced at all.
#:
#: ``connect-src 'self'`` covers the WebSockets too: CSP Level 3 matches
#: ``ws:``/``wss:`` on the page's own host against ``'self'``, so the old
#: ``ws: wss:`` - any host at all - is gone.
#:
#: ``require-trusted-types-for 'script'`` closes the DOM sinks: no string
#: reaches ``innerHTML``, ``eval`` or a script URL, so an XSS that got a string
#: into the page still cannot turn it into markup or code. It is on because the
#: whole E2E suite runs clean with it - React, TanStack and Base UI write the
#: DOM through properties - and a dependency that starts needing a sink fails
#: that suite with the violation and the file that caused it.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    # github.com for one form only: creating this server's GitHub App posts
    # its manifest there (GitHub's manifest flow has no API alternative).
    "form-action 'self' https://github.com; "
    "object-src 'none'; "
    "require-trusted-types-for 'script'"
)

#: Browser features the console never uses, switched off for it and for anything
#: it could be made to embed. Not clipboard-write (the copy buttons) or
#: fullscreen, which it does use and which a document has by default.
_DISABLED_FEATURES = (
    "accelerometer",
    "bluetooth",
    "browsing-topics",
    "camera",
    "geolocation",
    "gyroscope",
    "hid",
    "interest-cohort",
    "magnetometer",
    "microphone",
    "midi",
    "payment",
    "serial",
    "usb",
)

#: What the console uses and keeps to itself: the report of a problem asks the browser to
#: share this tab for its picture (``getDisplayMedia``), which the browser decides by
#: ``display-capture``. Closed to everyone, the report's button fails whatever the person
#: chooses; open to the origin alone, no page embedded in the console could ask for it.
_SELF_ONLY_FEATURES = ("display-capture",)

PERMISSIONS_POLICY = ", ".join(
    sorted(
        [f"{feature}=()" for feature in _DISABLED_FEATURES]
        + [f"{feature}=(self)" for feature in _SELF_ONLY_FEATURES]
    )
)

#: The headers every response of the console carries, whatever it answers: a
#: page, the API, an asset, a 404, and a refusal made before routing (a host
#: that is not allowed, a rate limit, a body too large). One list, so the
#: hardening cannot differ between the response that has a route and the one
#: that has not, and so docs/SECURITY-MODEL.md prints exactly what is sent.
#: ``Cache-Control`` depends on the path and ``Strict-Transport-Security`` on the
#: transport and on the name (:mod:`noust.core.hsts`), so they are set beside these in
#: :meth:`SecurityMiddleware._harden_headers`.
HARDENING_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": PERMISSIONS_POLICY,
    # Flash and PDF readers asking for a policy file: none.
    "X-Permitted-Cross-Domain-Policies": "none",
}

#: The build's hashed static assets: Vite names every file
#: ``<name>-<content-hash>.<ext>``, so a stale copy of one is a filename that
#: no longer exists in the manifest rather than an old version of a page
#: quietly served again. Everything else - the SPA shell, the API, the event
#: stream - carries a session or points at the current build, and must be
#: revalidated on every request, or a shared proxy caching one operator's
#: dashboard would hand it to the next visitor on the same connection.
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"

#: What every response gets that is not a hashed asset actually served.
_NO_STORE_CACHE_CONTROL = "no-store"

#: The whole query of a request for the sign-in picture by its digest.
_DIGEST_QUERY = re.compile(r"v=[0-9a-f]{64}")


def _carries_out_a_read(scope: Scope, method: str, path: str) -> bool:
    """
    Say whether a request that changes nothing is a person carrying out what the assistant proposed.

    Args:
        scope: The request, which names the proposal (``X-Noust-Request-Id``).
        method: Its method.
        path: Its path, as the server holds it.

    Returns:
        Whether it names one and is a read that asks somebody outside, the only reads there are to propose.
    """
    identifier = request_correlation_id(scope)
    if not identifier.startswith("ap-"):
        return False
    # Only here: a console with the assistant off loads nothing of it, and a central names its requests.
    from noust.core.assistant.records import is_request_id
    from noust.core.operation_classes import REACHES_OUT
    from noust.web.assistant.routing import route_of_decoded

    if not is_request_id(identifier):
        return False
    return (method, route_of_decoded(method, path)) in REACHES_OUT


def _cache_control_for(path: str, status_code: int = 200, query: str = "") -> str:
    """
    Decide the ``Cache-Control`` an outgoing response carries.

    Args:
        path: The request path.
        status_code: The status being answered. Only a served asset is
            immutable: a 404 for ``/assets/x.js`` cached for a year would
            outlive the deploy that ships the file.
        query: The request's query string. The sign-in picture asked for by its
            digest (``v=<sha256>``) is immutable too: it is public, and the
            same address is always the same bytes, because the route answers
            404 to a digest that is not the current picture's.

    Returns:
        :data:`_IMMUTABLE_CACHE_CONTROL` for a hashed build asset under
        ``/assets/`` that was found, and for the sign-in picture found under
        its own digest; :data:`_NO_STORE_CACHE_CONTROL` for everything else.
    """
    if path.startswith("/assets/") and status_code in (200, 304):
        return _IMMUTABLE_CACHE_CONTROL
    if path == IMAGE_PATH and status_code in (200, 304) and _DIGEST_QUERY.fullmatch(query):
        return _IMMUTABLE_CACHE_CONTROL
    return _NO_STORE_CACHE_CONTROL


def is_machine_path(path: str) -> bool:
    """
    Report whether a path belongs to a machine rather than to the console.

    Args:
        path: The request path.

    Returns:
        True for a path equal to or below one of
        :data:`MACHINE_PATH_PREFIXES`, matched by whole segment so that a
        console address such as ``/apis`` is not mistaken for the API.
    """
    return any(path == prefix or path.startswith(prefix + "/") for prefix in MACHINE_PATH_PREFIXES)


def has_dot_segment(path: str) -> bool:
    """
    Report whether a request path has a ``.`` or ``..`` segment.

    No browser or HTTP client sends one: they resolve dot segments before the
    request leaves. A path that still has one was forwarded verbatim by a
    proxy that matched it after normalising - ``/api/x/../../hooks/y`` is
    ``/hooks/y`` to nginx - and the router here, which does not normalise,
    would send it somewhere the proxy never meant to expose. The ASGI path is
    already percent-decoded, so ``%2e%2e`` is caught as ``..`` too.

    Args:
        path: The request path, decoded.

    Returns:
        True when any segment is exactly ``.`` or ``..``.
    """
    return any(segment in (".", "..") for segment in path.split("/"))


def _spends_no_rate_budget(scope: Scope, path: str) -> bool:
    """
    Report whether a request is exempt from the rate limit.

    Loading the console fetches every hashed chunk its router may need - some
    forty files - before the first API call, and a hard reload fetches them
    all again, plus the console's ``index.html`` itself. Counted against the
    anonymous budget, a couple of reloads locked the operator out, and the
    browser showed the raw 429 JSON in place of the console. The chunks are
    public, content-addressed and immutable; the shell is a two kilobyte file
    that names them and carries no data. A flood of either costs nothing the
    limiter protects; everything that reaches a manager, a credential or the
    event stream still counts.

    Args:
        scope: The ASGI connection scope.
        path: The request path.

    Returns:
        True for a GET or HEAD of a build asset under ``/assets/`` or of a
        console address (any path outside :data:`MACHINE_PATH_PREFIXES`,
        which the SPA fallback answers with the shell).
    """
    return (
        scope["type"] == "http"
        and str(scope.get("method", "")).upper() in ("GET", "HEAD")
        and (path.startswith("/assets/") or not is_machine_path(path))
    )


@dataclass(frozen=True)
class RateBucket:
    """
    The budget one request is counted against.

    Attributes:
        limiter: The anonymous limiter (per client IP) or the authenticated
            one (per credential).
        key: The client IP or the credential's name.
    """

    limiter: RateLimiter
    key: str


def rate_bucket(connection: HTTPConnection, client_ip: str, path: str) -> RateBucket:
    """
    Pick the budget a request spends.

    A request with a valid credential is counted per credential, against
    ``rate_limit_authenticated_requests``; anything else per client IP,
    against the strict ``rate_limit_requests``. Two kinds of request are
    counted by address without their credential being looked at, because
    looking would make the limiter a credential oracle or an amplifier:

    - one outside :data:`~noust.web.auth.CREDENTIAL_PATH_PREFIXES` (``/health``,
      the forge webhooks), where no endpoint checks a credential either;
    - one from an address the lockout has refused, which the lockout refuses
      right after.

    A forge delivery is counted in a budget of its own, keyed
    :data:`HOOKS_RATE_KEY` plus the address. Behind ``noust web
    expose-hooks`` every delivery arrives from nginx on 127.0.0.1, the
    address of the operator's SSH tunnel too, so anyone on the internet
    could otherwise spend the tunnel's budget by posting to ``/hooks/``.

    An address over its anonymous budget still has its credential checked:
    a valid one must never be refused for what other clients behind the same
    address did. The check stays bounded, because a wrong credential it
    finds is noted for the lockout by
    :func:`~noust.web.auth.rate_limit_identity`, and a locked-out address is
    not checked at all.

    Args:
        connection: The incoming request or handshake.
        client_ip: The resolved client address.
        path: The request path.

    Returns:
        The bucket to count the request in.
    """
    if path.startswith(HOOKS_PATH_PREFIX):
        return RateBucket(get_rate_limiter(), HOOKS_RATE_KEY + limiter_key(client_ip))
    anonymous = RateBucket(get_rate_limiter(), client_ip)
    if not carries_credentials(path) or get_brute_force().is_locked(client_ip):
        return anonymous
    identity = rate_limit_identity(connection, client_ip)
    if identity is not None:
        return RateBucket(get_authenticated_rate_limiter(), identity)
    return anonymous


#: Endpoints that check a credential carried in the request itself - the
#: master token, a second factor - and count a wrong one against the lockout.
#: A locked-out address is refused them before they run, whatever else it
#: carries: counting guesses without ever refusing the next one is no limit
#: at all. The console signs in through ``/api/auth/login`` like any script
#: does; sudo mode and turning two-factor off ask for a factor again from
#: inside a session. tests/test_web_auth.py holds every path here to a real
#: route, and every handler that calls
#: :func:`~noust.web.auth.record_auth_failure` to a path here.
#:
#: The forge webhook is not here on purpose. Its wrong signatures are
#: counted per application by :func:`get_webhook_failures`, not per address:
#: a forge's deliveries share a few egress addresses, and refusing one of
#: them would refuse every genuine delivery behind it.
AUTH_PATHS = frozenset(
    {
        "/api/auth/login",
        "/api/auth/login/second-factor",
        "/api/auth/elevate",
        "/api/auth/2fa/disable",
        "/api/auth/password",
        "/api/auth/invitations/open",
        "/api/auth/invitations/accept",
        "/api/auth/password-reset/confirm",
        "/api/auth/passkeys/login",
        "/api/auth/passkeys/elevate",
        "/api/auth/oidc/complete",
        "/api/auth/ldap/login",
        "/api/auth/saml/acs",
    }
)

#: The lockout paths that are a navigation, not a POST: the identity provider
#: sends the browser back to ``/api/auth/oidc/callback`` with a GET, and an
#: address locked out is refused that as it is refused every other guess.
#: tests/test_web_auth.py holds each to a real GET route.
AUTH_GET_PATHS = frozenset({"/api/auth/oidc/callback"})

#: The sign-in steps of :data:`AUTH_PATHS`. From an address many people share
#: (loopback behind ``ssh -L``, a trusted proxy's own), the lockout of these
#: is kept per address and name by the handlers themselves
#: (:func:`~noust.web.auth.sign_in_lockout_key`), because only they read the
#: name: refusing the bare address here would refuse every operator on the
#: tunnel for one operator's typos.
SIGN_IN_PATHS = frozenset(
    {"/api/auth/login", "/api/auth/login/second-factor", "/api/auth/ldap/login"}
)

_token_manager: TokenManager | None = None
_rate_limiter: RateLimiter | None = None
_authenticated_rate_limiter: RateLimiter | None = None
_brute_force: BruteForceProtection | None = None
_audit_logger: AuditLogger | None = None
_connection_limiter: ConnectionLimiter | None = None
_stream_limiter: ConnectionLimiter | None = None
_webhook_failures: BruteForceProtection | None = None


def get_token_manager() -> TokenManager:
    """
    Return the token manager, creating it on first use.

    Returns:
        The process-wide token manager.

    Raises:
        SecurityError: When persistent state cannot be initialised.
    """
    global _token_manager
    if _token_manager is None:
        _token_manager = TokenManager(get_security_config())
        set_token_manager(_token_manager)
    return _token_manager


def get_rate_limiter() -> RateLimiter:
    """
    Return the rate limiter, creating it on first use.

    Returns:
        The process-wide rate limiter.
    """
    global _rate_limiter
    if _rate_limiter is None:
        config = get_security_config()
        _rate_limiter = RateLimiter(
            max_requests=config.rate_limit_requests, window=config.rate_limit_window
        )
    return _rate_limiter


def get_authenticated_rate_limiter() -> RateLimiter:
    """
    Return the per-credential rate limiter, creating it on first use.

    Returns:
        The process-wide limiter for requests carrying a valid credential.
    """
    global _authenticated_rate_limiter
    if _authenticated_rate_limiter is None:
        config = get_security_config()
        _authenticated_rate_limiter = RateLimiter(
            max_requests=config.rate_limit_authenticated_requests,
            window=config.rate_limit_window,
        )
    return _authenticated_rate_limiter


def get_brute_force() -> BruteForceProtection:
    """
    Return the lockout tracker, creating it on first use.

    Returns:
        The process-wide brute force protection.
    """
    global _brute_force
    if _brute_force is None:
        config = get_security_config()
        _brute_force = BruteForceProtection(
            max_attempts=config.max_failed_attempts, lockout_duration=config.lockout_duration
        )
        # The counter has to be the same object the credential checks in
        # noust.web.auth reach for, or failures would be split across channels.
        set_brute_force_protection(_brute_force)
    return _brute_force


def get_connection_limiter() -> ConnectionLimiter:
    """
    Return the per-credential WebSocket counter, creating it on first use.

    Returns:
        The process-wide connection limiter.
    """
    global _connection_limiter
    if _connection_limiter is None:
        _connection_limiter = ConnectionLimiter(get_security_config().ws_max_per_credential)
    return _connection_limiter


def get_stream_limiter() -> ConnectionLimiter:
    """
    Return the per-credential event stream counter, creating it on first use.

    Returns:
        The process-wide limiter of ``GET /events``.
    """
    global _stream_limiter
    if _stream_limiter is None:
        _stream_limiter = ConnectionLimiter(get_security_config().event_streams_max_per_credential)
    return _stream_limiter


def get_webhook_failures() -> BruteForceProtection:
    """
    Return the webhook signature failure tracker, keyed by application domain.

    The same lockout mechanics as the address lockout, over a different key
    and with its own thresholds (``webhook_max_failures``,
    ``webhook_lockout_duration``): the hook is refused for one application
    that is being guessed at, while every other application's deliveries,
    from the same forge address, keep arriving.

    Returns:
        The process-wide tracker.
    """
    global _webhook_failures
    if _webhook_failures is None:
        config = get_security_config()
        _webhook_failures = BruteForceProtection(
            max_attempts=config.webhook_max_failures,
            lockout_duration=config.webhook_lockout_duration,
        )
    return _webhook_failures


#: Job types whose terminal state is announced from here, by kind reused from
#: the notifier's deploy vocabulary. A deploy, an update and a rollback are
#: no longer among them: every deployment, from the CLI, a console job or the
#: webhook alike, is recorded by noust.core.deploy_events's
#: DeploymentRecorder and announced by noust.core.deploy_notifications, a
#: default subscriber of that - reporting the same job's outcome again here
#: would say it twice. A backup restore is not a deployment and is not
#: recorded there, so it still reports through its own job's outcome, the
#: same as a failed backup below. Everything else the job manager runs -
#: certificate renewals, service actions, engine installs - has its own
#: reporting surface.
DEPLOY_JOB_TYPES = frozenset({"restore"})

#: Job types that run a deployment the recorder announces - once it opens.
#: One that fails before (the application busy with a CLI deploy, an in-place
#: pull that fails, a pre-flight check that refuses) leaves no history row and
#: no announcement, so its failure is announced from here instead; see
#: :class:`DeploymentWitness`.
RECORDED_JOB_TYPES = frozenset({"deploy", "update", "rollback"})

#: Statuses a job ends in.
_FINISHED_STATUSES = frozenset({"completed", "failed", "cancelled"})

#: Most recently announced job ids remembered by a subscriber. Jobs reach a
#: terminal state exactly once today; the memory is insurance against a
#: subscriber being notified twice for the same finished job ever becoming a
#: duplicate message on someone's phone.
_SEEN_JOBS_LIMIT = 512


def deployment_notification(job: Any) -> Notification | None:
    """
    Translate a job transition into the notification it deserves, or None.

    Args:
        job: The job that changed, as the job manager reports it.

    Returns:
        The notification for a finished backup restore (``restore_success`` or
        ``restore_failed``, its own kinds: a restore is not a deploy), or for a
        failed backup job - or None for everything else: non-terminal
        transitions, cancellations, a deploy or an update (announced by
        noust.core.deploy_notifications instead), and job types with their
        own reporting surface.
    """
    status = str(getattr(job.status, "value", job.status))
    job_type = str(getattr(job.type, "value", job.type))
    domain = job.metadata.get("domain")
    domain_str = str(domain) if domain else None

    restore = job_type in DEPLOY_JOB_TYPES and status in ("completed", "failed")
    backup = job_type == "backup" and status == "failed"
    if not restore and not backup:
        return None

    # The job's own name and description are console text, out of scope for
    # translation: the notification is composed fresh from noust.core.messages,
    # so a Spanish operator reads a Spanish notification even though the job
    # list itself still reads in English. What the tool said (job.error, its
    # own words) reaches the excerpt untouched.
    ctx = NotificationContext.from_config(fresh_config())
    # The notice carries the end of the failure; the whole of it is kept for the
    # command and the link the notice names. A job's own error is the only place
    # the tool's words are, so this is where they are recorded.
    failure_id = None
    if backup:
        engine = job.metadata.get("engine")
        database = job.metadata.get("database")
        subject = (
            database_subject(str(engine), str(database))
            if job.metadata.get("kind") == "database" and engine and database
            else (domain_str or "")
        )
        failure_id = record_failure("backup", subject, job.error)
    if job.metadata.get("kind") == "database":
        # A dump or a restore of a database: the database is the subject, not an
        # application, and its page is the link.
        return database_job_notification(job, ctx, failure_id=failure_id)
    if backup:
        return compose_backup_failed(domain_str, job.error, ctx, failure_id=failure_id)
    backup_id = job.metadata.get("backup_id")
    return compose_restore(
        ok=status == "completed",
        domain=domain_str,
        backup_id=str(backup_id) if backup_id else None,
        error=job.error,
        ctx=ctx,
    )


def _job_type(job: Any) -> str:
    """
    Args:
        job: A job, as the job manager reports it.

    Returns:
        Its type as a plain string.
    """
    return str(getattr(job.type, "value", job.type))


def _job_status(job: Any) -> str:
    """
    Args:
        job: A job, as the job manager reports it.

    Returns:
        Its status as a plain string.
    """
    return str(getattr(job.status, "value", job.status))


class DeploymentWitness:
    """
    Tells whether a console job's deployment was announced by the recorder.

    Subscribed to :mod:`noust.core.deploy_events` for the life of the
    server. The job manager runs one job at a time in this process, and a
    deployment publishes from the thread running it, so an event carrying the
    job's id - or, for a rollback, whose history row carries none, the job's
    domain - while the job runs is that job's deployment.
    """

    def __init__(self) -> None:
        """Start with no job running."""
        self._lock = threading.Lock()
        self._running: dict[str, str | None] = {}
        self._witnessed: set[str] = set()

    def job_changed(self, job: Any) -> None:
        """
        Start following a running job of a recorded type.

        Args:
            job: The job that changed.
        """
        if _job_type(job) not in RECORDED_JOB_TYPES or _job_status(job) != "running":
            return
        domain = job.metadata.get("domain")
        with self._lock:
            self._running[job.id] = str(domain) if domain else None

    def on_deploy_event(self, event: DeployEvent) -> None:
        """
        Note which running job a deployment event belongs to.

        Args:
            event: What the deployment published.
        """
        with self._lock:
            if event.job_id is not None:
                if event.job_id in self._running:
                    self._witnessed.add(event.job_id)
                return
            for job_id, domain in self._running.items():
                if domain == event.domain:
                    self._witnessed.add(job_id)

    def announced(self, job: Any) -> bool:
        """
        Stop following a finished job, telling whether its deployment was announced.

        Args:
            job: The finished job.

        Returns:
            True when a deployment event was published while it ran.
        """
        with self._lock:
            self._running.pop(job.id, None)
            if job.id in self._witnessed:
                self._witnessed.discard(job.id)
                return True
            return False

    def tracked(self) -> int:
        """
        Returns:
            How many jobs are remembered, running or witnessed.
        """
        with self._lock:
            return len(self._running) + len(self._witnessed)


class JobNotificationSubscriber:
    """
    Publishes finished jobs to the notifier, once each.

    Registered with the job manager's ``subscribe_all`` for the life of the
    server, next to the metrics collector in :func:`lifespan`: a process-wide
    side effect belongs to the process's own lifetime, and the test suite
    builds the application without running it.
    """

    def __init__(self, deliver: Any = None, witness: DeploymentWitness | None = None) -> None:
        """
        Args:
            deliver: Replacement for
                :func:`~noust.core.notifier.notify_in_background`, the one
                in-order notification worker deploy notifications use too.
                Tests inject a capture so nothing runs a worker or reads config.
            witness: What tells a deployment job the recorder announced from
                one it never reached; None announces no deployment job.
        """
        self._deliver = deliver or notify_in_background
        self._witness = witness
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def _unrecorded_failure(self, job: Any) -> Notification | None:
        """
        Announce a deployment job that failed before the recorder opened.

        Args:
            job: The job that changed.

        Returns:
            ``deploy_failed`` with the job's own error for such a job, None
            for every other transition.
        """
        if self._witness is None or _job_type(job) not in RECORDED_JOB_TYPES:
            return None
        status = _job_status(job)
        if status not in _FINISHED_STATUSES:
            self._witness.job_changed(job)
            return None
        if self._witness.announced(job) or status != "failed":
            return None
        domain = job.metadata.get("domain")
        # The same notification noust.core.deploy_notifications gives a
        # recorded deploy failure - this is the same event, just from a run
        # the recorder never opened for - so it is composed by the same
        # composer, from an event carrying only what the job knows. The job's
        # error is the tool's own words, never paraphrased.
        event = DeployEvent(
            kind=DeployEventKind.FAILED,
            domain=str(domain) if domain else "",
            operation=_job_type(job),
            error=job.error or "",
            job_id=getattr(job, "id", None),
        )
        return compose_deploy(event, NotificationContext.from_config(fresh_config()))

    def __call__(self, job: Any) -> None:
        """
        Receive one job transition from the job manager.

        Args:
            job: The job that changed.
        """
        with self._lock:
            if job.id in self._seen:
                return
        event = deployment_notification(job) or self._unrecorded_failure(job)
        if event is None:
            return
        with self._lock:
            if job.id in self._seen:
                return
            self._seen[job.id] = None
            while len(self._seen) > _SEEN_JOBS_LIMIT:
                self._seen.popitem(last=False)
        self._deliver(event)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Purge stale persistent state around the server's lifetime.

    The metrics collector is started and stopped here too: it is a daemon
    thread owned by the web process, so its lifetime is the server's and
    nothing else's. Note that the test suite builds the application without
    running this, which is what keeps the sampling thread out of every test
    that is not about it.

    The deploy notification subscriber and the ``app`` event publisher are
    attached here for the same reason: subscribing is a process-wide side
    effect on the job manager singleton,
    and doing it in ``create_app`` would stack one subscriber per application
    a test builds.

    Args:
        app: The application being started.
    """
    from noust.deployers.inspect import remove_stale_checkouts
    from noust.web.jobs import get_job_manager
    from noust.web.metrics_collector import start_metrics_collector, stop_metrics_collector

    manager = get_token_manager()
    manager.purge_expired_sessions()
    # ENS G22: accounts' TOTP secrets an earlier build stored in clear.
    from noust.core.accounts.manager import seal_totp_secrets_at_start

    await asyncio.to_thread(seal_totp_secrets_at_start)
    # H-14: the credentials of backup destinations made before they were encrypted.
    from noust.managers.backup_destinations import protect_credentials_at_start

    await asyncio.to_thread(protect_credentials_at_start)
    # K-12: the secrets of the notification channels an earlier build stored as text.
    from noust.core.channel_secrets import protect_at_start as protect_channel_secrets

    await asyncio.to_thread(protect_channel_secrets)
    # What a console killed mid-inspection could not remove itself.
    remove_stale_checkouts()
    jobs = get_job_manager()
    witness = DeploymentWitness()
    stop_witnessing = deploy_events.subscribe(witness.on_deploy_event)
    notify_jobs = JobNotificationSubscriber(witness=witness)
    jobs.subscribe_all(notify_jobs)
    # One publisher per process, not per open stream: it reads the
    # application's state once per change and the event hub fans it out.
    app_states = AppStatePublisher()
    jobs.subscribe_all(app_states)
    # A job that ends changes what the Overview shows: its cached answer goes.
    # Imported here: the API package imports this module.
    from noust.web.api.overview import invalidate_after_job

    jobs.subscribe_all(invalidate_after_job)
    # Audit housekeeping (shipping, checkpoints, retention) and the host
    # action ledger live as long as the console does.
    from noust.core.audit.worker import start_worker as start_audit_worker
    from noust.core.audit.worker import stop_worker as stop_audit_worker

    start_audit_worker()
    start_metrics_collector()
    # The fleet's reachability, while a console has the event stream open; the
    # monitor daemon probes instead whenever it runs (noust.fleet.probe).
    from noust.fleet.probe import start_probe
    from noust.fleet.tunnels import sweep_stale_tunnels
    from noust.web.events import hub as event_hub

    # A console that died without closing its tunnels left ssh processes
    # holding ports; they go before this one opens any.
    await asyncio.to_thread(sweep_stale_tunnels)
    fleet_probe = start_probe(daemon=False, active=lambda: event_hub.listening)
    # The servers that came back, or joined, get the fleet's settings: whichever process saw them
    # leaves a note in the store and this is the one that acts on it (item 90).
    from noust.web.fleet_settings_actions import start_watcher

    settings_watcher = start_watcher()
    # The access to clone with that the servers hold, the events of their repositories and the
    # status of what they deploy are the central's to keep while the console runs (item 90, D6).
    from noust.fleet.collect.worker import start_worker as start_collecting
    from noust.fleet.collect.worker import stop_worker as stop_collecting
    from noust.fleet.sources.worker import start_worker, stop_worker

    start_worker()
    # The copies of the servers the central collects, a minute behind each one a server finishes.
    start_collecting()
    # The Compose stacks that were there before the update, brought under the check of their start
    # (record first, then the unit): the console writes units, the monitor must not.
    from noust.web.compose_gate_worker import start_worker as start_compose_gate
    from noust.web.compose_gate_worker import stop_worker as stop_compose_gate

    start_compose_gate()
    # What the server did while the console was not running: a reboot, or an
    # update that kept going in its own systemd unit.
    from noust.web.api.server.lifecycle import on_console_start

    await asyncio.to_thread(on_console_start)
    # The build units a process killed mid-build left behind, and their
    # environment files.
    from noust.deployers.helpers.sandbox import sweep_at_start

    await asyncio.to_thread(sweep_at_start)
    # What an earlier version left in the units (an application's .env read by systemd as root, a
    # one-time task that settles as root): the packages write it again at the update, and this
    # where nothing did (noust setup units). Nothing is restarted.
    from noust.managers.unit_upgrade import at_console_start

    await asyncio.to_thread(at_console_start)
    # The OpenAPI schema is not built here: it is a document of a thousand operations that stays
    # in memory once it exists, and what asks for it (the API reference, a central forwarding a
    # call, the MCP server) waits the seconds it takes the first time. A console nobody asks
    # keeps none of it (item 207).
    try:
        yield
    except asyncio.CancelledError:
        # A second Ctrl+C makes uvicorn skip the lifespan shutdown, and
        # asyncio then cancels this task while it waits for it. That is the
        # stop the operator asked for, not a failure worth a traceback; any
        # other cancellation is not ours to swallow.
        if not shutting_down():
            raise
    finally:
        settings_watcher.stop()
        stop_compose_gate()
        stop_collecting()
        stop_worker()
        fleet_probe.stop()
        stop_metrics_collector()
        jobs.unsubscribe_all(invalidate_after_job)
        jobs.unsubscribe_all(app_states)
        jobs.unsubscribe_all(notify_jobs)
        stop_witnessing()
        # Every open terminal ends, with its recording closed and on record,
        # before the processes are stopped under it.
        from noust.terminal.sessions import shutdown_sessions

        await asyncio.to_thread(shutdown_sessions)
        stop_child_processes()
        close_fleet_tunnels()
        manager.purge_expired_sessions()
        stop_audit_worker()


def stop_child_processes() -> None:
    """
    Stop every long-lived process the console started, within one deadline.

    Tunnels and followed logs run in sessions of their own, so nothing else
    stops them when the console exits; stopped together they cannot hold its
    shutdown longer than one :data:`~noust.core.runner.TERMINATE_TIMEOUT`,
    whatever their number.
    """
    from noust.core.runner import terminate_all_processes

    terminate_all_processes()


def close_fleet_tunnels() -> None:
    """
    Close every tunnel to a node when the console stops.

    The tunnels are ssh processes the console started; leaving them behind
    would keep ports forwarded to every node after the process that used
    them is gone. The nodes' elevation maps go with them: a console started
    again asks each node afresh. So do the decrypted copies of a sealed
    store's files (normally removed as soon as ssh has read them): nothing
    readable outlives the process that held the keys.
    """
    from noust.core.sealing import remove_plaintext_copies
    from noust.core.secrets import secrets_dir
    from noust.fleet.tunnels import stop_all

    stop_all()
    try:
        from noust.web.api.node_proxy import node_schemas
    except FleetUnavailableError:
        pass  # no httpx, so no proxy ever ran and there is nothing to forget
    else:
        node_schemas.forget()
    remove_plaintext_copies(secrets_dir())


def create_app(config: SecurityConfig | None = None) -> FastAPI:
    """
    Create and configure the FastAPI application.

    Args:
        config: Security configuration options.

    Returns:
        The configured application.

    Raises:
        SecurityError: When secrets, sessions or the audit log cannot be
            persisted, or when TLS is required but not configured.
    """
    global _token_manager, _rate_limiter, _brute_force, _audit_logger, _connection_limiter
    global _stream_limiter
    global _webhook_failures, _authenticated_rate_limiter

    security_config = config or SecurityConfig()
    set_security_config(security_config)

    if security_config.require_https:
        verify_tls_material(security_config)

    _audit_logger = AuditLogger(
        security_config.audit_log,
        enabled=security_config.audit_enabled,
        max_bytes=security_config.audit_max_bytes,
        backups=security_config.audit_backups,
    )
    set_audit_logger(_audit_logger)

    _token_manager = TokenManager(security_config)
    set_token_manager(_token_manager)

    _rate_limiter = RateLimiter(
        max_requests=security_config.rate_limit_requests,
        window=security_config.rate_limit_window,
    )
    _authenticated_rate_limiter = RateLimiter(
        max_requests=security_config.rate_limit_authenticated_requests,
        window=security_config.rate_limit_window,
    )
    _brute_force = BruteForceProtection(
        max_attempts=security_config.max_failed_attempts,
        lockout_duration=security_config.lockout_duration,
    )
    set_brute_force_protection(_brute_force)
    _connection_limiter = ConnectionLimiter(security_config.ws_max_per_credential)
    _stream_limiter = ConnectionLimiter(security_config.event_streams_max_per_credential)
    _webhook_failures = BruteForceProtection(
        max_attempts=security_config.webhook_max_failures,
        lockout_duration=security_config.webhook_lockout_duration,
    )

    app = FastAPI(
        title="Noust Web Interface",
        description="Web-based dashboard for Noust - Web App System Management",
        # The API's own version, not the product's: the schema an operator
        # fetches from GET /api/openapi.json carries the running release in
        # info.x-noust-version (noust.web.api.openapi.annotate_version), which
        # scripts/export_openapi.py replaces with a placeholder in the
        # committed file.
        version=API_VERSION,
        docs_url=None,
        redoc_url=None,
        # The schema of an API that runs systemd as root is a map for an
        # attacker and is of no use to an anonymous client.
        openapi_url=None,
        lifespan=lifespan,
    )

    if security_config.enable_cors:
        # Credentials plus a wildcard origin would hand any site a root session,
        # so an explicit origin list is mandatory once CORS is on.
        if not security_config.cors_origins:
            raise SecurityError(
                "CORS is enabled but no origins are configured",
                details=(
                    "Set cors_origins to the exact origins allowed to reach the panel, "
                    "for example ['https://panel.example.com'], or disable CORS."
                ),
            )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=security_config.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type", *CSRF_HEADER_NAMES],
            # A script in a browser reads which API version answered, and a
            # deprecation notice, only if the response exposes the headers.
            expose_headers=[API_VERSION_HEADER, "Deprecation", "Sunset", "Link"],
        )

    # Added last, so it is the outermost layer: CORS preflights are answered
    # from inside the whitelist and the rate limiter, not in front of them.
    app.add_middleware(SecurityMiddleware, config=security_config)
    # Added after it, so outside it: /api/v1/... is /api/... before the
    # whitelist, the rate limiter, the audit trail or the router see the
    # path, and a refusal the security layer makes still names the API version.
    app.add_middleware(ApiVersionMiddleware)
    # Outermost of all: a change another process made to config.yaml (a framework turned on at
    # the terminal) is read before the request, or the WebSocket, that comes after it.
    app.add_middleware(ConfigWatchMiddleware)

    from noust.web.api import router as api_router
    from noust.web.api.deps import API_PATH_PREFIX, handle_http_exception, install_error_handlers
    from noust.web.api.openapi import install_openapi

    # Every /api response that fails answers in one contract - see
    # noust.web.api.deps for what it looks like and why a router alone cannot
    # register it. Deferred like the router import above: noust.web.api.auth
    # imports get_brute_force/get_token_manager from this module, so importing
    # the package at module scope here would be circular.
    install_error_handlers(app)

    api_router.include_into(app, prefix="/api")
    # Every operation behind sudo mode says so in the schema, for a central.
    install_openapi(app)

    # Git forges call the webhook surface server-to-server, so it is mounted
    # at the root rather than under /api: there is no session and no ambient
    # cookie, hence no CSRF, and the per-app HMAC secret inside the router is
    # the authentication. It is mounted here and not in noust.web.api.router so
    # it cannot inherit the /api prefix. SecurityMiddleware still stands in
    # front of it - added last, outermost - so the IP whitelist, the HTTPS
    # requirement and the rate limiter hold for a forge exactly as they do for
    # a browser. The companion router manages the secrets and is an ordinary
    # authenticated admin surface under /api/apps.
    from noust.web.api.github_hooks import router as github_hooks_router
    from noust.web.api.hooks import admin_router as webhook_admin_router
    from noust.web.api.hooks import router as hooks_router
    from noust.web.api.registry_hooks import router as registry_hooks_router
    from noust.web.api.scope import enforce_scope

    app.include_router(hooks_router, prefix="/hooks", tags=["Webhooks"])
    # GitHub App deliveries: one endpoint for every application, verified
    # with the App's own secret rather than a per-application one.
    app.include_router(github_hooks_router, prefix="/hooks", tags=["Webhooks"])
    # A container registry's notification that an image was pushed: signed by GitHub with the
    # application's secret, or carrying the token of the address Docker Hub is given.
    app.include_router(registry_hooks_router, prefix="/hooks", tags=["Webhooks"])
    # Mounted beside the API router, not in it, so the teams' guard is stated here:
    # an application's webhook secret is not for anyone outside its team.
    app.include_router(
        webhook_admin_router,
        prefix="/api/apps",
        tags=["Webhooks"],
        dependencies=[Depends(enforce_scope)],
    )

    from noust.web.websockets import router as ws_router

    # A node's /ws/{path}, through its tunnel, for a central's console. Without
    # httpx there is no proxy; the HTTP stand-in in api/router.py says why.
    try:
        from noust.web.api.node_proxy import ws_router as node_ws_router
    except FleetUnavailableError:
        logger.info("The fleet proxy is off: httpx is not installed")
    else:
        app.include_router(node_ws_router, prefix="/ws/nodes")
    app.include_router(ws_router, prefix="/ws")

    # The live feed the console listens to, at the root rather than under
    # /api, because that is the address the client opens and an EventSource
    # is not an API call.
    from noust.web.events import router as events_router

    app.include_router(events_router)

    @app.get("/health")
    async def health_check() -> dict[str, str]:
        """
        Report that the process is alive.

        Returns:
            A static health payload with no environment details.
        """
        return {"status": "healthy", "service": "noust-web"}

    mount_console(app)

    @app.exception_handler(404)
    async def not_found(request: Request, exc: Exception) -> Response:
        """
        Answer an address nothing matched.

        Starlette dispatches by status code before it dispatches by exception
        type, so every 404 - including one an ``/api`` handler raised on
        purpose, such as "Service not found: foo" - lands here rather than in
        :func:`~noust.web.api.deps.handle_http_exception`. An API path
        delegates to it explicitly so a 404 still answers in the one error
        contract.

        Args:
            request: The request that matched no route.
            exc: The 404 Starlette raised.

        Returns:
            The reshaped API error for ``/api``, the same contract for the
            other machine paths and for anything that is not a page load, and
            the console for a browser asking for a page: the console has its
            own "no such page" screen and the client router decides.
        """
        path = request.url.path

        if path.startswith(API_PATH_PREFIX) and isinstance(exc, StarletteHTTPException):
            return await handle_http_exception(request, exc)

        if is_machine_path(path) or request.method not in ("GET", "HEAD"):
            return JSONResponse(
                {"error": "not_found", "detail": "Not found", "hint": None, "fields": None},
                status_code=404,
            )

        return console_index()

    return app


def verify_tls_material(config: SecurityConfig) -> tuple[str, str]:
    """
    Check that the configured TLS certificate and key exist.

    Args:
        config: The security configuration.

    Returns:
        The certificate and key paths.

    Raises:
        SecurityError: When TLS is required but the material is missing or
            cannot be read by this user.
    """
    certfile = config.ssl_certfile
    keyfile = config.ssl_keyfile
    hint = (
        "Point ssl_certfile and ssl_keyfile at a certificate pair. For a public domain: "
        "'certbot certonly --standalone -d panel.example.com' and use "
        "/etc/letsencrypt/live/panel.example.com/{fullchain.pem,privkey.pem}. "
        "For a private network: 'openssl req -x509 -newkey rsa:4096 -days 365 -nodes "
        "-keyout /etc/noust/web.key -out /etc/noust/web.crt'. "
        "Set require_https=False only when the panel is bound to 127.0.0.1."
    )

    if not certfile or not keyfile:
        raise SecurityError("HTTPS is required but no TLS certificate is configured", details=hint)

    for label, path in (("certificate", certfile), ("private key", keyfile)):
        try:
            present = Path(path).is_file()
        except OSError as exc:
            # Python 3.12 raises for a directory the user cannot search (a
            # letsencrypt "live" directory is root's), where "does not exist"
            # would send the operator to look for a file that is there.
            raise SecurityError(
                f"HTTPS is required but the TLS {label} {path} cannot be read",
                details=hint,
                output=str(exc),
            ) from exc
        if not present:
            raise SecurityError(
                f"HTTPS is required but the TLS {label} {path} does not exist", details=hint
            )

    return certfile, keyfile


async def _quiet_at_shutdown(call: Any) -> None:
    """
    Run a request, letting a cancellation at shutdown end it without a traceback.

    uvicorn cancels a connection that is still open when it gives up waiting
    (the graceful shutdown timeout, or a second Ctrl+C), and logs whatever the
    task ends with as "Exception in ASGI application". The streams end on
    their own when the server stops, so this only matters for one that did
    not in time; the stop was asked for and is not an error. A cancellation
    at any other time is re-raised: swallowing it would break whoever
    cancelled.

    Args:
        call: The awaitable running the request.
    """
    try:
        await call
    except asyncio.CancelledError:
        if not shutting_down():
            raise


def request_host(header: str | None) -> str:
    """
    Read the host out of a ``Host`` header value.

    Args:
        header: The header as received, ``name``, ``name:port`` or ``[v6]:port``.

    Returns:
        The host, lowercased, without port, brackets or a trailing dot; empty
        when there is no header or it is not one a host can be read from.
    """
    value = (header or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def _is_loopback_name(host: str) -> bool:
    """
    Tell whether a host names this machine, without asking the network.

    :func:`~noust.core.net.is_loopback_host` resolves names, which a Host
    header the client chose must never trigger: this is the same answer for
    the spellings that are loopback by definition.

    Args:
        host: A host as :func:`request_host` returns it.

    Returns:
        True for ``localhost`` (and any ``*.localhost``) and a loopback address.
    """
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url_host(url: object) -> str:
    """
    Take the host of a configured URL.

    Args:
        url: A ``web.public_url`` or ``web.hooks_url`` value, possibly unset.

    Returns:
        Its host, lowercased; empty when unset or not a URL.
    """
    from urllib.parse import urlparse

    if not isinstance(url, str) or not url.strip():
        return ""
    try:
        return (urlparse(url.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def host_is_allowed(
    header: str | None, allowed: list[str], public: list[str] | None = None
) -> bool:
    """
    Decide whether a request's ``Host`` is one this console answers to.

    The check exists for the console that sits behind a name: a request for
    any other name is a stranger's (a DNS rebinding page, a scan by address, a
    proxy that forgot its ``Host``). Loopback and the hosts of the console's
    own public URLs are always allowed, so the SSH tunnels of a central and the
    operator at the machine are never locked out by a list they wrote.

    Args:
        header: The ``Host`` header value.
        allowed: ``web.allowed_hosts``: names, addresses and ``*.domain``
            patterns. Empty allows any host.
        public: The hosts of ``web.public_url`` and ``web.hooks_url``.

    Returns:
        True when the request may go on.
    """
    if not allowed:
        return True
    host = request_host(header)
    if not host:
        return False
    if _is_loopback_name(host) or host in (public or []):
        return True
    for pattern in allowed:
        if pattern.startswith("*."):
            suffix = pattern[1:]
            if host.endswith(suffix) and len(host) > len(suffix):
                return True
        elif host == pattern:
            return True
    return False


def _host_refusal(connection: HTTPConnection) -> str | None:
    """
    Check a connection's ``Host`` against ``web.allowed_hosts``.

    The setting is read from the configuration on every request, so a change
    saved through the console applies at once and one made by hand applies at
    the next start, like every other ``web.*`` setting.

    Args:
        connection: A view over the request or handshake.

    Returns:
        The Host that was refused, or None when the request may go on.
    """
    config = Config()
    configured = config.get("web.allowed_hosts") or []
    if not isinstance(configured, list) or not configured:
        return None
    allowed = [str(entry).strip().lower() for entry in configured if str(entry).strip()]
    public = [
        host
        for host in (
            _url_host(config.get("web.public_url")),
            _url_host(config.get("web.hooks_url")),
        )
        if host
    ]
    header = connection.headers.get("host")
    if host_is_allowed(header, allowed, public):
        return None
    return (header or "")[:100]


class SecurityMiddleware:
    """
    Connection-level security for every scope the panel serves.

    The checks run in the order that keeps the cheapest and most absolute first:
    an address that is not allowed to talk to the panel never reaches the rate
    limiter, and an address that is being rate limited never reaches credential
    verification. The WebSocket handshake is authenticated here rather than in
    each handler, so a new ``@router.websocket`` route cannot forget to do it.
    """

    def __init__(self, app: ASGIApp, config: SecurityConfig) -> None:
        """
        Wrap an ASGI application.

        Args:
            app: The application to protect.
            config: The security configuration of this deployment.
        """
        self.app = app
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Apply the security policy, then delegate to the wrapped application.

        Args:
            scope: The ASGI connection scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
        """
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        if is_secure_request(HTTPConnection(scope), self.config):
            # The scheme the client used, for whoever builds an address out of the request (a
            # webhook's, a redirect's): behind a proxy the hop itself is plain HTTP.
            scope["scheme"] = "wss" if scope["type"] == "websocket" else "https"
        connection = HTTPConnection(scope)
        client_ip = get_client_ip(connection, self.config)
        path = str(scope.get("path", ""))
        # Every wrong credential the rate limiter finds is counted once when
        # the request is over, unless an endpoint counted it first.
        ledger = open_credential_ledger(client_ip, path)
        try:
            # One correlation id per request: every audit event and host
            # action it causes (noust.core.audit.ledger) is linked by it.
            # Every write of the configuration that this request makes is one from the console or
            # the API, which cannot turn on deploying on the machine's Docker (Config.set and
            # Config.replace judge it by what they leave).
            with (
                bind_audit_context(correlation_id=request_correlation_id(scope)),
                from_the_console(),
            ):
                await self._serve(scope, receive, send, connection, client_ip, path)
        finally:
            settle_credential_failures(ledger)

    async def _serve(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        connection: HTTPConnection,
        client_ip: str,
        path: str,
    ) -> None:
        """
        Apply the security policy to one HTTP request or handshake.

        Args:
            scope: The ASGI connection scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
            connection: A view over the scope.
            client_ip: The resolved client address.
            path: The request path.
        """
        config = self.config
        audit = get_audit_logger()

        if config.ip_whitelist and not ip_matches(client_ip, config.ip_whitelist):
            if audit:
                audit.record(
                    action=f"{scope['type']}.request",
                    result="denied",
                    client_ip=client_ip,
                    resource=path,
                    detail="IP not whitelisted",
                )
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=403,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail="Access denied: IP not whitelisted",
                error="forbidden",
            )
            return

        refused_host = _host_refusal(connection)
        if refused_host is not None:
            if audit:
                audit.record(
                    action=f"{scope['type']}.request",
                    result="denied",
                    client_ip=client_ip,
                    resource=path,
                    detail="Host not allowed",
                )
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=400,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail=f"This console does not answer to the host {refused_host!r}.",
                error="host_not_allowed",
                hint=(
                    "Open it at its public URL, or add this name to web.allowed_hosts "
                    "(noust config set web.allowed_hosts NAME1,NAME2; loopback and the hosts of "
                    "web.public_url are always allowed)."
                ),
            )
            return

        if config.require_https and not is_secure_request(connection, config):
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=403,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail="HTTPS is required to reach this panel.",
                error="forbidden",
            )
            return

        if has_dot_segment(path):
            # Refused ahead of the rate limiter and every credential check, so
            # a request smuggled through the hooks proxy cannot count a guess
            # against 127.0.0.1, the address of the operator's tunnel.
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=400,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail="The request path has a '.' or '..' segment.",
                error="validation_error",
                hint="Resolve the path before sending it.",
            )
            return

        rate: RateBucket | None = None
        if config.rate_limit_enabled and not _spends_no_rate_budget(scope, path):
            rate = rate_bucket(connection, client_ip, path)
        if rate is not None and not rate.limiter.is_allowed(rate.key):
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=429,
                ws_code=WS_CLOSE_RATE_LIMITED,
                detail="Too many requests. Please try again later.",
                error="rate_limited",
                hint=(
                    "Wait for the time in Retry-After. The limits are "
                    "web.rate_limit_requests (without a credential, per address) and "
                    "web.rate_limit_authenticated_requests (per credential) in config.yaml."
                ),
                headers={
                    "Retry-After": str(rate.limiter.retry_after(rate.key)),
                    "X-RateLimit-Limit": str(rate.limiter.max_requests),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(rate.limiter.reset_at(rate.key)),
                },
            )
            return

        if scope["type"] == "websocket" and not is_allowed_origin(connection, config):
            if audit:
                audit.record(
                    action="ws.connect",
                    result="denied",
                    client_ip=client_ip,
                    resource=path,
                    detail="origin not allowed",
                )
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=403,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail="Origin not allowed for this panel.",
                error="forbidden",
            )
            return

        if scope["type"] == "http":
            limit = self._body_limit(path)
            too_large = self._declared_length(connection) > limit
            if not too_large and str(scope.get("method", "")).upper() in _BODY_METHODS:
                receive, too_large = await self._read_body(receive, limit)
            if too_large:
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=413,
                    ws_code=WS_CLOSE_FORBIDDEN,
                    detail=f"The request body is larger than this endpoint accepts ({limit} bytes).",
                    error="payload_too_large",
                    hint="Send a smaller body. The limits are in docs/security-console.md.",
                )
                return

        if (
            scope["type"] == "http"
            and str(scope.get("method", "")).upper() in _BODY_METHODS
            and path.startswith(("/api/", HOOKS_PATH_PREFIX))
            and path not in SIGN_IN_PATHS
            and path != "/api/auth/logout"
            and (why := failclosed.refusal()) is not None
        ):
            # A change that could not be recorded is not made (audit.on_failure, always under
            # the ENS profile). Signing in stays open, or a server whose log is broken could
            # not be mended from its console; reading is not a change.
            if audit:
                audit.record(
                    action="audit.refused",
                    result="denied",
                    client_ip=client_ip,
                    resource=path,
                    detail=f"a change was refused because the audit trail cannot be written: {why}",
                )
            await self._deny(
                scope,
                receive,
                send,
                connection,
                status_code=503,
                ws_code=WS_CLOSE_FORBIDDEN,
                detail=f"The audit trail cannot be written, so changes are refused: {why}.",
                error="audit_unavailable",
                hint=failclosed.HINT,
            )
            return

        if self._guards_credentials(scope, connection, path) and not (
            path in SIGN_IN_PATHS and shared_address(client_ip, config)
        ):
            brute_force = get_brute_force()
            if brute_force.is_locked(client_ip):
                remaining = brute_force.get_lockout_remaining(client_ip)
                if audit:
                    audit.record(
                        action="auth.lockout",
                        result="locked",
                        client_ip=client_ip,
                        resource=path,
                        detail=f"locked for {remaining} seconds",
                    )
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=429,
                    ws_code=WS_CLOSE_RATE_LIMITED,
                    detail=f"Too many failed attempts. Locked for {remaining} seconds.",
                    error="locked_out",
                    headers={"Retry-After": str(remaining)},
                )
                return

        if scope["type"] == "websocket":
            session = authenticate_connection(connection, _query_ticket(scope))
            if session is None:
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=401,
                    ws_code=WS_CLOSE_UNAUTHORIZED,
                    detail="Authentication required",
                    error="unauthorized",
                )
                return
            try:
                ensure_fleet_handshake_allowed(connection, session)
            except FleetCredentialRefused as exc:
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=403,
                    ws_code=WS_CLOSE_FORBIDDEN,
                    detail=exc.reason,
                    error="forbidden",
                )
                return
            # A stream is held to its route's permission, and to the second
            # factor and usage notice gates, here where every handshake passes
            # - exactly what require_auth does for a call.
            denied = _websocket_refusal(path, session)
            if denied is not None:
                if audit:
                    audit.record(
                        action="ws.connect",
                        result="denied",
                        client_ip=client_ip,
                        actor=actor_label(session),
                        resource=path,
                        detail=denied.reason,
                    )
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=403,
                    ws_code=WS_CLOSE_FORBIDDEN,
                    detail=denied.reason,
                    error=denied.error,
                )
                return
            # One budget per credential, taken here at the one place every
            # handshake passes and given back when the handler returns - that
            # is, when the socket closes - whatever route it was.
            key = credential_key(session)
            limiter = get_connection_limiter()
            if not limiter.acquire(key):
                if audit:
                    audit.record(
                        action="ws.connect",
                        result="denied",
                        client_ip=client_ip,
                        actor=actor_label(session),
                        resource=path,
                        detail=f"credential already holds {limiter.limit} open WebSockets",
                    )
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=429,
                    ws_code=WS_CLOSE_RATE_LIMITED,
                    detail="Too many open WebSockets for this credential. Close one first.",
                    error="rate_limited",
                )
                return
            scope.setdefault("state", {})["session"] = session
            try:
                await _quiet_at_shutdown(self.app(scope, receive, send))
            finally:
                limiter.release(key)
            return

        if is_event_stream(path):
            # Held for as long as the stream lives and given back however it ends,
            # at the one place every request to it passes: the generator that
            # serves it may never start, and a place never given back is a
            # credential that can no longer open a stream.
            key = f"events|{rate.key if rate is not None else client_ip}"
            streams = get_stream_limiter()
            if not streams.acquire(key):
                if audit:
                    audit.record(
                        action="events.connect",
                        result="denied",
                        client_ip=client_ip,
                        resource=path,
                        detail=f"credential already holds {streams.limit} event streams",
                    )
                await self._deny(
                    scope,
                    receive,
                    send,
                    connection,
                    status_code=429,
                    ws_code=WS_CLOSE_RATE_LIMITED,
                    detail="Too many open event streams for this credential. Close one first.",
                    error="rate_limited",
                    hint="Each console tab holds one. The limit is 16 per credential.",
                )
                return
            try:
                await _quiet_at_shutdown(
                    self.app(
                        scope, receive, self._wrap_send(scope, connection, client_ip, rate, send)
                    )
                )
            finally:
                streams.release(key)
            return

        await _quiet_at_shutdown(
            self.app(scope, receive, self._wrap_send(scope, connection, client_ip, rate, send))
        )

    def _body_limit(self, path: str) -> int:
        """
        The largest body a request to a path may carry.

        Args:
            path: The request path.

        Returns:
            The forge webhook's cap under ``/hooks/``, one chunk's under the
            dump upload, a file of the limit as base64 for the sign-in picture,
            the API's everywhere else.
        """
        if path.startswith(HOOKS_PATH_PREFIX):
            return self.config.max_hook_body_bytes
        if path.startswith(IMPORT_UPLOAD_PATH_PREFIX):
            return max(self.config.max_body_bytes, MAX_CHUNK_BYTES + 64 * 1024)
        if path == APPEARANCE_PATH:
            return max(self.config.max_body_bytes, SIGN_IN_IMAGE_BODY_BYTES)
        return self.config.max_body_bytes

    @staticmethod
    def _declared_length(connection: HTTPConnection) -> int:
        """
        Read the ``Content-Length`` a request declares.

        Args:
            connection: A view over the scope.

        Returns:
            The declared length, or 0 when there is none or it is not a
            number - the server's own HTTP parser refuses a malformed one,
            and a chunked body is counted as it is read instead.
        """
        declared = connection.headers.get("content-length", "")
        try:
            return max(0, int(declared))
        except ValueError:
            return 0

    @staticmethod
    async def _read_body(receive: Receive, limit: int) -> tuple[Receive, bool]:
        """
        Read a request body up front, counting it, and hand it on unchanged.

        Done here rather than by wrapping ``receive`` for the app to call:
        FastAPI reads the body inside a ``try`` that turns any error into a
        400, so a limit enforced from inside the app would answer "could not
        parse" instead of 413. Reading first costs no more memory than the
        app's own read would - FastAPI buffers every JSON body whole - and
        is bounded by ``limit``.

        Args:
            receive: The server's receive channel.
            limit: Bytes allowed.

        Returns:
            A receive channel that replays what was read and then defers to
            the original, and whether the body went over the limit.
        """
        buffered: list[Message] = []
        total = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                break
            total += len(message.get("body", b""))
            if total > limit:
                return receive, True
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if buffered:
                return buffered.pop(0)
            return await receive()

        return replay, False

    @staticmethod
    def _guards_credentials(scope: Scope, connection: HTTPConnection, path: str) -> bool:
        """
        Report whether the lockout applies to this connection.

        The lockout exists to stop credential guessing, so it covers everything
        that can carry a guess: the endpoints in :data:`AUTH_PATHS` (login,
        sudo mode, turning 2FA off), any request presenting a Bearer token or
        a session cookie, and every WebSocket handshake.

        The session cookie used to be exempt, so that an attacker could not
        lock the operator out of a console they were already signed in to.
        But a cookie is a credential like any other - one that is checked
        against the master token too - and an address that is refused
        everywhere except the cookie has not been refused. A lockout is keyed
        on the attacker's own address; an operator elsewhere is not affected.

        Args:
            scope: The ASGI connection scope.
            connection: A view over the scope.
            path: The request path.

        Returns:
            True when a locked-out client must be refused.
        """
        if scope["type"] == "websocket":
            return True
        if path in AUTH_PATHS or path in AUTH_GET_PATHS:
            return True
        if connection.cookies.get(SESSION_COOKIE_NAME):
            return True
        return bearer_token(connection) is not None

    def _wrap_send(
        self,
        scope: Scope,
        connection: HTTPConnection,
        client_ip: str,
        rate: RateBucket | None,
        send: Send,
    ) -> Send:
        """
        Decorate the response as it leaves: cookies, audit and hardening.

        Args:
            scope: The ASGI connection scope.
            connection: A view over the scope.
            client_ip: The resolved client address.
            rate: The budget the request was counted in, reported in the
                ``X-RateLimit-*`` headers; None for a request that spends none.
            send: The original ASGI send channel.

        Returns:
            A send channel that rewrites ``http.response.start``.
        """

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                self._harden_headers(headers, connection, int(message["status"]))
                self._apply_renewed_session(scope, headers, connection)
                if rate is not None:
                    headers["X-RateLimit-Remaining"] = str(rate.limiter.get_remaining(rate.key))
                    headers["X-RateLimit-Limit"] = str(rate.limiter.max_requests)
                    headers["X-RateLimit-Reset"] = str(rate.limiter.reset_at(rate.key))
                self._audit_mutation(scope, client_ip, int(message["status"]))
                # Beside the audit trail because it is the same question - did
                # a mutation succeed - asked at the one place every API call
                # passes, so no endpoint under /api/apps/{domain} can forget
                # to tell the open consoles.
                announce_app_mutation(
                    str(scope.get("method", "GET")),
                    str(scope.get("path", "")),
                    int(message["status"]),
                )
                # The same question again: a write that went through makes the
                # Overview's cached answer stale. Imported here: the API
                # package imports this module.
                from noust.web.api.overview import invalidate_after_mutation

                invalidate_after_mutation(
                    str(scope.get("method", "GET")),
                    str(scope.get("path", "")),
                    int(message["status"]),
                )
            await send(message)

        return wrapped

    def _apply_renewed_session(
        self, scope: Scope, headers: MutableHeaders, connection: HTTPConnection
    ) -> None:
        """
        Attach the cookies of a session that was re-issued during the request.

        Args:
            scope: The ASGI connection scope, carrying the endpoint's state.
            headers: Headers of the outgoing response.
            connection: A view over the scope.
        """
        renewed = scope.get("state", {}).get("renewed_session")
        if renewed is None:
            return

        from noust.web.api.auth import set_session_cookies

        carrier = Response()
        set_session_cookies(carrier, renewed, secure=is_secure_request(connection, self.config))
        for key, value in carrier.raw_headers:
            if key.decode("latin-1").lower() == "set-cookie":
                headers.append("set-cookie", value.decode("latin-1"))

    def _audit_mutation(self, scope: Scope, client_ip: str, status_code: int) -> None:
        """
        Record a state-changing API call in the audit log.

        And one that changes nothing and was proposed by the assistant, because it asks somebody
        outside about a name the person did not write: a person carried it out, and the trail is
        what the assistant's conversation believes about that.

        Args:
            scope: The ASGI connection scope.
            client_ip: The resolved client address.
            status_code: Status the endpoint answered with.
        """
        audit = get_audit_logger()
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if audit is None or not path.startswith("/api"):
            return
        session = scope.get("state", {}).get("session")
        if method in SAFE_METHODS and not (session and _carries_out_a_read(scope, method, path)):
            return

        audit.record(
            action=f"api.{method.lower()}",
            result="ok" if status_code < 400 else f"error:{status_code}",
            client_ip=client_ip,
            actor=actor_label(session) if session else "anonymous",
            resource=path,
        )

    def _harden_headers(
        self, headers: MutableHeaders, connection: HTTPConnection, status_code: int
    ) -> None:
        """
        Set the response hardening headers.

        Args:
            headers: Headers of the outgoing response.
            connection: The connection being answered.
            status_code: The status being answered, which decides whether an
                asset may be cached.
        """
        for name, value in HARDENING_HEADERS.items():
            headers[name] = value
        headers["Cache-Control"] = _cache_control_for(
            connection.url.path, status_code, connection.url.query
        )

        secure = self.config.require_https or is_secure_request(connection, self.config)
        transport_security = header_for_connection(connection, secure=secure)
        if transport_security is not None:
            headers["Strict-Transport-Security"] = transport_security

    async def _deny(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        connection: HTTPConnection,
        *,
        status_code: int,
        ws_code: int,
        detail: str,
        error: str,
        headers: dict[str, str] | None = None,
        hint: str | None = None,
    ) -> None:
        """
        Refuse a connection in the shape its protocol understands.

        This runs ahead of routing, so it answers in the API's error contract
        directly rather than through :func:`noust.web.api.deps.error_response`:
        there is no request here for a router to have matched.

        Args:
            scope: The ASGI connection scope.
            receive: ASGI receive channel.
            send: ASGI send channel.
            connection: A view over the scope.
            status_code: HTTP status for an ``http`` scope.
            ws_code: Close code for a ``websocket`` scope.
            detail: Message for the client.
            error: Machine-readable error code - see
                ``noust.web.api.deps.ErrorResponse``.
            headers: Extra response headers.
            hint: How to fix it, when there is something the client can do.
        """
        if scope["type"] == "websocket":
            # Closing before accepting is how ASGI refuses a handshake; the
            # server turns it into an HTTP error for the client. The connect
            # event is consumed first because that is the order the protocol
            # servers expect, and a client that already gave up sends
            # websocket.disconnect instead.
            message = await receive()
            if message["type"] != "websocket.connect":
                return
            await send({"type": "websocket.close", "code": ws_code, "reason": detail[:120]})
            return

        response = JSONResponse(
            status_code=status_code,
            content={"error": error, "detail": detail, "hint": hint, "fields": None},
            headers=headers,
        )
        self._harden_headers(MutableHeaders(raw=response.raw_headers), connection, status_code)
        await response(scope, receive, send)


def _websocket_refusal(path: str, session: dict[str, Any]) -> PermissionDenied | None:
    """
    Say why a handshake's principal may not open the stream at a path, if it may not.

    Args:
        path: The handshake's path.
        session: Its authenticated payload.

    Returns:
        The refusal (``permission_denied``, ``mfa_required`` or
        ``notice_required``), or None when the stream may open.
    """
    needed = websocket_permissions(path)
    if needed is None:
        return PermissionDenied(
            "permission_denied",
            "unknown",
            "This stream declares no permission, so it is refused",
            "This is a defect in Noust: every WebSocket must name its permission in "
            "noust.web.permissions.websockets.",
        )
    try:
        for permission in needed:
            check_permission(session, permission)
    except PermissionDenied as exc:
        return exc
    return None


def _query_ticket(scope: Scope) -> str | None:
    """
    Read the single-use WebSocket ticket from the query string.

    Args:
        scope: The ASGI connection scope.

    Returns:
        The ticket, or None when the handshake carries none.
    """
    raw = scope.get("query_string", b"")
    if not raw:
        return None
    values = parse_qs(raw.decode("latin-1")).get("ticket")
    return values[0] if values else None


def console_index() -> Response:
    """
    Serve the console's ``index.html``.

    Read from disk on every request rather than cached at start-up, so a
    rebuilt console (``npm run build`` during development, a package upgrade
    in production) is picked up without restarting the panel. The file is two
    kilobytes and the middleware marks the answer ``no-store``: it names the
    current build's hashed assets, so a cached copy would pin a browser to a
    build that no longer exists on disk.

    Returns:
        The console, or a script-free page saying the build is missing when
        the package was installed without it.
    """
    if not INDEX_HTML.is_file():
        return HTMLResponse(_missing_console_html(), status_code=503)
    return FileResponse(INDEX_HTML, media_type="text/html")


def mount_console(app: FastAPI) -> None:
    """
    Serve the console: its hashed assets, its root files and the SPA fallback.

    Registered after every API router, the event stream and the WebSockets,
    because Starlette matches routes in order and the fallback matches every
    path: anything registered after it would be unreachable.

    Args:
        app: The application to mount the console on.
    """
    # Checked at start-up rather than at request time: StaticFiles refuses a
    # directory that does not exist, and a panel installed without its build
    # must still answer the API and explain itself on "/".
    if ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")

    # The files Vite copies from panel/public, served at the root where the
    # built index.html references them. A fixed table read once, from the names
    # to the files the directory listing returned: a requested name is only
    # ever looked up in it, never joined onto a path, so no traversal can
    # reach outside the directory.
    root_files = (
        {entry.name: entry for entry in STATIC_DIR.iterdir() if entry.is_file()}
        if STATIC_DIR.is_dir()
        else {}
    )
    root_files.pop(INDEX_HTML.name, None)

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def console(path: str) -> Response:
        """
        Answer a console address with the console.

        The client router owns every path outside the machine prefixes, so a
        deep link or a reload on ``/apps/example.com/deployments`` has to
        return the same document as ``/``.

        Args:
            path: The requested path, without its leading slash.

        Returns:
            A root file of the build, or the console.

        Raises:
            HTTPException: 404 for a machine path no route answered, so it is
                reported in JSON by the not-found handler instead of being
                shadowed by an HTML page with a 200.
        """
        if is_machine_path(f"/{path}"):
            raise HTTPException(status_code=404, detail="Not found")
        root_file = root_files.get(path)
        if root_file is not None:
            return FileResponse(root_file)
        return console_index()


def _missing_console_html() -> str:
    """
    Render the page served when the console's build is not installed.

    Returns:
        A script-free page, so it works under the panel's CSP.
    """
    return """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Noust Console</title>
</head>
<body>
    <h1>The Noust console is not installed</h1>
    <p>This package was built without the console in <code>noust/web/static/</code>.
    Reinstall Noust from a release package, or build it from a checkout with
    <code>cd panel &amp;&amp; npm ci &amp;&amp; npm run build</code>.</p>
    <p>The API is available: authenticate by posting your access token to
    <code>/api/auth/login</code>.</p>
</body>
</html>
"""


def banner_address(host: str) -> str:
    """
    Turn a bound address into one an operator can type.

    Args:
        host: The address the panel was bound to.

    Returns:
        The same address, unless it is "every interface", which no browser can
        open: that becomes an address this machine actually answers on.
    """
    addresses = host_addresses(host)
    if addresses and all(address.is_unspecified for address in addresses):
        return local_address()
    return host


#: What the access token opens, as the banner says it: the machine the console runs on...
BANNER_GRANTS_MACHINE = "full root access to this machine"
#: ... or, in a container, the central and through it the servers it manages: the machine under the
#: container is not the token's to open, and a banner that said so would be telling a NAS's owner that
#: something they installed from a store is root on their NAS.
BANNER_GRANTS_CENTRAL = "full access to this central, and through it to the servers it manages"


def startup_banner(
    token: str, host: str, port: int, scheme: str, grants: str = BANNER_GRANTS_MACHINE
) -> tuple[str, ...]:
    """
    Build what the panel prints when it comes up.

    This is the entire handover between the CLI and the operator: it carries the
    only readable copy of the access token, and the address it names is all
    there is to go on. On a server with no desktop that address is loopback, so
    a banner that prints it and stops hands somebody a root credential for a
    page they have no way to open. See :func:`noust.core.net.loopback_access_lines`.

    Args:
        token: The freshly issued access token.
        host: Address the panel is bound to.
        port: Port it listens on.
        scheme: ``http`` or ``https``, matching what it serves.
        grants: What the token opens, as :data:`BANNER_GRANTS_MACHINE` or
            :data:`BANNER_GRANTS_CENTRAL` say it.

    Returns:
        The lines to print, in order.
    """
    rule = "=" * 60
    return (
        "",
        rule,
        "Noust Web Interface",
        rule,
        f"Access Token: {token}",
        f"Server: {scheme}://{host}:{port}",
        *loopback_access_lines(host, port, scheme=scheme),
        "Paste the token into the login form. It is never accepted in a URL.",
        f"Keep this token secure! It grants {grants}.",
        rule,
    )


def _uvicorn_kwargs(
    app: FastAPI,
    host: str,
    port: int,
    ssl_certfile: str | None,
    ssl_keyfile: str | None,
) -> dict[str, Any]:
    """
    Build the keyword arguments ``run_server`` hands to ``uvicorn.Config``.

    Pulled out as its own pure function so the composition is testable
    without binding a real socket: serving blocks for the life of the
    process and tests/conftest.py makes real network access fail, so nothing
    that actually starts the server can run in the suite.

    Args:
        app: The application to serve.
        host: Address to bind to.
        port: Port to bind to.
        ssl_certfile: Path to a TLS certificate, or None for plain HTTP.
        ssl_keyfile: Path to the certificate's private key, or None for plain
            HTTP.

    Returns:
        Keyword arguments for ``uvicorn.Config``.
    """
    return {
        "app": app,
        "host": host,
        "port": port,
        "log_level": "warning",
        # The panel runs privileged operations; requests must leave a trace.
        "access_log": True,
        "ssl_certfile": ssl_certfile,
        "ssl_keyfile": ssl_keyfile,
        # uvicorn's own default is "TLSv1", whatever the installed OpenSSL
        # takes that to mean. ConsoleConfig applies the rest of the floor
        # (version, compression, ordering) to the context it builds.
        "ssl_ciphers": TLS12_CIPHERS,
        # uvicorn's default "Server: uvicorn" response header announces the
        # exact software running behind the panel to anyone, unauthenticated.
        # That is a fingerprint an attacker probes for before picking an
        # exploit, and the panel's own hardening headers do not touch it: it
        # is uvicorn, not the application, that writes it.
        "server_header": False,
        # uvicorn would otherwise rewrite the client's address from
        # X-Forwarded-For for any peer on 127.0.0.1, before the console sees
        # it: every local program is such a peer. Who is believed is
        # noust.web.auth.connection's answer, and the only one.
        "proxy_headers": False,
        # An open stream must never hold shutdown: past this, uvicorn cancels
        # what is still running. The streams end by themselves as soon as the
        # server is asked to stop, so this is only the backstop.
        **_graceful_shutdown_kwargs(),
    }


#: Seconds uvicorn waits for open connections to finish when stopping.
GRACEFUL_SHUTDOWN_SECONDS = 5


def _graceful_shutdown_kwargs() -> dict[str, Any]:
    """
    Bound uvicorn's graceful shutdown, where the installed uvicorn can.

    ``timeout_graceful_shutdown`` arrived in uvicorn 0.20; Debian 12 packages
    0.17, which refuses an argument it does not know.

    Returns:
        ``{"timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_SECONDS}``, or
        nothing on an older uvicorn.
    """
    import uvicorn

    if "timeout_graceful_shutdown" in inspect.signature(uvicorn.Config.__init__).parameters:
        return {"timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_SECONDS}
    return {}


@functools.cache
def console_config_class() -> type[Any]:
    """
    Build the ``uvicorn.Config`` the console runs under.

    A function and not a module-level class: uvicorn is imported when the
    console is about to be served (a missing one is reported before a token is
    issued), not when this module is.

    Returns:
        A ``uvicorn.Config`` subclass whose TLS context, once uvicorn has built
        it from the certificate and key, gets :mod:`noust.core.tls_policy`
        applied: TLS 1.2 at the least and only AEAD suites. uvicorn cannot be
        handed a context (older versions have no such argument), so the one it
        built is hardened in place.
    """
    import uvicorn

    class ConsoleConfig(uvicorn.Config):
        """uvicorn's configuration, with the console's TLS floor."""

        def load(self) -> None:
            super().load()
            if self.ssl is not None:
                harden_server_context(self.ssl)

    return ConsoleConfig


#: Signals that end the console. uvicorn takes SIGINT and SIGTERM while it
#: serves, then raises the one it got again with the handler it found, so the
#: handler installed here is what runs last; SIGINT already raises
#: KeyboardInterrupt, the others would end the process on the spot.
_EXIT_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def _exit_on_signal(signum: int, frame: Any) -> None:
    """
    End the console through Python's own exit, so ``finally`` blocks and atexit run.

    Args:
        signum: The signal.
        frame: Where it arrived.

    Raises:
        SystemExit: Always, with the shell's code for that signal.
    """
    raise SystemExit(128 + signum)


@contextmanager
def _tunnels_closed_on_exit() -> Iterator[None]:
    """
    Close the fleet's tunnels however the console ends.

    The lifespan closes them on an orderly stop; this covers the rest: a
    signal uvicorn raises again after its shutdown (whose default action
    would end the process without running anything), SIGHUP, an exception,
    and the background console's ``os._exit``, which skips atexit. Without it
    their ssh processes, in sessions of their own, outlive the console.

    Yields:
        Nothing; the server runs inside.
    """
    previous: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in _EXIT_SIGNALS:
            previous[sig] = signal.signal(sig, _exit_on_signal)
    try:
        yield
    finally:
        try:
            stop_child_processes()
            close_fleet_tunnels()
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


def _serve(kwargs: dict[str, Any]) -> None:
    """
    Run uvicorn until it is told to stop, ending the open streams when it is.

    uvicorn takes SIGINT and SIGTERM for itself, so the one place to learn
    that the server is stopping is its own signal handler. The handler only
    schedules :func:`~noust.web.events.begin_shutdown` on the loop: a signal
    handler interrupts whatever the main thread was doing, and that may be
    holding a lock ``begin_shutdown`` takes.

    Args:
        kwargs: What :func:`_uvicorn_kwargs` built.
    """
    import uvicorn

    class ConsoleServer(uvicorn.Server):
        """uvicorn's server, telling the event streams when it is asked to stop."""

        loop: asyncio.AbstractEventLoop | None = None

        async def serve(self, sockets: Any = None) -> None:
            self.loop = asyncio.get_running_loop()
            await super().serve(sockets=sockets)

        def handle_exit(self, sig: int, frame: Any) -> None:
            if self.loop is not None:
                self.loop.call_soon_threadsafe(begin_shutdown)
            super().handle_exit(sig, frame)

    ConsoleServer(console_config_class()(**kwargs)).run()


def run_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    config: SecurityConfig | None = None,
    show_token: bool = True,
    insecure_http: bool = False,
) -> None:
    """
    Run the Noust web server.

    ``noust web start`` already refuses this combination before it gets here -
    see ``_build_security_config`` in ``noust.managers.console_service`` - but that is
    a rule enforced in one caller, and this function is the chokepoint that
    actually binds the socket. Checking again here is what keeps a second
    caller (a test, a future in-process restart, a script that imports this
    function directly) from serving a root panel's access token and session
    cookie in cleartext to anyone on the network just by skipping the CLI.

    Args:
        host: Host to bind to.
        port: Port to bind to.
        config: Security configuration.
        show_token: Whether to issue a new access token and print it. False
            keeps the token on record: ``noust web start -d`` issues and prints
            one in the parent before forking, and issuing another that nobody
            sees would only retire the one the operator was just handed.
        insecure_http: Whether cleartext beyond loopback was accepted in so
            many words. Only ever True when the CLI's ``--insecure-http``
            flag was given.

    Raises:
        SecurityError: When HTTPS is required but no usable certificate is
            configured, when persistent state cannot be written, or when the
            bind address is reachable from another machine without TLS and
            without ``insecure_http``.
    """
    # Imported before the token is issued and printed, so a missing uvicorn
    # fails here rather than after the operator was handed a token.
    import uvicorn  # noqa: F401

    if config is None:
        config = SecurityConfig(host=host, port=port)
    else:
        config.host = host
        config.port = port

    if not config.require_https and not insecure_http and not is_loopback_host(config.host):
        raise SecurityError(
            f"Refusing to bind the Noust panel to {config.host} without TLS",
            details=(
                "The panel drives systemd, nginx and certbot as root, and over plain HTTP "
                "its access token and session cookie cross the network readable by anyone "
                "on the path.\n"
                "Pick one:\n"
                "  - keep it local: noust web start --host 127.0.0.1\n"
                "  - bring a certificate: --tls-cert CERT --tls-key KEY, or --self-signed\n"
                "  - accept cleartext in so many words: --insecure-http"
            ),
        )

    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None
    if config.require_https:
        ssl_certfile, ssl_keyfile = verify_tls_material(config)

    app = create_app(config)

    if show_token:
        master_token = get_token_manager().generate_master_token()
        scheme = "https" if ssl_certfile else "http"
        print("\n".join(startup_banner(master_token, banner_address(host), port, scheme)))
        print(flush=True)

    with _tunnels_closed_on_exit():
        _serve(_uvicorn_kwargs(app, host, port, ssl_certfile, ssl_keyfile))
