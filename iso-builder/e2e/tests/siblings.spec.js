// Ohio is built in its own repository and offered from its pinned installer
// image (app/public/siblings.js). The engine is stubbed: nothing is fetched.
const { test, expect } = require("@playwright/test");
const { withSnapshot } = require("../../app/public/siblings.js");

// sibling-pins.yml moves the pin, so read it instead of repeating it.
const PIN = withSnapshot({ targets: [] }).targets[0].installer.ref.slice(0, -52);

async function open(page, url, { quota = 100e9, app = true } = {}) {
  await page.route("**/wasm_exec.js", (route) => route.fulfill({ contentType: "text/javascript", body: "" }));
  await page.route("**/tbox.wasm", (route) => route.abort());
  await page.route("https://**/*", (route) => route.abort());
  const assets = Object.fromEntries(["macos", "windows-x64", "linux-x86_64"].map((key) => [key, { url: `https://example.test/${key}` }]));
  await page.route("**/downloads.json", (route) => route.fulfill({ json: { schemaVersion: 1, prebuilt: {}, mediaWriter: app ? { version: "1.0.0", assets } : null } }));
  await page.addInitScript((quota) => {
    navigator.storage.estimate = async () => ({ quota, usage: 0 });
    Object.defineProperty(navigator, "userAgentData", { value: { platform: "Linux" }, configurable: true });
  }, quota);
  await page.goto(url);
}

for (const image of ["tuna-os/ohio:stable", "tuna-os/ohio:tuna"]) {
  test(`a link to ${image} offers the Ohio installer image`, async ({ page }) => {
    await open(page, `/?image=${image}`);
    await expect(page.locator("#quick-download")).toHaveText("Download the installer image");
    await expect(page.locator("#quick-pin")).toContainText(PIN);
    await expect(page.locator("#quick-base")).toHaveValue("ohio");
  });
}

test("the full builder shows the Ohio installer card, without the held-default banner", async ({ page }) => {
  await open(page, "/?image=tuna-os/ohio:stable&customize=1");
  await expect(page.locator("#guided-picker")).toContainText("Advanced image mode is active");
  await expect(page.locator("#guided-unavailable")).toHaveCount(0);
  await page.locator("#introspect").click();
  await expect(page.locator("#medium-pin")).toContainText(PIN);
});

test("Tuna Desktop offers only its bases with an installer image", async ({ page }) => {
  await open(page, "/");
  await page.locator('input[name="quick-desktop"][value="tuna"]').check({ force: true });
  const bases = () => page.locator("#quick-base option").evaluateAll((os) => os.map((o) => o.value).sort());
  expect(await bases()).toEqual(["bonito", "ohio"]);
  for (const base of ["bonito", "ohio"]) {
    await page.locator("#quick-base").selectOption(base);
    await expect(page.locator("#quick-pin")).toBeVisible();
    await expect(page.locator("#quick-flatpaks")).toBeHidden();
  }
});

test("the full builder's base menu lists Tuna Desktop only where it is offered", async ({ page }) => {
  await open(page, "/?image=tuna-os/yellowfin:gnome&customize=1");
  await page.locator("#introspect").waitFor();
  const offered = await page.evaluate(() => VARIANTS.filter((v) => v.des.includes("tuna")).map((v) => v.id).sort());
  expect(offered).toEqual(["bonito", "ohio"]);
});

test("the app route for Ohio asks for the installer image's space, not a build's", async ({ page }) => {
  await open(page, "/?image=tuna-os/ohio:stable", { quota: 10e9 });
  await expect(page.locator("#quick-space")).toContainText(" 27 GB ");
});

// An installer-only image (Ohio, and bonito's Tuna Desktop) has no build: a
// request without a cell is refused by the app, and no engine can make it.
for (const image of ["tuna-os/ohio:stable", "tuna-os/bonito:tuna"]) {
  test(`${image} offers no build request`, async ({ page }) => {
    await open(page, `/?image=${image}`, { quota: 10e9 });
    await expect(page.locator("#quick-app-download")).toBeVisible();
    await expect(page.locator("#quick-app-request")).toBeHidden();
    await expect(page.locator("#quick-pin")).not.toContainText("The tab verifies");
  });

  test(`${image} offers no local build in the full builder`, async ({ page }) => {
    await open(page, `/?image=${image}&customize=1`, { quota: 10e9 });
    await page.locator("#introspect").click();
    await expect(page.locator("#medium-pin")).toContainText("ghcr.io/tuna-os/");
    await expect(page.locator("#stage")).toContainText("installer image");
    await expect(page.locator("#medium-flatpaks")).toBeHidden();
    await expect(page.locator("#fallbackcard")).toBeHidden();
  });
}

