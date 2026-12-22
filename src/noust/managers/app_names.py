# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which names an application may ask something for: a DNS record, a place in its certificate.

The names it answers on are its own, and so is what is under them while nobody else has it. The name
recorded nearest above decides: with ``shop.example.com`` of one application and
``api.shop.example.com`` of another, ``v2.api.shop.example.com`` is the second one's. A wildcard is an
application's only when no name of another falls under it.

Who runs the server may use any name; that is asked of the caller's role on it and never of a team's.
A team gives a name only when what has it, or the nearest name above it, is the same team's
(:func:`require_name_for`): an application, an alias and a site are judged before anything is recorded
or published for them.

What an application has on the server is named after its domain with the dots as dashes, so two domains
can give one name (``shop.example.com`` and ``shop-example.com``). A new application called like
another is refused to everybody (:func:`require_new_app`): its files, its unit, its secrets and its
source would be the other's.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from noust.core.config import Config
from noust.core.exceptions import DomainConflictError
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.server_text import say
from noust.core.store import NoustStore, get_store
from noust.core.teams import Scope, ScopedStore, asked_by, current_scope
from noust.core.utils import domain_to_app_name
from noust.validators.names import validate_new_app

_WILDCARD = "*."


def holder_of(store: NoustStore, name: str) -> str | None:
    """
    Args:
        store: The store.
        name: A name, exactly as it would be recorded.

    Returns:
        The application that has it, the name itself for a site of no application, or None.
    """
    owner = store.domain_owner(name)
    if owner is not None:
        return owner[0]
    site = store.get_site(name)
    if site is None:
        return None
    app = store.get_app_by_id(site.app_id) if site.app_id is not None else None
    return app.domain if app is not None else site.domain


def _names_on_server(store: NoustStore, *, but: str) -> set[str]:
    """
    Args:
        store: The store.
        but: The domain whose own names are left out.

    Returns:
        What the applications there are called on the server: the name each one's domain gives, the
        folder it has among the applications (one from before 0.14.1 keeps a prefix there) and its
        units, those of its processes and workspaces included.
    """
    folder = Config().apps_directory
    others = [app for app in store.list_apps() if app.domain != but]
    names = {domain_to_app_name(app.domain) for app in others}
    names |= {
        Path(app.app_path).name
        for app in others
        if app.app_path and Path(app.app_path).parent == folder
    }
    ids = {app.id for app in others}
    names |= {
        service.name.removesuffix(".service")
        for service in store.list_services()
        if service.app_id in ids
    }
    return names


def require_new_app(domain: str, *, store: NoustStore | None = None) -> str:
    """
    Judge what a new application would be called on the server, before anything is written for it.

    Asked by every way an application arrives. Who asks does not matter: under another application's
    name an administrator would break it just the same.

    Args:
        domain: The domain it is created on.
        store: The store; the process-wide one by default.

    Returns:
        The application's name.

    Raises:
        ValidationError: Its unit would be one of Noust's or of the system's.
        DomainConflictError: 409 ``names.same_on_server`` when another application is called that.
    """
    name = validate_new_app(domain)
    if name in _names_on_server(store or get_store(), but=domain):
        raise DomainConflictError.from_text(say("names.same_on_server", domain=domain, name=name))
    return name


def _recorded_under(store: NoustStore, base: str) -> set[str]:
    """
    Args:
        store: The store.
        base: A name.

    Returns:
        Who has the names recorded under it.
    """
    names = {site.domain for site in store.list_sites()}
    for app in store.list_apps():
        names |= {app.domain, *(record.domain for record in store.list_domains(app.domain))}
    holders = {holder_of(store, name) for name in names if name.endswith(f".{base}")}
    return {holder for holder in holders if holder is not None}


def is_name_of(store: NoustStore, app_domain: str, name: str) -> bool:
    """
    Whether a name is an application's: one it answers on, or a free one under them.

    Args:
        store: The store.
        app_domain: The application's primary domain, or that of a site of no application.
        name: The name, in lower case; a wildcard is ``*.name``.

    Returns:
        True when the nearest recorded name is the application's.
    """
    labels = name.removeprefix(_WILDCARD).split(".")
    if name.startswith(_WILDCARD) and _recorded_under(store, ".".join(labels)) - {app_domain}:
        return False
    holder = holder_of(store, name)
    for start in range(len(labels) - 1):
        if holder is not None:
            break
        base = ".".join(labels[start:])
        above = ".".join(labels[start + 1 :])
        holder = holder_of(store, base) or holder_of(store, f"{_WILDCARD}{above}")
    return holder == app_domain


