#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Measure what Noust's two long-running processes use when nothing is happening (checklist N-04).

"Fits in 1 GB" is a claim, so it is measured here and the method is the one anybody can repeat:

- the console, ``noust-web``: the real FastAPI application under uvicorn, as
  ``scripts/console_server.py`` serves it (a seeded store, a model of systemd instead of the
  machine), left alone for the measuring window after a warm-up;
- the monitor, ``noust-monitor``: ``noust monitor run`` with its own scratch data directory.

For each, the resident memory (the process and its children), the processor time it used and the
number of threads and open files are read from the kernel with psutil once a second. The report
gives the median and the peak. It is a measure of Noust's own idle cost, not of the applications
it runs: those are whatever they are.

With ``--attach`` it measures the two units of a server where Noust is installed and running
(``noust-web`` and ``noust-monitor``, found through systemd) instead of starting its own copies:
the numbers of a real installation, which is how the integration harness measures them.

Usage:
    scripts/measure_idle.py                  Measure 60 seconds after a 15 second warm-up.
    scripts/measure_idle.py --seconds 120 --markdown   Print the table docs/requirements.md uses.
    scripts/measure_idle.py --json           Print the numbers as JSON.
    scripts/measure_idle.py --attach --json  Measure the installed units, as they are running.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parent.parent
MB = 1024 * 1024


def tree_usage(process: psutil.Process) -> tuple[int, int, int, float]:
    """
    Read the usage of a process and its children.

    Args:
        process: The process.

    Returns:
        ``(resident bytes, threads, open files, cpu seconds)`` summed over the tree.
    """
    resident = threads = files = 0
    cpu = 0.0
    for member in [process, *process.children(recursive=True)]:
        try:
            resident += member.memory_info().rss
            threads += member.num_threads()
            files += member.num_fds()
            times = member.cpu_times()
            cpu += times.user + times.system
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return resident, threads, files, cpu


def sample(process: psutil.Process, seconds: int) -> dict[str, float]:
    """
    Watch a process for a while.

    Args:
        process: The process.
        seconds: How long, one reading per second.

    Returns:
        The median and peak of the resident memory in megabytes, the processor use as a
        percentage of one core over the whole window, and the median threads and open files.
    """
    readings = []
    start_cpu = tree_usage(process)[3]
    started = time.monotonic()
    for _ in range(seconds):
        time.sleep(1)
        readings.append(tree_usage(process))
    elapsed = time.monotonic() - started
    end_cpu = readings[-1][3]
    resident = [r[0] / MB for r in readings]
    return {
        "memory_mb_median": round(statistics.median(resident), 1),
        "memory_mb_peak": round(max(resident), 1),
        "cpu_percent_of_one_core": round(100 * (end_cpu - start_cpu) / elapsed, 2),
        "threads": statistics.median(r[1] for r in readings),
        "open_files": statistics.median(r[2] for r in readings),
    }


#: What the interpreter that runs the console is asked, to say which packages it imports: the
#: system's own, or the copy Noust keeps for a system whose own are too old (``noust.core.web_stack``).
STACK_PROBE = """\
import json
from noust.core import web_stack
web_stack.activate_environment()
verdict = web_stack.system_verdict()
print(json.dumps({"where": verdict.where, "versions": dict(verdict.versions)}))
"""

#: How each way of installing says itself, and where the packages come from, in a sentence.
METHOD_TEXT = {
    "packages": "the packages of the system",
    "pip": "pip",
    "source tree": "a source tree",
}
WHERE_TEXT = {"system": "the system's own packages", "environment": "its own copy of the packages"}


def install_method(interpreter: str, *, tree: bool = False) -> str:
    """
    Say how Noust was installed from the interpreter that runs the console.

    Args:
        interpreter: The console's Python (its ``exe``).
        tree: The console is the checkout's own (the script started it), not an installation.

    Returns:
        ``source tree``, ``pip`` (the installer's virtual environment, ``/opt/noust``) or ``packages``
        (the interpreter of the system, whose packages the deb and the rpm install into).
    """
    if tree:
        return "source tree"
    return "pip" if interpreter.startswith("/opt/noust/") else "packages"


