# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A change that is root on the server waits for a second person whichever route asks for it.

Two things say so and have to agree. The guard reads the call before it runs, from a table of routes:
it is what the API publishes, and what a central asks its own people by. The code that decides that a
call is root on the server (a local source, a path bound into a container, a statement that writes)
asks again at the one place every route goes through, so a route nobody wrote in the table, or a body
read another way, is held all the same. The last tests walk the handlers: the next one that decides
without asking, or that is not in the table, fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import noust.web.api as api_package
from noust.core.accounts import approvals as rules
from noust.core.store import App, NoustStore
from noust.web.auth import (
    CSRF_HEADER_NAME,
    FLEET_ACTOR_HEADER,
    FLEET_ACTOR_ROLE_HEADER,
    FLEET_ELEVATED_HEADER,
)
from noust.web.server import get_token_manager
from tests.support.web_auth import iter_routes
from tests.support.web_oidc import (  # noqa: F401 - fixtures
    PASSWORD,
    app,
    browser,
    cheap_hashes,
    idp,
    make_account,
    store,
)

pytest.importorskip("cryptography")

DOMAIN = "shop.example.com"
NEW = "new.example.com"


class Reached(Exception):
    """The call got to the code that makes the change."""


class Case:
    """One way to ask for a change that is root on the server, and where it would be made."""

    def __init__(self, method: str, path: str, body: dict[str, Any], *stops: str) -> None:
        self.method = method
        self.path = path
        self.body = body
        self.stops = stops


def _document(**more: Any) -> dict[str, Any]:
    return {
        "format": "noust-app",
        "version": 1,
        "app": {
            "domain": DOMAIN,
            "app_type": "nodejs",
            "source": "https://git.example.com/shop.git",
        },
        **more,
    }


SQL = {"engine": "postgresql", "database": "shop_db", "query": "DELETE FROM orders"}
QUERY = "/api/databases/query"
EXPLAIN = "/api/databases/query/explain"
CONSOLE = "noust.web.api.databases.query.console"
IMPORT = "noust.web.api.app_export.PortClaims"
CRON = {"name": "nightly", "schedule": "daily", "command": "/usr/bin/true", "user": "root"}

CASES: dict[str, Case] = {
    "a statement that writes": Case("POST", QUERY, {**SQL, "mode": "write"}, CONSOLE),
    **{
        f"explain, analyze {value!r}": Case("POST", EXPLAIN, {**SQL, "analyze": value}, CONSOLE)
        for value in (True, 1, 1.0, "true", "yes", "on", "T", "1")
    },
    "a deployment from a directory": Case(
        "POST",
        "/api/apps",
        {"domain": NEW, "source": "{directory}", "app_type": "nodejs"},
        "noust.web.api.apps.get_job_manager",
    ),
    "a change of source to a directory": Case(
        "PUT",
        f"/api/apps/{DOMAIN}/source",
        {"source": "{directory}"},
        "noust.deployers.source_change.change_source",
    ),
    "a change of source to a padded directory": Case(
        "PUT",
        f"/api/apps/{DOMAIN}/source",
        {"source": "  {directory}"},
        "noust.deployers.source_change.change_source",
    ),
    "a clone from a directory": Case(
        "POST",
        f"/api/apps/{DOMAIN}/clone",
        {"domain": NEW, "source": "{directory}"},
        "noust.web.api.app_promote.plan_clone",
    ),
    "an import from a directory": Case(
        "POST",
        "/api/apps/import",
        {"document": _document(), "domain": NEW, "source": "{directory}"},
        IMPORT,
    ),
    "an import whose document names a directory": Case(
        "POST",
        "/api/apps/import",
        {
            "document": _document(
                app={"domain": DOMAIN, "app_type": "nodejs", "source": "{directory}"}
            ),
            "domain": NEW,
        },
        IMPORT,
    ),
    "an import with a cron job": Case(
        "POST", "/api/apps/import", {"document": _document(cron=[CRON]), "domain": NEW}, IMPORT
    ),
    "an import that binds a path": Case(
        "POST",
        "/api/apps/import",
        {
            "document": _document(
                app={
                    "domain": DOMAIN,
                    "app_type": "container",
                    "source": "https://git.example.com/shop.git",
                },
                mounts=[{"kind": "path", "source": "/etc", "target": "/host"}],
            ),
            "domain": NEW,
        },
        IMPORT,
    ),
    "the workspaces of a directory": Case(
        "POST",
        "/api/workspaces/deploy",
        {"source": "{directory}", "apps": [{"workspace": "web", "domain": NEW}]},
        "noust.web.api.workspaces.inspect_workspaces",
    ),
    "a path bound into a container": Case(
        "PUT",
        f"/api/apps/{DOMAIN}/mounts",
        {"kind": "path", "source": "/etc", "target": "/host", "read_only": False},
        "noust.managers.app_mounts.MountManager.put_path",
    ),
    "adopting a stack and what it gives": Case(
        "POST",
        "/api/apps/adopt",
        {"domain": NEW, "path": "/srv/stack", "accept_host_access": "yes"},
        "noust.deployers.compose_adopt.plan_adoption",
    ),
    "bringing a stack and what it gives": Case(
        "POST",
        "/api/docker/stacks/stack/bring",
        {"name": "stack", "accept_host_access": 1},
        "noust.web.api.docker_stacks._gate",
    ),
    "a recipe that is root": Case(
        "POST",
        "/api/recipes/portainer/install",
        {"domain": NEW, "accept_root_equivalent": True},
        "noust.web.api.recipe_root.record_root_equivalent",
    ),
    "an application of a recipe that is root": Case(
        "POST",
        "/api/apps",
        {"domain": NEW, "recipe": "portainer", "accept_root_equivalent": "on"},
        "noust.web.api.recipe_root.record_root_equivalent",
    ),
}

