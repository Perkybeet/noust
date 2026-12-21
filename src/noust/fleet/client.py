# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
HTTP to a node's API, through its tunnel, with the fleet token.

The central is a client of each node's API exactly as the console is a client
of the local one (rule 3): nothing here knows what an application is. This
module only knows how to reach a node, how to present the token, and how to
turn "could not reach it" and "it refused the token" into the two errors
every caller handles.

The token travels in the ``Authorization`` header and nowhere else: never in
a URL (which ends up in access logs), never in argv, never in a message.

A node whose fleet admission refuses the token is recorded as ``refused`` and
is not presented the token again - by the console's polling, the proxy or
``noust fleet status`` - until the operator asks for it explicitly with ``noust
node test`` (or re-adds the node). Every refused presentation is an audited
failure on the node, and a central that kept retrying a revoked token would
only fill the node's audit log. A 401 is not that word by itself: a route can
answer 401 about a credential of its own, so the central asks the admission
(:data:`ADMISSION_CHECK_PATH`) before it records anything.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any

from noust.core import descriptors, rehearsal_egress
from noust.core.exceptions import (
    FleetUnavailableError,
    NodeError,
    NodeRefusedError,
    NodeUnreachableError,
)
from noust.core.secrets import SecretStore
from noust.core.server_text import say
from noust.core.store import NoustStore, get_store
from noust.fleet.central_calls import MAX_HEARTBEAT
from noust.fleet.keys import TOKEN, secret_name
from noust.fleet.tunnels import CONSOLE, TunnelManager, get_tunnels

if TYPE_CHECKING:
    import httpx


def load_httpx() -> ModuleType:
    """
    Import httpx, the one library the fleet needs beyond the core.

    Imported here rather than at the top of every fleet module so a server that
    never talks to a node starts its console, and runs its CLI, without it.

    Returns:
        The httpx module.

    Raises:
        FleetUnavailableError: httpx is not installed.
    """
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise FleetUnavailableError(
            "The fleet needs the httpx library, which is not installed here",
            details=(
                "Install python3-httpx (python3xx-httpx on openSUSE) or "
                "pip install 'noust[web]', then restart noust-web."
            ),
        ) from exc
    return httpx


#: Who on the central is behind a request. The node honours it only on a
#: fleet token and records it in its audit log. Must match
#: ``noust.web.auth.FLEET_ACTOR_HEADER``.
ACTOR_HEADER = "X-Noust-Actor"

#: The scope that operator holds on the central; the node narrows the fleet
#: token to it. Must match ``noust.web.auth.FLEET_ACTOR_SCOPE_HEADER``.
ACTOR_SCOPE_HEADER = "X-Noust-Actor-Scope"

#: The role that operator's account holds on the central; a 3.1 node grants
#: its own table's permissions for it. Must match
#: ``noust.web.auth.FLEET_ACTOR_ROLE_HEADER``.
ACTOR_ROLE_HEADER = "X-Noust-Actor-Role"
ACTOR_ROLE_PATTERN = re.compile(r"[a-z][a-z_-]{0,31}")

#: ``1`` when that operator is in sudo mode on the central (or is a credential
#: sudo mode does not ask); for a push of the fleet's settings, ``change:<id>``, the
#: reference of the change a person approved. Must match
#: ``noust.web.auth.FLEET_ELEVATED_HEADER``.
ELEVATED_HEADER = "X-Noust-Elevated"

#: What that operator may do, as permissions (4.1): a role the operator edited does not mean the
#: same on two servers, so a node that reads it grants these, cut by its ceiling. A node before 4.1
#: ignores it and reads the role's name. Must match
#: ``noust.web.auth.FLEET_ACTOR_PERMISSIONS_HEADER``.
ACTOR_PERMISSIONS_HEADER = "X-Noust-Actor-Permissions"
ACTOR_PERMISSION_PATTERN = re.compile(r"[a-z][a-z0-9_.]{0,63}")

#: What that operator may do to the server as a whole: by their role on the central, never by one they
#: hold in a team, and nothing for somebody a team is hidden from. A node knows nothing of the
#: central's teams, and this is how it tells the administrator of a team from the server's. Must
#: match ``noust.web.auth.FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER``.
ACTOR_INSTANCE_PERMISSIONS_HEADER = "X-Noust-Actor-Instance-Permissions"

