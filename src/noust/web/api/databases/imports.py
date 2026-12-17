# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``/api/databases/imports``: bring a dump from somewhere else into a database.

A client of one class, :class:`~noust.managers.database.imports.DatabaseImports`,
which ``noust db import`` calls too. The API has two ways in:

- **An upload**, in chunks, because a dump is as big as the database it came
  from and a request that carries it whole outlives every proxy. The client
  starts an upload (name and size; the size is capped by
  ``databases.import_max_bytes``, 10 GiB unless raised), sends each chunk with
  the offset the server last reported, asks for the status to resume after a
  dropped connection, and completes it, which checks the size and the digest
  it declared and says what the file is.
- **A path on the server**, held to the ``imports`` folder of the backup
  directory and to the folders ``databases.import_directories`` lists: the API
  must not become a way to point the database superuser at any file on the
  disk. The CLI has no such limit; it is root on the machine.

Loading is a job, with sudo mode, like every restore: the target is dumped
first and put back if the load fails.

A dump of **all** databases (``pg_dumpall``) is another operation, ``/imports/cluster``:
the plan first (what would be created, loaded over or left out, and which accounts), read from the
file without changing anything, then the job, which asks for ``confirm_users`` when the accounts
of the dump are to be made (:mod:`~noust.managers.database.cluster_import`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from noust.core.accounts.approvals import DATABASE_LOAD_ROOT_RULE, DATABASE_LOAD_RULE
from noust.core.exceptions import ConfirmationRequired, DatabaseBackupError, ValidationError
from noust.managers.database.cluster_import import ClusterImporter
from noust.managers.database.imports import (
    CLUSTER_ACCEPTS,
    DatabaseImports,
    resolve_server_path,
)
from noust.managers.database.uploads import (
    MAX_CHUNK_BYTES,
    Upload,
    UploadOffsetError,
    UploadStore,
)
from noust.web.api.approvals import ensure_second_person
from noust.web.api.auth import get_current_session
from noust.web.api.databases.common import ActionResponse, queue, service
from noust.web.api.databases.jobs import _done, _service
from noust.web.api.deps import JobAcceptedResponse, NoustErrorRoute, require_elevated
from noust.web.auth import actor_label
from noust.web.jobs import JobContext, JobType
from noust.web.permissions import Permission
from noust.web.permissions.enforce import check_permission
from noust.web.pydantic_compat import iso_offset_validator

router = APIRouter(route_class=NoustErrorRoute)


# ------------------------------------------------------------------- models


class DumpFormatResponse(BaseModel):
    """
    What a file was found to be.

    Attributes:
        kind: ``pg-custom``, ``pg-tar``, ``sql``, ``tar-sql``, ``mongo-archive``,
            ``mongo-tree`` or ``unknown``.
        compression: ``none``, ``gzip``, ``bz2``, ``xz`` or ``zip`` around it.
        description: One sentence to show.
        engines: The engines that can load it.
        scope: ``database`` for the dump of one database, ``cluster`` for a dump of every
            database of an engine (``/imports/cluster``).
    """

    kind: str
    compression: str
    description: str
    engines: list[str] = Field(default_factory=list)
    scope: str = "database"


class UploadStartRequest(BaseModel):
    """
    Request to start an upload.

    Attributes:
        file_name: The dump's name; it must end in .sql, .gz, .zip, .tar, .bz2,
            .xz, .dump or .archive. Only its extension is read.
        size: Its size in bytes, which the upload may not exceed.
        sha256: The digest the finished file must have, when the client has
            computed one; a mismatch discards the upload.
    """

    file_name: str = Field(..., min_length=1, max_length=255)
    size: int = Field(..., ge=1)
    sha256: str | None = Field(default=None, min_length=64, max_length=64)


class UploadResponse(BaseModel):
    """
    An upload.

    Attributes:
        id: What every later call names it by.
        file_name: The name the client gave.
        size: Bytes the client said the file has.
        received: Bytes the server holds: the offset the next chunk starts at.
        sha256: The digest the client declared, if any.
        created_at: When it was started.
        updated_at: When its last chunk arrived.
        complete: Every byte is in and checked.
        chunk_size: The most one chunk may carry.
        format: What the file is, once it is complete.
    """

    id: str
    file_name: str
    size: int
    received: int
    sha256: str | None = None
    created_at: str
    updated_at: str
    complete: bool = False
    chunk_size: int = MAX_CHUNK_BYTES
    format: DumpFormatResponse | None = None

    _iso_timestamps = iso_offset_validator("created_at", "updated_at")


class SourceRequest(BaseModel):
    """
    Where a dump is: an upload, or a path on the server. Exactly one.

    Attributes:
        upload_id: A finished upload.
        path: An absolute path inside a folder dumps may be imported from.
    """

    upload_id: str | None = None
    path: str | None = None


class InspectRequest(SourceRequest):
    """
    Request to say what a dump is.

    Attributes:
        engine: An engine to judge it against; without one, only what it is.
    """

    engine: str | None = None


class InspectResponse(BaseModel):
    """
    What a dump is, and whether an engine can load it.

    Attributes:
        format: What it is.
        size: Bytes.
        size_human: Bytes, readable.
        loadable: Whether the engine can load it; null without an engine.
        reason: Why not, in a sentence.
    """

    format: DumpFormatResponse
    size: int
    size_human: str
    loadable: bool | None = None
    reason: str | None = None


class ImportRequest(SourceRequest):
    """
    Request to import a dump.

    Attributes:
        engine: The engine.
        database: The database to load into; created when it does not exist.
        replace: Drop and recreate it first. A safety copy is taken before and
            put back when the load fails.
        keep_owners: PostgreSQL: keep the owners and privileges the dump names
            instead of giving everything to the database's owner.
        safety_backup: Dump the database first when it is loaded over rather
            than replaced.
        as_superuser: PostgreSQL: load the dump as the server's superuser
            instead of the database's owner. A dump can run programs on the
            server with that account, so it needs ``confirm_superuser`` too.
        confirm_superuser: The operator accepted what ``as_superuser`` costs.
            Without it the answer is a 400 ``confirmation_required`` carrying
            the warning, and nothing is queued.
        owner: PostgreSQL: the account a database this import makes (a new one, or one it drops
            and recreates) belongs to, instead of the default. It must exist; a database loaded
            over keeps its owner.
    """

    engine: str
    database: str
    replace: bool = False
    keep_owners: bool = False
    safety_backup: bool = True
    as_superuser: bool = False
    confirm_superuser: bool = False
    owner: str | None = None


class ClusterRequest(SourceRequest):
    """
    Request to plan or import a dump of all databases.

    Attributes:
        engine: The engine (``postgresql``).
        restore_users: Also create the accounts of the dump, without the power the source gave them
            and never over one that exists; the databases then keep the owners and privileges the
            dump names for them.
        databases: Only these databases; the server's own are loaded only when named.
        replace: Drop each database that exists and load a fresh one. A safety copy is taken first.
        safety_backup: Dump a database first when it is loaded over rather than replaced.
        confirm_users: The operator accepted creating the accounts (read them in the plan).
            Without it, ``restore_users`` is a 400 ``confirmation_required`` and nothing is queued.
        as_superuser: Load every database as the server's superuser instead of as its owner. A
            dump can run programs on the server with that account, so it needs
            ``confirm_superuser`` too; for a file the operator made or has read.
        confirm_superuser: The operator accepted what ``as_superuser`` costs.
        accounts_upload_id: MySQL and MariaDB: a finished upload of the accounts, a file of
            ``CREATE USER`` and ``GRANT`` statements (``mysqldump`` does not write them).
        accounts_path: Or a path on the server, held to the folders dumps are read from.
    """

    engine: str
    restore_users: bool = False
    databases: list[str] = Field(default_factory=list)
    replace: bool = False
    safety_backup: bool = True
    confirm_users: bool = False
    as_superuser: bool = False
    confirm_superuser: bool = False
    accounts_upload_id: str | None = None
    accounts_path: str | None = None


class ClusterRolePlan(BaseModel):
    """
    What would happen to one account of the dump.

    Attributes:
        name: The account.
        action: ``create``, ``exists`` (left exactly as it is) or ``skip``.
        reason: Why, when it is not created.
        dropped: Attributes it had at the source that are not carried.
        has_password: The dump holds a password hash for it.
        login: It can sign in.
    """

    name: str
    action: str
    reason: str | None = None
    dropped: list[str] = Field(default_factory=list)
    has_password: bool = False
    login: bool = False


class ClusterDatabasePlan(BaseModel):
    """
    What would happen to one database of the dump.

    Attributes:
        name: The database.
        action: ``create``, ``load``, ``replace`` or ``skip``.
        owner: The account that will own it when it is created.
        reason: Why, when it is skipped.
        size: Bytes of its dump.
    """

    name: str
    action: str
    owner: str | None = None
    reason: str | None = None
    size: int = 0


class ClusterPlanResponse(BaseModel):
    """
    What importing a dump of all databases would do. Nothing has been done.

    Attributes:
        engine: The engine.
        format: What the file is.
        restore_users: The accounts would be made.
        roles: The accounts, each with what happens to it.
        memberships: How many role-to-role grants would be kept.
        databases: The databases, each with what happens to it.
        ignored: What the dump holds that is not carried.
        warnings: What the operator accepts by creating the accounts.
    """

    engine: str
    format: DumpFormatResponse
    restore_users: bool
    roles: list[ClusterRolePlan] = Field(default_factory=list)
    memberships: int = 0
    databases: list[ClusterDatabasePlan] = Field(default_factory=list)
    ignored: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


#: What queueing an import with accounts asks the operator to accept, before the plan is read.
ACCOUNTS_WARNING = (
    "The accounts in the dump will be created on this server with the password hash it holds for "
    "them, without superuser, role-creating, replication or row-security-bypassing power, and "
    "none that exists will be changed. Read the plan for which."
)


# ----------------------------------------------------------------- helpers


def _source_of(request: SourceRequest) -> None:
    """
    Refuse a request that names no dump, or two.

    Args:
        request: The request.

    Raises:
        ValidationError: When it gives neither an upload nor a path, or both.
    """
    if (request.upload_id is None) == (request.path is None):
        raise ValidationError(
            "Give exactly one of upload_id and path",
            details="The dump is either an upload you finished or a file on the server.",
            field="path",
        )


def _store() -> UploadStore:
    """
    Returns:
        The upload sessions of this server.
    """
    return UploadStore()


def _response(upload: Upload, *, with_format: bool = False) -> UploadResponse:
    """
    Turn a session into the response model.

    Args:
        upload: The session.
        with_format: Also read what the file is (a finished upload).

    Returns:
        The response.
    """
    data: dict[str, Any] = upload.to_dict()
    data.pop("owner", None)
    if with_format and upload.complete:
        from noust.managers.database.imports import detect_format

        data["format"] = detect_format(_store().path(upload.id)).to_dict()
    return UploadResponse(**data)


# --------------------------------------------------------------- the uploads


@router.post("/imports/uploads", response_model=UploadResponse, status_code=201)
def start_upload(
    request: UploadStartRequest, session: Annotated[dict, Depends(get_current_session)]
) -> UploadResponse:
    """
    Start an upload. Nothing is sent yet.

    Args:
        request: The file's name and size, and its digest if known.
        session: The authenticated session, which owns the upload.

    Returns:
        The upload, with the offset to start at and the most a chunk may carry.

    Raises:
        ValidationError: 400 for a name that is not a dump's.
        UploadTooLargeError: 400 for a size past the limit or the disk.
    """
    upload = _store().create(
        request.file_name, request.size, owner=actor_label(session), sha256=request.sha256
    )
    return _response(upload)


@router.post("/imports/inspect", response_model=InspectResponse)
def inspect_dump(
    request: InspectRequest, session: Annotated[dict, Depends(get_current_session)]
) -> InspectResponse:
    """
    Say what a dump is and whether an engine can load it. Changes nothing.

    Args:
        request: An upload or a server path, and optionally an engine.
        session: The authenticated session.

    Returns:
        The format and, with an engine, whether it loads.

    Raises:
        ValidationError: 400 for a path outside the folders dumps are read from.
    """
    _source_of(request)
    source = (
        resolve_server_path(request.path, restrict=True)
        if request.path is not None
        else _store().path(request.upload_id or "")
    )
    answer = DatabaseImports(service(session)).inspect(source, engine=request.engine)
    return InspectResponse(**answer)


@router.get("/imports/uploads/{upload_id}", response_model=UploadResponse)
def upload_status(
    upload_id: str, session: Annotated[dict, Depends(get_current_session)]
) -> UploadResponse:
    """
    Say how much of an upload the server holds, which is where to resume.

    Args:
        upload_id: The upload.
        session: The authenticated session; only the one that started it.

    Returns:
        The upload.

    Raises:
        ValidationError: 400 when there is no such upload.
    """
    return _response(_store().get(upload_id, owner=actor_label(session)), with_format=True)


@router.put("/imports/uploads/{upload_id}", response_model=UploadResponse)
async def send_chunk(
    upload_id: str,
    request: Request,
    offset: Annotated[int, Query(ge=0, description="Where this chunk starts in the file")],
    session: Annotated[dict, Depends(get_current_session)],
) -> UploadResponse | JSONResponse:
    """
    Add the next chunk of an upload.

    The body is the raw bytes of the chunk. A chunk at an offset other than the
    one the server holds is refused with 409 and the offset to resume from.

    Args:
        upload_id: The upload.
        request: The request, whose body is the chunk.
        offset: Where the chunk starts.
        session: The authenticated session; only the one that started it.

    Returns:
        The upload, with the new offset.

    Raises:
        ValidationError: 400 for an unknown or finished upload.
    """
    data = await request.body()
    try:
        upload = await run_in_threadpool(
            _store().append, upload_id, offset, data, owner=actor_label(session)
        )
    except UploadOffsetError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "detail": exc.message,
                "hint": exc.details or None,
                "error": "upload_offset",
                "received": exc.received,
            },
        )
    return _response(upload)


