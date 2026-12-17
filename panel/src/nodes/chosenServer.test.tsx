import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { renderHook, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";

import { sessionQuery } from "../api/queries/auth";
import type { SessionInfo } from "../api/queries/auth";
import { createQueryClient } from "../app/App";
import { useCentralContainerHost, useCentralFeature, useContainerHost, useFeature } from "../features/central/features";

import { TAB_DOMAIN, appRoutes, screenWidth } from "../features/app/testRoutes";
import { SERVERS_VIEW } from "../features/fleet/testFixtures";
import { RECIPES, WORDPRESS } from "../features/new-app/testFixtures";
import type { Inspection } from "../features/new-app/wizard";
import { renderConsole } from "../test/console";
import { NODES, fakeBackend, json, onNode, signedInRoutes } from "../test/fakes";
import type { RouteHandler } from "../test/fakes";
import { hubSession, nasSession, serverSession } from "../test/nas";
import { chooseWay } from "../test/ways";
import { forgetServer } from "./lastServer";
import { ProvideNode } from "./useNode";

/**
 * A page that is about a server asks that server, never the central (item 232). `session.central.features` and
 * `session.central.deploy_here` are the central's, and `GET /api/auth/session` is never forwarded to a node, so a page that read them under
 * a node's name drew the central's machine under it: Backups > Schedules listed the NAS's own copies, and a new application on `web-2`
 * asked for no domain and sent `ssl: false`. Each case below is one place that did, with the central the owner runs (a hub in a container,
 * told to deploy on its machine's Docker) and a node that is a server like any other.
 */

beforeEach(() => {
  forgetServer();
  screenWidth(1440);
});

/** What every server answers the wizard's reads with: the node's own, reached through the central's proxy. */
const WIZARD_READS: Record<string, RouteHandler> = {
  "GET /api/config/webserver": () => json(200, { webserver: "nginx" }),
  "GET /api/apps/types": () => json(200, { types: [{ type: "nodejs", name: "Node.js", default_port: 3000 }] }),
  "GET /api/domains/dns": (call) => json(200, { domain: call.search.get("name"), expected_addresses: ["203.0.113.10"], resolved_addresses: ["203.0.113.10"], points_here: true }),
  "GET /api/recipes": () => json(200, RECIPES),
  "GET /api/recipes/wordpress": () => json(200, WORDPRESS),
  "GET /api/jobs/active": () => json(200, { jobs: [], total: 0, active: 0 }),
  "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
};

const NODEJS: Inspection = {
  app_type: "nodejs",
  detected_types: ["nodejs"],
  package_manager: "npm",
  install_command: ["npm", "ci"],
  build_command: ["npm", "run", "build"],
  start_command: "npm run start",
  default_port: 3000,
  env_keys: [],
  branch: "",
  commit: "",
};

const JOB = {
  id: "0dd5e7a1",
  type: "deploy",
  name: "Deploy storefront.example.com",
  description: "Deploying",
  status: "running",
  progress: 10,
  total_steps: 100,
  current_step: "Deploying",
  created_at: "2026-09-25T19:21:13",
  deployment_id: null,
  logs: [],
  metadata: { domain: "storefront.example.com" },
};

/** A central with two nodes, of the kind `session` says, and `web-2` answering as a server of its own. */
function fleet(session = nasSession(), node: Record<string, RouteHandler> = {}, central: Record<string, RouteHandler> = {}) {
  return fakeBackend({
    ...onNode("web-2", { ...signedInRoutes(), ...WIZARD_READS, ...node }),
    "GET /api/nodes": () => json(200, { items: NODES }),
    "GET /api/fleet/servers": () => json(200, SERVERS_VIEW),
    // After the node's: `onNode` leaves `/api/auth` alone, so its default session would be the central's if it came last.
    ...signedInRoutes(session),
    ...central,
  });
}

const accepted: RouteHandler = () => json(202, { job_id: JOB.id, status: "pending", message: "Queued", job: JOB });

type Harness = ReturnType<typeof renderConsole>;

/** The wizard's first question on a fleet: which server. web-2 is the one on screen, so Continue goes to the source. */
async function chooseTheNode(harness: Harness): Promise<void> {
  await screen.findByRole("heading", { level: 2, name: "Which server deploys it" });
  // The list of servers arrives after the question: Continue before it would take the one that is there, the central.
  const radio = await within(screen.getByRole("radiogroup", { name: "Server" })).findByRole("radio", { name: /web-2/ });
  await waitFor(() => {
    expect(radio).toBeChecked();
  });
  await harness.user.click(screen.getByRole("button", { name: "Continue" }));
}

/** Presses Continue through the steps that follow the address until the one that deploys: which of them ask something depends on the source. */
async function toDeploy(user: Harness["user"]): Promise<void> {
  for (let guard = 0; guard < 4 && screen.queryByRole("heading", { level: 2, name: "Deploy" }) === null; guard += 1) {
    const shown = screen.getAllByRole("heading", { level: 2 })[0]?.textContent;
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      expect(screen.getAllByRole("heading", { level: 2 })[0]?.textContent).not.toBe(shown);
    });
  }
  await screen.findByRole("heading", { level: 2, name: "Deploy" });
}

