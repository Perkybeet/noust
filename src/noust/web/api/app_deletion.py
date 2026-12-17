# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What deleting an application asks of the caller besides managing the application."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from noust.deployers.lifecycle import deletion_databases
from noust.web.permissions import Permission
from noust.web.permissions.enforce import check_permission


def require_may_drop_databases(session: Mapping[str, Any], domain: str, *, asked: bool) -> None:
    """
    Ask for what dropping a database asks anywhere else, when the deletion drops one.

    Args:
        session: The authenticated payload, settled at the application's place.
        domain: The application.
        asked: Whether the deletion was asked to take the databases with it.

    Raises:
        PermissionDenied: 403 when the caller may delete the application and not its databases.
    """
    if asked and any(database.will_drop for database in deletion_databases(domain)):
        check_permission(session, Permission.DATABASES_MANAGE)
