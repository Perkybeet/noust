//
// The notes of the recipes, as the console draws them. The recipes of the server are data
// (`src/noust/recipes/<name>.yaml`) whose notes the command line and the console read alike. A note that tells the
// operator to run `noust env show` for what the console shows on a page is, where the console draws it (`NoteText`),
// that page; this holds every note of every recipe to it, so a new recipe cannot bring the command back to the screen.

import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

// Read at run time and not named in the import: the project that checks these scripts has no JSX, and a literal path would bring
// the console's whole module graph into it.
const CONSOLE_MODULE = "../src/features/new-app/recipe.ts";
const loaded = /** @type {unknown} */ (await import(/* @vite-ignore */ CONSOLE_MODULE));
if (typeof loaded !== "object" || loaded === null || !("noteParts" in loaded) || typeof loaded.noteParts !== "function") {
  throw new Error(`${CONSOLE_MODULE} no longer says how a note is drawn`);
}
const noteParts = /** @type {(note: string) => { kind: string; text?: string }[]} */ (loaded.noteParts);

const panel = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const RECIPES = path.resolve(panel, "..", "src", "noust", "recipes");

/**
 * The notes of a recipe as written: the quoted strings of the list that follows `notes:`, which is all its schema allows there.
 *
 * @param {string} source
 * @returns {string[]}
 */
function notesOf(source) {
  const start = source.search(/^notes:\s*$/m);
  if (start === -1) return [];
  const notes = [];
  for (const line of source.slice(start).split("\n").slice(1)) {
    const item = /^ {2}- "(.*)"\s*$/.exec(line);
    if (item === null) {
      if (/^\S/.test(line)) break;
      continue;
    }
    notes.push((item[1] ?? "").replaceAll('\\"', '"'));
  }
  return notes;
}

describe("the notes of the recipes, as the console draws them", () => {
  const files = readdirSync(RECIPES).filter((name) => name.endsWith(".yaml"));

  it("has the recipes to read", () => {
    expect(files.length).toBeGreaterThan(100);
  });

  it("leaves no command that prints the variables, and no flag of it, in any text a note draws", () => {
    const left = [];
    let handled = 0;
    for (const name of files) {
      for (const note of notesOf(readFileSync(path.join(RECIPES, name), "utf8"))) {
        const rendered = note.replaceAll("{{ domain }}", "shop.example.com").replaceAll("{{ url }}", "https://shop.example.com");
        const parts = noteParts(rendered);
        if (parts.some((part) => part.kind === "variables" || part.kind === "secretsHidden")) handled += 1;
        for (const part of parts) {
          if (part.kind === "text" && /noust env show|--unmask/.test(part.text ?? "")) left.push(`${name}: ${(part.text ?? "").slice(0, 120)}`);
        }
      }
    }
    expect(handled, "the notes that sent the operator to the terminal for the variables").toBeGreaterThan(200);
    expect(left).toEqual([]);
  });
});
