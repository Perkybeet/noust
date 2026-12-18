# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The one classifier for whether an environment variable's value is a secret.

Before this module Noust had three independent opinions on the question, and
each missed what the others caught: :func:`noust.core.config.is_secret_key`
split a name into words and matched markers such as ``password`` or ``auth``;
:data:`noust.deployers.helpers.env_manager.EnvManager.SECRET_PATTERNS` matched
substrings such as ``_PASS`` or ``API_KEY``; and
:func:`noust.deployers.helpers.env_manager.redact_url_credentials` caught a
password embedded in a connection string, but only that shape. None of the
three ever looked at a value that did not sit inside a URL, so
``STRIPE_SK=sk_live_...`` and a random session token both passed as harmless,
and none of them let an operator say "this one is different" - ``PUBLIC_KEY``
and ``NEXT_PUBLIC_API_KEY`` were redacted every time despite carrying nothing
secret.

:func:`classify` replaces all three call sites (masking a ``.env`` for the
console, scrubbing deploy logs, ``EnvManager``'s own masking) with one
decision, in one order of precedence:

1. **An operator's own mark** on this variable, if there is one. It always
   wins, in both directions: a value that looks exactly like a Stripe key but
   is not one, or a value that looks harmless but is a customer's password,
   is the operator's call to make once they have made it.
2. **What the value looks like.** A Stripe, GitHub, GitLab, Slack, AWS,
   Google, SendGrid or Twilio token, a private key, a JWT, a URL with
   credentials embedded, or a string random enough that it is unlikely to be
   anything else, is a secret whatever its variable happens to be called.
3. **What the name looks like** - the two heuristics above, merged.
4. **A name that says "this is public"** lowers a name-only verdict (never a
   value-based one: a public-looking name carrying an actual Stripe secret
   key is still a Stripe secret key). ``NEXT_PUBLIC_``, ``VITE_``,
   ``PUBLIC_``, ``NUXT_PUBLIC_`` and ``REACT_APP_`` are the prefixes several
   frameworks bake straight into the client bundle, so a name matching one of
   them is public by the framework's own contract. A name ending
   ``PUBLIC_KEY`` is treated the same way unless the value is itself a
   private key - it is the ``KEY`` in the name that trips the generic
   heuristic, not anything about what a public key actually is. The
   relaxation itself never fires when the rest of the name still reads as a
   password or a private credential - ``PASSWORD``, ``PASSWD``, ``PASS``,
   ``SECRET_KEY``, ``PRIVATE_KEY`` or ``TOKEN``: ``PUBLIC_DB_PASSWORD`` is
   still a password whatever prefix precedes it. Decided conservatively on
   purpose, the same way as :func:`_looks_like_high_entropy_secret`: a
   developer's lazy or mistaken name does not change what the value
   protects, and showing a credential in clear is a worse failure than
   masking one that did not need it.

This only ever governs what a name-only verdict *displays* as. Scrubbing
build and job logs (:func:`noust.core.redact.secret_env_values`) does not use
this relaxation at all: it must remain a superset of the name-only heuristic
regardless of a public-looking prefix, so over-scrubbing a log is preferred
to a secret shaped like ``NEXT_PUBLIC_API_KEY`` appearing in one verbatim.

Nothing here is perfect: a high-entropy value with no other signal is the
last resort, not the first, and stays conservative on purpose (see
:func:`_looks_like_high_entropy_secret`) because a false positive here means
an operator's non-secret value is masked or scrubbed, which is an annoyance,
while a false negative means a real secret is shown or logged in clear.
"""

from __future__ import annotations

import base64
import json
import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from noust.core import legacy_names
from noust.core.config import NON_SECRET_KEYS, REDACTED, SECRET_KEY_MARKERS, is_secret_key

#: A credential embedded in a connection string. ``DATABASE_URL`` is the
#: canonical example: nothing in the *name* marks it as a secret, yet the
#: value carries the database password in clear.
#:
#: The user name is optional on purpose. ``redis://:password@host:6379`` is
#: the form redis-py, Heroku Redis and docker-compose all produce, and a
#: pattern that demands a user before the colon lets exactly that one through
#: in clear. The password may not contain ``/``, ``?`` or ``#``: those end
#: the authority in RFC 3986, so refusing them keeps
#: ``http://host:8080/a@b`` from being read as a credential and redacted.
#:
#: A scheme starts where the run of scheme characters starts: at the beginning
#: of the text or after a character that is not one of a scheme's. Without that,
#: a long line of letters made the search try every letter as a start and read
#: to the end of the run each time: quadratic, and a build log is a place a line
#: can be a megabyte long. The character before the scheme is part of the match
#: (in group 1, so it stays) instead of a lookbehind that says the same thing:
#: a lookbehind is not read by a static analysis of the pattern, which then takes
#: every letter of the run for a start, and the boundary is there to be read.
#:
#: Group 1 is everything up to the password, and the ``@`` that ends it is only looked
#: at, not part of the match: that is what lets :data:`TEXT_SHAPES` keep a head and hide
#: the rest, as the console does with the very same pattern.
URL_CREDENTIALS = re.compile(
    r"((?:^|[^A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]*://[^:/?#@\s]*:)[^@\s/?#]*(?=@)"
)


#: The user of an ``http(s)`` address, with or without a password after it. Azure DevOps and others take
#: a personal access token as the user of an address that has no password at all
#: (``https://<token>@dev.azure.com/...``), and no prefix of a provider says so, so what stands before
#: the ``@`` of a web address is hidden whatever it looks like. An address for ssh (``git@host:path``,
#: ``ssh://git@host``) carries no secret in its user and is not touched, and an ``@`` that comes after
#: the authority ends (a path, a query) is not a user: the user and the password stop at what ends an
#: authority in RFC 3986, and the ``@`` has to follow, which is only looked at, so the head and the
#: ``@`` stay and the pattern is read the way :data:`URL_CREDENTIALS` is (same boundary before the
#: scheme, so a long line is read once and not from every letter of it).
HTTP_USER = re.compile(r"(?i)((?:^|[^A-Za-z0-9+.\-])https?://)[^:/?#@\s]+(?=(?::[^@\s/?#]*)?@)")


def redact_url_credentials(value: str, placeholder: str = REDACTED) -> str:
    """
    Replace what secures every address in a value: the user of a web address and the password of any.

    Args:
        value: Text that may contain one or more URLs.
        placeholder: What to put where the user or the password was.

    Returns:
        The value with the user of every ``http(s)`` address (a token takes its place when there is no
        password) and every embedded password replaced. Text carrying neither is returned unchanged.
    """
    hidden = HTTP_USER.sub(lambda match: f"{match.group(1)}{placeholder}", value)
    return URL_CREDENTIALS.sub(lambda match: f"{match.group(1)}{placeholder}", hidden)


#: Substrings that mark a variable's *name* as a secret, matched
#: case-insensitively against the whole name. Moved out of ``EnvManager``,
#: which now imports this list rather than keeping its own copy - see the
#: module docstring.
NAME_PATTERNS: tuple[str, ...] = (
    "PASSWORD",
    "_PASS",
    "_PWD",
    "SECRET",
    "TOKEN",
    "API_KEY",
    "PRIVATE_KEY",
    "ENCRYPTION_KEY",
    "SIGNING_KEY",
    "ACCESS_KEY",
    "SECRET_KEY",
    "CLIENT_SECRET",
    "WEBHOOK_SECRET",
)


def name_looks_secret(name: str) -> bool:
    """
    Decide whether a variable's name alone marks its value as a secret.

    :data:`NAME_PATTERNS` matches substrings (``ADMIN_PASS``,
    ``STRIPE_API_KEY``); :func:`~noust.core.config.is_secret_key` matches
    whole words the configuration redacts (``AUTH``, ``SLACK_WEBHOOK``,
    ``apiKey``). Each misses names the other catches, so a name is a secret
    when either says so. This is the name-only step of :func:`classify`;
    call it directly only when there is no value to look at.

    Args:
        name: Variable name.

    Returns:
        True if the name alone suggests the value behind it is a secret.
    """
    upper = name.upper()
    return any(pattern in upper for pattern in NAME_PATTERNS) or is_secret_key(name)


#: A PEM private key of any common kind. Matching the block header is enough:
#: nothing else legitimately starts a line this way.
_PRIVATE_KEY_PEM = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----")

#: A PEM *public* key or certificate: not a secret whatever it is named or
#: how random its base64 body looks, so it is excluded before the
#: high-entropy check ever sees it - the same reasoning as a git commit hash
#: or a UUID, just specific to this shape.
_PUBLIC_KEY_PEM = re.compile(
    r"-----BEGIN (?:(?:RSA |EC |DSA |OPENSSH )?PUBLIC KEY|CERTIFICATE)-----"
)

#: Vendor token shapes, checked in order from most to least specific. Each
#: pattern is deliberately narrow: it exists to catch a value no name-based
#: heuristic would ever flag (``STRIPE_SK`` looks secret by name already;
#: the point of these is the value itself, wherever it turns up).
_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("stripe", re.compile(r"\b(?:sk_live_|sk_test_|rk_live_|whsec_)[A-Za-z0-9]+")),
    ("github token", re.compile(r"\b(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]+")),
    ("gitlab token", re.compile(r"\bglpat-[A-Za-z0-9_\-]+")),
    ("slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]+")),
    ("aws access key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("sendgrid api key", re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}\b")),
    ("twilio credential", re.compile(r"\b(?:SK|AC)[0-9a-fA-F]{32}\b")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    (
        "noust token",
        re.compile(
            rf"\b(?:noust_tok_|{re.escape(legacy_names.API_TOKEN_PREFIX)})[A-Za-z0-9_\-]{{16,}}"
        ),
    ),
    # With the word "bot" in front of it when it is in the address of the Bot API (``/bot<id>:<token>/``): there is
    # no boundary between the word and the digits, so the token alone is not found there.
    ("telegram bot token", re.compile(r"\b(?:bot)?[0-9]{8,10}:[A-Za-z0-9_\-]{30,}\b")),
    # Provider API keys of the form "sk-" followed by at least 32 more
    # characters. Checked after Stripe, which uses "sk_" (underscore) rather
    # than "sk-" (hyphen), so the two shapes cannot collide.
    ("api key", re.compile(r"\bsk-[A-Za-z0-9_\-]{32,}\b")),
)

#: The addresses that are a credential whole: whoever has the address of a Slack or a Discord webhook writes
#: in the channel, with nothing else asked. Group 1 is whose it is, which stays; the rest of the path goes.
#: A slash may come escaped, as it does inside JSON.
_WEBHOOK_ADDRESSES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "slack webhook",
        re.compile(
            r"(?i)(\bhooks\.slack(?:-gov)?\.com(?::[0-9]+)?\\?/(?:services|workflows|triggers)\\?/)(?:[A-Za-z0-9_\-/%]|\\/){8,}"
        ),
    ),
    (
        "discord webhook",
        re.compile(
            r"(?i)(\bdiscord(?:app)?\.com(?::[0-9]+)?\\?/api\\?/(?:v[0-9]+\\?/)?webhooks\\?/)(?:[A-Za-z0-9_\-/%]|\\/){8,}"
        ),
    ),
)


#: A value random enough, or with no other explanation, that it is treated as
#: a secret on its shape alone. Deliberately conservative: see
#: :func:`_looks_like_high_entropy_secret`.
_MIN_ENTROPY_LENGTH = 24
_MIN_ENTROPY_BITS = 4.0
_MIN_CHAR_CLASSES = 3

_UUID_RE = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_HEX_SHA_RE = re.compile(r"\A[0-9a-fA-F]{40}\Z")
#: A value that reads as a filesystem path rather than a credential: starts
#: with a root, a relative prefix or a home directory, or a drive letter.
_FS_PATH_RE = re.compile(r"\A(?:[A-Za-z]:[\\/]|\.{1,2}/|~/|/)\S*\Z")
#: A value with a URL scheme and no embedded credential (one is caught by
#: :data:`URL_CREDENTIALS` before this is ever consulted): an ordinary link,
#: not a token, however random its path segment looks.
_URL_SCHEME_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9+.\-]*://")


def _looks_like_jwt(value: str) -> bool:
    """
    Decide whether a value is a JSON Web Token.

    A JWT is three base64url segments separated by dots, and the first one -
    the header - decodes to a JSON object naming its algorithm. Checking that
    the header actually decodes and names ``alg`` is what tells a real token
    apart from three dot-separated words that happen to look similar.

    Args:
        value: Candidate value.

    Returns:
        True if the value has the shape of a JWT.
    """
    parts = value.split(".")
    if len(parts) != 3 or not all(parts):
        return False
    header = parts[0]
    # Read in the plain alphabet, so a "+" or a "/" in the header decodes on every Python: the
    # URL-safe reader is going to stop taking them (3.15 warns), and here a stricter reader would
    # show a secret instead of hiding it.
    padded = header.replace("-", "+").replace("_", "/") + "=" * (-len(header) % 4)
    try:
        decoded = base64.b64decode(padded.encode("ascii"))
        payload = json.loads(decoded)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(payload, dict) and "alg" in payload


def _char_class_count(value: str) -> int:
    """
    Count how many character classes a value mixes.

    Args:
        value: Candidate value.

    Returns:
        How many of lower case, upper case, digit and "everything else" are
        present at least once.
    """
    classes = 0
    if any(c.islower() for c in value):
        classes += 1
    if any(c.isupper() for c in value):
        classes += 1
    if any(c.isdigit() for c in value):
        classes += 1
    if any(not c.isalnum() for c in value):
        classes += 1
    return classes


def _shannon_entropy(value: str) -> float:
    """
    Compute the Shannon entropy of a value, in bits per character.

    Args:
        value: Candidate value; must be non-empty.

    Returns:
        The entropy: low for repetitive or structured text, high for
        something close to random.
    """
    length = len(value)
    counts = Counter(value)
    return -sum((n / length) * math.log2(n / length) for n in counts.values())


def _looks_like_high_entropy_secret(value: str) -> bool:
    """
    Decide whether a value is random enough to be treated as a secret.

    The last and broadest of the value patterns, so it stays conservative:
    long enough that a short word or a version string cannot qualify, mixing
    enough character classes that a plain sentence or a single hex run
    cannot either, and excluding the shapes that are random-looking for a
    reason that has nothing to do with being a secret - a UUID, a git commit
    hash, a filesystem path, a URL with no credential in it, or a PEM public
    key or certificate, whose base64 body is exactly as random as a private
    key's and is not a secret either.

    Args:
        value: Candidate value.

    Returns:
        True if the value looks like a secret on its shape alone.
    """
    if len(value) < _MIN_ENTROPY_LENGTH:
        return False
    if _UUID_RE.match(value) or _HEX_SHA_RE.match(value):
        return False
    if _FS_PATH_RE.match(value) or _URL_SCHEME_RE.match(value):
        return False
    if _PUBLIC_KEY_PEM.search(value):
        return False
    if _char_class_count(value) < _MIN_CHAR_CLASSES:
        return False
    return _shannon_entropy(value) >= _MIN_ENTROPY_BITS


def _value_pattern_kind(value: str) -> str | None:
    """
    Classify a value by its own shape, ignoring the variable's name.

    Checked in order from most to least specific: a private key block, each
    vendor's token shape, a webhook's address, a JWT, a URL with credentials, and finally a
    generic high-entropy string.

    Args:
        value: Candidate value.

    Returns:
        ``"url credentials"``, a vendor kind such as ``"stripe"`` or
        ``"jwt"``, ``"high entropy"``, or None when nothing matches.
    """
    if not value:
        return None
    if _PRIVATE_KEY_PEM.search(value):
        return "private key"
    for kind, pattern in _VALUE_PATTERNS:
        if pattern.search(value):
            return kind
    for kind, pattern in _WEBHOOK_ADDRESSES:
        if pattern.search(value):
            return kind
    if _looks_like_jwt(value):
        return "jwt"
    if URL_CREDENTIALS.search(value):
        return "url credentials"
    if _looks_like_high_entropy_secret(value):
        return "high entropy"
    return None


#: Name prefixes several frameworks bake straight into the client bundle -
#: anything named this way is public by the framework's own contract, so a
#: name-only "secret" verdict on it is a false positive, not a finding.
_PUBLIC_NAME_PREFIXES: tuple[str, ...] = (
    "NEXT_PUBLIC_",
    "VITE_",
    "PUBLIC_",
    "NUXT_PUBLIC_",
    "REACT_APP_",
)


def _looks_like_private_key_pem(value: str) -> bool:
    """
    Report whether a value is a PEM private key block.

    Args:
        value: Candidate value.

    Returns:
        True if the value contains a private key block.
    """
    return bool(_PRIVATE_KEY_PEM.search(value))


#: Words that keep the public-prefix relaxation below from ever firing,
#: matched as substrings against the whole name (case-insensitive), the same
#: way :data:`NAME_PATTERNS` is. ``PASSWORD``, ``PASSWD`` and ``PASS`` overlap
#: on purpose - the full word, the common abbreviation, and the bare stem a
#: short name uses (``DB_PASS``) - so the list reads the same as the
#: reasoning in the module docstring rather than relying on one substring to
#: catch all three. ``SECRET_KEY`` and ``PRIVATE_KEY`` are the compound forms
#: an encryption or signing key is named with, deliberately narrower than the
#: bare ``SECRET`` :data:`NAME_PATTERNS` already matches: a framework-prefixed
#: ``VITE_API_SECRET`` is, if the framework's contract holds, genuinely baked
#: into the client bundle, so it stays eligible for the relaxation.
_NEVER_PUBLIC_NAME_WORDS: tuple[str, ...] = (
    "PASSWORD",
    "PASSWD",
    "PASS",
    "SECRET_KEY",
    "PRIVATE_KEY",
    "TOKEN",
)


def _is_public_looking(name: str, value: str) -> bool:
    """
    Decide whether a name-only "secret" verdict should be overridden to public.

    Only ever asked once the value itself has already been checked against
    every value pattern and found nothing (see :func:`classify`), so this
    never overrides a value that actually looks like a Stripe key, a private
    key or the like - only the generic ``KEY``/``TOKEN``/``SECRET`` word
    match on a name that says it is meant to be public.

    The relaxation is refused outright when the rest of the name still reads
    as a password or a private credential (:data:`_NEVER_PUBLIC_NAME_WORDS`):
    ``PUBLIC_DB_PASSWORD`` must stay hidden even though ``PUBLIC_`` is one of
    the framework prefixes, because a name that contradicts itself this way
    is far more likely a careless name on a real secret than a framework
    variable that happens to mention a password.

    Args:
        name: Variable name.
        value: Its value, to tell an actual private key apart from a name
            merely ending ``PUBLIC_KEY``.

    Returns:
        True if the name marks this variable as intentionally public.
    """
    upper = name.upper()
    if any(word in upper for word in _NEVER_PUBLIC_NAME_WORDS):
        return False
    if upper.startswith(_PUBLIC_NAME_PREFIXES):
        return True
    if upper.endswith("PUBLIC_KEY"):
        return not _looks_like_private_key_pem(value)
    return False


@dataclass(frozen=True)
class Secrecy:
    """
    The verdict on whether a value must be treated as a secret, and why.

    Attributes:
        secret: Whether the value must not be shown or logged in clear.
        reason: One of ``"marked secret"``, ``"marked not secret"``,
            ``"name"``, ``"value: <kind>"``, ``"url credentials"`` or
            ``"plain"``.
        marked: Whether this verdict came from an explicit operator mark
            rather than from the value or the name.
    """

    secret: bool
    reason: str
    marked: bool = False


def classify(name: str, value: str, marks: Mapping[str, bool] | None = None) -> Secrecy:
    """
    Decide whether one environment variable's value is a secret, and why.

    The one classifier described in the module docstring. Precedence, each
    step consulted only when the previous one had nothing to say:

    1. ``marks[name]``, if present - the operator's own call, in either
       direction.
    2. What the value itself looks like (:func:`_value_pattern_kind`).
    3. What the name looks like (:func:`name_looks_secret`), unless the name
       says the variable is meant to be public
       (:func:`_is_public_looking`), which only ever lowers this step - a
       value that already matched step 2 is never reconsidered here.

    Args:
        name: Variable name.
        value: Its value.
        marks: Operator overrides for this application, name to True
            (secret) or False (not secret). None or a name absent from it
            falls through to the value and the name.

    Returns:
        The verdict.
    """
    if marks is not None and name in marks:
        mark = marks[name]
        return Secrecy(
            secret=bool(mark), reason="marked secret" if mark else "marked not secret", marked=True
        )

    kind = _value_pattern_kind(value)
    if kind is not None:
        reason = kind if kind == "url credentials" else f"value: {kind}"
        return Secrecy(secret=True, reason=reason)

    if name_looks_secret(name):
        if _is_public_looking(name, value):
            return Secrecy(secret=False, reason="plain")
        return Secrecy(secret=True, reason="name")

    return Secrecy(secret=False, reason="plain")


def variable_rules() -> dict[str, Any]:
    """
    What the console is given to judge a variable by its name and its value, as :func:`classify` does.

    ``scripts/generate_secret_shapes.py`` writes this into ``panel/src/api/secretShapes.gen.ts``, so
    the wizard that adds a variable by hand hides one that looks like a secret by the same words,
    prefixes and thresholds, and not by a list of its own. The shapes of a value are
    :data:`TEXT_SHAPES` with :attr:`TextShape.of_value`; what a UUID, a hash, a path or an address
    is, which are random-looking and not secrets, the console spells itself, and the table of
    ``tests/support/secret_shape_cases.py`` holds both sides to the same verdicts.

    Returns:
        ``name_substrings`` (:data:`NAME_PATTERNS`, matched in the upper-case name),
        ``name_words`` and ``non_secret_names`` (the words :func:`noust.core.config.is_secret_key`
        reads in a name split on separators and camel case, and the names it excuses),
        ``public_prefixes`` and ``never_public_words`` (what makes a name public, and what stops
        it from being so), and ``entropy`` (the thresholds of a value random enough to be one).
    """
    return {
        "name_substrings": list(NAME_PATTERNS),
        "name_words": sorted(SECRET_KEY_MARKERS),
        "non_secret_names": sorted(NON_SECRET_KEYS),
        "public_prefixes": list(_PUBLIC_NAME_PREFIXES),
        "never_public_words": list(_NEVER_PUBLIC_NAME_WORDS),
        "entropy": {
            "min_length": _MIN_ENTROPY_LENGTH,
            "min_bits": _MIN_ENTROPY_BITS,
            "min_classes": _MIN_CHAR_CLASSES,
        },
    }


def classify_all(
    values: Mapping[str, str], marks: Mapping[str, bool] | None = None
) -> dict[str, Secrecy]:
    """
    Classify every variable of an environment at once.

    Args:
        values: Variable name to value.
        marks: Operator overrides, as for :func:`classify`.

    Returns:
        Variable name to its verdict.
    """
    return {name: classify(name, value, marks) for name, value in values.items()}


# -- masking secrets in text ---------------------------------------------------------

#: A whole PEM private key, however long a line it is read in, or up to where a log was
#: cut before its footer: the header of the next key, or the end of the text. A block that
#: ends at the next header is what keeps the time linear: a text of nothing but headers
#: (a log can be a megabyte of whatever an application printed) made every header read to
#: the end of the text, and the bound alone left it sixteen thousand characters from each.
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----[\s\S]{0,16384}?"
    r"(?:-----END (?:[A-Z]+ )*PRIVATE KEY-----|(?=-----BEGIN)|(?![\s\S]))"
)

#: A JSON Web Token as it appears in a log: three base64url segments, the
#: first two starting the way a header and a payload object do.
_JWT_TEXT = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")

#: ``Bearer abc...`` wherever it is: an Authorization header, a curl line.
_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=\-]{16,}")

#: ``NAME=value``, ``"name": "value"``, ``name: value``, where the name says
#: it holds a credential. The sensitive word stands alone (``password``,
#: ``DB_PASSWORD``, ``X-Api-Key``, ``client_secret``) so ``tokenizer`` and
#: ``bypass`` are left alone; the value is at least six characters, as
#: everything the value-based scrubber ignores shorter than that, and
#: ``***`` (what an earlier pass wrote) is too short to be masked twice. The
#: scheme word is never the value: ``Authorization: Bearer ***`` masked again
#: would otherwise find "Bearer" itself six characters to hide.
#:
#: The three spellings of "password" that the clients of the databases use are read wherever they
#: stand, even glued to the name of a program (``PGPASSWORD``, ``MYSQL_PWD``, ``Pwd=`` of a connection
#: string): a word that is a password at the end of a name is one, and what stands before it stays as
#: it was, outside the match (which is also why no run of letters is ever read from each of its
#: letters). ``pass`` is only read as a word of its own (``DB_PASS``), since ``bypass`` and
#: ``compass`` are not credentials.
_ASSIGNED_SECRET = re.compile(
    r"(?i)((?:(?<![A-Za-z])(?:secret|token|api[_-]?key|private[_-]?key|access[_-]?key|"
    r"authorization|pass)|password|passwd|pwd)(?![A-Za-z])[A-Za-z0-9_.\-]*[\"']?\s*[=:]\s*"
    r"(?:(?:bearer|basic|token)\s+)?[\"']?)(?!(?:bearer|basic|token)\b)([^\s\"'&;,<>]{6,})"
)

#: The cookies of a request and the ones a response sets: ``Cookie: a=1; b=2``. A cookie is a session,
#: and carries it as several pairs with spaces between them, so the value goes to the end of the line (or
#: of the quoted string) and not to the first space as the value of an assignment does. Shorter than six
#: characters is left, which is also what stops ``Cookie: ***`` from being masked twice.
_COOKIE = re.compile(r"(?i)((?<![A-Za-z])cookie[\"']?\s*[=:]\s*[\"']?)[^\r\n\"']{6,}")


@dataclass(frozen=True)
class TextShape:
    """
    One shape of text that is a credential, and what masking it leaves.

    Attributes:
        name: What the shape is, for a message and for the console's list.
        pattern: The regular expression. It is written in the dialect Python and JavaScript read
            the same way (no ``\\A``, ``\\Z`` or ``$``, no named group, no inline flag but a
            leading ``(?i)``, no ``\\d`` or ``\\w``), because the console masks the text of its
            browser with this very pattern: ``scripts/generate_secret_shapes.py`` writes it into
            ``panel/src/api/secretShapes.gen.ts`` and refuses what the two would read differently.
        keep_head: Whether group 1 is left as it was (the word ``Bearer``, the name of a
            ``password=``, the address up to a password) and only what follows it is replaced.
        of_value: Whether the shape is a credential on its own, wherever it stands (a vendor's
            token, a key, a JWT, a password in an address), as against one that reads the words
            around it (``password=...``, ``Bearer ...``). The console judges a value typed in a
            field by the first kind only (``panel/src/lib/looksSecret.ts``).
    """

    name: str
    pattern: re.Pattern[str]
    keep_head: bool = False
    of_value: bool = True

    def mask(self, text: str, placeholder: str) -> str:
        """
        Replace what this shape finds in a text.

        Args:
            text: The text.
            placeholder: What to put where a credential was.

        Returns:
            The text with every match replaced (the head of each kept, when the shape keeps one).
        """
        if self.keep_head:
            return self.pattern.sub(lambda match: f"{match.group(1)}{placeholder}", text)
        return self.pattern.sub(lambda _match: placeholder, text)


#: The two shapes of a private key, a whole block before its bare header: what
#: :func:`mask_private_keys` applies on its own and what :data:`TEXT_SHAPES` starts with.
_PRIVATE_KEY_SHAPES: tuple[TextShape, ...] = (
    TextShape("private key block", _PRIVATE_KEY_BLOCK),
    TextShape("private key", _PRIVATE_KEY_PEM),
)

#: Every shape :func:`mask_secret_shapes` hides, in the order it applies them: the one list, in
#: Python and in the console. A PEM private key block before its bare header; a vendor's token by
#: its prefix; the address of a webhook; a JWT; then the value of an assignment (``password=``, ``Authorization:``) before the
#: bare ``Bearer`` rule, because an Authorization header keeps its scheme word and the bare rule
#: would otherwise find "Bearer" itself a value to mask; and last the password of a URL.
TEXT_SHAPES: tuple[TextShape, ...] = (
    *_PRIVATE_KEY_SHAPES,
    *(TextShape(kind, pattern) for kind, pattern in _VALUE_PATTERNS),
    *(TextShape(kind, pattern, keep_head=True) for kind, pattern in _WEBHOOK_ADDRESSES),
    TextShape("jwt", _JWT_TEXT),
    TextShape("assigned secret", _ASSIGNED_SECRET, keep_head=True, of_value=False),
    TextShape("cookie", _COOKIE, keep_head=True, of_value=False),
    TextShape("bearer", _BEARER, keep_head=True, of_value=False),
    # The user of a web address before its password: with a password, both go.
    TextShape("web address user", HTTP_USER, keep_head=True, of_value=False),
    TextShape("url credentials", URL_CREDENTIALS, keep_head=True),
)


def mask_private_keys(text: str, placeholder: str = REDACTED) -> str:
    """
    Mask the private keys in a piece of text, and nothing else.

    A reader that hides a line by the name in front of it (``PRIVATE_KEY=...``) hides one line, and a
    key is many: the key has to be found first, whole, or its body is left behind its header. That
    is the one reason to ask for the key shapes alone; :func:`mask_secret_shapes` applies them too,
    before anything else, so a caller that runs it needs nothing more.

    Args:
        text: Text about to be stored or shown.
        placeholder: What to put where a key was.

    Returns:
        The text with each private key (a whole block, a block cut before its footer, a lone
        header) replaced.
    """
    if not text:
        return text
    masked = text
    for shape in _PRIVATE_KEY_SHAPES:
        masked = shape.mask(masked, placeholder)
    return masked


def mask_secret_shapes(text: str, placeholder: str = REDACTED) -> str:
    """
    Mask what looks like a credential in a piece of text, without knowing which.

    :class:`~noust.core.redact.Scrubber` replaces the values it was told are
    secret. This is the other half, for the secret nobody told it about: a token
    a tool printed, a header a debug line echoed, a connection string. It
    recognises, in order, a PEM private key block, a vendor's token by its
    prefix (:data:`_VALUE_PATTERNS`: GitHub, GitLab, Slack, AWS, Stripe,
    Google, SendGrid, Twilio, npm, Telegram and Noust's own), the address of a Slack or Discord
    webhook, a JWT, a
    ``Bearer`` credential, the user and the password of a web address, and the value of a
    ``password=``, ``"token": ...`` or ``Authorization:`` style assignment.

    Over-masking a line of a log is harmless; a credential in a build log that
    anybody with the ``read`` scope can open is not, which is why this errs to
    the first. It works on the text it is given: a key whose lines are read one
    at a time is masked only where one line shows enough of it (its header, a
    token that fits a line).

    Args:
        text: Text about to be stored or shown.
        placeholder: What to put where a credential was.

    Returns:
        The text with each credential replaced. Text with none is returned as it came.
    """
    if not text:
        return text
    masked = text
    for shape in TEXT_SHAPES:
        masked = shape.mask(masked, placeholder)
    return masked
