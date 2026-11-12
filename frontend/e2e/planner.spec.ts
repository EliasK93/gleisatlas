import { expect, test, type Page } from "@playwright/test";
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

/** The browser's clock: Thursday PLAN_TODAY, 10:00 in Berlin, the feed's first day. */
const NOW = new Date(`${PLAN_TODAY}T10:00:00+01:00`);
const BASE = "/planen?start=8000207&ziel=8000105";

const results = (page: Page) => page.getByRole("list", { name: "Verbindungen" });
const rows = (page: Page) => results(page).getByRole("listitem");
/** The row that departs at `dep` ("8:20"). */
const row = (page: Page, dep: string) =>
  rows(page).filter({ has: page.getByTestId("dep").filter({ hasText: new RegExp(`^${dep}$`) }) });
const plannerRequests = (requests: URL[]) => requests.filter((u) => u.pathname === "/verbindungen");
const lastQuery = (requests: URL[]) => queryOf(plannerRequests(requests).at(-1));
const pressed = (page: Page, group: string, name: string) =>
  page
    .getByRole("group", { name: group })
    .getByRole("button", { name, exact: true })
    .and(page.locator('[aria-pressed="true"]'));
const noScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
/** The page's query string, decoded: the app writes ":" as "%3A", as URLSearchParams does. */
const shown = (page: Page) => decodeURIComponent(new URL(page.url()).search);
const queryMatches = (page: Page, re: RegExp) => expect.poll(() => shown(page)).toMatch(re);

async function open(page: Page, url = BASE, options: Parameters<typeof mockPlanner>[1] = {}) {
  await page.clock.setSystemTime(NOW);
  const requests = await mockPlanner(page, options);
  await page.goto(url);
  return requests;
}

