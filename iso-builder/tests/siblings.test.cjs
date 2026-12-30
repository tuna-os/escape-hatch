'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const pub = path.join(__dirname, '../app/public');
const read = (name) => JSON.parse(fs.readFileSync(path.join(pub, name), 'utf8'));
const config = read('builder-config.json');
// The page gets every leaf (guided-catalog-data.js), also the withheld ones.
const { withheldLeaves = [], ...served } = read('guided-catalog.json');
const catalog = { ...served, leaves: [...served.leaves, ...withheldLeaves] };
const snapshot = read('catalog-snapshot.json');
require(path.join(pub, 'guided-catalog-data.js'));
const flavors = globalThis.TBOX_FLAVOR_METADATA;
const KEY = 'ohio:tuna:linux/amd64';

function load() {
  require(path.join(pub, 'builder-config.js'));
  require(path.join(pub, 'guided-catalog.js'));
  return require(path.join(pub, 'siblings.js'));
}

test('the browser pin equals the helper pin', () => {
  const { withSnapshot } = load();
  const entry = withSnapshot(snapshot).targets.find((t) => t.targetKey === KEY);
  const go = fs.readFileSync(path.join(__dirname, '../../helper/internal/catalog/siblings.go'), 'utf8');
  const value = (name) => new RegExp(`\\b${name}:\\s+"?([^",\\n]+)"?,`).exec(go)[1];
  assert.deepEqual(entry.installer, {
    ref: value('Ref'), manifestDigest: value('ManifestDigest'), sha256: value('SHA256'),
    sizeBytes: Number(value('SizeBytes')), receiptDigest: value('ReceiptDigest'), cosignIdentity: value('CosignIdentity'),
  });
  assert.equal(entry.publication.ref, value('Image'));
  assert.equal(entry.facts.compressedSize, Number(value('CompressedSize')));
});

function stockModel(snap = snapshot) {
  const siblings = load();
  require(path.join(pub, 'write-medium.js'));
  const stock = siblings.withDeployment(config, catalog, flavors);
  const doc = siblings.withSnapshot(snap);
  const offered = stock.offered(doc, stock.catalog);
  const valid = globalThis.TboxBuilderConfig.validate(stock.config);
  const model = globalThis.TboxGuidedCatalog.createModel(offered.catalog, doc, valid, {
    flavorMetadata: stock.flavorMetadata, isOffered: (e) => Boolean(e.availability?.available),
  });
  return { stock, model, variants: globalThis.TboxBuilderConfig.variants(valid, offered.snapshot) };
}

// What the page offered before this module: the baseline to compare with.
function plain() {
  load();
  const valid = globalThis.TboxBuilderConfig.validate(config);
  const model = globalThis.TboxGuidedCatalog.createModel(catalog, snapshot, valid, {
    flavorMetadata: flavors, isOffered: (e) => Boolean(e.availability?.available),
  });
  return { model, variants: globalThis.TboxBuilderConfig.variants(valid, snapshot) };
}

const cells = (variants) => variants.flatMap((v) => v.des.map((d) => `${v.id}:${d}`)).sort();
const added = (after, before) => after.filter((v) => !before.includes(v)).sort();

test('the stock deployment adds only Tuna Desktop images with an installer pin', () => {
  const before = plain();
  const after = stockModel();
  const ids = (m) => m.model.leaves.map((l) => l.id);
  assert.deepEqual(added(ids(after), ids(before)), ['bonito:tuna:linux/amd64', KEY]);
  assert.deepEqual(added(ids(before), ids(after)), []);
  assert.deepEqual(added(cells(after.variants), cells(before.variants)), ['bonito:tuna', 'ohio:tuna']);
  assert.deepEqual(added(cells(before.variants), cells(after.variants)), []);
  for (const leaf of after.model.leaves.filter((l) => l.facets.desktop[0] === 'tuna')) {
    assert.ok(globalThis.TboxWriteMedium.installerForEntry(leaf.entry), leaf.id);
  }
  const leaf = after.model.leaves.find((l) => l.id === KEY);
  assert.equal(leaf.selectable, true);
  assert.deepEqual([leaf.facets.base, leaf.facets.desktop], [['ohio'], ['tuna']]);
});

test('a Tuna Desktop image with a malformed pin is not offered', () => {
  const targets = snapshot.targets.map((t) => (t.targetKey === 'bonito:tuna:linux/amd64'
    ? { ...t, installer: { ...t.installer, sha256: 'bad' } } : t));
  const { model, variants } = stockModel({ ...snapshot, targets });
  assert.equal(model.leaves.some((l) => l.id === 'bonito:tuna:linux/amd64'), false);
  assert.equal(cells(variants).includes('bonito:tuna'), false);
});

test('only an image with no configured build is installer-only', () => {
  const { withDeployment } = load();
  const stock = withDeployment(config, catalog, flavors);
  const only = (flavor, sibling) => stock.installerOnly({ sibling, target: { flavor } });
  assert.deepEqual([only('tuna'), only('gnome'), only('gnome', true)], [true, false, true]);
});

test('a desktop that the builder config configures is left alone', () => {
  const { withSnapshot, withDeployment } = load();
  const next = structuredClone(config);
  next.selection.facets.find((f) => f.id === 'desktop').values.push({ id: 'tuna', label: 'Tuna' });
  next.desktops.push({ id: 'tuna', default_flatpaks: ['org.mozilla.firefox'] });
  const stock = withDeployment(next, catalog, flavors);
  const doc = withSnapshot(snapshot);
  const offered = stock.offered(doc, stock.catalog);
  assert.equal(offered.snapshot, doc);
  assert.equal(offered.catalog, stock.catalog);
  assert.equal(stock.installerOnly({ target: { flavor: 'tuna' } }), false);
});

test('a listed target wins, and other deployments are untouched', () => {
  const { withSnapshot, withDeployment } = load();
  const listed = { targetKey: KEY, availability: { available: false } };
  assert.deepEqual(withSnapshot({ ...snapshot, targets: [listed] }).targets, [listed]);
  const other = { ...config, brand: { ...config.brand, name: 'Bluefin' } };
  const untouched = withDeployment(other, catalog, flavors);
  assert.equal(untouched.catalog, catalog);
  assert.equal(untouched.offered(snapshot, catalog).snapshot, snapshot);
});

test('a v1 builder config, which has no facets, is left alone', () => {
  const { withDeployment } = load();
  const v1 = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/guided/legacy-config-v1.json'), 'utf8'));
  const result = withDeployment(v1, catalog, flavors);
  assert.equal(result.config, v1);
  assert.equal(result.catalog, catalog);
});
