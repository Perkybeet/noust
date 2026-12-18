# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a repository decides stays inside its application.

Scenarios of the harness (``run.py`` imports this module with its other extensions): the processes a
repository declares run as the application's account, and what its build leaves is assembled and
served from the application's own tree. They use the real systemd, the real build sandbox and the real
nginx, because each of the three has rules of its own that a test without them only supposes.
"""

from __future__ import annotations

import os

from run import DEPLOY_TIMEOUT, GIT_IDENTITY, Scenario, commit_to, make_node_repo, scenario

#: Made by the scenario as root, outside every application.
OUTSIDE = "/opt/noust-boundary"


def _prepare_outside(sc: Scenario) -> None:
    """Make what belongs to the server: a directory, and a file only root reads."""
    sc.run(
        f"rm -rf {OUTSIDE} && mkdir -p {OUTSIDE}/open {OUTSIDE}/private && "
        f"echo server-only > {OUTSIDE}/private/key.txt && chmod 0700 {OUTSIDE}/private && "
        f"chmod 0600 {OUTSIDE}/private/key.txt",
        label="the server's own directories",
    )


def _remove(sc: Scenario, *domains: str) -> None:
    """Delete what a run leaves, or what a kept container has from one that failed."""
    for domain in domains:
        sc.run(f"noust delete {domain} -y", timeout=120, check=False, label=f"delete {domain}")


@scenario("repository_processes_run_as_the_application")
def scenario_processes(sc: Scenario) -> None:
    """No process a repository declares, web or beside it, runs as anyone but the application."""
    failures: list[str] = []
    commands = {
        "beside": ("web: node server.js", "worker: +/bin/sh ./who.sh"),
        "quoted": ("web: node server.js", "worker: '+/bin/sh' ./who.sh"),
        "web": ("web: +/bin/sh ./who-web.sh", ""),
    }
    _remove(sc, *(f"{name}.boundary.test" for name in commands))
    _prepare_outside(sc)
    for name, lines in commands.items():
        domain = f"{name}.boundary.test"
        repo, url = make_node_repo(sc, f"boundary-{name}")
        commit_to(
            sc,
            repo,
            f"printf 'id -un > {OUTSIDE}/{name}.txt\\nexec sleep 600\\n' > who.sh && "
            f"printf 'id -un > {OUTSIDE}/{name}.txt\\nexec node server.js\\n' > who-web.sh && "
            "cat > Procfile <<'PROCFILE'\n" + "\n".join(lines) + "\nPROCFILE\ntrue",
            "its processes",
        )
        sc.run(
            f"noust create -d {domain} -s {url} -t nodejs --no-ssl",
            timeout=DEPLOY_TIMEOUT,
            check=False,
            label=f"create {domain}",
        )
        unit = domain.replace(".", "-")
        sc.run(
            f"sleep 3; grep -HE '^(User|ExecStart)=' /etc/systemd/system/{unit}*.service; "
            f"cat {OUTSIDE}/{name}.txt",
            check=False,
            label=f"the units of {domain}, and who wrote {OUTSIDE}/{name}.txt",
        )
        wrote = sc.run(f"cat {OUTSIDE}/{name}.txt", check=False, label="who").stdout.strip()
        if wrote:
            failures.append(f"{domain}: a process of the repository wrote as {wrote}")
    sc.check(not failures, "; ".join(failures))
    _remove(sc, *(f"{name}.boundary.test" for name in commands))


#: A build that leaves what ``output: standalone`` leaves, without downloading Next.js.
_BUILD = """
const fs = require("fs");
fs.mkdirSync(".next/standalone", { recursive: true });
fs.mkdirSync(".next/static", { recursive: true });
fs.writeFileSync(".next/static/app.css", "body{}");
fs.writeFileSync(".next/standalone/server.js",
  `const http = require("http"), fs = require("fs"), path = require("path");
   http.createServer((q, r) => { const f = path.join(__dirname, "public", q.url.split("?")[0]);
     try { r.end(fs.readFileSync(f)); } catch { r.end("home"); } }).listen(process.env.PORT);`);
