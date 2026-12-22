#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Write and check docs/SECURITY-MODEL.md, the public page of what Noust guarantees.

A security page that is only prose goes stale the day after the code changes.
This one is built from the code: the table of roles and permissions is read
from ``roles.py``, the headers from the middleware that sends them, the routes
from the application's own OpenAPI document, the sshd block from the function
that writes it. What cannot be read from the code, the guarantees themselves
and the failure each answers, is data in this file, and every test it names is
checked to exist. ``--check`` (CI runs it, and so does
``tests/test_security_model.py``) fails when the page is out of date; ``--write``
regenerates it.

The page has two kinds of text. Between ``<!-- generated:NAME -->`` and
``<!-- /generated:NAME -->`` it is generated and must not be edited; everything
else is written by hand in the template below the markers' first appearance.

Usage:
    scripts/security_model.py            Check that docs/SECURITY-MODEL.md is current.
    scripts/security_model.py --write    Regenerate it.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import importlib
import importlib.util
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "SECURITY-MODEL.md"

REPOSITORY = "https://github.com/Perkybeet/noust"
COOLIFY_ADVISORIES = "https://github.com/coollabsio/coolify/security/advisories"
DOKPLOY_ADVISORIES = "https://github.com/Dokploy/dokploy/security/advisories"


# ---------------------------------------------------------------------------
# The guarantees (data: the claim, the failure it answers, the proof)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Guarantee:
    """
    One thing Noust promises, and everything needed to check it.

    Attributes:
        number: Its position on the page.
        title: The promise, in a sentence.
        failure: The class of failure in other products it answers, with a
            source anyone can read.
        promise: What holds, stated so that it can be false.
        mechanism: How it is enforced, naming the code.
        evidence: Tests that fail when it stops holding, as ``path::name``
            (``path::Class::name`` for a method; a fixture or a script check
            is named the same way).
        limit: What it does not cover.
    """

    number: int
    title: str
    failure: str
    promise: str
    mechanism: str
    evidence: tuple[str, ...]
    limit: str


