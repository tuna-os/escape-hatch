package imagesig_test

import (
	"context"
	"encoding/json"
	"errors"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/registry"
)

const testRepo = imagesigtest.Repo

func mustSigner(t *testing.T, s string) imagesig.Signer {
	t.Helper()
	sg, err := imagesig.ParseSigner(s)
	if err != nil {
		t.Fatal(err)
	}
	return sg
}

func imageDigest(s string) string { return imagesigtest.Digest([]byte(s)) }

func TestVerifyBundleAcceptsTheNamedRepository(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	good := imagesigtest.GoodCert()
	for name, b := range map[string][]byte{
		"cosign 3 statement": ca.Signature(t, good, d),
		"message signature":  ca.MessageBundle(t, good, d),
	} {
		for _, who := range []string{testRepo, "Hanthor/BST-Template-Test", "https://github.com/" + testRepo} {
			if err := ca.Checker().VerifyBundle(b, d, mustSigner(t, who)); err != nil {
				t.Errorf("%s, signer %s: %v", name, who, err)
			}
		}
	}
}

func TestVerifyBundleRefuses(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	with := func(mod func(*imagesigtest.Cert)) imagesigtest.Cert {
		c := imagesigtest.GoodCert()
		mod(&c)
		return c
	}
	good := imagesigtest.GoodCert()
	cases := map[string][]byte{
		// The user named a repository; a different one signed.
		"another repository's workflow": ca.Signature(t, imagesigtest.CertFor("someone/else"), d),
		// A reusable workflow in the named repository, called from a run
		// of another repository.
		"run of another repository":               ca.Signature(t, with(func(c *imagesigtest.Cert) { c.Source = "https://github.com/someone/else" }), d),
		"certificate without a source repository": ca.Signature(t, with(func(c *imagesigtest.Cert) { c.Source = "" }), d),
		"workflow on another branch": ca.Signature(t, with(func(c *imagesigtest.Cert) {
			c.Identity = strings.Replace(c.Identity, "refs/heads/main", "refs/heads/dev", 1)
			c.SourceRef = "refs/heads/dev"
		}), d),
		"run on another branch": ca.Signature(t, with(func(c *imagesigtest.Cert) { c.SourceRef = "refs/heads/dev" }), d),
		"workflow outside .github/workflows": ca.Signature(t, with(func(c *imagesigtest.Cert) {
			c.Identity = "https://github.com/" + testRepo + "/build.yml@refs/heads/main"
		}), d),
		"another OIDC issuer": ca.Signature(t, with(func(c *imagesigtest.Cert) { c.Issuer = "https://accounts.google.com" }), d),
		"another digest":      ca.Signature(t, good, imageDigest("other image")),
		"another attestation": ca.DSSEBundle(t, good, d, "https://slsa.dev/provenance/v1"),
		"another message":     ca.MessageBundle(t, good, imageDigest("other image")),
		"not a bundle":        []byte(`{"hello":"world"}`),
	}
	for name, b := range cases {
		if err := ca.Checker().VerifyBundle(b, d, mustSigner(t, testRepo)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	sig := ca.Signature(t, good, d)
	if err := ca.Checker().VerifyBundle(sig, d, mustSigner(t, "hanthor/bst-template")); err == nil {
		t.Error("a repository whose name is a prefix of the signer's: accepted")
	}
	if err := (&imagesig.Checker{}).VerifyBundle(sig, d, mustSigner(t, testRepo)); err == nil {
		t.Error("no trust root: accepted")
	}
	// A bundle from another CA.
	if err := imagesigtest.NewCA(t).Checker().VerifyBundle(sig, d, mustSigner(t, testRepo)); err == nil {
		t.Error("a certificate from an untrusted CA: accepted")
	}
}

func TestParseSigner(t *testing.T) {
	for in, want := range map[string][2]string{
		"hanthor/bst-template-test":                    {"hanthor/bst-template-test", "main"},
		" github.com/tuna-os/escape-hatch/ ":           {"tuna-os/escape-hatch", "main"},
		"https://github.com/projectbluefin/dakota.git": {"projectbluefin/dakota.git", "main"},
		"projectbluefin/dakota@testing":                {"projectbluefin/dakota", "testing"},
		"github.com/a/b@release-1.2_x":                 {"a/b", "release-1.2_x"},
	} {
		got, err := imagesig.ParseSigner(in)
		if err != nil || got.String() != want[0] || got.Branch != want[1] || got.Key != nil {
			t.Errorf("ParseSigner(%q) = %+v, %v; want %q", in, got, err, want)
		}
	}
	for _, in := range []string{"", "hanthor", "hanthor/", "/repo", "a/b/c", "own er/repo", "owner/..", "-owner/repo", "a--b/repo", "owner/re po", "owner/repo$", "https://gitlab.com/a/b",
		"a/b@", "a/b@x/y", "a/b@..", "a/b@a..b", "a/b@-x", "a/b@.x", "a/b@x.", "a/b@x.lock", "a/b@x y", "a/b@x@y", "a/b@x:cosign.pub", "a/b@x?y"} {
		if _, err := imagesig.ParseSigner(in); err == nil {
			t.Errorf("ParseSigner(%q) accepted", in)
		}
	}
}

func TestIdentityRegexpQuotesTheName(t *testing.T) {
	if re := mustSigner(t, "a/b.c").IdentityRegexp(); !strings.Contains(re, `b\.c`) {
		t.Fatalf("%s does not quote the repository name", re)
	}
}

func TestParseRef(t *testing.T) {
	for in, want := range map[string][3]string{
		"ghcr.io/hanthor/bst-template-test":          {"ghcr.io", testRepo, "latest"},
		"ghcr.io/hanthor/bst-template-test:20261213": {"ghcr.io", testRepo, "20261213"},
		" docker://ghcr.io/a/b/c:v1.2 ":              {"ghcr.io", "a/b/c", "v1.2"},
		"quay.io/almalinuxorg/atomic-desktop-gnome":  {"quay.io", "almalinuxorg/atomic-desktop-gnome", "latest"},
	} {
		host, repo, tag, err := imagesig.ParseRef(in)
		if err != nil || host != want[0] || repo != want[1] || tag != want[2] {
			t.Errorf("ParseRef(%q) = %q %q %q %v", in, host, repo, tag, err)
		}
	}
	for _, in := range []string{"", "hanthor/x:latest", "docker.io/library/fedora:43", "ghcr.io/x:latest", "quay.io.evil.test/a/b:t", "registry.example/ghcr.io/a/b:t",
		"ghcr.io/a/b@sha256:" + strings.Repeat("0", 64), "ghcr.io/A/b:latest", "ghcr.io/a/b:", "ghcr.io/a//b:t", "ghcr.io/a/b:t?x"} {
		if _, _, _, err := imagesig.ParseRef(in); err == nil {
			t.Errorf("ParseRef(%q) accepted", in)
		}
	}
}

func TestDefaultSigner(t *testing.T) {
	for _, in := range []string{"ghcr.io/hanthor/bst-template-test", "docker://ghcr.io/hanthor/bst-template-test:v1"} {
		got, err := imagesig.DefaultSigner(in)
		if err != nil || got.Spec() != testRepo || got.Branch != "main" || got.Key != nil {
			t.Errorf("DefaultSigner(%q) = %+v, %v", in, got, err)
		}
	}
	for _, in := range []string{"", "docker.io/a/b:t", "quay.io/a/b:t", "ghcr.io/a/b/c:t", "ghcr.io/a_b/c:t", "ghcr.io/a/..:t"} {
		if got, err := imagesig.DefaultSigner(in); err == nil {
			t.Errorf("DefaultSigner(%q) = %+v, want none", in, got)
		}
	}
}

func serve(t *testing.T, reg *imagesigtest.Registry) *registry.Client {
	t.Helper()
	srv := httptest.NewServer(reg)
	t.Cleanup(srv.Close)
	return registry.New(srv.URL)
}

func TestVerifyFetchesFromTheRegistry(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	reg := imagesigtest.NewRegistry()
	cl := serve(t, reg)
	ctx := context.Background()
	signer := mustSigner(t, testRepo)

	if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, d, signer); !errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("unsigned image: %v, want ErrNoSignature", err)
	}
	// Signed by someone else only: refused, and not reported as unsigned.
	reg.Attach(d, ca.Signature(t, imagesigtest.CertFor("someone/else"), d))
	if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, d, signer); err == nil || errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("image signed by another repository: %v", err)
	}
	// A good signature next to the foreign one: accepted.
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, d, signer); err != nil {
		t.Fatalf("signed image: %v", err)
	}
	if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, imageDigest("other"), signer); !errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("other image: %v, want ErrNoSignature", err)
	}
}

