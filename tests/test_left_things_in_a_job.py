# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A deployment runs in a job, which acts as the instance: who asked for it decides what it may have."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from noust.core.exceptions import DeploymentError
from noust.core.teams.leftovers import may_have
from noust.deployers.docker_compose import DockerComposeDeployer
from tests.support.teams_support import World
from tests.support.two_teams_units import systemd, units, world  # noqa: F401


@pytest.mark.parametrize(
    ("who", "given"),
    [
        ("alice", {"acme": True, "globex": False, None: False}),
        ("bob", {"acme": False, "globex": True, None: False}),
        ("admin", {"acme": True, "globex": True, None: True}),
    ],
)
def test_a_queued_deployment_is_given_what_who_asked_for_it_may_have(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    given: dict[str | None, bool],
) -> None:
    left_by = {None: None, **{slug: world.targets[slug].team_id for slug in ("acme", "globex")}}
    found: dict[str | None, bool] = {}
    done = threading.Event()

    def deploy(self: DockerComposeDeployer, *_args: Any, **_kwargs: Any) -> None:
        found.update({slug: may_have(self.store, None, team) for slug, team in left_by.items()})
        done.set()
        raise DeploymentError("far enough")

    monkeypatch.setattr(DockerComposeDeployer, "deploy", deploy)

    answer = world.client.post(
        "/api/apps",
        headers=world.as_(who),
        json={
            "domain": "new.example.org",
            "source": "https://git.example.com/a/b.git",
            "app_type": "docker-compose",
        },
    )

    assert answer.status_code == 202
    assert done.wait(20)
    assert found == given