GUARANTEES: tuple[Guarantee, ...] = (
    Guarantee(
        1,
        "No process is started from a string of shell",
        f"Command injection is a class of advisory this kind of product has had: Coolify's "
        f"[GHSA-234r-xrrg-m8f3]({COOLIFY_ADVISORIES}/GHSA-234r-xrrg-m8f3) (CVE-2025-64419, "
        f"critical) and Dokploy's "
        f"[GHSA-w223-vw9m-4f9c]({DOKPLOY_ADVISORIES}/GHSA-w223-vw9m-4f9c) (CVE-2026-72901, "
        "critical, remote code execution) are two. In the Coolify 4.4.0 tree read on "
        "2026-10-13 a remote action is a shell string sent over SSH (`instant_remote_process` "
        "is called 281 times in `app/` and `bootstrap/`) and `escapeshellarg` appears 451 "
        "times in the same files.",
        "Every process Noust starts is an argument list. A string where a list is expected, an "
        "empty list and a NUL byte are refused before anything runs; a metacharacter is data. "
        "Every call has a timeout. Secrets reach a process through its environment or its "
        "standard input, never its command line.",
        "`src/noust/core/runner.py` is the only module that imports `subprocess` (or starts a "
        "process any other way); `--dry-run` is implemented in the same place. Text a person or "
        "a repository supplies is judged by the validators listed under *Where text reaches the "
        "machine* before it becomes an argument.",
        (
            "tests/test_architecture.py::TestExecutionSeam::test_nothing_else_imports_subprocess",
            "tests/test_architecture.py::TestExecutionSeam::test_nothing_spawns_a_process_through_asyncio",
            "tests/test_architecture.py::TestExecutionSeam::test_no_shell_execution_anywhere",
            "tests/test_runner.py::TestArgvOnly::test_rejects_a_string_command",
            "tests/test_runner.py::TestArgvOnly::test_rejects_nul_bytes",
            "tests/test_runner.py::TestArgvOnly::test_shell_metacharacters_are_literal_data",
            "tests/test_runner.py::TestSecrets::test_the_secret_never_appears_in_argv",
            "tests/test_adversarial_inputs.py::TestTheRunnerRefusesWhatCannotBeAnArgumentList",
            "tests/conftest.py::forbid_real_subprocess",
        ),
        "It removes a class; it is not immunity. A flaw in a validator, in a program Noust "
        "calls, or in how an argument is interpreted by that program (a value that starts with "
        "`-` is an option to `git`) is still possible, which is why each validator is attacked "
        "by `tests/test_adversarial_inputs.py` and why values that could be options are refused "
        "or placed after `--`.",
    ),
    Guarantee(
        2,
        "The code of a repository does not run as root without a decision on record",
        "A helper container that mounts the Docker socket makes the permission to deploy "
        "equal to root on the host. In the Coolify 4.4.0 tree read on 2026-10-13, the "
        "deployment job starts its helper with `-v /var/run/docker.sock:/var/run/docker.sock` "
        "(`app/Jobs/ApplicationDeploymentJob.php`), and the build commands are the "
        "repository's.",
        "Installing dependencies, building and running a deploy hook happen as `noust-build` "
        "(or the application's own account) in a transient systemd unit with a read-only "
        "system, no access to Noust's configuration or store, and no new privileges. Before the "
        "first sandboxed build a canary proves the sandbox holds, and the build stops, instead "
        "of running as root, when it does not (failing closed). Building as root is a "
        "per-application decision recorded with a name and a reason. A Compose stack is refused "
        "what gives the machine to a container (`privileged`, the Docker socket, a device, a "
        "capability such as `SYS_ADMIN`, the host's namespaces, confinement switched off, a path "
        "of the server outside the application however a link spells it) unless an exception is "
        "recorded; it is refused, with no exception that can allow it, Noust's state, another "
        "application's files and anything that belongs to another application. What a stack "
        "already had is warned about and never stopped: what it was accepted with (each "
        "activation that passed the guard writes down in the store what the stack was given of "
        "the server, which nothing in its tree can write) and what its containers were given "
        "(Noust asks Docker, never the container's environment), whether it comes from a "
        "variable, an `include`, an `extends` or is written as it is; `noust health` lists it. "
        "What starts a stack is held to the same: its unit runs a gate before `docker compose "
        "up`, and every path of Noust that starts or restarts a stack and the writer of its "
        "`.env` ask the same question first, so a variable or a file changed after the "
        "deployment cannot give a container what the deployment did not judge; what the gate "
        "cannot judge does not start. A stack that ran with `privileged`, a container "
        "runtime's socket, Noust's state or another application's files when 4.3 took it over "
        "keeps them, listed by `noust health`, and what an update adds of them is refused. "
        "The check "
        "knows every key of the Compose specification and refuses a key it does not know like "
        "what gives the machine, so a key a newer Compose adds is not let through unseen; it "
        "reads the files an `include` or an `extends` brings in, which Compose folds into the "
        "environment before the model has a path left to judge. Compose and image builds are "
        "started with a closed list of Noust's environment (what Docker and Compose read "
        "themselves), so a compose file cannot interpolate any other variable of Noust's "
        "process.",
        "`noust.core.runner.SandboxSpec` and `deployers/helpers/sandbox.py`; "
        "`deployers/helpers/compose_guard.py` for Compose; `docs/threat-model.md#builds`.",
        (
            "tests/test_build_sandbox.py::test_the_sandbox_failing_its_self_test_stops_the_build_instead_of_running_as_root",
            "tests/test_build_sandbox.py::test_building_as_root_needs_a_reason_where_the_server_asks_for_one",
            "tests/test_build_sandbox.py::test_another_applications_env_outside_the_apps_directory_is_inaccessible",
            "tests/test_runner_sandbox.py::TestSandboxArgv::test_every_level_one_property_is_there",
            "tests/test_sandbox_default.py::test_a_passing_trial_turns_the_sandbox_on_and_the_update_builds_in_it",
            "tests/test_sandbox_default.py::test_an_operators_decision_to_build_as_root_is_respected",
            "tests/test_compose_guard.py::TestInspect::test_privileged_is_refused",
            "tests/test_compose_guard.py::TestInspect::test_the_docker_socket_is_refused_in_either_syntax",
            "tests/test_compose_guard.py::TestInspect::test_noust_own_state_is_refused_named_or_contained",
            "tests/test_compose_guard.py::TestInspect::test_another_applications_files_are_refused",
            "tests/test_compose_guard_links.py::TestALinkThatLeavesTheApplication::test_says_where_the_link_leads",
            "tests/test_compose_guard_host.py::TestAnApplicationInProductionKeepsUpdating::test_a_stack_that_adds_it_is_refused",
            "tests/test_compose_guard_host.py::TestAnApplicationInProductionKeepsUpdating::test_a_stack_that_had_it_is_updated_with_a_warning",
            "tests/test_compose_guard_doors.py::TestADoorThatReachesNoustOrAnotherApplication::test_is_refused_and_no_exception_allows_it",
            "tests/test_compose_guard_identity.py::TestTheProject::test_the_project_of_another_application_cannot_be_taken",
            "tests/test_compose_guard_update.py::TestTheUpdate::test_the_same_line_is_refused_when_nothing_records_it",
            "tests/test_compose_gate_record.py::TestAStackWithNoRecordHasItsContainersAndNothingElse::test_an_update_has_no_sentence_of_the_commit_that_served",
            "tests/test_compose_gate_upgrade.py::TestAStackThatComposeCannotResolveIsTakenFromItsContainers::test_it_is_taken_with_what_its_containers_have",
            "tests/test_compose_guard_running.py::TestWhatOnlyResolvingShows::test_a_mount_made_of_a_variable_that_a_container_already_has_updates_with_a_warning",
            "tests/test_compose_guard_running.py::TestWhatOnlyResolvingShows::test_a_mount_brought_by_an_include_is_what_the_container_has",
            "tests/test_compose_guard_running.py::TestWhatOnlyResolvingShows::test_a_redeploy_does_not_take_what_the_env_says_now_for_what_the_stack_had",
            "tests/test_compose_guard_running.py::TestWhatAnUpdateAdds::test_what_no_container_has_is_refused",
            "tests/test_compose_guard_running.py::TestWhatIsNotInheritedByRunning::test_a_container_that_has_it_does_not_make_it_the_stacks_to_keep",
            "tests/test_compose_gate.py::TestWhatTheGateHoldsBack::test_a_variable_changed_to_lead_to_the_root_does_not_start",
            "tests/test_compose_gate_unit.py::TestTheUnit::test_the_gate_runs_before_up_at_every_start",
            "tests/test_compose_gate_unit.py::TestBeforeSystemd::test_a_refusal_never_reaches_systemctl",
            "tests/test_compose_gate_env.py::TestTheWriterJudgesFirst::test_a_variable_that_points_the_mount_at_the_root_is_not_written",
            "tests/test_compose_gate_record.py::TestAnUpdateInheritsTheRecord::test_a_forged_commit_is_not_read_when_there_is_a_record",
            "tests/test_compose_gate_upgrade.py::TestTheThreeStacksOfTheUpgrade::test_all_three_start_with_the_gate_afterwards",
            "tests/test_compose_gate_upgrade.py::TestTheOrderIsWhatKeepsAStackStarting::test_a_unit_without_a_record_never_has_the_gate",
            "tests/test_compose_acceptance.py::TestItDiesWithTheApplication::test_deleting_the_application_forgets_all_of_it",
            "tests/test_compose_guard_running.py::TestWhenDockerDoesNotAnswer::test_it_is_a_refusal_that_says_why_and_how_to_mend_it_and_never_a_pass",
            "tests/test_compose_guard_running.py::TestWhatHealthLists::test_a_stack_whose_file_says_nothing_and_whose_container_mounts_the_server_is_listed",
            "tests/test_compose_exception_who.py::TestNoTeamRole::test_the_permission_is_not_one_a_team_can_own",
            "tests/test_compose_environment.py::TestTheRealRunner::test_compose_is_started_without_what_is_noust_s",
            "tests/test_compose_environment.py::TestTheEnvironmentOfSuchACommand::test_only_what_docker_and_compose_read_goes_in",
            "tests/test_compose_guard_keys.py::TestAKeyThatIsNotInTheListIsRefused::test_an_unknown_key_is_refused_by_name",
            "tests/test_compose_guard_keys.py::TestTheListIsTheSpecification::test_a_key_of_compose_that_is_not_decided_about_fails_here",
            "tests/test_compose_guard_composition.py::TestWhatAnIncludedFileSays::test_the_env_file_of_another_application_in_an_included_file_is_refused_for_good",
            "tests/test_compose_guard_composition.py::TestWhatAnExtendedFileSays::test_the_env_file_of_another_application_in_an_extended_service_is_refused_for_good",
            "tests/test_monorepo_identity.py::TestANewMonorepo::test_it_is_given_an_account_of_its_own",
            "tests/test_repository_symlinks.py::test_the_seam_refuses_to_chmod_through_a_link",
        ),
        "Docker Compose builds run in the Docker daemon, outside any sandbox Noust controls, and "
        "applications deployed before 3.1 are tried in the sandbox on their next update, not "
        "at once. Applications run as the account of their unit, not inside a container: Noust "
        "is **not a multi-tenant isolation boundary** (see *What Noust does not guarantee*).",
    ),
    Guarantee(
        3,
        "A compromised central does not get a shell on the servers it manages",
        "A panel that holds the keys of its servers and does not check theirs is a shell on "
        "every server for whoever takes the panel or sits between it and a server. In the "
        "Coolify 4.4.0 tree read on 2026-10-13, the private keys of the servers it manages "
        "are written as plain files on its own host (`PrivateKey::storeInFileSystem`, "
        "`app/Models/PrivateKey.php:205`) and its SSH calls use "
        "`-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null` "
        "(`app/Helpers/SshMultiplexingHelper.php:426`).",
        "A central reaches a node through a tunnel, to its console port and nowhere else: the "
        "account is `noust-tunnel` (no home, no shell, no password), forced to run "
        "`/usr/bin/false`, with no terminal, no agent or X11 forwarding, no reverse or "
        "Unix-socket forwarding, and one permitted destination. The node, not the central, sets "
        "the ceiling (`read`, `deploy` or `admin`, and host access off by default) and enforces "
        "it whatever the central claims: `deploy` updates and goes back on what exists, and "
        "carrying a server's copies away (its `.env` files and databases) is `admin`'s. A "
        "central that is a hub deploys nothing on its machine's Docker until it is told to "
        "outside the console. Sudo mode and approvals are vouched for by the central "
        "and checked again by the node. A node's host key is pinned at enrolment and a change "
        "closes the tunnel.",
        "`fleet/authorize.py` (the sshd block and the key options printed below), "
        "`fleet/policy.py`, `fleet/tunnels.py`, `web/api/node_proxy.py`; `docs/CENTRAL.md`.",
        (
            "tests/test_fleet_guarantees.py::TestTheSshdBlock",
            "tests/test_fleet_guarantees.py::TestTheKeyLine",
            "tests/test_fleet_authorize.py::TestAuthorizedKeys::test_remote_forwarding_is_pinned_to_a_port_nothing_uses",
            "tests/test_fleet_authorize.py::TestTunnelAccount::test_a_missing_account_is_created_without_a_home_a_shell_or_a_password",
            "tests/test_fleet_access.py::TestAdmission::test_a_read_ceiling_withholds_writes_from_any_central",
            "tests/test_fleet_access.py::TestPermits::test_no_ceiling_reaches_the_node_s_own_accounts_security_or_audit",
            "tests/test_fleet_access.py::TestPermits::test_a_deploy_ceiling_does_not_carry_the_copies_away",
            "tests/test_central_consent.py::TestEveryRouteOfTheConsoleIsInIt",
            "tests/test_fleet_role_admission.py::test_the_nodes_ceiling_narrows_the_role",
            "tests/test_fleet_tunnels.py::TestTunnels::test_a_changed_host_key_is_refused_with_ssh_s_words",
            "tests/test_node_proxy.py::TestElevation::test_an_elevated_operation_needs_the_centrals_sudo_mode",
            "tests/test_fleet_token_scope.py::test_create_api_token_refuses_fleet_with_a_pointer",
        ),
        "The node's API runs as root: a remote code execution in it is a root shell on that "
        "node. The claim is that a compromised *central* gets no shell and no more than the "
        "node's own ceiling, not that nodes cannot be attacked. An external review of the "
        "tunnel has not been done (see *Independent review*).",
    ),
    Guarantee(
        4,
        "Every route declares its permission, and ownership is checked where the data is",
        "Authorization by convention fails in the route that forgets it. The advisory "
        f"[GHSA-725v-f5gh-22q9]({COOLIFY_ADVISORIES}/GHSA-725v-f5gh-22q9) (CVE-2026-57498, "
        "critical) against Coolify is a cross-team IDOR: Livewire components accepted a "
        "`server_id` without scoping it to the team while the API did.",
        "Every API route names the permission it needs in `web/permissions/routes_<area>.py`; "
        "one global dependency enforces it and publishes it as `x-noust-permission`; a route "
        "without one fails a test and is refused when the server runs. Every WebSocket does "
        "the same, at the handshake. What a team may see is decided in the data layer "
        "(`ScopedStore`), and a resource of another team answers 404 with the body of one that "
        "does not exist. A unit Noust did not create cannot be touched through the service "
        "manager, whatever the caller. No application is called on the server like another one, nor "
        "runs as its account: a new one that would be is refused before anything is written for it. "
        "Neither is a site, a process, a copy, a workspace or a backup timer given the unit or the "
        "files of another application. What a deleted application left under its name (a database's "
        "account, a stack's volumes) is opened again only by its own team or by who runs the server.",
        "`web/permissions/` (the maps, `enforce.py`, `scopes.py`), `core/teams/scoped_store.py`, "
        "`core/teams/leftovers.py`, `managers/app_names.py`, `ServiceManager`. The matrix of roles and permissions is generated below.",
        (
            "tests/test_permission_routes.py::TestTheMapsAreComplete::test_every_route_declares_a_permission",
            "tests/test_permission_routes.py::TestTheMapsAreComplete::test_every_other_route_authenticates",
            "tests/test_permission_routes.py::test_every_route_refuses_a_role_without_its_permission",
            "tests/test_permission_routes.py::TestWebSocketsDeclareAPermission::test_every_websocket_route_declares_a_permission",
            "tests/test_scope_architecture.py::TestEveryRouteIsHeldToTheScope::test_every_route_is_classified",
            "tests/test_scope_architecture.py::TestNoRouterReadsAScopedResourceFromTheStore::test_the_api_asks_the_scoped_store",
            "tests/test_scoped_store.py::TestApplications::test_a_member_lists_and_reads_its_teams_applications_only",
            "tests/test_same_name_on_server.py::test_an_application_called_like_another_is_refused_with_nothing_written",
            "tests/test_same_name_on_server.py::test_only_one_place_judges_the_name_of_a_new_application",
            "tests/test_same_name_on_server.py::test_an_account_another_application_runs_as_is_never_given_again",
            "tests/test_app_units_are_its_own.py::test_a_process_called_like_another_applications_is_refused",
            "tests/test_app_units_are_its_own.py::test_the_service_manager_does_not_write_or_remove_the_unit_of_another",
            "tests/test_names_of_sites.py::test_a_site_called_like_another_is_refused_before_anything_is_written",
            "tests/test_backup_timers_are_its_own.py::test_an_application_does_not_overwrite_the_timer_of_anothers_data",
            "tests/test_database_claims.py::test_the_account_a_deleted_application_left_is_not_another_team_s",
            "tests/test_compose_left_volumes.py::TestTheVolumesOfTheApplicationBefore::test_another_team_does_not_start_over_them",
            "tests/test_service_manager.py::test_update_config_refuses_a_foreign_unit",
            "tests/test_service_manager.py::test_follow_logs_refuses_a_foreign_unit",
            "tests/test_get_routes_read_only.py::test_no_get_route_is_named_for_an_action",
            "tests/test_web_auth.py::test_every_lockout_path_is_a_real_route",
        ),
        "The CLI is not held to roles: it is the emergency channel, requires root, and is "
        "audited with the operating-system identity that ran it. A team is a boundary of "
        "permissions and organisation, not of execution.",
    ),
    Guarantee(
        5,
        "Root-equivalent actions need a fresh proof, and sometimes a second person",
        "A confirmation that stays valid for hours is not a fresh proof. Coolify's password "
        "confirmation lasts three hours (`password_timeout` is 10800 in `config/auth.php:113`; "
        "4.4.0, read on 2026-10-13); Noust's sudo mode closes fifteen minutes after the last "
        "elevated action, and a window it opened never outlives its ceiling.",
        "Five roles with least privilege. Actions that are destructive or root-equivalent need "
        "sudo mode, a fresh proof of who is asking: a code from their authenticator (or a backup "
        "code), or a passkey, and the account's password as well where the policy asks for it "
        "(always where a framework asks for it), for every kind of identity (a single-sign-on user's "
        "provider never stands in for the second factor). "
        "Where approvals are on, a root-equivalent change waits for a second person, and the "
        "approver cannot be the requester. The master token is break-glass, not the normal way "
        "in, and is reduced to account recovery where a framework asks for it. An API token never opens "
        "sudo mode, so one made for an account is refused wherever it is asked; the one way "
        "round is explicit (`noust token create --elevated`, `allow_elevated` in the API), "
        "issued only by whoever governs accounts, listed as such, refused wherever the "
        "`restricted_tokens` control is on, and every action it takes there is audited as "
        "`auth.token.elevated` with the token's name.",
        "`web/api/deps.py` (`require_elevated`, `ensure_elevated`), `web/auth/tokens.py` "
        "(`create_api_token`), `core/accounts/approvals.py`, `web/permissions/roles.py`.",
        (
            "tests/test_permission_routes.py::TestTheRoles::test_operators_restart_renew_and_deploy_but_do_not_change",
            "tests/test_permission_routes.py::TestTheRoles::test_admin_does_not_govern_security_accounts_or_the_audit_under_the_ens_matrix",
            "tests/test_web_sudo.py::test_revoking_a_certificate_requires_elevation",
            "tests/test_web_sudo.py::test_an_idle_window_closes_fifteen_minutes_after_the_last_elevated_action",
            "tests/test_web_oidc.py::TestTheWholeSignIn::test_the_providers_claims_about_its_own_mfa_do_not_skip_ours",
            "tests/test_web_oidc.py::TestTheWholeSignIn::test_the_provider_alone_is_never_the_whole_sign_in",
            "tests/test_approvals.py::TestExecution::test_only_the_requester_executes",
            "tests/test_approvals.py::TestDeciding::test_security_approves_and_the_requester_executes_once",
            "tests/test_elevated_tokens.py::TestOverHttp::test_a_token_that_was_not_made_to_is_asked_for_sudo_mode",
            "tests/test_elevated_tokens.py::TestOverHttp::test_one_that_was_acts_and_every_action_is_recorded_with_its_name",
            "tests/test_elevated_tokens.py::TestAtTheChokepoint::test_somebody_who_does_not_may_not_issue_it_even_for_themselves",
            "tests/test_elevated_tokens.py::TestFromTheCommandLine::test_it_is_refused_where_tokens_are_restricted",
        ),
        "Four-eyes approval is off by default and a single-person installation cannot use it. "
        "A token issued to act in sudo mode is a standing exemption: nobody confirms what it does, "
        "so its power is its owner's role and its trail is the audit log.",
    ),
    Guarantee(
        6,
        "The sign-in surface is limited by a client that cannot choose its own identity",
        "A limit per address means nothing when the client chooses the address it appears to "
        "come from. In the Coolify 4.4.0 tree read on 2026-10-13, `TrustProxies` is `*`, so "
        "`X-Forwarded-*` is believed from anyone. Its published advisories include a "
        f"rate-limit bypass ([GHSA-688j-rm43-5r8x]({COOLIFY_ADVISORIES}/GHSA-688j-rm43-5r8x)), "
        f"reset-link poisoning ([GHSA-cgj8-7m5q-x5gv]({COOLIFY_ADVISORIES}/GHSA-cgj8-7m5q-x5gv)) "
        f"and a `GET` that reset a password "
        f"([GHSA-389w-cc6x-wr2m]({COOLIFY_ADVISORIES}/GHSA-389w-cc6x-wr2m)).",
        "Who the client is, is believed only from a proxy the operator declared, "
        "and by default from nobody, a program of the same machine included; the nginx site "
        "Noust writes for the webhooks is believed about the webhooks. A request is counted before its endpoint runs: per "
        "address when it carries no valid credential (an IPv6 client by its /64), per "
        "credential when it does; a wrong credential is counted as anonymous and toward the "
        "lockout. Failed sign-ins lock the address and the account, separately. A body is "
        "capped before authentication. A credential holds a bounded number of WebSockets and "
        "event streams, and each is closed after twelve hours. No `GET` changes state, so the "
        "CSRF protection of the other methods is enough. Every account must have a second factor, an authenticator "
        "app or a passkey.",
        "`web/auth/` (`get_client_ip`, `RateLimiter`, `BruteForceProtection`, `limiter_key`), "
        "`web/server.py` (`SecurityMiddleware`); the numbers are generated below.",
        (
            "tests/test_web_auth.py::test_rotating_x_forwarded_for_does_not_bypass_lockout",
            "tests/test_web_auth.py::test_x_real_ip_does_not_bypass_lockout",
            "tests/test_console_client_identity.py::"
            "test_who_is_calling_in_each_way_of_having_a_console",
            "tests/test_web_auth.py::test_forwarded_header_is_honoured_for_configured_proxies",
            "tests/test_web_auth.py::test_mutation_with_cookie_and_no_csrf_token_is_rejected",
            "tests/test_web_rate_limit.py::test_a_wrong_credential_is_counted_as_anonymous",
            "tests/test_web_rate_limit.py::test_the_lockout_still_stops_credential_guessing",
            "tests/test_web_rate_limit_ipv6.py::TestThroughTheConsole",
            "tests/test_web_rate_limit_ipv6.py::TestTheLockout",
            "tests/test_web_event_stream_limit.py::test_a_credential_holds_a_few_streams_and_the_next_is_refused",
            "tests/test_get_routes_read_only.py::test_no_get_route_asks_for_sudo_mode_or_approval_unless_it_is_a_sensitive_read",
        ),
        "A deployment behind a proxy it did not declare sees the proxy's address for everyone, "
        "and the console says so. Rate limiting is per process.",
    ),
    Guarantee(
        7,
        "The browser is held to a strict policy that a real browser tests",
        "A page with no policy depends on every line of its markup being right. In the "
        "Coolify 4.4.0 tree searched on 2026-10-13, no Content-Security-Policy, frame, "
        "content-type or transport-security header appears in `app/`, `config/`, "
        "`bootstrap/`, `routes/` or `docker/`, and its session cookie is `same_site => lax` "
        "(`config/session.php:199`). Dokploy has a published clickjacking advisory "
        f"([GHSA-c94j-8wgf-2q9q]({DOKPLOY_ADVISORIES}/GHSA-c94j-8wgf-2q9q)).",
        "The console loads nothing from any other origin and runs under a Content Security Policy "
        "with no inline script or style and Trusted Types. Every response, including those "
        "refused before routing, carries the same hardening headers (printed below). Session "
        "cookies are `HttpOnly`, `SameSite=Strict`, and `Secure` over TLS; every mutation made "
        "with a session carries a CSRF token. The end-to-end suite fails on any CSP violation "
        "and runs axe in both themes.",
        "`web/server.py` (`HARDENING_HEADERS`, `CONTENT_SECURITY_POLICY`), `core/hsts.py` (when "
        "the console says `Strict-Transport-Security`), "
        "`panel/e2e/` (the gate), `docs/security-console.md#the-browser`.",
        (
            "tests/test_console_headers.py::TestEveryKindOfAnswer",
            "tests/test_console_headers.py::TestTheTransport",
            "tests/test_console_headers.py::TestThePolicyItself",
            "tests/test_web_auth.py::test_security_headers_are_present",
            "tests/test_web_auth.py::test_hsts_is_sent_when_https_is_required_and_the_operator_asked_for_it",
            "tests/test_console_hsts.py::TestWhatTheConsoleSends",
            "tests/test_web_auth.py::test_login_sets_httponly_samesite_cookie",
            "tests/test_web_auth.py::test_cookie_is_secure_over_https",
            "tests/test_architecture.py::TestSelfContained::test_no_external_assets",
            "tests/test_architecture.py::TestSelfContained::test_the_built_console_references_only_same_origin_assets",
            "panel/e2e/fixtures.ts::test",
        ),
        "A policy is enforced by the browser, so a user of a browser that ignores Trusted Types "
        "or CSP is protected by less. The header snapshot below is of what the code sends, not "
        "of what a proxy in front of it may rewrite.",
    ),
    Guarantee(
        8,
        "What was done is recorded, tamper-evident, and shipped off the machine",
        "An audit trail that is deleted, rewritable or lost with the machine cannot answer who "
        "did something after an incident. In the Coolify 4.4.0 tree (commit e793472 of "
        "2026-10-06, read on 2026-10-21) the `audit_events` table has no hash or signature "
        "column (`database/migrations/2026_08_20_000000_create_audit_events_table.php`) and "
        "`AuditEvent::pruneExpired` deletes the rows older than ninety days "
        "(`app/Models/AuditEvent.php:231-236`).",
        "Every change made through the API and every command that changes something is an event "
        "from a closed catalogue (a test scans the code for undeclared ones). Each line carries "
        "the MAC of the previous one; `noust audit verify` finds the first broken link; "
        "lines are shipped to journald, syslog or standard output as they are written. **When "
        "the log cannot be written the action still happens** (an action must not fail for "
        "being recorded), the failure is kept, and `noust health` and the console report it as "
        "an *issue*, not a warning: where a framework asks for it an action that leaves no record is a "
        "failure of its own.",
        "`core/audit/` (`record`, `chain`, `catalog`, `sinks`, `status`); `docs/security-audit.md#audit-log`.",
        (
            "tests/test_audit_catalog.py::test_every_event_the_code_records_is_in_the_catalog",
            "tests/test_audit_chain.py::TestWriting::test_two_writers_on_one_file_extend_one_chain",
            "tests/test_audit_chain.py::TestVerify::test_an_unchained_line_after_the_chain_is_found",
            "tests/test_audit_record.py::TestRecord::test_secrets_never_reach_the_log",
            "tests/test_audit_shipping.py::TestJournald::test_every_recorded_event_reaches_journald",
            "tests/test_audit_flood.py::test_identified_actors_are_never_held_back",
            "tests/test_health_builds_and_audit.py::TestTheAuditTrail::test_a_failing_trail_is_an_issue",
        ),
        "Root holds the chain's key and could rewrite a consistent log: a verified chain "
        "proves consistency, not originality, and comparing its head with the copy shipped off "
        "the machine is what proves the log original.",
    ),
    Guarantee(
        9,
        "Secrets are not left in the open, and backups leave encrypted",
        "A secret on a command line is readable by every local user in `ps`. In the 4.4.0 tree "
        "read on 2026-10-13, Coolify passes a PostgreSQL password to `docker exec` as "
        "`-e PGPASSWORD=...` and S3 keys to `mc alias set` "
        "(`app/Jobs/DatabaseBackupJob.php:687` and `:892`).",
        "A secret is never in a command line or a log: it travels in the environment or on "
        "standard input, and a value Noust knows is scrubbed from build output, job logs, "
        "terminal recordings and the audit trail; reading what a terminal session printed "
        "takes `secrets.reveal` besides `audit.read`. Files that hold one are `0600`. A central can seal its keys and "
        "tokens under a passphrase that is never stored (scrypt, then AES-256-CBC with an "
        "HMAC). A remote destination made with `noust backup destination add` is encrypted "
        "unless `--no-encrypt` says otherwise; with `backup.encryption: required` or a framework "
        "that asks for it nothing leaves for an unencrypted destination, and the refusal comes before "
        "`rclone` runs. A backup's metadata is signed and a scheduled backup is deep-verified "
        "before it is sent. `noust health` names the destinations that send in clear.",
        "`core/redact.py`, `core/sealing.py`, `managers/backup_destinations.py`, "
        "`managers/security_posture.py`.",
        (
            "tests/test_central_sealing.py::TestLocked::test_a_locked_process_cannot_read",
            "tests/test_central_sealing.py::TestTampering::test_a_file_in_clear_in_a_sealed_store_is_refused",
            "tests/test_redact.py::test_a_build_that_echoes_a_secret_leaves_no_secret_in_the_history",
            "tests/test_redact.py::TestScrubber::test_leaves_short_values_alone",
            "tests/test_ens_backups.py::TestTheSidecarMac::test_archive_and_checksum_replaced_together_are_caught",
            "tests/test_ens_checks.py::TestFailures::test_an_unencrypted_destination_fails",
            "tests/test_cli_backup_destinations.py::test_a_remote_destination_is_encrypted_unless_told_otherwise",
            "tests/test_security_posture.py::TestBackupsLeaveEncrypted",
            "tests/test_security_posture.py::TestTheCentralsKeys",
            "tests/test_backup_destination_hosts.py::TestConfiguringADestination",
            "tests/test_runner.py::TestSecrets::test_the_secret_never_appears_in_argv",
            "tests/test_web_terminal.py::TestTheRecordings::test_an_auditor_who_may_not_reveal_secrets_lists_them_and_does_not_read_them",
            "tests/test_web_terminal.py::TestTheRecordings::test_the_server_s_shell_records_no_application_s_secret",
        ),
        "The scrubber works by value: it does not recognise a secret it was not told, and it "
        "leaves values shorter than six characters alone. `config.yaml` holds SMTP and "
        "destination secrets in clear, `0600`; a key beside the ciphertext does not protect "
        "from a compromised host, which is why the central can be sealed. Losing a backup's "
        "encryption key loses the backup.",
    ),
    Guarantee(
        10,
        "A release can be checked, and a fix is announced with its release",
        "A release nobody can check is trusted on the word of the channel it came from, and a "
        "fix announced after its release leaves everyone who updates on time unwarned. In the "
        "4.4.0 tree read on 2026-10-13, Coolify updates itself by downloading a script and "
        "running it with `bash` (`app/Actions/Server/UpdateCoolify.php:122-131`), and its "
        "`SECURITY.md` has a contact address and no timeline. On 2026-10-13 "
        f"[Coolify]({COOLIFY_ADVISORIES}) had published 70 advisories (21 critical) and "
        f"[Dokploy]({DOKPLOY_ADVISORIES}) 60 (34 critical), counted from the published "
        "advisories of each repository.",
        "Every release is built by GitHub Actions from its tag, signed from 4.0.0 on with the "
        "maintainer's SSH key; the first job of the release and of the OBS upload refuses a tag "
        "that is not `vX.Y.Z`, not signed by the key in `.github/release-signers` (read from "
        "`main`) or not on `main`, every action is pinned by commit, and the OBS password is "
        "only in a job that runs nothing of the release. Its files have a signed "
        "checksum file and a build-provenance attestation; the wheel has its SBOM attested; "
        "the container image is signed and attested by digest, and a fixable critical "
        "vulnerability in it stops the release; PyPI publishes with attestations; the "
        "installer is published with its own signed checksum. The update the product performs is one fixed "
        "command per installation method; nothing of the request reaches the command line. A "
        "release that fixes a vulnerability is titled *(security release)*, which the update "
        "check, `noust health` and the console report. Where a distribution's web packages are "
        "too old and Noust keeps its own copy of the console's (Debian 12, Ubuntu 22.04, "
        "openSUSE Leap 15.6), pip installs only the versions the package lists, each with the "
        "SHA-256 of its wheels (`--require-hashes --only-binary :all:`), so the copy carries the "
        "signature of the package it came with and no source is built as root. `SECURITY.md` "
        "commits to acknowledging in 3 working days, confirming in 10 and fixing in 90.",
        "`.github/workflows/release.yml`, `.github/workflows/security.yml` (CodeQL, gitleaks, "
        "Trivy, dependency review), `scripts/release.py`, `SECURITY.md`, "
        "`.well-known/security.txt`, `managers/self_update.py`, `core/web_stack_lock.py` and "
        "its lists, written by `scripts/generate_web_stack_lock.py`.",
        (
            "tests/test_security_workflows.py::TestTheReleaseIsSignedAndAttested",
            "tests/test_security_workflows.py::TestTheSecurityWorkflow",
            "tests/test_security_workflows.py::TestPinning",
            "tests/test_security_workflows.py::TestASecurityReleaseSaysSo",
            "tests/test_security_policy.py::TestSecurityTxt",
            "tests/test_release_script.py::test_the_real_security_policy_lists_the_current_line",
            "tests/test_sbom_script.py::TestTheSbom::test_the_real_lockfile_reads",
            "tests/test_security_release.py::TestReadingTheReleases",
            "tests/test_security_release.py::TestTheUpdateCheckAsksOnlyWhenThereIsSomethingNewer",
            "tests/test_self_update.py::TestStart::test_each_method_has_its_one_command",
            "tests/test_web_stack_lock.py",
            "tests/test_release_tag_check.py",
        ),
        "The tag check is part of the workflow, which whoever can push a tag can rewrite: what "
        "holds then are the repository's settings (who may create a `v*` tag, which tags the "
        "`pypi` environment admits). "
        "The pip and pipx update path of Noust itself (and the installer's `--method pip`, the "
        "RHEL family's) trusts TLS and PyPI (and the attestations PyPI shows) without pinning "
        "hashes; the OBS repositories are signed by their own key. The lists of the console's "
        "packages take the versions PyPI had at least seven days before they were written, and "
        "a package published under a compromised account before then would be listed. No "
        "independent review has been done.",
    ),
    Guarantee(
        11,
        "Compliance is one module that every area reads",
        "A hardening profile that each area applies for itself drifts: the profile is whatever "
        "the last area decided. A set of controls that is one module every area reads can be checked "
        "in one place.",
        "Each control (a session limit, a reason for every change, encrypted backups, the console "
        "kept on loopback, passwords, token lifetimes, audit retention, approvals) is decided in "
        "one table, and every area reads it. Nine frameworks (the ENS in three categories, "
        "ISO/IEC 27001, NIS2, CIS in two groups, SOC 2 and the GDPR) are presets over it, and "
        "`security.profile: ens-medium`, the form from before them, still means ENS MEDIA. "
        "`noust compliance check` compares the server with each framework that is on; "
        "`noust ens check` and `noust ens report` do it for Spain's Esquema Nacional de "
        "Seguridad (RD 311/2022) and write its evidence.",
        "`core/compliance/` (`controls`, `frameworks`, `resolve`); the mapping control by control is `docs/COMPLIANCE.md`, and for the ENS `docs/ENS.md`.",
        (
            "tests/test_ens_profile.py::TestEveryAreaReadsTheOneModule",
            "tests/test_ens_profile.py::TestTheProfilesNumbers::test_outside_the_profile_nothing_is_forced",
            "tests/test_ens_checks.py::TestFailures::test_an_old_or_unverified_backup_warns_and_a_missing_one_fails",
            "tests/test_ens_incident.py::TestThePackage::test_every_file_is_in_the_manifest_with_its_sha256",
        ),
        "It is a mapping of controls to settings, not a certification, and the organisational "
        "measures stay the organisation's.",
    ),
    Guarantee(
        12,
        "The built-in assistant proposes, a person decides, and what bounds it is not the model",
        "A model that reads text anybody can write can be talked into anything: "
        "[LLM01, prompt injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) is the first "
        "risk of the OWASP list for applications of language models. What protects somebody must not "
        "depend on the model behaving.",
        "The assistant acts with a token of its own that never holds a permission of its floor, never sudo "
        "mode and never the permission to use the assistant; it is for people, so an API token can neither use "
        "it nor hear its conversations on the event stream, and the table of the approval policy is edited by "
        "a person alone. What changes something is "
        "judged by what the API publishes of its operation and by the policy, and is proposed for a person "
        "to carry out with their own session unless the operator's table lets it be done alone; what only a "
        "person confirms (a change of schema, a deploy freeze) is never done alone. A proposal is the call "
        "that is shown: a path a browser would rewrite is refused where it is made, the call carried out is "
        "held to the operation that was proposed and the browser refuses to send an address that is not the "
        "card's. Variables reach the model as names, the provider's key stays with the provider it was given "
        "for and what the model writes into a field is not put on the audit trail. What a program printed "
        "is text from outside wherever it comes back (an error or the result of a change is marked as data and "
        "marks the conversation, as a read does), the consent to a provider of one's own never reaches an "
        "address that is never a provider or a port of the machine's own services, and what is accepted when "
        "a stack that gives this server to a container is adopted is the lines that were shown, by their digest.",
        "`web/assistant/` (the loop, the tools, the identity), `core/caller_policy.py`, `core/assistant/` "
        "(the settings, the masking), `core/outbound.py` (what a consent reaches), `web/events.py` (who hears "
        "the stream), `deployers/compose_adopt.py` (the digest of what is accepted), `web/api/deps.py` "
        "(`require_person`) and `panel/src/features/assistant/runProposal.ts`; the operator's side is `docs/assistant.md` and `docs/security-approvals.md`.",
        (
            "tests/test_assistant_dotdot.py::TestThePairsTheAuditFound::test_there_are_pairs_and_every_one_of_them_is_refused_before_it_is_a_proposal",
            "tests/test_assistant_people_only.py::TestTheAssistantIsForPeople::test_a_token_the_policy_forbids_does_not_act_through_the_assistant",
            "tests/test_assistant_people_only.py::TestThePolicyIsEditedByPeople::test_a_token_cannot_lift_its_own_never",
            "tests/test_assistant_person_decides.py::TestWhatTheModelTries::test_lifting_a_freeze_is_proposed_and_the_freeze_stays",
            "tests/test_assistant_variables.py::TestTheModelIsSentNoValue::test_variables_that_look_like_nothing_do_not_reach_the_provider",
            "tests/test_assistant_key_and_consent.py::TestTheKeyDoesNotFollowTheAddress::test_a_new_address_without_a_key_sends_the_provider_nothing_it_was_given",
            "tests/test_assistant_people_only.py::TestTheStreamIsForPeople::test_a_token_does_not_hear_what_its_owner_is_told",
            "tests/test_assistant_error_text.py::TestAChangeThatFails::test_the_output_in_its_error_makes_the_next_change_a_proposal",
            "tests/test_assistant_consent_reach.py::TestWhatIsNeverAProvider::test_a_consent_to_it_is_refused",
            "tests/test_compose_host_access_digest.py::TestAcceptingWhatWasShown::test_lines_that_changed_since_are_refused_with_the_lines_as_they_are_now",
            "tests/test_assistant_battery_injection.py::test_the_scenario",
        ),
        "It bounds what a misled model can do, it does not stop a model from being misled or from saying "
        "something wrong, and what a person approves is the person's: a card that is read badly is "
        "approved badly. The battery says what it tests and what it does not (`docs/assistant-battery.md`).",
    ),
)


