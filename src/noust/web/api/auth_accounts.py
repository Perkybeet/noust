# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Accounts, invitations and separation-of-duties exceptions, over HTTP.

A thin client of :class:`noust.core.accounts.AccountManager`, the same manager
``noust user`` drives: every rule - the password policy, the separation of
duties, single-use invitations - is enforced there, not here. What this module
adds is what only the console knows: that disabling or removing an account
also ends its sessions and tokens, that the first ``admin`` account adopts the
tokens issued before accounts existed, and who did it, for the audit log.

Mounted under ``/api/auth`` by :mod:`noust.web.api.auth`, so a central's fleet
token never reaches it (``noust.web.auth.FLEET_REFUSED_PREFIXES``). Managing
accounts needs ``accounts.manage`` (the ``security`` role, and the master
token), every change in sudo mode; reading them ``accounts.read``. Accepting
an invitation is public: the invitation code is the credential, and a wrong
one is counted by the same lockout as a wrong password.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from noust.core.access.builtin import ROLE_OWNER
from noust.core.access.roles import RoleStore
from noust.core.accounts import Account, AuthenticationFailed, SodException
from noust.core.accounts.local_login import load_policy as load_local_login
from noust.core.accounts.mail import AccountMailer, console_public_url, mail_invitation
from noust.core.accounts.model import ROLE_ADMIN, AccountError, clean_email
from noust.core.accounts.reset import (
    LIFETIME_MINUTES,
    IssuedReset,
    PasswordResets,
    ResetRefused,
)
from noust.core.audit import record as audit_record
from noust.core.ens.profile import is_ens
from noust.core.exceptions import EmailError
from noust.core.server_text import say
from noust.core.teams.onboarding import invite_to_team
from noust.web.api.deps import CodedText, NoustErrorRoute, caller_account, require_elevated
from noust.web.auth import (
    actor_label,
    audit_event,
    get_client_ip,
    record_auth_failure,
    require_auth,
)
from noust.web.permissions.principal import actor_of
from noust.web.refusal import refusal
from noust.web.server import get_token_manager

logger = logging.getLogger(__name__)

router = APIRouter(route_class=NoustErrorRoute)


def account_mailer() -> AccountMailer:
    """
    Returns:
        The mailer that sends an invitation or a reset link. Module level so a test
        can stand in another.
    """
    return AccountMailer()


def ens_profile_active() -> bool:
    """
    Returns:
        Whether the ENS profile is on. Module level so a test can stand in another.
    """
    return is_ens()


def password_reset_offered() -> bool:
    """
    Whether a person may ask for a password reset link.

    There must be a way to send mail and a public address for the link, local sign-in
    must exist to be reset, and the ENS profile recovers accounts through a security
    officer (an invitation), never through an inbox.

    Returns:
        True when the sign-in page should offer it.
    """
    return not ens_profile_active() and load_local_login().enabled and account_mailer().ready()


class AccountInfo(BaseModel):
    """
    One account, with no secret in it.

    Attributes:
        id: Store id.
        username: Sign-in name.
        display_name: How the console greets them.
        role: The first of the five roles of 3.1 among its roles (``viewer`` when none is): what
            a client written before 4.1 reads. What the account may do is ``roles``.
        roles: Every role it holds, in order (the list is ``GET /api/roles``).
        permissions: What the roles hold together, sorted: the account's effective permissions
            outside any team.
        owner: Whether it holds the owner role.
        status: ``active``, ``disabled``, ``locked`` or ``invited``.
        person_ref: Who the account belongs to, for separation of duties.
        email: Where its invitations and password resets are mailed.
        mfa_enabled: Whether a second factor is enrolled: an authenticator
            or a passkey.
        passkeys: How many passkeys it has.
        backup_codes_remaining: Unused recovery codes.
        last_login_at: Last successful sign-in, UNIX seconds.
        last_login_ip: Where it came from.
        failures_since_login: Refused attempts since then.
        locked_until: End of a lockout in force, UNIX seconds.
        notice_accepted_at: When the usage notice was last accepted.
        password_changed_at: When the password was last set.
        created_at: When the account was created.
        created_by: Who created it.
        disabled_at: When it was disabled.
        disabled_reason: Why.
    """

    id: int
    username: str
    display_name: str
    role: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    owner: bool = False
    status: str
    person_ref: str | None = None
    email: str | None = None
    mfa_enabled: bool
    passkeys: int = 0
    backup_codes_remaining: int
    last_login_at: float | None = None
    last_login_ip: str | None = None
    failures_since_login: int = 0
    locked_until: float | None = None
    notice_accepted_at: float | None = None
    password_changed_at: float | None = None
    created_at: float
    created_by: str | None = None
    disabled_at: float | None = None
    disabled_reason: str | None = None

    @classmethod
    def of(cls, account: Account, table: dict[str, frozenset[str]] | None = None) -> AccountInfo:
        """
        Args:
            account: The account.
            table: What every role holds now, by name, when the caller describes several accounts
                and has read it once.

        Returns:
            Its public description.
        """
        public = account.to_dict()
        held = (
            RoleStore().permissions_for(account.roles)
            if table is None
            else _union(account.roles, table)
        )
        return cls(
            **{name: public[name] for name in _ACCOUNT_FIELDS},
            roles=list(account.roles),
            permissions=sorted(held),
            owner=ROLE_OWNER in account.roles,
        )


