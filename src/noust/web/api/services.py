# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Services API endpoints.

Provides endpoints for managing systemd services.

Two rules govern this module:

- **Every name is validated before it becomes a path.** The panel runs as root,
  and a unit name arriving in a JSON body is not constrained by the router's
  path matching. Names go through :func:`noust.validators.names.validate_service_name`
  and paths through :func:`noust.validators.names.resolve_within`, so a write can
  only ever land inside :data:`SYSTEMD_UNIT_DIR`.
- **Handlers are synchronous.** They call systemctl and journalctl, which block.
  Declared ``async def`` they would run on the event loop and freeze the whole
  panel for every other request; declared ``def``, FastAPI runs them in the
  threadpool.
- **Noust's own units are not services here.** The console, the monitor and
  the units behind cron jobs and backup schedules are refused to every
  mutation, and the console's and the monitor's journals need ``admin``: see
  :func:`_refuse_own_unit` and :func:`get_service_logs`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from noust.core import legacy_names, paths
from noust.core.app_tags import MAX_TAGS, validate_tag
from noust.core.audit import record as audit_record
from noust.core.config import SYSTEMD_DIR, Config
from noust.core.exceptions import NoustError, ServiceError, ValidationError
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.redact import scrubber_for
from noust.core.resource_tags import KIND_SERVICE, ResourceTags
from noust.core.store import get_store
from noust.managers.app_names import current_unit_name, prefixed_is_anothers
from noust.managers.service_manager import ServiceManager, readable_unit_name
from noust.validators.environment import unit_command
from noust.validators.names import resolve_within, validate_service_name
from noust.web.api.auth import get_current_session
from noust.web.api.deps import NoustErrorRoute, require_elevated
from noust.web.auth import ensure_scope
from noust.web.permissions.principal import actor_of

# The error boundary: ValidationError and SecurityError from name/path
# validation used to be caught by hand at every call site and turned into an
# HTTPException(400) that duplicated exactly what NoustErrorRoute already does
# for any NoustError. Letting them propagate is the one implementation.
router = APIRouter(route_class=NoustErrorRoute)

#: Directory unit files are read from and written to. Module level on purpose:
#: the path used to be interpolated inline at each call site, which made the
#: write path impossible to exercise in a test and is how the traversal
#: survived. Tests point this at a sandbox.
SYSTEMD_UNIT_DIR: Path = SYSTEMD_DIR

#: Units created by older Noust versions carry this prefix.
LEGACY_PREFIX = legacy_names.UNIT_PREFIX

#: The one classifier of Noust's own units, bound when this module is
#: imported: the tests swap ``ServiceManager`` for a recording stub, and the
#: refusal must not depend on what a stub chose to implement.
_is_own_unit_name = ServiceManager._is_own_unit_name

#: Where each of Noust's own units is managed instead, keyed by the unit name
#: or, for scheduled work, by its prefix. Every key is covered by
#: ``ServiceManager.OWN_UNITS`` or ``ServiceManager.OWN_UNIT_PREFIXES``.
_OWN_UNIT_HINTS: dict[str, str] = {
    "noust-web": (
        "noust-web is the console itself. Manage it on the machine with 'noust web stop', "
        "'noust web restart', 'noust web enable' or 'noust web disable'."
    ),
    "noust-monitor": (
        "noust-monitor is Noust's process monitor. Manage it on the machine with "
        "'noust monitor enable', 'noust monitor disable' or 'noust monitor uninstall'."
    ),
    "noust-cron-": (
        "This unit runs a cron job. Manage it from Cron (/api/cron) or with 'noust cron ...', "
        "which keeps its timer in step."
    ),
    "noust-backup-": (
        "This unit runs a backup schedule. Manage it from Backups (/api/backup-schedules) "
        "or with 'noust backup schedule ...', which keeps its timer in step."
    ),
}

