/**
 * The new-app wizard's logic, apart from any page: what the operator pointed at, the form the
 * inspection proposes, what is wrong with it, and the request it becomes. Pure, so every rule
 * is tested without rendering a step.
 */

import { isApiError } from "../../api/client";
import type { BodyOf, ResponseOf } from "../../api/client";
import { getLocale } from "../../app/locale";
import { translate } from "../../i18n";
import type { Locale, PlainKey } from "../../i18n";
import { typeName } from "../apps/data";
import { draftOf, parseLimits } from "../app/settings/limits";
import type { LimitsDraft } from "../app/settings/limits";
import { domainProblem, normalizeDomain } from "../domains/names";
import { containerBody, containerProblems, emptyDraft } from "../container/model";
import type { ContainerDraft } from "../container/model";
import { askedHowItRuns, keepsType, nothingRuns, startedWithWay } from "./howItRuns";
import { FIRST_MACHINE_PORT, nameProblem } from "./machineAddress";
import { generateSecret } from "./secrets";

export type Inspection = ResponseOf<"/api/apps/inspect", "post">;
export type EnvKey = Inspection["env_keys"][number];
export type CreateAppBody = BodyOf<"/api/apps", "post">;
export type AppTypeOption = ResponseOf<"/api/apps/types", "get">["types"][number];
export type PlatformProposal = NonNullable<Inspection["platform_proposal"]>;
/** What `POST /api/compose/analyze` says of a Docker Compose document typed in. */
export type ComposeAnalysis = ResponseOf<"/api/compose/analyze", "post">;

// ---------------------------------------------------------------------------------------
// The steps

/**
 * Where an application starts from: code (a repository, a directory, a GitHub App repository),
 * a recipe, or another server's export. It decides which steps there are.
 */
export type StartKind = "code" | "recipe" | "import";

/**
 * Every step the wizard can show, in no particular order: `WIZARD_STEPS` orders them per start.
 *
 * Adding a step (a "Server" step that chooses which server of the fleet deploys it, say): add
 * its id here, its label to `STEP_LABELS` (and `newApp.steps` in both catalogs), its place in
 * each `WIZARD_STEPS` list, the fields it owns to `FIELD_STEP` when it validates any, and its
 * case in NewAppWizard's `stepView`, which says its title, its content and what it still needs.
 */
export type Step = "server" | "source" | "address" | "configure" | "variables" | "database" | "setup" | "deploy";

export const WIZARD_STEPS: Readonly<Record<StartKind, readonly Step[]>> = {
  code: ["source", "address", "configure", "variables", "deploy"],
  // A recipe brings its own source, type, commands and settings: what is left for the operator
  // is where it answers and the few variables it asks for, one step with its own Deploy (a
  // recipe from the gallery to a first build in three clicks, checklist M-19).
  recipe: ["source", "setup", "deploy"],
  // An export brings its own type and settings too: nothing to configure.
  import: ["source", "address", "variables", "deploy"],
};

export const STEP_LABELS: Readonly<Record<Step, PlainKey>> = {
  // Only on a fleet, first: which server deploys it (ServerStep.tsx).
  server: "fleet.newApp.step",
  source: "newApp.steps.source",
  address: "newApp.steps.address",
  configure: "newApp.steps.configure",
  variables: "newApp.steps.variables",
  // Only for a recipe: its domain and its variables, on one step.
  setup: "newApp.steps.setup",
  // Only for code, when an engine runs here: a database for it (databases/wizard/DatabaseStep.tsx).
  database: "databases.wizard.step",
  deploy: "newApp.steps.deploy",
};

/** The step after `step` for a start (or in `order`, the steps shown), or null on the last one. */
export function nextStep(kind: StartKind, step: Step, order: readonly Step[] = WIZARD_STEPS[kind]): Step | null {
  return order[order.indexOf(step) + 1] ?? null;
}

/** The step before `step` for a start (or in `order`, the steps shown), or null on the first one. */
export function previousStep(kind: StartKind, step: Step, order: readonly Step[] = WIZARD_STEPS[kind]): Step | null {
  const at = order.indexOf(step);
  return at > 0 ? (order[at - 1] ?? null) : null;
}

/**
 * Which step asks for a field of the review's errors (`reviewProblems`, `recipeProblems`,
 * `importProblems`, or a refusal's), by its name or its prefix. A recipe asks for all of its
 * fields on the one step.
 */
export function stepOfField(field: string, kind: StartKind = "code"): Step {
  if (kind === "recipe") return "setup";
  if (field === "domain" || field === "includeWww" || field === "ssl" || field === "source") return "address";
  if (field.startsWith("env:") || field.startsWith("env-name:") || field.startsWith("secret:")) return "variables";
  return "configure";
}

/** The errors that belong to one step, in the order they were found. */
export function errorsOf(errors: Readonly<Record<string, string>>, step: Step, kind: StartKind = "code"): [string, string][] {
  return Object.entries(errors).filter(([field]) => stepOfField(field, kind) === step);
}

// ---------------------------------------------------------------------------------------
// Steps with nothing to ask

/** What `stepAsks` reads: what was inspected, what the operator reviewed, and the machine's own. */
export interface AskContext {
  inspection: Inspection | null;
  review: ReviewForm | null;
  context: ReviewContext;
}

/**
 * The variables that name a database for the Database step to answer: the one `noust db` writes
 * (`DATABASE_URL`, `REDIS_URL`) and the Laravel and Rails set. A project that names none is not
 * asked whether it wants one: it can still be given one from its Database tab.
 */
