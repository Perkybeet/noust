# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Tests for git webhook auto-deploy.

``POST /hooks/deploy/{domain}`` is the panel's only deliberately
unauthenticated mutation, so these tests are written as attacks first: a
delivery without a signature, with a wrong signature, against a domain that
has no secret, a replayed delivery id, and a flood that must still meet the
rate limiter. Only then do they check that a correctly signed push from
GitHub, GitLab or Gitea queues the one update job the panel already has,
recorded as webhook-triggered.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from noust.core.store import App, NoustStore
from noust.web.api.hooks import mint_webhook_secret, webhook_update_job
from noust.web.auth import CSRF_HEADER_NAME, SecurityConfig
from noust.web.jobs import Job, JobContext, JobType
from noust.web.server import create_app as build_app
from noust.web.server import get_token_manager
from tests.support.web_hooks import (  # noqa: F401
    DOMAIN,
    PUSH_MAIN,
    admin,
    app,
    audit_entries,
    client,
    fresh_delivery_cache,
    gitea_signature,
    github_headers,
    github_signature,
    queued,
    read_audit,
    secret,
    seeded,
    store,
)

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811


def hook_outcomes(tmp_path: Path) -> set[str]:
    """
    Collect the recorded results of every hook delivery.

    Args:
        tmp_path: Per-test temporary directory.

    Returns:
        The distinct ``result`` values recorded for ``hooks.deploy``.
    """
    return {
        entry["result"] for entry in audit_entries(tmp_path) if entry["action"] == "hooks.deploy"
    }


# ---------------------------------------------------------------------------
# Signed deliveries queue the update job
# ---------------------------------------------------------------------------


def test_a_valid_github_signature_queues_a_webhook_update(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A correctly signed push answers 202 with the job id."""
    response = client.post(
        f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
    )

    assert response.status_code == 202, response.text
    assert response.json()["job_id"] == "job-1"
    assert len(queued) == 1
    assert queued[0]["func"] is webhook_update_job
    assert queued[0]["kwargs"] == {"domain": DOMAIN}
    assert queued[0]["job_type"] == JobType.UPDATE
    assert queued[0]["metadata"]["trigger"] == "webhook"
    assert queued[0]["metadata"]["provider"] == "github"
    assert queued[0]["actor"] == "webhook"


def test_a_valid_gitlab_token_queues_a_webhook_update(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """GitLab authenticates with a shared token rather than a signature."""
    response = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers={
            "X-Gitlab-Token": secret,
            "X-Gitlab-Event-UUID": str(uuid.uuid4()),
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 202, response.text
    assert len(queued) == 1
    assert queued[0]["metadata"]["provider"] == "gitlab"


def test_a_valid_gitea_signature_queues_a_webhook_update(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """Gitea signs like GitHub but without the ``sha256=`` prefix."""
    response = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers={
            "X-Gitea-Signature": gitea_signature(secret, PUSH_MAIN),
            "X-Gitea-Delivery": str(uuid.uuid4()),
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 202, response.text
    assert len(queued) == 1
    assert queued[0]["metadata"]["provider"] == "gitea"


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_a_bad_signature_is_refused_without_details(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A wrong signature answers 401 and explains nothing."""
    response = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers={
            "X-Hub-Signature-256": github_signature("not-the-secret", PUSH_MAIN),
            "X-GitHub-Delivery": str(uuid.uuid4()),
        },
    )

    assert response.status_code == 401
    assert queued == []
    # No hint about what was wrong: not the provider, not the expected shape.
    assert response.json() == {"detail": "Unauthorized"}


def test_a_delivery_without_any_credential_is_refused(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """No signature header at all is a 401, not a 404: the hook exists."""
    response = client.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN)

    assert response.status_code == 401
    assert queued == []