#: Units whose journal is the console's or the monitor's own output, which only an
#: admin credential reads, here and on ``/ws/logs``. Under both names: journald keeps the
#: journal of the console's name before 3.0, and it must not become readable by
#: spelling the old name.
OWN_JOURNAL_UNITS = frozenset(
    {paths.WEB_UNIT, paths.MONITOR_UNIT, paths.LEGACY_WEB_UNIT, paths.LEGACY_MONITOR_UNIT}
)


#: Values systemd accepts for ``Restart=``.
VALID_RESTART_POLICIES = frozenset(
    {
        "no",
        "always",
        "on-success",
        "on-failure",
        "on-abnormal",
        "on-abort",
        "on-watchdog",
    }
)

#: Accounts a unit may run as.
USER_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,31}\$?$")

#: Environment variable names, as accepted by the shell and by systemd.
ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ServiceInfo(BaseModel):
    """
    Service information.

    Attributes:
        managed: Whether Noust manages this unit. False only when listing with
            ``noust_only=false``, which walks every unit on the host; such a
            row carries systemd's state fields and nothing else (``enabled``
            false, no PID, memory or uptime), read from the one listing.
        active_state: Systemd's own ``ActiveState`` (``active``, ``failed``,
            ``activating``, ...). Distinguishes a unit systemd is repeatedly
            restarting from one that is cleanly stopped, which ``active``
            alone cannot: both report ``active=false`` between attempts.
        sub_state: Systemd's own ``SubState`` (``running``, ``dead``,
            ``auto-restart``, ...), the finer-grained half of the same story.
        result: Systemd's own ``Result`` for the last run (``success``,
            ``exit-code``, ``signal``, ...).
        scheduled: A timer starts this unit (a backup, a cron job). Between two runs it is
            inactive by design: it waits for its timer, and is not stopped.
        tags: The unit's tags, sorted.
    """

    name: str
    description: str | None = None
    active: bool
    enabled: bool
    status: str
    pid: int | None = None
    uptime: str | None = None
    memory: str | None = None
    managed: bool = True
    active_state: str | None = None
    sub_state: str | None = None
    result: str | None = None
    scheduled: bool = False
    tags: list[str] = Field(default_factory=list)


class ServiceTagsResponse(BaseModel):
    """
    The tags of one unit.

    Attributes:
        service: The unit.
        tags: Its tags, sorted.
        max_tags: How many a unit may carry.
    """

    service: str
    tags: list[str]
    max_tags: int = MAX_TAGS


class SetServiceTagsRequest(BaseModel):
    """The tags a unit is to carry; any it has that are not here are removed."""

    tags: list[str] = Field(default_factory=list)


class ServiceListResponse(BaseModel):
    """Response for listing services."""

    services: list[ServiceInfo]
    total: int


class ServiceActionResponse(BaseModel):
    """Response for service actions."""

    success: bool
    message: str
    service: str


class ServiceLogsResponse(BaseModel):
    """Response for reading a service's journal."""

    service: str
    logs: str
    lines: int


class ServiceConfigResponse(BaseModel):
    """
    Response for reading a service's unit file.

    A separate class from :class:`UpdateServiceConfigRequest`, even though the
    ``config`` field is the same string in both directions: sharing one model
    between a request and a response body makes FastAPI generate distinct
    input and output schemas for it, and a field with a default would then
    come out optional to send but required to receive - correct for neither
    direction. ``path`` has no default either way, so this stays simple, but
    the module keeps every read-only body in its own class for that reason.
    """

    service: str
    config: str
    path: str


class CreateServiceRequest(BaseModel):
    """
    Request to create a new service.

    ``user`` left unset resolves to the configured ``service_user`` (the same
    source the CLI uses), never to root. An operator who explicitly asks for
    "root" still gets root.
    """

    name: str
    command: str | None = None
    user: str | None = None
    working_directory: str = "/var/www"
    restart: str = "always"
    environment: dict | None = None
    raw_content: str | None = None  # Raw systemd unit content for advanced mode


