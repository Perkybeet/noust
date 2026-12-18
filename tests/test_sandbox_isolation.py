# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A build with no user namespace of its own runs, one at a time.

``PrivateUsers=yes`` keeps two builds, both ``noust-build``, out of each other's ``/proc``. Where the
kernel gives no user namespace, systemd 249, 255 and 257 fail the unit with ``217/USER`` (measured
under a seccomp filter that answers ENOSPC, as ``user.max_user_namespaces=0`` does), so every build
stopped. Each build now checks first; without the namespace its units go without the property and
each command waits for every other build's with ``flock``, said in the build's log and by
``noust health``.
"""

from __future__ import annotations

import ast
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from noust.core import build_isolation, paths
from noust.core.logger import Logger
from noust.core.runner import FakeRunner, SandboxSpec, sandbox_prefix
from noust.deployers.helpers import sandbox as build_sandbox

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"
ISOLATED = "         0          0          1\n       998        998          1\n"
WHOLE = "         0          0 4294967295\n"


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(paths, "BUILD_ISOLATION_FILE", tmp_path / "run" / "build-isolation")
    monkeypatch.setattr(paths, "BUILD_LOCK_FILE", tmp_path / "lock" / "noust-builds.lock")
    (tmp_path / "lock").mkdir()
    monkeypatch.setattr(build_isolation, "_isolated", True)
    yield


def _spec(**overrides: object) -> SandboxSpec:
    return SandboxSpec(**{"user": "noust-build", "name": "shop-example-com", **overrides})  # type: ignore[arg-type]


def _check(runner: FakeRunner) -> build_isolation.Isolation:
    return build_isolation.check(runner, _spec())


def _prefix(spec: SandboxSpec) -> list[str]:
    return sandbox_prefix(spec, unit="noust-sandbox-x", env_file=Path("/run/x.env"))


def test_a_build_that_gets_its_namespace_keeps_it_and_waits_for_nobody() -> None:
    runner = FakeRunner().script(["cat", "/proc/self/uid_map"], stdout=ISOLATED)

    found = _check(runner)

    assert found.isolated and not paths.BUILD_ISOLATION_FILE.exists()
    argv = _prefix(_spec())
    assert "--property=PrivateUsers=yes" in argv and not build_isolation.waits(_spec())
    assert build_isolation.take_turn(_spec()) is None
    assert build_isolation.shared_namespace() is None


@pytest.mark.parametrize(
    ("stdout", "stderr", "code"),
    [
        ("", "Job for run-u3.service failed: status=217/USER", 1),  # systemd 249 to 257
        (WHOLE, "", 0),  # a systemd that would ignore the property
    ],
)
def test_without_a_namespace_builds_go_on_one_at_a_time(
    stdout: str, stderr: str, code: int
) -> None:
    runner = FakeRunner().script(
        ["cat", "/proc/self/uid_map"], stdout=stdout, stderr=stderr, exit_code=code
    )

    found = _check(runner)

    assert not found.isolated and found.evidence
    argv = _prefix(_spec())
    assert not any("PrivateUsers" in arg for arg in argv) and argv[-1] == "--"
    assert build_isolation.waits(_spec())
    assert build_isolation.shared_namespace() == " ".join((stdout or stderr).split())


def test_the_check_asks_for_the_namespace_whatever_the_last_one_found() -> None:
    runner = FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1, stderr="217/USER")
    _check(runner)
    runner = FakeRunner().script(["cat", "/proc/self/uid_map"], stdout=ISOLATED)

    found = _check(runner)

    ((_inner, spec),) = runner.sandboxed
    assert spec.private_users is True and found.isolated
    assert "--property=PrivateUsers=yes" in _prefix(_spec())
    assert not paths.BUILD_ISOLATION_FILE.exists()


def test_a_terminal_and_a_loose_command_never_wait_for_a_build() -> None:
    build_isolation.check(FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1), _spec())

    assert not build_isolation.waits(_spec(interactive=True))
    assert not build_isolation.waits(_spec(strict=False))
    assert not build_isolation.waits(_spec(private_users=True))
    # An application's own account: a migration, a hook, a command from the console.
    assert not build_isolation.waits(_spec(user="noust-app-shop"))


def test_each_build_checks_and_says_it_in_its_log(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(build_sandbox, "ensure_build_account", lambda runner: None)
    monkeypatch.setattr(
        build_sandbox, "self_test", lambda runner, fs: build_sandbox.SelfTest(passed=True)
    )
    logger = Logger()
    monkeypatch.setattr(logger, "warning", said.append)
    runner = FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1, stderr="217/USER")

    build_sandbox.require_working_sandbox(runner, "shop.example.com", logger=logger)
    build_sandbox.require_working_sandbox(runner, "shop.example.com", logger=logger)

    assert len(runner.sandboxed) == 2
    assert len(said) == 2 and "one at a time" in said[0]


def test_health_says_the_builds_run_one_at_a_time() -> None:
    from noust.managers import health

    build_isolation.check(
        FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1, stderr="217/USER"),
        _spec(),
    )
    warnings: list[str] = []

    check = health._check_builds(warnings)

    assert check.status == "warning" and "one at a time" in check.value
    assert any("user.max_user_namespaces" in warning for warning in warnings)


def test_only_build_isolation_names_the_user_namespace_of_a_unit() -> None:
    """The next place that writes the property would skip the check and the lock: one place."""
    found = []
    for path in SRC.rglob("*.py"):
        if path.name == "build_isolation.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "PrivateUsers" in node.value:
                    found.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert found == []


def test_a_build_waits_for_the_other_s_turn_held_outside_its_unit() -> None:
    """The lock is the runner's, as root: nothing a build runs can let it go before its unit ends."""
    build_isolation.check(FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1), _spec())
    cancelled = threading.Event()
    cancelled.set()
    first = build_isolation.take_turn(_spec())
    assert first is not None

    # It would wait, the first holds the turn: cancelled, it gives up, and the runner then refuses
    # to start the command.
    assert build_isolation.take_turn(_spec(), cancelled) is None
    build_isolation.end_turn(first)
    second = build_isolation.take_turn(_spec(), cancelled)

    assert second is not None
    build_isolation.end_turn(second)


def test_a_process_that_has_not_checked_follows_what_the_last_build_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The console's one-off commands start no build: they take the builds' answer, not a guess."""
    build_isolation.check(FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1), _spec())
    monkeypatch.setattr("noust.core.build_isolation._isolated", None)

    assert not build_isolation.isolated()
    assert not any("PrivateUsers" in arg for arg in _prefix(_spec()))

    paths.BUILD_ISOLATION_FILE.unlink()
    assert build_isolation.isolated()


def test_the_lock_is_root_s_alone_in_root_s_directory() -> None:
    """Nobody else can open it: holding it would stop every build of the machine."""
    build_isolation.check(FakeRunner().script(["cat", "/proc/self/uid_map"], exit_code=1), _spec())
    turn = build_isolation.take_turn(_spec())
    build_isolation.end_turn(turn)

    assert paths.BUILD_LOCK_FILE.stat().st_mode & 0o777 == 0o600
