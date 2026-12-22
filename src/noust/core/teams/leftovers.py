# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whose is what an application left on the server under its name, once the application is gone.

A domain is free again when its application is deleted, and what is kept (a database's account, the
volumes of a stack) keeps the name it had. The next application on the domain gets the same names, and
only one of the team that left them may have what is behind them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from noust.core.permission_catalog import Permission
from noust.core.teams.ownership import is_unattended, new_row_owner
from noust.core.teams.scope import Scope, asked_by

if TYPE_CHECKING:
    from noust.core.store import App, NoustStore


def _runs_the_server() -> bool:
    """Whether what is being done was asked for by who runs the server, the command line included."""
    return asked_by().holds_on_server(Permission.APPS_MANAGE)


def team_of_project(store: NoustStore, project_id: int | None) -> int | None:
    """
    Args:
        store: The store.
        project_id: A project's id, or None.

    Returns:
        Its team, or None for none.
    """
    from noust.core.teams.scoped import ScopedStore

    return ScopedStore(Scope.everything(), store).team_of_project(project_id)


def team_of_app(store: NoustStore, app: App | None) -> int | None:
    """
    Say which team an application is of, or would be.

    Args:
        store: The store.
        app: The application, or None while it has no row.

    Returns:
        The team of its project, else the one its row will go to: that of the project it was asked
        for, or the default (:func:`noust.core.teams.ownership.new_row_owner`).
    """
    if app is not None:
        return team_of_project(store, app.project_id)
    with store._transaction() as cursor:
        project_id, _environment_id = new_row_owner(cursor)
    return team_of_project(store, project_id)


def may_have(store: NoustStore, app: App | None, left_by: int | None) -> bool:
    """
    Whether an application may have what an earlier one of its name left.

    Args:
        store: The store.
        app: The application, or None while it has no row.
        left_by: The team that left it, or None when nothing says.

    Returns:
        True for the same team, and for a new application that who runs the server makes, wherever
        they put it: theirs to give. A preview is made as the instance and by nobody, and has only
        what its team left. What nobody can say the team of is only for who runs the server to give.
    """
    given = left_by is None or (app is None and not is_unattended())
    if given and _runs_the_server():
        return True
    return left_by is not None and team_of_app(store, app) == left_by


def name_seen(store: NoustStore, domain: str | None) -> str | None:
    """
    Name an application to whoever asked for what is being done.

    Args:
        store: The store.
        domain: The application something belongs to, which may be gone.

    Returns:
        The domain, or None when they do not see that application.
    """
    from noust.core.teams.scoped import ScopedStore

    scope = asked_by()
    if not domain or scope.sees_all:
        return domain
    return domain if ScopedStore(scope, store).get_app(domain) is not None else None
