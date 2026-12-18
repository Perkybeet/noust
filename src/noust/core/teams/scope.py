# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which teams a principal sees, and the SQL that says so.

A :class:`Scope` is what the data layer is asked with. It is built once per
request from who is asking (:func:`noust.web.permissions.principal.scope_of`),
never from anything the request says about itself, and it travels to the
store through :class:`~noust.core.teams.scoped.ScopedStore`: a query for
applications, databases, sites or backup schedules cannot be written without
one, so a route that forgot to ask "whose is this" cannot exist.

Who sees what:

- The master token, a central's fleet token and a token nobody owns act as the
  instance (:meth:`Scope.everything`): they see every team.
- ``admin``, ``security`` and ``auditor`` accounts see every team.
- A ``viewer`` or ``operator`` account sees the teams it belongs to, plus every
  team there is when it belongs to all of them (a server with one team behaves
  as 3.3 did until a second one exists).
- Any account may also be given a role on one project, or on one environment,
  of a team it does not belong to (I-03): it then sees that project's or
  environment's resources and nothing else of the team.

**Seeing every team is not being able to change the server.** A member of every team there is sees
everything, and what it may do to the machine is still only what its role on the server holds:
``instance_permissions`` says that, apart from ``sees_all``. Code that filters what is shown asks
``sees_all`` or ``restricted``; code that decides about the server itself (a package, a port of
somebody else's, every application's deploys) asks :meth:`Scope.holds_on_server`.

**What belongs to no team is the server's.** A database nobody recorded, a job that names no application,
a site of no project: a principal that sees every team sees them only when it holds a role on the
server (``server_rows``). A person of a team speaking through a central is the case: the central sees
every application of the server, the person does not see the server's own rows. ``restricted`` says
that something is hidden, a team or those rows.

The ambient scope (:func:`bind`, :func:`current_scope`) is how code that has no
request in hand - a helper two calls below a route - still asks with the
principal's scope. Outside a request (the CLI as root, a job, the monitor) it
is the instance's, which is the point: those are instance-level by definition.

A job works as the instance for somebody. What depends on who wanted it, such as where the source of
a new application may be fetched from, asks :func:`asked_by`: the scope of the request that queued
the job (:func:`as_asked` carries it), or the ambient one.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from noust.core.permission_catalog import ALL_PERMISSIONS


