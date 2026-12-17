# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a test of a ``noust.nginx.yaml`` says of the ports of its routes when they are not its subject."""

from __future__ import annotations

from noust.deployers.helpers.nginx_config import NginxRoute


def any_port(_route: NginxRoute) -> str | None:
    """
    Let a route go to any port.

    Args:
        _route: The route.

    Returns:
        None: nothing against it.
    """
    return None
