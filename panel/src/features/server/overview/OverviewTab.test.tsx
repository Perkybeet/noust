/**
 * The readings of a server's first page when the machine does not say how loaded it is: the page says so and offers to ask
 * again. A placeholder that never fills is not an answer.
 */

import { screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { expectNoAxeViolations } from "../../../test/axe";
import { renderConsole } from "../../../test/console";
import { MACHINE, fakeBackend, json, problem, signedInRoutes } from "../../../test/fakes";
import { overviewFixture } from "../../overview/testFixtures";
import { onDesktop, serverRoutes } from "../testing";

beforeEach(onDesktop);

/** The card of one reading. */
function card(name: string): HTMLElement {
  const found = screen.getByRole("heading", { name }).closest<HTMLElement>("[data-level]") ?? screen.getByRole("heading", { name }).closest("section");
  if (found === null) throw new Error(`no card named ${name}`);
  return found;
}

describe("a reading that could not be read", () => {
  it("says what failed, in the system's words, and reads again when asked", async () => {
    let broken = true;
    fakeBackend({
      ...signedInRoutes(),
      ...serverRoutes(),
      "GET /api/overview": () => json(200, overviewFixture()),
      "GET /api/system/machine": () => (broken ? problem(500, "internal_error", "psutil: /proc is not there") : json(200, MACHINE)),
    });
    const { user, container } = renderConsole("/server");

    expect(await screen.findByText("Could not read how loaded the server is")).toBeInTheDocument();
    expect(screen.getByText("psutil: /proc is not there")).toBeInTheDocument();
    expect(within(card("CPU")).getByText("-")).toBeInTheDocument();
    await expectNoAxeViolations(container);

    broken = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => {
      expect(screen.queryByText("Could not read how loaded the server is")).not.toBeInTheDocument();
    });
    expect(within(card("CPU")).queryByText("-")).not.toBeInTheDocument();
  });

  it("says that the disk could not be read where its reading would be", async () => {
    const overview = overviewFixture();
    fakeBackend({
      ...signedInRoutes(),
      ...serverRoutes(),
      "GET /api/overview": () => json(200, { ...overview, disk: { ...overview.disk, error: "statvfs: input/output error" } }),
    });
    renderConsole("/server");

    expect(await screen.findByText("The disk could not be read")).toBeInTheDocument();
    expect(within(card("Disk")).getByText("-")).toBeInTheDocument();
  });
});
