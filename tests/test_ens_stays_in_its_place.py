# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The ENS is named where it is the topic, and nowhere a general function is explained (item 215).

Noust has nine compliance frameworks and works with none. What changes how a server behaves is a
control, which any framework or the operator's own setting turns on, so a sentence that refuses,
asks or helps names the control. A sentence that put a general function down to "the ENS profile"
was true on one server and false on the next: it was said on a server whose only framework was
ISO/IEC 27001. This guard reads what a person reads (the help of the commands, the sentences of the
server's catalogs and of the console's, the descriptions the API publishes) and fails on the old
phrases, outside the places where the ENS is the topic.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import click
import pytest

from noust.cli.app import cli
from tests.support.cli_tree_support import walk

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "noust"

#: The phrases that put a general function down to the ENS: the profile of before frameworks, in
#: English and in Spanish. The word alone is not the problem (a framework card, a clause, a
#: command named ``noust ens`` are the ENS's own); the phrase that says the ENS is *why* is.
BLAME = re.compile(
    r"\bENS\s+profile\b|\bens-medium\s+(security\s+)?profile\b|\bunder\s+(the\s+)?ENS\b"
    r"|\bunder\s+security\.profile\b|\bsecurity\s+profile\s+(asks|lets|keeps|refuses|requires|makes)\b"
    r"|\bperfil\s+(de\s+seguridad\s+)?(ENS|ens-medium)\b|\bcon\s+el\s+ENS\b|\bbajo\s+el\s+ENS\b"
    r"|\bthe\s+profile\s+(asks|keeps|refuses|requires)\b|\bthe\s+`ens-medium`\s+profile\b"
    r"|\bunder\s+(the\s+)?`ens-medium`|\bunder\s+`security\.profile",
    re.IGNORECASE,
)


def blamed(name: str, text: str) -> list[str]:
    """Every place ``text`` puts a general function down to the ENS profile, with its line (a phrase may wrap)."""
    return [
        f"{name}:{text.count(chr(10), 0, match.start()) + 1}: {' '.join(match.group(0).split())}"
        for match in BLAME.finditer(text)
    ]


#: Where the ENS is the topic: its module, its command, its routes, the card of each of its frameworks.
OWN = (
    "core/ens/",
    "cli/commands/ens.py",
    "web/api/ens.py",
    "web/permissions/routes_ens.py",
    "core/compliance/frameworks.py",
)


def python_files() -> list[Path]:
    return [
        path
        for path in sorted(SRC.rglob("*.py"))
        if not any(str(path.relative_to(SRC)).startswith(own) for own in OWN)
    ]


#: A decorator that publishes what it decorates: a route of the API, or a command of the line.
VERBS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "websocket",
    "command",
    "group",
}


def is_published(node: ast.AST) -> bool:
    """
    Whether the docstring of ``node`` reaches a person: a route's (the OpenAPI reference), a
    command's (its help) or a model's (the description of the schema). A module's own docstring and
    that of a helper are for whoever reads the code.
    """
    if isinstance(node, ast.ClassDef):
        return any(isinstance(base, ast.Name) and base.id == "BaseModel" for base in node.bases)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for decorator in node.decorator_list:
            call = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(call, ast.Attribute) and call.attr in VERBS:
                return True
    return False


def sentences_of(path: Path) -> list[tuple[int, str]]:
    """Every string a person may read in a module: its literals, and the docstrings that are published."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: dict[int, bool] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings[id(first.value)] = is_published(node)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and docstrings.get(id(node), True)
    ]


class TestWhatTheServerSays:
    def test_no_sentence_or_published_description_blames_the_ens_profile(self) -> None:
        found = [
            f"{path.relative_to(ROOT)}:{line}: {' '.join(BLAME.search(text).group(0).split())}"  # type: ignore[union-attr]
            for path in python_files()
            for line, text in sentences_of(path)
            if BLAME.search(text)
        ]

        assert found == [], "name the control, and who holds it from explain.why_on:\n" + "\n".join(
            found
        )

    def test_no_help_of_a_command_blames_it(self) -> None:
        found: dict[str, str] = {}
        for path, command in walk(cli):
            if path[:1] in {("ens",), ("compliance",)}:
                continue
            texts = [command.help or "", command.short_help or ""]
            texts += [
                option.help or "" for option in command.params if isinstance(option, click.Option)
            ]
            for text in texts:
                if BLAME.search(text.replace("--force-ens", "")):
                    found.setdefault(" ".join(text.split())[:110], f"noust {' '.join(path)}")

        assert found == {}


class TestWhatTheConsoleSays:
    CATALOGS = sorted((ROOT / "panel" / "src" / "i18n").glob("[ec][ns]*/*.ts"))

    def test_the_catalogs_were_found(self) -> None:
        assert any(path.parent.name == "en" for path in self.CATALOGS)
        assert any(path.parent.name == "es" for path in self.CATALOGS)

    @pytest.mark.parametrize("path", CATALOGS, ids=lambda path: f"{path.parent.name}/{path.name}")
    def test_no_text_blames_the_ens_profile(self, path: Path) -> None:
        # The card of each ENS framework says what it was called before frameworks: that is its own.
        if path.name == "complianceSetup.ts":
            return
        found = blamed(f"{path.parent.name}/{path.name}", path.read_text(encoding="utf-8"))

        assert found == []


#: Pages where the ENS is the topic or that are history: its guide, the page that lists every
#: framework with what each was called, the changelogs and the upgrade guides, which are not
#: rewritten. The references are written from the code and the guards above read their sources.
HISTORY = ("CHANGELOG", "UPGRADING", "API-CHANGELOG", "reference-")
OWN_PAGES = {"ENS.md", "COMPLIANCE.md"}
PAGES = sorted(
    path
    for path in [*(ROOT / "docs").glob("*.md"), ROOT / "README.md", ROOT / "SECURITY.md"]
    if path.name not in OWN_PAGES and not path.name.startswith(HISTORY)
)


class TestWhatTheDocumentationSays:
    def test_the_pages_were_found(self) -> None:
        names = {path.name for path in PAGES}
        assert {"CONFIG.md", "terminal.md", "SECURITY-MODEL.md", "README.md"} <= names

    @pytest.mark.parametrize("path", PAGES, ids=lambda path: path.name)
    def test_no_page_explains_a_general_function_by_the_ens_profile(self, path: Path) -> None:
        found = [
            f"{path.name}:{number}: {BLAME.search(line).group(0)}"  # type: ignore[union-attr]
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if BLAME.search(line)
        ]

        assert found == [], (
            "say which control decides it (COMPLIANCE.md lists them):\n" + "\n".join(found)
        )
