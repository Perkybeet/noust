# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The command tree.

Click rather than argparse, for three reasons that were all real defects:

- **Global flags were shadowed.** ``--dry-run`` was declared on the root parser
  and again on several subparsers with the same dest, so argparse's subparser
  default overwrote the value the user asked for and ``noust --dry-run monitor
  scan`` ran a real scan. Click keeps global state on the context, where a
  subcommand cannot silently overwrite it.
- **Shell completion was written by hand.** 2,295 lines across bash, zsh and
  fish, synchronised with 108 subcommands by memory, and therefore wrong.
  Click generates it from the tree.
- **The routing table was a 90-line if/elif chain**, plus twelve copies of
  "X requires an action".

Click and not Typer: the choice is packaging, not ergonomics. ``python3-click``
exists on every distribution Noust builds for and has no runtime dependency on
Linux, while Typer's ``annotated-doc`` is absent from Ubuntu 24.04, Fedora 42
and Debian trixie, which would make the .deb and .rpm unbuildable.

Subcommand modules are imported only when their command is invoked, so
``noust --help`` and tab completion stay instant and one broken optional import
cannot take the whole CLI down with it.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import logging
import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

import click

from noust import __copyright__, __license__, __source__, __version__
from noust.cli import secret_prompt
from noust.cli.command_summaries import SUMMARIES
from noust.core import retired_names
from noust.core.exceptions import ConfigError, NoustError
from noust.core.fs import DryRunFileSystem, set_fs
from noust.core.logger import Colors, Logger, set_colors_disabled
from noust.core.runner import DryRunRunner, SubprocessRunner, set_runner

if TYPE_CHECKING:
    from click.shell_completion import CompletionItem

    from noust.cli.audit_policy import ReadOnlyWhen
    from noust.client import RemoteSettings

log = logging.getLogger(__name__)

# Every secret the commands ask for is read through one prompt, which stays quiet on a pipe.
secret_prompt.install()

#: Command group to the module that defines it. The value is the module path;
#: the attribute is always ``cli``.
COMMAND_MODULES: dict[str, str] = {
    "2fa": "noust.cli.commands.twofa",
    "alert": "noust.cli.commands.alert",
    "access": "noust.cli.commands.access",
    "app": "noust.cli.commands.app",
    "approval": "noust.cli.commands.approval",
    "assistant": "noust.cli.commands.assistant",
    "audit": "noust.cli.commands.audit",
    "auth": "noust.cli.commands.auth",
    "backup": "noust.cli.commands.backup",
    "central": "noust.cli.commands.central",
    "cert": "noust.cli.commands.cert",
    "compliance": "noust.cli.commands.compliance",
    "compose": "noust.cli.commands.compose",
    "config": "noust.cli.commands.config",
    "console": "noust.cli.commands.console",
    "context": "noust.cli.commands.context",
    "cron": "noust.cli.commands.cron",
    "db": "noust.cli.commands.db",
    "diagnose": "noust.cli.commands.diagnose",
    "dns": "noust.cli.commands.dns",
    "stream": "noust.cli.commands.stream",
    "tunnel": "noust.cli.commands.tunnel",
    "docker": "noust.cli.commands.docker",
    "domain": "noust.cli.commands.domain",
    "ens": "noust.cli.commands.ens",
    "env": "noust.cli.commands.env",
    "environment": "noust.cli.commands.environment",
    "fleet": "noust.cli.commands.fleet",
    "github": "noust.cli.commands.github",
    "gitlab": "noust.cli.commands.gitlab",
    "health": "noust.cli.commands.health",
    "import": "noust.cli.commands.importer",
    "incident": "noust.cli.commands.incident",
    "logdrain": "noust.cli.commands.logdrain",
    "log": "noust.cli.commands.log",
    "manifest": "noust.cli.commands.manifest",
    "map": "noust.cli.commands.map",
    "mcp": "noust.cli.commands.mcp",
    "monitor": "noust.cli.commands.monitor",
    "node": "noust.cli.commands.node",
    "passkey": "noust.cli.commands.passkey",
    "notify": "noust.cli.commands.notify",
    "preview": "noust.cli.commands.preview",
    "probe": "noust.cli.commands.probe",
    "project": "noust.cli.commands.project",
    "push": "noust.cli.commands.push",
    "recipe": "noust.cli.commands.recipe",
    "registry": "noust.cli.commands.registry",
    "releases": "noust.cli.commands.releases",
    "rollback": "noust.cli.commands.backup",
    "runtime": "noust.cli.commands.runtime",
    "secrets": "noust.cli.commands.secrets",
    "self-update": "noust.cli.commands.self_update",
    "restore-server": "noust.cli.commands.restore_server",
    "self-backup": "noust.cli.commands.self_backup",
    "server": "noust.cli.commands.server",
    "service": "noust.cli.commands.service",
    "sessions": "noust.cli.commands.sessions",
    "setup": "noust.cli.commands.setup",
    "site": "noust.cli.commands.site",
    "store": "noust.cli.commands.store",
    "support": "noust.cli.commands.support",
    "team": "noust.cli.commands.team",
    "token": "noust.cli.commands.token",
    "upload": "noust.cli.commands.upload",
    "user": "noust.cli.commands.user",
    "variables": "noust.cli.commands.variables",
    "web": "noust.cli.commands.web",
    "webserver": "noust.cli.commands.webserver",
    "workspace": "noust.cli.commands.workspace",
}

