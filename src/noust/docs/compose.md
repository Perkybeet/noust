# Docker Compose

How Noust deploys, updates and looks after a Docker Compose stack, and the 3.2 features that
a stack gets first: deploy hooks and migrations, going back past a migration, updates without a
cut, adopting a stack that already runs, copies of its databases, deploying by tag and workers
that publish no port. Hooks, the rollback check, the site you wrote yourself and deploying by
tag also apply to other application types where this guide says so.

The rest of this guide is on pages of its own:

- [noust.yaml, hooks and migrations in a stack](compose-hooks.md)
- [Zero-downtime updates (the relay)](compose-relay.md)
- [Adopting a running stack](compose-adopt.md)
- [Stack database backups and restore](compose-backups.md)

## What Noust does with a Compose stack

A stack is deployed in place: the directory holds the checkout, the `.env`, and whatever the
containers write next to the code. It runs under one systemd unit, `<app>.service`, which runs
`docker compose up -d` and `down` (after the check of [what starts a stack](#what-starts-a-stack-is-what-was-judged)), and an update rebuilds the images, recreates the
containers, judges the result with the same health gate as any other application and puts back
the images that served when it does not pass. That part is unchanged since 2.1 and is
described in [releases.md](releases-compose.md#docker-compose-and-monorepo-applications). A stack that
publishes no port is a worker: no site, no certificate, judged by its containers.

What 3.2 adds, each described below:

- [`noust.yaml`](compose-hooks.md#noustyaml): a file in the repository that hangs commands on a deployment
  (`pre_deploy`, `post_deploy`) and declares the stack's databases. [Operator
  hooks](compose-hooks.md#operator-hooks) replace it from the server.
- [A migration that fails stops the update](compose-hooks.md#noustyaml), and a deployment records whether it
  changed the database schema, so [going back past it asks first](compose-hooks.md#rolling-back-past-a-migration).
- [Updates without a cut](compose-relay.md#zero-downtime-updates-the-relay): each web service is recreated
  while a twin of it serves.
- [A site you wrote yourself](#your-own-site) is never rewritten or deleted.
- [Adopting a stack that already runs](compose-adopt.md#adopting-a-running-stack), without touching it.
- [A copy of the stack's databases before every update](compose-backups.md#stack-database-backups-and-restore),
  and a restore that puts them back.
- [Deploying a tag or a release](#deploying-by-tag) instead of a branch.
- [Workers without a web port](#workers-without-a-web-port) are judged by their containers.
- [Which service gets `/`](#which-service-gets-the-root-route), and more
  [options for `noust.nginx.yaml`](#routing-with-noustnginxyaml).
- [Smaller fixes](#other-things-that-changed-for-compose): ports, volume names, placeholders.

Nothing changes for an existing stack until its operator asks, except that an update now copies
the stack's databases first (and stops if it cannot) and the fixes under [Other things that
changed](#other-things-that-changed-for-compose).

## File, profiles and extra arguments

A stack is created with a compose file and profiles (`noust create --compose-file
--compose-profile`) and keeps them in its unit. They, and a few arguments of `docker compose build`
and `up`, can be changed afterwards:

```bash
noust app compose show shop.example.com
noust app compose set shop.example.com --file deploy/compose.prod.yml --profile web --profile jobs
noust app compose set shop.example.com --build-args '--pull --build-arg VERSION=1.2' --up-args '--wait'
noust app compose set shop.example.com --service web --service worker   # build and start only these
noust app compose reset shop.example.com
```

The same is `GET|PUT|DELETE /api/apps/{domain}/compose` (changing them needs sudo mode). A new
file must be in the checkout (it is refused otherwise, with nothing changed) and, with new
profiles, is written to the unit too, so a start at boot brings up the same stack. The arguments
are a **closed list**, never a shell line: for `build`, `--pull`, `--no-cache`, `--quiet`,
`--with-dependencies`, `--build-arg KEY=VALUE`, `--progress auto|plain|tty|quiet`; for `up`,
`--wait`, `--wait-timeout N`, `--timeout N`, `--force-recreate`, `--no-deps`,
`--renew-anon-volumes`, `--always-recreate-deps`, `--scale SERVICE=N` (at most 50) and `--pull
always|missing|never`. `--build` and `--no-build` are not on it: Noust decides when to build.
An update used to ignore the profiles in the unit, so a service under a profile was left out of
every rebuild; it reads them now.

## Editing the document of a stack deployed from one

A stack created from a document (pasted into the console's **Docker Compose** form, converted from a
Coolify template, or given as `compose_document` to `POST /api/apps`) has no repository: the
document is its source, kept beside the store and fetched again by every update. It can be read and
replaced without deleting the stack:

```bash
noust app compose document shop.example.com                    # print it
noust app compose replace shop.example.com --from new.yml --check   # judge it, write nothing
noust app compose replace shop.example.com --from new.yml           # keep it
noust app compose replace shop.example.com --from new.yml --apply   # keep it and update now
cat new.yml | noust app compose replace shop.example.com --from -
```

- **The guard is the creation's.** The same analysis that refuses a pasted document refuses a
  replacement ([what it refuses](#what-a-stack-may-ask-of-the-server)): what gives the server away, a
  `build:` or an `env_file:` that points at files a document does not have. What the stack's current
  document is refused for already is only warned about: a replacement is refused for what it adds. A variable the document **requires**
  (`${NAME:?message}`) that the stack has no value for is refused too, naming it and the
  `noust env set` that gives it. Nothing is written until it all passes, and a document identical to
  the one the stack has changes nothing.
- **Writing rebuilds nothing.** The stack runs the new document at its next update
  (`noust update`), and until then its pending changes list **Compose document** as needing a
  build, without showing the text. With `--apply` the update runs now behind the health gate, and
  when the new document does not come up the previous one is put back where the next update reads
  it and the stack runs it again, the same way a failed recipe update is undone.
- **Reading is a reveal.** A document can hold a value typed into it, so reading it asks for the
  permission that reveals secrets and is audited (`apps.compose.document`); saving needs sudo
  mode, because the document decides what runs as root's containers.
- **Not every stack has one.** A stack from a repository keeps its compose file in git (edit it
  there and update, or choose another file of the checkout with `noust app compose set --file`); an
  adopted stack runs the file it already had; a stack installed from a recipe is the recipe's,
  updated with `noust recipe update`. Each of them answers with that instead of an error, and
  `GET /api/apps/{domain}/compose/document` says `editable: false` and why.

Over the API: `GET /api/apps/{domain}/compose/document` reads it, `POST .../compose/document/check`
judges a candidate (the services, the variables, what refuses it and which required variables the
stack lacks) and `PUT .../compose/document` keeps it; the update that runs it is
`POST /api/apps/{domain}/update`.

From the Docker section of the console (and `noust docker stack compose`) the same document is edited with
a net: judged by the model Compose resolves it to, with what it would change said first, every saved text kept as
a version, and the document before put back when the stack does not come up. A stack brought to Noust where it
already ran, and is not a repository, is edited in its own file. See [docker.md](docker.md).

## Variables the compose file asks for

A compose file interpolates `${NAME}` from the project's `.env` (and from the server's
environment). `${NAME:-default}` has a default of its own, `${NAME:?message}` refuses to run
without a value, and a plain `${NAME}` that nothing sets becomes an empty string with a warning
that scrolls past in a build log. Noust reads the file (the document, so a commented `# ${OLD}` is
not a variable) and says what it asks for and which of it the stack has:

```bash
noust app compose variables shop.example.com
noust env set shop.example.com DB_PASSWORD=...     # how a value is given
```

| State | Meaning |
|---|---|
| `set` | The `.env` (or the server's environment) gives it a value. |
| `default` | Nothing gives it a value and the file has a default. |
| `unset` | Nothing gives it a value and the file has no default: Compose will use an empty string. A warning in the deploy log. |
| `missing` | The file **requires** it (`${NAME:?message}`) and nothing gives it a value. |

- **A deploy or an update refuses first.** With a `missing` variable the stack is not built and
  nothing that serves is touched; the error names each variable with the file's own message and
  the `noust env set` that gives it a value. A first deploy reads the `.env.example` first, so a
  secret it lists is generated before the check. A preview is not judged: its variables come from
  its parent's.
- **`${NAME:?}` and `${NAME:-x}` read an empty value as unset; `${NAME?}` and `${NAME-x}` do
  not**, as Compose does.
- **Values are never shown**, only whether there is one. The `.env` read is the one beside the
  compose file (the project directory) over the one at the root of the application.
- The same list is `GET /api/apps/{domain}/compose/variables`, and in the console it is under the
  table of **Environment**, where **Add** starts the add dialog from the variable's name. Giving a
  value is the environment's own `PUT /api/apps/{domain}/env`.
- The `SERVICE_*` variables Coolify generates are not a Compose feature; Noust's recipes declare
  their generated variables themselves ([recipes.md](recipes.md)).

## The Docker networks of a stack

Compose gives each stack a network of its own, so by default two stacks cannot reach each other.
That quietly stops being true when a service is attached to a network another stack uses: an
external proxy network, Docker's default bridge, the host's own network. Anything on a shared
network reaches everything else on it, and nothing on the stack's page said so.

```bash
noust app networks shop.example.com            # the networks, who is on them, what is worth knowing
noust app networks shop.example.com --json
```

It lists every network the stack's containers are on and every network its Compose project made,
with the driver, the address ranges and each container on it (the stack's own, and the others
marked). It says in one line whether the stack is isolated, meaning every network is its own and
nothing else is on it, and for each network what Docker reported that is worth a second look: it is
shared and with whom, it is Docker's default bridge or the host's network, another stack made it, a
person made it, or it is internal and cannot reach the outside.

It is **read only on purpose**. Creating, scanning and adopting the host's Docker networks is the
host's Docker administration, not what Noust is for, and one flat network that everything and the
proxy join is the shape this exists to point out, not to copy. Noust gives a stack what Compose
gives it and shows the result as Docker says it. Fixing a shared network is editing the stack's own
compose file: give it a network of its own, or `internal: true` for one that needs no way out.

API: `GET /api/apps/{domain}/networks` (`apps.read`; an application of another team is a 404, and
one that does not run in Docker answers that it has no network). Console: **Application, Settings, Compose,
Docker networks**, for a Compose stack. The listing is Docker's, read when the page is opened.

## Which service gets the root route

With several services that publish a port and no `noust.nginx.yaml`, `/` goes to the **service
in front**: the web service that depends on another web service and that no other web service
depends on (in Shop, the Next.js frontend that depends on the NestJS backend). When there is
none, to the first web service in the compose file. A port given at deploy time (`--port`) wins.

Noust no longer invents `/<service>` routes for the others: a frontend routed at `/frontend`
does not work with Next.js, and a backend left at `/` was the wrong service. The other web
services are listed in a warning with how to route them, with a `noust.nginx.yaml` (see below).

Every reader of a stack's ports is one: the short form with and without an address
(`3000:3000`, `127.0.0.1:3000:3000`, `[::1]:3000:3000`), ranges (`3000-3002:3000-3002`),
protocols (`53:53/udp`, which is not a web port), the long form with `target`, `published` and
`host_ip`, and values Compose already resolved. Before, three readers each had their own, and
the one choosing the site's port failed on `127.0.0.1:3000:3000` and fell back to 3000.

The file is read the way Docker Compose reads it, not as YAML 1.1 does: `- 2222:22` is the string it
is, where PyYAML takes it for a number in base 60 (133342) that no port could be, and `restart: no`
is `no`, not `false`. The Compose documentation tells people to quote ports whose container side is
under 60 for this reason; a document that does not is still read right (`noust.core.compose_yaml`).
A port that reads a variable (`127.0.0.1:${PORT:-80}:80`) is read at its default, and a stack that
is deployed gets `PORT=<the port its site proxies to>` in its `.env` when it publishes on `${PORT}`.

## Routing with noust.nginx.yaml

A `noust.nginx.yaml` (or the file name of before 4.0, which still works until 5.0 and which a deployment asks you to rename) at the root of the
repository gives the site routes of its own, and tunes the plain proxy site. Docker Compose
stacks and the single-process application types read it; monorepos do not. The schema is
closed and every value is checked to be exactly what its directive takes: a key nothing reads, a
bad value or a `static` path that leaves the application is reported with its field, and a file
with a problem is **not used at all** (the site proxies `/` to the root service and the log
says why), never half applied.

| Top-level key | Meaning |
|---|---|
| `routes` | The list of routes, below. |
| `max_body_size` | `client_max_body_size` for the whole server: a number with an optional `k`, `m` or `g` (`20m`). |
| `rate_limit` | A rate (`100r/s`, `10r/m`) applied to every route that proxies and has none of its own. In 3.1 it declared a zone nobody used. |
| `security_headers` | Headers added to the defaults (`X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`). |
| `custom_directives` | Lines added to the server block. |

A route is **one of** `port`, `static` or `return`:

| Route key | Meaning |
|---|---|
| `path` | The location path, starting with `/` (default `/`). Paths are unique. |
| `port` | Proxy to `127.0.0.1:<port>`, 1 to 65535 (a route without `port`, `static` or `return` means 3000). One of the application's own: see below. |
| `static` | Serve files from this directory of the application, relative to its root, no `..`: an `alias`, with no process involved. |
| `cache` | `expires` for a `static` route: `1y`, `30d`, `12h`, `max`, `off`. |
| `return` | A redirect: `{code: 301, to: /new}`; the code is 301, 302, 303, 307 or 308. |
| `name` | Name of the upstream, derived from the path when left out. |
| `websocket` | `true` adds the upgrade headers. |
| `rate_limit`, `rate_limit_burst` | This route's rate (`10r/s`) and burst (default 5). |
| `max_body_size` | `client_max_body_size` for this route only. |
| `buffering` | `false` turns `proxy_buffering` off (server-sent events, streams). |
| `timeout`, `read_timeout`, `send_timeout` | Seconds, 1 to 86400. `timeout` defaults to 60 and is the default of the other two. |
| `buffer_size`, `strip_prefix` | `proxy_buffer_size`; `strip_prefix: true` removes the route's path before proxying. |

A route goes to **a port of the application**, whoever deploys it, because the repository writes the
file: one the stack publishes on this machine's loopback, the one Noust gave the application, one of
its names' or its units', or one it answers on. The other ports of a single-process application are
opened when it starts, so on its first deployment the site is the plain proxy one until it runs, and
gets its routes right after. To send a path to something else of the server (another application, a
service of yours), say it yourself instead of in the file:

```bash
noust app policy route add shop.example.com /api --proxy-port 4000        # --strip takes the prefix off
```

A site that already went to another port keeps it, and every deployment says so with the command that
gives it.

A file where no route names a port (routes that only serve files, redirect, or carry options for
`/`) tunes the plain proxy site instead of replacing it. For example, a stack like Shop:

```yaml
max_body_size: 25m
rate_limit: 50r/s
routes:
  - path: /api/
    port: 3000
    max_body_size: 100m
    read_timeout: 300
  - path: /socket.io/
    port: 3000
    websocket: true
    buffering: false
  - path: /assets/
    static: public/assets
    cache: 1y
  - path: /portal/
    return: {code: 302, to: /portal/dashboard}
  - path: /
    port: 3001
```

## Your own site

An application's site is a file Noust writes, carrying the line "Generated by Noust". A site
without that line was written by someone else, and since 3.2 no deployer rewrites it or deletes
it, whatever the type: deploy, update, certificates, a failed deploy's undo and deleting the
application all leave it alone. 3.1 respected it for single-process applications only; a Compose
stack's was replaced on every deploy, and a certificate step deleted it.

- What Noust would need it to contain is checked, and reported as warnings with their fix:
  in the deployment's log, a `server_name` that lacks a name recorded for the application
  ("Its server_name does not include ..."), and, for [the
  relay](compose-relay.md#zero-downtime-updates-the-relay), a site that includes no servers file of Noust's
  (the update then recreates the containers with a cut and says how to see what is missing).
  `noust app zero-downtime DOMAIN` prints the exact line a site needs.
- **`noust delete`** removes everything else and says what it kept: "has a nginx site
  configuration Noust did not write; it is left in place, and its certificate with it", and, for
  a stack that was relayed, that the servers files stay while the site includes them. Remove them
  by hand when nothing should answer on the name: `noust site delete DOMAIN`.
- **A site whose file is not named after the domain** (`shop` for `shop.example.com`) is found by
  the names it serves when the application is [adopted](compose-adopt.md#adopting-a-running-stack), and its name
  is recorded (`site_name`). Every command that turns a domain into a file asks that one place,
  so `noust site`, the certificates and the console all find it.
- **Aliases and certificates.** Docker Compose and monorepo applications now accept
  `noust domain add`, as every other type does. For a site you wrote, Noust records the name
  and warns that its `server_name` does not list it: add it yourself.

See [domains.md](domains.md#operator-sites) for domains and aliases.

## Workers without a web port

A stack whose services publish no TCP port on the host is a worker (it fetches, processes and
sends, and nobody connects to it). There is one definition of that for the whole product: no
service publishes a TCP port. A port published at a random host port, or in a form that cannot
be read here (`${PORT}:3000`), still counts as published, so a stack is never wrongly called a
worker and loses its site.

A worker is judged by its containers, not by a port nothing listens on: it is well when every
container runs, or ran and exited with 0 (a migration, a seed), none keeps restarting, none is
dead, none exited with an error and none reports itself `unhealthy`. `noust list`, `noust
health`, `noust diagnose`, the console and the monitor all use that. `noust diagnose` shows the
state of its containers and the last lines of `docker compose logs`, and the monitor sends
`app_unreachable` and `app_recovered` for it when a container exits with an error or restarts
in a loop (see [MONITOR.md](MONITOR.md#what-it-watches)). A deployment of one skips the site and
the certificate.

**A stack registered with a port by 1.x.** 1.x gave every stack the default port 3000 and
wrote it a site, so a healthy worker reads as "nothing answers on its port", and its domain
answers `502`. `noust health`, `noust diagnose` and the application's page point at the fix:

```bash
noust app headless worker.example.com                  # clears the port; asks about the site
noust app headless worker.example.com --remove-site    # and removes the site Noust wrote for it
noust app headless worker.example.com --keep-site
```

Nothing is restarted. The site is removed only when you say so, Noust wrote it and the
application answers on no other name; a certificate is left as it is. It is never done on its
own. `GET /api/apps/{domain}/headless` (`apps.read`) says whether the stack is a worker with a
port recorded and whether its site can go; `POST` (`apps.manage`, sudo) does it, with
`{"remove_site": true}` to remove the site.

**A worker that starts publishing a port.** A stack adopted or deployed while it published nothing
has no port recorded. Publish one in its compose file and update it: the update records the port the
file names, so the health gate probes it and `noust list` and the console judge the stack as the web
it has become. The update does not write a site for it: an adopted stack's site is yours.

## Scheduled tasks of a stack

A cron job associated with a stack can run **in one of its services** instead of on the server:

```bash
noust cron create nightly-report "php artisan reports:send" --schedule daily \
  --app shop.example.com --service app --timeout 600
```

The command runs by `docker compose exec -T` in the container of that service, as an argument
vector like any other task: nothing is put behind `sh -c`, so a container without a shell runs a
task as well as one with. The program is the container's, not the server's, so it is not looked up
on the server. `--timeout SECONDS` (1 to 86400) is the longest the command may run; past it the
command is stopped and the run counts as failed, which the job's history shows. Over the API,
`POST /api/cron` takes `timeout` and `service`, and the console's job dialog has both fields
(the service only for a job of an application).

When the client is stopped, Docker leaves the process it started inside the container running:
the timeout ends the run Noust waits for, not necessarily the process in the container, so give a
task that can hang its own deadline as well.

## Deploying by tag

An application follows a branch, as always, or the tags that match a pattern. Following tags
fits a project that deploys on a release and is what replaces a hand-written CI gate.

```bash
noust create -d shop.example.com -s git@github.com:you/shop.git --follow-tags 'v*'
noust app follow-tags shop.example.com 'v*'    # an application already deployed
noust app follow-tags shop.example.com         # what it follows
noust app follow-tags shop.example.com --off   # the branch again
noust update shop.example.com --tag v1.4.0     # one tag, now
```

- **The pattern** is a glob over tag names (`v*`, `release-*`), case-sensitive like git's.
  Only a git source can follow tags, and not together with a pinned branch (`noust app branch
  DOMAIN --unpin` first). Setting it rebuilds nothing: the next release, or `noust update
  DOMAIN`, which deploys the newest matching tag. `noust create --follow-tags` asks the remote
  first and fails at once, before anything is built, when no tag matches.
- **Tags are ordered as versions,** never as text: `v1.10.0` is newer than `v1.9.0`, and a
  release is newer than its own `-rc.1`. A tag with no version number (`latest`, `nightly`) has
  no place in the order and is not deployed.
- **Never backwards.** A tag that is not newer than what is deployed is refused:
  `noust update --tag v1.2.0` after v1.3.0 says so and points to `noust rollback`, and a webhook
  for it is ignored and recorded.
- **The webhook** of an application that follows tags deploys what the forge announces: a
  **published release** (GitHub or Gitea `release` events with the action `published` or
  `released`, not a draft and not a pre-release) and a **tag push** (GitHub, Gitea, GitLab and Bitbucket Cloud).
  Each queues an update to exactly that tag, resolved in the repository. A push to a branch
  deploys nothing. Enable the `release` event at the forge besides the push. Ignored deliveries
  appear in `noust app webhook deliveries DOMAIN` and in the console with the reason, as
  `ignored_tag` (a draft, a pre-release, a tag the pattern does not match, not a version, already
  deployed, older than the deployed one, or already being deployed) and `ignored_branch`.

| Endpoint | Method, permission |
|---|---|
| `/api/apps/{domain}/follow-tags` | `PATCH` `apps.manage`, sudo: `{"pattern": "v*"}`, or `{"pattern": null}` to follow the branch. `GET /api/apps/{domain}` shows `follow_tags`. |

In the console: the application's Code and build shows the tags it deploys and **Follow
tags...** changes them.

## A stack running outside its unit

When someone runs `docker compose up -d` by hand while the stack's unit is stopped, the site
serves but Noust does not supervise it, and nothing done to the unit reaches it. Whether a reboot
brings it back is the containers' own `restart` policy: Docker starts `always` and
`unless-stopped` containers again when it starts, and not those with `no` or `on-failure`, so
Noust reads the policy (one `docker inspect`) and names the containers a reboot would not bring
back, or says that Docker restarts them, instead of assuming. Noust shows that as its own state,
**Running outside Noust**
(`running_unmanaged` in the API), never as stopped: `noust list`, `noust health`, the console,
the overview and the fleet summary all say it, and the monitor announces it once (a warning
under the "Service down, and back" switch), not again until it has stopped running outside.

Only stacks whose unit exists and is stopped are looked at, all of them with one `docker ps` (and
one `docker inspect` of what runs); a unit that failed stays failed.

Hand it back to its unit:

```bash
noust app reclaim converter.example.org
```

or "Hand it back to Noust" on the application's page (`POST /api/apps/{domain}/reclaim`, sudo
mode). The unit is enabled and started. Starting it runs `docker compose up -d`, which leaves
containers that already run as the compose file says exactly as they are; that is proven first
with the same `docker compose up --dry-run` adoption uses, and a start that would recreate
something is refused with Compose's output until you accept it (`--accept-recreate`,
`accept_recreate` in the API).

## What a stack may ask of the server

The compose file comes from a repository, or is pasted, or is edited, and Docker runs it as root. What
it asks of the server is judged before Docker runs it, and what is found is one of three things.

**Refused for a new stack**, unless the application has an exception recorded by who may
(`noust app sandbox compose-exception DOMAIN --reason '...'`, which is root-equivalent: sudo mode, and
never a team role nor a central whose node did not allow host access). It can be recorded before the
first deployment.

- What gives the machine to a container: `privileged`; the Docker socket, or the socket of another
  container runtime; `use_api_socket` (Compose mounts the Docker socket without a line of `volumes`);
  `devices` and `device_cgroup_rules`; the capabilities `ALL`, `SYS_ADMIN`, `SYS_PTRACE`,
  `SYS_MODULE`, `SYS_RAWIO`, `SYS_BOOT`, `DAC_READ_SEARCH`, `NET_ADMIN`, `BPF`, `PERFMON`, `SYS_TIME`
  (the clock of the machine), `AUDIT_CONTROL`, `MAC_ADMIN` and `MAC_OVERRIDE`; `pid`, `ipc`, `uts`,
  `userns_mode`, `cgroup` and `network_mode` of the host; `security_opt` that turns confinement off
  or swaps it for another (`seccomp=unconfined` and a seccomp profile of the repository, an AppArmor
  profile other than Docker's, `label=disable` and an SELinux `type`, `role` or `user`,
  `systempaths=unconfined`, `writable-cgroups`); `cgroup_parent`; a `runtime` other than Docker's own;
  `provider:` (a program the machine runs when the stack starts); a `post_start` or `pre_stop` command
  with `privileged`; `build.privileged`, `build.network: host` and any `build.entitlements`; a
  `networks` driver that is not Docker's isolated bridge (`host`, `macvlan` and `ipvlan` reach the
  machine's network cards, and a plugin is a program Noust has not heard of) and a bridge of the machine
  named in `com.docker.network.bridge.name`; a `volumes` driver other than `local`; `runtime_flags` of a
  model. A `pre_start` container is judged like a service of its own.
- A key Noust does not know. The guard knows every key of the Compose specification, each decided
  about (a limit or a name changes only what the container does inside itself; a path, a name, a
  capability or an option is judged by its value; `privileged` and `use_api_socket` give the machine by
  being on), and a key that is not in that list is refused like what gives the machine, saying "Noust
  does not know what that key gives the container", with the exception as the way out. A stack that
  already had it is only warned about, as with everything else here. A newer Compose than this check
  is the usual reason: update Noust, or record the exception once a person has read what the key does.
  Extension fields (`x-...`) are ignored by Compose and by the guard. The list is held to the
  specification by a test (`scripts/compose_spec_keys.py` writes its keys), so a key Compose gains is
  a test that fails and not a hole.
- Any path of the server outside the application: a bind mount, the file of a secret or a config, an
  `env_file`, a `label_file`, a build context, a Dockerfile, an additional context, a local build cache
  (`cache_from` and `cache_to` of `type=local`), a build secret, an SSH key, an `include` (with its own
  `env_file` and `project_directory`), an `extends` file, and a volume whose `driver_opts.device` is a
  path. Not a list of bad paths: everything that is not the application's own tree.
- What a file the document brings in says. `docker compose config` reads the `env_file` of every service
  and puts its lines in `environment`, so the model has no path left to judge; the files that an
  `include` or an `extends` bring in are therefore read as they are and judged from their own directory
  (or the `project_directory` the include names), down to eight files deep, and the model is also asked
  not to resolve them (`config --no-env-resolution`) where the Compose in use knows how. A file the
  guard cannot read (it is not there, is not a compose file, is not text, is larger than 1 MiB) is
  refused, saying why and never what it holds. A file outside the application is not read at all.
  An `env_file` or a `label_file` whose path is made of a variable (`${ENV_FILE:-.env}`) leads where the
  stack's `.env` says, which only a path that Compose keeps can show. Asked with
  `config --no-env-resolution`, Compose 5.7.1 keeps it, in the main file and in a file an `include` brought
  in, and it is judged like any other path; Compose 2.40.3 knows the flag and keeps none, and the 2.17 of
  Debian 12, the 2.19 of Synology and the oldest 2.0.0 do not know it (measured, in the harness of the
  three engines). Where Compose keeps no path the file is refused as unseen, with the exception as the way
  out. Writing the path out is the way to need neither.
- The volumes or the namespace of a container that is not the stack's (`volumes_from: container:x`,
  `network_mode: container:x`).
- What Docker or Compose would download from the network: a build context or an include that is a URL,
  a `git@` address, `github.com/...` or `oci://...`. Nothing on this server checks where it goes. Run
  against Docker Compose 2.40.3 and 5.7.1, a `git://` or `oci://` include is fetched as Compose reads the
  file, before anything of Noust's sees the stack, and the program a `provider:` names runs when the stack
  starts; an `https://` include is read as a path and fails.
- A `name:` or `COMPOSE_PROJECT_NAME` that is not the application's project, and a volume or a network
  that is `external` and nobody's (one an operator made by hand): it gives the stack something from
  outside. A fixed `name:` counts as `external` when the server already has one of that name that the
  stack did not make, because Compose uses it instead of making another. What a stack already ran with
  goes on: the names it passed with are written down, and it starts, updates and goes back with them
  after a restart, a reboot or a day stopped. A stack from before 4.4.2 is given the names its file has
  the first time it is looked at, with a warning in the log, and a new one is judged from then on.

**Refused with no exception that can allow it**: what is not the application's to take.

- Noust's own configuration, store and backups, and another application's files, reached through a door
  that has no reason to read them: an `env_file`, a build context, a build secret, an `include`.
- What belongs to another application or to Noust: its project, a volume or a network (`external`, or
  a fixed `name:` of one that exists), a `container_name`, an `image` it built (to run, to tag a build
  with, or to mount the files of). The store decides whose each is, and the tree of an application
  that was adopted where it already ran (`/opt/billing`) is as much another application's as one under
  the applications directory.
- In a pasted document, a download.

A bind mount of Noust's state or of another application's files is refused like the rest of the paths,
and an exception can allow it.

**Said, never stopped**: capabilities that do not give the machine, a port published on every address,
an image that moves.

**Compose and a build get a closed list of Noust's environment, not all of it.** Compose fills `${NAME}`
and reads `secrets: {x: {environment: NAME}}` from the environment of the process that runs it, so
`docker compose` and `docker build` are started with only what Docker and Compose read themselves: where
the programs are and who runs them (`PATH`, `HOME`, `USER`, `TMPDIR`), the language and the time zone, the
proxy and the certificates (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` and their lower-case spellings,
`SSL_CERT_FILE`, `SSL_CERT_DIR`), where the credential helpers keep what they open (`XDG_*`, `GNUPGHOME`,
`PASSWORD_STORE_DIR`), and Docker's own settings (`DOCKER_HOST`, `DOCKER_CONFIG`, `DOCKER_CONTEXT` and the
other documented `DOCKER_*` names, `COMPOSE_*`, `BUILDX_*`, `BUILDKIT_*`). Anything else of Noust's process
(a token, the sealing key, the data directory, a cloud key exported in the shell that started the service)
is an empty string in a compose file. A variable your stack needs goes in its `.env`, which Compose reads
beside the file; nothing that read the process's environment on the stack's behalf keeps working, and the
service unit of a stack never did. A private registry's logins (`~/.docker/config.json`) and a proxy go on
working.

A path is judged by what Docker will mount, not by how it is spelled. A repository can hold a link, and
the daemon follows it: `./host` that points at `/` is `/`. Every link on the way is followed, and a link
inside the application that leads out of it is refused saying where it leads; what cannot be followed (a
loop of links, a directory that cannot be read) is refused rather than guessed. An update does not make a
link that its own commits added or changed look like something the stack already had.

**What an application in production keeps.** A stack that already runs goes on updating. What it already
had is what it was accepted with: when a stack is activated having passed this check (a deployment, an
update, a redeploy, a rollback, an adoption, an edit in the Docker zone) Noust writes down in its own store
what the stack was given of the server, and Docker is asked what its containers were given of it (the
directories of the server they mount, their devices, capabilities, namespaces, confinement, cgroup, runtime
and borrowed volumes, of the containers that were made from the application's own tree). That is warned
about in the deploy log and never stops an update, a redeploy, a rollback or an edit in the Docker zone,
whether it comes from a variable (`${DATA_DIR}:/data`), from an `include` or an `extends`, or is written
as it is. Only what the update adds is refused, unless the application has an exception: a directory, a
device or a capability that the record and no container of that service has. The tree is not a record, and
is never read as one: a container that mounts it writes the compose file and the `.git` folder too, so neither
the file on disk nor the file at the commit that served says what the stack had. A stack with no record has its
containers and nothing else (the step below writes the record of every stack that runs), and one with neither
a record nor a container is a new stack. The compose file resolved with the variables of today is
not proof of what the stack had either: a variable changed to point somewhere else is a new mount, refused
saying the new line.

Mounting the application's own directory (`./:/app`) is neither refused nor warned about: it is how most
repositories run their code in a container, and what the container then writes there (the compose file, the
`.env`, the `.git` folder) changes no verdict, because what a start and an update are held to is the store's
record and not the tree. What it can write is judged again at the next start like any other change.

`privileged`, the sockets of container runtimes, Noust's own state and another application's files have been
refused without an exception since 3.1, and a stack that carries one without a record or an exception is
refused like a new stack. And a path that reaches a place through a link of the repository is carried over
only by the record, which names the finding whatever the link leads to: where a link leads today is what a
link added since would lead to, so a container's mount through one does not vouch for it alone.

An exception is the application's, not one line's: once it is recorded, an update that adds something else
of the same kind is allowed too, and the deploy log says who allowed it and why. What no exception allows
(above) stays refused.

### What starts a stack is what was judged

The unit of a stack runs `docker compose up -d` again at every start, at every restart and when the machine
boots, with the files and the variables that are there then. Whoever can write the stack's `.env` (the
console, `noust env`) or a file of its tree can change what Compose resolves between a deployment and a
start, so the check is also at the start, not only at the deployment:

- **The unit runs the gate before `up`** (`ExecStartPre`, and before the rebuild of a reload): `noust app
  compose gate`, which resolves the stack as it is now with the function that judges a deployment and
  compares it with what the stack was accepted with and the exception recorded for it. If it adds nothing,
  the stack starts. If it adds something that gives a container this server, the stack does **not** start,
  the journal says which line is new, and there are two ways out: deploy it again, which judges it
  (`noust update DOMAIN`), or record why it needs it (`noust app sandbox compose-exception`). If what Compose
  resolves to cannot be judged, the stack does not start either. `noust health` lists the start that was held
  back, with the same two ways out.
- **The line tolerates Noust being removed.** A unit outlives the package, so the line does not run a command
  that may no longer be there; it is written in the unit itself, with absolute paths, as
  `ExecStartPre=/bin/sh -c '[ ! -x /usr/bin/noust ] || exec /usr/bin/noust app compose gate DOMAIN --project
  PROJECT'` (the path is where `noust` is on that server, `/usr/local/bin/noust` after a `pip install` as
  root). Where the command exists it is the whole line (`exec`), so a gate that refuses, or one that fails,
  is a start that does not happen. Where it does not exist (after `apt remove noust`, `dnf remove`, `zypper
  remove` or `pip uninstall`) the line ends well and the stack starts as it did before 4.3: without Noust there
  is nothing to judge with, and whoever could remove it is root already. Removing the package through `apt`,
  `dnf` or `zypper` also takes the line out of the units first (`noust setup compose-gate --remove`); after a
  `pip uninstall`, which cannot run anything, the line stays and does nothing.
- **A unit you made yours has no gate.** Noust never rewrites a unit that does not carry `# Generated by
  Noust` as its first line, so it writes no gate into one: the stack is taken over (its record is written, so
  that what Noust itself starts is judged), its unit is left byte for byte as it is, and systemd starts it
  without the check. `noust health` says which stacks are like that ("this stack starts without the check of
  its start: its unit is yours"). To have the check at systemd's start too, put the line back and run `noust
  setup compose-gate --app DOMAIN`. If the check was in the unit before you took the first line out, `noust
  setup compose-gate --remove` takes it out of that unit as well: the line is Noust's, and nothing else of
  your unit is touched.
- **An addition to the unit can take the line away, and Noust says so.** The file of a unit is not all
  systemd reads: every file of `<unit>.service.d/*.conf` is applied on top, and one that assigns
  `ExecStartPre=` to nothing forgets every command the unit gave for it (the same goes for `ExecReload=`).
  Some stacks have one, written before 3.2.1 so that starting the unit did not download images. So that
  what Noust says of a stack is what systemd will do, Noust asks systemd (`systemctl show UNIT -p
  ExecStartPre -p ExecReload -p ExecStart -p DropInPaths`) after the take-over writes a unit, at every
  pass of the console (every ten minutes) and whenever `noust health` looks, and counts the check as in
  place only when `app compose gate DOMAIN` is among what systemd runs before the start, and before the
  rebuild of a reload. When it is
  not, `noust health` and `noust setup compose-gate` say "this stack starts without the check of its
  start: an addition to its unit (the path) replaces what the unit runs", and how to get it back: take
  that line out of the file (the empty `ExecStartPre=`, or the one that assigns it again) and run
  `systemctl daemon-reload`. Noust never changes an addition of yours; it looks again by itself at the
  next pass and the warning goes when the file is mended. What Noust itself starts is judged all the
  same. The same holds for an addition that replaces or adds to `ExecStart=`: the check is still in front of
  the start, but what starts is no longer what Noust wrote and judged, and `noust health` says "what this
  stack starts is not what Noust wrote and judged: an addition to its unit (the path) replaces ExecStart=".
  If systemd cannot be asked (or says it runs the unit without the check and no addition explains
  it, as when the unit was not reloaded) the message says that Noust could not tell, never that the check
  is in place. Where Docker keeps the stack alive and there is no systemd, nothing is asked.
- **A unit that carries the marker and starts something else is said, not rewritten.** If somebody edited the
  `ExecStart` of a stack's unit and left `# Generated by Noust` as its first line, Noust cannot put a check
  in front of a start it did not write, and the unit is not as it wrote it: the pass leaves the file as it is
  and `noust health` and `noust setup compose-gate` say "this stack does not start as Noust wrote it", with the
  start the unit has. Deploy the stack again (which writes the unit as Noust does), or delete the first line to
  make the unit yours, and ask again with `noust setup compose-gate --app DOMAIN`. What Noust itself starts is
  judged all the same.
- **Noust asks before it restarts.** `noust restart`, `POST /api/apps/{domain}/restart`, the fleet and the
  Docker zone ask the same question before they pass a start or a restart on to systemd, so a refusal leaves
  a running stack running (the restart of a unit is a `down` and an `up`, and a refusal after the `down`
  would have stopped it). The answer is a 409 with the line and the two ways out. A restart made past
  Noust, `systemctl restart`, is held by the unit's own gate.
- **The writer of the `.env` asks before it writes.** `PUT /api/apps/{domain}/env`, `noust env`, a shared
  variable, a rotated secret and a linked database resolve the stack with the file they are about to write
  (`docker compose --env-file`) and refuse what adds something: the file stays as it was and the error says
  the line. A stack with no record is written as before.

A stack with no record starts as it always did, and says so in the journal. A new application gets its
record at its first deployment; the stacks of a server that updates to 4.3 are taken over by the step
below. An update, a redeploy and an edit of a stack with no record judge it by its containers and nothing else.

**Updating to 4.3 starts every stack as before.** The package's own step at the update (`noust setup
compose-gate`, which you can run by hand), and the console a little after it starts and then every ten
minutes for the stacks that were left, take each Compose stack over, in this order: it writes down what Compose resolves for the stack today and what its containers have, which
is what the version it ran under would have started, marked as *taken over* so that `noust health` lists it
to be looked at; it records the project it runs under; and only then it writes its unit again with the gate
and `-p` in it and runs `daemon-reload`. Nothing is started, stopped or recreated. A unit never has the gate
before its stack has a record. A stack Compose cannot resolve (it fails, the file is not valid or not there) is
taken from its containers when Docker answers and the stack has some: what they were given is what it is
accepted with, the project is the one on their labels (the store's wins, and two projects in the tree are not
guessed between), and its unit gets the gate; a compose file that then asks for more than they have is held
back at its next start. A stack with no container, or with Docker not answering, is left exactly as it was, and
`noust health` says why and for how many days; from the seventh day it is also a reason on its application in
what needs attention. The next pass tries again.

The pass also takes out of a unit that is Noust's the one line that templates wrote until 3.2.1, `ExecStartPre=
/usr/bin/docker compose [-p PROJECT] pull --ignore-pull-failures` (a new image of a database downloaded at a
restart recreated it with nobody deciding): that exact line, nothing else, with a `daemon-reload` and no restart,
saying so in its summary and in the audit trail (`compose.pull_removed`).

**Whose a project is.** Compose names a project after the directory of the compose file, so two applications
whose file is in a subdirectory of the same name (`docker/compose.yml`) ran as one project. A new
application records its own name as its project and every command and its unit pass it with `-p`. An
application that exists keeps the project it has (the volumes are named after it); two that share one are
listed by `noust health` with both names, and neither is broken. A project derived or declared that belongs
to another application is refused, and the containers a stack inherits from are the ones of its project that
were made from its own tree.

**The exception dies with the application.** Deleting an application forgets its compose exception and what
it was accepted with, so the next application on the name starts with neither. An exception recorded before
the first deployment is kept for it, and for a failed first deployment, until the application it was
recorded for is deleted.

**Going back.** A Noust before 4.3 does not have the command the unit runs. `noust store compat --to
RELEASE` says it as its first step: `noust setup compose-gate --remove`, run with 4.3 still installed, takes
the gate out of every unit; the records stay.

After upgrading, `noust health` (the Build sandbox check) and `noust ens check` (ENS-BLD-01, in its
evidence) list the stacks that carry something a new stack would be refused, by their compose file as
written and by what their containers were given: the same judgement an update makes. How the stacks
start (a stack waiting to be taken over, a unit without the check, a start that was held back) is the
`Compose stacks` line of `noust health`. Record why each needs
it with the command above, or take it out of its compose file. A stack whose containers cannot be read
(Docker is down) is listed with the reason. The Docker zone's editor and `noust app compose replace` judge a
document the same way, the editor before Compose is asked to read it.

**Adopting a stack that runs with any of this** puts under Noust something whose containers have the
server. The preview lists each line ("gives a container something of this server"), and adopting it needs
saying so: `noust app adopt DOMAIN --path DIR --accept-host-access` (`accept_host_access` in the API and
in the Docker zone; in the console, a box beside the lines that only an account with the root-equivalent
permission is offered), which needs that permission and records the lines, with who and when, as the
application's compose exception. What is accepted is the lines that were shown: the API takes
`accept_host_access` with the `host_access_digest` the refusal or the preview gave, and answers `409` with the
lines as they are now if the file changed in between. Take it back with `noust app sandbox compose-exception DOMAIN
--revoke`.

## Other things that changed for Compose

- **`noust create --force` and a directory that holds data.** A Compose stack keeps its data
  beside its code, so with the type named (`-t docker-compose`) the deployer brings a git
  checkout that is already there to the branch in place (fetch and `reset --hard`, never
  `git clean`) and keeps what git does not track, the `.env` and bind-mounted data, and says so.
  A directory with files that is not a git checkout is refused, with how to move it aside. The
  automatic type detection (the default) fetches before the Compose deployer is chosen, so name
  the type when the directory holds data. No Compose update, and nothing in an adopted stack,
  ever runs a clean checkout.
- **`.env.example` placeholders in Spanish** are never written verbatim. A variable whose example
  value starts with `genera-`, `generar-`, `tu-`, `pon-` (each also with `_`) or contains `cambiar`
  is a template, like `your-secret-key-here` always was: for a secret it is replaced by a generated
  value, in hexadecimal with the length the marker or the name says when it says one
  (`genera-clave-hex-64-caracteres` becomes 64 hex characters), and for anything else it is left
  out and named in one warning with how to give it (`--env-file`, or `noust env configure`).
  `genera-clave-hex-64-caracteres` used to end up as the key itself and keep a backend from
  starting.
- **Volume names** resolve to what Docker really created (`<project>_<key>`, or the `name:` the
  volume gives itself), so a volume backup no longer mounts an empty new one.
- **Project names.** Every command passes its project with `-p`: the one the store records (an
  adopted stack passes it everywhere, including the unit), else the one the stack names itself
  (`name:` or `COMPOSE_PROJECT_NAME`, which keeps the volumes it already has), else the one Compose
  derives from the directory. A project that is another application's or Noust's cannot be taken.
- **The build sandbox and the compose file check**: Compose builds run inside the Docker daemon, so
  what the file asks of the server is judged first, as the next section says. See
  [releases.md](builds-and-accounts.md#builds-in-the-sandbox).
- **The check judges what Compose resolves the file to**, not only the `services` the file spells
  out: a service brought in by an `include` or an `extends`, a `jobs` entry, a service under any
  profile, the file of a `secrets` or `configs` entry, the volumes (`volumes_from: container:x`) or
  the namespace (`pid: container:x`) of a container that is not part of the stack. An `include` or
  an `extends` whose file is outside the application (a link inside it that leads out counts) is
  refused before Compose reads it, and a file that includes or extends and that Compose cannot
  resolve is refused rather than guessed. Noust asks Compose with
  `docker compose --profile "*" config --format json`, which changes nothing, once before anything
  is built and once more when the stack's own `.env` is written, so a path made of a variable is
  judged by the value it will have: one that Compose still cannot resolve is refused.
- **Deleting an adopted application keeps its directory** (see [above](compose-adopt.md#deleting-an-adopted-stack)).
- **Ignored webhook deliveries** carry the `ignored_tag` reason for applications that follow
  tags.
- **Images of the releases are kept**, so going back to one is instant instead of a rebuild
  (`noust releases list|rollback|keep` work on a stack): see
  [releases.md](releases-compose.md#kept-images-and-instant-rollback).

See also: [releases.md](releases.md) for releases, the health gate and rolling back,
[domains.md](domains.md) for domains and certificates, [console.md](console.md) for the console,
[api.md](api.md) for every endpoint and [security.md](security.md) for roles and sudo mode.
