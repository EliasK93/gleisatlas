import { expect, test, type Page } from "@playwright/test";
import {
  fontsReady,
  mockApi,
  NOT_FOUND,
  queryOf,
  tagesverlaufFixture,
  zeitverlaufFixture,
} from "./fixtures";

// Scale tokens from theme.css as the browser reports them.
const CANCEL = "rgb(93, 102, 117)";

const chart = (page: Page, name = "Pünktlichkeit pro Monat") =>
  page.getByRole("img", { name, exact: true });
const segments = (page: Page) => page.getByTestId("segment");
const dashed = (page: Page) => page.locator('[data-testid="segment"][stroke-dasharray]');
const tip = (page: Page) => page.getByRole("tooltip");
const requests = (all: URL[], path = "/zeitverlauf") => all.filter((u) => u.pathname === path);
/** The query of the latest /zeitverlauf (or /tagesverlauf) request. */
const lastQuery = (all: URL[], path = "/zeitverlauf") => queryOf(requests(all, path).at(-1));
const DAY = "Pünktlichkeit pro Tag";
const MONTHLY = "/muster/zeitverlauf?z=monat";
const LINE = "linie=RE+1%3A8000207";
/** The plot's lower edge in px: the SVG is 260 px high and the month labels take 22 px. */
const PLOT_BOTTOM = 238;

/** The fixture with 20 stops in 2026-05, half of them cancelled: 10 arrivals, too few for delays. */
const fewArrivals = (e: string | null, l: string | null) => {
  const data = zeitverlaufFixture(e, l);
  return {
    ...data,
    monate: data.monate.map((m) =>
      m.monat === "2026-05" ? { ...m, n: 20, ausfallquote: 0.5 } : m,
    ),
  };
};