const DATABASE_VARIABLES: ReadonlySet<string> = new Set(["DATABASE_URL", "REDIS_URL", "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"]);

/**
 * Whether a step of the wizard has anything to ask, for an application started from code. A
 * step that has nothing to ask is passed over by Continue and Back (the stepper still lists it,
 * done, and opens it on request): a public repository is then three presses from the source to
 * the build (Inspect, Continue, Deploy), where Coolify's is four, instead of five (checklist
 * M-12). What is passed over is what was detected, in full, and the Deploy step says so.
 *
 * The source, the address and the deploy always ask. Configuration asks when the type was not
 * detected, or more than one was, or another platform's configuration proposes settings, or
 * something in it needs a fix. Variables ask when one is required and still has no value.
 * The database asks only when the project names one. Before anything was inspected, everything
 * asks: nothing is passed over on a guess. A recipe's and an export's steps are all asked.
 * Where nothing in the source can run on this machine the exception is the other way: only the source and the
 * step that says what is missing ask, and what comes after them is not listed, because it cannot be reached.
 */
export function stepAsks(step: Step, kind: StartKind, { inspection, review, context }: AskContext): boolean {
  if (kind !== "code") return true;
  if (inspection === null || review === null) return true;
  // Nothing in the source can run on this machine: the step that says what is missing is the only one after the source, with no
  // address to ask for something that cannot run, no variables and no deploy to reach. Listing them would call an address nobody
  // was asked "done", and Back would lead to a step that was passed over; the one way on is to change what is deployed.
  if (nothingRuns(inspection)) return step === "source" || step === "configure";
  // The address asks, unless there is nothing to ask: no domain of the operator's own is in use
  // here (so they have not shown they want one), a temporary address is available, and it is the
  // one chosen. The deploy summary says so and opens the step on "Change".
  if (step === "address") return !(review.addressMode === "temporary" && context.temporaryAvailable === true && context.ownDomains !== true);
  if (step !== "configure" && step !== "variables" && step !== "database") return true;
  const errors = reviewProblems(review, context);
  switch (step) {
    case "configure":
      return (
        inspection.detected_types.length !== 1 ||
        // It can run directly on the server or in a container: that is a choice, and it is made here.
        askedHowItRuns(inspection) ||
        // Nothing in it can run on this machine: that is said here, and there is no way forward from it.
        nothingRuns(inspection) ||
        // This server cannot deploy it as it is: what to do first is said on this step.
        inspection.compatible === false ||
        // A container is built and run the way its section says (Dockerfile or Railpack, port,
        // volumes, build arguments): there is always something to look at.
        review.appType === "container" ||
        (inspection.platform_proposal ?? null) !== null ||
        errorsOf(errors, "configure").length > 0
      );
    case "variables":
      return errorsOf(errors, "variables").length > 0;
    case "database":
      return review.env.some((row) => DATABASE_VARIABLES.has(row.name.trim()));
  }
}

/** A list of names as the language joins them: "Node.js and Vite", "Node.js y Vite". */
export function joinList(items: readonly string[], locale: Locale = getLocale()): string {
  return new Intl.ListFormat(locale, { style: "long", type: "conjunction" }).format(items);
}

// ---------------------------------------------------------------------------------------
// The source

export type SourceKind = "github" | "git" | "archive" | "local" | "upload" | "unknown";

/**
 * `github:owner/repo`: a repository this server's GitHub App reaches, the spelling the
 * repository picker and `noust create --source` share (noust.validators.source).
 */
const GITHUB_SHORTHAND = /^github:[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\/[A-Za-z0-9._-]{1,100}$/;

/**
 * What a source looks like, for the hint under the field. The server decides for real
 * (`validate_source`); this only tells the operator what Noust will do with it.
 */
export function sourceKind(value: string): SourceKind {
  const source = value.trim();
  if (source === "") return "unknown";
  if (GITHUB_SHORTHAND.test(source)) return "github";
  // An archive uploaded from the browser: the server extracted it, and this is its address.
  if (/^upload:[0-9a-f]{32}$/.test(source)) return "upload";
  if (source.startsWith("/") || source.startsWith("~/") || source.startsWith("./") || source.startsWith("../")) return "local";
  if (/^(?:https?|ftp):\/\/\S+\.(?:zip|tar\.gz|tgz|tar\.bz2|tar\.xz|tar)(?:\?\S*)?$/i.test(source)) return "archive";
  if (/^(?:https?|ssh|git):\/\/\S+$/i.test(source) || /^[\w.-]+@[\w.-]+:\S+$/.test(source)) return "git";
  return "unknown";
}

/**
 * What a person typed in the one box that starts an application. `start` is the beginning of an address that
 * the letters so far do not make one yet (`h`, `https:/`, `git@host`): it is not words to look for, and not a
 * source to read either, so the page keeps what it showed before the first letter.
 */
export type EntryKind = "empty" | "start" | "source" | "image" | "search";

/** A repository host written without its scheme (`github.com/you/app`): the address of a source all the same. */
const BARE_HOST = /^(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)\/\S+$/i;

/** The ways an address that is typed by hand begins: what `sourceKind` takes for a git source or a link. */
const ADDRESS_SCHEMES = ["https://", "http://", "ssh://", "git://", "git@"] as const;

/** `user@host` and `user@host:`, the scp-like address of git before the path that makes it one. */
const SCP_START = /^[\w.-]+@[\w.-]*:?$/;

/**
 * Whether what is typed could still become the address of a source, as it is typed letter by letter: a prefix of
 * `https://`, `http://`, `ssh://`, `git://` or `git@`, or a `user@host` on its way to its colon. A repository
 * host written without its scheme (`github.com/you`) is not: `code` is a recipe somebody looks for, and the
 * letters of a host are words until the slash. Said of text that is not yet an address, so it is not asked of
 * what is one.
 */
export function isAddressStart(value: string): boolean {
  const text = value.trim().toLowerCase();
  if (text === "" || /\s/.test(text)) return false;
  if (ADDRESS_SCHEMES.some((scheme) => scheme.startsWith(text))) return true;
  return SCP_START.test(text);
}

/** An image reference: an optional registry, a path, a tag or a digest; lower case, as registries have it. */
const IMAGE_REF = /^(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::\d+)?\/)?(?:[a-z0-9]+(?:[._-][a-z0-9]+)*\/)*[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[\w][\w.-]{0,127})?(?:@sha256:[a-f0-9]{64})?$/;

