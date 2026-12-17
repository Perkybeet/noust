# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Git webhook auto-deploy: the panel's only deliberately session-less mutation.

``POST /hooks/deploy/{domain}`` is called server-to-server by a git forge, so
there is no session, no cookie and therefore no CSRF to check. What
authenticates a delivery is a per-application secret, stored by the store and
presented the way each forge presents it: GitHub, Gitea and Bitbucket Cloud
sign the raw body with HMAC-SHA256 (in ``X-Hub-Signature-256``,
``X-Gitea-Signature`` and ``X-Hub-Signature`` respectively), GitLab sends the
secret itself in a header. All of them are compared in constant time.

The refusals are deliberately unhelpful. A domain without a secret answers the
same generic 404 an unknown domain does, so the hook cannot be used to map
which applications are deployed; a failed signature answers 401 with no hint
of what was checked. Every outcome - accepted, ignored or refused - is written
to the audit log, never including the secret or the presented signature.

Both doors a webhook of an application comes in by (this one and the
registries' one, :mod:`noust.web.api.registry_hooks`) ask :func:`admit`, the
one answer to "is this delivery the application's". It checks the credential
before anything else: a right one is always taken, whoever else is knocking.
Only wrong ones are counted, per application and not per address (a forge
sends every customer's deliveries from a few shared addresses), and past the
limit only wrong ones are answered 429.

A delivery is honoured once. Its id travels in a header no signature covers,
so a signed delivery is also recognised by its body, which is what the
signature covers: whatever headers it comes with, it is the same delivery.

A delivery is dispatched on the event its forge says it is (``X-GitHub-Event``,
``X-Gitea-Event``, ``X-Gitlab-Event`` or GitLab's ``object_kind``, Bitbucket's
``X-Event-Key``): a push
updates the application, a ping is answered and nothing else, a pull (merge)
request goes to :func:`noust.managers.previews.handle_pull_request`, and every
other event is acknowledged and ignored. An application that follows tags
(``noust app follow-tags``) is the exception to the first rule: a published
release and a pushed tag deploy that tag (:func:`queue_tag_update`), and a push
to a branch deploys nothing. Before 2.2 the event was never read,
so a pull request or ping delivery to an application without a pinned branch -
neither carries a ``ref`` - queued an update of production. A delivery that
names no event at all is still read as a push, which is what every forge sent
this endpoint until then.

Besides the audit log, every delivery of an application that has a secret is
kept in :mod:`noust.core.webhook_deliveries` (ping, push that deployed, push to
another branch, wrong signature...): that is what the console's guided setup
shows the operator to prove the forge reaches Noust. A domain without a secret
records nothing, for the same reason it answers a generic 404.

The routers here are mounted in :mod:`noust.web.server`, not in
:mod:`noust.web.api.router`: the hook must not inherit the ``/api`` prefix and
its conventions, and the secret-management endpoints live under ``/api/apps``
where the middleware audits them like any other authenticated mutation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from noust.core import deploy_guard
from noust.core import webhook_deliveries as deliveries_log
from noust.core.delivery_filter import why_push_is_declined
from noust.core.exceptions import DeploymentError, DomainError, QueueFullError
from noust.core.forge_events import (
    PushChange,
    TagEvent,
    bitbucket_pushed_branches,
    parse_pull_request,
    parse_push_change,
    parse_tag_event,
)
from noust.core.registry_events import DOCKER_HUB_PROVIDER
from noust.core.store import App, DeploymentRecord, DeploymentTrigger, StoreError, get_store
from noust.core.tags import tag_from_ref
from noust.core.teams import scoped_store
from noust.core.webhook_deliveries import WebhookDelivery
from noust.deployers.lifecycle import branch_to_build, why_tag_is_ignored
from noust.integrations import webhook as webhook_service
from noust.integrations.webhook import mint_secret as mint_webhook_secret
from noust.managers.previews import handle_pull_request
from noust.web.api.auth import get_current_session
from noust.web.api.deps import (
    NoustErrorRoute,
    error_response,
    known_app,
    require_elevated,
    strict_domain,
)
from noust.web.auth import actor_label, get_audit_logger, get_client_ip
from noust.web.jobs import JobContext, JobType, get_job_manager, run_update
from noust.web.pydantic_compat import iso_offset_validator
from noust.web.server import get_webhook_failures

#: The unauthenticated delivery surface, mounted at ``/hooks``.
router = APIRouter(route_class=NoustErrorRoute)

#: Secret management, mounted under ``/api/apps`` with ordinary session
#: authentication; POST and DELETE there require the ``admin`` scope through
#: the blanket policy in :func:`noust.web.auth.required_scope`.
admin_router = APIRouter(route_class=NoustErrorRoute)

#: How many keys the replay cache remembers: two per delivery, its id and its signed body.
DELIVERY_CACHE_SIZE = 1024

#: How long a remembered delivery id stays a duplicate, in seconds. Forges
#: redeliver on timeout within seconds; ten minutes covers their retries
#: without remembering deliveries forever.
DELIVERY_TTL_SECONDS = 600

_GITHUB_SIGNATURE_PREFIX = "sha256="


class DeliveryCache:
    """
    Remembers recent deliveries so a repeated one deploys nothing.

    In memory on purpose: a replay window has to survive a forge's automatic
    retries, not a panel restart, and the panel is a single process.
    """

    def __init__(
        self, capacity: int = DELIVERY_CACHE_SIZE, ttl: float = DELIVERY_TTL_SECONDS
    ) -> None:
        """
        Args:
            capacity: Keys remembered before the oldest is dropped.
            ttl: Seconds after which a remembered key stops being a duplicate.
        """
        self._capacity = capacity
        self._ttl = ttl
        self._entries: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def seen(self, *keys: str) -> bool:
        """
        Check a delivery and remember it in the same motion, by every key it has.

        Args:
            *keys: Its id and its :func:`replay_key`, already scoped to a domain by the caller.

        Returns:
            True when any of them was already presented within the TTL.
        """
        now = time.monotonic()
        with self._lock:
            while self._entries:
                _oldest, stamp = next(iter(self._entries.items()))
                if now - stamp > self._ttl:
                    self._entries.popitem(last=False)
                else:
                    break

            known = any(key in self._entries for key in keys)
            for key in keys:
                self._entries.setdefault(key, now)
            while len(self._entries) > self._capacity:
                self._entries.popitem(last=False)
            return known

    def forget(self, key: str) -> None:
        """
        Forget a delivery that did nothing, so that it can be sent again.

        Args:
            key: The key it was remembered by.
        """
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        """Forget everything. For tests, which share the process-wide cache."""
        with self._lock:
            self._entries.clear()


_deliveries = DeliveryCache()


class WebhookSecretResponse(BaseModel):
    """
    A freshly minted webhook secret, shown this once and never again.

    Attributes:
        domain: Application the secret belongs to.
        secret: The secret in clear. This response is the only place the API
            ever returns it.
        hook_url: Where the forge should deliver.
    """

    domain: str
    secret: str
    hook_url: str


class WebhookDisabledResponse(BaseModel):
    """
    Confirmation that webhooks were disabled for an application.

    Attributes:
        domain: Application the secret was removed from.
        enabled: Always false.
    """

    domain: str
    enabled: bool = False


def webhook_update_job(
    domain: str, job_context: JobContext | None = None, tag: str | None = None
) -> dict[str, Any]:
    """
    Update a deployed application, recorded as webhook-triggered.

    The same sequence as the panel's update job with the provenance changed:
    the deployment history has to say a robot did this, not an operator.

    With a ``tag``, exactly that tag's commit is deployed, once more asking
    whether it still should be: a job waits its turn behind the application's
    other operations, and what is deployed may have moved past the tag by then.

    Args:
        domain: Domain of the application to update.
        job_context: Injected by the job manager.
        tag: The tag a release or a tag push announced; None for a push to a
            branch.

    Returns:
        Summary of the update; ``status`` is ``ignored`` (with a ``reason``)
        for a tag that stopped being worth deploying while the job waited.

    Raises:
        NoustError: When the application is unknown or a step fails.
    """
    trigger = DeploymentTrigger.WEBHOOK.value
    gate = _held(domain)
    if gate is not None:
        # A pause or a freeze began while the update waited its turn.
        if job_context is not None:
            job_context.log(f"Not deploying: {gate.message}")
        return {
            "domain": domain,
            "status": "ignored",
            "trigger": trigger,
            "tag": tag,
            "reason": gate.message,
        }
    if tag is not None:
        app = get_store().get_app(domain)
        reason = why_tag_is_ignored(app, tag) if app is not None else None
        if reason is not None:
            if job_context is not None:
                job_context.log(f"Not deploying {tag}: {reason}")
            return {
                "domain": domain,
                "status": "ignored",
                "trigger": trigger,
                "tag": tag,
                "reason": reason,
            }
    return run_update(domain, trigger=trigger, job_context=job_context, tag=tag)


@dataclass(frozen=True)
class TagDelivery:
    """
    What a tag announcement came to for one application.

    Attributes:
        outcome: One of :data:`noust.core.webhook_deliveries.OUTCOMES`:
            ``deploy_started``, ``ignored_tag`` or ``queue_full``.
        detail: One sentence saying which, naming the tag.
        job_id: The update queued, or the waiting one that now deploys the
            tag; None when the tag was ignored or the queue had no room.
        refusal: Why the queue had no room, when it had not.
    """

    outcome: str
    detail: str
    job_id: str | None = None
    refusal: QueueFullError | None = None


@dataclass(frozen=True)
class PushDelivery:
    """
    What a push came to for one application.

    Attributes:
        outcome: ``deploy_started``, ``queue_full``, or ``ignored_skip`` /
            ``ignored_paths`` for a push the application declined
            (:mod:`noust.core.webhook_deliveries`).
        detail: One sentence saying which.
        job_id: The update queued, or the one this push joined.
        merged: The update that waits already covered it: the last push wins,
            and nothing is queued twice.
        refusal: Why the queue had no room, when it had not.
    """

    outcome: str
    detail: str
    job_id: str | None = None
    merged: bool = False
    refusal: QueueFullError | None = None

    @property
    def reason(self) -> str:
        """The word the hook's JSON answer gives for a push nothing deployed."""
        return _DECLINED_WORDS.get(self.outcome, "paths")


#: What the hook's answer calls each reason a push was not deployed.
_DECLINED_WORDS = {
    deliveries_log.IGNORED_SKIP: "skip",
    deliveries_log.IGNORED_PATHS: "paths",
    deliveries_log.IGNORED_PAUSED: "paused",
    deliveries_log.IGNORED_FROZEN: "frozen",
}


def _held(domain: str) -> deploy_guard.Gate | None:
    """
    Decide whether a pause or a freeze holds what a delivery would deploy.

    Args:
        domain: The application.

    Returns:
        Why it is held, or None.
    """
    return deploy_guard.gate_for(domain, automatic=True)


def _held_outcome(gate: deploy_guard.Gate) -> str:
    """
    Args:
        gate: What holds a delivery.

    Returns:
        The delivery log's outcome for it.
    """
    return deliveries_log.IGNORED_FROZEN if gate.kind == "frozen" else deliveries_log.IGNORED_PAUSED


def queue_push_update(
    app: App | None,
    domain: str,
    *,
    provider: str,
    branch: str | None,
    delivery: str | None,
    description: str,
    started: str,
    commit: str | None = None,
    change: PushChange | None = None,
) -> PushDelivery:
    """
    Queue the update a push asks for, the one way both endpoints do.

    A push that arrives while the application builds does not fail and is not
    lost: it waits its turn, and several pushes that wait are one update (the
    update builds the branch as it is when its turn comes, so the last push
    wins). A queue with no room refuses it, which the forge answers by
    retrying. Either way it is written to the application's delivery log.

    Args:
        app: The application, for its delivery log.
        domain: The application's domain.
        provider: The forge, as the delivery log names it.
        branch: The branch the push named.
        delivery: The forge's id for the delivery.
        description: What the job says it is.
        started: What the delivery log says when the update is queued.
        commit: The commit the push announced, when it said.
        change: What the push's commits say and touch. An application that
            honours skip markers or has watch paths declines a push that its
            commits mark or that touches none of them; without it nothing is
            declined.

    Returns:
        What came of it; ``job_id`` is None for a push the application declined.
    """
    declined = why_push_is_declined(app, change) if app is not None and change is not None else None
    if declined is not None:
        _log(
            app,
            declined.outcome,
            provider=provider,
            event=PUSH,
            branch=branch,
            detail=declined.reason,
            delivery=delivery,
        )
        return PushDelivery(declined.outcome, declined.reason)
    gate = _held(domain)
    if gate is not None:
        outcome = _held_outcome(gate)
        _log(
            app,
            outcome,
            provider=provider,
            event=PUSH,
            branch=branch,
            detail=gate.message,
            delivery=delivery,
        )
        return PushDelivery(outcome, gate.message)
    metadata = {
        "domain": domain,
        "trigger": DeploymentTrigger.WEBHOOK.value,
        "provider": provider,
        "branch": branch,
        "delivery": delivery,
        **({"commit": commit} if commit else {}),
    }
    joined: list[str] = []
    try:
        job = get_job_manager().create_job(
            job_type=JobType.UPDATE,
            name=f"Update {domain}",
            description=description,
            func=webhook_update_job,
            kwargs={"domain": domain},
            metadata=metadata,
            actor="webhook",
            coalesce_key=f"update:{domain}",
            note=(
                f"Another push arrived ({provider}, {branch or 'no branch named'}): merged, "
                "the update builds the branch as it is when its turn comes"
            ),
            on_merge=lambda waiting: joined.append(waiting.id),
        )
    except QueueFullError as exc:
        detail = f"the deploy queue is full ({exc.limit} waiting); the forge retries"
        _log(
            app,
            deliveries_log.QUEUE_FULL,
            provider=provider,
            event=PUSH,
            branch=branch,
            detail=detail,
            delivery=delivery,
        )
        return PushDelivery(deliveries_log.QUEUE_FULL, detail, refusal=exc)
    merged = bool(joined)
    detail = (
        f"joined the update already waiting (job {job.id}): the last push wins"
        if merged
        else started
    )
    _log(
        app,
        deliveries_log.DEPLOY_STARTED,
        provider=provider,
        event=PUSH,
        branch=branch,
        detail=detail,
        job_id=job.id,
        delivery=delivery,
    )
    return PushDelivery(deliveries_log.DEPLOY_STARTED, detail, job.id, merged)


def _tag_in_flight(domain: str, tag: str) -> str | None:
    """
    Find an update to a tag that is already queued or running.

    GitHub sends a push and a release for one version, a moment apart, and
    both would queue it; the second is this one's duplicate.

    Args:
        domain: The application.
        tag: The tag.

    Returns:
        The id of the job, or None.
    """
    for job in get_job_manager().get_active_jobs():
        meta = job.metadata
        if job.type == JobType.UPDATE and meta.get("domain") == domain and meta.get("tag") == tag:
            return str(job.id)
    return None


def queue_tag_update(
    app: App, event: TagEvent, *, provider: str, delivery: str | None
) -> TagDelivery:
    """
    Queue the update to a tag a code host announced, unless it is not for deploying.

    The one decision both endpoints (an application's own webhook and the
    GitHub App's) make, so a tag is ignored for the same reason whichever
    reached it: a draft or a pre-release, a tag the application does not
    follow, one that is not newer than what is deployed, or one already being
    deployed. Either way it is written to the application's delivery log.

    Args:
        app: The application that follows tags.
        event: The announcement.
        provider: The forge, as the delivery log names it.
        delivery: The forge's id for the delivery.

    Returns:
        What came of it.
    """
    tag = event.tag
    reason = f"{tag} is not deployed because {event.skip}" if event.skip else None
    if reason is None:
        reason = why_tag_is_ignored(app, tag)
    if reason is None:
        running = _tag_in_flight(app.domain, tag)
        if running is not None:
            reason = f"{tag} is already being deployed (job {running})"
    if reason is not None:
        _log(
            app,
            deliveries_log.IGNORED_TAG,
            provider=provider,
            event=event.source,
            detail=reason,
            delivery=delivery,
        )
        return TagDelivery(deliveries_log.IGNORED_TAG, reason)
    gate = _held(app.domain)
    if gate is not None:
        outcome = _held_outcome(gate)
        _log(
            app,
            outcome,
            provider=provider,
            event=event.source,
            detail=f"{tag} was not deployed: {gate.message}",
            delivery=delivery,
        )
        return TagDelivery(outcome, f"{tag} was not deployed: {gate.message}")

    joined = []
    try:
        job = get_job_manager().create_job(
            job_type=JobType.UPDATE,
            name=f"Update {app.domain}",
            description=f"Webhook-triggered update of {app.domain} to {tag}",
            func=webhook_update_job,
            kwargs={"domain": app.domain, "tag": tag},
            metadata={
                "domain": app.domain,
                "trigger": DeploymentTrigger.WEBHOOK.value,
                "provider": provider,
                "tag": tag,
                "event": event.source,
                "commit": event.sha,
                "delivery": delivery,
            },
            actor="webhook",
            coalesce_key=f"update:{app.domain}",
            # The newest tag the queue is told of is the one it deploys.
            merge={"tag": tag},
            note=f"{tag} was announced while this update waited: it deploys {tag} instead",
            on_merge=lambda waiting: joined.append(waiting.id),
        )
    except QueueFullError as exc:
        detail = f"the deploy queue is full ({exc.limit} waiting); {tag} was not queued"
        _log(
            app,
            deliveries_log.QUEUE_FULL,
            provider=provider,
            event=event.source,
            detail=detail,
            delivery=delivery,
        )
        return TagDelivery(deliveries_log.QUEUE_FULL, detail, refusal=exc)
    detail = (
        f"the update that waits now deploys {tag} ({event.source})"
        if joined
        else f"queued the update to {tag} ({event.source})"
    )
    _log(
        app,
        deliveries_log.DEPLOY_STARTED,
        provider=provider,
        event=event.source,
        detail=detail,
        job_id=job.id,
        delivery=delivery,
    )
    return TagDelivery(deliveries_log.DEPLOY_STARTED, detail, job.id)


def _hmac_hex(secret: str, body: bytes) -> str:
    """
    Compute the signature GitHub and Gitea expect.

    Args:
        secret: The webhook secret in clear.
        body: The raw request body, exactly as delivered.

    Returns:
        The lowercase hex HMAC-SHA256 digest.
    """
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _verify_provider(secret: str, body: bytes, request: Request) -> str | None:
    """
    Identify and verify the forge behind a delivery.

    Every provider header present is tried, and the first one that verifies
    wins; a delivery carrying only wrong credentials verifies as nothing.

    Args:
        secret: The application's webhook secret in clear.
        body: The raw request body.
        request: The incoming request.

    Returns:
        ``github``, ``forgejo``, ``gitea``, ``gogs``, ``bitbucket`` or ``gitlab`` when a
        credential verified, else None. Which header failed is deliberately not reported.
    """
    headers = request.headers

    # A host's own header is read before GitHub's: Gitea, Forgejo and Gogs also send
    # ``X-Hub-Signature-256`` for the tools written for GitHub, and a delivery taken for GitHub's
    # is a different forge to everything after it (its pull requests need GitHub's
    # ``author_association``, and a preview's comment goes to GitHub's API). A delivery that is
    # GitHub's carries none of these. Forgejo sends its own header and Gitea's too, so its own
    # is read first: the log then says which of the two it was. Gitea sends Gogs's as well, so
    # Gogs's is read last of the three.
    #
    # Gogs signs the body the way they do, in its own header and with no prefix. Bitbucket Cloud
    # signs in the header GitHub used for its SHA-1 signature: only a ``sha256=`` value is ever
    # accepted there.
    presented = [
        ("forgejo", headers.get("X-Forgejo-Signature")),
        ("gitea", headers.get("X-Gitea-Signature")),
        ("gogs", headers.get("X-Gogs-Signature")),
        ("github", _without_prefix(headers.get("X-Hub-Signature-256"))),
        ("bitbucket", _without_prefix(headers.get("X-Hub-Signature"))),
    ]
    signatures = [(forge, value) for forge, value in presented if value]
    if signatures:
        # Computed once: a body may be megabytes, and a request may carry every header.
        expected = _hmac_hex(secret, body)
        for forge, value in signatures:
            if same_text(expected, value.strip().lower()):
                return forge

    gitlab = headers.get("X-Gitlab-Token")
    if gitlab and same_text(secret, gitlab):
        return "gitlab"

    return None


def _without_prefix(header: str | None) -> str | None:
    """
    Args:
        header: A signature header of GitHub's shape, or None when absent.

    Returns:
        The signature after ``sha256=``, or None when the header is not of that shape.
    """
    if header is None or not header.startswith(_GITHUB_SIGNATURE_PREFIX):
        return None
    return header[len(_GITHUB_SIGNATURE_PREFIX) :]


def same_text(expected: str, presented: str) -> bool:
    """
    Compare a credential in constant time, whatever characters were presented.

    Args:
        expected: The right value.
        presented: What the request carried.

    Returns:
        Whether they are the same. Text that is not ASCII is a wrong value, not an error.
    """
    return hmac.compare_digest(expected.encode(), presented.encode("utf-8", "replace"))


def _delivery_id(request: Request) -> str | None:
    """
    Read the delivery id, whichever forge sent it.

    Args:
        request: The incoming request.

    Returns:
        The id, or None when the delivery carries none.
    """
    return (
        request.headers.get("X-GitHub-Delivery")
        or request.headers.get("X-Forgejo-Delivery")
        or request.headers.get("X-Gitea-Delivery")
        or request.headers.get("X-Gogs-Delivery")
        or request.headers.get("X-Gitlab-Event-UUID")
        or request.headers.get("X-Request-UUID")
    )


def _payload(body: bytes) -> dict[str, Any]:
    """
    Parse a delivery's JSON body.

    Args:
        body: The raw request body.

    Returns:
        The object, or an empty one when the body is not a JSON object.
    """
    try:
        payload = json.loads(body) if body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


#: Event kinds a delivery is dispatched on.
PUSH = "push"
PING = "ping"
PULL_REQUEST = "pull_request"
RELEASE = "release"

#: GitLab's ``X-Gitlab-Event`` header values and ``object_kind``s, in the
#: vocabulary above.
_GITLAB_EVENTS = {
    "push hook": PUSH,
    "merge request hook": PULL_REQUEST,
    # A tag push has the push's ``ref``; what it names is read from there.
    "tag push hook": PUSH,
    "push": PUSH,
    "tag_push": PUSH,
    "merge_request": PULL_REQUEST,
}


#: Bitbucket Cloud's ``X-Event-Key`` values, in the same vocabulary. The four
#: pull request keys a preview acts on are one kind; the specific key is read
#: again where the event is translated. Any other (``pullrequest:approved``,
#: ``repo:fork``...) is acknowledged and ignored under its own name.
_BITBUCKET_EVENTS = {
    "repo:push": PUSH,
    "diagnostics:ping": PING,
    "pullrequest:created": PULL_REQUEST,
    "pullrequest:updated": PULL_REQUEST,
    "pullrequest:fulfilled": PULL_REQUEST,
    "pullrequest:rejected": PULL_REQUEST,
}


def _event_kind(provider: str, request: Request, payload: dict[str, Any]) -> str | None:
    """
    Say which event a verified delivery is.

    The header read is the one of the forge whose credential verified, so a
    GitLab delivery cannot claim to be a GitHub pull request. Gitea also
    sends ``X-GitHub-Event`` for compatibility, which is read after its own.

    Args:
        provider: ``github``, ``gitea``, ``forgejo``, ``gogs``, ``gitlab`` or ``bitbucket``,
            as verified.
        request: The delivery.
        payload: Its parsed body.

    Returns:
        ``push``, ``ping``, ``pull_request``, the forge's own name for any
        other event (lowercased), or None when the delivery names none.
    """
    headers = request.headers
    if provider == "bitbucket":
        key = (headers.get("X-Event-Key") or "").strip().lower()
        return _BITBUCKET_EVENTS.get(key, key) or None
    if provider == "gitlab":
        named = headers.get("X-Gitlab-Event") or payload.get("object_kind")
        if not isinstance(named, str) or not named.strip():
            return None
        lowered = named.strip().lower()
        return _GITLAB_EVENTS.get(lowered, lowered)
    if provider == "forgejo":
        named = (
            headers.get("X-Forgejo-Event")
            or headers.get("X-Gitea-Event")
            or headers.get("X-GitHub-Event")
        )
    elif provider == "gitea":
        named = headers.get("X-Gitea-Event") or headers.get("X-GitHub-Event")
    elif provider == "gogs":
        named = headers.get("X-Gogs-Event") or headers.get("X-GitHub-Event")
    else:
        named = headers.get("X-GitHub-Event")
    if not named or not named.strip():
        return None
    return named.strip().lower()


def _pushed_branches(payload: dict[str, Any], provider: str) -> list[str]:
    """
    Extract the branches a push payload moved.

    GitHub, GitLab and Gitea put ``refs/heads/<branch>`` in ``ref``, one branch
    per push; Bitbucket Cloud lists every ref the push changed.

    Args:
        payload: The parsed body.
        provider: The forge, as verified.

    Returns:
        The branch names; empty when the payload names none - a tag push, a
        ping event, or a body that is not the JSON it claims to be.
    """
    if provider == "bitbucket":
        return bitbucket_pushed_branches(payload)
    ref = payload.get("ref")
    if not isinstance(ref, str) or not ref:
        return []
    if ref.startswith("refs/heads/"):
        return [ref[len("refs/heads/") :]]
    if ref.startswith("refs/"):
        return []
    return [ref]


def _announces_tag(provider: str, payload: dict[str, Any]) -> bool:
    """
    Tell whether a push payload names a tag.

    Args:
        payload: The parsed body.
        provider: The forge, as verified.

    Returns:
        True when it created or moved a tag.
    """
    if provider == "bitbucket":
        return parse_tag_event(provider, PUSH, payload) is not None
    return tag_from_ref(payload.get("ref")) is not None


def _record(request: Request, domain: str, result: str, detail: str) -> None:
    """
    Write one hook outcome to the audit log.

    Args:
        request: The delivery being answered.
        domain: Domain as it appeared in the path.
        result: ``accepted``, ``ignored`` or ``denied``.
        detail: Extra context. Never a secret and never a signature.
    """
    audit = get_audit_logger()
    if audit:
        audit.record(
            action="hooks.deploy",
            result=result,
            client_ip=get_client_ip(request),
            resource=f"/hooks/deploy/{domain}",
            detail=detail,
        )


def _log(
    app: App | None,
    outcome: str,
    *,
    provider: str | None = None,
    event: str | None = None,
    branch: str | None = None,
    detail: str | None = None,
    job_id: str | None = None,
    delivery: str | None = None,
) -> None:
    """
    Keep one delivery in the application's own log.

    Args:
        app: The application the webhook belongs to.
        outcome: One of :data:`noust.core.webhook_deliveries.OUTCOMES`.
        provider: The forge whose credential verified, if any.
        event: The forge's name for the event.
        branch: The branch a push named.
        detail: One short line; never a secret or a signature.
        job_id: The job the delivery queued.
        delivery: The forge's id for the delivery.
    """
    if app is None or app.id is None:
        return
    deliveries_log.record_delivery(
        app.id,
        outcome,
        provider=provider,
        event=event,
        branch=branch,
        detail=detail,
        job_id=job_id,
        delivery_id=delivery,
    )


#: Senders whose credential is a secret that travels as it is and signs nothing: GitLab's
#: ``X-Gitlab-Token`` and the token of Docker Hub's address. A body says nothing about them being
#: a repeat (whoever holds the credential writes the body), so only the delivery's id does.
_SIGNS_NOTHING = frozenset({"gitlab", DOCKER_HUB_PROVIDER})


@dataclass(frozen=True)
class Admitted:
    """
    A delivery that proved to be the application's and was not handled yet.

    Attributes:
        app: The application the webhook belongs to.
        domain: Its domain, validated.
        provider: The sender, as verified.
        body: The raw body.
        delivery: The sender's id for the delivery.
        signed: What it is recognised by when its body is signed, else None.
    """

    app: App | None
    domain: str
    provider: str
    body: bytes
    delivery: str | None
    signed: str | None

    async def settle(self, answering: Awaitable[JSONResponse]) -> JSONResponse:
        """
        Answer the delivery, and go on remembering its body only if it queued something.

        Being honoured once is about what a delivery does. One that did nothing (the setting it
        needed was off, the queue was full) is judged again when its sender's "redeliver" button
        sends the same body under a new id, which is how Gitea and Bitbucket do it.

        Args:
            answering: The work of the route.

        Returns:
            Its answer.
        """
        queued = False
        try:
            answer = await answering
            content = json.loads(bytes(answer.body))
            queued = "job_id" in content or "job_ids" in content
            return answer
        finally:
            if not queued and self.signed is not None:
                _deliveries.forget(self.signed)


def replay_key(door: str, body: bytes) -> str:
    """
    Name a signed delivery by what its signature covers.

    The signature itself is left out: the same one can be written in capitals, with spaces around
    or in another forge's header, and it is still the signature of this body.

    Args:
        door: Which address it came to, for whom. A forge told of both addresses of an application
            sends each the same body, and each reads a different event in it.
        body: The raw body, its signature already verified.

    Returns:
        A key for a :class:`DeliveryCache` that no delivery id can collide with.
    """
    return f"{door}\nbody:{hashlib.sha256(body).hexdigest()}"


async def admit(
    domain: str,
    request: Request,
    verify: Callable[[str, bytes, Request], str | None],
    *,
    door: str = "deploy",
    hint: str = "Check the webhook secret configured on the forge.",
) -> Admitted | JSONResponse:
    """
    Decide whether a delivery is taken: the one door of every webhook of an application.

    The order matters. The credential is checked first, and a right one is never refused for what
    others sent: the address is public, so anyone can present wrong ones. What is counted against
    the application, and refused for a while past the limit, is only what does not verify.

    The size of the body is bounded before this by the security middleware, so checking a
    signature costs the hash of a few megabytes at most.

    Args:
        domain: The application as the address names it.
        request: The delivery.
        verify: Names the sender whose credential verifies, given the application's secret and the
            body; None when none does.
        door: Which of the application's two addresses this is, ``deploy`` or ``registry``.
        hint: What to do about a wrong credential, for whoever is being refused.

    Returns:
        The delivery, or the answer of one that is not taken: 429 for a wrong credential while the
        application is locked, 200 for a repeat.

    Raises:
        HTTPException: A generic 404 when the domain has no webhook configured or does not exist
            (the two are indistinguishable on purpose) and 401 with no details when no presented
            credential verifies.
    """
    body = await request.body()

    try:
        validated = strict_domain(domain)
    except DomainError:
        _record(request, domain, "denied", "not a domain")
        raise HTTPException(status_code=404, detail="Not found") from None

    secret = get_store().get_webhook_secret(validated)
    if not secret:
        _record(request, validated, "denied", "unknown domain or webhooks not configured")
        raise HTTPException(status_code=404, detail="Not found")

    # The application is known: a secret is one of its columns.
    app = get_store().get_app(validated)

    provider = verify(secret, body, request)
    if provider is None:
        # Looked at only once a secret exists, so this answers nothing about an application the
        # 404 above would not already have.
        failures = get_webhook_failures()
        if failures.is_locked(validated):
            remaining = failures.get_lockout_remaining(validated)
            _record(request, validated, "locked", f"refused for {remaining} more seconds")
            _log(app, deliveries_log.LOCKED, detail=f"refused for {remaining} more seconds")
            return JSONResponse(
                status_code=429,
                content={
                    "error": "locked_out",
                    "detail": "Too many deliveries with a wrong signature for this application.",
                    "hint": hint,
                    "fields": None,
                },
                headers={"Retry-After": str(remaining)},
            )
        _record(request, validated, "denied", "signature verification failed")
        _log(app, deliveries_log.BAD_SIGNATURE, detail="signature verification failed")
        failures.record_failure(validated)
        raise HTTPException(status_code=401, detail="Unauthorized")

    delivery = _delivery_id(request)
    signed = None if provider in _SIGNS_NOTHING else replay_key(f"{door} {validated}", body)
    if _deliveries.seen(*filter(None, (delivery and f"{validated}:{delivery}", signed))):
        _record(request, validated, "ignored", f"duplicate delivery {delivery} ({provider})")
        _log(
            app,
            deliveries_log.DUPLICATE,
            provider=provider,
            detail="the sender's retry of a delivery already handled",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "duplicate"})
    return Admitted(app, validated, provider, body, delivery, signed)


@router.post("/deploy/{domain}")
async def deliver(domain: str, request: Request) -> JSONResponse:
    """
    Accept a signed push notification and queue the update it asks for.

    Who may ask, and whether it was asked before, is :func:`admit`'s answer.

    Args:
        domain: Domain of the application to update.
        request: The incoming delivery.

    Returns:
        202 with the queued job id; 200 when the delivery is authentic but
        ignored (wrong branch, a repeat, a ping); for a pull
        request, what :func:`_deliver_pull_request` answers; 202 ``ignored``
        for any other event.

    Raises:
        HTTPException: A generic 404 when the domain has no webhook configured
            or does not exist - the two are indistinguishable on purpose - and
            401 with no details when no presented credential verifies.
    """
    admitted = await admit(domain, request, _verify_provider)
    if isinstance(admitted, JSONResponse):
        return admitted
    return await admitted.settle(_act(request, admitted))


async def _act(request: Request, admitted: Admitted) -> JSONResponse:
    """
    Do what a forge's delivery asks for.

    Args:
        request: The delivery, for its event's headers and the audit record.
        admitted: The delivery, proved to be the application's.

    Returns:
        What :func:`deliver` answers.
    """
    app, validated, provider = admitted.app, admitted.domain, admitted.provider
    delivery = admitted.delivery

    payload = _payload(admitted.body)
    kind = _event_kind(provider, request, payload)
    if kind == PING:
        _record(request, validated, "ignored", f"ping ({provider})")
        _log(app, deliveries_log.PING, provider=provider, event=PING, delivery=delivery)
        return JSONResponse(status_code=200, content={"status": "ok", "event": PING})
    if kind == PULL_REQUEST:
        return await _deliver_pull_request(
            request, validated, provider, payload, app=app, delivery=delivery
        )
    follows = app.follow_tags if app is not None else None
    if follows is not None and (
        kind == RELEASE or (kind in (None, PUSH) and _announces_tag(provider, payload))
    ):
        return await _deliver_tag(
            request, admitted, payload, kind=RELEASE if kind == RELEASE else PUSH
        )
    if kind is not None and kind != PUSH:
        _record(request, validated, "ignored", f"{kind} event ({provider})")
        _log(
            app,
            deliveries_log.IGNORED_EVENT,
            provider=provider,
            event=kind,
            detail=f"{kind} events are not acted on",
            delivery=delivery,
        )
        return JSONResponse(
            status_code=202, content={"status": "ignored", "reason": "event", "event": kind}
        )

    branches = _pushed_branches(payload, provider)
    branch = branches[0] if branches else None
    if follows is not None:
        # What it deploys is the tag a release or a tag push names; a push to
        # a branch is news about something it does not follow.
        pushed = f"push to {branch or 'no branch'}"
        _record(request, validated, "ignored", f"{pushed}, app follows tags {follows} ({provider})")
        _log(
            app,
            deliveries_log.IGNORED_BRANCH,
            provider=provider,
            event=PUSH,
            branch=branch,
            detail=f"{pushed}; this application deploys tags matching {follows}",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "branch"})
    # The branch the queued update would build, not only the recorded one: a
    # pin, or the checkout's branch in place, is what gets deployed.
    tracked = await run_in_threadpool(branch_to_build, app) if app is not None else None
    if tracked and tracked in branches:
        # A Bitbucket push can move several branches at once; one of them is it.
        branch = tracked
    if app is not None and tracked and branch != tracked:
        _record(
            request,
            validated,
            "ignored",
            f"push to {branch or 'no branch'}, app tracks {tracked} ({provider})",
        )
        _log(
            app,
            deliveries_log.IGNORED_BRANCH,
            provider=provider,
            event=PUSH,
            branch=branch,
            detail=f"push to {branch or 'no branch'}; this application deploys {tracked}",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "branch"})

    queued_push = await run_in_threadpool(
        lambda: queue_push_update(
            app,
            validated,
            provider=provider,
            branch=branch,
            delivery=delivery,
            description=f"Webhook-triggered update of {validated}",
            started=f"queued the update ({branch or 'no branch named'})",
            change=parse_push_change(provider, payload),
        )
    )
    if queued_push.refusal is not None:
        _record(request, validated, "refused", f"{queued_push.detail} ({provider})")
        return error_response(queued_push.refusal)
    if queued_push.job_id is None:
        # Declined (skip markers or watch paths): acknowledged, never an error,
        # so the forge does not retry it.
        _record(request, validated, "ignored", f"{queued_push.detail} ({provider})")
        return JSONResponse(
            status_code=200,
            content={
                "status": "ignored",
                "reason": queued_push.reason,
                "detail": queued_push.detail,
            },
        )
    _record(
        request,
        validated,
        "accepted",
        f"{'merged into' if queued_push.merged else 'queued'} job {queued_push.job_id} "
        f"({provider}, branch {branch or 'any'})",
    )
    return JSONResponse(
        status_code=202,
        # Whatever it joined, it has not started: it waits its turn.
        content={"job_id": queued_push.job_id, "status": "pending", "merged": queued_push.merged},
    )


