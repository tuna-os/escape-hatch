package main

// A Bootables listing (OWNER/ID) works where the catalog id works (#943).

import (
	"context"
	"strings"
	"testing"
)

var listingTestCatalog = []Image{
	{ID: "bluefin", Listing: "ublue-os/bluefin", Name: "Bluefin", ImageRef: "ghcr.io/ublue-os/bluefin:stable", Status: "green"},
	{ID: "dakota", Listing: "projectbluefin/dakota", Name: "Dakota", ImageRef: "ghcr.io/projectbluefin/dakota:latest", Status: "green"},
	{ID: "ohio-nvidia", Name: "Ohio", ImageRef: "ghcr.io/tuna-os/ohio-nvidia:stable", Status: "green"},
}

func TestAllowedImagesMatchesAListingAsItsID(t *testing.T) {
	for _, name := range []string{"dakota", "projectbluefin/dakota"} {
		m := ManagedPolicy{AllowedImages: []string{name}}
		kept := m.filterImages(listingTestCatalog)
		if len(kept) != 1 || kept[0].ID != "dakota" {
			t.Errorf("%q offered %+v", name, kept)
		}
		if !m.allowsRef("ghcr.io/projectbluefin/dakota:latest", listingTestCatalog) {
			t.Errorf("%q must allow its ref", name)
		}
	}
	m := ManagedPolicy{AllowedImages: []string{"projectbluefin/unknown"}}
	if kept := m.filterImages(listingTestCatalog); len(kept) != 0 {
		t.Errorf("an unknown listing offered %+v", kept)
	}
	// An entry without a listing is never matched by an empty value.
	if (ManagedPolicy{AllowedImages: []string{""}}).allowsImage(listingTestCatalog[2]) {
		t.Error("an empty listing matched")
	}
}

func TestResolvePolicyImageTakesAListing(t *testing.T) {
	img, ok := resolvePolicyImage("projectbluefin/dakota", listingTestCatalog)
	if !ok || img.ID != "dakota" {
		t.Fatalf("got %+v %v", img, ok)
	}
	// Not a custom image on a registry host called "projectbluefin".
	if img, ok := resolvePolicyImage("projectbluefin/unknown", listingTestCatalog); ok {
		t.Fatalf("an unknown listing resolved to %+v", img)
	}
	if _, ok := resolvePolicyImage("ghcr.io/example/custom:1", listingTestCatalog); !ok {
		t.Fatal("a custom image ref must still resolve")
	}
}

func listingDeps(m ManagedPolicy, probe *managedProbe) managedDeps {
	d := eligibleDeps(m, probe)
	d.catalog = func() ([]Image, error) { return listingTestCatalog, nil }
	d.stdin = strings.NewReader("pw\n")
	return d
}

func TestManagedInstallAndAssessTakeAListing(t *testing.T) {
	probe := &managedProbe{}
	m := managedTestPolicy()
	m.AllowedImages = []string{"projectbluefin/dakota"}
	m.ManagedInstall.Image = "projectbluefin/dakota"
	result, code := runManagedJSON(t, listingDeps(m, probe), managedInstallFlags{passwordStdin: true})
	if code != exitManagedOK || len(probe.ran) != 1 || probe.ran[0].ImageRef != "ghcr.io/projectbluefin/dakota:latest" {
		t.Fatalf("exit %d result %+v probe %+v", code, result, probe)
	}

	m = ManagedPolicy{Present: true, DefaultImage: "projectbluefin/dakota"}
	report, code := runAssessJSON(t, listingDeps(m, probe))
	if code != exitManagedOK || report.State != "eligible" {
		t.Fatalf("exit %d report %+v", code, report)
	}

	m = managedTestPolicy()
	m.AllowedImages = nil
	m.ManagedInstall.Image = "projectbluefin/unknown"
	probe = &managedProbe{}
	result, code = runManagedJSON(t, listingDeps(m, probe), managedInstallFlags{passwordStdin: true})
	if code != exitManagedPolicy || result.ReasonCode != "policy-managed-image-unknown" || len(probe.ran) != 0 {
		t.Fatalf("exit %d result %+v probe %+v", code, result, probe)
	}
}

func TestNativeConfigurationResolvesAListingDefaultImage(t *testing.T) {
	t.Setenv("WOOTC_CHANNEL", "")
	t.Setenv("WOOTC_E2E_DRIVE", "")
	previous := managedPolicyReader
	t.Cleanup(func() { managedPolicyReader = previous })
	root := t.TempDir()
	nativeConfigurationFile(t, root, "images.json",
		`[{"id":"first","name":"First","imageRef":"ghcr.io/tuna-os/first:latest","status":"green"},`+
			`{"id":"second","listing":"tuna-os/second","name":"Second","imageRef":"ghcr.io/tuna-os/second:latest","status":"green"}]`)
	for _, name := range []string{"second", "tuna-os/second"} {
		managedPolicyReader = func() (ManagedPolicy, error) {
			return ManagedPolicy{AllowedImages: []string{name}, DefaultImage: name}, nil
		}
		snapshot, err := readNativeConfiguration(context.Background(), []string{root}, "", false, func(string) error { return nil })
		if err != nil {
			t.Fatal(err)
		}
		if len(snapshot.Images) != 1 || snapshot.Images[0].Image.Listing != "tuna-os/second" || snapshot.Branding.DefaultImage != "second" {
			t.Fatalf("%q: images %+v default %q", name, snapshot.Images, snapshot.Branding.DefaultImage)
		}
	}
}