#: How often this central says it calls, in seconds, when it can promise to: the monitor's
#: probe, which runs for as long as the central does. A server that reads it expects to hear
#: again, and says so through its own channels when it does not
#: (:mod:`noust.fleet.central_calls`). Must match ``noust.web.auth.FLEET_HEARTBEAT_HEADER``.
HEARTBEAT_HEADER = "X-Noust-Heartbeat"

#: Who approved a call on this central, and the number of that approval. Must match
#: ``noust.web.api.approvals.APPROVAL_HEADER`` and ``APPROVED_BY_HEADER``.
APPROVAL_HEADERS = ("X-Noust-Approval", "X-Noust-Approved-By")

#: What a central asks a node to learn whether its fleet admission still takes the token: the call
#: ``noust node test`` makes (``noust.fleet.nodes.VERSION_PATH``), which every node since 3.0
#: answers and which checks nothing but the credential. Its 401 is the admission's; a 401 from any
#: other route may be that route's own, about a credential it asks for itself.
ADMISSION_CHECK_PATH = "/api/system/version"

#: What an actor label may look like; the node refuses anything else with 400.
#: Mirrors ``noust.web.auth.FLEET_ACTOR_PATTERN``.
ACTOR_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,63}")

#: What the actor of a push of the fleet's settings looks like
#: (:class:`noust.fleet.settings.signature.SyncSignature`); a node that reads it is 4.1 or later.
SYNC_ACTOR_PATTERN = re.compile(
    r"fleet-sync on behalf of [A-Za-z0-9][A-Za-z0-9._:@+-]{0,63} \(change c[0-9a-f]{12}\)"
)

#: The confirmation that goes with it: the reference of the approved change.
SYNC_ELEVATION_PATTERN = re.compile(r"change:c[0-9a-f]{12}")

#: Scopes an operator on the central can hold.
ACTOR_SCOPES = ("read", "deploy", "admin")

#: Most of a node's answer quoted back in an error.
MAX_QUOTED_BODY = 4000


