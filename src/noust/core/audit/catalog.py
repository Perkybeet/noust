# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The closed catalog of audit events.

ENS op.exp.8.r3.1 asks an operator to say which security events are audited,
and a free-form action string cannot answer that: before this catalog there
were some fifty call sites across fourteen files inventing names as they went,
and nothing could list them. Every event :func:`noust.core.audit.record`
accepts is declared here, with the category an auditor filters by, the syslog
severity it is shipped with and whether it is a sensitive read (revealing a
``.env``, exporting with secrets, reading the audit log itself).

An unknown name is a programming error. ``tests/test_audit_catalog.py`` scans
the source for literal event names and fails on one that is not declared; at
runtime an unknown name is still recorded, as ``audit.unknown_event`` with the
name it was given, so a missed declaration never loses an event.

Names are the RFC 5424 ``MSGID`` of the shipped message, so each one is
printable US-ASCII of at most 32 characters (RFC 5424 section 6.2.7); a test
holds every entry to it.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Syslog severities (RFC 5424, table 2) the catalog uses.
CRITICAL = 2
WARNING = 4
NOTICE = 5
INFO = 6

#: Every category, in the order ``noust audit events`` lists them.
CATEGORIES: tuple[str, ...] = (
    "access",
    "account",
    "config",
    "change",
    "read",
    "denial",
    "system",
    "host",
)

#: Longest name RFC 5424 accepts as a MSGID.
MAX_NAME_LENGTH = 32


@dataclass(frozen=True)
class EventSpec:
    """
    What the catalog says about one event.

    Attributes:
        category: One of :data:`CATEGORIES`.
        severity: Syslog severity of a successful occurrence. A failed or
            refused one is shipped at least at :data:`WARNING`.
        sensitive_read: The event records someone reading something secret.
        description: One sentence for the event table of ``docs/ENS.md``.
    """

    category: str
    severity: int
    description: str
    sensitive_read: bool = False


def _events(category: str, severity: int, entries: dict[str, str]) -> dict[str, EventSpec]:
    return {name: EventSpec(category, severity, text) for name, text in entries.items()}


def _reads(entries: dict[str, str]) -> dict[str, EventSpec]:
    return {
        name: EventSpec("read", INFO, text, sensitive_read=True) for name, text in entries.items()
    }


