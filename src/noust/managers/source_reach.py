# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where git may go for a source, and what it signs in with.

Every git command that talks to a remote passes :func:`open_way`, called in one place
(``SourceManager._git``). What it may reach depends on who chose the source
(:mod:`noust.core.app_source_reach`):

========== =============================== ======================== ==========================
Way        Chosen by                       Goes to                  Signs in with
========== =============================== ======================== ==========================
DEPLOYED   Recorded for an application     Anywhere but link-local  All this server has
SERVER     Who administers the server, now The same, not loopback   All this server has
TEAM       Somebody of a team              Public addresses only    What the repository itself
                                                                    was given
========== =============================== ======================== ==========================

A host in ``security.allow_private_hosts`` is reached whoever names it. An application whose source is
on this same machine keeps reaching it: that was decided when it was deployed.

The address git is given is judged before git starts. What git connects to by itself (a redirect, a
submodule, the files of Git LFS) goes through a gate that judges each connection
(:class:`~noust.core.egress.EgressGate`). Over ssh, which has no such door, a source of a team is
pinned to the addresses its host was judged by.

What an application was *given* for its repository (a deploy key, a credential) signs in whoever asks,
as ``docs/teams.md`` says. What the server signs in with for itself (its GitHub App, the lease of a
central, its GitLab connection) is for the sources that whoever administers it chose.
"""

from __future__ import annotations

import enum
import ipaddress
import logging
import os
import re
import shlex
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from noust.core import app_source_reach, outbound
from noust.core.egress import EgressGate, goes_through_a_proxy
from noust.core.exceptions import IntegrationError, SourceError
from noust.core.permission_catalog import Permission
from noust.core.repositories import repository_identity
from noust.core.runner import CommandResult
from noust.core.server_text import say
from noust.core.store import get_store
from noust.core.teams import asked_by
from noust.validators.source import parse_ssh_remote, parse_url_remote

if TYPE_CHECKING:
    from noust.managers.source_manager import SourceManager

__all__ = [
    "NETWORK_VERBS",
    "Level",
    "Way",
    "level_of",
    "no_server_key",
    "open_way",
    "refused",
    "sees_server_key",
    "sign_in",
]

logger = logging.getLogger(__name__)

#: git commands that talk to a remote. ``checkout`` is one in a blobless clone, which fetches the
#: blobs it checks out.
NETWORK_VERBS = frozenset({"clone", "fetch", "ls-remote", "pull", "checkout", "submodule", "lfs"})

#: What git may speak for a source of a team. ``git://`` and ``ftp`` go through no gate.
_TEAM_PROTOCOLS = "http:https:ssh"

_LOOPBACK = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))

#: What a remote answered in words of its own, as git prints it.
_REMOTE_LINE = re.compile(r"^\s*remote:.*(?:\n|\Z)", re.MULTILINE)


class Level(enum.Enum):
    """Who chose a source, as the table of the module says."""

    DEPLOYED = "deployed"
    SERVER = "server"
    TEAM = "team"


def _is_loopback(address: str) -> bool:
    found = ipaddress.ip_address(address)
    inside = outbound.embedded_ipv4(found) or found
    return any(inside.version == net.version and inside in net for net in _LOOPBACK)


def _host_of(url: str) -> tuple[str, int | None]:
    """
    Args:
        url: A remote's address, without credentials.

    Returns:
        Its host and, over ssh, the port it names.
    """
    ssh = parse_ssh_remote(url)
    if ssh is not None:
        return ssh.host, ssh.port
    remote = parse_url_remote(url.split("#", 1)[0])
    return (remote.host if remote is not None else ""), None


def level_of(url: str | None, domain: str | None) -> Level:
    """
    Decide who chose a source.

    Args:
        url: The address git is about to use; None when the command does not name it.
        domain: The application it is for, when it is known.

    Returns:
        The level.
    """
    store = get_store()
    app = store.get_app(domain) if domain else None
    if app_source_reach.chosen_by_team(store, app):
        return Level.TEAM
    recorded = app is not None and (url is None or app_source_reach.same_address(app.source, url))
    if recorded:
        return Level.DEPLOYED
    if app_source_reach.holds_server():
        return Level.SERVER
    if url is not None and app_source_reach.given(store, url):
        return Level.DEPLOYED
    return Level.TEAM


@dataclass
class Way:
    """
    How one git command reaches its remote.

    Attributes:
        level: Who chose the source.
        url: The remote, without credentials, when it is known.
        domain: The application, when it is known.
        ssh_options: What is added to the ssh command of a source of a team.
        internal: Whether something it was sent to is inside this server's network.
        gate: The gate its HTTP goes through, if it has one.
    """

    level: Level
    url: str | None
    domain: str | None
    ssh_options: str = ""
    internal: bool = False
    gate: EgressGate | None = None
    _here: bool = field(default=False, repr=False)

    @property
    def of_team(self) -> bool:
        """Whether the source was chosen by somebody of a team."""
        return self.level is Level.TEAM

    def judge(self, host: str) -> tuple[str, ...]:
        """
        Resolve a host and refuse one that this source may not be fetched from.

        Args:
            host: The host.

        Returns:
            The addresses a connection goes to.

        Raises:
            DestinationRefused: It may not be reached, or does not resolve.
        """
        allowed = outbound.trusted_hosts()
        addresses = outbound.judged_addresses(host, allowed=allowed, narrow=not self.of_team)
        if any(outbound.is_forbidden(ipaddress.ip_address(address)) for address in addresses):
            self.internal = True
        if host.lower() in allowed or self._here:
            return addresses
        here = next((address for address in addresses if _is_loopback(address)), None)
        if here is not None:
            raise outbound.DestinationRefused(
                f"{host!r} resolves to {here}, which is this machine",
                host=host,
                reason="internal",
                address=here,
            )
        return addresses

    def start(self) -> None:
        """
        Judge the address git is about to be given.

        Raises:
            SourceError: It may not be reached.
        """
        host, port = _host_of(self.url) if self.url else ("", None)
        if not host:
            return
        over_ssh = parse_ssh_remote(self.url or "") is not None
        if self.level is Level.DEPLOYED:
            self._here = _is_here(host)
        try:
            addresses = self.judge(host)
        except outbound.DestinationRefused as exc:
            if exc.reason == "internal":
                raise self.refusal(host) from exc
            # A name that does not resolve is git's to report, but for ssh, whose own settings may
            # lead it anywhere.
            if self.of_team and over_ssh:
                raise SourceError.from_text(say("source.host_unresolved", host=host)) from exc
            return
        if self.of_team:
            alias = f"[{host}]:{port}" if over_ssh and port and port != 22 else host
            options = (f"HostName={addresses[0]}", f"HostKeyAlias={alias}")
            self.ssh_options = "".join(f" -o {shlex.quote(option)}" for option in options)

    def environment(self, env: Mapping[str, str]) -> dict[str, str]:
        """
        Args:
            env: What git was going to be given.

        Returns:
            The same, with what keeps it on this way.
        """
        found = dict(env)
        if self.gate is not None:
            found.update(self.gate.environment())
        if not self.of_team:
            return found
        found["GIT_ALLOW_PROTOCOL"] = _TEAM_PROTOCOLS
        if self.gate is None:
            count = int(found.get("GIT_CONFIG_COUNT") or os.environ.get("GIT_CONFIG_COUNT") or 0)
            found["GIT_CONFIG_COUNT"] = str(count + 1)
            found[f"GIT_CONFIG_KEY_{count}"] = "http.followRedirects"
            found[f"GIT_CONFIG_VALUE_{count}"] = "false"
        command = found.get("GIT_SSH_COMMAND") or os.environ.get("GIT_SSH_COMMAND") or "ssh"
        found["GIT_SSH_COMMAND"] = command + self.ssh_options
        return found

    def read(self, result: CommandResult) -> CommandResult:
        """
        Say what happened on the way, for a command that failed.

        Args:
            result: What git ended with.

        Returns:
            The result, with why a connection could not be made and without what a host inside
            this server's network answered.

        Raises:
            SourceError: It failed after it was refused a host.
        """
        if result.success:
            return result
        if self.gate is not None and self.gate.refused:
            raise self.refusal(self.gate.refused[0].host)
        stderr = result.stderr
        if self.internal:
            stderr = _REMOTE_LINE.sub("", stderr)
        if self.gate is not None and self.gate.failed:
            stderr = "\n".join([stderr.rstrip(), *dict.fromkeys(self.gate.failed)]).lstrip()
        return replace(result, stderr=stderr) if stderr != result.stderr else result

    def refusal(self, host: str) -> SourceError:
        """
        Args:
            host: A host this source may not be fetched from.

        Returns:
            The error, with who can allow it and how.
        """
        key = "source.host_not_for_team" if self.of_team else "source.host_is_this_machine"
        return SourceError.from_text(say(key, host=host), field="source")


def _is_here(host: str) -> bool:
    try:
        return any(_is_loopback(address) for address in outbound.resolve_host(host))
    except OSError:
        return False


@contextmanager
def open_way(manager: SourceManager, args: Sequence[str], cwd: Path | None) -> Iterator[Way | None]:
    """
    Open the way of a git command, for as long as it runs.

    Args:
        manager: Whose command it is.
        args: The git arguments after the safe configuration.
        cwd: The repository the command runs in, if any.

    Yields:
        The way; None for a command that talks to no remote.

    Raises:
        SourceError: The remote may not be reached.
    """
    if not args or args[0] not in NETWORK_VERBS:
        yield None
        return
    url = manager.remote_of(args, cwd)
    level = level_of(url, manager.domain)
    if url is None and cwd is not None and level is Level.TEAM:
        origin = manager._git(["remote", "get-url", "origin"], cwd=cwd)
        url = origin.stdout.strip() or None if origin.success else None
    way = Way(level=level, url=url, domain=manager.domain)
    way.start()
    if goes_through_a_proxy():
        yield way
        return
    with EgressGate(way.judge) as gate:
        way.gate = gate
        yield way


def sign_in(
    manager: SourceManager, way: Way | None, cwd: Path | None, config_index: int
) -> dict[str, str]:
    """
    Build the credential of an https remote, when there is one for it.

    The credential kept for the repository, then this server's connection to its host, then a token of
    its GitHub App or of the one its central leased. The last three are not for a source of a team.
    The one place any of them reaches git, so the clone, the fetches, ``ls-remote`` and the blobless
    checkout of an inspection all get it, in git's environment and never in an argument.

    Args:
        manager: Whose command it is.
        way: The way of the command.
        cwd: The repository it runs in, if any.
        config_index: The first free ``GIT_CONFIG_KEY_<n>`` index.

    Returns:
        Variables to add to git's environment; empty for a local command, an ssh remote or a
        repository nothing signs in to. A token GitHub would not give, or a lease that ended, is
        logged and the command runs without it: a public repository still clones, and a private one
        fails with git's own words.
    """
    if way is None:
        return {}
    # Imported here: they read the store, and the deployers import this module.
    from noust.integrations.github.app import (
        git_auth_environment,
        has_token_access,
        token_access_configured,
    )
    from noust.managers.source_credentials import GitCredentialManager

    credentials = GitCredentialManager()
    stored, tokens = credentials.any_stored(), not way.of_team and token_access_configured()
    if not stored and not tokens:
        return {}
    url = way.url
    if url is None and cwd is not None:
        origin = manager._git(["remote", "get-url", "origin"], cwd=cwd)
        url = origin.stdout.strip() if origin.success else None
    if not url or not url.lower().startswith(("https://", "http://")):
        return {}
    kept = credentials.auth_for(url, connection=not way.of_team) if stored else {}
    if kept or not tokens or not has_token_access(url):
        return kept
    try:
        return git_auth_environment(
            url, installation_id=manager.github_installation_id, config_index=config_index
        )
    except IntegrationError as exc:
        logger.warning("No GitHub App token for %s: %s", url, exc.message)
        return {}


def sees_server_key() -> bool:
    """
    Returns:
        Whether whoever asks may read the keys of this server, such as the public half of the one it
        signs in to a code host with.
    """
    return asked_by().holds_on_server(Permission.SERVER_READ)


def no_server_key(url: str) -> SourceError:
    """
    Args:
        url: A repository this server could not sign in to over ssh.

    Returns:
        The error for somebody who may not read this server's keys.
    """
    name = repository_identity(url) or url
    return SourceError.from_text(say("source.server_key_refused", repository=name), field="source")


def refused(url: str | None, domain: str | None, result: CommandResult) -> SourceError | None:
    """
    Explain a repository that did not answer without a credential, for a source of a team.

    Args:
        url: The repository's address, without credentials.
        domain: The application it is for, when it is known.
        result: What git answered.

    Returns:
        The error, with whom to ask and what they have to do; None for a source of who administers
        the server, whose answer says how to give it access.
    """
    if level_of(url, domain) is not Level.TEAM:
        return None
    # Imported here: the source manager imports this module.
    from noust.managers.source_manager import redact_git_text

    name = repository_identity(url) or url or "the repository"
    said = redact_git_text(result.stderr or result.stdout)
    return SourceError.from_text(say("source.repository_not_given", repository=name), output=said)
