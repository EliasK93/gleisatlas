import { useQuery } from "@tanstack/react-query";
import { Navigate, useSearchParams } from "react-router";
import { api, must, useStation } from "./api";
import { SlackField, StationField } from "./Filters";
import { t, tx } from "./i18n";
import { Icon } from "./Icon";
import { int, NBSP, share } from "./metrics";
import {
  EmptyCard,
  ErrorBanner,
  Page,
  PageTitle,
  PRIMARY,
  Pulse,
  Segmented,
  ShareButton,
  SlowHint,
} from "./ui";
import { readTransfer, writeTransfer } from "./urlKeys";
import { useSetParams } from "./useSetParams";

/**
 * Planned minutes that would have sufficed, as whole minutes: rounded up, never too few, and never
 * below zero (a connecting train that is usually later than the arrival).
 */
const sufficed = (min: number) => `${Math.max(0, Math.ceil(min))}${NBSP}${t("unit.min")}`;

/**
 * "In Köln Hbf reichten 11 min für 9 von 10 Ankünften" and the 80/90/95 % table of a station, for
 * all arrivals or those of one line or train type.
 */
export default function TransferPage() {
  const [params] = useSearchParams();
  const setParams = useSetParams();
  const f = readTransfer(params);
  const station = useStation(f.bhf, !!f.bhf);
  // The line's names: `label` as the search shows it, `name` for the sentence.
  const line = useQuery({
    queryKey: ["linie", f.linie, undefined, undefined],
    queryFn: async () => {
      const r = await api.GET("/linie", { params: { query: { linie: f.linie! } } });
      return r.response.status === 404 ? null : must(r);
    },
    enabled: !!f.linie,
    staleTime: Infinity,
  });
  const q = useQuery({
    queryKey: ["umstiegszeit", f.bhf, f.puffer, f.linie, f.g],
    queryFn: async () => {
      const r = await api.GET("/umstiegszeit", {
        params: { query: { bhf: f.bhf!, umstieg_min: f.puffer, linie: f.linie, kategorie: f.g } },
      });
      // A station without arrivals and a server without the planner's files are page states.
      if (r.response.status === 404) return "none" as const;
      if (r.response.status === 503) return "unavailable" as const;
      return must(r);
    },
    enabled: !!f.bhf,
    // Another slack keeps the old answer on screen (dimmed); another station, line or train type
    // does not, since its minutes would sit under the new selection.
    placeholderData: (previous, query) =>
      query?.queryKey[1] === f.bhf && query?.queryKey[3] === f.linie && query?.queryKey[4] === f.g
        ? previous
        : undefined,
  });

  // Drop invalid or unknown keys once, so a shared link only carries what the page shows.
  const clean = writeTransfer(f).toString();
  if (clean !== params.toString()) return <Navigate to={{ search: clean }} replace />;

  const name = station.data?.name ?? (f.bhf && t("filter.eva", { eva: f.bhf }));
  const set = (change: Partial<typeof f>) =>
    setParams((p) => writeTransfer({ ...readTransfer(p), ...change }));

  let body;
  if (!f.bhf) body = <EmptyCard title={t("transfer.prompt")} hint={t("transfer.promptHint")} />;
  else if (q.isError) body = <ErrorBanner onRetry={() => q.refetch()} />;
  else if (!q.data)
    body = (
      <div className="flex flex-col gap-3">
        <SlowHint />
        <Pulse className="grid animate-pulse gap-4 md:grid-cols-2">
          <div className="h-[120px] rounded-xl bg-surface-2" />
          <div className="h-[180px] rounded-xl bg-surface-2" />
        </Pulse>
      </div>
    );
  else if (q.data === "none")
    body =
      f.linie || f.g ? (
        <EmptyCard title={t("transfer.noneFilter")} hint={t("transfer.noneFilterHint")}>
          <button
            type="button"
            className={`${PRIMARY} mt-4`}
            onClick={() => set({ linie: undefined, g: undefined })}
          >
            {t("transfer.noneFilterReset")}
          </button>
        </EmptyCard>
      ) : (
        <EmptyCard title={t("transfer.none")} hint={t("transfer.noneHint")} />
      );
  else if (q.data === "unavailable")
    body = <EmptyCard title={t("plan.unavailable")} hint={t("plan.unavailableHint")} />;
  else {
    const d = q.data;
    const min = <b className="font-[650] tabular-nums">{sufficed(d.p90)}</b>;
    // The selection is the answer's own echo; the line's display name only once `/linie` has it.
    const lineName = (d.linie === f.linie ? line.data?.name : undefined) ?? d.linie?.split(":")[0];
    body = (
      <div
        data-testid="answer"
        className={`grid gap-4 transition-opacity md:grid-cols-2 ${q.isPlaceholderData ? "opacity-60" : ""}`}
      >
        <div className="card flex flex-col gap-2">
          <p className="text-[18px] leading-snug font-semibold">
            {d.linie
              ? tx("transfer.sentenceLine", { line: lineName, station: name, min })
              : d.kategorie
                ? tx(`transfer.sentence.${d.kategorie}`, { station: name, min })
                : tx("transfer.sentence", { station: name, min })}
          </p>
          <p className="text-xs text-text-3">{t("transfer.meta", { n: int(d.n) })}</p>
          <p className="mt-2 text-[13px] text-text-2">
            {t("transfer.help", { slack: `${d.umstieg_min}${NBSP}${t("unit.min")}` })}
          </p>
        </div>
        <div className="card">
          <table className="w-full text-left">
            <caption className="pb-2 text-left text-[15px] font-[620]">
              {t("transfer.table")}
            </caption>
            <thead className="text-xs text-text-3">
              <tr>
                <th className="py-1.5 font-medium">{t("transfer.col.share")}</th>
                <th className="py-1.5 text-right font-medium">{t("transfer.col.min")}</th>
              </tr>
            </thead>
            <tbody>
              {(
                [
                  [80, d.p80],
                  [90, d.p90],
                  [95, d.p95],
                ] as const
              ).map(([pct, min]) => (
                <tr key={pct} className="border-t border-border">
                  <td className="py-2">
                    {tx("transfer.row", { share: <b className="font-semibold">{share(pct)}</b> })}
                  </td>
                  <td className="py-2 text-right font-semibold tabular-nums">{sufficed(min)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    );
  }

  return (
    <Page>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mb-1.5 text-[12.5px] text-text-3">{t("nav.plan")}</div>
          <PageTitle>{t("nav.transfer")}</PageTitle>
          <p className="mt-1 text-text-2">{t("transfer.lead")}</p>
        </div>
        <ShareButton />
      </div>
      {/* Every control: its label above, a box of the same height under it. */}
      <div className="card mb-4 grid items-end gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_150px_auto]">
        <StationField
          id="umstieg-bhf"
          compact
          label={t("transfer.station")}
          name={name || undefined}
          onPick={(bhf) => set({ bhf })}
        />
        <div className="flex min-w-0 items-end gap-1">
          <div className="min-w-0 flex-1">
            <StationField
              id="umstieg-linie"
              compact
              scope="linien"
              label={t("transfer.line")}
              name={f.linie && (line.data?.label ?? f.linie)}
              empty={t("transfer.lineAll")}
              onPick={(linie) => set({ linie })}
            />
          </div>
          {f.linie && (
            <button
              type="button"
              aria-label={t("filter.lineRemove")}
              title={t("filter.lineRemove")}
              onClick={() => set({ linie: undefined })}
              className="hit grid size-11 shrink-0 cursor-pointer place-items-center rounded-lg text-text-2 hover:bg-surface-2 hover:text-text md:size-[38px]"
            >
              <Icon name="x" className="size-4" />
            </button>
          )}
        </div>
        <SlackField value={f.puffer} onChange={(puffer) => set({ puffer })} />
        <div className="flex flex-col gap-1">
          <span aria-hidden="true" className="text-xs font-[550] text-text-2">
            {t("plan.categories")}
          </span>
          <Segmented
            label={t("plan.categories")}
            options={[
              { value: "", label: t("plan.cat.all") },
              { value: "regional", label: t("plan.cat.regional") },
              { value: "fern", label: t("plan.cat.fern") },
            ]}
            value={f.g ?? ""}
            onChange={(g) => set({ g: g || undefined })}
            className="[&>div]:h-11 md:[&>div]:h-[38px]"
          />
        </div>
      </div>
      {body}
    </Page>
  );
}
