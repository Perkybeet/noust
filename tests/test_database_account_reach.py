# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whose database account an application may be given: who hands it on reads the secrets of what it opens.

An account is named, recorded beside a database or derived from the application's name. Each way is
asked for by a team's person, by somebody of two teams, by who runs a server with one team, by the
server's administrator and by the same people through a central.
"""

from __future__ import annotations

import ast
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.exceptions import DatabaseUserError
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.store import App
from noust.deployers.helpers.databases import _owner_secret, _password_secret
from noust.managers.database import service as service_module
from noust.managers.database.link_accounts import SecretReach
from noust.managers.database.records import DatabaseLink, DatabaseRecords
from noust.managers.database.service import DatabaseService
from noust.web.api.databases import jobs, links
from noust.web.api.databases.common import JobAcceptedResponse
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world, make_app, make_person, unowned_token

# ruff: noqa: F811

SHOP, BLOG = "shop.acme.example", "blog.globex.example"
PG = "postgresql"
REFUSED = "scope.database_account"


class Engine:
    """The part of an engine a link asks, with the accounts it has."""

    ENGINE_NAME = PG
    DISPLAY_NAME = "PostgreSQL"
    DEFAULT_PORT = 5432
    instance = None

    def __init__(self) -> None:
        self.users: set[str] = {"shop_user", "blog_user", "reporting"}
        self.asked: list[str] = []
        self.created: list[tuple[str, str | None]] = []

    def validate_database_name(self, name: str) -> str:
        return name

    validate_user_name = validate_database_name

    def database_exists(self, _name: str) -> bool:
        return True

    def is_internal_user(self, _name: str) -> bool:
        return False

    def server_port(self) -> int:
        return 5432

    def user_exists(self, name: str) -> bool:
        self.asked.append(name)
        return name in self.users

    def create_user(self, name: str, **_: Any) -> tuple[Any, str]:
        self.users.add(name)
        return SimpleNamespace(), f"secret-of-{name}"

    def apply_profile(self, *_: Any, **__: Any) -> None:
        return None

    def create_database(self, name: str, owner: str | None = None, **_: Any) -> Any:
        self.created.append((name, owner))
        raise DatabaseUserError("the engine was asked")


class Desk:
    """The databases of a server, what a link wrote and the jobs it was asked for."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.written: dict[str, dict[str, str]] = {}
        self.refused: list[Exception] = []


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    world = build_world(tmp_path, monkeypatch)
    world.people["carol"] = make_person(
        world.teams, "carol", "viewer", team="acme", team_role="admin"
    )
    world.teams.add_member("globex", "carol", "viewer")
    world.people["greta"] = make_person(
        world.teams, "greta", "viewer", team="acme", team_role="admin"
    )
    world.teams.add_member("globex", "greta", "admin")
    return world


@pytest.fixture
def desk(world: World, monkeypatch: pytest.MonkeyPatch) -> Desk:
    return lay_out(world, monkeypatch)


def lay_out(world: World, monkeypatch: pytest.MonkeyPatch) -> Desk:
    """Give each application an account of its own, and the server one nobody recorded a use of."""
    desk = Desk(Engine())
    secrets = DatabaseService().secrets
    for name in ("shop_user", "blog_user", "reporting"):
        secrets.write(_password_secret(PG, name), f"secret-of-{name}")
    records = DatabaseRecords(world.store)
    for domain, database, user in ((SHOP, "shop_db", "shop_user"), (BLOG, "blog_db", "blog_user")):
        app = world.store.get_app(domain)
        row = world.store.get_database(database, PG)
        if app is None or row is None:
            continue
        secrets.write(_owner_secret(PG, user), domain)
        row.username = user
        world.store.update_database(row)
        records.save_link(
            DatabaseLink(app_id=app.id or 0, engine=PG, db_name=database, username=user)
        )

    monkeypatch.setattr(DatabaseService, "running", lambda self, _engine: desk.engine)
    monkeypatch.setattr(DatabaseService, "_current_env", lambda self, _app: {})

    def change(app: App, edit: Any, **_: Any) -> Any:
        desk.written[app.domain] = edit({})
        return SimpleNamespace(restarted=False)

    monkeypatch.setattr(service_module, "change_app_env", change)

    def queue(_session: Any, **job: Any) -> JobAcceptedResponse:
        # A worker's thread, where nothing of the request is left.
        def work() -> None:
            try:
                job["func"](**job["kwargs"])
            except Exception as exc:
                desk.refused.append(exc)

        worker = threading.Thread(target=work)
        worker.start()
        worker.join()
        return JobAcceptedResponse(job_id="j", status="pending", message="queued")

    monkeypatch.setattr(links, "queue", queue)
    return desk


def link(world: World, who: dict[str, str], **body: Any) -> Any:
    """Ask for shop's database to be linked to shop."""
    return world.client.post(
        f"/api/apps/{SHOP}/databases/link",
        headers=who,
        json={"engine": PG, "database": "shop_db", "restart": False, **body},
    )


