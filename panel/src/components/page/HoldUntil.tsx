import { useState } from "react";
import type { ReactNode } from "react";

/**
 * Whether something has been ready at least once: true from the render that is told it is, and true for good after.
 *
 * A read that fails and is asked again goes back to pending (a query with no data does, each time something mounts that
 * asks it), so "is it still pending" blinks for as long as it fails. What holds a page back is the first answer, and this is
 * how to say so: it is set while rendering, not in an effect, so the commit that is told it is ready is the one that has it.
 *
 * @param ready Whether the thing is ready now.
 */
export function useReadyOnce(ready: boolean): boolean {
  const [was, setWas] = useState(ready);
  if (ready && !was) setWas(true);
  return ready || was;
}

export interface HoldUntilProps {
  /** Whether what is above has its height: its answer is in, so nothing under it will be pushed down by it any more. */
  ready: boolean;
  /** What stands in the place meanwhile, of the height of what will be there; nothing by default (a page's last piece has no place to keep). */
  fallback?: ReactNode;
  /** What goes under what is above. */
  children: ReactNode;
}

/**
 * What goes under something that loads: drawn once what is above it has its height, and not before.
 *
 * A piece drawn while the one above it is still a skeleton, or still waiting for its answer, is pushed down the page when that
 * answer comes: the invitation under the list of what is not well, the dumps under the cards of the policy (their height is that
 * of what they hold, which nobody knows until it has come). Not drawing it is the whole fix, and a page that does it by hand
 * each time forgets it one page later. Where the piece above has a place worth keeping (a list that keeps its filters and its
 * rows as shapes) its own skeleton keeps it, and this holds only what is under it.
 *
 * Once drawn it stays (`useReadyOnce`): a refresh of what is above (it reads again, a query is pending a second time) must not
 * make the piece blink out and back, which moves the page twice for one answer. A piece about another thing (another database,
 * another deployment) takes a `key`, so that it starts held again.
 */
export function HoldUntil({ ready, fallback = null, children }: HoldUntilProps) {
  return <>{useReadyOnce(ready) ? children : fallback}</>;
}
