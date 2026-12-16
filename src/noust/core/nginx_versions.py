# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What each version of nginx can be told, decided once.

A directive that arrived in a release is an error in the releases before it, so every place that
writes nginx text has to ask the same question of the same version: the site templates, the console's
translation of another web server's site, and the monorepo deployer that writes its own text. Asking
here keeps those answers from drifting apart (the version of nginx on Ubuntu 22.04, Debian 12 and
Ubuntu 24.04 is older than the directive, the one on Debian 13 and Ubuntu 26.04 is newer).

The version itself is read where it is printed: ``nginx -v`` and ``nginx -V`` through the runner, by
the web server manager and by the HTTP/3 check; this module only reads what they print.
"""

from __future__ import annotations

import re

__all__ = [
    "HTTP2_DIRECTIVE_SINCE",
    "http2_is_a_directive",
    "parse_version",
    "version_in_banner",
]

#: The first release with the ``http2`` directive. From it, ``listen ... http2`` is deprecated and
#: prints a warning at every reload; before it, ``http2 on;`` is an unknown directive and nginx
#: refuses the whole configuration.
HTTP2_DIRECTIVE_SINCE = (1, 25, 1)

_LEADING_NUMBERS = re.compile(r"\d+(?:\.\d+)*")
_BANNER = re.compile(r"nginx/(\d+(?:\.\d+)*)")


def parse_version(text: str | None) -> tuple[int, ...]:
    """
    Read a version number.

    Args:
        text: What the web server manager read (``1.24.0``), possibly with a distribution's
            suffix after it (``1.18.0 (Ubuntu)``).

    Returns:
        Its numbers; empty when there is none to read.
    """
    match = _LEADING_NUMBERS.match(text or "")
    return tuple(int(part) for part in match.group(0).split(".")) if match else ()


def version_in_banner(output: str) -> tuple[int, ...]:
    """
    Find nginx's version in what ``nginx -v`` or ``nginx -V`` printed.

    Args:
        output: The text (nginx prints it on standard error).

    Returns:
        The version's numbers; empty when the text has none.
    """
    match = _BANNER.search(output)
    return parse_version(match.group(1)) if match else ()


def http2_is_a_directive(version: tuple[int, ...]) -> bool:
    """
    Tell whether HTTP/2 is turned on with ``http2 on;`` and not on the ``listen`` line.

    Args:
        version: The version's numbers, as :func:`parse_version` returns them.

    Returns:
        True from nginx 1.25.1. A version nobody could read is False: the old form is the one
        every release accepts (the new ones only warn about it), while the new form is an error
        in the old ones.
    """
    return bool(version) and version >= HTTP2_DIRECTIVE_SINCE
