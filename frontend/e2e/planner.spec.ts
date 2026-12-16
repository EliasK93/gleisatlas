import { expect, test, type Locator, type Page } from "@playwright/test";
import {
  datenstandPlan,
  EMPTY_VERBINDUNGEN,
  mockApi,
  mockPlanner,
  PLAN_TODAY,
  queryOf,
  UNAVAILABLE,
  verbindungenFixture,
} from "./fixtures";

/** The browser's clock: Thursday PLAN_TODAY, 07:00 in Berlin, the feed's first day. */
const NOW = new Date(`${PLAN_TODAY}T07:00:00+01:00`);
/** The same day at 10:00, after the default departure time of 08:00. */
const LATE = new Date(`${PLAN_TODAY}T10:00:00+01:00`);
const BASE = "/planen?start=8000207&ziel=8000105";

const results = (page: Page) => page.getByRole("list", { name: "Verbindungen" });
const rows = (page: Page) => results(page).getByRole("listitem");
/** The row that departs at `dep` ("8:20"). */
const row = (page: Page, dep: string) =>
  rows(page).filter({ has: page.getByTestId("dep").filter({ hasText: new RegExp(`^${dep}$`) }) });
const bins = (r: Locator) => r.getByTestId("bin");
const plannerRequests = (requests: URL[]) => requests.filter((u) => u.pathname === "/verbindungen");
const lastQuery = (requests: URL[]) => queryOf(plannerRequests(requests).at(-1));
const group = (page: Page, name: string) => page.getByRole("group", { name, exact: true });
const pressed = (page: Page, name: string, button: string) =>
  group(page, name)
    .getByRole("button", { name: button, exact: true })
    .and(page.locator('[aria-pressed="true"]'));
const press = (page: Page, name: string, button: string) =>
  group(page, name).getByRole("button", { name: button, exact: true }).click();
const noScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
/** The page's query string, decoded: the app writes ":" as "%3A", as URLSearchParams does. */
const shown = (page: Page) => decodeURIComponent(new URL(page.url()).search);
const queryMatches = (page: Page, re: RegExp) => expect.poll(() => shown(page)).toMatch(re);
/** The top edges of the buttons of a group, rounded: one value means one line. */
const lines = (g: Locator) =>
  g
    .getByRole("button")
    .evaluateAll((els) => [...new Set(els.map((e) => Math.round(e.getBoundingClientRect().top)))]);

async function open(
  page: Page,
  url = BASE,
  options: Parameters<typeof mockPlanner>[1] = {},
  now = NOW,
) {
  await page.clock.setSystemTime(now);
  const requests = await mockPlanner(page, options);
  await page.goto(url);
  return requests;
}

const REQUEST = {
  von: "8000207",
  nach: "8000105",
  datum: PLAN_TODAY,
  max_umstiege: "2",
  umstieg_min: "5",
};

