# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A preview is its application's team's: the name it answers on, where it lives and the database it drops.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.exceptions import DomainConflictError, NoustError
from noust.core.permission_catalog import Permission
from noust.core.preview_store import PreviewOrigin, PreviewStore
from noust.core.secrets import SecretStore
from noust.core.store import App, Database, NoustStore
from noust.core.teams import Scope, TeamStore, bind
from noust.core.teams.ownership import bound_target
from noust.deployers.helpers import databases as provisioned
from noust.managers import preview_databases, previews
from noust.managers.app_names import require_name_for, team_of
from noust.managers.database import service as service_module
from noust.managers.database.service import DatabaseService
from noust.web import jobs as jobs_module
from tests.support.database_service import FakeEngine
from tests.support.previews import (  # noqa: F401
    BASE,
    PARENT,
    FakeContext,
    child_domain,
    clock,
    deployed_child,
    enable,
    event,
    jobs,
    posted,
    store,
    stored_preview,
    timer,
)

# ruff: noqa: F811

THEIRS = "globex.example.net"


@pytest.fixture
def person(store: NoustStore) -> Scope:
    """Puts the application in a team, another's on THEIRS, and is somebody of the first."""
    teams = TeamStore(store)
    for slug in ("acme", "globex"):
        teams.create_team(slug.title(), slug=slug)
    teams.move_app_to(Scope.everything(), PARENT, team="acme")
    other = teams.resolve_target(Scope.everything(), team="globex")
    store.create_app(
        App(domain=THEIRS, project_id=other.project_id, environment_id=other.environment_id)
    )
    team = teams.resolve_target(Scope.everything(), team="acme").team_id
    return Scope(team_roles={team: "admin"}, account_id=7)


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The deployments asked for, each with the project it was to go in."""
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(previews, "run_preview_hooks", lambda *_a: [])

    def job(**given: Any) -> dict[str, Any]:
        # What the store's registrar asks before the application gets its row.
        require_name_for(given["domain"], team_of(PARENT), Permission.APPS_MANAGE)
        asked.append({**given, "in": bound_target()})
        return {}

    monkeypatch.setattr(jobs_module, "deploy_app_job", job)
    return asked


class TestTheNameItAnswersOn:
    @pytest.mark.parametrize("base", [THEIRS, f"previews.{THEIRS}"])
    def test_another_team_s_is_refused_when_it_is_saved(self, store, person, base):
        with bind(person), pytest.raises(DomainConflictError) as refused:
            previews.enable_previews(PARENT, base)

        assert refused.value.coded.code == "names.unavailable"
        assert store.get_preview_settings(PARENT) is None

    def test_a_free_one_and_its_own_are_saved(self, store, person):
        with bind(person):
            assert previews.enable_previews(PARENT, BASE).base_domain == BASE
            assert previews.enable_previews(PARENT, PARENT).base_domain == PARENT

    def test_one_saved_before_does_not_stop_the_other_settings(self, store, person):
        saved = previews.enable_previews(PARENT, THEIRS)
        with bind(person):
            changed = previews.enable_previews(PARENT, THEIRS, max_previews=5)

        assert (saved.base_domain, changed.max_previews) == (THEIRS, 5)

    def test_one_an_administrator_gave_takes_the_pull_requests(self, store, person, jobs, built):
        """Whoever runs the server may put a team's previews under another's name."""
        previews.enable_previews(PARENT, THEIRS)
        previews.handle_pull_request(event())
        previews.preview_deploy_job(PARENT, 7, job_context=FakeContext())

        parent = store.get_app(PARENT)
        assert built[0]["domain"] == f"pr-7-shop-example-com.{THEIRS}"
        assert built[0]["in"] == (parent.project_id, parent.environment_id)
        assert store.get_preview(PARENT, 7).status == "ready"

    def test_one_that_exists_there_goes_on_updating(self, store, person, jobs, monkeypatch):
        previews.enable_previews(PARENT, THEIRS)
        previews.handle_pull_request(event())
        record = store.get_preview(PARENT, 7)
        store.create_app(App(domain=record.domain, app_type="nodejs", app_path="/x"))
        store.set_preview_parent(record.domain, PARENT)
        updated: list[str] = []
        monkeypatch.setattr(previews, "_sync_from_parent", lambda *_a: None)
        monkeypatch.setattr(previews, "_update", lambda domain, *_a: updated.append(domain) or {})

        previews.preview_deploy_job(PARENT, 7, job_context=FakeContext())

        assert updated == [record.domain]

    def test_it_lives_where_its_application_does(self, store, person, jobs, built):
        enable(store)
        previews.handle_pull_request(event())
        previews.preview_deploy_job(PARENT, 7, job_context=FakeContext())

        parent = store.get_app(PARENT)
        assert built[0]["in"] == (parent.project_id, parent.environment_id)


class TestTheDatabaseItDrops:
    @pytest.fixture
    def dropped(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        gone: list[str] = []
        fake = SimpleNamespace(
            drop=lambda engine, name, **_: gone.append(f"{engine}/{name}"),
        )
        monkeypatch.setattr(service_module, "DatabaseService", lambda: fake)
        monkeypatch.setattr(previews, "_delete", lambda *_a: ())
        return gone

    @pytest.fixture
    def made(self, store: NoustStore) -> Callable[..., None]:
        def make(name: str, engine: str, domain: str) -> None:
            user = f"user_of_{name}"
            store.create_database(Database(name=name, engine=engine, username=user))
            SecretStore().write(provisioned._owner_secret(engine, user), domain)

        return make

    def deploy(self, store: NoustStore, monkeypatch: pytest.MonkeyPatch, outcome: Any) -> None:
        """Deploy a preview with a database of its own, whose creation ends as ``outcome`` says."""
        wish = SimpleNamespace(
            engine="postgresql",
            name="shop_pr7",
            env_var="DATABASE_URL",
            extra_vars=False,
            source="shop",
            instance="pg16",
        )
        monkeypatch.setattr(preview_databases.preview_env, "database_wish", lambda *_a: wish)
        settings = previews.enable_previews(PARENT, BASE, data_mode="empty")

        def job(**given: Any) -> dict[str, Any]:
            if isinstance(outcome, NoustError):
                raise outcome
            given["database"]["on_made"](outcome)
            raise NoustError("the build failed")

        monkeypatch.setattr(jobs_module, "deploy_app_job", job)
        with pytest.raises(NoustError):
            previews._deploy(store.get_app(PARENT), stored_preview(store), FakeContext(), settings)

    def test_one_that_was_refused_is_not_dropped_with_it(self, store, monkeypatch, dropped, made):
        made("shop_pr7", "postgresql", THEIRS)
        self.deploy(store, monkeypatch, NoustError("the name is somebody else's"))

        assert PreviewStore(store).origin(child_domain()).databases == ()
        previews.remove_preview(child_domain())
        assert dropped == []

    def test_one_that_was_made_is_even_when_the_build_fails(
        self, store, monkeypatch, dropped, made
    ):
        """On the instance it was made on, not the one of that name on the host's engine."""
        made("shop_pr7", "postgresql", THEIRS)
        made("shop_pr7", "postgresql@pg16", child_domain())
        self.deploy(
            store,
            monkeypatch,
            SimpleNamespace(engine="postgresql@pg16", database="shop_pr7", created_database=True),
        )

        assert previews.remove_preview(child_domain()) == ()
        assert dropped == ["postgresql@pg16/shop_pr7"]

    def test_the_record_of_an_older_version_drops_only_what_was_made_for_it(
        self, store, dropped, made
    ):
        stored_preview(store)
        made("shop_pr7", "postgresql", THEIRS)
        made("extra_pr7", "postgresql@pg16", child_domain())
        PreviewStore(store).save_origin(
            PreviewOrigin(child_domain(), databases=("postgresql/shop_pr7", "postgresql/extra_pr7"))
        )

        warnings = previews.remove_preview(child_domain())

        assert dropped == ["postgresql@pg16/extra_pr7"]
        assert len(warnings) == 1 and "postgresql/shop_pr7" in warnings[0]
        assert THEIRS not in warnings[0]


