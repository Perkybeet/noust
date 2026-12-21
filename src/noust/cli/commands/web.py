# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The ``noust web`` command group.

This is the only way the panel is started in practice, so the security posture
of a deployment is decided here. These rules follow from the panel being a
root shell with a login form:

- **Everything ``SecurityConfig`` can enforce is reachable from the command
  line.** A flag that only exists in Python is a flag nobody sets, which is how
  a panel ends up running with ``require_https=False`` and an empty whitelist.
- **Binding beyond loopback without TLS is an error, not a warning.** A
  warning scrolls past; the operator wanted the panel up, and it comes up. So
  ``--host 0.0.0.0`` is refused unless the panel terminates TLS itself - with
  a pair the operator brings, or a self-signed one Noust mints - or cleartext
  is accepted in so many words with ``--insecure-http``. A whitelist restricts
  who may connect but encrypts nothing, so it does not lift the requirement.
  The decision is made about the address that would be bound, not about the
  string typed: "", ``*``, ``0``, ``::`` and a name that resolves to 0.0.0.0
  are all the same socket, and a set of known-good host strings recognised one
  of them.
- **A console that must survive a reboot is a systemd unit, not a daemon.**
  ``noust web enable`` writes ``noust-web.service`` through ServiceManager,
  validated by the same rules as ``start``, and prints the token on the
  operator's terminal. The unit runs ``noust web start --under-systemd``, which
  prints no token: its standard output is the journal.
- **``noust web token`` reports; it does not rotate.** The command people run to
  look the root credential up cannot be the command that revokes it. Issuing
  takes ``--new`` and a confirmation that names what stops working.

Two structural notes about the Click migration:

- The command bodies hold no logic. Every command parses its options and hands
  them to a private ``_start`` / ``_stop`` / ``_token`` helper, which is also
  what the surviving ``handle_web`` argparse-shaped entry point calls. One
  implementation, two front doors: ``noust.cli.parser`` itself is gone, but
  ``handle_web`` is kept and tested directly so it cannot drift from the Click
  commands.
- ``--verbose``, ``--dry-run`` and ``--no-color`` are accepted after the
  subcommand, as they always were, but they do not become per-command
  parameters: :func:`global_flags` declares them with ``expose_value=False`` and
  folds them into the shared :class:`~noust.cli.app.Context`. That is what
  distinguishes re-exposing a global flag from redeclaring it, and redeclaring
  it is the argparse bug this migration exists to remove.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar

import click

from noust.cli.app import Context, NoustGroup, global_flags, json_option, pass_context
from noust.core import web_stack
from noust.core.exceptions import NoustError, ServiceError
from noust.core.fs import SECRET_MODE, get_fs
from noust.core.logger import Logger
from noust.core.server_text import say
from noust.managers.console_service import (
    PANEL_TLS_CERT,
    WEB_UNIT,
    WEB_UNIT_FILE,
    StartOptions,
    _build_security_config,
    _check_dependencies,
    _console_upstream,
    _dependencies_ready,
    _ensure_self_signed,
    _install_and_start,
    _port_in_use,
    _print_banner,
    _refresh_unit,
    _report_shortfall,
    _report_taken_port,
    _restart,
    _running_daemon_pid,
    _say_how_to_mend,
    _service_manager,
    _service_status,
    _service_unit_path,
    _start,
    _stop,
    get_pid_file,
    provide_stack,
)

if TYPE_CHECKING:
    from noust.web.auth import SecurityConfig


log = logging.getLogger("noust.cli.commands.web")


F = TypeVar("F", bound=Callable[..., Any])

#: ``--daemon``, for the two commands that may background the console.
_daemon_option = click.option(
    "-d",
    "--daemon",
    is_flag=True,
    help="Run in the background, until 'noust web stop' or the next reboot. "
    "'noust web enable' survives reboots.",
)


def _exit(code: int) -> NoReturn:
    """
    End the current command with an exit status.

    Args:
        code: Process exit status.

    Raises:
        click.exceptions.Exit: Always; this is how Click unwinds a command.
    """
    click.get_current_context().exit(code)


def add_start_arguments(parser: ArgumentParser) -> None:
    """
    Register the options that decide how exposed a panel is.

    The legacy argparse parser calls this for ``web start`` and ``web restart``
    so that both accept exactly the same security flags.

    Args:
        parser: The subcommand parser to extend.
    """
    parser.add_argument(
        "--host",
        "-H",
        default="127.0.0.1",
        help="Host to bind to (default: 127.0.0.1). Anything else requires TLS "
        "(--tls-cert/--tls-key or --self-signed) or --insecure-http",
    )
    parser.add_argument("--port", "-p", type=int, default=8080, help="Port to listen on")
    parser.add_argument("--daemon", "-d", action="store_true", help="Run in background as daemon")
    parser.add_argument(
        "--require-https",
        action="store_true",
        help="Serve TLS directly and refuse cleartext requests. Needs --tls-cert and --tls-key, "
        "or --self-signed",
    )
    parser.add_argument("--tls-cert", default=None, help="Path to the TLS certificate chain")
    parser.add_argument("--tls-key", default=None, help="Path to the TLS private key")
    parser.add_argument(
        "--self-signed",
        action="store_true",
        help="Serve TLS with a self-signed certificate, minted under /etc/noust/panel-tls "
        "and reused while it is valid",
    )
    parser.add_argument(
        "--insecure-http",
        action="store_true",
        help="Serve cleartext HTTP beyond loopback. The access token and the session "
        "cookie cross the network unencrypted",
    )
    parser.add_argument(
        "--allow-ip",
        action="append",
        default=None,
        metavar="ADDR/CIDR",
        help="Only answer this address or network. Repeatable",
    )
    parser.add_argument(
        "--trusted-proxy",
        action="append",
        default=None,
        metavar="ADDR/CIDR",
        help="Believe X-Forwarded-For and X-Forwarded-Proto from this peer. Declare your "
        "TLS terminating proxy here so the session cookie is issued with Secure",
    )


