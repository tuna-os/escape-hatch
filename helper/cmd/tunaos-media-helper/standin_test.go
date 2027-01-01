package main

import (
	"context"
	"encoding/json"
	"flag"
	"os"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/registry"
)

// With STAND_IN_BOOTABLES set, the test binary stands in for this helper with
// another Bootables catalog. The Windows engine test
// (windows/app/custom_image_live_test.go) needs that: the real catalog names no
// wrong signer. The value is a JSON list of standInListing. A local CA signs
// only the catalog. The images, their signatures, the key files and the
// Sigstore root are the real ones. The shipped helper has none of this code.
const standInEnv = "STAND_IN_BOOTABLES"

type standInListing struct {
	Owner  string         `json:"owner"`
	ID     string         `json:"id"`
	Image  string         `json:"image"`
	Tag    string         `json:"tag"`
	Signer map[string]any `json:"signer"`
}

// runStandIn runs the command line as the helper does. m.Run gives the catalog
// fixtures the testing.T that they need; TestStandInHelper exits the process.
func runStandIn(m *testing.M) int {
	os.Args = append([]string{os.Args[0], "-test.run=^TestStandInHelper$", "--"}, os.Args[1:]...)
	flag.Parse()
	m.Run()
	return 99 // TestStandInHelper did not run
}

func TestStandInHelper(t *testing.T) {
	raw := os.Getenv(standInEnv)
	if raw == "" {
		t.Skip(standInEnv + " is not set")
	}
	var listings []standInListing
	if err := json.Unmarshal([]byte(raw), &listings); err != nil {
		t.Fatal(err)
	}
	var entries []map[string]any
	for _, l := range listings {
		host, repo, ok := strings.Cut(l.Image, "/")
		if !ok {
			t.Fatalf("image %q", l.Image)
		}
		_, digest, err := registry.New("https://"+host).Manifest(context.Background(), repo, l.Tag)
		if err != nil {
			t.Fatal(err)
		}
		entries = append(entries, bootablestest.Entry(l.Owner, l.ID, l.Image, l.Tag, digest, l.Signer))
	}
	ca := imagesigtest.NewCA(t)
	fakeBootables(t, ca, entries...)
	// The first check is of the catalog, every later one of an image.
	real, checks := customChecker, 0
	customChecker = func() (*imagesig.Checker, error) {
		if checks++; checks == 1 {
			return ca.Checker(), nil
		}
		return real()
	}
	os.Exit(run(flag.Args(), os.Stdout, os.Stderr))
}
