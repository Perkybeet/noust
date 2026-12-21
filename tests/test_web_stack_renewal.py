# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Making Noust's own copy of the console's packages again, without ever leaving the console without one.

The copy is the only thing the console of Debian 12 and Ubuntu 22.04 can run on, so renewing it is
held to three promises: the new one is built beside the old and judged and tried before anything
changes, the change is one step (the marker names the live generation), and a console that is
running keeps the files it imported. Each way a renewal can fail leaves the copy there was.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.core import paths, web_stack, web_stack_lock
from noust.core.exceptions import DependencyError
from noust.core.fs import RealFileSystem
from tests.support.web_stacks import (
    DEBIAN_12,
    DEBIAN_13,
    PipRunner,
    make_ready_copy,
    use_lists,
    write_list,
    write_stack,
)

NEWER = {**DEBIAN_13, "fastapi": "0.124.1", "starlette": "0.50.0"}


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Noust's own copy, where nothing is made yet, and a pip that is there."""
    root = tmp_path / "web-env"
    monkeypatch.setattr(paths, "WEB_ENV_DIR", root)
    use_lists(monkeypatch, tmp_path)
    monkeypatch.setattr(web_stack, "_pip_available", lambda: True)
    monkeypatch.setattr(web_stack, "_PROC", tmp_path / "proc")
    return root


def _generations(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name.startswith("python"))