test.describe("desktop", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("a full URL sends exactly its parameters and fills every control", async ({ page }) => {
    const url = `${BASE}&datum=2026-11-20&an=07:30-09:00&g=fern&umstiege=1&puffer=8&sort=ab`;
    const requests = await open(page, url);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests)).toEqual({
      von: "8000207",
      nach: "8000105",
      datum: "2026-11-20",
      zeit: "07:30",
      fenster: "90",
      bezug: "an",
      kategorien: "fern",
      max_umstiege: "1",
      umstieg_min: "8",
      frist: "09:00",
    });
    await expect(page.getByRole("button", { name: /^Von/ })).toContainText("Köln Hbf");
    await expect(page.getByRole("button", { name: /^Nach/ })).toContainText("Frankfurt (Main) Hbf");
    await expect(pressed(page, "Zeitangabe", "Zeitfenster")).toBeVisible();
    await expect(pressed(page, "Abfahrt oder Ankunft", "Ankunft")).toBeVisible();
    await expect(page.getByLabel("Beginn des Zeitfensters")).toHaveValue("07:30");
    await expect(page.getByLabel("Ende des Zeitfensters")).toHaveValue("09:00");
    await expect(pressed(page, "Tag", "Datum")).toBeVisible();
    await expect(page.getByLabel("Datum")).toHaveValue("2026-11-20");
    await expect(group(page, "Wochentag")).toHaveCount(0);
    await expect(pressed(page, "Zuggattungen", "Fernverkehr")).toBeVisible();
    await expect(pressed(page, "Max. Umstiege", "1")).toBeVisible();
    await expect(page.getByLabel("Umstiegspuffer")).toHaveValue("8");
    await expect(page.getByLabel("Sortieren")).toHaveValue("ab");
    expect(new URL(page.url()).search).toBe(new URL(url, "http://x").search);
  });

  test("the defaults are sent but not written, and every control writes the URL", async ({
    page,
  }) => {
    const requests = await open(page);
    await expect(rows(page).first()).toBeVisible();
    // A departure from 08:00 today: 08:00 has not passed at 07:00.
    expect(lastQuery(requests)).toEqual({ ...REQUEST, zeit: "08:00", fenster: "90", bezug: "ab" });
    await expect(pressed(page, "Zeitangabe", "Zeitpunkt")).toBeVisible();
    await expect(pressed(page, "Abfahrt oder Ankunft", "Abfahrt")).toBeVisible();
    await expect(page.getByLabel("Abfahrt ab")).toHaveValue("08:00");
    await expect(pressed(page, "Tag", "Datum")).toBeVisible();
    await expect(page.getByLabel("Datum")).toHaveValue(PLAN_TODAY);
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105$/);

    await press(page, "Abfahrt oder Ankunft", "Ankunft");
    await queryMatches(page, /&an=08:00$/);
    await page.getByLabel("Ankunft bis").fill("10:30");
    await queryMatches(page, /&an=10:30$/);
    await expect(page.getByLabel("Sortieren")).toHaveValue("frist");
    await press(page, "Zeitangabe", "Zeitfenster");
    await queryMatches(page, /&an=09:00-10:30$/);
    await page.getByLabel("Ende des Zeitfensters").fill("11:00");
    await queryMatches(page, /&an=09:00-11:00$/);
    await press(page, "Tag", "Wochentag");
    await queryMatches(page, /&wochentag=do&an=09:00-11:00$/);
    await expect(pressed(page, "Wochentag", "Do")).toBeVisible();
    await press(page, "Wochentag", "Di");
    await queryMatches(page, /&wochentag=di&an=09:00-11:00$/);
    await press(page, "Max. Umstiege", "3");
    await queryMatches(page, /&umstiege=3$/);
    await page.getByLabel("Umstiegspuffer").selectOption("10");
    await queryMatches(page, /&umstiege=3&puffer=10$/);
    await page.getByLabel("Sortieren").selectOption("risiko");
    await queryMatches(page, /&puffer=10&sort=risiko$/);
    await expect
      .poll(() => lastQuery(requests))
      .toEqual({
        ...REQUEST,
        datum: "2026-11-17",
        zeit: "09:00",
        fenster: "120",
        bezug: "an",
        max_umstiege: "3",
        umstieg_min: "10",
        frist: "11:00",
      });
  });

  test("an arrival time asks for the 90 minutes before it, with the time as the deadline", async ({
    page,
  }) => {
    const requests = await open(page, `${BASE}&an=10:30`);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests)).toEqual({
      ...REQUEST,
      zeit: "09:00",
      fenster: "90",
      bezug: "an",
      frist: "10:30",
    });
    await expect(page.getByLabel("Ankunft bis")).toHaveValue("10:30");
    await expect(page.getByLabel("Muss da sein um")).toHaveCount(0);
  });

  test("an arrival time early in the day shortens the window, and under 15 min sends nothing", async ({
    page,
  }) => {
    const requests = await open(page, `${BASE}&an=00:40`);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests)).toMatchObject({ zeit: "00:00", fenster: "40", frist: "00:40" });
    await page.getByLabel("Ankunft bis").fill("00:10");
    await expect(page.getByText("Ankunftszeit frühestens 00:15")).toBeVisible();
    await expect(page.getByText("Das Zeitfenster muss", { exact: false })).toHaveCount(0);
    expect(plannerRequests(requests).map((u) => u.searchParams.get("fenster"))).not.toContain("10");
  });

  test("a departure window link opens in window mode and sends no deadline", async ({ page }) => {
    const requests = await open(page, `${BASE}&ab=08:00-09:15`);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests)).toEqual({ ...REQUEST, zeit: "08:00", fenster: "75", bezug: "ab" });
    await expect(pressed(page, "Zeitangabe", "Zeitfenster")).toBeVisible();
    await expect(page.getByLabel("Beginn des Zeitfensters")).toHaveValue("08:00");
    await expect(page.getByLabel("Ende des Zeitfensters")).toHaveValue("09:15");
    await expect(page.getByTestId("deadline")).toHaveCount(0);
  });

  test("switching the mode carries the time over", async ({ page }) => {
    await open(page, `${BASE}&ab=09:00`);
    await press(page, "Zeitangabe", "Zeitfenster");
    await queryMatches(page, /&ab=09:00-10:30$/);
    await page.getByLabel("Beginn des Zeitfensters").fill("09:15");
    await queryMatches(page, /&ab=09:15-10:30$/);
    await press(page, "Zeitangabe", "Zeitpunkt");
    // A departure takes the window's start, an arrival its end.
    await queryMatches(page, /&ab=09:15$/);
    await press(page, "Zeitangabe", "Zeitfenster");
    await press(page, "Abfahrt oder Ankunft", "Ankunft");
    await queryMatches(page, /&an=09:15-10:45$/);
    await press(page, "Zeitangabe", "Zeitpunkt");
    await queryMatches(page, /&an=10:45$/);
  });

  const tomorrowOncePassed = async ({ page }: { page: Page }) => {
    const requests = await open(page, BASE, {}, LATE);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests).datum).toBe("2026-11-13");
    await expect(page.getByLabel("Datum")).toHaveValue("2026-11-13");
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105$/);
    // A later departure, or a window that ends later, is still today.
    await page.getByLabel("Abfahrt ab").fill("11:00");
    await expect.poll(() => lastQuery(requests).datum).toBe(PLAN_TODAY);
    await page.goto(`${BASE}&ab=08:00-10:30`);
    await expect
      .poll(() => lastQuery(requests))
      .toMatchObject({ datum: PLAN_TODAY, zeit: "08:00" });
    // A window that crosses midnight ends after the evening start: it is still today.
    await page.goto(`${BASE}&ab=23:00-00:30`);
    await expect
      .poll(() => lastQuery(requests))
      .toMatchObject({ datum: PLAN_TODAY, zeit: "23:00", fenster: "90" });
  };
  const weekdayPastToday = async ({ page }: { page: Page }) => {
    const requests = await open(page, `${BASE}&wochentag=do`, {}, LATE);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests).datum).toBe("2026-11-19");
    await expect(page.getByText(/· Abfahrt Do\., 19\.11\. 8:00–9:30$/)).toBeVisible();
  };
  test("the default day is tomorrow once today's time has passed", tomorrowOncePassed);
  test("a weekday resolves past today when today's time has passed", weekdayPastToday);

  test.describe("in a browser outside Germany", () => {
    // The day and the clock are Berlin's, whatever the browser's time zone.
    test.use({ timezoneId: "America/New_York" });
    test("the default day is tomorrow once today's time has passed", tomorrowOncePassed);
    test("a weekday resolves past today when today's time has passed", weekdayPastToday);
  });

  test("a weekday link resolves to the next such date inside the feed", async ({ page }) => {
    const requests = await open(page, `${BASE}&wochentag=mo`);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests).datum).toBe("2026-11-16");
    await expect(pressed(page, "Tag", "Wochentag")).toBeVisible();
    await expect(pressed(page, "Wochentag", "Mo")).toBeVisible();
    await expect(page.getByLabel("Datum")).toHaveCount(0);
    await expect(page.getByText(/· Abfahrt Mo\., 16\.11\. 8:00–9:30$/)).toBeVisible();
  });

  test("switching to Datum takes the resolved date, and a picked date replaces it", async ({
    page,
  }) => {
    const requests = await open(page, `${BASE}&wochentag=mo`);
    await expect(rows(page).first()).toBeVisible();
    await press(page, "Tag", "Datum");
    await expect(page).toHaveURL(/\?start=8000207&ziel=8000105&datum=2026-11-16$/);
    await page.getByLabel("Datum").fill("2026-11-25");
    await expect(page).toHaveURL(/\?start=8000207&ziel=8000105&datum=2026-11-25$/);
    await expect.poll(() => lastQuery(requests).datum).toBe("2026-11-25");
  });

  test("an old date shows a note and a button for the next same weekday", async ({ page }) => {
    const requests = await open(page, `${BASE}&datum=2026-11-05`);
    const note = page.getByText("Für Do., 5.11. liegt kein Fahrplan vor");
    await expect(note).toBeVisible();
    expect(plannerRequests(requests)).toHaveLength(0);
    await page.getByRole("button", { name: "Nächster Donnerstag: Do., 12.11." }).click();
    await expect(page).toHaveURL(/&datum=2026-11-12$/);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests).datum).toBe("2026-11-12");
  });

  test("without start or destination a prompt asks for both and nothing is sent", async ({
    page,
  }) => {
    const requests = await open(page, "/planen?start=8000207");
    await expect(page.getByRole("heading", { name: "Start und Ziel wählen" })).toBeVisible();
    await expect(page.getByRole("button", { name: /^Nach/ })).toContainText("Bahnhof wählen");
    expect(plannerRequests(requests)).toHaveLength(0);
  });

  test("picking a station in the Nach field writes ziel, and the swap button swaps both", async ({
    page,
  }) => {
    await open(page, "/planen?start=8000207");
    await page.getByRole("button", { name: /^Nach/ }).click();
    await page.getByRole("combobox", { name: "Bahnhof suchen" }).fill("frank");
    await page.getByRole("option", { name: /Frankfurt/ }).click();
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105$/);
    await page.getByRole("button", { name: "Start und Ziel tauschen" }).click();
    await expect(page).toHaveURL(/\/planen\?start=8000105&ziel=8000207$/);
  });

  test("a window under 15 minutes gets a hint and is not sent", async ({ page }) => {
    const requests = await open(page, `${BASE}&ab=08:00-08:10`);
    await expect(
      page.getByText("Das Zeitfenster muss zwischen 15 Minuten und 4 Stunden lang sein."),
    ).toBeVisible();
    expect(plannerRequests(requests)).toHaveLength(0);
  });

  test("other pages' keys and old keys are dropped, and the planner's links to other pages carry no planner keys", async ({
    page,
  }) => {
    await open(page, `${BASE}&k=p90&von=2026-01&tag=2026-09-15&puffer=8&frist=09:15&sort=p90`);
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105&puffer=8$/);
    const nav = page.getByRole("navigation", { name: "Hauptnavigation" });
    await expect(nav.getByRole("link", { name: "Karte" })).toHaveAttribute("href", "/karte");
  });

  test("the header counts the rows and names the trip, the window and the day", async ({
    page,
  }) => {
    await open(page, `${BASE}&wochentag=fr`);
    await expect(page.getByRole("heading", { name: "6 Verbindungen" })).toBeVisible();
    await expect(
      page.getByText("Köln Hbf → Frankfurt (Main) Hbf · Abfahrt Fr., 13.11. 8:00–9:30"),
    ).toBeVisible();
  });

  test("each row shows times, trains, the typical arrival and its chips; a merged leg gets one badge per train", async ({
    page,
  }) => {
    await open(page);
    const ice = row(page, "8:10");
    await expect(ice).toContainText("9:15");
    await expect(ice).toContainText("ICE 123");
    await expect(ice).toContainText("typisch 9:18");
    await expect(ice).toContainText("✕ 2 %");
    await expect(ice).toContainText("n = 60");
    await expect(results(page)).not.toContainText("von 10");
    const change = row(page, "8:20");
    await expect(change).toContainText("1 Umstieg");
    await expect(
      change.getByRole("link", { name: /Anschluss in Koblenz Hbf: in 71 % der Fälle erreicht/ }),
    ).toHaveAttribute("href", "/umstieg?bhf=8000206");
    const merged = row(page, "9:11");
    await expect(merged.getByText("IC 55", { exact: true })).toBeVisible();
    await expect(merged.getByText("ICE 43", { exact: true })).toBeVisible();
  });

  test("the arrival times line up across the rows", async ({ page }) => {
    // One departure with a two-digit hour (10:05) beside the 8:xx ones.
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const [none, ice, ...rest] = v.verbindungen;
        return { ...v, verbindungen: [none, { ...ice, ab: 605, an: 650 }, ...rest] };
      },
    });
    await expect(rows(page)).toHaveCount(6);
    await expect(row(page, "10:05")).toBeVisible();
    const edges = (id: string) =>
      results(page)
        .getByTestId(id)
        .evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().right)));
    for (const xs of [await edges("arr"), await edges("dep")]) {
      expect(xs).toHaveLength(6);
      expect(new Set(xs).size).toBe(1);
    }
  });

  test("rows without a note have one height, a note adds at most a line, and n = has one slot", async ({
    page,
  }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(6);
    const height = async (dep: string) => (await row(page, dep).boundingBox())!.height;
    const plain = [await height("8:10"), await height("8:20"), await height("9:11")];
    expect(new Set(plain.map(Math.round)).size).toBe(1);
    // A note grows its row by one line of 12 px text; the row with two notes (thin and estimated
    // as independent) by two.
    for (const [dep, lines] of [
      ["8:30", 1],
      ["8:40", 2],
    ] as const) {
      const taller = (await height(dep)) - plain[0];
      expect(taller, dep).toBeGreaterThan(0);
      expect(taller, dep).toBeLessThanOrEqual(lines * 26);
    }
    // The notes sit on a line under the row, as wide as the row.
    const thin = row(page, "8:30");
    const note = (await thin.getByText("◌ Wenig Daten (n = 9)", { exact: false }).boundingBox())!;
    const band = (await thin.getByTestId("band").boundingBox())!;
    expect(note.y).toBeGreaterThan(band.y + band.height - 2);
    // `n = …` ends at the same x in every row that has it, whatever chips come before it.
    const rights = [];
    for (const dep of ["8:10", "8:20", "9:11"]) {
      const chip = (await row(page, dep)
        .getByText(/^n = \d+$/)
        .boundingBox())!;
      rights.push(Math.round(chip.x + chip.width));
    }
    expect(new Set(rights).size).toBe(1);
  });

  test("the cancellation figure is quiet text, only the transfer figure is a bordered link", async ({
    page,
  }) => {
    await open(page);
    const change = row(page, "8:20");
    const cancel = change.getByTitle(/^Ausfallrisiko 3/);
    await expect(cancel).toHaveText(/✕ 3\s%$/);
    await expect(cancel).toHaveCSS("border-top-width", "0px");
    await expect(cancel).toHaveCSS("font-size", "12px");
    await expect(cancel).toHaveCSS("color", "rgb(93, 102, 117)");
    await expect(
      change.getByRole("link", { name: /Anschluss in Koblenz Hbf: in 71 % der Fälle erreicht/ }),
    ).toHaveCSS("border-top-width", "1px");
  });

  test("the transfer chip carries a slack that is not the default", async ({ page }) => {
    await open(page, `${BASE}&puffer=8`);
    await expect(
      row(page, "8:20").getByRole("link", { name: /Anschluss in Koblenz Hbf/ }),
    ).toHaveAttribute("href", "/umstieg?bhf=8000206&puffer=8");
  });

  test("each row with history draws its past arrivals; later ones pile into the last bin", async ({
    page,
  }) => {
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const [none, ice, ...rest] = v.verbindungen;
        // 26 hours after midnight, far past the axis end.
        const late = { ...ice, ankuenfte: [...ice.ankuenfte, { an: 1560, anteil: 0.05 }] };
        return { ...v, verbindungen: [none, late, ...rest] };
      },
    });
    const ice = row(page, "8:10");
    // 9:17 and 9:19 share a bin, 9:31 has its own, the late arrival is in the last.
    await expect(bins(ice)).toHaveCount(3);
    await expect(bins(row(page, "8:20"))).not.toHaveCount(0);
    const band = (await ice.getByTestId("band").boundingBox())!;
    const last = (await bins(ice).last().boundingBox())!;
    expect(last.x + last.width).toBeLessThanOrEqual(band.x + band.width + 1);
    expect(last.x + last.width).toBeGreaterThan(band.x + band.width - 10);
  });

  test("a thin row is hatched and warns; an independent row says how it was estimated", async ({
    page,
  }) => {
    await open(page);
    const thin = row(page, "8:30");
    await expect(thin).toContainText("◌ Wenig Daten (n = 9), Werte schwanken stark");
    await expect(bins(thin).and(page.locator(".hatch"))).not.toHaveCount(0);
    await expect(row(page, "8:10").getByTestId("band").locator(".hatch")).toHaveCount(0);
    const independent = row(page, "8:40");
    await expect(independent).toContainText(
      "Geschätzt aus den einzelnen Zügen, als unabhängig angenommen",
    );
    await expect(row(page, "8:10")).not.toContainText("Geschätzt");
  });

  test("the row without history keeps its plan, a hatched travel bar without arrivals, and sorts last", async ({
    page,
  }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(6);
    const none = rows(page).last();
    await expect(none.getByTestId("dep")).toHaveText("8:05");
    await expect(none).toContainText("9:50");
    await expect(none).toContainText("Keine Vergangenheitsdaten (Baustelle oder anderer Fahrplan)");
    await expect(bins(none)).toHaveCount(0);
    await expect(none.getByTestId("band").locator(".hatch")).toHaveCount(1);
  });

  test("the sort select orders the rows, thin rows after solid ones, the row without history last", async ({
    page,
  }) => {
    await open(page);
    const deps = results(page).getByTestId("dep");
    const sort = page.getByLabel("Sortieren");
    await expect(sort.locator("option")).toHaveText([
      "Typische Ankunft",
      "Geringstes Umstiegsrisiko",
      "Abfahrt",
    ]);
    await expect(deps).toHaveText(["8:10", "8:20", "9:11", "8:30", "8:40", "8:05"]);
    await sort.selectOption("ab");
    await expect(deps).toHaveText(["8:10", "8:20", "8:30", "8:40", "9:11", "8:05"]);
    await sort.selectOption("risiko");
    await expect(deps).toHaveText(["8:10", "9:11", "8:20", "8:30", "8:40", "8:05"]);
  });

  test("the sort select has our chevron, not the browser's arrow, and the click lands on the select", async ({
    page,
  }) => {
    await open(page);
    const sort = page.getByLabel("Sortieren");
    await expect(sort).toHaveCSS("appearance", "none");
    const chevron = sort.locator("xpath=..").locator("svg");
    await expect(chevron).toHaveCount(1);
    const c = (await chevron.boundingBox())!;
    const landed = await sort.evaluate((el, p) => el === document.elementFromPoint(p.x, p.y), {
      x: c.x + c.width / 2,
      y: c.y + c.height / 2,
    });
    expect(landed).toBe(true);
  });

  test("with an arrival time the share in time is offered and is the default sort", async ({
    page,
  }) => {
    await open(page, `${BASE}&an=10:30`, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        return {
          ...v,
          verbindungen: v.verbindungen.map((c) =>
            c.ab === 551 ? { ...c, frist_anteil: 0.99 } : c,
          ),
        };
      },
    });
    const sort = page.getByLabel("Sortieren");
    await expect(sort.locator("option")).toHaveText([
      "Typische Ankunft",
      "Anteil rechtzeitig",
      "Geringstes Umstiegsrisiko",
      "Abfahrt",
    ]);
    await expect(sort).toHaveValue("frist");
    await expect(results(page).getByTestId("dep")).toHaveText([
      "9:11",
      "8:10",
      "8:20",
      "8:30",
      "8:40",
      "8:05",
    ]);
    // The departure drops the arrival time, and with it the sort it alone offers.
    await page.goto(`${BASE}&an=10:30&sort=median`);
    await queryMatches(page, /&an=10:30&sort=median$/);
    await page.goto(`${BASE}&sort=frist`);
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105$/);
  });

  test("an arrival time draws one line on the shared axis and gives each row its share", async ({
    page,
  }) => {
    await open(page, `${BASE}&an=10:30`);
    await expect(page.getByTestId("deadline")).toHaveCount(1);
    await expect(page.getByTestId("deadline")).toHaveText("10:30");
    await expect(row(page, "8:10")).toContainText("typisch 9:18");
    await expect(row(page, "8:10")).toContainText("vor 10:30: 95 %");
    await expect(row(page, "8:20")).toContainText("vor 10:30: 40 %");
    await expect(page.getByText("Ankunftszeit", { exact: true })).toBeVisible();
    await expect(page.getByText("Farbe: Anteil vor der Ankunftszeit")).toBeVisible();
    await expect(page.getByText("planmäßige Fahrzeit", { exact: true })).toBeVisible();
    await expect(page.getByText("Ankünfte an früheren Tagen", { exact: true })).toBeVisible();
  });

  test("with an arrival time, no later connection is offered that does no better by it", async ({
    page,
  }) => {
    // The 9:11 train arrives at 10:51, after the deadline, with the same 40 % as the 8:20 row.
    await open(page, `${BASE}&an=10:30`);
    const change = row(page, "8:20");
    await change.getByRole("button", { expanded: false }).click();
    await expect(change.getByRole("region")).toContainText("in 71 % der Fälle erreicht");
    await expect(change).not.toContainText("Mit der Verbindung");
  });

  test("an open row stays open when the sort changes", async ({ page }) => {
    await open(page);
    await row(page, "8:20").getByRole("button", { expanded: false }).click();
    await page.getByLabel("Sortieren").selectOption("ab");
    await expect(results(page).getByTestId("dep").nth(1)).toHaveText("8:20");
    await expect(row(page, "8:20").getByRole("button", { expanded: true })).toBeVisible();
    await expect(results(page).getByRole("button", { expanded: true })).toHaveCount(1);
  });

  test("a row whose median failed says so; a failed P90 alone changes nothing", async ({
    page,
  }) => {
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const [, ice, change] = v.verbindungen;
        return {
          ...v,
          verbindungen: [
            { ...ice, p90: null },
            { ...change, median: null, p90: null },
          ],
        };
      },
    });
    await expect(row(page, "8:10")).toContainText("typisch 9:18");
    await expect(row(page, "8:10")).not.toContainText("nicht erreicht");
    await expect(row(page, "8:20")).toContainText(
      "Ziel in mehr als der Hälfte der Fälle nicht erreicht",
    );
    await expect(row(page, "8:20")).not.toContainText("typisch");
  });

  test("start and destination in one station say so instead of an error", async ({ page }) => {
    const requests = await open(page, "/planen?start=8000207&ziel=8000207");
    const same = page.getByRole("heading", { name: "Start und Ziel liegen im selben Bahnhof" });
    await expect(same).toBeVisible();
    expect(plannerRequests(requests)).toHaveLength(0);
    // Two EVAs of one station group: the API answers 422.
    await page.route(
      (url) => url.pathname === "/verbindungen",
      (route) =>
        route.fulfill({
          status: 422,
          headers: { "access-control-allow-origin": "*" },
          json: { detail: "Origin and destination are the same station" },
        }),
    );
    await page.goto(BASE);
    await expect(same).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
  });

  test("an expanded row lists the legs, the transfer and a safer later connection", async ({
    page,
  }) => {
    await open(page);
    const change = row(page, "8:20");
    const toggle = change.getByRole("button", { expanded: false });
    await toggle.click();
    await expect(change.getByRole("button", { expanded: true })).toBeVisible();
    await expect(change).toContainText(
      "Anschluss in Koblenz Hbf (6 min): in 71 % der Fälle erreicht. Für 9 von 10 hätten 11 min gereicht.",
    );
    await expect(change).toContainText("Mit der Verbindung um 9:11 (+11 min): ohne Umstieg");
    await expect(change).toContainText("Pünktlich: 70 % · n = 40 Tage · Mo–Fr");
    for (const text of ["8:20", "Köln Hbf", "9:10", "Koblenz Hbf", "9:16", "10:40"])
      await expect(change.getByRole("region")).toContainText(text);
  });

  test("a leg that continues in the same train has no badge, no transfer chip and a line instead of a change", async ({
    page,
  }) => {
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const [first, second] = v.verbindungen[2].teilstrecken;
        const through = {
          ...v.verbindungen[2],
          umstiege: 0,
          wechsel: [],
          teilstrecken: [
            { ...first, linie: "RE 11" },
            { ...second, linie: "RE 11", ab: first.an + 1, durch: true },
          ],
        };
        return { ...v, verbindungen: [through] };
      },
    });
    const train = row(page, "8:20");
    await expect(train.getByText("RE 11", { exact: true })).toHaveCount(1);
    await expect(train.getByRole("link", { name: /Anschluss in/ })).toHaveCount(0);
    await train.getByRole("button", { expanded: false }).click();
    await expect(train.getByRole("region")).toContainText(
      "Weiterfahrt ohne Umstieg in Koblenz Hbf",
    );
    await expect(train.getByRole("region")).not.toContainText("der Fälle erreicht");
    await expect(train.getByRole("region").getByText("RE 11", { exact: true })).toHaveCount(2);
  });

  test("the meta line names the day type the API counted", async ({ page }) => {
    // A Thursday that is a public holiday counts as a Sunday.
    await open(page, BASE, {
      verbindungen: (q) => ({ ...verbindungenFixture(q), tagestyp: "sonntag" }),
    });
    await row(page, "8:10").getByRole("button", { expanded: false }).click();
    await expect(row(page, "8:10").getByRole("region")).toContainText(
      "n = 60 Tage · So und Feiertage",
    );
  });

  test("a time past midnight reads with the next day", async ({ page }) => {
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const late = { ...v.verbindungen[1] };
        late.teilstrecken = [{ ...late.teilstrecken[0], an: 1450 }];
        late.an = 1450;
        late.median = 1452;
        late.p90 = 1460;
        late.ankuenfte = [{ an: 1452, anteil: 0.9 }];
        return { ...v, verbindungen: [late] };
      },
    });
    await expect(row(page, "8:10")).toContainText("0:10 (+1)");
    await expect(row(page, "8:10")).toContainText("typisch 0:12 (+1)");
  });

  test("picking Nahverkehr writes g=regional, and the next request asks for regional trains only", async ({
    page,
  }) => {
    const requests = await open(page);
    await expect(results(page).getByText("ICE 123")).toBeVisible();
    await press(page, "Zuggattungen", "Nahverkehr");
    await expect(page).toHaveURL(/&g=regional$/);
    await expect.poll(() => lastQuery(requests).kategorien).toBe("regional");
    await expect(rows(page)).toHaveCount(4);
    await expect(results(page).getByText(/^(ICE|IC)\b/)).toHaveCount(0);
  });

  test("the train types fit one line with the Deutschlandticket hint under them, and so do the weekday chips", async ({
    page,
  }) => {
    await open(page, `${BASE}&wochentag=so`);
    expect(await lines(group(page, "Zuggattungen"))).toHaveLength(1);
    await expect(page.getByText("Nahverkehr: mit dem Deutschlandticket nutzbar")).toBeVisible();
    expect(await lines(group(page, "Wochentag"))).toHaveLength(1);
  });

  test("the weekday chips are a Segmented like the other single choices, the full width of the form", async ({
    page,
  }) => {
    await open(page, `${BASE}&wochentag=so`);
    const days = group(page, "Wochentag");
    await expect(days).toHaveCSS("background-color", "rgb(238, 240, 243)");
    await expect(pressed(page, "Wochentag", "So")).toHaveCSS(
      "background-color",
      "rgb(255, 255, 255)",
    );
    const box = (await days.boundingBox())!;
    const field = (await page.getByRole("button", { name: /^Von/ }).boundingBox())!;
    expect(Math.abs(box.width - field.width)).toBeLessThanOrEqual(1);
    const widths = await days
      .getByRole("button")
      .evaluateAll((all) => all.map((b) => Math.round(b.getBoundingClientRect().width)));
    expect(widths).toHaveLength(7);
    expect(Math.max(...widths) - Math.min(...widths)).toBeLessThanOrEqual(1);
  });

  test("the word before the time stands in the time row, not after the switch", async ({
    page,
  }) => {
    await open(page, `${BASE}&an=10:30`);
    const form = page.getByRole("form", { name: "Suche" });
    const word = (await form.getByText("bis", { exact: true }).boundingBox())!;
    const field = (await page.getByLabel("Ankunft bis").boundingBox())!;
    const switcher = (await group(page, "Abfahrt oder Ankunft").boundingBox())!;
    expect(word.y).toBeGreaterThanOrEqual(switcher.y + switcher.height - 2);
    expect(Math.abs(word.y + word.height / 2 - (field.y + field.height / 2))).toBeLessThan(6);
    expect(word.x + word.width).toBeLessThanOrEqual(field.x);
    // A window reads "zwischen 09:00 und 10:30" on one line.
    await page.goto(`${BASE}&an=09:00-10:30`);
    const between = (await form.getByText("zwischen", { exact: true }).boundingBox())!;
    const start = (await page.getByLabel("Beginn des Zeitfensters").boundingBox())!;
    expect(Math.abs(between.y + between.height / 2 - (start.y + start.height / 2))).toBeLessThan(6);
    expect(between.x + between.width).toBeLessThanOrEqual(start.x);
  });

  test("the safer connection is plain text with the time in bold, not accent-coloured", async ({
    page,
  }) => {
    await open(page);
    const change = row(page, "8:20");
    await change.getByRole("button", { expanded: false }).click();
    const sentence = change.getByText(/^Mit der Verbindung um/);
    await expect(sentence).toHaveCSS("color", "rgb(20, 24, 32)");
    await expect(sentence.locator("b")).toHaveText("9:11");
    await expect(sentence.locator("b")).toHaveCSS("font-weight", "600");
  });

  test("each bin has a hairline edge and even the smallest bar is 3 px high", async ({ page }) => {
    await open(page, BASE, {
      verbindungen: (q) => {
        const v = verbindungenFixture(q);
        const [none, ice, ...rest] = v.verbindungen;
        // 2 % of the arrivals beside the 35 % bin: it would draw under 2 px at a 28 px scale.
        const small = { ...ice, ankuenfte: [...ice.ankuenfte, { an: 566, anteil: 0.02 }] };
        return { ...v, verbindungen: [none, small, ...rest] };
      },
    });
    const all = bins(row(page, "8:10"));
    await expect(all).toHaveCount(3);
    await expect(all.first()).toHaveCSS("box-shadow", /0px 0px 0px 1px inset/);
    const heights = await all.evaluateAll((els) =>
      els.map((e) => e.getBoundingClientRect().height),
    );
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(3);
  });

  test("the station fields show a bar, not the EVA number, until the name is there", async ({
    page,
  }) => {
    await page.clock.setSystemTime(NOW);
    await mockPlanner(page);
    let release = () => {};
    const held = new Promise<void>((done) => (release = done));
    await page.route(
      (url) => url.pathname === "/stationen/8000207",
      async (route) => {
        await held;
        await route.fallback();
      },
    );
    await page.goto(BASE);
    try {
      await expect(page.getByTestId("name-skeleton")).toHaveCount(1);
      // Neither the field nor the results header shows the number while the name is on its way.
      await expect(page.getByText("EVA 8000207")).toHaveCount(0);
      await expect(page.getByRole("button", { name: /^Nach/ })).toContainText(
        "Frankfurt (Main) Hbf",
      );
    } finally {
      release();
    }
    await expect(page.getByRole("button", { name: /^Von/ })).toContainText("Köln Hbf");
    await expect(page.getByTestId("name-skeleton")).toHaveCount(0);
    await expect(rows(page).first()).toBeVisible();
  });

  test("an empty answer offers a wider window, more transfers and all categories", async ({
    page,
  }) => {
    await open(page, `${BASE}&g=fern&umstiege=1`, { verbindungen: () => EMPTY_VERBINDUNGEN });
    await expect(
      page.getByRole("heading", { name: "Keine Verbindung im Zeitfenster" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Zeitfenster um 1 h erweitern" }).click();
    await queryMatches(page, /&ab=08:00-10:30&g=fern&umstiege=1$/);
    await page.getByRole("button", { name: "Mehr Umstiege" }).click();
    await queryMatches(page, /&ab=08:00-10:30&g=fern$/);
    await page.getByRole("button", { name: "Alle Zuggattungen" }).click();
    await queryMatches(page, /^\?start=8000207&ziel=8000105&ab=08:00-10:30$/);
  });

  test("a 503 says the planner is not available here", async ({ page }) => {
    await open(page, BASE, { verbindungen: () => UNAVAILABLE });
    await expect(
      page.getByRole("heading", { name: "Der Planer ist hier noch nicht verfügbar" }),
    ).toBeVisible();
  });

  test("a server error shows the error banner", async ({ page }) => {
    await open(page, BASE, { verbindungen: () => null });
    await expect(page.getByRole("alert")).toContainText("Daten konnten nicht geladen werden.");
  });

  test("while the answer loads, skeleton rows stand in and after 5 s the slow hint", async ({
    page,
  }) => {
    await page.clock.install({ time: NOW });
    await mockPlanner(page);
    await page.route(
      (url) => url.pathname === "/verbindungen",
      () => new Promise(() => {}),
    );
    await page.goto(BASE);
    await expect(
      page.getByRole("status").filter({ hasText: "Daten werden geladen" }),
    ).toBeVisible();
    await page.clock.fastForward(6000);
    await expect(page.getByText(/Der Server startet gerade/)).toBeVisible();
  });

  test("the timetable source is named under the results with its licence", async ({ page }) => {
    await open(page);
    const source = page.getByText(/^Fahrplan: gtfs\.de, Daten von DELFI e\.V\./);
    await expect(source).toHaveText(
      "Fahrplan: gtfs.de, Daten von DELFI e.V. und den OpenStreetMap-Mitwirkenden, CC BY 4.0",
    );
    await expect(source.getByRole("link", { name: "gtfs.de" })).toHaveAttribute(
      "href",
      "https://gtfs.de",
    );
    await expect(source.getByRole("link", { name: "CC BY 4.0" })).toHaveAttribute(
      "href",
      "https://creativecommons.org/licenses/by/4.0/deed.de",
    );
  });

  test("with the plan dates the sidebar links both pages, without them they stay 'bald'", async ({
    page,
  }) => {
    await open(page, "/muster/heatmap");
    const nav = page.getByRole("navigation", { name: "Hauptnavigation" });
    await expect(nav.getByRole("link", { name: "Verbindung planen" })).toHaveAttribute(
      "href",
      "/planen",
    );
    await expect(nav.getByRole("link", { name: "Umstieg prüfen" })).toHaveAttribute(
      "href",
      "/umstieg",
    );
    await page.unrouteAll();
    await mockApi(page);
    await page.goto("/muster/heatmap");
    await expect(nav.getByText("Verbindung planen", { exact: true })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Verbindung planen" })).toHaveCount(0);
  });

  test("the station page links to the planner and the transfer check when the plan dates exist", async ({
    page,
  }) => {
    await open(page, "/bahnhof/8000207");
    await expect(page.getByRole("link", { name: "Verbindung ab hier" })).toHaveAttribute(
      "href",
      "/planen?start=8000207",
    );
    await expect(page.getByRole("link", { name: "Umstiege hier prüfen" })).toHaveAttribute(
      "href",
      "/umstieg?bhf=8000207",
    );
  });

  test("the map's station panel links to the planner when the plan dates exist", async ({
    page,
  }) => {
    await open(page, "/karte?bhf=8000207");
    await expect(
      page.getByRole("complementary").getByRole("link", { name: "Verbindung ab hier" }),
    ).toHaveAttribute("href", "/planen?start=8000207");
  });

  test("without the plan dates a planner link says the planner is not available", async ({
    page,
  }) => {
    const requests = await open(page, BASE, {
      datenstand: () => ({ ...datenstandPlan(), plan_erster_tag: null, plan_letzter_tag: null }),
    });
    await expect(
      page.getByRole("heading", { name: "Der Planer ist hier noch nicht verfügbar" }),
    ).toBeVisible();
    expect(plannerRequests(requests)).toHaveLength(0);
  });
});

test.describe("English", () => {
  test.use({ locale: "en-GB" });
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("the planner speaks English", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("gleisatlas-lang", "en"));
    await open(page, `${BASE}&an=10:30`);
    await expect(page.getByRole("heading", { name: "Plan a connection", level: 1 })).toBeVisible();
    await expect(page.getByRole("heading", { name: "6 connections" })).toBeVisible();
    const list = page.getByRole("list", { name: "Connections" });
    const at = (dep: string) =>
      list
        .getByRole("listitem")
        .filter({ has: page.getByTestId("dep").filter({ hasText: new RegExp(`^${dep}$`) }) });
    await expect(at("8:30")).toContainText("◌ Little data (n = 9), values vary a lot");
    await expect(at("8:10")).toContainText("typical 9:18");
    await expect(at("8:10")).toContainText("before 10:30: 95%");
    await expect(list).not.toContainText("of 10");
    await expect(page.getByLabel("Arrival by")).toHaveValue("10:30");
    await expect(page.getByText(/^Timetable: gtfs\.de, data by DELFI e\.V\./)).toBeVisible();
  });

  test("the train types and the weekday chips fit one line in English", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("gleisatlas-lang", "en"));
    await open(page, `${BASE}&wochentag=so`);
    const types = page.getByRole("group", { name: "Train types", exact: true });
    await expect(types.getByRole("button")).toHaveText(["All", "Regional", "Long-distance"]);
    expect(await lines(types)).toHaveLength(1);
    await expect(page.getByText("Regional: valid with the Deutschlandticket")).toBeVisible();
    expect(await lines(page.getByRole("group", { name: "Weekday", exact: true }))).toHaveLength(1);
  });
});