LOAD = {"engine": "postgresql", "database": "shop_db"}
DB = "noust.web.api.databases"
RETURNED = {"upload_id": "u1", "sidecar": None, "meta": {}, "target": {}, "options": {}}

#: Every route that loads a dump or a copy into a database.
LOADS: dict[str, Case] = {
    "an import": Case(
        "POST", "/api/databases/imports", {**LOAD, "path": "/srv/x.sql"}, f"{DB}.imports.queue"
    ),
    "an import as the superuser": Case(
        "POST",
        "/api/databases/imports",
        {**LOAD, "path": "/srv/x.sql", "as_superuser": "on", "confirm_superuser": True},
        f"{DB}.imports.queue",
    ),
    "an import of a cluster": Case(
        "POST",
        "/api/databases/imports/cluster",
        {"engine": "postgresql", "path": "/srv/x.sql"},
        f"{DB}.imports.queue",
    ),
    "an import of a cluster as the superuser": Case(
        "POST",
        "/api/databases/imports/cluster",
        {
            "engine": "postgresql",
            "path": "/srv/x.sql",
            "as_superuser": 1,
            "confirm_superuser": True,
        },
        f"{DB}.imports.queue",
    ),
    "a dump put back": Case(
        "POST",
        "/api/databases/backups/restore",
        {**LOAD, "backup_name": "x.dump"},
        f"{DB}.dumps.queue",
    ),
    "a dump put back from a destination": Case(
        "POST",
        "/api/databases/backups/restore-remote",
        {**LOAD, "backup_name": "x.dump", "destination": "nas"},
        f"{DB}.backups.queue",
    ),
    "a cluster taken back to an instant": Case(
        "POST", "/api/databases/pitr/restore", {"confirm": True}, f"{DB}.pitr._job"
    ),
    **{
        f"a copy of {kind} a central gives back": Case(
            "POST",
            "/api/backup-collection/restore",
            {**RETURNED, "kind": kind},
            "noust.web.api.backup_returns.get_job_manager",
        )
        for kind in ("database", "app")
    },
}
CASES.update(LOADS)

