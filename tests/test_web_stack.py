# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether a system's web packages suffice for the console, and Noust's own copy where they do not.

The release that shipped without this installed on Debian 12 and Ubuntu 22.04 and said "ok": the
console started, ``/health`` answered, and every route answered 422 (FastAPI 0.92 reads
``Annotated[..., Depends()]`` as a body) or the service restarted in a loop (pydantic 1.8.2 cannot
read ``X | None``). The one question is the version, so the cases here are the real stacks of the
four releases a package install is made on, as their archives list them.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from noust.core import paths, web_stack, web_stack_lock
from noust.core.exceptions import DependencyError
from noust.core.runner import FakeRunner
from noust.core.web_stack import REQUIREMENTS, judge, parse_version
from tests.support.web_stacks import (
    DEBIAN_12,
    DEBIAN_13,
    UBUNTU_22_04,
    UBUNTU_24_04,
    PipRunner,
    make_ready_copy,
    pretend_system,
    use_lists,
    write_dist_info,
    write_list,
    write_stack,
)

try:
    import tomllib
except ImportError:  # Python 3.10, where pytest itself brings tomli
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent


def _floor(requirement: Requirement) -> str:
    """The version a requirement is at least."""
    return next(spec.version for spec in requirement.specifier if spec.operator == ">=")


class TestVersions:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("0.92.0", (0, 92, 0)),
            ("1.10.4", (1, 10, 4)),
            ("2.0.0rc1", (2, 0, 0)),
            ("5.9.4+b1", (5, 9, 4)),
            ("10.4", (10, 4)),
            (" 3.4.8 ", (3, 4, 8)),
            ("", ()),
            ("dev", ()),
        ],
    )
    def test_the_numbers_a_version_starts_with(self, text: str, expected: tuple[int, ...]) -> None:
        assert parse_version(text) == expected

    def test_numbers_are_compared_as_numbers_not_as_text(self) -> None:
        # "0.9" sorts after "0.101" as text, which is how a check by string says Debian 12 is fine.
        assert parse_version("0.101.0") > parse_version("0.92.0")
        assert parse_version("1.10.0") > parse_version("1.8.2")


class TestTheStacksOfTheReleases:
    def test_debian_12_does_not_suffice_because_of_fastapi(self) -> None:
        verdict = judge(DEBIAN_12, "system")

        assert not verdict.valid
        assert verdict.shortfalls[0].requirement.distribution == "fastapi"
        assert "fastapi 0.92.0" in verdict.describe()

    def test_ubuntu_22_04_does_not_suffice(self) -> None:
        verdict = judge(UBUNTU_22_04, "system")

        assert not verdict.valid
        assert {"fastapi", "pydantic"} <= {i.requirement.distribution for i in verdict.shortfalls}

    @pytest.mark.parametrize("stack", [UBUNTU_24_04, DEBIAN_13])
    def test_the_releases_that_work_with_the_packages_of_the_system_still_do(
        self, stack: dict[str, str]
    ) -> None:
        verdict = judge(stack, "system")

        assert verdict.valid, verdict.describe()
        assert verdict.system_packages == []

    def test_a_package_that_is_not_there_falls_short_and_says_it_is_not_installed(self) -> None:
        verdict = judge({**UBUNTU_24_04, "fastapi": None}, "system")

        assert not verdict.valid
        assert verdict.describe() == "fastapi (not installed)"
        assert verdict.system_packages == ["python3-fastapi"]
        assert not verdict.shortfalls[0].too_old

    def test_the_packages_of_a_feature_do_not_decide_whether_the_console_can_run(self) -> None:
        # httpx is the central's proxy and cryptography the passkeys: each says so when it is used.
        verdict = judge({**UBUNTU_24_04, "httpx": None, "cryptography": None}, "system")

        assert verdict.valid

    def test_what_is_valid_says_the_versions_it_runs_on(self) -> None:
        assert "fastapi 0.115.11" in judge(DEBIAN_13, "system").describe()


