import { act, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setLocale } from "../../app/locale";
import { expectNoAxeViolations } from "../../test/axe";
import { renderConsole } from "../../test/console";
import { fakeBackend, json, problem, signedInRoutes } from "../../test/fakes";
import type { RecordedCall, RouteHandler } from "../../test/fakes";
import { findLoadedRegion } from "../../test/regions";

/** A screen as wide as a desktop's: tables are tables, not the phone's card rows. */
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

/** The calendar `POST /api/cron/preview` normalises each alias to, for a believable preview. */
const CALENDAR_OF: Record<string, string> = {
  hourly: "*-*-* *:00:00",
  daily: "*-*-* 02:00:00",
  weekly: "Mon *-*-* 02:00:00",
  monthly: "*-*-01 02:00:00",
};

/**
 * Answers `POST /api/cron/preview` the way the real endpoint does: a calendar and next runs
 * for a known alias or expression, and the request model's own 422 (generic `detail`, the
 * real message keyed by field name in `fields`) for anything holding a character a calendar
 * expression must not - the same shape a schedule containing "bogus!" gets from the real
 * `validate_cron_calendar`, before systemd is ever asked.
 */
function previewRoute(call: RecordedCall) {
  const schedule = (call.body as { schedule?: string } | undefined)?.schedule ?? "";
  if (/[^A-Za-z0-9*\-/,:. ]/.test(schedule)) {
    return problem(422, "validation_error", "Validation failed", {
      fields: {
        schedule: `Invalid cron schedule: '${schedule}'. A calendar expression may only contain letters, digits and '*-/,:. '.`,
      },
    });
  }
  return json(200, {
    calendar: CALENDAR_OF[schedule] ?? schedule,
    next_runs: ["2026-09-27T02:00:00+00:00", "2026-09-28T02:00:00+00:00"],
  });
}

const JOBS = [
  {
    name: "nightly-backup",
    command: "noust backup create shop.example.com",
    user: "shop",
    working_directory: "/var/www/shop",
    app_domain: "shop.example.com",
    schedule: "daily",
    on_calendar: "*-*-* 02:00:00",
    enabled: true,
    next_run: "Fri 2026-09-26 02:00:00 UTC",
    last_run: "Thu 2026-09-25 02:00:00 UTC",
    last_exit_code: 0,
    last_result: "success",
  },
  {
    name: "hourly-sync",
    command: "rsync -a /a /b",
    user: "shop",
    working_directory: "",
    app_domain: "",
    schedule: "hourly",
    on_calendar: "*-*-* *:00:00",
    enabled: false,
    next_run: "pending",
    last_run: "never",
    last_exit_code: null,
    last_result: "never ran",
  },
];

async function cronAt(path = "/cron", extra: Record<string, RouteHandler> = {}) {
  const backend = fakeBackend({
    ...signedInRoutes(),
    "GET /api/cron": () => json(200, { jobs: JOBS, total: JOBS.length }),
    "GET /api/cron/history": () => json(200, { items: [], total: 0, days: 30, zone: "UTC" }),
    "POST /api/cron/preview": previewRoute,
    ...extra,
  });
  const harness = renderConsole(path);
  await screen.findByRole("heading", { level: 1, name: "Scheduled tasks" });
  const table = await findLoadedRegion(/Scheduled tasks/);
  return { ...harness, backend, table };
}

