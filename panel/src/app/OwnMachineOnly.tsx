import { Link } from "@tanstack/react-router";

import { DetailPage } from "../components/page/DetailPage";
import { buttonClassName } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { OBJECT_ICONS } from "../components/ui/objectIcons";
import { useCentralOffers } from "../features/central/features";
import { useT } from "../i18n";
import { useServerList } from "../nodes/servers";
import { areaLabelKey, areaOf } from "./nav";
import type { Dest } from "./nav";

/**
 * The page of a section that is about the machine the central runs on, reached with a node chosen by an address that was kept (a
 * bookmark of the days the menu offered it there, item 213). It says whose the section is, by name, and gives the two ways on, each
 * to a page that works: the central's, chosen with a link that says so (the selector is never moved by anything else, item 196), and
 * the node's own Server. It is a calm page and not a failure: nothing is wrong with the node, and nothing of the central's machine
 * is read or drawn under the node's name.
 *
 * @param entry The register's entry of the section the address names.
 * @param node The server the address chose.
 */
export function OwnMachineOnly({ entry, node }: { entry: Dest; node: string }) {
  const t = useT();
  const { hostname } = useServerList();
  const offered = useCentralOffers();
  const central = hostname ?? t("fleet.selector.thisServer");
  const area = areaOf(entry.to) ?? entry;
  const Icon = OBJECT_ICONS.central;
  // A central that is a server has no page to open (the table says the section is a hub's): the way on is the node's own.
  const canOpen = offered(entry.feature);
  return (
    <DetailPage header={{ title: t(entry.label) }}>
      <EmptyState
        variant="firstUse"
        icon={<Icon />}
        title={t("servers.ownMachine.title", { central, server: node })}
        description={t("servers.ownMachine.description", { server: node })}
        action={
          <>
            {canOpen ? (
              // Leaving a node is explicit (`node: undefined`): this link is the one that chooses the central, and says so.
              <Link to={entry.to} search={{ node: undefined } as never} className={buttonClassName("primary", "md")}>
                {t("servers.ownMachine.open", { central })}
              </Link>
            ) : null}
            <Link to={area.to} className={buttonClassName(canOpen ? "secondary" : "primary", "md")}>
              {t("servers.ownMachine.back", { section: t(areaLabelKey(area, "server")), server: node })}
            </Link>
          </>
        }
      />
    </DetailPage>
  );
}
