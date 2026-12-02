import { useQuery } from "@tanstack/react-query";
import {
  Fragment,
  useEffect,
  useId,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import { Link, Navigate, useSearchParams } from "react-router";
import { api, must, useDatenstand, useStation } from "./api";
import { clock } from "./fahrplan";
import { DayField, Select, SlackField, StationField } from "./Filters";
import { t, tx, type MessageKey } from "./i18n";
import { Icon } from "./Icon";
import { LicenceLink } from "./LegalPages";
import {
  addDays,
  berlinToday,
  classOf,
  dayName,
  formatDays,
  formatMinutes,
  formatShortDay,
  int,
  minutesOf,
  share,
  signed,
  weekdayOf,
} from "./metrics";
import type { components } from "./schema";
import {
  Badge,
  EmptyCard,
  ErrorBanner,
  FILL,
  Page,
  PageTitle,
  PRIMARY,
  Pulse,
  Segmented,
  ShareButton,
  SlowHint,
  UMSTIEG,
  useNarrow,
} from "./ui";
import {
  defaultSort,
  PLAN_SORTS,
  readPlan,
  WEEKDAYS,
  withPlan,
  writePlan,
  writeTransfer,
  type Plan,
  type PlanChange,
  type PlanSort,
} from "./urlKeys";
import { useSetParams } from "./useSetParams";

type Verbindung = components["schemas"]["Verbindung"];
type Verbindungen = components["schemas"]["Verbindungen"];

/** The window the API takes, in minutes. */
const WINDOW_MIN = 15;
const WINDOW_MAX = 240;
/** A time point asks for this long a window: after the departure, or before the arrival. */
const SPAN = 90;
/** A transfer that held on at least this whole percent needs no safer alternative (F4.2). */
const SAFE = 90;

/** Monday = 0, like the weekday chips. */
const weekdayIndex = (ymd: string) => (new Date(`${ymd}T00:00:00Z`).getUTCDay() + 6) % 7;
/** The first day from `from` on that falls on weekday `wd`. */
const nextOn = (from: string, wd: number) => addDays(from, (wd - weekdayIndex(from) + 7) % 7);
/** The chips' labels: ICU's short weekday without its full stop ("Mo.", en "Mon"). */
const CHIPS = WEEKDAYS.map((code, i) => ({ code, label: dayName(i, true).replace(".", "") }));
const clockNow = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Berlin",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
/** Minutes since midnight in Berlin now. */
const berlinMinutes = () => minutesOf(clockNow.format(new Date()));

/** A share in whole percent, as `share` shows it: colours and thresholds compare this, so they agree with the number. */
const whole = (p: number) => Math.round(p * 100);
/** Scale class of a deadline share, as in the mockup: 95, 90, 80 and 60 %. */
const deadlineClass = (p: number) => {
  const v = whole(p);
  return v >= 95 ? 1 : v >= 90 ? 2 : v >= 80 ? 3 : v >= 60 ? 4 : 5;
};
/** The share of days a transfer held; null when no day reached it. */
const held = (risiko: number | null) => (risiko === null ? null : 1 - risiko);
/** True when a transfer held on at least SAFE percent as shown; never for one no day reached. */
const safe = (risiko: number | null) => whole(held(risiko) ?? 0) >= SAFE;
const pct = (p: number) => share(p * 100);

/**
 * The connections in the chosen order. Thin rows follow the rows with data enough in every order
 * but the departure; the rows without history are always last.
 */
function sorted(list: Verbindung[], sort: PlanSort) {
  const key = {
    median: (v: Verbindung) => v.median ?? Infinity,
    frist: (v: Verbindung) => -(v.frist_anteil ?? 0),
    // A transfer no day reached counts as missed.
    risiko: (v: Verbindung) => Math.max(0, ...v.wechsel.map((w) => w.risiko ?? 1)),
    ab: (v: Verbindung) => v.ab,
  }[sort];
  const thin = (v: Verbindung) => +(sort !== "ab" && v.wenig_daten);
  return [...list].sort(
    (a, b) =>
      +(a.n === 0) - +(b.n === 0) ||
      thin(a) - thin(b) ||
      key(a) - key(b) ||
      (a.median ?? Infinity) - (b.median ?? Infinity) ||
      a.ab - b.ab,
  );
}

/**
 * The shared time axis of the bands: from the earliest departure to past the latest planned
 * arrival, P90 and deadline, with a tick step that leaves room for the labels. `bin` is the
 * histogram's bin in minutes: the narrowest of 2, 5 and 10 that is at least 6 px wide at the
 * band's `width`.
 */
function axisOf(list: Verbindung[], deadline: number | undefined, narrow: boolean, width: number) {
  const first = Math.min(...list.map((v) => v.ab));
  const times = list.flatMap((v) => [v.an, v.p90 ?? v.an]);
  if (deadline !== undefined) times.push(deadline);
  const last = Math.max(...times);
  const step = [15, 30, 60, 120, 240].find((s) => (last - first) / s <= (narrow ? 4 : 6)) ?? 480;
  const lo = Math.floor(first / step) * step;
  const hi = Math.ceil((last + 5) / step) * step;
  const ticks = [];
  for (let tick = lo; tick <= hi; tick += step) ticks.push(tick);
  const x = (min: number) => `${((Math.min(Math.max(min, lo), hi) - lo) / (hi - lo)) * 100}%`;
  const bin = [2, 5].find((b) => (b / (hi - lo)) * width >= 6) ?? 10;
  return { lo, hi, step, ticks, x, bin };
}
type Axis = ReturnType<typeof axisOf>;

export default function PlannerPage() {
  const [params] = useSearchParams();
  const setParams = useSetParams();
  const set = (change: PlanChange) => setParams(withPlan(change));
  const narrow = useNarrow();
  const f = readPlan(params);
  const datenstand = useDatenstand();
  const first = datenstand.data?.plan_erster_tag ?? undefined;
  const last = datenstand.data?.plan_letzter_tag ?? undefined;
  // The default day is today, or tomorrow once the time point or the window's end has passed in
  // Berlin (or the feed's first day); a weekday means its next date from that day on.
  const today = berlinToday();
  // A window that crosses midnight ends on the next day: its end counts 24 hours later.
  const end = minutesOf(f.bis ?? f.zeit) + (f.bis && f.bis < f.zeit ? 1440 : 0);
  const soonest = berlinMinutes() > end ? addDays(today, 1) : today;
  const from = first && first > soonest ? first : soonest;
  const wd = f.datum
    ? weekdayIndex(f.datum)
    : f.wochentag
      ? WEEKDAYS.indexOf(f.wochentag)
      : weekdayIndex(from);
  const datum = f.datum ?? nextOn(from, wd);
  const inside = !!first && !!last && datum >= first && datum <= last;
  // A time point is the window after a departure or the window before an arrival; an arrival
  // time (the point or the window's end) is the deadline.
  const point = minutesOf(f.zeit);
  const start = f.bis || f.bezug === "ab" ? point : Math.max(0, point - SPAN);
  const fenster = f.bis
    ? (minutesOf(f.bis) - point + 1440) % 1440
    : f.bezug === "ab"
      ? SPAN
      : point - start;
  const frist = f.bezug === "an" ? (f.bis ?? f.zeit) : undefined;
  const windowOk = fenster >= WINDOW_MIN && fenster <= WINDOW_MAX;
  const sort = f.sort ?? defaultSort(f.bezug);
  const startStation = useStation(f.start, !!f.start);
  const zielStation = useStation(f.ziel, !!f.ziel);
  const query = {
    von: f.start ?? "",
    nach: f.ziel ?? "",
    datum,
    zeit: clock(start),
    fenster,
    bezug: f.bezug,
    kategorien: f.g ? [f.g] : undefined,
    max_umstiege: f.umstiege,
    umstieg_min: f.puffer,
    frist,
  };
  const q = useQuery({
    queryKey: ["verbindungen", query],
    queryFn: async (): Promise<Verbindungen | "unavailable" | "unknown" | "same"> => {
      const r = await api.GET("/verbindungen", { params: { query } });
      // A server without the planner's files and an unknown station are page states.
      if (r.response.status === 503) return "unavailable";
      if (r.response.status === 404) return "unknown";
      // Two EVAs of one station group; only the API knows the groups. The page sends no other
      // value it could reject, so the route's own message (not a validation list) tells this 422.
      const detail = (r.error as { detail?: unknown } | undefined)?.detail;
      if (
        r.response.status === 422 &&
        typeof detail === "string" &&
        detail.includes("same station")
      )
        return "same";
      return must(r);
    },
    enabled: !!f.start && !!f.ziel && f.start !== f.ziel && windowOk && inside,
    // Another filter keeps the old rows on screen (dimmed); another trip does not.
    placeholderData: (previous, prev) => {
      const old = prev?.queryKey[1] as typeof query | undefined;
      return old?.von === query.von && old?.nach === query.nach ? previous : undefined;
    },
  });

  // Drop invalid or unknown keys once, so a shared link only carries what the page shows.
  const clean = writePlan(f).toString();
  if (clean !== params.toString()) return <Navigate to={{ search: clean }} replace />;

  const name = (s: typeof startStation, eva?: string) =>
    eva && (s.data?.name ?? t("filter.eva", { eva }));
  const startName = name(startStation, f.start);
  const zielName = name(zielStation, f.ziel);
  // A name still on its way: the form shows a bar and the results wait, so no EVA number shows.
  const loading = {
    start: !!f.start && startStation.isPending,
    ziel: !!f.ziel && zielStation.isPending,
  };
  // An hour more: later for departures, earlier for arrivals, so the arrival time stays.
  const wider =
    fenster + 60 <= WINDOW_MAX &&
    (f.bezug === "ab"
      ? { zeit: clock(start), bis: clock(start + fenster + 60) }
      : start >= 60 && { zeit: clock(start - 60), bis: frist });

  // An invalid window shows its hint in the form and nothing here.
  let body: ReactNode;
  if (datenstand.isError) body = <ErrorBanner onRetry={() => datenstand.refetch()} />;
  else if (!datenstand.data) body = <Skeleton />;
  else if (!last)
    body = <EmptyCard title={t("plan.unavailable")} hint={t("plan.unavailableHint")} />;
  else if (!f.start || !f.ziel)
    body = <EmptyCard title={t("plan.prompt")} hint={t("plan.promptHint")} />;
  else if (f.start === f.ziel || q.data === "same")
    body = <EmptyCard title={t("plan.same")} hint={t("plan.sameHint")} />;
  else if (!inside) {
    const next = nextOn(from, wd);
    body = (
      <EmptyCard
        title={t("plan.outside", { day: formatShortDay(datum) })}
        hint={t("plan.outsideHint", { first: formatShortDay(first!), last: formatShortDay(last) })}
      >
        {next <= last && (
          <button type="button" className={`${PRIMARY} mt-4`} onClick={() => set({ datum: next })}>
            {t("plan.outsideNext", { weekday: weekdayOf(next), day: formatShortDay(next) })}
          </button>
        )}
      </EmptyCard>
    );
  } else if (!windowOk) body = null;
  else if (q.isError) body = <ErrorBanner onRetry={() => q.refetch()} />;
  else if (!q.data || loading.start || loading.ziel) body = <Skeleton />;
  else if (q.data === "unavailable")
    body = <EmptyCard title={t("plan.unavailable")} hint={t("plan.unavailableHint")} />;
  else if (q.data === "unknown")
    body = <EmptyCard title={t("station.unknown")} hint={t("station.unknownHint")} />;
  else if (q.data.verbindungen.length === 0)
    body = (
      <EmptyCard title={t("plan.empty")} hint={t("plan.emptyHint")}>
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          {wider && (
            <button type="button" className={PRIMARY} onClick={() => set(wider)}>
              {t("plan.empty.wider")}
            </button>
          )}
          {f.umstiege < 3 && (
            <button
              type="button"
              className="btn"
              onClick={() => set((c) => ({ umstiege: c.umstiege + 1 }))}
            >
              {t("plan.empty.transfers")}
            </button>
          )}
          {f.g && (
            <button type="button" className="btn" onClick={() => set({ g: undefined })}>
              {t("plan.empty.all")}
            </button>
          )}
        </div>
      </EmptyCard>
    );
  else {
    const data = q.data;
    const list = sorted(data.verbindungen, sort);
    body = (
      <>
        <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-xl font-semibold">
              {list.length === 1 ? t("plan.count.one") : t("plan.count", { n: int(list.length) })}
            </h2>
            <p className="text-[13px] text-text-2">
              {t("plan.sub", {
                from: startName ?? "",
                to: zielName ?? "",
                bezug: t(`plan.bezug.${f.bezug}`),
                day: formatShortDay(datum),
                window: `${formatMinutes(start)}–${formatMinutes(start + fenster)}`,
              })}
            </p>
          </div>
          <SortSelect value={sort} deadline={!!frist} onChange={(s) => set({ sort: s })} />
        </div>
        <Legend deadline={!!frist} />
        <Results
          list={list}
          data={data}
          puffer={f.puffer}
          deadline={frist === undefined ? undefined : minutesOf(frist)}
          narrow={narrow}
          dimmed={q.isPlaceholderData}
        />
        <p className="mt-2 text-xs text-text-3">{t("plan.note")}</p>
      </>
    );
  }

  return (
    <Page>
      <div className="mb-4 flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="mb-1.5 text-[13px] text-text-3">{t("nav.plan")}</div>
          <PageTitle>{t("nav.connection")}</PageTitle>
          <p className="mt-1 max-w-[640px] text-text-2">{t("plan.lead")}</p>
        </div>
        <ShareButton />
      </div>
      <div className="grid items-start gap-5 lg:grid-cols-[320px_minmax(0,1fr)]">
        <Form
          f={f}
          set={set}
          names={{ start: startName, ziel: zielName }}
          loading={loading}
          datum={datum}
          from={from}
          first={first}
          last={last}
          windowOk={windowOk}
          narrow={narrow}
        />
        <section aria-label={t("plan.list")} className="min-w-0">
          {body}
          <p className="mt-4 text-xs text-text-3">
            {tx("plan.attribution", {
              gtfs: (
                <a href={t("plan.gtfsUrl")} target="_blank" rel="noopener" className="underline">
                  {t("plan.gtfs")}
                </a>
              ),
              licence: <LicenceLink />,
            })}
          </p>
        </section>
      </div>
    </Page>
  );
}

function Skeleton() {
  return (
    <div className="flex flex-col gap-3">
      <SlowHint />
      <Pulse className="flex animate-pulse flex-col gap-2">
        <div className="h-9 rounded-xl bg-surface-2" />
        {[1, 2, 3, 4].map((i) => (
          <div key={i} className="h-[78px] rounded-xl bg-surface-2" />
        ))}
      </Pulse>
    </div>
  );
}

const LABEL = "text-xs font-medium text-text-2";
const BOX = "h-11 w-full min-w-0 rounded-lg border border-border bg-surface px-2.5 md:h-9";

/** The form: every change writes the URL at once, there is no submit button. */
function Form({
  f,
  set,
  names,
  loading,
  datum,
  from,
  first,
  last,
  windowOk,
  narrow,
}: {
  f: Plan;
  set: (change: PlanChange) => void;
  names: { start?: string; ziel?: string };
  /** True while a station's name is on its way: the field shows a bar, not the EVA number. */
  loading: { start: boolean; ziel: boolean };
  datum: string;
  /** The default day, which a picked date equal to it leaves unwritten. */
  from: string;
  first?: string;
  last?: string;
  windowOk: boolean;
  narrow: boolean;
}) {
  const hint = useId();
  const describedBy = windowOk ? undefined : hint;
  // A time point becomes the window after a departure or before an arrival; a window becomes its
  // start for a departure and its end for an arrival.
  // From the current URL: a quick click after another change must not see the last render's keys.
  const mode = (m: "punkt" | "fenster") =>
    set((c) =>
      m === "punkt"
        ? { zeit: c.bezug === "an" ? (c.bis ?? c.zeit) : c.zeit, bis: undefined }
        : c.bezug === "ab"
          ? { bis: clock(minutesOf(c.zeit) + SPAN) }
          : { zeit: clock(Math.max(0, minutesOf(c.zeit) - SPAN)), bis: c.zeit },
    );
  const more = (
    <>
      <Field label={t("plan.categories")}>
        <Segmented
          label={t("plan.categories")}
          options={[
            { value: "", label: t("plan.cat.all") },
            { value: "regional", label: t("plan.cat.regional") },
            { value: "fern", label: t("plan.cat.fern") },
          ]}
          value={f.g ?? ""}
          onChange={(g) => set({ g: g || undefined })}
          className="-mx-1 px-1 py-1.5 md:m-0 md:p-0"
        />
        <p className="text-xs text-text-3">{t("plan.catHint")}</p>
      </Field>
      <Field label={t("plan.maxTransfers")}>
        <Segmented
          label={t("plan.maxTransfers")}
          options={[0, 1, 2, 3].map((n) => ({ value: n, label: String(n) }))}
          value={f.umstiege}
          onChange={(umstiege) => set({ umstiege })}
          className="py-1.5 md:p-0"
        />
      </Field>
      <SlackField value={f.puffer} onChange={(puffer) => set({ puffer })} />
    </>
  );
  // Zeit and Tag, as a sentence "Ankunft bis 10:30 · Fr" for the fold on a phone.
  const day = f.wochentag ? CHIPS[WEEKDAYS.indexOf(f.wochentag)].label : formatShortDay(datum);
  const summary = `${t(`plan.bezug.${f.bezug}`)} ${
    f.bis
      ? `${t("plan.between")} ${f.zeit} ${t("plan.and")} ${f.bis}`
      : `${t(`plan.at.${f.bezug}`)} ${f.zeit}`
  } · ${day}`;
  // With both stations set the question is answered: the time and day fold into the line above,
  // open again for a time that needs its hint.
  const compact = narrow && !!f.start && !!f.ziel;
  const [whenOpen, setWhenOpen] = useState(!windowOk);
  const when = (
    <>
      <Field label={t("plan.time")}>
        <Segmented
          label={t("plan.timeMode")}
          options={[
            { value: "punkt", label: t("plan.mode.punkt") },
            { value: "fenster", label: t("plan.mode.fenster") },
          ]}
          value={f.bis ? "fenster" : "punkt"}
          onChange={mode}
          className="py-1.5 md:p-0"
        />
        <Segmented
          label={t("plan.bezug")}
          options={[
            { value: "ab", label: t("plan.bezug.ab") },
            { value: "an", label: t("plan.bezug.an") },
          ]}
          value={f.bezug}
          onChange={(bezug) => set({ bezug })}
          className="py-1.5 md:p-0"
        />
        {/* Reads as a sentence: "ab 08:00", "bis 10:30", "zwischen 08:00 und 09:30". */}
        <div className="flex items-center gap-2 text-[13px] text-text-2">
          {f.bis ? (
            <>
              <span>{t("plan.between")}</span>
              <TimeField
                label={t("plan.windowStart")}
                value={f.zeit}
                describedBy={describedBy}
                onPick={(zeit) => set({ zeit })}
              />
              <span>{t("plan.and")}</span>
              <TimeField
                label={t("plan.windowEnd")}
                value={f.bis}
                describedBy={describedBy}
                onPick={(bis) => set({ bis })}
              />
            </>
          ) : (
            <>
              <span>{t(`plan.at.${f.bezug}`)}</span>
              <TimeField
                label={t(`plan.time.${f.bezug}`)}
                value={f.zeit}
                describedBy={describedBy}
                onPick={(zeit) => set({ zeit })}
              />
            </>
          )}
        </div>
        {!windowOk && (
          <p id={hint} className="text-[13px] text-r5">
            {t(f.bis ? "plan.windowHint" : "plan.timeHint")}
          </p>
        )}
      </Field>

      <Field label={t("plan.day")}>
        <Segmented
          label={t("plan.day")}
          options={[
            { value: "datum", label: t("plan.date") },
            { value: "wochentag", label: t("plan.weekday") },
          ]}
          value={f.wochentag ? "wochentag" : "datum"}
          onChange={(m) =>
            set(
              m === "wochentag"
                ? { wochentag: WEEKDAYS[weekdayIndex(datum)], datum: undefined }
                : { datum: datum === from ? undefined : datum, wochentag: undefined },
            )
          }
          className="py-1.5 md:p-0"
        />
        {f.wochentag ? (
          // The seven days share the form's width, so the buttons give up their side padding.
          <Segmented
            label={t("plan.weekday")}
            options={CHIPS.map(({ code, label }) => ({ value: code, label }))}
            value={f.wochentag}
            onChange={(wochentag) => set({ wochentag })}
            className="py-1.5 md:p-0 [&_button]:flex-1 [&_button]:px-0 [&>div]:flex [&>div]:w-full [&>div]:flex-nowrap"
          />
        ) : (
          <div className={`${BOX} flex items-center px-1`}>
            <DayField
              label={t("plan.date")}
              value={datum}
              min={first}
              max={last}
              onPick={(d) => set({ datum: d })}
            />
          </div>
        )}
      </Field>
    </>
  );
  return (
    <form
      aria-label={t("plan.form")}
      onSubmit={(e) => e.preventDefault()}
      className="card flex flex-col gap-4 lg:sticky lg:top-4"
    >
      <div className="relative flex flex-col gap-2">
        <div className="relative">
          <StationField
            id="plan-start"
            label={t("plan.from")}
            name={loading.start ? "" : names.start}
            onPick={(start) => set({ start })}
          />
          {loading.start && <NameBar />}
        </div>
        <div className="relative">
          <StationField
            id="plan-ziel"
            label={t("plan.to")}
            name={loading.ziel ? "" : names.ziel}
            onPick={(ziel) => set({ ziel })}
          />
          {loading.ziel && <NameBar />}
        </div>
        <button
          type="button"
          aria-label={t("plan.swap")}
          title={t("plan.swap")}
          onClick={() => set((c) => ({ start: c.ziel, ziel: c.start }))}
          className="hit absolute top-1/2 right-10 grid size-8 -translate-y-1/2 cursor-pointer place-items-center rounded-full border border-border bg-surface text-text-2 hover:text-text"
        >
          <Icon name="xfer" className="size-4 rotate-90" />
        </button>
      </div>

      {compact ? (
        <details
          className="group"
          open={whenOpen || !windowOk}
          onToggle={(e) => setWhenOpen(e.currentTarget.open)}
        >
          <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between font-medium">
            {summary}
            <Icon name="chev" className="size-4 transition-transform group-open:rotate-180" />
          </summary>
          <div className="flex flex-col gap-4 pt-2">{when}</div>
        </details>
      ) : (
        when
      )}

      {narrow ? (
        <details className="group">
          <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between font-medium">
            {t("plan.more")}
            <Icon name="chev" className="size-4 transition-transform group-open:rotate-180" />
          </summary>
          <div className="flex flex-col gap-4 pt-2">{more}</div>
        </details>
      ) : (
        more
      )}
      <p className="text-xs text-text-3">{t("plan.basis")}</p>
    </form>
  );
}

/** Stands in for a station's name until it is there, so the field never shows the EVA number. */
const NameBar = () => (
  <i
    aria-hidden="true"
    data-testid="name-skeleton"
    className="pointer-events-none absolute bottom-3 left-3 h-4 w-28 animate-pulse rounded bg-surface-2"
  />
);

/** A labelled group of controls. */
const Field = ({ label, children }: { label: string; children: ReactNode }) => (
  <div className="flex flex-col gap-1.5">
    <span className={LABEL}>{label}</span>
    {children}
  </div>
);

/**
 * A native time field that writes only whole times ("HH:MM"). Uncontrolled like `DayField`: React
 * would put the URL's time back while a part is retyped; it follows `value` when that changes by
 * other means, and a rejected entry returns to it on blur.
 */
function TimeField({
  label,
  value,
  describedBy,
  onPick,
}: {
  label: string;
  value: string;
  describedBy?: string;
  onPick: (v: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const el = input.current;
    if (el && el.value !== value && document.activeElement !== el) el.value = value;
  }, [value]);
  const ok = (v: string) => /^\d{2}:\d{2}$/.test(v);
  return (
    <input
      ref={input}
      type="time"
      aria-label={label}
      aria-describedby={describedBy}
      defaultValue={value}
      onChange={(e) => ok(e.target.value) && onPick(e.target.value)}
      onBlur={(e) => {
        if (!ok(e.target.value)) e.target.value = value;
      }}
      className={`${BOX} tabular-nums focus:border-accent`}
    />
  );
}

/** The sort select; the share in time only with an arrival time. */
function SortSelect({
  value,
  deadline,
  onChange,
}: {
  value: PlanSort;
  deadline: boolean;
  onChange: (s: PlanSort) => void;
}) {
  const id = useId();
  return (
    <div className="flex items-center gap-2 text-[13px] text-text-2">
      <label htmlFor={id}>{t("plan.sort")}</label>
      <Select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value as PlanSort)}
        className="h-11 cursor-pointer rounded-lg border border-border bg-surface pr-7 pl-2 text-text md:h-8"
      >
        {PLAN_SORTS.filter((s) => deadline || s !== "frist").map((s) => (
          <option key={s} value={s}>
            {t(`plan.sort.${s}`)}
          </option>
        ))}
      </Select>
    </div>
  );
}

