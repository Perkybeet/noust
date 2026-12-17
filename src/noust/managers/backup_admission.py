# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a restore may write, decided before it changes anything.

What a backup says of itself (its manifest, or the sidecar of an archive that has none) is input:
the archive may have been in a bucket, on a central or on another server. So every name in it passes
the same rules as when Noust writes it, and the data it carries is put back only where it is the
restored application's: the named volumes of its stack and the databases it owns or is linked to.
Whose a volume or a database is comes from what this server has (the store, Docker and the stack
that is deployed), never from the backup.

- A name that is not one refuses the restore.
- What does not exist on this server yet is made by the restore: a new server, a moved archive.
- What exists and nobody is recorded as the owner of is put back only from a backup this server
  itself signed: that it is in there says it was the application's when the backup was taken.
- What belongs to something else refuses the restore. When the backup is being put into *another*
  application (``--target-domain``) it is left out, with a warning: the data of the application the
  backup is of stays as it is, and the files go where they were asked to go.

Nothing here writes. The answer is the manifest and the metadata with the entries that may be put
back, which is what the rest of the restore reads.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from noust.core.docker import names, reading
from noust.core.docker.errors import DockerUnavailableError
from noust.core.docker.models import OwnerKind, Volume
from noust.core.docker.owners import AppRecord, OwnerIndex, registry_from_store
from noust.core.exceptions import (
    BackupError,
    DatabaseEngineError,
    DatabaseError,
    DomainError,
    NoustError,
)
from noust.core.server_text import say
from noust.core.utils import domain_to_app_name
from noust.managers.backup_sidecar import sidecar_mac_state
from noust.managers.docker_volumes import DOCKER_VOLUME_NAME
from noust.validators.domain import validate_domain

if TYPE_CHECKING:
    from noust.core.logger import Logger
    from noust.core.runner import CommandRunner
    from noust.managers.backup_manager import BackupMetadata

__all__ = ["Admission", "archive_domain", "signed_here"]

#: The name 1.x gave a dump it kept outside the archive: engine, database and moment.
_KEPT_DUMP = re.compile(r"([a-z]+)-(.+)-\d{8}_\d{6}\..+")


def archive_domain(manifest: Mapping[str, Any] | None, fallback: BackupMetadata | None) -> str:
    """
    Work out which application an archive belongs to.

    Args:
        manifest: Manifest read from inside the archive.
        fallback: Metadata sidecar, for archives with no manifest.

    Returns:
        Its domain.

    Raises:
        BackupError: When neither source names a domain, or what they name is not one.
    """
    domain = (manifest or {}).get("domain") or (fallback.domain if fallback else None)
    try:
        if isinstance(domain, str) and domain and validate_domain(domain) == domain.lower():
            return domain
    except DomainError:
        pass
    raise BackupError.from_text(say("backup_manager.archive_say_application_belongs"))


def signed_here(metadata: BackupMetadata | None, checked: str | None) -> bool:
    """
    Tell whether this server signed a backup, so what it says is what this server wrote.

    Args:
        metadata: The backup's sidecar.
        checked: The checksum the archive was held to; None when it was not checked.

    Returns:
        True when the sidecar carries this server's own MAC and the archive is the one it was made
        for: the manifest inside is covered by the checksum, and the checksum by the MAC.
    """
    return (
        metadata is not None
        and bool(checked)
        and metadata.checksum == checked
        and sidecar_mac_state(metadata.to_dict()) == "valid"
    )


