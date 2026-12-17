# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a recipe needs from this server, checked before anything is created.

A Coolify template carries its runtime inside its image, so its user never sees
one; a native product has to say. A recipe's needs are three kinds, each
checked by the code that already knows how:

- **tools**: what its deployer runs (Docker with the Compose plugin for a
  stack, Node and a package manager for a Node application, PHP-FPM for a PHP one), asked of
  :func:`noust.core.dependencies.check_deployment_ready`;
- **a runtime**: the language version the recipe pins in ``build.runtime``
  (``node@22``, ``python@3.12``, ``php@8.3``), asked of
  :class:`~noust.managers.runtimes.RuntimeManager`, which can also install it;
- **services**: the database engines it ``requires``, installed and running.

:func:`check_requirements` only looks. :func:`refuse_unmet` is the gate the
install passes before a database or a directory exists, so a server that cannot
run the recipe says so with every missing piece and the command for each,
instead of failing in the middle. With ``install`` it installs what Noust knows
how to install (a runtime, an engine, PHP) first; Docker and an operating system
package are never installed on its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from noust.core.dependencies import check_deployment_ready
from noust.core.exceptions import NoustError
from noust.core.logger import Logger
from noust.core.versions import RuntimeRequest, parse_runtime
from noust.deployers.helpers.edge import readiness_options
from noust.recipes.model import ENGINE_OF, SQL_REQUIREMENTS, Recipe, RecipeError

#: The requirement kinds.
TOOL = "tool"
RUNTIME = "runtime"
SERVICE = "service"
SOURCE = "source"


@dataclass(frozen=True)
class Requirement:
    """
    One thing a recipe needs, and whether this server has it.

    Attributes:
        kind: ``tool``, ``runtime``, ``service`` or ``source`` (the server's list of the places
            code may come from, which must allow the catalogue's recipes).
        name: What it is, as the operator reads it (``Docker``, ``node@22``,
            ``postgresql``).
        met: Whether the server has it now.
        detail: What was found, or what is missing.
        fix: The command that provides it, when there is one.
        installable: Whether the install can provide it itself when asked
            (a runtime, a database engine, a piece of the server's software).
        component: For a tool the server's software manager installs, which one
            (``php``); what the install asks it for.
    """

    kind: str
    name: str
    met: bool
    detail: str
    fix: str | None = None
    installable: bool = False
    component: str | None = None

    def to_dict(self) -> dict[str, object]:
        """
        Describe the requirement for the API and the command line.

        Returns:
            Every attribute.
        """
        return {
            "kind": self.kind,
            "name": self.name,
            "met": self.met,
            "detail": self.detail,
            "fix": self.fix,
            "installable": self.installable,
        }


def check_requirements(
    recipe: Recipe, *, tools_missing: Sequence[str] | None = None
) -> list[Requirement]:
    """
    Look at what a recipe needs and report each piece. Changes nothing.

    Args:
        recipe: The recipe.
        tools_missing: What the readiness check already found missing, when the caller asked it
            (the create command does, before anything else): it is not asked a second time.
            None to ask.

    Returns:
        One entry per tool, runtime and service, met or not, and one for the
        server's list of allowed sources when it has one. A recipe that is not
        available has none.
    """
    if not recipe.available:
        return []
    found = _tools(recipe, tools_missing)
    found.extend(_runtime(recipe))
    found.extend(_services(recipe))
    found.extend(_source())
    return found


def _source() -> list[Requirement]:
    """
    Look at whether the server lets the catalogue's recipes be deployed.

    A server with no list allows everything and is not asked about. One that names where code
    may come from refuses the folder a recipe is prepared in unless ``recipes`` (or ``local``) is
    on the list, and the install would fail after provisioning what it needs.

    Returns:
        Nothing without a list, else one requirement, with the command that allows them.
    """
    from noust.core.ens.origins import RECIPES, allow_command, allowed_sources, recipes_allowed

    entries = allowed_sources()
    if not entries:
        return []
    name = "recipes allowed as a source of code"
    if recipes_allowed():
        return [Requirement(SOURCE, name, True, "security.allowed_sources allows them")]
    return [
        Requirement(
            SOURCE,
            name,
            False,
            "security.allowed_sources names where code may come from, and the recipes are not "
            "among them",
            fix=allow_command(entries, RECIPES),
        )
    ]