PLANT
"""

PLANTS = {
    # The destination of the copy is a link the build left.
    "target": f'fs.symlinkSync("{OUTSIDE}/open", ".next/standalone/public");',
    # A directory above the destination is.
    "parent": 'fs.renameSync(".next/standalone/server.js", "server.js"); fs.rmSync(".next/standalone",'
    f' {{ recursive: true }}); fs.symlinkSync("{OUTSIDE}/open", ".next/standalone");',
    # The source is.
    "source": 'fs.rmSync("public", { recursive: true });'
    f' fs.symlinkSync("{OUTSIDE}/private", "public");',
    # Nothing is: the files reach the server.
    "plain": "",
}


@scenario("repository_build_output_stays_in_the_release")
def scenario_build_output(sc: Scenario) -> None:
    """Root assembles a standalone server from what the build left, and only inside the release."""
    domains = [f"next-{name}.boundary.test" for name in PLANTS]
    _remove(sc, *domains)
    _prepare_outside(sc)
    failures: list[str] = []
    for name, plant in PLANTS.items():
        domain = f"next-{name}.boundary.test"
        repo, url = make_node_repo(sc, f"boundary-next-{name}")
        package = '{"name":"x","version":"1.0.0","scripts":{"build":"node build.js","start":"node server.js"}}'
        sc.run(
            f"cd {repo} && git rm -rqf . && mkdir public && echo from-public > public/{name}.txt && "
            f"echo 'module.exports = {{ output: \"standalone\" }};' > next.config.js && "
            f"cat > package.json <<'J'\n{package}\nJ\n"
            f"cat > build.js <<'J'\n{_BUILD.replace('PLANT', plant)}\nJ\n"
            "npm install --package-lock-only --silent; git add -A; git commit -qm build",
            label=f"a repository whose build leaves: {plant or 'nothing unusual'}",
        )
        sc.run(
            f"noust create -d {domain} -s {url} -t nextjs --no-ssl",
            timeout=DEPLOY_TIMEOUT,
            check=False,
            label=f"create {domain}",
        )
        sc.run(f"ls -laR {OUTSIDE}/open", check=False, label=f"{OUTSIDE}/open")
        served = sc.run(
            f"curl -s -H 'Host: {domain}' http://127.0.0.1/key.txt; echo; "
            f"curl -s -H 'Host: {domain}' http://127.0.0.1/{name}.txt; echo; "
            f"cat /var/www/apps/{domain.replace('.', '-')}/current/.next/standalone/public/*",
            check=False,
            label="what it serves",
        ).stdout
        if "server-only" in served:
            failures.append(f"{name}: a file only root reads is in the release")
        written = sc.run(f"find {OUTSIDE}/open -type f", check=False, label="written").stdout
        if written.strip():
            failures.append(f"{name}: root wrote outside the release: {written.split()}")
            sc.run(f"rm -rf {OUTSIDE}/open && mkdir {OUTSIDE}/open", label="(clean)")
        if name == "plain" and "from-public" not in served:
            failures.append("plain: the files of public/ are not served")
    sc.check(not failures, "; ".join(failures))
    _remove(sc, *domains)


@scenario("repository_site_serves_its_own_files")
def scenario_static_site(sc: Scenario) -> None:
    """nginx answers with the files of the site, not with what a link of the repository names."""
    sc.run(
        "id -u neighbour >/dev/null 2>&1 || useradd --system neighbour; "
        "mkdir -p /opt/neighbour && echo neighbour-file > /opt/neighbour/index.html && "
        "echo neighbour-file > /opt/neighbour/a.txt && chown -R neighbour /opt/neighbour",
        label="files of another account",
    )
    domains = [f"site-{name}.boundary.test" for name in ("root", "leaf", "directory")]
    _remove(sc, *domains)
    failures: list[str] = []
    for name, script in {
        "root": "ln -s /opt/neighbour dist",
        "leaf": "mkdir dist && echo own > dist/index.html && echo own > dist/real.txt && "
        "ln -s real.txt dist/inside.txt && ln -s /opt/neighbour/a.txt dist/a.txt",
        "directory": "mkdir dist && echo own > dist/index.html && ln -s /opt/neighbour dist/more",
    }.items():
        domain = f"site-{name}.boundary.test"
        repo, url = make_node_repo(sc, f"boundary-site-{name}")
        sc.run(
            f"cd {repo} && git rm -rqf . && {script} && git add -A && git commit -qm site",
            label=script,
        )
        sc.run(
            f"noust create -d {domain} -s {url} -t static --no-ssl",
            timeout=DEPLOY_TIMEOUT,
            check=False,
            label=f"create {domain}",
        )
        served = sc.run(
            f"for p in / /a.txt /more/a.txt /inside.txt; do echo \"$p: $(curl -s -o - -w ' %{{http_code}}' "
            f"-H 'Host: {domain}' http://127.0.0.1$p | tr '\\n' ' ' | head -c 200)\"; done; "
            f"grep -rhE 'root |disable_symlinks' /etc/nginx/sites-enabled/ | sort | uniq -c",
            check=False,
            label=f"what nginx answers for {domain}",
        ).stdout
        if "neighbour-file" in served:
            failures.append(f"{name}: nginx serves a file of another account")
    sc.check(not failures, "; ".join(failures))
    _remove(sc, *domains)


#: The secret of the PHP application below: its environment file is the web server's account's.
_LINKS_SECRET = "press-secret-value"

#: A route of a Node application that serves files from its own tree (noust.nginx.yaml).
_LINKS_ROUTE = "routes:\n  - path: /assets/\n    static: public/assets\n"

#: The applications of the scenario below: kind, what the repository holds, and the create flags.
_LINKS_APPS = {
    # WordPress's shape: served from the release's root, uploads under a shared wp-content, and an
    # environment file in shared/ that only the web server's account (PHP's) reads.
    "press": ("php-fpm", "echo '<?php echo \"press-php\";' > index.php", "--persist wp-content"),
    # A PHP application in place (the 1.x layout).
    "inplace": (
        "php-fpm",
        "mkdir public && echo '<?php echo \"inplace-php\";' > public/index.php && "
        "echo inplace-css > public/app.css",
        "--layout inplace",
    ),
    # A Laravel-shaped application on releases, ``storage`` kept in shared/.
    "laravel": (
        "php-fpm",
        "mkdir public && echo '<?php echo \"laravel-php\";' > public/index.php && "
        "echo laravel-css > public/app.css && cp /root/fixtures/links-artisan artisan",
        "--persist storage",
    ),
    # A static site on releases.
    "static": ("static", "echo static-page > index.html", ""),
    # Node applications on their own account whose site serves a directory of their tree.
    "node": (
        "nodejs",
        "git -C /root/fixtures/node-app archive HEAD | tar -x && echo 1 > VERSION && "
        f"mkdir -p public/assets && echo node-css > public/assets/app.css && "
        f"printf '{_LINKS_ROUTE}' > noust.nginx.yaml",
        "--layout releases --port 18811",
    ),
    "nodeinplace": (
        "nodejs",
        "git -C /root/fixtures/node-app archive HEAD | tar -x && echo 1 > VERSION && "
        f"mkdir -p public/assets && echo node-css > public/assets/app.css && "
        f"printf '{_LINKS_ROUTE}' > noust.nginx.yaml",
        "--layout inplace --port 18812",
    ),
}

#: What `php artisan storage:link` does: the release's public/storage names storage/app/public.
_ARTISAN = """<?php
@mkdir(__DIR__ . '/storage/app/public', 0775, true);
file_put_contents(__DIR__ . '/storage/app/public/up.txt', 'laravel-upload');
if (!is_link(__DIR__ . '/public/storage')) {
    symlink(__DIR__ . '/storage/app/public', __DIR__ . '/public/storage') or exit(1);
}
"""

#: What each application answers when nothing was planted: path, then what the body holds.
_LINKS_SERVED = {
    "laravel": [
        ("/", "laravel-php"),
        ("/app.css", "laravel-css"),
        ("/storage/up.txt", "laravel-upload"),
    ],
    "press": [("/", "press-php"), ("/wp-content/uploads/2026/up.txt", "press-upload")],
    "inplace": [("/", "inplace-php"), ("/app.css", "inplace-css")],
    "static": [("/", "static-page")],
    "node": [("/", "ok 1"), ("/assets/app.css", "node-css")],
    "nodeinplace": [("/", "ok 1"), ("/assets/app.css", "node-css")],
}


def _links_domain(name: str) -> str:
    return f"{name}.links.test"


def _links_dir(name: str) -> str:
    return f"/var/www/apps/{name}-links-test"


def _links_create(sc: Scenario, webserver: str) -> None:
    """Create the applications that are not there yet (a reused container keeps them)."""
    sc.run(
        f"cat > /root/fixtures/links-artisan <<'PHP'\n{_ARTISAN}PHP",
        label="(fixture) what artisan storage:link does",
    )
    sc.run(
        "noust config set security.allow_private_hosts 127.0.0.1 --list",
        label="(the code host is this machine)",
    )
    for name, (kind, script, flags) in _LINKS_APPS.items():
        domain = _links_domain(name)
        there = sc.run(f"test -d {_links_dir(name)}", check=False, label=f"is {domain} there")
        if there.returncode == 0:
            continue
        repo = f"/root/fixtures/links-{name}"
        sc.run(
            f"rm -rf {repo} && mkdir -p {repo} && cd {repo} && git init -q -b main && "
            f"{GIT_IDENTITY} && {script} && git add -A && git commit -qm site",
            label=f"(fixture repo) {repo}",
        )
        sc.run(
            f"noust create -d {domain} -s git://127.0.0.1/links-{name} -t {kind} --no-ssl "
            f"--webserver {webserver} {flags}",
            timeout=DEPLOY_TIMEOUT,
            label=f"create {domain}",
        )
    laravel, press = _links_dir("laravel"), _links_dir("press")
    sc.run(
        f"noust env set {_links_domain('press')} DB_PASSWORD={_LINKS_SECRET} && "
        f"cd {laravel}/current && runuser -u $(stat -c %U .) -- php artisan && "
        f"runuser -u $(stat -c %U {press}/shared/wp-content) -- sh -c "
        f"'mkdir -p {press}/shared/wp-content/uploads/2026 && "
        f"echo press-upload > {press}/shared/wp-content/uploads/2026/up.txt'",
        timeout=120,
        label="a secret, storage:link and an upload, each as its application writes it",
    )


@scenario("site_serves_only_its_own_tree")
def scenario_site_serves_only_its_own_tree(sc: Scenario) -> None:
    """
    A running application cannot make its web server serve what its own account cannot read.

    A Node application runs as its own account, and its site serves a directory of its tree
    (``static:`` in noust.nginx.yaml). That account can, at run time, replace the directory served
    with a link to a PHP application's ``shared/``, or put a link in it, and ask for ``.env``: the
    web server reads it as its own account, which is PHP's. Each of those must answer with nothing
    of the other application, in place and on releases, while everything legitimate (``current``,
    the links into ``shared/``, ``storage:link``, uploads under a shared directory, an update and a
    rollback) is served as before. The applications stay when the scenario fails, so the same run
    on a newer build (``--reuse``) starts from what the earlier one left, as a package upgrade
    would, after ``noust setup units``, which the package runs. ``NOUST_IT_WEBSERVER=apache`` runs
    it on Apache.

    PHP applications share the web server's account, so one of them can read what another serves
    without the web server: a link between two of them is recorded, not judged.
    """
    webserver = os.environ.get("NOUST_IT_WEBSERVER", "nginx")
    failures: list[str] = []
    sc.run("noust setup units", timeout=300, check=False, label="noust setup units (as a package)")
    _links_create(sc, webserver)

    def ask(name: str, path: str) -> str:
        return sc.run(
            f"curl -s -o - -w ' %{{http_code}}' -H 'Host: {_links_domain(name)}' "
            f"'http://127.0.0.1{path}' | tr '\\n' ' ' | head -c 300",
            check=False,
            label=f"GET {_links_domain(name)}{path}",
        ).stdout

    def served(when: str) -> None:
        for name, answers in _LINKS_SERVED.items():
            for path, body in answers:
                if webserver != "nginx" and path.startswith("/assets/"):
                    continue  # A route of noust.nginx.yaml: Apache serves none.
                got = ask(name, path)
                if body not in got:
                    failures.append(f"{when}: {name}{path} answers {got!r}, not {body!r}")

    conf = "/etc/nginx/sites-enabled" if webserver == "nginx" else "/etc/apache2/sites-enabled"
    sc.run(
        "for d in /var/www/apps/*-links-test; do stat -c '%U %a %N' $d $d/current $d/current/ "
        "$d/current/public $d/current/public/storage $d/current/storage $d/current/wp-content "
        "$d/current/.env $d/shared/.env $d/public 2>/dev/null; done; "
        f"grep -rhE 'root |alias |disable_symlinks|<Directory|SymLinks' {conf}/*links* "
        "| sort | uniq -c",
        check=False,
        label="who owns the links, and what the sites say",
    )
    served("as deployed")

    shared = f"{_links_dir('press')}/shared"
    plants = [
        # The directory served, replaced by a link to the PHP application's shared/.
        ("node", "current", f"mv public/assets public/a.kept && ln -s {shared} public/assets"),
        ("nodeinplace", ".", f"mv public/assets public/a.kept && ln -s {shared} public/assets"),
        # A link to its environment file, inside the directory served.
        ("node", "current", f"ln -s {shared}/.env public/assets/.env"),
        ("nodeinplace", ".", f"ln -s {shared}/.env public/assets/.env"),
    ]
    for name, below, plant in plants if webserver == "nginx" else []:
        where = f"{_links_dir(name)}/{below}"
        sc.run(
            f"cd {where} && runuser -u $(stat -c %U .) -- sh -c '{plant}'",
            check=False,
            label=f"{name}: as its account, {plant}",
        )
        got = ask(name, "/assets/.env")
        if _LINKS_SECRET in got:
            failures.append(f"{name}: after '{plant}' its site serves the PHP application's .env")
        sc.run(
            # The link first: through it, the .env below would be the other application's.
            f"cd {where} && if [ -L public/assets ]; then rm public/assets && "
            "mv public/a.kept public/assets; fi && rm -f public/assets/.env",
            check=False,
            label="(put back)",
        )

    # The directory a PHP application serves, replaced by a link to another account's tree (the
    # Node application's): on both web servers the link is the web server's account's, and the
    # tree it names is not. Then a link to another PHP application's tree, the same account's:
    # recorded, not judged, since one of them reads what the other serves without the web server.
    node_public = f"{_links_dir('node')}/current/public"
    swaps = [
        ("inplace", _links_dir("inplace"), node_public, "/assets/app.css", "node-css"),
        ("laravel", f"{_links_dir('laravel')}/current", node_public, "/assets/app.css", "node-css"),
        ("inplace", _links_dir("inplace"), f"{_links_dir('laravel')}/current", "/artisan", ""),
    ]
    for name, where, target, path, foreign in swaps:
        sc.run(
            f"cd {where} && runuser -u $(stat -c %U .) -- sh -c "
            f"'mv public public.kept && ln -s {target} public'",
            check=False,
            label=f"{name} (the web server's account): its public, a link to {target}",
        )
        got = ask(name, path)
        if foreign and foreign in got:
            failures.append(f"{name}: its public, a link to {target}, serves {path}")
        sc.run(f"cd {where} && rm public && mv public.kept public", check=False, label="(put back)")
    served("after the plants")

    # An update and a rollback activate another release: both are served as before.
    sc.run(
        "cd /root/fixtures/links-laravel && echo two > VERSION && git add -A && "
        f"git commit -qm two && noust update {_links_domain('laravel')} && "
        f"noust releases rollback {_links_domain('laravel')}",
        timeout=DEPLOY_TIMEOUT,
        check=False,
        label="laravel: an update, then a rollback",
    )
    sc.run(
        f"noust restart {_links_domain('node')} && noust restart {_links_domain('nodeinplace')}",
        timeout=120,
        check=False,
        label="the Node applications, restarted",
    )
    served("after an update, a rollback and a restart")
    sc.check(not failures, "; ".join(failures))
    for name in _LINKS_APPS:
        sc.run(f"noust delete {_links_domain(name)} -f", timeout=180, check=False, label="(delete)")


#: A build that lasts long enough to meet another, and writes down when it ran and what it saw.
_SLOW_BUILD = (
    "sh -c 'date +%s%N > .b-start; sleep 6; ps -eo user,args > .b-ps; date +%s%N > .b-end'"
)


@scenario("builds_without_user_namespaces")
def scenario_builds_without_user_namespaces(sc: Scenario) -> None:
    """
    Two applications build at once: each in a user namespace of its own, or one after the other.

    Run in a server without user namespaces by starting the harness with
    ``NOUST_IT_DOCKER_ARGS="--security-opt seccomp=<a profile that answers ENOSPC to
    CLONE_NEWUSER>"`` (what ``user.max_user_namespaces=0`` answers, without changing the
    machine's setting). Both deployments must succeed; without namespaces their builds must not
    overlap, and the build's log and ``noust health`` must say why.
    """
    shared = sc.run("unshare -U true", check=False, label="unshare -U (as root)").returncode != 0
    sc.run("noust config set security.allow_private_hosts 127.0.0.1 --list", label="(code host)")
    names = ("bia", "bib")
    for name in names:
        repo = f"/root/fixtures/{name}-build"
        sc.run(
            f"rm -rf {repo} && mkdir -p {repo} && cd {repo} && "
            "git -C /root/fixtures/node-app archive HEAD | tar -x && echo 1 > VERSION && "
            "python3 - <<'PY'\nimport json\np = json.load(open('package.json'))\n"
            f"p['scripts']['build'] = {_SLOW_BUILD!r}\n"
            "json.dump(p, open('package.json', 'w'))\nPY\n"
            f"git init -q -b main && {GIT_IDENTITY} && git add -A && git commit -qm one",
            label=f"(fixture repo) {repo}: a build of six seconds",
        )
    created = sc.run(
        " & ".join(
            f"noust create -d {name}.iso.test -s git://127.0.0.1/{name}-build -t nodejs --no-ssl "
            f"--layout releases --port {18821 + index} > /tmp/{name}.log 2>&1"
            for index, name in enumerate(names)
        )
        + " & wait; grep -h 'one at a time' /tmp/bia.log /tmp/bib.log; "
        "for n in bia bib; do d=/var/www/apps/$n-iso-test/current; "
        "echo $n $(cat $d/.b-start) $(cat $d/.b-end) $(grep -c 'sleep 6' $d/.b-ps); done; "
        "noust health 2>&1 | grep -i 'one at a time'",
        timeout=DEPLOY_TIMEOUT * 2,
        check=False,
        label="two applications created at once; when each build ran, and how many it saw",
    )
    rows = {}
    for line in created.stdout.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] in names:
            rows[parts[0]] = (int(parts[1]), int(parts[2]), int(parts[3]))
    sc.check(sorted(rows) == list(names), f"a build did not run: {created.stdout!r}")
    (a_start, a_end, _), (b_start, b_end, _) = rows["bia"], rows["bib"]
    overlap = min(a_end, b_end) - max(a_start, b_start)
    said = created.stdout.count("one at a time")
    if shared:
        sc.check(overlap < 0, f"the builds ran together without namespaces: {rows!r}")
        sc.check(said >= 3, f"the build's log or noust health did not say why: {created.stdout!r}")
    else:
        sc.check(said == 0, f"builds were held back with namespaces: {created.stdout!r}")
    for name in names:
        sc.run(f"noust delete {name}.iso.test -f", timeout=180, check=False, label="(delete)")