# ---------------------------------------------------------------------------
# Where text reaches the machine (data: the classes of input and their guards)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InputClass:
    """
    A kind of text a person or a repository supplies, and the one place it is judged.

    Attributes:
        name: The class.
        fields: Where it comes in (API fields, CLI arguments, repository files).
        guard: ``module:function`` that judges it; importable and callable.
        sink: Where an accepted value goes.
        accepts: What an accepted value is.
        tests: The tests that attack the guard.
    """

    name: str
    fields: str
    guard: str
    sink: str
    accepts: str
    tests: tuple[str, ...]
    refusals: tuple[str, ...] = field(default=())


INPUT_CLASSES: tuple[InputClass, ...] = (
    InputClass(
        "Application, service, database and file names",
        "`name` of an application, service, database, database user, upload or backup file",
        "noust.validators.names:validate_app_name",
        "a directory under the apps directory, a unit file name, a SQL identifier",
        "one path segment of letters, digits and `._@-`, starting with an alphanumeric, at most "
        "64 characters (63 for SQL); never `.`, `..` or a reserved device name; a trailing "
        "newline is refused",
        ("tests/test_adversarial_inputs.py::TestNamesThatBecomePathsUnitsAndSql",),
    ),
    InputClass(
        "Paths inside a directory",
        "persistent paths, release and backup member names, a file inside an application",
        "noust.validators.names:resolve_within",
        "a file the process opens or writes as root",
        "a path that, resolved (symlinks included), is strictly inside the base directory",
        ("tests/test_adversarial_inputs.py::TestPathContainment",),
    ),
    InputClass(
        "Domains and host names",
        "`domain` of an application, site, preview or node",
        "noust.validators.domain:validate_domain",
        "web server `server_name`, `certbot -d`, a directory and a unit name",
        "lowercase letters, digits, hyphens and dots; labels of at most 63 characters and "
        "253 in all; scheme, path and port are cut before the check",
        ("tests/test_adversarial_inputs.py::TestDomains",),
    ),
    InputClass(
        "The host and path of a request to the plain redirect port",
        "the `Host` header and the request target of a connection to `NOUST_REDIRECT_PORT`",
        "noust.validators.redirect:validate_redirect_host",
        "the `Location` of a `308` to the console over HTTPS, in cleartext",
        "a lower-case name, an IPv4 address or an IPv6 address in brackets (a port after it is "
        "dropped), and a path with a query of visible ASCII; anything else is an empty `400` that "
        "repeats nothing, and a name that ends in a number is refused",
        ("tests/test_adversarial_inputs.py::TestWhatThePlainRedirectPortRepeats",),
    ),
    InputClass(
        "Environment variable names and values, and unit values",
        "`env_vars`, `.env` entries, a unit's description, command and working directory",
        "noust.validators.environment:validate_unit_value",
        "`EnvironmentFile=`, `Environment=` and every directive of a systemd unit",
        "no control character, so a value cannot end its line; names are POSIX identifiers; a "
        "value is escaped for the quote it sits in",
        (
            "tests/test_adversarial_inputs.py::TestEnvironmentAndUnitValues",
            "tests/test_adversarial_inputs.py::TestTheUnitTemplateKeepsEveryValueOnItsOwnLine",
        ),
    ),
    InputClass(
        "Sources: Git remotes, refs, tags, commits and archives",
        "`source`, `branch`, `tag`, `commit` of an application; an archive URL",
        "noust.validators.source:validate_source",
        "`git` and `git clone` arguments, a directory name, an outbound HTTP request",
        "an http(s), ssh or git URL, an absolute local path or a download URL; never a remote "
        "helper (`ext::`, `fd::`), a value starting with `-` or a control character; a host "
        "inside the machine's own network only when who administers the server chose it, and "
        "never this machine or the metadata service unless it is named in "
        "`security.allow_private_hosts`",
        (
            "tests/test_adversarial_inputs.py::TestSources",
            "tests/test_adversarial_inputs.py::TestAPortInAWebAddress",
            "tests/test_source_archive_hosts.py::TestTheDownload",
            "tests/test_source_reach.py::TestWhereItGoes",
            "tests/test_source_reach.py::TestWithGit",
        ),
    ),
    InputClass(
        "Hosts a request is sent to",
        "a notification URL, a backup destination host, a source archive URL, a repository index",
        "noust.core.outbound:require_public_host",
        "an outbound connection made as root",
        "a host whose every address is outside loopback, private, link-local and the other "
        "networks of the machine, unless the operator named it",
        (
            "tests/test_outbound.py::TestRequirePublicHost",
            "tests/test_backup_destination_hosts.py::TestConfiguringADestination",
            "tests/test_source_archive_hosts.py::TestTheRedirects",
        ),
    ),
    InputClass(
        "Health check path and ports",
        "`health_path`, `port`, a container's published port",
        "noust.validators.health:check_health_path",
        "the request line of the deploy's health gate; a socket",
        "a path on the application (not a host), printable ASCII only; a port from 1 to 65535",
        (
            "tests/test_adversarial_inputs.py::TestHealthCheckPath",
            "tests/test_adversarial_inputs.py::TestPorts",
        ),
    ),
    InputClass(
        "Container images and options",
        "`image`, a digest, build arguments, volumes, a restart policy, a registry",
        "noust.validators.container:check_image_reference",
        "arguments of `docker` and a generated compose file",
        "a reference that cannot be read as an option, with no whitespace or URL scheme",
        ("tests/test_adversarial_inputs.py::TestContainerReferences",),
    ),
    InputClass(
        "Identifiers Noust made",
        "a release id, a backup id, a destination name in a path parameter",
        "noust.core.appdir.releases:is_release_id",
        "a directory or an archive read or deleted as root",
        "exactly the shape Noust generates, matched against the whole string",
        ("tests/test_adversarial_inputs.py::TestIdentifiersOfThingsNoustWrote",),
    ),
    InputClass(
        "Command lines of any process",
        "every argument list Noust builds, including the repository's hooks and build commands",
        "noust.core.runner:_validate",
        "`execve`",
        "a sequence of strings, never one string; not empty; no NUL byte",
        ("tests/test_adversarial_inputs.py::TestTheRunnerRefusesWhatCannotBeAnArgumentList",),
    ),
)