test("without an app, Ohio offers no build on your computer", async ({ page }) => {
  await open(page, "/?image=tuna-os/ohio:stable", { quota: 10e9, app: false });
  await expect(page.locator("#quick-pin")).toBeVisible();
  await expect.poll(() => page.evaluate(() => tboxQuickRoute().kind)).toBe("local");
  await expect(page.locator("#quick-download")).toBeHidden();
  await expect(page.locator("#quick-space")).toBeHidden();
});

test("a failed Ohio download offers no build on your computer", async ({ page }) => {
  await page.addInitScript(() => {
    window.showSaveFilePicker = async () => ({ createWritable: async () => ({ abort: async () => {} }) });
    window.tboxWriteMedium = async () => { throw new Error("stub failure"); };
  });
  await open(page, "/?image=tuna-os/ohio:stable", { app: false });
  await page.locator("#quick-download").click();
  await expect(page.locator("#quick-retry")).toBeVisible();
  await expect(page.locator("#quick-alt-local")).toBeHidden();
});

// A pinned image of a desktop that the builder does build: the app downloads
// it, but a build on your computer needs a build's space.
test("a pinned image on the local route asks for a build's space", async ({ page }) => {
  const snapshot = require("../../app/public/catalog-snapshot.json");
  const installer = snapshot.targets.find((t) => t.installer).installer;
  const targets = snapshot.targets.map((t) => (t.targetKey === "bonito:kde:linux/amd64" ? { ...t, installer } : t));
  await page.route("**/catalog-snapshot.json", (route) => route.fulfill({ json: { ...snapshot, targets } }));
  await open(page, "/?image=tuna-os/bonito:kde", { quota: 5e9, app: false });
  await expect(page.locator("#quick-download")).toHaveText("Build on your computer");
  await expect(page.locator("#quick-space")).toHaveText(/^Building it needs about \d+ GB/);
  const gb = Number((await page.locator("#quick-space").textContent()).match(/(\d+) GB/)[1]);
  const size = targets.find((t) => t.targetKey === "bonito:kde:linux/amd64").facts.compressedSize;
  // The helper's storage check (helper/internal/engine/space.go Requirement).
  const knee = 2147483648;
  expect(gb).toBe(Math.ceil((2 * (8 * Math.min(size, knee) + 4 * Math.max(size - knee, 0)) + 1342177280) / 1e9));
});

const request = (page) => page.evaluate(() => tboxGetBuildRequest());
// The base menu and the image field sit in nested closed sections.
const openSections = (page) => page.evaluate(() => document.querySelectorAll("details").forEach((d) => { d.open = true; }));

test("picking Ohio in the base menu names its published image", async ({ page }) => {
  await open(page, "/?image=tuna-os/yellowfin:gnome&customize=1");
  await openSections(page);
  await page.locator("#variant").selectOption("ohio");
  await expect(page.locator("#image")).toHaveValue("ghcr.io/tuna-os/ohio:stable");
  await expect(page.locator('#editions [data-de="tuna"]')).toHaveAttribute("aria-pressed", "true");
  expect((await request(page)).image).toBe("ghcr.io/tuna-os/ohio:stable");
});

test("a link to a target published under another tag names that tag", async ({ page }) => {
  await open(page, "/?image=tuna-os/flounder-sid:gnome&customize=1");
  await expect(page.locator("#image")).toHaveValue("ghcr.io/tuna-os/flounder:gnome-sid");
  expect(await request(page)).toMatchObject({ image: "ghcr.io/tuna-os/flounder:gnome-sid", target: { variant: "flounder-sid", flavor: "gnome" } });
});

test("a link or a typed name for ohio:tuna requests the published image", async ({ page }) => {
  await open(page, "/?image=tuna-os/ohio:tuna&customize=1");
  await expect(page.locator("#image")).toHaveValue("ghcr.io/tuna-os/ohio:stable");
  // The installer card hides the field; a typed name arrives as an input event.
  await page.locator("#image").evaluate((e) => { e.value = "ohio:tuna"; e.dispatchEvent(new Event("input")); });
  expect((await request(page)).image).toBe("ghcr.io/tuna-os/ohio:stable");
});
