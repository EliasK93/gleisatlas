import { useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useId, useRef, useState } from "react";
import { Link, Navigate, useLocation, useParams, useSearchParams } from "react-router";
import { clearParams, useSetParams } from "./useSetParams";
import { api, must, useDatenstand, useMonthPeriod, useStationLines } from "./api";
import { Filters } from "./Filters";
import { t, type MessageKey } from "./i18n";
import { Icon, type IconName } from "./Icon";
import { stationLand } from "./laender";
import {
  BIN_FROM,
  binLabel,
  dayName,
  DEFS,
  formatPeriod,
  int,
  NBSP,
  share,
  type Metric,
} from "./metrics";
import type { components } from "./schema";
import {
  EmptyCard,
  ErrorBanner,
  FILL,
  HEATMAP,
  linePath,
  MAP,
  MetricSwitch,
  MetricTiles,
  MiniBar,
  PLANEN,
  Segmented,
  ShareButton,
  show,
  SoonTag,
  UMSTIEG,
  ZEITVERLAUF,
  SlowHint,
  useHashScroll,
  Page,
  PageTitle,
  Pulse,
  RowHead,
  StatRow,
} from "./ui";
import { StationSearch, useOpenStation } from "./StationSearch";
import {
  linePageSearch,
  readFilters,
  withParam,
  writeFilters,
  type Filters as FilterKeys,
} from "./urlKeys";
import { Sparkline } from "./ZeitverlaufPage";

type Statistik = components["schemas"]["Statistik"];
type Heatmap = components["schemas"]["Heatmap"];

const DAYS = Array.from({ length: 7 }, (_, d) => d);
const HOURS = Array.from({ length: 24 }, (_, h) => h);
/** Scale class of each delay bin, as in the mockup. */
const BIN_CLASS = [1, 1, 2, 3, 4, 5, 5];
/** The tallest bar in px. */
const BAR_MAX = 120;