def _start_options(args: Namespace) -> StartOptions:
    """
    Read start options off an argparse namespace.

    Args:
        args: Parsed command line arguments.

    Returns:
        The same options the Click command builds directly.
    """
    return StartOptions(
        host=getattr(args, "host", None) or "127.0.0.1",
        port=getattr(args, "port", None) or 8080,
        daemon=bool(getattr(args, "daemon", False)),
        require_https=bool(getattr(args, "require_https", False)),
        tls_cert=getattr(args, "tls_cert", None),
        tls_key=getattr(args, "tls_key", None),
        self_signed=bool(getattr(args, "self_signed", False)),
        insecure_http=bool(getattr(args, "insecure_http", False)),
        allow_ip=tuple(getattr(args, "allow_ip", None) or ()),
        trusted_proxy=tuple(getattr(args, "trusted_proxy", None) or ()),
    )


def build_security_config(args: Namespace) -> SecurityConfig:
    """
    Turn parsed argparse arguments into a security configuration.

    Args:
        args: Parsed command line arguments.

    Returns:
        The configuration the server should run with.

    Raises:
        SecurityError: When the requested combination would put a root panel on
            a network unprotected.
    """
    return _build_security_config(_start_options(args))


def console_security_config(options: StartOptions) -> SecurityConfig:
    """
    Build the console's security configuration for another front door.

    ``noust central run`` serves the same console as ``noust web start``, so
    it goes through the same checks: the refusal to expose it without TLS,
    the TLS pair, the allowlist.

    Args:
        options: How the console is to be exposed.

    Returns:
        The configuration to serve with.

    Raises:
        SecurityError: When the combination would expose it unprotected.
    """
    return _build_security_config(options)


def ensure_console_certificate(host: str, logger: Logger, verbose: bool) -> Path:
    """
    Put a self-signed pair at the console's TLS paths, minting it if needed.

    Args:
        host: The normalised bind address, which names the certificate subject.
        logger: Logger for the report.
        verbose: Whether the certificate manager should log verbosely.

    Returns:
        The certificate's path.

    Raises:
        NoustError: When the pair cannot be created.
    """
    _ensure_self_signed(host, logger, verbose)
    return PANEL_TLS_CERT


def print_console_banner(
    config: SecurityConfig, token: str, notes: Sequence[str], grants: str | None = None
) -> None:
    """
    Print the banner that hands the operator a console and its token.

    Args:
        config: The configuration the console runs with.
        token: The access token issued for it.
        notes: Lines closing the banner.
        grants: What the token opens, as the banner says it; the machine's root when None.
    """
    _print_banner(config, token, notes, grants)


def _service_payload(status: dict[str, Any] | None) -> dict[str, Any]:
    """
    Describe the console's unit for ``noust web status``.

    Args:
        status: What systemd said, or None when the unit is not installed.

    Returns:
        ``installed``, and when it is, whether it runs, starts at boot, and
        systemd's own state words.
    """
    if status is None:
        return {"unit": WEB_UNIT_FILE, "installed": False}
    return {
        "unit": WEB_UNIT_FILE,
        "installed": True,
        "active": bool(status["active"]),
        "enabled": bool(status["enabled"]),
        "active_state": status.get("active_state", ""),
        "sub_state": status.get("sub_state", ""),
    }


def _process_detail(pid: int, payload: dict[str, Any]) -> None:
    """
    Add memory and start time for a running console to a status payload.

    Extra detail is a nicety; psutil may be missing or the process may have
    exited between the check and the query. Either is expected and reported at
    debug level; anything else is a bug in this function and must not be
    reported as a cosmetic warning.

    Args:
        pid: The console's process.
        payload: The payload to extend in place.
    """
    try:
        import psutil
    except ImportError:
        log.debug("psutil is not installed; skipping extra process detail")
        return
    try:
        proc = psutil.Process(pid)
        payload["memory_mb"] = round(proc.memory_info().rss / 1024 / 1024, 1)
        payload["started"] = proc.create_time()
    except psutil.Error as exc:
        log.debug("Could not read extra process detail for pid %s: %s", pid, exc)


def _status(verbose: bool, *, json_output: bool = False) -> int:
    """
    Report whether the panel is running, and how: as the service or the daemon.

    How it runs decides whether it survives a reboot, which is the thing an
    operator who started it with ``-d`` did not know.

    Args:
        verbose: Whether to log verbosely.
        json_output: Print the status as JSON instead of a report.

    Returns:
        Exit code.

    Raises:
        NoustError: The PID file exists but does not hold a PID, and JSON was
            asked for - the ordinary error path, not an invalid JSON body.
    """
    logger = Logger(verbose=verbose)
    service = _service_status(verbose)
    payload: dict[str, Any] = {"status": "not running", "mode": None}

    if service is not None and service["active"]:
        payload.update(status="running", mode="service")
        pid = str(service.get("pid", "")).strip()
        if pid.isdigit() and int(pid) > 0:
            payload["pid"] = int(pid)
            _process_detail(int(pid), payload)
    else:
        pid_file = get_pid_file()
        if pid_file.exists():
            try:
                pid_value = int(pid_file.read_text().strip())
                os.kill(pid_value, 0)
            except ProcessLookupError:
                payload["status"] = "not running (stale PID)"
                get_fs().remove(pid_file, missing_ok=True)
            except ValueError:
                if json_output:
                    raise NoustError("Invalid PID file") from None
                logger.header("Noust Web Interface Status")
                logger.error("Invalid PID file")
                return 1
            else:
                payload.update(status="running", mode="daemon", pid=pid_value)
                _process_detail(pid_value, payload)

    payload["service"] = _service_payload(service)

    if json_output:
        click.echo(json.dumps(payload))
        return 0

    logger.header("Noust Web Interface Status")
    logger.key_value("Status", payload["status"])
    if payload["mode"] == "service":
        boot = "starts at boot" if service and service["enabled"] else "does not start at boot"
        logger.key_value("Runs as", f"{WEB_UNIT_FILE} ({boot})")
    elif payload["mode"] == "daemon":
        logger.key_value("Runs as", "background process (does not survive a reboot)")
    if "pid" in payload:
        logger.key_value("PID", str(payload["pid"]))
    if "memory_mb" in payload:
        logger.key_value("Memory", f"{payload['memory_mb']:.1f} MB")
    if "started" in payload:
        # The number stays in the JSON, where scripts read it; a person is told when.
        started = datetime.fromtimestamp(float(payload["started"])).astimezone()
        logger.key_value("Started", started.strftime("%Y-%m-%d %H:%M:%S %Z"))

    if service is not None and not service["active"]:
        state = service.get("active_state") or "inactive"
        logger.key_value("Service", f"{WEB_UNIT_FILE} is {state}")
        logger.info(f"See why: journalctl -u {WEB_UNIT} -n 50")
    elif payload["mode"] == "daemon":
        logger.info("To keep it running across reboots: noust web stop && noust web enable")
    return 0


