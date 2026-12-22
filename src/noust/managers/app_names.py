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
source would be the other's. So is a site (:func:`require_new_site`), and so is a unit an application
asks for beside its own (:func:`require_new_unit`): the process ``com-worker`` of ``shop.example`` would
be the process ``worker`` of ``shop.example.com``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from noust.core import applock, legacy_names
from noust.core.app_process_store import REPLICA, names_by_app, unit_base
from noust.core.applock import AppBusyError, app_lock, is_held_here
from noust.core.config import Config
from noust.core.exceptions import DomainConflictError, NoustError
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.fs import is_rehearsal
from noust.core.native_adoption_store import adopted_units
from noust.core.server_text import say
from noust.core.store import DomainKind, NoustStore, Service, get_store
from noust.core.teams import Scope, ScopedStore, asked_by, current_scope
from noust.core.utils import domain_to_app_name
from noust.validators.names import validate_new_app, validate_new_unit

_WILDCARD = "*."

_logger = logging.getLogger(__name__)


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


def units_on_server(store: NoustStore) -> dict[str, set[str]]:
    """
    Name the units the applications there are have or may ask for, with whose each one is.

    A unit and a template of one name (``shop.service``, ``shop@.service``) count as the same one: an
    application goes from the first to the second and back with its zero-downtime mode.

    Args:
        store: The store.

    Returns:
        The names, without ``@`` or ``.service``, and the domains of the applications that have each:
        what its domain gives, the folder it has among the applications (one from before 0.14.1 keeps a
        prefix there), the copies of its web process, its processes, its workspaces and the unit it was
        adopted with. One name has two applications only on a server that had them before this was
        asked.
    """
    folder = Config().apps_directory
    apps = list(store.list_apps())
    by_id = {app.id: app.domain for app in apps}
    units: dict[str, set[str]] = defaultdict(set)
    for app in apps:
        name = domain_to_app_name(app.domain)
        units[name].add(app.domain)
        units[unit_base(name, REPLICA)].add(app.domain)
        if app.app_path and Path(app.app_path).parent == folder:
            units[Path(app.app_path).name].add(app.domain)
    for service in store.list_services():
        if service.app_id in by_id:
            units[service.name.removesuffix(".service")].add(by_id[service.app_id])
    for unit, name in adopted_units(store).items():
        units[unit] |= {app.domain for app in apps if domain_to_app_name(app.domain) == name}
    for unit in [unit for unit in units if _current(unit) != unit]:
        # The unit of an application whose domain begins like the units of before 0.14.1 is written
        # without the prefix, unless another application has that name.
        if _current(unit) not in units:
            units[_current(unit)] |= units[unit]
    for domain, process in names_by_app(store=store):
        units[unit_base(domain_to_app_name(domain), process)].add(domain)
    return dict(units)


def _current(unit: str) -> str:
    """
    Args:
        unit: The name of a unit.

    Returns:
        The name without the prefix units had before 0.14.1.
    """
    return unit.removeprefix(legacy_names.UNIT_PREFIX) or unit


def prefixed_is_anothers(store: NoustStore, unit: str) -> bool:
    """
    Tell a unit with the prefix of before 0.14.1 from the one another application has without it.

    Args:
        store: The store.
        unit: The name of a unit, without the prefix.

    Returns:
        Whether the two names are units of different applications: ``<prefix>shop-example.com`` is a
        domain, and its unit is not the one ``shop.example.com`` had in its day.
    """
    units = units_on_server(store)
    base = unit.partition("@")[0]
    with_it, without = units.get(f"{legacy_names.UNIT_PREFIX}{base}"), units.get(base)
    return bool(with_it and without and not with_it & without)


def current_unit_name(store: NoustStore, unit: str) -> str:
    """
    Name the unit a name stands for since 0.14.1.

    Args:
        store: The store.
        unit: The name asked for, with or without the prefix of before.

    Returns:
        The name without it, unless that is the unit of another application.
    """
    current = _current(unit)
    return unit if current != unit and prefixed_is_anothers(store, current) else current


def unit_is_anothers(store: NoustStore, domain: str, unit: str) -> bool:
    """
    Args:
        store: The store.
        domain: An application.
        unit: The name of a unit or of a template, without ``@`` or ``.service``.

    Returns:
        Whether some other application has it, even if this one does too.
    """
    return bool(units_on_server(store).get(unit, set()) - {domain})


