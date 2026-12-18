# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A program Noust starts as root is never told by an application what to load.

Two ways a variable of an application reached one: ``runuser``, which runs as root until it has
switched to the account it was asked for and reads the loader's variables before it does (they
are set again after the switch, by ``env`` as the account, so the command still gets them), and
``docker compose``, which runs as root, is given the variables only a build gets, and reads some of
them for itself (where its plugins and credential helpers are) and starts those helpers as root.
"""

from __future__ import annotations

import pytest

from noust.core.command_environment import (
    LOADER_ENV,
    command_environment,
    for_docker_as_root,
    matches,
    switched,
)
from noust.core.runner import FakeRunner, SubprocessRunner
from noust.deployers.helpers.deployment_variables import BuildEnvironment

APP = {
    "LD_PRELOAD": "/var/www/apps/shop/current/x.so",
    "LD_LIBRARY_PATH": "/var/www/apps/shop/current/lib",
    "GCONV_PATH": "/var/www/apps/shop/current",
    "DATABASE_URL": "postgres://shop@localhost/shop",
    "NODE_OPTIONS": "--max-old-space-size=4096",
}


def test_runuser_is_not_given_what_its_loader_reads_and_the_command_still_is() -> None:
    argv, env = switched(["runuser", "-u", "shop", "--"], ["php", "artisan", "migrate"], APP)

    assert argv == [
        "runuser",
        "-u",
        "shop",
        "--",
        "env",
        f"LD_PRELOAD={APP['LD_PRELOAD']}",
        f"LD_LIBRARY_PATH={APP['LD_LIBRARY_PATH']}",
        f"GCONV_PATH={APP['GCONV_PATH']}",
        "php",
        "artisan",
        "migrate",
    ]
    assert env == {"DATABASE_URL": APP["DATABASE_URL"], "NODE_OPTIONS": APP["NODE_OPTIONS"]}


def test_nothing_is_added_when_there_is_nothing_to_set_again() -> None:
    argv, env = switched(["runuser", "-u", "shop", "--"], ["git", "log"], {"HOME": "/x"})

    assert argv == ["runuser", "-u", "shop", "--", "git", "log"]
    assert env == {"HOME": "/x"}


def test_the_switch_is_found_on_noust_s_path_and_the_command_on_the_application_s() -> None:
    argv, env = switched(
        ["runuser", "-u", "shop", "--"],
        ["node", "server.js"],
        {"PATH": "/var/www/apps/shop/bin:/usr/bin", "HOME": "/x"},
        root_path="/usr/sbin:/usr/bin",
    )

    assert argv == [
        "runuser",
        "-u",
        "shop",
        "--",
        "env",
        "PATH=/var/www/apps/shop/bin:/usr/bin",
        "node",
        "server.js",
    ]
    assert env == {"PATH": "/usr/sbin:/usr/bin", "HOME": "/x"}


def test_noust_s_own_path_is_not_set_again() -> None:
    argv, env = switched(
        ["runuser", "-u", "shop", "--"], ["git", "log"], {"PATH": "/usr/bin"}, root_path="/usr/bin"
    )

    assert argv == ["runuser", "-u", "shop", "--", "git", "log"]
    assert env == {"PATH": "/usr/bin"}


def test_a_command_run_as_root_itself_keeps_what_its_caller_gave() -> None:
    """Root's own commands (a build an operator chose to run as root) are the caller's decision."""
    assert command_environment(["npm", "ci"], {}, APP)["LD_PRELOAD"] == APP["LD_PRELOAD"]


def test_the_runner_switches_account_without_them_whoever_gave_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LD_AUDIT", "/usr/lib/x.so")
    args, env, redacted = SubprocessRunner()._prepare(["git", "status"], APP, "nobody", ())

    assert args[:5] == ["runuser", "-u", "nobody", "--", "env"]
    assert "LD_AUDIT=/usr/lib/x.so" in args
    assert args[-2:] == ["git", "status"]
    assert not [name for name in env if matches(name, LOADER_ENV)]
    assert env["DATABASE_URL"] == APP["DATABASE_URL"]
    assert list(redacted) == args


def test_the_fake_runner_records_what_the_real_one_would_start() -> None:
    runner = FakeRunner()
    runner.run(["git", "status"], user="nobody", env={"LD_LIBRARY_PATH": "/x"}, timeout=5)

    assert runner.calls[-1] == (
        "runuser",
        "-u",
        "nobody",
        "--",
        "env",
        "LD_LIBRARY_PATH=/x",
        "git",
        "status",
    )


def test_docker_compose_is_not_told_where_its_plugins_are_by_an_application() -> None:
    kept, left = for_docker_as_root(
        {
            **APP,
            "DOCKER_CONFIG": "/var/www/apps/shop/current/docker",
            "DOCKER_HOST": "tcp://203.0.113.9:2375",
            "PATH": "/var/www/apps/shop/current/bin",
            "HOME": "/var/www/apps/shop",
            "BUILDX_CONFIG": "/tmp/x",
            "TZ": "Europe/Madrid",
            "API_TOKEN": "t",
            "HTTPS_PROXY": "http://proxy.example.com:3128",
            "COMPOSE_PROFILES": "web",
            "DOCKER_DEFAULT_PLATFORM": "linux/amd64",
            "BUILDKIT_PROGRESS": "plain",
            "XDG_CONFIG_HOME": "",
        }
    )

    assert set(left) == {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "GCONV_PATH",
        "DOCKER_CONFIG",
        "DOCKER_HOST",
        "PATH",
        "HOME",
        "BUILDX_CONFIG",
    }
    assert kept == {
        "DATABASE_URL": APP["DATABASE_URL"],
        "NODE_OPTIONS": APP["NODE_OPTIONS"],
        "TZ": "Europe/Madrid",
        "API_TOKEN": "t",
        "HTTPS_PROXY": "http://proxy.example.com:3128",
        "COMPOSE_PROFILES": "web",
        "DOCKER_DEFAULT_PLATFORM": "linux/amd64",
        "BUILDKIT_PROGRESS": "plain",
        "XDG_CONFIG_HOME": "",
    }


def test_what_a_stack_is_built_with_goes_through_it() -> None:
    built = BuildEnvironment(
        extra={"DOCKER_CONFIG": "/var/www/apps/shop/x", "NPM_TOKEN": "t"},
        hidden=("LD_PRELOAD", "SECRET_KEY"),
        secrets=("t",),
    )

    # A hidden name stays hidden: empty, it loads nothing.
    assert built.blanked() == {"NPM_TOKEN": "t", "LD_PRELOAD": "", "SECRET_KEY": ""}


def test_every_loader_name_is_one_the_c_library_ignores_in_a_setuid_program() -> None:
    """The list is glibc's own (``unsecvars.h``), not a guess; a name taken out is said here."""
    glibc = {
        "GCONV_PATH",
        "GETCONF_DIR",
        "GLIBC_TUNABLES",
        "HOSTALIASES",
        "LD_*",
        "LOCALDOMAIN",
        "LOCPATH",
        "MALLOC_*",
        "NIS_PATH",
        "NLSPATH",
        "RESOLV_HOST_CONF",
        "RES_OPTIONS",
        "TMPDIR",
        "TZDIR",
    }
    assert set(LOADER_ENV) == glibc


