# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Stopping a Compose stack reads nothing of its tree.

Compose given the files does what they say at the moment it reads them: a hook before a stop, a
``provider`` of a service, which runs a command of the tree as root. The tree is a directory a container
of the stack can have mounted (``./:/app``), and nothing judges it after the stack has started; a stop is
never held back, so there is no gate to judge it at either. So every stop of Noust addresses the stack by
its project and gives Compose no file: no ``-f``, no ``COMPOSE_FILE`` in the environment, and an empty
``--env-file`` so the directory's own ``.env`` (which can name a file too) is not read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from noust.core.docker import by_name
from noust.core.runner import FakeRunner
from noust.deployers.docker_compose import DockerComposeDeployer

PROJECT = "shop-example-com"


def _deployer(tmp_path: Path) -> DockerComposeDeployer:
    """A stack whose directory holds a compose file, with its project pinned as the store would."""
    app_path = tmp_path / PROJECT
    app_path.mkdir()
    (app_path / "docker-compose.yml").write_text("services: {}\n")
    deployer = DockerComposeDeployer(runner=FakeRunner())
    deployer.app_path = app_path
    deployer.compose_path = app_path / "docker-compose.yml"
    deployer._stored_project = PROJECT
    return deployer


class TestTheArgvReadsNoFile:
    """What a stop gives Compose, whichever verb and however it is reached."""

    @pytest.mark.parametrize("verb", sorted(by_name.VERBS))
    def test_every_stop_verb_gives_no_file(self, tmp_path: Path, verb: str) -> None:
        deployer = _deployer(tmp_path)

        argv = deployer._compose(verb, "--remove-orphans")

        assert argv[:6] == ["docker", "compose", "-p", PROJECT, "--env-file", "/dev/null"]
        assert "-f" not in argv
        assert str(deployer.app_path / "docker-compose.yml") not in argv

    def test_a_start_still_names_the_file(self, tmp_path: Path) -> None:
        # The guard judges what a start resolves; a start, unlike a stop, is held to it.
        deployer = _deployer(tmp_path)
        argv = deployer._compose("up", "-d", "--remove-orphans")
        assert "-f" in argv and str(deployer.app_path / "docker-compose.yml") in argv
        assert "/dev/null" not in argv

    def test_down_of_the_deployer_is_a_stop_by_name(self, tmp_path: Path) -> None:
        deployer = _deployer(tmp_path)

        assert deployer.down() is True

        [call] = deployer.runner.calls
        assert call == (
            "docker",
            "compose",
            "-p",
            PROJECT,
            "--env-file",
            "/dev/null",
            "down",
            "--remove-orphans",
        )


class TestWhenComposeCannotDoIt:
    """A Compose that will not stop from a name alone leaves Docker to stop the containers by their label."""

    def test_the_containers_are_stopped_by_label(self, tmp_path: Path) -> None:
        runner = FakeRunner()
        runner.script(["docker", "compose"], exit_code=1, stderr="no configuration file")
        runner.script(["docker", "ps", "--all", "--quiet", "--no-trunc"], stdout="abc123\ndef456\n")

        result = by_name.run(runner, PROJECT, "stop", timeout=30)

        assert result.success
        assert ("docker", "stop", "abc123", "def456") in [tuple(c) for c in runner.calls]

    def test_down_removes_the_containers_by_label(self, tmp_path: Path) -> None:
        runner = FakeRunner()
        runner.script(["docker", "compose"], exit_code=1)
        runner.script(["docker", "ps"], stdout="abc123\n")

        by_name.run(runner, PROJECT, "down", "--remove-orphans", timeout=30)

        calls = [tuple(c) for c in runner.calls]
        assert ("docker", "stop", "abc123") in calls
        assert ("docker", "rm", "--force", "abc123") in calls


def test_the_unit_line_reads_no_file() -> None:
    """The ``ExecStop`` systemd runs carries the same three things and nothing of the tree."""
    line = by_name.unit_line(PROJECT)
    assert "-u COMPOSE_FILE" in line
    assert "--env-file /dev/null" in line
    assert "-f " not in line and PROJECT in line
