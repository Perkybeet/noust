# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
SQLite persistence layer for Noust.

Provides a centralized store for all Noust-managed resources:
- Applications (deployed web apps)
- Sites (Nginx/Apache configurations)
- Services (systemd services)
- Databases (MySQL, PostgreSQL, Redis, MongoDB)
- Deployments (history of every deployment attempt)

The rows hold credentials: ``apps.env_vars`` and ``services.environment`` carry
DATABASE_URL, API keys and generated secrets. So the database file is 0600
inside a 0700 directory, and both are created through
:mod:`noust.core.fs` rather than by SQLite: SQLite creates the file with the
process umask, which is how a store full of passwords ends up world readable,
and a creation that does not go through the seam is a creation ``--dry-run``
cannot stop.
"""

import json
import logging
import os
import re
import sqlite3
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, NoReturn, Optional, TypeVar
from urllib.parse import quote

from noust.core import (
    app_history,
    app_source_reach,
    compose_acceptance,
    domain_certificates,
    paths,
    schema_v12,
    schema_v13,
    schema_v14,
    schema_v15,
    schema_v16,
    schema_v17,
    schema_v18,
)
from noust.core.access import roles_backfill
from noust.core.exceptions import DomainConflictError, DomainError, NoustError, ValidationError
from noust.core.fs import (
    SECRET_DIR_MODE,
    SECRET_MODE,
    DryRunFileSystem,
    FileSystem,
    get_fs,
    is_rehearsal,
)
from noust.core.sqlite_threads import ThreadConnections, configure
from noust.core.teams import backfill as teams_backfill
from noust.core.teams import ownership as teams_ownership

logger = logging.getLogger(__name__)

# Database location: the system store, and the one a non-root user falls back to.
DEFAULT_DB_PATH = paths.STATE_DIR / paths.STORE_NAME
USER_DB_PATH = paths.user_data_dir() / paths.STORE_NAME


def _writable_dir(directory: Path) -> bool:
    """
    Report whether a directory exists and this process may create files in it.

    Args:
        directory: The directory to probe.

    Returns:
        True when it is a directory and writable.
    """
    return directory.is_dir() and os.access(directory, os.W_OK)


def _store_candidates() -> list[tuple[Path, bool]]:
    """
    List every place a store may already be, most authoritative first.

    Returns:
        ``(path, is_system)`` pairs: the system store, then the user's.
    """
    return [(DEFAULT_DB_PATH, True), (USER_DB_PATH, False)]


class StoreError(NoustError):
    """Raised when the store cannot be opened or created."""


class AppType(str, Enum):
    """Application type enumeration."""

    NEXTJS = "nextjs"
    NODEJS = "nodejs"
    PYTHON = "python"
    VITE = "vite"
    STATIC = "static"
    MONOREPO = "monorepo"
    DOCKER_COMPOSE = "docker-compose"
    #: An image from a registry, a Dockerfile or Railpack, run as a Compose
    #: project Noust writes itself (4.0).
    CONTAINER = "container"
    #: A site that was already running when Noust met it - an nginx or Apache site and, when
    #: there is one, a systemd unit the operator wrote. Noust watches and restarts it and
    #: builds, rewrites and deletes nothing (4.0, checklist B-85).
    ADOPTED = "adopted"
    UNKNOWN = "unknown"


#: The application types that run as a Docker Compose project under the compose
#: unit: a stack the repository describes, and a container Noust describes.
COMPOSE_BACKED_TYPES = frozenset({AppType.DOCKER_COMPOSE.value, AppType.CONTAINER.value})


def is_compose_backed(app_type: str | None) -> bool:
    """
    Tell whether an application type runs as a Docker Compose project.

    The one answer to "is this judged by its containers": the unit of such an
    application starts them once and stays active, so what the unit says is
    not what a process does.

    Args:
        app_type: The type recorded on the application.

    Returns:
        True for ``docker-compose`` and ``container``.
    """
    return app_type in COMPOSE_BACKED_TYPES


def is_adopted(app_type: str | None) -> bool:
    """
    Tell whether an application is a site Noust adopted rather than built.

    The one answer to "is this the operator's own": such an application has no deployer, its
    unit and its site are never rewritten, and deleting it forgets it without removing anything.

    Args:
        app_type: The type recorded on the application.

    Returns:
        True for ``adopted``.
    """
    return app_type == AppType.ADOPTED.value


class AppStatus(str, Enum):
    """Application status enumeration."""

    DEPLOYING = "deploying"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"
    UNKNOWN = "unknown"


class WebServer(str, Enum):
    """Web server type enumeration."""

    NGINX = "nginx"
    APACHE = "apache"


class DatabaseEngine(str, Enum):
    """Database engine enumeration."""

    MYSQL = "mysql"
    POSTGRESQL = "postgresql"
    REDIS = "redis"
    MONGODB = "mongodb"
    CLICKHOUSE = "clickhouse"


class DeploymentStatus(str, Enum):
    """Deployment lifecycle status enumeration."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


#: How the certificate ordered for a deployment can end. Absent when none was asked for.
CERTIFICATE_STATES = ("issued", "failed")

#: The most of an authority's refusal that is kept on a deployment.
MAX_CERTIFICATE_OUTPUT = 4000


class DeploymentTrigger(str, Enum):
    """What initiated a deployment."""

    PANEL = "panel"
    CLI = "cli"
    WEBHOOK = "webhook"


class AppLayout(str, Enum):
    """
    How an application's directory is organised.

    ``inplace`` is the v1 layout: the tree the service runs is the tree every
    update rebuilds. ``releases`` builds each deploy in its own directory under
    ``releases/`` and points ``current`` at the active one (see
    :mod:`noust.core.appdir.releases`).
    """

    INPLACE = "inplace"
    RELEASES = "releases"


class ReleaseStatus(str, Enum):
    """Lifecycle of one release of an application."""

    #: Built, not activated yet.
    BUILT = "built"
    #: What ``current`` points at.
    ACTIVE = "active"
    #: Was active until a newer release replaced it.
    SUPERSEDED = "superseded"
    #: Its build or its health check failed; it never served traffic for long.
    FAILED = "failed"
    #: Was active until the operator rolled back to an earlier one.
    ROLLED_BACK = "rolled_back"


class DomainKind(str, Enum):
    """What a domain does for the application it belongs to."""

    #: The domain the application was deployed as. Exactly one per
    #: application; it names the site, the unit and the certificate lineage.
    PRIMARY = "primary"
    #: Serves the application exactly like the primary.
    ALIAS = "alias"
    #: Answers with a permanent redirect to the primary.
    REDIRECT = "redirect"


#: Releases kept on disk when the application does not say otherwise.
DEFAULT_KEEP_RELEASES = 5

#: The fewest and the most releases an application may keep. One is the
#: release that serves (pruning also spares the rollback target); past fifty
#: the directory is a backup strategy, and a poor one.
MIN_KEEP_RELEASES = 1
MAX_KEEP_RELEASES = 50

#: Columns of ``apps`` written only by their own setters
#: (:meth:`NoustStore.set_app_health`, :meth:`NoustStore.set_keep_releases`,
#: and the schema v10 setters), never by :meth:`NoustStore.update_app`'s
#: full-row write.
_OWN_SETTER_COLUMNS = (
    "health_path",
    "health_expect",
    "health_timeout",
    "keep_releases",
    "zero_downtime",
    "active_color",
    "drain_seconds",
    "env_secret_marks",
    "github_installation_id",
    "preview_parent",
    "compose_project",
    "site_name",
    "follow_tags",
    "backup_before_update",
    "identity",
    "project_id",
    "environment_id",
)

#: The columns that say which project and environment a row belongs to. Written
#: when a row is inserted (:mod:`noust.core.teams.ownership` decides where it
#: goes) and by a move (:meth:`noust.core.teams.repository.TeamStore.move_app`),
#: never by the full-row write of a deploy, which would put back where the row
#: was when it read it.
_OWNERSHIP_COLUMNS = ("project_id", "environment_id")

#: A Compose project name as Compose itself accepts it.
_COMPOSE_PROJECT = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
#: A glob over git tag names.
_TAG_PATTERN = re.compile(r"^[A-Za-z0-9._/+*-]{1,100}$")
#: A system account name (useradd's portable subset).
_SYSTEM_ACCOUNT = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def validate_tag_pattern(pattern: str) -> str:
    """
    Check the glob an application follows tags with.

    One implementation for the setter and for ``noust create --follow-tags``,
    which has to refuse a pattern before it deploys anything.

    Args:
        pattern: A glob over tag names, such as ``v*``.

    Returns:
        The pattern.

    Raises:
        ValidationError: The pattern is empty, too long or has characters a
            tag cannot.
    """
    if not _TAG_PATTERN.fullmatch(pattern):
        raise ValidationError(
            f"{pattern!r} is not a tag pattern",
            details="Use a glob over tag names such as 'v*' or 'release-*': letters, "
            "digits and . _ - / + *, at most 100 characters.",
            field="follow_tags",
        )
    return pattern


#: The two instances of an application in zero-downtime mode.
BLUE_GREEN_COLORS = ("blue", "green")

#: Seconds the old instance keeps running after traffic moved, by default,
#: and the most an application may ask for.
DEFAULT_DRAIN_SECONDS = 10
MAX_DRAIN_SECONDS = 300


@dataclass
class App:
    """Application record."""

    id: int | None = None
    domain: str = ""
    app_type: str = AppType.UNKNOWN.value
    source: str = ""
    branch: str | None = None
    port: int | None = None
    app_path: str = ""
    webserver: str = WebServer.NGINX.value
    ssl_enabled: bool = True
    ssl_certificate: str | None = None
    ssl_key: str | None = None
    status: str = AppStatus.UNKNOWN.value
    is_static: bool = False
    env_vars: dict[str, str] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    deployed_at: str | None = None
    # Schema v5. The default is the v1 layout on purpose: a row that does not
    # say otherwise was deployed in place, and treating it as a release app
    # would point its unit at a ``current`` that does not exist.
    layout: str = AppLayout.INPLACE.value
    keep_releases: int = DEFAULT_KEEP_RELEASES
    persistent_paths: list[str] = field(default_factory=list)
    memory_max_mb: int | None = None
    cpu_quota_percent: int | None = None
    tasks_max: int | None = None
    # Schema v9: what the health gate asks. None is the 2.0 behaviour for
    # each: the deployer's path ("/"), any status below 500, and the gate's
    # default wait. Written only through set_app_health, which validates.
    health_path: str | None = None
    health_expect: str | None = None
    health_timeout: int | None = None
    # Schema v10, each written only through its own setter.
    # Blue/green: two instances, one serving (active_color), the other
    # started for the next activation. Off is the restart-in-place of 2.1.
    zero_downtime: bool = False
    active_color: str | None = None
    drain_seconds: int | None = None
    # Environment variables the operator marked secret (True) or not
    # secret (False), overriding what their names and values suggest.
    env_secret_marks: dict[str, bool] = field(default_factory=dict)
    # The GitHub App installation that clones this application's source.
    github_installation_id: int | None = None
    # The application this one previews a pull request of, if it is one.
    preview_parent: str | None = None
    # Schema v13, each written only through its own setter.
    # The Compose project an adopted stack already runs as (None: derived).
    compose_project: str | None = None
    # The web server file that serves this app when it is not named after
    # the domain (an adopted operator site such as "proggest").
    site_name: str | None = None
    # A tag pattern the app deploys instead of following a branch ("v*").
    follow_tags: str | None = None
    # Dump the databases a Compose stack runs before updating it.
    backup_before_update: bool = True
    # The system account the app runs as when it has its own (3.2).
    identity: str | None = None
    # Schema v14: the project and environment it belongs to, set by the store
    # on insert and changed only by a move. None only on a row read from a
    # store that predates teams, which a migration fills.
    project_id: int | None = None
    environment_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        d = asdict(self)
        if isinstance(d.get("env_vars"), dict):
            d["env_vars"] = json.dumps(d["env_vars"])
        if isinstance(d.get("persistent_paths"), list):
            d["persistent_paths"] = json.dumps(d["persistent_paths"])
        d["env_secret_marks"] = json.dumps(d.get("env_secret_marks") or {}, sort_keys=True)
        d["zero_downtime"] = 1 if d.get("zero_downtime") else 0
        d["backup_before_update"] = 1 if d.get("backup_before_update", True) else 0
        return d

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "App":
        """Create from database row."""
        data = dict(row)
        # The webhook secret is deliberately not a field of this dataclass.
        # Every App that leaves the store gets serialised somewhere - API
        # responses, templates, logs - and every redeploy rewrites the whole
        # row from a freshly built App (AppRegistrationHelper.register_app),
        # which would silently blank the column. Keeping the secret off the
        # record makes both impossible at the chokepoint: it is readable only
        # through get_webhook_secret and writable only through
        # set_webhook_secret.
        data.pop("webhook_secret", None)
        if data.get("env_vars"):
            try:
                data["env_vars"] = json.loads(data["env_vars"])
            except (json.JSONDecodeError, TypeError):
                data["env_vars"] = {}
        data["persistent_paths"] = _decode_paths(data.get("persistent_paths"))
        data["env_secret_marks"] = _decode_marks(data.get("env_secret_marks"))
        data["zero_downtime"] = bool(data.get("zero_downtime"))
        data["backup_before_update"] = bool(data.get("backup_before_update", 1))
        return cls(**data)


def runs_as_instances(app: object) -> bool:
    """
    Tell whether an application runs as the blue/green instances of a unit template.

    Zero-downtime mode means two things: for an application with a unit of its
    own, the two instances ``<name>@blue`` and ``<name>@green``; for a Docker
    Compose stack, a relay container beside each web service while it is
    recreated, under its one ordinary unit. Code that names units, ports or
    upstreams asks this, never ``zero_downtime`` alone (a stack read as blue/green
    showed as Stopped and its restart named a unit that does not exist).

    Args:
        app: An application record, or a row of the same shape.

    Returns:
        True only for a zero-downtime application that is not a Compose stack.
    """
    return bool(getattr(app, "zero_downtime", False)) and (
        getattr(app, "app_type", None) != "docker-compose"
    )


def _utc_now() -> str:
    """
    Timestamp a domain row.

    Returns:
        The current time in UTC, ISO 8601 with its offset, so a client in
        another time zone reads it right. Rows backfilled by the v6 migration
        keep their application's own timestamp instead.
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode_marks(raw: Any) -> dict[str, bool]:
    """
    Read the ``env_secret_marks`` column.

    Args:
        raw: The column value: a JSON object of booleans, or NULL.

    Returns:
        The marks. Anything that is not an object of booleans reads as none:
        a damaged column must not stop the application from loading.
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, bool)}


def _decode_paths(raw: Any) -> list[str]:
    """
    Read the ``persistent_paths`` column.

    Args:
        raw: The column value: a JSON list, or NULL.

    Returns:
        The paths. A value that is not a JSON list of strings reads as no
        paths rather than failing every read of the application: the list is
        validated again, path by path, before anything is linked.
    """
    if not raw:
        return []
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(decoded, list):
        return []
    return [str(item) for item in decoded if isinstance(item, str)]


@dataclass
class Site:
    """Site configuration record."""

    id: int | None = None
    app_id: int | None = None
    domain: str = ""
    webserver: str = WebServer.NGINX.value
    config_path: str = ""
    enabled: bool = True
    is_static: bool = False
    document_root: str | None = None
    proxy_port: int | None = None
    ssl_enabled: bool = False
    ssl_certificate: str | None = None
    ssl_key: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Schema v14: where it lives; see App.project_id.
    project_id: int | None = None
    environment_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Site":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class Service:
    """Systemd service record."""

    id: int | None = None
    app_id: int | None = None
    name: str = ""
    unit_file: str = ""
    working_directory: str = ""
    command: str = ""
    user: str = "www-data"
    group: str = "www-data"
    enabled: bool = True
    status: str = "inactive"  # active, inactive, failed
    port: int | None = None
    environment: dict[str, str] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        d = asdict(self)
        if isinstance(d.get("environment"), dict):
            d["environment"] = json.dumps(d["environment"])
        return d

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Service":
        """Create from database row."""
        data = dict(row)
        if data.get("environment"):
            try:
                data["environment"] = json.loads(data["environment"])
            except (json.JSONDecodeError, TypeError):
                data["environment"] = {}
        return cls(**data)


@dataclass
class Database:
    """Database record."""

    id: int | None = None
    app_id: int | None = None
    name: str = ""
    engine: str = DatabaseEngine.MYSQL.value
    host: str = "localhost"
    port: int | None = None
    username: str | None = None
    encoding: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Schema v14: where it lives; see App.project_id.
    project_id: int | None = None
    environment_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Database":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class DatabaseUser:
    """Database user record."""

    id: int | None = None
    database_id: int | None = None
    username: str = ""
    engine: str = DatabaseEngine.MYSQL.value
    host: str = "localhost"
    privileges: str = "ALL"
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "DatabaseUser":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class DeploymentRecord:
    """One deployment attempt, kept as history."""

    id: int | None = None
    domain: str = ""
    status: str = DeploymentStatus.QUEUED.value
    triggered_by: str = DeploymentTrigger.CLI.value
    git_commit: str | None = None
    git_branch: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    log_path: str | None = None
    error: str | None = None
    job_id: str | None = None
    release_id: str | None = None
    commit_message: str | None = None
    #: Schema v9: the backup holding exactly what this deployment produced,
    #: taken by the next in-place update before it changed anything.
    snapshot_backup: str | None = None
    #: Schema v13: a hook or Prisma changed the database's schema, so going
    #: back past this deployment needs the operator's explicit yes.
    schema_changed: bool = False
    #: Schema v13: what each hook ran and how it ended, as JSON.
    hooks: str | None = None
    #: Schema v13: why a successful deployment carries warnings (a
    #: post-deploy hook that failed after the new version was serving).
    warnings: str | None = None
    #: Schema v14: when an operator cancelled the deployment while it was
    #: building, and who. The status stays ``failed``: the column has a CHECK
    #: SQLite cannot alter, so cancelled is a failed row that says so.
    cancelled_at: str | None = None
    cancelled_by: str | None = None
    #: Schema v14: how the certificate ordered for this deployment ended
    #: (``issued`` or ``failed``); None when none was asked for, and on a
    #: deployment from before the column.
    certificate_state: str | None = None
    #: Schema v14: what the authority said when it refused, word for word.
    certificate_output: str | None = None

    @property
    def cancelled(self) -> bool:
        """Whether an operator cancelled this deployment (its status is ``failed``)."""
        return self.cancelled_at is not None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "DeploymentRecord":
        """Create from database row."""
        data = dict(row)
        data["schema_changed"] = bool(data.get("schema_changed"))
        return cls(**data)


@dataclass
class ReleaseRecord:
    """
    One release of an application, as the store remembers it.

    The directory is the truth about what exists;
    :class:`noust.core.appdir.releases.ReleaseManager` reads it. This row is what
    the directory cannot say: when a release was activated and how it ended,
    including the builds that failed and were removed.

    Attributes:
        id: Release id, the directory name under ``releases/``.
        app_id: Application the release belongs to.
        git_commit: Short commit it was built from, None for a source that is
            not a git repository. Named like ``deployments.git_commit``
            because COMMIT is an SQL keyword.
        created_at: When the release was created, ISO 8601 in UTC.
        activated_at: When it last became the active release.
        status: One of :class:`ReleaseStatus`.
        path: The release directory.
    """

    id: str = ""
    app_id: int | None = None
    git_commit: str | None = None
    created_at: str | None = None
    activated_at: str | None = None
    status: str = ReleaseStatus.BUILT.value
    path: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ReleaseRecord":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class DomainRecord:
    """
    One domain an application answers on.

    Attributes:
        id: Row id. None for a primary synthesised for an application whose
            row was written without one.
        app_id: The application.
        domain: The domain, lowercased.
        kind: One of :class:`DomainKind`.
        created_at: When it was added, ISO 8601.
        port: The port of the application this name is proxied to, when it is
            not the application's own (schema v14); None for the application's.
        enabled: Whether the name is served. A name that is switched off keeps its row and
            its port, and the site and the certificate leave it out.
        certificate: ``shared`` when the lineage under the primary domain covers the name,
            ``own`` when it holds a certificate of its own (:mod:`noust.core.domain_certificates`).
    """

    id: int | None = None
    app_id: int | None = None
    domain: str = ""
    kind: str = DomainKind.PRIMARY.value
    created_at: str | None = None
    port: int | None = None
    enabled: bool = True
    certificate: str = "shared"

    def __post_init__(self) -> None:
        """Read the flag the database stores as an integer."""
        self.enabled = bool(self.enabled)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "DomainRecord":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class JobRecord:
    """
    One background job the panel queued, kept so a restart does not erase it.

    The in-memory shape :class:`noust.web.jobs.Job` carries - live progress
    messages, per-line logs kept for the SSE feed - lives only in the panel
    process. This is what survives it: the id, what it was, how it ended, and
    where its captured log lives on disk.
    """

    id: str = ""
    type: str = ""
    name: str = ""
    description: str = ""
    status: str = "pending"
    progress: int = 0
    total_steps: int = 100
    domain: str | None = None
    error: str | None = None
    result_json: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    log_path: str | None = None
    actor: str | None = None
    #: The transient systemd unit the job's work runs in, when it has one: what
    #: a restarted console asks instead of declaring the job interrupted.
    unit: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "JobRecord":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class MonorepoWorkspace:
    """
    Configuration for a workspace app within a monorepo.

    Used by MonorepoDeployer to track individual apps in a Turborepo/pnpm
    workspace monorepo.
    """

    name: str = ""
    path: str = ""
    app_type: str = AppType.UNKNOWN.value
    subdomain: str = ""
    port: int = 3000
    start_command: str | None = None
    health_check: str = "/"
    env_vars: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        d = asdict(self)
        if isinstance(d.get("env_vars"), dict):
            d["env_vars"] = json.dumps(d["env_vars"])
        return d