#: Commands that act on a deployed application. They are top level rather than
#: under a ``webapp`` group because that is how they have always been typed.
WEBAPP_COMMANDS: dict[str, str] = dict.fromkeys(
    ("create", "delete", "list", "logs", "restart", "start", "status", "stop", "update"),
    "noust.cli.commands.webapp",
)

#: What ``noust deploy`` does besides being ``noust create``: its own verbs.
#: ``noust deploy -d shop.example.com ...`` is the old spelling of ``create``
#: and always will be; ``noust deploy cancel`` and ``noust deploy queue`` are
#: commands of their own (:mod:`noust.cli.commands.deploy`), and so are the verbs that hold,
#: freeze and release deploys.
DEPLOY_VERBS: tuple[str, ...] = (
    "cancel",
    "queue",
    "pause",
    "resume",
    "pause-on-rollback",
    "freeze",
    "unfreeze",
    "freezes",
    "keep",
    "held",
    "schedule",
)

#: Commands that always run on this machine, even with a server in play: they are
#: how the connections to the others are kept.
LOCAL_ONLY_COMMANDS: frozenset[str] = frozenset({"context"})

#: Alternative spellings, kept because they are in muscle memory, scripts and
#: the published documentation. Removing one is a breaking change.
ALIASES: dict[str, str] = {
    "approvals": "approval",
    "bak": "backup",
    "certificate": "cert",
    "database": "db",
    "deploy": "create",
    "info": "status",
    "ls": "list",
    "mon": "monitor",
    "new": "create",
    "rb": "rollback",
    "remove": "delete",
    "rm": "delete",
    "ssl": "cert",
    "svc": "service",
    "upgrade": "update",
}


@dataclass
class Context:
    """
    Global state, carried on the Click context.

    Living here rather than on the parsed arguments is what stops a subcommand
    from overwriting a flag the user set before the subcommand name.

    Attributes:
        verbose: Print the detail of each step.
        dry_run: Rehearse without changing the machine.
        json_output: Emit machine-readable output where a command supports it.
        no_color: Never emit ANSI escapes.
        reason: Why this change is made, recorded with the command in the
            audit log (see :mod:`noust.cli.audit_policy`).
    """

    verbose: bool = False
    dry_run: bool = False
    json_output: bool = False
    no_color: bool = False
    reason: str | None = None
    #: What the root command line says about another server (J-12): the address,
    #: the context, where the token is read from. None when it says nothing.
    remote: RemoteSettings | None = None
    #: Set once the seams have been swapped, so a subcommand that also
    #: accepts --dry-run does not announce the rehearsal twice.
    dry_run_active: bool = False
    _logger: Logger | None = field(default=None, repr=False)

    @property
    def logger(self) -> Logger:
        """The logger every command in this invocation shares."""
        if self._logger is None:
            self._logger = Logger(verbose=self.verbose)
        return self._logger

    @contextlib.contextmanager
    def quiet(self) -> Iterator[None]:
        """
        Keep the managers' progress lines out of a ``--json`` answer.

        A manager reports what it does through a logger of its own that writes to standard
        output, and a program reading the answer wants the JSON alone. Under ``--json`` the
        block's standard output is discarded; otherwise it is left as it is. Errors are printed
        after the block, by the error boundary, as everywhere.

        Yields:
            Nothing.
        """
        if not self.json_output:
            yield
            return
        with contextlib.redirect_stdout(io.StringIO()):
            yield


pass_context = click.make_pass_decorator(Context, ensure=True)


_F = TypeVar("_F", bound=Callable[..., Any])


def _adopt_json(click_ctx: click.Context, _param: click.Parameter, value: bool | None) -> None:
    """
    Fold a ``--json`` typed after a command's name into the shared context.

    Args:
        click_ctx: The command's own Click context.
        _param: The option that triggered this callback.
        value: Whether ``--json`` was given.
    """
    if value:
        click_ctx.ensure_object(Context).json_output = True


