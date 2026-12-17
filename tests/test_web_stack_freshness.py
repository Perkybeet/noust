# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
When the console's own copy of its packages is behind, and how that is known.

Noust's own copy never updated and nobody said so. The criterion is deliberately narrow: a package
is behind when PyPI has a release the table admits (floor and ceiling of ``pyproject.toml``'s ``web``
extra), that this Python can install, newer than the copy's, published after the copy was last
found to be what pip resolves, and at least thirty days old. Age alone says nothing, and reading
advisories would mean sending what is installed or reading a whole database; the limit is said
where the answer is shown.

What leaves the server is the name of eight public packages in the path of a request to PyPI,
once a day, only where a copy exists, only while ``updates.check`` is on, and nothing of the
machine.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from noust.core import package_index, paths, web_stack, web_stack_freshness
from noust.core.config import Config
from noust.core.update_checker import UpdateChecker
from tests.support.web_stacks import DEBIAN_13, pretend_system, serve_on_the_own_copy

DAY = 86400.0
NOW = 1_800_000_000.0


def iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(epoch))


def file_of(
    name: str, version: str, age_days: float, *, python: str | None = ">=3.9"
) -> dict[str, Any]:
    """One file of a PEP 691 index, a wheel."""
    return {
        "filename": f"{name}-{version}-py3-none-any.whl",
        "upload-time": iso(NOW - age_days * DAY),
        "yanked": False,
        "requires-python": python,
    }


def index_of(name: str, files: list[dict[str, Any]]) -> dict[str, Any]:
    return {"meta": {"api-version": "1.4"}, "name": name, "files": files}


class TestPythonAdmits:
    @pytest.mark.parametrize(
        ("spec", "python", "admitted"),
        [
            (None, (3, 12, 1), True),
            ("", (3, 12, 1), True),
            (">=3.9", (3, 12, 1), True),
            (">=3.13", (3, 12, 1), False),
            (">=3.8,<4", (3, 12, 1), True),
            (">=3.8,!=3.9.0", (3, 9, 0), False),
            (">=3.8,!=3.9.0", (3, 9, 1), True),
            (">=3.8, !=3.9.*", (3, 9, 5), False),
            ("~=3.8", (3, 12, 1), True),
            ("~=3.13.0", (3, 12, 1), False),
            ("==3.12.*", (3, 12, 4), True),
            ("==3.11.*", (3, 12, 4), False),
            (">3.12", (3, 12, 1), True),
            ("<=3.12", (3, 12, 1), False),
            ("<3.13", (3, 12, 1), True),
        ],
    )
    def test_the_specifier_is_read_the_way_pip_reads_it(
        self, spec: str | None, python: tuple[int, ...], admitted: bool
    ) -> None:
        assert web_stack_freshness.python_admits(spec, python) is admitted

    @pytest.mark.parametrize("spec", ["nonsense", ">=three", ">=3.9 or so", "=>3.9"])
    def test_a_specifier_it_cannot_read_is_not_admitted_so_that_it_never_raises_a_false_alarm(
        self, spec: str
    ) -> None:
        assert web_stack_freshness.python_admits(spec, (3, 12, 1)) is False