def test_a_wrong_gitlab_token_is_refused(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A GitLab token that is not the secret answers 401."""
    response = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers={"X-Gitlab-Token": "not-the-secret"},
    )

    assert response.status_code == 401
    assert queued == []


def test_a_domain_without_a_secret_is_a_generic_404(
    client: TestClient, seeded: App, queued: list[dict[str, Any]]
) -> None:
    """An app with webhooks disabled and an unknown domain are told apart by nothing."""
    disabled = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers=github_headers("whatever", PUSH_MAIN),
    )
    unknown = client.post(
        "/hooks/deploy/nothing.example.com",
        content=PUSH_MAIN,
        headers=github_headers("whatever", PUSH_MAIN),
    )
    not_a_domain = client.post(
        "/hooks/deploy/not_a_domain!",
        content=PUSH_MAIN,
        headers=github_headers("whatever", PUSH_MAIN),
    )

    assert disabled.status_code == 404
    assert unknown.status_code == 404
    assert not_a_domain.status_code == 404
    assert disabled.json() == unknown.json() == not_a_domain.json()
    assert queued == []


# ---------------------------------------------------------------------------
# Branch filter and replay protection
# ---------------------------------------------------------------------------


def test_a_push_to_another_branch_is_ignored_without_a_job(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """The app tracks main; a push to develop is acknowledged and dropped."""
    body = json.dumps({"ref": "refs/heads/develop"}).encode()

    response = client.post(
        f"/hooks/deploy/{DOMAIN}", content=body, headers=github_headers(secret, body)
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ignored", "reason": "branch"}
    assert queued == []


def test_a_payload_without_a_ref_is_ignored_when_a_branch_is_tracked(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A ping event carries no ref and must not deploy a branch-tracking app."""
    body = json.dumps({"zen": "Anything added dilutes everything else."}).encode()

    response = client.post(
        f"/hooks/deploy/{DOMAIN}", content=body, headers=github_headers(secret, body)
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ignored", "reason": "branch"}
    assert queued == []


def test_a_replayed_delivery_id_is_ignored(
    client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """The same delivery id twice queues exactly one job."""
    headers = github_headers(secret, PUSH_MAIN, delivery="delivery-1")

    first = client.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=headers)
    second = client.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json() == {"status": "ignored", "reason": "duplicate"}
    assert len(queued) == 1


# ---------------------------------------------------------------------------
# The middleware still stands in front of the hook
# ---------------------------------------------------------------------------


def test_rate_limiting_applies_to_the_hook_surface(tmp_path: Path, store: NoustStore) -> None:
    """The hook is exempt from sessions, not from the rate limiter."""
    app = build_app(
        SecurityConfig(state_dir=tmp_path / "state", rate_limit_requests=3, rate_limit_window=60)
    )
    client = TestClient(app, client=("testclient", 50000))

    statuses = [
        client.post("/hooks/deploy/nothing.example.com", content=b"{}").status_code
        for _ in range(6)
    ]

    assert statuses[0] == 404
    assert 429 in statuses, f"the rate limiter never engaged: {statuses}"
    assert statuses[-1] == 429


OTHER_DOMAIN = "other.example.com"

#: A delivery with a signature no secret produced.
WRONG_SIGNATURE = {"X-Hub-Signature-256": "sha256=" + "0" * 64, "Content-Type": "application/json"}


@pytest.fixture
def forge(tmp_path: Path, store: NoustStore) -> TestClient:
    """
    A forge's delivery client against a panel with a small webhook budget.

    Every delivery comes from the same address, the way a forge's shared
    egress does: the deliveries of every customer of that forge, the
    attacker's included, arrive from it.

    Returns:
        The client.
    """
    app = build_app(
        SecurityConfig(
            state_dir=tmp_path / "state",
            rate_limit_requests=5000,
            max_failed_attempts=3,
            lockout_duration=60,
            webhook_max_failures=3,
            webhook_lockout_duration=60,
        )
    )
    return TestClient(app, client=("testclient", 50000))


def test_past_the_limit_only_wrong_signatures_are_refused(
    forge: TestClient, store: NoustStore, secret: str, queued: list[dict[str, Any]]
) -> None:
    """
    The lockout is of what does not verify: the application's own deliveries keep arriving.

    The address is public, so whoever knows it can present as many wrong signatures as they like.
    They are counted against that application, not against the forge's address or another one's.
    """
    store.create_app(
        App(
            domain=OTHER_DOMAIN,
            app_type="nodejs",
            source="https://github.com/you/other",
            branch="main",
            port=3001,
            app_path="/var/www/apps/other-example-com",
        )
    )
    other_secret = mint_webhook_secret(OTHER_DOMAIN)

    statuses = [
        forge.post(
            f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=WRONG_SIGNATURE
        ).status_code
        for _ in range(3)
    ]
    assert statuses == [401, 401, 401]

    locked = forge.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=WRONG_SIGNATURE)
    assert locked.status_code == 429, locked.text
    assert locked.json()["error"] == "locked_out"
    assert "Retry-After" in locked.headers
    assert queued == []

    genuine = forge.post(
        f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
    )
    assert genuine.status_code == 202, genuine.text
    # And taking it does not open the door to the others again.
    again = forge.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=WRONG_SIGNATURE)
    assert again.status_code == 429

    other = forge.post(
        f"/hooks/deploy/{OTHER_DOMAIN}",
        content=PUSH_MAIN,
        headers=github_headers(other_secret, PUSH_MAIN),
    )
    assert other.status_code == 202, other.text
    assert len(queued) == 2


def test_bad_signatures_do_not_lock_out_the_forge_s_address(forge: TestClient, secret: str) -> None:
    """The address stays usable for everything else: it is shared, not the attacker's."""
    for _ in range(5):
        forge.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=WRONG_SIGNATURE)

    token = get_token_manager().generate_master_token()
    assert forge.post("/api/auth/login", json={"token": token}).status_code == 200