def json_option(help_text: str = "Print machine-readable JSON.") -> Callable[[_F], _F]:
    """
    Accept ``--json`` after the command name, for commands that build a payload.

    ``--json`` before the command name already works: the root group declares
    it and stores it on the shared :class:`Context`. Declaring it again on a
    command as an ordinary option would give it a default that overwrites what
    the user set before the command name - the argparse-era bug
    ``tests/test_cli_surface.py::TestGlobalFlags`` exists to catch. This option
    has ``expose_value=False`` and can only ever set the flag, never clear it.

    Args:
        help_text: The option's help line.

    Returns:
        A decorator adding the option to a command.
    """

    def decorate(command: _F) -> _F:
        return click.option(
            "--json",
            is_flag=True,
            default=None,
            is_eager=True,
            expose_value=False,
            callback=_adopt_json,
            help=help_text,
        )(command)

    return decorate


REASON_HELP = (
    "Why this change is made (a change reference, a ticket). Recorded with the command in "
    "the audit log; required only where the control change_reasons is on, because a "
    "framework you turned on asks for it or security.change_reasons is set."
)


def _adopt_reason(click_ctx: click.Context, _param: click.Parameter, value: str | None) -> None:
    """
    Fold a ``--reason`` typed after a command's name into the shared context.

    Args:
        click_ctx: The command's own Click context.
        _param: The option that triggered this callback.
        value: The reason given, if any.
    """
    if value:
        click_ctx.ensure_object(Context).reason = value


#: The spellings of a flag that answers a command's question before it is asked.
_CONSENT_SPELLINGS = frozenset({"--yes", "-y", "--force", "-f"})

#: What the help of such a flag says when it spares a question ("Do not ask for confirmation",
#: "Adopt without asking"). ``--force`` and ``-f`` also mean "rebuild anyway" and "follow" in other
#: commands, and a ``--yes`` can mean "accept this warning" with no prompt anywhere, so the help
#: decides, and ``tests/test_cli_json_consent.py`` lists every ``--yes`` it leaves out.
_SPARES_A_QUESTION = re.compile(r"\b(?:do(?: not|n't) ask|without ask)", re.IGNORECASE)


def _consent_flags(command: click.Command) -> list[click.Option]:
    """
    Find the flags of a command that answer its question in advance.

    Args:
        command: The command.

    Returns:
        The options, in declaration order; empty when the command asks nothing.
    """
    return [
        param
        for param in command.params
        if isinstance(param, click.Option)
        and param.is_flag
        and param.name
        and _CONSENT_SPELLINGS & set(param.opts)
        and _SPARES_A_QUESTION.search(param.help or "")
    ]


def consent_options(command: click.Command) -> tuple[str, ...]:
    """
    Name the parameters of a command whose flag answers its question in advance.

    Args:
        command: The command.

    Returns:
        The parameter names (``yes``, ``assume_yes``, ``force``), in declaration order; empty when
        the command asks nothing.
    """
    return tuple(param.name for param in _consent_flags(command) if param.name)