describe("Backups > Schedules with a node chosen", () => {
  const TASKS = [
    { key: "backup:vault.casa.example.org", kind: "backup", subject: "vault.casa.example.org", calendar: "daily", next_run: "2099-01-01 02:00:00", last_run: null, last_status: null, last_detail: "", missed: 0, problem: null },
  ];
  const BACKUP_READS = {
    "GET /api/backups": () => json(200, { backups: [], total: 0 }),
    "GET /api/backups/storage": () => json(200, { path: "/var/backups/noust", total_size: 0, total_size_human: "0 B", backup_count: 0, domains: [] }),
    "GET /api/backup-schedules": () => json(200, { schedules: [], total: 0, default_retention_count: 10 }),
    "GET /api/backup-destinations": () => json(200, { destinations: [], total: 0 }),
  };

  it("does not list the central's own tasks under the node's name: a server with timers has no tasks of Noust's to say", { timeout: 60_000 }, async () => {
    const backend = fleet(nasSession(), BACKUP_READS, { "GET /api/central/schedule": () => json(200, TASKS) });
    renderConsole("/n/web-2/backups/schedules");
    // The node's own page is drawn: its schedules were asked of it, and the page has its way to make one.
    expect((await screen.findAllByRole("button", { name: "New schedule" })).length).toBeGreaterThan(0);
    await waitFor(() => {
      expect(backend.callsTo("GET /api/nodes/web-2/api/backup-schedules").length).toBeGreaterThan(0);
    });
    expect(screen.queryByRole("list", { name: "Tasks Noust runs by itself" })).not.toBeInTheDocument();
    expect(screen.queryByText(/This machine has no timers/)).not.toBeInTheDocument();
    // `/api/central/schedule` is the central's whichever server is chosen: asking it for a node's page was the whole defect.
    expect(backend.callsTo("GET /api/central/schedule")).toHaveLength(0);
  });

  it("still lists them on the central itself, which is whose they are", { timeout: 60_000 }, async () => {
    const backend = fleet(nasSession(), {}, { ...BACKUP_READS, "GET /api/central/schedule": () => json(200, TASKS) });
    renderConsole("/backups/schedules");
    expect(await screen.findByRole("list", { name: "Tasks Noust runs by itself" })).toBeInTheDocument();
    expect(backend.callsTo("GET /api/central/schedule").length).toBeGreaterThan(0);
  });
});

