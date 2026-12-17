/**
 * What this Noust can do, as the console asks it: one filter for everything that offers a place to go or a thing to do
 * (the main bar, the tabs, the second column, the palette, the shortcuts, the breadcrumbs, Home's widgets, the wizards).
 * The server publishes `session.central.features`, one entry for each function of its table
 * (`noust.central.features`), saying whether the function works on this machine now and, when it does not, the sentence
 * for why. A hub deploys nothing itself and a container has no systemd: both are answers of that one table, never a
 * condition written beside a screen.
 *
 * "If something cannot be done, do not give the option": a destination whose function is not available is absent from
 * the second column, the tabs and every list of sections, with one exception: an area of
 * the main bar (with its shortcut and its palette entry) stays whatever the machine can do, and its page says why and gives the
 * ways on. What is reached that way, or by an address that was typed or kept, says why once, calmly, and offers the way to a
 * server that can (`FeatureGate`); it is never an error with "Try again".
 */

import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { sessionQuery } from "../../api/queries/auth";
import { useNode } from "../../nodes/nodeContext";
import { isContainerHost, offers, scopedOffers } from "./offers";
import type { FeatureNeed } from "./offers";

export { CONTAINER_HOST, DATABASES_NEED, featureAnswer, isContainerHost, isOwnMachineOnly, offers, scopedOffers } from "./offers";
export type { FeatureAnswer, FeatureKey, FeatureNeed } from "./offers";

/*
 * Two families, and the name says which one a page is asking (item 232). The session is the central's and is never forwarded to a node:
 * `session.central.features` and `session.central.deploy_here` describe the machine the central runs on, so a page that read them while
 * a node was chosen drew the central's machine under the node's name (a new application on web-2 that asked for no domain and sent
 * `ssl: false`, because the NAS the central runs on has no domains of Noust's).
 *
 *  - `useFeature` and `useContainerHost` answer for the server the page is about (`useNode`). It is the central itself where no node is
 *    chosen, and its table answers; with a node chosen the console knows nothing of what that node can do, so everything is offered and the
 *    node says no for itself, but for what is about the central's own machine (`scopedOffers`). Pages of the fleet and of the central carry
 *    no node, so they answer for the central, as they always did.
 *  - `useCentralFeature`, `useCentralContainerHost` and `useCentralOffers` answer for the central whatever is chosen, for the place that is
 *    really about it (its row in a table of servers, its own settings, whether it can be one of the choices). Each file that asks it is
 *    listed, with why, in `nodes/centralReaders.test.ts`.
 */

/** The filter as a function, for the central itself, stable between renders until the session changes. */
export function useCentralOffers(): (need: FeatureNeed | undefined) => boolean {
  const { data } = useQuery(sessionQuery());
  return useCallback((need) => offers(data, need), [data]);
}

/** Whether the central offers one function, kept current with the session. For the page that is about the central, never about a server chosen. */
export function useCentralFeature(need: FeatureNeed | undefined): boolean {
  const offered = useCentralOffers();
  return offered(need);
}

/** Whether the central deploys containers on its machine's Docker (it was told to, in its compose file), kept current with the session. */
export function useCentralContainerHost(): boolean {
  const { data } = useQuery(sessionQuery());
  return isContainerHost(data);
}

/**
 * Whether the server the page is about offers one function, kept current with the session: the central's table for the central, and with a
 * node chosen everything but what is about the central's own machine (that node answers for itself).
 */
export function useFeature(need: FeatureNeed | undefined): boolean {
  const { node } = useNode();
  const central = useCentralOffers();
  return scopedOffers(node === null, central)(need);
}

/**
 * Whether the server the page is about deploys containers on its machine's Docker. The words that count "services" count containers
 * there, and the page that says how it was turned on says it is on. It is the central's setting and no node's: the compose file that
 * decides it is the central's, so a node is a server with a web server of its own and a domain to ask for.
 */
export function useContainerHost(): boolean {
  const { node } = useNode();
  const central = useCentralContainerHost();
  return node === null && central;
}
