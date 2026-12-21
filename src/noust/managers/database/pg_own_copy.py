# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
How a dump is loaded into PostgreSQL without the superuser, a copy Noust took included.

A dump is a script, and the server runs it with the rights of whoever loads it. A copy holds what
the application's account wrote into its database, and part of that is code the server calls while
the copy loads: a CHECK constraint, a column's default or generated value, a domain's check, a
partition key, a cast. Those calls run with the loading session's rights, so a copy loaded by the
superuser ran the account's functions as ``postgres``, which can run programs on the server
(``COPY ... TO PROGRAM``). A copy is therefore loaded the way a file from outside is: by a login
made for the load that is not a superuser and becomes the database's owner
(:mod:`~noust.managers.database.pg_loader`). An archive is first rendered as the SQL it holds
(``pg_restore -f -``, which connects to nothing), so that every copy is read the same way before
anything is dropped (:func:`~noust.managers.database.psql_script.split_own_copy`).

Three things in a copy need more than the owner, and Noust does them itself, from the server's own
catalog and never from the copy's words:

- **Extensions** are created by the superuser from the server's files, by name, after the schemas
  they go in and before anything of the owner's. One the server does not offer refuses the restore
  before anything is dropped.
- **An extension's configuration rows** (PostGIS's ``spatial_ref_sys``) go into tables the owner
  does not own: the owner is lent the right to insert them while the copy loads, and it is taken
  back.
- **Who may use what** (``GRANT``, ``REVOKE``, ``ALTER DEFAULT PRIVILEGES``) names objects the owner
  may not own, the ``public`` schema before PostgreSQL 15 and an extension's tables among them:
  each statement, read as one privilege on one object, is run by the superuser once the copy is in.

Objects a copy gives to another owner are given to the database's owner, and the restore says whose
they were. A database the superuser owns (the one a restore makes on a new server, in a move or under
a new name) is loaded by the role most of the copy's objects belonged to, when the server has it and
it can do no more than an application's account: it is lent what it needs to create there for the
load, and its objects are its own again. A copy holding what only a superuser can create (an event trigger, a foreign data
wrapper) is refused before anything is dropped: loading a file as the superuser stays the
operator's decision (``noust db restore --as-superuser``), confirmed and audited.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from noust.core.exceptions import DatabaseBackupError
from noust.core.fs import is_rehearsal
from noust.core.server_text import say
from noust.managers.database.base import STAGING_DIR_MODE, load_failure, restore_timeout
from noust.managers.database.pg_loader import (
    OwnerFacts,
    asks_for_more_privilege,
    parse_owner,
    role_query,
    sign_in_failed,
    superuser_hint,
)
from noust.managers.database.psql_script import OwnCopyText, copy_owners, split_own_copy

if TYPE_CHECKING:
    from noust.managers.database.postgres import PostgresManager, _LoaderLogin

__all__ = ["PlannedCopy", "load_own_copy", "own_copy_input", "planned_copy", "run_as_loader"]


@dataclass(frozen=True)
class PlannedCopy:
    """
    A copy read into its parts, and whom it is loaded as.

    Attributes:
        parts: The parts.
        borrowed: The role the copy is loaded as in a database the superuser owns, or None to
            load it as the database's owner.
    """

    parts: OwnCopyText
    borrowed: OwnerFacts | None = None


#: The copies being restored, by the path their first part was handed to the loader under.
_PLANS: dict[str, PlannedCopy] = {}

#: The extensions' configuration relations the loader may not write, and the privilege it is lent.
_CONFIGURATION_SQL = (
    "SELECT pg_catalog.quote_ident(n.nspname) || '.' || pg_catalog.quote_ident(c.relname) "
    "|| chr(31) || (c.relkind = 'S')::text "
    "FROM pg_catalog.pg_extension e CROSS JOIN LATERAL pg_catalog.unnest(e.extconfig) AS x(oid) "
    "JOIN pg_catalog.pg_class c ON c.oid = x.oid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE e.extname = ANY (ARRAY[{names}]::text[]) AND NOT CASE WHEN c.relkind = 'S' "
    "THEN pg_catalog.has_sequence_privilege({who}, c.oid, 'UPDATE') "
    "ELSE pg_catalog.has_table_privilege({who}, c.oid, 'INSERT') END;"
)


def planned_copy(path: Path) -> PlannedCopy | None:
    """
    Args:
        path: What :meth:`PostgresManager._restore_input` handed the loader.

    Returns:
        The copy it is the first part of, or None for a dump loaded whole.
    """
    return _PLANS.get(str(path))


