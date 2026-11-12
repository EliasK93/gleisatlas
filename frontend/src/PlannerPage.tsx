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
import { DayField, SlackField, StationField } from "./Filters";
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
  type PlanSort,
} from "./urlKeys";
import { useSetParams } from "./useSetParams";

type Verbindung = components["schemas"]["Verbindung"];
type Verbindungen = components["schemas"]["Verbindungen"];

/** The window the API takes, in minutes. */
const WINDOW_MIN = 15;
const WINDOW_MAX = 240;
/** A transfer that held on at least this whole percent needs no safer alternative (F4.2). */
const SAFE = 90;

/** Monday = 0, like the weekday chips. */
const weekdayIndex = (ymd: string) => (new Date(`${ymd}T00:00:00Z`).getUTCDay() + 6) % 7;
/** The first day from `from` on that falls on weekday `wd`. */
const nextOn = (from: string, wd: number) => addDays(from, (wd - weekdayIndex(from) + 7) % 7);
/** The chips' labels: ICU's short weekday without its full stop ("Mo.", en "Mon"). */
const CHIPS = WEEKDAYS.map((code, i) => ({ code, label: dayName(i, true).replace(".", "") }));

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

/** The connections in the chosen order; the rows without history always last. */
function sorted(list: Verbindung[], sort: PlanSort) {
  const key = {
    median: (v: Verbindung) => v.median ?? Infinity,
    p90: (v: Verbindung) => v.p90 ?? Infinity,
    // A transfer no day reached counts as missed.
    risiko: (v: Verbindung) => Math.max(0, ...v.wechsel.map((w) => w.risiko ?? 1)),
    ab: (v: Verbindung) => v.ab,
  }[sort];
  return [...list].sort((a, b) => +(a.n === 0) - +(b.n === 0) || key(a) - key(b) || a.ab - b.ab);
}

/**
 * The shared time axis of the arrival bands: from before the earliest planned arrival to past the
 * latest P90 (and the deadline), with a tick step that leaves room for the labels.
 */
function axisOf(list: Verbindung[], deadline: number | undefined, narrow: boolean) {
  const times = list.flatMap((v) => [v.an, v.median ?? v.an, v.p90 ?? v.median ?? v.an]);
  if (deadline !== undefined) times.push(deadline);
  const lo = Math.floor((Math.min(...times) - 5) / 15) * 15;
  const hi = Math.ceil((Math.max(...times) + 5) / 15) * 15;
  const step = [15, 30, 60, 120, 240].find((s) => (hi - lo) / s <= (narrow ? 4 : 6)) ?? 480;
  const ticks = [];
  for (let tick = Math.ceil(lo / step) * step; tick <= hi; tick += step) ticks.push(tick);
  const x = (min: number) => `${((Math.min(Math.max(min, lo), hi) - lo) / (hi - lo)) * 100}%`;
  return { lo, hi, step, ticks, x };
}
type Axis = ReturnType<typeof axisOf>;

