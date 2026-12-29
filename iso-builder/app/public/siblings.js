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

  // Only the TunaOS deployment offers these, not another brand's. A v1 builder
  // config has no facets to add a base or a desktop to.
  const takesSiblings = (config, catalog) => config?.schema_version === 2 &&
    config.brand?.name === 'TunaOS' && catalog?.catalogId === 'stock';

  function withSnapshot(snapshot) {
    const listed = new Set(snapshot.targets.map((t) => t.targetKey));
    const extra = SIBLINGS.filter((s) => !listed.has(s.entry.targetKey)).map((s) => structuredClone(s.entry));
    return extra.length ? { ...snapshot, targets: [...snapshot.targets, ...extra] } : snapshot;
  }

  const facet = (config, id) => config.selection.facets.find((f) => f.id === id).values;

  // The builder config, guided catalog and flavor map with each sibling's
  // base, desktop and leaf added.
  //
  // A sibling's desktop that the builder config does not configure also covers
  // tunaOS's own images of that desktop. The ISO builder cannot make them, so,
  // as in the helper (helper/PROTOCOL.md), only siblings and images with a
  // valid installer pin are offered (`offered`). Those are installer-only
  // (`installerOnly`): no app set is known for them, and the page offers no
  // build request and no local build, which the app or the engine cannot use.
  function withDeployment(config, catalog, flavorMetadata) {
    const pinnedOnly = new Set();
    const desktopOf = (target) => flavorMetadata?.[target.flavor]?.desktop ?? target.flavor;
    const installerOnly = (entry) => Boolean(entry) && (Boolean(entry.sibling) || pinnedOnly.has(desktopOf(entry.target)));
    // The snapshot and guided catalog without the images that are not offered.
    // Call it after write-medium.js has loaded.
    const offered = (snapshot, guided) => {
      if (!pinnedOnly.size) return { snapshot, catalog: guided };
      const dropped = new Set(snapshot.targets.filter((t) => !t.sibling &&
        pinnedOnly.has(desktopOf(t.target)) &&
        !root.TboxWriteMedium.installerForEntry(t)).map((t) => t.targetKey));
      return {
        snapshot: { ...snapshot, targets: snapshot.targets.filter((t) => !dropped.has(t.targetKey)) },
        catalog: guided && { ...guided, leaves: guided.leaves.filter((l) => !dropped.has(l.id)) },
      };
    };
    if (!takesSiblings(config, catalog)) return { config, catalog, flavorMetadata, offered, installerOnly };
    const next = structuredClone(config);
    const leaves = [...catalog.leaves];
    const flavors = { ...flavorMetadata };
    const add = (list, item) => { if (!list.some((v) => v.id === item.id)) list.push({ ...item }); };
    for (const { base, desktop, entry } of SIBLINGS) {
      if (!config.desktops.some((d) => d.id === desktop.id)) pinnedOnly.add(desktop.id);
      add(facet(next, 'base'), base);
      add(facet(next, 'desktop'), desktop);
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
    return { config: next, catalog: { ...catalog, leaves }, flavorMetadata: flavors, offered, installerOnly };
  }

  const api = { withSnapshot, withDeployment };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.TboxSiblings = api;

  if (root.TBOX_BUILDER_CONFIG) {
    const deployed = withDeployment(root.TBOX_BUILDER_CONFIG, root.TBOX_GUIDED_CATALOG, root.TBOX_FLAVOR_METADATA);
    root.TBOX_BUILDER_CONFIG = deployed.config;
    root.TBOX_GUIDED_CATALOG = deployed.catalog;
    root.TBOX_FLAVOR_METADATA = deployed.flavorMetadata;
    api.offered = deployed.offered;
    api.installerOnly = deployed.installerOnly;
  }
})(globalThis);
