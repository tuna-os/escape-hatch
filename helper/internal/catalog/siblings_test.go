package catalog

import (
	"encoding/json"
	"strings"
	"testing"
)

const ohioTarget = "ohio:tuna:linux/amd64"

// The USB flow offers Ohio although the website's documents do not list it:
// tunaOS generates them from its own build matrix, and Ohio is built in its
// own repository (tuna-os/escape-hatch#566).
func TestOhioOffered(t *testing.T) {
	c := embeddedOrFail(t)
	if _, listed := c.Entry(ohioTarget); listed {
		t.Fatalf("the website catalog lists %s now: delete it from siblings", ohioTarget)
	}
	ev := c.Model()
	tg, ok := c.Lookup(ohioTarget)
	if !ok || tg.Installer == nil || tg.Base != "ohio" || tg.Desktop != "tuna" || tg.Platform != "linux/amd64" ||
		tg.Edition != "standard" || tg.Hardware != "generic" {
		t.Fatalf("Ohio not offered: %+v %v", tg, ok)
	}
	// The picker needs a label for both, and the base label says alpha.
	if b := ev.Bases[len(ev.Bases)-1]; b.ID != "ohio" || !strings.Contains(b.Label, "alpha") {
		t.Errorf("Ohio is not an alpha base after the configured ones: %+v", ev.Bases)
	}
	if d := ev.Desktops[len(ev.Desktops)-1]; d.ID != "tuna" || d.Label == "" || d.Description == "" {
		t.Errorf("Tuna is not a labelled desktop: %+v", ev.Desktops)
	}
	if ev.DefaultTarget != c.Config.DefaultSelection.LeafID {
		t.Errorf("default target changed to %q", ev.DefaultTarget)
	}
}

// A sibling's ref is its pinned digest, not a tag: every app fetches the ref,
// so a tag that moves later cannot change what is written.
func TestSiblingsArePinnedByDigest(t *testing.T) {
	for _, s := range siblings {
		tg := s.target
		if tg.Installer == nil {
			t.Errorf("%s has no installer pin", tg.ID)
			continue
		}
		raw, err := json.Marshal(tg.Installer)
		if err != nil {
			t.Fatal(err)
		}
		if InstallerForEntry(&Entry{Installer: raw}) == nil {
			t.Errorf("%s: malformed pin %s", tg.ID, raw)
		}
		if !strings.HasSuffix(tg.Installer.Ref, "@"+tg.Installer.ManifestDigest) {
			t.Errorf("%s: ref %s is not the pinned digest %s", tg.ID, tg.Installer.Ref, tg.Installer.ManifestDigest)
		}
		if tg.Base != s.base.ID || tg.ID != tg.Base+":"+tg.Desktop+":"+tg.Platform || !SupportedPlatforms[tg.Platform] || tg.CompressedSize <= 0 {
			t.Errorf("bad sibling %+v", s)
		}
	}
}

// Once the website lists a sibling, its entry wins: a newer pin replaces the
// built-in one, and an entry it withdraws is not offered.
func TestWebsiteEntryWinsOverSibling(t *testing.T) {
	c := embeddedOrFail(t)
	e := Entry{TargetKey: ohioTarget, Installer: json.RawMessage(ohioPinJSON)}
	e.Availability.Available = true
	e.Target.Variant, e.Target.Flavor, e.Target.Platform = "ohio", "tuna", "linux/amd64"
	c.entries[ohioTarget] = &e
	leaf := c.Guided.Leaves[0]
	leaf.ID, leaf.Source.Kind, leaf.Source.TargetKey = ohioTarget, "target", ohioTarget
	leaf.Facets = map[string][]string{"desktop": {"tuna"}, "base": {"ohio"}, "edition": {"standard"}, "hardware": {"generic"}}
	c.Guided.Leaves = append(c.Guided.Leaves, leaf)

	seen := 0
	for _, tg := range c.Model().Targets {
		if tg.ID == ohioTarget {
			seen++
			if tg.Installer.Ref != "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213" {
				t.Errorf("built-in pin used instead of the website's: %+v", tg.Installer)
			}
		}
	}
	if seen != 1 {
		t.Fatalf("Ohio listed %d times", seen)
	}
	e.Availability.Available = false
	if _, ok := c.Lookup(ohioTarget); ok {
		t.Error("withdrawn entry offered from the built-in list")
	}
}
