# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The filesystem of the console's seeded server is the real one, kept inside its sandbox.

It writes every method of the seam again to judge the paths first, so it falls behind when one
of them changes. What is defended:

- **Every change is judged**: a method of the seam the sandbox does not cover would write on the
  machine of whoever runs it.
- **It takes what the real one takes**: with a parameter less, the server stops while it is
  being seeded, and every browser test with it.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from noust.core.fs import FileSystem
from scripts.console_server.sandbox import make_sandbox_filesystem


def test_it_covers_every_change_with_the_parameters_of_the_seam() -> None:
    sandboxed = type(make_sandbox_filesystem(SimpleNamespace(contains=lambda _path: False)))

    assert FileSystem.__abstractmethods__ - set(vars(sandboxed)) == set()
    behind = {
        name
        for name in FileSystem.__abstractmethods__
        if list(inspect.signature(getattr(sandboxed, name)).parameters)
        != list(inspect.signature(getattr(FileSystem, name)).parameters)
    }
    assert behind == set()
