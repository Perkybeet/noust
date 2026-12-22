# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Health check command for Noust.

Provides system-wide health diagnostics.

This is the command an operator runs when something looks wrong, so it is the
last place that should quietly report nothing. Two defects made it do exactly
that: it asked ServiceManager for a ``status`` method that does not exist, so
every application was counted as failed, and it looked for an ``expires`` key
in certificate data that carries ``expiry``, so no certificate ever appeared to
be close to renewal.

The check itself lives in :mod:`noust.managers.health`, as
:func:`~noust.managers.health.collect_health_report`, so ``GET
/api/system/health`` reports exactly what this command does rather than a
second opinion. This module is the presentation layer over it: the Click
command and the argparse-shaped :func:`handle_health` both go through
:func:`run_health_check`, so the two cannot drift. ``noust.cli.parser`` is gone
and nothing calls :func:`handle_health` in production anymore; it is kept, and
tested directly, for the same reason.
"""

from __future__ import annotations

import json
from argparse import Namespace

import click

from noust.cli.app import Context, json_option, pass_context
from noust.core.logger import Logger
from noust.managers.health import HealthCheck, HealthReport, collect_health_report


def _print_status(logger: Logger, key: str, value: str, status: str) -> None:
    """
    Print a key-value pair with status indicator.

    Args:
        logger: Logger of the current command. Writing through it is what makes
            ``noust --no-color health`` colourless; the escape codes used to be
            written to stdout directly, so the flag did nothing here.
        key: Name of the checked item.
        value: Human readable result.
        status: One of "ok", "warning", "error" or "info".
    """
    logger.check(key, value, status)


def _print_check(logger: Logger, check: HealthCheck | None) -> None:
    """
    Print one check, when it ran.

    Args:
        logger: Logger of the current command.
        check: The check to print, or ``None`` when the section could not run
            at all (only the disk space check can skip outright).
    """
    if check is not None:
        _print_status(logger, check.name, check.value, check.status)


def _print_report(logger: Logger, report: HealthReport) -> None:
    """
    Render a health report the way an operator reads it: section by section,
    in the same order :func:`~noust.managers.health.collect_health_report`
    runs its checks.

    Args:
        logger: Logger of the current command.
        report: The report to print.
    """
    logger.info("Checking disk space...")
    _print_check(logger, report.disk)

    logger.blank()
    logger.info("Checking web servers...")
    _print_check(logger, report.nginx)
    _print_check(logger, report.apache)

    logger.blank()
    logger.info("Checking deployed applications...")
    _print_check(logger, report.applications)

    logger.blank()
    logger.info("Checking SSL certificates...")
    _print_check(logger, report.certificates)
    _print_check(logger, report.domains)

    logger.blank()
    logger.info("Checking system resources...")
    _print_check(logger, report.memory)
    _print_check(logger, report.descriptors)

    if (
        report.builds is not None
        or report.compose is not None
        or report.audit is not None
        or report.updates is not None
        or report.recipes is not None
        or report.accounts is not None
        or report.names is not None
        or report.console_packages is not None
    ):
        logger.blank()
        logger.info("Checking builds, accounts, updates and the audit trail...")
        _print_check(logger, report.builds)
        _print_check(logger, report.compose)
        _print_check(logger, report.accounts)
        _print_check(logger, report.unit_commands)
        _print_check(logger, report.root_tasks)
        _print_check(logger, report.apps_directory)
        _print_check(logger, report.env_copies)
        _print_check(logger, report.site_links)
        _print_check(logger, report.names)
        _print_check(logger, report.console_packages)
        _print_check(logger, report.updates)
        _print_check(logger, report.recipes)
        _print_check(logger, report.audit)

    if report.security is not None:
        logger.blank()
        logger.info("Checking the server's security posture...")
        _print_check(logger, report.security)

    if report.hardening is not None:
        logger.blank()
        logger.info("Checking security hardening...")
        _print_check(logger, report.hardening)

    logger.blank()
    logger.blank()

    if report.issues:
        logger.error(f"Health check found {len(report.issues)} issue(s):")
        for issue in report.issues:
            logger.error(f"  - {issue}")
        logger.blank()

    if report.warnings:
        logger.warning(f"Health check found {len(report.warnings)} warning(s):")
        for warning in report.warnings:
            logger.warning(f"  - {warning}")
        logger.blank()

    if report.verdict == "healthy":
        logger.success("All systems healthy!")
    elif report.verdict == "error":
        logger.error("System has issues that need attention.")
    else:
        logger.warning("System is healthy with minor warnings.")


def report_as_dict(report: HealthReport) -> dict:
    """
    Build the JSON payload for a health report.

    Same shape as ``GET /api/system/health`` (:class:`~noust.web.api.system.SystemHealthOut`),
    both built from :func:`~noust.managers.health.collect_health_report`, so the
    console's server card and a script parsing ``noust health --json`` can
    never disagree about what a check found.

    Args:
        report: The report to serialise.

    Returns:
        A JSON-serialisable mapping.
    """
    return {
        "verdict": report.verdict,
        "checks": [
            {"name": check.name, "value": check.value, "status": check.status}
            for check in report.checks
        ],
        "issues": report.issues,
        "warnings": report.warnings,
    }


def run_health_check(verbose: bool = False, *, json_output: bool = False) -> int:
    """
    Inspect the server and report what is wrong with it.

    Checks disk space, the web servers, every deployed application, the
    certificates close to expiry and memory pressure.

    Args:
        verbose: Print the detail of each step.
        json_output: Print the report as JSON instead of for a human.

    Returns:
        1 when the check found issues, 0 otherwise.
    """
    # The quick hardening checks run here, as root, where the console only
    # reads the ones it last ran.
    report = collect_health_report(verbose=verbose, hardening="live")

    if json_output:
        click.echo(json.dumps(report_as_dict(report)))
        return 1 if report.verdict == "error" else 0

    logger = Logger(verbose=verbose)

    logger.header("System Health Check")
    logger.blank()

    _print_report(logger, report)

    return 1 if report.verdict == "error" else 0


@click.command("health")
@json_option("Print the report as JSON.")
@pass_context
def cli(ctx: Context) -> int:
    """
    Check the server and report anything that needs attention.

    Looks at free disk space, the web server, every deployed application,
    certificates close to expiry and memory pressure. It only reads.
    """
    return run_health_check(verbose=ctx.verbose, json_output=ctx.json_output)


def handle_health(args: Namespace) -> int:
    """
    Handle the health check command.

    ``noust.cli.parser`` is gone and nothing calls this in production; it is
    kept, and tested directly, sharing :func:`run_health_check` with the Click
    command rather than repeating it.

    Args:
        args: Parsed arguments; only ``verbose`` is read.

    Returns:
        1 when the check found issues, 0 otherwise.
    """
    return run_health_check(verbose=getattr(args, "verbose", False))
