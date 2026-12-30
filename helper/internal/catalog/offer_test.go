package catalog

import (
	"encoding/json"
	"strings"
	"testing"
)

const testDigest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

// offerFixture is a catalog with one entry per given target key; the value is
// the entry's `offer.app` as JSON ("" = none).
func offerFixture(t *testing.T, visible, held map[string]string, def string) *Catalog {
	t.Helper()
	leaf := func(key string) map[string]any {
		p := strings.SplitN(key, ":", 3)
		edition := "standard"
		desktop, rest, more := strings.Cut(p[1], "-")
		if more {
			edition = rest
		}
		return map[string]any{"id": key, "source": map[string]any{"kind": "target", "targetKey": key},
			"facets": map[string]any{"desktop": []string{desktop}, "base": []string{p[0]}, "edition": []string{edition},
				"hardware": []string{"generic"}, "platform": []string{p[2]}}}
	}
	var entries, leaves, withheldLeaves []any
	add := func(m map[string]string, out *[]any) {
		for key, offer := range m {
			p := strings.SplitN(key, ":", 3)
			e := map[string]any{"targetKey": key, "availability": map[string]any{"available": true},
				"facts": map[string]any{"compressedSize": 1}, "publication": map[string]any{"ref": "ghcr.io/tuna-os/" + p[0] + ":" + p[1]},
				"target": map[string]any{"variant": p[0], "flavor": p[1], "platform": p[2]}, "resolvedInputs": map[string]any{}, "qualification": map[string]any{}}
			if offer != "" {
				e["offer"] = map[string]any{"app": json.RawMessage(offer)}
			}
			entries = append(entries, e)
			*out = append(*out, leaf(key))
		}
	}
	add(visible, &leaves)
	add(held, &withheldLeaves)
	doc := func(v any) []byte {
		b, err := json.Marshal(v)
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	values := func(ids ...string) []any {
		var out []any
		for _, id := range ids {
			out = append(out, map[string]any{"id": id, "label": strings.ToUpper(id)})
		}
		return out
	}
	c, err := Parse(
		doc(map[string]any{"schemaVersion": 1, "kind": "catalog-snapshot", "snapshotDigest": testDigest,
			"generatedAt": "2026-12-22T10:47:00Z", "targets": entries}),
		doc(map[string]any{"schema_version": 2, "default_selection": map[string]any{"kind": "leaf", "leaf_id": def},
			"selection": map[string]any{"facets": []any{
				map[string]any{"id": "desktop", "values": values("gnome", "kde")},
				map[string]any{"id": "base", "values": values("bonito", "marlin")},
				map[string]any{"id": "edition", "values": values("standard", "nvidia")}}}}),
		doc(map[string]any{"schemaVersion": 1, "kind": "guided-image-catalog", "snapshotDigest": testDigest,
			"leaves": leaves, "withheldLeaves": withheldLeaves}))
	if err != nil {
		t.Fatal(err)
	}
	return c
}

const (
	passJSON = `{"state":"offered","reason":"test-passed","imageDigest":"sha256:one","evidence":{"test":"image-installer","result":"pass","date":"2026-12-21","testedDigest":"sha256:one"}}`
	failJSON = `{"state":"withheld","reason":"test-failed","evidence":{"test":"image-installer","result":"fail","date":"2026-12-21"}}`
	oldJSON  = `{"state":"withheld","reason":"installer-predates-tpm-fix"}`
	noneJSON = `{"state":"untested","reason":"nvidia-not-tested","related":{"targetKey":"marlin:kde:linux/amd64","test":"image-installer","result":"pass","date":"2026-12-21"}}`
)

// giveReceipt gives the entry a complete browser receipt of its own.
func giveReceipt(t *testing.T, c *Catalog, id string) *Entry {
	t.Helper()
	e, ok := c.entries[id]
	if !ok {
		t.Fatalf("no entry %s", id)
	}
	for _, k := range []string{"platformManifestDigest", "liveOverlayDigest", "liveOverlayBaseDigest", "installerRevision", "engineRevision"} {
		e.ResolvedInputs[k] = testDigest
	}
	e.Qualification = map[string]any{"status": "qualified", "buildOrigin": "browser", "qualifiedAt": "2026-12-20T00:00:00Z",
		"receiptSchema": "BrowserIsoQualificationReceipt/v1", "receiptDigest": testDigest, "isoDigest": testDigest,
		"receiptImageDigest": testDigest, "receiptPlatform": "linux/amd64",
		"producer": map[string]any{"repository": "tuna-os/escape-hatch", "workflow": ".github/workflows/iso-builder-ci.yml",
			"ref": "refs/heads/main", "sha": strings.Repeat("a", 40), "runId": 1.0, "runAttempt": 1.0}}
	if Qualification(e).Status != "qualified" {
		t.Fatalf("%s: the receipt is not complete", id)
	}
	return e
}

func TestOffersFollowTheEvidence(t *testing.T) {
	c := offerFixture(t,
		map[string]string{"marlin:kde:linux/amd64": passJSON, "marlin:kde-nvidia:linux/amd64": noneJSON},
		map[string]string{"bonito:gnome:linux/amd64": oldJSON, "bonito:kde:linux/amd64": failJSON}, "bonito:gnome:linux/amd64")
	giveReceipt(t, c, "marlin:kde:linux/amd64")
	ev := c.Model()
	got := map[string]string{}
	for _, tg := range ev.Targets {
		if tg.ID != ohioTarget {
			got[tg.ID] = tg.Tested + "/" + tg.Variant
			if tg.TestNote == "" {
				t.Errorf("%s has no reason", tg.ID)
			}
		}
	}
	want := map[string]string{"marlin:kde:linux/amd64": "passed/", "marlin:kde-nvidia:linux/amd64": "untested/NVIDIA"}
	if len(got) != len(want) {
		t.Fatalf("targets %v, want %v", got, want)
	}
	for id, v := range want {
		if got[id] != v {
			t.Errorf("%s: %q, want %q", id, got[id], v)
		}
	}
	if len(ev.Withheld) != 2 {
		t.Fatalf("withheld %+v", ev.Withheld)
	}
	for _, id := range []string{"bonito:gnome:linux/amd64", "bonito:kde:linux/amd64"} {
		if _, ok := c.Lookup(id); ok {
			t.Errorf("%s can be built", id)
		}
		if note, ok := c.WithheldNote(id); !ok || note == "" {
			t.Errorf("%s: no reason (%v)", id, ok)
		}
	}
	// The configured default is withheld: another tested image takes its place.
	if ev.DefaultTarget != "marlin:kde:linux/amd64" {
		t.Errorf("default %q", ev.DefaultTarget)
	}
	if ev.GeneratedAt != "2026-12-22T10:47:00Z" {
		t.Errorf("generatedAt %q", ev.GeneratedAt)
	}
}

// A failed image is withheld whichever list the documents have it in.
func TestAFailureAmongTheLeavesIsWithheld(t *testing.T) {
	c := offerFixture(t, map[string]string{"bonito:kde:linux/amd64": failJSON}, nil, "")
	giveReceipt(t, c, "bonito:kde:linux/amd64")
	if tg, ok := c.Lookup("bonito:kde:linux/amd64"); ok {
		t.Errorf("offered: %+v", tg)
	}
	if _, held := c.WithheldNote("bonito:kde:linux/amd64"); !held {
		t.Error("not withheld")
	}
}

// A pass counts only for the installer that was tested, on the computer type
// it was tested on.
func TestAPassCountsOnlyForWhatWasTested(t *testing.T) {
	receiptJSON := strings.Replace(passJSON, "image-installer", "browser-receipt", 1)
	for _, tc := range []struct {
		name, id, offer            string
		receipt, inherited, pinned bool
		want                       string
	}{
		{"nightly pass, the app builds the installer", "bonito:kde:linux/amd64", passJSON, false, false, false, "untested"},
		{"nightly pass, the app writes a prepared image", "bonito:kde:linux/amd64", passJSON, false, false, true, "passed"},
		{"own receipt, the app builds the installer", "bonito:kde:linux/amd64", receiptJSON, true, false, false, "passed"},
		{"own receipt and a newer nightly pass", "bonito:kde:linux/amd64", passJSON, true, false, false, "passed"},
		{"receipt, the app writes a prepared image", "bonito:kde:linux/amd64", receiptJSON, true, false, true, "untested"},
		{"receipt from Intel/AMD on ARM", "bonito:kde:linux/arm64", receiptJSON, true, false, false, "untested"},
		{"receipt without the driver on NVIDIA", "bonito:kde-nvidia:linux/amd64", passJSON, true, true, false, "untested"},
		{"an old receipt does not beat untested", "bonito:kde:linux/amd64", noneJSON, true, false, false, "untested"},
	} {
		c := offerFixture(t, map[string]string{tc.id: tc.offer}, nil, "")
		e := c.entries[tc.id]
		if tc.receipt {
			e = giveReceipt(t, c, tc.id)
		}
		if tc.inherited {
			e.Qualification["inheritedFrom"] = "bonito:kde:linux/amd64"
			if Qualification(e).Status != "qualified" {
				t.Fatalf("%s: the inherited receipt is not complete", tc.name)
			}
		}
		if tc.pinned {
			e.Installer = json.RawMessage(ohioPinJSON)
		}
		tg, ok := c.Lookup(tc.id)
		if !ok || tg.Tested != tc.want || tg.TestNote == "" || (tg.Installer != nil) != tc.pinned {
			t.Errorf("%s: %+v %v, want %s", tc.name, tg, ok, tc.want)
		}
	}
}

func TestTheDefaultIsNotAnUntestedImage(t *testing.T) {
	c := offerFixture(t, map[string]string{"marlin:gnome:linux/amd64": passJSON, "bonito:gnome:linux/amd64": noneJSON}, nil, "bonito:gnome:linux/amd64")
	giveReceipt(t, c, "marlin:gnome:linux/amd64")
	if id := c.Model().DefaultTarget; id != "marlin:gnome:linux/amd64" {
		t.Errorf("default %q", id)
	}
}

// A snapshot from before the test results are part of it: every image is
// offered as before, and the app claims nothing about tests.
func TestASnapshotWithoutOffersChangesNothing(t *testing.T) {
	c := offerFixture(t, map[string]string{"bonito:gnome:linux/amd64": ""}, nil, "bonito:gnome:linux/amd64")
	tg, ok := c.Lookup("bonito:gnome:linux/amd64")
	if !ok || tg.Tested != "" || tg.TestNote != "" {
		t.Fatalf("%+v %v", tg, ok)
	}
}

func TestAnUnknownStateIsNotAPass(t *testing.T) {
	c := offerFixture(t, map[string]string{"bonito:kde:linux/amd64": `{"state":"new-word"}`}, nil, "")
	if tg, ok := c.Lookup("bonito:kde:linux/amd64"); !ok || tg.Tested != "untested" {
		t.Fatalf("%+v %v", tg, ok)
	}
}

// A pass that ran on other bytes, or on another target, says so.
func TestNotesDoNotClaimMoreThanTheTest(t *testing.T) {
	note := func(raw string) string {
		var o Offer
		if err := json.Unmarshal([]byte(raw), &o); err != nil {
			t.Fatal(err)
		}
		return o.Note("linux/amd64")
	}
	same, other := note(passJSON), note(strings.Replace(passJSON, `"imageDigest":"sha256:one"`, `"imageDigest":"sha256:two"`, 1))
	if same == other {
		t.Errorf("the note does not tell these apart: %q", same)
	}
	for _, n := range []string{same, other, note(noneJSON)} {
		if !strings.Contains(n, "21 December 2026") {
			t.Errorf("no date: %q", n)
		}
	}
	if a, b := note(noneJSON), note(strings.Replace(noneJSON, `"pass"`, `"fail"`, 1)); a == b {
		t.Errorf("a failure of the related image reads as a pass: %q", a)
	}
}

// The ISO builder moved twice. Its receipts from each home count, and an
// NVIDIA target counts the receipt of the image without the driver.
func TestQualificationProducers(t *testing.T) {
	raw := `{"status":"qualified","buildOrigin":"browser","qualifiedAt":"2026-12-01T00:00:00Z","receiptSchema":"BrowserIsoQualificationReceipt/v1",
	 "receiptDigest":"D","isoDigest":"D","receiptImageDigest":"D","receiptPlatform":"linux/amd64",
	 "producer":{"ref":"refs/heads/main","sha":"bc990cb4a2598e9386945fdf8174f10675cc29a1","runId":1,"runAttempt":1}}`
	entry := func(flavor, repo, workflow, inheritedFrom string) *Entry {
		e := &Entry{ResolvedInputs: map[string]any{}}
		if err := json.Unmarshal([]byte(strings.ReplaceAll(raw, `"D"`, `"`+testDigest+`"`)), &e.Qualification); err != nil {
			t.Fatal(err)
		}
		for _, k := range []string{"platformManifestDigest", "liveOverlayDigest", "liveOverlayBaseDigest", "installerRevision", "engineRevision"} {
			e.ResolvedInputs[k] = testDigest
		}
		e.Availability.Available = true
		e.Target.Variant, e.Target.Flavor, e.Target.Platform = "bonito", flavor, "linux/amd64"
		p := e.Qualification["producer"].(map[string]any)
		p["repository"], p["workflow"] = repo, workflow
		if inheritedFrom != "" {
			e.Qualification["inheritedFrom"] = inheritedFrom
			e.Qualification["receiptImageDigest"] = strings.Replace(testDigest, "aaaa", "bbbb", 1)
		}
		return e
	}
	const ci, builder = ".github/workflows/ci.yml", ".github/workflows/iso-builder-ci.yml"
	for _, tc := range []struct {
		flavor, repo, workflow, from, want string
	}{
		{"kde", "tuna-os/escape-hatch", builder, "", "qualified"},
		{"kde", "tuna-os/media-writer", builder, "", "qualified"},
		{"kde", "tuna-os/iso-builder", ci, "", "qualified"},
		{"kde", "tuna-os/escape-hatch", ci, "", "unqualified"},
		{"kde", "someone/else", builder, "", "unqualified"},
		{"kde-nvidia", "tuna-os/escape-hatch", builder, "bonito:kde:linux/amd64", "qualified"},
		{"kde-nvidia", "tuna-os/escape-hatch", builder, "marlin:kde:linux/amd64", "unqualified"},
		{"kde", "tuna-os/escape-hatch", builder, "bonito:kde:linux/amd64", "unqualified"},
	} {
		if q := Qualification(entry(tc.flavor, tc.repo, tc.workflow, tc.from)); q.Status != tc.want {
			t.Errorf("%+v: %s", tc, q.Status)
		}
	}
}

// With nothing tested the configured default stays. Ohio, which is not from
// the website and has a tested installer, does not take its place.
func TestTheConfiguredDefaultStaysWhenNothingIsTested(t *testing.T) {
	c := offerFixture(t, map[string]string{"bonito:gnome:linux/amd64": noneJSON, "marlin:kde:linux/amd64": noneJSON}, nil, "marlin:kde:linux/amd64")
	if id := c.Model().DefaultTarget; id != "marlin:kde:linux/amd64" {
		t.Errorf("default %q", id)
	}
}
