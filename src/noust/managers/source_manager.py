# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Source code manager for Noust.

This module is the door through which third-party code enters a machine where
Noust runs as root, so it is written defensively:

- **Archives are extracted member by member, never with ``extractall``.** A tar
  or zip entry can name ``../../etc/systemd/system/evil.service``, carry a
  symlink to ``/etc``, or be a device node; ``extractall`` writes all of it.
  Every member goes through :func:`extract_archive`, which resolves the target
  inside the destination, refuses links that leave it, drops setuid bits and
  caps both the member count and the number of bytes written.
- **Downloads only speak http(s).** ``file://``, ``ftp://`` and redirects that
  change scheme are refused, and TLS certificates are verified.
- **Git URLs are validated before they reach argv.** ``ext::`` and friends turn
  a URL into a command, and a URL starting with ``-`` becomes an option, so
  both are rejected and every clone passes ``--`` before the URL.
- **A credential in a source URL never reaches argv or a message.** Older
  releases stored ``https://user:token@host/...``; the userinfo is taken off
  before git sees the URL and travels in git's environment instead (see
  :func:`split_url_credentials`), and every message is redacted.
- **Processes go through the CommandRunner**, never through ``subprocess``.
- **Filesystem changes go through :mod:`noust.core.fs`**, so ``--dry-run`` is
  true for what this module writes and deletes, not only for what it executes.

