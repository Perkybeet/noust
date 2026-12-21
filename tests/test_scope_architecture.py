# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
No route reaches a team's resources except through the scope filter.

The ownership filter is only worth the day nobody can write a route that forgets
it (CONTRIBUTING rule 4: guards go at the chokepoint). Three things hold that
up, and each is checked here against the code as it is:

- every route of the API carries :func:`noust.web.api.scope.enforce_scope`, so a
  resource named in a path, a query or a body is checked before the handler runs;
- every route that names a resource is classified as one in
  :mod:`noust.web.permissions.scopes`, and every route no rule names fails;
- no router reads applications, databases, sites, backup schedules or their
  history from the store directly: it asks the
  :class:`~noust.core.teams.scoped.ScopedStore`, which filters in SQL;
- every table another area of the release adds for something an application or
  a database owns (a build block, a deploy key, a database open to the network,
  a volume backup policy) says how a team's scope reaches it, and the routes it
  names are classified as it says.

Each guard carries the places that are allowed to break it, with the reason, and
fails both when a new one appears and when a listed one goes away.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core import schema_v14, schema_v16, schema_v17, schema_v18
from noust.core.accounts import AuthPolicy
from noust.core.store import NoustStore
from noust.core.teams import ScopedStore
from noust.web.api.openapi import api_routes
from noust.web.api.scope import enforce_scope
from noust.web.auth import SecurityConfig
from noust.web.permissions import PUBLIC, Permission
from noust.web.permissions.registry import permission_for_route
from noust.web.permissions.scopes import (
    APP,
    BODY,
    DATABASE,
    DEPLOYMENT,
    DOMAIN,
    INSTANCE,
    JOB,
    NODE,
    OPEN,
    RESOURCE,
    RULES,
    SCOPED,
    SERVER_PARTS,
    TEAM,
    rule_for,
)
from noust.web.permissions.team_roles import TENANT_PERMISSIONS
from noust.web.server import create_app
from tests.support.server_parts_support import calls_reached, permission_named

# The architecture fixture serves one console over one store to every test of the module.
pytestmark = pytest.mark.shares_module_store

SRC = Path(noust.__file__).resolve().parent
REPO = SRC.parent.parent

#: What the store answers about applications and what belongs to them. A router
#: asks the scoped store for each of these.
GUARDED = frozenset(
    {
        "get_app",
        "get_app_by_id",
        "list_apps",
        "get_site",
        "get_site_by_app_id",
        "list_sites",
        "get_database",
        "list_databases",
        "get_backup_schedule",
        "list_backup_schedules",
        "list_domains",
        "get_deployment",
        "list_deployments",
        "get_latest_deployments",
        "list_jobs",
        "get_job",
    }
)

#: Where a router may read the store unscoped, and why. ``(file, function)``.
UNSCOPED_ALLOWED: dict[tuple[str, str], str] = {
    (
        "src/noust/web/api/hooks.py",
        "webhook_update_job",
    ): "a job: it runs as the instance, queued by a webhook that proved the application's secret",
    (
        "src/noust/web/api/hooks.py",
        "admit",
    ): "the public webhooks of the forges and the registries: the application's own secret (or the "
    "token made from it) is their authentication",
    (
        "src/noust/web/api/server/lifecycle.py",
        "reattach_updates",
    ): "startup: the console picks the server's own update jobs back up, as the instance",
}

#: Streams outside the API router that read the store, and why they are held to the scope anyway.
STREAMS_ALLOWED: dict[tuple[str, str], str] = {
    (
        "src/noust/web/websockets/router.py",
        "_resolve_log_units",
    ): "reached only after _scoped() refused every application the principal does not see",
    (
        "src/noust/web/events.py",
        "_domain_owning_unit",
    ): "maps a unit to its application for the hub's frame, which each stream filters by scope",
    (
        "src/noust/web/machine.py",
        "classify_apps",
    ): "the machine snapshot of the `machine` event, which a team member's stream never carries",
    (
        "src/noust/web/machine.py",
        "standby_units",
    ): "the same snapshot's tally of units: the idle instances of the instance's applications",
}


def relative(path: Path) -> str:
    """
    Args:
        path: A path inside the repository.

    Returns:
        It relative to the repository root.
    """
    return str(path.relative_to(REPO))


def store_names(tree: ast.AST) -> set[str]:
    """
    Find the names a module binds to the store.

    Args:
        tree: A parsed module.

    Returns:
        Every name assigned ``get_store()`` or ``NoustStore(...)`` anywhere in it.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = node.value
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id in ("get_store", "NoustStore")
            ):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def unscoped_reads(source: str) -> list[tuple[str, int, str]]:
    """
    Find the reads of a guarded resource made straight on the store.

    Args:
        source: A module's source.

    Returns:
        ``(function, line, method)`` for each call of a guarded method on
        ``get_store()`` or on a name bound to the store.
    """
    tree = ast.parse(source)
    names = store_names(tree)
    found: list[tuple[str, int, str]] = []

    def walk(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            inside = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else function
            )
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                receiver = child.func.value
                direct = (
                    isinstance(receiver, ast.Call)
                    and isinstance(receiver.func, ast.Name)
                    and receiver.func.id == "get_store"
                )
                bound = isinstance(receiver, ast.Name) and receiver.id in names
                if child.func.attr in GUARDED and (direct or bound):
                    found.append((function, child.lineno, child.func.attr))
            walk(child, inside)

    walk(tree, "<module>")
    return found


def python_files(*roots: str) -> Iterator[Path]:
    """
    Args:
        *roots: Paths under the package, files or directories.

    Yields:
        Every Python source file under them.
    """
    for root in roots:
        base = SRC / root
        if base.is_file():
            yield base
        else:
            yield from sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)


class TestTheScannerSeesWhatItShould:
    def test_it_finds_a_read_on_get_store_and_on_a_name_bound_to_it(self) -> None:
        source = (
            "def one():\n    return get_store().get_app('x')\n"
            "def two():\n    store = get_store()\n    return store.list_sites()\n"
            "def three(scoped):\n    return scoped.get_app('x')\n"
            "def four(manager):\n    return manager.list_databases()\n"
        )

        assert unscoped_reads(source) == [("one", 2, "get_app"), ("two", 5, "list_sites")]

    def test_every_guarded_name_is_a_method_of_the_scoped_store(self) -> None:
        missing = sorted(name for name in GUARDED if not hasattr(ScopedStore, name))

        assert not missing, f"The scoped store has no answer for: {missing}"


class TestNoRouterReadsAScopedResourceFromTheStore:
    def test_the_api_asks_the_scoped_store(self) -> None:
        offenders = {}
        for path in python_files("web/api"):
            for function, line, method in unscoped_reads(path.read_text(encoding="utf-8")):
                key = (relative(path), function)
                if key not in UNSCOPED_ALLOWED:
                    offenders[f"{key[0]}:{line} {function}() reads the store's {method}"] = key
        assert not offenders, (
            "These routers read a team's resources from the store directly. Ask "
            "noust.core.teams.scoped_store() instead, so what the caller may not see reads as "
            "absent:\n" + "\n".join(sorted(offenders))
        )

    def test_the_streams_ask_the_scoped_store_or_say_why_not(self) -> None:
        offenders = []
        for path in python_files("web/events.py", "web/websockets", "web/machine.py"):
            for function, line, method in unscoped_reads(path.read_text(encoding="utf-8")):
                if (relative(path), function) not in STREAMS_ALLOWED:
                    offenders.append(f"{relative(path)}:{line} {function}() reads {method}")
        assert not offenders, "\n".join(offenders)

    def test_the_allowed_places_still_need_their_allowance(self) -> None:
        stale = []
        for allowed in (UNSCOPED_ALLOWED, STREAMS_ALLOWED):
            for (file, function), _reason in allowed.items():
                reads = unscoped_reads((REPO / file).read_text(encoding="utf-8"))
                if not any(name == function for name, _line, _method in reads):
                    stale.append(f"{file} {function}")
        assert not stale, "No longer reads the store unscoped; remove its allowance:\n" + "\n".join(
            stale
        )


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The console as it is served."""
    root = tmp_path_factory.mktemp("scope-architecture")
    NoustStore.reset_instance()
    NoustStore(root / "noust.db")
    app = create_app(
        SecurityConfig(
            state_dir=root / "state", rate_limit_requests=100_000, auth_policy=AuthPolicy()
        )
    )
    yield app
    NoustStore.reset_instance()


