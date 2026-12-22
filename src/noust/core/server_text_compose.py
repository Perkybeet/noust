# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The sentences the guard of a Compose stack says for the console to translate.

A table of :mod:`noust.core.server_text`, which merges it into its catalog: one sentence is its
entry here and a code to ask for it, and the console's own catalogs say it in Spanish. Each line
is what a compose file asks of the server (``{who}`` is ``service web`` or ``job migrate``); the
two errors at the end are what a deployment is refused with, with the lines in ``{lines}`` and the
way out in the fix. Kept apart so the catalog does not grow past the size a module may have."""

from __future__ import annotations

SENTENCES: dict[str, str] = {
    # -- A path the file names, judged by what Docker will mount ------------------------------------
    "compose_guard.mount_link": "{who} mounts {source} from this server, through the link {link} that leads to {target}, outside the application",
    "compose_guard.inside_written": "{who} is given {source}, which is inside {folder}, and {writer} can write {folder}: what Docker finds there when the container starts is whatever was left under that name, a link to any place of this server included. Mount {folder} read-only (:ro), or keep {source} outside it",
    "compose_guard.inside_written_now": "{who} is given {source}, which is inside {folder}, and {writer}, which is running now, can still write {folder}: what Docker finds there is whatever was left under that name, a link to any place of this server included. Stop the stack first, so that its containers are gone, and deploy it again",
    "compose_guard.mount_moved": "{who} runs with {source}, which is now a link to {target} in a folder that a container of the stack can write: what it has mounted is wherever that link led when it started, not the folder the stack names",
    "compose_guard.path_unresolved": "{who} names {source}, which cannot be followed to a place on this server (a loop of links, a directory that cannot be read or a name that is not a path): what it would give cannot be judged",
    "compose_guard.runtime_socket": "{who} mounts the socket of a container runtime ({source}): it can start a container with this server's root filesystem",
    "compose_guard.door_noust": "{who} names {source} in {key}: that is Noust's own configuration and secrets, which no stack may read",
    "compose_guard.door_contains_noust": "{who} names {source} in {key}: that contains {directory}, where Noust keeps its configuration and secrets, which no stack may read",
    "compose_guard.door_all_apps": "{who} names {source} in {key}: that contains every application's files, the other applications' included, which no stack may read",
    "compose_guard.door_other_app": "{who} names {source} in {key}: that is another application's files, which no stack may read",
    "compose_guard.door_outside": "{who} names {source} in {key}, outside the application: Docker would read a file of this server that is not part of the repository",
    "compose_guard.door_link": "{who} names {source} in {key}, through the link {link} that leads to {target}, outside the application",
    "compose_guard.remote_context": "{who} builds from {source}, which Docker would download from the network: nothing on this server checks where that goes",
    "compose_guard.remote_include": "the compose file includes {source}, which Compose would download from the network: nothing on this server checks where that goes",
    # -- What a service is given of the machine ------------------------------------------------------
    "compose_guard.devices": "{who} is given the host device {device}",
    "compose_guard.capabilities_machine": "{who} adds the capability {capability}, which gives it this server",
    "compose_guard.cgroup_parent": "{who} runs in the cgroup {parent} of this server, outside the limits Docker gives it",
    "compose_guard.runtime": "{who} runs with the runtime {runtime}, not Docker's own: what that does with the container is not what Docker's runtime does",
    "compose_guard.build_privileged": "{who} builds with elevated privileges (build.privileged): the build can reach this server",
    "compose_guard.build_host_network": "{who} builds on this server's own network (build.network: host)",
    "compose_guard.provider": "{who} runs the program {provider} of this server when the stack starts, outside any container",
    "compose_guard.api_socket": "{who} is given Docker's API socket (use_api_socket): it can start a container with this server's root filesystem",
    "compose_guard.hook_privileged": "{who} runs a command of {hook} with extended privileges (privileged): more than its container has, on this server",
    "compose_guard.build_entitlement": "{who} builds with the entitlement {entitlement}, which lets the build reach this server",
    "compose_guard.confinement_replaced": "{who} replaces its confinement with a profile of its own ({option}): a profile can allow everything the default one forbids",
    "compose_guard.gpus": "{who} is given the graphics cards or other devices of this server through their driver (gpus, or devices reserved in deploy)",
    "compose_guard.models": "{who} uses models that the model runner of this server serves ({models})",
    "compose_guard.model_flags": "{who} gives the model runner of this server flags of its own (runtime_flags): they are options of a program that runs on this server",
    "compose_guard.network_driver": "{who} uses the network driver {driver}, which is not isolated from this server's network cards (host, macvlan and ipvlan reach them) or is a plugin Noust does not know",
    "compose_guard.network_bridge": "{who} attaches the stack to the bridge {bridge} of this server, which the stack does not make",
    "compose_guard.volume_driver": "{who} uses the volume driver {driver}, a plugin Noust does not know: what its options name on this server cannot be judged",
    "compose_guard.unknown_key": "{who} uses {key}, and Noust does not know what that key gives the container: the compose file may be written for a newer Compose than this check",
    "compose_guard.door_unseen": "{who} names its {key} through a variable, and this Docker Compose does not say where that leads (it keeps no path of it): where it leads cannot be judged",
    "compose_guard.composition_not_a_file": "the compose file brings in {path} ({key}), which is not there or is not a file: what it brings in cannot be judged",
    "compose_guard.composition_unreadable": "the compose file brings in {path} ({key}), which Noust could not read as a compose document (it is not text, not valid YAML or not a mapping of keys): what it brings in cannot be judged",
    "compose_guard.composition_too_large": "the compose file brings in {path} ({key}), which is larger than 1 MiB: what it brings in cannot be judged",
    "compose_guard.composition_too_deep": "the compose file brings in {path} ({key}) from files nested too deep, or among too many files: what it brings in cannot be judged",
    # -- Whose each thing is ---------------------------------------------------------------------------
    "compose_guard.project_names": "the compose file names its own project {name} (name: or COMPOSE_PROJECT_NAME) and this application's is {project}: everything the stack makes is named after its project",
    "compose_guard.project_taken": "the compose file runs the stack as the project {name}, which belongs to {owner}: Compose would take over what that project has",
    "compose_guard.volume_taken": "{who} uses the volume {name}, which belongs to {owner}, not to this application",
    "compose_guard.network_taken": "{who} uses the network {name}, which belongs to {owner}, not to this application",
    "compose_guard.container_taken": "{who} names its container {name}, which belongs to {owner}, not to this application",
    "compose_guard.image_taken": "{who} runs the image {name}, which {owner} built: its code is not this application's to run",
    "compose_guard.external_volume": "{who} uses the volume {name}, which this stack does not make: it gives the stack whatever somebody else keeps there",
    "compose_guard.not_available": "{who} uses {name}, which is not available to this application",
    "compose_guard.found_volume": "{who} has the fixed name {name}, and this server already has a volume of that name that this stack did not make: Compose would use it, with what it holds",
    "compose_guard.found_network": "{who} has the fixed name {name}, and this server already has a network of that name that this stack did not make: it joins the stack to whatever else is on it",
    "compose_guard.volumes_left": "This server still keeps the volumes of an earlier application at {domain}",
    "compose_guard.volumes_left.hint": "A new application there would open them, and they are not its own. Use another domain, or ask whoever runs the server to remove the ones nothing needs: {command}",
    "compose_guard.external_network": "{who} uses the network {name}, which this stack does not make: it joins the stack to whatever else is on that network",
    "compose_guard.paths_unresolved": "the compose file names paths of this server through variables and Docker Compose could not resolve the stack ({problem}): where they lead cannot be judged",
    "compose_guard.preview_no_port": "A preview needs a port to publish the stack on",
    "compose_guard.preview_no_port.hint": "Previews are given one when they are created; this one has none recorded. Remove it and make it again.",
    "compose_guard.preview_copy_taken": "{name} is in the repository, so a preview cannot write its own compose file",
    "compose_guard.preview_copy_taken.hint": "Noust writes the compose file a preview runs beside the original, with this name. Rename or remove the file in the repository.",
    "compose_guard.preview_composed": "A preview cannot be made of a compose file that includes or extends another file: what the other file brings (its services, their ports, names and mounts) is not in the document Noust makes the preview's own",
    "compose_guard.preview_composed.hint": "Write the services in the compose file itself, or deploy this stack without previews.",
    "compose_guard.preview_unresolved": "{domain} was not started: a preview runs with its mounts taken from what Docker Compose resolves its compose file to with the preview's variables, and Compose could not resolve it ({problem})",
    "compose_guard.preview_unresolved.hint": "Give every variable the compose file uses a value for the preview (its variables are copied from its original's), then build it again: {command}",
    # -- Adopting a stack that already runs with what the guard refuses ---------------------------------
    "compose_guard.adopt_host_access": "Adopting {domain} puts under Noust a stack whose containers have what is on this server",
    "compose_guard.adopt_host_access.hint": "{lines}\n\nEach line above gives a container something of this server, and adopting the stack is equivalent to root: it is recorded as accepted, with who and when, as the compose exception of {domain}. If you still want it adopted: {command}",
    "compose_guard.host_access_changed": "What {domain} gives this server is no longer what you were shown, so nothing was accepted",
    "compose_guard.host_access_changed.hint": "These are the lines now:\n{lines}\n\nEach line gives a container something of this server, and adopting the stack is equivalent to root. Read them again: what is accepted is what is in front of you. If you still want it adopted: {command}",
    "compose_guard.adopted_host_access": "Recorded as accepted by {who}: the containers of {domain} keep what they have of this server ({count}). To take it back: {command}",
    # -- What adopting a stack says it found: what changes now, what the first update does, what is accepted ---
    # Said in the dialog of the Docker zone and in the wizard alike, so none points at a rehearsal that one of
    # them may not draw.
    "compose_adopt.no_repository": "{path} has no repository, so Noust fetches no code for it. Adopting changes nothing that runs now. The first update downloads the images the compose file names and recreates only the containers whose image or settings changed. To follow a repository instead, clone it in that folder and adopt the stack again with that repository as its source.",
    "compose_adopt.nothing_ran": "Nothing made from {file} has run yet, so there is nothing to keep as it is. Adopting registers the stack under the project name {project} and starts nothing; the first start creates everything the file describes.",
    "compose_adopt.nothing_ran_named": "Nothing made from {file} has run yet, so there is nothing to keep as it is. Adopting registers the stack under the project name its own file gives it and starts nothing; the first start creates everything the file describes.",
    # -- What adopting says of the checkout and of how the stack is reached --------------------------------
    "compose_adopt.dirty_checkout": "The checkout has changes to tracked files; the next update resets them to the branch (files git does not track, such as .env and data, are kept).",
    "compose_adopt.no_site": "No site in sites-available answers on {domain}; nothing serves it through the web server until one does.",
    "compose_adopt.site_not_enabled": "The site {site} is not enabled.",
    "compose_adopt.loopback_only": "It publishes its port on 127.0.0.1 only: it is reachable from the NAS itself and not from your network. Publish it on the network in your compose file, or reach it through a reverse proxy on the NAS.",
    "compose_adopt.restart_stopped": "{container} is stopped under the policy '{policy}': after the NAS restarts nothing starts it again, and without a unit of Noust's nothing else does.",
    "compose_adopt.restart_policy": "{container} has the restart policy '{policy}': after the NAS restarts nothing starts it again, and without a unit of Noust's nothing else does. Noust does not change your compose file; add restart: unless-stopped to the service.",
    # -- What a deployment is refused with -------------------------------------------------------------
    "compose_guard.asks_for_root": "{domain}'s compose file asks for root on this server",
    "compose_guard.asks_for_root.hint": "{lines}\n\nThe compose file comes from the repository and Docker runs it as root: what is listed above gives a container this server, and the stack did not run with it before. Remove it, or record why this stack needs it and deploy again: {command}",
    "docker.grants_unreadable": "Docker did not say what the containers of the stack were given",
    "docker.grants_unreadable.hint": "Check that the daemon runs: systemctl status docker",
    "compose_guard.cannot_tell_what_it_has": "Docker did not say what {domain}'s containers already have of this server",
    "compose_guard.cannot_tell_what_it_has.hint": "{lines}\n\nThe compose file asks for what a new stack is refused, and whether this stack already ran with it is read from its containers, which could not be asked. Check that Docker runs (systemctl status docker) and deploy again; or record why this stack needs it: {command}",
    "compose_guard.asks_for_what_no_stack_may": "{domain}'s compose file reaches what no stack may reach",
    "compose_guard.asks_for_what_no_stack_may.hint": "{lines}\n\nWhat belongs to another application or to Noust (its files, its volumes, its images, its project) is not for a stack to use, and no exception allows it. Remove it from the compose file.",
    # -- The start of a stack that was accepted with what it was given ----------------------------------
    "compose_gate.refused": "{domain} was not started: what its compose file resolves to now gives a container what the stack was not accepted with",
    "compose_gate.refused.hint": "{lines}\n\nSomething the stack reads changed since it was deployed: its .env, a file of its tree, an included file or a variable. Nothing was started or stopped. Deploy it again, which judges the change: {update_command}. Or record why it needs it: {command}",
    "compose_gate.cannot_tell": "{domain} was not started: what its compose file resolves to could not be judged",
    "compose_gate.cannot_tell.hint": "{problem}\n\nA start that cannot be judged does not happen. Fix what is said above and start it again, or deploy it again: {update_command}",
    "compose_gate.env_refused": "The environment of {domain} was not changed: with it the stack would be given what it was not accepted with",
    "compose_gate.env_refused.hint": "{lines}\n\nA variable can point a mount, a file or an option of the stack somewhere else, and the stack is started with the environment as it is written. Take the change out, or record why the stack needs it: {command}",
    # -- A stack Noust has not brought under the check of its start ---------------------------------------------
    "compose_gate.pending": "{domain}: Noust has not brought this stack under the check of its start yet (days waiting: {days})",
    "compose_gate.pending.hint": "{reason}. It starts as it always did, and Noust tries again by itself; or run: {command}",
    "compose_gate.will_recreate": "{domain}: its next update, reload or restart recreates {services}, though nothing in them changed",
    "compose_gate.will_recreate.hint": "The stack now starts from the model Noust judged instead of reading its files again, and this machine's Docker Compose tells the two apart once. The containers are created again from the same images and keep their volumes. To choose when, run in a quiet moment: {command}",
    # -- A stack that starts without the check of its start, and why ---------------------------------------
    "compose_gate.own": "{domain}: this stack starts without the check of its start: its unit is yours (it does not carry the '# Generated by Noust' line) and Noust writes nothing into a unit that is not its own. What Noust itself starts is judged all the same",
    "compose_gate.own.hint": "To have the check when systemd starts it too, put the line back and run: {command}",
    "compose_gate.overridden": "{domain}: this stack starts without the check of its start: an addition to its unit ({paths}) replaces what the unit runs ({directives}), and Noust never changes an addition of yours. What Noust itself starts is judged all the same",
    "compose_gate.overridden.hint": "Take out of that file the line that empties or reassigns {directives}, and run: {command}. Noust looks again by itself, and at once with: {retry_command}",
    "compose_gate.start_replaced": "{domain}: what this stack starts is not what Noust wrote and judged: an addition to its unit ({paths}) replaces {directives}, and Noust never changes an addition of yours. What Noust itself starts is judged all the same",
    "compose_gate.start_replaced.hint": "Take out of that file the line that empties, reassigns or adds to {directives}, and run: {command}. Noust looks again by itself, and at once with: {retry_command}",
    "compose_gate.edited": "{domain}: this stack does not start as Noust wrote it: its unit carries the '# Generated by Noust' line but its start is not the one Noust writes ({start}), so Noust puts no check in front of it. What Noust itself starts is judged all the same",
    "compose_gate.edited.hint": "Deploy the stack again, which writes its unit as Noust does, or make the unit yours by deleting its first line, which Noust then leaves alone. Then ask again with: {retry_command}",
    "compose_gate.unverified": "{domain}: Noust could not tell whether the check of its start runs before this stack starts: {reason}",
    "compose_gate.unverified.hint": "Until it can, Noust says nothing about the check of this stack. Look at what systemd runs with: {command}, and ask again with: {retry_command}",
}