def _union(names: tuple[str, ...], table: dict[str, frozenset[str]]) -> frozenset[str]:
    """
    Args:
        names: An account's roles.
        table: What every role holds now, by name.

    Returns:
        What they hold together; a viewer's when none of them is a role any more.
    """
    known = [table[name] for name in names if name in table]
    return frozenset().union(*known) if known else table.get("viewer", frozenset())


#: The fields of :class:`AccountInfo`, read from ``Account.to_dict()``;
#: spelled out because the model's own field list is named differently in
#: pydantic 1 and 2.
_ACCOUNT_FIELDS = (
    "id",
    "username",
    "display_name",
    "role",
    "status",
    "person_ref",
    "email",
    "mfa_enabled",
    "passkeys",
    "backup_codes_remaining",
    "last_login_at",
    "last_login_ip",
    "failures_since_login",
    "locked_until",
    "notice_accepted_at",
    "password_changed_at",
    "created_at",
    "created_by",
    "disabled_at",
    "disabled_reason",
)


class SeparationConflict(BaseModel):
    """
    A person holding roles that should not go together.

    Attributes:
        person_ref: The person.
        accounts: Their accounts, with the role of each.
        exception: Whether a documented exception covers them.
    """

    person_ref: str
    accounts: list[dict[str, str]]
    exception: bool


class AccountsResponse(BaseModel):
    """
    Every account, and any person holding incompatible roles.

    Attributes:
        accounts: The accounts, by username.
        conflicts: People with incompatible roles, exception or not.
    """

    accounts: list[AccountInfo]
    conflicts: list[SeparationConflict]


class AccountCreate(BaseModel):
    """
    A new account with a password.

    Attributes:
        username: Sign-in name.
        role: Its role; or ``roles``, when it holds several.
        roles: Every role it is to hold, the one it is known by first. The first account a server
            has is made its owner as well, unless a framework keeps duties apart.
        password: Its first password, checked against the policy.
        display_name: How the console greets them.
        person_ref: Who it belongs to, such as an e-mail address.
    """

    username: str = Field(min_length=2, max_length=64)
    role: str | None = None
    roles: list[str] | None = Field(default=None, max_length=32)
    password: str = Field(max_length=1024)
    display_name: str | None = Field(default=None, max_length=128)
    person_ref: str | None = Field(default=None, max_length=254)


class AccountUpdate(BaseModel):
    """
    Changes to an account; a field left out is kept.

    Attributes:
        role: A new role, which takes the place of the first one the account holds.
        roles: Every role it is to hold from now on; set instead of ``role`` to change several.
        display_name: A new display name.
        person_ref: A new person reference; empty clears it.
        email: A new address for invitations and password resets; empty clears it.
    """

    role: str | None = None
    roles: list[str] | None = Field(default=None, max_length=32)
    display_name: str | None = Field(default=None, max_length=128)
    person_ref: str | None = Field(default=None, max_length=254)
    email: str | None = Field(default=None, max_length=254)


class AccountDisable(BaseModel):
    """
    Why an account is being disabled.

    Attributes:
        reason: One sentence, for the record.
    """

    reason: str | None = Field(default=None, max_length=500)


class InvitationCreate(BaseModel):
    """
    An invitation: a new account, or a recovery for an existing one.

    Attributes:
        username: The account's name.
        role: The role of a new account; ignored for an existing one.
        roles: Several roles for a new account, instead of ``role``.
        display_name: Display name of a new account.
        person_ref: Person reference of a new account. Optional: the e-mail address stands
            for it when it is not given, so the invitation needs one address, not two.
        expires_hours: How long the code is valid.
        team: The team a new account joins, instead of the default one.
        team_role: Its role there (``viewer``, ``operator``, ``admin`` or
            ``owner``); ``viewer`` when only ``team`` is given.
        email: Where to mail the invitation, and who the person is unless ``person_ref`` says.
            The account keeps the address, and the code is returned whether the mail goes or
            not. A ``person_ref`` alone, as before, names the person and mails nothing.
    """

    username: str = Field(min_length=2, max_length=64)
    role: str | None = None
    roles: list[str] | None = Field(default=None, max_length=32)
    display_name: str | None = Field(default=None, max_length=128)
    person_ref: str | None = Field(default=None, max_length=254)
    expires_hours: int = Field(default=24, ge=1, le=24 * 14)
    team: str | None = Field(default=None, max_length=40)
    team_role: str | None = Field(default=None, max_length=16)
    email: str | None = Field(default=None, max_length=254)


