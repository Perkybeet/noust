# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The web server answers for a site with the application's own files.

nginx follows the links of the directory it serves, with an account that reads more than one
application. The directory is the repository's or its build's, so before a release takes traffic each
link of it is followed as nginx would, and the release is refused when one leads out of the
application.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from noust.core.exceptions import DeploymentError
from noust.core.runner import FakeRunner
from noust.core.store import NoustStore
from noust.deployers.base import BaseDeployer
from noust.deployers.helpers.served_files import links_leading_out
from noust.deployers.php_fpm import PhpFpmDeployer
from noust.deployers.static import StaticDeployer
from noust.deployers.vite import ViteDeployer

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path, Path]:
    """An application, the directory its release serves and one of another application."""
    application, other = tmp_path / "apps" / "shop", tmp_path / "apps" / "other"
    served = application / "releases" / "1" / "dist"
    served.mkdir(parents=True)
    (served / "index.html").write_text("own")
    (application / "shared" / "uploads").mkdir(parents=True)
    other.mkdir()
    (other / "index.html").write_text("another application's")
    return application, served, other


def _named(application: Path, served: Path) -> list[str]:
    return [link.name for link, _ in links_leading_out(served, application)]


class TestLinks:
    def test_what_stays_in_the_application_is_served(self, places: tuple[Path, Path, Path]) -> None:
        application, served, _ = places
        (served / "latest.html").symlink_to("index.html")
        (served / "src").symlink_to("../src")
        (application / "releases" / "1" / "src").mkdir()
        (served / "uploads").symlink_to("../../../shared/uploads")
        (served / "python").symlink_to("/usr/bin/python3")
        (served / ".venv").mkdir()
        (served / ".venv" / "cfg").symlink_to("/etc/hosts")
        assert _named(application, served) == []

    def test_what_an_operator_keeps_in_shared_is_theirs(
        self, places: tuple[Path, Path, Path], tmp_path: Path
    ) -> None:
        application, served, _ = places
        (tmp_path / "disk").mkdir()
        (application / "shared" / "media").symlink_to(tmp_path / "disk")
        (served / "media").symlink_to("../../../shared/media")
        (served / "cover.png").symlink_to("../../../shared/media/cover.png")
        assert _named(application, served) == []

    @pytest.mark.parametrize("target", ["/etc", "/etc/hosts", "../../../../other", "/not/there"])
    def test_a_link_that_leads_out_is_named(
        self, places: tuple[Path, Path, Path], target: str
    ) -> None:
        application, served, _ = places
        (served / "deep").mkdir()
        (served / "deep" / "link").symlink_to("../" + target if target[0] == "." else target)
        assert _named(application, served) == ["link"]

    def test_the_directory_itself_is_judged(self, places: tuple[Path, Path, Path]) -> None:
        application, served, other = places
        out = served.parent / "public"
        out.symlink_to(other)
        assert _named(application, out) == ["public"]
        assert _named(application, served / ".." / ".." / ".." / ".." / "other") == ["other"]

    def test_the_way_through_other_links_is_followed(self, places: tuple[Path, Path, Path]) -> None:
        """Out in two steps; out through shared/; and out from a directory a link brings in."""
        application, served, other = places
        release = served.parent
        (release / "step").symlink_to(other)
        (served / "two-steps").symlink_to("../step/index.html")
        (served / "through-shared").symlink_to("../../../shared/uploads/../../../other")
        (release / ".kept").mkdir()
        (release / ".kept" / "brought-in").symlink_to(other)
        (served / "kept").symlink_to("../.kept")
        assert sorted(_named(application, served)) == ["brought-in", "through-shared", "two-steps"]

    def test_the_environment_file_and_a_loop_are_not_served(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        application, served, _ = places
        (application / "shared" / ".env").write_text("KEPT=1")
        (served / "settings.txt").symlink_to("../../../shared/.env")
        (served / "loop").symlink_to("loop")
        assert sorted(_named(application, served)) == ["loop", "settings.txt"]


def _prepared(
    made: BaseDeployer, application: Path, *, layout: str = "releases", tree: Path | None = None
) -> BaseDeployer:
    made.configure("shop.example.com", "/srv/shop", app_path=application)
    made._layout = layout
    (tree or made.tree_root).mkdir(parents=True, exist_ok=True)
    return made


class TestDeployment:
    @pytest.mark.parametrize("kind", [StaticDeployer, ViteDeployer, PhpFpmDeployer])
    def test_a_release_that_would_serve_anothers_files_is_refused(
        self, places: tuple[Path, Path, Path], store: NoustStore, kind: type[BaseDeployer]
    ) -> None:
        application, _, other = places
        runner = FakeRunner()
        made = _prepared(kind(runner=runner), application)
        directory = made.tree_root / ("public" if kind is PhpFpmDeployer else "dist")
        directory.mkdir()
        (directory / "index.html").write_text("own")
        (directory / "index.php").write_text("<?php")
        (directory / "more").symlink_to(other)

        with pytest.raises(DeploymentError) as refused:
            made._set_permissions()

        assert str(other) in refused.value.details
        assert not runner.calls

    def test_an_output_directory_outside_the_release_is_refused(
        self, places: tuple[Path, Path, Path], store: NoustStore
    ) -> None:
        """``outDir`` is read from the project's own configuration."""
        application, _, other = places
        made = _prepared(ViteDeployer(runner=FakeRunner()), application)
        (made.tree_root / "vite.config.js").write_text(
            f'export default {{ build: {{ outDir: "{other}" }} }}'
        )
        made._detect_build_mode()  # type: ignore[attr-defined]

        with pytest.raises(DeploymentError):
            made._set_permissions()

    def test_a_site_written_again_later_is_judged_again(
        self, places: tuple[Path, Path, Path], store: NoustStore
    ) -> None:
        """A name added to the application reads the output directory from the project once more."""
        application, _, other = places
        made = _prepared(ViteDeployer(runner=FakeRunner()), application)
        (made.tree_root / "vite.config.js").write_text(
            f'export default {{ build: {{ outDir: "{other}" }} }}'
        )
        made.inspect_site()

        with pytest.raises(DeploymentError) as refused:
            made._write_site(None, with_ssl=False)  # type: ignore[arg-type]

        assert str(other) in refused.value.details

    def test_in_place_it_is_said_and_the_operators_link_stays(
        self,
        places: tuple[Path, Path, Path],
        store: NoustStore,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _, _, other = places
        application = other.parent / "old"
        made = _prepared(StaticDeployer(runner=FakeRunner()), application, layout="inplace")
        (application / "index.html").write_text("own")
        (application / "media").symlink_to(other)

        made._set_permissions()

        assert "not the application's" in capsys.readouterr().out


def test_every_type_served_from_files_says_from_where() -> None:
    """A type that gives its site a directory names it to the deployment too."""
    silent, given = [], []
    for path in sorted((SRC / "deployers").rglob("*.py")):
        for made in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(made, ast.ClassDef):
                continue
            methods = {node.name: node for node in made.body if isinstance(node, ast.FunctionDef)}
            context = methods.get("get_template_context")
            if context is not None and any(
                isinstance(node, ast.Constant) and node.value in {"static_dir", "document_root"}
                for node in ast.walk(context)
            ):
                given.append(made.name)
                if "served_directory" not in methods:
                    silent.append(made.name)
    assert given
    assert silent == []
