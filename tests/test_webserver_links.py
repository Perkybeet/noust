# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A site Noust writes follows a link under an application's directory only to what the link's owner owns.

The web server reads the tree an application's account writes. A link there to another
application's files, or to the system's, served them to anyone who asked: nginx and Apache follow
links by default. It is checked from the application's directory down, not from the directory
served: a running application that can replace its release's ``public`` (or ``current``, where it
owns the application's directory) with a link to another tree would otherwise have that tree served.
nginx is told ``disable_symlinks if_not_owner from=<the application's directory>`` right after each
``root`` and ``alias`` of an application's files; Apache ``SymLinksIfOwnerMatch`` in a
``<Directory>`` of that directory and of the one it serves. A template that serves files from an
application's tree and says neither fails here, and so does a site written again by the pass of
:mod:`noust.managers.served_links` that does not say what the template says.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from noust.core.runner import FakeRunner
from noust.managers.apache_manager import ApacheManager
from noust.managers.nginx_manager import NginxManager
from noust.managers.siteconf.links import bind_links, is_bound, unbind_links
from noust.managers.webserver import APACHE_BACKEND, NGINX_BACKEND, WebServerManager
from tests.support.webserver_managers import FakeStore

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "noust" / "templates"

#: A directory served from a value of the site's (not the shared ACME webroot, which is spelled).
_SERVED = re.compile(r"(\s*)(root|alias) \{\{[^}]*\}\};")
_CHECK = "disable_symlinks if_not_owner from={{ app_tree or '$document_root' }};"

#: An application on releases: what its sites serve goes through ``current``.
TREE = "/var/www/apps/shop-example-com"
CONTEXT: dict[str, Any] = {
    "app_tree": TREE,
    "app_path": f"{TREE}/current",
    "document_root": f"{TREE}/current/public",
    "static_dir": f"{TREE}/current/dist",
    "app_name": "shop-example-com",
    "max_upload_bytes": 1048576,
}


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
        served = re.findall(r"\n    <Directory \{\{ (?!app_tree)[^}]*\}\}>", text)
        # Each <Directory> of a value of the site has the application's directory before it.
        for directory in served:
            before = text[: text.index(directory)]
            assert before.rstrip().endswith("{% endif %}"), (path.name, directory)
            assert "<Directory {{ app_tree }}>\n        Options +SymLinksIfOwnerMatch" in before


@pytest.fixture
def managers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    fake = FakeStore()
    monkeypatch.setattr("noust.managers.webserver.get_store", lambda: fake)
    monkeypatch.setattr("noust.managers.cert_manager.get_store", lambda: fake)
    yield {
        "nginx": NginxManager(
            runner=FakeRunner(),
            backend=replace(
                NGINX_BACKEND,
                sites_available=tmp_path / "nginx/sites-available",
                sites_enabled=tmp_path / "nginx/sites-enabled",
            ),
        ),
        "apache": ApacheManager(
            runner=FakeRunner(),
            backend=replace(
                APACHE_BACKEND,
                sites_available=tmp_path / "apache/sites-available",
                sites_enabled=tmp_path / "apache/sites-enabled",
            ),
        ),
    }


SITES = [("nginx", "fastcgi"), ("nginx", "static"), ("apache", "fastcgi"), ("apache", "static")]


def _render(manager: WebServerManager, template: str, **extra: Any) -> str:
    return manager.render_config("shop.example.com", template, {**CONTEXT, **extra})


@pytest.mark.parametrize(("server", "template"), SITES)
def test_links_are_checked_from_the_applications_directory_not_the_release(
    managers: dict[str, WebServerManager], server: str, template: str
) -> None:
    text = _render(managers[server], template)

    if server == "nginx":
        assert re.findall(r"disable_symlinks if_not_owner from=(\S+);", text) == [TREE]
        root = re.search(r"\n    root (\S+);", text)
        assert root is not None and root.group(1).startswith(f"{TREE}/current/")
    else:
        directories = re.findall(r"<Directory (\S+)>\n\s+Options ([^\n]+)", text)
        assert (TREE, "+SymLinksIfOwnerMatch") in directories
        # Above the served directory, which follows the same rule.
        served = next(
            path
            for path in re.findall(r"<Directory (\S+)>", text)
            if path.startswith(f"{TREE}/current/")
        )
        assert text.index(f"<Directory {TREE}>") < text.index(f"<Directory {served}>")


@pytest.mark.parametrize(("server", "template"), SITES)
def test_a_site_that_is_no_applications_checks_from_what_it_serves(
    managers: dict[str, WebServerManager], server: str, template: str
) -> None:
    text = _render(managers[server], template, app_tree=None)

    if server == "nginx":
        assert "disable_symlinks if_not_owner from=$document_root;" in text
    else:
        assert f"<Directory {TREE}>" not in text
        assert "+SymLinksIfOwnerMatch" in text


def _as_before(text: str, server: str) -> str:
    """A site as an earlier version wrote it: no rule at all, every link followed."""
    if server == "nginx":
        return "".join(
            line for line in text.splitlines(keepends=True) if "disable_symlinks" not in line
        )
    text = text.replace(
        f"    <Directory {TREE}>\n        Options +SymLinksIfOwnerMatch\n    </Directory>\n", ""
    )
    return text.replace("SymLinksIfOwnerMatch", "FollowSymLinks")