#: The same routes asked for what is not root on the server.
PLAIN: dict[str, Case] = {
    "a query": Case("POST", QUERY, dict(SQL), CONSOLE),
    "explain": Case("POST", EXPLAIN, {**SQL, "analyze": "off"}, CONSOLE),
    "a change of source to a repository": Case(
        "PUT",
        f"/api/apps/{DOMAIN}/source",
        {"source": "https://git.example.com/other.git"},
        "noust.deployers.source_change.change_source",
    ),
    "a plan of a change to a directory": Case(
        "POST",
        f"/api/apps/{DOMAIN}/source/plan",
        {"source": "{directory}"},
        "noust.deployers.source_change.plan_change",
    ),
    "a clone": Case(
        "POST",
        f"/api/apps/{DOMAIN}/clone",
        {"domain": NEW},
        "noust.web.api.app_promote.plan_clone",
    ),
    "an import": Case("POST", "/api/apps/import", {"document": _document(), "domain": NEW}, IMPORT),
    "the inspection of a directory": Case(
        "POST",
        "/api/workspaces/inspect",
        {"source": "{directory}"},
        "noust.web.api.workspaces.inspect_workspaces",
    ),
    "a file kept for an application": Case(
        "PUT",
        f"/api/apps/{DOMAIN}/mounts",
        {"kind": "file", "content": "x", "target": "/app/settings"},
        "noust.managers.app_mounts.MountManager.put_file",
    ),
    "a copy of a volume a central gives back": Case(
        "POST",
        "/api/backup-collection/restore",
        {**RETURNED, "kind": "volume"},
        "noust.web.api.backup_returns.get_job_manager",
    ),
    "adopting a stack": Case(
        "POST",
        "/api/apps/adopt",
        {"domain": NEW, "path": "/srv/stack"},
        "noust.deployers.compose_adopt.plan_adoption",
    ),
    "previewing a stack and what it gives": Case(
        "POST",
        "/api/apps/adopt",
        {"domain": NEW, "path": "/srv/stack", "accept_host_access": True, "preview": True},
        "noust.deployers.compose_adopt.plan_adoption",
    ),
}


@pytest.fixture(autouse=True)
def seeded(app: Any, store: NoustStore, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    store.create_app(App(domain=DOMAIN, app_type="nodejs", app_path="/var/www/apps/shop"))
    engine = SimpleNamespace(
        ENGINE_NAME="postgresql",
        DISPLAY_NAME="PostgreSQL",
        engine_type="postgresql",
        validate_database_name=lambda name: name,
    )
    databases = SimpleNamespace(
        running=lambda _engine: engine, dump_path=lambda _engine, name: Path(name)
    )
    for module in ("imports", "dumps", "backups"):
        monkeypatch.setattr(f"{DB}.{module}.service", lambda _session: databases)
    monkeypatch.setattr(f"{DB}.imports.resolve_server_path", lambda path, **_k: Path(path))
    monkeypatch.setattr(
        f"{DB}.imports.DatabaseImports",
        lambda _service: SimpleNamespace(
            backups=SimpleNamespace(superuser_options=lambda *_a, **_k: {})
        ),
    )
    plan = SimpleNamespace(data_directory="/x", base=SimpleNamespace(id="b1"))
    monkeypatch.setattr(
        f"{DB}.pitr._pitr", lambda _session: SimpleNamespace(plan_restore=lambda *_a, **_k: plan)
    )
    upload = SimpleNamespace(complete=True, file_name="x", size=1, received=1)
    monkeypatch.setattr(
        "noust.web.api.backup_returns._returns",
        lambda: SimpleNamespace(get=lambda *_a, **_k: upload),
    )
    monkeypatch.setattr("noust.web.api.recipes.require_available", lambda _recipe: None)
    monkeypatch.setattr("noust.web.api.apps.require_available", lambda _recipe: None, raising=False)


@pytest.fixture
def approvals_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rules, "load_approval_policy", lambda: rules.build_approval_policy({"enabled": True})
    )


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    found = tmp_path / "source"
    found.mkdir()
    (found / "package.json").write_text('{"name": "shop", "scripts": {"start": "node ."}}')
    return found


