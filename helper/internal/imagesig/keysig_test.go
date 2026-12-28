package imagesig_test

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"encoding/pem"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/registry"
)

const keyPath = "/" + testRepo + "/refs/heads/main/cosign.pub"

func TestParseKeySigner(t *testing.T) {
	sum := strings.Repeat("ab", 32)
	s, err := imagesig.ParseKeySigner("ublue-os/bluefin@main:cosign.pub", strings.ToUpper(sum))
	if err != nil || s.String() != "ublue-os/bluefin" || s.Branch != "main" || s.Key == nil || s.Key.Path != "cosign.pub" || s.Key.SHA256 != sum {
		t.Fatalf("ParseKeySigner = %+v, %v", s, err)
	}
	if got := s.KeyURL(); got != "https://raw.githubusercontent.com/ublue-os/bluefin/refs/heads/main/cosign.pub" {
		t.Errorf("KeyURL = %s", got)
	}
	if got := s.Spec(); got != "ublue-os/bluefin@main:cosign.pub" {
		t.Errorf("Spec = %s", got)
	}
	if s, err := imagesig.ParseKeySigner("wayblueorg/wayblue@live:keys/cosign.pub", sum); err != nil || s.Branch != "live" || s.Key.Path != "keys/cosign.pub" {
		t.Errorf("a key in a folder on another branch: %+v, %v", s, err)
	}
	for _, spec := range []string{
		"", "ublue-os/bluefin", "ublue-os/bluefin:cosign.pub", "ublue-os/bluefin@main", "ublue-os/bluefin@main:",
		"ublue-os/bluefin@:cosign.pub", "ublue-os@main:cosign.pub", "a/b/c@main:cosign.pub",
		"a/b@main:../cosign.pub", "a/b@main:x/../cosign.pub", "a/b@main:/cosign.pub", "a/b@main:x//cosign.pub",
		"a/b@main:./cosign.pub", "a/b@main:cosign.pub?x=1", "a/b@main:cosign.pub#x", "a/b@main:https://evil.test/k",
		"a/b@main:%2e%2e/k", "a/b@main:k y", "a/b@ma..in:k", "a/b@x/y:k", "https://github.com/a/b@main:k",
	} {
		if _, err := imagesig.ParseKeySigner(spec, sum); err == nil {
			t.Errorf("ParseKeySigner(%q) accepted", spec)
		}
	}
	for _, h := range []string{"", "abc", strings.Repeat("g", 64), strings.Repeat("a", 63), "sha256:" + sum} {
		if _, err := imagesig.ParseKeySigner("a/b@main:cosign.pub", h); err == nil {
			t.Errorf("hash %q accepted", h)
		}
	}
}

// A keyless signer that names a branch accepts runs of that branch only.
func TestKeylessNamedBranch(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	testing_ := imagesigtest.GoodCert()
	testing_.Identity = strings.Replace(testing_.Identity, "refs/heads/main", "refs/heads/testing", 1)
	testing_.SourceRef = "refs/heads/testing"
	sig := ca.Signature(t, testing_, d)
	if err := ca.Checker().VerifyBundle(sig, d, mustSigner(t, testRepo+"@testing")); err != nil {
		t.Fatalf("run on the named branch: %v", err)
	}
	for _, other := range []string{testRepo, testRepo + "@main", testRepo + "@test", testRepo + "@testing2"} {
		if err := ca.Checker().VerifyBundle(sig, d, mustSigner(t, other)); err == nil {
			t.Errorf("run on testing, signer %s: accepted", other)
		}
	}
	// The workflow file on the named branch, the run on another: refused.
	mixed := testing_
	mixed.SourceRef = "refs/heads/main"
	if err := ca.Checker().VerifyBundle(ca.Signature(t, mixed, d), d, mustSigner(t, testRepo+"@testing")); err == nil {
		t.Error("run on main with a workflow on testing: accepted")
	}
	if err := ca.Checker().VerifyBundle(ca.Signature(t, imagesigtest.GoodCert(), d), d, mustSigner(t, testRepo+"@testing")); err == nil {
		t.Error("run on main, signer @testing: accepted")
	}
}

type keyFixture struct {
	ca   *imagesigtest.CA
	key  *imagesigtest.KeyPair
	reg  *imagesigtest.Registry
	keys *imagesigtest.KeyServer
	cl   *registry.Client
	host string
	base string
}