class TestReleasesOfAProject:
    @pytest.fixture
    def fastapi(self) -> web_stack.WebRequirement:
        return next(r for r in web_stack.REQUIREMENTS if r.distribution == "fastapi")

    def test_a_wheel_and_a_source_archive_of_one_release_are_one_release_dated_by_the_first(
        self, fastapi: web_stack.WebRequirement
    ) -> None:
        document = index_of(
            "fastapi",
            [
                file_of("fastapi", "0.120.0", 40),
                {
                    "filename": "fastapi-0.120.0.tar.gz",
                    "upload-time": iso(NOW - 40 * DAY + 5),
                    "yanked": False,
                    "requires-python": ">=3.9",
                },
            ],
        )

        found = web_stack_freshness.releases_from_index(document, fastapi)

        assert [(r.version, r.requires_python) for r in found] == [("0.120.0", ">=3.9")]
        assert found[0].uploaded == pytest.approx(NOW - 40 * DAY, abs=1)

    def test_what_the_table_does_not_admit_is_left_out(
        self, fastapi: web_stack.WebRequirement
    ) -> None:
        document = index_of(
            "fastapi",
            [
                file_of("fastapi", "0.108.0", 900),
                file_of("fastapi", "0.109.0", 800),
                file_of("fastapi", "1.0.0", 10),
                file_of("fastapi", "2.0.0", 5),
            ],
        )

        found = web_stack_freshness.releases_from_index(document, fastapi)

        assert [r.version for r in found] == ["0.109.0"]

    @pytest.mark.parametrize(
        "version", ["0.120.0rc1", "0.120.0.dev3", "0.120.0b2", "0.120.0.post1"]
    )
    def test_a_release_that_is_not_final_is_left_out(
        self, fastapi: web_stack.WebRequirement, version: str
    ) -> None:
        document = index_of("fastapi", [file_of("fastapi", version, 100)])

        assert web_stack_freshness.releases_from_index(document, fastapi) == []

    def test_a_yanked_release_is_left_out(self, fastapi: web_stack.WebRequirement) -> None:
        yanked = file_of("fastapi", "0.120.0", 100)
        yanked["yanked"] = "broken"

        assert web_stack_freshness.releases_from_index(index_of("fastapi", [yanked]), fastapi) == []

    @pytest.mark.parametrize(
        "document",
        [
            None,
            [],
            {"files": "x"},
            {"files": [None, 3, {"filename": 5}, {"filename": "fastapi-0.120.0-py3-none-any.whl"}]},
            {
                "files": [
                    {"filename": "fastapi-0.120.0-py3-none-any.whl", "upload-time": "yesterday"}
                ]
            },
        ],
    )
    def test_a_document_that_is_not_an_index_is_nothing_and_never_raises(
        self, fastapi: web_stack.WebRequirement, document: Any
    ) -> None:
        assert web_stack_freshness.releases_from_index(document, fastapi) == []


def release(
    version: str, age_days: float, python: str | None = ">=3.9"
) -> web_stack_freshness.Release:
    return web_stack_freshness.Release(version, NOW - age_days * DAY, python)


class TestTheCriterion:
    """A copy is behind on a package when every one of these holds for a release of it."""

    STAMP = NOW - 100 * DAY

    def behind(
        self,
        offers: dict[str, list[web_stack_freshness.Release]],
        installed: dict[str, str] | None = None,
        python: tuple[int, ...] = (3, 12, 1),
    ) -> list[tuple[str, str, str]]:
        found = web_stack_freshness.newer_than_installed(
            installed or {"fastapi": "0.115.11"}, offers, self.STAMP, NOW, python
        )
        return [(n.distribution, n.installed, n.available) for n in found]

    def test_a_release_that_matured_after_the_copy_was_made_is_behind(self) -> None:
        offers = {"fastapi": [release("0.124.1", 40)]}

        assert self.behind(offers) == [("fastapi", "0.115.11", "0.124.1")]

    def test_a_release_younger_than_the_grace_is_not(self) -> None:
        offers = {"fastapi": [release("0.124.1", web_stack_freshness.GRACE_DAYS - 1)]}

        assert self.behind(offers) == []

    def test_the_grace_is_thirty_days(self) -> None:
        assert web_stack_freshness.GRACE_DAYS == 30

    def test_a_release_published_before_the_copy_was_made_is_not(self) -> None:
        # Whatever pip chose then it chose with this one in front of it: a cap of another package
        # held it back, and no renewal would change that. Said behind it would never clear.
        offers = {"fastapi": [release("0.124.1", 150)]}

        assert self.behind(offers) == []

    def test_a_release_this_python_cannot_install_is_not(self) -> None:
        offers = {"fastapi": [release("0.124.1", 40, ">=3.13")]}

        assert self.behind(offers) == []

    def test_a_release_that_is_not_newer_is_not(self) -> None:
        offers = {"fastapi": [release("0.115.11", 40), release("0.100.0", 50)]}

        assert self.behind(offers) == []

    def test_the_newest_release_that_qualifies_is_the_one_said(self) -> None:
        offers = {
            "fastapi": [
                release("0.120.0", 60),
                release("0.123.0", 45),
                release("0.125.0", 5),
                release("0.124.0", 35, ">=3.13"),
            ]
        }

        assert self.behind(offers) == [("fastapi", "0.115.11", "0.123.0")]

    def test_each_package_is_judged_by_itself_and_listed_in_the_order_of_the_table(self) -> None:
        offers = {
            "starlette": [release("0.50.0", 40)],
            "fastapi": [release("0.124.1", 40)],
            "psutil": [release("7.0.0", 40)],
        }

        found = self.behind(
            offers, {"fastapi": "0.115.11", "starlette": "0.46.1", "psutil": "7.0.0"}
        )

        assert [name for name, _, _ in found] == ["fastapi", "starlette"]

    def test_a_package_that_is_not_installed_is_not_behind_it_is_missing(self) -> None:
        offers = {"httpx": [release("0.29.0", 40)]}

        assert self.behind(offers, {"fastapi": "0.115.11"}) == []

    def test_the_release_date_is_kept_for_who_reads_the_answer(self) -> None:
        found = web_stack_freshness.newer_than_installed(
            {"fastapi": "0.115.11"},
            {"fastapi": [release("0.124.1", 40)]},
            self.STAMP,
            NOW,
            (3, 12, 1),
        )

        assert found[0].published == pytest.approx(NOW - 40 * DAY)
        assert "fastapi 0.115.11 -> 0.124.1" in found[0].describe()


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A server that runs the console on Noust's own copy, which is the only place this applies."""
    return serve_on_the_own_copy(monkeypatch, tmp_path)


