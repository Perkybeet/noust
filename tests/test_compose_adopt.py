# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Adopting a Docker Compose stack that already runs (spec 3.2 section 1.4).

The case these tests model is Proggest: a clone in ``/opt/proggest`` brought
up by its own ``deploy.sh`` with ``docker-compose.prod.yml`` under the project
``proggest`` (fixed container names, volumes ``proggest_pgdata`` and
``proggest_redisdata``), served by a site file the operator wrote and called
``proggest``. Adopting it must not touch any of that: nothing cloned, nothing
cleaned, no container recreated, the site left byte for byte; what Noust adds
is a store row, a unit that is enabled but not started, and a first history
row.

The directory here is called ``proggest-src`` on purpose: the project Compose
would derive from it is ``proggest-src``, so a test that finds ``proggest``
proves it was read from the containers' labels.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from noust.core.exceptions import DeploymentError
from noust.core.store import App, NoustStore
from noust.deployers.helpers import compose_model
from noust.deployers.helpers.target import claim_deploy_target
from noust.managers.nginx_manager import NginxManager
from tests.support.compose_adopt import (  # noqa: F401
    COMMIT,
    DOMAIN,
    FIXTURES,
    OPERATOR_SITE,
    PROJECT,
    RECREATES,
    REMOTE,
    UNIT,
    Docker,
    adopt,
    adopt_client,
    docker,
    root,
    shown_digest,
    store,
    units,
    web,
)

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811


def tree(path: Path) -> dict[str, bytes]:
    """Every file under a directory, with its content."""
    return {
        str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()
    }


# -- The directory ----------------------------------------------------------------


def test_an_adoption_claims_a_directory_with_files_and_never_owns_it(tmp_path: Path) -> None:
    (tmp_path / "data").write_text("kept")

    target = claim_deploy_target(tmp_path, domain=DOMAIN, existing=None, replace=False, adopt=True)

    assert target.existed and target.had_files and not target.created_here


def test_without_adopting_the_same_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "data").write_text("kept")

    with pytest.raises(DeploymentError, match="already exists and is not empty"):
        claim_deploy_target(tmp_path, domain=DOMAIN, existing=None, replace=False)


# -- The plan: project, proof, site -----------------------------------------------