/**
 * What the one box holds: an address or a path of code (`source`), an image of a registry (`image`), or words to
 * look for in the catalog (`search`). Noust decides the way from what was typed, so the person does not have to
 * know which of four doors their thing is behind (owner item 99). The server decides again; this only picks
 * what is shown. A name with a slash and no scheme (`owner/app`) is an image, as Docker reads it; a lone word
 * (`redis`) is a search, because it is far likelier to be looked for than to be a Docker Hub image to deploy.
 * The beginning of an address (`isAddressStart`) is neither: typed letter by letter, an address would
 * otherwise show the catalog for `h` and take it away at `https://g`.
 */
export function classifyEntry(value: string): EntryKind {
  const text = value.trim();
  if (text === "") return "empty";
  if (sourceKind(text) !== "unknown" || BARE_HOST.test(text)) return "source";
  if (isAddressStart(text)) return "start";
  if (/\s/.test(text)) return "search";
  const hasPath = text.includes("/");
  const hasTag = /^[^/:]+:[\w][\w.-]*$/.test(text);
  if ((hasPath || hasTag) && IMAGE_REF.test(text)) return "image";
  return "search";
}

/** A source typed without its scheme, as the one box takes it: `github.com/you/app` is `https://github.com/you/app`. */
export function withScheme(value: string): string {
  const text = value.trim();
  return BARE_HOST.test(text) ? `https://${text}` : text;
}

export { shortSource } from "./shortSource";

export const SOURCE_WORDS: Record<SourceKind, PlainKey> = {
  github: "newApp.source.kinds.github",
  git: "newApp.source.kinds.git",
  archive: "newApp.source.kinds.archive",
  local: "newApp.source.kinds.local",
  upload: "newApp.source.kinds.upload",
  unknown: "newApp.source.kinds.unknown",
};

export interface SourceForm {
  source: string;
  branch: string;
  /**
   * The GitHub App installation that reaches the repository, as the repository picker listed
   * it. Only a repository chosen there has one; a typed source never does.
   */
  installationId?: number;
}

/** Whether two sources would be inspected, and deployed, the same way. */
export function sameSource(a: SourceForm, b: SourceForm): boolean {
  return a.source.trim() === b.source.trim() && a.branch.trim() === b.branch.trim() && a.installationId === b.installationId;
}

export type InspectBody = BodyOf<"/api/apps/inspect", "post">;

/** The request `POST /api/apps/inspect` takes for a source. */
export function inspectBody(form: SourceForm): InspectBody {
  const branch = form.branch.trim();
  return {
    source: form.source.trim(),
    ...(branch !== "" && sourceKind(form.source) !== "local" ? { branch } : {}),
    ...(form.installationId !== undefined ? { github_installation_id: form.installationId } : {}),
  };
}

export type SourceErrors = Partial<Record<"source" | "branch", string>>;

/**
 * What is wrong with a source as it is written. `throughCentral` is a server of the fleet, driven from its central: it refuses a
 * folder of its own to whoever is not in its own console, so the step says it before anything is asked.
 */
export function sourceProblems(form: SourceForm, throughCentral = false): SourceErrors {
  const errors: SourceErrors = {};
  const locale = getLocale();
  if (form.source.trim() === "") errors.source = translate(locale, "newApp.validation.sourceEmpty");
  else if (sourceKind(form.source) === "unknown") errors.source = translate(locale, "newApp.validation.sourceUnknown");
  else if (throughCentral && sourceKind(form.source) === "local") errors.source = translate(locale, "newApp.validation.folderThroughCentral");
  if (form.branch.trim() !== "" && !/^[\w./-]+$/.test(form.branch.trim())) {
    errors.branch = translate(locale, "newApp.validation.branch");
  }
  return errors;
}

/**
 * What the Review step starts from when detection found nothing the operator wants: no type,
 * no commands, no variables. The type is then chosen by hand, and its deployer decides the
 * rest when it runs.
 */
export function manualInspection(source: SourceForm): Inspection {
  return {
    app_type: "",
    detected_types: [],
    package_manager: null,
    install_command: [],
    build_command: [],
    start_command: "",
    default_port: 3000,
    env_keys: [],
    branch: source.branch.trim(),
    commit: "",
  };
}

