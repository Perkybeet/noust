# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A Compose stack starts from the model that was judged, never from the files of its tree.

Every way of starting a stack gives Compose the model its own process judged, written for root alone
outside the tree; a judgement that refuses leaves no model, and nothing starts from one of before.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from jinja2 import Environment, PackageLoader

from noust.core import compose_acceptance, paths
from noust.core.exceptions import StartHeldBackError
from noust.core.runner import CommandResult, FakeRunner
from noust.core.store import App, AppType, NoustStore
from noust.deployers import compose_gate, compose_upgrade
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import compose_model, compose_privileges, compose_stop
from noust.deployers.helpers.compose_guard import inspect_compose
from tests.support.compose_gate_rig import (  # noqa: F401
    Machine,
    machine,
    make_stack,
    store,
    unit_of,
    units,
)

# ruff: noqa: F811

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"
DOMAIN = "stack.example.com"
PROJECT = "stack-example-com"

#: What starts, creates or runs a container of a stack.
STARTS = {"up", "create", "start", "run", "restart"}

#: The commands that start something of a stack and are not given the judged model, each with why.
#: The count is how many there are in the module: one more is a start that reads the tree again.
NOT_FROM_THE_MODEL: dict[str, tuple[int, str]] = {
    "core/docker/compose_documents.py": (1, "a rehearsal (--dry-run) of a pasted document"),
    "core/docker/probes.py": (1, "the declaration of that rehearsal as a read-only probe"),
    "deployers/compose_adopt.py": (1, "the rehearsal (--dry-run) that proves a stack it adopts"),
    "deployers/docker_compose.py": (1, "the command an update reports, which is never run"),
    "managers/database/instance_supervisor.py": (2, "Noust's own engines, from a file it renders"),
    "managers/stack_databases.py": (1, "a host that is not the deployer of a stack's tree"),
}


def _starts_without_the_model(path: Path) -> int:
    """Count the commands of a module that start something of a stack from a file of its own."""
    found = 0
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            words = {a.value for a in node.args[:2] if isinstance(a, ast.Constant)}
            if name == "_compose" and words & STARTS:
                found += 1
        elif isinstance(node, ast.List | ast.Tuple):
            words_in = [e.value for e in node.elts if isinstance(e, ast.Constant)]
            spelled = "compose" in words_in and bool(STARTS & set(words_in))
            arguments = bool(words_in) and words_in[0] in STARTS and "-d" in words_in
            if spelled or arguments:
                found += 1
    return found


class TestEveryStartReadsTheModel:
    def test_no_command_that_starts_a_stack_is_built_from_the_files_of_its_tree(self) -> None:
        found = {
            str(path.relative_to(SRC)): count
            for path in sorted(SRC.rglob("*.py"))
            if path.name != "compose_model.py" and (count := _starts_without_the_model(path))
        }

        assert found == {module: count for module, (count, _why) in NOT_FROM_THE_MODEL.items()}

    @pytest.mark.parametrize(
        "module", ["core/docker/compose_documents.py", "deployers/compose_adopt.py"]
    )
    def test_what_is_let_through_as_a_rehearsal_is_one(self, module: str) -> None:
        assert "--dry-run" in (SRC / module).read_text(encoding="utf-8")


def _render(**extra: Any) -> str:
    jinja = Environment(  # noqa: S701 - a unit file is not HTML
        loader=PackageLoader("noust", "templates/systemd"), trim_blocks=True, lstrip_blocks=True
    )
    return jinja.get_template("docker-compose.service.j2").render(
        name=PROJECT,
        description=f"Docker Compose app: {DOMAIN}",
        working_directory=f"/var/www/apps/{PROJECT}",
        environment={},
        compose_file=None,
        **extra,
    )


GATE = compose_privileges.unit_gate("/usr/bin/noust", DOMAIN, PROJECT)


