import { QueryClient } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { appLogsQuery, appRunsQuery } from "../../api/queries/apps";
import { activeJobsQuery } from "../../api/queries/jobs";
import { fakeBackend, json, problem } from "../../test/fakes";
import { OVERVIEW_HISTORY, OVERVIEW_LOG_LINES } from "./overviewReads";
import { readAppPage } from "./prefetch";

const columns = vi.hoisted(() => ({ release: (): void => undefined, started: 0 }));

vi.mock("../../app/frame/resourceColumnChunks", () => ({
  preloadResourceColumns: () => {
    columns.started += 1;
    return new Promise<void>((resolve) => {
      columns.release = resolve;
    });
  },
}));

describe("what the hand-over to an application's page reads", () => {
  beforeEach(() => {
    columns.started = 0;
  });

  it("reads the sections of the column too, and waits for them: the column is part of the page that must arrive drawn", async () => {
    fakeBackend({
      "GET /api/apps/shop.example.net": () => json(200, { domain: "shop.example.net", status: "running", app_type: "nextjs" }),
      "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
      "GET /api/apps/shop.example.net/pending": () => json(200, { pending: false, items: [] }),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let settled = false;
    const read = readAppPage(client, "shop.example.net").then(() => {
      settled = true;
    });
    // The three requests answer at once; the column's chunk is the one read still out.
    await vi.waitFor(() => expect(columns.started).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(settled).toBe(false);
    columns.release();
    await read;
    expect(settled).toBe(true);
  });

  it("reads the jobs that run afresh, even when the list the task centre keeps is recent: the job just queued is not in it yet", async () => {
    const backend = fakeBackend({
      "GET /api/apps/shop.example.net": () => json(200, { domain: "shop.example.net", status: "running", app_type: "nextjs" }),
      "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
      "GET /api/apps/shop.example.net/pending": () => json(200, { pending: false, items: [] }),
      "GET /api/jobs/active": () => json(200, { jobs: [{ id: "j1", type: "deploy", status: "running", metadata: { domain: "shop.example.net" } }], total: 1, active: 1 }),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 10_000 } } });
    // Read a moment ago, before the deploy was queued: well within the ten seconds a read is good for.
    await client.query({ ...activeJobsQuery(), queryFn: () => Promise.resolve({ jobs: [], total: 0, active: 0 }) });
    const read = readAppPage(client, "shop.example.net");
    await vi.waitFor(() => expect(columns.started).toBe(1));
    columns.release();
    await read;
    expect(backend.callsTo("GET /api/jobs/active")).toHaveLength(1);
    expect(client.getQueryData<{ jobs: { id: string }[] }>(activeJobsQuery().queryKey)?.jobs.map((job) => job.id)).toEqual(["j1"]);
  });

  it("asks nothing else of an application it has just been told does not exist", async () => {
    // The page of a first deploy that failed has no application left to draw: its answer is a 404, and a 404 for each
    // of the reads that came with it is three errors in the browser's console for one fact.
    const backend = fakeBackend({
      "GET /api/apps/gone.example.net": () => problem(404, "not_found", "Application not found: gone.example.net"),
      "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
      "GET /api/apps/gone.example.net/pending": () => problem(404, "not_found", "Application not found: gone.example.net"),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const read = readAppPage(client, "gone.example.net");
    await vi.waitFor(() => expect(columns.started).toBe(1));
    columns.release();
    await read;
    expect(backend.callsTo("GET /api/apps/gone.example.net")).toHaveLength(1);
    expect(backend.calls.filter((call) => call.path.startsWith("/api/apps/gone.example.net/")).map((call) => call.path)).toEqual([]);
  });

  it("reads what the overview draws too, whichever state the page will find, so it is drawn when a deploy that ended quickly did so before the hand-over did", async () => {
    // The first deploy of an application that ends while the page is being read: the page that arrives is the overview of an
    // application that has run, and its history, how it runs and its last lines are on screen in loading shapes for the first
    // frame unless they were read before the wizard left. The deploy is listed as running when the reads are made, and ends after.
    const backend = fakeBackend({
      "GET /api/apps/shop.example.net": () => json(200, { domain: "shop.example.net", status: "running", app_type: "nextjs" }),
      "GET /api/deployments": () => json(200, { items: [{ id: 4, status: "success" }], total: 1, next_before_id: null }),
      "GET /api/apps/shop.example.net/pending": () => json(200, { pending: false, items: [] }),
      "GET /api/jobs/active": () => json(200, { jobs: [{ id: "j1", type: "deploy", status: "running", metadata: { domain: "shop.example.net" } }], total: 1, active: 1 }),
      "GET /api/apps/shop.example.net/runs": () => json(200, { form: "server", image: null }),
      "GET /api/apps/shop.example.net/logs": () => json(200, { logs: "listening on 3000" }),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const read = readAppPage(client, "shop.example.net");
    await vi.waitFor(() => expect(columns.started).toBe(1));
    columns.release();
    await read;

    expect(backend.callsTo("GET /api/apps/shop.example.net/runs")).toHaveLength(1);
    expect(backend.callsTo("GET /api/apps/shop.example.net/logs")).toHaveLength(1);
    expect(backend.callsTo("GET /api/deployments").some((call) => call.search.get("limit") === String(OVERVIEW_HISTORY))).toBe(true);
    expect(client.getQueryData(appRunsQuery("shop.example.net").queryKey)).toBeDefined();
    expect(client.getQueryData(appLogsQuery("shop.example.net", { lines: OVERVIEW_LOG_LINES }).queryKey)).toBeDefined();
  });

  it.each([
    ["is still being built", [{ id: 4, status: "running" }]],
    ["is queued", [{ id: 4, status: "queued" }]],
    ["has no history yet", []],
  ])("does not ask for the last lines of an application whose first deploy %s: its unit does not exist and the server answers 500", async (_state, items) => {
    // The unit of a first deploy is made when its release is activated, and the lines are read from the unit: a request made
    // before that is a 500 in the browser's console for every first deploy the wizard hands over while it is building.
    const backend = fakeBackend({
      "GET /api/apps/shop.example.net": () => json(200, { domain: "shop.example.net", status: "stopped", app_type: "nextjs" }),
      "GET /api/deployments": () => json(200, { items, total: items.length, next_before_id: null }),
      "GET /api/apps/shop.example.net/pending": () => json(200, { pending: false, items: [] }),
      "GET /api/apps/shop.example.net/runs": () => json(200, { form: "server", image: null }),
      "GET /api/apps/shop.example.net/logs": () => problem(500, "internal_error", "Unknown service: shop-example-net"),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const read = readAppPage(client, "shop.example.net");
    await vi.waitFor(() => expect(columns.started).toBe(1));
    columns.release();
    await read;

    // The rest of what the overview draws is read all the same: it is harmless to ask and it is what the page needs if the deploy ends.
    expect(backend.callsTo("GET /api/apps/shop.example.net/runs")).toHaveLength(1);
    expect(client.getQueryData(appRunsQuery("shop.example.net").queryKey)).toBeDefined();
    expect(backend.callsTo("GET /api/apps/shop.example.net/logs")).toEqual([]);
  });

  it("never rejects, whatever fails: a read that failed is the page's to say", async () => {
    fakeBackend({
      "GET /api/apps/shop.example.net": () => json(500, { error: "boom" }),
      "GET /api/deployments": () => json(500, { error: "boom" }),
      "GET /api/apps/shop.example.net/pending": () => json(500, { error: "boom" }),
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const read = readAppPage(client, "shop.example.net");
    await vi.waitFor(() => expect(columns.started).toBe(1));
    columns.release();
    await expect(read).resolves.toBeDefined();
  });
});
