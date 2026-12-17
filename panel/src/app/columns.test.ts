import { describe, expect, it } from "vitest";

import { scopedOffers } from "../features/central/features";
import type { FeatureNeed } from "../features/central/features";
import { VIEWS } from "../features/nav/views";
import { INTENT_ORDER, RESOURCE_PARENT, accountColumn, appColumn, areaColumn, columnKindOf, currentItem, depthOf, resourceColumn } from "./columns";
import type { ColumnGroup, ColumnKind } from "./columns";
import { DESTS, settingsGroups } from "./nav";
import type { NavContext } from "./nav";
import { isCentralOnlyPath } from "./nodeRoute";

const everything = { staged: true } as const;

/** A route's path with every parameter filled in: an address a person could open. */
const address = (pattern: string): string => pattern.replace(/\$\w+/g, "sample");

/** The areas whose column is a body of its own (Home's, Databases' engines and Settings' filter), not the register's list. */
const OWN_BODY: ReadonlySet<string> = new Set(["overview", "databases", "settings"]);

const AREAS = DESTS.filter((entry) => entry.kind === "area");

describe("which column a path has", () => {
  it("is its area's, so every address of the console has one", () => {
    expect(columnKindOf("/")).toBe("overview");
    expect(columnKindOf("/apps")).toBe("apps");
    expect(columnKindOf("/apps/new")).toBe("apps");
    expect(columnKindOf("/projects")).toBe("apps");
    expect(columnKindOf("/projects/teams")).toBe("apps");
    expect(columnKindOf("/projects/acme/web")).toBe("apps");
    expect(columnKindOf("/catalog/installed")).toBe("catalog");
    expect(columnKindOf("/catalog/nextcloud")).toBe("catalog");
    expect(columnKindOf("/cron")).toBe("cron");
    expect(columnKindOf("/domains/sites/example.com")).toBe("domains");
    expect(columnKindOf("/domains/dns/zones/example.com")).toBe("domains");
    expect(columnKindOf("/logs")).toBe("logs");
    expect(columnKindOf("/alerts/probes")).toBe("alerts");
    expect(columnKindOf("/activity")).toBe("activity");
    expect(columnKindOf("/backups/volumes")).toBe("backups");
    expect(columnKindOf("/server")).toBe("server");
    expect(columnKindOf("/server/files")).toBe("server");
    expect(columnKindOf("/databases")).toBe("databases");
    expect(columnKindOf("/databases/engines")).toBe("databases");
    expect(columnKindOf("/databases/engines/postgresql/settings")).toBe("databases");
    expect(columnKindOf("/settings/tokens")).toBe("settings");
    expect(columnKindOf("/integrations/github/callback")).toBe("settings");
    expect(columnKindOf("/account/security")).toBe("account");
  });

  it("is the area's on the fleet's pages, which are the faces of areas", () => {
    expect(columnKindOf("/fleet")).toBe("overview");
    expect(columnKindOf("/fleet/apps")).toBe("apps");
    expect(columnKindOf("/fleet/placements")).toBe("apps");
    expect(columnKindOf("/fleet/certificates")).toBe("domains");
    expect(columnKindOf("/fleet/backups")).toBe("backups");
    expect(columnKindOf("/fleet/central-backups")).toBe("backups");
    expect(columnKindOf("/fleet/servers")).toBe("server");
    expect(columnKindOf("/fleet/updates")).toBe("server");
    expect(columnKindOf("/fleet/activity")).toBe("activity");
    expect(columnKindOf("/fleet/alerts")).toBe("alerts");
    expect(columnKindOf("/fleet/jobs/42")).toBe("activity");
  });

  it("is the resource's where one is entered: an application, a database, a service, a team", () => {
    expect(columnKindOf("/apps/shop.example.net")).toBe("app");
    expect(columnKindOf("/apps/shop.example.net/code")).toBe("app");
    expect(columnKindOf("/apps/shop.example.net/deployments/12")).toBe("app");
    expect(columnKindOf("/databases/postgresql/shop")).toBe("database");
    expect(columnKindOf("/databases/postgresql@pg16/shop/data")).toBe("database");
    expect(columnKindOf("/server/services/noust-web")).toBe("service");
    expect(columnKindOf("/server/services/noust-web/logs")).toBe("service");
    expect(columnKindOf("/server/services/noust-web/unit")).toBe("service");
    expect(columnKindOf("/teams/acme")).toBe("team");
    expect(columnKindOf("/teams/acme/members")).toBe("team");
  });

  it("does not take the wizard that makes an application for an application, nor a database server for a database", () => {
    expect(columnKindOf("/apps/new")).toBe("apps");
    expect(columnKindOf("/apps/newsletter.example.com")).toBe("app");
    expect(columnKindOf("/databases/engines")).toBe("databases");
    expect(columnKindOf("/databases/engines/redis/settings")).toBe("databases");
  });

  it("is none for an address under no area", () => {
    expect(columnKindOf("/nothing-here")).toBeNull();
  });

  it("has a column for every area of the register (NV-22)", () => {
    expect(AREAS.length).toBeGreaterThanOrEqual(11);
    for (const area of AREAS) expect(columnKindOf(area.to), area.id).toBe(area.id);
    for (const area of AREAS) expect(columnKindOf(area.fleetTo ?? area.to), `${area.id} at its fleet face`).toBe(area.id);
  });

  it("slides one level deeper to a resource, from the area it is entered from", () => {
    expect(depthOf("apps")).toBe(0);
    expect(depthOf("app")).toBe(1);
    for (const [resource, area] of Object.entries(RESOURCE_PARENT)) {
      expect(depthOf(resource as ColumnKind), resource).toBe(1);
      expect(depthOf(area), area).toBe(0);
      expect(AREAS.some((entry) => entry.id === area), `${resource} is entered from ${area}, which is no area`).toBe(true);
    }
  });
});