function Legend({ deadline }: { deadline: boolean }) {
  const item = (swatch: ReactNode, key: MessageKey) => (
    <span className="inline-flex items-center gap-1.5">
      {swatch}
      {t(key)}
    </span>
  );
  return (
    <div className="mb-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-text-2">
      {item(
        <span aria-hidden="true" className="flex items-center">
          <i className="h-1.5 w-5 rounded-l-full bg-text-3/40" />
          <i className="h-3.5 w-0.5 bg-text" />
        </span>,
        "plan.legend.travel",
      )}
      {item(
        <span aria-hidden="true" className="flex h-3.5 items-end gap-px">
          {[6, 14, 10, 4].map((h) => (
            <i key={h} className="w-1 rounded-t-sm bg-text-2" style={{ height: h }} />
          ))}
        </span>,
        "plan.legend.arrivals",
      )}
      {deadline &&
        item(
          <i aria-hidden="true" className="h-3.5 w-0 border-l-2 border-dashed border-text" />,
          "plan.legend.deadline",
        )}
      <span className="text-text-3">
        {t(deadline ? "plan.legend.colourDeadline" : "plan.legend.colour")}
      </span>
    </div>
  );
}

const ROW = "grid gap-x-4 gap-y-2 px-4 xl:grid-cols-[152px_minmax(0,1fr)_224px] xl:items-center";

