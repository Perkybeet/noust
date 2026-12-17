/**
 * A page that is about a server asks that server, never the central (item 232), walked from the outside with a real browser on the real
 * backend. The central is the one the owner runs, a hub in a container told to deploy containers on its machine's Docker
 * (`--host-profile container --deploy-here containers`), and `web-2` is a server like any other: it has timers, a web server and
 * certificates of its own. The two pages that told it otherwise are the ones that read the central's table under the node's name:
 * Backups > Schedules, which listed the NAS's own tasks and said the node has no timers, and the new application, which asked
 * for no domain and sent `ssl: false`.
 *
 * `NOUST_E2E_SHOTS=<folder>` also writes the screens it looks at, in both themes, at 1440x900 and at 390px.
 */

import type { Page } from "@playwright/test";
import path from "node:path";

import { confirmItsYou, expect, expectNoA11yViolations, settle, signIn, startConsoleServer, test as base } from "./fixtures";
import type { RunningServer } from "./fixtures";

interface Fleet {
  central: RunningServer;
  node: RunningServer;
}

const test = base.extend<object, { fleet: Fleet }>({
  fleet: [
    // eslint-disable-next-line no-empty-pattern -- Playwright requires the destructuring form
    async ({}, use) => {
      const node = await startConsoleServer([]);
      // A central that manages a server refuses to while its own sign-in has no second factor.
      const central = await startConsoleServer([
        "--hostname",
        "nas-casa",
        "--totp",
        "--backup-codes",
        "2500",
        "--central-role",
        "hub",
        "--host-profile",
        "container",
        "--deploy-here",
        "containers",
        "--fleet-node",
        `web-2=127.0.0.1:${new URL(node.url).port}`,
      ]);
      try {
        await use({ central, node });
      } finally {
        await Promise.all([central.stop(), node.stop()]);
      }
    },
    { scope: "worker", timeout: 180_000 },
  ],
  // The pages of the test are this central's, not the worker's own server.
  baseURL: async ({ fleet }, use) => {
    await use(fleet.central.url);
  },
});

test.use({ viewport: { width: 1440, height: 900 } });

const TASKS = "Tasks Noust runs by itself";

/** Where the screens go when asked for: the theme and the width are in the name. */
async function shoot(page: Page, name: string, theme: string): Promise<void> {
  const folder = process.env.NOUST_E2E_SHOTS;
  if (folder === undefined || folder === "") return;
  const wide = page.viewportSize() ?? { width: 1440, height: 900 };
  await page.screenshot({ path: path.join(folder, `${name}-${theme}-${String(wide.width)}.png`) });
  await page.setViewportSize({ width: 390, height: 844 });
  await settle(page);
  await page.screenshot({ path: path.join(folder, `${name}-${theme}-390.png`) });
  await page.setViewportSize(wide);
  await settle(page);
}

