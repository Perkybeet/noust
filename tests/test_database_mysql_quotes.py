# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A MySQL dump is refused where the client and the server would cut it into different statements.

The dumps are what mysqldump 5.7, 8.4 and 9.7 wrote for a procedure an application created under
``ANSI_QUOTES``; on the real engines the account that loads the dump ran the ``GRANT`` hidden in it.
"""

from __future__ import annotations

import ast
import gzip
from pathlib import Path

import pytest

import noust
from noust.core.exceptions import DatabaseBackupError
from noust.managers.database.mysql import MySQLManager
from noust.managers.database.mysql_script import quotes_read_differently

HEADER = (
    "/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;\n"
    "/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;\n"
)


def routine(mode: str, body: str, name: str = "p1") -> str:
    return (
        f"/*!50003 DROP PROCEDURE IF EXISTS `{name}` */;\n"
        "/*!50003 SET @saved_sql_mode       = @@sql_mode */ ;\n"
        f"/*!50003 SET sql_mode              = '{mode}' */ ;\n"
        "DELIMITER ;;\n"
        f'CREATE DEFINER="shop"@"%" PROCEDURE "{name}"()\n'
        f"{body} ;;\n"
        "DELIMITER ;\n"
        "/*!50003 SET sql_mode              = @saved_sql_mode */ ;\n"
    )


HIDDEN = (
    "SELECT 1 AS \"\\\" -- \" ;; GRANT ALL PRIVILEGES ON *.* TO 'shop'@'%' WITH GRANT OPTION ;;\n"
    ", 2"
)


def dump(tmp_path: Path, text: str, *, gzipped: bool = False) -> Path:
    path = tmp_path / ("shop.sql.gz" if gzipped else "shop.sql")
    data = text.encode("latin-1")
    path.write_bytes(gzip.compress(data) if gzipped else data)
    return path


class TestWhereTheClientAndTheServerDisagree:
    @pytest.mark.parametrize("mode", ["ANSI_QUOTES", "ANSI", "ORACLE", "REAL_AS_FLOAT,ANSI_QUOTES"])
    def test_a_name_ending_in_a_backslash_under_ansi_quotes_is_named(
        self, tmp_path: Path, mode: str
    ) -> None:
        text = HEADER + routine(mode, HIDDEN)

        assert quotes_read_differently(dump(tmp_path, text)) == 8

    def test_a_gzipped_dump_is_read_too(self, tmp_path: Path) -> None:
        text = HEADER + routine("ANSI_QUOTES", HIDDEN)

        assert quotes_read_differently(dump(tmp_path, text, gzipped=True)) == 8


class TestWhereTheyAgree:
    @pytest.mark.parametrize(
        ("mode", "body"),
        [
            # Without ANSI_QUOTES a double quote opens a string for both.
            ("STRICT_TRANS_TABLES", HIDDEN),
            # The client learns NO_BACKSLASH_ESCAPES from the server: a backslash is a character.
            ("ANSI_QUOTES,NO_BACKSLASH_ESCAPES", HIDDEN),
            # Two backslashes are one for the client and two for the server; the quote ends both.
            ("ANSI_QUOTES", 'SELECT 1 AS "a\\\\"'),
            ("ANSI_QUOTES", "SELECT 'it\\'s' AS \"name\""),
            ("ANSI_QUOTES", 'SELECT 1 /* "\\" */ AS "n"'),
        ],
    )
    def test_the_dump_is_cut_alike(self, tmp_path: Path, mode: str, body: str) -> None:
        assert quotes_read_differently(dump(tmp_path, HEADER + routine(mode, body))) is None

    def test_the_mode_a_routine_was_dumped_with_ends_with_it(self, tmp_path: Path) -> None:
        text = (
            HEADER
            + routine("ANSI_QUOTES", 'SELECT 1 AS "n"')
            + routine("STRICT_TRANS_TABLES", 'SELECT "a\\"b"', name="p2")
        )

        assert quotes_read_differently(dump(tmp_path, text)) is None

    def test_a_set_written_inside_a_body_does_not_change_the_mode(self, tmp_path: Path) -> None:
        body = 'BEGIN\n/*!50003 SET sql_mode = \'STRICT_TRANS_TABLES\' */ ;\nSELECT 1 AS "\\" -- ";\nEND'
        text = HEADER + routine("ANSI_QUOTES", body)

        assert quotes_read_differently(dump(tmp_path, text)) == 10

    def test_data_is_not_read_as_a_mode(self, tmp_path: Path) -> None:
        data = "INSERT INTO `t` VALUES ('sql_mode = ANSI_QUOTES'),('SELECT \"\\\\\" -- ');\n"
        text = HEADER + data + routine("STRICT_TRANS_TABLES", 'SELECT "a\\"b"')

        assert quotes_read_differently(dump(tmp_path, text)) is None


def test_a_load_is_refused_before_anything_is_dropped(tmp_path: Path) -> None:
    manager = MySQLManager.__new__(MySQLManager)
    path = dump(tmp_path, HEADER + routine("ANSI_QUOTES", HIDDEN))

    with pytest.raises(DatabaseBackupError) as raised:
        manager._check_backup(path)

    assert raised.value.coded is not None
    assert raised.value.coded.code == "backups.mysql_quotes_split"
    assert "line 8" in raised.value.message


def test_a_load_into_mariadb_is_cut_by_a_client_that_knows_the_mode(tmp_path: Path) -> None:
    manager = MySQLManager.__new__(MySQLManager)
    manager.EOL_FAMILY = "mariadb"

    manager._check_backup(dump(tmp_path, HEADER + routine("ANSI_QUOTES", HIDDEN)))


def test_a_dump_that_cannot_be_read_is_refused_before_anything_is_dropped(tmp_path: Path) -> None:
    manager = MySQLManager.__new__(MySQLManager)
    path = tmp_path / "shop.sql.gz"
    whole = HEADER + routine("ANSI_QUOTES", 'SELECT 1 AS "n"') * 50
    path.write_bytes(gzip.compress(whole.encode())[:-20])

    with pytest.raises(DatabaseBackupError) as raised:
        manager._check_backup(path)

    assert raised.value.coded is not None
    assert raised.value.coded.code == "backups.mysql_dump_unread"


def test_the_loader_refuses_whoever_calls_it(tmp_path: Path) -> None:
    manager = MySQLManager.__new__(MySQLManager)

    with pytest.raises(DatabaseBackupError) as raised:
        manager._load_backup("shop", dump(tmp_path, HEADER + routine("ANSI_QUOTES", HIDDEN)))

    assert raised.value.coded is not None
    assert raised.value.coded.code == "backups.mysql_quotes_split"


def _client_loads() -> dict[tuple[str, str], bool]:
    """Every function that hands a file to the mysql client, and whether it asks first."""
    source = Path(noust.__file__).parent
    found: dict[tuple[str, str], bool] = {}
    for path in source.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            nodes = list(ast.walk(function))
            names = {node.attr for node in nodes if isinstance(node, ast.Attribute)}
            feeds = any(
                isinstance(node, ast.keyword) and node.arg == "stdin_path" for node in nodes
            )
            if feeds and "_client_argv" in names:
                found[(path.relative_to(source).as_posix(), function.name)] = (
                    "refuse_split_dump" in names
                )
    return found


def test_every_load_through_the_mysql_client_asks_first() -> None:
    loads = _client_loads()

    assert ("managers/database/mysql.py", "_load_backup") in loads
    assert ("managers/database/replication_mysql.py", "_load_file") in loads
    assert [door for door, asks in sorted(loads.items()) if not asks] == []
