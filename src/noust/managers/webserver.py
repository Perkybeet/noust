# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
One implementation of "manage virtual hosts", parameterised by web server.

``nginx_manager.py`` and ``apache_manager.py`` used to be the same file with
different strings in it: 57 windows of eight identical lines, and two public
APIs that had drifted apart anyway, so a caller could not treat them as
interchangeable even though that is the whole point of having both. Every fix
had to be applied twice, and in practice never was: the nginx side grew
``create_advanced_site``, the apache side grew ``enable_module``, and only one
of them validated anything.

What actually differs between the two backends is data, not behaviour: a unit
name, a configuration directory, a filename suffix, the syntax-check command,
and whether enabling a site means writing a symlink or calling ``a2ensite``.
That set is :class:`WebServerBackend`. Everything else is
:class:`WebServerManager`, and both concrete managers are thin subclasses of it,
so the contract is the same by construction rather than by convention.

Four rules the old code broke and this one keeps:

- **Every operation goes through the runner.** Argv, timeout, no shell.
- **Every change to disk goes through the filesystem seam.** Writing a vhost,
  linking it into ``sites-enabled`` and deleting it again are the three things
  ``--dry-run`` most needs to be honest about, and none of them is a subprocess.
- **Nothing crosses a boundary as a dict with magic keys.** ``get_status`` and
  ``list_sites`` return records whose field names are part of a type.
- **A domain is validated before it becomes a path.** Noust runs as root, so a
  domain that carries a slash is an arbitrary file write, not a typo.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path, PurePosixPath
from string import Template
from typing import Any

from jinja2 import Environment, TemplateNotFound
from jinja2 import TemplateError as JinjaTemplateError

from noust.central import require_server_role
from noust.core import hsts, paths
from noust.core.config import (
    APACHE_SITES_AVAILABLE,
    APACHE_SITES_ENABLED,
    NGINX_SITES_AVAILABLE,
    NGINX_SITES_ENABLED,
    Config,
)
from noust.core.domain_certificates import OWN, lineage_name
from noust.core.exceptions import (
    ApacheError,
    CertificateError,
    DomainError,
    NginxError,
    NoustError,
    SiteError,
    TemplateError,
    ValidationError,
)
from noust.core.fs import DryRunFileSystem, FileSystem, get_fs, is_rehearsal
from noust.core.nginx_versions import http2_is_a_directive, parse_version
from noust.core.preview_store import PreviewStore
from noust.core.runner import CommandRunner
from noust.core.store import DomainKind, NoustStore, Site, WebServer, get_store, runs_as_instances
from noust.core.templates import text_environment
from noust.core.utils import domain_to_app_name
from noust.managers.base_manager import BaseManager, MappingRecord
from noust.managers.cert_manager import CertManager
from noust.managers.custom_certificates import served_files
from noust.managers.site_history import SiteHistory
from noust.managers.site_policy import (
    SitePolicy,
    SitePolicyManager,
    counterpart,
    policy_context,
    response_headers,
    site_names,
)
from noust.managers.siteconf import Kind, ParseError
from noust.managers.siteconf import parse as parse_site
from noust.managers.siteconf.apache import quote as quote_apache
from noust.managers.siteconf.nginx import quote as quote_nginx
from noust.managers.siteconf.tree import Block, Comment, Statement, Tree, node_offsets
from noust.managers.upstream_names import (
    ALIAS_COMMENT,
    NEW_PREFIX,
    alias_for,
    defined_names,
    renamed_text,
)
from noust.validators.domain import is_valid_domain, is_valid_server_name, should_include_www
from noust.validators.names import resolve_within, validate_app_name, validate_filename

#: Module logger for the orchestration functions below. They are not manager
#: methods, so they have no ``self.logger``; this is the same standard-library
#: logger the job system uses for the same reason.
_logger = logging.getLogger(__name__)

#: A reload or a syntax check is a local operation; anything slower than this
#: means the web server is wedged and the caller needs to know now.
_CONTROL_TIMEOUT = 30

#: Port a proxy site targets when the caller does not say otherwise.
DEFAULT_PROXY_PORT = 3000

#: What ``Strict-Transport-Security`` says on the sites that opted in
#: (``ssl.hsts``): the console's value too, which :mod:`noust.core.hsts` holds.
HSTS_VALUE = hsts.VALUE


def hsts_header(config: Any) -> str:
    """
    Say what ``Strict-Transport-Security`` the sites Noust writes should send.

    The one place that turns the ``ssl.hsts`` flag into the header's value, so
    the templates only ask whether there is one.

    Args:
        config: The configuration to read ``ssl.hsts`` from.

    Returns:
        :data:`HSTS_VALUE` when the flag is on, else an empty string, which a
        template reads as "send nothing".
    """
    return HSTS_VALUE if config.get("ssl.hsts", False) else ""


#: Mode of a virtual host file. World readable, like the rest of the web server
#: configuration; the secrets live in the environment file, not here.
_CONFIG_MODE = 0o644

#: Where nginx finds the upstream of each application in zero-downtime mode:
#: one file per application, naming the one instance that serves. Outside
#: ``conf.d`` on purpose: it is included by the application's own site, and
#: only while that site exists. ``/etc/nginx/noust-upstreams``.
NGINX_UPSTREAMS_DIR = paths.nginx_upstreams_dir()

#: Prefix of the upstream name (``noust_bg_`` from 4.0), so it cannot collide with the
#: upstreams an advanced or monorepo site names after its routes and workspaces. An
#: application whose upstream an operator's site names keeps the prefix it had (see
#: :mod:`noust.managers.upstream_names`).
UPSTREAM_PREFIX = NEW_PREFIX

#: Suffix of the file that names the servers of one service of an application,
#: inside the application's own directory of :data:`NGINX_UPSTREAMS_DIR`.
SERVERS_SUFFIX = ".servers"

#: How much of a site file is read to look for Noust's marker. The marker is
#: the first comment of everything Noust renders, so the head is enough.
_MARKER_WINDOW = 2000


class UpstreamBackup(str):
    """
    The text of an upstream file before it was rewritten.

    It is the string :meth:`WebServerManager.write_upstream` has always returned, and
    :meth:`WebServerManager.restore_upstream` takes back. When the write also renamed the upstream
    in the application's own site, it carries the site's earlier text as well, so that putting the
    upstream back puts the site back with it.

    Attributes:
        site: The site's text before the rename, or None when it was not changed.
    """

    site: str | None

    def __new__(cls, text: str, site: str | None = None) -> UpstreamBackup:
        """
        Args:
            text: The upstream file's earlier text.
            site: The site's earlier text, when the write renamed the upstream in it.

        Returns:
            The backup.
        """
        instance = super().__new__(cls, text)
        instance.site = site
        return instance


def site_name_for(domain: str, *, store: NoustStore | None = None) -> str:
    """
    Name the file in the sites directory that serves a domain.

    Noust names the file after the domain, and that is still the answer for
    every site it wrote. A site the operator already had is not: ``proggest``
    serves ``proggest.es``, and adopting that application records the file name
    so Noust edits that file instead of writing a second site next to it
    (``apps.site_name``). :meth:`WebServerManager.config_path` asks here, which
    makes it the one place a domain becomes a file name.

    Args:
        domain: The domain, as the caller has it; case and surrounding space
            are not significant.
        store: Where to read the recorded name. The process-wide store by
            default; a manager passes its own.

    Returns:
        The recorded site name, or the domain (lowercased and stripped) when
        the application has none, there is no such application, or the store
        cannot be read. The result is a candidate, not yet a safe file name:
        ``config_path`` validates it.
    """
    candidate = domain.strip().lower()
    try:
        app = (store or get_store()).get_app(candidate)
    except (NoustError, sqlite3.Error) as exc:
        # A machine with no readable store yet (a rehearsal, a first run) has
        # no adopted sites either, so the domain is the right answer.
        _logger.debug("Could not read the site name of %s from the store: %s", candidate, exc)
        return candidate
    if app is None or not app.site_name:
        return candidate
    return app.site_name


def config_serves_tls(config: str) -> bool:
    """
    Report whether a rendered configuration serves TLS.

    Args:
        config: The configuration file content.

    Returns:
        True when it carries a certificate directive, nginx's or apache's.
    """
    return "ssl_certificate" in config or "SSLCertificateFile" in config


def _is_noust_text(text: str) -> bool:
    """
    Report whether a site file's text says Noust wrote it, under its name now or before 3.0.

    Args:
        text: The file's content, or at least its head.

    Returns:
        True when the marker is in the first :data:`_MARKER_WINDOW` characters.
    """
    return paths.carries_unit_marker(text[:_MARKER_WINDOW])


def _read_site_file(path: Path) -> str:
    """
    Read a site file for a listing, tolerating one that cannot be read.

    Args:
        path: The configuration file.

    Returns:
        Its text, or an empty string when it cannot be read (a listing shows
        the row regardless; the log says why it has no details).
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _logger.debug("Could not read %s: %s", path, exc)
        return ""


def _as_port(value: Any) -> int | None:
    """
    Read a port out of a template context.

    The context is a free-form mapping supplied by callers, so a value that is
    not a port is possible. It must not abort a write that has already happened;
    the store row simply records no port.

    Args:
        value: Candidate port from the template context.

    Returns:
        The port, or None when the value is not one.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass
class WebServerStatus(MappingRecord):
    """
    What a web server is doing right now.

    Attributes:
        name: Backend name, ``nginx`` or ``apache``.
        installed: Whether the binary is on PATH.
        version: Reported version, or None when it could not be parsed.
        active: Whether the unit is running.
        enabled: Whether the unit starts at boot.
    """

    name: str
    installed: bool
    version: str | None
    active: bool
    enabled: bool


@dataclass
class SiteInfo(MappingRecord):
    """
    One virtual host as it exists on disk.

    Attributes:
        domain: Domain the configuration serves.
        enabled: Whether the site is enabled in the web server.
        config_path: Absolute path of the configuration file.
        webserver: Backend that owns the file.
    """

    domain: str
    enabled: bool
    config_path: str
    webserver: str


@dataclass(frozen=True)
class WebServerBackend:
    """
    Everything that differs between one web server and another.

    Attributes:
        name: Short name used in records and messages.
        binary: Executable that must exist for the backend to be installed.
        service: systemd unit to reload, restart and query.
        version_argv: Command that prints the version.
        version_pattern: Pattern whose first group is the version.
        config_test_argv: Command that checks the configuration syntax.
        validation_argv: Command that checks the syntax of an arbitrary main
            configuration file; the path of that file is appended.
        validation_wrapper: :class:`string.Template` body of the throwaway
            main configuration that wraps a single virtual host so
            ``validation_argv`` can check it. ``$snippet`` is the staged
            virtual host file and ``$server_root`` the directory holding the
            backend's own configuration.
        sites_available: Directory holding every virtual host file.
        sites_enabled: Directory holding the enabled ones.
        config_suffix: Suffix appended to the domain to name the file.
        template_package: Package directory holding the Jinja templates.
        default_site_names: Distribution-provided sites that Noust does not own.
        enable_site_program: Program that enables a site, or None when enabling
            means writing a symlink into ``sites_enabled``.
        disable_site_program: Counterpart of ``enable_site_program``.
        module_enable_program: Program that enables a module, or None when the
            backend has no module system.
        module_disable_program: Counterpart of ``module_enable_program``.
        required_modules: Modules that must be enabled before a site works.
        template_modules: Modules a template needs besides those, by template name:
            Apache's PHP-FPM site proxies to the pool's socket with ``proxy_fcgi``, which
            a reverse-proxy site does not need.
        server_name_pattern: Matches a directive naming what a virtual host
            answers on; its first group is the space-separated names.
        upstreams_dir: Directory of the per-application upstream files of
            blue/green activation, or None for a backend that has none.
        main_config: Name of the main configuration file in the directory
            holding ``sites_available``, which a candidate site is tested
            inside of; None to test every site on its own.
        prefix_is_main_dir: Whether relative paths in the configuration
            resolve against the directory of the main file given to the
            syntax check (nginx's ``-c``) rather than a fixed server root.
        error: Exception type raised for failures of this backend, so existing
            callers keep catching what they already catch.
    """

    name: str
    binary: str
    service: str
    version_argv: tuple[str, ...]
    version_pattern: re.Pattern[str]
    config_test_argv: tuple[str, ...]
    validation_argv: tuple[str, ...]
    validation_wrapper: str
    sites_available: Path
    sites_enabled: Path
    config_suffix: str
    template_package: str
    default_site_names: frozenset[str]
    error: type[SiteError]
    enable_site_program: str | None = None
    disable_site_program: str | None = None
    module_enable_program: str | None = None
    module_disable_program: str | None = None
    required_modules: tuple[str, ...] = ()
    template_modules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    webserver_record: str = WebServer.NGINX.value
    server_name_pattern: re.Pattern[str] = re.compile(r"^\s*server_name\s+([^;]*);", re.MULTILINE)
    upstreams_dir: Path | None = None
    main_config: str | None = None
    prefix_is_main_dir: bool = False


#: The site that answers a name no site serves (:mod:`noust.managers.unknown_hosts`): it
#: has a page of its own and is not an application's site.
UNKNOWN_HOSTS_SITE = "00-noust-default"

#: The site that holds the one QUIC socket (:mod:`noust.managers.http3`).
QUIC_ANCHOR_SITE = "00-noust-quic"

#: The one-line site that loads the WAF's rules at the http level (:mod:`noust.managers.waf`).
WAF_ANCHOR_SITE = "00-noust-waf"

#: The one-line site that gives nginx's table of server names room
#: (:mod:`noust.managers.nginx_hash_bucket`).
HASH_ANCHOR_SITE = "00-noust-hash"

#: Sites Noust writes for the server and not for an application: they are not listed as one.
INTERNAL_SITES = frozenset(
    {UNKNOWN_HOSTS_SITE, QUIC_ANCHOR_SITE, WAF_ANCHOR_SITE, HASH_ANCHOR_SITE}
)

#: Main configuration wrapping one staged virtual host for ``nginx -t -c``,
#: used only when the live nginx.conf cannot hold the candidate (see
#: :meth:`WebServerManager.test_config_text`). A server block is only valid
#: inside http{}, and a main configuration is only valid with an events{}
#: block, so the wrapper supplies the minimal skeleton and nothing else.
_NGINX_VALIDATION_WRAPPER = """\
# Written by Noust to check one virtual host without touching the live
# configuration. Deleted as soon as nginx -t has answered.
events {
}
http {
    include $snippet;
}
"""