test.describe("desktop", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("the request is nationwide by default and the title names the selection", async ({
    page,
  }) => {
    const all = await mockApi(page);
    await page.goto(MONTHLY);
    await expect(chart(page)).toBeVisible();
    expect(lastQuery(all)).toEqual({ gattung: "alle" });
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Zeitverlauf");
    await expect(page.getByRole("main")).toContainText("Deutschland gesamt");
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?z=monat$/);
  });

  test("the period picker is gone and the meta line says all months", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?von=2026-01&z=monat");
    await expect(chart(page)).toBeVisible();
    await expect(page.getByLabel("Zeitraum von")).toHaveCount(0);
    await expect(page.getByLabel("Zeitraum bis")).toHaveCount(0);
    await expect(page.getByText(/alle Monate/)).toBeVisible();
    // Another page's keys stay in the link.
    await expect(page).toHaveURL(/von=2026-01/);
  });

  test("a station and the category go into the request", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto("/muster/zeitverlauf?bhf=8000207&g=fern&z=monat");
    await expect(chart(page)).toBeVisible();
    expect(lastQuery(all)).toEqual({ eva: "8000207", gattung: "fern" });
    await expect(page.getByRole("main")).toContainText("Köln Hbf");
  });

  test("a line wins over a station, which is dropped; the line chip is removable", async ({
    page,
  }) => {
    const all = await mockApi(page);
    await page.goto(`/muster/zeitverlauf?${LINE}&bhf=8000207&g=fern`);
    await expect(chart(page)).toBeVisible();
    await expect(page).toHaveURL(`/muster/zeitverlauf?g=fern&${LINE}`);
    expect(lastQuery(all)).toEqual({ linie: "RE 1:8000207", gattung: "fern" });
    const chip = page.getByText(/^Linie:/);
    await expect(chip).toContainText("RE 1 · Köln Hbf");
    await page.getByRole("button", { name: "Linie entfernen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?g=fern$/);
    await expect(chip).toContainText("Alle");
    await expect(page.getByRole("button", { name: "Linie entfernen" })).toHaveCount(0);
    // Without the line the page is back in the day view.
    await expect.poll(() => lastQuery(all, "/tagesverlauf")).toEqual({ gattung: "fern" });
  });

  test("picking a station while a line is set replaces the line", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto(`/muster/zeitverlauf?${LINE}`);
    await expect(page.getByText(/^Linie:/)).toContainText("RE 1 · Köln Hbf");
    await page.getByRole("button", { name: /^Bahnhof/ }).click();
    await page.getByRole("combobox", { name: "Bahnhof suchen" }).fill("köln");
    await page.getByRole("option", { name: /Köln Hbf/ }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?bhf=8000207$/);
    await expect(page.getByText(/^Linie:/)).toContainText("Alle");
    await expect(page.getByRole("button", { name: "Linie entfernen" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Köln Hbf");
    // Without the line the page is back in the day view.
    await expect
      .poll(() => lastQuery(all, "/tagesverlauf"))
      .toEqual({ eva: "8000207", gattung: "alle" });
  });

  test("the Linie chip opens a line picker; a pick sets the line, drops the station and asks for its series", async ({
    page,
  }) => {
    const all = await mockApi(page);
    await page.goto("/muster/zeitverlauf?bhf=8000207&g=fern");
    await expect(chart(page, DAY)).toBeVisible();
    await page.getByRole("button", { name: /^Linie:\s*Alle$/ }).click();
    const field = page.getByRole("combobox", { name: "Linie suchen" });
    await expect(field).toBeFocused();
    await expect(field).toHaveAttribute("placeholder", "Linie suchen …");
    // Only lines: the stations containing an s stay out, and so do the group labels.
    await field.fill("s");
    const options = page.getByRole("listbox", { name: "Linie" }).getByRole("option");
    await expect(options).toHaveCount(2);
    await expect(options.first()).toContainText("S6 Essen Hbf – Köln-Worringen");
    await expect(page.getByRole("listbox", { name: "Linie" }).getByRole("group")).toHaveCount(0);
    expect(all.some((u) => u.pathname === "/suche" && u.searchParams.get("q") === "s")).toBe(true);
    await field.fill("re57");
    await options.getByText("RE57 Dortmund Hbf – Warburg (Westf)").click();
    await expect(page).toHaveURL("/muster/zeitverlauf?g=fern&linie=RE57%3A08000080");
    await expect.poll(() => lastQuery(all)).toEqual({ linie: "RE57:08000080", gattung: "fern" });
    await expect(page.getByText(/^Linie:/)).toContainText("RE57 · Köln Hbf");
    await expect(field).toBeHidden();
  });

  test("with a line set, its chip opens the picker to change the line", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto(`/muster/zeitverlauf?${LINE}`);
    await page.getByRole("button", { name: /^Linie:/ }).click();
    const field = page.getByRole("combobox", { name: "Linie suchen" });
    await field.fill("s 60");
    await field.press("Enter");
    await expect(page).toHaveURL("/muster/zeitverlauf?linie=S60%3A08000096");
    await expect.poll(() => lastQuery(all)).toEqual({ linie: "S60:08000096", gattung: "alle" });
    await expect(page.getByText(/^Linie:/)).toContainText("S60 · Köln Hbf");
  });

  test("the line picker says when no line matches", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    await page.getByRole("button", { name: /^Linie:\s*Alle$/ }).click();
    await page.getByRole("combobox", { name: "Linie suchen" }).fill("köln");
    await expect(page.getByText("Keine Linie gefunden")).toBeVisible();
  });

  test("a median below zero stays inside the plot", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, (e, l) => {
      const data = zeitverlaufFixture(e, l);
      const below = (m: (typeof data.monate)[number]) =>
        m.median === null ? m : { ...m, median: -1, p90: 1 + (m.n % 7) };
      return { ...data, monate: data.monate.map(below) };
    });
    await page.goto("/muster/zeitverlauf?z=monat&k=median");
    const points = chart(page, "Verspätung pro Monat").getByTestId("point");
    await expect(points).toHaveCount(26);
    const ys = await points.evaluateAll((all) => all.map((p) => Number(p.getAttribute("cy"))));
    for (const y of ys) expect(y).toBeLessThanOrEqual(PLOT_BOTTOM);
    await expect(chart(page, "Verspätung pro Monat").getByText("-5 min")).toBeVisible();
  });

  test("a month with too few arrivals follows the low-data rule everywhere", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, fewArrivals);
    await page.goto(MONTHLY);
    const svg = chart(page);
    await expect(svg.getByTestId("point")).toHaveCount(26);
    // Hollow: 2025-02, 2025-06 (gap hours) and the new month. Dashed: two segments each.
    await expect(svg.locator("circle.fill-surface")).toHaveCount(3);
    await expect(dashed(page)).toHaveCount(6);
    await page.getByTestId("zv-2026-05").hover();
    await expect(tip(page)).toHaveText("Mai 26 · n = 20 · zu wenig Daten");
    await page.getByRole("button", { name: "Typische Verspätung", exact: true }).click();
    await page.getByTestId("zv-2026-05").hover();
    await expect(tip(page)).toHaveText("Mai 26 · n = 20 · zu wenig Daten");
    // The cancellation rate counts all stops, so it still has its value.
    const bars = chart(page, "Ausfallquote pro Monat");
    await fontsReady(page);
    await bars.scrollIntoViewIfNeeded();
    await page.getByTestId("zc-2026-05").hover();
    await expect(tip(page)).toContainText("50");
    await expect(tip(page)).not.toContainText("zu wenig");
  });

  test("an unknown line has its own state with a way back", async ({ page }) => {
    const all = await mockApi(
      page,
      undefined,
      undefined,
      undefined,
      undefined,
      undefined,
      (e, l) => (l ? NOT_FOUND : zeitverlaufFixture(e, l)),
    );
    await page.goto(`/muster/zeitverlauf?g=fern&${LINE}`);
    await expect(page.getByText("Diese Linie gibt es in den Daten nicht (mehr)")).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
    await page.getByRole("button", { name: "Auswahl entfernen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?g=fern$/);
    await expect(chart(page, DAY)).toBeVisible();
    expect(lastQuery(all, "/tagesverlauf")).toEqual({ gattung: "fern" });
  });

  test("an unknown station has its own state with a way back", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, (e, l) =>
      e ? NOT_FOUND : zeitverlaufFixture(e, l),
    );
    await page.goto("/muster/zeitverlauf?bhf=9999999&z=monat");
    await expect(page.getByText("Diesen Bahnhof kennen wir nicht")).toBeVisible();
    await page.getByRole("button", { name: "Auswahl entfernen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?z=monat$/);
    await expect(chart(page)).toBeVisible();
  });

  test("an unknown station in the day view has its own state with a way back", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, undefined, (e) =>
      e ? NOT_FOUND : tagesverlaufFixture(e),
    );
    await page.goto("/muster/zeitverlauf?bhf=9999999");
    await expect(page.getByText("Diesen Bahnhof kennen wir nicht")).toBeVisible();
    await page.getByRole("button", { name: "Auswahl entfernen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf$/);
    await expect(chart(page, DAY)).toBeVisible();
  });

  test("one point per month with data, a hole at n = 0, dashes for low n and gaps", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    const svg = chart(page);
    await expect(svg).toBeVisible();
    // 27 months, one of them empty.
    await expect(svg.getByTestId("point")).toHaveCount(26);
    // 26 neighbours, two of them touch the hole; two more touch 2025-02 and two 2025-06.
    await expect(segments(page)).toHaveCount(24);
    await expect(dashed(page)).toHaveCount(4);
    await expect(svg.getByTestId("band")).toHaveCount(0);
  });

  test("markers sit at the timetable changes and at the start of full coverage", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    const svg = chart(page);
    await expect(svg.getByText("Fahrplanwechsel")).toHaveCount(2);
    await expect(svg.getByText("Datenbasis erweitert")).toHaveCount(1);
    await expect(svg.getByText("ab hier alle Bahnhöfe")).toHaveCount(0);
    // The note names the months from /datenstand: the one before full coverage, and the first.
    await expect(
      page.getByText("Bis Okt 25 nur rund 130 große Bahnhöfe, ab Nov 25 alle", { exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    await expect(page.getByText(/rund 130 große Bahnhöfe/)).toHaveCount(0);
  });

  test("the notes under the chart stand in a column, with the table toggle on the first line", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await expect(chart(page)).toBeVisible();
    await fontsReady(page);
    const dashedNote = page.getByText(/^Gestrichelt oder schraffiert/);
    const coverage = page.getByText(/^Bis Okt 25 nur rund 130/);
    const toggle = page.getByRole("button", { name: "Als Tabelle anzeigen" });
    const [a, b, c] = [dashedNote, coverage, toggle].map((l) => l.boundingBox());
    const [first, second, button] = [(await a)!, (await b)!, (await c)!];
    // One note under the other, flush left; the toggle is on the right of the first line.
    expect(second.x).toBeCloseTo(first.x, 0);
    expect(second.y).toBeGreaterThan(first.y + first.height - 2);
    expect(button.x).toBeGreaterThan(first.x + first.width);
    expect(button.y).toBeLessThan(second.y);
  });

  test("the coverage marker is left out when the range starts at full coverage", async ({
    page,
  }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, (e, l) => {
      const data = zeitverlaufFixture(e, l);
      return { ...data, monate: data.monate.filter((m) => m.monat >= "2025-11") };
    });
    await page.goto(MONTHLY);
    const svg = chart(page);
    await expect(svg.getByText("Fahrplanwechsel")).toHaveCount(1);
    await expect(svg.getByText("Datenbasis erweitert")).toHaveCount(0);
    await expect(page.getByText(/rund 130 große Bahnhöfe/)).toHaveCount(0);
  });

  test("the delay metric draws the median line with a band up to P90", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await page.getByRole("button", { name: "Typische Verspätung", exact: true }).click();
    await expect(page).toHaveURL(/[?&]k=median/);
    const svg = chart(page, "Verspätung pro Monat");
    await expect(svg).toBeVisible();
    // Two runs of months with data, on both sides of the hole.
    await expect(svg.getByTestId("band")).toHaveCount(2);
    await expect(svg.getByTestId("point")).toHaveCount(26);
    await expect(svg.getByText("10 min")).toBeVisible();
  });

  test("hovering a month shows its value, n and the missing hours", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await expect(chart(page)).toBeVisible();
    await page.getByTestId("zv-2026-03").hover();
    await expect(tip(page)).toHaveText("Mär 26 · 78 % pünktlich · n = 1.240");
    await page.getByTestId("zv-2025-06").hover();
    await expect(tip(page)).toContainText("Jun 25 · ");
    await expect(tip(page)).toContainText("12 h ohne vollständige Daten");
    await page.getByTestId("zv-2024-10").hover();
    await expect(tip(page)).toHaveText("Okt 24 · keine Daten");
    await page.getByTestId("zv-2025-02").hover();
    await expect(tip(page)).toContainText("n = 9");
    await expect(tip(page)).toContainText("zu wenig Daten");
  });

  test("a tap outside clears the tooltip", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await page.getByTestId("zv-2026-03").click();
    await expect(tip(page)).toBeVisible();
    await page.getByRole("heading", { level: 1 }).click();
    await expect(tip(page)).toHaveCount(0);
  });

  test("the cancellation rate has its own bar chart on the same months", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    const bars = chart(page, "Ausfallquote pro Monat");
    await expect(bars).toBeVisible();
    await expect(bars.getByTestId("bar")).toHaveCount(26);
    await expect(bars.getByTestId("bar").first()).toHaveCSS("fill", CANCEL);
    // The thin months (2025-02 with 9 stops and gap hours, 2025-06 with gap hours) are hatched at
    // full opacity, not faded: lightness means nothing in a dark theme, the pattern reads in both.
    const hatched = bars.locator('[data-testid="bar"][fill^="url("]');
    await expect(hatched).toHaveCount(2);
    await expect(bars.locator('[data-testid="bar"][fill-opacity]')).toHaveCount(0);
    await expect(bars.locator("pattern line")).toHaveCSS("stroke", CANCEL);
    // A scroll clears the tooltip, so bring the chart into view first.
    await fontsReady(page);
    await bars.scrollIntoViewIfNeeded();
    await page.getByTestId("zc-2026-03").hover();
    await expect(tip(page)).toContainText("Mär 26 · ");
    await expect(tip(page)).toContainText("ausgefallen");
  });

  test("the table mode lists every month with its values, n and gap hours", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    await expect(chart(page)).toHaveCount(0);
    const table = page.getByRole("table");
    await expect(table.locator("tbody tr")).toHaveCount(27);
    for (const head of ["Monat", "Pünktlichkeit", "Ausfälle", "Stichprobe", "Stunden mit Lücken"])
      await expect(table.getByRole("columnheader", { name: head })).toBeVisible();
    const march = table.getByRole("row", { name: /Mär 26/ });
    for (const text of ["78 %", "1.240"]) await expect(march).toContainText(text);
    await expect(table.getByRole("row", { name: /Jun 25/ })).toContainText("12");
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    await expect(chart(page)).toBeVisible();
  });

  test("a series without a single stop shows an empty state", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, (e, l) => {
      const data = zeitverlaufFixture(e, l);
      return {
        ...data,
        monate: data.monate.map((m) => ({
          monat: m.monat,
          n: 0,
          ausfallquote: null,
          median: null,
          p90: null,
          puenktlich: null,
        })),
      };
    });
    await page.goto("/muster/zeitverlauf?g=fern&z=monat");
    await expect(page.getByText("Noch keine Monatsdaten")).toBeVisible();
    await page.getByRole("button", { name: "Filter zurücksetzen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf$/);
  });

  test("the sidebar marks Zeitverlauf and keeps the filters in its link", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?g=fern");
    const link = page
      .getByRole("navigation", { name: "Hauptnavigation" })
      .getByRole("link", { name: "Zeitverlauf" });
    await expect(link).toHaveAttribute("aria-current", "page");
    await expect(link).toHaveAttribute("href", "/muster/zeitverlauf?g=fern");
  });

  test("a filter change keeps the page mounted", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?z=monat&k=median");
    const title = page.getByRole("heading", { level: 1 });
    await expect(chart(page, "Verspätung pro Monat")).toBeVisible();
    await title.evaluate((el) => (el.dataset.mark = "kept"));
    await page.getByLabel("Gattung:").selectOption("fern");
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?g=fern&z=monat&k=median$/);
    await expect(title).toHaveAttribute("data-mark", "kept");
  });
});

