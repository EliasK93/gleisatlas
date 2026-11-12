import { expect, test, type Page } from "@playwright/test";
import { mockPlanner, NOT_FOUND, queryOf, UNAVAILABLE } from "./fixtures";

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

  test("a 503 says the check is not available here", async ({ page }) => {
    await mockPlanner(page, { umstiegszeit: () => UNAVAILABLE });
    await page.goto("/umstieg?bhf=8000207");
    await expect(
      page.getByRole("heading", { name: "Der Planer ist hier noch nicht verfügbar" }),
    ).toBeVisible();
  });
});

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
