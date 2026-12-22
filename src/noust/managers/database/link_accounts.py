# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which account an application signs in as, and whose password may be handed to it.

Linking a database writes an account's password into an application's environment, so choosing the
account is reading a secret. An account is judged by what it already opens, as the store recorded it:

- The links of every application that signs in as it.
- The databases recorded with it as their account.
- The application it was made for, kept beside its password.

What the application being linked already uses, and the database being linked, are the caller's by the
route that got here. Every other use belongs to somebody, and only who may read the secrets there may
hand the account on. An account with no recorded use is the server's. A refusal reads the same for an
account of somebody else, one of the server's and one that does not exist.

What an operator recorded by giving an account a profile (``database_accounts``) is not a use: it
keeps the last database only, so it does not say what else the account opens.

:class:`SecretReach` is who is asking. It travels with the call, since a background job runs as the
instance and can no longer tell.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from noust.core.exceptions import DatabaseUserError
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.permission_catalog import Permission
from noust.core.server_text import say
from noust.core.teams import Scope, ScopedStore, Target, current_scope
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.databases import (
    _owner_secret,
    _password_secret,
    database_identifiers,
    is_another_team_s_account,
    write_team,
)
from noust.managers.database.instances import engine_of

if TYPE_CHECKING:
    from noust.managers.database.base import BaseDatabaseManager
    from noust.managers.database.service import DatabaseService

#: The profile a new account for an application is given: it runs the application's migrations.
LINK_PROFILE = "owner"


@dataclass(frozen=True)
class SecretReach:
    """
    Whose secrets the caller may read.

    Attributes:
        server: Whether its role on the server reads every secret there is.
        at: Whether it reads the secrets of what lives in a place.
    """

    server: bool
    at: Callable[[Target], bool]

    @classmethod
    def ambient(cls) -> SecretReach:
        """
        The reach of whoever is being served when the caller did not say it.

        Returns:
            Everything outside a request (the command line as root); inside one, what the caller's role
            on the server reads and nothing of a team's, which only the route can tell.
        """
        server = current_scope().holds_on_server(Permission.SECRETS_REVEAL)
        return cls(server, lambda _target: server)

    def reads(self, target: Target | None) -> bool:
        """
        Args:
            target: Where a resource lives, or None when nobody took it.

        Returns:
            Whether the caller reads its secrets.
        """
        return self.server or (target is not None and self.at(target))


