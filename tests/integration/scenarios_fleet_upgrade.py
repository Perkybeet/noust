# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A fleet of the previous release that updates one half at a time, with nobody on the server.

``python tests/integration/run.py --fleet-upgrade`` enrolls a server that runs the released package in
a central that runs the released container image, the way a NAS does it: a hub with a volume, read-only
and without capabilities. After the enrollment the server's sshd accepts the central's account and
nobody else, so what is lost through the central is lost. Then, by the central's own actions, the
server updates to this tree and, later, the central's image is replaced over its volume. Around every
step the same questions are asked and the answers compared:

- the **work**: an application created, updated and rolled back, a copy taken and collected through the
  tunnel, a setting and a channel of the fleet, a variable changed, the event stream, the logs, and the
  terminals of an application and of the server, over the real SSH tunnel;
- the **surface**: every GET of the released API, and every operation that can be asked with nothing to
  act on, as an administrator, as an operator and as somebody who only reads: what was answered before
  and is refused after shows by itself;
- the **wire**: every request that reached the server's console and how it was answered, from the
  loopback, so the calls a central makes of its own are seen too.

``NOUST_IT_ORDER`` says which half goes first: ``node`` (the default) or ``central``. The packages and
the images come from the environment: ``NOUST_IT_OLD_DEB`` and ``NOUST_IT_NEW_DEB``
(:mod:`packaged_release`), ``NOUST_IT_OLD_CENTRAL`` and ``NOUST_IT_NEW_CENTRAL`` (images). The
reports are written to ``NOUST_IT_REPORT`` (a directory).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import fleet_run as fr
import packaged_release
import run

NETWORK = f"{run.RESOURCE_PREFIX}-fleetup-net"
NODE = f"{run.RESOURCE_PREFIX}-fleetup-node"
CENTRAL = f"{run.RESOURCE_PREFIX}-fleetup-central"
VOLUME = f"{run.RESOURCE_PREFIX}-fleetup-central-data"
BASE = f"https://127.0.0.1:{fr.CENTRAL_PORT}"
PROXY = f"/api/nodes/{fr.NODE_NAME_ID}/api"
TOOLS = run.INTEGRATION_DIR / "tools"
REPORT = Path(os.environ.get("NOUST_IT_REPORT", str(run.INTEGRATION_DIR / ".build" / "report")))

NODE_APP = "shop.test"
SITE_APP = fr.STATIC_DOMAIN
SINK_PORT = 18099
#: A container of the server's own, whose log is followed.
SIDECAR = "sidecar"

#: Every permission a path of the API may need a value for: a name that is nobody's, so an operation
#: asked with it is judged (may this person?) and then finds nothing to act on.
NOBODY = "nope"


class Report:
    """What each question was answered, moment by moment."""

    def __init__(self) -> None:
        self.moments: dict[str, dict[str, dict[str, Any]]] = {}
        self.failures: list[str] = []

    def step(self, moment: str, name: str, ask: Callable[[], Any]) -> Any:
        """
        Ask one question and keep the answer; a failure is an answer too.

        Args:
            moment: When.
            name: The question.
            ask: Asks it; what it returns is kept.

        Returns:
            What it returned, or None when it failed.
        """
        began = time.monotonic()
        said: Any = None
        try:
            said = ask()
            verdict = "PASS"
        except (AssertionError, run.HarnessError, fr.HarnessError) as exc:
            verdict, said = "FAIL", str(exc)[:1500]
        except Exception as exc:
            verdict, said = "FAIL", f"the step itself raised {type(exc).__name__}: {exc}"
            traceback.print_exc(file=sys.stdout)
        took = time.monotonic() - began
        self.moments.setdefault(moment, {})[name] = {"verdict": verdict, "said": said}
        print(f"{verdict}: [{moment}] {name} ({took:.1f}s): {json.dumps(said)[:600]}", flush=True)
        if verdict == "FAIL":
            self.failures.append(f"[{moment}] {name}")
            return None
        return said


