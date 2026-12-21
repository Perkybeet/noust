# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The sentences of the console's packages and of installing them, for the console to translate.

A table of :mod:`noust.core.server_text`, which merges it into its catalog: one sentence is its
entry here and a code to ask for it, and the console's own catalogs say it in Spanish."""

from __future__ import annotations

SENTENCES: dict[str, str] = {
    "web_stack.cannot_run": "The console's packages on this system cannot run it: {found}",
    "web_stack.cannot_run.hint": (
        "Noust keeps its own copy of them for a system like this, apart from the system's Python. "
        "As root, run 'noust web install': it needs the network and takes about a minute."
    ),
    "web_stack.not_ours": "{path} exists and Noust did not make it",
    "web_stack.not_ours.hint": (
        "Move it away, or remove it yourself if nothing needs it, and run 'noust web install' again."
    ),
    "web_stack.unsafe": "{path} could be changed by someone who is not root: {reason}",
    "web_stack.unsafe.hint": (
        "The console runs as root and imports what is in it, so it is not used. Remove it with "
        "'noust web install --remove-environment' and make it again with 'noust web install'."
    ),
    "web_stack.no_pip": "pip is not available to {python}, and the console's packages are installed with it",
    "web_stack.no_pip.hint": "Install it with: {command}. Then run 'noust web install' again.",
    "web_stack.build_failed": "The console's own packages could not be installed for {python}",
    "web_stack.build_failed.hint": (
        "Nothing was changed: the copy that was there, if any, is as it was. pip needs the network "
        "(PyPI, or the index its configuration names), and installs only the files this Noust lists "
        "with their hashes: a file with another hash, or a package that would have to be built, is "
        "refused. What pip said is below; run '{command}' again once it is fixed."
    ),
    "web_stack.no_list": (
        "This Noust carries no list of the console's packages for Python {python} on {machine}"
    ),
    "web_stack.no_list.hint": (
        "Noust installs its own copy only from the versions and hashes it carries, made for Python "
        "{pythons} on {machines}. Install the distribution's own packages of the console, or run "
        "Noust with one of those Pythons, and then run '{command}' again."
    ),
    "web_stack.not_the_list": (
        "pip finished, but what it left is not the list of this Noust: {found}"
    ),
    "web_stack.not_the_list.hint": (
        "Nothing was changed. A configuration of pip (pip.conf, a PIP_ variable) may have added "
        "or held back a package; run '{command}' again once it is removed."
    ),
    "web_stack.build_incomplete": "pip finished, but what it left is not enough: {found}",
    "web_stack.build_incomplete.hint": (
        "Nothing was changed. Run '{command}' again; if it repeats, run it with -v to see "
        "what pip does."
    ),
    "web_stack.busy": "The console's own packages are already being made by another run",
    "web_stack.busy.hint": (
        "Only one run changes them at a time. Wait for it to end (it takes a minute or two) and "
        "run '{command}' again if it is still needed."
    ),
    "web_stack.no_space": (
        "There is not enough free space in {path} to make a new copy of the console's packages: "
        "{free} MB free, {needed} MB needed"
    ),
    "web_stack.no_space.hint": (
        "Nothing was changed: the copy that was there still serves. Free some space (apt clean, "
        "old logs, images of Docker nobody uses) and run '{command}' again."
    ),
    "web_stack.probe_failed": "The console does not start with the packages that were just installed",
    "web_stack.probe_failed.hint": (
        "Nothing was changed: the copy that was there still serves. What the console said is "
        "below. The packages are the versions this Noust lists, so it should not happen: run "
        "'{command}' again, and if it repeats, report it with what is below."
    ),
    "web_stack.not_written": "The new copy of the console's packages could not be put in place: {reason}",
    "web_stack.not_written.hint": (
        "Nothing was changed: the copy that was there still serves. Fix what the reason says "
        "({path}) and run '{command}' again."
    ),
    "web_stack.no_generation": "{name} is not a copy of the console's packages that can be used",
    "web_stack.no_generation.hint": "Make a new one with 'noust web install --renew'.",
    "web_stack.restart_failed": (
        "The console did not come back on the renewed packages: the previous ones were put back "
        "and it was restarted on them"
    ),
    "web_stack.restart_failed.hint": (
        "The console runs on what it ran on before. What it said is below; the journal has the "
        "rest: journalctl -u {unit} -n 100. Run 'noust web install --renew' again once it is fixed."
    ),
    "web_stack.behind": (
        "The console runs on Noust's own copy of its packages, and the copy is not the list this "
        "Noust carries: {found}"
    ),
    "web_stack.behind_note": (
        "Each release of Noust carries the versions of the console's packages it was tried with, "
        "and their hashes; an update of Noust through Noust installs them, an update by the "
        "package manager alone does not. The renewal is built beside the copy in use and tried "
        "before it replaces it: the console keeps running meanwhile and starts using the new "
        "packages when it restarts."
    ),
    "web_stack.unlisted": "it was installed without a list of versions and hashes",
    "web_stack.stale": "Noust's own copy of the console's packages cannot be used: {detail}",
    "web_stack.stale.hint": "Make it again with 'noust web install'.",
    "web_stack.not_answering_status": (
        "{unit} listens on its port, but a request for the sign-in session is answered with {status}"
    ),
    "web_stack.not_answering_status.hint": (
        "A console on a system whose own web packages are too old does this: it runs and answers "
        "nothing. As root, run 'noust web install' to give it its own, then 'noust web enable' "
        "again. More: journalctl -u {unit} -n 100"
    ),
    "web_stack.not_answering_silent": (
        "{unit} listens on its port, but it does not answer a request for the sign-in session"
    ),
    "web_stack.not_answering_silent.hint": (
        "If it is only slow, wait and try again. If it repeats, the journal says why: "
        "journalctl -u {unit} -n 100. A console on a system whose own web packages are too old "
        "does this too: run 'noust web install' as root, then 'noust web enable' again."
    ),
    "web_stack.not_answering_refused": (
        "{unit} holds its port, but refuses the connection of a request for the sign-in session"
    ),
    "web_stack.not_answering_refused.hint": (
        "Something else may be listening there, or the console stopped just now. The journal says "
        "which: journalctl -u {unit} -n 100. Then run 'noust web enable' again."
    ),
    "web.token_file_failed": "The access key could not be written to {path}: {reason}",
    "web.token_file_failed.hint": (
        "The console is running with that key, and nobody has it. Run 'noust web enable "
        "--token-file {path}' again once the path can be written: it issues a new key."
    ),
    "doctor.web_stack.own_copy": (
        "The console runs on Noust's own copy of its packages, in {path}: this system's are too "
        "old ({found})"
    ),
    "doctor.web_stack.unneeded": (
        "Noust's own copy of the console's packages, in {path}, is not used: this system's are "
        "enough now"
    ),
}
