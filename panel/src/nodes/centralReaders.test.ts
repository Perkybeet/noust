/**
 * A page about a server never reads what is the central's without saying so (item 232). `session.central.features` and
 * `session.central.deploy_here` describe the machine the central runs on, and `GET /api/auth/session` is never forwarded to a node: a page
 * that read them with a node chosen drew the central's machine under the node's name (a new application on web-2 asked for no domain
 * and sent `ssl: false`; Backups > Schedules listed the NAS's own tasks and said web-2 has no timers).
 *
 * `useFeature` and `useContainerHost` answer for the server the page is about, which is what almost every page wants. What is really
 * about the central (its row in a table of servers, its own settings, whether it can be one of the choices) asks with a name that says
 * it, `useCentralFeature`, `useCentralContainerHost` or `useCentralOffers`, or reads the session by hand. Every file that does is listed
 * here with why, and the test fails on a file that is not (a new page that reads the central's table: say why, or ask the server's) and on
 * a listed file that no longer does (take it off the list, so the list only says what is true).
 */

import ts from "typescript";
import { describe, expect, it } from "vitest";

const RAW = import.meta.glob<string>(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../test/**", "!../dev/**", "!../**/*.gen.ts"], {
  eager: true,
  query: "?raw",
  import: "default",
});

/** Production sources by path relative to src/ (the glob names this directory's own files `./x`). */
const SOURCES: ReadonlyMap<string, string> = new Map(Object.entries(RAW).map(([path, source]) => [path.replace(/^\.\.\//, "").replace(/^\.\//, "nodes/"), source]));

/** The filter itself: where the central's table is read and the two families are defined. */
const FILTER = new Set(["features/central/features.ts", "features/central/offers.ts"]);

/** The hooks that answer for the central whatever is chosen. */
const BY_NAME = new Set(["useCentralFeature", "useCentralContainerHost", "useCentralOffers"]);

/** The functions that read the session's table without a hook. */
const BY_HAND = new Set(["isContainerHost", "featureAnswer"]);

/** The module an import names `offers` from: the pure filter, not the node's own `offers` of `nodes/capability.tsx`. */
const OFFERS_FROM = /(?:^|\/)(?:central\/)?(?:features|offers)$/;

/**
 * Every file that reads the central's own answer, and why. Each is about the central itself or about the servers as a set, where the
 * central is one of them; none is a page that is about the server on screen.
 */
const READERS: Readonly<Record<string, string>> = {
  "app/FeatureGate.tsx": "judges the central's own table, and only when no node is chosen; with one, a section that is about the central's machine says whose it is",
  "app/OwnMachineOnly.tsx": "says whether the central has the section whose address a node kept, so the way on to it is offered only if it does",
  "features/backups/DestinationsPage.tsx": "Backups > Destinations is the central's page (it never carries a node): its own copies, or only what it carries to the servers",
  "features/central/CentralSettings.tsx": "the page about the central: how it was told to deploy on its machine, and whether that page can be asked for",
  "features/central/central.ts": "where the central lands when it manages no server: its own home only if it deploys",
  "features/fleet/FleetLayout.tsx": "All servers: whether the central is one of the servers, and the way to turn its own Docker on",
  "features/fleet/MachineAreaServers.tsx": "the central is one row of an area's table of servers, where its table says it has something of the area",
  "features/new-app/ServerStep.tsx": "whether the central is one of the places the application can go: asked before a server is chosen",
  "features/server/deploy-here/DeployHerePage.tsx": "the page that turns the central's own Docker on: whether the central was told to deploy there",
  "features/server/security/FleetSecurity.tsx": "the central is a row of the table of servers where it can check its own machine",
  "features/settings/AboutSettings.tsx": "Settings > About is the central's: the installation check is of the machine it runs on",
  "features/settings/ownTables/OwnByServer.tsx": "the central's row of the table of servers of a section each server keeps of its own",
  "features/teams/useResources.ts": "teams and projects hold what the central itself holds: the lists they read are the central's",
  "nodes/ScopeSelector.tsx": "whether the central is one more server of the selector, and what its mark says",
  "nodes/servers.ts": "how many servers there are and whether the central is one of the rows of a page of All servers",
  "nodes/useNode.tsx": "the filter of lists (`useScopeOffers`) and the switch decide what the selector offers from the central's table, for the central itself",
};

function parse(path: string): ts.SourceFile {
  return ts.createSourceFile(path, SOURCES.get(path) ?? "", ts.ScriptTarget.Latest, true, path.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
}

/** What a file reads of the central's own answer, by the names it uses and the properties it reads by hand. */
function readsOf(path: string): string[] {
  const reads = new Set<string>();
  const visit = (node: ts.Node): void => {
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier) && node.importClause?.namedBindings !== undefined && ts.isNamedImports(node.importClause.namedBindings)) {
      for (const element of node.importClause.namedBindings.elements) {
        const name = (element.propertyName ?? element.name).text;
        if (BY_NAME.has(name) || BY_HAND.has(name)) reads.add(name);
        if (name === "offers" && OFFERS_FROM.test(node.moduleSpecifier.text)) reads.add("offers");
      }
    }
    // `session?.central?.features` and `.deploy_here`: the central's own words, read without a hook.
    if (ts.isPropertyAccessExpression(node) && (node.name.text === "features" || node.name.text === "deploy_here")) {
      const owner = node.expression;
      if (ts.isPropertyAccessExpression(owner) && owner.name.text === "central") reads.add(`central.${node.name.text}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(parse(path));
  return [...reads].sort();
}

/** The files of the console that read the central's own answer, with what they read. */
function readers(): ReadonlyMap<string, string[]> {
  const found = new Map<string, string[]>();
  for (const path of SOURCES.keys()) {
    if (FILTER.has(path)) continue;
    const reads = readsOf(path);
    if (reads.length > 0) found.set(path, reads);
  }
  return found;
}

/** The files that declare a function of this name, whatever the form. */
function declaring(name: string): string[] {
  const declaration = new RegExp(`(?:function\\s+${name}\\b|(?:const|let)\\s+${name}\\s*[=:])`);
  return [...SOURCES].filter(([, source]) => declaration.test(source)).map(([path]) => path);
}

describe("what a page reads of the central", () => {
  it("has the sources it reads", () => {
    expect(SOURCES.size).toBeGreaterThan(500);
    expect(SOURCES.has("features/central/features.ts")).toBe(true);
    expect(SOURCES.has("nodes/centralReaders.test.ts")).toBe(false);
  });

  it("finds a read in the files it is meant to find it in, so an empty list would be noticed", () => {
    expect(readsOf("features/new-app/ServerStep.tsx")).toEqual(["useCentralFeature"]);
    expect(readsOf("features/server/deploy-here/DeployHerePage.tsx")).toContain("isContainerHost");
    expect(readsOf("features/central/central.ts")).toContain("offers");
    // A page of a server asks the server on screen, and the node's own `offers` (what its OpenAPI declares) is not the central's.
    expect(readsOf("features/new-app/NewAppWizard.tsx")).toEqual([]);
    expect(readsOf("nodes/capability.tsx")).toEqual([]);
  });

  it("is in the list for every file that reads the central's own answer, and only for them", () => {
    const found = readers();
    const unsaid = [...found].filter(([path]) => !(path in READERS)).map(([path, reads]) => `${path} reads ${reads.join(", ")}`);
    const stale = Object.keys(READERS).filter((path) => !found.has(path));
    expect(unsaid, "a page that reads the central's answer: ask the server on screen (`useFeature`, `useContainerHost`), or say here why it is the central's").toEqual([]);
    expect(stale, "listed, and no longer reading it: take it off the list").toEqual([]);
  });

  it("says why for each, and every file it names exists", () => {
    for (const [path, reason] of Object.entries(READERS)) {
      expect(SOURCES.has(path), `${path} is not a file of the console`).toBe(true);
      expect(reason.length, `${path} has no reason`).toBeGreaterThan(20);
    }
  });

  it("asks the server on screen in the pages that are about one: a new application, a schedule, an application's page", () => {
    // The pages of a server read `useFeature` and `useContainerHost`; none of them is in the list of the central's readers.
    for (const path of [
      "features/new-app/NewAppWizard.tsx",
      "features/new-app/AdoptStack.tsx",
      "features/backups/SchedulesPage.tsx",
      "features/app/AppLayout.tsx",
      "features/app/AppOverview.tsx",
      "features/app/useAppAnswer.ts",
      "features/app/AppActions.tsx",
      "features/app/AppBanner.tsx",
    ]) {
      expect(path in READERS, `${path} is about a server and asks the central`).toBe(false);
      expect(readsOf(path), path).toEqual([]);
    }
  });

  it("has one declaration of each hook, and no hook under the name the central's table had before it was told apart", () => {
    expect(declaring("useFeature")).toEqual(["features/central/features.ts"]);
    expect(declaring("useContainerHost")).toEqual(["features/central/features.ts"]);
    expect(declaring("useCentralFeature")).toEqual(["features/central/features.ts"]);
    expect(declaring("useCentralContainerHost")).toEqual(["features/central/features.ts"]);
    expect(declaring("useCentralOffers")).toEqual(["features/central/features.ts"]);
    // `useOffers` answered for the central under a name that said nothing of it, and `useFeatureReason` read it for nobody.
    expect(declaring("useOffers")).toEqual([]);
    expect(declaring("useFeatureReason")).toEqual([]);
    // What the hooks of the server on screen ask is the page's node, from the context that has no dependency on them.
    expect(SOURCES.get("features/central/features.ts")).toContain('from "../../nodes/nodeContext"');
  });
});
