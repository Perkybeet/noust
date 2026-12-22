# API changelog

What changed in the HTTP API, release by release, for people who write against it. The product's
own changes are in the `CHANGELOG-*.md` files; this one only says what a client can notice. The
promise it is held to, and how an operation is deprecated and retired, are in
[api.md](api.md#versions-and-compatibility).

Each release has up to five lists (a major release puts its breaking changes first, so a client reads
them before the rest):

- **Added**: new operations, parameters, fields and response codes. Always compatible.
- **Changed, without breaking a client**: behaviour that moved and that a client written to the
  documentation does not notice.
- **Deprecated**: an operation announced as going away, with its `Sunset` date and what replaces
  it. It keeps working until then.
- **Removed**: an operation retired after its `Sunset`.
- **Breaking changes**: anything a client written against the previous baseline could notice
  that is not a removal after notice (a security fix, an operation that never worked). Each
  entry says what, why and what a client does now. A change here also changes
  `panel/openapi.baseline.json` in the same commit (`python scripts/api_compat.py --update
  --accept-breaking`).

## 4.4.0

API version 1. No operation is removed or deprecated, and `python scripts/api_compat.py` keeps passing
against the schema of 4.3.0.

### Added

- `POST /api/nodes/{node}/host-key/scan` reads the SSH host key a server presents now beside the one the central
  kept, and `POST /api/nodes/{node}/host-key` (sudo mode) accepts it by its fingerprint and opens the tunnel
  again. Both need `fleet.manage`.
- The summary of sending the copies that wait has `busy`: how many another pass was already sending.
- `GET /api/system/health` has one more check, `Compose stacks`.
- `GET /api/fleet/settings/status`: `sync` can now be `conflict`, for a server that is behind a setting of
  the fleet and where applying it does not change that, and each cell carries `conflict` (`null` unless
  `sync` is `conflict`): `why` (`held`, the server has one of that name that this central did not make, or
  `rejected`, the server refused this value), the sentence (`message`, `hint`, `coded`) and, for `rejected`,
  the server's own words (`said`, `code`, `output`). `if_followed` can be `conflict` too. A row another
  central made no longer reads as this central's `in_sync`. The server's own `GET /api/auth/fleet/self`
  says which central it takes the caller for.

### Changed, without breaking a client

- The verdict of `GET /api/apps/{domain}/diagnose` is `degraded` only with a probable cause; a warning with
  nothing to do about it no longer changes it.
- `POST /api/nodes/{node}/host-key` is held for a second person when approvals are on: the first call answers `202`
  with `approval_required`, like `POST /api/nodes/{node}/rekey`, and the fingerprint in its body is what is
  approved. `POST /api/nodes/{node}/host-key/scan` waits for nobody.
- `GET /api/apps/{domain}/address` answers `kind: site` with its address for a static or PHP site on a server,
  where it answered `none`.
- SCIM: a `PATCH` that removes a user's `userName` or a group's `displayName` answers `400` (`mutability`), where it
  answered `200` and did nothing.

## 4.3.0

API version 1. No operation is removed or deprecated, and `python scripts/api_compat.py` keeps passing
against the schema of 4.2.0.

### Breaking changes

Security fixes. None removes an operation or changes a schema, and `python scripts/api_compat.py` keeps passing;
each is what a client written against 4.2 could notice.

- **A Compose stack that gives a container the server is refused where it was accepted.** Until 4.2.1 the check
  that every deployment of a Compose stack goes through refused `privileged`, the Docker socket and mounts of
  Noust's own state or of another application's files, and let every key it did not list pass. It now also
  refuses devices, the capabilities that give the machine, the host's namespaces, switched-off confinement,
  another cgroup parent or runtime, `provider:`, every path of the server outside the application however a link
  spells it (a mount, the file of a secret or a config, an `env_file`, a build context or a build secret, an
  `include`, an `extends`, a volume's `driver_opts.device`), a download, and a project, volume, network,
  container name or image that belongs to another application or to Noust. It refuses a key of the compose file
  that it does not know (the sentence `compose_guard.unknown_key` names it), among them the keys that give the
  server without a mount (`use_api_socket`, a `post_start` or `pre_stop` command with `privileged`, a build
  entitlement, a host or `macvlan` network), and a file that an `include` or an `extends` brings in and that
  cannot be read (`compose_guard.composition_unreadable` and its siblings). It reaches `POST /api/apps` (a Compose
  source, `compose_document` or a recipe), updates and redeploys, `PUT /api/apps/{domain}/compose/document` and
  `PUT /api/docker/stacks/{name}/compose`. A deployment that asked for any of it as a new stack, or that an update
  adds, fails with the error `compose_guard.asks_for_root` (the lines, and the command that records an exception,
  in its hint) or, for what no exception allows, `compose_guard.asks_for_what_no_stack_may`; as a job it is a
  failed job whose `error_coded` is that sentence. The routes that write nothing (`POST /api/compose/analyze`,
  `POST /api/apps/{domain}/compose/document/check`, `POST /api/docker/stacks/{name}/compose/check`) report each
  line, and `PUT .../compose/document` is a `400` on `document` that lists them. A document sent as text to
  `analyze` or to `compose/document` takes no exception; the Docker zone's editor, which edits a stack's own
  document, does. What a stack already had is warned about and not refused, whether its file says it or only a
  variable, an `include` or an `extends` does: what a stack had is what it was accepted with (kept in Noust's
  store) and what its containers were given of the server, which Noust asks Docker for, `privileged`, the sockets
  of container runtimes, Noust's state and another application's files included for a stack that ran with them
  when 4.3 took it over. When Docker does not answer, the update is refused with its own words
  (`compose_guard.cannot_tell_what_it_has`). The exception is recorded at
  `PUT /api/apps/{domain}/sandbox/compose-exception` (`root_equivalent`, sudo mode) and goes with the application
  when `DELETE /api/apps/{domain}` removes it.
- **Adopting, or bringing, a stack that runs with what gives the server to a container is a `409`.**
  `POST /api/apps/adopt`, `POST /api/docker/stacks/{name}/bring` and `.../bring/preview` answered with the plan or
  the registration, with a warning in the log; they now refuse with the error body of every refusal plus
  `host_access`, the list of lines of the compose file that give the container the server, `host_access_digest`
  (which lines they are) and a `hint` with the command. `accept_host_access: true` (below) goes on, with that
  digest. A body that never named it keeps working for every stack that does not run with such lines.
- **Starting or restarting a Compose stack, or changing its environment, can be refused for what the stack would be
  given.** The start of a stack is held to what was judged when it was deployed. `POST /api/apps/{domain}/start`
  and `/restart` (and what restarts a stack through them: a tag, the fleet, the Docker zone) answer `409`
  (`error: startheldbackerror`, `coded.code: compose_gate.refused` or `compose_gate.cannot_tell`, the lines in
  `hint`) when what Compose resolves for the stack now gives a container the server and the stack was not
  accepted with it; the stack keeps running as it was. `PUT` and `PATCH /api/apps/{domain}/env` (and every writer of the
  `.env`: a shared variable, a rotated secret, a linked database) answers `400` (`coded.code:
  compose_gate.env_refused`) when the new variables would do that, and writes nothing. A client that restarted
  a stack after changing its variables to point a mount somewhere new now gets that answer, and deploys again
  (`POST /api/apps/{domain}/deploy`, which judges the change) or records why with the exception.
- **The user of an `http(s)` address is hidden wherever an address is shown or recorded.** The audit trail, what
  the MCP endpoint returns, the process monitor's samples and the values of variables that are addresses showed
  a password as `***` and a token placed as the user of the address (`https://<token>@dev.azure.com/...`) as it
  was. The user is `***` now (`https://***@dev.azure.com/...`, and `https://***:***@host/...` with a password), so
  a client that read a token from there reads `***`. An application's `source` hid it already, and an SSH address
  (`git@host:path`) is not touched.

### Added

- **More of what the server says carries its code.** `warnings_coded` beside `warnings` on the answers of
  `POST /api/apps/adopt` and `POST /api/docker/stacks/{name}/bring` (and `.../bring/preview`): the same order,
  a code and values for each line that is a sentence of the catalog and `null` for one that is not yet, so a
  console says "this folder has no repository" and "nothing made from this file has run" in its own language.
  `reason_coded` beside `reason` on each check of `GET /api/server/security`, which also reaches the `detail_coded`
  of the attention list's security findings. A destination that does not answer
  (`400 destination_unreachable`) carries `coded` (`backup_destinations.unreachable`, whose fix is the `hint`),
  with rclone's words still verbatim in `output`.
- **A container of an application that keeps falling is a failure of the application in the attention list.**
  `GET /api/overview` and `GET /api/attention` carry it as a reason of the application's own row
  (`code` `service_failed`, `kind` `state`, `actions` `view_log` and `diagnose`, and `detail_coded`
  `attention.container_*`, which says how often the container restarted and whether memory ran out). It is read
  from Docker only where the machine has one this Noust may use, once for each time the Overview is kept (15
  seconds), and only for containers an application owns.
- **Copies that were made and have not reached a destination** (item 201). The listing of every kind of
  copy (`GET /api/backups` and `GET /api/backups/{backup_id}`, `GET /api/volume-backups`, `GET /api/databases/backups`
  and `GET /api/self-backup`) carries `pending_sends` on each copy: an empty list for one that is everywhere it
  was meant to be, otherwise one entry per destination it is still owed to, with `destination`, `reason` (what
  the destination said, verbatim), `attempts` (the deferred tries made), `since`, `next_attempt_at` and
  `permanent` (whether what it said is of the kind waiting does not mend). The console draws it; no operation
  is added, and the pass that sends them again is `noust backup resend`, a timer and the central's own scheduler,
  not a route. A run whose copy only waits for a destination is no longer a failed run: the policy's last result
  stays `ok` while the copy is owed, and is `failed` only when the destination refused it for good (a credential,
  a quota). A client that raised an alarm on that failure reads `pending_sends` instead.
- **Accepting what a stack runs with, when it is adopted or brought** (`accept_host_access`).
  `POST /api/apps/adopt`, `POST /api/docker/stacks/{name}/bring` and `POST /api/docker/stacks/{name}/bring/preview`
  take `accept_host_access` (default `false`): go on although the stack runs with what gives the server to a
  container (a device, the Docker socket, a path of the server). Without it such a stack is a `409` (see Breaking
  changes). With it the adoption needs `root_equivalent` (`403 permission_denied` otherwise; the preview of the
  Docker zone writes nothing and does not ask) and records the lines, who accepted them and when, as the
  application's compose exception. The answer of `POST /api/apps/adopt` carries `host_access` (the lines recorded)
  and `accepted_by`; the exception is read and revoked at `/api/apps/{domain}/sandbox/compose-exception`, as before.
  **What is accepted is what was shown.** The three operations take `host_access_digest` (default `""`), the digest
  of the lines the person was shown, which the `409` that lists them and the previews (`host_access`,
  `host_access_digest` in `DockerBringOut` and in the adoption's answer) give. `accept_host_access: true` without
  it, or with the digest of other lines, is a `409` that lists the lines as they are now, with their digest (the
  coded sentence `compose_guard.host_access_changed` when the digest was of other lines), and nothing is
  registered. A client reads the digest from the answer that listed the lines and says it back with the
  acceptance.
- **The Docker zone, what its lists draw** (item 189). `GET /api/docker/containers/stats` (`docker.read`): every
  container's consumption in one reading (`items[]` with `usage`, `read_at`). Each image and its update plan have
  `source` (`registry`, `built_noust`, `built_other`, `unknown`); each volume has `backup` (`state` `scheduled`,
  `copied` or `none`, `last_at`, `via`); each network has `ranges` (`subnet`, `gateway`).
  `POST /api/docker/stacks/{name}/bring/preview` (`docker.read`, no sudo mode) is the preview of bringing a stack to
  Noust, with the credentials in what Compose and the checkout say masked. `GET .../compose/versions` has
  `editable`, `why_code` and `why`; the document of a stack a database engine or Noust keeps says `why_code: owned`.
  `POST /api/fleet/docker/images/check` (`docker.manage`) asks every server for its look for new versions as one job.
- **Databases on a machine that only has Docker** (items 187 and 188). `GET /api/databases/servers`,
  `/api/databases/databases` and `/api/databases/engines` answer `200` on the central of a NAS with what there is (the
  database containers Noust runs, their databases and their users) and carry `system`, `{available, reason}`: the
  sentence the table of functions says for the engines of the system (`features.containers_only`), so the console
  says why there is no PostgreSQL of the machine's own instead of offering to install one. Making an instance, a
  database and a user, copying it and restoring it work there from end to end.
- **Six functions of the table that the console used to derive** (item 12), each in `session.central.features` with
  its sentence: `deploy_here` (the page that turns on deploying on the machine's Docker; a hub's, and a server says
  `features.hub_only`), `system_processes`, `system_files` and `system_updates` (the machine's own processes, disks
  and packages; a container image says `features.needs_host`, and updates also need a package manager and root:
  `features.needs_package_manager`, or the platform's own sentence when it cannot update) and `zero_downtime` (blue/green
  and the relay of a stack; refused to a container host as `features.containers_only`, and by the same guard the
  command and the job use). What one application can (a stack has no files of this kind, a static site no
  zero-downtime) is still read from the application: `GET /api/apps/{domain}/zero-downtime` says `eligible` and why, and
  `GET .../files` answers `400` for a container or a stack. There is no field that says it for every ability in one
  place yet.
- **What a token and the built-in assistant may do alone** (`/api/config/approval-policy`). `GET` (permission
  `settings.read`) is the table: a row for each permission that changes something (`permission`, `area`,
  `description`, `key`, `changed`, `operations`) with four cells (`caller` `token` or `assistant`, `environment`
  `production` or `other`; `value`, `default`, `chosen`, `offered`, `fixed`, `reason`, `legacy`), the floor the
  assistant never goes below (`floor`) and what the security profile asks (`profile`). `PUT` (`security.manage`,
  sudo mode, and a second person where the server asks for one when it gives more freedom) takes `cells` and
  `reset`, all or nothing, and a value the cell does not offer is a `400` naming what it may be. The table is a
  person's to edit: a token, even one issued for sudo mode that holds `security.manage`, and the assistant's own
  token are refused with `403` (the sentence `callers.person_only`, "This is for a person") by `PUT` and by
  `POST /api/config/approval-policy/preview`, since the table governs that class and a token could otherwise take
  its own "never" out. `POST /api/config/approval-policy/preview` validates a change like the `PUT`, writes nothing and says which
  cells change (`changes`), the `commands` that make the same change, the `credentials` that would behave
  differently, how many requests already wait and whether saving asks for a second person. The audit event is
  `approval.policy`.
- **A call the policy holds or refuses.** For a token or the built-in assistant, the guard of the API answers
  `202 approval_required` (`coded.code` `approvals.held_by_policy_token` or `approvals.held_by_policy_assistant`,
  the same `fields`: `approval` and `state`) or `403 approval_never` / `approval_floor`
  (`fields`: `caller`, `environment`, `permission`). A client that never meets a policy meets nothing new: a
  token is `alone` everywhere until somebody changes the table.
- **Who called, on a request.** `GET /api/approvals` and `GET /api/approvals/{id}` carry `origin` (`rule`,
  `policy` or `both`), `caller`, `environment`, `domain`, `needs`, `client` (the name and version the token's
  client said of itself, `declared` always true), `credential` (`id`, `name`, `owner`) and `owned`. The list
  takes `caller` and `origin`. A person who holds what a call the policy held needs, and the owner of the token,
  read and decide it, and the list and `GET /api/attention` count it for them.
- **What a token did** (`/api/auth/tokens/{token_id}/activity`, `/activity/{n}`, `/activity/{n}/undo`, and
  `GET /api/auth/credentials`). A token's interventions (what it did without a silence of thirty minutes) with
  their timelines, read from the audit trail; `GET .../undo` is the plan of leaving one as it was (an item for
  each application it deployed, and what it did that has no way back here, with why), and `POST .../undo`
  (permission `apps.deploy`, sudo mode; `202` a job) does it, `409 schema_changed` asking the confirmation of a
  deployment that changed the database's schema. The built-in assistant is one credential for each person
  (`kind: assistant`, its interventions are its conversations); `GET /api/auth/credentials` lists it once. The
  audit event is `auth.token.undo`.
- **A tool of MCP that changes something takes `approval`**, the number of the request a person approved for
  exactly that call, and a call that waits for a person is answered "Not done", not as an error.
- **The copies a central holds of its servers** (`/api/central-backups`). The central comes for each server's
  copies through the tunnel it already has (the tunnel goes one way on purpose: the central collects, a server
  never sends). `GET /api/central-backups` lists what it holds (`node`, `kind`, `owner`, `size`, `files`,
  `verified`, `state`) and `GET /api/central-backups/status` says how collecting is going: `following` (`following`
  of `of`, and the servers whose answer differs), one row per server (`following`, `last_error` with a stable
  `last_error_code`: `unreachable`, `refused`, `ceiling`, `disk_full`, `mismatch`, `support.mode`: `full` or
  `databases_only`, what it `held`, what is `moving`) and, for the instance, `settings`, `space` and `directory`.
  Both need `backups.read` and show a team the servers of its teams. `PUT /api/central-backups/settings` (the knobs;
  a limit given as `0` is taken off) and `PUT /api/central-backups/nodes/{node}` (`follow`: `true`, `false` or `null`
  for the fleet's answer) need `backups.manage` and sudo mode; `POST /api/central-backups/collect` (`node`, `force`;
  `202`) needs `backups.run`. `DELETE /api/central-backups/{node}/{kind}?item=` lets a copy go (`backups.manage`,
  sudo mode) and `POST /api/central-backups/{node}/{kind}/restore` (`item`, `target_node`, `target`, `options`; `202`,
  a job; `backups.manage`, sudo mode) gives a copy back to the server it came from or to another and restores it with
  the manager of its kind. The audit events are `central_backup.settings`, `.collect`, `.delete` and `.restore`.
- **What a server offers its central** (`/api/backup-collection`, all of it `instance`: a team never reaches it).
  `GET /api/backup-collection` lists the copies the server holds (`known` is the fingerprint the central has: an
  unchanged list is a short answer), `GET /api/backup-collection/files` serves one file by `offset` and `length`
  with its checksum, `PUT` and `GET /api/backup-collection/held` tell it which copies the central has so that its
  retention waits for the rest (at most 14 days), and `/api/backup-collection/returns` (`POST`, `PUT`, `complete`) and
  `POST /api/backup-collection/restore` receive a copy the central gives back (`backups.manage` and sudo mode, as
  any restore). Reading is the new permission `backups.collect`, held by `admin` and refused to a server's `read`
  and `deploy` ceilings (`403`, with the command that raises it, `noust fleet access --level admin`): a copy is the
  `.env` and the databases of every application, and `deploy` is "update and go back on what exists". The central
  says it in that server's row of `GET /api/central-backups/status` (`last_error_code: ceiling`) and goes on with
  the others. The audit events are
  `backup.collection.held` and `backup.collection.read`, and `backup.uncollected_delete` when retention had to delete
  a copy the central did not have yet.
- **What the fleet's settings say of who follows them** (`GET /api/fleet/settings/status`, permission
  `fleet.read`). Each setting carries `following` and `of`: how many of the servers it is meant for follow
  it, counted once by the server (the central is never one, and neither is a server a channel's route cannot
  match on). Each cell of a server carries `waiting` (the central holds a version for it that it has not seen
  the server hold, also when the server cannot be read: `sync` keeps its meaning) and `if_followed` (for an
  independent server, the `sync` it would have if it followed the fleet again; `null` otherwise). `sync` is
  now also `unsupported` for a server that runs a Noust without that kind of setting and `refused` for one
  whose published ceiling does not let the central set it, where both were only ever said of the whole server.
  [central-operate.md](central-operate.md#where-each-server-stands) says each.
- **Apply one setting.** `POST /api/fleet/settings/apply` takes `only`, a list of `kind/name` that limits what
  is pushed, left or let go of on every server. An entry that is not a kind the fleet manages, with a name
  that kind accepts, and a setting the fleet has is a `422` naming `only`. The fleet action `settings_apply`
  takes the same option, `400` for a bad one.
- **Take over when a server follows again.** `PUT /api/fleet/servers/{node}/settings-mode` takes `adopt`
  (default `false`): with `managed`, the settings the server kept under a name of the fleet's are taken over
  instead of left as a `conflict`. With `independent` it is a `400` naming `adopt`. The audit event
  `fleet.setting.mode` carries `adopt` when it was asked.
- **A server's policy as a setting of the fleet.** `GET /api/fleet/settings` lists a seventh kind, `policy`, with
  one setting called `general`: `updates_check`, `ssl_email`, `backup_max_per_app` and `delivery_max_minutes`,
  all four required, no secret. Setting it needs `settings.manage` and sudo mode like the other kinds.
  `GET /api/config/policy` (permission `settings.read`) and `PUT /api/config/policy` (`settings.manage`, sudo
  mode) are the server's own route for it: the four are written together and nothing else, each judged by the
  rule of its own key (`400` naming the field), and `GET` also says whether the server's operator chose any of
  them (`customized`). A server that lacks the route (before 4.3) lists `policy` in none of the `kinds` of
  `GET /api/managed-settings` and its cell says `unsupported`. A central never reaches a server's
  `PATCH /api/config` for it: a signed push may use the route and nothing else of `/api/config`.
- **A certificate is judged on its own life** (`GET /api/certs`). Each certificate carries `state`
  (`healthy`, `renewal_pending`, `critical`, `expired` or `unknown`), `life_days` (how long it lives, the assumed
  90 when its start is not known, with `life_assumed` saying so), `fraction_left` and `not_before`. A client no
  longer counts days to decide whether to worry: one of 45 days is healthy with 25 left and one of 90 is not.
  `days_remaining` and `expires_on` mean what they did. A server before 4.3 sends none of the new fields, and a
  client that reads `state` falls back to its own thresholds when it is absent.
- **When the registration of a domain expires** (`GET /api/apps/{domain}/domains`, permission `apps.read`).
  Each name carries `registration`, what the domain's registry last said (`status`, `expires_at`, `days_left`,
  `registry`, `checked_at`, `detail`), or `null` when it was never looked at. Reading it asks nobody: the
  monitor asks once a day, and only while `monitor.domain_expiry` is on (off by default, the domain name goes
  to its registry). [domains.md](domains.md) says what is asked of whom.
- **Four more notification events.** `GET /api/notifications/events` and the `events` of a channel
  (`/api/notifications/channels`) list `cert_renewal_failed`, `app_oom_killed`, `domain_expiring` and
  `domain_expired`, all on by default (the two of the registration are only raised while
  `monitor.domain_expiry` is on). A client that sends the whole `events` map of a channel keeps working: a key
  it leaves out takes its default.
- **A restore that was tried is evidence.** The compliance document (`GET /api/compliance`) lists the control
  `restore_drill_days` (`backup.drill_days`, 30 days, `0` turns it off), and the ENS report
  (`GET /api/ens/report`) carries the check `ENS-BAK-03` and the indicators `restores_tested_percent` and
  `restore_time_observed_seconds`.
- **A task that runs once** (`POST /api/cron`, `POST /api/cron/preview`). Both take `once_at`, the moment in
  the server's time (`YYYY-MM-DD HH:MM`, or with an offset, which is converted), and then `schedule` is
  ignored. A moment that has passed, one that is not a date and a time, or one more than two years ahead is a
  `400` naming `once_at` in `fields`, and `hint` says the time it is on the server. The task is a timer with that one date and
  `Persistent=true`, so a server that was off at that moment runs it when it comes back; its service records
  how it ended and removes both units. Each task in `GET /api/cron` carries `once` and `once_at` (ISO 8601 with
  the server's offset), and its `schedule` is `once`. A server before 4.3 ignores `once_at` and would make a
  task that repeats: a client reads `GET /api/cron/history` first, which such a server lacks.
- **What a one-time task left** (`GET /api/cron/history`, permission `apps.read`, the server's like the rest of
  `/api/cron`). The runs of the last 30 days, newest first, each with when it was asked for (`run_at`), how it
  ended (`result` in systemd's word, `exit_code`, `ok`), whether it came `late` (the server was off, and ran
  it when it came back), when it started and ended, and the last lines it printed with credentials masked.
  `zone` is the server's zone, the one every `run_at` is written in.
- **Change where a firewall rule admits from, in one step**
  (`POST /api/server/security/firewall/rules/{rule_id}/source`, permission `server.host_access`, sudo mode).
  The body is `{"source": "any" | an address | a network}`. The new rule is made, the old one removed, and the
  whole waits once for the confirmation every change of access waits for, which undoes it when nobody gives
  it. The answer is a job, as for the other firewall changes; a change the guard refuses (it would cut off an
  SSH session open now) is a `400` and queues nothing. Each rule in `GET /api/server/security/firewall`
  carries `source_changeable`, whether this route can move it. A server before 4.3 has neither.
- **The audit log as a CSV** (`GET /api/audit/export`, permission `audit.read`). It takes `format` (`ndjson`,
  the default and what it always answered, or `csv`) and the filters of the console's Audit page: `action`,
  `result`, `actor`, `category`, `categories`, `correlation_id`, `target` and `q` (the search box), next to
  `since` and `until`. The CSV has a last column, `detail`, with what the event recorded, credentials of a
  recognisable shape masked, and a cell a spreadsheet would run as a formula is written as text. The audit
  event of an export (`audit.export`) says the period, the format and the filter.
- **The Docker zone** (`/api/docker/...`, permissions `docker.read` and `docker.manage`, both new). What Docker
  has on a server, whoever made it, each object with its `owner` (`app`, `database`, `noust` or `nobody`) and
  what the caller may do to it (`can`: `start`, `stop`, `restart`, `remove`, `console`, with `via` naming the
  command that does it through its owner and `blocked` saying why not). Read: `summary` (what asks for
  attention, worst first, the counters and the disk), `engine` (the doctor), `restart-loss` (what would not
  come back after a restart), `stacks`, `containers` (paged, with filters), `containers/{ref}` (why it is the way
  it is, where it comes from, what it uses), `containers/{ref}/logs`, `images`, `volumes` (and `volumes/sizes`,
  measured apart), `networks` and `cleanup/plan`. Change (sudo mode): `POST containers/{ref}/start|stop|restart`,
  `DELETE` a container, an image, a network or a volume (named a second time), `POST containers/{ref}/terminal`
  (a console in any container, recorded like the others) and `POST cleanup`, which applies a plan as a job with
  the `token` it was shown with. What an application, a database engine or Noust owns is answered `409
  docker_owned`, and a plan that changed is `409 plan_changed` with the plan as it is now. The live log is the
  WebSocket `/ws/docker/logs/{ref}`. The zone is the machine's: a person of a team is refused all of it. A
  server without Docker, or with an engine below API 1.41, answers the reads with `available: false` and the
  doctor's report. A central that is a hub and was not told to deploy on its machine's Docker
  (`NOUST_DEPLOY_HERE`) answers the whole zone, `/ws/docker/...` and the console of a container `409 hub_role`
  (`features.needs_deploy_here`) and asks Docker nothing, for reading as for changing; the session says
  `features.docker_zone.available: false` there, and a server, or a hub that was told, is not affected. A central
  lists the zone of every server at `GET /api/views/docker/{summary,attention,engine,
  stacks,containers,images,volumes,networks}`, and a server before 4.3 is an `unsupported` outcome there.
- **A cleanup plan says what it would remove.** `GET /api/server/storage/cleanup/plan` carries `entries`: the
  name, the `owner`, the `size_bytes` and the `reason` of each thing.

- **What Noust watches by itself, and where it says so.** `GET /api/alerts/watching` (permission `server.read`)
  answers the root of Alerts: `watcher` (whether `noust-monitor`, which does the watching, runs: `running`,
  `not_running`, `disabled`, `not_installed` or `unknown`, with the command that fixes it), `notifications`
  (the master switch, when a pause ends and the server's channels that can deliver, each a name and a type, never
  a setting) and `watches`: each with its `state` (`on`; `off` when its check is turned off; `muted` when none of
  its messages is on anywhere), its `events` and whether each is on, the `params` its sentence quotes, the
  channels that would take what it says (`reach`, with `limited` for one that narrows what it hears), `offer`
  (the setting and the value that turn on a watch that ships off, `monitor.domain_expiry` today) and
  `asks_outside`. [notifications.md](notifications.md) lists the watches.
- **What needs this person, as one list.** `GET /api/attention` (permission `self`, narrowed by the handler)
  returns `items` and `total`: the Overview's own list (for whoever holds `server.read`) joined with the requests
  waiting for the caller's decision, a newer Noust (`server.manage`) and the recipes with an update
  (`apps.read`, only the caller's teams'), worst first. Each item and each reason of the Overview's list now
  carries `origin` (`state`, `alert` or `security`; absent from a server before 4.3, where it is a state), and the
  list holds more: the machine's own facts (`subject.kind: machine`: pending security updates, broken packages,
  a reboot that is due, the end of support of the system, a disk, the clock, the swap, failed services) and the
  open findings of the hardening checks (`subject.kind: finding`), read from the last run and never starting one.
  A client that listed only the kinds it knew keeps working: a row of a kind it does not know has a `title`, a
  `severity` and reasons with codes.
- **A firewall or SSH change nobody confirmed.** `GET /api/notifications/events` lists `access_change_reverted`
  (on by default): said through the channels when the timer undoes a change to the firewall or to SSH that was not
  confirmed in time.
- **How an application can run, and how it does.** `POST /api/apps/inspect` answers `ways` (null from a Noust before
  4.3, which a client reads as "nothing to choose"): `choice` (both ways can be), `proposed` (`server` or
  `container`: the form of the first of `detected_types`, as it always was, unless this machine cannot run it),
  `why` (a sentence with its code), and one object per form, `server` and `container`, each with `status` (`yes`,
  `no` or `hidden`), the `app_type` to create the application with to run it that way, for a container `via`
  (`dockerfile`, `railpack`, `compose`) and, for a container built from its Dockerfile, the `port` the Dockerfile
  exposes (a Node.js repository's own `default_port` is Node.js's), and when it cannot be a `reason` with its code,
  its English and its fix.
  `GET /api/apps/{domain}/runs` (`apps.read`) says how an application that exists runs: `form` (`server` or
  `container`), `via` (`dockerfile`, `railpack`, `image` or `compose`) and, for a container, the `image` that serves.
- **The built-in assistant** (`/api/assistant`), off until an administrator turns it on
  ([assistant.md](assistant.md)). `GET /api/assistant/settings` (`settings.read`) says what is chosen and never
  returns the key (`has_key`, `key_set_at`); `PUT /api/assistant/settings` (`settings.manage`, sudo mode) chooses the
  provider, the limits and the prices and turns it on or off; `POST /api/assistant/probe` (`settings.manage`) asks
  the provider what it can do, as sentences with a code; `POST /api/assistant/off` (`settings.manage`, sudo mode)
  turns it off and revokes every token it holds; `GET /api/assistant/presets` (`settings.read`) lists the providers
  by name; `GET /api/assistant/usage` (`settings.read`: what the assistant made it do for the person in the last
  hour and a conversation's totals need `assistant.use`) says what it cost and the limits; and a person's own
  conversations are listed, read and deleted at `/api/assistant/conversations` (`assistant.use`). `GET
  /api/auth/session` carries `assistant` (`enabled`, `can_use`, `tools`, `model`, `location`, `mask_personal` and,
  when it is not offered to this caller, a `reason` with a code); the assistant is not a row of `central.features`,
  which says what the role and the machine can do. A new permission, `assistant.use`, held by the administrator
  and operator roles and by no team role, and never by an API token, whatever it was issued with: the
  conversation routes (`POST`, `GET` and `DELETE /api/assistant/conversations`, the turns and the proposals)
  answer a token `403` with `callers.person_only`, while reading the settings, the presets and the spending
  (`GET /api/assistant/usage` without `conversation`) with a token works. A `PUT /api/assistant/settings` that moves
  the provider to another origin (scheme, host or port) without `api_key` in the same request takes away the key
  that was saved and turns the assistant off (`has_key: false`, `enabled: false` in the answer). The tokens of the
  API carry `caller` in what they authenticate (`token` or `assistant`); no route can ask for the second.
- **Asking the built-in assistant** (`assistant.use`, a person's own conversations only). `POST
  /api/assistant/conversations` begins one and `POST /api/assistant/conversations/{id}/turns` asks a question in it
  (`message`, and optionally `page`, `server` and `locale`): it answers `202` at once and the turn runs in the server.
  What it does arrives on `/events` as the new **`assistant`** event, to the streams of the person who asked (an API
  token of that account is not given it) and to no other (`start`, `text`, `step`, `proposal`, `warning`, `usage`, `end`; see [api.md](api.md)). `GET
  /api/assistant/conversations/{id}/turns` has all of it again (what each turn read, its answer cut at the lines of
  the system it quotes, the calls it proposed, what it was not offered, what stopped it, the model that answered and
  where it is), and `POST .../turns/{turn}/cancel` stops one between two steps. The calls it **proposes** are listed at
  `GET .../proposals` with their exact call (`call`: method, path, query, body and the `X-Noust-Request-Id` to make it
  with) and fingerprint; the person's browser carries one out with the person's own session and reports it at `POST
  .../proposals/{id}/outcome`, which the server accepts only when the audit trail shows the call was made, or rejects
  it at `POST .../proposals/{id}/reject`. A question while the conversation still answers is `409
  assistant_turn_running`, an account that already has two answers being written gets `429` with
  `assistant.turn.account_busy`, and a server answering as many as it may is `429 queue_full`. The audit events `assistant.proposal`
  and `assistant.outcome` are new.
- **Keeping the messages of a channel together** ([notifications.md](notifications.md#keeping-messages-together)).
  `GET /api/notifications/events` gives every event a `subject` (`deploys`, `alerts`, `backups`, `security` or
  `system`) and the answer a `subjects` list in the order the console offers them. `GET
  /api/notifications/channels` gives every channel type a `grouping` (`topics`, `replies` and, when it can do
  neither, a `reason` code: `incoming_webhook`, `workflow_webhook`, `custom_bot`, `no_threads`, `incidents`,
  `receiver` or `not_yet`) and every channel its `notices`: a topic of a Telegram group that stopped taking
  messages (`code` `topic_lost`, `topic`, `subject`, `reason` in Telegram's own words, `at`). A Telegram channel takes
  a setting `topics` (subject to topic number) beside `thread_id` and `threads`. `POST
  /api/notifications/channels/{name}/topics` (`settings.manage`, sudo mode; `recreate`) asks the group, through the
  channel's bot, to create the topics its subjects are missing and saves their numbers; a group that cannot take them
  is an answer, not an error (`problem`: `not_forum`, `not_member`, `no_right`, `chat_unreachable`, `unreachable` or
  `refused`, with `detail` in Telegram's words), and a channel that is not Telegram's or has no bot yet is a `400`.

- **What the sign-in screen is told before anybody has signed in, while the server has no account.**
  `GET /api/auth/session` answers an anonymous caller `accounts_exist: false` and `first_start`
  (`token_shown_by`: `installer`, or `container_log` for a central in a container, whose access token is in the
  container's log and was shown by no installer). Once the server has an account both are `null` again, as they
  always were for a caller who is not signed in, and a signed-in caller has no `first_start`.
- **Where the new versions of a Noust installed from an app store arrive from.** `GET /api/system/version` and
  `GET /api/system/update` carry `installed_from` (`ugreen-app-center`, or `null`). While it is set the version
  check gives no `update_command` and no `refresh_command`, and `POST /api/system/update` answers `501` with the
  error `app_store` (its `hint` says to update through the store), where a container answered `container_image`
  with the command of Docker's.
- **What the assistant's settings say of the consent to call a host of your own, and what the console's report
  says it replaced** (item 171). `GET` and `PUT /api/assistant/settings` carry `private_host`, the host and port
  the operator consented to this server calling for the assistant (`localhost:11434`), or empty: `allow_private_host`
  is the assistant's own consent, kept with its settings for that host and port, it does not add the host to
  `security.allow_private_hosts` (which the assistant still honours), and it goes when the provider changes and
  when the assistant is turned off, so the request that turns it on says it again. `GET
  /api/system/support-report` carries `replacements`, each a `real` name and the `alias` it became, longest first,
  when `hide_domains` was asked, so what a client adds to the same report is replaced the same way. Each row of `GET
  /api/config/approval-policy` has `operations.person`, how many of its operations are a person's decision whole
  (making and lifting a deploy freeze): the assistant only proposes them whatever its cell says.

- **The plan of an operation** (item 183). An operation that has one says where it is in its own OpenAPI entry,
  `x-noust-plan` (`method`, `path`, `operation`), and the plan is a `POST` that changes nothing, runs nothing that
  changes anything and asks for no sudo mode: `POST /api/apps/{domain}/update/plan`,
  `.../deployments/{deployment_id}/rollback/plan`, `.../restart/plan`, `.../stop/plan`, `.../start/plan`,
  `.../limits/plan`, `.../domains/plan`, `.../domains/{name}/plan`, `.../delete/plan` and `.../migrate/plan`,
  `POST /api/certs/{domain}/renew/plan` and `POST /api/docker/cleanup/plan`. It is read with the permission to read
  what the operation would change (`apps.read`; `docker.read` for Docker), takes the operation's own body and answers
  one shape: `effect`, `commands`, `files`, `steps`, `findings`, `unknown`, `needs`, `blocked`, `operation`,
  `subject`, `asked_remote` and `omitted`, each sentence with its code and values. A client reads `x-noust-plan` to
  know whether an operation has one: a server before 4.3 publishes none. A credential that already has two plans
  being made gets `429`. [plans.md](plans.md).
- **First deployments that failed** (item 141). `GET /api/first-deploys` (permission `apps.read`, `domain` filters)
  lists, newest first, the first deployments whose job failed and left no application: `job_id`, `domain`, `origin`
  (`source`, `image`, `compose` or `recipe`), `source` with every credential masked, `branch`, `app_type`, `recipe`,
  `created_at`, `error` verbatim, `error_coded` and `finished_at`. A domain that has an application, one whose newest
  attempt is running or worked, a dismissed one and one older than two weeks are not listed. `POST
  /api/first-deploys/{attempt}/dismiss` (`apps.manage`) puts one away.
- **Where an application is reached, and how to reach it** (items 188, 189). `GET /api/apps/{domain}/address`
  (`apps.read`) answers `kind` (`site`, `port` where no web server of Noust's serves it, or `none`), `url`, `port`
  and `proxy_hint`: `target`, `scheme`, `host`, `port`, the `headers` the reverse proxy of the NAS sets (`name`,
  `meaning`, `nginx`), `websocket` and `read_timeout_seconds`, or `null` where a site of Noust's serves it.
  `POST /api/apps/adopt` answers `kept_by` (`unit`, or `docker` where the central deploys with the
  machine's Docker), `address` and `restart_loss` (what a restart of the machine would not bring back).
  `POST /api/central/container-host/check` (`docker.manage`) is the report of whether a central can deploy on its
  machine's Docker, as `noust central deploy-here check` prints it, and `GET /api/central/schedule` (`server.read`)
  lists what the central runs itself where the machine has no timers, with when each runs next, how the last run
  went and how many runs it stood for.
- **The port that answers.** An application (`GET /api/apps/{domain}` and the list) carries `serving_port`: the port
  that answers now, which in zero-downtime mode is the serving instance's (green is on the port after the
  record's), and `port` otherwise (item 146).
- **A token narrowed by a name** (item 163). `POST /api/auth/tokens` takes `preset` (`read_apps`, `deploy_only`,
  `deploy_and_restart` or `backups`) instead of `permissions`, and `GET /api/auth/roles` lists them as
  `token_presets` (`id`, `permissions`) with `tenant_permissions`, what a token bound to a team, a project or an
  environment can ever hold. A preset the issuer does not hold all of is refused whole.
  `GET /api/auth/roles` also says `token_never`, a list of the permissions that no token holds whatever its owner
  holds (`assistant.use` today: the built-in assistant is for people, though a role holds it), so that a dialog that
  makes a token leaves them out of what the token will be able to do (item 171).
- **The proof a first second factor asks for** (item 132). `POST /api/auth/2fa/enroll` and `POST
  /api/auth/passkeys/registration/options` take an optional body, `{"password": ...}`, which an account without a
  second factor gives when its sign-in is older than ten minutes.
- **Replacing rules in one step** (item 139). `POST /api/server/security/firewall/rules` takes `replaces`, up to 16
  ids of rules to remove with the new one: the narrow rule is made first and the wide one removed after it, under
  one confirmation window, and only a rule that allows exactly the port is replaced. The guard of SSH and of the
  console keeps holding for what would be removed.
- **The invitation's address** (item 149). The answer of `POST /api/auth/invitations` carries `public_url`
  (`web.public_url`), the address the link is built from, or `null` when the server was never told one, so a client
  can say that a link made from a local address means nothing to the person invited.
- **More of what the server says carries its code** (item 151). A failed job has `error_coded`, the sentence of
  the catalog it failed with, and `error_output`, the failing program's own words apart; the same pair of text and
  code, `coded`, `detail_coded`, `title_coded` or `notes_coded`, is on the answers of the web application firewall,
  HTTP/3, passkey availability, the search of logs, the journal's retention and the overview's candidates and
  changes. The English text is unchanged.
- **A server out of file descriptors says so.** Any route can answer `503` with the error `descriptors_exhausted`,
  its sentence, the fix and the command, where it answered `500` with no name (item 165).

### Changed, without breaking a client

- **A write of the configuration cannot turn on deploying on the machine's Docker.** `PATCH /api/config` and
  `PUT /api/config` answer `403` (the sentence `config.deploy_here_not_from_console`) for any write that would
  leave `central.deploy_here` on when it was off, whether it names the key, the `central` section or a whole
  document: what the write leaves is judged, not the route it came by. Turning it off, and sending the value it
  has back, are not refused.
- **The MCP endpoint refuses a path argument that cannot be one part of a path.** A tool whose argument is `.`,
  `..`, empty or holds a control character answers with a sentence the model can correct (`Argument 'domain'
  cannot be one part of a path...`), where the value was sent as it was and could be taken for another operation by
  whatever carried the request.
- **The listings of the Databases area on a central that deploys containers** answer `200` with what there is and
  the reason there is no engine of the system in `system`; they answered `409` (the refusal of `databases`) before,
  and the console had nothing to draw. A server's answer is the same plus `system: {available: true}`.
- **The verdict of `POST /api/apps/inspect` on a machine that only has Docker** says `how_it_runs.why.nothing_runs_here`
  for a project that would run natively (it advised `noust setup init`), and no longer names Railpack for a project it
  cannot build; the verdict and `ways` come from the same table.
- **`Strict-Transport-Security` of the console** is sent only on the name `noust console expose` published it on
  (setting `web.hsts`: `auto`, `always` or `never`), and no longer carries `includeSubDomains`. It used to be on
  every response over TLS.
- **The subject of an email about a thing that has a way back** is the same in every message about it
  (`[Noust] Application: shop.example.com (web-1)`, `[Noust] Deploy: ...`) and no longer carries how it went, and the
  later messages carry `In-Reply-To` and `References`. The webhook's payload does not change.
- `PUT /api/config/notifications/telegram` changes only the bot and the chat. It used to write the whole block, so
  the topics, the events and the route of the channel went with it.
- **Setting up an account's first second factor needs a recent proof** (item 132). `POST /api/auth/2fa/enroll` and
  `POST /api/auth/passkeys/registration/options` answered for any session of an account that had no factor. They
  now answer `403` with `identity_proof_required` (the sign-in is older than ten minutes: send the account's
  password in the body) or `fresh_sign_in_required` (the account has no password: sign in again), and a token that
  acts for an account never counts as a recent sign-in. A wrong password is `401 invalid_credentials` and is counted
  like one at sign-in. An account that already has a factor is not asked.
- **A token the master token or root issues is narrowed to what was asked** (item 163). `POST /api/auth/tokens` with
  `permissions` used to drop them without a word when the token had no owner, and a "deploy only" token held
  everything its scope allowed. It holds what was asked, and no more than whoever issues it holds.
- **`PUT /api/config/smtp` with no host is `422`** on the field that says what to enter, where it saved an e-mail
  channel that could not send (item 137). Taking the account away is a write of the whole block and is not
  affected.
- **The actor of the master token, and of an account, is one name** (item 152). A job, the audit trail and Activity
  say `master` for the master token in a browser as they do for a Bearer (a job's actor was twelve characters of
  its session's id), and an account is its username.
- **A firewall or SSH change that nobody confirmed is recorded as undone** (item 138): the audit events are
  `server.firewall_expired` and `server.ssh_expired`, where the timer's undoing was recorded under the event of the
  change itself. One an operator undoes by hand keeps its original event.

## 4.2.0

API version 1. No operation is removed or deprecated, no documented response code changes, and
`python scripts/api_compat.py` keeps passing against the schema of 4.1.0. What a client may notice is
under Changed: one field that becomes optional, one refusal that is new and one that is tighter.

### Added

- **Home panels, one set per account.** `GET /api/auth/dashboards`, `PUT /api/auth/dashboards/{dashboard_id}`,
  `DELETE /api/auth/dashboards/{dashboard_id}` and `POST /api/auth/dashboards/order` (permission `self`)
  keep each account's panels of the console's Home: a name, whether it follows the server or the
  fleet, and a closed version 1 layout on a grid of 12 columns (40 widgets, 20 panels per account, 32 KB).
  They are under `/api/auth`, so a central never forwards them. The master token, which is no account,
  is answered `400`.
- **A picture of the operator's own on the sign-in screen.** `GET /api/auth/sign-in/appearance` says what
  the screen draws in place of Noust's own drawing (`image: null` when nothing is set) and what a picture
  may be, and `GET /api/auth/sign-in/image` serves it; both are public, because the screen is drawn before
  there is a session. With `?v=<sha256>`, the digest `appearance` gave, the picture is cacheable for a year
  (`public, max-age=31536000, immutable`); any other digest is `404`. It is served as `image/png`,
  `image/jpeg` or `image/webp`, whichever its bytes are, with `nosniff`. `PUT /api/auth/sign-in/appearance`
  sets it (`{image: <base64>, fit: "cover" | "contain", alt}`; leave `image` out to change only the fit and the
  description) and `DELETE` removes it: permission `security.manage`, sudo mode, one audit event each
  (`auth.sign_in_image.set` and `.remove`). The file is judged by its content (PNG, JPEG or WebP, up to
  1 MiB and 4096 pixels on a side; an SVG or an animation is refused) and stored without its metadata. The
  refusals are `400` with a `coded` sentence (`sign_in_image.*`). It is the only route whose request body
  may be larger than a mebibyte. Under `/api/auth`, so a central never forwards it to a node and a fleet
  token never reaches it.
- **Every job says what it is.** A job (`GET /api/jobs`, `/api/jobs/{id}`, `/api/jobs/active`, the queue,
  the `job` event) carries `title`, `{code, params}`: a sentence of the server's catalog for the console
  to say in its language. `name` is unchanged.
- **Long operations that are not jobs are announced.** The `operation` event of `/events` (a `start` and
  an `end` with `id`, `title`, `target`, `domain`, `actor`, `at` and the result) and
  `GET /api/operations/active` (permission `apps.read`) cover starting, stopping and restarting
  applications, services and database engines, running a cron entry, verifying a backup, the monitor's
  install and scan, a probe's check, a node's test, the firewall's install, importing Compose, syncing
  and moving an environment, clearing the build cache, applying a build or a declaration, rebooting or
  shutting the server down, reloading the sites, applying the fleet's settings and turning on or
  rotating backup encryption. None of those routes changes its response code.
- **What every server of a fleet runs now.** `GET /api/fleet/jobs/active` (permission `fleet.read`): one
  row per server with its jobs and operations and a `status` (`ok`, `unsupported` for a server that has
  not been updated to 4.2, `unreachable`); it never fails as a whole.
- **The server's software.** `GET /api/server/software` (permission `server.read`) lists every component
  Noust uses: whether it is installed, its version, who installed it (`noust` or `unknown`) and what
  depends on it. `GET /api/server/software/{component}/impact` says what a removal would take with it.
  `POST /api/server/software/{component}/install` keeps the permission each feature had for its install;
  `POST /api/server/software/{component}/remove` needs `server.host_access` and sudo mode (and
  `databases.manage` for an engine), is refused with its reason while something uses the component, and
  never purges. `GET /api/fleet/software` (permission `fleet.read`) gives one row per server, `unsupported`
  for a server that has not been updated to 4.2.
- **Compliance reports per active framework.** `GET /api/compliance/check` carries `enabled`, `checked_at`,
  `host` and `version`, and `format=markdown` downloads the report (with `X-Noust-Report-SHA256`).
  `GET /api/ens/check` carries `enabled`: with no ENS framework on it judges nothing.
- **What an unknown security profile was read as.** `GET /api/compliance` carries `legacy_profile_valid` and
  `legacy_profile_read_as`.
- **More of what the server says carries a code** ([api.md](api.md#sentences-with-a-code)): beside the English
  text a client already read, never instead of it, and the text of the sentences below is unchanged unless
  its line says so.
  - Published ports: `GET /api/streams` carries `support.coded` (nginx missing, built without the stream module,
    nothing loading it, an unreadable or foreign configuration; a fix that is nginx's own output stays in
    `support.hint` with no code of its own). `POST /api/streams/plan` and `POST /api/streams` carry
    `warnings_coded` beside `warnings`, and the latter `firewall_coded` beside `firewall`, which now says
    "1 rule" and "N rules" where it said "rule(s)". A refusal to publish (`409`) carries `coded`.
  - Diagnosis: every check of `GET /api/apps/{domain}/diagnose` carries `coded` beside `summary`, and the
    response `probable_cause_coded` beside `probable_cause`, for the checks `unit`, `port`, `http_direct`,
    `http_nginx`, `journal`, `nginx_log`, `certificate`, `last_deployment`, `oom`, `disk`, `blue_green`,
    `zero_downtime`, `php_fpm` and `containers`. `evidence` is what the system printed and has no code.
    A count says "1 day" and "N days" where it said "day(s)". `noust diagnose --json` prints the same fields.
  - A Compose stack's Docker networks: `GET /api/apps/{domain}/networks` carries `findings_coded` beside each
    network's `findings` and `reason_coded` beside `reason`.
  - Files: `GET /api/server/storage/cleanup/plan` carries `effect_coded` beside `effect`; `GET /api/server/swap`
    carries `reason_coded` beside `reason` and `warnings_coded` beside `warnings`; and a run of
    `GET /api/server/storage/history` (and the result of a cleanup job) carries `reason_coded` beside `reason`
    when the reason is one of the server's sentences, which the history keeps as text and reads back.
  - The process monitor: each entry of `GET /api/monitor/observations` and of a scan carries `detail_coded`
    beside `detail` (`monitor.observation.resource_usage`, `monitor.observation.name_pattern`), read back from
    the detail the monitor stored; a detail stored in other words before 4.2 has none.
  - Sites: the answer of creating, enabling, disabling, deleting and saving the configuration of a site
    (`SiteActionResponse`) and of `POST /api/sites/reload` carries `coded` beside `message`. A client tells a
    site created without HTTPS from one that came well by the code (`sites.created.without_tls` and
    `sites.created.without_tls_because` are the warnings, and so is `sites.created.not_loaded`, which said
    only that the web server would not load it), never by looking for words in `message`.
  - The new-application wizard: `POST /api/apps/inspect` carries `verdict_coded` beside `verdict` and
    `suggestion_coded` beside `suggestion` (a sentence of its own: what to install). A source nothing
    recognised is still a `400` whose `detail` and `hint` are English, and the body now carries `coded`: the
    hint is the fix of that sentence, the entry of the server's catalog that ends in `.hint`. The text of the
    sentence for a missing program says "noust setup init" without the backticks it had.
  - What a job is doing: a job (`GET /api/jobs`, `/api/jobs/{id}`, `/api/jobs/active`, the `job` event) carries
    `current_step_coded` beside `current_step`, and each entry of `logs` carries `coded` (null for a line a tool
    printed), when the step or the line is one of the server's sentences: the standard jobs (deploy, update,
    rollback, backup, restore, upload, delete, migrate, point-in-time recovery, a database engine's
    installation, a certificate, a command in an application, the renewal) and the jobs of an application's
    own pages (sandbox test, system packages, hardening, tuning, identity, replicas, zero downtime, staged
    builds, release bundles, the disk limit, clone, import and the certificates of its domains). The jobs of the
    server's own pages (updates, security, swap, software, backups of the console, DNS, tunnels) keep saying
    their steps as text.
  - Software: `GET /api/server/software` carries `reason_coded` beside `reason` (why Noust does not change
    this system's packages: an image-based system, no package manager, a hub), null when it does. The title
    of the job an install or a removal queues says its component (`jobs.title.server_action_software_install`
    and `jobs.title.server_action_software_remove`, with the registry's id as `component`) where it said "Run a
    server task". The text of the reason is unchanged.

### Changed

- `PUT /api/config/smtp`: `recipients` is optional; leaving it out keeps the list, an empty list clears it.
- `POST /api/auth/tokens`: `allow_elevated` needs `accounts.manage` from whoever issues the token. Before,
  an operator in sudo mode could issue one to themselves.
- `DELETE` of a database engine (uninstall) answers `409` naming the databases while the engine holds any.
  The `409` bodies of the server's refusals carry `coded` as well as the sentence.
- `POST /api/databases/query`, `/api/databases/query/explain` and `/api/databases/query/export`: a database of
  an engine that does not speak SQL (Redis, MongoDB, ClickHouse) is refused with `400`, "has no query console",
  in both modes. Before, a write sent to one of them ran as the engine's administrator.
- `GET /api/databases/databases` also lists the tracked databases of an installed engine that is stopped, with
  `unverified: true` and no size: whether they are still there is not known until it runs. They were left out.
- A MongoDB engine no longer lists `metrics` among its `capabilities` (it never had metrics to read), and
  `GET /api/databases/databases/{engine}/{name}/slow-queries` of a Redis database answers `reason: "slowlog"`
  where it said `not_supported`, with the command that reads its slow log in `how_to_enable`.
- `POST /api/services` with `raw_content` (a whole unit file written by hand) is refused with `400` when
  `systemd-analyze verify` rejects it: `output` carries systemd's own words, `fields.raw_content` says which
  field, and nothing is written. Before, only the console's unit file page asked for that check (through
  `POST /api/services/verify`) before it saved; the manager now asks it for whoever creates a unit this way.

## 4.1.0

API version 1. This section is everything that differs from 4.0.0, the schema that release shipped. The
API gains 79 operations (1,050 in 4.0.0, 1,129 now), loses none, and deprecates five; compared with the
schema of 4.0.0, `python scripts/api_compat.py` keeps passing. Every new route declares its permission
(`x-noust-permission`), and the ones that change something and need sudo mode say so
(`x-noust-requires-elevation`: 373 operations now, 351 in 4.0.0).

### Breaking changes

What a client written against 4.0.0 can notice, most likely first. None removes an operation, a parameter
or a field; each changes what a call answers.

- **More routes wait for a second person when approvals are on.** With `approval.enabled` (and always under
  `ens-medium`), these answered `200` or `201` and ran at once; they now answer `202` with
  `approval_required` and run when a security officer approves the exact call
  ([api.md](api.md#approvals)): `POST /api/teams/{team}/access`, `POST /api/teams/{team}/members`,
  `PATCH /api/teams/{team}/members/{username}` (a new member, or a higher role), `PATCH /api/access/roles/{role}`
  (when the role would hold a permission it does not hold), `PATCH /api/auth/accounts/{username}` when its body
  carries `roles`, and the four routes that set what a sign-in source hands out: `PUT /api/auth/oidc/config/{provider}`,
  `PUT /api/auth/saml/config/{provider}`, `PUT /api/auth/ldap/directories/{name}` and
  `PUT /api/auth/scim/sources/{name}` (when the source is new or would hand out different roles). They were
  role grants one person could make alone. `x-noust-requires-approval` marks them: 54 operations now, 40 in
  4.0.0 (six of the 14 added are routes that are new in this release). A client handles them as the routes that
  already did: it takes the request from the `202`, waits for a decision and sends the same call again with
  `X-Noust-Approval`. Removing a binding, a membership or a source, lowering a role and any change that
  leaves things as they are still answer at once.
- **`PUT /api/config/webserver` (and `PATCH /api/config` with `webserver`) can answer `409` with
  `error: webserver_in_use`.** The setting is the web server new applications are put behind; every
  application keeps the one it was deployed behind, so changing it is refused while applications or sites are
  still behind the other server, with how many are where. It used to save and send the next application to a
  server that did not hold ports 80 and 443. `GET /api/config/webserver` answers `applies_to`
  (`new_applications`), `applications` and `sites` (how many are behind each server); moving them is
  `POST /api/webserver/migrate`.
- **`POST /api/apps/{domain}/identity/migrate` can be refused (`400`) for a folder only the shared account can
  write.** It used to check only that the application answered after the move. It now reads the absolute paths
  of the `.env` and the unit first, and names the folder, who owns it and the ways forward. The call takes an
  optional body, `shared_group`, a group the new account joins so it can write there (a request with no body
  is unchanged).
- **A write of `security.allowed_sources` judges each entry** (`PATCH /api/config`). An entry has to be a host,
  an organisation, a repository or one of `local`, `push`, `upload` and `recipes`; a user, a token, a port, a
  path, a bracket or a wildcard over a whole top-level domain is refused with the shapes that work, and a list
  written in brackets is read as a list.

### Added

#### Roles and accounts

- One list of roles ([security-roles.md](security-roles.md)): `GET /api/roles` (`accounts.read`: the roles,
  every permission with what it allows, how many owners can sign in, and `duties_apart`), `GET /api/roles/{name}`,
  `POST /api/roles` (`name` and `permissions`, with `label` and `description`), `PATCH /api/roles/{name}`,
  `DELETE /api/roles/{name}`, `POST /api/roles/{name}/duplicate`, `POST .../reset` (put a role Noust ships back
  as it comes, so it follows the release again) and `POST .../offers` (`accept` and `dismiss` what a newer
  release offers a role that was edited). They need `accounts.manage` and sudo mode. A role answers `kind`
  (`seeded`, `protected` for the owner, or `custom`), `edited`, `follows_noust`, `offers`, `holders`,
  `holder_count`, `bindings`, `joins_duties`, `governing`, `running` and `can_edit`, `can_delete`, `can_reset`
  and `can_duplicate`.
- `GET /api/roles/review` (`accounts.read`): what the frameworks in force make of the roles, which roles join
  governing the server with running it, the accounts that hold them and what to split.
- `PUT /api/auth/accounts/{username}/roles` (`accounts.manage`, sudo mode) sets every role an account holds, the
  first being the one that names it; an empty list is a `422` of the schema.
- `roles` on `POST /api/auth/accounts`, `PATCH /api/auth/accounts/{username}` and `POST /api/auth/invitations`
  (instead of `role`); `roles`, `permissions` (what they hold together, outside any team) and `owner` on every
  account; `roles` on `GET /api/auth/session`. The first account of a server is made its owner as well, unless a
  framework keeps duties apart.
- Errors of the roles routes carry `coded.code`: `roles.unknown` (`404` or `400`); `roles.name_taken`,
  `roles.too_many` and `roles.in_use` (`409`); `roles.name_invalid`, `roles.name_system`, `roles.owner_protected`,
  `roles.owner_by_owner`, `roles.last_owner`, `roles.seeded_kept`, `roles.reset_custom`,
  `roles.permissions_unknown`, `roles.permissions_none`, `roles.permissions_many`, `roles.no_roles`,
  `roles.offer_unknown`, `roles.separation_role`, `roles.separation_account` and `roles.auditor_exclusive`
  (`400`). Giving or taking the owner role is `400` `roles.owner_by_owner` for an account that is not an owner,
  by `PUT .../roles`, `POST /api/access/bindings` (scope `instance`), `POST /api/auth/accounts` and
  `POST /api/auth/invitations`.
- `email` on an invitation is where it is mailed and, when no `person_ref` is given, who the person is.
  `POST /api/auth/invitations` always makes the invitation: `emailed`, `email_error`, `email_error_hint` and
  `email_error_coded` (`mail.no_transport`, `mail.no_public_url`, `invitation.mail_failed`) say whether the mail
  went and, if not, why.
- `own_counts` on every control of `GET /api/compliance` (whether the operator's own number limits without a
  framework), and `items` on a warning of the plan `POST /api/compliance/plan` answers (for
  `roles_join_duties`, the roles).

#### The fleet

- Resources across the servers ([api.md](api.md#a-resource-across-the-servers)): `GET /api/views/apps`,
  `databases`, `sites`, `certificates`, `backups`, `cron`, `logs` (with `q`, `since`, `until`, `level` and
  `limit`), `alerts` and `activity` (with `limit`), each asking for the permission of the page it stands for.
  Every answer carries `resource`, `generated_at`, `partial`, `fleet`, `servers` (the central first),
  `nodes` (one outcome for each server: `ok`, `stale`, `unreachable`, `unsupported`, `forbidden` or `error`),
  `refusals` (servers that refuse the same thing, once, with the missing permission as `coded`) and `items`
  (the row as that server lists it, plus `node`, `local`, `page` and `href`). `node` is repeatable and
  `@central` is the central itself; `refresh` asks the servers again.
- `GET /api/views/search` (`q`, `kind`, `node`, `limit` up to 200): a server, application, database, site,
  certificate or scheduled task on any server, a server that is down found by its name.
  `GET /api/views/deliveries` (`settings.read`; `state`, `channel`, `node`, `limit`): the record of
  notification deliveries of every server in one list.
- The fleet's settings ([central-operate.md](central-operate.md#settings-of-the-fleet)), on the central:
  `GET /api/fleet/settings` and `.../settings/{resource}` and `.../settings/{resource}/{name}` (`fleet.read`),
  `GET /api/fleet/settings/status` (where each server stands on each setting), `PUT` and `DELETE
  /api/fleet/settings/{resource}/{name}` (`fleet.manage` and the permission the server's own route for that
  kind asks, sudo mode; `value`, `scope` `fleet` or `node:NAME`, `apply`), `PUT /api/fleet/servers/{node}/settings-mode` (`managed` or `independent`),
  `POST /api/fleet/servers/{node}/settings/{resource}/{name}/restore` and `POST /api/fleet/settings/apply`
  (`nodes`, `adopt`, `restore`, `restore_all`, `plan`; a fleet job with each server's progress). The kinds are
  `channel`, `alert_rule`, `backup_destination`, `registry`, `variable` and `console_link`; another kind is a
  `400` `fleet_settings.kind_not_yet`. A secret is sent and never answered (`***`; sending `***` keeps the
  stored one). Each answer carries two axes for each server and setting: `origin` (`fleet`, `central_exception`,
  `local_exception`, `independent`, `none`) and `sync` (`in_sync`, `pending`, `diverged`, `release_pending`,
  `not_applicable`, `unreachable`, `unsupported`, `refused`, `unknown`).
- On a server, what a central keeps on it: `GET /api/managed-settings` (`settings.read`: each setting managed,
  the centrals that call it, `last_call_at`, `quiet_for_s` and `keeps_watch`), `PUT` and `DELETE
  /api/managed-settings/{resource}/{name}` (what the central records as applied or released) and
  `POST .../restore` (the operator asks for the fleet's value back). A server takes a central's push as sudo
  mode only for these routes, only under an `admin` ceiling, and a push without a person in front names the
  person and the change: `X-Noust-Actor: fleet-sync on behalf of <person> (change <id>)` with
  `X-Noust-Elevated: change:<id>`; anything else signed that way is refused (`fleet_sync_refused`,
  `fleet_sync_ceiling`). A central also sends `X-Noust-Actor-Permissions` (what the person may do; a server
  before 4.1 reads `X-Noust-Actor-Role`) and, from its monitor, `X-Noust-Heartbeat`.
- `GET` and `PUT /api/notifications/console-url` (`settings.read`, `settings.manage`): the address of the
  central's console that a server builds the links of its notifications from (`notifications.console_url`).
- `GET /api/fleet/dns` (`fleet.read`; `node`, `refresh`): every server's part in Noust DNS, and
  `POST /api/fleet/dns/cluster` (`fleet.manage`: `primary`, `secondaries`, `epel`, `plan`; a fleet job).

#### Sources and GitHub

- The central's side ([central-sources.md](central-sources.md)): `GET /api/fleet/sources` (`fleet.read`: whether
  the App is set up and reachable, and for each server whether it holds a lease, which, how long is left and
  what keeps it from having one), `GET /api/fleet/sources/deliveries` (`node`, `state`, `limit`: each forwarded
  event with its attempts, the jobs it started and whether the deployment or preview it started is followed),
  `POST /api/fleet/sources/leases` (`fleet.manage`; `nodes`, `repositories`, `force`: renew now, and call it
  with `nodes` and `repositories` before creating the first application of a repository on a server) and
  `POST /api/fleet/sources/deliveries/{forward_id}/retry`.
- A server's side: `GET /api/sources/leases` (`apps.read`: who leased what, for which repositories, how many
  seconds are left; never the token), `PUT` and `DELETE /api/sources/leases` (`apps.deploy`: what the central
  calls to hold or drop a lease) and `POST /api/sources/events` (`apps.deploy`: a push the central forwards).
- `warnings` on `GET /api/integrations/github` and on the App manifest: GitHub has no address to deliver this
  central's pushes to (`sources.webhook_unreachable`, with the commands that fix it).
- Codes of `sources.*`: `node_unsupported`, `node_ceiling`, `node_unreachable`, `node_refused`,
  `node_independent`, `github_refused`, `no_installation`, `not_reachable`, `no_app` (`409`), `webhook_unreachable`,
  `forward_gave_up`, `forward_refused`, `delivery_not_retryable` (`409`), `central_only`, `lease_expired` and
  `lease_expired_quiet`.

#### Databases and engines

- Database servers ([databases-instances.md](databases-instances.md)): `GET /api/databases/servers` (`engine`
  filters) and `GET .../servers/{key}` list the system's engines, Noust's containers (stopped ones too) and the
  databases an application's stack runs, each with `key`, `engine`, `flavour`, `version`, `runs_in`, `state`,
  `port`, `memory_limit_mb`, `image`, `digest`, `custom_image`, `app`, `support`, `end_of_life`, `databases`,
  `default`, `default_source` and `actions`. `PUT` and `DELETE .../servers/{key}/default` (`databases.manage`)
  choose and clear the default of an engine (one for each flavour, so MySQL and MariaDB each have theirs); a
  database made with just the engine's name goes to it. `400` `database_servers.default_app` and
  `database_servers.default_not_ready` (field `server`); `404` `database_servers.unknown`.
- `POST /api/databases/databases/{engine}/{name}/adopt` (`databases.manage`) adds a database the engine has and
  Noust does not manage. Every database of `GET /api/databases/databases` answers `noust_state` (`added`,
  `not_added`, `missing`, `unverified`) and `actions` (`["add_to_noust"]` when it is not added); `409`
  `databases.already_added`.
- Versions without support: each version of `GET /api/databases/instances/catalog` answers `support`
  (`supported`, `ending_soon`, `ended`, `unknown`), `unsupported`, `end_of_life` and `platforms`, and the catalog
  takes `engine` (a flavour). `POST /api/databases/instances` takes `unsupported_ok`; without it a version that
  has no security fixes is a `400` `confirmation_required` on that field (`database_servers.unsupported_ended`
  or `database_servers.unsupported_ending`, with the engine, the version and the date). The plan answers
  `unsupported`, `requires_unsupported_ok`, `unsupported_coded`, `support`, `end_of_life` and, for an image of
  your own, `digest_pending` (the digest is read when the instance is made).

#### Domains, DNS and the web server

- Noust DNS ([network-dns-server.md](network-dns-server.md)), on a server: `GET /api/dns/noust/server` (whether
  it is installed, set up as a primary or a secondary, running, what it listens on, its zones and secondaries,
  the addresses it could answer on, the firewall, and `warnings` for availability and amplification, to show
  and have accepted before installing), `POST .../server/install` and `POST .../server` (`role`, `hostname`,
  `listen`, `primary_address`, `transfer_key`, `epel`; a job, `server.host_access`, sudo mode; `409`
  `confirmation_required` names what the EPEL question needs; `501` for a platform it cannot run on),
  `DELETE .../server` (`delete_zones`), `GET .../server/key` (the key the servers sign transfers with), and
  `POST` and `DELETE .../server/secondaries[/{address}]`.
- Its zones: `GET`, `POST /api/dns/noust/zones`; `GET`, `PATCH`, `DELETE .../zones/{zone}`;
  `POST .../zones/{zone}/records` and `PATCH`, `DELETE .../records/{record_id}`; `GET`, `PUT .../zones/{zone}/dnssec`
  (`enabled`, `ds_removed`; the DS records to give the registrar, empty while the key is being made) and
  `POST .../dnssec/ds-published`; `GET .../zones/{zone}/delegation` (glue, name servers, DS and the steps in
  order) and `.../delegation/check` (what the world answers and what is still missing). A record is `400` by
  field; a change Knot refuses is `502` with its output. The codes are `authdns.*`.
- `ionos` is a provider kind of `/api/dns/providers`.
- The web server move ([network-webserver.md](network-webserver.md)): `GET /api/webserver/status` (the setting and,
  for each server, whether it is installed, running, starts at boot, its version, and how many applications and
  sites are behind it), `GET /api/webserver/migration/plan` and `GET /api/apps/{domain}/webserver/plan`
  (`to`, `domain`, `all`, `text`: the mode, `live` or `handover`, the blockers, what has no equivalent, the
  protections that would be lost, the modules, the confirmation to ask for, and for each site its findings),
  and `POST /api/webserver/migrate` and `POST /api/apps/{domain}/webserver/migrate` (`to`, `domains` or `all`,
  `accept_losses`, `confirm`; a job, sudo mode, `root_equivalent`, and a second person when approvals are on). Without
  `accept_losses` the answer is a `400` `confirmation_required`; without `confirm` the same `400` carries the
  text to ask; a blocker is a `409` with `error: webserver_move` and its first cause as `coded`. The job's result
  says what was rejected, not served or not restored.
- `GET /api/server/ports` (`server.read`): every claim over TCP and UDP (system, application, Compose stack,
  published port, database, engine, DNS, process), lowest port first, with who holds it.
  `POST /api/deploy-keys/server` (`server.host_access`, sudo mode, audited) makes the server's own SSH key when
  there is none and answers its public half only; it never replaces one.
  `POST /api/tunnels/install-cloudflared` (`server.manage`, sudo mode; a job) adds Cloudflare's repository with
  its key pinned and installs the connector.

#### Recipes

- Logos ([recipes-format.md](recipes-format.md#logos)): `logo_source` (`simple-icons` or `asset`), `logo_icon`,
  `logo_license` (the licence of the file) and `logo_origin` on a recipe; `GET /api/recipes/{name}/logo` takes
  `scheme=light|dark` and answers the mark painted for that theme.
- Recipes that cannot be installed: `unavailable_code`, `unavailable` (a code and its values), `unavailable_text`,
  `unavailable_hint` and `replaced_by` on a recipe (`unavailable_reason` stays the evidence, as written);
  `GET /api/recipes` takes `available`, `unavailable_code` and `tested` filters. The codes are
  `recipes.unavailable.*`: `licence`, `not_for_production`, `no_image`, `not_an_application`, `host_ports`,
  `archived`, `platform_stack`, `root_equivalent` and `no_sign_in`.
- Recipes that are root on the server: `root_equivalent` (why: `docker_socket`, or a program that runs
  commands for its user) with `root_equivalent_warning`, `root_equivalent_text` and `root_equivalent_hint`.
  `accept_root_equivalent` on `POST /api/recipes/{name}/install` and on `POST /api/apps` (with a recipe);
  without it, `400` `recipes.root_equivalent.confirm_required` carries the command, and sudo mode and
  `server.manage` are needed (`403 elevation_required` otherwise).
- `tested` on a recipe: the `version` that was started for real, the `date`, the `seconds` it took and whether
  that is the version pinned now (`current`).
- `recipes_allowed` on `GET /api/recipes`: false when `security.allowed_sources` names where code may come from
  and leaves recipes out; the requirements of a recipe then carry a `source` item with the command that allows
  them.
- `free_software` on a recipe: false when its licence is not a free software one (source-available, such as
  the BUSL or the SSPL, or open core); `license` names it.

#### Sentences with a code

- `coded` and `notes_coded` on the body of every error (`ErrorResponse`; `null` and empty for an error whose
  words are only its message): `detail` and `hint` as a code and its values, and the sentences that follow
  `detail` in English, each as a code and its values. The English is always sent;
  a client that does not know a code shows it ([api.md](api.md#sentences-with-a-code)). The same on a line of
  `GET /api/system/doctor` (`coded`, `notes_coded`, and `key` and `explain_coded` on its sections), the `problem`
  and `hint` of `GET /api/tunnels`' `support`, the engines and flavours of the database install and provisioning
  choices, the checks of a reboot (`power_checks.*`), and `server.coded` on `GET /api/terminal/status`
  (`terminal.server_off`, `terminal.server_control`, `terminal.server_framework`).
- A request for an approval or a reason says which control asks: `controls.*` among `notes_coded`, with the
  control's key, whether the operator or a framework holds it, and the command that turns it off.
- `actors.through_central`: who acted through a central, as a sentence.
- `title_coded` on the activity of `GET /api/overview` (and on a node's, in the fleet's rows): the title of a
  fleet job as a code and its values (`fleet_job.settings_apply.several`, with `count`), `null` for any other
  job; a `notice` event of the stream carries the same as `coded`. `actor_name` beside `actor` on the same
  entries: the name its owner is greeted by, when the actor is an account; `null` for a token, the master token
  or a webhook. `started_by` on a deployment (`GET /api/deployments`, `GET /api/deployments/{id}`): the name
  of the person who started it from the console, `null` for a push, a command, a token or a job the history
  no longer holds.
- `detail_coded` on a reason of `GET /api/overview`'s attention list: the first line of a failed deployment
  as a code and its values (`deploy_failure.release_unhealthy_back`, with `release` and `previous`), `null`
  when the line is another program's words; a failed job's `notice` event carries the same as `coded` for its
  first line, and what follows it stays as the tool printed it. The codes are `deploy_failure.*`: the release
  or the application that did not pass its health check, and an installation or a build that failed, ran out
  of memory or was stopped for taking too long.

#### Services and the machine

- `units.scheduled` on `GET /api/system/machine`, on its event and on the fleet's rows: the services a timer
  starts (a backup, a scheduled task), waiting for their next run. `scheduled` on a service of
  `GET /api/services`, and `state=scheduled` as a filter.

### Changed, without breaking a client

- **A role of an account is the first of the five roles of 4.0 among its roles, `viewer` when it holds none of
  them.** `role` on an account and on the session is what a client written before 4.1 reads; what the account may
  do is `roles` and `permissions`. A client that decides by `role` of an account that holds roles of its own
  reads `viewer` for it.
- **`POST /api/auth/accounts` no longer requires `role`**: give `role` or `roles`.
- **`units.stopped` and the `stopped` count of a services listing no longer include a service a timer starts**
  that is waiting for its next run. A server with eight scheduled backups and five scheduled tasks used to
  report thirteen stopped units that were in order.
- **A recipe that was listed as unavailable in 4.0 may be installable**: BookStack, Portainer, Coder and
  OpenClaw are (the last three need `accept_root_equivalent`), and OpenBao joins.
- **A probe's name may contain an underscore**, as the name of an alert rule or a channel may: what an object
  of Noust may be called is one table, the same rule for every kind.
- **The text of an approval's `detail` says which control asks for it**, in sentences after the first; the first
  is unchanged.
- **The central's reachability probe asks as `noust-probe`** (it asked with a label the client refused, so it
  never saw a server answer).
- **A notification about an alert someone took on names the person, not the central's credential** ("<person> is
  looking into it"); the stored label is unchanged.
- **A running deployment answers its commit as soon as the source is fetched**, not when it ends.
- **Debug lines of a build no longer appear in a deployment's log.**

### Deprecated

Five operations of the fleet are announced as going away, with a `Sunset` of 2027-05-01 (announced on
2026-10-28). They keep answering as they did, with `Deprecation`, `Sunset` and `Link` headers and
`deprecated: true` and `x-noust-deprecation` in the schema:

| Operation | Successor |
|---|---|
| `GET /api/fleet/apps` | `GET /api/views/apps` |
| `GET /api/fleet/certificates` | `GET /api/views/certificates` |
| `GET /api/fleet/backups` | `GET /api/views/backups` |
| `GET /api/fleet/activity` | `GET /api/views/activity` |
| `GET /api/fleet/logs` | `GET /api/views/logs` |

### Removed

Nothing.

## 4.0.0

API version 1: the first API that has one. This section is everything that differs from 3.3.1, which
is what `panel/openapi.baseline.json` holds. The API gains 617 operations (433 in 3.3.1, 1,050 now),
loses none, and `python scripts/api_compat.py` keeps passing. Work on it was first written down under
the number 3.4.0, which was never published; everything below ships in 4.0.0.

### Breaking changes

What a client written against 3.3.1 can notice, most likely first. None removes an operation, a
parameter or a field; each changes what a call answers or how it is addressed. Where a name from
before 4.0 is still accepted, it is accepted until 5.0 and never written.

- **The console's session cookies are `noust_session` and `noust_csrf`, and the header to echo is
  `X-Noust-CSRF`.** They carried the product's previous name. `GET /api/auth/session` says which, in
  `csrf_cookie` and `csrf_header`, as it always did, so a client that follows it changes nothing. A
  script that names the cookies, or signs in with a jar it filled by hand, signs in again. The cookies
  of 3.x are never read, and a sign-in or a sign-out expires them. The header of before 4.0 is still
  accepted beside the new one, the WebSocket subprotocols of before 4.0 are accepted and answered in
  kind, and an API token with the old prefix works until it is revoked or expires; new tokens start
  with `noust_tok_`. [UPGRADING-4.0.md](UPGRADING-4.0.md#what-still-works-and-until-when) lists each
  old name and when it stops.
- **`GET /api/auth/session` no longer answers its `renamed_from_<previous name>` field.** The console used
  it to tell an operator, once, that the product had been renamed in 3.0; the notice is gone with the
  upgrade from 2.x, which 4.0 does not move. A client that read the field reads it as absent, which is
  what `false` meant.
- **An application's export is written as `"format": "noust-app"` with `noust_version`.**
  `GET /api/apps/{domain}/export` wrote the format name and the version key of the product's previous
  name. `POST /api/apps/import` reads both spellings, and the old version key stays in the schema for an
  export made before 4.0 (read, never written). A script that compares the format name, or reads the
  version key, accepts both. When a central copies an application to a server of 3.3.x, it writes the
  spelling that release reads.
- **A backup destination is tried before it is kept.** `POST /api/backup-destinations` and
  `PUT /api/backup-destinations/{name}` connect with the fields given and answer `400
  destination_unreachable`, with the storage tool's own words, when they do not; the destination is
  not saved (a change that does not connect leaves the destination as it was). `verify: false` keeps
  one that is down on purpose, to be tried later.
- **The administrator holds every permission unless the roles are split.** On a server on the standard
  profile (the default) the `admin` role now also holds the security officer's and the auditor's:
  accounts, security settings, compliance and the audit log. `GET /api/auth/session` lists more
  permissions for it than 3.3.1 did, and a route that answered `403` to an administrator now answers.
  The old matrix is back with `security.roles_split: true`, or with a framework that asks for it (ENS
  medium and high, ISO/IEC 27001, SOC 2; `security.profile: ens-medium` is ENS medium). In the same
  release a person's several accounts are no longer held to the separation of duties, and a new account
  is no longer held at the second-factor enrolment: `mfa_required` and `mfa_pending` are true only where
  a framework asks for a second factor, or the console is published or listens beyond loopback. See
  [COMPLIANCE.md](COMPLIANCE.md) and [UPGRADING-4.0.md](UPGRADING-4.0.md#what-else-changes-on-its-own).
- **An update can be refused for a backup that did not happen.** For an application with a database,
  `POST /api/jobs/update` and the calls that deploy fail the job before anything is pulled or built
  when the backup the update needs fails, instead of warning and going on
  (`noust app backup-required DOMAIN off` turns it off for one application). A Compose deploy or
  update is refused, with the holder named, when its stack publishes a port another application, a
  stream, a database or the console holds.

### Added

#### Versions

- Every route is also served at `/api/v1/...`. It is the same route as `/api/...` (same
  permission, same audit entry), not a copy; `/api/...` keeps working.
- `X-Noust-API-Version: 1` on every response under `/api`.
- `GET /api/openapi.json`: `info.version` is the API's version (`1`; it was the product's
  version, and `unversioned` in the checked-in file), `info.x-noust-version` the product's, and
  `info.x-noust-api-prefix` the versioned address.
- Deprecated operations announce themselves with `Deprecation`, `Sunset` and `Link` headers and
  `deprecated: true` plus `x-noust-deprecation` in the schema. None is deprecated yet.

#### Applications, builds and deployments

- The applications' side of the release:
  - `GET /api/apps/{domain}/env/file` (`apps.read`) is the `.env` as the text of a file, to view or
    to download (`download=true`); values are masked unless `unmask=true`, which needs an admin
    credential and sudo mode and is audited. `POST /api/apps/{domain}/env/sync` (`apps.manage`)
    brings the text of a `.env` into the variables (`prune`, `audience`, `dry_run`) and answers
    with names only.
  - `DELETE /api/apps/{domain}` takes `remove_volumes` and `remove_databases` (both off unless
    asked), next to `remove_files` and `remove_ssl`. `GET /api/apps/{domain}/deletion`
    (`apps.read`) lists what a deletion would touch: the directory, whether the stack has Docker
    volumes, and each database with whether it would be dropped and who else uses it.
  - A container application takes `command` and `entrypoint` (a list of words, `null` for the
    image's own, `[]` to clear it), and `POST /api/apps/{domain}/container/check`
    (`apps.deploy`) says whether its registry image has a newer digest.
  - The webhook of an image from a registry: `GET /api/apps/{domain}/webhook/registry`
    (`apps.read`) and `POST .../webhook/registry/reveal` (`secrets.reveal`, audited) give the
    addresses for Docker Hub and GHCR; `POST /hooks/registry/{domain}` (GHCR's
    `registry_package`, signed with the application's webhook secret) and
    `POST /hooks/registry/{domain}/{token}` (Docker Hub, which signs nothing, so the address
    carries a token derived from the secret) queue an update when a push moved the tag the
    application runs.
  - `GET /api/apps/{domain}/compose/document` (`secrets.reveal`), `POST .../compose/document/check`
    (`apps.manage`) and `PUT .../compose/document` (`apps.manage`, sudo mode) read, judge and
    keep the Compose document of a stack deployed from one; `editable` and `reason` say when a
    stack has none.
- `PATCH /api/apps/{domain}/env` takes `audience` (a name to `both`, `build` or `runtime`) for the
  variables whose audience changes, as `PUT` does; a name that is not in the file after the merge, or an
  audience that is not one of the three, is refused as `audience` before anything is written. Changing
  only the audience of a variable names it in `changed` and sends no value.
- `POST /api/apps/{domain}/deployments/{deployment_id}/rebuild` takes `no_cache` (off by default): the
  commit is built from scratch, with an empty package manager cache and no release on disk reused. A
  request with no body is unchanged.
- `POST /api/apps` takes `team`, `project` and `environment` (where the application goes; omitted, the
  team the caller works in, its default project and `production`), `compose_document` (a Compose
  document typed in, looked at first by `POST /api/compose/analyze`, which judges a document without
  running or saving it), `container` (a container application: a Dockerfile, Railpack or a registry
  image, `container.image`, which then needs no source) and, with a recipe, `recipe_database`,
  `default_backups` and `install_requirements` (install the runtime and the engines the recipe needs
  that the server lacks, which needs sudo mode and the server's permission). `GET /api/apps` takes
  `team`, `project`, `environment` and `tag` filters, and an application answers `team`, `project`,
  `environment` and `tags`.
- The deploy queue ([releases.md](releases-deploys.md#the-deploy-queue)): `GET /api/jobs/queue` (`apps.read`)
  says what is building and what waits, in order, and the limits (`deploy.max_concurrent_builds`,
  `deploy.queue_limit`). One application builds one thing at a time, an update that is already waiting
  absorbs the same request, and one the queue has no room for is `429`. A job answers `queue_position`,
  `waiting_for`, `cancellable`, `cancel_requested` and `cancel_blocked_reason`;
  `POST /api/jobs/{job_id}/cancel` answers the job's `state`, and a deployment that was cancelled has
  the status `cancelled` with `cancelled`, `cancelled_at` and `cancelled_by`.
  `POST /api/jobs/update` takes `no_cache` beside `frozen_ok`.
- `POST /api/deploy` (`apps.deploy`) deploys several applications in one call. Each is a job of its own,
  and one that has nothing new, is not found or meets a full queue is a result of its own that does not
  stop the others ([ci.md](ci.md)).
- `GET /api/deployments/{id}` answers `certificate_state` and `certificate_output`: a certificate the
  authority refuses leaves a deployment that succeeded, served over HTTP, with what the authority
  said kept on it.
- `GET`, `PUT` and `DELETE /api/apps/{domain}/hooks` carry `preview_post_create` (run in order once a
  preview's first deployment serves) and `preview_pre_destroy` (run before a preview is removed), as well
  as the hooks of the application itself ([previews.md](previews.md)).
- Uploads and pushes as sources ([sources.md](sources.md)): `POST /api/uploads`, `PUT` and `GET
  /api/uploads/{upload_id}` (a chunk at the wrong offset is `409` with the offset to resume from),
  `POST .../complete` and `DELETE` take an archive up and extract it; `POST /api/uploads/dockerfile`
  makes a project out of a Dockerfile that was pasted. `GET /api/push` and `POST /api/push/setup`
  (sudo mode, `server.host_access`) say whether the server takes `git push` and prepare it.
- A JavaScript monorepo ([workspaces.md](workspaces.md)): `POST /api/workspaces/inspect` reads a
  repository's workspaces and says which are applications, and `POST /api/workspaces/deploy` (sudo
  mode) queues one application per workspace named.
- Code hosts ([sources.md](sources.md)): `GET /api/deploy-keys` lists the deploy keys and the
  applications each reaches, `GET /api/deploy-keys/server` the public half of the server's own SSH key
  (what to add at the code host before an application exists), and `GET`, `POST`
  `/api/deploy-keys/hosts` and `DELETE /api/deploy-keys/hosts/{host}` the host keys pinned (sudo mode and
  `server.host_access` to pin or forget one). `/api/integrations/gitlab` and its `connections`,
  `connections/{name}/test`, `.../groups`, `.../projects`, `.../projects/{project}/branches`,
  `oauth-apps` and `oauth/authorize|callback` connect GitLab with a token or by signing in;
  `PUT /api/integrations/github/host` chooses the GitHub the App talks to (github.com, Enterprise Server
  or Cloud), and `GET /api/integrations/github` answers `host`.
- Registry accounts for private images: `GET`, `POST /api/registries`, `GET`, `PATCH`, `DELETE
  /api/registries/{name}` and `POST .../{name}/test` (`apps.read`, `apps.manage`). The password is
  written, never read.
- The export document ([delivery.md](delivery.md)) carries `mounts` (a file's text only with
  `with_secrets`), `container` (the settings of a container application, never its registry
  password or build-secret values), and, as `GET /api/apps/{domain}/export` and `POST
  /api/apps/import` now keep them, `delivery`, `source_options` and `app.build`, which the
  endpoints used to drop. A copy to another server through the central carries all of them.
- `POST /api/compose/import` takes `format` (`coolify`, the default, or `dokploy`) and, for a Dokploy
  template, `template` (its `template.toml`); the answer gains `files` (the files the template
  mounts, by path beside the document) and `secret_files` (the ones that hold a generated secret).
  A request that sends neither is unchanged.
- `POST /api/import/applications` and `POST /api/import/proposal` read CapRover too (`platform:
  caprover`; its `token` is the dashboard's password, used to sign in for the request and not kept).
  A proposal gains `storage` (the data the application kept outside its image, with the commands
  that copy it) and `database_details` (the databases it used, with the commands that dump and load
  them); a value that looks like a credential, such as a connection string with a password in it,
  is withheld from `env` whatever its variable is called.
- The runtime of an application ([runtime.md](runtime.md)): `GET /api/apps/{domain}/processes`,
  `PUT` and `DELETE /api/apps/{domain}/processes/{name}`, `POST .../processes/{name}/scale` and
  `GET .../processes/{name}/logs` (the processes that run beside the web process);
  `GET` and `PUT /api/apps/{domain}/replicas` (copies of the web process) and `GET` and
  `PUT /api/apps/{domain}/hardening` (the systemd sandbox of the unit): each `PUT` needs sudo
  mode and answers `202` with a job, because it restarts the application behind the health
  gate; `GET`, `PUT` and `DELETE /api/apps/{domain}/mounts` and
  `GET .../mounts/content` (files kept for the application, which needs `secrets.reveal`);
  `GET /api/apps/{domain}/pending` (changes not applied yet, never the values of secrets).
- `GET` and `PUT /api/apps/{domain}/tuning`: the limits beyond the hard ones (a soft memory limit,
  swap, CPU and disk weights, pinned CPUs, ulimits), the capabilities the process keeps and the
  devices it may open ([runtime.md](runtime.md#tuning-the-unit)). `PUT` carries the whole tuning,
  needs sudo mode and answers `202` with a job, because it restarts the application behind the
  health gate.
- `GET /api/apps/{domain}/compose/variables`: the variables a Compose stack's file asks for and
  whether the stack has each (`set`, `default`, `unset` or `missing`), never a value
  ([compose.md](compose.md#variables-the-compose-file-asks-for)). A deployment or an update of a
  stack refuses before building when the file requires a value nothing gives.
- `GET`, `PUT` and `PATCH /api/apps/{domain}/env` carry `comments` (the note kept above a variable
  in the `.env`; `PUT` and `PATCH` take them over the existing ones, an empty text takes one away),
  and a variable's value may have several lines when it holds no single quote and no control
  character but the line feed ([variables.md](variables.md#values-of-several-lines-literals-and-comments)).
- `GET /api/apps/{domain}/replication`: whether an application could run on more than one server, as the server
  it is on can tell, with what blocks it and what only warns
  ([runtime.md](runtime.md#could-it-run-on-several-servers)).
- `GET /api/apps/{domain}/disk`, `PUT /api/apps/{domain}/disk` and `POST /api/apps/{domain}/disk/measure`:
  what an application takes of the disk by place, the limit its deploys are held to, and whether its
  filesystem could hold a kernel quota; measuring is a job of type `disk`
  ([runtime.md](runtime.md#disk-what-an-application-takes-and-a-limit)).
- `PUT /api/apps/{domain}/disk/kernel` (sudo mode, `apps.manage`): gives the application's limit to the
  kernel as a project quota on XFS or ext4 mounted with `prjquota`, or takes it off; a job of type `disk`.
  `GET /api/apps/{domain}/disk` answers `kernel` (`applied`, `project`, `mount`, `hard_mb`, `used_bytes`),
  read from the kernel when the quota is applied.
- `GET /api/apps/native-sites`, `POST /api/apps/adopt-site` and `GET /api/apps/{domain}/adoption`:
  list the sites on the server that Noust did not deploy, register one as it is (sudo mode), and say what
  an adopted application is ([adopting.md](adopting.md)). An adopted application has the type `adopted`;
  an update, a rollback, a rebuild, an environment change or a deployer-backed operation on it answers
  400 with the reason, and deleting it removes nothing it is made of.
- `GET /api/cron/{name}/ledger`: which moments a scheduled task was due and whether each ran on
  time, late or not at all ([runtime.md](runtime.md#scheduled-tasks-what-ran-and-what-did-not)).
  The timeline's `jobs` source carries the ones that did not as `cron_missed` events.
- The files of an application, as its own account (all need `apps.terminal`; reading a file and
  every change need sudo mode):
  `GET` and `DELETE /api/apps/{domain}/files`, `GET` and `PUT .../files/content`,
  `GET .../files/download`, `PUT .../files/upload`, `POST .../files/directory` and
  `POST .../files/move`.
- `GET` and `PUT /api/config/delivery`: `max_minutes`, the longest a build may take (60 by default; 0
  is no limit), beside `max_concurrent_builds` and `queue_limit`. A build past it fails with the time
  limit as the reason; its job and deployment are `failed`, not `cancelled`.
- `GET /api/apps/{domain}/health` reads the health check with the defaults marked, and
  `PATCH /api/apps/{domain}/health` (and the response) gain `kind`, `command`, `service`,
  `method`, `scheme`, `host`, `port`, `interval`, `retries`, `start_period` and
  `effective_summary`.
- `GET /api/deployments` and `GET /api/deployments/{id}`: `rollback_method` (`instant`,
  `rebuild` or `snapshot`) says how going back to the deployment is done.
  `GET /api/deployments/{id}/log` takes `level`, `search`, `timestamps` and `sanitize`.
- `POST /api/cron` and the jobs it lists: `timeout` (seconds, 1 to 86400) and `service` (the
  service of the application's Compose stack the command runs in).
- Shared variables by scope ([variables.md](variables.md)): `GET`, `POST` and per-name `PUT`, `DELETE` and
  `usage` under `/api/teams/{team}/variables`, `/api/teams/{team}/projects/{project}/variables`,
  `.../environments/{environment}/variables` and `/api/variables/server`. A variable has `value`,
  `secret` and `audience` (`both`, `build` or `runtime`); a value may hold `{{team.NAME}}`,
  `{{project.NAME}}`, `{{environment.NAME}}`, `{{server.NAME}}`, `{{app.URL}}` or
  `{{secret:PROVIDER/PATH}}`.
- Secret managers: `GET /api/secret-providers`, `GET /api/secret-providers/kinds`,
  `PUT` and `DELETE /api/secret-providers/{name}` and `POST .../{name}/test`. A token is written,
  never read.
- `GET /api/apps/{domain}/env` answers `audience`, `references` and `predefined` besides
  `variables`; `PUT` takes `audience`; `POST /api/apps/{domain}/env/resolve` resolves the
  references again without a deploy.
- Previews: `POST /api/apps/{domain}/previews` (a preview by hand from a `pull_request`, a
  `branch` or a `tag`), `GET .../previews/pull-requests`, `GET .../previews/{number}` and
  `.../logs`, `POST .../{number}/redeploy`, `/stop` and `/start`, and the variables defined for
  previews under `.../previews/variables`. The settings take and answer `inherit_env`, `allow_env`
  and `data_mode`; `GET .../previews` answers `has_database`, and a preview `kind`, `ref` and
  `databases`. A Docker Compose application has previews.
- `GET /api/apps/{domain}/previews/dns`: whether the names of an application's previews reach this
  server, and the record to add when they do not.
- Previews: the settings take and answer `domain_template`, `noindex` and `fork_policy`, and
  `data_mode` may be `clone`; a preview may have the status `awaiting` (a fork's commit that waits
  for an operator), and `POST .../previews/{number}/approve` and `.../reject` decide it.
- Environments: `GET /api/apps/{domain}/promotion` and `POST .../promote` put a release on the same
  application in another environment of its project, without building it again;
  `POST /api/apps/{domain}/clone` makes another application with this one's settings.
- Tags on applications: `GET` and `PUT /api/apps/{domain}/tags`, `GET /api/tags`,
  `POST /api/tags/{tag}/deploy`, and a `tags` field and a `tag` filter on the applications list.
- Holding, freezing and scheduling deploys ([delivery.md](delivery.md)):
  `GET` and `PUT /api/apps/{domain}/rollout` (the deploy history kept, the stop policy, whether a
  rollback pauses), `POST .../rollout/pause` and `.../rollout/resume`; `GET` and `POST
  /api/deploy-freezes` and `DELETE /api/deploy-freezes/{id}`; `GET`, `PUT` and `DELETE
  /api/apps/{domain}/update-schedule`; `POST .../releases/stage` (build without serving) and
  `POST .../releases/{id}/promote` (make it serve), both jobs. A release lists `waiting`.
  A deploy during a freeze, or by a pipeline during a pause, answers `409` with the code
  `deploys_frozen` or `deploys_paused`; `UpdateRequest` and the deploy options take `frozen_ok`.
- `POST /api/jobs/update-many` takes `tags`: every application that carries any of them, narrowed
  by `team`, `project` or `environment` when those are given too. `POST /api/tags/{tag}/deploy`
  is now this same call with one tag, so it also skips what the caller may not deploy where it
  lives (it queued it before).
- `POST /api/manifest/apply` (sudo mode, `apps.manage`): applies a manifest as a job made of the
  caller's own API calls, refused with `409 plan_changed` when the `expect` digest of the preview
  is not the plan's now, and with `409 apply_running` while another is being applied. The preview
  (`POST /api/manifest/plan`) answers the plan's `digest`. The job's type is `manifest`; it runs
  beside the deploy queue instead of in it.
- `GET /api/map` (`apps.read`) reads how the server fits together: the names that reach each
  application, the applications with their state, the databases, the scheduled work and the data they
  keep. It is computed on every call and carries no coordinates.
- `GET /api/environments` and `GET /api/projects` list every environment and project the principal
  sees, whatever the team.
- `GET /api/domains/temporary` (`apps.read`) works out the temporary name of this server, or of an
  application with `prefix`, `source` or `image` (`shop.203-0-113-10.sslip.io`), which resolves to the
  server's public address so that a certificate can be ordered. On a server with no public address it
  answers `200` with `available: false`, a `reason` and a `hint`; an available answer is as it was.

#### Recipes

- The catalogue ([recipes.md](recipes.md)): `GET /api/recipes` takes `q`, `category`, `kind`, `origin` and
  `tag`, and answers `total` and `problems`; `GET /api/recipes/{name}` answers the recipe in full (its
  version, images, variables, `public_ports`, `database_choices`, `build`, `license`, `changelog`).
  `GET /api/recipes/categories`, `GET /api/recipes/{name}/logo` and
  `GET /api/recipes/{name}/requirements` (what the recipe needs from this server and whether it has it,
  changing nothing) read it; `POST /api/recipes/{name}/install` (`apps.manage`) queues the install, and
  a required variable nobody gave is a `400` naming every missing one before any job exists.
- Installed recipes: `GET /api/recipes/installed`, `GET /api/recipes/installed/{domain}` and
  `POST /api/recipes/installed/{domain}/update` (a job that goes through the one update, with its backup,
  health gate and way back).
- The server's own recipes and signed packages (`server.manage`; what changes needs sudo mode): `POST /api/recipes/private`
  and `.../check`, `DELETE /api/recipes/private/{name}`, `GET /api/recipes/catalog`,
  `POST /api/recipes/catalog/fetch` and `DELETE /api/recipes/catalog`.

#### Databases

- `/api/databases/instances`: the engines Noust runs itself, in containers, beside the host's
  (another version of an engine, or one the host does not provide): list, `catalog`, `plan`, make
  (a job, sudo mode), describe, `start` (a job), `stop`, `upgrade` (a job, sudo mode),
  `remove-plan` and remove (`confirm`, a job, sudo mode). An instance is addressed everywhere an
  `{engine}` is taken by its key (`postgresql@pg16`).
- `GET /api/databases/engines`: `managed`, `pinned_version` and `memory_limit_mb` on an engine that
  is an instance Noust runs.
- `GET /api/databases/provisioning/choices`: each flavour lists its `instances` and the
  `instance_versions` one could be made in; a version an instance runs has `state` `instance` and
  the `instance` that runs it. `GET .../provisioning/plan` takes `instance`, and answers with it.
- `POST /api/apps/{domain}/databases` and `POST /api/apps` (`database`): `instance`, the name of
  an instance to make the database on. A `version` the host does not run is answered by the
  instance that runs it, when exactly one does.
- Point-in-time recovery of the host's PostgreSQL ([databases.md](databases-move.md#recovering-postgresql-to-an-instant)):
  `GET /api/databases/pitr` (the window that can be recovered, the base backups, the archiver, the
  timer, warnings), `POST .../pitr/enable/plan` and `.../pitr/restore/plan` (read-only), and, as jobs
  with sudo mode, `POST .../pitr/enable`, `.../disable`, `.../base`, `.../sync`, `.../fetch` and
  `.../restore`. A change that restarts the engine or replaces the cluster is refused without
  `confirm`. The reads need `databases.read`, the jobs `databases.manage`.
- Importing ([databases.md](databases.md)): `POST /api/databases/imports/inspect` says what a dump is and
  whether an engine can load it; `POST /api/databases/imports` loads it, `POST /api/databases/imports/cluster`
  (and `.../cluster/plan`) loads a dump of every database, with their accounts when asked; the dump comes
  up in chunks that resume (`POST|GET|PUT|DELETE /api/databases/imports/uploads...`). They need
  `databases.manage`, and loading needs sudo mode. A plain dump is loaded as the database's owner, never
  as the superuser, unless the request asks.
- `POST /api/databases/moves` (and `.../plan`) moves a database to another engine, with the way back;
  `POST /api/fleet/databases/transfer` (`fleet.manage`) moves one to another server of the fleet, and
  `GET /api/databases/backups/{name}/data` reads a range of a dump so that a central can carry it
  (sudo mode; the read is audited where it begins).
- Reachable from the network: `GET /api/databases/public`, `GET /api/databases/public/{engine}/{database}`,
  `POST .../public` (and `.../public/plan`; without `confirm` the answer is a `400 confirmation_required`
  carrying every warning), `.../reveal` (audited as a password shown) and `DELETE`.
- Replicas and the TLS of the host's engines: `GET /api/databases/replicas[/{engine}]`,
  `POST .../replicas/{engine}` (and `/plan`) prepares a primary and answers the join code once,
  `POST .../replicas/join` (and `/plan`) makes this server a replica, `.../promote`, `.../{name}/token`
  and `DELETE .../replicas/{engine}/{name}`; they need `databases.manage` and sudo mode, and the plans
  change nothing.
- Extensions and tags: `GET`, `POST /api/databases/databases/{engine}/{name}/extensions` and `DELETE
  .../extensions/{extension}`; `GET`, `PUT .../tags` on a database and on a service
  (`/api/services/{name}/tags`; `GET /api/services` takes a `tag` filter and a service answers `tags`). `GET /api/databases/databases`, `POST` and the database itself carry
  `team`, `project`, `environment` and `tags`, and the list takes the same filters. A link to a database
  takes `tls` and the detected links answer `tls_mode`.
- `POST /api/apps/{domain}/databases` (and the `database` of `POST /api/apps`) takes `install`, which installs
  the engine in the version asked for when the host lacks it, and `GET /api/databases/engines/catalog`
  answers `package_manager`, the one of this host.

#### Backups and recovery

- Data and volumes ([disaster-recovery.md](disaster-recovery.md#application-data)): `/api/volume-backups` lists, takes
  (`POST`), reads, verifies (`POST .../{backup_id}/verify`), pushes to a destination (`.../push`), restores
  (`.../restore`, sudo mode; the application is stopped, a safety copy taken, and the data put back if
  the health gate fails) and deletes data backups; `.../policies` and `.../policies/{domain}` hold an
  application's policy and `POST .../policies/{domain}/run` runs it; `.../targets/{domain}` lists the data
  an application declares, `.../remote/{domain}` what a destination holds, and `POST .../restore-remote`
  restores from there.
- Noust's own state ([disaster-recovery.md](disaster-recovery.md#nousts-own-state)): `/api/self-backup` lists the bundles and the schedule, `POST /api/self-backup`
  and `.../run` take one, `PUT` and `DELETE .../schedule` set the schedule, and `POST
  .../{name}/verify` and `.../{name}/push` prove a bundle and send it to a destination, `DELETE
  .../{name}` removes it.
- Encryption: `GET /api/backups/encryption` (is it on, with which key, how many are sealed),
  `POST .../enable`, `.../disable`, `.../rotate`, `.../keys` (put a lost key back),
  `GET .../keys/{key_id}` (`secrets.reveal`), `GET` and `POST .../seal-existing` (count, then seal what was
  made in clear), and `POST /api/backup-destinations/protect`, which seals the credentials that destinations
  still keep in clear. `POST /api/backup-destinations` and `PUT .../{name}` take `verify`.
- Failures: `GET /api/backups/failures`, `GET .../failures/{failure_id}` and `.../output` keep and
  answer everything the tool said, plain.
- A whole server: `GET /api/server/restore/plan` and `POST /api/server/restore` (sudo mode) bring a server
  back application by application, `GET /api/server/migration/plan`, `POST .../migration/prepare` and
  `GET .../migration/check` prepare a move to another server and check it once it has happened.
- Schedules and policies: `POST` and `PUT /api/backup-schedules` take `max_runtime_seconds`,
  `remote_only`, `retention_gb` and `timezone`; a database's policy
  (`/api/databases/backup-policies/{engine}/{database}`) takes the same and `exclude_databases`,
  `exclude_schemas` and `exclude_tables`, and answers `exclusions`, `scope`, `remote_only` and `retention_gb`.

#### Domains, certificates and the web server

- `PUT /api/apps/{domain}/domains/{name}/enabled` (`{"enabled": false}`) switches a name off without
  deleting it, or serves it again; `enabled` in every entry of `GET|POST /api/apps/{domain}/domains`.
- `force_https` in the policy of an application (`GET|PUT /api/apps/{domain}/policy`).
- The DNS check's `cdn` is also `fastly`, `bunnycdn` or `arvancloud`.
- A site's policy ([network.md](network.md)): `GET`, `PUT` and `DELETE /api/apps/{domain}/policy`,
  `PUT` and `DELETE /api/apps/{domain}/policy/users/{username}`, and the server's
  `GET /api/policy/cloudflare-ranges` with `POST .../refresh`. A list that would refuse the caller's
  own address is a `400` on `allow_ips` until `accept_lockout` is sent.
- Domains: `port` on `GET /api/apps/{domain}/domains` and on its entries, `canonical` on the list and on
  every change, `force`, `port` and `dns` in the body of `POST /api/apps/{domain}/domains`, `dns` and
  `canonical` on every change, `PUT /api/apps/{domain}/domains/canonical` and
  `PUT /api/apps/{domain}/domains/{name}/port`. A wildcard (`*.example.com`) is a valid alias. Removing a
  name queues the certificate to be ordered again without it (`certificate_job_id`). A name another site
  already answers on is a `409` with `error: domain_overlap`. `verdict`, `cdn` and `resolver` on
  the DNS check (`here`, `cdn`, `elsewhere`, `none`, `unknown`).
- DNS: `/api/dns/providers` (list with the kinds, add and `PATCH`, `DELETE`, `.../verify`),
  `/api/dns/records`, `POST /api/dns/sweep` and `GET`, `POST /api/apps/{domain}/dns`. A record somebody
  else made at a name is a `409` with `error: record_conflict` and `hostname`, `record_id`, `current` and
  `wanted`; the same request with `replace_record` and `replace_current` replaces exactly that record.
- Certificates: `GET`, `PUT /api/certs/acme` and `POST /api/certs/acme/register` (a job),
  `GET`, `POST /api/certs/uploaded` and `DELETE /api/certs/uploaded/{name}`,
  `GET`, `PUT /api/apps/{domain}/certificate`. `source` and `challenge` on the entries of
  `GET /api/certs`, and `auto_renew` is false for an upload.
- `GET`, `POST /api/streams`, `POST /api/streams/plan` and `DELETE /api/streams/{name}`: the TCP and UDP
  ports nginx publishes. `409` when nginx cannot (`error: prerequisiteerror`, with the fix in `hint`).
- `GET`, `POST /api/tunnels`, `DELETE /api/tunnels/{name}`, `POST /api/tunnels/{name}/routes` and
  `DELETE /api/tunnels/{name}/routes/{hostname}`: Cloudflare Tunnels. A conflicting DNS record is an
  outcome of the route (`dns.outcome: conflict`), not an error.
- `/api/certs/ca`: the server's own certificate authority for names that only resolve inside a private
  network. `GET` (the authority, the certificates it signed, whether this server trusts it), `POST`
  (make it; sudo mode, `settings.manage`) and `DELETE` (`force`; sudo mode); `GET .../root?format=pem|der`
  (the public certificate), `GET .../trust` (how to trust it on each kind of device, with the
  fingerprint), `POST|DELETE .../trust-here` (this server's own store; sudo mode), `POST .../issued`
  and `POST .../issued/{name}/renew` (`apps.manage`). A second authority is `409`, and a server
  without one answers `404` (`not_found`).
- `PUT /api/apps/{domain}/certificate` takes `source: "internal"` (and `days`): the server's own
  authority signs a certificate for every name the application answers on and it is served at once.
- A site and what answers around it: `GET /api/sites/{domain}/config/versions` and `.../{version}` keep
  every version of a site's file with a diff, and `POST .../{version}/restore` puts one back (sudo mode,
  tested by the web server before it is installed); `GET /api/sites/{domain}` answers `edited_outside` and
  `pending_reload`. `GET`, `PUT`, `DELETE /api/unknown-hosts` choose what answers a name no site serves
  (sudo mode). `GET /api/private-networks`, `GET /api/policy/forward-auth-presets` (oauth2-proxy,
  authentik and Authelia) and `POST /api/waf/install` (ModSecurity and the Core Rule Set, from the
  distribution, sudo mode). `POST /api/server/security/fail2ban/web` makes fail2ban watch nginx, and
  `GET /api/server/security/fail2ban` answers `web_available` and `web_jails`.
- A site belongs to a project and an environment like an application: `POST /api/sites` takes `team`,
  `project` and `environment`, and `GET /api/sites/{domain}` answers them.
- A certificate for one name: `POST /api/apps/{domain}/domains` takes `certificate` (`shared`, the
  default, or `own`), `challenge` (`http-01` or `dns-01`) and `dns_provider`;
  `PUT /api/apps/{domain}/domains/{name}/certificate` gives a name a certificate of its own or takes it
  back, and `GET /api/certs/{domain}` answers `source`, `challenge` and `serves` (which names the
  certificate presents) ([certificates.md](certificates.md)).

#### Fleet

- `POST /api/fleet/placements/{domain}/rollout` follows the application's build server: with one
  recorded it is planned and run as the shipment (`.../ship`) and the plan's `action` says
  `placement_ship`; `build_on_each` builds on every server instead, and a git tag, a registry image
  tag or a build server that is itself a member are rolled out as before, with the reason in the
  plan's notes. Its options gain `build_on_each`. An application without a build server is
  unchanged.
- `POST /api/nodes/{node}/ssh/authorization` (`fleet.manage`): the line a bastion's operator adds,
  asked for with the bastion the operator means to set, before setting it, as `noust node ssh NAME
  --bastion ... --show` does. Setting a bastion opens the tunnel through it, which cannot work until
  the bastion lets the central in; `GET .../ssh` gave the line only once the bastion was set.
- A release built on one server and run on others (a central's build server):
  `POST /api/apps/{domain}/releases/bundle` (a job) builds without activating and leaves the bundle in
  a spool; `GET .../releases/bundles`, `GET .../releases/bundles/{bundle_id}`, `GET
  .../releases/bundles/{bundle_id}/data?offset=&length=` (raw bytes) and `DELETE
  .../releases/bundles/{bundle_id}` read and let go of it; `POST .../releases/uploads`, `GET`/`PUT
  .../releases/uploads/{upload_id}` (`offset` query), `POST .../uploads/{upload_id}/complete` and
  `DELETE` take one in, with the digest declared up front; `POST .../releases/receive` (a job, held
  by a freeze of deploys, `frozen_ok`) activates it behind the health gate. All are `apps.deploy`.
- `GET`, `PUT` and `DELETE /api/fleet/builders[/{domain}]`: the server that builds an application for
  the others (`fleet.read` and `fleet.manage`), and `POST /api/fleet/placements/{domain}/ship`
  (`fleet.manage`, planned and queued like a rollout) builds on it and runs that build on the
  placement's servers.
- An application on several servers ([CENTRAL.md](central-operate.md#an-application-on-several-servers)):
  `GET /api/fleet/placements`, `GET`, `PUT` and `DELETE /api/fleet/placements/{domain}` (the servers
  compared, and the record of where it runs), `POST .../rollout` and `POST .../copy` (fleet jobs, with
  `plan: true` to see the plan first) and `GET .../upstreams` (the servers written for a load balancer).
  A rollout takes `commit`, `tag` or `image_tag`.
- How the central connects to a server: `GET` and `PUT /api/nodes/{node}/ssh` (the wait for the
  connection and a bastion; `PUT` needs sudo mode and is tried before it is kept) and the node's
  inventory, `GET` and `POST /api/nodes/{node}/inventory`, to move a server to another central.
- `POST` and `DELETE /api/fleet/cloud/servers/{node}/link`: link a server to its machine at a
  provider, or forget it (sudo mode).
- Servers made at a cloud provider (`/api/fleet/cloud`, [CENTRAL.md](central-servers.md#creating-a-server-at-a-cloud-provider)):
  `providers`, `accounts` (add, replace the token, verify, remove), an account's `catalog`, the cloud-init
  library (`scripts`, `scripts/preview`) and `servers` (list, create as a job, describe, delete, `power-on`).
  Tokens are in a request body once and in no response.
- Servers behind NAT (`/api/fleet/link`, [CENTRAL.md](central-servers.md#servers-behind-nat-or-a-cgnat)): the status,
  `invites` (create, cancel) and `accept`. `GET /api/nodes` and `GET /api/nodes/{node}` answer `link` for a
  server that dials in, and its `tunnel` carries `transport: "link"`.
- `PUT /api/nodes/{node}/monitoring` (pause or resume a server's monitoring), and `monitoring` on a node: how
  long it has been silent and whether it is paused.
- `POST /api/fleet/actions`: `noust_update` takes the option `target_version`, and `index_refresh`
  ("Refresh package lists") is an action. A plan's server step says "Noust X -> Y", and a skipped server's
  reason may be `on_the_way` or `index_behind`.
- `GET /api/fleet/metrics`: on a central, one metric of every server over the same window, from each server's own
  history (`fleet.read`).
- Guided enrollment: `POST /api/fleet/enroll/host-key` asks an address for its ed25519 host key, to be
  confirmed before anything is sent, and `POST /api/fleet/enroll` (`fleet.manage`, sudo mode) installs
  Noust if needed, authorizes this central and joins the server. The credential is used once and kept
  nowhere. A node answers `labels`, `link`, `monitoring` and `team`.

#### Access, teams and signing in

- Single sign-on through an OpenID Connect provider ([sso.md](sso.md)): `GET /api/auth/oidc/providers`,
  `GET /api/auth/oidc/start`, `GET /api/auth/oidc/callback` and `POST /api/auth/oidc/complete` (public,
  counted by the sign-in lockout), and the security officer's `/api/auth/oidc/config`,
  `/api/auth/oidc/config/{provider}` (`PUT`, `DELETE`), `/api/auth/oidc/config/{provider}/test` and
  `/api/auth/oidc/identities`. `POST /api/auth/login/second-factor` also finishes the step a provider's
  answer opens, and `auth_method` of a session may now be `oidc`.
- Single sign-on through a SAML 2.0 provider ([sso.md](sso.md#saml-20)): `GET /api/auth/saml/start`,
  `POST /api/auth/saml/acs` (a form, `SAMLResponse` and `RelayState`) and
  `GET /api/auth/saml/metadata/{provider}` (public; the first two are counted by the sign-in lockout),
  and the security officer's `/api/auth/saml/config`, `/api/auth/saml/config/{provider}` (`PUT`,
  `DELETE`) and `/api/auth/saml/config/{provider}/test`. `GET /api/auth/oidc/providers` lists them with
  `protocol: "saml"`, a button that starts at `/api/auth/saml/start`; the ticket is collected at
  `POST /api/auth/oidc/complete` like any other, and `auth_method` of a session may be `saml`.
- Sign-in against a directory ([sso.md](sso.md#directories-ldap-active-directory)):
  `POST /api/auth/ldap/login` (public, counted by the sign-in lockout) and the security officer's
  `/api/auth/ldap/directories`, `/api/auth/ldap/directories/{name}` (`PUT`, `DELETE`) and
  `/api/auth/ldap/directories/{name}/test`. `GET /api/auth/oidc/providers` lists them with
  `protocol: "ldap"` and gains the `protocol` field on every entry.
- SCIM 2.0 provisioning ([sso.md](sso.md#provisioning-scim)): `/api/scim/v2` (`ServiceProviderConfig`,
  `ResourceTypes`, `Schemas`, `Users`, `Groups`), authenticated by the bearer token of a source, and the
  security officer's `/api/auth/scim/sources`, `/api/auth/scim/sources/{name}` (`PUT`, `DELETE`) and
  `/api/auth/scim/sources/{name}/users`.
- `POST /api/auth/oidc/identities` links a person at a SAML provider or a directory as well, by the
  name of the source. Group mappings take `bind`, `project` and `environment` (a role held at a project
  or an environment) beside `role`, `team` and `team_role`.
- `PATCH /api/auth/tokens/{token_id}` changes where a token is accepted from (`allowed_cidrs`); adding
  addresses or lifting the limit needs sudo mode. A token gets `403 api_disabled` while
  `web.api_enabled` is `false`.
- Teams, projects and environments ([teams.md](teams.md)): `/api/teams` (list, create), `/api/teams/{team}`
  (read, rename, delete), `.../members`, `.../access` (a role given on the team, a project or an
  environment), `.../projects` and `.../projects/{project}/environments` (create, rename, delete),
  `.../environments/{environment}/variables[/{name}]` with `.../usage`, and `.../notifications/channels`
  (a team's own channels, with `POST .../{name}/test`). `GET /api/teams/mine`, `PUT /api/teams/active` and
  `GET /api/teams/roles` say which teams the caller belongs to, choose the one it works in and describe
  what a team role may do. A resource outside the caller's teams is a `404`, never a `403`.
- Roles of your own: `GET`, `POST /api/access/roles`, `GET`, `PATCH`, `DELETE /api/access/roles/{role}` and
  `GET`, `POST /api/access/bindings`, `DELETE .../{binding_id}` (a role at any scope, the whole server
  included). `POST /api/auth/tokens` takes `team`, `project` and `environment` and answers `bound`.
- Accounts: an account answers and takes `email`; `POST /api/auth/invitations` takes `email`, `team` and
  `team_role`, mails the link when the server has a mail channel (`emailed`, `email_error`), and
  `POST /api/auth/password-reset/request` and `.../confirm` (public) choose a new password with a mailed
  link and a code of the second factor. `GET`, `PUT /api/auth/oidc/local-login` say and change whether
  passwords and passkeys still sign accounts in (sudo mode; refused while no administrator could sign in).
- Compliance ([COMPLIANCE.md](COMPLIANCE.md)): `GET /api/compliance` (the frameworks on, the controls they
  force), `POST /api/compliance/plan` (what a change would do, writing nothing), `PUT /api/compliance`
  (turning a framework off or loosening a control needs sudo mode, and a change with warnings is made only
  once `acknowledge` is true) and `GET /api/compliance/check` (framework by framework, with the clause of
  each finding).
- A terminal ([terminal.md](terminal.md)): `GET /api/terminal/status`, `POST /api/server/terminal` (a
  ticket for a root shell, `server.terminal`, sudo mode, off until an administrator turns it on),
  `GET /api/terminal/sessions`, `DELETE .../sessions/{session_id}`, and the recordings kept in the audit
  (`GET /api/terminal/recordings[/{recording_id}]`, `audit.read`).
- MCP ([mcp.md](mcp.md)): `POST /api/mcp` answers one MCP message or a batch under the caller's own
  permissions, `GET /api/mcp/status` says whether it is on, where to connect and what it offers, and
  `PUT /api/mcp/settings` (`security.manage`, sudo mode) turns it on or off and chooses the groups of
  tools. `GET` and `DELETE /api/mcp` answer that the server keeps no stream or session between calls.
- The console on a name of its own ([console.md](console.md)): `GET /api/console/exposure`, `POST
  /api/console/exposure/preview`, `POST /api/console/exposure` (a job; the checks run first and a refusal is
  the response) and `DELETE /api/console/exposure` (`server.host_access`, sudo mode).

#### Logs, metrics and notifications

- `latency_p50_ms`, `latency_p95_ms` and `visitors` in the totals and the points of
  `GET /api/apps/{domain}/traffic`; the alert metric `app_latency_p95` (unit `ms`).
- The event kinds `security_release`, `container_restart_loop` and `recipe_outdated`, and the
  `webhook_headers` setting of the generic webhook channel.
- The log-shipping kind `newrelic` (and `region`).
- Log shipping: `GET /api/log-drains`, `PUT` and `DELETE /api/log-drains/{name}` and
  `POST /api/log-drains/{name}/test` (`settings.read`, `settings.manage`). A token is only
  written: the destination reports `has_secret`, never the secret.
- Notification channels by name ([notifications.md](notifications.md)): `GET /api/notifications/channels`,
  `PUT` and `DELETE /api/notifications/channels/{name}` (sudo mode) with a channel's own settings,
  events, route and quiet hours, `GET /api/notifications/events`, `GET /api/notifications/deliveries`,
  `POST /api/notifications/deliveries/sweep` and `POST /api/notifications/deliveries/{id}/retry`.
  `POST /api/config/notifications/{channel}/test` takes the name of any channel, and the channel
  types `pushover`, `ntfy`, `gotify` and `teams` exist besides the five of 3.3; `mattermost`, `matrix`,
  `lark` and `pagerduty` are further types.
- `GET` and `PUT /api/config/email-api`: the provider the monitor's mail goes through instead of SMTP
  (`resend`, `postmark`, `brevo` or `ses`). Credentials are write-only: the answer says whether one is
  stored. `PUT` needs sudo mode.
- Alert rules: `GET /api/alerts/rules`, `PUT` and `DELETE /api/alerts/rules/{name}`, and
  `POST /api/alerts/rules/{name}/enable` and `/disable`. `POST` and `DELETE
  /api/alerts/rules/{name}/acknowledge` take a firing alert (`apps.operate`) or hand it back, and a
  state carries `acknowledged_at` and `acknowledged_by`.
- `GET /api/apps/{domain}/site-logs`: the end of a site's access or error log, masked.
- `GET /api/logs/search` and, on a central, `GET /api/fleet/logs`: one search over the logs of the applications the
  caller sees (`apps.read`, `fleet.read`). `GET`, `PUT`, `DELETE /api/logs/retention`: how long the journal keeps them
  (`server.read`, `server.manage`; sudo mode to change). See [logs.md](logs.md).
- A notification channel (`GET /api/notifications/channels`, `PUT .../{name}`) carries `flood` (at most `max`
  messages in `minutes` minutes, the rest arriving as one) and `summary` (what is below a severity waits for
  a message once a day); a delivery carries `held_for` (`quiet`, `flood` or `summary`).
- `GET /api/probes`, `PUT`, `DELETE /api/probes/{name}`, `POST /api/probes/{name}/check` and
  `GET /api/probes/{name}/history`: addresses the monitor asks from outside the application. The status page
  (`GET`, `PUT /api/probes/status-page`, `POST /api/probes/status-page/write`) and its publication on a name
  (`POST /api/probes/status-page/publish`, `DELETE /api/probes/status-page/site`, jobs). See
  [probes.md](probes.md).
- `GET /api/apps/{domain}/traffic`: an application's requests by the hour (by the day beyond two
  days), how they ended, bytes served, and its top pages, networks, status codes and referrers
  (`apps.read`). `GET /api/apps/{domain}/metrics` now names the `requests` and `errors_5xx` series of
  any application whose site has an access log, not only a static site's or a PHP application's.
- `GET /api/metrics/prometheus`: the newest value of every metric in the Prometheus text
  exposition format, or OpenMetrics when `Accept` asks for it (server `server.read`).
- `GET /api/apps/{domain}/metrics` answers `containers` for a Compose stack: each container and the
  metric names of its own CPU, memory, disk and network series.
- `GET /api/apps/{domain}/metrics`: `series` may also name `disk_read`, `disk_write`, `net_rx` and
  `net_tx`, the series of an application's disk and network traffic; `GET /api/metrics/query` serves
  them like the others.
- The notification events `cron_missed`, `cleanup_success`, `cleanup_failed`, `probe_failed` and
  `probe_recovered` (`GET /api/notifications/events` lists them).
- The notification events `alert_firing`, `alert_resolved`, `backup_missing`, `cron_failed`,
  `cron_success`, `os_patches` and `token_expiring`, and the configuration keys `monitor.disk_*`,
  `monitor.cert_warning_days`, `monitor.backup_*`, `monitor.os_patches_check_hours` and
  `monitor.token_warning_days`.
- `GET /api/server/logs/search` and `GET /api/server/logs/context` (`secrets.reveal`) answer a query over the
  journal with fields, `AND`, `OR`, `-`, quotes and groups, and show what was logged around one entry
  ([logs.md](logs.md)).
- `GET /api/apps/{domain}/logs` takes `service` and answers `service` and `services` (one service of a
  Compose stack at a time); `GET /api/deployments/{id}/log` takes `level`, `search`, `timestamps` and
  `sanitize`.

#### The server, updates and support

- `GET`/`PUT /api/server/storage/schedule`, `POST /api/server/storage/schedule/run` and
  `GET /api/server/storage/history`: the policy that cleans a server's disk by itself, and the history of
  every cleanup.
- `GET /api/system/version`: `security_update`, `security_version` and `advisory_url`. A release newer
  than the installed one that fixes a vulnerability is told apart from an ordinary update.
- `GET /api/system/health`: a `Security posture` check among `checks` (backups that leave unencrypted, a
  central's keys not sealed, a security release that is out), each also a line of `warnings`.
- `GET /api/system/update/auto` and `PUT /api/system/update/auto` (`server.manage`, sudo mode) say and change
  when, how and whether Noust installs its own new releases by itself: a window on the server's clock, the
  days it opens on and the channel (a new major version is never installed by itself).
- `GET /api/system/changelog` lists what changed in each release the installation ships with (offline),
  `GET /api/system/release-notes` reads what updating to a version will change before updating,
  `GET /api/system/doctor` runs the checks of `noust setup doctor`, and `GET /api/system/support-report`
  builds the report of `noust support report` (its journal excerpt only for a credential that may reveal
  secrets). All are `server.read`.

### Changed, without breaking a client

- `GET /events` and `/api/nodes/{node}/events` answer `429` (`"error": "rate_limited"`) to a credential
  that already holds sixteen event streams, and a stream ends after twelve hours (the browser's
  `EventSource` reconnects by itself).
- The anonymous rate limit, the sign-in lockout and the webhook budget count an IPv6 client by its /64.
- Every response carries `X-Permitted-Cross-Domain-Policies: none`, and a longer `Permissions-Policy`.
- The text of `GET /api/apps/{domain}/logs`, `GET /api/services/{name}/logs` and the log stream has
  credentials of a recognisable shape (private keys, tokens, `password=` assignments, URLs with a
  password) replaced by `***`.
- `GET /api/auth/session` and the login answers say `second_factor` and `mfa_required` per the control
  described under Breaking changes; the sign-in answers do not otherwise change.
- A new application gets the defaults of 4.0 (zero-downtime deploys once its first deployment answered, a
  unit in systemd's sandbox, a stack given no port of its own unless one is asked for); one that exists
  keeps its way until its operator changes it.
- `GET /api/services` filters on `noust_only`; the name it had before 3.0 stays as a parameter marked
  `deprecated` in the schema, read when `noust_only` is absent (until 5.0).

### Deprecated

Nothing is announced with a `Sunset` date. The old names listed under Breaking changes are accepted until
5.0 and never written; the one parameter of that kind that the schema marks `deprecated` is the old
spelling of `noust_only`.

### Removed

Nothing.

## 3.3.1 and earlier

The API had no version and no stated promise; `/api` was the only address. Version 1 starts from
what 3.3.1 served.
