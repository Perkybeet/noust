/**
 * The register's vocabulary and the little that a page needs to draw a strip of tabs: what an
 * entry is, how a group of entries is written, and how a group becomes tabs. No text and no
 * screen is here, so a page that draws its tabs imports this and the group it draws
 * (features/nav/backups.ts) and not the whole register (app/nav.ts), which the palette, the
 * sidebar and the tests read. docs/DESIGN.md, NV-1.
 */

import type { FeatureNeed } from "../features/central/features";
import type { PlainKey } from "../i18n";
import type { FileRouteTypes } from "../routeTree.gen";
import { INTERIM_ROWS } from "./redirects";

/** Every path of the console, as the router knows it. */
export type ConsolePath = FileRouteTypes["to"];

/**
 * Whose face a screen is. "This central" uses the fleet's. The bar is the same twelve areas on
 * both (an area is `both`); a `fleet` screen is the fleet's own face of an area (`faceOf`).
 */
export type Scope = "server" | "fleet";

/** Where a screen is drawn: the main bar, a tab strip, a list on the side, or only reached from somewhere. */
export type Kind = "area" | "tab" | "section" | "hidden";

/** Whose a setting is, the first question of NV-7. */
export type Owner = "account" | "resource" | "group" | "server" | "instance" | "fleet";

/**
 * What a section of a resource is for, which is how the second column groups it (usar, configurar,
 * arreglar, peligro): the entries of a resource say it, the column and the strip of one bar read it.
 */
export type Intent = "use" | "configure" | "fix" | "move" | "danger";

/** A condition under which a destination exists at all; one that does not apply is absent, not disabled (NV-12). */
export type When = "organised" | "fleet" | "compose" | "unit" | "built";

export interface Dest {
  /** "apps", "app.deployments", "settings.alerts": dots say what is under what. */
  id: string;
  /** The router's path, parameters included. */
  to: ConsolePath;
  kind: Kind;
  /** The area, tab or resource this one is under: the breadcrumbs and the tree. */
  parent?: string;
  scope: Scope | "both";
  /** The main bar's group, or the settings group (an id, titled by whoever draws it). */
  group?: string;
  /** An area only: where its fleet face is, when the area has one ("/fleet/apps" for Applications). */
  fleetTo?: ConsolePath;
  /** A fleet screen only: the area it is the fleet's face of, which the bar lights and the breadcrumbs say. */
  faceOf?: string;
  /** What its column calls it from All servers when its page there is not the section of a server ("Servers" for the list of them, "With an update" for Updates). */
  fleetLabel?: PlainKey;
  /** What the section is for, in the second column of its resource. */
  intent?: Intent;
  /**
   * The titled group of an area's second column it is drawn in ("publish", "this machine"); an area whose
   * column has no groups gives none. A hidden screen that has one is in the column all the same.
   */
  column?: string;
  /** Settings only: whose the section is (NV-7). */
  owner?: Owner;
  /** One name, the same in the sidebar, the title, the tab and the palette (NV-5). */
  label: PlainKey;
  /** Its name as the first entry of the strip or the list it opens ("Overview" under an area). */
  rootLabel?: PlainKey;
  /** Its phrase in the palette where the label alone would not say what it is: "Alerts settings". */
  command?: PlainKey;
  /** Other words an operator might type for it, the old names of a renamed screen apart (RENAMED). */
  keywords?: PlainKey;
  /** The two keys that open it, such as ["g", "a"]. */
  shortcut?: readonly string[];
  /** What the shortcut list calls the shortcut. */
  goTo?: PlainKey;
  /** The permission that shows it: whoever lacks it does not see it, in the palette either. */
  permission?: string;
  /**
   * The function of the server's table (`session.central.features`) it needs to do anything: a server that cannot do it
   * does not offer it, in the column, the tabs, the palette and the shortcuts alike (item 187). An area of the main bar is the
   * exception: it stays in the bar, with its key and its palette entry, whatever the machine can do, and its page says why
   * (`areaListed`). The sections of a resource carry their resource's.
   */
  feature?: FeatureNeed;
  when?: When;
  /** Capabilities of the resource (a database's engine): shown when it has any of them. */
  needs?: readonly string[];
  /** Active only on this exact path, not on the paths beneath it. */
  exact?: true;
  /** The central's, whichever server is selected: a node refuses a central on it on purpose, or what it holds is written once on the central (nodeRoute.ts). */
  central?: true;
  /**
   * Settings only: what is each server's own and the central can read but not carry. On the central it is a table of
   * servers; with a server chosen it is that server's own page. Its link never carries a server, so it opens the table.
   */
  table?: true;
  /** Settings only: a line under the name in the list, for a name that does not say what it is for ("With the company account"). */
  hint?: PlainKey;
  /** A screen that is in no list says where it is reached from (NV-13). */
  reachedFrom?: string;
}