class LinkAccounts:
    """Choose, check and create the accounts applications sign in as."""

    def __init__(self, service: DatabaseService) -> None:
        """
        Args:
            service: The databases service: its store, its secrets and its audit trail.
        """
        self.service = service
        self._everything = ScopedStore(Scope.everything(), service.store)

    def may_use(
        self,
        engine: str,
        username: str,
        *,
        domain: str | None,
        database: str | None,
        reach: SecretReach,
    ) -> bool:
        """
        Whether the caller may hand an account to an application.

        Args:
            engine: Canonical engine name.
            username: The account.
            domain: The application it goes to; None for a database that is nobody's yet.
            database: The database being linked; None when it is only being created.
            reach: What the caller reads.

        Returns:
            True when something recorded is known to use the account and the caller reads the secrets
            of all of it, or the caller reads every secret of the server.
        """
        if reach.server:
            return True
        known = False
        of_the_database = False
        store = self.service.store
        app = store.get_app(domain) if domain else None
        others: list[Target | None] = []
        for link in self.service.records.links(engine=engine, username=username):
            known = True
            if app is not None and link.app_id == app.id:
                continue
            if link.db_name == database:
                continue
            user = store.get_app_by_id(link.app_id)
            others.append(
                self._everything.placement_of_project(user.project_id, user.environment_id)
                if user is not None
                else None
            )
        for row in store.list_databases(engine=engine):
            if row.username != username:
                continue
            known = True
            if row.name == database:
                of_the_database = True
            elif app is None or row.app_id != app.id:
                others.append(
                    self._everything.placement_of_project(row.project_id, row.environment_id)
                )
        maker = self.service.secrets.read(_owner_secret(engine, username))
        if maker is not None:
            known = True
            if maker != domain and not of_the_database:
                others.append(self._everything.placement_of_domain(maker))
            elif maker == domain and is_another_team_s_account(
                store, self.service.secrets, engine, username, app
            ):
                # Made for an application that is gone, whose domain another team has now.
                others.append(None)
        return known and all(reach.reads(target) for target in others)

    def password_for(self, engine: str, username: str, database: str) -> str | None:
        """
        Read the password Noust keeps for an account, asked about from one database.

        Answered for the accounts of that database: its own, and the ones an application signs in to
        it as. Any other is answered like one Noust keeps nothing of, unless the caller's role on the
        server reads its databases.

        Args:
            engine: Canonical engine name.
            username: The account.
            database: The database it is asked about from.

        Returns:
            The password, or None.
        """
        service = self.service
        row = service.store.get_database(database, engine)
        own = "default" if engine_of(engine) == "redis" else (row.username if row else None)
        if (
            username == own
            or current_scope().holds_on_server(Permission.DATABASES_READ)
            or service.records.links(engine=engine, db_name=database, username=username)
        ):
            return service._password(engine, username)
        return None

    def require(
        self,
        manager: BaseDatabaseManager,
        username: str,
        *,
        domain: str | None,
        database: str | None,
        reach: SecretReach,
    ) -> None:
        """
        Refuse an account the caller may not hand on, before the engine is asked about it.

        Args:
            manager: The engine.
            username: The account.
            domain: The application it goes to.
            database: The database being linked.
            reach: What the caller reads.

        Raises:
            NoustPermissionError: When :meth:`may_use` says no.
        """
        engine = manager.ENGINE_NAME
        if self.may_use(engine, username, domain=domain, database=database, reach=reach):
            return
        self.service.audit(
            "db.link", f"{engine}/{username}", "denied", app=domain, reason="account"
        )
        raise NoustPermissionError.from_text(
            say("scope.database_account", username=username), field="username"
        )

    def choose(
        self,
        domain: str,
        manager: BaseDatabaseManager,
        database: str,
        username: str | None,
        reach: SecretReach,
    ) -> tuple[str | None, str | None, bool]:
        """
        Choose, or create, the account a link signs in as.

        Args:
            domain: The application's domain. It need not be deployed yet:
                a first deploy asks before it creates the application.
            manager: The engine.
            database: The database.
            username: The account the caller named.
            reach: Whose secrets the caller reads.

        Returns:
            The account, its password and whether it was created.

        Raises:
            NoustPermissionError: When the account is not one the caller may hand on.
            DatabaseUserError: When its password is unknown, or it is internal.
        """
        service = self.service
        engine = manager.ENGINE_NAME
        if engine_of(engine) == "redis":
            known = getattr(manager, "client_password", None)
            name = username or "default"
            if name == "default":
                # Everybody who links a slot signs in as it: the engine has one password of its own.
                return name, known() if callable(known) else None, False
            self.require(manager, name, domain=domain, database=database, reach=reach)
            return name, service._password(engine, name), False

        if username:
            service._guard_account(manager, username, "link")
            self.require(manager, username, domain=domain, database=database, reach=reach)
            password = service._password(engine, username)
            if password is None:
                raise DatabaseUserError(
                    f"Noust does not know the password of '{username}'",
                    details=(
                        f"Rotate it first (noust db user-password {username} --engine "
                        f"{engine}) so Noust keeps it, or link without naming an account."
                    ),
                )
            return username, password, False

        row = service.store.get_database(database, engine)
        if row and row.username:
            password = service._password(engine, row.username)
            # The database's own account when it opens nothing else of somebody's; otherwise the
            # application gets one of its own below.
            if password is not None and self.may_use(
                engine, row.username, domain=domain, database=database, reach=reach
            ):
                return row.username, password, False

        _db, user = database_identifiers(domain_to_app_name(domain), engine)
        if manager.user_exists(user):
            # Two domains can come to one account name (shop-a.example and shop.a.example).
            self.require(manager, user, domain=domain, database=database, reach=reach)
            password = service._password(engine, user)
            if password is None:
                raise DatabaseUserError(
                    f"The account '{user}' exists and Noust does not know its password",
                    details=f"Name an account Noust knows with --user, or rotate {user}'s.",
                )
            return user, password, False
        return user, self._create(domain, manager, database, user), True

    def _create(self, domain: str, manager: BaseDatabaseManager, database: str, user: str) -> str:
        """
        Create an application's own account on a database.

        Args:
            domain: The application's domain.
            manager: The engine.
            database: The database.
            user: The account.

        Returns:
            Its password.
        """
        service = self.service
        engine = manager.ENGINE_NAME
        _info, password = manager.create_user(user, database=database)
        service.secrets.write(_password_secret(engine, user), password)
        service.secrets.write(_owner_secret(engine, user), domain)
        app = service.store.get_app(domain)
        write_team(service.store, service.secrets, engine, user, app.project_id if app else None)
        profile = LINK_PROFILE
        try:
            manager.apply_profile(user, database, profile)
        except DatabaseUserError:
            # An engine without profiles gets its full privileges instead.
            manager.grant_privileges(user, database)
            profile = "custom"
        service.records.save_account(
            engine, user, db_name=database, profile=profile, password_changed=True
        )
        service.audit("db.user.create", f"{engine}/{user}", database=database, app=domain)
        return password
