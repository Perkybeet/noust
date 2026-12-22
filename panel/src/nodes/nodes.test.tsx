import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { api } from "../api/client";
import { setLocale } from "../app/locale";
import { expectNoAxeViolations } from "../test/axe";
import { renderConsole } from "../test/console";
import { APPS, FakeEventSource, MACHINE, NODES, fakeBackend, json, onNode, problem, signedInRoutes } from "../test/fakes";
import type { RouteHandler } from "../test/fakes";
import { expectLabelInName } from "../test/labelInName";

/** What web-2 runs: other applications than this server, so a page shows whose data it is. */
const WEB2_APPS = [{ ...APPS[0], domain: "api.web2.example", name: "api" }];

function fleet(nodes: unknown[] = NODES, extra: Record<string, RouteHandler> = {}) {
  return fakeBackend({
    ...signedInRoutes(),
    ...onNode("web-2", signedInRoutes()),
    ...onNode("db-1", signedInRoutes()),
    "GET /api/nodes/web-2/api/apps": () => json(200, { total: WEB2_APPS.length, apps: WEB2_APPS }),
    "GET /api/nodes/web-2/api/system/machine": () => json(200, { ...MACHINE, hostname: "web-2.internal" }),
    "GET /api/nodes": () => json(200, { items: nodes }),
    ...extra,
  });
}

async function consoleAt(path: string, backend = fleet()) {
  const harness = renderConsole(path);
  await screen.findByRole("heading", { level: 1 });
  return { ...harness, backend };
}

function trigger(name: RegExp | string) {
  return screen.findByRole("button", { name });
}

