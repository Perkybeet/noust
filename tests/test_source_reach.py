# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where git goes for a source, by who chose it.

Who runs the server deploys from a code host of its own network. A team's person deploys from public
addresses. What was chosen stays so for the updates nobody asks for.
"""

from __future__ import annotations

import ast
import http.server
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core import app_source_reach, outbound, teams
from noust.core.exceptions import SourceError
from noust.core.runner import CommandResult, SubprocessRunner
from noust.core.store import App
from noust.core.teams import Scope, bind
from noust.deployers import source_change
from noust.deployers.helpers import preflight
from noust.managers import source_reach
from noust.managers.source_manager import SourceManager
from noust.web.auth import FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER
from noust.web.jobs import JobType, get_job_manager
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.source_reach_support import (  # noqa: F401
    BLOG,
    GITEA,
    PUBLIC,
    SHOP,
    reads,
    remote_calls,
    scope_of,
    set_source,
    world,
)
from tests.support.teams_support import World

# ruff: noqa: F811

# -- who chose it ---------------------------------------------------------------------


class TestWhoChoseIt:
    def test_what_was_there_is_the_administrators(self, world):
        assert not app_source_reach.chosen_by_team(world.store, world.store.get_app(SHOP))
        assert source_reach.level_of(None, SHOP) is source_reach.Level.DEPLOYED

    def test_a_source_a_team_sets_is_the_teams_for_whoever_updates_it(self, world):
        with bind(scope_of(world)):
            set_source(world, SHOP, PUBLIC)

        assert source_reach.level_of(PUBLIC, SHOP) is source_reach.Level.TEAM
        assert source_reach.level_of(None, SHOP) is source_reach.Level.TEAM

    def test_setting_it_to_what_it_was_changes_nothing(self, world):
        set_source(world, SHOP, GITEA)
        with bind(scope_of(world)):
            set_source(world, SHOP, GITEA)

        assert source_reach.level_of(GITEA, SHOP) is source_reach.Level.DEPLOYED

    def test_the_repository_of_an_application_it_sees_is_given_to_it(self, world):
        set_source(world, SHOP, GITEA)
        with bind(scope_of(world)):
            assert source_reach.level_of(GITEA, None) is source_reach.Level.DEPLOYED
            assert source_reach.level_of(GITEA.replace("app", "other"), None) is (
                source_reach.Level.TEAM
            )
        with bind(scope_of(world, "globex")):
            assert source_reach.level_of(GITEA, None) is source_reach.Level.TEAM

    def test_a_port_is_another_server(self, world):
        set_source(world, SHOP, GITEA)
        with bind(scope_of(world)):
            other = GITEA.replace(".test/", ".test:6379/")
            assert source_reach.level_of(other, None) is source_reach.Level.TEAM

    def test_one_a_team_chose_gives_nothing(self, world):
        with bind(scope_of(world)):
            set_source(world, SHOP, GITEA)
            assert source_reach.level_of(GITEA, None) is source_reach.Level.TEAM

    def test_a_preview_is_as_the_application_it_previews(self, world, tmp_path):
        with bind(scope_of(world)):
            set_source(world, SHOP, PUBLIC)
        for parent, of_team in ((SHOP, True), (BLOG, False)):
            child = App(domain=f"pr-1.{parent}", source=PUBLIC, preview_parent=parent)
            world.store.create_app(child)
            assert app_source_reach.chosen_by_team(world.store, child) is of_team

    def test_the_administrator_takes_it_over_by_saving_it_again(self, world, monkeypatch):
        monkeypatch.setattr(source_change, "_refuse_unsuitable", lambda app: None)
        with bind(scope_of(world)):
            set_source(world, SHOP, PUBLIC)
        branch = world.store.get_app(SHOP).branch or "main"

        source_change.change_source(SHOP, PUBLIC, branch, check=False)

        assert source_reach.level_of(PUBLIC, SHOP) is source_reach.Level.DEPLOYED

    def test_a_push_repository_gives_back_what_there_was(self, world):
        from noust.validators.source import push_source

        app = set_source(world, SHOP, GITEA)
        with bind(scope_of(world)):
            set_source(world, SHOP, push_source(SHOP))
            assert not app_source_reach.chosen_by_team(world.store, app)
            before = app_source_reach.chosen_by_team(world.store, app)
            app = set_source(world, SHOP, GITEA)
            app_source_reach.restore(world.store, app, of_team=before)

        assert source_reach.level_of(GITEA, SHOP) is source_reach.Level.DEPLOYED

    def test_a_member_of_every_team_with_no_say_over_the_server_is_a_teams_person(self, world):
        with bind(Scope(sees_all=True, account_id=9)):
            assert source_reach.level_of(PUBLIC, None) is source_reach.Level.TEAM


class TestAJobKnowsWhoAskedForIt:
    def test_the_level_is_that_of_the_request(self, world):
        seen: list[Any] = []

        def job(job_context: Any = None, again: bool = True) -> None:
            seen.append((teams.current_scope().sees_all, source_reach.level_of(PUBLIC, None)))
            if again:
                teams.as_asked(job)(again=False)

        with bind(scope_of(world)):
            later = teams.as_asked(job)
        later()
        job(again=False)

        team, server = source_reach.Level.TEAM, source_reach.Level.SERVER
        assert seen == [(True, team), (True, team), (True, server)]

    def test_the_queue_carries_it(self, world, monkeypatch):
        seen: list[Scope] = []
        done = threading.Event()

        def job(job_context: Any = None) -> None:
            seen.append(teams.asked_by())
            done.set()

        asking = scope_of(world)
        with bind(asking):
            get_job_manager().create_job(JobType.DEPLOY, "n", "d", job)

        assert done.wait(10)
        assert seen == [asking]


# -- where it goes ----------------------------------------------------------------------


NEVER = ["169.254.169.254", "0.0.0.0", "169.254.10.10"]  # noqa: S104
HERE = ["127.0.0.1", "127.8.8.8", "localhost"]
INSIDE = ["10.0.0.5", "192.168.1.10", "gitea.private.test", "100.64.0.9"]


def address(host: str, way: str) -> str:
    return {
        "https": f"https://{host}/a/b.git",
        "port": f"http://{host}:3000/a/b.git",
        "git": f"git://{host}/a/b.git",
        "ssh": f"ssh://git@{host}:2222/a/b.git",
        "scp": f"git@{host}:a/b.git",
    }[way]


@pytest.mark.parametrize("way", ["https", "port", "git", "ssh", "scp"])
class TestWhereItGoes:
    @pytest.mark.parametrize("host", NEVER + HERE + INSIDE)
    def test_a_team_stays_outside(self, world, runner, host, way):
        with bind(scope_of(world)), pytest.raises(SourceError) as refused:
            SourceManager().clone_git(address(host, way), Path("/srv/x"))

        assert refused.value.coded.code == "source.host_not_for_team"
        assert remote_calls(runner) == []
        assert "administrator" in refused.value.details

    @pytest.mark.parametrize("host", NEVER + HERE)
    def test_nobody_names_this_machine(self, world, runner, host, way):
        with pytest.raises(SourceError) as refused:
            SourceManager().remote_head(address(host, way), "main")

        assert refused.value.coded.code == "source.host_is_this_machine"
        assert remote_calls(runner) == []

    @pytest.mark.parametrize("host", INSIDE)
    def test_who_runs_the_server_deploys_from_its_network(self, world, runner, host, way):
        reads(runner, SourceManager(), address(host, way))

    @pytest.mark.parametrize("host", INSIDE + HERE)
    def test_what_is_deployed_keeps_updating(self, world, runner, host, way):
        source = address(host, way)
        set_source(world, SHOP, source)
        reads(runner, SourceManager(domain=SHOP), source)
        with bind(scope_of(world)):
            reads(runner, SourceManager(domain=SHOP), source)

    @pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.5"])
    def test_an_allowed_host_is_for_everybody(self, world, runner, monkeypatch, host, way):
        monkeypatch.setattr(outbound, "trusted_hosts", lambda config=None: frozenset({host}))
        with bind(scope_of(world)):
            reads(runner, SourceManager(), address(host, way))


def test_a_team_reaches_what_is_public(world, runner):
    with bind(scope_of(world)):
        reads(runner, SourceManager(), PUBLIC)

    (_, env) = remote_calls(runner)[-1]
    assert env["GIT_ALLOW_PROTOCOL"] == "http:https:ssh"
    assert "HostName=93.184.216.34" in env["GIT_SSH_COMMAND"]
    assert "HostKeyAlias=git.example.net" in env["GIT_SSH_COMMAND"]
    assert env["https_proxy"].startswith("http://noust:") and env["no_proxy"] == ""


def test_the_key_of_another_port_is_looked_up_as_ssh_does(world, runner):
    with bind(scope_of(world)):
        reads(runner, SourceManager(), "ssh://git@git.example.net:2222/a/b.git")

    assert "'HostKeyAlias=[git.example.net]:2222'" in remote_calls(runner)[-1][1]["GIT_SSH_COMMAND"]


def test_a_name_ssh_would_look_up_by_itself_is_refused_to_a_team(world, runner, monkeypatch):
    def nowhere(host: str) -> tuple[str, ...]:
        raise OSError("no such name")

    monkeypatch.setattr(outbound, "resolve_host", nowhere)
    with bind(scope_of(world)), pytest.raises(SourceError) as refused:
        SourceManager().remote_head("git@intranet-alias:a/b.git", "main")
    assert refused.value.coded.code == "source.host_unresolved"
    assert remote_calls(runner) == []
    reads(runner, SourceManager(), "git@intranet-alias:a/b.git")


def test_an_update_nobody_asks_for_stays_where_the_team_was(world, runner, monkeypatch):
    with bind(scope_of(world)):
        set_source(world, SHOP, PUBLIC)
    monkeypatch.setattr(outbound, "resolve_host", lambda host: ("10.0.0.5",))

    with pytest.raises(SourceError) as refused:
        SourceManager(domain=SHOP).remote_head(PUBLIC, "main")

    assert refused.value.coded.code == "source.host_not_for_team"
    assert remote_calls(runner) == []


def test_behind_a_proxy_redirects_of_a_team_are_not_followed(world, runner, monkeypatch):
    monkeypatch.setenv("https_proxy", "http://proxy.example.net:3128")
    with bind(scope_of(world)):
        reads(runner, SourceManager(), PUBLIC)

    env = remote_calls(runner)[-1][1]
    assert "https_proxy" not in env
    assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == (
        "http.followRedirects",
        "false",
    )


class TestTheProbeBeforeADeployment:
    def test_it_asks_the_same(self, world, runner):
        with bind(scope_of(world)), pytest.raises(SourceError) as refused:
            preflight.repository_unreachable(runner, GITEA)
        assert refused.value.coded.code == "source.host_not_for_team"
        assert remote_calls(runner) == []


def test_the_keys_of_the_server_are_not_in_an_error_to_a_team(world, runner, monkeypatch):
    from noust.core.exceptions import SSHError
    from noust.managers import source_manager

    def unusable(url: str, **kwargs: Any) -> None:
        raise SSHError("refused", details="ssh-ed25519 AAAA-THE-SERVERS")

    monkeypatch.setattr(source_manager, "ensure_ssh_setup", unusable)
    source = "git@git.example.net:acme/app.git"
    set_source(world, SHOP, source)

    with pytest.raises(SSHError):
        SourceManager(domain=SHOP).clone_git(source, Path("/srv/x"))
    with bind(scope_of(world)), pytest.raises(SourceError) as refused:
        SourceManager(domain=SHOP).clone_git(source, Path("/srv/x"))
    assert refused.value.coded.code == "source.server_key_refused"
    assert "AAAA" not in str(refused.value)


# -- with git itself ----------------------------------------------------------------------


class _Forge(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        server: Any = self.server
        server.asked.append((self.headers.get("Host"), self.path))
        if self.path.startswith("/moved"):
            self.send_response(302)
            self.send_header("Location", server.leads_to + "/info/refs?service=git-upload-pack")
            self.end_headers()
            return
        body = b"INTERNAL-ANSWER"
        self.send_response(500)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def forge() -> Iterator[Any]:
    server: Any = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Forge)
    server.asked, server.leads_to = [], ""
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.allow_subprocess
@pytest.mark.allow_sockets
class TestWithGit:
    """``forge.example`` is a public name whose server this is: only the judge is told so."""

    @pytest.fixture
    def names(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
        """What each name resolves to, one answer after another; the last stays."""
        answers: dict[str, list[str]] = {"forge.example": ["93.184.216.34"]}

        def resolve(host: str) -> tuple[str, ...]:
            given = answers.get(host, [host if host[0].isdigit() else "127.0.0.1"])
            return (given.pop(0) if len(given) > 1 else given[0],)

        real = outbound.dial
        monkeypatch.setattr(outbound, "resolve_host", resolve)
        monkeypatch.setattr(
            "noust.core.egress.dial",
            lambda addresses, port, timeout=None: real(
                ["127.0.0.1" if a == "93.184.216.34" else a for a in addresses], port, timeout
            ),
        )
        return answers

    def ask(self, world: World, forge: Any, path: str) -> SourceError:
        manager = SourceManager(runner=SubprocessRunner())
        with bind(scope_of(world)), pytest.raises(SourceError) as failed:
            manager.remote_head(f"http://forge.example:{forge.server_port}/{path}", "main")
        return failed.value

    def test_a_redirect_inside_is_not_followed(self, world, forge, names):
        forge.leads_to = f"http://localhost:{forge.server_port}/inner"

        error = self.ask(world, forge, "moved/app")

        assert error.coded.code == "source.host_not_for_team"
        assert [path for _, path in forge.asked] == ["/moved/app/info/refs?service=git-upload-pack"]

    def test_a_redirect_outside_is(self, world, forge, names):
        names["www.forge.example"] = ["93.184.216.34"]
        forge.leads_to = f"http://www.forge.example:{forge.server_port}/new/app"

        error = self.ask(world, forge, "moved/app")

        assert "INTERNAL-ANSWER" in (error.details or "") + (error.output or "")
        assert forge.asked[-1][1].startswith("/new/app/")

    def test_a_name_that_moves_inside_is_not_connected_to(self, world, forge, names):
        names["forge.example"] = ["93.184.216.34", "10.0.0.5"]

        error = self.ask(world, forge, "app")

        assert error.coded.code == "source.host_not_for_team"
        assert forge.asked == []

    def test_a_submodule_inside_is_not_connected_to(self, world, forge, names, tmp_path):
        repository = self.with_submodule(
            tmp_path / "a", f"http://127.0.0.1:{forge.server_port}/inner/lib"
        )
        with bind(scope_of(world)):
            set_source(world, SHOP, PUBLIC)

        with pytest.raises(SourceError) as failed:
            SourceManager(runner=SubprocessRunner(), domain=SHOP).update_submodules(repository)

        assert failed.value.coded.code == "source.host_not_for_team"
        assert forge.asked == []

    def test_a_submodule_of_the_metadata_service_is_for_nobody(self, world, names, tmp_path):
        repository = self.with_submodule(tmp_path / "a", "http://169.254.169.254/latest/lib")

        with pytest.raises(SourceError) as failed:
            SourceManager(runner=SubprocessRunner(), domain=SHOP).update_submodules(repository)

        assert failed.value.coded.code == "source.host_is_this_machine"

    def test_what_an_internal_host_answers_stays_inside(self, world, forge, names):
        source = f"http://127.0.0.1:{forge.server_port}/a/b"
        set_source(world, SHOP, source)

        with pytest.raises(SourceError) as failed:
            SourceManager(runner=SubprocessRunner(), domain=SHOP).remote_head(source, "main")

        assert forge.asked, "the deployed source is asked"
        assert "INTERNAL-ANSWER" not in str(failed.value) + (failed.value.output or "")
        assert "500" in str(failed.value)

    def test_why_a_host_did_not_answer_is_said(self, world, names, forge):
        forge.shutdown()
        forge.server_close()

        error = self.ask(world, forge, "app")

        assert f"Failed to connect to forge.example port {forge.server_port}" in str(error)

    @staticmethod
    def with_submodule(path: Path, url: str) -> Path:
        path.mkdir()
        run = SubprocessRunner().run
        git = ["git", "-C", str(path), "-c", "user.name=a", "-c", "user.email=a@example.com"]
        run([*git, "init", "-q"], timeout=30, check=True)
        (path / ".gitmodules").write_text(f'[submodule "lib"]\n\tpath = lib\n\turl = {url}\n')
        run([*git, "add", ".gitmodules"], timeout=30, check=True)
        link = f"160000,{'a' * 40},lib"
        run([*git, "update-index", "--add", "--cacheinfo", link], timeout=30, check=True)
        run([*git, "commit", "-qm", "one"], timeout=30, check=True)
        return path


class TestThroughTheCentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    def test_the_server_answers_as_it_does_here(self, world, bridge, runner):
        here = world.client.post(
            "/api/apps/inspect", headers=world.as_("alice"), json={"source": GITEA}
        )
        reached, there = bridge("alice", "POST", "/api/apps/inspect", json={"source": GITEA})

        assert (reached, there.status_code) == (True, here.status_code), there.text
        assert there.json()["coded"]["code"] == "source.host_not_for_team"
        assert remote_calls(runner) == []

    @pytest.mark.parametrize(("who", "refused"), [("alice", True), ("admin", False)])
    def test_a_central_that_names_no_permission_over_the_server_is_heard_the_same(
        self, world, bridge, runner, who, refused
    ):
        """A central of 4.1 to 4.3 names what the person may do, not what they may do to the server."""
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            reached, there = bridge(who, "POST", "/api/apps/inspect", json={"source": GITEA})

        assert reached
        assert (there.json()["coded"]["code"] == "source.host_not_for_team") is refused
        assert bool(remote_calls(runner)) is not refused


# -- the next one ---------------------------------------------------------------------------


ROOT = Path(noust.__file__).parent

#: Who runs git against a remote by itself, and why it needs no way.
OWN_GIT = {
    "managers/source_manager.py": "the one place: SourceManager._git opens the way",
    "deployers/helpers/preflight.py": "the probe, which opens the way itself",
    "pushdeploy/source.py": "a push repository, a directory of this server",
}

#: Who makes a SourceManager with no application, and why whoever asks is enough.
NO_APPLICATION = {
    "cli/commands/webapp.py:_newest_followed_tag": "the command line, before the application exists",
    "deployers/compose_adopt.py:plan_adoption": "reads a checkout that is already there",
    "deployers/compose_adopt.py:adopt": "reads a checkout that is already there",
    "deployers/inspect.py:_inspect_directory": "a directory of this server",
    "deployers/inspect.py:_inspect_git": "an inspection: the request of whoever asks",
    "deployers/inspect.py:_inspect_archive": "an inspection: the request of whoever asks",
    "deployers/lifecycle.py:_cache_branch": "reads a checkout that is already there",
    "deployers/source_change.py:plan_change": "a new address, judged as whoever sets it",
    "deployers/workspaces.py:inspect_workspaces": "an inspection: the request of whoever asks",
    "managers/name_migration.py:branches": "reads a checkout that is already there",
    "managers/restored_checkout.py:_put_on": "a checkout that is already there, asked only what it has",
    "managers/runtimes.py:source_manager": "archives of runtimes, which are not git",
}


def _calls() -> Iterator[tuple[str, ast.Call]]:
    """Every call, named ``path:function`` after the function that makes it."""
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    yield f"{path.relative_to(ROOT).as_posix()}:{function.name}", node


def test_git_is_run_against_a_remote_in_one_place() -> None:
    found = set()
    for path in sorted(ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.List | ast.Tuple):
                continue
            words = [item.value for item in node.elts if isinstance(item, ast.Constant)]
            direct = words[:1] == ["git"]
            if (direct or "ls-remote" in words) and {"clone", "fetch", "ls-remote", "pull"} & set(
                words
            ):
                found.add(path.relative_to(ROOT).as_posix())
    assert found - {"core/runner.py"} <= set(OWN_GIT), "git goes through SourceManager._git"


def test_who_fetches_for_an_application_says_which() -> None:
    nameless = {
        path
        for path, call in _calls()
        if getattr(call.func, "id", "") == "SourceManager"
        and "domain" not in {keyword.arg for keyword in call.keywords}
    }
    assert nameless == set(NO_APPLICATION)


def test_every_command_result_of_a_way_is_read() -> None:
    """The fake of a runner answers as git does, so this holds what ``read`` is given."""
    way = source_reach.Way(level=source_reach.Level.TEAM, url=None, domain=None, internal=True)
    failed = CommandResult(argv=("git",), exit_code=1, stderr="remote: secret\nfatal: no\n")

    assert way.read(failed).stderr == "fatal: no\n"