def actor_label(text: str) -> str:
    """
    Reduce a free-form name to an actor label the node accepts.

    Args:
        text: Such as ``cli:root`` or a session label.

    Returns:
        The label, with anything outside the allowed characters as ``-``,
        at most 64 characters; ``unknown`` when nothing is left.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._:@+-]", "-", text)[:64].lstrip("._:@+-")
    return cleaned if ACTOR_PATTERN.fullmatch(cleaned) else "unknown"


def _quoted(response: httpx.Response) -> str:
    """
    Quote a node's answer for an error's details, verbatim but bounded.

    Args:
        response: The node's response.

    Returns:
        Its body as text, cut at :data:`MAX_QUOTED_BODY` characters.
    """
    http = load_httpx()
    try:
        text = response.text
    except (UnicodeDecodeError, http.ResponseNotRead):
        return ""
    return text[:MAX_QUOTED_BODY]


class NodeClient:
    """
    Talk to one node's API.

    Args:
        node: The node's name on this central.
        tunnels: The tunnel manager; the process-wide one by default.
        timeout: Seconds for each request.
        secrets: Where the node's token is; the process-wide store by default.
        transport: An httpx transport to use instead of the network (tests,
            and the development server's direct URL).
        store: Where the node's status is read and a refusal recorded; the
            process-wide store by default.
        retry_refused: Present the token even to a node recorded as
            ``refused``: what ``noust node test`` and registration do.
        channel: Which connection to the node the calls go over: the console's, or the one the
            copies a central collects go over (:data:`~noust.fleet.tunnels.TRANSFER`), so that a
            request a person waits for never queues behind a large file.
    """

    def __init__(
        self,
        node: str,
        *,
        tunnels: TunnelManager | None = None,
        timeout: float = 30.0,
        secrets: SecretStore | None = None,
        transport: httpx.BaseTransport | None = None,
        store: NoustStore | None = None,
        retry_refused: bool = False,
        channel: str = CONSOLE,
    ) -> None:
        self.node = node
        self.channel = channel
        self._tunnels = tunnels
        self.timeout = timeout
        self._secrets = secrets or SecretStore()
        self._transport = transport
        self._store = store
        self.retry_refused = retry_refused

    def __repr__(self) -> str:
        """Name the client without anything secret."""
        return f"NodeClient(node={self.node!r})"

    @property
    def tunnels(self) -> TunnelManager:
        """The tunnel manager."""
        return self._tunnels or get_tunnels()

    @property
    def store(self) -> NoustStore:
        """The store the node's status is kept in."""
        return self._store or get_store()

    def _refuse_if_refused(self) -> None:
        """
        Stop before presenting a token the node already refused.

        Raises:
            NodeRefusedError: When the node is recorded as ``refused`` and this
                client was not asked to retry; ``status_code`` is 401, what
                the node answered.
        """
        if self.retry_refused:
            return
        record = self.store.get_node(self.node)
        if record is None or record.status != "refused":
            return
        refused = NodeRefusedError(
            f"{self.node} refused this central's fleet token; the central stopped asking it",
            details=(
                "Once the node accepts this central again (noust fleet authorize there, "
                f"or a new join code), run 'noust node test {self.node}' to resume, or "
                f"re-add it: noust node remove {self.node}, then noust node add."
            ),
        )
        refused.status_code = 401
        raise refused

    def mark_refused(self) -> None:
        """Record that the node refused the token, so it is not asked again."""
        self.store.set_node_status(self.node, "refused")

    def admission_check_headers(self) -> dict[str, str]:
        """
        The headers of the call to :data:`ADMISSION_CHECK_PATH`: the token, and no person.

        Nothing a person sent travels with it, so nothing a person sent can make the node refuse it.

        Returns:
            ``Authorization`` with the fleet token, and the ``read`` scope.

        Raises:
            NodeError: As :meth:`auth_headers`.
            NodeRefusedError: When the node is already recorded as refused.
        """
        return self.auth_headers(actor_scope="read")

    def settle_refusal(self, status: int | None) -> bool:
        """
        Record the node as refused when its admission refused the token, and only then.

        This is the one place a node's HTTP answer makes the central stop asking it.

        Args:
            status: What the node answered to :data:`ADMISSION_CHECK_PATH`, or None when it did
                not answer.

        Returns:
            True when the admission refused the token (401), now recorded; False for any other
            answer, or none: the token still works, or nothing says it does not.
        """
        if status != 401:
            return False
        self.mark_refused()
        return True

    def confirm_refused(self) -> bool:
        """
        Ask the node's fleet admission whether it still takes the token, after a 401.

        Returns:
            True when it refused the token, now recorded (:meth:`settle_refusal`).

        Raises:
            NodeRefusedError: When the node was recorded as refused meanwhile.
        """
        http = load_httpx()
        try:
            status: int | None = self._send(
                http, "GET", self.base_url() + ADMISSION_CHECK_PATH, self.admission_check_headers()
            ).status_code
        except (http.TransportError, NodeUnreachableError):
            status = None
        return self.settle_refusal(status)

    def _send(
        self, http: ModuleType, method: str, url: str, headers: dict[str, str], **kw: Any
    ) -> httpx.Response:
        """
        Send one request through the tunnel, with no proxy of the environment on the way.

        Args:
            http: The httpx module.
            method: HTTP method.
            url: The node's address and the path.
            headers: The headers, the token among them.
            **kw: The body and the query, as httpx takes them.

        Returns:
            The answer, whatever its status.

        Raises:
            httpx.TransportError: When the connection fails.
        """
        # trust_env=False: an HTTP(S)_PROXY in the central's environment
        # must never see a request, or a token, meant for a tunnel.
        with http.Client(
            transport=self._transport,
            timeout=self.timeout,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response: httpx.Response = client.request(method, url, headers=headers, **kw)
        return response

    def base_url(self) -> str:
        """
        Return where the node's API answers on this machine, opening the tunnel if needed.

        Returns:
            ``http://127.0.0.1:<port>``.

        Raises:
            NodeError: When the node is not registered.
            NodeUnreachableError: When the tunnel cannot be opened.
        """
        host, port = self.tunnels.endpoint(self.node, self.channel)
        return f"http://{host}:{port}"

    def _token(self) -> str:
        """
        Read the node's fleet token.

        Returns:
            The token.

        Raises:
            NodeError: When none is stored for this node.
        """
        token = self._secrets.read(secret_name(self.node, TOKEN))
        if not token or not token.strip():
            raise NodeError(
                f"No fleet token is stored for node {self.node}",
                details=f"Remove the node and add it again: noust node remove {self.node}",
            )
        return token.strip()

    def auth_headers(
        self,
        actor: str | None = None,
        *,
        actor_scope: str | None = None,
        actor_role: str | None = None,
        elevated: bool | str = False,
        actor_permissions: Iterable[str] | None = None,
        heartbeat: int | None = None,
        actor_instance_permissions: Iterable[str] | None = None,
    ) -> dict[str, str]:
        """
        Build the headers every request to the node carries.

        Args:
            actor: Who on the central acts, such as ``cli:root``; omitted when None. Or the
                signature of a push of the fleet's settings.
            actor_scope: That operator's scope on the central; omitted when
                None, which the node reads as ``read`` (fails closed), never
                ``admin``. A caller with no human actor to narrow to (a
                status poll) should still pass ``read`` explicitly, and one
                acting with this central's own full authority (the CLI,
                which already runs as local root) passes ``admin``.
            actor_role: That operator's account role on the central; omitted
                for a credential with no role (the master token, a token
                issued before accounts), which the node then narrows by
                ``actor_scope`` exactly as a 3.0 node does.
            elevated: Whether that operator is confirmed in sudo mode; or, for a push of the
                fleet's settings, the reference of the change that was approved.
            actor_permissions: What that operator may do on the central, for a node that reads
                it (4.1); omitted when None. An empty collection is sent as such: a person who
                may do nothing is not a credential with no person behind it.
            heartbeat: Seconds between this central's calls, when it can promise to keep calling
                (4.1); omitted when None.
            actor_instance_permissions: Which of those that operator holds over the server as a
                whole, and not through a team; omitted when None, which a node reads as none of
                them for an operator who does not hold ``server.manage``.

        Returns:
            ``Authorization`` with the fleet token, and the actor headers.

        Raises:
            NodeError: When no token is stored, or the actor, scope, reference or heartbeat is
                malformed.
            NodeRefusedError: When the node already refused the token
                (:meth:`mark_refused`) and this client does not retry.
        """
        self._refuse_if_refused()
        headers = {"Authorization": f"Bearer {self._token()}"}
        if actor is not None:
            if not (ACTOR_PATTERN.fullmatch(actor) or SYNC_ACTOR_PATTERN.fullmatch(actor)):
                raise NodeError(
                    f"Invalid actor label: {actor!r}",
                    details="Build it with noust.fleet.client.actor_label().",
                )
            headers[ACTOR_HEADER] = actor
        if actor_scope is not None:
            if actor_scope not in ACTOR_SCOPES:
                raise NodeError(f"Invalid actor scope: {actor_scope!r}")
            headers[ACTOR_SCOPE_HEADER] = actor_scope
        if actor_role is not None:
            if not ACTOR_ROLE_PATTERN.fullmatch(actor_role):
                raise NodeError(f"Invalid actor role: {actor_role!r}")
            headers[ACTOR_ROLE_HEADER] = actor_role
        for header, listed in (
            (ACTOR_PERMISSIONS_HEADER, actor_permissions),
            (ACTOR_INSTANCE_PERMISSIONS_HEADER, actor_instance_permissions),
        ):
            if listed is None:
                continue
            names = sorted(set(listed))
            if not all(ACTOR_PERMISSION_PATTERN.fullmatch(name) for name in names):
                raise NodeError("Invalid actor permissions: a permission name is malformed")
            headers[header] = ",".join(names)
        if heartbeat is not None:
            if (
                isinstance(heartbeat, bool)
                or not isinstance(heartbeat, int)
                or not 1 <= heartbeat <= MAX_HEARTBEAT
            ):
                raise NodeError(
                    f"Invalid heartbeat: {heartbeat!r}",
                    details=f"It is whole seconds, from 1 to {MAX_HEARTBEAT}.",
                )
            headers[HEARTBEAT_HEADER] = str(heartbeat)
        if isinstance(elevated, str):
            if not SYNC_ELEVATION_PATTERN.fullmatch(elevated):
                raise NodeError(
                    f"Invalid reference of a change: {elevated!r}",
                    details="Build it with SyncSignature.elevation.",
                )
            headers[ELEVATED_HEADER] = elevated
        elif elevated:
            headers[ELEVATED_HEADER] = "1"
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        content: bytes | None = None,
        params: dict[str, Any] | None = None,
        actor: str | None = None,
        actor_scope: str | None = None,
        actor_role: str | None = None,
        elevated: bool | str = False,
        actor_permissions: Iterable[str] | None = None,
        heartbeat: int | None = None,
        actor_instance_permissions: Iterable[str] | None = None,
        approval: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """
        Send one request to the node's API and return its answer.

        Args:
            method: HTTP method.
            path: Absolute path on the node, such as ``/api/apps``.
            json: Body, sent as JSON.
            content: Body, sent as raw bytes (one chunk of a bundle on its way to a node).
            params: Query parameters.
            actor: Who on the central acts.
            actor_scope: That operator's scope on the central.
            actor_role: That operator's account role on the central; see
                :meth:`auth_headers`.
            elevated: Whether that operator is in sudo mode on the central, or the reference of
                the change a push of the fleet's settings carries (see :meth:`auth_headers`).
            actor_permissions: What that operator may do on the central; see
                :meth:`auth_headers`.
            heartbeat: How often this central says it calls; see :meth:`auth_headers`.
            actor_instance_permissions: What that operator may do to the server as a whole; see
                :meth:`auth_headers`.
            approval: The approval of a second person this central took for the call, in
                :data:`APPROVAL_HEADERS`.

        Returns:
            The response, whatever its status, except 403 and a 401 of the node's fleet admission.
            A 401 the admission did not give (:meth:`confirm_refused`) is a route's own, and is
            returned as it came.

        Raises:
            NodeError: When the path is not a path on the node.
            NodeUnreachableError: When the tunnel or the connection fails.
            NodeRefusedError: When the node answers 403, or its admission refuses the token (a
                401 it confirms is recorded, and the node is not asked again until
                ``noust node test``), or it already refused it.
        """
        if not path.startswith("/") or path.startswith("//") or any(c in path for c in "\r\n"):
            raise NodeError(f"Not a path on the node: {path!r}")
        headers = self.auth_headers(
            actor,
            actor_scope=actor_scope,
            actor_role=actor_role,
            elevated=elevated,
            actor_permissions=actor_permissions,
            heartbeat=heartbeat,
            actor_instance_permissions=actor_instance_permissions,
        )
        headers.update({name: (approval or {})[name] for name in APPROVAL_HEADERS if approval})
        url = self.base_url() + path
        rehearsal_egress.admit(method, url)
        http = load_httpx()
        try:
            response = self._send(
                http, method, url, headers, json=json, content=content, params=params
            )
        except http.TransportError as exc:
            tunnel = self.tunnels.status(self.node).get("last_error") or ""
            raise NodeUnreachableError(
                f"{self.node} did not answer through its tunnel ({type(exc).__name__})",
                details="\n".join(part for part in (str(exc), tunnel) if part),
            ) from exc
        if response.status_code == 401:
            # The check itself needs no second asking; any other route's 401 may be about a
            # credential of its own, which is that request's answer and not the node's word on
            # this central: the admission says which.
            checked = method.upper() == "GET" and path == ADMISSION_CHECK_PATH
            if not (self.settle_refusal(401) if checked else self.confirm_refused()):
                return response
        if response.status_code in (401, 403):
            refused = NodeRefusedError(
                f"{self.node} refused the fleet token (HTTP {response.status_code})",
                details=(
                    "If the token was revoked on the node, authorize this central there "
                    f"again and re-add it: noust node remove {self.node}, then noust node "
                    f"add.\n\n{_quoted(response)}"
                ).rstrip(),
                output=_quoted(response),
            )
            refused.status_code = response.status_code
            raise refused
        return response

    def _starved(self, response: httpx.Response) -> NodeError | None:
        """
        Recognise the answer of a node whose console has run out of file descriptors.

        Args:
            response: What the node answered, at an error status.

        Returns:
            The error that says so, with the node's own words beside what to do; None for any
            other answer.
        """
        if response.status_code != 503:
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict) or body.get("error") != descriptors.ERROR_CODE:
            return None
        said = say("fleet.node_descriptors_exhausted", node=self.node, command="noust web restart")
        return NodeError(
            said.text,
            f"{said.hint}\n\nThe node said: {_quoted(response)}",
            output=_quoted(response),
            coded=said,
        )

    def get_json(self, path: str, **kw: Any) -> Any:
        """
        GET a path and return the JSON the node answered.

        Args:
            path: Absolute path on the node.
            **kw: Passed to :meth:`request`.

        Returns:
            The decoded body.

        Raises:
            NodeError: When the node answers an error status (its body is in
                the details, verbatim) or something that is not JSON.
            NodeUnreachableError: As :meth:`request`.
            NodeRefusedError: As :meth:`request`.
        """
        response = self.request("GET", path, **kw)
        if response.status_code >= 400:
            starved = self._starved(response)
            if starved is not None:
                raise starved
            raise NodeError(
                f"{self.node} answered {response.status_code} to GET {path}",
                details=_quoted(response),
                output=_quoted(response),
            )
        try:
            return response.json()
        except ValueError as exc:
            raise NodeError(
                f"{self.node} answered GET {path} with something that is not JSON",
                details=_quoted(response),
            ) from exc