The one deliberate exception is the body of an extraction. Every member is
written with ``os.open(O_EXCL | O_NOFOLLOW)`` and streamed in chunks against a
byte budget; routing that through :meth:`~noust.core.fs.FileSystem.write_text`
would mean decoding binary members into ``str``, buffering a whole file in
memory, and losing the two flags that stop a crafted archive from writing
through a symlink or overwriting a member it already wrote. So the *decision*
is routed instead: :func:`extract_archive`, :meth:`SourceManager.download_archive`
and :meth:`SourceManager.copy_local` ask the filesystem whether raw writes are
allowed at all, and a rehearsal extracts nothing and creates no destination.
"""

from __future__ import annotations

import base64
import hashlib
import os
import pwd
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any
from urllib.error import URLError
from urllib.parse import unquote, urlparse, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector

from noust.core import legacy_names, outbound
from noust.core.config import REDACTED
from noust.core.exceptions import IntegrationError, SourceError
from noust.core.fs import FileSystem, RealFileSystem, get_fs
from noust.core.github_host import configured_host
from noust.core.package_family import install_hint
from noust.core.repositories import repository_key
from noust.core.runner import CommandResult, CommandRunner
from noust.managers.base_manager import BaseManager
from noust.validators.source import (
    is_push_source,
    parse_git_url,
    parse_ssh_remote,
    ssh_equivalent,
    url_authority_problem,
    validate_source,
)
from noust.validators.ssh import (
    ensure_ssh_setup,
    is_ssh_url,
)

if TYPE_CHECKING:
    from noust.core.app_source_store import SourceOptions
    from noust.managers.source_keys import KeyUse

#: Members allowed in a single archive. A source tree is thousands of files;
#: millions of them is an inode exhaustion attack.
MAX_ARCHIVE_ENTRIES = 50_000

#: Bytes allowed out of a single archive, declared or written.
MAX_ARCHIVE_BYTES = 2 * 1024**3

#: Bytes allowed off the network for one archive.
MAX_DOWNLOAD_BYTES = 1024**3

#: A symlink target longer than this is not a path, it is a payload.
MAX_LINK_TARGET_LENGTH = 4096

DOWNLOAD_TIMEOUT = 300
GIT_TIMEOUT = 60
GIT_NETWORK_TIMEOUT = 300
GIT_CLONE_TIMEOUT = 600

#: git's exit status for a usage error, such as an option this version of git
#: does not know.
_GIT_USAGE_ERROR = 129

_COPY_CHUNK = 1 << 16

#: The only schemes that mean "fetch these bytes over the network".
ALLOWED_ARCHIVE_SCHEMES = frozenset({"http", "https"})

#: Transports git may use. ``file`` is absent on purpose: a local repository is
#: handled by :meth:`SourceManager.copy_local`, and ``file://`` in a submodule
#: is a known escalation path (CVE-2022-39253).
ALLOWED_GIT_SCHEMES = frozenset({"http", "https", "ssh", "git"})

#: git's remote-helper syntax (``ext::``, ``fd::``, ...). ``ext::sh -c ...``
#: is remote code execution spelled as a URL.
_REMOTE_HELPER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*::")

_GIT_REF_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/+-]*$")

#: A commit named by its hash: git's shortest abbreviation up to a full
#: SHA-256 id. Hex only, so it can never be read as an option or a ref name.
_COMMIT_ID_RE = re.compile(r"^[0-9a-f]{4,64}$")

#: Lengths of a full commit id (SHA-1, SHA-256): the only ids a server can be
#: asked for by name, because an abbreviation is resolved by the client.
_FULL_COMMIT_LENGTHS = (40, 64)

#: Local git configuration key naming the branch an in-place checkout follows
#: while it is detached on one commit. Written by
#: :meth:`SourceManager.checkout_commit`, read by :meth:`SourceManager.pull`,
#: so the next plain update goes back to following the branch.
FOLLOW_BRANCH_KEY = "noust.branch"

#: The key a checkout detached before 4.0 remembers its branch under. It is read when the new
#: one is absent and removed when the new one is written, so a checkout that was detached
#: across the update still goes back to its branch.
LEGACY_FOLLOW_BRANCH_KEY = legacy_names.FOLLOW_BRANCH_KEY

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

#: Applied to every git invocation. A hostile repository can smuggle an
#: ``ext::`` or ``file::`` URL through .gitmodules and have it executed during a
#: recursive clone; these two settings close that path.
_GIT_SAFE_CONFIG = ("-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=never")

#: What root's git is given in a tree another account owns. The account can
#: write the tree's ``.git/config`` and ``.git/hooks``, and git runs programs
#: named there: hooks and ``core.fsmonitor`` are switched off here, and every
#: other key that runs or redirects something is refused before git starts
#: (:func:`foreign_git_config`), because some of them (``filter.<x>.clean``)
#: cannot be named in advance to be switched off.
_GIT_FOREIGN_HARDENING = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "log.showSignature=false",
)

#: Names of keys a repository's own configuration may not set when root runs
#: git in it: each runs a program, makes git read or write outside the tree,
#: or hands root's credentials to someone else. Matched on the key's last
#: part whatever its section, so a header git and this parser read
#: differently cannot hide one.
_EXECUTABLE_GIT_KEYS = frozenset(
    {
        # core.hooksPath, core.fsmonitor and log.showSignature are not here: the
        # -c of _GIT_FOREIGN_HARDENING wins over the tree's config, and refusing
        # them blocked the update of every checkout husky had set hooksPath in.
        "sshcommand",
        "gitproxy",
        "askpass",
        "editor",
        "pager",
        "worktree",
        "worktreeconfig",
        "alternaterefscommand",
        "external",
        "textconv",
        "command",
        "driver",
        "clean",
        "smudge",
        "process",
        "helper",
        "program",
        "packobjectshook",
        "uploadpack",
        "receivepack",
        "update",
        "vcs",
        "proxy",
        "sslverify",
        "cookiefile",
        "path",
    }
)

#: Sections whose every key is refused: includes pull in a file the check
#: never saw, and a filter runs a program by definition.
_EXECUTABLE_GIT_SECTIONS = frozenset({"include", "includeif", "filter"})

#: A repository configuration larger than this is refused unread.
_MAX_GIT_CONFIG_BYTES = 1024 * 1024

_GIT_CONFIG_KEY_RE = re.compile(r"\s*([A-Za-z][A-Za-z0-9-]*)\s*(?:=|$|[;#\s])")
_GIT_CONFIG_SECTION_RE = re.compile(r"\s*\[\s*([A-Za-z0-9.-]*)")

#: What Noust passes git, never a repository, to check files out through Git LFS
#: whether or not ``git lfs install`` ever ran on this machine.
_LFS_FILTER = (
    "filter.lfs.process=git-lfs filter-process",
    "filter.lfs.smudge=git-lfs smudge -- %f",
    "filter.lfs.clean=git-lfs clean -- %f",
    "filter.lfs.required=true",
)

#: The ssh git runs. BatchMode makes ssh fail instead of asking for a
#: passphrase, a password or a host key confirmation on the terminal.
#: accept-new is the host key policy Noust already applies when it tests a
#: connection (validators/ssh.py): a first contact is recorded, a changed key
#: is still refused.
GIT_SSH_COMMAND = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30"

#: The message of every "git was refused credentials" error, whatever git said.
GIT_AUTH_FAILURE_MESSAGE = "The repository is private or the credentials were refused"

#: What git and the forges say when a repository wants credentials it did not
#: get. Matched lowercased against git's output. "Repository not found" is
#: how GitHub answers an unauthenticated request for a private repository.
_GIT_AUTH_FAILURE_MARKERS = (
    "could not read username",
    "could not read password",
    "terminal prompts disabled",
    "authentication failed",
    "invalid username or password",
    "http basic: access denied",
    "permission denied (publickey",
    "repository not found",
)

#: git commands that talk to a remote. ``checkout`` is one in a blobless
#: clone, which fetches the blobs it checks out.
_NETWORK_VERBS = frozenset({"clone", "fetch", "ls-remote", "pull", "checkout", "submodule", "lfs"})


def _own_uid() -> int:
    """
    Name the account this process runs as.

    Returns:
        The effective uid: root's 0 on a server.
    """
    return os.geteuid()


def _foreign_uids(path: Path) -> set[int]:
    """
    List the accounts other than this process's that own a checkout's git parts.

    The tree, its ``.git`` and its ``.git/config``: whoever owns any of them
    can make git run a program.

    Args:
        path: The checkout.

    Returns:
        Their uids; empty when this process owns all of them (or none exists).
    """
    owners: set[int] = set()
    for part in (path, path / ".git", path / ".git" / "config"):
        try:
            owners.add(os.lstat(part).st_uid)
        except (FileNotFoundError, NotADirectoryError):
            continue
    return owners - {_own_uid()}


def _tree_account(path: Path) -> pwd.struct_passwd | None:
    """
    Find the account read-only git runs as in a checkout.

    Args:
        path: The checkout.

    Returns:
        The account that owns it, or None when this process does.

    Raises:
        SourceError: Another account owns it that has no name, or several do;
            root does not read it in their place.
    """
    owners = _foreign_uids(path)
    if not owners:
        return None
    if len(owners) > 1:
        raise SourceError(
            f"{path} belongs to several accounts (uids {sorted(owners)}); git is not run there",
            details=f"Give the checkout one owner: chown -R <account>: {path}",
        )
    uid = owners.pop()
    try:
        return pwd.getpwuid(uid)
    except KeyError as exc:
        raise SourceError(
            f"{path} belongs to uid {uid}, which has no account; git is not run there",
            details=f"Give the checkout to the application's account: chown -R <account>: {path}",
        ) from exc


def git_tree_owner(path: Path) -> str | None:
    """
    Name the account to run git as when it only reads a checkout.

    git executes programs a repository's own configuration names
    (``core.fsmonitor`` on ``status``, ``gpg.program`` on ``log``), and an
    in-place tree belongs to the service's account, which can write that
    configuration. Read as that account, the most it can run is its own code
    as itself; read by root, it was root.

    Args:
        path: The checkout.

    Returns:
        The account name, or None when this process owns the checkout.

    Raises:
        SourceError: The checkout belongs to an unnamed account or several.
    """
    account = _tree_account(path)
    return account.pw_name if account is not None else None


def _git_config_keys(text: str) -> tuple[set[str], set[str]] | None:
    """
    List the key names and sections a git configuration file sets.

    Deliberately over-inclusive: every physical line is read as one that may
    start a key, so a continued value can only add a name, never hide one.

    Args:
        text: The file's contents.

    Returns:
        Lowercased key names (the part after the last dot) and section names,
        or None when a section header cannot be read, which git would refuse
        too.
    """
    keys: set[str] = set()
    sections: set[str] = set()
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        while line.startswith("["):
            end = _header_end(line)
            if end < 0:
                return None
            header = _GIT_CONFIG_SECTION_RE.match(line)
            name = header.group(1) if header else ""
            sections.add(name.split(".", 1)[0].lower())
            line = line[end + 1 :].strip()
        key = _GIT_CONFIG_KEY_RE.match(line)
        if key:
            keys.add(key.group(1).lower())
    return keys, sections


def _header_end(line: str) -> int:
    """
    Find the ``]`` that closes the section header a line starts with.

    Args:
        line: A line starting with ``[``.

    Returns:
        Its index, or -1 when the header is not closed.
    """
    quoted = False
    index = 1
    while index < len(line):
        char = line[index]
        if quoted and char == "\\":
            index += 2
            continue
        if char == '"':
            quoted = not quoted
        elif char == "]" and not quoted:
            return index
        index += 1
    return -1


def foreign_git_config(path: Path) -> list[str]:
    """
    Say what in a checkout's own git configuration root must not run git with.

    Root runs git in a tree another account owns when it must use root's own
    credentials (a fetch, the reset of an update). The account can write that
    tree's configuration; any key that runs a program, includes another file
    or points git outside the tree is refused, because hooks and
    ``core.fsmonitor`` can be switched off on the command line but a filter
    driver cannot be named in advance to be.

    Args:
        path: The checkout.

    Returns:
        A description of each offending entry; empty when root may run git.
    """
    gitdir = path / ".git"
    if gitdir.is_symlink() or (gitdir.exists() and not gitdir.is_dir()):
        return [f"{gitdir} points to a repository elsewhere"]
    if (gitdir / "commondir").exists():
        return [f"{gitdir}/commondir shares another repository's configuration"]
    found: list[str] = []
    for name in ("config", "config.worktree"):
        try:
            descriptor = os.open(gitdir / name, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        except OSError as exc:
            found.append(f"{gitdir / name} cannot be read safely ({exc.strerror})")
            continue
        with os.fdopen(descriptor, "rb") as handle:
            data = handle.read(_MAX_GIT_CONFIG_BYTES + 1)
        if len(data) > _MAX_GIT_CONFIG_BYTES:
            found.append(f"{gitdir / name} is larger than {_MAX_GIT_CONFIG_BYTES} bytes")
            continue
        parsed = _git_config_keys(data.decode("utf-8", errors="replace"))
        if parsed is None:
            found.append(f"{gitdir / name} has a section header git cannot read")
            continue
        keys, sections = parsed
        found.extend(
            f"[{section}] in {name}" for section in sorted(sections & _EXECUTABLE_GIT_SECTIONS)
        )
        found.extend(f"'{key}' in {name}" for key in sorted(keys & _EXECUTABLE_GIT_KEYS))
    return found


def git_environment() -> dict[str, str]:
    """
    Build the environment every git Noust runs is given.

    Nobody is at the keyboard when Noust runs git: the console, a webhook and a
    deploy job all run it on the operator's behalf, and a credential prompt
    blocks until the clone timeout instead of failing. Each variable here
    closes one way git or ssh can ask a person for something:

    - ``GIT_TERMINAL_PROMPT=0``: git-remote-https does not read the terminal.
    - ``GIT_ASKPASS``: a program that answers nothing and fails, so git gives
      up instead of falling back to the terminal. Credential helpers still run
      first, so a token stored with ``credential.helper`` keeps working.
    - ``SSH_ASKPASS_REQUIRE=never``: ssh never starts a graphical prompt.
    - ``GIT_SSH_COMMAND``: ssh in batch mode (see :data:`GIT_SSH_COMMAND`),
      unless the operator exported one of their own, which is their choice.
    - ``LC_ALL=C.UTF-8``: git's messages in English, so a refused credential
      can be recognised whatever the server's locale is.

    Returns:
        Variables to merge over the current environment.
    """
    refuse = shutil.which("false") or "/bin/false"
    env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": refuse,
        "SSH_ASKPASS": refuse,
        "SSH_ASKPASS_REQUIRE": "never",
        "GCM_INTERACTIVE": "never",
        "LC_ALL": "C.UTF-8",
        # gettext reads LANGUAGE before LC_ALL; empty means "not set".
        "LANGUAGE": "",
    }
    if not os.environ.get("GIT_SSH_COMMAND"):
        env["GIT_SSH_COMMAND"] = GIT_SSH_COMMAND
    return env


#: Userinfo of an http(s) URL, password or not: ``https://token@host`` carries
#: a credential as surely as ``https://user:token@host``. ssh and scp-like URLs
#: are not matched, because their user (``git@``) names an account, not a secret.
_HTTP_USERINFO = re.compile(r"(?P<prefix>\bhttps?://)[^@\s/?#'\"]+@", re.IGNORECASE)


def redact_git_text(text: str) -> str:
    """
    Take every credential out of a URL inside a message, a log line or git output.

    Args:
        text: Anything that may name a repository URL.

    Returns:
        The text with the password of every connection string, and the whole
        userinfo of every http(s) URL, replaced by ``***``.
    """
    if not text or "@" not in text:
        return text
    # Imported here: noust.deployers imports this module, so a module-level
    # import of one of its helpers would be circular.
    from noust.deployers.helpers.env_manager import redact_url_credentials

    redacted = redact_url_credentials(text)
    return _HTTP_USERINFO.sub(lambda match: f"{match.group('prefix')}{REDACTED}@", redacted)


def _inherited_config_count() -> int:
    """
    Count the configuration entries the operator already passes to git by environment.

    Returns:
        The value of ``GIT_CONFIG_COUNT`` in Noust's own environment, or 0.
    """
    try:
        return max(int(os.environ.get("GIT_CONFIG_COUNT", "0") or 0), 0)
    except ValueError:
        return 0


def split_url_credentials(url: str) -> tuple[str, dict[str, str]]:
    """
    Separate the credential of an http(s) URL from the URL git is given.

    Older releases stored sources such as ``https://user:token@host/repo``
    and passed them to git as they were, which put the token in the argv of
    ``git clone``, ``git ls-remote`` and ``git remote set-url`` (every local
    user reads those in ``ps``) and in ``.git/config``. The credential now
    travels as git configuration in the environment::

        GIT_CONFIG_COUNT=1
        GIT_CONFIG_KEY_0=http.https://host/.extraHeader
        GIT_CONFIG_VALUE_0=Authorization: Basic base64(user:password)

    That rather than a ``GIT_ASKPASS`` helper: a helper is a program on disk
    that git runs as root and that has to be written, made executable and
    cleaned up, while this is two variables only root can read in
    ``/proc/<pid>/environ``. ``GIT_CONFIG_COUNT`` needs git 2.31; every
    supported distribution ships 2.34 or later (Ubuntu 22.04). The header is
    scoped to the scheme, host and port the credential was stored for, so a
    submodule or a redirect to another host never receives it (curl drops a
    custom ``Authorization`` header when a redirect changes host), and it is
    sent on the first request, so no prompt is ever needed.

    Args:
        url: A repository URL, optionally with ``#branch``.

    Returns:
        The URL without userinfo, and the variables to add to git's
        environment; the URL unchanged and no variables when it carries no
        http(s) credential.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or "@" not in parts.netloc:
        return url, {}
    userinfo, _, host = parts.netloc.rpartition("@")
    user, _, password = userinfo.partition(":")
    bare = urlunsplit(parts._replace(netloc=host))
    token = base64.b64encode(f"{unquote(user)}:{unquote(password)}".encode()).decode("ascii")
    index = _inherited_config_count()
    return bare, {
        "GIT_CONFIG_COUNT": str(index + 1),
        f"GIT_CONFIG_KEY_{index}": f"http.{scheme}://{host}/.extraHeader",
        f"GIT_CONFIG_VALUE_{index}": f"Authorization: Basic {token}",
    }


def _validate_source_keeping_credentials(source: str) -> tuple[str, str]:
    """
    Classify a source, and refuse one from an origin this server does not allow.

    Every fetch classifies its source here first, so this is where the
    allowed origins (``security.allowed_sources``, :mod:`noust.core.ens.origins`)
    are enforced: a deploy, an update, a preview and a webhook all meet it.

    Args:
        source: Source as given or stored.

    Returns:
        ``(source_type, normalized)``; see :func:`_classify_source`.

    Raises:
        SourceError: If the source is invalid, or from an origin not allowed.
    """
    from noust.core.ens.origins import check_origin, origin_kind

    source_type, normalized = _classify_source(source)
    # Code that arrives with git push, an archive somebody uploaded and the folder a recipe was
    # rendered into are kinds of their own for the allowed origins: whoever holds a pusher's key or
    # the console decides what is deployed, which a list of hosts says nothing about.
    check_origin(normalized, kind=origin_kind(source_type, normalized))
    return source_type, normalized


def _classify_source(source: str) -> tuple[str, str]:
    """
    Classify a source, judging a URL by what it is without its credential.

    :func:`~noust.validators.source.validate_source` cannot tell the host of
    ``https://user:token@host/owner/repo.git``, so a source stored that way by
    an older release was refused before any git ran. The URL is judged
    without its userinfo, and handed on with it: every git call splits the
    credential off again at the last moment (:func:`split_url_credentials`),
    so it only ever travels in git's environment.

    Args:
        source: Source as stored or given.

    Returns:
        ``(source_type, normalized)`` as ``validate_source`` returns them; a
        git source that carried a credential keeps it in ``normalized``.

    Raises:
        SourceError: If the source is invalid.
    """
    stripped = (source or "").strip()
    bare, auth = split_url_credentials(stripped)
    if not auth:
        return validate_source(source)
    try:
        source_type, _ = validate_source(bare)
    except SourceError as exc:
        raise SourceError(redact_git_text(exc.message), details=exc.details) from None
    if source_type != "git":
        return validate_source(source)
    # validate_source returns an http(s) git URL exactly as given, stripped.
    return source_type, stripped


#: What ssh says when the host key it was shown is not the one pinned for the
#: host, or cannot be checked: a changed key is never accepted silently.
_HOST_KEY_MARKERS = (
    "remote host identification has changed",
    "host key verification failed",
)

#: The ssh-based git commands a deploy key signs in for. ``submodule`` is not
#: one: a submodule is another repository, and the key of this one is not its own.
_DEPLOY_KEY_VERBS = frozenset({"clone", "fetch", "ls-remote", "pull", "checkout"})


def is_host_key_failure(output: str) -> bool:
    """
    Tell whether ssh refused because a pinned host key did not match.

    Args:
        output: git's stderr, or stderr and stdout together.

    Returns:
        True when ssh says the host's key changed or could not be verified.
    """
    lowered = output.lower()
    return any(marker in lowered for marker in _HOST_KEY_MARKERS)


def host_key_error(url: str | None, result: CommandResult) -> SourceError:
    """
    Build the error for ssh refusing a host whose key is not the one pinned.

    Args:
        url: The repository URL, or None when it is not known.
        result: The failed git command.

    Returns:
        The error to raise, carrying ssh's own output verbatim.
    """
    key = repository_key(url) if url else None
    host = key[0] if key else "the host"
    remote = parse_ssh_remote(url) if url else None
    if remote is not None and remote.port not in (None, 22):
        # known_hosts pins a host on another port as [host]:port.
        host = f"[{remote.host}]:{remote.port}"
    return SourceError(
        f"The host key of {host} is not the one Noust pinned",
        details=(
            "Noust records a host's key the first time it connects and refuses a different one "
            "afterwards, so a machine answering in the host's place is not trusted. If the code "
            "host really changed its key, compare the fingerprint ssh printed with the ones it "
            f"publishes, then forget the old one with: noust app deploy-key forget-host {host}. "
            f"(For the server-wide key, 'ssh-keygen -R {host}' does it in root's known_hosts.)"
        ),
        output=redact_git_text(result.stderr or result.stdout),
    )


def is_git_auth_failure(output: str) -> bool:
    """
    Tell whether git failed because the repository wanted credentials.

    Args:
        output: git's stderr, or stderr and stdout together.

    Returns:
        True when git's output names a missing or refused credential.
    """
    lowered = output.lower()
    return any(marker in lowered for marker in _GIT_AUTH_FAILURE_MARKERS)


def git_auth_fix(url: str | None) -> str:
    """
    Say how to give this server access to a repository that refused it.

    Args:
        url: The repository URL, or None when it is not known.

    Returns:
        The fix, in one paragraph.
    """
    if url and is_ssh_url(url):
        return (
            "Add this server's public key as a deploy key of the repository: "
            "`noust setup ssh --show` prints it (`noust setup ssh --generate` creates it "
            "if there is none), then retry. Or give the application a key of its own, "
            "which reaches this repository and no other: `noust app deploy-key generate "
            "<domain>`. If the repository does not exist, check the URL."
        )
    ssh_url = ssh_equivalent(url) or "git@<host>:<owner>/<repo>.git"
    github_app = (
        "Or install this server's GitHub App on the repository's account "
        "(console: Integrations, GitHub), which clones it with a token of its own. "
        if url and url.strip().lower().startswith(f"https://{configured_host()}/")
        else ""
    )
    return (
        f"Deploy from the SSH URL instead ({ssh_url}) after adding this server's key "
        "as a deploy key of the repository: `noust setup ssh --show` prints it "
        "(`noust setup ssh --generate` creates it if there is none), or `noust app deploy-key "
        "generate <domain>` for a key of the application's own. Or keep the https URL "
        "and store an access token for the host with a git credential helper "
        "(`git config --global credential.helper store`, then a line "
        "https://<user>:<token>@<host> in /root/.git-credentials, mode 0600). "
        f"{github_app}"
        "If the repository is public, check the URL: a missing repository is refused "
        "the same way."
    )


def git_auth_error(url: str | None, result: CommandResult) -> SourceError:
    """
    Build the error for a git command that was refused credentials.

    Args:
        url: The repository URL, or None when it is not known.
        result: The failed git command.

    Returns:
        The error to raise, carrying git's own output verbatim.
    """
    bare = split_url_credentials(url)[0] if url else None
    from noust.integrations.github.leases import expired_error

    return expired_error(bare, result) or SourceError(
        GIT_AUTH_FAILURE_MESSAGE,
        details=git_auth_fix(bare),
        output=redact_git_text(result.stderr or result.stdout),
    )


#: CPython's own hardened tar filter (PEP 706), present from 3.12. Used as an
#: extra gate where available; the checks below do not depend on it, because
#: the project supports 3.10 and 3.11 where it does not exist.
_DATA_FILTER = getattr(tarfile, "data_filter", None)
_FILTER_ERRORS: tuple[type[BaseException], ...] = (
    (tarfile.FilterError,) if hasattr(tarfile, "FilterError") else ()
)

_ARCHIVE_SUFFIXES: tuple[tuple[str, str], ...] = (
    (".tar.gz", "tar.gz"),
    (".tgz", "tar.gz"),
    (".tar.bz2", "tar.bz2"),
    (".tbz2", "tar.bz2"),
    (".tar.xz", "tar.xz"),
    (".txz", "tar.xz"),
    (".tar", "tar"),
    (".zip", "zip"),
)

_TAR_MODES: dict[str, str] = {
    "tar.gz": "r:gz",
    "tar.bz2": "r:bz2",
    "tar.xz": "r:xz",
    "tar": "r:",
}


# Source URL validation ----------------------------------------------------


def validate_archive_url(url: str) -> str:
    """
    Check that a URL is safe to download an archive from.

    Args:
        url: Candidate archive URL.

    Returns:
        The URL, stripped of surrounding whitespace.

    Raises:
        SourceError: If the URL is empty, uses a scheme other than http(s), has
            no host, or contains characters that could split a header or a
            command line.
    """
    candidate = (url or "").strip()
    if not candidate:
        raise SourceError(
            "Archive URL is empty",
            details="Provide an http:// or https:// URL pointing at the archive",
        )
    if any(char in candidate for char in "\x00\r\n"):
        raise SourceError(
            "Archive URL contains control characters",
            details="Remove line breaks and NUL bytes from the source URL",
        )

    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_ARCHIVE_SCHEMES:
        raise SourceError(
            f"Unsupported URL scheme for an archive: '{parsed.scheme or 'none'}'",
            details="Only http:// and https:// are downloaded; file://, ftp:// and git "
            "remote helpers such as ext:: are refused",
        )
    if not parsed.hostname:
        raise SourceError(
            f"Archive URL has no host: '{candidate}'",
            details="Use a full URL such as https://example.com/app.tar.gz",
        )
    return candidate


#: Hex digest length for each algorithm an archive checksum is verified with.
_DIGEST_LENGTHS: dict[str, int] = {"sha1": 40, "sha256": 64, "sha512": 128}

#: A checksum file's own extension names the algorithm it was produced with
#: (WordPress publishes ``latest.tar.gz.sha1``; most others ``.sha256``).
_CHECKSUM_URL_ALGORITHMS: dict[str, str] = {
    ".sha1": "sha1",
    ".sha256": "sha256",
    ".sha512": "sha512",
}

_HEX_DIGEST_RE = re.compile(r"^[0-9a-fA-F]+$")

#: What every rejected or malformed checksum fragment is told is accepted.
_CHECKSUM_FRAGMENT_HELP = (
    "Accepted forms: '#sha256=<64 hex digest>' or "
    "'#checksum=<https URL ending in .sha1, .sha256 or .sha512>'"
)


@dataclass(frozen=True)
class ArchiveChecksum:
    """
    An archive's expected checksum, as carried in its source URL's fragment.

    Either `digest` is already known (``#sha256=...``) or `url` names where to
    fetch it from (``#checksum=...``); never both, never neither.

    Attributes:
        algorithm: Digest algorithm to verify the download with: ``sha1``,
            ``sha256`` or ``sha512``.
        digest: The expected digest, lowercase hex, when pinned directly in
            the fragment.
        url: The https URL to fetch the digest from, when it is not pinned.
    """

    algorithm: str
    digest: str | None
    url: str | None


def split_archive_checksum(url: str) -> tuple[str, ArchiveChecksum | None]:
    """
    Split an archive URL from the checksum expectation its fragment carries.

    An archive source is one string stored in the app row, so the checksum
    that verifies every future download travels with it, in the URL fragment
    (never sent to the server):

    - ``#sha256=<64 hex digest>``: the digest is pinned right there.
    - ``#checksum=<https URL>``: the digest is fetched from that URL at
      download time. The URL must be https and end in ``.sha1``, ``.sha256``
      or ``.sha512``, which names the algorithm.

    A URL with no fragment verifies nothing, exactly as before this existed.

    Args:
        url: Archive URL, with or without a checksum fragment.

    Returns:
        The URL with the fragment removed, and the parsed expectation, or
        None when the URL carried no fragment.

    Raises:
        SourceError: If a fragment is present but is not one of the two forms
            above: an unknown key, an empty value, a malformed digest, or a
            checksum URL that is not https or does not name an algorithm.
    """
    bare, sep, fragment = url.partition("#")
    if not sep:
        return url, None
    if not fragment:
        raise SourceError(
            f"Empty checksum fragment in archive URL: {redact_git_text(bare)}",
            details=_CHECKSUM_FRAGMENT_HELP,
        )

    key, eq, value = fragment.partition("=")
    if not eq or not value:
        raise SourceError(
            f"Malformed checksum fragment in archive URL: {redact_git_text(bare)}",
            details=_CHECKSUM_FRAGMENT_HELP,
        )

    if key == "sha256":
        digest = value.lower()
        if len(digest) != _DIGEST_LENGTHS["sha256"] or not _HEX_DIGEST_RE.fullmatch(digest):
            raise SourceError(
                f"Invalid sha256 checksum in archive URL: {redact_git_text(bare)}",
                details=f"A sha256 fragment must be exactly "
                f"{_DIGEST_LENGTHS['sha256']} hexadecimal characters",
            )
        return bare, ArchiveChecksum(algorithm="sha256", digest=digest, url=None)

    if key == "checksum":
        checksum_url = value
        algorithm = next(
            (
                name
                for suffix, name in _CHECKSUM_URL_ALGORITHMS.items()
                if checksum_url.lower().endswith(suffix)
            ),
            None,
        )
        if algorithm is None:
            raise SourceError(
                f"Cannot infer checksum algorithm: {redact_git_text(checksum_url)}",
                details="The checksum URL must end in .sha1, .sha256 or .sha512",
            )
        if urlparse(checksum_url).scheme.lower() != "https":
            raise SourceError(
                f"Checksum URL must be https: {redact_git_text(checksum_url)}",
                details="A checksum fetched over plain http proves nothing about "
                "the archive fetched over https",
            )
        return bare, ArchiveChecksum(algorithm=algorithm, digest=None, url=checksum_url)

    raise SourceError(
        f"Unknown checksum fragment '{key}' in archive URL: {redact_git_text(bare)}",
        details=_CHECKSUM_FRAGMENT_HELP,
    )


def validate_git_remote_url(url: str) -> str:
    """
    Check that a URL is safe to hand to ``git clone`` or ``git remote set-url``.

    Args:
        url: Candidate repository URL.

    Returns:
        The URL, stripped of surrounding whitespace.

    Raises:
        SourceError: If the URL is empty, starts with a dash, uses git's
            remote-helper syntax, or uses a transport other than
            https/http/ssh/git.
    """
    candidate = (url or "").strip()
    if not candidate:
        raise SourceError(
            "Git URL is empty",
            details="Provide a repository URL such as https://github.com/user/repo.git",
        )
    if is_push_source(candidate):
        raise SourceError(
            f"{candidate} is a repository on this server, not a URL git can clone",
            details="Only the application it belongs to fills its repository cache from it "
            "(noust push enable DOMAIN), and only on the release layout.",
        )
    if any(char in candidate for char in "\x00\r\n"):
        raise SourceError(
            "Git URL contains control characters",
            details="Remove line breaks and NUL bytes from the repository URL",
        )
    if candidate.startswith("-"):
        raise SourceError(
            f"Git URL must not start with '-': '{candidate}'",
            details="git would parse it as an option (for example --upload-pack), "
            "not as a repository",
        )
    if _REMOTE_HELPER_RE.match(candidate):
        raise SourceError(
            f"Git remote helpers are not allowed: '{candidate}'",
            details="URLs such as ext::<command> make git execute a command; "
            "use an https:// or ssh:// repository URL",
        )

    if "://" in candidate:
        problem = url_authority_problem(candidate)
        if problem is not None:
            raise SourceError(
                f"Not a usable Git URL: '{redact_git_text(candidate)}'", details=problem
            )
        scheme = urlparse(candidate).scheme.lower()
        if scheme not in ALLOWED_GIT_SCHEMES:
            raise SourceError(
                f"Unsupported git transport: '{scheme}'",
                details="Allowed transports are https, http, ssh and git. "
                "Local repositories are deployed by path, not by file:// URL",
            )
        if not urlparse(candidate).hostname:
            raise SourceError(
                f"Git URL has no host: '{candidate}'",
                details="Use a full URL such as https://github.com/user/repo.git",
            )
        if scheme == "ssh" and parse_ssh_remote(candidate) is None:
            raise SourceError(
                f"Not a usable ssh URL: '{candidate}'",
                details="Use ssh://[user@]host[:port]/owner/repo.git: a user and a host that "
                "start with a letter or a digit, a port from 1 to 65535 and a repository path.",
            )
        return candidate

    if parse_ssh_remote(candidate) is not None:
        return candidate

    raise SourceError(
        f"Unrecognised git URL: '{candidate}'",
        details="Use https://host/owner/repo.git, ssh://git@host/owner/repo.git "
        "or git@host:owner/repo.git",
    )


def validate_git_ref(ref: str) -> str:
    """
    Check that a branch or tag name is safe to place in a command line.

    Args:
        ref: Candidate branch or tag name.

    Returns:
        The reference, stripped of surrounding whitespace.

    Raises:
        SourceError: If the reference is empty, starts with a dash, contains
            ``..``, or contains characters git does not accept in a ref.
    """
    candidate = (ref or "").strip()
    if not candidate:
        raise SourceError(
            "Branch name is empty",
            details="Omit the branch to use the repository default",
        )
    if candidate.startswith("-"):
        raise SourceError(
            f"Branch name must not start with '-': '{candidate}'",
            details="git would parse it as an option instead of a branch",
        )
    if ".." in candidate or not _GIT_REF_RE.fullmatch(candidate):
        raise SourceError(
            f"Invalid branch name: '{candidate}'",
            details="Use letters, digits and any of . _ / + -",
        )
    return candidate


def validate_tag_name(tag: str) -> str:
    """
    Check that a tag name is safe to place in a command line.

    The rules of a branch name, with the words of a tag.

    Args:
        tag: Candidate tag name.

    Returns:
        The tag, stripped of surrounding whitespace.

    Raises:
        SourceError: If the name is empty, starts with a dash, contains ``..``
            or characters git does not accept in a ref.
    """
    try:
        return validate_git_ref(tag)
    except SourceError as exc:
        raise SourceError(
            f"Not a tag name: '{tag}'",
            details="Use the tag as git lists it, such as v1.2.3: letters, digits and "
            "any of . _ / + -, not starting with '-'.",
        ) from exc


def validate_commit_id(commit: str) -> str:
    """
    Check that a commit id is a hash git can resolve and argv can carry.

    Args:
        commit: Full or abbreviated commit hash.

    Returns:
        The id, lowercased and stripped.

    Raises:
        SourceError: If it is not 4 to 64 hexadecimal characters.
    """
    candidate = (commit or "").strip().lower()
    if not _COMMIT_ID_RE.fullmatch(candidate):
        raise SourceError(
            f"Not a commit id: {commit!r}",
            details="Name the commit by its hash, full or abbreviated to at least 4 "
            "characters, as git log shows it.",
        )
    return candidate


@dataclass(frozen=True)
class RemoteHead:
    """
    The commit a branch points at on the remote, as ``git ls-remote`` says.

    Attributes:
        branch: The branch asked about, or the remote's default branch.
        commit: Its full commit id.
    """

    branch: str
    commit: str


# Download -----------------------------------------------------------------


def _require_public_host(url: str) -> None:
    """
    Refuse to fetch from a host inside this machine's own networks.

    A source archive is a URL a person with the right to create applications
    typed, fetched by this process as root: without a look it is a way to read
    the cloud metadata service or the console on loopback, and a public name
    that redirects there. The look is :mod:`noust.core.outbound`'s, the one
    every outbound feature shares. An internal artifact server is a decision:
    ``security.allow_private_hosts``.

    Args:
        url: The URL about to be requested, or the target of a redirect.

    Raises:
        SourceError: When the host resolves into a refused network and is not
            named in the setting.
    """
    host = urlparse(url).hostname
    if not host:
        return
    try:
        outbound.require_public_host(host, allowed=outbound.trusted_hosts(), unresolved_ok=True)
    except outbound.DestinationRefused as exc:
        raise _download_refused(host, exc) from exc


def _download_refused(host: str, exc: outbound.DestinationRefused) -> SourceError:
    """
    Args:
        host: The host of a download.
        exc: Why it is refused.

    Returns:
        The error that says so and how to allow it.
    """
    return SourceError(
        f"Refusing to download from {host!r}: {exc}",
        details=(
            "A source archive is fetched by this server as root, so it may not come from "
            "this machine's own network unless you say so: "
            f"noust config set security.allow_private_hosts {host} --list"
        ),
    )


def _judged_download_host(host: str) -> tuple[str, ...]:
    """
    Resolve the host of a download and refuse one inside this machine's own networks.

    Args:
        host: The host.

    Returns:
        The addresses the connection goes to.

    Raises:
        SourceError: As :func:`_require_public_host`.
        OSError: The name does not resolve, which a download reports as any
            other failure to connect.
    """
    try:
        return outbound.judged_addresses(host, allowed=outbound.trusted_hosts())
    except outbound.DestinationRefused as exc:
        if exc.reason != "internal":
            raise OSError(str(exc)) from exc
        raise _download_refused(host, exc) from exc


class _SafeRedirectHandler(HTTPRedirectHandler):
    """
    Follows redirects only while they stay on http(s), and never downgrades.

    An archive download and the checksum fetched to verify it
    (:func:`_fetch_checksum_digest`) both go through this handler. A
    checksum's URL is required to be https (:func:`split_archive_checksum`,
    :func:`_fetch_checksum_digest`) precisely so a network attacker cannot
    substitute the digest that decides whether a tampered archive is
    accepted; a handler that itself followed an https request to an http
    response would let the same attacker do exactly that with a redirect
    instead of a substituted response body. So once a request in the chain
    was https, every following hop must be too.
    """

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Any:
        """
        Build the request for a redirect, refusing a change of scheme.

        Args:
            req: The request that received the redirect response.
            fp: The response body of the redirect.
            code: HTTP status code.
            msg: HTTP status message.
            headers: Response headers.
            newurl: The location being redirected to.

        Returns:
            The follow-up request, or None when urllib decides not to redirect.

        Raises:
            SourceError: If the redirect leaves http(s), or downgrades a
                request that was https to plain http.
        """
        scheme = urlparse(newurl).scheme.lower()
        if scheme not in ALLOWED_ARCHIVE_SCHEMES:
            raise SourceError(
                f"Refusing redirect to a '{scheme or 'schemeless'}' URL",
                details="A download may only be redirected to http:// or https://",
            )
        if str(getattr(req, "type", "")).lower() == "https" and scheme != "https":
            raise SourceError(
                "Refusing redirect from https to http",
                details=(
                    "A download or checksum fetched over https must not be downgraded "
                    "to http by a redirect: that defeats the point of requiring https "
                    "in the first place."
                ),
            )
        # A public name that answers with a redirect to the metadata service or
        # to a private address is the classic way past a check made only once.
        _require_public_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener() -> OpenerDirector:
    """
    Build a URL opener that can only speak http and https.

    The default opener knows about ``file://`` and ``ftp://``; this one does not,
    and it connects to the addresses the host was judged by
    (:func:`noust.core.outbound.judged_opener`).

    Returns:
        The configured opener.
    """
    return outbound.judged_opener(_judged_download_host, _SafeRedirectHandler())


def _open_url(url: str, timeout: int = DOWNLOAD_TIMEOUT) -> IO[bytes]:
    """
    Open a validated http(s) URL for reading.

    Args:
        url: URL already accepted by :func:`validate_archive_url`.
        timeout: Socket timeout in seconds.

    Returns:
        The response, ready to be read in chunks.

    Raises:
        SourceError: If the opener cannot handle the URL, or the host is inside
            this machine's own networks (see :func:`_require_public_host`).
    """
    _require_public_host(url)
    response: IO[bytes] | None = _build_opener().open(url, timeout=timeout)
    if response is None:
        raise SourceError(
            f"No handler could open the URL: {redact_git_text(url)}",
            details="Only http:// and https:// downloads are supported",
        )
    return response


def _download_to_file(
    url: str,
    destination: Path,
    *,
    timeout: int = DOWNLOAD_TIMEOUT,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> None:
    """
    Download a URL to a local file, refusing oversized responses.

    Args:
        url: Archive URL.
        destination: File to write. Created with owner-only permissions.
        timeout: Socket timeout in seconds.
        max_bytes: Hard cap on the number of bytes written.

    Raises:
        SourceError: If the URL is not downloadable, the transfer fails, or the
            response exceeds the cap.
    """
    validate_archive_url(url)

    try:
        response = _open_url(url, timeout)
    except URLError as exc:
        raise SourceError(
            f"Download failed: {redact_git_text(url)}", details=str(exc.reason)
        ) from exc
    except OSError as exc:
        raise SourceError(f"Download failed: {redact_git_text(url)}", details=str(exc)) from exc

    written = 0
    completed = False
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with response, os.fdopen(fd, "wb") as sink:
            while True:
                try:
                    chunk = response.read(_COPY_CHUNK)
                except (URLError, OSError) as exc:
                    raise SourceError(
                        f"Download failed: {redact_git_text(url)}", details=str(exc)
                    ) from exc
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise SourceError(
                        f"Download exceeds {max_bytes} bytes: {redact_git_text(url)}",
                        details="Refusing to fill the disk from a remote archive",
                    )
                sink.write(chunk)
        completed = True
    finally:
        # A partial download must not be mistaken for a usable archive.
        if not completed:
            destination.unlink(missing_ok=True)


#: A checksum file is a hex digest and, sometimes, a file name: never a
#: reason to hold a connection open or read more than a few dozen bytes.
_CHECKSUM_MAX_BYTES = 64 * 1024
_CHECKSUM_TIMEOUT = 10


def _hash_file(path: Path, algorithm: str) -> str:
    """
    Hash a file's contents in chunks.

    Args:
        path: File to hash.
        algorithm: A name :func:`hashlib.new` accepts (``sha1``, ``sha256`` or
            ``sha512`` here).

    Returns:
        The digest, lowercase hex.
    """
    digest = hashlib.new(algorithm)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_COPY_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch_checksum_digest(checksum_url: str, algorithm: str) -> str:
    """
    Download a checksum file and read the digest its first token names.

    Accepts both a bare digest (as WordPress publishes ``latest.tar.gz.sha1``)
    and ``sha256sum`` output (``<hex>  filename``): either way, the digest is
    the first whitespace-separated token.

    Args:
        checksum_url: https URL of the checksum file. Already scheme-checked
            by :func:`split_archive_checksum`; re-checked here at the point of
            use.
        algorithm: Algorithm the digest is expected to be for, which fixes
            the hex length it must have.

    Returns:
        The digest, lowercase hex.

    Raises:
        SourceError: If the URL is not https, cannot be fetched, exceeds the
            size cap, or its first token is not a valid digest for the
            algorithm.
    """
    safe_checksum_url = validate_archive_url(checksum_url)
    if urlparse(safe_checksum_url).scheme.lower() != "https":
        raise SourceError(
            f"Checksum URL must be https: {redact_git_text(safe_checksum_url)}",
            details="A checksum fetched over plain http proves nothing about "
            "the archive fetched over https",
        )

    try:
        response = _open_url(safe_checksum_url, _CHECKSUM_TIMEOUT)
    except URLError as exc:
        raise SourceError(
            f"Cannot fetch checksum: {redact_git_text(safe_checksum_url)}",
            details=str(exc.reason),
        ) from exc
    except OSError as exc:
        raise SourceError(
            f"Cannot fetch checksum: {redact_git_text(safe_checksum_url)}", details=str(exc)
        ) from exc

    with response:
        body = response.read(_CHECKSUM_MAX_BYTES + 1)
    if len(body) > _CHECKSUM_MAX_BYTES:
        raise SourceError(
            f"Checksum file exceeds {_CHECKSUM_MAX_BYTES} bytes: "
            f"{redact_git_text(safe_checksum_url)}",
            details="A checksum file is a hex digest and a file name, not this large",
        )

    tokens = body.split()
    token = tokens[0] if tokens else b""
    try:
        digest = token.decode("ascii").lower()
    except UnicodeDecodeError as exc:
        raise SourceError(
            f"Invalid {algorithm} checksum content: {redact_git_text(safe_checksum_url)}",
            details="Expected a hex digest as the first token of the file",
        ) from exc

    expected_length = _DIGEST_LENGTHS[algorithm]
    if len(digest) != expected_length or not _HEX_DIGEST_RE.fullmatch(digest):
        raise SourceError(
            f"Invalid {algorithm} checksum content: {redact_git_text(safe_checksum_url)}",
            details=f"Expected a {expected_length}-character hex digest as the first "
            "token of the file",
        )
    return digest


# Archive extraction -------------------------------------------------------


@dataclass
class _ExtractionBudget:
    """
    Running totals that keep an archive from exhausting the machine.

    Attributes:
        max_entries: Members allowed in the archive.
        max_total_bytes: Bytes allowed out of the archive.
        entries: Members seen so far.
        declared_bytes: Bytes the archive headers claim so far.
        written_bytes: Bytes actually written to disk so far.
    """

    max_entries: int
    max_total_bytes: int
    entries: int = 0
    declared_bytes: int = 0
    written_bytes: int = 0

    def count_entry(self) -> None:
        """
        Account for one more member.

        Raises:
            SourceError: When the member budget is exhausted.
        """
        self.entries += 1
        if self.entries > self.max_entries:
            raise SourceError(
                f"Archive contains more than {self.max_entries} entries",
                details="Refusing to extract what looks like a decompression bomb",
            )

    def count_declared(self, size: int, name: str) -> None:
        """
        Account for the size a member header claims, before reading it.

        Args:
            size: Declared uncompressed size.
            name: Member name, for the error message.

        Raises:
            SourceError: When the declared total exceeds the budget.
        """
        if size < 0:
            raise SourceError(
                f"Archive entry '{name}' declares a negative size",
                details="The archive is malformed or crafted",
            )
        self.declared_bytes += size
        self._check(self.declared_bytes, name)

    def count_written(self, size: int, name: str) -> None:
        """
        Account for bytes actually written, in case a header lied.

        Args:
            size: Bytes just written.
            name: Member name, for the error message.

        Raises:
            SourceError: When the written total exceeds the budget.
        """
        self.written_bytes += size
        self._check(self.written_bytes, name)

    def _check(self, total: int, name: str) -> None:
        """
        Fail when a running total leaves the budget.

        Args:
            total: The total to compare.
            name: Member name, for the error message.

        Raises:
            SourceError: When the total exceeds the budget.
        """
        if total > self.max_total_bytes:
            raise SourceError(
                f"Archive expands past {self.max_total_bytes} bytes at entry '{name}'",
                details="Refusing to extract what looks like a decompression bomb",
            )


def detect_archive_format(name: str) -> str:
    """
    Work out an archive format from a file name or URL path.

    Args:
        name: File name or URL path.

    Returns:
        One of ``zip``, ``tar``, ``tar.gz``, ``tar.bz2``, ``tar.xz``.

    Raises:
        SourceError: If the extension is not a supported archive format.
    """
    lowered = name.lower()
    for suffix, archive_format in _ARCHIVE_SUFFIXES:
        if lowered.endswith(suffix):
            return archive_format
    raise SourceError(
        f"Unsupported archive format: {name}",
        details="Supported formats are .zip, .tar, .tar.gz, .tgz, .tar.bz2 and .tar.xz",
    )


def _writes_directly(filesystem: FileSystem) -> bool:
    """
    Report whether raw writes may be made alongside this filesystem.

    An extraction cannot go through the seam member by member without giving up
    ``O_EXCL``/``O_NOFOLLOW``, binary content and streaming; see the module
    docstring. What it can do is refuse to write anything at all when the seam
    would not have written either, which is what this answers.

    The check fails closed on purpose: a filesystem this module does not
    recognise as the real one is treated as a rehearsal, so an unknown
    implementation ends up with nothing written behind its back rather than
    with an archive unpacked past it.

    Args:
        filesystem: The filesystem in effect.

    Returns:
        True when the filesystem actually changes this machine.
    """
    return isinstance(filesystem, RealFileSystem)


def _prepare_destination(destination: Path, filesystem: FileSystem) -> Path:
    """
    Create the destination directory and return its canonical path.

    Args:
        destination: Directory to extract into.
        filesystem: The seam the directory is created through.

    Returns:
        The destination with every symlink resolved, which is the root every
        member is checked against.

    Raises:
        SourceError: If the directory cannot be created.
    """
    try:
        filesystem.make_dir(destination, parents=True)
    except OSError as exc:
        raise SourceError(
            f"Cannot create destination directory: {destination}",
            details=str(exc),
        ) from exc
    return Path(os.path.realpath(destination))


def _safe_target(name: str, root: Path) -> Path:
    """
    Resolve an archive member name to a path inside the destination.

    Args:
        name: Member name exactly as stored in the archive.
        root: Canonical destination root.

    Returns:
        The path the member may be written to. Equal to ``root`` for the
        ``.`` entry that ``tar czf archive .`` produces.

    Raises:
        SourceError: If the name is empty, holds a NUL byte, is absolute, walks
            up with ``..``, or would be written through an existing symlink.
    """
    if not name:
        raise SourceError(
            "Archive contains an entry with an empty name",
            details="The archive is malformed or crafted",
        )
    if "\x00" in name:
        raise SourceError(
            "Archive contains an entry whose name holds a NUL byte",
            details="A NUL byte truncates the path at the system-call boundary, "
            "which is how a crafted name reaches an unintended file",
        )
    if "\\" in name:
        raise SourceError(
            f"Archive entry '{name}' contains a backslash",
            details="Archive members must use '/' as separator; a backslash is "
            "ambiguous and is refused",
        )
    if name.startswith("/") or PurePosixPath(name).is_absolute() or _WINDOWS_DRIVE_RE.match(name):
        raise SourceError(
            f"Archive entry '{name}' uses an absolute path",
            details="Members must be relative to the archive root",
        )

    parts = [part for part in PurePosixPath(name).parts if part != "."]
    if any(part == ".." for part in parts):
        raise SourceError(
            f"Archive entry '{name}' escapes the destination with '..'",
            details="This is a path traversal attempt (Zip Slip / CVE-2007-4559)",
        )

    target = root
    for part in parts:
        target = target / part
        if target.is_symlink():
            raise SourceError(
                f"Archive entry '{name}' would be written through an existing symlink",
                details="Extraction never follows a link inside the destination",
            )

    resolved = Path(os.path.realpath(target))
    if resolved != root and root not in resolved.parents:
        raise SourceError(
            f"Archive entry '{name}' resolves outside the destination",
            details=f"Resolved to {resolved}, which is not under {root}",
        )
    return target


def _sanitize_mode(mode: int, default: int, *, directory: bool = False) -> int:
    """
    Reduce an archive-supplied permission set to something safe.

    Drops setuid, setgid, the sticky bit and every write bit outside the owner,
    which is what makes a mode from an untrusted archive dangerous on a host
    where Noust runs as root.

    Args:
        mode: Mode stored in the archive.
        default: Mode to use when the archive stored none.
        directory: True when the entry is a directory, which needs owner search
            permission.

    Returns:
        The sanitised permission bits.
    """
    if not mode:
        return default
    sanitized = mode & 0o755
    return sanitized | (0o700 if directory else 0o600)


def _make_directory(path: Path, mode: int) -> None:
    """
    Create a directory for an archive member.

    Args:
        path: Directory to create.
        mode: Already sanitised permission bits.

    Raises:
        SourceError: If the path exists as something other than a directory, or
            cannot be created.
    """
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise SourceError(
            f"Archive entry '{path.name}' collides with an existing non-directory",
            details=str(path),
        )
    try:
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, mode)
    except OSError as exc:
        raise SourceError(f"Cannot create directory: {path}", details=str(exc)) from exc


def _write_regular_file(
    source: IO[bytes],
    target: Path,
    root: Path,
    mode: int,
    budget: _ExtractionBudget,
    name: str,
) -> None:
    """
    Write one regular file from an archive stream.

    Args:
        source: Stream positioned at the member contents.
        target: Path to write, already validated.
        root: Canonical destination root.
        mode: Already sanitised permission bits.
        budget: Running extraction totals.
        name: Member name, for error messages.

    Raises:
        SourceError: If the entry names the destination itself, the target
            already exists, is a symlink, or the write fails.
    """
    if target == root:
        raise SourceError(
            f"Archive entry '{name}' is a file named after the destination itself",
            details="The archive is malformed or crafted",
        )
    _make_directory(target.parent, 0o755)

    try:
        # O_EXCL rejects duplicate members, O_NOFOLLOW refuses to write through
        # a symlink that a previous member may have created.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    except FileExistsError as exc:
        raise SourceError(
            f"Archive contains a duplicate entry: '{name}'",
            details="Refusing to overwrite a file already written from this archive",
        ) from exc
    except OSError as exc:
        raise SourceError(f"Cannot write archive entry '{name}'", details=str(exc)) from exc

    completed = False
    try:
        with os.fdopen(fd, "wb") as sink:
            while True:
                chunk = source.read(_COPY_CHUNK)
                if not chunk:
                    break
                budget.count_written(len(chunk), name)
                sink.write(chunk)
        completed = True
    finally:
        # A file cut short by the size budget must not stay behind.
        if not completed:
            target.unlink(missing_ok=True)
    os.chmod(target, mode)


def _create_symlink(linkname: str, target: Path, root: Path) -> None:
    """
    Create a symlink from an archive member, if it stays inside the destination.

    Args:
        linkname: Link destination as stored in the archive.
        target: Path of the link itself, already validated.
        root: Canonical destination root.

    Raises:
        SourceError: If the link is absolute, too long, holds a NUL byte, or
            points outside the destination.
    """
    if not linkname or "\x00" in linkname:
        raise SourceError(
            f"Archive symlink '{target.name}' has an unusable target",
            details="Empty targets and NUL bytes are refused",
        )
    if len(linkname) > MAX_LINK_TARGET_LENGTH:
        raise SourceError(
            f"Archive symlink '{target.name}' has an oversized target",
            details=f"Link targets are limited to {MAX_LINK_TARGET_LENGTH} characters",
        )
    if linkname.startswith("/") or PurePosixPath(linkname).is_absolute():
        raise SourceError(
            f"Archive symlink '{target.name}' points to the absolute path '{linkname}'",
            details="An absolute link would expose a file outside the deployment",
        )

    # The parent has already been checked to contain no symlink, so resolving
    # the link lexically is enough and cannot be fooled by a link chain.
    resolved = Path(os.path.normpath(target.parent / linkname))
    if resolved != root and root not in resolved.parents:
        raise SourceError(
            f"Archive symlink '{target.name}' points outside the destination",
            details=f"Target resolves to {resolved}, which is not under {root}",
        )

    _make_directory(target.parent, 0o755)
    if target.is_symlink() or target.exists():
        raise SourceError(
            f"Archive contains a duplicate entry: '{target.name}'",
            details="Refusing to replace a path already written from this archive",
        )
    try:
        os.symlink(linkname, target)
    except OSError as exc:
        raise SourceError(f"Cannot create symlink: {target}", details=str(exc)) from exc


def _create_hardlink(linkname: str, target: Path, root: Path) -> None:
    """
    Create a hardlink from an archive member, if its source is inside the tree.

    Args:
        linkname: Name of the member being linked to.
        target: Path of the link itself, already validated.
        root: Canonical destination root.

    Raises:
        SourceError: If the link source is outside the destination or was not
            extracted from this archive.
    """
    source = _safe_target(linkname, root)
    if not source.is_file() or source.is_symlink():
        raise SourceError(
            f"Archive hardlink '{target.name}' points to '{linkname}', which was not extracted",
            details="A hardlink may only reference a regular file from the same archive",
        )
    _make_directory(target.parent, 0o755)
    try:
        os.link(source, target)
    except OSError as exc:
        raise SourceError(f"Cannot create hardlink: {target}", details=str(exc)) from exc


def _apply_native_filter(member: tarfile.TarInfo, root: Path) -> None:
    """
    Run CPython's own tar data filter when the interpreter provides one.

    Args:
        member: The member about to be extracted.
        root: Canonical destination root.

    Raises:
        SourceError: If the interpreter's filter rejects the member.
    """
    if _DATA_FILTER is None:
        return
    try:
        _DATA_FILTER(member, str(root))
    except _FILTER_ERRORS as exc:
        raise SourceError(
            f"Archive entry '{member.name}' rejected by the tar data filter",
            details=str(exc),
        ) from exc


def _extract_tar_members(
    archive: tarfile.TarFile,
    root: Path,
    budget: _ExtractionBudget,
) -> None:
    """
    Extract a tar archive one validated member at a time.

    Args:
        archive: Open tar archive.
        root: Canonical destination root.
        budget: Running extraction totals.

    Raises:
        SourceError: On any member that is unsafe to extract.
    """
    for member in archive:
        budget.count_entry()
        _apply_native_filter(member, root)
        target = _safe_target(member.name, root)

        if member.isdir():
            _make_directory(target, _sanitize_mode(member.mode, 0o755, directory=True))
        elif member.issym():
            _create_symlink(member.linkname, target, root)
        elif member.islnk():
            _create_hardlink(member.linkname, target, root)
        elif member.isfile():
            budget.count_declared(member.size, member.name)
            source = archive.extractfile(member)
            if source is None:
                raise SourceError(
                    f"Archive entry '{member.name}' has no readable content",
                    details="The archive is malformed or crafted",
                )
            with source:
                _write_regular_file(
                    source,
                    target,
                    root,
                    _sanitize_mode(member.mode, 0o644),
                    budget,
                    member.name,
                )
        else:
            raise SourceError(
                f"Archive entry '{member.name}' is a device, socket or FIFO",
                details="Only regular files, directories and links inside the "
                "destination are extracted",
            )


def _extract_zip_members(
    archive: zipfile.ZipFile,
    root: Path,
    budget: _ExtractionBudget,
) -> None:
    """
    Extract a zip archive one validated member at a time.

    ``ZipFile.extractall`` sanitises ``..`` silently and writes unix symlinks
    out as plain files; neither is acceptable here, so members are handled
    directly and a traversal attempt fails loudly.

    Args:
        archive: Open zip archive.
        root: Canonical destination root.
        budget: Running extraction totals.

    Raises:
        SourceError: On any member that is unsafe to extract.
    """
    for info in archive.infolist():
        budget.count_entry()
        if info.flag_bits & 0x1:
            raise SourceError(
                f"Archive entry '{info.filename}' is encrypted",
                details="Encrypted archives are not supported as a deployment source",
            )
        target = _safe_target(info.filename, root)
        # The unix mode lives in the top 16 bits of the external attributes,
        # and is zero for archives created on systems without one.
        raw_mode = (info.external_attr >> 16) & 0xFFFF

        # Most tools mark a directory with a trailing slash, some only with the
        # mode bits, so both have to be recognised.
        if info.is_dir() or (stat.S_ISDIR(raw_mode) and info.file_size == 0):
            _make_directory(target, _sanitize_mode(raw_mode & 0o777, 0o755, directory=True))
            continue

        if info.create_system == 3 and stat.S_ISLNK(raw_mode):
            if info.file_size > MAX_LINK_TARGET_LENGTH:
                raise SourceError(
                    f"Archive symlink '{info.filename}' has an oversized target",
                    details=f"Link targets are limited to {MAX_LINK_TARGET_LENGTH} characters",
                )
            linkname = archive.read(info).decode("utf-8", errors="replace")
            _create_symlink(linkname, target, root)
            continue

        if raw_mode and stat.S_IFMT(raw_mode) not in (0, stat.S_IFREG):
            raise SourceError(
                f"Archive entry '{info.filename}' is not a regular file",
                details="Only regular files, directories and links inside the "
                "destination are extracted",
            )

        budget.count_declared(info.file_size, info.filename)
        with archive.open(info) as source:
            _write_regular_file(
                source,
                target,
                root,
                _sanitize_mode(raw_mode & 0o777, 0o644),
                budget,
                info.filename,
            )


def extract_archive(
    archive: Path,
    destination: Path,
    *,
    archive_format: str | None = None,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_total_bytes: int = MAX_ARCHIVE_BYTES,
    fs: FileSystem | None = None,
) -> None:
    """
    Extract an archive into a directory without letting it escape.

    Every member is validated before anything is written: no absolute paths, no
    ``..``, no writing through symlinks, no links pointing outside, no device
    nodes or FIFOs, no setuid bits, and hard caps on member count and size.

    Args:
        archive: Path to the archive on disk.
        destination: Directory to extract into. Created if missing.
        archive_format: Format override. Detected from the file name when None.
        max_entries: Maximum number of members.
        max_total_bytes: Maximum number of bytes to write.
        fs: Filesystem the destination is created through. Defaults to the
            process-wide one. A filesystem that does not change this machine
            makes the whole extraction a no-op: nothing is created, nothing is
            written.

    Raises:
        SourceError: If the archive is malformed, of an unsupported format, or
            contains any member that is unsafe to extract.
    """
    filesystem = fs if fs is not None else get_fs()
    if not _writes_directly(filesystem):
        return

    resolved_format = archive_format or detect_archive_format(archive.name)
    root = _prepare_destination(destination, filesystem)
    budget = _ExtractionBudget(max_entries=max_entries, max_total_bytes=max_total_bytes)

    if resolved_format == "zip":
        try:
            with zipfile.ZipFile(archive) as zip_archive:
                _extract_zip_members(zip_archive, root, budget)
        except (zipfile.BadZipFile, OSError) as exc:
            raise SourceError(f"Cannot read zip archive: {archive.name}", details=str(exc)) from exc
        return

    mode = _TAR_MODES.get(resolved_format)
    if mode is None:
        raise SourceError(
            f"Unsupported archive format: {resolved_format}",
            details="Supported formats are .zip, .tar, .tar.gz, .tgz, .tar.bz2 and .tar.xz",
        )
    try:
        with tarfile.open(archive, mode) as tar_archive:
            _extract_tar_members(tar_archive, root, budget)
    except (tarfile.TarError, OSError) as exc:
        raise SourceError(f"Cannot read tar archive: {archive.name}", details=str(exc)) from exc


def flatten_single_directory(destination: Path, filesystem: FileSystem) -> None:
    """
    Move contents up when an archive wrapped everything in one directory.

    Release tarballs from GitHub and friends contain a single ``name-1.2.3``
    directory; the deployment expects the project at the top level.

    Args:
        destination: Directory that was just extracted into.
        filesystem: The filesystem the contents are moved through.

    Raises:
        SourceError: If the contents cannot be moved.
    """
    contents = list(destination.iterdir())
    if len(contents) != 1:
        return

    subdir = contents[0]
    if subdir.is_symlink() or not subdir.is_dir():
        return

    try:
        for item in subdir.iterdir():
            filesystem.move(item, destination / item.name)
        filesystem.remove_tree(subdir)
    except (OSError, shutil.Error) as exc:
        raise SourceError(
            f"Cannot flatten extracted directory: {subdir.name}",
            details=str(exc),
        ) from exc


def _copyable_from_tree(repository: Path, name: str) -> bool:
    """
    Decide whether a tracked path of a checkout is copied as it is in the tree.

    Args:
        repository: The checkout.
        name: A path ``git ls-files`` printed, relative to it.

    Returns:
        False for a path that is gone, is a directory (a submodule), is in
        ``node_modules``, or lies beyond a link (reading it would follow the
        link); True for a file or a link itself.
    """
    parts = Path(name).parts
    if not parts or Path(name).is_absolute() or ".." in parts or "node_modules" in parts:
        return False
    current = repository
    for part in parts[:-1]:
        current = current / part
        try:
            if not stat.S_ISDIR(current.lstat().st_mode):
                return False
        except OSError:
            return False
    try:
        mode = (repository / name).lstat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode) or stat.S_ISLNK(mode)


