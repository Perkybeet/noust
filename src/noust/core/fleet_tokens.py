# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the name of a fleet token says of its central.

A server gives each central its own token, named ``fleet-<central>`` (and ``fleet-<central>.<n>``
when it is issued again). The name is how the server tells which central is calling
(:mod:`noust.fleet.central_calls`) and how it names the one that acted for a person in its audit
trail (:mod:`noust.core.audit.actor`); it lives here, below both, so there is one definition.

The name says which central and never that it is one: that is the token's ``fleet`` scope. So the
names are kept for those tokens (:func:`is_reserved_name`), and what asks which central is calling
asks :func:`central_calling`, which reads the scope first.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

__all__ = ["FLEET_SCOPE", "central_calling", "central_of_token", "is_reserved_name"]

#: The scope of a central's token, which is what makes it one.
FLEET_SCOPE = "fleet"

#: What the name of every fleet token starts with, and of no other token issued from now on.
_RESERVED = "fleet-"

#: A central's fleet token: ``fleet-<central>`` or ``fleet-<central>.<n>``. The one definition of
#: what a token's name says of its central.
_FLEET_TOKEN = re.compile(r"fleet-([a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?)(?:\.[0-9]+)?")


def central_of_token(token_name: str | None) -> str | None:
    """
    Args:
        token_name: The name of the token a request presented.

    Returns:
        The central it belongs to (``fleet-nas.2`` is ``nas``); None when it is not a fleet token.
    """
    if not token_name:
        return None
    match = _FLEET_TOKEN.fullmatch(token_name)
    return match.group(1) if match else None


def is_reserved_name(name: str) -> bool:
    """
    Args:
        name: The name asked for a token.

    Returns:
        Whether it is one only a central's token has.
    """
    return name.strip().lower().startswith(_RESERVED)


def central_calling(payload: Mapping[str, Any]) -> str | None:
    """
    Say which central a request comes from.

    Args:
        payload: The authenticated payload of the request.

    Returns:
        The central, or None for any credential that is not a fleet token, whatever its name.
    """
    if not payload.get("fleet"):
        return None
    return central_of_token(str(payload.get("token_name") or ""))
