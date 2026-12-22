# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The database a preview gets of its own: what is asked for, what was made, and dropping it.

A preview's database is dropped with the preview, so what is written down for that is what was made and
nothing else. A name asked for and refused is somebody else's database.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Any

from noust.core.exceptions import NoustError
from noust.core.preview_store import DATA_CLONE, DATA_SHARED, PreviewStore
from noust.core.secrets import SecretStore
from noust.core.store import App, Database, get_store
from noust.core.teams.repository import TeamStore
from noust.deployers.helpers.databases import account_name, is_account_of, remember_team
from noust.managers import preview_env
from noust.managers.database.instances import engine_of
from noust.managers.database.linking import EXTRA_VARIABLES
from noust.managers.database.records import DatabaseRecords

_log = logging.getLogger(__name__)


def _keep(domain: str, entry: str) -> None:
    """
    Write down that a database was made for a preview, which is what drops it with the preview.

    Args:
        domain: The preview's domain.
        entry: ``engine/name``.
    """
    extras = PreviewStore()
    origin = extras.origin(domain)
    if entry not in origin.databases:
        extras.save_origin(replace(origin, databases=(*origin.databases, entry)))


def _keeper(domain: str) -> Callable[[Any], None]:
    """
    Args:
        domain: The preview's domain.

    Returns:
        What records a database once it exists, given what
        :meth:`~noust.managers.database.service.DatabaseService.prepare_for_new_app` answered. One
        that was there already was not made for this attempt, and is not added: an earlier attempt of
        the same preview wrote down what it made.
    """

    def keep(made: Any) -> None:
        # The engine as it is addressed, with the instance: the same name on the host's engine is
        # another database.
        if made.created_database:
            _keep(domain, f"{made.engine}/{made.database}")

    return keep


def note_made(domain: str, database: dict[str, Any] | None) -> None:
    """
    Write down the database an attempt recorded for a preview before it failed to finish making it.

    Args:
        domain: The preview's domain.
        database: What :func:`wanted` asked for; None for none. One that was recorded before the
            attempt was not made by it.
    """
    if database is None or database["recorded"]:
        return
    secrets = SecretStore()
    for row in _recorded(_key(database["engine"], database["instance"]), database["name"]):
        if is_account_of(secrets, row.engine, row.username, domain):
            _keep(domain, f"{row.engine}/{row.name}")


def _key(engine: str, instance: str | None) -> str:
    """Name an engine as it is addressed: with the instance, when it is not the host's."""
    return f"{engine}@{instance}" if instance else engine


def _hand_over(domain: str, parent: App, engine: str) -> None:
    """
    Put what earlier attempts of a preview made where its application is now.

    An attempt that failed leaves the preview's database and its account, and they are the next
    attempt's. Before 4.4.2 one a webhook asked for went to the default team, and an application
    moves between teams. An account that opens nothing any more (the preview was removed, and its
    database with it) is dropped, and the attempt makes another.

    Args:
        domain: The preview's domain, which no application has yet.
        parent: The application previewed.
        engine: The engine the preview's database is to be made on, as it is addressed.
    """
    store = get_store()
    if parent.project_id is None or parent.environment_id is None or store.get_app(domain):
        return
    secrets = SecretStore()
    for entry in PreviewStore().origin(domain).databases:
        made_on, _, name = entry.partition("/")
        for row in _recorded(made_on, name):
            # Named by the preview and opened with its account: nobody else's, whatever it is called.
            if is_account_of(secrets, row.engine, row.username, domain) and TeamStore(
                store
            ).move_unused_database(row.name, row.engine, parent.project_id, parent.environment_id):
                remember_team(store, secrets, row.engine, row.name)
    user = account_name(domain, engine)
    if not is_account_of(secrets, engine, user, domain):
        return
    records = DatabaseRecords(store)
    opens = {a.db_name for a in records.accounts(engine) if a.username == user}
    if records.links(engine=engine, username=user) or any(
        row.username == user or row.name in opens for row in store.list_databases(engine=engine)
    ):
        return
    from noust.managers.database.service import DatabaseService

    try:
        DatabaseService().drop_user(engine, user)
    except NoustError as exc:
        # The engine knows better what it opens; whether the preview may have it is asked next.
        _log.info("The account %s of %s was not dropped: %s", user, domain, exc.message)


def wanted(
    parent: App, sequence: int, data_mode: str, domain: str
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """
    Say which database the deployment of a preview is to make.

    Args:
        parent: The application previewed.
        sequence: A number that tells this preview's database from another's.
        data_mode: What the application's settings give its previews.
        domain: The preview's domain.

    Returns:
        The database as the deploy job takes it, which records it for the preview once it is made
        (:func:`note_made` does when the job fails halfway), and the variables that connect to it;
        ``(None, ())`` when the preview has none of its own.
    """
    wish = None if data_mode == DATA_SHARED else preview_env.database_wish(parent, sequence)
    if wish is None:
        return None, ()
    engine = _key(wish.engine, wish.instance)
    _hand_over(domain, parent, engine)
    database: dict[str, Any] = {
        "engine": wish.engine,
        "name": wish.name,
        "env_var": wish.env_var,
        "extra_vars": wish.extra_vars,
        "instance": wish.instance,
        "on_made": _keeper(domain),
        "recorded": bool(_recorded(engine, wish.name)),
    }
    if data_mode == DATA_CLONE and wish.source:
        # The preview's own database starts as a copy of the application's.
        database["seed"] = {
            "engine": engine,
            "database": wish.source,
        }
    return database, (wish.env_var, *(EXTRA_VARIABLES if wish.extra_vars else ()))


def _recorded(engine: str, name: str) -> list[Database]:
    """
    Args:
        engine: The engine as the preview recorded it. Before 4.4.2 it did not say the instance.
        name: The database.

    Returns:
        The databases that may be the one meant.
    """
    return [
        row
        for row in get_store().list_databases()
        if row.name == name
        and (row.engine == engine or ("@" not in engine and engine_of(row.engine) == engine))
    ]


def drop(domain: str, databases: Collection[str]) -> tuple[str, ...]:
    """
    Drop the databases that were made for a preview.

    Args:
        domain: The preview's domain.
        databases: ``engine/name`` of each.

    Returns:
        What could not be dropped, as warnings; the rest were. One whose account was not made for the
        preview is left alone: the record of an older version may name what was refused to it.
    """
    if not databases:
        return ()
    from noust.managers.database.service import DatabaseService

    service = DatabaseService()
    secrets = SecretStore()
    warnings: list[str] = []
    for entry in databases:
        engine, _, name = entry.partition("/")
        rows = _recorded(engine, name)
        own = [row for row in rows if is_account_of(secrets, row.engine, row.username, domain)]
        if rows and not own:
            warnings.append(f"The database {entry} was not made for {domain}, so it was left alone")
        for row in own:
            try:
                service.drop(row.engine, name, force=True, keep_backup=False, unlink=True)
            except NoustError as exc:
                warnings.append(
                    f"The database {entry} of the preview was not dropped: {exc.message}"
                )
    return tuple(warnings)