class InvitationIssued(BaseModel):
    """
    An invitation code, shown exactly once.

    Attributes:
        account: The account it is for.
        code: The code; only its digest is stored.
        expires_in: Seconds it is valid for.
        public_url: The address the console's links are built from (``web.public_url``), or
            None when the server was never told one. Without it the console can only build the
            link from the address it was opened at, which through an SSH tunnel is a local one
            that means nothing to the person invited, and says so.
        emailed: Whether the invitation was also mailed to the address given.
        email_error: Why it was not, when it was asked for and did not go: the invitation
            exists, and its code is handed over by hand.
        email_error_hint: How to fix it, when there is a way.
        email_error_coded: ``email_error`` as a code and its values, for the console to say
            in its language (``mail.no_transport``, ``mail.no_public_url``,
            ``invitation.mail_failed``).
    """

    account: AccountInfo
    code: str
    expires_in: int
    public_url: str | None = None
    emailed: bool = False
    email_error: str | None = None
    email_error_hint: str | None = None
    email_error_coded: CodedText | None = None


class InvitationCode(BaseModel):
    """
    An invitation code presented to open it.

    Attributes:
        code: The code, as received.
    """

    code: str = Field(max_length=128)


class InvitationNotice(BaseModel):
    """
    The usage notice an invited person accepts with their invitation.

    Attributes:
        text: The notice.
        version: Its version, to send back.
    """

    text: str
    version: str


class InvitationRecovery(BaseModel):
    """
    What finishing an invitation that recovers an existing account ends, told before it is finished.

    Attributes:
        sessions: How many of the account's sessions are signed out.
        tokens: The names of its tokens that are revoked.
        passkeys: How many of its passkeys are removed.
    """

    sessions: int
    tokens: list[str]
    passkeys: int


class InvitationOpened(BaseModel):
    """
    What an invited person needs to finish: who they are, and their authenticator.

    Attributes:
        username: The account's name.
        display_name: Its display name.
        role: Its role.
        totp_secret: The authenticator secret to enrol, shown here only.
        totp_uri: The ``otpauth://`` URI for the QR code.
        password_min_length: The shortest password accepted.
        notice: The usage notice to accept, when one is configured.
        recovery: For an invitation that recovers an existing account, what finishing it ends;
            null for a new account.
    """

    username: str
    display_name: str
    role: str
    totp_secret: str
    totp_uri: str
    password_min_length: int
    notice: InvitationNotice | None = None
    recovery: InvitationRecovery | None = None


class InvitationAccept(BaseModel):
    """
    Finishing an invitation.

    Attributes:
        code: The invitation code.
        password: The chosen password.
        totp_code: A current code from the enrolled authenticator.
        notice_version: The version of the usage notice accepted, when one
            is configured.
    """

    code: str = Field(max_length=128)
    password: str = Field(max_length=1024)
    totp_code: str = Field(max_length=64)
    notice_version: str | None = Field(default=None, max_length=64)


class InvitationAccepted(BaseModel):
    """
    An account that is now active.

    Attributes:
        username: Its name, to sign in with.
        backup_codes: Single-use recovery codes, shown exactly once.
    """

    username: str
    backup_codes: list[str]


class ExceptionInfo(BaseModel):
    """
    A documented exception to the separation of duties.

    Attributes:
        id: Store id.
        person_ref: The person it covers.
        reason: Why it exists.
        expires_at: When it stops applying, UNIX seconds.
        created_at: When it was recorded.
        created_by: Who recorded it.
        revoked_at: When it was withdrawn early.
        in_force: Whether it applies now.
    """

    id: int
    person_ref: str
    reason: str
    expires_at: float
    created_at: float
    created_by: str | None = None
    revoked_at: float | None = None
    in_force: bool

    @classmethod
    def of(cls, exception: SodException) -> ExceptionInfo:
        """
        Args:
            exception: The exception.

        Returns:
            Its description.
        """
        return cls(**exception.to_dict())


class ExceptionCreate(BaseModel):
    """
    A separation-of-duties exception to record.

    Attributes:
        person_ref: The person it covers.
        reason: Why; what an auditor reads.
        days: How long it applies.
    """

    person_ref: str = Field(min_length=1, max_length=254)
    reason: str = Field(min_length=10, max_length=1000)
    days: int = Field(ge=1, le=366)


class ExceptionsResponse(BaseModel):
    """
    Every exception ever recorded.

    Attributes:
        exceptions: Newest first.
    """

    exceptions: list[ExceptionInfo]


class AccountActionResponse(BaseModel):
    """
    An account after an action on it.

    Attributes:
        account: The account.
        message: What was done.
    """

    account: AccountInfo
    message: str


#: What an account may not do to itself, by the action asked: the sentence that says it.
_OWN_ACCOUNT = {
    "change_person": "accounts_api.own_account_change_person",
    "change_role": "accounts_api.own_account_change_role",
    "remove": "accounts_api.own_account_remove",
    "disable": "accounts_api.own_account_disable",
    "enable": "accounts_api.own_account_enable",
    "unlock": "accounts_api.own_account_unlock",
    "reset_second_factor": "accounts_api.own_account_reset_second_factor",
}