def _write_token_file(path: Path, token: str) -> None:
    """
    Put the access key in a file only root reads.

    The mode is given when the file is created (the file system seam writes through a temporary
    file made ``O_EXCL`` and ``O_NOFOLLOW`` and renames it into place), so the key is never
    readable by anyone else, not even for a moment, and a link at ``path`` is replaced, never
    written through.

    Args:
        path: Where the key goes; an absolute path.
        token: The key.

    Raises:
        ServiceError: When the file cannot be written; the console keeps running with the key
            that was issued, which is the thing the sentence says.
    """
    fs = get_fs()
    try:
        fs.write_text(path, token + "\n", mode=SECRET_MODE)
    except OSError as exc:
        raise ServiceError.from_text(
            say("web.token_file_failed", path=str(path), reason=exc.strerror or str(exc))
        ) from exc


def _enable(
    options: StartOptions,
    verbose: bool,
    *,
    dry_run: bool = False,
    token_file: Path | None = None,
) -> int:
    """
    Run the console as ``noust-web.service``: started now, and at every boot.

    The options are validated by the very function ``noust web start`` uses, so
    a service cannot be written for an exposure a start would refuse. The
    token is issued here, before the restart, so the one it replaces stops
    working at once, and printed on this terminal once the service listens;
    the service serves it and prints none, because its output is the journal.
    Running it again with other options rewrites the unit, issues a new token
    and restarts the service.

    Args:
        options: How the operator asked for the console to be exposed.
        verbose: Whether to log verbosely.
        dry_run: Report what would be written and started instead.
        token_file: Where to put the access key instead of printing it, for an installer whose
            output is kept in a log other accounts read.

    Returns:
        Exit code.

    Raises:
        SecurityError: When the requested exposure is not protected.
        ServiceError: When the unit is not Noust's to write, noust is not on
            PATH, the service does not come up, or the key's file cannot be written.
    """
    logger = Logger(verbose=verbose)

    if not _dependencies_ready(logger, verbose, dry_run=dry_run):
        return 1

    config = _build_security_config(options)
    host = config.host

    running = _running_daemon_pid()
    if running is not None:
        logger.error(f"A console already runs in the background (PID: {running})")
        logger.info("Stop it first, so the service can take its port:  noust web stop")
        return 1

    previous = _service_status(verbose)
    was_active = previous is not None and bool(previous["active"])
    # A service already running holds its own port; anything else on it would
    # only make the new service crash-loop.
    if not dry_run and not was_active and _port_in_use(host, config.port):
        _report_taken_port(host, config.port, logger)
        return 1

    service = _install_and_start(options, config, verbose, logger, dry_run=dry_run)
    if service is None:
        return 0
    path, token = service.unit, service.token
    if token is None:  # pragma: no cover - issue_token defaults to True
        return 0

    if token_file is not None:
        _write_token_file(token_file, token)
    _print_banner(
        config,
        token,
        (
            f"Runs as {WEB_UNIT_FILE}: started at boot, restarted if it fails.",
            "Change its options with 'noust web enable'; stop and remove it with "
            "'noust web disable'.",
        ),
        token_file=token_file,
    )
    logger.success(f"{WEB_UNIT_FILE} {'restarted' if was_active else 'enabled and started'}")
    logger.info(f"Unit: {path}")
    logger.info(f"Logs: journalctl -u {WEB_UNIT}")
    return 0


def _disable(verbose: bool, *, dry_run: bool = False) -> int:
    """
    Stop ``noust-web.service``, keep it from starting at boot, and remove it.

    The access token and the console's state under ``/etc/noust`` stay: the
    next start, of either kind, issues a new token anyway.

    Args:
        verbose: Whether to log verbosely.
        dry_run: Report instead of acting; the runner and fs seams hold back
            every change.

    Returns:
        Exit code.

    Raises:
        ServiceError: When the unit at that path is not Noust's.
    """
    logger = Logger(verbose=verbose)

    # Checked before ServiceManager is asked anything: it falls back from
    # noust-web to web.service, which may well be an application's unit.
    if not _service_unit_path().exists():
        logger.info(f"The console is not installed as a service ({WEB_UNIT_FILE})")
        return 0

    _service_manager(verbose).delete_service(WEB_UNIT)

    if dry_run:
        logger.info(f"would stop, disable and remove {WEB_UNIT_FILE}")
        return 0

    logger.success(f"{WEB_UNIT_FILE} stopped, disabled and removed")
    logger.info(
        "Start the console by hand with 'noust web start', or again at boot with 'noust web enable'."
    )
    return 0