def _tools(recipe: Recipe, tools_missing: Sequence[str] | None = None) -> list[Requirement]:
    """
    Check the tools the recipe's deployer runs.

    Args:
        recipe: The recipe.
        tools_missing: What the readiness check found missing, when it was already asked.

    Returns:
        A requirement per missing tool, or one met entry naming the check.
    """
    if tools_missing is None:
        ready, missing, _warnings = check_deployment_ready(recipe.app_type, **readiness_options())
        tools_missing = [] if ready else missing
    if not tools_missing:
        label = "Docker with the Compose plugin" if recipe.kind == "compose" else "build tools"
        return [Requirement(TOOL, label, True, "found")]
    return [_missing_tool(item) for item in tools_missing]


#: The readiness check names a PHP application's missing server with this word; the piece of the
#: server's software that provides it is the component of the same purpose.
_TOOL_COMPONENTS = {"php-fpm": "php"}


def _missing_tool(item: str) -> Requirement:
    """
    Turn what the readiness check said was missing into a requirement.

    Args:
        item: One entry of its list: ``name: what it is for`` for most, the bare name for
            Docker's.

    Returns:
        The requirement: PHP-FPM is the one Noust installs (with the software it already
        manages); the rest it points at.
    """
    name, _, said = item.partition(": ")
    component = _TOOL_COMPONENTS.get(name.strip().lower())
    if component is not None:
        return Requirement(
            TOOL,
            name.strip(),
            False,
            "not found on this server",
            fix=f"noust server software install {component}",
            installable=True,
            component=component,
        )
    return Requirement(
        TOOL,
        name.strip(),
        False,
        said or "not found on this server",
        fix=_tool_fix(item),
    )


def _tool_fix(item: str) -> str | None:
    """
    Say how to get a tool the readiness check found missing.

    Args:
        item: What the check called it.

    Returns:
        A command or a page, when the tool is one Noust points people at.
    """
    lowered = item.lower()
    if "docker" in lowered:
        return "https://docs.docker.com/engine/install/ (then: noust setup doctor)"
    return None


def _runtime(recipe: Recipe) -> list[Requirement]:
    """
    Check the language runtime a recipe pins.

    Args:
        recipe: The recipe.

    Returns:
        The requirement, met when a matching runtime is installed, and
        installable when the runtime manager can fetch it.
    """
    if recipe.build is None or not recipe.build.runtime:
        return []
    request = parse_runtime(recipe.build.runtime, field="build.runtime")
    return [_runtime_requirement(request)]


def _runtime_requirement(request: RuntimeRequest) -> Requirement:
    """
    Ask the runtime manager whether a version is there.

    Args:
        request: The pinned runtime.

    Returns:
        The requirement.
    """
    from noust.managers.runtimes import RuntimeManager

    manager = RuntimeManager()
    try:
        installed = manager.find(request)
    except NoustError as exc:
        return Requirement(RUNTIME, request.text, False, exc.message, installable=False)
    if installed is not None:
        origin = "managed by Noust" if installed.managed else "the server's own"
        return Requirement(
            RUNTIME, request.text, True, f"{request.language} {installed.version}, {origin}"
        )
    return Requirement(
        RUNTIME,
        request.text,
        False,
        f"{request.language} {request.spec} is not installed",
        fix=f"noust runtime install {request.text}",
        installable=True,
    )


def _services(recipe: Recipe) -> list[Requirement]:
    """
    Check that each database engine the recipe requires is installed and running.

    Args:
        recipe: The recipe.

    Returns:
        A requirement per engine. An object store (``s3``) is the operator's
        own endpoint and has nothing to check here.
    """
    from noust.managers.database.service import DatabaseService

    found: list[Requirement] = []
    service = DatabaseService()
    for requirement in recipe.requires:
        engine = ENGINE_OF.get(requirement)
        if engine is None:
            continue
        try:
            manager = service.manager(engine)
            installed = manager.is_installed()
            running = installed and manager.is_running()
        except NoustError as exc:
            found.append(Requirement(SERVICE, engine, False, exc.message))
            continue
        if running:
            found.append(Requirement(SERVICE, engine, True, f"{manager.DISPLAY_NAME} is running"))
            continue
        kind = "SQL database" if requirement in SQL_REQUIREMENTS else "service"
        detail = (
            f"{manager.DISPLAY_NAME} is installed but not running"
            if installed
            else f"No {kind} engine for {engine} is installed"
        )
        found.append(
            Requirement(
                SERVICE,
                engine,
                False,
                detail,
                fix=(f"noust db start {engine}" if installed else f"noust db install {engine}"),
                installable=not installed,
            )
        )
    return found