def _refuse_self(session: dict[str, Any], username: str, action: str) -> None:
    """
    Refuse an action on one's own account that another person has to take.

    Nobody changes or elevates their own account, whatever the profile (item
    83: an administrator now holds ``accounts.manage`` on a standard server, so
    this is what stops a stolen session from granting itself a role, ending the
    second factor it would be asked for, or unblocking itself). Another
    administrator can, and the root CLI still can. Who "oneself" is comes from
    the account id - a session's account, or the owner of the token making the
    call - never from a username a token's payload does not carry.

    Args:
        session: The authenticated payload.
        username: The account acted on.
        action: What was attempted, for the message.

    Raises:
        AccountError: When the account is the caller's own.
    """
    caller = caller_account(session)
    target = get_token_manager().accounts.find(username)
    own = (caller is not None and target is not None and caller.id == target.id) or (
        bool(session.get("username")) and str(session["username"]) == username.strip().lower()
    )
    if own:
        raise AccountError.from_text(say(_OWN_ACCOUNT[action]))


def _after_role_granted(account: Account) -> None:
    """
    Hand the tokens issued before accounts existed to the first admin account.

    Args:
        account: An account that just became ``admin`` or an owner.
    """
    if ROLE_ADMIN not in account.roles and ROLE_OWNER not in account.roles:
        return
    token_manager = get_token_manager()
    first = token_manager.accounts.first_admin()
    if first is not None and first.id == account.id:
        token_manager.adopt_unowned_tokens(account.id)