/** Every column the register can draw, with its entries: what the rule of NV-24 walks. */
function columns(): { name: string; kind: ColumnKind; groups: ColumnGroup[] }[] {
  const lists: { name: string; kind: ColumnKind; groups: ColumnGroup[] }[] = [
    { name: "app", kind: "app", groups: appColumn(everything, false) },
    { name: "database", kind: "database", groups: resourceColumn("database", everything) },
    { name: "service", kind: "service", groups: resourceColumn("service", everything) },
    { name: "team", kind: "team", groups: resourceColumn("team", everything) },
    { name: "account", kind: "account", groups: accountColumn(everything) },
  ];
  for (const area of AREAS) {
    if (OWN_BODY.has(area.id)) continue;
    lists.push({ name: area.id, kind: area.id as ColumnKind, groups: areaColumn(area.id as ColumnKind, everything, "server") });
    if (DESTS.some((entry) => entry.scope === "fleet" && entry.faceOf === area.id)) lists.push({ name: `${area.id} on the fleet`, kind: area.id as ColumnKind, groups: areaColumn(area.id as ColumnKind, everything, "fleet") });
  }
  return lists;
}

describe("every area and every resource has sections to list", () => {
  it("lists at least one entry, in a column of the register or of the area's views", () => {
    for (const { name, groups } of columns()) expect(groups.flatMap((group) => group.items).length, name).toBeGreaterThan(0);
  });

  it("gives every entry an icon, a name and a path that is a route", () => {
    for (const { name, groups } of columns())
      for (const item of groups.flatMap((group) => group.items)) {
        expect(item.icon, `${name}: ${item.id}`).toBeDefined();
        expect(item.label, `${name}: ${item.id}`).not.toBe("");
        expect(item.to.startsWith("/"), `${name}: ${item.id}`).toBe(true);
      }
  });

  it("keeps a column to about sixteen entries, and an application's to seventeen at the most (NV-3)", () => {
    for (const { name, kind, groups } of columns()) {
      const count = groups.flatMap((group) => group.items).length;
      // The Server column holds Docker's seven pages as flat entries of a group of their own (item 189, the zone's own decision: it is
      // the machine's, and each page is one a person goes to every day or every week), which takes it from fourteen to twenty-one, and
      // the page that says whether Noust deploys on that Docker (item 188) is the twenty-second: it is drawn only where a hub is, or
      // where a central was told to (`deploy_here`), and the entries that are never there together are not read as one column.
      expect(count, name).toBeLessThanOrEqual(kind === "app" ? 17 : kind === "server" ? 22 : 16);
    }
  });
});

