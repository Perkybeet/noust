# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether the console's own copy of its packages is the list this Noust carries.

The copy is installed from a closed list of versions and hashes the package carries, so "behind" has
one meaning: the copy is not that list. That happens after an update of Noust by the package manager
alone (a new list, nothing renewed), after a renewal put back, and for a copy an earlier build made
from whatever PyPI resolved. Nothing of this reads the network.
"""

from __future__ import annotations

import ast
import inspect
import json
import urllib.request
from pathlib import Path

import pytest

from noust.core import update_checker, web_stack, web_stack_freshness, web_stack_lock
from tests.support.web_stacks import (
    DEBIAN_13,
    PipRunner,
    pretend_system,
    serve_on_the_own_copy,
    write_list,
)

NEWER = {**DEBIAN_13, "fastapi": "0.124.1", "starlette": "0.50.0"}


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A server of Debian 12 whose console runs on the copy, made from this Noust's list."""
    root = serve_on_the_own_copy(monkeypatch, tmp_path)

    def no_network(*_a: object, **_k: object) -> None:
        raise AssertionError("whether the copy is the list is read from the disk")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setattr(urllib.request, "build_opener", no_network)
    return root


def _marker(root: Path) -> dict[str, object]:
    data = json.loads((root / web_stack.MARKER_NAME).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


class TestTheCopyAndTheList:
    def test_a_copy_installed_from_this_list_is_not_behind(self, served: Path) -> None:
        assert web_stack_freshness.behind() is None

    def test_a_new_list_brought_by_an_update_of_the_package_alone_is_said_with_each_change(
        self, served: Path
    ) -> None:
        write_list(NEWER)

        behind = web_stack_freshness.behind()

        assert behind is not None
        assert [item.distribution for item in behind.changes] == ["fastapi", "starlette"]
        assert behind.describe() == "fastapi 0.115.11 -> 0.124.1; starlette 0.46.1 -> 0.50.0"
        assert behind.unlisted

    def test_a_package_the_list_adds_or_drops_is_said_with_a_dash(self, served: Path) -> None:
        listed = {k: v for k, v in DEBIAN_13.items() if k != "httpx"}
        write_list({**listed, "idna": "3.22"})

        behind = web_stack_freshness.behind()

        assert behind is not None
        assert "httpx 0.28.1 -> -" in behind.describe()
        assert "idna - -> 3.22" in behind.describe()

    @pytest.mark.parametrize("lock", [None, "f" * 64], ids=["without-a-list", "another-list"])
    def test_a_copy_not_installed_from_this_list_is_said_even_at_the_same_versions(
        self, served: Path, lock: str | None
    ) -> None:
        """An earlier build installed what PyPI resolved: the files were never held to a hash."""
        marker = _marker(served)
        marker.pop("lock")
        if lock is not None:
            marker["lock"] = lock
        (served / web_stack.MARKER_NAME).write_text(json.dumps(marker), encoding="utf-8")

        behind = web_stack_freshness.behind()

        assert behind is not None
        assert behind.changes == ()
        assert behind.describe() == "it was installed without a list of versions and hashes"

    def test_a_renewal_put_back_reads_as_not_this_list(self, served: Path) -> None:
        before = web_stack.environment_site()
        assert before is not None
        renewal = web_stack.renew_environment(runner=PipRunner(NEWER))
        assert renewal.changed and renewal.previous == before.name

        web_stack.activate_generation(
            renewal.previous,
            stamps=renewal.previous_stamps,
            lock_digest=renewal.previous_lock,
        )

        behind = web_stack_freshness.behind()
        assert behind is not None
        assert "fastapi 0.115.11 -> 0.124.1" in behind.describe()

    def test_after_a_renewal_from_the_new_list_it_is_not_behind(self, served: Path) -> None:
        write_list(NEWER)
        assert web_stack_freshness.behind() is not None

        web_stack.renew_environment(runner=PipRunner(NEWER))

        assert web_stack_freshness.behind() is None


class TestWhenThereIsNothingToSay:
    def test_a_copy_the_console_does_not_run_on_is_never_behind(
        self, served: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_list(NEWER)
        pretend_system(monkeypatch, DEBIAN_13)

        assert web_stack_freshness.behind() is None

    def test_a_python_this_noust_has_no_list_for_is_left_to_the_install_to_say(
        self, served: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(web_stack_lock, "python_version", lambda: "3.9")

        assert web_stack_freshness.behind() is None


class TestNothingIsAsked:
    def test_the_module_reads_no_index(self) -> None:
        """The daily look at PyPI is gone: nothing an operator could act on came of it."""
        tree = ast.parse(inspect.getsource(web_stack_freshness))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom | ast.Import)
            for alias in node.names
        }
        assert not imported & {"package_index", "urllib", "http", "socket"}

    def test_the_update_check_starts_no_look_at_the_consoles_packages(self) -> None:
        source = inspect.getsource(update_checker)

        assert "web_stack" not in source
