package bootables_test

import (
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
)

func TestOffers(t *testing.T) {
	entry := func(id string, change func(map[string]any)) map[string]any {
		e := bootablestest.Entry("ublue-os", id, "ghcr.io/ublue-os/"+id, "stable", digest, map[string]any{"keyless": "ublue-os/" + id})
		if change != nil {
			change(e)
		}
		return e
	}
	logo := "https://raw.githubusercontent.com/ublue-os/bazzite/0123/logo.svg"
	cat := bootablestest.Catalog(t,
		entry("bazzite", func(e map[string]any) {
			e["summary"], e["desktop"], e["desktopName"] = "A gaming\ndesktop.", "kde", "KDE Plasma"
			e["recommended"], e["logo"], e["color"] = true, logo, "#8A2BE2"
			e["family"] = map[string]any{"id": "universal-blue", "name": "Universal Blue", "summary": "Desktops."}
		}),
		entry("hidden", func(e map[string]any) { e["hidden"] = true }),
		entry("failing", func(e map[string]any) { e["check"] = map[string]any{"ok": false} }),
		entry("twice", nil), entry("twice", nil),
		entry("aurora", func(e map[string]any) { e["logo"], e["color"] = "https://example.org/logo.svg", "red" }),
	)
	list, err := bootables.Offers(cat)
	if err != nil {
		t.Fatal(err)
	}
	if len(list) != 2 || list[0].Listing.String() != "ublue-os/bazzite" || list[1].Listing.String() != "ublue-os/aurora" {
		t.Fatalf("offers: %+v", list)
	}
	b := list[0]
	if b.Logo != logo || b.Color != "#8a2be2" || !b.Recommended || b.FamilyName != "Universal Blue" || b.DesktopName != "KDE Plasma" {
		t.Errorf("bazzite: %+v", b)
	}
	if a := list[1]; a.Logo != "" || a.Color != "" {
		t.Errorf("a logo or colour that an app must not use: %+v", a)
	}
	if _, err := bootables.Offers([]byte(`{"schemaVersion":2,"entries":[]}`)); err == nil {
		t.Error("another schema version was read")
	}
}

func TestOffersRefusesUnsafeLogos(t *testing.T) {
	for _, link := range []string{
		"http://raw.githubusercontent.com/a/b/0/l.svg", "https://raw.githubusercontent.com.evil.org/l.svg",
		"https://u@raw.githubusercontent.com/a/b/0/l.svg", "https://raw.githubusercontent.com:8443/l.svg",
		"https://raw.githubusercontent.com/a/b/0/l.svg?x=1", "https://raw.githubusercontent.com/a/b/0/l.gif", "file:///l.svg",
	} {
		e := bootablestest.Entry("a", "bb", "ghcr.io/a/bb", "stable", digest, map[string]any{"keyless": "a/bb"})
		e["logo"], e["logoDark"] = link, link
		list, err := bootables.Offers(bootablestest.Catalog(t, e))
		if err != nil || len(list) != 1 || list[0].Logo != "" || list[0].LogoDark != "" {
			t.Errorf("%s: %+v %v", link, list, err)
		}
	}
}