async def _deliver_tag(
    request: Request, admitted: Admitted, payload: dict[str, Any], *, kind: str
) -> JSONResponse:
    """
    Hand a verified release or tag push to the application that follows tags.

    Args:
        request: The delivery, for the audit record.
        admitted: The delivery, of an application that follows tags.
        payload: Its parsed body.
        kind: ``release`` or ``push``.

    Returns:
        202 with the queued job id; 200 when nothing was queued, with the
        reason a draft, a pre-release, an older tag or a tag the pattern does
        not match is ignored; 200 for a release action that publishes nothing.
    """
    app, domain, provider = admitted.app, admitted.domain, admitted.provider
    delivery = admitted.delivery
    event = parse_tag_event(provider, kind, payload)
    if event is None or app is None:
        _record(request, domain, "ignored", f"{kind} names no tag to deploy ({provider})")
        _log(
            app,
            deliveries_log.IGNORED_EVENT,
            provider=provider,
            event=kind,
            detail=f"this {kind} names no tag to deploy",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "action"})

    # In a worker thread: deciding reads the clone's tags with git.
    result = await run_in_threadpool(
        queue_tag_update, app, event, provider=provider, delivery=delivery
    )
    if result.refusal is not None:
        _record(request, domain, "refused", f"{result.detail} ({provider})")
        return error_response(result.refusal)
    if result.job_id is None:
        _record(request, domain, "ignored", f"{result.detail} ({provider})")
        return JSONResponse(
            status_code=200,
            content={"status": "ignored", "reason": "tag", "detail": result.detail},
        )
    _record(
        request, domain, "accepted", f"queued job {result.job_id} ({provider}, tag {event.tag})"
    )
    return JSONResponse(status_code=202, content={"job_id": result.job_id, "status": "pending"})


