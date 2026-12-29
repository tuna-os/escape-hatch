'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const pub = path.join(__dirname, '../app/public');
const read = (name) => JSON.parse(fs.readFileSync(path.join(pub, name), 'utf8'));
const config = read('builder-config.json');
const catalog = read('guided-catalog.json');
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

test('the stock deployment offers Ohio as a selectable guided image', () => {
  const siblings = load();
  const stock = siblings.withDeployment(config, catalog, flavors);
  const valid = globalThis.TboxBuilderConfig.validate(stock.config);
  const model = globalThis.TboxGuidedCatalog.createModel(stock.catalog, siblings.withSnapshot(snapshot), valid, {
    flavorMetadata: stock.flavorMetadata, isOffered: (e) => Boolean(e.availability?.available),
  });
  const leaf = model.leaves.find((l) => l.id === KEY);
  assert.equal(leaf.selectable, true);
  assert.deepEqual([leaf.facets.base, leaf.facets.desktop], [['ohio'], ['tuna']]);
});

test('a listed target wins, and other deployments are untouched', () => {
  const { withSnapshot, withDeployment } = load();
  const listed = { targetKey: KEY, availability: { available: false } };
  assert.deepEqual(withSnapshot({ ...snapshot, targets: [listed] }).targets, [listed]);
  const other = { ...config, brand: { ...config.brand, name: 'Bluefin' } };
  assert.equal(withDeployment(other, catalog, flavors).catalog, catalog);
});

test('an Ohio image reference resolves to its entry', () => {
  const { withSnapshot, entryForImage } = load();
  const doc = withSnapshot(snapshot);
  assert.equal(entryForImage(doc, { variant: 'ohio', flavor: 'stable' }, 'linux/amd64').targetKey, KEY);
  assert.equal(entryForImage(doc, { variant: 'ohio', flavor: 'latest' }, 'linux/amd64'), null);
  assert.equal(entryForImage(doc, { variant: 'ohio', flavor: 'stable' }, 'linux/arm64'), null);
});