describe("no entry of a column leaves its column (NV-24)", () => {
  it("resolves every entry, with its parameters filled in, to a route under the column it is listed in", () => {
    const strays: string[] = [];
    for (const { name, kind, groups } of columns())
      for (const item of groups.flatMap((group) => group.items)) {
        const found = columnKindOf(address(item.to));
        if (found !== kind) strays.push(`${name}: ${item.id} (${item.to}) is under the column of ${String(found)}`);
      }
    expect(strays).toEqual([]);
  });

  it("holds for the sections of Settings, whichever group they are in", () => {
    for (const group of settingsGroups(everything))
      for (const entry of group.sections) expect(columnKindOf(address(entry.to)), entry.id).toBe("settings");
  });

  it("holds for the fixed views of an area that is one page: they are its own address with a search", () => {
    for (const [area, views] of Object.entries(VIEWS)) {
      const entry = DESTS.find((candidate) => candidate.id === area);
      expect(entry?.kind, area).toBe("area");
      expect(views.length, area).toBeGreaterThan(1);
      // The first is the page as it opens, the others are presets of its own filters.
      expect(views[0]?.search, area).toBeUndefined();
      for (const view of views.slice(1)) expect(Object.keys(view.search ?? {}).length, `${area}: ${view.id}`).toBeGreaterThan(0);
    }
  });
});

describe("an application's sections, grouped by what they are for", () => {
  it("are use it, configure it, fix it, move it and what is dangerous, in that order, from the register", () => {
    const groups = appColumn(everything, false);
    expect(groups.map((group) => group.id)).toEqual(INTENT_ORDER.slice());
    const byGroup = Object.fromEntries(groups.map((group) => [group.id, group.items.map((item) => item.id)]));
    expect(byGroup).toEqual({
      use: ["app", "app.deployments", "app.logs", "app.metrics"],
      configure: ["app.environment", "app.domains", "app.database", "app.code", "app.triggers", "app.resources", "app.access"],
      fix: ["app.diagnose", "app.terminal", "app.files"],
      move: ["app.export", "app.servers"],
      danger: ["app.delete"],
    });
    expect(groups.every((group) => group.heading !== undefined)).toBe(true);
    expect(groups.find((group) => group.id === "danger")?.danger).toBe(true);
  });

  it("does not call taking an application to another server dangerous (3.4): it is the group of moving it", () => {
    const danger = appColumn(everything, false).find((group) => group.id === "danger");
    expect(danger?.items.map((item) => item.id)).toEqual(["app.delete"]);
  });

  it("leaves what a role cannot use out, rather than disabling it", () => {
    const ids = appColumn({ can: (permission) => permission !== "apps.terminal" }, false).flatMap((group) => group.items.map((item) => item.id));
    expect(ids).not.toContain("app.terminal");
    expect(ids).not.toContain("app.files");
    expect(ids).toContain("app.diagnose");
  });

  it("shows an adopted site what it has: its state, its logs, its use of the machine, what to fix and Delete", () => {
    const ids = appColumn(everything, true).flatMap((group) => group.items.map((item) => item.id));
    expect(ids).toEqual(["app", "app.logs", "app.metrics", "app.diagnose", "app.terminal", "app.files", "app.delete"]);
  });

  it("gives every section an icon and the Overview an exact path", () => {
    const items = appColumn(everything, false).flatMap((group) => group.items);
    for (const item of items) expect(item.icon, item.id).toBeDefined();
    expect(items.find((item) => item.id === "app")?.exact).toBe(true);
    expect(items.find((item) => item.id === "app.logs")?.exact).toBe(false);
  });
});

