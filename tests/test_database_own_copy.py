# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A copy Noust took of a PostgreSQL database is loaded by the database's owner, not the superuser.

What the application's account wrote into its database runs while its copy loads (a CHECK, a
default, a domain's check, a partition key), with the rights of the session that loads it. The copy
is read into the part the owner's login loads and the part Noust runs itself, from the server's own
names: the extensions and the privileges. What the real engines do with it (PostgreSQL 12 and 18,
PostGIS, the schemas of Gitea, Umami and Mattermost) is measured outside the suite; here is what
Noust asks of the runner, the doors that lead to it, and the copies it refuses before dropping.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from noust.core.exceptions import DatabaseBackupError
from noust.core.runner import FakeRunner, set_runner
from noust.managers.database.base import LOAD_ACCOUNT_PREFIX, OWN_DUMP_OPTIONS
from noust.managers.database.postgres import PostgresManager
from noust.managers.database.psql_script import split_own_copy
from tests.support.database_managers import StubConfig

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"

PREAMBLE = (
    "SET statement_timeout = 0;\n"
    "SET client_encoding = 'UTF8';\n"
    "SET standard_conforming_strings = on;\n"
    "SELECT pg_catalog.set_config('search_path', '', false);\n"
)

COPY = (
    "--\n-- PostgreSQL database dump\n--\n\n"
    "\\restrict AbC123\n\n"
    + PREAMBLE
    + "\n--\n-- Name: ext; Type: SCHEMA; Schema: -; Owner: shop\n--\n\n"
    "CREATE SCHEMA ext;\n\n"
    "ALTER SCHEMA ext OWNER TO shop;\n\n"
    "CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA ext;\n\n"
    "COMMENT ON EXTENSION pgcrypto IS 'cryptographic functions';\n\n"
    'CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public;\n\n'
    "SET default_table_access_method = heap;\n\n"
    "CREATE FUNCTION public.check_it(v integer) RETURNS boolean\n"
    "    LANGUAGE plpgsql IMMUTABLE\n"
    "    AS $$\nBEGIN\nGRANT ALL ON TABLE public.t TO intruder;\nRETURN true;\nEND $$;\n\n"
    "ALTER FUNCTION public.check_it(v integer) OWNER TO shop;\n\n"
    "CREATE TABLE public.t (v integer CHECK (public.check_it(v)));\n\n"
    "ALTER TABLE public.t OWNER TO shop;\n\n"
    "CREATE TABLE public.made_in_the_console (x integer);\n\n"
    "ALTER TABLE public.made_in_the_console OWNER TO postgres;\n\n"
    "COPY public.t (v) FROM stdin;\n"
    "1\n"
    "GRANT ALL ON TABLE public.t TO intruder;\n"
    "\\.\n\n"
    "GRANT USAGE ON SCHEMA public TO noust_ro_shop;\n"
    "GRANT SELECT ON TABLE public.t TO noust_ro_shop;\n"
    "ALTER DEFAULT PRIVILEGES FOR ROLE shop IN SCHEMA public GRANT SELECT ON TABLES TO reader;\n\n"
    "\\unrestrict AbC123\n"
)


def _split(tmp_path: Path, text: str, owner: str | None = "shop"):
    source = tmp_path / "copy.sql"
    source.write_text(text, encoding="latin-1")
    parts = tmp_path / "parts"
    parts.mkdir()
    return split_own_copy(source, parts, owner=owner)


