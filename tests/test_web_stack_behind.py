# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust health`` and ``noust setup doctor`` say when the console's own packages are not this Noust's list.

The console shows what these two report (the Server page's health card and the doctor's list), so a
sentence said here reaches it without a screen of its own. Both read the copy and the list
(``noust.core.web_stack_freshness``) and ask nothing, and both give the command that mends it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from noust.core import web_stack, web_stack_freshness
from noust.managers import health, setup_doctor
from tests.support.web_stacks import serve_on_the_own_copy

NEWER = (
    web_stack_freshness.Newer("fastapi", "0.115.11", "0.124.1"),
    web_stack_freshness.Newer("starlette", "0.46.1", "0.50.0"),
)


@pytest.fixture
def behind(monkeypatch: pytest.MonkeyPatch) -> list[web_stack_freshness.Newer]:
    """How the copy differs from the list; a test empties it for a copy that is the list."""
    found = list(NEWER)
    monkeypatch.setattr(
        web_stack_freshness,
        "behind",
        lambda: web_stack_freshness.Behind(tuple(found), True) if found else None,
    )
    return found


class TestHealth:
    def test_a_copy_that_is_up_to_date_adds_nothing(
        self, behind: list[web_stack_freshness.Newer]
    ) -> None:
        behind.clear()
        warnings: list[str] = []

        assert health._check_console_packages(warnings) is None
        assert warnings == []

    def test_a_copy_that_is_behind_is_a_warning_with_what_is_newer_and_the_command(
        self, behind: list[web_stack_freshness.Newer]
    ) -> None:
        warnings: list[str] = []

        check = health._check_console_packages(warnings)

        assert check is not None
        assert (check.name, check.status) == ("Console packages", "warning")
        assert "fastapi 0.115.11 -> 0.124.1" in check.value
        assert "starlette 0.46.1 -> 0.50.0" in check.value
        assert "noust web install --renew" in check.value
        assert len(warnings) == 1 and "noust web install --renew" in warnings[0]

    def test_the_report_both_clients_read_carries_it_and_its_verdict_is_a_warning(
        self, behind: list[web_stack_freshness.Newer], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ok = health.HealthCheck("x", "y", "ok")
        for name in (
            "_check_disk_space",
            "_check_applications",
            "_check_certificates",
            "_check_memory",
            "_check_builds",
            "_check_accounts",
            "_check_names",
            "_check_updates",
            "_check_recipes",
            "_check_audit",
            "_check_security_posture",
            "_check_descriptors",
            "_check_domain_registrations",
            "_check_compose_stacks",
        ):
            monkeypatch.setattr(health, name, lambda *a, **k: ok)
        monkeypatch.setattr(health, "_check_web_servers", lambda *a, **k: (ok, ok))

        report = health.collect_health_report(hardening="off")

        assert "Console packages" in [check.name for check in report.checks]
        assert report.verdict == "warning"

    def test_it_asks_nobody(
        self, behind: list[web_stack_freshness.Newer], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import urllib.request

        def never(*_a: object, **_k: object) -> None:
            raise AssertionError("the report must not read the network")

        monkeypatch.setattr(urllib.request, "urlopen", never)
        monkeypatch.setattr(urllib.request, "build_opener", never)

        assert health._check_console_packages([]) is not None


class TestDoctor:
    @pytest.fixture
    def served(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        return serve_on_the_own_copy(monkeypatch, tmp_path)

    def test_a_copy_that_is_up_to_date_says_only_that_the_console_runs_on_it(
        self, served: Path, behind: list[web_stack_freshness.Newer]
    ) -> None:
        behind.clear()

        section = setup_doctor.web_stack_section()

        assert section is not None
        assert [i.coded.code for i in section.items if i.coded] == ["doctor.web_stack.own_copy"]

    def test_a_copy_that_is_behind_adds_a_warning_with_the_renewal_command(
        self, served: Path, behind: list[web_stack_freshness.Newer]
    ) -> None:
        section = setup_doctor.web_stack_section()

        assert section is not None
        warning = section.items[-1]
        assert warning.status == "warn"
        assert warning.coded is not None and warning.coded.code == "web_stack.behind"
        assert warning.fix == "noust web install --renew"
        assert warning.counted
        assert "fastapi 0.115.11 -> 0.124.1" in warning.text
        assert "not the list this Noust carries" in warning.text

    def test_the_note_says_where_the_list_comes_from_and_what_renews_the_copy(
        self, served: Path, behind: list[web_stack_freshness.Newer]
    ) -> None:
        section = setup_doctor.web_stack_section()

        assert section is not None
        note = " ".join(section.items[-1].notes)
        assert "Each release of Noust carries the versions" in note
        assert "an update by the package manager alone does not" in note

    def test_a_copy_that_is_not_used_is_never_said_to_be_behind(
        self, served: Path, behind: list[web_stack_freshness.Newer], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tests.support.web_stacks import DEBIAN_13, pretend_system

        pretend_system(monkeypatch, DEBIAN_13)

        section = setup_doctor.web_stack_section()

        assert section is not None
        assert [i.coded.code for i in section.items if i.coded] == ["doctor.web_stack.unneeded"]

    def test_the_doctors_own_fix_for_a_missing_copy_is_still_the_install(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        behind: list[web_stack_freshness.Newer],
    ) -> None:
        from noust.core import paths
        from tests.support.web_stacks import DEBIAN_12, pretend_system

        monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "none")
        monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
        pretend_system(monkeypatch, DEBIAN_12)

        section = setup_doctor.web_stack_section()

        assert section is not None
        assert section.items[0].fix == "noust web install"


class TestWhatTheCommandPrints:
    """The CLI prints each check where it belongs; a check the report has and it does not is silent."""

    def report(self) -> health.HealthReport:
        ok = health.HealthCheck
        return health.HealthReport(
            disk=None,
            nginx=ok("Nginx", "Running", "ok"),
            apache=ok("Apache", "Not installed", "info"),
            applications=ok("Applications", "none", "info"),
            certificates=ok("SSL Certificates", "None configured", "info"),
            memory=ok("Memory", "12.0GB free", "ok"),
            console_packages=ok(
                "Console packages",
                "the copy is behind. Renew it: noust web install --renew",
                "warning",
            ),
        )

    def test_the_line_is_printed_with_the_command_to_renew(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import functools
        import io

        from click.testing import CliRunner

        from noust.cli.commands import health as cli_health
        from noust.core.logger import Logger

        buffer = io.StringIO()
        monkeypatch.setattr(cli_health, "Logger", functools.partial(Logger, stream=buffer))
        monkeypatch.setattr(cli_health, "collect_health_report", lambda **_k: self.report())

        result = CliRunner().invoke(cli_health.cli, [], standalone_mode=False)

        assert result.return_value == 0, result.output
        assert "Console packages" in buffer.getvalue()
        assert "noust web install --renew" in buffer.getvalue()

    def test_the_json_carries_it_as_one_more_check(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import json

        from click.testing import CliRunner

        from noust.cli.commands import health as cli_health

        monkeypatch.setattr(cli_health, "collect_health_report", lambda **_k: self.report())

        result = CliRunner().invoke(cli_health.cli, ["--json"], standalone_mode=False)

        names = [check["name"] for check in json.loads(result.output)["checks"]]
        assert "Console packages" in names