def _site_names(store: NoustStore, *, but: str) -> set[str]:
    """
    Args:
        store: The store.
        but: The domain left out.

    Returns:
        What the sites there are, of an application or of none, are called on the server: their
        accounts file, their upstream and the folder of their servers have that name.
    """
    return {domain_to_app_name(site.domain) for site in store.list_sites() if site.domain != but}


def require_new_app(
    domain: str, *, store: NoustStore | None = None, under_way: bool = False
) -> str:
    """
    Judge what a new application would be called on the server, before anything is written for it.

    Asked by every way an application arrives. Who asks does not matter: under another application's
    name an administrator would break it just the same.

    Args:
        domain: The domain it is created on.
        store: The store; the process-wide one by default.
        under_way: Its deployment has the name already (:func:`~noust.deployers.helpers.target.claim_name`)
            and asks again before it is recorded: a service of nobody's under it is its own, just made.

    Returns:
        The application's name.

    Raises:
        ValidationError: Its unit would be one of Noust's or of the system's.
        DomainConflictError: 409 ``names.same_on_server`` when another application has a unit called
            that, a site is, or a service somebody made by hand.
    """
    name = validate_new_app(domain)
    validate_new_unit(_current(name))
    target = store or get_store()
    names = {name, _current(name)}
    taken = any(unit_is_anothers(target, domain, one) for one in names) or bool(
        names & _site_names(target, but=domain)
    )
    if not taken and not under_way:
        services = [target.get_service(one) for one in names]
        taken = any(
            service is not None and service.app_id is None and not _was_deploying(service, domain)
            for service in services
        )
    if taken:
        raise DomainConflictError.from_text(say("names.same_on_server", domain=domain, name=name))
    return name


def _was_deploying(service: Service, domain: str) -> bool:
    """
    Tell what a first deployment left when it was interrupted from a service somebody made.

    A Compose stack is recorded once it runs, so one that never got there leaves the row of its unit
    with no application, and it has to be possible to deploy it again.

    Args:
        service: A service of no application.
        domain: The domain being deployed.

    Returns:
        Whether its unit says it is this domain's. When the unit is gone, whether it ran in the folder
        the application has.
    """
    try:
        lines = Path(service.unit_file).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        folder = Config().apps_directory / domain_to_app_name(domain)
        return folder in (Path(service.working_directory), *Path(service.working_directory).parents)
    except (OSError, UnicodeDecodeError):
        return False
    return any(
        line == f"Description=Docker Compose app: {domain}"
        or line.startswith(f"Description=Noust: {domain} (")
        for line in lines
    )


def require_new_site(domain: str, *, store: NoustStore) -> None:
    """
    Judge a new site, before anything is written for it.

    A name that is another application's alias or redirect is already in that application's server
    blocks; a second site claiming it is a conflict nginx settles by file order, with a warning nobody
    reads. And one that would be called on the server like another site would share its accounts, its
    upstream and its servers. A site the store knows, or that of an application that exists, has its
    name already.

    Args:
        domain: The domain it answers on.
        store: The store.

    Raises:
        DomainConflictError: The domain is another application's alias or redirect, 409
            ``names.same_on_server`` when another site or application is called the same, or
            ``names.being_deployed`` while one is being deployed.
        NoustError: The store could not be read, outside a rehearsal.
        sqlite3.Error: As above.
    """
    try:
        owner = store.domain_owner(domain)
    except (NoustError, sqlite3.Error) as exc:
        # No store to ask: a rehearsal on a machine that has none yet.
        _logger.debug("Could not check who owns %s: %s", domain, exc)
        owner = None
    if owner is not None and owner[1] != DomainKind.PRIMARY.value:
        raise NoustStore.conflict(domain, owner)
    try:
        known = store.get_app(domain) is not None or store.get_site(domain) is not None
        shared = not known and _site_would_be_shared(store, domain)
    except (NoustError, sqlite3.Error):
        # A rehearsal writes nothing; anywhere else, what cannot be asked is not written.
        if not is_rehearsal():
            raise
        return
    name = domain_to_app_name(domain)
    lock = unit_lock(name)
    if not known and applock.holder_of(lock) is not None and not is_held_here(lock):
        # What is being deployed is not recorded yet. Its own site is written holding its name.
        raise DomainConflictError.from_text(say("names.being_deployed", name=name))
    if shared:
        raise DomainConflictError.from_text(say("names.same_on_server", domain=domain, name=name))


