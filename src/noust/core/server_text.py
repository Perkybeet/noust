# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The sentences the server says for the console to translate.

The console speaks English and Spanish, and a sentence that arrives from the server as a bare
string can only be shown as it came: a Spanish console with an English paragraph in it, which
is what an operator saw in Domains > Tunnels and in the installation check. A sentence that a
person is meant to read therefore carries, beside its English text, a **code** and its
**parameters**. The console looks the code up in its own catalog (``serverText.<code>``) and
puts the parameters in; when it has no entry for a code it shows the English text, which is
always sent, so a server newer than its console still says something true.

This module is the one place the English sentences live (rule 3): the CLI prints
:attr:`ServerText.text`, the API sends it together with :meth:`ServerText.to_dict`, and a test
holds the catalog to the code that asks for it. A sentence is a whole sentence with
placeholders, never a fragment to glue to another one, because word order is not the same in
both languages.

**A sentence's fix** is the catalog entry named like the sentence plus :data:`HINT_SUFFIX`
(``tunnels.store_sealed`` and ``tunnels.store_sealed.hint``): it is said with the same values,
and a sentence without one has none. One code in a response therefore tells the console both
the problem and the way out.

**What is never a sentence here**: another program's own output (nginx's, systemd's,
certbot's), a command to run, a path, a version a program printed, a name somebody typed, a
control's id, a person. They are values, sent as parameters or as the text beside the code, and
the console shows them as they are (``docs/api.md``, "Sentences with a code"). A value named
``command``, or ending in ``_command``, is a command: :func:`is_command`.