#: Main configuration wrapping one staged virtual host for apache, when the
#: live apache2.conf cannot hold the candidate. The live
#: module set is loaded first: a vhost using ProxyPass is only valid with
#: mod_proxy present, exactly as it will be at the next reload.
_APACHE_VALIDATION_WRAPPER = """\
# Written by Noust to check one virtual host without touching the live
# configuration. Deleted as soon as the syntax check has answered.
ServerRoot "$server_root"
IncludeOptional $server_root/mods-enabled/*.load
IncludeOptional $server_root/mods-enabled/*.conf
Include $snippet
"""

NGINX_BACKEND = WebServerBackend(
    name="nginx",
    binary="nginx",
    service="nginx",
    version_argv=("nginx", "-v"),
    version_pattern=re.compile(r"nginx/(\S+)"),
    config_test_argv=("nginx", "-t"),
    validation_argv=("nginx", "-t", "-c"),
    validation_wrapper=_NGINX_VALIDATION_WRAPPER,
    sites_available=NGINX_SITES_AVAILABLE,
    sites_enabled=NGINX_SITES_ENABLED,
    config_suffix="",
    template_package="templates/nginx",
    default_site_names=frozenset({"default"}),
    error=NginxError,
    webserver_record=WebServer.NGINX.value,
    upstreams_dir=NGINX_UPSTREAMS_DIR,
    main_config="nginx.conf",
    prefix_is_main_dir=True,
)

APACHE_BACKEND = WebServerBackend(
    name="apache",
    binary="apache2",
    service="apache2",
    version_argv=("apache2", "-v"),
    version_pattern=re.compile(r"Apache/(\S+)"),
    config_test_argv=("apache2ctl", "configtest"),
    # Not ``configtest``: apache2ctl hard-codes that word to ``-t`` on the live
    # configuration and drops any further arguments. Bare flags fall through to
    # the passthrough branch, which still sources /etc/apache2/envvars, so the
    # ${APACHE_*} variables the module files reference keep resolving.
    validation_argv=("apache2ctl", "-t", "-f"),
    validation_wrapper=_APACHE_VALIDATION_WRAPPER,
    sites_available=APACHE_SITES_AVAILABLE,
    sites_enabled=APACHE_SITES_ENABLED,
    config_suffix=".conf",
    template_package="templates/apache",
    default_site_names=frozenset({"000-default", "default-ssl"}),
    error=ApacheError,
    enable_site_program="a2ensite",
    disable_site_program="a2dissite",
    module_enable_program="a2enmod",
    module_disable_program="a2dismod",
    required_modules=("proxy", "proxy_http", "proxy_wstunnel", "rewrite", "headers"),
    template_modules={"fastcgi": ("proxy_fcgi",)},
    webserver_record=WebServer.APACHE.value,
    server_name_pattern=re.compile(r"^\s*Server(?:Name|Alias)\s+(.+?)\s*$", re.MULTILINE),
    main_config="apache2.conf",
)


#: Templates that write the server blocks of every name out of one, with one certificate: a
#: monorepo's has a block per workspace subdomain, and nothing in it can be set apart.
_TEMPLATES_WITH_ONE_CERTIFICATE = frozenset({"monorepo"})


