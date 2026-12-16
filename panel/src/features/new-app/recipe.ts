/**
 * Starting from a recipe: the form (where it answers, and the values the operator sets over
 * the recipe's own), what is wrong with it, and the `POST /api/apps` it becomes. Pure, like
 * wizard.ts.
 */

import type { Recipe, RecipeVariableInfo } from "../../api/queries/recipes";
import { translate } from "../../i18n";
import { getLocale } from "../../app/locale";
import { normalizeDomain } from "../domains/names";
import { canIncludeWww, domainError, initialAddress } from "./wizard";
import type { AddressChoice, CreateAppBody } from "./wizard";

/** What the form reads of a recipe: its variables, as `GET /api/recipes/{name}` lists them. */
export interface WithVariables {
  variables: readonly RecipeVariableInfo[];
  /** The SQL engines it can run on, its own first; empty or absent when it offers no choice. */
  database_choices?: readonly string[] | undefined;
}

export interface RecipeForm extends AddressChoice {
  /** Values over the recipe's own, by variable; empty keeps the recipe's. Generated ones are not here. */
  env: Record<string, string>;
  /** Schedule the daily backups a recipe starts with (kept 7 days, 30 days, tested by restoring). */
  defaultBackups: boolean;
  /** Install the runtime, tools and database engines the server lacks before the install starts. */
  installRequirements: boolean;
  /** The SQL engine to run it on, among the ones the recipe offers; empty keeps the recipe's own. */
  database: string;
  /** The operator knows a recipe that is root on the server by design (it mounts the Docker socket) is that: asked before it is installed. */
  acceptRoot: boolean;
}

/**
 * The variables the operator may set: the ones the recipe asks for at install (`input`), which
 * are the ones it has a default for and the ones it cannot run without. Everything else is the
 * deployment's, a provisioned service's or Noust's to generate.
 */
export function editableVariables(recipe: WithVariables): string[] {
  return recipe.variables.filter((variable) => variable.input).map((variable) => variable.name);
}

/** The variables Noust gives a value when it deploys: secrets, database credentials, the address. */
export function generatedVariables(recipe: WithVariables): string[] {
  return recipe.variables.filter((variable) => !variable.input).map((variable) => variable.name);
}

/**
 * The variables the deploy cannot go ahead without: the ones the recipe has no value for and
 * asks the operator for. The server refuses an install without them, naming every one; asking
 * first puts each beside its own field.
 */
export function requiredVariables(recipe: WithVariables): string[] {
  return recipe.variables.filter((variable) => variable.input && variable.required).map((variable) => variable.name);
}

/** One variable of a recipe by name, for its description, default and whether it is a secret. */
export function variableNamed(recipe: WithVariables, name: string): RecipeVariableInfo | undefined {
  return recipe.variables.find((variable) => variable.name === name);
}

/**
 * The form a recipe starts from. Choosing another recipe keeps where it answers (the domain the
 * operator typed, www, HTTPS) and the values of the variables both recipes set. A temporary address
 * is made of the recipe's name, so it is made again for the next.
 */
export function initialRecipeForm(
  recipe: WithVariables,
  previous?: RecipeForm | null,
  address: { temporary?: string | null | undefined; ownDomains?: boolean | undefined } = {},
): RecipeForm {
  const env: Record<string, string> = {};
  for (const name of editableVariables(recipe)) env[name] = previous?.env[name] ?? "";
  return {
    ...initialAddress(address, previous),
    env,
    defaultBackups: previous?.defaultBackups ?? true,
    // What the server lacks is another recipe's business: never carried to the next one.
    installRequirements: false,
    // Never carried to the next recipe either: each root-equivalent one is confirmed on its own.
    acceptRoot: false,
    // A choice the next recipe also offers is kept; any other is not.
    database: previous !== null && previous !== undefined && (recipe.database_choices ?? []).includes(previous.database) ? previous.database : "",
  };
}

/** The field name of a recipe variable in the form's errors. */
export function recipeVariableField(name: string): string {
  return `env:${name}`;
}

/**
 * What is wrong with a recipe's form: the domain, then each required variable that has no value,
 * each on its own field so the step can point at it.
 */