def served_routes(app: Any) -> Iterator[tuple[str, str, Any]]:
    """
    Args:
        app: The application.

    Yields:
        ``(method, template, route)`` for every route, HEAD left to GET.
    """
    for route in api_routes(app.routes):
        for method in sorted(route.methods or ()):
            if method == "HEAD" and "GET" in (route.methods or ()):
                continue
            yield method, str(route.path_format), route


def dependency_calls(dependant: Any) -> Iterator[Any]:
    """
    Args:
        dependant: A FastAPI dependant.

    Yields:
        Every callable it depends on, however deep.
    """
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from dependency_calls(dependency)


class TestEveryRouteIsHeldToTheScope:
    #: ``GET /events`` is a stream: it filters what it sends by the scope itself.
    SELF_FILTERED = {("GET", "/events")}

    def test_every_route_carries_the_guard(self, served: Any) -> None:
        bare = sorted(
            f"{method} {template}"
            for method, template, route in served_routes(served)
            if permission_for_route(method, template) != PUBLIC
            and (method, template) not in self.SELF_FILTERED
            and not any(call is enforce_scope for call in dependency_calls(route.dependant))
        )
        assert not bare, (
            "These routes do not run noust.web.api.scope.enforce_scope, so a team member "
            "could reach another team's resources through them. Mount their router under "
            "noust.web.api.router, or add the dependency:\n" + "\n".join(bare)
        )

    def test_the_scope_is_decided_before_a_second_person_is_asked(self, served: Any) -> None:
        # A four-eyes request opened for a resource the caller may not know exists would
        # answer 202 where everything else answers 404.
        from noust.web.api.approvals import require_approval
        from noust.web.auth import require_auth

        for method, template, route in served_routes(served):
            if template != "/api/sites/{domain}/config" or method != "PUT":
                continue
            order = [d.call for d in route.dependant.dependencies]
            assert (
                order.index(require_auth)
                < order.index(enforce_scope)
                < order.index(require_approval)
            )
            return
        pytest.fail("the route this checks is gone")

    def test_every_route_is_classified(self, served: Any) -> None:
        unclassified = sorted(
            f"{method} {template}"
            for method, template, _route in served_routes(served)
            if permission_for_route(method, template) != PUBLIC
            and rule_for(method, template) is None
        )
        assert not unclassified, (
            "These routes say nothing about teams. Add a rule for each to "
            "noust.web.permissions.scopes:\n" + "\n".join(unclassified)
        )

    def test_a_route_that_names_a_resource_is_checked_against_it(self, served: Any) -> None:
        # A parameter that identifies a resource must be one the rule checks: a path with
        # {domain} that is "open" would answer any team member about any application.
        names_a_resource = re.compile(
            r"\{(domain|engine|name|database|deployment_id|job_id|team)\}"
        )
        loose = []
        for method, template, _route in served_routes(served):
            if permission_for_route(method, template) == PUBLIC:
                continue
            if not names_a_resource.search(template):
                continue
            rule = rule_for(method, template)
            if rule is None or rule.scoping not in (RESOURCE, INSTANCE):
                # A few {name}/{domain} parameters name something that is not a tenant resource.
                if (rule.scoping if rule else None) == OPEN and template in self.NOT_RESOURCES:
                    continue
                loose.append(f"{method} {template} is {rule.scoping if rule else 'unclassified'}")
        assert not loose, "\n".join(loose)

    #: Open routes whose ``{name}``, ``{domain}`` or ``{team}`` is not a team's resource.
    NOT_RESOURCES = {
        "/api/config/notifications/{channel}/test",
        "/api/databases/engines/{engine}/status",
        "/api/recipes/{name}",
        "/api/recipes/{name}/logo",
        "/api/recipes/{name}/requirements",
    }

    def test_every_rule_governs_something(self, served: Any) -> None:
        # A rule nobody matches is a rule for a route that was renamed away.
        matched = {
            id(rule)
            for method, template, _route in served_routes(served)
            if (rule := rule_for(method, template)) is not None
        }
        dead = [
            rule.pattern for rule in RULES if id(rule) not in matched and rule.pattern != "/events"
        ]
        assert not dead, f"No route matches these rules; delete them: {dead}"

    def test_a_resource_rule_names_the_parameters_its_route_has(self, served: Any) -> None:
        kinds = {APP, DOMAIN, DATABASE, DEPLOYMENT, JOB, TEAM, NODE}
        wrong = []
        for method, template, _route in served_routes(served):
            rule = rule_for(method, template)
            if rule is None or rule.scoping != RESOURCE:
                continue
            assert rule.refs, f"{method} {template} is a resource route that names no resource"
            for ref in rule.refs:
                assert ref.kind in kinds
                if ref.where == "path":
                    missing = [n for n in ref.names if "{" + n + "}" not in template]
                    if missing:
                        wrong.append(
                            f"{method} {template}: no {{{', '.join(missing)}}} in its path"
                        )
        assert not wrong, "\n".join(wrong)

    def test_a_route_that_reaches_the_server_by_its_body_is_listed_with_what_it_asks(
        self, served: Any
    ) -> None:
        # The list is what a central holds a call by when the server it goes to cannot judge it, so
        # it says what the handlers do and nothing else.
        asks = frozenset({"require_instance_scope", "holds_instance_scope"})
        found: dict[tuple[str, str], set[str]] = {}
        for method, template, route in served_routes(served):
            place = (route.endpoint.__module__, route.endpoint.__name__)
            calls = calls_reached(place, asks)
            if calls:
                found[(method, template)] = {permission_named(call) for call in calls}

        assert found == {route: {needed} for route, needed in SERVER_PARTS.items()}, (
            "noust.web.permissions.scopes.SERVER_PARTS names each route whose handler asks "
            "require_instance_scope() or holds_instance_scope(), with the permission it asks"
        )

    #: What an open or a scoped route asks of the caller that a team can give, and why that is right.
    ASKED_WITHOUT_A_PLACE = {
        # Whether the part of the page about applications is shown at all; its rows are scoped.
        ("GET", "/api/attention"): {Permission.APPS_READ},
    }

    def test_a_route_of_no_place_asks_for_nothing_a_team_gives(self, served: Any) -> None:
        # On a route addressed to a resource, or to the server, whatever the handler asks besides the
        # route's permission is answered for that place (settle_at). On one that is neither, the
        # caller is asked as a whole: a permission held in some team would answer for another.
        by_scope = frozenset({"ensure_scope", "require_scope", "scope_satisfies"})
        by_permission = frozenset({"check_permission", "has_permission"})
        loose = []
        for method, template, route in served_routes(served):
            rule = rule_for(method, template)
            if rule is None or rule.scoping not in (OPEN, SCOPED):
                continue
            place = (route.endpoint.__module__, route.endpoint.__name__)
            loose += [f"{method} {template} asks a scope" for _ in calls_reached(place, by_scope)]
            asked = {permission_named(call, 1) for call in calls_reached(place, by_permission)}
            allowed = self.ASKED_WITHOUT_A_PLACE.get((method, template), set())
            loose += [
                f"{method} {template} asks {permission}"
                for permission in sorted(asked & TENANT_PERMISSIONS - allowed)
            ]
        assert not loose, (
            "Ask with ensure_permission_at() where the resource lives, or require_instance_scope() "
            "for what is the server's:\n" + "\n".join(loose)
        )

    #: The scoped routes that change something and ask for no place, with the reason.
    CHANGES_NO_ONES = {
        # Code being sent: nothing here is anybody's but the caller's, and using it is
        # POST /api/apps, which asks where.
        ("POST", "/api/uploads"),
        ("POST", "/api/uploads/dockerfile"),
        ("PUT", "/api/uploads/{upload_id}"),
        ("POST", "/api/uploads/{upload_id}/complete"),
        ("DELETE", "/api/uploads/{upload_id}"),
        # Each step is a call to this API as whoever asked.
        ("POST", "/api/manifest/apply"),
    }

    def test_a_scoped_route_that_changes_something_asks_where_it_is(self, served: Any) -> None:
        # Its route names no resource, so nobody but the handler can ask what is held where the
        # thing it changes lives; the permission of the route is held in some team, whichever.
        asks = frozenset(
            {
                "ensure_permission_at",
                "ensure_permission_for",
                "ensure_permission_in_team",
                "permissions_at",
                "resolve_target_for",
            }
        )
        loose = set()
        for method, template, route in served_routes(served):
            rule = rule_for(method, template)
            if method == "GET" or rule is None or rule.scoping != SCOPED:
                continue
            place = (route.endpoint.__module__, route.endpoint.__name__)
            if not calls_reached(place, asks):
                loose.add((method, template))
        assert loose == self.CHANGES_NO_ONES, (
            "Ask with ensure_permission_for() where what the handler changes lives"
        )

    #: A field of a body that names something which already is somebody's.
    NAMES_SOMETHING = frozenset({"app", "target_node", "from_app"})

    def test_what_a_body_names_is_judged_too(self, served: Any) -> None:
        asks = frozenset({"ensure_permission_at", "ensure_permission_for"})
        loose = []
        for method, template, route in served_routes(served):
            rule = rule_for(method, template)
            if rule is None or rule.scoping not in (RESOURCE, SCOPED):
                continue
            judged = {name for ref in rule.refs if ref.where == BODY for name in ref.names}
            place = (route.endpoint.__module__, route.endpoint.__name__)
            named = {
                name
                for parameter in route.dependant.body_params
                for name in getattr(parameter.field_info.annotation, "model_fields", None)
                or getattr(getattr(parameter, "type_", None), "__fields__", {})
            }
            if named & self.NAMES_SOMETHING - judged and not calls_reached(place, asks):
                loose.append(f"{method} {template}")
        assert not loose, (
            "Give the rule a BODY reference, or ask ensure_permission_at() where it lives:\n"
            + "\n".join(loose)
        )

    def test_the_lists_and_creations_are_the_only_scoped_routes(self, served: Any) -> None:
        scoped = {
            f"{method} {template}"
            for method, template, _route in served_routes(served)
            if (rule := rule_for(method, template)) is not None and rule.scoping == SCOPED
        }
        assert scoped == {
            "GET /api/apps",
            "POST /api/apps",
            "POST /api/apps/inspect",
            "POST /api/workspaces/inspect",
            # An archive of code being sent is a creation owned by the one who sends it.
            "POST /api/uploads",
            "POST /api/uploads/dockerfile",
            "GET /api/uploads/{upload_id}",
            "PUT /api/uploads/{upload_id}",
            "POST /api/uploads/{upload_id}/complete",
            "DELETE /api/uploads/{upload_id}",
            "GET /api/sites",
            "POST /api/sites",
            "GET /api/certs",
            "GET /api/databases/databases",
            # The database servers: where databases run, with the count of databases the caller
            # may see (the handler filters it through the scoped store).
            "GET /api/databases/servers",
            "GET /api/databases/servers/{key}",
            "POST /api/databases/databases",
            "GET /api/databases/public",
            "GET /api/deploy-keys",
            "GET /api/deploy-freezes",
            "POST /api/deploy-freezes",
            "DELETE /api/deploy-freezes/{freeze_id}",
            "GET /api/backup-schedules",
            # The copies a central holds of its servers, and how collecting is going with each: the
            # handler shows a person of a team the servers assigned to their teams and what is held of
            # them, and the central's own disk and knobs only to the instance.
            "GET /api/central-backups",
            "GET /api/central-backups/status",
            "GET /api/deployments",
            # A first deployment that failed has no application to be a resource of: the data
            # layer keeps each to the project it was queued for.
            "GET /api/first-deploys",
            "POST /api/first-deploys/{attempt}/dismiss",
            "GET /api/jobs",
            "GET /api/terminal/sessions",
            "DELETE /api/terminal/sessions/{session_id}",
            "GET /api/jobs/active",
            # The long operations that are not jobs: the handler keeps to the applications the
            # caller sees, and what is about the machine is the instance's.
            "GET /api/operations/active",
            "GET /api/jobs/queue",
            "GET /api/logs/search",
            "POST /api/jobs/update-many",
            "POST /api/manifest/apply",
            "GET /api/recipes/installed",
            "GET /api/tags",
            "POST /api/tags/{tag}/deploy",
            # What it reaches is what the caller sees: its applications, its databases, and the
            # server's units only for the instance.
            "POST /api/tags/{tag}/restart",
            "GET /api/teams",
            "GET /api/projects",
            "GET /api/environments",
            "GET /api/map",
            # The servers a team was given: the handler keeps to them.
            "GET /api/nodes",
            # The page of a resource across the servers: this central's rows come through its own
            # API as the caller, which narrows them to its teams, and the other servers are asked
            # only for a caller that sees every team.
            *(
                f"GET /api/views/{view}"
                for view in (
                    "apps",
                    "databases",
                    "sites",
                    "certificates",
                    "backups",
                    "cron",
                    "logs",
                    "alerts",
                    "activity",
                    "deliveries",
                    "search",
                )
            ),
            "GET /events",
        }