func TestFetchBundlesSkipsTamperedBlobs(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	reg := imagesigtest.NewRegistry()
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	for k, b := range reg.Blobs {
		reg.Blobs[k] = append(append([]byte(nil), b[:len(b)-1]...), ' ')
	}
	got, err := imagesig.FetchBundles(context.Background(), serve(t, reg), testRepo, d)
	if err != nil || len(got) != 0 {
		t.Fatalf("tampered blob: %d bundles, %v", len(got), err)
	}
}

func TestFetchBundlesReportsAMissingBlob(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	reg := imagesigtest.NewRegistry()
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	for k := range reg.Blobs {
		delete(reg.Blobs, k) // as when the blob host cannot be reached
	}
	_, err := imagesig.FetchBundles(context.Background(), serve(t, reg), testRepo, d)
	var fe *imagesig.FetchError
	if !errors.As(err, &fe) {
		t.Fatalf("missing blob: %v, want a FetchError", err)
	}
}

func TestResolvePinsTheCheckedDigest(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	reg := imagesigtest.NewRegistry()
	cl := serve(t, reg)
	ctx := context.Background()
	signer := mustSigner(t, testRepo)
	ref := "ghcr.io/" + testRepo + ":latest"

	single := reg.PushImage("latest")
	if _, err := ca.Checker().Resolve(ctx, cl, ref, signer); !errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("unsigned: %v", err)
	}
	reg.Attach(single, ca.Signature(t, imagesigtest.GoodCert(), single))
	r, err := ca.Checker().Resolve(ctx, cl, ref, signer)
	if err != nil || r.PlatformDigest != single || r.SignedDigest != single || r.IndexDigest != "" || r.Image != ref {
		t.Fatalf("single manifest: %+v %v", r, err)
	}
	if _, err := ca.Checker().Resolve(ctx, cl, ref, mustSigner(t, "someone/else")); err == nil || errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("wrong signer: %v", err)
	}

	// An index signed as a whole.
	idx, amd := reg.PushIndex("multi")
	multi := "ghcr.io/" + testRepo + ":multi"
	reg.Attach(idx, ca.Signature(t, imagesigtest.GoodCert(), idx))
	r, err = ca.Checker().Resolve(ctx, cl, multi, signer)
	if err != nil || r.IndexDigest != idx || r.PlatformDigest != amd || r.SignedDigest != idx {
		t.Fatalf("signed index: %+v %v", r, err)
	}

	// An index whose amd64 entry alone is signed.
	idx2, amd2 := reg.PushIndex("perplatform")
	reg.Attach(amd2, ca.Signature(t, imagesigtest.GoodCert(), amd2))
	r, err = ca.Checker().Resolve(ctx, cl, "ghcr.io/"+testRepo+":perplatform", signer)
	if err != nil || r.IndexDigest != idx2 || r.PlatformDigest != amd2 || r.SignedDigest != amd2 {
		t.Fatalf("signed entry: %+v %v", r, err)
	}

	// Not found is a fetch error, not a signature problem.
	_, err = ca.Checker().Resolve(ctx, cl, "ghcr.io/"+testRepo+":missing", signer)
	var fe *imagesig.FetchError
	if !errors.As(err, &fe) || !registry.IsNotFound(err) {
		t.Fatalf("missing tag: %v", err)
	}
}

