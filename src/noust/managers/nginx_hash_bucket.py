# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Room in nginx's table of server names, for a long domain (item 203).

nginx keeps the names of every site in one hash table, and a name that does not fit in a bucket
makes it refuse the whole configuration ("could not build server_names_hash"). The bucket is 32
or 64 bytes (the processor's cache line) unless somebody raises ``server_names_hash_bucket_size``,
and that setting lives in ``http``: not in a site, so a deployment that brings a long name cannot
carry it.

``noust setup init`` sets it to 128 in a file of its own, ``sites-available/00-noust-hash`` linked
in ``sites-enabled``, which http includes like every site Noust writes, so the main configuration
is never edited. It does that only when no file of ``nginx -T`` says anything about the setting: a
second one is an error of nginx's, certbot's nginx plugin adds the same 128 when it finds none, and
what an operator chose stays theirs. nginx is asked before (what is read), after (what is written
and that it is read) and the file is taken away again when it objects.

A server whose certificates an old certbot renews through its nginx plugin is left as it is. That
certbot (before 1.24: Ubuntu 22.04) does not see a setting in a file http includes and adds its own
at every renewal, so nginx would refuse each one and the certificates would expire weeks later with
nobody having touched them.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from noust.central import require_server_role
from noust.core import paths
from noust.core.certbot_versions import nginx_plugin_clashes, version_of
from noust.core.exceptions import ValidationError
from noust.core.server_text import ServerText, say
from noust.managers.nginx_manager import NginxManager
from noust.managers.siteconf import Kind, ParseError, parse
from noust.managers.siteconf.dump import sections
from noust.managers.siteconf.tree import Block, Directive, Node, Tree
from noust.managers.webserver import HASH_ANCHOR_SITE, WebServerManager

#: The directive, spelled once.
DIRECTIVE = "server_names_hash_bucket_size"

#: What Noust sets: certbot's nginx plugin sets the same, and it holds a name of 110 characters.
BUCKET_SIZE = 128

#: The longest name that fits in :data:`BUCKET_SIZE` (an element is a pointer and the name rounded
#: up to a pointer, and the bucket holds one and the pointer that ends it).
LONGEST_NAME = 110

#: The file's name, in ``sites-available`` and ``sites-enabled``.
SITE_NAME = HASH_ANCHOR_SITE

#: The command that sets it up, which the doctor and a refused deployment give.
COMMAND = "sudo noust setup init"

#: Where certbot keeps how each certificate was ordered, which is how it renews it.
RENEWAL_DIR = Path("/etc/letsencrypt/renewal")

_THROUGH_NGINX = re.compile(r"\s*authenticator\s*=\s*nginx\s*")

_NGINX: Kind = "nginx"

Action = Literal[
    "written",
    "already",
    "set_elsewhere",
    "unreadable",
    "operator_file",
    "renewals_first",
    "would_write",
    "not_nginx",
]


@dataclass(frozen=True)
class HashBucketOutcome:
    """
    What setting up the table did.

    Attributes:
        action: ``written`` (the file is there and nginx has read it), ``already`` (it was there),
            ``set_elsewhere`` (another file sets it, which is left alone), ``unreadable`` (nginx
            could not be asked, so nothing was written), ``operator_file`` (a file of the
            operator's has the name), ``renewals_first`` (certificates an old certbot renews
            would stop renewing), ``would_write`` (a rehearsal) or ``not_nginx``.
        files: The files that set it, for ``set_elsewhere`` and ``already``; certbot's files of
            those certificates, for ``renewals_first``.
        reloaded: Whether nginx was reloaded, for ``written``; False when it was not running.
        output: What nginx said when it could not be asked, verbatim, for ``unreadable``.
    """

    action: Action
    files: tuple[str, ...] = ()
    reloaded: bool = False
    output: str = ""


def _sets_it(nodes: list[Node]) -> bool:
    """
    Args:
        nodes: The statements of a file, or of a block's body.

    Returns:
        Whether the directive is among them, at any depth.
    """
    for node in nodes:
        if isinstance(node, Directive) and node.name.value == DIRECTIVE:
            return True
        if isinstance(node, Block) and node.raw_body is None and _sets_it(node.children):
            return True
    return False


def files_setting(dump: str, *, skip: str = "") -> list[str]:
    """
    Name the files of ``nginx -T`` that set the directive.

    Args:
        dump: What ``nginx -T`` printed.
        skip: A file name to leave out (Noust's own).

    Returns:
        Their paths, in the order nginx read them. A comment that names the directive is not a
        setting. A file that names it and does not parse counts as one: nginx accepted it, so the
        fault is the reader's, and a second setting would be nginx's error.
    """
    found: list[str] = []
    for name, text in sections(dump):
        if skip and Path(name).name == skip:
            continue
        if DIRECTIVE not in text:
            continue
        try:
            tree: Tree = parse(text, _NGINX)
        except ParseError:
            found.append(name)
            continue
        if _sets_it(tree.children):
            found.append(name)
    return found


def is_missing(run: Callable[[list[str]], Any]) -> bool | None:
    """
    Say whether nobody sets the directive, as ``noust setup doctor`` asks it.

    Args:
        run: Runs a short read-only command and returns something with ``stdout``.

    Returns:
        True when nginx's configuration was read and no file sets it, False when one does, None
        when it could not be read (nginx absent or its configuration broken: other checks say so,
        and this one does not guess).
    """
    dump = str(getattr(run(["nginx", "-T"]), "stdout", "") or "")
    if not sections(dump):
        return None
    return not files_setting(dump)


def renewals_it_would_break(run: Callable[[list[str]], Any]) -> tuple[str, ...]:
    """
    Name the certificates that would stop renewing if Noust's file were written.

    Certbot renews by itself, from its own timer, the way each certificate was ordered. Through the
    nginx plugin of a certbot before 1.24 that means writing this same setting into ``nginx.conf``
    without seeing the one in Noust's file, and nginx refuses two.

    Args:
        run: Runs a short read-only command and returns something with ``stdout``.

    Returns:
        Certbot's files of those certificates; empty when there is none, or when the certbot here
        reads the files http includes. One that cannot be read counts: nothing is written on a
        guess that could cost a certificate.
    """
    through_nginx: list[str] = []
    for path in sorted(RENEWAL_DIR.glob("*.conf")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            through_nginx.append(str(path))
            continue
        if any(_THROUGH_NGINX.fullmatch(line) for line in lines):
            through_nginx.append(str(path))
    if not through_nginx:
        return ()
    said = run(["certbot", "--version"])
    version = version_of(f"{getattr(said, 'stdout', '')}\n{getattr(said, 'stderr', '')}")
    return tuple(through_nginx) if nginx_plugin_clashes(version) else ()


def explain_refusal(output: str, domain: str) -> ServerText | None:
    """
    Say what nginx's refusal means when it is the table of names that has no room.

    The one reading of that refusal, for the deployment that rewrites a site and the one that
    writes it the first time: nginx's own words name the directive and not the command that
    sets it.

    Args:
        output: What the configuration test printed.
        domain: The name that was being served.

    Returns:
        The sentence, with the command that makes room; None for any other refusal.
    """
    if "could not build server_names_hash" not in output:
        return None
    return say(
        "sites.name_does_not_fit",
        domain=domain,
        directive=DIRECTIVE,
        command=COMMAND,
        size=BUCKET_SIZE,
        longest=LONGEST_NAME,
    )


def server_manager() -> WebServerManager:
    """
    Returns:
        The nginx manager ``noust setup init`` sets the table up through.
    """
    return NginxManager()


def noust_set_the_table() -> bool:
    """
    Say whether the setting is in the file Noust wrote, which http includes.

    A certbot whose nginx plugin reads only ``nginx.conf`` does not see it there, which is why the
    certificate code asks (``core/certbot_versions.py``).

    Returns:
        True when Noust's file is enabled.
    """
    return HashBucket(server_manager()).link.exists()


class HashBucket:
    """
    Give nginx's table of server names room, once, where nobody has.

    Args:
        manager: The web server's manager; nothing is done for Apache, which has no such table.
    """

    def __init__(self, manager: WebServerManager) -> None:
        self._web = manager

    @property
    def file(self) -> Path:
        """Where the setting is kept."""
        return self._web.backend.sites_available / SITE_NAME

    @property
    def link(self) -> Path:
        """Where it is enabled."""
        return self._web.backend.sites_enabled / SITE_NAME

    def render(self) -> str:
        """
        Returns:
            The file's text.
        """
        return self._web.jinja_env.get_template("hash_bucket.j2").render(
            directive=DIRECTIVE, size=BUCKET_SIZE
        )

    def _dump(self) -> tuple[str | None, str]:
        """
        Returns:
            What ``nginx -T`` printed, or None when nginx could not be asked (it is not
            installed, or its configuration does not pass its own test), and what it said then.
        """
        result = self._web.runner.run(["nginx", "-T"], timeout=30)
        if not result.success:
            return None, "\n".join(part for part in (result.stderr, result.stdout) if part.strip())
        return (result.stdout if sections(result.stdout) else None), ""

    def ensure(self) -> HashBucketOutcome:
        """
        Set the directive when no file does, test it, and reload nginx.

        Returns:
            What was done; see :class:`HashBucketOutcome`.

        Raises:
            ValidationError: nginx refused the file, or does not read the directory it was
                written in. Nothing is left changed.
            OSError: The file or its link could not be written (and nothing is left of them).
        """
        require_server_role("sites")
        web = self._web
        if web.backend.name != "nginx":
            return HashBucketOutcome("not_nginx")
        dump, said = self._dump()
        if dump is None:
            return HashBucketOutcome("unreadable", output=said)
        everywhere = files_setting(dump)
        elsewhere = tuple(name for name in everywhere if Path(name).name != SITE_NAME)
        if elsewhere:
            return HashBucketOutcome("set_elsewhere", elsewhere)
        if everywhere:
            return HashBucketOutcome("already", tuple(everywhere))
        if self.file.exists() and not self._is_ours():
            return HashBucketOutcome("operator_file", (str(self.file),))
        at_risk = renewals_it_would_break(lambda argv: web.runner.run(argv, timeout=60))
        if at_risk:
            return HashBucketOutcome("renewals_first", at_risk)
        return self._write()

    def _is_ours(self) -> bool:
        """
        Returns:
            Whether the file that has this name says Noust wrote it.
        """
        try:
            return paths.carries_unit_marker(self.file.read_text(encoding="utf-8")[:2000])
        except OSError:
            return False

    def _write(self) -> HashBucketOutcome:
        """
        Write the file and its link, ask nginx, and reload it; put everything back on a refusal.

        Returns:
            The outcome: ``written``, or ``would_write`` in a rehearsal.

        Raises:
            ValidationError: As :meth:`ensure`.
            OSError: As :meth:`ensure`.
        """
        web = self._web
        fs = web.fs
        had_file = self.file.exists()
        had_link = self.link.exists() or self.link.is_symlink()
        try:
            fs.make_dir(self.file.parent, parents=True)
            fs.write_text(self.file, self.render(), mode=0o644)
            fs.make_dir(self.link.parent, parents=True)
            if not had_link:
                fs.symlink(self.file, self.link)
            if not self.file.exists():
                # A rehearsal recorded what it would have written, and nothing is there to test.
                return HashBucketOutcome("would_write")
            errors = web.config_errors()
            if errors is not None:
                raise ValidationError.from_text(
                    say("hash_bucket.nginx_refused", directive=DIRECTIVE, errors=str(errors)),
                    output=errors,
                    field="nginx",
                )
            after, _said = self._dump()
            if after is None or not files_setting(after):
                raise ValidationError.from_text(
                    say(
                        "hash_bucket.not_read",
                        path=str(self.link),
                        directive=DIRECTIVE,
                        size=BUCKET_SIZE,
                    ),
                    field="nginx",
                )
        except (ValidationError, OSError):
            if not had_link:
                fs.remove(self.link, missing_ok=True)
            if not had_file:
                fs.remove(self.file, missing_ok=True)
            raise
        return HashBucketOutcome("written", (str(self.link),), reloaded=web.reload())
