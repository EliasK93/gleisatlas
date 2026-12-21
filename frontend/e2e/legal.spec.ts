import { expect, test, type Page } from "@playwright/test";
import { IMPRESSUM, mockApi } from "./fixtures";

const h1 = (page: Page) => page.getByRole("heading", { level: 1 });

test.beforeEach(async ({ page }) => {
  await mockApi(page);
});

test(
  "the map links to the legal pages: in the sidebar, or via Mehr on a phone",
  { tag: "@phone" },
  async ({ page, isMobile }) => {
    await page.goto("/karte");
    await expect(page.getByRole("contentinfo")).toHaveCount(0);
    if (isMobile) await page.getByRole("link", { name: "Mehr" }).click();
    await page.getByRole("link", { name: "Impressum" }).click();
    await expect(page).toHaveURL(/\/impressum$/);
    await expect(h1(page)).toHaveText("Impressum");
    if (isMobile) await page.getByRole("link", { name: "Mehr" }).click();
    await page.getByRole("link", { name: "Datenschutz", exact: true }).click();
    await expect(page).toHaveURL(/\/datenschutz$/);
    await expect(h1(page)).toHaveText("Datenschutz");
  },
);

test("the footer has no legal links, the sidebar has all three in one line", async ({ page }) => {
  await page.goto("/muster/heatmap");
  await expect(page.getByRole("contentinfo").getByRole("link")).toHaveText([
    "piebro/deutsche-bahn-data",
    "CC BY 4.0",
  ]);
  const links = page.getByTestId("legal-links").getByRole("link");
  await expect(links).toHaveText(["Quellcode", "Datenschutz", "Impressum"]);
  await expect(links.nth(2)).toHaveAttribute("href", "/impressum");
  const tops = await links.evaluateAll((all) => all.map((a) => a.getBoundingClientRect().top));
  expect(new Set(tops).size).toBe(1);
});

test("the sidebar links to the source code, which carries the licences", async ({ page }) => {
  await page.goto("/muster/heatmap");
  await expect(
    page.getByTestId("legal-links").getByRole("link", { name: "Quellcode" }),
  ).toHaveAttribute("href", "https://github.com/EliasK93/gleisatlas");
});

test("the legal links keep the filters in the query string", async ({ page }) => {
  await page.goto("/muster/heatmap?g=fern");
  const legal = page.getByTestId("legal-links");
  await expect(legal.getByRole("link", { name: "Impressum" })).toHaveAttribute(
    "href",
    "/impressum?g=fern",
  );
  await legal.getByRole("link", { name: "Datenschutz" }).click();
  await expect(page).toHaveURL(/\/datenschutz\?g=fern$/);
  await page.getByRole("main").getByRole("link", { name: "Impressum" }).click();
  await expect(page).toHaveURL(/\/impressum\?g=fern$/);
});

test("the Impressum shows the provider, then Kontakt and Datenschutz", async ({ page }) => {
  await page.goto("/impressum?g=fern");
  const main = page.getByRole("main");
  await expect(main.locator("address")).toHaveText(
    `${IMPRESSUM.name}${IMPRESSUM.street}${IMPRESSUM.city}`,
  );
  await expect(main.getByRole("heading", { level: 2 })).toHaveText(["Kontakt", "Datenschutz"]);
  await expect(main.getByRole("link", { name: IMPRESSUM.email })).toHaveAttribute(
    "href",
    `mailto:${IMPRESSUM.email}`,
  );
  await expect(main).toContainText("Hinweise zum Datenschutz stehen in der Datenschutzerklärung.");
  await main.getByRole("link", { name: "Datenschutzerklärung" }).click();
  await expect(page).toHaveURL(/\/datenschutz\?g=fern$/);
});

test("the privacy page names the controller and the map provider", async ({ page }) => {
  await page.goto("/datenschutz");
  const main = page.getByRole("main");
  await expect(main.getByRole("heading", { level: 2 })).toHaveCount(7);
  await expect(main.getByRole("link", { name: "Impressum" })).toHaveAttribute("href", "/impressum");
  await expect(main.getByRole("link", { name: "OpenFreeMap", exact: true })).toHaveAttribute(
    "href",
    "https://openfreemap.org",
  );
  await expect(main).toContainText("tiles.openfreemap.org");
  await expect(main).toContainText("Hyperknot");
  await expect(main).toContainText("Cloudflare");
  await expect(
    main.getByRole("link", { name: "Datenschutzerklärung von OpenFreeMap" }),
  ).toHaveAttribute("href", "https://openfreemap.org/privacy/");
});

test("the privacy page names the hosting provider and the e-mail forwarding", async ({ page }) => {
  await page.goto("/datenschutz");
  const main = page.getByRole("main");
  await expect(main).toContainText("Hetzner");
  await expect(main).toContainText("Falkenstein");
  await expect(main).toContainText("Cloudflare Email Routing");
  await expect(main).not.toContainText("INWX");
  await expect(main).not.toContainText("Azure");
});

test.describe("English browser", () => {
  test.use({ locale: "en-US" });

  test("both pages read in English", async ({ page }) => {
    await page.goto("/impressum");
    await expect(h1(page)).toHaveText("Legal notice");
    await expect(page.getByRole("main")).toContainText(IMPRESSUM.name);
    await page.getByTestId("legal-links").getByRole("link", { name: "Privacy" }).click();
    await expect(h1(page)).toHaveText("Privacy");
    const main = page.getByRole("main");
    await expect(main).toContainText("OpenFreeMap");
    await expect(main).toContainText("Hetzner");
    await expect(main).toContainText("Cloudflare Email Routing");
    await expect(main).not.toContainText("Azure");
    await expect(main).toContainText("Hyperknot");
    await expect(main).toContainText("Cloudflare");
    await expect(main.getByRole("link", { name: "OpenFreeMap's privacy policy" })).toHaveAttribute(
      "href",
      "https://openfreemap.org/privacy/",
    );
    await expect(main.getByRole("link", { name: "Legal notice" })).toBeVisible();
  });
});