const view = (page: Page) => page.getByRole("group", { name: "Auflösung" });
const trend = (page: Page, name = DAY) => chart(page, name).getByTestId("trend");

test.describe("day view", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("is the default and requests /tagesverlauf, not /zeitverlauf", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    await expect(chart(page, DAY)).toBeVisible();
    expect(lastQuery(all, "/tagesverlauf")).toEqual({ gattung: "alle" });
    expect(requests(all)).toHaveLength(0);
    await expect(page.getByRole("main")).toContainText("Deutschland gesamt");
    await expect(page.getByText(/alle Tage/)).toBeVisible();
    await expect(view(page).getByRole("button", { name: "Tag" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(page).toHaveURL(/\/muster\/zeitverlauf$/);
  });

  test("the switch writes z=monat and requests /zeitverlauf, and switching back drops it", async ({
    page,
  }) => {
    const all = await mockApi(page);
    await page.goto("/muster/zeitverlauf?g=fern");
    await expect(chart(page, DAY)).toBeVisible();
    await view(page).getByRole("button", { name: "Monat" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?g=fern&z=monat$/);
    await expect(chart(page)).toBeVisible();
    expect(lastQuery(all)).toEqual({ gattung: "fern" });
    await expect(view(page).getByRole("button", { name: "Monat" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await view(page).getByRole("button", { name: "Tag" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?g=fern$/);
    await expect(chart(page, DAY)).toBeVisible();
  });

  test("a line URL has no switch and stays monthly", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto(`/muster/zeitverlauf?${LINE}`);
    await expect(chart(page)).toBeVisible();
    await expect(view(page)).toHaveCount(0);
    expect(lastQuery(all)).toEqual({ linie: "RE 1:8000207", gattung: "alle" });
    expect(requests(all, "/tagesverlauf")).toHaveLength(0);
  });

  test("a line URL drops the view key", async ({ page }) => {
    await mockApi(page);
    await page.goto(`/muster/zeitverlauf?${LINE}&z=monat`);
    await expect(chart(page)).toBeVisible();
    await expect(page).toHaveURL(`/muster/zeitverlauf?${LINE}`);
  });

  test("the station and the category reach the request", async ({ page }) => {
    const all = await mockApi(page);
    await page.goto("/muster/zeitverlauf?bhf=8000207&g=fern");
    await expect(chart(page, DAY)).toBeVisible();
    expect(lastQuery(all, "/tagesverlauf")).toEqual({ eva: "8000207", gattung: "fern" });
    await expect(page.getByRole("main")).toContainText("Köln Hbf");
  });

  test("another station shows the skeleton until its own series arrives", async ({ page }) => {
    await mockApi(page);
    let release = () => {};
    const held = new Promise<void>((done) => (release = done));
    await page.route(
      (url) => url.pathname === "/tagesverlauf" && url.searchParams.get("eva") === "8000105",
      async (route) => {
        await held;
        await route.fallback();
      },
    );
    await page.goto("/muster/zeitverlauf?bhf=8000207");
    await expect(chart(page, DAY)).toBeVisible();
    await page.evaluate(() => {
      history.pushState(null, "", "/muster/zeitverlauf?bhf=8000105");
      dispatchEvent(new PopStateEvent("popstate"));
    });
    await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Frankfurt");
    await expect(
      page.getByRole("status").filter({ hasText: "Daten werden geladen" }),
    ).toBeVisible();
    await expect(chart(page, DAY)).toHaveCount(0);
    release();
    await expect(chart(page, DAY)).toBeVisible();
  });

  test("the trend is drawn as one bold line, the days as thin segments", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    const svg = chart(page, DAY);
    await expect(svg).toBeVisible();
    await expect(trend(page)).toHaveCount(1);
    await expect(trend(page)).toHaveAttribute("stroke-width", "2.5");
    // 822 days, one without stops: its two neighbours' segments are missing.
    await expect(svg.getByTestId("segment")).toHaveCount(819);
    await expect(svg.getByTestId("segment").first()).toHaveAttribute("stroke-width", "1");
    await expect(svg.getByTestId("point")).toHaveCount(0);
    // Both timetable changes lie in the 822 days; the axis names months, never days.
    await expect(svg.getByText("Fahrplanwechsel")).toHaveCount(2);
    const labels = await svg.locator("text").allTextContents();
    expect(labels.filter((l) => /^\p{L}{3} \d\d$/u.test(l)).length).toBeGreaterThanOrEqual(8);
    expect(labels.some((l) => /\d\d\.\d\d\.\d{4}/.test(l))).toBe(false);
    await expect(svg.getByText("Datenbasis erweitert")).toHaveCount(1);
  });

  test("the delay view draws the median trend with a band up to the P90 trend", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?k=median");
    const svg = chart(page, "Verspätung pro Tag");
    await expect(svg).toBeVisible();
    await expect(svg.getByTestId("band")).toHaveCount(1);
    await expect(trend(page, "Verspätung pro Tag")).toHaveCount(1);
    await expect(chart(page, "Ausfallquote pro Tag")).toBeVisible();
  });

  test("the P90 view draws the P90 as the line, with the band reaching down to the median", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?z=monat&k=median");
    const medianPoint = chart(page, "Verspätung pro Monat").getByTestId("point").nth(1);
    const medianY = Number(await medianPoint.getAttribute("cy"));
    await page.goto("/muster/zeitverlauf?z=monat&k=p90");
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?z=monat&k=p90$/);
    const svg = chart(page, "Verspätung pro Monat");
    await expect(svg.getByTestId("band")).toHaveCount(2);
    // The same month's point lies higher: the P90 is above the median.
    const p90Y = Number(await svg.getByTestId("point").nth(1).getAttribute("cy"));
    expect(p90Y).toBeLessThan(medianY);
    await expect(
      page.getByText("Linie: schlechteste 10 % (P90) · Band: hinunter zur typischen Verspätung"),
    ).toBeVisible();
    await page.goto("/muster/zeitverlauf?k=p90");
    await expect(trend(page, "Verspätung pro Tag")).toHaveCount(1);
    await expect(
      page.getByText("Band: Trend hinunter zur typischen Verspätung (Median)"),
    ).toBeVisible();
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    const heads = page.getByRole("table").getByRole("columnheader");
    await expect(heads).toContainText([
      "Tag",
      "Typische Verspätung",
      "Schlechteste 10 %",
      "Ausfälle",
    ]);
  });

  test("the cancellation view has the cancellation rate as its only chart", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf?k=ausfall");
    await expect(page).toHaveURL(/\/muster\/zeitverlauf\?k=ausfall$/);
    const svg = chart(page, "Ausfallquote pro Tag");
    await expect(svg).toBeVisible();
    await expect(svg.getByTestId("trend")).toHaveCount(1);
    await expect(page.getByRole("img", { name: /pro Tag$/ })).toHaveCount(1);
    await expect(
      page.getByRole("heading", { level: 2, name: "Ausfallquote pro Tag" }),
    ).toBeVisible();
    await page.goto("/muster/zeitverlauf?z=monat&k=ausfall");
    await expect(chart(page, "Ausfallquote pro Monat").getByTestId("bar")).toHaveCount(26);
    await expect(page.getByRole("img", { name: /pro Monat$/ })).toHaveCount(1);
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    const heads = page.getByRole("table").getByRole("columnheader");
    await expect(heads).toContainText([
      "Monat",
      "Ausfälle",
      "Stichprobe (n)",
      "Stunden mit Lücken",
    ]);
  });

  test("the day with missing hours and the day with little data are dashed", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    const svg = chart(page, DAY);
    // Two segments each: the day before and the day after.
    await expect(svg.locator('[data-testid="segment"][stroke-dasharray]')).toHaveCount(4);
    await page.getByTestId("zv-2026-03-14").hover();
    await expect(tip(page)).toContainText("Sa., 14.03.2026");
    await expect(tip(page)).toContainText("6 h ohne vollständige Daten");
  });

  test("hovering a day shows its date, value, trend, n and the missing hours", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    await expect(chart(page, DAY)).toBeVisible();
    await page.getByTestId("zv-2026-03-10").hover();
    await expect(tip(page)).toHaveText("Di., 10.03.2026 · 78 % pünktlich · Trend 80 % · n = 1.240");
    await page.getByTestId("zv-2026-03-20").hover();
    await expect(tip(page)).toContainText("Fr., 20.03.2026");
    await expect(tip(page)).toContainText("n = 9 · zu wenig Daten");
    await expect(tip(page)).not.toContainText("pünktlich");
    await page.getByTestId("zv-2025-01-10").hover();
    await expect(tip(page)).toContainText("Fr., 10.01.2025 · keine Daten");
  });

  test("the cancellation chart has its own daily line and trend", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    const svg = chart(page, "Ausfallquote pro Tag");
    await expect(svg).toBeVisible();
    await expect(trend(page, "Ausfallquote pro Tag")).toHaveCount(1);
    await expect(trend(page, "Ausfallquote pro Tag")).toHaveCSS("stroke", CANCEL);
    await fontsReady(page);
    await svg.scrollIntoViewIfNeeded();
    await page.getByTestId("zc-2026-03-10").hover();
    await expect(tip(page)).toContainText("10.03.2026 · ");
    await expect(tip(page)).toContainText("ausgefallen");
  });

  test("the table mode has a row per day", async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    await expect(chart(page, DAY)).toHaveCount(0);
    const table = page.getByRole("table");
    await expect(table.locator("tbody tr")).toHaveCount(822);
    for (const head of ["Tag", "Pünktlichkeit", "Ausfälle", "Stichprobe", "Stunden mit Lücken"])
      await expect(table.getByRole("columnheader", { name: head })).toBeVisible();
    const day = table.getByRole("row", { name: /10\.03\.2026/ });
    for (const text of ["78 %", "1.240"]) await expect(day).toContainText(text);
    await expect(table.getByRole("row", { name: /14\.03\.2026/ })).toContainText("6");
    await page.getByRole("button", { name: "Als Tabelle anzeigen" }).click();
    await expect(chart(page, DAY)).toBeVisible();
  });

  test("a series without a single stop shows an empty state", async ({ page }) => {
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, undefined, (e) => ({
      ...tagesverlaufFixture(e),
      tage: tagesverlaufFixture(e).tage.map((d) => ({
        ...d,
        n: 0,
        ausfallquote: null,
        median: null,
        p90: null,
        puenktlich: null,
      })),
    }));
    await page.goto("/muster/zeitverlauf?g=fern");
    await expect(page.getByText("Noch keine Tagesdaten")).toBeVisible();
    await page.getByRole("button", { name: "Filter zurücksetzen" }).click();
    await expect(page).toHaveURL(/\/muster\/zeitverlauf$/);
  });

  test("the error state recovers on retry", async ({ page }) => {
    let calls = 0;
    await mockApi(page, undefined, undefined, undefined, undefined, undefined, undefined, (e) =>
      calls++ === 0 ? null : tagesverlaufFixture(e),
    );
    await page.goto("/muster/zeitverlauf?g=fern");
    await expect(page.getByRole("alert")).toContainText("Daten konnten nicht geladen werden.");
    await page.getByRole("button", { name: "Erneut versuchen" }).click();
    await expect(chart(page, DAY)).toBeVisible();
    await expect(page).toHaveURL(/[?&]g=fern/);
  });
});

