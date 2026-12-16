import { expect, test, type Locator, type Page } from "@playwright/test";
import { EMPTY_HEATMAP, fontsReady, heatmapFixture, mockApi, NOT_FOUND, queryOf } from "./fixtures";

// Scale tokens from theme.css as the browser reports them.
const R1 = "rgb(33, 102, 172)";
const R2 = "rgb(103, 169, 207)";
const R4 = "rgb(239, 138, 71)";
const R5 = "rgb(178, 24, 43)";
const C3 = "rgb(133, 140, 153)";
const C5 = "rgb(54, 60, 71)";
const CANCEL = "rgb(93, 102, 117)";
// The legend entry (with its ✕ swatch), not the cell labels "…: nur Ausfälle (n = 40)".
const LEGEND_ONLY_CANCELLED = /nur Ausfälle$/;

/** Desktop grid: row = weekday (0 = Monday), column = hour; column 24 is "Ø Tag". */
const cell = (page: Page, row: number, col: number) =>
  page.getByRole("table").locator("tbody tr").nth(row).getByRole("cell").nth(col);

test.describe("grid (desktop)", () => {
  test.skip(({ isMobile }) => isMobile, "desktop layout");

  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/heatmap");
  });

  test("7 weekday rows, hatched thin cells, approximate values, day totals", async ({ page }) => {
    await expect(page.getByRole("table").locator("tbody tr")).toHaveCount(7);
    await expect(cell(page, 0, 3)).toContainText("Montag 3–4 Uhr: Zu wenig Fahrten (n = 9)");
    await expect(cell(page, 6, 3)).toContainText("Zu wenig Fahrten (n = 0)");
    await expect(cell(page, 0, 5)).toContainText("Montag 5–6 Uhr: ~75 % pünktlich, n = 30");
    await expect(cell(page, 1, 7)).toContainText("Dienstag 7–8 Uhr: 75 % pünktlich, n = 1.240");
    await expect(cell(page, 0, 24)).toHaveText("81 %");
    await expect(page.getByText("n = 203.000 Halte · Sept. 2026")).toBeVisible();
  });

  test("boundary values land in the right class; the metric switch sets k", async ({ page }) => {
    await expect(cell(page, 0, 0)).toHaveCSS("background-color", R1);
    await expect(cell(page, 0, 0)).toContainText("90 % pünktlich");
    await expect(cell(page, 0, 1)).toHaveCSS("background-color", R2);
    await expect(cell(page, 0, 2)).toHaveCSS("background-color", R5);
    await page.getByRole("button", { name: "Typische Verspätung" }).click();
    await expect(page).toHaveURL(/[?&]k=median/);
    await expect(page.getByRole("button", { name: "Typische Verspätung" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(cell(page, 0, 4)).toHaveCSS("background-color", R2);
    await expect(cell(page, 0, 4)).toContainText("typisch 1 min verspätet");
  });

  test("the class follows the shown, rounded value; 60 % is class 4", async ({ page }) => {
    await expect(cell(page, 0, 6)).toContainText("89 % pünktlich");
    await expect(cell(page, 0, 6)).toHaveCSS("background-color", R2);
    await expect(cell(page, 0, 7)).toContainText("90 % pünktlich");
    await expect(cell(page, 0, 7)).toHaveCSS("background-color", R1);
    await expect(cell(page, 0, 9)).toContainText("60 % pünktlich");
    await expect(cell(page, 0, 9)).toHaveCSS("background-color", R4);
  });

  test("only-cancelled cells have their own look and are not thin", async ({ page }) => {
    const only = cell(page, 0, 8);
    await expect(only).toHaveCSS("background-color", CANCEL);
    await expect(only).toContainText("Montag 8–9 Uhr: nur Ausfälle (n = 40)");
    await expect(only).toContainText("✕");
    await only.hover();
    await expect(page.getByRole("tooltip")).toHaveText("Montag 8–9 Uhr: nur Ausfälle (n = 40)");
    await expect(page.getByText(LEGEND_ONLY_CANCELLED)).toBeVisible();
  });

  test("delay metrics gate on arrived stops, Ausfälle on all stops", async ({ page }) => {
    await expect(cell(page, 0, 10)).toContainText("Montag 10–11 Uhr: Zu wenig Fahrten (n = 20)");
    await expect(cell(page, 0, 11)).toContainText("Montag 11–12 Uhr: ~75 % pünktlich, n = 60");
    await page.getByRole("button", { name: "Ausfälle" }).click();
    await expect(cell(page, 0, 10)).toContainText("~50,0 % ausgefallen, n = 20");
    await expect(cell(page, 0, 11)).toContainText("Montag 11–12 Uhr: 50,0 % ausgefallen, n = 60");
    await expect(cell(page, 1, 0)).toHaveCSS("background-color", C3);
    await expect(cell(page, 0, 8)).toHaveCSS("background-color", C5);
    await expect(page.getByText(LEGEND_ONLY_CANCELLED)).toHaveCount(0);
  });

  test("tooltip on hover and values as a table", async ({ page }) => {
    await cell(page, 0, 0).hover();
    await expect(page.getByRole("tooltip")).toContainText("Montag 0–1 Uhr: 90 % pünktlich");
    const toggle = page.getByRole("button", { name: "Als Tabelle anzeigen" });
    await expect(cell(page, 0, 0).getByText("90 %", { exact: true })).toBeHidden();
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await expect(cell(page, 0, 0).getByText("90 %", { exact: true })).toBeVisible();
  });

  test("Zusammenfassung names the worst and best slot and the thin cells", async ({ page }) => {
    const card = page.getByRole("region", { name: "Zusammenfassung" });
    await expect(card).toContainText("Am unzuverlässigsten: Montag 2–3 Uhr · 59 % pünktlich");
    await expect(card).toContainText("Am zuverlässigsten: Montag 0–1 Uhr · 90 % pünktlich");
    await expect(card.locator("b", { hasText: "59 %" })).toBeVisible();
    await expect(card).toContainText("3 Felder haben zu wenige Halte für eine Aussage.");
  });

  test("Zusammenfassung ends with its content and has no filler subtitle", async ({ page }) => {
    const card = page.getByRole("region", { name: "Zusammenfassung" });
    await expect(card).toBeVisible();
    await expect(card.getByText("Automatisch aus den Daten formuliert")).toHaveCount(0);
    const grid = (await page.getByTestId("heatmap-grid").boundingBox())!;
    const glance = (await card.boundingBox())!;
    // Stretched to the grid's card it would end where that card ends.
    expect(glance.y + glance.height).toBeLessThan(grid.y + grid.height - 40);
  });

  test("no cell prints a value on any metric: only the cross of an all-cancelled cell is visible text", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    for (const k of ["", "?k=median", "?k=p90", "?k=ausfall"]) {
      await page.goto(`/muster/heatmap${k}`);
      await expect(page.getByRole("table")).toBeVisible();
      await fontsReady(page);
      // The labels for screen readers stay.
      await expect(cell(page, 0, 0).locator(".sr-only")).toContainText("Montag 0–1 Uhr: ");
      const texts = await page
        .getByRole("table")
        .locator('tbody td [aria-hidden="true"]')
        .allTextContents();
      // The all-cancelled cell is no cross on the cancellation metric, where it is an ordinary step.
      expect(
        texts.filter((x) => x.trim() !== ""),
        k,
      ).toEqual(k === "?k=ausfall" ? [] : ["✕"]);
    }
  });

  test("the cross in an all-cancelled cell is 11 px in the cancellation text colour, and so in the legend", async ({
    page,
  }) => {
    const cross = cell(page, 0, 8).locator('[aria-hidden="true"]');
    await expect(cross).toHaveText("✕");
    await expect(cross).toHaveCSS("font-size", "11px");
    await expect(cross).toHaveCSS("color", "rgb(255, 255, 255)");
    const swatch = page.getByText(LEGEND_ONLY_CANCELLED).locator("i");
    await expect(swatch).toHaveCSS("font-size", "11px");
    await expect(swatch).toHaveCSS("color", "rgb(255, 255, 255)");
  });

  test("the cross in the legend swatch is centred in it on both axes", async ({ page }) => {
    await fontsReady(page);
    const swatch = page.getByText(LEGEND_ONLY_CANCELLED).locator("i");
    const off = await swatch.evaluate((el) => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const glyph = range.getBoundingClientRect();
      const box = el.getBoundingClientRect();
      return {
        x: glyph.left + glyph.width / 2 - (box.left + box.width / 2),
        y: glyph.top + glyph.height / 2 - (box.top + box.height / 2),
      };
    });
    expect(Math.abs(off.x), "horizontal offset").toBeLessThan(1);
    expect(Math.abs(off.y), "vertical offset").toBeLessThan(1);
  });
});

