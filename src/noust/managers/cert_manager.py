# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
SSL certificates, driven through certbot.

Certificate data crosses two module boundaries: ``certbot certificates`` is
parsed here and read by the CLI and by ``noust health``. It travels as a
:class:`CertificateInfo`, so the field names are stated once instead of being
guessed at each end - ``noust health`` spent several releases looking for an
``expires`` key that this module never wrote, and a plain dict answered that
with ``None`` forever. Asking one of these records for a field it does not have
is now a :class:`KeyError`, not a silent miss.

The other thing this module has to get right is idempotence. Issuance is a rate
limited network operation against Let's Encrypt, so "run it again" must be
cheap and safe:

- A certificate that already covers every requested domain is left alone.
- A failure to *read* the current state is an error, never a licence to issue.
  ``certbot certificates`` returning non-zero used to be parsed as "there is no
  certificate", so every run of a broken-but-installed certbot placed a fresh
  order for a domain that was already served.
- One that covers some of them is expanded, never issued a second time under a
  new lineage name. That is why every command passes ``--cert-name``: without
  it certbot invents ``example.com-0001`` as soon as the domain set changes, and
  the renewal timer then keeps two half-right certificates alive.
- ``www`` is handled here rather than at each call site, because the rule for
  when a bare domain deserves a ``www`` alias is a property of the domain.

How a certificate comes to be is a property of the application, kept in the store
(:mod:`noust.core.certificate_store`) and read here, in the one place that orders:

- **HTTP-01** (the default): certbot proves control over the application's own port 80.
- **DNS-01**: a record in the domain's DNS zone, answered through a DNS account
  (:mod:`noust.managers.dns`). It needs no open port, reaches hosts nobody can browse
  to, and is the only way to a wildcard (``*.example.com``). A Cloudflare account is
  answered by Noust's own hooks; any other by certbot's plugin.
- **An uploaded certificate** (:mod:`noust.managers.custom_certificates`): nothing is
  ordered, renewed or revoked; the files are served as they are.
- **A lineage that already covers the name**: an application one label under a
  wildcard certificate is given that one instead of an order of its own, which is
  what keeps a preview per pull request from spending the authority's rate limit.
- **A name with a certificate of its own** (:mod:`noust.core.domain_certificates`): a lineage
  named after the name and holding only it, ordered the way the name's own settings say and
  renewed with the application's. The lineage under the primary domain never names it
  (:meth:`CertManager.certificate_domains`), and every order that covers an application covers
  those names after it (:meth:`CertManager.obtain`).