describe("the column of an area", () => {
  it("lists the area's own page first, named for what it is there, then its sections", () => {
    const [head] = areaColumn("alerts", everything);
    expect(head?.items.map((item) => item.to)).toEqual(["/alerts", "/alerts/checks", "/alerts/probes", "/alerts/status", "/alerts/metrics"]);
    expect(head?.items[0]?.exact).toBe(true);
    const [backups] = areaColumn("backups", everything);
    expect(backups?.items.map((item) => item.to)).toEqual(["/backups", "/backups/schedules", "/backups/volumes", "/backups/noust", "/backups/destinations"]);
    const [catalog] = areaColumn("catalog", everything);
    expect(catalog?.items.map((item) => item.to)).toEqual(["/catalog", "/catalog/installed"]);
  });

  it("lists the fixed views of an area that is one page, in the place of its own page", () => {
    const [logs] = areaColumn("logs", everything);
    expect(logs?.items.map((item) => [item.to, item.search])).toEqual([
      ["/logs", undefined],
      ["/logs", { source: "system" }],
    ]);
    const [activity] = areaColumn("activity", everything);
    // The views, then the tasks the server runs (a page of its own, no view of this one).
    expect(activity?.items.map((item) => item.search)).toEqual([undefined, { kind: "deployments" }, { kind: "access" }, undefined]);
    expect(activity?.items.at(-1)?.to).toBe("/activity/tasks");
  });

  it("lists no view of an area whose own page the server cannot do: each would open the page that says so", () => {
    // A hub deploys nothing: the bar keeps Applications and its page says why, and the presets of that page are not sections to go to.
    const hub: NavContext = { ...everything, features: (need) => need !== "applications" };
    // Its sections need applications as well: the area has no column at all (`hasSections`), and does not draw a head over an empty list.
    expect(areaColumn("apps", { ...hub, when: { organised: true } })).toEqual([]);
    // Logs, whose first view needs applications and whose second the journal, keeps the one the machine has.
    const noApps: NavContext = { ...everything, features: (need) => need !== "applications" };
    expect(areaColumn("logs", noApps).flatMap((group) => group.items.map((item) => item.search))).toEqual([{ source: "system" }]);
    const nothing: NavContext = { ...everything, features: (need) => need !== "applications" && need !== "system_logs" };
    expect(areaColumn("logs", nothing)).toEqual([]);
  });

  it("leaves out what a role cannot see, and Projects where nobody organised theirs", () => {
    const paths = (organised: boolean) => areaColumn("apps", { staged: true, when: { organised } }).flatMap((group) => group.items.map((item) => item.to));
    // The four readings of the list (all, by project, by state, deployments of all) are one page; Projects and Teams are the group beside them.
    expect(paths(true)).toEqual(["/apps", "/apps", "/apps", "/apps", "/projects", "/projects/teams"]);
    expect(paths(false)).toEqual(["/apps", "/apps", "/apps", "/apps"]);
  });

  it("lists the pages of Docker where the server can do it and with All servers, each with the page of the fleet it has, and not where it cannot", () => {
    // `own` is whether the central itself is the server chosen: the filter the console draws the lists with (`useScopeOffers`) leaves out what is about
    // the central's own machine for a node and for All servers (item 213).
    const docker = (scope: "server" | "fleet", features: (need: FeatureNeed | undefined) => boolean, own = scope === "server") =>
      areaColumn("server", { ...everything, features: scopedOffers(own, features) }, scope)
        .filter((group) => group.id === "docker")
        .flatMap((group) => group.items.map((item) => item.to));
    const zone = ["/server/docker", "/server/docker/stacks", "/server/docker/containers", "/server/docker/images", "/server/docker/volumes", "/server/docker/networks", "/server/docker/engine"];
    // Last of the group, and not a page of Docker's: it says whether Noust deploys on this Docker, and is its own function (item 188).
    expect(docker("server", () => true)).toEqual([...zone, "/server/deploy-here"]);
    // With All servers the same seven are the fleet's own pages: one list of every server's, with the server as a column. The eighth is the exception that
    // scope.register.test.ts names: it is about the machine the central runs on and no other, so it is not a section of All servers, and not a node's either.
    expect(docker("fleet", () => true)).toEqual(["/fleet/docker", "/fleet/docker/stacks", "/fleet/docker/containers", "/fleet/docker/images", "/fleet/docker/volumes", "/fleet/docker/networks", "/fleet/docker/engine"]);
    // A node is a server of its own: the same seven, its own, and not the central's page.
    expect(docker("server", () => true, false)).toEqual(zone);
    // A server whose table says it cannot do it offers none of them, in any list: what cannot be done is not given as an option.
    expect(docker("server", (key) => key !== "docker_zone")).toEqual(["/server/deploy-here"]);
    expect(docker("server", (key) => key !== "docker_zone" && key !== "deploy_here")).toEqual([]);
  });

  it("draws the same sections of an area from All servers as from a server, each at its address under /fleet", () => {
    // The views of an area are one page with another search: each address is listed once here.
    const paths = (kind: ColumnKind) => [...new Set(areaColumn(kind, everything, "fleet").flatMap((group) => group.items.map((item) => item.to)))];
    expect(paths("apps")).toEqual(["/fleet/apps", "/fleet/projects", "/fleet/projects/teams", "/fleet/placements"]);
    expect(paths("domains")).toEqual(["/fleet/domains", "/fleet/domains/sites", "/fleet/certificates", "/fleet/domains/dns", "/fleet/domains/dns/noust"]);
    expect(paths("server")).toEqual(
      expect.arrayContaining(["/fleet/servers", "/fleet/server/machine", "/fleet/updates", "/fleet/server/services", "/fleet/software", "/fleet/server/files", "/fleet/server/terminal"]),
    );
    // The same five sections as with a server, and the copies the central holds of its servers, which only All servers has (the owner's third case).
    // Destinations is the central's own page (what it carries to every server): it is in the column, and the scope is kept through it.
    expect(paths("backups")).toEqual(["/fleet/backups", "/fleet/backups/schedules", "/fleet/backups/volumes", "/fleet/backups/noust", "/backups/destinations", "/fleet/central-backups"]);
    // Nothing of an area's column leaves All servers, but for the central's own pages, which belong to no server and leave the selector where it was.
    for (const kind of ["apps", "catalog", "databases", "cron", "domains", "network", "logs", "alerts", "activity", "backups", "security", "server"] as const) {
      for (const path of paths(kind)) expect(path.startsWith("/fleet") || isCentralOnlyPath(path), `${kind} lists ${path}`).toBe(true);
    }
  });
});

