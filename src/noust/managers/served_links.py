# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Bring the sites and links an earlier version wrote to the rule of who owns a link.

A site Noust writes tells the web server to follow a link under an application's directory only to
what the link's owner owns, from that directory down (:mod:`noust.managers.siteconf.links`). Two
things an earlier version left do not hold to it:

- the links Noust made beside and inside the releases (``current``, ``workers``, the colors, a link
  into ``shared/`` made after a release was handed over) were root's, and the web server would
  refuse them under the rule: :meth:`~noust.core.appdir.releases.ReleaseManager.own_links` gives each
  the owner of what it leads into (the release, or ``shared/``), pointing where it pointed;
- its sites say nothing of links, or check from the served directory only.

What an operator put under ``shared/`` as root, for a path the application keeps there, is given to
the owner of ``shared/`` as the next deployment would (:meth:`~noust.core.appdir.releases.ReleaseManager.own_shared`).
A link that is not Noust's and leads to what another account owns stops being followed, which a page
can hide (the site answers its index instead): :func:`unfollowed_links` names each for ``noust health``.

:func:`bring_sites_up_to_date` does both, links first: the other order would leave every
application on releases answering 403 from the reload on. Sites are written all at once for each
web server, its configuration is tested, and only then is it reloaded, never restarted; when the
test fails every file is put back as it was and the server's own words are returned. A site
without Noust's marker is the operator's and is never written: :func:`unbound_sites` names it for
``noust health``. ``noust setup units`` runs the pass, which the packages run on every upgrade and
the console when it starts; a second pass finds nothing to do and writes nothing.
"""

from __future__ import annotations

import logging
import os
import pwd
import sqlite3
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

from noust.core.appdir.layout import RELEASES, app_root
from noust.core.appdir.releases import ReleaseManager
from noust.core.exceptions import NoustError
from noust.core.fs import is_rehearsal
from noust.core.store import App, NoustStore, get_store
from noust.managers.siteconf import ParseError
from noust.managers.siteconf.links import bind_links, served_directories, unbind_links
from noust.managers.siteconf.tree import Kind
from noust.managers.webserver import WebServerManager

_log = logging.getLogger(__name__)

#: What is read of one application's tree to name its links, and how many are named.
_MOST_ENTRIES = 20_000
_MOST_NAMED = 5

#: Directories of a tree that are links by the thousand, all of one owner, and that no page is in.
_NOT_SERVED = frozenset({".git", "node_modules"})


@dataclass
class SitesWritten:
    """
    What a pass changed, and what it could not.

    Attributes:
        links: The links whose owner was changed.
        sites: The domains whose site was written again.
        refused: ``{web server: its own words}`` for each server whose configuration test failed;
            its files were put back as they were and it was not reloaded.
        unreadable: ``(domain, reason)`` of each site of Noust's that could not be read or parsed.
    """

    links: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    unreadable: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class _Site:
    """One application's site on disk."""

    domain: str
    path: Path
    text: str
    tree: str
    noust: bool


def _managers() -> dict[str, WebServerManager]:
    """
    Returns:
        The managers of the web servers, by name; whether each is installed is asked only of one
        with a site to write, so reading the site files asks nothing.
    """
    from noust.managers.apache_manager import ApacheManager
    from noust.managers.nginx_manager import NginxManager

    return {manager.backend.name: manager for manager in (NginxManager(), ApacheManager())}


def _apps(store: NoustStore) -> list[App]:
    """
    Args:
        store: The store.

    Returns:
        Every application of the instance; none when the store cannot be read.
    """
    try:
        return list(store.list_apps())
    except (sqlite3.Error, NoustError) as exc:
        _log.warning("The applications could not be read for their sites: %s", exc)
        return []