def unmet(requirements: list[Requirement]) -> list[Requirement]:
    """
    Pick out what a server lacks.

    Args:
        requirements: What :func:`check_requirements` found.

    Returns:
        The ones not met.
    """
    return [item for item in requirements if not item.met]


def refuse_unmet(
    recipe: Recipe,
    *,
    install: bool,
    logger: Logger,
    kinds: tuple[str, ...] = (RUNTIME, SERVICE, SOURCE),
    tools_missing: Sequence[str] | None = None,
) -> None:
    """
    Stop an install before anything exists when the server cannot run the recipe.

    With ``install``, the runtimes, the database engines and the PHP that are
    missing are installed first, all of them in one go (the same installs
    ``noust runtime install``, ``noust db install`` and ``noust server software
    install`` do), and what cannot be installed that way still stops it, named
    together with whatever else is missing.

    Args:
        recipe: The recipe.
        install: Install what Noust knows how to install.
        logger: Where progress is reported.
        kinds: Which kinds of requirement stop the install. The tools a
            deployer runs are left to the deployment by default, because the
            readiness check asks for what a server usually has (git, curl) and
            not only for what this recipe uses; the one tool that always stops
            an install is one Noust installs (PHP-FPM), which the recipe cannot
            run without.
        tools_missing: What the readiness check already found missing, when the
            caller asked it before: it is not asked again to judge the tools.

    Raises:
        RecipeError: Something is missing: every missing piece is named with
            the command that provides it.
    """

    def blocking(found: list[Requirement]) -> list[Requirement]:
        return [item for item in unmet(found) if item.kind in kinds or item.installable]

    missing = blocking(check_requirements(recipe, tools_missing=tools_missing))
    if not missing:
        return
    if install:
        for item in [entry for entry in missing if entry.installable]:
            logger.substep(f"Installing {item.name}")
            _install(item)
        missing = blocking(check_requirements(recipe))
        if not missing:
            return
    lines = "; ".join(f"{item.name}: {item.detail}" for item in missing)
    fixes = "\n".join(f"  {item.fix}" for item in missing if item.fix)
    installable = any(item.installable for item in missing)
    raise RecipeError(
        f"This server cannot run {recipe.title} yet: {lines}",
        details=(fixes + "\n" if fixes else "")
        + (
            "Or install what Noust can install on its own with --install-requirements "
            "(install_requirements in the API)."
            if installable and not install
            else ""
        ),
    )


def _install(item: Requirement) -> None:
    """
    Install one requirement the install may provide itself.

    Args:
        item: A requirement with ``installable`` set.

    Raises:
        NoustError: The runtime manager, the database service or the server's
            software manager refused.
    """
    if item.kind == TOOL and item.component is not None:
        install_component(item.component)
    elif item.kind == RUNTIME:
        from noust.managers.runtimes import RuntimeManager

        RuntimeManager().ensure(parse_runtime(item.name, field="build.runtime"))
    elif item.kind == SERVICE:
        from noust.managers.database.service import DatabaseService

        DatabaseService().install_engine(item.name)


def install_component(component: str) -> None:
    """
    Install a piece of the server's software, as ``noust server software install`` does.

    It goes through the software manager, so the package manager, the ledger of what Noust
    installed and the audit trail are the ones of that command, and a dry run is a rehearsal.

    Args:
        component: The component's id (``php``).

    Raises:
        NoustError: The software manager refused or the package manager failed.
    """
    from noust.managers.server.context import ServerContext
    from noust.managers.server.facts import FactCache

    ServerContext(cache=FactCache(background=False)).software.install(component)
