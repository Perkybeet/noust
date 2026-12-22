#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Open one WebSocket, type into it if asked, and say what came back, as JSON.

Reads ``{"url", "token", "send": [...], "until": "text", "seconds": 10}`` on standard input and writes
``opened``, ``found`` (whether ``until`` arrived), ``code`` and ``reason`` of the close, and the
beginning of what was received.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import sys
import time

asked = json.loads(sys.stdin.read())


async def main() -> dict:
    from websockets.asyncio.client import connect

    context = None
    if asked["url"].startswith("wss"):
        context = ssl._create_unverified_context()  # noqa: S323 - self-signed
    heard = ""
    until = asked.get("until")
    said: dict = {"opened": False, "found": False, "code": None, "reason": None}
    try:
        async with connect(
            asked["url"],
            additional_headers={"Authorization": "Bearer " + asked["token"]},
            ssl=context,
            open_timeout=25,
            proxy=None,
        ) as socket:
            said["opened"] = True
            for frame in asked.get("send") or []:
                await socket.send(json.dumps(frame))
            deadline = time.monotonic() + float(asked.get("seconds", 10))
            while time.monotonic() < deadline and not (until and until in heard):
                try:
                    heard += str(await asyncio.wait_for(socket.recv(), deadline - time.monotonic()))
                except TimeoutError:
                    break
            said["found"] = bool(until and until in heard)
            for frame in asked.get("bye") or []:
                await socket.send(json.dumps(frame))
    except Exception as exc:  # The probe's own boundary: whatever it was is its answer.
        said["reason"] = f"{type(exc).__name__}: {exc}"[:300]
        closed = getattr(exc, "rcvd", None)
        if closed is not None:
            said["code"], said["reason"] = closed.code, closed.reason
    said["heard"] = heard[:600]
    return said


json.dump(asyncio.run(main()), sys.stdout)