#: Columns that say a row belongs to an application, a database or a repository built by one.
OWNER_COLUMNS = frozenset({"app_id", "app_domain", "domain", "db_name", "database", "repository"})

#: The fragment of the teams themselves: its tables are the model, not something it owns.
TEAMS_FRAGMENT = "TEAMS"

#: How a team's scope reaches what each table of the 4.0 fragments holds for an application or a
#: database: ``(method, route, how the route is classified)``. Each route must be served and must
#: be classified as said, so a route that drifts to "open" or loses its resource fails here.
OWNED_TABLES: dict[str, tuple[tuple[str, str, str], ...]] = {
    # A request that waits for a person (item 184) names the application its call is about. The
    # routes are open to everyone signed in and each handler narrows what it shows or lets decide:
    # the requester's own, whoever reads the audit trail, and a person who holds the permissions
    # the call needs and sees the application through the scoped store (``_reviewable``).
    "approval_requests": (
        ("GET", "/api/approvals", OPEN),
        ("GET", "/api/approvals/{approval_id}", OPEN),
        ("POST", "/api/approvals/{approval_id}/approve", OPEN),
        ("POST", "/api/approvals/{approval_id}/reject", OPEN),
    ),
    # Who chose an application's source: written when the source is set, through the application,
    # and read by the code that fetches it, never shown by a route of its own.
    "app_team_sources": (
        ("PUT", "/api/apps/{domain}/source", RESOURCE),
        ("POST", "/api/apps/{domain}/source/plan", RESOURCE),
    ),
    # The record of deliveries names every team's applications and keeps what was sent about
    # them: the server's, like the channels it went through.
    "notification_deliveries": (
        ("GET", "/api/notifications/deliveries", INSTANCE),
        ("POST", "/api/notifications/deliveries/sweep", INSTANCE),
        ("POST", "/api/notifications/deliveries/{delivery_id}/retry", INSTANCE),
    ),
    # The text a site's file held: reached through the site, which names its application.
    "site_config_versions": (
        ("GET", "/api/sites/{domain}/config/versions", RESOURCE),
        ("GET", "/api/sites/{domain}/config/versions/{version}", RESOURCE),
        ("POST", "/api/sites/{domain}/config/versions/{version}/restore", RESOURCE),
    ),
    # The text a stack's Compose document held (item 189): the Docker zone is the machine's, so the
    # history of a stack is read and put back by whoever administers the server, and never by a team.
    "docker_stack_versions": (
        ("GET", "/api/docker/stacks/{name}/compose/versions", INSTANCE),
        ("GET", "/api/docker/stacks/{name}/compose/versions/{version}", INSTANCE),
        ("POST", "/api/docker/stacks/{name}/compose/versions/{version}/restore", INSTANCE),
    ),
    # What a one-time task left when it retired (item 164): the scheduled tasks of a server run
    # commands as root or as an application's account, so the whole page is the server's, the
    # record of what they did with it.
    "cron_once_history": (("GET", "/api/cron/history", INSTANCE),),
    # The certificates signed for an application's clients: reached through the application.
    "client_certificates": (
        ("GET", "/api/apps/{domain}/client-certs", RESOURCE),
        ("POST", "/api/apps/{domain}/client-certs", RESOURCE),
        ("DELETE", "/api/apps/{domain}/client-certs/{serial}", RESOURCE),
        ("GET", "/api/apps/{domain}/client-certs/ca", RESOURCE),
    ),
    # What each registry said of the registrable domain a name an application answers on belongs
    # to (item 173): read with that application's own domains, so another team's reads as absent.
    "domain_registrations": (("GET", "/api/apps/{domain}/domains", RESOURCE),),
    # A rule may name an application to watch; the rules are the server's, like the monitor.
    "alert_rules": (
        ("GET", "/api/alerts/rules", INSTANCE),
        ("PUT", "/api/alerts/rules/{name}", INSTANCE),
        ("DELETE", "/api/alerts/rules/{name}", INSTANCE),
    ),
    # Where each application a rule watches stands, and who took it: read with the rules and
    # taken through them, the server's like the monitor.
    "alert_states": (
        ("GET", "/api/alerts/rules", INSTANCE),
        ("POST", "/api/alerts/rules/{name}/acknowledge", INSTANCE),
        ("DELETE", "/api/alerts/rules/{name}/acknowledge", INSTANCE),
    ),
    # An application's own routes: another team's reads as absent before the handler runs.
    "app_build": (
        ("GET", "/api/apps/{domain}/build", RESOURCE),
        ("PUT", "/api/apps/{domain}/build", RESOURCE),
        ("DELETE", "/api/apps/{domain}/build", RESOURCE),
        ("GET", "/api/apps/{domain}/build-cache", RESOURCE),
        ("DELETE", "/api/apps/{domain}/build-cache", RESOURCE),
    ),
    # Which accounts an application uses: seen through the application, set by the server.
    "app_registry_logins": (
        ("GET", "/api/apps/{domain}/registry-logins", RESOURCE),
        ("PUT", "/api/apps/{domain}/registry-logins", INSTANCE),
    ),
    "app_compose": (
        ("GET", "/api/apps/{domain}/compose", RESOURCE),
        ("PUT", "/api/apps/{domain}/compose", RESOURCE),
        ("DELETE", "/api/apps/{domain}/compose", RESOURCE),
    ),
    "app_source": (
        ("GET", "/api/apps/{domain}/source-options", RESOURCE),
        ("PUT", "/api/apps/{domain}/source-options", RESOURCE),
        ("DELETE", "/api/apps/{domain}/source-options", RESOURCE),
    ),
    "app_container": (
        ("GET", "/api/apps/{domain}/container", RESOURCE),
        ("PUT", "/api/apps/{domain}/container", RESOURCE),
    ),
    # Whether an application deploys from git push, and the branch: read and written with the
    # application's own push deployment (its keys and its hook are files, under the same paths).
    "push_repos": (
        ("GET", "/api/apps/{domain}/push", RESOURCE),
        ("PUT", "/api/apps/{domain}/push", RESOURCE),
        ("DELETE", "/api/apps/{domain}/push", RESOURCE),
    ),
    # The system packages an application declares: the application's own routes, so another
    # team's reads as absent, and writing them is a permission no team role holds.
    "app_packages": (
        ("GET", "/api/apps/{domain}/packages", RESOURCE),
        ("PUT", "/api/apps/{domain}/packages", RESOURCE),
        ("POST", "/api/apps/{domain}/packages/install", RESOURCE),
    ),
    # How long an application keeps its history, how its unit stops, and what is paused after a
    # rollback: its own, whoever's team it is in.
    "app_rollout": (
        ("GET", "/api/apps/{domain}/rollout", RESOURCE),
        ("PUT", "/api/apps/{domain}/rollout", RESOURCE),
        ("POST", "/api/apps/{domain}/rollout/pause", RESOURCE),
        ("POST", "/api/apps/{domain}/rollout/resume", RESOURCE),
    ),
    # When an application updates itself: its own, whoever's team it is in.
    "update_schedules": (
        ("GET", "/api/apps/{domain}/update-schedule", RESOURCE),
        ("PUT", "/api/apps/{domain}/update-schedule", RESOURCE),
        ("DELETE", "/api/apps/{domain}/update-schedule", RESOURCE),
    ),
    # A freeze covers one application or the server: a list the handler filters, and the handler
    # holds a team to its own applications.
    "deploy_freezes": (
        ("GET", "/api/deploy-freezes", SCOPED),
        ("POST", "/api/deploy-freezes", SCOPED),
        ("DELETE", "/api/deploy-freezes/{freeze_id}", SCOPED),
    ),
    # The mode a link asks of the engine's certificate: read and written with the link.
    "database_links": (
        ("GET", "/api/apps/{domain}/databases", RESOURCE),
        ("POST", "/api/apps/{domain}/databases/link", RESOURCE),
    ),
    "restore_drills": (
        ("GET", "/api/apps/{domain}/restore-drills", RESOURCE),
        ("POST", "/api/apps/{domain}/restore-drills", RESOURCE),
    ),
    "app_update_policy": (
        ("GET", "/api/apps/{domain}/backup-required", RESOURCE),
        ("PUT", "/api/apps/{domain}/backup-required", RESOURCE),
    ),
    # The health check and the unit's sandbox: an application's own, whoever's team it is in.
    "app_health": (
        ("GET", "/api/apps/{domain}/health", RESOURCE),
        ("PATCH", "/api/apps/{domain}/health", RESOURCE),
    ),
    "app_processes": (
        ("GET", "/api/apps/{domain}/processes", RESOURCE),
        ("PUT", "/api/apps/{domain}/processes/{name}", RESOURCE),
        ("POST", "/api/apps/{domain}/processes/{name}/scale", RESOURCE),
        ("DELETE", "/api/apps/{domain}/processes/{name}", RESOURCE),
        ("GET", "/api/apps/{domain}/processes/{name}/logs", RESOURCE),
    ),
    "app_mounts": (
        ("GET", "/api/apps/{domain}/mounts", RESOURCE),
        ("GET", "/api/apps/{domain}/mounts/content", RESOURCE),
        ("PUT", "/api/apps/{domain}/mounts", RESOURCE),
        ("DELETE", "/api/apps/{domain}/mounts", RESOURCE),
    ),
    "app_applied_config": (("GET", "/api/apps/{domain}/pending", RESOURCE),),
    # The images a stack kept for each release it served: reached through its releases.
    "compose_release_images": (
        ("GET", "/api/apps/{domain}/releases", RESOURCE),
        ("POST", "/api/apps/{domain}/releases/{release_id}/activate", RESOURCE),
        ("PATCH", "/api/apps/{domain}/releases/retention", RESOURCE),
    ),
    "app_replicas": (
        ("GET", "/api/apps/{domain}/replicas", RESOURCE),
        ("PUT", "/api/apps/{domain}/replicas", RESOURCE),
    ),
    "app_hardening": (
        ("GET", "/api/apps/{domain}/hardening", RESOURCE),
        ("PUT", "/api/apps/{domain}/hardening", RESOURCE),
    ),
    "app_unit_tuning": (
        ("GET", "/api/apps/{domain}/tuning", RESOURCE),
        ("PUT", "/api/apps/{domain}/tuning", RESOURCE),
    ),
    # What a site adopted from the server is: read through its application, written by the
    # instance's own adoption, which no team can ask for.
    # What an application takes of the disk and the limit it is held to: its own routes.
    "app_disk": (
        ("GET", "/api/apps/{domain}/disk", RESOURCE),
        ("PUT", "/api/apps/{domain}/disk", RESOURCE),
        ("POST", "/api/apps/{domain}/disk/measure", RESOURCE),
        ("PUT", "/api/apps/{domain}/disk/kernel", RESOURCE),
    ),
    "app_adoption": (
        ("GET", "/api/apps/{domain}/adoption", RESOURCE),
        ("POST", "/api/apps/adopt-site", INSTANCE),
    ),
    "app_recipes": (
        ("GET", "/api/recipes/installed", SCOPED),
        ("GET", "/api/recipes/installed/{domain}", RESOURCE),
        ("POST", "/api/recipes/installed/{domain}/update", RESOURCE),
    ),
    # Which rows of history an application that was deleted left under its name: read only as the
    # filter of the history's routes (ScopedStore), which keeps a marked row from the next one.
    "retired_history": (
        ("GET", "/api/deployments", SCOPED),
        ("GET", "/api/deployments/{deployment_id}", RESOURCE),
        ("GET", "/api/jobs", SCOPED),
        ("GET", "/api/jobs/{job_id}", RESOURCE),
    ),
    # Asked to stop through the job, which is the application's.
    "delivery_cancel_requests": (("POST", "/api/jobs/{job_id}/cancel", RESOURCE),),
    "deployments": (
        ("GET", "/api/deployments", SCOPED),
        ("GET", "/api/deployments/{deployment_id}", RESOURCE),
    ),
    # What a first deployment that failed leaves for its domain: its application's own row is gone
    # by design, so a row is held to the project the deployment was queued for, in SQL, and not
    # through an application.
    "first_deploys": (
        ("GET", "/api/first-deploys", SCOPED),
        ("POST", "/api/first-deploys/{attempt}/dismiss", SCOPED),
    ),
    # A key is found by repository: listed by the repositories the caller's applications are built
    # from, and changed through the application that is.
    "deploy_keys": (
        ("GET", "/api/deploy-keys", SCOPED),
        ("GET", "/api/apps/{domain}/deploy-key", RESOURCE),
        ("POST", "/api/apps/{domain}/deploy-key", RESOURCE),
        ("POST", "/api/apps/{domain}/deploy-key/rotate", RESOURCE),
        ("GET", "/api/apps/{domain}/git-credential", RESOURCE),
        ("PUT", "/api/apps/{domain}/git-credential", RESOURCE),
    ),
    "deploy_key_repositories": (
        ("GET", "/api/deploy-keys", SCOPED),
        ("DELETE", "/api/apps/{domain}/deploy-key", RESOURCE),
    ),
    # A port, an account on the engine and a firewall rule: opening is the server's; seeing,
    # reading and closing one are its database's owner's.
    "database_exposures": (
        ("GET", "/api/databases/public", SCOPED),
        ("POST", "/api/databases/public", INSTANCE),
        ("POST", "/api/databases/public/plan", INSTANCE),
        ("GET", "/api/databases/public/{engine}/{database}", RESOURCE),
        ("POST", "/api/databases/public/{engine}/{database}/reveal", RESOURCE),
        ("DELETE", "/api/databases/public/{engine}/{database}", RESOURCE),
    ),
    # Each writes a root timer and names a destination the server owns: the server's.
    "volume_backup_policies": (
        ("GET", "/api/volume-backups/policies", INSTANCE),
        ("GET", "/api/volume-backups/policies/{domain}", INSTANCE),
        ("PUT", "/api/volume-backups/policies/{domain}", INSTANCE),
        ("DELETE", "/api/volume-backups/policies/{domain}", INSTANCE),
        ("POST", "/api/volume-backups/policies/{domain}/run", INSTANCE),
    ),
    "database_backup_policies": (
        ("GET", "/api/databases/backup-policies", INSTANCE),
        ("PUT", "/api/databases/backup-policies/{engine}/{database}", INSTANCE),
        ("POST", "/api/databases/backup-policies/{engine}/{database}/run", INSTANCE),
    ),
    "self_backup_schedule": (
        ("GET", "/api/self-backup", INSTANCE),
        ("PUT", "/api/self-backup/schedule", INSTANCE),
    ),
    # An application's backup schedule, now also with the most its backups may weigh: the list is
    # filtered to the caller's applications and each write names one.
    "backup_schedules": (
        ("GET", "/api/backup-schedules", SCOPED),
        ("POST", "/api/backup-schedules", RESOURCE),
        ("PUT", "/api/backup-schedules/{domain}", RESOURCE),
        ("DELETE", "/api/backup-schedules/{domain}", RESOURCE),
    ),
    # What an application's variables are made of is read and written through the application;
    # a variable shared by a team, a project or an environment is that team's, reached through
    # its path, and the server's own variables are the server's. The set previews are given is
    # the application's.
    "app_env_variables": (
        ("GET", "/api/apps/{domain}/env", RESOURCE),
        ("PUT", "/api/apps/{domain}/env", RESOURCE),
        ("POST", "/api/apps/{domain}/env/resolve", RESOURCE),
    ),
    "shared_variables": (
        ("GET", "/api/teams/{team}/variables", RESOURCE),
        ("GET", "/api/teams/{team}/projects/{project}/variables", RESOURCE),
        (
            "GET",
            "/api/teams/{team}/projects/{project}/environments/{environment}/variables",
            RESOURCE,
        ),
        ("GET", "/api/variables/server", INSTANCE),
        ("GET", "/api/apps/{domain}/previews/variables", RESOURCE),
        ("PUT", "/api/apps/{domain}/previews/variables/{name}", RESOURCE),
    ),
    # Tags belong to the applications that carry them: listed and deployed within what the
    # caller sees (the handler asks the scoped store), set through the application.
    "app_tags": (
        ("GET", "/api/apps/{domain}/tags", RESOURCE),
        ("PUT", "/api/apps/{domain}/tags", RESOURCE),
        ("GET", "/api/tags", SCOPED),
        ("POST", "/api/tags/{tag}/deploy", SCOPED),
    ),
    # How the previews of an application are made, and what each was made from: the application's.
    "preview_options": (
        ("GET", "/api/apps/{domain}/previews", RESOURCE),
        ("PUT", "/api/apps/{domain}/previews/settings", RESOURCE),
    ),
    "preview_policy": (
        ("GET", "/api/apps/{domain}/previews", RESOURCE),
        ("PUT", "/api/apps/{domain}/previews/settings", RESOURCE),
    ),
    "preview_origins": (
        ("GET", "/api/apps/{domain}/previews", RESOURCE),
        ("POST", "/api/apps/{domain}/previews/{number}/approve", RESOURCE),
        ("POST", "/api/apps/{domain}/previews/{number}/reject", RESOURCE),
        ("POST", "/api/apps/{domain}/previews", RESOURCE),
        ("GET", "/api/apps/{domain}/previews/{number}", RESOURCE),
        ("POST", "/api/apps/{domain}/previews/{number}/redeploy", RESOURCE),
    ),
    # Networking: what an application's site does and answers on. Each is the application's
    # own, under its path; the ranges of Cloudflare they may trust are the server's.
    "site_policies": (
        ("GET", "/api/apps/{domain}/policy", RESOURCE),
        ("PUT", "/api/apps/{domain}/policy", RESOURCE),
        ("DELETE", "/api/apps/{domain}/policy", RESOURCE),
        ("POST", "/api/policy/cloudflare-ranges/refresh", INSTANCE),
    ),
    "site_auth_users": (
        ("PUT", "/api/apps/{domain}/policy/users/{username}", RESOURCE),
        ("DELETE", "/api/apps/{domain}/policy/users/{username}", RESOURCE),
    ),
    "domains": (
        ("GET", "/api/apps/{domain}/domains", RESOURCE),
        ("POST", "/api/apps/{domain}/domains", RESOURCE),
        ("PUT", "/api/apps/{domain}/domains/canonical", RESOURCE),
        ("PUT", "/api/apps/{domain}/domains/{name}/port", RESOURCE),
        ("DELETE", "/api/apps/{domain}/domains/{name}", RESOURCE),
    ),
    # How an application's certificate comes to be is its own; the authority it orders from
    # and the certificates uploaded are the server's.
    "certificate_settings": (
        ("GET", "/api/apps/{domain}/certificate", RESOURCE),
        ("PUT", "/api/apps/{domain}/certificate", RESOURCE),
        ("GET", "/api/certs/uploaded", INSTANCE),
    ),
    # A record an application uses is read and made through the application; the managed
    # records as a whole, the accounts they are at and their sweep are the server's.
    "dns_record_refs": (
        ("GET", "/api/apps/{domain}/dns", RESOURCE),
        ("POST", "/api/apps/{domain}/dns", RESOURCE),
        ("GET", "/api/dns/records", INSTANCE),
        ("POST", "/api/dns/sweep", INSTANCE),
    ),
    # A published port may be for an application, but it opens the firewall and changes nginx:
    # it is the server's, however it is named.
    "stream_exposures": (
        ("GET", "/api/streams", INSTANCE),
        ("POST", "/api/streams/plan", INSTANCE),
        ("POST", "/api/streams", INSTANCE),
        ("DELETE", "/api/streams/{name}", INSTANCE),
    ),
    # A tunnel carries names for applications, but it is a service with a token that edits DNS:
    # the server's, however a route is named.
    "tunnel_hostnames": (
        ("GET", "/api/tunnels", INSTANCE),
        ("POST", "/api/tunnels", INSTANCE),
        ("DELETE", "/api/tunnels/{name}", INSTANCE),
        ("POST", "/api/tunnels/{name}/routes", INSTANCE),
        ("DELETE", "/api/tunnels/{name}/routes/{hostname}", INSTANCE),
    ),
}