class UpdateServiceConfigRequest(BaseModel):
    """Request to update service configuration."""

    config: str


class VerifyUnitRequest(BaseModel):
    """Request to check a candidate unit file before it is saved."""

    content: str


class VerifyUnitResponse(BaseModel):
    """
    Result of checking a candidate unit file.

    Attributes:
        success: Whether systemd-analyze accepted it.
        output: Its own explanation, verbatim - empty on a clean pass.
    """

    success: bool
    output: str


def _unit_path(service_name: str) -> Path:
    """
    Build the unit file path for an already validated service name.

    Args:
        service_name: Validated unit name, without the ``.service`` suffix.

    Returns:
        The absolute unit file path, guaranteed to be inside SYSTEMD_UNIT_DIR.

    Raises:
        ValidationError: When the resulting name is not a usable path component.
        SecurityError: When the path would leave the unit directory, including
            through a symlink already present in it.
    """
    return resolve_within(SYSTEMD_UNIT_DIR, f"{service_name}.service")


def _resolve_unit(name: str) -> tuple[str, Path]:
    """
    Validate a requested service name and locate its unit file.

    Mirrors the legacy-prefix lookup of
    :meth:`noust.managers.service_manager.ServiceManager._resolve_service_name`,
    but against :data:`SYSTEMD_UNIT_DIR` instead of a hardcoded directory, so the
    API and its tests agree on where units live.

    This is not the same duplicate ``delete_service`` used to be: it goes
    through :func:`noust.validators.names.resolve_within`, which refuses a name
    that resolves through a symlink planted inside the unit directory to a
    file outside it. ``ServiceManager.inspect_unit`` does not perform that
    check - it trusts its own directory - so this stays as the request's own
    containment guard, independent of whatever manager ends up doing the
    write.

    Args:
        name: Service name as supplied by the client.

    Returns:
        Tuple of the resolved unit name and its path.

    Raises:
        ValidationError: When the name is not a safe unit name.
        SecurityError: When the unit path would leave the unit directory.
    """
    service_name = validate_service_name(name).removesuffix(".service")
    store = get_store()
    base = current_unit_name(store, service_name)

    legacy_name = f"{LEGACY_PREFIX}{base}"
    legacy_path = _unit_path(legacy_name)
    if legacy_path.exists() and not prefixed_is_anothers(store, base):
        return legacy_name, legacy_path

    return base, _unit_path(base)


def _own_unit(*names: str) -> str | None:
    """
    Find which of the given names, if any, is one of Noust's own units.

    Args:
        names: Unit names without the ``.service`` suffix: the one the client
            spelled and the one it resolved to, which differ when ``web``
            resolves to a ``noust-web.service`` on disk.

    Returns:
        The first of them that is Noust's own, or None.
    """
    return next((name for name in names if _is_own_unit_name(name)), None)


def _refuse_own_unit(*names: str) -> None:
    """
    Refuse a mutation of Noust's own units through the services API.

    The console and the monitor are managed units, so every services
    endpoint used to accept them: an admin token could stop ``noust-web``
    without sudo mode and take the console down under its own operator. The
    units behind cron jobs and backup schedules have their own API, which
    keeps each one's timer and store row in step; acting on the unit alone
    leaves them out of step. Checked here, before the manager is built,
    because the manager itself must keep managing these units for the CLI.

    Args:
        names: Unit names without the ``.service`` suffix, as for
            :func:`_own_unit`.

    Raises:
        NoustPermissionError: 403, naming where the unit is managed instead.
    """
    own = _own_unit(*names)
    if own is None:
        return
    # The names these units had before 3.0 get the same hint.
    key = (
        paths.UNIT_PREFIX + own.removeprefix(paths.LEGACY_UNIT_PREFIX)
        if own.startswith(paths.LEGACY_UNIT_PREFIX)
        else own
    )
    hint = _OWN_UNIT_HINTS.get(key) or next(
        (text for prefix, text in _OWN_UNIT_HINTS.items() if key.startswith(prefix)),
        "Manage it with the 'noust' command that created it.",
    )
    raise NoustPermissionError(
        f"{own} is one of Noust's own units and cannot be changed through the services API",
        details=hint,
    )


