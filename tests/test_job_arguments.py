# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a route hands to the function of its job, held to what that function takes.

A job is called by name with a dictionary of arguments, on another thread and after the route has
answered 202: a name the function does not have is an error nobody sees until the job has failed.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from collections.abc import Iterator
from pathlib import Path

import pytest

import noust.web

ROOT = Path(noust.web.__file__).parent


def _queued() -> Iterator[tuple[str, int, str, frozenset[str]]]:
    """Yields: Module, line, function and literal argument names of each job queued in ``web``."""
    for path in sorted(ROOT.rglob("*.py")):
        module = ".".join(("noust.web", *path.relative_to(ROOT).with_suffix("").parts))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            given = {keyword.arg: keyword.value for keyword in node.keywords}
            function, arguments = given.get("func"), given.get("kwargs")
            if not isinstance(function, ast.Name) or not isinstance(arguments, ast.Dict):
                continue
            names = {key.value for key in arguments.keys if isinstance(key, ast.Constant)}
            yield module, node.lineno, function.id, frozenset(names)


QUEUED = [
    pytest.param(module, name, names, id=f"{name}@{line}")
    for module, line, name, names in _queued()
]


def test_there_are_jobs_to_look_at() -> None:
    assert len(QUEUED) > 60


@pytest.mark.parametrize(("module", "name", "names"), QUEUED)
def test_a_job_is_given_what_its_function_takes(
    module: str, name: str, names: frozenset[str]
) -> None:
    function = getattr(importlib.import_module(module), name, None)
    if function is None:
        pytest.skip("the function is a local one of the route")
    parameters = inspect.signature(function).parameters
    if any(each.kind is inspect.Parameter.VAR_KEYWORD for each in parameters.values()):
        return

    assert names <= set(parameters)
