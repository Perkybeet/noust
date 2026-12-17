import { describe, expect, it } from "vitest";

import { excerptText, failureExcerpt, parseLog, phaseLines } from "./buildLog";

const LOG = [
  "[2026-09-25 18:00:00] [1/9] Fetching source...",
  "[2026-09-25 18:00:01] HEAD is now at c07d5e3 Bump deps",
  "[2026-09-25 18:00:02] [2/9] Installing dependencies...",
  "[2026-09-25 18:00:03]       → Running: npm ci",
  "[2026-09-25 18:00:05] npm WARN deprecated left-pad@1.0.0",
  "[2026-09-25 18:00:07] npm ERR! code ELIFECYCLE",
  "[2026-09-25 18:00:08] npm ERR! errno 1",
  "[2026-09-25 18:00:09] npm ERR! shop@1.0.0 postinstall: `node setup.js`",
  "[2026-09-25 18:00:10] Deploy failed; the previous release keeps serving shop.example.com",
  "",
].join("\n");

const lines = parseLog(LOG);

describe("what a deploy printed in each phase", () => {
  it("is what follows the step that opened it, up to the next step", () => {
    expect(phaseLines(lines, "fetch").map((line) => line.text)).toEqual(["[1/9] Fetching source...", "HEAD is now at c07d5e3 Bump deps"]);
    const install = phaseLines(lines, "install").map((line) => line.text);
    expect(install[0]).toBe("[2/9] Installing dependencies...");
    expect(install).toContain("npm ERR! code ELIFECYCLE");
    expect(install.at(-1)).toBe("Deploy failed; the previous release keeps serving shop.example.com");
  });

  it("is nothing for a phase the log never reached", () => {
    expect(phaseLines(lines, "build")).toEqual([]);
  });

  it("stops at a step that belongs to no phase", () => {
    const withSite = parseLog(["[2026-09-25 18:00:00] [2/9] Installing dependencies...", "[2026-09-25 18:00:01] added 1 package", "[2026-09-25 18:00:02] [5/9] Setting permissions...", "[2026-09-25 18:00:03] chown ok"].join("\n"));
    expect(phaseLines(withSite, "install").map((line) => line.text)).toEqual(["[2/9] Installing dependencies...", "added 1 package"]);
  });
});

describe("the part of a failed deploy's log worth reading first", () => {
  it("is the first line read as an error, not the last, and the end of the phase that failed", () => {
    const excerpt = failureExcerpt(lines, "install");
    expect(excerpt.firstError?.text).toBe("npm ERR! code ELIFECYCLE");
    expect(excerpt.tail.at(-1)?.text).toBe("Deploy failed; the previous release keeps serving shop.example.com");
    expect(excerpt.tail.length).toBeLessThanOrEqual(15);
  });

  it("keeps at most the last lines of a long phase", () => {
    const long = parseLog(["[2026-09-25 18:00:00] [3/9] Building...", ...Array.from({ length: 40 }, (_, i) => `[2026-09-25 18:00:01] line ${String(i)}`)].join("\n"));
    const excerpt = failureExcerpt(long, "build", 15);
    expect(excerpt.tail).toHaveLength(15);
    expect(excerpt.tail.at(-1)?.text).toBe("line 39");
    expect(excerpt.firstError).toBeNull();
  });

  it("falls back to the whole log when no phase is known", () => {
    const excerpt = failureExcerpt(lines, null);
    expect(excerpt.firstError?.text).toBe("npm ERR! code ELIFECYCLE");
    expect(excerpt.tail.at(-1)?.text).toContain("Deploy failed");
  });

  it("looks for the error anywhere when the phase that failed has none", () => {
    const excerpt = failureExcerpt(lines, "fetch");
    expect(excerpt.firstError?.text).toBe("npm ERR! code ELIFECYCLE");
    expect(excerpt.tail.map((line) => line.text)).toEqual(["[1/9] Fetching source...", "HEAD is now at c07d5e3 Bump deps"]);
  });
});

describe("the excerpt as the text of a box", () => {
  const COLOURED = [
    "[2026-09-25 18:00:00] [3/9] Building application...",
    "[2026-09-25 18:00:01] \u001b[1mNext.js 15.2.4\u001b[0m",
    "[2026-09-25 18:00:02] \u001b[31mnpm ERR!\u001b[0m code ELIFECYCLE",
    "[2026-09-25 18:00:03] \u001b[31mnpm ERR!\u001b[0m shop@1.0.0 build: `next build`",
    "",
  ].join("\n");

  it("carries no colour code, in the error or in the end of the phase", () => {
    const coloured = parseLog(COLOURED);
    const text = excerptText(failureExcerpt(coloured, "build"), null);
    // The first line read as an error is the cause, the way the viewer reads it through the codes; it is a line of the end of the
    // phase, so the end of the phase is the one box and says it once.
    expect(text.detail).toBe(["[3/9] Building application...", "Next.js 15.2.4", "npm ERR! code ELIFECYCLE", "npm ERR! shop@1.0.0 build: `next build`"].join("\n"));
    expect(text.output).toBe("");
    const shown = `${text.detail ?? ""}${text.output}`;
    expect(shown.includes("\u001b")).toBe(false);
    expect(shown).not.toContain("[31m");
  });

  it("prefers what the deployment recorded, and strips it too", () => {
    const text = excerptText(failureExcerpt(parseLog(COLOURED), "build"), "\u001b[31mnpm run build exited with status 1\u001b[0m");
    expect(text.detail).toBe("npm run build exited with status 1");
  });

  it("has no detail when nothing was recorded and nothing read as an error", () => {
    expect(excerptText(failureExcerpt(parseLog("[2026-09-25 18:00:00] [1/9] Fetching source...\n"), "fetch"), null).detail).toBeNull();
  });
});

