# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Every upload profile's finishing event is in the audit catalog.

``UploadStore.complete`` records ``self.profile.event`` when an upload is
received in full. That event reaches :func:`noust.core.audit.record` as an
attribute, not a literal, so the scan in :mod:`tests.test_audit_catalog` (which
reads literal names handed to recording calls) never sees it: an
``UploadProfile`` whose ``event`` is missing from the catalog records an
``audit.unknown_event`` in production instead. This scan reads the ``event=``
of every ``UploadProfile(...)`` in the source and holds it to the catalog, so
the next profile of this shape is declared before it ships.
"""

from __future__ import annotations

import ast
from pathlib import Path

from noust.core.audit.catalog import EVENTS

SOURCE = Path(__file__).resolve().parent.parent / "src" / "noust"


def upload_profile_events() -> dict[str, list[str]]:
    """
    Find the ``event=`` literal of every ``UploadProfile(...)`` in the source.

    Returns:
        Event name to where the profile that records it is defined, as
        ``path:line``.
    """
    found: dict[str, list[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            name = (
                function.attr
                if isinstance(function, ast.Attribute)
                else getattr(function, "id", None)
            )
            if name != "UploadProfile":
                continue
            for keyword in node.keywords:
                if keyword.arg != "event":
                    continue
                value = keyword.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    where = f"{path.relative_to(SOURCE.parent.parent)}:{node.lineno}"
                    found.setdefault(value.value, []).append(where)
    return found


def test_every_upload_profile_event_is_in_the_catalog() -> None:
    """A profile that records an undeclared event is a programming error, caught here."""
    unknown = {
        name: places for name, places in upload_profile_events().items() if name not in EVENTS
    }
    assert not unknown, (
        "These upload profiles record events missing from noust/core/audit/catalog.py; "
        "declare them there with a category, a severity and a sentence:\n"
        + "\n".join(f"  {name}: {', '.join(places)}" for name, places in sorted(unknown.items()))
    )


def test_the_scan_sees_the_profiles_the_code_is_known_to_define() -> None:
    """A scan that found nothing would pass forever; it must see real profiles."""
    names = upload_profile_events()
    for expected in ("db.import.upload", "source.upload", "releases.bundle.upload"):
        assert expected in names, f"the scan no longer sees the {expected} upload profile"