/**
 * What the Review step starts from for an image in a registry: there is no repository to read,
 * so nothing is inspected. The type is the one that runs an image, and everything the form asks
 * about it (the port, the volumes, the registry account) is the container section's, which the
 * operator fills in.
 */
export function imageInspection(): Inspection {
  return {
    app_type: "container",
    detected_types: ["container"],
    package_manager: null,
    install_command: [],
    build_command: [],
    start_command: "",
    // The port on this machine, not the image's: 8080 is the console's own on a default
    // install, which the server refuses to hand to an application, so every image would have
    // started its first deploy with a refusal. 3000 is where the server itself starts looking.
    default_port: 3000,
    env_keys: [],
    branch: "",
    commit: "",
    compatible: null,
    verdict: null,
    suggestion: null,
  };
}

/** A variable whose name says it holds a secret: marked so the Variables step masks it. */
const SECRET_NAME = /PASSWORD|SECRET|TOKEN|KEY/i;

/** The address variables a Coolify template reads: the domain gives their value. */
const ADDRESS_VARIABLE = /^SERVICE_(URL|FQDN)_[A-Z0-9_]+$/;

/** The host port a service publishes (`8080:80/tcp`), or null when Docker picks it or it publishes none. */
function publishedPort(publishes: readonly string[]): number | null {
  for (const entry of publishes) {
    const match = /^(\d+):/.exec(entry);
    if (match?.[1] !== undefined) return Number(match[1]);
  }
  return null;
}

/**
 * What the Review step starts from for a Compose document typed in: nothing to fetch or read,
 * the analysis has already said what it is. The type is Docker Compose, the variables are the
 * ones the document reads (the ones it cannot run without marked as required), and the port is
 * the first a service publishes.
 */
export function composeInspection(analysis: ComposeAnalysis, made: Readonly<Record<string, string>> = {}): Inspection {
  const port = analysis.services.map((service) => publishedPort(service.publishes)).find((value) => value !== null) ?? 8080;
  return {
    app_type: "docker-compose",
    detected_types: ["docker-compose"],
    package_manager: null,
    install_command: [],
    build_command: [],
    start_command: "",
    default_port: port,
    env_keys: analysis.variables.map((variable) => {
      const value = made[variable.name] ?? variable.default;
      return {
        name: variable.name,
        ...(value !== null && value !== undefined ? { default: value } : {}),
        // A value made for it (a generated secret) or one the domain gives it needs no asking.
        required: variable.required && made[variable.name] === undefined && !ADDRESS_VARIABLE.test(variable.name),
        secret: SECRET_NAME.test(variable.name),
      };
    }),
    branch: "",
    commit: "",
    compatible: null,
    verdict: null,
    suggestion: null,
  };
}

// ---------------------------------------------------------------------------------------
// The review

export { typeName };

/**
 * Every type the operator can choose, the detected ones first in the order the registry
 * matched them, then the rest as the API ordered them (alphabetical, `auto` last). The first
 * is what Noust would deploy as.
 */
export function typeOptions(types: readonly AppTypeOption[], detected: readonly string[]): { value: string; label: string; hint?: string }[] {
  const rest = types.filter((entry) => !detected.includes(entry.type));
  return [
    ...detected.map((type, index) => ({
      value: type,
      label: typeName(types, type),
      hint: translate(getLocale(), index === 0 ? "newApp.review.typeDetected" : "newApp.review.typeAlso"),
    })),
    ...rest.map((entry) => ({ value: entry.type, label: entry.name })),
  ];
}

/** Types that run no process of their own, so they have no port. */
export function hasPort(type: string): boolean {
  return type !== "static";
}

export interface EnvRow {
  /** Stable across edits, for React keys and error names. */
  id: string;
  name: string;
  value: string;
  secret: boolean;
  required: boolean;
  /** Declared in .env.example: its name is fixed, only its value is edited. */
  declared: boolean;
  /** The value .env.example gave it, if any. */
  example: string | null;
  /**
   * Proposed by another platform's configuration (`platform_proposal`) rather than declared in
   * .env.example; `generated` when that platform generates it, so one was generated here.
   */
  proposed?: { generated: boolean; note: string | null };
}

export type Layout = "releases" | "inplace";
export type WebServer = "nginx" | "apache";

export interface PathRow {
  /** Stable across edits, for React keys and error names. */
  id: string;
  value: string;
}

/**
 * Where an application answers: a temporary address made of this server's own (so there is
 * something to open before any DNS), or a domain of the operator's.
 */
export type AddressMode = "temporary" | "own";

/** The address of a form that has one of each, which is what `withAddressMode` switches. */
export interface AddressChoice {
  /** The domain it will be created on: the temporary name in temporary mode, the typed one otherwise. */
  domain: string;
  addressMode: AddressMode;
  /** The temporary name this application would get; empty where the server cannot make one. */
  temporaryDomain: string;
  /** What was typed as a domain of its own, kept while the temporary address is chosen. */
  ownDomain: string;
  /** Also answer on www.<domain>, as a redirect to it. Only offered where that means anything. */
  includeWww: boolean;
  ssl: boolean;
}

/**
 * Switches the address between the temporary name and the operator's own domain, losing neither:
 * what was typed waits while the other is chosen. The temporary name is never served on www and is
 * always tried over HTTPS (the certificate may be refused; the deploy does not fail on it).
 */
