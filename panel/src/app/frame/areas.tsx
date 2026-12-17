/**
 * The areas of the main bar as a page draws them, wherever they are drawn (the rail, the foot of a
 * phone and the sheet of all the areas): which are offered, where each opens, which is current and what
 * is worth counting beside it. One answer, so the three never disagree about any of it.
 */

import { useQuery } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import type { LucideIcon } from "lucide-react";

import { sessionQuery } from "../../api/queries/auth";
import { activeJobsQuery } from "../../api/queries/jobs";
import { StatusGlyph } from "../../components/ui/StatusPill";
import { Tooltip } from "../../components/ui/Tooltip";
import { countsOf, fleetViewQuery } from "../../features/fleet/data";
import { useAttention } from "../../features/inbox/useAttention";
import { iconOf } from "../../features/nav/icons";
import { useT } from "../../i18n";
import type { PlainKey } from "../../i18n";
import { cx } from "../../lib/cx";
import { useReturnServer } from "../../nodes/servers";
import { useConsoleContext, useScopeOffers, useSelection } from "../../nodes/useNode";
import { areaLabelKey, areaLanding, areaOf, areaTarget, dest, sidebarFor } from "../nav";
import type { ConsolePath, Dest, Landing, Scope } from "../nav";
import type { NavContext } from "../navCore";
import { useNavScope } from "../useNavScope";

/** What to say beside an area: how many have failed, how many are about to, how many are running. */
export interface AreaCounts {
  failed: number;
  expiring: number;
  running: number;
}

export interface AreaItem {
  entry: Dest;
  to: ConsolePath;
  /** What the address carries beside the path: the page of an area made of views that opens at the first the server offers. */
  search?: Readonly<Record<string, string>>;
  /** The server the link opens, when the page on screen is the central's (no server's): the one the selector is on, or the one to go back to. */
  node?: string | null;
  /** The name when it is not the register's: the machine is "Server" on one and "Servers" over all of them. */
  labelKey?: PlainKey;
  Icon: LucideIcon;
  current: boolean;
  counts: AreaCounts;
}

export interface Areas {
  /** The areas in their groups, Settings not among them. */
  groups: AreaItem[][];
  settings: AreaItem;
  scope: Scope;
}

const NONE: AreaCounts = { failed: 0, expiring: 0, running: 0 };

/** What is running now (a deploy, a backup, an update): the jobs the server has queued or is running, kept current by the `job` events. */
function useRunningJobs(enabled: boolean): number {
  const { data } = useQuery({ ...activeJobsQuery(), enabled, retry: false });
  return enabled && data !== undefined ? data.jobs.length : 0;
}

/** Counts by area, from the same list the inbox shows (NV-16), so the bell and the bar never disagree. */
function useCounts(enabled: boolean): Readonly<Record<string, AreaCounts>> {
  const { counters } = useAttention();
  const running = useRunningJobs(enabled);
  if (!enabled) return {};
  return {
    apps: { ...NONE, failed: counters.appsFailed },
    // What is wrong with the machine and Noust's own services that failed: the one list's, as the bell counts them.
    server: { ...NONE, failed: counters.unitsFailed + counters.machineFailed },
    security: { ...NONE, failed: counters.findingsFailed },
    domains: { ...NONE, failed: counters.certificatesExpired, expiring: counters.certificates - counters.certificatesExpired },
    alerts: { ...NONE, failed: counters.alerts },
    activity: { ...NONE, running },
  };
}

/**
 * What the bar counts with All servers: the sum over the servers, from the fleet's one summary (the applications that failed and
 * the services that failed, whichever server they are on). Before this the bar lost its numbers the moment it left a server; what the
 * fleet's summary does not carry (the certificates, the findings) is counted where the area opens, by server.
 */
function useFleetCounts(enabled: boolean): Readonly<Record<string, AreaCounts>> {
  const { data } = useQuery({ ...fleetViewQuery("summary"), enabled });
  if (!enabled || data === undefined) return {};
  let apps = 0;
  let units = 0;
  for (const row of data.items) {
    apps += countsOf(row, "apps")?.failed ?? 0;
    units += countsOf(row, "units")?.failed ?? 0;
  }
  return { apps: { ...NONE, failed: apps }, server: { ...NONE, failed: units } };
}

/**
 * The bar's areas for the page on screen: the same areas whichever scope the person is in (item 196) and whatever the machine can do
 * (an option does not vanish because this machine cannot do it; its page says why and gives the ways on,
 * `FeatureUnavailable`). An area opens at its first section the server offers, or at its own page when it offers none, and All
 * servers opens each at the fleet's page of it. On a page of the instance, which is no server's, the bar follows the selector,
 * which such a page leaves where it was.
 */
export function useAreas(): Areas {
  const context = useConsoleContext();
  const back = useReturnServer();
  const scope = useNavScope();
  const selection = useSelection();
  const features = useScopeOffers();
  const { data: permissions } = useQuery({ ...sessionQuery(), select: (session) => session.permissions });
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const own = useCounts(scope === "server");
  const fleetCounts = useFleetCounts(scope === "fleet");
  const counts = scope === "fleet" ? fleetCounts : own;
  const current = areaOf(pathname);
  // The server the area opens, when it opens one from a page that is no server's: the one the selector is on, or the one to go back to.
  const node = context.kind === "server" ? undefined : scope === "server" && selection.kind === "server" ? selection.node : (back?.node ?? null);
  const ctx: NavContext = { ...(permissions === undefined ? {} : { can: (permission: string) => permissions.includes(permission) }), features };

  const item = (entry: Dest): AreaItem => {
    const fleet = scope === "fleet";
    const landing: Landing = fleet ? { to: areaTarget(entry, scope) } : areaLanding(entry, ctx);
    return {
      entry,
      to: landing.to,
      ...(landing.search !== undefined ? { search: landing.search } : {}),
      // The fleet's pages are addresses of their own and carry no server; a server's page from a page of the instance does.
      ...(!fleet && node !== undefined ? { node } : {}),
      ...(entry.id === "server" ? { labelKey: areaLabelKey(entry, scope) } : {}),
      Icon: iconOf(entry),
      current: current?.id === entry.id,
      counts: counts[entry.id] ?? NONE,
    };
  };
  return {
    groups: sidebarFor(ctx).map((group) => group.map(item)),
    settings: item(dest("settings")),
    scope,
  };
}

