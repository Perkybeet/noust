import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";

import { createQueryClient } from "../../app/App";
import { applyServerEvent } from "../../realtime/events";
import { fakeBackend, json } from "../../test/fakes";
import { JOB_FOLLOW_POLL_MS, holdActiveJob, isJobFinished, jobFollowInterval, jobKeys, jobQuery, keepFinishedJob, useFollowedJob } from "./jobs";
import type { Job } from "./jobs";

const RUNNING: Job = {
  id: "j1",
  type: "update",
  name: "Update shop.example.com",
  description: "Updating shop.example.com",
  status: "running",
  progress: 60,
  total_steps: 100,
  current_step: "Building",
  created_at: "2026-09-25T19:21:13+00:00",
  logs: [],
  metadata: { domain: "shop.example.com" },
  state: "running",
  cancellable: false,
  cancel_requested: false,
};
const COMPLETED: Job = { ...RUNNING, status: "completed", state: "succeeded", progress: 100, current_step: "Done" };

describe("isJobFinished", () => {
  it("is true for the three ends and nothing else", () => {
    expect(["completed", "failed", "cancelled"].every((status) => isJobFinished({ status }))).toBe(true);
    expect(["pending", "running"].some((status) => isJobFinished({ status }))).toBe(false);
  });
});

describe("keepFinishedJob", () => {
  it("never lets an ended job read as running again", () => {
    expect(keepFinishedJob(COMPLETED, RUNNING)).toBe(COMPLETED);
    expect(keepFinishedJob({ ...RUNNING, status: "failed" }, { ...RUNNING, status: "pending" })).toMatchObject({ status: "failed" });
  });

  it("takes every forward move, and a new job under the same key", () => {
    expect(keepFinishedJob(RUNNING, COMPLETED)).toEqual(COMPLETED);
    expect(keepFinishedJob(RUNNING, { ...RUNNING, progress: 80 })).toMatchObject({ progress: 80 });
    expect(keepFinishedJob(COMPLETED, { ...RUNNING, id: "j2" })).toMatchObject({ id: "j2", status: "running" });
  });

  it("leaves anything that is not a job to the usual structural sharing", () => {
    const log = { content: "a" };
    expect(keepFinishedJob(log, { content: "a" })).toBe(log);
    expect(keepFinishedJob(undefined, COMPLETED)).toEqual(COMPLETED);
  });
});

describe("holdActiveJob", () => {
  const OTHER: Job = { ...RUNNING, id: "j2", metadata: { domain: "other.example.com" } };

  function activeIds(client: ReturnType<typeof createQueryClient>): string[] | undefined {
    return client.getQueryData<{ jobs: Job[] }>(jobKeys.active)?.jobs.map((job) => job.id);
  }

  it("adds a running job the list read a moment ago does not hold, with its count, and keeps the others", () => {
    const client = createQueryClient();
    client.setQueryData(jobKeys.active, { jobs: [OTHER], total: 1, active: 1 });
    holdActiveJob(client, RUNNING, "shop.example.com");
    expect(activeIds(client)).toEqual(["j1", "j2"]);
    expect(client.getQueryData<{ total: number; active: number }>(jobKeys.active)).toMatchObject({ total: 2, active: 2 });
  });

  it("makes a list nobody has read yet out of the one job", () => {
    const client = createQueryClient();
    holdActiveJob(client, RUNNING, "shop.example.com");
    expect(activeIds(client)).toEqual(["j1"]);
  });

  it("puts the domain it works on under the job, whatever the snapshot it was queued with said", () => {
    const client = createQueryClient();
    holdActiveJob(client, { ...RUNNING, metadata: {} }, "shop.example.com");
    expect(client.getQueryData<{ jobs: Job[] }>(jobKeys.active)?.jobs[0]?.metadata?.["domain"]).toBe("shop.example.com");
  });

  it("leaves a list that already holds the job under its domain exactly as it is", () => {
    const client = createQueryClient();
    const list = { jobs: [RUNNING], total: 1, active: 1 };
    client.setQueryData(jobKeys.active, list);
    holdActiveJob(client, RUNNING, "shop.example.com");
    expect(client.getQueryData(jobKeys.active)).toBe(list);
  });

  it("holds nothing of a job that has ended: the list of the server is right about that", () => {
    const client = createQueryClient();
    holdActiveJob(client, COMPLETED, "shop.example.com");
    expect(activeIds(client)).toBeUndefined();
  });
});

describe("following a job", () => {
  it("keeps the end the event reported when a slower fetch answers with the job still running", async () => {
    const client = createQueryClient();
    // The fetch left while the job ran; its last event (completed) lands before the answer.
    await client.query({
      ...jobQuery("j1"),
      queryFn: () => {
        applyServerEvent(client, "job", COMPLETED);
        return Promise.resolve(RUNNING);
      },
    });
    expect(client.getQueryData<Job>(jobKeys.detail("j1"))?.status).toBe("completed");
  });

  it("guards entries an event creates before any page asks for the job", () => {
    const client = createQueryClient();
    applyServerEvent(client, "job", COMPLETED);
    client.setQueryData(jobKeys.detail("j1"), RUNNING);
    expect(client.getQueryData<Job>(jobKeys.detail("j1"))?.status).toBe("completed");
  });

  it("reads a running job again until it ends, and stops then", () => {
    expect(jobFollowInterval(undefined)).toBe(JOB_FOLLOW_POLL_MS);
    expect(jobFollowInterval(RUNNING)).toBe(JOB_FOLLOW_POLL_MS);
    expect(jobFollowInterval(COMPLETED)).toBe(false);
  });
});

describe("useFollowedJob", () => {
  function wrapper(client = createQueryClient()) {
    return {
      client,
      wrapper: ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children),
    };
  }

  it("follows the job the response queued, and a newer event wins over that snapshot", async () => {
    const { client, wrapper: Wrapper } = wrapper();
    // The job's own event can beat the response that queued it.
    applyServerEvent(client, "job", { ...RUNNING, progress: 90 });
    const { result } = renderHook(() => useFollowedJob(), { wrapper: Wrapper });
    act(() => {
      result.current.follow({ ...RUNNING, status: "pending", progress: 0 });
    });
    expect(result.current.id).toBe("j1");
    expect(result.current.job?.progress).toBe(90);

    act(() => {
      applyServerEvent(client, "job", COMPLETED);
    });
    // Query notifies observers on the next tick.
    await waitFor(() => {
      expect(result.current.job?.status).toBe("completed");
    });
    // A late snapshot of the job still running changes nothing.
    act(() => {
      client.setQueryData(jobKeys.detail("j1"), RUNNING);
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(result.current.job?.status).toBe("completed");

    act(() => {
      result.current.dismiss();
    });
    expect(result.current.job).toBeNull();
  });

  it("reads the job when only its id is known", async () => {
    fakeBackend({ "GET /api/jobs/j1": () => json(200, COMPLETED) });
    const { wrapper: Wrapper } = wrapper();
    const { result } = renderHook(() => useFollowedJob(), { wrapper: Wrapper });
    act(() => {
      result.current.follow("j1");
    });
    await waitFor(() => {
      expect(result.current.job?.status).toBe("completed");
    });
  });
});