async def _deliver_pull_request(
    request: Request,
    domain: str,
    provider: str,
    payload: dict[str, Any],
    *,
    app: App | None = None,
    delivery: str | None = None,
) -> JSONResponse:
    """
    Hand a verified pull request delivery to the previews of this application.

    Never an update of the application itself, whatever branch it tracks.

    Args:
        request: The delivery, for the audit record.
        domain: The application the webhook belongs to.
        provider: The forge that sent it.
        payload: Its parsed body.
        app: The application the webhook belongs to, for its delivery log.
        delivery: The forge's id for the delivery.

    Returns:
        202 with the queued job ids; 200 when nothing was queued (an action
        previews ignore, previews off, a fork, the limit reached).
    """
    event = parse_pull_request(provider, payload, request.headers.get("X-Event-Key"))
    if event is None:
        _record(request, domain, "ignored", f"pull request action not acted on ({provider})")
        _log(
            app,
            deliveries_log.IGNORED_PULL_REQUEST,
            provider=provider,
            event=PULL_REQUEST,
            detail="this pull request action does not change a preview",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "action"})

    # In a worker thread: the previews manager reads the store and may post a
    # pull request comment, neither of which belongs on the event loop.
    declined: list[str] = []
    job_ids = await run_in_threadpool(
        lambda: handle_pull_request(event, app_domain=domain, declined=declined)
    )
    summary = f"pull request #{event.number} {event.action.value} ({provider})"
    if not job_ids and declined:
        _record(request, domain, "ignored", f"{summary}: {declined[0]}")
        _log(
            app,
            deliveries_log.IGNORED_SKIP,
            provider=provider,
            event=PULL_REQUEST,
            detail=declined[0],
            delivery=delivery,
        )
        return JSONResponse(
            status_code=200,
            content={"status": "ignored", "reason": "skip", "detail": declined[0]},
        )
    if not job_ids:
        _record(request, domain, "ignored", f"{summary}: no preview queued")
        _log(
            app,
            deliveries_log.IGNORED_PULL_REQUEST,
            provider=provider,
            event=PULL_REQUEST,
            detail=f"{summary}: no preview queued (previews off, a fork, the limit, or nothing new "
            "to build)",
            delivery=delivery,
        )
        return JSONResponse(status_code=200, content={"status": "ignored", "reason": "no_preview"})
    _record(request, domain, "accepted", f"{summary}: queued {', '.join(job_ids)}")
    _log(
        app,
        deliveries_log.PREVIEW_STARTED,
        provider=provider,
        event=PULL_REQUEST,
        detail=summary,
        job_id=job_ids[0],
        delivery=delivery,
    )
    return JSONResponse(status_code=202, content={"job_ids": job_ids, "status": "pending"})