@router.post("/imports/uploads/{upload_id}/complete", response_model=UploadResponse)
def complete_upload(
    upload_id: str, session: Annotated[dict, Depends(get_current_session)]
) -> UploadResponse | JSONResponse:
    """
    Close an upload: every byte is in, the digest matches, and say what it is.

    Args:
        upload_id: The upload.
        session: The authenticated session; only the one that started it.

    Returns:
        The finished upload, with the format of the file.

    Raises:
        ValidationError: 400 when the digest does not match (the data is
            discarded) or the upload is unknown.
    """
    try:
        upload = _store().complete(upload_id, owner=actor_label(session))
    except UploadOffsetError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "detail": exc.message,
                "hint": exc.details or None,
                "error": "upload_incomplete",
                "received": exc.received,
            },
        )
    return _response(upload, with_format=True)


@router.delete("/imports/uploads/{upload_id}", response_model=ActionResponse)
def discard_upload(
    upload_id: str, session: Annotated[dict, Depends(get_current_session)]
) -> ActionResponse:
    """
    Throw an upload away.

    Args:
        upload_id: The upload.
        session: The authenticated session; only the one that started it.

    Returns:
        The outcome.

    Raises:
        ValidationError: 400 when there is no such upload.
    """
    _store().get(upload_id, owner=actor_label(session))
    _store().discard(upload_id)
    return ActionResponse(success=True, message="Upload removed")


