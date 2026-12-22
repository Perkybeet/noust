# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Release directories: the layout that makes a deploy atomic and a rollback instant.

An application on the release layout looks like this::

    /var/www/apps/{app}/
      releases/20260925-143012-a1b2c3d/   one complete build, immutable once active
      releases/20260924-101500-9f8e7d6/
      current -> releases/20260925-143012-a1b2c3d
      shared/.env                         secrets, outside every release
      shared/<persistent paths>           uploads, storage... linked into each release
      colors/blue -> ../releases/...      zero-downtime mode only: the release each
      colors/blue.env                     instance runs, and the port it listens on

The in-place layout builds over the tree the running service reads from, so a
failed build leaves a half-updated application and a rollback means restoring
a backup. Here every build gets its own directory, the service and the web
server only ever see ``current``, and going back is re-pointing one link.

:class:`ReleaseManager` is the only code that knows this layout. The pipeline,
the migration of in-place apps, the API and the CLI all go through it, so the
rules below hold for every caller:

- ``current`` is swapped with a rename, never removed and recreated, so it
  resolves at every instant of an activation.
- Every link is relative, so the whole application directory can be moved or
  restored from a backup somewhere else and still work.
- Every link belongs to the account that owns what it leads into: ``current``, ``workers``
  and the colors to the release's, a link into ``shared/`` to the account ``shared/`` is
  handed to. The web server follows a link under an application's directory only to what
  the link's owner owns.
- Nothing is written through a symlink found inside a release or under
  ``shared/``: a repository is untrusted input, and a tracked link to ``/etc``
  must not become a place Noust writes to as root.
- Every change goes through the :mod:`noust.core.fs` seam, so ``--dry-run``
  rehearses all of it and changes nothing.