describe("a resource's sections", () => {
  it("are the resource's page and its tabs, in the register's order", () => {
    expect(resourceColumn("service", everything)[0]?.items.map((item) => item.to)).toEqual(["/server/services/$name", "/server/services/$name/logs"]);
    expect(resourceColumn("team", everything)[0]?.items.map((item) => item.to)).toEqual([
      "/teams/$team",
      "/teams/$team/members",
      "/teams/$team/variables",
      "/teams/$team/notifications",
      "/teams/$team/settings",
    ]);
  });

  it("depend on what a database's engine can do, never on its name, and come in three groups: what is seen, what is set up, and what is dangerous", () => {
    const groups = (capabilities: readonly string[]) => resourceColumn("database", { capabilities }).map((group) => [group.heading, group.items.map((item) => item.to.replace("/databases/$engine/$name", "") || "/")] as const);
    expect(groups(["tables", "sql", "dump", "users", "profiles", "metrics"])).toEqual([
      ["nav.dbIntents.use", ["/", "/data", "/query", "/metrics"]],
      ["nav.dbIntents.configure", ["/access", "/connect", "/backups", "/settings"]],
      ["nav.intents.danger", ["/delete"]],
    ]);
    // A key-value store has its keys where a SQL database has its tables, and no query.
    expect(groups(["keys", "dump", "metrics", "users", "profiles"])).toEqual([
      ["nav.dbIntents.use", ["/", "/data", "/metrics"]],
      ["nav.dbIntents.configure", ["/access", "/connect", "/backups", "/settings"]],
      ["nav.intents.danger", ["/delete"]],
    ]);
    // An engine that has neither (MongoDB browses nothing here): the group is its overview alone, and Delete is still last.
    expect(groups(["documents", "dump", "users", "profiles"])[0]).toEqual(["nav.dbIntents.use", ["/"]]);
  });

  it("mark only Delete as dangerous", () => {
    const danger = resourceColumn("database", everything).filter((group) => group.danger === true);
    expect(danger.map((group) => group.items.map((item) => item.to))).toEqual([["/databases/$engine/$name/delete"]]);
  });

  it("are the account's two: its profile and the security of its sign-in", () => {
    expect(accountColumn(everything)[0]?.items.map((item) => item.to)).toEqual(["/account", "/account/security"]);
  });
});

describe("the item a page is in", () => {
  const items = [
    { to: "/apps/$domain", exact: true },
    { to: "/apps/$domain/deployments" },
    { to: "/apps/$domain/code" },
    { to: "/apps/$domain/export" },
  ];

  it("is the one whose path is the longest start of the route, so only one is current", () => {
    expect(currentItem(items, "/apps/$domain/export")?.to).toBe("/apps/$domain/export");
    expect(currentItem(items, "/apps/$domain/code")?.to).toBe("/apps/$domain/code");
    expect(currentItem(items, "/apps/$domain/deployments/$id")?.to).toBe("/apps/$domain/deployments");
  });

  it("keeps an exact item from staying lit beneath its own path, and reads an index route's trailing slash", () => {
    expect(currentItem(items, "/apps/$domain/")?.to).toBe("/apps/$domain");
    expect(currentItem(items, "/apps/$domain/logs")).toBeUndefined();
  });

  it("is none for a route the list does not hold", () => {
    expect(currentItem(items, "/databases")).toBeUndefined();
    expect(currentItem<{ to: string }>([], "/apps/$domain")).toBeUndefined();
  });

  it("tells the views of one page apart by the search they set, the plain one being the page as it opens", () => {
    const views = [{ to: "/logs", exact: true }, { to: "/logs", exact: true, search: { source: "system" } }];
    expect(currentItem(views, "/logs", {})?.search).toBeUndefined();
    expect(currentItem(views, "/logs", { q: "timeout" })?.search).toBeUndefined();
    expect(currentItem(views, "/logs", { source: "system" })?.search).toEqual({ source: "system" });
    expect(currentItem(views, "/logs", { source: "system", unit: "nginx.service" })?.search).toEqual({ source: "system" });
  });
});