describe("a new application on a node, with the central a NAS told to deploy containers", () => {
  /** What is sent for a repository on web-2: the same whatever the central is, because the body is the node's. */
  const BODY = {
    accept_root_equivalent: false,
    domain: "storefront.example.com",
    source: "https://github.com/you/storefront.git",
    app_type: "nodejs",
    port: 3001,
    webserver: "nginx",
    ssl: true,
    layout: "releases",
    include_www: false,
    memory_max_mb: null,
    cpu_quota_percent: null,
    tasks_max: null,
    env_vars: {},
    skip_database: false,
    default_backups: true,
    install_requirements: false,
  };

  async function deploy(session = nasSession()) {
    const backend = fleet(session, { "POST /api/apps/inspect": () => json(200, NODEJS), "POST /api/apps": accepted, [`GET /api/jobs/${JOB.id}`]: () => json(200, JOB) });
    const harness = renderConsole("/n/web-2/apps/new");
    const { user } = harness;
    await chooseTheNode(harness);
    await screen.findByRole("heading", { level: 1, name: "New application" });
    await user.type(await screen.findByLabelText("What to deploy"), "https://github.com/you/storefront.git");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    // The step that asks where it answers is web-2's: a domain, not the NAS's name and port.
    expect(await screen.findByLabelText("Domain")).toBeInTheDocument();
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Port of this machine")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Domain"), "storefront.example.com");
    await screen.findByText("storefront.example.com points here", {}, { timeout: 4_000 });
    await toDeploy(user);
    await user.click(screen.getByRole("button", { name: "Deploy storefront.example.com" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/nodes/web-2/api/apps")).toHaveLength(1);
    });
    return backend.callsTo("POST /api/nodes/web-2/api/apps")[0]?.body;
  }

  it("asks for a domain and sends the body every server gets: HTTPS on, a port proposed from web-2's own, the domain typed", { timeout: 90_000 }, async () => {
    expect(await deploy(nasSession())).toEqual(BODY);
  });

  it("sends that same body when the central is an ordinary server (the one that was always right)", { timeout: 90_000 }, async () => {
    expect(await deploy(serverSession())).toEqual(BODY);
  });

  it("deploys a recipe on the node with HTTPS on, as a recipe is on any server", { timeout: 90_000 }, async () => {
    const backend = fleet(nasSession(), { "POST /api/apps": accepted, [`GET /api/jobs/${JOB.id}`]: () => json(200, JOB) });
    const harness = renderConsole("/n/web-2/apps/new");
    const { user } = harness;
    await chooseTheNode(harness);
    await screen.findByRole("heading", { level: 1, name: "New application" });
    await chooseWay(user, "From a recipe");
    await user.click(await screen.findByRole("button", { name: "Use WordPress" }));
    expect(await screen.findByLabelText("Domain")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Domain"), "blog.example.com");
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/nodes/web-2/api/apps")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/nodes/web-2/api/apps")[0]?.body).toMatchObject({ domain: "blog.example.com", recipe: "wordpress", ssl: true, include_www: false });
  });

  it("asks for a domain to adopt a stack on the node, and sends it to the node", { timeout: 90_000 }, async () => {
    const PREVIEW = {
      domain: "proggest.es",
      app_name: "proggest-es",
      app_path: "/srv/proggest",
      compose_file: "docker-compose.yml",
      project: "proggest",
      project_from: "containers",
      containers: ["proggest-web-1"],
      running: true,
      source: "git@github.com:proggest/proggest.git",
      branch: "main",
      commit: "4be2c1d",
      site: null,
      site_name: null,
      ssl: true,
      port: 3000,
      headless: false,
      dry_run: " Container proggest-web-1  Running",
      changes: [],
      warnings: [],
      adopted: false,
      unit: "proggest-es",
      deployment_id: null,
    };
    // Adopting is root on the machine: the session is in sudo mode, which is the person's to give and not what is under test.
    const backend = fleet({ ...nasSession(), elevated_until: "2999-01-01T00:00:00+00:00" }, { "POST /api/apps/adopt": () => json(200, PREVIEW) });
    const harness = renderConsole("/n/web-2/apps/new");
    const { user } = harness;
    await chooseTheNode(harness);
    await screen.findByRole("heading", { level: 1, name: "New application" });
    await chooseWay(user, "Already running");
    // web-2 is a server with a web server of its own: what the stack answers on is a domain, as ever.
    await user.type(await screen.findByRole("textbox", { name: "Domain" }), "proggest.es");
    expect(screen.queryByRole("textbox", { name: "Name" })).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Directory" }), "/srv/proggest");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await waitFor(() => {
      expect(backend.callsTo("POST /api/nodes/web-2/api/apps/adopt")).toHaveLength(1);
    });
    expect(backend.callsTo("POST /api/nodes/web-2/api/apps/adopt")[0]?.body).toMatchObject({ domain: "proggest.es", path: "/srv/proggest", preview: true });
  });
});