class TestAnAccountIsNamed:
    @pytest.mark.parametrize("who", ["alice", "carol"])
    def test_one_that_opens_what_the_caller_does_not_read_is_refused(self, world, desk, who):
        answer = link(world, world.as_(who), username="blog_user")

        assert answer.status_code == 403, answer.text
        assert answer.json()["coded"]["code"] == REFUSED
        assert desk.written == {}

    def test_the_refusal_is_the_same_for_an_account_that_is_not_there(self, world, desk):
        said = {
            name: link(world, world.as_("alice"), username=name).text.replace(name, "X")
            for name in ("blog_user", "reporting", "nobody_at_all")
        }

        assert len(set(said.values())) == 1, said
        assert desk.engine.asked == [], "the engine is asked nothing about an account refused"

    @pytest.mark.parametrize("who", ["alice", "carol", "greta", "admin"])
    def test_the_database_s_own_is_given(self, world, desk, who):
        answer = link(world, world.as_(who), username="shop_user")

        assert answer.status_code == 202, answer.text
        assert "secret-of-shop_user" in desk.written[SHOP]["DATABASE_URL"], desk.refused

    def test_who_reads_both_secrets_gives_one_to_the_other(self, world, desk):
        assert link(world, world.as_("greta"), username="blog_user").status_code == 202
        assert "secret-of-blog_user" in desk.written[SHOP]["DATABASE_URL"], desk.refused

    def test_two_applications_of_a_team_share_an_account(self, world, desk, tmp_path):
        make_app(world.store, "till.acme.example", world.targets["acme"], tmp_path)

        answer = world.client.post(
            "/api/apps/till.acme.example/databases/link",
            headers=world.as_("alice"),
            json={"engine": PG, "database": "till_db", "username": "shop_user", "restart": False},
        )

        assert answer.status_code == 202, answer.text
        assert "secret-of-shop_user" in desk.written["till.acme.example"]["DATABASE_URL"]

    @pytest.mark.parametrize("name", ["blog_user", "reporting"])
    def test_a_token_nobody_owns_gives_any_when_it_reads_secrets(self, world, desk, name):
        held = ["apps.read", "apps.manage", "databases.write", "databases.manage"]

        refused = link(world, unowned_token(*held), username=name)
        assert refused.status_code == 403
        assert refused.json()["coded"]["code"] == REFUSED
        assert desk.written == {}
        answer = link(world, unowned_token(*held, "secrets.reveal"), username=name)
        assert answer.status_code == 202, answer.text

    @pytest.mark.parametrize("name", ["blog_user", "reporting"])
    def test_the_administrator_and_the_master_token_give_any(self, world, desk, name):
        for who in (world.as_("admin"), world.master):
            desk.written.clear()
            assert link(world, who, username=name).status_code == 202
            assert f"secret-of-{name}" in desk.written[SHOP]["DATABASE_URL"], desk.refused


class TestNoAccountIsNamed:
    def test_the_database_s_own_is_given(self, world, desk):
        assert link(world, world.as_("alice")).status_code == 202
        assert "secret-of-shop_user" in desk.written[SHOP]["DATABASE_URL"], desk.refused

    def test_one_recorded_there_that_opens_another_team_s_is_left_for_a_new_one(self, world, desk):
        row = world.store.get_database("shop_db", PG)
        row.username = "blog_user"
        world.store.update_database(row)

        assert link(world, world.as_("alice")).status_code == 202
        assert desk.refused == []
        assert "secret-of-shop_acme_example_user" in desk.written[SHOP]["DATABASE_URL"]

    def test_two_domains_that_come_to_one_account_do_not_share_it(self, world, desk, tmp_path):
        """blog.globex.example and blog-globex.example both come to blog_globex_example_user."""
        theirs = "blog_globex_example_user"
        desk.engine.users.add(theirs)
        secrets = DatabaseService().secrets
        secrets.write(_password_secret(PG, theirs), "secret-of-theirs")
        secrets.write(_owner_secret(PG, theirs), BLOG)
        make_app(world.store, "blog-globex.example", world.targets["acme"], tmp_path)

        world.client.post(
            "/api/apps/blog-globex.example/databases/link",
            headers=world.as_("alice"),
            json={"engine": PG, "database": "blog-globex_db", "restart": False},
        )

        assert desk.written == {}
        assert [type(error) for error in desk.refused] == [NoustPermissionError]


class TestADatabaseIsCreatedWithAnOwner:
    @pytest.mark.parametrize("owner", ["blog_user", "reporting", "nobody_at_all"])
    def test_an_owner_the_caller_may_not_give_is_refused(self, world, desk, owner):
        answer = world.client.post(
            "/api/databases/databases",
            headers=world.as_("alice"),
            json={"engine": PG, "name": "new_db", "owner": owner, "team": "acme"},
        )

        assert answer.status_code == 403, answer.text
        assert answer.json()["coded"]["code"] == REFUSED
        assert desk.engine.created == []

    @pytest.mark.parametrize(("who", "owner"), [("alice", "shop_user"), ("admin", "blog_user")])
    def test_one_they_may_give_owns_it(self, world, desk, who, owner):
        world.client.post(
            "/api/databases/databases",
            headers=world.as_(who),
            json={"engine": PG, "name": "new_db", "owner": owner, "team": "acme"},
        )

        assert desk.engine.created == [("new_db", owner)]


