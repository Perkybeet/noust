# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
HTTP/2 is turned on the way the nginx on this server reads it (item 205).

nginx 1.25.1 made ``listen 443 ssl http2;`` deprecated and ``http2 on;`` the way; a server that still
reads the old form prints a warning at every reload, and one that does not know the new directive
(Ubuntu 22.04 with 1.18, Debian 12 with 1.22, Ubuntu 24.04 with 1.24) refuses the whole
configuration. What is pinned: one decision per version of nginx (``core/nginx_versions``), every
template reads it, a version nobody could read keeps the old form (which an old nginx accepts and a
new one only warns about), the console reads both forms, a site the operator wrote is never
rewritten, and what is translated says the form its target reads.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.core.config import Config
from noust.core.nginx_versions import (
    HTTP2_DIRECTIVE_SINCE,
    http2_is_a_directive,
    parse_version,
    version_in_banner,
)
from noust.core.runner import FakeRunner
from noust.deployers.helpers.nginx_config import NginxAdvancedConfig, NginxConfigBuilder, NginxRoute
from noust.managers import siteconf
from noust.managers.nginx_manager import NginxManager
from noust.managers.siteconf.translate import translate
from noust.managers.webserver import APACHE_BACKEND, WebServerManager

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "noust" / "templates" / "nginx"
SOURCE = Path(__file__).resolve().parent.parent / "src" / "noust"

OLD = "listen 443 ssl http2;"
OLD_V6 = "listen [::]:443 ssl http2;"
NEW = "listen 443 ssl;"
NEW_V6 = "listen [::]:443 ssl;"
SEPARATE = "http2 on;"


class _Workspace:
    """What the monorepo template reads of a workspace."""

    def __init__(self, name: str, subdomain: str, port: int) -> None:
        self.name, self.subdomain, self.port = name, subdomain, port


def _advanced() -> dict[str, Any]:
    config = NginxAdvancedConfig(routes=[NginxRoute(path="/", upstream_port=3000)])
    return NginxConfigBuilder().build_context(config, "example.com", ssl=True)


#: Every nginx template that writes a TLS server block, with the variables that make it write one.
SITES: dict[str, tuple[str, dict[str, Any]]] = {
    "proxy": ("proxy", {"ssl": True, "port": 3000}),
    "proxy_aliases": (
        "proxy",
        {"ssl": True, "port": 3000, "redirect_domains": ["www.example.com", "old.example.org"]},
    ),
    "proxy_one_server": (
        "proxy",
        {"ssl": True, "port": 3000, "policy": {"force_https": False}},
    ),
    "static": ("static", {"ssl": True, "static_dir": "/var/www/apps/example.com/dist"}),
    "fastcgi": ("fastcgi", {"ssl": True, "php_socket": "/run/php/x.sock"}),
    "hooks": ("hooks", {"ssl": True}),
    "console": ("console", {"ssl": True, "port": 8080}),
    "monorepo": (
        "monorepo",
        {
            "ssl": True,
            "workspaces": [_Workspace("web", "app", 3000), _Workspace("api", "api", 3001)],
            "port": 3000,
            "primary_subdomain": "app",
        },
    ),
}