def person(app: Any, username: str, role: str) -> Any:  # noqa: F811
    make_account(username, role, mfa=False)
    tokens = get_token_manager()
    client = browser(app)
    answer = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    client.headers[CSRF_HEADER_NAME] = answer.json()["csrf_token"]
    for row in tokens.sessions.list_active(tokens.accounts.require(username).id):
        tokens.elevate(str(row["sid"]))
    return client


def _filled(value: Any, directory: Path) -> Any:
    if isinstance(value, str):
        return value.replace("{directory}", str(directory))
    if isinstance(value, dict):
        return {key: _filled(item, directory) for key, item in value.items()}
    return [_filled(item, directory) for item in value] if isinstance(value, list) else value


def stop_at(monkeypatch: pytest.MonkeyPatch, case: Case) -> list[str]:
    """Replace what makes the change by a record of having got there."""
    reached: list[str] = []

    def stop(where: str) -> Any:
        def here(*_args: Any, **_kwargs: Any) -> Any:
            reached.append(where)
            raise Reached(where)

        return here

    for where in case.stops:
        monkeypatch.setattr(where, stop(where))
    return reached


def send(client: Any, case: Case, directory: Path, **headers: str) -> Any:
    """The answer, or None when the call got to the code that makes the change."""
    try:
        return client.request(
            case.method, case.path, json=_filled(case.body, directory), headers=headers
        )
    except Reached:
        return None


def approve(client: Any, request_id: str) -> None:
    answer = client.post(f"/api/approvals/{request_id}/approve", json={})
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("table", ["as published", "empty"])
@pytest.mark.parametrize("name", CASES)
def test_it_waits_for_a_second_person_and_then_runs(
    app: Any,  # noqa: F811
    approvals_on: None,
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    table: str,
) -> None:
    case = CASES[name]
    ana, sam = person(app, "ana", "admin"), person(app, "sam", "security")
    if table == "empty":
        # Whoever decides asks by itself: the table is what is published, not what protects.
        monkeypatch.setattr(rules, "BODY_RULES", {})
        monkeypatch.setattr(rules, "SECOND_BODY_RULES", {})
        monkeypatch.setattr(rules, "ROUTE_RULES", {})
    reached = stop_at(monkeypatch, case)

    held = send(ana, case, directory)

    assert held is not None and reached == [], f"{name} ran without a second person"
    assert held.status_code == 202, held.text
    assert held.json()["error"] == "approval_required"
    request_id = held.json()["fields"]["approval"]
    approve(sam, request_id)
    after = send(ana, case, directory, **{"X-Noust-Approval": request_id})
    assert reached == [*case.stops], after and after.text


