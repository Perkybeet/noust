# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust setup doctor`` says whether the console's packages are enough, and which ones it runs on.

It asks the one decision (``noust.core.web_stack``) and not whether a module imports, so a
Debian 12 server whose FastAPI is too old is named, with the command that mends it, and one that
already has Noust's own copy says that it is the copy the console runs on. A system that
suffices, which is most, adds no section: the doctor lists what a deployment needs, and this is
about the console.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core import paths, web_stack
from noust.deployers import compose_relay
from noust.managers import setup_doctor
from noust.managers.server.requirements import DiskFree, Resources
from tests.support.doctor_machine import store_in_its_place
from tests.support.web_stacks import (
    DEBIAN_12,
    DEBIAN_13,
    UBUNTU_24_04,
    make_ready_copy,
    pretend_system,
    use_lists,
)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """A server of Debian 12, whose own packages are too old, and whose directory for the copy is empty."""
    monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "web-env")
    use_lists(monkeypatch, tmp_path)
    monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
    return pretend_system(monkeypatch, DEBIAN_12)


def _statuses() -> list[tuple[str, str]]:
    section = setup_doctor.web_stack_section()
    assert section is not None
    return [(i.status, i.coded.code if i.coded else "") for i in section.items]


def test_a_system_that_is_enough_adds_nothing(machine: dict[str, Any]) -> None:
    machine["versions"] = dict(UBUNTU_24_04)

    assert setup_doctor.web_stack_section() is None


def test_too_old_and_no_copy_is_named_with_the_command_that_mends_it(
    machine: dict[str, Any],
) -> None:
    section = setup_doctor.web_stack_section()

    assert section is not None and section.key == "web_stack"
    (only,) = section.items
    assert only.status == "warn"
    assert only.coded is not None and only.coded.code == "web_stack.cannot_run"
    assert "fastapi 0.92.0 (0.101.0 or later is needed)" in only.text
    assert only.fix == "noust web install"


def test_a_console_that_is_enabled_counts_the_warning_and_one_that_is_not_does_not(
    machine: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_doctor, "_console_is_enabled", lambda: False)
    (quiet,) = setup_doctor.web_stack_section().items  # type: ignore[union-attr]
    monkeypatch.setattr(setup_doctor, "_console_is_enabled", lambda: True)
    (counted,) = setup_doctor.web_stack_section().items  # type: ignore[union-attr]

    assert quiet.counted is False
    assert counted.counted is True


def test_the_copy_in_use_is_said_to_be_the_one_the_console_runs_on(
    machine: dict[str, Any],
) -> None:
    site = make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

    section = setup_doctor.web_stack_section()

    assert section is not None
    (only,) = section.items
    assert (only.status, only.coded.code if only.coded else "") == (
        "ok",
        "doctor.web_stack.own_copy",
    )
    assert str(site.parent) in only.text and "fastapi 0.92.0" in only.text


def test_what_the_system_has_is_judged_even_with_the_copy_already_in_front(
    machine: dict[str, Any],
) -> None:
    # The console's own process has put the copy first: the doctor it runs must still say what
    # the system's packages are worth, not the copy's.
    make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)
    web_stack.activate_environment()
    assert sys.path[0] == str(web_stack.environment_site())

    assert [code for _, code in _statuses()] == ["doctor.web_stack.own_copy"]


def test_a_copy_that_cannot_be_used_is_a_failure_where_the_system_is_not_enough(
    machine: dict[str, Any],
) -> None:
    site = make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)
    for dist in site.glob("fastapi-*.dist-info"):
        for child in dist.iterdir():
            child.unlink()
        dist.rmdir()

    (status,) = _statuses()

    assert status == ("fail", "web_stack.stale")
    section = setup_doctor.web_stack_section()
    assert section is not None and section.items[0].fix == "noust web install"


def test_a_directory_noust_did_not_make_is_not_touched_and_is_said(
    machine: dict[str, Any],
) -> None:
    paths.WEB_ENV_DIR.mkdir()
    (paths.WEB_ENV_DIR / "mine").write_text("x")

    (status,) = _statuses()

    assert status == ("fail", "web_stack.stale")
    assert (paths.WEB_ENV_DIR / "mine").exists()


def test_a_copy_left_where_the_system_now_suffices_is_only_a_note(
    machine: dict[str, Any],
) -> None:
    make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)
    machine["versions"] = dict(UBUNTU_24_04)

    section = setup_doctor.web_stack_section()

    assert section is not None
    (only,) = section.items
    assert only.status == "info"
    assert only.coded is not None and only.coded.code == "doctor.web_stack.unneeded"
    assert only.fix == "noust web install --remove-environment"


def test_the_section_is_in_the_report_where_there_is_something_to_say(
    machine: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(compose_relay, "leftover_relays", lambda: [])
    monkeypatch.setattr(setup_doctor, "_version", lambda *_a, **_k: "x")
    env = setup_doctor.DoctorEnvironment(
        command_exists=lambda _c: True,
        run=lambda argv: SimpleNamespace(stdout="active\n"),
        install_hint="apt-get install -y",
        apps_dir=tmp_path,
        log_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        resources=lambda: Resources(4096, 0, 2, (DiskFree(str(tmp_path), 51200, 102400),)),
        listeners=lambda: [(80, ("nginx",)), (443, ("nginx",))],
        app_types=lambda: {"nodejs"},
        store_location=store_in_its_place(tmp_path),
        include_ssh=False,
    )

    keys = [section.key for section in setup_doctor.collect(env).sections]

    assert keys.index("web_stack") == keys.index("python") + 1
