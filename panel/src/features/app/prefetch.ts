import type { QueryClient } from "@tanstack/react-query";

import { appLogsQuery, appQuery, appRunsQuery } from "../../api/queries/apps";
import { deploymentLogQuery, deploymentQuery, deploymentsQuery } from "../../api/queries/deployments";
import { activeJobsQuery } from "../../api/queries/jobs";
import { pendingQuery } from "../../api/queries/runtime";
import { preloadResourceColumns } from "../../app/frame/resourceColumnChunks";
import { RECENT_APP_DEPLOYS } from "./AppBanner";
import { outcomeOf } from "./deployments/phases";
import { OVERVIEW_HISTORY, OVERVIEW_LOG_LINES } from "./overviewReads";

/** A read that failed is the page's to say, not the one that reads ahead of it. */
function ignoreFailure(): undefined {
  return undefined;
}

/**
 * What an application's page reads before it can draw its header and its tabs (`AppLayout`: the application, its newest
 * deployments, and what is not applied yet), the column of its sections beside it (a chunk of its own the first time an
 * application is entered, which drew the column in loading shapes next to a page that was already there) and the jobs that
 * run, read afresh: a page that does not yet know its first deploy is running draws the overview of an application that has
 * run (its history and its logs, in loading shapes) and a moment later the deploy that is. Whoever sends the operator there
 * reads it first, so the page arrives drawn and not in the shapes of what it is waiting for.
 *
 * It also reads what the overview of an application that has run draws (its history, how it runs and its last lines), in
 * whichever state the page will find the application. While a deploy runs the page is that deploy and needs none of it, but a
 * deploy that ends while the page is being read leaves the overview, whose reads were not made: its first picture was three
 * loading shapes, in the one run in which the deploy ended before the hand-over did. Those reads cost a few milliseconds beside
 * the others and are made at the same time, so the page is drawn whichever way the race goes, and nobody has to guess which it
 * will be.
 *
 * The last lines are the exception, because they are read from the application's unit and a first deploy has none until its
 * release is active: the server answers a 500 for the lines of a unit that does not exist, which the browser's console shows
 * for every first deploy that was handed over while it was still building. They are read once the history says a deploy of
 * the application has ended in success, and a deploy that ends after that read finds them in their loading shape for a moment.
 *
 * A read that fails is the page's to say: this never rejects.
 */
export function readAppPage(queryClient: QueryClient, domain: string): Promise<unknown[]> {
  // What belongs to an application is asked of one that exists: asked beside it, a domain with nothing (the first deploy
  // that failed took its application with it) answered with a 404 for each as well as for the application. The deployments
  // are a list that is empty for a domain with nothing, which is no error, so they are still read beside it.
  const app = queryClient.query(appQuery(domain)).catch(ignoreFailure);
  const ofApp = <T>(read: () => Promise<T>): Promise<T | undefined> => app.then((found) => (found === undefined ? undefined : read().catch(ignoreFailure)));
  const history = queryClient.query(deploymentsQuery({ domain, limit: OVERVIEW_HISTORY })).catch(ignoreFailure);
  const started = async (): Promise<boolean> => {
    const newest = (await history)?.items[0];
    return newest !== undefined && outcomeOf(newest.status) === "succeeded";
  };
  return Promise.all([
    app,
    queryClient.query(deploymentsQuery({ domain, limit: RECENT_APP_DEPLOYS })).catch(ignoreFailure),
    ofApp(() => queryClient.query(pendingQuery(domain))),
    // The list the task centre keeps is as old as the last event it heard, and the job the operator has just queued may not be in it yet.
    queryClient.query({ ...activeJobsQuery(), staleTime: 0 }).catch(ignoreFailure),
    preloadResourceColumns().catch(ignoreFailure),
    // The overview of an application that has run.
    history,
    ofApp(() => queryClient.query(appRunsQuery(domain))),
    ofApp(async () => ((await started()) ? queryClient.query({ ...appLogsQuery(domain, { lines: OVERVIEW_LOG_LINES }), retry: false }) : undefined)),
  ]);
}

/**
 * What a deployment's page reads before it can draw the deployment and its build log, as `readAppPage` does for the
 * application around it.
 */
export function readDeploymentPage(queryClient: QueryClient, id: number): Promise<unknown[]> {
  return Promise.all([queryClient.query(deploymentQuery(id)).catch(ignoreFailure), queryClient.query(deploymentLogQuery(id, null)).catch(ignoreFailure)]);
}