def _confirm_token_change(config: SecurityConfig, regenerate: bool) -> None:
    """
    Ask before invalidating credentials that are already in use.

    Nothing is asked when there is nothing to invalidate: the first token and
    the first signing key cost nobody anything.

    Args:
        config: Configuration naming the files that would be rewritten.
        regenerate: Whether the signing key and sessions go too.

    Raises:
        click.Abort: When the operator declines.
    """
    from noust.web.auth import state_file_exists

    in_use = state_file_exists(config.token_file) or (
        regenerate and state_file_exists(config.secret_file)
    )
    if not in_use:
        return

    if regenerate:
        message = (
            f"Rotate the signing key in {config.secret_file} and issue a new access token? "
            "Every open panel session is logged out, the current token stops working, and "
            "every API token and TOTP backup code - hashed with the key being replaced - "
            "stops verifying too"
        )
    else:
        message = (
            f"Replace the access token recorded in {config.token_file}? "
            "The token currently in use stops working immediately"
        )

    click.confirm(message, abort=True)


def _token_status(config: SecurityConfig, logger: Logger) -> int:
    """
    Report what is known about the access token, changing nothing.

    Args:
        config: Configuration naming the files that hold the credentials.
        logger: Logger for the report.

    Returns:
        Exit code.
    """
    from noust.web.auth import state_file_exists

    logger.header("Noust Web Access Token")

    if not state_file_exists(config.token_file):
        logger.key_value("Status", "no token has been issued yet")
        logger.blank()
        logger.info("Issue the first one with: noust web token --new")
        return 0

    issued = datetime.fromtimestamp(config.token_file.stat().st_mtime)
    logger.key_value("Status", "issued")
    logger.key_value("Token file", str(config.token_file))
    logger.key_value("Issued", issued.isoformat(sep=" ", timespec="seconds"))
    logger.blank()
    logger.info(
        "The token is stored as a salted hash, so it cannot be read back here. "
        "If you have lost it, issue a new one with 'noust web token --new'; "
        "the token currently in use stops working."
    )
    return 0


def _token(
    regenerate: bool,
    confirm: bool,
    verbose: bool,
    *,
    issue: bool = False,
    dry_run: bool = False,
) -> int:
    """
    Report the state of the access token, or issue a new one on request.

    Showing is the default because that is what operators run this for. The
    stored token is a salted hash and cannot be read back, so issuing a new one
    is the only way to hold a token again - and it invalidates the one in use,
    which is far too much to do to somebody who only typed ``noust web token``.
    So it takes ``--new`` (or ``--regenerate``) and a confirmation.

    Args:
        regenerate: Also rotate the signing key, revoking every session and
            invalidating every API token and TOTP backup code, all of which
            are hashed with it. Implies issuing a new token.
        confirm: Ask before invalidating credentials that are already in use.
        verbose: Whether to log verbosely.
        issue: Issue a new access token, replacing the one in use.
        dry_run: Report what would be replaced instead of replacing it.

    Returns:
        Exit code.

    Raises:
        click.Abort: When confirmation is asked for and declined.
    """
    logger = Logger(verbose=verbose)

    all_installed, missing_apt, missing_pip = _check_dependencies()
    if not all_installed:
        _report_shortfall(logger, missing_apt)
        _say_how_to_mend(logger, missing_apt, missing_pip)
        return 1

    from noust.web.auth import SecurityConfig, TokenManager

    config = SecurityConfig()

    if not (issue or regenerate):
        return _token_status(config, logger)

    if confirm:
        _confirm_token_change(config, regenerate)

    if dry_run:
        # TokenManager writes the signing key the moment it is constructed, so
        # the rehearsal has to stop before that and not after.
        logger.info(f"would issue a new access token and rewrite {config.token_file}")
        if regenerate:
            logger.info(f"would rotate the signing key in {config.secret_file}")
            logger.info(f"would revoke every session in {config.session_db}")
        return 0

    token_manager = TokenManager(config)

    if regenerate:
        new_token = token_manager.rotate_secrets()
    else:
        new_token = token_manager.generate_master_token()

    logger.success("New access token issued")
    logger.blank()
    print(f"Access Token: {new_token}")
    logger.blank()
    logger.info("Paste it into the login form. It is never accepted in a URL.")

    # A running console reads the token hash and the signing key from the
    # state directory on every verification, so both statements below hold
    # from the moment this command returns, with no restart in between.
    if regenerate:
        logger.warning(
            "All existing sessions have been revoked, and the token issued previously "
            "no longer works, including in a console that is already running"
        )
        logger.warning(
            "Every API token and TOTP backup code was hashed with the signing key just "
            "replaced and no longer verifies. Issue new ones with 'noust token create NAME' "
            "and 'noust 2fa backup-codes'."
        )
    else:
        logger.warning(
            "The token issued previously no longer works, including in a console "
            "that is already running"
        )
    logger.info("A console that is already running accepts the new token now.")

    return 0


def _remove_environment(logger: Logger, *, dry_run: bool) -> int:
    """
    Remove Noust's own copy of the console's packages.

    Args:
        logger: Logger for the report.
        dry_run: Say what would be removed and remove nothing.

    Returns:
        Exit code.

    Raises:
        DependencyError: When the directory is there and Noust did not make it.
    """
    root = web_stack.environment_root()
    if not web_stack.remove_environment(dry_run=dry_run):
        logger.info("There is no copy of the console's packages to remove")
        return 0
    if dry_run:
        logger.info(f"would remove {root}")
        return 0
    logger.success(f"{root} removed")
    if not web_stack.system_verdict().valid and _service_unit_path().exists():
        logger.warning(
            "This system's own packages are not enough for the console, which will not start "
            "again until you run: noust web install"
        )
    return 0


