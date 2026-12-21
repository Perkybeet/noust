import { describe, expect, it } from "vitest";

import { ApiError } from "../../api/errors";
import { generateSecret } from "./secrets";
import {
  WIZARD_STEPS,
  canIncludeWww,
  createAppBody,
  dnsQuestion,
  errorsOf,
  hasOwnDomain,
  isTemporaryDomain,
  nextStep,
  previousStep,
  stepOfField,
  initialReview,
  inspectBody,
  manualInspection,
  persistentPathProblem,
  proposedPort,
  refusalOf,
  reviewProblems,
  sameSource,
  shortSource,
  sourceKind,
  sourceProblems,
  stepAsks,
  typeName,
  typeOptions,
  withAddressMode,
  withDomain,
  withProposal,
} from "./wizard";
import type { AppTypeOption, Inspection, PathRow, PlatformProposal, ReviewForm } from "./wizard";

const INSPECTION: Inspection = {
  app_type: "nextjs",
  detected_types: ["nextjs", "nodejs"],
  package_manager: "npm",
  install_command: ["npm", "ci"],
  build_command: ["npm", "run", "build"],
  start_command: "npm run start",
  default_port: 3000,
  env_keys: [
    { name: "DATABASE_URL", default: null, secret: false, required: true },
    { name: "NEXTAUTH_SECRET", default: null, secret: true, required: true },
    { name: "LOG_LEVEL", default: "info", secret: false, required: false },
  ],
  branch: "main",
  commit: "a1b2c3d",
};

const TYPES: AppTypeOption[] = [
  { type: "docker-compose", name: "Docker Compose", default_port: 3000 },
  { type: "monorepo", name: "Monorepo (Turborepo/pnpm)", default_port: 3000 },
  { type: "nextjs", name: "Next.js", default_port: 3000 },
  { type: "nodejs", name: "Node.js", default_port: 3000 },
  { type: "python", name: "Python (Django/Flask/FastAPI)", default_port: 8000 },
  { type: "static", name: "Static Site", default_port: 80 },
  { type: "vite", name: "Vite (React/Vue/Svelte)", default_port: 5173 },
  { type: "auto", name: "Auto-detect", default_port: 3000 },
];

const NOBODY = { domains: new Set<string>(), ports: new Map<number, string>(), cores: null };

function review(patch: Partial<ReviewForm> = {}): ReviewForm {
  return { ...initialReview(INSPECTION, { webserver: "nginx", taken: new Map() }), domain: "shop.example.com", ...patch };
}

function path(id: string, value: string): PathRow {
  return { id, value };
}