describe("an application's page on a node, with the central a NAS told to deploy containers", () => {
  const CERT = { domain: TAB_DOMAIN, domains: [TAB_DOMAIN], days_remaining: 29, expires_on: "2026-10-24", valid_until: "2026-10-24 19:20:49+00:00 (VALID: 28 days)", auto_renew: true };
  const DOMAINS = {
    app: TAB_DOMAIN,
    domains: [{ domain: TAB_DOMAIN, kind: "primary", created_at: "2026-09-20T10:00:00+00:00" }],
    total: 1,
  };

  /** The routes web-2 answers an application's pages with: its names and its certificates, and no machine address of a NAS. */
  function nodeApp(app: Record<string, unknown> = {}): Record<string, RouteHandler> {
    return {
      ...appRoutes(app),
      "GET /api/certs": () => json(200, { certificates: [CERT], total: 1 }),
      [`GET /api/apps/${TAB_DOMAIN}/domains`]: () => json(200, DOMAINS),
      // What web-2 would say if it were asked for a machine's address, which a server with domains is not.
      [`GET /api/apps/${TAB_DOMAIN}/address`]: () => json(200, { domain: TAB_DOMAIN, kind: "port", url: "http://localhost:8081", port: 8081, proxy_hint: null }),
      [`GET /api/apps/${TAB_DOMAIN}/webhook/deliveries`]: () => json(200, { items: [], total: 0 }),
      "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
    };
  }

  function appOnTheNode(path: string, app: Record<string, unknown> = {}) {
    const backend = fleet(nasSession(), nodeApp(app));
    return { backend, harness: renderConsole(`/n/web-2/apps/${TAB_DOMAIN}${path}`) };
  }

  it("asks the node for its names and its certificates, and never for the machine's address (AppLayout)", { timeout: 60_000 }, async () => {
    // A tab with nothing of its own to ask: whatever is asked of the node's names and certificates is the frame's.
    const { backend } = appOnTheNode("/deployments");
    await screen.findByRole("heading", { level: 1, name: TAB_DOMAIN });
    await waitFor(() => {
      expect(backend.callsTo(`GET /api/nodes/web-2/api/apps/${TAB_DOMAIN}/domains`).length).toBeGreaterThan(0);
    });
    expect(backend.callsTo("GET /api/nodes/web-2/api/certs").length).toBeGreaterThan(0);
    expect(backend.callsTo(`GET /api/nodes/web-2/api/apps/${TAB_DOMAIN}/address`)).toHaveLength(0);
  });

  it("says it answers on the node's domain over HTTPS and offers to manage its domains, not a port of the NAS (Reach)", { timeout: 60_000 }, async () => {
    appOnTheNode("");
    expect(await screen.findByText(/Answers on/)).toHaveTextContent(`Answers on ${TAB_DOMAIN} over HTTPS.`);
    expect(screen.getByRole("link", { name: "Manage domains" })).toBeInTheDocument();
    expect(screen.queryByText(/on your network, without HTTPS/)).not.toBeInTheDocument();
  });

  it("draws no card to publish the application outside: ports 80 and 443 are web-2's own (AppOverview)", { timeout: 60_000 }, async () => {
    appOnTheNode("");
    // Whichever way it answers, the row that says so is drawn from the reading the card would draw from: once it has said how, the card is
    // there or it never will be (a card that waits for its reading draws a skeleton first, and a check made then proves nothing).
    await screen.findByText(/^Answers (on|at) /);
    expect(screen.queryByRole("region", { name: "Publish it outside" })).not.toBeInTheDocument();
  });

  it("reads the node's certificate and says what it has left (Health)", { timeout: 60_000 }, async () => {
    appOnTheNode("");
    expect(await screen.findByText("Certificate")).toBeInTheDocument();
  });

  it("offers Diagnose in the header's menu, which the node can do (AppActions)", { timeout: 60_000 }, async () => {
    const { harness } = appOnTheNode("");
    await screen.findByRole("heading", { level: 1, name: TAB_DOMAIN });
    await harness.user.click(await screen.findByRole("button", { name: "More actions" }));
    expect(await screen.findByRole("menuitem", { name: "Diagnose" })).toBeInTheDocument();
  });

  it("offers the way to see why a stopped application stopped (AppBanner)", { timeout: 60_000 }, async () => {
    appOnTheNode("", { status: "failed", active: false });
    expect(await screen.findByRole("link", { name: "See why" })).toHaveAttribute("href", `/n/web-2/apps/${TAB_DOMAIN}/diagnose`);
  });

  it("is, on the central itself, still the NAS's page: its address is a port of the machine", { timeout: 60_000 }, async () => {
    const backend = fakeBackend({
      ...appRoutes(),
      ...signedInRoutes(nasSession()),
      [`GET /api/apps/${TAB_DOMAIN}/address`]: () => json(200, { domain: TAB_DOMAIN, url: "http://localhost:8081", port: 8081, proxy_hint: null }),
      [`GET /api/apps/${TAB_DOMAIN}/webhook/deliveries`]: () => json(200, { items: [], total: 0 }),
      "GET /api/deployments": () => json(200, { items: [], total: 0, next_before_id: null }),
      "GET /api/nodes": () => json(200, { items: NODES }),
    });
    renderConsole(`/apps/${TAB_DOMAIN}`);
    expect(await screen.findByText(/on your network, without HTTPS/)).toBeInTheDocument();
    expect(backend.callsTo(`GET /api/apps/${TAB_DOMAIN}/address`).length).toBeGreaterThan(0);
    expect(backend.callsTo(`GET /api/apps/${TAB_DOMAIN}/domains`)).toHaveLength(0);
  });
});

