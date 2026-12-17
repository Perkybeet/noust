# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ports a request may point a site at: those of the applications its caller manages."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from noust.core.server_text import say
from noust.core.teams import current_scope, scoped_store
from noust.managers.port_reach import is_port_of
from noust.web.permissions import Permission
from noust.web.permissions.enforce import PermissionDenied
from noust.web.permissions.team_roles import permissions_at


def require_ports(session: Mapping[str, Any], ports: Iterable[int | None]) -> None:
    """
    Refuse a port that no application the caller manages answers on.

    Seeing an application is not enough: publishing it is a decision of who manages it.

    Args:
        session: The authenticated payload.
        ports: The ports a site is to be pointed at.

    Raises:
        PermissionDenied: 403 ``instance_scope_required`` for any other port, unless the caller's
            role on the server manages its applications.
    """
    asked = {port for port in ports if port is not None}
    if not asked or current_scope().holds_on_server(Permission.APPS_MANAGE):
        return
    store = scoped_store()
    managed = [
        app
        for app in store.list_apps()
        if Permission.APPS_MANAGE
        in permissions_at(
            session, store.team_of_project(app.project_id), app.project_id, app.environment_id
        )
    ]
    for port in sorted(asked):
        if not is_port_of(port, managed):
            raise PermissionDenied.from_text(
                "instance_scope_required",
                Permission.APPS_MANAGE,
                say("scope.port_not_here", port=port),
            )
