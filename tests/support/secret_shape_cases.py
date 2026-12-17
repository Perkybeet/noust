# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the shapes of a secret hide in a piece of text, and what they leave alone: the one table.

Two places mask text by what it looks like: Python, in
:func:`noust.core.secret_detection.mask_secret_shapes`, and the console, in the block of the
browser it adds to a report of a problem (``panel/src/features/report/redact.ts``). They read the
same shapes (``scripts/generate_secret_shapes.py`` writes them into
``panel/src/api/secretShapes.gen.ts``), and they are held to the same cases: Python runs this table
through ``mask_secret_shapes``, the generator writes it into the same file, and the console's
tests run it through its own masking. A shape one side reads differently from the other breaks a
test on one side or the other.

The placeholder is the literal ``***`` (:data:`noust.core.config.REDACTED`) because the console
writes that one. Every case is ASCII: the two languages read ``\\b`` and ``\\s`` alike there.
"""

from __future__ import annotations

from dataclasses import dataclass

#: What the two sides write where a secret was.
MASK = "***"

_PEM_BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"


@dataclass(frozen=True)
class ShapeCase:
    """
    One line of text and what masking it must leave.

    Attributes:
        name: What the case is about, for a failing test's message.
        text: The text as it comes.
        masked: What the text is after masking; the same text when nothing in it is a secret.
    """

    name: str
    text: str
    masked: str


def _hides(name: str, text: str, masked: str) -> ShapeCase:
    return ShapeCase(name=name, text=text, masked=masked)


def _keeps(name: str, text: str) -> ShapeCase:
    return ShapeCase(name=name, text=text, masked=text)


def _token(name: str, token: str) -> ShapeCase:
    return _hides(name, f"deploy used {token} to push", f"deploy used {MASK} to push")


CASES: tuple[ShapeCase, ...] = (
    # A vendor's token is known by its prefix, wherever it appears.
    _token("github token", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
    _token(
        "github fine-grained token",
        "github_pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz0123456789ABCDEFGHIJ",
    ),
    _token("gitlab token", "glpat-abcdefghij0123456789"),
    _token("slack token", "xoxb-1234567890-abcdefghijkl"),
    _token("aws access key", "AKIAIOSFODNN7EXAMPLE"),
    _token("stripe key", "sk_live_4eC39HqLyjWDarjtT1zdp7dc"),
    _token("stripe webhook secret", "whsec_abcdefghijklmnopqrstuvwxyz"),
    _token("google api key", "AIzaSyA-1234567890abcdefghijklmnopqrstu"),
    _token("sendgrid key", "SG.abcdefghijklmnop.qrstuvwxyz0123456789"),
    _token("npm token", "npm_" + "a1B2c3D4" * 4 + "e5F6"),
    _token("telegram bot token", "110201543:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"),
    # The Bot API is called with the token behind the word "bot", with no boundary between them.
    _token("telegram bot token with its prefix", "bot110201543:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"),
    _hides(
        "telegram bot token in the address of the Bot API",
        "POST https://api.telegram.org/bot110201543:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/sendMessage",
        f"POST https://api.telegram.org/{MASK}/sendMessage",
    ),
    _keeps("a number and a short word are not a bot token", "retry 110201543:ok in 5 minutes"),
    # The address of a webhook is the credential: whose it is stays, and the rest of it goes.
    _hides(
        "the address of a slack webhook",
        "POST https://hooks.slack.com/services/T00000000/B00000000/abcdefghijklmnopqrstuvwx 404",
        f"POST https://hooks.slack.com/services/{MASK} 404",
    ),
    _hides(
        "the address of a slack workflow",
        "url=https://hooks.slack.com/workflows/T00000000/A00000000/0123456789/abcdefghijklmnop",
        f"url=https://hooks.slack.com/workflows/{MASK}",
    ),
    _hides(
        "the address of a discord webhook",
        "POST https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123456789 failed",
        f"POST https://discord.com/api/webhooks/{MASK} failed",
    ),
    _hides(
        "the address of a discord webhook with a version, on the domain of before",
        "https://ptb.discordapp.com/api/v10/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123?wait=true",
        f"https://ptb.discordapp.com/api/v10/webhooks/{MASK}?wait=true",
    ),
    _hides(
        "the address of a webhook inside json with its slashes escaped",
        '{"url": "https:\\/\\/hooks.slack.com\\/services\\/T00000000\\/B00000000\\/abcdefghijkl"}',
        f'{{"url": "https:\\/\\/hooks.slack.com\\/services\\/{MASK}"}}',
    ),
    _hides(
        "the address of a webhook inside json that is text of another",
        r"{\"url\":\"https://hooks.slack.com/services/T00000000/B00000000/abcdefghijkl\",\"ok\":false}",
        r"{\"url\":\"https://hooks.slack.com/services/***\",\"ok\":false}",
    ),
    _keeps("the page that explains webhooks", "see https://discord.com/developers/docs/webhooks"),
    _keeps("the host of slack's webhooks", "hooks.slack.com answered 200 in 80ms"),
    _token("noust token", "noust_tok_abcdefghijklmnop0123456789"),
    _token("token of before 3.0", "wasm_tok_abcdefghijklmnop0123456789"),
    _token("provider api key", "sk-" + "abcdefghij" * 4),
    _token(
        "json web token",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
    ),
    _hides(
        "a token at the start of the line",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        MASK,
    ),
    _hides(
        "a token given to curl",
        "curl -u glpat-abcdefghij0123456789 https://x.example.test",
        f"curl -u {MASK} https://x.example.test",
    ),
    # A credential named by what stands before it keeps its name.
    _hides(
        "an authorization header keeps its scheme",
        "Authorization: Bearer abcdefghijklmnop12345",
        f"Authorization: Bearer {MASK}",
    ),
    _keeps(
        "an authorization header already masked keeps its scheme", f"Authorization: Bearer {MASK}"
    ),
    _hides(
        "a basic authorization header",
        "authorization: basic dXNlcjpwYXNzd29yZA==",
        f"authorization: basic {MASK}",
    ),
    _hides(
        "a bearer token in a curl line",
        "curl -H 'Authorization: Bearer abcdefghijklmnop12345' x",
        f"curl -H 'Authorization: Bearer {MASK}' x",
    ),
    _hides(
        "a bare bearer credential",
        "sent Bearer abcdefghijklmnopqrstuvwxyz to the api",
        f"sent Bearer {MASK} to the api",
    ),
    _hides("an assigned password", "DB_PASSWORD=hunter2222", f"DB_PASSWORD={MASK}"),
    _hides("a quoted password", "password: 'hunter2222'", f"password: '{MASK}'"),
    _hides(
        "a password in json",
        '{"password": "hunter2222", "user": "bob"}',
        f'{{"password": "{MASK}", "user": "bob"}}',
    ),
    # The names a database client reads its password from, and the ones a connection string spells
    # it with: the word is a password whether it stands alone, ends a name (``MYSQL_PWD``) or is
    # glued to a prefix (``PGPASSWORD``).
    _hides("the password of psql", "PGPASSWORD=hunter2hunter2 psql", f"PGPASSWORD={MASK} psql"),
    _hides(
        "the password of psql in a traced command",
        "+ PGPASSWORD=hunter2hunter2 pg_dump shop",
        f"+ PGPASSWORD={MASK} pg_dump shop",
    ),
    _hides("the password of mysql", "MYSQL_PWD=hunter2hunter2", f"MYSQL_PWD={MASK}"),
    _hides("a short word for password", "DB_PASS=hunter2hunter2", f"DB_PASS={MASK}"),
    _hides("pwd", "pwd=hunter2hunter2", f"pwd={MASK}"),
    _hides(
        "the pwd of a connection string",
        "Server=db.example.test;Uid=sa;Pwd=hunter2hunter2;Database=shop",
        f"Server=db.example.test;Uid=sa;Pwd={MASK};Database=shop",
    ),
    _hides("pass alone", "pass: hunter2hunter2", f"pass: {MASK}"),
    _hides("a password glued to a word", "rootpassword=hunter2hunter2", f"rootpassword={MASK}"),
    _hides(
        "the cookie of a request",
        "Cookie: sid=abcdef0123456789abcdef0123456789; theme=dark",
        f"Cookie: {MASK}",
    ),
    _hides(
        "the cookie a response sets",
        "Set-Cookie: sid=abcdef0123456789abcdef0123456789; HttpOnly; Secure",
        f"Set-Cookie: {MASK}",
    ),
    _hides(
        "a cookie in json",
        '{"cookie": "sid=abcdef0123456789; theme=dark", "status": 200}',
        f'{{"cookie": "{MASK}", "status": 200}}',
    ),
    _hides("an api key header", "X-Api-Key: 0123456789abcdef", f"X-Api-Key: {MASK}"),
    _hides("a client secret", "client_secret=abcdefghijklmnop", f"client_secret={MASK}"),
    _hides(
        "a secret key with slashes",
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        f"AWS_SECRET_ACCESS_KEY={MASK}",
    ),
    _hides(
        "an access token in a query keeps the rest",
        "access_token=abcdef123456&state=ok",
        f"access_token={MASK}&state=ok",
    ),
    _hides(
        "a token in the address of the page",
        "/apps?token=0123456789abcdef&tab=logs",
        f"/apps?token={MASK}&tab=logs",
    ),
    # A password inside an address.
    _hides(
        "a password in a connection string",
        "connecting to postgres://app:hunter22@db.internal:5432/shop",
        f"connecting to postgres://app:{MASK}@db.internal:5432/shop",
    ),
    _hides(
        "a redis url with only a password",
        "redis://:s3cr3tvalue@cache:6379/0",
        f"redis://:{MASK}@cache:6379/0",
    ),
    # Where a scheme may start: at the beginning of the text and after any character that is not
    # one of a scheme's own, which is what keeps a long run of letters from being read from every
    # letter. Whatever stands before the scheme stays as it was.
    _hides(
        "a connection string that is the whole text",
        "postgres://app:hunter22@db.internal/shop",
        f"postgres://app:{MASK}@db.internal/shop",
    ),
    _hides(
        "a connection string in brackets",
        "(postgres://app:hunter22@db.internal)",
        f"(postgres://app:{MASK}@db.internal)",
    ),
    _hides(
        "a connection string in quotes after an equals sign",
        'DATABASE_URL="mysql://root:hunter22@db:3306/shop"',
        f'DATABASE_URL="mysql://root:{MASK}@db:3306/shop"',
    ),
    _hides(
        "a connection string after an underscore",
        "_postgres://app:hunter22@db.internal/shop",
        f"_postgres://app:{MASK}@db.internal/shop",
    ),
    _hides(
        "two connection strings one after the other",
        "primary postgres://app:one11111@a replica postgres://app:two22222@b",
        f"primary postgres://app:{MASK}@a replica postgres://app:{MASK}@b",
    ),
    _hides(
        "a connection string right after the at sign of another",
        "a://u:one11111@b://v:two22222@h",
        f"a://u:{MASK}@b://v:{MASK}@h",
    ),
    _hides(
        "a scheme with the characters a scheme may have",
        "git+ssh://deploy:hunter22@git.example.test/app.git",
        f"git+ssh://deploy:{MASK}@git.example.test/app.git",
    ),
    # The user of an http(s) address is hidden whether or not a password follows it: a token takes
    # the place of the user in an address that has no password at all (Azure DevOps and others), and
    # no prefix of a provider says so. The token below has none, on purpose. An address for ssh has
    # no secret in its user, and an at sign further on is a path or a query and not a user.
    _hides(
        "a token with no prefix that is the user of an address",
        "clone https://pq7rb3kw2hvxn5jsd6c4mfzg2u5yvtlaeo3idxqwk5jb2n4rt7la@dev.azure.com/o/p/_git/a",
        f"clone https://{MASK}@dev.azure.com/o/p/_git/a",
    ),
    _hides(
        "a short user with no password",
        "https://deploytoken@git.example.test/team/app.git",
        f"https://{MASK}@git.example.test/team/app.git",
    ),
    _hides(
        "the user and the password of an http address",
        "http://deploy:hunter22@git.example.test/app.git",
        f"http://{MASK}:{MASK}@git.example.test/app.git",
    ),
    _hides(
        "the user of an address in quotes",
        'origin = "https://tok123abc@host.example.test/a.git"',
        f'origin = "https://{MASK}@host.example.test/a.git"',
    ),
    _hides(
        "the user of an address in capitals",
        "HTTPS://tok123abc@host.example.test/a.git",
        f"HTTPS://{MASK}@host.example.test/a.git",
    ),
    _hides(
        "two addresses one after the other",
        "from https://one11111@a.example.test to http://two22222@b.example.test",
        f"from https://{MASK}@a.example.test to http://{MASK}@b.example.test",
    ),
    _hides(
        "an address with no user but a password only",
        "https://:s3cr3tvalue@host.example.test/a",
        f"https://:{MASK}@host.example.test/a",
    ),
    _keeps("an ssh address", "git@github.com:acme/shop.git"),
    _keeps("an address of ssh with a user", "ssh://git@github.com/acme/shop.git"),
    _keeps(
        "an at sign in the path of an address", "GET https://cdn.example.test/pkg/@scope/name 200"
    ),
    _keeps(
        "an at sign in the query of an address",
        "http://host.example.test:8080/redirect?to=user@example.com",
    ),
    _keeps(
        "an at sign after the address", "see https://host.example.test/x and mail me@example.com"
    ),
    _keeps("an address with a port and no user", "https://host.example.test:8443/x"),
    # A private key goes whole, or to the end when the text was cut before its footer.
    _hides(
        "a private key block",
        f"before\n-----BEGIN OPENSSH PRIVATE KEY-----\n{_PEM_BODY}\n"
        "-----END OPENSSH PRIVATE KEY-----\nafter",
        f"before\n{MASK}\nafter",
    ),
    _hides(
        "a private key cut off before its footer",
        "key follows\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234567890",
        f"key follows\n{MASK}",
    ),
    _hides(
        "a private key cut off before the header of the next one",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nlog line\n"
        "-----BEGIN PRIVATE KEY-----\nMIIEvA\n-----END PRIVATE KEY-----\ntail",
        f"{MASK}{MASK}\ntail",
    ),
    _hides("a private key header alone", "-----BEGIN RSA PRIVATE KEY-----", MASK),
    _hides(
        "headers one after the other",
        "-----BEGIN PRIVATE KEY-----" * 3,
        f"{MASK}{MASK}{MASK}",
    ),
    # What is random-looking or secret-sounding and is not one stays as it is.
    _keeps("a git commit", "commit 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 on main"),
    _keeps("a uuid", "request id 550e8400-e29b-41d4-a716-446655440000 took 12ms"),
    _keeps("a path", "serving /var/www/apps/shop-example-com/current/public"),
    _keeps("a route of the console", "/databases/shop_prod/data?tab=rows"),
    _keeps("a url with no credential", "listening on http://localhost:3000"),
    _keeps("a url with a port", "GET http://db.internal:5432/shop 200"),
    _keeps(
        "a name that only contains a sensitive word",
        "the tokenizer=spacy_model_big loaded; bypass=allowed-for-all",
    ),
    _keeps("a short value", "password: true"),
    _keeps("a word that only ends like pass", "bypass=disabled-for-now"),
    _keeps("a word that only starts like pass", "passed: all tests of the shop"),
    _keeps("the word cookie in a sentence", "the cookie banner was shown"),
    _keeps("a cookie name with nothing set", "cookie: none"),
    _keeps("a number", "token_expiration_hours=12"),
    _keeps("a request to the tokens endpoint", "GET /api/auth/tokens?limit=10 200"),
    _keeps("a public key", "-----BEGIN PUBLIC KEY-----"),
    _keeps("a certificate", "-----BEGIN CERTIFICATE-----"),
    _keeps("a javascript error", "TypeError: Cannot read properties of undefined (reading 'rows')"),
    _keeps("nothing", ""),
)


@dataclass(frozen=True)
class VariableCase:
    """
    One environment variable and whether it is a secret: what both sides judge it as.

    Attributes:
        name: The variable's name.
        value: Its value.
        secret: Whether :func:`noust.core.secret_detection.classify` calls it a secret, with
            no mark of the operator's. The console hides a variable it adds by hand by the
            same rule (``panel/src/lib/looksSecret.ts``), and runs this table through it.
    """

    name: str
    value: str
    secret: bool


def _secret(name: str, value: str) -> VariableCase:
    return VariableCase(name, value, True)


def _plain(name: str, value: str) -> VariableCase:
    return VariableCase(name, value, False)


#: What a variable's name and value say, decided the way ``classify`` decides it. Only what the
#: console can decide is here, which is all of it: the vendor shapes, a JWT, a password in an
#: address, a long random value, and the names, with what a framework bakes into its client.
VARIABLE_CASES: tuple[VariableCase, ...] = (
    # By the name alone.
    _secret("DB_PASSWORD", "hunter2"),
    _secret("MAIL_PASS", "x"),
    _secret("MYSQL_PWD", "hunter2"),
    _secret("GITHUB_TOKEN", "x"),
    _secret("authToken", "x"),
    _secret("apiKey", "x"),
    _secret("SLACK_WEBHOOK", "https://hooks.example.test/T000/B000"),
    _secret("TOKEN_EXPIRATION_HOURS", "12"),
    _plain("COMPASS", "x"),
    _plain("PWD", "/var/www/apps/shop-example-com"),
    _plain("KEYBOARD_LAYOUT", "us"),
    _plain("MONKEY", "banana"),
    _plain("PORT", "3000"),
    _plain("API_URL", "https://api.example.com"),
    _plain("", "nothing"),
    # A name a framework bakes into the client bundle is public, unless the rest of it says a password.
    _plain("NEXT_PUBLIC_API_KEY", "pk_abc"),
    _plain("VITE_API_SECRET", "abc"),
    _plain("SSH_PUBLIC_KEY", "ssh-rsa AAAA"),
    _secret("PUBLIC_DB_PASSWORD", "x"),
    _secret("NEXT_PUBLIC_TOKEN", "x"),
    # By the value, whatever the name.
    _secret("PAYMENTS", "sk_live_4eC39HqLyjWDarjtT1zdp7dc"),
    _secret("NEXT_PUBLIC_STRIPE", "sk_live_4eC39HqLyjWDarjtT1zdp7dc"),
    _secret("CI", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
    _secret("CLOUD", "AKIAIOSFODNN7EXAMPLE"),
    _secret(
        "CHAT", "https://hooks.slack.com/services/T00000000/B00000000/abcdefghijklmnopqrstuvwx"
    ),
    _secret("ALERTS", "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123"),
    _secret("DATABASE_URL", "postgres://app:hunter22@db.internal:5432/shop"),
    _secret("CACHE", "redis://:s3cr3tvalue@cache:6379/0"),
    _plain("DATABASE_HOST", "postgres://db.internal:5432/shop"),
    _secret(
        "SESSION_SAMPLE",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
    ),
    _secret("NOTE", "-----BEGIN RSA PRIVATE KEY-----"),
    _secret("PUBLIC_KEY", "-----BEGIN PRIVATE KEY-----"),
    _plain("CERT", "-----BEGIN CERTIFICATE-----"),
    # A long random value is one on its shape; what is random-looking for another reason is not.
    _secret("SESSION_NOTE", "Zq8!vN3#xL7@pR2$tK9%wB5^"),
    _plain("APP_NAME", "my-shop-application-production"),
    _plain("COMMIT", "3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39"),
    _plain("REQUEST_ID", "550e8400-e29b-41d4-a716-446655440000"),
    _plain("HOME_PAGE", "https://shop.example.com/some/very/long/path/with/MixedCase123"),
    _plain("DATA_DIR", "/var/www/apps/shop-example-com/current/Public_9"),
    _plain("EMPTY", ""),
)
