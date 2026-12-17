# Requirements

What a server needs to run Noust, and what Noust itself costs when it is doing nothing. The second
is measured, and the method is below so anyone can repeat it.

## The server

| | |
|---|---|
| **Operating system** | Debian 12 and 13, Ubuntu 22.04, 24.04 and 26.04, Fedora, openSUSE Leap and Tumbleweed; the RHEL family through pip. On Debian 12 and Ubuntu 22.04 the console runs on a copy of its own web packages ([why](PLATFORMS.md#debian-12-and-ubuntu-2204)). [platforms.md](PLATFORMS.md) says what each is and what was tested where. |
| **Processor** | amd64 and arm64, Raspberry Pi 64-bit included. |
| **Privileges** | root. Noust writes to `/etc`, `/var` and systemd. |
| **systemd** | Applications, the console and the monitor run as units. |
| **Python** | 3.10 to 3.14. The packages bring the interpreter; the installer uses the system's. |
| **Installed by `noust setup init` when missing** | nginx or Apache, certbot, git, Node.js. |
| **Per application type** | `python3-venv` for Python, PHP-FPM and its extensions for PHP, Docker with the Compose plugin for Compose and container applications (Noust installs it from the distribution's own repositories on Ubuntu, Debian 13, Fedora and openSUSE; Debian 12 packages only Compose 1, which has no `docker compose`, so Docker's own repository is needed there), the engine for a database (`noust db install`), rclone for remote backup destinations. |
| **Network** | Ports 80 and 443 open from the internet (80 is how Let's Encrypt validates a name). Outbound: the Git hosts you deploy from, Let's Encrypt, the package repositories (`download.opensuse.org`), and GitHub for update checks (`updates.check` turns that off). The console listens on `127.0.0.1:8080` only, unless you publish it. |

`noust setup doctor` checks the list against the machine it runs on and prints the command that
fixes each gap.

## How big a server

Three sizes for each resource, because "does it fit" has three answers. Below the **floor** Noust
or its own installation stops working, so the installer refuses (`--force` tries anyway) and
`noust setup doctor` reports a failure. Below the **minimum** a small server is under-sized: the
installer says so and asks (`--yes` accepts), and the doctor warns. The **recommended** size is
what the figures below are comfortable at; nothing is judged against it.

**Plan on 2 GB of memory.** Installed from the packages, its console and its monitor use 300 to 500 MB
before you deploy anything ([measured below](#what-noust-costs-when-it-is-idle)), and the system itself
takes about 200 MB. The floor and the minimum in the table are the sizes the installer checks: a server
with 1 GB runs Noust with 300 to 500 MB left for your applications, and one at the floor (768 MB) runs
it with little left for anything else. Up to 4.3 the floor was 512 MB, which does not hold Noust and
the system together.

<!-- BEGIN REQUIREMENTS (generated: scripts/sync_install_targets.py) -->

| | Floor: below it Noust is not installed | Minimum: below it the installer asks and `noust setup doctor` warns | Recommended |
|---|---|---|---|
| **Memory** | 768 MB | 1 GB | 2 GB |
| **Processors** | 1 processor | 1 processor | 2 processors |
| **Free disk** | 3 GB | 10 GB | 20 GB |

<!-- END REQUIREMENTS -->

The numbers are declared once, in `noust/managers/server/requirements.py`, and the installer and
this table are generated from them. Free disk is read where Noust writes (the applications'
directory, its own data and the system packages), not "the root": a server whose `/var` is a
volume of its own is judged by that volume. Memory is the kernel's, or the container's limit when
that is lower.

`noust setup doctor` (and **Settings > About Noust > Installation check**) shows the machine against
these sizes and says **who holds ports 80 and 443**: the web server, a container that publishes
them (another platform's proxy, a Compose stack), or another program such as Caddy or Apache,
with the command that frees them. The installer asks the same before it installs the web server.

## What Noust costs when it is idle

Noust has two long-running processes: the console (`noust-web`) and the monitor
(`noust-monitor`). Everything else it does happens in commands and jobs that finish.

How much memory they use depends on the packages the console runs on, because the distribution's
FastAPI and pydantic are not the same on every system:

| System | The console runs on | `noust-web` | `noust-monitor` | Together | `noust-web` once the API schema has been asked for |
|---|---|---|---|---|---|
| Debian 13 | the system's packages (FastAPI 0.115, pydantic 2.10) | 389 MB | 103 MB | 492 MB | 463 MB |
| Debian 12 | a copy of its own (FastAPI 0.168, pydantic 2.14) | 231 MB | 96 MB | 326 MB | 304 MB |
| Ubuntu 22.04 | a copy of its own (FastAPI 0.162, pydantic 2.14) | 212 MB | 86 MB | 298 MB | 300 MB |
| Ubuntu 24.04 | the system's packages (FastAPI 0.101, pydantic 1.10) | 222 MB | 91 MB | 313 MB | 277 MB |
| Ubuntu 26.04 | the system's packages (FastAPI 0.118, pydantic 2.12) | 274 MB | 110 MB | 384 MB | 345 MB |

The figures are the median resident memory over 60 seconds, after the console has answered its first
request and a 120 second warm-up, of Noust as the packages leave it, with the monitor turned on
(`noust monitor enable`) and no applications deployed. Each one is a new virtual machine with 1 processor
and 2 GB, booted from the distribution's own cloud image. On Debian 12 and Ubuntu 22.04 a console that
nobody has opened is about 25 MB smaller than these; on Debian 13 the first request changes nothing.
The monitor varies by about 10 MB from one run to the next.

The last column is a console that has built its API schema, a document of more than a thousand operations
that stays in memory once it exists. Nothing builds it at start: the API reference page, a central
forwarding a call to this server for the first time and the MCP server ask for it, and the first of
them waits a few seconds (1 to 6 on a virtual machine with one processor), while the rest of the
console keeps answering. A server that a central
manages ends up in the last column, and one that nobody manages stays in the fourth.

Installed with pip (`--method pip`) the console runs on recent packages, the same stack as Debian 12
and Ubuntu 22.04 above; it was not measured separately.

Before the three changes below, on the same machines, the two processes used 660 MB on Debian 13 (the console
554 MB), 891 MB on Ubuntu 24.04 (797 MB), 390 MB on Debian 12, 379 MB on Ubuntu 22.04 and 500 MB on
Ubuntu 26.04. Where it went: on a system whose pydantic is 1.x (Ubuntu 24.04), every class check against
a model kept a weak reference in each of the thousands of model classes, more than a million of them
and most of the 575 MB that Ubuntu 24.04 gave back; on a FastAPI older than 0.13x (Debian 13) the API's
routes were built again for every router they were included through, three or four copies of each; and
the API schema was built at start and kept (55 to 90 MB, on every system). The first is one line in
`noust/web/pydantic_compat.py`, the second is `noust/web/api/mount_table.py`, and the third is the
schema being built when something asks for it. `tests/test_web_memory_budget.py` holds the three by
counts that do not depend on the machine.

How it is measured, so you can repeat it on your own server:

```bash
python scripts/measure_idle.py --attach --warmup 120 --seconds 60 --markdown
```

With `--attach` the script finds `noust-web` and `noust-monitor` through systemd and reads the
resident memory of each process and its children, the processor time used, the threads and the open
files from the kernel once a second, for the window you give; it also says how Noust was installed
and which FastAPI, pydantic and Starlette the console imports, so that a figure is never read apart
from the packages it was taken on. Without it the script starts its own
copy of the console (`scripts/console_server.py`: the same FastAPI application under uvicorn, over a
seeded store, with a model of systemd instead of the machine) and `noust monitor run` in a scratch
directory, which is how a development machine measures them and gave smaller numbers (about 210 MB in
all). Two cautions: the console's number grows with the store, so a server with hundreds of
applications keeps more in memory; and the monitor's grows with what it samples (applications and
processes).

## What your applications need

That is up to the applications, not to Noust. Two things are worth knowing:

- **Builds are the heaviest thing a small server does.** A JavaScript framework's production build
  can use well over a gigabyte for a minute or two; this is a property of those tools and varies a
  lot, so it is not a promise. On a server with 1 GB, add swap (`noust server swap create`) so a
  build that needs more memory than the machine has slows down instead of being killed
  ([A build or a deploy failed](troubleshooting-build.md)).
- **Every deploy is a release on disk.** A release keeps the code and its installed dependencies;
  Noust keeps a few and removes older ones (`noust releases keep`). `noust server storage` shows what
  takes the disk, and `noust server cleanup` removes what it can prove is unused.

## Disk

- Noust itself is about 15 MB installed (the Debian package's installed size is 14.3 MB).
- Its store, secrets and metrics are in `/var/lib/noust`; the metrics history is bounded by retention
  settings ([MONITOR.md](MONITOR.md)).
- Backups are in `/var/backups/noust` (change it with `backup.directory`), and a schedule's retention
  bounds them; copies off the server are the real protection ([disaster-recovery.md](disaster-recovery.md)).
- Docker images and volumes are Docker's, under `/var/lib/docker`.
