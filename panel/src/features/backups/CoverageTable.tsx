import { ChevronRight, Play, RotateCcw } from "lucide-react";
import type { ReactNode } from "react";

import { RelativeTime } from "../../components/page/RelativeTime";
import { RowMenu } from "../../components/page/RowMenu";
import { DataTable } from "../../components/ui/DataTable";
import type { Column } from "../../components/ui/DataTable";
import { EmptyCell } from "../../components/ui/EmptyCell";
import { MenuItem, MenuSeparator } from "../../components/ui/Menu";
import { Mono } from "../../components/ui/Mono";
import { StatusPill } from "../../components/ui/StatusPill";
import type { Status } from "../../components/ui/StatusPill";
import { useT } from "../../i18n";
import type { T } from "../../i18n";
import { formatBytes, formatCount, parseTimestamp } from "../../lib/format";
import { calendarWords } from "../cron/data";
import { COVERAGE_RANK } from "./coverage";
import type { Coverage, CoverageRow } from "./coverage";
import type { BackupRow } from "./BackupsTable";
import { PendingSends } from "./PendingSends";
import { OBJECT_ICONS, VERB_ICONS } from "../../components/ui/objectIcons";

// A copy that waits to be sent has the shape and the colour of work in progress, as everywhere else it is said (PendingSends): it is
// safe on this server and is tried again by itself, so it is neither a success nor a failure.
const STATE: Readonly<Record<Coverage, Status>> = { current: "running", manual: "warning", pending: "deploying", stale: "warning", never: "warning" };

function coverageLabel(coverage: Coverage, t: T): string {
  if (coverage === "current") return t("backups.coverage.state.current");
  if (coverage === "manual") return t("backups.coverage.state.manual");
  if (coverage === "stale") return t("backups.coverage.state.stale");
  return t("backups.coverage.state.never");
}

/** What the name of a row ends with: the mark of a control that leads somewhere, so a row is not something to find by pressing it. */
function Opens() {
  return <ChevronRight data-slot="opens" aria-hidden="true" className="ml-1 inline size-icon-xs shrink-0 align-text-bottom text-fg-faint" />;
}

export interface CoverageActions {
  onOpen: (row: CoverageRow) => void;
  onBackUp: (domain: string) => void;
  onRestore: (backup: BackupRow) => void;
  onSchedule: (row: CoverageRow) => void;
  /** Puts the newest backup's databases back into temporary ones, to know the backup restores. */
  onTestRestore: (domain: string) => void;
}

function CoverageMenu({ row, actions }: { row: CoverageRow; actions: CoverageActions }) {
  const t = useT();
  return (
    <RowMenu name={row.domain}>
      {row.deployed ? (
        <MenuItem icon={<Play />} onClick={() => actions.onBackUp(row.domain)}>
          {t("common.words.backUpNow")}
        </MenuItem>
      ) : null}
      <MenuItem icon={<OBJECT_ICONS.backup />} onClick={() => actions.onOpen(row)}>
        {t("backups.coverage.actions.viewBackups")}
      </MenuItem>
      {row.latest !== null ? (
        <MenuItem icon={<RotateCcw />} onClick={() => row.latest !== null && actions.onRestore(row.latest)}>
          {t("backups.coverage.actions.restoreLatest")}
        </MenuItem>
      ) : null}
      {row.deployed && row.latest !== null ? (
        <MenuItem icon={<VERB_ICONS.test />} onClick={() => actions.onTestRestore(row.domain)}>
          {t("backups.coverage.actions.testRestore")}
        </MenuItem>
      ) : null}
      {row.deployed ? (
        <>
          <MenuSeparator />
          <MenuItem icon={<OBJECT_ICONS.schedule />} onClick={() => actions.onSchedule(row)}>
            {row.schedule !== null ? t("backups.coverage.actions.editSchedule") : t("backups.coverage.actions.schedule")}
          </MenuItem>
        </>
      ) : null}
    </RowMenu>
  );
}

