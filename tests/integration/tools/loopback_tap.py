#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Write down every HTTP exchange with one loopback port: the method, the path, who it named, the status.

``loopback_tap.py PORT FILE``, as root, inside the node of a fleet: what a central asks of a server
arrives there through the SSH tunnel as plain HTTP on the loopback, so this is the one place that sees
every call a central makes, the ones of its own that no operator asked for included. Only the names of
the headers and the value of ``X-Noust-Actor`` are kept: no token, no body.
"""

from __future__ import annotations

import json
import re
import socket
import struct
import sys
import time

REQUEST = re.compile(rb"^(GET|POST|PUT|PATCH|DELETE|HEAD) (\S+) HTTP/1\.[01]\r\n")
RESPONSE = re.compile(rb"^HTTP/1\.[01] (\d{3})")

port = int(sys.argv[1])
out = open(sys.argv[2], "a", buffering=1, encoding="utf-8")
sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
sock.bind(("lo", 0))
sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
waiting: dict[tuple[int, int], dict[str, object]] = {}
while True:
    frame, address = sock.recvfrom(1 << 17)
    # A loopback packet is seen going out and coming in: one of the two is enough.
    if address[2] != 4 or frame[12:14] != b"\x08\x00" or frame[23] != 6:
        continue
    ip = 14 + (frame[14] & 0x0F) * 4
    src, dst = struct.unpack("!HH", frame[ip : ip + 4])
    if port not in (src, dst):
        continue
    payload = frame[ip + (frame[ip + 12] >> 4) * 4 :]
    if dst == port and (asked := REQUEST.match(payload)):
        head = payload.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")[1:]
        headers = dict(line.split(": ", 1) for line in head if ": " in line)
        names = {name.lower(): value for name, value in headers.items()}
        waiting[(src, dst)] = {
            "at": time.strftime("%H:%M:%S", time.gmtime()),
            "method": asked[1].decode(),
            "path": asked[2].decode("latin-1").split("?")[0],
            "actor": names.get("x-noust-actor"),
            "role": names.get("x-noust-actor-role"),
            "says": sorted(n for n in names if n.startswith("x-noust-")),
            "credential": "authorization" in names,
        }
    elif src == port and (answered := RESPONSE.match(payload)):
        exchange = waiting.pop((dst, src), None)
        if exchange is not None:
            exchange["status"] = int(answered[1])
            out.write(json.dumps(exchange) + "\n")