def read_stack(output: str) -> dict[str, Any] | None:
    """
    Read the answer of :data:`STACK_PROBE`: the last line, when it is a JSON object.

    Args:
        output: What the probe printed.

    Returns:
        The object, or None when the probe said nothing that can be read (Noust is not importable
        by that interpreter: no answer is not a failure of the measurement).
    """
    lines = output.strip().splitlines()
    if not lines:
        return None
    try:
        answer = json.loads(lines[-1])
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def stack_of(interpreter: str, environment: Mapping[str, str]) -> dict[str, Any] | None:
    """
    Ask an interpreter which packages the console imports.

    Args:
        interpreter: The Python to ask.
        environment: Its environment (``PYTHONPATH`` for a checkout).

    Returns:
        ``{"where": "system" | "environment", "versions": {...}}``, or None.
    """
    try:
        done = subprocess.run(
            [interpreter, "-c", STACK_PROBE],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=dict(environment),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return read_stack(done.stdout) if done.returncode == 0 else None


def installation(console: psutil.Process | None) -> dict[str, Any] | None:
    """
    Describe how Noust is installed where the console runs.

    Args:
        console: The console's main process, or None to describe this checkout.

    Returns:
        ``method`` and, when the interpreter answers, ``where`` and ``versions``; None when the
        process cannot be read.
    """
    if console is None:
        interpreter = sys.executable
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    else:
        try:
            interpreter = console.exe()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return None
        environment = dict(os.environ)
    described: dict[str, Any] = {"method": install_method(interpreter, tree=console is None)}
    stack = stack_of(interpreter, environment)
    if stack is not None:
        described.update(stack)
    return described


def unit_process(unit: str) -> psutil.Process:
    """
    Find the main process of a running systemd unit.

    Args:
        unit: The unit's name, such as ``noust-web``.

    Returns:
        Its main process.

    Raises:
        SystemExit: The unit is not running here, with which one.
    """
    shown = subprocess.run(
        ["systemctl", "show", "--property=MainPID", "--value", unit],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    pid = int(shown.stdout.strip() or 0)
    if pid <= 0:
        raise SystemExit(
            f"{unit} is not running on this machine; start it or measure without --attach"
        )
    return psutil.Process(pid)


def measure_unit(unit: str, seconds: int, warmup: int) -> dict[str, float]:
    """
    Measure a unit that is already running, idle, as it is.

    Args:
        unit: The unit's name.
        seconds: The measuring window.
        warmup: Seconds to let it settle first.

    Returns:
        The readings of :func:`sample`.
    """
    process = unit_process(unit)
    time.sleep(warmup)
    return sample(process, seconds)


def measure_console(seconds: int, warmup: int) -> dict[str, float]:
    """
    Start the console as the tests and the console's development use it, and measure it idle.

    Args:
        seconds: The measuring window.
        warmup: Seconds to let it settle first.

    Returns:
        The readings of :func:`sample`.
    """
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "console_server.py"), "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        if server.stdout is None:
            raise RuntimeError("the console server has no standard output")
        server.stdout.readline()  # the JSON line it prints once it accepts connections
        time.sleep(warmup)
        return sample(psutil.Process(server.pid), seconds)
    finally:
        server.terminate()
        server.wait(timeout=30)


def measure_monitor(seconds: int, warmup: int) -> dict[str, float]:
    """
    Run the monitor's loop in a scratch directory and measure it idle.

    Args:
        seconds: The measuring window.
        warmup: Seconds to let it settle first.

    Returns:
        The readings of :func:`sample`.
    """
    with tempfile.TemporaryDirectory() as scratch:
        env = {**os.environ, "NOUST_DATA_DIR": scratch}
        monitor = subprocess.Popen(
            [sys.executable, "-m", "noust", "monitor", "run"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=ROOT,
        )
        try:
            time.sleep(warmup)
            return sample(psutil.Process(monitor.pid), seconds)
        finally:
            monitor.terminate()
            monitor.wait(timeout=30)


def memory_gb() -> float:
    """
    Returns:
        The machine's memory in gigabytes, or the limit of the container it runs in when that is
        lower (a container shows the host's memory in ``/proc/meminfo``).
    """
    total = psutil.virtual_memory().total
    for limit_file in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            limit = int(Path(limit_file).read_text().split()[0])
        except (OSError, ValueError, IndexError):
            continue  # "max" is not a number: no limit here
        total = min(total, limit)
    return round(total / 1024**3, 1)


def environment() -> dict[str, Any]:
    """Returns: What the measurement ran on, so a number is never separated from its machine."""
    return {
        "python": platform.python_version(),
        "kernel": platform.release(),
        "cpus": len(os.sched_getaffinity(0)),
        "memory_gb": memory_gb(),
    }


def markdown(result: dict[str, Any]) -> str:
    """
    Render the readings as a table.

    Args:
        result: The measurement.

    Returns:
        Markdown.
    """
    env = result["environment"]
    rows = [
        "| Process | Memory (median) | Memory (peak) | Processor | Threads | Open files |",
        "|---|---|---|---|---|---|",
    ]
    for name in ("console", "monitor"):
        r = result[name]
        rows.append(
            f"| `noust-{'web' if name == 'console' else 'monitor'}` | {r['memory_mb_median']} MB | "
            f"{r['memory_mb_peak']} MB | {r['cpu_percent_of_one_core']} % of one core | "
            f"{int(r['threads'])} | {int(r['open_files'])} |"
        )
    window = result["seconds"]
    text = (
        "\n".join(rows)
        + f"\n\nMeasured over {window} seconds after a {result['warmup']} second warm-up, on Python "
        f"{env['python']}, {env['cpus']} logical processors and {env['memory_gb']} GB of memory.\n"
    )
    install = result.get("install")
    if install:
        versions = ", ".join(
            f"{name} {version}"
            for name, version in sorted(install.get("versions", {}).items())
            if version
        )
        where = WHERE_TEXT.get(install.get("where", ""), "")
        text += (
            f"Installed from {METHOD_TEXT.get(install['method'], install['method'])}"
            + (f"; the console imports {where} ({versions})" if where else "")
            + ".\n"
        )
    return text


def main(argv: list[str] | None = None) -> int:
    """
    Command line entry point.

    Args:
        argv: Arguments, defaulting to ``sys.argv``.

    Returns:
        0.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--seconds", type=int, default=60, help="the measuring window")
    parser.add_argument("--warmup", type=int, default=15, help="seconds to settle first")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--markdown", action="store_true", help="print the table the docs use")
    parser.add_argument(
        "--attach",
        action="store_true",
        help="measure the installed noust-web and noust-monitor units instead of starting copies",
    )
    args = parser.parse_args(argv)
    if args.attach:
        # Read before the window, while the unit is known to be running.
        install = installation(unit_process("noust-web"))
        console = measure_unit("noust-web", args.seconds, args.warmup)
        monitor = measure_unit("noust-monitor", args.seconds, args.warmup)
    else:
        install = installation(None)
        console = measure_console(args.seconds, args.warmup)
        monitor = measure_monitor(args.seconds, args.warmup)
    result = {
        "seconds": args.seconds,
        "warmup": args.warmup,
        "environment": environment(),
        "install": install,
        "console": console,
        "monitor": monitor,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.markdown:
        print(markdown(result))
    else:
        for name in ("console", "monitor"):
            print(name, json.dumps(result[name]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