def _marker(root: Path) -> dict[str, Any]:
    data = json.loads((root / web_stack.MARKER_NAME).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


class TestTheGenerations:
    def test_a_copy_is_made_as_a_generation_and_the_marker_names_it(
        self, environment: Path
    ) -> None:
        report = web_stack.build_environment(runner=PipRunner())

        name = _marker(environment)["sites"][web_stack.python_tag()]
        assert name.startswith(f"{web_stack.python_tag()}-")
        assert report.site == environment / name
        assert report.ready
        assert web_stack.environment_site() == environment / name

    def test_the_marker_says_what_made_it_when_and_for_which_noust(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner())

        marker = _marker(environment)
        assert marker["made_by"] == "noust web install"
        assert marker["made_at"] and marker["confirmed_at"]
        assert marker["noust"]
        assert marker["requirements"] == [r.pip for r in web_stack.REQUIREMENTS]

    def test_a_copy_laid_out_as_the_first_4_4_builds_did_is_still_read(
        self, environment: Path
    ) -> None:
        site = make_ready_copy(environment)

        report = web_stack.environment_state()

        assert report.ready
        assert report.site == site
        assert site.name == web_stack.python_tag()

    def test_a_marker_that_names_a_directory_outside_the_copy_is_not_followed(
        self, environment: Path
    ) -> None:
        site = make_ready_copy(environment)
        marker = environment / web_stack.MARKER_NAME
        marker.write_text(json.dumps({"sites": {web_stack.python_tag(): "../../etc"}}))

        assert web_stack.environment_site() == site

    @pytest.mark.parametrize(
        "text", ["{not json", "[]", '"text"', '{"sites": "x"}', '{"sites": {"python3.99": 3}}']
    )
    def test_a_marker_that_cannot_be_read_is_a_state_and_not_an_exception(
        self, environment: Path, text: str
    ) -> None:
        make_ready_copy(environment)
        (environment / web_stack.MARKER_NAME).write_text(text)

        report = web_stack.environment_state()

        assert report.state in {"ready", "other_python"}

    def test_a_generation_of_another_python_is_said_to_be_for_that_one(
        self, environment: Path
    ) -> None:
        make_ready_copy(environment)
        (environment / web_stack.python_tag()).rename(environment / "python2.7-20200101000000")

        report = web_stack.environment_state()

        assert report.state == "other_python"
        assert "python2.7" in report.detail

    def test_a_generation_anyone_can_write_is_not_used(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner())
        web_stack.environment_site().chmod(0o777)  # type: ignore[union-attr]

        assert web_stack.environment_state().state == "unsafe"


class TestRenewing:
    def test_the_new_copy_is_built_beside_the_live_one_and_then_the_marker_changes(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        before = web_stack.environment_site()
        assert before is not None
        runner = PipRunner(NEWER)

        renewal = web_stack.renew_environment(runner=runner)

        after = web_stack.environment_site()
        assert renewal.changed
        assert after is not None and after != before
        assert web_stack.installed_versions([str(after)])["fastapi"] == "0.124.1"
        assert web_stack.installed_versions([str(before)])["fastapi"] == "0.115.11"
        assert renewal.site == after
        assert renewal.previous == before.name
        assert runner.targets == [environment / f".building-{web_stack.python_tag()}"]
        assert not runner.targets[0].exists()

    def test_what_changed_is_said_package_by_package(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))

        renewal = web_stack.renew_environment(runner=PipRunner(NEWER))

        assert ("fastapi", "0.115.11", "0.124.1") in renewal.changes
        assert ("starlette", "0.46.1", "0.50.0") in renewal.changes
        assert all(old != new for _name, old, new in renewal.changes)

    def test_there_is_a_working_copy_at_every_moment(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        seen: list[str] = []

        class Watching(RealFileSystem):
            def _look(self) -> None:
                seen.append(web_stack.environment_state().state)

            def rename(self, source: Path, destination: Path) -> None:
                self._look()
                super().rename(source, destination)
                self._look()

            def write_text(self, path: Path, content: str, **kwargs: Any) -> None:  # type: ignore[override]
                self._look()
                super().write_text(path, content, **kwargs)
                self._look()

        web_stack.renew_environment(runner=PipRunner(NEWER), fs=Watching())

        assert seen, "the renewal changed nothing?"
        assert set(seen) == {"ready"}

    def test_the_one_before_is_kept_so_a_console_that_is_running_keeps_its_files(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        first = web_stack.environment_site()

        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert first is not None and first.is_dir()
        assert len(_generations(environment)) == 2

    def test_what_nobody_runs_on_any_more_is_removed(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        first = web_stack.environment_site()
        web_stack.renew_environment(runner=PipRunner(NEWER))
        newer = {**NEWER, "fastapi": "0.125.0"}

        web_stack.renew_environment(runner=PipRunner(newer))

        assert first is not None and not first.exists()
        assert len(_generations(environment)) == 2

    def test_a_generation_a_running_process_has_mapped_is_not_removed_however_old(
        self, environment: Path, tmp_path: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        oldest = web_stack.environment_site()
        assert oldest is not None
        web_stack.renew_environment(runner=PipRunner(NEWER))
        # A console that was started before the two renewals: it maps a file of the oldest.
        proc = tmp_path / "proc" / "4242"
        proc.mkdir(parents=True)
        (proc / "maps").write_text(
            f"7f00-7f01 r-xp 0 08:01 12 {oldest}/pydantic_core/_pydantic_core.so\n"
            "7f02-7f03 r-xp 0 08:01 13 /usr/lib/libc.so.6\n",
            encoding="utf-8",
        )

        web_stack.renew_environment(runner=PipRunner({**NEWER, "fastapi": "0.125.0"}))

        assert oldest.is_dir()

    def test_a_proc_that_cannot_be_read_removes_only_what_is_surely_unused(
        self, environment: Path, tmp_path: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        web_stack.renew_environment(runner=PipRunner(NEWER))
        proc = tmp_path / "proc" / "1"
        proc.mkdir(parents=True)
        (proc / "maps").mkdir()  # reading it fails

        web_stack.renew_environment(runner=PipRunner({**NEWER, "fastapi": "0.125.0"}))

        assert web_stack.environment_state().ready

    def test_what_resolves_to_the_same_changes_nothing_and_renews_the_stamp(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        site = web_stack.environment_site()
        before = _marker(environment)
        before["confirmed_at"] = "2020-01-01T00:00:00Z"
        (environment / web_stack.MARKER_NAME).write_text(json.dumps(before))

        renewal = web_stack.renew_environment(runner=PipRunner(DEBIAN_13))

        assert not renewal.changed
        assert renewal.changes == ()
        assert web_stack.environment_site() == site
        assert len(_generations(environment)) == 1
        assert _marker(environment)["confirmed_at"] != "2020-01-01T00:00:00Z"
        assert _marker(environment)["made_at"] == before["made_at"]
        assert not list(environment.glob(".building-*"))

    @pytest.mark.parametrize("lock", [None, "f" * 64], ids=["without-a-list", "another-list"])
    def test_a_copy_not_installed_from_this_list_is_replaced_even_at_the_same_versions(
        self, environment: Path, lock: str | None
    ) -> None:
        """A copy of an earlier build installed what PyPI resolved; its files were never checked."""
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        marker = _marker(environment)
        marker.pop("lock")
        if lock is not None:
            marker["lock"] = lock
        (environment / web_stack.MARKER_NAME).write_text(json.dumps(marker))

        runner = PipRunner(DEBIAN_13)
        renewal = web_stack.renew_environment(runner=runner)

        assert renewal.changed
        assert any("--require-hashes" in call for call in runner.calls)
        assert _marker(environment)["lock"] == web_stack_lock.read().digest  # type: ignore[union-attr]

    def test_a_copy_installed_from_this_list_is_left_without_running_pip(
        self, environment: Path
    ) -> None:
        """What the update of Noust runs after itself costs no download when the list is the same."""
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        site = web_stack.environment_site()

        runner = PipRunner(DEBIAN_13)
        renewal = web_stack.renew_environment(runner=runner)

        assert not renewal.changed
        assert runner.calls == []
        assert web_stack.environment_site() == site

    def test_without_a_copy_renewing_makes_one(self, environment: Path) -> None:
        renewal = web_stack.renew_environment(runner=PipRunner(DEBIAN_13))

        assert renewal.changed
        assert renewal.previous is None
        assert web_stack.environment_state().ready

    def test_a_rehearsal_changes_nothing_and_says_so(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        runner = PipRunner(NEWER)
        steps: list[str] = []
        before = (environment / web_stack.MARKER_NAME).read_text()

        renewal = web_stack.renew_environment(runner=runner, dry_run=True, on_step=steps.append)

        assert not renewal.changed
        assert runner.calls == []
        assert (environment / web_stack.MARKER_NAME).read_text() == before
        assert any("would" in step for step in steps)


class TestThePromiseThatTheOldOneServes:
    """Every way a renewal can fail leaves the copy there was, and says why."""

    @pytest.fixture
    def live(self, environment: Path) -> Path:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        site = web_stack.environment_site()
        assert site is not None
        return site

    def _unchanged(self, environment: Path, site: Path) -> None:
        assert web_stack.environment_site() == site
        assert web_stack.environment_state().ready
        assert web_stack.installed_versions([str(site)])["fastapi"] == "0.115.11"
        assert not list(environment.glob(".building-*"))
        assert len(_generations(environment)) == 1

    def test_without_a_network_pip_fails_and_nothing_changes(
        self, environment: Path, live: Path
    ) -> None:
        runner = PipRunner(NEWER, exit_code=1)
        runner.pip_stderr = "WARNING: Retrying ... Failed to establish a new connection"

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=runner)

        assert "could not be installed" in raised.value.message
        assert "Failed to establish" in (raised.value.output or "")
        self._unchanged(environment, live)

    def test_pip_that_fails_halfway_leaves_no_half_a_copy(
        self, environment: Path, live: Path
    ) -> None:
        runner = PipRunner(NEWER, exit_code=1)
        runner.partial = True
        runner.pip_stderr = "ERROR: Could not install packages due to an OSError"

        with pytest.raises(DependencyError):
            web_stack.renew_environment(runner=runner)

        self._unchanged(environment, live)

    def test_a_stale_directory_of_waiting_from_a_killed_run_is_cleared_first(
        self, environment: Path, live: Path
    ) -> None:
        stale = environment / f".building-{web_stack.python_tag()}"
        write_stack(stale, {"fastapi": "0.1.0"})

        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert not stale.exists()
        assert web_stack.installed_versions()  # the process still reads versions

    def test_what_pip_left_that_is_not_enough_is_not_put_in_place(
        self, environment: Path, live: Path
    ) -> None:
        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=PipRunner(DEBIAN_12))

        assert "fastapi 0.92.0" in raised.value.message
        self._unchanged(environment, live)

    def test_a_copy_the_whole_console_cannot_import_with_is_not_put_in_place(
        self, environment: Path, live: Path
    ) -> None:
        runner = PipRunner(NEWER)
        runner.probe_exit_code = 1
        runner.probe_stderr = "ImportError: cannot import name 'Foo' from 'starlette.routing'"

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=runner)

        assert "does not start" in raised.value.message
        assert "starlette.routing" in (raised.value.output or "")
        assert "noust web install --renew" in raised.value.details
        self._unchanged(environment, live)

    def test_the_whole_console_is_tried_with_the_new_copy_before_it_changes_anything(
        self, environment: Path, live: Path
    ) -> None:
        runner = PipRunner(NEWER)
        seen: list[Path] = []
        probe_calls = runner.calls

        def watch(_target: Path) -> None:
            seen.append(web_stack.environment_site() or Path())

        runner.on_pip = watch

        web_stack.renew_environment(runner=runner)

        probe = [c for c in probe_calls if "noust.core.web_stack_probe" in c]
        assert probe, "the new copy was never tried"
        assert probe[0][:3] == (sys.executable, "-m", "noust.core.web_stack_probe")
        assert probe[0][3] == str(environment / f".building-{web_stack.python_tag()}")
        assert seen == [live]

    def test_the_probe_has_time_to_build_the_whole_application(
        self, environment: Path, live: Path
    ) -> None:
        timeouts: list[Any] = []

        class Timed(PipRunner):
            def run(self, argv: Any, **kwargs: Any) -> Any:
                if "noust.core.web_stack_probe" in argv:
                    timeouts.append(kwargs.get("timeout"))
                return super().run(argv, **kwargs)

        web_stack.renew_environment(runner=Timed(NEWER))

        assert timeouts and timeouts[0] >= 120

    def test_a_full_disk_is_said_before_anything_is_downloaded(
        self, environment: Path, live: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        free = web_stack.MIN_FREE_BYTES - 1
        monkeypatch.setattr(
            web_stack.shutil, "disk_usage", lambda _p: type("U", (), {"free": free})()
        )
        runner = PipRunner(NEWER)

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=runner)

        assert "not enough free space" in raised.value.message
        assert runner.calls == []
        self._unchanged(environment, live)

    def test_a_disk_that_fills_while_the_copy_is_put_in_place_leaves_the_old_one(
        self, environment: Path, live: Path
    ) -> None:
        class Full(RealFileSystem):
            def write_text(self, path: Path, content: str, **kwargs: Any) -> None:  # type: ignore[override]
                if path.name == web_stack.MARKER_NAME:
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                super().write_text(path, content, **kwargs)

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=PipRunner(NEWER), fs=Full())

        assert "No space left" in (raised.value.output or raised.value.message)
        self._unchanged(environment, live)

    def test_two_renewals_at_once_the_second_is_refused_and_runs_nothing(
        self, environment: Path, live: Path
    ) -> None:
        holder = web_stack.exclusive(environment)
        holder.__enter__()
        try:
            runner = PipRunner(NEWER)
            with pytest.raises(DependencyError) as raised:
                web_stack.renew_environment(runner=runner)
        finally:
            holder.__exit__(None, None, None)

        assert "already being made" in raised.value.message
        assert runner.calls == []
        self._unchanged(environment, live)

    def test_what_a_run_that_just_ended_made_live_is_the_one_before_and_not_an_old_one(
        self, environment: Path, live: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Another renewal ends between this one being asked for and its turn."""
        real = web_stack.exclusive

        @contextlib.contextmanager
        def after_another(root: Path, command: str = web_stack.RENEW_COMMAND) -> Iterator[None]:
            monkeypatch.setattr(web_stack, "exclusive", real)
            others.append(web_stack.renew_environment(runner=PipRunner(NEWER)).site)
            # The list of the Noust this run belongs to, which is read once the turn is its own.
            write_list(newest)
            with real(root, command):
                yield

        others: list[Path] = []
        monkeypatch.setattr(web_stack, "exclusive", after_another)
        newest = {**NEWER, "fastapi": "0.125.0"}

        renewal = web_stack.renew_environment(runner=PipRunner(newest, listed=False))

        assert renewal.previous == others[0].name
        assert renewal.changes == (("fastapi", "0.124.1", "0.125.0"),)
        assert others[0].is_dir()

    def test_python_is_never_run_from_where_the_operator_is(
        self, environment: Path, live: Path
    ) -> None:
        """``python -m`` imports from the current directory first, and this runs as root."""
        places: dict[str, Any] = {}

        class Placed(PipRunner):
            def run(self, argv: Any, **kwargs: Any) -> Any:
                places[argv[2]] = kwargs.get("cwd")
                return super().run(argv, **kwargs)

        web_stack.renew_environment(runner=Placed(NEWER))

        assert places == {"pip": Path("/"), "noust.core.web_stack_probe": Path("/")}

    def test_the_lock_is_free_again_after_a_failure(self, environment: Path, live: Path) -> None:
        with pytest.raises(DependencyError):
            web_stack.renew_environment(runner=PipRunner(NEWER, exit_code=1))

        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert web_stack.installed_versions([str(web_stack.environment_site())])["fastapi"] == (
            "0.124.1"
        )

    def test_a_directory_noust_did_not_make_is_refused_before_pip_runs(
        self, environment: Path
    ) -> None:
        environment.mkdir()
        (environment / "mine").write_text("x")
        runner = PipRunner(NEWER)

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=runner)

        assert "did not make it" in raised.value.message
        assert runner.calls == []
        assert (environment / "mine").exists()
        assert not (environment / ".lock").exists()

    def test_a_copy_anyone_can_write_is_refused_before_pip_runs(
        self, environment: Path, live: Path
    ) -> None:
        environment.chmod(0o777)
        runner = PipRunner(NEWER)

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=runner)

        assert "someone who is not root" in raised.value.message
        assert runner.calls == []

    def test_without_pip_it_says_which_command_gives_it(
        self, environment: Path, live: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(web_stack, "_pip_available", lambda: False)
        monkeypatch.setattr(web_stack, "_install_pip_command", lambda _r: "apt install python3-pip")

        with pytest.raises(DependencyError) as raised:
            web_stack.renew_environment(runner=PipRunner(NEWER))

        assert "apt install python3-pip" in raised.value.details
        self._unchanged(environment, live)


class TestGoingBack:
    def test_the_marker_can_be_put_back_on_the_generation_before(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        first = web_stack.environment_site()
        assert first is not None
        renewal = web_stack.renew_environment(runner=PipRunner(NEWER))

        assert renewal.previous is not None
        web_stack.activate_generation(renewal.previous)

        assert web_stack.environment_site() == first
        assert web_stack.environment_state().ready

    def test_a_generation_that_is_not_there_or_not_valid_is_refused(
        self, environment: Path
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        site = web_stack.environment_site()

        for name in ("python3.1-ffff", "../x", "not-a-generation"):
            with pytest.raises(DependencyError):
                web_stack.activate_generation(name)

        assert web_stack.environment_site() == site

    def test_removing_the_copy_removes_every_generation(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert web_stack.remove_environment() is True

        assert not environment.exists()


class TestWhatTheConsoleRunsOn:
    def test_the_generation_the_process_has_in_front_is_told_from_the_one_that_is_live(
        self, environment: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))
        old = web_stack.environment_site()
        assert old is not None
        monkeypatch.setattr(sys, "path", [str(old), *sys.path])
        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert web_stack.running_generation() == old.name
        assert web_stack.environment_site() != old

    def test_a_process_with_no_copy_in_front_runs_on_none(self, environment: Path) -> None:
        web_stack.build_environment(runner=PipRunner(DEBIAN_13))

        assert web_stack.running_generation() is None


def test_the_versions_the_renewals_above_install_are_a_stack_the_console_runs_on() -> None:
    assert web_stack.judge(NEWER, "environment").valid
