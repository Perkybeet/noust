# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What Docker follows for a stack cannot sit in a folder one of the stack's own containers writes.

A path of a compose file is followed when the guard judges it and followed again by Docker each time a
container starts. Between the two the path must lead to the same place, and it does only when nothing but
root can change the names on the way to it. A container of the stack that has a folder mounted with write
access can make any name inside it a link, so a bind mount, a build path or a volume's device that lives
inside such a folder is treated as any other path of the server: refused in a new stack, warned about in
one that already had it. A folder mounted whole, or read-only, is fine. The rule is applied inside
:func:`~noust.deployers.helpers.compose_guard.inspect_compose`, the one place every door judges a file,
so it reaches a deployment, an update, a redeploy, an adoption, the Docker zone's editor and a pasted
document alike.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from noust.deployers.helpers import compose_running, compose_writers
from noust.deployers.helpers.compose_guard import GuardContext, inspect_compose
from tests.support.docker_grants_samples import grants_line


def app_dir(tmp_path: Path) -> Path:
    """An application directory to judge a file against."""
    root = tmp_path / "shop-example-com"
    (root / "data").mkdir(parents=True)
    return root


def verdict(document: dict[str, Any], app: Path) -> str:
    """``refused``, ``warned`` or ``nothing`` for a document."""
    found = inspect_compose(document, app)
    return "refused" if found.refused else ("warned" if found.warned else "nothing")


class TestABindInsideAWrittenFolder:
    """One service writes a folder; another is given a path inside it."""

    def test_a_mount_inside_a_folder_another_service_writes_is_refused(
        self, tmp_path: Path
    ) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }
        found = inspect_compose(document, app)

        assert found.refused
        assert any(key[1] == compose_writers.KIND for key in found.keys.values())
        assert "./data" in found.refused[0]
        assert "can write ./" in found.refused[0]

    def test_the_same_service_with_both_is_the_same_thing(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {"services": {"web": {"image": "x", "volumes": ["./:/app", "./data:/h"]}}}

        assert verdict(document, app) == "refused"

    def test_the_whole_folder_mounted_is_fine(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {"services": {"web": {"image": "x", "volumes": ["./:/app"]}}}

        assert verdict(document, app) == "nothing"

    def test_a_sibling_path_beside_the_written_one_is_fine(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        (app / "code").mkdir()
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./data:/d"]},
                "web": {"image": "x", "volumes": ["./code:/c"]},
            }
        }

        assert verdict(document, app) == "nothing"

    def test_a_read_only_mount_of_the_folder_does_not_count_as_a_writer(
        self, tmp_path: Path
    ) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app:ro"]},
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }

        assert verdict(document, app) == "nothing"

    def test_the_long_form_read_only_does_not_count_either(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {
                    "image": "x",
                    "volumes": [
                        {"type": "bind", "source": "./", "target": "/app", "read_only": True}
                    ],
                },
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }

        assert verdict(document, app) == "nothing"


class TestWhatIsFollowedForTheStack:
    """Every path Docker follows, not only a bind mount, is held to the rule."""

    def test_the_file_of_a_secret_inside_a_written_folder_is_refused(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "secrets": ["token"]},
            },
            "secrets": {"token": {"file": "./data/token"}},
        }

        assert verdict(document, app) == "refused"

    def test_a_volume_device_inside_a_written_folder_is_refused(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {"prep": {"image": "x", "volumes": ["./:/app"]}},
            "volumes": {
                "v": {"driver_opts": {"type": "none", "o": "bind", "device": "./data/store"}}
            },
        }

        assert verdict(document, app) == "refused"

    def test_a_link_that_leaves_the_application_is_refused_whichever_rule_names_it(
        self, tmp_path: Path
    ) -> None:
        # ``./:/app`` is written and ``./data`` is inside it: the path is held back whether or not
        # ``./data`` is also a link out. Only one sentence is said for one path.

        app = app_dir(tmp_path)
        os.symlink("/etc", app / "etc")
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "volumes": ["./etc:/h"]},
            }
        }
        found = inspect_compose(document, app)

        assert found.refused
        assert all("./etc" in sentence for sentence in found.refused if "etc" in sentence)