def test_the_deploy_job_says_what_it_made_before_it_builds(monkeypatch, store, tmp_path):
    """A build that fails afterwards leaves the database recorded."""
    made = SimpleNamespace(
        engine="postgresql",
        database="shop_pr7",
        created_database=True,
        values={},
        configure_options=lambda marks: {},
    )
    fake = SimpleNamespace(
        prepare_for_new_app=lambda *_a, **_k: made, keep_after_failed_deploy=lambda *_a: None
    )
    monkeypatch.setattr(service_module, "DatabaseService", lambda **_: fake)
    order: list[str] = []

    class Deployer:
        def configure(self, **_: Any) -> None:
            order.append("configure")

        def deploy(self) -> bool:
            return False

    monkeypatch.setattr("noust.deployers.get_deployer", lambda *_a, **_k: Deployer())
    context = SimpleNamespace(
        job_id="x",
        set_metadata=lambda *_a: None,
        update=lambda *_a: None,
        log=lambda *_a: None,
        add_secret_env=lambda _values: None,
    )

    with pytest.raises(NoustError):
        jobs_module.deploy_app_job(
            "new.example.com",
            str(Path(tmp_path)),
            "nodejs",
            database={"engine": "postgresql", "on_made": lambda it: order.append(it.database)},
            job_context=context,
        )

    assert order == ["shop_pr7", "configure"]


NAME = "shop_pr7"