test("the error state keeps the filters and recovers on retry", async ({ page }) => {
  let calls = 0;
  await mockApi(page, undefined, undefined, undefined, undefined, undefined, (e, l) =>
    calls++ === 0 ? null : zeitverlaufFixture(e, l),
  );
  await page.goto("/muster/zeitverlauf?g=fern&z=monat");
  await expect(page.getByRole("alert")).toContainText("Daten konnten nicht geladen werden.");
  await page.getByRole("button", { name: "Erneut versuchen" }).click();
  await expect(chart(page)).toBeVisible();
  await expect(page).toHaveURL(/[?&]g=fern/);
});

test("Teilen copies the link", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await mockApi(page);
  await page.goto("/muster/zeitverlauf?g=fern");
  await page.getByRole("button", { name: "Teilen" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Link kopiert" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(/g=fern$/);
});

test.describe("mobile", { tag: "@phone" }, () => {
  test.skip(({ isMobile }) => !isMobile, "mobile layout");

  test("the charts fit 375 px without sideways scroll and the marker labels do not overlap", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await mockApi(page);
    await page.goto(MONTHLY);
    await expect(chart(page)).toBeVisible();
    await expect(chart(page, "Ausfallquote pro Monat")).toBeVisible();
    // The labels are measured one by one; a swap to Inter in between moves the chart down.
    await fontsReady(page);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
      true,
    );
    for (const name of ["Pünktlichkeit pro Monat", "Ausfallquote pro Monat"]) {
      const box = (await chart(page, name).boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(375);
    }
    const labels = await chart(page)
      .locator("text")
      .filter({ hasText: /Fahrplanwechsel|Datenbasis/ })
      .all();
    expect(labels).toHaveLength(3);
    const boxes = await Promise.all(labels.map((l) => l.boundingBox()));
    for (const [i, a] of boxes.entries())
      for (const b of boxes.slice(i + 1)) {
        const apart =
          a!.x + a!.width <= b!.x ||
          b!.x + b!.width <= a!.x ||
          a!.y + a!.height <= b!.y ||
          b!.y + b!.height <= a!.y;
        expect(apart).toBe(true);
      }
  });

  test("the day view fits 375 px without sideways scroll and shows its trend", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await mockApi(page);
    await page.goto("/muster/zeitverlauf");
    await expect(chart(page, DAY)).toBeVisible();
    await expect(chart(page, "Ausfallquote pro Tag")).toBeVisible();
    await expect(trend(page)).toHaveCount(1);
    await fontsReady(page);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
      true,
    );
    for (const name of [DAY, "Ausfallquote pro Tag"]) {
      const box = (await chart(page, name).boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(375);
    }
    const switchBox = (await view(page).boundingBox())!;
    expect(switchBox.x + switchBox.width).toBeLessThanOrEqual(375);
    // A tap on the switch changes the view here, too.
    await view(page).getByRole("button", { name: "Monat" }).tap();
    await expect(chart(page)).toBeVisible();
    await expect(page).toHaveURL(/\?z=monat$/);
  });

  test("a tap shows a month and a tap outside clears it", async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await page.getByTestId("zv-2026-03").tap();
    await expect(tip(page)).toContainText("Mär 26 · 78 % pünktlich");
    await page.getByRole("heading", { level: 1 }).tap();
    await expect(tip(page)).toHaveCount(0);
  });
});