test.describe("grid (mobile)", { tag: "@phone" }, () => {
  test.skip(({ isMobile }) => !isMobile, "mobile layout");

  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await page.goto("/muster/heatmap");
  });

  test("transposed grid keeps the hidden cell labels and has a Ø row", async ({ page }) => {
    const table = page.getByRole("table");
    await expect(table.locator("tbody tr").nth(3).getByRole("cell").first()).toContainText(
      "Montag 3–4 Uhr: Zu wenig Fahrten (n = 9)",
    );
    await expect(table.locator("tfoot tr").getByRole("rowheader")).toHaveText("Ø");
    await expect(table.locator("tfoot td").first()).toHaveText("81 %");
  });

  test("the tooltip clears on scroll and on a tap outside the grid", async ({ page }) => {
    const first = page.getByRole("table").locator("tbody td").first();
    const tip = page.getByRole("tooltip");
    await first.tap();
    await expect(tip).toBeVisible();
    await page.evaluate(() => scrollBy(0, 100));
    await expect(tip).toHaveCount(0);
    await first.tap();
    await expect(tip).toBeVisible();
    await page.getByRole("heading", { level: 1 }).tap();
    await expect(tip).toHaveCount(0);
  });

  test("small controls have a hit area of at least 44 px", async ({ page }) => {
    /** True when a tap 21 px above and below the centre still lands on the control. */
    const tall = (l: Locator) =>
      l.evaluate((el) => {
        el.scrollIntoView({ block: "center", inline: "center" });
        const r = el.getBoundingClientRect();
        const x = r.left + r.width / 2;
        const y = r.top + r.height / 2;
        return [-21, 21].every((dy) => el.contains(document.elementFromPoint(x, y + dy)));
      });
    const controls = [
      page.locator("label").filter({ hasText: "Gattung" }),
      page.getByRole("button", { name: /^Bahnhof/ }),
      page.getByRole("button", { name: "Zurücksetzen", exact: true }),
      page.getByRole("button", { name: "Teilen" }),
      page.getByRole("button", { name: "Als Tabelle anzeigen" }),
      ...["Pünktlichkeit", "Typische Verspätung", "Schlechteste 10 %", "Ausfälle"].map((name) =>
        page.getByRole("button", { name, exact: true }),
      ),
    ];
    for (const c of controls) expect(await tall(c), `${await c.textContent()}`).toBe(true);
  });
});

