// Targets on hold (scripts/held-targets.json, tunaOS#5971) against the
// committed catalog: the page says there is no download, offers no other way
// to the same installer, and never opens on one of them.
const { test, expect } = require("@playwright/test");
const { targets } = require("../../scripts/held-targets.json");
const snapshot = require("../../app/public/catalog-snapshot.json");
const config = require("../../app/public/builder-config.json");

const WRITER = { version: "1.0.0", assets: { "linux-x86_64": { url: "https://github.com/tuna-os/escape-hatch/releases/download/v1/app.flatpak" } } };
async function open(page, url) {
  await page.route("https://**/*", route => route.abort());
  await page.route("**/tbox.wasm", route => route.abort());
  await page.route("**/wasm_exec.js", route => route.fulfill({ contentType: "text/javascript", body: "" }));
  await page.route("**/downloads.json", route => route.fulfill({ json: { schemaVersion: 1, prebuilt: {}, mediaWriter: WRITER } }));
  await page.addInitScript(() => { navigator.storage.estimate = async () => ({ quota: 100e9, usage: 0 }); });
  await page.goto(url);
}
const ref = key => key.replace(/:linux\/.*/, "");
const image = key => snapshot.targets.find(t => t.targetKey === key).publication.ref.replace("ghcr.io/", "");
// The quick view lists the standard GNOME image of the released bases. A link
// to any other one opens the full builder.
const quick = key => /^[a-z]+:gnome:/.test(key);
const route = page => page.evaluate(() => window.tboxQuickRoute());
const ready = page => page.waitForFunction(() => window.tboxQuickRoute && document.querySelectorAll("#quick-desktops input").length > 0);

test("the bare page opens on a desktop that has a download", async ({ page }) => {
  await open(page, "/");
  await ready(page);
  const chosen = await route(page);
  expect(["browser", "installer"]).toContain(chosen.kind);
  expect(targets.map(ref)).not.toContain(`${chosen.base}:${chosen.desktop}`);
  await expect(page.locator("#quick-download")).toBeEnabled();
});

for (const key of targets.filter(quick)) {
  test(`${key}: a tunaos.org link shows that there is no download yet`, async ({ page }) => {
    await open(page, `/?image=${encodeURIComponent(image(key))}`);
    await ready(page);
    expect(await route(page)).toMatchObject({ kind: "held", desktop: "gnome", base: key.split(":")[0] });
    const text = await page.evaluate(() => HELD_TEXT);
    await expect(page.locator("#quick-meta")).toHaveText(text);
    for (const id of ["#quick-download", "#quick-prebuilt", "#quick-app", "#quick-customize", "#quick-usb"]) {
      await expect(page.locator(id)).toBeHidden();
    }
  });
}

for (const key of targets.filter(k => !quick(k))) {
  test(`${key}: the full builder selects nothing for a link to it`, async ({ page }) => {
    await open(page, `/?image=${encodeURIComponent(image(key))}`);
    await expect(page.locator("#introspect")).toBeVisible();
    await page.locator("#introspect").click();
    await expect(page.locator("#stage")).toHaveText(await page.evaluate(() => HELD_TEXT));
    await expect(page.locator("#build")).toBeDisabled();
    await expect(page.locator("#fallbackcard")).toBeHidden();
  });
}

test("the full builder explains a held default and selects no other image", async ({ page }) => {
  test.skip(!targets.includes(config.default_selection.leaf_id), "the default is not on hold");
  await open(page, "/?customize=1");
  await expect(page.locator("#guided-unavailable")).toContainText(await page.evaluate(() => HELD_TEXT));
  await expect(page.locator("#image")).toHaveValue("");
  // No image is chosen yet: a plan can still be saved and restored.
  await page.locator("#planning-recovery > summary").click();
  await page.locator("#save-plan").click();
  await page.locator("#restore-plan").click();
  await expect(page.locator("#plan-status")).toContainText("Nothing has been built");
});

test("a qualification run can still build a held target", async ({ page }) => {
  await page.addInitScript(() => { globalThis.__TBOX_DIAGNOSTIC_UNQUALIFIED__ = { kind: "diagnostic-unqualified", image: "tuna-os/skipjack:gnome" }; });
  await open(page, "/?customize=1");
  expect(await page.evaluate(k => guidedModel.leaves.find(l => l.id === k).selectable, "skipjack:gnome:linux/amd64")).toBe(true);
});