# ----------------------------------------------------------------- the import


def import_job(
    engine: str,
    database: str,
    upload_id: str | None = None,
    path: str | None = None,
    replace: bool = False,
    keep_owners: bool = False,
    safety_backup: bool = True,
    as_superuser: bool = False,
    owner: str | None = None,
    actor: str | None = None,
    job_context: JobContext | None = None,
) -> dict[str, Any]:
    """
    Import a dump into a database.

    Args:
        engine: The engine.
        database: The database.
        upload_id: A finished upload, removed once it has loaded.
        path: Or a path on the server, left where it is.
        replace: Drop and recreate the database first.
        keep_owners: PostgreSQL: keep the dump's owners and privileges.
        safety_backup: Take the safety copy when nothing is dropped.
        as_superuser: PostgreSQL: load it as the superuser (confirmed when queued).
        owner: PostgreSQL: the account a database the import makes belongs to.
        actor: Who queued it, as the audit trail names them.
        job_context: Injected by the job manager.

    Returns:
        What :meth:`~noust.managers.database.imports.DatabaseImports.run` did.
    """
    steps = {"count": 0}

    def progress(text: str) -> None:
        steps["count"] += 1
        if job_context is not None:
            job_context.update(text, min(90, 10 + 15 * steps["count"]))

    importer = DatabaseImports(_service(job_context, f"Importing into {database}", actor))
    if upload_id is not None:
        outcome = importer.run_upload(
            engine,
            database,
            upload_id,
            replace=replace,
            keep_owners=keep_owners,
            safety_backup=safety_backup,
            on_step=progress,
            as_superuser=as_superuser,
            confirm_superuser=as_superuser,
            create_owner=owner,
        )
    else:
        outcome = importer.run(
            engine,
            database,
            resolve_server_path(path or "", restrict=True),
            replace=replace,
            keep_owners=keep_owners,
            safety_backup=safety_backup,
            on_step=progress,
            as_superuser=as_superuser,
            confirm_superuser=as_superuser,
            create_owner=owner,
        )
    _done(job_context)
    return outcome.to_dict()


