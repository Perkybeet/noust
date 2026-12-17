# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a deployment takes from a folder of this server an operator names as its source."""

from __future__ import annotations

import os
from pathlib import Path

#: What a local folder has that a deployment makes for itself or must not take along.
NOT_COPIED = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".env.local"})


def links_out_of(folder: Path) -> list[Path]:
    """
    Find the links of a folder that name something outside it, among what is copied of it.

    Args:
        folder: The folder, with no link in its own path.

    Returns:
        Their paths inside it.
    """
    found = []
    for directory, names, files in os.walk(folder):
        names[:] = [name for name in names if name not in NOT_COPIED]
        for name in (*names, *(file for file in files if file not in NOT_COPIED)):
            link = Path(directory) / name
            if link.is_symlink():
                target = Path(os.path.normpath(link.parent / os.readlink(link)))
                if not target.is_relative_to(folder):
                    found.append(link.relative_to(folder))
    return found


__all__ = ["NOT_COPIED", "links_out_of"]
