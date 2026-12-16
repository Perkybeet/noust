import { act, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../../api/client";
import { expectNoAxeViolations } from "../../test/axe";
import { renderConsole } from "../../test/console";
import { SESSION, fakeBackend, json, problem, signedInRoutes } from "../../test/fakes";
import type { RecordedCall } from "../../test/fakes";
import { findLoadedRegion } from "../../test/regions";
import { callFromSnapshot, validateApprovalsSearch } from "./data";

beforeEach(() => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }));
});

const NOW = Date.now() / 1000;

function request(id: number, extra: Record<string, unknown> = {}) {
  return {
    id,
    action: "root_equivalent",
    kind: "infrastructure",
    description: "Write a unit file: it runs as root",
    method: "PUT",
    path: "/api/services/worker/config",
    parameters: { method: "PUT", path: "/api/services/worker/config", query: [], body: { content: "[Service]\nExecStart=/usr/bin/worker" } },
    fingerprint: "9f86d081884c7d65",
    reason: "The worker needs a new flag",
    state: "requested",
    requester: { kind: "account", name: "dani", role: "admin" },
    created_at: NOW - 600,
    expires_at: NOW + 86_000,
    mine: false,
    can_decide: true,
    ...extra,
  };
}

const DECIDER = {
  ...SESSION,
  grant: null,
  role: "security",
  account: { id: 2, username: "bea", display_name: "", role: "security", status: "active", mfa_enabled: true, passkeys: 0, backup_codes_remaining: 8, owner: false, failures_since_login: 0, created_at: NOW },
};

