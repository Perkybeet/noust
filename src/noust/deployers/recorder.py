# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Deployment history recording: one row per attempt, with its build log captured.

This lives with the pipeline rather than in the callers on purpose (rule 3):
``BaseDeployer.deploy()``, ``BaseDeployer.update()`` and
``RollbackManager.rollback()`` all record through :class:`DeploymentRecorder`,
so the CLI, the panel and a webhook share one implementation and only differ in
the ``trigger`` they pass down. A per-caller copy is how the panel and the CLI
would come to disagree about what happened on the machine.

Two guarantees shape everything here:

- **Recording never fails a deployment.** The history is an account of the
  operation, not part of it. Every store or filesystem failure inside the
  recorder is caught at this boundary, logged as a warning, and the deployment
  continues; a broken history database must not take deploys down with it.
- **The captured log is complete even when the console is quiet.** The build
  output the runner streams goes through ``Logger.output``, and the steps' own
  detail through ``Logger.substep`` and ``command_output``: the console drops all
  of it unless ``--verbose`` was given. :class:`CapturingLogger` therefore
  mirrors that detail to the recording sink as well, so the file always holds
  what the operator will need after a failure. ``Logger.debug`` is the one
  exception, on purpose: it is for whoever debugs Noust and goes to the debug
  log (``noust.core.logger.DEBUG_LOG``), never into the file a person reads.
- **What is recorded carries no secret.** The build runs with the
  application's environment, and the log and the error text are readable with
  the panel's ``read`` scope. Every line and the error pass through a
  :class:`~noust.core.redact.Scrubber` on their way to disk and to the store.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

from noust.core import app_rollout_store, cancellation, delivery, delivery_store, deploy_guard
from noust.core.deploy_events import (
    DeployEvent,
    DeployEventKind,
    current_operation,
    publish,
)
from noust.core.exceptions import (
    DeploymentCancelled,
    DeploymentError,
    NoustError,
    RolledBackError,
)
from noust.core.fs import DryRunFileSystem, FileSystem, get_fs
from noust.core.logger import Icons, Logger
from noust.core.redact import (
    Scrubber,
    app_secret_values,
    scrubber_for,
    secret_env_values,
)
from noust.core.store import DeploymentStatus, NoustStore

#: How many history rows, and their log files, survive per domain when neither the
#: application nor the server (``deploy.history_keep``) says another number.
DEFAULT_KEEP = 20

#: Modes for the captured logs. Build output can echo secrets, so the files are
#: not world readable; group access stays so an admin group can read them.
LOG_DIR_MODE = 0o750
LOG_FILE_MODE = 0o640

#: Answers ``(git_commit, git_branch)`` for the deployed tree, or Nones.
GitInfo = Callable[[], tuple[str | None, str | None]]

#: Answers the environment the deployment's commands currently run with.
EnvSource = Callable[[], Mapping[str, Any] | None]

#: The recording the code running now belongs to, set by :func:`recording` for the length of the
#: block. A deployer learns what it is deploying in the middle of a pipeline several layers away
#: from where the recorder was opened, and says so through :func:`note_source` rather than being
#: handed the recorder through every class in between.
_ACTIVE: ContextVar[DeploymentRecorder | None] = ContextVar("noust_active_recording", default=None)

#: What the recorder treats as "the history could not be written": the store's
#: own errors, the SQLite errors underneath it, and filesystem trouble around
#: the log file. Anything else is a bug and must surface.
_RECORDING_ERRORS = (NoustError, OSError, sqlite3.Error)


def _history_keep(store: NoustStore, domain: str) -> int:
    """
    Say how many history rows an application keeps.

    Args:
        store: The store.
        domain: The application.

    Returns:
        Its own number, else the server's; :data:`DEFAULT_KEEP` when neither can be read,
        because the history is bookkeeping and a deployment never fails for it.
    """
    try:
        return app_rollout_store.history_keep_for(domain, store=store)
    except _RECORDING_ERRORS:
        return DEFAULT_KEEP


