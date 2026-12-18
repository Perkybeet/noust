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
are in: ``shop.a-b.example`` and ``shop-a.b.example`` are written to the same one. And a domain is
not an application: once one is deleted its backups stay (to restore it from), and the next
application made on the name, by any team, is another one. A backup of an application is one its
sidecar names by its id on this server, or, for a sidecar without one (an older one, or one taken on
another server), one taken since the application was made. What an earlier application on the
name left is the server's, restored by whoever runs it with ``target_domain``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from noust.core.app_history import moment
from noust.core.exceptions import BackupError
from noust.core.server_text import say

if TYPE_CHECKING:
    from noust.core.store import App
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


def taken_of(metadata: BackupMetadata, app: App) -> bool:
    """
    Tell whether a backup was taken of an application, and not of an earlier one on its domain.

    The id a sidecar records is read when this server wrote it (``origin``): another server's ids
    are its own. It is not held to the sidecar's MAC, like the domain beside it: what writes the
    backup folder can write either, and a restore checks the MAC on its own.

    Args:
        metadata: The backup.
        app: The application as the store holds it now.

    Returns:
        True when the backup names its domain and is of it: by its id, or, without one, taken
        since the application was made.
    """
    from noust.managers.backup_manager import server_id

    if not is_backup_of(metadata, app.domain):
        return False
    if metadata.app_id is not None and metadata.origin == server_id():
        return metadata.app_id == app.id
    taken, made = moment(metadata.created_at), moment(app.created_at)
    return taken is not None and made is not None and taken >= made


def _belongs(metadata: BackupMetadata, domain: str) -> bool:
    """
    Args:
        metadata: A backup.
        domain: The application named with it.

    Returns:
        Whether the backup is of the application that holds the domain now; of the domain, when
        none does (a deleted application's backups, which only the server's operations reach).
    """
    from noust.core.store import get_store

    app = get_store().get_app(domain)
    return is_backup_of(metadata, domain) if app is None else taken_of(metadata, app)


def backups_of(manager: BackupManager, domain: str) -> list[BackupMetadata]:
    """
    List the backups of the application that holds a domain now.

    Args:
        manager: The manager that holds the backups.
        domain: The application.

    Returns:
        Its backups, newest first, without those an earlier application on the name left.
    """
    return [found for found in manager.list_backups(domain=domain) if _belongs(found, domain)]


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
            the one that does is of another, or of an earlier application on its domain. All
            read the same.
    """
    metadata = manager.get_backup(backup_id)
    if metadata is None or metadata.id != backup_id or not _belongs(metadata, domain):
        raise BackupError.from_text(say("backup_manager.backup_found", backup_id=backup_id))
    return metadata