export function withAddressMode<T extends AddressChoice>(form: T, mode: AddressMode): T {
  if (mode === form.addressMode) return form;
  if (mode === "temporary") {
    return { ...form, addressMode: "temporary", ownDomain: form.domain, domain: form.temporaryDomain, includeWww: false, ssl: true };
  }
  return { ...form, addressMode: "own", domain: form.ownDomain };
}

/**
 * Starts the address on a domain the operator had already given: the one a first deploy that failed was for, which
 * "Try again" brings back. A temporary address is made again from what the application is called, so it is not
 * brought back, and the temporary choice stays where `withAddressMode` keeps it.
 */
export function withDomain<T extends AddressChoice>(form: T, domain: string): T {
  const name = normalizeDomain(domain);
  if (name === "" || isTemporaryDomain(name)) return form;
  return { ...form, addressMode: "own", domain: name, ownDomain: name };
}

/**
 * Where an application starts answering. Where there is no domain of the operator's yet, on a
 * temporary address: there is something to open before any DNS. Where there is, on their own
 * (empty), because they usually want one. Asked again for another source or recipe, the temporary
 * name is made anew from it (it is made of what the application is called) and a domain the
 * operator typed stays.
 */
export function initialAddress(
  defaults: { temporary?: string | null | undefined; ownDomains?: boolean | undefined },
  previous?: AddressChoice | null,
): AddressChoice {
  const temporary = defaults.temporary ?? "";
  if (previous === null || previous === undefined) {
    const useTemporary = temporary !== "" && defaults.ownDomains !== true;
    return { domain: useTemporary ? temporary : "", addressMode: useTemporary ? "temporary" : "own", temporaryDomain: temporary, ownDomain: "", includeWww: false, ssl: true };
  }
  if (previous.addressMode === "temporary") {
    const still = temporary !== "";
    return { ...previous, addressMode: still ? "temporary" : "own", domain: still ? temporary : previous.ownDomain, temporaryDomain: temporary };
  }
  return { ...previous, temporaryDomain: temporary };
}

/** The service that answers a temporary address, the one `noust` makes names of. */
const TEMPORARY_SUFFIX = ".sslip.io";

/** Whether a name is a temporary address (`shop.203-0-113-10.sslip.io`) and not a domain of the operator's. */
export function isTemporaryDomain(domain: string): boolean {
  return normalizeDomain(domain).endsWith(TEMPORARY_SUFFIX);
}

/** Whether any of the domains already deployed is the operator's own and not a temporary address. */
export function hasOwnDomain(domains: ReadonlySet<string>): boolean {
  for (const domain of domains) if (!isTemporaryDomain(domain)) return true;
  return false;
}

/** The domain whose DNS is worth asking about: the one typed, never a temporary name (the service answers it). */
export function dnsQuestion(form: Pick<AddressChoice, "domain" | "addressMode">): string {
  return form.addressMode === "temporary" ? "" : normalizeDomain(form.domain);
}

export interface ReviewForm extends AddressChoice {
  appType: string;
  webserver: WebServer;
  port: string;
  layout: Layout;
  /** Releases only: paths kept in shared/ and linked into every release. */
  persistentPaths: PathRow[];
  limits: LimitsDraft;
  env: EnvRow[];
  /**
   * How a container application is built and run: only read when `appType` is `container`, kept
   * while the operator tries another type so nothing typed is lost.
   */
  container: ContainerDraft;
  /**
   * Whether what another platform's configuration proposes (`platform_proposal`) is filled in
   * when there is one. On until the operator turns it off.
   */
  useProposal: boolean;
}

/**
 * Whether "Also serve www" would do anything for this domain: `should_include_www` on the
 * server folds it to false for a subdomain or a name that already is `www.*`, and offering a
 * toggle that a deploy would silently ignore is worse than not offering it.
 */
export function canIncludeWww(domain: string): boolean {
  const parts = normalizeDomain(domain).split(".");
  return parts.length === 2 && parts[0] !== "www";
}

export function envRowsFrom(keys: readonly EnvKey[]): EnvRow[] {
  return keys.map((key) => ({
    id: `declared:${key.name}`,
    name: key.name,
    value: key.default ?? "",
    secret: key.secret,
    required: key.required,
    declared: true,
    example: key.default ?? null,
  }));
}

/**
 * The port to propose: the type's own default, or the first one after it no app on this
 * machine has taken. Proposing a port another app holds would only earn an error.
 */
export function proposedPort(preferred: number, taken: ReadonlyMap<number, string>): number {
  let port = preferred;
  while (taken.has(port) && port < 65535) port += 1;
  return port;
}

/**
 * The container section of a review: an image's when the application starts from one (the
 * reference given on the source step), what was typed before otherwise, and a Dockerfile's
 * when what was typed before was an image and the source is a repository now.
 */
function containerOf(image: string | undefined, previous: ContainerDraft | undefined): ContainerDraft {
  if (image !== undefined) return { ...(previous?.method === "image" ? previous : emptyDraft("image")), method: "image", image };
  if (previous === undefined) return emptyDraft("dockerfile");
  return previous.method === "image" ? { ...previous, method: "dockerfile", image: "" } : previous;
}

/**
 * The form an inspection proposes. When the operator inspects again (another branch, a fixed
 * repository), what they already typed is kept: the domain, the choices, and the value of
 * every variable that is still declared. Nothing is asked twice.
 */
