import { useLayoutEffect, useSyncExternalStore } from "react";
import type { RefObject } from "react";

/**
 * Where the toasts sit while a modal is open.
 *
 * A toast is drawn at the foot of the screen, above everything, and the footer of a dialog or a drawer is at the foot
 * too: on a short or a narrow screen the toast covered the very button a person was about to press, and a toast under
 * the pointer never times out, so it stayed. So a modal's frame holds a **dock**, an empty strip above its footer
 * (`<ToastDock />`), and while one is open the stack of toasts is drawn over that strip, which grows to hold it. The
 * toasts do not move in the document: they stay in the two live regions at the root, which exist before any toast does,
 * so a toast is announced exactly as it is without a modal. Only where they are drawn changes.
 *
 * Docks stack as modals do: the one registered last (the topmost modal) is where the toasts go.
 */

/** A modal's strip: the element, and how its owner gives it a height (the owner is the only one that changes it). */
export interface Dock {
  element: HTMLElement;
  setHeight: (css: string) => void;
}

type Listener = () => void;

const docks: Dock[] = [];
const listeners = new Set<Listener>();
let active: Dock | null = null;

function emit(): void {
  active = docks.at(-1) ?? null;
  for (const listener of listeners) listener();
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Tells the toasts that a modal has a strip for them.
 *
 * @param dock - The strip, in the modal's frame.
 * @returns What to call when the modal goes.
 */
export function registerToastDock(dock: Dock): () => void {
  docks.push(dock);
  emit();
  return () => {
    const at = docks.indexOf(dock);
    if (at >= 0) docks.splice(at, 1);
    emit();
  };
}

/** Space kept above and below the stack inside the strip. */
const GAP = 8;
/** What each toast behind the front one shows above it (`--peek` in app.css). */
const PEEK = 8;
/** Space between the strip's edge and the card: the padding of the modal's body, so the card lines up with its text. */
const INSET = 20;
/** What the viewport is given while it is docked, and what is taken off it when it is not. */
const PLACED = ["left", "width", "bottom", "right"] as const;

/**
 * Draws the toasts over the strip of the modal that is open, and gives the strip the height of what they show.
 *
 * @param viewport - The element that holds the toasts.
 * @returns Whether a modal's strip holds the toasts now.
 */
export function useToastDocking(viewport: RefObject<HTMLElement | null>): boolean {
  const dock = useSyncExternalStore(
    subscribe,
    () => active,
    () => null,
  );

  useLayoutEffect(() => {
    const frame = viewport.current;
    if (dock === null || frame === null) return undefined;
    // Written only when it changes: the observer below watches this very element, and a write that changed nothing must not
    // wake it again.
    const put = (property: string, value: string): void => {
      if (frame.style.getPropertyValue(property) !== value) frame.style.setProperty(property, value);
    };
    const measure = (): void => {
      const shown = [...frame.querySelectorAll<HTMLElement>(".toast:not([data-limited]):not([data-ending-style])")];
      const front = shown[0];
      // The ones behind the front one peek out above it, so the strip is a little taller for each (the stack shows two).
      dock.setHeight(
        front !== undefined && front.offsetHeight > 0 ? `${String(front.offsetHeight + 2 * GAP + Math.min(shown.length - 1, 2) * PEEK)}px` : "0px",
      );
      const box = dock.element.getBoundingClientRect();
      put("left", `${String(box.left + INSET)}px`);
      put("width", `${String(Math.max(0, box.width - 2 * INSET))}px`);
      put("bottom", `${String(document.documentElement.clientHeight - box.bottom + GAP)}px`);
      put("right", "auto");
    };
    measure();
    const popup = dock.element.closest('[role="dialog"], [role="alertdialog"]');
    const resized = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    resized?.observe(dock.element);
    if (popup !== null) resized?.observe(popup);
    // A toast arriving or leaving, and the height Base UI measures for it, show up as a change of its markup and not of
    // anything the observer above sees.
    const changed = new MutationObserver(measure);
    changed.observe(frame, { childList: true, subtree: true, attributes: true, attributeFilter: ["style", "data-limited", "data-ending-style"] });
    // The modal comes in by scaling or sliding: where its strip ends up is known when that is over.
    popup?.addEventListener("transitionend", measure);
    window.addEventListener("resize", measure);
    return () => {
      resized?.disconnect();
      changed.disconnect();
      popup?.removeEventListener("transitionend", measure);
      window.removeEventListener("resize", measure);
      dock.setHeight("");
      for (const property of PLACED) frame.style.removeProperty(property);
    };
  }, [dock, viewport]);

  return dock !== null;
}