**The console is held to this catalog.** :func:`typescript_codes` writes the table
``panel/src/api/serverTextCodes.gen.ts`` (``scripts/generate_server_text.py``), and a test of the
console fails for a code without an entry in English and in Spanish, with the same values. There
is no other way for a sentence to reach the console with a code: a module that says something to
a person in words of its own (a flag, a ``what``/``how`` pair, a dict of fields) has not been
given codes yet.
"""

from __future__ import annotations

import re
import string
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from noust.core import (
    server_text_access,
    server_text_backups,
    server_text_changes,
    server_text_compose,
    server_text_deploy,
    server_text_fleet,
    server_text_install,
    server_text_machine,
    server_text_roles,
    server_text_shared,
    server_text_signin,
)

#: What a value may be: the console puts these in a sentence, nothing structured.
Param = str | int | float | bool

#: Appended to a sentence's code to name its fix.
HINT_SUFFIX = ".hint"

#: What a call that waits for a second person's decision is told to do next, said twice below.
_SEND_AGAIN = (
    "Once approved, send exactly the same call again with the header {header}: {request}, "
    "within {minutes} minutes."
)

#: What a source nothing deploys is told to do, said by several sentences of the wizard below: as
#: a container, with a Dockerfile or with Railpack, which says whether this server has it.
_CONTAINER_ROUTE = (
    "Deploy it as a container: add a Dockerfile to the repository and deploy it with --type "
    "container. Without a Dockerfile, install Railpack ({setup_command}), which builds it into a "
    "container by itself: --type container --builder railpack."
)
_CONTAINER_ROUTE_RAILPACK = (
    "Deploy it as a container, which Railpack builds without a Dockerfile (it is installed "
    "here): {command}. Or add a Dockerfile and deploy it with --type container."
)

#: What a Turborepo that is not a monorepo Noust deploys is told, whatever it lacks.
_TURBO_FIX = (
    "The monorepo type needs turbo.json, a workspace config and at least two apps under apps/, "
    "each with its own package.json. With a single app, move it to the root of the repository; "
    "or add a compose.yaml at the root that builds the apps and deploy it as Docker Compose."
)

#: Every sentence, by code. Grouped by the area that says it. ``tests/test_server_text.py`` holds
#: it to the code: a code asked for and absent fails, and a sentence nobody says fails.
CATALOG: dict[str, str] = {
    # -- Tunnels (Domains > Tunnels): what is missing before one can be made --------------
    "tunnels.cloudflared_missing": "cloudflared is not installed",
    "tunnels.cloudflared_missing.hint": (
        "Noust installs it from Cloudflare's own package repository, {url}, with the key Cloudflare "
        "signs it with: run 'noust tunnel install-cloudflared', then this command again."
    ),
    "server.descriptors_exhausted": (
        "File descriptors exhausted: the console has no file left to open, so what needs one fails"
    ),
    "server.descriptors_exhausted.hint": (
        "Restart the console to free them: {command}. Then run 'noust setup doctor': it says "
        "whether its unit still has the limit from before 4.3 (1024 files) and how to write the "
        "new one."
    ),
    "tunnels.store_sealed": "The secret store is sealed",
    "tunnels.store_sealed.hint": (
        "A tunnel's connector reads its token when it starts, by itself after the machine restarts, with "
        "nobody to type a passphrase. Run tunnels on a server, or on a central whose secrets are not sealed."
    ),
    "tunnels.nothing_to_install": (
        "There is nothing to install here: the connector of a tunnel runs as a container Noust starts itself"
    ),
    "tunnels.nothing_to_install.hint": (
        "Create the tunnel: Docker pulls the connector's image the first time it starts."
    ),
    "tunnels.no_account": "There is no Cloudflare account to manage a tunnel with",
    "tunnels.no_account.hint": (
        "Add one with Account > Cloudflare Tunnel:Edit: "
        "noust dns provider add NAME --kind cloudflare --token-stdin"
    ),
    # -- Database engines (Databases > New database, Install an engine): why one cannot be --
    # installed on this server. The sentence and its fix, which together are the English reason
    # the API has always sent (``noust.managers.database.flavours``).
    "database_engines.conflict_mysql": (
        "{installed} is installed, and {requested} cannot run beside it: they share "
        "port 3306, their packages and /var/lib/mysql."
    ),
    "database_engines.conflict_mysql.hint": "Remove {installed} first if you mean to replace it.",
    "database_engines.conflict_redis": (
        "{installed} is installed, and {requested} cannot run beside it: they share "
        "port 6379 and their packages."
    ),
    "database_engines.conflict_redis.hint": "Remove {installed} first if you mean to replace it.",
    "database_engines.no_package_manager": (
        "Noust installs {engine} with apt, dnf or zypper, and this system has none of them."
    ),
    "database_engines.no_package_manager.hint": (
        "Run it as an instance, a container that needs no package manager ({command}), or "
        "install it with the distribution's package manager: Noust manages it from there."
    ),
    "database_engines.redis_not_shipped": "{system} does not ship Redis",
    "database_engines.redis_not_shipped.hint": "Install Valkey instead: run '{command}'.",
    "database_engines.valkey_not_shipped": "{system} does not ship Valkey",
    "database_engines.valkey_not_shipped.hint": (
        "Valkey is packaged from Debian 13 and Ubuntu 24.04 on. Install Redis instead: "
        "run '{command}'."
    ),
    "database_engines.not_available": "Noust cannot install {engine} on {system}",
    "database_engines.not_available.hint": (
        "Run it as an instance, a container that needs no package manager ({command}), or "
        "install it with the system's package manager: Noust manages it from there."
    ),
    # -- What a reboot would break (noust.managers.server.power, the checks before a reboot) ---
    # What each check found, as the one sentence under its title in the reboot dialog. A list of
    # names (applications, jobs) and what findmnt said are values, shown as they are.
    "power_checks.jobs_running": "Running now: {jobs}",
    "power_checks.jobs_idle": "Nothing is running",
    "power_checks.console_returns": "The console starts on boot",
    "power_checks.console_stays_down": (
        "The console is not an enabled systemd unit: it will not come back after the "
        "reboot. Run 'noust web enable' first."
    ),
    "power_checks.apps_stay_down": (
        "These applications are not enabled and will not start again: {apps}"
    ),
    "power_checks.apps_return": "Every application starts on boot",
    "power_checks.fstab_correct": "fstab is correct",
    "power_checks.fstab_problem": (
        "findmnt --verify found a problem, and a bad fstab can leave the machine "
        "in emergency mode: {output}"
    ),
    "power_checks.ramdisk_missing": "The newest kernel, {release}, has no initial ramdisk in /boot",
    "power_checks.ramdisk_present": "The newest kernel is complete",
    # -- A person, when a central acted for them (noust.core.audit.actor) -----------------------
    "actors.through_central": "{person} (from the central {central})",
    # -- What an operator may call an object (noust.validators.object_names) ----------------
    "names.rule.words": (
        "Use lower-case letters, digits, '-' and '_', starting with a letter, "
        "at most {max} characters."
    ),
    "names.rule.dashes": (
        "Use lower-case letters, digits and single dashes, starting with a letter, "
        "at most {max} characters."
    ),
    "names.rule.underscores": (
        "Use lower-case letters, digits and single underscores, starting with a letter, "
        "at most {max} characters."
    ),
    # -- The picture on the sign-in screen (noust.validators.sign_in_image): why a file is not one -
    "sign_in_image.too_large": "The image is larger than {limit}",
    "sign_in_image.too_large.hint": (
        "Export it again at a smaller size or with more compression, and send it again."
    ),
    "sign_in_image.not_an_image": "The file is not a PNG, JPEG or WebP image",
    "sign_in_image.not_an_image.hint": (
        "The type is read from the file itself, not from its name: export the picture as a PNG, "
        "JPEG or WebP."
    ),
    "sign_in_image.svg_refused": "An SVG is not accepted as the sign-in image",
    "sign_in_image.svg_refused.hint": (
        "An SVG is code, and this image is shown to anyone who opens the console before they "
        "sign in. Export it as a PNG, JPEG or WebP."
    ),
    "sign_in_image.damaged": "The {kind} file is damaged or incomplete",
    "sign_in_image.damaged.hint": "Export the picture again and send the new file.",
    "sign_in_image.unsupported": "This {kind} file uses an encoding that browsers do not all draw",
    "sign_in_image.unsupported.hint": (
        "Save it again as a standard, 8-bit, non-hierarchical image and send it again."
    ),
    "sign_in_image.too_many_pixels": (
        "The image is {width} by {height} pixels, and the most is {limit} on each side"
    ),
    "sign_in_image.too_many_pixels.hint": "Scale it down and send it again.",
    "sign_in_image.animated": "An animated image is not accepted as the sign-in image",
    "sign_in_image.animated.hint": (
        "Use a still picture: an animation cannot be paused, and people read this screen."
    ),
    "sign_in_image.not_base64": "The image must be sent as base64 text",
    "sign_in_image.not_base64.hint": (
        "Send the file's bytes encoded as base64, without a data: prefix and without line breaks."
    ),
    "sign_in_image.bad_fit": "The fit must be cover or contain",
    "sign_in_image.bad_fit.hint": (
        "Use cover to fill the space (cropping what does not fit) or contain to show it whole."
    ),
    "sign_in_image.alt_too_long": "The description is longer than {limit} characters",
    "sign_in_image.alt_too_long.hint": "Say it shorter: a screen reader reads all of it.",
    "sign_in_image.alt_control": "The description must be one line of plain text",
    "sign_in_image.alt_control.hint": "Remove the line breaks and control characters.",
    "sign_in_image.no_image_yet": "There is no sign-in image to change the fit or the description of",
    "sign_in_image.no_image_yet.hint": "Send the image itself too.",
    # -- A fleet view: why some servers did not show their part of it --------------------------
    # One sentence for all the servers that refused the same permission; the console counts and
    # names them from the group, so no number or list of names is glued into it.
    "fleet.refused.permission": (
        "Your role {role} does not hold the permission {permission} on these servers"
    ),
    "fleet.refused.permission.hint": (
        "Ask a security officer of each of them for an account with a role that holds it, "
        "or have that permission added to your role there."
    ),
    # A server whose console has no file left to open answers every request with the same error.
    "fleet.node_descriptors_exhausted": "{node} ran out of file descriptors",
    "fleet.node_descriptors_exhausted.hint": (
        "Its console cannot open a file or a socket until some are freed. On {node}, run: "
        "{command}. Then run 'noust setup doctor' there: it says whether the console's unit still "
        "has the limit from before 4.3 (1024 files)."
    ),
    "fleet.options_object": "The options of a fleet action are an object",
    # A route of a server that checks a credential of its own refused a call the central passed
    # on; the server still takes the central's token, so nothing else changes.
    "fleet.route_credential": (
        "{node} refused this call: it asks for a credential of its own, which a central does not "
        "carry"
    ),
    "fleet.route_credential.hint": (
        "Make the call on {node} itself, with the credential it asks for. Everything else on "
        "{node} goes on working through the central."
    ),
    # -- The plain HTTP port that only redirects to the console (noust.central.redirect) -------
    # None of these reaches a browser, which gets an empty 400 for a request that fails: they are
    # what the log says when one of the port's two settings is wrong or the port cannot be opened.
    "redirect.host": "The host is not a name or an address",
    "redirect.host.hint": "Write the name or the address, with at most a port after it.",
    "redirect.target": "The request is not for a path of the console",
    "redirect.target.hint": ("Only a path and a query, as a browser writes them, are redirected."),
    "redirect.port": "{name} is not a port",
    "redirect.port.hint": "Write a number from 1 to 65535, or take {name} out.",
    "redirect.port_open": "Cannot open port {port} for the redirect to the console",
    "redirect.port_open.hint": (
        "{reason}. Another program holds it: choose another with {setting}, or take it out. "
        "The console itself is not affected."
    ),
    "redirect.port_console": "{setting} is the console's own port ({port})",
    "redirect.port_console.hint": (
        "The console speaks TLS on it: the redirect needs a port of its own."
    ),
    # -- A fleet job's title (noust.core.fleet_job_titles): the name its console job carries ----
    # One sentence for one server and one for several, because the plural of "server" is not a
    # suffix in every language. The job's name is this text, so the console, a notice and the
    # activity of the Overview say the same thing in the language of whoever reads.
    "fleet_job.certs_renew.single": "Renew certificates on 1 server",
    "fleet_job.certs_renew.several": "Renew certificates on {count} servers",
    "fleet_job.backups_run.single": "Back up applications now on 1 server",
    "fleet_job.backups_run.several": "Back up applications now on {count} servers",
    "fleet_job.backups_verify.single": "Verify the newest backups on 1 server",
    "fleet_job.backups_verify.several": "Verify the newest backups on {count} servers",
    "fleet_job.apps_update.single": "Update applications on 1 server",
    "fleet_job.apps_update.several": "Update applications on {count} servers",
    "fleet_job.apps_restart.single": "Restart applications on 1 server",
    "fleet_job.apps_restart.several": "Restart applications on {count} servers",
    "fleet_job.noust_update.single": "Update Noust on 1 server",
    "fleet_job.noust_update.several": "Update Noust on {count} servers",
    "fleet_job.index_refresh.single": "Refresh package lists on 1 server",
    "fleet_job.index_refresh.several": "Refresh package lists on {count} servers",
    "fleet_job.os_updates.single": "Apply operating system updates on 1 server",
    "fleet_job.os_updates.several": "Apply operating system updates on {count} servers",
    "fleet_job.settings_apply.single": "Apply the fleet's settings on 1 server",
    "fleet_job.settings_apply.several": "Apply the fleet's settings on {count} servers",
    "fleet_job.placement_rollout.single": "Roll an application out on 1 server",
    "fleet_job.placement_rollout.several": "Roll an application out on {count} servers",
    "fleet_job.placement_copy.single": "Copy an application to 1 server",
    "fleet_job.placement_copy.several": "Copy an application to {count} servers",
    "fleet_job.placement_ship.single": "Build on one server, run on others on 1 server",
    "fleet_job.placement_ship.several": "Build on one server, run on others on {count} servers",
    "fleet_job.database_transfer.single": "Move a database to another server",
    "fleet_job.database_transfer.several": "Move a database to {count} servers",
    "fleet_job.dns_cluster.single": "Set up Noust DNS on 1 server",
    "fleet_job.dns_cluster.several": "Set up Noust DNS on {count} servers",
    "fleet_job.docker_images_check.single": "Look for new versions of the images in use on 1 server",
    "fleet_job.docker_images_check.several": (
        "Look for new versions of the images in use on {count} servers"
    ),
    # -- The recipe catalog: why a recipe is listed and cannot be installed ---------------
    "recipes.unavailable.licence": "Its licence does not let an operator run it for others",
    "recipes.unavailable.licence.hint": (
        "If you hold a licence that does, deploy it from its own repository with 'noust create'."
    ),
    "recipes.unavailable.not_for_production": (
        "Its own project says this edition is not for production"
    ),
    "recipes.unavailable.not_for_production.hint": (
        "Use the edition the project supports for production, deployed from its repository."
    ),
    "recipes.unavailable.no_image": "The project publishes no container image that could be pinned",
    "recipes.unavailable.no_image.hint": (
        "Deploy it from the project's repository with 'noust create', or add a Dockerfile of your "
        "own."
    ),
    "recipes.unavailable.not_an_application": (
        "It is a framework to build an application with, not an application to install"
    ),
    "recipes.unavailable.not_an_application.hint": (
        "Deploy your own project from its repository with 'noust create'."
    ),
    "recipes.unavailable.host_ports": (
        "It needs ports that the server's web server and mail already hold"
    ),
    "recipes.unavailable.host_ports.hint": "Run it on a server of its own.",
    "recipes.unavailable.archived": "The project is archived and no longer maintained",
    "recipes.unavailable.archived.hint": (
        "Use the recipe that replaces it, when the catalog names one."
    ),
    "recipes.unavailable.platform_stack": (
        "It is a platform of dozens of services with a proxy of its own"
    ),
    "recipes.unavailable.platform_stack.hint": (
        "Run it on a server of its own with the project's installer."
    ),
    "recipes.unavailable.no_sign_in": (
        "Its web interface has no sign-in of its own and holds the keys it works with"
    ),
    "recipes.unavailable.no_sign_in.hint": (
        "Reach it through an SSH tunnel to the server, as its project documents, never through a "
        "public address."
    ),
    "recipes.unavailable.root_equivalent": (
        "It controls the server's Docker daemon, which is the same as root on the server"
    ),
    "recipes.unavailable.root_equivalent.hint": (
        "Deploy it yourself with 'noust create' if you accept that, on a server that is yours."
    ),
    # -- The recipe catalog: what is root on the server by design ---------------------------
    "recipes.root_equivalent.docker_socket": (
        "{title} controls the Docker daemon of this server, which is the same as having root on it"
    ),
    "recipes.root_equivalent.docker_socket.hint": (
        "It can start any container with any part of the server mounted, Noust's applications "
        "and their data included. Install it only if you would give this application root on the "
        "server."
    ),
    "recipes.root_equivalent.agent": (
        "{title} is an AI agent that runs commands, and whoever can operate it can make it do "
        "anything it can do: access to it is the same as access to a shell"
    ),
    "recipes.root_equivalent.agent.hint": (
        "Its own security policy says it is not a boundary between users. Give its sign-in only "
        "to people you would give a shell on this server, and give it no model key or account "
        "you would not hand to them."
    ),
    "recipes.root_equivalent.confirm_required": (
        "{title} is root on this server, and installing it needs your confirmation"
    ),
    "recipes.root_equivalent.confirm_required.hint": (
        "If you accept that, confirm it and install again: {command}"
    ),
    # -- Mail an account is sent (an invitation, a password reset) -------------------------
    "mail.no_transport": "There is no way to send mail from this server",
    "mail.no_transport.hint": (
        "Set up an email account or an email service in Settings > Notification channels, then ask again."
    ),
    "mail.no_public_url": "The console has no public address to put in the link",
    "mail.no_public_url.hint": "Set web.public_url to the address people open the console at.",
    "invitation.mail_failed": "The invitation could not be mailed: {reason}",
    "invitation.mail_failed.hint": "The invitation exists: hand its link over yourself.",
    # -- Roles: one list, one protected owner, several roles per account (4.1) --------------
    "roles.unknown": "There is no role named {name}",
    "roles.unknown.hint": "List the roles with: {command}",
    "roles.name_invalid": "Invalid role name: {name}",
    "roles.name_invalid.hint": (
        "Use 2 to 40 lower-case letters, digits or '-', starting and ending with a letter or "
        "digit, such as 'release-manager'."
    ),
    "roles.name_system": "{name} is the name of a built-in role",
    "roles.name_system.hint": (
        "Pick another name. The built-in roles can be edited and put back, not redefined under "
        "their own name."
    ),
    "roles.name_taken": "A role named {name} already exists",
    "roles.name_taken.hint": "Pick another name, or look at that one with: {command}",
    "roles.too_many": "A server keeps at most {max} roles of its own",
    "roles.too_many.hint": "Remove one nobody holds. List them with: {command}",
    "roles.owner_protected": "The owner role cannot be changed or deleted",
    "roles.owner_protected.hint": (
        "It holds every permission there is, so that the server always has somebody who can do "
        "everything. To give a person all of it, give them the owner role."
    ),
    "roles.owner_by_owner": "Only an owner can give or take the owner role",
    "roles.owner_by_owner.hint": (
        "Ask an account that has it. On the server itself, root can: noust user roles."
    ),
    "roles.owner_source": "An owner signs in through this source and has no second factor yet",
    "roles.owner_source.hint": (
        "Who answers for the source decides who signs in as them. An owner makes this change, or "
        "that owner sets up a second factor first."
    ),
    "roles.last_owner": "{username} is the last account that can use the owner role",
    "roles.last_owner.hint": (
        "A server always keeps somebody who can do everything. Give the owner role to another "
        "account that can sign in first, then this change can go ahead."
    ),
    "roles.in_use": "The role {name} is still given to {count} account(s) or place(s)",
    "roles.in_use.hint": "See who holds it with: {command}, take it from them, then delete it.",
    "roles.seeded_kept": "{name} ships with Noust, so it cannot be deleted",
    "roles.seeded_kept.hint": "Change what it holds, or put it back to how it comes with: {command}",
    "roles.reset_custom": "{name} is a role of your own, so there is no shipped version to go back to",
    "roles.reset_custom.hint": "Change it, or remove it with: {command}",
    "roles.permissions_unknown": "Unknown permissions: {names}",
    "roles.permissions_unknown.hint": "List every permission there is with: {command}",
    "roles.permissions_none": "A role needs at least one permission",
    "roles.permissions_none.hint": "Pick what it may do, such as apps.read and apps.deploy.",
    "roles.permissions_many": "A role holds at most {max} permissions",
    "roles.no_roles": "An account needs at least one role",
    "roles.no_roles.hint": "Give it one, such as viewer.",
    "roles.separation_role": "{subject} would govern access and run the server at once",
    "roles.separation_role.hint": (
        "It holds {governing} (who may run the server) together with {running} (running it). "
        "Separation of duties keeps them in different hands: split it into two roles."
    ),
    "roles.separation_account": "{username} would govern access and run the server at once",
    "roles.separation_account.hint": (
        "Its roles together hold {governing} (who may run the server) with {running} (running "
        "it). Separation of duties keeps them in different hands: give the person a second "
        "account for the other duty."
    ),
    "roles.auditor_exclusive": (
        "{username} is an auditor, who checks everybody and holds nothing more"
    ),
    "roles.auditor_exclusive.hint": "Use another account for what it should be able to do.",
    "roles.offer_unknown": "{permission} is not on offer for the role {name}",
    "roles.offer_unknown.hint": "See what is on offer with: {command}",
    # -- The installation check (Settings > About, noust setup doctor) ---------------------
    # Sections: the heading's text is its own key in the console; only the sentence that
    # explains one is here.
    "doctor.platform.supported": "{label}: supported",
    "doctor.platform.pip_only": "{label}: installed with pip, there is no package for it",
    "doctor.platform.best_effort": "{label}: best effort, not a tested platform",
    "doctor.platform.unsupported": "{label}: not a platform Noust declares support for",
    "doctor.platform.eol": "{release} stops receiving security updates on {date}",
    "doctor.platform.explain": "The platforms Noust installs on are listed in docs/PLATFORMS.md",
    "doctor.memory.unreadable": "Memory: could not be read",
    "doctor.memory.below_floor": "Memory: {amount}, under the {floor} Noust needs to run",
    "doctor.memory.below_floor_swap": (
        "Memory: {amount}, swap {swap}, under the {floor} Noust needs to run"
    ),
    "doctor.memory.below_minimum": "Memory: {amount}, under the {minimum} a server is sized for",
    "doctor.memory.below_minimum_swap": (
        "Memory: {amount}, swap {swap}, under the {minimum} a server is sized for"
    ),
    "doctor.memory.ok": "Memory: {amount} (minimum {minimum})",
    "doctor.memory.ok_swap": "Memory: {amount}, swap {swap} (minimum {minimum})",
    "doctor.memory.note": (
        "Builds are what need memory; a swap file lets one that needs more than the server has "
        "finish slowly instead of being killed."
    ),
    "doctor.cpu.unreadable": "Processors: could not be read",
    "doctor.cpu.below_floor": "Processors: {amount} (Noust needs at least {floor} to run)",
    "doctor.cpu.below_minimum": "Processors: {amount} (a server is sized for at least {minimum})",
    "doctor.cpu.ok": "Processors: {amount} (minimum {minimum})",
    "doctor.cpu.note": "Noust and a build need at least one.",
    "doctor.disk.unreadable": "Free disk: could not be read",
    "doctor.disk.below_floor": (
        "Free disk: {free} free of {total} at {path}, under the {floor} Noust needs to run"
    ),
    "doctor.disk.below_minimum": (
        "Free disk: {free} free of {total} at {path}, under the {minimum} a server is sized for"
    ),
    "doctor.disk.ok": "Free disk: {free} free of {total} at {path} (minimum {minimum})",
    "doctor.disk.note": (
        "'noust server cleanup' removes what Noust can prove is unused; every release on disk "
        "keeps its code and dependencies."
    ),
    "doctor.port.free": "Port {port}: free (the web server is not listening on it yet)",
    "doctor.port.web_server": "Port {port}: {holders}",
    "doctor.port.container": "Port {port}: published by a container ({holders})",
    "doctor.port.container_note": (
        "Another platform's proxy or a Compose stack holds it, so nginx cannot listen on it "
        "until that stops."
    ),
    "doctor.port.held": "Port {port}: held by {holders}, not by the web server",
    "doctor.port.held_note": (
        "A certificate is asked for on port 80 and sites are served on 443: the web server "
        "cannot start while another program holds them."
    ),
    "doctor.program.version": "{command}: {version}",
    "doctor.program.installed": "{command}: installed",
    "doctor.program.missing": "{command}: not installed",
    "doctor.program.optional_missing": "{command}: not installed (optional)",
    "doctor.web.none": "Web server: not installed",
    "doctor.web.running": "  {unit} service: running",
    "doctor.web.stopped": "  {unit} service: not running",
    "doctor.node.npm_missing": "npm: not installed, although it ships with Node.js",
    "doctor.node.not_needed": "node: not installed (only Node.js applications need it)",
    "doctor.python.missing": "python3: not installed, needed for Python apps",
    "doctor.config.apps_dir_ok": "Apps directory: {path}",
    "doctor.config.apps_dir_missing": "Apps directory: {path} not found",
    "doctor.config.log_dir_ok": "Log directory: {path}",
    "doctor.config.log_dir_missing": "Log directory: {path} not found",
    "doctor.config.file_ok": "Config file: {path}",
    "doctor.config.file_missing": "Config file: {path} not found",
    "doctor.ssh.no_key": "SSH key: not found",
    "doctor.ssh.key_ok": "SSH key: {path}",
    "doctor.ssh.github_connected": "GitHub SSH: connected",
    "doctor.ssh.github_refused": "GitHub SSH: not configured",
    "doctor.ssh.github_note": "Add your key to GitHub: https://github.com/settings/keys",
    "doctor.ssh.github_untested": "GitHub SSH: not tested here",
    "doctor.limits.default": (
        "{unit} sets no limit of open files, so it has the system's default; a unit written now "
        "gets {new}"
    ),
    "doctor.limits.old": (
        "{unit} is limited to {limit} open files, and a unit written now gets {new}"
    ),
    "doctor.store.outside": (
        "Noust's store is in {store}, outside {state}, the state directory of this server: what "
        "looks only there (a copy of that directory, a package upgrade) does not find it"
    ),
    "doctor.store.monitor_closed": (
        "{unit} cannot write the store: its unit only lets it write in the state directory, and "
        "the store is in {directory}. The monitor reads it and fails on every write; a unit "
        "written now opens that directory, and the monitor takes it when it starts again"
    ),
    "doctor.store.orphan": (
        "{path} is an empty file left where the store would be: it is not the store, and the "
        "move replaces it"
    ),
    "doctor.stapling.site": (
        "{site} still asks nginx to staple OCSP responses, which Let's Encrypt stopped giving in "
        "August 2025: nginx logs a warning about it at every reload. Noust writes the site again "
        "without it the next time it writes the site (a deployment, a change of its domains)"
    ),
    "doctor.cron.without_environment": (
        "The task {name} of {domain} runs without the application's .env and tools: it was "
        "written before a task loaded them"
    ),
    "doctor.relays.left": "{domain}: {what}",
    "doctor.relays.unread": "Not checked: {reason}",
    "doctor.names.explain": (
        "Nothing here stops working: Noust accepts the old names while they are met. "
        "'noust setup rename' finishes what can be finished without restarting anything."
    ),
    # -- The terminal: what keeps it from opening, and its limits ----------------------------
    # A command is a value ({command}): the console shows it as it is, and a test runs it.
    "terminal.server_off": "The terminal on the server itself is off (terminal.server.enabled)",
    "terminal.server_off.hint": (
        "It is a root shell, so it stays off until an administrator turns it on: {command}"
    ),
    "terminal.server_control": (
        "The control {control} is set to refused on this server, so the terminal on the server "
        "itself stays off"
    ),
    "terminal.server_control.hint": (
        "No framework asks for it: it was set in Settings > Compliance or with the command line. "
        "To allow it: {command}"
    ),
    "terminal.server_framework": (
        "The compliance framework in force ({frameworks}) keeps the terminal on the server "
        "itself off (the control {control} is refused)"
    ),
    "terminal.server_framework.hint": (
        "A root shell in the browser is the console at its most root-equivalent. To allow it "
        "anyway, which is put on record: {command}. "
        "Or turn the framework off: {turn_off_command}"
    ),
    "terminal.disabled": "Terminals are turned off on this server",
    "terminal.disabled.hint": "An administrator turns them on with: {command}",
    "terminal.limit_total": "{open} terminals are open, the most this server allows",
    "terminal.limit_total.hint": "Close one, or raise terminal.max_sessions.",
    "terminal.limit_user": "You already have {open} terminals open, the most one person may",
    "terminal.limit_user.hint": "Close one, or raise terminal.max_sessions_per_user.",
    # -- The settings a central manages on every server (noust.fleet.settings) ---------------
    "fleet_settings.unknown_kind": "{kind} is not something the fleet manages",
    "fleet_settings.unknown_kind.hint": "The fleet manages: {kinds}.",
    "fleet_settings.kind_not_yet": "The central cannot manage {kind} for the fleet yet",
    "fleet_settings.kind_not_yet.hint": "For now, set it on each server, in its own settings.",
    "fleet_settings.value_not_object": "The value of a {kind} must be an object of fields",
    "fleet_settings.value_not_object.hint": (
        "Send the fields that a server's own settings take for a {kind}."
    ),
    "fleet_settings.unknown_field": "A {kind} has no field called {field}",
    "fleet_settings.unknown_field.hint": "A {kind} takes: {fields}.",
    "fleet_settings.missing_field": "A {kind} needs {field}",
    "fleet_settings.missing_field.hint": "A server cannot make one without it.",
    "fleet_settings.value_too_large": "This {kind} is larger than the {limit} bytes a setting may be",
    "fleet_settings.secret_missing": "{field} is hidden and nothing is stored for it yet",
    "fleet_settings.secret_missing.hint": (
        "Type the secret again: it is only shown as {redacted} when one is stored."
    ),
    "fleet_settings.bad_scope": "{scope} is not a place a setting of the fleet can be set",
    "fleet_settings.bad_scope.hint": "Use 'fleet' for every server, or 'node:<server>' for one.",
    "fleet_settings.permission_missing": "Setting a {kind} for the fleet needs the permission {permission}",
    "fleet_settings.permission_missing.hint": (
        "It is the permission that setting one on a single server asks: ask an administrator "
        "for a role that has it."
    ),
    "fleet_settings.unknown_node": "There is no server called {node} in this fleet",
    "fleet_settings.unknown_node.hint": "List the servers with: {command}",
    "fleet_settings.managed_missing": "This server holds no {kind} called {name}",
    "fleet_settings.managed_missing.hint": (
        "A setting is recorded as the fleet's after the central has written it: write it first."
    ),
    "fleet_settings.not_managed": "No central manages the {kind} {name} on this server",
    "fleet_settings.not_managed.hint": "Only a setting a central pushed can be asked back.",
    "fleet_settings.sync_ceiling": (
        "This server lets its central do at most '{level}', and applying the fleet's settings "
        "needs 'admin'"
    ),
    "fleet_settings.sync_ceiling.hint": "Raise it on this server, as root:\n  {command}",
    "fleet_settings.sync_route": "A push of the fleet's settings cannot {method} {path}",
    "fleet_settings.sync_route.hint": (
        "It may only write the settings the fleet manages: channels, alert rules, backup "
        "destinations, registry logins, shared variables and the address of the central's console."
    ),
    "fleet_settings.single_name": "There is one {kind} for the fleet and it is called {name}",
    "fleet_settings.single_name.hint": "Set it as {name}.",
    "fleet_settings.field_not_text": "The {field} of a {kind} must be text",
    "fleet_settings.field_not_text.hint": "Send it as a string, such as https://central.example.com.",
    "fleet_settings.sync_required": (
        "Only the central that manages this server can record a setting as the fleet's"
    ),
    "fleet_settings.sync_required.hint": (
        "The central does it when it applies a setting; nobody records one by hand."
    ),
    "fleet_settings.backend_changed": (
        "The backup destination {name} is {have} on this server and the fleet wants it {want}"
    ),
    "fleet_settings.backend_changed.hint": (
        "No route changes the backend of a destination: remove it on that server, or name the "
        "fleet's one differently."
    ),
    "fleet_settings.item_conflict": (
        "The {kind} {name} already exists on this server and is not the fleet's"
    ),
    "fleet_settings.item_conflict.hint": (
        "Apply again choosing to replace it, or give the fleet's setting another name."
    ),
    "fleet_settings.item_refused": (
        "This server did not accept the fleet's {kind} {name}, and will not while its value is the same"
    ),
    "fleet_settings.item_refused.hint": (
        "What it answered is beside the setting. Change the fleet's value, or what the server does "
        "not accept, and apply again."
    ),
    "fleet_settings.item_unsupported": (
        "This server cannot take a {kind} from the fleet: it does not offer {operation}"
    ),
    "fleet_settings.item_unsupported.hint": "It runs an older Noust: update it first.",
    "fleet_settings.no_such_setting": "The fleet has no {kind} called {name}",
    "fleet_settings.no_such_setting.hint": "List what it has with: GET /api/fleet/settings",
    "fleet_settings.bad_mode": "{mode} is not a way a server can follow the fleet's settings",
    "fleet_settings.bad_mode.hint": "Use 'managed' to follow them, or 'independent' to be left out.",
    # -- Where a channel of the fleet can be heard (noust.fleet.settings.reach) --------------
    "fleet_settings.route_invalid": "The route of this channel is not valid: {problem}",
    "fleet_settings.route_invalid.hint": (
        "A fleet route takes apps (domains, with * and ?), tags, min_severity, server_events "
        "and servers (names and patterns of this central's servers)."
    ),
    "fleet_settings.route_local": "A channel of the fleet cannot be routed by {list}",
    "fleet_settings.route_local.hint": (
        "Projects and environments are each server's own. Route by domain, tag, severity, event "
        "or server, or make a team's channel on the server that has the project."
    ),
    "fleet_settings.out_of_reach.server": (
        "The route of the {kind} {name} does not name this server, so it is not sent here"
    ),
    "fleet_settings.out_of_reach.server.hint": (
        "Add this server to the servers of the route, or take the list away, to send it here."
    ),
    "fleet_settings.out_of_reach.domain": (
        "The route of the {kind} {name} names domains that no application of this server has, "
        "so it is not sent here"
    ),
    "fleet_settings.out_of_reach.domain.hint": (
        "It is sent here once an application of this server has a domain the route names: "
        "apply again after deploying it."
    ),
    "fleet_settings.out_of_reach.tag": (
        "The route of the {kind} {name} names tags that no application of this server carries, "
        "so it is not sent here"
    ),
    "fleet_settings.out_of_reach.tag.hint": (
        "It is sent here once an application of this server carries a tag the route names "
        "(together with a domain it names, when the route has both): apply again after tagging it."
    ),
    "fleet_settings.reach_unknown": (
        "The applications of this server could not be read, so it is not known whether the "
        "{kind} {name} can match anything on it"
    ),
    "fleet_settings.reach_unknown.hint": (
        "Nothing was sent. Apply again when the server answers its applications."
    ),
    # -- Database servers: versions without support (4.1, item 103) -----------------------
    # One sentence for a version whose project has stopped fixing security problems, one for a
    # version that is about to; both are confirmed with unsupported_ok.
    "database_servers.unsupported_ended": (
        "{name} {version} has had no security fixes since {end_of_life}"
    ),
    "database_servers.unsupported_ended.hint": (
        "Run it only for an application that needs it, and leave it off the internet. To go "
        "ahead, confirm that you accept running it: unsupported_ok in the API, "
        "--accept-unsupported on the command line."
    ),
    "database_servers.unsupported_ending": (
        "{name} {version} stops getting security fixes on {end_of_life}"
    ),
    "database_servers.unsupported_ending.hint": (
        "A server made today would run for a long time without them. To go ahead, confirm that "
        "you accept it: unsupported_ok in the API, --accept-unsupported on the command line."
    ),
    # -- Database servers: the list, and the default of an engine (4.1, item 103) --------------
    "database_servers.unknown": "There is no database server {key}",
    "database_servers.unknown.hint": "List them with: {command}",
    "database_servers.default_app": (
        "{key} is the database of an application's stack, so it cannot be the default"
    ),
    "database_servers.default_app.hint": (
        "A default is the system's engine or an instance Noust runs. Make one with: {command}"
    ),
    "database_servers.default_not_ready": "{key} is {state}, so it cannot be the default yet",
    "database_servers.default_not_ready.hint": "Wait for it to finish, then choose it again.",
    # -- Moving a site to the other web server: what the new site does not carry over (4.1, 105) --
    "webserver_move.unreadable": "{source} would not read this site: {problem} (line {line})",
    "webserver_move.unreadable.hint": (
        "Fix the site where it is, with the editor of its page, then plan the move again."
    ),
    "webserver_move.unsupported": "{directive} (line {line}) has no equivalent in {target}",
    "webserver_move.unsupported.hint": (
        "The new site will not do what that line did. Check the site after the move, or leave "
        "the application where it is."
    ),
    "webserver_move.protection": (
        "{directive} (line {line}) protects the site, and {target} has nothing equivalent"
    ),
    "webserver_move.protection.hint": (
        "The new site would not be protected that way. Put another protection in front of it "
        "first, or leave the application where it is."
    ),
    "webserver_move.included": "Line {line} includes {path}, which is not carried over",
    "webserver_move.included.hint": (
        "The translation does not read the files a site includes. Copy what that file holds "
        "into the new site by hand, or leave the application where it is."
    ),
    "webserver_move.variable": "{directive} (line {line}) reads {variable}, which {target} cannot give",
    "webserver_move.variable.hint": (
        "The new site would send something else in its place. Check it after the move, or leave "
        "the application where it is."
    ),
    "webserver_move.approximate": "{directive} (line {line}) is carried over as {result}",
    "webserver_move.tuning": "{directive} (line {line}) tunes {source} and is left out",
    # -- Moving a site to the other web server: what stops the move, and what it needs (4.1, 105) --
    "webserver_move.target_missing": "{target} is not installed on this server",
    "webserver_move.target_missing.hint": "Install it first, then plan the move again: {command}",
    "webserver_move.unknown": "{domain} is neither an application nor a site behind {source}",
    "webserver_move.unknown.hint": "See what is behind each web server with: {command}",
    "webserver_move.operator_site": "The site of {domain} is yours, not Noust's ({path})",
    "webserver_move.operator_site.hint": (
        "Noust never rewrites a site you wrote. Write its equivalent for {target} at "
        "{target_path} yourself, then plan the move again: both files are left as they are and "
        "only the application moves."
    ),
    "webserver_move.no_site": "{domain} has no site file on {source}",
    "webserver_move.no_site.hint": (
        "There is nothing to translate. Deploy the application again so that it gets a site, "
        "then plan the move again."
    ),
    "webserver_move.compose_only": "{domain} is a Docker Compose application, and those are served by nginx only",
    "webserver_move.compose_only.hint": "Leave it behind nginx.",
    "webserver_move.console_site": (
        "{domain} is the public name of the console, which Noust sets up behind nginx only"
    ),
    "webserver_move.console_site.hint": (
        "Take it off first with {command}, or leave the web server as it is."
    ),
    "webserver_move.status_site": (
        "{domain} is the public name of the status page, which Noust sets up behind nginx only"
    ),
    "webserver_move.status_site.hint": (
        "Take it off first with {command}, or leave the web server as it is."
    ),
    "webserver_move.zero_downtime": "{domain} runs in zero-downtime mode, which only nginx supports",
    "webserver_move.zero_downtime.hint": "Turn the mode off first, then plan the move again: {command}",
    "webserver_move.partial_handover": (
        "{target} is not serving: moving {count} of the {total} sites would leave the others "
        "without a web server"
    ),
    "webserver_move.partial_handover.hint": (
        "Ports 80 and 443 belong to one web server at a time. Move every site together: {command}"
    ),
    "webserver_move.left_behind": "{name} is a site of {source} that Noust cannot move",
    "webserver_move.left_behind.hint": (
        "{source} would stop serving it. Write its equivalent for {target} at {target_path} "
        "yourself, or leave the web server as it is."
    ),
    "webserver_move.losses_to_accept": (
        "The new sites will not do {count} thing(s) that the old ones did"
    ),
    "webserver_move.losses_to_accept.hint": (
        "Read them in the plan. To go ahead anyway, accept them: accept_losses in the API, "
        "--accept-losses on the command line."
    ),
    "webserver_move.confirm_handover": (
        "{target} will take over ports 80 and 443 from {source} for {count} site(s)"
    ),
    "webserver_move.confirm_handover.hint": (
        "Every site is unreachable for the seconds the swap takes, and everything is put back if "
        "one of them does not answer. To go ahead: confirm in the API, --yes on the command line."
    ),
    "webserver_move.confirm_live": "{count} site(s) will move from {source} to {target}, which is serving",
    "webserver_move.confirm_live.hint": (
        "Each site is tested by {target} before it is switched, and put back if it does not "
        "answer. To go ahead: confirm in the API, --yes on the command line."
    ),
    "webserver_move.rejected": "{target} did not accept the translated site of {domain}",
    "webserver_move.rejected.hint": (
        "Its own message is shown as it was. Nothing was changed: fix what it names in the site "
        "on {source}, or leave the application where it is."
    ),
    "webserver_move.not_serving": "{target} did not start",
    "webserver_move.not_serving.hint": (
        "Its own message is shown as it was. {source} was started again and the sites are as they "
        "were."
    ),
    "webserver_move.unanswered": "{domain} did not answer through {target}",
    "webserver_move.unanswered.hint": (
        "What was tried and what the application's unit said is shown as it was. Everything was "
        "put back: {source} serves the sites again."
    ),
    "webserver_move.not_restored": "Not everything could be put back",
    "webserver_move.not_restored.hint": (
        "What follows says what was left and where it is. The audit log says what was moved."
    ),
    # -- A database an engine holds and Noust does not manage yet (4.1) ---------------------
    "databases.already_added": "The database {name} on {engine} is already added to Noust",
    # -- Which control asks something of a person, and how to stop it asking -----------------
    # (noust.core.compliance.explain decides which one; the words are here.)
    "controls.asked_by_setting": (
        "The control {control} asks for it, and it was turned on in Settings > Compliance (or "
        "with the command line). It applies to everybody, whatever their role."
    ),
    "controls.asked_by_setting.hint": "To turn it off there, or:\n  {command}",
    "controls.asked_by_framework": (
        "The control {control} asks for it, and the framework in force ({frameworks}) asks for "
        "that control, so it stays on while the framework is on and cannot be turned off by "
        "itself."
    ),
    "controls.asked_by_framework.hint": (
        "To turn the framework off (Settings > Compliance):\n  {command}"
    ),
    # -- A call that needs a second person's approval, or a reason ---------------------------
    "approvals.asked_waiting": (
        "This needs a second person's approval, whoever you are. Request {request} is waiting "
        "for an account with one of these roles to decide it: {approvers}."
    ),
    "approvals.asked_waiting.hint": _SEND_AGAIN,
    "approvals.asked_approved": (
        "This needs a second person's approval, whoever you are. Request {request} is "
        "approved: send the call again with it now."
    ),
    "approvals.asked_approved.hint": _SEND_AGAIN,
    "approvals.reason_required": (
        "Say why: this call needs a second person's approval, and a reason."
    ),
    "approvals.reason_required.hint": "Send the reason in the {header} header (percent-encoded).",
    "approvals.held_by_policy_token": (
        "This call waits for a person to approve it: the approval policy of this server asks for "
        "it when a token changes {permission} in the {environment} environment. Request "
        "{request} is waiting."
    ),
    "approvals.held_by_policy_token.hint": _SEND_AGAIN,
    "approvals.held_by_policy_assistant": (
        "This call waits for a person to approve it: the approval policy of this server asks for "
        "it when the built-in assistant changes {permission} in the {environment} environment. "
        "Request {request} is waiting."
    ),
    "approvals.held_by_policy_assistant.hint": _SEND_AGAIN,
    "approvals.never_by_policy_token": (
        "The approval policy of this server does not let a token change {permission} in the "
        "{environment} environment."
    ),
    "approvals.never_by_policy_token.hint": (
        "Somebody who holds the security.manage permission changes the policy, in sudo mode. A "
        "person can do this call from the console."
    ),
    "approvals.never_by_policy_assistant": (
        "The approval policy of this server does not let the built-in assistant change "
        "{permission} in the {environment} environment."
    ),
    "approvals.never_by_policy_assistant.hint": (
        "Somebody who holds the security.manage permission changes the policy, in sudo mode. A "
        "person can do this call from the console."
    ),
    "approvals.never_assistant_floor": (
        "The built-in assistant does not do this on its own, whatever the approval policy says."
    ),
    "approvals.never_assistant_floor.hint": (
        "A person does it from the console, in their own session. This limit is not configurable."
    ),
    "approvals.central_missing": "This needs a second person's approval on the central.",
    "approvals.central_missing.hint": (
        "Ask for it on the central and retry through it once it is approved."
    ),
    # -- The GitHub access a central leases to a server, and what an ended one looks like ----
    "sources.lease_expired_quiet": (
        "The GitHub access that {central} leased to this server for {repository} ended at "
        "{ended_at}, and {central} has not called since {last_call}"
    ),
    "sources.lease_expired_quiet.hint": (
        "Anything that starts on this server and reads {repository} (a scheduled update, a "
        "preview) fails until {central} calls again and leases a new one: check that the central "
        "is running and reaches this server. A deploy key does not depend on the central; "
        "see: {command}"
    ),
    "sources.no_app": "This central has no GitHub App to lease access with",
    "sources.no_app.hint": (
        "Create it in the console (Integrations, GitHub) or with: noust github setup"
    ),
    "sources.delivery_not_retryable": (
        "That event is {state}, and only an event that was given up on can be handed over again"
    ),
    "sources.delivery_not_retryable.hint": (
        "A server that took the event is not sent it twice; one that is still waiting is tried "
        "again by itself."
    ),
    "sources.central_only": (
        "Only the central that manages this server can lease it access to GitHub"
    ),
    "sources.central_only.hint": (
        "The central makes and renews the lease itself; there is nothing to do on this server. "
        "To clone with a credential of this server's own, give the application a deploy key."
    ),
    "sources.node_unsupported": (
        "{node} runs a Noust that cannot hold the GitHub access this central leases"
    ),
    "sources.node_unsupported.hint": (
        "Update Noust on {node} to 4.1 or later; the access is leased within a minute of it."
    ),
    "sources.node_ceiling": (
        "{node} lets this central only read, so it cannot be leased access to GitHub"
    ),
    "sources.node_ceiling.hint": (
        "Leasing needs the deploy ceiling or higher. On {node}, as root: {command}"
    ),
    "sources.node_unreachable": "{node} could not be reached to lease it access to GitHub",
    "sources.node_unreachable.hint": (
        "It is tried again within a minute, and the access it holds ends on its own. Check it "
        "with: {command}"
    ),
    "sources.node_refused": "{node} would not take the access to GitHub: {reason}",
    "sources.node_refused.hint": (
        "The server's own words are beside this. It is tried again in a few minutes."
    ),
    "sources.webhook_unreachable": (
        "GitHub cannot reach this central, so a push to a repository its servers deploy deploys "
        "nothing"
    ),
    "sources.webhook_unreachable.hint": (
        "The servers it manages have no address GitHub could call: the App's webhook is this "
        "central's. On a server with a web server, give it a name of its own: {command}. Behind a "
        "proxy of your own, say where it answers: {config_command}"
    ),
    "sources.node_independent": (
        "{node} is independent, so this central hands it nothing from GitHub"
    ),
    "sources.node_independent.hint": (
        "Make it follow the fleet again and the access and the events of its repositories reach "
        "it. Until then it deploys from its own credentials."
    ),
    "sources.forward_gave_up": (
        "{node} did not take the {kind} of {repository} in {minutes} minutes, and the central "
        "gave up"
    ),
    "sources.forward_gave_up.hint": (
        "Nothing was deployed on {node} for it. Once it answers again, update the application "
        "there, or push again."
    ),
    "sources.forward_refused": "{node} would not take the {kind} of {repository}: {reason}",
    "sources.forward_refused.hint": (
        "The server's own words are beside this. Nothing was deployed on {node} for it."
    ),
    "sources.github_refused": "GitHub would not give a token for installation {installation}",
    "sources.github_refused.hint": (
        "GitHub's own words are beside this. If the App was removed or its permissions changed, "
        "accept the new permissions in the App's settings on GitHub, or install it again."
    ),
    "sources.no_installation": "No installation of the GitHub App reaches {repository}",
    "sources.no_installation.hint": (
        "Install the App on the account {owner} and let it read {repository}: {url}"
    ),
    "sources.not_reachable": "The GitHub App cannot read {repository}",
    "sources.not_reachable.hint": (
        "Add {repository} to the repositories the App's installation reaches: {url}"
    ),
    "sources.lease_expired": (
        "The GitHub access that {central} leased to this server for {repository} ended at "
        "{ended_at} and has not been renewed"
    ),
    "sources.lease_expired.hint": (
        "{central} last called at {last_call} and did not lease a new one: it may not reach "
        "GitHub, or its GitHub App no longer covers {repository}. Until it does, anything that "
        "starts on this server and reads {repository} fails. A deploy key does not depend on the "
        "central; see: {command}"
    ),
    # -- Noust DNS: what setting up a name server takes on, and how to delegate a domain to it ----
    "authdns.warning.availability": (
        "A name server is a service the whole internet depends on: if it is down, every name it "
        "serves is down"
    ),
    "authdns.warning.availability.hint": (
        "Run at least two, on servers in different networks, and keep their operating systems "
        "updated."
    ),
    "authdns.warning.amplification": (
        "A name server on the internet can be used to flood other people with traffic"
    ),
    "authdns.warning.amplification.hint": (
        "Noust DNS never recurses, limits how fast it answers one address and hands zone transfers "
        "only to the servers you name, which keeps it a poor tool for that. It still answers on "
        "port 53 for anyone, so keep it updated."
    ),
    "authdns.delegation.glue": (
        "At your registrar, register {hosts} as name servers with these addresses: {addresses}"
    ),
    "authdns.delegation.glue.hint": (
        "A name server inside the domain it serves can only be found through addresses the "
        "registrar itself holds (glue records). Your registrar may call them host records or "
        "child name servers."
    ),
    "authdns.delegation.nameservers": (
        "At your registrar, set the name servers of {zone} to {nameservers}"
    ),
    "authdns.delegation.nameservers.hint": (
        "Look for custom name servers or DNS delegation in the domain's settings. The change "
        "reaches resolvers after the registrar's TTL, often a few hours and at most two days."
    ),
    "authdns.delegation.ds": (
        "Once the name servers have changed, add this DS record to {zone} at your registrar: {ds}"
    ),
    "authdns.delegation.ds.hint": (
        "Enter the key tag, the algorithm, the digest type and the digest in the order your "
        "registrar's form asks for them. Adding the DS before the name servers changed makes "
        "resolvers that validate refuse the domain."
    ),
    "authdns.delegation.check": "Check that resolvers find your name servers",
    "authdns.delegation.check.hint": "Run: {command}",
    "authdns.delegation.one_server": "Only one name server answers for {zone}",
    "authdns.delegation.one_server.hint": (
        "If it is down, {zone} is down. Add a secondary on another server, in another network, "
        "and name it in the zone."
    ),
    "authdns.delegation.same_network": "{first} and {second} are in the same network",
    "authdns.delegation.same_network.hint": (
        "One outage there takes both. Put one of them in another network."
    ),
    "authdns.check.not_delegated": "Resolvers find {found} for {zone}, not your name servers",
    "authdns.check.not_delegated.hint": (
        "Change the name servers at your registrar and wait for its TTL to pass."
    ),
    "authdns.check.no_public_answer": (
        "No public resolver answered, so the delegation of {zone} could not be checked"
    ),
    "authdns.check.no_public_answer.hint": (
        "Check this server's outbound access to port 53 of the public resolvers."
    ),
    "authdns.check.silent": "{server} at {address} did not answer for {zone}",
    "authdns.check.silent.hint": (
        "Port 53 over UDP and TCP must be open to the internet on {address}, in the firewall and "
        "in your provider's panel."
    ),
    "authdns.check.not_authoritative": (
        "{server} at {address} answered, but not as the authority for {zone}"
    ),
    "authdns.check.not_authoritative.hint": (
        "The zone is not loaded there yet, or another program answers on port 53."
    ),
    "authdns.check.recurses": "{server} at {address} answers questions about other domains",
    "authdns.check.recurses.hint": (
        "A name server open to recursion can be used to attack others. Noust DNS never does "
        "this: another program is answering on that address."
    ),
    "authdns.check.out_of_sync": (
        "{server} serves serial {serial} of {zone} and {primary} serves {primary_serial}"
    ),
    "authdns.check.out_of_sync.hint": (
        "A secondary copies a zone a few seconds after the primary changes it. If this lasts, "
        "check that the primary can reach it on port 53."
    ),
    "authdns.check.ds_missing": "The parent zone has no DS record for {zone}, which is signed",
    "authdns.check.ds_missing.hint": (
        "Add it at your registrar, after the name servers have changed."
    ),
    "authdns.check.ds_mismatch": (
        "The DS record the parent zone holds for {zone} is not the one of this zone's key"
    ),
    "authdns.check.ds_mismatch.hint": ("Replace it at your registrar with the one in the steps."),
    "authdns.check.ds_dangling": (
        "The parent zone holds a DS record for {zone}, and the zone is not signed"
    ),
    "authdns.check.ds_dangling.hint": (
        "Resolvers that validate refuse the domain. Remove the DS at your registrar, or sign the "
        "zone."
    ),
    # -- A deployment that did not finish (noust.core.deploy_failures): the first line of the --
    # error a job and a deployment keep. What follows it (the probes, the journal, the package
    # manager's and the build's own output) is another program's words and is never a sentence.
    "deploy_failure.release_unhealthy": "Release {release} did not pass its health check",
    "deploy_failure.release_unhealthy_back": (
        "Release {release} did not pass its health check; release {previous} is active again"
    ),
    "deploy_failure.release_unhealthy_down": (
        "Release {release} did not pass its health check; release {previous} is active again "
        "but is not answering either"
    ),
    "deploy_failure.app_unhealthy": "{domain} did not pass its health check",
    "deploy_failure.rollback_unhealthy": (
        "{domain} did not pass its health check after the rollback"
    ),
    "deploy_failure.stack_unhealthy": "The update of {domain} did not pass its health check",
    "deploy_failure.stack_nothing_before": (
        "The update of {domain} did not pass its health check; nothing was running before it, "
        "so nothing was put back"
    ),
    "deploy_failure.stack_not_restored": (
        "The update of {domain} did not pass its health check; what was serving could not be "
        "put back entirely"
    ),
    "deploy_failure.stack_back": (
        "The update of {domain} did not pass its health check; the containers that were "
        "serving are running again"
    ),
    "deploy_failure.stack_back_down": (
        "The update of {domain} did not pass its health check; the previous containers are "
        "back but are not answering either"
    ),
    "deploy_failure.install_failed": "Dependency installation failed",
    "deploy_failure.install_timeout": (
        "Dependency installation did not finish within {seconds}s and was stopped"
    ),
    "deploy_failure.install_oom": "Dependency installation ran out of memory and was killed",
    "deploy_failure.build_failed": "Build failed",
    "deploy_failure.build_timeout": "Build did not finish within {seconds}s and was stopped",
    "deploy_failure.build_oom": "Build killed due to insufficient memory (exit code 137)",
    # -- What a background job is (noust.core.job_titles): one sentence for each type, and for the ----
    # types that are about an application, one for a job that does not know which. A client says
    # these in its language; the job's own English name is what a script has always read.
    "jobs.title.deploy": "Deploy {domain}",
    "jobs.title.deploy_any": "Deploy an application",
    "jobs.title.update": "Update {domain}",
    "jobs.title.update_any": "Update an application",
    "jobs.title.backup": "Back up {domain}",
    "jobs.title.backup_any": "Back up an application",
    "jobs.title.backup_database": "Back up the database {database}",
    "jobs.title.restore": "Restore a backup into {domain}",
    "jobs.title.restore_any": "Restore a backup",
    "jobs.title.rollback": "Roll back {domain}",
    "jobs.title.rollback_any": "Roll back an application",
    "jobs.title.push": "Send a backup to {destination}",
    "jobs.title.push_any": "Send a backup to its destination",
    "jobs.title.cert_create": "Get a certificate for {domain}",
    "jobs.title.cert_create_any": "Get a certificate",
    "jobs.title.cert_acme_account": "Register the ACME account",
    "jobs.title.cert_renew": "Renew the certificate of {domain}",
    "jobs.title.cert_renew_all": "Renew the certificates that are due",
    "jobs.title.service_action": "Restart services",
    "jobs.title.site_status_page_publish": "Publish the status page at {domain}",
    "jobs.title.site_status_page_unpublish": "Unpublish the status page",
    "jobs.title.site_console_expose": "Publish the console at {domain}",
    "jobs.title.site_console_unexpose": "Unpublish the console",
    "jobs.title.site_webserver_move": "Move the sites to {webserver}",
    "jobs.title.site_action": "Change a site",
    "jobs.title.delete": "Delete {domain}",
    "jobs.title.delete_any": "Delete an application",
    "jobs.title.migrate": "Move {domain} onto the release layout",
    "jobs.title.migrate_any": "Move an application onto the release layout",
    "jobs.title.zero_downtime": "Change zero-downtime activation for {domain}",
    "jobs.title.zero_downtime_any": "Change zero-downtime activation",
    "jobs.title.sandbox_test": "Try {domain} in the build sandbox",
    "jobs.title.sandbox_test_any": "Try an application in the build sandbox",
    "jobs.title.identity_migrate": "Give {domain} its own system account",
    "jobs.title.identity_migrate_any": "Give an application its own system account",
    "jobs.title.cloudflared_install": "Install cloudflared",
    "jobs.title.hardening": "Change the sandbox of {domain}",
    "jobs.title.hardening_any": "Change the sandbox of an application",
    "jobs.title.tuning": "Tune {domain}",
    "jobs.title.tuning_any": "Tune an application",
    "jobs.title.disk": "Measure the disk use of {domain}",
    "jobs.title.disk_any": "Measure the disk use of an application",
    "jobs.title.replicas": "Change the copies of {domain}",
    "jobs.title.replicas_any": "Change the copies of an application",
    "jobs.title.os_refresh": "Refresh the package lists",
    "jobs.title.os_update": "Update the system",
    "jobs.title.cleanup": "Clean up the server",
    "jobs.title.swap_create": "Create a swap file",
    "jobs.title.swap_remove": "Remove the swap file",
    "jobs.title.swap": "Change the swap file",
    "jobs.title.disk_scan": "Measure what takes disk space",
    "jobs.title.server_action_dns_install": "Install Knot DNS",
    "jobs.title.server_action_dns_setup": "Set up Noust DNS as a {role}",
    # An install or a removal from the Software page: the component is the registry's id, which the console says by name.
    "jobs.title.server_action_software_install": "Install {component}",
    "jobs.title.server_action_software_remove": "Remove {component}",
    "jobs.title.server_action": "Run a server task",
    "jobs.title.server_security": "Run a security task",
    "jobs.title.database_of_app": "Work on a database of {domain}",
    "jobs.title.database": "Run a database task",
    "jobs.title.fleet": "Run an action across the fleet",
    "jobs.title.node_enroll": "Enroll {node}",
    "jobs.title.node_enroll_any": "Enroll a server",
    "jobs.title.node_provision": "Create the server {node}",
    "jobs.title.node_provision_any": "Create a server",
    "jobs.title.self_update": "Update Noust",
    "jobs.title.app_exec": "Run a command in {domain}",
    "jobs.title.app_exec_any": "Run a command in an application",
    "jobs.title.manifest": "Apply a manifest",
    "jobs.title.custom_of_app": "Run a task for {domain}",
    "jobs.title.custom": "Run a task",
    # -- What the process monitor noticed about a process (noust.monitor.signals) ---------------
    # The numbers are values, written as the monitor rounds them (one decimal).
    "monitor.observation.name_pattern": (
        "Executable name starts with '{prefix}', a name used by known cryptomining and botnet "
        "malware. This is a note, not a verdict: identify the binary before acting on it."
    ),
    "monitor.observation.resource_usage": (
        "Sustained resource usage: CPU {cpu}% (threshold {cpu_threshold}%), memory {memory}% "
        "(threshold {memory_threshold}%)."
    ),
    # -- What runs on a request and is not a job (noust.web.operations): the closed list the ----
    # server announces as the `operation` event, said with the subject it names as `target`.
    "operations.app_start": "Start {target}",
    "operations.app_stop": "Stop {target}",
    "operations.app_restart": "Restart {target}",
    "operations.service_start": "Start the service {target}",
    "operations.service_stop": "Stop the service {target}",
    "operations.service_restart": "Restart the service {target}",
    "operations.engine_start": "Start the database engine {target}",
    "operations.engine_stop": "Stop the database engine {target}",
    "operations.engine_restart": "Restart the database engine {target}",
    "operations.cron_run": "Run the scheduled task {target}",
    "operations.backup_verify": "Verify the backup {target}",
    "operations.monitor_install": "Install the monitor",
    "operations.monitor_scan": "Scan the server with the monitor",
    "operations.probe_check": "Check the probe {target}",
    "operations.node_test": "Test the connection to {target}",
    "operations.waf_install": "Install the web application firewall",
    "operations.compose_import": "Import a Compose project",
    "operations.env_sync": "Sync the environment of {target}",
    "operations.app_move": "Move {target} to another project",
    "operations.build_cache_clear": "Clear the build cache of {target}",
    "operations.build_apply": "Apply the build settings of {target}",
    "operations.power_reboot": "Restart the server",
    "operations.power_shutdown": "Shut the server down",
    "operations.sites_reload": "Reload the web server's sites",
    "operations.app_apply": "Apply a declaration to {target}",
    "operations.fleet_settings_apply": "Apply the fleet's settings",
    "operations.encryption_enable": "Turn on backup encryption",
    "operations.encryption_rotate": "Rotate the backup encryption key",
    # -- The server's software (noust.managers.server.components): what Noust uses each piece for, --
    # and why one is not removed (item 118). A removal is refused with one of the sentences of
    # ``software.refused``; a piece that is never removed says why in its own ``.never``.
    "software.noust.purpose": "Noust itself, with the Python libraries it is built on",
    "software.noust.never": (
        "Removing it would take Noust, and the console you are using, off this server"
    ),
    "software.systemd.purpose": (
        "The service manager every application, site and unit of Noust runs under"
    ),
    "software.systemd.never": "Everything on this server, Noust included, runs under it",
    "software.sshd.purpose": "The SSH server: how you, and a central, reach this machine",
    "software.sshd.never": "Removing it would lock you out of this machine",
    "software.firewall.purpose": (
        "The firewall Noust opens and closes ports through, for published ports and for the "
        "databases it exposes"
    ),
    "software.firewall.never": (
        "Noust opens and closes ports through it, and it is what keeps the server closed"
    ),
    "software.git.purpose": "Fetches the source of every application that deploys from a repository",
    "software.git.never": "Every deployment from a repository needs it",
    "software.curl.purpose": (
        "Downloads the signing keys and the installers Noust verifies before it trusts them"
    ),
    "software.curl.never": "Noust downloads the keys and the installers it verifies with it",
    "software.gnupg.purpose": "Checks the signing key of every repository Noust adds",
    "software.gnupg.never": "Noust checks the signing key of every repository it adds with it",
    "software.nginx.purpose": "The web server that serves applications and ends their HTTPS",
    "software.apache.purpose": "The Apache web server, for the sites that run behind it",
    "software.certbot.purpose": "Gets and renews HTTPS certificates from Let's Encrypt and other authorities",
    "software.nodejs.purpose": "Builds and runs Node.js applications",
    "software.php.purpose": "PHP-FPM, which runs PHP applications",
    "software.docker.purpose": (
        "Runs container and Compose applications, and the database engines Noust runs in containers"
    ),
    "software.postgresql.purpose": "PostgreSQL, a database engine for applications",
    "software.mysql.purpose": "MySQL or MariaDB, a database engine for applications",
    "software.redis.purpose": "Redis or Valkey, a key-value store and cache for applications",
    "software.mongodb.purpose": "MongoDB, a document database for applications",
    "software.cloudflared.purpose": (
        "The connector a Cloudflare Tunnel runs through, to reach this server without opening a port"
    ),
    "software.nginx_stream_module.purpose": (
        "Lets nginx publish a TCP or UDP port, such as a database or a game server"
    ),
    "software.waf.purpose": "ModSecurity and the OWASP Core Rule Set: the web application firewall of a site",
    "software.knot.purpose": "Knot DNS, the name server of Noust's own DNS zones",
    "software.fail2ban.purpose": "Bans the addresses that guess passwords or probe the web server",
    "software.chrony.purpose": "Keeps the clock right by network time, which certificates and logs rely on",
    "software.auto_updates.purpose": "Installs the system's security updates by itself",
    "software.rclone.purpose": "Uploads backups to remote destinations",
    # -- Why Noust does not change a system's packages (noust.managers.server.host, software) --
    "host.updates_unsupported.transactional": (
        "This system installs packages through transactions and a reboot (transactional-update or an "
        "image-based system), so Noust only reports its state. Update it with its own tool."
    ),
    "host.updates_unsupported.no_manager": (
        "Noust drives apt, dnf and zypper, and none of them is installed here. Update this system "
        "with its own package manager."
    ),
    "software.hub": "This central is a hub: it has no software of its own",
    # -- Why a piece of software is not removed or installed here (noust.managers.server.software) --
    "software.refused.never": "{component} is never removed",
    "software.refused.not_installed": "{component} is not installed",
    "software.refused.dependents": (
        "{component} cannot be removed while something depends on it: {dependents}"
    ),
    "software.refused.dependents.hint": (
        "Stop using it first (remove or move what is listed), then remove it."
    ),
    "software.refused.takes_never": (
        "Removing {component} would also remove {other}, which is never removed"
    ),
    "software.refused.takes_never.hint": "Nothing was removed.",
    "software.refused.takes_in_use": (
        "Removing {component} would also remove {other}, which is in use: {dependents}"
    ),
    "software.refused.takes_in_use.hint": "Nothing was removed. Stop using {other} first.",
    "software.refused.cannot_tell": "Noust cannot tell what depends on {component}",
    "software.refused.cannot_tell.hint": (
        "{reason} Removing it without knowing could break what depends on it."
    ),
    "software.refused.unknown_origin": "Noust did not install {component}",
    "software.refused.unknown_origin.hint": (
        "Other things on the system may use it. Repeat the request confirming it to remove it "
        "anyway."
    ),
    # -- Publishing a TCP or UDP port: what nginx here lacks (noust.managers.stream_exposure) ----
    # Where a distribution builds the stream module into nginx there is no package to install, so
    # the fix is its own sentence and not an install command: a second code for the same problem.
    "streams.support.no_nginx": "nginx is not installed",
    "streams.support.no_nginx.hint": "Install it with: {command}",
    "streams.support.no_stream_module": "This nginx was built without the stream module",
    "streams.support.no_stream_module.hint": "Install the module with: {command}",
    "streams.support.no_stream_module_suse": "This nginx was built without the stream module",
    "streams.support.no_stream_module_suse.hint": (
        "openSUSE ships nginx with stream; install the nginx package from the distribution or "
        "from nginx.org."
    ),
    "streams.support.module_not_loaded": (
        "The stream module is built as a module and nothing loads it"
    ),
    "streams.support.module_not_loaded.hint": "Install the module with: {command}",
    "streams.support.module_not_loaded_suse": (
        "The stream module is built as a module and nothing loads it"
    ),
    "streams.support.module_not_loaded_suse.hint": "Add {line_command} at the top of nginx.conf.",
    # nginx's own words are the fix of this one (what `nginx -T` printed), so it has none here.
    "streams.support.config_unreadable": "nginx cannot read its own configuration",
    "streams.support.config_unparsable": "nginx's configuration is not readable: {reason}",
    "streams.support.foreign_block": (
        "nginx.conf already has a stream block that does not include Noust's ports"
    ),
    "streams.support.foreign_block.hint": (
        "Add this line inside it, then run the command again: {line_command}"
    ),
    "streams.support.no_stream_block": "nginx.conf has no stream block for Noust's ports",
    "streams.support.no_stream_block.hint": (
        "Add this at the top level of nginx.conf (beside http), then run the command again: "
        "{block_command}"
    ),
    # -- Publishing a TCP or UDP port: what a plan warns of, and what the firewall came to ------
    "streams.plan.nothing_listens": (
        "Nothing listens on {target} yet: visitors will be refused until the service is running"
    ),
    "streams.plan.open_to_everyone": "{protocol} {port} will be open to everyone",
    "streams.plan.open_to_everyone_without_login": (
        "{protocol} {port} will be open to everyone; a service without its own authentication "
        "should be restricted to known addresses"
    ),
    # One rule and several, because the plural of "rule" is not a suffix in every language.
    "streams.firewall.allowed_one": "{backend} now allows 1 rule for it",
    "streams.firewall.allowed_several": "{backend} now allows {count} rules for it",
    "streams.firewall.unchanged": "The firewall was not changed",
    "streams.firewall.unchanged_because": "The firewall was not changed: {note}",
    # -- Diagnose (noust.managers.diagnose): what each probe found, one sentence under its name ---
    # The evidence under a sentence is what the system printed and is never one of these. A probe
    # that is unmanaged says so in its own sentence (``..._unmanaged``) and a count has one form for
    # one and one for several, because neither is a suffix in every language.
    "diagnose.check.incomplete": "Could not complete this check",
    "diagnose.php_fpm.no_record": "No application record",
    "diagnose.php_fpm.ok": "The PHP-FPM pool answers ({service} {state})",
    "diagnose.php_fpm.pool_disabled": (
        "The PHP-FPM pool is disabled (stopped); start it with {command}."
    ),
    "diagnose.php_fpm.pool_missing": (
        "The PHP-FPM pool file {pool_file} is missing; redeploy with {command}."
    ),
    "diagnose.php_fpm.service_down": "{service}, which runs every PHP pool, is {state}.",
    "diagnose.php_fpm.config_refused": "PHP-FPM refuses its configuration; see {command} below.",
    "diagnose.php_fpm.no_answer": (
        "The PHP-FPM pool does not answer the health check; see PHP's errors below."
    ),
    "diagnose.containers.no_app": "No application recorded",
    "diagnose.containers.publishes_port": "The stack publishes a port: judged as a web below",
    "diagnose.containers.worker": "A worker: {summary}",
    "diagnose.containers.worker_with_port": (
        "A worker: {summary}; port {port} is recorded for it, and it publishes none. "
        "Clear it with: {command}"
    ),
    "diagnose.unit.skipped_php": (
        "PHP application: it runs in its PHP-FPM pool, checked under php_fpm, no unit"
    ),
    "diagnose.unit.skipped_static": "Static site: served directly by the web server, no unit",
    "diagnose.unit.missing": "No systemd unit found for {unit}",
    "diagnose.unit.active": "{unit_file} is active (running)",
    "diagnose.unit.active_unmanaged": "{unit_file} is active (running) (not managed by Noust)",
    "diagnose.unit.restarting": "{unit_file} is restarting ({restarts} restarts so far)",
    "diagnose.unit.restarting_unmanaged": (
        "{unit_file} is restarting (not managed by Noust) ({restarts} restarts so far)"
    ),
    "diagnose.unit.failed": "{unit_file} failed (Result={result})",
    "diagnose.unit.failed_unmanaged": "{unit_file} failed (not managed by Noust) (Result={result})",
    "diagnose.unit.docker_ok": "Docker keeps {domain} alive here, and says it is running",
    "diagnose.unit.docker_down": "Docker says {domain} is not running",
    "diagnose.docker.not_asked": (
        "Docker keeps this application alive here and judges its containers, which answer "
        "from their own network and not from this machine: there is nothing here to ask"
    ),
    "diagnose.unit.state": "{unit_file} is {active_state}/{sub_state}",
    "diagnose.unit.state_unmanaged": (
        "{unit_file} is {active_state}/{sub_state} (not managed by Noust)"
    ),
    "diagnose.port.skipped_php": (
        "PHP application: it runs in its PHP-FPM pool, checked under php_fpm, "
        "no backend port to check"
    ),
    "diagnose.port.skipped_static": (
        "Static site: served directly by the web server, no backend port to check"
    ),
    "diagnose.port.not_recorded": "No port recorded for this app",
    "diagnose.port.listening": "Port {port} is listening",
    "diagnose.port.listening_process": "Port {port} is listening ({processes})",
    "diagnose.port.elsewhere": (
        "The app listens on {actual_port}, not the recorded port {recorded_port}"
    ),
    "diagnose.port.silent": "Nothing is listening on port {port}",
    "diagnose.http_direct.no_port": "No backend port to probe directly",
    "diagnose.http_direct.unreachable": "Could not reach the app directly on port {port}",
    "diagnose.http_direct.status": "HTTP {status} from 127.0.0.1:{port}",
    "diagnose.http_nginx.unreachable": "Could not reach nginx for {domain}",
    "diagnose.http_nginx.status": "HTTP {status} from nginx for Host: {domain}",
    "diagnose.journal.skipped_php": (
        "PHP application: it runs in its PHP-FPM pool, checked under php_fpm, "
        "no unit to read logs from"
    ),
    "diagnose.journal.skipped_static": (
        "Static site: served directly by the web server, no unit to read logs from"
    ),
    "diagnose.journal.no_unit": "No unit named {unit} to read logs from",
    "diagnose.journal.unreadable": "Could not read the journal for {unit_file}",
    "diagnose.journal.empty": "No journal entries for {unit_file}",
    "diagnose.journal.lines_one": "Last journal line for {unit_file}",
    "diagnose.journal.lines_several": "Last {count} journal lines for {unit_file}",
    "diagnose.blue_green.off": "Not in zero-downtime mode",
    "diagnose.blue_green.no_instance": (
        "Zero-downtime mode is on but no instance is recorded as serving"
    ),
    "diagnose.blue_green.upstream_mismatch": (
        "nginx proxies to {upstream_port}, but {serving} serves on {port}"
    ),
    "diagnose.blue_green.upstream_none": "nginx proxies to no upstream, but {serving} serves on {port}",
    "diagnose.blue_green.leftover": (
        "{unit}.service still runs beside the instances; "
        "the next activation will refuse to start blue on port {port}"
    ),
    "diagnose.blue_green.serving": "{serving} serves on port {port}; {idle} is {idle_state}",
    "diagnose.blue_green.serving_release": (
        "{serving} serves release {release} on port {port}; {idle} is {idle_state}"
    ),
    "diagnose.blue_green.idle_failed": (
        "{serving} serves on port {port}; {idle} is {idle_state}; "
        "its last start failed, so {serving} kept serving"
    ),
    "diagnose.blue_green.idle_failed_release": (
        "{serving} serves release {release} on port {port}; {idle} is {idle_state}; "
        "its last start failed, so {serving} kept serving"
    ),
    "diagnose.nginx_log.unreadable": "Could not read {path}",
    "diagnose.nginx_log.clean": "No nginx error log lines mention this domain",
    "diagnose.nginx_log.lines_one": "1 nginx error log line mentions this domain or an upstream",
    "diagnose.nginx_log.lines_several": (
        "{count} nginx error log lines mention this domain or an upstream"
    ),
    "diagnose.certificate.missing": "TLS is enabled for {domain} but no certificate was found",
    "diagnose.certificate.none": "No certificate found for {domain}",
    "diagnose.certificate.no_expiry": "Could not read the expiry date for {label}",
    "diagnose.certificate.bad_expiry": "Unreadable expiry date for {label}",
    "diagnose.certificate.expired": "The certificate for {label} expired on {expiry}",
    "diagnose.certificate.expires_one": "The certificate for {label} expires in 1 day",
    "diagnose.certificate.expires_several": "The certificate for {label} expires in {days} days",
    "diagnose.certificate.valid_one": "The certificate for {label} is valid for 1 more day",
    "diagnose.certificate.valid_several": (
        "The certificate for {label} is valid for {days} more days"
    ),
    "diagnose.last_deployment.none": "No deployment recorded for this domain",
    "diagnose.last_deployment.cancelled": (
        "The last deployment was cancelled; what served before still serves"
    ),
    "diagnose.last_deployment.cancelled_by": (
        "The last deployment was cancelled by {actor}; what served before still serves"
    ),
    "diagnose.last_deployment.failed": "The last deployment failed",
    "diagnose.last_deployment.failed_with": "The last deployment failed: {error}",
    "diagnose.last_deployment.succeeded": "The last deployment succeeded",
    "diagnose.last_deployment.state": "The last deployment is {status}",
    "diagnose.oom.unreadable": "Could not read the kernel log",
    "diagnose.oom.none": "No OOM kills in the kernel log in the last 7 days",
    "diagnose.oom.found": "The kernel log shows OOM activity in the last 7 days",
    "diagnose.oom.found_no_cgroup_v2": (
        "The kernel log shows OOM activity in the last 7 days, and this server cannot say which "
        "application it was: it does not use cgroup v2, where the kernel counts kills by unit"
    ),
    "diagnose.oom.found_no_file": (
        "The kernel log shows OOM activity in the last 7 days, and this server cannot say which "
        "application it was: the unit's memory.events cannot be read"
    ),
    "diagnose.oom.killed_one": (
        "The kernel killed this application for running out of memory once since its unit started "
        "({since})"
    ),
    "diagnose.oom.killed_several": (
        "The kernel killed this application for running out of memory {count} times since its unit "
        "started ({since})"
    ),
    "diagnose.oom.unit_result": (
        "systemd records that the last run of this application's unit ended because the kernel "
        "killed it for running out of memory"
    ),
    "diagnose.oom.containers_killed": (
        "The kernel killed {containers} of this application for running out of memory: Docker "
        "records it in the last run of the container"
    ),
    "diagnose.disk.usage": "{free} free ({percent}% used) on the filesystem holding {path}",
    "diagnose.zero_downtime.could": "Its updates restart it in place; it could update without a cut",
    # What the checks add up to, the most likely cause (``probable_cause``). A pool's cause is the
    # sentence of its own check, so it has no entry here.
    "diagnose.cause.worker": "The containers of this stack are not healthy: {summary}. What they print is below.",
    "diagnose.cause.no_unit": (
        "No systemd unit found for {unit}; it has never been started or its unit was removed."
    ),
    "diagnose.cause.descriptors": (
        "The console ran out of file descriptors (Too many open files) while it was checking "
        "{domain}, so the checks it could not run say nothing about the application. Restart "
        "the console to free them: {command}"
    ),
    "diagnose.descriptors.exhausted": "The console ran out of file descriptors while checking",
    "diagnose.cause.oom": "Killed by the kernel for running out of memory (limit or machine).",
    "diagnose.cause.oom_limit": (
        "The kernel killed {domain} for running out of memory: its limit is {limit} and it used up "
        "to {peak}, so it needs more than it is allowed. Raise the limit with: {command}"
    ),
    "diagnose.cause.oom_machine": (
        "The kernel killed {domain} for running out of memory and it has no memory limit, so the "
        "server ran out of memory (it used up to {peak}). Free memory on the server, or give the "
        "application a limit it can keep to: {command}"
    ),
    "diagnose.cause.oom_unit": (
        "systemd records that the last run of {domain} ended because the kernel killed it for "
        "running out of memory. See its memory limit with: {command}"
    ),
    "diagnose.cause.oom_machine_no_peak": (
        "The kernel killed {domain} for running out of memory and it has no memory limit, so the "
        "server ran out of memory. Free memory on the server, or give the application a limit it "
        "can keep to: {command}"
    ),
    "diagnose.cause.oom_service_limit": (
        "The kernel killed {containers} of {domain} for running out of memory: its limit is "
        "{limit}, so it needs more than it is allowed. Raise the memory limit of that service in "
        "the compose file (mem_limit, or deploy.resources.limits.memory), then run: {command}"
    ),
    "diagnose.cause.oom_service_machine": (
        "The kernel killed {containers} of {domain} for running out of memory and it has no "
        "memory limit, so the server ran out of memory. Free memory on the server, or give the "
        "service a limit it can keep to in the compose file (mem_limit, or "
        "deploy.resources.limits.memory), then run: {command}"
    ),
    "diagnose.cause.crash_loop": (
        "The process exits with status {status} at start; see the last journal lines below."
    ),
    "diagnose.cause.docker_down": (
        "Docker says {domain} is not running: its containers are not serving."
    ),
    "diagnose.cause.unit_failed": (
        "The unit failed to start (Result={result}, exit status {status}); "
        "see the last journal lines below."
    ),
    "diagnose.cause.upstream_mismatch": (
        "nginx proxies {domain} to {upstream_port}, but the {serving} instance listens on {port}."
    ),
    "diagnose.cause.upstream_none": (
        "nginx proxies {domain} to no upstream, but the {serving} instance listens on {port}."
    ),
    "diagnose.cause.port_elsewhere": "Listening on {actual_port}, Noust routes to {recorded_port}.",
    "diagnose.cause.port_silent": "The process is running but not listening on port {port}.",
    "diagnose.cause.nginx_status": (
        "The app answers directly, but nginx returns {status} for {domain}; "
        "nginx cannot reach the app."
    ),
    "diagnose.cause.nginx_unreachable": (
        "The app answers directly, but nginx cannot connect ({error}) for {domain}; "
        "nginx cannot reach the app."
    ),
    "diagnose.cause.certificate_expired": "The TLS certificate for {domain} expired on {expiry}.",
    "diagnose.cause.worker_port": (
        "{domain} publishes no port, yet port {port} is recorded for it: clear it with {command}."
    ),
    "diagnose.cause.disk_full": "The disk holding the apps directory is {percent}% full.",
    # -- The Docker networks of a Compose stack (noust.managers.stack_networks): what is worth ------
    # knowing about each, read from Docker and never changed. Who else is on a network is said for
    # one container, for several and for many (the first five by name), because the verb and the
    # count do not follow one rule in every language.
    "networks.not_applicable": (
        "This application does not run in Docker, so it has no Docker network."
    ),
    "networks.finding.host": (
        "It is the host's own network: the containers have no network of their own."
    ),
    "networks.finding.default_bridge": (
        "It is Docker's default bridge: every container started without a network is on it, "
        "and they reach each other by address."
    ),
    "networks.finding.shared_one": "It is shared: {members} is on it too.",
    "networks.finding.shared_several": "It is shared: {members} are on it too.",
    "networks.finding.shared_many": "It is shared: {members} and {more} more are on it too.",
    "networks.finding.owned_by_another": "It belongs to the stack {owner}, which made it.",
    "networks.finding.made_elsewhere": (
        "Compose did not make it: it was made by hand or by another tool."
    ),
    "networks.finding.internal": "It is internal: containers on it cannot reach the outside.",
    # -- The engine's doctor (noust.core.docker.engine): which Docker there is, and what does not ---
    # fit in it. A fact says what is; a limit says what Noust cannot do with this Docker, and its fix.
    "docker.engine.version": "Docker {version}, speaking API {api}",
    "docker.compose.version": "Docker Compose {version}",
    "docker.engine.image_store": "Images are kept in the {store} image store ({driver})",
    "docker.engine.socket": (
        "Noust reaches Docker through {socket}, which belongs to {owner}:{group} ({mode})"
    ),
    "docker.engine.remote": "Noust reaches Docker at {host}, not through a socket of this machine",
    "docker.engine.rootless": (
        "This Docker runs without root: it belongs to one user, and so do the containers it makes"
    ),
    "docker.engine.missing": "Docker is not installed on this server",
    "docker.engine.missing.hint": "Install it from Server > Software, or run: {command}",
    "docker.engine.unreachable": "Docker is installed but its daemon does not answer: {reason}",
    "docker.engine.unreachable.hint": (
        "Start it with {command}, and check that the account Noust runs as may use {socket}."
    ),
    "docker.engine.too_old": (
        "Docker {version} speaks API {api}, and Noust needs API {minimum} or later"
    ),
    "docker.engine.too_old.hint": (
        "Update Docker. Noust asks the engine which API it speaks and works with every engine "
        "from API {minimum} on, the one of a NAS included."
    ),
    "docker.compose.missing": "Docker Compose v2 is not installed",
    "docker.compose.missing.hint": "Install the Compose plugin: {command}",
    "docker.compose.v1": (
        "Only Docker Compose 1 (docker-compose) is installed, and Noust needs Compose v2, which "
        "is 'docker compose'"
    ),
    "docker.compose.v1.hint": "Install Compose v2 as {url} explains.",
    "docker.compose.too_old": (
        "Docker Compose {version} cannot rehearse the adoption of a stack that already runs; "
        "{needed} or later can"
    ),
    "docker.compose.too_old.hint": (
        "Updating the Compose plugin is enough: deploying and updating work as they are."
    ),
    # -- What this Noust can do (noust.central.features): why a function is not offered here. The --
    # refusal of a hub is the sentence its guard has always said; the others name the one thing
    # of the machine that is missing. A missing Docker is said by the engine's doctor above.
    "features.hub_role": "{feature}: not available on this central, which is a hub",
    "features.hub_role.hint": (
        "A hub (central.role = hub) manages other servers and deploys nothing itself. "
        "Pick the server in the console, or run the command against a node. "
        "On a machine that should also deploy, set '{command}'; a container cannot, "
        "it has no nginx or systemd."
    ),
    # A hub told to deploy containers on the machine's Docker (central.deploy_here) does what
    # needs only Docker and is refused the rest in these words, which say what it does instead.
    "features.containers_only": (
        "{feature}: not available here, which deploys containers and nothing else"
    ),
    "features.containers_only.hint": (
        "This central deploys containers on its machine's Docker (central.deploy_here = "
        "containers). {feature} needs systemd or a web server on the machine, which a container "
        "does not have. Deploy it on a server of your fleet instead: pick the server in the "
        "console, or run the command against a node."
    ),
    # A function that is a hub's (the page that turns on deploying on the machine's Docker): a server has
    # nothing to turn on, because it deploys on its own machine without being asked.
    "features.hub_only": (
        "{feature}: only a central that is a hub has this, and this Noust is a server"
    ),
    "features.hub_only.hint": (
        "A server deploys on its own machine without being asked. Deploying on the machine's Docker "
        "is for a hub, the central in a container, which deploys nothing until it is told to."
    ),
    # A hub that has Docker's socket mounted and was not told to deploy here leaves the machine's
    # Docker alone: the socket is the first of the two things asked, and this is the second.
    "features.needs_deploy_here": (
        "{feature}: this central does not use its machine's Docker until it is told to"
    ),
    "features.needs_deploy_here.hint": (
        "Docker's socket is root on the machine, so a central that has it mounted still leaves what "
        "runs there alone until deploying here is turned on, outside the console: add "
        "NOUST_DEPLOY_HERE=containers to the central's environment (see the guide to deploying where "
        "the central runs), then recreate the container. The check on Deploy on this machine looks "
        "at Docker's version and changes nothing."
    ),
    "features.needs_systemd": "This machine does not run systemd",
    "features.needs_systemd.hint": (
        "Noust keeps services and timers with systemd, which a container, or a system that "
        "boots another way, does not have."
    ),
    "features.needs_host": (
        "This Noust runs in a container, so it sees the container and not the server"
    ),
    "features.needs_host.hint": (
        "The processes, the disks and the packages it could show are those of its own container, "
        "which are not the server's. Pick the server in the console to see its own."
    ),
    "features.needs_web_server": "There is no web server on this machine",
    "features.needs_web_server.hint": (
        "Noust writes its sites for nginx or Apache: install one from Server > Software."
    ),
    "features.needs_root": "Noust does not run as root on this machine",
    "features.needs_root.hint": (
        "Changing the system takes root, and Noust runs here as an account that cannot."
    ),
    "features.needs_package_manager": "This machine has no package manager Noust can drive",
    "features.needs_package_manager.hint": (
        "Noust lists and applies updates with apt, dnf or zypper, and none of them is here."
    ),
    "features.needs_journal": "This machine has no journal to read",
    "features.needs_journal.hint": (
        "Noust reads the system's log from journald (journalctl), which is not here."
    ),
    # -- Deploying where the central runs (noust.central.deploy_here): the check a NAS's central ---
    # makes before it is trusted with the machine's Docker. Each line says what is so, or what is
    # not and the change that fixes it; a system's own words (Docker's) are never paraphrased.
    "deploy_here.setting.on": "This central deploys containers on this machine's Docker",
    "deploy_here.setting.server": (
        "This Noust is a server: it deploys on this machine without being asked"
    ),
    "deploy_here.setting.off": "This central is not set to deploy on this machine",
    "deploy_here.setting.off.hint": (
        "Add {variable} to the environment of the central's container, beside Docker's socket, "
        "and recreate it. It is asked for there on purpose, and the console cannot do it for you."
    ),
    "deploy_here.socket.found": "Docker's socket is mounted at {socket}",
    "deploy_here.socket.missing": "There is no Docker socket at {socket}",
    "deploy_here.socket.missing.hint": (
        "Mount the machine's socket into the central: add {socket}:{socket} to the volumes of its "
        "compose file and recreate the container."
    ),
    "deploy_here.engine.ok": "Docker {version} answers, speaking API {api}, with Compose {compose}",
    "deploy_here.engine.no_client": "This image has no Docker client",
    "deploy_here.engine.no_client.hint": (
        "The central's image carries Docker's command line from 4.3 on: pull the current image "
        "and recreate the container."
    ),
    "deploy_here.group.ok": "Noust may use Docker's socket, which belongs to the group {group}",
    "deploy_here.group.denied": (
        "Noust runs as {user} and may not use Docker's socket, which belongs to the group "
        "{group} ({gid})"
    ),
    "deploy_here.group.denied.hint": (
        "Give the central's container that group: under its service in the compose file put "
        "group_add with {gid} as its entry, and recreate it. Find the number on the machine "
        "with: {command}"
    ),
    "deploy_here.unchecked.socket": "Not checked yet: Docker's socket cannot be used",
    "deploy_here.unchecked.docker": "Not checked yet: Docker does not answer",
    "deploy_here.folder.ok": "{folder} is the same folder inside this container and on the machine",
    "deploy_here.folder.missing_inside": "{folder} does not exist inside this container",
    "deploy_here.folder.missing_inside.hint": (
        "Mount the folder into the central at the path it has on the machine, {folder}:{folder}, "
        "and recreate the container."
    ),
    "deploy_here.folder.unwritable": "Noust cannot write in {folder}",
    "deploy_here.folder.unwritable.hint": (
        "Give the folder to the account the central runs as, on the machine: {command}"
    ),
    "deploy_here.folder.missing_outside": "Docker cannot find {folder} on the machine",
    "deploy_here.folder.missing_outside.hint": (
        "The folder exists inside this container under another path than it has outside, so what "
        "a stack keeps in it would land somewhere else. Mount it at the same path on both sides, "
        "{folder}:{folder}, and recreate the container."
    ),
    "deploy_here.folder.other": "{folder} is another folder on the machine than inside this container",
    "deploy_here.folder.other.hint": (
        "Something else is at {folder} on the machine. Mount the folder you mean at the same "
        "path inside the container, so that both sides name one folder."
    ),
    "deploy_here.folder.unverified": "Noust could not check {folder}: {reason}",
    "deploy_here.folder.unverified.hint": (
        "The check starts a small container, from an image the machine already has or one it "
        "pulls. What Docker said is above."
    ),
    # -- Files > Storage (noust.managers.server.storage): what a cleanup would do, one sentence ----
    # for each action, said before anything is deleted.
    "storage.effect.journal": (
        "Rotates the journal and deletes archived files beyond the limit. The active file is "
        "not touched."
    ),
    "storage.effect.pkg_cache": "Deletes the downloaded package files.",
    "storage.effect.docker_build_cache": (
        "Deletes build cache older than a week. The next build is slower for it."
    ),
    "storage.effect.docker_dangling_images": (
        "Deletes images that have no name and no container. Named images are kept, and so is "
        "every noust_previous image."
    ),
    "storage.effect.docker_image": (
        "Deletes the image {image}, without --force: Docker refuses if a container uses it."
    ),
    "storage.effect.releases": (
        "Deletes the releases each application keeps beyond its own limit. The active release "
        "and the one a rollback goes to always stay."
    ),
    # -- Files > Storage: why a scheduled cleanup did nothing. The history keeps these as text, so ---
    # a row written before the codes read back as the sentence it is (``read_back``).
    "storage.run.policy_off": "the cleanup policy is switched off",
    "storage.run.below_threshold": (
        "{mount} is {percent}% full, below the {threshold}% the policy waits for"
    ),
    # -- Files > Swap (noust.managers.server.swap): why a swap file cannot be made, and what to know --
    "swap.unsupported_container": (
        "This is a container ({container}), where swap belongs to the host: swapon is refused "
        "inside it."
    ),
    "swap.cloud_init": (
        "cloud-init is configured with a swap: section, so it recreates the swap on every boot. "
        "Remove that section, or leave the swap to cloud-init."
    ),
    # -- Domains > Sites (noust.web.api.sites): what a site action did. The console tells a site ----
    # that came without HTTPS, or that its web server would not load, from one that came well by
    # these codes: ``sites.created.without_tls``, ``sites.created.without_tls_because`` and
    # ``sites.created.not_loaded`` are the three that are a warning and not a success.
    "sites.created.with_ssl": "Site created with SSL: {domain}.",
    "sites.created.reload": "Site created: {domain}. Reload {webserver} to serve it.",
    "sites.created.without_tls": "Site created: {domain}. TLS was requested but not enabled.",
    "sites.created.without_tls_because": (
        "Site created: {domain}. TLS was requested but not enabled: {error}."
    ),
    "sites.created.not_loaded": "Site created: {domain}, but {webserver} did not load it: {error}",
    "sites.config_updated": "Configuration updated for {domain}. Reload {webserver} to apply it.",
    "sites.enabled": "Site enabled: {domain}",
    "sites.disabled": "Site disabled: {domain}",
    "sites.deleted": "Site deleted: {domain}",
    "sites.reloaded": "{webserver} reloaded",
    # -- The new-application wizard (noust.deployers.inspect): what Noust found in a source -----
    # The verdict, and what to do about it. A source nothing recognised is refused with one of the
    # ``inspect.*`` sentences and its fix (the entry that ends in .hint); a source that was
    # recognised and that this server cannot build yet has its fix as a sentence of its own,
    # because the fix is the deployer's.
    "inspect.can_deploy": "Noust can deploy this as {type}.",
    "inspect.can_deploy_also": (
        "Noust can deploy this as {type}. It also looks like {others}; choose that type instead "
        "to deploy it that way."
    ),
    "inspect.container_dockerfile": (
        "Noust can deploy this as a container, built from its Dockerfile."
    ),
    "inspect.container_dockerfile_also": (
        "Noust can deploy this as a container, built from its Dockerfile. It also looks like "
        "{others}; choose that type instead to deploy it that way."
    ),
    "inspect.container_railpack": (
        "Noust can deploy this as a container, built by Railpack: it has no Dockerfile."
    ),
    "inspect.container_railpack_also": (
        "Noust can deploy this as a container, built by Railpack: it has no Dockerfile. It also "
        "looks like {others}; choose that type instead to deploy it that way."
    ),
    # -- How an application runs (noust.deployers.how_it_runs): the two forms, which one Noust
    # proposes and why, and why the other cannot be. ``why.*`` is the reason of the proposal, whole
    # sentences because the word order is not the same in both languages; ``container.*`` and
    # ``server.*`` are the reasons a form cannot be, each with its fix. The reasons the machine gives
    # (no Docker, no web server) are the sentences of ``docker.*`` and ``features.*``.
    "how_it_runs.why.server_dockerfile": (
        "Noust proposes running it directly on the server: it is a {type} project and starts "
        "with its own command. It has a Dockerfile, so it can also run in a container."
    ),
    "how_it_runs.why.server_railpack": (
        "Noust proposes running it directly on the server: it is a {type} project and starts "
        "with its own command. Railpack is installed here, so it can also run in a container, "
        "built without a Dockerfile."
    ),
    "how_it_runs.why.server_only": (
        "Noust proposes running it directly on the server: it is a {type} project and starts "
        "with its own command."
    ),
    "how_it_runs.why.container_dockerfile": (
        "Noust proposes a container: the repository brings its Dockerfile, which says how it is "
        "built and started. It can also be built and started directly on the server ({type})."
    ),
    "how_it_runs.why.container_only": (
        "Noust proposes a container: the repository brings its Dockerfile, which says how it is "
        "built and started, and nothing in it runs directly on the server."
    ),
    "how_it_runs.why.container_railpack": (
        "Noust proposes a container, built by Railpack: nothing in it runs directly on the server."
    ),
    "how_it_runs.why.container_machine": (
        "Noust proposes a container: this server cannot run it directly."
    ),
    "how_it_runs.why.compose": "A Compose file always runs in containers: that is its form.",
    "how_it_runs.why.docker_only": "This machine only runs applications in containers.",
    "how_it_runs.why.none": (
        "Neither way is possible on this machine now; what is in the way is said below."
    ),
    "how_it_runs.why.nothing_runs_here": (
        "Nothing in this repository runs on this machine: it deploys containers and nothing else, and "
        "the repository has no Dockerfile or Compose file to make one."
    ),
    "how_it_runs.why.nothing_runs_here.hint": (
        "Add a Dockerfile or a Compose file to the repository and deploy it again, or deploy an image "
        "from a registry."
    ),
    "how_it_runs.container.no_build": (
        "It cannot run in a container yet: the repository has no Dockerfile and Railpack is not "
        "installed on this server."
    ),
    "how_it_runs.container.no_build.hint": (
        "Add a Dockerfile to the repository, or install Railpack on this server ({command}), "
        "which builds without one."
    ),
    "how_it_runs.container.no_build_here": (
        "It cannot run as a container here: the repository has no Dockerfile, and what builds a "
        "container without one is not available on this machine."
    ),
    "how_it_runs.container.no_build_here.hint": (
        "Add a Dockerfile to the repository, or deploy an image from a registry or a Compose file."
    ),
    "how_it_runs.server.nothing_recognised": (
        "Nothing in it runs directly on the server: Noust does not recognise a program of its own "
        "in it."
    ),
    "inspect.missing_programs": "This is a {type} project, but this server does not have {programs}.",
    "inspect.install_toolchain": "Install the toolchain with: {command}. Then deploy it.",
    "inspect.install_deno": (
        "Install Deno 2 system-wide, where the build account can run it ({command}, or the "
        "installer of {url} with {env_command}). Then deploy it."
    ),
    "inspect.install_setup_init": "Install what it needs with {command}, then deploy it.",
    "inspect.dockerfile.unreadable": (
        "The repository has a {dockerfile}, but it could not be read as one."
    ),
    "inspect.dockerfile.unreadable.hint": (
        "Deploy it as a container: {command}. Check the {dockerfile} is a file, not a link, and "
        "is committed on this branch."
    ),
    "inspect.stack.no_program": (
        "This is a {stack} project ({marker}), but Noust found no program to run in it."
    ),
    "inspect.stack.no_program.hint": _CONTAINER_ROUTE,
    "inspect.stack.no_program_with_railpack": (
        "This is a {stack} project ({marker}), but Noust found no program to run in it."
    ),
    "inspect.stack.no_program_with_railpack.hint": _CONTAINER_ROUTE_RAILPACK,
    "inspect.stack.no_deployer": (
        "This is a {stack} project ({marker}), and Noust cannot deploy {stack} projects by itself."
    ),
    "inspect.stack.no_deployer.hint": _CONTAINER_ROUTE,
    "inspect.stack.no_deployer_with_railpack": (
        "This is a {stack} project ({marker}), and Noust cannot deploy {stack} projects by itself."
    ),
    "inspect.stack.no_deployer_with_railpack.hint": _CONTAINER_ROUTE_RAILPACK,
    "inspect.dotnet.no_web_project": (
        "This is a .NET project ({marker}), but Noust found no web project to run in it."
    ),
    "inspect.dotnet.no_web_project.hint": _CONTAINER_ROUTE,
    "inspect.dotnet.no_web_project_with_railpack": (
        "This is a .NET project ({marker}), but Noust found no web project to run in it."
    ),
    "inspect.dotnet.no_web_project_with_railpack.hint": _CONTAINER_ROUTE_RAILPACK,
    "inspect.package_json.unreadable": "package.json cannot be read as JSON.",
    "inspect.package_json.unreadable.hint": "Fix package.json and inspect again ({error}).",
    "inspect.package_json.no_start": (
        "package.json has no start script, no main entry and no framework Noust recognises "
        "(Next.js, Vite, Nuxt, SvelteKit, Astro, Remix, Angular)."
    ),
    "inspect.package_json.no_start.hint": (
        'Add a start script to package.json ({example_command}) or a "main" entry, so Noust '
        "knows how to run it; or choose the type explicitly."
    ),
    "inspect.subprojects": ("Nothing Noust deploys at the root of the repository; found {found}."),
    "inspect.subprojects.hint": (
        "Noust deploys a repository from its root, or one application per project of it: a "
        "JavaScript monorepo (npm, Yarn, pnpm, Lerna, Nx or Turborepo workspaces) is read with "
        "'{detect_command}' and each application created with '{create_command}', on releases and "
        "watching only its own files. Otherwise deploy each project from a repository of its "
        "own, or add a compose.yaml at the root that builds them and deploy it as Docker Compose."
    ),
    "inspect.no_match": "Nothing in the repository matches an application type Noust deploys.",
    "inspect.no_match.hint": (
        "Noust recognises a project by the files at the root of the repository ({examples}, or a "
        "package.json with a start script). Check the branch, or choose a type explicitly "
        "instead of relying on auto-detection."
    ),
    # A Turborepo that is close to a monorepo and is not one: what it lacks, as one sentence for
    # each way of lacking it.
    "inspect.turbo.no_workspace_no_apps": (
        "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys: no "
        'workspace (pnpm-workspace.yaml, or "workspaces" in package.json); no app under apps/ '
        "has a package.json."
    ),
    "inspect.turbo.no_workspace_no_apps.hint": _TURBO_FIX,
    "inspect.turbo.no_workspace_one_app": (
        "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys: no "
        'workspace (pnpm-workspace.yaml, or "workspaces" in package.json); only apps/{app}/ '
        "has a package.json under apps/."
    ),
    "inspect.turbo.no_workspace_one_app.hint": _TURBO_FIX,
    "inspect.turbo.no_workspace": (
        "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys: no "
        'workspace (pnpm-workspace.yaml, or "workspaces" in package.json).'
    ),
    "inspect.turbo.no_workspace.hint": _TURBO_FIX,
    "inspect.turbo.no_apps": (
        "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys: no app "
        "under apps/ has a package.json."
    ),
    "inspect.turbo.no_apps.hint": _TURBO_FIX,
    "inspect.turbo.one_app": (
        "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys: only "
        "apps/{app}/ has a package.json under apps/."
    ),
    "inspect.turbo.one_app.hint": _TURBO_FIX,
    "inspect.turbo.other": "The repository uses Turborepo (turbo.json) but is not a monorepo Noust deploys.",
    "inspect.turbo.other.hint": _TURBO_FIX,
    # -- What a background job is doing (noust.web.jobs and the jobs of the application's pages): the ---
    # step it reports and the lines it leaves, one sentence each. A step that is a tool's own output,
    # or a phase a deployer names, is not one of these and travels as it came.
    "jobs.step.done": "Done",
    "jobs.step.complete": "Complete",
    "jobs.step.deploy.preparing": "Preparing deployment",
    "jobs.step.deploy.recipe": "Preparing the {recipe} recipe",
    "jobs.step.deploy.database": "Creating the {engine} database",
    "jobs.step.deploy.copying_data": "Copying the data",
    "jobs.step.deploy.deploying": "Deploying",
    "jobs.step.deploy.complete": "Deployment complete",
    "jobs.step.promote.complete": "Promotion complete",
    "jobs.step.update.complete": "Update complete",
    "jobs.step.update.unit_not_running": ("Restarted, but the unit is not running: check its logs"),
    "jobs.step.delete.complete": "Deletion complete",
    "jobs.step.migrate.planning": "Planning the migration",
    "jobs.step.migrate.moving": "Moving the tree onto releases",
    "jobs.step.migrate.complete": "Migration complete",
    "jobs.step.backup.creating": "Creating backup",
    "jobs.step.backup.complete": "Backup complete",
    "jobs.step.backup.uploading": "Uploading to {destination}",
    "jobs.step.backup.upload_complete": "Upload complete",
    "jobs.step.restore.restoring": "Restoring backup",
    "jobs.step.restore.downloading": "Downloading and restoring backup",
    "jobs.step.restore.complete": "Restore complete",
    "jobs.step.rollback.rolling_back": "Rolling back",
    "jobs.step.rollback.to_deployment": "Going back to deployment {deployment}",
    "jobs.step.rollback.complete": "Rollback complete",
    "jobs.step.pitr.recovering": "Point-in-time recovery: {action}",
    "jobs.step.engine.installing": "Installing {engine}",
    "jobs.step.engine.uninstalling": "Uninstalling {engine}",
    "jobs.step.certificate.requesting": "Requesting certificate",
    "jobs.step.certificate.serving": "Serving it",
    "jobs.step.certificate.created": "Certificate created",
    "jobs.step.exec.running": "Running a command in {domain}",
    "jobs.step.exec.finished": "Command finished",
    "jobs.step.renewal.renewing": "Renewing certificates",
    "jobs.step.renewal.complete": "Renewal complete",
    "jobs.step.renewal.none_due": "No certificate was due for renewal",
    "jobs.step.renewal.unreadable": (
        "certbot's certificate list could not be read, so which ones were renewed is unknown"
    ),
    "jobs.step.sandbox.building": "Building the current commit in the sandbox",
    "jobs.step.packages.installing": "Installing the system packages",
    "jobs.step.hardening.changing": "Changing the sandbox of the application's unit",
    "jobs.step.tuning.tuning": "Tuning the application's unit",
    "jobs.step.identity.moving": "Moving the application to its own account",
    "jobs.step.replicas.starting": "Starting the copies and asking each one if it answers",
    "jobs.step.zero_downtime.on": "Turning zero downtime on",
    "jobs.step.zero_downtime.off": "Turning zero downtime off",
    "jobs.step.staged.building": "Building without activating",
    "jobs.step.staged.built": "Built, waiting to be promoted",
    "jobs.step.staged.promoting": "Making the release serve",
    "jobs.step.staged.promoted": "Promoted",
    "jobs.step.bundle.building": "Building to ship",
    "jobs.step.bundle.packed": "Packed, waiting to be fetched",
    "jobs.step.bundle.receiving": "Receiving the release",
    "jobs.step.bundle.active": "Release active",
    "jobs.step.disk.measuring": "Measuring the application's directory",
    "jobs.step.disk.giving_limit": "Giving the limit to the kernel",
    "jobs.step.disk.taking_limit": "Taking the limit off the kernel",
    "jobs.step.clone.complete": "Clone complete",
    "jobs.step.import.complete": "Import complete",
    "jobs.step.domains.extending": "Extending the certificate to every domain",
    "jobs.step.domains.extended": "Certificate covers every domain",
    "jobs.step.domains.removing": "Removing the domain from the certificate",
    "jobs.step.domains.removed": "Certificate covers only the remaining domains",
    "jobs.step.domains.deleting": "Deleting the certificate of {name}",
    "jobs.step.domains.deleted": "The certificate is deleted",
    "jobs.step.domains.ordering": "Ordering the certificate of its own",
    "jobs.step.domains.giving_back": "Giving it back",
    "jobs.step.domains.in_place": "The certificate is in place",
    # -- The built-in assistant's provider (noust.core.assistant.client): what a model's server
    # can answer, and why a request to it was not made or not finished. A provider's own words
    # (``message``) are values, shown as they came.
    "assistant.provider.destination_refused": (
        "The assistant may not call {host}: it resolves to {address}, inside a private or "
        "internal network"
    ),
    "assistant.provider.destination_refused.hint": (
        "If the model really runs there, list the host in security.allow_private_hosts: that says "
        "this server may call it."
    ),
    "assistant.provider.never_a_provider": (
        "The assistant may not call {host}: it resolves to {address}, an address that is never a provider"
    ),
    "assistant.provider.never_a_provider.hint": (
        "Your consent does not reach link-local addresses, where a cloud's metadata service answers, nor the "
        "aliases of this machine. Use the address of the model's server on this machine or on your network."
    ),
    "assistant.provider.not_a_model": (
        "The assistant may not call {host}:{port}: that is a port of a service of this machine, not of a model"
    ),
    "assistant.provider.not_a_model.hint": (
        "Your consent is for a model's server. Start the model on another port of this machine, or on another "
        "machine of your network, and use that address."
    ),
    "assistant.provider.unresolved": "The name {host} did not resolve to any address",
    "assistant.provider.unresolved.hint": (
        "Check the spelling of the address and that this server's DNS can look it up."
    ),
    "assistant.provider.insecure_address": (
        "{host} would be reached over plain http://, which sends the key and what the assistant "
        "reads of this server unprotected"
    ),
    "assistant.provider.insecure_address.hint": (
        "Use an https:// address. A model on this machine or on your own network can use http:// "
        "once its host is listed in security.allow_private_hosts."
    ),
    "assistant.provider.bad_address": "{address} is not the base address of a provider",
    "assistant.provider.bad_address.hint": (
        "Give the address up to and including its version, such as https://api.example.org/v1, "
        "with no user name, password, query or fragment. The key is given apart."
    ),
    "assistant.provider.unreachable": "The provider at {host} could not be reached: {reason}",
    "assistant.provider.unreachable.hint": (
        "Check that the address and the port are right and that the model's server is running."
    ),
    "assistant.provider.timeout": "The provider did not answer within {seconds} seconds",
    "assistant.provider.timeout.hint": (
        "Try again. A model on a small machine can take longer than that to read a long "
        "conversation: a smaller or a faster one answers sooner."
    ),
    "assistant.provider.unauthorized": "The provider refused the key (HTTP {status}): {message}",
    "assistant.provider.unauthorized.hint": (
        "Check the key in the assistant's settings, and that it is allowed to use the model."
    ),
    "assistant.provider.not_found": (
        "The provider answered that something is not there (HTTP {status}): {message}"
    ),
    "assistant.provider.not_found.hint": (
        "Check the model's name and the address: it must end at the provider's version, such as "
        "/v1, and the model must be one the provider has."
    ),
    "assistant.provider.rate_limited": (
        "The provider is limiting how fast it answers (HTTP {status}) and went on doing so after "
        "{tries} tries"
    ),
    "assistant.provider.rate_limited.hint": (
        "Wait a little and ask again. The limits are set in the provider's own account."
    ),
    "assistant.provider.server_error": (
        "The provider failed (HTTP {status}) and went on failing after {tries} tries: {message}"
    ),
    "assistant.provider.server_error.hint": (
        "Try again later. If it stays, the provider's status page says why."
    ),
    "assistant.provider.rejected": "The provider rejected the request (HTTP {status}): {message}",
    "assistant.provider.rejected.hint": (
        "Its own words above say what it did not accept. A model that is not made to call tools "
        "is one reason: the probe says whether this one does."
    ),
    "assistant.provider.cut": "The provider cut its answer short",
    "assistant.provider.cut.hint": (
        "Try again. If it keeps happening with this model, the model's server may be running out "
        "of memory."
    ),
    "assistant.provider.bad_reply": "The provider's answer could not be read as Chat Completions",
    "assistant.provider.bad_reply.hint": (
        "Check that the address is that of a server that speaks the OpenAI-compatible protocol "
        "and ends at its version, such as /v1."
    ),
    "assistant.provider.cancelled": "The request to the provider was cancelled",
    "assistant.provider.too_large": "The provider's answer is larger than {megabytes} MB",
    "assistant.provider.too_large.hint": "Ask for less, or choose another model.",
    "assistant.provider.redirected": (
        "The provider answered with a redirect to {location}, which the assistant never follows"
    ),
    "assistant.provider.redirected.hint": (
        "Use the address it redirects to, if that is the right one."
    ),
    "assistant.provider.reported_error": (
        "The provider reported an error in the middle of its answer: {message}"
    ),
    # -- The built-in assistant's limits (noust.core.assistant.limits): which one was reached and
    # who changes it. A warning comes at 80 % of a limit and the stop at all of it.
    "assistant.limit.steps": "The assistant stopped after {limit} steps in one answer",
    "assistant.limit.steps.hint": (
        "Ask it to go on if it should. A person with the settings.manage permission can raise "
        "this limit in the assistant's settings."
    ),
    "assistant.limit.steps_near": (
        "The assistant has used {used} of the {limit} steps it may take in one answer"
    ),
    "assistant.limit.input_tokens": ("This conversation reached its limit of {limit} input tokens"),
    "assistant.limit.input_tokens.hint": (
        "Start a new conversation. A person with the settings.manage permission can raise this "
        "limit in the assistant's settings."
    ),
    "assistant.limit.input_tokens_near": (
        "This conversation has used {used} of its {limit} input tokens"
    ),
    "assistant.limit.conversation_spend": (
        "This conversation reached its spending limit of {limit} {currency}"
    ),
    "assistant.limit.conversation_spend.hint": (
        "Start a new conversation. A person with the settings.manage permission can raise this "
        "limit in the assistant's settings."
    ),
    "assistant.limit.conversation_spend_near": (
        "This conversation has spent {used} of its {limit} {currency}"
    ),
    "assistant.limit.month_spend": (
        "The assistant reached its spending limit for this month, {limit} {currency}"
    ),
    "assistant.limit.month_spend.hint": (
        "The month starts again on the first, UTC. A person with the settings.manage permission "
        "can raise this limit in the assistant's settings."
    ),
    "assistant.limit.month_spend_near": (
        "The assistant has spent {used} of its {limit} {currency} for this month"
    ),
    "assistant.limit.actions": (
        "The assistant already made {limit} changes in the last hour, the most it may"
    ),
    "assistant.limit.actions.hint": (
        "Wait a little, or make the change yourself. A person with the settings.manage "
        "permission can raise this limit in the assistant's settings."
    ),
    "assistant.limit.actions_near": (
        "The assistant has made {used} of the {limit} changes it may make in an hour"
    ),
    "assistant.limit.no_price": (
        "There is no price for the model {model}, so spending is not limited, only tokens"
    ),
    "assistant.limit.no_price.hint": (
        "Add its price per million tokens in the assistant's settings to get a spending limit."
    ),
    "assistant.limit.estimated": (
        "The provider does not report how many tokens it used, so they are estimated from the "
        "characters"
    ),
    # -- What the probe found of a provider (noust.core.assistant.probe).
    "assistant.probe.answers": "The provider at {host} answers",
    "assistant.probe.model_missing": (
        "The provider answers, but its list of models does not include {model}"
    ),
    "assistant.probe.model_missing.hint": (
        "Check the model's name against the provider's own list: the names it gives are the ones "
        "that work."
    ),
    "assistant.probe.tools_ok": (
        "The model {model} made the test call to a tool correctly, so the assistant can "
        "investigate with it"
    ),
    "assistant.probe.no_tools": (
        "The model {model} did not make the test call to a tool the way the protocol asks, so the "
        "assistant can explain what you show it but not investigate or act"
    ),
    "assistant.probe.no_tools.hint": (
        "Choose a model made to call tools (the provider's documentation says which), or a "
        "server that reads them: vLLM needs its tool-call parser switched on."
    ),
    "assistant.probe.memory_low": (
        "This machine has {memory_gb} GB of memory and no GPU: a model that runs on it will not "
        "have the room to investigate"
    ),
    "assistant.probe.memory_low.hint": (
        "Use a provider's API, or a machine on your network with a GPU or at least 16 GB. Noust "
        "does not promise how a model would run here."
    ),
    # -- The built-in assistant as a whole (noust.web.assistant, the API).
    "assistant.off": "The assistant was turned off, so what it was doing stopped",
    "assistant.off.hint": (
        "A person with the settings.manage permission turns it on again in the assistant's "
        "settings."
    ),
    "assistant.unavailable.off": "The assistant is off",
    "assistant.unavailable.off.hint": (
        "A person with the settings.manage permission can turn it on in the assistant's settings."
    ),
    "assistant.unavailable.permission": "Your role does not allow using the assistant",
    "assistant.unavailable.permission.hint": (
        "An administrator can give you a role that holds assistant.use."
    ),
    "assistant.unavailable.account": "The assistant acts for a person, and this is not an account",
    "assistant.unavailable.account.hint": "Sign in with your own account.",
    # -- What a proposal of the assistant may be, and what the person's browser did with one.
    "assistant.proposal.path_rewritten": "That path is not one a browser sends as it is written",
    "assistant.proposal.path_rewritten.hint": (
        "A path with a '..', a '.', a '//' or a backslash is rewritten before it is sent, so the "
        "call made would not be the one the proposal shows."
    ),
    "assistant.proposal.operation_mismatch": (
        "The proposal's path is not a call of the operation it is for"
    ),
    "assistant.proposal.operation_mismatch.hint": (
        "A proposal keeps the template of its operation, and its path has one part of a path for "
        "each parameter of it."
    ),
    "assistant.outcome.other_call": "The call that was made is not the call the proposal shows",
    "assistant.outcome.other_call.hint": (
        "The audit trail has {made} under this proposal's identifier, and the proposal is "
        "{shown}. Nothing is recorded as done."
    ),
    # -- A place that is for a person (the built-in assistant, the approval policy).
    "callers.person_only": "This is for a person: an access token cannot do it, whatever it holds",
    "callers.person_only.hint": "Sign in to the console with your own account.",
    # -- What the assistant read (noust.web.assistant.toolbox): one sentence for each thing it looked
    # at, in the past, for the list of "what it read" that the person keeps in view.
    "assistant.step.list_applications": "Read the list of applications",
    "assistant.step.get_application": "Read the state of {domain}",
    "assistant.step.application_logs": "Read the last lines of the journal of {domain}",
    "assistant.step.diagnose_application": "Read the diagnosis of {domain}",
    "assistant.step.list_environment_variables": (
        "Read the names of the variables of {domain}, without their values"
    ),
    "assistant.step.list_application_domains": "Read the domains of {domain}",
    "assistant.step.list_releases": "Read the releases of {domain}",
    "assistant.step.list_deployments": "Read the history of deployments",
    "assistant.step.get_deployment": "Read deployment {deployment_id}",
    "assistant.step.deployment_log": "Read the build log of deployment {deployment_id}",
    "assistant.step.list_jobs": "Read the recent jobs",
    "assistant.step.get_job": "Read job {job_id}",
    "assistant.step.job_log": "Read the log of job {job_id}",
    "assistant.step.list_backups": "Read the backups",
    "assistant.step.list_certificates": "Read the certificates",
    "assistant.step.list_teams": "Read the teams",
    "assistant.step.list_projects": "Read the projects",
    "assistant.step.server_health": "Read the health of the server",
    "assistant.step.fleet_servers": "Read the servers of the fleet",
    "assistant.step.fleet_apps": "Read the applications of every server",
    "assistant.step.fleet_certificates": "Read the certificates of every server",
    "assistant.step.fleet_backups": "Read the backups of every server",
    "assistant.step.fleet_updates": "Read which servers have updates",
    "assistant.step.search_docs": "Looked up the documentation: {query}",
    "assistant.step.find_operation": "Looked for the operation that does: {query}",
    "assistant.step.operation": "Made the read call {method} {path}",
    # -- What the assistant prepared or did (a title for a proposal), as an instruction.
    "assistant.act.deploy_application": "Update {domain}",
    "assistant.act.rollback_application": "Go back to a backup of {domain}",
    "assistant.act.activate_release": "Activate release {release_id} of {domain}",
    "assistant.act.cancel_job": "Cancel job {job_id}",
    "assistant.act.create_backup": "Back up {domain}",
    "assistant.act.restart_application": "Restart {domain}",
    "assistant.act.start_application": "Start {domain}",
    "assistant.act.stop_application": "Stop {domain}",
    "assistant.act.renew_certificate": "Renew the certificate of {domain}",
    "assistant.act.operation": "{summary} ({method} {path})",
    # -- Why a call is a proposal and of which class, or why it is done on its own.
    "assistant.proposal.why.policy_propose": (
        "Your approval policy: the assistant proposes what changes something here"
    ),
    "assistant.proposal.why.policy_alone": (
        "Your approval policy lets the assistant do this without asking"
    ),
    "assistant.proposal.why.needs_sudo": (
        "This asks you to confirm it is you (sudo mode), so you do it with your own session"
    ),
    "assistant.proposal.why.needs_second": (
        "This asks a second person to approve it, and you cannot be the second"
    ),
    "assistant.proposal.why.person_decides": (
        "This confirms something only a person confirms (a change of schema, a deploy past a "
        "freeze, or a freeze itself), so it asks even where your policy would let it be done alone"
    ),
    "assistant.proposal.why.foreign_value": (
        "It carries a value that is neither yours nor Noust's, so it asks even where your policy "
        "would let it be done alone"
    ),
    "assistant.proposal.why.read_outside": (
        "The assistant read text somebody else wrote in this conversation, so it asks even where "
        "your policy would let it be done alone"
    ),
    "assistant.proposal.why.actions_limit": (
        "The assistant reached its limit of changes for this hour, so it asks"
    ),
    # -- What the assistant was not offered, beside the sentences of the approval policy.
    "assistant.refused.secret_value": "The call carries a secret, and the assistant never handles secrets",
    "assistant.refused.secret_value.hint": (
        "Set it yourself in the console: the assistant does not see the value."
    ),
    "assistant.refused.not_offered": "This is not something the assistant is offered",
    "assistant.refused.not_offered.hint": "A person does it in the console.",
    # -- How a turn of the assistant ended when it did not end well.
    "assistant.turn.interrupted": "The server restarted before the assistant finished this answer",
    "assistant.turn.interrupted.hint": "Ask again: what it already read is not kept.",
    "assistant.turn.busy": "The assistant is answering as many people as it may at once",
    "assistant.turn.busy.hint": "Try again in a moment.",
    "assistant.turn.account_busy": "You already have {limit} answers being written",
    "assistant.turn.account_busy.hint": "Wait for one to end, or stop one, and ask again.",
    "assistant.turn.running": "This conversation is still answering",
    "assistant.turn.running.hint": "Wait for it to end, or cancel it.",
    "assistant.turn.failed": "The assistant could not finish this answer: {reason}",
    "assistant.turn.failed.hint": "Ask again. If it happens every time, the log of the console says why.",
    "assistant.turn.too_long": "This answer took longer than {minutes} minutes, so the assistant stopped",
    "assistant.turn.too_long.hint": "Ask again with a narrower question, or look at it by hand.",
    # -- What an operation would do, before it does it (noust.core.plans, noust.deployers.plans).
    # What would stop it: the reason is the operation's own sentence, said as it said it.
    "plans.credential_busy": "You already have {limit} plans being made",
    "plans.credential_busy.hint": "Wait for one to end and ask again.",
    "plans.blocked.refused": "It would be refused: {reason}",
    "plans.blocked.refused.hint": "{fix}",
    "plans.blocked.refused_plain": "It would be refused: {reason}",
    "plans.blocked.nothing_new": "{branch} has nothing new since {live}, which is live",
    "plans.blocked.nothing_new.hint": (
        "Updating with force rebuilds the same commit, which makes sense when the environment or "
        "the dependencies changed, or when the last build broke."
    ),
    "plans.blocked.busy": "{operation} is running on {domain} since {since}",
    "plans.blocked.busy.hint": "Wait for it to end, or look at it in the jobs, and ask again.",
    # What it will ask for when it is applied.
    "plans.confirm.frozen": "Deploys of {domain} are frozen until {until}: {reason}",
    "plans.confirm.frozen_open": "Deploys of {domain} are frozen until somebody lifts it: {reason}",
    "plans.confirm.schema_changed": (
        "Going back to {target} of {domain} passes {count} deployments that changed the database "
        "schema: {deployments}"
    ),
    "plans.confirm.schema_changed.hint": (
        "Noust puts the code back, never the database: the older code runs against the schema "
        "those deployments left. Restore the database from a backup first, or confirm that the "
        "older code works with the new schema."
    ),
    # What it would do, for whoever looks.
    "plans.update.release": (
        "Builds {domain} from {branch} as a new release and switches to it once it answers the "
        "startup check. The release that serves now stays on disk to go back to."
    ),
    "plans.update.in_place": (
        "Pulls {branch} into the directory {domain} runs from, rebuilds it there and restarts it "
        "behind the startup check. What was built before is replaced by the new build."
    ),
    "plans.update.exact": (
        "Deploys {what} of {domain} and switches to it once it answers the startup check."
    ),
    "plans.update.containers": (
        "Pulls the images of {domain} again and recreates the containers that changed, one "
        "startup check after the other."
    ),
    "plans.rollback.instant": (
        "Switches {domain} back to release {release}, which is already on disk, without building "
        "anything. If it does not answer the startup check, release {previous} serves again."
    ),
    "plans.rollback.rebuild": (
        "Builds commit {commit} of {domain} again where it runs and restarts it behind the "
        "startup check."
    ),
    "plans.rollback.unavailable": (
        "Going back to deployment {deployment} of {domain} is not possible now"
    ),
    "plans.rollback.snapshot": (
        "Restores the files of {domain} from backup {backup} after taking a safety backup, "
        "rebuilds it and restarts it behind the startup check."
    ),
    # What the plan found out by looking.
    "plans.found.upstream_new": (
        "{branch} has moved on: {domain} runs {live} and the repository is at {remote}"
    ),
    "plans.found.database_stays": (
        "The database does not go back: Noust puts code back and never data"
    ),
    "plans.found.serving_now": "Release {release} serves now",
    # What the plan does not know.
    "plans.unknown.build": (
        "Which install and build commands run, whether they pass and how long they take: they come "
        "from the repository's own files and scripts, which making a plan does not fetch or run"
    ),
    "plans.unknown.new_code": (
        "What the new code changes: whether it asks for new variables, runs a migration or alters "
        "the database schema is in code that has not been fetched"
    ),
    "plans.unknown.health": (
        "Whether the new version answers the startup check ({check}): it does not exist yet. If it "
        "does not, the version that serves now comes back"
    ),
    "plans.unknown.health_older": (
        "Whether the older version still answers the startup check ({check}) with what the "
        "application holds now. If it does not, the version that serves now comes back"
    ),
    "plans.unknown.rebuild": (
        "Whether building commit {commit} again passes: it is the repository's own script, and "
        "making a plan does not run it"
    ),
    "plans.unknown.readback": (
        "A plan does not keep what the operation records along the way, so a step that reads it "
        "back (a site that lists a name just added) is shown as it is now"
    ),
    "plans.unknown.stopped": (
        "The plan ends here: what follows depends on what the earlier steps would have produced. "
        "The operation said: {reason}"
    ),
    "plans.unknown.remote": (
        "Which commits would come in: the repository could not be asked in time ({reason})"
    ),
    "plans.limits.restart": (
        "Gives {domain} these limits (memory {memory}, CPU {cpu}, tasks {tasks}) by rewriting its "
        "unit and restarting it behind the startup check. If it does not answer under them, the "
        "old limits come back."
    ),
    "plans.limits.no_restart": (
        "Gives {domain} these limits (memory {memory}, CPU {cpu}, tasks {tasks}) by rewriting its "
        "unit. The processes that run now keep the limits they started with until it restarts."
    ),
    "plans.cert.renew": (
        "Asks the certificate authority to renew the certificate of {domain} with certbot, which "
        "does it only when it is near its expiry, and reloads the web server when it is renewed."
    ),
    "plans.cert.renew_forced": (
        "Asks the certificate authority to renew the certificate of {domain} with certbot even "
        "though it is not near its expiry, and reloads the web server when it is renewed."
    ),
    "plans.domain.add": (
        "Makes {domain} answer on {name} as well: it records the name, rewrites the site and "
        "reloads the web server. If the site serves TLS, extending the certificate is a job of "
        "its own."
    ),
    "plans.domain.remove": (
        "Stops {domain} answering on {name}: it rewrites the site and reloads the web server. The "
        "certificate is left alone and nothing is revoked."
    ),
    "plans.delete.app": "Deletes {domain}: its service, its site and its record go.",
    "plans.service.restart": (
        "Restarts {domain}: its service stops and starts again, so it may not answer for a few "
        "seconds."
    ),
    "plans.service.stop": (
        "Stops {domain}: it does not answer until somebody starts it again. Its files and data "
        "stay."
    ),
    "plans.service.start": "Starts the service of {domain}.",
    "plans.found.delete_files_kept": (
        "The directory of {domain} stays on disk: files are only removed when asked for"
    ),
    "plans.found.delete_certificate_kept": (
        "The certificate of {domain} stays: it is only removed when asked for"
    ),
    "plans.found.delete_volumes_kept": (
        "The Docker volumes of {domain} stay, with its data: they are only removed when asked for"
    ),
    "plans.found.delete_database_kept": (
        "The database {database} stays: a database is only dropped when asked for, and never when "
        "another application uses it"
    ),
    "plans.found.delete_database_dropped": "The database {database} is dropped after a last dump",
    "plans.unknown.health_limits": (
        "Whether the application answers the startup check ({check}) under the new limits. If it "
        "does not, the old limits come back"
    ),
    "plans.unknown.authority": (
        "Whether the certificate authority accepts the renewal of {domain}: it checks from the "
        "internet that the name points to this server, and a plan does not ask it"
    ),
    "plans.unknown.dns": (
        "Whether {name} points to this server: the DNS answers that, and the certificate "
        "authority needs it"
    ),
    "plans.unknown.service_health": (
        "Whether {domain} answers once it runs: nothing checks it afterwards, as an update does"
    ),
    "plans.docker.cleanup": (
        "Removes the {count} things that were chosen from the plan of the cleanup, each through the "
        "gate that judges whose it is once more. It touches nothing else."
    ),
    "plans.outside.dns_create": "Would create the {type} record {name} -> {content} in the zone {zone} at its DNS provider",
    "plans.outside.dns_update": "Would point the {type} record {name} at {content} in the zone {zone} at its DNS provider",
    "plans.outside.dns_delete": "Would delete the {type} record {name} in the zone {zone} at its DNS provider",
    "plans.outside.request": "Would send a {method} request to {host}",
    "plans.outside.notify": "Would send a notice through the {kind} channel {channel}",
    "plans.outside.cloud_create": "Would create the server {name} at {provider}",
    "plans.outside.cloud_delete": "Would delete the server {server} at {provider}",
    "rehearsal.remote.planned": "Dry run: {server} said above what {operation} would do; nothing was sent to change it",
    "rehearsal.remote.no_plan": "Dry run: {method} {path} was not sent to {server}, and that call has no plan to show instead",
    "rehearsal.remote.no_plan.hint": "Run it without --dry-run to apply it.",
    "rehearsal.remote.no_plan_on_server": "Dry run: {server} gave no plan for {operation} ({reason}), and nothing was sent to change it",
    "rehearsal.remote.no_plan_on_server.hint": "A server before 4.3 has no plans: update it, or run the command without --dry-run to apply it.",
    "rehearsal.withheld": "A rehearsal sends no change outside this server: the {method} request to {host} was not sent",
    "rehearsal.withheld.hint": "Run it without --dry-run, or apply the operation instead of its plan, to send it.",
    "plans.migrate.app": (
        "Moves {domain} onto releases: the unit is stopped while the tree moves, the first release "
        "({release}) is made from what is on disk, and the application must answer the health "
        "check on the new layout, or everything is put back."
    ),
    "plans.found.migrate_persistent": "{count} paths move to the shared directory and stay there",
    "plans.found.migrate_untracked": (
        "{count} files that git does not track stay in the first release only"
    ),
    "plans.found.migrate_warning": "{warning}",
    "plans.unknown.docker_owner": (
        "Whether something outside Noust waits for what goes: Noust judges whose each thing is, "
        "not who needs it"
    ),
    "plans.unknown.migrate_steps": (
        "The commands of the move are not simulated one by one: a rehearsal says what it would move "
        "and rewrite, and the startup check on the new layout is the one thing it cannot ask"
    ),
    "plans.unknown.probes_skipped": (
        "{count} looks at the server were not made because the plan ran out of time: what "
        "depends on them may differ"
    ),
}

#: The tables of sentences that live in a module of their own, by area, so that this one stays under
#: the size a module may have. Each is a ``SENTENCES`` dict, merged here: there is one catalog, one
#: test of it and one table the console is held to.
_FRAGMENTS = (
    server_text_shared,
    server_text_access,
    server_text_backups,
    server_text_changes,
    server_text_compose,
    server_text_deploy,
    server_text_fleet,
    server_text_install,
    server_text_machine,
    server_text_roles,
    server_text_signin,
)
for _fragment in _FRAGMENTS:
    _clash = CATALOG.keys() & _fragment.SENTENCES.keys()
    if _clash:
        raise ImportError(
            f"{_fragment.__name__} says what the catalog already says: {sorted(_clash)}"
        )
    CATALOG.update(_fragment.SENTENCES)


def _names_in(template: str | None) -> tuple[str, ...] | None:
    """
    Args:
        template: A catalog entry, or None.

    Returns:
        The values the entry is said with, sorted; None when there is no entry.
    """
    if template is None:
        return None
    return tuple(sorted({name for _, name, _, _ in string.Formatter().parse(template) if name}))


def values_of(code: str) -> set[str]:
    """
    Args:
        code: A sentence's code.

    Returns:
        The values it is said with: those of its text and of its fix.
    """
    names: set[str] = set()
    for key in (code, code + HINT_SUFFIX):
        names |= set(_names_in(CATALOG.get(key)) or ())
    return names


def is_command(name: str) -> bool:
    """
    Args:
        name: The name of a value a sentence takes.

    Returns:
        Whether the value is a command to run: ``command``, or a name that ends in ``_command``.
        The console shows such a value as it is, in mono, and never translates or breaks it.
    """
    return name == "command" or name.endswith("_command")


def commands_of(code: str) -> tuple[str, ...]:
    """
    Args:
        code: A sentence's code.

    Returns:
        The values of the sentence and of its fix that are commands, sorted.
    """
    return tuple(sorted(name for name in values_of(code) if is_command(name)))


def typescript_codes() -> str:
    """
    Returns:
        The table of sentences as the TypeScript module the console is held to
        (``panel/src/api/serverTextCodes.gen.ts``), byte for byte what the generator writes: for
        each sentence the values its text takes, the values its fix takes (null when it has
        none) and which of them are commands. The console's English and Spanish catalogs must
        have an entry for each, with the same values.
    """
    import json

    lines = []
    for code in sorted(CATALOG):
        if code.endswith(HINT_SUFFIX):
            continue
        text = _names_in(CATALOG[code])
        hint = _names_in(CATALOG.get(code + HINT_SUFFIX))
        lines.append(
            f"  {json.dumps(code)}: {{ "
            f"text: {json.dumps(list(text or ()))}, "
            f"hint: {json.dumps(None if hint is None else list(hint))}, "
            f"commands: {json.dumps(list(commands_of(code)))} }},"
        )
    body = "\n".join(lines)
    return (
        "// Generated by scripts/generate_server_text.py from src/noust/core/server_text.py.\n"
        "// Do not edit: change the sentence there and run the script.\n"
        "\n"
        "export interface ServerTextEntry {\n"
        "  /** The values the sentence is said with. */\n"
        "  readonly text: readonly string[];\n"
        "  /** The values its fix is said with; null when the sentence has no fix. */\n"
        "  readonly hint: readonly string[] | null;\n"
        "  /** The values that are commands: shown as they are, in mono. */\n"
        "  readonly commands: readonly string[];\n"
        "}\n"
        "\n"
        "/** Every sentence the server says with a code, with the values each takes. */\n"
        f"export const SERVER_TEXT = {{\n{body}\n}} as const satisfies Record<string, ServerTextEntry>;\n"
        "\n"
        "export type ServerTextCode = keyof typeof SERVER_TEXT;\n"
    )


@dataclass(frozen=True)
class ServerText:
    """
    One sentence of the server's, as a code and the values to put in it.

    It cannot be made for a code the catalog does not have, nor with values other than the ones
    the sentence takes: a wrong sentence is found by the test that builds it, not by an
    operator reading a blank.

    Attributes:
        code: The catalog key (``tunnels.store_sealed``), which the console translates.
        params: Values for the placeholders; text, numbers and flags only.
    """

    code: str
    params: Mapping[str, Param] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.code not in CATALOG:
            raise KeyError(f"{self.code}: there is no such sentence in noust.core.server_text")
        wanted, given = values_of(self.code), set(self.params)
        if wanted - given:
            raise ValueError(f"{self.code} needs {', '.join(sorted(wanted - given))}")
        if given - wanted:
            raise ValueError(f"{self.code} takes no {', '.join(sorted(given - wanted))}")
        for name, value in self.params.items():
            if not isinstance(value, str | int | float | bool):
                raise TypeError(f"{self.code}: {name} is {type(value).__name__}, not a plain value")

    @property
    def text(self) -> str:
        """The sentence in English."""
        return CATALOG[self.code].format(**self.params)

    @property
    def hint(self) -> str | None:
        """How to fix it in English, when the sentence has a fix."""
        template = CATALOG.get(self.code + HINT_SUFFIX)
        return template.format(**self.params) if template is not None else None

    def to_dict(self) -> dict[str, Any]:
        """
        Returns:
            The code and the values, which is all the console needs next to the text.
        """
        return {"code": self.code, "params": dict(self.params)}


def read_back(
    text: str | None, codes: Iterable[str], *, integers: Container[str] = ()
) -> ServerText | None:
    """
    Read a stored sentence back as the catalog sentence that made it.

    A job and a deployment keep an error as text, and the code it was said with is gone. The
    English text is the catalog entry with the values put in, so it reads back: the same
    sentence for an error recorded before the code existed as for one recorded now.

    Args:
        text: One line, as stored.
        codes: The sentences it may be, by code; the order is the order they are tried in.
        integers: The values that are numbers (``count``), which the console puts in as numbers.
            Every other value is one word, a name or an id with no space in it.

    Returns:
        The sentence the whole line is, or None when it is not one of them.
    """
    if not text:
        return None
    for code in codes:
        template = CATALOG[code]
        pattern = re.escape(template)
        for name in _names_in(template) or ():
            shape = r"\d+" if name in integers else r"\S+"
            pattern = pattern.replace(re.escape("{" + name + "}"), f"(?P<{name}>{shape})")
        found = re.fullmatch(pattern, text)
        if found is not None:
            return say(
                code,
                **{
                    name: int(value) if name in integers else value
                    for name, value in found.groupdict().items()
                },
            )
    return None


def say(code: str, **params: Param) -> ServerText:
    """
    Make a sentence.

    Args:
        code: Its catalog key.
        **params: The values its text and its fix are said with.

    Returns:
        The sentence.

    Raises:
        KeyError: When the catalog has no such code.
        ValueError: When a value is missing or one is not taken.
        TypeError: When a value is not text, a number or a flag.
    """
    return ServerText(code, params)
