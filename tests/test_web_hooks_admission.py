# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which deliveries of an application's webhooks are taken: the one answer of both doors.

``/hooks/deploy/{domain}`` (the forges) and ``/hooks/registry/{domain}`` (the registries) share the
application's secret and its count of wrong credentials. Both ask
:func:`noust.web.api.hooks.admit`: a right credential is taken whatever others sent, and a signed
delivery is honoured once, whatever the headers no signature covers say.
"""

# The forge-hook harness is imported rather than replicated.
# ruff: noqa: F811

from __future__ import annotations

import ast
import inspect
import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from noust.core.container_store import ContainerSettings, ContainerStore
from noust.core.exceptions import QueueFullError
from noust.core.registry_events import registry_hook_token
from noust.core.store import App, NoustStore
from noust.web.api import hooks as hooks_module
from noust.web.api import registry_hooks
from noust.web.api.hooks import mint_webhook_secret
from tests.support.web_auth import iter_routes
from tests.support.web_hooks import (  # noqa: F401  (pytest resolves fixtures by name)
    DOMAIN,
    PUSH_MAIN,
    app,
    client,
    fresh_delivery_cache,
    github_headers,
    github_signature,
    queued,
    secret,
    seeded,
    store,
)

IMAGE_DOMAIN = "img.example.com"
IMAGE = "ghcr.io/owner/app:1.4"

#: More wrong deliveries than any application's hook takes before it stops answering them.
FLOOD = 12


def push_image(tag: str = "1.4", digest: str = "sha256:" + "b" * 64) -> bytes:
    return json.dumps(
        {
            "action": "published",
            "registry_package": {
                "package_type": "CONTAINER",
                "package_version": {
                    "version": digest,
                    "package_url": f"ghcr.io/owner/app:{tag}",
                    "container_metadata": {"tag": {"name": tag, "digest": digest}},
                },
            },
        }
    ).encode()


def hub_body() -> bytes:
    return json.dumps(
        {"push_data": {"tag": "1.4"}, "repository": {"repo_name": "owner/app"}}
    ).encode()


def image_headers(secret: str, body: bytes, delivery: str = "d-1") -> dict[str, str]:
    return {
        "X-Hub-Signature-256": github_signature(secret, body),
        "X-GitHub-Event": "registry_package",
        "X-GitHub-Delivery": delivery,
        "Content-Type": "application/json",
    }


@pytest.fixture
def image_secret(store: NoustStore) -> str:
    store.create_app(
        App(
            domain=IMAGE_DOMAIN,
            app_type="container",
            source=IMAGE,
            port=3001,
            app_path="/var/www/apps/img-example-com",
        )
    )
    ContainerStore(store).save(
        IMAGE_DOMAIN,
        ContainerSettings(method="image", image=IMAGE, digest="sha256:" + "a" * 64),
        actor="test",
    )
    return mint_webhook_secret(IMAGE_DOMAIN)


@pytest.fixture
def jobs(queued: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Both doors queue into the same list."""
    monkeypatch.setattr(registry_hooks, "get_job_manager", hooks_module.get_job_manager)
    return queued


def flood(client: TestClient, domain: str, door: str) -> list[int]:
    """Present wrong credentials for an application until well past its limit."""
    address = (
        f"/hooks/registry/{domain}/{'0' * 40}" if door == "registry" else f"/hooks/deploy/{domain}"
    )
    wrong = {"X-Hub-Signature-256": "sha256=" + "0" * 64}
    return [client.post(address, content=b"{}", headers=wrong).status_code for _ in range(FLOOD)]


