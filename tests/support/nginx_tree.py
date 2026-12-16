# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An nginx that reads the files of a directory, for the tests of what Noust writes into http.

``nginx -T`` and ``nginx -t`` answer from the files that are really there: a main configuration that
includes ``conf.d/*.conf`` and ``sites-enabled/*``, a second ``server_names_hash_bucket_size`` is
the error nginx makes of it, and a server name that does not fit its bucket is the one nginx names
("could not build server_names_hash"). The sizes are nginx's own arithmetic (``ngx_hash_t``): an
element is a pointer and the name rounded up to a pointer's size, and the bucket must hold one
element and the pointer that ends it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from noust.core.runner import CommandResult, FakeRunner

DIRECTIVE = "server_names_hash_bucket_size"
#: What nginx uses when nobody says: 64 on the processors with a 64 byte cache line.
DEFAULT_BUCKET = 64

MAIN = """\
user www-data;
events {{
    worker_connections 768;
}}
http {{
    sendfile on;
{extra}
    include {root}/conf.d/*.conf;
{sites}
}}
"""


def fits(name: str, bucket: int) -> bool:
    """
    Say whether nginx can hold a server name in a bucket of this size.

    Args:
        name: The server name.
        bucket: ``server_names_hash_bucket_size``.

    Returns:
        True when an element and the pointer that ends the bucket fit in it.
    """
    pointer = 8
    element = pointer + -(-(len(name) + 2) // pointer) * pointer
    return element + pointer <= bucket


class SimulatedNginx(FakeRunner):
    """
    A runner whose ``nginx`` reads ``root``.

    Args:
        root: The directory that plays ``/etc/nginx``.
        main_extra: Lines to put inside ``http`` of the main configuration.
        includes_sites: Whether the main configuration includes ``sites-enabled`` (it does on
            Debian and Ubuntu, and Noust relies on it).
    """

    def __init__(self, root: Path, *, main_extra: str = "", includes_sites: bool = True) -> None:
        super().__init__()
        self.root = root
        self.rejects: str | None = None
        self.broken: bool = False
        self.missing: bool = False
        for name in ("conf.d", "sites-available", "sites-enabled"):
            (root / name).mkdir(parents=True, exist_ok=True)
        sites = f"    include {root}/sites-enabled/*;" if includes_sites else ""
        self.main = root / "nginx.conf"
        self.main.write_text(MAIN.format(root=root, extra=main_extra, sites=sites))

    # -- the files nginx reads -------------------------------------------------------------

    def files(self) -> list[Path]:
        """
        Returns:
            The main configuration and what it includes, in the order nginx reads them.
        """
        found = [self.main]
        text = self.main.read_text()
        for pattern in re.findall(r"include\s+(\S+);", text):
            directory, _, glob = pattern.rpartition("/")
            found.extend(sorted(Path(directory).glob(glob)))
        return found

    def dump(self) -> str:
        """
        Returns:
            What ``nginx -T`` prints: each file after its ``# configuration file`` line.
        """
        return "".join(f"# configuration file {path}:\n{path.read_text()}" for path in self.files())

    def setting(self) -> int | None:
        """
        Returns:
            The bucket size the files set, or None when nothing does.
        """
        values = re.findall(rf"^\s*{DIRECTIVE}\s+(\d+)\s*;", self.dump(), re.MULTILINE)
        return int(values[-1]) if values else None

    def problem(self) -> str | None:
        """
        Returns:
            What nginx would object to in these files, in its own words; None when it is content.
        """
        if self.broken:
            return 'nginx: [emerg] unexpected end of file, expecting "}" in nginx.conf:99'
        if self.rejects is not None:
            return self.rejects
        text = self.dump()
        found = re.findall(rf"^\s*{DIRECTIVE}\s+\d+\s*;", text, re.MULTILINE)
        if len(found) > 1:
            return f'nginx: [emerg] "{DIRECTIVE}" directive is duplicate in {self.main}:7'
        bucket = self.setting() or DEFAULT_BUCKET
        for names in re.findall(r"^\s*server_name\s+([^;]+);", text, re.MULTILINE):
            for name in names.split():
                if not fits(name, bucket):
                    return (
                        "nginx: [emerg] could not build server_names_hash, you should increase "
                        f"{DIRECTIVE}: {bucket}"
                    )
        return None

    # -- the programs ------------------------------------------------------------------------

    def _lookup(
        self,
        argv: Sequence[str],
        user: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        result = super()._lookup(argv, user, env)
        args = tuple(argv)
        if args[:1] != ("nginx",):
            return result
        if self.missing:
            return CommandResult(argv=args, exit_code=127, stderr="nginx: command not found")
        problem = self.problem()
        if args[1:] == ("-T",):
            if problem is not None:
                return CommandResult(argv=args, exit_code=1, stderr=problem)
            return CommandResult(
                argv=args, exit_code=0, stdout=self.dump(), stderr="nginx: configuration ok"
            )
        if args[1:] == ("-t",):
            if problem is not None:
                return CommandResult(argv=args, exit_code=1, stderr=problem)
            return CommandResult(argv=args, exit_code=0, stderr="nginx: configuration ok")
        return result