class NoustCommand(click.Command):
    """
    A leaf command that refuses ``--json`` unless it explicitly supports it.

    ``--json`` typed before the subcommand name always parses: the root group
    declares it unconditionally, for every invocation, so it can be folded
    into :class:`Context` before the subcommand's own options are even
    looked at. That is exactly what let it go silently inert - a command
    that never checks the shared context for it accepted the flag and
    printed its ordinary human output regardless, for every command in
    fourteen modules that never opted in.

    Every module's group uses :class:`NoustGroup` as its ``command_class``,
    which makes this the class every leaf command in the tree is built from,
    so "does this command handle --json" is a property of the tree instead
    of something ninety call sites each have to remember to check. A command
    opts in with :func:`json_option`; anything else gets a clear refusal
    instead of a flag that does nothing.

    It is also where every command is audited (:mod:`noust.cli.audit_policy`):
    a command that changes something records its intent and its outcome, and
    accepts ``--reason`` after its name. A command that only reads says so
    with ``read_only=True`` (``@group.command("list", read_only=True)``) and
    records nothing; a command that only reads in some of its forms (``noust
    server reboot --status``) passes a predicate over its parsed parameters
    instead, ``read_only=lambda params: bool(params["show_status"])``.

    ``--json`` is not an answer. A script that wants JSON has nobody to ask, which is a reason to
    say ``--yes``, not to skip the question: ``noust compliance disable ens-media --json`` once
    turned a framework off with its input closed. So a command that changes something and has a
    flag that spares its question (:func:`consent_options`) is refused under ``--json`` without
    that flag, before its body runs (:meth:`consent_missing`); ``--dry-run`` is the way to look. A
    command that holds the gate itself declares ``gates_json=True``: it prints its plan and changes
    nothing without the flag (``compliance``, ``app migrate``), or it asks whatever is to be asked
    whether or not ``--json`` was given and declines when nobody answers (``fleet authorize``, which
    the guided enrollment runs with ``--json``). ``tests/test_cli_json_consent.py`` proves each one.
    """

    #: Whether ``--dry-run`` leaves what this command changes untouched. It does for everything
    #: that goes through this machine's seams; a command that calls another server's API says no.
    honours_dry_run = True

    def __init__(
        self,
        *args: Any,
        read_only: bool | ReadOnlyWhen = False,
        gates_json: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.read_only = read_only
        self.gates_json = gates_json
        declared = {opt for param in self.params for opt in getattr(param, "opts", [])}
        if "--reason" not in declared:
            self.params.append(
                click.Option(
                    ["--reason"],
                    metavar="TEXT",
                    expose_value=False,
                    callback=_adopt_reason,
                    help=REASON_HELP,
                )
            )

    def invoke(self, ctx: click.Context) -> Any:
        from noust.cli.audit_policy import audited

        self.refuse_json_misuse(ctx)
        with audited(ctx, self):
            return super().invoke(ctx)

    def refuse_json_misuse(self, ctx: click.Context) -> None:
        """
        Refuse ``--json`` where it means nothing, or where it would answer a question.

        Both checks live here so that a command that is not audited on this machine
        (:class:`~noust.cli.remote.RemoteCommand`) meets the same ones.

        Args:
            ctx: The command's context.

        Raises:
            click.UsageError: The command has no JSON output, or changes something, asks first
                and was given ``--json`` without the flag that spares the question.
        """
        state = ctx.ensure_object(Context)
        if state.json_output and not self._declares_json_option():
            raise click.UsageError(
                f"'{ctx.command_path}' has no JSON output; drop --json to run it."
            )
        missing = self.consent_missing(ctx)
        if missing is not None:
            look = (
                ", or --dry-run to see what it would do without changing anything"
                if self.honours_dry_run
                else ""
            )
            raise click.UsageError(
                f"'{ctx.command_path}' changes a server and asks first, and --json asks "
                f"nothing, so it needs {missing} to go ahead. Add {missing} to apply it{look}."
            )

    def consent_missing(self, ctx: click.Context) -> str | None:
        """
        Say whether ``--json`` is about to answer a question for the operator.

        Args:
            ctx: The command's context, its parameters parsed.

        Returns:
            The flag to add (``--yes``, or ``--force`` where that is the spelling) when the command
            changes something, asks first, was given ``--json`` and not that flag, and is not a
            rehearsal; None otherwise.
        """
        from noust.cli.audit_policy import command_path, is_read_only

        state = ctx.ensure_object(Context)
        rehearsal = self.honours_dry_run and (state.dry_run or state.dry_run_active)
        if not state.json_output or rehearsal or self.gates_json:
            return None
        names = consent_options(self)
        if not names or any(ctx.params.get(name) for name in names):
            return None
        if self._shows_a_plan(ctx) or is_read_only(self, command_path(ctx), ctx.params):
            return None
        option = _consent_flags(self)[0]
        return next((o for o in option.opts if o in ("--yes", "--force")), option.opts[0])

    def _shows_a_plan(self, ctx: click.Context) -> bool:
        """
        Report whether the invocation is one that says what it would do and stops.

        ``--plan`` is spelled the same, and means the same, wherever the CLI has it as a flag
        ("only show what would happen"); a command whose ``--plan`` takes a value (a provider's
        plan id) is not one.

        Args:
            ctx: The command's context, its parameters parsed.

        Returns:
            True when such a flag was given.
        """
        return any(
            ctx.params.get(param.name or "")
            for param in self.params
            if isinstance(param, click.Option) and param.is_flag and "--plan" in param.opts
        )

    def _declares_json_option(self) -> bool:
        """
        Report whether this command opted into ``--json`` via :func:`json_option`.

        Checking for the option by its callback's identity, rather than by a
        separate marker a command would have to set by hand, is what keeps
        this in one place: a command that wants ``--json`` declares the
        option it already needs to declare for the after-the-name spelling
        to parse, and nothing else.

        Returns:
            True when :func:`json_option` was used to declare this command.
        """
        return any(
            isinstance(param, click.Option) and param.callback is _adopt_json
            for param in self.params
        )


class NoustGroup(click.Group):
    """
    The one group class every command module's tree is built from.

    Setting ``command_class`` here, instead of passing ``cls=NoustCommand`` at
    each of the roughly ninety ``@group.command(...)`` call sites across the
    tree, is what makes ``--json`` handling a property of how a group is
    declared rather than something each command has to opt into remembering
    - the same reasoning that put ``--dry-run`` on the execution seam instead
    of in every command that changes something.

    ``group_class = type`` carries this class - or whichever subclass a
    module defines for its own alias resolution, since every such subclass
    now inherits from this one - down to a nested group such as
    ``backup schedule``, so the property holds however deep a command sits.
    """

    command_class = NoustCommand
    group_class = type


def enable_dry_run(state: Context) -> None:
    """
    Turn the invocation into a rehearsal.

    Both seams are swapped, and both are needed. Swapping only the command
    runner is what let ``noust --dry-run backup delete <id> --force`` announce
    that nothing would change and then delete the archive, because a deletion
    is a ``Path.unlink`` and never reaches a subprocess.

    Exported so that a subcommand which accepts ``--dry-run`` after its own
    name turns it on the same way, rather than each one repeating the wiring
    and drifting.

    Args:
        state: The shared context, already marked as a dry run.
    """
    logger = state.logger
    if state.dry_run_active:
        return
    state.dry_run_active = True

    logger.warning("Dry run: nothing on this machine will be changed")
    set_runner(
        DryRunRunner(
            SubprocessRunner(),
            on_skip=lambda cmd: logger.info(f"would run: {' '.join(cmd)}"),
        )
    )
    set_fs(DryRunFileSystem(on_skip=logger.info))


def _fold_global_flag(attribute: str) -> Callable[[click.Context, click.Parameter, bool], None]:
    """
    Build the callback that folds one global flag into the shared context.

    ``--verbose``, ``--dry-run`` and ``--no-color`` all have always worked
    typed after a subcommand's name, which means every subcommand needs its
    own copy of these three options. Before this, four modules
    (``config.py``, ``setup.py``, ``webapp.py``, ``web.py``) each grew a
    private, near-identical version of this callback, differing only in
    incidental details - ``hidden=True`` here, ``default=None`` there, a
    cache invalidation for the logger in one and not the others - that made
    the duplication easy to miss in review. This is the one place that
    decides what each flag does; :func:`global_flags` is the one decorator
    that offers them.

    Args:
        attribute: Name of the :class:`Context` attribute to set.

    Returns:
        A Click option callback.
    """

    def fold(ctx: click.Context, _param: click.Parameter, value: bool) -> None:
        if not value:
            return
        state = ctx.ensure_object(Context)
        setattr(state, attribute, True)

        # The root callback has already run by the time a subcommand's own
        # options are parsed, so a flag typed after the subcommand name has
        # to apply its own side effect here.
        if attribute == "verbose":
            # A logger already built with the old verbosity is stale.
            state._logger = None
        elif attribute == "no_color":
            set_colors_disabled(True)
        elif attribute == "dry_run":
            enable_dry_run(state)

    return fold


#: Applied in declaration order, so verbosity is adopted before anything that
#: logs during parsing.
_GLOBAL_FLAGS = (
    click.option(
        "-v",
        "--verbose",
        is_flag=True,
        is_eager=True,
        expose_value=False,
        callback=_fold_global_flag("verbose"),
        help="Show the detail of each step.",
    ),
    click.option(
        "--dry-run",
        is_flag=True,
        is_eager=True,
        expose_value=False,
        callback=_fold_global_flag("dry_run"),
        help="Rehearse without changing anything. Read-only checks still run.",
    ),
    click.option(
        "--no-color",
        is_flag=True,
        is_eager=True,
        expose_value=False,
        callback=_fold_global_flag("no_color"),
        help="Never emit colour.",
    ),
)


def global_flags(command: _F) -> _F:
    """
    Accept ``--verbose``/``--dry-run``/``--no-color`` after a command's name.

    They are the same flags the root group declares and they end up in the
    same place, the shared :class:`Context`. Nothing here binds a parameter
    of the command function: a late flag can only ever turn a setting on, and
    can never overwrite what the user asked for before the command name,
    which is the argparse-era bug this whole migration exists to remove.

    Args:
        command: The command function being decorated.

    Returns:
        The same function, with the three options attached.
    """
    for option in reversed(_GLOBAL_FLAGS):
        command = option(command)
    return command


#: Set on the context of a group while it lists its commands, see :meth:`LazyGroup._listing`.
_LISTING = "noust.cli.listing_commands"

#: What a command's line of help is drawn from: ``(hidden, deprecated, short_help, help)``.
CommandSummary = tuple[bool, bool | str, str, str]


class LazyGroup(click.Group):
    """
    A group whose subcommands are imported on use.

    Importing all thirteen command modules to print ``--help`` costs startup
    time on every invocation and makes any one broken optional dependency fatal
    for the entire CLI, including ``noust --version``.
    """

    def __init__(
        self,
        *args: Any,
        lazy: dict[str, str] | None = None,
        summaries: dict[str, CommandSummary] | None = None,
        **kwargs: Any,
    ):
        """
        Args:
            *args: Passed to click.Group.
            lazy: Command name to the module that defines it.
            summaries: Command name to what its line of help is drawn from
                (:mod:`noust.cli.command_summaries`), so listing the commands does not import them.
            **kwargs: Passed to click.Group.
        """
        super().__init__(*args, **kwargs)
        self._lazy = lazy or {}
        self._summaries = summaries or {}

    def list_commands(self, ctx: click.Context) -> list[str]:
        return sorted({*super().list_commands(ctx), *self._lazy})

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """
        Draw the list of commands without importing the ones nobody asked for.

        Click's own layout, over the commands the table stands in for.

        Args:
            ctx: The group's context.
            formatter: Where the page is written.
        """
        with self._listing(ctx):
            super().format_commands(ctx, formatter)

    def shell_complete(self, ctx: click.Context, incomplete: str) -> list[CompletionItem]:
        """
        Offer the commands that start with a word, with their help, without importing them.

        Args:
            ctx: The group's context.
            incomplete: What has been typed of the command's name.

        Returns:
            The completions Click builds for a group.
        """
        with self._listing(ctx):
            return super().shell_complete(ctx, incomplete)

    @contextlib.contextmanager
    def _listing(self, ctx: click.Context) -> Iterator[None]:
        """
        Mark the context as listing commands, which is all that needs their line of help.

        Args:
            ctx: The group's context.

        Yields:
            Nothing; :meth:`get_command` answers from the table while the block runs.
        """
        ctx.meta[_LISTING] = True
        try:
            yield
        finally:
            ctx.meta.pop(_LISTING, None)

    def _summary_of(self, name: str) -> click.Command | None:
        """
        Build what stands in for a command whose module has not been imported.

        It carries what Click draws a line from and nothing that could run.

        Args:
            name: The command's name.

        Returns:
            The stand-in, or None for a name the table does not know (the command is imported).
        """
        entry = self._summaries.get(name)
        if entry is None:
            return None
        hidden, deprecated, short_help, help_text = entry
        options: dict[str, Any] = {
            "help": help_text or None,
            "short_help": short_help or None,
            "hidden": hidden,
            "deprecated": deprecated,
        }
        return click.Command(name, **options)

    def get_command(self, ctx: click.Context, name: str) -> click.Command | None:
        resolved = ALIASES.get(name, name)

        if resolved not in LOCAL_ONLY_COMMANDS and _runs_remotely(ctx):
            return _remote_form(resolved)

        found = super().get_command(ctx, resolved)
        if found is not None:
            return found

        module_path = self._lazy.get(resolved)
        if module_path is None:
            return None

        # Listing the commands (the root's page, the completion) wants a line of help for each,
        # and importing all of them to read it took a second and a half.
        if ctx.meta.get(_LISTING) and (stand_in := self._summary_of(resolved)) is not None:
            return stand_in

        module = importlib.import_module(module_path)
        command: click.Command | None = getattr(module, "cli", None)
        if command is None:
            raise click.ClickException(
                f"{module_path} does not expose a 'cli' command. This is a bug in Noust."
            )
        # A group module can define several top-level commands; pick the one
        # whose name matches so `noust rollback` and `noust backup` can share a
        # module without one shadowing the other.
        if isinstance(command, click.Group) and resolved in command.commands:
            return command.commands[resolved]
        if getattr(command, "name", None) not in (None, resolved) and isinstance(
            command, click.Group
        ):
            return command
        return command

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        # Report the name the user typed, not the one it resolves to, so an
        # error message quotes what they actually wrote.
        if (
            _runs_remotely(ctx)
            and args
            and ALIASES.get(args[0], args[0]) not in LOCAL_ONLY_COMMANDS
        ):
            # Another server's commands are its API's: no hub rule of this machine applies.
            name, command, remaining = super().resolve_command(ctx, args)
            return name, command, remaining
        if len(args) >= 2 and args[0] == "deploy" and args[1] in DEPLOY_VERBS:
            # Everything else after 'deploy' is 'create' with another name.
            from noust.central import refuse_command_on_hub

            refuse_command_on_hub("create", ctx)
            return "deploy", deploy_verbs(), args[1:]
        _, command, remaining = super().resolve_command(ctx, args)
        if command is not None and command.name:
            # One check for every command a hub central does not have, here
            # where they are all resolved, rather than one per command.
            from noust.central import refuse_command_on_hub

            refuse_command_on_hub(command.name, ctx)
        return (command.name if command else None), command, remaining


def deploy_verbs() -> click.Group:
    """
    Load the group that ``noust deploy VERB`` runs.

    The one place that imports it, so the dispatch in :meth:`LazyGroup.resolve_command` and the
    reference and manual generators (:func:`documented_commands`) reach the same group: what is
    documented is what runs.

    Returns:
        The ``deploy`` group, with every verb of :data:`DEPLOY_VERBS` registered.
    """
    module = importlib.import_module("noust.cli.commands.deploy")
    group: click.Group = module.cli
    return group


def documented_commands(group: click.Group, ctx: click.Context) -> list[tuple[str, click.Command]]:
    """
    List the commands under a group the way the reference and the manual document them.

    ``noust deploy`` is ``noust create`` under its old name, so the root lists no ``deploy`` and
    :meth:`LazyGroup.resolve_command` hands the verbs of :data:`DEPLOY_VERBS` to their own group.
    A walker that asked only for what the root lists never reached ``noust deploy queue``, and the
    pages generated from the tree went out without it. The listing itself is untouched:
    ``--help`` and completion still print what ``list_commands`` returns.

    Args:
        group: The group to read.
        ctx: Its context.

    Returns:
        ``(name, command)`` by name: what the group lists, and ``deploy`` too under the root.
        Hidden commands are included; the caller decides what to show.
    """
    found = {
        name: command
        for name in group.list_commands(ctx)
        if (command := group.get_command(ctx, name)) is not None
    }
    if group is cli:
        found.setdefault("deploy", deploy_verbs())
    return sorted(found.items(), key=lambda pair: pair[0])


def _runs_remotely(ctx: click.Context) -> bool:
    """
    Whether the command being resolved runs on another server (J-12).

    Args:
        ctx: The root command's context, whose options are already parsed.

    Returns:
        True when an address or a context is in play and ``--local`` is not.
    """
    if ctx.parent is not None:
        return False
    from noust.cli.remote import is_remote

    return is_remote(ctx.params)


def _remote_form(name: str) -> click.Command:
    """
    Find a command's form on another server.

    Args:
        name: The top-level command typed.

    Returns:
        Its remote form.

    Raises:
        click.UsageError: When it has none, naming those that do.
    """
    from noust.cli.remote import remote_commands

    table = remote_commands()
    found = table.get(name)
    if found is None:
        available = ", ".join(sorted(table))
        raise click.UsageError(
            f"'noust {name}' has no form on another server.\n"
            f"It reaches the machine itself: run it there, as root, or use the console.\n"
            f"What runs on a server through its API: {available}. "
            "'noust --local' runs a command on this machine instead."
        )
    return found


#: ``noust --version``. The first line is read by machines (a central's enrollment probe, the
#: installer) and stays "Noust X.Y.Z"; the rest are the notices the AGPL asks of a program that
#: interacts with its users.
VERSION_MESSAGE = (
    "%(prog)s %(version)s\n"
    f"{__copyright__}\n"
    f"Licence {__license__}: https://www.gnu.org/licenses/agpl-3.0.html\n"
    "This is free software: you are free to change and redistribute it.\n"
    "There is NO WARRANTY, to the extent permitted by law.\n"
    f"Source: {__source__}"
)


@click.group(
    cls=LazyGroup,
    lazy={**COMMAND_MODULES, **WEBAPP_COMMANDS},
    summaries=SUMMARIES,
    context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    invoke_without_command=True,
)
@click.version_option(
    __version__,
    "-V",
    "--version",
    prog_name="Noust",
    message=VERSION_MESSAGE,
)
@click.option("-v", "--verbose", is_flag=True, help="Show the detail of each step.")
@click.option(
    "--dry-run",
    is_flag=True,
    help="Rehearse without changing anything. Read-only checks still run.",
)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    help="Emit JSON where supported. It answers no question: a command that asks before it "
    "changes something needs --yes with it.",
)
@click.option("--no-color", is_flag=True, help="Never emit colour.")
@click.option("--reason", metavar="TEXT", default=None, help=REASON_HELP)
@click.option("--changelog", is_flag=True, help="Show what changed in this release.")
@click.option("-i", "--interactive", is_flag=True, help="Start the interactive menu.")
@click.option(
    "--remote",
    metavar="URL",
    default=None,
    help="Run the command on another server through its API (also $NOUST_REMOTE).",
)
@click.option(
    "--context",
    metavar="NAME",
    default=None,
    help="Run it on a saved server (see 'noust context'; also $NOUST_CONTEXT).",
)
@click.option(
    "--token",
    metavar="-|@FILE|env:NAME",
    default=None,
    help="Where to read the API token: standard input, a file or a variable. "
    "Never the token itself, which every user of this machine could read in ps.",
)
@click.option(
    "--token-file",
    metavar="FILE",
    default=None,
    help="A private file holding the token (also $NOUST_TOKEN_FILE).",
)
@click.option("--token-env", metavar="VARIABLE", default=None, help="A variable holding the token.")
@click.option(
    "--ca-file", metavar="FILE", default=None, help="Trust this certificate authority bundle."
)
@click.option("--local", is_flag=True, help="Run on this machine even if a server is in use.")
@click.pass_context
def cli(
    ctx: click.Context,
    verbose: bool,
    dry_run: bool,
    json_output: bool,
    no_color: bool,
    reason: str | None,
    changelog: bool,
    interactive: bool,
    remote: str | None,
    context: str | None,
    token: str | None,
    token_file: str | None,
    token_env: str | None,
    ca_file: str | None,
    local: bool,
) -> None:
    """
    Deploy and manage web applications on this server.

    Run a command with --help to see what it takes, for example
    'noust create --help'.
    """
    state = ctx.ensure_object(Context)
    state.verbose = verbose or state.verbose
    state.dry_run = dry_run or state.dry_run
    state.json_output = json_output or state.json_output
    state.no_color = no_color or state.no_color
    state.reason = reason or state.reason
    if any((remote, context, token, token_file, token_env, ca_file)):
        from noust.client import RemoteSettings

        state.remote = RemoteSettings(
            remote=remote,
            context=context,
            token=token,
            token_file=token_file,
            token_env=token_env,
            ca_file=ca_file,
            local=local,
        )

    if state.no_color:
        set_colors_disabled(True)

    # --dry-run is enforced at the execution seam rather than in each command.
    # Wiring it per command is what left it honoured in three code paths and
    # silently ignored in every destructive one.
    if state.dry_run:
        enable_dry_run(state)

    if changelog:
        from noust.cli.commands.version import show_changelog

        show_changelog()
        ctx.exit(0)

    if interactive:
        from noust.cli.interactive import InteractiveMode

        ctx.exit(InteractiveMode(verbose=state.verbose).run())

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(0)