EVENTS: dict[str, EventSpec] = {
    # Access: every sign-in, credential and second-factor decision.
    **_events(
        "access",
        INFO,
        {
            "auth.login": "Sign-in to the console, successful or not.",
            "auth.logout": "Sign-out of a console session.",
            "auth.credential": "A credential was presented and checked.",
            "auth.elevate": "Sudo mode was confirmed for a session.",
            "auth.unlock": "A locked-out address or account was unlocked.",
            "auth.2fa.enroll": "A second factor enrolment was started.",
            "auth.2fa.confirm": "A second factor was confirmed.",
            "auth.2fa.backup_codes": "Backup codes for the second factor were issued.",
            "auth.password.change": "An account changed its own password.",
            "auth.password.reset_request": "A password reset link was asked for.",
            "auth.notice.accept": "The access notice was accepted.",
            "auth.session.revoke": "A console session was revoked.",
            "auth.session.timeout": "A console session expired.",
            "auth.revoke_all": "Every console session was revoked.",
            "auth.revoke_others": "Every other console session was revoked.",
            "auth.ws_ticket": "A single-use WebSocket ticket was issued.",
            "auth.passkey.login": "Sign-in with a passkey.",
            "auth.passkey.rename": "A passkey was renamed.",
            "auth.oidc.login": "Sign-in through an identity provider, successful or not.",
            "auth.ldap.login": "Sign-in against a directory, successful or not.",
            "auth.saml.login": "Sign-in through a SAML identity provider, successful or not.",
            "ws.connect": "A WebSocket handshake, accepted or refused.",
            "events.connect": "An event stream was refused because the credential already holds the most it may.",
        },
    ),
    **_events(
        "access",
        NOTICE,
        {
            "auth.2fa.disable": "The second factor was turned off.",
            "auth.mfa.reset": "An account's second factors were reset.",
            "auth.password.reset": "An account's password was reset by someone else.",
            "auth.password.reset_done": "An account chose a new password with a link mailed to it.",
            "auth.token.create": "An API token was issued.",
            "auth.token.revoke": "An API token was revoked.",
            "auth.token.update": "The networks an API token is accepted from were changed.",
            "auth.token.elevated": "An API token acted where sudo mode is asked, which only a token issued for it may.",
            "auth.token.undo": "What a token did was put back as it was: the applications it deployed went back.",
            "auth.passkey.register": "A passkey was registered.",
            "auth.passkey.remove": "A passkey was removed.",
            "auth.passkey.reset": "Every passkey of an account or of the master token was removed.",
            "auth.oidc.link": "A person at an identity provider was linked to an account.",
            "auth.oidc.unlink": "A person at an identity provider was unlinked from an account.",
            "auth.oidc.provision": "An account was created or activated by its first single sign-in.",
            "auth.ldap.link": "A person in a directory was linked to an account.",
            "auth.saml.link": "A person at a SAML identity provider was linked to an account.",
            "auth.saml.provision": "An account was created or activated by its first SAML sign-in.",
            "auth.ldap.provision": "An account was created or activated by its first sign-in against a directory.",
            "auth.scim.provision": "An identity provider provisioned a person's account, or switched it on again.",
            "auth.scim.link": "An identity provider's user was attached to an account that already had their e-mail.",
            "auth.scim.deprovision": "An identity provider switched an account off, or removed the person.",
            "auth.scim.update": "An identity provider changed a person or a group, or a request of it was not applied.",
        },
    ),
    **_events(
        "access",
        CRITICAL,
        {
            "auth.lockout": "Too many failed attempts locked an address or account out.",
            "auth.break_glass": "The access token was used.",
            "auth.passkey.clone": "A passkey's signature counter went back: it may be cloned.",
        },
    ),
    # Denials: requests refused before they reached what they asked for.
    **_events(
        "denial",
        WARNING,
        {
            "auth.csrf": "A cookie request arrived without a valid CSRF token.",
            "auth.scope": "A credential asked for more than its scope allows.",
            "auth.fleet": "A fleet token was refused.",
            "auth.elevation": "An action needing sudo mode was refused without it.",
            "auth.token.denied": "An API token was refused.",
            "auth.scim.denied": "A SCIM provisioning request with a token that is unknown or switched off was refused.",
            "http.request": "An HTTP request was refused by the address allow-list.",
            "websocket.request": "A WebSocket was refused by the address allow-list.",
            "http.denied.rate": "A request was refused by the rate limiter.",
            "http.denied.size": "A request body was over the size limit.",
            "http.denied.permission": "A request was refused by the role's permissions.",
            "http.denied.approval": "A request needing approval was refused without it.",
            "apps.source.denied": "Code from an origin this server does not allow was refused.",
            "auth.lockdown.denied": "A sign-in was refused while the console is locked down.",
            "audit.refused": "A change was refused because the audit trail could not take it.",
        },
    ),
    # Accounts and approvals.
    **_events(
        "account",
        NOTICE,
        {
            "user.create": "An account was created.",
            "user.invite": "An invitation to create an account was issued.",
            "user.activate": "An invitation was used to activate an account.",
            "user.update": "An account's details were changed.",
            "user.email": "The address an account's mail goes to was set or cleared.",
            "user.disable": "An account was disabled.",
            "user.enable": "An account was enabled.",
            "user.role_change": "An account's role was changed.",
            "user.unlock": "A locked account was unlocked.",
            "user.remove": "An account was removed.",
            "user.purge": "A removed account's personal data was purged.",
            "user.sod_exception": "A separation-of-duties exception was recorded.",
            "access.review": "A periodic review of accounts and roles was recorded.",
            "approval.request": "A four-eyes approval was requested.",
            "approval.approve": "A four-eyes request was approved.",
            "approval.reject": "A four-eyes request was rejected.",
            "approval.use": "An approved request was carried out.",
            "approval.expire": "A four-eyes request expired unused.",
            "approval.policy": "The approval policy for tokens and the built-in assistant was changed.",
            "team.create": "A team was created.",
            "team.update": "A team was renamed.",
            "team.delete": "A team was deleted.",
            "team.member.add": "An account was made a member of a team, or its role there changed.",
            "team.member.remove": "An account was taken out of a team.",
            "project.create": "A project was created in a team.",
            "project.update": "A project was renamed.",
            "project.delete": "A project was deleted.",
            "environment.create": "An environment was created in a project.",
            "environment.update": "An environment was renamed.",
            "environment.delete": "An environment was deleted.",
            "access.role.create": "A role was defined.",
            "access.role.update": "A role's permissions or details were changed.",
            "access.role.delete": "A role of the operator's own was removed.",
            "access.role.duplicate": "A role was copied into a role of the operator's own.",
            "access.role.reset": "A role Noust ships was put back to how it comes.",
            "access.role.offer": "The permissions a newer release offers a role were taken or left.",
            "access.bind": "An account was given a role on a team, a project, an environment or the server.",
            "access.unbind": "A role was taken from an account.",
            "auth.local_login.change": "The password and passkey sign-in was turned off or on.",
            "mcp.call": "A client called a tool through MCP, with an API token.",
            "mcp.settings": "MCP was turned on or off, or the groups of tools it offers changed.",
        },
    ),
    # Configuration of Noust itself.
    **_events(
        "config",
        NOTICE,
        {
            "config.update": "Configuration keys were changed through the console.",
            "config.change": "A configuration key was changed.",
            "config.clean": "Obsolete configuration keys were removed.",
            "security.profile.change": "The security profile was changed.",
            "security.framework.change": "A compliance framework was enabled or disabled.",
            "security.control.change": "A compliance control's own setting was changed.",
            "security.profile.exception": "An exception to the security profile was recorded.",
            "security.risk.accept": "A hardening finding was accepted as a risk.",
            "security.risk.revoke": "An accepted risk was withdrawn.",
            "audit.sink.change": "Where the audit log is shipped was changed.",
            "central.unlock": "A sealed central was unlocked.",
            "central.lock": "A central's secrets were locked.",
            "central.seal": "A central's secrets were sealed.",
            "central.unseal": "A central's secrets were unsealed.",
            "auth.sign_in_image.set": "The picture on the sign-in screen was set, or how it is drawn was changed.",
            "auth.sign_in_image.remove": "The picture on the sign-in screen was removed and the drawing came back.",
            "auth.oidc.config": "An identity provider was configured, changed or removed.",
            "auth.ldap.config": "A directory was configured, changed or removed.",
            "auth.saml.config": "A SAML identity provider was configured, changed or removed.",
            "auth.scim.config": "A SCIM provisioning source was configured, its token issued or replaced, or removed.",
            "notify.channel.set": "A notification channel was added or changed.",
            "notify.channel.remove": "A notification channel was removed.",
            "notify.topics.create": "Topics were created in a Telegram group for the subjects of a channel's messages.",
            "notify.console_url.set": "Where the links of the notifications open was set or cleared.",
            "alert.rule.set": "An alert rule was created or changed.",
            "alert.rule.remove": "An alert rule was removed.",
            "alert.rule.acknowledge": "A firing alert was taken, or handed back.",
            "logs.retention": "How long the journal keeps the logs was changed.",
            "probe.set": "A probe of an address was added or changed.",
            "probe.remove": "A probe of an address was removed.",
            "status_page.set": "The settings of the public status page were changed.",
            "status_page.publish": "The public status page was put on a name.",
            "status_page.unpublish": "The public status page was taken off its name.",
        },
    ),
    # Changes to applications and to the machine.
    **_events(
        "change",
        NOTICE,
        {
            "api.post": "A state-changing POST reached the API.",
            "api.put": "A state-changing PUT reached the API.",
            "api.patch": "A state-changing PATCH reached the API.",
            "api.delete": "A DELETE reached the API.",
            "job.queue": "A background job was queued.",
            "job.cancel": "A queued or running background job was cancelled.",
            "apps.create": "An application was deployed for the first time.",
            "apps.update": "An application was updated.",
            "apps.deploy": "A deployment of an application ran.",
            "apps.deploy.cancel": "A deployment that was building was asked to stop.",
            "apps.rollback": "An application was rolled back.",
            "apps.delete": "An application was deleted.",
            "apps.restart": "An application was restarted.",
            "apps.start": "An application was started.",
            "apps.stop": "An application was stopped.",
            "apps.migrate": "An application was moved onto releases.",
            "apps.limits": "An application's resource limits were changed.",
            "logs.drain": "A destination the logs of applications are shipped to was set, changed, tested or removed.",
            "apps.mounts": "A file or a server path mounted into an application was set, read or removed.",
            "apps.compose.document": "The Compose document of a stack Noust keeps was read or replaced.",
            "apps.files": "A file in an application's tree was read, written, uploaded, moved or deleted from the console.",
            "apps.process": "A process an application runs beside its web process was defined, scaled or removed.",
            "apps.hardening": "How much of systemd's sandbox an application's unit runs in was changed.",
            "apps.tuning": "The limits, capabilities and devices an application's unit is tuned with were changed.",
            "apps.disk_limit": "The disk limit an application's deploys are held to was set or removed.",
            "apps.disk_kernel_quota": "An application's disk limit was given to the kernel as a project quota, or taken off it.",
            "apps.replicas": "The number of copies an application runs of its web process was changed.",
            "apps.source": "An application's source was changed.",
            "apps.import": "An application was imported.",
            "apps.export": "An application was exported without its secrets.",
            "apps.env.update": "An application's environment was changed.",
            "apps.env.write": "An application's .env file was written.",
            "apps.env.marks": "Which environment variables are secret was changed.",
            "apps.sandbox": "An application's build sandbox was changed.",
            "apps.backup_before_update": "Whether an update copies a stack's databases first was changed.",
            "apps.update_backup": "Whether an update is refused when its backup fails was changed.",
            "apps.identity": "An application's own system account was given or taken away.",
            "apps.headless": "A Compose stack that publishes no port was recorded as a worker.",
            "apps.hooks": "An application's deploy hooks were set or cleared.",
            "apps.container": "A container application's image, build or runtime settings were changed.",
            "apps.build": "An application's build block (commands, base directory, runtime) was set or cleared.",
            "apps.build_cache": "An application's build cache was emptied.",
            "apps.compose": "A Compose stack's file, profiles or extra arguments were changed.",
            "apps.apply": "A declaration file was applied to an application (health check, limits, source options, build block, hooks, environment, domains, tasks).",
            "registry.add": "A container registry login was added.",
            "registry.update": "A container registry login was changed.",
            "registry.remove": "A container registry login was removed.",
            "registry.test": "A container registry login was tested against its registry.",
            "registry.attach": "The registry logins an application pulls with were set.",
            "push.setup": "This server was prepared to take git pushes: the account they log in as and its sshd block.",
            "push.enable": "An application was set to deploy from git pushes to this server.",
            "push.disable": "An application stopped deploying from git pushes to this server.",
            "push.key": "A key that may push to an application's repository was added or removed.",
            "releases.bundle": "A release was built without activating it and packed as a bundle for another server.",
            "releases.receive": "A release that another server built was received from a bundle and activated.",
            "releases.bundle.upload": "A release bundle built on another server finished arriving on this one.",
            "apps.packages": "The system packages an application needs were declared or changed.",
            "apps.packages_installed": "System packages an application needs were installed on the host.",
            "apps.rollout": "An application's deployment history, stop policy or pause-on-rollback setting was changed.",
            "deploys.pause": "What deploys an application by itself (pushes, tags, schedules) was paused.",
            "deploys.resume": "What deploys an application by itself was allowed to run again.",
            "deploys.freeze": "Deploys of an application, or of the whole server, were frozen for a stretch.",
            "deploys.unfreeze": "A freeze of deploys was lifted.",
            "deploys.schedule": "An application's scheduled update was set, changed or removed.",
            "deploys.scheduled": "An application's scheduled update ran, or was held, or was refused.",
            "deploys.frozen_override": "A deploy ran during a freeze because its operator said so.",
            "apps.source_options": "An application's source options (submodules, LFS, shallow clone, watch paths, skip markers) were changed.",
            "runtimes.install": "A language runtime was installed for applications to be pinned to.",
            "runtimes.remove": "An installed language runtime was removed.",
            "apps.adopt": "A Docker Compose stack that already ran was registered as it is.",
            "apps.adopt_site": "A site that already ran on nginx or Apache was registered as it is.",
            "apps.reclaim": "A Compose stack running outside its unit was handed back to it.",
            "apps.move": "An application, with its sites and databases, moved to another project.",
            "manifest.apply": "A manifest was applied from the console, as the person who asked.",
            "hooks.deploy": "A deploy webhook delivery was handled.",
            "hooks.github": "A GitHub App delivery was handled.",
            "hooks.secret.mint": "An application's webhook secret was created or rotated.",
            "hooks.secret.reveal": "An application's webhook secret was shown.",
            "hooks.registry.reveal": "The address a container registry is given, token included, was shown.",
            "hooks.secret.disable": "An application's webhook was disabled.",
            "services.create": "A service unit was created.",
            "services.update": "A service unit was changed.",
            "services.delete": "A service unit was deleted.",
            "services.start": "A service was started.",
            "services.stop": "A service was stopped.",
            "services.restart": "A service was restarted.",
            "sites.create": "A web server site was created.",
            "sites.webserver": "A site was translated and moved to the other web server.",
            "sites.webserver_handover": "Ports 80 and 443 were handed from one web server to the other.",
            "sites.update": "A web server site was changed.",
            "sites.delete": "A web server site was deleted.",
            "sites.enable": "A web server site was enabled.",
            "sites.disable": "A web server site was disabled.",
            "sites.policy": "A site's access policy, limits, headers or canonical name was changed.",
            "sites.unknown_hosts": "What answers a name no site serves was set or taken away.",
            "sites.http3": "The site that holds the shared HTTP/3 socket was written or removed.",
            "certs.client": "A client certificate authority was made, or a client certificate was issued or revoked.",
            "certs.ca": "The internal certificate authority was made or removed, or it signed a certificate.",
            "sites.waf": "The web application firewall's packages were installed or its shared rules written or removed.",
            "sites.policy.user": "An account of a site's basic authentication was added, changed or removed.",
            "sites.port": "The port a name of an application is proxied to was changed.",
            "domains.canonical": "Which spelling of a domain, www or the bare name, is served was changed.",
            "domains.enabled": "A name of an application was switched off, or on again, without being deleted.",
            "domains.certificate": "A name of an application was given a certificate of its own, or back to the shared one.",
            "certs.upload": "A certificate and its key were uploaded.",
            "certs.assign": "The certificate an application's site serves was chosen.",
            "certs.acme": "The certificate authority, the account e-mail or the challenge was changed.",
            "dns.account": "A DNS provider account was added, changed or removed.",
            "dns.record": "A DNS record was created, adopted, replaced or released.",
            "dns.challenge": "A DNS-01 challenge record was published or cleaned up.",
            "dns.server": "Noust DNS was set up, changed or removed on this server, or a secondary was added or removed.",
            "dns.zone": "A zone of Noust DNS was created, changed, signed or unsigned, or removed.",
            "dns.zone_record": "A record of a zone of Noust DNS was created, changed or removed.",
            "streams.open": "A TCP or UDP port was published in front of a backend.",
            "streams.close": "A published TCP or UDP port was closed.",
            "tunnels.create": "A Cloudflare Tunnel was created and its connector installed.",
            "tunnels.route": "A hostname was added to or removed from a Cloudflare Tunnel.",
            "tunnels.delete": "A Cloudflare Tunnel and its connector were removed.",
            "tunnels.install_connector": (
                "cloudflared, the connector of Cloudflare Tunnels, was installed from Cloudflare's "
                "own package repository."
            ),
            "certs.create": "A certificate was requested.",
            "certs.renew": "A certificate was renewed.",
            "certs.delete": "A certificate was deleted.",
            "certs.revoke": "A certificate was revoked.",
            "cron.create": "A scheduled task was created.",
            "cron.update": "A scheduled task was changed.",
            "cron.delete": "A scheduled task was deleted.",
            "cron.run": "A scheduled task was run by hand.",
            "cron.enable": "A scheduled task was enabled.",
            "cron.disable": "A scheduled task was disabled.",
            "backups.create": "A backup was taken.",
            "backups.delete": "A backup was deleted.",
            "backups.restore": "A backup was restored.",
            "backups.verify": "A backup was verified.",
            "backups.push": "A backup was sent to a remote destination.",
            "backups.sweep": (
                "Backups beyond their policies' retention were deleted without waiting for a run."
            ),
            "backup.schedule.create": "A backup schedule was created.",
            "backup.schedule.update": "A backup schedule was changed.",
            "backup.schedule.delete": "A backup schedule was deleted.",
            "backup.destination.create": "A remote backup destination was added.",
            "backup.destination.update": "A remote backup destination was changed.",
            "backup.destination.delete": "A remote backup destination was removed.",
            "backup.destination.protect": (
                "The credentials of the remote backup destinations were encrypted on this "
                "server's disk."
            ),
            "volume_backup.create": "A backup of an application's data directories or volumes was taken.",
            "volume_backup.verify": "A backup of an application's data was verified.",
            "volume_backup.restore": "An application's data was restored from a volume backup.",
            "volume_backup.delete": "A volume backup was deleted.",
            "volume_backup.push": "A volume backup was sent to a remote destination.",
            "volume_backup.policy": "An application's volume backup policy was set or changed.",
            "volume_backup.policy.remove": "An application's volume backup policy was removed.",
            "self_backup.create": "Noust's own state was backed up into an encrypted file.",
            "self_backup.verify": "A backup of Noust's own state was verified.",
            "self_backup.restore": "Noust's own state was restored from a backup.",
            "self_backup.delete": "A backup of Noust's own state was deleted.",
            "self_backup.push": "A backup of Noust's own state was sent to a remote destination.",
            "self_backup.schedule": "The schedule of Noust's own state backup was set or changed.",
            "self_backup.schedule.remove": "The schedule of Noust's own state backup was removed.",
            "restore_server.run": "A server was restored from a backup of Noust's own state.",
            "backup.collection.held": (
                "A central said which copies of this server it holds, so they count as kept "
                "elsewhere and this server's retention waits for the others."
            ),
            "backup.collection.return": "A copy a central holds finished arriving back on a server.",
            "backup.uncollected_delete": (
                "A retention deleted a copy that a central that follows this server had not "
                "taken yet."
            ),
            "backup.unsent_delete": (
                "A retention deleted a copy that was still owed to a backup destination: it had "
                "waited fourteen days and never reached it."
            ),
            "central_backup.collect": "The central took copies away from a server.",
            "central_backup.delete": "A copy the central holds was deleted.",
            "central_backup.restore": "A copy the central holds was returned to a server and restored.",
            "central_backup.settings": (
                "How the central collects the copies of its servers was set or changed."
            ),
            "db.create": "A database was created.",
            "db.link.record": "A database use found in an application's environment was recorded as a link.",
            "db.credentials.set": "The account Noust signs in to a database engine with was changed.",
            "db.drop": "A database was dropped.",
            "db.user.create": "A database user was created.",
            "db.user.drop": "A database user was dropped.",
            "db.user.rotate": "A database user's password was rotated.",
            "db.grant": "Database privileges were granted.",
            "db.revoke": "Database privileges were revoked.",
            "db.backup": "A database dump was taken.",
            "db.backup.policy": "A database's backup policy was set or changed.",
            "db.backup.policy.remove": "A database's backup policy was removed.",
            "db.backup.verify": "A database dump was checked or test-restored.",
            "db.backup.push": "A database dump was sent to a remote destination.",
            "db.backup.delete": "A database dump was deleted from here or from a destination.",
            "db.restore": "A database dump was restored.",
            "db.restore.superuser": "A dump was loaded as the database server's superuser, at the operator's explicit request.",
            "backup.encryption.key": "A key for sealing the backups kept on this server was made.",
            "backup.encryption.stop": "Backups kept on this server stopped being sealed.",
            "backup.encryption.seal": "Backups already on this server's disk were sealed.",
            "db.tls.enable": "A host database engine was given a certificate to serve TLS with.",
            "db.tls.refresh": "A host database engine loaded the renewed certificate it serves.",
            "db.tls.disable": "A host database engine was taken off the certificate Noust gave it.",
            "db.pitr.enable": "Continuous archiving of an engine's log (point-in-time recovery) was turned on.",
            "db.pitr.disable": "Continuous archiving of an engine's log (point-in-time recovery) was turned off.",
            "db.pitr.base": "A base backup for point-in-time recovery was taken.",
            "db.pitr.restore": "A cluster was recovered to an instant from its base backup and archived log.",
            "db.replica.prepare": "A replica of the host's PostgreSQL was made room for: an account, a slot and a pg_hba.conf line.",
            "db.replica.join": "This server became a replica of another server's PostgreSQL.",
            "db.replica.promote": "A replica stopped following its primary and began accepting writes.",
            "db.replica.remove": "A replica was taken away from the primary that served it.",
            "db.replica.token": "The join code of a replica was shown again.",
            "db.import": "A dump from elsewhere was imported into a database.",
            "db.import.upload": "A dump was uploaded to be imported into a database.",
            "db.import.cluster": "A dump of every database of an engine was imported.",
            "db.import.accounts": "The accounts of a dump were created from it.",
            "source.upload": "An archive of an application's code was uploaded and extracted.",
            "db.query": "A statement that may write ran in the SQL console.",
            "db.row.update": "A row was edited in the data explorer.",
            "db.row.insert": "A row was inserted in the data explorer.",
            "db.row.delete": "A row was deleted in the data explorer.",
            "db.link": "A database was linked to an application.",
            "db.unlink": "A database was unlinked from an application.",
            "db.adopt": "Databases created outside Noust were recorded as Noust's.",
            "db.forget": "A database that no longer exists was forgotten.",
            "db.fix_owner": "A database and its objects were given to another owner.",
            "db.user.profile": "A database user's access profile was changed.",
            "db.install": "A database engine was installed.",
            "db.uninstall": "A database engine was removed.",
            "db.settings.change": "A database engine's settings were changed.",
            "db.limits.change": "The resource limits of a database engine on the host were changed.",
            "integration.github.manifest": "Creating a GitHub App was started.",
            "integration.github.create": "A GitHub App was created.",
            "integration.github.install": "A GitHub App installation was added.",
            "integration.github.sync": "GitHub App installations were synchronised.",
            "integration.github.remove": "The GitHub App was removed.",
            "integration.gitlab.connect": "A GitLab connection (access token or OAuth sign-in) was added.",
            "integration.gitlab.check": "A GitLab connection was checked against GitLab.",
            "integration.gitlab.remove": "A GitLab connection was removed.",
            "integration.gitlab.oauth_app": "The OAuth application registered for a GitLab host was set or removed.",
            "integration.github.host": "The GitHub host the integration talks to (github.com or an Enterprise host) was set.",
            "fleet.authorize": "A central was authorized on this node.",
            "fleet.deauthorize": "A central's authorization on this node was removed.",
            "fleet.access": "What a central may do on this node was changed.",
            "fleet.node.add": "A node was added to this central.",
            "fleet.node.remove": "A node was removed from this central.",
            "fleet.node.test": "A node's connection was tested.",
            "fleet.node.rekey": "A node's key was rotated.",
            "fleet.node.migrate": "A node was moved onto the restricted tunnel account.",
            "fleet.node.host_key": "The new SSH host key of a node was accepted, or refused, after it changed.",
            "fleet.tunnel.up": "The tunnel to a node opened.",
            "fleet.tunnel.down": "The tunnel to a node closed.",
            "fleet.tunnel.hostkey_changed": "A node answered with a different host key.",
            "fleet.node.label": "A node's labels were changed.",
            "fleet.placement.save": "Where an application runs across the servers was recorded or changed.",
            "fleet.placement.remove": "An application stopped being tracked across several servers.",
            "fleet.builder.set": "The server that builds an application for the others was chosen.",
            "fleet.builder.clear": "An application went back to being built where it runs.",
            "fleet.node.inventory": "What another central knew about a server was recorded for it here.",
            "fleet.node.ssh": "How the central connects to a node (its wait, its bastion) was changed.",
            "fleet.node.team": "A server of the fleet was assigned to a team, or given back to the instance.",
            "fleet.node.pause": "A node's monitoring was paused for maintenance.",
            "fleet.node.resume": "A node's monitoring was resumed.",
            "fleet.link.setup": "This central was prepared to take servers that dial in.",
            "fleet.link.invite": "A server was invited to dial in to this central.",
            "fleet.link.cancel": "An invitation to dial in to this central was cancelled.",
            "fleet.link.accept": "A server that dials in was added to this central.",
            "fleet.link": "This server started dialling a central that cannot reach it.",
            "fleet.unlink": "This server stopped dialling a central.",
            "fleet.action": "An action was run on several servers of the fleet.",
            "system.update": "Noust itself was updated.",
            "system.auto_update": "Noust ran its automatic update inside the window it was given.",
            "system.auto_update_settings": "The window, days or channel of Noust's automatic update were changed.",
            "previews.settings": "Preview deployments were configured.",
            "previews.enable": "Preview deployments were turned on.",
            "previews.disable": "Preview deployments were turned off.",
            "previews.remove": "A preview deployment was removed.",
            "previews.create": "A preview deployment was made by hand, from a pull request, a branch or a tag.",
            "previews.redeploy": "A preview deployment was built again.",
            "previews.approve": "The commit of a pull request that waited was approved to be built as a preview.",
            "previews.reject": "The commit of a pull request that waited was turned down.",
            "previews.stop": "A preview deployment was stopped.",
            "previews.start": "A preview deployment that was stopped was started.",
            "previews.variables": "The variables previews of an application are given were changed.",
            "variables.set": "Shared variables of a server, team, project or environment were set.",
            "variables.delete": "A shared variable was removed.",
            "secrets.provider.save": "A secret manager was added or changed.",
            "secrets.provider.remove": "A secret manager was removed.",
            "apps.env.resolve": "An application's variables were resolved again.",
            "apps.tags.set": "The tags of an application were changed.",
            "apps.tags.deploy": "Every application with a tag was deployed.",
            "apps.tags.restart": "Everything that carries a tag was restarted.",
            "databases.tags.set": "The tags of a database were changed.",
            "services.tags.set": "The tags of a service were changed.",
            "apps.promote": "A release was promoted from one application to another.",
            "apps.clone": "An application was cloned.",
            "apps.deploy_key.generate": "A deploy key was generated for an application's repository.",
            "apps.deploy_key.import": "A private key was imported as an application's deploy key.",
            "apps.deploy_key.assign": "An existing deploy key was assigned to an application's repository.",
            "apps.deploy_key.remove": "A repository was taken off its deploy key, which was deleted when unused.",
            "apps.deploy_key.rotate": "A deploy key rotation was started: a new key waits to replace it.",
            "apps.deploy_key.rotate_cancel": "A deploy key rotation was cancelled.",
            "apps.deploy_key.promote": "A waiting deploy key was accepted by the code host and replaced the old one.",
            "apps.deploy_key.server_generate": "The server-wide SSH key was generated.",
            "apps.deploy_key.host_forget": "A code host's pinned SSH host key was forgotten.",
            "apps.deploy_key.host_pin": "A code host's SSH host key was pinned by a fingerprint, before the first connection.",
            "apps.git_credential.set": "An https credential was stored for an application's repository.",
            "apps.git_credential.remove": "An application's repository https credential was forgotten.",
            "db.expose": "A database was made reachable from the network.",
            "db.unexpose": "A database that was reachable from the network was made private again.",
            "db.instance.create": "A database instance was made: another engine version, run in a container.",
            "db.instance.start": "A database instance was started.",
            "db.instance.stop": "A database instance was stopped.",
            "db.instance.upgrade": "A database instance was moved to a newer image of its version.",
            "db.instance.remove": "A database instance was removed, with its data.",
            "db.instance.tls": "A database instance began to serve TLS, stopped, or was given a new certificate.",
            "db.server.default": "The database server new databases of an engine are made on was chosen, or the choice was taken back.",
            "server.migrate.prepare": "A server's applications, data and state were copied to a destination to move them to another server.",
            "db.extension": "A PostgreSQL extension was loaded into a database or removed from it.",
            "db.instance.tune": "The memory, CPUs, swap or health probe of a database instance was changed.",
            "db.instance.launch": "The command, or the arguments, a database instance's container is started with was changed.",
            "db.move": "A database was moved to another engine, with its accounts and applications.",
            "db.instance.migrate": "The databases of an engine were moved to a new instance of a newer major version.",
            "db.instance.rollback": "A move to a newer major version was rolled back to the engine it left.",
            "server.update": "Operating system updates were applied.",
            "server.refresh": "The package index was refreshed.",
            "server.reboot": "A reboot or shutdown was requested or scheduled.",
            "server.firewall": "The firewall was changed.",
            "server.firewall_expired": (
                "A firewall change was undone because nobody confirmed it in time."
            ),
            "server.ssh": "The SSH daemon or its keys were changed.",
            "server.ssh_expired": ("An SSH change was undone because nobody confirmed it in time."),
            "server.fail2ban": "fail2ban was installed or changed.",
            "server.storage": "Storage was cleaned or swap was changed.",
            "server.time": "The clock, time zone or NTP was changed.",
            "server.hostname": "The hostname was changed.",
            "server.users": "A system account was changed.",
            "server.software_install": "A piece of software was installed from Server > Software.",
            "server.software_remove": "A piece of software was removed from the server, or its removal was refused.",
            "incident.freeze": "An incident evidence package was taken.",
            "incident.unfreeze": "The console's incident lockdown was lifted.",
            "apps.inventory": "An application's owner, criticality or classification changed.",
        },
    ),
    **_events(
        "change",
        CRITICAL,
        {
            "incident.lockdown": "The console was locked down for an incident.",
        },
    ),
    # The console's reach, and how a server joins a fleet (4.0).
    **_events(
        "change",
        NOTICE,
        {
            "console.expose": "The console was published on a public name over TLS.",
            "console.unexpose": "The console was taken off its public name.",
            "fleet.enroll.start": "A server's enrollment from this central began, with a credential used once.",
            "fleet.enroll.finish": "A guided enrollment ended: the server joined, or it did not.",
            "fleet.enroll.hostkey": "An address was asked for its SSH host key, for the operator to confirm.",
            "fleet.cloud.account.add": "A cloud provider account was added: a token, kept as a secret.",
            "fleet.cloud.account.rotate": "A cloud provider account's token was replaced.",
            "fleet.cloud.account.remove": "A cloud provider account and its token were removed.",
            "fleet.cloud.script.save": "A cloud-init script was saved to the library.",
            "fleet.cloud.script.delete": "A cloud-init script was deleted from the library.",
            "fleet.provision.start": "A server's creation at a cloud provider began.",
            "fleet.provision.finish": "A server's creation ended: it joined the fleet, or it did not.",
            "fleet.provision.delete": "A machine created at a cloud provider was deleted there.",
            "fleet.provision.link": "A server was linked to its machine at a cloud provider.",
            "fleet.provision.unlink": "A server stopped being linked to its machine at a cloud provider.",
            "fleet.provision.power": "A machine created at a cloud provider was powered on there.",
        },
    ),
    # The settings a central manages on every server (4.1): what a person set for the fleet, and
    # what each node applied, released or found changed by its own operator.
    **_events(
        "change",
        NOTICE,
        {
            "fleet.setting.set": "A setting of the fleet was set or changed on this central, as a change somebody approved.",
            "fleet.setting.remove": "A setting of the fleet was removed from this central; the servers keep what they applied.",
            "fleet.setting.mode": "A server was left out of the fleet's settings, or made to follow them again.",
            "fleet.setting.apply": "A central applied a setting of the fleet on this node, for a change somebody approved.",
            "fleet.setting.release": "A setting stopped being the fleet's on this node, which kept it as its own.",
            "fleet.setting.diverge": "A setting the fleet manages was found changed on this node, by its own operator.",
            "fleet.setting.restore": "This node's operator asked the central to put a setting back as the fleet's.",
        },
    ),
    # The access to GitHub a central gives the servers it manages (4.1): leased tokens, scoped to
    # the repositories a server serves and to reading them, and the events of those repositories.
    **_events(
        "change",
        NOTICE,
        {
            "sources.lease.hold": "A central leased this server access to GitHub to clone the repositories it serves.",
            "sources.lease.drop": "A central took back the access to GitHub it had leased this server.",
            "sources.event.forward": "A central forwarded a push, a tag or a pull request of GitHub to this server, which queued what it asks for.",
            "sources.lease.refresh": "The access to GitHub that the servers of the fleet clone with was leased again by hand.",
            "sources.forward.retry": "An event of GitHub that was given up on was handed to a server again.",
        },
    ),
    # The console's terminal and one-off commands (4.0): a shell as an application,
    # or as root, is the most root-equivalent thing the console opens.
    **_events(
        "access",
        INFO,
        {
            "terminal.ticket": "A single-use ticket to open a terminal was issued.",
        },
    ),
    **_events(
        "change",
        NOTICE,
        {
            "terminal.start": "A terminal was opened in an application or on the server itself.",
            "terminal.end": "A terminal ended, with how long it lasted and the digest of its recording.",
            "terminal.kill": "An administrator ended somebody else's terminal.",
            "terminal.exec": "A one-off command was run in an application, queued or finished.",
        },
    ),
    **_events(
        "denial",
        WARNING,
        {
            "terminal.denied": "A terminal was refused: a limit, a ticket that did not match, or a switch that is off.",
        },
    ),
    # Docker as the machine's (4.3): what the Docker zone of the console changes. A change to what
    # an application or a database engine owns is refused (and recorded as such): it goes through
    # the application or the engine.
    **_events(
        "change",
        NOTICE,
        {
            "docker.action": "A container was started, stopped or restarted from the Docker zone.",
            "docker.remove": "A container, an image, a network or a volume was removed from the Docker zone.",
            "docker.cleanup": "A cleanup plan of Docker was applied.",
            "docker.check": "The registries were asked whether the images in use have a new version.",
            "docker.update": "An image was updated from the Docker zone, through its application.",
            "docker.compose": "A stack's Compose document was changed, or put back, from the Docker zone.",
            "docker.bring": "A stack that ran outside Noust was brought to it from the Docker zone, as it runs.",
        },
    ),
    **_events(
        "denial",
        WARNING,
        {
            "docker.denied": "A change to something Docker has was refused: it belongs to an application, a database engine or Noust.",
        },
    ),
    **_events(
        "change",
        INFO,
        {
            "restore_drill.run": "A restore drill rehearsed bringing an application's newest backup back.",
            "recipe.private.add": "A private recipe was added to the operator's own recipes.",
            "recipe.private.remove": "A private recipe was removed from the operator's recipes.",
            "recipe.catalog.import": "A signed catalogue package of recipes was imported.",
            "recipe.catalog.remove": "The imported catalogue package was removed.",
            "recipe.catalog.trust": "A key was added to those a catalogue package may be signed by.",
        },
    ),
    # Sensitive reads: someone saw something secret.
    **_reads(
        {
            "apps.env.reveal": "An application's secret environment values were shown.",
            "backup.encryption.reveal": "A key for sealing the backups kept on this server was shown.",
            "apps.export.secrets": "An application was exported with its secrets.",
            "store.export.secrets": "The store was dumped with the secret values of its records.",
            "audit.read": "The audit log was read.",
            "audit.export": "The audit log was exported.",
            "users.list": "The list of accounts was read.",
            "tokens.list": "The list of API tokens was read.",
            "sessions.list": "The list of console sessions was read.",
            "processes.cmdline": "Command lines of running processes were read.",
            "logs.noust.read": "Noust's own logs were read.",
            "db.query.read": "A read-only statement ran in the SQL console.",
            "db.query.export": "A SQL console result was exported.",
            "db.browse": "Rows or key values were read in the data explorer.",
            "db.backup.download": "A database dump was downloaded.",
            "backup.collection.read": "A central read the files of a copy, to carry them away.",
            "db.connection_string": "A database connection string was shown.",
            "db.user.password.show": "A database user's password was shown.",
            "backup.destination.key": "A backup destination's encryption key was shown.",
            "fleet.node.key": "A node's key was shown.",
            "compliance.read": "The compliance report was read.",
            "terminal.recording.read": "A recording of a terminal session was read.",
        }
    ),
    # Noust's own operation, the audit trail's included.
    **_events(
        "system",
        INFO,
        {
            "system.start": "The console started.",
            "system.stop": "The console stopped.",
            "audit.chain_start": "A new audit chain was started.",
            "audit.checkpoint": "The chain's head, for a receiver to compare with.",
            "audit.recovered": "Audit writes work again after a failure.",
            "audit.verify": "The audit chain was verified.",
            "audit.legacy": "A line of the old noust.audit logger with no catalog entry.",
            "audit.sink.recovered": "Shipping to an audit destination works again.",
            "cli.command.start": "A command that changes something was started at the terminal.",
            "cli.command": "A command that changes something at the terminal ended.",
            "retention.prune": "Records past their retention period were deleted.",
        },
    ),
    **_events(
        "system",
        NOTICE,
        {
            "audit.key_created": "A new key for the audit chain was created.",
            "audit.purge": "Audit files past their retention period were deleted.",
            "audit.review": "Someone attested that they reviewed the audit log for a period.",
        },
    ),
    **_events(
        "system",
        WARNING,
        {
            "notify.delivery_failed": "A notification could not be delivered and will not be tried again.",
            "audit.coalesced": "Repeated anonymous events were counted instead of written.",
            "audit.clock_unsynced": "The clock is not synchronised.",
            "audit.unknown_event": "An event missing from the catalog was recorded.",
        },
    ),
    **_events(
        "system",
        CRITICAL,
        {
            "audit.degraded": "The audit log is failing or over its size limit.",
            "audit.gap": "The audit chain has a gap or a broken link.",
            "audit.sink.degraded": "An audit destination has not received events for too long.",
        },
    ),
    # What the monitor does by itself.
    **_events(
        "system",
        NOTICE,
        {
            "monitor.webserver_restart": "The monitor started the web server again after it fell.",
            "compose.pull_removed": (
                "Noust took the image pull that units wrote until 3.2.1 out of a Compose stack's unit, "
                "so a start no longer downloads images."
            ),
        },
    ),
    # The host action ledger: what Noust actually did as root.
    **_events(
        "host",
        INFO,
        {
            "host.exec": "Noust ran a process that changes the system.",
            "host.fs": "Noust changed a file or directory.",
            "host.truncated": "Further host actions of one request were not recorded.",
        },
    ),
    # The built-in assistant (4.3, item 171). Who chose and turned it on, the token it acts with,
    # and what it did as that token: the tool, whether it worked and how big the answer was, and
    # a summary of each turn. Never the conversation: that is the author's, kept for them alone.
    **_events(
        "config",
        NOTICE,
        {
            "assistant.settings": (
                "The built-in assistant's provider, limits or prices were changed (the key is "
                "never in the event, only whether one is kept)."
            ),
            "assistant.enable": "The built-in assistant was turned on.",
            "assistant.disable": "The built-in assistant was turned off.",
        },
    ),
    **_events(
        "access",
        NOTICE,
        {
            "assistant.token": (
                "A token for a conversation with the built-in assistant was issued: it holds at "
                "most what the person who asks holds, never acts in sudo mode and lasts hours."
            ),
            "assistant.off": "Turning the built-in assistant off revoked the tokens it acts with.",
        },
    ),
    **_events(
        "system",
        INFO,
        {
            "assistant.probe": "The provider of the built-in assistant was probed.",
            "assistant.tool": (
                "The built-in assistant called a tool for a person: its name and the "
                "application, never the arguments' values."
            ),
            "assistant.result": (
                "A tool's answer reached the built-in assistant: whether it worked and how large "
                "it was, never what it said."
            ),
            "assistant.summary": (
                "A turn of a conversation with the built-in assistant ended: its steps, tokens, "
                "cost and the tools it used, never the conversation."
            ),
            "assistant.conversation.delete": "A person deleted a conversation with the assistant.",
            "assistant.proposal": (
                "The built-in assistant prepared a call for a person to approve and carry out: "
                "its tool, its class and the application, never the values of the call."
            ),
            "assistant.outcome": (
                "A person carried out, rejected or answered a call the built-in assistant "
                "prepared: which, how it ended and who, once the audit trail showed the call "
                "was made."
            ),
        },
    ),
    **_events(
        "denial",
        WARNING,
        {
            "assistant.limit": "A limit stopped the built-in assistant, and which one it was.",
        },
    ),
}