# ---------------------------------------------------------------------------
# Verifying that the evidence exists
# ---------------------------------------------------------------------------


def evidence_exists(reference: str) -> bool:
    """
    Check that a test reference names something that exists.

    Args:
        reference: ``path``, ``path::name`` or ``path::Class::name``; the name
            may be a test function, a class, a method, or a function or
            fixture defined at module level.

    Returns:
        True when the file exists and the dotted names are defined in it.
    """
    path_text, _, rest = reference.partition("::")
    path = ROOT / path_text
    if not path.is_file():
        return False
    if not rest:
        return True
    if path.suffix != ".py":
        # A TypeScript spec or helper: the name must appear in the file.
        return rest.split("::")[-1] in path.read_text(encoding="utf-8")
    scope: list[ast.stmt] = ast.parse(path.read_text(encoding="utf-8")).body
    for name in rest.split("::"):
        match = next(
            (
                node
                for node in scope
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == name
            ),
            None,
        )
        if match is None:
            return False
        scope = match.body if isinstance(match, ast.ClassDef) else []
    return True


def missing_evidence() -> list[str]:
    """
    List every test reference of the page that does not exist.

    Returns:
        The references, empty when all of them do.
    """
    references = [ref for guarantee in GUARANTEES for ref in guarantee.evidence]
    references += [ref for item in INPUT_CLASSES for ref in item.tests]
    return sorted({ref for ref in references if not evidence_exists(ref)})


