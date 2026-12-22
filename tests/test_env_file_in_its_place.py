# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An application's file of variables is read by where it is and whose, and never taken for empty.

The Debian packages of before 2.0 gave ``/var/www/apps`` to ``www-data`` on every upgrade, and many
servers have ``/var/www`` given to it by hand. 4.4.0 read an application's variables as the account
that owns the first directory above them that root does not, so there it read them as ``www-data``:
an application with an account of its own did not start again, a new one could not be deployed, and
one variable saved left the file with that one alone.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.cli.commands.webapp import _read_env_file
from noust.core import env_reading, redact
from noust.core.appdir.permissions import read_inside
from noust.core.env_reading import (
    Refused,
    _in_its_place,
    _is_its_directorys,
    _named_by,
    _settled,
)
from noust.core.exceptions import SecurityError
from noust.core.logger import Logger
from noust.core.store import App
from noust.deployers.helpers import env_manager
from noust.deployers.helpers.app_env import (
    read_app_env,
    read_known_environment,
    write_app_env,
)
from noust.deployers.helpers.env_manager import EnvManager
from noust.managers import health
from noust.managers.app_identity import ACCOUNT_PREFIX

WEB = 33
SHOP = 990


def owned(uid: int, mode: int, gid: int | None = None) -> os.stat_result:
    """A stat that says whose something is and its mode."""
    return os.stat_result((mode, 1, 1, 1, uid, uid if gid is None else gid, 0, 0, 0, 0))


class TestWhereItIs:
    @pytest.mark.parametrize(
        ("source", "real"),
        [
            ("/srv/shop/.env", "/srv/shop/.env"),
            ("/srv/shop/current/.noust-env", "/srv/shop/releases/r1/.noust-env"),
            ("/srv/shop/current/apps/web/.env", "/srv/shop/releases/r1/apps/web/.env"),
            ("/srv/shop/workers/.noust-env", "/srv/shop/releases/r1/.noust-env"),
            ("/srv/shop/colors/blue/.noust-env", "/srv/shop/releases/r1/.noust-env"),
        ],
    )
    def test_the_same_path_or_through_a_link_of_nousts_to_a_release(
        self, source: str, real: str
    ) -> None:
        assert _named_by(source, real)

    @pytest.mark.parametrize(
        ("source", "real"),
        [
            ("/srv/mine/.env", "/srv/shop/.env"),
            ("/srv/mine/shared/.env", "/srv/shop/shared/.env"),
            ("/srv/mine/current/.noust-env", "/srv/shop/releases/r1/.noust-env"),
            ("/srv/mine/current/.noust-env", "/srv/mine/releases/r1/deep/.noust-env"),
            ("/srv/mine/current/.noust-env", "/srv/mine/releases/.noust-env"),
            ("/srv/mine/current/.noust-env", "/srv/mine/shared/r1/.noust-env"),
            ("/srv/mine/colors/blue/.noust-env", "/srv/mine/releases/r1/blue/.noust-env"),
            ("/srv/mine/colors", "/srv/mine/releases/r1"),
            ("/srv/mine/.env", "/srv/mine/.env (deleted)"),
        ],
    )
    def test_anything_else_is_not_its_place(self, source: str, real: str) -> None:
        assert not _named_by(source, real)


