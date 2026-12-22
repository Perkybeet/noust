#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Make a list of calls to one server and say how each was answered, as JSON.

Reads ``{"base": "https://127.0.0.1:8443", "calls": [{"id", "method", "path", "token", "body",
"max_time"}]}`` on standard input, so no token is ever an argument, and writes one object per call:
``id``, ``status`` (0 when it could not be made), ``code`` (the ``error`` of a refusal), ``ms`` and the
first letters of a body that is not a success. The standard library is enough: the central's image has
nothing else.
"""

from __future__ import annotations

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

asked = json.loads(sys.stdin.read())
context = ssl._create_unverified_context()  # noqa: S323 - the harness's self-signed console


def one(call: dict) -> dict:
    headers = {"Accept": "application/json", **(call.get("headers") or {})}
    if call.get("token"):
        headers["Authorization"] = "Bearer " + call["token"]
    data = None
    if call.get("body") is not None:
        data = json.dumps(call["body"]).encode()
        headers["Content-Type"] = "application/json"
    limit = float(call.get("max_time", 20))
    request = urllib.request.Request(
        asked["base"] + call["path"], data=data, headers=headers, method=call["method"]
    )
    began = time.monotonic()
    raw = b""
    try:
        with urllib.request.urlopen(request, timeout=limit, context=context) as answer:
            status = answer.status
            while time.monotonic() - began < limit and len(raw) < 400_000:
                chunk = answer.read1(65536)
                if not chunk:
                    break
                raw += chunk
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read(4000)
    except (urllib.error.URLError, OSError) as exc:
        # A stream that stays open ends here, with what it had said.
        status = 200 if raw else 0
        raw = raw or str(exc).encode()
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    result = {
        "id": call["id"],
        "status": status,
        "ms": round((time.monotonic() - began) * 1000),
        "code": body.get("error") if isinstance(body, dict) else None,
    }
    if not 200 <= status < 300:
        result["said"] = raw[:300].decode("utf-8", "replace")
    if call.get("keep"):
        result["body"] = body if body is not None else raw[:2000].decode("utf-8", "replace")
    return result


with ThreadPoolExecutor(int(asked.get("threads", 3))) as pool:
    json.dump(list(pool.map(one, asked["calls"])), sys.stdout)