@dataclass
class PreviewSettings:
    """
    The pull request previews an application allows (schema v10).

    Attributes:
        app_domain: The application previewed.
        base_domain: Wildcard parent the previews answer under, such as
            ``previews.example.com`` for ``*.previews.example.com``.
        max_previews: How many may exist at once.
        ttl_hours: Hours a preview lives without a new push.
        allow_bots: Whether pull requests opened or pushed to by bot
            accounts (Dependabot, Renovate) get a preview. Off by default:
            their code is whatever a dependency update brought in.
        exclude_env: Names of the application's environment variables never
            copied to a preview (production-only secrets).
    """

    app_domain: str
    base_domain: str
    max_previews: int = 3
    ttl_hours: int = 168
    allow_bots: bool = False
    exclude_env: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "PreviewSettings":
        """Create from database row."""
        data = dict(row)
        data["allow_bots"] = bool(data.get("allow_bots"))
        data["exclude_env"] = _decode_names(data.get("exclude_env"))
        return cls(**data)


def _decode_names(raw: Any) -> list[str]:
    """
    Read a column holding a JSON list of names.

    Args:
        raw: The column value.

    Returns:
        The names. Anything that is not a list of strings reads as none, or
        as the strings it holds: a damaged column must not stop the row
        from loading.
    """
    try:
        value = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


@dataclass
class PreviewRecord:
    """
    One pull request's preview (schema v10).

    Attributes:
        parent_domain: The application previewed.
        domain: The preview's own application domain.
        number: The pull (merge) request number.
        branch: The branch it deploys.
        head_sha: The commit last deployed or asked for.
        provider: ``github``, ``gitlab`` or ``gitea``.
        repository: ``owner/repo``, when the provider said.
        comment_ref: The provider's id of the comment Noust keeps updated.
        status: ``pending``, ``deploying``, ``ready``, ``failed`` or
            ``removing``.
        error: Why the last deployment failed, when it did.
        expires_at: When it is removed unless pushed to again (UTC ISO).
    """

    parent_domain: str
    domain: str
    number: int
    branch: str
    provider: str
    expires_at: str
    head_sha: str | None = None
    repository: str | None = None
    comment_ref: str | None = None
    status: str = "pending"
    error: str | None = None
    id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "PreviewRecord":
        """Create from database row."""
        return cls(**dict(row))


@dataclass
class BackupDestinationRecord:
    """
    A remote place backups are copied to (schema v10).

    Attributes:
        name: The operator's name for it, which also names its secret file.
        backend: rclone backend (``s3``, ``sftp``, ``drive``...).
        settings: Options that are not secret, as rclone names them.
        encrypted: Whether copies are encrypted on this side first.
    """

    name: str
    backend: str
    settings: dict[str, str] = field(default_factory=dict)
    encrypted: bool = False
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "BackupDestinationRecord":
        """Create from database row."""
        data = dict(row)
        data["settings"] = _decode_object(data.get("settings"))
        data["encrypted"] = bool(data.get("encrypted"))
        return cls(**data)


@dataclass
class BackupScheduleRecord:
    """
    What an application's backup timer does (schema v10).

    Attributes:
        app_domain: The application backed up.
        schedule: systemd ``OnCalendar`` expression or alias.
        include_databases: Dump the application's databases too.
        retention_count: Local backups kept, at most; None for the default.
        retention_days: Days a local backup is kept, at most; None for no
            age limit.
        retention_bytes: The most the schedule's own local backups may weigh
            together; None for no limit by size.
        remote_only: Delete each scheduled backup from this server once every
            destination holds it and the upload was checked (a server with a
            small disk).
        destinations: Remote copies: ``{"name", "retention_count",
            "retention_days", "retention_gb"}`` per destination.
        project_id: The project it belongs to (schema v14), the application's.
        environment_id: The environment it belongs to, the application's.
    """

    app_domain: str
    schedule: str
    include_databases: bool = True
    retention_count: int | None = None
    retention_days: int | None = None
    retention_bytes: int | None = None
    remote_only: bool = False
    destinations: list[dict[str, Any]] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    project_id: int | None = None
    environment_id: int | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "BackupScheduleRecord":
        """Create from database row."""
        data = dict(row)
        data["include_databases"] = bool(data.get("include_databases"))
        data["remote_only"] = bool(data.get("remote_only"))
        try:
            destinations = json.loads(data.get("destinations") or "[]")
        except (json.JSONDecodeError, TypeError):
            destinations = []
        # Valid JSON that is not a list (null, an object) reads as none too.
        if not isinstance(destinations, list):
            destinations = []
        data["destinations"] = [d for d in destinations if isinstance(d, dict)]
        return cls(**data)


@dataclass
class GitHubAppRecord:
    """
    This server's GitHub App, as GitHub created it (schema v10).

    Its private key, webhook secret and client secret are secret files,
    never columns.
    """

    app_id: int
    slug: str
    name: str | None = None
    owner: str | None = None
    html_url: str | None = None
    client_id: str | None = None
    created_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "GitHubAppRecord":
        """Create from database row."""
        data = dict(row)
        data.pop("id", None)
        return cls(**data)


@dataclass
class GitHubInstallationRecord:
    """An account or organisation the GitHub App is installed on (schema v10)."""

    installation_id: int
    account: str
    account_type: str | None = None
    repository_selection: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "GitHubInstallationRecord":
        """Create from database row."""
        return cls(**dict(row))


#: What a central last learnt about a node (schema v11): never asked yet, its
#: API answered through the tunnel, the tunnel or the API could not be reached,
#: or the node answered 401/403 to the fleet token.
NODE_STATUSES = ("unknown", "reachable", "unreachable", "refused")


@dataclass
class NodeRecord:
    """
    A server this central manages (schema v11).

    Its fleet token, its SSH key pair and its ``known_hosts`` file are secret
    files under ``fleet/nodes/<name>/``, never columns.

    Attributes:
        name: The node's name on this central, unique.
        ssh_host: Host name or address the central connects to.
        ssh_port: SSH port on that host.
        ssh_user: Account whose ``authorized_keys`` holds the central's key.
        host_key: The pinned ``known_hosts`` line, exactly as written to the
            node's own known_hosts file: taken from the join code, never
            learnt on first use.
        console_port: Loopback port the node's console listens on.
        version: Noust version the node last reported.
        status: One of :data:`NODE_STATUSES`.
        last_seen: When the node last answered, ISO 8601 UTC.
        allow_shell: Whether the node allows commands over SSH (always off
            for now: the central never has a shell on a node).
        created_at: When the node was registered.
        updated_at: When the row last changed.
        access_level: The access ceiling the node last published (schema
            v12): ``read``, ``deploy`` or ``admin``; None until it answered
            (a 3.0 node never does). The node enforces it; the central shows
            and respects it.
        host_access: Whether that ceiling includes host access; None when unknown.
        access_read_at: When the ceiling was last read, ISO 8601 UTC.
    """

    name: str
    ssh_host: str
    ssh_port: int
    ssh_user: str
    host_key: str
    console_port: int
    version: str | None = None
    status: str = "unknown"
    last_seen: str | None = None
    allow_shell: bool = False
    created_at: str | None = None
    updated_at: str | None = None
    access_level: str | None = None
    host_access: bool | None = None
    access_read_at: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "NodeRecord":
        """Create from database row."""
        data = dict(row)
        data["allow_shell"] = bool(data.get("allow_shell"))
        if data.get("host_access") is not None:
            data["host_access"] = bool(data["host_access"])
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        """
        Describe the node for JSON output. Nothing secret is in a node row.

        Returns:
            Every field, by name.
        """
        return asdict(self)


_Record = TypeVar("_Record")


def _written(record: _Record | None) -> _Record:
    """
    Return a row just written and read back.

    Args:
        record: What the read found.

    Returns:
        The record.

    Raises:
        NoustError: It was not there, which only a concurrent delete between
            the write and the read can cause.
    """
    if record is None:
        raise NoustError("A row just written could not be read back")
    return record


def _decode_object(raw: Any) -> dict[str, Any]:
    """
    Read a JSON object column.

    Args:
        raw: The column value.

    Returns:
        The object; empty when the column is NULL or not an object.
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


# Schema version for migrations
SCHEMA_VERSION = 18

_DEPLOYMENT_STATUSES_SQL = ", ".join(f"'{status.value}'" for status in DeploymentStatus)
_DEPLOYMENT_TRIGGERS_SQL = ", ".join(f"'{trigger.value}'" for trigger in DeploymentTrigger)

# Schema v2: deployment history as a first-class entity. Shared by the fresh
# install path and the v1-to-v2 migration so there is exactly one definition.
#
# The column is ``triggered_by`` rather than ``trigger``: TRIGGER is a reserved
# word in SQLite, and the services table already shows what a reserved column
# name costs - every statement touching ``"group"`` must remember its quotes or
# fail at runtime.
#
# There is deliberately no foreign key to apps: ON DELETE CASCADE would erase
# the history of a domain at the exact moment - deleting a broken app - when
# the operator most needs to read it. The record outlives the app and survives
# a later redeploy under the same name.
DEPLOYMENTS_SCHEMA_SQL = f"""
-- Deployment history
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ({_DEPLOYMENT_STATUSES_SQL})),
    triggered_by TEXT NOT NULL CHECK (triggered_by IN ({_DEPLOYMENT_TRIGGERS_SQL})),
    git_commit TEXT,
    git_branch TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_s REAL,
    log_path TEXT,
    error TEXT,
    -- Schema v8: what started this deployment and what it built, so the
    -- console can link a job to its deployment and a deployment to its
    -- release without guessing from timing. No foreign keys, for the same
    -- reason there is none to apps: a job or a release row does not outlive
    -- this history, and the history must not either.
    job_id TEXT,
    release_id TEXT,
    commit_message TEXT,
    -- Schema v9: the backup that holds exactly what this deployment
    -- produced. Set by the next in-place update when it takes its
    -- pre-deploy backup; NULL until then, and for every older row.
    snapshot_backup TEXT
);

CREATE INDEX IF NOT EXISTS idx_deployments_domain_started
    ON deployments(domain, started_at DESC);
"""

# Statuses a job row may be in. Mirrors the values of
# ``noust.web.jobs.JobStatus`` without importing it: the store is core and web
# is a client of core, never the reverse, so the accepted set is restated here
# as plain SQL, the same way the deployment statuses above are. The CHECK
# constraint is the enforcement, not a second copy of the enum in Python -
# guards belong at the chokepoint, and the database is the chokepoint for what
# a row is allowed to say about itself.
_JOB_STATUSES_SQL = "'pending', 'running', 'completed', 'failed', 'cancelled'"

# Schema v4: background jobs (deploys, updates, backups... queued from the
# panel), persisted so a panel restart does not erase what was in flight. The
# id is caller-assigned (the job manager's short uuid) rather than an
# autoincrement, because the manager hands out the id before the row exists
# and every subscriber, log line and SSE event needs to agree on it.
JOBS_SCHEMA_SQL = f"""
-- Background jobs queued from the panel
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ({_JOB_STATUSES_SQL})),
    progress INTEGER NOT NULL DEFAULT 0,
    total_steps INTEGER NOT NULL DEFAULT 100,
    domain TEXT,
    error TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    started_at TEXT,
    finished_at TEXT,
    log_path TEXT,
    actor TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_domain ON jobs(domain);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
