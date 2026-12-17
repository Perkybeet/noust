/**
 * A toast never covers the buttons of a dialog, at any size of window. A toast is drawn at the foot of the screen and a dialog's
 * buttons are at the foot of the dialog: on a short or a narrow screen the toast lay over the very button a person was about to
 * press, and a toast under the pointer does not time out, so it stayed and the button could not be pressed. While a modal is open the
 * toasts are drawn in a strip it keeps above its footer (components/ui/toastDock.ts), and they are still announced by the two live
 * regions they were always in.
 *
 * The failure is made the way a real one is: the server refuses the removal of a backup destination (429, what the console
 * says as a toast while the dialog that asked stays open), at the sizes where the two used to meet (a phone turned on its side
 * and a laptop window not tall enough), and in both themes through the projects.
 */

import type { Locator } from "@playwright/test";

import { expect, settle, signIn, test } from "./fixtures";

const SIZES = [
  { width: 390, height: 844 },
  { width: 844, height: 390 },
  { width: 768, height: 500 },
  { width: 1024, height: 420 },
  { width: 1280, height: 540 },
  { width: 1440, height: 900 },
] as const;

/** Where each footer button of the open dialog is pressed, and what is there: "" when it is the button itself. */
async function whatIsOverTheButtons(dialog: Locator): Promise<string[]> {
  return dialog.evaluate((popup) => {
    const found: string[] = [];
    for (const button of popup.querySelectorAll("footer button")) {
      const box = button.getBoundingClientRect();
      const inset = 3;
      const points = [
        [box.left + box.width / 2, box.top + box.height / 2],
        [box.left + inset, box.top + inset],
        [box.right - inset, box.top + inset],
        [box.left + inset, box.bottom - inset],
        [box.right - inset, box.bottom - inset],
      ] as const;
      for (const [x, y] of points) {
        const at = document.elementFromPoint(x, y);
        if (at === button || (at !== null && button.contains(at))) continue;
        found.push(`${button.textContent} is under ${at?.closest(".toast") ? "a toast" : (at?.tagName.toLowerCase() ?? "nothing")}`);
        break;
      }
    }
    return found;
  });
}

for (const size of SIZES) {
  test(`a toast does not cover the buttons of a dialog at ${String(size.width)} x ${String(size.height)}`, async ({ page, consoleServer, problems }) => {
    problems.expect(/status of 429 .*\/api\/backup-destinations\//);
    await page.setViewportSize(size);
    await page.route("**/api/backup-destinations/offsite-sftp**", async (route) => {
      if (route.request().method() !== "DELETE") return route.fallback();
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "30" },
        json: { error: "rate_limited", detail: "Too many requests.", hint: null, fields: null, output: null },
      });
    });
    await signIn(page, consoleServer, "/backups/destinations");
    await page.getByRole("button", { name: /Actions for offsite-sftp/ }).first().click();
    await page.getByRole("menuitem", { name: "Remove" }).click();
    const dialog = page.getByRole("alertdialog", { name: "Remove offsite-sftp" });
    await expect(dialog).toBeVisible();
    await settle(page);
    await dialog.getByRole("button", { name: "Remove destination" }).click();

    // It is announced where it always was: the console's two live regions, not hidden from a screen reader by the dialog.
    const alert = page.getByRole("alert").filter({ hasText: "Could not remove the destination" });
    await expect(alert).toContainText("Could not remove the destination");
    await expect(page.locator('[data-toast-region="polite"]')).toContainText("Too many requests");
    expect(await page.locator("[data-toast-region]").evaluateAll((regions) => regions.map((region) => region.closest('[aria-hidden="true"], [inert]') !== null))).toEqual([false, false]);
    await expect(page.locator(".toast").first()).toBeVisible();
    await settle(page);

    expect(await whatIsOverTheButtons(dialog)).toEqual([]);

    // With the pointer resting on the toast (which keeps it there and fans the stack out) the buttons are still free.
    const box = await page.locator(".toast").first().boundingBox();
    if (box === null) throw new Error("the toast has no box");
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await expect(page.locator(".toast").first()).toBeVisible();
    expect(await whatIsOverTheButtons(dialog)).toEqual([]);

    // And a person can still press one: the dialog closes.
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
  });
}

test("the toasts go back to the foot of the screen when the dialog is closed", async ({ page, consoleServer, problems }) => {
  problems.expect(/status of 429 .*\/api\/backup-destinations\//);
  await page.setViewportSize({ width: 1280, height: 540 });
  await page.route("**/api/backup-destinations/offsite-sftp**", async (route) => {
    if (route.request().method() !== "DELETE") return route.fallback();
    return route.fulfill({ status: 429, headers: { "Retry-After": "30" }, json: { error: "rate_limited", detail: "Too many requests.", hint: null, fields: null, output: null } });
  });
  await signIn(page, consoleServer, "/backups/destinations");
  await page.getByRole("button", { name: /Actions for offsite-sftp/ }).first().click();
  await page.getByRole("menuitem", { name: "Remove" }).click();
  const dialog = page.getByRole("alertdialog", { name: "Remove offsite-sftp" });
  await settle(page);
  await dialog.getByRole("button", { name: "Remove destination" }).click();
  const viewport = page.getByRole("region", { name: "Notifications" });
  await expect(viewport).toHaveAttribute("data-docked", "");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect(viewport).not.toHaveAttribute("data-docked");
  // Where it was before there was a dialog: the right edge, a notch above the foot of the window.
  await expect
    .poll(async () => {
      const toast = await page.locator(".toast").first().boundingBox();
      return toast !== null && toast.y + toast.height > 540 - 40 && toast.x + toast.width > 1280 - 40;
    })
    .toBe(true);
});
