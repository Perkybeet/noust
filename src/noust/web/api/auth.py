# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Authentication endpoints.

Logging in sets a ``HttpOnly`` session cookie plus a readable CSRF cookie. The
session token is only returned in the response body when the caller explicitly
asks for it (``bearer: true``), which is what the CLI and automation do; the
browser never needs it, and a token the browser cannot read is a token an XSS
bug cannot steal.

There are two ways in. A person signs in with their account: username,
password and the code of their authenticator, answered with one uniform error
whatever was wrong (ENS op.acc.6.7). The master token still signs in too: it is
the whole console while the server has no account, the break-glass credential
once it has, and only account recovery under the ENS profile; every use of it
is on record. What either may do is decided by :mod:`noust.web.permissions`,
not here; the account-management endpoints are in
:mod:`noust.web.api.auth_accounts`.
"""

from __future__ import annotations

import ipaddress
import socket
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from noust import __version__
from noust.core.access import AccessStore
from noust.core.accounts import Account, AuthenticationFailed
from noust.core.accounts.local_login import LOCAL_METHODS, LocalLoginRefused, refuse_local_sign_in
from noust.core.accounts.model import AccountError
from noust.core.accounts.passkeys import PasskeyManager
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.server_text import ServerText, say
from noust.core.token_presets import TOKEN_PRESETS
from noust.core.totp import provisioning_uri
from noust.web.api.assistant_session import AssistantSession, session_assistant
from noust.web.api.auth_accounts import AccountInfo
from noust.web.api.auth_accounts import router as accounts_router
from noust.web.api.central import SessionCentral, session_central
from noust.web.api.deps import (
    NoustErrorRoute,
    caller_account,
    ensure_elevated,
    require_elevated,
)
from noust.web.api.first_start import FirstStart, session_first_start
from noust.web.api.identity_proof import ensure_first_factor_proof
from noust.web.auth import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    LEGACY_COOKIE_NAMES,
    SESSION_COOKIE_NAME,
    IssuedSession,
    account_id_of,
    actor_label,
    audit_event,
    bearer_token,
    get_audit_logger,
    get_client_ip,
    is_fleet,
    is_master,
    is_secure_request,
    record_auth_failure,
    require_auth,
    sign_in_lockout_key,
    signed_in_account_id,
    verify_credential,
)
from noust.web.auth.records import TOKEN_NEVER_HOLDS
from noust.web.permissions import ALL_PERMISSIONS, DESCRIPTIONS, Permission
from noust.web.permissions.access import AccessManager
from noust.web.permissions.enforce import ensure_notice_accepted, has_permission
from noust.web.permissions.roles import GRANT_COMPAT, role_table
from noust.web.permissions.team_roles import TENANT_PERMISSIONS
from noust.web.refusal import refusal
from noust.web.server import get_brute_force, get_token_manager

# The error boundary every other API router already has: without it a
# SecurityError from the two-factor manager would crash the route instead of
# answering 400 with the actionable half attached.
router = APIRouter(route_class=NoustErrorRoute)

#: Historical name of the auth dependency. Kept as an alias so the rest of the
#: API keeps working while there is exactly one implementation.
get_current_session = require_auth

#: The one answer to a refused account sign-in or confirmation, whatever was
#: wrong: naming it would tell a guesser which half of the credential was right.
INVALID_CREDENTIALS = say("signin.invalid_credentials")

#: The answer to a second step that is no longer open: spent, expired, or
#: presented from another address. Nothing to retry but the whole sign-in.
SIGN_IN_EXPIRED = say("signin.expired")

SECOND_FACTOR_PATH = "/api/auth/login/second-factor"


class LoginRequest(BaseModel):
    """
    Login request body: an account, or the master token.

    Attributes:
        username: The account's name, or the e-mail of the person it belongs
            to when that names exactly one account that may sign in. With
            it, ``password`` signs in as that person: at once for an account
            without a second factor (its session may only enrol one), with
            ``totp_code`` in the same request for a script, or through the
            second step (``second_factor`` in the answer) for the console.
        password: The account's password.
        token: The master access token, for the break-glass sign-in; ignored
            when ``username`` is given.
        bearer: Whether to also return the session token in the response, for
            clients without a cookie jar.
        totp_code: Second factor - a six-digit authenticator code or a backup
            code: the account's own, or the console's for the master token.
    """

    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    token: str | None = Field(default=None, max_length=512)
    bearer: bool = False
    totp_code: str | None = Field(default=None, max_length=64)


class SecondFactorStep(BaseModel):
    """
    The second step of an account's sign-in, opened by a right password.

    Attributes:
        challenge: What stands for the password in the second step: send it
            with the code to ``POST /api/auth/login/second-factor``, or with
            the passkey to ``POST /api/auth/passkeys/login``. Bound to the
            account and the address, single use.
        expires_in: Seconds it stays open.
        methods: The factors the account has, in the order to offer them:
            ``totp`` (an authenticator's code), ``passkey``, ``backup_code``.
    """

    challenge: str
    expires_in: int
    methods: list[str]


class LoginResponse(BaseModel):
    """
    Login response body.

    Attributes:
        success: True when a session was issued; False only when the answer
            is ``second_factor``: the password was right and the account's
            second factor comes next.
        expires_in: Session lifetime in seconds (0 before the second step).
        csrf_token: Token to echo in the ``X-Noust-CSRF`` header on mutations
            (empty before the second step).
        session_token: Session token, only present for ``bearer`` clients.
        account: The account signed in; None for the master token.
        grant: For the master token, how it holds the console: ``compat``
            (no account exists yet), ``break_glass`` or ``recovery``.
        previous_login_at: The sign-in before this one, ISO 8601 (ENS
            op.acc.6.r5.2: shown to the person right after they sign in).
        previous_login_ip: Where it came from.
        failures_since: Refused attempts on the account since then.
        last_failure_at: The latest of them, ISO 8601.
        last_failure_ip: Where it came from.
        mfa_required: The account must enrol an authenticator before
            anything else.
        notice_pending: The account must accept the usage notice before
            anything else.
        second_factor: The step still owed, when the password was right and
            the account has a second factor; everything else is empty then.
    """

    success: bool
    expires_in: int
    csrf_token: str
    session_token: str | None = None
    account: AccountInfo | None = None
    grant: str | None = None
    previous_login_at: str | None = None
    previous_login_ip: str | None = None
    failures_since: int | None = None
    last_failure_at: str | None = None
    last_failure_ip: str | None = None
    mfa_required: bool = False
    notice_pending: bool = False
    second_factor: SecondFactorStep | None = None


class SecondFactorRequest(BaseModel):
    """
    The second step of an account's sign-in.

    Attributes:
        challenge: ``second_factor.challenge`` from the password step.
        code: A six-digit authenticator code or a backup code.
        bearer: Also return the session token in the body, for clients
            without a cookie jar.
    """

    challenge: str = Field(max_length=128)
    code: str = Field(max_length=64)
    bearer: bool = False


class TokenInfo(BaseModel):
    """
    Session information.

    Attributes:
        valid: Whether the session is usable.
        expires_at: Expiry as a UNIX timestamp.
        session_id: Server-side session identifier.
    """

    valid: bool
    expires_at: float | None = None
    session_id: str | None = None


class SuccessResponse(BaseModel):
    """A bare confirmation, for an action with nothing else to report back."""

    success: bool
    message: str


class RevokedResponse(BaseModel):
    """Confirmation that one record - a session or an API token - was revoked."""

    success: bool
    revoked: str


class SessionEntry(BaseModel):
    """
    One live session, with no usable identifier in it.

    Attributes:
        sid_prefix: Leading characters of the session id - enough to name a
            row for revocation, useless for forging the cookie it belongs to.
        client_ip: Address the session was issued to.
        created_at: When the session was issued, as a UNIX timestamp.
        last_seen: Most recent activity, as a UNIX timestamp.
        expires_at: When the session stops being valid, as a UNIX timestamp.
        is_current: Whether this is the session the caller is using now.
        kind: ``account`` for a person's sign-in, ``master`` for the master
            token's.
        account_id: The account signed in, for an ``account`` session.
    """

    sid_prefix: str
    client_ip: str
    created_at: float
    last_seen: float
    expires_at: float
    is_current: bool
    kind: str = "master"
    account_id: int | None = None


class SessionsListResponse(BaseModel):
    """
    Every active session the caller may see.

    Attributes:
        active_sessions: Count of the sessions listed.
        current_session: The caller's own session id, unmasked - it is
            already the credential proving the request, unlike every other
            session's id, which only ever leaves as a prefix.
        sessions: One entry per live session, newest activity first.
    """

    active_sessions: int
    current_session: str | None
    sessions: list[SessionEntry]


class WebSocketTicket(BaseModel):
    """
    Single-use credential for opening a WebSocket.

    Attributes:
        ticket: The ticket value.
        expires_in: Ticket lifetime in seconds.
    """

    ticket: str
    expires_in: int


class NoticeInfo(BaseModel):
    """
    The rights-and-obligations notice an account has to accept.

    Attributes:
        text: The notice, as the operator wrote it.
        version: Its version, to send back when accepting it.
    """

    text: str
    version: str


class SessionInfo(BaseModel):
    """
    Bootstrap information the console reads before it knows anything else.

    Answered for an anonymous caller too, with ``authenticated=False``, so the
    console can decide between the sign-in screen and the shell from one
    request instead of treating a 401 as "maybe not logged in yet". An
    anonymous caller learns nothing about the server (ENS op.acc.6.7, G10):
    no hostname, no version, not whether a second factor is on - only the
    label the operator chose for the sign-in page, and, while the server has no
    account yet, that it has none and where the access token was shown
    (``first_start``): the one moment the token is how anybody gets in.

    Attributes:
        authenticated: Whether a usable credential was presented.
        scope: The credential's 3.0 scope, or None when unauthenticated.
        expires_at: Session expiry, ISO 8601, or None.
        elevated_until: End of the sudo-mode confirmation window, ISO 8601,
            or None when the session is not currently elevated.
        totp_enabled: Whether this credential's sign-in asks for a second
            factor: the account's own authenticator, or the console's for the
            master token. False for an anonymous caller.
        hostname: This machine's hostname, so an operator with several panels
            open can tell them apart; the operator's sign-in label (empty by
            default) for an anonymous caller.
        version: The installed Noust version; empty for an anonymous caller.
        csrf_header: Header name a mutation must echo the CSRF cookie in.
        csrf_cookie: Name of the readable CSRF cookie.
        central: This server's role and whether its sealed secrets are
            locked, so the console hides what a hub does not do and offers
            the unlock form; None for an anonymous caller.
        assistant: Whether the built-in assistant is on and this caller may use it, with the
            reason when not, so the console draws nothing when there is nothing to offer; None
            for an anonymous caller.
        login_label: What the operator chose to show on the sign-in page.
        account: The account signed in, or None.
        role: Its role, or the role a central forwarded.
        roles: Every role the account holds, in order; empty for a credential that is no account.
        grant: For the master token, how it holds the console.
        permissions: Everything the credential may do.
        mfa_required: The account must enrol an authenticator first.
        notice: The usage notice to accept first, when one is pending.
        accounts_exist: Whether this server has accounts; while it has none
            the console offers to create the first. An anonymous caller is only
            ever told ``false``, and only while that is so.
        first_start: For an anonymous caller, while the server has no account:
            where the access token was shown, so the sign-in opens on it and
            says where to find it. None for everyone else, and once there is an
            account.
        security_profile: ``ens-medium`` while an ENS framework is on, ``standard`` otherwise. It
            does not say which controls are on: ``GET /api/compliance`` does.
        idle_minutes: How long the session may go unused.
        elevation_factors: What the credential can confirm sudo mode with:
            ``totp``, ``passkey`` and ``backup_code`` for an account, those it
            has; for the master token ``totp`` and ``passkey`` when it has them,
            ``master_token`` while it has neither. Empty for an anonymous
            caller and for an account with no second factor, which cannot
            enter sudo mode.
        elevation_requires_password: Whether confirming with a code also asks
            for the account's password (``auth.sudo.require_password``, always
            where the control ``sudo_password`` is on). A passkey confirms on its own either way.
        elevation_idle_minutes: How long sudo mode stays open after the last
            elevated action.
        elevation_max_minutes: The longest it lasts from the confirmation.
    """

    authenticated: bool
    scope: str | None = None
    expires_at: str | None = None
    elevated_until: str | None = None
    totp_enabled: bool
    hostname: str
    version: str
    csrf_header: str = CSRF_HEADER_NAME
    csrf_cookie: str = CSRF_COOKIE_NAME
    central: SessionCentral | None = None
    assistant: AssistantSession | None = None
    login_label: str | None = None
    account: AccountInfo | None = None
    role: str | None = None
    roles: list[str] = Field(default_factory=list)
    grant: str | None = None
    permissions: list[str] = Field(default_factory=list)
    mfa_required: bool = False
    notice: NoticeInfo | None = None
    accounts_exist: bool | None = None
    first_start: FirstStart | None = None
    security_profile: str | None = None
    idle_minutes: int | None = None
    elevation_factors: list[str] = Field(default_factory=list)
    elevation_requires_password: bool = False
    elevation_idle_minutes: int | None = None
    elevation_max_minutes: int | None = None


class ElevateRequest(BaseModel):
    """
    Confirmation presented to enter sudo mode.

    Attributes:
        code: A TOTP code or a backup code: the account's own, or the
            console's for the master token when two-factor is enabled. For an
            account this is the whole confirmation, unless the sign-in policy
            asks for the password again (``auth.sudo.require_password``, always
            where the control ``sudo_password`` is on).
        password: The account's password. Required with the code only when the
            policy asks for it; ignored otherwise.
        token: The master token, for a master token session without two-factor.
    """

    code: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, max_length=1024)
    token: str | None = Field(default=None, max_length=512)


class ElevateResponse(BaseModel):
    """
    Result of a successful elevation.

    Attributes:
        elevated_until: End of the confirmation window, ISO 8601. It moves
            later while elevated actions are performed, up to the ceiling.
    """

    elevated_until: str


def _iso(timestamp: float | None) -> str | None:
    """
    Render a UNIX timestamp the way every session field on the wire does.

    Args:
        timestamp: A UNIX timestamp, or None.

    Returns:
        The ISO 8601 form in UTC, or None.
    """
    if timestamp is None:
        return None
    return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()


def login_failure(error: str, sentence: ServerText) -> HTTPException:
    """
    Build a 401 whose reason a client can branch on without parsing English.

    For the master token, ``error`` distinguishes a wrong token from a
    missing or wrong second factor: the token is a 256-bit secret, and
    saying it was right tells whoever holds it nothing new, while the
    console's two-step sign-in depends on it. For an account every refusal is
    ``invalid_credentials``. No answer counts down the attempts left: that
    is information for a guesser, not for the person (G10).
    :func:`~noust.web.api.deps.handle_http_exception` passes a ``detail``
    dict carrying ``error`` through unchanged.

    Args:
        error: Machine-readable reason - ``invalid_token``, ``totp_required``,
            ``passkey_required``, ``second_factor_required``, ``invalid_totp``
            or ``invalid_credentials``.
        sentence: What is said, a sentence of the server's catalog for the console to say in its
            own language.

    Returns:
        The exception to raise.
    """
    return refusal(401, sentence, error=error)


def master_has_passkeys() -> bool:
    """
    Report whether the master token has passkeys of its own.

    A passkey is the master token's second factor, as the console's TOTP is:
    once one exists, the token alone no longer signs in or confirms sudo mode.

    Returns:
        True when at least one passkey belongs to the master token.
    """
    return PasskeyManager().count(None) > 0


def _second_factor_required(
    totp_on: bool, passkeys_on: bool, field: str, *, elevate: bool = False
) -> tuple[str, ServerText]:
    """
    Say which second factor the master token has to add.

    Args:
        totp_on: Whether the console's TOTP is enabled.
        passkeys_on: Whether the master token has passkeys.
        field: The body field a TOTP or backup code goes in.
        elevate: Whether this is a sudo-mode confirmation.

    Returns:
        The error code - ``totp_required`` as before when TOTP is the only
        factor (clients branch on it), ``passkey_required`` when a passkey is,
        ``second_factor_required`` when either will do - and the sentence.
    """
    where = "/api/auth/passkeys/elevate" if elevate else "/api/auth/passkeys/login"
    if totp_on and not passkeys_on:
        return "totp_required", say("signin.second_factor_code", field=field)
    if passkeys_on and not totp_on:
        return "passkey_required", say("signin.second_factor_passkey", where=where)
    return "second_factor_required", say("signin.second_factor_either", field=field, where=where)


def _printable(value: str | None, limit: int = 64) -> str:
    """
    Reduce text a stranger typed to something safe to put in the audit log.

    Args:
        value: The text.
        limit: Longest result.

    Returns:
        The text without control characters, cut at ``limit``.
    """
    return "".join(char for char in (value or "") if char.isprintable())[:limit]


def expire_legacy_cookies(response: Response) -> None:
    """
    Expire the cookies a console from before 4.0 set.

    They are never read, so a browser that held them signs in once; expiring them at the
    sign-in and the sign-out is what stops two dead cookies riding on every request.

    Args:
        response: The response being returned to the browser.
    """
    for name in LEGACY_COOKIE_NAMES:
        response.delete_cookie(name, path="/")


def set_session_cookies(response: Response, session: IssuedSession, secure: bool) -> None:
    """
    Attach the session and CSRF cookies to a response.

    Args:
        response: The response being returned to the browser.
        session: The issued session.
        secure: Whether to mark the cookies ``Secure``.
    """
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session.token,
        max_age=session.max_age,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )
    # Readable on purpose: the SPA has to copy it into the CSRF header. Its
    # value is useless without the HttpOnly session cookie.
    response.set_cookie(
        CSRF_COOKIE_NAME,
        session.csrf_token,
        max_age=session.max_age,
        httponly=False,
        samesite="strict",
        secure=secure,
        path="/",
    )
    expire_legacy_cookies(response)


def _signed_in(session: dict[str, Any]) -> Account | None:
    """
    Read the account a payload signed in as.

    Args:
        session: The authenticated payload.

    Returns:
        The account, or None for any credential that is not an account's
        session.
    """
    account_id = signed_in_account_id(session)
    return None if account_id is None else get_token_manager().accounts.get(account_id)


def _whose_sign_in(session: dict[str, Any]) -> Account | None:
    """
    Whose sign-in a caller manages: its second factor, its backup codes, its sudo mode.

    Args:
        session: The authenticated payload.

    Returns:
        The account signed in, or None for the master token, whose sign-in is the console's.

    Raises:
        PermissionError: 403 ``callers.person_only`` for an API token or a central: it acts for
            somebody and has no sign-in of its own, and it is not the master token.
        AccountNotFoundError: When the account is gone.
    """
    account_id = signed_in_account_id(session)
    if account_id is not None:
        return get_token_manager().accounts.require_id(account_id)
    if is_master(session):
        return None
    raise NoustPermissionError.from_text(say("callers.person_only"))


@router.post("/login", response_model=LoginResponse)
def login(request: Request, response: Response, body: LoginRequest) -> LoginResponse:
    """
    Exchange an account's credentials, or the master token, for a session.

    Args:
        request: The incoming request.
        response: Response used to set the session cookies.
        body: The login payload.

    Returns:
        The login result, with what happened since the account's last sign-in.

    Raises:
        HTTPException: 401. For an account, ``invalid_credentials`` whatever
            was wrong. For the master token, ``invalid_token`` when it is
            wrong, ``totp_required``, ``passkey_required`` or
            ``second_factor_required`` when a required second factor is
            missing, ``invalid_totp`` when it is wrong. A client locked out
            by too many attempts never reaches this handler:
            ``SecurityMiddleware`` answers 429 with ``locked_out`` first.
    """
    if body.username is not None:
        return _account_login(request, response, body)
    return _master_login(request, response, body)


def refuse_locked_sign_in(key: str, client_ip: str, path: str) -> None:
    """
    Refuse a sign-in whose lockout key is locked, when the middleware could not.

    ``SecurityMiddleware`` refuses a locked-out address before any handler
    runs. From an address many people share, a sign-in is counted per address
    and name (:func:`~noust.web.auth.sign_in_lockout_key`), which only the
    handler reads, so it is refused here, in the same words.

    Args:
        key: The attempt's lockout key.
        client_ip: The resolved client address.
        path: The route, for the audit record.

    Raises:
        HTTPException: 429 ``locked_out`` with ``Retry-After``.
    """
    if key == client_ip:
        return
    brute_force = get_brute_force()
    if not brute_force.is_locked(key):
        return
    remaining = brute_force.get_lockout_remaining(key)
    audit = get_audit_logger()
    if audit is not None:
        audit.record(
            action="auth.lockout",
            result="locked",
            client_ip=client_ip,
            resource=path,
            detail=f"locked for {remaining} seconds (this address and name)",
        )
    raise refusal(
        429,
        say("signin.locked_out", seconds=remaining),
        error="locked_out",
        headers={"Retry-After": str(remaining)},
    )


def second_factor_methods(account: Account) -> list[str]:
    """
    Name the second factors an account can finish a sign-in with.

    Args:
        account: The account.

    Returns:
        ``totp``, ``passkey`` and ``backup_code``, those it has, in that order.
    """
    methods = []
    if account.totp_enabled:
        methods.append("totp")
    if account.passkeys > 0:
        methods.append("passkey")
    if account.backup_codes_remaining > 0:
        methods.append("backup_code")
    return methods


def elevation_factors(account: Account | None) -> list[str]:
    """
    Name what a credential can confirm sudo mode with.

    The one answer the session endpoint gives the console, so its "Confirm
    it's you" dialog asks for exactly what the endpoints behind it accept.

    Args:
        account: The account signed in, or None for the master token.

    Returns:
        For an account, :func:`second_factor_methods`; an account without a
        second factor has none and cannot enter sudo mode. For the master
        token, ``totp`` and ``passkey`` as it has them, ``master_token`` while
        it has neither.
    """
    if account is not None:
        return second_factor_methods(account)
    methods = []
    if get_token_manager().totp_enabled():
        methods.append("totp")
    if master_has_passkeys():
        methods.append("passkey")
    return methods or ["master_token"]


#: The sign-ins whose first factor is somebody else's word for who the person is (an identity
#: provider, a directory): the account's own second factor still follows.
EXTERNAL_VIAS = ("oidc", "ldap", "saml")


def external_event(via: str) -> str:
    """
    Args:
        via: How the first step was proved: ``password``, or one of :data:`EXTERNAL_VIAS`.

    Returns:
        The audit event that sign-in is recorded under.
    """
    return f"auth.{via}.login" if via in EXTERNAL_VIAS else "auth.login"


def external_sign_in(
    request: Request,
    response: Response,
    account: Account,
    *,
    via: str,
    detail: str,
    bearer: bool,
) -> LoginResponse:
    """
    Take a person their identity provider or directory vouched for to the rest of the sign-in.

    An account with a second factor is answered the step it owes (``second_factor``); one without
    is signed in, its session fit only to enrol one. The one ending shared by every sign-in that
    is not a password, so none of them can be a way around the second factor.

    Args:
        request: The request.
        response: Response used to set the session cookies.
        account: The account the person resolved to.
        via: ``oidc``, ``ldap`` or ``saml``.
        detail: The audit sentence.
        bearer: Also return the session token in the body.

    Returns:
        The login result.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    if account.has_mfa:
        challenge, expires_in = token_manager.issue_login_challenge(account.id, client_ip, via=via)
        return LoginResponse(
            success=False,
            expires_in=0,
            csrf_token="",
            second_factor=SecondFactorStep(
                challenge=challenge,
                expires_in=expires_in,
                methods=second_factor_methods(account),
            ),
        )
    return account_signed_in(
        request,
        response,
        account,
        bearer=bearer,
        auth_method=via,
        event=external_event(via),
        detail=detail,
        lockout_key=client_ip,
    )


