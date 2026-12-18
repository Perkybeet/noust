# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A site Noust writes follows a link under the directory it serves only to what the link's owner owns.

The web server reads the tree an application's account writes. A link there to another
application's files, or to the system's, served them to anyone who asked: nginx and Apache follow
links by default. nginx is told ``disable_symlinks if_not_owner`` from the served directory, right
after each ``root`` and ``alias`` of an application's files; Apache ``SymLinksIfOwnerMatch``. A
template that serves files from an application's tree and says neither fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "noust" / "templates"

#: A directory served from a value of the site's (not the shared ACME webroot, which is spelled).
_SERVED = re.compile(r"(\s*)(root|alias) \{\{[^}]*\}\};")
_CHECK = "disable_symlinks if_not_owner from=$document_root;"


def test_every_directory_an_nginx_site_serves_checks_the_owners_of_its_links() -> None:
    found = []
    for path in sorted((TEMPLATES / "nginx").glob("*.j2")):
        lines = path.read_text().splitlines()
        for index, line in enumerate(lines):
            served = _SERVED.fullmatch(line)
            if served:
                found.append((path.name, served.group(2)))
                # The next line, at the same depth: the context of that root or alias.
                assert lines[index + 1] == f"{served.group(1)}{_CHECK}", (path.name, line)

    assert found == [
        ("advanced.conf.j2", "alias"),
        ("fastcgi.conf.j2", "root"),
        ("proxy.conf.j2", "alias"),
        ("static.conf.j2", "root"),
    ]


def test_no_apache_site_follows_every_link() -> None:
    for path in sorted((TEMPLATES / "apache").glob("*.j2")):
        text = path.read_text()
        assert "FollowSymLinks" not in text.replace("SymLinksIfOwnerMatch", ""), path.name
        if "<Directory" in text:
            assert "+SymLinksIfOwnerMatch" in text, path.name
