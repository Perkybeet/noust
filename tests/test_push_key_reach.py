# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A key pushes to one application, and which one is said to who sees that application.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core.exceptions import ValidationError
from noust.web.api import push as push_api
from tests.support.push_support import PushRig, build_rig, ed25519
from tests.support.teams_support import World, build_world

SHOP, BLOG = "shop.acme.example", "blog.globex.example"


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PushRig]:
    for built in build_rig(tmp_path / "push", monkeypatch):
        built.set_up()
        for domain in (SHOP, BLOG):
            built.app(domain)
            built.repos.enable(domain)
        built.repos.add_key(BLOG, "bob", ed25519(1))
        yield built


@pytest.fixture
def world(rig: PushRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    (tmp_path / "world").mkdir()
    found = build_world(tmp_path / "world", monkeypatch)
    monkeypatch.setattr(push_api, "PushRepos", lambda actor=None: rig.repos)
    return found


def add(world: World, who: dict[str, str], key: str = ed25519(1), domain: str = SHOP) -> Any:
    return world.client.post(
        f"/api/apps/{domain}/push/keys", headers=who, json={"key": key, "label": "laptop"}
    )


def test_the_application_of_another_team_is_not_named(world: World) -> None:
    answer = add(world, world.as_("alice"))

    assert answer.status_code == 400
    assert answer.json()["coded"]["code"] == "scope.push_key_taken"
    assert BLOG not in answer.text
    assert "globex" not in answer.text


def test_who_sees_both_is_told_which(world: World) -> None:
    for who in (world.as_("admin"), world.master):
        assert add(world, who).json()["detail"] == f"That key already pushes to {BLOG}"


def test_the_command_line_says_which(rig: PushRig) -> None:
    with pytest.raises(ValidationError, match=BLOG):
        rig.repos.add_key(SHOP, "laptop", ed25519(1))


def test_a_key_of_its_own_is_added(world: World) -> None:
    assert add(world, world.as_("alice"), key=ed25519(2)).status_code in (200, 201)


def test_what_refuses_by_anothers_line_asks_who_is_told() -> None:
    """A function that can name the application of a line it was not asked about checks it is seen."""
    unasked = []
    for path in (Path(noust.__file__).parent / "pushdeploy").glob("*.py"):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            raised = [node for node in ast.walk(function) if isinstance(node, ast.Raise)]
            names_one = any(
                isinstance(part, ast.FormattedValue) and ast.unparse(part.value) == "entry.domain"
                for node in raised
                for part in ast.walk(node)
            )
            if names_one and "sees_domain" not in ast.unparse(function):
                unasked.append(f"{path.name}:{function.name}")

    assert unasked == []
