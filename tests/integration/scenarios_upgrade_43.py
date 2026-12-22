# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A 4.3.0 server with applications that nobody redeploys, updated to this tree with apt.

``run.py --upgrade-from-4.3`` installs the released package, deploys with it one application of each
shape a server has (releases, in place, static, PHP, a worker, a Compose stack, an adopted stack with
its database, a cron job, a backup schedule, a site the operator wrote), updates the package as a
server does (its maintainer scripts included) and then asks, after the update, after ``noust setup
units``, after the console restarts and after the machine reboots: does each site answer what it
answered, did anything restart by itself, does a unit fail. Then each application's first update and
its way back, whose the old copies are, the scheduled copy and its restore, and the server's reports.

Nothing stops at the first thing that is wrong: every answer is written down (``findings.json`` and the
state of each moment in ``NOUST_IT_REPORT``) and the mode fails at the end if one was not the expected.

Environment, beside the packages' (:mod:`packaged_release`):

- ``NOUST_IT_WEB``: ``nginx`` (default) or ``apache``, the server that serves the applications;
- ``NOUST_IT_PHASE``: ``all`` (default), ``seed`` (deploy with 4.3.0 and keep the server as an image
  and a volume) or ``update`` (start from what ``seed`` kept, as many times as needed);
- ``NOUST_IT_STORE``: ``system`` (default) or ``user``, a store in ``/root/.local/share/noust`` with an
  empty file where the system's would be, as a server from before 3.0 can have.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import packaged_release
import run

NAME = f"{run.RESOURCE_PREFIX}-up43"

#: Which server fronts the applications, and where the store is.
WEB = os.environ.get("NOUST_IT_WEB", "nginx")
STORE = os.environ.get("NOUST_IT_STORE", "system")

PHASE = os.environ.get("NOUST_IT_PHASE", "all")

#: What the seeding keeps, for as many updates as it takes.
KEPT_IMAGE = f"{NAME}-{WEB}-{STORE}:seeded"
KEPT_VOLUME = f"{NAME}-{WEB}-{STORE}-seeded"
KEPT_FACTS = run.INTEGRATION_DIR / ".build" / f"{NAME}-{WEB}-{STORE}.json"

#: The store this server uses.
DB = "/root/.local/share/noust/noust.db" if STORE == "user" else "/var/lib/noust/noust.db"

#: The time zone of the server: not UTC, so a local time read as another shows.
ZONE = "Europe/Madrid"

REPORT = Path(os.environ.get("NOUST_IT_REPORT", run.INTEGRATION_DIR / ".build" / "upgrade-43"))

REL, INP, WORK, STAT, STATIN, PHP = (
    "rel43.test",
    "inp43.test",
    "work43.test",
    "stat43.test",
    "statin43.test",
    "php43.test",
)
STACK, ADOPT, NEWER, RESTORED = "stack43.test", "adopt43.test", "newer43.test", "restored43.test"
#: A site the operator wrote, which serves the files of the static application.
MINE = "mine43.test"

STACK_PORT, ADOPT_PORT = 18301, 18302
ADOPT_DIR, ADOPT_PROJECT = "/srv/adopt43", "adopt43stack"

#: The applications Noust serves with a unit or a pool, in the order they are updated.
UPDATED = [REL, INP, WORK, STAT, STATIN, PHP, STACK, ADOPT]

#: What each page is asked; the static one also through a link into ``shared/``.
PAGES = [
    (REL, "/"),
    (INP, "/"),
    (WORK, "/"),
    (STAT, "/"),
    (STAT, "/media/kept.txt"),
    (STAT, "/upl/kept.txt"),
    (STAT, "/logo.png"),
    (STATIN, "/"),
    (STATIN, "/logo.png"),
    (STATIN, "/ext/kept.txt"),
    (PHP, "/"),
    (PHP, "/asset.txt"),
    (STACK, "/"),
    (ADOPT, "/"),
    (NEWER, "/"),
    (RESTORED, "/"),
    (MINE, "/"),
    (MINE, "/media/kept.txt"),
]

#: What the package of a self-update runs (managers/server/self_update.py of 4.3.0).
UPGRADE = (
    "apt-get update -q >/dev/null; DEBIAN_FRONTEND=noninteractive apt-get -y -q "
    "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -o Dpkg::Use-Pty=0 "
    "install --only-upgrade noust"
)

NGINX_MINE = """# Written by the operator.
server {
    listen 80;
    server_name @NAME@;
    root /var/www/apps/stat43-test/current;
    location / { try_files $uri $uri/ =404; }
}
"""

APACHE_MINE = """# Written by the operator.
<VirtualHost *:80>
    ServerName @NAME@
    DocumentRoot /var/www/apps/stat43-test/current
    <Directory /var/www/apps/stat43-test>
        Options FollowSymLinks
        Require all granted
    </Directory>
</VirtualHost>
"""

NGINX_ADOPT = run.ADOPT_SITE_TEXT
APACHE_ADOPT = """# Written by hand, long before Noust.
<VirtualHost *:80>
    ServerName @DOMAIN@
    ProxyPass / http://127.0.0.1:@PORT@/
    ProxyPassReverse / http://127.0.0.1:@PORT@/
</VirtualHost>
"""

#: The repositories of this server, which a reboot must bring back.
GIT_DAEMON = """[Unit]
Description=Repositories of the harness
After=network.target
[Service]
ExecStart=/usr/bin/git daemon --reuseaddr --export-all --base-path=/root/fixtures --listen=127.0.0.1 /root/fixtures
Restart=always
[Install]
WantedBy=multi-user.target
"""