class WebServerManager(BaseManager):
    """
    Manage virtual hosts for one web server backend.

    The public methods are the contract both backends honour: same names, same
    signatures, same return types. Where a backend cannot do something at all -
    nginx has no runtime module system - the method still exists and reports
    that honestly instead of being absent from one of the two classes.
    """

    def __init__(
        self,
        backend: WebServerBackend,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
    ) -> None:
        """
        Initialize the manager.

        Args:
            backend: The web server this instance drives.
            verbose: Enable verbose logging.
            runner: Command runner to execute with. Defaults to the process-wide
                one.
            fs: Filesystem to write configurations and symlinks through.
                Defaults to the process-wide one.
        """
        super().__init__(verbose=verbose, runner=runner, fs=fs)
        self.backend = backend

    # -- Wiring ------------------------------------------------------------

    @cached_property
    def store(self) -> NoustStore:
        """
        The persistence layer, opened on first use.

        Opening it lazily keeps a read-only operation such as rendering a
        template from touching SQLite at all.

        Returns:
            The store singleton.
        """
        return get_store()

    @cached_property
    def policies(self) -> SitePolicyManager:
        """
        What the sites' policies say, from this manager's store.

        Returns:
            The policy manager, writing its account files through this manager's
            filesystem.
        """
        return SitePolicyManager(store=self.store, runner=self.runner, fs=self.fs)

    @cached_property
    def jinja_env(self) -> Environment:
        """
        The template environment for this backend.

        Returns:
            A Jinja environment loading from the backend's template directory.

        Raises:
            TemplateError: When the templates cannot be located, which means the
                package was installed without its data files.
        """
        try:
            # Web server configuration, not markup.
            return text_environment(self.backend.template_package)
        except (ValueError, ImportError) as exc:
            raise TemplateError(
                f"Could not load {self.backend.name} templates",
                details=(
                    f"Package directory {self.backend.template_package} is missing. "
                    "Reinstall the noust package."
                ),
            ) from exc

    @cached_property
    def history(self) -> SiteHistory:
        """
        The versions of this backend's sites, kept as they are written.

        Returns:
            The history, over this manager's store and runner.
        """
        return SiteHistory(self.backend.webserver_record, store=self.store, runner=self.runner)

    def _rehearsing(self) -> bool:
        """
        Returns:
            Whether nothing is being written for real, so nothing is to be remembered.
        """
        return isinstance(self.fs, DryRunFileSystem) or is_rehearsal()

    @property
    def sites_available(self) -> Path:
        """
        Directory holding every virtual host file.

        Returns:
            The backend's sites-available directory.
        """
        return self.backend.sites_available

    @property
    def sites_enabled(self) -> Path:
        """
        Directory holding the enabled virtual host files.

        Returns:
            The backend's sites-enabled directory.
        """
        return self.backend.sites_enabled

    # -- Service state -----------------------------------------------------

    def is_installed(self) -> bool:
        """
        Check whether the web server is installed.

        Returns:
            True when the backend binary is on PATH.
        """
        return self.runner.exists(self.backend.binary)

    def get_version(self) -> str | None:
        """
        Get the web server version.

        Returns:
            The version string, or None when it cannot be determined.
        """
        result = self._run(list(self.backend.version_argv), timeout=_CONTROL_TIMEOUT)
        # nginx prints its banner on stderr and apache on stdout; reading both
        # removes a per-backend special case that used to be wrong for one of
        # them after every refactor.
        match = self.backend.version_pattern.search(f"{result.stdout}\n{result.stderr}")
        return match.group(1) if match else None

    def http2_as_directive(self) -> bool:
        """
        Tell whether this web server is told HTTP/2 with ``http2 on;`` and not on the ``listen`` line.

        Every template, the monorepo deployer and the translation of another server's site ask
        this one answer, which is a decision of nginx's version (:mod:`noust.core.nginx_versions`).

        Returns:
            True for an nginx from 1.25.1; False for older ones, for one whose version cannot be
            read, and for Apache, which has no such line.
        """
        return self.backend.name == "nginx" and http2_is_a_directive(
            parse_version(self.get_version())
        )

    def is_running(self) -> bool:
        """
        Check whether the web server is currently running.

        Returns:
            True when the unit reports itself active.
        """
        result = self._run(
            ["systemctl", "is-active", self.backend.service], timeout=_CONTROL_TIMEOUT
        )
        return result.stdout.strip() == "active"

    def is_boot_enabled(self) -> bool:
        """
        Check whether the web server starts at boot.

        Returns:
            True when the unit is enabled.
        """
        result = self._run(
            ["systemctl", "is-enabled", self.backend.service], timeout=_CONTROL_TIMEOUT
        )
        return result.stdout.strip() == "enabled"

    def get_status(self) -> WebServerStatus:
        """
        Get the web server status.

        Returns:
            A record describing installation, version and unit state.
        """
        return WebServerStatus(
            name=self.backend.name,
            installed=self.is_installed(),
            version=self.get_version(),
            active=self.is_running(),
            enabled=self.is_boot_enabled(),
        )

    def test_config(self) -> bool:
        """
        Test the web server configuration syntax.

        Returns:
            True when the configuration is valid.
        """
        return self.config_errors() is None

    def config_errors(self) -> str | None:
        """
        Test the web server configuration and say what the server objected to.

        Returns:
            None when the configuration is valid; otherwise the server's own
            output, verbatim, which is what an operator fixing it needs.
        """
        result = self._run(list(self.backend.config_test_argv), timeout=_CONTROL_TIMEOUT)
        # apache2ctl exits non-zero on warnings it then describes as "Syntax OK".
        if result.success or "Syntax OK" in f"{result.stdout}\n{result.stderr}":
            return None
        output = "\n".join(stream for stream in (result.stderr, result.stdout) if stream.strip())
        return output or (
            f"{' '.join(self.backend.config_test_argv)} exited with status {result.exit_code}"
        )

    def reload(self) -> bool:
        """
        Reload the web server configuration.

        The syntax check runs first: reloading a broken configuration is how a
        deploy takes every other site on the box down with it.

        Returns:
            True when the reload succeeded.
        """
        if not self.test_config():
            self.logger.error(f"{self.backend.name} configuration test failed")
            return False

        reloaded = self._run(
            ["systemctl", "reload", self.backend.service], timeout=_CONTROL_TIMEOUT
        ).success
        if reloaded and self.backend.name == "nginx":
            # nginx has just opened the logs of any site it loaded; fail2ban reads the wildcard of
            # its jails' logpath only when a jail starts.
            from noust.managers.server.security_fail2ban import watch_new_web_logs

            watch_new_web_logs(self.runner)
        return reloaded

    def load_configuration(self) -> str | None:
        """
        Make the web server read its configuration, starting it when it is stopped.

        A reload is refused by a unit that is not running, and callers dropped the answer: a site
        written beside a web server nobody had started (the one a freed port was waiting for,
        after another panel's proxy was taken down) was reported created and served nothing.

        Returns:
            None when the web server is running the configuration; otherwise what it said,
            verbatim: the configuration test's output, or the unit's own journal.
        """
        if self.reload():
            return None
        errors = self.config_errors()
        if errors is not None:
            return errors
        if not self.is_running() and self.restart():
            return None
        return self._unit_output()

    def _unit_output(self) -> str:
        """
        Read the last lines the web server's unit logged, which say why it would not (re)start.

        Returns:
            The journal's tail, or a sentence naming the unit when the journal says nothing.
        """
        result = self._run(
            ["journalctl", "-u", self.backend.service, "-n", "10", "--no-pager", "-o", "cat"],
            timeout=_CONTROL_TIMEOUT,
        )
        return (
            result.stdout.strip()
            or result.stderr.strip()
            or f"{self.backend.service} would not load the configuration and logged nothing"
        )

    def restart(self) -> bool:
        """
        Restart the web server.

        Returns:
            True when the restart succeeded.
        """
        return self._run(
            ["systemctl", "restart", self.backend.service], timeout=_CONTROL_TIMEOUT
        ).success

    def enable_module(self, module: str) -> bool:
        """
        Enable a web server module.

        Args:
            module: Module name.

        Returns:
            True when the module was enabled. False when the backend has no
            runtime module system, as with nginx, where modules are compiled in.
        """
        program = self.backend.module_enable_program
        if program is None:
            self.logger.debug(f"{self.backend.name} has no runtime modules; ignoring {module}")
            return False
        return self._run([program, module], timeout=_CONTROL_TIMEOUT).success

    # -- Paths -------------------------------------------------------------

    def config_path(self, domain: str) -> Path:
        """
        Resolve the configuration file a domain maps to.

        This is the only place a domain becomes a path, and it is where the
        domain is checked. Noust writes these files as root, so a name carrying a
        slash, a newline or a ``..`` segment is an arbitrary file write; the
        allowlist rejects it before it reaches the filesystem, and
        :func:`resolve_within` catches the case where the name is clean but a
        symlink in the directory is not.

        The file is named after the domain unless the application recorded
        another name (:func:`site_name_for`): an operator's site called
        ``proggest`` for ``proggest.es``. The recorded name is checked as
        strictly as a domain, because it comes from a table that something
        other than this code can write.

        Args:
            domain: Domain name.

        Returns:
            The absolute path of the virtual host file.

        Raises:
            DomainError: When the domain is not a valid domain name.
            ValidationError: When the resulting file name is not a single, inert
                path component, including a recorded site name that is not one.
            SecurityError: When the path escapes the configuration directory.
        """
        candidate = domain.strip().lower()
        valid, reason = is_valid_domain(candidate)
        if not valid:
            raise DomainError(
                f"Invalid domain: {domain!r}",
                details=(
                    f"{reason}. A domain becomes the name of a file in "
                    f"{self.backend.sites_available}, so only letters, digits, "
                    "hyphens and dots are accepted."
                ),
            )

        name = site_name_for(candidate, store=self.store)
        try:
            filename = validate_filename(f"{name}{self.backend.config_suffix}")
        except ValidationError as exc:
            if name == candidate:
                raise
            raise ValidationError(
                f"The site name recorded for {candidate} is not a file name: {name!r}",
                details=(
                    f"A site name is a file in {self.backend.sites_available}: letters, "
                    "digits, hyphens and dots, starting with a letter or a digit."
                ),
                field="site_name",
            ) from exc
        return resolve_within(self.backend.sites_available, filename)

    def _link_path(self, domain: str) -> Path:
        """
        Resolve the enabled-site path a domain maps to.

        Unlike :meth:`config_path` this does not go through
        :func:`resolve_within`: the entry in ``sites-enabled`` is a symlink whose
        whole purpose is to point at another directory, so resolving it and
        demanding that it stay inside would reject every correctly enabled site.
        The safety comes from the name, which :meth:`config_path` has already
        validated as a single inert path component.

        Args:
            domain: Domain name.

        Returns:
            The absolute path inside the enabled-sites directory.

        Raises:
            DomainError: When the domain is not a valid domain name.
        """
        return self.backend.sites_enabled / self.config_path(domain).name

    def site_exists(self, domain: str) -> bool:
        """
        Check whether a site configuration exists.

        Args:
            domain: Domain name.

        Returns:
            True when the configuration file is present.
        """
        return self.config_path(domain).exists()

    def site_is_noust(self, domain: str) -> bool:
        """
        Report whether a site's configuration is one Noust wrote.

        A file without the marker is the operator's own (a repository's
        ``deploy/nginx.conf`` copied in, a hand-written site), which a deploy
        must not replace with its template.

        Args:
            domain: Domain name.

        Returns:
            True when the file exists and carries "Generated by Noust" (or the marker of before 3.0).
        """
        try:
            head = self.config_path(domain).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return _is_noust_text(head)

    def site_enabled(self, domain: str) -> bool:
        """
        Check whether a site is enabled.

        Args:
            domain: Domain name.

        Returns:
            True when the site is enabled.
        """
        link = self._link_path(domain)
        # A dangling symlink is still an enabled site as far as the web server
        # is concerned, and Path.exists() follows the link, so it would say no.
        return link.exists() or link.is_symlink()

    def list_sites(self) -> list[SiteInfo]:
        """
        List the sites this backend serves.

        Returns:
            One record per virtual host file Noust considers its own, in a stable
            alphabetical order.
        """
        sites: list[SiteInfo] = []
        if not self.sites_available.exists():
            return sites

        suffix = self.backend.config_suffix
        for config_file in sorted(self.sites_available.iterdir()):
            if not config_file.is_file():
                continue
            if suffix and config_file.suffix != suffix:
                continue
            domain = config_file.name[: -len(suffix)] if suffix else config_file.name
            if domain in self.backend.default_site_names or domain in INTERNAL_SITES:
                continue
            link = self.sites_enabled / config_file.name
            sites.append(
                SiteInfo(
                    domain=domain,
                    enabled=link.exists() or link.is_symlink(),
                    config_path=str(config_file),
                    webserver=self.backend.name,
                )
            )
        return sites

    # -- Rendering ---------------------------------------------------------

    def build_context(
        self, domain: str, context: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        Merge caller-supplied template variables over the defaults.

        Args:
            domain: Domain name.
            context: Caller overrides.

        Returns:
            The full template context.
        """
        ctx: dict[str, Any] = {
            "domain": domain,
            "port": DEFAULT_PROXY_PORT,
            "app_path": f"/var/www/apps/{domain}",
            "ssl": False,
            "ssl_certificate": f"/etc/letsencrypt/live/{domain}/fullchain.pem",
            "ssl_certificate_key": f"/etc/letsencrypt/live/{domain}/privkey.pem",
            "hsts": hsts_header(self.config),
        }
        if context:
            ctx.update(context)
        # Asked of the server once per write: a context that already carries the answer (the
        # site is rendered again from the one that was built) keeps it.
        if "http2_separate" not in ctx:
            ctx["http2_separate"] = self.http2_as_directive()

        # ``server_names`` is what nginx is given verbatim; apache needs the
        # same list split into its ServerName and its ServerAliases, so both
        # are derived here from the one value rather than passed separately
        # and left to disagree.
        served = str(ctx.get("server_names") or domain).split()
        ctx["server_names"] = " ".join(served)
        # Apache names a virtual host by its first name. That is the domain
        # unless the site's canonical spelling is the other one (www).
        ctx["server_primary"] = domain if domain in served else served[0]
        ctx["server_aliases"] = [name for name in served if name != ctx["server_primary"]]
        # A name that is served and redirected at once would be two server
        # blocks claiming it; serving it is what the operator can see working.
        ctx["redirect_domains"] = [
            name for name in ctx.get("redirect_domains") or [] if name not in served
        ]
        # Every server block pair a template writes: the application's own names, then one
        # for each group the store set apart (a name proxied to a port of its own, a name
        # that holds a certificate of its own), each with the certificate it presents. The
        # one place that turns the extra groups into what the templates loop over, so no
        # template works out for itself which names go where.
        ctx["servers"] = [
            {
                "names": ctx["server_names"],
                "primary": ctx["server_primary"],
                "aliases": ctx["server_aliases"],
                "port": None,
                "ssl_certificate": ctx["ssl_certificate"],
                "ssl_certificate_key": ctx["ssl_certificate_key"],
            },
            *(self._extra_server(entry, ctx) for entry in ctx.get("extra_servers") or []),
        ]
        for key, value in self._policy_variables(domain, ctx).items():
            ctx.setdefault(key, value)
        return ctx

    @staticmethod
    def _extra_server(entry: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any]:
        """
        Shape one group of names set apart from the application's own.

        Args:
            entry: ``names`` (space separated), and optionally ``port`` and the paths of the
                certificate this group presents.
            ctx: The context built so far, whose certificate a group without one presents.

        Returns:
            What a template reads of a server: its names (and the first as its main one),
            the port it proxies to (None for the application's), and its certificate.
        """
        names = str(entry["names"]).split()
        return {
            "names": " ".join(names),
            "primary": names[0],
            "aliases": names[1:],
            "port": entry.get("port"),
            "ssl_certificate": entry.get("ssl_certificate") or ctx["ssl_certificate"],
            "ssl_certificate_key": entry.get("ssl_certificate_key") or ctx["ssl_certificate_key"],
        }

    def _policy_variables(self, domain: str, ctx: Mapping[str, Any]) -> dict[str, Any]:
        """
        Work out what a site's policy adds to its template context.

        The one place the policy reaches a configuration file: the deployer, the
        certificate step, the domain endpoints and the site editor's templates
        all write the same site, and one that rendered without it would
        silently undo the password, the address list or the headers.

        Args:
            domain: Domain of the site being written.
            ctx: The context built so far (``ssl``, ``hsts`` and the headers an
                ``noust.nginx.yaml`` set).

        Returns:
            ``policy``, ``policy_zones``, ``policy_maps`` and ``response_headers``; the defaults
            when the domain has no policy or the store cannot be read, which is
            reported.
        """
        try:
            policy = self.policies.get(domain)
        except (NoustError, sqlite3.Error) as exc:
            # A rehearsal on a machine with no database yet has no policy to read.
            self.logger.warning(f"Could not read the policy of {domain}: {exc}")
            policy = SitePolicy()
        policy = self._with_preview_rules(domain, policy)
        headers = response_headers(
            policy,
            base=ctx.get("security_headers"),
            hsts=str(ctx.get("hsts") or ""),
            ssl=bool(ctx.get("ssl")),
        )
        certificates = None
        if policy.client_certs:
            from noust.managers.client_certs import ClientCertificates

            certificates = ClientCertificates().context(domain)
        variables = policy_context(
            policy,
            domain=domain,
            conf_root=self.backend.sites_available.parent,
            kind=self.backend.name,
            site_headers=dict(headers),
            client_certs=certificates,
        )
        variables["response_headers"] = headers
        return variables

    def _with_preview_rules(self, domain: str, policy: SitePolicy) -> SitePolicy:
        """
        Add what the previews of an application are told to a preview's policy.

        A preview is a throwaway copy of an application: a search engine that indexes
        one makes a duplicate of the site that outlives it. Unless the application
        turned it off, its previews send ``X-Robots-Tag: noindex``.

        Args:
            domain: Domain of the site being written.
            policy: Its own policy.

        Returns:
            The policy, with ``noindex`` when the site is a preview that must have it.
        """
        if policy.noindex:
            return policy
        try:
            # The application's own row first: nearly every site written is not a preview,
            # and that one read is all it costs.
            app = self.store.get_app(domain)
            if app is None or not app.preview_parent:
                return policy
            noindex = PreviewStore(self.store).noindex_for(domain)
        except (NoustError, sqlite3.Error) as exc:
            # A rehearsal on a machine with no database yet has no previews to ask.
            self.logger.debug(f"Could not tell whether {domain} is a preview: {exc}")
            return policy
        return replace(policy, noindex=True) if noindex else policy

    def _check_names(self, ctx: Mapping[str, Any]) -> None:
        """
        Refuse a context naming anything that is not a domain.

        Every name lands in a ``server_name``, ``ServerAlias`` or redirect
        target directive of a file written as root, where a ``;`` or a newline
        ends the directive and starts one of the caller's choosing. The primary
        has always been checked by :meth:`config_path`; this checks the rest.

        Args:
            ctx: The full template context.

        Raises:
            DomainError: When a served or redirected name is not a domain.
        """
        # build_context already rejoined server_names on single spaces, so a
        # newline in it can no longer end a directive; what is left to refuse
        # is a token that is not a domain, such as ``evil.com;``.
        apart = [
            name for group in ctx.get("extra_servers") or [] for name in str(group["names"]).split()
        ]
        for name in [*ctx["server_names"].split(), *ctx["redirect_domains"], *apart]:
            valid, reason = is_valid_server_name(name)
            if not valid or name != name.strip():
                raise DomainError(
                    f"Invalid domain in the configuration of {ctx['domain']}: {name!r}",
                    details=f"{reason or 'Surrounding whitespace'}. Every name a site "
                    "answers on becomes a directive in its configuration file.",
                )

    def render_config(
        self,
        domain: str,
        template: str = "proxy",
        context: Mapping[str, Any] | None = None,
    ) -> str:
        """
        Render a virtual host configuration without writing anything.

        Rendering is separated from writing so the output can be asserted on in
        a test, which is what makes the templates reviewable at all.

        Args:
            domain: Domain name.
            template: Template name, without the ``.conf.j2`` suffix.
            context: Template variables, merged over the defaults.

        Returns:
            The rendered configuration.

        Raises:
            DomainError: When the domain is not a valid domain name.
            TemplateError: When the template is missing or fails to render.
        """
        # Validating here as well as in config_path keeps a caller that only
        # renders from smuggling a newline into a server_name directive.
        self.config_path(domain)
        ctx = self.build_context(domain, context)
        self._check_names(ctx)

        try:
            template_obj = self.jinja_env.get_template(f"{template}.conf.j2")
            return template_obj.render(**ctx)
        except TemplateNotFound as exc:
            raise TemplateError(
                f"Template not found: {template}.conf.j2",
                details=(
                    f"Available {self.backend.name} templates: "
                    f"{', '.join(self.list_templates()) or 'none'}."
                ),
            ) from exc
        except JinjaTemplateError as exc:
            raise TemplateError(
                f"Template rendering failed: {exc}",
                details=f"Template {template}.conf.j2 for {domain}.",
            ) from exc

    def list_templates(self) -> list[str]:
        """
        List the template names this backend offers.

        Returns:
            Template names without the ``.conf.j2`` suffix, sorted.
        """
        return sorted(
            name.removesuffix(".conf.j2")
            for name in self.jinja_env.list_templates()
            if name.endswith(".conf.j2")
        )

    # -- Site lifecycle ----------------------------------------------------

    def create_site(
        self,
        domain: str,
        template: str = "proxy",
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """
        Create a virtual host configuration.

        Args:
            domain: Domain name.
            template: Template name, without the ``.conf.j2`` suffix.
            context: Template variables, merged over the defaults.

        Returns:
            True when the configuration was written.

        Raises:
            NginxError: When an nginx site already exists or cannot be written.
            ApacheError: When an apache site already exists or cannot be
                written.
            DomainError: When the domain is not a valid domain name.
            DomainConflictError: When the domain is another application's
                alias or redirect.
            TemplateError: When the template is missing or fails to render.
        """
        require_server_role("sites")
        if self.site_exists(domain):
            raise self.backend.error(
                f"Site already exists: {domain}",
                details=f"Use update_site() to change {self.config_path(domain)}.",
            )

        # A name that is another application's alias or redirect is already
        # in that application's server blocks; a second site claiming it is a
        # conflict nginx settles by file order, with a warning nobody reads.
        try:
            owner = self.store.domain_owner(domain.strip().lower())
        except (NoustError, sqlite3.Error) as exc:
            # No store to ask - a rehearsal on a machine that has none yet.
            self.logger.debug(f"Could not check who owns {domain}: {exc}")
            owner = None
        if owner is not None and owner[1] != DomainKind.PRIMARY.value:
            raise NoustStore.conflict(domain.strip().lower(), owner)

        for module in self.backend.required_modules:
            self.enable_module(module)

        return self._write_site(domain, template, context)

    def update_site(
        self,
        domain: str,
        template: str = "proxy",
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """
        Rewrite an existing virtual host configuration in place.

        The file is replaced atomically and the symlink is left alone, so a site
        is never briefly missing from the web server. The previous implementation
        deleted the site and recreated it, which also dropped its store record
        and its enabled state on the way through.

        Args:
            domain: Domain name.
            template: Template name, without the ``.conf.j2`` suffix.
            context: Template variables, merged over the defaults.

        Returns:
            True when the configuration was rewritten.

        Raises:
            NginxError: When the nginx site does not exist.
            ApacheError: When the apache site does not exist.
            DomainError: When the domain is not a valid domain name.
            TemplateError: When the template is missing or fails to render.
        """
        require_server_role("sites")
        if not self.site_exists(domain):
            raise self.backend.error(
                f"Site does not exist: {domain}",
                details="Create it first with create_site().",
            )

        return self._write_site(domain, template, context)

    def _write_site(
        self,
        domain: str,
        template: str,
        context: Mapping[str, Any] | None,
    ) -> bool:
        """
        Render a configuration and put it on disk atomically.

        Args:
            domain: Domain name.
            template: Template name.
            context: Template variables.

        Returns:
            True when the file was written.

        Raises:
            NginxError: When the nginx configuration cannot be written.
            ApacheError: When the apache configuration cannot be written.
        """
        config_path = self.config_path(domain)
        names = self._application_names(domain.strip().lower(), template)
        upstream = self._upstream_context(domain.strip().lower())
        served = self._certificate_context(domain.strip().lower())
        ctx = self.build_context(domain, {**(context or {}), **names, **upstream, **served})
        # The accounts file the policy points at is derived from the store each
        # time, before the site that names it: a site never refers to a stale one.
        self._sync_access(domain.strip().lower(), ctx)
        content = self.render_config(domain, template, ctx)
        for module in self.backend.template_modules.get(template, ()):
            self.enable_module(module)

        key = domain.strip().lower()
        if not self._rehearsing():
            # What is on disk and is not what Noust last wrote is a hand edit this write is
            # about to replace: it is kept, so a deploy never loses it for good.
            self.history.about_to_overwrite(key, _existing_text(config_path))
        try:
            # The seam writes through a sibling and renames, so a reload racing
            # this call sees either the old file or the new one, never half of
            # one - and a rehearsal writes neither, including the sibling.
            self.fs.write_text(config_path, content, mode=_CONFIG_MODE)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to write configuration: {config_path}",
                details=str(exc),
            ) from exc
        if not self._rehearsing():
            self.history.written(key, content, source="generated")

        self._record_site(domain, config_path, ctx)
        self.logger.debug(f"Wrote site configuration: {config_path}")
        return True

    def _certificate_context(self, domain: str) -> dict[str, Any]:
        """
        Name the certificate files of an application whose site does not serve its own lineage.

        The deployer, the certificate step, the domain endpoints and the uploads all
        write the same site; the choice of certificate is read here, in the one place
        they meet, so a redeploy cannot put the lineage back over an uploaded certificate.

        Args:
            domain: Domain of the site being written.

        Returns:
            ``ssl_certificate`` and ``ssl_certificate_key`` for an uploaded certificate
            or a shared lineage; empty for the lineage under the domain's own name, and
            for a store that cannot be read, which is reported.
        """
        try:
            served = self.store.get_served_certificate(domain)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.warning(f"Could not read the certificate of {domain}: {exc}")
            return {}
        if served is None:
            return {}
        source, name = served
        chain, key = served_files(domain, source, name, CertManager.LETSENCRYPT_DIR / "live")
        return {"ssl_certificate": str(chain), "ssl_certificate_key": str(key)}

    def _sync_access(self, domain: str, ctx: Mapping[str, Any]) -> None:
        """
        Put the files and modules a site's access policy needs in place.

        Args:
            domain: Domain of the site being written.
            ctx: Its template context, whose ``policy`` says what is needed.

        Raises:
            ValidationError: The policy asks for a password and has no accounts.
            NginxError: The account file cannot be written (nginx).
            ApacheError: The account file cannot be written (apache).
        """
        conf_root = self.backend.sites_available.parent
        try:
            self.policies.sync_auth_file(domain, conf_root, self.backend.name)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to write the accounts of {domain}",
                details=str(exc),
            ) from exc
        policy = ctx.get("policy") or {}
        if self.backend.module_enable_program is None:
            return
        needed = []
        if policy.get("auth"):
            needed += ["auth_basic", "authn_file", "authz_user"]
        if policy.get("real_ip"):
            needed.append("remoteip")
        for module in needed:
            self.enable_module(module)

    def _application_names(self, domain: str, template: str = "proxy") -> dict[str, Any]:
        """
        Read the names an application's site answers on, from the store.

        This is the one place those names reach a configuration file. The
        deployer, the certificate step and the site endpoints all rewrite the
        same vhost; if each brought its own list, whichever ran last would
        decide which aliases survive, and a redeploy that knew nothing about
        domains would quietly drop them all.

        A name that holds a certificate of its own (``domains.certificate``) is set apart
        like one proxied to a port of its own: a server block pair of its own, presenting its
        own lineage, and the shared block no longer claims it. It is set apart only once that
        lineage is on disk, so a name whose order failed, or has not run yet, goes on being
        served with the shared certificate instead of with a file the web server cannot open.

        Args:
            domain: Domain of the site being written.
            template: The template it is rendered with. A monorepo's has its own server blocks
                per workspace and one certificate, so no name is set apart from it.

        Returns:
            ``server_names``, ``extra_servers``, ``redirect_domains`` and
            ``redirect_certificates`` for the template when the domain is an application's,
            overriding whatever the caller passed; empty for a site that is no application's,
            which keeps the names it was given (``noust site create --www``), and for a store
            that cannot be read, which is reported.
        """
        try:
            records = self.store.list_domains(domain, include_disabled=False)
            canonical = self.policies.get(domain).canonical
        except (NoustError, sqlite3.Error) as exc:
            # A rehearsal on a machine with no database yet has no rows to
            # read; anything worse has already failed whoever called this.
            self.logger.warning(f"Could not read the domains of {domain}: {exc}")
            return {}
        if not records:
            return {}
        names = site_names(domain, records, canonical)
        own = (
            {}
            if template in _TEMPLATES_WITH_ONE_CERTIFICATE
            else self._own_certificates(records, names, canonical)
        )
        main = [name for name in names.served if name not in names.ports and name not in own]
        if not main:
            # Nothing would answer on the application's own block: the names stay together.
            own = {}
            main = [name for name in names.served if name not in names.ports]
        apart: dict[tuple[int, str], list[str]] = {}
        for name in names.served:
            if name in main:
                continue
            port = names.ports.get(name)
            apart.setdefault((port or 0, name if name in own else ""), []).append(name)
        extra = []
        for (port, owner), group in sorted(apart.items()):
            entry: dict[str, Any] = {"names": " ".join(group), "port": port or None}
            if owner:
                entry.update(own[owner])
            extra.append(entry)
        return {
            # A name proxied to a port of its own, or holding a certificate of its own, is
            # served by a server block of its own, so the main one does not claim it too.
            "server_names": " ".join(main),
            "extra_servers": extra,
            "redirect_domains": list(names.redirects),
            "redirect_certificates": {name: own[name] for name in names.redirects if name in own},
            # Where the redirects go: the primary, or its www spelling when
            # that is the canonical one.
            "redirect_target": names.target,
        }

    def _own_certificates(
        self, records: Sequence[Any], names: Any, canonical: str
    ) -> dict[str, dict[str, str]]:
        """
        Find the names that hold a certificate of their own, and say which files present it.

        Args:
            records: The application's domain rows that are switched on.
            names: What the site answers on and redirects (:func:`site_names`).
            canonical: The policy's choice of spelling, ``www``, ``apex`` or empty.

        Returns:
            For each served or redirected name that asked for one and whose lineage is on
            disk, ``ssl_certificate`` and ``ssl_certificate_key``. The canonical spelling and
            the one that redirects to it are served together and keep the shared certificate.
        """
        together = {names.target}
        if canonical:
            together.add(counterpart(names.target))
        live = CertManager.LETSENCRYPT_DIR / "live"
        found: dict[str, dict[str, str]] = {}
        for record in records:
            if record.certificate != OWN or record.domain in together:
                continue
            base = live / lineage_name(record.domain)
            if not (base / "fullchain.pem").is_file():
                continue
            found[record.domain] = {
                "ssl_certificate": str(base / "fullchain.pem"),
                "ssl_certificate_key": str(base / "privkey.pem"),
            }
        return found

    def _upstream_context(self, domain: str) -> dict[str, Any]:
        """
        Say whether an application's site proxies to its blue/green upstream.

        The one place that decides it, from the store, for the same reason
        :meth:`_application_names` reads the names there: the deployer, the
        certificate step, the domain endpoints and the mode switch all
        rewrite the same site, and one of them rendering the direct
        ``proxy_pass`` would silently undo the mode. Only the proxy template
        uses these variables; every other site renders exactly as before.

        Args:
            domain: Domain of the site being written.

        Returns:
            ``upstream_name`` and ``upstream_file`` when the domain is an
            application in zero-downtime mode on this backend and its
            upstream file is in place; empty otherwise, including for a store
            that cannot be read. The file is looked at first: a site that
            includes a file that is not there is one nginx refuses, and the
            common case (no such file) then costs no query at all.
        """
        if self.backend.upstreams_dir is None or not is_valid_domain(domain)[0]:
            return {}
        path = self.upstream_path(domain)
        if path.is_symlink() or not path.is_file():
            return {}
        try:
            app = self.store.get_app(domain)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not read {domain} from the store: {exc}")
            return {}
        # A Compose stack's relay writes per-service servers files of its own.
        if app is None or not (runs_as_instances(app) or self._scaled_out(domain)):
            return {}
        return {
            "upstream_name": self._upstream_name_in_force(domain),
            "upstream_file": str(self.upstream_path(domain)),
        }

    def _scaled_out(self, domain: str) -> bool:
        """
        Tell whether an application runs copies of its web process beside its own unit.

        Args:
            domain: The application's domain.

        Returns:
            True when some copy runs, so the site balances over the upstream.
        """
        from noust.core.app_replica_store import get_record

        try:
            record = get_record(domain, store=self.store)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not read the copies of {domain}: {exc}")
            return False
        return record is not None and record.running > 0

    # -- Blue/green upstreams ----------------------------------------------

    def _upstreams_dir(self) -> Path:
        """
        Return the directory of the upstream files.

        Returns:
            The backend's directory.

        Raises:
            SiteError: The backend has none (apache): blue/green is nginx-only.
        """
        if self.backend.upstreams_dir is None:
            raise self.backend.error(
                f"{self.backend.name} has no blue/green upstreams",
                details="Zero-downtime activation is nginx-only.",
            )
        return self.backend.upstreams_dir

    def upstream_name(self, domain: str) -> str:
        """
        Name the upstream block an application's instances are written under.

        Args:
            domain: The application's domain.

        Returns:
            ``noust_bg_`` and the application name with underscores, a valid
            nginx identifier that no other site uses.
        """
        self.config_path(domain)
        return UPSTREAM_PREFIX + self._upstream_suffix(domain)

    @staticmethod
    def _upstream_suffix(domain: str) -> str:
        """
        Name what follows the prefix of an application's upstream.

        Args:
            domain: The application's domain.

        Returns:
            The application's name with underscores.
        """
        return domain_to_app_name(domain.strip().lower()).replace("-", "_")

    def _upstream_name_in_force(self, domain: str) -> str:
        """
        Name the upstream the application's files define right now.

        A site that is rendered again has to say what the upstream file on disk says, whichever
        name that is, or nginx would be given a name nothing defines. The file is rewritten, and
        the name with it, the next time the instance that serves changes
        (:meth:`write_upstream`).

        Args:
            domain: The application's domain.

        Returns:
            The name the upstream file defines, else the one a new file would get.
        """
        defined = defined_names(self.read_upstream(domain) or "")
        return defined[0] if len(defined) == 1 else self.upstream_name(domain)

    def _upstream_alias(self, domain: str) -> str | None:
        """
        Name the old upstream that has to stay defined beside the new one.

        Args:
            domain: The application's domain.

        Returns:
            The name from before 4.0 while a site somebody else wrote names it, else None.
        """
        return alias_for(self, self._upstream_suffix(domain))

    def upstream_path(self, domain: str) -> Path:
        """
        Return the file that names the instance serving an application.

        Args:
            domain: The application's domain, validated before it becomes a path.

        Returns:
            ``<upstreams dir>/<app name>.conf``.

        Raises:
            DomainError: When the domain is not a valid domain name.
            SiteError: The backend has no upstreams.
        """
        self.config_path(domain)
        return self._upstreams_dir() / f"{domain_to_app_name(domain.strip().lower())}.conf"

    def render_upstream(self, domain: str, port: int | Sequence[int]) -> str:
        """
        Render the upstream file of an application.

        Args:
            domain: The application's domain.
            port: The port of the instance that serves, or the ports of the copies
                of its web process that share the traffic.

        Returns:
            The file's content: one upstream with one server on loopback for each
            port. Several are balanced by connections, and a copy that fails twice
            is left out for five seconds, so one that restarts does not cost requests.
        """
        if not isinstance(port, int):
            servers = "".join(
                f"    server 127.0.0.1:{int(each)} max_fails=2 fail_timeout=5s;\n" for each in port
            )
            header = (
                f"# Upstream of {domain.strip().lower()}: the copies of its web process\n"
                f"# {paths.UNIT_MARKER}; rewritten when the copies change.\n"
            )
            body = f"    least_conn;\n{servers}"
        else:
            header = (
                f"# Upstream of {domain.strip().lower()}: the blue/green instance that serves\n"
                f"# {paths.UNIT_MARKER}; rewritten on every activation.\n"
            )
            body = f"    server 127.0.0.1:{int(port)};\n"
        text = f"{header}upstream {self.upstream_name(domain)} {{\n{body}}}\n"
        alias = self._upstream_alias(domain)
        if alias is not None:
            # A site somebody else wrote names the upstream by its old name: it stays valid
            # until the operator changes the line, whenever that is.
            text += f"\n{ALIAS_COMMENT}\nupstream {alias} {{\n{body}}}\n"
        return text

    def read_upstream(self, domain: str) -> str | None:
        """
        Read the upstream file of an application as it is on disk.

        Args:
            domain: The application's domain.

        Returns:
            Its content, or None when there is none.
        """
        path = self.upstream_path(domain)
        if path.is_symlink() or not path.is_file():
            return None
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            self.logger.debug(f"Could not read {path}: {exc}")
            return None

    def upstream_port(self, domain: str) -> int | None:
        """
        Read which port the upstream of an application points at.

        Args:
            domain: The application's domain.

        Returns:
            The port nginx proxies to, or None when there is no upstream file
            or it names no loopback server.
        """
        content = self.read_upstream(domain)
        if content is None:
            return None
        match = re.search(r"^\s*server\s+127\.0\.0\.1:(\d+)\b", content, re.MULTILINE)
        return int(match.group(1)) if match else None

    def write_upstream(self, domain: str, port: int | Sequence[int]) -> str | None:
        """
        Point an application's upstream at one port, or at the copies of its web process.

        Nothing is reloaded: the caller tests the configuration and reloads,
        and puts the previous content back with :meth:`restore_upstream`
        when the test fails.

        Args:
            domain: The application's domain.
            port: The port of the instance that is to serve, or the ports of every
                copy that is.

        Returns:
            The previous content, or None when there was no file.

        Raises:
            SiteError: The file could not be written, or a symlink stands
                where it goes (a write through it would land anywhere).
        """
        require_server_role("sites")
        path = self.upstream_path(domain)
        if path.is_symlink() or (path.parent.exists() and path.parent.is_symlink()):
            raise self.backend.error(
                f"Refusing to write {path}: it is a symlink",
                details=f"Remove the link; Noust writes the upstream of {domain} itself.",
            )
        previous = self.read_upstream(domain)
        # The application's own site names the upstream too: both change in this write, and
        # the caller tests the configuration and puts both back if nginx refuses.
        site_before = self._rename_site_upstream(domain, previous)
        try:
            self.fs.make_dir(path.parent)
            self.fs.write_text(path, self.render_upstream(domain, port), mode=_CONFIG_MODE)
        except OSError as exc:
            if site_before is not None:
                self._write_site_text(domain, site_before)
            raise self.backend.error(
                f"Failed to write the upstream of {domain}: {path}", details=str(exc)
            ) from exc
        if previous is None:
            return None
        return UpstreamBackup(previous, site_before)

    def _rename_site_upstream(self, domain: str, previous: str | None) -> str | None:
        """
        Rename the upstream in the application's own site when the file is about to change it.

        Args:
            domain: The application's domain.
            previous: The upstream file as it is.

        Returns:
            The site's text before the rename, or None when nothing was renamed (the name
            stays, there is no site of Noust's, or it does not carry the old name).
        """
        defined = defined_names(previous or "")
        if len(defined) != 1:
            return None
        current, target = defined[0], self.upstream_name(domain)
        if current == target:
            return None
        text = self.get_site_config(domain)
        if text is None or not paths.carries_unit_marker(text[:_MARKER_WINDOW]):
            return None
        renamed = renamed_text(text, current, target)
        if renamed == text:
            return None
        self._write_site_text(domain, text=renamed)
        return text

    def _write_site_text(self, domain: str, text: str) -> None:
        """
        Write the text of the application's site, wherever it lives.

        Args:
            domain: The application's domain.
            text: The new text.

        Raises:
            SiteError: The site could not be written.
        """
        path = self.config_path(domain)
        try:
            self.fs.write_text(path, text, mode=_CONFIG_MODE)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to write the site of {domain}: {path}", details=str(exc)
            ) from exc

    def restore_upstream(self, domain: str, previous: str | None) -> None:
        """
        Put an upstream file back as it was.

        Args:
            domain: The application's domain.
            previous: What :meth:`write_upstream` returned: the old content,
                or None to remove the file.

        Raises:
            SiteError: The file could not be written or removed.
        """
        path = self.upstream_path(domain)
        try:
            if previous is None:
                self.fs.remove(path, missing_ok=True)
            else:
                self.fs.write_text(path, str(previous), mode=_CONFIG_MODE)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to restore the upstream of {domain}: {path}", details=str(exc)
            ) from exc
        site_before = getattr(previous, "site", None)
        if site_before is not None:
            self._write_site_text(domain, site_before)

    def _remove_servers_files(self, domain: str) -> None:
        """
        Remove the servers files of an application whose site is gone.

        Tidying up is not a reason to fail a deletion that has already removed
        the site, and skipping the reload that follows it would leave nginx
        serving the site that was just deleted, so a refusal is logged.

        Args:
            domain: The application's domain.
        """
        if self.backend.upstreams_dir is None:
            return
        app_name = domain_to_app_name(domain.strip().lower())
        # Most sites never had any; looking first keeps their deletion free of
        # the validation (and its warning) for a name that is not an app's.
        if not os.path.lexists(self.backend.upstreams_dir / app_name):
            return
        try:
            remove_servers(app_name, upstreams_dir=self.backend.upstreams_dir)
        except NoustError as exc:
            self.logger.warning(f"Left the servers files of {domain} in place: {exc}")

    def remove_upstream(self, domain: str) -> bool:
        """
        Remove an application's upstream file, if it has one.

        Call it only once no site includes it any more: nginx refuses a
        configuration that includes a file that is not there.

        Args:
            domain: The application's domain.

        Returns:
            True when a file was removed.
        """
        if self.backend.upstreams_dir is None:
            return False
        path = self.upstream_path(domain)
        if not os.path.lexists(path):
            return False
        try:
            self.fs.remove(path, missing_ok=True)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to remove the upstream of {domain}: {path}", details=str(exc)
            ) from exc
        return True

    def _record_site(self, domain: str, config_path: Path, ctx: Mapping[str, Any]) -> None:
        """
        Register or refresh the site in the store.

        The store is a cache of what is on disk, so a failure to update it is
        logged and swallowed: the configuration file is the source of truth and
        it has already been written.

        Args:
            domain: Domain name.
            config_path: Path of the configuration file.
            ctx: The template context the file was rendered from.
        """
        ssl_enabled = bool(ctx.get("ssl", False))
        proxy_port = _as_port(ctx.get("port"))
        certificate = (
            str(ctx["ssl_certificate"]) if ssl_enabled and ctx.get("ssl_certificate") else None
        )
        key = (
            str(ctx["ssl_certificate_key"])
            if ssl_enabled and ctx.get("ssl_certificate_key")
            else None
        )

        try:
            existing = self.store.get_site(domain)
            if existing is not None:
                existing.webserver = self.backend.webserver_record
                existing.config_path = str(config_path)
                existing.proxy_port = proxy_port
                existing.ssl_enabled = ssl_enabled
                existing.ssl_certificate = certificate
                existing.ssl_key = key
                self.store.update_site(existing)
                return

            self.store.create_site(
                Site(
                    domain=domain,
                    webserver=self.backend.webserver_record,
                    config_path=str(config_path),
                    proxy_port=proxy_port,
                    ssl_enabled=ssl_enabled,
                    ssl_certificate=certificate,
                    ssl_key=key,
                    enabled=self.site_enabled(domain),
                )
            )
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not register site in store: {exc}")

    def enable_site(self, domain: str) -> bool:
        """
        Enable a site.

        Args:
            domain: Domain name.

        Returns:
            True when the site is enabled, including when it already was.

        Raises:
            NginxError: When the nginx site does not exist or cannot be enabled.
            ApacheError: When the apache site does not exist or cannot be
                enabled.
        """
        require_server_role("sites")
        if not self.site_exists(domain):
            raise self.backend.error(
                f"Site does not exist: {domain}",
                details=f"Expected {self.config_path(domain)}.",
            )

        if self.site_enabled(domain):
            self.logger.debug(f"Site already enabled: {domain}")
            return True

        link = self._link_path(domain)
        program = self.backend.enable_site_program
        if program is None:
            try:
                self.fs.make_dir(link.parent)
                self.fs.symlink(self.config_path(domain), link)
            except OSError as exc:
                raise self.backend.error(
                    f"Failed to enable site: {domain}",
                    details=str(exc),
                ) from exc
        else:
            result = self._run([program, link.name], timeout=_CONTROL_TIMEOUT)
            if not result.success:
                raise self.backend.error(
                    f"Failed to enable site: {domain}",
                    details=result.stderr or result.stdout,
                )

        self._record_enabled(domain, True)
        self.logger.debug(f"Enabled site: {domain}")
        return True

    def disable_site(self, domain: str) -> bool:
        """
        Disable a site.

        Args:
            domain: Domain name.

        Returns:
            True when the site is disabled, including when it already was.

        Raises:
            NginxError: When the nginx site cannot be disabled.
            ApacheError: When the apache site cannot be disabled.
        """
        if not self.site_enabled(domain):
            self.logger.debug(f"Site already disabled: {domain}")
            return True

        link = self._link_path(domain)
        program = self.backend.disable_site_program
        if program is None:
            try:
                self.fs.remove(link, missing_ok=True)
            except OSError as exc:
                raise self.backend.error(
                    f"Failed to disable site: {domain}",
                    details=str(exc),
                ) from exc
        else:
            result = self._run([program, link.name], timeout=_CONTROL_TIMEOUT)
            if not result.success:
                raise self.backend.error(
                    f"Failed to disable site: {domain}",
                    details=result.stderr or result.stdout,
                )

        self._record_enabled(domain, False)
        self.logger.debug(f"Disabled site: {domain}")
        return True

    def _record_enabled(self, domain: str, enabled: bool) -> None:
        """
        Record the enabled state of a site in the store.

        Args:
            domain: Domain name.
            enabled: New state.
        """
        try:
            site = self.store.get_site(domain)
            if site is not None:
                site.enabled = enabled
                self.store.update_site(site)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not update site in store: {exc}")

    def delete_site(self, domain: str) -> bool:
        """
        Delete a site configuration.

        Args:
            domain: Domain name.

        Returns:
            True when nothing is left on disk for this domain.

        Raises:
            NginxError: When the nginx configuration cannot be removed.
            ApacheError: When the apache configuration cannot be removed.
        """
        if self.site_enabled(domain):
            self.disable_site(domain)

        config_path = self.config_path(domain)
        try:
            self.fs.remove(config_path, missing_ok=True)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to delete site: {domain}",
                details=str(exc),
            ) from exc
        # The upstream of a blue/green application belongs to its site: once
        # nothing includes it, it is only a file nginx does not read.
        self.remove_upstream(domain)
        self._remove_servers_files(domain)
        # So does its accounts file: nothing refers to it any more.
        self.policies.remove_auth_file(domain.strip().lower(), self.backend.sites_available.parent)
        # And the texts it held: a site that is gone has no history to restore from.
        if not self._rehearsing():
            self.history.forget(domain.strip().lower())

        try:
            self.store.delete_site(domain)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not remove site from store: {exc}")

        self.logger.debug(f"Deleted site: {domain}")
        return True

    def served_names(self, domain: str) -> list[str]:
        """
        Read which names a site's configuration answers on.

        The file is the only record of what a 1.x deploy served: ``include_www``
        was never stored anywhere else.

        Args:
            domain: Domain of the site.

        Returns:
            Every domain named by a ``server_name`` (nginx) or ``ServerName``
            / ``ServerAlias`` (apache) directive, lowercased, in file order,
            once each. Catch-alls, wildcards and anything else that is not a
            domain are left out. Empty when the site does not exist.
        """
        if not self.site_exists(domain):
            return []
        return self.names_in(self.get_site_config(domain) or "")

    def names_in(self, text: str) -> list[str]:
        """
        Read which names a configuration's text answers on.

        Split from :meth:`served_names` so a listing that has already read the
        file does not read it again by a name that may not even be a domain.

        Args:
            text: A virtual host configuration.

        Returns:
            What :meth:`served_names` returns for a file with this content.
        """
        names: list[str] = []
        for match in self.backend.server_name_pattern.finditer(text):
            for token in match.group(1).split():
                name = token.lower()
                if name not in names and is_valid_domain(name)[0]:
                    names.append(name)
        return names

    def get_site_config(self, domain: str) -> str | None:
        """
        Read a site configuration.

        Args:
            domain: Domain name.

        Returns:
            The file content, or None when the site does not exist or cannot be
            read.
        """
        config_path = self.config_path(domain)
        try:
            return config_path.read_text()
        except OSError as exc:
            self.logger.debug(f"Could not read {config_path}: {exc}")
            return None

    # -- Validating a configuration without installing it --------------------

    def test_config_text(self, config_text: str, *, domain: str) -> tuple[bool, str]:
        """
        Ask the web server whether it would accept a site's configuration.

        The candidate is tested in the context it will run in: a copy of the
        live main configuration (``nginx.conf``, ``apache2.conf``) whose
        include of ``sites-enabled`` is replaced by the explicit list of the
        enabled sites, with this site's live file swapped for the candidate.
        A site that uses a ``limit_req_zone``, a ``map`` or a ``log_format``
        declared there passes, as it will at the reload, and a candidate that
        declares an upstream another enabled site already declares fails, as
        it would at the reload. Checked on its own inside an empty ``http``
        block, the first was refused and the second accepted.

        When there is no main configuration, it does not parse, or it does
        not include ``sites-enabled`` itself, the candidate is checked on its
        own inside a minimal wrapper, as before.

        Everything is staged in a private directory through the filesystem
        seam; the live configuration is never touched and nothing staged
        outlives this call, whichever way it answers. ``PUT /config``
        (through :meth:`validate_config_text`) and the console's "Test" share
        this one implementation.

        Args:
            config_text: The virtual host configuration to check.
            domain: Domain the configuration is meant for. Validated the same
                way as everywhere else before it names a staged file.

        Returns:
            Whether the server accepted it, and its own output verbatim. The
            output is not empty on a pass either: nginx and apache2ctl both
            print a confirmation ("syntax is ok" / "Syntax OK").

        Raises:
            NginxError: When the nginx configuration cannot be staged.
            ApacheError: When the apache configuration cannot be staged.
            DomainError: When the domain is not a valid domain name.
        """
        snippet_name = self.config_path(domain).name
        kind: Kind = "nginx" if self.backend.name == "nginx" else "apache"
        problems = unsafe_directives(
            config_text,
            kind,
            conf_root=self.backend.sites_available.parent,
            upstreams=self.backend.upstreams_dir,
        )
        if problems:
            raise ValidationError(
                f"The configuration for {domain} names files or code the web server is not "
                "given to test",
                details="\n".join(f"- {problem}" for problem in problems)
                + f"\n\n{self.backend.name} reads these as root, and its errors quote them. "
                "Include files from the web server's own directory (not keys, certificates or "
                "password files), certificates from /etc/letsencrypt, /etc/ssl or /etc/pki, "
                "and write logs under /var/log.",
            )
        # A random directory name, created as a claim and private to root: a
        # predictable or pre-existing path in a world-writable directory is
        # one an attacker can plant links in, and this code runs as root.
        staging = Path(tempfile.gettempdir()) / f"noust-validate-{os.urandom(6).hex()}"
        snippet = staging / snippet_name
        wrapper = staging / _VALIDATION_MAIN

        created = False
        try:
            try:
                self.fs.make_dir(staging, mode=0o700, parents=False, exist_ok=False)
                created = True
                self.fs.write_text(snippet, config_text, mode=_CONFIG_MODE)
                wrapper_text = self._context_main(staging, snippet)
                if wrapper_text is None:
                    wrapper_text = Template(self.backend.validation_wrapper).substitute(
                        snippet=str(snippet),
                        server_root=str(self.backend.sites_available.parent),
                    )
                self.fs.write_text(wrapper, wrapper_text, mode=_CONFIG_MODE)
            except OSError as exc:
                raise self.backend.error(
                    f"Could not stage the configuration of {domain} for validation",
                    details=str(exc),
                ) from exc
            result = self._run(
                [*self.backend.validation_argv, str(wrapper)], timeout=_CONTROL_TIMEOUT
            )
        finally:
            # Only what this call created: a directory that was already there
            # under this name is not ours to delete.
            if created and staging.exists():
                self.fs.remove_tree(staging)

        root = self.backend.sites_available.parent
        output = redact_echoed_files(
            "\n".join(stream for stream in (result.stderr, result.stdout) if stream.strip()),
            [
                staging,
                *(root / name for name in SITE_CONFIG_DIRS),
                *((self.backend.upstreams_dir,) if self.backend.upstreams_dir else ()),
            ],
        )
        # The same tolerance test_config() needs: apache2ctl exits non-zero on
        # warnings it then describes as "Syntax OK".
        ok = result.success or "Syntax OK" in f"{result.stdout}\n{result.stderr}"
        return ok, output

    def _context_main(self, staging: Path, snippet: Path) -> str | None:
        """
        Write the main configuration a candidate is tested inside of.

        Args:
            staging: The private staging directory; for a backend whose
                relative paths follow the main file (nginx), it is filled with
                links to every entry of the live configuration directory, so
                ``include snippets/x.conf`` means what it means live.
            snippet: The staged candidate.

        Returns:
            The text of the staged main configuration, or None when the live
            one cannot be used (absent, unreadable, unparsable, or not the
            file that includes ``sites-enabled``).
        """
        if self.backend.main_config is None:
            return None
        root = self.backend.sites_available.parent
        live = root / self.backend.main_config
        try:
            text = live.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self.logger.debug(f"Testing the site on its own: {live} is unreadable ({exc})")
            return None
        kind: Kind = "nginx" if self.backend.name == "nginx" else "apache"
        try:
            tree = parse_site(text, kind)
        except ParseError as exc:
            self.logger.debug(f"Testing the site on its own: {live} does not parse ({exc})")
            return None

        enabled = self.backend.sites_enabled
        try:
            present = sorted(entry.name for entry in enabled.iterdir())
        except OSError:
            present = []
        includes: list[tuple[Statement, str]] = []
        for node in _statements(tree):
            name = node.name.value.lower()
            if name not in ("include", "includeoptional") or not node.args:
                continue
            pattern = node.args[0].word.value
            target = PurePosixPath(pattern if pattern.startswith("/") else f"{root}/{pattern}")
            if target.parent == PurePosixPath(enabled):
                includes.append((node, target.name))
        if not includes:
            self.logger.debug(f"Testing the site on its own: {live} does not include {enabled}")
            return None

        # The candidate goes where the live glob would have read it; a name
        # no include matches (a disabled site) still goes in the first one.
        home = next(
            (
                index
                for index, (_, glob) in enumerate(includes)
                if include_glob_matches(snippet.name, glob)
            ),
            0,
        )
        newline = "\r\n" if "\r\n" in text else "\n"
        quote = quote_nginx if kind == "nginx" else quote_apache
        offsets = node_offsets(tree)
        rendered = text
        for index, (node, glob) in reversed(list(enumerate(includes))):
            files = [
                enabled / name
                for name in present
                if name != snippet.name and include_glob_matches(name, glob)
            ]
            if index == home:
                files = sorted([*files, snippet], key=lambda path: path.name)
            indent = node.prefix.rsplit("\n", 1)[-1]
            directive = node.name.raw
            terminator = ";" if kind == "nginx" else ""
            lines = [f"{directive} {quote(str(path))}{terminator}" for path in files]
            _, start, end = offsets[id(node)]
            replacement = (newline + indent).join(lines) or (
                f"# Noust: no enabled site matches {glob}"
            )
            rendered = rendered[:start] + replacement + rendered[end:]

        header = (
            f"# Copy of {live} written by Noust to test one site in the context it runs in.{newline}"
            f"# Deleted as soon as the syntax check has answered.{newline}"
        )
        if self.backend.prefix_is_main_dir:
            for entry in sorted(root.iterdir()):
                if entry.name in (self.backend.main_config, _VALIDATION_MAIN, snippet.name):
                    continue
                self.fs.symlink(entry, staging / entry.name)
        else:
            # Apache resolves relative paths against ServerRoot, which a copy
            # outside the configuration directory would otherwise lose.
            header += f'ServerRoot "{root}"{newline}'
        return header + rendered

    def validate_config_text(self, config_text: str, *, domain: str) -> None:
        """
        Ask the web server whether it would accept a configuration snippet.

        Raises rather than answering, for the caller about to install the
        text and needing to stop if it is refused. Built on
        :meth:`test_config_text`, which a caller that only wants to preview
        the answer - never installing anything - calls directly.

        Args:
            config_text: The virtual host configuration to check.
            domain: Domain the configuration is meant for.

        Returns:
            None. Returning at all means the server accepted the snippet.

        Raises:
            ValidationError: When the server rejects the snippet. ``details``
                and ``output`` both carry the server's own output verbatim.
            NginxError: When the nginx snippet cannot be staged.
            ApacheError: When the apache snippet cannot be staged.
            DomainError: When the domain is not a valid domain name.
        """
        ok, output = self.test_config_text(config_text, domain=domain)
        if ok:
            return

        raise ValidationError(
            f"{self.backend.name} rejected the configuration for {domain}",
            details=output,
            output=output,
        )

    def replace_site_config(
        self, domain: str, config_text: str, *, validate: bool = True, source: str = "edit"
    ) -> Path:
        """
        Validate a hand-edited configuration and install it atomically.

        Args:
            domain: Domain of the site.
            config_text: The new configuration, written verbatim.
            validate: Check it with the web server first. False is only for
                putting back a configuration that was live a moment ago, when
                what just replaced it was refused.
            source: How the text came to be, for the site's history: ``edit``, or
                ``restore`` for an earlier version put back.

        Returns:
            The path of the configuration file that was replaced.

        Raises:
            NginxError: When the nginx site does not exist or cannot be
                written.
            ApacheError: When the apache site does not exist or cannot be
                written.
            ValidationError: When the server rejects the configuration. The
                file on disk is left exactly as it was.
            DomainError: When the domain is not a valid domain name.
        """
        require_server_role("sites")
        if not self.site_exists(domain):
            raise self.backend.error(
                f"Site does not exist: {domain}",
                details="Create it first with create_site().",
            )

        if validate:
            self.validate_config_text(config_text, domain=domain)

        config_path = self.config_path(domain)
        key = domain.strip().lower()
        remember = validate and not self._rehearsing()
        if remember:
            self.history.about_to_overwrite(key, _existing_text(config_path))
        try:
            # The seam writes through a sibling and renames, so a reload racing
            # this call sees either the old configuration or the new one.
            self.fs.write_text(config_path, config_text, mode=_CONFIG_MODE)
        except OSError as exc:
            raise self.backend.error(
                f"Failed to write configuration: {config_path}",
                details=str(exc),
            ) from exc
        if remember:
            self.history.written(key, config_text, source=source)

        self.logger.debug(f"Replaced site configuration: {config_path}")
        return config_path


#: Name of the staged main configuration a candidate site is tested inside of.
_VALIDATION_MAIN = "noust-validate.conf"


def _existing_text(path: Path) -> str:
    """
    Args:
        path: A site's configuration file.

    Returns:
        What it says now; empty when it cannot be read (it is about to be created).
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _statements(container: Tree | Block) -> list[Statement]:
    """
    Every directive and block of a parsed configuration, depth first.

    Args:
        container: The tree or a block of it.

    Returns:
        The statements, in file order.
    """
    found: list[Statement] = []
    for child in container.children:
        if isinstance(child, Comment):
            continue
        found.append(child)
        if isinstance(child, Block) and child.raw_body is None:
            found.extend(_statements(child))
    return found


#: File names whose contents are never shown nor fed to a test: private keys,
#: certificates, password files and anything that calls itself a secret.
SECRET_FILE_PATTERNS = ("*.key", "*.pem", "*.crt", "*htpasswd*", "*secret*", "*.p12", "*.pfx")

#: Directories of a web server's configuration that sites are made of: an
#: include there is configuration, and its text may be shown.
SITE_CONFIG_DIRS = (
    "sites-available",
    "sites-enabled",
    "snippets",
    "conf.d",
    "conf-available",
    "conf-enabled",
)


def is_secret_file(path: str | Path) -> bool:
    """
    Tell whether a file's name says it holds a key, a certificate or a password.

    Args:
        path: The file.

    Returns:
        True when its name matches :data:`SECRET_FILE_PATTERNS`, case aside.
    """
    name = PurePosixPath(str(path)).name.lower()
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_FILE_PATTERNS)


# -- What a candidate configuration may make the web server read ----------
#
# ``nginx -t`` and ``apache2ctl -t`` run as root and read every file the
# configuration names; an error in one quotes its first line back ("unknown
# directive "root:$6$..." in /etc/shadow:1"). A candidate an operator tests
# (``POST /config/test``, apps.operate) or saves is therefore checked first:
# each directive that reads, creates or runs a file names one under the roots
# its kind allows, and the few that run code are refused outright.

#: Where certificates and keys may come from.
_CERT_ROOTS = (Path("/etc/letsencrypt"), Path("/etc/ssl"), Path("/etc/pki"))

#: Where logs may be written.
_LOG_ROOTS = (Path("/var/log"),)

#: Where GeoIP databases live.
_DATA_ROOTS = (Path("/usr/share/GeoIP"), Path("/var/lib/GeoIP"))

#: nginx directives that name a file, by what kind of file it is.
_NGINX_FILE_DIRECTIVES: dict[str, str] = {
    "include": "include",
    "xslt_stylesheet": "include",
    "auth_basic_user_file": "auth",
    "access_log": "log",
    "error_log": "log",
    "geoip_country": "data",
    "geoip_city": "data",
    "geoip_org": "data",
    **{
        f"{prefix}_{name}": "cert"
        for prefix in ("ssl", "proxy_ssl", "grpc_ssl", "uwsgi_ssl")
        for name in (
            "certificate",
            "certificate_key",
            "trusted_certificate",
            "client_certificate",
            "dhparam",
            "crl",
            "password_file",
            "stapling_file",
            "session_ticket_key",
        )
    },
}

#: Apache directives that name a file (lowercased), by kind.
_APACHE_FILE_DIRECTIVES: dict[str, str] = {
    "include": "include",
    "includeoptional": "include",
    "sslcertificatefile": "cert",
    "sslcertificatekeyfile": "cert",
    "sslcertificatechainfile": "cert",
    "sslcacertificatefile": "cert",
    "sslcacertificatepath": "cert",
    "sslcarevocationfile": "cert",
    "sslcarevocationpath": "cert",
    "sslproxymachinecertificatefile": "cert",
    "sslproxycacertificatefile": "cert",
    "errorlog": "log",
    "customlog": "log",
    "transferlog": "log",
    "forensiclog": "log",
    "globallog": "log",
    "authuserfile": "auth",
    "authgroupfile": "auth",
    "authdbmuserfile": "auth",
    "authdbmgroupfile": "auth",
}

#: Directives (or name prefixes) that run code or load it as root.
_NGINX_REFUSED = ("perl", "js_", "lua_", "load_module", "ssl_engine", "env")
_APACHE_REFUSED = ("loadmodule", "loadfile", "sslpassphrasedialog", "lua", "perl", "wsgidaemon")


def _roots_for(kind: str, conf_root: Path, upstreams: Path | None) -> tuple[Path, ...]:
    """
    The directories a file of one kind may be in.

    Args:
        kind: ``include``, ``cert``, ``log``, ``auth`` or ``data``.
        conf_root: The web server's configuration directory.
        upstreams: Noust's upstream files, when the backend has them.

    Returns:
        The roots.
    """
    # certbot's directory as the certificate manager knows it (rule 3): it is
    # /etc/letsencrypt on a server, and a sandbox moves it.
    from noust.managers.cert_manager import CertManager

    letsencrypt = CertManager.LETSENCRYPT_DIR
    if kind == "include":
        return (conf_root, letsencrypt, *((upstreams,) if upstreams else ()))
    if kind == "cert":
        # The certificates the operator uploaded live in Noust's own directory.
        from noust.managers.custom_certificates import certificates_root

        return (conf_root, letsencrypt, certificates_root(), *_CERT_ROOTS)
    if kind == "log":
        return (*_LOG_ROOTS, paths.log_dir(), Config().apps_directory)
    if kind == "auth":
        return (conf_root, Config().apps_directory)
    return (conf_root, *_DATA_ROOTS)


def _under(path: Path, roots: Sequence[Path]) -> bool:
    for root in roots:
        try:
            real_root = root.resolve()
        except OSError:
            continue
        if path == real_root or real_root in path.parents:
            return True
    return False


def _file_problem(value: str, kind: str, conf_root: Path, roots: Sequence[Path]) -> str | None:
    """
    Say what is wrong with the file a directive names, if anything.

    Args:
        value: The path as written.
        kind: Its kind (see :func:`_roots_for`).
        conf_root: Where a relative path is resolved from.
        roots: Where it may be.

    Returns:
        The problem, or None when the file may be named.
    """
    if kind == "log":
        lowered = value.lower()
        if lowered in ("off", "stderr", "/dev/null") or lowered.startswith(("syslog:", "memory:")):
            return None
        if value.startswith("|"):
            return "pipes the log to a program"
    if kind == "cert" and value.startswith("data:"):
        return None
    if value.startswith("engine:"):
        return "loads an OpenSSL engine"
    if "$" in value or "\x00" in value:
        return "names a file through a variable, which cannot be checked"
    written = Path(value) if value.startswith("/") else conf_root / value
    directory, name = written.parent, written.name
    if any(char in str(directory) for char in "*?["):
        return "has a wildcard in a directory"
    real_directory = directory.resolve()
    if not _under(real_directory, roots):
        return "is outside " + ", ".join(str(root) for root in roots)
    if any(char in name for char in "*?["):
        try:
            entries = sorted(real_directory.iterdir())
        except OSError:
            entries = []
        matched = [entry for entry in entries if include_glob_matches(entry.name, name)]
    else:
        matched = [real_directory / name]
    for entry in matched:
        real = entry.resolve()
        if not _under(real, roots):
            return f"reaches {real}, outside " + ", ".join(str(root) for root in roots)
        if kind in ("include", "auth") and is_secret_file(real):
            return f"reads {real}, a key, certificate or password file"
    return None


def _rough_statements(text: str, kind: Kind) -> list[tuple[int, list[str]]] | None:
    """
    Split a text the analyzer cannot parse into statements and their words.

    nginx statements end at ``;``, ``{`` or ``}``; Apache's at the end of a line
    (continuations joined). Quotes, escapes and comments are honoured, so a
    word cannot hide a separator; the words come unquoted, as the server reads
    them.

    Args:
        text: The candidate.
        kind: ``nginx`` or ``apache``.

    Returns:
        ``(line, words)`` for every statement with words, or None when a quote
        is never closed, which leaves where a statement ends unknowable.
    """
    statements: list[tuple[int, list[str]]] = []
    words: list[str] = []
    word: list[str] = []
    in_word = False
    quote: str | None = None
    line = 1
    start = 1
    i = 0

    def end_word() -> None:
        nonlocal in_word
        if in_word:
            words.append("".join(word))
            word.clear()
            in_word = False

    def end_statement() -> None:
        end_word()
        if words:
            statements.append((start, list(words)))
            words.clear()

    while i < len(text):
        char = text[i]
        if quote is not None:
            if char == "\\" and i + 1 < len(text):
                word.append(text[i + 1])
                i += 2
                continue
            if char == quote:
                quote = None
            else:
                if char == "\n":
                    line += 1
                word.append(char)
            i += 1
            continue
        if char == "\\" and i + 1 < len(text):
            if kind == "apache" and text[i + 1] == "\n":
                line += 1
                i += 2
                continue
            word.append(text[i + 1])
            in_word = True
            i += 2
            continue
        if char in "\"'":
            if not words and not in_word:
                start = line
            quote = char
            in_word = True
            i += 1
            continue
        if char == "#":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        if char == "\n":
            if kind == "apache":
                end_statement()
            else:
                end_word()
            line += 1
            i += 1
            continue
        if char.isspace():
            end_word()
            i += 1
            continue
        if kind == "nginx" and char in ";{}":
            end_statement()
            i += 1
            continue
        if not words and not in_word:
            start = line
        word.append(char)
        in_word = True
        i += 1
    if quote is not None:
        return None
    end_statement()
    return statements


def unsafe_directives(
    text: str, kind: Kind, *, conf_root: Path, upstreams: Path | None = None
) -> list[str]:
    """
    List what in a candidate configuration would make the web server read, write or run a file it should not.

    Args:
        text: The candidate.
        kind: ``nginx`` or ``apache``.
        conf_root: The web server's configuration directory.
        upstreams: Noust's upstream files directory, when there is one.

    Returns:
        One line per problem, naming the directive and its line; empty when
        the candidate may be given to the web server.
    """
    files = _NGINX_FILE_DIRECTIVES if kind == "nginx" else _APACHE_FILE_DIRECTIVES
    refused = _NGINX_REFUSED if kind == "nginx" else _APACHE_REFUSED

    def runs_code(name: str) -> bool:
        return name.startswith(refused) or "_by_lua" in name

    try:
        tree = parse_site(text, kind)
    except ParseError as exc:
        # The server reads directives in order and stops at the error, so what
        # comes before it runs: every statement is still checked, from the
        # words, and only a text whose statements cannot even be told apart (a
        # quote never closed) is refused without being tested.
        statements = _rough_statements(text, kind)
        if statements is None:
            return [
                "The configuration does not parse here, and where its statements end cannot "
                f"be told: {exc.message} (line {exc.line}); fix the syntax first"
            ]
        found_problems: list[str] = []
        for line, words in statements:
            name = words[0].lower().lstrip("<")
            if runs_code(name):
                found_problems.append(f"{words[0]} (line {line}) runs or loads code as root")
                continue
            rough_kind = files.get(name)
            if rough_kind is None or len(words) < 2:
                continue
            roots = _roots_for(rough_kind, conf_root, upstreams)
            found = _file_problem(words[1], rough_kind, conf_root, roots)
            if found:
                found_problems.append(f"{words[0]} {words[1]} (line {line}) {found}")
        return found_problems
    problems: list[str] = []
    for node in _statements(tree):
        name = node.name.value.lower().lstrip("<")
        values = [arg.word.value for arg in node.args]
        where = f"line {node.name.line}"
        if runs_code(name):
            problems.append(f"{node.name.value} ({where}) runs or loads code as root")
            continue
        if name == "ssl_conf_command" and any("/" in value for value in values):
            problems.append(f"{node.name.value} ({where}) names a file")
            continue
        if name == "rewritemap" and len(values) >= 2:
            source = values[1].lower()
            if source.startswith(("prg:", "dbd:", "fastdbd:")):
                problems.append(f"{node.name.value} ({where}) runs a program or a query")
                continue
            if ":" in source:
                path = values[1].split(":", 1)[1]
                found = _file_problem(
                    path, "auth", conf_root, _roots_for("auth", conf_root, upstreams)
                )
                if found:
                    problems.append(f"{node.name.value} {path} ({where}) {found}")
            continue
        file_kind = files.get(name)
        if file_kind is None or not values:
            continue
        value = values[0]
        roots = _roots_for(file_kind, conf_root, upstreams)
        found = _file_problem(value, file_kind, conf_root, roots)
        if found:
            problems.append(f"{node.name.value} {value} ({where}) {found}")
    return problems


#: A line of web server output that names a file and a line in it.
_NAMES_A_FILE = re.compile(r"(?:\bin|\bof) (/[^\s:]+)(?::\d+)?")

#: Quoted text in such a line: what the server read from the file.
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")


def redact_echoed_files(output: str, shown: Sequence[Path]) -> str:
    """
    Withhold what web server output quotes from files that are not sites.

    nginx quotes the token it refused on the same line as the file
    (``unknown directive "x" in /path:1``); Apache names the file, then
    quotes the line on the next one. Text quoted from the staged candidate,
    from a site or a snippet stays (the operator writes those); from any
    other file, a quoted word is replaced. Punctuation (``expecting "}"``) is
    the server's own, and stays.

    Args:
        output: The web server's output.
        shown: Directories whose files' text may be quoted: the staging
            directory and the ones sites are made of.

    Returns:
        The output, quoted words from other files replaced by ``"[withheld]"``.
    """

    def withhold(match: re.Match[str]) -> str:
        return '"[withheld]"' if any(char.isalnum() for char in match.group(0)) else match.group(0)

    lines = output.split("\n")
    redact_next = False
    for index, line in enumerate(lines):
        named = _NAMES_A_FILE.search(line)
        foreign = named is not None and not any(
            Path(named.group(1)).is_relative_to(root) for root in shown
        )
        if foreign or redact_next:
            lines[index] = _QUOTED.sub(withhold, line)
        redact_next = foreign and line.rstrip().endswith(":")
    return "\n".join(lines)


def include_glob_matches(name: str, pattern: str) -> bool:
    """
    Tell whether a web server's include glob reads a file of that name.

    Args:
        name: The file name.
        pattern: The last component of the include, glob or literal.

    Returns:
        True when the glob reads it; like glob(3), a wildcard never matches
        a leading dot.
    """
    if name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, pattern)


