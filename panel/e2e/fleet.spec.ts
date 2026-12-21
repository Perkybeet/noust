/**
 * The fleet against two real backends: a central and a node, connected without ssh (see
 * scripts/console_server.py's `--fleet-node`, `join_fleet_node` and
 * noust.fleet.tunnels.set_loopback_for_testing). Every request the browser causes still goes
 * through the real proxy, the real fleet token and the node's own real API - only the ssh
 * dial itself is replaced by a loopback port, so what these tests exercise is the same code a
 * production central runs against a real server.
 *
 * - the selector switches to the node, and the node's own, differently-seeded application
 *   shows where the central's never do;
 * - a deep link to a node's page survives a reload;
 * - the selector's two places: a server and All servers, the area kept on the way, and an instance page that leaves it where it was;
 * - Settings is the central's whatever server was chosen: the selector is a label, and the bar leads back to that server;
 * - the Fleet's views list this server and the node together, each row naming its server;
 * - a bulk action is planned, run as a job and followed server by server;
 * - the Add server dialog catches a console token pasted as a join code, and a code the
 *   central refused is not sent twice;
 * - a fleet with a node that is down and one on an older Noust answers partially, never blank;
 * - a destructive, elevated action made while on the node lands on the node, not the central;
 * - a node that stops answering says so on its own pages and in the Fleet's attention;
 * - Fleet > Servers lists the node and opens the add flow's first step;
 * - a central with sealed secrets shows the lock screen and opens with the right passphrase;
 * - a hub sends its own pages to the Fleet instead.
 */

import type { Page } from "@playwright/test";

import { expect, expectNoA11yViolations, settle, signIn, startConsoleServer, test, toasts } from "./fixtures";
import type { ConsoleServer, RunningServer } from "./fixtures";
import { confirmItsYou } from "./settings.helpers";

/**
 * Signs in to a server this file started itself, never the worker's default one `baseURL`
 * points at: the address bar is given the full origin up front (`signIn`'s own navigation is
 * relative, resolved against `baseURL`, which is the wrong server for these), with `next`
 * already in the query string so the post-login landing page - and any redirect it triggers,
 * such as a hub's - is exactly what a plain `signIn(page, server, next)` would have reached.
 */
async function signInAt(page: Page, server: ConsoleServer, next?: string): Promise<void> {
  const query = next === undefined ? "" : `?next=${encodeURIComponent(next)}`;
  await page.goto(`${server.url}/login${query}`);
  await signIn(page, server);
}

/** The node's name on the central: 1-32 lower-case letters, digits and dashes, like any other. */
const NODE_NAME = "fleet-node";

/** Seeded only on the node (see NOUST_E2E_FLEET_APP), so seeing it proves the page read the node. */
const NODE_APP = "node-only.example.net";

/** `NODE_APP`, escaped for use inside a `RegExp`. */
const NODE_APP_RE = NODE_APP.replace(/\./g, "\\.");

/** The node's own local port, as `--fleet-node` wants it. */
/**
 * Start a node and ask it for its description before any page does.
 *
 * The central reads from a server's description what that server asks to confirm, and a server
 * builds it on the first request for it: seconds of work, longer on a loaded machine. Asked here,
 * that work is the fixture's and no page's assertion waits on it.
 *
 * @returns The node, described.
 */
async function startDescribedNode(): Promise<RunningServer> {
  const node = await startConsoleServer([], { env: { NOUST_E2E_FLEET_APP: NODE_APP } });
  const described = await fetch(`${node.url}/api/openapi.json`, { headers: { Authorization: `Bearer ${node.token}` } });
  if (described.status !== 200) {
    await node.stop();
    throw new Error(`the node answered ${String(described.status)} for its description`);
  }
  return node;
}

function portOf(server: ConsoleServer): string {
  return new URL(server.url).port;
}

interface FleetWorkerFixtures {
  node: RunningServer;
  consoleServer: ConsoleServer;
}

/**
 * A central and a node sharing one worker: every test below reads them, and the one
 * destructive test only ever creates and removes its own, disposable destination on the node, so
 * the pair stays good for every test scheduled after it on the same worker. The node going
 * down is its own, separate pair (below), never this shared one.
 */
const withFleet = test.extend<object, FleetWorkerFixtures>({
  node: [
    // eslint-disable-next-line no-empty-pattern -- Playwright requires the destructuring form
    async ({}, use) => {
      const node = await startDescribedNode();
      try {
        await use(node);
      } finally {
        await node.stop();
      }
    },
    { scope: "worker", timeout: 75_000 },
  ],
  consoleServer: [
    async ({ node }, use) => {
      const central = await startConsoleServer([
        "--totp",
        "--backup-codes",
        "500",
        "--fleet-node",
        `${NODE_NAME}=127.0.0.1:${portOf(node)}`,
      ]);
      try {
        await use(central);
      } finally {
        await central.stop();
      }
    },
    { scope: "worker", timeout: 90_000 },
  ],
});