describe("the cron jobs list", () => {
  it("lists every seeded job with how its last run ended, its schedule in words and its next run", async () => {
    const { table } = await cronAt();
    const enabledRow = (await within(table).findByText("nightly-backup")).closest("tr");
    if (!enabledRow) throw new Error("no row");
    expect(within(enabledRow).getByText("Succeeded")).toBeInTheDocument();
    expect(within(enabledRow).getByText("Every day at 02:00")).toBeInTheDocument();
    expect(within(enabledRow).getByText("noust backup create shop.example.com")).toBeInTheDocument();

    const disabledRow = within(table).getByText("hourly-sync").closest("tr");
    if (!disabledRow) throw new Error("no row");
    // A paused job says so where its next run would be, as an off at a glance: grey, a ring.
    expect(within(disabledRow).getByText("Disabled")).toHaveAttribute("data-state", "stopped");
    expect(within(disabledRow).getByText("Never run")).toBeInTheDocument();
    expect(within(disabledRow).getByText("Every hour, on the hour")).toBeInTheDocument();
    expect(screen.getByText("2 tasks")).toBeInTheDocument();
    expect(screen.queryByText("noust cron list")).not.toBeInTheDocument();
  });

  it("opens a job's run history from its row", async () => {
    const { user, table } = await cronAt("/cron", {
      "GET /api/cron/nightly-backup/runs": () =>
        json(200, { name: "nightly-backup", runs: [{ started: "2026-09-25T02:00:00+00:00", exit_code: 0, success: true, output: "done" }] }),
    });
    await user.click(await within(table).findByRole("button", { name: /^nightly-backup/ }));
    const drawer = await screen.findByRole("dialog", { name: "Runs of nightly-backup" });
    expect(await within(drawer).findByText("Exit 0")).toBeInTheDocument();
  });

  it("says which occurrences did not run, beside the run history", async () => {
    const ledger = {
      name: "nightly-backup",
      schedule: "*-*-* 02:00:00",
      enabled: true,
      since: 1_790_000_000,
      until: 1_790_600_000,
      ran: 1,
      late: 1,
      missed: 1,
      occurrences: [
        { at: 1_790_100_000, status: "ran", ran_at: 1_790_100_005, reason: "" },
        { at: 1_790_186_400, status: "late", ran_at: 1_790_200_000, reason: "" },
        { at: 1_790_272_800, status: "missed", ran_at: null, reason: "server_off" },
      ],
    };
    const { user, table } = await cronAt("/cron", {
      "GET /api/cron/nightly-backup/runs": () => json(200, { name: "nightly-backup", runs: [] }),
      "GET /api/cron/nightly-backup/ledger": () => json(200, ledger),
    });
    await user.click(await within(table).findByRole("button", { name: /^nightly-backup/ }));

    const drawer = await screen.findByRole("dialog", { name: "Runs of nightly-backup" });
    expect(await within(drawer).findByText("1 missed and 1 late in the last 7 days")).toBeInTheDocument();
    const list = within(drawer).getByRole("list", { name: "Occurrences that did not run on time" });
    expect(within(list).getByText("did not run: the server was off")).toBeInTheDocument();
    expect(within(list).getByText("ran late: made up afterwards")).toBeInTheDocument();
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    await expectNoAxeViolations(drawer);
  });

  it("says in a word that every occurrence ran, and nothing for a job with nothing due", async () => {
    const ran = { at: 1_790_100_000, status: "ran", ran_at: 1_790_100_005, reason: "" };
    const base = { name: "nightly-backup", schedule: "*-*-* 02:00:00", since: 1, until: 2, ran: 1, late: 0, missed: 0 };
    const { user, table } = await cronAt("/cron", {
      "GET /api/cron/nightly-backup/runs": () => json(200, { name: "nightly-backup", runs: [] }),
      "GET /api/cron/nightly-backup/ledger": () => json(200, { ...base, enabled: true, occurrences: [ran] }),
    });
    await user.click(await within(table).findByRole("button", { name: /^nightly-backup/ }));

    const drawer = await screen.findByRole("dialog", { name: "Runs of nightly-backup" });
    expect(await within(drawer).findByText("The one occurrence due in the last 7 days ran on time.")).toBeInTheDocument();
  });

  it("speaks Spanish in the ledger", async () => {
    const ledger = {
      name: "nightly-backup",
      schedule: "*-*-* 02:00:00",
      enabled: true,
      since: 1,
      until: 2,
      ran: 0,
      late: 0,
      missed: 1,
      occurrences: [{ at: 1_790_272_800, status: "missed", ran_at: null, reason: "server_off" }],
    };
    const { user, table } = await cronAt("/cron", {
      "GET /api/cron/nightly-backup/runs": () => json(200, { name: "nightly-backup", runs: [] }),
      "GET /api/cron/nightly-backup/ledger": () => json(200, ledger),
    });
    await act(() => setLocale("es"));
    await user.click(await within(table).findByRole("button", { name: /^nightly-backup/ }));

    expect(await screen.findByText("1 sin ejecutarse y 0 tarde en los últimos 7 días")).toBeInTheDocument();
    expect(screen.getByText("no se ejecutó: el servidor estaba apagado")).toBeInTheDocument();
  });

  it("says what is missing when a job is saved without a name or command, instead of a disabled button", async () => {
    const { user, backend, table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    const create = within(dialog).getByRole("button", { name: "Create task" });
    expect(create).toBeEnabled();
    await user.click(create);
    expect(await within(dialog).findByText("Enter a name for the task.")).toBeInTheDocument();
    expect(within(dialog).getByText("Enter the command to run.")).toBeInTheDocument();
    expect(backend.callsTo("POST /api/cron")).toHaveLength(0);
  });

  it("filters by the search box, written into the URL", async () => {
    const { table, location } = await cronAt();
    await within(table).findByText("nightly-backup");
    const user = (await import("@testing-library/user-event")).default.setup();
    await user.type(screen.getByRole("searchbox", { name: "Search scheduled tasks" }), "hourly");
    await waitFor(() => {
      expect(location().search).toEqual({ q: "hourly" });
    });
    expect(within(table).queryByText("nightly-backup")).not.toBeInTheDocument();
  });

  it("creates a job through POST /api/cron and reports the next run", async () => {
    const { user, backend, table } = await cronAt("/cron", {
      "POST /api/cron": () =>
        json(201, {
          success: true,
          message: "Cron job e2e-report created",
          job: { ...JOBS[0], name: "e2e-report", next_run: "Fri 2026-09-26 02:00:00 UTC" },
        }),
    });
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "e2e-report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/noust backup create example.com");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    // Every day at 02:00 is what the dialog opens on: the console writes the calendar, and the preview above
    // the button is what shows the operator what it means.
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ name: "e2e-report", schedule: "*-*-* 02:00:00" });
    expect(await screen.findByText("Created e2e-report")).toBeInTheDocument();
  });

  it("ties a new task to an application chosen when it is created, and offers its service then", async () => {
    const { user, backend } = await cronAt("/cron", {
      "POST /api/cron": () =>
        json(201, { success: true, message: "created", job: { ...JOBS[0], name: "migrate" } }),
    });
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "migrate");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "python manage.py migrate --noinput");
    // Nothing of an application until one is chosen, and no service to choose in either.
    expect(within(dialog).getByRole("combobox", { name: /Application/ })).toHaveTextContent("None: a task of the server");
    await user.click(within(dialog).getByRole("button", { name: "More options" }));
    expect(within(dialog).queryByRole("textbox", { name: /^Service/ })).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole("combobox", { name: /Application/ }));
    await user.click(await screen.findByRole("option", { name: "admin.example.com" }));
    expect(await within(dialog).findByRole("textbox", { name: /^Service/ })).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));

    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({
      name: "migrate",
      command: "python manage.py migrate --noinput",
      app_domain: "admin.example.com",
    });
  });

  it("sends no application for a task that was not tied to one", async () => {
    const { user, backend } = await cronAt("/cron", {
      "POST /api/cron": () => json(201, { success: true, message: "created", job: { ...JOBS[0], name: "plain" } }),
    });
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "plain");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/true");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).not.toHaveProperty("app_domain");
  });

  it("changes the application of a task that is edited", async () => {
    const job = JOBS[0];
    if (!job) throw new Error("no seeded job");
    const { user, backend, table } = await cronAt("/cron", {
      "GET /api/cron": () => json(200, { jobs: [job], total: 1 }),
      "POST /api/cron": () => json(201, { success: true, message: "saved", job }),
    });
    const row = (await within(table).findByText(job.name)).closest("tr");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: `Actions for ${job.name}` }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: `Edit ${job.name}` });
    expect(within(dialog).getByRole("combobox", { name: /Application/ })).toHaveTextContent("shop.example.com");
    await user.click(within(dialog).getByRole("combobox", { name: /Application/ }));
    await user.click(await screen.findByRole("option", { name: "None: a task of the server" }));
    await user.click(within(dialog).getByRole("button", { name: "Save task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).not.toHaveProperty("app_domain");
  });

  it("schedules a task the way a person says it: how often, and at what time", async () => {
    const { user, backend } = await cronAt("/cron", {
      "POST /api/cron": () => json(201, { success: true, message: "created", job: JOBS[0] }),
    });
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/report");
    await user.click(within(dialog).getByRole("combobox", { name: "Repeats" }));
    await user.click(await screen.findByRole("option", { name: "Every week" }));
    await user.click(within(dialog).getByRole("combobox", { name: "Day of the week" }));
    await user.click(await screen.findByRole("option", { name: "Friday" }));
    const time = within(dialog).getByLabelText("At");
    await user.clear(time);
    await user.type(time, "18:05");
    // The preview reads what the console wrote, in words: the expression is systemd's own text, which the words already say.
    expect(await within(dialog).findByText("Every Friday at 18:05", {}, { timeout: 2000 })).toBeInTheDocument();
    expect(within(dialog).queryByText("Fri *-*-* 18:05:00")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(backend.callsTo("POST /api/cron")).toHaveLength(1));
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ schedule: "Fri *-*-* 18:05:00" });
  });

  it("says a time that is not one where it is typed, instead of sending it", async () => {
    const { user, backend } = await cronAt();
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/report");
    await user.clear(within(dialog).getByLabelText("At"));
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    expect(await within(dialog).findByText("Give a time such as 03:30.")).toBeInTheDocument();
    expect(backend.callsTo("POST /api/cron")).toHaveLength(0);
  });

  it("opens a task on the choice its calendar says, and keeps a calendar it cannot say as the person wrote it", async () => {
    const weekly = { ...JOBS[0], name: "weekly", schedule: "custom", on_calendar: "Wed *-*-* 18:05:00" };
    const odd = { ...JOBS[0], name: "odd", schedule: "custom", on_calendar: "Mon..Fri *-*-* 09:00:00" };
    const { user, table } = await cronAt("/cron", { "GET /api/cron": () => json(200, { jobs: [weekly, odd], total: 2 }) });
    const row = (await within(table).findByText("weekly")).closest("tr");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: "Actions for weekly" }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit weekly" });
    expect(within(dialog).getByRole("combobox", { name: "Repeats" })).toHaveTextContent("Every week");
    expect(within(dialog).getByRole("combobox", { name: "Day of the week" })).toHaveTextContent("Wednesday");
    expect(within(dialog).getByLabelText("At")).toHaveValue("18:05");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    const oddRow = (await within(table).findByText("odd")).closest("tr");
    if (!oddRow) throw new Error("no row");
    await user.click(within(oddRow).getByRole("button", { name: "Actions for odd" }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const custom = await screen.findByRole("dialog", { name: "Edit odd" });
    expect(within(custom).getByRole("combobox", { name: "Repeats" })).toHaveTextContent("Custom");
    expect(within(custom).getByRole("textbox", { name: "Calendar expression" })).toHaveValue("Mon..Fri *-*-* 09:00:00");
  });

  it("edits the command as the operator typed it and saves it back unchanged", async () => {
    // The API answers the command as typed, not the unit's escaped ExecStart ($$HOME, 50%%):
    // the dialog shows that and sends it back as-is, so a save without changes changes nothing.
    const typed = "/bin/sh -c 'echo \"$HOME\" 50%'";
    const job = { ...JOBS[1], name: "report", command: typed };
    const { user, backend, table } = await cronAt("/cron", {
      "GET /api/cron": () => json(200, { jobs: [job], total: 1 }),
      "POST /api/cron": () => json(201, { success: true, message: "Cron job report created", job }),
    });
    const row = (await within(table).findByText("report")).closest("tr");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: "Actions for report" }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit report" });
    expect(within(dialog).getByLabelText("Command", { exact: true })).toHaveValue(typed);
    await user.click(within(dialog).getByRole("button", { name: "Save task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ name: "report", command: typed });
  });

  it("keeps a job's application when it is saved again", async () => {
    const job = JOBS[0];
    if (!job) throw new Error("no seeded job");
    const { user, backend, table } = await cronAt("/cron", {
      "GET /api/cron": () => json(200, { jobs: [job], total: 1 }),
      "POST /api/cron": () => json(201, { success: true, message: "saved", job }),
    });
    const row = (await within(table).findByText(job.name)).closest("tr");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: `Actions for ${job.name}` }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: `Edit ${job.name}` });
    await user.click(within(dialog).getByRole("button", { name: "Save task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ app_domain: "shop.example.com" });
  });

  it("has no time limit until a person chooses one, and then sends it as seconds", async () => {
    const { user, backend } = await cronAt("/cron", {
      "POST /api/cron": () => json(201, { success: true, message: "created", job: JOBS[1] }),
    });
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/report");
    await user.click(within(dialog).getByRole("button", { name: "More options" }));
    // A limit is a choice, not an empty box that means none: the number appears when it is chosen.
    expect(within(dialog).queryByRole("textbox", { name: /Longest it may run/ })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: /Stop it if it runs too long/ }));
    const limit = within(dialog).getByRole("textbox", { name: /Longest it may run/ });
    expect(limit).toHaveValue("3600");
    await user.clear(limit);
    await user.type(limit, "900");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ name: "report", timeout: 900 });
    expect(backend.callsTo("POST /api/cron")[0]?.body).not.toHaveProperty("service");
  });

  it("sends no limit when none was chosen", async () => {
    const { user, backend } = await cronAt("/cron", {
      "POST /api/cron": () => json(201, { success: true, message: "created", job: JOBS[1] }),
    });
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/report");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(backend.callsTo("POST /api/cron")).toHaveLength(1));
    expect(backend.callsTo("POST /api/cron")[0]?.body).not.toHaveProperty("timeout");
  });

  it("refuses a time limit that is not seconds from 1 to 86400 where it is typed", async () => {
    const { user, backend } = await cronAt();
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.type(within(dialog).getByLabelText("Name", { exact: true }), "report");
    await user.type(within(dialog).getByLabelText("Command", { exact: true }), "/usr/bin/report");
    await user.click(within(dialog).getByRole("button", { name: "More options" }));
    await user.click(within(dialog).getByRole("checkbox", { name: /Stop it if it runs too long/ }));
    const limit = within(dialog).getByRole("textbox", { name: /Longest it may run/ });
    await user.clear(limit);
    await user.type(limit, "90000");
    await user.click(within(dialog).getByRole("button", { name: "Create task" }));
    expect(await within(dialog).findByText("Give a whole number of seconds from 1 to 86400.")).toBeInTheDocument();
    expect(backend.callsTo("POST /api/cron")).toHaveLength(0);
  });

  it("offers the service of a job's stack, with what it has, and keeps it when saved", async () => {
    const seeded = JOBS[0];
    if (!seeded) throw new Error("no seeded job");
    const job = { ...seeded, service: "web", timeout: 60 };
    const { user, backend, table } = await cronAt("/cron", {
      "GET /api/cron": () => json(200, { jobs: [job], total: 1 }),
      "POST /api/cron": () => json(201, { success: true, message: "saved", job }),
    });
    const row = (await within(table).findByText(job.name)).closest("tr");
    if (!row) throw new Error("no row");
    await user.click(within(row).getByRole("button", { name: `Actions for ${job.name}` }));
    await user.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: `Edit ${job.name}` });
    // What differs from the defaults is open from the start: nobody has to look for it.
    expect(within(dialog).getByRole("textbox", { name: /^Service/ })).toHaveValue("web");
    expect(within(dialog).getByRole("checkbox", { name: /Stop it if it runs too long/ })).toBeChecked();
    expect(within(dialog).getByRole("textbox", { name: /Longest it may run/ })).toHaveValue("60");
    await user.click(within(dialog).getByRole("button", { name: "Save task" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/cron")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/cron")[0]?.body).toMatchObject({ service: "web", timeout: 60 });
  });

  it("does not offer a service to a job that belongs to no application", async () => {
    const { user } = await cronAt();
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await user.click(within(dialog).getByRole("button", { name: "More options" }));
    expect(within(dialog).queryByRole("textbox", { name: /^Service/ })).not.toBeInTheDocument();
  });

  it("invites the first job on a machine with none scheduled", async () => {
    fakeBackend({ ...signedInRoutes(), "GET /api/cron": () => json(200, { jobs: [], total: 0 }) });
    renderConsole("/cron");
    expect(await screen.findByRole("heading", { level: 2, name: "Schedule your first task" })).toBeInTheDocument();
  });

  it("has no accessibility violations", async () => {
    const { table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await expectNoAxeViolations(screen.getByRole("main"));
  });
});