class TestOneTable:
    def test_the_floor_pip_installs_is_the_one_of_the_web_extra_in_pyproject(self) -> None:
        extra = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "optional-dependencies"
        ]["web"]
        declared = {Requirement(text).name: Requirement(text) for text in extra}
        floors: dict[str, str] = {}
        for requirement in REQUIREMENTS:
            parsed = Requirement(requirement.pip)
            floors[parsed.name] = _floor(parsed)
        wanted = {name: _floor(req) for name, req in declared.items()}

        assert floors == wanted

    def test_every_package_the_web_extra_names_is_in_the_table(self) -> None:
        extra = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "optional-dependencies"
        ]["web"]
        names = {Requirement(text).name for text in extra}

        assert names == {Requirement(r.pip).name for r in REQUIREMENTS}

    def test_the_minimum_of_the_code_is_never_above_what_pip_installs(self) -> None:
        for requirement in REQUIREMENTS:
            parsed = Requirement(requirement.pip)
            floor = _floor(parsed)
            assert Version(requirement.minimum_text) <= Version(floor), requirement.distribution

    def test_the_ceilings_admit_what_this_suite_runs_on(self) -> None:
        # The day the suite moves to a major version past a ceiling, this says to move the
        # ceiling with it, and not to ship a release that cannot be installed by itself.
        from importlib.metadata import version

        for requirement in REQUIREMENTS:
            parsed = Requirement(requirement.pip)
            assert parsed.specifier.contains(version(parsed.name), prereleases=True), parsed

    def test_every_package_has_a_ceiling_so_an_old_release_is_not_given_a_new_major(self) -> None:
        for requirement in REQUIREMENTS:
            operators = {s.operator for s in Requirement(requirement.pip).specifier}
            assert "<" in operators, requirement.pip

    def test_the_system_package_names_are_the_ones_debian_uses(self) -> None:
        for requirement in REQUIREMENTS:
            assert requirement.system_package == f"python3-{requirement.module}"


_stack = write_stack


class TestReadingVersions:
    def test_the_metadata_beside_the_package_says_the_version_without_importing_it(
        self, tmp_path: Path
    ) -> None:
        site = _stack(tmp_path / "site", DEBIAN_12)

        found = web_stack.installed_versions([str(site)])

        assert found["fastapi"] == "0.92.0"
        assert "fastapi" not in sys.modules or sys.modules["fastapi"].__file__ != str(site)

    def test_what_is_not_there_is_none(self, tmp_path: Path) -> None:
        site = _stack(tmp_path / "site", {"fastapi": "0.115.0"})

        found = web_stack.installed_versions([str(site)])

        assert found["pydantic"] is None

    def test_the_first_directory_wins_like_an_import(self, tmp_path: Path) -> None:
        first = _stack(tmp_path / "first", {"fastapi": "0.115.0"})
        second = _stack(tmp_path / "second", {"fastapi": "0.92.0"})

        assert web_stack.installed_versions([str(first), str(second)])["fastapi"] == "0.115.0"
        assert web_stack.installed_versions([str(second), str(first)])["fastapi"] == "0.92.0"

    def test_a_name_with_underscores_or_capitals_is_the_same_distribution(
        self, tmp_path: Path
    ) -> None:
        site = tmp_path / "site"
        write_dist_info(site, "FastAPI", "0.120.0")

        assert web_stack.installed_versions([str(site)])["fastapi"] == "0.120.0"


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Noust's own copy, where nothing is made yet."""
    root = tmp_path / "web-env"
    monkeypatch.setattr(paths, "WEB_ENV_DIR", root)
    use_lists(monkeypatch, tmp_path)
    return root


def _make_ready(root: Path, versions: Mapping[str, str] = DEBIAN_13) -> Path:
    return make_ready_copy(root, versions)


