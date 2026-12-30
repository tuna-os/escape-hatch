// Synthetic provenance for UI state-machine tests only. Never used by @full,
// generated catalogs, or qualification evidence. Real catalog admission is
// separately tested without this route.
const catalog = require('../../app/public/catalog-snapshot.json');
// Serves doc as the deployment's catalog. The page first renders from the copy
// embedded in app.js, which a deployment keeps equal to catalog-snapshot.json.
async function serveCatalog(page, doc) {
  await page.route('**/catalog-snapshot.json', route => route.fulfill({ json: doc }));
  await page.route('**/app.js', async route => {
    const response = await route.fetch();
    const body = (await response.text()).replace(/^const DEFAULT_CATALOG_SNAPSHOT = .*$/m,
      () => `const DEFAULT_CATALOG_SNAPSHOT = ${JSON.stringify(doc)};`);
    await route.fulfill({ response, body });
  });
}
// The committed catalog without the test results of the day: every image is
// offered. held-targets.spec.js tests what the results change.
function withoutResults(doc) {
  for (const entry of doc.targets) {
    delete entry.offer;
    if (entry.qualification.reason === 'installer-predates-tpm-fix') entry.qualification.reason = 'no-qualification-receipt';
  }
  return doc;
}
async function releasedCatalogFixture(page) {
  await serveCatalog(page, withoutResults(structuredClone(catalog)));
}
// The committed catalog with made-up test results: `states` maps a targetKey
// to [state, reason]; every other image passed. No image has a receipt.
async function offersCatalogFixture(page, states, { generatedAt = new Date().toISOString().replace(/\.\d+Z$/, 'Z') } = {}) {
  const doc = structuredClone(catalog);
  doc.generatedAt = generatedAt;
  for (const entry of doc.targets) {
    const [state, reason] = states[entry.targetKey] || ['offered', 'test-passed'];
    entry.offer = { app: { state, reason, evidence: null, related: null, installer: null, imageDigest: entry.facts.digest } };
    entry.qualification = { browser: null, qualifiedAt: null, receiptDigest: null, resources: null, status: 'unqualified',
      reason: reason === 'installer-predates-tpm-fix' ? reason : 'no-qualification-receipt' };
  }
  await serveCatalog(page, doc);
  return doc;
}
async function qualifiedCatalogFixture(page) {
  const doc = withoutResults(structuredClone(catalog));
  for (const entry of doc.targets) {
    if (!entry.availability.available) continue;
    const digest = `sha256:${'1'.repeat(64)}`;
    Object.assign(entry.resolvedInputs, {
      liveOverlayDigest: digest,
      liveOverlayBaseDigest: entry.resolvedInputs.platformManifestDigest,
      engineRevision: digest,
      installerRevision: digest,
    });
    Object.assign(entry.qualification, {
      status: 'qualified', reason: null, receiptDigest: digest,
      buildOrigin: 'browser', browserBuildReceiptDigest: digest, isoDigest: digest,
      qualifiedAt: '2026-10-19T00:00:00Z',
      browser: { name: 'chromium', version: '140.0', memory_gib: 16, free_disk_gib: 40 },
    });
  }
  await serveCatalog(page, doc);
  return doc;
}
module.exports = { serveCatalog, offersCatalogFixture, withoutResults, releasedCatalogFixture, qualifiedCatalogFixture };