describe("the approvals inbox", () => {
  it("shows what waits, the call exactly as asked, and approves it with a comment", { timeout: 20_000 }, async () => {
    let elevated = false;
    const backend = fakeBackend({
      ...signedInRoutes(DECIDER),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: true, rules: [] }),
      "GET /api/approvals": () => json(200, { approvals: [request(7), request(6, { state: "rejected", can_decide: false })], pending: 1 }),
      "POST /api/auth/elevate": () => {
        elevated = true;
        return json(200, { elevated_until: new Date(Date.now() + 600_000).toISOString() });
      },
      "POST /api/approvals/7/approve": (call: RecordedCall) =>
        elevated ? json(200, request(7, { state: "approved", decision_comment: (call.body as { comment: string }).comment })) : problem(403, "elevation_required", "Confirm it's you"),
    });
    const { user, container } = renderConsole("/settings/approvals");
    const table = await findLoadedRegion("Approval requests");
    // What it does in plain words, from the catalogs; the backend's own English stays out of it.
    expect(await within(table).findByText("A change with the power of root: a service, a scheduled command or a web server configuration")).toBeInTheDocument();
    expect(within(table).queryByText("Write a unit file: it runs as root")).not.toBeInTheDocument();
    // Waiting ones by default: the decided one is behind "Decided".
    expect(within(table).queryByText("Rejected")).toBeNull();
    expect(screen.getByText("1 request")).toBeInTheDocument();
    await expectNoAxeViolations(container);

    await user.click(within(table).getByRole("button", { name: "Open request 7" }));
    const drawer = await screen.findByRole("dialog", { name: "Request 7" });
    expect(within(drawer).getByText(/ExecStart=\/usr\/bin\/worker/)).toBeInTheDocument();
    expect(within(drawer).getByText("The worker needs a new flag")).toBeInTheDocument();
    await user.type(within(drawer).getByLabelText(/^Comment/), "Checked with dani");
    await user.click(within(drawer).getByRole("button", { name: "Approve" }));
    const confirm = await screen.findByRole("dialog", { name: "Confirm it's you" });
    await user.type(within(confirm).getByLabelText("Authentication code"), "123456");
    await user.click(within(confirm).getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/approvals/7/approve").at(-1)?.body).toEqual({ comment: "Checked with dani" });
    });
  });

  it("says in plain words which role grant each request is, not the server's English", { timeout: 20_000 }, async () => {
    const grants: [string, string][] = [
      ["access.grant", "Give an account a role on the server, a team or a project"],
      ["team.member", "Add an account to a team, or give a member a higher role"],
      ["access.role_widen", "Give a role more permissions, for everyone who holds it"],
      ["auth.source_roles", "Change the roles a single sign-on provider gives"],
    ];
    fakeBackend({
      ...signedInRoutes(DECIDER),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] }),
      "GET /api/approvals": () =>
        json(200, {
          approvals: grants.map(([action], index) => request(20 + index, { action, kind: "role_change", description: `The server's own sentence for ${action}` })),
          pending: grants.length,
        }),
    });
    renderConsole("/settings/approvals");
    const table = await findLoadedRegion("Approval requests");
    for (const [action, words] of grants) {
      expect(await within(table).findByText(words)).toBeInTheDocument();
      expect(within(table).queryByText(`The server's own sentence for ${action}`)).not.toBeInTheDocument();
    }
    // Not the sentence of an action this console has never heard of.
    expect(within(table).queryByText("A change to who may do what")).not.toBeInTheDocument();
  });

  it("names the installer's token as Activity and the audit trail do, not as the server recorded it", { timeout: 20_000 }, async () => {
    fakeBackend({
      ...signedInRoutes(DECIDER),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: true, rules: [] }),
      "GET /api/approvals": () => json(200, { approvals: [request(9, { requester: { kind: "master", id: "master", name: "master", role: "break_glass" } })], pending: 1 }),
    });
    renderConsole("/settings/approvals");
    const table = await findLoadedRegion("Approval requests");

    // One credential, one name: "The access token", and how it holds the console in the words of the setting, not `master (break_glass)`.
    expect(await within(table).findByText("The access token (Emergencies only)")).toBeInTheDocument();
    expect(within(table).queryByText(/master|break_glass|break-glass/i)).not.toBeInTheDocument();
  });

  it("lets the requester run an approved call from here, sent exactly as it was", { timeout: 20_000 }, async () => {
    const backend = fakeBackend({
      ...signedInRoutes(DECIDER),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] }),
      "GET /api/approvals": () => json(200, { approvals: [request(9, { state: "approved", mine: true, can_decide: false, execute_by: NOW + 1200 })], pending: 0 }),
      "PUT /api/services/worker/config": () => json(200, { saved: true }),
    });
    const { user } = renderConsole("/settings/approvals?view=decided");
    await user.click(await screen.findByRole("button", { name: "Open request 9" }));
    const drawer = await screen.findByRole("dialog", { name: "Request 9" });
    await user.click(within(drawer).getByRole("button", { name: "Run it now" }));
    await waitFor(() => {
      expect(backend.callsTo("PUT /api/services/worker/config")).toHaveLength(1);
    });
    const [call] = backend.callsTo("PUT /api/services/worker/config");
    expect(call?.headers.get("X-Noust-Approval")).toBe("9");
    expect(call?.body).toEqual({ content: "[Service]\nExecStart=/usr/bin/worker" });
  });

  // The off screen was one sentence naming a configuration key, `approval.enabled`, for the operator to go and set. It has a title, what
  // it is in a sentence and the switch with its name, which does what the sentence asked for.
  it("says when approvals are off here, with the switch that turns them on and no configuration key to go and set", async () => {
    let enabled = false;
    const backend = fakeBackend({
      ...signedInRoutes(),
      "GET /api/approvals/policy": () => json(200, { enabled, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] }),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "PATCH /api/config": () => {
        enabled = true;
        return json(200, { message: "ok", path: "approval.enabled", value: true });
      },
    });
    const { user } = renderConsole("/settings/approvals");
    expect(await screen.findByText("Off", { selector: "[data-state]" })).toHaveAttribute("data-state", "stopped");
    // What the switch does and what leaving it off risks are the page's own description, under its title: the switch itself is the
    // page's master switch, in the header, on the title's line, and not a row above the queue (HD-1).
    expect(screen.getByText("Calls that change the server as root wait for a second person, never the one who asked.")).toBeInTheDocument();
    expect(screen.queryByText(/approval\.enabled/)).not.toBeInTheDocument();
    expect(await screen.findByText("Nothing waits for approval.")).toBeInTheDocument();
    const toggle = screen.getByRole("switch", { name: "Ask a second person to approve" });
    expect(toggle).not.toBeChecked();
    expect(within(screen.getByRole("region", { name: "Requests" })).queryByRole("switch")).toBeNull();
    expect(toggle.closest('[data-slot="section-switch"]')).not.toBeNull();
    expect(screen.getByText("Without it, one person can run these calls alone.")).toBeInTheDocument();

    await user.click(toggle);
    await waitFor(() => {
      expect(backend.callsTo("PATCH /api/config").at(-1)?.body).toEqual({ path: "approval.enabled", value: true });
    });
    expect(await screen.findByText("On", { selector: "[data-state]" })).toHaveAttribute("data-state", "running");
  });

  it("asks before it stops asking for a second person", async () => {
    const backend = fakeBackend({
      ...signedInRoutes(),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] }),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "PATCH /api/config": () => json(200, { message: "ok", path: "approval.enabled", value: false }),
    });
    const { user } = renderConsole("/settings/approvals");
    const toggle = await screen.findByRole("switch", { name: "Ask a second person to approve" });
    expect(toggle).toBeChecked();
    await user.click(toggle);
    const question = await screen.findByRole("alertdialog", { name: "Stop asking for a second person?" });
    expect(backend.callsTo("PATCH /api/config")).toHaveLength(0);
    await user.click(within(question).getByRole("button", { name: "Stop asking" }));
    await waitFor(() => {
      expect(backend.callsTo("PATCH /api/config").at(-1)?.body).toEqual({ path: "approval.enabled", value: false });
    });
  });

  // A choice with one answer is not a choice, and a second row of controls is the length Settings > Approvals is held to
  // (e2e/settings-length.spec.ts): who calls is asked where a token or the assistant has made a request, and where a choice is
  // already made, so it can be left.
  describe("the filter of who calls", () => {
    const policy = () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] });

    it("is not drawn while every request on the page was made by a person", async () => {
      fakeBackend({
        ...signedInRoutes(DECIDER),
        "GET /api/approvals/policy": policy,
        "GET /api/approvals": () => json(200, { approvals: [request(7)], pending: 1 }),
      });
      renderConsole("/settings/approvals");
      await findLoadedRegion("Approval requests");
      expect(screen.getByLabelText("Show")).toBeInTheDocument();
      expect(screen.queryByLabelText("Who calls")).toBeNull();
    });

    it("is drawn where a token or the assistant made a request, and asks the server for that class of caller", async () => {
      const backend = fakeBackend({
        ...signedInRoutes(DECIDER),
        "GET /api/approvals/policy": policy,
        "GET /api/approvals": () => json(200, { approvals: [request(7), request(8, { caller: "token", credential: { name: "ci", owner: "dani" } })], pending: 2 }),
      });
      const { user } = renderConsole("/settings/approvals");
      await findLoadedRegion("Approval requests");
      const who = await screen.findByLabelText("Who calls");
      await user.click(within(who).getByRole("radio", { name: "Tokens" }));
      await waitFor(() => {
        expect(backend.callsTo("GET /api/approvals").some((call) => call.search.get("caller") === "token")).toBe(true);
      });
    });

    it("stays while a class is chosen, even when it leaves nothing, so the choice can be undone", async () => {
      fakeBackend({
        ...signedInRoutes(DECIDER),
        "GET /api/approvals/policy": policy,
        "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      });
      renderConsole("/settings/approvals?caller=assistant");
      await findLoadedRegion("Approval requests");
      const who = await screen.findByLabelText("Who calls");
      expect(within(who).getByRole("radio", { name: "The AI assistant" })).toBeChecked();
    });
  });
});

