# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Two applications are never called the same on the server, and never run as one account.

What an application has there is named after its domain with the dots as dashes, so ``crm.acme.example``
and ``crm-acme.example`` give one name. The second is refused wherever it arrives, before anything is
written under that name, to whoever asks, whether the first is recorded, waiting in the queue or being
deployed. Two long names whose accounts are shortened to the same one get an account each.
"""

from __future__ import annotations

import ast
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import noust
from noust.core import container_store
from noust.core.applock import AppBusyError, app_lock
from noust.core.config import Config
from noust.core.exceptions import DomainConflictError
from noust.core.recipe_sources import recipe_source_dir
from noust.core.runner import FakeRunner
from noust.core.secrets import SecretStore
from noust.core.store import App, NoustStore, Service
from noust.deployers.auto import AutoDeployer
from noust.deployers.container import ContainerDeployer
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers.target import claim_name, name_lock
from noust.deployers.monorepo import MonorepoDeployer
from noust.deployers.nodejs import NodeJSDeployer
from noust.managers import app_identity
from noust.managers.app_names import require_new_app
from noust.managers.source_manager import SourceManager
from noust.web.api import arrivals
from noust.web.jobs import JobType
from tests.support.teams_support import World, build_world

THEIRS, TWIN, NAME = "crm.acme.example", "crm-acme.example", "crm-acme-example"
DOCUMENT = "services:\n  web:\n    image: nginx:1.27\n    ports: ['8080:80']\n"
OTHER = DOCUMENT.replace("nginx:1.27", "example/other:1")
IMAGE = {
    "image": "ghcr.io/example/app:1",
    "registry_username": "someone",
    "registry_password": "another password",
}


class Queue:
    """The job manager as the routes see it: what is asked for waits, and never runs."""

    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def create_job(self, *, job_type: JobType, metadata: dict[str, Any], **asked: Any) -> Any:
        job = SimpleNamespace(
            id=f"job-{len(self.jobs)}",
            type=job_type,
            metadata=metadata,
            status=SimpleNamespace(value="pending"),
            asked=asked,
            to_dict=lambda: {},
        )
        self.jobs.append(job)
        return job

    def get_active_jobs(self) -> list[Any]:
        return list(self.jobs)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def queue(world: World, monkeypatch: pytest.MonkeyPatch) -> Queue:
    from noust.web.api import app_export, app_promote, apps

    waiting = Queue()
    for module in (apps, app_export, app_promote, arrivals):
        monkeypatch.setattr(module, "get_job_manager", lambda: waiting)
    return waiting


@pytest.fixture
def theirs(world: World, tmp_path: Path) -> App:
    """An application of ``acme`` made of a pasted document, with a registry password."""
    source = recipe_source_dir(NAME, world.store)
    source.mkdir(parents=True)
    (source / "docker-compose.yml").write_text(DOCUMENT)
    SecretStore().write(container_store.registry_secret_name(NAME), "their password")
    target = world.targets["acme"]
    return world.store.create_app(
        App(
            domain=THEIRS,
            app_type="docker-compose",
            source=str(source),
            app_path=str(tmp_path / "opt" / "crm"),
            status="running",
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )


def untouched(store: NoustStore) -> bool:
    document = recipe_source_dir(NAME, store) / "docker-compose.yml"
    password = SecretStore().read(container_store.registry_secret_name(NAME))
    return document.read_text() == DOCUMENT and password == "their password"


def create(world: World, who: str, **body: Any) -> Any:
    return world.client.post("/api/apps", headers=world.as_(who), json=body)


def code(answer: Any) -> tuple[int, str | None]:
    return answer.status_code, (answer.json().get("coded") or {}).get("code")


@contextmanager
def deploying(domain: str) -> Iterator[None]:
    """A first deployment of a domain under way in another thread (the lock is per thread)."""
    taken, release = threading.Event(), threading.Event()

    def hold() -> None:
        with app_lock(name_lock(domain), "first deployment"):
            taken.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    assert taken.wait(30)
    try:
        yield
    finally:
        release.set()
        thread.join(30)


# Over the API -------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["bob", "alice", "admin"])
@pytest.mark.parametrize(
    "asked",
    [
        {"compose_document": OTHER},
        {"app_type": "container", "container": IMAGE},
        {"source": "https://git.example.com/a/b.git"},
        {"recipe": "uptime-kuma"},
    ],
    ids=["document", "container", "repository", "recipe"],
)
def test_an_application_called_like_another_is_refused_with_nothing_written(
    world: World, queue: Queue, theirs: App, who: str, asked: dict[str, Any]
) -> None:
    """To its own team and to who runs the server as well: it would break it just the same."""
    answer = create(world, who, domain=TWIN, **asked)

    assert code(answer) == (409, "names.same_on_server"), answer.text
    assert queue.jobs == []
    assert untouched(world.store)


def test_a_clone_and_an_import_are_refused_too(world: World, queue: Queue, theirs: App) -> None:
    from noust.deployers.app_export import export_app

    blog = "blog.globex.example"
    row = world.store.get_app(blog)
    assert row is not None
    row.source = "https://git.example.com/a/b.git"
    world.store.update_app(row)

    cloned = world.client.post(
        f"/api/apps/{blog}/clone", headers=world.as_("bob"), json={"domain": TWIN}
    )
    imported = world.client.post(
        "/api/apps/import",
        headers=world.as_("admin"),
        json={"document": export_app(blog), "domain": TWIN},
    )

    assert code(cloned) == (409, "names.same_on_server"), cloned.text
    assert code(imported) == (409, "names.same_on_server"), imported.text
    assert queue.jobs == []


@pytest.mark.parametrize("second", [TWIN, THEIRS], ids=["same-name", "same-domain"])
def test_one_that_waits_its_turn_has_the_name_already(
    world: World, queue: Queue, second: str
) -> None:
    """Its document is written when it is asked for and read when it is its turn."""
    assert create(world, "alice", domain=THEIRS, compose_document=DOCUMENT).status_code == 202

    answer = create(world, "bob", domain=second, compose_document=OTHER)

    assert code(answer) == (409, "names.being_deployed"), answer.text
    assert len(queue.jobs) == 1
    kept = recipe_source_dir(NAME, world.store) / "docker-compose.yml"
    assert kept.read_text() == DOCUMENT


def test_one_being_deployed_from_a_terminal_has_it_too(world: World, queue: Queue) -> None:
    with deploying(THEIRS):
        answer = create(world, "bob", domain=TWIN, compose_document=OTHER)

    assert code(answer) == (409, "names.being_deployed"), answer.text
    assert THEIRS not in answer.text
    assert not recipe_source_dir(NAME, world.store).exists()


def test_any_other_name_is_created_as_before(world: World, queue: Queue, theirs: App) -> None:
    for domain in ("crm2-acme.example", "crm.example"):
        assert create(world, "bob", domain=domain, compose_document=OTHER).status_code == 202

    assert [job.metadata["domain"] for job in queue.jobs] == ["crm2-acme.example", "crm.example"]
    assert untouched(world.store)


def test_a_deployment_that_ended_leaves_the_name_free(world: World, queue: Queue) -> None:
    create(world, "bob", domain=TWIN, compose_document=OTHER)
    queue.jobs.clear()

    assert create(world, "bob", domain=TWIN, compose_document=OTHER).status_code == 202


# What is taken ------------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[NoustStore]:
    monkeypatch.setattr(Config, "apps_directory", property(lambda _self: tmp_path / "apps"))
    monkeypatch.setenv("NOUST_DB_PATH", str(tmp_path / "noust.db"))
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    NoustStore._instance = instance
    yield instance
    NoustStore.reset_instance()


def refused(domain: str, store: NoustStore) -> bool:
    try:
        require_new_app(domain, store=store)
    except DomainConflictError as error:
        assert error.coded is not None and error.coded.code == "names.same_on_server"
        assert error.details
        return True
    return False


@pytest.mark.parametrize("domain", ["shop-example.com", "shop.example-com", "SHOP-example.com"])
def test_a_domain_that_gives_the_name_of_another(store: NoustStore, domain: str) -> None:
    store.create_app(App(domain="shop.example.com", app_type="nodejs"))

    assert refused(domain, store)
    assert not refused("shop.example.com", store)
    assert not refused("shops.example.com", store)


def test_the_folder_of_one_with_a_name_from_before(store: NoustStore, tmp_path: Path) -> None:
    folder = tmp_path / "apps" / "old-shop-example-com"
    store.create_app(App(domain="shop.example.com", app_type="nodejs", app_path=str(folder)))

    assert refused("old-shop.example.com", store)


def test_the_unit_of_a_process_of_another(store: NoustStore) -> None:
    app = store.create_app(App(domain="shop.example.com", app_type="monorepo"))
    store.create_service(Service(app_id=app.id, name="shop-example-com-web"))

    assert refused("shop.example.com-web", store)
    assert refused("shop.example.com.web", store)
    assert not refused("shop.example.com.api", store)


# In the deployers ---------------------------------------------------------------------------------

DEPLOYERS = [
    NodeJSDeployer,
    AutoDeployer,
    DockerComposeDeployer,
    ContainerDeployer,
    MonorepoDeployer,
]


def configured(cls: type, store: NoustStore, tmp_path: Path, monkeypatch: Any) -> Any:
    for module in ("auto", "base.state", "docker_compose", "monorepo"):
        monkeypatch.setattr(f"noust.deployers.{module}.get_store", lambda: store, raising=False)
    deployer = cls()
    deployer.configure("shop-example.com", "https://example.com/shop.git", app_path=tmp_path / "a")
    return deployer


@pytest.mark.parametrize("cls", DEPLOYERS)
@pytest.mark.parametrize("when", ["recorded", "being-deployed"])
def test_no_deployer_touches_anything_under_a_name_that_is_taken(
    store: NoustStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cls: type, when: str
) -> None:
    fetched: list[object] = []
    monkeypatch.setattr(SourceManager, "fetch", lambda *a, **k: fetched.append(a))
    monkeypatch.setattr(SourceManager, "sync_cache", lambda *a, **k: fetched.append(a))
    secrets = SecretStore(root=store.db_path.parent / "secrets")
    secrets.write(container_store.registry_secret_name("shop-example-com"), "the other's")
    deployer = configured(cls, store, tmp_path, monkeypatch)

    if when == "recorded":
        store.create_app(App(domain="shop.example.com", app_type="docker-compose"))
        with pytest.raises(DomainConflictError):
            deployer.deploy()
    else:
        with deploying("shop.example.com"), pytest.raises(AppBusyError) as busy:
            deployer.deploy()
        assert "shop.example.com" not in str(busy.value)

    assert store.get_app("shop-example.com") is None
    assert fetched == []
    assert not (tmp_path / "a").exists()
    assert secrets.read(container_store.registry_secret_name("shop-example-com")) == "the other's"


def test_an_application_that_exists_claims_nothing(store: NoustStore) -> None:
    store.create_app(App(domain="shop.example.com", app_type="nodejs"))

    with deploying("shop.example.com"), claim_name("shop.example.com", store=store):
        pass


def test_a_recipe_makes_no_database_for_it(
    store: NoustStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from noust.core.logger import Logger
    from noust.recipes import deploy as recipes

    store.create_app(App(domain="shop.example.com", app_type="docker-compose"))
    made: list[object] = []
    monkeypatch.setattr(recipes, "provision_database", lambda *a, **k: made.append(a))
    monkeypatch.setattr(recipes, "_provision_requirements", lambda *a, **k: made.append(a))
    monkeypatch.setattr(recipes, "require_available", lambda _recipe: None)

    with pytest.raises(DomainConflictError):
        recipes.plan_recipe(
            "uptime-kuma",
            "shop-example.com",
            port=3001,
            ssl=False,
            env_overrides={},
            logger=Logger(),
            store=store,
        )

    assert made == []


def test_only_one_place_judges_the_name_of_a_new_application() -> None:
    """The name alone says nothing of who has it: every way in asks the function that looks."""
    source = Path(noust.__file__).parent
    asking = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "validate_new_app"
    }

    assert asking == {"managers/app_names.py"}


# The account --------------------------------------------------------------------------------------

LONG = "a-long-name-for-a-shop-example-com"


def test_an_account_another_application_runs_as_is_never_given_again(store: NoustStore) -> None:
    """Six characters of a hash can be looked for: the second one gets others."""
    wanted = app_identity.account_name(LONG)
    first = store.create_app(App(domain="first.example.com", app_type="nodejs"))
    store.set_app_identity(first.domain, wanted)

    given = app_identity.free_account_name(LONG, domain="second.example.com", store=store)

    assert given != wanted
    assert given.startswith("noust-app-a-long-name-")
    assert len(given) <= app_identity.MAX_ACCOUNT_LENGTH


def test_the_one_after_that_gets_a_third(store: NoustStore) -> None:
    given = []
    for number in range(4):
        app = store.create_app(App(domain=f"n{number}.example.com", app_type="nodejs"))
        account = app_identity.free_account_name(LONG, domain=app.domain, store=store)
        store.set_app_identity(app.domain, account)
        given.append(account)

    assert len(set(given)) == 4


def test_an_application_keeps_its_own(store: NoustStore) -> None:
    app = store.create_app(App(domain="first.example.com", app_type="nodejs"))
    store.set_app_identity(app.domain, app_identity.account_name(LONG))

    assert app_identity.free_account_name(
        LONG, domain=app.domain, store=store
    ) == app_identity.account_name(LONG)


def test_a_new_application_is_recorded_under_the_free_one(
    store: NoustStore, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> None:
    monkeypatch.setattr(app_identity, "running_as_root", lambda: True)
    wanted = app_identity.account_name(LONG)
    store.create_app(App(domain="first.example.com", app_type="nodejs"))
    store.set_app_identity("first.example.com", wanted)
    store.create_app(App(domain="second.example.com", app_type="nodejs"))

    account = app_identity.adopt_new_app(
        "second.example.com",
        app_name=LONG,
        app_type="nodejs",
        is_static=False,
        runner=runner,
        store=store,
        new=True,
    )

    row = store.get_app("second.example.com")
    assert row is not None and row.identity == account != wanted
    assert not any(wanted in call for call in runner.calls)
