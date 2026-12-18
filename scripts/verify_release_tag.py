#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Refuse to publish anything but a signed ``vX.Y.Z`` tag whose commit is on ``main``.

The first job of ``release.yml`` and of ``obs.yml`` runs this before anything is built. A release
is published from a tag, and what reaches every server is what that tag points at, so the tag must
be:

1. named ``vX.Y.Z`` and nothing else (not a branch, a commit, ``v4.4``, ``v4.4.0-rc1``);
2. an annotated tag, not a lightweight one (which cannot carry a signature);
3. signed with SSH by a key of the allowed signers file, which the workflow reads from ``main``,
   never from the tree of the tag it is judging;
4. on a commit that ``main`` contains, so that what is published went through the branch's rules
   (signed commits, linear history, no force push);
5. on the commit the run was started for, when the run says which (a push of the tag).

``--fetch REMOTE`` fetches the tag object itself first: a checkout by tag can leave the commit
without the tag's annotation, and then there is no signature to read.

This is a check of the workflow, which whoever can rewrite the workflow can remove: the rule that
only the maintainer may create a ``v*`` tag, and the ``pypi`` environment admitting only those
tags, are settings of the repository and are what holds when the workflow does not.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

#: What a release tag is called.
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

#: What an SSH signature looks like inside a tag object.
SSH_SIGNATURE = "-----BEGIN SSH SIGNATURE-----"


class Refused(Exception):
    """The tag is not one a release is published from."""


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, timeout=120, check=False
    )
    if check and result.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")
    return result


def verify(
    tag: str,
    *,
    signers: Path,
    main: str,
    expect_commit: str | None = None,
    fetch: str | None = None,
) -> str:
    """
    Check a release tag.

    Args:
        tag: The tag's name, as the run received it.
        signers: The allowed signers file (``ssh-keygen`` format), read from ``main``.
        main: The reference of the main branch the commit must be on (``origin/main``).
        expect_commit: The commit the run was started for, when it says.
        fetch: A remote to fetch the tag object from first.

    Returns:
        The commit the tag points at.

    Raises:
        Refused: With the reason, for the first rule it breaks.
    """
    if TAG.fullmatch(tag) is None:
        raise Refused(f"{tag!r} is not a release tag: a release is published from vX.Y.Z")
    ref = f"refs/tags/{tag}"
    if fetch is not None:
        _git("fetch", "--force", "--no-tags", fetch, f"+{ref}:{ref}")
    kind = _git("cat-file", "-t", ref, check=False)
    if kind.returncode != 0:
        raise Refused(f"{tag} is not a tag of this repository")
    if kind.stdout.strip() != "tag":
        raise Refused(f"{tag} is a lightweight tag: a release tag is annotated and signed")
    body = _git("cat-file", "tag", ref).stdout
    # A signed tag object stays valid under any name: the name it was signed with is in it.
    named = next((line[4:] for line in body.splitlines() if line.startswith("tag ")), None)
    if named != tag:
        raise Refused(f"{ref} holds a tag that was signed as {named!r}, not as {tag}")
    if SSH_SIGNATURE not in body:
        raise Refused(f"{tag} is not signed with an SSH key")
    if not signers.is_file() or not signers.read_text(encoding="utf-8").strip():
        raise Refused(f"the allowed signers file {signers} is missing or empty")
    checked = _git(
        "-c",
        "gpg.format=ssh",
        "-c",
        f"gpg.ssh.allowedSignersFile={signers.resolve()}",
        "verify-tag",
        ref,
        check=False,
    )
    if checked.returncode != 0:
        raise Refused(
            f"{tag} is not signed by an allowed signer: {(checked.stderr or checked.stdout).strip()}"
        )
    commit = _git("rev-parse", f"{ref}^{{commit}}").stdout.strip()
    if expect_commit and commit != expect_commit:
        raise Refused(f"{tag} points at {commit}, and this run was started for {expect_commit}")
    on_main = _git("merge-base", "--is-ancestor", commit, main, check=False)
    if on_main.returncode != 0:
        raise Refused(f"{tag} points at {commit}, which is not on {main}")
    return commit


def main(argv: Sequence[str] | None = None) -> int:
    """Check the tag and say why it is refused, as an annotation of the run."""
    parser = argparse.ArgumentParser(
        description="Refuse a release tag that is not signed and on main."
    )
    parser.add_argument("tag")
    parser.add_argument("--signers", type=Path, required=True)
    parser.add_argument("--main", default="origin/main")
    parser.add_argument("--expect-commit", default=None)
    parser.add_argument("--fetch", default=None, metavar="REMOTE")
    args = parser.parse_args(argv)
    try:
        commit = verify(
            args.tag,
            signers=args.signers,
            main=args.main,
            expect_commit=args.expect_commit or None,
            fetch=args.fetch,
        )
    except Refused as refused:
        print(f"::error::{refused}")
        return 1
    print(f"{args.tag} is signed by an allowed signer and points at {commit}, on {args.main}")
    # The jobs after this check out the commit, never the name again: a name can be moved.
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"commit={commit}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