@dataclass(frozen=True)
class Scope:
    """
    The teams, projects and environments a principal may reach, and its role in each.

    Attributes:
        team_roles: Team id to the principal's role there. Empty for the
            instance's own principals.
        sees_all: Whether no team is filtered out: an instance principal, or
            a member of every team there is.
        account_id: The account behind the principal, when it is one.
        project_roles: Project id to the principal's role on that project alone
            (I-03). A project of a team the principal belongs to is not here
            unless it was given a role of its own.
        environment_roles: Environment id to the principal's role on that
            environment alone.
        parent_projects: Projects that hold an environment the principal was
            given but are not theirs: shown so the environment can be found,
            holding nothing else.
        instance_permissions: What the principal may do to the server as a whole, by its
            role on the server and never by one it has in a team. Nothing unless it is said:
            a scope built without it filters data as it should and changes nothing of the
            machine. Ask it through :meth:`holds_on_server`.
        server_rows: Whether what belongs to no team is shown to a principal that sees every team: the
            server's own jobs, a database nobody recorded, a site Noust never wrote. Only a principal
            that sees every team is told them, and only while this holds.
    """

    team_roles: Mapping[int, str] = field(default_factory=dict)
    sees_all: bool = False
    account_id: int | None = None
    project_roles: Mapping[int, str] = field(default_factory=dict)
    environment_roles: Mapping[int, str] = field(default_factory=dict)
    parent_projects: frozenset[int] = frozenset()
    instance_permissions: frozenset[str] = frozenset()
    server_rows: bool = True

    @classmethod
    def everything(cls) -> Scope:
        """
        Returns:
            The scope of the instance itself: nothing is filtered out, and it
            may do to the server whatever there is to do.
        """
        return cls(team_roles={}, sees_all=True, instance_permissions=ALL_PERMISSIONS)

    @classmethod
    def nothing(cls, account_id: int | None = None) -> Scope:
        """
        Returns:
            The scope of a principal that belongs to no team: it sees nothing.
        """
        return cls(team_roles={}, sees_all=False, account_id=account_id)

    @property
    def restricted(self) -> bool:
        """Whether something is hidden from this principal: a team's resources, or the server's own."""
        return not (self.sees_all and self.server_rows)

    def holds_on_server(self, permission: str) -> bool:
        """
        Whether the principal may do something to the server as a whole.

        Args:
            permission: What it needs, such as ``apps.manage``.

        Returns:
            True when its role on the server holds the permission and no team is
            hidden from it: what is about the whole server reaches the teams it
            does not see.
        """
        return self.sees_all and permission in self.instance_permissions

    @property
    def team_ids(self) -> frozenset[int] | None:
        """
        Returns:
            The teams it may see whole, or None when it may see all of them.
        """
        return None if self.sees_all else frozenset(self.team_roles)

    @property
    def project_ids(self) -> frozenset[int]:
        """
        Returns:
            The projects it was given on their own, beyond its teams.
        """
        return frozenset(self.project_roles)

    @property
    def environment_ids(self) -> frozenset[int]:
        """
        Returns:
            The environments it was given on their own, beyond its projects.
        """
        return frozenset(self.environment_roles)

    def sees_team(self, team_id: int | None) -> bool:
        """
        Args:
            team_id: A team, or None for a row that belongs to none yet.

        Returns:
            Whether the principal belongs to the team as a whole. A project or
            an environment given alone does not make its team visible: the
            team's members and settings stay the team's.
        """
        if self.sees_all:
            return True
        return team_id is not None and team_id in self.team_roles

    def sees_project(self, project_id: int, team_id: int | None) -> bool:
        """
        Args:
            project_id: A project.
            team_id: The team it belongs to.

        Returns:
            Whether the project is visible: its team's, one given alone, or
            the parent of an environment given alone.
        """
        return (
            self.sees_team(team_id)
            or project_id in self.project_roles
            or project_id in self.parent_projects
        )

    def sees_environment(self, environment_id: int, project_id: int, team_id: int | None) -> bool:
        """
        Args:
            environment_id: An environment.
            project_id: The project it belongs to.
            team_id: That project's team.

        Returns:
            Whether the environment is visible: through its team, its project,
            or given alone.
        """
        return (
            self.sees_team(team_id)
            or project_id in self.project_roles
            or environment_id in self.environment_roles
        )

    def sees_placement(
        self, team_id: int | None, project_id: int | None, environment_id: int | None
    ) -> bool:
        """
        The test :func:`visible_clause` makes in SQL, for a row already read.

        Args:
            team_id: The team of the row's project.
            project_id: The row's project.
            environment_id: The row's environment.

        Returns:
            Whether a resource there is visible: through its team, through its
            project given alone, or through its environment given alone. A
            project that only holds an environment given alone does not make
            the rest of it visible.
        """
        if self.sees_all:
            return True
        if team_id is not None and team_id in self.team_roles:
            return True
        if project_id is not None and project_id in self.project_roles:
            return True
        return environment_id is not None and environment_id in self.environment_roles

    def role_in(self, team_id: int | None) -> str | None:
        """
        Args:
            team_id: A team.

        Returns:
            The principal's role in it, or None when it has none.
        """
        return None if team_id is None else self.team_roles.get(team_id)

    @property
    def has_narrow_grants(self) -> bool:
        """Whether some access is held on a project or an environment alone."""
        return bool(self.project_roles or self.environment_roles)