withFleet("the selector switches to the node, and the apps list shows its own application", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/apps");
  await expect(page.getByRole("link", { name: NODE_APP, exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: /^Server:/ }).click();
  await page.getByRole("menuitemradio", { name: new RegExp(`^${NODE_NAME}`) }).click();
  await expect(page).toHaveURL(new RegExp(`/n/${NODE_NAME}/apps$`));
  await expect(page.getByRole("link", { name: NODE_APP, exact: true })).toBeVisible();

  await settle(page);
  await expectNoA11yViolations(page, "the apps list, switched to the node");
});

withFleet("a deep link to a node's application works on reload", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, `/n/${NODE_NAME}/apps/${NODE_APP}`);
  await expect(page).toHaveURL(new RegExp(`/n/${NODE_NAME}/apps/${NODE_APP_RE}$`));
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(NODE_APP);

  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(NODE_APP);
  await settle(page);
  await expectNoA11yViolations(page, "a node's application, reloaded from a deep link");
});

withFleet("the Fleet's views show this server and the node, each row naming its server", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/fleet");
  // The panel that opens at the fleet's address titles the page.
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Fleet");
  await expect(page.getByRole("button", { name: "Server: all servers" })).toBeVisible();

  // The fleet in courses: a row for each server, this one and the node, each named and opening its own page.
  const courses = page.getByRole("list", { name: "Servers and their applications" });
  await expect(courses.getByRole("link", { name: NODE_NAME, exact: true })).toHaveAttribute("href", new RegExp(`^/n/${NODE_NAME}/server$`));
  // A crowded server shows what is wrong with it and says the rest as "+N running": the node's own application is on the Applications page below.
  await expect(courses.getByText(/^\+\d+ running$/).first()).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "Home, over the fleet");

  // The main bar is the way between the fleet's views, each the face of an area; the page draws no strip of them.
  await expect(page.getByRole("navigation", { name: "Fleet views" })).toHaveCount(0);
  const views = page.getByRole("navigation", { name: "Main" });
  await views.getByRole("link", { name: "Applications" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Applications");
  await expect(page.getByRole("link", { name: NODE_APP, exact: true })).toHaveAttribute("href", `/n/${NODE_NAME}/apps/${NODE_APP}`);
  await settle(page);
  await expectNoA11yViolations(page, "the Fleet's applications");

  for (const [tab, caption] of [
    ["Servers", "Servers of this fleet"],
    ["Backups", "Backups of every application"],
    ["Activity", "Activity"],
  ] as const) {
    // The bar counts with All servers too ("Servers 1 failed"): the name starts with the area's.
    await views.getByRole("link", { name: new RegExp(`^${tab}\\b`) }).click();
    await expect(page.getByRole("region", { name: caption })).toBeVisible();
    await settle(page);
    await expectNoA11yViolations(page, `the Fleet's ${tab.toLowerCase()}`);
  }
  // Domains has no page of the fleet of its own yet: the table of servers stands in for it, and its Certificates are the fleet's page.
  await views.getByRole("link", { name: /^Domains\b/ }).click();
  await expect(page).toHaveURL(/\/fleet\/domains$/);
  await page.getByRole("complementary").getByRole("link", { name: "Certificates" }).click();
  await expect(page.getByRole("region", { name: "Certificates on every server" })).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "the Fleet's certificates");
});

withFleet("the selector has two places, a server and All servers, keeps the area on the way, and the bar follows it", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, `/n/${NODE_NAME}/apps`);
  await page.getByRole("button", { name: `Server: ${NODE_NAME}` }).click();
  // The central is one more server of the list, marked as such: there is no "This central".
  await expect(page.getByRole("menuitemradio", { name: /^This central/ })).toHaveCount(0);
  await page.getByRole("menuitemradio", { name: /^All servers/ }).click();
  // The area is kept: the fleet's face of Applications.
  await expect(page).toHaveURL(/\/fleet\/apps$/);
  await expect(page.getByRole("button", { name: "Server: all servers" })).toBeVisible();

  // Never a silent jump, and no back link: the bar is the same areas, each at its fleet face where it has one,
  // and the selector is the way to a server (docs/DESIGN.md NV-10).
  const main = page.getByRole("navigation", { name: "Main" });
  await expect(main.getByRole("link")).toHaveCount(14);
  await expect(main.getByRole("link", { name: "Home" })).toHaveAttribute("href", "/fleet");
  await expect(main.getByRole("link", { name: "Domains" })).toHaveAttribute("href", "/fleet/domains");
  await expect(main.getByRole("link", { name: "Network" })).toHaveAttribute("href", "/fleet/network");
  // An area with no page of the fleet of its own is its address under /fleet (the table of servers), never the last server's page.
  await expect(main.getByRole("link", { name: "Databases" })).toHaveAttribute("href", "/fleet/databases");
  await expect(page.getByRole("link", { name: /^Back to / })).toHaveCount(0);
  // Settings are the central's, whatever server the operator came from.
  await expect(page.getByRole("link", { name: "Settings", exact: true })).toHaveAttribute("href", "/settings");
  // The machine's areas are the list of servers from here: choosing one is choosing it in the selector.
  await main.getByRole("link", { name: "Network" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Network" })).toBeVisible();
  await page.getByRole("link", { name: new RegExp(`^Open Network on ${NODE_NAME}`) }).click();
  await expect(page).toHaveURL(new RegExp(`/n/${NODE_NAME}/network$`));
  await expect(page.getByRole("button", { name: `Server: ${NODE_NAME}` })).toBeVisible();

  await page.getByRole("button", { name: `Server: ${NODE_NAME}` }).click();
  await page.getByRole("menuitemradio", { name: /^All servers/ }).click();
  await page.getByRole("button", { name: "Server: all servers" }).click();
  await page.getByRole("menuitemradio", { name: new RegExp(`^${NODE_NAME}`) }).click();
  await expect(page).toHaveURL(new RegExp(`/n/${NODE_NAME}/network$`));
  await expect(page.getByRole("button", { name: `Server: ${NODE_NAME}` })).toBeVisible();
  await expect(main.getByRole("link", { name: "Applications" })).toHaveAttribute("href", `/n/${NODE_NAME}/apps`);
});

