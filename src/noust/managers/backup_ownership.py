# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whose a backup is: the one place that resolves a backup named together with an application.

A backup belongs to the application it was taken of, which is what its sidecar records. An
operation that names both (a rollback, a drill) has been allowed on the application, so the
backup has to be one of that application's: any other is answered as one that does not exist,
which is also all that may be said of another team's. Putting a backup into another application
is an operation of its own (``BackupManager.restore`` with ``target_domain``), asked for by
whoever runs the server.

The applications are compared by their domain and never by the name of the folder the backups
are in: ``shop.a-b.example`` and ``shop-a.b.example`` are written to the same one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from noust.core.exceptions import BackupError
from noust.core.server_text import say

if TYPE_CHECKING:
    from noust.managers.backup_manager import BackupManager, BackupMetadata


def is_backup_of(metadata: BackupMetadata, domain: str) -> bool:
    """
    Tell whether a backup was taken of an application.

    Args:
        metadata: The backup.
        domain: The application.

    Returns:
        True when the domain its sidecar records is that one.
    """
    return metadata.domain.lower() == domain.lower()


def backup_of(manager: BackupManager, domain: str, backup_id: str) -> BackupMetadata:
    """
    Find a backup of an application by its identifier.

    Args:
        manager: The manager that holds the backups.
        domain: The application the caller was allowed to act on.
        backup_id: The backup asked for.

    Returns:
        Its metadata.

    Raises:
        BackupError: There is no such backup of that application: none has the identifier, or
            the one that does is of another. Both read the same.
    """
    metadata = manager.get_backup(backup_id)
    if metadata is None or metadata.id != backup_id or not is_backup_of(metadata, domain):
        raise BackupError.from_text(say("backup_manager.backup_found", backup_id=backup_id))
    return metadata
