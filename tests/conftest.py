# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Shared test fixtures.

The important thing in this file is :func:`forbid_real_subprocess`. It is
autouse, so every test in the suite runs with real process execution disabled.
Any code path that shells out without going through an injected
:class:`~noust.core.runner.CommandRunner` fails loudly instead of silently
touching the developer's machine.

Tests that genuinely need to spawn a process, such as the runner's own tests,
opt out with ``@pytest.mark.allow_subprocess``.
"""

from __future__ import annotations

import errno
import ipaddress
import os
import stat
import subprocess
import sys
import unittest
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from noust.core.fs import set_fs
from noust.core.runner import FakeRunner, set_runner
from tests.support.areas import AREAS, mark_by_area
from tests.support.console_patch_support import patch_console

# Fixtures that many modules asked for and defined the same way, needing nothing a lean environment
# lacks (this file is loaded by every run): a module that defines its own still wins, so the import
# only gives the rest of them the common one.
from tests.support.fixtures import (  # noqa: F401 - pytest finds the fixtures in this module
    audited,
    cli_runner,
    events,
    fs,
    isolated_panel_config,
    log,
    scheduler,
    secrets,
    store,
    systemd_dir,
    zoneinfo,
)
from tests.support.patience_clock import PatienceClock
from tests.support.sharding import parse_shard, select


class RealSubprocessAttempted(AssertionError):
    """Raised when a test tries to execute a real process."""


def pytest_addoption(parser: pytest.Parser) -> None:
    """
    Add ``--shard K/N``, which keeps one slice of the suite.

    Args:
        parser: The command line parser.
    """
    parser.addoption(
        "--shard",
        action="store",
        default=None,
        metavar="K/N",
        help=(
            "run only slice K of N of the suite, cut by whole test files "
            "(NOUST_TEST_SHARD=K/N does the same; CI runs one slice per machine)"
        ),
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """
    Mark every test with its area, then keep the slice this run was asked for.

    The markers go on before pytest applies ``-m``, which is why this runs first. Every xdist
    worker collects the whole suite and applies the same cut, so they agree on what the run is
    made of without being told.

    Args:
        config: The pytest configuration object.
        items: The collected tests; the ones outside the slice are removed in place.
    """
    mark_by_area(items)
    spec = config.getoption("--shard") or os.environ.get("NOUST_TEST_SHARD")
    if not spec:
        return
    kept, dropped = select(items, *parse_shard(spec))
    config.hook.pytest_deselected(items=dropped)
    items[:] = kept


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Iterator[None]:
    """
    Let go of what a test of a class kept on ``self``, once the test and its fixtures are done.

    pytest keeps every collected item for the whole run, and an item keeps the instance of its
    class. The console's tests keep their client on ``self``, and a client holds the application
    built for it (about 25 MiB of routes and validators): a worker held every one of them, twenty
    after three hundred tests, until the run ended, and CI's runner ran out of memory. Each test
    has an instance of its own, so nothing reads it afterwards. A ``unittest`` case's instance is
    the framework's and keeps its state for the report, so it is left as it is.

    Args:
        item: The test that has just run.
        nextitem: The one that runs after it, if any.

    Yields:
        Control to the teardown proper; the instance is emptied after it, whatever its outcome.
    """
    try:
        return (yield)
    finally:
        instance = getattr(item, "instance", None)
        if instance is not None and not isinstance(instance, unittest.TestCase):
            vars(instance).clear()


def pytest_configure(config: pytest.Config) -> None:
    """
    Register the markers this suite uses.

    Args:
        config: The pytest configuration object.
    """
    for area, what in AREAS.items():
        config.addinivalue_line(
            "markers", f"{area}: tests of {what} (the files named test_{area}_*)"
        )
    config.addinivalue_line(
        "markers",
        "allow_subprocess: permit this test to execute real processes",
    )
    config.addinivalue_line(
        "markers",
        "shares_module_store: the module's own fixture opens the store its tests share",
    )
    config.addinivalue_line(
        "markers",
        "allow_sockets: permit this test to open real network connections",
    )
    config.addinivalue_line(
        "markers",
        "real_ownership: let RealFileSystem.set_owner really chown (to this account only)",
    )
    config.addinivalue_line(
        "markers",
        "real_drill: let a scheduled backup run the restore drill it would run when one is due",
    )
    config.addinivalue_line(
        "markers",
        "real_requirements: let a recipe's install really ask what runtimes and engines exist",
    )
    config.addinivalue_line(
        "markers",
        "real_listeners: let the registry of held ports read the sockets the runner reports",
    )
    config.addinivalue_line(
        "markers",
        "real_app_containers: let the Overview ask Docker which containers of applications are broken",
    )


@pytest.fixture(autouse=True)
def forbid_real_subprocess(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """
    Make real process execution fail for the duration of a test.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("allow_subprocess"):
        return

    def _blocked(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args")
        raise RealSubprocessAttempted(
            f"This test tried to execute a real process: {argv!r}. "
            "Route the call through a CommandRunner and inject a FakeRunner, "
            "or mark the test with @pytest.mark.allow_subprocess."
        )

    for name in ("run", "Popen", "call", "check_call", "check_output", "getoutput"):
        monkeypatch.setattr(subprocess, name, _blocked, raising=False)


@dataclass
class OwnershipChange:
    """
    One hand-over :meth:`~noust.core.fs.RealFileSystem.set_owner` was asked for.

    Attributes:
        path: The entry.
        user: Account it was given to.
        group: Group it was given to.
        mode: Mode it was given.
    """

    path: Path
    user: str
    group: str
    mode: int


@pytest.fixture(autouse=True)
def restore_drill_not_due(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep a scheduled backup's test from running the restore drill that follows it.

    A schedule runs a drill when the last good one is old (``backup.drill_days``),
    which on a store that never had one is always: a test about the backup's own
    notifications would otherwise find a drill's. The tests of the drill opt out
    with ``@pytest.mark.real_drill``.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("real_drill"):
        return
    monkeypatch.setattr("noust.managers.restore_drill.drill_due", lambda *args, **kwargs: False)


@pytest.fixture(autouse=True)
def patience_clock(monkeypatch: pytest.MonkeyPatch) -> PatienceClock:
    """
    Make a patient call to a backup destination wait on a clock that only moves.

    A call that works waits half a minute and then two between its attempts
    (``noust.managers.destination_patience``); no test may wait for that, so the pause only moves a
    clock the call also reads its ceiling from. A test that wants to know what was waited asks for
    this fixture.

    Args:
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        The clock, with every pause it was asked for.
    """
    clock = PatienceClock()
    monkeypatch.setattr("noust.managers.destination_patience._monotonic", clock.monotonic)
    monkeypatch.setattr("noust.managers.destination_patience._sleep", clock.sleep)
    return clock


@pytest.fixture(autouse=True)
def resend_timer_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep a copy that is owed from writing a systemd timer into the machine the suite runs on.

    The first copy that cannot be sent brings the timer that sends it again along
    (``noust.managers.backup_sending.install_resend_timer``); a test of anything that sends a
    backup owes copies, and none of them is a test of the timer. The tests of the timer call the real
    function (``tests/test_backup_resend_timer.py``).

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    monkeypatch.setattr("noust.managers.backup_sending.install_resend_timer", lambda: None)


@pytest.fixture(scope="session")
def _env_loader_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("env-loader")


@pytest.fixture(autouse=True)
def builds_isolated_until_checked(monkeypatch: pytest.MonkeyPatch, _env_loader_dir: Path) -> None:
    """
    Start every test with builds in a user namespace of their own, the record of a check aside.

    What a build's check found is process-wide (``noust.core.build_isolation``): a test whose
    runner fails the check would otherwise leave every later test of its worker without the
    property and waiting on a lock.

    Args:
        monkeypatch: Patching helper, scoped to the test.
        _env_loader_dir: A directory of the suite's own.
    """
    monkeypatch.setattr("noust.core.build_isolation._isolated", True)
    monkeypatch.setattr(
        "noust.core.paths.BUILD_ISOLATION_FILE", _env_loader_dir / "build-isolation"
    )
    monkeypatch.setattr("noust.core.paths.BUILD_LOCK_FILE", _env_loader_dir / "noust-builds.lock")


@pytest.fixture(autouse=True)
def chown_of_no_release_in_particular(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Build every ``chown`` as on a release that has one, whatever release the suite runs on.

    Ubuntu 26.04 ships another program as ``chown`` and GNU's beside it, which is the one a tree is
    handed over with (``noust.core.appdir.permissions.chown_tree``). The test of that choice puts one
    of its own there (``tests/test_permissions.py``).

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    monkeypatch.setattr("noust.core.appdir.permissions.GNU_CHOWN", Path("/nonexistent/gnuchown"))


@pytest.fixture(autouse=True)
def env_loader_outside_the_machine(monkeypatch: pytest.MonkeyPatch, _env_loader_dir: Path) -> None:
    """
    Keep a unit written with an application's .env from writing its loader into the machine.

    A unit that loads an application's file is written with ``noust-env@``, whose loader is a copy
    of ``noust.core.env_reading`` under the state directory (``noust.core.unit_env_guard``); the
    template goes beside the unit, in the test's own systemd directory.

    Args:
        monkeypatch: Patching helper, scoped to the test.
        _env_loader_dir: A directory of the suite's own.
    """
    monkeypatch.setattr("noust.core.paths.ENV_LOADER", _env_loader_dir / "env-load")


@pytest.fixture(autouse=True)
def recipe_requirements_unchecked(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Let a recipe be planned without asking the machine what it has installed.

    The gate before a recipe's install (:func:`noust.recipes.requirements.refuse_unmet`)
    asks the runtime manager and the database engines what the server has,
    which a test about something else neither has nor wants. The tests of the
    gate itself call it directly or opt out with ``@pytest.mark.real_requirements``.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("real_requirements"):
        return
    monkeypatch.setattr("noust.recipes.deploy.refuse_unmet", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def machine_ports_unread(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep a test that picks a port from asking the machine which sockets listen.

    The registry of who holds which port (:class:`~noust.managers.port_claims.PortClaims`)
    reads what the kernel says listens, through the runner, and the compose file of every
    stack. A test about something else that creates an application or a preview neither has
    a runner to answer nor wants the answer to depend on the machine it runs on, so by
    default nothing listens, no stack publishes a port and SSH is on 22. The
    tests of the registry and of the checks built on it read the sockets a ``FakeRunner``
    reports and opt out with ``@pytest.mark.real_listeners``.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("real_listeners"):
        return
    monkeypatch.setattr("noust.managers.port_claims.listening_sockets", lambda *a, **k: [])
    monkeypatch.setattr("noust.managers.port_claims.ssh_port", lambda *a, **k: 22)
    monkeypatch.setattr("noust.managers.port_claims.stack_published_ports", lambda *a, **k: [])


@pytest.fixture(autouse=True)
def app_containers_unread(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep the Overview from asking Docker which containers of applications are broken.

    The list of what needs attention reads the containers an application owns where the machine has
    Docker (:func:`noust.web.api.overview.app_container_problems`), and a test that answers the
    Overview for the sake of its figures has a machine that "has Docker" (see below) and no runner to
    answer it. By default no container is broken; the tests of that list model a machine with
    Docker and opt out with ``@pytest.mark.real_app_containers``.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("real_app_containers"):
        return
    monkeypatch.setattr("noust.web.api.overview.app_container_problems", lambda: [])


@pytest.fixture(autouse=True)
def machine_facts_modelled(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep a test from asking the machine what it has, and give it an ordinary server.

    The session says which functions work here, and for that it reads the machine: systemd, a
    web server, Docker (four questions to the engine), root and the journal
    (:func:`noust.central.machine.read_machine_facts`). A test that signs in has neither a
    runner to answer nor any wish for the answer to depend on the machine it runs on (a
    developer's has Docker, CI's may not), so by default the machine has all of it. The tests of
    the facts themselves call the function they import by name, which this does not replace, and
    the tests of what a machine without something is given say it with their own facts.

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    from noust.central.machine import MachineFacts

    everything = MachineFacts(systemd=True, web_server=True, docker=True, root=True, journal=True)
    monkeypatch.setattr("noust.central.machine.read_machine_facts", lambda *a, **k: everything)


@pytest.fixture(autouse=True)
def platform_detected_per_test() -> Iterator[None]:
    """
    Make every test detect the platform from its own runner and its own files.

    :func:`noust.managers.server.host.detect_platform` remembers the platform for the
    life of the process, because a console's machine does not change under it. A worker
    of the suite runs hundreds of tests, each with a machine of its own: a transactional
    system one test modelled answered the next test's removal of a database engine, which
    then refused to remove it. The module is only looked up, never imported, so a test
    that never reached it pays nothing.
    """
    host = sys.modules.get("noust.managers.server.host")
    if host is not None:
        host.reset_platform_cache()
    yield
    host = sys.modules.get("noust.managers.server.host")
    if host is not None:
        host.reset_platform_cache()


@pytest.fixture(autouse=True)
def preview_dns_offline(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep the build of a preview from resolving its name through the public DNS.

    The job of a preview resolves the name it is about to take
    (:func:`noust.managers.preview_dns.problem_with`) so that the log says so when it points
    elsewhere. A test of something else has no resolver to ask and no interest in what the
    internet says that day, so by default the check cannot be made, which it treats as nothing to
    say. The tests of the check pass their own, or replace ``_default_check``.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("allow_sockets"):
        return

    def unreachable(domain: str, **kwargs: object) -> object:
        raise OSError("the test suite does not resolve " + domain)

    monkeypatch.setattr("noust.managers.preview_dns._default_check", lambda: unreachable)


@pytest.fixture(autouse=True)
def ownership_changes(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[OwnershipChange]:
    """
    Record hand-overs instead of making them, keeping their other effects.

    A chown to another account needs root, which the suite never is, and the
    accounts a test names (``redis``, ``www-data``) need not exist here. So
    the owner is recorded rather than changed, while a symbolic link is still
    refused and the mode is still applied without following one: what the
    callers rely on keeps happening for real.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        The hand-overs, in order.
    """
    from noust.core import fs as fs_module

    changes: list[OwnershipChange] = []
    if request.node.get_closest_marker("real_ownership"):
        return changes

    def record(_self: object, path: Path, *, user: str, group: str, mode: int) -> None:
        if not os.path.lexists(path):
            # A file the FakeRunner was asked to produce (a ``cp``, a
            # ``gzip -dc``) and so never did: there is nothing to change.
            changes.append(OwnershipChange(path, user, group, mode))
            return
        if stat.S_ISLNK(path.lstat().st_mode):
            raise OSError(errno.ELOOP, "refusing to change the owner through a link", str(path))
        fs_module._chmod_entry(path, mode & 0o777)
        changes.append(OwnershipChange(path, user, group, mode))

    monkeypatch.setattr(fs_module.RealFileSystem, "set_owner", record)
    return changes


class PortProbe:
    """
    Stands in for a connection attempt against a port.

    Attributes:
        closed: Ports that refuse connections. Everything else answers, which
            keeps "systemd says active" meaning "running" for the tests that
            are not about the probe.
        taken: Ports something else already holds, so the panel cannot bind
            them. Empty by default: a test machine is not required to have
            8080 free for the suite to pass.
        asked: Every port that was checked, in order.
    """

    def __init__(self) -> None:
        self.closed: set[int] = set()
        self.taken: set[int] = set()
        self.asked: list[int] = []

    def in_use(self, host: str, port: int) -> bool:
        """
        Answer whether the panel's address is already bound.

        Args:
            host: Ignored.
            port: The port asked about.

        Returns:
            True when the test declared this port taken.
        """
        self.asked.append(port)
        return port in self.taken

    def __call__(self, port: int, host: str = "127.0.0.1", timeout: float = 0.0) -> bool:
        """
        Answer whether a port accepts connections.

        Args:
            port: The port asked about.
            host: Ignored; recorded by the caller's signature only.
            timeout: Ignored.

        Returns:
            True unless the test declared this port closed.
        """
        self.asked.append(port)
        return port not in self.closed


@pytest.fixture(autouse=True)
def offline_resolver(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Resolve every host name without asking a DNS server.

    :func:`noust.core.outbound.resolve_host` is what every feature that sends a
    request to a configured host asks first; left alone it would query the
    resolver of the machine the suite runs on, slowly and differently on every
    machine. An address literal resolves to itself, ``localhost`` to loopback,
    a name under ``.private.test`` to a private address, and anything else to
    one public address. A test about the guard replaces it again.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("allow_sockets"):
        return

    def resolve(host: str) -> tuple[str, ...]:
        try:
            return (str(ipaddress.ip_address(host)),)
        except ValueError:
            pass
        if host == "localhost":
            return ("127.0.0.1",)
        if host.endswith(".private.test"):
            return ("10.0.0.5",)
        return ("93.184.216.34",)

    monkeypatch.setattr("noust.core.outbound.resolve_host", resolve)


@pytest.fixture(autouse=True)
def no_package_index_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Keep the update check from reading GitHub, PyPI or a package repository.

    :func:`noust.core.package_index.fetch` is the one place that module touches
    the network. Left alone, a test that runs a check (the version endpoint,
    the CLI banner, ``noust health``) would make a real request, whose answer
    is whatever the internet says that day. It fails as an unreachable network
    does, which every caller already treats as "nothing known"; a test that
    wants an answer replaces it.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if request.node.get_closest_marker("allow_sockets"):
        return

    def unreachable(url: str, **kwargs: object) -> bytes:
        raise OSError(f"the test suite does not read {url}")

    monkeypatch.setattr("noust.core.package_index.fetch", unreachable)


@pytest.fixture(autouse=True)
def ports(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> PortProbe | None:
    """
    Stop the application state probe from opening real connections.

    :func:`~noust.core.app_state.resolve_state` asks the port whether anything
    answers, because a systemd unit can be active while the application behind
    it is refusing every request. In a test that would reach the developer's
    own machine and give a different answer depending on what happens to be
    listening, so it is replaced here.

    Args:
        request: The pytest request, used to honour the opt-out marker.
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        The probe, so a test can declare which ports refuse connections.
    """
    if request.node.get_closest_marker("allow_sockets"):
        return None

    probe = PortProbe()
    monkeypatch.setattr("noust.core.app_state.port_answers", probe)
    patch_console(monkeypatch, "_port_in_use", probe.in_use)
    # And the request the console's start makes to be sure it works, for the same reason.
    patch_console(monkeypatch, "_session_problem", lambda host, port: None)
    return probe


@pytest.fixture(autouse=True)
def outside_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Run every test as if from a terminal, whatever started the suite.

    A process systemd started carries ``INVOCATION_ID``, and Noust reads it: the monitor runs a web
    server's configuration test through ``systemd-run``, and the audit names the actor ``systemd``.
    A CI runner's jobs run under systemd, so with it set the tests saw another program than on a
    laptop. A test that wants it sets it.

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    monkeypatch.delenv("INVOCATION_ID", raising=False)


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """
    Give every test a home directory of its own, empty and outside ``tmp_path``.

    The observation store, the metrics database, the per-user store, cache and
    state directories all default to ``Path.home()`` when they are asked. With
    one shared home a test run wrote into the developer's real
    ``~/.local/share/noust``, and under ``pytest -n`` the workers opened the
    same ``metrics.db`` and saw each other's rows. It is a sibling of
    ``tmp_path`` rather than a child so tests that list ``tmp_path`` still
    find only what they wrote; the ``sandbox`` fixture still points ``HOME``
    at ``tmp_path`` for the tests that want that.

    Args:
        tmp_path_factory: Session temporary directory factory.
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        The home directory.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for variable in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(variable, raising=False)
    # Resolved when the class was defined, so it still names the real home:
    # a package-index refresh under test forgets the check by removing it.
    from noust.core.update_checker import UpdateChecker

    monkeypatch.setattr(
        UpdateChecker, "CACHE_FILE", home / ".cache" / "noust" / "version_check.json"
    )
    return home


@pytest.fixture(autouse=True)
def isolated_metrics_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Start every test without the console's metrics store an earlier one opened.

    ``web.metrics_collector`` keeps one store for the process, opened on the first read under
    whatever ``HOME`` that test had. The next test on the same worker inherited it, and once
    that home was removed a read of ``/api/fleet/metrics`` failed with "unable to open database
    file" depending on which file the worker had run before. Only a module already imported can
    hold one, so the console is not imported for the tests that never touch it.

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    module = sys.modules.get("noust.web.metrics_collector")
    if module is not None:
        monkeypatch.setattr(module, "_store", None)


@pytest.fixture(autouse=True)
def isolated_compose_models(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """
    Keep the judged models of Compose stacks in a directory of the test's own.

    Args:
        tmp_path_factory: Session temporary directory factory.

    Yields:
        The directory.
    """
    from noust.core import paths

    directory = tmp_path_factory.mktemp("compose-models")
    # A patcher of its own: a test that undoes its monkeypatch midway still keeps this one.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(paths, "COMPOSE_MODELS_DIR", directory)
        yield directory


@pytest.fixture(autouse=True, scope="module")
def store_per_module() -> Iterator[None]:
    """
    Every test module starts without a store and leaves none behind.

    ``isolated_store_paths`` keeps a store that was there before a test began, since that is
    how a module's own fixture shares one with its tests. Kept across modules, the same rule
    handed a module the store an earlier module had left open (with its applications: a second
    ``docs.example.com`` refused as a conflict), depending on which modules a worker ran first.
    """
    from noust.core import store as store_module

    store_module.NoustStore.reset_instance()
    yield
    store_module.NoustStore.reset_instance()


@pytest.fixture(autouse=True)
def isolated_store_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[None]:
    """
    Point the store's default locations inside the test's own directory.

    ``USER_DB_PATH`` is computed from ``Path.home()`` when the module is
    imported, so redirecting ``HOME`` inside a test is too late: a test that
    reached ``get_store()`` without a store fixture opened the developer's real
    ``~/.local/share/noust/noust.db`` - and, on a machine that also ran a newer
    Noust, failed on its schema. The system location is redirected too, so a
    test run as root can never touch ``/var/lib/noust``. Tests that pin their
    own paths still do; their monkeypatch runs after this one.

    A store open when the test begins is closed, unless the module says its own fixture opened
    it (``shares_module_store``): whatever else left one open (a job an earlier test queued and
    did not wait for, which opened the store after that test's teardown) would hand this test
    another test's database, with its applications.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Patching helper, scoped to the test.
        request: The test, for its markers.
    """
    from noust.core import store as store_module

    monkeypatch.setattr(store_module, "USER_DB_PATH", tmp_path / "user-store" / "noust.db")
    monkeypatch.setattr(store_module, "DEFAULT_DB_PATH", tmp_path / "system-store" / "noust.db")
    # The class itself: a test may replace the name with a fake for its own
    # duration, and that fake is still in place when this teardown runs.
    store_class = store_module.NoustStore
    if (
        store_class._instance is not None
        and request.node.get_closest_marker("shares_module_store") is None
    ):
        store_class.reset_instance()
    before = store_class._instance
    yield
    # A store that something opened during this test (the delivery ledger of a
    # notification, say) lives in this test's directory, which the next test
    # must not inherit. One that was there before the test began (a module's
    # fixture) is left alone.
    if store_class._instance is not before:
        store_class.reset_instance()


@pytest.fixture(autouse=True)
def isolated_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """
    Keep the audit trail inside the test's own directory and off the host's journal.

    A CLI command under test records ``cli.command``; without this it would
    write to ``/etc/noust`` (or fail to, and flag the audit trail as broken
    for the next test) and send a datagram to the developer's own journald.
    ``NOUST_WEB_STATE_DIR``, when a test sets it, still decides the location,
    exactly as it does for the console.

    Yields:
        Nothing; the process-wide audit state is forgotten on the way out.
    """
    from noust.core import audit, paths
    from noust.core.audit import ledger, sinks

    def default_log_path() -> Path:
        state = paths.getenv("WEB_STATE_DIR")
        return Path(state) / audit.LOG_NAME if state else tmp_path / "audit-state" / audit.LOG_NAME

    monkeypatch.setattr(sinks, "JOURNALD_SOCKET", tmp_path / "no-journald.socket")
    monkeypatch.setattr(audit, "default_log_path", default_log_path)
    audit.reset()
    yield
    ledger.uninstall_ledger()
    audit.reset()


@pytest.fixture(autouse=True)
def quiet_deploy_events() -> Iterator[None]:
    """
    Keep the default deployment listeners (notifications, GitHub) out of tests.

    A test that deploys must not try to notify a channel or call GitHub; a
    test of a listener calls it directly or subscribes explicitly.

    Yields:
        Nothing; the listeners are forgotten on the way out.
    """
    from noust.core import deploy_events

    deploy_events.reset()
    deploy_events.suspend_defaults(True)
    yield
    deploy_events.reset()
    deploy_events.suspend_defaults(False)


@pytest.fixture(autouse=True)
def default_filesystem() -> Iterator[None]:
    """
    Put the process-wide filesystem back to the real one after every test.

    ``--dry-run`` swaps a :class:`~noust.core.fs.DryRunFileSystem` in globally,
    and a CLI test that exercised it left it installed for whatever ran next:
    a later test's store then refused to create its database file, and only
    when the two happened to run in that order.

    Yields:
        Nothing; the reset happens on the way out.
    """
    yield
    set_fs(None)


@pytest.fixture(autouse=True)
def default_runner() -> Iterator[None]:
    """
    Put the process-wide runner back to the default after every test.

    ``--dry-run`` installs a :class:`~noust.core.runner.DryRunRunner` as well as
    the rehearsing filesystem, and a CLI test that exercised it left it for the
    next test in the same worker: the internal authority's real ``openssl``
    then printed nothing and the test failed, only in that order.

    Yields:
        Nothing; the reset happens on the way out.
    """
    yield
    set_runner(None)


@pytest.fixture(autouse=True)
def fresh_upstream_answers() -> Iterator[None]:
    """
    Forget what the remote said about any application, before and after every test.

    :func:`~noust.deployers.lifecycle.check_upstream` reuses an answer for a
    few seconds; one test's remote must not answer the next test's question.

    Yields:
        Nothing; the answers are dropped on the way in and out.
    """

    def forget() -> None:
        lifecycle = sys.modules.get("noust.deployers.lifecycle")
        if lifecycle is not None:
            lifecycle._upstream_answers.clear()

    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def delivery_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep zero downtime by default out of the tests that are not about it.

    A new application that can run twice converts to blue and green right
    after its first deployment answered; the tests of every deployer, recipe
    and job build new applications on fakes that know nothing of instances.
    A test about the default patches ``noust.core.delivery.current`` itself.

    Args:
        monkeypatch: Patching helper, scoped to the test.
    """
    from noust.core import delivery

    monkeypatch.setattr(
        delivery, "current", lambda **_kwargs: delivery.DeliverySettings(zero_downtime=False)
    )


@pytest.fixture
def unsearchable(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """
    Make what is inside a directory fail the way a directory the user cannot search does.

    ``chmod 000`` would do it, except that root searches anything, and the
    suite also runs as root. The entries of the directory answer every question
    about them with ``PermissionError`` (EACCES), which is what a user other
    than root gets from a root-owned ``/etc/noust``. ``Path.exists`` raises it
    on Python 3.12 and swallows it on later versions, so each way of asking is
    covered, not just the one the code under test happens to use today.

    Args:
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        A function taking the directory whose entries become unreachable. The
        directory itself stays visible.
    """

    def deny(directory: Path) -> None:
        denied = Path(directory)

        def guard(name: str) -> None:
            original = getattr(Path, name)

            def wrapper(self: Path, *args: object, **kwargs: object) -> object:
                if self.parent == denied:
                    raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(self))
                return original(self, *args, **kwargs)

            monkeypatch.setattr(Path, name, wrapper)

        for method in ("stat", "exists", "is_file", "is_dir", "read_text", "open"):
            guard(method)

    return deny


@pytest.fixture
def runner() -> FakeRunner:
    """
    Provide a FakeRunner installed as the process-wide runner.

    Returns:
        The fake runner, for scripting responses and asserting on calls.
    """
    from tests.support.compose_model import ComposeThatResolves

    # A Compose stack starts from the model Compose resolves it to: the fake prints one for it.
    fake = ComposeThatResolves()
    set_runner(fake)
    try:
        yield fake
    finally:
        set_runner(None)


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    Provide an isolated filesystem root with HOME pointed at it.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Patching helper, scoped to the test.

    Returns:
        The sandbox root.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


@pytest.fixture
def real_config(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """
    Provide the process-wide configuration, backed by a file of the test's own.

    The compliance controls read the configuration on every call, so a test that wants
    one on sets it here and finds it forgotten when the test ends.

    Returns:
        The configuration singleton.
    """
    from noust.core.config import Config

    monkeypatch.setattr("noust.core.config.DEFAULT_CONFIG_PATH", sandbox / "etc" / "config.yaml")
    Config.reset_instance()
    yield Config()
    Config.reset_instance()
