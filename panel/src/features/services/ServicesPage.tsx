import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { appsQuery } from "../../api/queries/apps";
import { servicesQuery } from "../../api/queries/services";
import { FilterBar } from "../../components/page/FilterBar";
import { useReadyOnce } from "../../components/page/HoldUntil";
import { GuardedButton, ReadOnlyLine } from "../../components/page/permissions";
import { QueryState } from "../../components/page/QueryState";
import { SegmentedControl } from "../../components/page/SegmentedControl";
import { Button } from "../../components/ui/Button";
import { EmptyState } from "../../components/ui/EmptyState";
import { ICONS } from "../../components/ui/icons";
import { Select } from "../../components/ui/Select";
import { OBJECT_ICONS } from "../../components/ui/objectIcons";
import { useT } from "../../i18n";
import { HeaderActions } from "../server/headerSlot";
import { CreateServiceDialog } from "./CreateServiceDialog";
import { ServiceRowActions } from "./ServiceRowActions";
import { ServicesTable } from "./ServicesTable";
import { appOfUnit, filterServices, isFiltered } from "./data";
import type { ServiceInfo, ServiceStateFilter, ServicesSearch } from "./data";

/** A change to the filters: a key set to undefined is cleared. */
type SearchPatch = { [K in keyof ServicesSearch]?: ServicesSearch[K] | undefined };

type Scope = "noust" | "all";
/** Select's value for "no state filter". */
const ANY = "any";

export interface ServicesPageProps {
  search: ServicesSearch;
  onSearchChange: (search: ServicesSearch, options?: { replace?: boolean }) => void;
}

/**
 * The Services tab of the Server area: the systemd units Noust created on this machine, and on
 * request every unit on it (`noust_only=false`), each marked Noust's or foreign (foreign ones are
 * read only: see `ServiceRowActions`). A unit an application runs names the application.
 */
export function ServicesPage({ search, onSearchChange }: ServicesPageProps) {
  const t = useT();
  const showAll = search.all === true;
  const services = useQuery(servicesQuery(!showAll));
  const apps = useQuery(appsQuery());
  const [createOpen, setCreateOpen] = useState(false);

  const fetched = useMemo(() => services.data?.services ?? [], [services.data]);
  const shown = useMemo(() => filterServices(fetched, search), [fetched, search]);
  const tagNames = useMemo(() => [...new Set(fetched.flatMap((service) => service.tags ?? []))].sort(), [fetched]);
  const appList = apps.data?.apps ?? [];
  const appOf = (service: ServiceInfo): string | null => appOfUnit(appList, service.name)?.domain ?? null;
  // The column that names the application a unit runs comes from the list of applications, read apart: the table waits for it (a
  // list that fails does not hold it), or the column changes width when it comes and every cell moves sideways.
  const appsAnswered = useReadyOnce(!apps.isPending);
  const waitingForApps = services.data !== undefined && !appsAnswered;

  const set = (patch: SearchPatch, replace = false): void => {
    const next: SearchPatch = { ...search, ...patch };
    const clean: ServicesSearch = {};
    if (next.q) clean.q = next.q;
    if (next.all) clean.all = true;
    if (next.state) clean.state = next.state;
    if (next.tag) clean.tag = next.tag;
    onSearchChange(clean, { replace });
  };

  // "Clear filters" clears the text and the state: the scope is what is listed, not a filter
  // on it, so it stays as the operator set it.
  const clearFilters = (): void => onSearchChange(showAll ? { all: true } : {});
  const filtered = isFiltered(search);
  // Nothing to filter yet when the first list is empty, and nothing to filter when it did not load.
  const showFilters = services.isPending || (services.data !== undefined && (fetched.length > 0 || showAll));
  // Creating a unit is a command systemd runs as root: the permission is the one the server holds the route to.
  const newService = (
    <GuardedButton permission="root_equivalent" variant="primary" icon={<ICONS.add aria-hidden="true" />} onClick={() => setCreateOpen(true)}>
      {t("services.page.newService")}
    </GuardedButton>
  );

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <HeaderActions>{newService}</HeaderActions>
      <ReadOnlyLine permission="root_equivalent" />
      {showFilters ? (
        <FilterBar
          label={t("services.page.filterLabel")}
          search={{
            label: t("services.page.searchLabel"),
            placeholder: t("services.page.searchPlaceholder"),
            value: search.q ?? "",
            onChange: (q) => set({ q }, true),
          }}
          filters={
            <>
              <SegmentedControl<Scope>
                label={t("services.page.scopeLabel")}
                value={showAll ? "all" : "noust"}
                onValueChange={(scope) => set({ all: scope === "all" ? true : undefined }, true)}
                options={[
                  { value: "noust", label: t("services.page.scopeNoust") },
                  { value: "all", label: t("services.page.scopeAll") },
                ]}
              />
              <Select<ServiceStateFilter | typeof ANY>
                aria-label={t("services.page.stateLabel")}
                value={search.state ?? ANY}
                onValueChange={(state) => set({ state: state === ANY ? undefined : state }, true)}
                options={[
                  { value: ANY, label: t("services.page.stateAny") },
                  { value: "failed", label: t("services.page.stateFailed") },
                  { value: "running", label: t("common.statusPill.running") },
                  { value: "stopped", label: t("services.page.stateStopped") },
                  { value: "scheduled", label: t("services.page.stateScheduled") },
                ]}
              />
              {tagNames.length > 0 || search.tag !== undefined ? (
                <Select
                  aria-label={t("appTags.filter.label")}
                  value={search.tag ?? ANY}
                  onValueChange={(tag) => set({ tag: tag === ANY ? undefined : tag }, true)}
                  options={[{ value: ANY, label: t("appTags.filter.every") }, ...tagNames.map((tag) => ({ value: tag, label: tag }))]}
                />
              ) : null}
            </>
          }
          count={
            services.data === undefined
              ? ""
              : filtered
                ? t("services.page.countFiltered", { shown: shown.length, total: fetched.length })
                : t("services.page.count", { count: fetched.length })
          }
        />
      ) : null}
      <QueryState
        query={waitingForApps ? { data: undefined, error: null, isPending: true, isError: false } : services}
        label={t("services.page.what")}
        skeleton={<ServicesTable services={[]} caption={t("services.page.tableCaption")} loading appOf={appOf} />}
        isEmpty={() => fetched.length === 0 && !showAll}
        empty={
          <EmptyState
            variant="firstUse"
            level={2}
            icon={<OBJECT_ICONS.service />}
            title={t("services.page.emptyTitle")}
            description={t("services.page.emptyDescription")}
            action={
              <Button onClick={() => set({ all: true }, true)} variant="secondary">
                {t("services.page.showSystem")}
              </Button>
            }
          />
        }
      >
        {() => (
          <ServicesTable
            services={shown}
            caption={filtered ? t("services.page.tableCaptionFiltered") : t("services.page.tableCaption")}
            rowActions={(service) => <ServiceRowActions service={service} />}
            appOf={appOf}
            empty={
              <EmptyState
                variant="inline"
                title={t("services.page.noMatchTitle")}
                action={
                  <Button size="sm" onClick={clearFilters}>
                    {t("common.words.clearFilters")}
                  </Button>
                }
              />
            }
          />
        )}
      </QueryState>
      <CreateServiceDialog open={createOpen} onOpenChange={setCreateOpen} />
    </div>
  );
}
