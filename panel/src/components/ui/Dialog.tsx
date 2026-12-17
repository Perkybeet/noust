import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { X } from "lucide-react";
import { useId, useRef } from "react";
import type { ComponentType, ReactElement, ReactNode, RefObject } from "react";

import { useT } from "../../i18n";
import { cx } from "../../lib/cx";
import { ResetPrimary } from "./demotePrimary";
import { IconButton } from "./IconButton";
import { useNeedsScrollFocus } from "./scrollable";
import { ToastDock } from "./ToastDock";

export type DialogSize = "sm" | "md" | "lg" | "xl";

/**
 * sm 440 for a question (a confirmation, "Confirm it's you"), md 560 for a form of up to six
 * fields, lg 720 for two columns or steps; xl 1280 is for looking at something closely (a
 * chart enlarged), never for a form.
 */
const WIDTHS: Record<DialogSize, string> = {
  sm: "sm:max-w-dialog-sm",
  md: "sm:max-w-dialog-md",
  lg: "sm:max-w-dialog-lg",
  xl: "sm:max-w-dialog-xl",
};

export const BACKDROP =
  "fixed inset-0 z-backdrop bg-backdrop transition-opacity duration-(--duration-enter) ease-(--ease-enter) " +
  "data-starting-style:opacity-0 data-ending-style:opacity-0 data-ending-style:duration-(--duration-fast) data-ending-style:ease-(--ease-exit)";

/**
 * Where a modal sits: centred on a phone, a little below the top on anything wider, so it reads
 * as over the page rather than in it. The popup's height cap below is the space this leaves.
 */
export const MODAL_VIEWPORT = "fixed inset-0 z-overlay flex items-center justify-center p-4 sm:items-start sm:pt-[12dvh]";

// The cap is the viewport less the offset above the popup and the 16px margin below it, so the
// footer (the dialog's actions) is always on screen and the body scrolls instead.
export const MODAL_POPUP =
  "elev-seated relative flex max-h-[calc(100dvh-2rem)] w-full flex-col overflow-hidden rounded-wall border border-border-strong bg-surface text-fg outline-none sm:max-h-[calc(88dvh-1rem)] " +
  "transition-[opacity,scale] duration-(--duration-enter) ease-(--ease-enter) " +
  "data-starting-style:scale-[0.98] data-starting-style:opacity-0 data-ending-style:scale-[0.98] data-ending-style:opacity-0 " +
  "data-ending-style:duration-(--duration-fast) data-ending-style:ease-(--ease-exit)";

export interface DialogProps {
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  /** Buttons, right-aligned; the primary action goes last. */
  footer?: ReactNode;
  /** The element that opens the dialog. Omit it and control `open` instead. */
  trigger?: ReactElement<Record<string, unknown>>;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  size?: DialogSize;
  /** Element to focus on open; defaults to the first focusable element. */
  initialFocus?: RefObject<HTMLElement | null>;
}

/**
 * The dialog's body: the part that scrolls when the dialog is taller than the screen. When it
 * scrolls and holds nothing focusable (a long read-only report), it takes focus itself, named
 * by the dialog's title, so a keyboard can scroll it.
 */
function DialogBody({ children, titleId }: { children: ReactNode; titleId: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const scrolls = useNeedsScrollFocus(ref);
  return (
    <div
      ref={ref}
      {...(scrolls ? { tabIndex: 0, role: "region", "aria-labelledby": titleId } : {})}
      className="min-h-0 flex-1 overflow-y-auto px-5 py-4 scroll-thin scroll-stable focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus"
    >
      {children}
    </div>
  );
}

/** Shared frame of Dialog and ConfirmDialog: header, scrolling body, footer bar. */
export function DialogFrame({
  title,
  description,
  children,
  footer,
  Title,
  Description,
  close,
}: {
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  Title: ComponentType<{ id?: string; className?: string; children?: ReactNode }>;
  Description: ComponentType<{ className?: string; children?: ReactNode }>;
  close?: ReactNode;
}) {
  const titleId = useId();
  return (
    <ResetPrimary>
      <header className="flex shrink-0 items-start gap-4 px-5 pt-5 pb-1">
        <div className="min-w-0 flex-1">
          <Title id={titleId} className="display text-24 text-fg">
            {title}
          </Title>
          {description !== undefined ? (
            <Description className="mt-1 text-14 text-pretty text-fg-muted">{description}</Description>
          ) : null}
        </div>
        {close}
      </header>
      {children !== undefined ? <DialogBody titleId={titleId}>{children}</DialogBody> : <div className="h-4 shrink-0" />}
      <ToastDock />
      {footer !== undefined ? (
        <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border bg-bg-sunken px-5 py-3">
          {footer}
        </footer>
      ) : null}
    </ResetPrimary>
  );
}

/** A modal task that must be finished or dismissed before returning to the page. */
export function Dialog({
  title,
  description,
  children,
  footer,
  trigger,
  open,
  defaultOpen,
  onOpenChange,
  size = "md",
  initialFocus,
}: DialogProps) {
  const t = useT();
  return (
    <BaseDialog.Root
      {...(open !== undefined ? { open } : {})}
      {...(defaultOpen !== undefined ? { defaultOpen } : {})}
      {...(onOpenChange ? { onOpenChange: (next: boolean) => onOpenChange(next) } : {})}
    >
      {trigger !== undefined ? <BaseDialog.Trigger render={trigger} /> : null}
      <BaseDialog.Portal>
        <BaseDialog.Backdrop className={BACKDROP} />
        <BaseDialog.Viewport className={MODAL_VIEWPORT}>
          <BaseDialog.Popup
            {...(initialFocus ? { initialFocus } : {})}
            className={cx(MODAL_POPUP, WIDTHS[size])}
          >
            <DialogFrame
              title={title}
              description={description}
              footer={footer}
              Title={BaseDialog.Title}
              Description={BaseDialog.Description}
              close={
                <BaseDialog.Close
                  render={
                    <IconButton label={t("common.dialog.close")} icon={<X />} size="sm" tooltip={false} className="-mt-1 -mr-2" />
                  }
                />
              }
            >
              {children}
            </DialogFrame>
          </BaseDialog.Popup>
        </BaseDialog.Viewport>
      </BaseDialog.Portal>
    </BaseDialog.Root>
  );
}

/** A button that closes the enclosing Dialog. Pass a Button as `render`. */
export const DialogClose = BaseDialog.Close;
