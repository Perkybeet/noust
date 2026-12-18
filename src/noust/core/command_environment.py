# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What environment a command is started with, when it reads a file somebody else wrote.

``docker compose`` fills ``${NAME}`` in a Compose document, and reads ``secrets: {x: {environment:
NAME}}``, from the environment of the process that runs it, and the runner hands a command the
whole environment of Noust's own process. A repository's file could therefore name any variable of
that process (a token, the sealing key, the data directory, a cloud key somebody exported in the
shell that started the service) and have its value put into a container or an image. Every command
that reads such a file, ``docker compose`` and the ways of building an image, is started with a
**closed list** of what Docker and Compose themselves read (:data:`STACK_ENV_ALLOW`), decided in one
place that the runner goes through, so no caller can forget. What the caller passes on purpose
(``env=``) stays, and the variables of a stack are the ones of its ``.env``, which Compose reads
beside the file.

A list that names what to drop (everything that starts with ``NOUST_``) loses to the next secret that
does not: this one names what is needed, and a variable nobody thought of does not arrive.

Kept beside :mod:`noust.core.runner`, which does not grow.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping, Sequence

#: The ``docker`` subcommands whose input is a file somebody else wrote and which fill ``${NAME}``
#: from their environment: Compose, and the ways of building an image.
_FILE_READING_SUBCOMMANDS = frozenset({"compose", "build", "buildx", "builder"})

#: What a command that reads a file of a stack is started with, from the environment of this process,
#: and why each is there (names are case sensitive, ``*`` globs allowed):
#:
#: - Where the programs are and who runs them: ``PATH`` (``docker`` finds its plugins and credential
#:   helpers through it), ``HOME`` (``~/.docker/config.json`` holds the logins to private registries),
#:   ``USER``, ``LOGNAME`` and ``TMPDIR``.
#: - The language and the clock, which change what a message says and when a certificate is valid:
#:   ``LANG``, ``LANGUAGE``, ``LC_*`` and ``TZ``.
#: - The proxy a network needs to reach a registry and the certificates it is trusted with, in both
#:   spellings (Go reads the lower case first): ``*_proxy``, ``SSL_CERT_FILE``, ``SSL_CERT_DIR``.
#: - Where the credential helpers keep what they open (``docker-credential-pass``, the secret service):
#:   ``XDG_*``, ``GNUPGHOME``, ``PASSWORD_STORE_DIR``, ``DBUS_SESSION_BUS_ADDRESS``. They are places, not
#:   secrets.
#: - What Docker's client, Compose, buildx and BuildKit read to know which engine to talk to and how:
#:   the documented ``DOCKER_*`` names (not a prefix: ``DOCKER_PASSWORD`` and ``DOCKERHUB_TOKEN`` are a
#:   person's, and are nobody else's to read) and the ``COMPOSE_*``, ``BUILDX_*`` and ``BUILDKIT_*``
#:   families, which name no secret.
#:
#: Not here, on purpose: ``SSH_AUTH_SOCK`` (a build asking for ``ssh: default`` would be given the
#: keys that whoever started Noust has loaded), ``SHELL``, ``NOUST_*`` and whatever a shell exported.
STACK_ENV_ALLOW: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "LANG",
    "LANGUAGE",
    "LC_*",
    "TZ",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "GNUPGHOME",
    "PASSWORD_STORE_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "DOCKER_API_VERSION",
    "DOCKER_BUILDKIT",
    "DOCKER_CERT_PATH",
    "DOCKER_CLI_*",
    "DOCKER_CONFIG",
    "DOCKER_CONTENT_TRUST",
    "DOCKER_CONTENT_TRUST_SERVER",
    "DOCKER_CONTEXT",
    "DOCKER_CUSTOM_HEADERS",
    "DOCKER_DEFAULT_PLATFORM",
    "DOCKER_HIDE_LEGACY_COMMANDS",
    "DOCKER_HOST",
    "DOCKER_TLS",
    "DOCKER_TLS_VERIFY",
    "COMPOSE_*",
    "BUILDX_*",
    "BUILDKIT_*",
)

#: What of that does not arrive: which file a stack is made of is said by the command (``-f``), and one that
#: says none means to read none (:mod:`noust.core.docker.by_name`).
STACK_ENV_DENY = frozenset({"COMPOSE_FILE"})

#: What changes the code a dynamically linked program runs before its ``main``: read by the loader
#: and the C library, which ignore them only in a setuid program. A program Noust starts as root
#: never gets them from somebody else, or a variable of an application runs code as root.
LOADER_ENV: tuple[str, ...] = (
    "LD_*",
    "GCONV_PATH",
    "GETCONF_DIR",
    "GLIBC_TUNABLES",
    "HOSTALIASES",
    "LOCALDOMAIN",
    "LOCPATH",
    "MALLOC_*",
    "NIS_PATH",
    "NLSPATH",
    "RESOLV_HOST_CONF",
    "RES_OPTIONS",
    "TMPDIR",
    "TZDIR",
)