@dataclass(frozen=True)
class Admission:
    """
    The rules of one restore.

    Attributes:
        domain: The application restored into.
        app_path: Where it is, or will be, deployed.
        app: Its row, or None when the store has none.
        store: The store that says whose each thing is.
        runner: Asks Docker.
        logger: Where what is left out is said.
        backup_dir: The folder of this server's backups.
        own_volumes: Names the volumes of the stack that is deployed now; asked only when needed.
        held: Whether a database is one of the application's own stack, put back by its copy.
        signed: This server signed the backup (:func:`signed_here`).
    """

    domain: str
    app_path: Path
    app: Any | None
    store: Any
    runner: CommandRunner
    logger: Logger
    backup_dir: Path
    own_volumes: Callable[[], Collection[str]]
    held: Callable[[str, str], bool]
    signed: bool

    def admitted(
        self, manifest: dict[str, Any] | None, fallback: BackupMetadata | None
    ) -> tuple[dict[str, Any] | None, BackupMetadata | None]:
        """
        Judge every entry of a backup.

        Args:
            manifest: Manifest read from inside the archive.
            fallback: Metadata sidecar, for archives with no manifest.

        Returns:
            The same two, holding only what may be put back.

        Raises:
            BackupError: An entry names something that is not a volume or a database, or that is not
                the application's. Nothing has been changed.
        """
        held: dict[str, Any] = {}
        if manifest is not None:
            held = manifest
        elif fallback is not None:
            held = {
                "domain": fallback.domain,
                "volumes": fallback.docker_volume_backups,
                "databases": fallback.database_backups,
            }
        of = held.get("domain") or (fallback.domain if fallback else "")
        copied = isinstance(of, str) and bool(of) and of.lower() != self.domain.lower()
        volumes = self._volumes(_entries(held.get("volumes")), copied)
        databases = self._databases(_entries(held.get("databases")), copied)
        if manifest is not None:
            return {**manifest, "volumes": volumes, "databases": databases}, fallback
        if fallback is not None:
            fallback = replace(fallback, docker_volume_backups=volumes, database_backups=databases)
        return None, fallback

    # -- volumes --------------------------------------------------------------------------------

    def _volumes(self, entries: list[dict[str, Any]], copied: bool) -> list[dict[str, Any]]:
        """
        Args:
            entries: The volumes a backup carries.
            copied: The backup is of another application.

        Returns:
            The ones to put back.

        Raises:
            BackupError: One is not a volume's name, or is not the application's.
        """
        if not entries:
            return []
        for entry in entries:
            name = entry.get("volume")
            if not isinstance(name, str) or not DOCKER_VOLUME_NAME.fullmatch(name):
                raise BackupError.from_text(
                    say("backup_manager.volume_name_unusable", volume=f"{name!r}")
                )
            self._kept_file(entry, f"volume '{name}'")
        try:
            existing = {volume.name: volume for volume in reading.list_volumes(self.runner)}
            here = [existing[e["volume"]] for e in entries if e["volume"] in existing]
            others = {volume.name for volume in here if not self._is_own_volume(volume)}
        except DockerUnavailableError as exc:
            raise BackupError.from_text(
                say(
                    "backup_manager.failed_restore_docker_volume",
                    stderr=exc.output or exc.message,
                    volume=", ".join(entry["volume"] for entry in entries),
                )
            ) from exc
        for name in sorted(others):
            if not copied:
                raise BackupError.from_text(
                    say("backup_manager.volume_not_own", domain=self.domain, volume=name)
                )
            self.logger.warning(
                f"Left out the Docker volume {name}: it is on this server and is not "
                f"{self.domain}'s. What it holds was not touched."
            )
        return [entry for entry in entries if entry["volume"] not in others]

    def _is_own_volume(self, volume: Volume) -> bool:
        """
        Args:
            volume: A volume this server has.

        Returns:
            Whether the restored application's data may be put back in it.
        """
        pinned = getattr(self.app, "compose_project", None) or ""
        registry = registry_from_store(self.store)
        known = [found for found in registry.apps if found.domain != self.domain]
        mine = AppRecord(self.domain, str(self.app_path), pinned)
        index = OwnerIndex(
            replace(registry, apps=(mine, *known)), reading.list_containers(self.runner)
        )
        owner = index.of_volume(volume)
        if owner.kind is OwnerKind.APP and owner.subject == self.domain:
            return True
        if volume.name in self.own_volumes():
            return True
        if owner.kind is not OwnerKind.NOBODY:
            return False
        # A restore makes the volumes a new server lacks, and Docker gives those no label.
        project = pinned or names.project_of_directory(self.app_path.name)
        unlabelled = not volume.project and not volume.instance
        return self.signed or (unlabelled and volume.name.startswith(f"{project}_"))

    # -- databases ------------------------------------------------------------------------------

    def _databases(self, entries: list[dict[str, Any]], copied: bool) -> list[dict[str, Any]]:
        """
        Args:
            entries: The databases a backup carries, the ones of a Compose stack included: those go
                into the containers of the restored application's own stack and stay as they are.
            copied: The backup is of another application.

        Returns:
            The ones to put back.

        Raises:
            BackupError: One is not a database's name, its engine is not one this server has, or it
                is not the application's.
        """
        outside = [entry for entry in entries if not isinstance(entry.get("stack"), dict)]
        if not outside:
            return entries
        from noust.managers.database.base import validate_name
        from noust.managers.database.service import DatabaseService

        service = DatabaseService(store=self.store, logger=self.logger)
        own = self._own_databases(service)
        others: list[dict[str, Any]] = []
        for entry in outside:
            engine, name = entry.get("engine"), entry.get("name")
            unusable = say("backup_manager.database_name_unusable", database=f"{engine!s}/{name!s}")
            if not isinstance(engine, str) or not isinstance(name, str):
                raise BackupError.from_text(unusable)
            try:
                validate_name(name, kind="database", engine=engine, max_length=255)
            except DatabaseError as exc:
                raise BackupError.from_text(unusable) from exc
            self._kept_file(entry, f"dump of '{name}'")
            if (_spelled(engine), name) in own or self.held(engine, name):
                continue
            if self._is_free(service, engine, name):
                continue
            if not copied:
                raise BackupError.from_text(
                    say(
                        "backup_manager.database_not_own",
                        database=name,
                        domain=self.domain,
                        engine=engine,
                    )
                )
            self.logger.warning(
                f"Left out the {engine} database {name}: it is on this server and is not "
                f"{self.domain}'s. What it holds was not touched."
            )
            others.append(entry)
        return [entry for entry in entries if entry not in others]

    def _own_databases(self, service: Any) -> set[tuple[str, str]]:
        """
        Args:
            service: The database service.

        Returns:
            ``(engine, database)`` of each the application owns or is linked to.
        """
        app_id = getattr(self.app, "id", None)
        if not app_id:
            return set()
        return {(_spelled(engine), name) for engine, name in service.records.databases_of(app_id)}

    def _is_free(self, service: Any, engine: str, name: str) -> bool:
        """
        Tell whether a database that is not the application's can be written by the restore.

        Args:
            service: The database service.
            engine: The engine or the instance.
            name: The database.

        Returns:
            True when the server has no such database, or has one nobody is recorded as the owner of
            and this server signed the backup.

        Raises:
            BackupError: No engine here answers to the name, or it cannot be asked.
        """
        wanted = (_spelled(engine), name.lower())
        owned = [
            (_spelled(row.engine), row.name) for row in self._rows() if getattr(row, "app_id", None)
        ]
        owned += [(_spelled(link.engine), link.db_name) for link in service.records.links()]
        if wanted in {(key, found.lower()) for key, found in owned}:
            return False
        try:
            manager = service.manager(engine)
        except DatabaseEngineError as exc:
            raise BackupError.from_text(
                say(
                    "backup_manager.manager_available_database_engine",
                    engine=engine,
                    value=f"Cannot restore database '{name}': {exc.message}. {exc.details or ''}",
                )
            ) from exc
        if self.signed:
            return True
        try:
            return not _holds(manager, engine, name)
        except NoustError as exc:
            raise BackupError.from_text(
                say(
                    "backup_manager.failed_restore_database",
                    engine=engine,
                    exc=str(exc),
                    name=name,
                    name2="the backup",
                )
            ) from exc

    def _rows(self) -> list[Any]:
        """
        Returns:
            Every database the store records.
        """
        return list(self.store.list_databases())

    # -- what 1.x kept outside the archive ------------------------------------------------------

    def _kept_file(self, entry: Mapping[str, Any], label: str) -> None:
        """
        Hold a file 1.x kept outside the archive to the application and the database it is of.

        That it is in the folder of this server's backups is asked by
        :func:`noust.core.legacy_archive.external_dump`; this says which of the files in there.

        Args:
            entry: The entry that names it.
            label: What the entry describes, for the error.

        Raises:
            BackupError: It is of another application, or of another database.
        """
        recorded = entry.get("backup_path") or entry.get("path")
        if entry.get("archive_path") or not isinstance(recorded, str) or not recorded:
            return
        real, folder = Path(recorded).resolve(), self.backup_dir.resolve()
        if not real.is_relative_to(folder):
            return
        dump = _KEPT_DUMP.fullmatch(real.name)
        if real.relative_to(folder).parts[0] == "databases":
            if dump is None or dump.groups() == (entry.get("engine"), entry.get("name")):
                return
        elif real.parent.name == domain_to_app_name(self.domain):
            return
        raise BackupError.from_text(
            say(
                "backup_manager.backup_entry_points_outside",
                exc=f"{recorded} is not a file of {self.domain}'s backups",
                label=label,
            )
        )