def _requested_name(name: str) -> str:
    """
    Validate a client-supplied unit name and strip its ``.service`` suffix.

    Args:
        name: Service name as supplied by the client.

    Returns:
        The bare unit name.

    Raises:
        ValidationError: When the name is not a safe unit name.
    """
    return validate_service_name(name).removesuffix(".service")


def _reject_control_characters(value: str, field: str) -> str:
    """
    Refuse values that could smuggle extra directives into a unit file.

    A newline in ``ExecStart=`` is a new systemd directive, so simple mode must
    not accept one even though advanced mode lets an operator write a whole unit
    by hand.

    Args:
        value: The field value.
        field: Field name, used in the error message.

    Returns:
        The value, unchanged.

    Raises:
        ValidationError: When the value contains a control character.
    """
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValidationError(
            f"Invalid {field}: control characters are not allowed",
            details=(
                f"Remove line breaks and control characters from {field}, or use "
                "advanced mode to supply the whole unit file."
            ),
        )
    return value


def _render_unit(data: CreateServiceRequest, service_name: str) -> str:
    """
    Render a unit file from the simple-mode fields of a create request.

    Args:
        data: The create request.
        service_name: The already validated unit name.

    Returns:
        The unit file content.

    Raises:
        ValidationError: When any field would corrupt the unit file.
    """
    if not data.command:
        raise ValidationError(
            "Command is required in simple mode",
            details="Provide 'command', or send 'raw_content' with a full unit file.",
        )

    command = unit_command(_reject_control_characters(data.command, "command"))
    working_directory = _reject_control_characters(data.working_directory, "working_directory")

    if not working_directory.startswith("/"):
        raise ValidationError(
            f"Working directory must be absolute: {working_directory!r}",
            details="systemd rejects relative WorkingDirectory values.",
        )

    # An unset field means "use what the CLI uses", not root: the same
    # resolution the manager itself applies in create_service().
    user = data.user or Config().service_user
    if not USER_NAME_PATTERN.fullmatch(user):
        raise ValidationError(
            f"Invalid user: {user!r}",
            details="Use an existing account name made of letters, digits, '_' and '-'.",
        )

    if data.restart not in VALID_RESTART_POLICIES:
        raise ValidationError(
            f"Invalid restart policy: {data.restart!r}",
            details=f"Use one of: {', '.join(sorted(VALID_RESTART_POLICIES))}.",
        )

    env_section = ""
    if data.environment:
        env_lines = []
        for key, value in data.environment.items():
            if not ENV_KEY_PATTERN.fullmatch(str(key)):
                raise ValidationError(
                    f"Invalid environment variable name: {key!r}",
                    details=(
                        "Names must start with a letter or '_' and contain only "
                        "letters, digits and '_'."
                    ),
                )
            text = _reject_control_characters(str(value), f"environment value for {key}")
            if '"' in text or "\\" in text:
                raise ValidationError(
                    f"Invalid environment value for {key}",
                    details="Double quotes and backslashes are not supported here.",
                )
            env_lines.append(f'Environment="{key}={text}"')
        env_section = "\n".join(env_lines) + "\n"

    return f"""[Unit]
Description=Noust Service: {service_name}
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={working_directory}
ExecStart={command}
Restart={data.restart}
RestartSec=5
{env_section}
[Install]
WantedBy=multi-user.target
"""


