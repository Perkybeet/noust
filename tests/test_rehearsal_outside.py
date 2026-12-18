# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A rehearsal reads the services outside this server and changes nothing there.

A plan and ``--dry-run`` look at a DNS provider to say what would happen; the record a real run
would create, point elsewhere or delete is said, and the provider is not asked to.
"""

# The fixtures are imported rather than replicated, so there stays one definition of the machine.
# ruff: noqa: F811

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from click.testing import CliRunner

import noust.managers.dns as dns_package
from noust.core import rehearsal_scope
from noust.core.dns_store import DnsAccount, DnsStore
from noust.core.fs import DryRunFileSystem, set_fs
from noust.core.plans import engine
from noust.core.runner import get_runner, set_runner
from noust.core.store import get_store
from noust.deployers.plans.domains import plan_add_domain
from noust.managers.dns import records
from noust.managers.dns.accounts import DnsAccounts
from noust.managers.dns.provider import CHANGES, DnsProvider, RemoteRecord, Zone
from tests.support.dns_support import FakeProvider
from tests.support.domains import (  # noqa: F401  (fixtures, found by name)
    Machine,
    certs,
    domain_machine,
    machine,
    store,
    web,
)

ZONE = Zone(id="z-example.com", name="example.com")


@pytest.fixture
def provider(domain_machine: Machine, monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """An automatic DNS account that holds the application's zone."""
    account = FakeProvider("example.com")
    DnsStore(get_store()).save_account(DnsAccount(name="cf", kind="cloudflare", automatic=True))
    monkeypatch.setattr(DnsAccounts, "provider", lambda self, name: account)
    monkeypatch.setattr(records, "server_addresses", lambda *a, **k: ("8.8.4.4",))
    return account


def rehearsed(call: Any) -> engine.Rehearsal[Any]:
    return engine.rehearse(call)


class TestAPlan:
    def test_it_says_the_record_it_would_create_and_creates_none(self, provider):
        plan = plan_add_domain("example.com", "www.example.com")

        assert provider.calls == []
        assert not provider.holds("example.com", "www.example.com", "A", "8.8.4.4")
        said = [finding for finding in plan.findings if finding.code.startswith("plans.outside")]
        assert [(s.code, dict(s.params)) for s in said] == [
            (
                "plans.outside.dns_create",
                {
                    "type": "A",
                    "name": "www.example.com",
                    "content": "8.8.4.4",
                    "zone": "example.com",
                },
            )
        ]

    def test_it_reads_the_provider(self, provider):
        provider.seed("example.com", "www.example.com", "A", "203.0.113.9")

        plan_add_domain("example.com", "www.example.com")

        assert provider.calls == []
        assert provider.holds("example.com", "www.example.com", "A", "203.0.113.9")

    def test_a_record_it_would_point_elsewhere_or_delete_is_named(self, provider):
        zone = provider.zones()[0]
        record = provider.seed("example.com", "api.example.com", "A", "203.0.113.9")

        attempt = rehearsed(
            lambda: (
                provider.update_record(zone, record.id, "8.8.4.4"),
                provider.delete_record(zone, record.id),
            )
        )

        assert attempt.result == (replace(record, content="8.8.4.4"), True)
        assert [(s.code, s.params["name"]) for s in attempt.outside] == [
            ("plans.outside.dns_update", "api.example.com"),
            ("plans.outside.dns_delete", "api.example.com"),
        ]
        assert provider.calls == []
        assert provider.holds("example.com", "api.example.com", "A", "203.0.113.9")

    def test_a_record_that_is_not_there_is_not_deleted_either(self, provider):
        zone = provider.zones()[0]
        attempt = rehearsed(lambda: provider.delete_record(zone, "gone"))

        assert attempt.result is False
        assert attempt.outside == ()

    def test_outside_a_rehearsal_the_provider_is_asked(self, provider):
        zone = provider.zones()[0]
        provider.create_record(zone, "www.example.com", "A", "8.8.4.4")

        assert provider.calls == [("create", "A www.example.com 8.8.4.4")]