def test_bad_signatures_are_audited_per_domain(
    forge: TestClient, secret: str, tmp_path: Path
) -> None:
    """Every refusal, and the lockout it leads to, names the application."""
    for _ in range(4):
        forge.post(f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=WRONG_SIGNATURE)

    lines = (tmp_path / "state" / "web-audit.log").read_text().splitlines()
    entries = [json.loads(line) for line in lines if line.strip()]
    hooks = [e for e in entries if e["action"] == "hooks.deploy"]
    assert [e["result"] for e in hooks] == ["denied", "denied", "denied", "locked"]
    assert all(e["resource"] == f"/hooks/deploy/{DOMAIN}" for e in hooks)
    assert secret not in "\n".join(lines)


def test_the_ip_whitelist_applies_to_the_hook_surface(tmp_path: Path, store: NoustStore) -> None:
    """An address outside the whitelist never reaches the signature check."""
    app = build_app(SecurityConfig(state_dir=tmp_path / "state", ip_whitelist=["10.0.0.5"]))
    client = TestClient(app, client=("testclient", 50000))

    response = client.post(f"/hooks/deploy/{DOMAIN}", content=b"{}")

    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Secret management: authenticated, admin, shown once
# ---------------------------------------------------------------------------


def test_minting_a_secret_requires_a_session(
    client: TestClient, seeded: App, store: NoustStore
) -> None:
    """Anonymous clients cannot mint or destroy webhook secrets."""
    assert client.post(f"/api/apps/{DOMAIN}/webhook-secret").status_code == 401
    assert client.delete(f"/api/apps/{DOMAIN}/webhook-secret").status_code == 401


def test_minting_or_discarding_a_secret_requires_sudo_mode(
    app: FastAPI, store: NoustStore, seeded: App
) -> None:
    """The secret is shown in clear and, since 2.2, can open previews: confirm it's you."""
    signed_in = TestClient(app, client=("testclient", 50000), follow_redirects=False)
    response = signed_in.post(
        "/api/auth/login", json={"token": get_token_manager().generate_master_token()}
    )
    signed_in.headers[CSRF_HEADER_NAME] = response.json()["csrf_token"]

    for method in ("post", "delete"):
        refused = getattr(signed_in, method)(f"/api/apps/{DOMAIN}/webhook-secret")
        assert refused.status_code == 403
        assert refused.json()["error"] == "elevation_required"
    assert store.get_webhook_secret(DOMAIN) is None


def test_mint_and_delete_roundtrip(
    admin: TestClient,
    client: TestClient,
    store: NoustStore,
    seeded: App,
    queued: list[dict[str, Any]],
) -> None:
    """The minted secret verifies real deliveries until it is deleted."""
    minted = admin.post(f"/api/apps/{DOMAIN}/webhook-secret")
    assert minted.status_code == 200, minted.text
    body = minted.json()
    assert body["hook_url"].endswith(f"/hooks/deploy/{DOMAIN}")
    secret = body["secret"]
    assert store.get_webhook_secret(DOMAIN) == secret

    delivery = client.post(
        f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
    )
    assert delivery.status_code == 202

    disabled = admin.delete(f"/api/apps/{DOMAIN}/webhook-secret")
    assert disabled.status_code == 200
    assert store.get_webhook_secret(DOMAIN) is None

    after = client.post(
        f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
    )
    assert after.status_code == 404


def test_minting_again_replaces_the_secret(
    admin: TestClient, store: NoustStore, seeded: App
) -> None:
    """Regeneration invalidates the old secret in the same motion."""
    first = admin.post(f"/api/apps/{DOMAIN}/webhook-secret").json()["secret"]
    second = admin.post(f"/api/apps/{DOMAIN}/webhook-secret").json()["secret"]

    assert first != second
    assert store.get_webhook_secret(DOMAIN) == second


def test_minting_for_an_unknown_domain_is_404(admin: TestClient, store: NoustStore) -> None:
    """The authenticated surface may say so plainly."""
    assert admin.post("/api/apps/nothing.example.com/webhook-secret").status_code == 404
    assert admin.delete("/api/apps/nothing.example.com/webhook-secret").status_code == 404


# ---------------------------------------------------------------------------
# The secret never leaks
# ---------------------------------------------------------------------------


