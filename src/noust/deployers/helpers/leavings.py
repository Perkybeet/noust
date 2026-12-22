# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a deployment writes for an application outside its own directory, and removing it.

The cache its builds fill and the source rendered from a recipe are kept by the application's name, not
in its tree. They go with it, and a new application of the same name starts without them: a build
trusts what is in its cache, and the application that filled it may have been another team's.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from noust.core.exceptions import NoustError
from noust.core.fs import get_fs
from noust.core.recipe_sources import recipe_source_dir
from noust.core.store import NoustStore
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.sandbox import cache_dir_for


def _remove(directory: Path) -> None:
    """
    Remove a directory, or the link somebody put in its place and not what it points at.

    Args:
        directory: The directory.

    Raises:
        OSError: It could not be removed.
    """
    if directory.is_symlink():
        get_fs().remove(directory, missing_ok=True)
    elif directory.is_dir():
        get_fs().remove_tree(directory)


def start_without_cache(domain: str) -> None:
    """
    Drop the build cache an earlier application of the same name left.

    Args:
        domain: The domain of a new application.

    Raises:
        OSError: It could not be removed.
    """
    _remove(cache_dir_for(domain_to_app_name(domain)))


def forget_upload(source: str | None, failed: Callable[[str, BaseException], None]) -> None:
    """
    Remove the extracted archive an application deployed from, once nothing else names it.

    Args:
        source: The source the application had.
        failed: Called with what could not be removed, so the deletion goes on and says so.
    """
    from noust.validators.source import is_upload_source, is_upload_tree

    text = (source or "").strip()
    if not (is_upload_source(text) or is_upload_tree(text)):
        return
    # Imported here: the module reads the store and the filesystem.
    from noust.managers.source_uploads import SourceUploads

    try:
        SourceUploads().release(text)
    except (NoustError, OSError) as exc:
        failed("The archive it was deployed from was not removed", exc)


def _names(source: str | None, directory: Path) -> bool:
    """
    Whether an application's source is a directory, or something inside it.

    Args:
        source: The source the application records.
        directory: The directory.

    Returns:
        False for a source that is not a path here.
    """
    text = (source or "").strip().removeprefix("file://")
    if not text.startswith("/"):
        return False
    try:
        return Path(text).resolve().is_relative_to(directory.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def remove_leavings(
    domain: str,
    source: str | None,
    store: NoustStore,
    failed: Callable[[str, BaseException], None],
) -> None:
    """
    Remove what a deleted application's deployments kept outside its directory.

    Args:
        domain: The application, whose row is gone.
        source: The source it had.
        store: The store.
        failed: Records what could not be removed as a warning of the deletion.
    """
    forget_upload(source, failed)
    name = domain_to_app_name(domain)
    others = store.list_apps()
    if any(domain_to_app_name(app.domain) == name for app in others):
        # Two domains gave one name before that was refused: what is there is the other's too.
        return
    kept = recipe_source_dir(name, store)
    # An application imported from this one is deployed from the same folder.
    named = any(_names(app.source, kept) for app in others)
    for directory in (cache_dir_for(name), *(() if named else (kept,))):
        try:
            _remove(directory)
        except OSError as exc:
            failed(f"{directory} was not removed", exc)