class TestAStackThatAlreadyRuns:
    """A container whose mount's source is now a link in a written folder is said as what it is."""

    def test_a_moved_mount_is_named_as_moved_not_inherited(self, tmp_path: Path) -> None:
        # A container of ``web`` mounts ``/srv/app/data``, which has become a link to ``/`` in a folder
        # ``prep`` writes. What it runs with is not what the stack was given.
        app = tmp_path / "srv" / "app"
        app.mkdir(parents=True)
        (app / "out").symlink_to("/")
        running = compose_running.facts_of(
            _grants(
                _box("prep", binds=(str(app),)),
                _box("web", binds=(str(app / "out"),)),
            ),
            GuardContext(app_path=app),
        )

        assert any(key[1] == compose_writers.MOVED for key in running.keys.values())
        assert not any(key[1] == "outside" for key in running.keys.values())


def _box(service: str, **kw: Any) -> str:
    """One container line of a stack, for :func:`compose_running.facts_of`."""
    return grants_line(service, **kw)


def _grants(*lines: str) -> list[Any]:
    """Parse container lines into grants, the way the gate reads them."""
    from noust.core.docker.grants import parse_grants

    parsed: dict[str, Any] = {}
    for line in lines:
        parsed.update(parse_grants(line))
    return list(parsed.values())


class TestEveryDoorThatIsFollowed:
    """A build path is held to the rule; an env_file folded into the model is not."""

    def test_a_build_context_inside_a_written_folder_is_refused(self, tmp_path: Path) -> None:
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"build": {"context": "./data/ctx"}},
            }
        }

        assert verdict(document, app) == "refused"

    def test_an_env_file_inside_a_written_folder_is_left_to_the_model(self, tmp_path: Path) -> None:
        # An env_file is folded into the model by ``docker compose config``, and the writers rule
        # judges what the model says, not the path of the file. A file read as the stack starts is a
        # separate concern (what runs is what was judged), left to its own place.
        app = app_dir(tmp_path)
        document = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "env_file": "./data/app.env"},
            }
        }
        found = inspect_compose(document, app)

        assert not any(key[1] == compose_writers.KIND for key in found.keys.values())


class TestAStackThatAlreadyHadIt:
    """A record written before this check only warns; a record that knows it refuses."""

    def _nested(self) -> dict[str, Any]:
        return {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }

    def _deployer(self, tmp_path: Path) -> Any:
        from noust.core.runner import FakeRunner
        from noust.deployers.docker_compose import DockerComposeDeployer

        app = app_dir(tmp_path)
        model = {
            "services": {
                "prep": {
                    "image": "x",
                    "volumes": [{"type": "bind", "source": f"{app}", "target": "/app"}],
                },
                "web": {
                    "image": "x",
                    "volumes": [{"type": "bind", "source": f"{app}/data", "target": "/h"}],
                },
            }
        }
        import json

        runner = FakeRunner()
        runner.script(["docker", "compose"], stdout=json.dumps(model))
        dep = DockerComposeDeployer(runner=runner)
        dep.configure("shop.example.com", "src", app_path=app)
        (app / "docker-compose.yml").write_text("services: {}\n")
        dep.compose_path = app / "docker-compose.yml"
        return dep

    def test_a_record_from_before_the_check_only_warns(self, tmp_path: Path) -> None:
        from noust.deployers.helpers import compose_privileges
        from noust.deployers.helpers.compose_verdict import Heritage

        dep = self._deployer(tmp_path)
        heritage = Heritage(keys=frozenset(), not_judged=frozenset({compose_writers.KIND}))
        judged = compose_privileges.judge(dep, self._nested(), heritage=heritage, final=True)

        assert not judged.verdict.stop

    def test_a_record_that_knows_the_check_refuses(self, tmp_path: Path) -> None:
        from noust.deployers.helpers import compose_privileges
        from noust.deployers.helpers.compose_verdict import Heritage

        dep = self._deployer(tmp_path)
        heritage = Heritage(keys=frozenset(), not_judged=frozenset())
        judged = compose_privileges.judge(dep, self._nested(), heritage=heritage, final=True)

        assert judged.verdict.stop


