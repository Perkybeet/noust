import { RouterProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { act, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { setLocale } from "../../app/locale";
import { NoteText } from "./NoteText";

afterEach(async () => {
  await act(() => setLocale("en"));
});

/** The note as the console draws it, under a router: the page it leads to is a link, which needs one. */
async function drawn(note: string) {
  const root = createRootRoute();
  const page = createRoute({
    getParentRoute: () => root,
    path: "$",
    component: () => (
      <main>
        <p data-testid="note">
          <NoteText note={note} />
        </p>
      </main>
    ),
  });
  const router = createRouter({ routeTree: root.addChildren([page]), history: createMemoryHistory({ initialEntries: ["/"] }) });
  render(<RouterProvider router={router} />);
  return screen.findByTestId("note");
}

describe("a recipe's note, once the application exists", () => {
  it("leads to the application's variables where it says to run the command, and keeps the rest of the sentence", async () => {
    const note = await drawn("Sign in as admin with the password in ADMIN_PASSWORD (noust env show shop.example.com --unmask). The files are in the volume dufs-data.");

    expect(within(note).getByRole("link", { name: "Variables" })).toHaveAttribute("href", "/apps/shop.example.com/environment");
    expect(note).toHaveTextContent("Sign in as admin with the password in ADMIN_PASSWORD (see it in Variables). The files are in the volume dufs-data.");
    expect(note).not.toHaveTextContent("noust env show");
    expect(note).not.toHaveTextContent("--unmask");
  });

  it("says the flag's sentence as the page does, with no flag in it", async () => {
    const note = await drawn("Settings that Noust generated are in this application's environment (noust env show shop.example.com); secrets are masked there, and --unmask shows them.");

    expect(note).toHaveTextContent("Settings that Noust generated are in this application's environment (see it in Variables); secrets are hidden there until you show them.");
    expect(note).not.toHaveTextContent("--unmask");
  });

  it("says it in Spanish, in the console's words around the recipe's own", async () => {
    await act(() => setLocale("es"));
    const note = await drawn("The password is in ADMIN_PASSWORD (noust env show shop.example.com --unmask).");

    expect(within(note).getByRole("link", { name: "Variables" })).toHaveAttribute("href", "/apps/shop.example.com/environment");
    expect(note).toHaveTextContent("(míralo en Variables)");
  });

  it("names the page without a link while the domain is still a placeholder", async () => {
    const note = await drawn("Keep it (noust env show <domain> --unmask).");

    expect(within(note).queryByRole("link")).not.toBeInTheDocument();
    expect(note).toHaveTextContent("Keep it (see it in Variables).");
  });
});
