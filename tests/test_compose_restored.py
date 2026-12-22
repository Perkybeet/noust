# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Going back to a backup of a Compose stack: its images are built from the files that came back.

The restore puts the files in place and the unit's ``up`` recreates what changed; between the two the
images are built again, after the questions an update asks of a compose file, and the tree keeps the
owners its containers expect.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.exceptions import DeploymentError, DockerError
from noust.core.runner import FakeRunner
from noust.core.store import App, AppType, NoustStore
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.managers import rollback_manager
from noust.managers.rollback_manager import RollbackManager
from tests.support.compose_gate_rig import Machine, machine, make_stack, store, units  # noqa: F401

# ruff: noqa: F811


def rebuilt(domain: str, tree: Path) -> list[str]:
    """Rebuild a restored stack as a rollback does; what was mirrored into its log."""
    captured: list[Any] = []
    RollbackManager()._rebuild(
        domain,
        tree,
        SimpleNamespace(also_capture=captured.append),  # type: ignore[arg-type]
        app_type=AppType.DOCKER_COMPOSE.value,
        strict=True,
    )
    return captured


@pytest.fixture
def stack(
    machine: Machine, store: NoustStore, units: Path, tmp_path: Path, monkeypatch: Any
) -> tuple[App, Path]:
    """A stack of a server, whose tree nobody may hand to a service account."""
    monkeypatch.setattr(
        rollback_manager, "hand_over_tree", lambda *a, **k: pytest.fail("the tree changed hands")
    )
    app = make_stack(tmp_path, store, units, machine, "stack.example.com")
    return app, Path(str(app.app_path))


def built(runner: FakeRunner) -> list[str]:
    """What was asked of Compose that builds, downloads or starts something."""
    verbs = ("build", "pull", "up")
    return [word for call in runner.calls if call[0] == "docker" for word in call if word in verbs]


def test_the_images_are_built_from_the_restored_files(
    machine: Machine, stack: tuple[App, Path]
) -> None:
    app, tree = stack

    captured = rebuilt(app.domain, tree)

    assert built(machine) == ["build", "pull"]
    assert len(captured) == 1, "the build is in the rollback's own log"


def test_a_build_that_fails_fails_the_rollback(
    machine: Machine, stack: tuple[App, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(self: DockerComposeDeployer, no_cache: bool = False) -> None:
        raise DockerError("Failed to build Docker images", "no space left")

    monkeypatch.setattr(DockerComposeDeployer, "_build_images", refused)

    with pytest.raises(DockerError, match="no space left"):
        rebuilt(stack[0].domain, stack[1])


def test_restored_files_that_ask_for_the_server_build_nothing(
    machine: Machine, stack: tuple[App, Path]
) -> None:
    app, tree = stack
    (tree / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: nginx\n    privileged: true\n"
    )
    machine.stacks[str(tree)]["privileged"] = True

    with pytest.raises(DeploymentError, match="privileged"):
        rebuilt(app.domain, tree)

    assert built(machine) == []