def _is_asking_for_help(args: list[str]) -> bool:
    """
    Tell whether a command line only asks what Noust is or how to use it.

    Args:
        args: The arguments after the program's name.

    Returns:
        True for no arguments at all (the help), for the help and version flags and for
        ``--changelog``: those answer on a server whose data has not been moved, which is
        where an operator most needs to read what to do.
    """
    return not args or any(
        arg in ("-h", "--help", "-V", "--version", "--changelog") for arg in args
    )


def _announce_names(line: str) -> None:
    """
    Report the automatic rewrite of the first line of the files Noust wrote before 3.0.

    On standard error, so a program reading ``--json`` output is not disturbed, and to the
    journal through syslog, so the step is on record whoever ran the command.

    Args:
        line: What was done.
    """
    click.echo(f"noust: {line}", err=True)
    try:
        import syslog

        syslog.openlog("noust-names", 0, syslog.LOG_DAEMON)
        syslog.syslog(syslog.LOG_NOTICE, line)
    except OSError as exc:
        log.debug("Could not write to syslog: %s", exc)


def main(argv: list[str] | None = None) -> int:
    """
    Run the CLI and turn a Noust error into an exit code.

    The boundary lives here so that no command has to wrap itself, which is
    what produced three hundred blind excepts across the tree.

    Args:
        argv: Arguments, defaulting to sys.argv.

    Returns:
        Process exit code.
    """
    try:
        if not _is_asking_for_help(list(sys.argv[1:] if argv is None else argv)):
            # Before any command reads a path: a server whose data 3.x never moved would get an
            # empty store beside the real one (core/retired_names.py).
            retired_names.require_moved()
        return cli.main(args=argv, standalone_mode=False, complete_var="_NOUST_COMPLETE") or 0
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except click.Abort:
        click.echo("Cancelled", err=True)
        return 130
    except NoustError as exc:
        logger = Logger(verbose="-v" in (argv or sys.argv) or "--verbose" in (argv or sys.argv))
        logger.error(exc.message)
        if exc.details:
            logger.info(exc.details)
        # A system error is never paraphrased: nginx's, systemd's or psql's
        # own output is shown verbatim, exactly like the API's ErrorResponse
        # carries it in its own "output" field (noust.web.api.deps.error_response).
        if exc.output:
            logger.blank()
            for line in exc.output.rstrip("\n").splitlines():
                logger._write(logger._colorize(line, Colors.DIM))
        return 1
    except KeyboardInterrupt:
        click.echo("\nInterrupted", err=True)
        return 130