export function recipeProblems(form: RecipeForm, deployed: ReadonlySet<string>, required: readonly string[] = [], rootEquivalent = false, byName = false): Record<string, string> {
  const errors: Record<string, string> = {};
  const domain = domainError(form.domain, deployed, byName);
  if (domain !== null) errors["domain"] = domain;
  for (const name of required) {
    if ((form.env[name] ?? "").trim() === "") errors[recipeVariableField(name)] = translate(getLocale(), "newApp.recipes.envRequired");
  }
  if (rootEquivalent && !form.acceptRoot) errors["acceptRoot"] = translate(getLocale(), "newApp.recipes.rootRequired");
  return errors;
}

/**
 * The request `POST /api/apps` takes for a recipe: no source and the type left on auto, both
 * come with the recipe (the server refuses either given with one), and only the values the
 * operator actually set, applied over the recipe's.
 */
export function recipeBody(recipe: Pick<Recipe, "name">, form: RecipeForm): CreateAppBody {
  const env: Record<string, string> = {};
  for (const [name, value] of Object.entries(form.env)) {
    if (value.trim() !== "") env[name] = value;
  }
  return {
    domain: normalizeDomain(form.domain),
    recipe: recipe.name,
    app_type: "auto",
    webserver: "nginx",
    ssl: form.ssl,
    include_www: form.addressMode === "own" && form.includeWww && canIncludeWww(form.domain),
    env_vars: env,
    skip_database: false,
    default_backups: form.defaultBackups,
    install_requirements: form.installRequirements,
    // A recipe that is root on the server by design is confirmed in the form; the server asks again (sudo mode,
    // the permission) and refuses without it, with the command that confirms.
    accept_root_equivalent: form.acceptRoot,
    ...(form.database !== "" ? { recipe_database: form.database } : {}),
  };
}

export type NotePart =
  | { kind: "text"; text: string }
  | { kind: "link"; href: string }
  /** `noust env show <domain>`, which the console does with the application's Variables page. */
  | { kind: "variables"; domain: string }
  /** "secrets are masked there, and --unmask shows them": the flag is the terminal's, and the console shows them from the page. */
  | { kind: "secretsHidden" };

/** An http(s) URL inside a sentence, up to the first space; trailing punctuation is the sentence's. */
const URL_IN_TEXT = /https?:\/\/[^\s<>"'`]+/g;

/**
 * The two phrases of a recipe's notes that send the operator to the terminal for what the console does: the command that
 * prints the variables (with the domain after it, and `--unmask` when it asks for the secrets in clear), and the sentence
 * that says what its flag does. A note is the recipe's own text, written once for the command line and the console, so
 * the console says its own way where it has one.
 */
const CONSOLE_WAYS = /noust env show ([^\s)]*[^\s).,;:])(?: --unmask)?|secrets are masked there, and --unmask shows them/g;

function withConsoleWays(text: string): NotePart[] {
  const parts: NotePart[] = [];
  let last = 0;
  for (const match of text.matchAll(CONSOLE_WAYS)) {
    if (match.index > last) parts.push({ kind: "text", text: text.slice(last, match.index) });
    parts.push(match[1] === undefined ? { kind: "secretsHidden" } : { kind: "variables", domain: match[1] });
    last = match.index + match[0].length;
  }
  if (last < text.length) parts.push({ kind: "text", text: text.slice(last) });
  return parts;
}

/**
 * A recipe's note as text and links: every http(s) URL in it becomes a link, the command that prints the application's
 * variables becomes the console's way to them, and everything else stays text. The note is the server's; nothing in it is
 * ever read as markup.
 */
export function noteParts(note: string): NotePart[] {
  const parts: NotePart[] = [];
  const text = (from: number, to: number): void => {
    if (to > from) parts.push(...withConsoleWays(note.slice(from, to)));
  };
  let last = 0;
  for (const match of note.matchAll(URL_IN_TEXT)) {
    let href = match[0];
    // "Open https://x.example.com/setup." ends the sentence, not the address.
    while (/[.,;:!?)\]]$/.test(href)) href = href.slice(0, -1);
    if (href.length <= "https://".length) continue;
    text(last, match.index);
    parts.push({ kind: "link", href });
    last = match.index + href.length;
  }
  text(last, note.length);
  return parts;
}