#: Tables with a column that looks like an owner and is not one, and why.
NOT_OWNED: dict[str, str] = {
    "installed_software": "what Noust installed on the server (nginx, cloudflared, an engine's "
    "packages): the server's, with no column that names an application or a database, and its "
    "routes under /api/server/software are the instance's",
    "secret_providers": "the secret managers a deploy can fetch from: the server's, which decides "
    "what any team's deploy can reach (the optional team only narrows who may name one)",
    "console_exposure": "the name the console itself is published on: the server's, not an application's",
    "db_instances": "an engine Noust runs in a container beside the host's: the server's, like the "
    "host's engines. A database on it is a team's, and is reached as any database is",
    "fleet_builders": "which server a central builds an application on: the central's own, reached "
    "only through /api/fleet, which is the instance's. The node keeps the application and its build",
    "accounts": "the people who sign in: an account is not a team's resource, and the address it "
    "carries (where an invitation or a password reset is mailed) is read and written by the "
    "account's own routes and by those who manage accounts, never through an application",
    "oidc_providers": "the ways to sign in with an identity provider, GitHub included: the "
    "server's, like every identity source (/api/auth/oidc is instance-scoped)",
    "fleet_placements": "where a central runs an application across its servers: the central's own, "
    "reached only through /api/fleet, which is the instance's. Each server keeps the application and "
    "applies its own teams' scope to it",
    "fleet_desired": "the settings a central wants every server to have (channels, alert rules, "
    "backup destinations, registry logins, shared variables): the fleet's own, reached only through "
    "/api/fleet/settings, which is the instance's. A setting is the server's, never a team's, "
    "wherever it is applied",
    "fleet_managed": "which of its settings a central manages on this node and the fingerprint of "
    "what the node applied, never a value: the node's own, reached only through "
    "/api/managed-settings, which is the instance's",
    "source_follows": "the deployment or preview that a server started for an event of a code host, "
    "which the central follows to write the status of the commit and the comment of the pull "
    "request: the central's own, reached only through /api/fleet/sources, which is the instance's. "
    "The server keeps the application and applies its own teams' scope to it",
    "fleet_node_settings": "whether a central pushes the fleet's settings to a server or leaves it "
    "independent, and whether it should look at it again: the central's own, reached only through "
    "/api/fleet/settings, which is the instance's",
    "account_dashboards": "the panels of the console's Home that a person keeps: the account's own, "
    "reached only through /api/auth/dashboards, which is open to every account and answers about "
    "the caller alone. It names no application or database: a widget's data is read through the "
    "routes of what it shows, each held to the caller's teams",
    "assistant_settings": "the built-in assistant's provider, key and limits: the instance's, "
    "reached only through /api/assistant/settings and the other routes of the assistant, all of "
    "them the instance's (the assistant is the server's spending and the server's data flow, and "
    "assistant.use is not in any team role)",
    "assistant_conversations": "what a person said to the assistant: the account's own, read and "
    "deleted through its author alone (every method of the conversation store takes the account "
    "and answers a conversation that is not the caller's as one that does not exist). What the "
    "assistant reads of an application it reads with a token bound to the author's teams, so a "
    "transcript holds nothing the author could not read",
    "assistant_messages": "the messages of a conversation of the assistant: reached only through "
    "the conversation, which is its author's",
    "assistant_usage": "what each step of the assistant cost: the instance's ledger, with no "
    "application or database in it, read through /api/assistant/usage which is the instance's",
    "assistant_actions": "the changes the assistant made for a person, counted for the limit per "
    "hour: the instance's ledger, with the tool's name and no application",
    "assistant_proposals": "a call the assistant prepared for a person to carry out, as its method, "
    "path, template and fingerprint: its author's own, reached only through the conversation, which "
    "is its author's, and with no application or database column. What the call touches is judged "
    "again by the route it is carried out through, which has its own rule in scopes.py",
    "collected_backups": "the copies a central holds of its servers' backups, with the facts a "
    "restore needs: the central's own, reached only through /api/backup-collection, which is the "
    "instance's. It names the server and the owner as the server said them, and the server keeps "
    "the application and applies its own teams' scope to it",
    "compose_accepted": "what a Compose stack was accepted with by the guard, and the gate's reason "
    "when its start was held back or it is not brought up to date: the server's, read by the unit's "
    "start and by noust health, which is the instance's. No route of the console reads or writes a "
    "row; the stack's findings show through its own routes, which are classified",
    "compose_gate_state": "see compose_accepted: the same record, the gate's last word on a stack",
}