def _sites(apps: list[App], managers: dict[str, WebServerManager]) -> Iterator[tuple[str, _Site]]:
    """
    Read the site of every application whose web server is here.

    Args:
        apps: The applications.
        managers: The web servers installed.

    Yields:
        ``(web server, site)``.
    """
    for app in apps:
        manager = managers.get(app.webserver or "nginx")
        if manager is None:
            continue
        try:
            path = manager.config_path(app.domain)
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            noust = manager.site_is_noust(app.domain)
        except (NoustError, OSError, UnicodeDecodeError) as exc:
            _log.warning("The site of %s could not be read: %s", app.domain, exc)
            continue
        yield manager.backend.name, _Site(app.domain, path, text, str(app_root(app)), noust)


def _own_links(apps: list[App], store: NoustStore) -> list[str]:
    """
    Give each link Noust made for an application on releases the owner of what it leads into.

    Args:
        apps: The applications.
        store: The store, for the files mounted into each release.

    Returns:
        The links changed.
    """
    from noust.managers.app_mounts import MountManager

    changed: list[str] = []
    for app in apps:
        if app.layout != RELEASES:
            continue
        try:
            mounted = MountManager(store=store).host_targets(app.domain)
            releases = ReleaseManager(app_root(app))
            changed += [str(entry) for entry in releases.own_shared(app.persistent_paths)]
            changed += [str(link) for link in releases.own_links([*app.persistent_paths, *mounted])]
        except (NoustError, OSError, sqlite3.Error) as exc:
            _log.warning("The links of %s were not given to its account: %s", app.domain, exc)
    return changed


def bring_sites_up_to_date(
    *, store: NoustStore | None = None, remove: bool = False
) -> SitesWritten:
    """
    Give Noust's links the owner of what they lead into, then write the rule into Noust's sites and reload.

    Args:
        store: The store; the process-wide one by default.
        remove: Check from the served directory again instead, before going back to a version
            earlier than 4.4: it makes ``current`` root's, which the rule would refuse. The links
            keep their owner, which such a version serves as well.

    Returns:
        What was done, and each web server that refused (with its files put back).
    """
    store = store or get_store()
    apps = _apps(store)
    written = SitesWritten(links=[] if remove else _own_links(apps, store))
    write = unbind_links if remove else bind_links
    # The files are read first and systemd is asked only about a web server with a site to write: a
    # pass with nothing to change (every console start) runs nothing.
    managers = _managers()
    pending: dict[str, list[tuple[_Site, str]]] = {}
    for server, site in _sites(apps, managers):
        if not site.noust:
            continue
        try:
            text = write(site.text, "nginx" if server == "nginx" else "apache", site.tree)
        except ParseError as exc:
            written.unreadable.append((site.domain, exc.message))
            continue
        if text != site.text:
            pending.setdefault(server, []).append((site, text))
    for server, changes in pending.items():
        if not managers[server].is_installed():
            continue
        refused = _write_tested(managers[server], changes)
        if refused is None:
            written.sites += [site.domain for site, _text in changes]
        else:
            written.refused[server] = refused
    return written


def _write_tested(manager: WebServerManager, changes: list[tuple[_Site, str]]) -> str | None:
    """
    Write every site of one web server, test its configuration, and reload it or put them back.

    Args:
        manager: The web server.
        changes: Each site and its new text.

    Returns:
        None when it was written (and reloaded, if it runs); the server's own words when its
        test failed, every file then being as it was.
    """
    done: list[tuple[_Site, int]] = []
    try:
        for site, text in changes:
            mode = stat.S_IMODE(os.stat(site.path).st_mode)
            manager.fs.write_text(site.path, text, mode=mode)
            done.append((site, mode))
    except OSError as exc:
        _put_back(manager, done)
        return str(exc)
    errors = manager.config_errors()
    if errors is not None:
        _put_back(manager, done)
        return errors
    if not is_rehearsal():
        for site, text in changes:
            manager.history.about_to_overwrite(site.domain, site.text)
            manager.history.written(site.domain, text, source="generated")
    if manager.is_running():
        manager.reload()
    return None


def _put_back(manager: WebServerManager, done: list[tuple[_Site, int]]) -> None:
    """
    Write back what each site said before.

    Args:
        manager: The web server.
        done: The sites written, with their mode.
    """
    for site, mode in done:
        try:
            manager.fs.write_text(site.path, site.text, mode=mode)
        except OSError as exc:
            _log.error("The site %s could not be put back: %s", site.path, exc)