#: The line the Compose template wrote before 3.2.1, which servers of then still have.
OLD_PULL = "ExecStartPre=/usr/bin/docker compose pull --ignore-pull-failures"


class Findings:
    """Every question asked, with its answer: nothing stops at the first one that is wrong."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def expect(self, holds: bool, what: str, detail: str = "") -> bool:
        """
        Write down whether something held.

        Args:
            holds: Whether it did.
            what: What was asked.
            detail: What was found.

        Returns:
            ``holds``.
        """
        self.rows.append({"ok": holds, "what": what, "detail": detail[-1500:]})
        print(f"  {'ok  ' if holds else 'BAD '} {what}" + (f": {detail[-600:]}" if detail else ""))
        self.save()
        return holds

    def note(self, what: str, detail: str) -> None:
        """
        Write down a fact that is neither right nor wrong by itself.

        Args:
            what: What it is.
            detail: What was found.
        """
        self.rows.append({"ok": None, "what": what, "detail": detail[-4000:]})
        print(f"  note {what}: {detail[-1200:]}")
        self.save()

    def save(self) -> None:
        """Write the findings so far."""
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / "findings.json").write_text(json.dumps(self.rows, indent=1, ensure_ascii=False))

    @property
    def bad(self) -> list[dict[str, Any]]:
        """The questions that did not hold."""
        return [row for row in self.rows if row["ok"] is False]


def out(script: str, *, timeout: int = 120) -> str:
    """
    Run a script in the container.

    Args:
        script: The script.
        timeout: Its deadline in seconds.

    Returns:
        What it printed, both streams, whatever it exited with.
    """
    proc = run.docker_exec(NAME, script, timeout=timeout, check=False)
    return (proc.stdout + proc.stderr).strip()


def did(script: str, *, timeout: int = 600) -> tuple[bool, str]:
    """
    Run a script in the container.

    Args:
        script: The script.
        timeout: Its deadline in seconds.

    Returns:
        Whether it exited 0, and what it printed.
    """
    proc = run.docker_exec(NAME, script, timeout=timeout, check=False)
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def must(script: str, *, timeout: int = 600) -> str:
    """
    Run a step of the preparation, which nothing can go on without.

    Args:
        script: The script.
        timeout: Its deadline in seconds.

    Returns:
        What it printed.
    """
    return run.docker_exec(NAME, script, timeout=timeout).stdout.strip()


def pages() -> dict[str, str]:
    """
    Ask every page through the web server.

    Returns:
        ``{host path: status and digest of the body}``, with the start of a short body.
    """
    found = {}
    for host, path in PAGES:
        found[f"{host}{path}"] = out(
            f"curl -sS -m 10 -o /tmp/page -w '%{{http_code}} ' -H 'Host: {host}' "
            f"'http://127.0.0.1{path}'; sha256sum /tmp/page | cut -c1-12; head -c 60 /tmp/page "
            "| tr -dc '[:print:]'",
            timeout=30,
        ).replace("\n", " ")
    return found


def settled_pages(expected: dict[str, str] | None = None, seconds: int = 120) -> dict[str, str]:
    """
    Ask every page until each answers as expected, or time runs out.

    Args:
        expected: What they answered before; None asks for a 200 of each.
        seconds: How long to wait.

    Returns:
        The last answers.
    """
    deadline = time.monotonic() + seconds
    while True:
        found = pages()
        fine = (
            found == expected
            if expected is not None
            else all(v[:3] == "200" for v in found.values())
        )
        if fine or time.monotonic() > deadline:
            return found
        time.sleep(3)


def processes() -> dict[str, str]:
    """
    Read what runs, so that a restart shows.

    Returns:
        The state, main process and start time of each unit of an application or of the server, and
        the start of each container.
    """
    units = out(
        "systemctl list-units --all --plain --no-legend --type=service | awk '{print $1}' | "
        "grep -E '43-test|^(nginx|apache2|docker|mariadb|php.*fpm|noust-monitor|noust-web)' | sort -u"
    ).split()
    found: dict[str, str] = {}
    if units:
        shown = out(
            "for u in " + " ".join(units) + '; do echo "$u $(systemctl show -p ActiveState '
            '-p SubState -p MainPID -p ExecMainStartTimestampMonotonic --value $u | paste -sd,)"; done'
        )
        for line in shown.splitlines():
            unit, _, state = line.partition(" ")
            found[unit] = state
    for line in out(
        "docker ps -aq | xargs -r docker inspect -f '{{.Name}} {{.State.Status}} {{.State.StartedAt}} {{.Id}}'"
    ).splitlines():
        container, _, state = line.partition(" ")
        found[container] = state
    return found


def moment(name: str) -> dict[str, Any]:
    """
    Write down everything the server says of itself at a moment.

    Args:
        name: The moment; the state is written to ``state-<name>.json``.

    Returns:
        The state.
    """
    state = {
        "processes": processes(),
        "failed": out("systemctl --failed --plain --no-legend | awk '{print $1}'").split(),
        "health": out("noust health", timeout=300),
        "doctor": out("noust setup doctor --no-color", timeout=300),
        "units": out(
            "cd /etc/systemd/system && for f in *43-test*.service noust-cron-* noust-backup-*; do "
            'echo "## $f"; cat "$f"; done 2>/dev/null'
        ),
        "sites": out(
            "cd /etc/nginx/sites-available 2>/dev/null && tail -n +1 *43* 2>/dev/null; "
            "cd /etc/apache2/sites-available 2>/dev/null && tail -n +1 *43* 2>/dev/null; true"
        ),
        "links": out(
            "find /var/www/apps -maxdepth 4 -type l -printf '%u %p -> %l\\n' | grep -v node_modules | sort"
        ),
    }
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / f"state-{name}.json").write_text(json.dumps(state, indent=1, ensure_ascii=False))
    return state


#: The operator's link, root's own, to another account's folder: 4.4 follows it once it is that
#: account's, which ``noust health`` says and :func:`mend_the_link` does.
UNFOLLOWED = f"{STATIN}/ext/kept.txt"


def compare(
    found: Findings,
    when: str,
    before: dict[str, Any],
    baseline: dict[str, str],
    *,
    may_restart: tuple[str, ...] = (),
    same_processes: bool = True,
) -> dict[str, Any]:
    """
    Ask what must not have changed.

    Args:
        found: Where the answers go.
        when: The moment, for the words.
        before: The state of the moment before.
        baseline: What each page answered on 4.3.0.
        may_restart: The units this moment restarts on purpose.
        same_processes: Whether everything must be the same process (not after a reboot).

    Returns:
        The state now.
    """
    at_once = pages()
    late = {k: (baseline[k], at_once[k]) for k in baseline if at_once[k] != baseline[k]}
    if late:
        found.note(f"{when}: pages that did not answer the same at once", json.dumps(late))
    now_pages = settled_pages(baseline, 60)
    different = {k: (baseline[k], now_pages[k]) for k in baseline if now_pages[k] != baseline[k]}
    found.expect(
        not different,
        f"{when}: every page answers what it did",
        json.dumps(different) if different else "",
    )
    rows = orders()
    found.expect(rows == "2", f"{when}: the adopted stack has its data", f"{rows} rows")
    found.note(f"{when}: containers and volumes", containers())
    state = moment(when.replace(" ", "-"))
    known = set(before["failed"])
    failed = [unit for unit in state["failed"] if unit not in known]
    found.expect(not failed, f"{when}: no unit fails", " ".join(failed))
    if failed:
        found.note(f"{when}: why", out(f"systemctl status --no-pager -n 25 {' '.join(failed)}"))
    if same_processes:
        moved = {
            name: (was, state["processes"].get(name, "gone"))
            for name, was in before["processes"].items()
            if state["processes"].get(name) != was and not name.startswith(may_restart or ("\0",))
        }
        found.expect(
            not moved, f"{when}: nothing restarted by itself", json.dumps(moved) if moved else ""
        )
    else:
        down = {
            name: state["processes"].get(name, "gone")
            for name, was in before["processes"].items()
            if was.startswith(("active", "running"))
            and not state["processes"].get(name, "gone").startswith(("active", "running"))
        }
        found.expect(
            not down, f"{when}: what was active is active", json.dumps(down) if down else ""
        )
    return state


def write_file(path: str, text: str) -> None:
    """
    Write a file in the container.

    Args:
        path: The file.
        text: What it holds.
    """
    must(f"mkdir -p $(dirname {path}) && cat > {path} <<'NOUST_EOF'\n{text}\nNOUST_EOF")


def operator_site(name: str, text: str) -> None:
    """
    Enable a site as an operator does.

    Args:
        name: The file's name, without its extension.
        text: The site.
    """
    if WEB == "apache":
        write_file(f"/etc/apache2/sites-available/{name}.conf", text)
        must(f"a2ensite -q {name} && apache2ctl configtest 2>&1 && systemctl reload apache2")
    else:
        write_file(f"/etc/nginx/sites-available/{name}", text)
        must(
            f"ln -sf /etc/nginx/sites-available/{name} /etc/nginx/sites-enabled/{name} && "
            "nginx -t 2>&1 && systemctl reload nginx"
        )


def start() -> None:
    """Start the container and install the released package, with its store where asked."""
    run.start_container(NAME)
    run.wait_for_systemd(NAME)
    run.prepare_inner_docker(NAME)
    write_file("/etc/systemd/system/harness-git.service", GIT_DAEMON)
    must("systemctl daemon-reload && systemctl enable harness-git")
    must(
        "apt-get update -q >/dev/null; DEBIAN_FRONTEND=noninteractive apt-get install -y -q tzdata "
        f">/dev/null 2>&1; ln -sf /usr/share/zoneinfo/{ZONE} /etc/localtime; echo {ZONE} > /etc/timezone; "
        "date +%z | grep -v +0000",
        timeout=300,
    )
    if WEB == "apache":
        must(
            "systemctl disable --now nginx; apt-get update -q >/dev/null && DEBIAN_FRONTEND="
            "noninteractive apt-get install -y -q apache2 >/dev/null 2>&1 && a2enmod -q proxy "
            "proxy_http proxy_fcgi rewrite headers ssl proxy_wstunnel && a2dissite -q 000-default; "
            "systemctl restart apache2",
            timeout=600,
        )
    packaged_release.install_released(NAME)
    if STORE == "user":
        must(
            "systemctl stop noust-monitor noust-web 2>/dev/null; noust list >/dev/null; "
            "test -s /var/lib/noust/noust.db && mkdir -p /root/.local/share && "
            "rm -rf /root/.local/share/noust && mv /var/lib/noust /root/.local/share/noust && "
            "mkdir -p /var/lib/noust && : > /var/lib/noust/noust.db"
        )
        out("systemctl start noust-monitor")
    run.install_fixtures(NAME)
    # The daemon `install_fixtures` detached does not outlive a reboot; the unit does.
    out("pkill -f '[g]it.daemon --reuseaddr'; true")
    must("sleep 1; systemctl restart harness-git; sleep 1; systemctl is-active harness-git")
    must("noust config set webserver " + WEB)
    # From 4.4 the server's own address is a source only when it is said; 4.3 does not know the setting.
    out("noust config set security.allow_private_hosts 127.0.0.1 --list")


def seed(sc: run.Scenario) -> dict[str, Any]:
    """
    Deploy with 4.3.0 what the server serves.

    Args:
        sc: The scenario, for the helpers that make repositories.

    Returns:
        The repositories by domain, and the copies by application.
    """
    web = f"-w {WEB}"
    repos: dict[str, str] = {}
    run.pull_images(sc, run.COMPOSE_BASE_IMAGE, run.COMPOSE_DB_IMAGE)

    def create(domain: str, url: str, options: str) -> None:
        print(f"[seed] noust create {domain} {options}")
        must(f"noust create -d {domain} -s {url} --no-ssl {web} {options}", timeout=900)

    for domain, options in (
        (REL, "-t nodejs --layout releases --env GREETING=releases43 --env API_SECRET=rel-s3cret"),
        (INP, "-t nodejs --layout inplace --env GREETING=inplace43 --env API_SECRET=inp-s3cret"),
        (WORK, "-t nodejs --layout releases --env GREETING=worker43"),
        (NEWER, "-t nodejs --layout inplace"),
        (RESTORED, "-t nodejs --layout inplace"),
    ):
        repo, url = run.make_node_repo(sc, domain.split(".")[0])
        # The page says a variable of the .env: a unit that loads nothing answers something else.
        run.commit_to(
            sc,
            repo,
            'sed -i "s|ok \\${readVersion()}|ok \\${readVersion()} \\${process.env.GREETING}|" server.js && '
            "grep -q GREETING server.js"
            + (" && cp /root/fixtures/procfile/worker.js . " if domain == WORK else ""),
            "say a variable",
        )
        repos[domain] = repo
        create(domain, url, options)
    must(f"noust app process set {WORK} worker 'node worker.js'")
    for domain, options in (
        (STAT, "-t static --layout releases --persist media --persist upl"),
        (STATIN, "-t static --layout inplace"),
    ):
        repo = f"/root/fixtures/{domain.split('.')[0]}"
        must(
            f"rm -rf {repo} && cp -a /root/fixtures/static-site {repo} && cd {repo} && "
            "git branch -M main"
        )
        repos[domain] = repo
        create(domain, f"git://127.0.0.1/{domain.split('.')[0]}", options)
    must(
        "d=/var/www/apps/stat43-test/shared/media; mkdir -p $d && echo kept > $d/kept.txt && "
        "chown -R --reference=/var/www/apps/stat43-test/shared $d && ls -ld $d"
    )
    # A folder the operator replaced by one of their own, copied as root.
    must(
        "d=/var/www/apps/stat43-test/shared/upl; rm -rf $d && mkdir $d && echo kept > $d/kept.txt && "
        "chown -R root:root $d"
    )
    # A link the operator put in a site's tree, to a folder of another account outside it.
    must(
        "mkdir -p /srv/media43 && echo kept > /srv/media43/kept.txt && chown -R www-data /srv/media43 "
        "&& ln -s /srv/media43 /var/www/apps/statin43-test/ext"
    )
    php = "/root/fixtures/php43"
    must(
        f"mkdir -p {php} && cd {php} && "
        'echo \'<?php echo "php ", trim(file_get_contents(__DIR__."/VERSION")), " ", get_current_user();\' '
        f"> index.php && echo 1 > VERSION && echo asset > asset.txt && git init -q -b main && {run.GIT_IDENTITY} "
        "&& git add -A && git commit -q -m 1"
    )
    repos[PHP] = php
    create(PHP, "git://127.0.0.1/php43", "-t php-fpm --layout releases")

    repos[STACK], url = run.make_compose_repo(sc, "stack43", "web", port=STACK_PORT)
    if WEB == "apache":
        # Noust deploys a stack behind nginx only: here its operator started it and wrote its site.
        tree = f"/var/www/apps/{STACK.replace('.', '-')}"
        must(
            f"git clone -q {url} {tree} && cd {tree} && docker compose up -d --build 2>&1 | tail -3",
            timeout=900,
        )
        site = APACHE_ADOPT.replace("@DOMAIN@", STACK).replace("@PORT@", str(STACK_PORT))
        operator_site("stack43-front", site)
        must(f"yes | noust app adopt {STACK} --path {tree} --source {url}", timeout=600)
    else:
        must(
            f"noust create -d {STACK} -s {url} -t docker-compose --port {STACK_PORT} --no-ssl {web}",
            timeout=900,
        )
    # As a server that has lived: the unit of before 3.2.1 pulled at every start.
    must(
        f"sed -i '0,/^ExecStart=/s||{OLD_PULL}\\nExecStart=|' /etc/systemd/system/stack43-test.service && "
        "grep -c 'compose pull' /etc/systemd/system/stack43-test.service && systemctl daemon-reload"
    )

    repos[ADOPT], url = run.make_compose_repo(sc, "adopt43", "web", "database", port=ADOPT_PORT)
    must(
        f"rm -rf {ADOPT_DIR} && git clone -q {url} {ADOPT_DIR} && cd {ADOPT_DIR} && "
        f"docker compose -p {ADOPT_PROJECT} up -d --build 2>&1 | tail -3",
        timeout=900,
    )
    adopted = APACHE_ADOPT if WEB == "apache" else NGINX_ADOPT
    operator_site(
        "adopt43-front",
        adopted.replace("@DOMAIN@", ADOPT).replace("@PORT@", str(ADOPT_PORT)),
    )
    must(f"yes | noust app adopt {ADOPT} --path {ADOPT_DIR} --source {url}", timeout=600)
    for _ in range(30):
        psql("CREATE TABLE IF NOT EXISTS orders (id int primary key)")
        psql("INSERT INTO orders VALUES (1),(2) ON CONFLICT DO NOTHING")
        if orders() == "2":
            break
        time.sleep(2)
    else:
        raise run.HarnessError(f"the adopted stack's database was not seeded: {orders()}")
    operator_site(
        "mine43", (APACHE_MINE if WEB == "apache" else NGINX_MINE).replace("@NAME@", MINE)
    )

    # Tasks: one of an application, which reads its variable, and one of the server's.
    must(
        f"noust cron create greet43 \"/bin/sh -c 'echo ran as \\$(id -un) with [\\$GREETING]'\" "
        f"--schedule daily --app {REL}"
    )
    must(
        "noust cron create root43 \"/bin/sh -c 'echo ran as \\$(id -un) with [\\$GREETING]'\" "
        f"--schedule daily --user root --app {INP}"
    )
    must("noust cron create plain43 'touch /tmp/plain43' --schedule daily --user root")
    for unit in ("greet43", "root43", "plain43"):
        must(f"noust cron run {unit}; sleep 1")

    # Copies: one of each application, by hand and by its schedule.
    copies: dict[str, str] = {}
    for domain in (REL, INP, STAT, STACK, ADOPT):
        must(f"noust backup schedule create {domain} --schedule daily --retention-count 3")
    for domain in (REL, INP, WORK, STAT, STATIN, PHP, STACK, ADOPT, NEWER, RESTORED):
        extra = " --include-databases" if domain == ADOPT else ""
        must(f"noust backup create {domain} -m 'by 4.3.0'{extra}", timeout=600)
        copies[domain] = copy_ids(domain)[0]
    # One deleted and recovered as 4.3.0 lets it: made again, and its copy restored over it (the restore
    # alone brings the files and no application); and one deleted and made again, with nothing restored.
    must(f"noust delete {RESTORED} -f", timeout=300)
    create(RESTORED, "git://127.0.0.1/restored43", "-t nodejs --layout inplace")
    # From 4.4 the copy of the application before asks to be told where it goes.
    must(
        f"noust rollback {RESTORED} {copies[RESTORED]} || "
        f"noust backup restore {copies[RESTORED]} --target-domain {RESTORED} -f",
        timeout=600,
    )
    must(f"noust delete {NEWER} -f", timeout=300)
    create(NEWER, "git://127.0.0.1/newer43", "-t nodejs --layout inplace")

    # The console and its copies of itself, as a server has them.
    ok, _ = did("noust web enable >/root/web-enable.log 2>&1 && chmod 600 /root/web-enable.log")
    if not ok:
        raise run.HarnessError("noust web enable failed on 4.3.0")
    must("systemctl is-active noust-web nginx apache2 docker noust-monitor; true")
    return {"repos": repos, "copies": copies}


def psql(sql: str) -> str:
    """
    Run SQL in the adopted stack's database.

    Args:
        sql: The statement.

    Returns:
        What it answered.
    """
    return out(
        f"docker exec $(docker ps -q -f label=com.docker.compose.project={ADOPT_PROJECT} "
        f'-f label=com.docker.compose.service=db) psql -U shop -d shop -tA -c "{sql}"'
    )


def orders() -> str:
    """
    Count the rows of the adopted stack's database, which an empty volume would not have.

    Returns:
        The count, or the error.
    """
    return psql("SELECT count(*) FROM orders").strip()


def containers() -> str:
    """
    Name every container with its id and state, and every volume.

    Returns:
        One per line.
    """
    return out(
        "docker ps -a --format '{{.Names}} {{.ID}} {{.Status}}' | sort; docker volume ls -q | sort"
    )


def copy_ids(domain: str) -> list[str]:
    """
    List the copies Noust shows for an application, newest first.

    Args:
        domain: The application.

    Returns:
        Their ids.
    """
    text = out(f"noust backup list {domain} --json", timeout=60)
    try:
        listing = json.loads(text)
    except ValueError:
        return [f"unreadable: {text[-200:]}"]
    rows = (
        listing
        if isinstance(listing, list)
        else listing.get("backups") or listing.get("items") or []
    )
    return [str(row["id"]) for row in rows]


def update_package(found: Findings) -> str:
    """
    Publish the package under test and let apt install it.

    Args:
        found: Where the answers go.

    Returns:
        What apt printed.
    """
    packaged_release.publish(NAME, packaged_release.package_from("NOUST_IT_NEW_DEB"))
    watched = " ".join(f"{host}{path}" for host, path in PAGES if host + path != UNFOLLOWED)
    run.install_tools(run.Scenario(NAME))
    must(
        "rm -f /root/watch.log; systemd-run --unit harness-watch --collect /usr/bin/python3 "
        f"{run.CONTAINER_TOOLS}/watch_pages.py /root/watch.log 0.3 {watched}"
    )
    time.sleep(3)
    ok, said = did(UPGRADE, timeout=900)
    time.sleep(20)
    out("systemctl stop harness-watch")
    seen = out("cat /root/watch.log")
    (REPORT / "watch-package.txt").write_text(seen)
    cuts = [
        line for line in seen.splitlines() if "different=" in line and "different=0" not in line
    ]
    found.expect(
        not cuts and "different=0" in seen,
        "no page stopped answering while the package was updated",
        "\n".join(cuts) or seen[-300:],
    )
    (REPORT / "apt.txt").write_text(said)
    found.expect(ok, "apt updates the package", said if not ok else "")
    found.note(
        "the version installed", out("noust --version | head -1; dpkg -s noust | grep Status")
    )
    return said


def mend_the_link(found: Findings, state: dict[str, Any], baseline: dict[str, str]) -> None:
    """
    Do what ``noust health`` says about the operator's link, which leads to another account's folder.

    Args:
        found: Where the answers go.
        state: The state after the update, with what the health said.
        baseline: What each page answered on 4.3.0.
    """
    said = re.search(rf"run '(chown -h \S+ \S*{STATIN.split('.')[0]}\S+)'", state["health"])
    found.expect(said is not None, "noust health names the link no site follows and its command")
    if said:
        must(said.group(1))
        now = settled_pages(baseline, 20)[UNFOLLOWED]
        found.expect(
            now == baseline[UNFOLLOWED],
            f"{UNFOLLOWED} is served again after {said.group(1)}",
            now,
        )


def stacks_pass(found: Findings, when: str) -> None:
    """
    Ask the check in front of each stack's start.

    Args:
        found: Where the answers go.
        when: The moment.
    """
    for unit in ("stack43-test", "adopt43-test"):
        body = out(f"grep -E '^Exec|^Working|^Environment' /etc/systemd/system/{unit}.service")
        found.note(f"{when}: the unit of {unit}", body)
        gates = re.findall(r"^ExecStartPre=(.+)$", body, re.MULTILINE)
        for gate in gates:
            tree = re.search(r"^WorkingDirectory=-?(.+)$", body, re.MULTILINE)
            ok, said = did(f"cd {tree.group(1) if tree else '/'} && {gate.lstrip('-+!:')}")
            found.expect(ok, f"{when}: {unit} passes its start check", said)
        found.expect(bool(gates), f"{when}: {unit} has a start check")
    found.note(f"{when}: noust setup compose-gate", out("noust setup compose-gate --no-color"))


def reboot(found: Findings) -> None:
    """
    Reboot the machine: systemd stops and starts everything, and ``/run`` is empty again.

    Args:
        found: Where the answers go.
    """
    print("[reboot] docker restart")
    run.sh(["docker", "restart", "-t", "120", NAME], timeout=300)
    run.wait_for_systemd(NAME, timeout=240)
    found.note(
        "after the reboot: systemd",
        out("systemctl is-system-running; uptime -p; ls /run/noust-env"),
    )


def updates_and_back(found: Findings, seeded: dict[str, Any], baseline: dict[str, str]) -> None:
    """
    Update each application for the first time on the new version, and go back.

    Args:
        found: Where the answers go.
        seeded: What :func:`seed` left.
        baseline: What each page answered on 4.3.0.
    """
    ok, said = did(f"noust update {REL} -y --no-color", timeout=900)
    found.note(
        f"an update from git://127.0.0.1 with nothing set: exit {0 if ok else 1}", said[-900:]
    )
    must("noust config set security.allow_private_hosts 127.0.0.1 --list")
    for domain in UPDATED:
        repo = seeded["repos"][domain]
        change = {
            STAT: "sed -i 's/<body>/<body>second /' index.html",
            STATIN: "sed -i 's/<body>/<body>second /' index.html",
            STACK: "printf 'v2\\n' > VERSION",
            ADOPT: "printf 'v2\\n' > VERSION",
        }.get(domain, "echo 2 > VERSION")
        must(f"cd {repo} && {change} && git add -A && git commit -q -m second")
        ok, said = did(f"noust update {domain} -y --no-color", timeout=900)
        found.expect(ok, f"the first update of {domain}", said if not ok else "")
        time.sleep(3)
        now = pages()[f"{domain}/"]
        found.expect(
            now[:3] == "200" and now != baseline[f"{domain}/"], f"{domain} serves the update", now
        )
        # On releases the way back is the release 4.3.0 built; in place, the copy taken before.
        back = "releases rollback" if domain in (REL, WORK, STAT, PHP) else "rollback"
        ok, said = did(f"noust {back} {domain} </dev/null", timeout=900)
        if domain == STATIN and not ok:
            # The copy holds the operator's absolute link, which no restore takes, 4.3.0's either.
            found.note(f"going back {domain} to a copy with an absolute link in it", said[-900:])
            ok, said = back_without_the_link(repo)
        found.expect(ok, f"going back {domain}", said if not ok else "")
        time.sleep(3)
        now = pages()[f"{domain}/"]
        found.expect(now == baseline[f"{domain}/"], f"{domain} serves what it did", now)
        # And forward again, from what the way back left.
        ok, said = did(f"noust update {domain} -y --no-color", timeout=900)
        found.expect(ok, f"updating {domain} again after going back", said if not ok else "")
        time.sleep(3)
        now = pages()[f"{domain}/"]
        found.expect(
            now[:3] == "200" and now != baseline[f"{domain}/"],
            f"{domain} serves the update again",
            now,
        )
        if domain == ADOPT:
            found.expect(
                orders() == "2", "the adopted stack has its data after going back", orders()
            )
            found.note("the stacks after going back", containers())


def back_without_the_link(repo: str) -> tuple[bool, str]:
    """
    Go back in the static site that runs in place, to a copy taken without the operator's link.

    Args:
        repo: The site's repository.

    Returns:
        Whether it went back, and what was said.
    """
    must(f"rm /var/www/apps/{STATIN.replace('.', '-')}/ext")
    must(f"cd {repo} && git revert --no-edit HEAD && git log -1 --format=%h")
    must(f"noust update {STATIN} -y --no-color", timeout=900)
    must(f"noust backup create {STATIN} --description 'without the link'")
    copy = copy_ids(STATIN)[0]
    must(f"cd {repo} && git revert --no-edit HEAD && git log -1 --format=%h")
    must(f"noust update {STATIN} -y --no-color", timeout=900)
    return did(f"noust rollback {STATIN} {copy} </dev/null", timeout=900)


def copies(found: Findings, seeded: dict[str, Any]) -> None:
    """
    Ask whose the copies 4.3.0 made are.

    Args:
        found: Where the answers go.
        seeded: What :func:`seed` left.
    """
    for domain, copy in seeded["copies"].items():
        listed = copy_ids(domain)
        # A drill names both, the application and the copy, and changes nothing.
        ok, said = did(f"noust backup drill {domain} --backup {copy}", timeout=600)
        what = f"the copy 4.3.0 took of {domain} is of {domain}"
        if domain in (NEWER, RESTORED, STATIN):
            # Another application had the name when it was taken, or it holds an absolute link.
            found.note(f"{what}: exit 0 {ok}, listed {copy in listed}", said[-700:])
        else:
            found.expect(ok and copy in listed, what, said if not ok else f"{copy} in {listed}")


def back_to_the_old_copies(found: Findings, seeded: dict[str, Any]) -> None:
    """
    Go back to the copies 4.3.0 made, as an operator who needs one does.

    Args:
        found: Where the answers go.
        seeded: What :func:`seed` left.
    """
    for domain in (INP, ADOPT, STACK, RESTORED, NEWER):
        copy = seeded["copies"][domain]
        ok, said = did(f"noust rollback {domain} {copy} </dev/null", timeout=900)
        what = f"noust rollback {domain} to the copy 4.3.0 took"
        if domain in (NEWER, RESTORED):
            # An earlier application's: the server's administrator puts it where they say.
            way = f"noust backup restore {copy} --target-domain {domain}"
            found.expect(not ok and way in " ".join(said.split()), f"{what} says how", said[-900:])
            ok, said = did(f"{way} -f </dev/null", timeout=900)
            what = f"restoring into {domain} the copy 4.3.0 took"
        time.sleep(3)
        page = pages()[f"{domain}/"]
        found.expect(ok and page[:3] == "200", what, f"{page} {said if not ok else ''}")


def night(found: Findings) -> None:
    """
    Run the night's scheduled copies as their timers do, and restore one.

    Args:
        found: Where the answers go.
    """
    units = out(
        "systemctl list-unit-files --plain --no-legend 'noust-backup-*43*.service' | awk '{print $1}'"
    ).split()
    found.expect(len(units) >= 5, "the schedules are still there", " ".join(units))
    for unit in units:
        ok, said = did(f"systemctl start {unit}", timeout=900)
        if not ok:
            said += out(f"journalctl -u {unit} -n 40 --no-pager")
        found.expect(ok, f"the night's copy: {unit}", said if not ok else "")
    timers = out("systemctl list-timers --all --no-pager 'noust-*' | cat")
    found.note("the timers", timers)
    for name in ("greet43", "root43", "plain43"):
        ok, said = did(
            f"noust cron run {name}; sleep 3; journalctl -u noust-cron-{name} -n 6 --no-pager -o cat",
            timeout=60,
        )
        found.note(f"the task {name}: exit {0 if ok else 1}", said)
    psql("DROP TABLE orders")
    newest = copy_ids(ADOPT)[0]
    ok, said = did(f"noust backup restore {newest} -f", timeout=900)
    found.expect(ok, f"restoring the night's copy of {ADOPT} ({newest})", said if not ok else "")
    rows = ""
    for _ in range(30):
        rows = psql("SELECT count(*) FROM orders")
        if rows == "2":
            break
        time.sleep(2)
    found.expect(rows == "2", f"the database of {ADOPT} is back", rows)
    out("rm -f /var/www/apps/inp43-test/VERSION; systemctl restart inp43-test")
    newest = copy_ids(INP)[0]
    ok, said = did(f"noust backup restore {newest} -f", timeout=900)
    found.expect(ok, f"restoring the night's copy of {INP} ({newest})", said if not ok else "")


def reports(found: Findings, before: dict[str, Any], after: dict[str, Any], when: str) -> None:
    """
    Compare what ``noust health`` and ``noust setup doctor`` say with what they said on 4.3.0.

    Args:
        found: Where the answers go.
        before: The state on 4.3.0.
        after: The state to compare.
        when: The moment.
    """

    def plain(text: str) -> set[str]:
        return {re.sub(r"[\d.]+", "N", line.strip()) for line in text.splitlines() if line.strip()}

    for report in ("health", "doctor"):
        new = [
            line
            for line in after[report].splitlines()
            if line.strip() and re.sub(r"[\d.]+", "N", line.strip()) not in plain(before[report])
        ]
        found.note(
            f"{when}: what noust {report} says that it did not on 4.3.0",
            "\n".join(new) or "nothing",
        )


def copy_volume(source: str, target: str) -> None:
    """
    Copy the data of the server's own Docker, layers and their attributes included.

    Args:
        source: The volume.
        target: The copy, made again.
    """
    run.sh(["docker", "volume", "rm", "-f", target], timeout=60)
    run.sh(["docker", "volume", "create", "--label", run.RESOURCE_LABEL, target], timeout=30)
    run.sh(
        [
            *("docker", "run", "--rm", "--privileged", "--name", f"{NAME}-copy"),
            *("--label", run.RESOURCE_LABEL, "-v", f"{source}:/s:ro", "-v", f"{target}:/d"),
            *("--entrypoint", "cp", run.IMAGE_TAG, "-a", "/s/.", "/d/"),
        ],
        timeout=900,
    )


def keep_the_seeded() -> None:
    """Keep the stopped server as an image and a volume."""
    print(f"[kept] {KEPT_IMAGE} and {KEPT_VOLUME}")
    volume = run.sh(
        [
            *("docker", "inspect", NAME, "-f"),
            '{{range .Mounts}}{{if eq .Destination "/var/lib/docker"}}{{.Name}}{{end}}{{end}}',
        ]
    ).stdout.strip()
    run.sh(["docker", "stop", "-t", "120", NAME], timeout=300)
    run.sh(
        ["docker", "commit", "--change", f"LABEL {run.RESOURCE_LABEL}", NAME, KEPT_IMAGE],
        timeout=900,
    )
    copy_volume(volume, KEPT_VOLUME)


def start_from_the_seeded() -> None:
    """Start a server from what the seeding kept: 4.3.0 after a reboot."""
    run.remove_container(NAME)
    volume = f"{run.DOCKER_DATA_VOLUME}-{NAME}"
    copy_volume(KEPT_VOLUME, volume)
    run.IMAGE_TAG, run.DOCKER_DATA_VOLUME, before = (
        KEPT_IMAGE,
        volume,
        (
            run.IMAGE_TAG,
            run.DOCKER_DATA_VOLUME,
        ),
    )
    try:
        run.start_container(NAME)
    finally:
        run.IMAGE_TAG, run.DOCKER_DATA_VOLUME = before
    run.wait_for_systemd(NAME, timeout=240)


def run_upgrade_43_mode(*, keep: bool) -> int:
    """
    Update a 4.3.0 server with apt and ask everything of it.

    Args:
        keep: Leave the container running.

    Returns:
        1 when something was not as expected, else 0.
    """
    REPORT.mkdir(parents=True, exist_ok=True)
    found = Findings()
    try:
        if PHASE in ("all", "seed"):
            run.remove_container(NAME)
            start()
            seeded = seed(run.Scenario(NAME))
            KEPT_FACTS.parent.mkdir(exist_ok=True)
            KEPT_FACTS.write_text(json.dumps(seeded, indent=1))
        if PHASE == "seed":
            served = settled_pages()
            found.expect(
                all(value[:3] == "200" for value in served.values()),
                "4.3.0 serves every page",
                json.dumps(served),
            )
            moment("seeded")
            keep_the_seeded()
            keep = False
            return 1 if found.bad else 0
        if PHASE == "update":
            seeded = json.loads(KEPT_FACTS.read_text())
            start_from_the_seeded()
        found.note(
            "Docker",
            out("docker version --format '{{.Server.Version}}'; docker compose version --short"),
        )
        # 4.3.0 leaves the unit of a stack it deploys disabled, and its health names the command: a
        # server that has been restarted once has it enabled.
        found.note(
            "4.3.0: the unit of a stack it deployed, before the operator enables it",
            out("systemctl is-enabled stack43-test; systemctl enable --now stack43-test"),
        )
        count = out("noust list --json | grep -o '\"domain\":' | wc -l")
        found.expect(
            count == "10",
            f"4.3.0 lists its ten applications from {DB}",
            out("ls -la /var/lib/noust /root/.local/share/noust"),
        )
        size = out(f"stat -c %s {DB}")
        found.expect(size.isdigit() and int(size) > 0, f"the store is in {DB}", size)
        owners = out("stat -c '%U %n' /var/www/apps/*/current")
        found.expect(
            len(re.findall("^root ", owners, re.MULTILINE)) == 4,
            "4.3.0 left current to root",
            owners,
        )
        baseline = settled_pages()
        found.expect(
            all(value[:3] == "200" for value in baseline.values()),
            "4.3.0 serves every page",
            json.dumps(baseline),
        )
        (REPORT / "pages-4.3.0.json").write_text(json.dumps(baseline, indent=1))
        (REPORT / "seeded.json").write_text(json.dumps(seeded, indent=1))
        first = moment("on-4.3.0")

        update_package(found)
        consoles = ("noust-web", "noust-monitor")
        followed = {page: said for page, said in baseline.items() if page != UNFOLLOWED}
        state = compare(found, "after the package", first, followed, may_restart=consoles)
        stacks_pass(found, "after the package")
        mend_the_link(found, state, baseline)
        found.note("noust setup units again", out("noust setup units --no-color", timeout=300))
        state = compare(found, "after setup units", state, baseline, may_restart=consoles)
        out("systemctl restart noust-web; sleep 15")
        state = compare(found, "after the console starts", state, baseline, may_restart=consoles)
        reports(found, first, state, "updated")
        reboot(found)
        state = compare(found, "after the reboot", state, baseline, same_processes=False)
        reports(found, first, state, "rebooted")

        copies(found, seeded)
        updates_and_back(found, seeded, baseline)
        night(found)
        back_to_the_old_copies(found, seeded)
        time.sleep(10)
        last = moment("at-the-end")
        found.expect(not last["failed"], "at the end no unit fails", " ".join(last["failed"]))
        reports(found, first, last, "at the end")
    finally:
        found.save()
        if keep:
            print(f"[teardown] --keep given, leaving {NAME}")
        else:
            run.remove_container(NAME)
    print(f"\n[summary] {len(found.rows)} answers, {len(found.bad)} not as expected")
    for row in found.bad:
        print(f"  BAD {row['what']}")
    return 1 if found.bad else 0


__all__ = ["run_upgrade_43_mode"]