def account_signed_in(
    request: Request,
    response: Response,
    account: Account,
    *,
    bearer: bool,
    auth_method: str,
    event: str,
    detail: str,
    lockout_key: str,
) -> LoginResponse:
    """
    Issue an account's session once every step of its sign-in passed.

    The one ending of an account's sign-in, whichever way it came: password
    and code in one request, the second step, or a passkey.

    Args:
        request: The request.
        response: Response used to set the session cookies.
        account: The account.
        bearer: Also return the session token in the body.
        auth_method: How it signed in, kept on the session.
        event: The audit event: ``auth.login`` or ``auth.passkey.login``.
        detail: The audit sentence.
        lockout_key: What its failures were counted under, cleared now.

    Returns:
        The login result, with what happened since the account's last sign-in.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    if auth_method in LOCAL_METHODS:
        # The chokepoint of every way in: a passkey, or a password and its code in two steps.
        ensure_local_sign_in(account, client_ip=client_ip, event=event)
    record = token_manager.accounts.record_login(account.id, client_ip)
    get_brute_force().record_success(lockout_key)
    session = token_manager.create_session(
        client_ip, account_id=account.id, auth_method=auth_method
    )
    set_session_cookies(response, session, secure=is_secure_request(request))
    fields = token_manager.account_fields(record.account)
    audit_event(
        event,
        "success",
        client_ip=client_ip,
        session=fields,
        target=f"account:{account.username}",
        detail=detail,
    )
    return LoginResponse(
        success=True,
        expires_in=session.max_age,
        csrf_token=session.csrf_token,
        session_token=session.token if bearer else None,
        account=AccountInfo.of(record.account),
        previous_login_at=_iso(record.previous_login_at),
        previous_login_ip=record.previous_login_ip,
        failures_since=record.failures_since,
        last_failure_at=_iso(record.last_failed_at),
        last_failure_ip=record.last_failed_ip,
        mfa_required=bool(fields["mfa_pending"]),
        notice_pending=bool(fields["notice_pending"]),
    )


def _refused_sign_in(
    exc: AuthenticationFailed,
    *,
    client_ip: str,
    name: str,
    lockout_key: str,
    path: str,
    event: str = "auth.login",
) -> HTTPException:
    """
    Count and audit a refused account sign-in, and build its one answer.

    Args:
        exc: The refusal, whose reason goes to the audit log only.
        client_ip: Where it came from.
        name: What the attempt named, printable, for the audit log.
        lockout_key: What the address's count is kept under.
        path: The route.
        event: The audit event: ``auth.login``, or ``auth.oidc.login`` for the
            second step of a single sign-in.

    Returns:
        The 401 ``invalid_credentials`` to raise.
    """
    # The address is counted like any wrong credential, before the account:
    # an attacker spraying names runs out at the address first, and a
    # person's account is not locked by somebody else's guesses as fast.
    get_brute_force().record_failure(lockout_key)
    step = " at the second step" if path == SECOND_FACTOR_PATH else ""
    audit_event(
        event,
        "failure",
        client_ip=client_ip,
        target=f"account:{name}",
        detail=f"account sign-in refused{step}: {exc.reason}",
    )
    _audit_lock(exc, client_ip, name)
    return login_failure("invalid_credentials", INVALID_CREDENTIALS)


def _audit_lock(exc: AuthenticationFailed, client_ip: str, name: str) -> None:
    """
    Record that a refusal locked the account, when it did.

    Args:
        exc: The refusal.
        client_ip: Where it came from.
        name: The account, as the attempt named it.
    """
    if not exc.locked_now:
        return
    policy = get_token_manager().policy()
    audit_event(
        "auth.lockout",
        "warning",
        client_ip=client_ip,
        target=f"account:{name}",
        detail=(
            f"account locked for {policy.lockout_minutes} minutes after "
            f"{policy.lockout_threshold} refused sign-ins"
        ),
    )


def ensure_local_sign_in(account: Account, *, client_ip: str, event: str = "auth.login") -> None:
    """
    Refuse a password or passkey sign-in on a server that turned them off (I-23).

    Asked once the credential has proved right, so a wrong guess is answered as
    always and nothing is learnt about which accounts are exempt.

    Args:
        account: The account that proved its password or its passkey.
        client_ip: Where the attempt came from.
        event: The audit event of the sign-in.

    Raises:
        HTTPException: 403 ``local_login_disabled`` when the account may only
            sign in through the identity provider.
    """
    try:
        refuse_local_sign_in(account)
    except LocalLoginRefused as exc:
        audit_event(
            event,
            "failure",
            client_ip=client_ip,
            target=f"account:{account.username}",
            detail="password and passkey sign-in is turned off; the account is not exempt",
        )
        raise HTTPException(
            status_code=403,
            detail={
                "error": "local_login_disabled",
                "detail": exc.message,
                "hint": exc.details,
                "fields": None,
            },
        ) from exc


def _account_login(request: Request, response: Response, body: LoginRequest) -> LoginResponse:
    """
    Sign a person in with their account: the password step, and for a script the code with it.

    Args:
        request: The incoming request.
        response: Response used to set the session cookies.
        body: The login payload, with ``username``.

    Returns:
        The login result; for an account with a second factor and no code in
        the request, ``success=False`` and the ``second_factor`` step to take.

    Raises:
        HTTPException: 401 ``invalid_credentials`` for any refusal; 429
            ``locked_out`` for an address and name locked out.
    """
    token_manager = get_token_manager()
    accounts = token_manager.accounts
    client_ip = get_client_ip(request)
    name = _printable(body.username)
    lockout_key = sign_in_lockout_key(client_ip, body.username or "")
    refuse_locked_sign_in(lockout_key, client_ip, "/api/auth/login")
    code = (body.totp_code or "").strip()
    try:
        account = accounts.authenticate_password(
            body.username or "", body.password or "", client_ip=client_ip
        )
        if account.has_mfa and code:
            account = accounts.complete_second_factor(account.id, code, client_ip=client_ip)
    except AuthenticationFailed as exc:
        raise _refused_sign_in(
            exc,
            client_ip=client_ip,
            name=name,
            lockout_key=lockout_key,
            path="/api/auth/login",
        ) from exc

    ensure_local_sign_in(account, client_ip=client_ip)
    if account.has_mfa and not code:
        # Not a failure and not a sign-in: the password was right, and the
        # step it opens is worth nothing without the account's own factor.
        challenge, expires_in = token_manager.issue_login_challenge(account.id, client_ip)
        return LoginResponse(
            success=False,
            expires_in=0,
            csrf_token="",
            second_factor=SecondFactorStep(
                challenge=challenge,
                expires_in=expires_in,
                methods=second_factor_methods(account),
            ),
        )

    return account_signed_in(
        request,
        response,
        account,
        bearer=body.bearer,
        auth_method="password",
        event="auth.login",
        detail="signed in with a password" + (" and a second factor" if account.has_mfa else ""),
        lockout_key=lockout_key,
    )


@router.post("/login/second-factor", response_model=LoginResponse)
def login_second_factor(
    request: Request, response: Response, body: SecondFactorRequest
) -> LoginResponse:
    """
    Finish an account's sign-in with its second factor: the step a right password opened.

    The challenge stands for the password, so it is not sent again. A wrong
    code is counted by the account's lockout exactly as a wrong password is,
    and by the address's; the step takes a few wrong codes, then is spent.

    Args:
        request: The incoming request.
        response: Response used to set the session cookies.
        body: The challenge and the code.

    Returns:
        The login result.

    Raises:
        HTTPException: 401 ``sign_in_expired`` when the step is spent,
            expired or from another address; ``invalid_totp`` for a wrong
            code; ``invalid_credentials`` when the account can no longer
            sign in (it was locked or disabled meanwhile). 429 ``locked_out``.
    """
    token_manager = get_token_manager()
    accounts = token_manager.accounts
    client_ip = get_client_ip(request)
    account_id = token_manager.login_challenge_account(body.challenge, client_ip)
    account = accounts.get(account_id) if account_id is not None else None
    if account is None:
        raise login_failure("sign_in_expired", SIGN_IN_EXPIRED)
    # What opened this step: a password, or an identity provider's answer. The
    # second factor is the same either way; what the audit trail and the
    # session say about the first is not.
    via = token_manager.login_challenge_via(body.challenge)
    event = external_event(via)
    lockout_key = sign_in_lockout_key(client_ip, account.username)
    refuse_locked_sign_in(lockout_key, client_ip, SECOND_FACTOR_PATH)
    try:
        account = accounts.complete_second_factor(account.id, body.code, client_ip=client_ip)
    except AuthenticationFailed as exc:
        if exc.reason != "bad_code" or exc.locked_now:
            # Locked or disabled: nothing this step can still finish.
            token_manager.spend_login_challenge(body.challenge)
            raise _refused_sign_in(
                exc,
                client_ip=client_ip,
                name=account.username,
                lockout_key=lockout_key,
                path=SECOND_FACTOR_PATH,
                event=event,
            ) from exc
        token_manager.fail_login_challenge(body.challenge)
        record_auth_failure(
            client_ip, "/api/auth/login/second-factor", "totp", lockout_key=lockout_key
        )
        audit_event(
            event,
            "failure",
            client_ip=client_ip,
            target=f"account:{account.username}",
            detail="account sign-in refused at the second step: bad_code",
        )
        raise login_failure("invalid_totp", say("signin.invalid_totp")) from exc

    if not token_manager.spend_login_challenge(body.challenge):
        # Another request finished this step first: one step, one session.
        raise login_failure("sign_in_expired", SIGN_IN_EXPIRED)
    return account_signed_in(
        request,
        response,
        account,
        bearer=body.bearer,
        auth_method=via,
        event=event,
        detail=(
            "signed in through an identity provider and a second factor"
            if via in EXTERNAL_VIAS
            else "signed in with a password and a second factor, in two steps"
        ),
        lockout_key=lockout_key,
    )


def _master_login(request: Request, response: Response, body: LoginRequest) -> LoginResponse:
    """
    Sign in with the master token: the whole console, break-glass or recovery.

    Args:
        request: The incoming request.
        response: Response used to set the session cookies.
        body: The login payload, with ``token``.

    Returns:
        The login result.

    Raises:
        HTTPException: 401 ``invalid_token``, ``totp_required`` or
            ``invalid_totp``.
    """
    token_manager = get_token_manager()
    brute_force = get_brute_force()
    audit = get_audit_logger()
    client_ip = get_client_ip(request)
    lockout_key = sign_in_lockout_key(client_ip, None)
    refuse_locked_sign_in(lockout_key, client_ip, "/api/auth/login")

    if not token_manager.verify_master_token(body.token or ""):
        brute_force.record_failure(lockout_key)
        if audit:
            audit.record(
                action="auth.login",
                result="failure",
                client_ip=client_ip,
                resource="/api/auth/login",
                detail="invalid master token",
            )
        raise login_failure("invalid_token", say("signin.invalid_token"))

    totp_on = token_manager.totp_enabled()
    passkeys_on = master_has_passkeys()
    if totp_on or passkeys_on:
        code = (body.totp_code or "").strip()
        if not code or not totp_on:
            # Not counted by the lockout: an absent code is a client that does
            # not know the second factor exists, not a guess at it. With only
            # a passkey, the token alone no longer signs in (spec §2.4): the
            # passkey does, on its own, at /api/auth/passkeys/login.
            if audit:
                audit.record(
                    action="auth.login",
                    result="failure",
                    client_ip=client_ip,
                    resource="/api/auth/login",
                    detail="second factor required but not presented",
                )
            raise login_failure(*_second_factor_required(totp_on, passkeys_on, "totp_code"))
        if not token_manager.verify_second_factor(code, purpose="login"):
            # The same chokepoint that counts a bad master token: a wrong
            # second factor is a credential guess, and it must not have its
            # own, softer counter.
            record_auth_failure(client_ip, "/api/auth/login", "totp", lockout_key=lockout_key)
            raise login_failure("invalid_totp", say("signin.invalid_totp"))

    brute_force.record_success(lockout_key)
    session = token_manager.create_session(client_ip)
    set_session_cookies(response, session, secure=is_secure_request(request))
    grant = token_manager.master_grant()

    if audit:
        audit.record(
            action="auth.login",
            result="success",
            client_ip=client_ip,
            actor=actor_label({"sid": session.session_id}),
            resource="/api/auth/login",
        )
    # Every use of the master token is on record as a warning (spec §2.2):
    # it is the credential of whoever holds root here, not of a person.
    audit_event(
        "auth.break_glass",
        "warning",
        client_ip=client_ip,
        session={"sid": session.session_id},
        target="/api/auth/login",
        detail=(
            "the master token signed in; no account exists yet - create one with "
            "'noust user create NAME --role admin'"
            if grant == GRANT_COMPAT
            else f"the master token signed in ({grant}); people should use their accounts"
        ),
    )

    return LoginResponse(
        success=True,
        expires_in=session.max_age,
        csrf_token=session.csrf_token,
        session_token=session.token if body.bearer else None,
        grant=grant,
    )


@router.get("/session", response_model=SessionInfo)
def get_session_info(request: Request) -> SessionInfo:
    """
    Report whether the caller is signed in, without demanding that they are.

    Every other endpoint under ``/api`` requires ``require_auth`` and answers
    401 to an anonymous caller; this one exists so the console has something
    to call before it knows which of those two things it is. A caller that
    presents nothing is not guessing anything and is not counted. A caller
    that presents a credential is checked exactly as ``require_auth`` checks
    one, through :func:`~noust.web.auth.verify_credential`, and a wrong one is
    counted towards the lockout: the answer here says whether the value was
    the master token, so without counting this was a guessing oracle with no
    limit. A session cookie this server signed but that has since expired is
    not a guess and is not counted.

    Args:
        request: The incoming request.

    Returns:
        The session's bootstrap information; for no credential, or an expired
        or revoked one, ``authenticated=False`` and the sign-in label only.
    """
    token_manager = get_token_manager()
    policy = token_manager.policy()
    client_ip = get_client_ip(request)
    bearer = bearer_token(request)
    credential = bearer or request.cookies.get(SESSION_COOKIE_NAME)
    session = (
        verify_credential(
            credential,
            client_ip,
            resource="/api/auth/session",
            source="bearer" if bearer else "cookie",
            connection=request,
        )
        if credential
        else None
    )

    if session is None:
        has_accounts = token_manager.accounts_exist()
        return SessionInfo(
            authenticated=False,
            totp_enabled=False,
            hostname=policy.login_label,
            version="",
            login_label=policy.login_label or None,
            accounts_exist=None if has_accounts else False,
            first_start=session_first_start(has_accounts),
        )

    account = _signed_in(session)
    notice_version = policy.notice_version
    notice = (
        NoticeInfo(text=policy.notice_text.strip(), version=notice_version)
        if session.get("notice_pending") and notice_version
        else None
    )
    return SessionInfo(
        authenticated=True,
        scope=session.get("scope"),
        expires_at=_iso(session.get("expires_at") or session.get("exp")),
        elevated_until=_iso(session.get("elevated_until")),
        totp_enabled=account.has_mfa if account is not None else token_manager.totp_enabled(),
        hostname=socket.gethostname(),
        version=__version__,
        central=session_central(),
        assistant=session_assistant(session),
        login_label=policy.login_label or None,
        account=AccountInfo.of(account) if account is not None else None,
        role=session.get("role"),
        roles=list(session.get("roles") or ()),
        grant=session.get("grant"),
        permissions=sorted(session.get("permissions") or ()),
        mfa_required=bool(session.get("mfa_pending")),
        notice=notice,
        accounts_exist=token_manager.accounts_exist(),
        security_profile=policy.profile,
        idle_minutes=policy.idle_minutes,
        elevation_factors=(elevation_factors(account) if session.get("type") == "session" else []),
        elevation_requires_password=(
            account is not None and policy.sudo_require_password and account.has_password
        ),
        elevation_idle_minutes=policy.sudo_idle_minutes,
        elevation_max_minutes=policy.sudo_max_minutes,
    )


@router.post("/elevate", response_model=ElevateResponse)
def elevate(
    request: Request, body: ElevateRequest, session: dict[str, Any] = Depends(require_auth)
) -> ElevateResponse:
    """
    Confirm the caller's identity again, opening sudo mode.

    D5: deleting an application, a database, a service or a site, writing raw
    configuration or a unit file, running a write against a database console,
    revealing a ``.env`` in clear, issuing an API token and turning
    two-factor authentication off all require a cookie session to have
    called this recently; see :func:`noust.web.api.deps.require_elevated`.

    The window stays open while it is used: it ends ``auth.sudo.idle_minutes``
    after the last elevated action, and never later than
    ``auth.sudo.max_minutes`` after this confirmation
    (:meth:`noust.web.auth.TokenManager.extend_elevation`).

    A session already proved the account's password and second factor when it
    signed in, so an account confirms with one factor: a code from its
    authenticator or a backup code here, or a passkey at
    ``/api/auth/passkeys/elevate``. The password is asked as well only when
    the policy says so (``auth.sudo.require_password``, always where the
    control ``sudo_password`` is on). An account without a second factor cannot enter sudo mode. The
    master token confirms as it signs in: the console's two-factor code when
    that is enabled, the master token otherwise. A wrong factor is counted by
    the same lockout a login failure is, through the same chokepoint.

    Args:
        request: The incoming request.
        body: The factors.
        session: The authenticated session being elevated.

    Returns:
        The new elevation deadline.

    Raises:
        HTTPException: 401 with ``error`` ``invalid_totp`` (an account's
            wrong code), ``totp_required`` (an account's missing one) or
            ``invalid_credentials`` (an account that must give its password
            too, whatever was wrong) for an account; ``totp_required``,
            ``invalid_totp`` or ``invalid_token`` for the master token, when
            the factors do not verify; 403 ``notice_required`` before the
            usage notice is accepted.
    """
    # Sudo mode is standing power over everything destructive: not before
    # the usage notice is accepted, though elevating is one's own business.
    ensure_notice_accepted(session)
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)

    account = _whose_sign_in(session)
    if account is not None:
        if not account.has_mfa:
            raise AccountError.from_text(say("signin.sudo_mode_needs_second"))
        if token_manager.policy().sudo_require_password:
            if not account.has_password:
                raise AccountError.from_text(say("signin.sudo_mode_asks_account"))
            _confirm_with_password_and_code(account, body, session, client_ip)
            factor = "the password and a code"
        else:
            _confirm_with_code(account, body, session, client_ip)
            factor = "a code"
    elif token_manager.totp_enabled():
        code = (body.code or "").strip()
        if not code:
            raise login_failure(
                *_second_factor_required(True, master_has_passkeys(), "code", elevate=True)
            )
        if not token_manager.verify_second_factor(code, purpose="elevate"):
            record_auth_failure(client_ip, "/api/auth/elevate", "totp")
            raise login_failure("invalid_totp", say("signin.invalid_totp"))
        factor = "the console's two-factor code"
    elif master_has_passkeys():
        # The token is accepted only while no second factor exists, as with
        # TOTP: a passkey confirms at /api/auth/passkeys/elevate.
        raise login_failure(*_second_factor_required(False, True, "code", elevate=True))
    elif not token_manager.verify_master_token(body.token or ""):
        record_auth_failure(client_ip, "/api/auth/elevate", "master_token")
        raise login_failure("invalid_token", say("signin.invalid_token"))
    else:
        factor = "the master token"

    elevated_until = token_manager.elevate(str(session.get("sid")))

    audit_event(
        "auth.elevate",
        "success",
        client_ip=client_ip,
        session=session,
        target="/api/auth/elevate",
        detail=f"confirmed with {factor}",
    )
    return ElevateResponse(elevated_until=_iso(elevated_until) or "")


def _confirm_with_code(
    account: Account, body: ElevateRequest, session: dict[str, Any], client_ip: str
) -> None:
    """
    Confirm sudo mode for an account with its second factor alone.

    The sign-in already proved the password, so asking it again was friction
    without a second proof. The code goes through
    :meth:`~noust.core.accounts.AccountManager.complete_second_factor`, the
    chokepoint a sign-in's second step uses: a wrong code counts towards the
    account's lockout exactly as a wrong password does, and an authenticator
    code is not accepted twice for sudo mode.

    Args:
        account: The signed-in account, known to have a second factor.
        body: The request; its ``code`` is what is checked.
        session: The authenticated payload, for the audit record.
        client_ip: Where the request came from.

    Raises:
        HTTPException: 401 ``totp_required`` when no code was sent (a client
            that does not know what is asked is not a guess, so it is not
            counted); ``invalid_totp`` for a wrong code; ``invalid_credentials``
            when the account can no longer sign in.
    """
    code = (body.code or "").strip()
    if not code:
        raise login_failure("totp_required", say("signin.enter_code"))
    try:
        get_token_manager().accounts.complete_second_factor(
            account.id, code, client_ip=client_ip, purpose="elevate"
        )
    except AuthenticationFailed as exc:
        record_auth_failure(client_ip, "/api/auth/elevate", "totp")
        audit_event(
            "auth.elevate",
            "failure",
            client_ip=client_ip,
            session=session,
            target="/api/auth/elevate",
            detail=f"confirmation refused: {exc.reason}",
        )
        _audit_lock(exc, client_ip, account.username)
        if exc.reason == "bad_code":
            raise login_failure("invalid_totp", say("signin.invalid_totp")) from exc
        raise login_failure("invalid_credentials", INVALID_CREDENTIALS) from exc


def _confirm_with_password_and_code(
    account: Account, body: ElevateRequest, session: dict[str, Any], client_ip: str
) -> None:
    """
    Confirm sudo mode for an account with its password and a code.

    What the policy asks for when ``auth.sudo.require_password`` is on, which
    the ENS profile always does. Whatever was wrong is the one answer, so a
    guesser learns nothing about which half was right.

    Args:
        account: The signed-in account, known to have a second factor.
        body: The request; its ``password`` and ``code`` are checked.
        session: The authenticated payload, for the audit record.
        client_ip: Where the request came from.

    Raises:
        HTTPException: 401 ``invalid_credentials`` when either is wrong.
    """
    accounts = get_token_manager().accounts
    password_ok = accounts.verify_password(account.id, body.password or "", client_ip=client_ip)
    code_ok = password_ok and accounts.verify_second_factor(
        account.id, body.code or "", purpose="elevate"
    )
    if code_ok:
        return
    if password_ok:
        accounts.record_failure(account.id, client_ip)
    record_auth_failure(client_ip, "/api/auth/elevate", "password")
    audit_event(
        "auth.elevate",
        "failure",
        client_ip=client_ip,
        session=session,
        target="/api/auth/elevate",
        detail="confirmation refused: the password or the code did not match",
    )
    raise login_failure("invalid_credentials", INVALID_CREDENTIALS)


@router.post("/logout", response_model=SuccessResponse)
def logout(
    request: Request, response: Response, session: dict[str, Any] = Depends(require_auth)
) -> SuccessResponse:
    """
    Revoke the current session and clear its cookies.

    Args:
        request: The incoming request.
        response: Response used to clear the cookies.
        session: The authenticated session.

    Returns:
        A confirmation payload.
    """
    token_manager = get_token_manager()
    session_id = session.get("sid")

    if session_id and session.get("type") == "session":
        token_manager.revoke_session(session_id)

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    expire_legacy_cookies(response)

    audit_event(
        "auth.logout",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/logout",
    )
    return SuccessResponse(success=True, message="Logged out successfully")


@router.get("/verify", response_model=TokenInfo)
async def verify_token(session: dict[str, Any] = Depends(require_auth)) -> TokenInfo:
    """
    Report whether the presented credential is still valid.

    Args:
        session: The authenticated session.

    Returns:
        Session information.
    """
    return TokenInfo(
        valid=True,
        expires_at=session.get("expires_at") or session.get("exp"),
        session_id=session.get("sid"),
    )


@router.post("/ws-ticket", response_model=WebSocketTicket)
def create_ws_ticket(
    request: Request, session: dict[str, Any] = Depends(require_auth)
) -> WebSocketTicket:
    """
    Issue a single-use ticket for opening a WebSocket.

    Browsers cannot set headers on a WebSocket handshake, so clients that
    cannot rely on cookies use this instead of putting a long-lived token in a
    query string that proxies and access logs record.

    Any credential may ask: a session, the master token or an API token. The
    ticket redeems as that same credential, with its permissions, and only
    while it is still valid - see
    :meth:`noust.web.auth.TokenManager.consume_ws_ticket`.

    Args:
        request: The incoming request.
        session: The authenticated session.

    Returns:
        The ticket and its lifetime.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    ticket, expires_in = token_manager.issue_ws_ticket(str(session.get("sid")), client_ip)

    audit_event(
        "auth.ws_ticket",
        "success",
        client_ip=client_ip,
        session=session,
        target="/api/auth/ws-ticket",
    )
    return WebSocketTicket(ticket=ticket, expires_in=expires_in)


def _sessions_scope(session: dict[str, Any], *, ending: bool = False) -> int | None:
    """
    Whose sessions a caller manages from the session endpoints.

    Args:
        session: The authenticated payload.
        ending: Whether sessions are being ended, which a token that does not govern accounts
            does to nobody, its owner included: a token that only reads does not sign its owner
            out of their browsers.

    Returns:
        The account's id for a person without ``accounts.manage`` (their own sessions only), and
        for their token when it only reads; None - every session, as in 3.0 - for the master
        token and for whoever governs accounts.

    Raises:
        PermissionError: 403 ``callers.person_only`` for a credential that manages none.
    """
    if is_master(session) or has_permission(session, Permission.ACCOUNTS_MANAGE):
        return None
    account_id = signed_in_account_id(session) if ending else account_id_of(session)
    if account_id is None:
        raise NoustPermissionError.from_text(say("callers.person_only"))
    return account_id


@router.get("/sessions", response_model=SessionsListResponse)
def get_sessions(session: dict[str, Any] = Depends(require_auth)) -> SessionsListResponse:
    """
    Report the active sessions: a person's own, or all of them for whoever
    governs accounts and for the master token.

    Only a truncated prefix of each session id is included: enough to name a
    row for ``DELETE /api/auth/sessions/{sid_prefix}``, useless for forging
    the cookie it belongs to.

    Args:
        session: The authenticated session.

    Returns:
        The count, the caller's session id, and one entry per live session
        with its address, birth, last activity and expiry.
    """
    token_manager = get_token_manager()
    current = session.get("sid") if session.get("type") == "session" else None
    entries = token_manager.list_sessions(current, _sessions_scope(session))
    return SessionsListResponse(
        active_sessions=len(entries),
        current_session=session.get("sid"),
        sessions=[SessionEntry(**entry) for entry in entries],
    )


# Synchronous so the settings screen's "Sign out everywhere" adapter can call
# it directly; FastAPI runs it in a threadpool either way. Declared before the
# parametrised sibling, the way every router here orders its routes.
@router.post("/sessions/revoke-all", response_model=SuccessResponse)
def revoke_all_sessions(
    request: Request, response: Response, session: dict[str, Any] = Depends(require_auth)
) -> SuccessResponse:
    """
    Revoke every session, including the caller's: a person's own sessions,
    every session for the master token. A token does it only when it governs
    accounts, and then to its owner's.

    Args:
        request: The incoming request.
        response: Response used to clear the caller's cookies.
        session: The authenticated session.

    Returns:
        A confirmation payload.

    Raises:
        PermissionError: 403 ``callers.person_only`` for a token that does not govern accounts.
    """
    token_manager = get_token_manager()
    _sessions_scope(session, ending=True)
    account_id = account_id_of(session)
    if account_id is None:
        token_manager.revoke_all_sessions()
    else:
        token_manager.sessions.revoke_account(account_id)

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    expire_legacy_cookies(response)

    audit_event(
        "auth.revoke_all",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/sessions/revoke-all",
        detail="every session" if account_id is None else "every session of the account",
    )
    return SuccessResponse(success=True, message="All sessions revoked")


# Declared before the parametrised sibling, like revoke-all above it.
@router.post("/sessions/revoke-others", response_model=SuccessResponse)
def revoke_other_sessions(
    request: Request, session: dict[str, Any] = Depends(require_auth)
) -> SuccessResponse:
    """
    Revoke every session except the caller's, leaving it signed in.

    The counterpart to "Sign out everywhere": an operator who notices an
    unrecognised session in the list wants every other session gone without
    also being signed out of the tab they are looking at the list from. A
    person's own other sessions; every other one for the master token.

    Args:
        request: The incoming request.
        session: The authenticated session.

    Returns:
        A confirmation payload naming how many sessions were revoked.

    Raises:
        HTTPException: 400 when the caller's own credential is not a session
            (a Bearer token or the master token) - there is no "other
            session" concept for a credential that never had a browser tab
            of its own.
    """
    current = session.get("sid") if session.get("type") == "session" else None
    if current is None:
        raise refusal(400, say("signin.credential_browser_session_other"))

    token_manager = get_token_manager()
    revoked = token_manager.revoke_other_sessions(current, signed_in_account_id(session))

    audit_event(
        "auth.revoke_others",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/sessions/revoke-others",
        detail=f"revoked {revoked} session(s)",
    )
    return SuccessResponse(success=True, message=f"Revoked {revoked} other session(s)")


@router.delete("/sessions/{sid_prefix}", response_model=RevokedResponse)
def revoke_one_session(
    sid_prefix: str, request: Request, session: dict[str, Any] = Depends(require_auth)
) -> RevokedResponse:
    """
    Revoke exactly one session, named by a unique prefix of its id.

    A person revokes their own sessions; whoever governs accounts, and the
    master token, any session. Synchronous on purpose, like the two-factor
    handlers: the settings screen calls this function directly, so there is
    one implementation of "revoke a session" with one audit trail.

    Args:
        sid_prefix: Leading characters of the session id, as listed by
            ``GET /api/auth/sessions``.
        request: The incoming request.
        session: The authenticated session.

    Returns:
        A confirmation payload naming the revoked prefix.

    Raises:
        HTTPException: 404 when nothing the caller may revoke matches the prefix.
        PermissionError: 403 ``callers.person_only`` for a token that does not govern accounts.
        SecurityError: When the prefix is malformed or ambiguous, or names the
            caller's own session - ending the session you are inside is
            sign-out, which also clears the browser's cookies.
    """
    token_manager = get_token_manager()
    protect = session.get("sid") if session.get("type") == "session" else None
    revoked = token_manager.revoke_session_by_prefix(
        sid_prefix, protect_sid=protect, account_id=_sessions_scope(session, ending=True)
    )

    if revoked is None:
        raise refusal(404, say("signin.active_session_matches_prefix"))

    audit_event(
        "auth.session.revoke",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"/api/auth/sessions/{revoked}",
        detail=f"revoked session {revoked}",
    )
    return RevokedResponse(success=True, revoked=revoked)


class TwoFactorStatus(BaseModel):
    """
    Two-factor state, with no secret in it.

    Attributes:
        enabled: Whether logins require a second factor.
        pending: Whether an enrolment has been begun but not confirmed.
        backup_codes_remaining: Unused single-use backup codes left.
    """

    enabled: bool
    pending: bool
    backup_codes_remaining: int


class TwoFactorEnrollment(BaseModel):
    """
    A begun enrolment. This is the only response that ever carries the secret.

    Attributes:
        secret: The base32 secret, to type into an authenticator app by hand.
        uri: The ``otpauth://`` URI the QR code encodes.
    """

    secret: str
    uri: str


class FirstFactorProof(BaseModel):
    """
    What a request that sets up an account's first second factor may carry to prove who is asking.

    Attributes:
        password: The account's password. Needed only when the session signed in more than ten
            minutes ago (:mod:`noust.web.api.identity_proof`); ignored while it is recent.
    """

    password: str | None = Field(default=None, max_length=1024)


class TwoFactorCode(BaseModel):
    """
    A second-factor code presented to confirm or disable.

    Attributes:
        code: A six-digit authenticator code, or a backup code for disable.
    """

    code: str = Field(max_length=64)


class TwoFactorConfirmed(BaseModel):
    """
    The result of activating the second factor.

    Attributes:
        success: Always true when the request succeeded.
        backup_codes: Single-use recovery codes, shown exactly once. Only
            salted hashes are stored, so they cannot be shown again.
    """

    success: bool
    backup_codes: list[str]


def enrollment_uri(secret: str, account: str | None = None) -> str:
    """
    Build the provisioning URI this panel enrols with.

    One implementation, used by the JSON response and by the settings
    fragment: the issuer and the account must agree wherever the QR is drawn.

    Args:
        secret: The base32 secret being enrolled.
        account: The username the authenticator is for, when it is a
            person's; the console's own factor names only the machine.

    Returns:
        The ``otpauth://`` URI, naming this machine so an operator with
        several panels can tell them apart in the app.
    """
    host = socket.gethostname()
    return provisioning_uri(
        secret, issuer="Noust", account=f"{account}@{host}" if account else host
    )


# The 2FA handlers are synchronous on purpose, and it buys two things: FastAPI
# runs them in a threadpool, and the panel's settings screen can call them
# directly as functions - same auditing, same lockout accounting - instead of
# growing a second implementation of each mutation. For an account they act
# on its own authenticator; for the master token, on the console's.


@router.get("/2fa", response_model=TwoFactorStatus)
def two_factor_status(session: dict[str, Any] = Depends(require_auth)) -> TwoFactorStatus:
    """
    Report the two-factor state of the caller's own sign-in.

    Args:
        session: The authenticated session.

    Returns:
        The state, never including any secret.

    Raises:
        PermissionError: 403 ``callers.person_only`` for a token, which has no sign-in.
    """
    account = _whose_sign_in(session)
    if account is not None:
        return TwoFactorStatus(
            enabled=account.totp_enabled,
            pending=account.totp_pending,
            backup_codes_remaining=account.backup_codes_remaining,
        )
    return TwoFactorStatus(**get_token_manager().totp_status())


@router.post("/2fa/enroll", response_model=TwoFactorEnrollment)
def two_factor_enroll(
    request: Request,
    body: FirstFactorProof | None = None,
    session: dict[str, Any] = Depends(require_auth),
) -> TwoFactorEnrollment:
    """
    Begin enrolment: generate a pending secret. Nothing is enforced yet.

    An account enrols its first authenticator right after signing in with
    its password - it can do nothing else until it has - so this asks for no
    sudo mode; replacing one takes a security officer (``reset-mfa``). It asks
    for a recent proof of who is asking instead: a sign-in at most ten minutes
    old, or the account's password in the body (:func:`ensure_first_factor_proof`),
    so the cookie of an old session cannot bind an authenticator of its own. The
    console's own factor, for the master token, asks for sudo mode confirmed
    with the master token: the factor enrolled here is the one every later
    confirmation asks for, so a session nobody re-confirmed must not be able
    to bind its own authenticator.

    Args:
        request: The incoming request.
        body: The account's password, when the sign-in is not recent.
        session: The authenticated session.

    Returns:
        The secret and its provisioning URI, shown to the operator once.

    Raises:
        HTTPException: 403 with ``error: "elevation_required"`` for the master
            token outside sudo mode; 403 ``identity_proof_required`` or
            ``fresh_sign_in_required`` for an account whose sign-in is old
            (see :mod:`noust.web.api.identity_proof`). 401
            ``invalid_credentials`` for a wrong password.
        AccountError: When the account already has an authenticator.
        PermissionError: 403 ``callers.person_only`` for a token, which has no sign-in.
    """
    token_manager = get_token_manager()
    account = _whose_sign_in(session)
    if account is not None:
        ensure_first_factor_proof(request, session, account, body.password if body else None)
        secret = token_manager.accounts.begin_totp(account.id)
        uri = enrollment_uri(secret, account.username)
    else:
        ensure_elevated(request, session)
        secret = token_manager.begin_totp_enrollment()
        uri = enrollment_uri(secret)

    audit_event(
        "auth.2fa.enroll",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/2fa/enroll",
    )
    return TwoFactorEnrollment(secret=secret, uri=uri)


@router.post("/2fa/confirm", response_model=TwoFactorConfirmed)
def two_factor_confirm(
    request: Request, body: TwoFactorCode, session: dict[str, Any] = Depends(require_auth)
) -> TwoFactorConfirmed:
    """
    Verify a code from the authenticator and activate the second factor.

    Sudo mode for the master token, like enrolling: this is the step that
    switches the console's second factor on and hands out the backup codes.

    Args:
        request: The incoming request.
        body: The code the app shows for the pending secret.
        session: The authenticated session.

    Returns:
        The backup codes, in clear, exactly once.

    Raises:
        HTTPException: 403 with ``error: "elevation_required"`` for the
            master token outside sudo mode. 400 when the code does not
            verify. Not counted by the lockout: the pending secret is on the
            operator's own screen, so a wrong code here proves a typo, not a
            guess at a credential.
        PermissionError: 403 ``callers.person_only`` for a token, which has no sign-in.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    account = _whose_sign_in(session)
    if account is not None:
        codes = token_manager.accounts.confirm_totp(account.id, body.code)
    else:
        ensure_elevated(request, session)
        codes = token_manager.confirm_totp_enrollment(body.code)

    if codes is None:
        audit_event(
            "auth.2fa.confirm",
            "failure",
            client_ip=client_ip,
            session=session,
            target="/api/auth/2fa/confirm",
            detail="code did not match the pending secret",
        )
        raise refusal(400, say("signin.code_accepted_scan_qr"))

    audit_event(
        "auth.2fa.confirm",
        "success",
        client_ip=client_ip,
        session=session,
        target="/api/auth/2fa/confirm",
    )
    return TwoFactorConfirmed(success=True, backup_codes=codes)


@router.post("/2fa/disable", response_model=SuccessResponse)
def two_factor_disable(
    request: Request, body: TwoFactorCode, session: dict[str, Any] = Depends(require_elevated)
) -> SuccessResponse:
    """
    Turn the console's second factor off, on presentation of a current code.

    An account cannot turn its own off: every account keeps a second factor
    (ENS op.acc.6), and replacing one is a security officer's ``reset-mfa``.

    Args:
        request: The incoming request.
        body: A TOTP code or an unused backup code.
        session: The authenticated session.

    Returns:
        A confirmation payload.

    Raises:
        HTTPException: 403 with ``error: "elevation_required"`` when a cookie
            session has not called ``POST /api/auth/elevate`` recently (D5).
            400 when the code does not verify. Counted by the same lockout as
            a failed login: this endpoint guards the switch that turns the
            second factor off, so a wrong code here is a credential guess by
            whoever holds the session.
        AccountError: For an account's session.
        PermissionError: 403 ``callers.person_only`` for a token, which has no sign-in.
    """
    if _whose_sign_in(session) is not None:
        raise AccountError.from_text(say("signin.account_second_factor_turned"))
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)

    if not token_manager.disable_totp(body.code):
        record_auth_failure(client_ip, "/api/auth/2fa/disable", "totp")
        raise refusal(400, say("signin.code_accepted_two_factor"))

    audit_event(
        "auth.2fa.disable",
        "success",
        client_ip=client_ip,
        session=session,
        target="/api/auth/2fa/disable",
    )
    return SuccessResponse(success=True, message="Two-factor authentication disabled")


@router.post("/2fa/backup-codes", response_model=TwoFactorConfirmed)
def regenerate_backup_codes(
    request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> TwoFactorConfirmed:
    """
    Replace the backup codes with a fresh set, shown exactly once.

    Every code issued before this call stops working: a set an operator can
    no longer account for - lost, or shown on a screen they no longer trust -
    is worthless as a recovery path if the old ones stay live alongside it.

    Args:
        request: The incoming request.
        session: The authenticated session, elevated (D5): a cookie session
            must have called ``POST /api/auth/elevate`` recently.

    Returns:
        The new backup codes, in clear.

    Raises:
        HTTPException: 403 with ``error: "elevation_required"`` per
            :func:`noust.web.api.deps.require_elevated`.
        SecurityError: 400 when two-factor authentication is not enabled.
        PermissionError: 403 ``callers.person_only`` for a token, which has no sign-in.
    """
    token_manager = get_token_manager()
    account = _whose_sign_in(session)
    if account is not None:
        codes = token_manager.accounts.regenerate_backup_codes(account.id)
    else:
        codes = token_manager.regenerate_backup_codes()

    audit_event(
        "auth.2fa.backup_codes",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/2fa/backup-codes",
    )
    return TwoFactorConfirmed(success=True, backup_codes=codes)


class PasswordChange(BaseModel):
    """
    An account holder changing their own password.

    Attributes:
        current_password: The password in force.
        new_password: The new one; checked against the policy.
    """

    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


@router.post("/password", response_model=SuccessResponse)
def change_password(
    request: Request, body: PasswordChange, session: dict[str, Any] = Depends(require_auth)
) -> SuccessResponse:
    """
    Change the signed-in account's own password.

    Every other session of the account is signed out: whoever else held one
    held it with the old password.

    Args:
        request: The incoming request.
        body: The current and the new password.
        session: The authenticated session.

    Returns:
        A confirmation payload.

    Raises:
        HTTPException: 400 for a credential that is not an account's
            session; 401 ``invalid_credentials`` when the current password is
            wrong.
        ValidationError: When the new password is refused.
    """
    account_id = signed_in_account_id(session)
    if account_id is None:
        raise refusal(400, say("signin.account_password_credential"))
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    try:
        token_manager.accounts.change_password(
            account_id, body.current_password, body.new_password, client_ip=client_ip
        )
    except AuthenticationFailed as exc:
        record_auth_failure(client_ip, "/api/auth/password", "password")
        raise login_failure("invalid_credentials", INVALID_CREDENTIALS) from exc
    token_manager.revoke_other_sessions(str(session["sid"]), account_id)
    audit_event(
        "auth.password.change",
        "success",
        client_ip=client_ip,
        session=session,
        target=f"account:{session.get('username')}",
    )
    return SuccessResponse(success=True, message="Password changed")


class NoticeAcceptance(BaseModel):
    """
    Acceptance of the usage notice.

    Attributes:
        version: The version of the notice that was shown.
    """

    version: str = Field(max_length=64)


@router.post("/notice/accept", response_model=SuccessResponse)
def accept_notice(
    request: Request, body: NoticeAcceptance, session: dict[str, Any] = Depends(require_auth)
) -> SuccessResponse:
    """
    Record that the signed-in person accepted the rights-and-obligations notice.

    Until they do, every request but their own session's is answered 403
    ``notice_required`` (ENS op.acc.6.9, mp.per.2).

    Args:
        request: The incoming request.
        body: The version shown.
        session: The authenticated session.

    Returns:
        A confirmation payload.

    Raises:
        HTTPException: 400 for a credential that is not an account's session.
        ValidationError: When the version is not the one in force.
    """
    account_id = signed_in_account_id(session)
    if account_id is None:
        raise refusal(400, say("signin.person_accepts_notice_credential"))
    get_token_manager().accounts.accept_notice(account_id, body.version)
    audit_event(
        "auth.notice.accept",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{session.get('username')}",
        detail=f"notice version {body.version}",
    )
    return SuccessResponse(success=True, message="Notice accepted")


class TokenPresetInfo(BaseModel):
    """
    A named set of permissions an API token can be narrowed to (item 163).

    Attributes:
        id: Its stable name; what ``preset`` takes when a token is issued.
        permissions: What a token made with it holds.
    """

    id: str
    permissions: list[str]


class RolesResponse(BaseModel):
    """
    What each role may do, for the console's account screens.

    Attributes:
        roles: Role name to its permissions.
        permissions: Every permission, with what it allows.
        token_presets: The sets of permissions a token can be narrowed to by name: the one
            list the command line, the API and the console's dialog take.
        tenant_permissions: What a token bound to a team, a project or an environment can ever
            hold, whatever its owner does: the permissions about applications, databases and
            backups, never the server's.
        token_never: What no API token holds, whatever its owner holds and whatever it was asked
            for (``assistant.use``: the built-in assistant is for people). A role holds them, so
            a dialog that makes a token leaves these out of what the token will be able to do.
    """

    roles: dict[str, list[str]]
    permissions: dict[str, str]
    token_presets: list[TokenPresetInfo] = Field(default_factory=list)
    tenant_permissions: list[str] = Field(default_factory=list)
    token_never: list[str] = Field(default_factory=list)


@router.get("/roles", response_model=RolesResponse)
def list_roles(session: dict[str, Any] = Depends(require_auth)) -> RolesResponse:
    """
    Describe the roles and the permissions they hold.

    Args:
        session: The authenticated session.

    Returns:
        The role table and every permission's description.
    """
    return RolesResponse(
        roles={role: sorted(held) for role, held in role_table().items()},
        permissions={name: DESCRIPTIONS.get(name, "") for name in sorted(ALL_PERMISSIONS)},
        token_presets=[
            TokenPresetInfo(id=preset.id, permissions=sorted(preset.permissions))
            for preset in TOKEN_PRESETS
        ],
        tenant_permissions=sorted(TENANT_PERMISSIONS),
        token_never=sorted(TOKEN_NEVER_HOLDS),
    )


class ApiTokenRequest(BaseModel):
    """
    Request to issue an API token.

    Attributes:
        name: Human-chosen name, unique across all tokens ever issued.
        scope: ``read``, ``deploy`` or ``admin``; narrowed to what the
            issuing account holds.
        expires_hours: Lifetime in hours; omit for a token that only dies by
            revocation (where the control ``token_max_days`` is set, the longest it allows).
        permissions: Permissions to narrow it to instead of its scope's; all
            must be held by the issuing account.
        preset: A named set of permissions to narrow it to instead (``GET /api/auth/roles``
            lists them as ``token_presets``): "deploy only" for a pipeline. Not with
            ``permissions``.
        allowed_cidrs: Networks it is accepted from; any when omitted.
        allow_elevated: Let it act where sudo mode is asked, with nobody confirming each
            time. Off by default; only whoever governs accounts (``accounts.manage``) may
            issue one, never where the ``restricted_tokens`` control is on, and each action
            it takes there is audited as ``auth.token.elevated``.
        team: Bind the token to this team (and, with ``project`` and
            ``environment``, to a project or an environment of it): it sees
            that and nothing else of the server (I-34).
        project: Bind it to this project of the team.
        environment: Bind it to this environment of the project.
    """

    name: str = Field(min_length=1, max_length=64)
    scope: str
    expires_hours: int | None = Field(default=None, ge=1, le=24 * 3650)
    permissions: list[str] | None = None
    preset: str | None = Field(default=None, max_length=32)
    allowed_cidrs: list[str] | None = None
    allow_elevated: bool = False
    team: str | None = Field(default=None, max_length=64)
    project: str | None = Field(default=None, max_length=64)
    environment: str | None = Field(default=None, max_length=64)


class ApiTokenCreated(BaseModel):
    """
    A freshly issued API token. The only response that ever carries the token.

    Attributes:
        id: Record id, used to revoke it.
        name: The token's name.
        scope: The token's scope.
        token: The credential, shown exactly once - only its salted hash is
            stored, so it cannot be shown again.
        created_at: Creation time as a UNIX timestamp.
        expires_at: Expiry as a UNIX timestamp, or None for no expiry.
        owner_account_id: The account it acts for, or None.
        permissions: What it may do at most, or None for its scope's.
        allowed_cidrs: Networks it is accepted from, or None.
        allow_elevated: Whether it may act where sudo mode is asked.
        bound: The team, project or environment it is bound to, as people
            write it (``acme``, ``acme/web``, ``acme/web/staging``), or None.
    """

    id: int
    name: str
    scope: str
    token: str
    created_at: float
    expires_at: float | None = None
    owner_account_id: int | None = None
    permissions: list[str] | None = None
    allowed_cidrs: list[str] | None = None
    allow_elevated: bool | None = None
    bound: str | None = None


class ApiTokenInfo(BaseModel):
    """
    One API token record, with no credential in it.

    Attributes:
        id: Record id.
        name: The token's name.
        scope: The token's scope.
        created_at: Creation time as a UNIX timestamp.
        expires_at: Expiry as a UNIX timestamp, or None for no expiry.
        last_used_at: When it last authenticated a request, or None.
        revoked_at: When it was revoked, or None while it is live.
        owner_account_id: The account it acts for; None for a token issued
            before accounts existed, until the first admin adopts it.
        permissions: What it may do at most, or None for its scope's.
        allowed_cidrs: Networks it is accepted from, or None.
        allow_elevated: Whether it may act where sudo mode is asked; None for
            a token issued before 3.1.
        created_by: Who issued it.
        last_used_ip: Where it was last used from.
        bound: The team, project or environment it is bound to, as people
            write it, or None for a token that reaches whatever its owner does.
    """

    id: int
    name: str
    scope: str
    created_at: float
    expires_at: float | None = None
    last_used_at: float | None = None
    revoked_at: float | None = None
    owner_account_id: int | None = None
    permissions: list[str] | None = None
    allowed_cidrs: list[str] | None = None
    allow_elevated: bool | None = None
    created_by: str | None = None
    last_used_ip: str | None = None
    bound: str | None = None


class ApiTokenListResponse(BaseModel):
    """
    Every API token record the caller may see.

    Attributes:
        tokens: The records, newest first.
    """

    tokens: list[ApiTokenInfo]


def _token_scope(session: dict[str, Any]) -> tuple[bool, int | None]:
    """
    Whose API tokens a caller manages.

    Args:
        session: The authenticated payload.

    Returns:
        ``(True, None)`` for every token - whoever governs accounts, the
        master token, an ``admin`` token of 3.0 - or ``(True, account_id)``
        for a person's (or their token's) own; ``(False, None)`` for a
        credential that manages none, such as a 3.0 ``read`` token.
    """
    if has_permission(session, Permission.ACCOUNTS_MANAGE):
        return True, None
    owner = account_id_of(session)
    return owner is not None, owner


# Synchronous like the two-factor handlers, and for the same reason: the
# settings screen calls these functions directly.


@router.get("/tokens", response_model=ApiTokenListResponse)
def list_api_tokens(session: dict[str, Any] = Depends(require_auth)) -> ApiTokenListResponse:
    """
    List the API tokens the caller may see, live and revoked alike: a
    person's own, or every token for whoever governs accounts.

    Args:
        session: The authenticated session.

    Returns:
        The records. No response from this endpoint carries a token.

    Raises:
        HTTPException: 403 for a credential that manages no tokens.
    """
    allowed, owner = _token_scope(session)
    if not allowed:
        raise refusal(403, say("signin.credential_list_api_tokens"))
    records = get_token_manager().list_api_tokens(owner)
    access = AccessStore()
    return ApiTokenListResponse(
        tokens=[
            ApiTokenInfo(
                **{k: v for k, v in record.items() if k not in ("bound_kind", "bound_id")},
                bound=(
                    access.scope_label(str(record["bound_kind"]), int(record["bound_id"])) or None
                    if record.get("bound_kind")
                    else None
                ),
            )
            for record in records
        ]
    )


@router.post("/tokens", response_model=ApiTokenCreated, status_code=201)
def create_api_token(
    request: Request,
    body: ApiTokenRequest,
    session: dict[str, Any] = Depends(require_elevated),
) -> ApiTokenCreated:
    """
    Issue a named, scoped API token, returned in clear exactly once.

    A person's token belongs to them and acts with at most their role, checked
    on every use. One issued with a token belongs to that token's owner and
    holds no more than the token it was issued with. The master token's belongs
    to nobody until the first admin account adopts it.

    Args:
        request: The incoming request.
        body: Name, scope, optional expiry, permissions and networks.
        session: The authenticated session, elevated (D5): issuing a token is
            a standing credential, the same category of action as deleting
            something.

    Returns:
        The record, including the one and only clear copy of the token.

    Raises:
        SecurityError: When the name is taken, the scope is not a scope, or a
            permission, network or expiry is refused. The audit record names
            the token; the token itself never reaches the audit log.
        HTTPException: 403 with ``error: "elevation_required"`` per
            :func:`noust.web.api.deps.require_elevated`, or
            ``notice_required`` before the owner accepted the usage notice.
    """
    ensure_notice_accepted(session)
    token_manager = get_token_manager()
    if session.get("type") == "api_token" and not has_permission(
        session, Permission.ACCOUNTS_MANAGE
    ):
        # A token minting tokens is a standing credential multiplying itself
        # out of anybody's sight; only a 3.0 admin token ever could.
        raise refusal(403, say("signin.api_token_issue_api"))
    owner = caller_account(session)
    bound = AccessManager().bound_scope(
        team=body.team, project=body.project, environment=body.environment
    )
    issued = token_manager.create_api_token(
        body.name,
        body.scope,
        body.expires_hours,
        owner=owner,
        permissions=body.permissions,
        preset=body.preset,
        allowed_cidrs=body.allowed_cidrs,
        allow_elevated=body.allow_elevated,
        created_by=actor_label(session),
        bound=bound,
        # Never None here: a route that left the issuer out would be asking as root.
        issuer_permissions=frozenset(session.get("permissions") or ()),
    )

    audit_event(
        "auth.token.create",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/tokens",
        detail=(
            f"issued token '{issued['name']}' with scope '{issued['scope']}'"
            + (f", bound to {bound[0]} {bound[1]}" if bound is not None else "")
            + (", acting in sudo mode" if issued.get("allow_elevated") else "")
        ),
    )
    return ApiTokenCreated(
        **{k: v for k, v in issued.items() if k not in ("bound_kind", "bound_id")},
        bound=(AccessStore().scope_label(bound[0], bound[1]) if bound is not None else None),
    )


class ApiTokenNetworks(BaseModel):
    """
    The networks to restrict a live API token to.

    Attributes:
        allowed_cidrs: Addresses or networks it is accepted from; empty lifts the restriction.
    """

    allowed_cidrs: list[str] = Field(max_length=64)


def _narrows(old: list[str] | None, new: list[str] | None) -> bool:
    """
    Args:
        old: The networks a token was accepted from; None or empty for any.
        new: The networks it is to be accepted from.

    Returns:
        Whether the change only takes addresses away: a restriction is added, or every
        new network lies inside an old one. Anything else widens the token's reach.
    """
    if not new:
        return False
    if not old:
        return True
    olds = [ipaddress.ip_network(entry, strict=False) for entry in old]
    for entry in new:
        network = ipaddress.ip_network(entry, strict=False)
        if not any(
            network.version == known.version and network.subnet_of(known)  # type: ignore[arg-type]
            for known in olds
        ):
            return False
    return True


@router.patch("/tokens/{token_id}", response_model=ApiTokenInfo)
def restrict_api_token(
    token_id: int,
    body: ApiTokenNetworks,
    request: Request,
    session: dict[str, Any] = Depends(require_auth),
) -> ApiTokenInfo:
    """
    Change the networks an API token is accepted from, without issuing another.

    A person changes their own tokens; whoever governs accounts, any. Taking
    addresses away needs nothing more; widening the reach (lifting the
    restriction, adding a network) needs sudo mode, like issuing a token does
    for the person who holds it.

    Args:
        token_id: The record's id, as listed by ``GET /api/auth/tokens``.
        body: The networks; empty lifts the restriction.
        request: The incoming request.
        session: The authenticated session.

    Returns:
        The token as it is now.

    Raises:
        HTTPException: 404 when the caller has no live token with that id; 400
            for a fleet token or an entry that is not a network; 403
            ``elevation_required`` when the change widens it.
    """
    token_manager = get_token_manager()
    allowed, owner = _token_scope(session)
    record = token_manager.get_api_token(token_id) if allowed else None
    if (
        record is None
        or record.get("revoked_at") is not None
        or (owner is not None and record.get("owner_account_id") != owner)
    ):
        raise refusal(404, say("signin.api_token_id", token_id=token_id))
    if is_fleet({"scope": record["scope"]}):
        raise refusal(400, say("signin.central_fleet_token_restricted"))
    before = list(record.get("allowed_cidrs") or [])
    try:
        wanted = [
            str(ipaddress.ip_network(entry.strip(), strict=False)) for entry in body.allowed_cidrs
        ]
    except ValueError as exc:
        raise refusal(400, say("signin.address_network_use_203", exc=str(exc))) from exc
    if not _narrows(before, wanted):
        ensure_elevated(request, session)
    changed = token_manager.set_api_token_networks(token_id, wanted or None)
    if changed is None:
        raise refusal(404, say("signin.api_token_id", token_id=token_id))
    audit_event(
        "auth.token.update",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"/api/auth/tokens/{token_id}",
        detail=(
            f"token '{record['name']}' accepted from {', '.join(wanted) or 'anywhere'}"
            f" (was {', '.join(before) or 'anywhere'})"
        ),
    )
    return ApiTokenInfo(
        **{k: v for k, v in changed.items() if k not in ("bound_kind", "bound_id")},
        bound=(
            AccessStore().scope_label(str(changed["bound_kind"]), int(changed["bound_id"])) or None
            if changed.get("bound_kind")
            else None
        ),
    )


@router.delete("/tokens/{token_id}", response_model=RevokedResponse)
def revoke_api_token(
    token_id: int, request: Request, session: dict[str, Any] = Depends(require_auth)
) -> RevokedResponse:
    """
    Revoke one API token. Requests presenting it stop authenticating at once.

    A person revokes their own tokens; whoever governs accounts, any.

    Args:
        token_id: The record's id, as listed by ``GET /api/auth/tokens``.
        request: The incoming request.
        session: The authenticated session.

    Returns:
        A confirmation payload naming the revoked token.

    Raises:
        HTTPException: 404 when the caller has no token with that id.
    """
    token_manager = get_token_manager()
    allowed, owner = _token_scope(session)
    record = token_manager.get_api_token(token_id) if allowed else None
    if record is None or (owner is not None and record.get("owner_account_id") != owner):
        raise refusal(404, say("signin.api_token_id", token_id=token_id))
    name = token_manager.revoke_api_token(token_id)
    if name is None:
        raise refusal(404, say("signin.api_token_id", token_id=token_id))

    audit_event(
        "auth.token.revoke",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"/api/auth/tokens/{token_id}",
        detail=f"revoked token '{name}'",
    )
    return RevokedResponse(success=True, revoked=name)


@router.post("/fleet/revoke", response_model=RevokedResponse)
def revoke_own_fleet_token(
    request: Request, session: dict[str, Any] = Depends(require_auth)
) -> RevokedResponse:
    """
    Let a central's fleet token revoke itself, when the central removes the node.

    The only credential endpoint a fleet token may reach (see
    :func:`noust.web.auth.fleet_refusal`), and it can only ever end the token
    that calls it: removing a node from a central should not leave a working
    root-equivalent credential behind on the node.

    Args:
        request: The incoming request.
        session: The authenticated payload; it must be a fleet token.

    Returns:
        A confirmation payload naming the revoked token.

    Raises:
        HTTPException: 403 for any credential that is not a fleet token.
    """
    if not is_fleet(session) or session.get("token_id") is None:
        raise refusal(403, say("signin.central_fleet_token_revokes"))
    name = get_token_manager().revoke_api_token(int(session["token_id"]))
    # What the central managed stays here as this server's own; it only stops being managed.
    from noust.fleet.central_calls import CentralCalls
    from noust.fleet.settings.managed import ManagedSettings
    from noust.web.api.databases.common import session_actor
    from noust.web.api.managed_settings import central_of

    ManagedSettings().release_all(central_of(session), actor=session_actor(session))
    CentralCalls().forget(central_of(session))

    audit_event(
        "auth.token.revoke",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target="/api/auth/fleet/revoke",
        detail=f"fleet token '{name or session.get('token_name')}' revoked itself",
    )
    return RevokedResponse(success=True, revoked=str(name or session.get("token_name") or ""))


# Accounts, invitations and separation-of-duties exceptions, under /api/auth
# so that everything a fleet token may never reach stays under one prefix.
router.include_router(accounts_router)