export function initialReview(
  inspection: Inspection,
  defaults: {
    webserver: WebServer;
    taken: ReadonlyMap<number, string>;
    image?: string;
    /** The temporary address this application would get; absent where the server cannot make one. */
    temporary?: string | null | undefined;
    /** The server already runs an application on a domain of the operator's own. */
    ownDomains?: boolean;
    /** This central deploys on its machine's Docker: the port is one of the machine's, from the first one a NAS leaves free. */
    containerHost?: boolean;
  },
  previous?: ReviewForm | null,
): ReviewForm {
  const env = envRowsFrom(inspection.env_keys);
  const container = containerOf(defaults.image, previous?.container);
  if (!previous) {
    const form: ReviewForm = {
      appType: inspection.app_type,
      ...initialAddress(defaults),
      webserver: defaults.webserver,
      port: String(proposedPort(defaults.containerHost === true ? FIRST_MACHINE_PORT : inspection.default_port, defaults.taken)),
      layout: "releases",
      persistentPaths: [],
      limits: draftOf({}),
      env,
      container,
      useProposal: true,
    };
    return withProposal(startedWithWay(form, inspection), inspection, defaults.taken, true);
  }
  const typed = new Map(previous.env.map((row) => [row.name, row]));
  const kept = env.map((row) => {
    const before = typed.get(row.name);
    return before ? { ...row, value: before.value } : row;
  });
  const extra = previous.env.filter((row) => !row.declared && !env.some((declared) => declared.name === row.name));
  const proposed = previous.env.filter((row) => row.proposed !== undefined);
  const sameType = keepsType(inspection, previous.appType);
  const rebuilt: ReviewForm = {
    ...previous,
    ...initialAddress(defaults, previous),
    appType: sameType ? previous.appType : inspection.app_type,
    env: [...kept, ...proposed, ...extra],
    container,
  };
  // A type that is no longer one of this inspection's starts again from what it proposes.
  const again = sameType ? rebuilt : startedWithWay(rebuilt, inspection);
  // A proposal is used on the new inspection as the operator left it on the previous one.
  return withProposal(again, inspection, defaults.taken, previous.useProposal);
}

// ---------------------------------------------------------------------------------------
// Another platform's configuration

const PLATFORM_NAMES: Readonly<Record<string, string>> = {
  vercel: "Vercel",
  railway: "Railway",
  render: "Render",
  heroku: "Heroku",
};

/** A platform's own name (a product name, never translated). */
export function platformName(platform: string): string {
  return PLATFORM_NAMES[platform] ?? platform;
}

/** The id of a row a proposal added, so turning the proposal off finds exactly those. */
const PROPOSED = "proposed:";

/** The port a proposal asks for, moved to the next free one when another app has it. */
function proposalPort(proposal: PlatformProposal, taken: ReadonlyMap<number, string>): string | null {
  return proposal.port !== null && proposal.port !== undefined ? String(proposedPort(proposal.port, taken)) : null;
}

/**
 * Fills in, or takes back out, what another platform's configuration proposes: its type, its
 * port, its variables (the ones .env.example does not already declare; a variable the platform
 * generates gets a random value here), and its persistent paths. Commands and the health check
 * are not part of the form: Noust runs the type's own commands, and the health check is sent as
 * the proposal says it (`createAppBody`). Taking it out keeps whatever the operator changed
 * since.
 */
export function withProposal(form: ReviewForm, inspection: Inspection, taken: ReadonlyMap<number, string>, on: boolean): ReviewForm {
  const proposal = inspection.platform_proposal ?? null;
  const typed = new Map(form.env.filter((row) => row.proposed !== undefined).map((row) => [row.name, row.value]));
  const env = form.env.filter((row) => row.proposed === undefined);
  const persistentPaths = form.persistentPaths.filter((row) => !row.id.startsWith(PROPOSED));
  if (proposal === null) return { ...form, env, persistentPaths, useProposal: on };

  const port = proposalPort(proposal, taken);
  const detectedPort = String(proposedPort(inspection.default_port, taken));
  const proposedType = proposal.app_type ?? null;
  if (!on) {
    return {
      ...form,
      env,
      persistentPaths,
      useProposal: false,
      port: port !== null && form.port === port ? detectedPort : form.port,
      appType: proposedType !== null && form.appType === proposedType ? inspection.app_type : form.appType,
    };
  }

  const declared = new Set(env.map((row) => row.name));
  const added: EnvRow[] = (proposal.env ?? [])
    .filter((variable) => !declared.has(variable.name))
    .map((variable) => {
      const given = variable.value ?? null;
      return {
        id: `${PROPOSED}${variable.name}`,
        name: variable.name,
        value: typed.get(variable.name) ?? given ?? (variable.generated ? generateSecret() : ""),
        secret: variable.secret || variable.generated,
        required: variable.required && !variable.generated,
        declared: true,
        example: given,
        proposed: { generated: variable.generated, note: variable.note ?? null },
      };
    });
  const kept = new Set(persistentPaths.map((row) => row.value.trim()));
  const paths = (proposal.persistent_paths ?? []).filter((value) => !kept.has(value)).map((value) => ({ id: `${PROPOSED}${value}`, value }));
  return {
    ...form,
    useProposal: true,
    appType: proposedType ?? form.appType,
    port: port ?? form.port,
    env: [...env.filter((row) => row.declared), ...added, ...env.filter((row) => !row.declared)],
    persistentPaths: [...persistentPaths, ...paths],
  };
}

/**
 * What is wrong with a domain for a new application, or null: not a domain the server takes,
 * or one already deployed here. The same check for every way of starting an application.
 */