describe("a page on a node", () => {
  it("reads everything from the node through the central, and its own session from the central", async () => {
    const { backend } = await consoleAt("/n/web-2/apps");
    expect(await screen.findByRole("link", { name: "api.web2.example" })).toBeInTheDocument();
    expect(screen.queryByText("shop.example.com")).toBeNull();
    expect(backend.callsTo("GET /api/nodes/web-2/api/apps").length).toBeGreaterThan(0);
    expect(backend.callsTo("GET /api/apps")).toHaveLength(0);
    // The operator's credentials are the central's: never forwarded.
    expect(backend.callsTo("GET /api/auth/session").length).toBeGreaterThan(0);
    expect(backend.calls.some((call) => call.path.startsWith("/api/nodes/web-2/api/auth"))).toBe(false);
  });

  it("keeps every link on the node, and the central's own pages off it", async () => {
    const { history, location } = await consoleAt("/n/web-2/apps");
    const app = await screen.findByRole("link", { name: "api.web2.example" });
    expect(app).toHaveAttribute("href", "/n/web-2/apps/api.web2.example");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Databases" })).toHaveAttribute("href", "/n/web-2/databases");
    expect(within(nav).getByRole("link", { name: "Home" })).toHaveAttribute("href", "/n/web-2");
    // Settings is the central's: its door never carries the node (see below).
    expect(screen.getAllByRole("link", { name: "Settings" })[0]).toHaveAttribute("href", "/settings");

    fireEvent.click(within(nav).getByRole("link", { name: /^Server\b/ }));
    // A server's page is titled by the server: on a node, the node.
    await screen.findByRole("heading", { level: 1, name: "web-2" });
    // Services live under Server now: the sidebar opens Server, on the node.
    await waitFor(() => {
      expect(history.location.pathname).toBe("/n/web-2/server");
    });
    expect(location().pathname).toBe("/server");
    expect(location().search).toMatchObject({ node: "web-2" });
  });

  it("opens the server's own page from the bar, and the list of servers only from All servers", async () => {
    const { location } = await consoleAt("/apps");
    const nav = screen.getByRole("navigation", { name: "Main" });
    // The central is one more server of the list: with it chosen, Server is its own page, never the list.
    await waitFor(() => {
      expect(within(nav).getByRole("link", { name: /^Server\b/ })).toHaveAttribute("href", "/server");
    });
    fireEvent.click(within(nav).getByRole("link", { name: /^Server\b/ }));
    await waitFor(() => {
      expect(location().pathname).toBe("/server");
    });
  });

  it("opens the list of servers from the bar on All servers, where picking a server is a row of it", async () => {
    const { location } = await consoleAt("/fleet/apps");
    const nav = screen.getByRole("navigation", { name: "Main" });
    await waitFor(() => {
      expect(within(nav).getByRole("link", { name: /^Servers/ })).toHaveAttribute("href", "/fleet/servers");
    });
    fireEvent.click(within(nav).getByRole("link", { name: /^Servers/ }));
    await waitFor(() => {
      expect(location().pathname).toBe("/fleet/servers");
    });
    expect(await screen.findByRole("heading", { level: 1, name: "Servers" })).toBeInTheDocument();
  });

  it("opens a shared link to a node's application tab, titled with the node", async () => {
    fleet(NODES, {
      "GET /api/nodes/web-2/api/apps/api.web2.example": () => json(200, WEB2_APPS[0]),
    });
    renderConsole("/n/web-2/apps/api.web2.example/logs");
    expect(await screen.findByRole("heading", { level: 1, name: "api.web2.example" })).toBeInTheDocument();
    await waitFor(() => {
      expect(document.title).toBe("Logs - api.web2.example - web-2 - Noust");
    });
  });

  it("listens to the node's event stream, and writes what it says into the node's entries", async () => {
    await consoleAt("/n/web-2/apps");
    const source = FakeEventSource.latest();
    expect(source.url).toBe("/api/nodes/web-2/events");
    // On a fleet the selector names the server; the strip shows its readings.
    const strip = screen.getByRole("group", { name: "This machine" });
    await within(strip).findByRole("link", { name: /9 running, 1 failed, 2 stopped/ });
    act(() => {
      source.open();
      source.emit("machine", { ...MACHINE, units: { running: 4, failed: 3, stopped: 0 } });
    });
    expect(await within(strip).findByRole("link", { name: /4 running, 3 failed, 0 stopped/ })).toBeInTheDocument();
  });

  it("listens to this server's own stream on this server", async () => {
    await consoleAt("/apps");
    expect(FakeEventSource.latest().url).toBe("/events");
  });

  it("confirms it's you with the central, then retries the node's action", async () => {
    let elevated = false;
    const backend = fleet(NODES, {
      "POST /api/auth/elevate": () => {
        elevated = true;
        return json(200, { elevated_until: "2026-09-25T18:10:00+00:00" });
      },
      "DELETE /api/nodes/web-2/api/apps/api.web2.example": () =>
        elevated ? json(202, { job_id: "j1", status: "pending" }) : problem(403, "elevation_required", "Confirm it's you to continue"),
    });
    const { user } = await consoleAt("/n/web-2/apps", backend);
    const deletion = api("DELETE", "/api/apps/api.web2.example");
    const dialog = await screen.findByRole("dialog", { name: "Confirm it's you" });
    await user.type(within(dialog).getByLabelText("Authentication code"), "123456");
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    await expect(deletion).resolves.toMatchObject({ job_id: "j1" });
    expect(backend.callsTo("POST /api/auth/elevate")).toHaveLength(1);
    expect(backend.calls.some((call) => call.path === "/api/nodes/web-2/api/auth/elevate")).toBe(false);
    expect(backend.callsTo("DELETE /api/nodes/web-2/api/apps/api.web2.example")).toHaveLength(2);
  });
});

describe("a node the central cannot use", () => {
  const unreachable = () =>
    problem(502, "node_unreachable", "Node web-2 did not answer through its tunnel.", {
      hint: "Check the node from Settings, or run `noust node test web-2`.",
      output: "ConnectError: [Errno 111] Connection refused",
    });

  it("says which node, with the central's hint and the tunnel's own words verbatim", async () => {
    await consoleAt("/n/web-2/apps", fleet(NODES, { "GET /api/nodes/web-2/api/apps": unreachable }));
    expect(await screen.findByText("web-2 is not answering")).toBeInTheDocument();
    expect(screen.getByText("Check the node from Settings, or run `noust node test web-2`.")).toBeInTheDocument();
    expect(screen.getByText("Node web-2 did not answer through its tunnel.")).toBeInTheDocument();
    expect(screen.getByText("ConnectError: [Errno 111] Connection refused")).toBeInTheDocument();
    expect(screen.queryByText("Could not load applications")).toBeNull();
  });

  it("says a refusal as one, in Spanish too", async () => {
    await act(() => setLocale("es"));
    await consoleAt(
      "/n/web-2/apps",
      fleet(NODES, {
        "GET /api/nodes/web-2/api/apps": () =>
          problem(502, "node_refused", "Node web-2 refused this central's fleet token.", { output: '{"error":"unauthorized"}' }),
      }),
    );
    expect(await screen.findByText("web-2 rechazó a este servidor")).toBeInTheDocument();
    // No hint from the central: the console's own sentence, and the node's answer verbatim.
    expect(screen.getByText("web-2 ya no acepta el token de flota de este servidor.")).toBeInTheDocument();
    expect(screen.getByText("Node web-2 refused this central's fleet token.")).toBeInTheDocument();
    expect(screen.getByText('{"error":"unauthorized"}')).toBeInTheDocument();
  });
});