def _env_column(column: str) -> str:
    """
    Args:
        column: A project column, such as ``project_id`` or ``a.project_id``.

    Returns:
        The environment column of the same table.
    """
    if column.endswith("project_id"):
        return column[: -len("project_id")] + "environment_id"
    raise ValueError(f"{column!r} is not a project column")  # a typo in the code


def visible_clause(scope: Scope, column: str = "project_id") -> tuple[str, list[int]]:
    """
    The SQL condition that keeps only the rows a scope sees.

    The one place the filter is spelled: every scoped query of the store uses
    it, so a change to what "visible" means is a change here. A row is visible
    through its team, through its project given alone, or through its
    environment given alone.

    Args:
        scope: Whom the query is for.
        column: The column holding the row's project id; the environment column
            of the same table is derived from it.

    Returns:
        ``(condition, parameters)``, to be joined with ``AND``. ``1 = 1`` when
        nothing is filtered out, the rows of some project when only the server's
        own are, and ``0 = 1`` for a principal that reaches nothing (and so a row
        with no project is never visible to it).
    """
    ids = scope.team_ids
    if ids is None:
        # A row of no project is no team's: the server's.
        return ("1 = 1", []) if scope.server_rows else (f"{column} IS NOT NULL", [])
    parts: list[str] = []
    params: list[int] = []
    # The column is code and the marks are question marks: nothing typed is spliced in.
    if ids:
        ordered = sorted(ids)
        marks = ", ".join("?" for _ in ordered)
        parts.append(f"{column} IN (SELECT id FROM projects WHERE team_id IN ({marks}))")  # noqa: S608
        params.extend(ordered)
    if scope.project_roles:
        ordered = sorted(scope.project_roles)
        marks = ", ".join("?" for _ in ordered)
        parts.append(f"{column} IN ({marks})")
        params.extend(ordered)
    if scope.environment_roles:
        ordered = sorted(scope.environment_roles)
        marks = ", ".join("?" for _ in ordered)
        parts.append(f"{_env_column(column)} IN ({marks})")
        params.extend(ordered)
    if not parts:
        return "0 = 1", []
    return (parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"), params


_current: ContextVar[Scope | None] = ContextVar("noust_scope", default=None)


def current_scope() -> Scope:
    """
    Returns:
        The scope of the request being served, or the instance's outside one.
    """
    return _current.get() or Scope.everything()


@contextmanager
def bind(scope: Scope) -> Iterator[Scope]:
    """
    Make a scope the ambient one for a block.

    Args:
        scope: The scope of whoever is being served.

    Yields:
        The scope.
    """
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)


def bind_for_request(scope: Scope) -> None:
    """
    Make a scope the ambient one for the rest of the request.

    A dependency cannot wrap the handler in a ``with``; it sets the scope and
    the request's task, which owns the context, drops it when the response is
    done.

    Args:
        scope: The scope of whoever is being served.
    """
    _current.set(scope)


_asker: ContextVar[Scope | None] = ContextVar("noust_asker", default=None)


def asked_by() -> Scope:
    """
    Returns:
        The scope of whoever wanted what is being done: in a job, that of the request that queued
        it; anywhere else, the ambient one. Never what filters data: :func:`current_scope` is.
    """
    return _asker.get() or current_scope()


def as_asked(function: Callable[..., Any]) -> Callable[..., Any]:
    """
    Make a function that will run later remember who wanted it.

    Args:
        function: What a job will run, on a thread with no request.

    Returns:
        The function, with :func:`asked_by` answering the scope of now while it runs; the same
        function when nobody but the instance is asking.
    """
    scope = asked_by()
    if scope == Scope.everything():
        return function

    @functools.wraps(function)
    def asked(*args: Any, **kwargs: Any) -> Any:
        token = _asker.set(scope)
        try:
            return function(*args, **kwargs)
        finally:
            _asker.reset(token)

    return asked