export default function StationPage() {
  const { eva = "" } = useParams();
  const valid = /^\d+$/.test(eva);
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const setParams = useSetParams();
  // The station is the page, so a bhf key has no meaning here, nor has a line.
  const f: FilterKeys = {
    ...readFilters(params),
    bhf: undefined,
    tag: undefined,
    land: undefined,
    linie: undefined,
    z: undefined,
    richtung: undefined,
    abschnitt: undefined,
  };
  // Days in the URL round outward: this page asks for whole months.
  const m = useMonthPeriod(f);
  // The planner's actions are links once the server has the timetable; until /datenstand has
  // answered they are links too, since "bald" would only be a claim the answer may undo.
  const stand = useDatenstand();
  const planned = stand.isPending || !!stand.data?.plan_letzter_tag;
  const q = useQuery({
    queryKey: ["statistik", eva, f.g, m.von, m.bis],
    queryFn: async () => {
      const r = await api.GET("/stationen/{eva}/statistik", {
        params: { path: { eva }, query: { gattung: f.g ?? "alle", von: m.von, bis: m.bis } },
      });
      // An unknown station is a page state, not an error.
      return r.response.status === 404 ? null : must(r);
    },
    enabled: valid && m.ready,
    // A filter change keeps the old numbers on screen; another station does not.
    placeholderData: (previous, query) => (query?.queryKey[1] === eva ? previous : undefined),
  });

  // Drop invalid or unknown keys once, so a shared link only carries what the page shows.
  const clean = writeFilters(f).toString();
  if (clean !== params.toString()) return <Navigate to={{ search: clean, hash }} replace />;

  const data = q.data;
  if (!valid || data === null)
    return (
      <Page>
        <Unknown />
      </Page>
    );

  const period = data?.n ? formatPeriod(data.von, data.bis) : undefined;
  const name = data?.station.name ?? t("filter.eva", { eva });
  const to = (pathname: string) => ({
    pathname,
    search: writeFilters({ ...f, bhf: eva }).toString(),
  });

  let body;
  if (q.isError) body = <ErrorBanner onRetry={() => q.refetch()} />;
  else if (!data) body = <Skeleton />;
  else if (data.n === 0)
    body = (
      <EmptyCard
        title={t("station.empty")}
        hint={t("station.emptyHint")}
        onReset={() => setParams(clearParams)}
      />
    );
  else
    body = (
      <StationView
        data={data}
        f={f}
        metric={f.k}
        period={period}
        heatmapTo={to(HEATMAP)}
        timelineTo={to(ZEITVERLAUF)}
        onMetric={(k) => setParams(withParam("k", k))}
      />
    );

  return (
    <Page>
      <div className="mb-4 md:flex md:flex-wrap md:items-end md:justify-between md:gap-4">
        <div>
          <nav aria-label={t("station.crumb")} className="mb-1.5 text-[13px] text-text-3">
            <Link to={to(MAP)} className="hit inline-block hover:text-text">
              {t("nav.map")}
            </Link>
            <span aria-hidden="true"> › </span>
            {name}
          </nav>
          <PageTitle>{name}</PageTitle>
          {/* Until the name is known the title is the identifier already. */}
          {data && (
            <p className="mt-1 text-xs text-text-3">
              {[t("filter.eva", { eva }), stationLand(data.station.land)]
                .filter(Boolean)
                .join(" · ")}
            </p>
          )}
        </div>
        {/* A phone: one row that scrolls sideways, like the filter bars; its padding keeps the 44 px tap areas. */}
        <div className="flex items-center gap-2 overflow-x-auto [scrollbar-width:none] max-md:-mx-4 max-md:mt-1 max-md:-mb-2 max-md:px-4 max-md:py-2 max-md:*:shrink-0 md:flex-wrap md:overflow-visible">
          <ShareButton />
          {planned ? (
            <>
              <Link to={{ pathname: PLANEN, search: `start=${eva}` }} className="btn">
                <Icon name="route" className="size-4" />
                {t("map.fromHere")}
              </Link>
              <Link to={{ pathname: UMSTIEG, search: `bhf=${eva}` }} className="btn">
                <Icon name="xfer" className="size-4" />
                {t("station.transfers")}
              </Link>
            </>
          ) : (
            <>
              <SoonAction icon="route" label="map.fromHere" />
              <SoonAction icon="xfer" label="station.transfers" />
            </>
          )}
        </div>
      </div>
      <Filters noStation />
      {body}
    </Page>
  );
}

/** A page that is not built yet: dimmed, tagged "bald", not a link. */
function SoonAction({ icon, label }: { icon: IconName; label: MessageKey }) {
  return (
    <span className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-border px-3 font-medium text-text-2 opacity-55">
      <Icon name={icon} className="size-4" />
      {t(label)}
      <SoonTag />
    </span>
  );
}

function Unknown() {
  const open = useOpenStation();
  return (
    <EmptyCard heading="h1" title={t("station.unknown")} hint={t("station.unknownHint")}>
      <div className="mx-auto mt-4 max-w-sm text-left">
        <StationSearch variant="inline" label={t("filter.stationSearch")} onPick={open} />
      </div>
    </EmptyCard>
  );
}

function Skeleton() {
  return (
    <div className="flex flex-col gap-4">
      <SlowHint />
      <Pulse className="flex animate-pulse flex-col gap-4">
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 lg:gap-4">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-44 rounded-xl bg-surface-2" />
          ))}
        </div>
        <div className="h-74 rounded-xl bg-surface-2" />
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="h-56 rounded-xl bg-surface-2" />
          <div className="h-56 rounded-xl bg-surface-2" />
        </div>
      </Pulse>
    </div>
  );
}