describe("the server selector", () => {
  it("is not there on a server with no nodes", async () => {
    await consoleAt("/apps", fleet([]));
    await screen.findByRole("link", { name: "shop.example.com" });
    expect(screen.queryByRole("button", { name: /^Server:/ })).toBeNull();
  });

  it("stays open when the page behind it finishes loading", async () => {
    const { user, router } = await consoleAt("/apps");
    await user.click(await trigger(/^Server: web-01/));
    const menu = await screen.findByRole("menu", { name: /^Server: web-01/ });
    await waitFor(() => {
      expect(menu).toContainElement(document.activeElement as HTMLElement);
    });
    await act(async () => {
      await router.navigate({ to: "/activity" });
    });
    await waitFor(() => {
      expect(document.querySelector("main [data-page-title]")).toHaveTextContent("Activity");
    });
    expect(menu).toContainElement(document.activeElement as HTMLElement);
    await user.click(within(menu).getByRole("menuitemradio", { name: /^web-2/ }));
    await waitFor(() => {
      expect(screen.queryByRole("menu")).toBeNull();
    });
  });

  it("names the server on screen, lists every server with its state and version, and has no violations", async () => {
    const { user } = await consoleAt("/apps");
    const button = await trigger(/^Server: web-01/);
    expect(button).toHaveTextContent("web-01");
    await user.click(button);
    const menu = await screen.findByRole("menu", { name: /^Server: web-01/ });
    const items = within(menu).getAllByRole("menuitemradio");
    // Two places, none pretending to be another: all servers, or a server. The central is one more server of the list, marked as such.
    expect(items.map((item) => item.textContent)).toEqual([
      "All servers The fleet at once: 3 servers",
      "web-01 This server central · Noust 2.0.0",
      "web-2 Reachable · Noust 2.0.0",
      "db-1 Unreachable · Noust 1.9.0",
    ]);
    expect(items[1]).toHaveAttribute("aria-checked", "true");
    expect(items[0]).toHaveAttribute("aria-checked", "false");
    expect(items[2]).toHaveAttribute("aria-checked", "false");
    expect(screen.queryByRole("menuitemradio", { name: /^This central/ })).toBeNull();
    await expectNoAxeViolations(menu);
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("menu")).toBeNull();
    });
    await expectNoAxeViolations(document.body, { page: true });
  });

  it("switches to a node on the same page, says so, and moves on with its data", async () => {
    const { user, history, backend } = await consoleAt("/apps");
    await screen.findByRole("link", { name: "shop.example.com" });
    await user.click(await trigger(/^Server: web-01/));
    await user.click(await screen.findByRole("menuitemradio", { name: /^web-2/ }));
    await waitFor(() => {
      expect(history.location.pathname).toBe("/n/web-2/apps");
    });
    expect(await screen.findByRole("link", { name: "api.web2.example" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "shop.example.com" })).toBeNull();
    expect(await trigger("Server: web-2")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId("announcer-polite")).toHaveTextContent("Now on web-2");
    });
    expect(backend.callsTo("GET /api/nodes/web-2/api/apps").length).toBeGreaterThan(0);
  });

  it("stays in the area, at its list, when the page is about something the other server may not have", async () => {
    fleet(NODES, { "GET /api/nodes/web-2/api/apps/api.web2.example": () => json(200, WEB2_APPS[0]) });
    const { user, history } = renderConsole("/n/web-2/apps/api.web2.example/logs");
    await screen.findByRole("heading", { level: 1, name: "api.web2.example" });
    await user.click(await trigger("Server: web-2"));
    await user.click(await screen.findByRole("menuitemradio", { name: /^web-01/ }));
    await waitFor(() => {
      expect(history.location.pathname).toBe("/apps");
    });
    expect(await trigger(/^Server: web-01/)).toBeInTheDocument();
  });

  it("works from the keyboard", async () => {
    const { user, history } = await consoleAt("/server/services");
    const button = await trigger(/^Server: web-01/);
    button.focus();
    await user.keyboard("{Enter}");
    const menu = await screen.findByRole("menu", { name: /^Server: web-01/ });
    await waitFor(() => {
      expect(within(menu).getAllByRole("menuitemradio")[0]).toHaveFocus();
    });
    await user.keyboard("{ArrowDown}{ArrowDown}{Enter}");
    await waitFor(() => {
      expect(history.location.pathname).toBe("/n/web-2/server/services");
    });
    // Focus goes to the new page, not to a control that was replaced.
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Services" })).toHaveFocus();
    });
  });

  it("says a node that does not answer on the button itself", async () => {
    await consoleAt("/n/db-1/apps");
    const button = await trigger("Server: db-1, Unreachable");
    expect(button).toHaveTextContent("db-1 Unreachable");
    expectLabelInName(button);
  });

  it("speaks Spanish", async () => {
    await act(() => setLocale("es"));
    const { user } = await consoleAt("/apps");
    await user.click(await trigger(/^Servidor: web-01/));
    const menu = await screen.findByRole("menu", { name: /^Servidor: web-01/ });
    expect(within(menu).getAllByRole("menuitemradio").map((item) => item.textContent)).toEqual([
      "Todos los servidores Toda la flota a la vez: 3 servidores",
      "web-01 Este servidor central · Noust 2.0.0",
      "web-2 Accesible · Noust 2.0.0",
      "db-1 Inaccesible · Noust 1.9.0",
    ]);
    await expectNoAxeViolations(menu);
  });

  it("is in the command palette", async () => {
    const { user, history } = await consoleAt("/apps");
    await trigger(/^Server: web-01/);
    await user.keyboard("{Control>}k{/Control}");
    const input = await screen.findByRole("combobox");
    await user.type(input, "switch to server web");
    await user.click(await screen.findByRole("option", { name: "Switch to server web-2" }));
    await waitFor(() => {
      expect(history.location.pathname).toBe("/n/web-2/apps");
    });
  });
});