@contextmanager
def own_copy_input(
    manager: PostgresManager, database: str, backup_path: Path, **kwargs: Any
) -> Iterator[Path]:
    """
    Read a copy Noust took into the parts it is loaded in, before anything is dropped.

    Args:
        manager: The engine it is loaded into.
        database: The database.
        backup_path: The copy: plain, gzipped, or an archive.
        **kwargs: The restore's options: ``format`` overrides the one read from the file,
            ``create_owner`` is the owner a replaced database is recreated with.

    Yields:
        The first part, which :meth:`PostgresManager._load_backup` recognises.

    Raises:
        DatabaseBackupError: When the copy cannot be rendered or read, holds what only a superuser
            can create, or uses an extension the server does not offer.
    """
    if is_rehearsal():
        yield backup_path
        return
    staging = manager._ensure_private_directory(manager.BACKUP_DIR / ".staging", STAGING_DIR_MODE)
    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=staging)))
        text = backup_path
        if manager._dump_format(backup_path, kwargs.get("format")) != "plain":
            archive = stack.enter_context(manager._staged_backup(backup_path, "archive"))
            text = directory / "copy.sql"
            _render(manager, database, archive, text)
        facts = _owner_after_restore(manager, database, kwargs.get("create_owner"))
        borrowed = _principal_owner(manager, text) if facts.privileged else None
        facts = borrowed or facts
        plan = split_own_copy(text, directory, owner=None if facts.privileged else facts.name)
        _require_loadable(manager, database, backup_path, plan)
        if plan.lost_owners:
            whose = "who owned most of them" if borrowed else f"the owner of '{database}'"
            manager.logger.warning(
                f"The objects of {', '.join(plan.lost_owners)} in the copy are given to "
                f"{facts.name}, {whose}"
            )
        if plan.left_out:
            manager.logger.warning(
                "Privileges of the copy on what is not the database's own are not put back: "
                + " ".join(plan.left_out)
            )
        _PLANS[str(plan.head)] = PlannedCopy(plan, borrowed)
        try:
            yield plan.head
        finally:
            _PLANS.pop(str(plan.head), None)


def _render(manager: PostgresManager, database: str, archive: Path, destination: Path) -> None:
    """
    Write the SQL an archive holds, with pg_restore, which connects to nothing for it.

    Args:
        manager: The engine whose pg_restore reads it (inside its container for an instance).
        database: The database it is for, to name in an error.
        archive: The archive, uncompressed.
        destination: Where the SQL goes.

    Raises:
        DatabaseBackupError: When pg_restore cannot read it; its words are the output.
    """
    argv = ["pg_restore", "-f", "-"]
    user: str | None = manager.SUPERUSER
    if manager.instance is not None:
        argv, user = manager.instance.exec_argv(argv, user=user), None
    result = manager.runner.capture_to_file(
        argv, destination, stdin_path=archive, timeout=restore_timeout(archive), user=user
    )
    if not result.success:
        raise load_failure(database, result, "The archive may be truncated or in another format.")


def _principal_owner(manager: PostgresManager, text: Path) -> OwnerFacts | None:
    """
    Name the role a copy is loaded as in a database the superuser owns.

    Args:
        manager: The engine.
        text: The copy, as SQL.

    Returns:
        The role most of the copy's objects belonged to, when the server has it and it can do no
        more than an application's account; None to load the copy as the database's owner.
    """
    for role, _objects in copy_owners(text).most_common():
        if role in (manager.SUPERUSER, "pg_database_owner"):
            continue
        done, said = manager._execute_sql(role_query(role))
        facts = parse_owner(said) if done else None
        if facts is not None:
            return None if facts.privileged else facts
    return None


def _owner_after_restore(
    manager: PostgresManager, database: str, create_owner: str | None
) -> OwnerFacts:
    """
    Args:
        manager: The engine.
        database: The database.
        create_owner: The owner a replaced database is recreated with, if not its own.

    Returns:
        Who will own the database the copy is loaded into: a new one belongs to the superuser.
    """
    if create_owner or manager.database_exists(database):
        return manager._loader_owner(database, create_owner)
    return OwnerFacts(name=manager.SUPERUSER, privileged=True)


