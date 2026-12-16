import { describe, expect, it } from "vitest";

import { settingsHome as english } from "../../i18n/en/settingsHome";
import { settingsHome as spanish } from "../../i18n/es/settingsHome";
import { SETTINGS_SCREENS, groupSettings } from "../nav/settings";

/**
 * Settings opens on a door for every section, each with one line on what is inside (`SettingsHome`): the line is looked up by the
 * section's id, so a section added to the register with no line was drawn as the key it was looked up by, `settingsHome.summary.<id>`,
 * which is what two sections did for a release.
 */
describe("the line beside each door of Settings", () => {
  const ids = groupSettings(SETTINGS_SCREENS)
    .flatMap((group) => group.sections)
    .map((section) => section.id.replace(/^settings\./, ""));

  it("has the register's sections to check", () => {
    expect(ids.length).toBeGreaterThan(20);
    expect(ids).toContain("approval-policy");
    expect(ids).toContain("assistant");
  });

  it.each([
    ["English", english.summary],
    ["Spanish", spanish.summary],
  ] as const)("is written in %s for every section there is", (_language, lines) => {
    const written: Record<string, string> = { ...lines };
    expect(ids.filter((id) => (written[id] ?? "").trim() === "")).toEqual([]);
  });

  it("says nothing of a section that is not there, in either language", () => {
    for (const lines of [english.summary, spanish.summary]) {
      expect(Object.keys(lines).filter((id) => !ids.includes(id))).toEqual([]);
    }
  });
});