export default function PlannerPage() {
  const [params] = useSearchParams();
  const setParams = useSetParams();
  const set = (change: Partial<Plan>) => setParams(withPlan(change));
  const narrow = useNarrow();
  const f = readPlan(params);
  const datenstand = useDatenstand();
  const first = datenstand.data?.plan_erster_tag ?? undefined;
  const last = datenstand.data?.plan_letzter_tag ?? undefined;
  // A weekday means its next date from today on (or from the feed's first day); without a day
  // key, today's weekday.
  const today = berlinToday();
  const from = first && first > today ? first : today;
  const wd = f.datum
    ? weekdayIndex(f.datum)
    : f.wochentag
      ? WEEKDAYS.indexOf(f.wochentag)
      : weekdayIndex(today);
  const datum = f.datum ?? nextOn(from, wd);
  const inside = !!first && !!last && datum >= first && datum <= last;
  const start = minutesOf(f.von);
  const fenster = (minutesOf(f.bis) - start + 1440) % 1440;
  const windowOk = fenster >= WINDOW_MIN && fenster <= WINDOW_MAX;
  const sort = f.sort ?? defaultSort(f.frist);
  const startStation = useStation(f.start, !!f.start);
  const zielStation = useStation(f.ziel, !!f.ziel);
  const query = {
    von: f.start ?? "",
    nach: f.ziel ?? "",
    datum,
    zeit: f.von,
    fenster,
    bezug: f.bezug,
    kategorien: f.g ? [f.g] : undefined,
    max_umstiege: f.umstiege,
    umstieg_min: f.puffer,
    frist: f.frist,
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
  else if (!q.data) body = <Skeleton />;
  else if (q.data === "unavailable")
    body = <EmptyCard title={t("plan.unavailable")} hint={t("plan.unavailableHint")} />;
  else if (q.data === "unknown")
    body = <EmptyCard title={t("station.unknown")} hint={t("station.unknownHint")} />;
  else if (q.data.verbindungen.length === 0)
    body = (
      <EmptyCard title={t("plan.empty")} hint={t("plan.emptyHint")}>
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          {fenster + 60 <= WINDOW_MAX && (
            <button
              type="button"
              className={PRIMARY}
              onClick={() => set({ bis: clock(minutesOf(f.bis) + 60) })}
            >
              {t("plan.empty.wider")}
            </button>
          )}
          {f.umstiege < 3 && (
            <button type="button" className="btn" onClick={() => set({ umstiege: f.umstiege + 1 })}>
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
            <h2 className="text-[17px] font-[620]">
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
          <SortSelect value={sort} onChange={(s) => set({ sort: s })} />
        </div>
        <Legend deadline={!!f.frist} />
        <Results
          list={list}
          data={data}
          f={f}
          datum={datum}
          narrow={narrow}
          dimmed={q.isPlaceholderData}
        />
        <p className="mt-2 text-xs text-text-3">{t("plan.note")}</p>
      </>
    );
  }

  return (
    <Page>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mb-1.5 text-[12.5px] text-text-3">{t("nav.plan")}</div>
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
          datum={datum}
          first={first}
          last={last}
          wd={f.datum ? undefined : wd}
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
        <div className="h-[34px] rounded-xl bg-surface-2" />
        {[1, 2, 3, 4].map((i) => (
          <div key={i} className="h-[78px] rounded-xl bg-surface-2" />
        ))}
      </Pulse>
    </div>
  );
}

const LABEL = "text-xs font-[550] text-text-2";
const INPUT =
  "h-11 w-full min-w-0 rounded-lg border border-border bg-surface px-2.5 tabular-nums focus:border-accent md:h-[38px]";

/** The form: every change writes the URL at once, there is no submit button. */
function Form({
  f,
  set,
  names,
  datum,
  first,
  last,
  wd,
  windowOk,
  narrow,
}: {
  f: Plan;
  set: (change: Partial<Plan>) => void;
  names: { start?: string; ziel?: string };
  datum: string;
  first?: string;
  last?: string;
  /** The pressed weekday chip; none while a date is set. */
  wd?: number;
  windowOk: boolean;
  narrow: boolean;
}) {
  const hint = useId();
  const deadline = useId();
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
  return (
    <form
      aria-label={t("plan.form")}
      onSubmit={(e) => e.preventDefault()}
      className="card flex flex-col gap-4 lg:sticky lg:top-4"
    >
      <div className="relative flex flex-col gap-2">
        <StationField
          id="plan-start"
          label={t("plan.from")}
          name={names.start}
          onPick={(start) => set({ start })}
        />
        <StationField
          id="plan-ziel"
          label={t("plan.to")}
          name={names.ziel}
          onPick={(ziel) => set({ ziel })}
        />
        <button
          type="button"
          aria-label={t("plan.swap")}
          title={t("plan.swap")}
          onClick={() => set({ start: f.ziel, ziel: f.start })}
          className="hit absolute top-1/2 right-10 grid size-8 -translate-y-1/2 cursor-pointer place-items-center rounded-full border border-border bg-surface text-text-2 hover:text-text"
        >
          <Icon name="xfer" className="size-4 rotate-90" />
        </button>
      </div>

      <Field label={t("plan.window")}>
        {/* Reads as a sentence: "Abfahrt zwischen 08:00 und 09:30". */}
        <div className="flex items-center gap-2 text-[13px] text-text-2">
          <Segmented
            label={t("plan.window")}
            options={[
              { value: "ab", label: t("plan.bezug.ab") },
              { value: "an", label: t("plan.bezug.an") },
            ]}
            value={f.bezug}
            onChange={(bezug) => set({ bezug })}
            className="py-1.5 md:p-0"
          />
          <span>{t("plan.between")}</span>
        </div>
        <div className="flex items-center gap-2 text-[13px] text-text-2">
          <TimeField
            label={t("plan.windowStart")}
            value={f.von}
            describedBy={windowOk ? undefined : hint}
            onPick={(von) => von && set({ von })}
          />
          <span>{t("plan.and")}</span>
          <TimeField
            label={t("plan.windowEnd")}
            value={f.bis}
            describedBy={windowOk ? undefined : hint}
            onPick={(bis) => bis && set({ bis })}
          />
        </div>
        {!windowOk && (
          <p id={hint} className="text-[13px] text-r5">
            {t("plan.windowHint")}
          </p>
        )}
      </Field>

      <Field label={t("plan.day")}>
        <div role="group" aria-label={t("plan.weekday")} className="flex flex-wrap gap-1">
          {CHIPS.map(({ code, label }, i) => (
            <button
              key={code}
              type="button"
              aria-pressed={wd === i}
              onClick={() => set({ wochentag: code, datum: undefined })}
              className={`hit h-8 min-w-9 cursor-pointer rounded-[7px] border px-2 font-medium ${
                wd === i
                  ? "border-transparent bg-accent-soft text-accent"
                  : "border-border bg-surface text-text-2 hover:bg-surface-2"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1 text-[13px] text-text-2">
          {t("plan.orDate")}
          <DayField
            label={t("plan.date")}
            value={datum}
            min={first}
            max={last}
            onPick={(d) => set({ datum: d, wochentag: undefined })}
          />
        </div>
      </Field>

      <div className="flex flex-col gap-1.5">
        <label htmlFor={deadline} className={LABEL}>
          {t("plan.deadline")} <span className="font-normal text-text-3">{t("plan.optional")}</span>
        </label>
        <TimeField
          id={deadline}
          value={f.frist}
          optional
          onPick={(frist) => set({ frist: frist || undefined })}
        />
      </div>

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

/** A labelled group of controls. */
const Field = ({ label, children }: { label: string; children: ReactNode }) => (
  <div className="flex flex-col gap-1.5">
    <span className={LABEL}>{label}</span>
    {children}
  </div>
);

/**
 * A native time field that writes only whole times ("HH:MM"), or an emptied field when `optional`.
 * Uncontrolled like `DayField`: React would put the URL's time back while a part is retyped; it
 * follows `value` when that changes by other means, and a rejected entry returns to it on blur.
 */
function TimeField({
  id,
  label,
  value,
  optional,
  describedBy,
  onPick,
}: {
  id?: string;
  label?: string;
  value?: string;
  optional?: boolean;
  describedBy?: string;
  onPick: (v: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const el = input.current;
    if (el && el.value !== (value ?? "") && document.activeElement !== el) el.value = value ?? "";
  }, [value]);
  const ok = (v: string) => /^\d{2}:\d{2}$/.test(v) || (!!optional && v === "");
  return (
    <input
      id={id}
      ref={input}
      type="time"
      aria-label={label}
      aria-describedby={describedBy}
      defaultValue={value}
      onChange={(e) => ok(e.target.value) && onPick(e.target.value)}
      onBlur={(e) => {
        if (!ok(e.target.value)) e.target.value = value ?? "";
      }}
      className={INPUT}
    />
  );
}

function SortSelect({ value, onChange }: { value: PlanSort; onChange: (s: PlanSort) => void }) {
  const id = useId();
  return (
    <div className="flex items-center gap-2 text-[13px] text-text-2">
      <label htmlFor={id}>{t("plan.sort")}</label>
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value as PlanSort)}
        className="h-11 cursor-pointer rounded-lg border border-border bg-surface px-2 text-text md:h-8"
      >
        {PLAN_SORTS.map((s) => (
          <option key={s} value={s}>
            {t(`plan.sort.${s}`)}
          </option>
        ))}
      </select>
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
    <div className="mb-2.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-text-2">
      {item(<i aria-hidden="true" className="h-3.5 w-0.5 bg-text" />, "plan.legend.plan")}
      {item(
        <i aria-hidden="true" className="h-2.5 w-[18px] rounded-sm bg-text-2" />,
        "plan.legend.median",
      )}
      {item(
        <i aria-hidden="true" className="h-2.5 w-[18px] rounded-sm bg-text-2/30" />,
        "plan.legend.p90",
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

const ROW = "grid gap-x-4 gap-y-2 px-4 xl:grid-cols-[170px_minmax(0,1fr)_190px] xl:items-center";

function Results({
  list,
  data,
  f,
  datum,
  narrow,
  dimmed,
}: {
  list: Verbindung[];
  data: Verbindungen;
  f: Plan;
  datum: string;
  narrow: boolean;
  dimmed: boolean;
}) {
  const deadline = f.frist ? minutesOf(f.frist) : undefined;
  const axis = axisOf(list, deadline, narrow);
  // The open row by its connection, so a new sort or new data keeps the same one open.
  const [open, setOpen] = useState<string | null>(null);
  // By departure, for the safer later connection of an expanded row.
  const byDeparture = [...list].sort((a, b) => a.ab - b.ab);
  return (
    <div
      className={`overflow-hidden rounded-xl border border-border bg-surface transition-opacity ${dimmed ? "opacity-60" : ""}`}
    >
      <div aria-hidden="true" className={`${ROW} h-[34px] border-b border-border bg-surface-2`}>
        <span className="max-xl:hidden" />
        <div className="relative h-full text-[11.5px] text-text-3 tabular-nums">
          {/* A tick label under the deadline's label would show through it. */}
          {axis.ticks
            .filter((tick) => deadline === undefined || Math.abs(tick - deadline) > axis.step / 3)
            .map((tick) => (
              <span
                key={tick}
                className="absolute top-[9px] -translate-x-1/2"
                style={{ left: axis.x(tick) }}
              >
                {formatMinutes(tick)}
              </span>
            ))}
          {deadline !== undefined && (
            <span
              data-testid="deadline"
              className="absolute bottom-[-1px] -translate-x-1/2 rounded-t-md border border-b-0 border-border bg-surface px-1.5 py-px text-[11px] font-[650] text-text"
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
              f={f}
              datum={datum}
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

/** The line names of a leg: a merged leg ("IC 55 / ICE 43") is one badge per train. */
const Trains = ({ v }: { v: Verbindung }) => (
  <span className="flex flex-wrap items-center gap-1">
    {v.teilstrecken.map((leg, i) => (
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
    ))}
  </span>
);

function Row({
  v,
  f,
  datum,
  data,
  axis,
  deadline,
  open,
  onToggle,
  later,
}: {
  v: Verbindung;
  f: Plan;
  datum: string;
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
          className="hit flex min-h-11 cursor-pointer flex-col items-start gap-1 text-left"
        >
          <span className="flex items-baseline gap-1.5 tabular-nums">
            <span data-testid="dep" className="text-[17px] font-[650]">
              {formatMinutes(v.ab)}
            </span>
            <span className="text-[13px] font-medium text-text-3">→ {formatMinutes(v.an)}</span>
          </span>
          <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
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
        {none ? (
          <i aria-hidden="true" className="hatch block h-10 rounded-md" />
        ) : (
          <Band v={v} axis={axis} deadline={deadline} />
        )}
        <div className="flex flex-col gap-1 text-[13px]">
          {none ? (
            <p className="text-text-2">{t("plan.noHistory")}</p>
          ) : (
            <>
              {/* The median and the P90 as text: the band's text alternative. A failed day is a
                  cancellation or a missed transfer without a later train of the same line. */}
              <p className={grey}>
                {v.median === null ? (
                  t("plan.medianNone")
                ) : (
                  <>
                    {tx("plan.median", {
                      time: <b className="font-[650] tabular-nums">{formatMinutes(v.median)}</b>,
                    })}
                    {" · "}
                    {v.p90 === null
                      ? t("plan.sentenceNone")
                      : tx("plan.sentence", {
                          time: (
                            <b className="text-[15px] font-[650] tabular-nums">
                              {formatMinutes(v.p90)}
                            </b>
                          ),
                        })}
                  </>
                )}
              </p>
              {f.frist && v.frist_anteil !== null && (
                <p className={thin ? "text-text-3" : "text-text-2"}>
                  {tx("plan.deadlineShare", {
                    time: formatMinutes(minutesOf(f.frist)),
                    share: <b className={thin ? "" : "text-text"}>{pct(v.frist_anteil)}</b>,
                  })}
                </p>
              )}
              <Chips v={v} puffer={f.puffer} />
              {thin && (
                <p className="text-xs text-text-2">
                  <span aria-hidden="true">◌ </span>
                  {t("plan.low", { n: int(v.n) })}
                </p>
              )}
              {v.unabhaengig && <p className="text-xs text-text-2">{t("plan.independent")}</p>}
            </>
          )}
        </div>
      </div>
      {open && (
        <Details id={id} v={v} datum={datum} data={data} later={later} deadline={deadline} />
      )}
    </li>
  );
}

/**
 * The arrival band on the shared axis: a tick at the planned arrival, a strong bar to the median, a
 * light bar to the P90 (to the axis end when the P90 or median is a failed day), the deadline dashed.
 * Coloured by the deadline share when there is one, else by punctuality; a thin sample is hatched.
 * The sentence beside it says the same, so the band is hidden from screen readers.
 */
// shortcut: the band stops at the P90 and the design's 20-dot plot is left out, since the API sends
// only the median and the P90; add both with more quantiles in /verbindungen
function Band({ v, axis, deadline }: { v: Verbindung; axis: Axis; deadline?: number }) {
  const cls =
    deadline !== undefined && v.frist_anteil !== null
      ? deadlineClass(v.frist_anteil)
      : v.puenktlich === null
        ? 5
        : classOf("puenktlich", Math.round(v.puenktlich * 100));
  const fill = v.wenig_daten ? "hatch border border-text-3" : FILL.r[cls - 1];
  const strongEnd = v.median ?? v.an;
  const lightEnd = v.p90 ?? axis.hi;
  const span = (a: number, b: number) => ({
    left: axis.x(Math.min(a, b)),
    width: `max(3px, calc(${axis.x(Math.max(a, b))} - ${axis.x(Math.min(a, b))}))`,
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
      {v.median !== null && (
        <i
          className={`absolute top-1/2 -mt-2 h-4 rounded-l ${fill}`}
          style={span(v.an, strongEnd)}
        />
      )}
      <i
        className={`absolute top-1/2 -mt-2 h-4 rounded-r opacity-35 ${fill}`}
        style={span(strongEnd, lightEnd)}
      />
      <i
        className="absolute top-1/2 -mt-[13px] h-[26px] w-0.5 -translate-x-px rounded-sm bg-text"
        style={{ left: axis.x(v.an) }}
      />
      {deadline !== undefined && (
        <i
          className="absolute -top-3 -bottom-3 border-l-2 border-dashed border-text opacity-75"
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
    <div className="flex flex-wrap gap-1">
      {v.ausfallrisiko !== null && (
        <span
          className={`${CHIP} text-cancel`}
          title={t("plan.cancelChip", { share: pct(v.ausfallrisiko) })}
        >
          <span className="sr-only">{t("plan.cancelChip", { share: pct(v.ausfallrisiko) })}</span>
          <span aria-hidden="true">✕ {pct(v.ausfallrisiko)}</span>
        </span>
      )}
      {v.wechsel.map((w, i) => {
        const at = v.teilstrecken[i];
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
        <span className={`${CHIP} border-transparent text-text-3`}>n = {int(v.n)}</span>
      )}
    </div>
  );
}

/** The day type of the sample (SPEC F3.3). */
// shortcut: the weekday alone names it, so a nationwide holiday on a weekday reads Mo–Fr although the API counted it as a Sunday; serve the day type in /verbindungen if that misleads
const dayType = (datum: string): MessageKey =>
  (["plan.daytype.samstag", "plan.daytype.sonntag"] as const)[weekdayIndex(datum) - 5] ??
  "plan.daytype.werktag";

/** The expanded row: the legs, each transfer in a sentence, a safer later connection, the meta line. */
function Details({
  id,
  v,
  datum,
  data,
  later,
  deadline,
}: {
  id: string;
  v: Verbindung;
  datum: string;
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
    t(dayType(datum)),
    data.stichprobe_von &&
      data.stichprobe_bis &&
      formatDays(data.stichprobe_von, data.stichprobe_bis),
  ].filter(Boolean);
  return (
    <div id={id} role="region" aria-label={t("plan.route")} className="px-4 pb-4">
      <div className="flex flex-col gap-1 rounded-xl border border-border bg-surface p-3 text-[13px]">
        {v.teilstrecken.map((leg, i) => {
          const next = v.teilstrecken[i + 1];
          const w = v.wechsel[i];
          const ok = w && held(w.risiko);
          return (
            <Fragment key={i}>
              <Stop time={leg.ab} station={leg.von_name}>
                {leg.linie.split(" / ").map((name) => (
                  <Badge key={name}>{name}</Badge>
                ))}
              </Stop>
              <Stop time={leg.an} station={leg.nach_name} />
              {next && w && (
                <p className="my-1 ml-[60px] rounded-lg bg-surface-2 px-3 py-2">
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
            </Fragment>
          );
        })}
      </div>
      {safer && (
        <p className="mt-2 text-[13px] font-medium text-accent">
          {safer.umstiege === 0
            ? t("plan.alternativeDirect", {
                time: formatMinutes(safer.ab),
                diff: signed(safer.an - v.an),
              })
            : t("plan.alternative", {
                time: formatMinutes(safer.ab),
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