def _require_loadable(
    manager: PostgresManager, database: str, backup_path: Path, plan: OwnCopyText
) -> None:
    """
    Refuse a copy whose owner could not load it, while the database is still whole.

    Args:
        manager: The engine.
        database: The database.
        backup_path: The copy, to name in the command that loads it as the superuser.
        plan: The copy's parts.

    Raises:
        DatabaseBackupError: When it holds what only a superuser can create, or uses an
            extension the server does not offer.
    """
    if plan.superuser_only:
        command = (
            f"noust db restore {database} {backup_path} --engine {manager.ENGINE_NAME} "
            "--as-superuser"
        )
        raise DatabaseBackupError.from_text(
            say(
                "backups.copy_superuser_only",
                entries=", ".join(plan.superuser_only[:10]),
                command=command,
            )
        )
    if not plan.extensions:
        return
    done, said = manager._execute_sql("SELECT name FROM pg_catalog.pg_available_extensions;")
    if not done:
        raise DatabaseBackupError.from_text(
            say("backups.copy_statement_refused", database=database), output=said.strip()
        )
    offered = set(said.split())
    missing = [name for name, _ in plan.extensions if name not in offered]
    if missing:
        raise DatabaseBackupError.from_text(
            say(
                "backups.copy_extension_missing",
                names=", ".join(missing),
                database=database,
                engine=manager.ENGINE_NAME,
            ),
            output="\n".join(_extension_statements(manager, plan.extensions)),
        )


def _extension_statements(
    manager: PostgresManager, extensions: Sequence[tuple[str, str]]
) -> list[str]:
    """
    Args:
        manager: The engine, which quotes the names.
        extensions: Each extension and its schema.

    Returns:
        The statements that create them, written by Noust from the names alone.
    """
    quote = manager._escape_identifier
    return [
        f"CREATE EXTENSION IF NOT EXISTS {quote(name)} WITH SCHEMA {quote(schema)};"
        for name, schema in extensions
    ]


def load_own_copy(
    manager: PostgresManager, database: str, planned: PlannedCopy, timeout: int
) -> None:
    """
    Load a copy in its parts: the owner's by the loader, the rest by Noust as the superuser.

    Args:
        manager: The engine.
        database: The database, created and empty (or the one the copy is loaded over).
        planned: The copy's parts and whom they are loaded as.
        timeout: The deadline of each part.

    Raises:
        DatabaseBackupError: When a part fails; the error carries the server's own words.
    """
    borrowed = planned.borrowed
    lent = _lend_creation(manager, database, borrowed.name) if borrowed else []
    try:
        _load_parts(manager, database, planned.parts, borrowed, timeout)
    except DatabaseBackupError:
        if borrowed:
            _take_back(manager, database, lent, borrowed.name, quietly=True)
        raise
    if borrowed:
        _take_back(manager, database, lent, borrowed.name)
    result = manager._exec(
        manager._psql_argv(database, "-f", "-"),
        stdin_path=planned.parts.privileges,
        timeout=timeout,
        user=manager.SUPERUSER,
    )
    if not result.success:
        raise load_failure(database, result, "A privilege of the copy names what is not here.")


def _lend_creation(manager: PostgresManager, database: str, role: str) -> list[str]:
    """
    Let a role create in a database the superuser owns, for the load, what it may not yet.

    Args:
        manager: The engine.
        database: The database.
        role: The role the copy is loaded as.

    Returns:
        What was lent, to be taken back before the copy's own privileges are given.

    Raises:
        DatabaseBackupError: When the server does not say, or refuses.
    """
    who = manager._escape_literal(role)
    done, said = manager._execute_sql(
        f"SELECT pg_catalog.has_database_privilege({who}, pg_catalog.current_database(), "  # noqa: S608 - quoted literal, not interpolated data
        "'CREATE')::text || chr(31) || COALESCE((SELECT pg_catalog.has_schema_privilege("
        f"{who}, n.oid, 'CREATE')::text FROM pg_catalog.pg_namespace n "
        "WHERE n.nspname = 'public'), 'true');",
        database=database,
    )
    on_database, _, on_public = said.strip().partition("\x1f")
    if not done or {on_database, on_public} - {"true", "false"}:
        raise DatabaseBackupError.from_text(
            say("backups.copy_statement_refused", database=database), output=said.strip()
        )
    lent = [f"CREATE ON DATABASE {manager._escape_identifier(database)}"] * (on_database == "false")
    lent += ["CREATE ON SCHEMA public"] * (on_public == "false")
    target = manager._escape_identifier(role)
    if lent:
        _as_superuser(manager, database, [f"GRANT {grant} TO {target};" for grant in lent])
    return lent


def _load_parts(
    manager: PostgresManager,
    database: str,
    plan: OwnCopyText,
    borrowed: OwnerFacts | None,
    timeout: int,
) -> None:
    """
    Load the parts of a copy that are the owner's, and create its extensions between them.

    Args:
        manager: The engine.
        database: The database.
        plan: The copy's parts.
        borrowed: The role the copy is loaded as, or None for the database's owner.
        timeout: The deadline of each part.

    Raises:
        DatabaseBackupError: When a part fails; the error carries the server's own words.
    """
    with manager._restricted_login(database, owner=borrowed) as login:
        run_as_loader(manager, database, login, plan.head, "plain", (), timeout)
        if plan.rest is not None:
            facts = borrowed or manager._loader_owner(database)
            who = login.role if facts.privileged else facts.name
            _as_superuser(manager, database, _extension_statements(manager, plan.extensions))
            lent = _lend_configuration(manager, database, plan.extensions, who)
            try:
                run_as_loader(manager, database, login, plan.rest, "plain", (), timeout)
            except DatabaseBackupError:
                # The restore puts the database back from its safety copy; what is said is the load.
                _take_back(manager, database, lent, who, quietly=True)
                raise
            _take_back(manager, database, lent, who)