def test_the_project_is_read_from_the_labels_of_the_running_containers(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert plan.project == PROJECT
    assert plan.project_from == "containers"
    assert plan.compose_file == "docker-compose.prod.yml"
    assert set(plan.containers) == {
        "proggest-postgres",
        "proggest-redis",
        "proggest-backend",
        "proggest-frontend",
    }
    dry_run = next(call for call in docker.calls if "--dry-run" in call)
    assert dry_run == (
        "docker",
        "compose",
        "-p",
        PROJECT,
        "-f",
        str(root / "docker-compose.prod.yml"),
        "up",
        "-d",
        "--remove-orphans",
        "--dry-run",
        "--no-build",
    )
    assert docker.mutating() == []


def test_containers_of_another_compose_file_do_not_name_the_project(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    docker.containers = [
        ("a" * 64, "other-web", "running", "other", "/srv/other/compose.yml", "/srv/other")
    ]
    # Nothing runs from the file, so nothing proves its Docker socket mount is
    # the stack's: that is the guard's to refuse, not this test's subject.
    compose = root / "docker-compose.prod.yml"
    compose.write_text(
        compose.read_text().replace("      - /var/run/docker.sock:/var/run/docker.sock:ro\n", "")
    )

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    # Nothing runs from this file: the name Compose itself would give it.
    assert plan.project == "proggest-src"
    assert plan.project_from == "compose"


def _coolify_stack(tmp_path: Path, docker: Docker, *, git: bool = True) -> Path:
    """
    A stack the way Coolify leaves it: its files under /data/coolify/applications/<uuid>, and
    containers whose labels name the helper's mount of that directory, /artifacts/<id>, which does
    not exist on the host. The project is the uuid, the directory's name.
    """
    uuid = "uuwy0zylbu2ihnctn9tr20ej"
    stack = tmp_path / "data" / "coolify" / "applications" / uuid
    stack.mkdir(parents=True)
    shutil.copy(FIXTURES / "proggest.docker-compose.prod.yml", stack / "docker-compose.yaml")
    if git:
        (stack / ".git").mkdir()
    mounted = "/artifacts/umriwhtiafofjikhnx84qr8h"
    docker.containers = [
        (f"{n:064x}", name, "running", uuid, f"{mounted}/docker-compose.yaml", mounted)
        for n, name in enumerate(
            ("proggest-postgres", "proggest-redis", "proggest-backend", "proggest-frontend"),
            start=1,
        )
    ]
    return stack


def test_containers_made_through_a_mounted_copy_of_the_directory_are_the_stacks(
    tmp_path: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # Coolify runs `docker compose` in a helper container with the stack's directory mounted at
    # /artifacts/<id>, so the labels name a path that is not on the host and nothing matched:
    # the plan said "Nothing made from docker-compose.yaml has run" and rehearsed creating
    # everything, for a stack that had been running for days. The project is the directory's
    # name and the file's name is the same: that is the stack. Found against a real Coolify.
    from noust.deployers.compose_adopt import plan_adoption

    stack = _coolify_stack(tmp_path, docker)

    plan = plan_adoption(DOMAIN, stack, web=web, accept_host_access=True)

    assert plan.project == "uuwy0zylbu2ihnctn9tr20ej"
    assert plan.project_from == "containers"
    assert plan.running and len(plan.containers) == 4
    assert not any("has run" in warning for warning in plan.warnings)


def test_a_mounted_copy_of_another_directory_is_not_the_stacks(
    tmp_path: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import find_stack_project

    stack = _coolify_stack(tmp_path, docker)
    docker.containers = [(c[0], c[1], c[2], "somebody-else", c[4], c[5]) for c in docker.containers]

    assert find_stack_project(stack / "docker-compose.yaml", runner=docker) == (None, ())


def test_a_mounted_file_with_another_name_is_not_the_stacks(
    tmp_path: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import find_stack_project

    stack = _coolify_stack(tmp_path, docker)
    docker.containers = [
        (c[0], c[1], c[2], c[3], "/artifacts/x/compose.override.yml", c[5])
        for c in docker.containers
    ]

    assert find_stack_project(stack / "docker-compose.yaml", runner=docker) == (None, ())


def test_two_running_projects_from_one_file_are_refused(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    compose = str(root / "docker-compose.prod.yml")
    docker.containers.append(("b" * 64, "copy-web", "running", "copy", compose, str(root)))

    with pytest.raises(DeploymentError, match="more than one Compose project") as raised:
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True)
    assert "copy" in raised.value.details and PROJECT in raised.value.details


def test_an_up_that_would_recreate_something_is_refused_with_its_output(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.compose_adopt import AdoptionRefusedError

    docker.dry_run = RECREATES
    before = tree(root)

    with pytest.raises(AdoptionRefusedError) as raised:
        adopt(root, web)

    assert "proggest-backend" in raised.value.output
    assert "Recreated" in raised.value.output
    assert "--accept-recreate" in raised.value.details
    assert raised.value.changes == ("Container proggest-backend   Recreated",)
    # Refused before anything was written.
    assert store.get_app(DOMAIN) is None
    assert list(units.iterdir()) == []
    assert tree(root) == before
    assert docker.mutating() == []


def test_an_up_that_would_recreate_what_another_compose_started_says_which_compose(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.compose_adopt import AdoptionRefusedError

    # Seen on a real central (Docker 24.0.2): a stack the machine's own Compose (2.19.1) started was refused, and the
    # sentence blamed the project, the file, a profile or the environment. What differed was the Compose: another
    # version reads the same stack to another configuration hash, and sees every container as changed.
    docker.dry_run = RECREATES
    docker.containers = [(*row, "2.19.1") for row in docker.containers]
    docker.script(["docker", "compose", "version"], stdout="Docker Compose version v2.40.3\n")

    with pytest.raises(AdoptionRefusedError) as raised:
        adopt(root, web)

    assert "2.19.1" in raised.value.details and "2.40.3" in raised.value.details
    assert "--accept-recreate" in raised.value.details
    assert docker.mutating() == []


def test_the_same_compose_is_not_blamed_when_something_really_changed(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.compose_adopt import AdoptionRefusedError

    docker.dry_run = RECREATES
    docker.containers = [(*row, "2.40.3") for row in docker.containers]
    docker.script(["docker", "compose", "version"], stdout="Docker Compose version v2.40.3\n")

    with pytest.raises(AdoptionRefusedError) as raised:
        adopt(root, web)

    assert "2.19" not in raised.value.details
    assert "another project, file, profile or environment" in raised.value.details


def test_accepting_the_recreate_adopts_and_says_so(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.helpers.sandbox import set_compose_exception

    docker.dry_run = RECREATES
    # A recreated backend is not proven to run with the Docker socket it
    # mounts: accepting the recreate takes the operator's recorded reason.
    set_compose_exception(DOMAIN, allowed=True, actor="alice", reason="deploy.sh", store=store)

    result = adopt(root, web, accept_recreate=True)

    assert store.get_app(DOMAIN) is not None
    assert any("proggest-backend" in warning for warning in result.plan.warnings)


def test_a_dry_run_that_fails_is_refused_with_its_output(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.compose_adopt import AdoptionRefusedError

    docker.dry_run = "unknown flag: --dry-run\n"
    docker.dry_run_exit = 1

    with pytest.raises(AdoptionRefusedError) as raised:
        adopt(root, web)

    assert "unknown flag: --dry-run" in raised.value.output
    assert "2.20" in raised.value.details
    assert store.get_app(DOMAIN) is None


def test_the_site_serving_the_domain_is_found_by_the_names_it_serves(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert plan.site == "proggest"
    assert plan.site_name == "proggest"


def test_a_site_named_after_the_domain_records_no_site_name(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    (web.sites_enabled / "proggest").unlink()
    (web.sites_available / "proggest").rename(web.sites_available / DOMAIN)

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert plan.site == DOMAIN
    assert plan.site_name is None


def test_a_named_site_that_does_not_serve_the_domain_is_refused(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    with pytest.raises(DeploymentError, match=r"does not answer on proggest\.es"):
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True, site="default")


def test_two_sites_serving_the_domain_need_the_operator_to_choose(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    (web.sites_available / "proggest-old").write_text(OPERATOR_SITE)
    (web.sites_enabled / "proggest-old").symlink_to(web.sites_available / "proggest-old")

    with pytest.raises(DeploymentError, match="--site") as raised:
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True)
    assert "proggest-old" in raised.value.details

    assert (
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True, site="proggest").site_name
        == "proggest"
    )


def test_no_site_is_a_warning_not_a_refusal(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    (web.sites_enabled / "proggest").unlink()
    (web.sites_available / "proggest").unlink()

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert plan.site is None
    assert any("No site" in warning for warning in plan.warnings)


def test_no_site_is_said_as_a_sentence_with_its_code(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    (web.sites_enabled / "proggest").unlink()
    (web.sites_available / "proggest").unlink()

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    said = _sentences(plan)["compose_adopt.no_site"]
    assert said.params == {"domain": DOMAIN}
    assert "No site in sites-available answers on" in said.text


def test_a_site_that_is_not_enabled_is_said_as_a_sentence_with_its_code(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    (web.sites_enabled / "proggest").unlink()

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    said = _sentences(plan)["compose_adopt.site_not_enabled"]
    assert said.params == {"site": "proggest"}
    assert said.text == "The site proggest is not enabled."


def test_a_checkout_with_changes_is_said_as_a_sentence_with_its_code(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from noust.deployers.compose_adopt import plan_adoption

    lookup = docker._lookup

    def dirty(argv: Any, user: str | None = None, env: Any = None) -> Any:
        result = lookup(argv, user, env)
        if result.argv[-2:] == ("status", "--porcelain"):
            return replace(result, stdout=" M docker-compose.prod.yml\n")
        return result

    monkeypatch.setattr(docker, "_lookup", dirty)

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    said = _sentences(plan)["compose_adopt.dirty_checkout"]
    assert "the next update resets them to the branch" in said.text
    assert said.params == {}


def test_a_clean_checkout_says_nothing_of_changes(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert "compose_adopt.dirty_checkout" not in _sentences(plan)


def test_what_a_plan_warns_of_is_a_sentence_of_the_catalog_and_the_uncoded_ones_only_go_down() -> (
    None
):
    # The console says a warning in its own language from its code, so a line typed in English into
    # `warnings.add` is a Spanish console with an English paragraph in it. What is left is what wraps
    # what Docker's rehearsal printed (the lines it would change and the ones it would start): they
    # are two, and the figure only goes down.
    import ast

    import noust.deployers.compose_adopt as module

    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))

    def spelled(node: ast.expr) -> bool:
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str)
        if isinstance(node, ast.JoinedStr):
            return True
        if isinstance(node, ast.BinOp):
            return spelled(node.left) or spelled(node.right)
        return False

    uncoded = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add"
        and getattr(node.func.value, "id", None) == "warnings"
        and node.args
        and spelled(node.args[0])
    ]

    assert len(uncoded) <= 2, (
        f"a warning of an adoption plan is typed in English at lines {uncoded}"
    )


def test_what_a_restart_of_the_machine_would_leave_down_is_said_as_sentences() -> None:
    from noust.core.server_text import ServerText
    from noust.deployers.compose_adopt import LostOnRestart, _restart_warnings

    said = _restart_warnings(
        [LostOnRestart("web", "no", "policy"), LostOnRestart("db", "unless-stopped", "stopped")]
    )

    assert all(isinstance(item, ServerText) for item in said)
    assert [item.code for item in said] == [
        "compose_adopt.restart_policy",
        "compose_adopt.restart_stopped",
    ]
    assert "add restart: unless-stopped to the service" in said[0].text


def test_a_domain_already_deployed_is_refused(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    store.create_app(App(domain=DOMAIN, app_type="docker-compose", app_path=str(root)))

    with pytest.raises(DeploymentError, match="already deployed"):
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True)


def test_a_directory_with_no_repository_is_planned_with_no_source(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # Coolify, Portainer and a tarball unpacked by hand leave stacks that never were a checkout.
    # Refusing them meant the one thing adopting is for, keeping what runs, was impossible for
    # every server another panel had set up. Found against a real Coolify.
    from noust.deployers.compose_adopt import plan_adoption

    shutil.rmtree(root / ".git")

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True)

    assert plan.source == ""
    assert plan.branch is None
    assert plan.commit is None
    assert any("no repository" in warning for warning in plan.warnings)
    assert not any(call[:1] == ("git",) for call in docker.calls)


def _sentences(plan: Any) -> dict[str, Any]:
    """The warnings of a plan that carry a sentence of the catalog, by code."""
    return {sentence.code: sentence for sentence in plan.warnings_coded if sentence is not None}


def test_every_warning_is_followed_by_its_sentence_in_the_same_place(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # What a console says in its own language is read from `warnings_coded` at the place of the English
    # warning: a list that is shorter or shifted says one sentence in the place of another.
    from noust.deployers.compose_adopt import plan_adoption

    shutil.rmtree(root / ".git")

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True, accepted_by="alice")

    assert len(plan.warnings_coded) == len(plan.warnings) >= 2
    for words, sentence in zip(plan.warnings, plan.warnings_coded, strict=True):
        if sentence is not None:
            assert sentence.text == words
    # One that already was a sentence when it was written keeps its code.
    assert "compose_guard.adopted_host_access" in _sentences(plan)
    shown = plan.to_dict()["warnings_coded"]
    assert [None if item is None else item["code"] for item in shown] == [
        None if sentence is None else sentence.code for sentence in plan.warnings_coded
    ]


def test_a_directory_with_no_repository_says_what_changes_now_what_the_first_update_does_and_what_is_accepted(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # The two lines the person read before accepting were English, one said that an update "recreates
    # the containers" right under the sentence that says no container is recreated, and neither said
    # what accepting meant. Now nothing changes, then the first update, then what to do to follow a
    # repository; and it stands on its own in any screen, with no "below".
    from noust.deployers.compose_adopt import plan_adoption

    shutil.rmtree(root / ".git")

    plan = plan_adoption(DOMAIN, root, web=web, accept_host_access=True, accepted_by="alice")

    sentence = _sentences(plan)["compose_adopt.no_repository"]
    assert dict(sentence.params) == {"path": str(root)}
    text = sentence.text
    assert "no repository" in text
    assert "nothing that runs" in text  # now
    assert "first update" in text and "whose image" in text  # later, and only what changed
    assert "clone" in text and "source" in text  # how to follow a repository instead
    assert "below" not in text and "rehearsal" not in text and "--source" not in text


def test_a_stack_nothing_ran_from_says_so_without_pointing_at_a_rehearsal(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # "...and the rehearsal below creates everything": a dialog of the Docker zone has no rehearsal
    # below it, and the sentence said it anyway. What the person needs is that there is nothing
    # running to keep, that adopting starts nothing, and what the first start does.
    from noust.deployers.compose_adopt import plan_adoption

    docker.containers = [
        ("a" * 64, "other-web", "running", "other", "/srv/other/compose.yml", "/srv/other")
    ]
    compose = root / "docker-compose.prod.yml"
    compose.write_text(
        compose.read_text().replace("      - /var/run/docker.sock:/var/run/docker.sock:ro\n", "")
    )

    plan = plan_adoption(DOMAIN, root, web=web)

    sentence = _sentences(plan)["compose_adopt.nothing_ran"]
    assert dict(sentence.params) == {"file": "docker-compose.prod.yml", "project": "proggest-src"}
    text = sentence.text
    assert "has run" in text and "starts nothing" in text and "first start" in text
    assert "below" not in text and "rehearsal" not in text


def test_a_stack_that_names_its_own_project_is_not_given_one_in_the_sentence(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    docker.containers = []
    compose = root / "docker-compose.prod.yml"
    compose.write_text(
        "name: custom\n"
        + compose.read_text().replace("      - /var/run/docker.sock:/var/run/docker.sock:ro\n", "")
    )

    plan = plan_adoption(DOMAIN, root, web=web)

    assert plan.project is None
    sentence = _sentences(plan)["compose_adopt.nothing_ran_named"]
    assert dict(sentence.params) == {"file": "docker-compose.prod.yml"}
    assert "below" not in sentence.text and "rehearsal" not in sentence.text


def test_a_source_for_a_directory_with_no_repository_is_refused(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    # Naming a source says the operator expects updates to fetch it; that needs a checkout to
    # reset, and Noust does not turn a directory it did not make into one.
    from noust.deployers.compose_adopt import plan_adoption

    shutil.rmtree(root / ".git")

    with pytest.raises(DeploymentError, match="not a git checkout"):
        plan_adoption(DOMAIN, root, web=web, accept_host_access=True, source=REMOTE)


def test_a_stack_with_no_repository_is_adopted_and_nothing_changes(
    tmp_path: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    stack = _coolify_stack(tmp_path, docker, git=False)
    tree_before = tree(stack)

    result = adopt(stack, web)

    app = store.get_app(DOMAIN)
    assert app is not None
    assert app.layout == "inplace"
    assert app.source == ""
    assert app.compose_project == "uuwy0zylbu2ihnctn9tr20ej"
    assert result.plan.running and len(result.plan.containers) == 4
    row = store.list_deployments(DOMAIN)[0]
    assert row.status == "success"
    assert row.git_commit is None
    assert tree(stack) == tree_before
    assert docker.mutating() == []


def test_a_relative_or_missing_path_is_refused(
    tmp_path: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    with pytest.raises(DeploymentError, match="absolute"):
        plan_adoption(DOMAIN, Path("opt/proggest"), web=web)
    with pytest.raises(DeploymentError, match="does not exist"):
        plan_adoption(DOMAIN, tmp_path / "missing", web=web, accept_host_access=True)


def test_a_compose_file_outside_the_directory_is_refused(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore
) -> None:
    from noust.deployers.compose_adopt import plan_adoption

    with pytest.raises(DeploymentError, match="not a path inside the application"):
        plan_adoption(
            DOMAIN, root, web=web, accept_host_access=True, compose_file="../other/compose.yml"
        )


# -- Adopting ---------------------------------------------------------------------


def test_adopting_registers_the_stack_in_place_with_its_project_and_site(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    site_before = (web.sites_available / "proggest").read_bytes()
    tree_before = tree(root)

    adopt(root, web)

    app = store.get_app(DOMAIN)
    assert app is not None
    assert app.app_type == "docker-compose"
    assert app.layout == "inplace"
    assert app.app_path == str(root)
    assert app.compose_project == PROJECT
    assert app.site_name == "proggest"
    assert app.source == REMOTE
    assert app.branch == "main"
    # The web root of Proggest's compose file (C1): the frontend, not the API.
    assert app.port == 3001
    # The domain resolves to the operator's file, which is left as it was.
    assert web.config_path(DOMAIN) == web.sites_available / "proggest"
    assert (web.sites_available / "proggest").read_bytes() == site_before
    assert not (web.sites_available / DOMAIN).exists()
    # Nothing cloned, cleaned, pulled, recreated or started.
    assert tree(root) == tree_before
    assert docker.mutating() == []


def test_the_unit_is_created_with_the_project_and_enabled_but_not_started(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    adopt(root, web)

    unit = (units / f"{UNIT}.service").read_text()
    # Its start reads the model the gate judges and writes, never the files of the tree.
    up = compose_model.unit_command("proggest", "up", "-d")
    assert "ExecStartPre=/bin/sh -c '[ ! -x " in unit
    assert f"ExecStart={up} --remove-orphans" in unit
    assert f"ExecReload={up} --remove-orphans --build" in unit
    assert (
        "ExecStop=/usr/bin/env -u COMPOSE_FILE /usr/bin/docker compose -p proggest --env-file /dev/null down"
        in unit
    )
    assert 'Environment="COMPOSE_FILE=docker-compose.prod.yml"' in unit
    assert f"WorkingDirectory=-{root}" in unit
    assert ("systemctl", "enable", f"{UNIT}.service") in docker.calls
    assert not any(call[:2] == ("systemctl", "start") for call in docker.calls)
    service = store.get_service(UNIT)
    app = store.get_app(DOMAIN)
    assert service is not None and app is not None and service.app_id == app.id


def test_the_history_starts_with_an_adopted_deployment_at_the_current_commit(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    result = adopt(root, web)

    rows = store.list_deployments(DOMAIN)
    assert len(rows) == 1
    row = rows[0]
    assert row.id == result.deployment_id
    assert row.status == "success"
    assert row.git_commit == COMMIT
    assert row.git_branch == "main"
    assert "Adopted" in Path(row.log_path).read_text()


def test_adopting_is_audited(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.core import audit

    adopt(root, web)

    events = audit.get_log().read(action="apps.adopt", limit=10)
    assert len(events) == 1
    assert events[0]["resource"] == f"app:{DOMAIN}"
    assert events[0]["details"]["project"] == PROJECT
    assert events[0]["details"]["site"] == "proggest"


def test_a_unit_that_cannot_be_created_leaves_nothing_registered(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    (units / f"{UNIT}.service").write_text("[Service]\nExecStart=/bin/true\n")

    with pytest.raises(DeploymentError, match="already"):
        adopt(root, web)

    assert store.get_app(DOMAIN) is None


def test_after_adopting_every_compose_command_addresses_the_project(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.deployers.docker_compose import stack_deployer

    adopt(root, web)
    app = store.get_app(DOMAIN)
    assert app is not None

    deployer = stack_deployer(app)
    deployer._discover_compose_file()

    assert deployer._compose("ps")[:6] == (
        ["docker", "compose", "-p", PROJECT, "-f", str(root / "docker-compose.prod.yml")]
    )


def test_the_monitor_finds_the_containers_by_the_recorded_project(
    root: Path, docker: Docker, store: NoustStore
) -> None:
    from noust.monitor.plan import PlanBuilder

    app = SimpleNamespace(domain=DOMAIN, app_path=str(root), compose_project=PROJECT)
    builder = PlanBuilder.__new__(PlanBuilder)
    builder.runner = docker

    found = builder._compose_containers(app)

    assert isinstance(found, list) and len(found) == 4
    first = next(call for call in docker.calls if call[:2] == ("docker", "ps"))
    assert f"label=com.docker.compose.project={PROJECT}" in first


def test_the_logs_command_addresses_the_recorded_project(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    from noust.cli.app import cli as root_cli

    adopt(root, web)

    result = CliRunner().invoke(root_cli, ["logs", DOMAIN, "--lines", "5"])

    assert result.exit_code == 0, result.output
    logs = next(call for call in docker.calls if "logs" in call and call[:1] == ("docker",))
    assert logs[:4] == ("docker", "compose", "-p", PROJECT)
    assert "--tail" in logs


# -- The unit template -------------------------------------------------------------


def test_the_unit_template_passes_no_project_unless_given() -> None:
    from jinja2 import Environment, PackageLoader

    jinja = Environment(  # noqa: S701 - unit files are not markup
        loader=PackageLoader("noust", "templates/systemd"), trim_blocks=True, lstrip_blocks=True
    )
    template = jinja.get_template("docker-compose.service.j2")
    base = {"name": UNIT, "description": "d", "working_directory": "/opt/p", "environment": {}}

    from noust.core.docker import by_name

    plain = template.render(**base)
    pinned = template.render(
        **base,
        compose_project=PROJECT,
        stop_command=by_name.unit_line(PROJECT),
        gate="/usr/bin/noust app compose gate proggest.es",
    )

    assert "ExecStart=/usr/bin/docker compose up -d --remove-orphans" in plain
    assert " -p " not in plain
    assert "WorkingDirectory=/opt/p" in plain and "WorkingDirectory=-/opt/p" in pinned
    # Starting the unit never pulls (owner item 66): images change only through a deploy.
    assert "pull" not in pinned
    for line in (
        "ExecStart=/usr/bin/docker compose -p proggest up -d --remove-orphans",
        "ExecStop=/usr/bin/env -u COMPOSE_FILE /usr/bin/docker compose -p proggest --env-file /dev/null down",
        "ExecReload=/usr/bin/docker compose -p proggest up -d --remove-orphans --build",
    ):
        assert line in pinned


# -- The CLI and the API -------------------------------------------------------------


def test_the_command_shows_the_plan_and_adopts_when_confirmed(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.cli.app import cli as root_cli
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)

    result = CliRunner().invoke(
        root_cli,
        ["app", "adopt", DOMAIN, "--path", str(root), "--accept-host-access"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert PROJECT in result.output and "proggest" in result.output
    assert store.get_app(DOMAIN) is not None


def test_the_command_adopts_nothing_when_not_confirmed(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.cli.app import cli as root_cli
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)

    result = CliRunner().invoke(
        root_cli,
        ["app", "adopt", DOMAIN, "--path", str(root), "--accept-host-access"],
        input="n\n",
    )

    assert result.exit_code != 0
    assert store.get_app(DOMAIN) is None


def test_the_command_prints_json(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.cli.app import cli as root_cli
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)

    result = CliRunner().invoke(
        root_cli,
        ["app", "adopt", DOMAIN, "--path", str(root), "--accept-host-access", "--yes", "--json"],
    )

    assert result.exit_code == 0, result.output
    body = json.loads(result.output.strip().splitlines()[-1])
    assert body["adopted"] is True
    assert body["project"] == PROJECT
    assert body["site_name"] == "proggest"


def test_the_route_declares_apps_manage() -> None:
    from noust.web.permissions import Permission
    from noust.web.permissions.routes_app_adopt import ROUTES

    assert ROUTES == {("POST", "/api/apps/adopt"): Permission.APPS_MANAGE}


def test_the_api_needs_sudo_mode(
    root: Path, docker: Docker, web: NginxManager, store: NoustStore, units: Path
) -> None:
    response = adopt_client(elevated=False).post(
        "/api/apps/adopt", json={"domain": DOMAIN, "path": str(root)}
    )

    assert response.status_code == 403
    assert store.get_app(DOMAIN) is None


def test_the_api_previews_then_adopts(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)
    client = adopt_client(elevated=True)
    seen = shown_digest(client, root)

    preview = client.post(
        "/api/apps/adopt",
        json={
            "domain": DOMAIN,
            "path": str(root),
            "preview": True,
            "accept_host_access": True,
            "host_access_digest": seen,
        },
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["adopted"] is False
    assert preview.json()["project"] == PROJECT
    assert store.get_app(DOMAIN) is None

    done = client.post(
        "/api/apps/adopt",
        json={
            "domain": DOMAIN,
            "path": str(root),
            "accept_host_access": True,
            "host_access_digest": seen,
        },
    )
    assert done.status_code == 200, done.text
    assert done.json()["adopted"] is True
    assert done.json()["deployment_id"] is not None
    assert store.get_app(DOMAIN) is not None


def test_the_api_sends_each_warning_beside_its_sentence(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)
    shutil.rmtree(root / ".git")

    client = adopt_client(elevated=True)
    body = client.post(
        "/api/apps/adopt",
        json={
            "domain": DOMAIN,
            "path": str(root),
            "preview": True,
            "accept_host_access": True,
            "host_access_digest": shown_digest(client, root),
        },
    ).json()

    assert len(body["warnings_coded"]) == len(body["warnings"])
    said = [item for item in body["warnings_coded"] if item is not None]
    assert {"code": "compose_adopt.no_repository", "params": {"path": str(root)}} in said


def test_the_api_refuses_a_recreate_with_409_and_the_output(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.deployers import compose_adopt

    monkeypatch.setattr(compose_adopt, "_default_web", lambda: web)
    docker.dry_run = RECREATES

    response = adopt_client(elevated=True).post(
        "/api/apps/adopt", json={"domain": DOMAIN, "path": str(root)}
    )

    assert response.status_code == 409
    assert "Recreated" in response.json()["output"]
    assert "accept_recreate" in response.json()["hint"]


def test_an_update_of_the_adopted_stack_works_in_its_directory_unit_and_file(
    root: Path,
    docker: Docker,
    web: NginxManager,
    store: NoustStore,
    units: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from noust.deployers import lifecycle
    from noust.deployers.docker_compose import DockerComposeDeployer

    adopt(root, web)
    seen: dict[str, Any] = {}

    class Stop(Exception):
        """Where the test stops the update: it has seen what the deployer was given."""

    def update(self: DockerComposeDeployer, on_step: Any = None) -> Any:
        seen.update(
            app_name=self.app_name,
            app_path=self.app_path,
            compose_file=self.compose_file,
            project=self._pinned_project(),
        )
        raise Stop

    monkeypatch.setattr(DockerComposeDeployer, "update", update)

    with pytest.raises(Stop):
        lifecycle.update_app(DOMAIN)

    assert seen == {
        "app_name": UNIT,
        "app_path": root,
        "compose_file": "docker-compose.prod.yml",
        "project": PROJECT,
    }
    # Brought up to date in place: reset, never cleaned nor cloned.
    git = [call for call in docker.calls if call[:1] == ("git",)]
    assert not any("clean" in call or "clone" in call for call in git)