def _ensure_may_load(http_request: Request, session: dict[str, Any], *, as_superuser: bool) -> None:
    """
    Ask for what loading a dump needs beyond the permission of its route.

    Args:
        http_request: The request.
        session: The authenticated session.
        as_superuser: The dump is loaded as the engine's superuser, whose sessions run programs on
            the server: that is root-equivalent.

    Raises:
        PermissionDenied: 403 ``permission_denied`` without ``root_equivalent`` for a superuser load.
        HTTPException: 202 ``approval_required`` when a second person decides.
    """
    if as_superuser:
        check_permission(session, Permission.ROOT_EQUIVALENT)
        ensure_second_person(http_request, session, DATABASE_LOAD_ROOT_RULE)
    else:
        ensure_second_person(http_request, session, DATABASE_LOAD_RULE)


def _cluster_source(request: ClusterRequest, session: dict) -> Path:
    """
    Find the dump a cluster request names, held to what the single import is held to.

    Args:
        request: The request.
        session: The authenticated session.

    Returns:
        The file.

    Raises:
        ValidationError: When it names no dump, an unfinished upload or a path outside the
            folders dumps are read from.
    """
    _source_of(request)
    if request.upload_id is not None:
        _store().get(request.upload_id, owner=actor_label(session))
        return _store().path(request.upload_id)
    return resolve_server_path(request.path or "", restrict=True)


