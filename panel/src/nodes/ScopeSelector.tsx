import { Menu as BaseMenu } from "@base-ui/react/menu";
import { useNavigate, useRouterState } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Check, ChevronsUpDown, Plus } from "lucide-react";
import type { ReactNode } from "react";

import { sessionQuery } from "../api/queries/auth";
import { announce } from "../app/Announcer";
import { isTablePath } from "../app/nodeRoute";
import { Badge } from "../components/ui/Badge";
import { HelpPopover } from "../components/ui/HelpPopover";
import { Mono } from "../components/ui/Mono";
import { StatusGlyph, stateTextClass } from "../components/ui/StatusPill";
import { POPUP_MOTION } from "../components/ui/Tooltip";
import { useCentral } from "../features/central/central";
import { useCentralFeature } from "../features/central/features";
import { useT } from "../i18n";
import { cx } from "../lib/cx";
import { NODE_STATE, nodeStatus, useHasFleet, useServerCount, useServerList } from "./servers";
import type { NodeRecord } from "./servers";
import { allServersTarget, useConsoleContext, useSelection, useSwitchNode } from "./useNode";
import { OBJECT_ICONS } from "../components/ui/objectIcons";

/** Radio values that are not a server; no node name can be one (names are [a-z0-9-]). */
const ALL_SERVERS = "@all";
const THIS_SERVER = "@this";

const ITEM = cx(
  "flex min-h-11 cursor-pointer items-center gap-2.5 rounded-control px-2 py-1.5 text-13 outline-none select-none",
  "text-fg data-highlighted:bg-bg-sunken",
);

const GROUP_LABEL = "px-2 pt-1.5 pb-1 text-12 font-medium text-fg-muted select-none";

function ItemCheck() {
  return (
    <span className="flex size-4 shrink-0 items-center justify-center">
      <BaseMenu.RadioItemIndicator>
        <Check aria-hidden="true" className="size-4 text-fg" />
      </BaseMenu.RadioItemIndicator>
    </span>
  );
}

function NodeItem({ node }: { node: NodeRecord }) {
  const t = useT();
  const view = NODE_STATE[nodeStatus(node)];
  return (
    <BaseMenu.RadioItem value={node.name} closeOnClick className={ITEM}>
      <ItemCheck />
      <span className="flex min-w-0 flex-1 flex-col">
        <Mono truncate className="font-medium">
          {node.name}
        </Mono>{" "}
        <span className="flex items-center gap-1.5 text-12 text-fg-muted">
          <span className={cx("inline-flex items-center gap-1", stateTextClass(view.state))}>
            <StatusGlyph state={view.state} size={10} />
            {t(view.label)}
          </span>{" "}
          <span aria-hidden="true">·</span>{" "}
          <Mono tone="muted" truncate>
            {node.version ? t("fleet.selector.version", { version: node.version }) : t("fleet.selector.noVersion")}
          </Mono>
        </span>
      </span>
    </BaseMenu.RadioItem>
  );
}

/**
 * In place of the selector on the central's pages: the central's name, marked as what it is, and a "?" that says why
 * nothing is chosen. It is not a control and has no chevron: a server chosen elsewhere does not count here, and a disabled
 * selector would only ask what it is waiting for.
 */
function CentralLabel({ name, hub, placement, className }: { name: string; hub: boolean; placement: ScopePlacement; className?: string }) {
  const t = useT();
  const Icon = OBJECT_ICONS.central;
  return (
    <span data-context="central" data-placement={placement} className={cx("flex min-w-0 shrink-0 items-center gap-1", className)}>
      <span className="flex h-control-md min-w-0 items-center gap-2 text-13 font-medium text-fg" role="group" aria-label={t("fleet.selector.labelCentral", { name })}>
        <Icon aria-hidden="true" className="size-icon-sm shrink-0 text-fg-faint" />
        <Mono truncate className="min-w-0 font-medium">
          {name}
        </Mono>
        <Badge className="max-sm:hidden">{hub ? t("fleet.selector.hub") : t("fleet.selector.centralMark")}</Badge>
      </span>
      <HelpPopover label={t("fleet.selector.whyLabel")} title={t("fleet.selector.whyTitle")} side="bottom">
        <p className="text-13 text-fg-muted">{t("fleet.selector.whyBody")}</p>
      </HelpPopover>
    </span>
  );
}