function StationView({
  data,
  f,
  metric,
  period,
  heatmapTo,
  timelineTo,
  onMetric,
}: {
  data: Statistik;
  f: FilterKeys;
  metric: Metric;
  period?: string;
  heatmapTo: { pathname: string; search: string };
  timelineTo: { pathname: string; search: string };
  onMetric: (m: Metric) => void;
}) {
  const meta = t("hm.meta", { n: int(data.n), period: period ?? "" });
  return (
    <div className="flex flex-col gap-4">
      <MetricTiles
        stats={data.gesamt ?? undefined}
        noCancel={data.ausgefallen === 0}
        meta={meta}
        label={t("station.tiles")}
      />

      <Distribution data={data} meta={meta} />

      <MetricSwitch
        metric={metric}
        onMetric={onMetric}
        className="-mx-4 -my-2 px-4 py-2 md:m-0 md:p-0"
      />
      <div className="grid gap-4 lg:grid-cols-2 lg:items-start">
        <MiniHeatmap eva={data.station.eva} f={f} metric={metric} to={heatmapTo} />
        <Groups data={data} metric={metric} />
      </div>

      <Lines key={data.station.eva} eva={data.station.eva} f={f} />
      <Sparkline eva={data.station.eva} g={f.g} to={timelineTo} />
    </div>
  );
}

/** Shares of all planned stops by delay, with the cancelled share set apart as its own bar. */
function Distribution({ data, meta }: { data: Statistik; meta: string }) {
  const shares = data.verteilung.map((v) => (v / data.n) * 100);
  const cancelled = Math.round((data.ausgefallen / data.n) * 1000) / 10;
  const most = Math.max(...shares, cancelled, 1);
  const height = (v: number) => ({
    height: v > 0 ? Math.max(Math.round((v / most) * BAR_MAX), 3) : 0,
  });
  const cancelledText = DEFS.ausfall.format(cancelled);
  return (
    <section aria-labelledby="st-dist" className="card">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-3">
        <div>
          <h2 id="st-dist" className="text-base font-semibold">
            {t("station.dist.title")}
          </h2>
          <p className="text-[13px] text-text-2">{t("station.dist.sub")}</p>
        </div>
        <span className="text-xs text-text-3">{meta}</span>
      </div>
      <ul className="flex items-end gap-1 pt-4 md:gap-1.5">
        {shares.map((v, i) => (
          <li key={i} className="flex min-w-0 flex-1 flex-col items-center justify-end">
            <span className="sr-only">
              {t("station.dist.bin", { range: binLabel(i), share: share(v) })}
            </span>
            <span aria-hidden="true" className="mb-1 text-[11px] font-semibold tabular-nums">
              {share(v)}
            </span>
            <i
              aria-hidden="true"
              className={`block w-full rounded-t-sm ${FILL.r[BIN_CLASS[i] - 1]}`}
              style={height(v)}
            />
            {/* The edge between this bar and the one before it, which is how a histogram's axis
                reads; the ranges stay in the text above for screen readers. */}
            <span aria-hidden="true" className="relative mt-1 h-4 w-full text-[11px] text-text-3">
              {i > 0 && (
                <span
                  data-testid="bin-edge"
                  className="absolute left-0 -translate-x-1/2 whitespace-nowrap tabular-nums"
                >
                  {BIN_FROM[i]}
                  {i === shares.length - 1 && `${NBSP}${t("unit.min")}`}
                </span>
              )}
            </span>
          </li>
        ))}
        <li className="ml-2 flex min-w-0 flex-[2.2] flex-col items-center justify-end border-l border-dashed border-border pl-1.5 md:ml-3 md:flex-[0.9] md:pl-3">
          <span className="sr-only">{t("metric.ausfall.cell", { v: cancelledText })}</span>
          <span
            aria-hidden="true"
            className="mb-1 text-[11px] font-semibold text-cancel tabular-nums"
          >
            {cancelledText}
          </span>
          <i
            aria-hidden="true"
            className="hatch-cancel block w-full rounded-t-sm border-[1.5px] border-b-0 border-cancel"
            style={height(cancelled)}
          />
          <span
            aria-hidden="true"
            data-testid="bin-cancelled"
            className="mt-1 text-[11px] font-semibold whitespace-nowrap text-cancel"
          >
            ✕ {t("station.dist.cancelled")}
          </span>
        </li>
      </ul>
      <div className="mt-3 flex flex-wrap gap-x-4 text-xs text-text-2">
        <span>{t("station.dist.onTime")}</span>
        <span className="ml-auto">{t("station.dist.late")}</span>
      </div>
    </section>
  );
}