def _renew(
    verbose: bool,
    *,
    restart: bool = False,
    dry_run: bool = False,
) -> int:
    """
    Make Noust's own copy of the console's packages again, from the list this Noust carries.

    Where this server has no copy because its own packages suffice there is nothing to renew.
    The console that runs keeps the packages it started on, and starts using the new ones when
    it restarts: this says which it is. ``restart`` is for an update of Noust, which has already
    restarted the console once and does it again so that it does not run on the old packages
    until somebody remembers.

    Args:
        verbose: Whether to log verbosely.
        restart: Restart the console on the new copy when it runs as a service.
        dry_run: Say what would be done and do none of it.

    Returns:
        Exit code.

    Raises:
        DependencyError: When the copy cannot be made; the one there was is as it was.
        ServiceError: When the console did not come back on the new copy; the previous one was
            put back.
    """
    from noust.managers import console_packages

    logger = Logger(verbose=verbose)
    # The unit of an update of Noust runs this after its own command, whatever way that ended:
    # an install that failed has nothing new to renew with, and the copy there is is the one
    # that was tried.
    ended = os.environ.get("SERVICE_RESULT")
    if ended is not None and ended != "success":
        logger.info(
            f"The update did not end well ({ended}): the console's packages are left as they are"
        )
        return 0

    logger.header("Renewing the console's packages")
    if web_stack.environment_state().state == "absent" and web_stack.system_verdict().valid:
        logger.success(
            "This system's own packages are enough for the console and Noust keeps no copy of "
            "its own: nothing to renew"
        )
        return 0

    report = console_packages.renew(
        restart=restart, dry_run=dry_run, on_step=logger.info, verbose=verbose
    )
    if dry_run:
        return 0
    renewal = report.renewal
    if not renewal.changed:
        logger.success("The console's packages are already the list this Noust carries")
        return 0
    logger.success(f"The console's packages were renewed: {renewal.site}")
    for name, before, after in renewal.changes:
        logger.list_item(f"{name} {before or 'none'} -> {after or 'none'}")
    if report.restarted:
        logger.success("The console was restarted and runs on the new packages")
    elif report.mode == "service":
        logger.info(
            "The console keeps using the previous packages until it restarts: "
            "systemctl restart noust-web"
        )
    elif report.mode == "daemon":
        logger.info(
            "The console keeps using the previous packages until it restarts: "
            "noust web restart --daemon (with the options it was started with)"
        )
    return 0


