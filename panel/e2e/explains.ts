/**
 * What the page of an area a machine cannot do owes, held in one place for the walks that press the bar (nas.spec.ts, scope.spec.ts).
 *
 * The bar keeps every area whatever the machine can do (an option does not vanish because this machine cannot
 * do it), so the option leads to a page that says why (`FeatureUnavailable`). That page is a page like the others: the server's own words,
 * no second column of sections that would all lead back to it, no "Try again" that could never work, and every way on it offers opens a
 * page that works and is not another explanation.
 */

import type { Locator, Page } from "@playwright/test";

import { expect, settle } from "./fixtures";

/** The page of an area the machine cannot do, which is where the bar's own option for it leads. */
export const explanation = (page: Page): Locator => page.getByRole("heading", { level: 2, name: /^Not available on / });

/**
 * Checks the explanation on screen. Each way on it offers is pressed by its address, so it works from a bookmark too, and the page is come back to.
 *
 * @param page The page, on the explanation.
 * @param link What was pressed to get here, for the messages.
 * @param refusal What a refusal of the server looks like in a page that should not have one.
 */
export async function expectExplains(page: Page, link: { name: string; href: string }, refusal: RegExp): Promise<void> {
  const main = page.getByRole("main");
  await expect(page.locator('aside[data-frame="column"]'), `${link.name} draws a column of sections over its explanation`).toHaveCount(0);
  await expect(main.getByRole("button", { name: /try again/i })).toHaveCount(0);
  const ways = await main.getByRole("link").evaluateAll((all) => all.map((one) => one.getAttribute("href") ?? ""));
  expect(ways.length, `${link.name} explains and offers no way on`).toBeGreaterThan(0);
  for (const way of new Set(ways)) {
    await page.goto(way);
    // A page, or the dialog that a link such as "Add a server" opens over one (the page behind it is then out of the accessibility tree).
    await expect(page.getByRole("heading", { level: 1 }).or(page.getByRole("dialog")).first(), `${link.name}: ${way} draws nothing`).toBeVisible();
    await settle(page);
    await expect(explanation(page), `${link.name}: ${way} ends in another explanation`).toHaveCount(0);
    await expect(page.getByText(refusal), `${link.name}: ${way} ends in a refusal`).toHaveCount(0);
  }
  await page.goto(link.href);
  await expect(explanation(page)).toBeVisible();
}
