import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, vi } from "vitest";

import { resetApiHooks } from "../api/client";
import { resetLocale } from "../app/locale";
import { cancelElevation } from "../features/auth/elevation";
import { resetPanelStore } from "../features/overview/panelStore";
import { loadCatalog } from "../i18n/catalogs";
import { FakeEventSource, FakeWebSocket } from "./fakes";

// How long findBy and waitFor look before they say something is missing. The first second is what a
// fast machine needs; a page that is read in steps, and the first test of a file that has to load
// the route's code, take longer on a CI runner and several times longer on a loaded one, and it
// was one file after another that asked for five (two still do). It costs nothing when what is
// waited for arrives: the wait ends when it does, and only a test that is wrong waits the five.
configure({ asyncUtilTimeout: 5_000 });

// Every file starts in English, on <html> too, whatever the machine's browser languages.
resetLocale("en");
// The build fetches a namespace when a page needs it; a test should not have to know which. English
// is here whole before the first line of a test, and a language a test switches to is brought up to
// it (app/locale.ts), so `t()` is as synchronous for whoever writes one as it ever was. The tests of
// the loading itself (i18n/*.test.ts, routes/namespaces.test.tsx) start from a cold catalog on purpose.
await loadCatalog("en");

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  // Module-level state a test may leave behind: a pending "Confirm it's you", cookies, the
  // stored theme and language, the fakes' registries.
  cancelElevation();
  resetApiHooks();
  // The panels of Home a test arranged are in memory as well as in the storage cleared below.
  resetPanelStore();
  for (const cookie of document.cookie.split(";")) {
    const name = cookie.split("=")[0]?.trim();
    if (name) document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  }
  window.localStorage.clear();
  delete document.documentElement.dataset["theme"];
  // Component tests read English: a test that switches to Spanish does not leak into the next.
  resetLocale("en");
  FakeEventSource.instances = [];
  FakeWebSocket.instances = [];
});

// jsdom implements ResizeObserver not at all and matchMedia only since 31; Base UI, uPlot and the
// log viewer read them. Plain functions, not mocks, so that restoreMocks between tests cannot
// strip them.
const noop = (): void => undefined;

// A list of media queries without the deprecated addListener and removeListener: no library the
// console loads calls them, and a stub that declares them is flagged by no-deprecated.
type MediaQueryStub = Omit<MediaQueryList, "addListener" | "removeListener">;

// Always installed, over jsdom's own: since 31 jsdom answers a query for real, against a 1024 by 768
// window, so every page of a test drew at a desktop width. The tests are written for no query
// matching (a phone's cards, a menu always in view, motion allowed), and the ones that need a
// query to match say so by stubbing matchMedia themselves.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  configurable: true,
  value: (query: string): MediaQueryStub => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: noop,
    removeEventListener: noop,
    dispatchEvent: () => false,
  }),
});

// The router restores scroll positions; jsdom has no layout to scroll.
Object.defineProperty(window, "scrollTo", { writable: true, value: noop });

if (typeof Element.prototype.scrollIntoView !== "function") {
  Object.defineProperty(Element.prototype, "scrollIntoView", { writable: true, value: noop });
}

class ResizeObserverStub {
  observe = noop;
  unobserve = noop;
  disconnect = noop;
}
if (typeof window.ResizeObserver !== "function") {
  Object.defineProperty(window, "ResizeObserver", { writable: true, value: ResizeObserverStub });
}