def _service_info(name: str, description: str | None, live_status: dict) -> ServiceInfo:
    """
    Build the API model from a manager status dict.

    Args:
        name: Unit name, used when the status dict did not resolve one (it
            always does, but a scripted test double is not obliged to).
        description: What the store records as the unit's command, or None
            for a unit the store has never heard of.
        live_status: As :meth:`ServiceManager.get_status` returns it.

    Returns:
        The API representation.
    """
    # systemctl show reports MainPID as a string, "0" for a stopped unit and
    # "" from a status a scripted test double left blank; neither is a pid.
    raw_pid = live_status.get("pid")
    pid = int(raw_pid) if raw_pid is not None and raw_pid not in ("", "0") else None

    return ServiceInfo(
        name=live_status.get("name") or name,
        description=description,
        active=live_status.get("active", False),
        enabled=live_status.get("enabled", False),
        status="running" if live_status.get("active") else "stopped",
        pid=pid,
        uptime=live_status.get("uptime"),
        memory=live_status.get("memory"),
        managed=bool(live_status.get("managed", True)),
        active_state=live_status.get("active_state") or None,
        sub_state=live_status.get("sub_state") or None,
        result=live_status.get("result") or None,
        scheduled=bool(live_status.get("scheduled")),
    )


@router.get("", response_model=ServiceListResponse)
def list_services(
    request: Request,
    noust_only: bool | None = Query(
        default=None, description="Only show the units Noust manages (the default)"
    ),
    legacy_only: bool | None = Query(
        default=None,
        alias=legacy_names.ONLY_PARAMETER,
        deprecated=True,
        description="The name noust_only had before 3.0; read when noust_only is absent",
    ),
    state: Annotated[
        Literal["failed", "running", "stopped", "scheduled"] | None,
        Query(
            description="Only the units in this state. 'failed' also keeps the ones "
            "systemd keeps restarting, and 'scheduled' the ones a timer starts, between two "
            "runs; the console's Services page filters the same way"
        ),
    ] = None,
    tag: Annotated[str | None, Query(description="Only the units that carry this tag")] = None,
    session: dict = Depends(get_current_session),
):
    """
    List services.

    ``noust_only`` (the default; it had another name before 3.0, which is still read) lists
    the units Noust manages - the one
    definition in :meth:`~noust.managers.service_manager.ServiceManager.managed_units`
    the console's top bar counts too, so the two always agree. Set it to false
    for a full inventory of every unit on the host, each flagged ``managed``,
    which is how a diagnostics view tells a foreign unit's own crash loop from
    one of Noust's own. A foreign unit carries only its state: it is listed
    from systemd's own listing, never probed or acted on.

    ``state`` narrows the list to the units in one state. ``noust_only=false&state=failed``
    is what a degraded server's security check sends the operator to: every failed
    unit on the host, Noust's or not.
    """
    only = noust_only if noust_only is not None else legacy_only
    wanted = validate_tag(tag) if tag is not None else None
    statuses = ServiceManager(verbose=False).list_statuses(all_services=only is False, state=state)
    commands = {service.name: service.command for service in get_store().list_services()}
    tagged = ResourceTags().by_resource(KIND_SERVICE)
    result = []
    for status in statuses:
        info = _service_info(status["name"], commands.get(status["name"]), status)
        info.tags = tagged.get(info.name, [])
        if wanted is None or wanted in info.tags:
            result.append(info)
    return ServiceListResponse(services=result, total=len(result))


@router.post("/verify", response_model=VerifyUnitResponse)
def verify_unit(
    data: VerifyUnitRequest, request: Request, session: dict = Depends(get_current_session)
) -> VerifyUnitResponse:
    """
    Check a candidate unit file with systemd-analyze, without saving it.

    Declared before ``/{name}`` on purpose: a parametrised route registered
    first would match ``verify`` as a service name. Used by the unit editor
    to catch a mistake before "save" ever reaches a real unit file.
    """
    success, output = ServiceManager(verbose=False).verify_unit(data.content)
    return VerifyUnitResponse(success=success, output=output)


