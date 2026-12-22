#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Ask several pages through the web server, over and over, and write down every change of answer.

``watch_pages.py LOG INTERVAL HOST/PATH...``: one thread per page; a line per change, ``TIME PAGE
STATUS`` (a connection refused or a timeout is a status too), and, when it is told to stop, how many
requests each page had and how many were not what the page answered first. A line ``TIME machine
SECONDS`` is a moment this process itself was not run: an answer lost in it is the machine's.
"""

from __future__ import annotations

import http.client
import signal
import sys
import threading
import time

STOP = threading.Event()
LOCK = threading.Lock()


def ask(host: str, path: str) -> str:
    """
    Args:
        host: The site's name.
        path: The path.

    Returns:
        The status, or the name of the error.
    """
    connection = http.client.HTTPConnection("127.0.0.1", 80, timeout=10)
    try:
        connection.request("GET", path, headers={"Host": host})
        response = connection.getresponse()
        response.read()
        return str(response.status)
    except (OSError, http.client.HTTPException) as exc:
        return type(exc).__name__
    finally:
        connection.close()


def watch(page: str, log: str, interval: float, totals: dict[str, tuple[int, int]]) -> None:
    """
    Args:
        page: ``host/path``.
        log: The file of the changes.
        interval: Seconds between two requests.
        totals: Where the counts go.
    """
    host, _, path = page.partition("/")
    first = last = ""
    asked = different = 0
    while not STOP.is_set():
        status = ask(host, "/" + path)
        asked += 1
        first = first or status
        different += status != first
        if status != last:
            last = status
            with LOCK, open(log, "a", encoding="utf-8") as out:
                out.write(f"{time.time():.2f} {page} {status}\n")
        totals[page] = (asked, different)
        STOP.wait(interval)


def heartbeat(log: str) -> None:
    """
    Write down each second this process asked to wait and was given back much later.

    Args:
        log: The file of the changes.
    """
    while not STOP.is_set():
        before = time.monotonic()
        time.sleep(0.05)
        late = time.monotonic() - before
        if late > 1:
            with LOCK, open(log, "a", encoding="utf-8") as out:
                out.write(f"{time.time():.2f} machine {late:.1f}\n")


def main() -> None:
    """Watch until told to stop, then write the counts."""
    log, interval, pages = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    totals: dict[str, tuple[int, int]] = {}
    threads = [threading.Thread(target=watch, args=(p, log, interval, totals)) for p in pages]
    threads.append(threading.Thread(target=heartbeat, args=(log,)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with open(log, "a", encoding="utf-8") as out:
        for page, (asked, different) in sorted(totals.items()):
            out.write(f"total {page} asked={asked} different={different}\n")


if __name__ == "__main__":
    main()