def _hooks_base(request: Request) -> str:
    """
    Say where code hosts reach this server's ``/hooks``.

    The address the console was opened at is usually an SSH tunnel's
    ``localhost``, which no code host can deliver to; the public URL
    ``noust web expose-hooks`` recorded is the one to give out when there is.

    Args:
        request: The request asking, for its own address as the fallback.

    Returns:
        The base URL of ``/hooks``, without a trailing slash.
    """
    from noust.integrations.hooks_site import public_hooks_url

    return public_hooks_url() or f"{str(request.base_url).rstrip('/')}/hooks"


@admin_router.post("/{domain}/webhook-secret", response_model=WebhookSecretResponse)
def create_webhook_secret(
    domain: str,
    request: Request,
    session: Annotated[dict, Depends(require_elevated)],
) -> WebhookSecretResponse:
    """
    Mint (or replace) the webhook secret of an application.

    The secret appears in this response and nowhere else, ever again: the
    store keeps it for signature verification, but no listing or detail
    endpoint returns it. Calling this again rotates the secret, revoking the
    old one in the same motion.

    Args:
        domain: Domain of the application.
        request: The incoming request, for the audit record and the hook URL.
        session: An elevated session: the secret is shown in clear, and it
            can open previews as well as deploy.

    Returns:
        The secret, shown once, and the URL to configure at the forge.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    secret = mint_webhook_secret(validated)

    audit = get_audit_logger()
    if audit:
        audit.record(
            action="hooks.secret.mint",
            result="success",
            client_ip=get_client_ip(request),
            actor=actor_label(session),
            resource=f"/api/apps/{validated}/webhook-secret",
            detail="webhook secret issued; shown once",
        )

    return WebhookSecretResponse(
        domain=validated,
        secret=secret,
        hook_url=f"{_hooks_base(request)}/deploy/{validated}",
    )


@admin_router.delete("/{domain}/webhook-secret", response_model=WebhookDisabledResponse)
def delete_webhook_secret(
    domain: str,
    request: Request,
    session: Annotated[dict, Depends(require_elevated)],
) -> WebhookDisabledResponse:
    """
    Disable webhooks for an application by discarding its secret.

    Args:
        domain: Domain of the application.
        request: The incoming request, for the audit record.
        session: An elevated session.

    Returns:
        Confirmation that deliveries will now be answered with 404.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    webhook_service.disable_secret(validated)

    audit = get_audit_logger()
    if audit:
        audit.record(
            action="hooks.secret.disable",
            result="success",
            client_ip=get_client_ip(request),
            actor=actor_label(session),
            resource=f"/api/apps/{validated}/webhook-secret",
            detail="webhook secret discarded",
        )

    return WebhookDisabledResponse(domain=validated)


