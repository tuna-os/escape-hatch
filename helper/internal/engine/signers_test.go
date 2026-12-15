package engine

import (
	"regexp"
	"testing"
)

// The signer a cell must carry is the run that published it. Ohio builds
// on its testing branch (the repo's default), not main: the published
// image's Fulcio certificate (image-installer run 49049779386) names the
// workflow identity below, source repository tuna-os/ohio, and source ref
// refs/heads/testing. A policy naming main would refuse the cell at fetch
// time.
func TestSignerForOhio(t *testing.T) {
	s, err := signerFor("ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213")
	if err != nil {
		t.Fatal(err)
	}
	identity := "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f"
	re, err := regexp.Compile(s.IdentityRegexp)
	if err != nil || !re.MatchString(identity) {
		t.Fatalf("identity %q does not match %q: %v", identity, s.IdentityRegexp, err)
	}
	if s.SourceRepository != "https://github.com/tuna-os/ohio" || s.SourceRef != "refs/heads/testing" {
		t.Fatalf("ohio signer %+v", s)
	}
}

func TestSignerForSiblings(t *testing.T) {
	for _, tc := range []struct {
		cell string
		repo string
		ref  string
	}{
		{"ghcr.io/tuna-os/brussels-installer:brussels-kde-20261212", "https://github.com/tuna-os/brussels", "refs/heads/main"},
		{"ghcr.io/tuna-os/tromso-installer:tromso-kde-20261212", "https://github.com/tuna-os/tromso", "refs/heads/main"},
		{"ghcr.io/tuna-os/installer:foo", "https://github.com/tuna-os/tunaOS", "refs/heads/main"},
	} {
		s, err := signerFor(tc.cell)
		if err != nil {
			t.Fatalf("%s: %v", tc.cell, err)
		}
		if s.SourceRepository != tc.repo || s.SourceRef != tc.ref {
			t.Fatalf("%s: signer %+v", tc.cell, s)
		}
	}
	if _, err := signerFor("ghcr.io/example/other-installer:stable"); err == nil {
		t.Fatal("unknown installer repository accepted")
	}
}
