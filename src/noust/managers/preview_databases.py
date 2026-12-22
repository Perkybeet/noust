# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The database a preview gets of its own: what is asked for, what was made, and dropping it.

A preview's database is dropped with the preview, so what is written down for that is what was made and
nothing else. A name asked for and refused is somebody else's database.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Any

from noust.core.exceptions import NoustError
from noust.core.preview_store import DATA_CLONE, DATA_SHARED, PreviewStore
from noust.core.secrets import SecretStore
from noust.core.store import App, Database, get_store
from noust.deployers.helpers.databases import is_account_of
from noust.managers import preview_env
from noust.managers.database.instances import engine_of
from noust.managers.database.linking import EXTRA_VARIABLES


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
        extras = PreviewStore()
        origin = extras.origin(domain)
        # The engine as it is addressed, with the instance: the same name on the host's engine is
        # another database.
        entry = f"{made.engine}/{made.database}"
        if made.created_database and entry not in origin.databases:
            extras.save_origin(replace(origin, databases=(*origin.databases, entry)))

    return keep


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
        The database as the deploy job takes it, which records it for the preview once it is made, and
        the variables that connect to it; ``(None, ())`` when the preview has none of its own.
    """
    wish = None if data_mode == DATA_SHARED else preview_env.database_wish(parent, sequence)
    if wish is None:
        return None, ()
    database: dict[str, Any] = {
        "engine": wish.engine,
        "name": wish.name,
        "env_var": wish.env_var,
        "extra_vars": wish.extra_vars,
        "instance": wish.instance,
        "on_made": _keeper(domain),
    }
    if data_mode == DATA_CLONE and wish.source:
        # The preview's own database starts as a copy of the application's.
        database["seed"] = {
            "engine": f"{wish.engine}@{wish.instance}" if wish.instance else wish.engine,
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