describe("a call that needs a second person", () => {
  it("asks why, files the request, and leaves it waiting without running anything", { timeout: 20_000 }, async () => {
    const backend = fakeBackend({
      ...signedInRoutes(DECIDER),
      "GET /api/approvals/policy": () => json(200, { enabled: true, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: true, rules: [] }),
      "GET /api/approvals/12": () => json(200, request(12, { mine: true, can_decide: false })),
      "POST /api/cron": (call: RecordedCall) =>
        call.headers.has("X-Noust-Reason")
          ? json(
              202,
              { error: "approval_required", detail: "Request 12 is waiting.", hint: null, fields: { approval: "12", state: "requested" }, output: null },
              { "X-Noust-Approval-Request": "12" },
            )
          : problem(400, "approval_reason_required", "Say why: this call needs a second person's approval, and a reason"),
    });
    const { user } = renderConsole("/apps");
    await screen.findByRole("heading", { level: 1, name: "Applications" });
    let outcome: unknown = null;
    await act(async () => {
      void api("POST", "/api/cron", { name: "nightly" }).catch((error: unknown) => {
        outcome = error;
      });
      await Promise.resolve();
    });
    const ask = await screen.findByRole("dialog", { name: "This needs a second person's approval" });
    expect(within(ask).getByText(/POST \/api\/cron/)).toBeInTheDocument();
    // It says where the switch is by the name that place has in the console (the page is Approvals, in Settings), not by a name nobody can find.
    expect(within(ask).getByText(/turn them off in Settings > Approvals\./)).toBeInTheDocument();
    expect(within(ask).queryByText(/Controls/)).not.toBeInTheDocument();
    await user.click(within(ask).getByRole("button", { name: "Ask for approval" }));
    expect(await within(ask).findByText("Say why you need it.")).toBeInTheDocument();
    await user.type(within(ask).getByLabelText(/^Reason/), "Nightly report for finance");
    await user.click(within(ask).getByRole("button", { name: "Ask for approval" }));

    const waiting = await screen.findByRole("dialog", { name: "Waiting for approval" });
    await expectNoAxeViolations(waiting);
    await user.click(within(waiting).getByRole("button", { name: "Leave it waiting" }));
    await waitFor(() => {
      expect(outcome).toMatchObject({ error: "approval_pending", approvalId: "12" });
    });
    expect(decodeURIComponent(backend.callsTo("POST /api/cron")[1]?.headers.get("X-Noust-Reason") ?? "")).toBe("Nightly report for finance");
    expect(backend.callsTo("POST /api/cron")).toHaveLength(2);
  });
});

