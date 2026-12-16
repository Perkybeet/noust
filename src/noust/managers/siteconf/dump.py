# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Cut what ``nginx -T`` prints into the files it is made of.

``nginx -T`` tests the configuration and then prints every file it read, each after a
``# configuration file <path>:`` line. Whoever asks "which file says this" reads the dump with
this one splitter, and parses each file on its own: the dump as a whole is not a configuration.
"""

from __future__ import annotations

import re

_SECTION = re.compile(r"^# configuration file (.+):$", re.MULTILINE)


def sections(dump: str) -> list[tuple[str, str]]:
    """
    Split the output of ``nginx -T`` into its files.

    Args:
        dump: What ``nginx -T`` printed on its standard output.

    Returns:
        ``(path, text)`` for each file, in the order nginx read them; empty when the output holds
        no file (the test failed, or it is not a dump).
    """
    parts = _SECTION.split(dump)
    return [(parts[index], parts[index + 1]) for index in range(1, len(parts) - 1, 2)]