# -- Servers files ---------------------------------------------------------
#
# What a Compose service's site proxies to, when the relay moves traffic between
# two containers, is a file of ``server 127.0.0.1:<port>;`` lines that the site
# includes inside an ``upstream`` block. Nothing else is in it, so the same
# file can be included from a block Noust wrote (``noust_bg_<app>_<service>``)
# or from one the operator wrote with names of their own. They live under
# ``/etc/nginx/noust-upstreams/<app>/<service>.servers``, next to (and never
# named like) the single ``<app>.conf`` upstream of blue/green activation.
#
# Module functions rather than manager methods because the relay is driven by
# the deployer and knows an application and a service, not a web server.

#: A server line as a servers file holds it. Anything else on the line (a
#: trailing comment) is ignored; a commented-out line does not start with
#: ``server`` and so never matches.
_SERVER_LINE = re.compile(r"^\s*server\s+127\.0\.0\.1:(\d+)\s*;", re.MULTILINE)

#: A comment as nginx reads one: ``#`` where a token starts, to the end of line.
_NGINX_COMMENT = re.compile(r"(?:^|(?<=\s))#.*$", re.MULTILINE)

#: An ``include`` directive, bare or quoted, at the start of a directive: after
#: another one (``;``), a block's opening or closing brace, or the file's start.
#: Matching the word anywhere would take ``add_header X include;`` for one.
_INCLUDE_DIRECTIVE = re.compile(
    r"""(?:\A|[;{}])\s*include\s+(?:"([^"\n]*)"|'([^'\n]*)'|([^\s;{}"']+))\s*;"""
)