class CapturingLogger(Logger):
    """
    A logger whose complete output can be mirrored to a sink.

    ``Logger.debug``, ``substep`` and ``command_output`` return before writing
    anything unless the logger is verbose, so a plain logger cannot feed a
    build log: the streamed npm output would only be captured when the operator
    happened to pass ``--verbose``. This subclass sends the suppressed detail
    to the sink too, formatted the way the verbose console would have shown it,
    while the console keeps exactly the behaviour it had.
    """

    def __init__(
        self,
        verbose: bool = False,
        no_color: bool = False,
        log_file: Path | None = None,
        stream: TextIO | None = None,
    ):
        """
        Initialize the logger.

        Args:
            verbose: Enable verbose console output.
            no_color: Disable colored output.
            log_file: Optional file path to write logs to.
            stream: Output stream, as in :class:`~noust.core.logger.Logger`.
        """
        super().__init__(verbose=verbose, no_color=no_color, log_file=log_file, stream=stream)
        self._sink: Callable[[str], None] | None = None

    def attach_sink(self, sink: Callable[[str], None]) -> None:
        """
        Mirror every line this logger emits to a callable.

        Args:
            sink: Called once per line, colour codes already stripped.
        """
        self._sink = sink

    def detach_sink(self) -> None:
        """Stop mirroring. Safe to call when no sink is attached."""
        self._sink = None

    def _write(self, message: str, newline: bool = True) -> None:
        """
        Write a message, mirroring it to the sink when one is attached.

        Args:
            message: The rendered message.
            newline: Whether a newline follows.
        """
        if self._sink is not None:
            self._sink(self._strip_ansi(message))
        super()._write(message, newline)

    def step(self, current: int, total: int, message: str, icon: str = "") -> None:
        """
        Log a step, capturing it without its icon.

        The icon decorates a terminal; the captured log is read in a browser, a file or
        an email, where no emoji font is promised and it rendered as an empty box.

        Args:
            current: Current step number.
            total: Total number of steps.
            message: Step description.
            icon: Icon for the terminal only.
        """
        sink = self._sink
        self._sink = None
        try:
            super().step(current, total, message, icon)
        finally:
            self._sink = sink
        if sink is not None:
            sink(f"[{current}/{total}] {message}...")

    def debug(self, message: str) -> None:
        """
        Log a debug message to the debug log and, when verbose, the console; never the recording.

        The recording is what the operator reads after a deployment. A debug line used to be
        mirrored into it, so a zero-downtime log said "[DEBUG] Could not tell which process
        listens on port 3001" to someone who only wanted to know whether it went through.
        What an operator needs is said with :meth:`substep`, :meth:`output` or a warning.

        Args:
            message: Debug message.
        """
        sink = self._sink
        self._sink = None
        try:
            super().debug(message)
        finally:
            self._sink = sink

    def output(self, line: str) -> None:
        """
        Log one line of a command's output, capturing it even when the console drops it.

        Args:
            line: The line, without its newline.
        """
        if self._sink is not None and not self.verbose:
            self._sink(f"        {line}")
        super().output(line)

    def substep(self, message: str) -> None:
        """
        Log a substep, capturing it even when the console drops it.

        Args:
            message: Substep description.
        """
        if self._sink is not None and not self.verbose:
            self._sink(f"      {Icons.ARROW} {message}")
        super().substep(message)

    def command_output(self, stdout: str, stderr: str) -> None:
        """
        Log command output, capturing it even when the console drops it.

        Args:
            stdout: Command standard output.
            stderr: Command standard error output.
        """
        if self._sink is not None and not self.verbose:
            for stream_text in (stdout, stderr):
                if not stream_text or not stream_text.strip():
                    continue
                for line in stream_text.rstrip("\n").split("\n"):
                    self._sink(f"        {line}")
        super().command_output(stdout, stderr)