test.describe("with web-2 chosen on the central of a NAS that deploys containers", () => {
  test("Backups > Schedules is web-2's own: it does not list the NAS's tasks nor say web-2 has no timers", async ({ page, fleet }, testInfo) => {
    await signIn(page, fleet.central, "/n/web-2/backups/schedules");
    await expect(page.getByRole("button", { name: "Server: web-2" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Backups" })).toBeVisible();
    await settle(page);
    // The central's own task list is `/api/central/schedule`, whichever server is chosen: a page that mounts it asks the central.
    await expect(page.getByRole("list", { name: TASKS })).toHaveCount(0);
    await expect(page.getByText("What Noust runs by itself")).toHaveCount(0);
    await expect(page.getByText(/This machine has no timers/)).toHaveCount(0);
    await expectNoA11yViolations(page, "Backups > Schedules on web-2");
    await shoot(page, "copias-nodo", testInfo.project.name);
  });

  test("the same page on the central itself still says what it runs by itself", async ({ page, fleet }, testInfo) => {
    await signIn(page, fleet.central, "/backups/schedules");
    await expect(page.getByRole("button", { name: /^Server: nas-casa/ })).toBeVisible();
    await expect(page.getByRole("list", { name: TASKS })).toBeVisible();
    await expect(page.getByText(/This machine has no timers/)).toBeVisible();
    await shoot(page, "copias-central", testInfo.project.name);
  });

  test("a new application on web-2 asks for a domain, offers HTTPS and sends ssl: true", async ({ page, fleet, problems }, testInfo) => {
    test.setTimeout(240_000);
    // Inspecting a source needs sudo mode first, which is a 403 of its own, here through the central's proxy.
    problems.expect(/status of 403 .* \/api\/nodes\/web-2\/api\/apps\/inspect$/);
    await signIn(page, fleet.central, "/n/web-2/apps/new");
    // On a fleet the wizard asks on which server first, with the one on screen chosen.
    await expect(page.getByRole("heading", { level: 2, name: "Which server deploys it" })).toBeVisible();
    await expect(page.getByRole("radio", { name: /web-2/ })).toBeChecked();
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("New application");

    // A repository, which is what a central can deploy on a node (a folder of the node's own disk is refused to the fleet's token); the seeded
    // GitHub answers a clone of this one with the storefront project, a Next.js application.
    await page.getByLabel("What to deploy").fill("https://github.com/acme/tienda-api");
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: "Confirm it's you" });
    const address = page.getByRole("heading", { level: 2, name: "Address" });
    await expect(confirm.or(address)).toBeVisible();
    if (await confirm.isVisible()) await confirmItsYou(page, fleet.central);

    // A server with a domain of its own: the field says Domain, and it is not the NAS's name and port of the machine.
    await expect(address).toBeVisible();
    await expect(page.getByLabel("Domain", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Port of this machine")).toHaveCount(0);
    await expect(page.getByText(/ports 80 and 443 are the machine's own/)).toHaveCount(0);
    await settle(page);
    await expectNoA11yViolations(page, "the new application's address on web-2");
    await shoot(page, "alta-nodo", testInfo.project.name);

    await page.getByLabel("Domain", { exact: true }).fill("tienda-nodo.example.net");
    await expect(page.getByText("tienda-nodo.example.net points here")).toBeVisible();
    // Passes over the steps that follow, with what they ask filled in, down to the one that deploys.
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(page.getByRole("heading", { level: 2, name: "Variables" })).toBeVisible();
    await page.getByLabel(/^DATABASE_URL/).fill("postgres://storefront@localhost/storefront");
    for (const name of ["NEXTAUTH_SECRET", "STRIPE_SECRET_KEY", "SMTP_PASSWORD"]) {
      await page.getByRole("button", { name: `Generate ${name}` }).click();
    }
    await page.getByRole("button", { name: "Continue", exact: true }).click();
    const database = page.getByRole("heading", { level: 2, name: "Database" });
    const deploy = page.getByRole("heading", { level: 2, name: "Deploy" });
    await expect(database.or(deploy)).toBeVisible();
    if (await database.isVisible()) await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(deploy).toBeVisible();
    await expect(page.getByText("https://tienda-nodo.example.net")).toBeVisible();

    // What leaves for web-2: the node's own body, with HTTPS asked.
    const creates = (url: string, method: string): boolean => method === "POST" && url.endsWith("/api/nodes/web-2/api/apps");
    const sent = page.waitForRequest((request) => creates(request.url(), request.method()));
    const answered = page.waitForResponse((response) => creates(response.url(), response.request().method()));
    await page.getByRole("button", { name: "Deploy tienda-nodo.example.net" }).click();
    const body = (await sent).postDataJSON() as Record<string, unknown>;
    // web-2 took it: the answer is its own, not a refusal of the central's.
    expect((await answered).ok()).toBe(true);
    expect(body).toMatchObject({ domain: "tienda-nodo.example.net", source: "https://github.com/acme/tienda-api", app_type: "nextjs", ssl: true });
    expect(body.include_www).toBe(false);
    if (process.env.NOUST_E2E_SHOTS !== undefined) {
      // The one fact that decides it, kept next to the screens.
      const { writeFileSync } = await import("node:fs");
      writeFileSync(path.join(process.env.NOUST_E2E_SHOTS, `alta-nodo-body-${testInfo.project.name}.json`), JSON.stringify(body, null, 2));
    }
  });

  test("an application already on web-2 reads web-2's names, certificates and diagnosis, not the NAS's machine", async ({ page, fleet }) => {
    await signIn(page, fleet.central, "/n/web-2/apps");
    await expect(page.getByRole("button", { name: "Server: web-2" })).toBeVisible();
    const row = page.getByRole("link", { name: /blog\.example\.org/ }).first();
    await expect(row).toBeVisible();
    const asked: string[] = [];
    page.on("request", (request) => asked.push(new URL(request.url()).pathname));
    await row.click();
    await expect(page.getByRole("heading", { level: 1 })).toContainText("blog.example.org");
    await settle(page);
    // Where it answers is its names, as on any server; the machine's address is a NAS's own.
    expect(asked.includes("/api/nodes/web-2/api/apps/blog.example.org/domains"), asked.join("\n")).toBe(true);
    expect(asked.some((request) => request.endsWith("/apps/blog.example.org/address")), asked.join("\n")).toBe(false);
    await expect(page.getByText("Publish it outside")).toHaveCount(0);
    await page.getByRole("button", { name: "More actions" }).click();
    await expect(page.getByRole("menuitem", { name: "Diagnose" })).toBeVisible();
  });
});