test("Gattung sets g and requests gattung=fern", async ({ page }) => {
  const requests = await mockApi(page);
  await page.goto("/muster/heatmap");
  await page.getByLabel("Gattung").selectOption("fern");
  await expect(page).toHaveURL(/[?&]g=fern/);
  await expect
    .poll(() =>
      requests.some((u) => u.pathname === "/heatmap" && u.searchParams.get("gattung") === "fern"),
    )
    .toBe(true);
});

test("Bahnhof sets bhf and the chip keeps the name after a reload", async ({ page }) => {
  const requests = await mockApi(page);
  await page.goto("/muster/heatmap");
  await page.getByRole("button", { name: /^Bahnhof/ }).click();
  await page.getByRole("combobox", { name: "Bahnhof suchen" }).fill("köln");
  await page.getByRole("option", { name: /Köln Hbf/ }).click();
  await expect(page).toHaveURL(/[?&]bhf=8000207/);
  await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Köln Hbf");
  await page.reload();
  await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Köln Hbf");
  expect(requests.some((u) => u.pathname === "/stationen/8000207")).toBe(true);
  expect(requests.some((u) => u.searchParams.get("eva") === "8000207")).toBe(true);
});

test("another station shows the skeleton until its own cells arrive", async ({ page }) => {
  await mockApi(page);
  let release = () => {};
  const held = new Promise<void>((done) => (release = done));
  await page.route(
    (url) => url.pathname === "/heatmap" && url.searchParams.get("eva") === "8000105",
    async (route) => {
      await held;
      await route.fallback();
    },
  );
  await page.goto("/muster/heatmap?bhf=8000207");
  await expect(page.getByRole("table")).toBeVisible();
  await page.evaluate(() => {
    history.pushState(null, "", "/muster/heatmap?bhf=8000105");
    dispatchEvent(new PopStateEvent("popstate"));
  });
  await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Frankfurt");
  await expect(page.getByRole("status").filter({ hasText: "Daten werden geladen" })).toBeVisible();
  await expect(page.getByRole("table")).toHaveCount(0);
  release();
  await expect(page.getByRole("table")).toBeVisible();
});

