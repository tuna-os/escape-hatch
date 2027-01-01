package catalog

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func embeddedOrFail(t *testing.T) *Catalog {
	t.Helper()
	c, err := EmbeddedCatalog()
	if err != nil {
		t.Fatal(err)
	}
	return c
}

// wantDefault is the configured default while the catalog offers it, else what
// the model chose (offer_test.go covers that choice).
func wantDefault(c *Catalog) string {
	id := c.Config.DefaultSelection.LeafID
	if tg, ok := c.Lookup(id); ok && tg.Tested != "untested" {
		return id
	}
	return c.Model().DefaultTarget
}

// qualifiedEntry is an entry with a complete browser qualification. Which one
// depends on the test results of the day.
func qualifiedEntry(t *testing.T, c *Catalog) *Entry {
	t.Helper()
	for i := range c.Snapshot.Targets {
		if e := &c.Snapshot.Targets[i]; Qualification(e).Status == "qualified" {
			return e
		}
	}
	t.Fatal("the catalog has no browser-qualified target")
	return nil
}

func TestModel(t *testing.T) {
	c := embeddedOrFail(t)
	ev := c.Model()
	if ev.Event != "catalog" || ev.SnapshotDigest != c.Snapshot.SnapshotDigest || len(ev.Targets) == 0 {
		t.Fatalf("event header %+v", ev)
	}
	// Facet order is builder-config's, and only desktops/bases with
	// selectable targets appear.
	order := map[string]int{}
	for _, f := range c.Config.Selection.Facets {
		for i, v := range f.Values {
			order[f.ID+"/"+v.ID] = i
		}
	}
	// Desktops offered only through an installer pin follow the configured
	// ones.
	for _, d := range pinnedDesktops {
		if _, ok := order["desktop/"+d.ID]; !ok {
			order["desktop/"+d.ID] = len(order)
		}
	}
	// So do the bases of the siblings, which the snapshot does not list.
	sibling := map[string]bool{}
	for _, s := range siblings {
		sibling[s.target.ID] = true
		if _, ok := order["base/"+s.base.ID]; !ok {
			order["base/"+s.base.ID] = len(order)
		}
	}
	for i := 1; i < len(ev.Desktops); i++ {
		if order["desktop/"+ev.Desktops[i-1].ID] >= order["desktop/"+ev.Desktops[i].ID] {
			t.Fatalf("desktops out of facet order: %+v", ev.Desktops)
		}
	}
	for i := 1; i < len(ev.Bases); i++ {
		if order["base/"+ev.Bases[i-1].ID] >= order["base/"+ev.Bases[i].ID] {
			t.Fatalf("bases out of facet order: %+v", ev.Bases)
		}
	}
	seenDefault := false
	for _, tg := range ev.Targets {
		if sibling[tg.ID] {
			continue // siblings_test.go
		}
		e, ok := c.Entry(tg.ID)
		if !ok || !e.Availability.Available {
			t.Fatalf("unavailable target listed: %s", tg.ID)
		}
		if tg.Desktop == "none" || tg.Desktop == "" || !SupportedPlatforms[tg.Platform] || tg.Image != e.Publication.Ref || tg.CompressedSize <= 0 {
			t.Fatalf("bad target %+v", tg)
		}
		seenDefault = seenDefault || tg.ID == ev.DefaultTarget
	}
	if !seenDefault || ev.DefaultTarget != wantDefault(c) {
		t.Fatalf("default target %q, want %q", ev.DefaultTarget, wantDefault(c))
	}
	if t0 := ev.Targets[0]; t0.Desktop != ev.Desktops[0].ID || t0.Base != ev.Bases[0].ID {
		t.Fatalf("first target %+v does not follow facet order", t0)
	}
	if tg, ok := c.Lookup(qualifiedEntry(t, c).TargetKey); ok && !tg.BrowserQualified {
		t.Fatalf("qualified target: %+v", tg)
	}
	if _, ok := c.Lookup("yellowfin:base:linux/amd64"); ok {
		t.Fatal("desktop-less base image offered")
	}
	b, _ := json.Marshal(ev.Targets[0])
	for _, k := range []string{"id", "base", "desktop", "platform", "edition", "hardware", "image", "compressedSize", "browserQualified"} {
		if !strings.Contains(string(b), `"`+k+`":`) {
			t.Fatalf("target JSON lacks %s: %s", k, b)
		}
	}
}