class SourceManager(BaseManager):
    """
    Manager for source code operations.

    Handles cloning Git repositories, downloading archives,
    and copying local directories.
    """

    def __init__(
        self,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
        github_installation_id: int | None = None,
        domain: str | None = None,
    ):
        """
        Initialize source manager.

        Args:
            verbose: Enable verbose logging.
            runner: Command runner to execute git with. Defaults to the
                process-wide runner.
            fs: Filesystem every change goes through. Defaults to the
                process-wide one, which is what makes ``--dry-run`` and the test
                doubles work without every call site knowing about them.
            github_installation_id: The GitHub App installation that reaches
                the repository (an application's ``github_installation_id``);
                None lets :func:`~noust.integrations.github.app.installation_for`
                choose one.
            domain: The application this manager fetches for. Its source
                options (submodules, Git LFS, shallow clone) apply to every
                fetch; None fetches with the defaults.
        """
        super().__init__(verbose=verbose, runner=runner)
        self._fs = fs
        self.github_installation_id = github_installation_id
        self.domain = domain
        #: The remote URL of every repository this manager cloned or fetched
        #: from a URL, by path, so a later network command there (a fetch in
        #: the cache, the checkout of a blobless clone) knows its host.
        self._remote_urls: dict[str, str] = {}
        #: The credential environment (see :func:`split_url_credentials`) of
        #: every repository this manager cloned or fetched from a URL that
        #: carried one, by path. Its ``origin`` no longer carries the
        #: credential, so a later fetch there, such as the one
        #: :meth:`resolve_commit` makes after :meth:`sync_cache`, needs it.
        self._remote_auth: dict[str, dict[str, str]] = {}

    @property
    def options(self) -> SourceOptions:
        """
        The source options of the application this manager fetches for.

        Returns:
            Its stored options; the defaults for a manager with no application.
        """
        # Imported here: the options live in the store, which imports half of
        # Noust, and this module is imported by the deployers.
        from noust.core.app_source_store import SourceOptions, get_options

        if self.domain is None:
            return SourceOptions()
        return get_options(self.domain)

    @property
    def fs(self) -> FileSystem:
        """
        The filesystem this manager changes the machine through.

        Returns:
            The injected filesystem, or the process-wide one.
        """
        return self._fs if self._fs is not None else get_fs()

    def _remember_auth(
        self, repository: Path, auth: Mapping[str, str], url: str | None = None
    ) -> None:
        """
        Record the credential environment a repository is fetched with.

        Args:
            repository: The clone.
            auth: Variables from :func:`split_url_credentials`; empty forgets
                any credential recorded for the clone.
            url: The remote URL, without credentials, when known.
        """
        key = os.path.abspath(repository)
        if url:
            self._remote_urls[key] = url
        if auth:
            self._remote_auth[key] = dict(auth)
        else:
            self._remote_auth.pop(key, None)

    def _git(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        timeout: int = GIT_TIMEOUT,
        auth: Mapping[str, str] | None = None,
        trust_tree: bool = False,
        config: Sequence[str] = (),
    ) -> CommandResult:
        """
        Run a git command through the command runner.

        Args:
            args: Arguments after ``git``.
            cwd: Working directory.
            timeout: Deadline in seconds.
            config: ``key=value`` settings Noust itself passes with ``-c``
                (the Git LFS filter). Never a repository's own.
            auth: Credential environment for a remote named by URL (see
                :func:`split_url_credentials`). None uses the one recorded
                for ``cwd``, if any.
            trust_tree: The command only reads: in a checkout another account
                owns, it runs as that account (see :func:`git_tree_owner`).
                Any other command there runs as root with
                :data:`_GIT_FOREIGN_HARDENING`, after
                :func:`foreign_git_config` found nothing to refuse.

        Returns:
            The command outcome, with credentials redacted from its stderr.
            Its stdout is returned as git wrote it, because callers parse it.
            A read in a checkout with no single named owner fails unrun.

        Raises:
            SourceError: Root would run git in a checkout another account
                owns whose configuration names a program to run.
        """
        argv = ["git", *_GIT_SAFE_CONFIG]
        for setting in config:
            argv.extend(["-c", setting])
        env = git_environment()
        account: pwd.struct_passwd | None = None
        if cwd is not None and trust_tree:
            try:
                account = _tree_account(cwd)
            except SourceError as exc:
                self.logger.warning(f"{exc.message}. {exc.details}")
                return CommandResult(argv=tuple(argv), exit_code=128, stderr=exc.message)
        elif cwd is not None and _foreign_uids(cwd):
            refused = foreign_git_config(cwd)
            if refused:
                raise SourceError(
                    f"The git configuration of {cwd} names programs to run; Noust does not "
                    f"run git there as root ({'; '.join(refused)})",
                    details="Another account owns this checkout and can write its "
                    ".git/config, so root does not execute what it names. Remove those "
                    f"entries (git -C {cwd} config --unset <key>, or edit {cwd}/.git/config); "
                    "a credential helper or proxy you need belongs in root's own "
                    "configuration (git config --global).",
                )
            argv.extend(_GIT_FOREIGN_HARDENING)
        if account is not None:
            # Only reads run as the owner: no credential of root's travels with them.
            argv.extend(["-c", f"safe.directory={cwd}"])
            argv.extend(args)
            env.update(
                {
                    "HOME": account.pw_dir,
                    "XDG_CONFIG_HOME": f"{account.pw_dir}/.config",
                    "GIT_CONFIG_NOSYSTEM": "1",
                }
            )
            self.logger.debug(f"Running as {account.pw_name}: {' '.join(argv)}")
            owned = self.runner.run(argv, cwd=cwd, env=env, timeout=timeout, user=account.pw_name)
            self.logger.command_output(redact_git_text(owned.stdout), redact_git_text(owned.stderr))
            return owned
        argv.extend(args)
        if auth is None and cwd is not None:
            auth = self._remote_auth.get(os.path.abspath(cwd))
        if auth:
            env.update(auth)
        else:
            # A credential the operator put in the URL wins; then the one kept
            # for the repository; otherwise a github.com repository is reached
            # with this server's GitHub App.
            env.update(self._stored_credential(args, cwd) or self._github_auth(args, cwd))
        self.logger.debug(redact_git_text(f"Running: {' '.join(argv)}"))
        result = self._run_network_git(argv, args, cwd, env, timeout)
        stderr = redact_git_text(result.stderr)
        self.logger.command_output(redact_git_text(result.stdout), stderr)
        return replace(result, stderr=stderr) if stderr != result.stderr else result

    def _ensure_ssh(self, url: str) -> None:
        """
        Check the server-wide SSH setup before cloning an ssh URL.

        A repository with a deploy key of its own is signed in to with that key
        (:mod:`noust.managers.source_keys`), so the server-wide key, which is
        what this checks and would generate, is not its business.

        Args:
            url: The repository URL.

        Raises:
            SSHError: When the server-wide SSH setup is not usable and the
                repository has no key of its own.
        """
        if not is_ssh_url(url):
            return
        # Imported here: the manager reads the store, and the deployers import
        # this module.
        from noust.managers.source_keys import DeployKeyManager

        if DeployKeyManager(runner=self.runner).has_key_for(url):
            return
        self.logger.debug("Validating SSH configuration...")
        ensure_ssh_setup(url, auto_generate=True, verbose=self.verbose)

    def _run_network_git(
        self,
        argv: Sequence[str],
        args: Sequence[str],
        cwd: Path | None,
        env: Mapping[str, str],
        timeout: int,
    ) -> CommandResult:
        """
        Run git, signing in with the repository's own deploy key when it has one.

        A repository with a deploy key (:mod:`noust.managers.source_keys`) is
        reached with that key and no other. While a rotation waits, the new key
        is tried first and the old one when the code host does not accept it
        yet, and the first command the host answers with the new one makes it
        the key. Anything else runs exactly once, as it always did.

        Args:
            argv: The whole command.
            args: The arguments after the safe configuration.
            cwd: Where it runs.
            env: The environment, with the credentials of the URL or the GitHub
                App already in it.
            timeout: Deadline in seconds, for each attempt.

        Returns:
            The outcome of the attempt that worked, else of the last one.
        """
        use = self._deploy_key_use(args, cwd)
        if use is None:
            return self.runner.run(argv, cwd=cwd, env=env, timeout=timeout)
        try:
            *earlier, last = use.identities
            for identity in earlier:
                attempt = {**env, "GIT_SSH_COMMAND": identity.command}
                result = self.runner.run(argv, cwd=cwd, env=attempt, timeout=timeout)
                if result.success:
                    use.succeeded(identity)
                    return result
                if not is_git_auth_failure(f"{result.stderr}\n{result.stdout}"):
                    return result
            result = self.runner.run(
                argv, cwd=cwd, env={**env, "GIT_SSH_COMMAND": last.command}, timeout=timeout
            )
            if result.success:
                use.succeeded(last)
            return result
        finally:
            use.close()

    def _deploy_key_use(self, args: Sequence[str], cwd: Path | None) -> KeyUse | None:
        """
        Find the deploy key of the repository a git command is about to reach.

        Args:
            args: The git arguments after the safe configuration.
            cwd: The repository the command runs in, if any.

        Returns:
            The identities to sign in with, or None for a command that is not
            ssh, names a repository without a key, or touches no network.
        """
        verb = args[0] if args else ""
        if verb not in _DEPLOY_KEY_VERBS:
            return None
        # Imported here: the manager reads the store and runs ssh-keygen, and
        # this module is imported by the deployers.
        from noust.managers.source_keys import DeployKeyManager

        keys = DeployKeyManager(runner=self.runner)
        if not keys.keystore.any_assigned():
            return None
        url = next((argument for argument in args if is_ssh_url(argument)), None)
        if url is None and cwd is not None:
            url = self._remote_urls.get(os.path.abspath(cwd))
        if url is None and cwd is not None and verb in ("fetch", "pull", "checkout"):
            origin = self._git(["remote", "get-url", "origin"], cwd=cwd)
            url = origin.stdout.strip() if origin.success else None
        if not url or not is_ssh_url(url):
            return None
        return keys.identities_for(url)

    def _stored_credential(self, args: Sequence[str], cwd: Path | None) -> dict[str, str]:
        """
        Build the https credential kept for a repository, when it has one.

        The credential lives in the secret store, assigned to the repository
        (:mod:`noust.managers.source_credentials`), and reaches git as the same
        ``Authorization`` header an ``https://user:token@host`` source always
        became: in git's environment, never in an argument.

        Args:
            args: The git arguments after the safe configuration.
            cwd: The repository the command runs in, if any.

        Returns:
            Variables to add to git's environment; empty for a local command,
            a repository without a credential, or an ssh URL.
        """
        verb = args[0] if args else ""
        if verb not in _NETWORK_VERBS:
            return {}
        # Imported here: it reads the store, and the deployers import this module.
        from noust.managers.source_credentials import GitCredentialManager

        credentials = GitCredentialManager()
        if not credentials.any_stored():
            return {}
        url = next((a for a in args if a.lower().startswith(("https://", "http://"))), None)
        if url is None and cwd is not None:
            url = self._remote_urls.get(os.path.abspath(cwd))
        if url is None and cwd is not None and verb in ("fetch", "pull", "checkout"):
            origin = self._git(["remote", "get-url", "origin"], cwd=cwd)
            url = origin.stdout.strip() if origin.success else None
        return credentials.auth_for(url) if url else {}

    def _github_auth(self, args: Sequence[str], cwd: Path | None) -> dict[str, str]:
        """
        Build the GitHub credential for one git network command, when one applies.

        The one place an installation token reaches git (this server's App's, or the one its
        central leased), so the clone, the fetches, ``ls-remote`` (the upstream check) and the
        blobless checkout of an inspection all get it, and nothing else does. The token travels
        in git's environment only (see
        :func:`~noust.integrations.github.app.git_auth_environment`).

        Args:
            args: The git arguments after the safe configuration.
            cwd: The repository the command runs in, if any.

        Returns:
            Variables to add to git's environment; empty for a local command, a repository no
            App or lease reaches, or no installation covering it. A token GitHub would not give,
            or a lease that ended, is logged and the command runs without it: a public
            repository still clones, and a private one fails with git's own words.
        """
        verb = args[0] if args else ""
        if verb not in _NETWORK_VERBS:
            return {}
        # Imported here: the integration reads the store, which imports
        # half of Noust, and this module is imported by the deployers.
        from noust.integrations.github.app import (
            git_auth_environment,
            has_token_access,
            token_access_configured,
        )

        url = next((a for a in args if has_token_access(a)), None)
        if url is None and cwd is not None:
            url = self._remote_urls.get(os.path.abspath(cwd))
        if url is None and cwd is not None and verb in ("fetch", "pull"):
            if not token_access_configured():
                return {}
            origin = self._git(["remote", "get-url", "origin"], cwd=cwd)
            url = origin.stdout.strip() if origin.success else None
        if not url or not has_token_access(url):
            return {}
        try:
            return git_auth_environment(
                url,
                installation_id=self.github_installation_id,
                config_index=_inherited_config_count(),
            )
        except IntegrationError as exc:
            self.logger.warning(f"No GitHub App token for {url}: {exc.message}")
            return {}

    def _git_failed(
        self,
        result: CommandResult,
        message: str,
        *,
        url: str | None = None,
        repository: Path | None = None,
    ) -> SourceError:
        """
        Build the error for a git network command that failed.

        A refused credential gets its own error, which says how to give this
        server access; anything else keeps the message the caller chose.

        Args:
            result: The failed command.
            message: What failed, for a failure that is not about credentials.
            url: The repository URL, when the caller has it.
            repository: A clone whose ``origin`` names the repository, asked
                only when ``url`` is not given and credentials were refused.

        Returns:
            The error to raise.
        """
        if is_host_key_failure(f"{result.stderr}\n{result.stdout}"):
            return host_key_error(url, result)
        if not is_git_auth_failure(f"{result.stderr}\n{result.stdout}"):
            return SourceError(redact_git_text(message), details=redact_git_text(result.stderr))
        if url is None and repository is not None:
            origin = self._git(["remote", "get-url", "origin"], cwd=repository)
            url = origin.stdout.strip() if origin.success else None
        return git_auth_error(url, result)

    def is_installed(self) -> bool:
        """Check if Git is installed."""
        return self.runner.exists("git")

    def get_version(self) -> str | None:
        """Get Git version."""
        result = self._git(["--version"])
        if result.success:
            # git version 2.x.x
            parts = result.stdout.strip().split()
            if len(parts) >= 3:
                return parts[2]
        return None

    def fetch(
        self,
        source: str,
        destination: Path,
        branch: str | None = None,
        depth: int | None = None,
        clean: bool = True,
        force: bool = False,
    ) -> bool:
        """
        Fetch source code from any supported source.

        Args:
            source: Source URL or path.
            destination: Destination directory.
            branch: Git branch (for Git sources).
            depth: Clone depth (for Git sources); None takes it from the
                application's source options (1, or the whole history).
            clean: Remove destination if exists.
            force: Force update even if destination exists (for Git, does reset).

        Returns:
            True if fetch was successful.

        Raises:
            SourceError: If fetch fails.
        """
        # Validate source
        source_type, normalized = _validate_source_keeping_credentials(source)
        if is_push_source(normalized):
            raise SourceError(
                "A push repository is deployed on the release layout only",
                details="An in-place checkout is not filled from it: noust app migrate DOMAIN "
                "moves the application onto releases.",
            )

        # Handle force update for existing Git repos
        if force and destination.exists() and (destination / ".git").exists():
            self.logger.debug(f"Force updating Git repository: {destination}")
            return self._force_update_git(normalized, destination, branch)

        # Clean destination if requested
        if clean and destination.exists():
            self.logger.debug(f"Removing existing directory: {destination}")
            try:
                self.fs.remove_tree(destination)
            except OSError as exc:
                # This used to be remove_directory(ignore_errors=True), so a
                # directory that could not be removed was cloned into on top of
                # its own leftovers instead of saying so.
                raise SourceError(
                    f"Cannot replace the existing directory: {destination}",
                    details=f"{exc}. Remove it by hand or stop whatever holds it open.",
                ) from exc

        # Ensure parent directory exists
        self.fs.make_dir(destination.parent, parents=True)

        # Fetch based on source type
        if source_type == "git":
            return self.clone_git(normalized, destination, branch=branch, depth=depth)
        elif source_type == "archive":
            return self.download_archive(normalized, destination)
        elif source_type == "local":
            return self.copy_local(Path(normalized), destination)
        else:
            raise SourceError(f"Unsupported source type: {source_type}")

    def _force_update_git(
        self,
        url: str,
        destination: Path,
        branch: str | None = None,
    ) -> bool:
        """
        Force update a Git repository by fetching and resetting.

        Untracked files, ignored or not, are left exactly where they are.

        Args:
            url: Git repository URL.
            destination: Repository path.
            branch: Branch to update to.

        Returns:
            True if update was successful.

        Raises:
            SourceError: If the URL is unsafe or the update fails.
        """
        bare, auth = split_url_credentials(url)
        safe_url = validate_git_remote_url(bare)
        safe_branch = validate_git_ref(branch) if branch else None
        self._remember_auth(destination, auth, safe_url)

        # Ensure directory is marked as safe (handles dubious ownership)
        self._ensure_safe_directory(destination)

        # Update remote URL if different
        result = self._git(["remote", "get-url", "origin"], cwd=destination)
        current_url = result.stdout.strip() if result.success else ""

        # An origin an older release wrote with the credential in it is
        # rewritten without it here, so .git/config stops holding the token.
        if current_url != safe_url:
            self.logger.debug(f"Updating remote URL to: {safe_url}")
            self._git(["remote", "set-url", "origin", "--", safe_url], cwd=destination)

        # Fetch all branches
        result = self._git(["fetch", "--all"], cwd=destination, timeout=GIT_NETWORK_TIMEOUT)
        if not result.success:
            raise self._git_failed(result, "Git fetch failed", url=safe_url)

        # Determine target branch
        if safe_branch:
            target_ref = f"origin/{safe_branch}"
        else:
            # Get default branch
            result = self._git(
                ["symbolic-ref", "refs/remotes/origin/HEAD", "--short"], cwd=destination
            )
            if result.success:
                target_ref = result.stdout.strip()
            else:
                target_ref = "origin/main"  # Fallback

        # reset --hard rewrites tracked files only. There is deliberately no
        # `git clean` after it: that deletes every untracked file that is not
        # ignored, which in a deployed application is its uploads and whatever
        # else it wrote into its own tree.
        result = self._git(["reset", "--hard", target_ref], cwd=destination)
        if not result.success:
            raise SourceError("Git reset failed", details=result.stderr)

        self._finish_checkout(destination)
        return True

    def sync_cache(self, source: str, cache: Path, branch: str | None = None) -> str | None:
        """
        Bring a repository cache up to date with a branch and name its commit.

        The cache is an ordinary clone that releases are exported from, so a
        deploy fetches what changed instead of cloning the whole repository
        again. It is cloned on first use; afterwards it is fetched and reset
        to the branch. There is deliberately no ``git clean``: nothing in the
        cache belongs to the application, but cleaning is never what an
        update of a checkout should do (see :meth:`_force_update_git`).

        Args:
            source: Git URL, optionally with ``#branch``.
            cache: Directory of the clone.
            branch: Branch to follow. None follows the branch the cache is
                on, or the remote's default branch for a new cache.

        Returns:
            The full id of the commit the cache is at, or None when there is
            no clone to ask, which only happens in a rehearsal.

        Raises:
            SourceError: If the source is not a git URL, the branch cannot be
                determined, or git fails.
        """
        source_type, normalized = _validate_source_keeping_credentials(source)
        if source_type != "git":
            raise SourceError(
                f"Not a git source: {redact_git_text(source)}",
                details="Only git sources have a repository cache; local directories "
                "and archives are copied into each release instead.",
            )
        if is_push_source(normalized):
            # Imported here: the module reads the store and the deployers import this one.
            from noust.pushdeploy import source as push

            return push.sync_cache(
                normalized, cache, branch, runner=self.runner, fs=self.fs, logger=self.logger
            )
        parsed = parse_git_url(normalized)
        if parsed["branch"] and not branch:
            branch = parsed["branch"]
        url = normalized.split("#")[0]

        if not (cache / ".git").is_dir():
            # clean=True: a cache that is there but is not a clone is a
            # half-finished one, and cloning into it would fail anyway.
            self.fetch(url, cache, branch=branch)
        else:
            self._update_cache(url, cache, branch)

        if not (cache / ".git").is_dir():
            return None
        result = self._git(["rev-parse", "HEAD"], cwd=cache)
        if not result.success:
            raise SourceError(f"Cannot read the commit of {cache}", details=result.stderr)
        return result.stdout.strip()

    def _update_cache(self, url: str, cache: Path, branch: str | None) -> None:
        """
        Fetch one branch into an existing cache and reset the cache to it.

        Args:
            url: Repository URL, without a ``#branch`` suffix.
            cache: Directory of the clone.
            branch: Branch to follow, or None for the branch checked out.

        Raises:
            SourceError: If the URL or branch is unsafe, the branch cannot be
                determined, or git fails.
        """
        bare, auth = split_url_credentials(url)
        safe_url = validate_git_remote_url(bare)
        self._remember_auth(cache, auth, safe_url)
        self._ensure_safe_directory(cache)

        result = self._git(["remote", "get-url", "origin"], cwd=cache)
        if not result.success or result.stdout.strip() != safe_url:
            self.logger.debug(f"Updating remote URL to: {safe_url}")
            self._git(["remote", "set-url", "origin", "--", safe_url], cwd=cache)

        checked_out = self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cache)
        current = checked_out.stdout.strip() if checked_out.success else ""
        target = branch or (current if current not in ("", "HEAD") else "")
        if not target:
            raise SourceError(
                f"Cannot tell which branch {cache} should follow",
                details="The cache is on a detached HEAD. Pass the branch to deploy.",
            )
        safe_branch = validate_git_ref(target)

        result = self._fetch_branch(cache, safe_branch)
        if not result.success:
            # A recipe pins a release tag, which is not under refs/heads: the
            # cache follows the tag instead, detached, as the clone did.
            if self._follow_tag(cache, safe_branch):
                return
            raise self._git_failed(result, f"Git fetch of {safe_branch} failed", url=safe_url)

        if safe_branch != current:
            result = self._git(
                ["checkout", "--force", "-B", safe_branch, f"origin/{safe_branch}"], cwd=cache
            )
            if not result.success:
                raise SourceError(f"Git checkout of {safe_branch} failed", details=result.stderr)

        result = self._git(["reset", "--hard", f"origin/{safe_branch}"], cwd=cache)
        if not result.success:
            raise SourceError("Git reset failed", details=result.stderr)

        # An application switched to its full history keeps the clone it had
        # until now: deepen it once, and it stays whole.
        if not self.options.shallow and self._is_shallow(cache):
            self.logger.debug("Fetching the full history, as the source options ask")
            deepen = self._git(
                ["fetch", "--unshallow", "origin"], cwd=cache, timeout=GIT_CLONE_TIMEOUT
            )
            if not deepen.success:
                raise self._git_failed(deepen, "Fetching the full history failed", url=safe_url)

    def _fetch_branch(self, repository: Path, branch: str) -> CommandResult:
        """
        Fetch one branch of ``origin`` into its remote-tracking branch, and follow it.

        A clone made with ``--depth`` is a single-branch clone: its
        ``remote.origin.fetch`` names the one branch it was cloned on, so
        ``git fetch origin <other>`` only fills ``FETCH_HEAD`` and nothing
        can check ``origin/<other>`` out. The refspec here names the
        destination, so the remote-tracking branch exists whatever the clone
        was told to follow; a branch the clone does not follow yet is fetched
        at depth 1 when the clone is shallow, rather than with its whole
        history, and added to ``remote.origin.fetch`` once the remote has
        answered, so later fetches and ``git pull`` keep it current. It is
        added only then: a refspec naming a branch the remote does not have
        would fail every fetch after it.

        Args:
            repository: A clone with an ``origin`` remote.
            branch: The branch, already validated.

        Returns:
            The fetch's result; a failed one is the caller's to explain.

        Raises:
            SourceError: If the fetch worked but the clone cannot be made to
                follow the branch.
        """
        followed = self._follows_branch(repository, branch)
        fetch = ["fetch"]
        if not followed and self._is_shallow(repository):
            fetch += ["--depth", "1"]
        fetch += ["origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"]
        result = self._git(fetch, cwd=repository, timeout=GIT_NETWORK_TIMEOUT)
        if result.success and not followed:
            added = self._git(["remote", "set-branches", "--add", "origin", branch], cwd=repository)
            if not added.success:
                raise SourceError(
                    f"Cannot make {repository} follow the branch {branch}", details=added.stderr
                )
        return result

    def _follows_branch(self, repository: Path, branch: str) -> bool:
        """
        Report whether a clone's ``origin`` fetch refspecs cover a branch.

        Args:
            repository: The clone.
            branch: The branch, already validated.

        Returns:
            True for the wildcard refspec of an ordinary clone or one naming
            the branch; False otherwise, a single-branch clone of another
            branch among them.
        """
        result = self._git(["config", "--get-all", "remote.origin.fetch"], cwd=repository)
        covering = {
            "refs/heads/*:refs/remotes/origin/*",
            f"refs/heads/{branch}:refs/remotes/origin/{branch}",
        }
        return result.success and any(
            line.strip().lstrip("+") in covering for line in result.stdout.splitlines()
        )

    def _is_shallow(self, repository: Path) -> bool:
        """
        Report whether a clone has only part of its history.

        Args:
            repository: The clone.

        Returns:
            True for a clone made with ``--depth`` and not deepened since.
        """
        result = self._git(["rev-parse", "--is-shallow-repository"], cwd=repository)
        return result.success and result.stdout.strip() == "true"

    def _follow_tag(self, cache: Path, tag: str) -> bool:
        """
        Put the cache on a tag, when the ref it follows is one.

        Args:
            cache: Directory of the clone.
            tag: The ref, already validated.

        Returns:
            True when the remote has the tag and the cache is on it now; False
            when it has no such tag, so the branch failure is the one to report.

        Raises:
            SourceError: When the tag was fetched but could not be checked out.
        """
        fetched = self._git(
            ["fetch", "--no-tags", "origin", f"+refs/tags/{tag}:refs/tags/{tag}"],
            cwd=cache,
            timeout=GIT_NETWORK_TIMEOUT,
        )
        if not fetched.success:
            return False
        result = self._git(["checkout", "--force", "--detach", f"refs/tags/{tag}"], cwd=cache)
        if not result.success:
            raise SourceError(f"Git checkout of tag {tag} failed", details=result.stderr)
        return True

    def export_commit(self, repository: Path, commit: str, destination: Path) -> None:
        """
        Write the tree of one commit into a directory, without ``.git``.

        ``git archive`` into a file, then ``tar`` out of it: two argv
        commands through the runner rather than a shell pipe. The archive is
        written next to the destination, on the same filesystem, and removed
        afterwards whatever happened.

        Args:
            repository: The clone to export from.
            commit: Commit id, as returned by :meth:`sync_cache`.
            destination: Existing, empty directory to write the tree into.

        Raises:
            SourceError: If the commit is not a commit id, or either command
                fails.
        """
        if not re.fullmatch(r"[0-9a-f]{7,64}", commit):
            raise SourceError(
                f"{commit!r} is not a commit id",
                details="Export a commit named by its hash, as sync_cache returns it.",
            )
        options = self.options
        submodules = options.submodules and self._has_submodules(repository, commit)
        lfs = self._lfs_wanted(repository, commit, options.lfs)
        if submodules or lfs:
            # ``git archive`` leaves a submodule empty and an LFS file as its
            # pointer, so a release that needs either is copied from a
            # checkout that has them.
            self._export_checked_out(
                repository, commit, destination, submodules=submodules, lfs=lfs
            )
            return
        archive = destination.parent / f".{destination.name}.tar"
        result = self._git(
            ["archive", "--format=tar", f"--output={archive}", commit],
            cwd=repository,
            timeout=GIT_CLONE_TIMEOUT,
        )
        try:
            if not result.success:
                raise SourceError(f"git archive of {commit} failed", details=result.stderr)
            extract = self.runner.run(
                ["tar", "-xf", str(archive), "-C", str(destination)],
                timeout=GIT_CLONE_TIMEOUT,
            )
            if not extract.success:
                raise SourceError(
                    f"Extracting {commit} into {destination} failed",
                    details=extract.stderr or extract.stdout,
                )
        finally:
            self.fs.remove(archive, missing_ok=True)

    def _has_submodules(self, repository: Path, commit: str | None = None) -> bool:
        """
        Tell whether a commit (or the checkout) declares submodules.

        Args:
            repository: A clone or checkout.
            commit: A commit id; the checked-out files when None.

        Returns:
            True when there is a ``.gitmodules``.
        """
        if commit is None:
            return (repository / ".gitmodules").is_file()
        return self._git(["cat-file", "-e", f"{commit}:.gitmodules"], cwd=repository).success

    def _lfs_wanted(self, repository: Path, commit: str | None, mode: str) -> bool:
        """
        Decide whether Git LFS files must be fetched for a commit.

        Args:
            repository: A clone or checkout.
            commit: A commit id; the checked-out commit when None.
            mode: ``auto`` (when the repository's ``.gitattributes`` route
                files through LFS), ``on`` or ``off``.

        Returns:
            True when LFS applies.
        """
        if mode == "off":
            return False
        if mode == "on":
            return True
        found = self._git(
            [
                "grep",
                "-l",
                "-F",
                "filter=lfs",
                commit or "HEAD",
                "--",
                ".gitattributes",
                "*/.gitattributes",
            ],
            cwd=repository,
        )
        return found.exit_code == 0 and bool(found.stdout.strip())

    def _require_lfs(self) -> None:
        """
        Check that Git LFS is installed before relying on it.

        Raises:
            SourceError: It is not, with how to install it.
        """
        if self.runner.exists("git-lfs") and self._git(["lfs", "version"]).success:
            return
        raise SourceError(
            "This repository stores files with Git LFS and git-lfs is not installed",
            details=f"Install it with: {install_hint('git-lfs', runner=self.runner)}. "
            "To deploy without those files, turn Git LFS off: "
            "noust app source set <domain> --lfs off",
        )

    def update_submodules(self, repository: Path, *, config: Sequence[str] = ()) -> None:
        """
        Check out the submodules a checkout declares, at the commits it records.

        Shallow when the application's source options are: a submodule whose
        server will not give a commit by name is fetched whole instead.

        Args:
            repository: The checkout.
            config: Settings passed to git with ``-c`` (the LFS filter).

        Raises:
            SourceError: A submodule cannot be fetched.
        """
        if not self._has_submodules(repository):
            return
        # A URL the repository changed since the clone is read again first.
        self._git(["submodule", "sync", "--recursive"], cwd=repository, config=config)
        base = ["submodule", "update", "--init", "--recursive", "--force"]
        shallow = self.options.shallow
        result = self._git(
            [*base, *(["--depth", "1"] if shallow else [])],
            cwd=repository,
            timeout=GIT_CLONE_TIMEOUT,
            config=config,
        )
        if not result.success and shallow:
            self.logger.debug("A submodule would not be fetched shallow; fetching it whole")
            result = self._git(base, cwd=repository, timeout=GIT_CLONE_TIMEOUT, config=config)
        if not result.success:
            raise self._git_failed(
                result, f"Fetching the submodules of {repository} failed", repository=repository
            )

    def _export_checked_out(
        self,
        repository: Path,
        commit: str,
        destination: Path,
        *,
        submodules: bool,
        lfs: bool,
    ) -> None:
        """
        Write a commit, with its submodules and LFS files, from a checkout of it.

        The cache is put on the commit (it is rebuilt from the branch on the
        next sync, so moving it costs nothing), the submodules are checked out
        and the LFS files smudged, and the tracked files are copied the way an
        in-place checkout is: a link is copied as a link and nothing is read
        through one.

        Args:
            repository: The cache.
            commit: The commit id.
            destination: Existing, empty directory.
            submodules: Check out and copy the submodules.
            lfs: Fetch the LFS files.

        Raises:
            SourceError: Git LFS is needed and absent, or git or tar fails.
        """
        config: tuple[str, ...] = ()
        if lfs:
            self._require_lfs()
            config = _LFS_FILTER
        self._ensure_safe_directory(repository)
        checkout = self._git(
            ["checkout", "--force", "--detach", commit],
            cwd=repository,
            timeout=GIT_NETWORK_TIMEOUT,
            config=config,
        )
        if not checkout.success:
            raise self._git_failed(
                checkout, f"Checking out {commit} to export it failed", repository=repository
            )
        if submodules:
            self.update_submodules(repository, config=config)
        listed = self._git(
            ["ls-files", "--cached", *(["--recurse-submodules"] if submodules else []), "-z"],
            cwd=repository,
        )
        if not listed.success:
            raise SourceError(
                f"Listing the files of {commit} failed", details=listed.stderr or listed.stdout
            )
        files = [
            name
            for name in dict.fromkeys(listed.stdout.split("\0"))
            if name and _copyable_from_tree(repository, name)
        ]
        self._copy_files(repository, destination, files)

    def export_worktree(self, repository: Path, destination: Path) -> list[str]:
        """
        Copy the tracked files of a checkout, as they are in it now, into a directory.

        What an in-place build sees: every file git tracks, with the changes
        made on the server and never committed, and without what git does not
        track (``node_modules``, build output). ``git ls-files`` names the
        files and ``tar`` copies them, both through the runner. The tree is
        untrusted, so nothing is read through a link found in it: a tracked
        link is copied as a link (as ``git archive`` does), and a tracked
        path whose parent directory is now a link is left out, since tar
        would read it wherever that link points.

        Args:
            repository: The checkout.
            destination: Existing, empty directory to write the files into.

        Returns:
            The tracked files that differ from the commit checked out
            (modified, added or deleted), sorted.

        Raises:
            SourceError: If git cannot list the files, or tar cannot copy them.
        """
        self._ensure_safe_directory(repository)
        listed = self._git(["ls-files", "--cached", "-z"], cwd=repository)
        if not listed.success:
            raise SourceError(
                f"Listing the files git tracks in {repository} failed", details=listed.stderr
            )
        changed = self._git(
            ["diff", "--name-only", "--no-renames", "-z", "HEAD", "--"], cwd=repository
        )
        if not changed.success:
            raise SourceError(
                f"Listing the uncommitted changes in {repository} failed", details=changed.stderr
            )
        tracked = dict.fromkeys(name for name in listed.stdout.split("\0") if name)
        files = [name for name in tracked if _copyable_from_tree(repository, name)]
        uncommitted = sorted({name for name in changed.stdout.split("\0") if name})
        self._copy_files(repository, destination, files)
        return uncommitted

    def _copy_files(self, repository: Path, destination: Path, files: Sequence[str]) -> None:
        """
        Copy named files of a checkout into a directory, with ``tar``.

        Args:
            repository: The checkout the paths are relative to.
            destination: Existing, empty directory.
            files: Paths already checked by :func:`_copyable_from_tree`.

        Raises:
            SourceError: If tar cannot copy or extract them.
        """
        if not files:
            return
        archive = destination.parent / f".{destination.name}.tar"
        try:
            create = self.runner.run(
                [
                    "tar",
                    "--create",
                    "--file",
                    str(archive),
                    "--directory",
                    str(repository),
                    "--null",
                    "--verbatim-files-from",
                    "--no-recursion",
                    "--files-from=-",
                ],
                input="\0".join(files) + "\0",
                timeout=GIT_CLONE_TIMEOUT,
            )
            if not create.success:
                raise SourceError(
                    f"Copying the files of {repository} failed",
                    details=create.stderr or create.stdout,
                )
            # Owned by whoever extracts, as a commit export is: the tree's
            # owners mean nothing to a build that runs as another account.
            extract = self.runner.run(
                ["tar", "-x", "--no-same-owner", "-f", str(archive), "-C", str(destination)],
                timeout=GIT_CLONE_TIMEOUT,
            )
            if not extract.success:
                raise SourceError(
                    f"Extracting the files of {repository} into {destination} failed",
                    details=extract.stderr or extract.stdout,
                )
        finally:
            self.fs.remove(archive, missing_ok=True)

    def remote_head(
        self,
        source: str,
        branch: str | None = None,
        *,
        timeout: int = GIT_NETWORK_TIMEOUT,
    ) -> RemoteHead:
        """
        Ask the remote which commit a branch points at, downloading nothing.

        ``git ls-remote`` reads the remote's refs and nothing else, so this is
        cheap enough to ask before every update whether there is anything new.

        Args:
            source: Git URL, optionally with ``#branch``.
            branch: Branch to ask about. None asks about the branch in the
                URL, or else the remote's default branch.
            timeout: Deadline in seconds for the one ``git ls-remote``. A
                caller that only wants to show whether there is anything new
                can ask for less than a deploy would wait.

        Returns:
            The branch and the full id of the commit it points at.

        Raises:
            SourceError: If the source is not a git URL, the branch does not
                exist on the remote, or the remote cannot be read (a refused
                credential gets the error that says how to grant access).
        """
        source_type, normalized = _validate_source_keeping_credentials(source)
        if source_type != "git":
            raise SourceError(
                f"Not a git source: {redact_git_text(source)}",
                details="Only a git remote has a branch head to compare with.",
            )
        if is_push_source(normalized):
            from noust.pushdeploy import source as push

            pushed_branch, pushed_commit = push.remote_head(normalized, branch, runner=self.runner)
            return RemoteHead(branch=pushed_branch, commit=pushed_commit)
        parsed = parse_git_url(normalized)
        branch = branch or parsed["branch"] or None
        bare, auth = split_url_credentials(normalized.split("#")[0])
        url = validate_git_remote_url(bare)

        if branch:
            safe_branch = validate_git_ref(branch)
            result = self._git(
                ["ls-remote", "--exit-code", "--", url, f"refs/heads/{safe_branch}"],
                timeout=timeout,
                auth=auth,
            )
            # --exit-code: 2 means the remote answered and has no such ref.
            if result.exit_code == 2:
                raise SourceError(
                    f"Branch {safe_branch} does not exist on {url}",
                    details="Check the branch name, or deploy another branch with --branch.",
                )
            if not result.success:
                raise self._git_failed(result, f"Cannot read the branches of {url}", url=url)
            for line in result.stdout.splitlines():
                commit, _, ref = line.partition("\t")
                if ref.strip() == f"refs/heads/{safe_branch}":
                    return RemoteHead(branch=safe_branch, commit=commit.strip())
            raise SourceError(
                f"Branch {safe_branch} does not exist on {url}",
                details=result.stdout.strip() or "git ls-remote answered nothing.",
            )

        result = self._git(["ls-remote", "--symref", "--", url, "HEAD"], timeout=timeout, auth=auth)
        if not result.success:
            raise self._git_failed(result, f"Cannot read the branches of {url}", url=url)
        default: str | None = None
        head: str | None = None
        for line in result.stdout.splitlines():
            left, _, ref = line.partition("\t")
            if ref.strip() != "HEAD":
                continue
            if left.startswith("ref: refs/heads/"):
                default = left.removeprefix("ref: refs/heads/").strip()
            else:
                head = left.strip()
        if default is None or head is None:
            raise SourceError(
                f"Cannot tell the default branch of {url}",
                details="Name the branch the application follows with --branch.",
            )
        return RemoteHead(branch=default, commit=head)

    def resolve_commit(self, repository: Path, commit: str) -> str:
        """
        Name the one commit an id means in a clone, fetching it when missing.

        The clone is asked first, so a commit that is already there costs no
        network. Otherwise a full id is fetched by name, which every forge
        allows, and failing that (or for an abbreviation, which only the
        client can expand) every branch and tag is fetched, with the rest of
        the history when the clone is shallow, and the id is asked again.

        Args:
            repository: A clone with an ``origin`` remote.
            commit: Full or abbreviated commit id.

        Returns:
            The full commit id.

        Raises:
            SourceError: If the id is not a hash, names more than one commit,
                names none, or the fetch fails.
        """
        wanted = validate_commit_id(commit)
        self._ensure_safe_directory(repository)

        found = self._lookup_commit(repository, wanted)
        if found is not None:
            return found

        if len(wanted) in _FULL_COMMIT_LENGTHS:
            by_name = self._git(
                ["fetch", "origin", wanted], cwd=repository, timeout=GIT_NETWORK_TIMEOUT
            )
            if by_name.success:
                found = self._lookup_commit(repository, wanted)
                if found is not None:
                    return found

        fetch = ["fetch"]
        if self._is_shallow(repository):
            fetch.append("--unshallow")
        fetch += ["--tags", "origin", "+refs/heads/*:refs/remotes/origin/*"]
        result = self._git(fetch, cwd=repository, timeout=GIT_CLONE_TIMEOUT)
        if not result.success:
            raise self._git_failed(
                result, f"Fetching the history to find {wanted} failed", repository=repository
            )

        found = self._lookup_commit(repository, wanted)
        if found is None:
            raise SourceError(
                f"Commit {wanted} does not exist in the repository",
                details="Check the id with 'git log'. A commit that only exists on a fork, "
                "or that a force push removed from every branch, cannot be deployed.",
            )
        return found

    def _lookup_commit(self, repository: Path, commit: str) -> str | None:
        """
        Expand a commit id the clone already has.

        Args:
            repository: The clone.
            commit: A validated commit id.

        Returns:
            The full id, or None when the clone does not have it.

        Raises:
            SourceError: If the abbreviation names more than one commit.
        """
        result = self._git(["rev-parse", "--verify", f"{commit}^{{commit}}"], cwd=repository)
        if result.success and result.stdout.strip():
            return result.stdout.strip().splitlines()[-1]
        if "ambiguous" in result.stderr.lower():
            raise SourceError(
                f"{commit} names more than one commit",
                details="Give more characters of the commit id.",
            )
        return None

    def resolve_tag(self, repository: Path, tag: str) -> str:
        """
        Name the commit a tag points at in a clone, fetching the tag when missing.

        The clone is asked first, so a tag it already has costs no network.
        An annotated tag is peeled: the answer is the commit it tags, never
        the tag object, because that is what is checked out and built.

        Args:
            repository: A clone with an ``origin`` remote.
            tag: The tag's name.

        Returns:
            The full id of the commit.

        Raises:
            SourceError: If the name is not a ref name, the remote has no such
                tag, or the fetch fails.
        """
        wanted = validate_tag_name(tag)
        self._ensure_safe_directory(repository)

        found = self._lookup_tag(repository, wanted)
        if found is not None:
            return found

        # Only that tag, by name: a clone made with --depth would otherwise
        # download every tag the remote has just to learn about one.
        fetched = self._git(
            ["fetch", "--no-tags", "origin", f"+refs/tags/{wanted}:refs/tags/{wanted}"],
            cwd=repository,
            timeout=GIT_NETWORK_TIMEOUT,
        )
        if fetched.success:
            found = self._lookup_tag(repository, wanted)
            if found is not None:
                return found
        elif "couldn't find remote ref" not in fetched.stderr.lower():
            raise self._git_failed(
                fetched, f"Fetching the tag {wanted} failed", repository=repository
            )
        raise SourceError(
            f"Tag {wanted} does not exist in the repository",
            details="Check the name with 'git tag' on a clone, or on the releases page of the "
            "repository. A tag that was deleted or moved on the remote cannot be deployed.",
        )

    def _lookup_tag(self, repository: Path, tag: str) -> str | None:
        """
        Read the commit a tag the clone already has points at.

        Args:
            repository: The clone.
            tag: A validated tag name.

        Returns:
            The full commit id, or None when the clone has no such tag.
        """
        result = self._git(
            ["rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"],
            cwd=repository,
            trust_tree=True,
        )
        if result.success and result.stdout.strip():
            return result.stdout.strip().splitlines()[-1]
        return None

    def tags_merged_into(self, repository: Path, commit: str) -> list[str]:
        """
        List the tags a commit contains: those on it and on its ancestors.

        What an application serving that commit has already deployed, as far
        as the clone knows: it only lists tags the clone has, and a clone
        learns a tag when a deploy fetches it.

        Args:
            repository: A clone.
            commit: Full or abbreviated commit id.

        Returns:
            The tag names; empty when the clone does not have the commit, which
            is not an error: nothing is known to be deployed.

        Raises:
            SourceError: If ``commit`` is not a commit id.
        """
        wanted = validate_commit_id(commit)
        result = self._git(["tag", "--merged", wanted], cwd=repository, trust_tree=True)
        if not result.success:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def file_at_commit(self, repository: Path, commit: str, relative: str) -> str | None:
        """
        Read one file as a commit has it, without touching the tree.

        ``cat-file blob`` and not ``show``: no textconv, no filter, nothing the
        checkout's configuration could make git run.

        Args:
            repository: A checkout or clone.
            commit: Full or abbreviated commit id.
            relative: The file's path in the repository.

        Returns:
            Its text, or None when the commit does not have it (or git cannot say).

        Raises:
            SourceError: If ``commit`` is not a commit id or the path is not
                a relative one inside the repository.
        """
        wanted = validate_commit_id(commit)
        parts = PurePosixPath(relative).parts
        if not parts or relative.startswith("/") or ".." in parts:
            raise SourceError(f"{relative!r} is not a path inside the repository")
        result = self._git(
            ["cat-file", "blob", f"{wanted}:{PurePosixPath(*parts)}"],
            cwd=repository,
            trust_tree=True,
        )
        return result.stdout if result.success else None

    def remote_tags(self, source: str, *, timeout: int = GIT_NETWORK_TIMEOUT) -> list[str]:
        """
        Ask the remote which tags it has, downloading nothing.

        Args:
            source: Git URL, optionally with ``#branch`` (ignored here).
            timeout: Deadline in seconds for the one ``git ls-remote``.

        Returns:
            The tag names, in the order the remote lists them. Empty for a
            remote with no tags.

        Raises:
            SourceError: If the source is not a git URL or the remote cannot
                be read (a refused credential gets the error that says how to
                grant access).
        """
        source_type, normalized = _validate_source_keeping_credentials(source)
        if source_type != "git":
            raise SourceError(
                f"Not a git source: {redact_git_text(source)}",
                details="Only a git remote has tags to follow.",
            )
        if is_push_source(normalized):
            from noust.pushdeploy import source as push

            return push.remote_tags(normalized, runner=self.runner)
        bare, auth = split_url_credentials(normalized.split("#")[0])
        url = validate_git_remote_url(bare)
        result = self._git(
            ["ls-remote", "--exit-code", "--", url, "refs/tags/*"], timeout=timeout, auth=auth
        )
        # --exit-code: 2 means the remote answered and has no such ref.
        if result.exit_code == 2:
            return []
        if not result.success:
            raise self._git_failed(result, f"Cannot read the tags of {url}", url=url)
        tags: list[str] = []
        for line in result.stdout.splitlines():
            _, _, ref = line.partition("\t")
            name = ref.strip().removeprefix("refs/tags/")
            # The peeled line of an annotated tag repeats its name.
            if name and not name.endswith("^{}"):
                tags.append(name)
        return tags

    def checkout_commit(self, path: Path, commit: str) -> str:
        """
        Put an in-place checkout on exactly one commit.

        The checkout is detached at the commit rather than moving the branch:
        a branch reset to an older commit would make the next ``git pull
        --rebase`` replay whatever that commit has that the remote branch does
        not. The branch that was checked out is remembered under
        :data:`FOLLOW_BRANCH_KEY`, and :meth:`pull` goes back to it, so the
        next plain update follows the branch again.

        Tracked files are rewritten to the commit (``--force``); untracked
        ones, the application's uploads among them, are left where they are.

        Args:
            path: The checkout.
            commit: Full or abbreviated commit id.

        Returns:
            The full commit id checked out.

        Raises:
            SourceError: If the path is not a checkout, the commit cannot be
                resolved, or the checkout fails.
        """
        if not (path / ".git").exists():
            raise SourceError(
                f"Not a Git repository: {path}",
                details="Only an application deployed from git can be put on a commit.",
            )
        full = self.resolve_commit(path, commit)

        # Only a checkout on a branch names one; one already detached by an
        # earlier rebuild keeps the branch that rebuild remembered.
        attached = self._git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=path)
        if attached.success and attached.stdout.strip():
            self._git(["config", FOLLOW_BRANCH_KEY, attached.stdout.strip()], cwd=path)
            # Not an error when it was never there: git says so with a status and nothing else.
            self._git(["config", "--unset", LEGACY_FOLLOW_BRANCH_KEY], cwd=path)

        result = self._git(["checkout", "--force", "--detach", full], cwd=path)
        if not result.success:
            raise SourceError(f"Git checkout of {full[:7]} failed", details=result.stderr)
        return full

    def adopt_branch_key(self, path: Path) -> bool:
        """
        Move the branch a checkout remembers to the key it has since 4.0.

        Args:
            path: The checkout.

        Returns:
            True when the old key was there and the new one holds its value now. A checkout
            that never remembered a branch, or already has the new key, is left alone.
        """
        if not (path / ".git").exists():
            return False
        old = self._git(["config", "--get", LEGACY_FOLLOW_BRANCH_KEY], cwd=path, trust_tree=True)
        branch = old.stdout.strip() if old.success else ""
        if not branch:
            return False
        current = self._git(["config", "--get", FOLLOW_BRANCH_KEY], cwd=path, trust_tree=True)
        if not (current.success and current.stdout.strip()):
            if not self._git(["config", FOLLOW_BRANCH_KEY, branch], cwd=path).success:
                return False
        self._git(["config", "--unset", LEGACY_FOLLOW_BRANCH_KEY], cwd=path)
        return True

    def _followed_branch(self, path: Path) -> str | None:
        """
        Name the branch a detached checkout goes back to.

        Args:
            path: The checkout.

        Returns:
            The branch :meth:`checkout_commit` remembered, else the remote's
            default branch, else None.
        """
        for key in (FOLLOW_BRANCH_KEY, LEGACY_FOLLOW_BRANCH_KEY):
            remembered = self._git(["config", "--get", key], cwd=path, trust_tree=True)
            if remembered.success and remembered.stdout.strip():
                return remembered.stdout.strip()
        default = self._git(
            ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=path, trust_tree=True
        )
        name = default.stdout.strip() if default.success else ""
        return name.removeprefix("origin/") or None

    def _is_detached(self, path: Path) -> bool:
        """
        Report whether a checkout is on a commit rather than a branch.

        Args:
            path: The checkout.

        Returns:
            True when HEAD is detached.
        """
        return not self._git(["symbolic-ref", "--quiet", "HEAD"], cwd=path).success

    def clone_git(
        self,
        url: str,
        destination: Path,
        branch: str | None = None,
        depth: int | None = None,
        recursive: bool | None = None,
        lfs: bool | None = None,
    ) -> bool:
        """
        Clone a Git repository.

        Args:
            url: Git repository URL.
            destination: Destination directory.
            branch: Branch to checkout.
            depth: Clone depth (0 for full history); None takes it from the
                application's source options.
            recursive: Initialize submodules; None takes it from the
                application's source options.
            lfs: Fetch the Git LFS files; None takes it from the application's
                source options, False never does (an inspection reads text).

        Returns:
            True if clone was successful.

        Raises:
            SourceError: If the URL or branch is unsafe, or the clone fails.
            SSHError: If SSH authentication is not properly configured.
        """
        if not self.is_installed():
            raise SourceError(
                "Git is not installed",
                details=f"Install it with: {install_hint('git', runner=self.runner)}",
            )

        # Parse URL for branch if specified with #
        parsed = parse_git_url(url)
        if parsed["branch"] and not branch:
            branch = parsed["branch"]
            url = url.split("#")[0]

        bare, auth = split_url_credentials(url)
        safe_url = validate_git_remote_url(bare)
        safe_branch = validate_git_ref(branch) if branch else None

        # Validate SSH setup for SSH URLs
        self._ensure_ssh(safe_url)

        if depth is None or recursive is None:
            options = self.options
            if depth is None:
                depth = 1 if options.shallow else 0
            if recursive is None:
                recursive = options.submodules

        # Build clone command
        cmd = ["clone"]

        if depth > 0:
            cmd.extend(["--depth", str(int(depth))])

        if safe_branch:
            cmd.extend(["--branch", safe_branch])

        if recursive:
            cmd.append("--recursive")
            if depth > 0:
                cmd.append("--shallow-submodules")

        # "--" keeps git from reading the URL or the destination as options.
        cmd.extend(["--", safe_url, str(destination)])

        self.logger.debug(f"Cloning: {safe_url}")
        result = self._git(cmd, timeout=GIT_CLONE_TIMEOUT, auth=auth)

        if not result.success:
            raise self._git_failed(result, f"Git clone failed: {safe_url}", url=safe_url)

        self._remember_auth(destination, auth, safe_url)
        if lfs is not False and self._lfs_wanted(destination, None, self.options.lfs):
            self._require_lfs()
            pulled = self._git(
                ["lfs", "pull"], cwd=destination, timeout=GIT_CLONE_TIMEOUT, config=_LFS_FILTER
            )
            if not pulled.success:
                raise self._git_failed(pulled, "Fetching the Git LFS files failed", url=safe_url)
        return True

    def sparse_clone(
        self,
        source: str,
        destination: Path,
        *,
        branch: str | None = None,
        patterns: Sequence[str],
    ) -> bool:
        """
        Check out a handful of files of a branch's tip, and nothing else.

        What repository inspection needs instead of a clone: one commit
        (``--depth 1``), its trees but no file contents (``--filter=blob:none``),
        and then only the blobs the sparse patterns name, fetched by the
        checkout. A repository of hundreds of megabytes costs its tree
        listing and a few kilobytes of ``package.json``.

        ``--sparse`` is not passed to the clone: with ``--no-checkout`` it
        would only initialise cone mode, which ``sparse-checkout set
        --no-cone`` then replaces. Checked against git 2.34 (Ubuntu 22.04),
        2.39 (Debian 12) and 2.43.

        Args:
            source: Git URL, optionally with ``#branch``.
            destination: Directory to create the checkout in; must not exist.
            branch: Branch or tag to check out; ``#branch`` in the URL when
                omitted, and the repository default when neither names one.
            patterns: Non-cone sparse-checkout patterns, each anchored at the
                root with a leading ``/``.

        Returns:
            True when the sparse checkout is in place; False when this git
            cannot do one (an option it does not know, a sparse step that
            fails), so the caller can fall back to a shallow clone.

        Raises:
            SourceError: If the source or branch is unsafe, a pattern is not
                anchored, or the remote refused or could not be reached; those
                would fail a full clone just the same.
        """
        source_type, normalized = _validate_source_keeping_credentials(source)
        if source_type != "git":
            raise SourceError(
                f"Not a git source: {redact_git_text(source)}",
                details="Only a git remote can be checked out sparsely.",
            )
        bare, auth = split_url_credentials(normalized.split("#")[0])
        url = validate_git_remote_url(bare)
        ref = branch or parse_git_url(normalized)["branch"] or None
        branch_args = ["--branch", validate_git_ref(ref)] if ref else []
        for pattern in patterns:
            # Anchored patterns can never be read as an option, and never
            # match a file deeper in the tree than the caller meant.
            if not pattern.startswith("/") or "\n" in pattern:
                raise SourceError(f"Not an anchored sparse-checkout pattern: {pattern!r}")

        self._ensure_ssh(url)

        result = self._git(
            [
                "clone",
                "--filter=blob:none",
                "--depth",
                "1",
                "--no-checkout",
                *branch_args,
                "--",
                url,
                str(destination),
            ],
            timeout=GIT_NETWORK_TIMEOUT,
            auth=auth,
        )
        if result.exit_code == _GIT_USAGE_ERROR:
            self.logger.debug(f"git cannot clone without blobs: {result.stderr.strip()}")
            return False
        if not result.success:
            raise self._git_failed(result, f"Git clone failed: {url}", url=url)
        self._remember_auth(destination, auth, url)

        result = self._git(["sparse-checkout", "set", "--no-cone", *patterns], cwd=destination)
        if not result.success:
            self.logger.debug(f"git cannot check out sparsely: {result.stderr.strip()}")
            return False

        # The checkout is what fetches the blobs the patterns kept, so it is
        # a network command and can be refused credentials like the clone.
        result = self._git(["checkout", "-q"], cwd=destination, timeout=GIT_NETWORK_TIMEOUT)
        if not result.success:
            if is_git_auth_failure(f"{result.stderr}\n{result.stdout}"):
                raise git_auth_error(url, result)
            self.logger.debug(f"Sparse checkout failed: {result.stderr.strip()}")
            return False
        return True

    def list_files(self, repository: Path) -> list[str]:
        """
        Name every file of the checked-out commit, without reading one.

        In a blobless clone the trees are local and the file contents are
        not, so this answers what the repository holds at no network cost,
        whatever the sparse checkout left out.

        Args:
            repository: A clone.

        Returns:
            Paths relative to the repository root, POSIX separators.

        Raises:
            SourceError: If git cannot list the commit.
        """
        result = self._git(["ls-tree", "-r", "-z", "--name-only", "HEAD"], cwd=repository)
        if not result.success:
            raise SourceError(f"Cannot list the files of {repository}", details=result.stderr)
        return [name for name in result.stdout.split("\0") if name]

    def _ensure_safe_directory(self, path: Path) -> None:
        """
        Ensure a directory is marked as safe for Git operations.

        This handles the "dubious ownership" error that occurs when Git
        is run as root on a repository owned by another user.

        Args:
            path: Repository path to mark as safe.
        """
        # Check if already in safe.directory
        result = self._git(["config", "--global", "--get-all", "safe.directory"])
        if result.success:
            safe_dirs = result.stdout.strip().split("\n")
            if str(path) in safe_dirs or "*" in safe_dirs:
                return

        # Add to safe.directory
        self.logger.debug(f"Adding to Git safe.directory: {path}")
        self._git(["config", "--global", "--add", "safe.directory", str(path)])

    def pull(self, path: Path, branch: str | None = None) -> bool:
        """
        Pull latest changes in a Git repository, with its submodules and LFS files.

        Args:
            path: Repository path.
            branch: Branch to pull.

        Returns:
            True if pull was successful.

        Raises:
            SourceError: If the path is not a repository, the branch name is
                unsafe, the pull fails, or a submodule or an LFS file cannot be
                fetched.
        """
        pulled = self._pull_branch(path, branch)
        self._finish_checkout(path)
        return pulled

    def _finish_checkout(self, path: Path) -> None:
        """
        Bring the submodules and the Git LFS files of a checkout up to date.

        What the application's source options ask for, after the branch moved:
        the submodules at the commits it now records, and the LFS files its
        ``.gitattributes`` routes through LFS (or all, or none).

        Args:
            path: The checkout.

        Raises:
            SourceError: A submodule or an LFS file cannot be fetched, or LFS
                is needed and not installed.
        """
        options = self.options
        if options.submodules:
            self.update_submodules(path)
        if self._lfs_wanted(path, None, options.lfs):
            self._require_lfs()
            pulled = self._git(
                ["lfs", "pull"], cwd=path, timeout=GIT_CLONE_TIMEOUT, config=_LFS_FILTER
            )
            if not pulled.success:
                raise self._git_failed(pulled, "Fetching the Git LFS files failed", repository=path)

    def _pull_branch(self, path: Path, branch: str | None = None) -> bool:
        """
        Pull latest changes in a Git repository.

        Handles common git errors:
        - Unstaged/uncommitted changes (stash and restore)
        - Dubious ownership (safe.directory)
        - Divergent branches (fetch + reset)
        - Merge conflicts (reset to remote)

        Args:
            path: Repository path.
            branch: Branch to pull.

        Returns:
            True if pull was successful.

        Raises:
            SourceError: If the path is not a repository, the branch name is
                unsafe, or the pull fails.
        """
        if not (path / ".git").exists():
            raise SourceError(f"Not a Git repository: {path}")

        safe_branch = validate_git_ref(branch) if branch else None

        # Ensure directory is marked as safe (handles dubious ownership)
        self._ensure_safe_directory(path)

        # A checkout that a rebuild put on one commit is detached, and
        # `pull` on a detached HEAD has no branch to follow: go back to the
        # one the rebuild left, so a plain update follows the branch again.
        if safe_branch is None and self._is_detached(path):
            followed = self._followed_branch(path)
            if followed is None:
                raise SourceError(
                    f"{path} is on a single commit and names no branch to go back to",
                    details="Name the branch to follow: noust update <domain> --branch <name>",
                )
            safe_branch = validate_git_ref(followed)

        # Check for local changes that would prevent pull
        has_changes = self._has_local_changes(path)
        stashed = False
        force_reset_used = False

        if has_changes:
            self.logger.debug("Local changes detected, stashing...")
            result = self._git(["stash", "push", "-m", "noust-auto-stash-before-update"], cwd=path)
            if result.success and "No local changes" not in result.stdout:
                stashed = True
                self.logger.debug("Changes stashed successfully")

        try:
            # Checkout branch if specified
            if safe_branch:
                result = self._git(["checkout", safe_branch], cwd=path)
                if not result.success:
                    # Neither a local branch nor a remote-tracking one: in a
                    # single-branch clone the remote has it and the clone
                    # never asked (see _fetch_branch).
                    fetched = self._fetch_branch(path, safe_branch)
                    if not fetched.success:
                        raise self._git_failed(
                            fetched, f"Git fetch of {safe_branch} failed", repository=path
                        )
                    result = self._git(
                        ["checkout", "--track", "-B", safe_branch, f"origin/{safe_branch}"],
                        cwd=path,
                    )
                    if not result.success:
                        raise SourceError(
                            f"Failed to checkout branch: {safe_branch}", details=result.stderr
                        )

            # Try regular pull first
            result = self._git(["pull", "--rebase"], cwd=path, timeout=GIT_NETWORK_TIMEOUT)

            if not result.success:
                # A refused credential is not a diverged branch: resetting
                # would fetch, be refused again, and hide the first answer.
                if is_git_auth_failure(result.stderr):
                    raise self._git_failed(result, "Git pull failed", repository=path)

                # Analyze the error and try to recover
                error_msg = result.stderr.lower()

                if "unstaged changes" in error_msg or "uncommitted changes" in error_msg:
                    # This shouldn't happen if stash worked, but handle it anyway
                    self.logger.debug("Uncommitted changes blocking pull, forcing reset...")
                    force_reset_used = True
                    return self._force_pull_with_reset(path, safe_branch)

                elif "divergent branches" in error_msg or "need to specify" in error_msg:
                    # Divergent history - fetch and reset to remote
                    self.logger.debug("Divergent branches detected, resetting to remote...")
                    force_reset_used = True
                    return self._force_pull_with_reset(path, safe_branch)

                elif "conflict" in error_msg:
                    # Merge/rebase conflict - abort and reset
                    self.logger.debug("Conflict detected, aborting rebase and resetting...")
                    self._git(["rebase", "--abort"], cwd=path)
                    force_reset_used = True
                    return self._force_pull_with_reset(path, safe_branch)

                elif "refusing to merge unrelated histories" in error_msg:
                    # Unrelated histories - force reset
                    self.logger.debug("Unrelated histories, forcing reset...")
                    force_reset_used = True
                    return self._force_pull_with_reset(path, safe_branch)

                else:
                    # Unknown error, try force reset as last resort
                    self.logger.debug(f"Pull failed with: {result.stderr}")
                    force_reset_used = True
                    return self._force_pull_with_reset(path, safe_branch)

            return True

        finally:
            # Handle stashed changes
            if stashed:
                if force_reset_used:
                    # After a force reset, the stash is based on the old commit
                    # and will likely have conflicts. Drop it to avoid issues.
                    self.logger.debug("Force reset was used, dropping incompatible stash...")
                    self._git(["stash", "drop"], cwd=path)
                else:
                    # Normal pull succeeded, try to restore stash
                    self.logger.debug("Restoring stashed changes...")
                    pop_result = self._git(["stash", "pop"], cwd=path)
                    if not pop_result.success:
                        # Stash pop failed (likely conflicts), leave stash for manual handling
                        self.logger.debug(
                            "Could not auto-restore stashed changes (may have conflicts)"
                        )
                        self.logger.debug(
                            "Stashed changes preserved - run 'git stash pop' manually if needed"
                        )

    def _has_local_changes(self, path: Path) -> bool:
        """
        Check if repository has local changes (staged or unstaged).

        Args:
            path: Repository path.

        Returns:
            True if there are local changes.
        """
        # Check for staged and unstaged changes
        result = self._git(["status", "--porcelain"], cwd=path)
        if result.success and result.stdout.strip():
            return True
        return False

    def _force_pull_with_reset(self, path: Path, branch: str | None = None) -> bool:
        """
        Force pull by fetching and resetting to remote.

        This is a more aggressive approach when normal pull fails. Tracked
        files are rewritten; untracked ones, ignored or not, are left exactly
        where they are.

        Args:
            path: Repository path.
            branch: Target branch, already validated.

        Returns:
            True if successful.

        Raises:
            SourceError: If the fetch or the reset fails.
        """
        # Fetch all from remote
        result = self._git(["fetch", "--all"], cwd=path, timeout=GIT_NETWORK_TIMEOUT)
        if not result.success:
            raise self._git_failed(result, "Git fetch failed", repository=path)

        # Determine target reference
        if branch:
            target_ref = f"origin/{branch}"
        else:
            # Get current branch
            result = self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path)
            current_branch = result.stdout.strip() if result.success else "main"
            target_ref = f"origin/{current_branch}"

        # reset --hard rewrites tracked files only. There is deliberately no
        # `git clean` after it: `clean -fd` deletes every untracked file that
        # is not ignored, which in an in-place application is its uploads, a
        # hand-written .env the repository does not ignore, and whatever else
        # it wrote into its own tree (see _force_update_git).
        result = self._git(["reset", "--hard", target_ref], cwd=path)
        if not result.success:
            raise SourceError("Git reset failed", details=result.stderr)

        return True

    def download_archive(self, url: str, destination: Path) -> bool:
        """
        Download and extract an archive, verifying its checksum first.

        The archive is never trusted: see :func:`extract_archive` for the checks
        applied to every member. When the source URL carries a checksum
        fragment (see :func:`split_archive_checksum`), the download is hashed
        and compared against it before a single member is extracted.

        Args:
            url: Archive URL. Must be http(s), optionally with a ``#sha256=``
                or ``#checksum=`` fragment.
            destination: Destination directory.

        Returns:
            True if download and extraction was successful.

        Raises:
            SourceError: If the URL or its checksum fragment is malformed, the
                transfer fails, the checksum cannot be obtained, the archive
                does not match it, or the archive contains an unsafe member.
        """
        # Parsed before anything is downloaded, so a malformed fragment fails
        # the deploy immediately rather than after a wasted transfer.
        bare_url, expected = split_archive_checksum(url)
        safe_url = validate_archive_url(bare_url)
        archive_format = detect_archive_format(urlparse(safe_url).path)

        self.fs.make_dir(destination, parents=True)
        if not _writes_directly(self.fs):
            # A rehearsal does not pull a gigabyte off the network to unpack it
            # into a directory it was not allowed to create.
            self.logger.debug(
                f"Would download and extract: {redact_git_text(safe_url)} -> {destination}"
            )
            return True

        self.logger.debug(f"Downloading: {redact_git_text(safe_url)}")

        with tempfile.TemporaryDirectory(prefix="noust-source-") as workdir:
            archive = Path(workdir) / "archive"
            _download_to_file(safe_url, archive)
            if expected is not None:
                self._verify_archive_checksum(archive, safe_url, expected)
            extract_archive(archive, destination, archive_format=archive_format, fs=self.fs)

        self._flatten_single_directory(destination)
        return True

    def _verify_archive_checksum(self, archive: Path, url: str, expected: ArchiveChecksum) -> None:
        """
        Verify a downloaded archive against the checksum its source URL named.

        Args:
            archive: The downloaded file, not yet extracted.
            url: The archive URL, without its fragment, for the error message.
            expected: The parsed checksum expectation.

        Raises:
            SourceError: If the expected checksum cannot be obtained, or the
                archive's own digest does not match it.
        """
        if expected.digest is not None:
            digest, source_desc = expected.digest, "the source URL"
        elif expected.url is not None:
            digest = _fetch_checksum_digest(expected.url, expected.algorithm)
            source_desc = redact_git_text(expected.url)
        else:
            # split_archive_checksum never returns an expectation with neither
            # a digest nor a URL; this guards the invariant for mypy and for
            # whoever changes that function next.
            raise SourceError("Archive checksum expectation has no digest and no URL")

        actual = _hash_file(archive, expected.algorithm)
        if actual != digest:
            raise SourceError(
                f"Checksum mismatch for {redact_git_text(url)}",
                details=(
                    f"Expected {expected.algorithm}: {digest} (from {source_desc})\n"
                    f"Actual {expected.algorithm}:   {actual}\n"
                    "The download is not what was published; nothing was extracted. "
                    "Retry later: a new release may have been published between the "
                    "two downloads."
                ),
            )
        self.logger.substep(f"Checksum verified ({expected.algorithm})")

    def _flatten_single_directory(self, destination: Path) -> None:
        """
        Move contents up when an archive wrapped everything in one directory.

        Args:
            destination: Directory that was just extracted into.

        Raises:
            SourceError: If the contents cannot be moved.
        """
        flatten_single_directory(destination, self.fs)

    def copy_local(self, source: Path, destination: Path) -> bool:
        """
        Copy a local directory.

        Args:
            source: Source directory.
            destination: Destination directory.

        Returns:
            True if copy was successful.

        Raises:
            SourceError: If copy fails.
        """
        if not source.exists():
            raise SourceError(f"Source path does not exist: {source}")

        if not source.is_dir():
            raise SourceError(f"Source is not a directory: {source}")

        self.fs.make_dir(destination, parents=True)
        if not _writes_directly(self.fs):
            self.logger.debug(f"Would copy: {source} -> {destination}")
            return True

        self.logger.debug(f"Copying: {source} -> {destination}")

        try:
            # Not fs.copy_tree: the seam copies everything, and a deployment
            # that drags .git, node_modules and .venv along is both enormous and
            # wrong. The ignore list is the point of this call, so the copy
            # stays here behind the check above rather than losing it.
            shutil.copytree(
                source,
                destination,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(
                    ".git",
                    "node_modules",
                    "__pycache__",
                    ".venv",
                    "venv",
                    ".env.local",
                ),
            )
            return True
        except (OSError, shutil.Error) as exc:
            raise SourceError(f"Copy failed: {source} -> {destination}", details=str(exc)) from exc

    def get_repo_info(self, path: Path) -> dict:
        """
        Get information about a Git repository.

        Args:
            path: Repository path.

        Returns:
            Dictionary with repository information. ``detached`` is True when
            the checkout is on a commit rather than a branch; ``branch`` then
            names the branch it goes back to, not one it is on.
        """
        info: dict[str, Any] = {
            "is_git": False,
            "branch": None,
            "detached": False,
            "remote": None,
            "commit": None,
            "dirty": False,
        }

        if not (path / ".git").exists():
            return info

        info["is_git"] = True

        # Get current branch
        result = self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path, trust_tree=True)
        if result.success:
            info["branch"] = result.stdout.strip()
        if info["branch"] == "HEAD":
            # Detached on one commit by a rebuild: what it follows is the
            # branch the next update returns to, not the word HEAD.
            info["detached"] = True
            info["branch"] = self._followed_branch(path)

        # Get remote URL
        result = self._git(["config", "--get", "remote.origin.url"], cwd=path, trust_tree=True)
        if result.success:
            info["remote"] = result.stdout.strip()

        # Get current commit
        result = self._git(["rev-parse", "--short", "HEAD"], cwd=path, trust_tree=True)
        if result.success:
            info["commit"] = result.stdout.strip()

        # Check if dirty
        result = self._git(["status", "--porcelain"], cwd=path, trust_tree=True)
        if result.success:
            info["dirty"] = bool(result.stdout.strip())

        return info
