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

from run import DEPLOY_TIMEOUT, Scenario, commit_to, make_node_repo, scenario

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
