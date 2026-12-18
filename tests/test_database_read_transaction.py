# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A read runs in a transaction the server keeps read-only, and leaves nothing behind when it ends.

What PostgreSQL delivers when a transaction commits (a ``NOTIFY`` to the sessions that listen on its
channel) a read must not deliver: a read is rolled back. The transaction is written in one module,
:mod:`noust.managers.database.read_transaction`, and nowhere else.
"""

from __future__ import annotations

import ast
from pathlib import Path

from noust.managers.database import read_transaction

SRC = Path(__file__).resolve().parent.parent / "src" / "noust"

#: How a read's transaction is spelled; only the one module may spell it.
SPELLINGS = ("BEGIN READ ONLY",)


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