class TestTheDatabaseOfAnEarlierAttempt:
    """A preview whose first deployment failed, or that was removed, is made again with its own."""

    @pytest.fixture
    def server(
        self,
        store: NoustStore,
        person: Scope,
        jobs: list[dict[str, Any]],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> SimpleNamespace:
        """An application of a team whose previews get a database, with the deployment's real making of it."""
        state: dict[str, Any] = {
            "dbs": {}, "users": {}, "calls": [], "profiles": {}, "dumps": 0, "fail_load": False,
        }  # fmt: skip
        engine = FakeEngine(state, tmp_path / "dumps")
        monkeypatch.setattr(DatabaseService, "running", lambda *_a, **_k: engine)
        monkeypatch.setattr(DatabaseService, "manager", lambda *_a, **_k: engine)
        monkeypatch.setattr(
            service_module,
            "resolve_choice",
            lambda *_a, **_k: SimpleNamespace(action="use", engine="postgresql"),
        )
        wish = SimpleNamespace(
            engine="postgresql",
            name=NAME,
            env_var="DATABASE_URL",
            extra_vars=False,
            source="shop",
            instance=None,
        )
        monkeypatch.setattr(preview_databases.preview_env, "database_wish", lambda *_a: wish)
        monkeypatch.setattr(previews, "run_preview_hooks", lambda *_a: [])
        monkeypatch.setattr(previews, "_delete", lambda *_a: ())
        previews.enable_previews(PARENT, BASE, data_mode="empty")

        def job(**given: Any) -> dict[str, Any]:
            database = given["database"]
            made = DatabaseService().prepare_for_new_app(
                given["domain"], database["engine"], name=database["name"]
            )
            database["on_made"](made)
            return {}

        monkeypatch.setattr(jobs_module, "deploy_app_job", job)
        return SimpleNamespace(state=state, engine=engine, store=store)

    def build(self) -> None:
        previews.handle_pull_request(event())
        previews.preview_deploy_job(PARENT, 7, job_context=FakeContext())

    def as_before(self, server: SimpleNamespace) -> None:
        """A first deployment that failed on 4.4.1: in the default team, with nothing that says so."""
        DatabaseService().prepare_for_new_app(child_domain(), "postgresql", name=NAME)
        for note in SecretStore().root.rglob("*.team"):
            note.unlink()
        PreviewStore(server.store).save_origin(
            PreviewOrigin(child_domain(), databases=(f"postgresql/{NAME}",))
        )

    def assert_it_is_the_parent_s(self, store: NoustStore) -> None:
        parent, row = store.get_app(PARENT), store.get_database(NAME, "postgresql")
        assert (row.project_id, row.environment_id) == (parent.project_id, parent.environment_id)
        assert store.get_preview(PARENT, 7).status == "ready"
        assert PreviewStore(store).origin(child_domain()).databases == (f"postgresql/{NAME}",)

    def test_one_made_in_the_default_team_is_its_application_s(self, server, store):
        self.as_before(server)
        password = dict(server.state["users"])

        self.build()

        self.assert_it_is_the_parent_s(store)
        assert server.state["users"] == password

    def test_so_is_one_made_before_its_application_moved(self, server, store):
        self.build()
        TeamStore(store).move_app_to(Scope.everything(), PARENT, team="globex")

        self.build()

        self.assert_it_is_the_parent_s(store)

    def test_one_removed_and_opened_again_gets_another(self, server, store):
        self.as_before(server)
        stored_preview(store)
        previews.remove_preview(child_domain())
        assert server.state["dbs"] == {} and server.state["users"]

        self.build()

        self.assert_it_is_the_parent_s(store)

    def test_one_that_fails_halfway_goes_with_the_preview(self, server, store, monkeypatch):
        def refused(*_a: Any, **_k: Any) -> None:
            raise NoustError("the engine refused the grant")

        monkeypatch.setattr(server.engine, "grant_privileges", refused)
        monkeypatch.setattr(server.engine, "apply_profile", refused)

        with pytest.raises(NoustError):
            self.build()

        assert list(server.state["dbs"]) == [NAME]
        assert previews.remove_preview(child_domain()) == ()
        assert server.state["dbs"] == {}

    @pytest.mark.parametrize("listed", [True, False])
    def test_one_made_for_another_application_is_neither_moved_nor_dropped(
        self, server, store, listed
    ):
        DatabaseService().prepare_for_new_app("gone.example.net", "postgresql", name=NAME)
        before = store.get_database(NAME, "postgresql")
        if listed:
            PreviewStore(store).save_origin(
                PreviewOrigin(child_domain(), databases=(f"postgresql/{NAME}",))
            )

        with pytest.raises(NoustError):
            self.build()
        previews.remove_preview(child_domain())

        assert store.get_database(NAME, "postgresql") == before
        assert list(server.state["dbs"]) == [NAME]

    def test_a_push_is_not_somebody_who_gives_what_another_team_left(self, server, store):
        """The webhook acts as the instance, and nobody asked it for another team's account."""
        with previews._where_it_is(store.get_app(THEIRS)):
            made = DatabaseService().prepare_for_new_app(child_domain(), "postgresql", name="old")
        # The one who left it still has a database it opens.
        assert made.created_database

        with pytest.raises(NoustError):
            self.build()

        assert NAME not in server.state["dbs"]