func newKeyFixture(t *testing.T, challenge string) *keyFixture {
	t.Helper()
	f := &keyFixture{ca: imagesigtest.NewCA(t), key: imagesigtest.NewKeyPair(t), reg: imagesigtest.NewRegistry(), host: "ghcr.io"}
	if challenge != "" {
		f.reg.Challenge, f.host = challenge, challenge
	}
	f.keys = &imagesigtest.KeyServer{Files: map[string][]byte{keyPath: f.key.PEM(t)}}
	ks := httptest.NewServer(f.keys)
	t.Cleanup(ks.Close)
	f.base = ks.URL
	f.cl = serve(t, f.reg)
	return f
}

func (f *keyFixture) checker() *imagesig.Checker {
	c := f.ca.Checker()
	c.KeyBase = f.base
	return c
}

func (f *keyFixture) signer(t *testing.T) imagesig.Signer {
	t.Helper()
	s, err := imagesig.ParseKeySigner(testRepo+"@main:cosign.pub", f.key.SHA256(t))
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func (f *keyFixture) image() string { return f.host + "/" + testRepo }

// signClassic attaches a classic cosign signature by key of payload to
// subject.
func (f *keyFixture) signClassic(t *testing.T, key *imagesigtest.KeyPair, subject string, payload []byte) {
	f.reg.AttachClassic(subject, payload, key.Sign(t, payload))
}

func (f *keyFixture) resolve(t *testing.T, tag string, s imagesig.Signer) (*imagesig.Resolved, error) {
	return f.checker().Resolve(context.Background(), f.cl, f.image()+":"+tag, s)
}

func TestResolveKeySigned(t *testing.T) {
	for _, host := range []string{"", "quay.io"} {
		t.Run("host "+host, func(t *testing.T) {
			f := newKeyFixture(t, host)
			s := f.signer(t)

			single := f.reg.PushImage("latest")
			if _, err := f.resolve(t, "latest", s); !errors.Is(err, imagesig.ErrNoSignature) {
				t.Fatalf("unsigned: %v, want ErrNoSignature", err)
			}
			f.signClassic(t, f.key, single, imagesigtest.Payload(f.image(), single))
			r, err := f.resolve(t, "latest", s)
			if err != nil || r.SignedDigest != single || r.PlatformDigest != single || r.Host != f.host || r.Image != f.image()+":latest" {
				t.Fatalf("signed single manifest: %+v %v", r, err)
			}
			if r.Signer.Key == nil || r.Signer.Key.Path != "cosign.pub" {
				t.Fatalf("resolved signer: %+v", r.Signer)
			}

			// An index signed as a whole, with a tag in the reference.
			idx, amd := f.reg.PushIndex("multi")
			f.signClassic(t, f.key, idx, imagesigtest.Payload(f.image()+":multi", idx))
			r, err = f.resolve(t, "multi", s)
			if err != nil || r.SignedDigest != idx || r.PlatformDigest != amd || r.IndexDigest != idx {
				t.Fatalf("signed index: %+v %v", r, err)
			}

			// An index whose amd64 entry alone is signed.
			idx2, amd2 := f.reg.PushIndex("perplatform")
			f.signClassic(t, f.key, amd2, imagesigtest.Payload(f.image(), amd2))
			r, err = f.resolve(t, "perplatform", s)
			if err != nil || r.SignedDigest != amd2 || r.PlatformDigest != amd2 || r.IndexDigest != idx2 {
				t.Fatalf("signed entry: %+v %v", r, err)
			}
		})
	}
}

// wrongSigner is an error that is a signature problem: not a fetch, setup
// or key fault, and not "unsigned".
func wrongSigner(err error) bool {
	var fe *imagesig.FetchError
	var se *imagesig.SetupError
	var ke *imagesig.KeyError
	var me *imagesig.MalformedError
	if errors.As(err, &me) {
		return false
	}
	return err != nil && !errors.Is(err, imagesig.ErrNoSignature) && !errors.As(err, &fe) && !errors.As(err, &se) && !errors.As(err, &ke)
}

func keyReason(err error) string {
	var ke *imagesig.KeyError
	if errors.As(err, &ke) {
		return ke.Reason
	}
	return ""
}

func TestResolveKeySignedRefuses(t *testing.T) {
	f := newKeyFixture(t, "")
	d := f.reg.PushImage("latest")
	other := imagesigtest.NewKeyPair(t)

	// Another key signed the image.
	f.signClassic(t, other, d, imagesigtest.Payload(f.image(), d))
	if _, err := f.resolve(t, "latest", f.signer(t)); !wrongSigner(err) {
		t.Fatalf("signed by another key: %v", err)
	}

	// The right key signed another digest, or another repository's image.
	f.signClassic(t, f.key, d, imagesigtest.Payload(f.image(), imageDigest("other image")))
	f.signClassic(t, f.key, d, imagesigtest.Payload("ghcr.io/someone/else", d))
	f.signClassic(t, f.key, d, imagesigtest.Payload("quay.io/"+testRepo, d))
	f.signClassic(t, f.key, d, imagesigtest.Payload(f.image()+"-evil", d))
	// A payload that is not an image signature.
	notImage := []byte(strings.Replace(string(imagesigtest.Payload(f.image(), d)), "cosign container image signature", "something else", 1))
	f.signClassic(t, f.key, d, notImage)
	// A good payload with a signature over another payload.
	f.reg.AttachClassic(d, imagesigtest.Payload(f.image(), d), f.key.Sign(t, []byte("other")))
	// A keyless signature of the repository's main branch does not count
	// for a key signer.
	f.reg.Attach(d, f.ca.Signature(t, imagesigtest.GoodCert(), d))
	if _, err := f.resolve(t, "latest", f.signer(t)); !wrongSigner(err) {
		t.Fatalf("no good key signature: %v", err)
	}

	// The key file differs from the pinned hash.
	s := f.signer(t)
	s.Key.SHA256 = other.SHA256(t)
	if _, err := f.resolve(t, "latest", s); keyReason(err) != imagesig.KeyChanged {
		t.Fatalf("pinned hash of another key: %v", err)
	}

	// The signer names another repository: its own key and hash are
	// consistent, but that key did not sign the image.
	third := imagesigtest.NewKeyPair(t)
	f.keys.Files["/someone/else/refs/heads/main/cosign.pub"] = third.PEM(t)
	s, err := imagesig.ParseKeySigner("someone/else@main:cosign.pub", third.SHA256(t))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.resolve(t, "latest", s); !wrongSigner(err) {
		t.Fatalf("key of another repository: %v", err)
	}
	// The right hash, read from another repository: refused before the
	// image is read.
	s, _ = imagesig.ParseKeySigner("someone/else@main:cosign.pub", f.key.SHA256(t))
	if _, err := f.resolve(t, "latest", s); keyReason(err) != imagesig.KeyChanged {
		t.Fatalf("pinned hash with another repository's key file: %v", err)
	}

	// No key file at the path or on the branch.
	for _, spec := range []string{testRepo + "@main:other.pub", testRepo + "@live:cosign.pub"} {
		s, _ = imagesig.ParseKeySigner(spec, f.key.SHA256(t))
		if _, err := f.resolve(t, "latest", s); keyReason(err) != imagesig.KeyMissing {
			t.Fatalf("%s: %v", spec, err)
		}
	}

	// A payload that cannot be read is malformed data, not another signer.
	f.signClassic(t, other, d, []byte("not json"))
	var me *imagesig.MalformedError
	if _, err := f.resolve(t, "latest", f.signer(t)); !errors.As(err, &me) {
		t.Fatalf("payload not JSON: %v, want a MalformedError", err)
	}

	// Now the right signature: accepted next to all the bad ones.
	f.signClassic(t, f.key, d, imagesigtest.Payload(f.image(), d))
	if _, err := f.resolve(t, "latest", f.signer(t)); err != nil {
		t.Fatalf("good signature among bad ones: %v", err)
	}
}

func TestResolveKeyBundle(t *testing.T) {
	f := newKeyFixture(t, "")
	d := f.reg.PushImage("latest")
	f.reg.Attach(d, imagesigtest.NewKeyPair(t).MessageBundle(t, d))
	f.reg.Attach(d, f.key.MessageBundle(t, imageDigest("other image")))
	if _, err := f.resolve(t, "latest", f.signer(t)); !wrongSigner(err) {
		t.Fatalf("bundles by another key or of another digest: %v", err)
	}
	f.reg.Attach(d, f.key.MessageBundle(t, d))
	if _, err := f.resolve(t, "latest", f.signer(t)); err != nil {
		t.Fatalf("cosign 3 key bundle: %v", err)
	}
	// A key bundle does not pass for a keyless signer.
	g := newKeyFixture(t, "")
	d = g.reg.PushImage("latest")
	g.reg.Attach(d, g.key.MessageBundle(t, d))
	if _, err := g.resolve(t, "latest", mustSigner(t, testRepo)); !wrongSigner(err) {
		t.Fatalf("key bundle, keyless signer: %v", err)
	}
}

func TestLoadKeyRefusesKeysItCannotUse(t *testing.T) {
	p384, err := ecdsa.GenerateKey(elliptic.P384(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	der, _ := x509.MarshalPKIXPublicKey(&p384.PublicKey)
	good := imagesigtest.NewKeyPair(t).PEM(t)
	for name, file := range map[string][]byte{
		"P-384 key":       pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}),
		"not PEM":         []byte("hello"),
		"private key":     pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: []byte{1}}),
		"two keys":        append(append([]byte(nil), good...), good...),
		"bad DER":         pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: []byte{1, 2, 3}}),
		"text after key":  append(append([]byte(nil), good...), "x"...),
		"key then a line": append(append([]byte(nil), good...), "\n\n"...), // accepted below
	} {
		srv := httptest.NewServer(&imagesigtest.KeyServer{Files: map[string][]byte{keyPath: file}})
		sum := sha256.Sum256(file)
		s, err := imagesig.ParseKeySigner(testRepo+"@main:cosign.pub", hex.EncodeToString(sum[:]))
		if err != nil {
			t.Fatal(err)
		}
		_, err = imagesig.LoadKey(context.Background(), nil, srv.URL, s)
		srv.Close()
		if name == "key then a line" {
			if err != nil {
				t.Errorf("%s: %v", name, err)
			}
			continue
		}
		if keyReason(err) != imagesig.KeyUnusable {
			t.Errorf("%s: %v, want %s", name, err, imagesig.KeyUnusable)
		}
	}
}