class TestTheCopy:
    def test_there_is_none_until_one_is_made(self, environment: Path) -> None:
        report = web_stack.environment_state()

        assert report.state == "absent"
        assert not report.ready

    def test_a_directory_noust_did_not_make_is_not_used_and_not_removed(
        self, environment: Path
    ) -> None:
        environment.mkdir()
        (environment / "something-of-the-operator").write_text("x")

        assert web_stack.environment_state().state == "unmanaged"
        with pytest.raises(DependencyError) as raised:
            web_stack.remove_environment()
        assert "did not make it" in raised.value.message
        assert (environment / "something-of-the-operator").exists()

    def test_a_copy_made_for_this_python_whose_packages_suffice_is_ready(
        self, environment: Path
    ) -> None:
        _make_ready(environment)

        report = web_stack.environment_state()

        assert report.ready
        assert report.verdict is not None and report.verdict.where == "environment"
        assert report.site == environment / web_stack.python_tag()

    def test_a_copy_that_falls_short_is_not_ready_and_says_what_is_wrong(
        self, environment: Path
    ) -> None:
        _make_ready(environment, DEBIAN_12)

        report = web_stack.environment_state()

        assert report.state == "incomplete"
        assert "fastapi 0.92.0" in report.detail

    def test_a_copy_made_for_another_python_is_said_to_be_for_that_one(
        self, environment: Path
    ) -> None:
        _make_ready(environment)
        (environment / web_stack.python_tag()).rename(environment / "python2.7")

        report = web_stack.environment_state()

        assert report.state == "other_python"
        assert "python2.7" in report.detail

    def test_a_copy_anyone_can_write_is_never_used_because_it_would_run_as_root(
        self, environment: Path
    ) -> None:
        _make_ready(environment)
        (environment / web_stack.python_tag()).chmod(0o777)

        report = web_stack.environment_state()

        assert report.state == "unsafe"
        assert "everyone" in report.detail

    def test_a_directory_writable_by_its_group_is_not_safe_either(self, environment: Path) -> None:
        _make_ready(environment)
        environment.chmod(0o775)

        assert web_stack.environment_state().state == "unsafe"

    def test_a_link_in_place_of_the_directory_is_not_followed(
        self, environment: Path, tmp_path: Path
    ) -> None:
        elsewhere = tmp_path / "elsewhere"
        _make_ready(elsewhere)
        environment.symlink_to(elsewhere)

        assert web_stack.environment_state().state == "unsafe"

    def test_a_parent_anyone_can_write_to_is_not_safe_because_it_can_replace_the_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parent = tmp_path / "opt"
        parent.mkdir()
        parent.chmod(0o777)
        monkeypatch.setattr(paths, "WEB_ENV_DIR", parent / "web-env")
        use_lists(monkeypatch, tmp_path)
        _make_ready(parent / "web-env")

        report = web_stack.environment_state()

        assert report.state == "unsafe"
        assert str(parent) in report.detail


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, str | None]]:
    """Describe what the system's own packages are, and leave ``sys.path`` as it was."""
    return pretend_system(monkeypatch, UBUNTU_24_04)