#: Every call that starts a program as root with variables a caller chose (``env=`` without
#: ``user=`` or ``sandbox=``), per module, and what those variables are. A new one is looked at
#: before it is added: it must not hand an application's variables to a program run as root.
_OWN = "Noust's own: constants, credentials it keeps, a runtime it installed"
ROOT_WITH_ENV: dict[str, tuple[int, str]] = {
    "core/docker/registry.py": (3, _OWN),
    "core/ens/envelope.py": (1, _OWN),
    "core/package_family.py": (3, _OWN),
    "core/runner.py": (1, "the runner's own probe of a program"),
    "core/sealing.py": (1, _OWN),
    "core/utils.py": (1, "run_command, whose callers pass none"),
    "core/web_stack.py": (1, _OWN),
    "deployers/base/execution.py": (
        2,
        "a build an operator chose to run as root (no sandbox): it runs the repository's code "
        "as root by that decision, which its variables do not widen",
    ),
    "deployers/docker_compose.py": (
        3,
        "docker compose: the registry session and what a build is given, through "
        "BuildEnvironment.blanked (for_docker_as_root)",
    ),
    "deployers/helpers/container_image.py": (
        4,
        "docker build and login with Noust's names (NOUST_BUILD_SECRET_*, DOCKER_CONFIG of its "
        "own); railpack prepare with the build's variables, through for_docker_as_root",
    ),
    "deployers/helpers/preflight.py": (1, "git with Noust's credentials of the source"),
    "deployers/helpers/release_build.py": (3, "the PATH of a runtime Noust pinned"),
    "deployers/monorepo.py": (2, "as deployers/base/execution.py, for a workspace"),
    "deployers/php_fpm.py": (1, "composer's own switches, as root by the operator's choice"),
    "fleet/enroll.py": (2, _OWN),
    "managers/app_packages.py": (1, _OWN),
    "managers/authdns/engine.py": (1, _OWN),
    "managers/backup_destinations.py": (1, _OWN),
    "managers/backup_manager.py": (1, "its own run, whose callers pass none"),
    "managers/client_certs.py": (1, _OWN),
    "managers/cloudflared_install.py": (1, _OWN),
    "managers/database/base.py": (2, "the database's credentials, which Noust keeps"),
    "managers/database/replication_mysql.py": (1, _OWN),
    "managers/destination_patience.py": (1, _OWN),
    "managers/registry_logins.py": (2, _OWN),
    "managers/runtimes.py": (1, _OWN),
    "managers/self_update.py": (3, _OWN),
    "managers/server/pkg/apt.py": (1, _OWN),
    "managers/server/pkg/base.py": (4, _OWN),
    "managers/server/security_docker_user.py": (2, _OWN),
    "managers/server/security_fail2ban.py": (2, _OWN),
    "managers/server/security_firewall.py": (6, _OWN),
    "managers/server/security_logins.py": (1, _OWN),
    "managers/server/security_pending.py": (1, _OWN),
    "managers/server/security_sockets.py": (2, _OWN),
    "managers/server/security_sshd.py": (4, _OWN),
    "managers/server/updates.py": (1, _OWN),
    "managers/server_provision.py": (2, _OWN),
    "managers/source_manager.py": (3, "git with Noust's credentials of the source"),
    "managers/stack_drill.py": (1, "passwords it makes for a throwaway container"),
}


#: The runner's own ways to start a program, and the wrappers of it that take ``env=`` too.
_STARTS = ("run", "stream", "capture_to_file", "pty", "_run", "_run_command", "run_command")


def test_every_program_started_as_root_with_chosen_variables_is_known() -> None:
    import ast
    from collections import Counter
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "noust"
    found: Counter[str] = Counter()
    for path in sorted(src.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if called not in _STARTS:
                continue
            given = {keyword.arg for keyword in node.keywords}
            if "env" in given and not given & {"user", "sandbox"}:
                found[str(path.relative_to(src))] += 1
    assert dict(found) == {module: count for module, (count, _) in ROOT_WITH_ENV.items()}