class UnknownAuditEvent(ValueError):
    """An event name that is not in :data:`EVENTS`."""


def spec_for(name: str) -> EventSpec:
    """
    Look up an event.

    Args:
        name: The event name.

    Returns:
        Its catalog entry.

    Raises:
        UnknownAuditEvent: The name is not in the catalog.
    """
    try:
        return EVENTS[name]
    except KeyError:
        raise UnknownAuditEvent(name) from None


def is_known(name: str) -> bool:
    """
    Report whether an event is in the catalog.

    Args:
        name: The event name.

    Returns:
        True when :func:`spec_for` would find it.
    """
    return name in EVENTS


def severity_of(spec: EventSpec, outcome: str) -> int:
    """
    The syslog severity one occurrence is shipped with.

    Args:
        spec: The event's catalog entry.
        outcome: How it ended.

    Returns:
        The catalog severity, raised to at least :data:`WARNING` when the
        outcome is a failure or a refusal: a failed sign-in matters more than
        a successful one.
    """
    if outcome in FAILED_OUTCOMES or outcome.startswith("error"):
        return min(spec.severity, WARNING)
    return spec.severity


#: Outcomes that mean the action did not happen as asked.
FAILED_OUTCOMES = frozenset({"failure", "denied", "error", "interrupted"})


def markdown_table() -> str:
    """
    Render the catalog as the Markdown table ``docs/ENS.md`` includes.

    Returns:
        One row per event, grouped by category.
    """
    rows = [
        "| Event | Category | Severity | Sensitive read | Description |",
        "|---|---|:-:|:-:|---|",
    ]
    order = {category: index for index, category in enumerate(CATEGORIES)}
    for name, spec in sorted(EVENTS.items(), key=lambda item: (order[item[1].category], item[0])):
        sensitive = "yes" if spec.sensitive_read else ""
        rows.append(
            f"| `{name}` | {spec.category} | {spec.severity} | {sensitive} | {spec.description} |"
        )
    return "\n".join(rows) + "\n"
