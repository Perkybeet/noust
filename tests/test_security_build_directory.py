# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
After every command of a build, the project's directory is still a directory of its release.

A project can live in a subdirectory of its repository (``build.base_directory``). Its commands own
the release while they run and root works in that directory afterwards, so it is looked at again once
each command has ended, before root writes in it or puts its ``.env`` back.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core.exceptions import ValidationError
from noust.core.runner import FakeRunner
from noust.core.store import NoustStore
from noust.deployers.helpers.sandbox import BuildPhase, SandboxState
from noust.deployers.nodejs import NodeJSDeployer
from tests.support.build_sandbox import as_root  # noqa: F401  (the fixture)

DOMAIN = "shop.example.com"


class MovingRunner(FakeRunner):
    """A runner whose commands put a link where the project was, as a build can."""

    def __init__(self, project: Path, elsewhere: Path, *, at: Path | None = None) -> None:
        super().__init__()
        self.moved = at or project
        self.elsewhere = elsewhere

    def _lookup(self, argv: Any, user: str | None = None, env: Any = None) -> Any:
        if not self.moved.is_symlink():
            self.moved.rename(self.moved.with_name("moved"))
            self.moved.symlink_to(self.elsewhere)
        return super()._lookup(argv, user, env)


@pytest.mark.parametrize("phase", [BuildPhase.INSTALL, BuildPhase.BUILD])
@pytest.mark.parametrize("which", ["project", "parent"])
def test_a_project_directory_a_command_replaced_is_refused_before_root_writes_in_it(
    tmp_path: Path,
    as_root: Any,  # noqa: F811
    store: NoustStore,
    phase: BuildPhase,
    which: str,
) -> None:
    root = tmp_path / "apps" / "shop-example-com"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "web").mkdir(parents=True)
    for directory in (elsewhere, elsewhere / "web"):
        (directory / ".env").write_text("KEPT=1\n")
    deployer = NodeJSDeployer(verbose=False)
    deployer.configure(DOMAIN, "https://example.com/x.git", app_path=root)
    deployer._layout = "releases"
    project = deployer.tree_root / "apps" / "web"
    project.mkdir(parents=True)
    (project / ".env").symlink_to("../../../../shared/.env")
    (deployer.tree_root / "noust.yaml").write_text("build:\n  base_directory: apps/web\n")
    assert deployer.build_path == project
    deployer._runner = MovingRunner(
        project, elsewhere, at=project if which == "project" else project.parent
    )
    deployer._sandbox_regime = SandboxState(domain=DOMAIN, mode="on")
    deployer._sandbox_cache = tmp_path / "cache"
    deployer._sandbox_tree = deployer.tree_root

    with pytest.raises(ValidationError) as refused:
        deployer._run(["npm", "run", "build"], phase=phase)

    assert refused.value.field == "build.base_directory"
    for directory in (elsewhere, elsewhere / "web"):
        assert not (directory / ".env").is_symlink()
        assert (directory / ".env").read_text() == "KEPT=1\n"
