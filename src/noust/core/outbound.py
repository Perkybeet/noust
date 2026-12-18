# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where Noust may be told to send a request, in one place.

Several features let a person with a credential name a host the machine will
then talk to: a notification webhook, a remote backup destination, an archive
to download a source from, a repository index. Each of those turns "configure a
URL" into "make this machine, which runs as root and sits inside the operator's
network, send a request", the shape of a server-side request forgery. The guard
is the same for all of them, so it lives here and is called from the point every
request passes through (rule 3 and 4 of CONTRIBUTING.md), not copied into each
caller:

- a destination is resolved, and every address it resolves to is judged, so a
  name with one public and one internal record is refused;
- an address that is only an IPv4 address in an IPv6 wrapper (IPv4-mapped,
  NAT64, 6to4) is judged by the address inside it;
- the networks refused are this machine and its neighbours: loopback, private
  (RFC 1918), carrier-grade NAT, link-local (which includes the cloud metadata
  address 169.254.169.254), the unspecified address and the IPv6 equivalents;
- an operator who really wants an internal destination names it in
  ``security.allow_private_hosts``, an explicit decision, not a default.

A configured host is judged when it is configured and again when it is used,
because a name can be made to resolve elsewhere in between. The second look
asks a narrower question (:func:`require_public_host` with ``narrow=True``):
only the addresses that can never be a destination, such as the metadata
service, so a backup that has always run to a NAS on the operator's LAN
keeps running the night after an upgrade.

A request Noust makes itself goes out through :func:`judged_opener`: the name is
resolved and judged when the connection is made, and the connection goes to the
addresses that were judged. The notifier, the source archives, the package index
and the domain registries use it.

The notifier, the package index and the backup destinations call this module;
:func:`resolve_host` is the one function a test replaces so that the suite never
resolves a real name.