class TestTheUnit:
    def test_with_the_gate_it_starts_and_rebuilds_from_the_model_the_gate_writes(self) -> None:
        up = compose_model.unit_command(PROJECT, "up", "-d")
        unit = _render(compose_project=PROJECT, gate=GATE, start_command=up).splitlines()

        assert unit.index(f"ExecStartPre={GATE}") < unit.index(f"ExecStart={up} --remove-orphans")
        assert [line for line in unit if line.startswith("ExecReload=")] == [
            f"ExecReload={GATE}",
            f"ExecReload={up} --remove-orphans --build",
        ]
        assert f"-f {paths.compose_models_dir()}/{PROJECT}.json" in up
        assert f"--env-file {paths.compose_models_dir()}/{PROJECT}.env" in up
        assert "--project-directory ." in up

    def test_the_upgrade_writes_the_lines_the_template_writes(self) -> None:
        by_name = f"/usr/bin/env -u COMPOSE_FILE /usr/bin/docker compose -p {PROJECT} --env-file /dev/null down"
        before = _render(compose_project=PROJECT, gate=GATE, stop_command=by_name)
        written = _render(
            compose_project=PROJECT,
            gate=GATE,
            stop_command=by_name,
            **compose_model.unit_commands(PROJECT),
        )

        once = compose_upgrade.starting_from_model(before)

        assert once == written
        assert compose_upgrade.starting_from_model(once) == written

    def test_a_unit_without_the_gate_has_nothing_that_writes_a_model_and_reads_its_files(
        self,
    ) -> None:
        text = _render(compose_project=PROJECT)

        assert compose_upgrade.starting_from_model(text) == text
        assert f"ExecStart=/usr/bin/docker compose -p {PROJECT} up -d --remove-orphans" in text

    def test_a_model_path_a_unit_line_cannot_carry_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(paths, "COMPOSE_MODELS_DIR", tmp_path / "with space")

        with pytest.raises(ValueError):
            compose_model.unit_command(PROJECT, "up", "-d")