test.describe("phone", { tag: "@phone" }, () => {
  test.skip(({ isMobile }) => !isMobile, "mobile layout");
  test.use({ viewport: { width: 375, height: 812 } });

  test("results and an expanded row fit 375 px without sideways scroll", async ({ page }) => {
    await open(page, `${BASE}&an=10:30`);
    await expect(rows(page)).toHaveCount(6);
    // The extra options sit in a closed details element on a phone.
    await expect(page.getByText("Weitere Optionen")).toBeVisible();
    await expect(page.getByLabel("Umstiegspuffer")).toBeHidden();
    await row(page, "8:20").getByRole("button", { expanded: false }).click();
    await expect(row(page, "8:20").getByRole("region")).toBeVisible();
    expect(await noScroll(page)).toBe(true);
    // The row button is a 44 px touch target.
    const box = await row(page, "8:20").getByRole("button", { expanded: true }).boundingBox();
    expect(box!.height).toBeGreaterThanOrEqual(44);
  });

  test("the band spans the row's full width, and the arrival time's line stays inside it", async ({
    page,
  }) => {
    await open(page, `${BASE}&an=10:30`);
    const band = row(page, "8:10").getByTestId("band");
    const box = (await band.boundingBox())!;
    const full = (await rows(page).first().boundingBox())!.width;
    expect(box.width).toBeGreaterThan(full * 0.8);
    const line = (await band.getByTestId("deadline-line").boundingBox())!;
    expect(line.y).toBeGreaterThanOrEqual(box.y - 0.5);
    expect(line.y + line.height).toBeLessThanOrEqual(box.y + box.height + 0.5);
  });

  test("the prompt, the empty answer and the out-of-plan card fit 375 px", async ({ page }) => {
    await open(page, "/planen?start=8000207");
    await expect(page.getByRole("heading", { name: "Start und Ziel wählen" })).toBeVisible();
    expect(await noScroll(page)).toBe(true);
    await page.unrouteAll();
    await mockPlanner(page, { verbindungen: () => EMPTY_VERBINDUNGEN });
    await page.goto(`${BASE}&g=fern&umstiege=1`);
    await expect(
      page.getByRole("heading", { name: "Keine Verbindung im Zeitfenster" }),
    ).toBeVisible();
    expect(await noScroll(page)).toBe(true);
    await page.goto(`${BASE}&datum=2026-11-05`);
    await expect(page.getByRole("button", { name: /^Nächster Donnerstag/ })).toBeVisible();
    expect(await noScroll(page)).toBe(true);
  });

  test("with both stations set, time and day fold into one line and the first row is on the first screen", async ({
    page,
  }) => {
    await open(page, `${BASE}&an=10:30&wochentag=fr`);
    await expect(rows(page).first()).toBeVisible();
    const summary = page.getByText("Ankunft bis 10:30 · Fr", { exact: true });
    await expect(summary).toBeVisible();
    await expect(page.getByLabel("Ankunft bis")).toBeHidden();
    const first = (await rows(page).first().boundingBox())!;
    expect(first.y + 44).toBeLessThanOrEqual(812);
    // The line opens the two groups again.
    await summary.click();
    await expect(page.getByLabel("Ankunft bis")).toBeVisible();
    await expect(group(page, "Wochentag")).toBeVisible();
    // A window and a date read the same way.
    await page.goto(`${BASE}&an=09:00-10:30&datum=2026-11-20`);
    await expect(page.getByText("Ankunft zwischen 09:00 und 10:30 · Fr., 20.11.")).toBeVisible();
  });

  test("without both stations the form stays open, and so does a time that needs a hint", async ({
    page,
  }) => {
    await open(page, "/planen?start=8000207");
    await expect(page.getByLabel("Abfahrt ab")).toBeVisible();
    await expect(page.getByText("Weitere Optionen")).toBeVisible();
    await page.goto(`${BASE}&ab=08:00-08:10`);
    await expect(page.getByLabel("Beginn des Zeitfensters")).toBeVisible();
    await expect(
      page.getByText("Das Zeitfenster muss zwischen 15 Minuten und 4 Stunden lang sein."),
    ).toBeVisible();
  });

  test("the transfer sentence of an expanded row uses the width of the card", async ({ page }) => {
    await open(page);
    await row(page, "8:20").getByRole("button", { expanded: false }).click();
    const sentence = (await row(page, "8:20")
      .getByText(/^Anschluss in Koblenz Hbf \(6 min\)/)
      .boundingBox())!;
    expect(sentence.width).toBeGreaterThan(260);
  });
});

test(
  "Teilen stands beside the title, not on a row of its own",
  { tag: "@phone" },
  async ({ page }) => {
    await open(page);
    await expect(rows(page).first()).toBeVisible();
    const title = (await page.getByRole("heading", { level: 1 }).boundingBox())!;
    const share = (await page.getByRole("button", { name: "Teilen" }).boundingBox())!;
    expect(share.y).toBeLessThanOrEqual(title.y + 2);
    expect(share.y + share.height).toBeGreaterThan(title.y);
    expect(share.x).toBeGreaterThan(title.x + title.width / 2);
  },
);
