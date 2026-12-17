/**
 * "All servers" and what a server offers, walked from the outside with a real browser on the real backend (items 196 and 187). The
 * owner's words are the criteria: with All servers chosen the selector cannot change by itself, every section has to be seen and no click
 * can be a dead end or bounce to Home; and "if something cannot be done, do not give the option".
 *
 * It runs twice, once with a central that is a hub and once with a central that is a server, each with one node. Every entry of the main
 * bar, of the second column and of the palette is pressed, and the test checks the address, the page and the selector, and fails on any
 * 4xx or 5xx the page causes (the console error of a failed request) and on any text of a refusal, except on the page whose purpose is to say it:
 * the bar keeps every area whatever the machine can do, and an area it cannot do opens a page that explains (`explains.ts`).
 */

import type { Locator, Page } from "@playwright/test";

import { areaOf, paletteEntries } from "../src/app/nav";
import { isCentralOnlyPath } from "../src/app/nodeRoute";
import { scopedOffers } from "../src/features/central/offers";
import type { PlainKey } from "../src/i18n";
import { english } from "./catalog";
import { explanation, expectExplains } from "./explains";
import { expect, settle, signIn, startConsoleServer, test as base } from "./fixtures";
import type { RunningServer } from "./fixtures";

interface Fleet {
  central: RunningServer;
  node: RunningServer;
}

type Role = "hub" | "server";

/**
 * A test with a central of this role and one node, booted once for the worker that needs it: the hub's and the server's are two
 * fixtures of two tests, so a worker that runs one never boots the other.
 */
