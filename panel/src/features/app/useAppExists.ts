import { useQuery } from "@tanstack/react-query";

import { appsQuery } from "../../api/queries/apps";

/**
 * Whether the application is to be asked about what is its own (its names, what is not applied, what its column counts) beside
 * its own read, which is what makes a page ready in one round trip and not in two.
 *
 * The page of a domain whose first deploy failed has no application, and each of those reads answered a 404: one error in the
 * browser's console for each section, for one fact. The list of applications that the console already keeps says it: where it is
 * known and does not hold the domain (the way in from Home, from the wizard or from a list is that), the reads wait for the
 * application's own answer; where it is not known yet (the page opened from outside) or holds the domain, everything is read at
 * once, as it always was.
 *
 * @param domain The application's domain.
 * @param loaded Whether the application's own read has answered.
 */
export function useAppExists(domain: string, loaded: boolean): boolean {
  const listed = useQuery({ ...appsQuery(), select: (data) => data.apps.some((app) => app.domain === domain) });
  return loaded || listed.data !== false;
}