const DOT = "inline-flex min-w-5 items-center justify-center rounded-pill px-1 text-12 leading-5 font-semibold tabular-nums";

/** The counts beside an area's name, each with a shape and, for a screen reader, a sentence. */
function Counts({ counts, folded }: { counts: AreaCounts; folded: boolean }) {
  const t = useT();
  // Spaces between the parts keep the accessible name "Servers 1 failed"; the visible number is read once, inside that sentence.
  return (
    <>
      {counts.failed > 0 ? " " : null}
      {counts.failed > 0 ? (
        <span className={cx(DOT, "bg-fail-strong text-on-fail", folded && "absolute top-0.5 right-0.5 min-w-4 text-12 leading-4")}>
          <span aria-hidden="true">{counts.failed}</span>
          <span className="sr-only">{t("nav.failed", { count: counts.failed })}</span>
        </span>
      ) : null}
      {counts.expiring > 0 ? " " : null}
      {counts.expiring > 0 ? (
        <span className={cx("inline-flex items-center gap-1 text-12 font-medium text-warn", folded && "absolute top-0.5 right-0.5")}>
          <StatusGlyph state="warning" size={10} />
          <span aria-hidden="true" className={cx("tabular-nums", folded && "sr-only")}>
            {counts.expiring}
          </span>
          <span className="sr-only">{t("nav.expiring", { count: counts.expiring })}</span>
        </span>
      ) : null}
      {counts.running > 0 ? " " : null}
      {counts.running > 0 ? (
        <span className={cx("inline-flex items-center gap-1 text-12 font-medium text-warn", folded && "absolute top-0.5 right-0.5")}>
          <StatusGlyph state="deploying" size={10} />
          <span aria-hidden="true" className={cx("tabular-nums", folded && "sr-only")}>
            {counts.running}
          </span>
          <span className="sr-only">{t("nav.running", { count: counts.running })}</span>
        </span>
      ) : null}
    </>
  );
}

/**
 * The current item is the raised piece under it, which slides to the one chosen (SlidingIndicator, in
 * the list that holds the links); the others only take the bar's tone under the pointer (hover-tone, on the
 * hover-ground-rail of the list). `aria-current` is the item's own state, set from the one answer `areaOf`
 * gives, so an area stays current beneath its own pages and a link never has to guess from its address.
 */
const ROW = "group hover-tone relative flex items-center rounded-control text-fg-muted focus-visible:-outline-offset-2 aria-[current=page]:text-fg";

export type AreaLinkVariant = "rail" | "folded" | "sheet" | "bottom";

const VARIANT: Record<AreaLinkVariant, string> = {
  // Less room on the right than on the left: the longest name (Tareas programadas) fits the bar whole in Spanish.
  rail: "h-10 gap-3 pr-2 pl-3 text-14 font-medium short:h-9",
  folded: "size-11 justify-center text-14 font-medium short:size-10",
  // The phone's sheet of areas: two to a row, each as tall as a thumb needs.
  sheet: "h-11 gap-2.5 px-3 text-14 font-medium",
  // A name that needs two lines (Bases de datos) takes them, from the top, so every icon of the foot is on one line.
  bottom: "h-14 w-full flex-col justify-start gap-0.5 px-1 pt-1.5 text-12 font-medium",
};

export function AreaLink({
  item,
  variant,
  label,
  onNavigate,
}: {
  item: AreaItem;
  variant: AreaLinkVariant;
  /** Overrides the area's name where the room is short (the foot of a phone). */
  label?: string;
  onNavigate?: (() => void) | undefined;
}) {
  const t = useT();
  const name = label ?? t(item.labelKey ?? item.entry.label);
  const folded = variant === "folded";
  const link = (
    <Link
      to={item.to}
      {...(item.node !== undefined || item.search !== undefined ? { search: { ...item.search, ...(item.node !== undefined ? { node: item.node ?? undefined } : {}) } as never } : {})}
      activeOptions={{ exact: true, includeSearch: false }}
      {...(onNavigate !== undefined ? { onClick: onNavigate } : {})}
      {...(item.current ? { "aria-current": "page" as const } : {})}
      className={cx(ROW, VARIANT[variant])}
    >
      <item.Icon aria-hidden="true" className="size-icon-lg shrink-0 text-fg-faint group-hover:text-fg-muted group-aria-[current=page]:text-accent-fg" />
      {folded ? <span className="sr-only">{name}</span> : <span className={variant === "bottom" ? "max-w-full text-center leading-4" : "min-w-0 flex-1 truncate"}>{name}</span>}
      {variant === "bottom" ? null : <Counts counts={item.counts} folded={folded} />}
    </Link>
  );
  // A folded bar says each name on hover and on focus: touch has no hover, which is why only the rail does it, and only folded.
  return folded ? (
    <Tooltip content={name} side="right">
      {link}
    </Tooltip>
  ) : (
    link
  );
}
