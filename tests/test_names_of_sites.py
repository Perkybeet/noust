# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the web server reads beside a site is that site's alone.

The accounts of a password, the upstream and the folder of the servers are named after the domain with
its dots as dashes, so ``crm-acme.example`` would share those of ``crm.acme.example``: creating it
removed the other's password and deleting it, its upstream. A new site called like another site or
application is refused, and where a server already had both, what one no longer needs is left.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.applock import app_lock
from noust.core.exceptions import DomainConflictError
from noust.core.runner import FakeRunner
from noust.core.store import App, Site
from noust.deployers.helpers.target import name_lock
from noust.managers import webserver
from noust.managers.app_names import require_new_app
from noust.managers.nginx_manager import NGINX_BACKEND, NginxManager
from noust.web.api import arrivals
from noust.web.api import sites as sites_api
from noust.web.jobs import JobType
from tests.support.teams_support import World, build_world
from tests.support.two_teams_units import deploying

THEIRS, TWIN, NAME = "crm.acme.example", "crm-acme.example", "crm-acme-example"
PORT = 3999


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> World:
    made = build_world(tmp_path, monkeypatch)
    mine = made.store.get_app("blog.globex.example")
    assert mine is not None
    mine.port = PORT
    made.store.update_app(mine)
    return made


@pytest.fixture
def nginx(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> NginxManager:
    root = tmp_path / "nginx"
    for name in ("sites-available", "sites-enabled", "noust-upstreams", "noust-auth"):
        (root / name).mkdir(parents=True)
    backend = dataclasses.replace(
        NGINX_BACKEND,
        sites_available=root / "sites-available",
        sites_enabled=root / "sites-enabled",
        upstreams_dir=root / "noust-upstreams",
    )

    monkeypatch.setattr(webserver, "NGINX_BACKEND", backend)

    class Sandboxed(NginxManager):
        def __init__(self, *_args: Any, **_options: Any) -> None:
            super().__init__(backend=backend, runner=runner)

    for module in (sites_api, webserver):
        if hasattr(module, "MANAGERS"):
            monkeypatch.setattr(module, "MANAGERS", {"nginx": Sandboxed})
    monkeypatch.setattr(sites_api, "detect_webserver", lambda *_args, **_options: "nginx")
    return Sandboxed()


@pytest.fixture
def files(nginx: NginxManager, tmp_path: Path) -> list[Path]:
    """The accounts, the upstream and the servers of ``crm.acme.example``."""
    servers = tmp_path / "nginx" / "noust-upstreams" / NAME / "web.servers"
    servers.parent.mkdir()
    found = [
        tmp_path / "nginx" / "noust-auth" / f"{NAME}.users",
        nginx.upstream_path(THEIRS),
        servers,
    ]
    for path in found:
        path.write_text("theirs\n")
    return found


def record_app(world: World, domain: str, team: str = "acme") -> None:
    target = world.targets[team]
    world.store.create_app(
        App(
            domain=domain,
            app_type="nodejs",
            app_path=f"/srv/{team}",
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )


def record_site(world: World, domain: str, path: Path) -> None:
    world.store.create_site(
        Site(domain=domain, webserver="nginx", config_path=str(path), proxy_port=PORT)
    )


def create(world: World, domain: str, who: str = "bob") -> Any:
    return world.client.post(
        "/api/sites",
        headers=world.as_(who),
        json={"domain": domain, "template": "proxy", "port": PORT},
    )


@pytest.mark.parametrize("theirs", ["application", "site"])
@pytest.mark.parametrize("who", ["bob", "admin"])
def test_a_site_called_like_another_is_refused_before_anything_is_written(
    world: World, nginx: NginxManager, files: list[Path], tmp_path: Path, theirs: str, who: str
) -> None:
    if theirs == "application":
        record_app(world, THEIRS)
    else:
        record_site(world, THEIRS, nginx.config_path(THEIRS))

    answer = create(world, TWIN, who)

    assert answer.status_code == 409
    assert answer.json()["coded"]["code"] == "names.same_on_server"
    assert THEIRS not in answer.text
    assert [path.read_text() for path in files] == ["theirs\n"] * 3
    assert not nginx.config_path(TWIN).exists()
    assert world.store.get_site(TWIN) is None


def test_an_application_is_not_called_like_a_site(world: World, nginx: NginxManager) -> None:
    record_site(world, THEIRS, nginx.config_path(THEIRS))

    with pytest.raises(DomainConflictError):
        require_new_app(TWIN)
    # An application deployed on the domain of a site that is there keeps it.
    assert require_new_app(THEIRS) == NAME


def test_a_site_of_its_own_is_created_and_deleted_with_its_files(
    world: World, nginx: NginxManager, files: list[Path]
) -> None:
    assert create(world, THEIRS, "admin").status_code == 200
    assert nginx.config_path(THEIRS).exists()
    # It asks for no password, so the accounts left there are no longer read.
    assert not files[0].exists()

    answer = world.client.delete(f"/api/sites/{THEIRS}", headers=world.as_("admin"))

    assert answer.status_code == 200
    assert not files[1].exists()
    assert not files[2].exists()


def test_the_site_of_an_application_that_has_a_twin_already_is_written(
    world: World, nginx: NginxManager
) -> None:
    record_app(world, THEIRS)
    record_app(world, TWIN, "globex")

    nginx.create_site(TWIN, template="proxy", context={"port": PORT})

    assert nginx.config_path(TWIN).exists()


def test_deleting_one_of_two_that_were_there_leaves_what_the_other_reads(
    world: World, nginx: NginxManager, files: list[Path]
) -> None:
    record_app(world, THEIRS)
    record_app(world, TWIN, "globex")
    nginx.create_site(TWIN, template="proxy", context={"port": PORT})

    nginx.delete_site(TWIN)

    assert not nginx.config_path(TWIN).exists()
    assert [path.read_text() for path in files] == ["theirs\n"] * 3


def test_a_site_is_not_written_when_the_store_cannot_say_who_has_the_name(
    world: World, nginx: NginxManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_options: Any) -> Any:
        raise sqlite3.OperationalError("database disk image is malformed")

    monkeypatch.setattr(type(world.store), "list_sites", broken)

    with pytest.raises(sqlite3.OperationalError):
        nginx.create_site(TWIN, template="proxy", context={"port": PORT})

    assert not nginx.config_path(TWIN).exists()


def test_a_site_is_not_called_like_an_application_that_is_waiting_to_be_deployed(
    world: World, nginx: NginxManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = SimpleNamespace(type=JobType.DEPLOY, metadata={"domain": THEIRS})
    monkeypatch.setattr(
        arrivals, "get_job_manager", lambda: SimpleNamespace(get_active_jobs=lambda: [waiting])
    )

    answer = create(world, TWIN)

    assert answer.status_code == 409
    assert answer.json()["coded"]["code"] == "names.being_deployed"
    assert not nginx.config_path(TWIN).exists()


def test_nor_like_one_that_is_being_deployed(world: World, nginx: NginxManager) -> None:
    with deploying(THEIRS), pytest.raises(DomainConflictError):
        nginx.create_site(TWIN, template="proxy", context={"port": PORT})
    assert not nginx.config_path(TWIN).exists()

    with app_lock(name_lock(THEIRS), "first deployment"):
        # Its own deployment, which has the name, writes its site.
        nginx.create_site(THEIRS, template="proxy", context={"port": PORT})
    assert nginx.config_path(THEIRS).exists()
