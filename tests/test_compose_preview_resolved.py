# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A preview's mounts are taken from what Compose resolves its file to with the preview's own variables.

A path made of variables (``${DATADIR}:/data``) leads where the variables the preview copied from its
original say: production's data. It is isolated once Compose has resolved it, and a preview Compose
cannot resolve does not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from noust.core.exceptions import DeploymentError
from noust.core.runner import CommandResult, FakeRunner
from noust.core.store import NoustStore
from noust.deployers import docker_compose
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import compose_privileges
from noust.deployers.helpers.compose_preview import DATA_DIR, isolate

PARENT = "shop.example.com"
PREVIEW = "pr-7-shop-example-com.previews.example.com"
PORT = 4321
CHECKOUT = Path("/var/www/apps/pr-7")

#: What the repository says: where the data is, the original's variables say.
WRITTEN: dict[str, Any] = {
    "services": {
        "web": {
            "image": "nginx",
            "ports": ["8080:80"],
            "environment": {"SECRET": "${SECRET}"},
            "volumes": ["${DATADIR}:/data", "./static:/static"],
        }
    }
}


def _resolved(checkout: Path, data: str = "/srv/shop/data") -> dict[str, Any]:
    """What Compose prints for :data:`WRITTEN` with the original's variables."""
    return {
        "name": "pr-7",
        "services": {
            "web": {
                "image": "nginx",
                "ports": [
                    {"target": 80, "published": "8080", "protocol": "tcp", "mode": "ingress"}
                ],
                "environment": {"SECRET": "s3cr3t-of-the-original"},
                "volumes": [
                    {"type": "bind", "source": data, "target": "/data", "bind": {}},
                    {"type": "bind", "source": str(checkout / "static"), "target": "/static"},
                ],
            }
        },
        "networks": {"default": {"name": "pr-7_default"}},
    }


class TestIsolatingTheModel:
    def test_a_path_made_of_a_variable_is_redirected_where_it_resolves(self) -> None:
        result = isolate(
            WRITTEN,
            port=PORT,
            app_path=CHECKOUT,
            compose_dir=CHECKOUT,
            is_file=lambda _path: False,
            model=_resolved(CHECKOUT),
        )

        volumes = result.document["services"]["web"]["volumes"]
        assert volumes[0]["source"] == str(CHECKOUT / DATA_DIR / "srv/shop/data")
        assert not result.warnings

    def test_the_previews_own_checkout_is_left_as_it_resolves(self) -> None:
        result = isolate(
            WRITTEN,
            port=PORT,
            app_path=CHECKOUT,
            compose_dir=CHECKOUT,
            is_file=lambda _path: False,
            model=_resolved(CHECKOUT),
        )

        assert result.document["services"]["web"]["volumes"][1]["source"] == str(
            CHECKOUT / "static"
        )

    def test_a_file_of_the_original_is_mounted_read_only(self) -> None:
        result = isolate(
            WRITTEN,
            port=PORT,
            app_path=CHECKOUT,
            compose_dir=CHECKOUT,
            is_file=lambda path: path == "/srv/shop/license.key",
            model=_resolved(CHECKOUT, data="/srv/shop/license.key"),
        )

        mount = result.document["services"]["web"]["volumes"][0]
        assert mount["source"] == "/srv/shop/license.key" and mount["read_only"] is True

    def test_without_the_model_the_variable_is_a_folder_of_the_previews_own(self) -> None:
        result = isolate(
            WRITTEN, port=PORT, app_path=CHECKOUT, compose_dir=CHECKOUT, is_file=lambda _p: False
        )

        source = result.document["services"]["web"]["volumes"][0].split(":")[0]
        assert source.startswith(str(CHECKOUT / DATA_DIR)) and "$" not in source
        assert any("DATADIR" in warning for warning in result.warnings)

    @pytest.mark.parametrize(
        "document",
        [
            {
                "include": ["other.yml"],
                "services": {"web": {"image": "nginx", "ports": ["8080:80"]}},
            },
            {
                "services": {
                    "web": {
                        "extends": {"file": "base.yml", "service": "web"},
                        "ports": ["8080:80"],
                    }
                }
            },
        ],
    )
    def test_a_file_that_brings_in_another_is_refused(self, document: dict[str, Any]) -> None:
        with pytest.raises(DeploymentError) as caught:
            isolate(document, port=PORT, app_path=CHECKOUT, compose_dir=CHECKOUT)

        assert caught.value.coded is not None
        assert caught.value.coded.code == "compose_guard.preview_composed"


