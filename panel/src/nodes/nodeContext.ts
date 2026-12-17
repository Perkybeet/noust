/**
 * Which server the page on screen is about, as a context with no dependency of its own. It is a module apart so that the filter of what a
 * server can do (`features/central/features.ts`) can ask it without importing the hooks of `useNode.tsx`, which import that filter: the
 * page's server and the central's table meet here and nowhere else.
 */

import { createContext, useContext } from "react";

export interface SelectedNode {
  /** The node's name on this central, or null for this server. */
  node: string | null;
}

/** The central itself (this server): what every page is about until a node is chosen, and what a component rendered alone is about. */
export const THIS_SERVER: SelectedNode = { node: null };

export const NodeContext = createContext<SelectedNode>(THIS_SERVER);

/**
 * The server the page on screen is about: null for this one, and outside the signed-in
 * console (sign-in, a component rendered alone in a test).
 */
export function useNode(): SelectedNode {
  return useContext(NodeContext);
}