// With approvals on and nobody holding the role that decides, the first day is a dead end: an invitation waits for a person who does
// not exist, and so does giving the role to someone. The console says it before that happens and where it is happening, from what the
// server already gives (who decides, and how many accounts hold each role).
describe("when nobody could decide", () => {
  const ADMIN = { ...SESSION, grant: null, role: "admin", roles: ["admin"], permissions: [...(SESSION.permissions ?? []), "accounts.read", "settings.read", "settings.manage"] };
  const roleView = (name: string, holders: number) => ({
    name,
    kind: "seeded",
    label: name,
    description: "",
    permissions: ["self"],
    shipped_permissions: ["self"],
    edited: false,
    follows_noust: true,
    protected: false,
    offers: [],
    holders: [],
    holder_count: holders,
    bindings: 0,
    joins_duties: false,
    governing: [],
    running: [],
    can_edit: true,
    can_delete: false,
    can_reset: false,
    can_duplicate: true,
    created_at: 1_790_000_000,
    updated_at: 1_790_000_000,
  });
  const rolesWith = (security: number, admin = 1) => ({ roles: [roleView("viewer", 2), roleView("admin", admin), roleView("security", security)], permissions: {}, owners: 1, duties_apart: false });
  const policy = (enabled: boolean) => ({ enabled, approvers: ["security"], request_hours: 24, execute_minutes: 30, reason_required: false, rules: [] });

  it("says on the page, with approvals on, that nobody holds the role that decides, and where to give it", { timeout: 20_000 }, async () => {
    fakeBackend({
      ...signedInRoutes(ADMIN),
      "GET /api/approvals/policy": () => json(200, policy(true)),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "GET /api/roles": () => json(200, rolesWith(0)),
    });
    renderConsole("/settings/approvals");
    const notice = await screen.findByText("Nobody can approve what waits");
    const block = notice.closest('[data-tone="warning"]');
    if (!(block instanceof HTMLElement)) throw new Error("the warning is not a notice");
    expect(within(block).getByText(/No account holds the role that decides \(Security officer\)/)).toBeInTheDocument();
    // The way out is a link to the place, not the name of it.
    expect(within(block).getByRole("link", { name: "Settings > Accounts" })).toHaveAttribute("href", "/settings/accounts");
  });

  it("is not said while somebody else holds it, nor to a person who may not read the accounts", { timeout: 20_000 }, async () => {
    const backend = fakeBackend({
      ...signedInRoutes(ADMIN),
      "GET /api/approvals/policy": () => json(200, policy(true)),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "GET /api/roles": () => json(200, rolesWith(1)),
    });
    renderConsole("/settings/approvals");
    await findLoadedRegion("Approval requests");
    await waitFor(() => {
      expect(backend.callsTo("GET /api/roles").length).toBeGreaterThan(0);
    });
    expect(screen.queryByText("Nobody can approve what waits")).not.toBeInTheDocument();
  });

  it("says, when the one who holds it is the one asking, that nobody decides their own request", { timeout: 20_000 }, async () => {
    fakeBackend({
      ...signedInRoutes({ ...ADMIN, role: "security", roles: ["security"] }),
      "GET /api/approvals/policy": () => json(200, policy(true)),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "GET /api/roles": () => json(200, rolesWith(1)),
    });
    renderConsole("/settings/approvals");
    expect(await screen.findByText(/Only you hold the role that decides \(Security officer\)/)).toBeInTheDocument();
  });

  it("asks before turning approvals on when nobody else could decide, with the way to give the role first", { timeout: 20_000 }, async () => {
    const backend = fakeBackend({
      ...signedInRoutes(ADMIN),
      "GET /api/approvals/policy": () => json(200, policy(false)),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "GET /api/roles": () => json(200, rolesWith(0)),
      "PATCH /api/config": () => json(200, { message: "ok", path: "approval.enabled", value: true }),
    });
    const { user } = renderConsole("/settings/approvals");
    const toggle = await screen.findByRole("switch", { name: "Ask a second person to approve" });
    await waitFor(() => {
      expect(backend.callsTo("GET /api/roles").length).toBeGreaterThan(0);
    });
    await user.click(toggle);
    const question = await screen.findByRole("alertdialog", { name: "Nobody else could approve yet" });
    expect(backend.callsTo("PATCH /api/config")).toHaveLength(0);
    expect(within(question).getByRole("link", { name: "Settings > Accounts" })).toHaveAttribute("href", "/settings/accounts");
    // Leaving it is one press; going on is a decision, said as one.
    await user.click(within(question).getByRole("button", { name: "Turn on anyway" }));
    await waitFor(() => {
      expect(backend.callsTo("PATCH /api/config").at(-1)?.body).toEqual({ path: "approval.enabled", value: true });
    });
  });

  it("turns approvals on without a question when somebody else holds the role", { timeout: 20_000 }, async () => {
    const backend = fakeBackend({
      ...signedInRoutes(ADMIN),
      "GET /api/approvals/policy": () => json(200, policy(false)),
      "GET /api/approvals": () => json(200, { approvals: [], pending: 0 }),
      "GET /api/roles": () => json(200, rolesWith(1)),
      "PATCH /api/config": () => json(200, { message: "ok", path: "approval.enabled", value: true }),
    });
    const { user } = renderConsole("/settings/approvals");
    const toggle = await screen.findByRole("switch", { name: "Ask a second person to approve" });
    await waitFor(() => {
      expect(backend.callsTo("GET /api/roles").length).toBeGreaterThan(0);
    });
    await user.click(toggle);
    await waitFor(() => {
      expect(backend.callsTo("PATCH /api/config")).toHaveLength(1);
    });
    expect(screen.queryByRole("alertdialog", { name: "Nobody else could approve yet" })).not.toBeInTheDocument();
  });

  it("says in the dialog of a request that waits that nobody holds the role, and what can be done", { timeout: 20_000 }, async () => {
    fakeBackend({
      ...signedInRoutes(ADMIN),
      "GET /api/approvals/policy": () => json(200, policy(true)),
      "GET /api/roles": () => json(200, rolesWith(0)),
      "GET /api/approvals/12": () => json(200, request(12, { mine: true, can_decide: false })),
      "POST /api/cron": (call: RecordedCall) =>
        call.headers.has("X-Noust-Reason")
          ? json(202, { error: "approval_required", detail: "Request 12 is waiting.", hint: null, fields: { approval: "12", state: "requested" }, output: null }, { "X-Noust-Approval-Request": "12" })
          : problem(400, "approval_reason_required", "Say why: this call needs a second person's approval, and a reason"),
    });
    const { user } = renderConsole("/apps");
    await screen.findByRole("heading", { level: 1, name: "Applications" });
    await act(async () => {
      void api("POST", "/api/cron", { name: "nightly" }).catch(() => undefined);
      await Promise.resolve();
    });
    const ask = await screen.findByRole("dialog", { name: "This needs a second person's approval" });
    await user.type(within(ask).getByLabelText(/^Reason/), "Nightly report for finance");
    await user.click(within(ask).getByRole("button", { name: "Ask for approval" }));
    const waiting = await screen.findByRole("dialog", { name: "Waiting for approval" });
    expect(await within(waiting).findByText("Nobody can approve what waits")).toBeInTheDocument();
    // This dialog is above the router, which a link needs: the places are named in words, as the dialog before it names where to turn approvals off.
    expect(within(waiting).getByText(/Settings > Accounts/)).toBeInTheDocument();
    expect(within(waiting).queryByRole("link", { name: "Settings > Accounts" })).not.toBeInTheDocument();
  });
});

