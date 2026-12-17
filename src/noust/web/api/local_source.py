# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Who may name a directory of the server as a source, through the API.

Every route that takes a source asks here: a new application, its source, a clone, an import, the
workspaces of a repository, and the inspections and plans that only look at one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import Request

from noust.core.accounts.approvals import LOCAL_SOURCE_RULE
from noust.core.exceptions import SourceError
from noust.core.server_text import say
from noust.validators.source import is_upload_tree, validate_source
from noust.web.api.approvals import ensure_second_person
from noust.web.api.deps import actor_label, ensure_elevated, get_audit_logger, get_client_ip
from noust.web.refusal import refusal


def is_local_source(source: str) -> bool:
    """
    Report whether a source names a directory on this machine.

    Decided by :func:`noust.validators.source.validate_source`, the same
    classification :meth:`noust.managers.source_manager.SourceManager.fetch`
    acts on, so the answer here is what the build would actually do.

    Args:
        source: The source as the client sent it.

    Returns:
        True for a local path. A source that is not valid at all is not
        local: the fetch refuses it on its own, with its own reason.
    """
    try:
        kind, normalized = validate_source(source)
    except SourceError:
        return False
    # An uploaded archive is a directory Noust extracted itself, reached only by the identifier
    # it printed: it is not a path somebody typed, and so not the operator's privilege.
    return kind == "local" and not is_upload_tree(normalized)


def require_local_source_privilege(
    request: Request, session: Mapping[str, Any], source: str, *, deploys: bool
) -> None:
    """
    Refuse a local-path source to anyone but the operator in person.

    A build runs as root and copies the directory it is given into an
    application that is then served, so a local path reaches every file on
    the machine. The master token is root by definition; a console session
    may, once it has confirmed in sudo mode; an API token never may, whatever
    its scope, because it is a standing credential held by a script. Checked
    here, by every route that takes a source over HTTP; the CLI runs as root
    already and is not asked. Where the server asks for a second person, what
    deploys from the directory waits for one, whichever route asked for it.

    Args:
        request: The incoming request, for the audit record.
        session: The authenticated payload.
        source: The source as the client sent it.
        deploys: Whether an application is to be built from it, now or by its next update; False
            for a call that only looks at it (an inspection, a plan).

    Raises:
        HTTPException: 403 ``elevation_required`` for a console session that
            has not confirmed recently, 403 ``forbidden`` for any other
            credential; 202 ``approval_required`` when a second person decides.
    """
    if not is_local_source(source):
        return

    kind = session.get("type")
    if kind in ("master", "session"):
        if kind == "session":
            ensure_elevated(request, dict(session))
        if deploys:
            ensure_second_person(request, session, LOCAL_SOURCE_RULE)
        return

    audit = get_audit_logger()
    if audit:
        audit.record(
            action="apps.source",
            result="denied",
            client_ip=get_client_ip(request),
            actor=actor_label(session),
            resource=request.url.path,
            detail="local path source refused to a non-interactive credential",
        )
    raise refusal(
        403,
        say("tokens.local_source_needs_person"),
        error="forbidden",
        fields={"source": "local paths are not accepted from an API token"},
    )