def missing_guards() -> list[str]:
    """
    List every guard of an input class that cannot be imported and called.

    Returns:
        The ``module:function`` strings that failed.
    """
    broken = []
    for item in INPUT_CLASSES:
        module_name, _, function = item.guard.partition(":")
        try:
            target = getattr(importlib.import_module(module_name), function)
        except (ImportError, AttributeError):
            broken.append(item.guard)
            continue
        if not callable(target):
            broken.append(item.guard)
    return broken


# ---------------------------------------------------------------------------
# The generated blocks
# ---------------------------------------------------------------------------


def _openapi_schema() -> dict[str, Any]:
    """
    Build the application's OpenAPI document the way ``export_openapi.py`` does.

    Returns:
        The document.
    """
    spec = importlib.util.spec_from_file_location(
        "export_openapi_for_model", ROOT / "scripts" / "export_openapi.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("scripts/export_openapi.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("export_openapi_for_model", module)
    spec.loader.exec_module(module)
    return module._build_schema()  # type: ignore[no-any-return]


def block_guarantees() -> str:
    """The twelve guarantees, each with its evidence."""
    parts = []
    for item in GUARANTEES:
        evidence = "\n".join(f"  - `{ref}`" for ref in item.evidence)
        parts.append(
            f"### {item.number}. {item.title}\n\n"
            f"**The failure it answers.** {item.failure}\n\n"
            f"**The guarantee.** {item.promise}\n\n"
            f"**How it is enforced.** {item.mechanism}\n\n"
            f"**What fails if it stops holding.**\n\n{evidence}\n\n"
            f"**What it does not cover.** {item.limit}\n"
        )
    return "\n".join(parts)


def block_input_classes() -> str:
    """The classes of input, the guard of each, and where an accepted value goes."""
    rows = [
        "| Class | Comes in as | Judged by | Goes to | Accepted means | Attacked by |",
        "|---|---|---|---|---|---|",
    ]
    for item in INPUT_CLASSES:
        tests = "<br>".join(f"`{ref}`" for ref in item.tests)
        rows.append(
            f"| {item.name} | {item.fields} | `{item.guard}` | {item.sink} | {item.accepts} | {tests} |"
        )
    return "\n".join(rows)


def block_headers() -> str:
    """The headers every response carries, as the middleware sends them."""
    from noust.core.hsts import VALUE as HSTS_VALUE
    from noust.web.server import (
        _DISABLED_FEATURES,
        _SELF_ONLY_FEATURES,
        CONTENT_SECURITY_POLICY,
        HARDENING_HEADERS,
    )

    rows = ["| Header | Value |", "|---|---|"]
    for name, value in HARDENING_HEADERS.items():
        if name == "Content-Security-Policy":
            continue
        rows.append(f"| `{name}` | `{value}` |")
    rows.append(
        "| `Strict-Transport-Security` (over TLS, direct or through a declared proxy, and only on "
        "the name `noust console expose` published the console on, unless `web.hsts` is `always`"
        f" or `never`) | `{HSTS_VALUE}` |"
    )
    rows.append(
        "| `Cache-Control` | `no-store`, except hashed files under `/assets/` and the sign-in picture asked for by its own digest: `public, max-age=31536000, immutable` |"
    )
    directives = "\n".join(
        f"  {part};" if not part.endswith(";") else f"  {part}"
        for part in CONTENT_SECURITY_POLICY.split("; ")
    )
    return (
        "\n".join(rows)
        + "\n\nThe policy:\n\n```\nContent-Security-Policy:\n"
        + directives.rstrip(";")
        + "\n```\n\nBrowser features switched off for the console: "
        + ", ".join(f"`{feature}`" for feature in _DISABLED_FEATURES)
        + ". Left to the console itself and to nothing it embeds: "
        + ", ".join(f"`{feature}`" for feature in _SELF_ONLY_FEATURES)
        + " (the report of a problem shares the tab for its picture)."
    )


def block_roles() -> str:
    """The roles Noust ships and what each holds, from ``core/access/builtin.py``."""
    from noust.core.access.builtin import SHIPPED
    from noust.web.permissions import ALL_PERMISSIONS, DESCRIPTIONS
    from noust.web.permissions.roles import ROLE_PERMISSIONS

    # What a server is seeded with (the administrator holds the three duties: one person running
    # their own servers needs one account, item 83), the administrator as a framework that keeps duties apart
    # decides it (what it asks of the role, and what a server that ran the
    # roles_split control saved it as when it moved to editable roles), and the protected owner.
    columns = {
        **{role: SHIPPED[role].permissions for role in SHIPPED},
        "admin (roles split)": ROLE_PERMISSIONS["admin"],
        "owner": ALL_PERMISSIONS,
    }
    headers = {"admin": "admin (ships)"}
    names = [headers.get(name, name) for name in columns]
    rows = [
        "| Permission | What it allows | " + " | ".join(names) + " |",
        "|---|---|" + "|".join("---" for _ in names) + "|",
    ]
    for permission in sorted(DESCRIPTIONS):
        held = ["yes" if permission in columns[name] else "" for name in columns]
        rows.append(f"| `{permission}` | {DESCRIPTIONS[permission]} | " + " | ".join(held) + " |")
    return "\n".join(rows)


def block_routes() -> str:
    """How many operations need which permission, from the application's own OpenAPI document."""
    from noust.web.permissions.websockets import WEBSOCKETS

    schema = _openapi_schema()
    methods = ("get", "put", "post", "delete", "patch")
    operations = [
        operation
        for item in schema["paths"].values()
        for method, operation in item.items()
        if method in methods
    ]
    per_permission: dict[str, int] = {}
    for operation in operations:
        per_permission[operation["x-noust-permission"]] = (
            per_permission.get(operation["x-noust-permission"], 0) + 1
        )
    elevated = sum(1 for operation in operations if operation.get("x-noust-requires-elevation"))
    approved = sum(1 for operation in operations if operation.get("x-noust-requires-approval"))
    public = per_permission.get("public", 0)
    lines = [
        f"- **{len(operations)}** API operations. **{len(operations) - public}** need a permission "
        f"(`x-noust-permission`) and **{public}** are public on purpose (the sign-in, the health "
        "probe, the forge webhooks, which check their own credential); a route that is neither "
        "fails a test and is refused when the server runs.",
        f"- **{elevated}** operations need sudo mode and **{approved}** can need a second person.",
        f"- **{len(WEBSOCKETS)}** WebSocket routes, each with its permission, checked at the handshake.",
        "",
        "| Permission | Operations |",
        "|---|---|",
    ]
    lines += [f"| `{name}` | {count} |" for name, count in sorted(per_permission.items())]
    return "\n".join(lines)


def block_limits() -> str:
    """The limits of the sign-in surface and the console, from the constants that enforce them."""
    from noust.web import auth

    return "\n".join(
        [
            "| Limit | Default |",
            "|---|---|",
            f"| Requests without a valid credential, per client (an IPv6 client by its /{auth.IPV6_COUNTED_PREFIX}) | {auth.RATE_LIMIT_MAX_REQUESTS} per {auth.RATE_LIMIT_WINDOW} seconds |",
            f"| Requests with a valid credential, per credential | {auth.RATE_LIMIT_AUTHENTICATED_MAX_REQUESTS} per {auth.RATE_LIMIT_WINDOW} seconds |",
            f"| Failed sign-ins before an address, and separately an account, is locked | {auth.MAX_FAILED_ATTEMPTS}, for {auth.LOCKOUT_DURATION // 60} minutes |",
            f"| A request body | {auth.MAX_BODY_BYTES // (1024 * 1024)} MiB ({auth.MAX_HOOK_BODY_BYTES // (1024 * 1024)} MiB for a forge webhook) |",
            f"| Open WebSockets per credential | {auth.WS_MAX_PER_CREDENTIAL} |",
            f"| Open event streams per credential | {auth.EVENT_STREAMS_MAX_PER_CREDENTIAL}, each closed after 12 hours |",
            f"| Bad webhook signatures before an application's hook refuses them | per application, for {auth.WEBHOOK_LOCKOUT_DURATION // 60} minutes |",
        ]
    )


def block_fleet() -> str:
    """The restrictions a node places on the central's key, as the code writes them."""
    from noust.fleet.authorize import authorized_key_line, tunnel_policy_block
    from noust.fleet.models import PublicKey

    key = PublicKey(
        key_type="ssh-ed25519",
        blob="AAAAC3NzaC1lZDI1NTE5AAAAIPlaceholderPlaceholderPlaceholderPlaceho",
    )
    return (
        "In `sshd_config` (a drop-in that `noust fleet authorize` writes, validates with `sshd -t` "
        "and puts back if sshd refuses it):\n\n```\n"
        + tunnel_policy_block("noust-tunnel", 8443)
        + "```\n\nAnd on the central's key, the same limits repeated where they cannot be overridden by "
        "another part of the configuration:\n\n```\n"
        + authorized_key_line("central-1", key, 8443)
        + "\n```\n"
    )


def block_audit() -> str:
    """The size of the audit catalogue."""
    from noust.core.audit import catalog

    categories: dict[str, int] = {}
    for spec in catalog.EVENTS.values():
        categories[spec.category] = categories.get(spec.category, 0) + 1
    rows = ["| Category | Events |", "|---|---|"]
    rows += [
        f"| {name} | {categories[name]} |" for name in catalog.CATEGORIES if name in categories
    ]
    return f"The catalogue holds **{len(catalog.EVENTS)}** events.\n\n" + "\n".join(rows)


BLOCKS: dict[str, Callable[[], str]] = {
    "guarantees": block_guarantees,
    "input-classes": block_input_classes,
    "headers": block_headers,
    "roles": block_roles,
    "routes": block_routes,
    "limits": block_limits,
    "fleet": block_fleet,
    "audit": block_audit,
}

_REGION = re.compile(
    r"(?P<open><!-- generated:(?P<name>[a-z-]+) -->)(?P<body>.*?)(?P<close><!-- /generated:(?P=name) -->)",
    re.DOTALL,
)


def render(text: str) -> str:
    """
    Replace every generated region of the page with its current content.

    Args:
        text: The page as it is.

    Returns:
        The page with each ``<!-- generated:NAME -->`` region regenerated.

    Raises:
        KeyError: A region names a block this script does not know.
    """

    def fill(match: re.Match[str]) -> str:
        return f"{match.group('open')}\n{BLOCKS[match.group('name')]()}\n{match.group('close')}"

    return _REGION.sub(fill, text)


def check() -> int:
    """
    Compare the page with what the code says.

    Returns:
        0 when it is current, 1 with a diff otherwise.
    """
    if not DOC.exists():
        print(f"{DOC.relative_to(ROOT)}: missing; run scripts/security_model.py --write")
        return 1
    current = DOC.read_text(encoding="utf-8")
    problems = []
    absent = [name for name in BLOCKS if f"<!-- generated:{name} -->" not in current]
    if absent:
        problems.append(f"the page has no region for: {', '.join(absent)}")
    for reference in missing_evidence():
        problems.append(f"evidence that does not exist: {reference}")
    for guard in missing_guards():
        problems.append(f"a guard that cannot be called: {guard}")
    expected = render(current)
    if expected != current:
        diff = difflib.unified_diff(
            current.splitlines(),
            expected.splitlines(),
            "docs/SECURITY-MODEL.md",
            "generated",
            lineterm="",
            n=1,
        )
        problems.append("the page is out of date:\n" + "\n".join(list(diff)[:60]))
    if problems:
        print("docs/SECURITY-MODEL.md:")
        for problem in problems:
            print(f"  - {problem}")
        print("Regenerate with: python scripts/security_model.py --write")
        return 1
    print("docs/SECURITY-MODEL.md is current")
    return 0


def main(argv: list[str] | None = None) -> int:
    """
    Command line entry point.

    Args:
        argv: Arguments, defaulting to ``sys.argv``.

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    parser.add_argument("--write", action="store_true", help="regenerate the page")
    args = parser.parse_args(argv)
    if args.write:
        DOC.write_text(render(DOC.read_text(encoding="utf-8")), encoding="utf-8")
        print(f"wrote {DOC.relative_to(ROOT)}")
        return check()
    return check()


if __name__ == "__main__":
    sys.exit(main())
