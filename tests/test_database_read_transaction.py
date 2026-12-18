# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A read runs in a transaction the server keeps read-only, and leaves nothing behind when it ends.

What PostgreSQL delivers when a transaction commits (a ``NOTIFY`` to the sessions that listen on its
channel) a read must not deliver: a read is rolled back. On MySQL and MariaDB the operator's text never
reaches the ``mysql`` client, whose ``DELIMITER`` would split it into statements that end the
transaction: the server prepares it as one. The transaction is written in one module,
:mod:`noust.managers.database.read_transaction`, and nowhere else.
"""

from __future__ import annotations

import ast
from pathlib import Path

from noust.core.runner import FakeRunner
from noust.managers.database import read_transaction
from noust.managers.database.mysql import MySQLManager
from tests.support.database_managers import mysql  # noqa: F401

# A fixture imported from the support module is found by pytest in this module's namespace.
# ruff: noqa: F811

SRC = Path(__file__).resolve().parent.parent / "src" / "noust"

#: How a read's transaction is spelled; only the one module may spell it.
SPELLINGS = ("BEGIN READ ONLY", "START TRANSACTION READ ONLY", "SESSION TRANSACTION READ ONLY")


def texts(tree: ast.AST) -> list[tuple[int, str]]:
    """
    Args:
        tree: A module's syntax tree.

    Returns:
        Every piece of literal text in it that is not a docstring (strings and the fixed parts of
        f-strings), with its line.
    """
    documents = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in documents
    ]


class TestARead:
    def test_ends_with_a_rollback_whichever_way_it_is_sent(self) -> None:
        commands = read_transaction.pg_commands("SELECT 1")
        script = read_transaction.pg_script("SELECT 1;")

        assert commands == ["-c", "BEGIN READ ONLY", "-c", "SELECT 1", "-c", "ROLLBACK"]
        assert script == "BEGIN READ ONLY;\nSELECT 1;\nROLLBACK;\n"
        assert "COMMIT" not in " ".join(commands) + script

    def test_its_transaction_is_spelled_in_one_module(self) -> None:
        own = SRC / "managers" / "database" / "read_transaction.py"
        elsewhere = []
        for path in sorted(SRC.rglob("*.py")):
            if path == own:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            elsewhere += [
                f"{path.relative_to(SRC)}:{line}"
                for line, text in texts(tree)
                if any(spelling in text.upper() for spelling in SPELLINGS)
            ]

        assert not elsewhere, (
            "A read's transaction is written in noust.managers.database.read_transaction, which "
            "ends it without a commit. Use it instead of spelling one:\n" + "\n".join(elsewhere)
        )


class TestAReadOfMySQL:
    def test_the_client_sees_no_text_of_the_operator_s_statement(self) -> None:
        statement = "DELIMITER x\nCOMMIT x\nSELECT * FROM v"

        script = read_transaction.my_statement(statement)

        assert "DELIMITER" not in script.upper()
        assert "COMMIT" not in script.upper()
        assert statement.encode().hex() in script

    def test_the_session_and_the_transaction_are_read_only_and_rolled_back(self) -> None:
        script = read_transaction.my_statement("SELECT 1", limit="SET SESSION x = 1;\n")

        lines = script.splitlines()
        assert lines[:3] == [
            "SET SESSION x = 1;",
            "SET SESSION TRANSACTION READ ONLY;",
            "START TRANSACTION READ ONLY;",
        ]
        assert lines[-1] == "ROLLBACK;"
        assert [line for line in lines if line.startswith(("PREPARE", "EXECUTE"))] == [
            "PREPARE noust_read FROM @noust_read;",
            "EXECUTE noust_read;",
        ]

    def test_the_console_and_explain_send_the_statement_as_bytes(
        self, mysql: MySQLManager, runner: FakeRunner
    ) -> None:
        runner.script(["mysql"], stdout="app\n")
        tricks = "DELIMITER x\nCOMMIT x\nSELECT * FROM v"

        mysql.execute_query("app", tricks, read_only=True)
        mysql.explain("app", tricks)
        sent = [text for text in runner.inputs if text and "noust_read" in text]

        assert len(sent) == 2
        assert all("DELIMITER" not in text.upper() for text in sent)

    def test_mariadb_s_echo_of_the_failing_statement_names_the_operator_s(self) -> None:
        echoed = (
            "--------------\nPREPARE noust_read FROM @noust_read\n--------------\n\n"
            "ERROR 1064 (42000) at line 4: You have an error near 'PREPARE noust_read'\n"
        )

        shown = read_transaction.my_echo(echoed, "SELECT nope FROM t")

        assert shown.splitlines()[1] == "SELECT nope FROM t"
        assert shown.splitlines()[-1] == echoed.splitlines()[-1]