/** A group of screens written together: an area or a resource first, then what is under it. */
export type Strip = readonly Dest[];

/** Some of an entry's fields, for the helpers below to fill in the rest. */
export type More = Partial<Omit<Dest, "id" | "kind" | "parent" | "label">>;

/** Where a screen under another is: its parent's path and its name (`/settings` and `alerts` make `/settings/alerts`). */
function under(parent: Dest, name: string): ConsolePath {
  return `${parent.to === "/" ? "" : parent.to}/${name}` as ConsolePath;
}

// The helpers build plain data and touch nothing, so a group nobody imports is dropped from a
// build, and the order of the register is the order app/nav.ts lists the groups in.

/**
 * The name an area carries, in the bar and in the trail of breadcrumbs: the one decision of it, so the two cannot say
 * different things. The Server area is "Server" on a server's own pages and "Servers" from All servers, the only area
 * that has two names; every other is its own label wherever the person is.
 */
export function areaLabelKey(entry: Dest, scope: Scope): PlainKey {
  return entry.id === "server" ? (scope === "fleet" ? "nav.server.label" : "nav.server.labelOne") : entry.label;
}

/** A destination of the sidebar. */
export const area = /* @__NO_SIDE_EFFECTS__ */ (id: string, to: ConsolePath, label: PlainKey, more: More = {}): Dest => ({
  id,
  to,
  kind: "area",
  scope: "server",
  label,
  ...more,
});

/** A tab of an area or a resource: its path is the parent's and its name. */
export const tab = /* @__NO_SIDE_EFFECTS__ */ (parent: Dest, name: string, label: PlainKey, more: More = {}): Dest => ({
  id: `${parent.id}.${name}`,
  to: under(parent, name),
  kind: "tab",
  parent: parent.id,
  scope: "server",
  label,
  // The sections of a resource (an application, a database) need what the resource does; the tabs of an area each say their own.
  ...(parent.kind !== "area" && parent.feature !== undefined ? { feature: parent.feature } : {}),
  ...more,
});

/** A section of a list on the side (Settings, an application's settings, the account). */
export const section = /* @__NO_SIDE_EFFECTS__ */ (parent: Dest, name: string, label: PlainKey, more: More = {}): Dest => ({
  id: `${parent.id}.${name}`,
  to: under(parent, name),
  kind: "section",
  parent: parent.id,
  scope: "both",
  label,
  ...more,
});

/** A screen reached from a page, never listed: the resource's own page, a wizard, Terminal. */
export const hidden = /* @__NO_SIDE_EFFECTS__ */ (id: string, to: ConsolePath, label: PlainKey, reachedFrom: string, more: More & { parent?: string } = {}): Dest => ({
  id,
  to,
  kind: "hidden",
  scope: "server",
  label,
  reachedFrom,
  ...more,
});

/** A root and what is under it. The root is the first tab of its own strip. */
export const strip = /* @__NO_SIDE_EFFECTS__ */ (root: Dest, children: (root: Dest) => readonly Dest[]): Strip => [root, ...children(root)];