class TestDryRun:
    @pytest.fixture
    def dry_run(self, domain_machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        import noust.cli.app as cli_app

        monkeypatch.setattr(cli_app, "SubprocessRunner", lambda: domain_machine.runner)
        before = get_runner()
        yield None
        set_runner(before)
        set_fs(None)

    def test_adding_a_domain_says_the_record_and_creates_none(self, provider, dry_run):
        from noust.cli.app import cli

        result = CliRunner().invoke(
            cli, ["--dry-run", "domain", "add", "example.com", "www.example.com", "--no-cert"]
        )

        assert result.exit_code == 0, result.output
        assert provider.calls == []
        assert "would create the A record www.example.com -> 8.8.4.4 in example.com" in (
            result.output
        )

    def test_without_a_plan_the_filesystem_of_the_dry_run_keeps_it(self, provider):
        filesystem = DryRunFileSystem()
        set_fs(filesystem)
        try:
            provider.create_record(ZONE, "www.example.com", "A", "8.8.4.4")
        finally:
            set_fs(None)

        assert provider.calls == []
        assert filesystem.skipped == [
            "would create the A record www.example.com -> 8.8.4.4 in example.com"
        ]


# -- the next provider -------------------------------------------------------------------------


def _providers() -> list[type[DnsProvider]]:
    for module in pkgutil.iter_modules(dns_package.__path__, f"{dns_package.__name__}."):
        importlib.import_module(module.name)
    found: list[type[DnsProvider]] = []
    pending = list(DnsProvider.__subclasses__())
    while pending:
        kind = pending.pop()
        pending.extend(kind.__subclasses__())
        if kind.__module__.startswith("noust."):
            found.append(kind)
    return found


def test_every_provider_is_held_back_in_a_rehearsal() -> None:
    providers = _providers()
    assert {kind.__name__ for kind in providers} >= {
        "CloudflareProvider",
        "DigitalOceanProvider",
        "GandiProvider",
        "HetznerProvider",
        "IonosProvider",
        "Route53Provider",
    }
    for kind in providers:
        for change in CHANGES:
            method = getattr(kind, change)
            assert getattr(method, "withheld_in_rehearsal", False) or getattr(
                method, "__isabstractmethod__", False
            ), f"{kind.__name__}.{change}"


@pytest.mark.parametrize("kind", _providers(), ids=lambda kind: kind.__name__)
def test_no_provider_sends_a_change_in_a_rehearsal(
    kind: type[DnsProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Built with nothing: a provider that sent anything would fail before it got far."""
    if inspect.isabstract(kind):
        pytest.skip("an abstract base: its subclasses are the providers")
    found = RemoteRecord(id="r1", type="A", name="www.example.com", content="203.0.113.9")
    monkeypatch.setattr(kind, "get_record", lambda self, zone, record_id: found)
    provider = object.__new__(kind)
    said: list[object] = []
    with rehearsal_scope.scoped(runner=get_runner(), fs=DryRunFileSystem(), on_outside=said.append):
        provider.create_record(ZONE, "www.example.com", "A", "8.8.4.4")
        provider.update_record(ZONE, "r1", "8.8.4.4")
        provider.delete_record(ZONE, "r1")

    assert len(said) == 3


class TestTheChallengeOfACertificate:
    def test_its_record_is_said_and_not_published(self, provider):
        from noust.managers.dns.challenge import DnsChallenge

        challenge = DnsChallenge(accounts=DnsAccounts(), sleep=lambda seconds: None)
        attempt = rehearsed(lambda: challenge.present("cf", "www.example.com", "token-value"))

        assert provider.calls == []
        assert [(s.code, s.params["type"]) for s in attempt.outside] == [
            ("plans.outside.dns_create", "TXT")
        ]


class TestWhatARehearsalDoesNotReach:
    def test_a_thread_given_the_context_is_rehearsed_too(self, provider):
        import contextvars
        import threading

        zone = provider.zones()[0]

        def in_a_thread() -> None:
            context = contextvars.copy_context()
            worker = threading.Thread(
                target=context.run,
                args=(provider.create_record, zone, "www.example.com", "A", "8.8.4.4"),
            )
            worker.start()
            worker.join()

        attempt = rehearsed(in_a_thread)

        assert provider.calls == []
        assert len(attempt.outside) == 1

    def test_the_sets_of_records_are_written_only_by_the_three_changes(self) -> None:
        import ast
        from pathlib import Path

        writers = {"write_rrset", "remove_rrset"}
        callers = set()
        root = Path(dns_package.__file__).parent.parent.parent
        for path in sorted(root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef):
                    continue
                for node in ast.walk(function):
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in writers:
                        callers.add(f"{path.relative_to(root).as_posix()}:{function.name}")

        assert callers == {f"managers/dns/rrset.py:{change}" for change in CHANGES}, (
            "a set of records is changed only through a change a rehearsal holds back"
        )
