# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Who chose where an application's code comes from: somebody of a team, or who administers the server.

Noust fetches a source as the server: from inside its network, and with what the server signs in to a
code host with. Both belong to who administers it. What a team's person names is fetched from where
anybody could, and what that person chose stays so when nobody is asking any more: an update started by
a push, by a schedule or by the administrator fetches the same source, whose name may lead somewhere
else by then. So the choice is recorded with the application (``app_team_sources``), where the store
writes the application itself, whatever asked for it.

A source is the administrator's when whoever sets it holds ``apps.manage`` on the server, and also
when it is the repository of an application that person sees and whose source is the administrator's:
giving a team an application is giving it its repository. A preview is as the application it previews.
Everything deployed before this was recorded has no row, and is the administrator's.

:mod:`noust.managers.source_reach` is what decides with it where a fetch may go.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from noust.core.permission_catalog import Permission
from noust.core.repositories import repository_key, repository_port
from noust.core.teams.scope import Scope, asked_by, visible_clause
from noust.core.timeutil import utc_now_iso

if TYPE_CHECKING:
    from noust.core.store import App, NoustStore

__all__ = [
    "changing",
    "chosen_by_team",
    "given",
    "holds_server",
    "only_of_teams",
    "restore",
    "same_address",
    "settle",
    "vouch",
]

_OF_THE_SERVER = "NOT EXISTS (SELECT 1 FROM app_team_sources t WHERE t.app_id = apps.id)"


def holds_server(scope: Scope | None = None) -> bool:
    """
    Args:
        scope: Whom it is asked of; whoever wanted what is being done when omitted.

    Returns:
        Whether they decide where any application of this server is deployed from.
    """
    return (scope or asked_by()).holds_on_server(Permission.APPS_MANAGE)


def same_address(one: str | None, other: str | None) -> bool:
    """
    Args:
        one: A source.
        other: Another.

    Returns:
        Whether both name the same repository on the same server, however they are spelled.
    """
    if not one or not other:
        return False
    key = repository_key(one)
    if key is None:
        return one.strip() == other.strip()
    return key == repository_key(other) and repository_port(one) == repository_port(other)


def _given(cursor: sqlite3.Cursor, source: str, scope: Scope, *, but: int | None = None) -> bool:
    clause, params = visible_clause(scope)
    cursor.execute(
        f"SELECT id, source FROM apps WHERE {_OF_THE_SERVER} AND {clause}",  # noqa: S608 - fixed text
        params,
    )
    return any(same_address(row[1], source) for row in cursor.fetchall() if row[0] != but)


def given(store: NoustStore, source: str, scope: Scope | None = None) -> bool:
    """
    Args:
        store: The store.
        source: A source.
        scope: Whom it is asked of; whoever wanted what is being done when omitted.

    Returns:
        Whether an application they see is deployed from it, by the administrator's choice.
    """
    with store._transaction() as cursor:
        return _given(cursor, source, scope or asked_by())


def chosen_by_team(store: NoustStore, app: App | None) -> bool:
    """
    Args:
        store: The store.
        app: An application.

    Returns:
        Whether its source was chosen by somebody of a team.
    """
    if app is None or app.id is None:
        return False
    with store._transaction() as cursor:
        return _marked(cursor, app.id)


def only_of_teams(store: NoustStore, source: str) -> bool:
    """
    Args:
        store: The store.
        source: A source.

    Returns:
        Whether there are applications deployed from it and all of them by a team's choice, for what
        acts on a repository with no application in hand.
    """
    with store._transaction() as cursor:
        cursor.execute(f"SELECT source, {_OF_THE_SERVER} FROM apps")  # noqa: S608 - fixed text
        found = [bool(row[1]) for row in cursor.fetchall() if same_address(row[0], source)]
    return bool(found) and not any(found)


def _marked(cursor: sqlite3.Cursor, app_id: int) -> bool:
    cursor.execute("SELECT 1 FROM app_team_sources WHERE app_id = ?", (app_id,))
    return cursor.fetchone() is not None


def settle(cursor: sqlite3.Cursor, app: App) -> None:
    """
    Record whose choice an application's source is, inside the transaction that writes it.

    Args:
        cursor: The store's.
        app: The application, with its id.
    """
    asker = asked_by()
    if app.preview_parent:
        cursor.execute(
            "SELECT 1 FROM app_team_sources t JOIN apps a ON a.id = t.app_id WHERE a.domain = ?",
            (app.preview_parent,),
        )
        of_team = cursor.fetchone() is not None
    else:
        of_team = not holds_server(asker) and not _given(cursor, app.source, asker, but=app.id)
    if of_team:
        cursor.execute(
            "INSERT OR REPLACE INTO app_team_sources (app_id, chosen_by, chosen_at) "
            "VALUES (?, ?, ?)",
            (app.id, asker.account_id, utc_now_iso()),
        )
    else:
        cursor.execute("DELETE FROM app_team_sources WHERE app_id = ?", (app.id,))


def changing(cursor: sqlite3.Cursor, app: App) -> None:
    """
    The same for an application about to be written again, when that changes its source.

    A source that is not a repository (a push repository of this server, an upload) keeps what was
    recorded, so that going back to the repository it had finds it as it was.

    Args:
        cursor: The store's, before the row is written.
        app: The application as it will be.
    """
    cursor.execute("SELECT source FROM apps WHERE id = ?", (app.id,))
    row = cursor.fetchone()
    if row is None or same_address(row[0], app.source) or repository_key(app.source) is None:
        return
    settle(cursor, app)


def restore(store: NoustStore, app: App, *, of_team: bool) -> None:
    """
    Put back whose choice a source was, with the source itself.

    Args:
        store: The store.
        app: The application.
        of_team: What :func:`chosen_by_team` said when the source was set aside.
    """
    if not of_team:
        vouch(store, app)


def vouch(store: NoustStore, app: App) -> None:
    """
    Record that an application's source is the administrator's choice.

    Args:
        store: The store.
        app: The application.
    """
    with store._transaction() as cursor:
        cursor.execute("DELETE FROM app_team_sources WHERE app_id = ?", (app.id,))
