# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The command of a unit is one program, named by its path, whoever wrote the command.

systemd reads more than a program in an ``Exec*=`` line: signs in front of it that change the
account it runs as, a second command after a semicolon, the next line of the unit after a
backslash. What an application runs as is its unit's ``User=``, so a command from a repository, a
person or the store goes into a unit through ``unit_command`` and nothing else. The second half of
this file reads the templates and the syntax tree: a unit, or a directive, that is written another
way fails here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from noust.core.app_process_store import ProcessRecord
from noust.core.exceptions import ValidationError
from noust.core.logger import Logger
from noust.core.runner import FakeRunner
from noust.core.store import App
from noust.deployers.helpers.compose_privileges import unit_gate
from noust.deployers.helpers.path_resolver import PathResolver
from noust.deployers.helpers.processes import parse_processes_block, parse_procfile, read_procfile
from noust.deployers.helpers.unit_launch import with_launch
from noust.managers.app_processes import validate_record
from noust.managers.service_manager import ServiceManager
from noust.validators.environment import unit_command, validate_unit_value

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"
TEMPLATES = SRC / "templates" / "systemd"

#: What systemd takes as something other than the name of the program, written every way it can be:
#: bare, quoted, escaped, after an empty quoted word, and several at once.
SIGNS = [
    "+/bin/sh ./run.sh",
    "!/bin/sh ./run.sh",
    "!!/bin/sh ./run.sh",
    "-+/bin/sh ./run.sh",
    "@/bin/sh sh ./run.sh",
    ":/bin/sh ./run.sh",
    "|/bin/sh ./run.sh",
    "'+/bin/sh' ./run.sh",
    '"+/bin/sh" ./run.sh',
    '""+/bin/sh ./run.sh',
    "  +/bin/sh ./run.sh",
]

#: A sign only systemd's escapes spell: a Procfile and a person write POSIX, where it is a name.
ESCAPED = "\\x2b/bin/sh ./run.sh"


class TestTheCommandOfAUnit:
    @pytest.mark.parametrize("command", [*SIGNS, ESCAPED])
    def test_starts_with_a_program(self, command: str) -> None:
        with pytest.raises(ValidationError) as caught:
            unit_command(command)
        assert caught.value.coded is not None and caught.value.coded.code == "unit_command.program"

    @pytest.mark.parametrize("command", ["/bin/a ; +/bin/b", "/bin/a ;", "; /bin/b", "/a 'x' ; /b"])
    def test_is_one(self, command: str) -> None:
        with pytest.raises(ValidationError) as caught:
            unit_command(command)
        assert caught.value.coded is not None and caught.value.coded.code == "unit_command.several"

    @pytest.mark.parametrize("command", ["/bin/a \\", "/bin/a 'b", '/bin/a "b\\"', "/bin/a \\\\\\"])
    def test_ends_where_its_line_does(self, command: str) -> None:
        with pytest.raises(ValidationError) as caught:
            unit_command(command)
        assert caught.value.coded is not None
        assert caught.value.coded.code == "unit_command.unfinished"

    @pytest.mark.parametrize(
        "command",
        [
            "/usr/bin/node server.js --port ${PORT}",
            '"/opt/my app/bin/server" --title "a b"',
            "/usr/bin/sh -c 'a ; b'",
            r'/usr/bin/sh -c "a ; b" ";" \; a;b',
            "/var/www/apps/x/colors/%i/bin/server +x -b !c @d",
            "/usr/bin/x 'a\\\\'",
        ],
    )
    def test_with_the_path_of_its_program_is_left_as_it_is(self, command: str) -> None:
        assert unit_command(command) == command

    @pytest.mark.parametrize(
        "command",
        ["node server.js", "./bin/server", "node_modules/.bin/next start", "FOO=1 node x"],
    )
    def test_with_a_program_named_otherwise_finds_it_when_it_starts(self, command: str) -> None:
        assert unit_command(command) == f"/usr/bin/env {command}"

    def test_of_a_unit_that_has_none_is_empty(self) -> None:
        assert unit_command("") == ""

    def test_a_directive_does_not_run_into_the_next_line(self) -> None:
        with pytest.raises(ValidationError):
            validate_unit_value("/srv/app\\", field="WorkingDirectory")