@router.get("/{name}", response_model=ServiceInfo)
def get_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Get details for a specific service.

    Answers for a unit Noust manages, whether or not the store's services
    table has a row for it (since 0.14.1 an application's unit is named after
    the application and may have none). Any other unit is a 404, which is how
    the console knows to describe it from the all-units listing instead;
    systemd's own escaped names (``systemd-fsck@dev-disk-by\\x2dlabel-BOOT``)
    arrive URL-encoded and get that 404, not a 400.
    """
    service_name = readable_unit_name(name)
    try:
        validate_service_name(service_name)
    except ValidationError as exc:
        # Noust never creates a name its own validator refuses, so this is a
        # unit systemd or a package named: not one of ours.
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}") from exc

    service_manager = ServiceManager(verbose=False)
    info = service_manager.inspect_unit(service_name)
    if not info.exists or not info.managed:
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")

    stored = get_store().get_service(info.unit)
    live_status = service_manager.get_status(info.unit)
    described = _service_info(info.unit, stored.command if stored else None, live_status)
    described.tags = ResourceTags().of(KIND_SERVICE, described.name)
    return described


def _taggable_unit(name: str) -> str:
    """
    Find the unit a tag is going to be attached to.

    The same containment as the actions on a unit: the name is validated and resolved inside
    the unit directory, and a unit with no file is a 404. Noust's own units are taggable (a
    label changes nothing about them); a restart by tag refuses them where it acts.

    Args:
        name: Service name as supplied by the client.

    Returns:
        The unit's name, as the listing names it.

    Raises:
        ValidationError: For an unsafe name.
        SecurityError: For a path that would leave the unit directory.
        HTTPException: 404 when the unit does not exist.
    """
    service_name, service_path = _resolve_unit(name)
    if not service_path.exists():
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")
    return service_name


@router.get("/{name}/tags", response_model=ServiceTagsResponse)
def get_service_tags(
    name: str, session: dict = Depends(get_current_session)
) -> ServiceTagsResponse:
    """
    Read the tags of a service.

    Args:
        name: Service name.
        session: The authenticated session.

    Returns:
        Its tags.
    """
    unit = _taggable_unit(name)
    return ServiceTagsResponse(service=unit, tags=ResourceTags().of(KIND_SERVICE, unit))


@router.put("/{name}/tags", response_model=ServiceTagsResponse)
def put_service_tags(
    name: str, body: SetServiceTagsRequest, session: dict = Depends(get_current_session)
) -> ServiceTagsResponse:
    """
    Make a service carry exactly these tags.

    Args:
        name: Service name.
        body: The tags.
        session: The authenticated session.

    Returns:
        The tags it carries now.

    Raises:
        ValidationError: A tag is not one, or there are too many (400).
    """
    unit = _taggable_unit(name)
    tags = ResourceTags().set(KIND_SERVICE, unit, body.tags)
    audit_record(
        "services.tags.set",
        actor=actor_of(session),
        target=f"service:{unit}",
        details={"tags": tags},
    )
    return ServiceTagsResponse(service=unit, tags=tags)


def _run_service_action(name: str, action: str, past_tense: str) -> ServiceActionResponse:
    """
    Validate a service name and run one systemctl verb through the manager.

    Args:
        name: Service name as supplied by the client.
        action: ServiceManager method to call (start, stop, restart, ...).
        past_tense: Word used in the response message.

    Returns:
        The action response.

    Raises:
        ValidationError: For an unsafe name.
        SecurityError: For a path that would leave the unit directory.
        NoustPermissionError: 403 for one of Noust's own units.
        HTTPException: 404 when the unit does not exist. A failure inside
            ``action`` propagates as whatever NoustError systemd's manager
            raised, mapped by :data:`~noust.web.api.deps._STATUS_BY_ERROR`.
    """
    service_name, service_path = _resolve_unit(name)
    _refuse_own_unit(_requested_name(name), service_name)

    if not service_path.exists():
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")

    service_manager = ServiceManager(verbose=False)
    getattr(service_manager, action)(service_name)

    return ServiceActionResponse(
        success=True,
        message=f"Service {past_tense}: {service_name}",
        service=service_name,
    )


def restart_refusal(name: str) -> str | None:
    """
    Say why a restart of a unit would be refused, without restarting anything.

    Args:
        name: Service name as supplied by the client.

    Returns:
        One sentence, or None when :func:`restart_unit` would go ahead.
    """
    try:
        service_name, service_path = _resolve_unit(name)
        _refuse_own_unit(_requested_name(name), service_name)
    except NoustError as exc:
        return exc.message
    if not service_path.exists():
        return f"There is no unit named {service_name} any more"
    return None


def restart_unit(name: str) -> None:
    """
    Restart a unit the way ``POST /api/services/{name}/restart`` does.

    The one restart for a caller that is not a request for that route (restarting everything
    that carries a tag), so Noust's own units are refused here as they are there.

    Args:
        name: Service name as supplied by the client.

    Raises:
        ValidationError: For an unsafe name.
        NoustPermissionError: 403 for one of Noust's own units.
        HTTPException: 404 when the unit does not exist.
        ServiceError: When systemd refuses the operation.
    """
    _run_service_action(name, "restart", "restarted")


@router.post("/{name}/start", response_model=ServiceActionResponse)
def start_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Start a service.
    """
    return _run_service_action(name, "start", "started")