describe("the new job dialog's schedule preview", () => {
  it("previews the normalised calendar and next runs, debounced, as a preset is chosen", async () => {
    const { user, table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });

    // Daily is the dialog's default preset: said in words, and systemd's expression is not drawn beneath what already says it.
    expect(await within(dialog).findByText("Every day at 02:00", {}, { timeout: 2000 })).toBeInTheDocument();
    expect(within(dialog).queryByText("*-*-* 02:00:00")).not.toBeInTheDocument();
    expect(within(dialog).getAllByRole("listitem")).toHaveLength(2);

    await user.click(within(dialog).getByRole("combobox", { name: "Repeats" }));
    await user.click(await screen.findByRole("option", { name: "Every hour" }));

    await waitFor(
      () => {
        expect(within(dialog).getByText("Every hour, on the hour")).toBeInTheDocument();
      },
      { timeout: 2000 },
    );
  });

  it("shows systemd's own refusal inline beside the field for an invalid custom expression, without a toast", async () => {
    const { user, table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });

    await user.click(within(dialog).getByRole("combobox", { name: "Repeats" }));
    await user.click(await screen.findByRole("option", { name: "Custom" }));
    await user.type(within(dialog).getByRole("textbox", { name: "Calendar expression" }), "bogus!");

    expect(await within(dialog).findByText(/Invalid cron schedule/, {}, { timeout: 2000 })).toBeInTheDocument();
    // Inline beside the field, not a toast: the notification tray stays empty.
    expect(within(screen.getByRole("region", { name: "Notifications" })).queryByText(/systemd rejected/)).not.toBeInTheDocument();
  });

  it("never shows a stale preview: only the most recently typed schedule's result is on screen", async () => {
    const { user, table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });

    await user.click(within(dialog).getByRole("combobox", { name: "Repeats" }));
    await user.click(await screen.findByRole("option", { name: "Custom" }));
    const calendar = within(dialog).getByRole("textbox", { name: "Calendar expression" });
    await user.type(calendar, "weekly-ish");
    await user.clear(calendar);
    await user.type(calendar, "*-*-* 03:00:00");

    await waitFor(
      () => {
        expect(within(dialog).getByText("Every day at 03:00")).toBeInTheDocument();
      },
      { timeout: 2000 },
    );
    expect(within(dialog).queryByText(/systemd rejected the schedule/)).not.toBeInTheDocument();
  });

  it("has no accessibility violations with the preview shown", async () => {
    const { user, table } = await cronAt();
    await within(table).findByText("nightly-backup");
    await user.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New scheduled task" });
    await within(dialog).findByText("Every day at 02:00", {}, { timeout: 2000 });
    await expectNoAxeViolations(dialog);
  });
});