class WebhookDeliveryOut(BaseModel):
    """One webhook-triggered deployment attempt."""

    deployment_id: int
    status: str
    started_at: str | None = None
    git_commit: str | None = None
    error: str | None = None

    _iso_timestamps = iso_offset_validator("started_at")


class WebhookDeliveriesResponse(BaseModel):
    """Webhook-triggered deployments for one application, newest first."""

    items: list[WebhookDeliveryOut]
    total: int


#: Deployment rows fetched before filtering to webhook-triggered ones. History
#: is pruned to twenty rows per domain (see
#: :meth:`~noust.core.store.NoustStore.prune_deployments`), so this comfortably
#: covers every attempt the store still keeps, webhook-triggered or not.
_DELIVERY_FETCH_LIMIT = 200


def _to_delivery(record: DeploymentRecord) -> WebhookDeliveryOut:
    """
    Args:
        record: A deployment row read from the store.

    Returns:
        The delivery shape of the row.
    """
    # Rows read back from the store always carry the id SQLite assigned them;
    # only an unsaved DeploymentRecord() has None here.
    if record.id is None:
        raise StoreError(
            "Deployment record has no id",
            details="This should not happen for a row read back from the store.",
        )
    return WebhookDeliveryOut(
        deployment_id=record.id,
        status=record.status,
        started_at=record.started_at,
        git_commit=record.git_commit,
        error=record.error,
    )