describe("running a held call again", () => {
  it("rebuilds the call from its snapshot, query and node included", () => {
    expect(
      callFromSnapshot({
        method: "POST",
        path: "/api/nodes/web-2/api/databases/query",
        parameters: { method: "POST", path: "/api/nodes/web-2/api/databases/query", query: [["engine", "postgresql"]], body: { sql: "DELETE FROM carts", mode: "write" } },
      }),
    ).toEqual({ method: "POST", target: "/api/nodes/web-2/api/databases/query?engine=postgresql", body: { sql: "DELETE FROM carts", mode: "write" }, node: "web-2" });
  });

  it("refuses a snapshot a secret was taken out of, or one too large to hold", () => {
    expect(callFromSnapshot({ method: "PUT", path: "/api/apps/x/env", parameters: { body: { variables: { TOKEN: "***" } } } })).toBeNull();
    expect(callFromSnapshot({ method: "PUT", path: "/api/x", parameters: { body: { bytes: 90000, sha256: "ab", shown: false } } })).toBeNull();
    expect(callFromSnapshot({ method: "GET", path: "/api/x", parameters: {} })).toBeNull();
  });

  it("keeps the inbox's filters in the URL, and nothing else", () => {
    expect(validateApprovalsSearch({ view: "decided", mine: "true", other: 1 })).toEqual({ view: "decided", mine: true });
    expect(validateApprovalsSearch({ view: "nonsense" })).toEqual({});
  });
});