class TestAnUpdateDoesNotSlipANewMountPast:
    """A record from before the check only excuses what the containers witness, not a new mount."""

    def test_a_push_that_adds_a_nested_mount_a_container_never_had_is_refused(
        self, tmp_path: Path
    ) -> None:
        import json

        from noust.core.runner import FakeRunner
        from noust.core.store import App, AppStatus, AppType, NoustStore
        from noust.deployers.docker_compose import DockerComposeDeployer
        from noust.deployers.helpers import compose_privileges
        from tests.support.docker_grants_samples import container_id, grants_line, ps_row

        app = app_dir(tmp_path)
        NoustStore.reset_instance()
        store = NoustStore(tmp_path / "n.db")
        store.create_app(
            App(
                domain="shop.example.com",
                app_type=AppType.DOCKER_COMPOSE.value,
                source="s",
                app_path=str(app),
                status=AppStatus.RUNNING.value,
            )
        )
        # An entry from before the check (no written key, not complete), and a container that only
        # ever mounted the whole tree. The push now adds a path inside it.
        with store._transaction() as cursor:
            cursor.execute(
                "INSERT INTO compose_accepted (domain, findings, source, accepted_by, accepted_at, "
                "inherited) VALUES ('shop.example.com', '[]', 'deploy', '', "
                "'2026-11-01T00:00:00+00:00', 0)"
            )
        pushed = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }
        model = {
            "services": {
                "prep": {
                    "image": "x",
                    "volumes": [{"type": "bind", "source": str(app), "target": "/app"}],
                },
                "web": {
                    "image": "x",
                    "volumes": [{"type": "bind", "source": f"{app}/data", "target": "/h"}],
                },
            }
        }
        runner = FakeRunner()
        runner.script(["docker", "compose"], stdout=json.dumps(model))
        dep = DockerComposeDeployer(runner=runner)
        dep.configure("shop.example.com", "src", app_path=app)
        dep.store = store
        (app / "docker-compose.yml").write_text("services: {}\n")
        dep.compose_path = app / "docker-compose.yml"
        project = dep._compose("ps")[dep._compose("ps").index("-p") + 1]
        runner.script(
            ["docker", "ps"],
            stdout=ps_row(
                container_id("prep"), f"{project}-prep-1", project=project, service="prep"
            ),
        )
        runner.script(["docker", "inspect"], stdout=grants_line("prep", binds=(str(app),)))

        judged = compose_privileges.judge(
            dep, pushed, heritage=compose_privileges.heritage_of_update(dep), final=True
        )

        assert judged.verdict.stop


class TestEveryDoorForTheRule:
    """A preview meets the static guard at the parse step like any deploy."""

    def test_a_preview_is_judged_by_the_static_guard_too(self, tmp_path: Path) -> None:
        # The step that resolves the model is skipped for a preview; the static guard of the parse
        # step (``_parse_compose_services``) is not, so a nested mount is refused there.
        from noust.core.exceptions import DeploymentError
        from noust.core.runner import FakeRunner
        from noust.deployers.docker_compose import DockerComposeDeployer

        app = app_dir(tmp_path)
        dep = DockerComposeDeployer(runner=FakeRunner())
        dep.configure("pr-7.example.com", "src", app_path=app)
        dep.preview_parent = "shop.example.com"
        nested = {
            "services": {
                "prep": {"image": "x", "volumes": ["./:/app"]},
                "web": {"image": "x", "volumes": ["./data:/h"]},
            }
        }

        with pytest.raises(DeploymentError):
            dep._check_host_privileges(nested)