def _cluster_accounts(request: ClusterRequest, session: dict) -> Path | None:
    """
    Find the file of accounts a cluster request names, held to the same rules as the dump.

    Args:
        request: The request.
        session: The authenticated session.

    Returns:
        The file, or None when the request names none.

    Raises:
        ValidationError: When it names both an upload and a path, an unfinished upload or a path
            outside the folders dumps are read from.
    """
    if request.accounts_upload_id is not None and request.accounts_path is not None:
        raise ValidationError(
            "Give one of accounts_upload_id and accounts_path, not both",
            field="accounts_path",
        )
    if request.accounts_upload_id is not None:
        _store().get(request.accounts_upload_id, owner=actor_label(session))
        return _store().path(request.accounts_upload_id)
    if request.accounts_path is not None:
        return resolve_server_path(request.accounts_path, restrict=True)
    return None


@router.post("/imports/cluster/plan", response_model=ClusterPlanResponse)
def plan_cluster_import(
    request: ClusterRequest, session: Annotated[dict, Depends(get_current_session)]
) -> ClusterPlanResponse:
    """
    Say what importing a dump of all databases would do. Changes nothing.

    Args:
        request: An upload or a server path, the engine and the options.
        session: The authenticated session.

    Returns:
        The accounts and the databases, each with what happens to it, and what is not carried.

    Raises:
        ValidationError: 400 for an engine with no such dump or a path outside the allowed folders.
        DatabaseBackupError: 400 when the file is not a dump of all databases.
    """
    source = _cluster_source(request, session)
    plan = ClusterImporter(DatabaseImports(service(session))).plan(
        request.engine,
        source,
        restore_users=request.restore_users,
        only=request.databases,
        replace=request.replace,
        accounts=_cluster_accounts(request, session),
    )
    return ClusterPlanResponse(**plan.to_dict())


