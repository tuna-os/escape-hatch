package bootables_test

import (
	"errors"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
)

func installerOf(s map[string]any) map[string]any { return s["installer"].(map[string]any) }

func TestFindSystem(t *testing.T) {
	pinned := bootablestest.System("acme-os", "https://get.acme.example/acme.iso")
	installerOf(pinned)["sha256"] = strings.Repeat("a", 64)
	rolling := bootablestest.System("other-os", "https://github.com/other/os/releases/download/latest/o.iso.part01",
		"https://github.com/other/os/releases/download/latest/o.iso.part02")
	none := bootablestest.System("no-installer", "https://x.example/x.iso")
	none["installer"] = nil
	cat := bootablestest.SystemCatalog(t, pinned, none, rolling)

	s, err := bootables.FindSystem(cat, "acme-os")
	if err != nil || s.Name != "Test System" || s.From != "get.acme.example" || s.SHA256 != strings.Repeat("a", 64) {
		t.Fatalf("%+v %v", s, err)
	}
	s, err = bootables.FindSystem(cat, "other-os")
	if err != nil || len(s.URLs) != 2 || s.Bytes != 5_000_000_000 || s.SHA256 != "" || s.From != "github.com/other/os" {
		t.Fatalf("%+v %v", s, err)
	}
	for id, reason := range map[string]string{"no-installer": bootables.ReasonNotOffered, "nope": bootables.ReasonUnknown} {
		_, err := bootables.FindSystem(cat, id)
		var re *bootables.RefusedError
		if !errors.As(err, &re) || re.Reason != reason {
			t.Errorf("%s: %v", id, err)
		}
	}
	// A logo is passed on only from the one host an app may load it from.
	pinned["logo"] = "https://raw.githubusercontent.com/acme/os/main/logo.svg"
	pinned["logoDark"] = "https://evil.example/logo.svg"
	s, err = bootables.FindSystem(bootablestest.SystemCatalog(t, pinned), "acme-os")
	if err != nil || s.Logo != pinned["logo"] || s.LogoDark != "" {
		t.Fatalf("%+v %v", s, err)
	}
	list, err := bootables.Systems(cat)
	if err != nil || len(list) != 2 || list[0].ID != "acme-os" || list[1].ID != "other-os" {
		t.Fatalf("%+v %v", list, err)
	}
}

func TestSystemRefusesABadInstaller(t *testing.T) {
	for name, change := range map[string]func(map[string]any){
		"plain http":         func(s map[string]any) { installerOf(s)["urls"] = []string{"http://get.acme.example/acme.iso"} },
		"local file":         func(s map[string]any) { installerOf(s)["urls"] = []string{"file:///etc/passwd"} },
		"user name":          func(s map[string]any) { installerOf(s)["urls"] = []string{"https://a@get.acme.example/acme.iso"} },
		"no parts":           func(s map[string]any) { installerOf(s)["urls"] = []string{} },
		"no checksum":        func(s map[string]any) { installerOf(s)["sha256Url"] = "" },
		"checksum elsewhere": func(s map[string]any) { installerOf(s)["sha256Url"] = "https://evil.example/sums" },
		"bad checksum":       func(s map[string]any) { installerOf(s)["sha256"] = "abc" },
		"path as name":       func(s map[string]any) { installerOf(s)["name"] = "../acme.iso" },
		"no amd64":           func(s map[string]any) { s["architectures"] = []string{"arm64"} },
	} {
		s := bootablestest.System("acme-os", "https://get.acme.example/acme.iso")
		change(s)
		if got, err := bootables.FindSystem(bootablestest.SystemCatalog(t, s), "acme-os"); err == nil {
			t.Errorf("%s: accepted %+v", name, got)
		}
	}
	twice := bootablestest.System("acme-os", "https://get.acme.example/acme.iso")
	if _, err := bootables.FindSystem(bootablestest.SystemCatalog(t, twice, twice), "acme-os"); err == nil {
		t.Error("an id that is listed twice was accepted")
	}
}

func TestParseSystemID(t *testing.T) {
	if _, err := bootables.ParseSystemID("ubuntu-core-desktop"); err != nil {
		t.Error(err)
	}
	for _, bad := range []string{"", "Vanilla", "a/b", "../x", "-x", "https://x.example", "vanilla-os\n", strings.Repeat("a", 64)} {
		if _, err := bootables.ParseSystemID(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}