def test_the_secret_never_appears_in_audit_or_hook_responses(
    tmp_path: Path,
    admin: TestClient,
    client: TestClient,
    store: NoustStore,
    seeded: App,
    queued: list[dict[str, Any]],
) -> None:
    """Every delivery is audited; no record or hook response carries the secret."""
    secret = admin.post(f"/api/apps/{DOMAIN}/webhook-secret").json()["secret"]

    accepted = client.post(
        f"/hooks/deploy/{DOMAIN}", content=PUSH_MAIN, headers=github_headers(secret, PUSH_MAIN)
    )
    bad_signature = github_signature("not-the-secret", PUSH_MAIN)
    refused = client.post(
        f"/hooks/deploy/{DOMAIN}",
        content=PUSH_MAIN,
        headers={"X-Hub-Signature-256": bad_signature},
    )
    audit = read_audit(tmp_path)

    assert secret not in accepted.text
    assert secret not in refused.text
    assert secret not in audit
    assert bad_signature.removeprefix("sha256=") not in audit
    # Every outcome leaves a trace: the mint, the accepted delivery, the refusal.
    assert any(entry["action"] == "hooks.secret.mint" for entry in audit_entries(tmp_path))
    assert {"accepted", "denied"} <= hook_outcomes(tmp_path)


def test_ignored_deliveries_are_audited_too(
    tmp_path: Path, client: TestClient, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A branch mismatch is an outcome, and outcomes are recorded."""
    body = json.dumps({"ref": "refs/heads/develop"}).encode()
    client.post(f"/hooks/deploy/{DOMAIN}", content=body, headers=github_headers(secret, body))

    assert "ignored" in hook_outcomes(tmp_path)


# ---------------------------------------------------------------------------
# The job records webhook provenance
# ---------------------------------------------------------------------------


def test_webhook_update_job_updates_with_webhook_trigger(
    store: NoustStore, seeded: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    A push runs the shared update, recorded as a robot's doing.

    It used to re-run the whole deploy pipeline, whose fetch deletes the
    application directory: the .env and every uploaded file went with it.
    """
    from noust.deployers import lifecycle

    calls: list[dict[str, Any]] = []

    def fake_update(domain: str, **kwargs: Any) -> lifecycle.AppUpdate:
        calls.append({"domain": domain, **kwargs})
        return lifecycle.AppUpdate(
            domain=domain,
            app_type="nextjs",
            package_manager="npm",
            prisma_updated=False,
            is_static=False,
            restarted=("example-com",),
            active=True,
        )

    monkeypatch.setattr(lifecycle, "update_app", fake_update)

    job = Job(id="j1", type=JobType.UPDATE, name="update", description="update")
    result = webhook_update_job(DOMAIN, job_context=JobContext(job, lambda _job: None))

    assert result["status"] == "updated"
    assert result["trigger"] == "webhook"
    assert [call["domain"] for call in calls] == [DOMAIN]
    assert calls[0]["trigger"] == "webhook"


def test_the_hook_url_given_out_is_the_public_one_when_exposed(
    admin: TestClient, seeded: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A code host cannot deliver to the tunnel's localhost the console was opened at."""
    monkeypatch.setattr(
        "noust.integrations.hooks_site.public_hooks_url", lambda: "https://hooks.example.net/hooks"
    )

    minted = admin.post(f"/api/apps/{DOMAIN}/webhook-secret")

    assert minted.json()["hook_url"] == f"https://hooks.example.net/hooks/deploy/{DOMAIN}"


# ---------------------------------------------------------------------------
# The branch filter names the branch the update will build
# ---------------------------------------------------------------------------


def _push(client: TestClient, secret: str, branch: str) -> Any:
    body = json.dumps({"ref": f"refs/heads/{branch}"}).encode()
    return client.post(
        f"/hooks/deploy/{DOMAIN}", content=body, headers=github_headers(secret, body)
    )


def test_a_release_app_filters_on_its_pinned_branch(
    client: TestClient, store: NoustStore, secret: str, queued: list[dict[str, Any]]
) -> None:
    """A pin is what the update builds, so it is what a push must name."""
    app = store.get_app(DOMAIN)
    app.layout = "releases"
    store.update_app(app)
    store.set_branch_pin(DOMAIN, "hotfix")

    ignored = _push(client, secret, "main")
    accepted = _push(client, secret, "hotfix")

    assert ignored.json() == {"status": "ignored", "reason": "branch"}
    assert accepted.status_code == 202
    assert len(queued) == 1


def test_an_inplace_app_filters_on_the_branch_its_checkout_follows(
    tmp_path: Path,
    client: TestClient,
    store: NoustStore,
    secret: str,
    queued: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In place the update pulls the checkout's branch, and records it."""
    from noust.deployers import lifecycle

    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    app = store.get_app(DOMAIN)
    app.app_path = str(checkout)
    store.update_app(app)
    monkeypatch.setattr(
        lifecycle.SourceManager,
        "get_repo_info",
        lambda self, path: {"branch": "develop", "detached": False, "commit": "c0"},
    )

    ignored = _push(client, secret, "main")
    accepted = _push(client, secret, "develop")

    assert ignored.json() == {"status": "ignored", "reason": "branch"}
    assert accepted.status_code == 202
    assert len(queued) == 1