function Results({
  list,
  data,
  puffer,
  deadline,
  narrow,
  dimmed,
}: {
  list: Verbindung[];
  data: Verbindungen;
  puffer: number;
  deadline?: number;
  narrow: boolean;
  dimmed: boolean;
}) {
  // The bands' width, measured on the axis above them, which shares their column.
  const scale = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(360);
  useEffect(() => {
    const el = scale.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const axis = axisOf(list, deadline, narrow, width);
  // The open row by its connection, so a new sort or new data keeps the same one open.
  const [open, setOpen] = useState<string | null>(null);
  // By departure, for the safer later connection of an expanded row.
  const byDeparture = [...list].sort((a, b) => a.ab - b.ab);
  return (
    <div
      className={`overflow-hidden rounded-xl border border-border bg-surface transition-opacity ${dimmed ? "opacity-60" : ""}`}
    >
      <div aria-hidden="true" className={`${ROW} h-9 border-b border-border bg-surface-2`}>
        <span className="max-xl:hidden" />
        <div ref={scale} className="relative h-full text-[11px] text-text-3 tabular-nums">
          {/* A tick label under the deadline's label would show through it. */}
          {axis.ticks
            .filter((tick) => deadline === undefined || Math.abs(tick - deadline) > axis.step / 3)
            .map((tick) => (
              <span
                key={tick}
                className="absolute top-2.5 -translate-x-1/2"
                style={{ left: axis.x(tick) }}
              >
                {formatMinutes(tick)}
              </span>
            ))}
          {deadline !== undefined && (
            <span
              data-testid="deadline"
              className="absolute bottom-[-1px] -translate-x-1/2 rounded-t-md border border-b-0 border-border bg-surface px-1.5 py-px text-[11px] font-semibold text-text"
              style={{ left: axis.x(deadline) }}
            >
              {formatMinutes(deadline)}
            </span>
          )}
        </div>
      </div>
      <ul aria-label={t("plan.list")}>
        {list.map((v) => {
          const key = `${v.ab}-${v.teilstrecken.map((l) => l.linie).join("|")}`;
          return (
            <Row
              key={key}
              v={v}
              puffer={puffer}
              data={data}
              axis={axis}
              deadline={deadline}
              open={open === key}
              onToggle={() => setOpen(open === key ? null : key)}
              later={byDeparture.filter((o) => o.ab > v.ab)}
            />
          );
        })}
      </ul>
    </div>
  );
}

/** The transfer after leg `i`; none when the next leg continues in the same train or there is no
 * next leg. `wechsel` has one entry per real change, so it is indexed by the changes before. */
const changeAfter = (v: Verbindung, i: number) =>
  v.teilstrecken[i + 1] && !v.teilstrecken[i + 1].durch
    ? v.wechsel[v.teilstrecken.slice(1, i + 1).filter((l) => !l.durch).length]
    : undefined;

/** The line names of a leg: a merged leg ("IC 55 / ICE 43") is one badge per train; a leg that
 * continues the previous one in the same train adds none. */
const Trains = ({ v }: { v: Verbindung }) => (
  <span className="flex min-w-0 flex-wrap items-center gap-1">
    {v.teilstrecken.map((leg, i) =>
      leg.durch ? null : (
        <Fragment key={i}>
          {i > 0 && (
            <span aria-hidden="true" className="text-[11px] text-text-3">
              ›
            </span>
          )}
          {leg.linie.split(" / ").map((name, j) => (
            <Fragment key={name}>
              {j > 0 && <span className="text-[11px] text-text-3">/</span>}
              <Badge>{name}</Badge>
            </Fragment>
          ))}
        </Fragment>
      ),
    )}
  </span>
);

function Row({
  v,
  puffer,
  data,
  axis,
  deadline,
  open,
  onToggle,
  later,
}: {
  v: Verbindung;
  puffer: number;
  data: Verbindungen;
  axis: Axis;
  deadline?: number;
  open: boolean;
  onToggle: () => void;
  later: Verbindung[];
}) {
  const id = useId();
  const thin = v.wenig_daten;
  const none = v.n === 0;
  // A click anywhere on the row opens it, except on its links and on the button itself.
  const onRow = (e: MouseEvent) => {
    if (!(e.target as Element).closest("a, button")) onToggle();
  };
  const grey = thin ? "text-text-3" : "";
  return (
    <li
      className={`border-b border-border last:border-b-0 ${open ? "bg-surface-2/55" : "hover:bg-surface-2/55"}`}
    >
      <div className={`${ROW} cursor-pointer py-3`} onClick={onRow}>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={onToggle}
          className="hit flex min-h-11 w-full min-w-0 cursor-pointer flex-col items-start gap-1 text-left"
        >
          {/* Fixed slots sized for "23:59", so the times line up across the rows. */}
          <span className="flex items-baseline gap-1.5 tabular-nums">
            <span data-testid="dep" className="min-w-[2.9em] text-right text-xl font-semibold">
              {formatMinutes(v.ab)}
            </span>
            <span aria-hidden="true" className="text-[13px] text-text-3">
              →
            </span>
            <span
              data-testid="arr"
              className="min-w-[2.9em] text-right text-[13px] font-medium text-text-3"
            >
              {formatMinutes(v.an)}
            </span>
          </span>
          <span className="flex max-w-full min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
            <Trains v={v} />
            <span className="text-xs text-text-3">
              ·{" "}
              {v.umstiege === 0
                ? t("plan.direct")
                : v.umstiege === 1
                  ? t("plan.transfers.one")
                  : t("plan.transfers", { n: v.umstiege })}
            </span>
          </span>
        </button>
        <Band v={v} axis={axis} deadline={deadline} />
        <div className="flex flex-col gap-1 text-[13px]">
          {none ? (
            <p className="text-text-2">{t("plan.noHistory")}</p>
          ) : (
            <>
              {/* The typical arrival and the share before the arrival time as text: the band's
                  text alternative. A failed day is a cancellation or a missed transfer without a
                  later train of the same line. */}
              <p className={grey}>
                {v.median === null
                  ? t("plan.medianNone")
                  : tx("plan.median", {
                      time: <b className="font-semibold tabular-nums">{formatMinutes(v.median)}</b>,
                    })}
              </p>
              {deadline !== undefined && v.frist_anteil !== null && (
                <p className={thin ? "text-text-3" : "text-text-2"}>
                  {tx("plan.deadlineShare", {
                    time: formatMinutes(deadline),
                    share: <b className={thin ? "" : "text-text"}>{pct(v.frist_anteil)}</b>,
                  })}
                </p>
              )}
              <Chips v={v} puffer={puffer} />
            </>
          )}
        </div>
        {/* The notes get a line of their own under the row, so a long one never stretches the right column. */}
        {!none && (thin || v.unabhaengig) && (
          <div className="flex flex-col gap-0.5 text-xs text-text-2 xl:col-span-3">
            {thin && (
              <p>
                <span aria-hidden="true">◌ </span>
                {t("plan.low", { n: int(v.n) })}
              </p>
            )}
            {v.unabhaengig && <p>{t("plan.independent")}</p>}
          </div>
        )}
      </div>
      {open && <Details id={id} v={v} data={data} later={later} deadline={deadline} />}
    </li>
  );
}

/**
 * The band on the shared axis: a slim neutral bar for the planned travel time ending in a tick at
 * the planned arrival, over it a histogram of the past arrivals in bins of `axis.bin` minutes
 * (those after the axis end in its last bin), and the deadline dashed. The bins are coloured by
 * the deadline share when there is one, else by punctuality, and hatched for a thin sample; a row
 * without history has a hatched travel bar only. The text beside it says the same, so the band is
 * hidden from screen readers.
 */
function Band({ v, axis, deadline }: { v: Verbindung; axis: Axis; deadline?: number }) {
  const cls =
    deadline !== undefined && v.frist_anteil !== null
      ? deadlineClass(v.frist_anteil)
      : v.puenktlich === null
        ? 5
        : classOf("puenktlich", Math.round(v.puenktlich * 100));
  const fill = v.wenig_daten ? "hatch border border-text-3" : FILL.r[cls - 1];
  const lastBin = Math.ceil((axis.hi - axis.lo) / axis.bin) - 1;
  const bins = new Map<number, number>();
  for (const a of v.ankuenfte) {
    const i = Math.min(lastBin, Math.max(0, Math.floor((a.an - axis.lo) / axis.bin)));
    bins.set(i, (bins.get(i) ?? 0) + a.anteil);
  }
  const top = Math.max(...bins.values());
  const span = (a: number, b: number) => ({
    left: axis.x(a),
    width: `calc(${axis.x(b)} - ${axis.x(a)})`,
  });
  return (
    <div data-testid="band" aria-hidden="true" className="relative h-10">
      {axis.ticks.map((tick) => (
        <i
          key={tick}
          className="absolute inset-y-0 w-px bg-border"
          style={{ left: axis.x(tick) }}
        />
      ))}
      <i
        className={`absolute bottom-0.5 h-1.5 rounded-l-full ${v.n === 0 ? "hatch border border-text-3" : "bg-text-3/40"}`}
        style={span(v.ab, v.an)}
      />
      {[...bins].map(([i, s]) => {
        const at = axis.lo + i * axis.bin;
        return (
          <i
            key={i}
            data-testid="bin"
            className={`absolute bottom-2.5 rounded-t-sm ring-1 ring-text/20 ring-inset ${fill}`}
            style={{
              ...span(at, at + axis.bin),
              width: `max(2px, calc(${axis.x(at + axis.bin)} - ${axis.x(at)} - 1px))`,
              height: `${Math.max(3, (s / top) * 28)}px`,
            }}
          />
        );
      })}
      <i
        className="absolute inset-y-0 w-0.5 -translate-x-px rounded-sm bg-text"
        style={{ left: axis.x(v.an) }}
      />
      {/* Across the row's padding only beside the text column, so it never crosses text. */}
      {deadline !== undefined && (
        <i
          data-testid="deadline-line"
          className="absolute inset-y-0 border-l-2 border-dashed border-text opacity-75 xl:-inset-y-3"
          style={{ left: axis.x(deadline) }}
        />
      )}
    </div>
  );
}

const CHIP =
  "hit inline-flex h-6 items-center rounded-full border border-border px-2 text-xs tabular-nums";

/** ✕ the cancellation risk, ⇄ each transfer's share held (a link to its station's check), n. */
function Chips({ v, puffer }: { v: Verbindung; puffer: number }) {
  return (
    <div className="flex min-h-6 flex-wrap items-center gap-1">
      {v.ausfallrisiko !== null && (
        <span
          className="px-1 text-xs text-cancel tabular-nums"
          title={t("plan.cancelChip", { share: pct(v.ausfallrisiko) })}
        >
          <span className="sr-only">{t("plan.cancelChip", { share: pct(v.ausfallrisiko) })}</span>
          <span aria-hidden="true">✕ {pct(v.ausfallrisiko)}</span>
        </span>
      )}
      {v.teilstrecken.map((at, i) => {
        const w = changeAfter(v, i);
        if (!w) return null;
        const ok = held(w.risiko);
        const label =
          ok === null
            ? t("plan.transferChipNone", { station: at.nach_name })
            : t("plan.transferChip", { station: at.nach_name, share: pct(ok) });
        return (
          <Link
            key={i}
            to={{
              pathname: UMSTIEG,
              search: writeTransfer({ bhf: at.nach_eva, puffer }).toString(),
            }}
            aria-label={label}
            title={label}
            className={`${CHIP} hover:bg-surface-2 ${ok !== null && whole(ok) < 80 ? "font-semibold text-r5" : "text-text-2"}`}
          >
            ⇄ {ok === null ? "–" : pct(ok)}
          </Link>
        );
      })}
      {!v.wenig_daten && (
        <span className="ml-auto px-1 text-xs text-text-3 tabular-nums">n = {int(v.n)}</span>
      )}
    </div>
  );
}

/** The expanded row: the legs, each transfer in a sentence, a safer later connection, the meta line. */
function Details({
  id,
  v,
  data,
  later,
  deadline,
}: {
  id: string;
  v: Verbindung;
  data: Verbindungen;
  later: Verbindung[];
  deadline?: number;
}) {
  // F4.2: when a transfer held on fewer than 9 of 10 days, the first later connection with
  // history enough whose every transfer held on at least 9 of 10. With a deadline it must also
  // arrive by it as planned and reach it more often than this row, or it is no safer.
  const better = (o: Verbindung) =>
    deadline === undefined ||
    (o.an <= deadline && whole(o.frist_anteil ?? 0) > whole(v.frist_anteil ?? 0));
  const safer =
    !v.wechsel.every((w) => safe(w.risiko)) &&
    later.find(
      (o) => o.n > 0 && !o.wenig_daten && o.wechsel.every((w) => safe(w.risiko)) && better(o),
    );
  const meta = [
    v.puenktlich !== null && t("plan.meta.puenktlich", { share: pct(v.puenktlich) }),
    t("plan.meta.n", { n: int(v.n) }),
    t(`plan.daytype.${data.tagestyp}`),
    data.stichprobe_von &&
      data.stichprobe_bis &&
      formatDays(data.stichprobe_von, data.stichprobe_bis),
  ].filter(Boolean);
  return (
    <div id={id} role="region" aria-label={t("plan.route")} className="px-4 pb-4">
      <div className="flex flex-col gap-1 rounded-xl border border-border bg-surface p-3 text-[13px]">
        {v.teilstrecken.map((leg, i) => {
          const next = v.teilstrecken[i + 1];
          const w = changeAfter(v, i);
          const ok = w ? held(w.risiko) : null;
          return (
            <Fragment key={i}>
              <Stop time={leg.ab} station={leg.von_name}>
                {leg.linie.split(" / ").map((name) => (
                  <Badge key={name}>{name}</Badge>
                ))}
              </Stop>
              <Stop time={leg.an} station={leg.nach_name} />
              {next && w && (
                <p className="my-1 ml-0 rounded-lg bg-surface-2 px-3 py-2 md:ml-[60px]">
                  {ok === null
                    ? t("plan.changeNone", { station: leg.nach_name, min: next.ab - leg.an })
                    : t("plan.change", {
                        station: leg.nach_name,
                        min: next.ab - leg.an,
                        share: pct(ok),
                      })}
                  {w.p90 !== null &&
                    ` ${t("plan.changeNeed", { min: Math.max(0, Math.ceil(w.p90)) })}`}
                </p>
              )}
              {next?.durch && (
                <p className="my-1 ml-0 px-3 text-text-3 md:ml-[60px]">
                  {t("plan.through", { station: leg.nach_name })}
                </p>
              )}
            </Fragment>
          );
        })}
      </div>
      {safer && (
        <p className="mt-2 text-[13px] text-text">
          {safer.umstiege === 0
            ? tx("plan.alternativeDirect", {
                time: <b className="font-semibold">{formatMinutes(safer.ab)}</b>,
                diff: signed(safer.an - v.an),
              })
            : tx("plan.alternative", {
                time: <b className="font-semibold">{formatMinutes(safer.ab)}</b>,
                diff: signed(safer.an - v.an),
                share: pct(Math.min(...safer.wechsel.map((w) => held(w.risiko) ?? 0))),
              })}
        </p>
      )}
      <p className="mt-2 text-xs text-text-3">{meta.join(" · ")}</p>
    </div>
  );
}

const Stop = ({
  time,
  station,
  children,
}: {
  time: number;
  station: string;
  children?: ReactNode;
}) => (
  <div className="grid grid-cols-[52px_minmax(0,1fr)] items-baseline gap-2">
    <span className="text-right font-semibold tabular-nums">{formatMinutes(time)}</span>
    <span className="flex flex-wrap items-center gap-1.5">
      <b className="font-semibold">{station}</b>
      {children}
    </span>
  </div>
);
