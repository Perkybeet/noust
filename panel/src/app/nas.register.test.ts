/**
 * What the console offers on a machine that only has Docker (items 187 and 188): the one filter (`offers`) read with the table that machine
 * publishes, for the bar, the columns and the palette. A destination that needs systemd or a web server is not there, one that needs only
 * Docker is, and a hub that was not told to deploy has what it always had plus the way in to Deploy on this machine.
 */

import { describe, expect, it } from "vitest";

import { offers } from "../features/central/features";
import { hubSession, nasSession, serverSession } from "../test/nas";
import { hasSections } from "./columns";
import { areaLanding, areaListed, areaOffered, dest, paletteEntries, shortcuts, sidebarFor, tabsById } from "./nav";
import type { NavContext } from "./nav";

const context = (session: Parameters<typeof offers>[0]): NavContext => ({ features: (key) => offers(session, key), can: () => true });

const names = (list: readonly { id: string }[]): string[] => list.map((entry) => entry.id);
const paths = (list: readonly { to: string }[]): string[] => list.map((tab) => tab.to);
const bar = (session: Parameters<typeof offers>[0]): string[] => sidebarFor(context(session)).flatMap((group) => names(group));

describe("the bar of a hub that deploys containers on its machine's Docker", () => {
  const items = bar(nasSession());

  it("has the areas of every machine, because the bar is the map of the console and a person goes to the option they are used to", () => {
    for (const id of ["apps", "logs", "catalog", "network", "backups", "server", "alerts", "activity", "databases"]) expect(items, `the bar lacks ${id}`).toContain(id);
    // What the machine cannot do keeps its place too: Scheduled tasks and Security open a page that says why (`FeatureUnavailable`).
    for (const id of ["cron", "security", "domains"]) expect(items, `the bar lacks ${id}`).toContain(id);
  });

  it("opens the areas it cannot do at their own page, which says why and gives the ways on, and not at a page of another area", () => {
    for (const id of ["cron", "security"]) {
      const area = dest(id);
      expect(areaOffered(area, context(nasSession())), `${id} is offered by the machine`).toBe(false);
      expect(areaListed(area, context(nasSession())), `${id} is not listed`).toBe(true);
      expect(areaLanding(area, context(nasSession())).to, `${id} opens elsewhere`).toBe(area.to);
    }
  });

  it("opens Logs at the logs of the applications, since the machine has no journal to open it at", () => {
    const landing = areaLanding(dest("logs"), context(nasSession()));
    expect(landing.search).not.toEqual({ source: "system" });
  });
});

describe("the bar is the same on every machine", () => {
  const same = bar(serverSession());

  it("lists the same areas, in the same order, on a server, on a hub that deploys and on a hub that does not", () => {
    expect(bar(nasSession())).toEqual(same);
    expect(bar(hubSession())).toEqual(same);
  });

  it("has a key for every area and finds every area in the palette, whatever the machine can do", () => {
    for (const session of [nasSession(), hubSession(), serverSession()]) {
      const ctx = context(session);
      const keys = shortcuts("server", ctx).map((entry) => entry.id);
      const found = paletteEntries({ ...ctx, t: (key) => key, scope: "server" }).map((entry) => entry.id);
      for (const id of same) {
        expect(keys, `no key opens ${id}`).toContain(id);
        expect(found, `the palette does not find ${id}`).toContain(id);
      }
    }
  });

  it("opens an area from the palette where the bar does: at the first section the machine can do, or at the page that says it can do none", () => {
    const open = (session: ReturnType<typeof nasSession>, id: string): string | undefined => {
      const ctx = context(session);
      return paletteEntries({ ...ctx, t: (key) => key, scope: "server" }).find((entry) => entry.id === id)?.to;
    };
    // Domains has no sites or certificates on a machine with no web server, and has its DNS providers: it is not the page that says "not available".
    expect(open(nasSession(), "domains")).toBe(areaLanding(dest("domains"), context(nasSession())).to);
    expect(open(nasSession(), "domains")).not.toBe(dest("domains").to);
    // And what a machine can do nothing of opens at the area's own page, where the explanation is.
    expect(open(hubSession(), "cron")).toBe(dest("cron").to);
    // All servers opens every area at its page under /fleet, as it did.
    const fleet = paletteEntries({ ...context(nasSession()), t: (key) => key, scope: "fleet" }).find((entry) => entry.id === "domains");
    expect(fleet?.to).toBe("/fleet/domains");
  });

  it("still leaves out what would lead nowhere: the sections of something the machine cannot do, which the column and the tabs never list", () => {
    const hub = context(hubSession());
    // An area the machine cannot do has no column to draw: a head over an empty list would be a promise, and its page says why.
    for (const kind of ["cron", "security", "domains"] as const) expect(hasSections(kind, hub, "server"), `${kind} has a column`).toBe(false);
    // And what a role may not see stays out of the bar whatever the machine is: a permission is not a machine's inability.
    const none = sidebarFor({ ...context(nasSession()), can: () => false }).flat().map((entry) => entry.id);
    expect(none).not.toContain("security");
    expect(none).not.toContain("network");
  });
});

