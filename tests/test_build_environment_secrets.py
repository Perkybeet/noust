# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a build is given is what its record is scrubbed of.

A build prints what it was given: a script that echoes a variable, a framework that shows its
configuration when it fails. The deployment's log, its failure and the log of the job that runs it
are read by whoever may see the application, so every secret the build received is out of all of
them: one only the build is given, one made of a shared variable or of a secret manager's value
whatever its name here, and one that changed as the deployment started.
"""

# The harnesses of each type are imported rather than replicated.
# ruff: noqa: F811

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from noust.core.config import REDACTED
from noust.core.exceptions import NoustError
from noust.core.redact import Scrubber, keep_out_of_logs
from noust.core.runner import FakeRunner
from noust.core.store import NoustStore
from noust.core.variables.model import SERVER
from noust.core.variables.providers import ProviderRegistry
from noust.core.variables.store import VariableStore
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import deployment_variables
from noust.deployers.helpers.app_env import write_app_env
from tests.support import docker_compose_sites
from tests.support.docker_compose_sites import certs, stack, web  # noqa: F401
from tests.support.release_pipeline import (
    DOMAIN,
    deploy_new,
    git,
    machine,
    node_tree,
    root,
    store,
    update,
)

#: The fixtures this module uses by name (pytest finds them in the module's namespace).
FIXTURES = (git, machine, root, store)

NEW_LOCK = '{"name": "app", "lockfileVersion": 3, "packages": {"x": {}}}\n'
BEFORE, AFTER = "plain-words-one", "plain-words-two"


def said_by(store: NoustStore, domain: str = DOMAIN) -> str:
    """
    Args:
        store: The store.
        domain: The application.

    Returns:
        What its last deployment left: the log's file and the row's failure.
    """
    last = store.list_deployments(domain, limit=1)[0]
    return Path(last.log_path or "").read_text() + str(last.error)


class TestAnApplicationThatRunsAProcess:
    @pytest.fixture(autouse=True)
    def deployed(
        self, tmp_path: Path, root: Path, store: NoustStore, machine: SimpleNamespace
    ) -> None:
        machine.git.publish(node_tree(tmp_path / "v1"))
        deploy_new(root, machine)
        machine.git.publish(node_tree(tmp_path / "v2", server="//2\n", lockfile=NEW_LOCK))

    def variables(self, store: NoustStore, **given: object) -> None:
        app = store.get_app(DOMAIN)
        assert app is not None
        write_app_env(app, **given)  # type: ignore[arg-type]

    def updated(
        self,
        value: str,
        store: NoustStore,
        machine: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> str:
        """Update the application with an install that prints a value; what it left, and the job's."""
        machine.runner.script(["npm", "ci"], stdout=f"config: KIT={value}\nmode: on\n")
        job = Scrubber()
        with job.learning():
            update(machine, monkeypatch)
        said = said_by(store)
        assert "config: KIT=" in said and "mode: on" in said
        assert (value in said) == (value in job.scrub(value))
        return said

    @pytest.mark.parametrize("audience", ["build", "both"])
    @pytest.mark.parametrize(("shared", "mark"), [("KIT", True), ("KIT_TOKEN", None)])
    def test_a_shared_secret_is_one_whatever_it_is_called_here(
        self,
        shared: str,
        mark: bool | None,
        audience: str,
        store: NoustStore,
        machine: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        VariableStore(store).set(SERVER, 0, shared, BEFORE, secret=mark)
        self.variables(
            store, values={"KIT": f"{{{{server.{shared}}}}}"}, audience={"KIT": audience}
        )

        said = self.updated(BEFORE, store, machine, monkeypatch)

        assert BEFORE not in said and f"KIT={REDACTED}" in said

    @pytest.mark.parametrize("audience", ["build", "both"])
    def test_one_that_changed_is_out_of_the_record_of_the_deployment_that_takes_it(
        self,
        audience: str,
        store: NoustStore,
        machine: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        VariableStore(store).set(SERVER, 0, "KIT", BEFORE, secret=True)
        self.variables(store, values={"KIT": "{{server.KIT}}"}, audience={"KIT": audience})
        VariableStore(store).set(SERVER, 0, "KIT", AFTER, secret=True)

        said = self.updated(AFTER, store, machine, monkeypatch)

        assert AFTER not in said

    @pytest.mark.parametrize("printed", [BEFORE, f"https://kit.example.com/{BEFORE}/simple"])
    def test_inside_a_longer_value_it_is_taken_out_alone_and_with_the_rest(
        self,
        printed: str,
        store: NoustStore,
        machine: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        VariableStore(store).set(SERVER, 0, "KIT", BEFORE, secret=True)
        self.variables(store, values={"KIT": "https://kit.example.com/{{server.KIT}}/simple"})

        said = self.updated(printed, store, machine, monkeypatch)

        assert BEFORE not in said

    def test_one_reached_through_another_shared_variable_is_still_one(
        self, store: NoustStore, machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        VariableStore(store).set(SERVER, 0, "INNER", BEFORE, secret=True)
        VariableStore(store).set(SERVER, 0, "OUTER", "{{server.INNER}}", secret=False)
        self.variables(store, values={"KIT": "{{server.OUTER}}"}, audience={"KIT": "build"})
        store.set_env_secret_marks(DOMAIN, {"KIT": False})

        assert BEFORE not in self.updated(BEFORE, store, machine, monkeypatch)

    def test_the_failure_of_a_build_does_not_say_it(
        self, store: NoustStore, machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        VariableStore(store).set(SERVER, 0, "KIT", BEFORE, secret=True)
        self.variables(store, values={"KIT": "{{server.KIT}}"}, audience={"KIT": "build"})
        VariableStore(store).set(SERVER, 0, "KIT", AFTER, secret=True)
        machine.runner.script(["npm", "ci"], exit_code=1, stderr=f"bad kit:\n{AFTER}\n")
        job = Scrubber()

        with job.learning(), pytest.raises(NoustError) as raised:
            update(machine, monkeypatch)

        said = said_by(store)
        assert "bad kit" in said and AFTER not in said
        assert AFTER not in job.scrub(f"{raised.value} {raised.value.details}")

    def test_what_a_secret_manager_gives_now_is_out_of_it_too(
        self, store: NoustStore, machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        given = [BEFORE]
        monkeypatch.setattr(ProviderRegistry, "fetch", lambda self, *a, **k: given[0])
        self.variables(store, values={"KIT": "{{secret:vault/kit}}"})
        given[0] = AFTER

        said = self.updated(AFTER, store, machine, monkeypatch)

        assert AFTER not in said

    def test_a_variable_only_the_build_is_given_is_a_secret_unless_it_is_said_not_to_be(
        self,
        tmp_path: Path,
        store: NoustStore,
        machine: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.variables(store, values={"KIT": BEFORE}, audience={"KIT": "build"})
        assert BEFORE not in self.updated(BEFORE, store, machine, monkeypatch)

        store.set_env_secret_marks(DOMAIN, {"KIT": False})
        machine.git.publish(node_tree(tmp_path / "v3", server="//3\n"))
        assert BEFORE in self.updated(BEFORE, store, machine, monkeypatch)

    def test_what_is_not_a_secret_is_still_read(
        self, store: NoustStore, machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        VariableStore(store).set(SERVER, 0, "KIT", BEFORE)
        self.variables(store, values={"KIT": "{{server.KIT}}", "PLAIN": "{{app.URL}}"})

        assert BEFORE in self.updated(BEFORE, store, machine, monkeypatch)


class TestAStack:
    store = staticmethod(docker_compose_sites.store)
    root = staticmethod(docker_compose_sites.root)

    def test_its_first_deployment_has_no_row_yet_and_says_none(
        self, stack: DockerComposeDeployer, root: Path, runner: FakeRunner, store: NoustStore
    ) -> None:
        VariableStore(store).set(SERVER, 0, "KIT", BEFORE, secret=True)
        stack.configure(
            docker_compose_sites.DOMAIN,
            "https://example.com/proggest.git",
            app_path=root,
            env_vars={"KIT": "{{server.KIT}}"},
            env_audience={"KIT": "build"},
        )
        stack.deploy_target = SimpleNamespace(undo_fetch=lambda fs, log: None)  # type: ignore[assignment]
        runner.script(["docker", "compose"], stdout=f"#5 KIT={BEFORE}\n")
        job = Scrubber()

        with job.learning():
            stack.deploy()

        assert BEFORE not in said_by(store, docker_compose_sites.DOMAIN)
        assert BEFORE not in job.scrub(BEFORE)


class TestTheOnePlace:
    def test_a_build_environment_always_says_what_to_keep_out(self) -> None:
        with pytest.raises(TypeError):
            deployment_variables.BuildEnvironment(extra={"KIT": BEFORE})  # type: ignore[call-arg]

    def test_only_the_module_that_decides_it_makes_one_with_something_in_it(self) -> None:
        """Another maker would give a build variables nobody keeps out of its record."""
        source = Path(deployment_variables.__file__).parents[2]
        makers = {
            path.relative_to(source).as_posix()
            for path in source.rglob("*.py")
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "BuildEnvironment"
        }
        assert makers == {"deployers/helpers/deployment_variables.py"}

    def test_outside_a_record_there_is_nothing_to_tell(self) -> None:
        keep_out_of_logs([BEFORE])

    def test_every_open_record_learns_it_and_a_closed_one_does_not(self) -> None:
        job, recording, closed = Scrubber(), Scrubber(), Scrubber()
        with closed.learning():
            pass
        with job.learning(), recording.learning():
            keep_out_of_logs([BEFORE])

        assert [s.scrub(BEFORE) for s in (job, recording, closed)] == [REDACTED, REDACTED, BEFORE]