def _without_comments(text: str) -> str:
    return "".join(
        line for line in text.splitlines(keepends=True) if not line.strip().startswith("#")
    )


@pytest.mark.parametrize(("server", "template"), SITES)
def test_the_pass_writes_into_an_earlier_site_what_the_template_writes(
    managers: dict[str, WebServerManager], server: str, template: str
) -> None:
    text = _render(managers[server], template)
    earlier = _as_before(text, server)
    assert earlier != text

    written = bind_links(earlier, "nginx" if server == "nginx" else "apache", TREE)

    assert _without_comments(written) == _without_comments(text)
    assert is_bound(written, "nginx" if server == "nginx" else "apache", TREE)
    assert bind_links(written, "nginx" if server == "nginx" else "apache", TREE) == written


def test_a_rule_from_the_served_directory_is_moved_to_the_applications() -> None:
    text = (
        "server {\n    listen 80;\n    root /srv/a/current/public;\n"
        "    disable_symlinks if_not_owner from=$document_root;\n"
        "    location /assets/ {\n        alias /srv/a/current/build/;\n    }\n"
        "    location ^~ /.well-known/acme-challenge/ {\n        root /var/www/html;\n    }\n}\n"
    )

    written = bind_links(text, "nginx", "/srv/a")

    assert written == (
        "server {\n    listen 80;\n    root /srv/a/current/public;\n"
        "    disable_symlinks if_not_owner from=/srv/a;\n"
        "    location /assets/ {\n        alias /srv/a/current/build/;\n"
        "        disable_symlinks if_not_owner from=/srv/a;\n    }\n"
        "    location ^~ /.well-known/acme-challenge/ {\n        root /var/www/html;\n    }\n}\n"
    )


def test_a_directory_another_application_starts_with_is_not_its_own() -> None:
    text = "server {\n    root /srv/ab/current;\n}\n"

    assert bind_links(text, "nginx", "/srv/a") == text


@pytest.mark.parametrize("tree", ["/srv/my app", '/srv/a"b', "srv/relative", "/srv/a;b", ""])
def test_a_directory_a_site_would_have_to_quote_is_never_written(tree: str) -> None:
    text = "server {\n    root /srv/my app/current;\n}\n".replace("/srv/my app", tree or "/x")

    assert bind_links(text, "nginx", tree) == text


def test_an_apache_directory_that_is_the_applications_gets_no_second() -> None:
    text = (
        "<VirtualHost *:80>\n    DocumentRoot /srv/a\n    <Directory /srv/a>\n"
        "        Options -Indexes +FollowSymLinks\n    </Directory>\n</VirtualHost>\n"
    )

    assert bind_links(text, "apache", "/srv/a") == text.replace(
        "+FollowSymLinks", "+SymLinksIfOwnerMatch"
    )


@pytest.mark.parametrize("server", ["nginx", "apache"])
def test_a_deployment_on_releases_checks_from_the_applications_directory(
    tmp_path: Path, managers: dict[str, WebServerManager], server: str
) -> None:
    """The site a deployer writes names the store's directory, not ``current`` below it."""
    from noust.deployers.static import StaticDeployer

    application = tmp_path / "apps" / "shop"
    made = StaticDeployer(runner=FakeRunner())
    made.configure("shop.example.com", "/srv/shop", app_path=application, webserver=server)
    made._layout = "releases"
    (made.tree_root / "dist").mkdir(parents=True)
    (made.tree_root / "dist" / "index.html").write_text("own")
    made.inspect_site()

    made._write_site(managers[server], with_ssl=False)  # type: ignore[arg-type]

    text = managers[server].config_path("shop.example.com").read_text()
    if server == "nginx":
        assert f"disable_symlinks if_not_owner from={application};" in text
        assert f"root {application}/current/" in text
    else:
        assert f"<Directory {application}>\n        Options +SymLinksIfOwnerMatch" in text


@pytest.mark.parametrize(("server", "template"), SITES)
def test_going_back_checks_from_the_served_directory_and_nothing_above_it(
    managers: dict[str, WebServerManager], server: str, template: str
) -> None:
    """Before a version that makes ``current`` root's: the rule as 4.4 wrote it before this one."""
    kind = "nginx" if server == "nginx" else "apache"
    text = _render(managers[server], template)

    back = unbind_links(text, kind, TREE)

    assert back == _without_tree(text, server)
    assert f"from={TREE}" not in back and f"<Directory {TREE}>" not in back
    assert unbind_links(back, kind, TREE) == back
    assert bind_links(back, kind, TREE) == text


def _without_tree(text: str, server: str) -> str:
    if server == "nginx":
        return text.replace(f"from={TREE};", "from=$document_root;")
    return re.sub(
        rf"\n *<Directory {re.escape(TREE)}>\n *Options \+SymLinksIfOwnerMatch\n *</Directory>",
        "",
        text,
    )


def test_going_back_leaves_a_directory_that_says_more_than_the_rule() -> None:
    text = (
        "<VirtualHost *:80>\n    <Directory /srv/a>\n        Options +SymLinksIfOwnerMatch\n"
        "        Require all granted\n    </Directory>\n"
        "    <Directory /srv/a/current>\n        Options -Indexes +SymLinksIfOwnerMatch\n"
        "    </Directory>\n</VirtualHost>\n"
    )

    assert unbind_links(text, "apache", "/srv/a") == text