def _install(
    use_apt: bool,
    use_pip: bool,
    verbose: bool,
    *,
    dry_run: bool = False,
    remove_environment: bool = False,
    renew: bool = False,
    restart: bool = False,
) -> int:
    """
    Make the packages the panel needs enough, renew the copy Noust keeps of them, or remove it.

    Where the system's own packages suffice nothing is installed. Where they do not (Debian 12
    and Ubuntu 22.04 install a FastAPI or a pydantic the console cannot run on), the packages
    go into a copy of Noust's own, apart from the system's Python: ``--apt`` asks the
    distribution first and ``--pip`` goes straight there.

    Args:
        use_apt: Ask the distribution for the packages that fall short.
        use_pip: Install them with pip, into Noust's own copy.
        verbose: Whether to log verbosely.
        dry_run: Say what would be done and do none of it.
        remove_environment: Remove Noust's own copy instead of installing.
        renew: Make Noust's own copy again from this Noust's list, instead of installing.
        restart: With ``renew``, restart the console on the new copy when it runs as a service.

    Returns:
        Exit code.

    Raises:
        DependencyError: When Noust's own copy cannot be made or removed; the error says why
            and what to run.
        ServiceError: When a renewed copy did not start the console and was put back.
    """
    logger = Logger(verbose=verbose)

    if remove_environment:
        return _remove_environment(logger, dry_run=dry_run)
    if renew:
        return _renew(verbose, restart=restart, dry_run=dry_run)

    logger.header("Installing Noust Web Dependencies")

    all_installed, missing_apt, _ = _check_dependencies()
    if all_installed:
        verdict = web_stack.system_verdict()
        if verdict.where == "environment":
            logger.success(
                f"The console runs on Noust's own copy of its packages "
                f"({web_stack.environment_state().site}); nothing to install"
            )
        else:
            logger.success("All web dependencies are already installed!")
        return 0

    is_debian = Path("/etc/debian_version").exists()
    if not use_apt and not use_pip:
        if is_debian and sys.stdin.isatty():
            print("Choose installation method:")
            print("  [1] apt (system packages, recommended)")
            print("  [2] pip (a copy of Noust's own, apart from the system's Python)")
            print("")
            try:
                choice = input("Your choice [1/2]: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("")
                return 1

            use_apt = choice == "1"
            use_pip = choice == "2"

            if not use_apt and not use_pip:
                logger.error("Invalid choice")
                return 1
        else:
            # Default to the copy for non-Debian or non-interactive: the way that works
            # whatever the archive has.
            use_pip = True

    if provide_stack("apt" if use_apt else "pip", verbose, dry_run=dry_run):
        if dry_run:
            return 0
        where = web_stack.environment_state()
        if where.ready and web_stack.system_verdict().where == "environment":
            logger.success(f"The console's packages are in Noust's own copy: {where.site}")
        else:
            logger.success("Web dependencies installed successfully!")
        logger.blank()
        if _service_unit_path().exists():
            # A start in the foreground would meet the service on its port; and a service that had
            # failed to start for want of these packages may have used up its starts (ten in ten
            # minutes), which systemd refuses to restart until it is reset.
            logger.info(
                "The console runs as a service: systemctl reset-failed noust-web && "
                "systemctl restart noust-web"
            )
        else:
            logger.info("You can now start the web server with: noust web start")
        return 0
    logger.error("Failed to install dependencies")
    return 1


# ---------------------------------------------------------------------------
# The Click command tree
# ---------------------------------------------------------------------------


def _exposure_options(command: F) -> F:
    """
    Attach the options shared by ``web start``, ``web restart`` and ``web enable``.

    All three bring the panel up, so all three have to be able to say the same
    things about how it is exposed. Declaring them once is what keeps them
    from drifting apart. ``--daemon`` is not among them: a service is never
    backgrounded, so it is declared by the two commands that take it.

    Args:
        command: The command function being decorated.

    Returns:
        The same function, with the exposure options attached.
    """
    options = (
        click.option(
            "-H",
            "--host",
            default="127.0.0.1",
            show_default=True,
            metavar="ADDR",
            help="Interface to bind to. Anything but loopback needs TLS "
            "(--tls-cert/--tls-key or --self-signed) or --insecure-http.",
        ),
        click.option(
            "-p",
            "--port",
            type=click.INT,
            default=8080,
            show_default=True,
            help="Port to listen on.",
        ),
        click.option(
            "--require-https",
            is_flag=True,
            help="Serve TLS from the panel and refuse cleartext. Needs --tls-cert and "
            "--tls-key, or --self-signed.",
        ),
        click.option(
            "--tls-cert",
            type=click.Path(exists=True, dir_okay=False, readable=True),
            metavar="PATH",
            help="Certificate chain to serve.",
        ),
        click.option(
            "--tls-key",
            type=click.Path(exists=True, dir_okay=False, readable=True),
            metavar="PATH",
            help="Private key for the certificate.",
        ),
        click.option(
            "--self-signed",
            is_flag=True,
            help="Serve TLS with a self-signed certificate, minted under "
            "/etc/noust/panel-tls and reused while it is valid.",
        ),
        click.option(
            "--insecure-http",
            is_flag=True,
            help="Serve cleartext HTTP beyond loopback. The access token and the "
            "session cookie cross the network unencrypted.",
        ),
        click.option(
            "--allow-ip",
            multiple=True,
            metavar="ADDR/CIDR",
            help="Only answer this address or network. Repeat to allow several. "
            "Restricts who connects; encrypts nothing.",
        ),
        click.option(
            "--trusted-proxy",
            multiple=True,
            metavar="ADDR/CIDR",
            help="Believe forwarding headers from this peer. Declare the proxy that "
            "terminates TLS so the session cookie is issued with Secure.",
        ),
    )
    for option in reversed(options):
        command = option(command)
    return command


@click.group(name="web", cls=NoustGroup)
@global_flags
def cli() -> None:
    """
    Run the browser panel for this server.

    The panel acts as root, so it listens on 127.0.0.1 unless you give it TLS;
    reach it from your machine with 'ssh -L 8080:127.0.0.1:8080 user@server'.
    'noust web enable' keeps it running across reboots.
    """


@cli.command("start")
@_exposure_options
@_daemon_option
@click.option(
    "--under-systemd",
    is_flag=True,
    hidden=True,
    help="Run as noust-web.service does: print no token, write no PID file. "
    "Written into the unit by 'noust web enable'; not for interactive use.",
)
@click.option(
    "--keep-token",
    is_flag=True,
    hidden=True,
    help="With --daemon: serve the access token already issued and print none. "
    "How 'noust fleet authorize' puts a background console back; not for interactive use.",
)
@global_flags
@pass_context
def start_command(
    ctx: Context,
    host: str,
    port: int,
    daemon: bool,
    require_https: bool,
    tls_cert: str | None,
    tls_key: str | None,
    self_signed: bool,
    insecure_http: bool,
    allow_ip: tuple[str, ...],
    trusted_proxy: tuple[str, ...],
    under_systemd: bool,
    keep_token: bool,
) -> NoReturn:
    """
    Start the panel and print an access token.

    It runs in the foreground until Ctrl+C, or with -d in the background until
    'noust web stop' or the next reboot. 'noust web enable' takes the same
    options and keeps it running across reboots.
    """
    if under_systemd and daemon:
        raise click.UsageError(
            "--under-systemd runs the console in the foreground for systemd; drop --daemon."
        )
    if keep_token and not daemon:
        raise click.UsageError("--keep-token only applies to a background start (--daemon).")
    options = StartOptions(
        host=host,
        port=port,
        daemon=daemon,
        require_https=require_https,
        tls_cert=tls_cert,
        tls_key=tls_key,
        self_signed=self_signed,
        insecure_http=insecure_http,
        allow_ip=tuple(allow_ip),
        trusted_proxy=tuple(trusted_proxy),
        under_systemd=under_systemd,
        keep_token=keep_token,
    )
    _exit(_start(options, ctx.verbose, dry_run=ctx.dry_run))


def _absolute_path(
    context: click.Context, parameter: click.Parameter, value: Path | None
) -> Path | None:
    """
    Refuse a path that is not absolute: a service writes where it is told, not where it is run.

    Args:
        context: Click's context.
        parameter: The option.
        value: What was typed.

    Returns:
        The path, or None when the option was not given.

    Raises:
        click.BadParameter: When it is relative.
    """
    if value is not None and not value.is_absolute():
        raise click.BadParameter("give an absolute path", ctx=context, param=parameter)
    return value


@cli.command("enable")
@_exposure_options
@click.option(
    "--token-file",
    "token_file",
    type=click.Path(dir_okay=False, path_type=Path),
    callback=_absolute_path,
    help="Write the access key to this file (root only) instead of printing it.",
)
@global_flags
@pass_context
def enable_command(
    ctx: Context,
    host: str,
    port: int,
    require_https: bool,
    tls_cert: str | None,
    tls_key: str | None,
    self_signed: bool,
    insecure_http: bool,
    allow_ip: tuple[str, ...],
    trusted_proxy: tuple[str, ...],
    token_file: Path | None,
) -> NoReturn:
    """
    Run the panel as a systemd service that survives reboots.

    Writes noust-web.service with these options (the same ones 'noust web start'
    takes and checks), enables and starts it, and prints the access token, or
    writes it to --token-file where the output is kept in a log.
    Run it again to change the options.
    """
    options = StartOptions(
        host=host,
        port=port,
        require_https=require_https,
        tls_cert=tls_cert,
        tls_key=tls_key,
        self_signed=self_signed,
        insecure_http=insecure_http,
        allow_ip=tuple(allow_ip),
        trusted_proxy=tuple(trusted_proxy),
    )
    _exit(_enable(options, ctx.verbose, dry_run=ctx.dry_run, token_file=token_file))


@cli.command("disable")
@global_flags
@pass_context
def disable_command(ctx: Context) -> NoReturn:
    """Stop the panel's systemd service and remove it."""
    _exit(_disable(ctx.verbose, dry_run=ctx.dry_run))


@cli.command("refresh-unit")
@global_flags
@pass_context
def refresh_unit_command(ctx: Context) -> NoReturn:
    """Rewrite noust-web.service for this version, keeping where it listens (run by the package)."""
    _exit(_refresh_unit(ctx.verbose, dry_run=ctx.dry_run))


@cli.command("stop")
@global_flags
@pass_context
def stop_command(ctx: Context) -> NoReturn:
    """Stop the panel started with 'noust web start -d'."""
    _exit(_stop(ctx.verbose, dry_run=ctx.dry_run))


@cli.command("status")
@global_flags
@json_option("Print the status as JSON.")
@pass_context
def status_command(ctx: Context) -> NoReturn:
    """Show whether the panel is running, and whether as a service or in the background."""
    _exit(_status(ctx.verbose, json_output=ctx.json_output))


@cli.command("restart")
@_exposure_options
@_daemon_option
@global_flags
@pass_context
def restart_command(
    ctx: Context,
    host: str,
    port: int,
    daemon: bool,
    require_https: bool,
    tls_cert: str | None,
    tls_key: str | None,
    self_signed: bool,
    insecure_http: bool,
    allow_ip: tuple[str, ...],
    trusted_proxy: tuple[str, ...],
) -> NoReturn:
    """Stop the panel and start it again."""
    options = StartOptions(
        host=host,
        port=port,
        daemon=daemon,
        require_https=require_https,
        tls_cert=tls_cert,
        tls_key=tls_key,
        self_signed=self_signed,
        insecure_http=insecure_http,
        allow_ip=tuple(allow_ip),
        trusted_proxy=tuple(trusted_proxy),
    )
    _exit(_restart(options, ctx.verbose, dry_run=ctx.dry_run))


@cli.command("token")
@click.option(
    "--new",
    "--rotate",
    "issue",
    is_flag=True,
    help="Issue a new access token. The token currently in use stops working.",
)
@click.option(
    "-r",
    "--regenerate",
    is_flag=True,
    help=(
        "Issue a new token and rotate the signing key, logging out every open session "
        "and invalidating every API token and TOTP backup code."
    ),
)
@click.option("-y", "--yes", "assume_yes", is_flag=True, help="Do not ask for confirmation.")
@global_flags
@pass_context
def token_command(ctx: Context, issue: bool, regenerate: bool, assume_yes: bool) -> NoReturn:
    """
    Show the state of the access token, or issue a new one with --new.

    Showing is the default: issuing a token invalidates the one the panel is
    being used with right now, and nobody types 'noust web token' meaning that.
    """
    _exit(
        _token(
            regenerate=regenerate,
            confirm=not assume_yes,
            verbose=ctx.verbose,
            issue=issue,
            dry_run=ctx.dry_run,
        )
    )


@cli.command("install")
@click.option("--apt", "use_apt", is_flag=True, help="Install the distribution packages.")
@click.option(
    "--pip",
    "use_pip",
    is_flag=True,
    help="Install with pip into a copy of Noust's own (never into the system's Python).",
)
@click.option(
    "--remove-environment",
    "remove_environment",
    is_flag=True,
    help="Remove Noust's own copy of the console's packages, made by this command.",
)
@click.option(
    "--renew",
    "renew",
    is_flag=True,
    help=(
        "Make Noust's own copy again from the list of versions and hashes this Noust carries. "
        "It is built beside the one in use and tried before it replaces it."
    ),
)
@click.option(
    "--restart",
    "restart",
    is_flag=True,
    help="With --renew: restart the console, when it runs as a service, on the new packages.",
)
@global_flags
@pass_context
def install_command(
    ctx: Context,
    use_apt: bool,
    use_pip: bool,
    remove_environment: bool,
    renew: bool,
    restart: bool,
) -> NoReturn:
    """
    Install the packages the panel needs, or renew the copy Noust keeps of them.

    Where this system's own packages are too old for the console (Debian 12, Ubuntu 22.04),
    they are installed into a copy of Noust's own, apart from the system's Python, from the list
    of versions and hashes this Noust carries. Needs the network and root; nothing is changed
    when the system's packages already suffice. With --renew the copy is made again from that
    list (nothing is downloaded when it already is the list): the new one is built beside the
    one in use and tried before it replaces it, and the console that runs keeps what it started
    on until it restarts.
    """
    if use_apt and use_pip:
        raise click.UsageError("Choose one of --apt or --pip, not both.")
    if remove_environment and (use_apt or use_pip):
        raise click.UsageError(
            "--remove-environment goes by itself: not both a removal and an install."
        )
    if renew and (use_apt or use_pip or remove_environment):
        raise click.UsageError(
            "--renew makes the copy again by itself: not with --apt, --pip or --remove-environment."
        )
    if restart and not renew:
        raise click.UsageError("--restart goes with --renew.")
    _exit(
        _install(
            use_apt,
            use_pip,
            ctx.verbose,
            dry_run=ctx.dry_run,
            remove_environment=remove_environment,
            renew=renew,
            restart=restart,
        )
    )


def _expose_hooks(
    domain: str,
    *,
    remove: bool,
    ssl: bool,
    port: int | None,
    verbose: bool,
    json_output: bool,
) -> int:
    """
    Put the console's ``/hooks/`` on a dedicated public name, or take it off.

    Args:
        domain: The dedicated name.
        remove: Remove the hooks site instead.
        ssl: Obtain a certificate.
        port: The console's port, when it is not the service's.
        verbose: Whether to log verbosely.
        json_output: Print the outcome as JSON.

    Returns:
        Exit code.
    """
    from noust.integrations import hooks_site

    logger = Logger(verbose=verbose)
    if remove:
        removed = hooks_site.unexpose(domain, verbose=verbose)
        if json_output:
            click.echo(json.dumps({"domain": domain, "removed": removed}))
        elif removed:
            logger.success(f"Removed the hooks site of {domain}")
        else:
            logger.info(f"There is no hooks site on {domain}")
        return 0

    console_port, scheme = _console_upstream(port)
    result = hooks_site.expose(domain, port=console_port, scheme=scheme, ssl=ssl, verbose=verbose)
    service = _service_status(verbose)
    if service is None or not service["active"]:
        result.notes.append(
            "The console is not running as a service, so nothing answers the hooks when it "
            "is stopped: run 'noust web enable'."
        )
    if json_output:
        click.echo(json.dumps(result.to_dict()))
        return 0
    logger.success(f"Webhooks are served at {result.hooks_url}")
    logger.key_value("Forwards to", f"{scheme}://127.0.0.1:{console_port}/hooks/")
    logger.key_value("GitHub App", f"{result.hooks_url}/github")
    logger.key_value("Per application", f"{result.hooks_url}/deploy/<domain>")
    for note in result.notes:
        logger.warning(note)
    return 0


@cli.command("expose-hooks")
@click.argument("domain")
@click.option("--remove", is_flag=True, help="Remove the hooks site of DOMAIN.")
@click.option(
    "--no-ssl",
    "no_ssl",
    is_flag=True,
    help="Serve plain HTTP instead of obtaining a certificate.",
)
@click.option(
    "--port",
    type=int,
    default=None,
    help="The console's port on loopback; read from noust-web.service by default.",
)
@global_flags
@json_option("Print the outcome as JSON.")
@pass_context
def expose_hooks_command(
    ctx: Context, domain: str, remove: bool, no_ssl: bool, port: int | None
) -> NoReturn:
    """
    Receive webhooks on DOMAIN, a name of its own, without exposing the console.

    Creates an nginx site for DOMAIN that forwards only /hooks/ to the console
    on 127.0.0.1 and answers 404 to everything else, with a certificate, and
    records https://DOMAIN/hooks as the public URL the GitHub App and the
    per-application webhooks use. DOMAIN must already point at this server and
    must not be an application's. The console should run as a service
    ('noust web enable'), or nothing answers when it is stopped.
    """
    _exit(
        _expose_hooks(
            domain,
            remove=remove,
            ssl=not no_ssl,
            port=port,
            verbose=ctx.verbose,
            json_output=ctx.json_output,
        )
    )


# ---------------------------------------------------------------------------
# Legacy argparse entry point
# ---------------------------------------------------------------------------


def _handle_start(args: Namespace) -> int:
    """
    Handle ``web start`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _start(_start_options(args), args.verbose, dry_run=bool(getattr(args, "dry_run", False)))


def _handle_stop(args: Namespace) -> int:
    """
    Handle ``web stop`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _stop(args.verbose, dry_run=bool(getattr(args, "dry_run", False)))


def _handle_status(args: Namespace) -> int:
    """
    Handle ``web status`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _status(args.verbose)


def _handle_restart(args: Namespace) -> int:
    """
    Handle ``web restart`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _restart(
        _start_options(args), args.verbose, dry_run=bool(getattr(args, "dry_run", False))
    )


def _handle_enable(args: Namespace) -> int:
    """
    Handle ``web enable`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _enable(
        _start_options(args), args.verbose, dry_run=bool(getattr(args, "dry_run", False))
    )


def _handle_disable(args: Namespace) -> int:
    """
    Handle ``web disable`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _disable(args.verbose, dry_run=bool(getattr(args, "dry_run", False)))


def _handle_token(args: Namespace) -> int:
    """
    Handle ``web token`` from the argparse tree.

    The default is a report here too. Two front doors that disagree on whether
    a bare ``token`` invalidates the credential in use is worse than either
    behaviour on its own.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _token(
        regenerate=bool(getattr(args, "regenerate", False)),
        confirm=False,
        verbose=args.verbose,
        issue=bool(getattr(args, "new", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )


def _handle_install(args: Namespace) -> int:
    """
    Handle ``web install`` from the argparse tree.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    return _install(
        bool(getattr(args, "apt", False)),
        bool(getattr(args, "pip", False)),
        args.verbose,
    )


def handle_web(args: Namespace) -> int:
    """
    Route a ``web`` subcommand parsed by a legacy argparse-shaped namespace.

    ``noust.cli.parser`` is gone and nothing calls this in production; it is
    kept, and tested directly, sharing every implementation with the Click
    commands above rather than duplicating them.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    action = args.action

    handlers: dict[str, Callable[[Namespace], int]] = {
        "start": _handle_start,
        "stop": _handle_stop,
        "status": _handle_status,
        "restart": _handle_restart,
        "enable": _handle_enable,
        "disable": _handle_disable,
        "token": _handle_token,
        "install": _handle_install,
    }

    handler = handlers.get(action)
    if not handler:
        print(f"Unknown action: {action}", file=sys.stderr)
        return 1

    try:
        return handler(args)
    except NoustError as e:
        logger = Logger(verbose=args.verbose)
        logger.error(str(e))
        return 1
    except KeyboardInterrupt:
        print("\nShutting down...")
        return 0
    except Exception as e:
        logger = Logger(verbose=args.verbose)
        logger.error(f"Unexpected error: {e}")
        if args.verbose:
            import traceback

            traceback.print_exc()
        return 1


__all__ = [
    "StartOptions",
    "add_start_arguments",
    "build_security_config",
    "cli",
    "get_pid_file",
    "global_flags",
    "handle_web",
]