/** Compact weekday × hour colour grid for the selected metric; the full heatmap is the accessible table. */
function MiniHeatmap({
  eva,
  f,
  metric,
  to,
}: {
  eva: string;
  f: FilterKeys;
  metric: Metric;
  to: { pathname: string; search: string };
}) {
  // The same key shape as the heatmap page (no line), so the cache is shared.
  const m = useMonthPeriod(f);
  const q = useQuery({
    queryKey: ["heatmap", f.g, eva, undefined, m.von, m.bis],
    queryFn: () =>
      api
        .GET("/heatmap", {
          params: { query: { gattung: f.g ?? "alle", eva, von: m.von, bis: m.bis } },
        })
        .then(must),
    enabled: m.ready,
  });
  let body;
  if (q.isError) body = <p className="text-text-2">{t("state.error")}</p>;
  else if (!q.data) body = <Pulse className="h-[130px] animate-pulse rounded-lg bg-surface-2" />;
  else body = <HeatGrid data={q.data} metric={metric} />;
  return (
    <section aria-labelledby="st-hm" className="card min-w-0">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 id="st-hm" className="text-base font-semibold">
          {t("nav.heatmap")}
        </h2>
        <Link to={to} className="hit inline-block text-[13px] text-text-2 hover:text-text">
          {t("station.hm.open")}
        </Link>
      </div>
      {body}
      <p className="mt-3 text-xs text-text-3">
        {t("station.hm.note", { metric: t(`metric.${metric}`) })}
      </p>
    </section>
  );
}

function HeatGrid({ data, metric }: { data: Heatmap; metric: Metric }) {
  const byKey = new Map(data.cells.map((c) => [c.weekday * 24 + c.hour, c]));
  return (
    <div
      role="img"
      aria-label={t("hm.caption", { metric: t(`metric.${metric}`) })}
      className="grid grid-cols-[auto_repeat(24,minmax(0,1fr))] gap-0.5 text-[11px] text-text-3"
    >
      {DAYS.map((d) => (
        <Fragment key={d}>
          <span className="pr-1.5 leading-[14px] font-medium">{dayName(d, true)}</span>
          {HOURS.map((h) => (
            <i
              key={h}
              className={`block h-3.5 rounded-xs ${show(metric, byKey.get(d * 24 + h), "").fill}`}
            />
          ))}
        </Fragment>
      ))}
      <span />
      {[0, 6, 12, 18].map((h) => (
        <span key={h} className="col-span-6 tabular-nums">
          {h}
        </span>
      ))}
    </div>
  );
}