def cluster_import_job(
    engine: str,
    upload_id: str | None = None,
    path: str | None = None,
    restore_users: bool = False,
    databases: list[str] | None = None,
    replace: bool = False,
    safety_backup: bool = True,
    as_superuser: bool = False,
    accounts_upload_id: str | None = None,
    accounts_path: str | None = None,
    actor: str | None = None,
    job_context: JobContext | None = None,
) -> dict[str, Any]:
    """
    Import a dump of all databases.

    Args:
        engine: The engine.
        upload_id: A finished upload, removed once every database has loaded.
        path: Or a path on the server, left where it is.
        restore_users: Create the accounts of the dump (confirmed when queued).
        databases: Only these databases.
        replace: Replace the databases that exist.
        safety_backup: Dump a database first when it is loaded over.
        as_superuser: Load them as the superuser (confirmed when queued).
        accounts_upload_id: MySQL and MariaDB: the accounts, a finished upload.
        accounts_path: Or a path on the server.
        actor: Who queued it, as the audit trail names them.
        job_context: Injected by the job manager.

    Returns:
        What :meth:`~noust.managers.database.cluster_import.ClusterImporter.run` did.

    Raises:
        DatabaseBackupError: When a database did not load; the others were, and the error says
            which and why in the engine's own words.
    """
    steps = {"count": 0}

    def progress(text: str) -> None:
        steps["count"] += 1
        if job_context is not None:
            job_context.update(text, min(90, 5 + 4 * steps["count"]))

    importer = ClusterImporter(
        DatabaseImports(_service(job_context, "Importing all databases", actor))
    )
    source = (
        _store().path(upload_id)
        if upload_id is not None
        else resolve_server_path(path or "", restrict=True)
    )
    outcome = importer.run(
        engine,
        source,
        restore_users=restore_users,
        confirm_users=restore_users,
        only=databases or (),
        replace=replace,
        safety_backup=safety_backup,
        on_step=progress,
        as_superuser=as_superuser,
        confirm_superuser=as_superuser,
        accounts=(
            _store().path(accounts_upload_id)
            if accounts_upload_id is not None
            else resolve_server_path(accounts_path, restrict=True)
            if accounts_path is not None
            else None
        ),
    )
    _done(job_context)
    if outcome.failed:
        loaded = [d.name for d in outcome.databases if d.status not in ("skipped", "failed")]
        raise DatabaseBackupError(
            f"{len(outcome.failed)} of {len(outcome.failed) + len(loaded)} databases were not imported",
            details="\n\n".join(f"{d.name}:\n{d.detail}" for d in outcome.failed)
            + (f"\n\nImported: {', '.join(loaded)}." if loaded else ""),
        )
    if upload_id is not None:
        _store().discard(upload_id)
    return outcome.to_dict()


@router.post("/imports/cluster", response_model=JobAcceptedResponse, status_code=202)
def import_cluster(
    request: ClusterRequest,
    http_request: Request,
    session: Annotated[dict, Depends(require_elevated)],
) -> JobAcceptedResponse:
    """
    Queue importing a dump of all databases, with sudo mode.

    What can be checked is checked before the job exists: the dump is a finished upload or a file
    in an allowed folder, the engine reads such a dump, and the accounts, when asked for, were
    accepted.

    Args:
        request: The engine, the dump and the options.
        http_request: The request, for what a second person is asked.
        session: The authenticated, elevated session.

    Returns:
        The queued job; its result lists, per database, what happened.

    Raises:
        ValidationError: 400 for an unfinished upload, a path outside the allowed folders or an
            engine with no such dump.
        ConfirmationRequired: 400 ``confirmation_required`` for ``restore_users`` without
            ``confirm_users``.
    """
    _cluster_source(request, session)
    _cluster_accounts(request, session)
    manager = service(session).running(request.engine)
    if manager.engine_type not in CLUSTER_ACCEPTS:
        raise ValidationError(
            f"{manager.DISPLAY_NAME} has no dump of all databases to import",
            details="PostgreSQL's pg_dumpall and MySQL's and MariaDB's mysqldump are read.",
            field="engine",
        )
    if request.restore_users and not request.confirm_users:
        raise ConfirmationRequired([ACCOUNTS_WARNING], field="confirm_users")
    if request.as_superuser:
        DatabaseImports(service(session)).backups.superuser_options(
            manager, None, request.confirm_superuser
        )
    _ensure_may_load(http_request, session, as_superuser=request.as_superuser)
    return queue(
        session,
        job_type=JobType.RESTORE,
        name="Import all databases",
        description=f"Importing a dump of every {manager.DISPLAY_NAME} database",
        func=cluster_import_job,
        kwargs={
            "engine": manager.ENGINE_NAME,
            "upload_id": request.upload_id,
            "path": request.path,
            "restore_users": request.restore_users,
            "databases": request.databases,
            "replace": request.replace,
            "safety_backup": request.safety_backup,
            "as_superuser": request.as_superuser,
            "accounts_upload_id": request.accounts_upload_id,
            "accounts_path": request.accounts_path,
        },
        metadata={"engine": manager.ENGINE_NAME, "kind": "database"},
        message="Importing all databases",
    )


