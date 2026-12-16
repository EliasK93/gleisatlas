import { expect, test, type Page } from "@playwright/test";
import {
  LINE_ID,
  mockPlanner,
  NOT_FOUND,
  queryOf,
  umstiegszeitFixture,
  UNAVAILABLE,
} from "./fixtures";

const transferRequests = (requests: URL[]) =>
  requests.filter((u) => u.pathname === "/umstiegszeit");
const lastQuery = (requests: URL[]) => queryOf(transferRequests(requests).at(-1));
const noScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

test.describe("desktop", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test("a station shows the sentence, the 80/90/95 % table, the meta line and what it means", async ({
    page,
  }) => {
    const requests = await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    await expect(page.getByRole("heading", { name: "Umstieg prüfen", level: 1 })).toBeVisible();
    await expect(
      page.getByText("In Köln Hbf reichten 11 min für 9 von 10 Ankünften", { exact: true }),
    ).toBeVisible();
    expect(lastQuery(requests)).toEqual({ bhf: "8000207", umstieg_min: "5" });
    const table = page.getByRole("table");
    await expect(table.getByRole("row")).toHaveCount(4);
    // Value and unit are joined by a no-break space, which a pattern must name.
    await expect(table.getByRole("row").nth(1)).toContainText(/80\s%.*10\smin/);
    await expect(table.getByRole("row").nth(2)).toContainText(/90\s%.*11\smin/);
    await expect(table.getByRole("row").nth(3)).toContainText(/95\s%.*15\smin/);
    await expect(page.getByText("n = 48.210 Ankünfte · letzte 120 Tage")).toBeVisible();
    await expect(page.getByText(/Verspätung der Ankunft plus .*5\smin/)).toBeVisible();
    await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Köln Hbf");
  });

  test("the answer is one card: the sentence as its title, the table, then the explanation, the 90 % row marked", async ({
    page,
  }) => {
    await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    const answer = page.getByTestId("answer");
    await expect(
      answer.getByRole("heading", { name: "In Köln Hbf reichten 11 min für 9 von 10 Ankünften" }),
    ).toBeVisible();
    await expect(answer.getByText("n = 48.210 Ankünfte · letzte 120 Tage")).toBeVisible();
    await expect(answer.getByRole("table")).toBeVisible();
    await expect(answer.getByText(/Verspätung der Ankunft plus .*5\smin/)).toBeVisible();
    // The sentence names the 90 % row, so that row is the one filled.
    const rows = answer.getByRole("row");
    await expect(rows.nth(2)).toContainText("90");
    const fill = await rows.nth(2).evaluate((el) => getComputedStyle(el).backgroundColor);
    const clear = await rows.nth(1).evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(fill).not.toBe(clear);
    expect(await rows.nth(3).evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(clear);
  });

  test("the slack writes puffer and the next request carries it; the default is not written", async ({
    page,
  }) => {
    const requests = await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207&puffer=8");
    await expect(page.getByLabel("Umstiegspuffer")).toHaveValue("8");
    await expect.poll(() => lastQuery(requests)).toEqual({ bhf: "8000207", umstieg_min: "8" });
    await expect(
      page.getByText("In Köln Hbf reichten 14 min für 9 von 10 Ankünften", { exact: true }),
    ).toBeVisible();
    await page.getByLabel("Umstiegspuffer").selectOption("5");
    await expect(page).toHaveURL(/\/umstieg\?bhf=8000207$/);
    await expect.poll(() => lastQuery(requests)).toEqual({ bhf: "8000207", umstieg_min: "5" });
  });

  test("the slack select has our chevron, not the browser's arrow", async ({ page }) => {
    await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    const slack = page.getByLabel("Umstiegspuffer");
    await expect(slack).toHaveCSS("appearance", "none");
    await expect(slack.locator("xpath=..").locator("svg")).toHaveCount(1);
    // The chevron does not take the click: it lands on the select.
    const chevron = (await slack.locator("xpath=..").locator("svg").boundingBox())!;
    expect(
      await slack.evaluate((el, p) => el === document.elementFromPoint(p.x, p.y), {
        x: chevron.x + chevron.width / 2,
        y: chevron.y + chevron.height / 2,
      }),
    ).toBe(true);
  });

  test("the skeleton is as tall as the answer's card", async ({ page }) => {
    await mockPlanner(page);
    let release = () => {};
    const held = new Promise<void>((done) => (release = done));
    await page.route(
      (url) => url.pathname === "/umstiegszeit",
      async (route) => {
        await held;
        await route.fallback();
      },
    );
    await page.goto("/umstieg?bhf=8000207");
    const skeleton = page.getByRole("status").filter({ hasText: "Daten werden geladen" });
    await expect(skeleton).toBeVisible();
    const before = (await skeleton.boundingBox())!.height;
    release();
    const after = (await page.getByTestId("answer").boundingBox())!.height;
    expect(Math.abs(before - after)).toBeLessThanOrEqual(12);
  });

  test("without a station a prompt asks for one, and a pick writes bhf", async ({ page }) => {
    const requests = await mockPlanner(page);
    await page.goto("/umstieg?k=p90");
    await expect(page).toHaveURL(/\/umstieg$/);
    await expect(page.getByRole("heading", { name: "Bahnhof wählen" })).toBeVisible();
    expect(transferRequests(requests)).toHaveLength(0);
    await page.getByRole("button", { name: /^Bahnhof/ }).click();
    await page.getByRole("combobox", { name: "Bahnhof suchen" }).fill("köln");
    await page.getByRole("option", { name: /Köln Hbf/ }).click();
    await expect(page).toHaveURL(/\/umstieg\?bhf=8000207$/);
    await expect(
      page.getByText("In Köln Hbf reichten 11 min für 9 von 10 Ankünften", { exact: true }),
    ).toBeVisible();
  });

  test("a station without arrivals gets an empty card", async ({ page }) => {
    await mockPlanner(page, { umstiegszeit: () => NOT_FOUND });
    await page.goto("/umstieg?bhf=8000207");
    await expect(
      page.getByRole("heading", { name: "Für diesen Bahnhof gibt es keine Ankünfte" }),
    ).toBeVisible();
  });

  test("a line and a train type write linie and g and narrow the request; the sentence names the line", async ({
    page,
  }) => {
    const requests = await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    await expect(page.getByRole("button", { name: /^Ankommende Linie/ })).toContainText(
      "Alle Linien",
    );
    await page.getByRole("button", { name: /^Ankommende Linie/ }).click();
    await page.getByRole("combobox", { name: "Linie suchen" }).fill("re57");
    await page.getByRole("option", { name: /RE57/ }).click();
    await expect(page).toHaveURL(/\/umstieg\?bhf=8000207&linie=RE57%3A08000080$/);
    await expect
      .poll(() => lastQuery(requests))
      .toEqual({ bhf: "8000207", umstieg_min: "5", linie: LINE_ID });
    await expect(page.getByRole("button", { name: /^Ankommende Linie/ })).toContainText(
      "RE57 Dortmund Hbf – Warburg (Westf)",
    );
    await expect(
      page.getByText("Mit RE57 in Köln Hbf reichten 8 min für 9 von 10 Ankünften", {
        exact: true,
      }),
    ).toBeVisible();
    await page
      .getByRole("group", { name: "Zuggattungen" })
      .getByRole("button", { name: "Nahverkehr", exact: true })
      .click();
    await expect(page).toHaveURL(/&linie=RE57%3A08000080&g=regional$/);
    await expect
      .poll(() => lastQuery(requests))
      .toEqual({ bhf: "8000207", umstieg_min: "5", linie: LINE_ID, kategorie: "regional" });
    await page.getByRole("button", { name: "Linie entfernen" }).click();
    await expect(page).toHaveURL(/\/umstieg\?bhf=8000207&g=regional$/);
    await expect(
      page.getByText("Im Nahverkehr reichten in Köln Hbf 11 min für 9 von 10 Ankünften", {
        exact: true,
      }),
    ).toBeVisible();
  });

  test("a selection without arrivals gets its own card", async ({ page }) => {
    await mockPlanner(page, {
      umstiegszeit: (b, m, linie, kategorie) =>
        linie ? NOT_FOUND : umstiegszeitFixture(b, m, linie, kategorie),
    });
    await page.goto(`/umstieg?bhf=8000207&linie=${encodeURIComponent(LINE_ID)}`);
    await expect(
      page.getByRole("heading", { name: "Keine Ankünfte dieser Auswahl in den letzten 120 Tagen" }),
    ).toBeVisible();
    await expect(page.getByText("Für diesen Bahnhof gibt es keine Ankünfte")).toHaveCount(0);
    await expect(page.getByText(/gibt es mehr Ankünfte/)).toHaveCount(0);
    // The button drops the line and the train type, and the station's own answer shows.
    await page.getByRole("button", { name: "Auswahl aufheben" }).click();
    await expect(page).toHaveURL(/\/umstieg\?bhf=8000207$/);
    await expect(
      page.getByText("In Köln Hbf reichten 11 min für 9 von 10 Ankünften", { exact: true }),
    ).toBeVisible();
  });

  test("another line shows the skeleton, not the old minutes; another slack keeps them, dimmed", async ({
    page,
  }) => {
    await mockPlanner(page);
    let releaseSlack = () => {};
    let releaseLine = () => {};
    const slack = new Promise<void>((done) => (releaseSlack = done));
    const line = new Promise<void>((done) => (releaseLine = done));
    await page.route(
      (url) => url.pathname === "/umstiegszeit",
      async (route) => {
        const q = new URL(route.request().url()).searchParams;
        if (q.get("umstieg_min") === "8") await slack;
        if (q.has("linie")) await line;
        await route.fallback();
      },
    );
    await page.goto("/umstieg?bhf=8000207");
    const old = page.getByText("In Köln Hbf reichten 11 min für 9 von 10 Ankünften", {
      exact: true,
    });
    await expect(old).toBeVisible();
    await expect(page.getByTestId("answer")).toHaveCSS("opacity", "1");
    await page.getByLabel("Umstiegspuffer").selectOption("8");
    await expect(old).toBeVisible();
    await expect(page.getByTestId("answer")).toHaveCSS("opacity", "0.6");
    releaseSlack();
    await expect(
      page.getByText("In Köln Hbf reichten 14 min für 9 von 10 Ankünften", { exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: /^Ankommende Linie/ }).click();
    await page.getByRole("combobox", { name: "Linie suchen" }).fill("re57");
    await page.getByRole("option", { name: /RE57/ }).click();
    await expect(
      page.getByRole("status").filter({ hasText: "Daten werden geladen" }),
    ).toBeVisible();
    await expect(page.getByText(/reichten 14 min/)).toHaveCount(0);
    releaseLine();
    await expect(
      page.getByText("Mit RE57 in Köln Hbf reichten 11 min für 9 von 10 Ankünften", {
        exact: true,
      }),
    ).toBeVisible();
  });

  test("the fields' boxes share their top edge and their height", async ({ page }) => {
    await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    await expect(page.getByRole("table")).toBeVisible();
    const boxes = await Promise.all(
      [
        page.getByRole("button", { name: /^Bahnhof/ }),
        page.getByRole("button", { name: /^Ankommende Linie/ }),
        page.getByLabel("Umstiegspuffer"),
        page.getByRole("group", { name: "Zuggattungen" }),
      ].map(async (l) => (await l.boundingBox())!),
    );
    for (const b of boxes) {
      expect(Math.abs(b.y - boxes[0].y)).toBeLessThanOrEqual(1);
      expect(Math.abs(b.height - boxes[0].height)).toBeLessThanOrEqual(1);
    }
  });

  test("a 503 says the check is not available here", async ({ page }) => {
    await mockPlanner(page, { umstiegszeit: () => UNAVAILABLE });
    await page.goto("/umstieg?bhf=8000207");
    await expect(
      page.getByRole("heading", { name: "Der Planer ist hier noch nicht verfügbar" }),
    ).toBeVisible();
  });
});

test(
  "Teilen stands beside the title, not on a row of its own",
  { tag: "@phone" },
  async ({ page }) => {
    await mockPlanner(page);
    await page.goto("/umstieg");
    const title = (await page.getByRole("heading", { level: 1 }).boundingBox())!;
    const share = (await page.getByRole("button", { name: "Teilen" }).boundingBox())!;
    expect(share.y).toBeLessThanOrEqual(title.y + 2);
    expect(share.y + share.height).toBeGreaterThan(title.y);
    expect(share.x).toBeGreaterThan(title.x + title.width / 2);
    // A long lead beside it must not squeeze the tap area.
    expect(share.width).toBeGreaterThanOrEqual(44);
  },
);

test.describe("phone", { tag: "@phone" }, () => {
  test.skip(({ isMobile }) => !isMobile, "mobile layout");
  test.use({ viewport: { width: 375, height: 812 } });

  test("the transfer check fits 375 px without sideways scroll", async ({ page }) => {
    await mockPlanner(page);
    await page.goto("/umstieg?bhf=8000207");
    await expect(page.getByRole("table")).toBeVisible();
    expect(await noScroll(page)).toBe(true);
  });

  test("Mehr links both planner pages when the plan dates exist", async ({ page }) => {
    await mockPlanner(page);
    await page.goto("/mehr");
    const main = page.getByRole("main");
    await expect(main.getByRole("link", { name: "Umstieg prüfen" })).toHaveAttribute(
      "href",
      "/umstieg",
    );
    await expect(main.getByRole("link", { name: "Verbindung planen" })).toHaveAttribute(
      "href",
      "/planen",
    );
  });
});
