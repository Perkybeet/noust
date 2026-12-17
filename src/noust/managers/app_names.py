# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which names an application may ask something for: a DNS record, a place in its certificate.

The names it answers on are its own, and so is what is under them while nobody else has it. The name
recorded nearest above decides: with ``shop.example.com`` of one application and
``api.shop.example.com`` of another, ``v2.api.shop.example.com`` is the second one's. A wildcard is an
application's only when no name of another falls under it.

Who runs the server may use any name; that is asked of the caller's role on it and never of a team's.
"""

from __future__ import annotations

from collections.abc import Iterable

from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.server_text import say
from noust.core.store import NoustStore, get_store
from noust.core.teams import current_scope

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