class _Compose(FakeRunner):
    """Compose resolving the repository's file to ``model``, and any other file to what it says."""

    def __init__(self, original: Path, model: dict[str, Any] | None) -> None:
        super().__init__()
        self.original = original
        self.model = model

    def _lookup(self, argv: Any, user: str | None = None, env: Any = None) -> CommandResult:
        result = super()._lookup(argv, user, env)
        words = list(result.argv)
        if "config" not in words or "-f" not in words:
            return result
        named = Path(words[words.index("-f") + 1])
        if named == self.original:
            if self.model is None:
                return CommandResult(result.argv, 1, "", "required variable DATADIR is missing")
            return CommandResult(result.argv, 0, json.dumps(self.model), "")
        return CommandResult(result.argv, 0, json.dumps(yaml.safe_load(named.read_text())), "")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[NoustStore]:
    """A store in the test's directory, installed as the process-wide one."""
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    monkeypatch.setattr(docker_compose, "get_store", lambda: instance)
    yield instance
    NoustStore.reset_instance()


def _preview(tmp_path: Path, store: NoustStore, model: dict[str, Any] | None) -> Any:
    checkout = tmp_path / "pr-7"
    checkout.mkdir()
    original = checkout / "docker-compose.yml"
    original.write_text(yaml.safe_dump(WRITTEN))
    deployer = DockerComposeDeployer(runner=_Compose(original, model))
    deployer.configure(PREVIEW, str(checkout), app_path=checkout, port=PORT, preview_parent=PARENT)
    deployer.store = store
    deployer._discover_compose_file()
    return deployer


class TestThePreviewRunsWhatWasResolved:
    def test_its_copy_mounts_its_own_data_where_the_variable_leads(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))

        deployer._check_final_privileges()

        copy = yaml.safe_load(deployer.compose_path.read_text())
        sources = [mount["source"] for mount in copy["services"]["web"]["volumes"]]
        assert sources[0] == str(tmp_path / "pr-7" / DATA_DIR / "srv/shop/data")
        assert "/srv/shop/data" not in sources

    def test_no_value_of_its_variables_is_written_into_the_tree(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))

        deployer._check_final_privileges()

        assert "s3cr3t-of-the-original" not in deployer.compose_path.read_text()
        assert "${SECRET}" in deployer.compose_path.read_text()

    def test_compose_is_asked_about_the_repository_file_not_the_copy(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))

        deployer._check_final_privileges()

        asked = [c for c in deployer.runner.calls if "config" in c]
        assert str(tmp_path / "pr-7" / "docker-compose.yml") in asked[0]

    def test_it_is_judged_as_what_will_run(
        self, tmp_path: Path, store: NoustStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))
        judged: list[dict[str, Any]] = []
        monkeypatch.setattr(
            compose_privileges,
            "check_host_privileges",
            lambda _deployer, document, **kwargs: judged.append({"document": document, **kwargs}),
        )

        deployer._check_final_privileges()

        assert judged and judged[0]["final"] is True
        assert judged[0]["document"]["services"]["web"]["volumes"][0]["source"].startswith(
            str(tmp_path / "pr-7" / DATA_DIR)
        )

    def test_a_preview_compose_cannot_resolve_does_not_run(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, None)

        with pytest.raises(DeploymentError) as caught:
            deployer._check_final_privileges()

        assert caught.value.coded is not None
        assert caught.value.coded.code == "compose_guard.preview_unresolved"
        assert "DATADIR is missing" in str(caught.value)
        assert not [c for c in deployer.runner.calls if "up" in c]

    def test_a_restart_that_finds_the_file_again_keeps_it_isolated(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))
        deployer._check_final_privileges()
        # What a restart, a rollback or a restore does: find the file again, with no deployment.
        again = _preview_again(tmp_path, store, _resolved(tmp_path / "pr-7"))

        assert _sources(again.compose_path)[0] == str(
            tmp_path / "pr-7" / DATA_DIR / "srv/shop/data"
        )

    def test_a_restart_compose_cannot_resolve_mounts_nothing_of_the_original(
        self, tmp_path: Path, store: NoustStore
    ) -> None:
        deployer = _preview(tmp_path, store, _resolved(tmp_path / "pr-7"))
        deployer._check_final_privileges()

        again = _preview_again(tmp_path, store, None)

        source = _sources(again.compose_path)[0]
        assert "$" not in source and source.startswith(str(tmp_path / "pr-7" / DATA_DIR))


def _preview_again(tmp_path: Path, store: NoustStore, model: dict[str, Any] | None) -> Any:
    checkout = tmp_path / "pr-7"
    deployer = DockerComposeDeployer(runner=_Compose(checkout / "docker-compose.yml", model))
    deployer.configure(PREVIEW, str(checkout), app_path=checkout, port=PORT, preview_parent=PARENT)
    deployer.store = store
    deployer._discover_compose_file()
    return deployer


def _sources(copy: Path) -> list[str]:
    volumes = yaml.safe_load(copy.read_text())["services"]["web"]["volumes"]
    return [v["source"] if isinstance(v, dict) else v.split(":")[0] for v in volumes]
