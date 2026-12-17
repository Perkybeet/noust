# Privacy

Noust does not tell anyone anything about your server. This page says exactly what that means, which
requests Noust does make and why, and how you can check each claim yourself instead of taking it on
trust.

## The promise

- **No telemetry.** No usage statistics, no counters, no feature flags fetched from a service, no
  licence check, no identifier of the installation or of you. The project runs no server that an
  installation reports to, so there is nothing to opt out of.
- **No error reporting to a third party.** A crash, a failed deploy or an exception is written to
  your journal and your audit trail and goes nowhere else. `noust support report` builds a report on
  your server, masks secrets, and prints it to you; it sends nothing. Sending it is your decision.
- **No third-party code in the console.** The browser console loads its scripts, styles and fonts
  from your own server (`default-src 'self'`; connect, image and font sources are `'self'` too, see
  [the browser](security-console.md#the-browser)). It embeds no analytics, no tag manager, no CDN.
- **No dependency whose purpose is to report.** A Sentry, PostHog, Segment, OpenTelemetry or
  similar library is not part of Noust and the build refuses one.

## The one request Noust makes without being told where

The update check. It is how the CLI's banner, `noust health`, `GET /api/system/version`, Settings >
About and the fleet's "target version" know that a newer release exists.

| It reads | From | Because |
|---|---|---|
| The newest version this installation can install | The package repository it upgrades from (apt, dnf or zypper repository on `download.opensuse.org`, or `pypi.org` for pip) | An update is only announced once your package manager can install it |
| The newest published release, and recent releases to spot a security one | `api.github.com` (`/repos/Perkybeet/noust/releases`) | To tell "on the way" from "not released" |
| The release notes of a version, before you update to it | The same GitHub release | Settings > About Noust shows them before you decide |
| The releases of the console's own web packages (FastAPI, Starlette, pydantic, uvicorn, psutil, httpx, websockets, cryptography) | `pypi.org` (`/simple/<package>/`), once a day, and only on a server where Noust keeps a copy of them of its own (Debian 12, Ubuntu 22.04, openSUSE Leap 15.6) | `noust health` and `noust setup doctor` say when that copy is behind, and give the command that renews it |

What leaves your server: the request itself. The destination sees your server's IP address, as any
request shows it, and a `User-Agent` of `noust-update-check`. There is no version, no host name, no
cookie and no identifier in it, and the answer is cached for five minutes. The look at the console's
own packages sends the name of a public package in the path of each request and nothing else; its
answers are kept for a day.

**Turn it off** with `noust config set updates.check false`, or `updates.check: false` in the
configuration file. Off means the request is never made: no thread, no cache read, no banner. The
version endpoint then answers `disabled`, and the console does not claim to be up to date.

## Requests you ask for

Everything else Noust sends goes to an address you configured or typed, for the purpose you
configured it for. Each carries `User-Agent: noust/<version>` (the version of the program, no more),
except where the other end is yours and needs nothing.

| Kind | Where it goes | When |
|---|---|---|
| Notifications | The webhook, Slack, Discord, Teams, Mattermost, Matrix, Lark, PagerDuty, ntfy, Telegram, Pushover, Gotify or email server of a channel you added, or the email service it sends through (Resend, Postmark, Brevo, Amazon SES) | An event you routed to that channel happens, or you press the button that creates the topics of a Telegram group |
| Log shipping, audit shipping | The syslog or HTTP destination you configured | Continuously, once you configure one |
| Backup destinations | The destination you configured, which `rclone` reaches (S3-compatible storage, B2, SFTP, SMB, WebDAV and the rest of its backends) | When a backup runs or you test the destination |
| Git and registries | The repositories and registries your applications deploy from, as the account you connected | When you deploy, update or browse a repository |
| DNS and certificates | The DNS provider's API with your token (Cloudflare, DigitalOcean, Hetzner, Gandi, IONOS or Route 53), the DNS resolvers you check against, the name servers of a zone and the public resolvers when you check that a domain is delegated to Noust DNS, Let's Encrypt (through certbot) | When you add a domain or a certificate renews |
| Secret managers | The Vault, Infisical or Doppler server you registered | When an application using its secrets deploys |
| Single sign-on | The identity provider or the directory (LDAP, Active Directory) you set up | When someone signs in through it, or it provisions accounts |
| Probes | The addresses you asked to probe from outside an application | At the interval of each probe |
| Cloud providers | The Hetzner, DigitalOcean or Vultr API with the token you gave | When you provision or list servers |
| Import | The Coolify or Dokploy server you named, with the read-only token you typed once | When you import |
| Cloudflare's address ranges | `www.cloudflare.com` | Only when you press refresh on the trusted proxies |
| When a domain's registration expires | The RDAP server of the registry of each registrable domain you serve (`rdap.verisign.com` for `.com`, `rdap.nominet.uk` for `.uk`...); which server answers for which top-level domain is a table that ships with Noust, so IANA is never asked | Once a day for each registrable domain, only after you turn on `monitor.domain_expiry` (it is off, and no framework turns it on), or when you run `noust domain expiry --refresh` |
| A remote console | The Noust server named by `--context` | When you run a command against it |
| The built-in assistant | The model provider you chose for it (a service that speaks the OpenAI-compatible protocol, or a model on this machine or your network): what a person says to it, and what it reads of your server to answer, with every secret removed and, for a provider that is not on this machine or your network, emails and IP addresses disguised with markers. See [assistant.md](assistant.md) | Only after an administrator turns the assistant on (it is off, and no profile turns it on), and then only when a person talks to it or the provider is probed; `noust assistant disable` stops it at once |
| Your own applications | This machine, to check a port or a health path | Every deploy; the monitor's reachability scan |
| Your fleet | Each node, through an SSH tunnel that ends on that node's loopback | While a central manages nodes |

**The assistant's requests** are the one kind that sends what your server holds to a service that is not
yours, so the assistant is off until an administrator turns it on, with a model the administrator
chose and a limit on everything it may spend. Nothing leaves until then: not a probe, not a model list,
not a request to see whether it would work. What leaves is only what a person asked it and what it read
to answer (the tools are the ones of the MCP endpoint, limited to what that person may read), with
what is secret removed before it is sent: the values of every application's variables, Noust's own
credentials and anything that looks like a credential. For a provider outside your machine and network,
emails and IP addresses are also replaced by markers that only your own server can put back. It never
reaches an internal address you did not list in `security.allow_private_hosts`, never follows a
redirect, and sends `User-Agent: noust/<version>` and the key as the header the provider asks for. The
conversations stay in your server's store for 30 days and their author can delete them; the audit
trail keeps what a conversation did (the tool, whether it worked, a summary of each turn), never what
was said. Turn it off with `noust assistant disable`, which also revokes every token it holds.

**The registration request** is the one that sends a name you serve to somebody who did not ask for it,
so it is off until you turn it on (`noust config set monitor.domain_expiry true`, or the switch in
Alerts) and turning it off stops it at once. What leaves is the domain name (the first time, the name
and the labels above it, until the registry recognises one, which Noust then remembers) and a
`User-Agent` of `noust/<version>`: no host name, no identifier, no cookie. The registry sees this
server's address, as any request shows it. It goes only to the server the bundled table names, over
https, never to an internal address, never follows a redirect and reads at most 256 KiB. A registry
with no RDAP service (`.es`, for one) is said once and not asked again every day.

Programs that Noust runs for you keep their own policies, and Noust gives them nothing to identify
you with: `git` talks to your Git host, `certbot` to Let's Encrypt (which receives the contact email
you gave it, as its terms require), `apt`/`dnf` to your distribution's mirrors, `npm`, `pip`, `bun` or
`docker` to the registries your application's dependencies come from. Those are the work you asked
for, not reports about it. Looking for a new version of the images in use asks each image's own registry,
through `docker`, what its tag points at (the question `docker pull` asks, without taking the layers) and
only when you ask: `noust docker images check`, or the button in the console, or, on the central of a NAS
that deploys containers on its machine's Docker, the schedule you set yourself (`central.image_check`,
empty and so never until you say when). No page of the console asks a registry, and nothing about your
server goes with the question ([docker.md](docker.md)).