class TestWhoseItIs:
    @pytest.fixture(autouse=True)
    def accounts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The machine's: ``www-data``, one application's with a group more, and a person's."""
        names = {WEB: "www-data", SHOP: "noust-app-shop", 991: "noust-app-other", 1000: "deploy"}

        def named(uid: int) -> SimpleNamespace:
            return SimpleNamespace(pw_name=names[uid], pw_gid=uid)

        monkeypatch.setattr(env_reading.pwd, "getpwuid", named)
        monkeypatch.setattr(
            os, "getgrouplist", lambda name, gid: [gid, 50] if gid == SHOP else [gid]
        )

    ROOT = owned(0, 0o755)

    @pytest.mark.parametrize(
        ("file", "above"),
        [
            pytest.param(owned(SHOP, 0o600), [owned(SHOP, 0o755)], id="the application's"),
            pytest.param(owned(SHOP, 0o600), [owned(SHOP, 0o775)], id="its group writes there"),
            pytest.param(owned(0, 0o600), [owned(SHOP, 0o775)], id="root wrote it for it"),
            pytest.param(owned(0, 0o600), [ROOT], id="a Compose stack's"),
            pytest.param(owned(1000, 0o600), [ROOT], id="only root puts files there"),
            pytest.param(owned(1000, 0o644), [owned(SHOP, 0o755)], id="uploaded, and it reads it"),
            pytest.param(owned(1000, 0o640, 50), [owned(SHOP, 0o755)], id="its group reads it"),
            # What 4.4.0 read, where www-data (or a person) has the directory above.
            pytest.param(owned(SHOP, 0o600), [owned(WEB, 0o755), owned(SHOP, 0o755)], id="above"),
            pytest.param(owned(0, 0o600), [owned(WEB, 0o755), ROOT], id="a stack's, above"),
            pytest.param(owned(WEB, 0o600), [owned(WEB, 0o755), owned(SHOP, 0o775)], id="given"),
            pytest.param(
                owned(1000, 0o640, WEB), [owned(WEB, 0o755), owned(SHOP, 0o755)], id="by group"
            ),
            pytest.param(owned(1000, 0o600), [owned(1000, 0o755), owned(SHOP, 0o755)], id="home"),
        ],
    )
    def test_read(self, file: os.stat_result, above: list[os.stat_result]) -> None:
        real = "/apps/shop/.env" if len(above) > 1 else "/shop/.env"
        assert _is_its_directorys(file, real, [self.ROOT, *above])

    @pytest.mark.parametrize(
        ("file", "above"),
        [
            pytest.param(owned(SHOP, 0o600), [owned(WEB, 0o755)], id="another's private file"),
            pytest.param(owned(1000, 0o640, 60), [owned(SHOP, 0o755)], id="a group it is not in"),
            pytest.param(owned(0, 0o600), [owned(0, 0o1777)], id="/tmp"),
            pytest.param(owned(SHOP, 0o644), [owned(0, 0o775)], id="root's, its group writes"),
            # An application's account can rename what others keep in its directory.
            pytest.param(owned(0, 0o600), [owned(SHOP, 0o755), owned(0, 0o700)], id="root's in it"),
            pytest.param(
                owned(991, 0o600), [owned(SHOP, 0o755), owned(991, 0o700)], id="another's in it"
            ),
        ],
    )
    def test_not_read(self, file: os.stat_result, above: list[os.stat_result]) -> None:
        real = "/shop/kept/.env" if len(above) > 1 else "/shop/.env"
        assert not _is_its_directorys(file, real, [self.ROOT, *above])

    @pytest.mark.parametrize(
        ("where", "owners", "read"),
        [
            ("shop/shared", [WEB, WEB], True),
            ("shop/shared", [0, SHOP], True),
            ("shop/releases/r1", [0, SHOP, SHOP], True),
            ("apps/shop/shared", [WEB, SHOP, SHOP], True),
            ("apps/shop/shared", [WEB, 0, 0], True),
            ("shop/shared", [WEB, 0], False),
            ("shop/shared", [1000, SHOP], False),
            ("shop/releases/r1/web", [0, WEB, WEB, 0], False),
            ("srv/apps/shop", [1000, WEB, SHOP], True),
        ],
    )
    def test_inside_an_application_everything_is_of_one_account(
        self, where: str, owners: list[int], read: bool
    ) -> None:
        """Whoever has its directory can put another's in the place of ``shared``."""
        above = [self.ROOT, *(owned(uid, 0o755) for uid in owners)]

        assert _is_its_directorys(owned(owners[-1], 0o600), f"/{where}/.env", above) is read

    @pytest.mark.parametrize(("mode", "read"), [(0o775, False), (0o2775, False), (0o1777, True)])
    def test_where_others_rename_what_root_has_nothing_is_in_its_place(
        self, mode: int, read: bool
    ) -> None:
        above = [self.ROOT, owned(0, mode), owned(0, 0o700)]

        assert _is_its_directorys(owned(0, 0o600), "/shop/shared/.env", above) is read

    def test_a_file_of_an_account_in_the_middle_is_not_the_applications(self) -> None:
        above = [self.ROOT, owned(1000, 0o755), owned(WEB, 0o777), owned(SHOP, 0o755)]

        assert not _is_its_directorys(owned(WEB, 0o600), "/srv/apps/shop/.env", above)

    def test_the_name_of_an_applications_account_is_the_one_noust_gives(self) -> None:
        """The loader runs by itself, so it says it again."""
        assert env_reading.APPLICATION_ACCOUNT == ACCOUNT_PREFIX