class DeploymentRecorder:
    """
    Records one deployment attempt: a history row plus a captured build log.

    Lifecycle: :meth:`start` creates the row in ``running`` state, opens
    ``{log_root}/{domain}/{deployment_id}.log`` through the filesystem seam
    (0640 inside a 0750 directory) and attaches itself to the logger so every
    pipeline line lands in the file with a timestamp. :meth:`finish_success` or
    :meth:`finish_failure` closes the row with the outcome and the failing
    step's error verbatim, then rotates: the oldest rows beyond ``keep`` are
    pruned and their log files deleted with them.

    **Rollback semantics.** A rollback is recorded as its own deployment row -
    it is an operation somebody triggered, with its own outcome and its own
    log - never by rewriting the history of the deploy it reverts. On success
    the caller additionally flips the most recent ``success`` row of the
    domain, the build the rollback discards, to ``rolled_back`` via
    :meth:`mark_previous_success_rolled_back`; when no such row exists (the
    history predates recording) nothing is marked and the rollback row alone
    tells the story.

    **Error boundary.** Recording never fails the deployment it records. Every
    public method catches the store, SQLite and filesystem errors, reports one
    warning through the logger, and lets the operation continue unrecorded.

    Under ``--dry-run`` nothing is recorded at all: a rehearsal that leaves
    history rows behind is a rehearsal that changed the machine.
    """

    def __init__(
        self,
        store: NoustStore,
        domain: str,
        trigger: str,
        *,
        logger: Logger,
        fs: FileSystem | None = None,
        git_info: GitInfo | None = None,
        commit_message: Callable[[], str | None] | None = None,
        release_id: Callable[[], str | None] | None = None,
        job_id: str | None = None,
        log_root: Path | None = None,
        keep: int | None = None,
        env: EnvSource | None = None,
        operation: str | None = None,
    ) -> None:
        """
        Initialize the recorder for one deployment attempt.

        Args:
            store: The store the history row is written to.
            domain: Domain being deployed.
            trigger: What initiated the run: ``cli``, ``panel`` or ``webhook``.
            logger: The logger the pipeline reports through. When it is a
                :class:`CapturingLogger` its full output is captured to the
                log file; a plain logger still gets a row, just no line capture.
            fs: Filesystem the log file and directory are created through.
                Defaults to the process-wide one.
            git_info: Optional callable answering the commit and branch of the
                deployed tree, asked once when the recording finishes, because
                the checkout only exists after the fetch step has run.
            commit_message: Optional callable answering the subject line of
                the deployed commit, asked at the same time as ``git_info``
                and for the same reason. None for a source that is not git.
            release_id: Optional callable answering the release this
                deployment built, asked once when the recording finishes,
                because the release is only staged once the fetch step has
                run. None for an in-place deployment.
            job_id: The background job that started this deployment, when one
                did. Known upfront, unlike the release and the commit.
            log_root: Where the logs live. Defaults to ``deploy-logs`` next to
                the store's database file, so the logs land in ``/var/lib/noust``
                on a system install and inside ``tmp_path`` in a test, without
                either having to say so.
            keep: How many history rows and log files survive per domain. None
                takes the application's own number, else the server's
                (``deploy.history_keep``).
            env: Optional callable answering the environment the deployment's
                commands run with, asked again before every captured line:
                a fresh deploy replaces it mid-pipeline with what it generated
                from ``.env.example``, and the build that follows prints from
                the new one. The application's stored ``.env`` and Noust's own
                credentials are scrubbed whether or not this is given.
            operation: What this deployment is (``deploy``, ``update``,
                ``rollback``, ``activate`` or ``migrate``), announced with every
                event so a notification can name it. None takes what the
                enclosing :func:`~noust.core.deploy_events.operation` says,
                which is how an update names the recorder its deployer builds.
        """
        self._store = store
        self._domain = domain
        self._trigger = trigger
        self._rolled_back = False
        self._cancelled = False
        self._cancelled_by: str | None = None
        self._logger = logger
        self._fs = fs if fs is not None else get_fs()
        self._git_info = git_info
        self._commit_message_reader = commit_message
        self._release_id_reader = release_id
        self._job_id = job_id
        self._log_root = log_root if log_root is not None else store.db_path.parent / "deploy-logs"
        self._keep = keep if keep is not None else _history_keep(store, domain)
        self._deployment_id: int | None = None
        self._log_path: Path | None = None
        self._handle: TextIO | None = None
        self._captured: list[CapturingLogger] = []
        self._finished = False
        self._env_source = env
        self._scrubbed_env: Mapping[str, Any] | None = None
        self._scrubber = Scrubber()
        self._operation = operation or current_operation()
        self._started_at: float | None = None
        # The failure's message and the rest of it, scrubbed apart, for the
        # notification that tells the two apart.
        self._failure_parts: tuple[str, str] | None = None

    @property
    def deployment_id(self) -> int | None:
        """The id of the history row, or None when nothing is being recorded."""
        return self._deployment_id

    @property
    def scrubber(self) -> Scrubber:
        """What takes the secrets out of this recording; another one once it has started."""
        return self._scrubber

    def start(self, *, git_branch: str | None = None) -> None:
        """
        Create the history row and open the captured log.

        Args:
            git_branch: Branch requested for the deployment, when known. The
                branch actually checked out overrides it at finish time.
        """
        if isinstance(self._fs, DryRunFileSystem):
            self._logger.debug("Rehearsal: deployment history is not recorded")
            return

        self._scrubber = scrubber_for(self._domain)
        self._started_at = time.monotonic()
        try:
            deployment_id = self._store.record_deployment_start(
                self._domain, self._trigger, git_branch=git_branch, job_id=self._job_id
            )
            self._deployment_id = deployment_id
            self._open_log(deployment_id)
        except _RECORDING_ERRORS as exc:
            self._abandon(exc)
            return

        self.also_capture(self._logger)
        self._announce(DeployEventKind.STARTED, branch=git_branch)

    def also_capture(self, logger: Logger) -> None:
        """
        Mirror another component's logger into this recording.

        A rollback rebuilds through a deployer of its own; attaching that
        deployer's logger here puts the rebuild output in the rollback's log.

        Args:
            logger: The logger to capture. A logger that is not a
                :class:`CapturingLogger` is left alone.
        """
        if isinstance(logger, CapturingLogger) and self._handle is not None:
            logger.attach_sink(self._write_line)
            self._captured.append(logger)

    def annotate(self, *, git_commit: str | None = None, git_branch: str | None = None) -> None:
        """
        Record facts learned while the deployment runs.

        Args:
            git_commit: Commit being deployed (short hash), when known.
            git_branch: Branch being deployed, when known.
        """
        if self._deployment_id is None:
            return
        try:
            self._store.annotate_deployment(
                self._deployment_id, git_commit=git_commit, git_branch=git_branch
            )
        except _RECORDING_ERRORS as exc:
            self._warn(exc)

    def note_source(self) -> None:
        """
        Record what the source says about this deployment, now that it has been fetched.

        The commit, its branch and subject and the release being built are known the moment
        the source is in place, and the row of a deployment that runs for minutes was empty of
        all of them until it ended: its page had no commit to show. The same facts are read
        again when the deployment finishes, when the tree is the final word.
        """
        if self._deployment_id is None or self._finished:
            return
        try:
            self._record_source()
        except _RECORDING_ERRORS as exc:
            self._warn(exc)

    def _record_source(self) -> tuple[str | None, str | None, str | None, str | None]:
        """
        Read the commit, branch, subject and release from the deployer, and put them on the row.

        Returns:
            ``(commit, branch, subject, release)``, each None when the deployer cannot say.

        Raises:
            NoustError: The store refused the write.
            sqlite3.Error: The history database failed.
        """
        git_commit, git_branch = self._collect_git_info()
        commit_message = self._collect_commit_message()
        release_id = self._collect_release_id()
        if self._deployment_id is not None and (
            git_commit or git_branch or commit_message or release_id
        ):
            self._store.annotate_deployment(
                self._deployment_id,
                git_commit=git_commit,
                git_branch=git_branch,
                commit_message=commit_message,
                release_id=release_id,
            )
        return git_commit, git_branch, commit_message, release_id

    def mark_previous_success_rolled_back(self) -> None:
        """
        Flip the domain's most recent ``success`` row to ``rolled_back``.

        Called by the rollback path once the restore succeeded: the newest
        successful deployment is the build the rollback just discarded. The
        recording's own row is never a candidate. When no ``success`` row
        exists there is nothing to mark, and that is not an error.
        """
        try:
            deploy_guard.pause_after_rollback(self._domain, store=self._store)
            for record in self._store.list_deployments(self._domain, limit=self._keep):
                if record.id is None or record.id == self._deployment_id:
                    continue
                if record.status == DeploymentStatus.SUCCESS.value:
                    self._store.mark_deployment_rolled_back(record.id)
                    return
        except _RECORDING_ERRORS as exc:
            self._warn(exc)

    def finish_success(self) -> None:
        """Close the recording with a ``success`` outcome and rotate."""
        self._finish(DeploymentStatus.SUCCESS.value, None)

    def finish_failure(self, error: BaseException | str) -> None:
        """
        Close the recording with a ``failed`` outcome and rotate.

        Args:
            error: What the failing step raised. Stored verbatim but for its
                secrets - for a :class:`~noust.core.exceptions.NoustError` that
                includes its details, which carry the build tool's own output.
        """
        # A fresh deploy wrote its .env during the run; read it again so a
        # value generated there is known before the error is stored.
        self._scrubber.add(app_secret_values(self._domain))
        if isinstance(error, BaseException) and cancellation.is_cancellation(error):
            self._finish_cancelled(error)
            return
        # The row says failed either way; the announcement says whether the
        # application is still up on what served before.
        self._rolled_back = isinstance(error, RolledBackError)
        self._failure_parts = self._split_failure(error)
        self._finish(DeploymentStatus.FAILED.value, self._scrub(str(error)))

    def _finish_cancelled(self, error: BaseException) -> None:
        """
        Close the recording of a deployment an operator cancelled.

        The row ends ``failed`` (its status column cannot say anything else
        on a store older than 4.0) and carries when and by whom it was
        cancelled; the error is the cancellation's own sentence, not the
        runner's "command cancelled".

        Args:
            error: The cancellation, or the failure that followed one.
        """
        who = cancellation.cancelled_by(error)
        if who == delivery.TIME_LIMIT_ACTOR:
            # The server's own limit stopped it: a deployment that failed, not one
            # somebody decided to cancel, so the row carries no cancellation.
            stopped = DeploymentError(
                delivery.stopped_by_time_limit(
                    self._operation, self._domain, delivery.current().max_minutes
                )
            )
            self._failure_parts = self._split_failure(stopped)
            self._finish(DeploymentStatus.FAILED.value, self._scrub(str(stopped)))
            return
        cancelled = (
            error
            if isinstance(error, DeploymentCancelled)
            else DeploymentCancelled(
                f"The {self._operation} of {self._domain} was cancelled"
                + (f" by {who}" if who else ""),
                "Nothing that was serving was touched; the release that was being built "
                "was removed.",
            )
        )
        self._cancelled_by = who
        self._cancelled = True
        self._failure_parts = self._split_failure(cancelled)
        self._finish(DeploymentStatus.FAILED.value, self._scrub(str(cancelled)))

    def _split_failure(self, error: BaseException | str) -> tuple[str, str]:
        """
        Separate a failure's own sentence from the output it carries.

        Args:
            error: What the failing step raised.

        Returns:
            ``(message, output)``, each scrubbed. The output is the tool's own
            words when the error carries them (``NoustError.output``) and its
            details otherwise - the health gate's evidence lives there.
        """
        if isinstance(error, NoustError):
            message, output = error.message, error.output or error.details or ""
        else:
            message, output = str(error), ""
        return self._scrub(message), self._scrub(output)

    # Internals -------------------------------------------------------------

    def _open_log(self, deployment_id: int) -> None:
        """
        Create the log file through the seam and open it for appending.

        The file is created empty via the filesystem seam so the mode is
        applied at creation and a rehearsal leaves nothing behind; appending
        afterwards uses a plain handle, the same pattern the store uses for
        its database file.

        Args:
            deployment_id: Id of the row this log belongs to, which names it.
        """
        directory = self._log_root / self._domain
        self._fs.make_dir(directory, mode=LOG_DIR_MODE, parents=True)
        path = directory / f"{deployment_id}.log"
        self._fs.write_text(path, "", mode=LOG_FILE_MODE)
        if not path.exists():
            # The seam declined to create it; record the row without a log.
            return
        self._log_path = path
        self._handle = path.open("a", encoding="utf-8")
        self._store.annotate_deployment(deployment_id, log_path=str(path))

    def _scrub(self, text: str) -> str:
        """
        Remove every secret this recording knows of from a piece of text.

        Args:
            text: A log line or the failure text.

        Returns:
            The text with each secret value replaced.
        """
        current = self._env_source() if self._env_source is not None else None
        # Identity, not equality: the pipeline replaces the mapping when it
        # changes it, and classifying every variable again for each of the
        # thousands of lines an npm install prints would be the slow part.
        if current is not None and current is not self._scrubbed_env:
            self._scrubber.add(secret_env_values(current))
            self._scrubbed_env = current
        return self._scrubber.scrub(text)

    def _write_line(self, line: str) -> None:
        """
        Append one timestamped, scrubbed line to the captured log.

        Args:
            line: The line, colour codes already stripped.
        """
        if self._handle is None:
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = self._scrub(line)
        try:
            # A rendered table or rule arrives as one multi-line message;
            # every line of the file gets its own timestamp regardless.
            for piece in line.replace("\r", "").split("\n"):
                self._handle.write(f"[{stamp}] {piece}\n")
            self._handle.flush()
        except OSError as exc:
            # Capture must never break the build it is recording.
            self._close_log()
            self._warn(exc)

    def _finish(self, status: str, error: str | None) -> None:
        """
        Detach, close the row with its outcome, and rotate the history.

        Args:
            status: Final status for the row.
            error: The failure, verbatim, when there was one.
        """
        self._detach()
        self._close_log()
        if self._deployment_id is None or self._finished:
            return
        self._finished = True
        git_commit: str | None = None
        git_branch: str | None = None
        commit_message: str | None = None
        release_id: str | None = None
        try:
            git_commit, git_branch, commit_message, release_id = self._record_source()
            self._store.finish_deployment(self._deployment_id, status, error=error)
            if status == DeploymentStatus.SUCCESS.value:
                # What the application now runs with, to tell later what it has
                # been told since (the pending changes of the console).
                from noust.deployers import pending_changes

                pending_changes.record_applied(self._domain, self._deployment_id, store=self._store)
            if self._cancelled:
                delivery_store.mark_deployment_cancelled(
                    self._deployment_id, self._cancelled_by, store=self._store
                )
            self._rotate()
        except _RECORDING_ERRORS as exc:
            self._warn(exc)
        if status == DeploymentStatus.SUCCESS.value:
            kind = DeployEventKind.SUCCEEDED
        elif self._rolled_back:
            kind = DeployEventKind.ROLLED_BACK
        else:
            kind = DeployEventKind.FAILED
        duration = time.monotonic() - self._started_at if self._started_at is not None else None
        message, output = self._failure_parts or (None, None)
        self._announce(
            kind,
            commit=git_commit,
            branch=git_branch,
            error=error,
            commit_message=commit_message,
            release_id=release_id,
            duration_s=duration,
            error_message=message,
            error_output=output,
        )

    def _announce(
        self,
        kind: DeployEventKind,
        *,
        commit: str | None = None,
        branch: str | None = None,
        error: str | None = None,
        commit_message: str | None = None,
        release_id: str | None = None,
        duration_s: float | None = None,
        error_message: str | None = None,
        error_output: str | None = None,
    ) -> None:
        """
        Publish a deployment event for this recording.

        Args:
            kind: What happened.
            commit: The commit deployed, when known.
            branch: The branch deployed, when known.
            error: The scrubbed failure, when it failed.
            commit_message: The subject of the commit deployed, when known.
            release_id: The release built, when there is one.
            duration_s: How long the deployment took, once it ended.
            error_message: The failure's own sentence, scrubbed.
            error_output: The rest of the failure, scrubbed.
        """
        publish(
            DeployEvent(
                kind=kind,
                domain=self._domain,
                deployment_id=self._deployment_id,
                trigger=self._trigger,
                commit=commit,
                branch=branch,
                error=error,
                job_id=self._job_id,
                operation=self._operation,
                duration_s=duration_s,
                commit_message=commit_message,
                release_id=release_id,
                error_message=error_message,
                error_output=error_output,
                cancelled=self._cancelled,
            )
        )

    def _collect_git_info(self) -> tuple[str | None, str | None]:
        """
        Ask the caller-provided reader for the deployed commit and branch.

        Returns:
            ``(commit, branch)``, each None when unknown. A reader that fails
            is reported at debug level and treated as unknown: missing git
            metadata must not cost the row its outcome.
        """
        if self._git_info is None:
            return None, None
        try:
            return self._git_info()
        except (NoustError, OSError) as exc:
            self._logger.debug(f"Could not read git information: {exc}")
            return None, None

    def _collect_commit_message(self) -> str | None:
        """
        Ask the caller-provided reader for the subject of the deployed commit.

        Returns:
            The subject line, or None when there is no reader, the source is
            not git, or the reader fails - which is reported at debug level
            and treated as unknown, the same as a git_info failure.
        """
        if self._commit_message_reader is None:
            return None
        try:
            return self._commit_message_reader()
        except (NoustError, OSError) as exc:
            self._logger.debug(f"Could not read the commit subject: {exc}")
            return None

    def _collect_release_id(self) -> str | None:
        """
        Ask the caller-provided reader for the release this deployment built.

        Returns:
            The release id, or None when there is no reader, the application
            is not on the releases layout, or the reader fails - reported at
            debug level and treated as unknown, never as a reason to fail the
            deployment that already ran.
        """
        if self._release_id_reader is None:
            return None
        try:
            return self._release_id_reader()
        except (NoustError, OSError) as exc:
            self._logger.debug(f"Could not read the release id: {exc}")
            return None

    def _rotate(self) -> None:
        """Prune rows beyond ``keep`` and delete the log files they leave behind."""
        self._store.prune_deployments(self._domain, keep=self._keep)

        directory = self._log_root / self._domain
        if not directory.is_dir():
            return

        survivors = {
            record.id for record in self._store.list_deployments(self._domain, limit=self._keep)
        }
        for candidate in directory.glob("*.log"):
            try:
                candidate_id = int(candidate.stem)
            except ValueError:
                # Not one of ours; leave it alone.
                continue
            if candidate_id not in survivors:
                self._fs.remove(candidate)

    def _detach(self) -> None:
        """Withdraw the sink from every logger it was attached to."""
        for logger in self._captured:
            logger.detach_sink()
        self._captured = []

    def _close_log(self) -> None:
        """Close the log handle, tolerating a handle that is already gone."""
        if self._handle is None:
            return
        try:
            self._handle.close()
        except OSError as exc:
            self._logger.debug(f"Could not close the deployment log: {exc}")
        self._handle = None

    def _warn(self, exc: BaseException) -> None:
        """
        Report that the history could not be written, and carry on.

        Args:
            exc: What went wrong.
        """
        self._logger.warning(f"Deployment history could not be recorded: {exc}")

    def _abandon(self, exc: BaseException) -> None:
        """
        Give up on recording this deployment.

        Args:
            exc: What went wrong.
        """
        self._warn(exc)
        self._close_log()
        self._deployment_id = None
        self._log_path = None