@admin_router.get("/{domain}/webhook/deliveries", response_model=WebhookDeliveriesResponse)
def webhook_deliveries(
    domain: str, session: Annotated[dict, Depends(get_current_session)]
) -> WebhookDeliveriesResponse:
    """
    List webhook-triggered deployments for one application.

    A view over the same deployment history every other surface reads, not a
    delivery log of its own: :func:`deliver` records one row per accepted push
    through the ordinary deployment recorder, tagged with the webhook trigger,
    so this is the one implementation of "what did the webhook do" - the
    deployment history already has it.

    Args:
        domain: Domain of the application.
        session: The authenticated session.

    Returns:
        The webhook-triggered attempts, newest first.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    records = scoped_store().list_deployments(domain=validated, limit=_DELIVERY_FETCH_LIMIT)
    items = [
        _to_delivery(record)
        for record in records
        if record.triggered_by == DeploymentTrigger.WEBHOOK.value
    ]
    return WebhookDeliveriesResponse(items=items, total=len(items))


class WebhookHooksOut(BaseModel):
    """
    Where the forge delivers.

    Attributes:
        exposed: Whether ``noust web expose-hooks`` published ``/hooks/``.
        base_url: The public base of ``/hooks``, None until exposed.
        hook_url: The exact payload URL of this application: the public one
            when exposed, else the address the console was opened at (which
            a forge usually cannot reach).
        hook_url_public: Whether ``hook_url`` is one a forge can reach.
        content_type: What the forge must send.
        events: The events to enable at the forge.
        deploy_url: Where a pipeline deploys the application with a ``deploy``
            token, no code host involved (``POST``).
        deploy_url_public: Whether ``deploy_url`` is the console's public
            address, one a CI runner on another network can reach.
    """

    exposed: bool
    base_url: str | None = None
    hook_url: str | None = None
    hook_url_public: bool
    content_type: str
    events: list[str]
    deploy_url: str | None = None
    deploy_url_public: bool = False


class WebhookBranchOut(BaseModel):
    """
    Which pushes deploy.

    Attributes:
        tracked: The branch the application deploys, None when none is pinned.
        pinned: Whether one is.
        any_push_deploys: True when none is pinned: a push to any branch then
            deploys the application.
    """

    tracked: str | None = None
    pinned: bool
    any_push_deploys: bool


class WebhookForgeOut(BaseModel):
    """
    The forge side of the setup.

    Attributes:
        forge: ``github``, ``gitlab``, ``gitea`` or ``bitbucket``; None for another host.
        host: The forge's host name; never a credential.
        repository: ``owner/repo``.
        settings_url: Where to add the webhook, when the forge is known.
    """

    forge: str | None = None
    host: str | None = None
    repository: str | None = None
    settings_url: str | None = None


class WebhookGitHubAppOut(BaseModel):
    """
    Whether this server's GitHub App already deploys the repository.

    Attributes:
        configured: Whether this server has an App.
        hooks_active: Whether the App's webhook points at this server.
        covers_repository: Whether a push reaches the application through the
            App, so a webhook of its own would deploy twice.
        account: The account of the covering installation.
        repository_selection: ``all`` or ``selected``.
        settings_url: Where to change the installation's repositories.
    """

    configured: bool
    hooks_active: bool
    covers_repository: bool
    account: str | None = None
    repository_selection: str | None = None
    settings_url: str | None = None


class WebhookReceivedOut(BaseModel):
    """
    One delivery the forge sent.

    Attributes:
        id: Row id; larger is newer.
        received_at: When it arrived (the last of a burst, for a folded row),
            with a UTC offset.
        provider: ``github``, ``gitea``, ``forgejo``, ``gogs``, ``gitlab``, ``bitbucket`` or ``github-app``; None
            when no credential verified.
        event: The forge's name for the event.
        outcome: ``deploy_started``, ``preview_started``, ``ping``,
            ``ignored_branch``, ``ignored_tag``, ``ignored_event``,
            ``ignored_pull_request``, ``duplicate``, ``bad_signature`` or
            ``locked``.
        branch: The branch a push named.
        detail: One short line of context.
        job_id: The job it queued, to follow in the console's jobs.
        delivery_id: The forge's id for the delivery.
        count: How many identical refusals the row stands for.
    """

    id: int
    received_at: str
    provider: str | None = None
    event: str | None = None
    outcome: str
    branch: str | None = None
    detail: str | None = None
    job_id: str | None = None
    delivery_id: str | None = None
    count: int

    _iso_timestamps = iso_offset_validator("received_at")


class WebhookDeliveriesSummaryOut(BaseModel):
    """
    What the forge has been sending.

    Attributes:
        total: Deliveries kept.
        refused_since_last_verified: Wrong signatures and lockouts since the
            last delivery that verified.
        last: The newest delivery.
        last_verified_at: When the newest delivery that verified arrived.
        last_push_at: When the newest push that deployed arrived.
    """

    total: int
    refused_since_last_verified: int
    last: WebhookReceivedOut | None = None
    last_verified_at: str | None = None
    last_push_at: str | None = None

    _iso_timestamps = iso_offset_validator("last_verified_at", "last_push_at")


class WebhookStatusResponse(BaseModel):
    """
    Everything the guided webhook setup shows about one application.

    Attributes:
        domain: The application.
        enabled: Whether a secret exists. The secret is never in this answer:
            ``POST .../webhook/reveal`` (sudo mode) returns it.
        state: ``disabled``, ``waiting`` (a secret and no delivery yet),
            ``connected`` or ``problem`` (the last delivery was refused).
        layout: ``releases`` or ``inplace``.
        inplace_warning: True when an in-place application deploys on push.
        hooks: Where the forge delivers.
        branch: Which pushes deploy.
        forge: The forge side.
        github_app: Whether the GitHub App already covers the repository.
        deliveries: What the forge has been sending.
    """

    domain: str
    enabled: bool
    state: str
    layout: str
    inplace_warning: bool
    hooks: WebhookHooksOut
    branch: WebhookBranchOut
    forge: WebhookForgeOut
    github_app: WebhookGitHubAppOut
    deliveries: WebhookDeliveriesSummaryOut


class WebhookReceivedResponse(BaseModel):
    """
    The deliveries an application's webhook received, newest first.

    Attributes:
        domain: The application.
        items: The deliveries.
        total: How many are listed.
    """

    domain: str
    items: list[WebhookReceivedOut]
    total: int


def _received_out(delivery: WebhookDelivery) -> WebhookReceivedOut:
    """
    Args:
        delivery: A stored delivery.

    Returns:
        Its API shape.
    """
    return WebhookReceivedOut(
        id=delivery.id,
        received_at=delivery.received_at,
        provider=delivery.provider,
        event=delivery.event,
        outcome=delivery.outcome,
        branch=delivery.branch,
        detail=delivery.detail,
        job_id=delivery.job_id,
        delivery_id=delivery.delivery_id,
        count=delivery.count,
    )


@admin_router.get("/{domain}/webhook", response_model=WebhookStatusResponse)
def webhook_state(
    domain: str, request: Request, session: Annotated[dict, Depends(get_current_session)]
) -> WebhookStatusResponse:
    """
    Report the state of an application's deploy webhook.

    Everything the guided setup needs in one answer: whether the public hooks
    URL exists and the exact payload URL, the content type and events to
    enable at the forge, whether a secret exists (never the secret), which
    branch deploys and whether any push does when none is pinned, whether an
    in-place application deploys on push, whether the GitHub App already
    covers the repository, and what the forge has been sending.

    Args:
        domain: Domain of the application.
        request: The incoming request; its own address is the payload URL's
            fallback when the hooks were not exposed.
        session: The authenticated session.

    Returns:
        The state.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    app = scoped_store().get_app(validated)
    if app is None:  # deleted between the check and the read
        raise HTTPException(status_code=404, detail=f"Application not found: {validated}")
    fallback = f"{str(request.base_url).rstrip('/')}/hooks"
    state = webhook_service.status(app, fallback_base=fallback)
    last = state.deliveries.last
    return WebhookStatusResponse(
        domain=state.domain,
        enabled=state.enabled,
        state=state.state,
        layout=state.layout,
        inplace_warning=state.inplace_warning,
        hooks=WebhookHooksOut(**vars(state.hooks)),
        branch=WebhookBranchOut(**vars(state.branch)),
        forge=WebhookForgeOut(**vars(state.forge)),
        github_app=WebhookGitHubAppOut(**vars(state.github_app)),
        deliveries=WebhookDeliveriesSummaryOut(
            total=state.deliveries.total,
            refused_since_last_verified=state.deliveries.refused_since_last_verified,
            last=_received_out(last) if last is not None else None,
            last_verified_at=state.deliveries.last_verified_at,
            last_push_at=state.deliveries.last_push_at,
        ),
    )