class TestWhereACommandComesFrom:
    """The doors: each refuses on its own, where it can name the field."""

    @pytest.mark.parametrize("command", SIGNS)
    def test_a_noust_yaml(self, command: str) -> None:
        with pytest.raises(ValidationError) as caught:
            parse_processes_block({"worker": command})
        assert caught.value.field == "processes.worker"
        with pytest.raises(ValidationError):
            parse_processes_block({"worker": [command.split()[0].strip("\"'"), "./run.sh"]})

    def test_a_procfile_is_not_used_and_says_why(self, tmp_path: Path) -> None:
        (tmp_path / "Procfile").write_text("web: node server.js\nworker: +/bin/sh ./run.sh\n")
        found = read_procfile(tmp_path)
        assert not found.declared
        assert "line 2 (worker)" in found.problem and "+/bin/sh" in found.problem

    def test_a_procfile_with_the_commands_projects_have(self) -> None:
        found = parse_procfile(
            "web: bundle exec puma -p $PORT\nworker: ./bin/worker --queue=-default\n"
            "clock: RAILS_ENV=production node_modules/.bin/clock +1\n"
        )
        assert [process.argv[0] for process in found] == ["bundle", "./bin/worker", "env"]

    @pytest.mark.parametrize("command", SIGNS)
    def test_an_operators_process(self, command: str) -> None:
        app = App(domain="shop.example.com", app_type="nodejs", app_path="/var/www/apps/shop")
        with pytest.raises(ValidationError):
            validate_record(app, ProcessRecord(name="worker", command=command))

    def test_the_resolver_gives_a_command_systemd_reads_the_same(self) -> None:
        resolve = PathResolver(logger=Logger(verbose=False)).resolve_command
        assert resolve("""sh -c 'a ; b' "${PORT}" 'it"s'""").endswith(
            """/sh -c "a ; b" ${PORT} "it\\"s\""""
        )
        assert resolve("/opt/x/run '\\d+'") == '/opt/x/run "\\\\d+"'
        assert unit_command(resolve("a-program-nobody-has --x")) == (
            "/usr/bin/env a-program-nobody-has --x"
        )


class TestWhereItIsWritten:
    """Whatever arrives at a unit, the unit holds a program by its path or is not written."""

    @pytest.mark.parametrize("command", [*SIGNS, ESCAPED])
    def test_an_applications_unit(self, command: str) -> None:
        with pytest.raises(ValidationError):
            _render("app", command)

    @pytest.mark.parametrize("template", ["app", "app@", "process@", "replica@"])
    @pytest.mark.parametrize("command", ["node server.js", "/usr/bin/node server.js"])
    def test_every_line_of_every_kind_of_unit(self, template: str, command: str) -> None:
        lines = [line for line in _render(template, command).split("\n") if line.startswith("Exec")]
        assert len(lines) == 1
        assert lines[0].startswith("ExecStart=/") and lines[0].endswith("node server.js")

    def test_a_unit_an_update_edits(self) -> None:
        unit = "[Service]\nUser=www-data\nWorkingDirectory=/a\nExecStart=/usr/bin/node a.js\n"
        with pytest.raises(ValidationError):
            with_launch(unit, command="+/bin/sh run.sh", working_directory="/a", path=None)
        edited = with_launch(unit, command="node b.js", working_directory="/a", path=None)
        assert "ExecStart=/usr/bin/env node b.js\n" in edited


def _render(template: str, command: str) -> str:
    """Render a unit of an application as the manager does."""
    return ServiceManager(runner=FakeRunner())._render_unit(
        template,
        {
            "name": "shop",
            "base": "shop-worker",
            "process": "worker",
            "application": "shop.example.com",
            "description": "Noust: shop.example.com",
            "user": "www-data",
            "group": "www-data",
            "working_directory": "/var/www/apps/shop",
            "colors_directory": "/var/www/apps/shop/colors",
            "environment": {},
            "command": command,
        },
    )


# ---------------------------------------------------------------------------
# The next unit
# ---------------------------------------------------------------------------