#: Characters that make an ``include`` argument a pattern nginx expands.
_GLOB_CHARACTERS = frozenset("*?[")


def _servers_directory(base: Path, app_name: str) -> Path:
    """
    Resolve an application's directory of servers files, contained in ``base``.

    Args:
        base: The upstreams directory.
        app_name: The application's name (its domain with dots as dashes).

    Returns:
        ``base/<app_name>``, unresolved, so a caller can tell a link from a
        directory.

    Raises:
        ValidationError: When the name is not one inert path component.
        SecurityError: When the directory is a link that leaves ``base``.
    """
    validate_app_name(app_name)
    resolve_within(base, app_name)
    return base / app_name


def _servers_path(base: Path, app_name: str, service: str) -> Path:
    """
    Resolve one service's servers file.

    Args:
        base: The upstreams directory.
        app_name: The application's name.
        service: The Compose service's name.

    Returns:
        ``base/<app_name>/<service>.servers``, unresolved. The file itself may
        be a link; each caller refuses to follow it in its own words.

    Raises:
        ValidationError: When either name is not one inert path component.
        SecurityError: When the application's directory is a link that leaves
            ``base``.
    """
    return _servers_directory(base, app_name) / validate_filename(f"{service}{SERVERS_SUFFIX}")


def servers_file(app_name: str, service: str) -> Path:
    """
    Say where the servers of one service of an application are written.

    The path is also what a site must ``include``, so callers that tell the
    operator which line to add use this and not a string of their own.

    Args:
        app_name: The application's name: its domain with dots as dashes.
        service: The Compose service's name.

    Returns:
        ``<upstreams dir>/<app_name>/<service>.servers``.

    Raises:
        ValidationError: When either name is not a single, inert path
            component. They become a path written as root.
        SecurityError: When the application's directory is a link that leaves
            the upstreams directory.
    """
    return _servers_path(NGINX_UPSTREAMS_DIR, app_name, service)