/** One bar per train category with the selected metric's value and n. */
function Groups({ data, metric }: { data: Statistik; metric: Metric }) {
  const rows = data.gruppen.map((g) => ({ g, shown: show(metric, g, g.gruppe) }));
  const most = Math.max(...rows.map((r) => r.shown.value ?? 0), 1);
  return (
    <section aria-labelledby="st-groups" className="card min-w-0">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 id="st-groups" className="text-base font-semibold">
          {t("station.groups")}
        </h2>
        <span className="text-xs text-text-3">{t(`metric.${metric}`)}</span>
      </div>
      <ul className="flex flex-col gap-3">
        {rows.map(({ g, shown }) => (
          <li
            key={g.gruppe}
            className="grid grid-cols-[minmax(0,112px)_1fr_88px] items-center gap-3"
          >
            <span className="text-[13px] text-text-2">
              {t(g.gruppe === "fern" ? "filter.fern" : "filter.regional")}
            </span>
            <MiniBar metric={metric} shown={shown} most={most} />
            <span className="text-right">
              <b className="block font-semibold tabular-nums">{shown.text}</b>
              <span className="block text-xs text-text-3">{t("station.n", { n: int(g.n) })}</span>
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

const LINES_FIRST = 10;

type Linie = components["schemas"]["StationLinie"];

/**
 * The lines in four tiers, each in the order the API gave: a solid value, a "~" value (fewer than
 * APPROX_N counted stops, noise at the head of a ranking), only cancelled stops, too little data.
 * `reverse` turns the two tiers with a value around, for best first.
 */
const tiered = (lines: Linie[], reverse: boolean) => {
  const rank = (l: Linie) => {
    const s = show("puenktlich", l, "");
    return s.low ? 3 : s.value === undefined ? 2 : s.approx ? 1 : 0;
  };
  const part = (r: number) => {
    const rows = lines.filter((l) => rank(l) === r);
    return reverse && r < 2 ? rows.reverse() : rows;
  };
  return [0, 1, 2, 3].flatMap(part);
};

const ORDERS = [
  { value: "worst", label: t("station.lines.worstFirst") },
  { value: "best", label: t("station.lines.bestFirst") },
] as const;

/**
 * The lines at this station, worst first as the API orders them or best first, in both cases the
 * solid values before the approximate ones and those with too little data last: the first ten,
 * then all.
 */
function Lines({ eva, f }: { eva: string; f: FilterKeys }) {
  const id = useId();
  const [all, setAll] = useState(false);
  const [order, setOrder] = useState<"worst" | "best">("worst");
  // After "Alle anzeigen" focus moves on to the first row it revealed; after "Weniger anzeigen"
  // it stays on the same button, which then reads "Alle anzeigen" again.
  const firstNew = useRef<HTMLAnchorElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (all) firstNew.current?.focus();
  }, [all]);
  const q = useStationLines(eva, f);
  // A link with #linien lands here once the rows have made the card its full height.
  useHashScroll(!!q.data || q.isError);
  // The API lists the lines with a value worst first, then the all-cancelled ones, then the ones
  // with too little data; the tiers move the "~" rows behind the solid ones.
  const lines = q.data && tiered(q.data, order === "best");
  let body;
  if (q.isError) body = <ErrorBanner onRetry={() => q.refetch()} />;
  else if (!lines) body = <Pulse className="h-[180px] animate-pulse rounded-lg bg-surface-2" />;
  else if (lines.length === 0) body = <p className="text-text-2">{t("station.lines.none")}</p>;
  else
    body = (
      <>
        <RowHead first={t("station.lines.line")} metric={t("metric.puenktlich")} />
        <ul className="flex flex-col gap-2.5 md:gap-0">
          {(all ? lines : lines.slice(0, LINES_FIRST)).map((l, i) => (
            <StatRow
              key={l.linie}
              linkRef={i === LINES_FIRST ? firstNew : undefined}
              to={{ pathname: linePath(l.linie), search: linePageSearch(f) }}
              name={l.name}
              badge={l.typ}
              metric="puenktlich"
              stats={l}
            />
          ))}
        </ul>
        {lines.length > LINES_FIRST && (
          <button
            ref={toggle}
            type="button"
            className="btn mt-3"
            onClick={() => {
              setAll(!all);
              if (all) toggle.current?.focus();
            }}
          >
            {all ? t("station.lines.less") : t("station.lines.all", { count: int(lines.length) })}
          </button>
        )}
      </>
    );
  return (
    <section id="linien" aria-labelledby={id} className="card scroll-mt-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
        <h2 id={id} className="text-base font-semibold">
          {t("station.lines")}
        </h2>
        <Segmented
          label={t("station.lines.order")}
          options={[...ORDERS]}
          value={order}
          onChange={setOrder}
          className="-my-2 py-2 md:m-0 md:p-0"
        />
      </div>
      {body}
    </section>
  );
}