@router.post("/{name}/stop", response_model=ServiceActionResponse)
def stop_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Stop a service.
    """
    return _run_service_action(name, "stop", "stopped")


@router.post("/{name}/restart", response_model=ServiceActionResponse)
def restart_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Restart a service.
    """
    return _run_service_action(name, "restart", "restarted")


@router.post("/{name}/enable", response_model=ServiceActionResponse)
def enable_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Enable a service to start on boot.
    """
    return _run_service_action(name, "enable", "enabled")


@router.post("/{name}/disable", response_model=ServiceActionResponse)
def disable_service(name: str, request: Request, session: dict = Depends(get_current_session)):
    """
    Disable a service from starting on boot.
    """
    return _run_service_action(name, "disable", "disabled")


@router.get("/{name}/logs", response_model=ServiceLogsResponse)
def get_service_logs(
    name: str,
    request: Request,
    lines: int = Query(default=100, ge=1, le=1000),
    session: dict = Depends(get_current_session),
) -> ServiceLogsResponse:
    """
    Get service logs from journalctl.

    The console's and the monitor's journals need an admin credential, not
    the ``read`` a GET would otherwise ask for: the console logs every SQL
    statement run from it (``noust.audit``), the paths and client addresses of
    every request, and the verbatim output of failed git, certbot and
    notification calls; the monitor logs what it saw of other processes.
    An application's journal is its own output and stays ``read``.
    """
    service_name, _ = _resolve_unit(name)
    if _own_unit(_requested_name(name), service_name) in OWN_JOURNAL_UNITS:
        ensure_scope(request, session, "admin")

    service_manager = ServiceManager(verbose=False)
    try:
        logs = service_manager.logs(service_name, lines=lines) or "No logs available"
    except NoustError as exc:
        logs = f"Error retrieving logs: {exc}"

    # What a unit printed may hold a credential its program echoed (checklist G-12).
    return ServiceLogsResponse(
        service=service_name, logs=scrubber_for(None).scrub(logs), lines=lines
    )


@router.get("/{name}/config", response_model=ServiceConfigResponse)
def get_service_config(
    name: str, request: Request, session: dict = Depends(get_current_session)
) -> ServiceConfigResponse:
    """
    Get the systemd unit file content for a service.

    Simple-mode services inline their environment as ``Environment=`` lines,
    so the unit can carry secrets: reading it needs an admin credential, not
    the ``read`` a GET would otherwise ask for.
    """
    ensure_scope(request, session, "admin")
    service_name, service_path = _resolve_unit(name)

    if not service_path.is_file():
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")

    try:
        content = service_path.read_text()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Error reading config: {exc}") from exc

    return ServiceConfigResponse(service=service_name, config=content, path=str(service_path))


@router.put("/{name}/config", response_model=ServiceActionResponse)
def update_service_config(
    name: str,
    data: UpdateServiceConfigRequest,
    request: Request,
    session: dict = Depends(require_elevated),
):
    """
    Update the systemd unit file content for a service.
    """
    service_name, service_path = _resolve_unit(name)
    _refuse_own_unit(_requested_name(name), service_name)

    if not service_path.is_file():
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")

    # Through the manager, never straight to disk. The manager is where unit
    # ownership is checked, and writing here would let the panel rewrite any
    # unit in /etc/systemd/system, which is the exact hole the ownership guard
    # exists to close.
    #
    # ServiceError is caught explicitly because a rewrite that drops the Noust
    # marker is a conflict with the unit's own management, not a malformed
    # request; NoustErrorRoute's default for an unmapped NoustError is 500,
    # which would be wrong here.
    try:
        ServiceManager(verbose=False).update_config(service_name, data.config)
    except ServiceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return ServiceActionResponse(
        success=True,
        message=f"Configuration updated for {service_name}. Restart the service to apply changes.",
        service=service_name,
    )


@router.post("", response_model=ServiceActionResponse)
def create_service(
    data: CreateServiceRequest, request: Request, session: dict = Depends(require_elevated)
):
    """
    Create a new systemd service.

    Sudo mode, for either form of the request - a raw unit or the fields
    that render one: a unit is a command systemd runs as root, restarted for
    as long as the machine is up, which is the same standing reach editing a
    unit by hand has.
    """
    # Creation goes through the manager so that the name, the environment and
    # the ownership rules are enforced in one place. Writing the file here,
    # which is what this endpoint used to do, meant raw_content could put any
    # content into any unit path as root while the manager's guard looked on.
    #
    # ServiceError is caught explicitly for the same reason as in
    # update_service_config: a name collision is a conflict, not the 500
    # NoustErrorRoute's default would answer for an unmapped NoustError.
    service_name = _requested_name(data.name)
    # A unit named after the console or the monitor would be the one
    # 'noust web enable' or 'noust monitor enable' then finds in their place.
    _refuse_own_unit(service_name)
    service_manager = ServiceManager(verbose=False)
    try:
        if data.raw_content is not None:
            service_manager.create_from_unit(service_name, data.raw_content)
        else:
            if data.restart not in VALID_RESTART_POLICIES:
                raise ValidationError(
                    f"Invalid restart policy: {data.restart!r}",
                    details=f"Use one of: {', '.join(sorted(VALID_RESTART_POLICIES))}.",
                )
            service_manager.create_service(
                name=service_name,
                command=data.command or "",
                working_directory=data.working_directory,
                user=data.user,
                environment=data.environment or {},
                restart=data.restart,
            )
    except ServiceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    service_manager.enable(service_name)

    return ServiceActionResponse(
        success=True, message=f"Service created: {service_name}", service=service_name
    )


@router.delete("/{name}", response_model=ServiceActionResponse)
def delete_service(name: str, request: Request, session: dict = Depends(require_elevated)):
    """
    Delete a systemd service.
    """
    service_name, service_path = _resolve_unit(name)
    _refuse_own_unit(_requested_name(name), service_name)

    if not service_path.is_file():
        raise HTTPException(status_code=404, detail=f"Service not found: {service_name}")

    # Deletion goes through the manager, the one place that checks ownership,
    # unlinks through the filesystem seam (which --dry-run can refuse) and
    # removes the store row. This endpoint used to stop/disable the unit and
    # unlink the file itself, straight past the ownership guard and past the
    # store: a service deleted from the panel kept showing up in
    # 'noust service list' until something else happened to notice the file
    # was gone.
    ServiceManager(verbose=False).delete_service(service_name)

    return ServiceActionResponse(
        success=True, message=f"Service deleted: {service_name}", service=service_name
    )