// A fault that is not about the signer is never reported as a wrong signer.
func TestFaultsAreNotWrongSigners(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	ctx := context.Background()
	signer := mustSigner(t, testRepo)

	// The registry serves something that is not a referrers index.
	reg := imagesigtest.NewRegistry()
	reg.Manifests[strings.Replace(d, ":", "-", 1)] = []byte("not json")
	var fe *imagesig.FetchError
	if err := ca.Checker().Verify(ctx, serve(t, reg), "ghcr.io", testRepo, d, signer); !errors.As(err, &fe) {
		t.Fatalf("broken referrers index: %v, want a FetchError", err)
	}

	// The helper has no trust root: a setup fault, even with bundles present.
	reg = imagesigtest.NewRegistry()
	reg.Attach(d, ca.Signature(t, imagesigtest.CertFor("someone/else"), d))
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	var se *imagesig.SetupError
	if err := (&imagesig.Checker{}).Verify(ctx, serve(t, reg), "ghcr.io", testRepo, d, signer); !errors.As(err, &se) {
		t.Fatalf("no trust root: %v, want a SetupError", err)
	}
	if err := (&imagesig.Checker{}).VerifyBundle(ca.Signature(t, imagesigtest.GoodCert(), d), d, signer); !errors.As(err, &se) {
		t.Fatalf("no trust root, one bundle: %v, want a SetupError", err)
	}
}