def require_names_of(
    app_domain: str,
    names: Iterable[str],
    permission: str,
    *,
    field: str,
    store: NoustStore | None = None,
) -> None:
    """
    Refuse a name that is not the application's, unless the caller runs the server.

    Args:
        app_domain: The application's primary domain.
        names: The names asked for.
        permission: What using any name at all needs, held by the caller's role on the server.
        field: The request field the error names.
        store: The store; the process-wide one by default.

    Raises:
        NoustPermissionError: 403 for the first name that is somebody else's or nobody's.
    """
    if current_scope().holds_on_server(permission):
        return
    target = store or get_store()
    for name in names:
        if not is_name_of(target, app_domain, name.strip().lower().rstrip(".")):
            raise NoustPermissionError.from_text(
                say("scope.name_not_of_app", name=name, domain=app_domain), field=field
            )


def _holders(store: NoustStore, name: str) -> set[str]:
    """
    Args:
        store: The store.
        name: A name, in lower case; a wildcard is ``*.name``.

    Returns:
        Who has it: the holder of the nearest name recorded at it or above it, and for a wildcard
        whoever has a name under it.
    """
    labels = name.removeprefix(_WILDCARD).split(".")
    holders = _recorded_under(store, ".".join(labels)) if name.startswith(_WILDCARD) else set()
    holder = holder_of(store, name)
    for start in range(len(labels) - 1):
        if holder is not None:
            break
        base = ".".join(labels[start:])
        above = ".".join(labels[start + 1 :])
        holder = holder_of(store, base) or holder_of(store, f"{_WILDCARD}{above}")
    return holders | ({holder} if holder is not None else set())


def is_free_for(store: NoustStore, name: str, team_id: int | None) -> bool:
    """
    Whether a team may give a name: nobody has it or anything above it, or what has it is the team's.

    Args:
        store: The store.
        name: The name, in lower case; a wildcard is ``*.name``.
        team_id: The team the name would be given in, or None for one that is no team's.

    Returns:
        True when every holder of the name is an application or a site of that team.
    """
    scoped = ScopedStore(Scope.everything(), store)
    for holder in _holders(store, name):
        placed = scoped.placement_of_domain(holder)
        if placed is None or placed.team_id != team_id:
            return False
    return True


def require_name_for(
    name: str,
    team_id: int | None,
    permission: str,
    *,
    scope: Scope | None = None,
    store: NoustStore | None = None,
) -> None:
    """
    Refuse a name another team's application has, or hangs under, unless the asker runs the server.

    Asked before anything is recorded or published for the name: an application, an alias, a site. The
    refusal does not say whose the name is.

    Args:
        name: The name asked for.
        team_id: The team it would be given in.
        permission: What giving any name needs, held by the asker's role on the server.
        scope: Who asks; whoever wanted what is being done by default (:func:`asked_by`), so a job
            judges the name for the person who queued it.
        store: The store; the process-wide one by default.

    Raises:
        DomainConflictError: 409 ``names.unavailable``.
    """
    if (scope or asked_by()).holds_on_server(permission):
        return
    normal = name.strip().lower().rstrip(".")
    if not is_free_for(store or get_store(), normal, team_id):
        raise DomainConflictError.from_text(say("names.unavailable", name=normal))


def require_on_server(permission: str, *, field: str | None = None) -> None:
    """
    Refuse what is about the whole server to a caller whose role on it does not hold it.

    Args:
        permission: What it needs.
        field: The request field the error names.

    Raises:
        NoustPermissionError: 403 when it is held in a team only, or not at all.
    """
    if not current_scope().holds_on_server(permission):
        raise NoustPermissionError.from_text(
            say("scope.server_role", permission=permission), field=field
        )


def team_of(name: str, store: NoustStore | None = None) -> int | None:
    """
    Args:
        name: An application's domain, one of its aliases, or a site's.
        store: The store; the process-wide one by default.

    Returns:
        The team that has it, or None when nobody does or what has it is no team's.
    """
    placed = ScopedStore(Scope.everything(), store or get_store()).placement_of_domain(name)
    return placed.team_id if placed is not None else None
