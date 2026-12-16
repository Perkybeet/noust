import { Link } from "@tanstack/react-router";

import { CommandHint } from "../../components/page/CommandHint";
import { buttonClassName } from "../../components/ui/Button";
import { useT } from "../../i18n";
import type { PlainKey } from "../../i18n";

/**
 * What the system's own output tells an operator to run and the console does with a page: where that page is, and what the link
 * to it says. A command is shown only where the terminal is the one way (CL-1, 6.16), so a fix the output names is the console's
 * link when the console has the page, and the command, copyable, when it does not.
 */
const CONSOLE_WAYS: readonly { command: string; to: "/server/monitor" | "/server/docker/containers"; label: PlainKey }[] = [
  { command: "noust monitor enable", to: "/server/monitor", label: "overview.history.openMonitor" },
  { command: "docker stats", to: "/server/docker/containers", label: "overview.history.openContainers" },
];

export interface FixWayProps {
  /** The command the system's output names, as it printed it. */
  command: string;
  /** Leads into the fix: "To record it again:". */
  label?: string;
}

/** A fix the system's output names: the console's own page where there is one, the command where there is not. */
export function FixWay({ command, label }: FixWayProps) {
  const t = useT();
  const way = CONSOLE_WAYS.find((known) => known.command === command.trim());
  if (way === undefined) return <CommandHint command={command} reason="salida-del-sistema" {...(label !== undefined ? { label } : {})} />;
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1" data-fix-way={way.to}>
      {label !== undefined ? <span className="text-12 text-fg-faint">{label}</span> : null}
      <Link to={way.to} className={buttonClassName("secondary", "sm")}>
        {t(way.label)}
      </Link>
    </span>
  );
}