def _entries(listed: Any) -> list[dict[str, Any]]:
    """
    Args:
        listed: What a manifest or a sidecar has under one key.

    Returns:
        Its entries; what is not an object is not one.
    """
    if not isinstance(listed, (list, tuple)):
        return []
    return [entry for entry in listed if isinstance(entry, dict)]


def _spelled(engine: str) -> str:
    """
    Args:
        engine: An engine, an alias of one or the key of an instance.

    Returns:
        The one spelling of it, so ``postgres`` and ``postgresql`` are compared as the same.
    """
    from noust.managers.database.registry import DatabaseRegistry

    base, at, rest = engine.partition("@")
    return f"{DatabaseRegistry.canonical(base) or base.lower()}{at}{rest}"


def _holds(manager: Any, engine: str, name: str) -> bool:
    """
    Tell whether a server already holds something under a database's name.

    Args:
        manager: The engine's manager.
        engine: The engine.
        name: The database.

    Returns:
        True when there is such a database, the engine's own ones included. A numbered slot of Redis
        always exists, so there it is whether the server holds any key: a snapshot replaces them all.
    """
    listed = manager.list_databases()
    if _spelled(engine).partition("@")[0] == "redis":
        return any(found.keys for found in listed)
    known = {found.name.lower() for found in listed}
    known |= {str(system).lower() for system in getattr(manager, "SYSTEM_DATABASES", ())}
    return name.lower() in known or bool(manager.database_exists(name))
