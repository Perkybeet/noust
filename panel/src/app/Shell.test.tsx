import { act, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { SessionInfo } from "../api/queries/auth";
import { expectNoAxeViolations } from "../test/axe";
import { renderConsole } from "../test/console";
import { ANONYMOUS, FakeEventSource, MACHINE, SESSION, fakeBackend, json, signedInRoutes } from "../test/fakes";
import { setLocale } from "./locale";
import { THEME_STORAGE_KEY } from "./theme";

async function shellAt(path: string) {
  fakeBackend(signedInRoutes());
  const harness = renderConsole(path);
  await screen.findByRole("heading", { level: 1 });
  return harness;
}

describe("the shell", () => {
  it("frames every page with landmarks, the machine strip and the page's own header", async () => {
    await shellAt("/apps");
    // Testing Library calls every <header> a banner; axe (below) checks there is only one.
    expect(screen.getByRole("group", { name: "This machine" }).closest("header")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
    expect(screen.getByRole("main")).toContainElement(screen.getByRole("heading", { level: 1, name: "Applications" }));
    const strip = screen.getByRole("group", { name: "This machine" });
    expect(await within(strip).findByText("web-01")).toBeInTheDocument();
    expect(within(strip).getByRole("meter", { name: "CPU" })).toBeInTheDocument();
    expect(document.title).toBe("Applications - web-01 - Noust");
  });

  it("has no accessibility violations", async () => {
    await shellAt("/apps");
    await within(screen.getByRole("group", { name: "This machine" })).findByText("web-01");
    await expectNoAxeViolations(document.body, { page: true });
  });

  it("keeps the machine strip current from the machine event", async () => {
    await shellAt("/");
    const strip = screen.getByRole("group", { name: "This machine" });
    await within(strip).findByText("web-01");
    act(() => {
      FakeEventSource.latest().open();
      FakeEventSource.latest().emit("machine", { ...MACHINE, hostname: "web-02", units: { running: 9, failed: 3, stopped: 2 } });
    });
    expect(await within(strip).findByText("web-02")).toBeInTheDocument();
    expect(within(strip).getByRole("link", { name: "Noust's services: 9 running, 3 failed, 2 stopped" })).toBeInTheDocument();
  });

  it("sends an anonymous visitor to sign in, remembering where they were going", async () => {
    fakeBackend({ "GET /api/auth/session": () => json(200, ANONYMOUS) });
    const { location } = renderConsole("/apps/shop.example.com/logs");
    await screen.findByRole("heading", { level: 1, name: "Sign in" });
    expect(location().pathname).toBe("/login");
    expect(location().search).toEqual({ next: "/apps/shop.example.com/logs" });
    expect(screen.queryByText("Your session expired. Sign in again to continue where you left off.")).toBeNull();
  });
});

describe("keyboard", () => {
  it("offers a skip link first that moves focus to the page", async () => {
    const { user } = await shellAt("/apps");
    await user.tab();
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("main")).toHaveFocus();
  });

  it("opens the palette with Ctrl+K, filters, and opens the page with Enter", async () => {
    const { user, location } = await shellAt("/apps");
    await user.keyboard("{Control>}k{/Control}");
    const input = await screen.findByRole("combobox", { name: "Search apps, databases, domains, servers, settings and actions" });
    await user.type(input, "datab");
    await user.keyboard("{Enter}");
    await screen.findByRole("heading", { level: 1, name: "Databases" });
    expect(location().pathname).toBe("/databases");
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Databases" })).toHaveFocus();
    });
  });

  it("lists applications in the palette and opens one", async () => {
    const { user, location } = await shellAt("/");
    await user.keyboard("{Control>}k{/Control}");
    await user.type(await screen.findByRole("combobox"), "shop");
    await screen.findByRole("option", { name: /shop\.example\.com/ });
    await user.keyboard("{Enter}");
    await screen.findByRole("heading", { level: 1, name: "shop.example.com" });
    expect(location().pathname).toBe("/apps/shop.example.com");
  });

  it("returns focus to the search button when the palette closes with Escape", async () => {
    const { user } = await shellAt("/apps");
    // The phone layout has its own search button; CSS shows one of the two.
    const trigger = screen.getAllByRole("button", { name: "Search" }).find((button) => button.hasAttribute("aria-keyshortcuts"));
    if (!trigger) throw new Error("No search trigger");
    await user.click(trigger);
    // Named: the applications page has comboboxes of its own (its filters).
    const palette = { name: "Search apps, databases, domains, servers, settings and actions" };
    await screen.findByRole("combobox", palette);
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("combobox", palette)).toBeNull();
    });
    await waitFor(() => {
      expect(trigger).toHaveFocus();
    });
  });

  it("goes to applications with g then a, and focuses the new page's heading", async () => {
    const { user, location } = await shellAt("/");
    await user.keyboard("ga");
    await screen.findByRole("heading", { level: 1, name: "Applications" });
    expect(location().pathname).toBe("/apps");
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Applications" })).toHaveFocus();
    });
  });

  it("leaves the focus in a palette opened while a page was still loading, so its Enter is heard", async () => {
    const { user, router } = await shellAt("/apps");
    await user.keyboard("{Control>}k{/Control}");
    const words = await screen.findByRole("combobox", { name: "Search apps, databases, domains, servers, settings and actions" });
    await waitFor(() => {
      expect(words).toHaveFocus();
    });
    // The page asked for before the palette was opened is drawn now, behind it.
    await act(async () => {
      await router.navigate({ to: "/activity" });
    });
    await waitFor(() => {
      expect(document.querySelector("main [data-page-title]")).toHaveTextContent("Activity");
    });
    expect(words).toHaveFocus();
    // Out of the way, the next page takes it as always.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    await act(async () => {
      await router.navigate({ to: "/apps" });
    });
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Applications" })).toHaveFocus();
    });
  });

  it("goes to the deployments of the app in view with g then d", async () => {
    const { user, location } = await shellAt("/apps/shop.example.com/logs");
    await user.keyboard("gd");
    await waitFor(() => {
      expect(location().pathname).toBe("/apps/shop.example.com/deployments");
    });
  });

  it("lists the shortcuts with ?", async () => {
    const { user } = await shellAt("/");
    await user.keyboard("?");
    const dialog = await screen.findByRole("dialog", { name: "Keyboard shortcuts" });
    expect(within(dialog).getByText("Go to applications")).toBeInTheDocument();
    expect(within(dialog).getByText("Open the command palette")).toBeInTheDocument();
  });

  it("keeps focus on a tab when moving between an app's sections", async () => {
    const { user } = await shellAt("/apps/shop.example.com");
    // The tabs come with the app's details, so that a banner above them never pushes them down.
    // The sidebar has a Logs of its own (every application's): the tab is the one among the sections.
    const sections = await screen.findByRole("navigation", { name: "Application sections" });
    await user.click(within(sections).getByRole("link", { name: "Logs" }));
    await screen.findByRole("region", { name: "Logs of shop.example.com" });
    const tab = within(screen.getByRole("navigation", { name: "Application sections" })).getByRole("link", { name: "Logs" });
    expect(tab).toHaveFocus();
    expect(tab).toHaveAttribute("aria-current", "page");
  });
});