export function domainError(value: string, deployed: ReadonlySet<string>, byName = false): string | null {
  // Where there is no domain (a central that deploys on its machine's Docker) the application has a name, which is not an address.
  if (byName) return nameProblem(value, deployed);
  const domain = normalizeDomain(value);
  const bad = domainProblem(domain);
  if (bad !== null) return bad;
  if (deployed.has(domain)) return translate(getLocale(), "newApp.validation.domainTaken", { domain });
  return null;
}

export interface ReviewContext {
  /** Domains already deployed on this machine. */
  domains: ReadonlySet<string>;
  /** One of them is a domain of the operator's own (not a temporary address). */
  ownDomains?: boolean;
  /** This server can make a temporary address for the application. */
  temporaryAvailable?: boolean;
  /** Ports already taken by an app, and by which. */
  ports: ReadonlyMap<number, string>;
  /** CPUs of this machine, for the CPU quota's upper bound; null while unknown. */
  cores: number | null;
  /** This central deploys on its machine's Docker: the application has a name and a port, not a domain. */
  containerHost?: boolean;
}

export type ReviewErrors = Record<string, string>;

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** Field name of a variable's value in ReviewErrors. */
export function envField(row: Pick<EnvRow, "id">): string {
  return `env:${row.id}`;
}

/** Field name of an added variable's name in ReviewErrors. */
export function envNameField(row: Pick<EnvRow, "id">): string {
  return `env-name:${row.id}`;
}

/** Field name of a persistent path in ReviewErrors. */
export function pathField(row: Pick<PathRow, "id">): string {
  return `path:${row.id}`;
}

/** Field name of a resource limit in ReviewErrors. */
export function limitField(name: keyof LimitsDraft): string {
  return `limit:${name}`;
}

/**
 * A persistent path from the operator, or why the deployer would refuse it - the same check
 * `noust.core.appdir.releases.persistent_path` runs when the deploy links `shared/`, run here
 * first so a typo is caught before the build rather than after.
 */
export function persistentPathProblem(raw: string): string | null {
  const value = raw.trim();
  if (value === "") return translate(getLocale(), "newApp.validation.pathEmpty");
  if (value.startsWith("/") || value.split("/").some((part) => part === "..")) {
    return translate(getLocale(), "newApp.validation.pathRelative");
  }
  return null;
}

/** The port the operator typed, or why it is not one the server will take. */
export function portProblem(value: string, taken: ReadonlyMap<number, string>): string | null {
  const text = value.trim();
  const locale = getLocale();
  if (!/^\d+$/.test(text)) return translate(locale, "newApp.validation.portNumber");
  const port = Number(text);
  if (port < 1 || port > 65535) return translate(locale, "newApp.validation.portRange");
  if (port < 1024 && port !== 80 && port !== 443) return translate(locale, "newApp.validation.portReserved");
  const owner = taken.get(port);
  if (owner !== undefined) return translate(locale, "newApp.validation.portTaken", { port: text, owner });
  return null;
}

export function reviewProblems(form: ReviewForm, context: ReviewContext): ReviewErrors {
  const errors: ReviewErrors = {};
  const locale = getLocale();
  if (form.appType === "") errors["appType"] = translate(locale, "newApp.validation.appType");
  const domain = domainError(form.domain, context.domains, context.containerHost === true);
  if (domain !== null) errors["domain"] = domain;

  if (hasPort(form.appType)) {
    const port = portProblem(form.port, context.ports);
    if (port !== null) errors["port"] = port;
  }

  const names = new Set<string>();
  for (const row of form.env) {
    const name = row.name.trim();
    if (!row.declared) {
      if (name === "" && row.value === "") continue;
      if (!ENV_NAME.test(name)) {
        errors[envNameField(row)] = translate(locale, "newApp.validation.envName");
        continue;
      }
    }
    if (names.has(name)) errors[envNameField(row)] = translate(locale, "newApp.validation.envTwice", { name });
    names.add(name);
    if (row.required && row.value.trim() === "") {
      errors[envField(row)] = translate(locale, row.proposed !== undefined ? "newApp.validation.envRequiredProposal" : "newApp.validation.envRequired");
    }
  }

  if (form.layout === "releases") {
    const paths = new Set<string>();
    for (const row of form.persistentPaths) {
      const value = row.value.trim();
      if (value === "") continue;
      const problem = persistentPathProblem(value);
      if (problem !== null) {
        errors[pathField(row)] = problem;
        continue;
      }
      if (paths.has(value)) {
        errors[pathField(row)] = translate(locale, "newApp.validation.pathTwice", { path: value });
        continue;
      }
      paths.add(value);
    }
  }

  const limitErrors = parseLimits(form.limits, context.cores).errors;
  for (const name of Object.keys(limitErrors) as (keyof LimitsDraft)[]) {
    const message = limitErrors[name];
    if (message !== undefined) errors[limitField(name)] = message;
  }

  if (form.appType === "container") {
    // The image was asked on the source step, where it is checked.
    for (const [name, message] of Object.entries(containerProblems(form.container, { withImage: false }))) {
      if (message !== undefined) errors[name] = message;
    }
  }

  return errors;
}

/** The fields of `POST /api/apps` that carry the health check, as its refusals name them. */
export const HEALTH_FIELDS = ["health_path", "health_expect", "health_timeout"] as const;