test.describe("desktop", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("a full URL sends exactly its parameters and fills every control", async ({ page }) => {
    const url = `${BASE}&datum=2026-11-20&an=07:30-09:00&g=fern&umstiege=1&puffer=8&frist=09:15&sort=ab`;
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
      frist: "09:15",
    });
    await expect(page.getByRole("button", { name: /^Von/ })).toContainText("Köln Hbf");
    await expect(page.getByRole("button", { name: /^Nach/ })).toContainText("Frankfurt (Main) Hbf");
    await expect(pressed(page, "Zeitfenster", "Ankunft")).toBeVisible();
    await expect(page.getByLabel("Beginn des Zeitfensters")).toHaveValue("07:30");
    await expect(page.getByLabel("Ende des Zeitfensters")).toHaveValue("09:00");
    await expect(page.getByLabel("Datum")).toHaveValue("2026-11-20");
    await expect(
      page.getByRole("group", { name: "Wochentag" }).locator('[aria-pressed="true"]'),
    ).toHaveCount(0);
    await expect(pressed(page, "Zuggattungen", "Fernverkehr")).toBeVisible();
    await expect(pressed(page, "Max. Umstiege", "1")).toBeVisible();
    await expect(page.getByLabel("Umstiegspuffer")).toHaveValue("8");
    await expect(page.getByLabel(/Muss da sein um/)).toHaveValue("09:15");
    await expect(page.getByLabel("Sortieren")).toHaveValue("ab");
    expect(new URL(page.url()).search).toBe(new URL(url, "http://x").search);
  });

  test("the defaults are sent but not written, and every control writes the URL", async ({
    page,
  }) => {
    const requests = await open(page);
    await expect(rows(page).first()).toBeVisible();
    // Today is a Thursday inside the feed: its weekday is the default day.
    expect(lastQuery(requests)).toEqual({
      von: "8000207",
      nach: "8000105",
      datum: PLAN_TODAY,
      zeit: "08:00",
      fenster: "90",
      bezug: "ab",
      max_umstiege: "2",
      umstieg_min: "5",
    });
    await expect(pressed(page, "Wochentag", "Do")).toBeVisible();
    await expect(page).toHaveURL(/\/planen\?start=8000207&ziel=8000105$/);

    await page
      .getByRole("group", { name: "Zeitfenster" })
      .getByRole("button", { name: "Ankunft" })
      .click();
    await queryMatches(page, /&an=08:00-09:30$/);
    await page.getByLabel("Ende des Zeitfensters").fill("10:00");
    await queryMatches(page, /&an=08:00-10:00$/);
    await page
      .getByRole("group", { name: "Wochentag" })
      .getByRole("button", { name: "Di" })
      .click();
    await queryMatches(page, /&wochentag=di&an=08:00-10:00$/);
    await page
      .getByRole("group", { name: "Max. Umstiege" })
      .getByRole("button", { name: "3" })
      .click();
    await queryMatches(page, /&umstiege=3$/);
    await page.getByLabel("Umstiegspuffer").selectOption("10");
    await queryMatches(page, /&umstiege=3&puffer=10$/);
    await page.getByLabel(/Muss da sein um/).fill("09:45");
    await queryMatches(page, /&puffer=10&frist=09:45$/);
    await expect(page.getByLabel("Sortieren")).toHaveValue("p90");
    await page.getByLabel("Sortieren").selectOption("risiko");
    await queryMatches(page, /&frist=09:45&sort=risiko$/);
    await expect
      .poll(() => lastQuery(requests))
      .toEqual({
        von: "8000207",
        nach: "8000105",
        datum: "2026-11-17",
        zeit: "08:00",
        fenster: "120",
        bezug: "an",
        max_umstiege: "3",
        umstieg_min: "10",
        frist: "09:45",
      });
  });

  test("a weekday link resolves to the next such date inside the feed", async ({ page }) => {
    const requests = await open(page, `${BASE}&wochentag=mo`);
    await expect(rows(page).first()).toBeVisible();
    expect(lastQuery(requests).datum).toBe("2026-11-16");
    await expect(pressed(page, "Wochentag", "Mo")).toBeVisible();
    await expect(page.getByLabel("Datum")).toHaveValue("2026-11-16");
    await expect(page.getByText(/· Abfahrt Mo\., 16\.11\. 8:00–9:30$/)).toBeVisible();
  });

  test("a picked date replaces the weekday", async ({ page }) => {
    const requests = await open(page, `${BASE}&wochentag=mo`);
    await expect(rows(page).first()).toBeVisible();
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

  test("other pages' keys are dropped, and the planner's links to other pages carry no planner keys", async ({
    page,
  }) => {
    await open(page, `${BASE}&k=p90&von=2026-01&tag=2026-09-15&puffer=8`);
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

  test("each row shows times, trains, the sentence and its chips; a merged leg gets one badge per train", async ({
    page,
  }) => {
    await open(page);
    const ice = row(page, "8:10");
    await expect(ice).toContainText("9:15");
    await expect(ice).toContainText("ICE 123");
    await expect(ice).toContainText("typisch 9:18 · 9 von 10 vor 9:31");
    await expect(ice).toContainText("✕ 2 %");
    await expect(ice).toContainText("n = 60");
    const change = row(page, "8:20");
    await expect(change).toContainText("1 Umstieg");
    await expect(
      change.getByRole("link", { name: /Umstieg in Koblenz Hbf klappte in 71 %/ }),
    ).toHaveAttribute("href", "/umstieg?bhf=8000206");
    const merged = row(page, "9:11");
    await expect(merged.getByText("IC 55", { exact: true })).toBeVisible();
    await expect(merged.getByText("ICE 43", { exact: true })).toBeVisible();
  });

  test("the transfer chip carries a slack that is not the default", async ({ page }) => {
    await open(page, `${BASE}&puffer=8`);
    await expect(
      row(page, "8:20").getByRole("link", { name: /Umstieg in Koblenz Hbf/ }),
    ).toHaveAttribute("href", "/umstieg?bhf=8000206&puffer=8");
  });

  test("a thin row is hatched and warns; an independent row says how it was estimated", async ({
    page,
  }) => {
    await open(page);
    const thin = row(page, "8:30");
    await expect(thin).toContainText("◌ Wenig Daten (n = 9), Werte schwanken stark");
    await expect(thin.getByTestId("band").locator(".hatch")).not.toHaveCount(0);
    await expect(row(page, "8:10").getByTestId("band").locator(".hatch")).toHaveCount(0);
    const independent = row(page, "8:40");
    await expect(independent).toContainText(
      "Geschätzt aus den einzelnen Zügen, als unabhängig angenommen",
    );
    await expect(row(page, "8:10")).not.toContainText("Geschätzt");
  });

  test("the row without history keeps its plan, has no band and sorts last", async ({ page }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(6);
    const none = rows(page).last();
    await expect(none.getByTestId("dep")).toHaveText("8:05");
    await expect(none).toContainText("9:50");
    await expect(none).toContainText("Keine Vergangenheitsdaten (Baustelle oder anderer Fahrplan)");
    await expect(none.getByTestId("band")).toHaveCount(0);
  });

  test("the sort select orders the rows, the row without history stays last", async ({ page }) => {
    await open(page);
    const deps = results(page).getByTestId("dep");
    await expect(deps).toHaveText(["8:10", "8:30", "8:20", "9:11", "8:40", "8:05"]);
    await page.getByLabel("Sortieren").selectOption("ab");
    await expect(deps).toHaveText(["8:10", "8:20", "8:30", "8:40", "9:11", "8:05"]);
    await page.getByLabel("Sortieren").selectOption("risiko");
    await expect(deps).toHaveText(["8:10", "8:30", "9:11", "8:40", "8:20", "8:05"]);
  });

  test("a deadline draws one line on the shared axis and gives each row its share", async ({
    page,
  }) => {
    await open(page, `${BASE}&frist=10:30`);
    await expect(page.getByTestId("deadline")).toHaveCount(1);
    await expect(page.getByTestId("deadline")).toHaveText("10:30");
    await expect(row(page, "8:10")).toContainText("vor 10:30: 95 %");
    await expect(row(page, "8:20")).toContainText("vor 10:30: 40 %");
    await expect(page.getByLabel("Sortieren")).toHaveValue("p90");
    await expect(page.getByText("Frist", { exact: true })).toBeVisible();
    await expect(page.getByText("Farbe: Anteil vor der Frist")).toBeVisible();
  });

  test("with a deadline, no later connection is offered that does no better by it", async ({
    page,
  }) => {
    // The 9:11 train arrives at 10:51, after the deadline, with the same 40 % as the 8:20 row.
    await open(page, `${BASE}&frist=10:30`);
    const change = row(page, "8:20");
    await change.getByRole("button", { expanded: false }).click();
    await expect(change.getByRole("region")).toContainText("klappte in 71 %");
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

  test("a row whose P90 or median failed says so", async ({ page }) => {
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
    await expect(row(page, "8:10")).toContainText(
      "typisch 9:18 · Mehr als 1 von 10 Fahrten scheiterte (Ausfall oder verpasster Anschluss)",
    );
    await expect(row(page, "8:20")).toContainText("Mehr als die Hälfte der Fahrten scheiterte");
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
      "Umstieg in Koblenz Hbf (6 min) klappte in 71 %. Für 9 von 10 hätten 11 min gereicht.",
    );
    await expect(change).toContainText("Mit der Verbindung um 9:11 (+11 min): ohne Umstieg");
    await expect(change).toContainText("Pünktlich: 70 % · n = 40 Tage · Mo–Fr");
    for (const text of ["8:20", "Köln Hbf", "9:10", "Koblenz Hbf", "9:16", "10:40"])
      await expect(change.getByRole("region")).toContainText(text);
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
        return { ...v, verbindungen: [late] };
      },
    });
    await expect(row(page, "8:10")).toContainText("0:10 (+1)");
    await expect(row(page, "8:10")).toContainText("9 von 10 vor 0:20 (+1)");
  });

  test("picking Nahverkehr writes g=regional, and the next request asks for regional trains only", async ({
    page,
  }) => {
    const requests = await open(page);
    await expect(results(page).getByText("ICE 123")).toBeVisible();
    await page
      .getByRole("group", { name: "Zuggattungen" })
      .getByRole("button", { name: "Nahverkehr (Deutschlandticket)" })
      .click();
    await expect(page).toHaveURL(/&g=regional$/);
    await expect.poll(() => lastQuery(requests).kategorien).toBe("regional");
    await expect(rows(page)).toHaveCount(4);
    await expect(results(page).getByText(/^(ICE|IC)\b/)).toHaveCount(0);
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
    await open(page, `${BASE}&frist=10:30`);
    await expect(page.getByRole("heading", { name: "Plan a connection", level: 1 })).toBeVisible();
    await expect(page.getByRole("heading", { name: "6 connections" })).toBeVisible();
    const list = page.getByRole("list", { name: "Connections" });
    const at = (dep: string) =>
      list
        .getByRole("listitem")
        .filter({ has: page.getByTestId("dep").filter({ hasText: new RegExp(`^${dep}$`) }) });
    await expect(at("8:30")).toContainText("◌ Little data (n = 9), values vary a lot");
    await expect(at("8:10")).toContainText("9 of 10 before 9:31");
    await expect(at("8:10")).toContainText("before 10:30: 95%");
    await expect(page.getByText(/^Timetable: gtfs\.de, data by DELFI e\.V\./)).toBeVisible();
  });
});

test.describe("phone", { tag: "@phone" }, () => {
  test.skip(({ isMobile }) => !isMobile, "mobile layout");
  test.use({ viewport: { width: 375, height: 812 } });

  test("results and an expanded row fit 375 px without sideways scroll", async ({ page }) => {
    await open(page, `${BASE}&frist=10:30`);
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

  test("the band spans the row's full width on a phone", async ({ page }) => {
    await open(page);
    const band = row(page, "8:10").getByTestId("band");
    const width = (await band.boundingBox())!.width;
    const full = (await rows(page).first().boundingBox())!.width;
    expect(width).toBeGreaterThan(full * 0.8);
  });
});