class TestPuttingTheCopyInFront:
    def test_where_the_system_suffices_nothing_changes_even_with_a_copy_left_over(
        self, environment: Path, system: dict[str, Any]
    ) -> None:
        site = _make_ready(environment)
        before = list(sys.path)

        assert web_stack.activate_environment() is False
        assert sys.path == before
        assert str(site) not in sys.path
        assert web_stack.current_verdict().where == "system"

    def test_where_the_system_does_not_suffice_the_copy_goes_first(
        self, environment: Path, system: dict[str, Any]
    ) -> None:
        system["versions"] = dict(DEBIAN_12)
        site = _make_ready(environment)

        assert web_stack.activate_environment() is True

        assert sys.path[0] == str(site)
        verdict = web_stack.current_verdict()
        assert verdict.where == "environment"
        assert verdict.valid

    def test_it_is_put_once(self, environment: Path, system: dict[str, Any]) -> None:
        system["versions"] = dict(DEBIAN_12)
        site = _make_ready(environment)

        web_stack.activate_environment()
        web_stack.activate_environment()

        assert sys.path.count(str(site)) == 1

    def test_without_a_directory_it_costs_a_stat_and_changes_nothing(
        self, environment: Path, system: dict[str, Any]
    ) -> None:
        system["versions"] = dict(DEBIAN_12)
        before = list(sys.path)

        assert web_stack.activate_environment() is False
        assert sys.path == before
        verdict = web_stack.current_verdict()
        assert not verdict.valid
        assert verdict.where == "system"

    def test_a_copy_that_falls_short_is_not_put_in_front(
        self, environment: Path, system: dict[str, Any]
    ) -> None:
        system["versions"] = dict(DEBIAN_12)
        _make_ready(environment, DEBIAN_12)

        assert web_stack.activate_environment() is False
        assert not web_stack.current_verdict().valid

    def test_a_copy_anyone_can_write_is_not_put_in_front(
        self, environment: Path, system: dict[str, Any]
    ) -> None:
        system["versions"] = dict(DEBIAN_12)
        site = _make_ready(environment)
        site.chmod(0o777)

        assert web_stack.activate_environment() is False
        assert str(site) not in sys.path

    def test_a_package_already_imported_cannot_be_swapped_so_nothing_is_done(
        self,
        environment: Path,
        system: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        system["versions"] = dict(DEBIAN_12)
        site = _make_ready(environment)
        monkeypatch.setattr(web_stack, "_imported", lambda: ["fastapi"])

        with caplog.at_level("WARNING"):
            assert web_stack.activate_environment() is False

        assert str(site) not in sys.path
        assert "fastapi was imported before" in caplog.text

    def test_the_web_layer_asks_before_it_imports_anything(self) -> None:
        source = (ROOT / "src" / "noust" / "web" / "__init__.py").read_text(encoding="utf-8")
        first_import = re.search(r"^(?:from|import) \S+", source, re.M)

        assert first_import is not None
        assert "web_stack" in source[: source.index("noust.web.auth")]


class TestMakingTheCopy:
    @pytest.fixture(autouse=True)
    def _pip_is_there(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(web_stack, "_pip_available", lambda: True)

    def test_pip_installs_the_whole_set_into_a_directory_of_waiting(
        self, environment: Path
    ) -> None:
        runner = PipRunner()

        report = web_stack.build_environment(runner=runner)

        argv = runner.calls[0]
        assert argv[:4] == (sys.executable, "-m", "pip", "install")
        assert argv[argv.index("--target") + 1] == str(
            environment / f".building-{web_stack.python_tag()}"
        )
        assert "--disable-pip-version-check" in argv and "--no-input" in argv
        assert report.ready
        assert report.site.parent == environment
        assert report.site.name.startswith(f"{web_stack.python_tag()}-")

    def test_pip_is_given_this_nousts_list_by_hash_and_wheels_only(self, environment: Path) -> None:
        """Nothing PyPI publishes after the release is installed, and nothing is built as root."""
        runner = PipRunner()

        web_stack.build_environment(runner=runner)

        argv = runner.calls[0]
        assert "--require-hashes" in argv
        assert argv[argv.index("--only-binary") + 1] == ":all:"
        assert argv[argv.index("--requirement") + 1] == str(web_stack_lock.lock_path())
        assert "--no-binary" not in argv and "--no-deps" not in argv
        # Only the list says what is installed: no specifier of the table reaches pip by itself.
        for requirement in REQUIREMENTS:
            assert requirement.pip not in argv
        assert not [arg for arg in argv if "==" in arg or ">=" in arg]

    def test_the_marker_says_which_list_the_copy_was_installed_from(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner())

        lock = web_stack_lock.read()
        assert lock is not None
        assert web_stack.installed_from_lock() == lock.digest

    @pytest.mark.parametrize(
        ("python", "machine"),
        [("3.9", "x86_64"), ("3.15", "x86_64"), (None, "riscv64"), (None, "ppc64le")],
    )
    def test_without_a_list_for_this_python_and_processor_nothing_is_installed_or_made(
        self,
        environment: Path,
        monkeypatch: pytest.MonkeyPatch,
        python: str | None,
        machine: str,
    ) -> None:
        runner = PipRunner()
        if python is not None:
            monkeypatch.setattr(web_stack_lock, "python_version", lambda: python)
        monkeypatch.setattr(web_stack_lock, "machine", lambda: machine)

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert raised.value.coded is not None
        assert raised.value.coded.code == "web_stack.no_list"
        assert runner.calls == []
        assert not environment.exists()

    def test_what_pip_leaves_must_be_exactly_the_list(self, environment: Path) -> None:
        """A pip.conf or a PIP_ variable that adds or holds back a package is not taken silently."""
        write_list(DEBIAN_13)
        runner = PipRunner({**DEBIAN_13, "extra-package": "1.0"}, listed=False)

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert raised.value.coded is not None
        assert raised.value.coded.code == "web_stack.not_the_list"
        assert "extra-package - -> 1.0" in raised.value.message
        assert not web_stack.environment_state().ready

    def test_the_directory_of_waiting_is_gone_and_the_marker_says_noust_made_it(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner())

        assert not (environment / f".building-{web_stack.python_tag()}").exists()
        assert (environment / web_stack.MARKER_NAME).is_file()
        assert web_stack.python_tag() in (environment / web_stack.MARKER_NAME).read_text()

    def test_nobody_else_can_write_what_was_made(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner())

        site = web_stack.environment_site()
        assert site is not None
        assert web_stack.unsafe_reason(environment) is None
        assert web_stack.unsafe_reason_of_tree(site) is None
        assert site.stat().st_mode & 0o022 == 0

    def test_a_restrictive_umask_of_the_caller_does_not_make_a_directory_nobody_can_read(
        self, environment: Path
    ) -> None:
        previous = os.umask(0o077)
        try:
            web_stack.build_environment(runner=PipRunner())
        finally:
            os.umask(previous)

        site = web_stack.environment_site()
        assert site is not None
        assert site.stat().st_mode & 0o755 == 0o755

    def test_the_caller_gets_its_umask_back(self, environment: Path) -> None:
        previous = os.umask(0o027)
        try:
            web_stack.build_environment(runner=PipRunner())
            assert os.umask(0o027) == 0o027
        finally:
            os.umask(previous)

    def test_making_it_again_puts_a_new_generation_live_and_keeps_the_old_for_who_runs_on_it(
        self, environment: Path
    ) -> None:
        old = _make_ready(environment, UBUNTU_24_04)
        (old / "left-over-of-the-old-one").write_text("x")

        report = web_stack.build_environment(runner=PipRunner(DEBIAN_13))

        assert report.site != old
        assert not (report.site / "left-over-of-the-old-one").exists()
        assert web_stack.installed_versions([str(report.site)])["fastapi"] == "0.115.11"
        assert (old / "left-over-of-the-old-one").exists()
        assert not list(environment.glob(".replaced-*"))

    def test_when_pip_fails_the_copy_there_was_is_as_it_was_and_nothing_is_left_half_made(
        self, environment: Path
    ) -> None:
        site = _make_ready(environment, UBUNTU_24_04)
        runner = PipRunner(exit_code=1)
        runner.pip_stderr = "ERROR: Could not find a version that satisfies the requirement fastapi"

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert "could not be installed" in raised.value.message
        assert "Could not find a version" in (raised.value.output or "")
        assert "noust web install" in raised.value.details
        assert web_stack.installed_versions([str(site)])["fastapi"] == "0.101.0"
        assert not (environment / f".building-{web_stack.python_tag()}").exists()

    def test_when_pip_fails_on_a_server_with_no_copy_none_appears(self, environment: Path) -> None:
        with pytest.raises(DependencyError):
            web_stack.build_environment(runner=PipRunner(exit_code=1))

        assert web_stack.environment_state().state in {"absent", "unmanaged"}
        assert not (environment / web_stack.python_tag()).exists()

    def test_what_pip_left_is_judged_by_the_same_rule_before_it_is_put_in_place(
        self, environment: Path
    ) -> None:
        runner = PipRunner(DEBIAN_12)

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert "fastapi 0.92.0" in raised.value.message
        assert not (environment / web_stack.python_tag()).exists()
        assert not (environment / f".building-{web_stack.python_tag()}").exists()

    def test_a_directory_noust_did_not_make_is_refused_before_pip_runs(
        self, environment: Path
    ) -> None:
        environment.mkdir()
        (environment / "mine").write_text("x")
        runner = PipRunner()

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert "did not make it" in raised.value.message
        assert runner.calls == []
        assert (environment / "mine").exists()

    def test_a_copy_anyone_can_write_is_refused_before_pip_runs(self, environment: Path) -> None:
        _make_ready(environment)
        environment.chmod(0o777)
        runner = PipRunner()

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert "someone who is not root" in raised.value.message
        assert runner.calls == []

    def test_without_pip_it_says_which_command_gives_it(
        self, environment: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(web_stack, "_pip_available", lambda: False)
        monkeypatch.setattr(
            web_stack, "_install_pip_command", lambda _runner: "apt install python3-pip"
        )
        runner = PipRunner()

        with pytest.raises(DependencyError) as raised:
            web_stack.build_environment(runner=runner)

        assert "pip is not available" in raised.value.message
        assert "apt install python3-pip" in raised.value.details
        assert runner.calls == []
        assert not environment.exists()

    @pytest.mark.parametrize(
        ("programs", "command"),
        [
            (("apt-get",), "apt install python3-pip"),
            (("dnf",), "dnf install python3-pip"),
            # SUSE names pip after the interpreter that uses it: Leap 15.6's Python is 3.11, and
            # its python3-pip is for 3.6, which Noust does not run on.
            (("zypper",), f"zypper install python3{sys.version_info.minor}-pip"),
            ((), "install pip for " + sys.executable),
        ],
    )
    def test_the_command_that_gives_pip_is_the_one_of_the_package_manager_there(
        self, programs: tuple[str, ...], command: str
    ) -> None:
        assert web_stack._install_pip_command(FakeRunner().only_knows(*programs)) == command

    def test_a_rehearsal_changes_nothing_and_says_what_it_would_do(self, environment: Path) -> None:
        runner = PipRunner()
        steps: list[str] = []

        web_stack.build_environment(runner=runner, dry_run=True, on_step=steps.append)

        assert runner.calls == []
        assert not environment.exists()
        assert any("would install" in step for step in steps)


class TestRemovingTheCopy:
    def test_it_is_removed_whole(self, environment: Path) -> None:
        _make_ready(environment)

        assert web_stack.remove_environment() is True

        assert not environment.exists()

    def test_with_none_there_is_nothing_to_remove(self, environment: Path) -> None:
        assert web_stack.remove_environment() is False

    def test_a_rehearsal_says_there_is_one_and_leaves_it(self, environment: Path) -> None:
        _make_ready(environment)

        assert web_stack.remove_environment(dry_run=True) is True

        assert environment.exists()


class TestVirtualenv:
    def test_a_virtual_environment_is_an_environment_of_its_own(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "base_prefix", "/usr")
        monkeypatch.setattr(sys, "prefix", "/opt/noust")

        assert web_stack.in_virtualenv() is True

    def test_the_system_python_is_not(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "base_prefix", "/usr")
        monkeypatch.setattr(sys, "prefix", "/usr")

        assert web_stack.in_virtualenv() is False