func TestLoadKeyFollowsNoRedirect(t *testing.T) {
	key := imagesigtest.NewKeyPair(t)
	target := httptest.NewServer(&imagesigtest.KeyServer{Files: map[string][]byte{keyPath: key.PEM(t)}})
	defer target.Close()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL+r.URL.Path, http.StatusFound)
	}))
	defer srv.Close()
	s, _ := imagesig.ParseKeySigner(testRepo+"@main:cosign.pub", key.SHA256(t))
	_, err := imagesig.LoadKey(context.Background(), nil, srv.URL, s)
	var fe *imagesig.FetchError
	if !errors.As(err, &fe) {
		t.Fatalf("redirect: %v, want a FetchError", err)
	}
}

func TestLoadKeyLimitsTheSize(t *testing.T) {
	big := []byte(strings.Repeat("a", 1<<20))
	srv := httptest.NewServer(&imagesigtest.KeyServer{Files: map[string][]byte{keyPath: big}})
	defer srv.Close()
	sum := sha256.Sum256(big)
	s, _ := imagesig.ParseKeySigner(testRepo+"@main:cosign.pub", hex.EncodeToString(sum[:]))
	if _, err := imagesig.LoadKey(context.Background(), nil, srv.URL, s); err == nil {
		t.Fatal("a 1 MiB key file: accepted")
	}
}