class TestACopyIsReadIntoItsParts:
    def test_extensions_and_privileges_leave_the_owners_part(self, tmp_path: Path) -> None:
        plan = _split(tmp_path, COPY)

        assert plan.extensions == (("pgcrypto", "ext"), ("uuid-ossp", "public"))
        head = plan.head.read_text()
        assert "CREATE SCHEMA ext;" in head and "ALTER SCHEMA ext OWNER TO shop;" in head
        assert "EXTENSION" not in head and "CREATE TABLE" not in head
        assert plan.rest is not None
        rest = plan.rest.read_text()
        assert rest.startswith(PREAMBLE)
        assert "EXTENSION" not in rest
        assert "ALTER TABLE public.t OWNER TO shop;" in rest
        assert "OWNER TO postgres" not in rest
        # What is inside a function's body or COPY data is not a statement and stays where it is.
        assert rest.count("GRANT ALL ON TABLE public.t TO intruder;") == 2
        grants = plan.privileges.read_text()
        assert grants.startswith(PREAMBLE)
        assert "GRANT USAGE ON SCHEMA public TO noust_ro_shop;" in grants
        assert "ALTER DEFAULT PRIVILEGES FOR ROLE shop" in grants
        assert "intruder" not in grants
        assert plan.lost_owners == ("postgres",)
        assert all("restrict" not in part.read_text() for part in (plan.head, plan.rest))

    def test_a_database_the_superuser_owns_keeps_no_owner_of_the_copy(self, tmp_path: Path) -> None:
        plan = _split(tmp_path, COPY, owner=None)

        assert plan.rest is not None
        assert "OWNER TO" not in plan.head.read_text() + plan.rest.read_text()
        assert plan.lost_owners == ("postgres", "shop")

    def test_a_copy_without_extensions_is_one_part(self, tmp_path: Path) -> None:
        plan = _split(tmp_path, PREAMBLE + "CREATE TABLE public.t (v integer);\n")

        assert plan.rest is None and plan.extensions == ()
        assert "CREATE TABLE public.t" in plan.head.read_text()

    def test_what_only_a_superuser_creates_is_named(self, tmp_path: Path) -> None:
        text = (
            PREAMBLE
            + "--\n-- Name: on_ddl; Type: EVENT TRIGGER; Schema: -; Owner: postgres\n--\n\n"
            "CREATE EVENT TRIGGER on_ddl ON ddl_command_end EXECUTE FUNCTION public.f();\n"
        )

        assert _split(tmp_path, text).superuser_only == ("EVENT TRIGGER on_ddl",)


class TestTheSuperuserGivesRightsOnlyOnTheDatabasesOwnObjects:
    @pytest.mark.parametrize(
        "statement",
        [
            "GRANT SELECT ON TABLE pg_catalog.pg_authid TO shop;\n",
            "GRANT ALL ON FUNCTION pg_catalog.pg_read_file(text) TO shop;\n",
            'GRANT USAGE ON SCHEMA "pg_catalog" TO shop;\n',
            "GRANT SELECT ON TABLE PG_CATALOG.pg_authid TO shop;\n",
            "GRANT SELECT ON TABLE information_schema.tables TO shop;\n",
            "GRANT SET ON PARAMETER session_preload_libraries TO shop;\n",
            "GRANT ALL ON DATABASE postgres TO shop;\n",
            "GRANT USAGE ON LANGUAGE plpython3u TO shop;\n",
            "GRANT USAGE ON FOREIGN SERVER other TO shop;\n",
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA pg_catalog GRANT ALL ON TABLES TO shop;\n",
        ],
    )
    def test_a_privilege_on_what_is_the_servers_is_left_out_and_said(
        self, tmp_path: Path, statement: str
    ) -> None:
        plan = _split(tmp_path, PREAMBLE + statement)

        assert plan.privileges.read_text() == PREAMBLE
        assert plan.left_out == (statement.strip(),)

    @pytest.mark.parametrize(
        "statement",
        [
            "GRANT SELECT ON TABLE public.t TO reader;\n",
            'GRANT SELECT ON TABLE "PG_Like".t TO reader;\n',
            "GRANT ALL ON FUNCTION app.f(integer, text) TO reader;\n",
            "GRANT SELECT(a, b) ON TABLE public.t TO reader;\n",
            'GRANT ALL ON FUNCTION "a(b".f(integer, text) TO reader;\n',
            "GRANT ALL ON TABLE public.t TO reader, other;\n",
            "REVOKE ALL ON SCHEMA public FROM PUBLIC;\n",
            "GRANT SELECT ON LARGE OBJECT 16385 TO reader;\n",
            "GRANT USAGE ON TYPE app.mood TO reader;\n",
            "ALTER DEFAULT PRIVILEGES FOR ROLE shop GRANT SELECT ON TABLES TO reader;\n",
            "ALTER DEFAULT PRIVILEGES FOR ROLE shop IN SCHEMA app GRANT ALL ON SEQUENCES TO reader;\n",
        ],
    )
    def test_a_privilege_on_the_databases_own_objects_is_put_back(
        self, tmp_path: Path, statement: str
    ) -> None:
        plan = _split(tmp_path, PREAMBLE + statement)

        assert plan.privileges.read_text() == PREAMBLE + statement
        assert plan.left_out == ()