// A "qualified" status without complete provenance is not qualified (app.js
// catalogQualification).
func TestQualificationNeedsProvenance(t *testing.T) {
	c := embeddedOrFail(t)
	e := qualifiedEntry(t, c)
	if q := Qualification(e); q.Status != "qualified" || q.ReceiptDigest == "" {
		t.Fatalf("baseline: %+v", q)
	}
	mutate := func(f func(q map[string]any)) QualificationResult {
		cp := *e
		raw, _ := json.Marshal(e.Qualification)
		var q map[string]any
		_ = json.Unmarshal(raw, &q)
		f(q)
		cp.Qualification = q
		return Qualification(&cp)
	}
	for name, f := range map[string]func(map[string]any){
		"bad receipt digest": func(q map[string]any) { q["receiptDigest"] = "sha256:nope" },
		"impossible date":    func(q map[string]any) { q["qualifiedAt"] = "2026-02-30T00:00:00Z" },
		"native origin":      func(q map[string]any) { q["buildOrigin"] = "native" },
		"run id not integer": func(q map[string]any) { p, _ := q["producer"].(map[string]any); p["runId"] = 1.5 },
	} {
		if q := mutate(f); q.Status != "unqualified" {
			t.Errorf("%s: still %s", name, q.Status)
		}
	}
}