#: Prefixes whose routes belong to what the tables above hold. None of them may be "open": a route
#: under one that forgot to say who it is about would answer every team about every other.
OWNED_PREFIXES = (
    "/api/alerts",
    "/api/notifications",
    "/api/deploy-keys",
    "/api/databases/public",
    "/api/databases/backup-policies",
    "/api/databases/backups",
    "/api/databases/imports",
    "/api/databases/instances",
    "/api/volume-backups",
    "/api/self-backup",
    "/api/backups",
    "/api/backup-destinations",
    "/api/recipes/installed",
    "/api/tags",
    "/api/variables",
    "/api/secret-providers",
    "/api/dns",
    "/api/streams",
    "/api/tunnels",
)


def fragment_tables() -> dict[str, set[str]]:
    """
    Read the tables the 4.0 fragments create, and the columns each declares.

    Returns:
        ``{table: columns}`` for every ``CREATE TABLE`` of a fragment other
        than the teams' own.
    """
    found: dict[str, set[str]] = {}
    for module in (schema_v14, schema_v16, schema_v17, schema_v18):
        for name in vars(module):
            if not name.endswith("_SQL") or name.removesuffix("_SQL") == TEAMS_FRAGMENT:
                continue
            for table, body in re.findall(
                r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", getattr(module, name), re.S
            ):
                found[table] = {
                    line.split()[0]
                    for line in body.splitlines()
                    if line.startswith("    ") and not line.startswith("     ")
                }
    return found


