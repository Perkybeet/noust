import { act, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { setLocale } from "../../app/locale";
import { expectNoAxeViolations } from "../../test/axe";
import { renderConsole } from "../../test/console";
import {
  NODES,
  SESSION,
  fakeBackend,
  json,
  onNode,
  problem,
  signedInRoutes,
} from "../../test/fakes";
import type { RouteHandler } from "../../test/fakes";
import { serverSession } from "../../test/nas";
import {
  FAIL2BAN,
  attentionFor,
  PLAN,
  POWER,
  SECURITY,
  SUMMARY,
  onDesktop,
  pendingChange,
  serverRoutes,
} from "./testing";

beforeEach(onDesktop);

function server(path: string, extra: Record<string, RouteHandler> = {}) {
  // A server says what its table does: everything works there but the page that turns on a machine's Docker, which is a hub's.
  const backend = fakeBackend({
    ...signedInRoutes(serverSession()),
    ...serverRoutes(),
    ...extra,
  });
  const harness = renderConsole(path);
  return { ...harness, backend };
}

const JOB = {
  id: "j1",
  type: "os_update",
  name: "Apply security updates",
  description: "",
  status: "running",
  progress: 1,
  total_steps: 100,
  current_step: "",
  created_at: "2026-09-29T10:00:00Z",
  logs: [{ message: "Unpacking openssl (3.0.13-0ubuntu3.4) ..." }],
};

describe("the Server area", () => {
  it("names the machine, judges it, and counts what is pending on its sections", async () => {
    server("/server");
    // The page is the machine's own name (item 92): the one header that says it.
    expect(
      await screen.findByRole("heading", { level: 1, name: "web-01" }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getAllByText("Critical").length).toBeGreaterThan(0);
    });
    expect(screen.getAllByText("web-01").length).toBeGreaterThan(0);
    const tabs = await screen.findByRole("navigation", { name: "Server sections" });
    expect(
      within(tabs)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual([
      "Status",
      "Machine",
      "Folders and builds",
      "Processes",
      "Resource monitor",
      "Updates23",
      "Services",
      "Web server",
      "Console",
      "Software",
      // A session that says nothing of its functions offers what its role always allowed: the pages of Docker are there.
      "Summary",
      "Stacks",
      "Containers",
      "Images",
      "Volumes",
      "Networks",
      "Engine",
      "Files",
      "Manifest",
    ]);
    // Status says how loaded the machine is and what uses the most now; the long facts are on Machine.
    expect(await screen.findByText("What uses the most now")).toBeInTheDocument();
    expect(screen.queryByText("Automatic updates")).not.toBeInTheDocument();
  });

  it("puts automatic updates beside the title of the updates page, with its switch, and what it covers under it", async () => {
    server("/server/updates");
    const auto = (await screen.findByRole("heading", { level: 2, name: "Automatic updates" })).closest("[data-slot='surface-section']");
    if (auto === null) throw new Error("no automatic updates section");
    expect(within(auto as HTMLElement).getByRole("switch", { name: "Automatic security updates" })).toBeChecked();
  });

  it("puts what needs attention first, each with its way out, as the machine's slice of the one list", async () => {
    server("/server");
    const list = await screen.findByRole("list", {
      name: "What needs attention",
    });
    const rows = within(list).getAllByRole("listitem");
    const first = rows[0];
    if (first === undefined) throw new Error("no rows");
    // The critical finding first; then what is wrong with the machine (a warning, as on the Overview), then the other findings.
    expect(first).toHaveTextContent("Docker publishes ports around the firewall");
    expect(first).toHaveTextContent("Security");
    expect(within(first).getByRole("link", { name: /^Review the finding/ })).toHaveAttribute("href", "/network/firewall");
    const updates = rows.find((row) => row.textContent.includes("4 security updates are pending"));
    if (updates === undefined) throw new Error("the security updates are not a row");
    expect(within(updates).getByRole("link", { name: "Install the pending security updates" })).toHaveAttribute("href", "/server/updates");
    expect(within(updates).getByText(/^Warning:/)).toHaveClass("sr-only");
    // The reboot is scheduled from the updates, where the packages that ask for it are listed.
    const reboot = rows.find((row) => row.textContent.includes("A reboot is needed"));
    if (reboot === undefined) throw new Error("the reboot is not a row");
    expect(within(reboot).getByRole("link", { name: "Schedule reboot to finish the updates" })).toHaveAttribute("href", "/server/updates");
    await expectNoAxeViolations(screen.getByRole("main"));
  });

  it("says it is this machine's part of the one list when the list holds more, which is the number the bell shows", async () => {
    const list = attentionFor(SUMMARY, SECURITY);
    server("/server", {
      "GET /api/attention": () =>
        json(200, {
          items: [...list.items, { id: "app:shop.example.com", subject: { kind: "app", domain: "shop.example.com" }, title: "shop.example.com", severity: "fail", origin: "state", reasons: [] }],
          total: list.total + 1,
        }),
    });
    await waitFor(() => {
      expect(screen.getByText("This machine's part of what needs attention: 5 of 6.")).toBeInTheDocument();
    });
    // The other application's row is not this page's: its own page and the bell have it.
    expect(screen.queryByText("shop.example.com")).not.toBeInTheDocument();
  });

  it("schedules a reboot with its pre-checks in view, and says it read the warnings", async () => {
    const { user, backend } = server("/server/updates", {
      "POST /api/server/power/reboot": () =>
        json(200, {
          id: 1,
          action: "reboot",
          scheduled_for: "2026-09-29T10:01:00+00:00",
          requested_at: "2026-09-29T10:00:00+00:00",
          boot_id: "b",
          status: "scheduled",
        }),
    });
    await user.click(await screen.findByRole("button", { name: "Schedule reboot" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Reboot the server",
    });
    const checks = await within(dialog).findByRole("list", {
      name: "Checks before rebooting",
    });
    expect(
      within(checks).getByText(POWER.checks[2]?.message ?? ""),
    ).toBeInTheDocument();
    await user.click(
      within(dialog).getByRole("button", { name: "Reboot anyway" }),
    );
    await waitFor(() => {
      expect(backend.callsTo("POST /api/server/power/reboot")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/server/power/reboot")[0]?.body).toEqual({
      force: true,
    });
  });

  it("shows a scheduled reboot on every tab, and cancels it without asking twice", async () => {
    const scheduled = {
      id: 1,
      action: "reboot",
      scheduled_for: "2026-09-29T04:00:00+00:00",
      requested_at: "2026-09-28T20:00:00+00:00",
      requested_by: "yago",
      boot_id: "b",
      status: "scheduled",
    };
    const { user, backend } = server("/server/storage", {
      "GET /api/server/summary": () =>
        json(200, { ...SUMMARY, power: { scheduled } }),
      "DELETE /api/server/power/scheduled": () =>
        json(200, { cancelled: true }),
    });
    expect(await screen.findByText(/Reboot scheduled for/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel reboot" }));
    await waitFor(() => {
      expect(
        backend.callsTo("DELETE /api/server/power/scheduled"),
      ).toHaveLength(1);
    });
  });

  it("asks calmly to keep a change to SSH, with the time left and the new login it needs", async () => {
    const change = pendingChange();
    server("/server", {
      "GET /api/server/security/changes": () => json(200, [change]),
    });
    expect(
      await screen.findByText(
        /An SSH change undoes itself in 1:\d\d/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Turn off password logins\./)).toBeInTheDocument();
    // Keep waits for the login that proves the way in works (PendingChanges.banner.test.tsx).
    expect(screen.getByText("Waiting for a new SSH login")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Keep the change" }),
    ).toBeDisabled();
  });

  it("says what the reboot's checks found in Spanish, and only for the rows that need a look", async () => {
    await act(async () => {
      await setLocale("es");
    });
    const { user } = server("/server/updates");
    await user.click(await screen.findByRole("button", { name: "Programar reinicio" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Reiniciar el servidor" });
    const checks = await within(dialog).findByRole("list", { name: "Comprobaciones antes de reiniciar" });
    // The finding is the server's sentence by its code, not the English it also sent.
    expect(within(checks).getByText("Estas aplicaciones no están activadas y no volverán a arrancar: blog.example.org")).toBeInTheDocument();
    expect(checks).not.toHaveTextContent("These applications");
    // A row that passed is its title: the finding under it would say the same again.
    expect(checks).not.toHaveTextContent("Nothing is running");
    expect(within(checks).getAllByText("No hay nada en marcha")).toHaveLength(1);
  });

  it("says in Spanish what it says in English", async () => {
    await act(async () => {
      await setLocale("es");
    });
    server("/server");
    expect(
      await screen.findByRole("heading", { level: 1, name: "web-01" }),
    ).toBeInTheDocument();
    // The page is titled by the server; the section nav is the part that speaks the language.
    expect(screen.getByRole("navigation", { name: "Secciones del servidor" })).toBeInTheDocument();
    const list = await screen.findByRole("list", {
      name: "Lo que requiere atención",
    });
    expect(within(list).getAllByRole("listitem").some((row) => row.textContent.includes("Hay 4 actualizaciones de seguridad pendientes"))).toBe(true);
    expect(within(list).getAllByText("Seguridad", { selector: "[data-slot='origin']" }).length).toBeGreaterThan(0);
    await expectNoAxeViolations(screen.getByRole("main"));
  });
});

describe("the Updates tab", () => {
  it("lists security updates first, marked, and installs them as a job after reading the plan", async () => {
    const { user, backend } = server("/server/updates", {
      "POST /api/server/updates/apply": () =>
        json(202, {
          job_id: "j1",
          status: "pending",
          message: "Update queued",
          job: JOB,
        }),
      "GET /api/jobs/j1": () => json(200, JOB),
    });
    const table = await screen.findByRole("region", {
      name: "Pending updates",
    });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("linux-image-6.8.0-47-generic");
    expect(rows[0]).toHaveTextContent("Security");
    expect(rows[2]).toHaveTextContent("curl");

    await user.click(
      screen.getByRole("button", { name: "Install security updates (2)" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Install security updates",
    });
    expect(await within(dialog).findByText(PLAN.command)).toBeInTheDocument();
    await user.click(
      within(dialog).getByRole("button", { name: "Install 2 updates" }),
    );
    await waitFor(() => {
      expect(
        backend.callsTo("POST /api/server/updates/apply")[0]?.body,
      ).toEqual({ scope: "security", full: false, allow_removals: false });
    });
    expect(await screen.findByText("Installing updates")).toBeInTheDocument();
    expect(
      screen.getByText("Unpacking openssl (3.0.13-0ubuntu3.4) ..."),
    ).toBeInTheDocument();
  });

  it("lists what a full upgrade removes, and goes on only once it is ticked", async () => {
    const { user, backend } = server("/server/updates", {
      "GET /api/server/updates/plan": () =>
        json(200, { ...PLAN, scope: "all", removals: ["libfoo1"] }),
      "POST /api/server/updates/apply": () =>
        json(202, {
          job_id: "j1",
          status: "pending",
          message: "Update queued",
          job: JOB,
        }),
      "GET /api/jobs/j1": () => json(200, JOB),
    });
    await user.click(
      await screen.findByRole("button", { name: "Install all (3)" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Install all updates",
    });
    expect(
      await within(dialog).findByText("This upgrade removes 1 package"),
    ).toBeInTheDocument();
    await user.click(
      within(dialog).getByRole("button", { name: "Install 2 updates" }),
    );
    expect(
      await within(dialog).findByText(/Tick Remove these packages to go on/),
    ).toBeInTheDocument();
    expect(backend.callsTo("POST /api/server/updates/apply")).toHaveLength(0);
    await user.click(
      within(dialog).getByRole("checkbox", { name: "Remove these packages" }),
    );
    await user.click(
      within(dialog).getByRole("button", { name: "Install 2 updates" }),
    );
    await waitFor(() => {
      expect(
        backend.callsTo("POST /api/server/updates/apply")[0]?.body,
      ).toEqual({ scope: "all", full: false, allow_removals: true });
    });
  });

  it("shows what stands in the way of an update, verbatim, where it was asked for", async () => {
    const { user } = server("/server/updates", {
      "POST /api/server/updates/apply": () =>
        json(409, {
          error: "preflight_failed",
          detail: "An update cannot start now",
          hint: "Wait for what is running to finish, or free some space.",
          fields: null,
          output: null,
          blockers: ["Deploying shop.example.com"],
        }),
    });
    await user.click(
      await screen.findByRole("button", {
        name: "Install security updates (2)",
      }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Install security updates",
    });
    await within(dialog).findByText(PLAN.command);
    await user.click(
      within(dialog).getByRole("button", { name: "Install 2 updates" }),
    );
    expect(
      await within(dialog).findByText(
        "Wait for what is running to finish, or free some space.",
      ),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/- Deploying shop\.example\.com/),
    ).toBeInTheDocument();
  });

  it("restarts the services on outdated libraries as a job, saying what waits for a reboot and that the console restarts last", async () => {
    const RESTART_JOB = { ...JOB, id: "j2", type: "service_action", name: "Restart the services on replaced libraries", logs: [{ message: "Restarting nginx.service" }] };
    const { user, backend } = server("/server/updates", {
      "GET /api/server/updates/restarts": () =>
        json(200, {
          services: ["nginx.service", "cron.service", "dbus.service", "noust-web.service"],
          restart: ["nginx.service", "cron.service", "noust-web.service"],
          refused: [{ unit: "dbus.service", reason: "Restarting it ends every session on the server" }],
          restarts_console: true,
        }),
      "POST /api/server/updates/restarts": () =>
        json(202, {
          job_id: "j2",
          status: "pending",
          message: "Restart queued: the console restarts last, and this page reconnects by itself",
          job: RESTART_JOB,
          restart: ["nginx.service", "cron.service", "noust-web.service"],
          refused: [{ unit: "dbus.service", reason: "Restarting it ends every session on the server" }],
          restarts_console: true,
        }),
      "GET /api/jobs/j2": () => json(200, RESTART_JOB),
    });
    await user.click(await screen.findByRole("button", { name: "Restart these services" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Restart the services on outdated libraries" });
    const order = await within(dialog).findByRole("list", { name: "Restarted, in this order" });
    expect(within(order).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["nginx.service", "cron.service", "noust-web.service"]);
    expect(within(dialog).getByText("dbus.service")).toBeInTheDocument();
    expect(within(dialog).getByText("Restarting it ends every session on the server")).toBeInTheDocument();
    expect(within(dialog).getByText(/The console restarts last/)).toBeInTheDocument();
    // An interruption that loses no data: one question, opened on Cancel.
    await waitFor(() => {
      expect(within(dialog).getByRole("button", { name: "Cancel" })).toHaveFocus();
    });
    await expectNoAxeViolations(dialog);
    await user.click(within(dialog).getByRole("button", { name: "Restart 3 services" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/server/updates/restarts")[0]?.body).toEqual({});
    });
    expect(await screen.findByText("Restarting the services")).toBeInTheDocument();
  });

  it("offers nothing to press when none of the services can be restarted from here", async () => {
    const { user } = server("/server/updates", {
      "GET /api/server/updates/restarts": () =>
        json(200, {
          services: ["dbus.service"],
          restart: [],
          refused: [{ unit: "dbus.service", reason: "Restarting it ends every session on the server" }],
          restarts_console: false,
        }),
    });
    await user.click(await screen.findByRole("button", { name: "Restart these services" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Restart the services on outdated libraries" });
    expect(await within(dialog).findByText("None of them can be restarted from here: a reboot restarts them.")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Restart services" })).toBeDisabled();
  });

  it("has no accessibility violations", async () => {
    server("/server/updates");
    await screen.findByRole("region", { name: "Pending updates" });
    await expectNoAxeViolations(screen.getByRole("main"));
  });
});

describe("the Security tab", () => {
  it("lists the open findings with their way out, and fixes one after the host name is typed", async () => {
    const { user, backend } = server("/server/security", {
      "GET /api/server/security/ssh/fixes/disable-passwords": () =>
        json(200, {
          fix: "disable-passwords",
          title: "Turn off password logins",
          check_id: "ssh.password_auth",
          changes: [
            { directive: "passwordauthentication", before: "yes", after: "no" },
          ],
          needed: true,
          allowed: true,
          blockers: [],
          guidance: [],
          proof: "root logged in with a key on 2026-09-27.",
          evidence: [],
        }),
      "POST /api/server/security/checks/ssh.password_auth/fix": () =>
        json(202, { job_id: "j2", status: "pending", message: "queued" }),
      "GET /api/jobs/j2": () =>
        json(200, {
          ...JOB,
          id: "j2",
          type: "server_security",
          name: "Turn off password logins",
        }),
    });
    const findings = await screen.findByRole("list", { name: "Open findings" });
    const row = within(findings)
      .getByText("SSH accepts passwords")
      .closest("li");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: "Fix…" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Fix: SSH accepts passwords",
    });
    expect(
      await within(dialog).findByText("passwordauthentication"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/undoes itself unless you confirm it from a new SSH session/),
    ).toBeInTheDocument();
    const apply = within(dialog).getByRole("button", { name: "Apply fix" });
    expect(apply).toBeDisabled();
    await user.type(within(dialog).getByRole("textbox"), "web-01");
    await user.click(apply);
    await waitFor(() => {
      expect(
        backend.callsTo(
          "POST /api/server/security/checks/ssh.password_auth/fix",
        ),
      ).toHaveLength(1);
    });
    expect(
      await screen.findByText("Changing the server's security"),
    ).toBeInTheDocument();
  });

  it("says a node refused host access, and the command that allows it there", async () => {
    const routes = { ...serverRoutes() };
    fakeBackend({
      ...signedInRoutes(),
      "GET /api/nodes": () =>
        json(200, {
          nodes: [{ name: "web-2", status: "reachable", version: "3.1.0" }],
          total: 1,
        }),
      ...onNode("web-2", {
        ...routes,
        "GET /api/openapi.json": () =>
          json(200, { paths: { "/api/server/summary": { get: {} } } }),
        "GET /api/apps": () => json(200, { apps: [], total: 0 }),
        "POST /api/server/security/firewall/enable": () =>
          problem(
            403,
            "permission_denied",
            "This needs the 'server.host_access' permission, which admin does not hold",
            {
              hint: "Ask a security officer for an account with a role that holds it.",
            },
          ),
        "GET /api/server/security/firewall": () =>
          json(200, {
            firewall: {
              backend: "ufw",
              active: false,
              default_incoming: "deny",
              rules: [],
              installed: true,
              status: "inactive",
              others: [],
              warnings: [],
              error: "",
            },
            ports: [],
            protected_ports: [{ port: 22, reason: "SSH" }],
            session_sources: [],
          }),
      }),
    });
    const { user } = renderConsole("/n/web-2/network/firewall");
    await user.click(await screen.findByRole("button", { name: "Turn on the firewall" }));
    // An inactive firewall is an off at a glance: grey, a ring, the word (item 56).
    expect(screen.getByText("Turned off")).toHaveAttribute("data-state", "stopped");
    const dialog = await screen.findByRole("alertdialog", {
      name: "Turn on the firewall",
    });
    await user.type(within(dialog).getByRole("textbox"), "web-01");
    await user.click(
      within(dialog).getByRole("button", { name: "Turn on the firewall" }),
    );
    expect(
      await within(dialog).findByText(/web-2 does not let this console change how it is reached/),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "noust fleet access --level admin --host-access on",
      ),
    ).toBeInTheDocument();
  });

  it("runs the checks nobody ran yet, says so while they run, then shows how long ago", async () => {
    let reads = 0;
    server("/server/security", {
      // The first read finds no report and starts the checks; the next finds them done.
      "GET /api/server/security": () => {
        reads += 1;
        return reads === 1
          ? json(200, { checked_at: null, counts: null, attention: [], pending: [], checking: true })
          : json(200, SECURITY);
      },
    });
    expect(await screen.findByText("Checking the server's security")).toBeInTheDocument();
    expect(screen.queryByText(/could not run/)).not.toBeInTheDocument();
    expect(await screen.findByText("2 critical, 1 warnings, 22 passed", { exact: false }, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.queryByText("Checking the server's security")).not.toBeInTheDocument();
    expect(screen.getByText(/checked/)).toBeInTheDocument();
  });

  it("keeps the last counts on screen while the checks run again", async () => {
    server("/server/security", {
      "GET /api/server/security": () => json(200, { ...SECURITY, checking: true }),
    });
    expect(await screen.findByText("Checking again")).toBeInTheDocument();
    expect(screen.getByText("2 critical, 1 warnings, 22 passed", { exact: false })).toBeInTheDocument();
  });

  it("has no accessibility violations in any view", async () => {
    const { user } = server("/server/security");
    await screen.findByRole("list", { name: "Open findings" });
    await expectNoAxeViolations(screen.getByRole("main"));
    // The views are sections of Security, in the column.
    const sections = await screen.findByRole("navigation", { name: "Security sections" });
    await user.click(within(sections).getByRole("link", { name: "SSH" }));
    await screen.findByRole("region", { name: "Authorized SSH keys" });
    await expectNoAxeViolations(screen.getByRole("main"));
    await user.click(within(sections).getByRole("link", { name: "Blocks" }));
    expect(await screen.findByText("Nothing slows down password guessing")).toBeInTheDocument();
    await expectNoAxeViolations(screen.getByRole("main"));
  });
});

describe("fail2ban watching nginx", () => {
  const RUNNING = {
    ...FAIL2BAN,
    installed: true,
    running: true,
    jails: [{ name: "sshd", currently_failed: 0, total_failed: 0, currently_banned: 0, total_banned: 0, banned: [], reads: "journal" }],
    web_available: true,
  };

  it("offers it once fail2ban runs, asks first, and sends the choice", async () => {
    const { user, backend } = server("/security/blocks", {
      "GET /api/server/security/fail2ban": () => json(200, RUNNING),
      "POST /api/server/security/fail2ban/web": () => json(202, { job_id: "j9", status: "pending", message: "queued" }),
    });

    const watching = await screen.findByRole("switch", { name: "Watch nginx's logs" });
    expect(watching).not.toBeChecked();
    await user.click(watching);
    const dialog = await screen.findByRole("alertdialog", { name: "Start fail2ban watching nginx" });
    expect(within(dialog).getByText(/Cloudflare's ranges and every proxy a site declares/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Watch nginx" }));

    await waitFor(() => {
      expect(backend.callsTo("POST /api/server/security/fail2ban/web")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/server/security/fail2ban/web")[0]?.body).toEqual({ enable: true });
  });

  it("says when it is on and offers to stop", async () => {
    const { user, backend } = server("/security/blocks", {
      "GET /api/server/security/fail2ban": () => json(200, { ...RUNNING, web_jails: true }),
      "POST /api/server/security/fail2ban/web": () => json(202, { job_id: "j9", status: "pending", message: "queued" }),
    });

    const watching = await screen.findByRole("switch", { name: "Watch nginx's logs" });
    expect(watching).toBeChecked();
    await user.click(watching);
    const dialog = await screen.findByRole("alertdialog", { name: "Stop fail2ban watching nginx" });
    await user.click(within(dialog).getByRole("button", { name: "Stop watching nginx" }));

    await waitFor(() => {
      expect(backend.callsTo("POST /api/server/security/fail2ban/web")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/server/security/fail2ban/web")[0]?.body).toEqual({ enable: false });
  });

  it("is not offered without nginx or before fail2ban runs", async () => {
    server("/security/blocks", {
      "GET /api/server/security/fail2ban": () => json(200, { ...RUNNING, web_available: false }),
    });

    await screen.findByRole("heading", { level: 2, name: "Blocked now" });
    expect(screen.queryByText("Watch nginx too")).not.toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "Watch nginx's logs" })).not.toBeInTheDocument();
  });
});

describe("the Files and System sections", () => {
  it("show the disks and what takes space, and pass axe", async () => {
    server("/server/storage");
    expect(
      await screen.findByRole("list", { name: "Filesystems" }),
    ).toHaveTextContent("/dev/vda1");
    expect(
      await screen.findByRole("region", { name: "Places that take space" }),
    ).toHaveTextContent("System logs");
    await expectNoAxeViolations(screen.getByRole("main"));
  });

  it("list more processes when asked, and sort them by a column's header (item 55)", async () => {
    const process = (pid: number) => ({
      pid,
      name: `worker-${pid}`,
      user: "www-data",
      unit: null,
      cpu_percent: 1,
      memory_mb: 10,
      command: `worker-${pid}`,
    });
    const { user, backend } = server("/server/system?view=processes", {
      "GET /api/server/processes": (request) => {
        const limit = Number(request.search.get("limit"));
        return json(200, {
          processes: Array.from({ length: limit }, (_, index) => process(index + 1)),
          units: [],
          total: 213,
        });
      },
    });
    await screen.findByRole("table", { name: "Processes" });
    const rowsOfTable = () => within(screen.getByRole("table", { name: "Processes" })).getAllByRole("row");
    await waitFor(() => {
      expect(rowsOfTable()).toHaveLength(11);
    });
    // The sort is the column headers', not a control beside the table that read like tabs.
    expect(screen.queryByRole("radio", { name: "Memory" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show the first 50 of 213" }));

    await waitFor(() => {
      expect(rowsOfTable()).toHaveLength(51);
    });
    expect(backend.callsTo("GET /api/server/processes").at(-1)?.search.get("limit")).toBe("50");

    await user.click(within(screen.getByRole("table", { name: "Processes" })).getByRole("button", { name: "Memory" }));

    await waitFor(() => {
      expect(backend.callsTo("GET /api/server/processes").at(-1)?.search.get("sort_by")).toBe("memory");
    });
    expect(within(screen.getByRole("table", { name: "Processes" })).getByRole("columnheader", { name: "Memory" })).toHaveAttribute("aria-sort", "descending");
  });

  it("show the clock, the name, the system and the power, and pass axe", async () => {
    server("/server/system?view=machine");
    expect(await screen.findByText("Europe/Madrid")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getAllByText("Ubuntu 24.04.1 LTS").length).toBeGreaterThan(
        1,
      );
    });
    expect(
      screen.getByRole("heading", { name: "Reboot and shutdown" }),
    ).toBeInTheDocument();
    await expectNoAxeViolations(screen.getByRole("main"));
  });
});

describe("the way to a fleet from a server on its own (item 160)", () => {
  const alone = { "GET /api/nodes": () => json(200, { items: [] }) };

  it("says what a fleet is and opens Add a server, on a server that has none", async () => {
    server("/server", alone);
    // The page draws its frame while the machine's readings arrive and again with them: the section is asked for in what is on screen now.
    await screen.findByRole("link", { name: "Add a server" });
    await waitFor(() => {
      const card = screen.getByRole("heading", { name: "More than one server?" }).closest("section");
      if (card === null) throw new Error("the section is not drawn yet");
      expect(card).toHaveTextContent(/A fleet is several servers you manage from one console/);
      expect(within(card).getByRole("link", { name: "Add a server" })).toHaveAttribute("href", "/fleet/servers?add=true");
    });
    await expectNoAxeViolations(screen.getByRole("main"));
  });

  // The invitation is the last thing of the page: drawn under the list of what is not well while that list is still arriving, it was
  // pushed down the page by the list's height when the list came.
  it("draws the invitation once the list of what is not well has come, not before", async () => {
    let release: (response: Response) => void = () => undefined;
    const attention = new Promise<Response>((resolve) => {
      release = resolve;
    });
    server("/server", { ...alone, "GET /api/attention": () => attention });
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("heading", { name: "More than one server?" })).not.toBeInTheDocument();

    await act(async () => {
      release(json(200, { items: [], total: 0 }));
      await attention;
    });
    expect(await screen.findByRole("heading", { name: "More than one server?" })).toBeInTheDocument();
  });

  it("says it in Spanish", async () => {
    server("/server", alone);
    await screen.findByRole("heading", { name: "More than one server?" });
    await act(async () => {
      await setLocale("es");
    });
    await waitFor(() => {
      const card = screen.getByRole("heading", { name: "¿Tienes más de un servidor?" }).closest("section");
      if (card === null) throw new Error("the section is not drawn yet");
      expect(card).toHaveTextContent(/Una flota son varios servidores que gestionas desde una sola consola/);
      expect(within(card).getByRole("link", { name: "Añadir un servidor" })).toBeInTheDocument();
    });
  });

  it("is not there where the console already holds a fleet: a server with servers, or a hub", async () => {
    const first = server("/server", { "GET /api/nodes": () => json(200, { items: NODES }) });
    await screen.findByRole("heading", { level: 1, name: "web-01" });
    await waitFor(() => {
      expect(first.backend.callsTo("GET /api/nodes").length).toBeGreaterThan(0);
    });
    expect(screen.queryByRole("heading", { name: "More than one server?" })).toBeNull();
    first.unmount();

    const hub = { ...SESSION, central: { role: "hub", sealed: false, locked: false } };
    server("/server", { ...alone, "GET /api/auth/session": () => json(200, hub) });
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("heading", { name: "More than one server?" })).toBeNull();
  });

  it("is not there for whoever may not manage a fleet", async () => {
    server("/server", { ...alone, "GET /api/auth/session": () => json(200, { ...SESSION, permissions: (SESSION.permissions ?? []).filter((permission) => permission !== "fleet.manage") }) });
    await screen.findByRole("heading", { level: 1, name: "web-01" });
    expect(screen.queryByRole("heading", { name: "More than one server?" })).toBeNull();
  });
});