class TestReadingIt:
    @pytest.fixture
    def shop(self, tmp_path: Path) -> Path:
        shared = tmp_path / "shop" / "shared"
        shared.mkdir(parents=True)
        (shared / ".env").write_text("ONE=1\n")
        return shared / ".env"

    def test_whoever_the_directories_above_belong_to(
        self, shop: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nobody is asked whose they are: the account of an old package's is never tried."""
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(env_reading, "readers_of", lambda source: pytest.fail("asked"))

        assert env_reading.read_as_owner(shop) == b"ONE=1\n"
        assert env_reading.read_in_place(shop) == b"ONE=1\n"

    def test_not_through_a_link_nor_with_another_name(self, shop: Path, tmp_path: Path) -> None:
        assert _in_its_place(str(shop)) == b"ONE=1\n"

        link = tmp_path / "link.env"
        link.symlink_to(shop)
        assert _in_its_place(str(link)) is None

        (tmp_path / "mine").mkdir()
        (tmp_path / "mine" / "shared").symlink_to(shop.parent)
        assert _in_its_place(str(tmp_path / "mine" / "shared" / ".env")) is None

        os.link(shop, tmp_path / "other-name")
        assert _in_its_place(str(shop)) is None

    @pytest.mark.parametrize(
        ("given", "read"),
        [
            ({WEB: b"A=1\n", SHOP: b"A=1\n"}, b"A=1\n"),
            ({WEB: None, SHOP: None}, None),
            ({WEB: b"OF=another\n", SHOP: b"A=1\n"}, Refused),
            ({WEB: None, SHOP: b"A=1\n"}, Refused),
        ],
    )
    def test_a_linked_file_has_to_be_the_same_to_every_account_on_the_way(
        self,
        monkeypatch: pytest.MonkeyPatch,
        given: dict[int, bytes | None],
        read: bytes | type[Refused] | None,
    ) -> None:
        """Read as the first alone, an application was given ``www-data``'s file by a link."""
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(env_reading, "_in_its_place", lambda source: None)
        monkeypatch.setattr(env_reading, "readers_of", lambda source: list(given))
        monkeypatch.setattr(env_reading, "_as_account", lambda source, uid: given[uid])

        if read is Refused:
            with pytest.raises(Refused, match="changed"):
                env_reading.read_as_owner("/srv/shop/.env")
        else:
            assert env_reading.read_as_owner("/srv/shop/.env") == read

    def test_noust_itself_asks_every_account_on_the_way_too(
        self, shop: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mine = os.stat(shop).st_uid
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(env_reading, "_in_its_place", lambda source: None)

        monkeypatch.setattr(env_reading, "readers_of", lambda source: [mine])
        assert env_reading.read_in_place(shop) == b"ONE=1\n"
        monkeypatch.setattr(env_reading, "readers_of", lambda source: [mine, mine + 1])
        with pytest.raises(Refused):
            env_reading.read_in_place(shop)

    def test_a_pipe_a_directory_or_nothing_is_left_to_the_other_rule(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe")

        for name in ("pipe", ".", "gone", "gone/.env"):
            assert _in_its_place(str(tmp_path / name)) is None

    def test_through_the_link_to_the_release_that_serves(self, tmp_path: Path) -> None:
        release = tmp_path / "releases" / "r1"
        release.mkdir(parents=True)
        (release / ".noust-env").write_text("A=1\n")
        (tmp_path / "current").symlink_to("releases/r1")

        assert _in_its_place(str(tmp_path / "current" / ".noust-env")) == b"A=1\n"

    def test_a_file_replaced_while_it_is_looked_at_is_read_as_it_is_now(
        self, shop: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real, left = os.readlink, [3]

        def replace(path: str) -> str:
            named = real(path)
            if left[0]:
                left[0] -= 1
                shop.with_name("new").write_text(f"LEFT={left[0]}\n")
                shop.with_name("new").replace(shop)
            return named

        monkeypatch.setattr(env_reading.os, "readlink", replace)

        assert _in_its_place(str(shop)) == b"LEFT=0\n"
        left[0] = 1000
        assert _in_its_place(str(shop)) is None

    @pytest.mark.parametrize("reader", [env_reading._put_by_root, env_reading._in_its_directory])
    def test_the_name_alone_is_not_believed(
        self,
        shop: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reader: Callable[[int], Callable[[int], None]],
    ) -> None:
        """The file has to be the one that name leads to from here."""
        secret = tmp_path / "secret.env"
        secret.write_text("ROOT_ONLY=1\n")
        monkeypatch.setattr(env_reading.os, "readlink", lambda path: str(shop))
        real, mine = os.fstat, os.stat(shop).st_uid
        fd = os.open(secret, os.O_RDONLY)

        def fstat(number: int) -> os.stat_result:
            info = list(real(number))
            if number == fd and reader is env_reading._put_by_root:
                info[stat.ST_UID] = 0
            return os.stat_result(info)

        monkeypatch.setattr(env_reading.os, "fstat", fstat)
        try:
            with pytest.raises(Refused, match="where the system says"):
                reader(mine)(fd)
        finally:
            os.close(fd)

    def test_nor_by_what_reads_the_files_of_a_tree(
        self, shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert read_inside(shop, tmp_path, limit=100) == b"ONE=1\n"
        assert read_inside(shop, tmp_path, limit=3) is None

        (shop.parent / "another").write_text("TWO=2\n")
        monkeypatch.setattr(env_reading.os, "readlink", lambda path: str(shop.parent / "another"))
        assert read_inside(shop, tmp_path, limit=100) is None

    def test_a_link_among_the_directories_it_is_named_by_is_not_followed(
        self, shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "mine").symlink_to(shop.parent)
        monkeypatch.setattr(
            env_reading.os, "readlink", lambda path: str(tmp_path / "mine" / ".env")
        )
        fd = os.open(shop, os.O_RDONLY)
        try:
            with pytest.raises(Refused, match="where the system says"):
                env_reading.where_it_is(fd)
        finally:
            os.close(fd)

    @pytest.mark.parametrize("read", [env_reading.read_in_place, env_reading.read_as_owner])
    def test_a_path_that_goes_round_is_refused_and_breaks_nothing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        read: Callable[[Path], bytes | None],
    ) -> None:
        (tmp_path / "colors").symlink_to("colors")
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        with pytest.raises(Refused, match="symbolic links"):
            read(tmp_path / "colors" / "blue" / ".env")

    def test_the_accounts_a_link_of_the_path_leads_through_are_asked_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "srv" / "shop").mkdir(parents=True)
        (tmp_path / "apps").mkdir()
        (tmp_path / "apps" / "shop").symlink_to(tmp_path / "srv" / "shop")
        real = os.lstat

        def lstat(path: str | Path, **given: Any) -> os.stat_result:
            info = list(real(path, **given))
            info[stat.ST_UID] = SHOP if Path(path) == tmp_path / "srv" / "shop" else 0
            return os.stat_result(info)

        monkeypatch.setattr(env_reading.os, "lstat", lstat)

        assert env_reading.readers_of(tmp_path / "apps" / "shop" / ".env") == [SHOP]

    def test_what_a_link_leads_to_among_roots_is_read_only_when_root_made_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(env_reading, "_only_root_writes", lambda fd: None)
        (tmp_path / "secret.env").write_text("A=1\n")
        (tmp_path / ".env").symlink_to("secret.env")
        named = str(tmp_path / ".env")
        fd = os.open(named, os.O_RDONLY)
        try:
            with pytest.raises(Refused, match="could have made"):
                env_reading._linked_by_root(named)(fd)
            monkeypatch.setattr(env_reading, "_settled", os.path.realpath)
            env_reading._linked_by_root(named)(fd)
        finally:
            os.close(fd)

    @pytest.mark.parametrize("read", [env_reading.read_in_place, env_reading.read_as_owner])
    def test_a_system_that_does_not_say_where_it_is_is_no_missing_file(
        self,
        shop: Path,
        monkeypatch: pytest.MonkeyPatch,
        read: Callable[[Path], bytes | None],
    ) -> None:
        """A rescue ``chroot`` without ``/proc``: taken for missing, the next save emptied it."""

        def gone(path: str) -> str:
            raise FileNotFoundError(2, "No such file or directory", path)

        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(env_reading, "readers_of", lambda source: [])
        monkeypatch.setattr(env_reading.os, "readlink", gone)

        with pytest.raises(Refused, match="does not say where"):
            read(shop)


class TestTheLinksOfRoots:
    @pytest.fixture
    def roots(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
        """Everything is root's and written by root alone, but what the test says."""
        others: dict[str, int] = {}
        real = os.lstat

        def lstat(path: str | Path, **given: Any) -> os.stat_result:
            info = list(real(path, **given))
            info[stat.ST_UID] = others.get(str(path), 0)
            info[stat.ST_MODE] &= ~0o022
            return os.stat_result(info)

        monkeypatch.setattr(env_reading.os, "lstat", lstat)
        return others

    @pytest.mark.parametrize("target", ["{root}/data/www", "data/www", "./data/../data/www"])
    def test_a_directory_root_moved_to_another_disk_is_followed(
        self, tmp_path: Path, roots: dict[str, int], target: str
    ) -> None:
        shop = tmp_path / "data" / "www" / "apps" / "shop"
        shop.mkdir(parents=True)
        (shop / ".env").write_text("A=1\n")
        (tmp_path / "www").symlink_to(target.format(root=tmp_path))
        roots[str(tmp_path / "data" / "www" / "apps")] = WEB
        named = str(tmp_path / "www" / "apps" / "shop" / ".env")

        assert _settled(named) == str(shop / ".env")
        assert _in_its_place(named) == b"A=1\n"

    def test_one_in_a_directory_of_anothers_is_not(
        self, tmp_path: Path, roots: dict[str, int]
    ) -> None:
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / ".env").write_text("A=1\n")
        (tmp_path / "mine").symlink_to("other")
        roots[str(tmp_path)] = WEB
        named = str(tmp_path / "mine" / ".env")

        assert _settled(named) == named
        assert _in_its_place(named) is None

    def test_links_that_go_round_end(self, tmp_path: Path, roots: dict[str, int]) -> None:
        (tmp_path / "a").symlink_to("b")
        (tmp_path / "b").symlink_to("a")

        assert _in_its_place(str(tmp_path / "a" / ".env")) is None


class TestAFileThatIsNotReadIsNeverTakenForAnEmptyOne:
    @pytest.fixture
    def shop(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> App:
        """An application whose file has two variables and is not read."""
        root = tmp_path / "shop"
        root.mkdir()
        (root / ".env").write_text("ONE=1\nTWO=2\n")

        def refuse(source: Path) -> bytes:
            raise Refused("its owner (uid 33) cannot read it")

        monkeypatch.setattr(env_manager, "read_in_place", refuse)
        return App(domain="shop.example.com", app_type="nodejs", app_path=str(root))

    @staticmethod
    def kept(shop: App) -> str:
        return (Path(shop.app_path or "") / ".env").read_text()

    def test_saving_a_variable_is_refused_and_the_file_keeps_the_others(self, shop: App) -> None:
        with pytest.raises(SecurityError) as refused:
            write_app_env(shop, {"THREE": "3"})

        assert refused.value.coded is not None
        assert refused.value.coded.code == "env_file.not_read"
        assert self.kept(shop) == "ONE=1\nTWO=2\n"

    def test_a_system_that_does_not_give_the_file_is_no_empty_file_either(
        self, shop: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(source: Path) -> bytes:
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(env_manager, "read_in_place", broken)

        with pytest.raises(SecurityError):
            write_app_env(shop, {"THREE": "3"})
        assert self.kept(shop) == "ONE=1\nTWO=2\n"

    def test_reading_them_says_so_instead_of_none(self, shop: App) -> None:
        with pytest.raises(SecurityError, match="does not read"):
            read_app_env(shop)

    def test_what_only_looks_goes_on_with_what_is_known(self, shop: App) -> None:
        assert EnvManager().read_env_file_if_given(Path(shop.app_path or "") / ".env") == {}
        assert read_known_environment(shop).values == {}

    def test_a_log_is_still_masked_with_what_the_store_keeps(
        self, shop: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shop.env_vars = {}
        store = SimpleNamespace(
            get_app=lambda domain: shop,
            get_service=lambda name: None,
            get_webhook_secret=lambda domain: None,
        )
        monkeypatch.setattr("noust.core.store.get_store", lambda: store)
        monkeypatch.setattr(
            "noust.deployers.helpers.app_env.read_environment",
            lambda app, values: SimpleNamespace(values={"BUILD_TOKEN": "s3cr3t-of-the-build"}),
        )

        assert "s3cr3t-of-the-build" in redact.app_secret_values("shop.example.com")

    def test_the_file_named_on_the_command_line_is_read_wherever_it_is(
        self, shop: App, tmp_path: Path
    ) -> None:
        """/tmp, where others write, is refused to an application's own file and not to this one."""
        named = tmp_path / "given.env"
        named.write_text("export ONE='1'\nTWO=2\n")

        assert _read_env_file(named, Logger()) == {"ONE": "1", "TWO": "2"}


class TestWhoseTheDirectoryOfTheApplicationsIs:
    @pytest.mark.parametrize(
        ("uid", "mode", "said"),
        [
            (0, 0o755, False),
            (0, 0o775, True),
            (0, 0o1777, False),
            (WEB, 0o755, True),
            (1000, 0o755, False),
        ],
    )
    def test_health_names_a_services_account_and_leaves_a_persons(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uid: int, mode: int, said: bool
    ) -> None:
        apps = tmp_path / "www" / "apps"
        apps.mkdir(parents=True)
        real = os.lstat

        def lstat(path: str | Path, **given: Any) -> os.stat_result:
            info = list(real(path, **given))
            its = Path(path) == apps.parent
            info[stat.ST_UID] = uid if its else 0
            info[stat.ST_MODE] = stat.S_IFMT(info[stat.ST_MODE]) | (mode if its else 0o755)
            return os.stat_result(info)

        monkeypatch.setattr(health.os, "lstat", lstat)
        monkeypatch.setattr(health, "Config", lambda: SimpleNamespace(apps_directory=apps))
        warnings: list[str] = []

        check = health._check_apps_directory(warnings)

        assert (check is not None) is said
        assert [f"chown root {apps.parent}" in warning for warning in warnings] == [True] * said