def _lend_configuration(
    manager: PostgresManager, database: str, extensions: Sequence[tuple[str, str]], who: str
) -> list[str]:
    """
    Let the loader write the configuration rows of the copy's extensions, which it does not own.

    Args:
        manager: The engine.
        database: The database.
        extensions: The copy's extensions.
        who: The role the loader's statements run as.

    Returns:
        What was lent (``INSERT ON TABLE public.spatial_ref_sys``), to be taken back as it was.

    Raises:
        DatabaseBackupError: When the server does not say which they are, or refuses.
    """
    names = ", ".join(manager._escape_literal(name) for name, _ in extensions)
    done, said = manager._execute_sql(
        _CONFIGURATION_SQL.format(names=names, who=manager._escape_literal(who)),
        database=database,
    )
    if not done:
        raise DatabaseBackupError.from_text(
            say("backups.copy_statement_refused", database=database), output=said.strip()
        )
    lent = []
    for row in said.splitlines():
        relation, _, sequence = row.strip().partition("\x1f")
        if relation:
            kind = "UPDATE ON SEQUENCE" if sequence == "true" else "INSERT ON TABLE"
            lent.append(f"{kind} {relation}")
    if lent:
        target = manager._escape_identifier(who)
        _as_superuser(manager, database, [f"GRANT {grant} TO {target};" for grant in lent])
    return lent


def _take_back(
    manager: PostgresManager, database: str, lent: Sequence[str], who: str, *, quietly: bool = False
) -> None:
    """
    Take back what :func:`_lend_configuration` or :func:`_lend_creation` lent.

    Args:
        manager: The engine.
        database: The database.
        lent: What was lent.
        who: The role it was lent to.
        quietly: Note a refusal in the log instead of raising it, when a failed load is what
            the restore reports.

    Raises:
        DatabaseBackupError: When the server refuses, unless ``quietly``.
    """
    if not lent:
        return
    target = manager._escape_identifier(who)
    try:
        _as_superuser(manager, database, [f"REVOKE {grant} FROM {target};" for grant in lent])
    except DatabaseBackupError as exc:
        if not quietly:
            raise
        manager.logger.warning(f"Could not take back what the load of '{database}' was lent: {exc}")


def _as_superuser(manager: PostgresManager, database: str, statements: Sequence[str]) -> None:
    """
    Run statements Noust wrote as the superuser, inside the database.

    Args:
        manager: The engine.
        database: The database.
        statements: The statements.

    Raises:
        DatabaseBackupError: When the server refuses one; its words are the output.
    """
    done, said = manager._execute_sql("\n".join(statements) + "\n", database=database)
    if not done:
        raise DatabaseBackupError.from_text(
            say("backups.copy_statement_refused", database=database),
            output=f"{said.strip()}\n\n" + "\n".join(statements),
        )


def run_as_loader(
    manager: PostgresManager,
    database: str,
    login: _LoaderLogin,
    path: Path,
    dump_format: str,
    ownerless: Sequence[str],
    timeout: int,
) -> None:
    """
    Load a dump, or a part of one, as the login made for the load.

    Args:
        manager: The engine.
        database: The database.
        login: The loader (:meth:`PostgresManager._restricted_login`).
        path: The dump, given to the client as its stdin.
        dump_format: ``plain`` for psql, else pg_restore.
        ownerless: ``--no-owner`` and ``--no-acl`` when the dump's owners are left out.
        timeout: The deadline.

    Raises:
        DatabaseBackupError: When the client fails; the error carries its own words.
    """
    if dump_format == "plain":
        argv = manager._psql_argv(database, *login.connection, "-f", "-")
    else:
        argv = ["pg_restore", "--no-password", *login.connection, *ownerless, "-d", database]
    result = manager._exec(
        argv, stdin_path=path, timeout=timeout, env=login.env, secrets=(login.password,)
    )
    if result.success:
        return
    said = (result.stderr or result.stdout).strip()
    if sign_in_failed(result):
        raise manager._loader_refused(database, login, said)
    failure = load_failure(database, result, "The dump may be truncated or in another format.")
    if asks_for_more_privilege(said):
        failure.details = f"{failure.details}\n\n{superuser_hint(database)}"
    raise failure
