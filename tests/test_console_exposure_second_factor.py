# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust console expose`` says which second factor is missing, and how to give it (item 211).

The refusal always led with "an account can sign in without a second factor", also when no account
existed and what lacked it was the access token's own (a person who had run ``noust 2fa enroll`` and
not ``confirm`` read it as "I did enable it"). What is pinned: the headline is the case (an account,
with its name; several; the last owner, who cannot be disabled; the token; the token with an enrolment
started and never confirmed), the guard still refuses exactly where it refused, and every command a
refusal offers is run here, as the sentence spells it, against the real command tree.
"""

from __future__ import annotations

import shlex
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from noust.cli.app import cli as root_cli
from noust.cli.app import main
from noust.core import totp
from noust.core.accounts import AccountManager
from noust.core.exceptions import NoustError
from noust.core.logger import Logger
from noust.core.server_text import ServerText, commands_of
from noust.managers import console_exposure
from noust.managers.console_exposure import second_factor_refusal
from noust.web.auth import STATE_DIR_ENV, SecurityConfig, TokenManager
from tests.support.web_accounts import (  # noqa: F401 - fixtures used by name
    PASSWORD,
    build,
    cheap_hashes,
    make_account,
    store,
)

PREFIX = "console_exposure.second_factor_"


@pytest.fixture
def console(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A console whose state is in the sandbox, for the code and for the commands alike."""
    monkeypatch.setenv(STATE_DIR_ENV, str(sandbox / "state"))
    build(sandbox)
    return sandbox


def make_owner(username: str, *, mfa: bool = True) -> None:
    """An account that holds the owner role, as the first account of a server does."""
    manager = AccountManager()
    account = manager.create(username, "admin", roles=["admin", "owner"], password=PASSWORD)
    if mfa:
        secret = manager.begin_totp(account.id)
        assert manager.confirm_totp(account.id, totp.totp_now(secret)) is not None


def refusal() -> ServerText:
    sentence = second_factor_refusal()
    assert sentence is not None
    return sentence


def run(*words: str, stdin: str | None = None) -> str:
    result = CliRunner().invoke(root_cli, list(words), input=stdin)
    assert result.exit_code == 0, result.output
    return result.output


def as_words(command: str, **given: str) -> list[str]:
    """What a person types after ``noust``, with the placeholders of the sentence filled in."""
    text = command
    for placeholder, value in given.items():
        text = text.replace(placeholder, value)
    words = shlex.split(text)
    assert words[0] == "noust"
    return words[1:]


# -- the headline is the case ----------------------------------------------------------------------