"""

_RELEASE_STATUSES_SQL = ", ".join(f"'{status.value}'" for status in ReleaseStatus)

# Schema v5: the columns every application gains for the release layout, with
# the defaults that keep an existing row exactly what it was - in place, the
# default retention, nothing persistent, no resource limits. Shared by the
# fresh install path and the v4-to-v5 migration, which is why it is a list of
# column definitions rather than two CREATE TABLE spellings that could drift.
#
# The limits are only columns for now; the unit template learns them later.
APPS_V5_COLUMNS: tuple[tuple[str, str], ...] = (
    ("layout", f"TEXT NOT NULL DEFAULT '{AppLayout.INPLACE.value}'"),
    ("keep_releases", f"INTEGER NOT NULL DEFAULT {DEFAULT_KEEP_RELEASES}"),
    ("persistent_paths", "TEXT NOT NULL DEFAULT '[]'"),
    ("memory_max_mb", "INTEGER"),
    ("cpu_quota_percent", "INTEGER"),
    ("tasks_max", "INTEGER"),
)

# Schema v5: one row per release of an application. Unlike the deployments
# history, a release is state rather than history - the directory it names is
# deleted with the application - so the rows go with the app row.
RELEASES_SCHEMA_SQL = f"""
-- Releases of applications on the release layout
CREATE TABLE IF NOT EXISTS releases (
    id TEXT NOT NULL,
    app_id INTEGER NOT NULL,
    git_commit TEXT,
    created_at TEXT NOT NULL,
    activated_at TEXT,
    status TEXT NOT NULL CHECK (status IN ({_RELEASE_STATUSES_SQL})),
    path TEXT NOT NULL,
    PRIMARY KEY (app_id, id),
    FOREIGN KEY (app_id) REFERENCES apps(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_releases_app_created ON releases(app_id, created_at DESC);
"""

_DOMAIN_KINDS_SQL = ", ".join(f"'{kind.value}'" for kind in DomainKind)

# Schema v6: every name an application answers on, instead of one domain and
# an include_www flag nobody recorded. The rules live in the database, so a
# writer that skips the store's methods is refused all the same: a name
# belongs to one application (UNIQUE), an application has at most one primary
# (the partial index) and a kind is one of three (CHECK). The rows go with
# their application: a domain is state, not history.
DOMAINS_SCHEMA_SQL = f"""
-- Domains every application answers on
CREATE TABLE IF NOT EXISTS domains (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    domain TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ({_DOMAIN_KINDS_SQL})),
    created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_domains_app_id ON domains(app_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_domains_one_primary
    ON domains(app_id) WHERE kind = '{DomainKind.PRIMARY.value}';
"""

# Schema v9: what the health gate asks of an application. NULL, which every
# existing row gets, is the 2.0 behaviour for each. Shared by the fresh
# install path and the v8-to-v9 migration, like APPS_V5_COLUMNS.
APPS_V9_COLUMNS: tuple[tuple[str, str], ...] = (
    ("health_path", "TEXT"),
    ("health_expect", "TEXT"),
    ("health_timeout", "INTEGER"),
)

_APPS_V5_COLUMNS_SQL = "".join(
    f"    {name} {definition},\n" for name, definition in APPS_V5_COLUMNS
)

_APPS_V9_COLUMNS_SQL = "".join(
    f"    {name} {definition},\n" for name, definition in APPS_V9_COLUMNS
)

# Schema v10: blue/green, secret marks, the GitHub installation and the
# preview link. Shared by the fresh install path and the v9-to-v10 migration.
APPS_V10_COLUMNS: tuple[tuple[str, str], ...] = (
    ("zero_downtime", "INTEGER NOT NULL DEFAULT 0"),
    ("active_color", "TEXT"),
    ("drain_seconds", "INTEGER"),
    ("env_secret_marks", "TEXT"),
    ("github_installation_id", "INTEGER"),
    ("preview_parent", "TEXT"),
)

_APPS_V10_COLUMNS_SQL = "".join(
    f"    {name} {definition},\n" for name, definition in APPS_V10_COLUMNS
)

# Schema v10: what 2.2 keeps besides the application rows. Previews and
# schedules are keyed by domain without a foreign key, like deployments: the
# managers that own them remove them with their application, and a row that
# outlives one by a crash is harmless and visible.
V10_SCHEMA_SQL = """
-- Pull request previews an application allows
CREATE TABLE IF NOT EXISTS preview_settings (
    app_domain TEXT PRIMARY KEY,
    base_domain TEXT NOT NULL,
    max_previews INTEGER NOT NULL DEFAULT 3,
    ttl_hours INTEGER NOT NULL DEFAULT 168,
    allow_bots INTEGER NOT NULL DEFAULT 0,
    exclude_env TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- One preview per pull request
CREATE TABLE IF NOT EXISTS previews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_domain TEXT NOT NULL,
    domain TEXT NOT NULL UNIQUE,
    number INTEGER NOT NULL,
    branch TEXT NOT NULL,
    head_sha TEXT,
    provider TEXT NOT NULL,
    repository TEXT,
    comment_ref TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE(parent_domain, number)
);
CREATE INDEX IF NOT EXISTS idx_previews_parent ON previews(parent_domain);

-- Remote places backups are copied to; credentials live in secret files
CREATE TABLE IF NOT EXISTS backup_destinations (
    name TEXT PRIMARY KEY,
    backend TEXT NOT NULL,
    settings TEXT NOT NULL DEFAULT '{}',
    encrypted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Backup schedules: what the noust-backup-* timer of each application does
CREATE TABLE IF NOT EXISTS backup_schedules (
    app_domain TEXT PRIMARY KEY,
    schedule TEXT NOT NULL,
    include_databases INTEGER NOT NULL DEFAULT 1,
    retention_count INTEGER,
    retention_days INTEGER,
    destinations TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- This server's GitHub App: one at most; its keys live in secret files
CREATE TABLE IF NOT EXISTS github_app (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    app_id INTEGER NOT NULL,
    slug TEXT NOT NULL,
    name TEXT,
    owner TEXT,
    html_url TEXT,
    client_id TEXT,
    created_at TEXT NOT NULL
);

-- Accounts and organisations the GitHub App is installed on
CREATE TABLE IF NOT EXISTS github_installations (
    installation_id INTEGER PRIMARY KEY,
    account TEXT NOT NULL,
    account_type TEXT,
    repository_selection TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


_NODE_STATUSES_SQL = ", ".join(f"'{status}'" for status in NODE_STATUSES)

# Schema v11: the fleet. A central's nodes; each node's token, key pair and
# known_hosts file are secret files, never columns, so a copy of the store
# alone opens nothing.
V11_SCHEMA_SQL = f"""
-- Servers this central manages through an SSH tunnel to their console
CREATE TABLE IF NOT EXISTS nodes (
    name TEXT PRIMARY KEY,
    ssh_host TEXT NOT NULL,
    ssh_port INTEGER NOT NULL DEFAULT 22,
    ssh_user TEXT NOT NULL DEFAULT 'root',
    host_key TEXT NOT NULL,
    console_port INTEGER NOT NULL,
    version TEXT,
    status TEXT NOT NULL DEFAULT 'unknown' CHECK (status IN ({_NODE_STATUSES_SQL})),
    last_seen TEXT,
    allow_shell INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _run_script(cursor: sqlite3.Cursor, script: str) -> None:
    """
    Run a static, multi-statement SQL script one statement at a time.

    ``Cursor.executescript`` cannot be used for a schema change that must be
    atomic: it issues an implicit ``COMMIT`` of whatever transaction is
    already pending - even one opened explicitly with ``BEGIN`` - before it
    runs a single statement of the script, and its own statements are never
    covered by a later ``rollback()``. Splitting on SQLite's own statement
    boundary keeps every statement inside the caller's transaction instead,
    so the whole script commits or rolls back with it.

    Args:
        cursor: Cursor already inside the transaction the script's
            statements must join.
        script: A schema script of one or more ``;``-terminated statements,
            exactly what used to be handed to ``executescript``.
    """
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                cursor.execute(statement)
            buffer = ""


SCHEMA_SQL = (
    """
-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Applications table
CREATE TABLE IF NOT EXISTS apps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL UNIQUE,
    app_type TEXT NOT NULL DEFAULT 'unknown',
    source TEXT,
    branch TEXT,
    port INTEGER,
    app_path TEXT NOT NULL,
    webserver TEXT NOT NULL DEFAULT 'nginx',
    ssl_enabled INTEGER NOT NULL DEFAULT 1,
    ssl_certificate TEXT,
    ssl_key TEXT,
    status TEXT NOT NULL DEFAULT 'unknown',
    is_static INTEGER NOT NULL DEFAULT 0,
    env_vars TEXT DEFAULT '{}',
    -- Schema v3: per-application webhook secret; NULL means webhooks are
    -- disabled. Stored in clear on purpose: see set_webhook_secret. The
    -- v2-to-v3 migration adds this same column with ALTER TABLE.
    webhook_secret TEXT,
    -- Schema v5: the release layout columns, from APPS_V5_COLUMNS.
"""
    + _APPS_V5_COLUMNS_SQL
    + """    -- Schema v9: the health check columns, from APPS_V9_COLUMNS.
"""
    + _APPS_V9_COLUMNS_SQL
    + """    -- Schema v10: from APPS_V10_COLUMNS.
"""
    + _APPS_V10_COLUMNS_SQL
    + """    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    deployed_at TEXT
);

-- Sites table (Nginx/Apache configurations)
CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER,
    domain TEXT NOT NULL UNIQUE,
    webserver TEXT NOT NULL DEFAULT 'nginx',
    config_path TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    is_static INTEGER NOT NULL DEFAULT 0,
    document_root TEXT,
    proxy_port INTEGER,
    ssl_enabled INTEGER NOT NULL DEFAULT 0,
    ssl_certificate TEXT,
    ssl_key TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (app_id) REFERENCES apps(id) ON DELETE CASCADE
);

-- Services table (systemd services)
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER,
    name TEXT NOT NULL UNIQUE,
    unit_file TEXT NOT NULL,
    working_directory TEXT NOT NULL,
    command TEXT NOT NULL,
    user TEXT NOT NULL DEFAULT 'www-data',
    "group" TEXT NOT NULL DEFAULT 'www-data',
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'inactive',
    port INTEGER,
    environment TEXT DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (app_id) REFERENCES apps(id) ON DELETE CASCADE
);

-- Databases table
CREATE TABLE IF NOT EXISTS databases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER,
    name TEXT NOT NULL,
    engine TEXT NOT NULL,
    host TEXT NOT NULL DEFAULT 'localhost',
    port INTEGER,
    username TEXT,
    encoding TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (app_id) REFERENCES apps(id) ON DELETE SET NULL,
    UNIQUE(name, engine)
);

-- Database users table
CREATE TABLE IF NOT EXISTS database_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    database_id INTEGER,
    username TEXT NOT NULL,
    engine TEXT NOT NULL,
    host TEXT NOT NULL DEFAULT 'localhost',
    privileges TEXT NOT NULL DEFAULT 'ALL',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (database_id) REFERENCES databases(id) ON DELETE CASCADE,
    UNIQUE(username, engine, host)
);

-- Indexes for performance
CREATE INDEX IF NOT EXISTS idx_apps_domain ON apps(domain);
CREATE INDEX IF NOT EXISTS idx_apps_status ON apps(status);
CREATE INDEX IF NOT EXISTS idx_sites_domain ON sites(domain);
CREATE INDEX IF NOT EXISTS idx_sites_app_id ON sites(app_id);
CREATE INDEX IF NOT EXISTS idx_services_app_id ON services(app_id);
CREATE INDEX IF NOT EXISTS idx_services_name ON services(name);
CREATE INDEX IF NOT EXISTS idx_databases_engine ON databases(engine);
CREATE INDEX IF NOT EXISTS idx_databases_app_id ON databases(app_id);
"""
    + DEPLOYMENTS_SCHEMA_SQL
    + JOBS_SCHEMA_SQL
    + RELEASES_SCHEMA_SQL
    + DOMAINS_SCHEMA_SQL
    + V10_SCHEMA_SQL
    + V11_SCHEMA_SQL
)


class NoustStore:
    """
    SQLite-based persistence store for Noust.

    Thread-safe singleton that manages all Noust resources.
    """

    _instance: Optional["NoustStore"] = None
    _lock = threading.Lock()

    def __new__(cls, db_path: Path | None = None, fs: FileSystem | None = None) -> "NoustStore":
        """Singleton pattern with thread safety."""
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self, db_path: Path | None = None, fs: FileSystem | None = None):
        """
        Initialize the store.

        Args:
            db_path: Custom database path. Defaults to system or user path.
            fs: Filesystem the database file and its directory are created
                through. Defaults to the process-wide one, which is what makes
                ``--dry-run`` and the test doubles work without every call site
                knowing about them.
        """
        # __new__ only guarantees one Python object exists; __init__ still runs
        # once per call to NoustStore(...), on that same object, uncoordinated.
        # Without the lock here, every thread that arrives while the first is
        # still inside _ensure_schema() reads _initialized as False and runs
        # the migrations again itself - harmless by accident (CREATE TABLE IF
        # NOT EXISTS), but the general shape is not: it is the same
        # check-and-set race __new__ already had to be given a lock for.
        with self._lock:
            if self._initialized:
                return

            self._fs = fs
            self._db_path = self._resolve_db_path(db_path)
            self._connections = ThreadConnections()
            self._ensure_schema()
            self._initialized = True

    @property
    def fs(self) -> FileSystem:
        """
        The filesystem every change this store makes on disk goes through.

        Returns:
            The injected filesystem, or the process-wide one.
        """
        return self._fs or get_fs()

    def _resolve_db_path(self, db_path: Path | None = None) -> Path:
        """
        Resolve the database path.

        Priority:
        1. Explicit path provided
        2. A database that already exists, system before user
        3. System path if writable (/var/lib/noust/)
        4. User path (~/.local/share/noust/)

        Nothing is created here. Deciding *where* the database lives is a
        question, not a change, and an early version answered it by trying to
        create the directory, so merely resolving a path left a directory
        behind on a run that was supposed to change nothing.

        **Why an existing database outranks the system location.** The choice
        used to be made purely on whether ``/var/lib/noust`` happened to exist
        and be writable, so it changed the moment somebody created that
        directory - a packaging change, an administrator, or Noust's own monitor
        service, which needs it. On a server whose inventory had always lived
        under ``~/.local/share``, ``noust list`` then answered "No applications
        deployed" about a machine serving seventeen sites. Nothing was lost and
        nothing said so, which is the worst way for a tool to be wrong: the
        records were one directory away and the operator was told they did not
        exist.

        Falling back to a database that is actually there removes the failure
        entirely. A fresh machine still gets the system path, because neither
        file exists and rule 3 decides it.

        Args:
            db_path: Explicit database path, if the caller has one.

        Returns:
            The path the store will use.
        """
        if db_path:
            return Path(db_path)

        # An inventory that exists wins over one that would be created. Two
        # empty files, or none at all, fall through to the usual preference.
        for candidate, system in _store_candidates():
            if not (candidate.is_file() and candidate.stat().st_size > 0):
                continue
            if system and not _writable_dir(candidate.parent):
                continue
            return candidate

        if _writable_dir(DEFAULT_DB_PATH.parent):
            return DEFAULT_DB_PATH

        return USER_DB_PATH

    @property
    def db_path(self) -> Path:
        """Get the database file path."""
        return self._db_path

    def _get_connection(self) -> sqlite3.Connection:
        """
        Get the calling thread's database connection.

        Returns:
            The connection belonging to the calling thread.

        Raises:
            StoreError: If the database file cannot be opened.
        """
        return self._connections.get(self._connect)

    def _connect(self) -> sqlite3.Connection:
        """
        Open the database, refusing to create it.

        ``mode=rw`` instead of the default ``rwc``: the file is created by
        :meth:`_secure_db_file` through the filesystem seam, with 0600 applied
        at creation. If it is missing by the time we connect, the seam declined
        to create it, and letting SQLite create one behind the seam's back is
        exactly the defect the seam exists to remove: a rehearsal that leaves a
        file, and a world-readable one at that.

        Returns:
            A new connection with foreign keys enabled.

        Raises:
            StoreError: If the database file cannot be opened.
        """
        uri = f"file:{quote(str(self._db_path.resolve()))}?mode=rw"
        try:
            connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
        except sqlite3.OperationalError as exc:
            raise StoreError(
                f"Cannot open the Noust database at {self._db_path}",
                details=(
                    "The file is missing or cannot be opened. It is created on the "
                    "first real run; --dry-run deliberately does not create it, so "
                    "run the command once without --dry-run. Otherwise check that "
                    f"{self._db_path.parent} exists and is writable by this user."
                ),
            ) from exc

        connection.row_factory = sqlite3.Row
        # The CLI and the panel open the database from separate processes at
        # once. The default rollback journal takes an exclusive lock for the
        # whole duration of a write and fails the second writer immediately
        # with "database is locked"; WAL lets readers and a writer coexist,
        # and busy_timeout makes a second concurrent writer wait for the first
        # to finish instead of failing on contention that would clear in
        # milliseconds.
        #
        # Switching an existing database's journal mode is itself a write to
        # its first page - it happens the moment the pragma runs, independent
        # of any transaction - so it is skipped under a rehearsal: opening the
        # store to read it must not be how a database on a real server gets
        # rewritten out from under ``--dry-run``.
        wal = () if isinstance(self.fs, DryRunFileSystem) else ("PRAGMA journal_mode = WAL",)
        return configure(connection, "PRAGMA foreign_keys = ON", *wal, "PRAGMA busy_timeout = 5000")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Cursor]:
        """
        Run a database transaction, or rehearse one.

        Every write to the store passes through here, which is why the dry-run
        check lives here rather than in each caller. It is needed because a
        rehearsal that leaves the store changed is worse than one that leaves a
        file changed: the record and the machine then disagree, and the next
        real command acts on a state that never existed.

        Yields:
            A cursor. Under ``--dry-run`` the work is done and then rolled
            back, so a caller that reads back what it just wrote still sees a
            consistent picture inside the transaction.
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            yield cursor
            if is_rehearsal():
                conn.rollback()
            else:
                conn.commit()
        except Exception:
            conn.rollback()
            raise

    @contextmanager
    def _ddl_transaction(self) -> Iterator[sqlite3.Cursor]:
        """
        Run one schema change - the fresh install or a single migration step
        - as one atomic, explicit transaction.

        :meth:`_transaction` is not enough here: SQLite's default (legacy)
        transaction handling only auto-begins before a DML statement
        (INSERT/UPDATE/DELETE) and implicitly commits whatever was pending
        before a DDL statement (CREATE/ALTER/DROP) rather than folding it
        into the same transaction, so a bare ``cursor.execute("ALTER TABLE
        ...")`` is never covered by ``conn.rollback()``. Issuing ``BEGIN
        IMMEDIATE`` ourselves is what stops SQLite from doing that: it grabs
        the write lock up front and keeps every statement executed
        afterwards, DDL included, pending until this commits or rolls it
        back as a whole. Scripts must go through :func:`_run_script`, never
        ``executescript``, for the same reason - see its docstring.

        Yields:
            A cursor whose statements are all-or-nothing. Under ``--dry-run``
            the work is done and then rolled back, matching
            :meth:`_transaction`.

        Raises:
            sqlite3.Error: Propagated after rolling back whatever this step
                had already executed, so a failing schema change leaves the
                database exactly as it was before this call - never with a
                version number bumped ahead of the schema it actually has.
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            yield cursor
            if not is_rehearsal():
                conn.commit()
                committed = True
        finally:
            # Whatever interrupted the step, and under --dry-run, nothing of
            # it stays: no handler, so nothing is caught on the way out.
            if not committed:
                conn.rollback()

    def _secure_directory(self, path: Path) -> None:
        """
        Create the directory the database lives in, owner-only.

        Every missing level is created 0700, not just the last one: that is how
        a private directory ends up under a world-readable parent. A directory
        left lax by an older version is tightened, but only when it is ours and
        not shared (sticky bit); tightening ``/tmp`` or another shared location
        would break the machine for every other account, and the 0600 file mode
        already protects the content.

        Args:
            path: Directory to create or tighten.

        Raises:
            OSError: If the directory cannot be created.
        """
        self.fs.make_dir(path, mode=SECRET_DIR_MODE, parents=True)

        if not path.is_dir():
            # The seam declined to create it, so there is nothing to tighten.
            return

        info = path.stat()
        is_shared = bool(info.st_mode & stat.S_ISVTX)
        if info.st_mode & 0o077 and not is_shared and info.st_uid == os.geteuid():
            self.fs.chmod(path, SECRET_DIR_MODE)

    def _secure_db_file(self) -> bool:
        """
        Create the database file with owner-only permissions.

        The rows hold application secrets (``env_vars`` carries DATABASE_URL and
        similar), so the file is created through the filesystem seam with 0600
        applied at creation, before SQLite ever opens it; SQLite would create it
        with the process umask instead. A database left lax by an older version
        is tightened here as well.

        Returns:
            True if the database file is present once this returns. False means
            the filesystem declined to create it, which is what a dry run does.

        Raises:
            OSError: If the file or its directory cannot be secured.
        """
        self._secure_directory(self._db_path.parent)

        try:
            info = os.lstat(self._db_path)
        except OSError:
            # Missing, or a dangling symlink, for which exists() answers False.
            self.fs.write_text(self._db_path, "", mode=SECRET_MODE)
            return self._db_path.exists()

        if stat.S_ISLNK(info.st_mode):
            # chmod follows the link, which would hand the mode change to a file
            # of the attacker's choosing.
            logger.warning("Refusing to change permissions through the symlink %s", self._db_path)
            return True

        if info.st_mode & 0o077:
            self.fs.chmod(self._db_path, SECRET_MODE)

        return True

    def _ensure_schema(self) -> None:
        """
        Ensure database schema exists and is up to date.

        Nothing happens when the filesystem declined to create the database
        file. Creating the schema means connecting, and connecting to a missing
        file is how SQLite would create it outside the seam: a dry run would
        leave a database behind after announcing it would change nothing.
        """
        if not self._secure_db_file():
            logger.debug("Filesystem declined to create %s; skipping schema", self._db_path)
            return

        current = self._schema_version()
        if current is not None and current > SCHEMA_VERSION:
            raise StoreError(
                f"The Noust database at {self._db_path} was written by a newer Noust "
                f"(schema v{current}; this version understands up to v{SCHEMA_VERSION})",
                details=(
                    "Downgrading Noust is not supported: install the newer version again. "
                    "To go back regardless, restore the copy the upgrade kept beside it "
                    f"({self._db_path.name}.v<old version>-*.bak) over "
                    f"{self._db_path.name}; whatever changed since the upgrade is lost."
                ),
            )

        if current is None:
            if self._create_fresh_schema():
                return
            # Another process created it between the read and the lock.
            current = self._schema_version() or 0

        if current < SCHEMA_VERSION:
            self._keep_copy_before_migrating(current)
            if current >= schema_v12.VERSION:
                # The climb to v13 alters v12's tables (build_sandbox): a store an
                # intermediate 3.1 build stamped 12 without them is completed first.
                self._complete_v12()
            if current >= schema_v13.VERSION:
                # The same for the climb to v14, which may alter v13's tables.
                self._complete_v13()
            if current >= schema_v14.VERSION:
                # A store a build of 4.0 stamped 14 before every area had its fragment is
                # completed before it climbs on: after the climb it would no longer be "at v14"
                # for the check below, and would keep its missing tables for good.
                self._complete_v14()
            if current >= schema_v16.VERSION:
                self._complete_v16()
            if current >= schema_v17.VERSION:
                self._complete_v17()
            self._run_migrations(current)
        elif current >= schema_v12.VERSION:
            self._complete_v12()
            if current >= schema_v13.VERSION:
                self._complete_v13()
            if current >= schema_v14.VERSION:
                self._complete_v14()
            if current >= schema_v16.VERSION:
                self._complete_v16()
            if current >= schema_v17.VERSION:
                self._complete_v17()
            if current >= schema_v18.VERSION:
                self._complete_v18()

    def _schema_version(self) -> int | None:
        """
        The version the database says it has: a plain read, outside any lock.

        Returns:
            The highest recorded version, 0 for an empty table, or None when
            there is no ``schema_version`` table at all.
        """
        cursor = self._get_connection().cursor()
        cursor.execute("""
            SELECT name FROM sqlite_master
            WHERE type='table' AND name='schema_version'
        """)
        if cursor.fetchone() is None:
            return None
        cursor.execute("SELECT MAX(version) FROM schema_version")
        return int(cursor.fetchone()[0] or 0)

    def _keep_copy_before_migrating(self, version: int) -> None:
        """
        Copy the database beside itself before the first migration step.

        An upgrade is the one moment a store changes shape, and the only way
        back from a release that turns out wrong is the file as it was:
        ``noust.db.v11-20260930T101500Z.bak``, 0600 like the store, taken
        with SQLite's online backup so what the WAL still holds is in it.
        Two processes upgrading at once each keep their own copy, both whole;
        neither can abort the other. Nothing is copied under a rehearsal,
        which changes nothing to go back from.

        Args:
            version: The version on disk, before the climb.

        Raises:
            StoreError: The copy could not be made; nothing was migrated.
        """
        if is_rehearsal():
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # One file per opener: two processes (or threads) opening the old store
        # in the same second - noust-web restarting while noust-monitor starts,
        # at the upgrade - used to write one file at once, and the loser aborted.
        opener = f"{os.getpid()}-{os.urandom(3).hex()}"
        copy = self._db_path.with_name(f"{self._db_path.name}.v{version}-{stamp}-{opener}.bak")
        try:
            self.fs.write_text(copy, "", mode=SECRET_MODE)
            target = sqlite3.connect(copy)
            try:
                self._get_connection().backup(target)
            finally:
                target.close()
        except (OSError, sqlite3.Error) as exc:
            raise StoreError(
                f"Could not keep a copy of {self._db_path} before upgrading it from v{version}",
                details=(
                    f"{exc}. Nothing was changed. Free space in {self._db_path.parent} (the "
                    "copy is the size of the database) and run the command again."
                ),
            ) from exc
        logger.info("Kept a copy of the store before upgrading it: %s", copy)

    def _complete_v12(self) -> None:
        """
        Add what a v12 store lacks of v12, when it lacks anything.

        A build from before every area of 3.1 had its fragment stamped stores
        12 with some tables missing, and a version already recorded is never
        climbed again. :func:`schema_v12.apply_v12` is idempotent, so running
        it completes such a store; the check before it is a read, so a
        complete store (every other one) takes no write lock to open.
        """
        cursor = self._get_connection().cursor()
        if not schema_v12.incomplete(cursor):
            return
        logger.warning("The store is at v12 without all of v12's tables; adding them")
        with self._ddl_transaction() as ddl:
            schema_v12.apply_v12(ddl, _run_script)

    def _complete_v13(self) -> None:
        """
        Add what a v13 store lacks of v13, when it lacks anything.

        The same guard as :meth:`_complete_v12`, for a build of 3.2 that
        stamped v13 before every area had its fragment.
        """
        cursor = self._get_connection().cursor()
        if not schema_v13.incomplete(cursor):
            return
        logger.warning("The store is at v13 without all of v13's tables; adding them")
        with self._ddl_transaction() as ddl:
            schema_v13.apply_v13(ddl, _run_script)

    def _complete_v14(self) -> None:
        """
        Add what a v14 store lacks of v14, when it lacks anything.

        The same guard as :meth:`_complete_v13`, for a build of 4.0 that
        stamped v14 before every area had its fragment.
        """
        cursor = self._get_connection().cursor()
        if not schema_v14.incomplete(cursor):
            return
        logger.warning("The store is at v14 without all of v14's tables; adding them")
        with self._ddl_transaction() as ddl:
            schema_v14.apply_v14(ddl, _run_script)
            teams_backfill.run(ddl)

    def _complete_v16(self) -> None:
        """
        Add what a v16 store lacks of v16, when it lacks anything.

        A development build of 4.1 stamped v16 before every area had its fragment.
        """
        if not schema_v16.incomplete(self._get_connection().cursor()):
            return
        logger.warning("The store is at v16 without all of v16's tables; adding them")
        with self._ddl_transaction() as ddl:
            schema_v16.apply_v16(ddl, _run_script)
            roles_backfill.run_at_store(ddl)

    def _complete_v17(self) -> None:
        """Add what a v17 store lacks of v17: a development build of 4.2 stamped it early."""
        if not schema_v17.incomplete(self._get_connection().cursor()):
            return
        logger.warning("The store is at v17 without all of v17's tables; adding them")
        with self._ddl_transaction() as ddl:
            schema_v17.apply_v17(ddl, _run_script)

    def _complete_v18(self) -> None:
        """Add what a v18 store lacks of v18: a development build of 4.3 stamped it early."""
        if not schema_v18.incomplete(self._get_connection().cursor()):
            return
        logger.warning("The store is at v18 without all of v18's tables; adding them")
        with self._ddl_transaction() as ddl:
            app_history.with_marks(ddl, lambda: schema_v18.apply_v18(ddl, _run_script))

    def _create_fresh_schema(self) -> bool:
        """
        Create every table at the current version, for a database that has none.

        Runs as one explicit transaction so a crash or a failing statement
        partway through ``SCHEMA_SQL`` leaves no ``schema_version`` table at
        all, the same "nothing happened" state as before this was called,
        rather than some tables present and no version row to say so.

        Returns:
            False when another process created the schema between this one's
            read and its write lock; nothing was done then.
        """
        with self._ddl_transaction() as cursor:
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
            )
            if cursor.fetchone() is not None:
                return False
            _run_script(cursor, SCHEMA_SQL)
            # v12 is one function for fresh and upgraded stores alike.
            schema_v12.apply_v12(cursor, _run_script)
            schema_v13.apply_v13(cursor, _run_script)
            schema_v14.apply_v14(cursor, _run_script)
            teams_backfill.run(cursor)
            schema_v16.apply_v16(cursor, _run_script)
            roles_backfill.run_at_store(cursor, fresh=True)
            schema_v17.apply_v17(cursor, _run_script)
            app_history.with_marks(cursor, lambda: schema_v18.apply_v18(cursor, _run_script))
            cursor.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        return True

    def _run_migrations(self, from_version: int) -> None:
        """
        Run database migrations, one version at a time.

        Each version's schema change and its ``schema_version`` row are
        committed together, in their own transaction, immediately after that
        version's migration function returns - not in one transaction over
        the whole climb from ``from_version`` to :data:`SCHEMA_VERSION`. A
        real upgrade can walk several versions in one opening (a 1.6.x
        database goes straight from 3 to 8), and a crash or a failing
        statement partway through that climb must not undo versions that
        already finished: a database left at version 6 because 7 failed has
        every row and column version 6 promised, and can be retried from
        there; unwinding 4, 5 and 6 as well over a step that had nothing to
        do with them would just make the retry redo work that already
        succeeded. Each step is still all-or-nothing in itself, because it
        runs inside :meth:`_ddl_transaction`: a statement failing partway
        through one version's migration rolls back everything that version
        had done so far, including a ``schema_version`` row it might have
        already written, so the version number on disk never gets ahead of
        the schema that is actually there.

        Several processes open the store at an upgrade (the console
        restarting, the monitor starting, a backup timer), and all of them
        may read the old version. Each step therefore takes the write lock
        first and re-reads the version inside it: a step another process
        already committed is skipped instead of failing on its
        ``schema_version`` row.

        Args:
            from_version: Current schema version.

        Raises:
            sqlite3.Error: Propagated from whichever version's migration
                failed, after that version's own changes are rolled back.
        """
        # Keyed by the version each migration produces, matching the loop.
        migrations = {
            2: self._migrate_v1_to_v2,
            3: self._migrate_v2_to_v3,
            4: self._migrate_v3_to_v4,
            5: self._migrate_v4_to_v5,
            6: self._migrate_v5_to_v6,
            7: self._migrate_v6_to_v7,
            8: self._migrate_v7_to_v8,
            9: self._migrate_v8_to_v9,
            10: self._migrate_v9_to_v10,
            11: self._migrate_v10_to_v11,
            12: self._migrate_v11_to_v12,
            13: self._migrate_v12_to_v13,
            14: self._migrate_v13_to_v14,
            15: self._migrate_v14_to_v15,
            16: self._migrate_v15_to_v16,
            17: self._migrate_v16_to_v17,
            18: self._migrate_v17_to_v18,
        }

        for version in range(from_version + 1, SCHEMA_VERSION + 1):
            with self._ddl_transaction() as cursor:
                cursor.execute("SELECT MAX(version) FROM schema_version")
                if (cursor.fetchone()[0] or 0) >= version:
                    continue
                if version in migrations:
                    migrations[version](cursor)
                cursor.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))

    def _migrate_v1_to_v2(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the deployments history table (schema v2).

        Args:
            cursor: Cursor the migration runs on.
        """
        _run_script(cursor, DEPLOYMENTS_SCHEMA_SQL)

    def _migrate_v2_to_v3(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the per-application webhook secret column (schema v3).

        NULL, which every existing row gets, means webhooks are disabled: an
        upgrade must never invent a credential.

        Args:
            cursor: Cursor the migration runs on.
        """
        cursor.execute("ALTER TABLE apps ADD COLUMN webhook_secret TEXT")

    def _migrate_v3_to_v4(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the jobs table (schema v4).

        Args:
            cursor: Cursor the migration runs on.
        """
        _run_script(cursor, JOBS_SCHEMA_SQL)

    def _migrate_v4_to_v5(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the release layout columns and the releases table (schema v5).

        Every existing row becomes ``inplace``, which is what it is: an
        application deployed by 1.x lives in its own tree, and only an
        explicit migration may move it onto releases.

        Args:
            cursor: Cursor the migration runs on.
        """
        for name, definition in APPS_V5_COLUMNS:
            cursor.execute(f"ALTER TABLE apps ADD COLUMN {name} {definition}")
        _run_script(cursor, RELEASES_SCHEMA_SQL)

    def _migrate_v5_to_v6(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the domains table and give every application its primary (schema v6).

        Only the primary is known. Whether a 1.x deploy also served ``www`` was
        never recorded - ``include_www`` lived in the deployer for the length
        of one deploy and then only in the rendered ``server_name`` - and a
        migration does not read the web server's files to find out: it runs
        wherever the store is opened, including under ``--dry-run`` and in the
        panel, and a schema change that depends on what happens to be on disk
        is not reproducible. The live names are adopted instead, at runtime,
        by the first ``noust domain`` change to the application (see
        :mod:`noust.deployers.domains`); a redeploy with ``--www`` records
        ``www`` explicitly.

        Args:
            cursor: Cursor the migration runs on.
        """
        _run_script(cursor, DOMAINS_SCHEMA_SQL)
        cursor.execute(
            "INSERT INTO domains (app_id, domain, kind, created_at) "
            "SELECT id, domain, ?, created_at FROM apps",
            (DomainKind.PRIMARY.value,),
        )

    def _migrate_v6_to_v7(self, cursor: sqlite3.Cursor) -> None:
        """
        Give every job row who queued it (schema v7).

        NULL, which every existing row gets, means "unknown": a job queued
        before this column existed has no actor to reconstruct, and the
        alternative - inventing one - would put a false name in an audit
        trail.

        Args:
            cursor: Cursor the migration runs on.
        """
        # A database that never ran an older release - walking every
        # migration from v1 in one opening, as a fresh test database does -
        # created the jobs table at step 4 from the schema this module
        # ships today, which already has this column. The check makes the
        # step idempotent for that path without a second, frozen copy of
        # JOBS_SCHEMA_SQL to keep in sync.
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(jobs)").fetchall()}
        if "actor" not in columns:
            cursor.execute("ALTER TABLE jobs ADD COLUMN actor TEXT")

    def _migrate_v7_to_v8(self, cursor: sqlite3.Cursor) -> None:
        """
        Link a deployment to the job that started it and the release it built (schema v8).

        NULL, which every existing row gets, is the honest answer for all
        three: a deployment recorded before this column existed has no job to
        point at, no release id worth guessing and no commit subject captured.

        Args:
            cursor: Cursor the migration runs on.
        """
        # A database that never ran an older release created the deployments
        # table at step 2 from today's DEPLOYMENTS_SCHEMA_SQL, which already
        # has these columns - the same idempotency the v6-to-v7 migration
        # needs for the jobs table's actor column.
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(deployments)").fetchall()}
        for column in ("job_id", "release_id", "commit_message"):
            if column not in columns:
                cursor.execute(f"ALTER TABLE deployments ADD COLUMN {column} TEXT")

    def _migrate_v8_to_v9(self, cursor: sqlite3.Cursor) -> None:
        """
        Give every application its health check settings, and every deployment its snapshot (schema v9).

        NULL, which every existing row gets, is exactly what 2.0 did: the
        gate probes ``/``, accepts any status below 500 and waits its
        default. A deployment recorded before this column existed has no
        snapshot to point at: its tree was never backed up as such.

        Args:
            cursor: Cursor the migration runs on.
        """
        # Idempotent for the same reason as v7-to-v8: a database walking
        # every migration in one opening created deployments at step 2 from
        # today's DEPLOYMENTS_SCHEMA_SQL, which already has the column.
        apps = {row[1] for row in cursor.execute("PRAGMA table_info(apps)").fetchall()}
        for name, definition in APPS_V9_COLUMNS:
            if name not in apps:
                cursor.execute(f"ALTER TABLE apps ADD COLUMN {name} {definition}")
        deployments = {
            row[1] for row in cursor.execute("PRAGMA table_info(deployments)").fetchall()
        }
        if "snapshot_backup" not in deployments:
            cursor.execute("ALTER TABLE deployments ADD COLUMN snapshot_backup TEXT")

    def _migrate_v9_to_v10(self, cursor: sqlite3.Cursor) -> None:
        """
        Add what 2.2 keeps: blue/green, secret marks, previews, backup destinations and schedules, GitHub (schema v10).

        Every new ``apps`` column is NULL or off for existing rows, which is
        exactly what 2.1 did. Existing backup schedules are systemd timers
        with no row; the backup scheduler adopts them the first time it
        lists them, so nothing here has to read systemd.

        Args:
            cursor: Cursor the migration runs on.
        """
        # Idempotent for the same reason as v8-to-v9.
        apps = {row[1] for row in cursor.execute("PRAGMA table_info(apps)").fetchall()}
        for name, definition in APPS_V10_COLUMNS:
            if name not in apps:
                cursor.execute(f"ALTER TABLE apps ADD COLUMN {name} {definition}")
        _run_script(cursor, V10_SCHEMA_SQL)

    def _migrate_v10_to_v11(self, cursor: sqlite3.Cursor) -> None:
        """
        Add the fleet's node registry (schema v11).

        A server that is not a central simply has an empty table: nothing
        about 2.x behaviour depends on it.

        Args:
            cursor: Cursor the migration runs on.
        """
        # CREATE TABLE IF NOT EXISTS: idempotent, like every step since v8.
        _run_script(cursor, V11_SCHEMA_SQL)

    def _migrate_v11_to_v12(self, cursor: sqlite3.Cursor) -> None:
        """
        Add everything Noust 3.1 stores (schema v12).

        The tables and columns live in :mod:`noust.core.schema_v12`, one
        fragment per area of the release.

        Args:
            cursor: Cursor the migration runs on.
        """
        schema_v12.apply_v12(cursor, _run_script)

    def _migrate_v12_to_v13(self, cursor: sqlite3.Cursor) -> None:
        """
        Add everything Noust 3.2 stores (schema v13).

        The tables and columns live in :mod:`noust.core.schema_v13`.

        Args:
            cursor: Cursor the migration runs on.
        """
        schema_v13.apply_v13(cursor, _run_script)

    def _migrate_v13_to_v14(self, cursor: sqlite3.Cursor) -> None:
        """
        Add everything Noust 4.0 stores (schema v14).

        The tables and columns live in :mod:`noust.core.schema_v14`, one
        fragment per area of the release.

        Args:
            cursor: Cursor the migration runs on.
        """
        schema_v14.apply_v14(cursor, _run_script)
        # The data half of the same step: the default team, and an owner for
        # every row that exists. Idempotent, and run here rather than in the
        # schema module, which only declares tables and columns.
        teams_backfill.run(cursor)

    def _migrate_v14_to_v15(self, cursor: sqlite3.Cursor) -> None:
        """
        Rename what the store holds that carried the old product's name (schema v15).

        Args:
            cursor: Cursor the migration runs on.
        """
        schema_v15.apply_v15(cursor)

    def _migrate_v15_to_v16(self, cursor: sqlite3.Cursor) -> None:
        """
        Add every table and column of 4.1 (schema v16).

        Args:
            cursor: Cursor the migration runs on.
        """
        schema_v16.apply_v16(cursor, _run_script)
        # The data half of the same step: the list of roles, without changing what anyone can do.
        roles_backfill.run_at_store(cursor)

    def _migrate_v16_to_v17(self, cursor: sqlite3.Cursor) -> None:
        """Add every table and column of 4.2 (schema v17) on the migration's cursor."""
        schema_v17.apply_v17(cursor, _run_script)

    def _migrate_v17_to_v18(self, cursor: sqlite3.Cursor) -> None:
        """Add every table and column of 4.3 (schema v18) on the migration's cursor."""
        app_history.with_marks(cursor, lambda: schema_v18.apply_v18(cursor, _run_script))

    # =========================================================================
    # Application CRUD
    # =========================================================================

    def create_app(self, app: App) -> App:
        """
        Create a new application record, and its primary domain with it.

        Both rows are written in one transaction, so every application has its
        primary from the moment it exists, and a domain that already belongs
        to another application - as its alias, say - is refused before any
        row is left behind.

        Args:
            app: Application data.

        Returns:
            Created application with ID.

        Raises:
            DomainConflictError: When the domain already belongs to another
                application.
        """
        app.created_at = app.updated_at = datetime.now().isoformat()
        owner = self.domain_owner(app.domain)
        if owner is not None:
            raise self.conflict(app.domain, owner)

        with self._transaction() as cursor:
            if app.project_id is None or app.environment_id is None:
                # A preview lives where the application it previews does.
                app.project_id, app.environment_id = teams_ownership.new_row_owner(
                    cursor, app_domain=app.preview_parent
                )
            data = app.to_dict()
            del data["id"]  # Let SQLite auto-generate

            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])

            cursor.execute(
                f"INSERT INTO apps ({columns}) VALUES ({placeholders})", list(data.values())
            )
            app.id = cursor.lastrowid
            cursor.execute(
                "INSERT INTO domains (app_id, domain, kind, created_at) VALUES (?, ?, ?, ?)",
                (app.id, app.domain, DomainKind.PRIMARY.value, _utc_now()),
            )
            app_source_reach.settle(cursor, app)

        return app

    def get_app(self, domain: str) -> App | None:
        """
        Get application by domain.

        Args:
            domain: Application domain.

        Returns:
            Application or None if not found.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM apps WHERE domain = ?", (domain,))
            row = cursor.fetchone()
            return App.from_row(row) if row else None

    def get_app_by_id(self, app_id: int) -> App | None:
        """
        Get application by ID.

        Args:
            app_id: Application ID.

        Returns:
            Application or None if not found.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM apps WHERE id = ?", (app_id,))
            row = cursor.fetchone()
            return App.from_row(row) if row else None

    def list_apps(
        self,
        status: str | None = None,
        app_type: str | None = None,
    ) -> list[App]:
        """
        List all applications.

        Args:
            status: Filter by status.
            app_type: Filter by application type.

        Returns:
            List of applications.
        """
        query = "SELECT * FROM apps WHERE 1=1"
        params: list[object] = []

        if status:
            query += " AND status = ?"
            params.append(status)
        if app_type:
            query += " AND app_type = ?"
            params.append(app_type)

        query += " ORDER BY created_at DESC"

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [App.from_row(row) for row in cursor.fetchall()]

    def update_app(self, app: App) -> App:
        """
        Update an application.

        The columns with setters of their own (:data:`_OWN_SETTER_COLUMNS`)
        are not written: a deploy writes back the row it read when it
        started, and would otherwise put back a health check or a retention
        changed while it ran.

        Args:
            app: Application with updated data.

        Returns:
            Updated application.
        """
        app.updated_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = app.to_dict()
            app_id = data.pop("id")
            data.pop("created_at")  # Don't update created_at
            for column in _OWN_SETTER_COLUMNS:
                data.pop(column, None)
            app_source_reach.changing(cursor, app)
            set_clause = ", ".join([f"{k} = ?" for k in data.keys()])
            cursor.execute(
                f"UPDATE apps SET {set_clause} WHERE id = ?", [*list(data.values()), app_id]
            )
            # The primary row is the application's domain by definition; a
            # row rewritten under a new domain takes its primary with it.
            cursor.execute(
                "UPDATE domains SET domain = ? WHERE app_id = ? AND kind = ? AND domain != ?",
                (app.domain, app_id, DomainKind.PRIMARY.value, app.domain),
            )

        return app

    def update_app_status(self, domain: str, status: str) -> bool:
        """
        Update application status.

        Args:
            domain: Application domain.
            status: New status.

        Returns:
            True if updated.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE apps SET status = ?, updated_at = ? WHERE domain = ?",
                (status, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def delete_app(self, domain: str) -> bool:
        """
        Delete an application and its records; what its names keep is no longer the next one's.

        Args:
            domain: Application domain.

        Returns:
            True if deleted.
        """
        with self._transaction() as cursor:
            app_history.retire(cursor, domain)
            cursor.execute("DELETE FROM apps WHERE domain = ?", (domain,))
            deleted = cursor.rowcount > 0
            # Keyed by domain, not by row: the next application on the name inherits none of it.
            compose_acceptance.forget(cursor, domain)
            return deleted

    def get_branch_pin(self, domain: str) -> str | None:
        """
        Name the branch an operator pinned an application to.

        Args:
            domain: Application domain.

        Returns:
            The branch, or None when none was chosen on purpose.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT branch FROM app_branch_pins WHERE domain = ?", (domain,))
            row = cursor.fetchone()
        return str(row[0]) if row is not None and row[0] else None

    def set_branch_pin(self, domain: str, branch: str | None, *, by: str | None = None) -> None:
        """
        Record, or forget, the branch an operator pinned an application to.

        Only the pin: ``apps.branch`` is the caller's to set with it.

        Args:
            domain: Application domain.
            branch: The branch chosen; None unpins.
            by: Who chose it.
        """
        with self._transaction() as cursor:
            if branch is None:
                cursor.execute("DELETE FROM app_branch_pins WHERE domain = ?", (domain,))
                return
            cursor.execute(
                "INSERT INTO app_branch_pins (domain, branch, pinned_at, pinned_by) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(domain) DO UPDATE SET "
                "branch = excluded.branch, pinned_at = excluded.pinned_at, "
                "pinned_by = excluded.pinned_by",
                (domain, branch, datetime.now().isoformat(), by),
            )

    def app_exists(self, domain: str) -> bool:
        """Check if an application exists."""
        with self._transaction() as cursor:
            cursor.execute("SELECT 1 FROM apps WHERE domain = ?", (domain,))
            return cursor.fetchone() is not None

    def set_webhook_secret(self, domain: str, secret: str | None) -> bool:
        """
        Store or clear the webhook secret of an application.

        The secret is stored in clear, deliberately. GitHub and Gitea sign
        every delivery with ``HMAC-SHA256(secret, body)``, and verifying that
        signature means recomputing it, which needs the original secret; a
        stored hash could only ever support plain equality (GitLab's token
        header) and would make signature verification impossible. The database
        file already holds credentials of the same sensitivity in the same
        table - ``apps.env_vars`` carries DATABASE_URL and API keys - and is
        created 0600 inside a 0700 directory, exactly like config.yaml with
        its database credentials.

        Args:
            domain: Application domain.
            secret: The secret in clear, or None to disable webhooks.

        Returns:
            True if the application exists and the row was updated.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE apps SET webhook_secret = ?, updated_at = ? WHERE domain = ?",
                (secret, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def get_webhook_secret(self, domain: str) -> str | None:
        """
        Read the webhook secret of an application.

        Args:
            domain: Application domain.

        Returns:
            The secret in clear, or None when the application does not exist
            or has webhooks disabled. The two cases are indistinguishable on
            purpose: the webhook endpoint must not reveal which domains are
            deployed.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT webhook_secret FROM apps WHERE domain = ?", (domain,))
            row = cursor.fetchone()
            return row["webhook_secret"] if row else None

    def set_app_health(
        self,
        domain: str,
        *,
        path: str | None,
        expect: str | None,
        timeout: int | None,
    ) -> bool:
        """
        Store what the health gate asks of an application, all three at once.

        The one writer of these columns, so the one place they are validated:
        a value the gate could not use - a URL with a host, a status that
        does not exist, a wait of a second - never reaches the row, whoever
        asked.

        Args:
            domain: Application domain.
            path: Path to probe, such as ``/healthz``; None for the
                deployer's own (``/``).
            expect: Statuses that mean up, such as ``200-399``; None for any
                status below 500.
            timeout: Seconds the application gets to answer; None for the
                gate's default.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: A value is not one the gate can use; nothing is
                written.
        """
        from noust.validators.health import (
            check_health_expect,
            check_health_path,
            check_health_timeout,
        )

        def checked(field: str, check: Callable[[Any], Any], value: Any) -> Any:
            if value is None:
                return None
            try:
                return check(value)
            except ValidationError as exc:
                # Named so the API can put the refusal next to its input.
                exc.field = field
                raise

        values = (
            checked("path", check_health_path, path),
            checked("expect", check_health_expect, expect),
            checked("timeout", check_health_timeout, timeout),
        )
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE apps SET health_path = ?, health_expect = ?, health_timeout = ?, "
                "updated_at = ? WHERE domain = ?",
                (*values, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def _set_app_column(self, domain: str, column: str, value: Any) -> bool:
        """
        Write one of the v13 setter-only columns of an application.

        Args:
            domain: Application domain.
            column: One of the v13 columns; code, never input.
            value: The already validated value.

        Returns:
            True if the application exists and the row was updated.
        """
        with self._transaction() as cursor:
            cursor.execute(
                f"UPDATE apps SET {column} = ?, updated_at = ? WHERE domain = ?",
                (value, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def set_app_compose_project(self, domain: str, project: str | None) -> bool:
        """
        Store the Compose project an application's stack runs as.

        An adopted stack keeps the name it already had: every compose command
        and the unit pass it with ``-p``, so its containers and volumes are
        the ones already holding the data.

        Args:
            domain: Application domain.
            project: The project name, or None to derive it as Compose does.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The name is not one Compose accepts.
        """
        if project is not None and not _COMPOSE_PROJECT.fullmatch(project):
            raise ValidationError(
                f"{project!r} is not a Docker Compose project name",
                details="Use lower-case letters, digits, '-' and '_', starting with a letter "
                "or digit, as 'docker compose ls' shows it.",
                field="compose_project",
            )
        return self._set_app_column(domain, "compose_project", project)

    def set_app_site_name(self, domain: str, site_name: str | None) -> bool:
        """
        Store the web server file that serves an application, when not its domain.

        Args:
            domain: Application domain.
            site_name: The file name in ``sites-available`` (``proggest``), or
                None for the domain itself.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The name could leave the sites directory or is
                not a name the web server could use.
        """
        if site_name is not None:
            from noust.validators.domain import DOMAIN_PATTERN

            if not DOMAIN_PATTERN.match(site_name) or ".." in site_name:
                raise ValidationError(
                    f"{site_name!r} is not a site file name",
                    details="Name the file as it is in sites-available, such as 'proggest' "
                    "or 'shop.example.com': letters, digits, '-' and '.', nothing else.",
                    field="site_name",
                )
        return self._set_app_column(domain, "site_name", site_name)

    def set_app_follow_tags(self, domain: str, pattern: str | None) -> bool:
        """
        Store the tag pattern an application deploys instead of a branch.

        Args:
            domain: Application domain.
            pattern: A glob over tag names (``v*``), or None to follow its branch.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The pattern is empty, too long or has characters
                a tag cannot.
        """
        if pattern is not None:
            validate_tag_pattern(pattern)
        return self._set_app_column(domain, "follow_tags", pattern)

    def set_app_backup_before_update(self, domain: str, enabled: bool) -> bool:
        """
        Store whether an update dumps the stack's databases first.

        Args:
            domain: Application domain.
            enabled: Dump them (the default) or not.

        Returns:
            True if the application exists and the row was updated.
        """
        return self._set_app_column(domain, "backup_before_update", 1 if enabled else 0)

    def set_app_identity(self, domain: str, account: str | None) -> bool:
        """
        Store the system account an application runs as, when it has its own.

        Args:
            domain: Application domain.
            account: The account name, or None for the shared service account.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: Not a name a system account can have.
        """
        if account is not None and not _SYSTEM_ACCOUNT.fullmatch(account):
            raise ValidationError(
                f"{account!r} is not a system account name",
                details="Lower-case letters, digits, '-' and '_', starting with a letter, "
                "at most 32 characters.",
                field="identity",
            )
        return self._set_app_column(domain, "identity", account)

    def get_app_hooks(self, domain: str) -> str | None:
        """
        Read the hooks the operator declared for an application.

        Args:
            domain: Application domain.

        Returns:
            The YAML document as written, or None when the operator declared
            none (the repository's own apply then).
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT h.document FROM app_hooks h JOIN apps a ON a.id = h.app_id "
                "WHERE a.domain = ?",
                (domain,),
            )
            row = cursor.fetchone()
            return str(row[0]) if row else None

    def set_app_hooks(self, domain: str, document: str | None, *, updated_by: str | None) -> bool:
        """
        Store, or clear, the hooks the operator declared for an application.

        The document is stored as written; it is validated by
        :mod:`noust.deployers.helpers.project_file` before it gets here.

        Args:
            domain: Application domain.
            document: The YAML document, or None to clear it.
            updated_by: Who changed it, for the record.

        Returns:
            True if the application exists.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT id FROM apps WHERE domain = ?", (domain,))
            row = cursor.fetchone()
            if row is None:
                return False
            if document is None:
                cursor.execute("DELETE FROM app_hooks WHERE app_id = ?", (row[0],))
            else:
                cursor.execute(
                    "INSERT INTO app_hooks (app_id, document, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(app_id) DO UPDATE SET "
                    "document = excluded.document, updated_by = excluded.updated_by, "
                    "updated_at = excluded.updated_at",
                    (row[0], document, updated_by, datetime.now().isoformat()),
                )
            return True

    def set_keep_releases(self, domain: str, keep: int) -> bool:
        """
        Store how many releases an application keeps on disk.

        Args:
            domain: Application domain.
            keep: Releases to keep, from :data:`MIN_KEEP_RELEASES` to
                :data:`MAX_KEEP_RELEASES`.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The number is out of range; nothing is written.
        """
        if (
            isinstance(keep, bool)
            or not isinstance(keep, int)
            or not MIN_KEEP_RELEASES <= keep <= MAX_KEEP_RELEASES
        ):
            raise ValidationError(
                f"Cannot keep {keep!r} releases",
                details=f"Keep from {MIN_KEEP_RELEASES} to {MAX_KEEP_RELEASES}. The active "
                "release and the one a rollback goes to are kept whatever the number.",
            )
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE apps SET keep_releases = ?, updated_at = ? WHERE domain = ?",
                (keep, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def list_webhook_flags(self, domains: Iterable[str] | None = None) -> dict[str, bool]:
        """
        Read which of several applications have a webhook secret set.

        Reveals only whether a secret is set, never the secret itself, so
        ``GET /api/apps`` can show a webhook indicator on every row without
        putting a credential on the wire and without one query per
        application.

        Args:
            domains: Restrict to these domains; every application when None.
                An explicit empty sequence returns no rows and runs no query.

        Returns:
            Domain to whether its webhook secret is set (not NULL).
        """
        query = "SELECT domain, webhook_secret FROM apps"
        params: list[Any] = []

        if domains is not None:
            unique = list(dict.fromkeys(domains))
            if not unique:
                return {}
            placeholders = ",".join("?" * len(unique))
            query += f" WHERE domain IN ({placeholders})"
            params.extend(unique)

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return {row["domain"]: row["webhook_secret"] is not None for row in cursor.fetchall()}

    # =========================================================================
    # Domains
    # =========================================================================

    def list_domains(self, app_domain: str, *, include_disabled: bool = True) -> list[DomainRecord]:
        """
        List the domains an application answers on.

        Args:
            app_domain: The application's (primary) domain.
            include_disabled: Also the names that are switched off. What renders the site
                and orders the certificate passes False: a name that rests is neither
                served nor named in a certificate, and everything else (the list the
                operator reads, export, the DNS checks) sees it.

        Returns:
            The primary first, then the aliases, then the redirects, each in
            the order they were added. Empty for an unknown application. An
            application whose row was written without a primary - by a writer
            that bypassed :meth:`create_app` - still lists one, synthesised
            from the row with no id, because that is the name it answers on.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT id, domain, created_at FROM apps WHERE domain = ?", (app_domain,)
            )
            app = cursor.fetchone()
            if app is None:
                return []
            cursor.execute(
                f"""SELECT * FROM domains WHERE app_id = ?
                   ORDER BY CASE kind WHEN '{DomainKind.PRIMARY.value}' THEN 0
                                      WHEN '{DomainKind.ALIAS.value}' THEN 1 ELSE 2 END,
                            id""",
                (app["id"],),
            )
            records = [DomainRecord.from_row(row) for row in cursor.fetchall()]

        if not any(record.kind == DomainKind.PRIMARY.value for record in records):
            records.insert(
                0,
                DomainRecord(
                    app_id=app["id"],
                    domain=app["domain"],
                    kind=DomainKind.PRIMARY.value,
                    created_at=app["created_at"],
                ),
            )
        if not include_disabled:
            records = [record for record in records if record.enabled]
        return records

    def add_domain(self, app_domain: str, domain: str, kind: str) -> DomainRecord:
        """
        Give an application another name to answer on.

        This is the chokepoint for the rules every surface relies on: the name
        is a valid domain (it becomes a ``server_name`` token in a file written
        as root), it belongs to no other application, and the primary is the
        one the application was created with.

        Args:
            app_domain: The application's (primary) domain.
            domain: The name to add. Normalised to lowercase.
            kind: ``alias`` or ``redirect``.

        Returns:
            The stored record.

        Raises:
            DomainError: When the name is not a domain, or ``kind`` asks for a
                second primary.
            ValidationError: When ``kind`` is not a kind.
            DomainConflictError: When the name already belongs to an
                application, this one included.
            StoreError: When the application does not exist.
        """
        name = self._checked_domain(domain)
        self._check_added_kind(kind)
        if name.startswith("*.") and kind != DomainKind.ALIAS.value:
            raise DomainError(
                f"{name} is a wildcard, and a wildcard is served, not redirected",
                details="Add it as an alias.",
            )

        app = self.get_app(app_domain)
        if app is None or app.id is None:
            raise StoreError(
                f"Application not found: {app_domain}",
                details="Run 'noust list' to see what is deployed.",
            )

        owner = self.domain_owner(name)
        if owner is not None:
            raise self.conflict(name, owner)

        record = DomainRecord(
            app_id=app.id,
            domain=name,
            kind=kind,
            created_at=_utc_now(),
        )
        try:
            with self._transaction() as cursor:
                cursor.execute(
                    "INSERT INTO domains (app_id, domain, kind, created_at) VALUES (?, ?, ?, ?)",
                    (record.app_id, record.domain, record.kind, record.created_at),
                )
                record.id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            # Lost a race with another writer between the check and the insert.
            raise DomainConflictError(
                f"{name} already belongs to an application",
                details=f"{exc}. Run 'noust domain list' on the applications to find it.",
            ) from exc
        return record

    def set_domain_port(self, app_domain: str, domain: str, port: int | None) -> bool:
        """
        Choose which port of the application a name is proxied to.

        Args:
            app_domain: The application's (primary) domain.
            domain: The alias, already added.
            port: The port, 1 to 65535, or None for the application's own.

        Returns:
            True when the application has that name as an alias.

        Raises:
            DomainError: When the name is the primary or a redirect, which have no
                port of their own, or the port is not one.
        """
        if port is not None and (isinstance(port, bool) or not 1 <= port <= 65535):
            raise DomainError(f"{port!r} is not a port", details="A port is 1 to 65535.")
        name = domain.strip().lower()
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT d.id, d.kind FROM domains d JOIN apps a ON a.id = d.app_id "
                "WHERE a.domain = ? AND d.domain = ?",
                (app_domain, name),
            )
            row = cursor.fetchone()
            if row is None:
                return False
            if row["kind"] != DomainKind.ALIAS.value:
                raise DomainError(
                    f"{name} is not an alias, so it has no port of its own",
                    details="Only a name the application is served on can be sent to another "
                    "of its ports.",
                )
            cursor.execute("UPDATE domains SET port = ? WHERE id = ?", (port, row["id"]))
            return True

    def set_domain_enabled(self, app_domain: str, domain: str, enabled: bool) -> bool:
        """
        Switch a name off or on without forgetting it.

        Args:
            app_domain: The application's (primary) domain.
            domain: The alias or redirect.
            enabled: True to serve it, False to let it rest.

        Returns:
            True when the application has that name, False when it does not.

        Raises:
            DomainError: When the name is the application's primary, which is what the
                application answers on and cannot rest.
        """
        name = domain.strip().lower()
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT d.id, d.kind FROM domains d JOIN apps a ON a.id = d.app_id "
                "WHERE a.domain = ? AND d.domain = ?",
                (app_domain, name),
            )
            row = cursor.fetchone()
            if row is None:
                if name == app_domain and not enabled:
                    self._refuse_switching_off_primary(name)
                return False
            if row["kind"] == DomainKind.PRIMARY.value and not enabled:
                self._refuse_switching_off_primary(name)
            cursor.execute(
                "UPDATE domains SET enabled = ? WHERE id = ?", (1 if enabled else 0, row["id"])
            )
            return True

    def set_domain_certificate(self, app_domain: str, domain: str, certificate: str) -> bool:
        """
        Choose whether a name is covered by the shared certificate or holds one of its own.

        Only the record: ordering the certificate and rendering the site are
        :mod:`noust.deployers.name_certificates`'s, in the order that keeps the service up.
        This is the chokepoint for what may be recorded, so no caller can leave a primary
        outside the lineage everything hangs from, or split a monorepo's certificate.

        Args:
            app_domain: The application's (primary) domain.
            domain: The alias or redirect.
            certificate: ``shared`` or ``own``.

        Returns:
            True when the application has that name, False when it does not.

        Raises:
            ValidationError: ``certificate`` is not a mode, or the application is of a
                type that orders one certificate for names only its deploy knows.
            DomainError: The name is the primary and ``own`` was asked for.
        """
        mode = domain_certificates.check_mode(certificate)
        name = domain.strip().lower()
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT d.id, d.kind, a.app_type FROM domains d JOIN apps a ON a.id = d.app_id "
                "WHERE a.domain = ? AND d.domain = ?",
                (app_domain, name),
            )
            row = cursor.fetchone()
            if row is None:
                return False
            if mode == domain_certificates.OWN:
                if row["kind"] == DomainKind.PRIMARY.value:
                    raise DomainError(
                        f"{name} is the primary domain, and the shared certificate is the one "
                        "kept under it",
                        details=(
                            "Give the other names a certificate of their own and the shared "
                            f"one covers {name} alone."
                        ),
                    )
                if row["app_type"] in domain_certificates.TYPES_WITHOUT_OWN_CERTIFICATE:
                    raise ValidationError(
                        f"A {row['app_type']} has one certificate for all its names",
                        details=(
                            "Its workspaces' subdomains are named by its deploy, which orders "
                            f"the certificate: noust update {app_domain}"
                        ),
                        field="certificate",
                    )
            cursor.execute("UPDATE domains SET certificate = ? WHERE id = ?", (mode, row["id"]))
            return True

    def domain_certificate(self, domain: str) -> str | None:
        """
        Say how a name is covered, whichever application has it.

        Args:
            domain: The name, normalised.

        Returns:
            ``shared`` or ``own``, or None when no application answers on the name.
        """
        row = (
            self._get_connection()
            .execute("SELECT certificate FROM domains WHERE domain = ?", (domain,))
            .fetchone()
        )
        return None if row is None else str(row["certificate"])

    @staticmethod
    def _refuse_switching_off_primary(domain: str) -> NoReturn:
        """
        Refuse to switch a primary domain off.

        Args:
            domain: The primary.

        Raises:
            DomainError: Always.
        """
        raise DomainError(
            f"{domain} is the primary domain and cannot be switched off",
            details=(
                "The primary is the domain the application was deployed as. Stop the "
                f"application to stop serving it: noust stop {domain}"
            ),
        )

    def remove_domain(self, app_domain: str, domain: str) -> bool:
        """
        Stop an application answering on a name.

        Args:
            app_domain: The application's (primary) domain.
            domain: The alias or redirect to remove.

        Returns:
            True when the application had the name and it was removed, False
            when it did not have it.

        Raises:
            DomainError: When the name is the application's primary, which is
                what the application is; deleting the application is how that
                one goes.
        """
        name = domain.strip().lower()
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT d.id, d.kind FROM domains d JOIN apps a ON a.id = d.app_id "
                "WHERE a.domain = ? AND d.domain = ?",
                (app_domain, name),
            )
            row = cursor.fetchone()
            if row is None:
                if name == app_domain:
                    # A primary synthesised by list_domains has no row, and is
                    # still the primary.
                    self._refuse_primary(name)
                return False
            if row["kind"] == DomainKind.PRIMARY.value:
                self._refuse_primary(name)
            cursor.execute("DELETE FROM domains WHERE id = ?", (row["id"],))
            return cursor.rowcount > 0

    @staticmethod
    def _refuse_primary(domain: str) -> NoReturn:
        """
        Refuse to remove a primary domain.

        Args:
            domain: The primary.

        Raises:
            DomainError: Always.
        """
        raise DomainError(
            f"{domain} is the primary domain and cannot be removed",
            details=(
                "The primary is the domain the application was deployed as. Delete the "
                f"application to stop serving it: noust delete {domain}"
            ),
        )

    def get_site_policy_document(self, domain: str) -> str | None:
        """
        Read the policy document of an application's site.

        The one read the web server manager makes of the networking tables every time
        it writes a site; the rest of them are
        :class:`~noust.core.site_policy_store.SitePolicyStore`'s.

        Args:
            domain: The application's primary domain.

        Returns:
            The JSON text, or None when the application has no policy.
        """
        row = (
            self._get_connection()
            .execute("SELECT document FROM site_policies WHERE domain = ?", (domain,))
            .fetchone()
        )
        return None if row is None else str(row["document"])

    def get_served_certificate(self, domain: str) -> tuple[str, str] | None:
        """
        Say which certificate an application's site serves when it is not its own lineage.

        The other read the web server manager makes of the networking tables when it
        writes a site; the rest are
        :class:`~noust.core.certificate_store.CertificateStore`'s.

        Args:
            domain: The application's primary domain.

        Returns:
            ``(source, name)`` - ``custom`` and an uploaded certificate, or ``lineage``
            and another lineage - or None when the site serves the lineage under its
            own name.
        """
        row = (
            self._get_connection()
            .execute(
                "SELECT source, name FROM certificate_settings WHERE domain = ? "
                "AND source IN ('custom', 'lineage') AND name IS NOT NULL",
                (domain,),
            )
            .fetchone()
        )
        return None if row is None else (str(row["source"]), str(row["name"]))

    def domain_owner(self, domain: str) -> tuple[str, str] | None:
        """
        Find the application a name belongs to.

        Args:
            domain: The name, normalised.

        Returns:
            ``(application domain, kind)``, or None when the name is free.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT a.domain AS app_domain, d.kind FROM domains d "
                "JOIN apps a ON a.id = d.app_id WHERE d.domain = ?",
                (domain,),
            )
            row = cursor.fetchone()
            if row is not None:
                return row["app_domain"], row["kind"]
            # An application whose primary row is missing still owns its name.
            cursor.execute("SELECT domain FROM apps WHERE domain = ?", (domain,))
            row = cursor.fetchone()
            return (row["domain"], DomainKind.PRIMARY.value) if row is not None else None

    @staticmethod
    def conflict(domain: str, owner: tuple[str, str]) -> DomainConflictError:
        """
        Describe why a name cannot be given to an application.

        Args:
            domain: The name.
            owner: ``(application domain, kind)`` it already has.

        Returns:
            The error to raise.
        """
        app_domain, kind = owner
        if kind == DomainKind.PRIMARY.value:
            return DomainConflictError(
                f"{domain} is already deployed as an application",
                details=f"Delete that application first, or choose another name: noust status {app_domain}",
            )
        article = "an" if kind == DomainKind.ALIAS.value else "a"
        return DomainConflictError(
            f"{domain} is already {article} {kind} of {app_domain}",
            details=f"Remove it there first: noust domain remove {app_domain} {domain}",
        )

    @staticmethod
    def _checked_domain(domain: str) -> str:
        """
        Normalise a name and refuse anything that is not a domain.

        Args:
            domain: Candidate name.

        Returns:
            The name, lowercased and stripped.

        Raises:
            DomainError: When it is not a valid domain name.
        """
        from noust.validators.domain import is_valid_server_name

        name = domain.strip().lower()
        valid, reason = is_valid_server_name(name)
        if not valid:
            raise DomainError(
                f"Invalid domain: {domain!r}",
                details=(
                    f"{reason}. A domain becomes a server_name in the web server's "
                    "configuration, so only letters, digits, hyphens and dots are accepted, "
                    "and a wildcard is *. in front of a domain."
                ),
            )
        return name

    @staticmethod
    def _check_added_kind(kind: str) -> None:
        """
        Refuse a kind that cannot be added to an existing application.

        Args:
            kind: The requested kind.

        Raises:
            DomainError: For ``primary``; an application has exactly one.
            ValidationError: For anything that is not a kind at all.
        """
        if kind == DomainKind.PRIMARY.value:
            raise DomainError(
                "An application has exactly one primary domain",
                details=(
                    "The primary is the domain the application was deployed as. Add the "
                    "name as an alias (served the same) or a redirect (sent to the primary)."
                ),
            )
        if kind not in (DomainKind.ALIAS.value, DomainKind.REDIRECT.value):
            raise ValidationError(
                f"Unknown domain kind {kind!r}",
                details="Use 'alias' to serve the application on it, or 'redirect' to send it "
                "to the primary.",
            )

    # =========================================================================
    # Site CRUD
    # =========================================================================

    def create_site(self, site: Site) -> Site:
        """Create a new site record."""
        now = datetime.now().isoformat()
        site.created_at = now
        site.updated_at = now

        with self._transaction() as cursor:
            if site.project_id is None or site.environment_id is None:
                site.project_id, site.environment_id = teams_ownership.new_row_owner(
                    cursor, app_id=site.app_id
                )
            data = site.to_dict()
            del data["id"]

            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])

            cursor.execute(
                f"INSERT INTO sites ({columns}) VALUES ({placeholders})", list(data.values())
            )
            site.id = cursor.lastrowid

        return site

    def get_site(self, domain: str) -> Site | None:
        """Get site by domain."""
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM sites WHERE domain = ?", (domain,))
            row = cursor.fetchone()
            return Site.from_row(row) if row else None

    def get_site_by_app_id(self, app_id: int) -> Site | None:
        """Get site by app ID."""
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM sites WHERE app_id = ?", (app_id,))
            row = cursor.fetchone()
            return Site.from_row(row) if row else None

    def list_sites(
        self,
        webserver: str | None = None,
        enabled: bool | None = None,
    ) -> list[Site]:
        """List all sites."""
        query = "SELECT * FROM sites WHERE 1=1"
        params: list[object] = []

        if webserver:
            query += " AND webserver = ?"
            params.append(webserver)
        if enabled is not None:
            query += " AND enabled = ?"
            params.append(1 if enabled else 0)

        query += " ORDER BY created_at DESC"

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [Site.from_row(row) for row in cursor.fetchall()]

    def update_site(self, site: Site) -> Site:
        """Update a site."""
        site.updated_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = site.to_dict()
            site_id = data.pop("id")
            data.pop("created_at")
            for column in _OWNERSHIP_COLUMNS:
                data.pop(column, None)

            set_clause = ", ".join([f"{k} = ?" for k in data.keys()])

            cursor.execute(
                f"UPDATE sites SET {set_clause} WHERE id = ?", [*list(data.values()), site_id]
            )
            self._follow_application(cursor, "sites", site_id)

        return site

    def delete_site(self, domain: str) -> bool:
        """Delete a site."""
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM sites WHERE domain = ?", (domain,))
            return cursor.rowcount > 0

    def update_site_ssl(
        self,
        domain: str,
        ssl: bool,
        ssl_certificate: str | None = None,
        ssl_key: str | None = None,
    ) -> bool:
        """Update SSL status for a site."""
        with self._transaction() as cursor:
            cursor.execute(
                """UPDATE sites SET
                   ssl_enabled = ?, ssl_certificate = ?, ssl_key = ?, updated_at = ?
                   WHERE domain = ?""",
                (1 if ssl else 0, ssl_certificate, ssl_key, datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def site_exists(self, domain: str) -> bool:
        """Check if a site exists."""
        with self._transaction() as cursor:
            cursor.execute("SELECT 1 FROM sites WHERE domain = ?", (domain,))
            return cursor.fetchone() is not None

    # =========================================================================
    # Service CRUD
    # =========================================================================

    def create_service(self, service: Service) -> Service:
        """Create a new service record."""
        now = datetime.now().isoformat()
        service.created_at = now
        service.updated_at = now

        with self._transaction() as cursor:
            data = service.to_dict()
            del data["id"]

            # Handle reserved keyword 'group'
            columns = ", ".join([f'"{k}"' if k == "group" else k for k in data.keys()])
            placeholders = ", ".join(["?" for _ in data])

            cursor.execute(
                f"INSERT INTO services ({columns}) VALUES ({placeholders})", list(data.values())
            )
            service.id = cursor.lastrowid

        return service

    def get_service(self, name: str) -> Service | None:
        """Get service by name."""
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM services WHERE name = ?", (name,))
            row = cursor.fetchone()
            return Service.from_row(row) if row else None

    def get_service_by_app_id(self, app_id: int) -> Service | None:
        """Get service by app ID."""
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM services WHERE app_id = ?", (app_id,))
            row = cursor.fetchone()
            return Service.from_row(row) if row else None

    def list_services(
        self,
        status: str | None = None,
        enabled: bool | None = None,
    ) -> list[Service]:
        """List all services."""
        query = "SELECT * FROM services WHERE 1=1"
        params: list[object] = []

        if status is not None:
            query += " AND status = ?"
            params.append(status)
        if enabled is not None:
            query += " AND enabled = ?"
            params.append(1 if enabled else 0)

        query += " ORDER BY created_at DESC"

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [Service.from_row(row) for row in cursor.fetchall()]

    def update_service(self, service: Service) -> Service:
        """Update a service."""
        service.updated_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = service.to_dict()
            service_id = data.pop("id")
            data.pop("created_at")

            set_clause = ", ".join(
                [f'"{k}" = ?' if k == "group" else f"{k} = ?" for k in data.keys()]
            )

            cursor.execute(
                f"UPDATE services SET {set_clause} WHERE id = ?", [*list(data.values()), service_id]
            )

        return service

    def update_service_status(
        self,
        name: str,
        status: str | None = None,
        active: bool | None = None,
        enabled: bool | None = None,
    ) -> bool:
        """
        Update service status and/or enabled state.

        Args:
            name: Service name.
            status: Status string ('active', 'inactive', 'failed').
            active: If True, set status='active'; if False, status='inactive'.
            enabled: Whether service is enabled.

        Returns:
            True if updated.
        """
        # Handle active bool -> status string conversion
        if active is not None and status is None:
            status = "active" if active else "inactive"

        updates = []
        params: list[object] = []

        if status is not None:
            updates.append("status = ?")
            params.append(status)

        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)

        if not updates:
            return False

        updates.append("updated_at = ?")
        params.append(datetime.now().isoformat())
        params.append(name)

        with self._transaction() as cursor:
            cursor.execute(f"UPDATE services SET {', '.join(updates)} WHERE name = ?", params)
            return cursor.rowcount > 0

    def delete_service(self, name: str) -> bool:
        """Delete a service, and the tags it carried (a unit created again starts without)."""
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM services WHERE name = ?", (name,))
            removed = cursor.rowcount > 0
            cursor.execute("DELETE FROM resource_tags WHERE kind = 'service' AND name = ?", (name,))
            return removed

    def service_exists(self, name: str) -> bool:
        """Check if a service exists."""
        with self._transaction() as cursor:
            cursor.execute("SELECT 1 FROM services WHERE name = ?", (name,))
            return cursor.fetchone() is not None

    # =========================================================================
    # Database CRUD
    # =========================================================================

    def create_database(self, database: Database) -> Database:
        """Create a new database record."""
        now = datetime.now().isoformat()
        database.created_at = now
        database.updated_at = now

        with self._transaction() as cursor:
            if database.project_id is None or database.environment_id is None:
                database.project_id, database.environment_id = teams_ownership.new_row_owner(
                    cursor, app_id=database.app_id
                )
            data = database.to_dict()
            del data["id"]

            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])

            cursor.execute(
                f"INSERT INTO databases ({columns}) VALUES ({placeholders})", list(data.values())
            )
            database.id = cursor.lastrowid

        return database

    def get_database(self, name: str, engine: str) -> Database | None:
        """Get database by name and engine."""
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM databases WHERE name = ? AND engine = ?", (name, engine))
            row = cursor.fetchone()
            return Database.from_row(row) if row else None

    def list_databases(
        self,
        engine: str | None = None,
        app_id: int | None = None,
    ) -> list[Database]:
        """List all databases."""
        query = "SELECT * FROM databases WHERE 1=1"
        params: list[object] = []

        if engine:
            query += " AND engine = ?"
            params.append(engine)
        if app_id is not None:
            query += " AND app_id = ?"
            params.append(app_id)

        query += " ORDER BY created_at DESC"

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [Database.from_row(row) for row in cursor.fetchall()]

    def update_database(self, database: Database) -> Database:
        """Update a database."""
        database.updated_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = database.to_dict()
            db_id = data.pop("id")
            data.pop("created_at")
            for column in _OWNERSHIP_COLUMNS:
                data.pop(column, None)

            set_clause = ", ".join([f"{k} = ?" for k in data.keys()])

            cursor.execute(
                f"UPDATE databases SET {set_clause} WHERE id = ?", [*list(data.values()), db_id]
            )
            self._follow_application(cursor, "databases", db_id)

        return database

    @staticmethod
    def _follow_application(cursor: sqlite3.Cursor, table: str, row_id: int | None) -> None:
        """
        Put a row where its application lives.

        A site or a database linked to an application belongs to the project and
        environment of that application, whatever wrote the row first or linked
        it after: the full-row writes never touch the owner themselves, so this
        is how a row that gains an application (a preview's site, a database
        linked by hand) comes home. A row with no application keeps its owner.

        Args:
            cursor: A cursor inside the write's transaction.
            table: ``sites`` or ``databases``.
            row_id: The row.
        """
        cursor.execute(
            f"UPDATE {table} SET "
            f"project_id = COALESCE((SELECT project_id FROM apps WHERE apps.id = {table}.app_id), "
            "project_id), "
            f"environment_id = COALESCE((SELECT environment_id FROM apps "
            f"WHERE apps.id = {table}.app_id), environment_id) "
            "WHERE id = ? AND app_id IS NOT NULL",
            (row_id,),
        )

    def delete_database(self, name: str, engine: str) -> bool:
        """
        Delete a database record, and the tags the database carried.

        The tags go even when there was no record: a database an engine holds that Noust never
        tracked can be tagged too, and dropping it ends its labels as well.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM databases WHERE name = ? AND engine = ?", (name, engine))
            removed = cursor.rowcount > 0
            cursor.execute(
                "DELETE FROM resource_tags WHERE kind = 'database' AND name = ?",
                (f"{engine}/{name}",),
            )
            return removed

    def link_database_to_app(self, db_name: str, engine: str, app_domain: str) -> bool:
        """Link a database to an application."""
        with self._transaction() as cursor:
            cursor.execute("SELECT id FROM apps WHERE domain = ?", (app_domain,))
            app_row = cursor.fetchone()
            if not app_row:
                return False

            # A database lives with the application it is linked to.
            cursor.execute(
                "UPDATE databases SET app_id = ?, updated_at = ?, "
                "project_id = COALESCE((SELECT project_id FROM apps WHERE id = ?), project_id), "
                "environment_id = COALESCE((SELECT environment_id FROM apps WHERE id = ?), "
                "environment_id) WHERE name = ? AND engine = ?",
                (
                    app_row["id"],
                    datetime.now().isoformat(),
                    app_row["id"],
                    app_row["id"],
                    db_name,
                    engine,
                ),
            )
            return cursor.rowcount > 0

    # =========================================================================
    # Database User CRUD
    # =========================================================================

    def create_database_user(self, user: DatabaseUser) -> DatabaseUser:
        """Create a new database user record."""
        user.created_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = user.to_dict()
            del data["id"]

            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])

            cursor.execute(
                f"INSERT INTO database_users ({columns}) VALUES ({placeholders})",
                list(data.values()),
            )
            user.id = cursor.lastrowid

        return user

    def get_database_user(
        self, username: str, engine: str, host: str = "localhost"
    ) -> DatabaseUser | None:
        """Get database user."""
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT * FROM database_users WHERE username = ? AND engine = ? AND host = ?",
                (username, engine, host),
            )
            row = cursor.fetchone()
            return DatabaseUser.from_row(row) if row else None

    # =========================================================================
    # Deployment history
    # =========================================================================

    def record_deployment_start(
        self,
        domain: str,
        trigger: str,
        git_commit: str | None = None,
        git_branch: str | None = None,
        log_path: str | None = None,
        job_id: str | None = None,
    ) -> int:
        """
        Record the start of a deployment attempt.

        The row is created in ``running`` state with ``started_at`` set to now;
        :meth:`finish_deployment` closes it with the outcome.

        Args:
            domain: Domain being deployed.
            trigger: What initiated the deployment: 'panel', 'cli' or 'webhook'.
            git_commit: Commit being deployed, when known.
            git_branch: Branch being deployed, when known.
            log_path: Where the captured build log is written, when there is one.
            job_id: The background job that started this deployment, when one
                did. None for a CLI or webhook deploy, which run with nothing
                queuing them.

        Returns:
            The id of the history row, to pass to :meth:`finish_deployment`.

        Raises:
            StoreError: If ``trigger`` is not an accepted value.
        """
        try:
            DeploymentTrigger(trigger)
        except ValueError as exc:
            raise StoreError(
                f"Invalid deployment trigger {trigger!r}",
                details="Accepted triggers: "
                + ", ".join(member.value for member in DeploymentTrigger),
            ) from exc

        with self._transaction() as cursor:
            cursor.execute(
                """INSERT INTO deployments
                   (domain, status, triggered_by, git_commit, git_branch, started_at, log_path,
                    job_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    domain,
                    DeploymentStatus.RUNNING.value,
                    trigger,
                    git_commit,
                    git_branch,
                    datetime.now().isoformat(),
                    log_path,
                    job_id,
                ),
            )
            deployment_id = cursor.lastrowid

        if deployment_id is None:
            raise StoreError(
                "SQLite reported no id for the new deployment row",
                details="This should not happen after a successful INSERT.",
            )
        return deployment_id

    def annotate_deployment(
        self,
        deployment_id: int,
        *,
        log_path: str | None = None,
        git_commit: str | None = None,
        git_branch: str | None = None,
        release_id: str | None = None,
        commit_message: str | None = None,
    ) -> bool:
        """
        Record facts about a deployment that are only learned after it starts.

        The captured log is named after the row id, so the row has to exist
        before its path does; the commit being deployed, its subject and the
        release it built are only known once the fetch step has run. All of
        them arrive here instead of widening :meth:`record_deployment_start`
        with values nobody has yet.

        Args:
            deployment_id: Id returned by :meth:`record_deployment_start`.
            log_path: Where the captured build log is written.
            git_commit: Commit being deployed (short hash).
            git_branch: Branch being deployed.
            release_id: The release this deployment built, on the releases
                layout. None for an in-place deployment.
            commit_message: Subject line of the deployed commit, for a git
                source. None for a source that is not a git repository.

        Returns:
            True if the row exists and something was updated. None arguments
            leave their columns as they are.
        """
        updates = []
        params: list[Any] = []
        for column, value in (
            ("log_path", log_path),
            ("git_commit", git_commit),
            ("git_branch", git_branch),
            ("release_id", release_id),
            ("commit_message", commit_message),
        ):
            if value is not None:
                updates.append(f"{column} = ?")
                params.append(value)

        if not updates:
            return False

        params.append(deployment_id)
        with self._transaction() as cursor:
            cursor.execute(f"UPDATE deployments SET {', '.join(updates)} WHERE id = ?", params)
            return cursor.rowcount > 0

    def record_deployment_hooks(
        self,
        deployment_id: int,
        *,
        hooks: str | None,
        schema_changed: bool,
        warnings: str | None = None,
    ) -> None:
        """
        Record what a deployment's hooks ran and whether they changed the schema.

        Args:
            deployment_id: The deployment.
            hooks: What each hook ran and how it ended, as JSON.
            schema_changed: A hook marked ``migrates`` or Prisma applied a
                migration.
            warnings: Why a successful deployment carries warnings, if it does.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE deployments SET hooks = ?, schema_changed = ?, warnings = ? WHERE id = ?",
                (hooks, 1 if schema_changed else 0, warnings, deployment_id),
            )

    def record_deployment_certificate(
        self, deployment_id: int, state: str, output: str | None = None
    ) -> bool:
        """
        Record how the certificate ordered for a deployment ended.

        A certificate that is refused does not fail the deployment: the application serves
        over HTTP, and this is how that is said afterwards, with the authority's own words.

        Args:
            deployment_id: The deployment.
            state: One of :data:`CERTIFICATE_STATES`.
            output: What the authority said; kept only for a failure, and cut to
                :data:`MAX_CERTIFICATE_OUTPUT` characters.

        Returns:
            True when the row exists and was updated.

        Raises:
            ValidationError: ``state`` is not one of the two.
        """
        if state not in CERTIFICATE_STATES:
            raise ValidationError(
                f"Unknown certificate state {state!r}",
                details="Use one of: " + ", ".join(CERTIFICATE_STATES) + ".",
                field="certificate_state",
            )
        kept = (output or "").strip()[:MAX_CERTIFICATE_OUTPUT] if state == "failed" else ""
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE deployments SET certificate_state = ?, certificate_output = ? WHERE id = ?",
                (state, kept or None, deployment_id),
            )
            return cursor.rowcount > 0

    def mark_deployment_rolled_back(self, deployment_id: int) -> bool:
        """
        Reclassify a finished deployment as rolled back, keeping its timing.

        Not :meth:`finish_deployment`: that recomputes ``finished_at`` and
        ``duration_s``, which is right for a run that is ending and wrong for
        a record being reclassified days later - the original duration is
        history, not state. So this changes the status and nothing else.

        Args:
            deployment_id: Id of the deployment whose build was rolled back.

        Returns:
            True if the row exists and was updated.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE deployments SET status = ? WHERE id = ?",
                (DeploymentStatus.ROLLED_BACK.value, deployment_id),
            )
            return cursor.rowcount > 0

    def set_deployment_snapshot(self, deployment_id: int, backup_id: str) -> None:
        """
        Link a deployment to the backup that holds exactly what it produced.

        An in-place update backs the tree up before it changes it; that tree
        is what the previous deployment built, so the backup is that
        deployment's snapshot, and going back to it means restoring it.

        Args:
            deployment_id: The deployment whose result the backup holds.
            backup_id: The backup's id.

        Raises:
            ValidationError: The backup id is empty.
            NoustError: There is no such deployment.
        """
        if not backup_id or not backup_id.strip():
            raise ValidationError(
                "A deployment snapshot needs a backup id",
                details="Pass the id of the backup that was just taken.",
            )
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE deployments SET snapshot_backup = ? WHERE id = ?",
                (backup_id, deployment_id),
            )
            if cursor.rowcount == 0:
                raise NoustError(
                    f"Deployment {deployment_id} does not exist",
                    details="Its history may have been pruned; nothing was linked.",
                )

    def finish_deployment(self, deployment_id: int, status: str, error: str | None = None) -> None:
        """
        Record the outcome of a deployment.

        ``finished_at`` and ``duration_s`` are computed here from the recorded
        start, so callers only say how it ended.

        Args:
            deployment_id: Id returned by :meth:`record_deployment_start`.
            status: Final status, usually 'success', 'failed' or 'rolled_back'.
            error: What went wrong, verbatim, when the deployment failed.

        Raises:
            StoreError: If the deployment does not exist or ``status`` is not
                an accepted value.
        """
        try:
            DeploymentStatus(status)
        except ValueError as exc:
            raise StoreError(
                f"Invalid deployment status {status!r}",
                details="Accepted statuses: "
                + ", ".join(member.value for member in DeploymentStatus),
            ) from exc

        with self._transaction() as cursor:
            cursor.execute("SELECT started_at FROM deployments WHERE id = ?", (deployment_id,))
            row = cursor.fetchone()
            if row is None:
                raise StoreError(
                    f"Deployment {deployment_id} does not exist",
                    details="It may have been pruned; there is nothing to finish.",
                )

            started = datetime.fromisoformat(row["started_at"])
            finished = datetime.now()
            cursor.execute(
                """UPDATE deployments
                   SET status = ?, finished_at = ?, duration_s = ?, error = ?
                   WHERE id = ?""",
                (
                    status,
                    finished.isoformat(),
                    (finished - started).total_seconds(),
                    error,
                    deployment_id,
                ),
            )

    def get_deployment(self, deployment_id: int) -> DeploymentRecord | None:
        """
        Get a deployment history row by id.

        Args:
            deployment_id: Deployment id.

        Returns:
            The record, or None if not found.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM deployments WHERE id = ?", (deployment_id,))
            row = cursor.fetchone()
            return DeploymentRecord.from_row(row) if row else None

    def list_deployments(
        self, domain: str | None = None, limit: int = 50
    ) -> list[DeploymentRecord]:
        """
        List deployment history, most recent first.

        Args:
            domain: Only this domain's history; all domains when None.
            limit: Maximum number of rows returned.

        Returns:
            Deployment records ordered by start time, newest first.
        """
        query = "SELECT * FROM deployments"
        params: list[Any] = []

        if domain:
            query += " WHERE domain = ?"
            params.append(domain)

        # id breaks the tie between rows started in the same instant.
        query += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params.append(limit)

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [DeploymentRecord.from_row(row) for row in cursor.fetchall()]

    def count_deployments_since(self, since: str) -> dict[str, int]:
        """
        Count the deployments that started at or after a moment, by outcome.

        The Overview's "deploys today" is a count, and a count over a fixed
        window of rows is wrong as soon as there are more of them than the
        window (a client asking for the last 200 and counting them undercounts
        a busy day), so the store counts.

        Args:
            since: An ISO 8601 timestamp in the form ``started_at`` is written
                in (naive local time): ``datetime.now().replace(hour=0, ...)``.

        Returns:
            Status to number of deployments, only for statuses that occur. A
            deployment an operator cancelled counts as ``cancelled``, not as
            the ``failed`` its row says: nothing went wrong.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT CASE WHEN cancelled_at IS NOT NULL THEN 'cancelled' ELSE status END "
                "AS outcome, COUNT(*) AS n FROM deployments WHERE started_at >= ? "
                "GROUP BY outcome",
                (since,),
            )
            return {row["outcome"]: int(row["n"]) for row in cursor.fetchall()}

    def get_latest_deployments(self, domains: Iterable[str]) -> dict[str, DeploymentRecord]:
        """
        Read the most recent deployment of each of several domains, one query.

        ``GET /api/apps`` shows every application's last deployment.
        :meth:`list_deployments` only takes a flat ``limit`` across every
        domain, so asking it once per row would cost as many queries as
        there are applications, and a generous limit still truncates before
        an application late in the list is ever seen. A window function
        ranks each domain's own rows instead, so this costs one round trip
        regardless of how many applications are asked about.

        Args:
            domains: Domains to look up. Duplicates are ignored; empty
                returns no rows and runs no query.

        Returns:
            Domain to its newest deployment record (by ``started_at``, ties
            broken by ``id``), for domains that have at least one.
        """
        unique = list(dict.fromkeys(domains))
        if not unique:
            return {}

        placeholders = ",".join("?" * len(unique))
        query = f"""
            SELECT id, domain, status, triggered_by, git_commit, git_branch,
                   started_at, finished_at, duration_s, log_path, error,
                   job_id, release_id, commit_message, cancelled_at, cancelled_by
            FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY domain ORDER BY started_at DESC, id DESC
                ) AS rn
                FROM deployments
                WHERE domain IN ({placeholders})
            )
            WHERE rn = 1
        """
        with self._transaction() as cursor:
            cursor.execute(query, unique)
            return {row["domain"]: DeploymentRecord.from_row(row) for row in cursor.fetchall()}

    def prune_deployments(self, domain: str, keep: int = 20) -> int:
        """
        Delete a domain's oldest deployment rows beyond ``keep``, never one that changed the schema.

        Args:
            domain: Domain whose history is rotated.
            keep: How many of the most recent rows survive.

        Returns:
            How many rows were deleted.
        """
        with self._transaction() as cursor:
            cursor.execute(
                """DELETE FROM deployments
                   WHERE domain = ? AND NOT schema_changed AND id NOT IN (
                       SELECT id FROM deployments WHERE domain = ?
                       ORDER BY started_at DESC, id DESC LIMIT ?
                   )""",
                (domain, domain, keep),
            )
            return cursor.rowcount

    def prune_deployments_before(
        self, started_before: str, keep: Iterable[int] = ()
    ) -> tuple[int, list[str]]:
        """
        Delete finished rows that started before a cutoff (ENS G19), but one that changed the schema.

        Args:
            started_before: ``started_at`` cutoff, in the format rows use
                (local ISO 8601).
            keep: Deployment ids never deleted whatever their age: what is
                live, what a rollback targets, what a backup snapshot names.

        Returns:
            How many rows were deleted, and their build log paths for the
            caller to delete.
        """
        kept = sorted({int(identifier) for identifier in keep})
        clause = "status != 'running' AND NOT schema_changed AND started_at < ?"
        if kept:
            clause += f" AND id NOT IN ({', '.join('?' * len(kept))})"
        params: tuple[Any, ...] = (started_before, *kept)
        with self._transaction() as cursor:
            cursor.execute(f"SELECT log_path FROM deployments WHERE {clause}", params)
            logs = [str(row["log_path"]) for row in cursor.fetchall() if row["log_path"]]
            cursor.execute(f"DELETE FROM deployments WHERE {clause}", params)
            return cursor.rowcount, logs

    # =========================================================================
    # Releases
    # =========================================================================

    def record_release(self, release: ReleaseRecord) -> ReleaseRecord:
        """
        Remember a release that was just created.

        Args:
            release: The release. ``app_id``, ``id``, ``created_at`` and
                ``path`` are required; ``status`` is usually ``built``.

        Returns:
            The stored record.

        Raises:
            StoreError: If ``status`` is not an accepted value or the
                application does not exist.
        """
        self._check_release_status(release.status)
        try:
            with self._transaction() as cursor:
                cursor.execute(
                    """INSERT INTO releases
                       (id, app_id, git_commit, created_at, activated_at, status, path)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        release.id,
                        release.app_id,
                        release.git_commit,
                        release.created_at,
                        release.activated_at,
                        release.status,
                        release.path,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError(
                f"Cannot record release {release.id}",
                details=f"{exc}. The application must exist and the release id be new.",
            ) from exc
        return release

    def mark_release_active(self, app_id: int, release_id: str) -> bool:
        """
        Record that a release is now the one ``current`` points at.

        Whatever was active before becomes ``superseded`` in the same
        transaction, so there is never a moment with two active rows.

        Args:
            app_id: The application.
            release_id: The release now active.

        Returns:
            True if the release row exists and was updated.
        """
        now = datetime.now().isoformat()
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE releases SET status = ? WHERE app_id = ? AND status = ? AND id != ?",
                (
                    ReleaseStatus.SUPERSEDED.value,
                    app_id,
                    ReleaseStatus.ACTIVE.value,
                    release_id,
                ),
            )
            cursor.execute(
                "UPDATE releases SET status = ?, activated_at = ? WHERE app_id = ? AND id = ?",
                (ReleaseStatus.ACTIVE.value, now, app_id, release_id),
            )
            return cursor.rowcount > 0

    def set_release_status(self, app_id: int, release_id: str, status: str) -> bool:
        """
        Change the status of one release, and nothing else.

        Args:
            app_id: The application.
            release_id: The release.
            status: One of :class:`ReleaseStatus`.

        Returns:
            True if the row exists and was updated.

        Raises:
            StoreError: If ``status`` is not an accepted value.
        """
        self._check_release_status(status)
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE releases SET status = ? WHERE app_id = ? AND id = ?",
                (status, app_id, release_id),
            )
            return cursor.rowcount > 0

    def get_release(self, app_id: int, release_id: str) -> ReleaseRecord | None:
        """
        Get one release of an application.

        Args:
            app_id: The application.
            release_id: The release.

        Returns:
            The record, or None if not found.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT * FROM releases WHERE app_id = ? AND id = ?", (app_id, release_id)
            )
            row = cursor.fetchone()
            return ReleaseRecord.from_row(row) if row else None

    def list_releases(self, app_id: int) -> list[ReleaseRecord]:
        """
        List the releases of an application, newest first.

        Args:
            app_id: The application.

        Returns:
            Records ordered by creation time, newest first. Release ids sort
            in creation order, so they break ties within a second.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "SELECT * FROM releases WHERE app_id = ? ORDER BY created_at DESC, id DESC",
                (app_id,),
            )
            return [ReleaseRecord.from_row(row) for row in cursor.fetchall()]

    def delete_releases(self, app_id: int, release_ids: list[str]) -> int:
        """
        Forget releases, usually because they were pruned from disk.

        Args:
            app_id: The application.
            release_ids: Releases to forget.

        Returns:
            How many rows were deleted.
        """
        if not release_ids:
            return 0
        placeholders = ", ".join("?" for _ in release_ids)
        with self._transaction() as cursor:
            cursor.execute(
                f"DELETE FROM releases WHERE app_id = ? AND id IN ({placeholders})",
                [app_id, *release_ids],
            )
            return cursor.rowcount

    def forget_pruned_releases(
        self, app_id: int, *, on_disk: set[str], removed: set[str], keep: int
    ) -> int:
        """
        Forget the release rows a prune made stale.

        A release just pruned is forgotten at once. A release that is gone
        for another reason - it failed and was removed - stays listed while
        it is among the newest ``keep`` rows, so a recent failure stays
        visible, and is forgotten after that.

        Args:
            app_id: The application.
            on_disk: Ids of the releases still on disk.
            removed: Ids of the releases the prune removed.
            keep: The application's retention.

        Returns:
            How many rows were deleted.
        """
        stale = [
            row.id
            for index, row in enumerate(self.list_releases(app_id))
            if row.id not in on_disk and (row.id in removed or index >= keep)
        ]
        return self.delete_releases(app_id, stale)

    @staticmethod
    def _check_release_status(status: str) -> None:
        """
        Refuse a release status the table would refuse, with a readable error.

        Args:
            status: The status to check.

        Raises:
            StoreError: If it is not one of :class:`ReleaseStatus`.
        """
        try:
            ReleaseStatus(status)
        except ValueError as exc:
            raise StoreError(
                f"Invalid release status {status!r}",
                details="Accepted statuses: " + ", ".join(member.value for member in ReleaseStatus),
            ) from exc

    # =========================================================================
    # Job persistence
    # =========================================================================

    def create_job(self, job: JobRecord) -> JobRecord:
        """
        Persist a newly queued job.

        Args:
            job: The job to record. Its id is caller-assigned, unlike the
                autoincrement ids the rest of this store hands out.

        Returns:
            The job, with ``created_at`` filled in when the caller left it
            blank.
        """
        if not job.created_at:
            job.created_at = datetime.now().isoformat()

        with self._transaction() as cursor:
            data = job.to_dict()
            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])
            cursor.execute(
                f"INSERT INTO jobs ({columns}) VALUES ({placeholders})", list(data.values())
            )

        return job

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        domain: str | None = None,
        error: str | None = None,
        result_json: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        log_path: str | None = None,
        unit: str | None = None,
    ) -> bool:
        """
        Update the fields of a job that changed.

        Only the fields explicitly passed are written: None means "no change"
        here, not "clear the column" - a caller reporting progress should not
        have to restate the domain and the log path to avoid erasing them.

        Args:
            job_id: Identifier of the job to update.
            status: New status.
            progress: New progress value.
            domain: Resource the job acts on.
            error: Failure message, verbatim.
            result_json: JSON-encoded result of a finished job.
            started_at: When the worker picked the job up.
            finished_at: When the job finished, whatever the outcome.
            log_path: Where the job's captured log lives.
            unit: The transient systemd unit the job's work runs in.

        Returns:
            True if the row exists and was updated.
        """
        updates = []
        params: list[Any] = []
        for column, value in (
            ("status", status),
            ("progress", progress),
            ("domain", domain),
            ("error", error),
            ("result_json", result_json),
            ("started_at", started_at),
            ("finished_at", finished_at),
            ("log_path", log_path),
            ("unit", unit),
        ):
            if value is not None:
                updates.append(f"{column} = ?")
                params.append(value)

        if not updates:
            return False

        params.append(job_id)
        with self._transaction() as cursor:
            cursor.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE id = ?", params)
            return cursor.rowcount > 0

    def save_job(self, job: JobRecord) -> JobRecord:
        """
        Write a job's current state, creating the row if it does not exist yet.

        One statement, so it is atomic: the job manager records a job from the
        request thread that queues it and from the worker that starts it, and
        an update-then-insert pair lets both see "no row" and the second
        insert fail on the primary key, losing that write. The identity
        columns (type, name, description, total steps, actor, creation time)
        are only ever set by the insert. ``domain`` and ``log_path`` keep
        their stored value when the snapshot has none, so a late notification
        after the log was closed does not erase where it lives.

        ``ON CONFLICT ... DO UPDATE`` needs SQLite 3.24 (2018); every
        supported distribution's Python ships a newer one.

        Args:
            job: The job's full current state.

        Returns:
            The job, with ``created_at`` filled in when the caller left it
            blank.
        """
        if not job.created_at:
            job.created_at = datetime.now().isoformat()

        data = job.to_dict()
        columns = ", ".join(data.keys())
        placeholders = ", ".join(["?" for _ in data])
        with self._transaction() as cursor:
            cursor.execute(
                f"INSERT INTO jobs ({columns}) VALUES ({placeholders}) "
                "ON CONFLICT(id) DO UPDATE SET "
                "status = excluded.status, "
                "progress = excluded.progress, "
                "error = excluded.error, "
                "result_json = excluded.result_json, "
                "started_at = excluded.started_at, "
                "finished_at = excluded.finished_at, "
                "domain = COALESCE(excluded.domain, jobs.domain), "
                "log_path = COALESCE(excluded.log_path, jobs.log_path)",
                list(data.values()),
            )

        return job

    def get_job(self, job_id: str) -> JobRecord | None:
        """
        Get a job by id.

        Args:
            job_id: Job identifier.

        Returns:
            The record, or None if not found.
        """
        with self._transaction() as cursor:
            cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
            row = cursor.fetchone()
            return JobRecord.from_row(row) if row else None

    def list_jobs(
        self,
        limit: int = 50,
        status: str | None = None,
        domain: str | None = None,
    ) -> list[JobRecord]:
        """
        List jobs, most recent first.

        Args:
            limit: Maximum number of rows returned.
            status: Only jobs in this status, when given.
            domain: Only jobs acting on this domain, when given.

        Returns:
            Job records ordered by creation time, newest first.
        """
        query = "SELECT * FROM jobs WHERE 1=1"
        params: list[Any] = []

        if status:
            query += " AND status = ?"
            params.append(status)
        if domain:
            query += " AND domain = ?"
            params.append(domain)

        # id breaks the tie between rows created in the same instant.
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)

        with self._transaction() as cursor:
            cursor.execute(query, params)
            return [JobRecord.from_row(row) for row in cursor.fetchall()]

    def fail_interrupted_jobs(self, reason: str, *, keep: Iterable[str] = ()) -> int:
        """
        Mark every job still pending or running as failed.

        Called once, when :class:`~noust.web.jobs.JobManager` starts up: a job
        in either state at that moment was not resumed, it was orphaned by the
        previous process exiting, and leaving it "running" forever is how a
        history screen comes to lie about the state of the machine.

        Args:
            reason: Error message recorded on every affected row.
            keep: Jobs left as they are: their work runs in a transient unit
                that outlived the process, and they are reconciled instead.

        Returns:
            How many rows were changed.
        """
        now = datetime.now().isoformat()
        kept = sorted(set(keep))
        excluded = f" AND id NOT IN ({', '.join('?' for _ in kept)})" if kept else ""
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE jobs SET status = 'failed', error = ?, finished_at = ? "
                f"WHERE status IN ('pending', 'running'){excluded}",
                (reason, now, *kept),
            )
            return cursor.rowcount

    def prune_finished_jobs(self, finished_before: str) -> tuple[int, list[str]]:
        """
        Delete finished job rows older than a cutoff (ENS G19).

        Args:
            finished_before: ``finished_at`` cutoff, in the format rows use
                (local ISO 8601).

        Returns:
            How many rows were deleted, and their log paths for the caller to
            delete.
        """
        finished = "status IN ('completed', 'failed', 'cancelled') AND finished_at IS NOT NULL"
        with self._transaction() as cursor:
            cursor.execute(
                f"SELECT log_path FROM jobs WHERE {finished} AND finished_at < ?",
                (finished_before,),
            )
            logs = [str(row["log_path"]) for row in cursor.fetchall() if row["log_path"]]
            cursor.execute(
                f"DELETE FROM jobs WHERE {finished} AND finished_at < ?", (finished_before,)
            )
            return cursor.rowcount, logs

    # =========================================================================
    # Utility methods
    # =========================================================================

    # =========================================================================
    # Schema v10: blue/green, secret marks, GitHub installation, previews link
    # =========================================================================

    def _set_app_columns(self, domain: str, values: dict[str, Any]) -> bool:
        """
        Write some of an application's own-setter columns.

        Args:
            domain: Application domain.
            values: Column name to value; names come from this class only.

        Returns:
            True if the application exists and the row was updated.
        """
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self._transaction() as cursor:
            cursor.execute(
                f"UPDATE apps SET {assignments}, updated_at = ? WHERE domain = ?",
                (*values.values(), datetime.now().isoformat(), domain),
            )
            return cursor.rowcount > 0

    def app_port_claims(self) -> list[tuple[int, str, str]]:
        """
        List every port an application holds, and whose it is.

        The one reading of "which ports do the applications own": a port nothing listens on
        can still be an application's (one that is stopped, or the idle instance of one in
        zero-downtime mode, which answers on the port after its own). The registry of who
        holds a port (:class:`~noust.managers.port_claims.PortClaims`) is built on this.

        Returns:
            ``(port, domain, detail)`` for every application's port, the second port of each
            application in zero-downtime mode (``detail`` says ``idle copy``) and the ports of
            the extra copies of the ones scaled out (``extra copy``); ``detail`` is empty for
            an application's own port.
        """
        from noust.core.app_replica_store import reserved_ports_by_app

        claims: list[tuple[int, str, str]] = []
        for app in self.list_apps():
            if app.port:
                claims.append((app.port, app.domain, ""))
                if app.zero_downtime:
                    claims.append((app.port + 1, app.domain, "idle copy"))
        claims.extend(reserved_ports_by_app(store=self))
        return claims

    def ports_owned_by_apps(self) -> set[int]:
        """
        List the ports stored applications own, whether or not they listen now.

        Every port picker skips these (see :meth:`app_port_claims`).

        Returns:
            Every application's port, the second port of each application
            in zero-downtime mode and the ports of the extra copies of the
            ones scaled out.
        """
        return {port for port, _domain, _detail in self.app_port_claims()}

    def set_zero_downtime(
        self, domain: str, enabled: bool, *, drain_seconds: int | None = None
    ) -> bool:
        """
        Turn blue/green activation on or off for an application.

        Only the flag and the drain are stored here; moving the application
        between the two modes (units, upstream) is the deployer's work, which
        calls this once that is done.

        Args:
            domain: Application domain.
            enabled: True for two instances and a switch of the upstream.
            drain_seconds: Seconds the old instance keeps running after the
                switch; None for :data:`DEFAULT_DRAIN_SECONDS`.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The drain is out of range; nothing is written.
        """
        if drain_seconds is not None and (
            isinstance(drain_seconds, bool)
            or not isinstance(drain_seconds, int)
            or not 0 <= drain_seconds <= MAX_DRAIN_SECONDS
        ):
            raise ValidationError(
                f"Cannot drain for {drain_seconds!r} seconds",
                details=f"Drain from 0 to {MAX_DRAIN_SECONDS} seconds.",
                field="drain_seconds",
            )
        return self._set_app_columns(
            domain,
            {
                "zero_downtime": 1 if enabled else 0,
                "drain_seconds": drain_seconds,
                # The color means nothing once the mode is off.
                **({} if enabled else {"active_color": None}),
            },
        )

    def set_active_color(self, domain: str, color: str | None) -> bool:
        """
        Record which instance of a blue/green application serves.

        Args:
            domain: Application domain.
            color: ``blue``, ``green``, or None when none does.

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: The color is neither.
        """
        if color is not None and color not in BLUE_GREEN_COLORS:
            raise ValidationError(f"Unknown instance color: {color!r}")
        return self._set_app_columns(domain, {"active_color": color})

    def set_env_secret_marks(self, domain: str, marks: dict[str, bool]) -> bool:
        """
        Store which environment variables the operator marked secret or not.

        Replaces every mark at once. A variable absent from ``marks`` is
        judged by its name and value again.

        Args:
            domain: Application domain.
            marks: Variable name to True (secret) or False (not secret).

        Returns:
            True if the application exists and the row was updated.

        Raises:
            ValidationError: A name is not an environment variable name, or a
                mark is not a boolean.
        """
        from noust.validators.environment import ENV_NAME_PATTERN

        for name, mark in marks.items():
            if not isinstance(name, str) or not ENV_NAME_PATTERN.match(name):
                raise ValidationError(f"Invalid variable name: {name!r}", field="marks")
            if not isinstance(mark, bool):
                raise ValidationError(f"The mark of {name} must be true or false", field="marks")
        return self._set_app_columns(
            domain, {"env_secret_marks": json.dumps(dict(marks), sort_keys=True)}
        )

    def set_github_installation(self, domain: str, installation_id: int | None) -> bool:
        """
        Record which GitHub App installation clones an application's source.

        Args:
            domain: Application domain.
            installation_id: The installation, or None for none.

        Returns:
            True if the application exists and the row was updated.
        """
        return self._set_app_columns(domain, {"github_installation_id": installation_id})

    def set_preview_parent(self, domain: str, parent: str | None) -> bool:
        """
        Record that an application is the preview of another.

        Args:
            domain: The preview's domain.
            parent: The application it previews, or None.

        Returns:
            True if the application exists and the row was updated.
        """
        return self._set_app_columns(domain, {"preview_parent": parent})

    # =========================================================================
    # Previews (schema v10)
    # =========================================================================

    def get_preview_settings(self, app_domain: str) -> PreviewSettings | None:
        """
        Read the previews an application allows.

        Args:
            app_domain: Application domain.

        Returns:
            Its settings, or None when previews are off.
        """
        row = (
            self._get_connection()
            .execute("SELECT * FROM preview_settings WHERE app_domain = ?", (app_domain,))
            .fetchone()
        )
        return PreviewSettings.from_row(row) if row else None

    def save_preview_settings(self, settings: PreviewSettings) -> PreviewSettings:
        """
        Turn previews on for an application, or change their settings.

        Values are validated by the previews manager before they get here.

        Args:
            settings: The settings.

        Returns:
            The settings as stored.
        """
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO preview_settings (app_domain, base_domain, max_previews, "
                "ttl_hours, allow_bots, exclude_env, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(app_domain) DO UPDATE SET base_domain = excluded.base_domain, "
                "max_previews = excluded.max_previews, ttl_hours = excluded.ttl_hours, "
                "allow_bots = excluded.allow_bots, exclude_env = excluded.exclude_env, "
                "updated_at = excluded.updated_at",
                (
                    settings.app_domain,
                    settings.base_domain,
                    settings.max_previews,
                    settings.ttl_hours,
                    1 if settings.allow_bots else 0,
                    json.dumps(list(settings.exclude_env)),
                    now,
                    now,
                ),
            )
            stored = self.get_preview_settings(settings.app_domain)
            return _written(stored)

    def delete_preview_settings(self, app_domain: str) -> bool:
        """
        Turn previews off for an application (its previews are not touched).

        Args:
            app_domain: Application domain.

        Returns:
            True if they were on.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM preview_settings WHERE app_domain = ?", (app_domain,))
            return cursor.rowcount > 0

    def save_preview(self, preview: PreviewRecord) -> PreviewRecord:
        """
        Create or update the preview of one pull request.

        Keyed by application and pull request number: a new push to the same
        pull request updates its row. A record without a comment id keeps the
        one stored: the push that rewrites the row read it before a build
        posted the comment, and must not make the next build post another.

        Args:
            preview: The preview.

        Returns:
            The preview as stored, with its id.
        """
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO previews (parent_domain, domain, number, branch, head_sha, provider, "
                "repository, comment_ref, status, error, created_at, updated_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(parent_domain, number) DO UPDATE SET domain = excluded.domain, "
                "branch = excluded.branch, head_sha = excluded.head_sha, "
                "provider = excluded.provider, repository = excluded.repository, "
                "comment_ref = COALESCE(excluded.comment_ref, previews.comment_ref), "
                "status = excluded.status, "
                "error = excluded.error, updated_at = excluded.updated_at, "
                "expires_at = excluded.expires_at",
                (
                    preview.parent_domain,
                    preview.domain,
                    preview.number,
                    preview.branch,
                    preview.head_sha,
                    preview.provider,
                    preview.repository,
                    preview.comment_ref,
                    preview.status,
                    preview.error,
                    now,
                    now,
                    preview.expires_at,
                ),
            )
            stored = self.get_preview(preview.parent_domain, preview.number)
            return _written(stored)

    #: The columns :meth:`update_preview` writes and compares.
    _PREVIEW_UPDATE_COLUMNS = frozenset({"status", "error", "comment_ref", "head_sha"})

    def update_preview(
        self,
        parent_domain: str,
        number: int,
        values: dict[str, Any],
        *,
        expect: dict[str, Any] | None = None,
    ) -> PreviewRecord | None:
        """
        Write some columns of one preview, only if it still is as expected.

        Unlike :meth:`save_preview`, which writes the whole row, this writes
        only what changed, so a build that read the row before a push does
        not put back the commit the push replaced.

        Args:
            parent_domain: The application previewed.
            number: The pull request number.
            values: Column to new value: ``status``, ``error``, ``comment_ref``.
            expect: Column to the value it must still have (``status``,
                ``head_sha``...), NULL included; None writes unconditionally.

        Returns:
            The preview as stored after the write, or None when it does not
            exist or no longer matches ``expect`` (nothing is written then).

        Raises:
            ValueError: A column is not one this method writes or compares.
        """
        conditions = dict(expect or {})
        unknown = (set(values) | set(conditions)) - self._PREVIEW_UPDATE_COLUMNS
        if unknown or not values:
            raise ValueError(f"Cannot update preview columns: {sorted(unknown) or 'none'}")
        assignments = ", ".join(f"{column} = ?" for column in values)
        where = "".join(f" AND {column} IS ?" for column in conditions)
        with self._transaction() as cursor:
            cursor.execute(
                f"UPDATE previews SET {assignments}, updated_at = ? "
                f"WHERE parent_domain = ? AND number = ?{where}",
                (*values.values(), _utc_now(), parent_domain, number, *conditions.values()),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_preview(parent_domain, number)

    def get_preview(self, parent_domain: str, number: int) -> PreviewRecord | None:
        """
        Read the preview of one pull request.

        Args:
            parent_domain: The application previewed.
            number: The pull request number.

        Returns:
            The preview, or None.
        """
        row = (
            self._get_connection()
            .execute(
                "SELECT * FROM previews WHERE parent_domain = ? AND number = ?",
                (parent_domain, number),
            )
            .fetchone()
        )
        return PreviewRecord.from_row(row) if row else None

    def get_preview_by_domain(self, domain: str) -> PreviewRecord | None:
        """
        Read a preview by its own domain.

        Args:
            domain: The preview's domain.

        Returns:
            The preview, or None.
        """
        row = (
            self._get_connection()
            .execute("SELECT * FROM previews WHERE domain = ?", (domain,))
            .fetchone()
        )
        return PreviewRecord.from_row(row) if row else None

    def list_previews(self, parent_domain: str | None = None) -> list[PreviewRecord]:
        """
        List previews, oldest first.

        Args:
            parent_domain: Only this application's; None for all.

        Returns:
            The previews.
        """
        if parent_domain is None:
            rows = self._get_connection().execute("SELECT * FROM previews ORDER BY id").fetchall()
        else:
            rows = (
                self._get_connection()
                .execute(
                    "SELECT * FROM previews WHERE parent_domain = ? ORDER BY id", (parent_domain,)
                )
                .fetchall()
            )
        return [PreviewRecord.from_row(row) for row in rows]

    def list_expired_previews(self, now: str) -> list[PreviewRecord]:
        """
        List previews whose time is up.

        Args:
            now: The current time, UTC ISO 8601, as :func:`_utc_now` writes.

        Returns:
            The previews that expired at or before ``now``.
        """
        rows = (
            self._get_connection()
            .execute("SELECT * FROM previews WHERE expires_at <= ? ORDER BY id", (now,))
            .fetchall()
        )
        return [PreviewRecord.from_row(row) for row in rows]

    def delete_preview(self, domain: str, *, status: str | None = None) -> bool:
        """
        Forget a preview (its application is removed by the previews manager).

        Args:
            domain: The preview's domain.
            status: Only if its status is still this one: a pull request
                reopened while its preview was being removed has a pending
                record again, which the removal must leave.

        Returns:
            True if it existed (with that status) and is gone.
        """
        with self._transaction() as cursor:
            if status is None:
                cursor.execute("DELETE FROM previews WHERE domain = ?", (domain,))
            else:
                cursor.execute(
                    "DELETE FROM previews WHERE domain = ? AND status = ?", (domain, status)
                )
            return cursor.rowcount > 0

    # =========================================================================
    # Backup destinations and schedules (schema v10)
    # =========================================================================

    def save_backup_destination(
        self, destination: BackupDestinationRecord
    ) -> BackupDestinationRecord:
        """
        Create or replace a backup destination (its credentials are secret files).

        Args:
            destination: The destination.

        Returns:
            The destination as stored.
        """
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO backup_destinations (name, backend, settings, encrypted, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET backend = excluded.backend, "
                "settings = excluded.settings, encrypted = excluded.encrypted, "
                "updated_at = excluded.updated_at",
                (
                    destination.name,
                    destination.backend,
                    json.dumps(destination.settings, sort_keys=True),
                    1 if destination.encrypted else 0,
                    now,
                    now,
                ),
            )
            stored = self.get_backup_destination(destination.name)
            return _written(stored)

    def get_backup_destination(self, name: str) -> BackupDestinationRecord | None:
        """
        Read a backup destination.

        Args:
            name: Its name.

        Returns:
            The destination, or None.
        """
        row = (
            self._get_connection()
            .execute("SELECT * FROM backup_destinations WHERE name = ?", (name,))
            .fetchone()
        )
        return BackupDestinationRecord.from_row(row) if row else None

    def list_backup_destinations(self) -> list[BackupDestinationRecord]:
        """
        List the backup destinations by name.

        Returns:
            The destinations.
        """
        rows = (
            self._get_connection()
            .execute("SELECT * FROM backup_destinations ORDER BY name")
            .fetchall()
        )
        return [BackupDestinationRecord.from_row(row) for row in rows]

    def delete_backup_destination(self, name: str) -> bool:
        """
        Forget a backup destination.

        Args:
            name: Its name.

        Returns:
            True if it existed.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM backup_destinations WHERE name = ?", (name,))
            return cursor.rowcount > 0

    def save_backup_schedule(self, schedule: BackupScheduleRecord) -> BackupScheduleRecord:
        """
        Create or replace an application's backup schedule.

        Args:
            schedule: The schedule.

        Returns:
            The schedule as stored.
        """
        now = _utc_now()
        with self._transaction() as cursor:
            # Only an insert uses these; a schedule that exists keeps its owner
            # (the application's, which a move changes together).
            project_id, environment_id = (
                (schedule.project_id, schedule.environment_id)
                if schedule.project_id is not None and schedule.environment_id is not None
                else teams_ownership.new_row_owner(cursor, app_domain=schedule.app_domain)
            )
            cursor.execute(
                "INSERT INTO backup_schedules (app_domain, schedule, include_databases, "
                "retention_count, retention_days, retention_bytes, remote_only, destinations, "
                "created_at, updated_at, project_id, environment_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(app_domain) DO UPDATE SET schedule = excluded.schedule, "
                "include_databases = excluded.include_databases, "
                "retention_count = excluded.retention_count, "
                "retention_days = excluded.retention_days, "
                "retention_bytes = excluded.retention_bytes, "
                "remote_only = excluded.remote_only, "
                "destinations = excluded.destinations, updated_at = excluded.updated_at",
                (
                    schedule.app_domain,
                    schedule.schedule,
                    1 if schedule.include_databases else 0,
                    schedule.retention_count,
                    schedule.retention_days,
                    schedule.retention_bytes,
                    1 if schedule.remote_only else 0,
                    json.dumps(schedule.destinations, sort_keys=True),
                    now,
                    now,
                    project_id,
                    environment_id,
                ),
            )
            stored = self.get_backup_schedule(schedule.app_domain)
            return _written(stored)

    def get_backup_schedule(self, app_domain: str) -> BackupScheduleRecord | None:
        """
        Read an application's backup schedule.

        Args:
            app_domain: Application domain.

        Returns:
            The schedule, or None.
        """
        row = (
            self._get_connection()
            .execute("SELECT * FROM backup_schedules WHERE app_domain = ?", (app_domain,))
            .fetchone()
        )
        return BackupScheduleRecord.from_row(row) if row else None

    def list_backup_schedules(self) -> list[BackupScheduleRecord]:
        """
        List every backup schedule by domain.

        Returns:
            The schedules.
        """
        rows = (
            self._get_connection()
            .execute("SELECT * FROM backup_schedules ORDER BY app_domain")
            .fetchall()
        )
        return [BackupScheduleRecord.from_row(row) for row in rows]

    def delete_backup_schedule(self, app_domain: str) -> bool:
        """
        Forget an application's backup schedule.

        Args:
            app_domain: Application domain.

        Returns:
            True if it existed.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM backup_schedules WHERE app_domain = ?", (app_domain,))
            return cursor.rowcount > 0

    # =========================================================================
    # GitHub App (schema v10)
    # =========================================================================

    def save_github_app(self, app: GitHubAppRecord) -> GitHubAppRecord:
        """
        Record this server's GitHub App, replacing any previous one.

        Args:
            app: The app as GitHub created it.

        Returns:
            The app as stored.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO github_app (id, app_id, slug, name, owner, html_url, client_id, "
                "created_at) VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET app_id = excluded.app_id, slug = excluded.slug, "
                "name = excluded.name, owner = excluded.owner, html_url = excluded.html_url, "
                "client_id = excluded.client_id, created_at = excluded.created_at",
                (
                    app.app_id,
                    app.slug,
                    app.name,
                    app.owner,
                    app.html_url,
                    app.client_id,
                    _utc_now(),
                ),
            )
            stored = self.get_github_app()
            return _written(stored)

    def get_github_app(self) -> GitHubAppRecord | None:
        """
        Read this server's GitHub App.

        Returns:
            The app, or None when there is none.
        """
        row = self._get_connection().execute("SELECT * FROM github_app WHERE id = 1").fetchone()
        return GitHubAppRecord.from_row(row) if row else None

    def delete_github_app(self) -> bool:
        """
        Forget the GitHub App, its installations, and every application's link to them.

        Returns:
            True if there was one.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM github_installations")
            cursor.execute("UPDATE apps SET github_installation_id = NULL")
            cursor.execute("DELETE FROM github_app")
            return cursor.rowcount > 0

    def save_github_installation(
        self, installation: GitHubInstallationRecord
    ) -> GitHubInstallationRecord:
        """
        Record an installation of the GitHub App, or update it.

        Args:
            installation: The installation.

        Returns:
            The installation as stored.
        """
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO github_installations (installation_id, account, account_type, "
                "repository_selection, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(installation_id) DO UPDATE SET account = excluded.account, "
                "account_type = excluded.account_type, "
                "repository_selection = excluded.repository_selection, "
                "updated_at = excluded.updated_at",
                (
                    installation.installation_id,
                    installation.account,
                    installation.account_type,
                    installation.repository_selection,
                    now,
                    now,
                ),
            )
        row = (
            self._get_connection()
            .execute(
                "SELECT * FROM github_installations WHERE installation_id = ?",
                (installation.installation_id,),
            )
            .fetchone()
        )
        return GitHubInstallationRecord.from_row(row)

    def list_github_installations(self) -> list[GitHubInstallationRecord]:
        """
        List the GitHub App's installations by account.

        Returns:
            The installations.
        """
        rows = (
            self._get_connection()
            .execute("SELECT * FROM github_installations ORDER BY account")
            .fetchall()
        )
        return [GitHubInstallationRecord.from_row(row) for row in rows]

    def delete_github_installation(self, installation_id: int) -> bool:
        """
        Forget an installation, and every application's link to it.

        Args:
            installation_id: The installation.

        Returns:
            True if it existed.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE apps SET github_installation_id = NULL WHERE github_installation_id = ?",
                (installation_id,),
            )
            cursor.execute(
                "DELETE FROM github_installations WHERE installation_id = ?", (installation_id,)
            )
            return cursor.rowcount > 0

    # =========================================================================
    # Fleet nodes (schema v11)
    # =========================================================================

    def save_node(self, node: NodeRecord) -> NodeRecord:
        """
        Record a node, or replace what is recorded about it.

        ``created_at`` is kept from the first save; ``updated_at`` is now.

        Args:
            node: The node.

        Returns:
            The node as stored.

        Raises:
            ValidationError: The status is not one of :data:`NODE_STATUSES`.
        """
        if node.status not in NODE_STATUSES:
            raise ValidationError(
                f"Unknown node status: {node.status!r}",
                details=f"Use one of: {', '.join(NODE_STATUSES)}.",
            )
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO nodes (name, ssh_host, ssh_port, ssh_user, host_key, console_port, "
                "version, status, last_seen, allow_shell, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET ssh_host = excluded.ssh_host, "
                "ssh_port = excluded.ssh_port, ssh_user = excluded.ssh_user, "
                "host_key = excluded.host_key, console_port = excluded.console_port, "
                "version = excluded.version, status = excluded.status, "
                "last_seen = excluded.last_seen, allow_shell = excluded.allow_shell, "
                "updated_at = excluded.updated_at",
                (
                    node.name,
                    node.ssh_host,
                    node.ssh_port,
                    node.ssh_user,
                    node.host_key,
                    node.console_port,
                    node.version,
                    node.status,
                    node.last_seen,
                    1 if node.allow_shell else 0,
                    node.created_at or now,
                    now,
                ),
            )
            row = cursor.execute("SELECT * FROM nodes WHERE name = ?", (node.name,)).fetchone()
        return _written(NodeRecord.from_row(row) if row else None)

    def get_node(self, name: str) -> NodeRecord | None:
        """
        Read one node.

        Args:
            name: The node's name.

        Returns:
            The node, or None when there is none by that name.
        """
        row = (
            self._get_connection().execute("SELECT * FROM nodes WHERE name = ?", (name,)).fetchone()
        )
        return NodeRecord.from_row(row) if row else None

    def list_nodes(self) -> list[NodeRecord]:
        """
        List every node, by name.

        Returns:
            The nodes.
        """
        rows = self._get_connection().execute("SELECT * FROM nodes ORDER BY name").fetchall()
        return [NodeRecord.from_row(row) for row in rows]

    def delete_node(self, name: str) -> bool:
        """
        Forget a node. Its secret files are the caller's to remove.

        Args:
            name: The node's name.

        Returns:
            True if it existed.
        """
        with self._transaction() as cursor:
            cursor.execute("DELETE FROM nodes WHERE name = ?", (name,))
            return cursor.rowcount > 0

    def set_node_status(self, name: str, status: str, *, version: str | None = None) -> bool:
        """
        Record what the central last learnt about a node.

        ``reachable`` also stamps ``last_seen``; a version, when given, is
        recorded with it. Any other status keeps the last known version and
        the last time the node answered, which is what an operator looking at
        an unreachable node wants to know.

        Args:
            name: The node's name.
            status: One of :data:`NODE_STATUSES`.
            version: The version the node reported, if it just reported one.

        Returns:
            True if the node exists.

        Raises:
            ValidationError: The status is not one of :data:`NODE_STATUSES`.
        """
        if status not in NODE_STATUSES:
            raise ValidationError(
                f"Unknown node status: {status!r}",
                details=f"Use one of: {', '.join(NODE_STATUSES)}.",
            )
        now = _utc_now()
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE nodes SET status = ?, updated_at = ?, "
                "version = COALESCE(?, version), "
                "last_seen = CASE WHEN ? = 'reachable' THEN ? ELSE last_seen END "
                "WHERE name = ?",
                (status, now, version, status, now, name),
            )
            return cursor.rowcount > 0

    # =========================================================================
    # Fleet access ceilings (schema v12)
    # =========================================================================

    def set_node_access(self, name: str, level: str | None, host_access: bool | None) -> bool:
        """
        Record the access ceiling a node published (on a central).

        Args:
            name: The node's name.
            level: ``read``, ``deploy`` or ``admin``; None when the node did
                not say (a 3.0 node), which forgets what was known.
            host_access: Whether the ceiling includes host access; None when unknown.

        Returns:
            True if the node exists.
        """
        with self._transaction() as cursor:
            cursor.execute(
                "UPDATE nodes SET access_level = ?, host_access = ?, access_read_at = ? "
                "WHERE name = ?",
                (
                    level,
                    None if host_access is None else int(host_access),
                    _utc_now(),
                    name,
                ),
            )
            return cursor.rowcount > 0

    def get_fleet_access(self) -> dict[str, Any] | None:
        """
        Read this server's own access ceiling for its centrals (on a node).

        Returns:
            ``level``, ``host_access``, ``updated_at`` and ``updated_by``, or
            None when it was never set.
        """
        row = (
            self._get_connection()
            .execute(
                "SELECT level, host_access, updated_at, updated_by FROM fleet_access WHERE id = 1"
            )
            .fetchone()
        )
        return dict(row) if row else None

    def set_fleet_access(
        self, level: str, host_access: bool, *, updated_by: str | None = None
    ) -> None:
        """
        Set this server's own access ceiling for its centrals (on a node).

        Args:
            level: ``read``, ``deploy`` or ``admin``.
            host_access: Whether a central may change how this server is reached.
            updated_by: Who set it.

        Raises:
            ValidationError: The level is not one of the three.
        """
        if level not in ("read", "deploy", "admin"):
            raise ValidationError(
                f"Unknown fleet access level: {level!r}",
                details="Use one of: read, deploy, admin.",
            )
        with self._transaction() as cursor:
            cursor.execute(
                "INSERT INTO fleet_access (id, level, host_access, updated_at, updated_by) "
                "VALUES (1, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET level = excluded.level, "
                "host_access = excluded.host_access, updated_at = excluded.updated_at, "
                "updated_by = excluded.updated_by",
                (level, int(host_access), _utc_now(), updated_by),
            )

    def get_app_with_relations(self, domain: str) -> dict[str, Any] | None:
        """
        Get application with all related resources.

        Args:
            domain: Application domain.

        Returns:
            Dictionary with app, site, service, and databases.
        """
        app = self.get_app(domain)
        if not app:
            return None

        result = {
            "app": app,
            "site": self.get_site_by_app_id(app.id) if app.id else None,
            "service": self.get_service_by_app_id(app.id) if app.id else None,
            "databases": self.list_databases(app_id=app.id) if app.id else [],
        }

        return result

    def get_statistics(self) -> dict[str, Any]:
        """Get store statistics."""
        with self._transaction() as cursor:
            stats = {}

            cursor.execute("SELECT COUNT(*) FROM apps")
            stats["total_apps"] = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM apps WHERE status = 'running'")
            stats["running_apps"] = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM sites")
            stats["total_sites"] = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM services")
            stats["total_services"] = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM databases")
            stats["total_databases"] = cursor.fetchone()[0]

            cursor.execute("SELECT app_type, COUNT(*) as count FROM apps GROUP BY app_type")
            stats["apps_by_type"] = {row["app_type"]: row["count"] for row in cursor.fetchall()}

            cursor.execute("SELECT engine, COUNT(*) as count FROM databases GROUP BY engine")
            stats["databases_by_engine"] = {
                row["engine"]: row["count"] for row in cursor.fetchall()
            }

            return stats

    def close(self) -> None:
        """Close the calling thread's database connection."""
        self._connections.close()

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton instance (useful for testing)."""
        with cls._lock:
            if cls._instance:
                cls._instance.close()
            cls._instance = None


# Convenience function to get store instance
def get_store(db_path: Path | None = None, fs: FileSystem | None = None) -> NoustStore:
    """
    Get the Noust store instance.

    Args:
        db_path: Optional custom database path.
        fs: Optional filesystem to create the database through. Only honoured
            when the singleton is built; an existing instance keeps its own.

    Returns:
        NoustStore singleton instance.
    """
    return NoustStore(db_path, fs)