def _checked_ports(ports: Sequence[int]) -> list[int]:
    """
    Validate the ports of a servers file.

    Args:
        ports: The candidates.

    Returns:
        The same ports, as a list.

    Raises:
        ValidationError: When there is none, or one is not an integer between
            1 and 65535 (a bool and a string that looks like a number are not).
    """
    if not ports:
        raise ValidationError(
            "A servers file needs at least one port",
            details=(
                "nginx refuses an upstream with no servers. Remove the file with "
                "remove_servers() when a service has nothing to serve."
            ),
        )
    for port in ports:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValidationError(
                f"Not a port: {port!r}",
                details="A servers file lists integer ports from 1 to 65535.",
            )
    return list(ports)


def write_servers(app_name: str, service: str, ports: list[int]) -> None:
    """
    Point a service's servers file at the given loopback ports, atomically.

    The file is replaced through a sibling and a rename, so a reload racing
    this call reads the old servers or the new ones, never half of either.
    Nothing is reloaded: the caller tests the configuration and reloads, and
    writes the previous ports back when the test fails.

    Args:
        app_name: The application's name.
        service: The Compose service's name.
        ports: The ports to serve from, in order; one line each.

    Raises:
        ValidationError: When a name or a port is not acceptable. Nothing has
            been written.
        SecurityError: When a link would take the file out of the tree.
        NginxError: When a symlink stands where the file or its directory goes
            (a write through it would land anywhere, as root), or the file
            cannot be written.
        RoleError: When this Noust is a hub, which writes no sites.
    """
    require_server_role("sites")
    path = servers_file(app_name, service)
    lines = "".join(f"server 127.0.0.1:{port};\n" for port in _checked_ports(ports))

    if path.is_symlink() or path.parent.is_symlink():
        raise NginxError(
            f"Refusing to write {path}: it is, or is inside, a symlink",
            details=f"Remove the link; Noust writes the servers of {service} itself.",
        )
    fs = get_fs()
    try:
        fs.make_dir(path.parent)
        fs.write_text(path, lines, mode=_CONFIG_MODE)
    except OSError as exc:
        raise NginxError(
            f"Failed to write the servers of {service} of {app_name}: {path}", details=str(exc)
        ) from exc