function withFleet(role: Role, machine: readonly string[] = []) {
  return base.extend<object, { fleet: Fleet }>({
    fleet: [
      // eslint-disable-next-line no-empty-pattern -- Playwright requires the destructuring form
      async ({}, use) => {
        const node = await startConsoleServer([]);
        // A central that manages a server refuses to while its own sign-in has no second factor.
        const central = await startConsoleServer(["--totp", "--backup-codes", "2500", ...machine, "--central-role", role, "--fleet-node", `web-2=127.0.0.1:${new URL(node.url).port}`]);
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
}

/** The hub as the owner runs it, `nas`: the container of a NAS, with no systemd, no journal, no nginx, no Docker and no root. */
const tests = { hub: withFleet("hub"), server: withFleet("server"), nas: withFleet("hub", ["--host-profile", "container"]) };

for (const each of Object.values(tests)) each.use({ viewport: { width: 1440, height: 900 } });

/** What a refusal of the server says, wherever it is drawn: nothing the console offers may end in one. */
const REFUSAL = /not available on (?:this central|a hub)|hub_role/i;

const selector = (page: Page): Locator => page.getByRole("button", { name: /^Server: / });

const bar = (page: Page): Locator => page.getByRole("navigation", { name: "Main" });

/** The second column of the frame: the only list that keeps the focus on its links. */
const column = (page: Page): Locator => page.getByRole("complementary").locator("nav[data-keep-focus]").first();

/** The links of a list of the frame, as name and address: read before pressing any, because pressing one redraws the list. */
async function linksOf(list: Locator): Promise<{ name: string; href: string }[]> {
  return list.getByRole("link").evaluateAll((all) =>
    all.map((link) => ({ name: link.textContent.replace(/\s+/g, " ").replace(/\d+$/, "").trim(), href: link.getAttribute("href") ?? "" })),
  );
}

/** Presses a link and waits until the page it opens is drawn: its heading is there, and no refusal is. */
async function open(page: Page, link: { name: string; href: string }, within: Locator): Promise<void> {
  await within.locator(`a[href="${link.href}"]`).first().click();
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  await settle(page);
  await expect(page.getByText(REFUSAL), `${link.name} (${link.href}) ends in a refusal`).toHaveCount(0);
}

/**
 * Opens an area from the bar. One the machine can do waits until the second column is that area's (the column slides from the previous list
 * to the new one, and a list read in between is the previous area's: its links would not be there to press); one it cannot do is the page
 * that says why, held to what such a page owes (`explains.ts`). Returns whether it explained.
 */
async function openArea(page: Page, area: { name: string; href: string }): Promise<boolean> {
  await bar(page).locator(`a[href="${area.href}"]`).first().click();
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  await settle(page);
  // Until one of the two is drawn the heading on screen is still the previous page's: asked too early, a page that explains reads as
  // one that does not, and its explanation as a refusal.
  const kind = areaOf(area.href.split("?")[0] ?? "")?.id;
  const arrived = page.locator(`aside[data-frame="column"][data-column="${kind ?? ""}"]`);
  await expect(explanation(page).or(arrived).first(), `${area.name} (${area.href}) did not arrive`).toBeVisible();
  if ((await explanation(page).count()) > 0) {
    await expectExplains(page, area, REFUSAL);
    return true;
  }
  await expect(page.getByText(REFUSAL), `${area.name} (${area.href}) ends in a refusal`).toHaveCount(0);
  await expect(page.locator('aside[data-frame="column"]'), `the column of ${area.name} did not arrive`).toHaveAttribute("data-column", kind ?? "");
  return false;
}

/** A text of the English catalog by its dotted key, as the palette says it. */
function textOf(key: PlainKey): string {
  let node: unknown = english;
  for (const part of key.split(".")) node = (node as Record<string, unknown> | undefined)?.[part];
  if (typeof node !== "string") throw new Error(`the catalog has no text for "${key}"`);
  return node;
}

/** Where the address is, without what is after the path. */
const pathOf = (page: Page): string => new URL(page.url()).pathname;

for (const role of ["hub", "server"] as const) {
  const test = tests[role];
  test.describe(`a central that is a ${role}`, () => {
    test(`with "Todos los servidores" elegido, el selector no puede cambiar solo: nada de la barra lo mueve (${role})`, async ({ page, fleet }) => {
      await signIn(page, fleet.central, "/fleet");
      await expect(selector(page)).toHaveAccessibleName("Server: all servers");

      const entries = await linksOf(bar(page));
      expect(entries.length, "the bar has its areas").toBeGreaterThanOrEqual(13);
      for (const entry of entries) {
        // Settings is the central's: the selector is a label there, and the choice comes back after it.
        if (entry.href === "/settings") continue;
        await open(page, entry, bar(page));
        expect(pathOf(page), `${entry.name} leaves All servers`).toMatch(/^\/fleet(\/|$)/);
        await expect(selector(page), `${entry.name} moved the selector`).toHaveAccessibleName("Server: all servers");
      }
    });

    test(`con "Todos los servidores" elegido tienen que verse todas las secciones: Copias enseña las cinco de un servidor (${role})`, async ({ page, fleet }) => {
      await signIn(page, fleet.central, "/fleet/backups");
      await expect(selector(page)).toHaveAccessibleName("Server: all servers");
      const has = async (path: string, sections: readonly string[]): Promise<void> => {
        await page.goto(`${fleet.central.url}${path}`);
        for (const section of sections) {
          await expect(column(page).getByRole("link", { name: new RegExp(`^${section}\\b`) }), `${path} lacks the section ${section}`).toBeVisible();
        }
      };
      await has("/fleet/backups", ["Backups", "Schedules", "Volumes", "Noust", "Destinations"]);
      // The areas that had no page of the fleet show the same sections as a server: Databases has its engines, Network its tunnels and firewall.
      await has("/fleet/databases", ["Engines"]);
      await has("/fleet/network", ["Tunnels", "Firewall"]);
    });

    test(`ningún clic puede ser un callejón o rebotar a Inicio: cada sección de la columna abre su página y deja el selector (${role})`, async ({ page, fleet }) => {
      test.setTimeout(300_000);
      await signIn(page, fleet.central, "/fleet");
      for (const area of await linksOf(bar(page))) {
        if (area.href === "/settings" || area.href === "/fleet") continue;
        // With All servers chosen every area opens the fleet's page of it, which is never an explanation.
        expect(await openArea(page, area), `${area.name} explains with All servers chosen`).toBe(false);
        for (const section of await linksOf(column(page))) {
          if (!section.href.startsWith("/fleet")) continue;
          await open(page, section, column(page));
          const where = pathOf(page);
          expect(where, `${area.name} > ${section.name} opened ${where}, not ${section.href}`).toBe(section.href.split("?")[0]);
          expect(where, `${area.name} > ${section.name} bounced to Home`).not.toBe("/fleet");
          await expect(selector(page), `${area.name} > ${section.name} moved the selector`).toHaveAccessibleName("Server: all servers");
        }
      }
    });

    test(`the palette opens every page of the scope it is in, and never moves the selector (${role})`, async ({ page, fleet }, testInfo) => {
      test.skip(testInfo.project.name !== "light", "the palette is the same in both themes");
      test.setTimeout(600_000);
      await signIn(page, fleet.central, "/fleet");
      // With All servers chosen what is about the central's own machine (Deploy on this machine) is not offered, and so is not found.
      const entries = paletteEntries({ t: (key: PlainKey) => textOf(key), can: () => true, scope: "fleet", when: { fleet: true }, features: scopedOffers(false, () => true) });
      expect(entries.length).toBeGreaterThan(40);
      const search = page.getByRole("combobox", { name: "Search apps, databases, domains, servers, settings and actions" });
      const missed: string[] = [];
      for (const entry of entries) {
        // Settings and the account are the central's: the selector is a label there, and they are not what this walk is about.
        if ((!entry.to.startsWith("/fleet") && isCentralOnlyPath(entry.to)) || entry.to === "/apps/new") continue;
        await page.goto(`${fleet.central.url}/fleet`);
        await expect(selector(page)).toHaveAccessibleName("Server: all servers");
        await page.keyboard.press("Control+k");
        await search.fill(entry.text);
        await page.keyboard.press("Enter");
        await expect(page.getByRole("dialog", { name: "Search the console" }), `"${entry.text}" (${entry.id}) was not opened by the palette`).toBeHidden();
        await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
        const landed = pathOf(page);
        if (landed !== entry.to.split("?")[0]) missed.push(`"${entry.text}" went to ${landed}, not ${entry.to} (${entry.id})`);
        if ((await selector(page).getAttribute("aria-label")) !== "Server: all servers") missed.push(`"${entry.text}" moved the selector`);
        if ((await page.getByText(REFUSAL).count()) > 0) missed.push(`"${entry.text}" ends in a refusal`);
      }
      expect(missed, missed.join("\n")).toEqual([]);
    });
  });
}

/**
 * Every entry of the bar and of the column, with the hub chosen in the selector, opens a page that works. The bar is the same as on any
 * machine; an area the hub cannot do opens the page that says why. Returns the areas that did.
 */
async function walkTheHub(page: Page, central: RunningServer): Promise<string[]> {
  await signIn(page, central, "/");
  // A hub starts on All servers: choosing it as a server is the operator's.
  await expect(selector(page)).toHaveAccessibleName("Server: all servers");
  await selector(page).click();
  await page.getByRole("menuitemradio", { name: /Hub/ }).click();
  await expect(selector(page)).not.toHaveAccessibleName("Server: all servers");
  const chosen = await selector(page).getAttribute("aria-label");

  const areas = await linksOf(bar(page));
  // No area leaves the bar because the machine cannot do it, and none of them moves the selector.
  const names = areas.map((area) => area.name);
  for (const there of [/^Applications/, /^Databases/, /^Scheduled tasks/, /^Domains/, /^Security/, /^Logs/]) {
    expect(names.some((name) => there.test(name)), `a hub's bar lacks ${String(there)}`).toBe(true);
  }
  const explained: string[] = [];
  for (const area of areas) {
    if (area.href === "/settings") continue;
    if (await openArea(page, area)) {
      explained.push(area.name);
      await expect(selector(page), `${area.name} moved the selector`).toHaveAccessibleName(chosen ?? "");
      continue;
    }
    for (const section of await linksOf(column(page))) {
      if (section.href.startsWith("/fleet")) continue;
      await open(page, section, column(page));
    }
  }
  return explained;
}

tests.hub.describe("a hub chosen in the selector has every area, and says why of the ones it cannot do", () => {
  tests.hub("every entry of the bar and of the column opens a page that works (no 4xx, no 5xx, no refusal outside the page that explains)", async ({ page, fleet }) => {
    tests.hub.setTimeout(420_000);
    // A hub is a VPS here: systemd, the journal and a firewall are its own, and what needs the role of server is what it explains.
    expect((await walkTheHub(page, fleet.central)).sort()).toEqual(["Applications", "Databases", "Domains", "Scheduled tasks"]);
  });
});

tests.nas.describe("the hub of a NAS, a container with no systemd, journal, nginx, Docker or root, keeps every area and says why of what it lacks", () => {
  tests.nas("every entry of the bar and of the column opens a page that works (no 4xx, no 5xx, no refusal outside the page that explains)", async ({ page, fleet }) => {
    tests.nas.setTimeout(420_000);
    const explained = await walkTheHub(page, fleet.central);
    // What the machine lacks is in the bar too, and its page says so: Security and Logs of a journal that is not there.
    for (const name of ["Security", "Logs"]) expect(explained, `${name} did not explain`).toContain(name);
  });

  // Item 213: "Deploy on this machine" is about the machine the central runs on, and a node is another machine.
  tests.nas("Deploy on this machine is the central's alone: not offered under a node nor under All servers, and a kept address says whose it is", async ({ page, fleet }) => {
    tests.nas.setTimeout(180_000);
    await signIn(page, fleet.central, "/");
    await expect(selector(page)).toHaveAccessibleName("Server: all servers");

    // All servers: the entry is no section of its Server column, and the stand-in for it lists the central's machine alone. (The hub's notice on the
    // fleet pages has its own way in to the central's page, which says so in its words and is not a section.)
    await page.goto("/fleet/servers");
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await expect(column(page).getByRole("link", { name: "Machine" })).toBeVisible();
    await expect(column(page).getByRole("link", { name: "Deploy on this machine" })).toHaveCount(0);
    await expect(selector(page)).toHaveAccessibleName("Server: all servers");

    // The central itself, chosen: the entry is there and the page says which machine it is about.
    await selector(page).click();
    await page.getByRole("menuitemradio", { name: /Hub/ }).click();
    await page.goto("/server");
    await expect(column(page).getByRole("link", { name: "Deploy on this machine" })).toBeVisible();
    await column(page).getByRole("link", { name: "Deploy on this machine" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Deploy on this machine" })).toBeVisible();
    await expect(page.getByText(/is the machine this central runs on\./)).toBeVisible();

    // A node, chosen: its Server column has no such entry, and the selector stays where the person put it.
    await selector(page).click();
    await page.getByRole("menuitemradio", { name: /web-2/ }).click();
    await expect(selector(page)).toHaveAccessibleName(/^Server: web-2/);
    await page.goto("/n/web-2/server");
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await expect(page.getByRole("link", { name: "Deploy on this machine" })).toHaveCount(0);

    // An address kept from before names a node: it says whose the page is, and moves nothing until the link that says so is pressed.
    await page.goto("/n/web-2/server/deploy-here");
    await expect(page.getByRole("heading", { level: 2, name: /^This page is about .+, not web-2$/ })).toBeVisible();
    await expect(selector(page)).toHaveAccessibleName(/^Server: web-2/);
    await expect(page.getByRole("link", { name: /^Back to .+ on web-2$/ })).toBeVisible();
    await page.getByRole("link", { name: /^Open it on / }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Deploy on this machine" })).toBeVisible();
    expect(pathOf(page)).toBe("/server/deploy-here");
  });
});