class TestWhatNoustDoesNotReadIsRefused:
    @pytest.mark.parametrize(
        ("statement", "code"),
        [
            ("GRANT pg_read_server_files TO shop;\n", "backups.copy_privilege_unread"),
            (
                "GRANT SELECT ON TABLE public.t TO shop; SELECT 1;\n",
                "backups.copy_privilege_unread",
            ),
            (
                "GRANT SELECT ON TABLE public.t TO shop; COPY (SELECT 1) TO PROGRAM 'id';\n",
                "backups.copy_privilege_unread",
            ),
            ("CREATE EXTENSION plpython3u;\n", "backups.copy_extension_order"),
            (
                "GRANT SELECT ON TABLE public.t, pg_catalog.pg_authid TO shop;\n",
                "backups.copy_privilege_unread",
            ),
            (
                "GRANT EXECUTE ON FUNCTION lo_export(oid, text) TO shop;\n",
                "backups.copy_privilege_unread",
            ),
            ("GRANT SELECT ON TABLE pg_authid TO shop;\n", "backups.copy_privilege_unread"),
            (
                "GRANT USAGE ON SCHEMA public, pg_catalog TO shop;\n",
                "backups.copy_privilege_unread",
            ),
            (
                "ALTER DEFAULT PRIVILEGES FOR ROLE shop IN SCHEMA app, pg_catalog "
                "GRANT ALL ON TABLES TO shop;\n",
                "backups.copy_privilege_unread",
            ),
        ],
    )
    def test_a_statement_noust_would_run_must_be_one_it_reads(
        self, tmp_path: Path, statement: str, code: str
    ) -> None:
        with pytest.raises(DatabaseBackupError) as raised:
            _split(tmp_path, PREAMBLE + statement)

        assert raised.value.coded is not None and raised.value.coded.code == code

    def test_nothing_of_the_owners_comes_before_an_extension(self, tmp_path: Path) -> None:
        text = (
            PREAMBLE
            + "CREATE FUNCTION public.digest(text, text) RETURNS bytea LANGUAGE sql AS 'SELECT 1';\n"
            "CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;\n"
        )

        with pytest.raises(DatabaseBackupError) as raised:
            _split(tmp_path, text)

        assert raised.value.coded is not None
        assert raised.value.coded.code == "backups.copy_extension_order"


# ---------------------------------------------------------------------------
# The engine: who reads what.
# ---------------------------------------------------------------------------


class Server(FakeRunner):
    """A PostgreSQL with one database owned by ``shop``, answering by the statement on stdin."""

    def __init__(self, *, offered: str = "pgcrypto\nuuid-ossp\n", fail_load: bool = False):
        super().__init__()
        self.offered = offered
        self.fail_load = fail_load
        #: Every call, with the file on its stdin and the statements it was sent.
        self.reads: list[tuple[tuple[str, ...], Path | None, str | None]] = []
        self.loaded = False
        self.exists = True

    def run(self, argv, *, input=None, stdin_path=None, **kwargs):  # type: ignore[no-untyped-def]
        result = super().run(argv, input=input, stdin_path=stdin_path, **kwargs)
        self.reads.append((self.calls[-1], stdin_path, input))
        text = input or ""
        if "pg_has_role" in text:
            return replace(result, stdout="shop|f\n")
        if "SHOW port" in text:
            return replace(result, stdout="5432\n")
        if "has_database_privilege" in text:
            return replace(result, stdout="false\x1ffalse\n")
        if "pg_available_extensions" in text:
            return replace(result, stdout=self.offered)
        if "pg_database_size" in text:
            return replace(result, stdout="shop|UTF8|8192|shop\n")
        if "DROP DATABASE" in text:
            self.exists = False
        if "CREATE DATABASE" in text:
            self.exists = True
        if "datname" in text and "DATABASE" not in text:
            return replace(result, stdout="1\n" if self.exists else "")
        if self.fail_load and stdin_path is not None and "-U" in argv and not self.loaded:
            self.loaded = True
            return replace(result, exit_code=3, stderr="ERROR:  something the copy said")
        return result

    def superuser_reads(self) -> list[Path]:
        """The files a client signed in as the superuser read."""
        return [
            path
            for call, path, _ in self.reads
            if path is not None and "-U" not in call and call[:3] == ("runuser", "-u", "postgres")
        ]

    def loader_reads(self) -> list[Path]:
        return [
            path
            for call, path, _ in self.reads
            if path is not None
            and "-U" in call
            and call[call.index("-U") + 1].startswith(LOAD_ACCOUNT_PREFIX)
        ]

    def sent(self) -> str:
        return "\n".join(text for _, _, text in self.reads if text)