def read_servers(app_name: str, service: str) -> list[int]:
    """
    Read which ports a service's servers file points at.

    Args:
        app_name: The application's name.
        service: The Compose service's name.

    Returns:
        The ports in file order; empty when there is no file, it is a link
        (never read through one), or it cannot be read. Comments and anything
        that is not a loopback ``server`` line are ignored.

    Raises:
        ValidationError: When a name is not acceptable.
        SecurityError: When a link would take the path out of the tree.
    """
    path = servers_file(app_name, service)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        _logger.warning("Could not read the servers file %s: %s", path, exc)
        return []
    ports = (int(match.group(1)) for match in _SERVER_LINE.finditer(text))
    return [port for port in ports if 1 <= port <= 65535]


def remove_servers(
    app_name: str, service: str | None = None, *, upstreams_dir: Path | None = None
) -> bool:
    """
    Remove one servers file of an application, or all of them.

    Call it only once no site includes them any more: nginx refuses a
    configuration that includes a file that is not there.

    Args:
        app_name: The application's name.
        service: The service whose file to remove; None removes the
            application's whole directory.
        upstreams_dir: The upstreams directory, for a manager bound to a tree
            other than the system's. The system's by default.

    Returns:
        True when something was removed (or, in a dry run, would have been).

    Raises:
        ValidationError: When a name is not acceptable.
        SecurityError: When a link would take the path out of the tree.
        NginxError: When the application's directory is a link, which is
            never followed, or the removal fails.
    """
    base = NGINX_UPSTREAMS_DIR if upstreams_dir is None else upstreams_dir
    directory = _servers_directory(base, app_name)
    if directory.is_symlink():
        raise NginxError(
            f"Refusing to remove {directory}: it is a symlink",
            details="Remove the link by hand; Noust does not follow it.",
        )
    target = directory if service is None else _servers_path(base, app_name, service)
    if not os.path.lexists(target):
        return False
    fs = get_fs()
    try:
        if service is None:
            fs.remove_tree(directory)
        else:
            fs.remove(target)
    except OSError as exc:
        raise NginxError(f"Failed to remove {target}", details=str(exc)) from exc
    return True


def _strip_nginx_comments(text: str) -> str:
    """
    Drop the comments of an nginx configuration.

    Args:
        text: The configuration.

    Returns:
        The text without them; lines keep their breaks.
    """
    return _NGINX_COMMENT.sub("", text)


def _include_reaches(argument: str, wanted: PurePosixPath) -> bool:
    """
    Report whether an ``include`` argument names a file, the way nginx reads it.

    Args:
        argument: What follows ``include``, quotes removed.
        wanted: The file's absolute path.

    Returns:
        True when the argument is that path, relative to the nginx prefix or
        absolute, or a wildcard nginx would expand to it. ``*`` and ``?`` match
        within one directory level, as they do for nginx.
    """
    included = PurePosixPath(argument)
    if not included.is_absolute():
        # nginx resolves a relative include against its configuration prefix.
        included = PurePosixPath(NGINX_SITES_AVAILABLE.parent) / included
    if included == wanted:
        return True
    return _GLOB_CHARACTERS.intersection(argument) != set() and wanted.match(str(included))


def site_includes_servers(site: str, path: Path) -> bool:
    """
    Tell whether a site's configuration includes a servers file.

    The check behind "activating the relay needs this line in your site": an
    operator's site that does not include the file would go on serving the old
    container however often the file is rewritten.

    Args:
        site: The site's configuration text, as read from its file.
        path: The servers file (:func:`servers_file`).

    Returns:
        True when an ``include`` directive, anywhere in the text (inside an
        ``upstream`` block or outside), names the file: bare or in single or
        double quotes, by absolute path or relative to ``/etc/nginx``, or by a
        wildcard nginx would expand to it. A commented-out include does not
        count, nor does a different file that merely starts with the same
        name.
    """
    wanted = PurePosixPath(path)
    for match in _INCLUDE_DIRECTIVE.finditer(_strip_nginx_comments(site)):
        argument = next(group for group in match.groups() if group is not None)
        if _include_reaches(argument, wanted):
            return True
    return False