@router.post("/invitations/open", response_model=InvitationOpened)
def open_invitation(request: Request, body: InvitationCode) -> InvitationOpened:
    """
    Open an invitation: say who it is for and hand out the authenticator to enrol.

    Args:
        request: The incoming request.
        body: The invitation code.

    Returns:
        The account, its authenticator secret and the notice to accept.

    Raises:
        HTTPException: 401 ``invalid_invitation`` for a code that is unknown,
            used or expired - counted by the lockout like a wrong password.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    try:
        account, secret = token_manager.accounts.open_invitation(body.code)
    except AuthenticationFailed as exc:
        record_auth_failure(client_ip, "/api/auth/invitations/open", "invitation")
        raise _invalid_invitation() from exc
    from noust.web.api.auth import enrollment_uri

    policy = token_manager.policy()
    version = policy.notice_version
    ends = token_manager.what_a_recovery_ends(account)
    return InvitationOpened(
        username=account.username,
        display_name=account.display_name,
        role=account.role,
        totp_secret=secret,
        totp_uri=enrollment_uri(secret, account.username),
        password_min_length=policy.password_min_length,
        notice=InvitationNotice(text=policy.notice_text.strip(), version=version)
        if version
        else None,
        recovery=InvitationRecovery(**ends) if ends is not None else None,
    )


@router.post("/invitations/accept", response_model=InvitationAccepted)
def accept_invitation(request: Request, body: InvitationAccept) -> InvitationAccepted:
    """
    Finish an invitation: set the password, confirm the authenticator.

    An invitation that recovers an existing account signs out its sessions, revokes its tokens and
    removes its passkeys, as opening it said (``recovery``).

    Args:
        request: The incoming request.
        body: The code, the password, a code from the authenticator and the
            notice accepted.

    Returns:
        The account's name and its backup codes, shown exactly once.

    Raises:
        HTTPException: 401 ``invalid_invitation`` for a code that is not a
            live invitation.
        ValidationError: When the password is refused or the authenticator
            code does not match; the invitation stays usable.
    """
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    try:
        account, codes, ended = token_manager.accept_invitation(
            body.code, body.password, body.totp_code, notice_version=body.notice_version
        )
    except AuthenticationFailed as exc:
        record_auth_failure(client_ip, "/api/auth/invitations/accept", "invitation")
        raise _invalid_invitation() from exc
    _after_role_granted(account)
    detail = "invitation accepted, password and authenticator set"
    if ended is not None:
        detail += (
            f"; account recovered: {ended['sessions']} session(s) signed out, "
            f"{len(ended['tokens'])} token(s) revoked, {ended['passkeys']} passkey(s) removed"
        )
    audit_event(
        "user.activate",
        "success",
        client_ip=client_ip,
        session={"account_id": account.id, "username": account.username},
        target=f"account:{account.username}",
        detail=detail,
    )
    return InvitationAccepted(username=account.username, backup_codes=codes)


class PasswordResetRequest(BaseModel):
    """
    Asking for a link to choose a new password.

    Attributes:
        identifier: The account's name, or the address its mail goes to.
    """

    identifier: str = Field(min_length=1, max_length=254)


class PasswordResetConfirm(BaseModel):
    """
    Choosing the new password with the link.

    Attributes:
        code: The code the link carried.
        password: The new password; checked against the policy.
        second_factor: A code of the account's authenticator, or one of its backup codes.
    """

    code: str = Field(max_length=128)
    password: str = Field(max_length=1024)
    second_factor: str = Field(max_length=64)


class PasswordResetAsked(BaseModel):
    """
    The one answer to a request for a link.

    Attributes:
        message: What happens next, the same whether or not the account exists.
        expires_in_minutes: How long a link lives.
    """

    message: str
    expires_in_minutes: int


class PasswordResetDone(BaseModel):
    """
    The reset worked.

    Attributes:
        success: Always true here.
        message: What to do next.
    """

    success: bool
    message: str


def _mail_reset_link(issued: IssuedReset, client_ip: str) -> None:
    """
    Send a reset link after the response went, so how long it takes says nothing.

    Args:
        issued: The link.
        client_ip: Where the request came from, for the record.
    """
    try:
        account_mailer().send_reset(issued.address, issued.account.username, issued.code)
    except (EmailError, AccountError) as exc:
        logger.warning("A password reset link could not be mailed: %s", exc.message)
        audit_event(
            "auth.password.reset_request",
            "failure",
            client_ip=client_ip,
            target=f"account:{issued.account.username}",
            detail="the mail could not be sent",
        )


@router.post("/password-reset/request", response_model=PasswordResetAsked, status_code=202)
def request_password_reset(
    request: Request, body: PasswordResetRequest, background: BackgroundTasks
) -> PasswordResetAsked:
    """
    Ask for a link to choose a new password, mailed to the account's address.

    Anonymous. The answer is the same whether the account exists, has an address or
    has anything to reset: nothing says which, and the mail is sent after the answer.

    Args:
        request: The incoming request.
        body: The account's name or address.
        background: Where the mail is sent from.

    Returns:
        What happens next.

    Raises:
        HTTPException: 404 ``reset_unavailable`` when the server has no mail channel,
            has local sign-in off, or an ENS framework is on.
    """
    if not password_reset_offered():
        raise refusal(404, say("signin.reset_unavailable"), error="reset_unavailable")
    client_ip = get_client_ip(request)
    issued = PasswordResets(get_token_manager().accounts).request(
        body.identifier, client_ip=client_ip
    )
    if issued is not None:
        background.add_task(_mail_reset_link, issued, client_ip)
    audit_event(
        "auth.password.reset_request",
        "success",
        client_ip=client_ip,
        target=f"account:{issued.account.username}" if issued else None,
        detail="link issued" if issued else "nothing to send",
    )
    return PasswordResetAsked(
        message=(
            "If the account exists and has an address, a link to choose a new password "
            "is on its way."
        ),
        expires_in_minutes=LIFETIME_MINUTES,
    )


@router.post("/password-reset/confirm", response_model=PasswordResetDone)
def confirm_password_reset(request: Request, body: PasswordResetConfirm) -> PasswordResetDone:
    """
    Choose a new password with a mailed link and a code of the second factor.

    Anonymous. The link is single-use; the account's other sessions are signed out.
    A wrong second factor counts like a wrong password at sign-in (it can lock the
    account) and leaves the link usable.

    Args:
        request: The incoming request.
        body: The code of the link, the new password and a second factor code.

    Returns:
        A confirmation.

    Raises:
        HTTPException: 401 ``invalid_reset`` for a link that is unknown, used or
            expired; 401 ``invalid_credentials`` for a wrong second factor.
        ValidationError: 400 when the password is refused; the link stays usable.
    """
    from noust.web.api.auth import INVALID_CREDENTIALS, login_failure

    if not password_reset_offered():
        raise refusal(404, say("signin.reset_unavailable"), error="reset_unavailable")
    token_manager = get_token_manager()
    client_ip = get_client_ip(request)
    try:
        account = PasswordResets(token_manager.accounts).redeem(
            body.code, body.password, body.second_factor, client_ip=client_ip
        )
    except ResetRefused as exc:
        record_auth_failure(client_ip, "/api/auth/password-reset/confirm", "reset")
        raise HTTPException(
            status_code=401,
            detail={
                "error": "invalid_reset",
                "detail": exc.message,
                "hint": exc.details,
                "fields": None,
            },
        ) from exc
    except AuthenticationFailed as exc:
        record_auth_failure(client_ip, "/api/auth/password-reset/confirm", "reset")
        raise login_failure("invalid_credentials", INVALID_CREDENTIALS) from exc
    token_manager.sessions.revoke_account(account.id)
    audit_event(
        "auth.password.reset_done",
        "success",
        client_ip=client_ip,
        session={"account_id": account.id, "username": account.username},
        target=f"account:{account.username}",
        detail="password chosen with a mailed link",
    )
    return PasswordResetDone(success=True, message="Password changed. Sign in with the new one.")


def _invalid_invitation() -> HTTPException:
    """
    Returns:
        The one answer to an invitation code that does not open anything.
    """
    return HTTPException(
        status_code=401,
        detail={
            "error": "invalid_invitation",
            "detail": "This invitation is not valid: it may have expired or been used.",
            "hint": "Ask for a new invitation.",
            "fields": None,
        },
    )


@router.get("/accounts", response_model=AccountsResponse)
def list_accounts(session: dict[str, Any] = Depends(require_auth)) -> AccountsResponse:
    """
    List every account, and anyone holding incompatible roles.

    Args:
        session: The authenticated payload.

    Returns:
        The accounts and the separation-of-duties conflicts.
    """
    accounts = get_token_manager().accounts
    table = RoleStore(accounts.store).permission_map()
    return AccountsResponse(
        accounts=[AccountInfo.of(account, table) for account in accounts.list_all()],
        conflicts=[SeparationConflict(**conflict) for conflict in accounts.separation_conflicts()],
    )


@router.post("/accounts", response_model=AccountInfo, status_code=201)
def create_account(
    request: Request, body: AccountCreate, session: dict[str, Any] = Depends(require_elevated)
) -> AccountInfo:
    """
    Create an account with a password.

    This is also how the first account is created, signed in with the master
    token on a server that has none. The person enrols an authenticator at
    their first sign-in, before anything else.

    Args:
        request: The incoming request.
        body: The account.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account.

    Raises:
        ValidationError: When a field or the password is refused.
        AccountError: When the name is taken or the role clashes.
    """
    account = get_token_manager().accounts.create(
        body.username,
        body.role,
        password=body.password,
        display_name=body.display_name,
        person_ref=body.person_ref,
        created_by=actor_label(session),
        roles=body.roles,
        first_account_is_owner=True,
        by=caller_account(session),
    )
    _after_role_granted(account)
    audit_event(
        "user.create",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
        detail=f"role {account.role}",
    )
    return AccountInfo.of(account)


@router.post("/invitations", response_model=InvitationIssued, status_code=201)
def create_invitation(
    request: Request, body: InvitationCreate, session: dict[str, Any] = Depends(require_elevated)
) -> InvitationIssued:
    """
    Invite a person: they set their own password and authenticator.

    For an existing account it is a recovery: accepting it replaces the
    password and the authenticator. The invitation is made whether or not it
    can be mailed: when an address is given and the mail does not go, the
    response says so (``emailed`` false, ``email_error`` and its code) and the
    code is handed over by hand.

    Args:
        request: The incoming request.
        body: Who, with what role, and for how long.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account and the code, shown exactly once, and whether the mail went.

    Raises:
        ValidationError: When a field is refused.
        AccountError: When the role clashes or the account is disabled.
    """
    accounts = get_token_manager().accounts
    address = clean_email(body.email)
    existing = accounts.find(body.username)
    if existing is not None:
        # A recovery gives the account's role to whoever holds the code.
        accounts.check_grant(existing, caller_account(session), "issue a recovery invitation for")
    if body.team is not None:
        # Into one team and not the default: the person is in no other.
        account, code, membership = invite_to_team(
            accounts,
            body.username,
            body.role or "",
            team=body.team,
            team_role=body.team_role,
            display_name=body.display_name,
            person_ref=body.person_ref,
            created_by=actor_label(session),
            expires_hours=body.expires_hours,
            email=address,
            by=caller_account(session),
        )
        audit_record(
            "team.member.add",
            actor=actor_of(session),
            target=f"team:{membership.team}",
            details={"account": account.username, "role": membership.role, "via": "invitation"},
        )
    else:
        account, code = accounts.invite(
            body.username,
            body.role,
            display_name=body.display_name,
            person_ref=body.person_ref,
            created_by=actor_label(session),
            expires_hours=body.expires_hours,
            email=address,
            roles=body.roles,
            first_account_is_owner=True,
            by=caller_account(session),
        )
    # The invitation exists whether the mail goes or not: its code is shown to the caller to hand
    # over, so a server that cannot send mail does not take the invitation with it.
    mailed = mail_invitation(
        account_mailer(),
        address,
        account.username,
        code,
        body.expires_hours,
        invited_by=actor_label(session),
    )
    audit_event(
        "user.invite",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
        detail=(
            f"invitation valid for {body.expires_hours} hours"
            + (", mailed" if mailed.emailed else ", mail failed" if address else "")
        ),
    )
    return InvitationIssued(
        account=AccountInfo.of(account),
        code=code,
        expires_in=body.expires_hours * 3600,
        public_url=console_public_url() or None,
        emailed=mailed.emailed,
        email_error=mailed.problem.text if mailed.problem else None,
        email_error_hint=mailed.problem.hint if mailed.problem else None,
        email_error_coded=(
            CodedText(code=mailed.problem.code, params=dict(mailed.problem.params))
            if mailed.problem
            else None
        ),
    )


@router.get("/accounts/{username}", response_model=AccountInfo)
def get_account(username: str, session: dict[str, Any] = Depends(require_auth)) -> AccountInfo:
    """
    Describe one account.

    Args:
        username: The account's name.
        session: The authenticated payload.

    Returns:
        The account.

    Raises:
        AccountNotFoundError: When no account has that name.
    """
    return AccountInfo.of(get_token_manager().accounts.require(username))


@router.patch("/accounts/{username}", response_model=AccountInfo)
def update_account(
    username: str,
    request: Request,
    body: AccountUpdate,
    session: dict[str, Any] = Depends(require_elevated),
) -> AccountInfo:
    """
    Change an account's role, display name or person reference.

    A role change applies to the account's sessions and tokens on their next
    request: the role is read on every one.

    Args:
        username: The account's name.
        request: The incoming request.
        body: The changes.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
        AccountError: When the change breaks separation of duties, or is a
            change of one's own role.
    """
    accounts = get_token_manager().accounts
    client_ip = get_client_ip(request)
    account = accounts.require(username)
    if body.person_ref is not None and body.person_ref != (account.person_ref or ""):
        _refuse_self(session, username, "change_person")
    if body.display_name is not None or body.person_ref is not None:
        account = accounts.update_profile(
            username,
            by=caller_account(session),
            display_name=body.display_name,
            person_ref=body.person_ref,
        )
        audit_event(
            "user.update",
            "success",
            client_ip=client_ip,
            session=session,
            target=f"account:{account.username}",
        )
    if body.email is not None and (clean_email(body.email) or "") != (account.email or ""):
        account = accounts.set_email(username, body.email, by=caller_account(session))
        audit_event(
            "user.email",
            "success",
            client_ip=client_ip,
            session=session,
            target=f"account:{account.username}",
            detail="address set" if account.email else "address cleared",
        )
    if body.roles is not None:
        account = _change_roles(session, request, username, body.roles)
    elif body.role is not None and body.role != account.role:
        _refuse_self(session, username, "change_role")
        previous = ", ".join(account.roles)
        account = accounts.set_role(username, body.role, by=caller_account(session))
        _after_role_granted(account)
        audit_event(
            "user.role_change",
            "success",
            client_ip=client_ip,
            session=session,
            target=f"account:{account.username}",
            detail=f"roles {previous} -> {', '.join(account.roles)}",
        )
    return AccountInfo.of(account)


class AccountRolesRequest(BaseModel):
    """
    Every role an account is to hold.

    Attributes:
        roles: The roles, the one the account is known by first; at least one, each a role of the
            list (``GET /api/roles``).
    """

    roles: list[str] = Field(min_length=1, max_length=32)


def _change_roles(
    session: dict[str, Any], request: Request, username: str, roles: list[str]
) -> Account:
    """
    Set the roles of an account as the caller, and put it on the audit trail.

    Args:
        session: The authenticated payload, in sudo mode.
        request: The incoming request.
        username: The account's name.
        roles: The roles it is to hold.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
        ValidationError: 400 (``roles.no_roles``, ``roles.unknown``).
        AccessError: 400 (``roles.owner_by_owner``, ``roles.last_owner``,
            ``roles.separation_role``, ``roles.separation_account``, ``roles.auditor_exclusive``)
            when a rule of the roles an account holds refuses it.
        AccountError: When the roles clash with another account of the same person, or the
            account is the caller's own.
    """
    accounts = get_token_manager().accounts
    account = accounts.require(username)
    if tuple(roles) == account.roles:
        return account
    _refuse_self(session, username, "change_role")
    previous = ", ".join(account.roles)
    changed = accounts.set_roles(
        username, roles, by=caller_account(session), actor=actor_label(session)
    )
    _after_role_granted(changed)
    audit_event(
        "user.role_change",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{changed.username}",
        detail=f"roles {previous} -> {', '.join(changed.roles)}",
    )
    return changed


@router.put("/accounts/{username}/roles", response_model=AccountInfo)
def set_account_roles(
    username: str,
    request: Request,
    body: AccountRolesRequest,
    session: dict[str, Any] = Depends(require_elevated),
) -> AccountInfo:
    """
    Set every role an account holds; what it may do is what they hold together.

    The change applies to the account's sessions and tokens at their next request. The owner role
    is given and taken by an owner (or by root and the master token), and the last account that
    can sign in and holds it keeps it.

    Args:
        username: The account's name.
        request: The incoming request.
        body: The roles, the one the account is known by first.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change, with its roles and its effective permissions.

    Raises:
        AccountNotFoundError: 404 when no account has that name.
        ValidationError: 400 (``roles.no_roles``, ``roles.unknown``).
        AccessError: 400 (``roles.owner_by_owner``, ``roles.last_owner``,
            ``roles.separation_role``, ``roles.separation_account``,
            ``roles.auditor_exclusive``) when a rule of the roles an account holds refuses it.
        AccountError: 400 for one's own account, or roles that clash with another account of the
            same person.
    """
    return AccountInfo.of(_change_roles(session, request, username, body.roles))


@router.delete("/accounts/{username}", response_model=AccountActionResponse)
def remove_account(
    username: str, request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> AccountActionResponse:
    """
    Remove an account, ending its sessions and tokens.

    Prefer disabling: a removed account's name in the audit log no longer
    names a record.

    Args:
        username: The account's name.
        request: The incoming request.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account as it was.

    Raises:
        AccountNotFoundError: When no account has that name.
        AccountError: For one's own account.
    """
    _refuse_self(session, username, "remove")
    token_manager = get_token_manager()
    account = token_manager.accounts.require(username)
    token_manager.end_account_access(account.id)
    removed = token_manager.accounts.remove(username)
    audit_event(
        "user.remove",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{removed.username}",
    )
    return AccountActionResponse(account=AccountInfo.of(removed), message="Account removed")


@router.post("/accounts/{username}/disable", response_model=AccountActionResponse)
def disable_account(
    username: str,
    request: Request,
    body: AccountDisable,
    session: dict[str, Any] = Depends(require_elevated),
) -> AccountActionResponse:
    """
    Disable an account: its sessions and tokens stop working at once.

    Args:
        username: The account's name.
        request: The incoming request.
        body: Why.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
        AccountError: For one's own account.
    """
    _refuse_self(session, username, "disable")
    token_manager = get_token_manager()
    account = token_manager.accounts.disable(username, body.reason)
    sessions, tokens = token_manager.end_account_access(account.id)
    audit_event(
        "user.disable",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
        detail=f"revoked {sessions} session(s) and {tokens} token(s)",
    )
    return AccountActionResponse(account=AccountInfo.of(account), message="Account disabled")


@router.post("/accounts/{username}/enable", response_model=AccountActionResponse)
def enable_account(
    username: str, request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> AccountActionResponse:
    """
    Enable a disabled account again.

    Args:
        username: The account's name.
        request: The incoming request.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
        AccountError: For one's own account.
    """
    _refuse_self(session, username, "enable")
    account = get_token_manager().accounts.enable(username)
    audit_event(
        "user.enable",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
    )
    return AccountActionResponse(account=AccountInfo.of(account), message="Account enabled")


@router.post("/accounts/{username}/unlock", response_model=AccountActionResponse)
def unlock_account(
    username: str, request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> AccountActionResponse:
    """
    Lift an account's lockout before it runs out.

    Args:
        username: The account's name.
        request: The incoming request.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
    """
    _refuse_self(session, username, "unlock")
    account = get_token_manager().accounts.unlock(username)
    audit_event(
        "user.unlock",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
    )
    return AccountActionResponse(account=AccountInfo.of(account), message="Account unlocked")


@router.post("/accounts/{username}/reset-mfa", response_model=AccountActionResponse)
def reset_account_mfa(
    username: str, request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> AccountActionResponse:
    """
    Remove an account's authenticator; it enrols a new one at its next sign-in.

    Its sessions end, so the next thing it does is sign in again.

    Args:
        username: The account's name.
        request: The incoming request.
        session: The authenticated payload, in sudo mode.

    Returns:
        The account after the change.

    Raises:
        AccountNotFoundError: When no account has that name.
    """
    _refuse_self(session, username, "reset_second_factor")
    token_manager = get_token_manager()
    account = token_manager.accounts.reset_mfa(username, by=caller_account(session))
    token_manager.sessions.revoke_account(account.id)
    audit_event(
        "auth.mfa.reset",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"account:{account.username}",
    )
    return AccountActionResponse(account=AccountInfo.of(account), message="Second factor reset")


@router.get("/exceptions", response_model=ExceptionsResponse)
def list_exceptions(session: dict[str, Any] = Depends(require_auth)) -> ExceptionsResponse:
    """
    List every separation-of-duties exception ever recorded.

    Args:
        session: The authenticated payload.

    Returns:
        The exceptions, newest first.
    """
    return ExceptionsResponse(
        exceptions=[
            ExceptionInfo.of(item) for item in get_token_manager().accounts.list_exceptions()
        ]
    )


@router.post("/exceptions", response_model=ExceptionInfo, status_code=201)
def create_exception(
    request: Request, body: ExceptionCreate, session: dict[str, Any] = Depends(require_elevated)
) -> ExceptionInfo:
    """
    Record a documented exception to the separation of duties, with an end date.

    Args:
        request: The incoming request.
        body: The person, the reason and how long.
        session: The authenticated payload, in sudo mode.

    Returns:
        The exception.

    Raises:
        ValidationError: When a field is refused.
    """
    exception = get_token_manager().accounts.add_exception(
        body.person_ref, body.reason, days=body.days, created_by=actor_label(session)
    )
    audit_event(
        "user.sod_exception",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"person:{exception.person_ref}",
        detail=f"exception for {body.days} days: {exception.reason[:200]}",
    )
    return ExceptionInfo.of(exception)


@router.delete("/exceptions/{exception_id}", response_model=ExceptionsResponse)
def revoke_exception(
    exception_id: int, request: Request, session: dict[str, Any] = Depends(require_elevated)
) -> ExceptionsResponse:
    """
    Withdraw a separation-of-duties exception before it runs out.

    Args:
        exception_id: Its id.
        request: The incoming request.
        session: The authenticated payload, in sudo mode.

    Returns:
        Every exception, after the change.

    Raises:
        HTTPException: 404 when no exception in force has that id.
    """
    accounts = get_token_manager().accounts
    if not accounts.revoke_exception(exception_id):
        raise refusal(404, say("accounts_api.exception_force_id", exception_id=exception_id))
    audit_event(
        "user.sod_exception",
        "success",
        client_ip=get_client_ip(request),
        session=session,
        target=f"exception:{exception_id}",
        detail="withdrawn",
    )
    return ExceptionsResponse(
        exceptions=[ExceptionInfo.of(item) for item in accounts.list_exceptions()]
    )