test("after 5 seconds the skeleton says the server is starting, and counts the seconds", async ({
  page,
}) => {
  await mockApi(page);
  await page.route(
    (url) => url.pathname === "/zeitverlauf",
    () => new Promise(() => {}),
  );
  await page.clock.install();
  await page.goto("/muster/zeitverlauf?z=monat");
  const hint = page.getByText(/Der Server startet gerade \(\d+ s\)/);
  await page.clock.fastForward(4000);
  await expect(hint).toHaveCount(0);
  await page.clock.fastForward(1500);
  await expect(hint).toContainText(/\([56] s\), das kann bis zu einer Minute dauern\./);
  await page.clock.fastForward(3000);
  await expect(hint).toContainText(/\((8|9|10) s\)/);
});

test(
  "Teilen stands beside the title, not on a row of its own",
  { tag: "@phone" },
  async ({ page }) => {
    await mockApi(page);
    await page.goto(MONTHLY);
    await expect(chart(page)).toBeVisible();
    const title = (await page.getByRole("heading", { level: 1 }).boundingBox())!;
    const share = (await page.getByRole("button", { name: "Teilen" }).boundingBox())!;
    expect(share.y).toBeLessThanOrEqual(title.y + 2);
    expect(share.y + share.height).toBeGreaterThan(title.y);
    expect(share.x).toBeGreaterThan(title.x + title.width / 2);
  },
);
