package bootables_test

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
)

var digest = "sha256:" + strings.Repeat("ab", 32)

const keySum = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

func TestParseListing(t *testing.T) {
	for _, ok := range []string{"ublue-os/bazzite", "wayblueorg/wayfire", "A1/b2", "zirconium-dev/zirconium"} {
		if _, err := bootables.ParseListing(ok); err != nil {
			t.Errorf("%q: %v", ok, err)
		}
	}
	for _, bad := range []string{
		"", "bazzite", "/bazzite", "ublue-os/", "ublue-os/Bazzite", "ublue-os/b", "ublue-os/bazzite/x",
		"-ublue/bazzite", "ub--lue/bazzite", "ublue-os/-bazzite", "ublue-os/baz_zite", "ublue-os/baz.zite",
		"https://ghcr.io/ublue-os/bazzite", "ghcr.io/ublue-os/bazzite", "ublue-os/bazzite ", " ublue-os/bazzite",
		"ublue-os/bazzite\n", "ublue os/bazzite", "../bazzite", "ublue-os/..", strings.Repeat("a", 40) + "/bazzite",
		"ublue-os/" + strings.Repeat("a", 64),
	} {
		if _, err := bootables.ParseListing(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func listing(t *testing.T, s string) bootables.Listing {
	t.Helper()
	l, err := bootables.ParseListing(s)
	if err != nil {
		t.Fatal(err)
	}
	return l
}

func TestFind(t *testing.T) {
	keyless := bootablestest.Entry("ublue-os", "bazzite", "ghcr.io/ublue-os/bazzite", "stable", digest, map[string]any{"keyless": "ublue-os/bazzite@testing"})
	key := bootablestest.Entry("ublue-os", "aurora", "quay.io/ublue-os/aurora", "latest", digest,
		map[string]any{"key": "ublue-os/aurora@main:cosign.pub", "keySha256": keySum})
	cat := bootablestest.Catalog(t, keyless, key)

	e, err := bootables.Find(cat, listing(t, "ublue-os/bazzite"), "amd64")
	if err != nil {
		t.Fatal(err)
	}
	if e.Image != "ghcr.io/ublue-os/bazzite:stable" || e.Digest != digest || e.Signer.Spec() != "ublue-os/bazzite@testing" ||
		e.Signer.Key != nil || e.DisplayName() != "Test OS GNOME" {
		t.Fatalf("keyless: %+v", e)
	}
	e, err = bootables.Find(cat, listing(t, "ublue-os/aurora"), "amd64")
	if err != nil {
		t.Fatal(err)
	}
	if e.Image != "quay.io/ublue-os/aurora:latest" || e.Signer.Key == nil || e.Signer.Key.SHA256 != keySum ||
		e.Signer.Spec() != "ublue-os/aurora@main:cosign.pub" {
		t.Fatalf("key: %+v", e)
	}
}

func TestFindRefuses(t *testing.T) {
	good := func() map[string]any {
		return bootablestest.Entry("ublue-os", "bazzite", "ghcr.io/ublue-os/bazzite", "stable", digest, map[string]any{"keyless": "ublue-os/bazzite"})
	}
	with := func(change func(map[string]any)) []byte {
		e := good()
		change(e)
		return bootablestest.Catalog(t, e)
	}
	eh := func(e map[string]any) map[string]any { return e["escapeHatch"].(map[string]any) }
	for name, c := range map[string]struct {
		catalog []byte
		listing string
		reason  string
	}{
		"unknown id":     {bootablestest.Catalog(t, good()), "ublue-os/aurora", bootables.ReasonUnknown},
		"other owner":    {bootablestest.Catalog(t, good()), "someone/bazzite", bootables.ReasonUnknown},
		"owner case":     {bootablestest.Catalog(t, good()), "Ublue-os/bazzite", bootables.ReasonUnknown},
		"listed twice":   {bootablestest.Catalog(t, good(), good()), "ublue-os/bazzite", bootables.ReasonUnknown},
		"hidden":         {with(func(e map[string]any) { e["hidden"] = true }), "ublue-os/bazzite", bootables.ReasonHidden},
		"check failed":   {with(func(e map[string]any) { e["check"] = map[string]any{"ok": false} }), "ublue-os/bazzite", bootables.ReasonCheckFailed},
		"never checked":  {with(func(e map[string]any) { e["check"] = nil }), "ublue-os/bazzite", bootables.ReasonCheckFailed},
		"no amd64":       {with(func(e map[string]any) { e["architectures"] = []string{"arm64"} }), "ublue-os/bazzite", bootables.ReasonNoAMD64},
		"no escapeHatch": {with(func(e map[string]any) { delete(e, "escapeHatch") }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"no signer":      {with(func(e map[string]any) { eh(e)["signer"] = nil }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"empty signer":   {with(func(e map[string]any) { eh(e)["signer"] = map[string]any{"args": []string{"--signed-by", "a/b"}} }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"keyless and key": {with(func(e map[string]any) {
			eh(e)["signer"] = map[string]any{"keyless": "a/b", "key": "a/b@main:k.pub", "keySha256": keySum}
		}), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"key without hash":  {with(func(e map[string]any) { eh(e)["signer"] = map[string]any{"key": "a/b@main:k.pub"} }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"key with bad hash": {with(func(e map[string]any) { eh(e)["signer"] = map[string]any{"key": "a/b@main:k.pub", "keySha256": "abc"} }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"key path escapes": {with(func(e map[string]any) {
			eh(e)["signer"] = map[string]any{"key": "a/b@main:../k.pub", "keySha256": keySum}
		}), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"keyless as URL":     {with(func(e map[string]any) { eh(e)["signer"] = map[string]any{"keyless": "https://github.com/a/b"} }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"keyless not a repo": {with(func(e map[string]any) { eh(e)["signer"] = map[string]any{"keyless": "a b"} }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"docker.io image": {with(func(e map[string]any) {
			e["image"] = "docker.io/a/b"
			eh(e)["imageRef"] = "docker.io/a/b@" + digest
		}), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"image ref of another image": {with(func(e map[string]any) { eh(e)["imageRef"] = "ghcr.io/evil/bazzite@" + digest }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"image ref with a tag":       {with(func(e map[string]any) { eh(e)["imageRef"] = "ghcr.io/ublue-os/bazzite:stable" }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"image ref short digest":     {with(func(e map[string]any) { eh(e)["imageRef"] = "ghcr.io/ublue-os/bazzite@sha256:abc" }), "ublue-os/bazzite", bootables.ReasonNotOffered},
		"no image ref":               {with(func(e map[string]any) { eh(e)["imageRef"] = nil }), "ublue-os/bazzite", bootables.ReasonNotOffered},
	} {
		_, err := bootables.Find(c.catalog, listing(t, c.listing), "amd64")
		var re *bootables.RefusedError
		if !errors.As(err, &re) || re.Reason != c.reason {
			t.Errorf("%s: %v, want %s", name, err, c.reason)
		}
	}
}

func TestFindUnreadableCatalog(t *testing.T) {
	for name, raw := range map[string]string{
		"not JSON":      "{",
		"other version": `{"schemaVersion":2,"entries":[]}`,
	} {
		_, err := bootables.Find([]byte(raw), listing(t, "ublue-os/bazzite"), "amd64")
		var ce *bootables.CatalogError
		if !errors.As(err, &ce) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestFindCleansNames(t *testing.T) {
	e := bootablestest.Entry("ublue-os", "bazzite", "ghcr.io/ublue-os/bazzite", "stable", digest, map[string]any{"keyless": "ublue-os/bazzite"})
	e["name"] = "Baz‮zite\x1b[31m" + strings.Repeat("x", 100)
	e["variant"] = ""
	got, err := bootables.Find(bootablestest.Catalog(t, e), listing(t, "ublue-os/bazzite"), "amd64")
	if err != nil {
		t.Fatal(err)
	}
	if strings.ContainsAny(got.Name, "‮\x1b") || len([]rune(got.Name)) > 60 || !strings.HasPrefix(got.Name, "Bazzite[31m") || got.DisplayName() != got.Name {
		t.Fatalf("name %q", got.Name)
	}
	e["name"] = "\x00‎"
	got, err = bootables.Find(bootablestest.Catalog(t, e), listing(t, "ublue-os/bazzite"), "amd64")
	if err != nil || got.Name != "bazzite" {
		t.Fatalf("empty name: %v %q", err, got.Name)
	}
}

func TestVerify(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	checker := ca.Checker()
	cat := bootablestest.Catalog(t, bootablestest.Entry("ublue-os", "bazzite", "ghcr.io/ublue-os/bazzite", "stable", digest, map[string]any{"keyless": "ublue-os/bazzite"}))
	good := bootablestest.Sign(t, ca, bootablestest.PublishCert(), cat)
	if err := bootables.Verify(cat, good, checker.Roots, checker.Options); err != nil {
		t.Fatalf("good catalog: %v", err)
	}

	other := func(change func(*imagesigtest.Cert)) imagesigtest.Cert {
		c := bootablestest.PublishCert()
		change(&c)
		return c
	}
	tampered := append([]byte{}, cat...)
	tampered[len(tampered)-2] = ' '
	for name, c := range map[string]struct{ catalog, bundle []byte }{
		"tampered catalog":       {tampered, good},
		"bundle of another file": {cat, bootablestest.Sign(t, ca, bootablestest.PublishCert(), []byte("{}"))},
		"another workflow": {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) {
			c.Identity = strings.Replace(c.Identity, "publish.yml", "pr.yml", 1)
		}), cat)},
		"another branch": {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) {
			c.Identity = strings.Replace(c.Identity, "refs/heads/main", "refs/heads/evil", 1)
			c.SourceRef = "refs/heads/evil"
		}), cat)},
		"another repository": {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) {
			c.Identity = "https://github.com/evil/bootables/.github/workflows/publish.yml@refs/heads/main"
			c.Source = "https://github.com/evil/bootables"
		}), cat)},
		"called from another repository": {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) {
			c.Source = "https://github.com/evil/caller"
		}), cat)},
		"run ref left out": {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) { c.SourceRef = "" }), cat)},
		"another issuer":   {cat, bootablestest.Sign(t, ca, other(func(c *imagesigtest.Cert) { c.Issuer = "https://accounts.example" }), cat)},
		"another CA":       {cat, bootablestest.Sign(t, imagesigtest.NewCA(t), bootablestest.PublishCert(), cat)},
		"not a bundle":     {cat, []byte("{}")},
		"no bundle":        {cat, nil},
	} {
		err := bootables.Verify(c.catalog, c.bundle, checker.Roots, checker.Options)
		var ce *bootables.CatalogError
		if !errors.As(err, &ce) {
			t.Errorf("%s: %v", name, err)
		}
	}

	var se *bootables.SetupError
	if err := bootables.Verify(cat, good, nil, nil); !errors.As(err, &se) {
		t.Errorf("no trust root: %v", err)
	}
}

func TestFetch(t *testing.T) {
	site := bootablestest.NewSite(t, []byte("catalog"), []byte("bundle"))
	cat, bun, err := site.Fetcher("test-agent/1").Fetch(context.Background())
	if err != nil || string(cat) != "catalog" || string(bun) != "bundle" {
		t.Fatalf("%q %q %v", cat, bun, err)
	}
	if len(site.UserAgents) != 2 || site.UserAgents[0] != "test-agent/1" {
		t.Fatalf("user agents %v", site.UserAgents)
	}
	f := site.Fetcher("x")
	f.BundleURL += ".missing"
	var fe *bootables.FetchError
	if _, _, err := f.Fetch(context.Background()); !errors.As(err, &fe) {
		t.Fatalf("missing bundle: %v", err)
	}
	site.Catalog = make([]byte, 16<<20+1)
	var ce *bootables.CatalogError
	if _, _, err := site.Fetcher("x").Fetch(context.Background()); !errors.As(err, &ce) {
		t.Fatalf("huge catalog: %v", err)
	}
}

func TestDefaults(t *testing.T) {
	if bootables.CatalogURL != "https://tuna-os.github.io/bootables/v1/catalog.json" ||
		bootables.BundleURL != bootables.CatalogURL+".sigstore.json" ||
		bootables.Identity != "https://github.com/tuna-os/bootables/.github/workflows/publish.yml@refs/heads/main" {
		t.Fatal("the catalog address or its signer changed")
	}
}