describe("the cron jobs list in Spanish", () => {
  it("lists jobs, opens the new job dialog and shows the run history in Spanish, with no accessibility violations", async () => {
    await act(() => setLocale("es"));
    fakeBackend({ ...signedInRoutes(), "GET /api/cron": () => json(200, { jobs: JOBS, total: JOBS.length }), "POST /api/cron/preview": previewRoute });
    const { user, container } = renderConsole("/cron");
    await screen.findByRole("heading", { level: 1, name: "Tareas programadas" });
    const table = await findLoadedRegion(/Tareas programadas/);
    const enabledRow = (await within(table).findByText("nightly-backup")).closest("tr");
    if (!enabledRow) throw new Error("no row");
    expect(within(enabledRow).getByText("Correcta")).toBeInTheDocument();
    expect(within(enabledRow).getByText("Cada día a las 02:00")).toBeInTheDocument();
    await expectNoAxeViolations(screen.getByRole("main"));

    await user.click(screen.getByRole("button", { name: "Nueva tarea" }));
    const dialog = await screen.findByRole("dialog", { name: "Nueva tarea programada" });
    expect(within(dialog).getByRole("button", { name: "Crear tarea" })).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Cancelar" }));

    await user.click(within(enabledRow).getByRole("button", { name: "Acciones de nightly-backup" }));
    await user.click(await screen.findByRole("menuitem", { name: "Ver ejecuciones" }));
    const drawer = await screen.findByRole("dialog", { name: "Ejecuciones de nightly-backup" });
    expect(drawer).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });
});