@pytest.fixture
def postgres(tmp_path: Path) -> PostgresManager:
    manager = PostgresManager()
    manager.BACKUP_DIR = tmp_path / "engine-backups"
    manager.config = StubConfig({})  # type: ignore[assignment]
    return manager


def _engine(server: Server) -> Server:
    set_runner(server)
    return server


@pytest.fixture(autouse=True)
def _no_runner_left() -> Any:
    yield
    set_runner(None)


def _copy(tmp_path: Path, text: str = COPY) -> Path:
    path = tmp_path / "postgresql-shop-20261218_120000.sql"
    path.write_text(text, encoding="latin-1")
    return path


class TestTheOwnerLoadsTheCopy:
    def test_the_superuser_reads_nothing_of_the_copy_but_its_privileges(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server())

        postgres.restore("shop", _copy(tmp_path), safety_backup=False, **OWN_DUMP_OPTIONS)

        assert [path.name for path in server.loader_reads()] == ["head.sql", "rest.sql"]
        assert [path.name for path in server.superuser_reads()] == ["grants.sql"]
        sent = server.sent()
        # Written by Noust from the names, never the copy's own statement.
        assert 'CREATE EXTENSION IF NOT EXISTS "pgcrypto" WITH SCHEMA "ext";' in sent
        assert 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA "public";' in sent

    def test_a_database_the_restore_makes_is_loaded_as_the_role_its_objects_belonged_to(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server())
        server.exists = False

        postgres.restore("shop", _copy(tmp_path), **OWN_DUMP_OPTIONS)

        loads = [env for call, env in zip(server.calls, server.envs, strict=True) if "-U" in call]
        assert loads and all((env or {}).get("PGOPTIONS") == "-c role=shop" for env in loads)
        sent = server.sent()
        lent = 'GRANT CREATE ON DATABASE "shop" TO "shop";'
        assert lent in sent and 'GRANT CREATE ON SCHEMA public TO "shop";' in sent
        # Taken back before the copy's own privileges are given.
        assert sent.index('REVOKE CREATE ON DATABASE "shop" FROM "shop";') > sent.index(lent)
        assert [path.name for path in server.superuser_reads()] == ["grants.sql"]

    def test_the_safety_copy_put_back_after_a_failure_is_loaded_the_same_way(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server(fail_load=True))

        with pytest.raises(DatabaseBackupError) as raised:
            postgres.restore("shop", _copy(tmp_path), drop_existing=True, **OWN_DUMP_OPTIONS)

        assert "put back" in raised.value.message
        assert all(path.name == "grants.sql" for path in server.superuser_reads())
        assert len(server.loader_reads()) >= 2

    def test_an_archive_is_rendered_by_pg_restore_and_never_loaded_by_it(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server())
        server.script(["runuser", "-u", "postgres", "--", "pg_restore", "-f", "-"], stdout=COPY)
        archive = tmp_path / "postgresql-shop-20261218_120000.dump"
        archive.write_bytes(b"PGDMP\x01\x0e\x00archive")

        postgres.restore("shop", archive, safety_backup=False, **OWN_DUMP_OPTIONS)

        rendered = [call for call in server.calls if "pg_restore" in call]
        assert rendered and all(call[-2:] == ("-f", "-") for call in rendered)
        assert not any("-d" in call for call in rendered)
        assert [path.name for path in server.superuser_reads()] == ["grants.sql"]

    def test_an_extension_the_server_lacks_is_said_before_anything_is_dropped(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server(offered="pgcrypto\n"))

        with pytest.raises(DatabaseBackupError) as raised:
            postgres.restore("shop", _copy(tmp_path), drop_existing=True, **OWN_DUMP_OPTIONS)

        assert raised.value.coded is not None
        assert raised.value.coded.code == "backups.copy_extension_missing"
        assert "uuid-ossp" in raised.value.message
        assert "DROP DATABASE" not in server.sent()

    def test_what_only_a_superuser_creates_is_said_before_anything_is_dropped(
        self, postgres: PostgresManager, tmp_path: Path
    ) -> None:
        server = _engine(Server())
        text = (
            PREAMBLE
            + "--\n-- Name: on_ddl; Type: EVENT TRIGGER; Schema: -; Owner: postgres\n--\n\n"
            "CREATE EVENT TRIGGER on_ddl ON ddl_command_end EXECUTE FUNCTION public.f();\n"
        )

        with pytest.raises(DatabaseBackupError) as raised:
            postgres.restore("shop", _copy(tmp_path, text), drop_existing=True, **OWN_DUMP_OPTIONS)

        assert raised.value.coded is not None
        assert raised.value.coded.code == "backups.copy_superuser_only"
        assert "--as-superuser" in (raised.value.details or "")
        assert "DROP DATABASE" not in server.sent()