// A key signer whose key was not loaded is a setup fault, never a pass.
func TestVerifyNeedsALoadedKey(t *testing.T) {
	f := newKeyFixture(t, "")
	d := f.reg.PushImage("latest")
	f.signClassic(t, f.key, d, imagesigtest.Payload(f.image(), d))
	var se *imagesig.SetupError
	if err := f.checker().Verify(context.Background(), f.cl, "ghcr.io", testRepo, d, f.signer(t)); !errors.As(err, &se) {
		t.Fatalf("unloaded key: %v, want a SetupError", err)
	}
}

// The fake quay.io refuses every request without its token, so a pass
// proves that the client followed the challenge.
func TestQuayChallengeIsNeeded(t *testing.T) {
	reg := imagesigtest.NewRegistry()
	reg.Challenge = "quay.io"
	reg.PushImage("latest")
	srv := httptest.NewServer(reg)
	defer srv.Close()
	resp, err := http.Get(srv.URL + "/v2/" + testRepo + "/manifests/latest")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized || !strings.Contains(resp.Header.Get("WWW-Authenticate"), "realm=") {
		t.Fatalf("fake quay.io without a token: %d %v", resp.StatusCode, resp.Header)
	}
	if _, _, err := registry.New(srv.URL).Manifest(context.Background(), testRepo, "latest"); err != nil {
		t.Fatalf("client through the challenge: %v", err)
	}
}
