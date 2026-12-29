/* TunaOS images built in their own repositories, offered from their pinned
 * installer images. tunaOS generates catalog-snapshot.json and
 * builder-config.json from its build matrix, so they cannot carry these.
 * Mirrors helper/internal/catalog/siblings.go (tests/siblings.test.cjs keeps
 * the pins equal). Once the snapshot lists a target, its entry wins. */
(function (root) {
  'use strict';

  const DIGEST = 'sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed';
  const SIBLINGS = [{
    base: { id: 'ohio', label: 'GNOME OS (alpha)', description: 'Code name: Ohio' },
    desktop: { id: 'tuna', label: 'Tuna Desktop', description: 'The TunaOS desktop, laid out like GNOME.' },
    entry: {
      targetKey: 'ohio:tuna:linux/amd64',
      sibling: true,
      target: { variant: 'ohio', flavor: 'tuna', platform: 'linux/amd64', cpuBaseline: 'x86-64', hardwareScope: 'generic' },
      availability: { available: true },
      publication: { ref: 'ghcr.io/tuna-os/ohio:stable', repository: 'ghcr.io/tuna-os/ohio', tag: 'stable' },
      facts: { compressedSize: 5658914817, desktop: 'tuna' },
      qualification: { status: 'unqualified', reason: 'untested-snapshot' },
      resolvedInputs: {},
      installer: {
        ref: `ghcr.io/tuna-os/ohio-installer@${DIGEST}`,
        manifestDigest: DIGEST,
        sha256: 'sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921',
        sizeBytes: 22579003904,
        receiptDigest: 'sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6',
        cosignIdentity: 'https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f',
      },
    },
  }];

  // Only the TunaOS deployment offers these, not another brand's.
  const isTunaOs = (config, catalog) => config?.brand?.name === 'TunaOS' && catalog?.catalogId === 'stock';

  function withSnapshot(snapshot) {
    const listed = new Set(snapshot.targets.map((t) => t.targetKey));
    const extra = SIBLINGS.filter((s) => !listed.has(s.entry.targetKey)).map((s) => structuredClone(s.entry));
    return extra.length ? { ...snapshot, targets: [...snapshot.targets, ...extra] } : snapshot;
  }

  // The builder config, guided catalog and flavor map with each sibling's
  // base, desktop and leaf added.
  function withDeployment(config, catalog, flavorMetadata) {
    if (!isTunaOs(config, catalog)) return { config, catalog, flavorMetadata };
    const next = structuredClone(config);
    const leaves = [...catalog.leaves];
    const flavors = { ...flavorMetadata };
    const add = (list, item) => { if (!list.some((v) => v.id === item.id)) list.push({ ...item }); };
    for (const { base, desktop, entry } of SIBLINGS) {
      add(next.selection.facets.find((f) => f.id === 'base').values, base);
      add(next.selection.facets.find((f) => f.id === 'desktop').values, desktop);
      add(next.desktops, { id: desktop.id, default_flatpaks: [] });
      flavors[entry.target.flavor] ??= { desktop: desktop.id, edition: 'standard' };
      if (!leaves.some((l) => l.id === entry.targetKey)) {
        leaves.push({
          id: entry.targetKey,
          source: { kind: 'target', targetKey: entry.targetKey },
          facets: { base: [base.id], desktop: [desktop.id], hardware: ['generic'], platform: [entry.target.platform], edition: ['standard'] },
          notices: [],
        });
      }
    }
    return { config: next, catalog: { ...catalog, leaves }, flavorMetadata: flavors };
  }

  // A sibling's published image (ohio:stable) is not named after its target
  // (ohio:tuna), so look it up by publication ref.
  function entryForImage(snapshot, { variant, flavor }, platform) {
    return snapshot.targets.find((t) => t.sibling && t.target.platform === platform &&
      t.publication.ref === `ghcr.io/tuna-os/${variant}:${flavor}`) || null;
  }

  const api = { withSnapshot, withDeployment, entryForImage };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.TboxSiblings = api;

  if (root.TBOX_BUILDER_CONFIG) {
    const deployed = withDeployment(root.TBOX_BUILDER_CONFIG, root.TBOX_GUIDED_CATALOG, root.TBOX_FLAVOR_METADATA);
    root.TBOX_BUILDER_CONFIG = deployed.config;
    root.TBOX_GUIDED_CATALOG = deployed.catalog;
    root.TBOX_FLAVOR_METADATA = deployed.flavorMetadata;
  }
})(globalThis);