## How to check it

You do not need to believe this page.

1. **Read the test that holds it.** [`tests/test_privacy.py`](../tests/test_privacy.py) is the
   inventory: every module of Noust that can open an outbound connection, the address it talks to,
   and why. It fails when someone adds a telemetry or error-reporting library to the code or to the
   package's dependencies, when a module starts opening connections without being declared, when a
   new place reads the release information without being gated by `updates.check`, and when the
   update check sends anything but its fixed `User-Agent`. A change that adds a way out has to say so
   in that file, where a reviewer reads it.
2. **Block the network.** Noust works with outbound traffic denied except what you use. With
   `updates.check false` and a firewall that only allows your Git host, your DNS and Let's Encrypt, the
   only thing that stops is the update banner.
3. **Watch it.** `ss -tnp` and your firewall's logs show which connections a `noust` or
   `noust-web` process opens; the table above is the complete list of what you will see.
4. **Read the code.** Noust is [AGPL-3.0](../LICENSE) and `src/noust` is the whole program.

## What stays on your server

Your configuration, secrets, audit trail, application files, metrics history and backups live under
`/etc/noust`, `/var/lib/noust`, `/var/backups/noust` and `/var/log/noust`. Secrets are written
`0600`, redacted when printed, and never put on a command line. A central that manages other servers
keeps its secrets sealed with a passphrase it never stores (see [CENTRAL.md](CENTRAL.md)).
Removing the package leaves your applications running and removes nothing of yours; purging it on
Debian or Ubuntu deletes the configuration and the audit trail under `/etc/noust` and the logs in
`/var/log/noust`, and nothing else ([concepts.md](concepts.md#taking-noust-away)).

## Changing this page

This is a promise about the program, so a change to what leaves a server is a change to this page and
to `tests/test_privacy.py`, in the same commit. If you find a request that is not described here,
that is a bug: [report it](SUPPORT.md).
