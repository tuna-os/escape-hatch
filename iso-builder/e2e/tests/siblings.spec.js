// Ohio is built in its own repository and offered from its pinned installer
// image (app/public/siblings.js). The engine is stubbed: nothing is fetched.
const { test, expect } = require("@playwright/test");

async function open(page, url, { quota = 100e9 } = {}) {
  await page.route("**/wasm_exec.js", (route) => route.fulfill({ contentType: "text/javascript", body: "" }));
  await page.route("**/tbox.wasm", (route) => route.abort());
  await page.route("https://**/*", (route) => route.abort());
  const assets = Object.fromEntries(["macos", "windows-x64", "linux-x86_64"].map((key) => [key, { url: `https://example.test/${key}` }]));
  await page.route("**/downloads.json", (route) => route.fulfill({ json: { schemaVersion: 1, prebuilt: {}, mediaWriter: { version: "1.0.0", assets } } }));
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
    await expect(page.locator("#quick-pin")).toContainText("ghcr.io/tuna-os/ohio-installer@sha256:a886d4719f2a");
    await expect(page.locator("#quick-base")).toHaveValue("ohio");
  });
}

test("the full builder shows the Ohio installer card, without the held-default banner", async ({ page }) => {
  await open(page, "/?image=tuna-os/ohio:stable&customize=1");
  await expect(page.locator("#guided-picker")).toContainText("Advanced image mode is active");
  await expect(page.locator("#guided-unavailable")).toHaveCount(0);
  await page.locator("#introspect").click();
  await expect(page.locator("#medium-pin")).toContainText("ghcr.io/tuna-os/ohio-installer@sha256:a886d4719f2a");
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
  await expect(page.locator("#quick-space")).toContainText(" 23 GB ");
});