# ---------------------------------------------------------------------------
# The doors: none loads a copy as the superuser.
# ---------------------------------------------------------------------------

#: The one place that turns the operator's confirmed choice into a superuser load.
EXPLICIT_CHOICE = {("managers/database/backups.py", "superuser_options")}


def _superuser_literals() -> set[tuple[str, str]]:
    """Every function in the package that asks for a superuser load with a literal True."""
    found: set[tuple[str, str]] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                literal = (
                    isinstance(node, ast.keyword)
                    and node.arg == "as_superuser"
                    and isinstance(node.value, ast.Constant)
                    and node.value.value is True
                ) or (
                    isinstance(node, ast.Dict)
                    and any(
                        isinstance(key, ast.Constant)
                        and key.value == "as_superuser"
                        and isinstance(value, ast.Constant)
                        and value.value is True
                        for key, value in zip(node.keys, node.values, strict=True)
                    )
                )
                if literal:
                    found.add((path.relative_to(SRC).as_posix(), function.name))
    return found


def test_a_copy_of_noust_is_never_loaded_as_the_superuser() -> None:
    assert "as_superuser" not in OWN_DUMP_OPTIONS
    assert OWN_DUMP_OPTIONS.get("own_copy") is True


def test_no_door_asks_for_the_superuser_but_the_operators_confirmed_choice() -> None:
    assert _superuser_literals() == EXPLICIT_CHOICE


#: Every function that passes on a request for a superuser load, each from an operator who confirmed
#: it (``confirm_superuser`` and sudo mode in the console, a second question on the command line).
#: A new one is a new door: it is added here only once it asks the operator too.
OPERATOR_DOORS = {
    ("cli/commands/db.py", "_restore"),
    ("cli/commands/db.py", "restore"),
    ("cli/commands/db_import.py", "import_all"),
    ("cli/commands/db_import.py", "import_dump"),
    ("managers/database/backups.py", "restore_file"),
    ("managers/database/backups.py", "superuser_options"),
    ("managers/database/cluster_import.py", "_load_database"),
    ("managers/database/cluster_import.py", "run"),
    ("managers/database/imports.py", "_load"),
    ("managers/database/imports.py", "run"),
    ("managers/database/imports.py", "run_upload"),
    ("web/api/databases/imports.py", "cluster_import_job"),
    ("web/api/databases/imports.py", "import_cluster"),
    ("web/api/databases/imports.py", "import_dump"),
    ("web/api/databases/imports.py", "import_job"),
}


def _superuser_mentions() -> set[tuple[str, str]]:
    """Every function that names ``as_superuser`` as an argument or a key, or asks for it."""
    found: set[tuple[str, str]] = set()

    def asks(node: ast.AST) -> bool:
        if isinstance(node, ast.keyword):
            return node.arg == "as_superuser"
        if isinstance(node, ast.Dict):
            return any(
                isinstance(key, ast.Constant) and key.value == "as_superuser" for key in node.keys
            )
        if isinstance(node, ast.Call):
            called = node.func
            name = called.id if isinstance(called, ast.Name) else getattr(called, "attr", "")
            return name == "superuser_options"
        return False

    def visit(node: ast.AST, path: str, function: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            inner = function
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            if function is not None and asks(child):
                found.add((path, function))
            visit(child, path, inner)

    for path in SRC.rglob("*.py"):
        visit(ast.parse(path.read_text(encoding="utf-8")), path.relative_to(SRC).as_posix(), None)
    return found


def test_every_door_to_a_superuser_load_is_one_the_operator_confirms() -> None:
    assert _superuser_mentions() == OPERATOR_DOORS
