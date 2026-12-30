// What the page does with an image that failed its test or that carries a
// defective installer (tunaOS#5971): it says that there is no download, offers
// no other way to the same image, and never opens on it. An image that nothing
// has tested stays available, with a label. The results are made up here, so a target that comes back, or that
// fails tomorrow, does not change these tests.
const { test, expect } = require("@playwright/test");
const { offersCatalogFixture } = require("./qualified-catalog-fixture");
const snapshot = require("../../app/public/catalog-snapshot.json");
const config = require("../../app/public/builder-config.json");

const DEFAULT = config.default_selection.leaf_id;
const KDE = "yellowfin:kde:linux/amd64";
const HIDDEN = {
  "defective installer": ["withheld", "installer-predates-tpm-fix"],
  "failed test": ["withheld", "test-failed"],
};
const WRITER = { version: "1.0.0", assets: { "linux-x86_64": { url: "https://github.com/tuna-os/escape-hatch/releases/download/v1/app.flatpak" } } };
async function open(page, url, states, options) {
  await offersCatalogFixture(page, states, options);
  await page.route("https://**/*", route => route.abort());
  await page.route("**/tbox.wasm", route => route.abort());
  await page.route("**/wasm_exec.js", route => route.fulfill({ contentType: "text/javascript", body: "" }));
  await page.route("**/downloads.json", route => route.fulfill({ json: { schemaVersion: 1, prebuilt: {}, mediaWriter: WRITER } }));
  await page.addInitScript(() => { navigator.storage.estimate = async () => ({ quota: 100e9, usage: 0 }); });
  await page.goto(url);
}
const entryOf = key => snapshot.targets.find(t => t.targetKey === key);
const image = key => entryOf(key).publication.ref.replace("ghcr.io/", "");
const route = page => page.evaluate(() => window.tboxQuickRoute());
const ready = page => page.waitForFunction(() => window.tboxQuickRoute && document.querySelectorAll("#quick-desktops input").length > 0);
const reason = (page, key) => page.evaluate(k => heldText(catalogSnapshot.targets.find(t => t.targetKey === k)), key);

for (const [name, state] of Object.entries(HIDDEN)) {
  test(`${name}: a tunaos.org link shows that there is no download yet`, async ({ page }) => {
    await open(page, `/?image=${encodeURIComponent(image(KDE))}`, { [KDE]: state });
    await ready(page);
    expect(await route(page)).toMatchObject({ kind: "held", desktop: "kde", base: "yellowfin" });
    const text = await reason(page, KDE);
    expect(text).toBeTruthy();
    await expect(page.locator("#quick-meta")).toHaveText(text);
    for (const id of ["#quick-download", "#quick-prebuilt", "#quick-app", "#quick-customize", "#quick-usb"]) {
      await expect(page.locator(id)).toBeHidden();
    }
  });

  test(`${name}: the page opens on another image when the default has it`, async ({ page }) => {
    await open(page, "/", { [DEFAULT]: state });
    await ready(page);
    const chosen = await route(page);
    expect(chosen.kind).not.toBe("held");
    expect(`${chosen.base}:${chosen.desktop}:linux/amd64`).not.toBe(DEFAULT);
  });

  test(`${name}: the full builder explains it and selects no other image`, async ({ page }) => {
    await open(page, "/?customize=1", { [DEFAULT]: state });
    await expect(page.locator("#guided-unavailable")).toContainText(await reason(page, DEFAULT));
    await expect(page.locator("#image")).toHaveValue("");
    // No image is chosen yet: a plan can still be saved and restored.
    await page.locator("#planning-recovery > summary").click();
    await page.locator("#save-plan").click();
    await page.locator("#restore-plan").click();
    await expect(page.locator("#plan-status")).toContainText("Nothing has been built");
  });
}

test("the reasons differ", async ({ page }) => {
  const keys = snapshot.targets.map(t => t.targetKey).slice(0, 2);
  await open(page, "/", Object.fromEntries(Object.values(HIDDEN).map((state, i) => [keys[i], state])));
  await ready(page);
  const texts = await Promise.all(keys.map(key => reason(page, key)));
  expect(new Set(texts).size).toBe(2);
});

test("the full builder selects nothing for a link to an image that failed", async ({ page }) => {
  const key = "yellowfin:gnome-hwe:linux/amd64";
  await open(page, `/?image=${encodeURIComponent(image(key))}`, { [key]: HIDDEN["failed test"] });
  await expect(page.locator("#introspect")).toBeVisible();
  await page.locator("#introspect").click();
  await expect(page.locator("#stage")).toHaveText(await reason(page, key));
  await expect(page.locator("#build")).toBeDisabled();
  await expect(page.locator("#fallbackcard")).toBeHidden();
});