@router.post("/imports", response_model=JobAcceptedResponse, status_code=202)
def import_dump(
    request: ImportRequest,
    http_request: Request,
    session: Annotated[dict, Depends(require_elevated)],
) -> JobAcceptedResponse:
    """
    Queue importing a dump, with sudo mode.

    What is checked here is checked before the job exists, so a mistake is an
    answer and not a failed job: the upload is finished (or the path is in an
    allowed folder), the engine is running and the database name is valid.

    Args:
        request: The engine, the database, the dump and the options.
        http_request: The request, for what a second person is asked.
        session: The authenticated, elevated session.

    Returns:
        The queued job; its result says what the file was and what was done.

    Raises:
        ValidationError: 400 for an unfinished upload, a path outside the
            allowed folders or an unusable name.
        ConfirmationRequired: 400 ``confirmation_required`` for
            ``as_superuser`` without ``confirm_superuser``.
        DatabaseEngineError: When the engine is not running.
    """
    _source_of(request)
    databases = service(session)
    manager = databases.running(request.engine)
    name = manager.validate_database_name(request.database)
    if request.as_superuser:
        # Before the job exists: an unconfirmed request is an answer, not a failed job.
        DatabaseImports(databases).backups.superuser_options(
            manager, None, request.confirm_superuser
        )
    if request.upload_id is not None:
        # Finished, and the caller's: the job holds only the identifier.
        _store().get(request.upload_id, owner=actor_label(session))
        _store().path(request.upload_id)
    else:
        resolve_server_path(request.path or "", restrict=True)
    if manager.engine_type == "redis":
        raise ValidationError(
            "Redis has no dump to import here",
            details="Restore a Redis snapshot from the console's backups list.",
            field="engine",
        )
    if request.owner is not None:
        if manager.engine_type != "postgresql":
            raise ValidationError(
                f"{manager.DISPLAY_NAME} databases have no owner to choose",
                details="Only PostgreSQL's databases belong to an account.",
                field="owner",
            )
        if not manager.user_exists(manager.validate_user_name(request.owner)):
            raise ValidationError(
                f"There is no account called {request.owner}",
                details="Make it first (POST /api/databases/users); the database is made with it.",
                field="owner",
            )
    _ensure_may_load(http_request, session, as_superuser=request.as_superuser)
    return queue(
        session,
        job_type=JobType.RESTORE,
        name=f"Import into {name}",
        description=f"Importing a dump into the {manager.DISPLAY_NAME} database {name}",
        func=import_job,
        kwargs={
            "engine": manager.ENGINE_NAME,
            "database": name,
            "upload_id": request.upload_id,
            "path": request.path,
            "replace": request.replace,
            "keep_owners": request.keep_owners,
            "safety_backup": request.safety_backup,
            "as_superuser": request.as_superuser,
            "owner": request.owner,
        },
        metadata={"engine": manager.ENGINE_NAME, "database": name, "kind": "database"},
        message=f"Importing into {name}",
    )