@pytest.fixture
def sandbox_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A configuration file of the test's own, so no machine's settings reach the sites."""
    path = tmp_path / "etc" / "noust" / "config.yaml"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr("noust.core.config.DEFAULT_CONFIG_PATH", path)
    Config.reset_instance()
    try:
        yield path
    finally:
        Config.reset_instance()


def manager_of(version: str | None) -> NginxManager:
    """An nginx manager whose ``nginx -v`` says what a server with that version says."""
    runner = FakeRunner()
    if version is not None:
        runner.script(["nginx", "-v"], stderr=f"nginx version: nginx/{version}\n")
    return NginxManager(runner=runner)


def render(version: str | None, name: str) -> str:
    template, context = SITES[name]
    return manager_of(version).render_config("example.com", template, context)


def listen_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if "listen" in line and "443" in line]


# -- the one decision ------------------------------------------------------------------------------


class TestTheDecision:
    @pytest.mark.parametrize(
        ("banner", "numbers"),
        [
            ("1.24.0", (1, 24, 0)),
            ("1.18.0 (Ubuntu)", (1, 18, 0)),
            ("1.26.3", (1, 26, 3)),
            ("", ()),
            (None, ()),
            ("not a version", ()),
        ],
    )
    def test_a_version_is_read_from_what_nginx_prints(
        self, banner: str | None, numbers: tuple[int, ...]
    ) -> None:
        assert parse_version(banner) == numbers

    def test_a_version_is_found_inside_the_banner_of_nginx_V(self) -> None:
        text = "nginx version: nginx/1.25.3\nbuilt with OpenSSL 3.0.13\n"

        assert version_in_banner(text) == (1, 25, 3)
        assert version_in_banner("nothing here") == ()

    @pytest.mark.parametrize(
        ("version", "separate"),
        [
            ("1.18.0", False),
            ("1.22.1", False),
            ("1.24.0", False),
            ("1.25.0", False),
            ("1.25.1", True),
            ("1.25.3", True),
            ("1.26.3", True),
            ("1.28.0", True),
            ("2.0.0", True),
        ],
    )
    def test_the_directive_exists_from_1_25_1(self, version: str, separate: bool) -> None:
        assert http2_is_a_directive(parse_version(version)) is separate

    def test_a_version_nobody_could_read_keeps_the_form_every_nginx_accepts(self) -> None:
        assert HTTP2_DIRECTIVE_SINCE == (1, 25, 1)
        assert http2_is_a_directive(()) is False


# -- the templates ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("sandbox_config")
class TestEveryTemplateReadsIt:
    @pytest.mark.parametrize("version", ["1.18.0", "1.22.1", "1.24.0", "1.25.0", None])
    @pytest.mark.parametrize("name", sorted(SITES))
    def test_an_old_nginx_gets_http2_on_the_listener(self, version: str | None, name: str) -> None:
        rendered = render(version, name)

        assert SEPARATE not in rendered
        lines = listen_lines(rendered)
        assert lines and OLD in lines and OLD_V6 in lines
        assert NEW not in lines and NEW_V6 not in lines

    @pytest.mark.parametrize("version", ["1.25.1", "1.26.3", "1.28.0"])
    @pytest.mark.parametrize("name", sorted(SITES))
    def test_a_new_nginx_gets_the_directive_once_for_each_tls_server(
        self, version: str, name: str
    ) -> None:
        rendered = render(version, name)

        assert "ssl http2" not in rendered
        lines = listen_lines(rendered)
        # Each TLS server block has its two listeners and one directive, after them.
        blocks = lines.count(NEW)
        assert blocks >= 1
        assert lines.count(NEW_V6) == blocks
        assert rendered.count(SEPARATE) == blocks

    @pytest.mark.parametrize("name", sorted(SITES))
    def test_the_directive_sits_inside_its_server_block_beside_the_listeners(
        self, name: str
    ) -> None:
        rendered = render("1.26.3", name)

        for match in re.finditer(r"(?m)^    listen \[::\]:443 ssl;\n", rendered):
            assert rendered[match.end() :].startswith(f"    {SEPARATE}\n")

    def test_the_advanced_site_reads_it_too(self) -> None:
        manager = manager_of("1.26.3")

        new = manager.render_config("example.com", "advanced", _advanced())
        old = manager_of("1.24.0").render_config("example.com", "advanced", _advanced())

        assert "ssl http2" not in new and new.count(SEPARATE) == 1
        assert old.count(OLD) == 1 and SEPARATE not in old

    def test_an_old_site_is_written_exactly_as_it_always_was(self) -> None:
        rendered = render("1.24.0", "proxy")

        assert "    listen 443 ssl http2;\n    listen [::]:443 ssl http2;\n    server_name" in (
            rendered
        )

    def test_http3_goes_beside_http2_on_a_nginx_that_has_both(self) -> None:
        manager = manager_of("1.26.3")

        rendered = manager.render_config(
            "example.com", "proxy", {"ssl": True, "port": 3000, "policy": {"http3": True}}
        )

        assert "listen 443 quic;" in rendered and "http3 on;" in rendered
        assert NEW in rendered and SEPARATE in rendered and "ssl http2" not in rendered

    def test_the_apache_templates_never_say_it(self) -> None:
        manager = WebServerManager(APACHE_BACKEND, runner=FakeRunner())

        rendered = manager.render_config("example.com", "proxy", {"ssl": True, "port": 3000})

        assert "http2 on;" not in rendered and "ssl http2" not in rendered

    def test_a_template_rendered_without_a_manager_keeps_the_old_form(self) -> None:
        from noust.core.templates import text_environment

        template = text_environment("templates/nginx").get_template("monorepo.conf.j2")
        workspaces = [_Workspace("web", "app", 3000)]

        rendered = template.render(domain="example.com", workspaces=workspaces, ssl=True)

        assert OLD in rendered and SEPARATE not in rendered

    def test_the_decision_is_read_from_the_server_each_time_it_matters(self) -> None:
        runner = FakeRunner()
        manager = NginxManager(runner=runner)
        runner.script(["nginx", "-v"], stderr="nginx version: nginx/1.24.0\n")
        before = manager.render_config("example.com", "proxy", {"ssl": True, "port": 3000})
        runner.script(["nginx", "-v"], stderr="nginx version: nginx/1.26.3\n")
        after = manager.render_config("example.com", "proxy", {"ssl": True, "port": 3000})

        assert OLD in before and SEPARATE not in before
        assert SEPARATE in after and "ssl http2" not in after


class TestNothingSpellsItByHand:
    def test_no_template_writes_the_listener_with_http2_itself(self) -> None:
        offenders = [
            path.name
            for path in sorted(TEMPLATES.glob("*.j2"))
            if re.search(r"ssl\s+http2", path.read_text()) and path.name != "_listen_tls.j2"
        ]

        assert offenders == []

    @pytest.mark.parametrize(
        ("version", "lines"),
        [
            ("1.24.0", [f"    {OLD}", f"    {OLD_V6}"]),
            ("1.26.3", [f"    {NEW}", f"    {NEW_V6}", f"    {SEPARATE}"]),
            (None, [f"    {OLD}", f"    {OLD_V6}"]),
        ],
    )
    def test_the_monorepos_own_listeners_say_what_the_templates_say(
        self, version: str | None, lines: list[str]
    ) -> None:
        from noust.deployers.monorepo import MonorepoDeployer

        assert MonorepoDeployer._tls_listeners(manager_of(version)) == lines

    def test_the_monorepo_that_writes_its_own_text_reads_the_same_decision(self) -> None:
        source = (SOURCE / "deployers" / "monorepo.py").read_text()

        assert "ssl http2" not in source
        assert "_listen_tls.j2" in source


# -- what is already written -----------------------------------------------------------------------


@pytest.mark.usefixtures("sandbox_config")
class TestSitesAlreadyWritten:
    def test_a_site_of_the_operator_is_never_rewritten_in_either_form(self, tmp_path: Path) -> None:
        from dataclasses import replace

        from noust.deployers.helpers.site import write_template_site
        from noust.managers.webserver import NGINX_BACKEND

        runner = FakeRunner()
        runner.script(["nginx", "-v"], stderr="nginx version: nginx/1.26.3\n")
        manager = NginxManager(
            backend=replace(
                NGINX_BACKEND,
                sites_available=tmp_path / "nginx/sites-available",
                sites_enabled=tmp_path / "nginx/sites-enabled",
            ),
            runner=runner,
        )
        theirs = "server {\n    listen 443 ssl http2;\n    server_name example.com;\n}\n"
        path = manager.config_path("example.com")
        path.parent.mkdir(parents=True)
        path.write_text(theirs)

        class Quiet:
            def warning(self, *_args: object, **_kwargs: object) -> None: ...
            def debug(self, *_args: object, **_kwargs: object) -> None: ...
            def info(self, *_args: object, **_kwargs: object) -> None: ...

        outcome = write_template_site(
            manager,
            "example.com",
            template="proxy",
            context={"ssl": True, "port": 3000},
            logger=Quiet(),  # type: ignore[arg-type]
        )

        assert outcome == "kept_operator"
        assert path.read_text() == theirs

    def test_a_site_noust_wrote_in_the_old_form_is_written_again_in_the_new_one(
        self, tmp_path: Path
    ) -> None:
        from dataclasses import replace

        from noust.managers.webserver import NGINX_BACKEND

        runner = FakeRunner()
        runner.script(["nginx", "-v"], stderr="nginx version: nginx/1.24.0\n")
        backend = replace(
            NGINX_BACKEND,
            sites_available=tmp_path / "nginx/sites-available",
            sites_enabled=tmp_path / "nginx/sites-enabled",
        )
        manager = NginxManager(backend=backend, runner=runner)
        context = {"ssl": True, "port": 3000}
        path = manager.config_path("example.com")
        path.parent.mkdir(parents=True)
        path.write_text(manager.render_config("example.com", "proxy", context))
        assert OLD in path.read_text()

        runner.script(["nginx", "-v"], stderr="nginx version: nginx/1.26.3\n")
        manager.update_site("example.com", template="proxy", context=context)

        assert SEPARATE in path.read_text() and "ssl http2" not in path.read_text()


# -- what is read and what is translated -----------------------------------------------------------

HTTP2_ON = """server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name example.com;
    ssl_certificate /etc/ssl/a.pem;
    ssl_certificate_key /etc/ssl/a.key;
    location / { return 200 ok; }
}
"""

HTTP2_ON_FIRST = HTTP2_ON.replace(
    "    listen 443 ssl;\n    listen [::]:443 ssl;\n    http2 on;\n",
    "    http2 on;\n    listen 443 ssl;\n    listen [::]:443 ssl;\n",
)

HTTP2_ON_THE_LISTENER = HTTP2_ON.replace("ssl;\n", "ssl http2;\n", 2).replace("    http2 on;\n", "")


def read(text: str) -> siteconf.SiteStructure:
    return siteconf.structure(siteconf.parse(text, "nginx"))


class TestTheConsoleReadsBothForms:
    @pytest.mark.parametrize(
        "text", [HTTP2_ON, HTTP2_ON_FIRST, HTTP2_ON_THE_LISTENER], ids=["after", "before", "old"]
    )
    def test_the_server_speaks_http2_whichever_way_it_was_written(self, text: str) -> None:
        (server,) = read(text).servers

        assert server.http2 is True
        assert [listen.http2 for listen in server.listens if listen.ssl] == [True, True]

    def test_a_server_that_says_nothing_does_not(self) -> None:
        (server,) = read(HTTP2_ON.replace("    http2 on;\n", "")).servers

        assert server.http2 is False
        assert [listen.http2 for listen in server.listens] == [False, False]

    def test_off_is_off(self) -> None:
        (server,) = read(HTTP2_ON.replace("http2 on;", "http2 off;")).servers

        assert server.http2 is False


class TestTranslation:
    @pytest.mark.parametrize("text", [HTTP2_ON, HTTP2_ON_FIRST], ids=["after", "before"])
    def test_the_directive_is_read_wherever_it_stands_among_the_listeners(self, text: str) -> None:
        result = translate(text, source="nginx", target="apache", domain="example.com")

        assert "Protocols h2 http/1.1" in result.text

    def _apache(self) -> str:
        return (
            "<VirtualHost *:443>\n    ServerName example.com\n    SSLEngine on\n"
            "    SSLCertificateFile /etc/ssl/a.pem\n    SSLCertificateKeyFile /etc/ssl/a.key\n"
            "    Protocols h2 http/1.1\n    DocumentRoot /var/www/html\n</VirtualHost>\n"
        )

    def test_an_nginx_that_reads_the_directive_is_written_it(self) -> None:
        result = translate(
            self._apache(),
            source="apache",
            target="nginx",
            domain="example.com",
            http2_directive=True,
        )

        assert "listen 443 ssl;" in result.text
        assert "http2 on;" in result.text and "ssl http2" not in result.text

    def test_an_nginx_that_does_not_is_written_the_listener(self) -> None:
        result = translate(self._apache(), source="apache", target="nginx", domain="example.com")

        assert "listen 443 ssl http2;" in result.text and "http2 on;" not in result.text

    def test_the_move_to_another_web_server_asks_the_target_what_it_reads(self) -> None:
        source = (SOURCE / "deployers" / "webserver_move_plan.py").read_text()

        assert "http2_directive=" in source