def fragment_altered_tables() -> set[str]:
    """
    Returns:
        The tables a fragment other than the teams' own adds columns to.
    """
    return {
        table
        for module in (schema_v14, schema_v16, schema_v17, schema_v18)
        for name in vars(module)
        if name.endswith("_COLUMNS") and name.removesuffix("_COLUMNS") != TEAMS_FRAGMENT
        for table, _column, _definition in getattr(module, name)
    }


class TestEveryResourceAnotherAreaAddedSaysHowATeamReachesIt:
    def test_the_scanner_finds_the_tables_it_is_about(self) -> None:
        tables = fragment_tables()

        assert tables["app_build"] == {"app_id", "document", "applied", "updated_by", "updated_at"}
        assert "db_name" in tables["database_exposures"]
        assert "app_domain" in tables["volume_backup_policies"]
        assert "teams" not in tables
        assert {"deployments", "database_backup_policies"} <= fragment_altered_tables()

    def test_a_table_that_names_an_application_or_a_database_is_accounted_for(self) -> None:
        owned = {t for t, columns in fragment_tables().items() if columns & OWNER_COLUMNS}
        owned |= fragment_altered_tables()

        unaccounted = sorted(owned - OWNED_TABLES.keys() - NOT_OWNED.keys())

        assert not unaccounted, (
            "These tables hold rows that belong to an application or a database and no entry of "
            "OWNED_TABLES says how a team's scope reaches them. Reach them through a route "
            "whose rule in noust.web.permissions.scopes names the resource (a path with "
            "{domain}), through a list the handler filters, or make the route the server's, "
            "then list them here with those routes:\n" + "\n".join(unaccounted)
        )

    def test_the_lists_hold_no_table_that_is_gone(self) -> None:
        known = fragment_tables().keys() | fragment_altered_tables()

        gone = sorted((OWNED_TABLES.keys() | NOT_OWNED.keys()) - known)

        assert not gone, f"No fragment creates or alters these any more; remove them: {gone}"

    def test_a_table_is_not_owned_and_not_owned_at_once(self) -> None:
        assert not OWNED_TABLES.keys() & NOT_OWNED.keys()

    def test_every_way_in_is_served_and_classified_as_declared(self, served: Any) -> None:
        classified = {
            (method, template): rule
            for method, template, _route in served_routes(served)
            if (rule := rule_for(method, template)) is not None
        }
        wrong = []
        for table, ways in OWNED_TABLES.items():
            for method, template, scoping in ways:
                rule = classified.get((method, template))
                if rule is None:
                    wrong.append(f"{table}: {method} {template} is not a route of the console")
                elif rule.scoping != scoping:
                    wrong.append(f"{table}: {method} {template} is {rule.scoping}, not {scoping}")
        assert not wrong, "\n".join(wrong)

    def test_nothing_under_what_these_tables_hold_is_open(self, served: Any) -> None:
        open_routes = sorted(
            f"{method} {template}"
            for method, template, _route in served_routes(served)
            if any(template == p or template.startswith(p + "/") for p in OWNED_PREFIXES)
            and (rule := rule_for(method, template)) is not None
            and rule.scoping == OPEN
        )
        assert not open_routes, (
            "These routes sit under the resources of an application or a database and say "
            "nothing about whose they are:\n" + "\n".join(open_routes)
        )

    def test_the_prefixes_still_have_routes(self, served: Any) -> None:
        templates = [template for _method, template, _route in served_routes(served)]
        empty = [
            prefix
            for prefix in OWNED_PREFIXES
            if not any(t == prefix or t.startswith(prefix + "/") for t in templates)
        ]
        assert not empty, f"No route is served under these any more; remove them: {empty}"
