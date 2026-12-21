# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The environment file of an application deployed in place, kept through a change of its tree."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from noust.core.fs import SECRET_MODE, get_fs


@contextmanager
def kept_env_file(env_file: Path) -> Iterator[None]:
    """
    Put an environment file back as it was once the tree around it has changed.

    The tree is the application's to write in, so the file is taken as what it is: one that is a
    link stays the same link, and what it names is neither read nor written.

    Args:
        env_file: The file; nothing is put back when there is none.

    Yields:
        Nothing; the tree changes inside. When that fails the file is left as it is.
    """
    link = os.readlink(env_file) if env_file.is_symlink() else None
    # The same link, its owner included: a web server that checks a link's owner sees it as before.
    status = os.lstat(env_file) if link is not None else None
    content = env_file.read_text() if link is None and env_file.is_file() else None
    yield
    fs = get_fs()
    if link is not None:
        fs.symlink(
            Path(link),
            env_file,
            owner=None if status is None else (status.st_uid, status.st_gid),
        )
    elif content is not None:
        fs.write_text(env_file, content, mode=SECRET_MODE)


__all__ = ["kept_env_file"]