export interface CoverageTableProps extends CoverageActions {
  rows: readonly CoverageRow[];
  caption: string;
  loading?: boolean;
  skeletonRows?: number;
  empty?: ReactNode;
}

/**
 * Every application and whether it is protected: its state (up to date, out of date, never
 * backed up), when the newest backup was made, what schedules the next, where copies go, and
 * how many backups it has. A row opens that application's backups in a drawer.
 */
export function CoverageTable({ rows, caption, loading = false, skeletonRows, empty, ...actions }: CoverageTableProps) {
  const t = useT();
  const columns: Column<CoverageRow>[] = [
    {
      id: "domain",
      header: t("backups.coverage.columns.application"),
      cell: (row) =>
        row.deployed ? (
          <>
            {row.domain}
            <Opens />
          </>
        ) : (
          <span className="flex min-w-0 flex-col">
            <span>
              {row.domain}
              <Opens />
            </span>
            <span className="text-12 font-normal text-fg-muted">{t("backups.coverage.removed")}</span>
          </span>
        ),
      sortValue: (row) => row.domain,
    },
    {
      id: "state",
      header: t("backups.coverage.columns.state"),
      width: "w-44",
      card: "status",
      // The same words and the same "?" as the copies' own list: to which destination, when it is tried again, what it said.
      cell: (row) =>
        row.coverage === "pending" ? <PendingSends sends={row.pending} /> : <StatusPill state={STATE[row.coverage]} label={coverageLabel(row.coverage, t)} appearance="inline" size="sm" />,
      sortValue: (row) => COVERAGE_RANK[row.coverage],
    },
    {
      id: "latest",
      header: t("backups.coverage.columns.latest"),
      width: "w-32",
      cell: (row) => (row.latest !== null ? <RelativeTime value={row.latest.timestamp} /> : <span className="text-fg-muted">{t("time.never")}</span>),
      sortValue: (row) => (row.latest !== null ? (parseTimestamp(row.latest.timestamp)?.getTime() ?? null) : null),
    },
    {
      id: "schedule",
      header: t("backups.coverage.columns.schedule"),
      hideBelow: "md",
      cell: (row) => {
        if (row.schedule === null) return <span className="text-fg-muted">{t("backups.coverage.notScheduled")}</span>;
        // Where each backup is also copied, under when: only the rows that have one say it.
        const names = row.schedule.destinations?.map((destination) => destination.name) ?? [];
        return (
          <span className="inline-flex min-w-0 flex-col align-top">
            <span className="text-fg">{calendarWords(row.schedule.schedule, row.schedule.on_calendar, t.locale)}</span>
            {names.length > 0 ? (
              <span className="truncate text-12 text-fg-muted max-sm:hidden" title={names.join(", ")}>
                {t.rich("backups.coverage.copiedTo", { names: <Mono tone="muted">{names.join(", ")}</Mono> })}
              </span>
            ) : null}
          </span>
        );
      },
    },
    {
      id: "count",
      header: t("backups.coverage.columns.count"),
      align: "end",
      mono: true,
      width: "w-24",
      hideBelow: "sm",
      card: "hidden",
      cell: (row) => formatCount(row.backups.length, t.locale),
      sortValue: (row) => row.backups.length,
    },
    {
      id: "size",
      header: t("backups.coverage.columns.size"),
      align: "end",
      mono: true,
      width: "w-24",
      hideBelow: "sm",
      card: "hidden",
      cell: (row) => (row.backups.length > 0 ? formatBytes(row.size, t.locale) : <EmptyCell reason={t("backups.coverage.neverReason")} />),
      sortValue: (row) => row.size,
    },
  ];

  return (
    <DataTable
      columns={columns}
      rows={rows}
      getRowId={(row) => row.domain}
      caption={caption}
      loading={loading}
      {...(skeletonRows !== undefined ? { skeletonRows } : {})}
      {...(empty !== undefined ? { empty } : {})}
      onRowActivate={actions.onOpen}
      rowActions={(row) => <CoverageMenu row={row} actions={actions} />}
      defaultSort={{ column: "domain", direction: "ascending" }}
    />
  );
}