@admin_router.get("/{domain}/webhook/received", response_model=WebhookReceivedResponse)
def webhook_received(
    domain: str,
    session: Annotated[dict, Depends(get_current_session)],
    limit: Annotated[int, Query(ge=1, le=deliveries_log.KEEP_PER_APP)] = 50,
) -> WebhookReceivedResponse:
    """
    List what an application's webhook received, whatever became of it.

    Unlike ``GET .../webhook/deliveries`` (the deployments a webhook queued),
    this is every delivery the forge sent: a ping, a push that deployed, a
    push to another branch, a repeat, a wrong signature. A burst of wrong
    signatures is one entry with a ``count``.

    Args:
        domain: Domain of the application.
        session: The authenticated session.
        limit: Most deliveries to return.

    Returns:
        The deliveries, newest first.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    app = scoped_store().get_app(validated)
    if app is None or app.id is None:
        raise HTTPException(status_code=404, detail=f"Application not found: {validated}")
    items = [_received_out(row) for row in deliveries_log.list_deliveries(app.id, limit=limit)]
    return WebhookReceivedResponse(domain=validated, items=items, total=len(items))


@admin_router.post("/{domain}/webhook/reveal", response_model=WebhookSecretResponse)
def reveal_webhook_secret(
    domain: str,
    request: Request,
    session: Annotated[dict, Depends(require_elevated)],
) -> WebhookSecretResponse:
    """
    Show an application's webhook secret again.

    The forge's settings page needs it pasted in, and the guided setup can be
    reopened after the secret was created; rotating it just to read it would
    break a webhook that works. A secret is a credential, so this is sudo
    mode, needs the permission to reveal secrets, and is audited.

    Args:
        domain: Domain of the application.
        request: The incoming request, for the audit record and the hook URL.
        session: An elevated session.

    Returns:
        The secret in clear and the URL to configure at the forge.

    Raises:
        HTTPException: 404 when the application is unknown or has no secret.
    """
    validated = known_app(domain)
    try:
        secret = webhook_service.reveal_secret(validated)
    except DeploymentError as exc:
        raise HTTPException(status_code=404, detail=f"{exc.message}. {exc.details}") from exc

    audit = get_audit_logger()
    if audit:
        audit.record(
            action="hooks.secret.reveal",
            result="success",
            client_ip=get_client_ip(request),
            actor=actor_label(session),
            resource=f"/api/apps/{validated}/webhook/reveal",
            detail="webhook secret shown",
        )

    return WebhookSecretResponse(
        domain=validated,
        secret=secret,
        hook_url=f"{_hooks_base(request)}/deploy/{validated}",
    )


class RegistryHookResponse(BaseModel):
    """
    Where a container registry delivers for one application.

    Attributes:
        domain: The application.
        supported: Whether it runs an image from a registry; nothing else follows a tag.
        reason: Why not, when it does not.
        image: The image it runs.
        pinned: Whether the image is pinned by digest, which a push never changes.
        enabled: Whether the application has a webhook secret.
        ghcr_url: Where GitHub Container Registry's ``registry_package`` event is sent.
        ghcr_events: The events to enable on the GitHub repository's webhook.
        dockerhub_url: Where Docker Hub's webhook is pointed. Its token is masked
            (``<token>``) until ``POST .../webhook/registry/reveal`` returns it.
        public: Whether the addresses are ones a registry can reach.
    """

    domain: str
    supported: bool
    reason: str | None = None
    image: str | None = None
    pinned: bool = False
    enabled: bool = False
    ghcr_url: str | None = None
    ghcr_events: list[str]
    dockerhub_url: str | None = None
    public: bool = False


def _registry_hook(request: Request, domain: str, *, reveal: bool) -> RegistryHookResponse:
    """
    Describe where a registry delivers for an application.

    Args:
        request: The incoming request, for the address it was opened at.
        domain: A validated domain of an application.
        reveal: Put the real token in the Docker Hub address.

    Returns:
        The answer.

    Raises:
        HTTPException: 404 when the application vanished.
    """
    from noust.integrations import registry_webhook

    app = scoped_store().get_app(domain)
    if app is None:
        raise HTTPException(status_code=404, detail=f"Application not found: {domain}")
    fallback = f"{str(request.base_url).rstrip('/')}/hooks"
    return RegistryHookResponse(
        **{**registry_webhook.describe(app, fallback_base=fallback, reveal=reveal).to_dict()}
    )


@admin_router.get("/{domain}/webhook/registry", response_model=RegistryHookResponse)
def registry_hook_state(
    domain: str, request: Request, session: Annotated[dict, Depends(get_current_session)]
) -> RegistryHookResponse:
    """
    Say what to give a container registry so a push of the image deploys the application.

    Args:
        domain: Domain of the application.
        request: The incoming request.
        session: The authenticated session.

    Returns:
        The addresses; Docker Hub's carries ``<token>`` in place of its token.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    return _registry_hook(request, known_app(domain), reveal=False)


@admin_router.post("/{domain}/webhook/registry/reveal", response_model=RegistryHookResponse)
def reveal_registry_hook(
    domain: str, request: Request, session: Annotated[dict, Depends(require_elevated)]
) -> RegistryHookResponse:
    """
    Show the address Docker Hub is given, token included.

    The token is made from the application's webhook secret and is a credential of the same
    kind: sudo mode, the permission to reveal secrets, and an audit record.

    Args:
        domain: Domain of the application.
        request: The incoming request, for the audit record.
        session: An elevated session.

    Returns:
        The addresses, with the real token.

    Raises:
        HTTPException: 404 when the application is unknown.
    """
    validated = known_app(domain)
    answer = _registry_hook(request, validated, reveal=True)
    audit = get_audit_logger()
    if audit:
        audit.record(
            action="hooks.registry.reveal",
            result="success",
            client_ip=get_client_ip(request),
            actor=actor_label(session),
            resource=f"/api/apps/{validated}/webhook/registry/reveal",
            detail="registry webhook address shown",
        )
    return answer