/**
 * New routes whose page does not exist yet. Until it does, each opens the screen that holds the
 * same thing today, so the route is never an empty page and nothing is stranded.
 */
export const INTERIM = INTERIM_ROWS as readonly { from: ConsolePath; to: ConsolePath; after: string }[];

const STAGED: ReadonlySet<string> = new Set(INTERIM.map((row) => row.from));

/** Whether the screen is only a route so far: lists do not offer it until its page exists. */
export function isStaged(entry: Dest): boolean {
  return STAGED.has(entry.to);
}

/** What a list is drawn for: who is looking, and which optional parts apply. */
export interface NavContext {
  /** Whether the principal holds a permission. Absent: nothing is left out for lack of one. */
  can?: (permission: string) => boolean;
  /** Which conditional destinations apply. Absent: every one is offered. */
  when?: Partial<Record<When, boolean>>;
  /** What the resource can do (a database's engine): a tab with `needs` is offered when it has any. Absent: all. */
  capabilities?: readonly string[];
  /** Whether the server offers a function (`useScopeOffers`). Absent: every destination is offered, whatever it needs. */
  features?: (need: FeatureNeed | undefined) => boolean;
  /** Include the screens that are only a route so far; for the register's own tests. */
  staged?: boolean;
}

/** Whether a list drawn for this context offers the entry. */
export function shown(entry: Dest, ctx: NavContext): boolean {
  if (ctx.staged !== true && isStaged(entry)) return false;
  if (entry.permission !== undefined && ctx.can !== undefined && !ctx.can(entry.permission)) return false;
  if (entry.feature !== undefined && ctx.features !== undefined && !ctx.features(entry.feature)) return false;
  if (entry.when !== undefined && ctx.when !== undefined && ctx.when[entry.when] !== true) return false;
  if (entry.needs !== undefined && ctx.capabilities !== undefined && !entry.needs.some((need) => ctx.capabilities?.includes(need) === true)) return false;
  return true;
}

export interface TabItem {
  label: PlainKey;
  to: ConsolePath;
  /** Active only on this exact path (the first tab), not on paths beneath it. */
  exact?: boolean;
  keywords?: PlainKey;
}

/** An entry as one tab of a strip; the first of a strip is named by `rootLabel` where the area has one. */
export function tabItem(entry: Dest, first: boolean): TabItem {
  return {
    label: first ? (entry.rootLabel ?? entry.label) : entry.label,
    to: entry.to,
    ...(first || entry.exact === true ? { exact: true } : {}),
    ...(!first && entry.keywords !== undefined ? { keywords: entry.keywords } : {}),
  };
}

/** The entries of a strip drawn as tabs: the area or resource itself, which is the first tab, then its tabs. */
export function stripEntries(group: Strip, ctx: NavContext): Dest[] {
  const [root, ...rest] = group;
  return root === undefined ? [] : [root, ...rest.filter((entry) => entry.kind === "tab" && shown(entry, ctx))];
}

/**
 * The tabs under the header of an area or a resource, in order. Parameters of the path
 * (`$domain`) and counts are the page's to add (`withCounts`). It takes the group of screens the
 * page draws (`BACKUPS_SCREENS`), not an id: the page names what it draws, and
 * `npm run i18n:routes` reads from that which texts the route needs.
 */
export function tabsOf(group: Strip, ctx: NavContext = {}): TabItem[] {
  return stripEntries(group, ctx).map((entry, index) => tabItem(entry, index === 0));
}

/**
 * Counts on the tabs they belong to, by path. A count that is `null` while it loads keeps its
 * room, so the strip does not change width when it arrives.
 */
export function withCounts<T extends TabItem>(tabs: readonly T[], counts: Readonly<Partial<Record<string, number | null>>>): (T & { count?: number | null })[] {
  return tabs.map((entry) => {
    const count = counts[entry.to];
    return count === undefined ? entry : { ...entry, count };
  });
}