# -- Cross-backend orchestration -------------------------------------------
#
# The two functions below are the chokepoints for "delete a site" and
# "create a secured site". Each used to be written once per caller - the CLI's
# ``site delete``, the CLI's application delete, the panel's site delete - and
# only one of the three checked both nginx and apache, so a site created on
# the backend a given path did not check outlived every deletion path that
# was not the one it happened to use. Same story for "create with SSL": the
# panel rendered ``ssl_certificate`` into the vhost before any certificate had
# been asked for, because writing the vhost and obtaining the certificate were
# two separate call sites that had drifted apart.
#
# Both functions take already-built managers rather than constructing their
# own from scratch: every caller already builds its managers through names it
# owns and that its own tests patch (the CLI through module-level imports, the
# web API through its ``MANAGERS`` registry), and building fresh managers here
# instead would silently stop honouring that.


@dataclass(frozen=True)
class SiteDeletion(MappingRecord):
    """
    What deleting a site actually found and removed.

    Attributes:
        domain: Domain that was targeted.
        nginx_removed: Whether an nginx vhost was found and removed.
        apache_removed: Whether an apache vhost was found and removed.
        certificate_removed: Whether a certificate was found and removed.
        own_certificates_removed: The names whose certificate of their own was removed with
            the application's.
        kept_operator: The web servers whose site for the domain was written
            by the operator and kept, when that was asked for.
    """

    domain: str
    nginx_removed: bool = False
    apache_removed: bool = False
    certificate_removed: bool = False
    kept_operator: tuple[str, ...] = ()
    own_certificates_removed: tuple[str, ...] = ()

    @property
    def removed_anything(self) -> bool:
        """True when at least one vhost or a certificate was removed."""
        return (
            self.nginx_removed
            or self.apache_removed
            or self.certificate_removed
            or bool(self.own_certificates_removed)
        )


def delete_site_completely(
    domain: str,
    *,
    nginx: WebServerManager | None = None,
    apache: WebServerManager | None = None,
    cert_manager: CertManager | None = None,
    delete_certificate: bool = True,
    verbose: bool = False,
    keep_operator_sites: bool = False,
) -> SiteDeletion:
    """
    Remove a domain's virtual host from every backend, and its certificate.

    Each step is independent and best-effort: a web server or certbot failure
    on one step is logged and does not stop the others from being attempted,
    the same tolerance :meth:`ServiceManager.delete_service` already applies
    to stopping and disabling a unit before removing its file. A deletion that
    aborted on the first failure used to leave the other backend's vhost, or
    the certificate, behind.

    Args:
        domain: Domain to remove.
        nginx: Nginx-backed manager to use. Defaults to a fresh one bound to
            the real configuration tree; callers under test inject one bound
            to a sandbox.
        apache: Apache-backed manager to use, same default rule.
        cert_manager: Certificate manager to use, same default rule.
        delete_certificate: Also remove the certificate. False leaves it in
            place, for a caller that only wants the vhosts gone.
        verbose: Enable verbose logging on any manager built by default.
        keep_operator_sites: Leave a site the operator wrote (one without
            Noust's marker) in place, and the certificate with it, since it
            may use it. Deleting an application asks for this; ``noust site
            delete`` does not, being the explicit way to remove such a site.

    Returns:
        What was actually found and removed.
    """
    from noust.deployers.helpers.site import is_operator_site

    nginx = nginx or WebServerManager(NGINX_BACKEND, verbose=verbose)
    apache = apache or WebServerManager(APACHE_BACKEND, verbose=verbose)
    cert_manager = cert_manager or CertManager(verbose=verbose)

    kept_operator = (
        tuple(
            manager.backend.name for manager in (nginx, apache) if is_operator_site(manager, domain)
        )
        if keep_operator_sites
        else ()
    )

    nginx_removed = False
    if nginx.site_exists(domain) and nginx.backend.name not in kept_operator:
        try:
            nginx.delete_site(domain)
            nginx.reload()
            nginx_removed = True
        except SiteError as exc:
            _logger.warning("Could not remove the nginx site for %s: %s", domain, exc)

    apache_removed = False
    if apache.site_exists(domain) and apache.backend.name not in kept_operator:
        try:
            apache.delete_site(domain)
            apache.reload()
            apache_removed = True
        except SiteError as exc:
            _logger.warning("Could not remove the apache site for %s: %s", domain, exc)

    certificate_removed = False
    if (
        delete_certificate
        and not kept_operator
        and cert_manager.is_installed()
        and cert_manager.cert_exists(domain)
    ):
        try:
            cert_manager.delete(domain)
            certificate_removed = True
        except CertificateError as exc:
            _logger.warning("Could not remove the certificate for %s: %s", domain, exc)

    # The names that held a certificate of their own go with the application, each by itself:
    # one that certbot refuses to delete does not keep the others from going.
    own_removed: list[str] = []
    if delete_certificate and not kept_operator and cert_manager.is_installed():
        for name in cert_manager.own_names_of(domain):
            try:
                cert_manager.delete_name(name, with_application=True)
                own_removed.append(name)
            except CertificateError as exc:
                _logger.warning("Could not remove the certificate of %s: %s", name, exc)

    return SiteDeletion(
        domain=domain,
        nginx_removed=nginx_removed,
        apache_removed=apache_removed,
        certificate_removed=certificate_removed,
        kept_operator=kept_operator,
        own_certificates_removed=tuple(own_removed),
    )


@dataclass(frozen=True)
class SecuredSite(MappingRecord):
    """
    What :func:`create_secured_site` wrote and whether TLS ended up enabled.

    Attributes:
        domain: Domain that was configured.
        webserver: Backend that now serves it.
        site_existed: Whether the vhost already existed and was updated
            rather than created.
        ssl_requested: Whether TLS was asked for.
        ssl_enabled: Whether the site ended up serving TLS. False whenever
            ``ssl_requested`` is False, and also when it was requested but
            issuance failed - the site still exists, over plain HTTP.
        certificate_reused: Whether an existing, valid certificate already
            covered every requested domain, so nothing was issued.
        certificate_error: Why TLS was not enabled, when it was requested and
            did not end up enabled. None otherwise.
        load_error: What the web server said when it would not run the site that
            was written (its configuration test, or the journal of its unit), verbatim.
            None when it is serving it.
    """

    domain: str
    webserver: str
    site_existed: bool = False
    ssl_requested: bool = False
    ssl_enabled: bool = False
    certificate_reused: bool = False
    certificate_error: str | None = None
    load_error: str | None = None


def create_secured_site(
    domain: str,
    *,
    manager: WebServerManager,
    webserver: str,
    cert_manager: CertManager | None = None,
    template: str = "proxy",
    port: int = DEFAULT_PROXY_PORT,
    www: bool = False,
    ssl: bool = True,
    enable: bool = True,
    context: Mapping[str, Any] | None = None,
) -> SecuredSite:
    """
    Create or update a virtual host and, unless told not to, secure it with TLS.

    The vhost is always written without TLS first: certbot's nginx and apache
    plugins, and the webroot fallback, all need a plain HTTP vhost in place to
    validate the domain against. Only once a certificate is confirmed - reused
    or freshly obtained - is the vhost rewritten with the certificate paths
    and reloaded. ``POST /api/sites`` used to render ``ssl_certificate`` into
    the vhost from the request's ``ssl`` flag alone, before any certificate
    had been asked for, which is a config nginx then refused to reload.

    Args:
        domain: Domain to serve.
        manager: Web server manager to write the vhost through.
        webserver: Name of the backend ``manager`` drives (``nginx`` or
            ``apache``), used to pick the matching certbot plugin. Not read
            off ``manager`` itself, so a caller's own manager double does not
            need to carry a ``backend`` attribute.
        cert_manager: Certificate manager to use when ``ssl`` is true.
            Defaults to a fresh one.
        template: Template name, without the ``.conf.j2`` suffix.
        port: Port the application listens on behind the proxy.
        www: Also serve and certify ``www.<domain>``.
        ssl: Secure the site with a certificate. False writes a plain HTTP
            vhost and does nothing else.
        enable: Enable the site once written, when it did not already exist.
        context: Further template variables, merged over the defaults on both
            writes (a site that is not an application's, such as the console's,
            has variables of its own).

    Returns:
        What was written and whether TLS ended up enabled.

    Raises:
        DomainError: When the domain is not a valid domain name.
        DomainConflictError: When the domain is another application's alias
            or redirect (raised by ``create_site``).
        NginxError: When the nginx configuration cannot be written.
        ApacheError: When the apache configuration cannot be written.
        TemplateError: When the template is missing or fails to render.
    """
    include_www = www and should_include_www(domain)
    server_names = f"{domain} www.{domain}" if include_www else domain
    site_context: dict[str, Any] = {"port": port, "ssl": False, "server_names": server_names}
    site_context.update(context or {})

    site_existed = manager.site_exists(domain)
    if site_existed:
        manager.update_site(domain, template=template, context=site_context)
    else:
        manager.create_site(domain, template=template, context=site_context)
        if enable:
            manager.enable_site(domain)
    load_error = manager.load_configuration()

    if not ssl:
        return SecuredSite(
            domain=domain,
            webserver=webserver,
            site_existed=site_existed,
            ssl_requested=False,
            load_error=load_error,
        )

    cert_manager = cert_manager or CertManager()
    if not cert_manager.is_installed():
        return SecuredSite(
            domain=domain,
            webserver=webserver,
            site_existed=site_existed,
            ssl_requested=True,
            certificate_error="certbot is not installed",
            load_error=load_error,
        )

    additional_domains = [f"www.{domain}"] if include_www else None
    required_domains = [domain, *(additional_domains or [])]

    certificate_reused = False
    if cert_manager.cert_exists(domain):
        test = cert_manager.test_cert(domain)
        if test.get("valid") and cert_manager.cert_covers_domains(domain, required_domains):
            certificate_reused = True

    certificate_error: str | None = None
    if not certificate_reused:
        try:
            cert_manager.obtain(
                domain,
                nginx=webserver == "nginx",
                apache=webserver == "apache",
                additional_domains=additional_domains,
            )
        except NoustError as exc:
            certificate_error = str(exc)

    if certificate_error is not None:
        return SecuredSite(
            domain=domain,
            webserver=webserver,
            site_existed=site_existed,
            ssl_requested=True,
            certificate_error=certificate_error,
            load_error=load_error,
        )

    cert_paths = cert_manager.get_cert_path(domain)
    site_context["ssl"] = True
    site_context["ssl_certificate"] = str(cert_paths["fullchain"])
    site_context["ssl_certificate_key"] = str(cert_paths["privkey"])
    manager.update_site(domain, template=template, context=site_context)
    load_error = manager.load_configuration()

    return SecuredSite(
        domain=domain,
        webserver=webserver,
        site_existed=site_existed,
        ssl_requested=True,
        ssl_enabled=True,
        certificate_reused=certificate_reused,
        load_error=load_error,
    )


# -- The sites list --------------------------------------------------------


@dataclass(frozen=True)
class SiteRow:
    """
    One site of the server, whoever wrote it.

    Attributes:
        name: The file in the sites directory (``proggest``), without the
            backend's suffix; what the operator sees on disk.
        domain: The domain the site is addressed by: its application's, else
            the one the store recorded, else the file's name. What the API and
            the console call the site.
        webserver: Backend that owns the file, ``nginx`` or ``apache``.
        noust_managed: Whether the file carries Noust's marker, that is, Noust
            wrote it. False for the operator's own, which a deploy leaves
            alone.
        app: Domain of the application the file serves, or None when none
            records it.
        enabled: Whether the site is enabled in the web server.
        config_path: Absolute path of the configuration file.
        has_ssl: Whether the configuration carries certificate directives.
        server_names: Every name the configuration answers on, in file order.
    """

    name: str
    domain: str
    webserver: str
    noust_managed: bool
    app: str | None
    enabled: bool = False
    config_path: str = ""
    has_ssl: bool = False
    server_names: tuple[str, ...] = ()


def _recorded_site_name(site: Site, suffix: str) -> str:
    """
    Name the file a store record says holds its site.

    Args:
        site: The store's record.
        suffix: The backend's file suffix, removed from the name.

    Returns:
        The file name without the suffix; the domain when the record has no
        path.
    """
    name = Path(site.config_path).name if site.config_path else site.domain
    return name.removesuffix(suffix) if suffix else name


def list_all_sites(
    *,
    managers: Sequence[WebServerManager] | None = None,
    store: NoustStore | None = None,
) -> list[SiteRow]:
    """
    List every site on the server: what the store knows and what is on disk.

    The sites directory is the truth about what the web server serves and the
    store is a cache of what Noust wrote, so each file is a row whoever wrote
    it. A listing built from the store alone lost every site the operator
    wrote by hand the moment Noust had written one of its own. A store record
    whose file is gone is still listed, because a site that vanished is
    something to be told about.

    Args:
        managers: The web servers to list. Both backends by default; a caller
            passes the ones it already built (tests, the API's registry).
        store: The store to ask which application serves which file. The
            process-wide one by default.

    Returns:
        One row per site, ordered by domain, then web server, then file.
    """
    store = store or get_store()
    managers = (
        managers
        if managers is not None
        else [WebServerManager(NGINX_BACKEND), WebServerManager(APACHE_BACKEND)]
    )
    by_record = {manager.backend.webserver_record: manager for manager in managers}

    # An application's site is the file its site_name says, else its domain.
    owners = {(app.webserver, app.site_name or app.domain): app.domain for app in store.list_apps()}
    recorded: dict[tuple[str, str], Site] = {}
    for site in store.list_sites():
        manager = by_record.get(site.webserver)
        suffix = manager.backend.config_suffix if manager is not None else ""
        recorded[(site.webserver, _recorded_site_name(site, suffix))] = site

    rows: dict[tuple[str, str], SiteRow] = {}
    for manager in managers:
        record = manager.backend.webserver_record
        for entry in manager.list_sites():
            owner = owners.get((record, entry.domain))
            known = recorded.get((record, entry.domain))
            text = _read_site_file(Path(entry.config_path))
            rows[(record, entry.domain)] = SiteRow(
                name=entry.domain,
                domain=owner or (known.domain if known is not None else entry.domain),
                webserver=entry.webserver,
                noust_managed=_is_noust_text(text),
                app=owner,
                enabled=entry.enabled,
                config_path=entry.config_path,
                has_ssl=config_serves_tls(text),
                server_names=tuple(manager.names_in(text)),
            )

    for key, site in recorded.items():
        if key in rows:
            continue
        rows[key] = SiteRow(
            name=key[1],
            domain=owners.get(key) or site.domain,
            webserver=site.webserver,
            noust_managed=False,
            app=owners.get(key),
            enabled=bool(site.enabled),
            config_path=site.config_path,
            has_ssl=bool(site.ssl_enabled),
        )

    return sorted(rows.values(), key=lambda row: (row.domain, row.webserver, row.name))