def stamp_the_copy(root: Path, *, made_at: str, confirmed_at: str | None = None) -> None:
    marker = root / web_stack.MARKER_NAME
    data = json.loads(marker.read_text())
    data["made_at"] = made_at
    data["confirmed_at"] = confirmed_at or made_at
    marker.write_text(json.dumps(data))


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """PyPI, which answers each project with a release of it that matured after the copy."""
    seen: list[dict[str, Any]] = []
    state: dict[str, Any] = {"fail": set(), "newer": {"fastapi": "0.124.1", "starlette": "0.50.0"}}

    def pypi_project(name: str, *, timeout: float | None = None) -> Any:
        seen.append({"name": name, "timeout": timeout})
        if name in state["fail"]:
            raise OSError("no route")
        files = [file_of(name, "0.0.1", 900)]
        if name in state["newer"]:
            files.append(file_of(name, state["newer"][name], 40))
        return index_of(name, files)

    monkeypatch.setattr(package_index, "pypi_project", pypi_project)
    seen.append({"state": state})
    return seen


def calls(requests: list[dict[str, Any]]) -> list[str]:
    return [item["name"] for item in requests if "name" in item]


def knobs(requests: list[dict[str, Any]]) -> dict[str, Any]:
    state: dict[str, Any] = requests[0]["state"]
    return state


class TestWhoMayAsk:
    def test_a_server_with_no_copy_asks_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requests: list[dict[str, Any]]
    ) -> None:
        monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "nowhere")

        assert web_stack_freshness.refresh(now=NOW) is False
        assert calls(requests) == []

    def test_a_server_whose_own_packages_suffice_asks_nothing_because_the_copy_is_not_used(
        self, served: Path, monkeypatch: pytest.MonkeyPatch, requests: list[dict[str, Any]]
    ) -> None:
        pretend_system(monkeypatch, DEBIAN_13)

        assert web_stack_freshness.refresh(now=NOW) is False
        assert calls(requests) == []


