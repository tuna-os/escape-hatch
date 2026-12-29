// Ohio is built in its own repository and offered from its pinned installer
// image (app/public/siblings.js). The engine is stubbed: nothing is fetched.
const { test, expect } = require("@playwright/test");

async function open(page, url) {
  await page.route("**/wasm_exec.js", (route) => route.fulfill({ contentType: "text/javascript", body: "" }));
  await page.route("**/tbox.wasm", (route) => route.abort());
  await page.route("https://**/*", (route) => route.abort());
  await page.addInitScript(() => {
    navigator.storage.estimate = async () => ({ quota: 100e9, usage: 0 });
    Object.defineProperty(navigator, "userAgentData", { value: { platform: "Linux" }, configurable: true });
  });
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