#: What of :data:`STACK_ENV_ALLOW` decides, for a ``docker`` run as root, which program it runs, which
#: files it trusts or which engine it talks to: where its configuration is (and with it its plugins
#: and credential helpers), the ``PATH`` it finds a helper on, the keys a helper reads, a certificate
#: store. The rest of the list (proxies, ``COMPOSE_*``, ``BUILDKIT_*``, the platform, the language)
#: changes how a build goes, not who runs what, and a build is still given it.
ROOT_DOCKER_DENY: tuple[str, ...] = (
    "PATH",
    "HOME",
    "XDG_*",
    "GNUPGHOME",
    "PASSWORD_STORE_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "DOCKER_CONFIG",
    "DOCKER_CONTEXT",
    "DOCKER_HOST",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CLI_*",
    "BUILDX_CONFIG",
    "BUILDX_BUILDER",
)


def matches(name: str, patterns: Sequence[str]) -> bool:
    """
    Tell whether a variable's name is one of a list.

    Args:
        name: The name.
        patterns: Names, ``*`` globs allowed; case sensitive.

    Returns:
        True when one matches.
    """
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def for_docker_as_root(variables: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """
    Keep from an application's variables what a program run as root may be started with.

    ``docker compose`` runs as root and is given the variables only an application's build gets,
    to fill the file in; Railpack reads a repository as root with them. A name of
    :data:`ROOT_DOCKER_DENY` would decide, from the application, which program Docker runs and
    which engine it talks to, and one of :data:`LOADER_ENV` what a program loads: both are root's.
    An empty value is kept whatever its name (it is how a name the build must not see is hidden
    from Compose, which would fill it from the file) and does neither.

    Args:
        variables: The application's variables.

    Returns:
        What may go, and the names left out.
    """
    kept: dict[str, str] = {}
    left: list[str] = []
    for name, value in variables.items():
        if value and matches(name, (*LOADER_ENV, *ROOT_DOCKER_DENY)):
            left.append(name)
        else:
            kept[name] = value
    return kept, left


#: The options of ``docker`` itself that take a value, so what follows one is not the subcommand.
_DOCKER_VALUE_OPTIONS = frozenset(
    {
        "-H",
        "--host",
        "-c",
        "--context",
        "--config",
        "-l",
        "--log-level",
        "--tlscacert",
        "--tlscert",
        "--tlskey",
    }
)


def reads_a_file_of_a_stack(argv: Sequence[str]) -> bool:
    """
    Tell whether a command reads a file somebody else wrote and fills it in from its environment.

    Args:
        argv: The command.

    Returns:
        True for ``docker compose ...``, ``docker-compose``, and ``docker build``, ``buildx``,
        ``builder`` and ``image build``, whatever options of ``docker`` come before the subcommand.
    """
    if not argv:
        return False
    program = os.path.basename(argv[0])
    if program == "docker-compose":
        return True
    if program != "docker":
        return False
    words = iter(argv[1:])
    for word in words:
        if word in _DOCKER_VALUE_OPTIONS:
            next(words, None)
            continue
        if word.startswith("-"):
            continue
        if word in _FILE_READING_SUBCOMMANDS:
            return True
        if word == "image":
            return next(words, "") == "build"
        return False
    return False


def command_environment(
    argv: Sequence[str],
    base: Mapping[str, str],
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """
    Compose the environment a command is started with.

    Args:
        argv: The command.
        base: What it would inherit: this process's environment, or the allowed part of it.
        extra: What the caller adds on purpose; it wins over everything, even a name like Noust's.

    Returns:
        The environment: only :data:`STACK_ENV_ALLOW` of ``base`` when the command reads a file of
        a stack (:func:`reads_a_file_of_a_stack`), all of it for any other; plus ``extra``.
    """
    composed = dict(base)
    if reads_a_file_of_a_stack(argv):
        composed = {
            name: value
            for name, value in composed.items()
            if name not in STACK_ENV_DENY and matches(name, STACK_ENV_ALLOW)
        }
    if extra:
        composed.update(extra)
    return composed


def switched(
    prefix: Sequence[str],
    argv: Sequence[str],
    environment: Mapping[str, str],
    *,
    root_path: str | None = None,
) -> tuple[list[str], dict[str, str]]:
    """
    Run a command as another account without the switch reading what its environment says.

    The program that switches (``runuser``) is root until it has: the loader reads what
    :data:`LOADER_ENV` names before it does, and the program itself is found on the ``PATH`` it is
    started with. Those are taken out and set again by ``env``, which runs as the account, so the
    command gets its whole environment and root none of it.

    Args:
        prefix: What switches, the command following it (``runuser -u ACCOUNT --``).
        argv: The command.
        environment: Its environment.
        root_path: The ``PATH`` the switch itself is found on (Noust's own); a different one in
            ``environment`` is set again after the switch.

    Returns:
        The argv to start, and the environment to start it with.
    """
    moved = [k for k in environment if matches(k, LOADER_ENV)]
    if "PATH" in environment and environment["PATH"] != root_path:
        moved.append("PATH")
    kept = {k: v for k, v in environment.items() if k not in moved}
    if root_path is not None and "PATH" in moved:
        kept["PATH"] = root_path
    again = [f"{k}={environment[k]}" for k in moved]
    return [*prefix, *(["env", *again] if again else []), *argv], kept