def unbound_sites(*, store: NoustStore | None = None) -> tuple[list[str], list[str]]:
    """
    Name the sites that serve an application's tree without the rule.

    Args:
        store: The store; the process-wide one by default.

    Returns:
        ``(Noust's, the operator's)``: the domains of Noust's sites the pass has not written (it
        runs with ``noust setup units``), and of the operator's sites, which Noust never writes.
    """
    store = store or get_store()
    noust: list[str] = []
    operator: list[str] = []
    for server, site in _sites(_apps(store), _managers()):
        try:
            bound = (
                bind_links(site.text, "nginx" if server == "nginx" else "apache", site.tree)
                == site.text
            )
        except ParseError:
            continue
        if not bound:
            (noust if site.noust else operator).append(site.domain)
    return noust, operator


@dataclass(frozen=True)
class UnfollowedLink:
    """
    A link the web server does not follow, because what it names is another account's.

    Attributes:
        domain: The application whose site serves the directory it is in.
        link: The link.
        owner: Whose the link is.
        target: What it names, with every link on the way resolved.
        target_owner: Whose that is.
    """

    domain: str
    link: str
    owner: str
    target: str
    target_owner: str


def _account(uid: int) -> str:
    """
    Args:
        uid: A user id.

    Returns:
        The account's name; the number when it has none.
    """
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _unfollowed_in(domain: str, tree: Path, served: list[str]) -> Iterator[UnfollowedLink]:
    """
    Walk what a site serves of a tree and name the links the rule refuses. Nothing is opened.

    Args:
        domain: The application.
        tree: Its directory, where the rule starts.
        served: The directories the site names.

    Yields:
        Each link whose owner is not the one of what it names.
    """
    judged: set[str] = set()

    def judge(link: Path) -> UnfollowedLink | None:
        if str(link) in judged:
            return None
        judged.add(str(link))
        try:
            mine, named = os.lstat(link).st_uid, os.stat(link).st_uid
        except OSError:
            # It leads nowhere: no page was there before either.
            return None
        if mine == named:
            return None
        return UnfollowedLink(
            domain, str(link), _account(mine), os.path.realpath(link), _account(named)
        )

    pending: list[Path] = []
    for name in served:
        step = tree
        for part in Path(name).relative_to(tree).parts:
            step = step / part
            if step.is_symlink() and (refused := judge(step)) is not None:
                yield refused
        pending.append(step)
    seen: set[str] = set()
    read = 0
    within = os.path.realpath(tree)
    while pending and read < _MOST_ENTRIES:
        directory = pending.pop()
        real = os.path.realpath(directory)
        if real in seen:
            continue
        seen.add(real)
        try:
            with os.scandir(real) as listing:
                entries = list(islice(listing, _MOST_ENTRIES - read))
        except OSError:
            continue
        read += len(entries)
        for entry in entries:
            if entry.name in _NOT_SERVED:
                continue
            here = Path(entry.path)
            if entry.is_symlink() and (refused := judge(here)) is not None:
                yield refused
            elif entry.is_dir() and Path(os.path.realpath(here)).is_relative_to(within):
                pending.append(here)


def unfollowed_links(*, store: NoustStore | None = None) -> list[UnfollowedLink]:
    """
    Name the links in what the sites serve that the web server does not follow.

    A page behind one is not an error anybody sees: a static site answers its index in its place.

    Args:
        store: The store; the process-wide one by default.

    Returns:
        The links, a few of each application, of the sites that say the rule.
    """
    store = store or get_store()
    found: list[UnfollowedLink] = []
    for server, site in _sites(_apps(store), _managers()):
        kind: Kind = "nginx" if server == "nginx" else "apache"
        try:
            if bind_links(site.text, kind, site.tree) != site.text:
                continue
            served = served_directories(site.text, kind, site.tree)
        except ParseError:
            continue
        found += islice(_unfollowed_in(site.domain, Path(site.tree), served), _MOST_NAMED)
    return found
