# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the console server's modelled systemd says about several units at once (4.4).

The Services page reads the PID, memory, uptime and boot setting of every unit Noust manages with one
``systemctl show --no-pager -p <properties> -- <units>`` (``ServiceManager.describe_units``). The sandbox
the console is developed and photographed on answered that call with an empty ``FragmentPath=`` for all of
them, so the real API had nothing to say and the page showed dashes in "Since", in the memory and in the
PID of a server that was running them. What is defended:

- **A unit that runs answers for itself**: its start time, its PID, its memory and that it starts at boot.
- **A unit that does not run** has no start time, and one systemd does not know says so.
- **The answer is the one the manager reads**: the Services page's own rows, through the real manager, say
  how long each unit has been up.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from noust.core.runner import CommandRunner
from noust.managers.service_manager import DESCRIBE_PROPERTIES, ServiceManager
from scripts.console_server.machine import Unit
from scripts.console_server.runner import make_runner


def machine(tmp_path: Path):
    started = datetime.now() - timedelta(hours=5)
    units = {
        "shop-example-com": Unit(active="active", pid=2201, since=started),
        "clientes-example-com": Unit(active="failed", since=started),
        "nginx": Unit(active="inactive", enabled=False, managed=False),
    }
    return make_runner(units, {}, {}, [], tmp_path / "units"), started


def manager(runner) -> ServiceManager:
    assert isinstance(runner, CommandRunner)
    return ServiceManager(runner=runner)


class TestSeveralUnitsAtOnce:
    def test_a_unit_that_runs_answers_for_itself(self, tmp_path: Path) -> None:
        runner, _ = machine(tmp_path)

        described = manager(runner).describe_units(["shop-example-com", "clientes-example-com"])

        shop = described["shop-example-com"]
        assert shop["ActiveState"] == "active"
        assert shop["MainPID"] == "2201"
        assert shop["MemoryCurrent"] != "0"
        assert shop["UnitFileState"] == "enabled"
        assert shop["ActiveEnterTimestamp"].endswith(" UTC")

    def test_each_unit_has_its_own_block_and_only_the_properties_asked_for(
        self, tmp_path: Path
    ) -> None:
        runner, _ = machine(tmp_path)

        described = manager(runner).describe_units(
            ["shop-example-com", "clientes-example-com"], fields=("Id", "ActiveState")
        )

        assert described == {
            "shop-example-com": {"Id": "shop-example-com.service", "ActiveState": "active"},
            "clientes-example-com": {"Id": "clientes-example-com.service", "ActiveState": "failed"},
        }

    def test_a_unit_that_is_not_running_has_no_start_time(self, tmp_path: Path) -> None:
        runner, _ = machine(tmp_path)

        described = manager(runner).describe_units(["clientes-example-com", "nginx"])

        assert described["clientes-example-com"]["ActiveEnterTimestamp"] == ""
        assert described["nginx"]["UnitFileState"] == "disabled"

    def test_a_unit_systemd_does_not_know_says_so(self, tmp_path: Path) -> None:
        runner, _ = machine(tmp_path)

        described = manager(runner).describe_units(["never-heard-of-it"])

        assert described["never-heard-of-it"]["LoadState"] == "not-found"

    def test_every_property_the_manager_asks_for_by_default_is_known(self, tmp_path: Path) -> None:
        runner, _ = machine(tmp_path)

        shop = manager(runner).describe_units(["shop-example-com"])["shop-example-com"]

        assert set(DESCRIBE_PROPERTIES) <= set(shop)


class TestWhatThePageReads:
    def test_the_rows_say_how_long_a_unit_has_been_up_and_its_pid(self, tmp_path: Path) -> None:
        runner, started = machine(tmp_path)

        status = manager(runner).status_from_properties(
            "shop-example-com",
            manager(runner).describe_units(["shop-example-com"])["shop-example-com"],
            managed=True,
        )

        assert status["pid"] == "2201"
        assert status["enabled"] is True
        assert status["uptime"] != ""
        # The model's clock is local time written as UTC: the moment is the one the unit was given.
        assert started.astimezone().strftime("%Y") in status["uptime"]
