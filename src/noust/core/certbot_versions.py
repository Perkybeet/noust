# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which certbot's nginx plugin can be used beside a ``server_names_hash_bucket_size`` of nginx's own.

To prove a name through nginx, the plugin writes ``server_names_hash_bucket_size 128;`` into the
``http`` block of ``nginx.conf`` for the length of the challenge, unless it finds the setting. Before
certbot 1.24 it looked only in ``nginx.conf`` itself, so a setting in a file that http includes
(the one ``noust setup init`` writes, or an operator's ``conf.d``) was not found, nginx saw it twice,
and refused to reload: the order failed. From 1.24 it reads the included files too
(certbot issue 5199). Ubuntu 22.04 packages 1.21.

This is the one decision, for the code that issues a certificate and for the setup that installs
the plugin.
"""

from __future__ import annotations

import re

from noust.core.nginx_versions import parse_version

#: The first certbot whose nginx plugin looks for the setting in the files http includes.
NGINX_PLUGIN_SEES_INCLUDES_SINCE = (1, 24, 0)


def version_of(output: str) -> str | None:
    """
    Read the version out of what ``certbot --version`` printed.

    Args:
        output: Its standard output and error, as the runner returned them.

    Returns:
        The version (``1.21.0``), or None when the output has none.
    """
    match = re.search(r"certbot (\S+)", output)
    return match.group(1) if match else None


def nginx_plugin_clashes(version: str | None) -> bool:
    """
    Say whether the nginx plugin of this certbot would add a setting beside one nginx already has.

    Args:
        version: What ``certbot --version`` reported (``1.21.0``), or None when it could not be
            read: nothing is then known against the plugin, which is what happens today.

    Returns:
        True when the version is known and older than the first that reads included files.
    """
    numbers = parse_version(version)
    return bool(numbers) and numbers < NGINX_PLUGIN_SEES_INCLUDES_SINCE