class Recordable(Protocol):
    """What a deployer offers to be recorded: the attributes every deployer has."""

    @property
    def store(self) -> NoustStore:
        """The store the history row goes to."""

    @property
    def domain(self) -> str:
        """The domain being deployed."""

    @property
    def trigger(self) -> str:
        """Who asked: ``cli``, ``panel`` or ``webhook``."""

    @property
    def logger(self) -> Logger:
        """The logger the deployment reports through."""

    @property
    def fs(self) -> FileSystem:
        """The filesystem the deployment changes the machine through."""

    @property
    def job_id(self) -> str | None:
        """The background job that started this deployment, or None."""


def checkout_git_info(source_manager: object, path: Path) -> GitInfo:
    """
    Build the ``git_info`` of an application deployed in place.

    Args:
        source_manager: What reads the checkout: anything with the source
            manager's ``get_repo_info``. Test doubles stand in for it without
            implementing all of it, and one that cannot answer is "unknown",
            not an error.
        path: The checkout.

    Returns:
        A callable answering its short commit and branch, each None when the
        tree is not a checkout or cannot say.
    """

    def read() -> tuple[str | None, str | None]:
        reader = getattr(source_manager, "get_repo_info", None)
        if reader is None or path == Path():
            return None, None
        info = reader(path)
        return info.get("commit"), info.get("branch")

    return read