def _site_would_be_shared(store: NoustStore, domain: str) -> bool:
    """
    Args:
        store: The store.
        domain: The domain of a new site.

    Returns:
        Whether another site or application is called like it, or like it without the prefix units
        had before 0.14.1.
    """
    name = _current(domain_to_app_name(domain))
    return site_files_are_shared(store, domain) or (
        name != domain_to_app_name(domain) and unit_is_anothers(store, domain, name)
    )


def site_files_are_shared(store: NoustStore, domain: str) -> bool:
    """
    Tell whether the files the web server reads beside a site may be another one's.

    Args:
        store: The store.
        domain: The site's domain.

    Returns:
        Whether another site or application is called the same on the server, which only happens where
        both were there before it was refused: what one of them no longer needs is not removed.
    """
    names = {domain_to_app_name(app.domain) for app in store.list_apps() if app.domain != domain}
    return domain_to_app_name(domain) in names | _site_names(store, but=domain)


def unit_lock(unit: str) -> str:
    """
    Args:
        unit: The name of a unit, without ``.service``.

    Returns:
        What the lock of the name is called: no domain has a colon, so it is no application's lock.
        With the prefix of before 0.14.1 and without it, it is the same one.
    """
    return f"name:{_current(unit)}"


def require_new_unit(domain: str, unit: str, *, store: NoustStore) -> None:
    """
    Judge the name of a unit an application is about to have beside its own.

    Asked for a process, the copies of the web process and a workspace, when the application does not
    have the unit yet: one it has is not asked again, so what already runs goes on running.

    Args:
        domain: The application.
        unit: The name of the unit or of the template, without ``@`` or ``.service``.
        store: The store.

    Raises:
        ValidationError: It is the name of a unit of Noust's or of the system's.
        DomainConflictError: 409 ``names.unit_taken`` when another application has it. The refusal does
            not say which.
    """
    names = {unit, _current(unit)}
    for name in names:
        validate_new_unit(name)
    if any(unit_is_anothers(store, domain, name) for name in names):
        raise DomainConflictError.from_text(say("names.unit_taken", unit=unit))


def require_unit_of(
    store: NoustStore, unit: str, application: str | None, *, asked: str | None = None
) -> None:
    """
    Refuse to write or remove a unit that is another application's and not this one's.

    What :class:`~noust.managers.service_manager.ServiceManager` asks before it does either. A unit two
    applications have, on a server from before that was refused, is each one's: both go on being
    updated.

    Args:
        store: The store.
        unit: The unit or the template, without ``.service``.
        application: The application it is done for; None when only the name says it, and then an
            application called like the unit must have it.
        asked: The name the unit was asked for by, when it is not the one it has.

    Raises:
        DomainConflictError: 409 ``names.unit_taken``.
    """
    base = unit.partition("@")[0]
    owners = units_on_server(store).get(base, set())
    row = store.get_service(base)
    recorded = store.get_app_by_id(row.app_id) if row is not None and row.app_id else None
    if application is not None and recorded is not None and recorded.domain != application:
        owners = {recorded.domain}  # of two that would be called so, the one that made it
    if application is None:
        called = (asked or unit).removesuffix(".service").partition("@")[0]
        mine = any(domain_to_app_name(owner) == called for owner in owners)
    else:
        mine = application in owners
    if owners and not mine:
        raise DomainConflictError.from_text(say("names.unit_taken", unit=base))


@contextmanager
def claim_unit(domain: str, unit: str, *, store: NoustStore) -> Iterator[None]:
    """
    Hold the name of a new unit from the check until the application is recorded as having it.

    Args:
        domain: The application.
        unit: The name of the template, without ``@``.
        store: The store.

    Yields:
        Nothing. What records the unit goes inside.

    Raises:
        ValidationError: As :func:`require_new_unit`.
        DomainConflictError: As :func:`require_new_unit`, or 409 ``names.being_deployed`` while a new
            application called that is being deployed or another one is asking for the unit.
    """
    with ExitStack() as held:
        try:
            held.enter_context(app_lock(unit_lock(unit), "new unit"))
        except AppBusyError as busy:
            raise DomainConflictError.from_text(say("names.being_deployed", name=unit)) from busy
        require_new_unit(domain, unit, store=store)
        yield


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