class TestTheStop:
    def test_the_unit_stops_from_the_model_and_then_by_the_name_whatever_that_left(self) -> None:
        by_name = f"/usr/bin/env -u COMPOSE_FILE /usr/bin/docker compose -p {PROJECT} --env-file /dev/null down"
        unit = _render(
            compose_project=PROJECT,
            gate=GATE,
            stop_command=by_name,
            **compose_model.unit_commands(PROJECT),
        ).splitlines()

        assert [line for line in unit if line.startswith("ExecStop=")] == [
            f"ExecStop=-{compose_model.stop_unit_command(PROJECT)}",
            f"ExecStop={by_name}",
        ]
        assert f"-f {compose_model.stop_path(PROJECT)} " in compose_model.stop_unit_command(PROJECT)

    def test_a_model_without_a_provider_is_kept_as_the_copy_it_stops_from(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))

        compose_model.write(deployer, _model("/srv/data"))

        kept = compose_model.stop_path(PROJECT)
        assert json.loads(kept.read_text()) == _model("/srv/data")
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600

    def test_a_model_with_a_provider_stops_by_the_name_alone(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.write(deployer, _model("/srv/data"))
        provided = _model("/srv/data")
        # Compose runs it on down too, and a relative path finds it in the tree.
        provided["services"]["db"] = {"provider": {"type": "./provider.sh"}}

        compose_model.write(deployer, provided)

        assert not compose_model.stop_path(PROJECT).exists()
        assert compose_model.stop_argv(deployer, PROJECT, "down") is None
        assert compose_model.model_path(PROJECT).exists()

    def test_a_stack_is_stopped_from_its_model_first_and_by_its_name_after(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.write(deployer, _model("/srv/data"))

        compose_stop.run(deployer, "stop", "web")

        stops = [c for c in deployer.runner.calls if c[:2] == ("docker", "compose")]
        assert stops[0][stops[0].index("-f") + 1] == str(compose_model.stop_path(PROJECT))
        assert stops[0][-2:] == ("stop", "web")
        assert stops[1] == (
            "docker",
            "compose",
            "-p",
            PROJECT,
            "--env-file",
            "/dev/null",
            "stop",
            "web",
        )

    def test_a_stop_from_the_model_that_fails_is_still_stopped_by_its_name(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.write(deployer, _model("/srv/data"))
        deployer.runner.script(["docker", "compose", "-p", PROJECT, "-f"], exit_code=1, stderr="no")

        result = compose_stop.run(deployer, "down")

        assert result.success
        assert deployer.runner.calls[-1][-3:] == ("--env-file", "/dev/null", "down")

    def test_without_a_model_a_stack_is_stopped_by_its_name_alone(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))

        compose_stop.run(deployer, "down")

        assert [c for c in deployer.runner.calls if c[:2] == ("docker", "compose")] == [
            ("docker", "compose", "-p", PROJECT, "--env-file", "/dev/null", "down")
        ]

    def test_a_refused_judgement_leaves_nothing_to_stop_from(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.write(deployer, _model("/srv/data"))

        compose_model.forget(PROJECT)

        assert not compose_model.stop_path(PROJECT).exists()


class TestWhereTheModelIsKept:
    def test_outside_every_directory_that_is_copied_or_exported(self) -> None:
        # The module as a server loads it, not as this suite redirects it.
        spec = importlib.util.spec_from_file_location("fresh_paths", SRC / "core" / "paths.py")
        assert spec is not None and spec.loader is not None
        fresh = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = fresh
        try:
            spec.loader.exec_module(fresh)
        finally:
            del sys.modules[spec.name]

        kept = fresh.COMPOSE_MODELS_DIR
        for copied in (fresh.STATE_DIR, fresh.CONFIG_DIR, fresh.BACKUP_DIR, fresh.LOG_DIR):
            assert kept != copied and copied not in kept.parents and kept not in copied.parents
        container = fresh.data_layout(Path("/data"))
        assert Path("/data/compose-models") not in container.all()

    def test_root_alone_reads_it(self, tmp_path: Path, store: NoustStore) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.keep(deployer, _model("/srv/data"))

        target = compose_model.write(deployer, _model("/srv/data"))

        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert stat.S_IMODE(compose_model.env_path(PROJECT).stat().st_mode) == 0o600
        assert stat.S_IMODE(paths.compose_models_dir().stat().st_mode) == 0o700
        assert deployer.app_path not in target.parents

    def test_taking_the_application_down_for_good_removes_it(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.write(deployer, _model("/srv/data"))

        compose_stop.take_down(deployer, "down", "--remove-orphans")

        assert not compose_model.model_path(PROJECT).exists()
        assert not compose_model.stop_path(PROJECT).exists()
        assert not compose_model.env_path(PROJECT).exists()


def _model(source: str) -> dict[str, Any]:
    return {
        "name": PROJECT,
        "services": {
            "web": {
                "image": "nginx",
                "volumes": [{"type": "bind", "source": source, "target": "/data"}],
            }
        },
    }


class _Compose(FakeRunner):
    """Compose that resolves the stack to ``printed``, which a test changes between two questions."""

    def __init__(self, printed: dict[str, Any] | None) -> None:
        super().__init__()
        self.printed = printed

    def _lookup(self, argv: Any, user: str | None = None, env: Any = None) -> CommandResult:
        result = super()._lookup(argv, user, env)
        if "config" in result.argv:
            if self.printed is None:
                return CommandResult(result.argv, 1, "", "invalid compose project")
            return CommandResult(result.argv, 0, json.dumps(self.printed), "")
        return result


def _deployer(
    tmp_path: Path,
    store: NoustStore,
    printed: dict[str, Any] | None,
    runner: FakeRunner | None = None,
) -> Any:
    app = tmp_path / PROJECT
    app.mkdir(exist_ok=True)
    (app / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: nginx\n    volumes:\n      - ${DATA:-./data}:/data\n"
    )
    deployer = DockerComposeDeployer(runner=runner or _Compose(printed))
    deployer.configure(DOMAIN, "src", app_path=app)
    deployer.store = store
    deployer._stored_project = PROJECT
    deployer._discover_compose_file()
    return deployer


def _accepted(deployer: Any, printed: dict[str, Any]) -> None:
    findings = inspect_compose(printed, deployer.app_path)
    compose_acceptance.record(
        DOMAIN, [findings.keys[s] for s in findings.refused], source="deploy", store=deployer.store
    )


def _file_given(command: list[str]) -> Path:
    return Path(command[command.index("-f") + 1])


class TestWhatStarts:
    def test_compose_is_given_the_model_that_was_judged_and_nothing_of_the_tree(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model(str(tmp_path / PROJECT / "data")))
        _accepted(deployer, _model(str(tmp_path / PROJECT / "data")))

        command = compose_model.argv(deployer, "up", "-d")

        assert _file_given(command) == compose_model.model_path(PROJECT)
        assert command[command.index("--project-directory") + 1] == str(deployer.app_path)
        assert command[command.index("--env-file") + 1] == str(compose_model.env_path(PROJECT))
        assert json.loads(compose_model.model_path(PROJECT).read_text()) == _model(
            str(tmp_path / PROJECT / "data")
        )

    def test_what_the_tree_says_after_the_judgement_is_not_what_starts(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        judged = _model(str(tmp_path / PROJECT / "data"))
        deployer = _deployer(tmp_path, store, judged)
        _accepted(deployer, judged)
        assert compose_gate.judge(deployer).allowed
        # A container of the stack rewrites its tree between the judgement and the start.
        deployer.runner.printed = _model("/")

        command = compose_model.argv(deployer, "up", "-d")

        assert json.loads(_file_given(command).read_text()) == judged

    def test_a_judgement_that_refuses_leaves_no_model_to_start_from(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model(str(tmp_path / PROJECT / "data")))
        _accepted(deployer, _model(str(tmp_path / PROJECT / "data")))
        compose_model.argv(deployer, "up", "-d")
        deployer.runner.printed = _model("/")

        assert not compose_gate.judge(deployer).allowed
        with pytest.raises(StartHeldBackError, match="was not started"):
            compose_model.argv(deployer, "up", "-d")

    def test_a_stack_compose_cannot_resolve_does_not_start(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, None)
        _accepted(deployer, _model(str(tmp_path / PROJECT / "data")))

        with pytest.raises(StartHeldBackError) as caught:
            compose_model.argv(deployer, "up", "-d")

        assert "invalid compose project" in caught.value.details
        assert not compose_model.model_path(PROJECT).exists()

    def test_the_way_back_of_an_update_is_judged_again_and_not_given_the_update_s_model(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        before = _model(str(tmp_path / PROJECT / "data"))
        deployer = _deployer(tmp_path, store, before)
        _accepted(deployer, before)
        compose_model.keep(deployer, _model(str(tmp_path / PROJECT / "update")))

        compose_model.clear(deployer)
        command = compose_model.argv(deployer, "up", "-d", "--no-build")

        assert json.loads(_file_given(command).read_text()) == before


class TestTheGateOfTheUnit:
    def test_taking_the_gate_out_removes_the_model_nothing_starts_from(
        self, tmp_path: Path, store: NoustStore, units: Path, machine: Machine
    ) -> None:
        make_stack(tmp_path, store, units, machine, DOMAIN)
        compose_upgrade.bring_up_to_date(store=store, runner=machine)
        app = store.get_app(DOMAIN)
        assert app is not None and app.compose_project
        project = app.compose_project
        paths.compose_models_dir().mkdir(parents=True, exist_ok=True)
        for kept in (compose_model.model_path(project), compose_model.env_path(project)):
            kept.write_text("{}")

        compose_upgrade.remove_gates(store=store, runner=machine)

        assert not compose_model.model_path(project).exists()
        assert not compose_model.env_path(project).exists()

    def test_a_start_it_lets_through_has_the_model_written_by_the_judgement(
        self, tmp_path: Path, store: NoustStore, units: Path, machine: Machine
    ) -> None:
        app = make_stack(tmp_path, store, units, machine, DOMAIN)
        compose_upgrade.bring_up_to_date(store=store, runner=machine)

        outcome = compose_gate.judge_from_unit(
            DOMAIN, directory=Path(app.app_path or ""), compose_file=None, profiles=[],
            project=PROJECT, runner=machine,
        )  # fmt: skip

        assert outcome.allowed
        written = json.loads(compose_model.model_path(PROJECT).read_text())
        assert written == machine.model_of(str(Path(app.app_path or "") / "docker-compose.yml"))

    def test_a_start_it_holds_back_removes_the_model_of_before(
        self, tmp_path: Path, store: NoustStore, units: Path, machine: Machine
    ) -> None:
        app = make_stack(tmp_path, store, units, machine, DOMAIN)
        compose_upgrade.bring_up_to_date(store=store, runner=machine)
        tree = Path(app.app_path or "")
        compose_gate.judge_from_unit(
            DOMAIN, directory=tree, compose_file=None, profiles=[], project=PROJECT, runner=machine
        )
        assert compose_model.model_path(PROJECT).exists()
        (tree / ".env").write_text("DATA=/\n")

        outcome = compose_gate.judge_from_unit(
            DOMAIN, directory=tree, compose_file=None, profiles=[], project=PROJECT, runner=machine
        )

        assert not outcome.allowed
        assert not compose_model.model_path(PROJECT).exists()


class TestProfiles:
    def test_the_model_has_every_profile_and_the_start_the_stack_s_own(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model(str(tmp_path / PROJECT / "data")))
        deployer.compose_profiles = ["workers"]
        _accepted(deployer, _model(str(tmp_path / PROJECT / "data")))

        first, second = compose_privileges.resolve_commands(deployer)
        command = compose_model.argv(deployer, "up", "-d")

        assert first[first.index("--profile") + 1] == "*"
        assert second[second.index("--profile") + 1] == "workers"
        assert command[command.index("--profile") + 1] == "workers"
        assert compose_model.env_path(PROJECT).read_text() == "COMPOSE_PROFILES=workers\n"

    def test_the_profiles_its_env_names_are_the_ones_it_starts_with(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model(str(tmp_path / PROJECT / "data")))
        (deployer.app_path / ".env").write_text("COMPOSE_PROFILES=web,jobs\n")
        _accepted(deployer, _model(str(tmp_path / PROJECT / "data")))

        command = compose_model.argv(deployer, "up", "-d")

        assert [command[i + 1] for i, word in enumerate(command) if word == "--profile"] == [
            "web",
            "jobs",
        ]
        assert compose_model.env_path(PROJECT).read_text() == "COMPOSE_PROFILES=web,jobs\n"

    def test_the_unit_names_the_same_profiles_the_model_starts_with(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _deployer(tmp_path, store, _model(str(tmp_path / PROJECT / "data")))
        deployer.compose_profiles = ["workers"]
        written: dict[str, Any] = {}

        class Units:
            def create_service(self, **kwargs: Any) -> None:
                written.update(kwargs)

        deployer._units = lambda: Units()
        deployer._create_systemd_service(project=PROJECT)

        assert written["environment"]["COMPOSE_PROFILES"] == ",".join(
            compose_model.active_profiles(deployer)
        )
        assert written["start_command"] == compose_model.unit_command(PROJECT, "up", "-d")


class _Hashes(FakeRunner):
    """Compose's hash of each service of the model, and the hash each running container was made with."""

    def __init__(self, from_model: dict[str, str], running: dict[str, str]) -> None:
        super().__init__()
        self.from_model = from_model
        self.running = running

    def _lookup(self, argv: Any, user: str | None = None, env: Any = None) -> CommandResult:
        result = super()._lookup(argv, user, env)
        words = result.argv
        if "--hash" in words:
            said = "\n".join(f"{s} {h}" for s, h in self.from_model.items())
            return CommandResult(words, 0, said, "")
        if "config" in words:
            return CommandResult(words, 0, json.dumps(_model("/srv/data")), "")
        if words[:2] == ("docker", "ps"):
            rows = (
                json.dumps({"project": PROJECT, "service": s, "oneoff": "False", "hash": h})
                for s, h in self.running.items()
            )
            return CommandResult(words, 0, "\n".join(rows), "")
        return result


class TestWhatTheFirstStartFromTheModelRecreates:
    def _deployer(self, tmp_path: Path, store: NoustStore, runner: FakeRunner) -> Any:
        return _deployer(tmp_path, store, None, runner)

    def test_the_services_whose_hash_differs_are_named(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        runner = _Hashes({"web": "b", "db": "same"}, {"web": "a", "db": "same"})
        deployer = self._deployer(tmp_path, store, runner)

        assert compose_model.recreated_by_the_model(deployer, PROJECT) == ["web"]
        assert not list(paths.compose_models_dir().glob("*forecast*"))

    def test_a_compose_that_hashes_both_alike_says_nothing(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        runner = _Hashes({"web": "a"}, {"web": "a"})

        assert (
            compose_model.recreated_by_the_model(self._deployer(tmp_path, store, runner), PROJECT)
            == []
        )

    def test_health_names_them_until_the_model_is_written_for_a_start(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        store.create_app(
            App(
                domain=DOMAIN,
                app_type=AppType.DOCKER_COMPOSE.value,
                source="src",
                app_path=str(tmp_path),
            )
        )
        deployer = _deployer(tmp_path, store, _model("/srv/data"))
        compose_model.note_recreated(deployer, PROJECT, ["web", "worker"])

        everything = compose_upgrade.attention(store=store, runner=_Compose(None))
        said = [line for line in everything if line.startswith(DOMAIN)]
        assert said and "web, worker" in said[0] and f"noust restart {DOMAIN}" in said[0]

        compose_model.write(deployer, _model("/srv/data"))

        assert compose_model.recreations() == {}

    def test_the_pass_that_makes_a_unit_start_from_the_model_notes_them(
        self, tmp_path: Path, store: NoustStore, units: Path, machine: Machine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        make_stack(tmp_path, store, units, machine, DOMAIN)
        monkeypatch.setattr(compose_model, "recreated_by_the_model", lambda *a, **k: ["web"])

        compose_upgrade.bring_up_to_date(store=store, runner=machine)
        assert compose_model.recreations() == {DOMAIN: ["web"]}
        assert "--project-directory ." in unit_of(units, DOMAIN)
        compose_model.forecast_path(PROJECT).unlink()

        # A unit that already starts from the model is not asked again.
        compose_upgrade.bring_up_to_date(store=store, runner=machine)

        assert compose_model.recreations() == {}
