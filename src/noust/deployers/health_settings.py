# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What an application's health check may ask, judged where it is stored.

The gate connects from this server to ``127.0.0.1``, where databases, engines and Docker itself answer, and
says whether the answer was the expected one. So a check asks the application it is of: a port it was given
or one it answers on. Who runs the server may point one anywhere.

:func:`checked_extras` is asked by ``lifecycle.set_health_check``, the only caller of the writer, whatever
the way in.
"""

from __future__ import annotations

from noust.core.app_health_store import HealthExtras, validated
from noust.core.permission_catalog import Permission
from noust.core.server_text import say
from noust.core.store import App, NoustStore
from noust.managers.port_reach import ports_given_to, require_port_of


def checked_extras(app: App, extras: HealthExtras, *, store: NoustStore) -> HealthExtras:
    """
    Check what a health check asks beyond its path, its statuses and its wait.

    Args:
        app: The application.
        extras: What the caller asked for.
        store: The store.

    Returns:
        The same settings, normalised.

    Raises:
        ValidationError: A value is not one the gate can use.
        NoustPermissionError: 403 for a port that is not the application's, unless the caller's role on
            the server manages its applications.
    """
    extras = validated(extras)
    if extras.port is not None and extras.port not in ports_given_to(app, store=store):
        require_port_of(
            extras.port,
            [app],
            Permission.APPS_MANAGE,
            field="port",
            refusal=say("scope.health_port_not_here", port=extras.port, domain=app.domain),
            store=store,
        )
    return extras