def recorder_for(
    deployer: Recordable,
    *,
    git_info: GitInfo | None = None,
    commit_message: Callable[[], str | None] | None = None,
    release_id: Callable[[], str | None] | None = None,
) -> DeploymentRecorder:
    """
    Build the recorder for one deploy or update of a deployer.

    The one construction site for every deployer: the base pipeline, the
    monorepo and the docker-compose deployers record the same way because
    they build their recorder here.

    Args:
        deployer: The deployer being recorded.
        git_info: Answers the commit and branch that were deployed.
        commit_message: Answers the subject of the deployed commit.
        release_id: Answers the release this deployment built, on the
            releases layout.

    Returns:
        A recorder wired to the deployer's store, logger, filesystem and the
        job that started it, if any, scrubbing the environment the deployer's
        commands run with.
    """
    return DeploymentRecorder(
        deployer.store,
        deployer.domain,
        deployer.trigger,
        logger=deployer.logger,
        fs=deployer.fs,
        git_info=git_info,
        commit_message=commit_message,
        release_id=release_id,
        job_id=deployer.job_id,
        # getattr: env_vars is what every real deployer passes its commands,
        # but a duck-typed test double is Recordable without it.
        env=lambda: getattr(deployer, "env_vars", None),
    )


@contextmanager
def recording(
    recorder: DeploymentRecorder,
    *,
    git_branch: str | None = None,
    on_failure: Callable[[BaseException], None] | None = None,
    source_known: bool = False,
) -> Iterator[DeploymentRecorder]:
    """
    Record whatever runs inside the block as one deployment attempt.

    The row is opened on entry and closed with the outcome on the way out:
    success when the block returns, failure with the error verbatim when it
    raises, whatever it raises - an interrupted deploy is a failed one, not a
    row left "running" for ever. The error is re-raised unchanged.

    Args:
        recorder: The recorder, as built by :func:`recorder_for`.
        git_branch: Branch requested, when known.
        on_failure: Cleanup to run before the failure is recorded, such as
            abandoning a half-built release.
        source_known: The recorder's readers can already say which commit and release
            this is, because the operation is about one that exists (a rollback, a
            promotion, a migration) instead of one it is about to fetch. The row has
            them from the first moment.

    Yields:
        The recorder, for the block to annotate.
    """
    recorder.start(git_branch=git_branch)
    if source_known:
        recorder.note_source()
    token = _ACTIVE.set(recorder)
    try:
        try:
            with recorder.scrubber.learning():
                yield recorder
        except BaseException as exc:
            # Not handling: the failure is recorded and re-raised unchanged.
            if on_failure is not None:
                on_failure(exc)
            recorder.finish_failure(exc)
            raise
        recorder.finish_success()
    finally:
        _ACTIVE.reset(token)


def note_source() -> None:
    """
    Tell the deployment being recorded what its source turned out to be.

    Called by a deployer right after it has fetched the source. Outside a recording, or in a
    rehearsal that records nothing, it does nothing.
    """
    recorder = _ACTIVE.get()
    if recorder is not None:
        recorder.note_source()