Which authority orders and as whom is :mod:`noust.managers.acme`'s.
"""

from __future__ import annotations

import re
import shlex
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, overload

from noust.central import require_server_role
from noust.core import audit, cert_life
from noust.core.audit.context import current_actor_name
from noust.core.certbot_versions import nginx_plugin_clashes, version_of
from noust.core.certificate_store import (
    CHALLENGE_DNS,
    SOURCE_ACME,
    SOURCE_CUSTOM,
    SOURCE_LINEAGE,
    CertificateSettings,
    CertificateStore,
)
from noust.core.domain_certificates import OWN, lineage_name, own_names, shared_names
from noust.core.exceptions import CertificateError, NoustError
from noust.core.fs import SECRET_DIR_MODE, SECRET_MODE, FileSystem
from noust.core.openssl_names import OPENSSL_NAME_FORMAT
from noust.core.pem import pem_block
from noust.core.runner import DEFAULT_TIMEOUT, CommandResult, CommandRunner
from noust.core.store import DomainRecord, NoustStore, get_store
from noust.core.utils import find_noust_executable
from noust.managers.acme import AcmeSettings
from noust.managers.base_manager import BaseManager, MappingRecord
from noust.managers.custom_certificates import fullchain_path as custom_fullchain
from noust.managers.custom_certificates import key_path as custom_key
from noust.managers.custom_certificates import served_files
from noust.validators.domain import (
    is_valid_domain,
    is_wildcard,
    should_include_www,
    wildcard_covers,
)

#: Issuing or renewing a certificate involves ACME round trips.
_ISSUE_TIMEOUT = 300
_RENEW_TIMEOUT = 600

#: Where certbot keeps the ACME challenge files when no plugin is available.
DEFAULT_WEBROOT = Path("/var/www/html")

#: A script certbot runs after every renewal that succeeded: without it the web
#: server goes on serving the certificate it loaded, until something else reloads it.
_DEPLOY_HOOK = Path("renewal-hooks/deploy/noust-reload")
_DEPLOY_HOOK_MODE = 0o755
_DEPLOY_HOOK_TEXT = (
    "#!/bin/sh\n"
    "# Generated by Noust: load the renewed certificates. The configuration is tested\n"
    "# first, so a site that cannot be loaded never takes the others down with it.\n"
    "for server in nginx apache2 httpd; do\n"
    "    command -v systemctl >/dev/null 2>&1 || exit 0\n"
    '    systemctl is-active --quiet "$server" 2>/dev/null || continue\n'
    '    case "$server" in\n'
    "        nginx) nginx -t >/dev/null 2>&1 || continue ;;\n"
    "        apache2) apache2ctl configtest >/dev/null 2>&1 || continue ;;\n"
    "        httpd) apachectl configtest >/dev/null 2>&1 || continue ;;\n"
    "    esac\n"
    '    systemctl reload "$server"\n'
    "done\n"
    "# A database engine that serves a certificate of its own (noust db tls) takes the renewed\n"
    "# one the same way: copied for its account, and reloaded.\n"
    "command -v noust >/dev/null 2>&1 && noust db tls refresh >/dev/null 2>&1 || true\n"
)

#: Cron fallback for systems whose certbot package ships no systemd timer.
_CRON_FILE = Path("/etc/cron.d/certbot-renew")
_CRON_LINE = "0 0,12 * * * root certbot renew -q\n"

#: cron refuses to run a file in ``/etc/cron.d`` that is group or world
#: writable, and the line holds no secret, so it is the usual 0644.
_CRON_MODE = 0o644

#: Where certbot logs full ACME exchanges. ``certbot certonly``/``renew``
#: print only a short summary to stdout and stderr under ``--non-interactive``;
#: the ACME server's own explanation - the "Detail:" line, and sometimes the
#: address it validated against ("addressUsed") - can land only here.
LETSENCRYPT_LOG = Path("/var/log/letsencrypt/letsencrypt.log")

#: How far back to read the log looking for a challenge detail. It rotates,
#: but the entry for a command that just ran is always at the tail.
_LETSENCRYPT_LOG_TAIL_BYTES = 65536

#: Substrings that mark certbot's own output as an ACME challenge or
#: authorization failure, as opposed to a rate limit, a missing plugin, or
#: certbot itself failing to run. DNS is only ever the cause of the former, so
#: this gates the DNS lookup :func:`_diagnose_challenge_failure` performs -
#: without it, a renewal refused for "too many certificates already issued"
#: would resolve the domain for no reason and, worse, could report a DNS
#: problem that was never the actual cause.
_CHALLENGE_FAILURE_MARKERS = (
    "challenge failed",
    "challenges have failed",
    "urn:ietf:params:acme:error:",
    "detail:",
    "fetching http",
)

#: Fields of :class:`CertificateInfo` that hold text, used to type the mapping
#: accessor the CLI and the health check still read certificates through.
_TextField = Literal[
    "name",
    "expiry",
    "expiry_full",
    "cert_path",
    "key_path",
    "issuer",
    "source",
    "challenge",
    "not_before",
    "not_after",
]

#: Validity of a certificate Noust mints for itself: the longest a browser
#: accepts from a certificate the user trusted (Apple's limit; Chrome's 398 days
#: is for public CAs). It used to be ten years, on the argument that an early
#: expiry adds no security to a self-signed certificate; the console now says
#: when it expires (``noust central status``) and an expired one is reminted
#: on the next start, so a shorter life costs nothing and a stolen key stops
#: being useful sooner.
_SELF_SIGNED_DAYS = 825

#: One name in a ``subjectAltName`` this module was handed: ``DNS:host`` or
#: ``IP:address``, nothing that could add an extension of its own.
_ALT_NAME = re.compile(r"^(?:DNS|IP):[A-Za-z0-9.:-]+$")

#: Seconds of remaining validity below which a minted pair is replaced rather
#: than reused.
_SELF_SIGNED_MIN_VALIDITY = 86400

#: What may go into the subject of a minted certificate. The name lands in
#: ``-subj /CN=...``, where ``/`` separates fields and ``=`` separates keys
#: from values, so anything that could restructure the subject is refused
#: rather than escaped.
_SUBJECT_NAME = re.compile(r"^[A-Za-z0-9._:-]+$")


def _read_letsencrypt_log_detail() -> str | None:
    """
    Read the challenge detail from certbot's own log when its output lacks one.

    Read-only, and tolerant of the file being absent - a fresh install, a
    distribution that logs elsewhere, or simply no certbot run yet.

    Returns:
        The last line carrying a "Detail:" or "addressUsed", from "Detail:"
        onward when that is what matched, or None when the log cannot be read
        or carries neither.
    """
    try:
        with LETSENCRYPT_LOG.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - _LETSENCRYPT_LOG_TAIL_BYTES))
            data = handle.read()
    except OSError:
        return None

    text = data.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        if "Detail:" in line:
            return line[line.index("Detail:") :].strip()
        if "addressUsed" in line:
            return line.strip()
    return None


def _certbot_failure_output(result: CommandResult) -> str:
    """
    Certbot's own report of a failure, filled in from its log when thin.

    Args:
        result: The failed certbot command.

    Returns:
        Stdout or stderr, verbatim, with the log's own "Detail:" or
        "addressUsed" line appended when the command's own output carried
        neither.
    """
    output = (result.stderr or result.stdout).strip()
    if "Detail:" in output or "addressUsed" in output:
        return output
    extra = _read_letsencrypt_log_detail()
    if not extra:
        return output
    return f"{output}\n{extra}" if output else extra


def _looks_like_challenge_failure(output: str) -> bool:
    """
    Tell an ACME challenge or authorization failure apart from anything else.

    A rate limit, a missing certbot plugin, or certbot itself failing to run
    are certbot failures too, and none of them has anything to do with DNS.
    Only a challenge failure does, so this gates the DNS lookup in
    :func:`_diagnose_challenge_failure`.

    Args:
        output: Certbot's own output.

    Returns:
        True when the output looks like a failed challenge or authorization.
    """
    lowered = output.lower()
    return any(marker in lowered for marker in _CHALLENGE_FAILURE_MARKERS)


def _diagnose_domain_dns(domain: str) -> tuple[str, str] | None:
    """
    Find the DNS reason an ACME challenge against one domain would fail.

    Reuses :func:`noust.deployers.domains.check_dns`, the one implementation of
    "does this name resolve to this machine" - imported here rather than at
    module level because ``deployers.domains`` imports ``deployers.base``,
    which imports this module: a lazy import breaks the cycle without moving
    either function to a lower layer neither owns.

    Args:
        domain: The domain the failed challenge was for.

    Returns:
        ``(message, details)`` naming the domain and the record at fault, or
        None when the domain resolves here (the failure has another cause) or
        its DNS cannot be evaluated at all.
    """
    from noust.deployers.domains import check_dns

    try:
        result = check_dns(domain)
    except NoustError:
        return None
    # A server behind NAT cannot tell what its public address is: a record that
    # looks wrong from inside may be the right one, and blaming it sends the
    # operator to fix DNS that was fine.
    if result.points_here or result.verdict == "unknown":
        return None

    expected = ", ".join(result.expected_addresses) or "this machine"

    if not result.resolved_addresses:
        return (
            f"{domain} has no DNS record pointing at this machine",
            f"Add an A or AAAA record for {domain} pointing at {expected}, then try again.",
        )

    wrong = [
        address for address in result.resolved_addresses if address not in result.expected_addresses
    ]
    # Let's Encrypt resolves AAAA before A and connects over IPv6 first when
    # one is published, so a wrong AAAA is the cause even when the A record is
    # fine - it is not the record certbot's challenge ever reached.
    ipv6 = next((address for address in wrong if ":" in address), None)
    if ipv6:
        return (
            f"{domain} has an IPv6 (AAAA) record, {ipv6}, that is not this machine. "
            "Let's Encrypt connects over IPv6 first, so the challenge reached another server.",
            f"Remove or correct the AAAA record for {domain}; this machine answers on {expected}.",
        )

    address = wrong[0]
    return (
        f"{domain} has an IPv4 (A) record, {address}, that is not this machine.",
        f"Remove or correct the A record for {domain}; this machine answers on {expected}.",
    )


def _diagnose_challenge_failure(output: str, domains: Sequence[str]) -> tuple[str, str] | None:
    """
    Find the likely cause of a failed ACME challenge, DNS first.

    Args:
        output: Certbot's own output, gating whether this is worth checking
            at all (see :func:`_looks_like_challenge_failure`).
        domains: The domains the order or renewal covered, checked in order.

    Returns:
        ``(message, details)`` for the first domain whose DNS does not point
        here, or None when the output does not look like a challenge failure,
        no domain was given, or every domain resolves here.
    """
    if not domains or not _looks_like_challenge_failure(output):
        return None
    for domain in domains:
        diagnosis = _diagnose_domain_dns(domain)
        if diagnosis is not None:
            return diagnosis
    return None


@dataclass
class CertificateInfo(MappingRecord):
    """
    One entry of ``certbot certificates``.

    Attributes:
        name: Certificate (lineage) name.
        domains: Every domain the certificate covers.
        expiry: Expiry date as ``YYYY-MM-DD``, or None when certbot's output
            could not be parsed.
        expiry_full: The raw expiry line, including certbot's validity note.
        cert_path: Path to the certificate file.
        key_path: Path to the private key.
        issuer: The certificate authority that signed it, read from the
            certificate file itself - certbot's own listing never prints
            this. None when it could not be read.
        source: ``letsencrypt`` for a lineage certbot keeps (whichever authority
            issued it), ``custom`` for one that was uploaded.
        challenge: How it is renewed: ``http-01``, ``dns-01``, or empty for an
            uploaded certificate, which is not.
        not_before: When it began to be valid, ISO 8601 in UTC, read from the certificate file
            itself; None when it could not be read. certbot's listing never prints it.
        not_after: When it expires, the same way: the file's when it could be read, certbot's
            own line otherwise. What :meth:`life` measures.
    """

    name: str = ""
    domains: list[str] = field(default_factory=list)
    expiry: str | None = None
    expiry_full: str = ""
    cert_path: str = ""
    key_path: str = ""
    issuer: str | None = None
    source: str = "letsencrypt"
    challenge: str = "http-01"
    not_before: str | None = None
    not_after: str | None = None

    def life(self, now: datetime | None = None) -> cert_life.CertLife:
        """
        Say how the certificate is doing, on its own life (item 172).

        The one answer ``noust health``, the overview, the diagnosis, the monitor and the
        console give: see :mod:`noust.core.cert_life`.

        Args:
            now: The moment to judge at; the present when omitted.

        Returns:
            Its state, and the days and the fraction of its life that decided it. A certificate
            whose start could not be read is judged on an assumed life of 90 days.
        """
        return cert_life.life_of(self, now)

    # The overloads exist so that a reader still using the mapping form keeps a
    # real static type instead of Any. Reading ``cert.expiry`` is the intended
    # way; these keep the transition from costing type safety at the call sites
    # that have not moved yet.
    @overload
    def get(self, key: Literal["domains"], default: list[str] | None = ...) -> list[str]: ...

    @overload
    def get(self, key: _TextField, default: str) -> str: ...

    @overload
    def get(self, key: _TextField, default: None = ...) -> str | None: ...

    @overload
    def get(self, key: str, default: Any = ...) -> Any: ...

    def get(self, key: str, default: Any = None) -> Any:
        """
        Read a field, falling back to a default when it is unset.

        Args:
            key: Field name.
            default: Returned when the field is unset.

        Returns:
            The field value, or the default.

        Raises:
            KeyError: When the key is not a field of this record.
        """
        return super().get(key, default)


@dataclass
class CertificatePaths(MappingRecord):
    """
    The four files a Let's Encrypt lineage publishes.

    Attributes:
        fullchain: Certificate plus intermediates, what a web server serves.
        privkey: Private key.
        cert: Leaf certificate on its own.
        chain: Intermediates on their own.
    """

    fullchain: Path
    privkey: Path
    cert: Path
    chain: Path


@dataclass
class CertificateTest(MappingRecord):
    """
    Result of inspecting a certificate file with openssl.

    Attributes:
        valid: Whether the file could be read and parsed.
        error: Why it could not, when it could not.
        not_before: Start of the validity window, as openssl prints it.
        not_after: End of the validity window, as openssl prints it.
        path: File that was inspected.
    """

    valid: bool
    error: str | None = None
    not_before: str | None = None
    not_after: str | None = None
    path: str | None = None


def _iso(value: datetime | str | None) -> str | None:
    """
    Write a moment the way a certificate record keeps it.

    Args:
        value: A moment, ISO text of one (an uploaded certificate's, from the store), or None.

    Returns:
        ISO 8601 in UTC to the second; None when there is no moment or it cannot be read.
    """
    moment = cert_life.parse_moment(value) if isinstance(value, str) else value
    return moment.isoformat(timespec="seconds") if moment is not None else None


def _expiry_stamp(certificate: CertificateInfo) -> str:
    """
    The moment a certificate expires, without certbot's countdown.

    Args:
        certificate: One entry of ``certbot certificates``.

    Returns:
        The expiry as certbot prints it (``2026-11-30 10:00:00+00:00``),
        without the ``(VALID: 60 days)`` that changes every day.
    """
    return certificate.expiry_full.split(" (", 1)[0].strip() or (certificate.expiry or "")


def certbot_lists_plugin(result: CommandResult, plugin: str) -> bool:
    """
    Read ``certbot plugins`` and say whether it lists a plugin.

    The one reading of the question, for the issuing code and for ``noust setup init``, which
    installs the plugin when certbot does not have it.

    Args:
        result: The outcome of ``certbot plugins``.
        plugin: The plugin's name, ``nginx`` or ``apache``.

    Returns:
        True when the command worked and the plugin is in its list.
    """
    return result.success and f"* {plugin}" in result.stdout


class CertManager(BaseManager):
    """
    Manager for SSL certificates using Certbot.

    Handles obtaining, renewing and revoking Let's Encrypt certificates.
    """

    LETSENCRYPT_DIR = Path("/etc/letsencrypt")
    LIVE_DIR = LETSENCRYPT_DIR / "live"

    def __init__(
        self,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
    ) -> None:
        """
        Initialize the certificate manager.

        Args:
            verbose: Enable verbose logging.
            runner: Command runner to execute certbot with. Defaults to the
                process-wide runner.
            fs: Filesystem to write the renewal cron entry through. Defaults to
                the process-wide one.
        """
        super().__init__(verbose=verbose, runner=runner, fs=fs)
        self._plugin_available: dict[str, bool] = {}
        self._plugin_clash: bool | None = None
        self._certificates: CertificateStore | None = None
        self._acme: AcmeSettings | None = None

    @property
    def store(self) -> NoustStore:
        """
        The persistence layer.

        Returns:
            The store singleton.
        """
        return get_store()

    def _exec(
        self,
        argv: Sequence[str],
        *,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> CommandResult:
        """
        Run a certbot-adjacent command through the shared runner.

        Certbot reads and writes ``/etc/letsencrypt``, which only root can do,
        and Noust requires root (decision D6): there is no unprivileged install
        to accommodate and no ``sudo`` to reach for, on a box that may not even
        have it. A manager that re-elevated here would either be redundant or,
        on a minimal Debian or Ubuntu server with no ``sudo`` package, break
        outright with "command not found" on every certbot call.

        Args:
            argv: Program and arguments.
            timeout: Deadline in seconds.

        Returns:
            The command outcome.
        """
        return self._run(list(argv), timeout=timeout)

    def is_installed(self) -> bool:
        """
        Check whether certbot is installed.

        Returns:
            True when certbot is on PATH.
        """
        return self.runner.exists("certbot")

    def get_version(self) -> str | None:
        """
        Get the certbot version.

        Returns:
            The version string, or None when it cannot be determined.
        """
        result = self._exec(["certbot", "--version"])
        return version_of(f"{result.stdout}\n{result.stderr}")

    # -- How a certificate comes to be --------------------------------------

    @property
    def certificates(self) -> CertificateStore:
        """
        Where the settings of each application's certificate are kept.

        Returns:
            The record, over the process-wide store.
        """
        if self._certificates is None:
            self._certificates = CertificateStore()
        return self._certificates

    @property
    def acme(self) -> AcmeSettings:
        """
        Which authority orders, and as whom.

        Returns:
            The ACME settings, read from this manager's configuration.
        """
        if self._acme is None:
            self._acme = AcmeSettings()
        return self._acme

    def certificate_settings(self, domain: str) -> CertificateSettings:
        """
        Read how an application's certificate comes to be.

        Args:
            domain: Its primary domain.

        Returns:
            The settings; the defaults for an application with none, and when the
            store cannot be read (an order must not fail for a missing record, and
            what every application did before settings is the default).
        """
        try:
            return self.certificates.get_settings(domain)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not read the certificate settings of {domain}: {exc}")
            return CertificateSettings(domain=domain)

    def served_paths(self, domain: str) -> CertificatePaths:
        """
        Name the files an application's site serves.

        Args:
            domain: Its primary domain.

        Returns:
            The uploaded certificate's when one is assigned, the lineage that was
            assigned in its place, or else the lineage under the domain's own name.

        Raises:
            CertificateError: When the domain is not a valid domain name.
        """
        primary = self._validated(domain)
        settings = self.certificate_settings(primary)
        fullchain, privkey = served_files(primary, settings.source, settings.name, self.LIVE_DIR)
        if settings.source == SOURCE_CUSTOM and settings.name:
            return CertificatePaths(
                fullchain=fullchain, privkey=privkey, cert=fullchain, chain=fullchain
            )
        return CertificatePaths(
            fullchain=fullchain,
            privkey=privkey,
            cert=fullchain.with_name("cert.pem"),
            chain=fullchain.with_name("chain.pem"),
        )

    def _acme_args(self) -> list[str]:
        """
        Say which authority a command goes to, when it is not Let's Encrypt.

        Returns:
            ``--server <directory>``, and ``--config <file>`` carrying the external
            account when the authority asks for one; empty for the default, which
            keeps the commands of every server that never chose exactly what they were.

        Raises:
            ValidationError: The authority asks for an external account that is not set.
        """
        server = self.acme.server_url()
        if not server:
            return []
        args = ["--server", server]
        eab = self.acme.eab_file()
        if eab is not None:
            args.extend(["--config", str(eab)])
        return args

    def _dns_args(self, account_name: str) -> list[str]:
        """
        Say how certbot answers the DNS-01 challenge through an account.

        Args:
            account_name: The DNS account.

        Returns:
            For Cloudflare, certbot's manual mode with Noust's own two hooks (no
            credential in any argument: the hooks read it from the secret store);
            for the others, their plugin and the credentials file it reads.

        Raises:
            CertificateError: Noust's own command cannot be found to run as the hook.
            NoustError: The account does not exist, or its credentials are missing.
        """
        from noust.managers.dns.accounts import DnsAccounts

        accounts = DnsAccounts(runner=self.runner)
        account = accounts.get(account_name)
        spec = accounts.kind(account)
        if spec.native:
            executable = find_noust_executable()
            if not executable:
                raise CertificateError(
                    "Noust's own command was not found",
                    details="The DNS challenge hooks run it; check that 'noust' is on the PATH.",
                )

            def hook(verb: str) -> str:
                # certbot runs a hook through a shell: every part is quoted, and the
                # account name is already restricted to letters, digits and dashes.
                return shlex.join(
                    [
                        executable,
                        "dns",
                        "challenge",
                        verb,
                        "--account",
                        account.name,
                        "--reason",
                        "certificate challenge",
                    ]
                )

            return [
                "--manual",
                "--preferred-challenges",
                "dns",
                "--manual-auth-hook",
                hook("auth"),
                "--manual-cleanup-hook",
                hook("cleanup"),
            ]
        credentials = accounts.credentials_file(account.name)
        return [
            "--authenticator",
            str(spec.plugin),
            f"--{spec.plugin}-credentials",
            str(credentials),
        ]

    def register_account(self, *, email: str | None = None) -> bool:
        """
        Register the ACME account with the chosen authority, proving the external account.

        certbot remembers an account per authority, so orders afterwards need no key.
        Doing it at the moment the settings are saved means a wrong key id or HMAC
        key fails there, where the operator is looking, and not at the next order.

        Args:
            email: The address to register with; ``ssl.email`` by default.

        Returns:
            True when an account exists with the authority afterwards (including when
            it already did).

        Raises:
            CertificateError: certbot, or the authority, refused it.
            ValidationError: The authority asks for an external account that is not set.
        """
        require_server_role("certificates")
        cmd = ["certbot", "register", "--non-interactive", "--agree-tos"]
        address = email or self.config.ssl_email
        if address:
            cmd.extend(["--email", address])
        else:
            cmd.append("--register-unsafely-without-email")
        cmd.extend(self._acme_args())
        result = self._exec(cmd, timeout=_ISSUE_TIMEOUT)
        output = (result.stderr or result.stdout).strip()
        if result.success or "existing account" in output.lower():
            audit.record(
                "certs.acme",
                target=f"ca:{self.acme.authority().name}",
                details={"action": "register", "email": bool(address)},
            )
            return True
        raise CertificateError(
            f"{self.acme.authority().label} did not accept the account",
            details=output or "certbot register failed with no output.",
            output=output or None,
        )

    # -- Reading existing certificates -------------------------------------

    def cert_exists(self, domain: str) -> bool:
        """
        Check whether a certificate exists for a domain.

        Args:
            domain: Domain name.

        Returns:
            True when the lineage has a full chain on disk.
        """
        return self.served_paths(domain).fullchain.exists()

    def get_cert_path(self, domain: str) -> CertificatePaths:
        """
        Get the certificate file paths for a domain.

        Args:
            domain: Domain name.

        Returns:
            The files the site of the domain serves: the lineage under its name, or
            the certificate it was assigned instead (see :meth:`served_paths`).

        Raises:
            CertificateError: When the domain is not a valid domain name.
        """
        return self.served_paths(domain)

    def list_certificates(self) -> list[CertificateInfo]:
        """
        List every certificate certbot knows about.

        Returns:
            One record per certificate, empty when certbot has none or cannot
            be queried. Callers that decide whether to issue must use
            :meth:`_query_certificates` instead, which keeps those two answers
            apart.
        """
        return [*(self._query_certificates() or []), *self._uploaded_certificates()]

    def _uploaded_certificates(self) -> list[CertificateInfo]:
        """
        List the certificates that were uploaded, as the entries certbot lists.

        Returns:
            One per upload, so the expiry warning and the listings treat them alike.
            Empty when the store cannot be read.
        """
        try:
            uploaded = self.certificates.list_custom()
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not read the uploaded certificates: {exc}")
            return []
        found = []
        for item in uploaded:
            expires = (item.not_after or "")[:10] or None
            found.append(
                CertificateInfo(
                    name=item.name,
                    domains=list(item.names),
                    expiry=expires,
                    expiry_full=item.not_after or "",
                    cert_path=str(custom_fullchain(item.name)),
                    key_path=str(custom_key(item.name)),
                    issuer=item.issuer,
                    source=SOURCE_CUSTOM,
                    challenge="",
                    not_before=_iso(item.not_before),
                    not_after=_iso(item.not_after),
                )
            )
        return found

    def _query_certificates(self) -> list[CertificateInfo] | None:
        """
        Ask certbot what it manages, keeping "nothing" apart from "no answer".

        Returns:
            One record per certificate, or None when certbot could not be
            queried at all.
        """
        result = self._exec(["certbot", "certificates"])
        if not result.success:
            self.logger.debug(
                f"Could not read certbot's certificate list: "
                f"{(result.stderr or result.stdout).strip()}"
            )
            return None
        certificates = self._parse_certificates(result.stdout)
        for certificate in certificates:
            self._read_file_facts(certificate)
        return certificates

    def _read_file_facts(self, certificate: CertificateInfo) -> None:
        """
        Read a certificate's issuer and its life straight from the file, through openssl.

        certbot's own listing never prints the issuer or when the certificate began, and asking
        the ACME account would be a network round trip for something already sitting on disk in
        the certificate itself - openssl reading the file it is pointed at is the cheapest
        correct way to answer this. One call gives all three, so listing costs no more than it
        did: the start of the life is what lets a certificate be judged on a fraction of it.

        Args:
            certificate: The record to fill in. Left as it is when there is no path to read, the
                file is missing or openssl cannot parse it: a record without an issuer or a start
                is still useful, so a read failure is logged and does not fail the caller.
        """
        if not certificate.cert_path:
            return
        result = self._exec(
            [
                "openssl",
                "x509",
                "-noout",
                "-issuer",
                "-startdate",
                "-enddate",
                "-in",
                certificate.cert_path,
                *OPENSSL_NAME_FORMAT,
            ]
        )
        if not result.success:
            self.logger.debug(
                f"Could not read the issuer of {certificate.cert_path}: "
                f"{(result.stderr or result.stdout).strip()}"
            )
            return
        # openssl prints "issuer=C = US, O = Let's Encrypt, CN = R11", give or
        # take the exact fields; everything after the first '=' is what an
        # operator wants to see.
        for raw in result.stdout.splitlines():
            line = raw.strip()
            name, _, value = line.partition("=")
            if name.lower() == "issuer":
                certificate.issuer = value.strip() or None
            elif name == "notBefore":
                certificate.not_before = _iso(cert_life.parse_moment(value))
            elif name == "notAfter":
                certificate.not_after = _iso(cert_life.parse_moment(value)) or certificate.not_after

    @staticmethod
    def _parse_certificates(output: str) -> list[CertificateInfo]:
        """
        Parse the report ``certbot certificates`` prints.

        Args:
            output: Certbot's standard output.

        Returns:
            One record per certificate, in the order certbot listed them.
        """
        certificates: list[CertificateInfo] = []

        current: CertificateInfo | None = None
        for raw in output.split("\n"):
            line = raw.strip()

            if line.startswith("Certificate Name:"):
                if current is not None:
                    certificates.append(current)
                current = CertificateInfo(name=line.split(":", 1)[1].strip())
            elif current is None:
                continue
            elif line.startswith("Domains:"):
                current.domains = line.split(":", 1)[1].strip().split()
            elif line.startswith("Expiry Date:"):
                expiry_str = line.split(":", 1)[1].strip()
                match = re.search(r"(\d{4}-\d{2}-\d{2})", expiry_str)
                if match:
                    current.expiry = match.group(1)
                current.expiry_full = expiry_str
                current.not_after = _iso(cert_life.parse_moment(expiry_str))
            elif line.startswith("Certificate Path:"):
                current.cert_path = line.split(":", 1)[1].strip()
            elif line.startswith("Private Key Path:"):
                current.key_path = line.split(":", 1)[1].strip()

        if current is not None:
            certificates.append(current)

        return certificates

    def get_cert_info(self, domain: str) -> CertificateInfo | None:
        """
        Get the certificate covering a domain.

        Args:
            domain: Domain name.

        Returns:
            The certificate record, or None when no lineage covers the domain.
        """
        settings = self.certificate_settings(domain)
        everything = self.list_certificates()
        if settings.source in (SOURCE_CUSTOM, SOURCE_LINEAGE) and settings.name:
            for cert in everything:
                if cert.name == settings.name:
                    return cert
        for cert in everything:
            if cert.name == domain or domain in cert.domains:
                return cert
        return None

    def cert_covers_domains(self, domain: str, required_domains: Sequence[str]) -> bool:
        """
        Check whether an existing certificate covers every required domain.

        Args:
            domain: Primary domain, which is also the lineage name.
            required_domains: Domains that must be covered.

        Returns:
            True when all of them are covered.
        """
        info = self.get_cert_info(domain)
        if info is None:
            return False
        return all(d in info.domains for d in required_domains)

    def _existing_coverage(self, primary: str) -> list[str]:
        """
        Read the domains the existing lineage already covers.

        Args:
            primary: Lineage name, which is the primary domain.

        Returns:
            The covered domains, empty when certbot manages no lineage for the
            domain.

        Raises:
            CertificateError: When certbot's certificate list cannot be read.
                A failure to read state is not evidence that there is no
                certificate, and treating it as such re-orders from a rate
                limited API against a domain that is already served.
        """
        certificates = self._query_certificates()
        if certificates is None:
            raise CertificateError(
                f"Cannot read the certificates certbot manages, and {primary} already has one",
                details=(
                    "Issuing again without knowing what the existing certificate covers "
                    "would spend a Let's Encrypt rate limit for nothing. Run "
                    "'certbot certificates' as root to see what it reports, fix that, "
                    "and run this command again."
                ),
            )

        for cert in certificates:
            if cert.name == primary or primary in cert.domains:
                return list(cert.domains)
        return []

    def _domain_records(self, primary: str) -> list[DomainRecord]:
        """
        Read the names an application answers on, the ones switched off left out.

        Args:
            primary: The application's primary domain.

        Returns:
            Its rows in the store's order, empty when the name is not an application's. A
            store that cannot be read is reported and treated as empty: the order still
            covers what the caller asked for, which is what it did before domains had rows.
        """
        try:
            return self.store.list_domains(primary, include_disabled=False)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.warning(f"Could not read the domains of {primary}: {exc}")
            return []

    def _application_domains(self, primary: str) -> list[str]:
        """
        Read the other domains the application's shared lineage must cover.

        Every order for an application's certificate covers every name it
        answers on - aliases, and redirects too, since a redirect is served on
        443 and a browser shown the wrong certificate never sees it - except the
        names that hold a certificate of their own, which the shared lineage must
        not name or it renews with them. Reading them where the list is built,
        not at each caller, is what keeps the deploy step, ``noust cert create``,
        the panel and a domain change from each asking for a different set and
        expanding the lineage back and forth.

        Args:
            primary: Lineage name, which is the application's primary domain.

        Returns:
            The application's other domains in the store's order, empty when
            the name is not an application's.
        """
        return [name for name in shared_names(self._domain_records(primary)) if name != primary]

    def _check_certbot_plugin(self, plugin: str) -> bool:
        """
        Check whether a certbot plugin is installed.

        The answer is cached for the life of the manager: issuing one
        certificate asks the same question up to twice, and ``certbot plugins``
        is not cheap.

        Args:
            plugin: Plugin name, ``nginx`` or ``apache``.

        Returns:
            True when the plugin is available.
        """
        if plugin in self._plugin_available:
            return self._plugin_available[plugin]

        available = certbot_lists_plugin(self._exec(["certbot", "plugins"]), plugin)
        self._plugin_available[plugin] = available
        return available

    def _nginx_plugin_clashes(self) -> bool:
        """
        Say whether the nginx plugin would add a second table size beside the one Noust set.

        Certbot before 1.24 looks for ``server_names_hash_bucket_size`` only in ``nginx.conf``, so
        beside the file ``noust setup init`` writes it adds its own for the challenge and nginx
        refuses the configuration (Ubuntu 22.04 packages 1.21). The answer is cached with the
        plugin's, and said once.

        Returns:
            True when the plugin must not be used, and the webroot method is.
        """
        if self._plugin_clash is None:
            from noust.managers.nginx_hash_bucket import noust_set_the_table

            version = self.get_version()
            self._plugin_clash = nginx_plugin_clashes(version) and noust_set_the_table()
            if self._plugin_clash:
                self.logger.warning(
                    f"certbot {version} does not see the server_names_hash_bucket_size that "
                    "Noust set for nginx in a file it includes, and would add a second one, "
                    "which nginx refuses. Using the webroot method; certbot 1.24 or newer reads it"
                )
        return self._plugin_clash

    # -- Issuance ----------------------------------------------------------

    @staticmethod
    def _validated_name(name: str) -> str:
        """
        Normalise a name a certificate may cover, wildcards included.

        Args:
            name: Candidate name: a domain, or ``*.`` and one.

        Returns:
            The name, lowercased and stripped.

        Raises:
            CertificateError: When it is neither.
        """
        candidate = name.strip().lower()
        if is_wildcard(candidate):
            return candidate
        return CertManager._validated(candidate)

    @staticmethod
    def _validated(domain: str) -> str:
        """
        Normalise a domain and refuse anything that is not one.

        A lineage name becomes a directory under ``/etc/letsencrypt/live`` and a
        ``--cert-name`` argument, so it is checked before it is used even though
        the runner never involves a shell.

        Args:
            domain: Candidate domain name.

        Returns:
            The domain, lowercased and stripped.

        Raises:
            CertificateError: When the domain is not a valid domain name.
        """
        candidate = domain.strip().lower()
        valid, reason = is_valid_domain(candidate)
        if not valid:
            raise CertificateError(
                f"Invalid domain: {domain!r}",
                details=f"{reason}. Pass a bare host name such as example.com.",
            )
        return candidate

    def certificate_domains(
        self,
        domain: str,
        additional_domains: Sequence[str] | None = None,
        include_www: bool = False,
    ) -> list[str]:
        """
        Build the domain list a certificate should cover.

        When the primary is an application's, every other domain it answers
        on is part of the list too (see :meth:`_application_domains`).

        Args:
            domain: Primary domain, first in the result and the lineage name.
            additional_domains: Further domains to cover.
            include_www: Add ``www.<domain>`` when the domain is a bare
                registrable name. A subdomain or a domain that already starts
                with ``www`` is left alone, because the alias would not resolve
                and certbot would fail the whole order.

        Returns:
            The validated domains, deduplicated, primary domain first, then
            ``www``, the additional domains and the application's own.

        Raises:
            CertificateError: When any domain is not a valid domain name.
        """
        primary = self._validated(domain)
        ordered = [primary]

        if include_www and should_include_www(primary):
            ordered.append(f"www.{primary}")

        for extra in [*(additional_domains or []), *self._application_domains(primary)]:
            ordered.append(self._validated_name(extra))

        # Duplicates make certbot issue a certificate whose SAN list does not
        # match what was asked for, which then never compares equal on the next
        # idempotence check.
        seen: set[str] = set()
        unique = []
        for name in ordered:
            if name not in seen:
                seen.add(name)
                unique.append(name)
        return unique

    def create(
        self,
        domains: Sequence[str],
        email: str | None = None,
        webserver: str | None = None,
        webroot: Path | None = None,
        dry_run: bool = False,
        expand: bool = False,
    ) -> bool:
        """
        Obtain a certificate covering several domains.

        Args:
            domains: Domains to cover. The first one names the certificate.
            email: Email for registration and recovery.
            webserver: Web server whose certbot plugin should be used,
                ``nginx`` or ``apache``.
            webroot: Webroot path for the webroot plugin.
            dry_run: Ask certbot for a test certificate.
            expand: Expand an existing certificate.

        Returns:
            True when the certificate is in place.

        Raises:
            CertificateError: When no domain was given or issuance fails.
        """
        require_server_role("certificates")
        if not domains:
            raise CertificateError(
                "No domains given for certificate issuance",
                details="Pass at least the primary domain.",
            )

        return self.obtain(
            domains[0],
            email=email,
            webroot=webroot,
            nginx=webserver == "nginx",
            apache=webserver == "apache",
            dry_run=dry_run,
            additional_domains=list(domains[1:]) or None,
            expand=expand,
        )

    def obtain(
        self,
        domain: str,
        email: str | None = None,
        webroot: Path | None = None,
        standalone: bool = False,
        nginx: bool = False,
        apache: bool = False,
        dry_run: bool = False,
        additional_domains: Sequence[str] | None = None,
        expand: bool = False,
        include_www: bool = False,
        force_renewal: bool = False,
        include_own: bool = True,
    ) -> bool:
        """
        Obtain a certificate, or confirm that a suitable one already exists.

        The lineage under the primary domain comes first, and then, for an application, those
        of the names that hold a certificate of their own (:meth:`obtain_name`): an order that
        covers an application covers all of it. The shared certificate is in place and recorded
        before the others are tried, so a name whose own order fails does not take it away.

        Args:
            domain: Primary domain, which becomes the lineage name.
            email: Email for registration and recovery.
            webroot: Webroot path for the webroot plugin.
            standalone: Use the standalone plugin.
            nginx: Use the nginx plugin.
            apache: Use the apache plugin.
            dry_run: Ask certbot for a test certificate.
            additional_domains: Further domains to cover.
            expand: Expand the existing certificate even when it already covers
                the requested domains.
            include_www: Also cover ``www.<domain>`` when that makes sense.
            force_renewal: Order it again although it is not due: how a certificate
                changes the way it is proven or the authority it comes from, since
                certbot keeps both in the lineage's renewal configuration. It spends
                the authority's rate limit, so nothing else uses it.
            include_own: Also order the lineages of the names that hold a certificate of
                their own. False for a change that is about the shared lineage alone, which
                a name whose DNS is not ready must not keep from happening.

        Returns:
            True when the certificate covering every requested domain exists.

        Raises:
            CertificateError: When a domain is invalid, when the state of the
                existing certificate cannot be read, or when issuance fails. A name with
                a certificate of its own that could not be ordered is named in the error.
        """
        require_server_role("certificates")
        done = self._obtain_shared(
            domain,
            email=email,
            webroot=webroot,
            standalone=standalone,
            nginx=nginx,
            apache=apache,
            dry_run=dry_run,
            additional_domains=additional_domains,
            expand=expand,
            include_www=include_www,
            force_renewal=force_renewal,
        )
        if include_own:
            self._obtain_own_names(
                self._validated(domain), email=email, nginx=nginx, apache=apache, dry_run=dry_run
            )
        return done

    def _obtain_shared(
        self,
        domain: str,
        email: str | None = None,
        webroot: Path | None = None,
        standalone: bool = False,
        nginx: bool = False,
        apache: bool = False,
        dry_run: bool = False,
        additional_domains: Sequence[str] | None = None,
        expand: bool = False,
        include_www: bool = False,
        force_renewal: bool = False,
    ) -> bool:
        """
        Obtain the certificate under the application's primary domain.

        Everything :meth:`obtain` documents, for the lineage that covers the names which did
        not ask for one of their own.

        Args:
            domain: Primary domain, which becomes the lineage name.
            email: Email for registration and recovery.
            webroot: Webroot path for the webroot plugin.
            standalone: Use the standalone plugin.
            nginx: Use the nginx plugin.
            apache: Use the apache plugin.
            dry_run: Ask certbot for a test certificate.
            additional_domains: Further domains to cover.
            expand: Expand the existing certificate even when it already covers
                the requested domains.
            include_www: Also cover ``www.<domain>`` when that makes sense.
            force_renewal: Order it again although it is not due.

        Returns:
            True when the certificate covering every requested domain exists.

        Raises:
            CertificateError: When a domain is invalid, when the state of the
                existing certificate cannot be read, or when issuance fails.
        """
        require_server_role("certificates")
        requested = self.certificate_domains(domain, additional_domains, include_www)
        primary = requested[0]
        settings = self.certificate_settings(primary)

        if settings.source == SOURCE_CUSTOM:
            return self._serve_uploaded(primary, settings, requested)
        if settings.source == SOURCE_LINEAGE:
            return self._serve_lineage(primary, settings.name or "", requested)

        dns_account = settings.dns_provider if settings.challenge == CHALLENGE_DNS else None
        wildcards = [name for name in requested if is_wildcard(name)]
        if wildcards and dns_account is None:
            raise CertificateError(
                f"{', '.join(wildcards)} can only be proven with the DNS challenge",
                details=(
                    "A wildcard certificate needs a record in the domain's DNS zone, not an open "
                    "port. Choose the DNS account that manages it: "
                    f"noust cert use {primary} --acme --dns NAME"
                ),
            )
        if dns_account is None and not dry_run and not self.cert_exists(primary):
            reused = self._covering_lineage(requested)
            if reused is not None:
                return self._serve_lineage(primary, reused, requested, assign=True)

        if self.cert_exists(primary) and not dry_run:
            covered = self._existing_coverage(primary)
            if all(name in covered for name in requested) and not expand:
                self.logger.info(f"Certificate already covers all domains: {', '.join(requested)}")
                return True
            # certbot rewrites the SAN list to exactly what -d says, even with
            # --expand, so expanding with the requested names alone would drop
            # whatever else the certificate carries - usually the www alias.
            requested = requested + [name for name in covered if name not in requested]
            self.logger.info(f"Expanding certificate to cover: {', '.join(requested)}")
            expand = True

        cmd = self._build_issue_command(
            requested,
            email=email,
            webroot=webroot,
            standalone=standalone,
            nginx=nginx,
            apache=apache,
            expand=expand,
            dry_run=dry_run,
            dns_account=dns_account,
            force_renewal=force_renewal,
        )

        self._order(cmd, requested, primary)

        if not dry_run:
            # Every order, whatever proves it: certbot reloads the web server after a renewal
            # only through the installer plugin, which a DNS order does not use.
            self._install_deploy_hook()
        paths = self.get_cert_path(primary)
        # Record TLS on the site only once the files are actually there. A
        # rehearsal reports success without issuing anything - --dry-run is
        # enforced at the command runner, which the manager cannot see - and a
        # store claiming a site serves TLS when it has no key makes every reader
        # of that record lie, including the vhost writer.
        if not dry_run and paths.fullchain.exists():
            self._store_ssl_state(
                primary,
                enabled=True,
                certificate=str(paths.fullchain),
                key=str(paths.privkey),
            )
        elif not dry_run:
            self.logger.debug(f"Certbot reported success but {paths.fullchain} is not there")

        self.logger.debug(f"Obtained certificate for: {primary}")
        return True

    def _order(self, cmd: Sequence[str], requested: Sequence[str], label: str) -> None:
        """
        Run one ``certbot certonly`` and say, in certbot's own words, why it failed.

        Args:
            cmd: The order.
            requested: The names it asks for, which a failed challenge is diagnosed against.
            label: What the order is for, named in the error.

        Raises:
            CertificateError: certbot refused. A name whose DNS does not point here is
                named first, and certbot's output is carried verbatim either way.
        """
        result = self._exec(cmd, timeout=_ISSUE_TIMEOUT)
        if result.success:
            return
        output = _certbot_failure_output(result)
        diagnosis = _diagnose_challenge_failure(output, requested)
        if diagnosis is not None:
            message, details = diagnosis
            raise CertificateError(message, details=details, output=output or None)
        raise CertificateError(
            f"Failed to obtain certificate for {label}",
            details=output
            or "Check that the domain resolves to this host and port 80 is reachable.",
            output=output or None,
        )

    # -- A name with a certificate of its own ----------------------------------

    def own_lineages(self, primary: str) -> list[str]:
        """
        List the lineages of an application's names that hold a certificate of their own.

        Args:
            primary: The application's primary domain.

        Returns:
            Their lineage names, for the names switched on that have one, in the rows' order.
            Only those on disk: one that was never ordered, or whose order failed, has
            nothing to renew.
        """
        found = []
        for name in own_names(self._domain_records(primary)):
            lineage = lineage_name(name)
            if (self.LIVE_DIR / lineage / "fullchain.pem").exists():
                found.append(lineage)
        return found

    def obtain_name(
        self,
        name: str,
        *,
        email: str | None = None,
        nginx: bool = False,
        apache: bool = False,
        dry_run: bool = False,
        force: bool = False,
        known: Sequence[CertificateInfo] | None = None,
    ) -> bool:
        """
        Order the certificate a name holds on its own, or confirm that it already does.

        The lineage is named after the name and holds only it. How it is proven is the
        name's own settings (:class:`~noust.core.certificate_store.CertificateSettings`,
        keyed by the name): HTTP-01 through the web server unless they say DNS-01 through an
        account, which a wildcard needs. A certificate that already names it is left alone,
        because an order spends the authority's rate limit.

        Args:
            name: The name, a wildcard included.
            email: Email for registration and recovery.
            nginx: Prove control through the nginx plugin.
            apache: Prove control through the apache plugin.
            dry_run: Ask certbot for a test certificate.
            force: Order again although the certificate names it already: how a name changes
                the way it is proven, which certbot keeps in the lineage's renewal file.
            known: What ``certbot certificates`` listed a moment ago, to spare asking again
                for each of several names.

        Returns:
            True when a certificate naming it exists.

        Raises:
            CertificateError: The name is not a domain, a wildcard has no DNS account to be
                proven with, certbot's list cannot be read while a lineage is there, or
                certbot refused (its output is carried verbatim).
        """
        require_server_role("certificates")
        host = self._validated_name(name)
        lineage = lineage_name(host)
        settings = self.certificate_settings(host)
        dns_account = settings.dns_provider if settings.challenge == CHALLENGE_DNS else None
        if is_wildcard(host) and dns_account is None:
            raise CertificateError(
                f"{host} can only be proven with the DNS challenge",
                details=(
                    "A wildcard certificate needs a record in the domain's DNS zone, not an "
                    "open port. Choose the DNS account that manages it: "
                    f"noust domain certificate APP {host} --own --dns NAME"
                ),
            )

        covered: list[str] | None = None
        on_disk = (self.LIVE_DIR / lineage / "fullchain.pem").exists()
        if on_disk and not dry_run:
            listed = list(known) if known is not None else self._query_certificates()
            if listed is None:
                raise CertificateError(
                    f"Cannot read the certificates certbot manages, and {host} already has one",
                    details=(
                        "Ordering again without knowing what it covers would spend a rate limit "
                        "for nothing. Run 'certbot certificates' as root to see what it "
                        "reports, fix that, and run this command again."
                    ),
                )
            covered = next((list(c.domains) for c in listed if c.name == lineage), [])
            if host in covered and not force:
                self.logger.info(f"{host} already has a certificate of its own")
                return True

        cmd = self._build_issue_command(
            [host],
            email=email,
            webroot=None,
            standalone=False,
            nginx=nginx,
            apache=apache,
            expand=covered is not None and host not in covered,
            dry_run=dry_run,
            dns_account=dns_account,
            force_renewal=force,
            cert_name=lineage,
        )
        self._order(cmd, [host], host)
        if not dry_run:
            self._install_deploy_hook()
        self.logger.debug(f"Obtained the certificate of its own for: {host}")
        return True

    def _obtain_own_names(
        self,
        primary: str,
        *,
        email: str | None,
        nginx: bool,
        apache: bool,
        dry_run: bool,
    ) -> None:
        """
        Order the lineage of every name of an application that holds a certificate of its own.

        Every name is tried, so one whose DNS is not ready does not keep the others from theirs.

        Args:
            primary: The application's primary domain.
            email: Email for registration and recovery.
            nginx: Prove control through the nginx plugin.
            apache: Prove control through the apache plugin.
            dry_run: Ask certbot for test certificates.

        Raises:
            CertificateError: Some name could not be ordered; the error of the one that
                failed, or all of them together when several did.
        """
        names = own_names(self._domain_records(primary))
        if not names:
            return
        known = None if dry_run else self._query_certificates()
        failures: list[CertificateError] = []
        for name in names:
            try:
                self.obtain_name(
                    name, email=email, nginx=nginx, apache=apache, dry_run=dry_run, known=known
                )
            except CertificateError as exc:
                failures.append(exc)
        if not failures:
            return
        if len(failures) == 1:
            raise failures[0]
        raise CertificateError(
            f"Failed to obtain {len(failures)} certificates of their own",
            details="\n\n".join(f"{exc.message}\n{exc.details or ''}".strip() for exc in failures),
            output="\n\n".join(exc.output for exc in failures if exc.output) or None,
        )

    def _refuse_while_presented(self, host: str) -> None:
        """
        Refuse to delete or revoke the lineage of a name an application still serves with.

        Args:
            host: The name.

        Raises:
            CertificateError: The name holds a certificate of its own, which its site presents
                (or the store cannot say, which is treated the same way: a lineage the web
                server is pointed at must not vanish on a guess).
        """
        try:
            presented = self.store.domain_certificate(host) == OWN
        except (NoustError, sqlite3.Error) as exc:
            self.logger.warning(f"Could not tell whether {host} still holds its lineage: {exc}")
            presented = True
        if presented:
            raise CertificateError(
                f"{host} is served with the certificate of its own",
                details=(
                    "Give it back to the shared certificate first, or remove the name: "
                    "noust domain certificate APP NAME --shared"
                ),
            )

    def own_names_of(self, primary: str) -> list[str]:
        """
        List the names of an application that hold a certificate of their own.

        Args:
            primary: The application's primary domain.

        Returns:
            Those names, the ones switched off included: their lineages exist all the same.
        """
        try:
            records = self.store.list_domains(primary)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.warning(f"Could not read the domains of {primary}: {exc}")
            return []
        return own_names(records)

    def delete_name(self, name: str, *, with_application: bool = False) -> bool:
        """
        Delete the certificate a name held on its own, without revoking it.

        A lineage that is already gone is not an error: the caller wanted it absent. Its
        settings go with it, so the name starts over if it takes a certificate again.

        Args:
            name: The name, a wildcard included.
            with_application: The application that serves it is being deleted, so nothing
                presents the lineage any more.

        Returns:
            True when no certificate remains for it.

        Raises:
            CertificateError: The name is not a domain, an application still serves it with
                a certificate of its own, or certbot refused (its words are the details).
        """
        host = self._validated_name(name)
        lineage = lineage_name(host)
        if not with_application:
            self._refuse_while_presented(host)
        if (self.LIVE_DIR / lineage / "fullchain.pem").exists():
            result = self._exec(
                ["certbot", "delete", "--cert-name", lineage, "--non-interactive"],
                timeout=_ISSUE_TIMEOUT,
            )
            if not result.success:
                raise CertificateError(
                    f"Failed to delete the certificate of {host}",
                    details=(result.stderr or result.stdout).strip(),
                )
        self.certificates.forget(host)
        return True

    def _covering_lineage(self, names: Sequence[str]) -> str | None:
        """
        Find a lineage that already covers every one of some names.

        Args:
            names: The names an application answers on.

        Returns:
            The lineage's name, when ``ssl.reuse_wildcard`` is on and one with a
            wildcard covers all of them; None otherwise, including when certbot's
            list cannot be read (an order does not wait on it).
        """
        if not self.acme.config.get("ssl.reuse_wildcard", True):
            return None
        certificates = self._query_certificates()
        if not certificates:
            return None
        for certificate in certificates:
            if not any(is_wildcard(name) for name in certificate.domains):
                continue
            if all(
                name in certificate.domains
                or any(wildcard_covers(held, name) for held in certificate.domains)
                for name in names
            ):
                return certificate.name
        return None

    def _serve_lineage(
        self, primary: str, lineage: str, requested: Sequence[str], *, assign: bool = False
    ) -> bool:
        """
        Serve an application with a lineage that is not the one under its own name.

        Args:
            primary: The application's primary domain.
            lineage: The lineage to serve.
            requested: The names the application answers on.
            assign: Record the choice (the lineage was found, not chosen).

        Returns:
            True: the lineage covers every name, so there is nothing to order.

        Raises:
            CertificateError: The lineage is gone or does not cover a name.
        """
        directory = self.LIVE_DIR / lineage
        if not (directory / "fullchain.pem").exists():
            raise CertificateError(
                f"The certificate {lineage}, which {primary} is served with, is not on disk",
                details=f"Order it again, or give {primary} its own: noust cert use {primary} --acme",
            )
        certificates = {c.name: c for c in self._query_certificates() or []}
        held = certificates[lineage].domains if lineage in certificates else []
        missing = [
            name
            for name in requested
            if name not in held and not any(wildcard_covers(entry, name) for entry in held)
        ]
        if held and missing:
            raise CertificateError(
                f"The certificate {lineage} does not cover {', '.join(missing)}",
                details=f"Give {primary} its own certificate: noust cert use {primary} --acme",
            )
        if assign:
            self.certificates.set_settings(
                CertificateSettings(
                    domain=primary,
                    source=SOURCE_LINEAGE,
                    name=lineage,
                    updated_by=current_actor_name(),
                )
            )
            audit.record(
                "certs.assign",
                target=f"app:{primary}",
                details={"source": SOURCE_LINEAGE, "name": lineage, "automatic": True},
            )
        self.logger.info(f"{primary} is served with {lineage}, which covers it")
        paths = self.served_paths(primary)
        self._store_ssl_state(
            primary, enabled=True, certificate=str(paths.fullchain), key=str(paths.privkey)
        )
        return True

    def _serve_uploaded(
        self, primary: str, settings: CertificateSettings, requested: Sequence[str]
    ) -> bool:
        """
        Serve an application with a certificate that was uploaded.

        Args:
            primary: The application's primary domain.
            settings: Its settings, naming the upload.
            requested: The names the application answers on.

        Returns:
            True: nothing is ordered for an uploaded certificate.

        Raises:
            CertificateError: The files are gone or the certificate does not cover a name.
        """
        from noust.managers.custom_certificates import covers

        name = settings.name or ""
        record = self.certificates.get_custom(name)
        if record is None or not custom_fullchain(name).exists():
            raise CertificateError(
                f"The uploaded certificate {name}, which {primary} is served with, is gone",
                details=f"Upload it again: noust cert upload {name} --cert FILE --key FILE",
            )
        missing = [host for host in requested if not covers(record.names, host)]
        if missing:
            raise CertificateError(
                f"The uploaded certificate {name} does not cover {', '.join(missing)}",
                details="It covers " + (", ".join(record.names) or "nothing") + ". Upload one that "
                f"includes them, or give {primary} a certificate of its own: "
                f"noust cert use {primary} --acme",
            )
        self.logger.info(f"{primary} is served with the uploaded certificate {name}")
        self._store_ssl_state(
            primary,
            enabled=True,
            certificate=str(custom_fullchain(name)),
            key=str(custom_key(name)),
        )
        return True

    def reissue(
        self,
        domain: str,
        names: Sequence[str],
        *,
        nginx: bool = False,
        apache: bool = False,
    ) -> bool:
        """
        Make a lineage cover exactly some names - fewer, usually - and no others.

        A name removed from an application stays on its certificate until the next
        order, and a certificate renews with all its names: when one of them no
        longer points here the renewal fails for every other. This orders the
        certificate again with only the names that remain.

        Args:
            domain: The lineage, which is the application's primary domain.
            names: Every name the certificate is to cover, the lineage's first.
            nginx: Prove control through the nginx plugin.
            apache: Prove control through the apache plugin.

        Returns:
            True when an order was placed; False when the certificate already covers
            exactly those names, or the application's certificate is not a lineage
            Noust orders.

        Raises:
            CertificateError: A name is not valid, or the order failed.
        """
        require_server_role("certificates")
        primary = self._validated(domain)
        wanted = [self._validated_name(name) for name in names]
        if primary not in wanted:
            raise CertificateError(f"The certificate of {primary} must still cover {primary}")
        settings = self.certificate_settings(primary)
        if settings.source != SOURCE_ACME or not self.cert_exists(primary):
            return False
        covered = self._existing_coverage(primary)
        if set(covered) == set(wanted):
            return False
        dns_account = settings.dns_provider if settings.challenge == CHALLENGE_DNS else None
        cmd = self._build_issue_command(
            wanted,
            email=None,
            webroot=None,
            standalone=False,
            nginx=nginx,
            apache=apache,
            expand=False,
            dry_run=False,
            dns_account=dns_account,
        )
        result = self._exec(cmd, timeout=_ISSUE_TIMEOUT)
        if not result.success:
            output = _certbot_failure_output(result)
            raise CertificateError(
                f"Failed to order the certificate of {primary} again without "
                f"{', '.join(sorted(set(covered) - set(wanted)))}",
                details=output or "Check that the remaining names resolve to this host.",
                output=output or None,
            )
        self._install_deploy_hook()
        audit.record(
            "certs.create",
            target=f"cert:{primary}",
            details={"action": "reissue", "dropped": sorted(set(covered) - set(wanted))},
        )
        return True

    def _build_issue_command(
        self,
        domains: Sequence[str],
        *,
        email: str | None,
        webroot: Path | None,
        standalone: bool,
        nginx: bool,
        apache: bool,
        expand: bool,
        dry_run: bool,
        dns_account: str | None = None,
        force_renewal: bool = False,
        cert_name: str | None = None,
    ) -> list[str]:
        """
        Assemble the ``certbot certonly`` argument vector.

        Args:
            domains: Validated domains, primary first.
            email: Email for registration, or None to register without one.
            webroot: Webroot path, which also selects the webroot plugin.
            standalone: Use the standalone plugin.
            nginx: Prefer the nginx plugin.
            apache: Prefer the apache plugin.
            expand: Add ``--expand``.
            dry_run: Add ``--dry-run``.
            dns_account: Prove control with the DNS challenge through this account
                instead of any of the plugins above.
            force_renewal: Add ``--force-renewal``.
            cert_name: The lineage, when it is not named after the first domain (a wildcard's).

        Returns:
            The full argument vector.
        """
        primary = cert_name or domains[0]
        # --cert-name pins the lineage: the same domain always renews and
        # expands in place instead of spawning example.com-0001.
        cmd = ["certbot", "certonly", "--cert-name", primary]

        email = email or self.config.ssl_email
        if email:
            cmd.extend(["--email", email])
        else:
            cmd.append("--register-unsafely-without-email")

        cmd.extend(["--non-interactive", "--agree-tos"])
        cmd.extend(self._acme_args())
        if dns_account is not None:
            cmd.extend(self._dns_args(dns_account))
        else:
            cmd.extend(self._authenticator_args(webroot, standalone, nginx, apache))

        for name in domains:
            cmd.extend(["-d", name])

        if expand:
            cmd.append("--expand")
        if force_renewal:
            cmd.append("--force-renewal")
        if dry_run:
            cmd.append("--dry-run")

        return cmd

    def _authenticator_args(
        self,
        webroot: Path | None,
        standalone: bool,
        nginx: bool,
        apache: bool,
    ) -> list[str]:
        """
        Choose how certbot should prove control of the domain.

        Args:
            webroot: Explicit webroot path, which selects the webroot plugin.
            standalone: Use the standalone plugin.
            nginx: Prefer the nginx plugin.
            apache: Prefer the apache plugin.

        Returns:
            The authenticator arguments.
        """
        if nginx or apache:
            wanted = "nginx" if nginx else "apache"
            if self._check_certbot_plugin(wanted):
                if wanted == "nginx" and self._nginx_plugin_clashes():
                    return ["--webroot", "-w", str(webroot or DEFAULT_WEBROOT)]
                return [f"--{wanted}"]
            self.logger.warning(
                f"certbot {wanted} plugin not installed. Using the webroot method instead. "
                f"Install it with: apt install python3-certbot-{wanted}"
            )
            return ["--webroot", "-w", str(webroot or DEFAULT_WEBROOT)]

        if standalone:
            return ["--standalone"]

        if webroot is not None:
            return ["--webroot", "-w", str(webroot)]

        if self.runner.exists("nginx"):
            if self._check_certbot_plugin("nginx"):
                if self._nginx_plugin_clashes():
                    return ["--webroot", "-w", str(DEFAULT_WEBROOT)]
                return ["--nginx"]
            self.logger.warning(
                "certbot nginx plugin not installed. Using the webroot method. "
                "Install it with: apt install python3-certbot-nginx"
            )
            return ["--webroot", "-w", str(DEFAULT_WEBROOT)]

        return ["--standalone"]

    def _store_ssl_state(
        self,
        domain: str,
        *,
        enabled: bool,
        certificate: str | None = None,
        key: str | None = None,
    ) -> None:
        """
        Record the SSL state of a domain in the store.

        Args:
            domain: Domain name.
            enabled: Whether the site now serves TLS.
            certificate: Path to the full chain, when enabling.
            key: Path to the private key, when enabling.
        """
        try:
            if enabled:
                self.store.update_site_ssl(
                    domain=domain,
                    ssl=True,
                    ssl_certificate=certificate,
                    ssl_key=key,
                )
            else:
                self.store.update_site_ssl(domain=domain, ssl=False)

            app = self.store.get_app(domain)
            if app:
                app.ssl_enabled = enabled
                app.ssl_certificate = certificate
                app.ssl_key = key
                self.store.update_app(app)
        except (NoustError, sqlite3.Error) as exc:
            self.logger.debug(f"Could not update SSL in store: {exc}")

    # -- Self-signed material ------------------------------------------------

    def generate_self_signed(
        self,
        hostname: str,
        cert_path: Path,
        key_path: Path,
        alt_names: Sequence[str] | None = None,
    ) -> bool:
        """
        Mint a self-signed certificate for a host, or keep a valid one.

        This exists for the panel: TLS is mandatory beyond loopback, and a
        machine without a public domain still needs something to serve. The
        certificate is ECDSA P-256 with ``subjectAltName`` (browsers ignore
        the common name) for the host, the machine's own names and addresses
        and whatever ``NOUST_TLS_NAMES`` adds. The pair is written owner-only
        through the filesystem seam, and a pair already on disk that is still
        valid, ECDSA and carries names is left alone, because reminting on
        every start would churn the fingerprint the operator's browser has
        already stored an exception for. A pair from before 3.1 (RSA, no
        names) is replaced once.

        Args:
            hostname: Name or address the certificate is issued to.
            cert_path: Destination for the certificate, created 0600.
            key_path: Destination for the private key, created 0600.
            alt_names: ``DNS:name`` and ``IP:address`` entries for
                ``subjectAltName``; the machine's own by default
                (:func:`noust.central.setup.certificate_names`).

        Returns:
            True when a new pair was written, False when the existing pair was
            reused.

        Raises:
            CertificateError: When the hostname cannot go into a certificate
                subject, or when openssl fails or prints no usable pair.
        """
        name = hostname.strip()
        if not name or not _SUBJECT_NAME.match(name):
            raise CertificateError(
                f"Invalid hostname for a self-signed certificate: {hostname!r}",
                details=(
                    "The name goes into the certificate subject. Use a bare host "
                    "name or address such as panel.internal or 192.0.2.10."
                ),
            )

        if self._reusable_pair(cert_path, key_path):
            self.logger.debug(f"Reusing the self-signed certificate at {cert_path}")
            return False

        if alt_names is None:
            from noust.central.setup import certificate_names

            alt_names = certificate_names(name)
        names = list(alt_names)
        for entry in names:
            # The entries are joined into one -addext argument: one that is
            # not exactly DNS:name or IP:address could add extensions.
            if not _ALT_NAME.match(entry):
                raise CertificateError(
                    f"Invalid name for a self-signed certificate: {entry!r}",
                    details="Names are DNS:host.example.com or IP:192.0.2.10.",
                )
        if not names:
            raise CertificateError(
                f"A self-signed certificate for {name} needs at least one name",
                details="Pass DNS:host.example.com or IP:192.0.2.10 entries, or none for the "
                "machine's own.",
            )

        # The key is asked for on stdout instead of letting openssl write the
        # files itself: that is what lets both files be created 0600 through
        # the filesystem seam, with no window at another mode and no stray
        # privkey.pem in the working directory. The runner is called directly
        # because _run logs command output at debug level, and this output is
        # a private key.
        result = self.runner.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-sha256",
                "-days",
                str(_SELF_SIGNED_DAYS),
                "-nodes",
                "-subj",
                f"/CN={name}",
                "-addext",
                f"subjectAltName={','.join(names)}",
                # A leaf that serves TLS and signs nothing else: without
                # CA:FALSE a certificate trusted by hand would be a root that
                # can vouch for any name.
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "keyUsage=critical,digitalSignature",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-keyout",
                "/dev/stdout",
            ],
            timeout=60,
        )
        if not result.success:
            raise CertificateError(
                f"openssl could not create a self-signed certificate for {name}",
                details=(result.stderr or result.stdout).strip()
                or f"openssl req exited with {result.exit_code} and no output.",
            )

        key_pem = pem_block(result.stdout, "PRIVATE KEY")
        cert_pem = pem_block(result.stdout, "CERTIFICATE")
        if key_pem is None or cert_pem is None:
            raise CertificateError(
                f"openssl reported success but printed no usable key pair for {name}",
                details=(
                    "Expected a PRIVATE KEY and a CERTIFICATE block on stdout. "
                    "Check the installation with 'openssl version'."
                ),
            )

        self.fs.make_dir(cert_path.parent, mode=SECRET_DIR_MODE)
        self.fs.write_text(key_path, key_pem, mode=SECRET_MODE)
        self.fs.write_text(cert_path, cert_pem, mode=SECRET_MODE)
        self.logger.debug(f"Minted a self-signed certificate for {name} at {cert_path}")
        return True

    def _reusable_pair(self, cert_path: Path, key_path: Path) -> bool:
        """
        Report whether an existing minted pair can keep serving.

        Expiry and kind are checked, not the subject: a self-signed
        certificate is trusted by its fingerprint, so replacing it whenever
        the panel is started with a different ``--host`` would invalidate that
        trust for no gain in return. The kind is what 3.1 changed: a pair from
        before it (RSA, no ``subjectAltName``) is not one a browser can trust
        by any means, so it is replaced once, and the operator's browser asks
        about the new fingerprint once.

        Args:
            cert_path: Certificate the pair would serve.
            key_path: Private key belonging to it.

        Returns:
            True when both files exist, the certificate is not about to expire,
            is ECDSA and carries ``subjectAltName``. A certificate openssl
            cannot read answers False, so a corrupt pair is reminted instead
            of served.
        """
        if not cert_path.exists() or not key_path.exists():
            return False
        result = self._exec(
            [
                "openssl",
                "x509",
                "-in",
                str(cert_path),
                "-noout",
                "-text",
                "-checkend",
                str(_SELF_SIGNED_MIN_VALIDITY),
            ],
        )
        if not result.success:
            return False
        if "id-ecPublicKey" not in result.stdout or "Subject Alternative Name" not in result.stdout:
            self.logger.debug(f"Replacing {cert_path}: not ECDSA or without names (pre-3.1)")
            return False
        return True

    # -- Renewal and removal -----------------------------------------------

    def renew(
        self,
        domain: str | None = None,
        force: bool = False,
        dry_run: bool = False,
    ) -> bool:
        """
        Renew certificates.

        An application's certificates are all of its lineages: the one under its primary
        domain and one for each name that holds a certificate of its own. Each is renewed
        by its own certbot command, so a lineage that cannot be (a name whose DNS stopped
        pointing here) does not keep the others from it, and every one that failed is named.

        Args:
            domain: Lineage to renew, or None for every certificate that is due. An
                application's primary domain stands for all of its lineages.
            force: Renew even when the certificate is not near expiry.
            dry_run: Rehearse the renewal against the staging environment.

        Returns:
            True when certbot reported success for every lineage asked for.

        Raises:
            CertificateError: When the domain is invalid or renewal fails.
        """
        require_server_role("certificates")
        validated = self._validated(domain) if domain else None
        lineages: list[str | None] = [None]
        if validated:
            settings = self.certificate_settings(validated)
            if settings.source == SOURCE_CUSTOM:
                raise CertificateError(
                    f"{validated} is served with an uploaded certificate, which is not renewed",
                    details="Upload the new one over it: noust cert upload NAME --cert FILE --key FILE",
                )
            lineages = [validated, *self.own_lineages(validated)]

        failures: list[tuple[str | None, str, CertificateError]] = []
        for lineage in lineages:
            try:
                self._renew_lineage(lineage, force=force, dry_run=dry_run)
            except CertificateError as exc:
                failures.append((lineage, exc.output or exc.details or exc.message, exc))
        if not failures:
            return True
        if len(failures) == 1:
            raise failures[0][2]
        raise CertificateError(
            f"Certificate renewal failed for {', '.join(str(name) for name, _, _ in failures)}",
            details="\n\n".join(f"{name}:\n{output}" for name, output, _ in failures),
            output="\n\n".join(output for _, output, _ in failures) or None,
        )

    def _renew_lineage(self, lineage: str | None, *, force: bool, dry_run: bool) -> None:
        """
        Run one ``certbot renew``.

        Args:
            lineage: The lineage to renew, or None for every certificate that is due.
            force: Renew even when the certificate is not near expiry.
            dry_run: Rehearse the renewal against the staging environment.

        Raises:
            CertificateError: certbot refused; a lineage whose DNS does not point here is
                named first, and certbot's output is carried verbatim.
        """
        # Every caller is a command or a console job somebody is waiting on. certbot, run
        # without a terminal, sleeps a random time of up to eight minutes first (it is meant for
        # the cron and the timer, and spreads the load on the authority): with nothing printed,
        # that looks like a hang. The timer certbot ships is certbot's own and keeps the sleep.
        cmd = ["certbot", "renew", "--non-interactive", "--no-random-sleep-on-renew"]
        if lineage:
            cmd.extend(["--cert-name", lineage])
        if force:
            cmd.append("--force-renewal")
        if dry_run:
            cmd.append("--dry-run")

        result = self._exec(cmd, timeout=_RENEW_TIMEOUT)
        if result.success:
            return
        output = _certbot_failure_output(result)
        # A bulk "renew everything" failure can span several unrelated
        # domains; diagnosing DNS only when one was named keeps this to a
        # single lookup instead of re-reading every lineage from certbot.
        diagnosis = _diagnose_challenge_failure(output, [lineage] if lineage else ())
        if diagnosis is not None:
            message, details = diagnosis
            raise CertificateError(message, details=details, output=output or None)
        raise CertificateError(
            "Certificate renewal failed",
            details=output or "Run 'certbot renew --dry-run' to see what the ACME server reports.",
            output=output or None,
        )

    def renew_and_report(
        self, domain: str | None = None, force: bool = False
    ) -> list[CertificateInfo] | None:
        """
        Renew certificates and say which ones were renewed.

        certbot's own summary changes wording between versions; what a
        renewal changes is the certificate, so the list is read before and
        after and a certificate whose expiry moved is one that was renewed.

        Args:
            domain: Lineage to renew, or None for every certificate that is due.
            force: Renew even when the certificate is not near expiry.

        Returns:
            Each certificate renewed, as certbot lists it now (its domains and
            new expiry); empty when none was due; None when certbot's list
            could not be read before or after, so which ones cannot be told.

        Raises:
            CertificateError: When the domain is invalid or renewal fails.
        """
        before = self._query_certificates()
        self.renew(domain=domain, force=force)
        after = self._query_certificates()
        if before is None or after is None:
            return None
        expiries = {certificate.name: _expiry_stamp(certificate) for certificate in before}
        return [
            certificate
            for certificate in after
            if certificate.name in expiries
            and _expiry_stamp(certificate) != expiries[certificate.name]
        ]

    def revoke(self, domain: str, delete: bool = True) -> bool:
        """
        Revoke a certificate.

        Args:
            domain: Domain name.
            delete: Also delete the certificate files.

        Returns:
            True when the certificate was revoked.

        Raises:
            CertificateError: When no such certificate exists or revocation
                fails.
        """
        primary = self._validated(domain)
        self._refuse_while_presented(primary)
        if self.certificate_settings(primary).source != SOURCE_ACME:
            raise CertificateError(
                f"{primary} is not served with a certificate Noust ordered",
                details="Revoke an uploaded certificate with the authority that issued it, and "
                "remove the upload here.",
            )
        if not self.cert_exists(primary):
            raise CertificateError(
                f"Certificate not found: {primary}",
                details=f"Nothing to revoke under {self.LIVE_DIR / primary}.",
            )

        cmd = [
            "certbot",
            "revoke",
            "--cert-path",
            str(self.get_cert_path(primary).fullchain),
            "--non-interactive",
        ]
        if delete:
            cmd.append("--delete-after-revoke")

        result = self._exec(cmd, timeout=_ISSUE_TIMEOUT)
        if not result.success:
            raise CertificateError(
                f"Failed to revoke certificate for {primary}",
                details=(result.stderr or result.stdout).strip(),
            )

        self._store_ssl_state(primary, enabled=False)
        self.logger.debug(f"Revoked certificate for: {primary}")
        return True

    def delete(self, domain: str) -> bool:
        """
        Delete a certificate without revoking it.

        Deleting a lineage that is already gone is not an error: the caller
        wanted it absent and it is absent.

        Args:
            domain: Domain name.

        Returns:
            True when no certificate remains for the domain.

        Raises:
            CertificateError: When the domain is invalid or deletion fails.
        """
        primary = self._validated(domain)
        self._refuse_while_presented(primary)
        settings = self.certificate_settings(primary)
        if settings.source != SOURCE_ACME:
            # What the site was served with is not this lineage's to delete: an
            # upload stays uploaded, a shared lineage stays shared.
            self.certificates.forget(primary)
            self._store_ssl_state(primary, enabled=False)
            return True
        if not (self.LIVE_DIR / primary / "fullchain.pem").exists():
            self.logger.debug(f"No certificate to delete for: {primary}")
            self.certificates.forget(primary)
            self._store_ssl_state(primary, enabled=False)
            return True

        result = self._exec(
            ["certbot", "delete", "--cert-name", primary, "--non-interactive"],
            timeout=_ISSUE_TIMEOUT,
        )
        if not result.success:
            raise CertificateError(
                f"Failed to delete certificate for {primary}",
                details=(result.stderr or result.stdout).strip(),
            )

        self.certificates.forget(primary)
        self._store_ssl_state(primary, enabled=False)
        return True

    def setup_auto_renewal(self) -> bool:
        """
        Make certificates renew themselves.

        Prefers the systemd timer the certbot packages ship; falls back to a
        cron entry for systems that have neither the timer nor systemd.

        Returns:
            True when automatic renewal is in place.
        """
        self._install_deploy_hook()
        if self._exec(["systemctl", "enable", "certbot.timer"]).success:
            self._exec(["systemctl", "start", "certbot.timer"])
            return True

        try:
            self.fs.make_dir(_CRON_FILE.parent)
            self.fs.write_text(_CRON_FILE, _CRON_LINE, mode=_CRON_MODE)
        except OSError as exc:
            self.logger.error(f"Could not install the renewal cron entry: {exc}")
            return False

        return True

    def _install_deploy_hook(self) -> bool:
        """
        Put the script that loads renewed certificates where certbot runs it.

        Returns:
            True when it is in place. An existing file that Noust did not write is
            left alone: it is the operator's, and says what happens after a renewal.
        """
        path = self.LETSENCRYPT_DIR / _DEPLOY_HOOK
        try:
            if path.exists() and "Generated by Noust" not in path.read_text(encoding="utf-8"):
                self.logger.debug(f"{path} is not Noust's; it is kept")
                return False
            self.fs.make_dir(path.parent, parents=True)
            self.fs.write_text(path, _DEPLOY_HOOK_TEXT, mode=_DEPLOY_HOOK_MODE)
        except OSError as exc:
            self.logger.warning(f"Could not install the renewal hook {path}: {exc}")
            return False
        return True

    def test_cert(self, domain: str) -> CertificateTest:
        """
        Inspect a certificate file with openssl.

        Args:
            domain: Domain name.

        Returns:
            The validity window, or the reason it could not be read.

        Raises:
            CertificateError: When the domain is not a valid domain name.
        """
        primary = self._validated(domain)
        if not self.cert_exists(primary):
            return CertificateTest(valid=False, error="Certificate not found")

        cert_path = self.get_cert_path(primary).fullchain
        result = self._exec(["openssl", "x509", "-in", str(cert_path), "-noout", "-dates"])

        if not result.success:
            return CertificateTest(valid=False, error=result.stderr.strip() or "openssl failed")

        not_before: str | None = None
        not_after: str | None = None
        for line in result.stdout.split("\n"):
            if line.startswith("notBefore="):
                not_before = line.split("=", 1)[1].strip()
            elif line.startswith("notAfter="):
                not_after = line.split("=", 1)[1].strip()

        return CertificateTest(
            valid=True,
            not_before=not_before,
            not_after=not_after,
            path=str(cert_path),
        )