@pytest.mark.parametrize("name", CASES)
def test_where_no_second_person_is_asked_it_runs(
    app: Any,  # noqa: F811
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    case = CASES[name]
    ana = person(app, "ana", "admin")
    reached = stop_at(monkeypatch, case)

    answer = send(ana, case, directory)

    assert reached == [*case.stops], answer and answer.text


@pytest.mark.parametrize("name", PLAIN)
def test_what_is_not_root_on_the_server_waits_for_nobody(
    app: Any,  # noqa: F811
    approvals_on: None,
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    case = PLAIN[name]
    ana = person(app, "ana", "admin")
    reached = stop_at(monkeypatch, case)

    answer = send(ana, case, directory)

    assert reached == [*case.stops], answer and answer.text


def test_an_import_creates_no_cron_job_for_who_may_not_create_one(
    app: Any,  # noqa: F811
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_account("ana", "admin", mfa=False)
    tokens = get_token_manager()
    token = tokens.create_api_token(
        "deployer",
        "admin",
        owner=tokens.accounts.require("ana"),
        permissions=["apps.read", "apps.manage", "apps.deploy"],
        allow_elevated=True,
    )["token"]
    client = browser(app)
    client.headers["Authorization"] = f"Bearer {token}"
    case = CASES["an import with a cron job"]
    reached = stop_at(monkeypatch, case)

    refused = send(client, case, directory)
    plain = send(client, PLAIN["an import"], directory)

    assert refused is not None and refused.status_code == 403, refused and refused.text
    assert "root_equivalent" in refused.text
    assert plain is None and len(reached) == 1


@pytest.mark.parametrize("name", [name for name in LOADS if "superuser" in name])
def test_a_dump_is_loaded_as_the_superuser_by_who_is_root_on_the_server(
    app: Any,  # noqa: F811
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    make_account("ana", "admin", mfa=False)
    tokens = get_token_manager()
    token = tokens.create_api_token(
        "loader",
        "admin",
        owner=tokens.accounts.require("ana"),
        permissions=["databases.read", "databases.write", "databases.manage"],
        allow_elevated=True,
    )["token"]
    client = browser(app)
    client.headers["Authorization"] = f"Bearer {token}"
    reached = stop_at(monkeypatch, CASES[name])

    refused = send(client, CASES[name], directory)
    plain = send(client, CASES[name.removesuffix(" as the superuser")], directory)

    assert refused is not None and refused.status_code == 403, refused and refused.text
    assert "root_equivalent" in refused.text
    assert plain is None and len(reached) == 1


def test_what_the_approver_reads_says_it_is_as_the_superuser() -> None:
    def action(body: dict[str, Any]) -> str:
        found = rules.rule_for("POST", "/api/databases/imports", ["databases.manage"], body, {})
        assert found is not None
        return found.action

    assert action({"as_superuser": True}) == "db.restore.superuser"
    assert action({}) == "db.restore"
    published = rules.route_requirement("POST", "/api/databases/imports", ["databases.manage"])
    assert published is not None and published["when"] == "always"


def test_a_central_says_who_approved_it(
    app: Any,  # noqa: F811
    store: NoustStore,  # noqa: F811
    approvals_on: None,
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.fleet.policy import FleetAccess, set_access

    set_access(FleetAccess("admin", True), store=store)
    token = get_token_manager().create_fleet_token("hub")["token"]
    # Where the tunnel of a central arrives.
    client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    client.headers.update(
        {
            "Authorization": f"Bearer {token}",
            FLEET_ACTOR_HEADER: "ana",
            FLEET_ACTOR_ROLE_HEADER: "admin",
            FLEET_ELEVATED_HEADER: "1",
        }
    )
    case = CASES["a path bound into a container"]
    for empty in (False, True):
        with monkeypatch.context() as patched:
            if empty:
                patched.setattr(rules, "BODY_RULES", {})
            reached = stop_at(patched, case)

            alone = send(client, case, directory)
            assert alone is not None and alone.status_code == 403, alone and alone.text
            assert alone.json()["error"] == "approval_required" and not reached

            vouched = {"X-Noust-Approval": "7", "X-Noust-Approved-By": "sam"}
            assert send(client, case, directory, **vouched) is None
            assert reached


# --------------------------------------------------------------------- the handlers

API = Path(api_package.__file__).resolve().parent
ASKS = "ensure_second_person"


def _name_of(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _functions() -> dict[tuple[str, str], list[ast.Call]]:
    """The calls each function of the API makes, by its module and name."""
    found: dict[tuple[str, str], list[ast.Call]] = {}
    for path in sorted(API.rglob("*.py")):
        module = ".".join(("noust", "web", "api", *path.relative_to(API).with_suffix("").parts))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                calls = [item for item in ast.walk(node) if isinstance(item, ast.Call)]
                found[(module.removesuffix(".__init__"), node.name)] = calls
    return found


def test_whoever_decides_that_a_call_is_root_asks_a_second_person() -> None:
    silent = [
        f"{module}.{name}"
        for (module, name), calls in _functions().items()
        if any(
            _name_of(call) in {"check_permission", "has_permission", "ensure_permission_at"}
            and "ROOT_EQUIVALENT" in ast.unparse(call)
            for call in calls
        )
        and not any(_name_of(call) == ASKS for call in calls)
    ]

    assert not silent, (
        "These find that a call is root on the server and ask no second person "
        f"(noust.web.api.approvals.{ASKS}): {silent}"
    )


def test_every_route_that_may_ask_is_published(app: Any) -> None:  # noqa: F811
    functions = _functions()
    routes = _routes(app)
    handlers = {(route.endpoint.__module__, route.endpoint.__name__) for _path, route in routes}

    def asks(calls: list[ast.Call], names: set[str]) -> bool:
        return any(
            _name_of(call) in names
            # A call that only looks at a directory asks nobody.
            and not any(
                word.arg == "deploys" and ast.unparse(word.value) == "False"
                for word in call.keywords
            )
            for call in calls
        )

    asking = {ASKS}
    while True:
        # A handler is called by its route and by nobody else: its name is no helper's.
        more = {
            key[1]
            for key, calls in functions.items()
            if key not in handlers and key[1] not in asking and asks(calls, asking)
        }
        if not more:
            break
        asking |= more

    missing, seen = [], 0
    for path, route in routes:
        key = (route.endpoint.__module__, route.endpoint.__name__)
        if not asks(functions.get(key, []), asking):
            continue
        for method in route.methods:
            seen += 1
            if rules.route_requirement(method, path, ()) is None:
                missing.append(f"{method} {path}")

    assert seen >= 17, "The walk no longer finds the routes"
    assert not missing, (
        "These may ask a second person and the API does not say so, so a central cannot ask its "
        f"own people first: add them to BODY_RULES: {missing}"
    )


def _routes(app: Any) -> list[tuple[str, APIRoute]]:  # noqa: F811
    return [
        (path, route)
        for path, route in iter_routes(app.routes)
        if isinstance(route, APIRoute) and path.startswith("/api/") and "/v1/" not in path
    ]


def test_the_walk_sees_a_route_that_is_not_there(monkeypatch: pytest.MonkeyPatch, app: Any) -> None:  # noqa: F811
    monkeypatch.delitem(rules.BODY_RULES, ("PUT", "/api/apps/{domain}/mounts"))

    with pytest.raises(AssertionError, match="add them to BODY_RULES"):
        test_every_route_that_may_ask_is_published(app)


def test_a_body_that_is_not_json_is_not_let_through(approvals_on: None, app: Any) -> None:  # noqa: F811
    from noust.web.api.approvals import ensure_second_person

    call: Any = SimpleNamespace(
        state=SimpleNamespace(), method="POST", url=SimpleNamespace(path="/api/x"), scope={}
    )

    with pytest.raises(RuntimeError, match="takes no JSON"):
        ensure_second_person(call, {"type": "session"}, rules.HOST_ACCESS_RULE)


#: Who queues a restore and waits for nobody, and why.
RESTORES_ALONE = {
    "noust.web.api.backups.restore_backup": "a copy Noust made of the application, put back whole",
    "noust.web.api.backup_destinations.restore_from_destination": "the same copy, kept elsewhere",
    "noust.web.api.volume_backups.restore_remote": "the files of a volume",
    "noust.web.api.volume_backups.restore_backup": "the files of a volume",
}


def test_whoever_queues_a_restore_asks_a_second_person_or_says_why_not() -> None:
    alone = {
        f"{module}.{name}"
        for (module, name), calls in _functions().items()
        if any(
            "JobType.RESTORE" in ast.unparse(word.value) for call in calls for word in call.keywords
        )
        and not any(_name_of(call) in {ASKS, "_ensure_may_load"} for call in calls)
    }

    assert alone == set(RESTORES_ALONE), (
        "A dump is SQL and a copy of a database carries one: ask a second person "
        f"(noust.web.api.approvals.{ASKS}), or write down here why this restore loads none"
    )


def test_whatever_loads_as_the_superuser_asks_for_root() -> None:
    """A request that can name the superuser is judged where the job is queued."""
    silent = [
        f"{module}.{name}"
        for (module, name), calls in _functions().items()
        if any(_name_of(call) == "superuser_options" for call in calls)
        and not any(_name_of(call) == "_ensure_may_load" for call in calls)
    ]
    assert not silent
