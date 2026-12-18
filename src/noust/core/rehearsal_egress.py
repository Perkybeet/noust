# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The one door every HTTP request of Noust leaves by, shut to changes while a rehearsal runs.

A rehearsal (a plan, ``--dry-run``) rehearses the runner and the filesystem, and a request to a service
outside the server is neither: a notifier, a code host, a cloud provider or another Noust is asked over
HTTP. So the request itself is judged, in one place, before it is sent: :func:`admit`. In a rehearsal a
request that reads (``GET``, ``HEAD``, ``OPTIONS``) goes out, and one that would change something is not
sent; the rehearsal is told what it would have done ("Would send a POST request to api.example.com"),
and the caller gets :class:`WithheldInRehearsal`, a :class:`~noust.core.exceptions.NoustError`, so a
client that does not expect it stops loudly instead of reporting a delivery that never happened.

Some services are read by ``POST`` (a token exchange, a search, a language model). Each such request is
declared at its call with :func:`reading` and a key of :data:`READS_BY_POST`, a closed list with the
reason each one changes nothing there; a renewal that spends a credential is not one of them, it is a
step done for real (:mod:`noust.core.beyond_rehearsal`).

Every client reaches the door the same way: an opener built by :func:`build_opener` (the urllib handler
:class:`RehearsalGate` runs before each request, a redirect included), :func:`urlopen` in place of
urllib's, or a call to :func:`admit` where the request is not urllib's (httpx, http.client).
``tests/test_rehearsal_egress.py`` reads the syntax tree of the whole package and fails on the next module
that opens a request any other way.
"""

from __future__ import annotations

import contextvars
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from noust.core.exceptions import NoustError
from noust.core.fs import is_rehearsal, withhold_outside
from noust.core.server_text import ServerText, say

#: The methods that read.
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: The requests that are sent by ``POST`` and change nothing where they go, with the reason. Only these
#: leave a rehearsal with a method that is not a read; a key is declared at its call with :func:`reading`.
READS_BY_POST: dict[str, str] = {
    "github.installation_token": (
        "GitHub gives an installation's token only by POST; the token is kept in memory for its hour "
        "and nothing at GitHub changes or is revoked."
    ),
    "infisical.login": (
        "Infisical's universal-auth login answers a token to read secrets with; it changes no secret "
        "and revokes nothing."
    ),
    "noust.plan": (
        "The plan of an operation on another Noust is asked by POST and changes nothing there: that is "
        "what a plan is (docs/plans.md)."
    ),
    "noust.dry_run": (
        "A manifest's plan reads what an application's variables would become with a PATCH whose "
        "body says dry_run, which every server since 4.0 answers without changing anything."
    ),
    "assistant.model": (
        "A language model is asked by POST and answers text; nothing at its provider changes."
    ),
}

_reading: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "noust_rehearsal_reading", default=None
)
_said: contextvars.ContextVar[ServerText | None] = contextvars.ContextVar(
    "noust_rehearsal_said", default=None
)


def declared() -> str | None:
    """
    Returns:
        The key of :data:`READS_BY_POST` the request being made now was declared with
        (:func:`reading`), or None.
    """
    return _reading.get()


class WithheldInRehearsal(NoustError):
    """A request that would change something outside the server was not sent, because this is a rehearsal."""


@contextmanager
def reading(key: str) -> Iterator[None]:
    """
    Declare that the requests of the block read, whatever their method.

    Args:
        key: Which of :data:`READS_BY_POST` they are.

    Yields:
        Nothing.

    Raises:
        ValueError: The key is not one of :data:`READS_BY_POST`.
    """
    if key not in READS_BY_POST:
        raise ValueError(f"{key!r} is not a request declared to read")
    token = _reading.set(key)
    try:
        yield
    finally:
        _reading.reset(token)


@contextmanager
def saying(said: ServerText) -> Iterator[None]:
    """
    Say what the requests of the block do, for a rehearsal that keeps one of them back.

    A client that knows what its request means ("Would send a notice through telegram") says it
    here; without it a rehearsal says the method and the host.

    Args:
        said: What a change sent in the block would do.

    Yields:
        Nothing.
    """
    token = _said.set(said)
    try:
        yield
    finally:
        _said.reset(token)


def admit(method: str, url: str, *, reads: str | None = None) -> None:
    """
    Let a request go, or keep it from leaving a rehearsal.

    Args:
        method: The request's HTTP method.
        url: Where it goes.
        reads: The key of :data:`READS_BY_POST` that says this request reads, for a client that
            declares it at the request rather than around it (:func:`reading`).

    Raises:
        WithheldInRehearsal: This is a rehearsal and the request would change something there.
        ValueError: ``reads`` is not one of :data:`READS_BY_POST`.
    """
    if reads is not None and reads not in READS_BY_POST:
        raise ValueError(f"{reads!r} is not a request declared to read")
    verb = method.upper()
    if verb in READ_METHODS or reads or _reading.get() is not None or not is_rehearsal():
        return
    # The host only: a path or a query may carry a credential (a bot's token, a webhook's secret).
    host = urlsplit(url).hostname or "?"
    said = _said.get()
    if said is None:
        withhold_outside(
            say("plans.outside.request", method=verb, host=host), f"would send {verb} to {host}"
        )
    else:
        withhold_outside(said, f"{said.text[:1].lower()}{said.text[1:]} ({verb} to {host})")
    raise WithheldInRehearsal.from_text(say("rehearsal.withheld", method=verb, host=host))


class RehearsalGate(urllib.request.BaseHandler):
    """The urllib handler that asks :func:`admit` before each request of its opener."""

    # Before every other processor, so nothing of a request it keeps back is prepared.
    handler_order = 0

    def http_request(self, request: urllib.request.Request) -> urllib.request.Request:
        """
        Args:
            request: The request about to be sent.

        Returns:
            The same request, when it may go.

        Raises:
            WithheldInRehearsal: It may not.
        """
        admit(request.get_method(), request.full_url)
        return request

    https_request = http_request


def build_opener(*handlers: Any) -> urllib.request.OpenerDirector:
    """
    :func:`urllib.request.build_opener`, with the door in front.

    Args:
        *handlers: As for urllib's.

    Returns:
        The opener.
    """
    return urllib.request.build_opener(RehearsalGate, *handlers)


def opener_director() -> urllib.request.OpenerDirector:
    """
    An empty :class:`urllib.request.OpenerDirector` with only the door in it, for a client that adds
    every other handler itself.

    Returns:
        The opener.
    """
    director = urllib.request.OpenerDirector()
    director.add_handler(RehearsalGate())
    return director


def urlopen(url: str | urllib.request.Request, *args: Any, **kwargs: Any) -> Any:
    """
    :func:`urllib.request.urlopen`, through the door.

    Args:
        url: A URL, or a request.
        *args: As for urllib's.
        **kwargs: As for urllib's.

    Returns:
        What urllib's returns.
    """
    if isinstance(url, urllib.request.Request):
        admit(url.get_method(), url.full_url)
    else:
        data = args[0] if args else kwargs.get("data")
        admit("POST" if data is not None else "GET", url)
    return urllib.request.urlopen(url, *args, **kwargs)