/** Where the selector is drawn: the head of the sidebar (from `lg`), or the top bar (below it). */
export type ScopePlacement = "sidebar" | "topbar";

/**
 * Which scope the console is in, and the way to another: one server (a node, or this one: the central is one
 * more server of the list, marked as such) or "All servers" (the fleet's pages). There are two, not three
 * (4.2): a page of the instance (the accounts, the tokens, the compliance) belongs to no server and leaves the
 * selector where it was. The selector is in the top bar (the caller chooses with a media query, never with CSS,
 * which would draw both and repeat their ids): a menu in a drawer is not on screen, and the server's name must
 * always be (DESIGN 6.11, NV-10). Nothing is drawn on a lone server with no nodes: there is nothing to tell apart.
 *
 * A menu of radio items (Base UI: arrow keys, Home/End, typeahead, Escape), so a screen reader
 * hears which one is checked, and each switch is announced.
 */
export function ScopeSelector({ placement, className }: { placement: ScopePlacement; className?: string }) {
  const t = useT();
  const context = useConsoleContext();
  const hasFleet = useHasFleet();
  const { role } = useCentral();
  const deploysHere = useCentralFeature("applications");
  const switchNode = useSwitchNode();
  const navigate = useNavigate();
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const servers = useServerList();
  // How many servers there are is said once, for the selector, the strip and the page of the fleet (`useServerCount`).
  const { total } = useServerCount();
  const selection = useSelection();
  const { data: permissions } = useQuery({ ...sessionQuery(), select: (session) => session.permissions });

  const node = selection.kind === "server" ? selection.node : null;
  if (!hasFleet && node === null) return null;

  const hostname = servers.hostname ?? t("fleet.selector.thisServer");
  // The central's pages (Settings and the two pages of other areas that keep what the central carries to every server) are
  // not a server's: the selector is a label that says whose they are, with its reason, and is no control there (item 166).
  const onTable = context.kind === "server" && context.node === null && isTablePath(pathname);
  if (context.kind === "central" || onTable) return <CentralLabel name={hostname} hub={role === "hub"} placement={placement} {...(className !== undefined ? { className } : {})} />;
  const current = node === null ? undefined : servers.nodes.find((candidate) => candidate.name === node);
  const currentView = current === undefined ? null : NODE_STATE[nodeStatus(current)];
  // A node that does not answer says so on the trigger itself, in its word and shape; a
  // reachable one needs nothing beside its name.
  const trouble = currentView !== null && currentView.state !== "running" ? currentView : null;
  const serverName = node ?? hostname;
  const value = selection.kind === "all" ? ALL_SERVERS : (node ?? THIS_SERVER);
  // The machine this console runs on is a server of the list like any other, and marked as the central where it manages others.
  // The central is one more server of the count, and marked as the central, where it can run applications of its own (a hub cannot; its table says).
  const centralMark = hasFleet && deploysHere;
  const mayAdd = permissions?.includes("fleet.manage") ?? false;
  const needing = servers.nodes.filter((candidate) => NODE_STATE[nodeStatus(candidate)].state !== "running" && NODE_STATE[nodeStatus(candidate)].state !== "unknown").length;

  // A hub that deploys on its own machine (item 188) is also `centralMark`, and its badge says "Hub": the label says the same word.
  const label =
    selection.kind === "all"
      ? t("fleet.selector.triggerAll")
      : trouble
        ? t("fleet.selector.triggerWithStatus", { name: serverName, status: t(trouble.label) })
        : node === null && role === "hub"
          ? t("fleet.selector.triggerHub", { name: serverName })
          : node === null && centralMark
            ? t("fleet.selector.triggerCentral", { name: serverName })
            : t("fleet.selector.trigger", { name: serverName });

  const choose = (chosen: unknown): void => {
    if (typeof chosen !== "string" || chosen === value) return;
    if (chosen === ALL_SERVERS) {
      void navigate({ to: allServersTarget(pathname), search: { node: undefined } } as never).then(() => {
        announce(t("fleet.selector.switchedAll"));
      });
      return;
    }
    const target = chosen === THIS_SERVER ? null : chosen;
    void switchNode(target).then(() => {
      announce(t("fleet.selector.switched", { name: target ?? hostname }));
    });
  };

  const side = placement === "sidebar";
  // The name and what it is, in the words of the scope; the sidebar adds a second line under it.
  let icon: ReactNode;
  let name: ReactNode;
  let line: ReactNode;
  if (selection.kind === "all") {
    icon = <OBJECT_ICONS.node aria-hidden="true" className="size-icon-md shrink-0 text-fg-muted" />;
    // On a phone the icon says "servers" and the name is for a screen reader: "Todos..." was all that fitted.
    name = <span className={cx("min-w-0 truncate font-medium", !side && "max-sm:sr-only")}>{t("fleet.selector.all")}</span>;
    line = (
      <>
        <span>{t("fleet.selector.lineServers", { count: total })}</span>
        {needing > 0 ? (
          <>
            {" "}
            <span aria-hidden="true">·</span> <span className="font-medium text-fail">{t("fleet.selector.lineNeed", { count: needing })}</span>
          </>
        ) : null}
      </>
    );
  } else {
    icon = <OBJECT_ICONS.server aria-hidden="true" className="size-icon-md shrink-0 text-fg-muted" />;
    name = (
      <>
        {trouble ? <StatusGlyph state={trouble.state} size={10} className={stateTextClass(trouble.state)} /> : null}
        <Mono truncate className="min-w-0 font-medium">
          {serverName}
        </Mono>{" "}
        {node === null && (centralMark || role === "hub") && !trouble ? <Badge className="max-sm:hidden">{role === "hub" ? t("fleet.selector.hub") : t("fleet.selector.centralMark")}</Badge> : null}
        {trouble && !side ? <span className={cx("shrink-0 text-12 font-medium max-sm:hidden", stateTextClass(trouble.state))}>{t(trouble.label)}</span> : null}
      </>
    );
    line = trouble ? (
      <span className={cx("font-medium", stateTextClass(trouble.state))}>{t(trouble.label)}</span>
    ) : (
      <span>{node === null ? t("fleet.selector.thisServer") : t("fleet.selector.lineServer")}</span>
    );
  }

  return (
    <BaseMenu.Root
      onOpenChange={(open: boolean) => {
        if (open) servers.refetch();
      }}
    >
      <BaseMenu.Trigger
        aria-label={label}
        data-context={context.kind}
        data-placement={placement}
        className={cx(
          "flex min-w-0 cursor-pointer items-center gap-2 rounded-control bg-bg-sunken text-13 text-fg elev-carved",
          "transition-colors duration-(--duration-fast) ease-out hover:bg-surface-hover",
          // In the top bar the trail and the machine's readout give way first: shrinking with them left "f…" for fra-1.
          // On a phone it may shrink, its name ending in an ellipsis: "All servers" at full width pushed the buttons at the right off the screen.
          side ? "min-h-control-lg w-full py-1 pr-2 pl-2.5" : "h-control-md max-w-60 shrink-0 gap-1.5 pr-1.5 pl-2.5 max-sm:shrink",
          className,
        )}
      >
        {side ? icon : null}
        {side ? (
          <span className="flex min-w-0 flex-1 flex-col text-left">
            <span className="flex min-w-0 items-center gap-1.5">{name}</span>
            <span className="truncate text-12 text-fg-muted">{line}</span>
          </span>
        ) : (
          <>
            {selection.kind === "all" ? icon : null}
            {name}
          </>
        )}
        <ChevronsUpDown aria-hidden="true" className="size-icon-sm shrink-0 text-fg-faint" />
      </BaseMenu.Trigger>
      <BaseMenu.Portal>
        <BaseMenu.Positioner side="bottom" align="start" sideOffset={4} className="z-overlay outline-none">
          {/* Named by its trigger, which Base UI links with aria-labelledby. */}
          <BaseMenu.Popup
            className={cx(
              // design-exception: hand-surface a radio menu has no kit component; this is Menu's own popup surface
              "max-h-96 w-72 overflow-y-auto rounded-card border border-border bg-surface-raised p-1 text-fg elev-seated outline-none scroll-thin",
              POPUP_MOTION,
            )}
          >
            <BaseMenu.RadioGroup value={value} onValueChange={choose}>
              {hasFleet ? (
                <BaseMenu.Group>
                  <BaseMenu.GroupLabel className={GROUP_LABEL}>{t("fleet.selector.views")}</BaseMenu.GroupLabel>
                  <BaseMenu.RadioItem value={ALL_SERVERS} closeOnClick className={ITEM}>
                    <ItemCheck />
                    <OBJECT_ICONS.node aria-hidden="true" className="size-icon-md shrink-0 text-fg-muted" />
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="truncate font-medium">{t("fleet.selector.all")}</span>{" "}
                      <span className="text-12 text-fg-muted">{t("fleet.selector.allDescription", { count: total })}</span>
                    </span>
                  </BaseMenu.RadioItem>
                </BaseMenu.Group>
              ) : null}
              <BaseMenu.Group>
                <BaseMenu.GroupLabel className={cx(GROUP_LABEL, hasFleet && "mt-1 border-t border-border pt-2")}>{t("fleet.selector.servers")}</BaseMenu.GroupLabel>
                <BaseMenu.RadioItem value={THIS_SERVER} closeOnClick className={ITEM}>
                  <ItemCheck />
                  <span className="flex min-w-0 flex-1 flex-col">
                    <Mono truncate className="font-medium">
                      {hostname}
                    </Mono>{" "}
                    <span className="flex items-center gap-1.5 text-12 text-fg-muted">
                      <span>{t("fleet.selector.thisServer")}</span>
                      {role === "hub" ? (
                        <>
                          {" "}
                          <Badge>{t("fleet.selector.hub")}</Badge>
                        </>
                      ) : centralMark ? (
                        <>
                          {" "}
                          <Badge>{t("fleet.selector.centralMark")}</Badge>
                        </>
                      ) : null}
                      {servers.version !== null ? (
                        <>
                          {" "}
                          <span aria-hidden="true">·</span>{" "}
                          <Mono tone="muted" truncate>
                            {t("fleet.selector.version", { version: servers.version })}
                          </Mono>
                        </>
                      ) : null}
                    </span>
                  </span>
                </BaseMenu.RadioItem>
                {servers.nodes.map((candidate) => (
                  <NodeItem key={candidate.name} node={candidate} />
                ))}
              </BaseMenu.Group>
            </BaseMenu.RadioGroup>
            {servers.failed ? (
              <BaseMenu.Item disabled className="px-2 py-1.5 text-12 text-fg-muted">
                {t("fleet.selector.listFailed")}
              </BaseMenu.Item>
            ) : null}
            {mayAdd ? (
              <div className="mt-1 border-t border-border pt-1">
                <BaseMenu.Item
                  className={ITEM}
                  onClick={() => {
                    void navigate({ to: "/fleet/servers", search: { add: true, node: undefined } });
                  }}
                >
                  <Plus aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
                  <span className="font-medium">{t("fleet.selector.addServer")}</span>
                </BaseMenu.Item>
              </div>
            ) : null}
          </BaseMenu.Popup>
        </BaseMenu.Positioner>
      </BaseMenu.Portal>
    </BaseMenu.Root>
  );
}