describe("the source", () => {
  it("tells a Git URL, an archive and a directory apart", () => {
    expect(sourceKind("https://github.com/you/app.git")).toBe("git");
    expect(sourceKind("git@github.com:you/app.git")).toBe("git");
    expect(sourceKind("ssh://git@host/you/app")).toBe("git");
    expect(sourceKind("https://example.com/releases/app-1.2.tar.gz")).toBe("archive");
    expect(sourceKind("/var/www/src/storefront")).toBe("local");
    expect(sourceKind("~/code/app")).toBe("local");
    expect(sourceKind("storefront")).toBe("unknown");
    expect(sourceKind("")).toBe("unknown");
  });

  it("asks for something that can be fetched, and a branch that is a branch", () => {
    expect(sourceProblems({ source: "", branch: "" })).toEqual({ source: expect.stringMatching(/Enter a Git URL/) as string });
    expect(sourceProblems({ source: "storefront", branch: "" })).toEqual({ source: expect.stringMatching(/start with \//) as string });
    expect(sourceProblems({ source: "/srv/app", branch: "feature/x y" })).toEqual({ branch: expect.stringMatching(/branch name/) as string });
    expect(sourceProblems({ source: "https://github.com/you/app.git", branch: "release/1.4" })).toEqual({});
  });

  it("refuses a folder of a server that is driven from its central, and nothing else of it", () => {
    expect(sourceProblems({ source: "/srv/app", branch: "" })).toEqual({});
    expect(sourceProblems({ source: "/srv/app", branch: "" }, true)).toEqual({ source: expect.stringMatching(/from its own console/) as string });
    expect(sourceProblems({ source: `upload:${"a".repeat(32)}`, branch: "" }, true)).toEqual({});
    expect(sourceProblems({ source: "https://github.com/you/app.git", branch: "" }, true)).toEqual({});
  });

  it("shortens a source to its last two parts", () => {
    expect(shortSource("/tmp/noust-console-x/var/www/src/storefront/")).toBe("src/storefront");
    expect(shortSource("https://github.com/you/app.git")).toBe("you/app");
    expect(shortSource("git@github.com:you/app.git")).toBe("you/app");
  });
});

describe("the review the inspection proposes", () => {
  it("lists the detected types first, the closest match on top, then every other type as the API ordered them", () => {
    const options = typeOptions(TYPES, ["nextjs", "nodejs"]);
    expect(options.slice(0, 2)).toEqual([
      { value: "nextjs", label: "Next.js", hint: "Detected, the closest match" },
      { value: "nodejs", label: "Node.js", hint: "Also matches this repository" },
    ]);
    expect(options.map((option) => option.value)).toEqual(expect.arrayContaining(["vite", "python", "static", "monorepo", "docker-compose", "auto"]));
    expect(new Set(options.map((option) => option.value)).size).toBe(options.length);
  });

  it("names a type from the API's list, and falls back to the raw identifier for one it has not seen", () => {
    expect(typeName(TYPES, "nextjs")).toBe("Next.js");
    expect(typeName(TYPES, "static")).toBe("Static Site");
    expect(typeName([], "nextjs")).toBe("nextjs");
  });

  it("starts from the detected type, releases, HTTPS, no www, no persistent paths and no limits", () => {
    const form = initialReview(INSPECTION, { webserver: "apache", taken: new Map() });
    expect(form).toMatchObject({
      appType: "nextjs",
      domain: "",
      includeWww: false,
      webserver: "apache",
      ssl: true,
      port: "3000",
      layout: "releases",
      persistentPaths: [],
      limits: { memory: "", cpu: "", tasks: "" },
    });
    expect(form.env.map((row) => [row.name, row.value, row.required, row.secret])).toEqual([
      ["DATABASE_URL", "", true, false],
      ["NEXTAUTH_SECRET", "", true, true],
      ["LOG_LEVEL", "info", false, false],
    ]);
  });

  it("proposes the next free port when another app holds the default", () => {
    const taken = new Map([
      [3000, "shop.example.com"],
      [3001, "admin.example.com"],
    ]);
    expect(proposedPort(3000, taken)).toBe(3002);
    expect(initialReview(INSPECTION, { webserver: "nginx", taken }).port).toBe("3002");
  });

  it("keeps what the operator typed when the source is inspected again, www and limits included", () => {
    const typed = review({
      appType: "nodejs",
      port: "4100",
      includeWww: true,
      limits: { memory: "512", cpu: "", tasks: "" },
      persistentPaths: [path("path:1", "storage")],
      env: [...review().env],
    });
    typed.env = typed.env.map((row) => (row.name === "DATABASE_URL" ? { ...row, value: "postgres://db" } : row));
    typed.env.push({ id: "added:1", name: "EXTRA", value: "1", secret: false, required: false, declared: false, example: null });
    const again = initialReview({ ...INSPECTION, env_keys: INSPECTION.env_keys.slice(0, 1) }, { webserver: "apache", taken: new Map() }, typed);
    expect(again).toMatchObject({
      appType: "nodejs",
      domain: "shop.example.com",
      port: "4100",
      webserver: "nginx",
      includeWww: true,
      limits: { memory: "512", cpu: "", tasks: "" },
      persistentPaths: [{ id: "path:1", value: "storage" }],
    });
    expect(again.env.map((row) => [row.name, row.value])).toEqual([
      ["DATABASE_URL", "postgres://db"],
      ["EXTRA", "1"],
    ]);
  });

  it("starts with no type when the operator chooses it by hand", () => {
    const form = initialReview(manualInspection({ source: "/srv/app", branch: "" }), { webserver: "nginx", taken: new Map() });
    expect(form.appType).toBe("");
    expect(reviewProblems({ ...form, domain: "a.example.com" }, NOBODY)["appType"]).toMatch(/Choose the app type/);
  });
});

describe("also serving www", () => {
  it("offers it only for a bare two-label domain that is not already www", () => {
    expect(canIncludeWww("example.com")).toBe(true);
    expect(canIncludeWww("Example.COM")).toBe(true);
    expect(canIncludeWww("shop.example.com")).toBe(false);
    expect(canIncludeWww("www.example.com")).toBe(false);
    expect(canIncludeWww("localhost")).toBe(false);
  });
});

describe("persistent paths", () => {
  it("wants a path relative to the application, without '..' or a leading slash", () => {
    expect(persistentPathProblem("")).toMatch(/Enter a folder/);
    expect(persistentPathProblem("/etc/passwd")).toMatch(/relative to the application/);
    expect(persistentPathProblem("../secrets")).toMatch(/relative to the application/);
    expect(persistentPathProblem("storage")).toBeNull();
    expect(persistentPathProblem("public/uploads")).toBeNull();
  });
});

describe("what is wrong with the review", () => {
  it("wants a domain nobody deployed, a usable port and the required variables", () => {
    const problems = reviewProblems(review({ domain: "shop.example.com", port: "3000" }), {
      domains: new Set(["shop.example.com"]),
      ports: new Map([[3000, "admin.example.com"]]),
      cores: null,
    });
    expect(problems["domain"]).toMatch(/already deployed/);
    expect(problems["port"]).toBe("Port 3000 is used by admin.example.com.");
    expect(problems["env:declared:DATABASE_URL"]).toMatch(/expects one/);
    expect(problems["env:declared:NEXTAUTH_SECRET"]).toMatch(/expects one/);
    expect(problems["env:declared:LOG_LEVEL"]).toBeUndefined();
  });

  it("refuses ports the server refuses, and none for a static site", () => {
    expect(reviewProblems(review({ port: "80" }), NOBODY)["port"]).toBeUndefined();
    expect(reviewProblems(review({ port: "22" }), NOBODY)["port"]).toMatch(/below 1024/);
    expect(reviewProblems(review({ port: "abc" }), NOBODY)["port"]).toMatch(/port number/);
    expect(reviewProblems(review({ port: "", appType: "static" }), NOBODY)["port"]).toBeUndefined();
  });

  it("checks added variables' names and ignores an empty added row", () => {
    const form = review();
    form.env = [
      ...form.env.map((row) => ({ ...row, value: "x" })),
      { id: "added:1", name: "1BAD", value: "x", secret: false, required: false, declared: false, example: null },
      { id: "added:2", name: "", value: "", secret: false, required: false, declared: false, example: null },
      { id: "added:3", name: "LOG_LEVEL", value: "debug", secret: false, required: false, declared: false, example: null },
    ];
    expect(reviewProblems(form, NOBODY)).toEqual({
      "env-name:added:1": expect.stringMatching(/letters, digits and underscores/) as string,
      "env-name:added:3": "LOG_LEVEL is set twice.",
    });
  });

  it("checks persistent paths only on the releases layout, and ignores an empty row", () => {
    const releases = review({
      layout: "releases",
      persistentPaths: [path("path:1", ""), path("path:2", "../etc"), path("path:3", "storage"), path("path:4", "storage")],
    });
    const problems = reviewProblems(releases, NOBODY);
    expect(problems["path:path:1"]).toBeUndefined();
    expect(problems["path:path:2"]).toMatch(/relative to the application/);
    expect(problems["path:path:3"]).toBeUndefined();
    expect(problems["path:path:4"]).toBe("storage is listed twice.");

    const inplace = review({ layout: "inplace", persistentPaths: [path("path:1", "../etc")] });
    expect(reviewProblems(inplace, NOBODY)).not.toHaveProperty("path:path:1");
  });

  it("checks resource limits with the same bounds the app's Settings limits use", () => {
    const tooSmall = review({ limits: { memory: "32", cpu: "", tasks: "" } });
    expect(reviewProblems(tooSmall, NOBODY)["limit:memory"]).toMatch(/too small/);

    const tooMuchCpu = review({ limits: { memory: "", cpu: "500", tasks: "" } });
    expect(reviewProblems(tooMuchCpu, { ...NOBODY, cores: 2 })["limit:cpu"]).toMatch(/This machine has 2 CPUs/);
    expect(reviewProblems(tooMuchCpu, NOBODY)["limit:cpu"]).toBeUndefined();

    const notANumber = review({ limits: { memory: "", cpu: "", tasks: "abc" } });
    expect(reviewProblems(notANumber, NOBODY)["limit:tasks"]).toMatch(/whole number/);

    expect(reviewProblems(review({ limits: { memory: "512", cpu: "50", tasks: "256" } }), { ...NOBODY, cores: 4 })).not.toHaveProperty("limit:memory");
  });
});

describe("the request", () => {
  it("is exactly what POST /api/apps takes, www and empty limits included", () => {
    const form = review({ port: "3002", webserver: "apache", ssl: false, layout: "inplace" });
    form.env = form.env.map((row) => ({ ...row, value: row.name === "LOG_LEVEL" ? "debug" : `${row.name.toLowerCase()}-value` }));
    expect(createAppBody({ source: " https://github.com/you/app.git ", branch: " main " }, { ...form, domain: " Shop.Example.com " })).toEqual({
      accept_root_equivalent: false,
      domain: "shop.example.com",
      source: "https://github.com/you/app.git",
      branch: "main",
      app_type: "nextjs",
      port: 3002,
      webserver: "apache",
      ssl: false,
      layout: "inplace",
      include_www: false,
      memory_max_mb: null,
      cpu_quota_percent: null,
      tasks_max: null,
      env_vars: { DATABASE_URL: "database_url-value", NEXTAUTH_SECRET: "nextauth_secret-value", LOG_LEVEL: "debug" },
      skip_database: false,
      default_backups: true,
      install_requirements: false,
    });
  });

  it("sends no branch for a directory and no port for a static site", () => {
    const body = createAppBody({ source: "/srv/landing", branch: "main" }, review({ appType: "static" }));
    expect(body).not.toHaveProperty("branch");
    expect(body).not.toHaveProperty("port");
  });

  it("sends include_www only where it would mean something, even if it was ticked before the domain changed", () => {
    const subdomain = createAppBody({ source: "/srv/app", branch: "" }, review({ domain: "shop.example.com", includeWww: true }));
    expect(subdomain.include_www).toBe(false);
    const bare = createAppBody({ source: "/srv/app", branch: "" }, review({ domain: "example.com", includeWww: true }));
    expect(bare.include_www).toBe(true);
  });

  it("sends persistent paths only on the releases layout, trimmed and without empty rows", () => {
    const releases = createAppBody(
      { source: "/srv/app", branch: "" },
      review({ layout: "releases", persistentPaths: [path("path:1", " storage "), path("path:2", "")] }),
    );
    expect(releases.persistent_paths).toEqual(["storage"]);

    const inplace = createAppBody({ source: "/srv/app", branch: "" }, review({ layout: "inplace", persistentPaths: [path("path:1", "storage")] }));
    expect(inplace).not.toHaveProperty("persistent_paths");
  });

  it("sends resource limits as numbers, or null for an empty field", () => {
    const body = createAppBody({ source: "/srv/app", branch: "" }, review({ limits: { memory: "512", cpu: "", tasks: "256" } }));
    expect(body).toMatchObject({ memory_max_mb: 512, cpu_quota_percent: null, tasks_max: 256 });
  });
});

describe("the steps", () => {
  it("has a configuration step only for an application started from code", () => {
    expect(WIZARD_STEPS.code).toEqual(["source", "address", "configure", "variables", "deploy"]);
    // A recipe brings its own type, commands and settings: one step sets it up, and Deploy follows.
    expect(WIZARD_STEPS.recipe).toEqual(["source", "setup", "deploy"]);
    expect(WIZARD_STEPS.import).toEqual(["source", "address", "variables", "deploy"]);
    expect(nextStep("code", "address")).toBe("configure");
    expect(nextStep("recipe", "source")).toBe("setup");
    expect(nextStep("code", "deploy")).toBeNull();
    expect(previousStep("import", "variables")).toBe("address");
    expect(previousStep("recipe", "deploy")).toBe("setup");
    expect(previousStep("code", "source")).toBeNull();
  });

  it("puts every field of a recipe on its one step, and every field of the other starts where it was", () => {
    expect(stepOfField("domain", "recipe")).toBe("setup");
    expect(stepOfField("env:WP_DEBUG", "recipe")).toBe("setup");
    expect(stepOfField("domain", "code")).toBe("address");
    expect(stepOfField("domain")).toBe("address");
    expect(errorsOf({ domain: "a", "env:WP_DEBUG": "b" }, "setup", "recipe")).toEqual([
      ["domain", "a"],
      ["env:WP_DEBUG", "b"],
    ]);
  });

  it("knows which step asks for each field", () => {
    expect(stepOfField("domain")).toBe("address");
    expect(stepOfField("source")).toBe("address");
    expect(stepOfField("appType")).toBe("configure");
    expect(stepOfField("port")).toBe("configure");
    expect(stepOfField("path:path:1")).toBe("configure");
    expect(stepOfField("limit:memory")).toBe("configure");
    expect(stepOfField("health_path")).toBe("configure");
    expect(stepOfField("env:declared:DATABASE_URL")).toBe("variables");
    expect(stepOfField("env-name:added:1")).toBe("variables");
    expect(stepOfField("secret:STRIPE_KEY")).toBe("variables");
    expect(errorsOf({ domain: "a", port: "b", "env:x": "c" }, "configure")).toEqual([["port", "b"]]);
  });
});

describe("the steps with nothing to ask (checklist M-12)", () => {
  /** One type detected, nothing declared: what a plain static site or a small service looks like. */
  const CLEAN: Inspection = { ...INSPECTION, app_type: "static", detected_types: ["static"], env_keys: [], default_port: 80 };
  const ask = (inspection: Inspection, patch: Partial<ReviewForm> = {}) => {
    const form = { ...initialReview(inspection, { webserver: "nginx", taken: new Map() }), domain: "shop.example.com", ...patch };
    return { inspection, review: form, context: NOBODY };
  };

  it("always asks where the code is, where it answers and whether to go", () => {
    for (const step of ["source", "address", "deploy"] as const) expect(stepAsks(step, "code", ask(CLEAN))).toBe(true);
  });

  it("asks only for the source and for what is missing where nothing in it can run here: no address, no variables, no deploy", () => {
    const missing = { form: "server" as const, status: "no" as const, app_type: null, via: null, reason: null };
    const stuck: Inspection = {
      ...CLEAN,
      // A variable with no value would ask for the Variables step on a machine where the source runs.
      env_keys: [{ name: "DATABASE_URL", default: null, secret: true, required: true }],
      ways: {
        choice: false,
        proposed: "container",
        why: { code: "how_it_runs.why.nothing_runs_here", params: {}, text: "Nothing in it runs here.", hint: null },
        server: { ...missing, status: "hidden" },
        container: { ...missing, form: "container" },
      },
    };
    const wanted = (step: Parameters<typeof stepAsks>[0]) => stepAsks(step, "code", ask(stuck));
    expect(["source", "address", "configure", "variables", "database", "deploy"].map((step) => [step, wanted(step as Parameters<typeof stepAsks>[0])])).toEqual([
      ["source", true],
      ["address", false],
      ["configure", true],
      ["variables", false],
      ["database", false],
      ["deploy", false],
    ]);
  });

  it("passes over configuration and variables for a project that is detected and declares nothing", () => {
    expect(stepAsks("configure", "code", ask(CLEAN))).toBe(false);
    expect(stepAsks("variables", "code", ask(CLEAN))).toBe(false);
    expect(stepAsks("database", "code", ask(CLEAN))).toBe(false);
  });

  it("asks for configuration when nothing was detected, or when more than one type was", () => {
    expect(stepAsks("configure", "code", ask({ ...CLEAN, app_type: "", detected_types: [] }))).toBe(true);
    expect(stepAsks("configure", "code", ask({ ...CLEAN, app_type: "nextjs", detected_types: ["nextjs", "nodejs"] }))).toBe(true);
  });

  it("asks for configuration when this server cannot deploy it as it is, which that step says first", () => {
    expect(stepAsks("configure", "code", ask({ ...CLEAN, compatible: false, verdict: "This server does not have python3." }))).toBe(true);
    expect(stepAsks("configure", "code", ask({ ...CLEAN, compatible: true }))).toBe(false);
  });

  it("asks for configuration when another platform's configuration proposes settings", () => {
    const proposal: PlatformProposal = {
      platform: "railway",
      files: ["railway.toml"],
      app_type: null,
      install_command: null,
      build_command: null,
      start_command: null,
      output_directory: null,
      port: 8080,
      health_path: null,
      health_timeout: null,
      env: [],
      databases: [],
      domains: [],
      persistent_paths: [],
      warnings: [],
    };
    expect(stepAsks("configure", "code", ask({ ...CLEAN, platform_proposal: proposal }))).toBe(true);
  });

  it("asks for configuration when it has something to fix, such as a port that is taken", () => {
    const node: Inspection = { ...CLEAN, app_type: "nodejs", detected_types: ["nodejs"], default_port: 3000 };
    const taken = { ...ask(node, { port: "3000" }), context: { ...NOBODY, ports: new Map([[3000, "shop.example.com"]]) } };
    expect(stepAsks("configure", "code", taken)).toBe(true);
  });

  it("asks for variables only when one is required and has no value yet", () => {
    const declared: Inspection = {
      ...CLEAN,
      env_keys: [
        { name: "LOG_LEVEL", default: "info", secret: false, required: false },
        { name: "API_TOKEN", default: null, secret: true, required: true },
      ],
    };
    expect(stepAsks("variables", "code", ask(declared))).toBe(true);
    // The operator filled it in on the way back: nothing is left to ask.
    const filled = ask(declared);
    const answered = { ...filled, review: { ...filled.review, env: filled.review.env.map((row) => (row.required ? { ...row, value: "x" } : row)) } };
    expect(stepAsks("variables", "code", answered)).toBe(false);
    // Optional ones, with their examples, are not a question.
    expect(stepAsks("variables", "code", ask({ ...CLEAN, env_keys: [{ name: "LOG_LEVEL", default: "info", secret: false, required: false }] }))).toBe(false);
  });

  it("asks about a database only when the project names one", () => {
    const names = (...keys: string[]): Inspection => ({ ...CLEAN, env_keys: keys.map((name) => ({ name, default: null, secret: false, required: false })) });
    expect(stepAsks("database", "code", ask(names("DATABASE_URL")))).toBe(true);
    expect(stepAsks("database", "code", ask(names("REDIS_URL")))).toBe(true);
    expect(stepAsks("database", "code", ask(names("DB_HOST", "DB_PASSWORD")))).toBe(true);
    expect(stepAsks("database", "code", ask(names("LOG_LEVEL")))).toBe(false);
  });

  it("asks before anything was read, so no step is passed over on a guess", () => {
    const nothing = { inspection: null, review: null, context: NOBODY };
    for (const step of ["configure", "variables", "database"] as const) expect(stepAsks(step, "code", nothing)).toBe(true);
  });

  it("leaves a recipe's and an export's steps as they are", () => {
    for (const step of WIZARD_STEPS.recipe) expect(stepAsks(step, "recipe", ask(CLEAN))).toBe(true);
    for (const step of WIZARD_STEPS.import) expect(stepAsks(step, "import", ask(CLEAN))).toBe(true);
  });
});

describe("refusals", () => {
  it("sends field errors to the step that asks for the field", () => {
    expect(refusalOf(new ApiError(422, "validation_error", "Validation failed", null, { source: "field required" }))).toEqual({
      step: "source",
      fields: { source: "field required" },
    });
    expect(refusalOf(new ApiError(422, "validation_error", "Validation failed", null, { port: "not an integer", app_type: "bad" }))).toEqual({
      step: "configure",
      fields: { port: "not an integer", appType: "bad" },
    });
    expect(refusalOf(new ApiError(422, "validation_error", "Validation failed", null, { domain: "not a domain" }))).toEqual({
      step: "address",
      fields: { domain: "not a domain" },
    });
  });

  it("puts a taken domain, a refused port and an unfetchable source on their fields", () => {
    expect(refusalOf(new ApiError(409, "conflict", "Application already exists: a.com"))).toEqual({ step: "address", fields: { domain: "Application already exists: a.com" } });
    expect(refusalOf(new ApiError(400, "porterror", "Port 3000 is already in use"))).toEqual({ step: "configure", fields: { port: "Port 3000 is already in use" } });
    expect(refusalOf(new ApiError(400, "sourceerror", "Source path does not exist: /x"))).toEqual({ step: "source", fields: { source: "Source path does not exist: /x" } });
    expect(refusalOf(new ApiError(500, "internal", "boom"))).toBeNull();
    expect(refusalOf(new Error("boom"))).toBeNull();
  });
});

describe("a repository chosen on GitHub", () => {
  const chosen = { source: "github:acme/storefront", branch: "production", installationId: 7001 };

  it("is a source of its own kind, valid as it is", () => {
    expect(sourceKind("github:acme/storefront")).toBe("github");
    expect(sourceKind("github:acme")).toBe("unknown");
    expect(sourceKind("github:-acme/app")).toBe("unknown");
    expect(sourceProblems(chosen)).toEqual({});
    expect(shortSource("github:acme/storefront")).toBe("acme/storefront");
  });

  it("carries its installation into the inspection and the deploy", () => {
    expect(inspectBody(chosen)).toEqual({ source: "github:acme/storefront", branch: "production", github_installation_id: 7001 });
    expect(inspectBody({ source: " /srv/app ", branch: "main" })).toEqual({ source: "/srv/app" });
    expect(createAppBody(chosen, review())).toMatchObject({ source: "github:acme/storefront", branch: "production", github_installation_id: 7001 });
    expect(createAppBody({ source: "https://github.com/acme/app.git", branch: "" }, review())).not.toHaveProperty("github_installation_id");
  });

  it("is another source under another installation", () => {
    expect(sameSource(chosen, { ...chosen })).toBe(true);
    expect(sameSource(chosen, { ...chosen, installationId: 7002 })).toBe(false);
    expect(sameSource(chosen, { source: chosen.source, branch: chosen.branch })).toBe(false);
  });

  it("sends a refused installation back to the source", () => {
    expect(refusalOf(new ApiError(422, "validation_error", "Validation failed", null, { github_installation_id: "not covered" }))).toEqual({
      step: "source",
      fields: { source: "not covered" },
    });
  });
});

describe("generated secrets", () => {
  it("are 32 random bytes as URL-safe base64, from the source they are given", () => {
    const secret = generateSecret(32, (array) => array.fill(0xff));
    expect(secret).toBe("_".repeat(42) + "8");
    expect(generateSecret()).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(generateSecret()).not.toBe(generateSecret());
  });
});

describe("another platform's configuration", () => {
  const PROPOSAL: PlatformProposal = {
    platform: "railway",
    files: ["railway.toml"],
    app_type: null,
    install_command: null,
    build_command: "npm run build",
    start_command: "node server.js",
    output_directory: null,
    port: 8080,
    health_path: "/healthz",
    health_timeout: 60,
    env: [
      { name: "DATABASE_URL", value: null, secret: true, generated: false, required: true, note: "${{Postgres.DATABASE_URL}}" },
      { name: "SESSION_SECRET", value: null, secret: true, generated: true, required: false, note: null },
      { name: "NODE_ENV", value: "production", secret: false, generated: false, required: false, note: null },
    ],
    databases: ["postgresql"],
    domains: [],
    persistent_paths: ["data"],
    warnings: ["Railway's cron schedule has no equivalent; add it with noust cron add."],
  };
  const WITH: Inspection = { ...INSPECTION, platform_proposal: PROPOSAL };

  it("fills in its port, its variables .env.example does not declare, and its persistent paths", () => {
    const form = initialReview(WITH, { webserver: "nginx", taken: new Map([[8080, "shop.example.com"]]) });
    expect(form.useProposal).toBe(true);
    // 8080 is taken on this machine, so the next free port after it.
    expect(form.port).toBe("8081");
    expect(form.persistentPaths.map((row) => row.value)).toEqual(["data"]);
    // DATABASE_URL is already declared by .env.example: that row stays the only one.
    expect(form.env.filter((row) => row.name === "DATABASE_URL")).toHaveLength(1);
    const session = form.env.find((row) => row.name === "SESSION_SECRET");
    expect(session?.value).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(session).toMatchObject({ secret: true, required: false, declared: true, proposed: { generated: true, note: null } });
    expect(form.env.find((row) => row.name === "NODE_ENV")).toMatchObject({ value: "production", example: "production" });
  });

  it("takes out what it filled in when turned off, and keeps what the operator typed when turned on again", () => {
    const on = initialReview(WITH, { webserver: "nginx", taken: new Map() });
    const typed = { ...on, env: on.env.map((row) => (row.name === "NODE_ENV" ? { ...row, value: "staging" } : row)) };
    const off = withProposal(typed, WITH, new Map(), false);
    expect(off.useProposal).toBe(false);
    expect(off.port).toBe("3000");
    expect(off.persistentPaths).toEqual([]);
    expect(off.env.map((row) => row.name)).toEqual(["DATABASE_URL", "NEXTAUTH_SECRET", "LOG_LEVEL"]);

    const again = withProposal({ ...typed }, WITH, new Map(), true);
    expect(again.env.find((row) => row.name === "NODE_ENV")?.value).toBe("staging");
  });

  it("leaves a port the operator changed alone when it is turned off", () => {
    const on = initialReview(WITH, { webserver: "nginx", taken: new Map() });
    expect(withProposal({ ...on, port: "4000" }, WITH, new Map(), false).port).toBe("4000");
  });

  it("stays off when the source is inspected again after it was turned off", () => {
    const off = withProposal(initialReview(WITH, { webserver: "nginx", taken: new Map() }), WITH, new Map(), false);
    const again = initialReview(WITH, { webserver: "nginx", taken: new Map() }, off);
    expect(again.useProposal).toBe(false);
    expect(again.env.some((row) => row.proposed !== undefined)).toBe(false);
  });

  it("requires a value its configuration does not give, in words that do not blame .env.example", () => {
    const proposal = { ...PROPOSAL, env: [{ name: "STRIPE_KEY", value: null, secret: true, generated: false, required: true, note: null }] };
    const form = { ...initialReview({ ...INSPECTION, env_keys: [], platform_proposal: proposal }, { webserver: "nginx", taken: new Map() }), domain: "shop.example.com" };
    const problems = reviewProblems(form, NOBODY);
    expect(Object.values(problems)).toContain("The platform's configuration gives it no value, so the app expects one.");
  });

  it("sends what it filled in with the rest of the review", () => {
    const form = { ...initialReview(WITH, { webserver: "nginx", taken: new Map() }), domain: "shop.example.com" };
    const body = createAppBody({ source: "/srv/app", branch: "" }, form, PROPOSAL);
    expect(body).toMatchObject({ port: 8080, persistent_paths: ["data"], health_path: "/healthz", health_timeout: 60 });
    expect(body).not.toHaveProperty("health_expect");
    expect(body.env_vars).toMatchObject({ NODE_ENV: "production" });
    expect(body.env_vars?.["SESSION_SECRET"]).toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it("sends its health check only while it is used, and only the parts it gives", () => {
    const on = { ...initialReview(WITH, { webserver: "nginx", taken: new Map() }), domain: "shop.example.com" };
    const off = withProposal(on, WITH, new Map(), false);
    expect(createAppBody({ source: "/srv/app", branch: "" }, off, PROPOSAL)).not.toHaveProperty("health_path");
    expect(createAppBody({ source: "/srv/app", branch: "" }, on, { ...PROPOSAL, health_timeout: null })).toMatchObject({ health_path: "/healthz" });
    expect(createAppBody({ source: "/srv/app", branch: "" }, on, { ...PROPOSAL, health_timeout: null })).not.toHaveProperty("health_timeout");
  });

  it("changes nothing for an inspection without one", () => {
    const form = initialReview(INSPECTION, { webserver: "nginx", taken: new Map() });
    expect(form.env.every((row) => row.proposed === undefined)).toBe(true);
    expect(form.port).toBe("3000");
  });
});

describe("a container application (checklist A-31, A-14)", () => {
  const DOCKERFILE_REPO: Inspection = { ...INSPECTION, app_type: "container", detected_types: ["container"], install_command: [], build_command: [], start_command: "", env_keys: [] };
  const defaults = { webserver: "nginx" as const, taken: new Map<number, string>() };

  it("is always asked about on the Configuration step: there is a Dockerfile, a port and volumes to look at", () => {
    const review = initialReview(DOCKERFILE_REPO, defaults);
    expect(review.appType).toBe("container");
    expect(stepAsks("configure", "code", { inspection: DOCKERFILE_REPO, review, context: NOBODY })).toBe(true);
    // The same inspection of a type that detects alone, with nothing to fix, is passed over.
    const plain: Inspection = { ...INSPECTION, detected_types: ["nextjs"], compatible: true };
    expect(stepAsks("configure", "code", { inspection: plain, review: initialReview(plain, defaults), context: NOBODY })).toBe(false);
  });

  it("starts as a Dockerfile's, or as an image's when it starts from one", () => {
    expect(initialReview(DOCKERFILE_REPO, defaults).container.method).toBe("dockerfile");
    const image = initialReview(DOCKERFILE_REPO, { ...defaults, image: "ghcr.io/owner/app:1.4" });
    expect(image.container).toMatchObject({ method: "image", image: "ghcr.io/owner/app:1.4" });
  });

  it("keeps what was typed when inspected again, and goes back to a Dockerfile when an image is replaced by a repository", () => {
    const first = initialReview(DOCKERFILE_REPO, defaults);
    const typed = { ...first, container: { ...first.container, dockerfile: "docker/Dockerfile.prod" } };
    expect(initialReview(DOCKERFILE_REPO, defaults, typed).container.dockerfile).toBe("docker/Dockerfile.prod");
    const image = initialReview(DOCKERFILE_REPO, { ...defaults, image: "nginx:1.27" });
    const again = initialReview(DOCKERFILE_REPO, defaults, image);
    expect(again.container).toMatchObject({ method: "dockerfile", image: "" });
    // And a new reference replaces the old one without losing the account typed beside it.
    const withAccount = { ...image, container: { ...image.container, registryUsername: "ci" } };
    expect(initialReview(DOCKERFILE_REPO, { ...defaults, image: "nginx:1.28" }, withAccount).container).toMatchObject({ image: "nginx:1.28", registryUsername: "ci" });
  });

  it("is sent with its container, and without a layout or folders in shared/", () => {
    const review = { ...initialReview(DOCKERFILE_REPO, defaults), domain: "crate.example.com" };
    const body = createAppBody({ source: "/srv/app", branch: "" }, { ...review, container: { ...review.container, dockerfile: "Dockerfile.prod" } });
    expect(body).toMatchObject({ domain: "crate.example.com", source: "/srv/app", app_type: "container", container: { method: "dockerfile", dockerfile: "Dockerfile.prod" } });
    expect(body).not.toHaveProperty("layout");
    expect(body).not.toHaveProperty("persistent_paths");
  });

  it("sends no source, no branch and no installation for an image: the server refuses one given with it", () => {
    const review = { ...initialReview(DOCKERFILE_REPO, { ...defaults, image: "nginx:1.27" }), domain: "crate.example.com" };
    const body = createAppBody({ source: "nginx:1.27", branch: "main", installationId: 7 }, review);
    expect(body).not.toHaveProperty("source");
    expect(body).not.toHaveProperty("branch");
    expect(body).not.toHaveProperty("github_installation_id");
    expect(body).toMatchObject({ app_type: "container", container: { method: "image", image: "nginx:1.27" } });
  });

  it("is judged on its container's fields beside the others, and on the image only where the image is asked", () => {
    const review = { ...initialReview(DOCKERFILE_REPO, { ...defaults, image: "" }), domain: "crate.example.com" };
    // The image is the source step's: Configuration does not refuse it, the source step does.
    expect(reviewProblems(review, NOBODY)["image"]).toBeUndefined();
    const bad = { ...review, container: { ...review.container, containerPort: "70000" } };
    expect(reviewProblems(bad, NOBODY)["container_port"]).toMatch(/1 to 65535/);
    // Another type has no container to judge, whatever the draft holds.
    expect(reviewProblems({ ...bad, appType: "nextjs" }, NOBODY)["container_port"]).toBeUndefined();
  });

  it("sends a refusal of a container's field to the Configuration step, where it is fixed", () => {
    const refused = new ApiError(400, "validationerror", "API_TOKEN looks like a secret", null, { build_args: "API_TOKEN looks like a secret" });
    expect(refusalOf(refused)).toMatchObject({ step: "configure", fields: { build_args: "API_TOKEN looks like a secret" } });
  });
});

describe("the address of a first deploy (the temporary address, 4.2)", () => {
  const TEMPORARY = "shop.93-184-216-34.sslip.io";
  const defaults = { webserver: "nginx" as const, taken: new Map<number, string>() };
  const firstDeploy = { ...NOBODY, ownDomains: false, temporaryAvailable: true };
  const typed = (patch: Partial<ReviewForm> = {}): ReviewForm => ({ ...initialReview(INSPECTION, { ...defaults, temporary: TEMPORARY }), ...patch });

  it("knows a temporary address by the service that answers it, and no other", () => {
    expect(isTemporaryDomain("shop.93-184-216-34.sslip.io")).toBe(true);
    expect(isTemporaryDomain("93-184-216-34.SSLIP.IO")).toBe(true);
    expect(isTemporaryDomain("sslip.io.example.com")).toBe(false);
    expect(isTemporaryDomain("shop.example.com")).toBe(false);
  });

  it("starts on the temporary address where the server has no domain of its own yet", () => {
    expect(typed()).toMatchObject({ domain: TEMPORARY, addressMode: "temporary", ssl: true, includeWww: false });
  });

  it("starts on a domain of its own, still empty, where the server already has one", () => {
    const form = initialReview(INSPECTION, { ...defaults, temporary: TEMPORARY, ownDomains: true });
    expect(form).toMatchObject({ domain: "", addressMode: "own", temporaryDomain: TEMPORARY });
  });

  it("starts on a domain of its own where the server cannot make a temporary address", () => {
    expect(initialReview(INSPECTION, defaults)).toMatchObject({ domain: "", addressMode: "own", temporaryDomain: "" });
  });

  it("passes the address over when the temporary one is chosen and nothing else could be asked", () => {
    const ask = (review: ReviewForm, context = firstDeploy) => stepAsks("address", "code", { inspection: INSPECTION, review, context });
    expect(ask(typed())).toBe(false);
    // The operator has domains of their own: they usually want one, so it asks.
    expect(ask(typed(), { ...firstDeploy, ownDomains: true })).toBe(true);
    // They opened the step to choose their own.
    expect(ask(typed({ addressMode: "own", domain: "" }))).toBe(true);
    // Nothing to offer in its place.
    expect(ask(typed(), { ...firstDeploy, temporaryAvailable: false })).toBe(true);
  });

  it("asks again for the name when the source changes and the address was the temporary one", () => {
    const again = initialReview(INSPECTION, { ...defaults, temporary: "blog.93-184-216-34.sslip.io" }, typed());
    expect(again).toMatchObject({ domain: "blog.93-184-216-34.sslip.io", addressMode: "temporary" });
  });

  it("keeps the domain the operator typed when the source changes", () => {
    const own = typed({ addressMode: "own", domain: "shop.example.com" });
    const again = initialReview(INSPECTION, { ...defaults, temporary: "blog.93-184-216-34.sslip.io" }, own);
    expect(again).toMatchObject({ domain: "shop.example.com", addressMode: "own", temporaryDomain: "blog.93-184-216-34.sslip.io" });
  });

  it("switches between the two without losing either", () => {
    const own = withAddressMode(typed(), "own");
    expect(own).toMatchObject({ addressMode: "own", domain: "" });
    const typedOwn = { ...own, domain: "shop.example.com" };
    expect(withAddressMode(typedOwn, "temporary")).toMatchObject({ addressMode: "temporary", domain: TEMPORARY, ssl: true, includeWww: false });
    expect(withAddressMode(withAddressMode(typedOwn, "temporary"), "own").domain).toBe("shop.example.com");
  });

  it("starts on the domain a failed first deploy was for, when it was one of the operator's own", () => {
    const seeded = withDomain(typed(), "Shop.Example.com");
    expect(seeded).toMatchObject({ addressMode: "own", domain: "shop.example.com", ownDomain: "shop.example.com" });
    // The temporary address is made again from what the application is called, never asked back.
    expect(withDomain(typed(), "blog.93-184-216-34.sslip.io")).toEqual(typed());
    // And the temporary one stays one click away, as it always is.
    expect(withAddressMode(seeded, "temporary")).toMatchObject({ addressMode: "temporary", domain: TEMPORARY });
  });

  it("is sent over HTTPS without www: the certificate is tried, and the deploy does not fail on it", () => {
    const body = createAppBody({ source: "https://github.com/acme/shop.git", branch: "" }, typed({ includeWww: true }));
    expect(body).toMatchObject({ domain: TEMPORARY, ssl: true, include_www: false });
  });

  it("is judged as any domain is, and is never a DNS question", () => {
    expect(reviewProblems(typed(), NOBODY)["domain"]).toBeUndefined();
    expect(reviewProblems(typed(), { ...NOBODY, domains: new Set([TEMPORARY]) })["domain"]).toMatch(/already/);
    expect(dnsQuestion(typed())).toBe("");
    expect(dnsQuestion(typed({ addressMode: "own", domain: "Shop.Example.com" }))).toBe("shop.example.com");
  });

  it("counts the domains of its own among those deployed", () => {
    expect(hasOwnDomain(new Set(["a.93-184-216-34.sslip.io"]))).toBe(false);
    expect(hasOwnDomain(new Set(["a.93-184-216-34.sslip.io", "shop.example.com"]))).toBe(true);
    expect(hasOwnDomain(new Set())).toBe(false);
  });
});