class Fleet:
    """The central and the server, and what the questions need of both."""

    def __init__(self) -> None:
        self.env: Any = None
        self.tokens: dict[str, str] = {}
        self.shop_repo = ""
        self.port = 0

    # ------------------------------------------------------------------ calls

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        who: str = "boss",
        expect: tuple[int, ...] = (200, 201, 202),
        max_time: int = 60,
    ) -> Any:
        """
        Ask the central something as one of its people.

        Args:
            method: The method.
            path: The path on the central.
            body: The body, or None.
            who: Whose token.
            expect: The statuses that are an answer.
            max_time: Seconds.

        Returns:
            The body.
        """
        status, parsed, raw = fr.api_call(
            CENTRAL,
            method,
            f"{BASE}{path}",
            token=self.tokens[who],
            json_body=body,
            max_time=max_time,
        )
        if status not in expect:
            raise AssertionError(f"{method} {path} as {who}: {status} {raw[:700]}")
        return parsed

    def job(self, answer: Any, timeout: int = 420) -> dict[str, Any]:
        """
        Follow a job of the server through the central until it ends well.

        Args:
            answer: What queued it.
            timeout: Seconds.

        Returns:
            The job.
        """
        # A deployment answers for each replica of the application; the others with one job.
        job_id = answer.get("job_id") or answer["results"][0]["job_id"]
        deadline = time.monotonic() + timeout
        last: Any = {}
        while time.monotonic() < deadline:
            last = self.call("GET", f"{PROXY}/jobs/{job_id}")
            if last.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(2)
        if last.get("status") != "completed":
            raise AssertionError(f"the job {job_id} is {last.get('status')}: {str(last)[-900:]}")
        return dict(last)

    def fleet_job(self, job_id: str, timeout: int = 1200) -> dict[str, Any]:
        """
        Follow a job of the fleet until it ends.

        Args:
            job_id: The job.
            timeout: Seconds.

        Returns:
            The job.
        """
        deadline = time.monotonic() + timeout
        last: Any = {}
        while time.monotonic() < deadline:
            last = self.call("GET", f"/api/fleet/jobs/{job_id}")
            if last.get("status") not in ("running", "queued"):
                return dict(last)
            time.sleep(3)
        raise AssertionError(f"the fleet job {job_id} did not end: {str(last)[:900]}")

    def socket(self, path: str, **asked: Any) -> dict[str, Any]:
        """
        Open a WebSocket of the server through the central.

        Args:
            path: The path after ``/ws/nodes/<node>``.
            asked: ``who``, ``send``, ``until``, ``bye`` and ``seconds``.

        Returns:
            What the probe saw.
        """
        who = asked.pop("who", "boss")
        payload = {
            "url": f"wss://127.0.0.1:{fr.CENTRAL_PORT}/ws/nodes/{fr.NODE_NAME_ID}{path}",
            "token": self.tokens[who],
            **asked,
        }
        return dict(json.loads(in_central("ws_probe.py", payload, timeout=90)))

    def page(self, domain: str) -> str:
        """
        Args:
            domain: An application's domain.

        Returns:
            What the server's web server answers on it.
        """
        return str(
            run.docker_exec(
                NODE, f"curl -sS -m 10 -H 'Host: {domain}' http://127.0.0.1/", check=False
            ).stdout.strip()
        )