def entrypoint() -> None:
    """Console script entry point."""
    args = sys.argv[1:]
    # The first line of the files Noust wrote before 3.0, once (name_migration). Only on a
    # server whose data has been moved: where it has not, the command that follows refuses to
    # start, and writing a state file there would be the empty store beside the real one that
    # refusal exists to prevent.
    if not _is_asking_for_help(args):
        try:
            retired_names.require_moved()
        except ConfigError:
            pass
        else:
            # Imported here and not at the top of the function: it reaches every manager (about
            # two hundred modules), and a command line that only asks for the version or the
            # help, or runs on a server whose data is not moved, never gets this far.
            from noust.managers.name_migration import run_automatically as run_names_automatically

            run_names_automatically(args, _announce_names)

    checker = None
    try:
        from noust.core.update_checker import UpdateChecker
    except ImportError as exc:
        log.debug("Update checker unavailable: %s", exc)
    else:
        # Decided before the command runs: under --json or with output
        # piped, the banner would corrupt what a program reads, so the
        # request that could only feed it is not made either.
        if UpdateChecker.should_announce(sys.argv[1:]):
            checker = UpdateChecker
            checker.start_background_check()

    exit_code = main()

    if checker is not None:
        checker.show_update_if_available(timeout=0.3)

    sys.exit(exit_code)