withFleet("the fleet's pages fit a phone, in Spanish: the selector gives way to the buttons at its right", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/fleet");
  // Signed in in English, then the language the console is read in, which the next load starts with.
  await page.evaluate(() => {
    window.localStorage.setItem("noust.locale", "es");
  });
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["/fleet", "/fleet/servers", "/fleet/apps", "/fleet/activity"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await settle(page);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${path} scrolls sideways by ${String(overflow)}px at 390`).toBeLessThanOrEqual(0);
    // The top bar kept the buttons at its right, and the account is one press from the foot: it moved into the sheet "Más" opens.
    const search = page.getByRole("banner").getByRole("button", { name: "Buscar" });
    await expect(search).toBeVisible();
    expect((await search.boundingBox())?.x ?? 999).toBeLessThan(390 - 30);
    await expect(page.getByRole("navigation", { name: "Áreas" }).getByRole("button", { name: "Más" })).toBeVisible();
  }
});

withFleet("Settings is the central's, whatever server was chosen; what is each server's own keeps the node, and the bar leads back", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, `/n/${NODE_NAME}/apps`);
  // From a server's page, the door to Settings leads to the central's: the node is dropped, and the selector is a label that says why.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).first().getByRole("link", { name: "Notification channels" }).click();
  await expect(page).toHaveURL(/\/settings\/notifications$/);
  await expect(page.getByRole("group", { name: /the central\. Not chosen here$/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Server:/ })).toHaveCount(0);
  const sections = page.getByRole("navigation", { name: "Settings sections" }).first();
  await expect(sections.getByRole("link", { name: "General" })).toHaveAttribute("href", "/settings/general");
  await settle(page);
  await expectNoA11yViolations(page, "the central's settings, with a server chosen");

  await sections.getByRole("link", { name: /^API tokens/ }).click();
  await expect(page).toHaveURL(/\/settings\/tokens$/);
  // The tokens of each server are managed on that server, and the page says so with the command.
  await expect(page.getByText("Each server's tokens are managed on that server")).toBeVisible();
  // The bar still leads to the server that was chosen.
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Databases" })).toHaveAttribute("href", `/n/${NODE_NAME}/databases`);
  await settle(page);
  await expectNoA11yViolations(page, "the central's API tokens, on a fleet");
});

withFleet("a bulk action is planned, run as a job of the central and followed server by server", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/fleet/servers");
  const servers = page.getByRole("region", { name: "Servers of this fleet" });
  await servers.getByRole("checkbox", { name: `Select ${NODE_NAME}` }).click();
  await page.getByRole("button", { name: "Run an action on 1 server" }).click();

  const dialog = page.getByRole("dialog", { name: "Run an action on several servers" });
  await dialog.getByRole("radio", { name: "Renew certificates" }).click();
  await dialog.getByRole("button", { name: "Continue" }).click();
  await expect(dialog.getByRole("checkbox", { name: NODE_NAME })).toBeChecked();
  await dialog.getByRole("button", { name: "Show the plan" }).click();
  await expect(dialog.getByText("“Renew certificates” will run on 1 server.")).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "a bulk action's plan");
  await dialog.getByRole("button", { name: "Run on 1 server" }).click();
  // Sudo mode, when the node's schema marks the action as needing it: asked once for the job.
  const confirm = page.getByRole("dialog", { name: "Confirm it's you" });
  if (await confirm.isVisible().catch(() => false)) await confirmItsYou(page, consoleServer);

  await expect(page).toHaveURL(/\/fleet\/jobs\/[\w-]+$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Renew certificates");
  const job = page.getByRole("region", { name: "Every server of this action" });
  await expect(job.getByRole("link", { name: `Activity of ${NODE_NAME}` })).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "a bulk action's job");
});

withFleet("Add a server: a console token pasted as a join code is caught, and a refused code is never sent twice", async ({ page, consoleServer, problems }) => {
  problems.expect(/status of 400 .*\/api\/nodes$/);
  problems.expect(/status of 403 .*\/api\/nodes$/);
  const posts: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/nodes") posts.push(request.url());
  });
  await signIn(page, consoleServer, "/fleet/servers");
  await page.getByRole("button", { name: "Add a server" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  // The guided way opens first; the join code is one link away, for a server that must never be given a credential.
  await dialog.getByRole("button", { name: "Authorize it with a command on the server instead" }).click();
  await expect(dialog.getByText("Run it on the other server: the one you are adding")).toBeVisible();
  await dialog.getByLabel("Name", { exact: true }).fill("temp-join-check");
  await dialog.getByRole("button", { name: "Show the command" }).click();
  await expect(dialog.getByTestId("authorize-command")).toContainText("noust fleet authorize");
  await dialog.getByRole("button", { name: "I ran it: continue" }).click();

  // The console's own access token, pasted by mistake: said, and nothing is sent.
  await dialog.getByLabel("Join code").fill(consoleServer.token);
  await expect(dialog.getByText(/That looks like a console access token/)).toBeVisible();
  await dialog.getByLabel("SSH address").fill("127.0.0.1");
  await dialog.getByRole("button", { name: "Add server" }).click();
  await expect(dialog.getByLabel("Join code")).toBeFocused();
  expect(posts).toHaveLength(0);
  await settle(page);
  await expectNoA11yViolations(page, "the add server dialog, a console token pasted");

  // A well-formed code made for another central's key: the central refuses it.
  await dialog.getByLabel("Join code").fill(foreignJoinCode());
  await expect(dialog.getByText(/its tunnel account/)).toBeVisible();
  await dialog.getByRole("button", { name: "Add server" }).click();
  const confirm = page.getByRole("dialog", { name: "Confirm it's you" });
  await confirm.waitFor({ state: "visible", timeout: 5_000 }).catch(() => undefined);
  if (await confirm.isVisible()) await confirmItsYou(page, consoleServer);
  await expect(dialog.getByText("Could not add temp-join-check")).toBeVisible();
  const sent = posts.length;
  await dialog.getByRole("button", { name: "Back to the join code" }).click();
  await expect(dialog.getByLabel("Join code")).toBeVisible();
  // The 3.0 bug: this click landed on the join step's submit button and sent the code again.
  await page.waitForTimeout(500);
  expect(posts).toHaveLength(sent);
});

withFleet(
  "a destructive action on the node asks to confirm it's you, then succeeds there and only there",
  async ({ page, consoleServer, problems }) => {
    // A destination of logs: each server's own, which the central reads and cannot carry, so it is written on the node and
    // only there. Writing it and removing it are root-equivalent: each asks for sudo mode first.
    const name = `e2e-fleet-${String(Date.now())}`;
    problems.expect(new RegExp(`status of 403 .*\\/api\\/nodes\\/${NODE_NAME}\\/api\\/log-drains\\/${name}$`));

    await signIn(page, consoleServer, `/n/${NODE_NAME}/settings/log-shipping`);
    await page.getByRole("button", { name: "Add a destination" }).click();
    const create = page.getByRole("dialog", { name: "Add a destination" });
    await create.getByRole("textbox", { name: "Name" }).fill(name);
    await create.getByRole("textbox", { name: "Address" }).fill("https://logs.example.com");
    await create.getByLabel(/Token or password/).fill("glc_e2e_secret_token");
    const saved = page.waitForResponse((response) => response.url().endsWith(`/api/nodes/${NODE_NAME}/api/log-drains/${name}`) && response.request().method() === "PUT" && response.status() !== 403);
    await create.getByRole("button", { name: "Save destination" }).click();
    await confirmItsYou(page, consoleServer);
    expect((await saved).status()).toBe(200);
    const list = page.getByRole("list", { name: "Destinations of logs" });
    await expect(list.getByText(name, { exact: true })).toBeVisible();

    // It landed on the node's own configuration, not the central's: the central's own destinations never saw it, which only
    // the proxy actually reaching the node could produce.
    await page.goto("/settings/log-shipping");
    await expect(page.getByRole("heading", { level: 2, name: "The other servers" })).toBeVisible();
    await expect(page.getByRole("list", { name: "Destinations of logs" }).getByText(name, { exact: true })).toHaveCount(0);

    await page.goto(`/n/${NODE_NAME}/settings/log-shipping`);
    await page.getByRole("button", { name: `Actions for ${name}`, exact: true }).click();
    await page.getByRole("menuitem", { name: "Remove" }).click();
    await page.getByRole("alertdialog", { name: `Stop shipping logs to ${name}?` }).getByRole("button", { name: "Remove" }).click();
    await expect(page.getByRole("list", { name: "Destinations of logs" }).getByText(name, { exact: true })).toHaveCount(0);
  },
);

withFleet("the old Settings > Servers address is the fleet's list, and the add flow it asked for opens there and stays there", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/settings/servers?add=true");
  // One list of servers: the old address goes to it, and the link that asks for the flow is spent in place.
  await expect(page).toHaveURL(/\/fleet\/servers$/);
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/\/fleet\/servers$/);
  await expect(page.getByRole("region", { name: "Servers of this fleet" })).toBeVisible();
  // Opening it from the list does not leave the list either.
  await page.getByRole("button", { name: "Add a server" }).click();
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(/\/fleet\/servers$/);
});

withFleet("Fleet > Servers shows the node and the add flow's first step", async ({ page, consoleServer }) => {
  await signIn(page, consoleServer, "/fleet/servers");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Servers");

  const table = page.getByRole("region", { name: "Servers of this fleet" });
  const row = table.getByRole("row").filter({ hasText: NODE_NAME });
  await expect(row).toBeVisible();
  await expect(row.getByText("Answered")).toBeVisible();

  await page.getByRole("button", { name: "Add a server" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  await dialog.getByRole("button", { name: "Authorize it with a command on the server instead" }).click();
  await dialog.getByLabel("Name", { exact: true }).fill("temp-add-check");
  await dialog.getByRole("button", { name: "Show the command" }).click();
  // The command names this central (`--name <central>`), not the server being added: it is
  // what the new server will call this central back, not the node's own name.
  const command = dialog.getByTestId("authorize-command");
  await expect(command).toBeVisible();
  await expect(command).toContainText("noust fleet authorize");
  await expect(command).toContainText("--central-key");

  await settle(page);
  await expectNoA11yViolations(page, "the add server dialog, step 1");
});

/** The password the guided enrollment is given in the tests below, which must never be found anywhere after it was sent. */
const ENROLL_SECRET = "a-good-password-4-the-server";

withFleet("Add a server, guided: the host key is confirmed first, the credential is used once and kept nowhere, and the job is followed", async ({ page, consoleServer, problems }) => {
  problems.expect(/status of 403 .*\/api\/fleet\/enroll$/);
  const name = "enrolled-web";
  await signIn(page, consoleServer, "/fleet/servers");
  await page.getByRole("button", { name: "Add a server" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  await expect(dialog.getByText("Used once, kept nowhere")).toBeVisible();
  await dialog.getByLabel("Name", { exact: true }).fill(name);
  await dialog.getByLabel("Address").fill("203.0.113.50");
  await dialog.getByRole("radio", { name: /^A password/ }).check();
  await dialog.getByLabel("Password", { exact: true }).fill(ENROLL_SECRET);
  await settle(page);
  await expectNoA11yViolations(page, "the guided add server dialog, step 1");

  // Nothing is sent to the server but its address until its key is confirmed.
  const sentToServer: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/fleet/enroll/host-key") sentToServer.push(request.postData() ?? "");
  });
  await dialog.getByRole("button", { name: "Check the host key" }).click();
  await expect(dialog.getByText("Is this the server's key?")).toBeVisible();
  await expect(dialog.getByText(/^SHA256:[A-Za-z0-9+/]+$/)).toBeVisible();
  expect(sentToServer.join("")).not.toContain(ENROLL_SECRET);
  const submit = dialog.getByRole("button", { name: "Add the server" });
  await submit.click();
  await expect(dialog.getByText("Compare the fingerprint with the server's own, then tick the box.")).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "the guided add server dialog, the host key");

  await dialog.getByRole("checkbox", { name: "The fingerprint is the server's own" }).check();
  const enrolled = page.waitForResponse((response) => response.request().method() === "POST" && new URL(response.url()).pathname === "/api/fleet/enroll" && response.status() === 202);
  await submit.click();
  await confirmItsYou(page, consoleServer);
  const accepted = (await (await enrolled).json()) as { job_id: string };

  // The job's output is followed here, and ends on the server joined.
  await expect(dialog.getByRole("region", { name: `Output of adding ${name}` })).toBeVisible();
  await expect(dialog.getByText(`Added ${name}`)).toBeVisible();
  await expect(dialog.getByText("The credential left this page when it was sent.")).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "the guided add server dialog, the result");

  // The credential is nowhere afterwards: not in the job's record, not in what this browser keeps.
  const record = await page.request.get(`/api/jobs/${accepted.job_id}`);
  expect(await record.text()).not.toContain(ENROLL_SECRET);
  const kept = await page.evaluate(() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)]));
  expect(kept).not.toContain(ENROLL_SECRET);
  await dialog.getByRole("button", { name: "Done" }).click();

  const table = page.getByRole("region", { name: "Servers of this fleet" });
  const row = table.getByRole("row").filter({ hasText: name });
  await expect(row).toBeVisible();

  // The server is taken out again, so the pair stays what the other tests expect.
  await row.getByRole("button", { name: `Actions for ${name}` }).click();
  await page.getByRole("menuitem", { name: "Remove" }).click();
  const removal = page.getByRole("alertdialog", { name: `Remove ${name}?` });
  await removal.getByRole("button", { name: "Remove server" }).click();
  await expect(row).toHaveCount(0);
});

withFleet("Add a server, guided: a refused credential fails the job in the server's words and leaves nothing behind", async ({ page, consoleServer, problems }) => {
  problems.expect(/status of 403 .*\/api\/fleet\/enroll$/);
  const name = "refused-web";
  await signIn(page, consoleServer, "/fleet/servers");
  await page.getByRole("button", { name: "Add a server" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  await dialog.getByLabel("Name", { exact: true }).fill(name);
  await dialog.getByLabel("Address").fill("203.0.113.51");
  await dialog.getByRole("radio", { name: /^A password/ }).check();
  await dialog.getByLabel("Password", { exact: true }).fill("wrong-password");
  await dialog.getByRole("button", { name: "Check the host key" }).click();
  await dialog.getByRole("checkbox", { name: "The fingerprint is the server's own" }).check();
  await dialog.getByRole("button", { name: "Add the server" }).click();
  await confirmItsYou(page, consoleServer);

  await expect(dialog.getByText(`Adding ${name} failed`)).toBeVisible();
  await expect(dialog.getByRole("region", { name: `Output of adding ${name}` })).toContainText("Permission denied");
  await settle(page);
  await expectNoA11yViolations(page, "the guided add server dialog, a refused credential");
  // Back to the details, with the credential gone: it is typed again, never remembered.
  await dialog.getByRole("button", { name: "Back to the server's details" }).click();
  await expect(dialog.getByLabel("Name", { exact: true })).toHaveValue(name);
  await expect(dialog.getByLabel("Password", { exact: true })).toHaveValue("");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  const table = page.getByRole("region", { name: "Servers of this fleet" });
  await expect(table.getByRole("row").filter({ hasText: name })).toHaveCount(0);
});

withFleet("Add a server, guided: an address that gives no host key is refused with the server's own words, before anything is sent to it", async ({ page, consoleServer, problems }) => {
  problems.expect(/status of 400 .*\/api\/fleet\/enroll\/host-key$/);
  await signIn(page, consoleServer, "/fleet/servers");
  await page.getByRole("button", { name: "Add a server" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a server" });
  await dialog.getByLabel("Name", { exact: true }).fill("silent-web");
  await dialog.getByLabel("Address").fill("unreachable.example.org");
  await dialog.getByRole("radio", { name: /^A password/ }).check();
  await dialog.getByLabel("Password", { exact: true }).fill(ENROLL_SECRET);
  await dialog.getByRole("button", { name: "Check the host key" }).click();
  await expect(dialog.getByText("Could not ask the server for its host key")).toBeVisible();
  await expect(dialog.getByText(/gave no ed25519 host key/)).toBeVisible();
  await expect(dialog.getByText("Is this the server's key?")).toHaveCount(0);
  await settle(page);
  await expectNoA11yViolations(page, "the guided add server dialog, no host key");
});

// ---------------------------------------------------------------------------------------
// The node going down would break every test above sharing the worker's pair, so this one
// starts and tears down its own, and is free to stop the node mid-test.

test("a node that stops answering says so, on its own pages and the Fleet page's attention", async ({ page, problems }) => {
  // Two servers of its own, each building the API's description before it answers (seconds on a loaded runner), and
  // one stopped under the page: the time is the servers' start and stop, not a wait on what the test asserts.
  test.setTimeout(150_000);
  const node = await startDescribedNode();
  const central = await startConsoleServer([
    "--totp",
    "--backup-codes",
    "500",
    "--fleet-node",
    `${NODE_NAME}=127.0.0.1:${portOf(node)}`,
  ]);
  try {
    problems.expect(new RegExp(`status of 50\\d .*\\/api\\/nodes\\/${NODE_NAME}\\/`));
    await signInAt(page, central, `/n/${NODE_NAME}/apps`);
    await expect(page.getByRole("link", { name: NODE_APP, exact: true })).toBeVisible();

    await node.stop();

    await page.reload();
    await expect(page.getByText(`${NODE_NAME} is not answering`)).toBeVisible();
    await settle(page);
    await expectNoA11yViolations(page, "a node that is not answering");

    // The fleet's panel draws the node that is down as a course that does not answer, and Servers says so in the central's own words.
    await page.goto(`${central.url}/fleet`);
    await expect(page.getByRole("list", { name: "Servers and their applications" }).getByText("Not answering")).toBeVisible();
    await settle(page);
    await expectNoA11yViolations(page, "the Fleet's panel, with a server down");

    await page.goto(`${central.url}/fleet/servers`);
    // Partial, never blank: the node that is down is named, with the central's own words.
    await expect(page.getByText("1 of 2 servers did not answer fully")).toBeVisible();
    await expect(page.getByText("Not answering").first()).toBeVisible();
    await settle(page);
    await expectNoA11yViolations(page, "the Fleet's servers, with one down");
  } finally {
    // Closed before either server stops: an authenticated page keeps an /events stream and
    // polls its session, and stopping the backend under it would fail those as console
    // errors the "problems" fixture is still watching for, wrongly, this test's own teardown.
    await page.close();
    await Promise.all([node.stop(), central.stop()]);
  }
});

test("a sealed central shows the lock screen, and opens with the right passphrase", async ({ page, problems }) => {
  const passphrase = "correct horse battery staple";
  const central = await startConsoleServer(["--seal"], { stdin: `${passphrase}\n` });
  try {
    problems.expect(/status of 403 .*\/api\/central\/unlock$/);
    await signInAt(page, central, "/");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("This console is locked");
    await settle(page);
    await expectNoA11yViolations(page, "the locked central's screen");

    await page.getByLabel("Passphrase").fill(passphrase);
    // Exact: "Continue without unlocking" contains "unlocking", a substring match of "Unlock".
    await page.getByRole("button", { name: "Unlock", exact: true }).click();
    await confirmItsYou(page, central);
    await expect(toasts(page).getByText("Unlocked: the servers are within reach again")).toBeVisible();
    // The page that opens is the panel of this server, which titles it.
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("This server");
  } finally {
    await page.close();
    await central.stop();
  }
});

test("a hub starts on All servers, and says once what it does not have instead of sending the page away", async ({ page }) => {
  const central = await startConsoleServer(["--central-role", "hub"]);
  try {
    // The start of the console is the fleet: a hub has no server of its own to begin on.
    await signInAt(page, central, "/");
    await expect(page).toHaveURL(/\/fleet(\?|$)/);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Fleet");
    await expect(page.getByText("This central deploys nothing itself")).toBeVisible();
    await settle(page);
    await expectNoA11yViolations(page, "the Fleet page, opened for a hub");

    // An address for what a hub does not do is not redirected: its page says why, once, and offers the way to a server that can. This hub has
    // none, so the way is to add one: not a selector with nothing in it, nor a page of servers that is empty.
    await page.goto(`${central.url}/apps`);
    await expect(page).toHaveURL(/\/apps$/);
    await expect(page.getByRole("heading", { level: 2, name: /Not available on/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
    await expect(page.getByText(/Choose another server in the selector/)).toHaveCount(0);
    await page.getByRole("main").getByRole("link", { name: "Add a server" }).click();
    // The link opens the form and its part of the address goes with it, so what is waited for is the form.
    await expect(page.getByRole("dialog", { name: "Add a server" })).toBeVisible();
    await expect(page).toHaveURL(/\/fleet\/servers(\?|$)/);
  } finally {
    await page.close();
    await central.stop();
  }
});

/** A join code that reads as one but was made for another central's key: the central refuses it. */
function foreignJoinCode(): string {
  const field = (text: string) => {
    const bytes = Buffer.from(text);
    const length = Buffer.alloc(4);
    length.writeUInt32BE(bytes.length);
    return Buffer.concat([length, bytes]);
  };
  const blob = Buffer.concat([field("ssh-ed25519"), (() => {
    const key = Buffer.alloc(32, 7);
    const length = Buffer.alloc(4);
    length.writeUInt32BE(32);
    return Buffer.concat([length, key]);
  })()]);
  const document = {
    ssh_host_key_line: `ssh-ed25519 ${blob.toString("base64")}`,
    ssh_user: "noust-tunnel",
    ssh_port: 22,
    console_port: 8080,
    token: `noust_tok_${"a".repeat(43)}`,
    noust_version: "3.1.0",
    central_key_fp: `SHA256:${"A".repeat(43)}`,
    node_name: "temp-join-check",
  };
  return `noust-join:v1:${Buffer.from(JSON.stringify(document)).toString("base64url")}`;
}

// ---------------------------------------------------------------------------------------
// A fleet of three: one node answers, one is down, one runs an older Noust. The central's
// views answer for every server, partially, never blank.

interface PartialFleet {
  central: RunningServer;
}

/**
 * A central with three nodes, booted for one test: one answers (and has an application of its
 * own), one is stopped before the test begins (its address is the one the central keeps dialling),
 * and one runs an older Noust. Booting four backends is what takes the time, and how long it takes
 * depends on how many other workers are booting too, not on anything the test asserts, so it has a
 * budget of its own instead of eating the test's: the same reason the shared pair above is a
 * worker fixture with a longer timeout. Torn down with the page closed first, because an
 * authenticated page keeps an /events stream and polls its session, and stopping the backend under
 * it would fail those as console errors the "problems" fixture is still watching, wrongly.
 */
const withPartialFleet = test.extend<{ partialFleet: PartialFleet }>({
  partialFleet: [
    async ({ page }, use) => {
      const [up, down, older] = await Promise.all([
        startConsoleServer([], { env: { NOUST_E2E_FLEET_APP: NODE_APP } }),
        startConsoleServer([]),
        startConsoleServer([], { env: { NOUST_E2E_OLDER_NODE: "3.0.0" } }),
      ]);
      const central = await startConsoleServer([
        "--totp",
        "--backup-codes",
        "500",
        "--fleet-node",
        `web-2=127.0.0.1:${portOf(up)}`,
        "--fleet-node",
        `db-1=127.0.0.1:${portOf(down)}`,
        "--fleet-node",
        `old-1=127.0.0.1:${portOf(older)}`,
      ]);
      try {
        await down.stop();
        await use({ central });
      } finally {
        await page.close();
        await Promise.all([up.stop(), down.stop(), older.stop(), central.stop()]);
      }
    },
    { timeout: 180_000 },
  ],
});

withPartialFleet("a node that is down and one on an older Noust: the views answer partially, in the servers' own words", async ({ page, problems, partialFleet }) => {
  const { central } = partialFleet;
  problems.expect(/status of 50\d .*\/api\/nodes\/db-1\//);
  problems.expect(/status of 404 .*\/api\/nodes\/old-1\//);
  // Servers is where the central says which of its servers did not answer, in their own words. Its list now carries
  // what each server says of itself (its version, how loaded it is, what it has waiting), so the server on an older
  // Noust, which cannot say that, is named beside the one that is down.
  await signInAt(page, central, "/fleet/servers");
  await expect(page.getByText("2 of 4 servers did not answer fully")).toBeVisible({ timeout: 20_000 });
  const notice = page.getByRole("list", { name: "Servers that did not answer fully" });
  await expect(notice.getByText("db-1", { exact: true })).toBeVisible();
  await expect(notice.getByText("old-1", { exact: true })).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "a partial fleet's servers");

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Applications" }).click();
  // web-2 answered: its application is there, even though db-1 did not. Four servers' worth
  // is more than one page of the list, so it is looked for as an operator would.
  await page.getByRole("searchbox", { name: "Search applications" }).fill(NODE_APP);
  await expect(page.getByRole("link", { name: NODE_APP, exact: true })).toBeVisible();

  // The servers' list is also where they are updated: the one that is too old says which Noust it runs, and the view of
  // the ones with an update (a section of the column) is the same list.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Servers\b/ }).click();
  const servers = page.getByRole("region", { name: "Servers of this fleet" });
  await expect(servers.getByRole("row").filter({ hasText: "old-1" })).toContainText("3.0.0");
  await page.getByRole("navigation", { name: "Server sections" }).getByRole("link", { name: "With an update" }).click();
  await expect(page.getByRole("region", { name: "Noust and system updates of every server" })).toBeVisible();
  // What the servers say is read from each one's own API: the one that is down and the one that is too old are both named, in their words.
  await expect(page.getByText("2 of 4 servers did not answer fully")).toBeVisible();
  const partial = page.getByRole("list", { name: "Servers that did not answer fully" });
  await expect(partial.getByText("db-1", { exact: true })).toBeVisible();
  await expect(partial.getByText("old-1", { exact: true })).toBeVisible();
  await expect(partial.getByText("Older Noust", { exact: true })).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page, "a partial fleet's updates");
});

// The pictures of the pages a fleet gives to the machine's areas: the servers with the press that updates each, the
// summary of Security by server, and what a node's own page and its central's permissions look like from the central.
// Only with `NOUST_SCREENS=1 NOUST_SCREENS_DIR=<dir>` (see e2e/servidor.spec.ts for the pages of one machine).
withFleet("@screens the fleet's servers and the machine's areas from a central, at 1440 and 390", async ({ page, consoleServer }, testInfo) => {
  test.setTimeout(5 * 60_000);
  const theme = testInfo.project.name;
  const folder = process.env.NOUST_SCREENS_DIR ?? "e2e/__screens__";
  await signIn(page, consoleServer, "/");
  const pages = [
    { name: "flota-servidores", to: "/fleet/servers" },
    { name: "flota-con-actualizacion", to: "/fleet/updates" },
    { name: "flota-seguridad", to: "/fleet/security" },
    { name: "nodo-estado", to: `/n/${NODE_NAME}/server` },
    { name: "nodo-permisos-central", to: `/n/${NODE_NAME}/server/central` },
    { name: "nodo-seguridad", to: `/n/${NODE_NAME}/security` },
  ];
  for (const size of [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(size);
    for (const entry of pages) {
      await page.goto(entry.to);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await settle(page);
      await page.screenshot({ path: `${folder}/${theme}/${entry.name}-${String(size.width)}.png`, fullPage: false });
    }
  }
});