describe("the session button", () => {
  const person = (username: string) =>
    ({
      ...SESSION,
      grant: "account",
      account: { id: 2, username, display_name: "", role: "admin", status: "active", mfa_enabled: true, passkeys: 0, backup_codes_remaining: 8, owner: false, failures_since_login: 0, created_at: 1_790_000_000 },
    }) as SessionInfo;

  it("is named by the initials it draws, so what a person says is what is read (label in name)", async () => {
    fakeBackend(signedInRoutes(person("vera")));
    renderConsole("/apps");
    const button = await screen.findByRole("button", { name: "VE: Session and preferences" });
    expect(button).toHaveTextContent("VE");
  });

  it("is named by the page's words alone when the access token is the way in and no initials are drawn", async () => {
    await shellAt("/apps");
    expect(screen.getByRole("button", { name: "Session and preferences" })).toHaveTextContent("");
  });
});

describe("preferences", () => {
  it("switches and remembers the theme", async () => {
    const { user } = await shellAt("/");
    await user.click(screen.getByRole("button", { name: "Session and preferences" }));
    const dark = await screen.findByRole("button", { name: "Dark" });
    await user.click(dark);
    expect(dark).toHaveAttribute("aria-pressed", "true");
    expect(document.documentElement.dataset["theme"]).toBe("dark");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });
});

describe("language", () => {
  it("shows the machine strip and search chrome in Spanish", async () => {
    await shellAt("/apps");
    await act(async () => {
      await setLocale("es");
    });
    expect(screen.getByRole("group", { name: "Esta máquina" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Buscar" }).length).toBeGreaterThan(0);
    await expectNoAxeViolations(document.body, { page: true });
  });

  it("shows the session popover in Spanish", async () => {
    const { user } = await shellAt("/apps");
    await act(async () => {
      await setLocale("es");
    });
    await user.click(screen.getByRole("button", { name: "Sesión y preferencias" }));
    expect(await screen.findByRole("button", { name: "Cerrar sesión" })).toBeInTheDocument();
  });

  it("shows the shortcuts dialog in Spanish", async () => {
    await shellAt("/apps");
    await act(async () => {
      await setLocale("es");
    });
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "?", bubbles: true }));
    });
    const dialog = await screen.findByRole("dialog", { name: "Atajos de teclado" });
    expect(within(dialog).getByText("Ir a aplicaciones")).toBeInTheDocument();
  });
});