#: ``Exec*=`` lines of the templates whose command is Noust's own, with a reason each.
OWN_LINES = {
    # Noust's own command, in a unit of its own that loads no variable: a one-time task ended.
    "cron-settle-service.j2: ExecStart={{ esc.path(noust) }} cron settle %i",
    # compose_privileges.unit_gate, which writes /bin/sh itself (test below).
    "docker-compose.service.j2: ExecStartPre={{ esc.line(gate) }}",
    "docker-compose.service.j2: ExecReload={{ esc.line(gate) }}",
    # The template's own /usr/bin/docker compose, or compose_model.unit_command: the same program given the
    # model Noust wrote, under a path compose_model._UNIT_SAFE judges, the project's name with it.
    "docker-compose.service.j2: ExecStart={{ up }} --remove-orphans",
    "docker-compose.service.j2: ExecReload={{ up }} --remove-orphans --build",
    # compose_model.stop_unit_command, the same line with the copy of the model to stop from.
    "docker-compose.service.j2: ExecStop=-{{ esc.line(stop_first) }}",
    # by_name.unit_line: /usr/bin/env and /usr/bin/docker compose, by the project's name.
    "docker-compose.service.j2: ExecStop={{ esc.line(stop_command) }}",
    "docker-compose.service.j2: ExecStop={{ compose }} down",
}

#: Functions that write an ``Exec*=`` line as text, with what makes the command Noust's own or judged.
WRITERS = {
    "core/unit_env_guard.py: template_text",  # the system Python and paths.ENV_LOADER, nothing else
    "deployers/compose_upgrade.py: with_gate",  # compose_privileges.unit_gate
    # compose_model.unit_command and stop_unit_command, for the project of a line the template wrote
    "deployers/compose_upgrade.py: starting_from_model",
    "deployers/compose_upgrade.py: starting",
    # by_name.unit_line, for the project of a line the template wrote
    "deployers/compose_upgrade.py: stopping_by_name",
    "deployers/compose_upgrade.py: stopping",
    "deployers/helpers/unit_launch.py: with_launch",  # unit_command
    "managers/self_update.py: _renewal_properties",  # console_packages.exec_line
    "monitor/process_monitor.py: _unit_content",  # unit_command
    "web/api/services.py: _render_unit",  # unit_command
}

_EXEC_LINE = re.compile(r"Exec[A-Z]\w*=")


def test_every_command_of_a_template_goes_through_the_one_that_judges_it() -> None:
    """A template that interpolates a command writes it with ``esc.exec``, or is named above."""
    found = set()
    for path in sorted(TEMPLATES.glob("*.j2")):
        for line in path.read_text().splitlines():
            if not _EXEC_LINE.match(line):
                continue
            value = line.partition("=")[2]
            if re.match(r"\{\{ esc\.exec\(\w+\) \}\}", value):
                continue
            if value.startswith("/") and "esc.line(command" not in value:
                continue
            found.add(f"{path.name}: {line}")
    assert found == OWN_LINES


def test_no_other_code_writes_the_command_of_a_unit() -> None:
    """An ``Exec*=`` line built in Python is in a function named above, which says what judges it."""
    found = set()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if _writes_a_command(node):
                    found.add(f"{path.relative_to(SRC)}: {function.name}")
    assert "deployers/helpers/unit_launch.py: with_launch" in found
    assert found <= WRITERS


def _writes_a_command(node: ast.AST) -> bool:
    """Whether an f-string, or a sum, puts a value right after ``Exec...=`` at the start of a line."""
    if isinstance(node, ast.JoinedStr):
        pairs = list(zip(node.values, node.values[1:], strict=False))
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
        pairs = [(node.left, node.right)]
    else:
        return False
    return any(
        isinstance(text, ast.Constant)
        and not isinstance(value, ast.Constant)
        and re.search(r"(?:^|[\n=])Exec[A-Z]\w*=[+!@:|-]*(?:%s.*)?$", str(text.value)) is not None
        for text, value in pairs
    )


def test_the_gate_of_a_stack_is_a_command_by_its_path() -> None:
    gate = unit_gate("/usr/bin/noust", "shop.example.com", "shop")
    assert unit_command(gate) == gate