test("an image that passed is offered through the app", async ({ page }) => {
  await open(page, `/?image=${encodeURIComponent(image(KDE))}`, {});
  await ready(page);
  expect((await route(page)).kind).toBe("app");
});

test("an untested image keeps its route and is labelled", async ({ page }) => {
  await open(page, `/?image=${encodeURIComponent(image(KDE))}`, { [KDE]: ["untested", "no-installer-test"] });
  await ready(page);
  expect((await route(page)).kind).toBe("app");
  await expect(page.locator("#quick-untested")).toContainText("Not tested");
  await expect(page.locator("#quick-app-download")).toBeVisible();
});

test("the full builder labels an untested image", async ({ page }) => {
  await open(page, `/?image=${encodeURIComponent(image(KDE))}&customize=1`, { [KDE]: ["untested", "no-installer-test"] });
  await page.locator("#introspect").click();
  await expect(page.locator(".badge.untested")).toContainText("Not tested");
});

// A result counts only for the installer, the platform and the driver that
// were tested. A failure counts for all of them.
test("a pass counts only for what was tested", async ({ page }) => {
  await open(page, "/", {});
  await ready(page);
  const labelled = await page.evaluate(k => {
    const digest = `sha256:${"1".repeat(64)}`;
    const entry = structuredClone(catalogSnapshot.targets.find(t => t.targetKey === k));
    entry.offer.app = { state: "offered", evidence: { test: "image-installer", result: "pass", date: "2026-12-21" } };
    const receipt = structuredClone(entry);
    Object.assign(receipt.resolvedInputs, { liveOverlayDigest: digest, liveOverlayBaseDigest: receipt.resolvedInputs.platformManifestDigest,
      engineRevision: digest, installerRevision: digest });
    receipt.qualification = { status: "qualified", receiptDigest: digest, buildOrigin: "browser", browserBuildReceiptDigest: digest,
      isoDigest: digest, qualifiedAt: "2026-10-19T00:00:00Z", browser: { name: "chromium", version: "140.0", memory_gib: 16, free_disk_gib: 40 } };
    const with_ = (e, change) => { const copy = structuredClone(e); change(copy); return Boolean(untestedText(copy)); };
    const prepared = catalogSnapshot.targets.find(t => TboxWriteMedium.installerForEntry(t));
    const pinned = { ...structuredClone(prepared), offer: { app: entry.offer.app } };
    return {
      nightlyOnly: with_(entry, () => {}),
      receipt: with_(receipt, () => {}),
      nightlyOnPrepared: with_(pinned, () => {}),
      receiptOnPrepared: with_(pinned, e => { e.offer.app.evidence.test = "browser-receipt"; }),
      arm: with_(receipt, e => { e.target.platform = "linux/arm64"; }),
      nvidia: with_(receipt, e => { e.qualification.inheritedFrom = k; }),
      failed: heldText({ ...receipt, offer: { app: { state: "withheld", reason: "test-failed" } } }) !== null,
    };
  }, KDE);
  expect(labelled).toEqual({ nightlyOnly: true, receipt: false, nightlyOnPrepared: false, receiptOnPrepared: true, arm: true, nvidia: true, failed: true });
});

test("the page shows how old the test results are", async ({ page }) => {
  await open(page, "/", {});
  await ready(page);
  const fresh = await page.locator("#quick-catalog-date").textContent();
  await page.unrouteAll();
  await open(page, "/", {}, { generatedAt: "2026-01-05T00:00:00Z" });
  await ready(page);
  const line = page.locator("#quick-catalog-date");
  await expect(line).toContainText("5 January 2026");
  expect((await line.textContent()).length).toBeGreaterThan(fresh.length);
});

test("a qualification run can still build an image that is not offered", async ({ page }) => {
  await page.addInitScript(() => { globalThis.__TBOX_DIAGNOSTIC_UNQUALIFIED__ = { kind: "diagnostic-unqualified", image: "tuna-os/yellowfin:kde" }; });
  await open(page, "/?customize=1", { [KDE]: HIDDEN["defective installer"] });
  expect(await page.evaluate(k => guidedModel.leaves.find(l => l.id === k).selectable, KDE)).toBe(true);
});
