import { useLayoutEffect, useRef } from "react";

import { registerToastDock } from "./toastDock";

/**
 * The strip of a modal where the toasts are drawn while it is open (see `toastDock.ts`): empty and with no height until a
 * toast arrives, then as tall as the front toast, above the footer, so no toast covers a button of the modal. Put it
 * between the body and the footer of a dialog's or a drawer's frame.
 */
export function ToastDock() {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = ref.current;
    if (element === null) return undefined;
    return registerToastDock({
      element,
      setHeight: (css) => {
        if (element.style.height !== css) element.style.height = css;
      },
    });
  }, []);
  return <div ref={ref} aria-hidden="true" data-toast-dock="" className="h-0 shrink-0 transition-[height] duration-(--duration-fast) ease-(--ease-standard)" />;
}