/** The health check a proposal asks for, as `POST /api/apps` takes it: only what it says. */
function proposalHealth(proposal: PlatformProposal): Pick<CreateAppBody, "health_path" | "health_timeout"> {
  const path = proposal.health_path ?? null;
  const timeout = proposal.health_timeout ?? null;
  return { ...(path !== null ? { health_path: path } : {}), ...(timeout !== null ? { health_timeout: timeout } : {}) };
}

/**
 * The request `POST /api/apps` takes, from what the operator reviewed. The health check
 * another platform's configuration proposes goes with it while that proposal is used, so the
 * first deploy is already gated on it.
 */
export function createAppBody(
  source: SourceForm,
  form: ReviewForm,
  proposal: PlatformProposal | null = null,
  options: { composeDocument?: string; containerHost?: boolean } = {},
): CreateAppBody {
  const env: Record<string, string> = {};
  for (const row of form.env) {
    const name = row.name.trim();
    if (name === "") continue;
    env[name] = row.value;
  }
  const branch = source.branch.trim();
  // A container application keeps its data in volumes and every release is an image: the
  // layout and the folders kept in shared/ are not its to choose.
  const container = form.appType === "container";
  const pulled = container && form.container.method === "image";
  const paths = !container && form.layout === "releases" ? form.persistentPaths.map((row) => row.value.trim()).filter((value) => value !== "") : [];
  const limits = parseLimits(form.limits, null).values;
  const document = options.composeDocument;
  if (document !== undefined) {
    // A Coolify template reads its own address: the domain the operator chose is its value.
    const domain = normalizeDomain(form.domain);
    for (const match of document.matchAll(/\$\{(SERVICE_(URL|FQDN)_[A-Z0-9_]+)/g)) {
      const name = match[1];
      if (name !== undefined && (env[name] ?? "") === "") env[name] = match[2] === "URL" ? `https://${domain}` : domain;
    }
  }
  return {
    accept_root_equivalent: false,
    domain: normalizeDomain(form.domain),
    // An image from a registry, and a Compose document, are their own source: the server
    // refuses a source given with either.
    ...(pulled || document !== undefined ? {} : { source: source.source.trim() }),
    ...(!pulled && document === undefined && branch !== "" && sourceKind(source.source) !== "local" ? { branch } : {}),
    ...(!pulled && document === undefined && source.installationId !== undefined ? { github_installation_id: source.installationId } : {}),
    ...(document !== undefined ? { compose_document: document } : {}),
    app_type: form.appType,
    ...(hasPort(form.appType) ? { port: Number(form.port.trim()) } : {}),
    webserver: form.webserver,
    // No site and no certificate where there is no web server of Noust's: nothing to ask HTTPS or a www name of.
    ssl: options.containerHost === true ? false : form.ssl,
    ...(container ? {} : { layout: form.layout }),
    include_www: options.containerHost !== true && form.addressMode === "own" && form.includeWww && canIncludeWww(form.domain),
    ...(paths.length > 0 ? { persistent_paths: paths } : {}),
    ...(container ? { container: containerBody(form.container) } : {}),
    memory_max_mb: limits.memory_max_mb,
    cpu_quota_percent: limits.cpu_quota_percent,
    tasks_max: limits.tasks_max,
    ...(form.useProposal && proposal !== null ? proposalHealth(proposal) : {}),
    env_vars: env,
    skip_database: false,
    default_backups: true,
    install_requirements: false,
  };
}

// ---------------------------------------------------------------------------------------
// Refusals

export interface Refusal {
  /** The step the operator has to go back to. */
  step: Step;
  /** Messages per field of that step. Empty when the refusal is about no field in particular. */
  fields: Record<string, string>;
}

/** Fields of the request, by the step that asks for them. */
const SOURCE_FIELDS = new Set(["source", "branch", "github_installation_id"]);
const REVIEW_FIELDS: Readonly<Record<string, string>> = {
  domain: "domain",
  port: "port",
  app_type: "appType",
  webserver: "webserver",
  ssl: "ssl",
  layout: "layout",
  include_www: "includeWww",
  persistent_paths: "persistentPaths",
  memory_max_mb: limitField("memory"),
  cpu_quota_percent: limitField("cpu"),
  tasks_max: limitField("tasks"),
};

/**
 * Where a refusal of `POST /api/apps` sends the operator: to the step holding the fields a 422
 * names (the first of them), to the address for a clash or a bad domain, to the configuration
 * for a port the machine refuses, to the source when the source is the problem. Anything else
 * stays on the Deploy step.
 */
export function refusalOf(error: unknown): Refusal | null {
  if (!isApiError(error)) return null;
  if (error.fields !== null) {
    const source: Record<string, string> = {};
    const review: Record<string, string> = {};
    for (const [name, message] of Object.entries(error.fields)) {
      // The installation is part of the chosen repository, so its complaint is the source's.
      if (SOURCE_FIELDS.has(name)) source[name === "github_installation_id" ? "source" : name] = message;
      else review[REVIEW_FIELDS[name] ?? name] = message;
    }
    if (Object.keys(source).length > 0) return { step: "source", fields: source };
    const first = Object.keys(review)[0];
    return { step: first === undefined ? "deploy" : stepOfField(first), fields: review };
  }
  if (error.status === 409 || error.error === "domainerror") return { step: "address", fields: { domain: error.detail } };
  if (error.error === "porterror") return { step: "configure", fields: { port: error.detail } };
  if (error.error === "sourceerror") return { step: "source", fields: { source: error.detail } };
  return null;
}
