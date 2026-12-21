# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
How each route meets the teams: which resource it addresses, or why it needs none.

``routes_<area>.py`` says what permission a route needs. This module says what
the route is *about*, because with teams (I-01) a permission is not enough:
``apps.restart`` on another team's application is not a permission the caller
lacks, it is an application the caller does not see. Every route is one of:

- **resource**: addressed to one resource (``/api/apps/{domain}/restart``), in
  the path, the query or the body. A principal that does not see it is answered
  404 before the handler runs, as if it did not exist (I-04), and one that sees
  it must hold the route's permission *in the resource's team*.
- **scoped**: a list, a creation or an aggregate. The handler asks the
  :class:`~noust.core.teams.scoped.ScopedStore`, which filters in SQL, and
  creations name the project they go to.
- **open**: server-wide and about nobody's resources (the configuration, the
  recipe catalogue, the OpenAPI document, one's own session). Held to the
  permissions the principal's *instance* role holds, as before teams.
- **instance**: it shows or changes something that belongs to the whole server,
  or to resources this release does not yet filter by team (the services and
  their journals, cron jobs, the host's processes, backups, the way the central
  reaches its servers). Only a principal that sees every team and holds the
  route's permission by its role on the server may call it.

A principal "sees every team" when it is an instance principal (the master
token, a central's fleet token), an ``admin``, ``security`` or ``auditor``
account, or a member of every team there is: on a server with one team nothing
is hidden from anyone. Seeing is not doing: these rules hold whoever a team, and
not their role on the server, gives the route's permission to
(:func:`noust.web.api.scope.enforce_scope`).

The rules are ordered, first match wins, and a route no rule names is refused
to a principal that does not see every team and fails
``tests/test_scope_routes.py``: a new route is classified before it is
served, exactly as with permissions.
"""

from __future__ import annotations

from dataclasses import dataclass

from noust.core.permission_catalog import Permission

#: The kinds of route, as described in the module docstring.
RESOURCE = "resource"
SCOPED = "scoped"
OPEN = "open"
INSTANCE = "instance"

#: Where a resource's name is read from.
PATH = "path"
QUERY = "query"
BODY = "body"

#: What a route can be addressed to.
APP = "app"
DOMAIN = "domain"
DATABASE = "database"
DEPLOYMENT = "deployment"
JOB = "job"
TEAM = "team"
NODE = "node"


@dataclass(frozen=True)
class Ref:
    """
    One resource a route is addressed to.

    Attributes:
        kind: :data:`APP`, :data:`DOMAIN` (an application's name, an alias or a
            site), :data:`DATABASE` (needs ``engine`` and ``name``),
            :data:`DEPLOYMENT`, :data:`JOB`, :data:`TEAM` or :data:`NODE` (a server of
            the fleet, visible through the team it is assigned to).
        where: :data:`PATH`, :data:`QUERY` or :data:`BODY`.
        names: The parameters that name it, in the order the kind reads them:
            ``("domain",)``, or ``("engine", "name")`` for a database.
    """

    kind: str
    where: str = PATH
    names: tuple[str, ...] = ("domain",)


@dataclass(frozen=True)
class Rule:
    """
    One line of the table.

    Attributes:
        pattern: A route template, exactly as FastAPI reports it. A trailing
            ``/**`` matches the template itself and everything below it.
        scoping: :data:`RESOURCE`, :data:`SCOPED`, :data:`OPEN` or :data:`INSTANCE`.
        refs: The resources a :data:`RESOURCE` route is addressed to; every one
            must be visible, and the route's permission held in each one's team.
        methods: Only these methods, or every method when empty.
    """

    pattern: str
    scoping: str
    refs: tuple[Ref, ...] = ()
    methods: frozenset[str] = frozenset()

    def matches(self, method: str, template: str) -> bool:
        """
        Args:
            method: The HTTP method.
            template: The route's template.

        Returns:
            Whether this rule governs the route.
        """
        if self.methods and method.upper() not in self.methods:
            return False
        if self.pattern.endswith("/**"):
            base = self.pattern[:-3]
            return template == base or template.startswith(base + "/")
        return template == self.pattern


def _rule(pattern: str, scoping: str, *refs: Ref, methods: tuple[str, ...] = ()) -> Rule:
    return Rule(pattern, scoping, refs, frozenset(methods))


_APP = Ref(APP)
_DOMAIN = Ref(DOMAIN)
_DATABASE = Ref(DATABASE, PATH, ("engine", "name"))
_BODY_DATABASE = Ref(DATABASE, BODY, ("engine", "database"))
#: ``/api/databases/public/{engine}/{database}``: the same resource, whose path names it so.
_PUBLIC_DATABASE = Ref(DATABASE, PATH, ("engine", "database"))
_NODE_REF = Ref(NODE, PATH, ("node",))
_BODY_DOMAIN = Ref(APP, BODY, ("domain",))
#: The application a database is linked to, as the body of the call names it.
_BODY_APP = Ref(APP, BODY, ("app",))
#: The application a release is promoted to: named in the body, and as visible as the source.
_BODY_TARGET = Ref(APP, BODY, ("target",))

#: The table, most specific first.
RULES: tuple[Rule, ...] = (
    # --- applications ---------------------------------------------------------
    _rule("/api/apps", SCOPED),
    _rule("/api/apps/types", OPEN),
    _rule("/api/apps/inspect", SCOPED),
    # An archive of code being sent: owner-only, capped and swept, and naming no resource. A team
    # member sends one to deploy into its own project; using it is creating or changing an
    # application, which is scoped where it happens.
    _rule("/api/uploads/**", SCOPED),
    # Reading a repository's workspaces fetches a few of its files, as inspecting it does;
    # creating an application per workspace is creating applications, as importing one is.
    _rule("/api/workspaces/inspect", SCOPED),
    _rule("/api/workspaces/deploy", INSTANCE),
    # An export document may carry cron jobs and previews, which run as root or reach
    # other applications: a team member does not get to apply one.
    _rule("/api/apps/import", INSTANCE),
    # Reading another platform's server to bring an application over: creating applications
    # is the instance's, as POST /api/apps/import is.
    _rule("/api/import/**", INSTANCE),
    # Registry accounts are credentials of the server.
    _rule("/api/registries/**", INSTANCE),
    # Whether the server takes git pushes, and the account and sshd rules that make it so, are
    # the machine's; one application's repository and keys are under /api/apps/{domain}/push.
    _rule("/api/push/**", INSTANCE),
    # Adopting a stack that already runs reaches containers nobody here owns.
    _rule("/api/apps/adopt", INSTANCE),
    _rule("/api/apps/adopt-site", INSTANCE),
    _rule("/api/apps/native-sites", INSTANCE),
    # A database linked to an application changes owner with it, so it must be visible too.
    # An account for a private registry is a credential of the server: choosing which
    # applications use it is the server's, not a team's.
    _rule("/api/apps/{domain}/registry-logins", INSTANCE, methods=("PUT",)),
    # Which web server serves a site holds ports 80 and 443 for every site of the machine: a
    # plan names the sites left behind, and a move reloads or hands over the server of all.
    _rule("/api/apps/{domain}/webserver/**", INSTANCE),
    _rule("/api/apps/{domain}/databases/link", RESOURCE, _APP, _BODY_DATABASE),
    # A release goes from an application to another: both must be visible.
    _rule("/api/apps/{domain}/promote", RESOURCE, _APP, _BODY_TARGET, methods=("POST",)),
    _rule("/api/apps/{domain}/databases/{engine}/{name}/**", RESOURCE, _APP, _DATABASE),
    _rule("/api/apps/{domain}/**", RESOURCE, _APP),
    # --- the terminal ---------------------------------------------------------
    # What is open is listed and ended per application (the handler filters); what a
    # session left is the audit's, which is the server's.
    _rule("/api/terminal/status", OPEN),
    _rule("/api/terminal/sessions", SCOPED),
    _rule("/api/terminal/sessions/{session_id}", SCOPED),
    _rule("/api/terminal/recordings/**", INSTANCE),
    # --- sites, domains, certificates ----------------------------------------
    _rule("/api/sites", SCOPED),
    _rule("/api/sites/templates", OPEN),
    # Reloading the web server touches every site it serves.
    _rule("/api/sites/reload", INSTANCE),
    _rule("/api/sites/{domain}/**", RESOURCE, _DOMAIN),
    _rule("/api/domains/dns", OPEN),
    # A name made of this server's address; it belongs to nobody until it is added.
    _rule("/api/domains/temporary", OPEN),
    _rule("/api/private-networks", OPEN),
    _rule("/api/waf/**", INSTANCE),
    # The ranges Cloudflare publishes, and the sites that trust them: the server's.
    _rule("/api/policy/**", INSTANCE),
    # DNS accounts hold a credential that edits the server's zones: the server's.
    _rule("/api/dns/**", INSTANCE),
    # A published TCP or UDP port changes nginx and the firewall: the server's.
    _rule("/api/streams/**", INSTANCE),
    # What answers a name no site serves is the web server's own default: the server's.
    _rule("/api/unknown-hosts/**", INSTANCE),
    # A tunnel runs a connector as a service with a token and edits DNS: the server's.
    _rule("/api/tunnels/**", INSTANCE),
    _rule("/api/certs", SCOPED),
    _rule("/api/certs/renew-all", INSTANCE),
    # Which authority orders, and the certificates uploaded: the server's. A team member
    # picks one for its application through /api/apps/{domain}/certificate.
    _rule("/api/certs/acme/**", INSTANCE),
    _rule("/api/certs/uploaded/**", INSTANCE),
    # The server's own authority and what it signs: a root of trust for the server's devices.
    _rule("/api/certs/ca", INSTANCE),
    _rule("/api/certs/ca/**", INSTANCE),
    _rule("/api/certs/{domain}/**", RESOURCE, _DOMAIN),
    # --- databases ------------------------------------------------------------
    _rule("/api/databases/databases", SCOPED),
    # Adopting records every database an engine holds, other teams' included.
    _rule("/api/databases/databases/adopt", INSTANCE),
    # The application whose environment names the database: the link is its too.
    _rule(
        "/api/databases/databases/{engine}/{name}/links/detected", RESOURCE, _DATABASE, _BODY_APP
    ),
    _rule("/api/databases/databases/{engine}/{name}/**", RESOURCE, _DATABASE),
    _rule("/api/databases/provisioning/plan", RESOURCE, Ref(APP, QUERY, ("domain",))),
    # The engines and versions this server can offer: a catalogue, like the engines'.
    _rule("/api/databases/provisioning/choices", OPEN),
    _rule("/api/databases/query", RESOURCE, _BODY_DATABASE),
    _rule("/api/databases/query/explain", RESOURCE, _BODY_DATABASE),
    _rule("/api/databases/query/export", RESOURCE, _BODY_DATABASE),
    # Formats what the caller typed; nothing of the server's.
    _rule("/api/databases/connection-string", OPEN),
    # Per operator: history and saved queries are filtered by whoever asks.
    _rule("/api/databases/console/**", OPEN),
    _rule("/api/databases/engines", OPEN, methods=("GET",)),
    _rule("/api/databases/engines/catalog", OPEN, methods=("GET",)),
    _rule("/api/databases/engines/{engine}/status", OPEN, methods=("GET",)),
    _rule("/api/databases/engines/**", INSTANCE),
    # An engine Noust runs itself, in a container, is the server's like the host's: a database
    # on it is a team's, the engine is nobody's. Making, upgrading and removing one is the
    # server's; a team member picks one for its application's database through the choices.
    _rule("/api/databases/instances/**", INSTANCE),
    # Where databases run: read by every team, like the engines' list it joins with the instances',
    # with the count of databases filtered to what the caller's teams own. Choosing the default
    # of an engine decides where every team's next database goes: the server's.
    _rule("/api/databases/servers", SCOPED, methods=("GET",)),
    _rule("/api/databases/servers/{key}", SCOPED, methods=("GET",)),
    _rule("/api/databases/servers/**", INSTANCE),
    # Moving a database to another engine rewrites its applications' variables and uses
    # engines nobody owns: the server's, whoever's database it is.
    _rule("/api/databases/moves/**", INSTANCE),
    _rule("/api/databases/exposure", INSTANCE),
    # Making a database reachable from the network opens a port, an account on the engine and
    # a firewall rule: the host's, whoever's database it is. A team member sees which of its
    # databases are open, can read how to connect and closes one; opening is the server's.
    _rule("/api/databases/public", SCOPED, methods=("GET",)),
    _rule("/api/databases/public", INSTANCE, methods=("POST",)),
    _rule("/api/databases/public/plan", INSTANCE),
    _rule("/api/databases/public/{engine}/{database}/**", RESOURCE, _PUBLIC_DATABASE),
    _rule("/api/databases/users/**", INSTANCE),
    _rule("/api/databases/backups/**", INSTANCE),
    # Loading a dump into an engine creates databases and may replace one: the server's.
    _rule("/api/databases/imports/**", INSTANCE),
    _rule("/api/databases/backup-policies/**", INSTANCE),
    # Archiving the engine's log and recovering the whole cluster are the server's.
    _rule("/api/databases/pitr/**", INSTANCE),
    # A replica is another server following the engine's whole log, and joining one replaces
    # the engine's data: the server's, whoever's databases are in it.
    _rule("/api/databases/replicas/**", INSTANCE),
    # --- backups --------------------------------------------------------------
    _rule("/api/backup-schedules", SCOPED, methods=("GET",)),
    _rule("/api/backup-schedules", RESOURCE, _BODY_DOMAIN, methods=("POST",)),
    _rule("/api/backup-schedules/{domain}", RESOURCE, _APP),
    _rule("/api/backups/**", INSTANCE),
    _rule("/api/backup-destinations/**", INSTANCE),
    # Where the logs of applications leave the server for: the server's.
    _rule("/api/log-drains/**", INSTANCE),
    # Volumes, and Noust's own backup, are copies of the machine's disks and of its state.
    _rule("/api/volume-backups/**", INSTANCE),
    _rule("/api/self-backup/**", INSTANCE),
    # --- logs -----------------------------------------------------------------------
    # A search over the logs of the applications the caller sees; a system unit is the server's.
    _rule("/api/logs/search", SCOPED),
    # How long the journal keeps what the applications wrote: the server's.
    _rule("/api/logs/retention", INSTANCE),
    # --- tags -----------------------------------------------------------------------
    # Which applications carry a tag, and deploying them, are the caller's own: the handler
    # asks the scoped store, so a tag in one team is not the same tag in another.
    _rule("/api/tags", SCOPED),
    _rule("/api/tags/{tag}/deploy", SCOPED),
    _rule("/api/tags/{tag}/restart", SCOPED),
    # --- deploy keys -----------------------------------------------------------
    # A key is found by repository, so one may reach the applications of several teams: the
    # list shows each team the keys of the repositories its applications are built from.
    _rule("/api/deploy-keys", SCOPED),
    # What the server's known_hosts has pinned is the server's own trust in the network.
    _rule("/api/deploy-keys/hosts/**", INSTANCE),
    # The server-wide key is the server's own identity at the code hosts, not a team's.
    _rule("/api/deploy-keys/server", INSTANCE),
    # --- history of an application -------------------------------------------
    _rule("/api/deployments", SCOPED),
    _rule(
        "/api/deployments/{deployment_id}/**", RESOURCE, Ref(DEPLOYMENT, PATH, ("deployment_id",))
    ),
    # A first deployment that failed has no application to be a resource of: the handler reads and
    # puts away only those of the projects the caller sees (``FirstDeploys``).
    _rule("/api/first-deploys/**", SCOPED),
    # A freeze covers the server or one application: the list shows a team the server's and its
    # own, and the handler holds a team to its own applications.
    _rule("/api/deploy-freezes", SCOPED),
    _rule("/api/deploy-freezes/{freeze_id}", SCOPED),
    # Several applications in one call: a token that sees every team. A team's token deploys
    # its own applications one at a time, at /api/apps/{domain}/deploy.
    _rule("/api/deploy", INSTANCE, methods=("POST",)),
    _rule("/api/jobs", SCOPED),
    _rule("/api/jobs/active", SCOPED),
    # What runs on a request and is not a job: the handler lists the ones on the caller's applications.
    _rule("/api/operations/active", SCOPED),
    _rule("/api/jobs/queue", SCOPED),
    _rule("/api/jobs/cleanup", INSTANCE),
    _rule("/api/jobs/update", RESOURCE, _BODY_DOMAIN),
    # A group is chosen by team, project or environment: the handler reads through the scoped
    # store and holds each application to the caller's permission where it lives.
    _rule("/api/jobs/update-many", SCOPED),
    _rule("/api/jobs/delete", RESOURCE, _BODY_DOMAIN),
    _rule("/api/jobs/backup", RESOURCE, _BODY_DOMAIN),
    _rule("/api/jobs/rollback", RESOURCE, _BODY_DOMAIN),
    _rule("/api/jobs/cert", RESOURCE, Ref(DOMAIN, BODY, ("domain",))),
    _rule("/api/jobs/{job_id}/**", RESOURCE, Ref(JOB, PATH, ("job_id",))),
    # --- teams ----------------------------------------------------------------
    # Creating a team is the administrator's: a team is handed to its owners afterwards.
    _rule("/api/teams", INSTANCE, methods=("POST",)),
    _rule("/api/teams", SCOPED),
    _rule("/api/teams/mine", OPEN),
    _rule("/api/teams/roles", OPEN),
    _rule("/api/teams/active", OPEN),
    _rule("/api/teams/{team}/**", RESOURCE, Ref(TEAM, PATH, ("team",))),
    _rule("/api/projects", SCOPED),
    _rule("/api/environments", SCOPED),
    # The map is read through the caller's teams: its applications and databases, and nothing else.
    _rule("/api/map", SCOPED),
    # The catalogue of roles is what a team's owner offers; defining one and giving a role on
    # the whole server are the server's. Who holds what inside one team is the team's own
    # (/api/teams/{team}/access, above).
    _rule("/api/access/roles", OPEN, methods=("GET",)),
    _rule("/api/access/roles/{role}", OPEN, methods=("GET",)),
    _rule("/api/access/**", INSTANCE),
    # The server's roles are the server's: a team's owner offers a role from the catalogue above,
    # and never sees who holds what outside the team.
    _rule("/api/roles/**", INSTANCE),
    # A client's endpoint answers whoever holds a token; each tool it calls is a request to the
    # API as that token and is held to its team and permissions there. Turning it on is the server's.
    _rule("/api/mcp/settings", INSTANCE),
    _rule("/api/mcp/**", OPEN),
    # How the assistant is set up is the server's spending and the server's flow of data, so its
    # settings, its probe and its providers are the instance's. Talking to it is a person's: a
    # conversation is its author's alone, which the store holds it to by account, and what the
    # assistant reads it reads with a token bound to the person's own teams, so a person who works
    # in one team and holds assistant.use through their role is offered it too.
    _rule("/api/assistant/conversations", OPEN),
    _rule("/api/assistant/conversations/**", OPEN),
    # What it cost is read by whoever uses it, in their team, and by whoever reads the settings: the second
    # is the instance's like the settings are, which the handler holds a caller who does not use it to.
    _rule("/api/assistant/usage", OPEN),
    _rule("/api/assistant/**", INSTANCE),
    # A preview reads through the API as the caller, so every route it meets holds it to its team.
    # An apply is held to the ceiling (a team's admin applies what is in their team) and then each
    # call it makes is a request as the caller to a route that holds it to the application's own.
    _rule("/api/manifest/apply", SCOPED),
    _rule("/api/manifest/**", OPEN),
    # --- the rest is about the server, or about nobody ------------------------
    # Who may have an account here belongs to no team: the sources of provisioning are the
    # server's, and the provider that calls /api/scim presents a token, not a team.
    _rule("/api/auth/scim/**", INSTANCE),
    _rule("/api/auth/ldap/**", INSTANCE),
    _rule("/api/auth/saml/**", INSTANCE),
    # What the sign-in screen shows before anyone signs in is this server's, whatever team a person is in.
    _rule("/api/auth/sign-in/**", INSTANCE),
    _rule("/api/auth/**", OPEN),
    _rule("/api/scim/**", OPEN),
    _rule("/api/approvals/**", OPEN),
    _rule("/api/audit/**", OPEN),
    _rule("/api/openapi.json", OPEN),
    _rule("/api/config/**", OPEN),
    # The web servers of the machine and moving every site between them (item 105).
    _rule("/api/webserver/**", INSTANCE),
    # A document looked at runs nothing and belongs to nobody.
    _rule("/api/compose/**", OPEN),
    # The catalogue is nobody's; what was installed from it is an application's.
    _rule("/api/recipes/installed", SCOPED),
    _rule("/api/recipes/installed/{domain}/**", RESOURCE, _APP),
    # Installing creates an application, which a team member does through POST /api/apps
    # with a recipe, naming its project; this route does not name one yet.
    _rule("/api/recipes/{name}/install", INSTANCE, methods=("POST",)),
    # The server's own recipes belong to the server, not to a team.
    _rule("/api/recipes/private/**", INSTANCE),
    _rule("/api/recipes/catalog", INSTANCE),
    _rule("/api/recipes/catalog/**", INSTANCE),
    _rule("/api/recipes/**", OPEN),
    # Whether this central may deploy on its machine's Docker is about the machine, which no team
    # owns; unlocking and the rest of the central's own state are open to whoever may ask.
    _rule("/api/central/container-host/check", INSTANCE, methods=("POST",)),
    _rule("/api/central/schedule", INSTANCE, methods=("GET",)),
    _rule("/api/central/**", OPEN),
    # The server's own shared variables, and the secret managers whose tokens reach into
    # other systems: decisions about what any deploy of any team can fetch.
    _rule("/api/variables/**", INSTANCE),
    _rule("/api/secret-providers/**", INSTANCE),
    _rule("/api/ens/inventory/**", INSTANCE),
    _rule("/api/ens/**", OPEN),
    # Which frameworks protect the server is read by anybody; changing them changes the
    # whole server's settings, which no team owns.
    _rule("/api/compliance/plan", INSTANCE),
    _rule("/api/compliance", INSTANCE, methods=("PUT",)),
    _rule("/api/compliance/**", OPEN),
    _rule("/api/system/version", OPEN),
    _rule("/api/system/cpu", OPEN),
    _rule("/api/system/memory", OPEN),
    _rule("/api/system/disks", OPEN),
    _rule("/api/system/network", OPEN),
    _rule("/api/system/machine", OPEN),
    _rule("/api/system", OPEN),
    _rule("/api/system/**", INSTANCE),
    _rule("/api/server/**", INSTANCE),
    _rule("/api/services/**", INSTANCE),
    # Docker is the machine's: a container nobody of Noust made is the instance's, and what an
    # application owns is seen from the application. A person of a team is refused all of it.
    _rule("/api/docker/**", INSTANCE),
    _rule("/api/cron/**", INSTANCE),
    _rule("/api/monitor/**", INSTANCE),
    _rule("/api/metrics/**", INSTANCE),
    # The rules watch the server's metrics, and the channels hold the keys to the
    # places its alerts go; the record of deliveries names every team's applications.
    _rule("/api/alerts/**", INSTANCE),
    # What the monitor asks from outside, and the public page of it: the server's.
    _rule("/api/probes/**", INSTANCE),
    _rule("/api/notifications/**", INSTANCE),
    # What a central manages on this server: the server's, like the settings themselves.
    _rule("/api/managed-settings/**", INSTANCE),
    # What a central takes away from this server, and what it says it holds: the server's whole
    # data, so only a central (which sees every team) reads it.
    _rule("/api/backup-collection/**", INSTANCE),
    # The copies this central holds of its servers: seen through the servers a person's teams are
    # assigned (the list and the status filter by them, as the list of servers does); a copy named in
    # a path is answered as one that does not exist for a server the person does not see. How
    # collecting works, who is followed and a pass now are the instance's.
    _rule("/api/central-backups", SCOPED, methods=("GET",)),
    _rule("/api/central-backups/status", SCOPED, methods=("GET",)),
    _rule("/api/central-backups/{node}/{kind}", RESOURCE, _NODE_REF, methods=("DELETE",)),
    _rule("/api/central-backups/{node}/{kind}/restore", RESOURCE, _NODE_REF, methods=("POST",)),
    _rule("/api/central-backups/**", INSTANCE),
    # What a central gives this server to deploy from its repositories: a token to clone with and
    # the events of the repository. Only a central's, which sees every team.
    _rule("/api/sources/**", INSTANCE),
    _rule("/api/overview", INSTANCE),
    # The Overview's list for whoever reads the server, joined with what is each person's own; the
    # handler (web/api/attention.py) decides what each principal is told.
    _rule("/api/attention", OPEN),
    _rule("/api/timeline", INSTANCE),
    _rule("/api/integrations/**", INSTANCE),
    # How the console itself is exposed: the server's.
    _rule("/api/console/**", INSTANCE),
    _rule("/api/fleet/**", INSTANCE),
    # The page of a resource across the servers: this central's rows come through its own API as
    # the caller, which narrows them to the caller's teams, and the other servers are asked only
    # for a caller that sees every team (noust.web.api.views).
    # What every server's Docker holds: the machine's, like the zone it lists (before the rule below).
    _rule("/api/views/docker/**", INSTANCE),
    _rule("/api/views/**", SCOPED),
    # A server assigned to a team is that team's: it sees it, tests it and works on it through the
    # central, held at each call to the permission its role holds in that team and to what a team
    # may reach (never a route that is the server's own: noust.web.api.scope). How the central
    # reaches a server, its key, its removal and who it is assigned to are the instance's.
    _rule("/api/nodes", SCOPED, methods=("GET",)),
    _rule("/api/nodes/{node}", RESOURCE, _NODE_REF, methods=("GET",)),
    _rule("/api/nodes/{node}/test", RESOURCE, _NODE_REF, methods=("POST",)),
    _rule("/api/nodes/{node}/events", RESOURCE, _NODE_REF, methods=("GET",)),
    _rule("/api/nodes/{node}/api/{path}", RESOURCE, _NODE_REF),
    _rule("/api/nodes/**", INSTANCE),
    _rule("/events", SCOPED),
)


#: Routes whose handler asks, for a part of what the call may say, that the caller hold a permission
#: over the server itself (:func:`noust.web.api.scope.require_instance_scope` and
#: :func:`~noust.web.api.scope.holds_instance_scope`), with that permission. The rules above say what a
#: route is about; this says which ones reach further than that when their body asks for it, which no
#: rule can tell from the address. ``tests/test_scope_architecture.py`` reads the handlers and holds the
#: two together. A central reads it as well, for a server that cannot judge the caller by itself
#: (:func:`noust.web.api.scope.hold_to_node_version`).
SERVER_PARTS: dict[tuple[str, str], str] = {
    # A recipe that installs packages, or that is root on the server.
    ("POST", "/api/apps"): Permission.SERVER_MANAGE,
    ("POST", "/api/recipes/{name}/install"): Permission.SERVER_MANAGE,
    # The cron jobs and the backup schedule of the original, which are copied or left.
    ("POST", "/api/apps/{domain}/clone"): Permission.APPS_MANAGE,
    # An engine installed on the way, and an extension that runs as the engine's own account.
    ("POST", "/api/apps/{domain}/databases"): Permission.DATABASES_MANAGE,
    (
        "POST",
        "/api/databases/databases/{engine}/{name}/extensions",
    ): Permission.DATABASES_MANAGE,
    # A port that is no visible application's, and an address the web server will call.
    ("PUT", "/api/apps/{domain}/policy"): Permission.APPS_MANAGE,
    # A certificate that joins the server's.
    ("POST", "/api/apps/{domain}/private/certificate"): Permission.APPS_MANAGE,
    # The server's units that carry the tag.
    ("POST", "/api/tags/{tag}/restart"): Permission.APPS_OPERATE,
    # A freeze of every application.
    ("POST", "/api/deploy-freezes"): Permission.APPS_DEPLOY,
    ("DELETE", "/api/deploy-freezes/{freeze_id}"): Permission.APPS_DEPLOY,
    # The copies a central holds of a server's Noust, or of what is of no application.
    ("DELETE", "/api/central-backups/{node}/{kind}"): Permission.BACKUPS_MANAGE,
    ("POST", "/api/central-backups/{node}/{kind}/restore"): Permission.BACKUPS_MANAGE,
    # What the assistant of everybody cost.
    ("GET", "/api/assistant/usage"): Permission.SETTINGS_READ,
    # The server's from beginning to end, which their rule says too.
    ("POST", "/api/waf/install"): Permission.SERVER_MANAGE,
    ("POST", "/api/server/terminal"): Permission.SERVER_TERMINAL,
    ("GET", "/api/webserver/migration/plan"): Permission.APPS_READ,
    ("POST", "/api/webserver/migrate"): Permission.ROOT_EQUIVALENT,
    ("GET", "/api/apps/{domain}/webserver/plan"): Permission.APPS_READ,
    ("POST", "/api/apps/{domain}/webserver/migrate"): Permission.ROOT_EQUIVALENT,
}


#: The kinds of resource a server may hold that belong to no team: a database nobody recorded, a job that
#: names no application, a site Noust never wrote (and a deployment, which names the application it was). A person of a team is
#: answered as if they did not exist (:func:`noust.web.api.scope.enforce_scope`).
KINDS_OF_NO_TEAM: frozenset[str] = frozenset({DATABASE, DEPLOYMENT, DOMAIN, JOB})

#: The lists whose handler may show, beside what is a team's, what belongs to no team to a principal that
#: sees every team. A central holds them back, with the routes addressed to one of
#: :data:`KINDS_OF_NO_TEAM`, from a person of a team on a server that cannot tell such a person apart
#: (:func:`noust.web.api.scope.hold_to_node_version`). ``tests/test_server_rows_through_central.py`` reads
#: the handlers and holds this to them.
SERVER_ROWS: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/backup-schedules"),
        ("GET", "/api/central-backups"),
        ("GET", "/api/central-backups/status"),
        ("GET", "/api/certs"),
        ("GET", "/api/databases/databases"),
        ("GET", "/api/databases/public"),
        ("GET", "/api/databases/servers"),
        ("GET", "/api/databases/servers/{key}"),
        ("GET", "/api/deployments"),
        ("GET", "/api/jobs"),
        ("GET", "/api/jobs/active"),
        ("GET", "/api/jobs/queue"),
        ("GET", "/api/nodes"),
        ("GET", "/api/operations/active"),
        ("GET", "/api/recipes/installed"),
        ("GET", "/api/sites"),
        ("GET", "/api/terminal/sessions"),
        ("GET", "/api/views/activity"),
        ("GET", "/api/views/alerts"),
        ("GET", "/api/views/apps"),
        ("GET", "/api/views/backups"),
        ("GET", "/api/views/certificates"),
        ("GET", "/api/views/cron"),
        ("GET", "/api/views/databases"),
        ("GET", "/api/views/deliveries"),
        ("GET", "/api/views/logs"),
        ("GET", "/api/views/search"),
        ("GET", "/api/views/sites"),
    }
)


def reaches_rows_of_no_team(method: str, template: str) -> bool:
    """
    Args:
        method: The HTTP method.
        template: A route's template.

    Returns:
        Whether the route, not addressed to one application, may answer with or act on something that
        belongs to no team.
    """
    if (method.upper(), template) in SERVER_ROWS:
        return True
    rule = rule_for(method, template)
    return (
        rule is not None
        and rule.scoping == RESOURCE
        and any(ref.kind in KINDS_OF_NO_TEAM for ref in rule.refs)
        # Under an application, the call is the team's application's, which a central tells apart.
        and not any(ref.kind == APP for ref in rule.refs)
    )


def rule_for(method: str, template: str) -> Rule | None:
    """
    Find the rule that governs a route.

    Args:
        method: The HTTP method.
        template: The route's template, such as ``/api/apps/{domain}/restart``.

    Returns:
        The first rule that matches, or None when no rule names the route.
    """
    for rule in RULES:
        if rule.matches(method, template):
            return rule
    return None