class TestAnAccount:
    def test_one_account_is_named(self, console: Path) -> None:
        make_owner("maria")
        make_account("bob", "operator", mfa=False)

        said = refusal()

        assert said.code == PREFIX + "account"
        assert said.params["name"] == "bob"
        assert said.params["disable_command"] == "noust user disable bob"
        assert "bob" in said.text
        assert "without a second factor" in said.text
        # What the way out says, so that a person who enabled the token's own is not misled.
        assert "authenticator or a passkey" in (said.hint or "")
        assert "access token" in (said.hint or "")
        assert "noust user disable bob" in (said.hint or "")

    def test_the_last_owner_is_not_told_to_be_disabled(self, console: Path) -> None:
        make_owner("maria", mfa=False)

        said = refusal()

        assert said.code == PREFIX + "last_owner"
        assert said.params == {"name": "maria"}
        assert "noust user disable" not in (said.hint or "")
        assert "authenticator or a passkey" in (said.hint or "")

    def test_an_owner_among_other_owners_can_be(self, console: Path) -> None:
        make_owner("maria")
        make_owner("jorge", mfa=False)

        said = refusal()

        assert said.code == PREFIX + "account"
        assert said.params["name"] == "jorge"

    def test_an_account_of_an_identity_provider_alone_counts_the_same(self, console: Path) -> None:
        make_owner("maria")
        make_account("sso", "operator", mfa=False)

        assert refusal().params["name"] == "sso"

    def test_several_are_counted_and_named_in_order(self, console: Path) -> None:
        make_owner("maria")
        make_account("zoe", "operator", mfa=False)
        make_account("bob", "operator", mfa=False)

        said = refusal()

        assert said.code == PREFIX + "accounts"
        assert said.params["count"] == 2
        assert said.params["names"] == "bob, zoe"
        assert said.params["disable_command"] == "noust user disable bob"

    def test_a_long_list_is_cut_short(self, console: Path) -> None:
        make_owner("maria")
        for index in range(8):
            make_account(f"user{index}", "operator", mfa=False)

        said = refusal()

        assert said.params["count"] == 8
        assert said.params["names"] == "user0, user1, user2, user3, user4, ..."

    def test_an_account_that_cannot_sign_in_does_not_count(self, console: Path) -> None:
        make_owner("maria")
        make_account("old", "operator", mfa=False)
        AccountManager().disable("old")

        assert second_factor_refusal() is None

    def test_the_tokens_second_factor_does_not_stand_in_for_an_account_s(
        self, console: Path
    ) -> None:
        make_owner("maria", mfa=False)
        manager = TokenManager(SecurityConfig())
        secret = manager.begin_totp_enrollment()
        assert manager.confirm_totp_enrollment(totp.totp_now(secret)) is not None

        assert refusal().code == PREFIX + "last_owner"

    def test_every_account_holding_one_leaves_nothing_in_the_way(self, console: Path) -> None:
        make_owner("maria")
        make_account("bob", "operator")

        assert second_factor_refusal() is None

    def test_the_accounts_that_cannot_be_read_are_not_guessed_at(
        self, console: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(self: AccountManager) -> list[object]:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(AccountManager, "list_all", broken)

        said = refusal()

        assert said.code == PREFIX + "unreadable"
        assert "database is locked" in said.text
        assert said.params["stats_command"] == "noust store stats"

    def test_a_noust_error_reading_them_says_the_same(
        self, console: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(self: AccountManager) -> list[object]:
            raise NoustError("the store is sealed")

        monkeypatch.setattr(AccountManager, "list_all", broken)

        assert refusal().code == PREFIX + "unreadable"


class TestTheToken:
    def test_before_any_account_it_is_the_token_that_lacks_it(self, console: Path) -> None:
        said = refusal()

        assert said.code == PREFIX + "token"
        assert "access token" in said.text
        assert "account" not in said.text.replace("access token", "")
        assert said.params["enroll_command"] == "noust 2fa enroll"
        assert said.params["confirm_command"] == "noust 2fa confirm CODE"
        assert said.params["create_command"] == "noust user create NAME --role admin"

    def test_an_enrolment_started_and_never_confirmed_is_said_so(self, console: Path) -> None:
        run("2fa", "enroll")

        said = refusal()

        assert said.code == PREFIX + "token_pending"
        assert "never confirmed" in said.text
        assert said.params == {
            "enroll_command": "noust 2fa enroll",
            "confirm_command": "noust 2fa confirm CODE",
        }
        assert "noust 2fa confirm CODE" in (said.hint or "")

    def test_a_confirmed_one_lets_it_through(self, console: Path) -> None:
        manager = TokenManager(SecurityConfig())
        secret = manager.begin_totp_enrollment()
        assert manager.confirm_totp_enrollment(totp.totp_now(secret)) is not None

        assert second_factor_refusal() is None

    def test_a_passkey_of_the_token_counts_as_one(
        self, console: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(console_exposure, "_master_second_factor", lambda: True)

        assert second_factor_refusal() is None


# -- what is offered is what works -------------------------------------------------------------------


class TestEveryCommandOffered:
    def test_the_enrolment_the_token_case_offers_works_and_ends_the_refusal(
        self, console: Path
    ) -> None:
        said = refusal()
        assert said.code == PREFIX + "token"

        run(*as_words(str(said.params["enroll_command"])))
        pending = refusal()
        assert pending.code == PREFIX + "token_pending"

        secret = TokenManager(SecurityConfig()).pending_totp_secret()
        assert secret is not None
        run(*as_words(str(pending.params["confirm_command"]), CODE=totp.totp_now(secret)))

        assert second_factor_refusal() is None

    def test_the_account_the_token_case_offers_is_made_and_then_asks_for_its_own(
        self, console: Path
    ) -> None:
        said = refusal()

        run(
            *as_words(str(said.params["create_command"]), NAME="ana"),
            stdin=f"{PASSWORD}\n{PASSWORD}\n",
        )

        assert AccountManager().find("ana") is not None
        # The token's own second factor no longer matters: the account must hold one.
        again = refusal()
        assert again.code == PREFIX + "last_owner"
        assert again.params == {"name": "ana"}

    def test_the_disable_an_account_s_case_offers_works_and_ends_the_refusal(
        self, console: Path
    ) -> None:
        make_owner("maria")
        make_account("bob", "operator", mfa=False)
        said = refusal()

        run(*as_words(str(said.params["disable_command"])))

        assert second_factor_refusal() is None

    def test_the_plural_s_command_is_for_an_account_that_can_be_disabled(
        self, console: Path
    ) -> None:
        make_owner("maria", mfa=False)
        make_account("bob", "operator", mfa=False)
        said = refusal()
        assert said.code == PREFIX + "accounts"

        run(*as_words(str(said.params["disable_command"])))

        assert refusal().code == PREFIX + "last_owner"

    def test_the_store_check_of_the_unreadable_case_runs(self, console: Path) -> None:
        run("store", "stats")

    @pytest.mark.parametrize(
        ("code", "commands"),
        [
            ("account", ("disable_command",)),
            ("last_owner", ()),
            ("accounts", ("disable_command",)),
            ("token", ("confirm_command", "create_command", "enroll_command")),
            ("token_pending", ("confirm_command", "enroll_command")),
            ("unreadable", ("stats_command",)),
        ],
    )
    def test_each_sentence_gives_its_commands_as_values_and_never_inside_its_words(
        self, code: str, commands: tuple[str, ...]
    ) -> None:
        from noust.core.server_text import CATALOG

        # A value that is a command is shown as it is by the console; one written into the words
        # would be translated with them, and could not be run from what the test reads.
        assert commands_of(PREFIX + code) == commands
        for key in (PREFIX + code, PREFIX + code + ".hint"):
            assert "noust " not in CATALOG.get(key, "")


# -- what the operator reads ---------------------------------------------------------------------------


class TestAtTheCommandLine:
    def test_the_headline_and_the_way_out_are_printed_and_nothing_is_published(
        self, console: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # What the error boundary prints: the headline as an error and the fix under it.
        said: list[str] = []
        monkeypatch.setattr(
            Logger, "_write", lambda self, message, newline=True: said.append(message)
        )
        monkeypatch.setattr(console_exposure, "require_server_role", lambda key: None)
        run("2fa", "enroll")

        code = main(["console", "expose", "--domain", "console.example.com", "--yes"])

        printed = "\n".join(said)
        assert code == 1
        assert "started and never confirmed" in printed
        # The fix is on the screen as well, with the command as it is typed.
        assert "noust 2fa confirm CODE" in printed