test("the station popover closes when focus tabs out of it", async ({ page }) => {
  await mockApi(page);
  await page.goto("/muster/heatmap");
  await page.getByRole("button", { name: /^Bahnhof/ }).click();
  const search = page.getByRole("combobox", { name: "Bahnhof suchen" });
  await expect(search).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(search).toBeHidden();
});

test("Zurücksetzen clears all filters", async ({ page }) => {
  await mockApi(page);
  await page.goto("/muster/heatmap?g=fern&bhf=8000207&k=median");
  await page.getByRole("button", { name: "Zurücksetzen" }).click();
  await expect(page).toHaveURL(/\/muster\/heatmap$/);
  await expect(page.getByLabel("Gattung")).toHaveValue("");
});

test("Teilen copies the link", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await mockApi(page);
  await page.goto("/muster/heatmap?g=fern");
  await page.getByRole("button", { name: "Teilen" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Link kopiert" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(/g=fern$/);
});

test("invalid URL values are dropped, so Teilen never copies them", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await mockApi(page);
  await page.goto("/muster/heatmap?g=xyz&k=median&von=2026-9");
  await expect(page).toHaveURL(/\/muster\/heatmap\?k=median$/);
  await page.getByRole("button", { name: "Teilen" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Link kopiert" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(/\?k=median$/);
});

test("the line page's keys are dropped from the URL", async ({ page }) => {
  await mockApi(page);
  await page.goto("/muster/heatmap?richtung=2&abschnitt=08000080-08000149&k=median");
  await expect(page).toHaveURL(/\/muster\/heatmap\?k=median$/);
});

const LINE = "linie=RE57%3A08000080";
const heatmapRequests = (all: URL[]) => all.filter((u) => u.pathname === "/heatmap");
const lastHeatmap = (all: URL[]) => queryOf(heatmapRequests(all).at(-1));

test("a line goes into the request and its title into the chip; a station is dropped", async ({
  page,
}) => {
  const all = await mockApi(page);
  await page.goto(`/muster/heatmap?bhf=8000207&${LINE}&g=fern&k=median`);
  await expect(page.getByRole("table")).toBeVisible();
  // The line wins over the station, as on the time series page.
  await expect(page).toHaveURL(`/muster/heatmap?g=fern&${LINE}&k=median`);
  expect(lastHeatmap(all)).toEqual({ gattung: "fern", linie: "RE57:08000080" });
  await expect(page.getByText(/^Linie:/)).toContainText("RE57 · Köln Hbf");
  await expect(page.getByRole("button", { name: /^Bahnhof/ })).toContainText("Alle");
  await expect(page.getByText("n = 203.000 Halte · Sept. 2026")).toBeVisible();
});

test("the Linie chip picks a line and asks again; its x removes the line", async ({ page }) => {
  const all = await mockApi(page);
  await page.goto("/muster/heatmap?bhf=8000207");
  await expect(page.getByRole("table")).toBeVisible();
  expect(lastHeatmap(all)).toEqual({ gattung: "alle", eva: "8000207" });
  await page.getByRole("button", { name: /^Linie:\s*Alle$/ }).click();
  const field = page.getByRole("combobox", { name: "Linie suchen" });
  await field.fill("re57");
  await page
    .getByRole("listbox", { name: "Linie" })
    .getByText("RE57 Dortmund Hbf – Warburg (Westf)")
    .click();
  await expect(page).toHaveURL(`/muster/heatmap?${LINE}`);
  await expect.poll(() => lastHeatmap(all)).toEqual({ gattung: "alle", linie: "RE57:08000080" });
  await expect(page.getByText(/^Linie:/)).toContainText("RE57 · Köln Hbf");
  await page.getByRole("button", { name: "Linie entfernen" }).click();
  await expect(page).toHaveURL(/\/muster\/heatmap$/);
  await expect.poll(() => lastHeatmap(all)).toEqual({ gattung: "alle" });
  await expect(page.getByText(/^Linie:/)).toContainText("Alle");
});

test("a line the API does not know has its own state with a way back", async ({ page }) => {
  await mockApi(page, (linie) => (linie ? NOT_FOUND : heatmapFixture()));
  await page.goto(`/muster/heatmap?g=fern&${LINE}`);
  await expect(page.getByText("Diese Linie gibt es in den Daten nicht (mehr)")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await page.getByRole("button", { name: "Auswahl entfernen" }).click();
  await expect(page).toHaveURL(/\/muster\/heatmap\?g=fern$/);
  await expect(page.getByRole("table")).toBeVisible();
});

test("a line without journeys in the filters shows the empty state", async ({ page }) => {
  await mockApi(page, (linie) => (linie ? EMPTY_HEATMAP : heatmapFixture()));
  await page.goto(`/muster/heatmap?${LINE}`);
  await expect(page.getByText("Für diese Filter gibt es keine Fahrten")).toBeVisible();
  await page.getByRole("button", { name: "Filter zurücksetzen" }).click();
  await expect(page).toHaveURL(/\/muster\/heatmap$/);
  await expect(page.getByRole("table")).toBeVisible();
});

test("empty state offers a reset", async ({ page }) => {
  await mockApi(page, () => EMPTY_HEATMAP);
  await page.goto("/muster/heatmap?g=fern");
  await expect(page.getByText("Für diese Filter gibt es keine Fahrten")).toBeVisible();
  await page.getByRole("button", { name: "Filter zurücksetzen" }).click();
  await expect(page).toHaveURL(/\/muster\/heatmap$/);
});

test("error state keeps the filters and recovers on retry", async ({ page }) => {
  let calls = 0;
  await mockApi(page, () => (calls++ === 0 ? null : heatmapFixture()));
  await page.goto("/muster/heatmap?g=fern");
  await expect(page.getByRole("alert")).toContainText("Daten konnten nicht geladen werden.");
  await page.getByRole("button", { name: "Erneut versuchen" }).click();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(page).toHaveURL(/[?&]g=fern/);
});

test("after 5 seconds the skeleton says the server is starting, and counts the seconds", async ({
  page,
}) => {
  await mockApi(page);
  await page.route(
    (url) => url.pathname === "/heatmap",
    () => new Promise(() => {}),
  );
  await page.clock.install();
  await page.goto("/muster/heatmap");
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
    await page.goto("/muster/heatmap");
    await expect(page.getByRole("table")).toBeVisible();
    const title = (await page.getByRole("heading", { level: 1 }).boundingBox())!;
    const share = (await page.getByRole("button", { name: "Teilen" }).boundingBox())!;
    expect(share.y).toBeLessThanOrEqual(title.y + 2);
    expect(share.y + share.height).toBeGreaterThan(title.y);
    expect(share.x).toBeGreaterThan(title.x + title.width / 2);
  },
);