The host is only half of where a request goes. A client of a platform's API
(GitHub, GitLab, Gitea, Coolify) fixes the host and builds the rest from a
repository, a group or a project somebody named, and a name such as ``..`` moves
the request to another endpoint of the same host, with the same credential:
:func:`path_segment` makes a name one segment and :func:`api_path` is what
every such client asks of the path it is about to send.
"""

from __future__ import annotations

import functools
import http.client
import ipaddress
import re
import socket
import ssl
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from typing import Any
from urllib.parse import quote, unquote

from noust.core import rehearsal_egress

#: Address family alias.
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

#: Networks a destination must not resolve into unless its host is explicitly
#: trusted. Not the whole IANA special-purpose registry: the ranges that turn a
#: request into a way to reach the machine's own network. Loopback, private
#: networks (RFC 1918), carrier-grade NAT (RFC 6598), link-local (where
#: 169.254.169.254, the cloud metadata address, lives), "this network"
#: (0.0.0.0/8), IPv6's loopback, unique-local and link-local equivalents, and
#: the unspecified address (``::``), which Linux treats as the local host on
#: connect. An address that reaches one of the IPv4 ranges wrapped in an
#: IPv4-mapped, NAT64 or 6to4 IPv6 form is caught by :func:`embedded_ipv4`.
FORBIDDEN_NETWORKS: tuple[Network, ...] = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)

#: The few that are never what an operator means: the aliases of this machine
#: (``0.0.0.0/8``, ``::``) and link-local, where a cloud's metadata service
#: answers. Judged on every use of a destination, whoever configured it and
#: whenever; a LAN, which legitimate destinations live on, is not in this list.
NEVER_A_DESTINATION: tuple[Network, ...] = tuple(
    ipaddress.ip_network(cidr) for cidr in ("0.0.0.0/8", "169.254.0.0/16", "::/128", "fe80::/10")
)

#: RFC 6052's well-known prefix: an address in this /96 carries an IPv4 address
#: in its low 32 bits, so a request to it is a request to that address.
NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")

#: The setting an operator names a trusted internal destination in. A list of
#: host names or address literals, compared exactly (case-insensitively).
ALLOW_SETTING = "security.allow_private_hosts"


#: What a path sent to a platform's API is made of: printable ASCII after the first ``/``,
#: nothing that is whitespace or a control character (a header or a second request line in the
#: making), no backslash (some servers read it as a slash) and no ``#``. A name that is not ASCII
#: reaches the path already percent-encoded, by :func:`path_segment`. Written as what is allowed,
#: and applied with ``fullmatch``, so that what a scanner reads is a restriction of the value.
_PLAIN_PATH = re.compile(r"/[\x21-\x22\x24-\x5b\x5d-\x7e]*")

#: What :func:`urllib.parse.quote` leaves in a segment it was given with ``safe=""``.
_ENCODED_SEGMENT = re.compile(r"[A-Za-z0-9_.~%-]+")

#: What no single name holds, whatever is done with it afterwards.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class UnsafePath(ValueError):
    """A request path, or a part of one, that would not stay where its caller meant it to."""


class DestinationRefused(ValueError):
    """
    A destination the machine must not send a request to.

    Attributes:
        host: The host that was judged.
        reason: ``internal`` (an address inside a forbidden network),
            ``unresolved`` (the name did not resolve) or ``no_address``.
        address: The address that decided it, for ``internal``.
    """

    def __init__(self, message: str, *, host: str, reason: str, address: str | None = None) -> None:
        super().__init__(message)
        self.host = host
        self.reason = reason
        self.address = address


def resolve_host(host: str) -> tuple[str, ...]:
    """
    Resolve a host to the literal addresses it points at.

    A module-level function so a test replaces it instead of opening a real
    socket: DNS is nondeterministic, reaches outside the sandbox, and would make
    the guard's own tests as slow and flaky as the network they avoid.

    Args:
        host: Hostname or address literal.

    Returns:
        Every address the name resolves to, in the order the system prefers
        them; a literal resolves to itself without a lookup.

    Raises:
        OSError: When the name cannot be resolved.
    """
    try:
        return (str(ipaddress.ip_address(host)),)
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, None)
    # A link-local sockaddr carries a %scope suffix ipaddress refuses.
    return tuple(dict.fromkeys(str(info[4][0]).split("%", 1)[0] for info in infos))


def embedded_ipv4(address: IPAddress) -> ipaddress.IPv4Address | None:
    """
    Extract the IPv4 address an IPv6 address maps or tunnels, if any.

    IPv4-mapped (``::ffff:0:0/96``), NAT64 (``64:ff9b::/96``) and 6to4
    (``2002::/16``) carry an IPv4 address that a network stack dials exactly as
    if it had been given directly, so each is a second route to an address the
    forbidden networks would otherwise catch.

    Args:
        address: A resolved destination address.

    Returns:
        The embedded IPv4 address, or None when ``address`` is IPv4 already or
        carries none.
    """
    if not isinstance(address, ipaddress.IPv6Address):
        return None
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address in NAT64_PREFIX:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def _inside(address: IPAddress, networks: Iterable[Network]) -> bool:
    """
    Whether an address, or the IPv4 address it wraps, is in any of the networks.

    Args:
        address: The address to judge.
        networks: The networks to look in.

    Returns:
        True when it, or the IPv4 address inside it, is in one of them.
    """
    networks = tuple(networks)
    if any(address.version == network.version and address in network for network in networks):
        return True
    embedded = embedded_ipv4(address)
    return embedded is not None and _inside(embedded, networks)


def is_forbidden(address: IPAddress) -> bool:
    """
    Report whether an address is inside :data:`FORBIDDEN_NETWORKS`.

    Args:
        address: A resolved destination address.

    Returns:
        True when the address, or the IPv4 address it embeds, is not one a
        request may be sent to by default.
    """
    return _inside(address, FORBIDDEN_NETWORKS)


def is_never_a_destination(address: IPAddress) -> bool:
    """
    Report whether an address is inside :data:`NEVER_A_DESTINATION`.

    Args:
        address: A resolved destination address.

    Returns:
        True for this machine's aliases and link-local addresses.
    """
    return _inside(address, NEVER_A_DESTINATION)


def trusted_hosts(config: Any | None = None) -> frozenset[str]:
    """
    Read the hosts the operator has declared trustworthy though internal.

    Args:
        config: A :class:`~noust.core.config.Config`; the current one when
            omitted.

    Returns:
        The entries of ``security.allow_private_hosts``, lowercased.
    """
    if config is None:
        from noust.core.config import Config

        config = Config()
    return frozenset(str(entry).lower() for entry in (config.get(ALLOW_SETTING) or []))


def judged_addresses(
    host: str,
    *,
    allowed: Iterable[str] = (),
    resolver: Callable[[str], tuple[str, ...]] | None = None,
    narrow: bool = False,
) -> tuple[str, ...]:
    """
    Resolve a host once and return the addresses a connection to it may go to.

    What connects uses these and does not ask for the name again, so what is
    dialled is what was judged.

    Args:
        host: A host name or address literal (no scheme, port or path).
        allowed: Hosts exempted by the operator; compared exactly,
            case-insensitively.
        resolver: How to resolve; :func:`resolve_host` (looked up now, so a
            test that replaces it is honoured) when omitted.
        narrow: Judge only :data:`NEVER_A_DESTINATION`, for a destination that
            was accepted when configured and is being used again.

    Returns:
        Every address the host resolves to, all of them judged.

    Raises:
        DestinationRefused: When the host does not resolve, resolves to
            nothing, or any address it resolves to is in a refused network and
            the host is not allowed.
    """
    if not host:
        raise DestinationRefused("There is no host to check", host=host, reason="no_address")
    resolve = resolver if resolver is not None else resolve_host
    try:
        addresses = tuple(resolve(host))
    except OSError as exc:
        raise DestinationRefused(
            f"Could not resolve {host!r}: {exc}", host=host, reason="unresolved"
        ) from exc
    if not addresses:
        raise DestinationRefused(
            f"{host!r} did not resolve to any address", host=host, reason="no_address"
        )
    if host.lower() in {entry.lower() for entry in allowed}:
        return addresses

    refuses = is_never_a_destination if narrow else is_forbidden
    for raw in addresses:
        address = ipaddress.ip_address(raw)
        if refuses(address):
            raise DestinationRefused(
                f"{host!r} resolves to {address}, inside a private or internal network",
                host=host,
                reason="internal",
                address=str(address),
            )
    return addresses


def require_public_host(
    host: str,
    *,
    allowed: Iterable[str] = (),
    resolver: Callable[[str], tuple[str, ...]] | None = None,
    narrow: bool = False,
    unresolved_ok: bool = False,
) -> None:
    """
    Refuse a host that resolves inside the machine's own networks.

    Args:
        host: A host name or address literal (no scheme, port or path).
        allowed: Hosts exempted by the operator; compared exactly,
            case-insensitively, and not resolved.
        resolver: As for :func:`judged_addresses`.
        narrow: As for :func:`judged_addresses`.
        unresolved_ok: Let a name that does not resolve pass. For a
            destination configured while it is down; it is judged again when
            it is used, and a name that does not resolve cannot be reached.

    Raises:
        DestinationRefused: When the host does not resolve (unless
            ``unresolved_ok``), resolves to nothing, or any address it
            resolves to is in a refused network and the host is not allowed.
    """
    if host and host.lower() in {entry.lower() for entry in allowed}:
        return
    try:
        judged_addresses(host, resolver=resolver, narrow=narrow)
    except DestinationRefused as exc:
        if host and unresolved_ok and exc.reason in ("unresolved", "no_address"):
            return
        raise


#: Resolves and judges a host, and returns the addresses to connect to
#: (:func:`judged_addresses` with what its caller allows and how it refuses).
Judge = Callable[[str], Sequence[str]]


def dial(addresses: Iterable[str], port: int, timeout: Any = None) -> socket.socket:
    """
    Connect to the first of some judged addresses that answers.

    Args:
        addresses: The addresses, as :func:`judged_addresses` returns them.
        port: The port.
        timeout: The timeout of each attempt and of the socket, as
            :func:`socket.create_connection` takes it.

    Returns:
        The connected socket.

    Raises:
        OSError: None of them answered; the error of the last one.
    """
    last: OSError | None = None
    for address in addresses:
        try:
            return socket.create_connection((address, port), timeout)
        except OSError as exc:
            last = exc
    raise last or OSError("there is no address to connect to")


class _JudgedConnection(http.client.HTTPConnection):
    """A connection that goes to the addresses its host was judged by."""

    def __init__(self, host: str, *, judge: Judge, **options: Any) -> None:
        super().__init__(host, **options)
        self._judge = judge

    def connect(self) -> None:
        """Resolve and judge the host, and connect to what was judged."""
        self.sock = dial(self._judge(self.host), self.port, self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class _JudgedSecureConnection(_JudgedConnection):
    """The same over TLS, with the certificate checked against the name of the URL."""

    default_port = http.client.HTTPS_PORT

    def __init__(self, host: str, *, judge: Judge, tls: ssl.SSLContext, **options: Any) -> None:
        super().__init__(host, judge=judge, **options)
        self._tls = tls

    def connect(self) -> None:
        """Connect to what was judged and start TLS for the name."""
        super().connect()
        self.sock = self._tls.wrap_socket(self.sock, server_hostname=self.host)


def _through_proxy(request: urllib.request.Request) -> bool:
    """
    Args:
        request: A request a ``ProxyHandler`` has seen.

    Returns:
        Whether it goes to the proxy of the server's environment, which is the one that resolves
        and connects then.
    """
    return bool(getattr(request, "_tunnel_host", None)) or request.has_proxy()


class _JudgedHTTPHandler(urllib.request.HTTPHandler):
    """Opens ``http`` requests over :class:`_JudgedConnection`."""

    def __init__(self, judge: Judge) -> None:
        super().__init__()
        self._judge = judge

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """
        Args:
            req: The request.

        Returns:
            The response.
        """
        if _through_proxy(req):
            return super().http_open(req)
        connection: Any = functools.partial(_JudgedConnection, judge=self._judge)
        return self.do_open(connection, req)


class _JudgedHTTPSHandler(urllib.request.HTTPSHandler):
    """Opens ``https`` requests over :class:`_JudgedSecureConnection`."""

    def __init__(self, judge: Judge) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(context=self._tls)
        self._judge = judge

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """
        Args:
            req: The request.

        Returns:
            The response.
        """
        if _through_proxy(req):
            return super().https_open(req)
        connection: Any = functools.partial(
            _JudgedSecureConnection, judge=self._judge, tls=self._tls
        )
        return self.do_open(connection, req)


def judged_opener(
    judge: Judge, redirects: urllib.request.HTTPRedirectHandler
) -> urllib.request.OpenerDirector:
    """
    Build the opener of a request to a host somebody typed.

    It speaks ``http`` and ``https`` and nothing else, and every connection it makes, the first
    one and one per redirect, resolves the host, judges it and connects to the addresses that were
    judged. The URL keeps its name, so the ``Host`` header and the certificate are the name's.
    Where the server goes out through a proxy (``https_proxy`` and the rest of the environment),
    the proxy connects, and the caller's own look at the host before the request, and at each
    redirect, is the one there is.

    Args:
        judge: Resolves a host, refuses it or returns its addresses.
        redirects: What decides about a redirect: the caller's, so that it says so in its words.

    Returns:
        The opener.
    """
    opener = rehearsal_egress.opener_director()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        _JudgedHTTPHandler(judge),
        _JudgedHTTPSHandler(judge),
        urllib.request.HTTPDefaultErrorHandler(),
        redirects,
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


#: The ports of the services a machine runs for itself: the container engine and the orchestrators, the
#: databases, the caches and queues, the stores of configuration, remote access, file sharing, directories and
#: mail. None of them is a model's server, and a request that reached one of them from the machine itself would
#: be a request to what is behind its firewall. The ports a model's server is found on (11434, 1234, 8000, 8080,
#: 5000, 1337...) are not here: a web port can be a model, and what is not named is the operator's to consent to.
SERVICE_PORTS: frozenset[int] = frozenset(
    {
        22,  # ssh
        23,  # telnet
        25,  # smtp
        53,  # dns
        110,  # pop3
        111,  # rpcbind
        135,  # rpc
        139,  # netbios
        143,  # imap
        389,  # ldap
        445,  # smb
        465,  # smtps
        587,  # submission
        636,  # ldaps
        873,  # rsync
        993,  # imaps
        995,  # pop3s
        1433,  # sql server
        1521,  # oracle
        2049,  # nfs
        2181,  # zookeeper
        2375,  # docker, in clear
        2376,  # docker, over tls
        2379,  # etcd client
        2380,  # etcd peer
        3306,  # mysql, mariadb
        3389,  # remote desktop
        4369,  # erlang port mapper
        5432,  # postgresql
        5672,  # amqp
        5900,  # vnc
        5984,  # couchdb
        6379,  # redis
        6443,  # kubernetes api
        8500,  # consul
        9042,  # cassandra
        9092,  # kafka
        9200,  # elasticsearch
        9300,  # elasticsearch, between nodes
        10250,  # kubelet
        11211,  # memcached
        15672,  # rabbitmq's management
        27017,  # mongodb
    }
)


def own_addresses() -> frozenset[str]:
    """
    List the addresses of this machine's own interfaces.

    A module-level function so a test replaces it instead of asking the machine it runs on.

    Returns:
        The addresses as literals, IPv4 and IPv6; empty when the machine will not say.
    """
    import psutil

    found: set[str] = set()
    try:
        interfaces = psutil.net_if_addrs()
    except OSError:
        return frozenset()
    for entries in interfaces.values():
        for entry in entries:
            if entry.family in (socket.AF_INET, socket.AF_INET6):
                found.add(str(entry.address).split("%", 1)[0])
    return frozenset(found)


def _console_port() -> int | None:
    """
    Returns:
        The port Noust's own console listens on, or None when the configuration does not say.
    """
    from noust.core.config import Config

    port = Config().get("web.port")
    return port if isinstance(port, int) and not isinstance(port, bool) else None


def _is_this_machine(address: IPAddress, own: frozenset[IPAddress]) -> bool:
    """
    Args:
        address: A resolved address.
        own: The addresses of the machine's interfaces, parsed.

    Returns:
        Whether it is loopback or one of the machine's own, wherever it was wrapped (IPv4-mapped, NAT64, 6to4).
    """
    embedded = embedded_ipv4(address)
    if embedded is not None:
        return _is_this_machine(embedded, own)
    if address.is_loopback:
        return True
    return address in own


def require_consentable(host: str, port: int, addresses: Iterable[str]) -> None:
    """
    Refuse a destination that an operator's consent to call a provider of their own does not reach.

    A consent given for one provider (the built-in assistant's, with the permission to change its settings and
    not the one that writes ``security.allow_private_hosts``) is for a model's server on this machine or on the
    operator's network. It never reaches an address that is never a provider (:data:`NEVER_A_DESTINATION`:
    link-local, where a cloud's metadata service answers, and the aliases of this machine), nor a port of
    a service this machine runs for itself (:data:`SERVICE_PORTS`, and the port of Noust's own console) at any
    of this machine's addresses. A machine of the operator's network is theirs to answer for: the ports of
    another machine are not this machine's.

    Args:
        host: The host the consent names, for the refusal.
        port: The port the request would go to.
        addresses: Every address the host resolves to.

    Raises:
        DestinationRefused: ``never`` for an address no consent reaches, ``service`` for a port of this
            machine's own services.
    """
    parsed = [ipaddress.ip_address(raw) for raw in addresses]
    for address in parsed:
        if is_never_a_destination(address):
            raise DestinationRefused(
                f"{host!r} resolves to {address}, which is never a provider",
                host=host,
                reason="never",
                address=str(address),
            )
    own: set[IPAddress] = set()
    for text in own_addresses():
        try:
            own.add(ipaddress.ip_address(text))
        except ValueError:
            continue
    held = port in SERVICE_PORTS or port == _console_port()
    for address in parsed:
        if held and _is_this_machine(address, frozenset(own)):
            raise DestinationRefused(
                f"{host!r}:{port} is a service of this machine, not a model",
                host=host,
                reason="service",
                address=str(address),
            )


def api_path(path: str) -> str:
    """
    Check the path of a request to a platform's API host before it is sent.

    Args:
        path: What follows the host: starts with one ``/`` and may end in a
            query string.

    Returns:
        The path, unchanged.

    Raises:
        UnsafePath: It does not start with a single ``/`` (a second one makes
            the rest a host), holds whitespace, a control character, a
            backslash or ``#`` (or is not printable ASCII), or has a segment
            that is ``.`` or ``..`` (written out or percent-encoded), which
            would reach another endpoint of the same host.
    """
    if not _PLAIN_PATH.fullmatch(path) or path.startswith("//"):
        raise UnsafePath(f"Not a plain path on the platform's own host: {path!r}")
    for segment in path.split("?", 1)[0].split("/"):
        if unquote(segment) in (".", ".."):
            raise UnsafePath(f"A path may not move up or stay in place: {path!r}")
    return path


def request_path(path: str) -> str:
    """
    Check the path of a call that a browser will send exactly as it is written.

    A browser takes the dot segments out of a path before it sends it, and a backslash is a slash to
    it, so a path that holds one is a different request than the one that was written down. The same
    rules as :func:`api_path`, for a path with no query (a call's query is kept apart), and with no
    empty segment either.

    Args:
        path: What follows the host: starts with one ``/`` and has no query.

    Returns:
        The path, unchanged.

    Raises:
        UnsafePath: It is not a plain path (see :func:`api_path`), carries a query, or has an empty
            segment (``//``, or a trailing ``/``).
    """
    api_path(path)
    if "?" in path or "" in path.split("/")[1:]:
        raise UnsafePath(f"Not a path a browser sends as it is written: {path!r}")
    return path


def path_segment(value: str | int) -> str:
    """
    Turn a name into one segment of a request path.

    Args:
        value: A repository, a group, a project or an id somebody named.

    Returns:
        The value percent-encoded, ``/`` included, so that it cannot become
        two segments.

    Raises:
        UnsafePath: It is empty, ``.``, ``..`` or holds a control character.
    """
    text = str(value)
    if _CONTROL.search(text):
        raise UnsafePath(f"Not a name that can be one part of a path: {text!r}")
    segment = quote(text, safe="")
    if not _ENCODED_SEGMENT.fullmatch(segment) or segment in (".", ".."):
        raise UnsafePath(f"Not a name that can be one part of a path: {text!r}")
    return segment
