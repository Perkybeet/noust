# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What an application's builds kept outside its directory goes with it, and is not the next one's.
"""

# The deletion harness is imported rather than replicated.
# ruff: noqa: F811

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core import paths
from noust.core.recipe_sources import recipe_source_dir
from noust.core.store import App, NoustStore
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.sandbox import cache_dir_for
from noust.deployers.helpers.target import claim_deploy_target
from noust.deployers.lifecycle import delete_app
from noust.managers.source_manager import SourceManager
from tests.support.app_deletion import (  # noqa: F401  (pytest resolves fixtures by name)
    DOMAIN,
    apps_directory,
    compose_app,
    machine,
    store,
)

NAME = domain_to_app_name(DOMAIN)


@pytest.fixture(autouse=True)
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "BUILD_CACHE_DIR", tmp_path / "cache")
    folder = cache_dir_for(NAME)
    (folder / "npm").mkdir(parents=True)
    (folder / "npm" / "package.tgz").write_text("left")
    return folder


def test_deleting_it_takes_its_cache_and_its_recipe_source(
    tmp_path: Path, store: NoustStore, machine: Any, cache: Path
) -> None:
    compose_app(store, tmp_path / "apps" / NAME)
    source = recipe_source_dir(NAME, store)
    source.mkdir(parents=True)
    neighbour = cache_dir_for("another-app")
    neighbour.mkdir()

    outcome = delete_app(DOMAIN, remove_files=True)

    assert outcome.warnings == ()
    assert not cache.exists() and not source.exists()
    assert neighbour.is_dir()


def test_a_link_in_its_place_goes_and_not_what_it_points_at(
    tmp_path: Path, store: NoustStore, machine: Any, cache: Path
) -> None:
    compose_app(store, tmp_path / "apps" / NAME)
    kept = cache.rename(tmp_path / "elsewhere")
    cache.symlink_to(kept)

    delete_app(DOMAIN, remove_files=True)

    assert not cache.is_symlink()
    assert (kept / "npm" / "package.tgz").read_text() == "left"


def test_another_application_with_the_same_name_keeps_it(
    tmp_path: Path, store: NoustStore, machine: Any, cache: Path
) -> None:
    """A pair from before two domains with one name were refused."""
    compose_app(store, tmp_path / "apps" / NAME)
    store.create_app(App(domain=NAME))

    delete_app(DOMAIN, remove_files=True)

    assert cache.is_dir()


def test_a_new_application_starts_without_the_one_before_s(
    tmp_path: Path, store: NoustStore, cache: Path
) -> None:
    claim_deploy_target(tmp_path / "new", domain=DOMAIN, existing=None, replace=False)

    assert not cache.exists()


def test_a_redeploy_and_an_adoption_leave_it(
    tmp_path: Path, store: NoustStore, cache: Path
) -> None:
    claim_deploy_target(tmp_path / "new", domain=DOMAIN, existing=None, replace=False, adopt=True)
    app = store.create_app(App(domain=DOMAIN))
    claim_deploy_target(tmp_path / "new", domain=DOMAIN, existing=app, replace=False)

    assert (cache / "npm" / "package.tgz").is_file()


@pytest.mark.parametrize("inside", ["", "/web"])
def test_the_folder_another_application_is_deployed_from_stays(
    tmp_path: Path, store: NoustStore, machine: Any, cache: Path, inside: str
) -> None:
    """One imported or cloned from it reads the same recipe's folder on each update."""
    compose_app(store, tmp_path / "apps" / NAME)
    source = recipe_source_dir(NAME, store)
    (source / "web").mkdir(parents=True)
    (source / "web" / "compose.yml").write_text("services: {}")
    store.create_app(App(domain="copy.example.net", source=f"{source}{inside}"))

    outcome = delete_app(DOMAIN, remove_files=True)

    assert outcome.warnings == ()
    assert not cache.exists()
    SourceManager().fetch(source=f"{source}{inside}", destination=tmp_path / "update")
    assert list((tmp_path / "update").rglob("compose.yml"))


def test_a_source_that_only_looks_like_the_folder_does_not_keep_it(
    tmp_path: Path, store: NoustStore, machine: Any, cache: Path
) -> None:
    compose_app(store, tmp_path / "apps" / NAME)
    source = recipe_source_dir(NAME, store)
    source.mkdir(parents=True)
    for number, other in enumerate((f"{source}-2", "https://git.example.com/a/b.git", None)):
        store.create_app(App(domain=f"copy{number}.example.net", source=other))

    delete_app(DOMAIN, remove_files=True)

    assert not source.exists()