func TestFetchAndFallback(t *testing.T) {
	var docs [3][]byte
	for i, name := range Files {
		docs[i], _ = embedded.ReadFile("embedded/" + name)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		for i, name := range Files {
			if r.URL.Path == "/"+name {
				_, _ = w.Write(docs[i])
				return
			}
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()
	warned := ""
	warn := func(f string, a ...any) { warned = f }
	c, err := Load(context.Background(), srv.URL+"/", warn)
	if err != nil || c.Embedded || warned != "" {
		t.Fatalf("online load: %v embedded=%v warn=%q", err, c.Embedded, warned)
	}
	c, err = Load(context.Background(), srv.URL+"/missing", warn)
	if err != nil || !c.Embedded || warned == "" {
		t.Fatalf("fallback: %v embedded=%v warn=%q", err, c != nil && c.Embedded, warned)
	}
}

func TestParseRejectsUnboundGuidedCatalog(t *testing.T) {
	var docs [3][]byte
	for i, name := range Files {
		docs[i], _ = embedded.ReadFile("embedded/" + name)
	}
	g := strings.Replace(string(docs[2]), `"snapshotDigest": "sha256:`, `"snapshotDigest": "sha256:0`, 1)
	g = strings.Replace(g, `"snapshotDigest":"sha256:`, `"snapshotDigest":"sha256:0`, 1)
	if _, err := Parse(docs[0], docs[1], []byte(g)); err == nil {
		t.Fatal("guided catalog bound to another snapshot accepted")
	}
}

func TestValidFlatpakID(t *testing.T) {
	for id, want := range map[string]bool{
		"org.mozilla.firefox": true, "io.github.kolunmi.Bazaar": true, "com.mattjakeman.ExtensionManager": true,
		"firefox": false, "org.mozilla": false, "org.mozilla.fire fox": false, "../../etc": false,
	} {
		if ValidFlatpakID(id) != want {
			t.Errorf("ValidFlatpakID(%q) != %v", id, want)
		}
	}
}

// A pinned installer image is offered on its target, and a malformed pin
// reads as no pin (iso-builder write-medium.js installerForEntry). The pin
// values are Ohio's published installer image (image-installer run
// 49049779386); the snapshot documents are a minimal fixture, not the live
// catalog.
const ohioPinJSON = `{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f"}`

func ohioFixture(t *testing.T) *Catalog {
	t.Helper()
	digest := "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	snapshot := `{"schemaVersion":1,"kind":"catalog-snapshot","snapshotDigest":"` + digest + `","targets":[{` +
		`"targetKey":"ohio:tuna:linux/amd64","availability":{"available":true},` +
		`"facts":{"compressedSize":1625549436},"publication":{"ref":"ghcr.io/tuna-os/ohio:stable"},` +
		`"target":{"variant":"ohio","flavor":"tuna","platform":"linux/amd64"},` +
		`"resolvedInputs":{},"qualification":{},"installer":` + ohioPinJSON + `}]}`
	config := `{"schema_version":2,` +
		`"desktops":[{"id":"tuna","default_flatpaks":[]}],` +
		`"output":{"filename_prefix":"tunaos","volume_label":"TUNAOS"},` +
		`"default_selection":{"kind":"leaf","leaf_id":"ohio:tuna:linux/amd64"},` +
		`"selection":{"facets":[` +
		`{"id":"desktop","label":"Desktop","values":[{"id":"tuna","label":"Tuna Desktop","description":""}]},` +
		`{"id":"base","label":"Base","values":[{"id":"ohio","label":"GNOME OS"}]},` +
		`{"id":"edition","label":"Edition","values":[{"id":"standard","label":"Standard"}]},` +
		`{"id":"hardware","label":"Hardware","values":[{"id":"generic","label":"Generic"}]},` +
		`{"id":"platform","label":"Platform","values":[{"id":"linux/amd64","label":"64-bit PC"}]}]}}`
	guided := `{"schemaVersion":1,"kind":"guided-image-catalog","snapshotDigest":"` + digest + `","leaves":[{` +
		`"id":"ohio:tuna:linux/amd64","source":{"kind":"target","targetKey":"ohio:tuna:linux/amd64"},` +
		`"facets":{"desktop":["tuna"],"base":["ohio"],"edition":["standard"],"hardware":["generic"],"platform":["linux/amd64"]}}]}`
	c, err := Parse([]byte(snapshot), []byte(config), []byte(guided))
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func TestInstallerPinOffered(t *testing.T) {
	c := ohioFixture(t)
	tg, ok := c.Lookup("ohio:tuna:linux/amd64")
	if !ok || tg.Installer == nil {
		t.Fatalf("pinned Ohio target not offered: %+v %v", tg, ok)
	}
	pin := tg.Installer
	if pin.Ref != "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213" ||
		pin.ManifestDigest != "sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed" ||
		pin.SHA256 != "sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921" ||
		pin.SizeBytes != 22579003904 ||
		pin.ReceiptDigest != "sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6" ||
		pin.CosignIdentity != "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f" {
		t.Fatalf("pin mismatch: %+v", pin)
	}
	if ev := c.Model(); ev.DefaultTarget != "ohio:tuna:linux/amd64" {
		t.Fatalf("default target %q", ev.DefaultTarget)
	}
}

func TestInstallerPinMalformed(t *testing.T) {
	variants := map[string]string{
		"bad ref":         `{"ref":"not a ref","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"x"}`,
		"bad manifest":    `{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"nope","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"x"}`,
		"zero size":       `{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":0,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"x"}`,
		"missing receipt": `{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"cosignIdentity":"x"}`,
		"blank signer":    `{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"  "}`,
		"not an object":   `"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213"`,
		"not JSON":        `{`,
	}
	for name, raw := range variants {
		if got := InstallerForEntry(&Entry{Installer: json.RawMessage(raw)}); got != nil {
			t.Errorf("%s: malformed pin accepted: %+v", name, got)
		}
	}
	if got := InstallerForEntry(&Entry{}); got != nil {
		t.Errorf("missing pin accepted: %+v", got)
	}
	if got := InstallerForEntry(nil); got != nil {
		t.Errorf("nil entry accepted: %+v", got)
	}
}

// One name per system (catalog/README.md "Display names"): the apps show a
// base label as the distribution (\"Fedora 44\"). The code name (the base id,
// \"bonito\") is never that label.
func TestBaseLabelsNameTheDistribution(t *testing.T) {
	ev := embeddedOrFail(t).Model()
	if len(ev.Bases) == 0 {
		t.Fatal("no bases")
	}
	for _, b := range ev.Bases {
		if b.Label == "" || strings.Contains(strings.ToLower(b.Label), strings.ToLower(b.ID)) {
			t.Errorf("base %q: label %q must name the distribution, not the code name", b.ID, b.Label)
		}
	}
}

// recommendedTarget is what https://tunaos.org/download tells people who are
// not sure to pick: Bonito with the Tuna desktop.
const recommendedTarget = "bonito:tuna:linux/amd64"

// pin puts a well-formed installer pin on a target of the embedded catalog.
// The values are Ohio's: only their shape matters here.
func pin(t *testing.T, c *Catalog, id string) {
	t.Helper()
	e, ok := c.Entry(id)
	if !ok {
		t.Fatalf("%s is not in the snapshot", id)
	}
	e.Availability.Available = true
	e.Installer = json.RawMessage(ohioPinJSON)
	e.Offer = nil // these tests are about the pin, not the test results
}

// The published catalog, with no test pin added, offers the download page's
// recommendation (tuna-os/escape-hatch#528).
func TestEmbeddedCatalogOffersRecommendedTarget(t *testing.T) {
	c := embeddedOrFail(t)
	if note, held := c.WithheldNote(recommendedTarget); held {
		t.Skipf("its newest test failed, so no app offers it: %s", note)
	}
	tg, ok := c.Lookup(recommendedTarget)
	if !ok || tg.Installer == nil {
		t.Fatalf("recommended target not offered with an installer image: %+v %v", tg, ok)
	}
	for _, d := range c.Model().Desktops {
		if d.ID == "tuna" {
			if d.Label == "" || d.Label == d.ID || d.Description == "" {
				t.Fatalf("Tuna has no label or description: %+v", d)
			}
			return
		}
	}
	t.Fatal("Tuna is not in the desktop list")
}

// A target with a pinned installer image is in the catalog output although
// builder-config configures no Tuna desktop. The pin here is a test pin, so
// this proves the rule whatever the published catalog carries;
// TestEmbeddedCatalogOffersRecommendedTarget covers the published pin.
func TestRecommendedTargetOffered(t *testing.T) {
	c := embeddedOrFail(t)
	pin(t, c, recommendedTarget)
	ev := c.Model()
	tg, ok := c.Lookup(recommendedTarget)
	if !ok || tg.Installer == nil || tg.Base != "bonito" || tg.Desktop != "tuna" || tg.Edition != "standard" || tg.Hardware != "generic" {
		t.Fatalf("recommended target not offered: %+v %v", tg, ok)
	}
	if last := ev.Desktops[len(ev.Desktops)-1]; last.ID != "tuna" || last.Label == "" || last.Label == last.ID || last.Description == "" {
		t.Fatalf("Tuna is not a labelled desktop after the configured ones: %+v", ev.Desktops)
	}
	if ev.DefaultTarget != wantDefault(c) {
		t.Fatalf("default target changed to %q", ev.DefaultTarget)
	}
}

func TestPinnedDesktops(t *testing.T) {
	const unlisted = "bonito-rawhide:tuna:linux/amd64"
	c := embeddedOrFail(t)
	for _, id := range []string{recommendedTarget, unlisted} {
		e, ok := c.Entry(id)
		if !ok {
			t.Fatalf("%s is not in the snapshot", id)
		}
		e.Installer = nil
	}
	// The old builder has no configuration for the desktop: no pin, or a
	// malformed one, means nothing can make this installer.
	if _, ok := c.Lookup(recommendedTarget); ok {
		t.Error("unconfigured desktop offered without an installer pin")
	}
	e, _ := c.Entry(recommendedTarget)
	e.Installer = json.RawMessage(`{"ref":"not a ref"}`)
	if _, ok := c.Lookup(recommendedTarget); ok {
		t.Error("unconfigured desktop offered with a malformed installer pin")
	}
	// A base the picker does not list would leave the desktop with no base
	// to select.
	pin(t, c, unlisted)
	if _, ok := c.Lookup(unlisted); ok {
		t.Error("unconfigured desktop offered on a base the picker does not list")
	}
	pin(t, c, "yellowfin:base:linux/amd64")
	if _, ok := c.Lookup("yellowfin:base:linux/amd64"); ok {
		t.Error("desktop-less base image offered")
	}

	// Pantheon is offered the same way, after Tuna. Leaves are matched by
	// facet, so this holds for whichever bases ship it.
	pinned := 0
	for _, leaf := range append(append([]Leaf{}, c.Guided.Leaves...), c.Guided.WithheldLeaves...) {
		if d := leaf.Facets["desktop"]; leaf.Source.Kind == "target" && len(d) == 1 && (d[0] == "tuna" || d[0] == "pantheon") {
			pin(t, c, leaf.Source.TargetKey)
			pinned++
		}
	}
	ds := c.Model().Desktops
	if pinned == 0 || len(ds) < 2 || ds[len(ds)-2].ID != "tuna" || ds[len(ds)-1].ID != "pantheon" {
		t.Fatalf("desktops %+v, want tuna and pantheon last", ds)
	}
	if p := ds[len(ds)-1]; p.Label == "" || p.Label == p.ID || p.Description == "" {
		t.Fatalf("Pantheon has no label or description: %+v", p)
	}

	// builder-config's own words win once it configures the desktop.
	if tg, ok := ohioFixture(t).Lookup("ohio:tuna:linux/amd64"); !ok || tg.Desktop != "tuna" {
		t.Fatalf("configured Tuna desktop not offered: %+v", tg)
	}
	if ds := ohioFixture(t).Model().Desktops; len(ds) != 1 || ds[0].Description != "" {
		t.Fatalf("builder-config's Tuna entry replaced or repeated: %+v", ds)
	}
}