"""

from __future__ import annotations

import builtins
import dataclasses
import grp
import os
import pwd
import re
import stat
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from noust.core.exceptions import DeploymentError
from noust.core.fs import FileSystem, get_fs
from noust.core.logger import Logger
from noust.core.runner import CommandRunner, get_runner
from noust.core.server_text import say

#: Directory, inside the application directory, that holds one build per entry.
RELEASES_DIR = "releases"

#: The link the unit and the web server point at.
CURRENT_LINK = "current"

#: Directory for what outlives a release: secrets and persistent data.
SHARED_DIR = "shared"

#: Linked into every release whenever ``shared/`` holds one.
ENV_FILE = ".env"

#: The repository cache: a clone releases are exported from.
REPO_CACHE_DIR = "repo"

#: Zero-downtime mode: one link per instance to the release it runs, and one
#: environment file per instance with its port.
COLORS_DIR = "colors"

#: The link the processes of an application beside its web process run their
#: release from (4.0). It follows ``current`` and is moved with it, except in
#: zero-downtime mode, where it moves before the traffic does so the processes
#: are proven on the release before it serves.
WORKERS_LINK = "workers"

#: The names an instance can have, as the store spells them.
_COLOR = re.compile(r"^(blue|green)$")

#: Stands in for the commit when the source is not a git checkout.
NO_COMMIT = "nogit"

#: How much of the commit goes into a release id, as ``git log --oneline`` shows it.
SHORT_COMMIT_LENGTH = 7

#: UTC, second resolution. UTC because local time repeats an hour every
#: autumn, and ids must sort in creation order.
_STAMP_FORMAT = "%Y%m%d-%H%M%S"

#: A release id: stamp, short commit, and a sequence for the second and later
#: releases created within the same second.
_RELEASE_ID = re.compile(
    r"^(?P<stamp>\d{8}-\d{6})-(?P<commit>[0-9a-f]{7}|nogit)(?:-(?P<sequence>[1-9][0-9]*))?$"
)

#: A full or abbreviated commit id. 64 covers SHA-256 repositories.
_COMMIT = re.compile(r"^[0-9a-f]{7,64}$")

#: How many times to retry a release name another process took first.
_MAX_NAME_ATTEMPTS = 100


def _match_release_id(value: str) -> re.Match[str] | None:
    """
    Match a release id, and only an id whose stamp is a real moment.

    The pattern alone accepts ``20261399-256199-aaaaaaa``, which no deploy ever
    made and nothing can date: listing it raised, and that was a 500 for the
    whole listing over one directory somebody made by hand. Every place that
    decides whether a name is a release asks here, so they cannot disagree.

    Args:
        value: A candidate, such as a directory name or a path parameter.

    Returns:
        The match, or None when it is not a release id.
    """
    match = _RELEASE_ID.fullmatch(value)
    if match is None:
        return None
    try:
        datetime.strptime(match["stamp"], _STAMP_FORMAT)
    except ValueError:
        return None
    return match


@dataclass(frozen=True)
class Release:
    """
    One build of an application, as found on disk.

    Attributes:
        id: Directory name, ``YYYYMMDD-HHMMSS-<short commit>`` with ``-N``
            appended for the Nth release created within the same second.
        path: The release directory.
        commit: Short commit the release was built from, or None when the
            source was not a git checkout.
        created_at: Creation time from the id, ISO 8601 in UTC.
        active: Whether ``current`` points at it.
    """

    id: str
    path: Path
    commit: str | None
    created_at: str
    active: bool


@dataclass(frozen=True)
class SharedLinks:
    """
    What :meth:`ReleaseManager.link_shared` did.

    Attributes:
        linked: Relative paths that now point into ``shared/``, including the
            ones that already did.
        conflicts: Relative paths left alone because the release already has
            something there, usually a file tracked in the repository. The
            tracked copy wins; the operator decides whether it should.
    """

    linked: tuple[str, ...]
    conflicts: tuple[str, ...]


def _utc_now() -> datetime:
    """
    Return the current time in UTC.

    Returns:
        An aware datetime.
    """
    return datetime.now(timezone.utc)


def _short_commit(commit: str | None) -> str:
    """
    Turn a commit into the part of a release id that names it.

    Args:
        commit: Full or abbreviated commit id, or None for a non-git source.

    Returns:
        The first seven hex digits, or ``nogit``.

    Raises:
        DeploymentError: The commit is not a hex commit id. It becomes part of
            a directory name, so anything else could be a path.
    """
    if not commit:
        return NO_COMMIT
    normalized = commit.strip().lower()
    if not _COMMIT.fullmatch(normalized):
        raise DeploymentError.from_text(say("appdir_releases.commit_id", commit=f"{commit!r}"))
    return normalized[:SHORT_COMMIT_LENGTH]


def release_order_key(release_id: str) -> tuple[str, int, str]:
    """
    Sort key that puts release ids in creation order.

    The sequence decides between releases created in the same second, whatever
    their commits: plain string order would put ``-aaaaaaa-2`` before
    ``-bbbbbbb`` even when it was created after it.

    Args:
        release_id: A valid release id.

    Returns:
        (stamp, sequence, id).

    Raises:
        ValueError: If it is not a release id.
    """
    match = _match_release_id(release_id)
    if match is None:
        raise ValueError(f"not a release id: {release_id!r}")
    return match["stamp"], int(match["sequence"] or 1), release_id


def is_release_id(value: str) -> bool:
    """
    Tell whether a string is shaped like a release id.

    Args:
        value: Candidate, such as a path parameter.

    Returns:
        True for ``YYYYMMDD-HHMMSS-<commit>[-N]``. Nothing else can name a
        release, so nothing else needs to reach the disk.
    """
    return _match_release_id(value) is not None


def persistent_path(raw: str) -> PurePosixPath:
    """
    Validate a persistent path from the app configuration.

    Args:
        raw: Path relative to the release root, such as ``storage/app/public``.

    Returns:
        The normalized relative path.

    Raises:
        DeploymentError: The path is empty, absolute or climbs with ``..``, so
            it could name something outside the release or outside ``shared/``.
    """
    candidate = PurePosixPath(raw)
    if (
        not raw
        or "\x00" in raw
        or candidate.is_absolute()
        or ".." in candidate.parts
        or not candidate.parts
    ):
        raise DeploymentError.from_text(
            say("appdir_releases.persistent_path_path_inside", raw=f"{raw!r}")
        )
    return candidate


def _color(color: str) -> str:
    """
    Check an instance name before it becomes part of a path.

    Args:
        color: Candidate.

    Returns:
        The color.

    Raises:
        DeploymentError: It is not ``blue`` or ``green``.
    """
    if not _COLOR.fullmatch(color):
        raise DeploymentError.from_text(
            say("appdir_releases.instance_zero_downtime_application", color=f"{color!r}")
        )
    return color


def first_obstacle(root: Path, relative: PurePosixPath) -> Path | None:
    """
    Find the first ancestor of ``root/relative`` that cannot be walked into safely.

    A symlink in the way means anything created below it lands wherever the
    link points, and a relative link placed there would resolve from that other
    place too. A file in the way means a directory cannot be made there.

    Args:
        root: Directory the path is relative to. Not checked itself.
        relative: The path. Its last component is not checked either.

    Returns:
        The offending ancestor, or None when every existing one is a real
        directory.
    """
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            return current
        if not os.path.lexists(current):
            return None
        if not current.is_dir():
            return current
    return None


def _owner_of(directory: Path) -> tuple[int, int] | None:
    """
    Read who owns a release, or ``shared/``, for a link that leads into it.

    nginx's ``disable_symlinks if_not_owner`` and Apache's ``SymLinksIfOwnerMatch`` follow a
    link only to what the link's owner owns, from the application's directory down. A link
    Noust makes takes the owner of the directory it leads into, which sits in the application's
    directory where the application cannot replace it; never the owner of the entry it names: a
    path under ``shared/`` is the application's to replace, and taking that one's owner would
    vouch for whatever the application put there.

    Args:
        directory: A release, or ``shared/``; itself never a link.

    Returns:
        Its uid and gid; None when it cannot be read, which leaves the link this process's.
    """
    try:
        status = os.lstat(directory)
    except OSError:
        return None
    return status.st_uid, status.st_gid


class ReleaseManager:
    """Creates, activates, rolls back and prunes the releases of one application."""

    def __init__(
        self,
        app_path: Path,
        *,
        fs: FileSystem | None = None,
        runner: CommandRunner | None = None,
        clock: Callable[[], datetime] | None = None,
        logger: Logger | None = None,
    ) -> None:
        """
        Initialize the manager.

        Args:
            app_path: The application directory, such as ``/var/www/apps/example``.
            fs: Filesystem every change goes through. Defaults to the
                process-wide one at the time of each change, which is what
                makes ``--dry-run`` apply.
            runner: Command runner for the commands that populate a release.
                Defaults to the process-wide one, for the same reason.
            clock: Returns the current time; release ids are stamped with it.
                Injectable so tests can create releases within one second.
            logger: Where conflicts are reported. Pass the deployment's logger
                so they end up in the captured deploy log.
        """
        self.app_path = Path(app_path)
        self.releases_dir = self.app_path / RELEASES_DIR
        self.shared_dir = self.app_path / SHARED_DIR
        self.current_link = self.app_path / CURRENT_LINK
        self.colors_dir = self.app_path / COLORS_DIR
        self.workers_link = self.app_path / WORKERS_LINK
        self._fs = fs
        self._runner = runner
        self._clock = clock if clock is not None else _utc_now
        self.logger = logger if logger is not None else Logger()
        # Ids this manager handed out. Under --dry-run the directory is never
        # created, so without this a second rehearsed release in the same
        # second would be told the same name as the first, and a rehearsed
        # activation would be refused for a release that "does not exist".
        self._issued: set[str] = set()

    @property
    def fs(self) -> FileSystem:
        """The filesystem every change goes through."""
        return self._fs if self._fs is not None else get_fs()

    @property
    def runner(self) -> CommandRunner:
        """The command runner for commands run inside a release."""
        return self._runner if self._runner is not None else get_runner()

    # ------------------------------------------------------------------
    # Reading the layout
    # ------------------------------------------------------------------

    def list(self) -> builtins.list[Release]:
        """
        List the releases on disk.

        Only real directories named like a release count. A stray file, a
        symlink or a directory someone made by hand is not a release, and
        nothing here will activate or delete it.

        Returns:
            Releases, newest first.
        """
        active = self._active_id()
        return [
            self._release(release_id, active=release_id == active)
            for release_id in sorted(self._ids_on_disk(), key=release_order_key, reverse=True)
        ]

    def current(self) -> Release | None:
        """
        Return the active release.

        Returns:
            The release ``current`` points at, or None when there is no link,
            it is dangling, or it points somewhere that is not a release.
        """
        active = self._active_id()
        return None if active is None else self._release(active, active=True)

    # ------------------------------------------------------------------
    # Changing it
    # ------------------------------------------------------------------

    def next_release_id(self, commit: str | None, taken: Collection[str] = ()) -> str:
        """
        Name the release :meth:`new_release_dir` would create now, without creating it.

        For plans shown before anything changes. The name is only a forecast:
        another release created in the meantime moves the real one along.

        Args:
            commit: Commit the release would be built from, or None.
            taken: Ids that exist somewhere other than a directory under
                ``releases/``: a container application's releases are images,
                and its ids are kept in the store.

        Returns:
            The release id.

        Raises:
            DeploymentError: The commit is not a commit id.
        """
        stamp, short, sequence = self._next_name(commit, taken)
        return f"{stamp}-{short}" if sequence == 1 else f"{stamp}-{short}-{sequence}"

    def new_release_dir(self, commit: str | None) -> Path:
        """
        Create the directory for a new release.

        Args:
            commit: Commit the release will be built from, or None for a source
                that is not a git checkout.

        Returns:
            The new, empty release directory.

        Raises:
            DeploymentError: The commit is not a commit id, or no free name
                could be claimed.
        """
        stamp, short, sequence = self._next_name(commit)

        self.fs.make_dir(self.releases_dir)
        for _ in range(_MAX_NAME_ATTEMPTS):
            release_id = f"{stamp}-{short}" if sequence == 1 else f"{stamp}-{short}-{sequence}"
            path = self.releases_dir / release_id
            try:
                # Claimed exclusively: a concurrent deploy that scanned the
                # directory at the same moment must build somewhere else.
                self.fs.make_dir(path, parents=False, exist_ok=False)
            except FileExistsError:
                sequence += 1
                continue
            self._issued.add(release_id)
            return path

        raise DeploymentError.from_text(
            say(
                "appdir_releases.claim_release_directory",
                max_name_attempts=str(_MAX_NAME_ATTEMPTS),
                releases_dir=str(self.releases_dir),
                stamp=str(stamp),
            )
        )

    def link_shared(self, release: Path, persistent: Sequence[str]) -> SharedLinks:
        """
        Link a release to what it shares with every other release.

        ``.env`` is linked whenever ``shared/.env`` exists. Each persistent
        path becomes a relative link to ``shared/<path>``, and the directory in
        ``shared/`` is created when it is missing. Nothing already in the
        release is moved or replaced: a tracked copy wins, is left exactly as
        it is and is reported as a conflict.

        Args:
            release: Release directory, as returned by :meth:`new_release_dir`.
            persistent: Paths relative to the application root that must
                survive a deploy, such as ``storage`` or ``public/uploads``.

        Returns:
            What was linked and what was left alone.

        Raises:
            DeploymentError: The release is not one of this application's, a
                persistent path could escape the release or ``shared/``, or
                creating it in ``shared/`` would write through a symlink.
        """
        root = self.releases_dir / self._existing_release_id(release)

        # Validate every path before touching anything, so one bad entry does
        # not leave a release half linked.
        paths: builtins.list[PurePosixPath] = []
        if os.path.lexists(self.shared_dir / ENV_FILE):
            paths.append(PurePosixPath(ENV_FILE))
        for raw in persistent:
            path = persistent_path(raw)
            # .env follows its own rule above: linked only when the shared copy
            # exists, never created as a directory for the lack of one.
            if path not in paths and path != PurePosixPath(ENV_FILE):
                paths.append(path)
        for path in paths:
            shared = self.shared_dir / path
            if os.path.lexists(shared):
                continue
            blocked = first_obstacle(self.shared_dir, path)
            if blocked is not None:
                raise DeploymentError.from_text(
                    say(
                        "appdir_releases.refusing_create_plain_directory",
                        blocked=str(blocked),
                        path=str(path),
                        shared=str(shared),
                        shared_dir=str(self.shared_dir),
                    )
                )

        linked: builtins.list[str] = []
        conflicts: builtins.list[str] = []
        for path in paths:
            link = root / path
            # Relative, so the application directory can be moved or restored
            # elsewhere: up out of the path's own parents, out of releases/<id>,
            # then down into shared/.
            target = Path(*[".."] * (len(path.parts) + 1), SHARED_DIR, path)

            if link.is_symlink() and Path(os.readlink(link)) == target:
                linked.append(str(path))
                continue
            blocked = first_obstacle(root, path)
            if blocked is not None or os.path.lexists(link):
                conflicts.append(str(path))
                self.logger.warning(
                    f"{path} is already in release {root.name}; it was not linked to "
                    f"{SHARED_DIR}/{path}. Untrack it or drop it from the persistent paths."
                )
                continue

            shared = self.shared_dir / path
            if not os.path.lexists(shared):
                self.fs.make_dir(shared)
            if link.parent != root and not link.parent.is_dir():
                self.fs.make_dir(link.parent)
            self.fs.symlink(target, link, owner=_owner_of(self.shared_dir))
            linked.append(str(path))

        return SharedLinks(linked=tuple(linked), conflicts=tuple(conflicts))

    def activate(self, release: Path) -> Release | None:
        """
        Point ``current`` at a release, atomically.

        The new link is created as ``current.tmp-<random>`` next to the old one
        and renamed over it, so ``current`` resolves at every instant: before
        the rename to the old release, after it to the new one. Restarting the
        service is the caller's job.

        Args:
            release: Release directory to activate.

        Returns:
            The release that was active before, or None when there was none.
            When the release was already active nothing changes and it is
            returned as it is.

        Raises:
            DeploymentError: The path is not one of this application's
                releases, it does not exist, ``current`` is a real directory
                (the in-place layout), or the link could not be swapped, in
                which case the previous release is still active.
        """
        release_id = self._existing_release_id(release)
        if os.path.lexists(self.current_link) and not self.current_link.is_symlink():
            # The in-place layout is never converted by accident: only the
            # explicit migration replaces a real tree with a link.
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.real_directory_release_link",
                    current_link=str(self.current_link),
                )
            )

        previous = self.current()
        if previous is not None and previous.id == release_id:
            return previous

        try:
            self.fs.symlink(
                Path(RELEASES_DIR) / release_id,
                self.current_link,
                owner=_owner_of(self.releases_dir / release_id),
            )
        except OSError as error:
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.point_release",
                    current_link=str(self.current_link),
                    error=str(error),
                    release_id=str(release_id),
                    value=str(
                        f"release {previous.id} is still active."
                        if previous is not None
                        else "there was no active release before."
                    ),
                )
            ) from error
        # The processes beside the web process follow the release that serves.
        if self.workers_link.is_symlink():
            self.point_workers(release)
        return None if previous is None else dataclasses.replace(previous, active=False)

    # ------------------------------------------------------------------
    # Processes beside the web process
    # ------------------------------------------------------------------

    def workers_release(self) -> Release | None:
        """
        Read which release the processes run.

        Returns:
            The release the ``workers`` link points at, or None when there is no
            link or it points at anything but a release on disk.
        """
        link = self.workers_link
        if not link.is_symlink():
            return None
        target = PurePosixPath(os.readlink(link))
        if len(target.parts) != 2 or target.parts[0] != RELEASES_DIR:
            return None
        release_id = target.parts[1]
        if release_id not in self._ids_on_disk():
            return None
        return self._release(release_id, active=release_id == self._active_id())

    def point_workers(self, release: Path) -> Path | None:
        """
        Make the processes run a release, atomically.

        The link is swapped with a rename, like ``current``, and never written
        through: a ``workers`` that is a real directory is refused.

        Args:
            release: The release directory they are to run.

        Returns:
            The release directory the link pointed at before, or None.

        Raises:
            DeploymentError: The release is not one of this application's,
                ``workers`` is a real directory, or the link could not be swapped.
        """
        release_id = self._existing_release_id(release)
        if os.path.lexists(self.workers_link) and not self.workers_link.is_symlink():
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.real_directory_release_link_2",
                    workers_link=str(self.workers_link),
                )
            )
        previous = self.workers_release()
        try:
            self.fs.symlink(
                Path(RELEASES_DIR) / release_id,
                self.workers_link,
                owner=_owner_of(self.releases_dir / release_id),
            )
        except OSError as error:
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.point_workers",
                    workers_link=str(self.workers_link),
                    release_id=release_id,
                    error=str(error),
                )
            ) from error
        return None if previous is None else previous.path

    def remove_workers(self) -> None:
        """
        Remove the link the processes run from. The release it pointed at stays.
        """
        if self.workers_link.is_symlink():
            self.fs.remove(self.workers_link)

    # ------------------------------------------------------------------
    # Zero-downtime instances
    # ------------------------------------------------------------------

    def color_link(self, color: str) -> Path:
        """
        Return the link an instance runs its release from.

        Args:
            color: ``blue`` or ``green``.

        Returns:
            ``colors/<color>``, the instance's WorkingDirectory.

        Raises:
            DeploymentError: The color is neither.
        """
        return self.colors_dir / _color(color)

    def color_env_file(self, color: str) -> Path:
        """
        Return the environment file that gives an instance its port.

        Args:
            color: ``blue`` or ``green``.

        Returns:
            ``colors/<color>.env``.

        Raises:
            DeploymentError: The color is neither.
        """
        return self.colors_dir / f"{_color(color)}.env"

    def color_release(self, color: str) -> Release | None:
        """
        Read which release an instance runs.

        Args:
            color: ``blue`` or ``green``.

        Returns:
            The release its link points at, or None when there is no link, or
            it points at anything but a release on disk.
        """
        link = self.color_link(color)
        if not link.is_symlink():
            return None
        target = PurePosixPath(os.readlink(link))
        # Noust only ever writes ../releases/<id>.
        if (
            len(target.parts) != 3
            or target.parts[:2] != ("..", RELEASES_DIR)
            or target.parts[2] not in self._ids_on_disk()
        ):
            return None
        release_id = target.parts[2]
        return self._release(release_id, active=release_id == self._active_id())

    def point_color(self, color: str, release: Path, *, port: int) -> Path | None:
        """
        Make an instance run a release on a port, atomically.

        The link is swapped with a rename, like ``current``; the environment
        file is replaced whole. Neither is written through a symlink: the
        directory is Noust's, and one planted there is refused.

        Args:
            color: ``blue`` or ``green``.
            release: The release directory it is to run.
            port: The port it is to listen on.

        Returns:
            The release directory the link pointed at before, or None.

        Raises:
            DeploymentError: The release is not one of this application's,
                ``colors/`` is not a plain directory, or the files could not
                be written.
        """
        release_id = self._existing_release_id(release)
        self._require_colors_dir()
        previous = self.color_release(color)
        try:
            self.fs.make_dir(self.colors_dir)
            self.fs.symlink(
                Path("..") / RELEASES_DIR / release_id,
                self.color_link(color),
                owner=_owner_of(self.releases_dir / release_id),
            )
            env_file = self.color_env_file(color)
            if env_file.is_symlink():
                raise DeploymentError.from_text(
                    say("appdir_releases.refusing_write_symlink", env_file=str(env_file))
                )
            self.fs.write_text(env_file, f"PORT={int(port)}\n", mode=0o644)
        except OSError as error:
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.point_instance",
                    color=color,
                    release_id=release_id,
                    error=str(error),
                )
            ) from error
        return None if previous is None else previous.path

    def remove_colors(self) -> None:
        """
        Remove what zero-downtime mode keeps beside the releases.

        Only the links and the environment files: the releases they point at
        are not touched.

        Raises:
            DeploymentError: ``colors/`` is not a plain directory.
        """
        if not os.path.lexists(self.colors_dir):
            return
        self._require_colors_dir()
        self.fs.remove_tree(self.colors_dir)

    def own_links(self, persistent: Sequence[str] = ()) -> builtins.list[Path]:
        """
        Give each link Noust made here the owner of what it leads into, pointing where it pointed.

        For an application deployed before links took that owner: ``current``,
        ``workers`` and the colors were root's, and so were the links into ``shared/`` made
        after a release was handed over (a file mount, a ``.env`` created later). Each is made
        again, atomically, with the same target. A link that is not Noust's, or that a
        directory of the release leads to through another link, is left alone.

        Args:
            persistent: The paths each release links into ``shared/`` (``.env`` is always
                looked at).

        Returns:
            The links whose owner changed; empty when this process is not root.
        """
        if os.geteuid() != 0:
            return []
        changed: builtins.list[Path] = []

        def settle(link: Path, leads_into: Path) -> None:
            owner = _owner_of(leads_into)
            if owner is None or not link.is_symlink():
                return
            status = os.lstat(link)
            if (status.st_uid, status.st_gid) == owner:
                return
            self.fs.symlink(Path(os.readlink(link)), link, owner=owner)
            changed.append(link)

        active = self.current()
        if active is not None:
            settle(self.current_link, active.path)
        workers = self.workers_release()
        if workers is not None:
            settle(self.workers_link, workers.path)
        if self.colors_dir.is_dir() and not self.colors_dir.is_symlink():
            for color in ("blue", "green"):
                running = self.color_release(color)
                if running is not None:
                    settle(self.color_link(color), running.path)
        paths = [PurePosixPath(ENV_FILE)]
        for raw in persistent:
            try:
                path = persistent_path(raw)
            except DeploymentError:
                continue
            if path not in paths:
                paths.append(path)
        for release_id in self._ids_on_disk():
            root = self.releases_dir / release_id
            for path in paths:
                link = root / path
                target = Path(*[".."] * (len(path.parts) + 1), SHARED_DIR, path)
                if (
                    first_obstacle(root, path) is None
                    and link.is_symlink()
                    and Path(os.readlink(link)) == target
                ):
                    settle(link, self.shared_dir)
        return changed

    def own_shared(self, persistent: Sequence[str]) -> builtins.list[Path]:
        """
        Give each persistent path of ``shared/`` the owner of ``shared/``, as a deployment does.

        The web server follows a release's link into ``shared/`` only to what the link's owner
        owns, and that owner is the one of ``shared/`` (:func:`_owner_of` says why). A directory
        an operator put there as root would stop being served from the update that writes the
        rule until the next deployment, which hands all of ``shared/`` over. Only the entry the
        link names changes: what is inside it is no link of Noust's. A link in its place, and a
        file with another name elsewhere, are left alone.

        Args:
            persistent: The paths each release links into ``shared/``.

        Returns:
            The entries whose owner changed; empty when this process is not root.
        """
        owner = _owner_of(self.shared_dir)
        if os.geteuid() != 0 or owner is None or self.shared_dir.is_symlink():
            return []
        changed: builtins.list[Path] = []
        for raw in persistent:
            try:
                path = persistent_path(raw)
            except DeploymentError:
                continue
            entry = self.shared_dir / path
            if first_obstacle(self.shared_dir, path) is not None or not os.path.lexists(entry):
                continue
            status = os.lstat(entry)
            plain = stat.S_ISDIR(status.st_mode) or (
                stat.S_ISREG(status.st_mode) and status.st_nlink == 1
            )
            if status.st_uid == owner[0] or not plain:
                continue
            try:
                user, group = pwd.getpwuid(owner[0]).pw_name, grp.getgrgid(owner[1]).gr_name
            except KeyError:
                break
            self.fs.set_owner(entry, user=user, group=group, mode=stat.S_IMODE(status.st_mode))
            changed.append(entry)
        return changed

    def _require_colors_dir(self) -> None:
        """
        Refuse a ``colors/`` that is anything but Noust's own directory.

        Raises:
            DeploymentError: It is a symlink or a file.
        """
        if self.colors_dir.is_symlink() or (
            os.path.lexists(self.colors_dir) and not self.colors_dir.is_dir()
        ):
            raise DeploymentError.from_text(
                say("appdir_releases.plain_directory", colors_dir=str(self.colors_dir))
            )

    def rollback(self, to: str | None = None) -> Release:
        """
        Activate an earlier release.

        Args:
            to: Id of the release to go back to. None means the one created
                just before the active one.

        Returns:
            The release now active.

        Raises:
            DeploymentError: There is no active release, no earlier one, or
                the requested one does not exist.
        """
        releases = self.list()
        active_index = next((i for i, r in enumerate(releases) if r.active), None)

        if to is None:
            if active_index is None:
                raise DeploymentError.from_text(
                    say(
                        "appdir_releases.active_release_roll_back",
                        current_link=str(self.current_link),
                        value=str(self._available_hint(releases)),
                    )
                )
            if active_index + 1 >= len(releases):
                raise DeploymentError.from_text(
                    say(
                        "lifecycle.release_oldest_nothing_earlier",
                        id=str(releases[active_index].id),
                    )
                )
            target = releases[active_index + 1]
        else:
            found = next((r for r in releases if r.id == to), None)
            if found is None:
                raise DeploymentError.from_text(
                    say(
                        "appdir_releases.release_missing",
                        release_id=repr(to),
                        available=self._available_hint(releases),
                    )
                )
            target = found

        self.activate(target.path)
        return dataclasses.replace(target, active=True)

    def prune(self, keep: int) -> builtins.list[Release]:
        """
        Delete old releases.

        The newest ``keep`` survive, and so does the active one wherever it is
        in the history: after a rollback it can be older than all of them. So
        does the release just before the active one, which is where a
        rollback goes: pruning it would leave the release serving with
        nothing to go back to, even when ``keep`` is 1.

        Args:
            keep: How many of the newest releases to keep. At least 1.

        Returns:
            The releases removed, oldest first.

        Raises:
            DeploymentError: keep is less than 1.
        """
        if keep < 1:
            raise DeploymentError.from_text(say("appdir_releases.keep_releases", keep=keep))

        releases = self.list()
        survivors = {r.id for r in releases[:keep]}
        # What a zero-downtime instance runs stays, whichever it is: the
        # idle one is where the next rollback starts from.
        for color in ("blue", "green"):
            running = self.color_release(color)
            if running is not None:
                survivors.add(running.id)
        running_workers = self.workers_release()
        if running_workers is not None:
            survivors.add(running_workers.id)
        for index, release in enumerate(releases):
            if release.active:
                survivors.add(release.id)
                # The rollback target, as rollback() picks it: the next older
                # release on disk.
                if index + 1 < len(releases):
                    survivors.add(releases[index + 1].id)
        removed: builtins.list[Release] = []
        # Oldest first, so an interruption leaves the newest history in place.
        for release in reversed(releases):
            if release.id in survivors:
                continue
            self.fs.remove_tree(release.path)
            removed.append(release)
        return removed

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _next_name(self, commit: str | None, taken: Collection[str] = ()) -> tuple[str, str, int]:
        """
        Work out the parts of the next release id.

        Args:
            commit: Commit the release is built from, or None.
            taken: Ids to treat as existing besides those on disk.

        Returns:
            (stamp, short commit, sequence within the second).

        Raises:
            DeploymentError: The commit is not a commit id.
        """
        short = _short_commit(commit)
        known = self._known_ids() | set(taken)
        stamp = self._now_stamp()
        # A clock that moved backwards (NTP, a VM restored from a snapshot)
        # would stamp the new release older than the active one, and rollback
        # would then treat the newest build as history. Never go back.
        newest = max((release_order_key(i)[0] for i in known), default=stamp)
        stamp = max(stamp, newest)
        sequence = 1 + max(
            (release_order_key(i)[1] for i in known if i.startswith(f"{stamp}-")),
            default=0,
        )
        return stamp, short, sequence

    def _now_stamp(self) -> str:
        """
        Stamp the current time for a release id.

        Returns:
            ``YYYYMMDD-HHMMSS`` in UTC. A naive clock is taken to be UTC.
        """
        now = self._clock()
        if now.tzinfo is not None:
            now = now.astimezone(timezone.utc)
        return now.strftime(_STAMP_FORMAT)

    def _ids_on_disk(self) -> builtins.list[str]:
        """
        Return the ids of the release directories present.

        Returns:
            Ids, unordered.
        """
        if not self.releases_dir.is_dir():
            return []
        return [
            entry.name
            for entry in self.releases_dir.iterdir()
            if _match_release_id(entry.name) and entry.is_dir() and not entry.is_symlink()
        ]

    def _known_ids(self) -> set[str]:
        """
        Return every id taken, on disk or handed out by this manager.

        Returns:
            Ids.
        """
        return set(self._ids_on_disk()) | self._issued

    def _active_id(self) -> str | None:
        """
        Read which release ``current`` points at.

        Returns:
            The id, or None when there is no usable link.
        """
        if not self.current_link.is_symlink():
            return None
        target = PurePosixPath(os.readlink(self.current_link))
        # Noust only ever writes releases/<id>. Anything else was put there by
        # hand, and guessing what it means is how a rollback lands somewhere
        # unexpected.
        if target.is_absolute() or len(target.parts) != 2 or target.parts[0] != RELEASES_DIR:
            return None
        release_id = target.parts[1]
        if release_id not in self._ids_on_disk():
            return None
        return release_id

    def _release_id(self, release: Path) -> str:
        """
        Check that a path is one of this application's release directories.

        Args:
            release: Path to check.

        Returns:
            Its release id.

        Raises:
            DeploymentError: The path is not directly inside ``releases/``, is
                not named like a release, or is a symlink.
        """
        release = Path(release)
        in_place = (
            _match_release_id(release.name) is not None
            and release.parent.resolve() == self.releases_dir.resolve()
            and not release.is_symlink()
        )
        if not in_place:
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.release",
                    app_path=str(self.app_path),
                    release=str(release),
                    releases_dir=str(self.releases_dir),
                )
            )
        return release.name

    def _existing_release_id(self, release: Path) -> str:
        """
        Check that a path is one of this application's releases and exists.

        A release this manager created in this process also counts: under
        ``--dry-run`` its directory was never made, and the rest of the
        rehearsal must still be able to refer to it.

        Args:
            release: Path to check.

        Returns:
            Its release id.

        Raises:
            DeploymentError: The path is not a release of this application,
                or it does not exist. Carrying on would create it: a link or a
                directory made inside a mistyped release would turn it into a
                "release" that holds nothing but links.
        """
        release_id = self._release_id(release)
        if not (self.releases_dir / release_id).is_dir() and release_id not in self._issued:
            raise DeploymentError.from_text(
                say(
                    "appdir_releases.release_missing",
                    release_id=release_id,
                    available=self._available_hint(),
                )
            )
        return release_id

    def _release(self, release_id: str, *, active: bool) -> Release:
        """
        Describe a release from its id.

        Args:
            release_id: A valid release id.
            active: Whether it is the active one.

        Returns:
            The release.
        """
        match = _match_release_id(release_id)
        if match is None:
            raise ValueError(f"not a release id: {release_id!r}")
        created = datetime.strptime(match["stamp"], _STAMP_FORMAT).replace(tzinfo=timezone.utc)
        commit = match["commit"]
        return Release(
            id=release_id,
            path=self.releases_dir / release_id,
            commit=None if commit == NO_COMMIT else commit,
            created_at=created.isoformat(),
            active=active,
        )

    def _available_hint(self, releases: Sequence[Release] | None = None) -> str:
        """
        Describe the releases there are, for an error's details.

        Args:
            releases: Releases already listed, to avoid reading the disk twice.

        Returns:
            A sentence naming them, newest first.
        """
        ids = [r.id for r in (self.list() if releases is None else releases)]
        if not ids:
            return f"There are no releases in {self.releases_dir}."
        return f"Releases present, newest first: {', '.join(ids)}."
