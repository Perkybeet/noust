# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Which handlers of the API reach a question or a guard, read from the syntax tree.

A guard is often a helper or two below the handler, so what matters is whether the handler gets to
it: every function of ``noust.web.api`` is read once, with the functions of that package it names,
and the question is answered by walking them.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import noust
from noust.core.permission_catalog import Permission

SRC = Path(noust.__file__).resolve().parent
PACKAGE = "noust.web.api"

#: Where a function is: its module and its name.
Place = tuple[str, str]


@dataclass
class Function:
    """
    What one function names.

    Attributes:
        calls: Each call it makes: the name called (the last part of a dotted one) and its arguments.
        names: The functions of the package it names, called or handed to something.
    """

    calls: list[tuple[str, ast.Call]] = field(default_factory=list)
    names: set[Place] = field(default_factory=set)


def _module_name(path: Path) -> str:
    parts = path.relative_to(SRC.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imports(tree: ast.AST) -> tuple[dict[str, Place], dict[str, str]]:
    """The functions and the modules a module (or one of its functions) imports, by their name there."""
    functions: dict[str, Place] = {}
    modules: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("noust.web"):
            continue
        for alias in node.names:
            functions[alias.asname or alias.name] = (str(node.module), alias.name)
            modules[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return functions, modules


@lru_cache(maxsize=1)
def api_functions() -> dict[Place, Function]:
    """
    Returns:
        Every function defined at the top of a module of the API, by where it is.
    """
    found: dict[Place, Function] = {}
    for path in sorted((SRC / "web" / "api").rglob("*.py")):
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions, modules = _imports(tree)
        defined = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        local = {node.name: (module, node.name) for node in defined}
        for node in defined:
            entry = Function()
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call):
                    callee = inner.func
                    name = getattr(callee, "id", None) or getattr(callee, "attr", None)
                    if name:
                        entry.calls.append((str(name), inner))
                if isinstance(inner, ast.Name):
                    place = local.get(inner.id) or functions.get(inner.id)
                    if place is not None and place != (module, node.name):
                        entry.names.add(place)
                elif isinstance(inner, ast.Attribute) and isinstance(inner.value, ast.Name):
                    if inner.value.id in modules:
                        entry.names.add((modules[inner.value.id], inner.attr))
            found[(module, node.name)] = entry
    return found


def reached(place: Place) -> set[Place]:
    """
    Args:
        place: A function of the API.

    Returns:
        It and every function of the API it gets to, however many helpers below.
    """
    functions = api_functions()
    seen: set[Place] = set()
    waiting = [place]
    while waiting:
        current = waiting.pop()
        if current in seen or current not in functions:
            continue
        seen.add(current)
        waiting.extend(functions[current].names)
    return seen


def calls_reached(place: Place, names: frozenset[str]) -> list[ast.Call]:
    """
    Args:
        place: A function of the API.
        names: What is looked for, by the name it is called with.

    Returns:
        Every call to one of them the function gets to.
    """
    functions = api_functions()
    return [
        call
        for found in sorted(reached(place))
        for name, call in functions[found].calls
        if name in names
    ]


def permission_named(call: ast.Call, position: int = 0) -> str:
    """
    Args:
        call: A call one of whose arguments is a permission.
        position: Which argument.

    Returns:
        The permission.

    Raises:
        AssertionError: When it is not written as ``Permission.SOMETHING``, which is how a reader
            of the code, and this one, knows what is asked.
    """
    argument = call.args[position] if len(call.args) > position else None
    assert isinstance(argument, ast.Attribute), (
        f"line {call.lineno}: name the permission as Permission.SOMETHING"
    )
    return str(getattr(Permission, argument.attr))