class TestWhatOthersSendStopsNothing:
    @pytest.mark.parametrize("door", ["deploy", "registry"])
    def test_a_push_is_taken_while_wrong_credentials_are_refused(
        self, client: TestClient, secret: str, jobs: list[dict[str, Any]], door: str
    ) -> None:
        assert flood(client, DOMAIN, door)[-1] == 429

        answer = client.post(
            f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
        )

        assert answer.status_code == 202, answer.text
        assert len(jobs) == 1

    @pytest.mark.parametrize("door", ["deploy", "registry"])
    def test_an_image_signed_by_its_registry_is_taken_too(
        self, client: TestClient, image_secret: str, jobs: list[dict[str, Any]], door: str
    ) -> None:
        assert flood(client, IMAGE_DOMAIN, door)[-1] == 429
        body = push_image()

        answer = client.post(
            f"/hooks/registry/{IMAGE_DOMAIN}",
            content=body,
            headers=image_headers(image_secret, body),
        )

        assert answer.status_code == 202, answer.text
        assert len(jobs) == 1

    def test_so_are_a_secret_in_a_header_and_a_token_in_the_address(
        self, client: TestClient, secret: str, image_secret: str, jobs: list[dict[str, Any]]
    ) -> None:
        """GitLab and Docker Hub sign nothing; what proves them is still checked first."""
        flood(client, DOMAIN, "deploy")
        flood(client, IMAGE_DOMAIN, "registry")

        gitlab = client.post(
            f"/hooks/deploy/{DOMAIN}",
            content=PUSH_MAIN,
            headers={"X-Gitlab-Token": secret, "X-Gitlab-Event": "Push Hook"},
        )
        token = registry_hook_token(image_secret, IMAGE_DOMAIN)
        hub = client.post(f"/hooks/registry/{IMAGE_DOMAIN}/{token}", content=hub_body())

        assert gitlab.status_code == 202, gitlab.text
        assert hub.status_code in (200, 202), hub.text

    def test_a_credential_that_is_not_ascii_is_a_wrong_one(
        self, client: TestClient, secret: str, image_secret: str
    ) -> None:
        odd = "é".encode("latin-1")
        for header in ("X-Gitlab-Token", "X-Gitea-Signature", "X-Hub-Signature-256"):
            value = b"sha256=" + odd if header.startswith("X-Hub") else odd
            answer = client.post(
                f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers={header: value}
            )
            assert answer.status_code == 401, header
        assert client.post(f"/hooks/registry/{IMAGE_DOMAIN}/%C3%A9").status_code == 401


def _other_id(headers: dict[str, str]) -> dict[str, str]:
    return {**headers, "X-GitHub-Delivery": "another"}


def _no_id(headers: dict[str, str]) -> dict[str, str]:
    return {name: value for name, value in headers.items() if name != "X-GitHub-Delivery"}


def _capitals(headers: dict[str, str]) -> dict[str, str]:
    digest = headers["X-Hub-Signature-256"].removeprefix("sha256=").upper()
    return {**_other_id(headers), "X-Hub-Signature-256": f"sha256= {digest} "}


def _as_gitea(headers: dict[str, str]) -> dict[str, str]:
    digest = headers["X-Hub-Signature-256"].removeprefix("sha256=")
    return {"X-Gitea-Signature": digest, "X-Gitea-Delivery": "another"}


def _as_bitbucket(headers: dict[str, str]) -> dict[str, str]:
    return {
        "X-Hub-Signature": headers["X-Hub-Signature-256"],
        "X-Request-UUID": "another",
        "X-Event-Key": "repo:push",
    }


def _other_event(headers: dict[str, str]) -> dict[str, str]:
    return {**_other_id(headers), "X-GitHub-Event": "release"}


class TestASignedDeliveryIsHonouredOnce:
    @pytest.mark.parametrize(
        "rewrite", [_other_id, _no_id, _capitals, _as_gitea, _as_bitbucket, _other_event]
    )
    def test_whatever_the_headers_its_signature_does_not_cover_say(
        self,
        client: TestClient,
        secret: str,
        jobs: list[dict[str, Any]],
        rewrite: Callable[[dict[str, str]], dict[str, str]],
    ) -> None:
        headers = github_headers(secret, PUSH_MAIN, delivery="first")
        assert (
            client.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=headers).status_code
            == 202
        )

        again = client.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=rewrite(headers))

        assert again.json() == {"status": "ignored", "reason": "duplicate"}
        assert len(jobs) == 1

    @pytest.mark.parametrize("rewrite", [_other_id, _no_id, _capitals])
    def test_at_the_registries_door_too(
        self,
        client: TestClient,
        image_secret: str,
        jobs: list[dict[str, Any]],
        rewrite: Callable[[dict[str, str]], dict[str, str]],
    ) -> None:
        body = push_image()
        headers = image_headers(image_secret, body)
        address = f"/hooks/registry/{IMAGE_DOMAIN}"
        assert client.post(address, content=body, headers=headers).status_code == 202

        again = client.post(address, content=body, headers=rewrite(headers))

        assert again.json() == {"status": "ignored", "reason": "duplicate"}
        assert len(jobs) == 1