def in_central(tool: str, payload: Any, *, timeout: int = 600) -> str:
    """
    Run one of the harness's own tools inside the central, with its input on standard input.

    Args:
        tool: The file under ``tools/``.
        payload: Its input.
        timeout: Seconds.

    Returns:
        What it printed.
    """
    proc = subprocess.run(
        ["docker", "exec", "-i", CENTRAL, "python3", "-c", (TOOLS / tool).read_text("utf-8")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise run.HarnessError(f"{tool} failed: {proc.stderr[-800:]}")
    return proc.stdout


# ---------------------------------------------------------------------------- setup


def start_central(image: str) -> None:
    """
    Start the central's image over its volume as ``docker-compose.yaml`` does, replacing the one there.

    Args:
        image: The image.
    """
    run.sh(["docker", "rm", "-f", CENTRAL], timeout=60, check=False)
    print(f"[setup] starting the central from {image}")
    run.sh(
        [
            *("docker", "run", "-d", "--name", CENTRAL, "--label", run.RESOURCE_LABEL),
            *("--network", NETWORK, "-v", f"{VOLUME}:/data", "--read-only"),
            *("--tmpfs", "/tmp:size=16m,mode=1777", "--cap-drop", "ALL", "--memory", "1g"),
            *("--security-opt", "no-new-privileges:true", image),
        ],
        timeout=60,
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status, _body, _raw = fr.api_call(CENTRAL, "GET", f"{BASE}/health", max_time=5)
        if status == 200:
            return
        time.sleep(1)
    logs = run.sh(["docker", "logs", "--tail", "40", CENTRAL], check=False)
    raise run.HarnessError(
        f"the central never answered: {logs.stdout[-1500:]}{logs.stderr[-1500:]}"
    )


def set_up(fleet: Fleet) -> None:
    """
    Install the released package and image, enroll the server and leave it as production has it.

    Args:
        fleet: The fleet.
    """
    fr.CENTRAL_NAME, fr.NODE_NAME = CENTRAL, NODE
    tear_down()
    run.sh(["docker", "network", "create", "--label", run.RESOURCE_LABEL, NETWORK], timeout=30)
    run.start_container(NODE)
    run.sh(["docker", "network", "connect", NETWORK, NODE], timeout=30)
    run.wait_for_systemd(NODE)
    run.prepare_inner_docker(NODE)
    packaged_release.install_released(NODE)
    run.install_fixtures(NODE)
    run.pull_images(run.Scenario(container=NODE), run.COMPOSE_BASE_IMAGE)
    run.docker_exec(
        NODE,
        f"docker run -d --name {SIDECAR} {run.COMPOSE_BASE_IMAGE} "
        "python -u -c 'import time\nwhile True: print(1); time.sleep(1)'",
    )
    node = run.Scenario(container=NODE)
    fleet.shop_repo, _url = run.make_node_repo(node, "shop")
    run.docker_exec(NODE, "ssh-keygen -A; systemctl enable --now ssh", timeout=30)

    run.sh(["docker", "volume", "create", "--label", run.RESOURCE_LABEL, VOLUME], timeout=30)
    start_central(os.environ.get("NOUST_IT_OLD_CENTRAL", "ghcr.io/perkybeet/noust:4.3.0"))
    logs = run.sh(["docker", "logs", CENTRAL], timeout=30)
    master = re.search(r"Access Token:\s*(\S+)", logs.stdout + logs.stderr)
    if master is None:
        raise run.HarnessError("the central's first start says no access token")
    enrolled = run.docker_exec(CENTRAL, "noust 2fa enroll", timeout=60)
    secret = re.search(r"Secret:\s*([A-Z2-7]+)", enrolled.stdout)
    if secret is None:
        raise run.HarnessError("no secret in 'noust 2fa enroll'")
    run.docker_exec(CENTRAL, f"noust 2fa confirm {fr.totp_code(secret.group(1))}", timeout=60)
    fleet.tokens["master"] = master.group(1)
    fleet.env = fr.FleetEnv(
        central=run.Scenario(container=CENTRAL),
        node=node,
        wheel=Path("/dev/null"),
        master_token=master.group(1),
        totp_secret=secret.group(1),
        node_ssh_target=f"{fr.TUNNEL_USER}@{NODE}",
        central_secrets_root="/data/secrets",
    )
    fr.enroll_node(fleet.env)
    fleet.port = fleet.env.node_console_port

    # As production has it: the central may reach the host, and nobody else gets in by SSH.
    run.docker_exec(NODE, "noust fleet access --level admin --host-access on", timeout=60)
    run.docker_exec(
        NODE,
        f"echo 'AllowUsers {fr.TUNNEL_USER}' > /etc/ssh/sshd_config.d/00-only-the-central.conf && "
        "sshd -t && systemctl reload ssh",
        timeout=30,
    )
    run.docker_exec(NODE, "noust config set terminal.server.enabled true", timeout=60, check=False)

    # The people of the central. Its accounts, not the master token, are what works a fleet.
    for name, role in (("boss", "admin"), ("oper", "operator"), ("reader", "viewer")):
        fr.run_stdin(
            fleet.env.central,
            f"noust user create {name} --role {role} --stdin",
            fr.ROLES_PASSWORD + "\n",
        )
        flags = " --elevated" if name == "boss" else ""
        made = run.docker_exec(
            CENTRAL,
            f"noust token create {name}-token --scope admin --owner {name}{flags}",
            timeout=60,
        )
        token = re.search(r"Token:\s*(\S+)", made.stdout)
        if token is None:
            raise run.HarnessError(f"no token for {name}: {made.stderr}")
        fleet.tokens[name] = token.group(1)

    # What reaches the server's console, from its own loopback; and a receiver for a channel.
    run.sh(["docker", "cp", str(TOOLS / "loopback_tap.py"), f"{NODE}:/root/tap.py"], timeout=30)
    run.docker_exec(
        NODE,
        f"systemd-run --quiet --unit=tap /usr/bin/python3 /root/tap.py {fleet.port} /root/tap.jsonl; "
        "mkdir -p /srv/sink && systemd-run --quiet --unit=sink /usr/bin/python3 -c "
        "'import http.server as h\n"
        "class H(h.BaseHTTPRequestHandler):\n"
        "    def do_POST(self):\n"
        '        body = self.rfile.read(int(self.headers.get("content-length", 0)))\n'
        '        open("/srv/sink/said", "ab").write(body + b"\\n")\n'
        "        self.send_response(200); self.end_headers()\n"
        f'h.HTTPServer(("127.0.0.1", {SINK_PORT}), H).serve_forever()\'',
        timeout=30,
    )
    for name in (
        "notifications.enabled true",
        "notifications.allow_private_hosts 127.0.0.1 --list",
    ):
        run.docker_exec(NODE, f"noust config set {name}", timeout=60)


def tear_down() -> None:
    """Remove what this mode makes, by its names and nothing else."""
    run.remove_container(NODE)
    run.sh(["docker", "rm", "-f", CENTRAL], timeout=60, check=False)
    run.sh(["docker", "volume", "rm", "-f", VOLUME], timeout=60, check=False)
    run.sh(["docker", "network", "rm", NETWORK], timeout=60, check=False)


# ------------------------------------------------------------------------- the work


def the_work(fleet: Fleet, report: Report, moment: str, turn: int) -> None:
    """
    Ask the fleet for a day's work.

    Args:
        fleet: The fleet.
        report: Where the answers go.
        moment: When this is.
        turn: 0 the first time, so what is created then is updated later.
    """

    def ask(name: str, question: Callable[[], Any]) -> Any:
        return report.step(moment, name, question)

    def test_node() -> Any:
        proc = run.docker_exec(
            CENTRAL, f"noust node test {fr.NODE_NAME_ID} --json", timeout=120, check=False
        )
        if proc.returncode != 0:
            raise AssertionError(f"noust node test: {proc.stdout[-600:]} {proc.stderr[-600:]}")
        return json.loads(proc.stdout)

    def versions() -> Any:
        there = self_version(fleet)
        listed = fleet.call("GET", "/api/fleet/servers?refresh=true")
        return {"node": there, "row": row_of(listed)}

    def deploy() -> Any:
        """The first time create, later update to a new commit; both through the central."""
        if turn == 0:
            made = []
            for body in (
                {"domain": SITE_APP, "source": fr.STATIC_SITE_GIT_URL, "app_type": "static"},
                {"domain": NODE_APP, "source": "git://127.0.0.1/shop", "app_type": "nodejs"},
            ):
                fleet.job(fleet.call("POST", f"{PROXY}/apps", {**body, "ssl": False}))
                made.append(body["domain"])
            return {"created": made, "page": fleet.page(NODE_APP)}
        run.commit_to(
            run.Scenario(container=NODE),
            fleet.shop_repo,
            f"echo {turn + 1} > VERSION",
            f"v{turn + 1}",
        )
        fleet.job(fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/deploy", {}))
        page = fleet.page(NODE_APP)
        if page != f"ok {turn + 1}":
            raise AssertionError(f"after the update the application answers {page!r}")
        history = fleet.call("GET", f"{PROXY}/deployments?domain={NODE_APP}")
        previous = (history.get("deployments") or history.get("items") or [])[1]["id"]
        fleet.job(
            fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/deployments/{previous}/rollback", {})
        )
        back = fleet.page(NODE_APP)
        if back != f"ok {turn}":
            raise AssertionError(f"after going back the application answers {back!r}")
        fleet.job(fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/deploy", {}))
        return {"updated": page, "went back": back, "and again": fleet.page(NODE_APP)}

    def operator_changes() -> Any:
        """An operator of the central, with no hand on the server itself, works an application."""
        fleet.job(
            fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/deploy", {"force": True}, who="oper")
        )
        fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/restart", who="oper")
        time.sleep(3)
        return {"page": fleet.page(NODE_APP)}

    def admin_changes() -> Any:
        """An administrator of the central changes an application's variables."""
        held = fleet.call("GET", f"{PROXY}/apps/{NODE_APP}/env").get("variables") or {}
        fleet.call(
            "PUT",
            f"{PROXY}/apps/{NODE_APP}/env",
            {"variables": {**held, "GREETING": moment.replace("-", "_")}},
        )
        fleet.call("POST", f"{PROXY}/apps/{NODE_APP}/restart")
        time.sleep(3)
        return {"page": fleet.page(NODE_APP)}

    def copies() -> Any:
        """The very copy that was asked for reaches the central, by its identifier."""
        fleet.call("PUT", "/api/central-backups/settings", {"enabled": True})

        def on_the_server() -> set[str]:
            answer = fleet.call("GET", f"{PROXY}/backups?domain={NODE_APP}")
            return {str(copy["backup_id"]) for copy in answer["backups"]}

        def in_the_central() -> dict[str, Any]:
            held = fleet.call("GET", f"/api/central-backups?node={fr.NODE_NAME_ID}&limit=500")
            return {str(copy["id"]): copy for copy in held["items"]}

        already = on_the_server()
        held_before = sorted(in_the_central())
        done = fleet.job(fleet.call("POST", f"{PROXY}/backups", {"domain": NODE_APP}))
        made = on_the_server() - already
        if len(made) != 1:
            raise AssertionError(f"the job left {sorted(made)}: {str(done.get('result'))[:300]}")
        wanted = made.pop()
        fleet.call("POST", "/api/central-backups/collect", {"node": fr.NODE_NAME_ID, "force": True})
        started = time.monotonic()
        while time.monotonic() - started < 150:
            held = in_the_central()
            if wanted in held:
                return {
                    "made": wanted,
                    "job result": str(done.get("result"))[:200],
                    "held before": held_before,
                    "held": sorted(held),
                    "verified": held[wanted].get("verified"),
                    "seconds": round(time.monotonic() - started, 1),
                }
            time.sleep(2)
        status = fleet.call("GET", "/api/central-backups/status")
        raise AssertionError(
            f"{wanted} did not reach the central, which holds {sorted(held)}: "
            f"{json.dumps(status['nodes'])[:700]}"
        )

    def fleet_settings() -> Any:
        hook = f"http://127.0.0.1:{SINK_PORT}/{moment}"
        fleet.call(
            "PUT",
            "/api/fleet/settings/channel/ops",
            {"value": {"type": "webhook", "settings": {"webhook_url": hook}}, "apply": False},
        )
        fleet.call(
            "PUT",
            "/api/fleet/settings/variable/REGION",
            {"value": {"value": moment}, "apply": False},
        )
        done = fleet.fleet_job(
            fleet.call("POST", "/api/fleet/settings/apply", {})["job"]["job_id"], timeout=180
        )
        state = done["nodes"][0]
        items = {f"{i['resource']}/{i['name']}": i["state"] for i in state.get("items") or []}
        if done["status"] != "succeeded":
            raise AssertionError(f"applying the fleet's settings: {json.dumps(state)[:900]}")
        there = fleet.call("GET", f"{PROXY}/variables/server")["variables"]
        value = next((v["value"] for v in there if v["name"] == "REGION"), None)
        if value != moment:
            raise AssertionError(f"REGION on the server is {value!r}, not {moment!r}: {items}")
        fleet.call("POST", f"{PROXY}/config/notifications/ops/test", {})
        return items

    def events() -> Any:
        status, _body, raw = fr.api_call(
            CENTRAL,
            "GET",
            f"{BASE}/api/nodes/{fr.NODE_NAME_ID}/events",
            token=fleet.tokens["boss"],
            max_time=12,
        )
        kinds = sorted(set(re.findall(r"^event: (\S+)", raw, re.MULTILINE)))
        if status != 200 or not kinds:
            raise AssertionError(f"the event stream: {status} {raw[:300]!r}")
        return kinds

    def expect_socket(seen: dict[str, Any], *, opened: bool = False) -> Any:
        if not (seen["found"] or (opened and seen["opened"] and seen["code"] is None)):
            raise AssertionError(f"the stream: {seen}")
        return {k: seen[k] for k in ("opened", "found", "code")}

    def others_streams() -> Any:
        """What each stream answers to people who do not run the server: written down, not judged."""
        said = {}
        for who in ("oper", "reader"):
            status, _body, raw = fr.api_call(
                CENTRAL,
                "GET",
                f"{BASE}/api/nodes/{fr.NODE_NAME_ID}/events",
                token=fleet.tokens[who],
                max_time=12,
            )
            kinds = sorted(set(re.findall(r"^event: (\S+)", raw, re.MULTILINE)))
            said[f"{who} GET /events"] = [status, kinds or raw[:120]]
            for path in ("/events", "/jobs", "/logs/nginx", f"/docker/logs/{SIDECAR}"):
                seen = fleet.socket(path, seconds=4, who=who)
                said[f"{who} /ws{path}"] = [seen["opened"], bool(seen["heard"]), seen["reason"]]
        return said

    def logs(who: str) -> Any:
        return expect_socket(
            fleet.socket(f"/logs/{NODE_APP}", until="\n", seconds=12, who=who), opened=True
        )

    def terminal(path: str, needle: str) -> Any:
        ticket = fleet.call("POST", f"{PROXY}/{path}", {})
        seen = fleet.socket(
            f"/terminal?terminal_ticket={ticket['ticket']}",
            send=[{"type": "input", "data": "echo it-is-$((40+2))-$(id -un)\n"}],
            until=f"it-is-42-{needle}",
            bye=[{"type": "close"}],
            seconds=20,
        )
        return expect_socket(seen)

    def doctor() -> Any:
        failed = run.docker_exec(NODE, "systemctl --failed --no-legend --plain | cat", timeout=30)
        if failed.stdout.strip():
            raise AssertionError(f"failed units: {failed.stdout}")
        health = run.docker_exec(NODE, "noust health --json", timeout=180, check=False)
        checks = json.loads(health.stdout).get("checks", [])
        return {c.get("name"): c.get("status") for c in checks if c.get("status") != "ok"}

    ask("noust node test", test_node)
    ask("the versions each side says", versions)
    ask("deploy through the central", deploy)
    ask("pages: applications, copies, sites", lambda: pages(fleet))
    ask("an operator changes an application", operator_changes)
    ask("an administrator changes its variables", admin_changes)
    ask("a copy is taken and collected through the tunnel", copies)
    ask("the fleet's settings and channel", fleet_settings)
    ask("the event stream", events)
    ask("the event socket", lambda: expect_socket(fleet.socket("/events", until="{", seconds=15)))
    ask("the streams of an operator and of a reader", others_streams)
    ask("the logs of an application (administrator)", lambda: logs("boss"))
    ask("the logs of an application (operator)", lambda: logs("oper"))
    ask(
        "the terminal of an application", lambda: terminal(f"apps/{NODE_APP}/terminal", "noust-app")
    )
    ask("the terminal of the server", lambda: terminal("server/terminal", "root"))
    ask(
        "the console's journal",
        lambda: expect_socket(fleet.socket("/logs/noust.web", seconds=5), opened=True),
    )
    ask("units and health on the server", doctor)


def pages(fleet: Fleet) -> dict[str, int]:
    """
    Read the pages an operator opens first.

    Args:
        fleet: The fleet.

    Returns:
        How many of each.
    """
    apps = fleet.call("GET", f"{PROXY}/apps")["apps"]
    sites = fleet.call("GET", f"{PROXY}/sites")
    backups = fleet.call("GET", f"{PROXY}/backups")
    fleet.call("GET", f"{PROXY}/system/machine")
    fleet.call("GET", f"{PROXY}/apps/{NODE_APP}")
    return {
        "apps": len(apps),
        "sites": len(sites.get("sites") or sites.get("items") or []),
        "backups": len(backups.get("backups") or backups.get("items") or []),
    }


def self_version(fleet: Fleet) -> Any:
    """
    Args:
        fleet: The fleet.

    Returns:
        The version the server says it runs, through the central.
    """
    return fleet.call("GET", f"{PROXY}/system/version").get("current_version")


def row_of(view: dict[str, Any]) -> Any:
    """
    Args:
        view: A view of the fleet.

    Returns:
        The server's row, cut to what says how it is.
    """
    rows = view.get("servers") or view.get("nodes") or view.get("items") or []
    row = next((r for r in rows if fr.NODE_NAME_ID in (r.get("node"), r.get("name"))), {})
    return {k: row.get(k) for k in ("state", "status", "version", "error") if k in row}


# ---------------------------------------------------------------------- the surface


def surface_calls(schema: dict[str, Any]) -> list[tuple[str, str, Any]]:
    """
    Choose what can be asked of a server with nothing changing.

    Every GET, with the application's domain where one goes and nobody's name anywhere else; and
    every other operation that names something (asked about nobody) or whose body has a field it
    requires (asked with none): either way the person is judged before anything is found.

    Args:
        schema: The released API's description.

    Returns:
        ``(method, path, body)``.
    """
    calls: list[tuple[str, str, Any]] = []
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if not path.startswith("/api/") or path.startswith(
                # A 401 of SCIM, whose credential is its own, makes a 4.3 central stop asking the server.
                ("/api/nodes", "/api/fleet", "/api/hooks", "/api/scim")
            ):
                continue
            named = re.findall(r"{(\w+)}", path)
            if method == "get":
                filled = path.replace("{domain}", NODE_APP)
                calls.append(("GET", re.sub(r"{\w+}", NOBODY, filled), None))
                continue
            body = operation.get("requestBody") or {}
            media = (body.get("content") or {}).get("application/json", {}).get("schema", {})
            ref = str(media.get("$ref", "")).rsplit("/", 1)[-1]
            required = schema["components"]["schemas"].get(ref, {}).get("required")
            if not named and not required:
                continue
            filled = re.sub(r"{\w+}", NOBODY, path.replace("{domain}", "nobody.test"))
            calls.append((method.upper(), filled, {} if body else None))
    return calls


def the_surface(
    fleet: Fleet, report: Report, moment: str, calls: list[tuple[str, str, Any]]
) -> None:
    """
    Ask every operation of the released API through the central as three people.

    Args:
        fleet: The fleet.
        report: Where the answers go.
        moment: When this is.
        calls: What to ask.
    """

    def ask() -> dict[str, int]:
        answers: dict[str, dict[str, Any]] = {}
        for who in ("boss", "oper", "reader"):
            batch = [
                {
                    "id": f"{who} {method} {path}",
                    "method": method,
                    "path": f"/api/nodes/{fr.NODE_NAME_ID}{path}",
                    "token": fleet.tokens[who],
                    "body": body,
                    "max_time": 25,
                }
                for method, path, body in calls
            ]
            raw = in_central("api_replay.py", {"base": BASE, "calls": batch}, timeout=1500)
            answers.update({a["id"]: a for a in json.loads(raw)})
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / f"surface-{moment}.json").write_text(
            json.dumps(answers, indent=0, sort_keys=True)
        )
        count: dict[str, int] = {}
        for answer in answers.values():
            key = f"{answer['status'] // 100}xx" if answer["status"] else "none"
            count[key] = count.get(key, 0) + 1
        return count

    report.step(moment, "every operation of the API, as three people", ask)


def compare(before: str, after: str) -> list[str]:
    """
    Say what is answered otherwise at two moments.

    Args:
        before: The first.
        after: The second.

    Returns:
        One line per difference, the ones that turn an answer into a refusal first.
    """
    try:
        one = json.loads((REPORT / f"surface-{before}.json").read_text())
        two = json.loads((REPORT / f"surface-{after}.json").read_text())
    except FileNotFoundError:
        return []
    lines = []
    for key in sorted(one):
        old, new = one[key], two.get(key, {"status": None})
        if old["status"] == new["status"]:
            continue
        worse = 200 <= old["status"] < 300 or new["status"] in (0, 401, 403, 500, 502, 503, 504)
        lines.append(
            f"{'WORSE' if worse else 'other'} {old['status']}->{new['status']} {key} "
            f"[{new.get('code')}] {str(new.get('said', ''))[:220]}"
        )
    return sorted(lines, reverse=True)


# --------------------------------------------------------------------- the two updates


def update_the_node(fleet: Fleet, report: Report, moment: str) -> None:
    """
    Publish the package under test and update the server with the fleet's own action.

    Args:
        fleet: The fleet.
        report: Where the answers go.
        moment: When this is.
    """

    def ask() -> Any:
        packaged_release.publish(NODE, packaged_release.package_from("NOUST_IT_NEW_DEB"))
        fleet.fleet_job(
            fleet.call(
                "POST",
                "/api/fleet/actions",
                {"action": "index_refresh", "targets": {"nodes": [fr.NODE_NAME_ID]}},
            )["job"]["job_id"]
        )
        apps = f"{NODE_APP.replace('.', '-')}.service"
        pid = f"systemctl show -p MainPID --value {apps}"
        before = run.docker_exec(NODE, pid).stdout.strip()
        asked = fleet.call(
            "POST",
            "/api/fleet/actions",
            {"action": "noust_update", "targets": {"nodes": [fr.NODE_NAME_ID]}},
        )
        done = fleet.fleet_job(asked["job"]["job_id"])
        unit = run.docker_exec(
            NODE, "journalctl --no-pager -o cat -u 'noust-self-update-*' | tail -60", check=False
        ).stdout
        ran = fleet.call("GET", f"{PROXY}/system/update").get("last_run") or {}
        said = {
            "plan": asked["plan"]["nodes"][0].get("step"),
            "status": done["status"],
            "node": {k: done["nodes"][0].get(k) for k in ("state", "step", "error", "items")},
            "argv": ran.get("argv"),
            "unit": ran.get("unit"),
            "record": ran.get("status"),
            "app restarted": before != run.docker_exec(NODE, pid).stdout.strip(),
            "last words": unit.splitlines()[-25:],
        }
        if done["status"] != "succeeded" or said["app restarted"]:
            raise AssertionError(json.dumps(said, indent=1))
        return said

    report.step(moment, "the fleet's own 'Update Noust'", ask)


def update_the_central(fleet: Fleet, report: Report, moment: str) -> None:
    """
    Replace the central's image over its volume.

    Args:
        fleet: The fleet.
        report: Where the answers go.
        moment: When this is.
    """

    def ask() -> Any:
        began = time.monotonic()
        start_central(os.environ["NOUST_IT_NEW_CENTRAL"])
        up = time.monotonic() - began
        fr.wait_until(
            lambda: fr.api_call(
                CENTRAL, "GET", f"{BASE}{PROXY}/system/version", token=fleet.tokens["boss"]
            )[0]
            == 200,
            "the server to be reached by the updated central",
            timeout=180,
        )
        return {
            "answers after": round(up, 1),
            "reaches the server after": round(time.monotonic() - began, 1),
        }

    report.step(moment, "the central's image is replaced", ask)


def the_wire(moment: str) -> None:
    """
    Keep what reached the server's console since the last time, and start again.

    Args:
        moment: When this is.
    """
    text = run.docker_exec(NODE, "cat /root/tap.jsonl; : > /root/tap.jsonl", check=False).stdout
    seen: dict[str, int] = {}
    for line in text.splitlines():
        call = json.loads(line)
        path = re.sub(r"/[0-9a-f]{8,}[0-9a-f-]*", "/*", call["path"])
        who = "person" if call["actor"] else "itself"
        if who == "itself" or call["status"] == 401 or call["status"] >= 500:
            key = f"{call['status']} {who} {call['method']} {path} {','.join(call['says'])}"
            seen[key] = seen.get(key, 0) + 1
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / f"wire-{moment}.txt").write_text(
        "\n".join(f"{n:5} {key}" for key, n in sorted(seen.items())) + "\n"
    )
    print(f"[wire] {moment}: {len(text.splitlines())} exchange(s), {len(seen)} kind(s) kept")


def run_fleet_upgrade_mode(*, keep: bool) -> int:
    """
    Run the whole thing.

    Args:
        keep: Leave the containers up.

    Returns:
        0 when every question was answered as before.
    """
    order = os.environ.get("NOUST_IT_ORDER", "node")
    if order not in ("node", "central"):
        raise run.HarnessError(f"NOUST_IT_ORDER is node or central, not {order!r}")
    schema = json.loads(
        run.sh(["git", "-C", str(run.REPO_ROOT), "show", "v4.3.0:panel/openapi.json"]).stdout
    )
    calls = surface_calls(schema)
    print(f"[plan] {order} first; {len(calls)} operations asked as three people at each moment")
    fleet, report = Fleet(), Report()
    updates = {"node": update_the_node, "central": update_the_central}
    turns = ["released", *((order, "central" if order == "node" else "node"))]
    try:
        set_up(fleet)
        names = []
        for turn, what in enumerate(turns):
            moment = "released" if turn == 0 else f"{'then-' if turn == 2 else ''}{what}-updated"
            if turn:
                updates[what](fleet, report, moment)
            the_work(fleet, report, moment, turn)
            the_surface(fleet, report, moment, calls)
            the_wire(moment)
            names.append(moment)
        for before, after in ((names[0], names[1]), (names[1], names[2])):
            lines = compare(before, after)
            (REPORT / f"compare-{before}--{after}.txt").write_text("\n".join(lines) + "\n")
            print(f"[compare] {before} -> {after}: {len(lines)} answer(s) changed")
            for line in lines[:60]:
                print(f"   {line}")
    finally:
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / "work.json").write_text(json.dumps(report.moments, indent=1))
        for name in (NODE, CENTRAL):
            logs = (
                "journalctl --no-pager -u noust-web -u noust-monitor -u ssh | tail -400"
                if name == NODE
                else None
            )
            text = (
                run.docker_exec(name, logs, check=False).stdout
                if logs
                else "".join(
                    (p := run.sh(["docker", "logs", "--tail", "400", name], check=False)).stdout
                    + p.stderr
                )
            )
            text = re.sub(r"(Access Token:\s*)\S+", r"\1<redacted>", text)
            (REPORT / f"log-{name}.txt").write_text(text)
        if keep:
            print(f"[teardown] --keep: {NODE} and {CENTRAL} stay")
        else:
            tear_down()
    print(f"\n[summary] {len(report.failures)} question(s) not answered as they should")
    for failure in report.failures:
        print(f"  {failure}")
    return 1 if report.failures else 0


__all__ = ["run_fleet_upgrade_mode"]