class TestTheJobAsksAgain:
    def test_a_job_refuses_what_its_caller_may_not_give(self, world, desk):
        nothing = SecretReach(False, lambda _target: False)

        with pytest.raises(NoustPermissionError):
            jobs.link_job(SHOP, PG, "shop_db", username="blog_user", restart=False, reach=nothing)

        assert desk.written == {}

    @pytest.mark.parametrize("job", [jobs.link_job, jobs.provision_job])
    def test_a_job_that_does_not_say_who_asked_does_not_start(self, job):
        with pytest.raises(TypeError, match="reach"):
            job(SHOP, PG, "shop_db")

    def test_the_command_line_gives_any(self, world, desk):
        DatabaseService().link(SHOP, PG, "shop_db", username="blog_user", restart=False)

        assert "secret-of-blog_user" in desk.written[SHOP]["DATABASE_URL"]


class TestAServerWithOneTeam:
    def test_who_runs_the_team_shares_accounts_between_its_applications(
        self, tmp_path, monkeypatch, runner
    ):
        world = build_world(tmp_path, monkeypatch, teams=())
        for domain in (SHOP, BLOG):
            make_app(world.store, domain, world.teams.default_target(), tmp_path)
        eva = make_person(world.teams, "eva", "viewer", team="default", team_role="admin")
        desk = lay_out(world, monkeypatch)

        for name in ("shop_user", "blog_user"):
            assert link(world, eva.headers, username=name).status_code == 202
            assert f"secret-of-{name}" in desk.written[SHOP]["DATABASE_URL"], desk.refused


class TestThroughACentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    @staticmethod
    def ask(bridge: Bridge, who: str, username: str) -> tuple[bool, Any]:
        return bridge(
            who,
            "POST",
            f"/api/apps/{SHOP}/databases/link",
            json={"engine": PG, "database": "shop_db", "username": username, "restart": False},
        )

    def test_a_team_s_person_gives_what_the_team_s_server_has_and_not_the_server_s(
        self, desk, bridge
    ):
        for name, status in (("shop_user", 202), ("blog_user", 202), ("reporting", 403)):
            reached, answer = self.ask(bridge, "alice", name)
            assert (reached, answer.status_code) == (True, status), answer.text

    def test_the_administrator_gives_any(self, desk, bridge):
        assert self.ask(bridge, "admin", "reporting")[1].status_code == 202

    @pytest.mark.parametrize("version", ["4.3.0", "4.2.1"])
    def test_a_server_from_before_is_still_asked(self, desk, bridge, version):
        """The call is the team's: a central does not hold it for a server it has to update."""
        bridge.runs(version, "acme-1")

        reached, answer = self.ask(bridge, "alice", "shop_user")

        assert (reached, answer.status_code) == (True, 202), answer.text


#: The functions that read a password out of the secret store, and why each may.
PASSWORD_READERS = {
    "service.DatabaseService._link_views": "masked before it is shown",
    "service.DatabaseService.access": "says whether Noust keeps it, never what it is",
    "service.DatabaseService.link_variables": "a link's own account, already written there",
    "service.DatabaseService.reveal_password": "the server's route, with secrets.reveal",
    "service.DatabaseService.reveal_url": "a link's own, with secrets.reveal on the application",
    "service.DatabaseService.rotate_password": "kept to put it back",
    "link_accounts.LinkAccounts.choose": "asks SecretReach first",
    "link_accounts.LinkAccounts.password_for": "an account of the database asked about from",
    "moves.DatabaseMover._accounts": "the server's route: a move between engines",
}


def password_readers() -> set[str]:
    """The functions under ``managers/database`` that read a kept password, but for the reader itself."""
    root = Path(service_module.__file__).parent
    found: set[str] = set()
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for group in [tree, *(node for node in tree.body if isinstance(node, ast.ClassDef))]:
            for function in group.body:
                if not isinstance(function, ast.FunctionDef):
                    continue
                for call in ast.walk(function):
                    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                        continue
                    reads = call.func.attr == "_password" or (
                        call.func.attr == "read" and "_password_secret" in ast.dump(call)
                    )
                    if reads:
                        owner = f"{group.name}." if isinstance(group, ast.ClassDef) else ""
                        found.add(f"{path.stem}.{owner}{function.name}")
    return found - {"service.DatabaseService._password", "moves.DatabaseMover._known_password"}


def test_every_reader_of_a_kept_password_is_one_that_was_judged():
    """A new one hands a secret to somebody: say here why it may, or ask SecretReach."""
    assert password_readers() == set(PASSWORD_READERS)
