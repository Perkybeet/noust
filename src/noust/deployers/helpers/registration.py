# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Writing an app, its site and its service into the store.

Three near-identical "look it up, build the row, update or create" blocks lived
in the deployer. They are persistence, not deployment, so they live next to
each other here and the deployer just calls them.
"""

from __future__ import annotations

from pathlib import Path

from noust.core.config import SYSTEMD_DIR
from noust.core.permission_catalog import Permission
from noust.core.store import App, NoustStore, Service, Site
from noust.core.teams import Scope, ScopedStore, TeamStore
from noust.core.teams.ownership import bound_target
from noust.managers.app_names import require_name_for, require_new_app


class StoreRegistrar:
    """Persists the rows a deployment produces, keyed by their natural keys."""

    def __init__(self, store: NoustStore):
        """
        Args:
            store: The store to write to.
        """
        self.store = store

    def register_app(
        self,
        *,
        domain: str,
        app_type: str,
        source: str,
        branch: str | None,
        port: int | None,
        app_path: Path | None,
        webserver: str,
        ssl_enabled: bool,
        status: str,
        is_static: bool,
        env_vars: dict[str, str],
        layout: str | None = None,
        persistent_paths: list[str] | None = None,
        memory_max_mb: int | None = None,
        cpu_quota_percent: int | None = None,
        tasks_max: int | None = None,
        limits_given: bool = False,
        preview_parent: str | None = None,
        env_secret_marks: dict[str, bool] | None = None,
        initial_health: tuple[str | None, str | None, int | None] | None = None,
        compose_project: str | None = None,
    ) -> App:
        """
        Create or update the application row.

        The row is rebuilt from what this deployment knows, so everything it
        does not know is carried over from the existing row: the layout, the
        release retention, the persistent paths, the resource limits and the
        health check are the application's settings, not something a
        redeploy may reset.

        Args:
            domain: Natural key of the application.
            app_type: Deployer type identifier.
            source: Git URL or local path the code came from.
            branch: Git branch, when any.
            port: Listening port, or None for static sites.
            app_path: Directory the application lives in.
            webserver: ``nginx`` or ``apache``.
            ssl_enabled: Whether a certificate was requested.
            status: Lifecycle status to record.
            is_static: Whether the app is served straight off disk.
            env_vars: Environment variables recorded with the app.
            layout: ``inplace`` or ``releases``. None keeps the existing
                row's, or the in-place default for a new one.
            persistent_paths: Paths kept in ``shared/`` across releases. None
                keeps the existing row's, or none for a new one.
            memory_max_mb: ``MemoryMax`` for the unit this deployment creates,
                in MB. Ignored unless ``limits_given`` is true - three fields
                that default to None cannot otherwise tell "no limit" from
                "say nothing", and a redeploy that says nothing must not
                erase a limit set through ``PATCH .../limits``.
            cpu_quota_percent: ``CPUQuota``, in percent of one CPU. Same rule
                as ``memory_max_mb``.
            tasks_max: ``TasksMax``. Same rule as ``memory_max_mb``.
            limits_given: Whether the three limits above were part of this
                request at all, as opposed to simply unset. True only for a
                fresh deployment that named them explicitly (see
                ``CreateAppRequest``); a redeploy or an update never passes
                this, so the limits an operator set through the panel survive
                every later deploy of the same application.
            preview_parent: The application a new row is the preview of.
                Ignored for an existing row, whose link only
                :meth:`~noust.core.store.NoustStore.set_preview_parent` writes.
            env_secret_marks: The secret marks a new row starts with. Ignored
                for an existing row, like ``preview_parent``.
            initial_health: ``(path, expect, timeout)`` a new row's health
                check starts with, written through
                :meth:`~noust.core.store.NoustStore.set_app_health` (which
                validates) before anything is probed. Ignored for an existing
                row, like ``preview_parent``.
            compose_project: The Compose project a new row's stack runs as (its own name, which no
                other application's can be); an existing row keeps what it has, like
                ``preview_parent``.

        Returns:
            The stored application row.

        Raises:
            ValidationError: A new application would take the name of a unit of Noust's or the
                system's.
            DomainConflictError: A new application's name is, or hangs under, a name another team
                has, and whoever asked for it does not run the server; or it would be called on the
                server like another application.
        """
        existing = self.store.get_app(domain)
        if existing is None:
            require_new_app(domain, store=self.store, under_way=True)
            # Every way an application arrives ends here, a job asked by a person of a team included.
            require_name_for(
                domain, self._team_of_new_row(), Permission.APPS_MANAGE, store=self.store
            )
        app = App(
            id=existing.id if existing else None,
            domain=domain,
            app_type=app_type,
            source=source,
            branch=branch,
            port=port if not is_static else None,
            app_path=str(app_path),
            webserver=webserver,
            ssl_enabled=ssl_enabled,
            status=status,
            is_static=is_static,
            env_vars=env_vars,
        )
        if existing:
            app.layout = existing.layout
            app.keep_releases = existing.keep_releases
            app.persistent_paths = list(existing.persistent_paths)
            app.memory_max_mb = existing.memory_max_mb
            app.cpu_quota_percent = existing.cpu_quota_percent
            app.tasks_max = existing.tasks_max
            app.health_path = existing.health_path
            app.health_expect = existing.health_expect
            app.health_timeout = existing.health_timeout
        if layout is not None:
            app.layout = layout
        if persistent_paths is not None:
            app.persistent_paths = list(persistent_paths)
        if limits_given:
            app.memory_max_mb = memory_max_mb
            app.cpu_quota_percent = cpu_quota_percent
            app.tasks_max = tasks_max
        if existing:
            # created_at belongs to the first deployment, not to this one.
            app.created_at = existing.created_at
            return self.store.update_app(app)
        app.preview_parent = preview_parent
        app.env_secret_marks = dict(env_secret_marks or {})
        app.compose_project = compose_project
        created = self.store.create_app(app)
        if initial_health is not None and any(value is not None for value in initial_health):
            path, expect, timeout = initial_health
            self.store.set_app_health(created.domain, path=path, expect=expect, timeout=timeout)
            created.health_path, created.health_expect, created.health_timeout = initial_health
        return created

    def _team_of_new_row(self) -> int | None:
        """
        Returns:
            The team a row created now goes to: the one the job was queued for, else the default.
        """
        bound = bound_target()
        project = bound[0] if bound else TeamStore(self.store).default_target().project_id
        return ScopedStore(Scope.everything(), self.store).team_of_project(project)

    def register_site(
        self,
        *,
        domain: str,
        webserver: str,
        template: str,
        app_path: Path | None,
        port: int,
        with_ssl: bool,
    ) -> Site:
        """
        Create or update the site row for a domain.

        Args:
            domain: Natural key of the site.
            webserver: ``nginx`` or ``apache``.
            template: Template the config was rendered from. ``static`` means
                the site serves files rather than proxying.
            app_path: Document root for static sites.
            port: Upstream port for proxied sites.
            with_ssl: Whether the written config enables TLS.

        Returns:
            The stored site row.
        """
        from noust.managers.apache_manager import ApacheManager
        from noust.managers.nginx_manager import NginxManager

        # The manager is the one place a domain becomes a file (rule 4): it knows
        # Apache's ".conf" and an adopted site's own name ("proggest").
        manager = NginxManager() if webserver == "nginx" else ApacheManager()
        is_static = template == "static"
        app = self.store.get_app(domain)
        existing = self.store.get_site(domain)

        site = Site(
            id=existing.id if existing else None,
            app_id=app.id if app else None,
            domain=domain,
            webserver=webserver,
            config_path=str(manager.config_path(domain)),
            enabled=True,
            is_static=is_static,
            document_root=str(app_path) if is_static else None,
            proxy_port=port if not is_static else None,
            ssl_enabled=with_ssl,
            ssl_certificate=f"/etc/letsencrypt/live/{domain}/fullchain.pem" if with_ssl else None,
            ssl_key=f"/etc/letsencrypt/live/{domain}/privkey.pem" if with_ssl else None,
        )
        if existing:
            return self.store.update_site(site)
        return self.store.create_site(site)

    def register_service(
        self,
        *,
        domain: str,
        name: str,
        command: str,
        working_directory: Path | None,
        environment: dict[str, str],
        port: int,
        user: str,
        group: str,
    ) -> Service:
        """
        Create or update the systemd service row.

        Args:
            domain: Domain the service belongs to, used to link the app row.
            name: Service name, without the ``.service`` suffix.
            command: Resolved ExecStart command line.
            working_directory: Unit WorkingDirectory.
            environment: Environment written into the unit.
            port: Port the service listens on.
            user: Unit User.
            group: Unit Group.

        Returns:
            The stored service row.
        """
        app = self.store.get_app(domain)
        existing = self.store.get_service(name)

        service = Service(
            id=existing.id if existing else None,
            app_id=app.id if app else None,
            name=name,
            unit_file=str(SYSTEMD_DIR / f"{name}.service"),
            working_directory=str(working_directory),
            command=command,
            user=user,
            group=group,
            enabled=True,
            status="inactive",  # start() flips this once systemd confirms
            port=port,
            environment=environment,
        )
        if existing:
            return self.store.update_service(service)
        return self.store.create_service(service)

    def forget(self, *, domain: str, service_name: str | None) -> None:
        """
        Remove every row a deployment created for a domain.

        Args:
            domain: Domain whose app and site rows are removed.
            service_name: Service row to remove, when the deployment made one.
        """
        if service_name and self.store.get_service(service_name):
            self.store.delete_service(service_name)
        if self.store.get_site(domain):
            self.store.delete_site(domain)
        if self.store.get_app(domain):
            self.store.delete_app(domain)
