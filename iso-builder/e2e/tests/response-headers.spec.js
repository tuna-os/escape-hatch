// The page under the response headers of app/public/_headers, which serve.py
// applies as Workers static assets do. The rest of the suite runs under the
// same policy; this spec proves that the policy is on, and that it allows each
// kind of load the page needs.
const { test, expect } = require("@playwright/test");

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    globalThis.cspViolations = [];
    document.addEventListener("securitypolicyviolation",
      (e) => globalThis.cspViolations.push(`${e.effectiveDirective} ${e.blockedURI}`));
  });
});

for (const [view, url, quick] of [["quick view", "/", true], ["full builder", "/?customize=1", false]]) {
  test(`the ${view} loads its scripts, styles and engine with no policy violation`, async ({ page }) => {
    const response = await page.goto(url);
    const headers = response.headers();
    expect(headers["content-security-policy"]).toContain("script-src 'self' 'wasm-unsafe-eval'");
    expect(headers["x-content-type-options"]).toBe("nosniff");
    expect(await page.evaluate(() => document.documentElement.classList.contains("quick"))).toBe(quick);
    // The real engine, instantiated by the page itself.
    await page.evaluate(() => loadWasm());
    expect(await page.evaluate(() => typeof tboxIntrospect)).toBe("function");
    expect(await page.evaluate(() => cspViolations)).toEqual([]);
  });
}

test("the policy allows workers, any registry or relay and remote icons, and blocks injected script", async ({ page }) => {
  const cors = { "Access-Control-Allow-Origin": "*" };
  await page.route("https://registry.example/**", (r) => r.fulfill({ body: "ok", headers: cors }));
  await page.route("https://relay.tunaos.org/v2/", (r) => r.fulfill({ body: "ok", headers: cors }));
  await page.route("https://dl.flathub.org/icon.svg", (r) => r.fulfill({ contentType: "image/svg+xml", body: SVG }));
  await page.goto("/?customize=1");
  const loads = await page.evaluate(async () => {
    const text = async (url) => (await fetch(url)).text();
    const image = new Image();
    image.src = "https://dl.flathub.org/icon.svg";
    await image.decode();
    const workerFailed = await new Promise((resolve) => {
      const worker = new Worker("layerworker.js");
      worker.onerror = () => resolve(true);
      setTimeout(() => { worker.terminate(); resolve(false); }, 1000);
    });
    return { registry: await text("https://registry.example/v2/"), relay: await text("https://relay.tunaos.org/v2/"), workerFailed };
  });
  expect(loads).toEqual({ registry: "ok", relay: "ok", workerFailed: false });
  expect(await page.evaluate(() => cspViolations)).toEqual([]);

  await page.evaluate(() => {
    const script = document.createElement("script");
    script.textContent = "globalThis.injected = true;";
    document.head.append(script);
  });
  await expect.poll(() => page.evaluate(() => cspViolations)).toEqual(["script-src-elem inline"]);
  expect(await page.evaluate(() => globalThis.injected)).toBeUndefined();
});

test("the public metadata stays readable from other origins", async ({ request }) => {
  const response = await request.get("/catalog-snapshot.json");
  expect(response.headers()["access-control-allow-origin"]).toBe("*");
  expect(response.headers()["x-content-type-options"]).toBe("nosniff");
});