// malformedBundles are blobs a registry can serve as a signature bundle
// that cannot be read as one.
func malformedBundles(t *testing.T, ca *imagesigtest.CA, digest string) map[string][]byte {
	t.Helper()
	edit := func(f func(b map[string]any)) []byte {
		var b map[string]any
		if err := json.Unmarshal(ca.MessageBundle(t, imagesigtest.GoodCert(), digest), &b); err != nil {
			t.Fatal(err)
		}
		f(b)
		out, _ := json.Marshal(b)
		return out
	}
	return map[string][]byte{
		"not JSON":        []byte("<html>gateway error</html>"),
		"no content":      []byte("{}"),
		"broken envelope": []byte(`{"dsseEnvelope":{"payload":"***"}}`),
		"no certificate":  edit(func(b map[string]any) { delete(b, "verificationMaterial") }),
		"broken certificate": edit(func(b map[string]any) {
			b["verificationMaterial"] = map[string]any{"certificate": map[string]any{"rawBytes": "AAAA"}}
		}),
	}
}

// A bundle that cannot be read says nothing about who signed the image: it
// is neither a wrong signer nor a missing signature. It also hides no good
// signature.
func TestMalformedBundles(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	ctx := context.Background()
	key := imagesigtest.NewKeyPair(t)
	keys := httptest.NewServer(&imagesigtest.KeyServer{Files: map[string][]byte{keyPath: key.PEM(t)}})
	t.Cleanup(keys.Close)
	keySigner, err := imagesig.ParseKeySigner(testRepo+"@main:cosign.pub", key.SHA256(t))
	if err != nil {
		t.Fatal(err)
	}
	if keySigner, err = imagesig.LoadKey(ctx, nil, keys.URL, keySigner); err != nil {
		t.Fatal(err)
	}
	signer := mustSigner(t, testRepo)
	for name, raw := range malformedBundles(t, ca, imageDigest("image")) {
		t.Run(name, func(t *testing.T) {
			reg := imagesigtest.NewRegistry()
			cl := serve(t, reg)
			idx, amd := reg.PushIndex("latest")
			reg.Attach(idx, raw)
			var me *imagesig.MalformedError
			for _, s := range []imagesig.Signer{signer, keySigner} {
				if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, idx, s); !errors.As(err, &me) {
					t.Errorf("%s: %v, want a MalformedError", s.Spec(), err)
				}
			}
			ref := "ghcr.io/" + testRepo + ":latest"
			if _, err := ca.Checker().Resolve(ctx, cl, ref, signer); !errors.As(err, &me) {
				t.Errorf("resolve: %v, want a MalformedError", err)
			}
			// The platform manifest is signed: the index's bundle does not hide it.
			reg.Attach(amd, ca.Signature(t, imagesigtest.GoodCert(), amd))
			if r, err := ca.Checker().Resolve(ctx, cl, ref, signer); err != nil || r.SignedDigest != amd {
				t.Errorf("signed platform manifest: %+v %v", r, err)
			}
			// A good bundle after the malformed one.
			reg.Attach(idx, ca.Signature(t, imagesigtest.GoodCert(), idx))
			if err := ca.Checker().Verify(ctx, cl, "ghcr.io", testRepo, idx, signer); err != nil {
				t.Errorf("good bundle beside a malformed one: %v", err)
			}
		})
	}
}

func TestResolveRefusesANestedIndex(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	reg := imagesigtest.NewRegistry()
	// The amd64 entry of :multi is itself an index.
	inner, _ := reg.PushIndex("inner")
	outer, _ := json.Marshal(map[string]any{
		"schemaVersion": 2,
		"mediaType":     "application/vnd.oci.image.index.v1+json",
		"manifests": []map[string]any{{
			"mediaType": "application/vnd.oci.image.index.v1+json", "digest": inner, "size": len(reg.Manifests[inner]),
			"platform": map[string]string{"architecture": "amd64", "os": "linux"},
		}},
	})
	reg.Manifests[imagesigtest.Digest(outer)], reg.Manifests["multi"] = outer, outer
	_, err := ca.Checker().Resolve(context.Background(), serve(t, reg), "ghcr.io/"+testRepo+":multi", mustSigner(t, testRepo))
	if !errors.Is(err, registry.PlatformNotFound) {
		t.Fatalf("nested index: %v, want PlatformNotFound", err)
	}
}