describe("what the boxes of a failure do not say twice", () => {
  const log = (lines: string[]) => parseLog([...lines.map((line, index) => `[2026-09-25 18:00:${String(index).padStart(2, "0")}] ${line}`), ""].join("\n"));
  const BUILD = [
    "[3/9] Building application...",
    "Next.js 15.2.4",
    "Compiled successfully in 21.4s",
    "npm ERR! code ELIFECYCLE",
    "npm ERR! errno 1",
    "npm ERR! app@1.4.2 build: `next build`",
    "npm ERR! Exit status 1",
    "Deploy failed; the previous release keeps serving shop.example.com",
  ];
  const excerpt = failureExcerpt(log(BUILD), "build");
  /** Every line the person is shown, in any box. */
  const shown = (text: { detail: string | null; output: string }) => `${text.detail ?? ""}\n${text.output}`.split("\n").filter((line) => line.trim() !== "");

  it("is said once when the error the deployment recorded is a stretch of the end of the phase", () => {
    const recorded = ["npm ERR! code ELIFECYCLE", "npm ERR! errno 1", "npm ERR! app@1.4.2 build: `next build`", "npm ERR! Exit status 1"].join("\n");
    const text = excerptText(excerpt, recorded);
    // One box, the end of the phase as it was printed, so the recorded lines are in their place among the others.
    expect(text.output).toBe("");
    expect(text.detail).toBe(BUILD.join("\n"));
    for (const line of BUILD) expect(shown(text).filter((seen) => seen === line)).toHaveLength(1);
  });

  it("takes out of the recorded error only the stretch the end of the phase has, and keeps the rest above it", () => {
    const text = excerptText(excerpt, ["npm run build exited with status 1", "npm ERR! code ELIFECYCLE", "npm ERR! errno 1"].join("\n"));
    expect(text.detail).toBe("npm run build exited with status 1");
    expect(text.output).toBe(BUILD.join("\n"));
    expect(shown(text).filter((seen) => seen === "npm ERR! errno 1")).toHaveLength(1);
  });

  it("loses no line of the log, whichever box says it", () => {
    for (const recorded of [null, "npm ERR! code ELIFECYCLE\nnpm ERR! errno 1", "npm ERR! Exit status 1", "something the log never printed"]) {
      const text = excerptText(excerpt, recorded);
      for (const line of BUILD) expect(shown(text)).toContain(line);
      if (recorded !== null) for (const line of recorded.split("\n")) expect(shown(text)).toContain(line);
    }
  });

  it("does not take out a line because the same words appear somewhere else: only a stretch, in the same order", () => {
    // Two of the recorded lines are in the log, but not one after the other: they are not the same stretch.
    const recorded = ["npm ERR! code ELIFECYCLE", "something between", "npm ERR! Exit status 1"].join("\n");
    const text = excerptText(excerpt, recorded);
    expect(text.detail).toBe(recorded);
    expect(text.output).toBe(BUILD.join("\n"));
    // Nor the reverse order.
    const reversed = excerptText(excerpt, ["npm ERR! errno 1", "npm ERR! code ELIFECYCLE"].join("\n"));
    expect(reversed.detail).toBe(["npm ERR! errno 1", "npm ERR! code ELIFECYCLE"].join("\n"));
  });

  it("leaves a single line the log happens to repeat where it was, beside a longer error", () => {
    const recorded = ["npm run build exited with status 1", "npm ERR! Exit status 1"].join("\n");
    expect(excerptText(excerpt, recorded)).toEqual({ detail: recorded, output: BUILD.join("\n") });
  });

  it("keeps the first error apart when it is above the end of the phase, which is where it says something the end does not", () => {
    const long = log(["[3/9] Building application...", "Type error: Property 'total' does not exist", ...Array.from({ length: 20 }, (_, index) => `line ${String(index)}`)]);
    const text = excerptText(failureExcerpt(long, "build", 5), null);
    expect(text.detail).toBe("Type error: Property 'total' does not exist");
    expect(text.output).toBe(["line 15", "line 16", "line 17", "line 18", "line 19"].join("\n"));
  });

  it("compares the words and not the colour codes or the margins", () => {
    const coloured = log(["[3/9] Building application...", "\u001b[31mnpm ERR!\u001b[0m code ELIFECYCLE", "  npm ERR! errno 1"]);
    const text = excerptText(failureExcerpt(coloured, "build"), "npm ERR! code ELIFECYCLE\nnpm ERR! errno 1");
    expect(text.output).toBe("");
  });
});
