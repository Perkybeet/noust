/**
 * Cron against the real backend: the seeded jobs, creating one and seeing its next run,
 * running one now, enabling and disabling it, and its run history.
 */

import { confirmItsYou, expect, expectNoA11yViolations, settle, signIn, test, toasts } from "./fixtures";

test("lists the seeded jobs with their schedule and next run, and passes axe", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/cron");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Scheduled tasks");

  const table = page.getByRole("region", { name: /^Scheduled tasks/ });
  await expect(table.getByText("sitemap", { exact: true })).toBeVisible();
  await expect(table.getByText("cleanup-tmp", { exact: true })).toBeVisible();

  await settle(page);
  await expectNoA11yViolations(page, "the scheduled tasks list");
});

test("creates a task that runs every day and sees it listed with a next run", async ({ page, consoleServer, problems }) => {
  // A cron job runs as root on a schedule: creating one needs sudo mode, asked for on submit.
  problems.expect(/status of 403 .* \/api\/cron$/);
  await signIn(page, consoleServer, "/cron");
  await page.getByRole("button", { name: "New task" }).click();
  const dialog = page.getByRole("dialog", { name: "New scheduled task" });
  await expectNoA11yViolations(page, "the new task dialog");

  await dialog.getByLabel("Name", { exact: true }).fill("e2e-report");
  await dialog.getByLabel("Command", { exact: true }).fill("/usr/bin/noust backup create example.com");

  const created = page.waitForResponse(
    (response) => response.url().endsWith("/api/cron") && response.request().method() === "POST" && response.status() !== 403,
  );
  await dialog.getByRole("button", { name: "Create task" }).click();
  await confirmItsYou(page, consoleServer);
  const response = await created;
  expect(response.status()).toBe(201);
  const body = (await response.json()) as { job: { next_run: string } | null };
  expect(body.job?.next_run).toBeTruthy();

  await expect(toasts(page).getByText("Created e2e-report")).toBeVisible();
  const row = page.getByRole("row").filter({ has: page.getByText("e2e-report", { exact: true }) });
  await expect(row).toBeVisible();
  await expect(row.getByText("Every day at 02:00")).toBeVisible();
});

test("previews the schedule live before saving: normalised calendar, next runs, and a refusal inline", async ({ page, consoleServer, problems }) => {
  // The invalid custom expression below is refused by the request model's own character-set
  // check, expected here the same way an elevation-gated save's first, refused attempt is.
  problems.expect(/status of 422 .*\/api\/cron\/preview$/);
  await signIn(page, consoleServer, "/cron");
  await page.getByRole("button", { name: "New task" }).click();
  const dialog = page.getByRole("dialog", { name: "New scheduled task" });

  // Daily is the default preset; the preview fires without anything else being filled in.
  await expect(dialog.getByText("Every day at 02:00", { exact: true })).toBeVisible();
  await expect(dialog.getByText("*-*-* 02:00:00", { exact: true })).toHaveCount(0);
  await expect(dialog.getByRole("listitem")).toHaveCount(5);
  await expectNoA11yViolations(page, "the new task dialog with a schedule preview");

  await dialog.getByRole("combobox", { name: "Repeats" }).click();
  await page.getByRole("option", { name: "Every hour" }).click();
  await expect(dialog.getByText("Every hour, on the hour", { exact: true })).toBeVisible();

  await dialog.getByRole("combobox", { name: "Repeats" }).click();
  await page.getByRole("option", { name: "Custom" }).click();
  // Character-set validation, not systemd's own: refused before it is ever asked to parse it.
  await dialog.getByLabel("Calendar expression", { exact: true }).fill("bogus!");
  await expect(dialog.getByText(/Invalid cron schedule/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Create task" })).toBeVisible();
  await expectNoA11yViolations(page, "the new task dialog with an invalid schedule");
});

test("runs a job now, and its history opens with the run", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/cron");
  await page.getByRole("button", { name: "Actions for sitemap" }).click();
  const started = page.waitForResponse((response) => response.url().endsWith("/api/cron/sitemap/run"));
  await page.getByRole("menuitem", { name: "Run now" }).click();
  expect((await started).status()).toBe(200);
  await expect(toasts(page).getByText("Started sitemap")).toBeVisible();

  // A row opens its history.
  await page.getByRole("button", { name: /^sitemap/ }).click();
  const drawer = page.getByRole("dialog", { name: "Runs of sitemap" });
  await expect(drawer).toBeVisible();
  await expectNoA11yViolations(page, "the runs drawer");
});

test("disables and re-enables a job's timer", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/cron");
  await page.getByRole("button", { name: "Actions for cleanup-tmp" }).click();
  const disabled = page.waitForResponse((response) => response.url().endsWith("/api/cron/cleanup-tmp/disable"));
  await page.getByRole("menuitem", { name: "Disable" }).click();
  expect((await disabled).status()).toBe(200);
  await expect(toasts(page).getByText("Disabled cleanup-tmp")).toBeVisible();

  // Enabled is a setting, not a state: a paused job says so, neutrally, where its next run would be.
  const row = page.getByRole("row").filter({ has: page.getByText("cleanup-tmp", { exact: true }) });
  const nextRun = row.getByRole("cell").nth(3);
  await expect(nextRun.getByText("Disabled")).toBeVisible();

  await page.getByRole("button", { name: "Actions for cleanup-tmp" }).click();
  const enabled = page.waitForResponse((response) => response.url().endsWith("/api/cron/cleanup-tmp/enable"));
  await page.getByRole("menuitem", { name: "Enable" }).click();
  expect((await enabled).status()).toBe(200);
  await expect(nextRun.getByText("Disabled")).toHaveCount(0);
  await expect(nextRun.locator("time")).toBeVisible();
});