class TestWhatIsNotARepeat:
    def test_another_push_is_another_delivery(
        self, client: TestClient, secret: str, jobs: list[dict[str, Any]]
    ) -> None:
        for after in ("1" * 40, "2" * 40):
            body = json.dumps({"ref": "refs/heads/main", "after": after}).encode()
            answer = client.post(
                f"/hooks/deploy/{DOMAIN}", content=body, headers=github_headers(secret, body)
            )
            assert answer.status_code == 202
        assert len(jobs) == 2

    def test_the_same_body_for_another_application_is_its_own(
        self, client: TestClient, store: NoustStore, secret: str, jobs: list[dict[str, Any]]
    ) -> None:
        store.create_app(
            App(
                domain="other.example.com",
                app_type="nodejs",
                source="https://github.com/you/other",
                branch="main",
                port=3002,
                app_path="/var/www/apps/other-example-com",
            )
        )
        theirs = mint_webhook_secret("other.example.com")
        for domain, key in ((DOMAIN, secret), ("other.example.com", theirs)):
            answer = client.post(
                f"/hooks/deploy/{domain}", content=PUSH_MAIN, headers=github_headers(key, PUSH_MAIN)
            )
            assert answer.status_code == 202
        assert len(jobs) == 2

    def test_a_forge_told_of_both_addresses_is_heard_at_each(
        self, client: TestClient, image_secret: str, jobs: list[dict[str, Any]]
    ) -> None:
        """The same body goes to both, and only one of them acts on the event it carries."""
        body = push_image()
        ignored = client.post(
            f"/hooks/deploy/{IMAGE_DOMAIN}",
            content=body,
            headers=image_headers(image_secret, body, delivery="to-the-forge-door"),
        )
        taken = client.post(
            f"/hooks/registry/{IMAGE_DOMAIN}",
            content=body,
            headers=image_headers(image_secret, body, delivery="to-the-registry-door"),
        )
        assert ignored.json()["reason"] == "event"
        assert taken.status_code == 202, taken.text
        assert len(jobs) == 1

    def test_gitlab_signs_nothing_so_its_own_id_says_what_a_repeat_is(
        self, client: TestClient, secret: str, jobs: list[dict[str, Any]]
    ) -> None:
        codes = [
            client.post(
                f"/hooks/deploy/{DOMAIN}",
                content=PUSH_MAIN,
                headers={
                    "X-Gitlab-Token": secret,
                    "X-Gitlab-Event": "Push Hook",
                    "X-Gitlab-Event-UUID": uuid,
                },
            ).status_code
            for uuid in ("one", "two", "two")
        ]
        assert codes == [202, 202, 200]
        assert len(jobs) == 2

    def test_one_that_queued_nothing_can_be_sent_again(
        self,
        client: TestClient,
        secret: str,
        jobs: list[dict[str, Any]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The queue had no room: the sender's retry, the same body under another id, is heard."""

        class Full:
            def create_job(self, **kwargs: Any) -> Any:
                raise QueueFullError("The deploy queue is full", limit=1)

        with monkeypatch.context() as patch:
            patch.setattr(hooks_module, "get_job_manager", lambda: Full())
            refused = client.post(
                f"/hooks/deploy/{DOMAIN}",
                content=PUSH_MAIN,
                headers=github_headers(secret, PUSH_MAIN),
            )
        assert refused.status_code >= 400 and jobs == []

        codes = [
            client.post(
                f"/hooks/deploy/{DOMAIN}",
                content=PUSH_MAIN,
                headers=github_headers(secret, PUSH_MAIN),
            ).status_code
            for _ in range(2)
        ]
        assert codes == [202, 200]
        assert len(jobs) == 1


def test_every_address_of_an_application_asks_the_same_question(app: FastAPI) -> None:
    """A new door under ``/hooks/{...}/{domain}`` goes through ``admit`` or fails here."""
    doors = {
        route.endpoint
        for path, route in iter_routes(app.routes)
        if isinstance(route, APIRoute) and path.startswith("/hooks/") and "{domain}" in path
    }
    assert {door.__name__ for door in doors} >= {"deliver", "deliver_registry"}
    for door in doors:
        tree = ast.parse(inspect.getsource(door))
        called = {
            node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
        }
        assert "admit" in called, f"{door.__module__}.{door.__name__} decides by itself"
        assert not called & {"body", "get_webhook_secret", "get_webhook_failures"}, door.__name__
