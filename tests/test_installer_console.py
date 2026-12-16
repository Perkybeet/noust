# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the installer does about the console (items 206 and 209).

``tests/support/installer_shell.py`` sources the real ``install.sh`` and calls its functions with a
directory of programs that only record what they were asked: nothing is installed, and what the
script asks of systemd, ``noust`` and the console is read back.

* the console is not "up" because its unit started: the installer asks for the session the page asks
  for first, and a console that does not answer is a failure, in the text, in the JSON and in the
  status (it was a green summary over a console that answered 422 on Debian 12);
* the access key is not printed when nobody is there to read it (``--json``, ``--token-file``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support.installer_shell import DESCRIBED_SERVER, Shell, dry_run, new_shell

pytestmark = pytest.mark.allow_subprocess

KEY = "access-key-0123456789abcdef-must-not-be-printed"

#: What a described server needs before ``post_install`` and ``finish`` can say their lines.
NOUST = r"""
case "$*" in
  "--version") echo "noust 4.4.0" ;;
  "web install --help")
    [ -f "$STATE/old-noust" ] || echo "  --remove-environment  Remove the copy"
    ;;
  "web enable --help")
    [ -f "$STATE/old-noust" ] || echo "  --token-file FILE  Write the key here"
    ;;
  "web install") exit "$(cat "$STATE/install-status" 2>/dev/null || echo 0)" ;;
  "web enable"*)
    [ -f "$STATE/enable-fails" ] && exit 1
    case "$*" in
      *--token-file*)
        # The real command writes the key to the file and says only where it is.
        file=$(printf '%s\n' "$*" | sed 's/.*--token-file //')
        printf '%s\n' "__KEY__" >"$file"
        echo "Access Token: in $file, readable by root only"
        ;;
      *) echo "Access Token: __KEY__" ;;
    esac
    ;;
esac
""".replace("__KEY__", KEY)

CURL = r"""
if [ -f "$STATE/restarted" ] && [ -f "$STATE/code-after-restart" ]; then
  code=$(cat "$STATE/code-after-restart")
else
  code=$(cat "$STATE/session-code" 2>/dev/null || echo 200)
fi
printf '%s' "$code"
[ "$code" = 000 ] && exit 7
exit 0
"""

SYSTEMCTL = r"""
case "$1" in
  is-active) cat "$STATE/active" 2>/dev/null || echo active ;;
  show) cat "$STATE/substate" 2>/dev/null || echo running ;;
  reset-failed) touch "$STATE/reset" ;;
  restart)
    # A unit that used up its starts refuses the restart until it is reset.
    if [ -f "$STATE/start-limit" ] && [ ! -f "$STATE/reset" ]; then exit 1; fi
    touch "$STATE/restarted"
    ;;
esac
"""


@pytest.fixture
def shell(tmp_path: Path) -> Shell:
    """A server where ``noust`` is 4.4, the console answers and nothing else is known."""
    machine = new_shell(tmp_path / "machine")
    machine.program("noust", NOUST)
    machine.program("curl", CURL)
    machine.program("systemctl", SYSTEMCTL)
    return machine


def unit(shell: Shell, exec_start: str | None = None) -> Path:
    """The console's unit as ``noust web enable`` wrote it."""
    path = shell.root / "noust-web.service"
    line = exec_start or "/usr/bin/noust web start --host 127.0.0.1 --port 8080 --under-systemd"
    path.write_text(f"[Service]\nExecStart={line}\n")
    return path


def finish(
    shell: Shell, *, json_mode: bool = False, token_file: str = "", unit_path: Path | None = None
) -> tuple[int, str, str, dict[str, object] | None]:
    """
    Run ``post_install`` and ``finish`` as ``main`` does, and read what they said.

    Returns:
        The status, the standard output, the standard error and, under ``--json``, the document.
    """
    path = unit_path or shell.root / "absent.service"
    lines = [DESCRIBED_SERVER, f"WEB_UNIT={path}", f"JSON={1 if json_mode else 0}"]
    lines.append(f"TOKEN_FILE_WANTED='{token_file}'")
    if json_mode:
        # Descriptor 3 is the real standard output and the rest goes to the error, as in main.
        lines.append("exec 3>&1 1>&2")
    lines += ["post_install", "finish"]
    done = shell.run("\n".join(lines) + "\n")
    document = json.loads(done.stdout) if json_mode and done.stdout.strip() else None
    return done.returncode, done.stdout, done.stderr, document


# ---------------------------------------------------------------------------
# 206: the console is asked, not assumed
# ---------------------------------------------------------------------------


def test_a_console_that_answers_is_a_finished_installation(shell: Shell) -> None:
    code, out, _err, _ = finish(shell)

    assert code == 0, out
    assert "Noust is installed." in out
    assert "does not work" not in out


def test_the_packages_are_made_ready_before_the_console_is_enabled(shell: Shell) -> None:
    finish(shell)

    calls = shell.calls()
    assert "noust web install" in calls
    assert calls.index("noust web install") < calls.index("noust web enable")


def test_a_console_that_takes_a_while_to_start_is_waited_for(shell: Shell) -> None:
    # 36 seconds on a server with one processor, the first time after boot: it listens late and
    # answers once its routes are made.
    shell.program(
        "curl",
        'n=$(cat "$STATE/tries" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"$STATE/tries"\n'
        'if [ "$n" -lt 15 ]; then printf 000; exit 7; fi; printf 200',
    )

    code, out, _err, _ = finish(shell)

    assert code == 0, out
    assert (shell.state / "tries").read_text().strip() == "15"


def test_the_wait_for_the_console_has_an_end(shell: Shell) -> None:
    (shell.state / "session-code").write_text("000")
    shell.program(
        "curl",
        'n=$(cat "$STATE/tries" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"$STATE/tries"\n'
        "printf 000; exit 7",
    )

    code, _out, _err, _ = finish(shell)

    assert code == 1
    # Ninety seconds in steps of three.
    assert (shell.state / "tries").read_text().strip() == "30"


def test_the_wait_for_the_console_is_a_number_of_seconds_the_operator_can_change(
    shell: Shell,
) -> None:
    shell.program(
        "curl",
        'n=$(cat "$STATE/tries" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"$STATE/tries"\n'
        "printf 000; exit 7",
    )

    done = shell.run(
        f"{DESCRIBED_SERVER}\nWEB_UNIT={shell.root}/absent\nJSON=0\nTOKEN_FILE_WANTED=''\n"
        "post_install\nfinish\n",
        env={"NOUST_CONSOLE_WAIT": "9"},
    )

    assert done.returncode == 1
    assert (shell.state / "tries").read_text().strip() == "3"


def test_a_console_that_answers_422_is_a_failure_with_the_commands_that_mend_it(
    shell: Shell,
) -> None:
    (shell.state / "session-code").write_text("422")

    code, out, _err, _ = finish(shell)

    assert code == 1
    assert "the console does not work" in out
    assert "noust web install" in out
    assert "systemctl reset-failed noust-web" in out
    assert "systemctl restart noust-web" in out
    assert "journalctl -u noust-web" in out
    assert "Noust is installed." not in out
    assert "To open the console from your computer" not in out


def test_a_console_that_does_not_answer_at_all_is_a_failure(shell: Shell) -> None:
    (shell.state / "session-code").write_text("000")

    code, out, _err, _ = finish(shell)

    assert code == 1
    assert "the console does not work" in out


@pytest.mark.parametrize("answer", ["200", "401", "403", "404"])
def test_a_console_that_refuses_a_stranger_is_a_console_that_works(
    shell: Shell, answer: str
) -> None:
    (shell.state / "session-code").write_text(answer)

    code, _out, _err, _ = finish(shell)

    assert code == 0


@pytest.mark.parametrize("answer", ["422", "500", "502", "503"])
def test_the_answers_that_mean_the_console_is_broken(shell: Shell, answer: str) -> None:
    (shell.state / "session-code").write_text(answer)

    code, _out, _err, _ = finish(shell)

    assert code == 1


def test_the_json_of_a_console_that_does_not_answer_is_an_error_with_the_whole_document(
    shell: Shell,
) -> None:
    (shell.state / "session-code").write_text("422")

    code, _out, _err, document = finish(shell, json_mode=True)

    assert code == 1
    assert document is not None
    assert document["status"] == "error"
    assert "sign-in session" in str(document["error"])
    assert "noust web install" in str(document["error"])
    console = document["console"]
    assert isinstance(console, dict)
    assert console["state"] == "failed"
    # The rest of what was done is still told: the version and the platform are not lost.
    assert document["version"] == "4.4.0"
    assert document["platform"] == {
        "id": "debian",
        "version_id": "12",
        "arch": "amd64",
        "support": "supported",
    }


def test_the_json_of_a_console_that_works_is_ok_and_names_the_file_of_the_key(
    shell: Shell,
) -> None:
    code, _out, _err, document = finish(shell, json_mode=True)

    assert code == 0
    assert document is not None
    assert document["status"] == "ok"
    assert "error" not in document
    assert document["console"] == {
        "state": "new",
        "address": "127.0.0.1:8080",
        "url": "http://localhost:8080/login?with=token",
        "tunnel": "ssh -N -L 8080:127.0.0.1:8080 root@203.0.113.7",
        "token_file": "/root/noust-access-token",
    }


def test_a_console_that_will_not_start_is_a_failure_too(shell: Shell) -> None:
    (shell.state / "enable-fails").write_text("")

    code, out, err, _ = finish(shell)

    assert code == 1
    assert "The console did not start" in err
    assert "the console does not work" in out


def test_a_console_left_broken_by_an_earlier_release_is_mended_not_left(shell: Shell) -> None:
    # 4.3 set the console up on Debian 12 and it has answered 422 since: the installer that
    # upgrades it gives it its packages and restarts it, which keeps its unit and its key.
    (shell.state / "session-code").write_text("422")
    (shell.state / "code-after-restart").write_text("200")

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0, out
    calls = shell.calls()
    assert "noust web install" in calls
    assert "systemctl restart noust-web.service" in calls
    assert calls.index("noust web install") < calls.index("systemctl restart noust-web.service")
    assert "noust web enable" not in " ".join(calls)


def test_the_repair_resets_a_unit_that_used_up_its_starts_before_it_restarts_it(
    shell: Shell,
) -> None:
    # Ten failed starts in ten minutes and systemd refuses the next one ("start request repeated
    # too quickly") until the unit is reset: the loop a console on packages too old is in.
    (shell.state / "session-code").write_text("422")
    (shell.state / "code-after-restart").write_text("200")
    (shell.state / "start-limit").write_text("")

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0, out
    calls = shell.calls()
    assert "systemctl reset-failed noust-web.service" in calls
    assert calls.index("systemctl reset-failed noust-web.service") < calls.index(
        "systemctl restart noust-web.service"
    )


def test_a_unit_that_keeps_restarting_is_mended_without_waiting_for_it(shell: Shell) -> None:
    # Ubuntu 22.04 on 4.3: pydantic cannot read the console's models, so the service fails and
    # systemd starts it again, with nothing ever listening.
    (shell.state / "session-code").write_text("000")
    (shell.state / "substate").write_text("auto-restart")
    (shell.state / "code-after-restart").write_text("200")
    shell.program(
        "curl",
        'echo x >>"$STATE/curl-calls"\n'
        'if [ -f "$STATE/restarted" ]; then printf 200; exit 0; fi\n'
        "printf 000; exit 7",
    )

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0, out
    assert "systemctl restart noust-web.service" in shell.calls()
    # It was told by the unit and not by waiting out the minute and a half.
    assert len((shell.state / "curl-calls").read_text().split()) <= 3


def test_a_console_that_was_just_restarted_by_the_package_is_waited_for_not_restarted(
    shell: Shell,
) -> None:
    # The upgrade's own restart takes 24 to 36 seconds to answer on one processor: nothing is
    # listening yet, and the unit is starting, which is not a failure.
    (shell.state / "active").write_text("activating")
    (shell.state / "substate").write_text("start")
    shell.program(
        "curl",
        'n=$(cat "$STATE/tries" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"$STATE/tries"\n'
        'if [ "$n" -lt 8 ]; then printf 000; exit 7; fi; printf 200',
    )

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0, out
    assert not any(call.startswith("systemctl restart") for call in shell.calls())
    assert "noust web install" not in shell.calls()


def test_a_console_that_stays_silent_while_its_unit_runs_is_a_failure_not_a_restart(
    shell: Shell,
) -> None:
    shell.program("curl", "printf 000; exit 7")

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 1
    assert "the console does not work" in out
    assert not any(call.startswith("systemctl restart") for call in shell.calls())


def test_a_console_that_works_is_not_touched_again(shell: Shell) -> None:
    code, _out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0
    assert not any(call.startswith("systemctl restart") for call in shell.calls())
    assert "noust web install" not in shell.calls()


def test_a_console_that_was_stopped_on_purpose_stays_stopped(shell: Shell) -> None:
    (shell.state / "active").write_text("inactive")
    (shell.state / "session-code").write_text("000")

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 0, out
    assert not any(call.startswith("systemctl restart") for call in shell.calls())
    assert "leaving it stopped" in out


def test_a_console_that_is_still_broken_after_the_repair_is_a_failure(shell: Shell) -> None:
    (shell.state / "session-code").write_text("422")

    code, out, _err, _ = finish(shell, unit_path=unit(shell))

    assert code == 1
    assert "the console does not work" in out


def test_the_console_is_asked_where_its_unit_says_it_listens(shell: Shell) -> None:
    shell.program("curl", 'echo "$*" >>"$STATE/urls"; printf 200')
    path = unit(shell, "/usr/bin/noust web start --host 127.0.0.1 --port 9191 --under-systemd")

    finish(shell, unit_path=path)

    asked = (shell.state / "urls").read_text()
    assert "http://127.0.0.1:9191/api/auth/session" in asked


def test_a_console_bound_to_every_address_is_asked_on_the_loopback(shell: Shell) -> None:
    shell.program("curl", 'echo "$*" >>"$STATE/urls"; printf 200')
    path = unit(shell, "/usr/bin/noust web start --host 0.0.0.0 --port 8080 --under-systemd")

    finish(shell, unit_path=path)

    assert "http://127.0.0.1:8080/api/auth/session" in (shell.state / "urls").read_text()


def test_a_console_that_serves_tls_is_not_asked_in_plain_http(shell: Shell) -> None:
    # A request in plain HTTP cannot judge it, and a check that cannot judge must not fail a
    # server that works.
    (shell.state / "session-code").write_text("000")
    path = unit(
        shell,
        "/usr/bin/noust web start --host 127.0.0.1 --port 8443 --self-signed --under-systemd",
    )

    code, _out, _err, _ = finish(shell, unit_path=path)

    assert code == 0
    assert not any(call.startswith("systemctl restart") for call in shell.calls())


def test_a_noust_without_the_packages_command_is_warned_about_and_still_asked(
    shell: Shell,
) -> None:
    # --version 4.3.0: the release that has no `web install --remove-environment` is not
    # an error, the session is what says whether the console works.
    (shell.state / "old-noust").write_text("")

    code, _out, err, _ = finish(shell)

    assert code == 0
    assert "does not give the console packages of its own" in err
    assert "noust web install" not in shell.calls()


def test_no_console_asks_nothing_of_it(shell: Shell) -> None:
    driver = (
        f"{DESCRIBED_SERVER}\nNO_CONSOLE=1\nJSON=0\nTOKEN_FILE_WANTED=''\npost_install\nfinish\n"
    )

    done = shell.run(driver)

    assert done.returncode == 0, done.stdout
    assert not any(call.startswith(("curl", "noust web")) for call in shell.calls())


# ---------------------------------------------------------------------------
# 209: the access key is not printed when nobody is there to read it
# ---------------------------------------------------------------------------


def test_under_json_the_key_goes_to_a_file_and_never_to_the_output(shell: Shell) -> None:
    code, out, err, document = finish(shell, json_mode=True)

    assert code == 0
    assert "noust web enable --token-file /root/noust-access-token" in shell.calls()
    assert KEY not in out + err
    assert document is not None
    assert document["console"]["token_file"] == "/root/noust-access-token"  # type: ignore[index]
    assert "cat /root/noust-access-token" in err


def test_an_option_names_the_file_without_json(shell: Shell) -> None:
    target = shell.root / "key"

    code, out, err, _ = finish(shell, token_file=str(target))

    assert code == 0
    assert f"noust web enable --token-file {target}" in shell.calls()
    assert KEY not in out + err
    assert target.read_text().strip() == KEY
    assert f"in {target}" in out
    assert "box above" not in out


def test_an_interactive_install_still_shows_the_key_in_the_box(shell: Shell) -> None:
    code, out, _err, _ = finish(shell)

    assert code == 0
    assert "noust web enable" in shell.calls()
    assert not any("--token-file" in call for call in shell.calls())
    assert "Its access token is in the box above" in out


def test_a_noust_that_cannot_keep_the_key_in_a_file_says_it_prints_it(shell: Shell) -> None:
    (shell.state / "old-noust").write_text("")

    code, _out, err, document = finish(shell, json_mode=True)

    assert code == 0
    assert "cannot keep the console's access key out of the output" in err
    assert document is not None
    assert document["console"]["token_file"] is None  # type: ignore[index]


# ---------------------------------------------------------------------------
# The options, as the dry run shows them
# ---------------------------------------------------------------------------


def test_the_dry_run_says_the_console_is_prepared_asked_and_where_the_key_goes(
    tmp_path: Path,
) -> None:
    done = dry_run(tmp_path, "--json")

    said = done.stderr
    assert "[dry-run] noust web install" in said
    assert "[dry-run] noust web enable --token-file /root/noust-access-token" in said
    assert "ask the console for its sign-in session" in said
    assert json.loads(done.stdout)["console"]["token_file"] == "/root/noust-access-token"


def test_the_dry_run_without_json_keeps_the_key_in_the_box(tmp_path: Path) -> None:
    done = dry_run(tmp_path)

    assert "[dry-run] noust web enable\n" in done.stdout
    assert "--token-file" not in done.stdout


def test_the_option_names_the_file_and_the_variable_does_the_same(tmp_path: Path) -> None:
    by_option = dry_run(tmp_path, "--token-file", "/etc/noust-key")
    by_variable = dry_run(tmp_path, env={"NOUST_TOKEN_FILE": "/etc/noust-key"})

    for done in (by_option, by_variable):
        assert "[dry-run] noust web enable --token-file /etc/noust-key" in done.stdout


@pytest.mark.parametrize("wrong", ["key", "./key", "/tmp/a b", "/tmp/key;reboot", "/tmp/dir/"])
def test_a_file_that_is_not_an_absolute_plain_path_is_a_usage_error(
    tmp_path: Path, wrong: str
) -> None:
    done = dry_run(tmp_path, "--token-file", wrong)

    assert done.returncode == 2
    assert "--token-file is an absolute path" in done.stderr
    assert "[dry-run]" not in done.stdout


def test_the_help_says_where_the_key_goes(tmp_path: Path) -> None:
    done = dry_run(tmp_path, "--help")

    assert "--token-file FILE" in done.stdout
    assert "/root/noust-access-token" in done.stdout


def test_the_wait_for_the_console_must_be_a_number(tmp_path: Path) -> None:
    done = dry_run(tmp_path, env={"NOUST_CONSOLE_WAIT": "later"})

    assert done.returncode == 2
    assert "NOUST_CONSOLE_WAIT is a number of seconds" in done.stderr