class TestOncePerDay:
    def test_it_asks_for_each_package_of_the_table_and_for_nothing_else(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        assert web_stack_freshness.refresh(now=NOW) is True

        assert calls(requests) == [r.distribution for r in web_stack.REQUIREMENTS]

    def test_a_request_may_take_longer_than_the_version_checks_three_seconds(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        # The index of cryptography is 3 MB: three seconds is a long time on a good link and none
        # at all on a poor one, and this runs in the background, never in front of a command.
        web_stack_freshness.refresh(now=NOW)

        assert {item["timeout"] for item in requests if "name" in item} == {
            web_stack_freshness.FETCH_TIMEOUT
        }
        assert web_stack_freshness.FETCH_TIMEOUT > package_index.TIMEOUT

    def test_a_second_ask_within_the_day_does_nothing(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        web_stack_freshness.refresh(now=NOW)
        before = len(calls(requests))

        assert web_stack_freshness.refresh(now=NOW + 23 * 3600) is False
        assert len(calls(requests)) == before

    def test_a_day_later_it_asks_again(self, served: Path, requests: list[dict[str, Any]]) -> None:
        web_stack_freshness.refresh(now=NOW)
        before = len(calls(requests))

        assert web_stack_freshness.refresh(now=NOW + DAY + 60) is True
        assert len(calls(requests)) == 2 * before

    def test_the_answers_are_kept_so_that_health_and_the_doctor_ask_nothing(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        stamp_the_copy(served, made_at=iso(NOW - 100 * DAY))
        web_stack_freshness.refresh(now=NOW)
        asked = len(calls(requests))

        behind = web_stack_freshness.behind(now=NOW)

        assert len(calls(requests)) == asked
        assert [(b.distribution, b.available) for b in behind] == [
            ("fastapi", "0.124.1"),
            ("starlette", "0.50.0"),
        ]


class TestWhenTheNetworkIsNotThere:
    def test_a_server_with_no_route_out_is_silent_and_remembers_nothing_it_did_not_learn(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        knobs(requests)["fail"] = {r.distribution for r in web_stack.REQUIREMENTS}

        assert web_stack_freshness.refresh(now=NOW) is False

        assert web_stack_freshness.behind(now=NOW) == ()

    def test_after_a_failed_round_it_tries_again_in_an_hour_and_not_on_every_command(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        knobs(requests)["fail"] = {"cryptography"}
        web_stack_freshness.refresh(now=NOW)
        before = len(calls(requests))

        assert web_stack_freshness.refresh(now=NOW + 600) is False
        assert len(calls(requests)) == before

        knobs(requests)["fail"] = set()
        assert web_stack_freshness.refresh(now=NOW + web_stack_freshness.RETRY_AFTER + 1) is True

    def test_one_package_that_fails_does_not_forget_what_the_others_said(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        stamp_the_copy(served, made_at=iso(NOW - 100 * DAY))
        web_stack_freshness.refresh(now=NOW)
        knobs(requests)["fail"] = {"cryptography"}

        web_stack_freshness.refresh(now=NOW + DAY + 60)

        assert [b.distribution for b in web_stack_freshness.behind(now=NOW + DAY + 60)] == [
            "fastapi",
            "starlette",
        ]

    def test_a_cache_that_is_not_json_is_nothing(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        path = web_stack_freshness.cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")

        assert web_stack_freshness.behind(now=NOW) == ()
        assert web_stack_freshness.refresh(now=NOW) is True

    @pytest.mark.parametrize(
        "content", ["[]", '{"projects": 3}', '{"projects": {"fastapi": 4}}', "null"]
    )
    def test_a_cache_of_the_wrong_shape_is_nothing(
        self, served: Path, requests: list[dict[str, Any]], content: str
    ) -> None:
        path = web_stack_freshness.cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        assert web_stack_freshness.behind(now=NOW) == ()


class TestWhatHealthAndTheDoctorRead:
    def test_a_copy_renewed_since_the_release_matured_is_not_behind(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        stamp_the_copy(served, made_at=iso(NOW - 100 * DAY))
        web_stack_freshness.refresh(now=NOW)
        assert web_stack_freshness.behind(now=NOW)

        # A renewal that found the same packages only renews the stamp: still the newest.
        stamp_the_copy(served, made_at=iso(NOW - 100 * DAY), confirmed_at=iso(NOW - DAY))

        assert web_stack_freshness.behind(now=NOW) == ()

    def test_nothing_is_said_where_the_copy_is_not_what_runs_the_console(
        self, served: Path, monkeypatch: pytest.MonkeyPatch, requests: list[dict[str, Any]]
    ) -> None:
        stamp_the_copy(served, made_at=iso(NOW - 100 * DAY))
        web_stack_freshness.refresh(now=NOW)
        pretend_system(monkeypatch, DEBIAN_13)

        assert web_stack_freshness.behind(now=NOW) == ()

    def test_a_copy_that_says_when_it_was_made_in_no_way_is_not_judged(
        self, served: Path, requests: list[dict[str, Any]]
    ) -> None:
        marker = served / web_stack.MARKER_NAME
        data = json.loads(marker.read_text())
        data.pop("made_at")
        data.pop("confirmed_at")
        marker.write_text(json.dumps(data))
        web_stack_freshness.refresh(now=NOW)

        assert web_stack_freshness.behind(now=NOW) == ()


class TestThroughTheUpdateCheck:
    """The question to PyPI goes from where Noust already asks, and the one switch turns it off."""

    @pytest.fixture
    def asked(self, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
        done = threading.Event()
        monkeypatch.setattr(web_stack_freshness, "refresh", lambda **_kw: done.set() or True)
        return done

    def test_the_operator_who_turned_the_check_off_is_never_asked_anything(
        self, asked: threading.Event, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(UpdateChecker, "enabled", classmethod(lambda cls: False))

        UpdateChecker.refresh_web_stack()

        assert not asked.is_set()

    def test_with_the_check_on_it_asks(self, asked: threading.Event) -> None:
        UpdateChecker.refresh_web_stack()

        assert asked.is_set()

    def test_the_switch_is_the_configuration_key_of_the_check_and_is_read_every_time(
        self, asked: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("noust.core.config.DEFAULT_CONFIG_PATH", tmp_path / "config.yaml")
        Config.reset_instance()
        try:
            Config().set("updates.check", False)

            UpdateChecker.refresh_web_stack()

            assert not asked.is_set()

            Config().set("updates.check", True)

            UpdateChecker.refresh_web_stack()

            assert asked.is_set()
        finally:
            Config.reset_instance()

    def test_a_failure_of_the_look_is_logged_and_never_reaches_whoever_checked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(**_kw: object) -> bool:
            raise OSError("the cache is on fire")

        monkeypatch.setattr(web_stack_freshness, "refresh", boom)

        UpdateChecker.refresh_web_stack()

    def _network_check(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            UpdateChecker, "_detect_installation_method", classmethod(lambda cls: "pip")
        )
        monkeypatch.setattr(
            UpdateChecker, "_fetch_offer", classmethod(lambda cls, m: package_index.Offer())
        )
        monkeypatch.setattr(
            UpdateChecker, "_fetch_published_version", classmethod(lambda cls: None)
        )

    def test_a_check_that_reached_the_network_starts_the_look_where_a_copy_exists(
        self, served: Path, asked: threading.Event, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._network_check(monkeypatch)
        monkeypatch.setattr(UpdateChecker, "CACHE_FILE", served.parent / "version_check.json")

        UpdateChecker.check()

        assert asked.wait(timeout=10)

    def test_the_check_has_written_its_own_answer_before_the_look_starts(
        self, served: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._network_check(monkeypatch)
        cache = served.parent / "version_check.json"
        monkeypatch.setattr(UpdateChecker, "CACHE_FILE", cache)
        seen: list[bool] = []
        done = threading.Event()

        def look(**_kw: object) -> bool:
            seen.append(cache.exists())
            done.set()
            return True

        monkeypatch.setattr(web_stack_freshness, "refresh", look)

        UpdateChecker.check()

        assert done.wait(timeout=10)
        assert seen == [True]

    def test_a_server_with_no_copy_starts_nothing(
        self, tmp_path: Path, asked: threading.Event, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "nowhere")
        self._network_check(monkeypatch)
        monkeypatch.setattr(UpdateChecker, "CACHE_FILE", tmp_path / "version_check.json")
        started: list[object] = []
        real = threading.Thread

        def spy(*args: Any, **kwargs: Any) -> threading.Thread:
            started.append(kwargs.get("target"))
            return real(*args, **kwargs)

        monkeypatch.setattr(threading, "Thread", spy)

        UpdateChecker.check()

        # github's own reader is a thread of the check; the look at the packages is not started.
        assert UpdateChecker.refresh_web_stack not in started
        assert not asked.is_set()