describe("the Server column of that machine", () => {
  const column = paths(tabsById("server", context(nasSession())));

  it("says what Docker is for here, and offers the machine's own sections that work", () => {
    expect(column).toContain("/server/deploy-here");
    // The Docker zone, which the table gives a machine that has Docker whether or not it deploys on it.
    for (const to of ["/server/docker", "/server/docker/containers", "/server/docker/engine"]) expect(column, `${to} is not there`).toContain(to);
    for (const to of ["/server/folders", "/server/monitor"]) expect(column, `${to} is not there`).toContain(to);
  });

  it("does not offer a service, the web server, the software, a console of its own or a terminal", () => {
    for (const to of ["/server/services", "/server/webserver", "/server/software", "/server/console", "/server/terminal"]) expect(column, `${to} is there`).not.toContain(to);
  });

  it("does not offer the processes, the updates or the files of the machine: Noust sees its container there, and the table says so", () => {
    for (const to of ["/server/processes", "/server/updates", "/server/files"]) expect(column, `${to} is there`).not.toContain(to);
  });
});

describe("the databases of that machine", () => {
  it("are offered as an area, with their engines and each database, though the machine has no database engine of its own", () => {
    expect(paths(tabsById("databases", context(nasSession())))).toContain("/databases/engines");
    expect(bar(nasSession())).toContain("databases");
    expect(dest("database").feature).toEqual(["databases", "database_instances"]);
  });

  it("are not offered where neither the system's engines nor the ones in containers work, and the bar keeps the area for its page to say so", () => {
    expect(areaOffered(dest("databases"), context(hubSession()))).toBe(false);
    expect(bar(hubSession())).toContain("databases");
  });
});

describe("the sections of an application there", () => {
  const sections = paths(tabsById("app", context(nasSession())));

  it("leave out the domains, the databases of the machine, the protection of a site and the diagnosis, which need what it does not have", () => {
    for (const section of ["domains", "database", "access"]) expect(sections, `${section} is there`).not.toContain(`/apps/$domain/${section}`);
  });

  it("keep what only Docker is needed for: its deployments, its logs, its variables and where it is deployed", () => {
    for (const section of ["deployments", "logs", "environment", "delete"]) expect(sections, `${section} is not there`).toContain(`/apps/$domain/${section}`);
  });
});

describe("a hub that was not told to deploy", () => {
  it("has every area in its bar, and each of those it cannot do opens a page of its own that says why", () => {
    const items = bar(hubSession());
    for (const id of ["apps", "databases", "domains", "cron"]) {
      expect(items, `the bar lacks ${id}`).toContain(id);
      expect(areaOffered(dest(id), context(hubSession())), `${id} is offered`).toBe(false);
      expect(areaLanding(dest(id), context(hubSession())).to, `${id} opens elsewhere`).toBe(dest(id).to);
    }
  });

  it("does not offer the Docker zone, though Docker's socket may be mounted: the server says it leaves its machine's Docker alone until it is told to", () => {
    const hub = context(hubSession());
    expect(offers(hubSession(), "docker_zone")).toBe(false);
    expect(paths(tabsById("server", hub)).filter((to) => to.startsWith("/server/docker"))).toEqual([]);
    const found = paletteEntries({ ...hub, t: (key) => key, scope: "server" }).map((entry) => entry.id);
    expect(found.filter((id) => id.startsWith("server.docker"))).toEqual([]);
    // And the one that is told to has it all: the same filter, the other table.
    expect(paths(tabsById("server", context(nasSession()))).filter((to) => to.startsWith("/server/docker")).length).toBeGreaterThan(0);
  });

  it("offers the way in to Deploy on this machine, in its Server column and in the palette", () => {
    const hub = context(hubSession());
    expect(paths(tabsById("server", hub))).toContain("/server/deploy-here");
    const found = paletteEntries({ ...hub, t: (key) => key, scope: "server" }).map((entry) => entry.id);
    expect(found).toContain("server.deploy-here");
  });
});

describe("a server", () => {
  it("is not offered the page that turns on the machine's Docker: its table says it is a hub's, and it deploys without being asked", () => {
    const server = context(serverSession());
    expect(paths(tabsById("server", server))).not.toContain("/server/deploy-here");
  });

  it("is offered the processes, the updates and the files of its machine, which the table says it has", () => {
    const column = paths(tabsById("server", context(serverSession())));
    for (const to of ["/server/processes", "/server/updates", "/server/files"]) expect(column, `${to} is not there`).toContain(to);
  });
});
