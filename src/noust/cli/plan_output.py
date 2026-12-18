# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``--plan``: what a command would do, printed (item 183).

``noust update SHOP --plan`` prints what the console's "See what it will do" shows for the same
operation, from the same function (:mod:`noust.deployers.plans`), and applies nothing. It is not
``--dry-run``: that runs the command with every change refused and prints the lines of what it skipped;
a plan is the commands in their order, the files and their diff, what the plan found out, what it does
not know and what applying it will ask for, in the one shape every plan has.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import click

from noust.core.plans.shape import PlanOut


def render(plan: PlanOut) -> str:
    """
    Say a plan in English, for a terminal.

    Args:
        plan: The plan.

    Returns:
        The text: the effect, the commands with their order, the files with their diff, what was found,
        what is not known, what it will ask and why it would be refused, each under a heading.
    """
    return render_api_plan(plan.to_dict())


def render_api_plan(plan: Mapping[str, Any]) -> str:
    """
    Say a plan as the API sends it, for a terminal: this server's, or another server's.

    A plan from another Noust is read in its own words (the ``text`` of each sentence), so a sentence
    this version does not know is still said.

    Args:
        plan: The plan's JSON (:meth:`~noust.core.plans.shape.PlanOut.to_dict`).

    Returns:
        The text :func:`render` describes.
    """
    lines = [_text(plan.get("effect")), ""]
    blocked = plan.get("blocked")
    if isinstance(blocked, Mapping):
        lines += [f"Refused now: {_text(blocked)}"]
        if blocked.get("hint"):
            lines += [f"  {blocked['hint']}"]
        lines += [""]
    commands = list(plan.get("commands") or [])
    if commands:
        lines += ["Commands, in this order:"]
        for number, command in enumerate(commands, start=1):
            if command.get("check"):
                seconds = command.get("seconds")
                note = f"  (a check, up to {seconds:g} s)" if seconds else "  (a check)"
            else:
                note = "  (only looks)" if command.get("probe") else ""
            lines += [f"  {number:>3}. {command.get('text', '')}{note}"]
        lines += [""]
    files = list(plan.get("files") or [])
    marks = {"add": "+", "del": "-", "same": " "}
    for item in files:
        target = f" -> {item['destination']}" if item.get("destination") else ""
        lines += [f"{item.get('change')} {item.get('path')}{target}"]
        if item.get("reason"):
            lines += [f"    (content not shown: {item['reason']})"]
        lines += [
            f"    {marks.get(line.get('kind'), ' ')} {line.get('text', '')}"
            for line in item.get("lines") or []
        ]
        if item.get("truncated"):
            lines += ["    ..."]
    if files:
        lines += [""]
    for heading, key in (
        ("What the plan found:", "findings"),
        ("What it does not know:", "unknown"),
    ):
        sentences = list(plan.get(key) or [])
        if sentences:
            lines += [heading, *[f"  - {_text(sentence)}" for sentence in sentences], ""]
    needs = plan.get("needs") or {}
    asks = [_text(item.get("sentence")) for item in needs.get("confirmations") or []]
    if needs.get("elevation"):
        asks.append("Sudo mode: the console asks you to confirm who you are.")
    if needs.get("approval"):
        asks.append("A second person has to approve it.")
    if asks:
        lines += ["Applying it will ask for:", *[f"  - {text}" for text in asks], ""]
    if plan.get("omitted"):
        lines += [f"({plan['omitted']} more commands or files are not listed.)"]
    return "\n".join(lines).rstrip() + "\n"


def _text(sentence: Any) -> str:
    """
    Args:
        sentence: A sentence as the API sends it (``{"code", "params", "text", "hint"}``).

    Returns:
        Its English text.
    """
    return str(sentence.get("text", "")) if isinstance(sentence, Mapping) else ""


def show(plan: PlanOut) -> None:
    """
    Print a plan.

    Args:
        plan: The plan.
    """
    click.echo(render(plan), nl=False)
