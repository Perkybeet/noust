import { screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { screenWidth } from "../features/app/testRoutes";
import { expectNoAxeViolations } from "../test/axe";
import { renderConsole } from "../test/console";
import { NODES, fakeBackend, json, onNode, signedInRoutes } from "../test/fakes";
import { hubSession } from "../test/nas";
import { forgetServer, rememberServer } from "./lastServer";

/**
 * Deploy on this machine is about the machine the central runs on and about no other server (item 213). It was once opened on a node
 * and read, as that node's, what was the NAS's: the menu offered it with a node chosen and with "All servers", and the page spoke of the
 * central's Docker under the node's name. These are his words as cases: the central chosen has it, nothing else does, and an address that
 * was kept says whose it is and gives the way, without moving the selector under the person's feet (item 196).
 */

function fleet() {
  return fakeBackend({
    ...onNode("web-2", signedInRoutes()),
    ...onNode("db-1", signedInRoutes()),
    ...signedInRoutes(hubSession()),
    "GET /api/nodes": () => json(200, { items: NODES }),
  });
}

async function consoleAt(path: string) {
  screenWidth(1440);
  const backend = fleet();
  const harness = renderConsole(path);
  await screen.findByRole("heading", { level: 1 });
  return { ...harness, backend };
}

/** The second column of the frame, where the sections of Server are listed. */
const column = (): HTMLElement => {
  const aside = document.querySelector<HTMLElement>('aside[data-frame="column"]');
  if (aside === null) throw new Error("the frame has no second column");
  return aside;
};

const DEPLOY_HERE = { name: "Deploy on this machine" };

beforeEach(() => {
  forgetServer();
});

describe("the menu of Server", () => {
  it("has Deploy on this machine with the central itself chosen, which is whose it is", async () => {
    rememberServer(null);
    await consoleAt("/server");
    expect(await within(column()).findByRole("link", DEPLOY_HERE)).toHaveAttribute("href", "/server/deploy-here");
  });

  it("does not have it with a node chosen: the machine the page speaks of is not the node's", async () => {
    await consoleAt("/n/web-2/server");
    // The column is the node's: its machine's sections are there, and the central's is not.
    expect(await within(column()).findByRole("link", { name: "Folders and builds" })).toBeInTheDocument();
    expect(within(column()).queryByRole("link", DEPLOY_HERE)).toBeNull();
  });

  it("does not have it with All servers chosen, where it used to be one more row of the fleet's", async () => {
    await consoleAt("/fleet/servers");
    expect(await within(column()).findByRole("link", { name: /^Folders and builds/ })).toBeInTheDocument();
    expect(within(column()).queryByRole("link", DEPLOY_HERE)).toBeNull();
    expect(document.querySelector('a[href="/fleet/server/deploy-here"]')).toBeNull();
  });
});

describe("the address of Deploy on this machine on a node, kept from before", () => {
  it("says it is about the central's machine and not the node's, and does not offer to turn Docker on for the node", async () => {
    const { container } = await consoleAt("/n/web-2/server/deploy-here");
    const main = await screen.findByRole("main");
    // Whose it is, in a title a person reads before anything: the central by its name and the node by its own.
    expect(await within(main).findByRole("heading", { level: 2, name: "This page is about nas-casa, not web-2" })).toBeInTheDocument();
    expect(within(main).getByText(/the machine it runs on/)).toBeInTheDocument();
    // Nothing of the central's machine is read to say it, and nothing is run on it for a node's page.
    expect(within(main).queryByRole("button", { name: "Run again" })).toBeNull();
    expect(within(main).queryByText(/Docker access is root access/)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("gives two ways on, each to a page that works: the central's, chosen in its words, and the node's own Server", async () => {
    await consoleAt("/n/web-2/server/deploy-here");
    const main = await screen.findByRole("main");
    const links = await within(main).findAllByRole("link");
    const targets = links.map((link) => `${link.textContent} -> ${link.getAttribute("href")}`);
    expect(targets).toEqual(["Open it on nas-casa -> /server/deploy-here", "Back to Server on web-2 -> /n/web-2/server"]);
  });

  it("leaves the selector on the node until the person chooses the central with the link that says so", async () => {
    const { user, location } = await consoleAt("/n/web-2/server/deploy-here");
    expect(await screen.findByRole("button", { name: "Server: web-2" })).toBeInTheDocument();
    await user.click(await within(await screen.findByRole("main")).findByRole("link", { name: "Open it on nas-casa" }));
    await waitFor(() => {
      expect(location().pathname).toBe("/server/deploy-here");
    });
    // On the central's own page: the page that turns Docker on, which says the machine it is about.
    expect(await screen.findByRole("heading", { level: 1, name: "Deploy on this machine" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /^Server: nas-casa/ })).toBeInTheDocument();
  });
});

describe("the page on the central itself", () => {
  it("names the machine it is about under its title", async () => {
    rememberServer(null);
    await consoleAt("/server/deploy-here");
    const title = await screen.findByRole("heading", { level: 1, name: "Deploy on this machine" });
    const header = title.closest("header") ?? document.body;
    expect(within(header).getByText("nas-casa")).toBeInTheDocument();
  });
});

describe("switching to a node from that page", () => {
  it("opens the node's Server and not a page it does not have", async () => {
    rememberServer(null);
    const { user, location } = await consoleAt("/server/deploy-here");
    await user.click(await screen.findByRole("button", { name: /^Server: nas-casa/ }));
    await user.click(await screen.findByRole("menuitemradio", { name: /^web-2/ }));
    await waitFor(() => {
      expect(location().pathname).toBe("/server");
      expect(location().search).toMatchObject({ node: "web-2" });
    });
  });
});

describe("the fleet's stand-in for the section", () => {
  it("lists only the central, the one server that has it, when the address is typed", async () => {
    await consoleAt("/fleet/server/deploy-here");
    const main = await screen.findByRole("main");
    expect(await within(main).findByRole("link", { name: "Open on nas-casa" })).toBeInTheDocument();
    expect(within(main).queryByRole("link", { name: "Open on web-2" })).toBeNull();
    expect(within(main).queryByRole("link", { name: "Open on db-1" })).toBeNull();
  });
});