describe("the two questions a page can ask of the server", () => {
  /** What the five hooks answer for a central of this kind with this server chosen, once the session is read. */
  async function ask(session: SessionInfo, node: string | null) {
    fakeBackend({ "GET /api/auth/session": () => json(200, session) });
    const client = createQueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <ProvideNode node={node}>{children}</ProvideNode>
      </QueryClientProvider>
    );
    const { result } = renderHook(
      () => ({
        read: useQuery(sessionQuery()).data !== undefined,
        host: useContainerHost(),
        domains: useFeature("domains"),
        diagnosis: useFeature("application_diagnosis"),
        deployHere: useFeature("deploy_here"),
        centralHost: useCentralContainerHost(),
        centralDomains: useCentralFeature("domains"),
      }),
      { wrapper },
    );
    await waitFor(() => {
      expect(result.current.read).toBe(true);
    });
    return result.current;
  }

  it("is the central's own table for the central itself: a NAS that deploys containers has no domains and no diagnosis", async () => {
    expect(await ask(nasSession(), null)).toMatchObject({ host: true, domains: false, diagnosis: false, deployHere: true, centralHost: true, centralDomains: false });
  });

  it("is everything but the central's own machine for a node: web-2 has domains and says for itself what it cannot do", async () => {
    expect(await ask(nasSession(), "web-2")).toMatchObject({ host: false, domains: true, diagnosis: true, deployHere: false });
  });

  it("leaves the central's answer to the hooks that name the central, whichever server is chosen", async () => {
    expect(await ask(nasSession(), "web-2")).toMatchObject({ centralHost: true, centralDomains: false });
    // A hub that was not told to deploy offers nothing of its own (its table is off), and web-2 still has domains and a diagnosis.
    expect(await ask(hubSession(), "web-2")).toMatchObject({ host: false, domains: true, diagnosis: true, centralHost: false, centralDomains: false });
    expect(await ask(hubSession(), null)).toMatchObject({ host: false, domains: false, diagnosis: false, centralDomains: false });
  });

  it("is the same on a central that is an ordinary server, chosen or not", async () => {
    expect(await ask(serverSession(), null)).toMatchObject({ host: false, domains: true, diagnosis: true, deployHere: false });
    expect(await ask(serverSession(), "web-2")).toMatchObject({ host: false, domains: true, diagnosis: true, deployHere: false });
  });
});

describe("what is about the central itself, asked by name, with a node on screen", () => {
  it("does not offer a hub that cannot deploy as a place for the application, with web-2 chosen (ServerStep)", { timeout: 60_000 }, async () => {
    fleet(hubSession());
    renderConsole("/n/web-2/apps/new");
    const group = await screen.findByRole("radiogroup", { name: "Server" });
    // The servers arrive after the question; web-2 is the one on screen and the central, which deploys nothing, is not among them.
    expect(await within(group).findByRole("radio", { name: /web-2/ })).toBeChecked();
    expect(within(group).queryByRole("radio", { name: /nas-casa/ })).not.toBeInTheDocument();
  });

  it("does not count a hub that cannot deploy among the servers of the fleet (the selector)", { timeout: 60_000 }, async () => {
    fleet(hubSession());
    const { user } = renderConsole("/n/web-2/server");
    await user.click(await screen.findByRole("button", { name: /^Server: web-2/ }));
    expect(await screen.findByText("The fleet at once: 2 servers")).toBeInTheDocument();
  });
});