describe("the shell on a node", () => {
  it("says when the node runs another Noust than this server", async () => {
    await consoleAt("/n/db-1/apps");
    const notice = await screen.findByRole("region", { name: "About db-1" });
    expect(notice).toHaveTextContent("db-1 runs Noust 1.9.0, older than this server's 2.0.0.");
  });

  it("says nothing on a node on the same version", async () => {
    await consoleAt("/n/web-2/apps");
    await screen.findByRole("link", { name: "api.web2.example" });
    expect(screen.queryByRole("region", { name: "About web-2" })).toBeNull();
  });

  it("says when there is no such node, with the way back", async () => {
    await consoleAt("/n/nope/apps");
    expect(await screen.findByText("This server has no node named nope.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to this server" })).toHaveAttribute("href", "/");
  });
});

describe("the two contexts", () => {
  it("names the server in the selector and in an application's column, and never above a page's title (item 92)", async () => {
    await consoleAt("/apps/shop.example.com");
    // The scope selector of the top bar says which server this is.
    expect(await trigger(/^Server: web-01/)).toBeInTheDocument();
    const main = screen.getByRole("main");
    await screen.findByRole("heading", { level: 1, name: "shop.example.com" });
    expect(within(main).queryByText((_, element) => element?.tagName === "P" && element.textContent === "Server web-01")).toBeNull();
  });

  it("says All servers on the fleet's pages, keeping the area, and the bar follows, never a silent jump", async () => {
    const { user, history } = await consoleAt("/n/web-2/apps");
    await user.click(await trigger("Server: web-2"));
    await user.click(await screen.findByRole("menuitemradio", { name: /^All servers/ }));
    // The area is kept: the fleet's face of Applications, not the fleet's summary.
    await waitFor(() => {
      expect(history.location.pathname).toBe("/fleet/apps");
    });
    expect(await trigger("Server: all servers")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId("announcer-polite")).toHaveTextContent("Viewing all servers");
    });
    // The bar is the same areas (NV-10), each at its page of All servers: its own face where it has one and, where it has none, the table
    // of servers under /fleet. Never the last server's page under the fleet's name, and no area that opens a page of one server.
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    if (nav === undefined) throw new Error("no main navigation");
    expect(within(nav).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      "/fleet",
      "/fleet/apps",
      "/fleet/catalog",
      "/fleet/databases",
      "/fleet/cron",
      "/fleet/domains",
      "/fleet/network",
      "/fleet/logs",
      "/fleet/alerts",
      "/fleet/activity",
      "/fleet/backups",
      "/fleet/security",
      "/fleet/servers",
      "/settings",
    ]);
    // Settings are the central's, whichever server the operator came from.
    expect(screen.getAllByRole("link", { name: "Settings" })[0]).toHaveAttribute("href", "/settings");

    // Choosing a server from the fleet's pages opens the area the page is the face of, on that server.
    await user.click(await trigger("Server: all servers"));
    await user.click(await screen.findByRole("menuitemradio", { name: /^web-2/ }));
    await waitFor(() => {
      expect(history.location.pathname).toBe("/n/web-2/apps");
    });
  });

  it("makes Settings the central's: the node is dropped, the selector is a label with its reason, and the bar leads back to the server chosen", async () => {
    const { user, location } = await consoleAt("/n/web-2/settings/notifications");
    const nav = await screen.findByRole("navigation", { name: "Settings sections" });
    // The node is dropped from the address: what is written here is the central's.
    expect(location().pathname).toBe("/settings/notifications");
    expect(location().search).not.toHaveProperty("node");
    expect(within(nav).getByRole("link", { name: "General" })).toHaveAttribute("href", "/settings/general");
    expect(within(nav).getByRole("link", { name: /^API tokens/ })).toHaveAttribute("href", "/settings/tokens");
    // The sections that are each server's own open their table of servers, never one server's page.
    expect(within(nav).getByRole("link", { name: /^Integrations/ })).toHaveAttribute("href", "/settings/integrations");
    expect(within(nav).getByText("Notices")).toBeInTheDocument();
    expect(within(nav).getByText("API")).toBeInTheDocument();
    // Nothing says whose a section is, and the selector is a label that names the central and says why nothing is chosen.
    expect(screen.queryByText("All the fleet")).toBeNull();
    expect(screen.getByRole("group", { name: "Server: web-01, the central. Not chosen here" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Server:/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Why it is not chosen here" }));
    expect(await screen.findByText("What is here belongs to the central")).toBeInTheDocument();
    await user.keyboard("{Escape}");

    await user.click(within(nav).getByRole("link", { name: /^API tokens/ }));
    await waitFor(() => {
      expect(location().pathname).toBe("/settings/tokens");
    });
    // The tokens of each server are managed on that server, and the page says so.
    expect(await screen.findByText("Each server's tokens are managed on that server")).toBeInTheDocument();
    // The bar still leads to the server that was chosen.
    expect(within(screen.getAllByRole("navigation", { name: "Main" })[0] ?? nav).getByRole("link", { name: "Databases" })).toHaveAttribute("href", "/n/web-2/databases");
  });

  it("draws the selector as a label on the table of servers, where no server is chosen, and as a control on a server's own page of it", async () => {
    await consoleAt("/settings/log-shipping");
    expect(await screen.findByRole("group", { name: "Server: web-01, the central. Not chosen here" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Server:/ })).toBeNull();
  });

  it("opens a server's own page of what is each server's own, with the way back to the table", async () => {
    const { location } = await consoleAt("/n/web-2/settings/log-shipping");
    // The page keeps the node, and the selector counts there.
    expect(location().pathname).toBe("/settings/log-shipping");
    expect(location().search).toMatchObject({ node: "web-2" });
    expect(await trigger("Server: web-2")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Back to all servers" })).toHaveAttribute("href", "/settings/log-shipping");
  });

  it("leaves the server the person had chosen where it was while they are on a page of the central, and the bar follows it", async () => {
    const { user, location } = await consoleAt("/n/web-2/apps");
    const door = screen.getAllByRole("link", { name: "Settings" })[0];
    if (door === undefined) throw new Error("no door to Settings");
    await user.click(door);
    await waitFor(() => {
      expect(location().pathname).toBe("/settings");
    });
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    if (nav === undefined) throw new Error("no main navigation");
    expect(within(nav).getByRole("link", { name: "Applications" })).toHaveAttribute("href", "/n/web-2/apps");
  });

  it("marks the central where it is selected, in the selector and in what the selector says of it", async () => {
    await consoleAt("/apps");
    const button = await trigger("Server: web-01 central");
    expect(button).toHaveTextContent("web-01");
    expect(button).toHaveTextContent("central");
    expectLabelInName(button);
  });

  it("lists the other contexts in the palette", async () => {
    const { user, history } = await consoleAt("/apps");
    await trigger(/^Server: web-01/);
    await user.keyboard("{Control>}k{/Control}");
    const input = await screen.findByRole("combobox");
    await user.type(input, "view all servers");
    await user.click(await screen.findByRole("option", { name: "View all servers" }));
    // The same section, with every server: the scope changes and the page does not.
    await waitFor(() => {
      expect(history.location.pathname).toBe("/fleet/apps");
    });
  });
});
