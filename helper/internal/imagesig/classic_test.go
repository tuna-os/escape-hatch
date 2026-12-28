package imagesig_test

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/engine"
	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
)

// Keyless signatures in the classic sha256-<hex>.sig tag
// (tuna-os/escape-hatch#254).

func onBranch(ct imagesigtest.Cert, branch string) imagesigtest.Cert {
	ct.Identity = strings.Replace(ct.Identity, "refs/heads/main", "refs/heads/"+branch, 1)
	ct.SourceRef = "refs/heads/" + branch
	return ct
}

func TestVerifyReadsClassicKeylessSignatures(t *testing.T) {
	ca := imagesigtest.NewCA(t)
	d := imageDigest("image")
	image := "ghcr.io/" + testRepo
	ctx := context.Background()
	attach := func(reg *imagesigtest.Registry, ct imagesigtest.Cert, image, digest string) {
		payload, sig, cert := ca.ClassicKeyless(t, ct, image, digest)
		reg.AttachClassicKeyless(d, payload, sig, cert)
	}
	verify := func(reg *imagesigtest.Registry, signer string) error {
		return ca.Checker().Verify(ctx, serve(t, reg), "ghcr.io", testRepo, d, mustSigner(t, signer))
	}

	// No signature in either form.
	if err := verify(imagesigtest.NewRegistry(), testRepo); !errors.Is(err, imagesig.ErrNoSignature) {
		t.Fatalf("unsigned image: %v, want ErrNoSignature", err)
	}

	good := imagesigtest.NewRegistry()
	attach(good, imagesigtest.GoodCert(), image, d)
	if err := verify(good, testRepo); err != nil {
		t.Fatalf("classic keyless signature: %v", err)
	}

	testingReg := imagesigtest.NewRegistry()
	attach(testingReg, onBranch(imagesigtest.GoodCert(), "testing"), image, d)
	if err := verify(testingReg, testRepo+"@testing"); err != nil {
		t.Fatalf("classic keyless signature on testing: %v", err)
	}

	for name, c := range map[string]struct {
		reg    func() *imagesigtest.Registry
		signer string
	}{
		"another repository": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			attach(r, imagesigtest.CertFor("someone/else"), image, d)
			return r
		}, testRepo},
		"run on testing, signer on main": {func() *imagesigtest.Registry { return testingReg }, testRepo},
		"run on main, signer on testing": {func() *imagesigtest.Registry { return good }, testRepo + "@testing"},
		"another issuer": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			ct := imagesigtest.GoodCert()
			ct.Issuer = "https://accounts.example.com"
			attach(r, ct, image, d)
			return r
		}, testRepo},
		"a run of another repository": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			ct := imagesigtest.GoodCert()
			ct.Source = "https://github.com/someone/else"
			attach(r, ct, image, d)
			return r
		}, testRepo},
		"payload of another digest": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			attach(r, imagesigtest.GoodCert(), image, imageDigest("other"))
			return r
		}, testRepo},
		"payload of another image": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			attach(r, imagesigtest.GoodCert(), "ghcr.io/someone/else", d)
			return r
		}, testRepo},
		"signature without a certificate": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			payload, sig, _ := ca.ClassicKeyless(t, imagesigtest.GoodCert(), image, d)
			r.AttachClassic(d, payload, sig)
			return r
		}, testRepo},
		"certificate of another key": {func() *imagesigtest.Registry {
			r := imagesigtest.NewRegistry()
			payload, sig, _ := ca.ClassicKeyless(t, imagesigtest.GoodCert(), image, d)
			_, _, cert := ca.ClassicKeyless(t, imagesigtest.GoodCert(), image, d)
			r.AttachClassicKeyless(d, payload, sig, cert)
			return r
		}, testRepo},
	} {
		err := verify(c.reg(), c.signer)
		t.Logf("%s: %v", name, err)
		if !wrongSigner(err) {
			t.Errorf("%s: %v, want a wrong signer", name, err)
		}
	}

	// A classic keyless signature does not pass for a key signer.
	f := newKeyFixture(t, "")
	payload, sig, cert := f.ca.ClassicKeyless(t, imagesigtest.GoodCert(), f.image(), d)
	f.reg.AttachClassicKeyless(d, payload, sig, cert)
	s, err := imagesig.LoadKey(ctx, nil, f.base, f.signer(t))
	if err != nil {
		t.Fatal(err)
	}
	if err := f.checker().Verify(ctx, f.cl, "ghcr.io", testRepo, d, s); !wrongSigner(err) {
		t.Errorf("keyless classic signature, key signer: %v, want a wrong signer", err)
	}

	// No trust root: a setup fault, not a wrong signer.
	var se *imagesig.SetupError
	if err := (&imagesig.Checker{}).Verify(ctx, serve(t, good), "ghcr.io", testRepo, d, mustSigner(t, testRepo)); !errors.As(err, &se) {
		t.Errorf("no trust root: %v, want a SetupError", err)
	}
}

// dakota is a real classic keyless signature, recorded from the registry:
// ghcr.io/projectbluefin/dakota, signed by publish.yml on testing.
type dakota struct {
	Image, Digest          string
	Payload                []byte
	Signature, Certificate string
	RekorBundle            string
}

func loadDakota(t *testing.T) dakota {
	t.Helper()
	raw, err := os.ReadFile("testdata/dakota-classic.json")
	if err != nil {
		t.Fatal(err)
	}
	var d dakota
	if err := json.Unmarshal(raw, &d); err != nil {
		t.Fatal(err)
	}
	return d
}

func (d dakota) sig(t *testing.T) imagesig.ClassicSignature {
	t.Helper()
	sig, err := base64.StdEncoding.DecodeString(d.Signature)
	if err != nil {
		t.Fatal(err)
	}
	return imagesig.ClassicSignature{Payload: d.Payload, Signature: sig, Certificate: []byte(d.Certificate), RekorBundle: []byte(d.RekorBundle)}
}

// The recorded signature against the helper's own trust root and default
// strictness: the transparency log entry, its signed timestamp and the
// certificate timestamp are all checked.
func TestVerifyClassicDakota(t *testing.T) {
	c, err := imagesig.NewChecker(engine.SigstoreTrustedRoot())
	if err != nil {
		t.Fatal(err)
	}
	d := loadDakota(t)
	testingSigner := mustSigner(t, "projectbluefin/dakota@testing")
	if err := c.VerifyClassic(d.sig(t), d.Digest, d.Image, testingSigner); err != nil {
		t.Fatalf("Dakota signed on testing: %v", err)
	}
	// Owner and repository match without case, as on GitHub.
	if err := c.VerifyClassic(d.sig(t), d.Digest, d.Image, mustSigner(t, "ProjectBluefin/Dakota@testing")); err != nil {
		t.Fatalf("Dakota, signer in other case: %v", err)
	}

	refuse := func(name string, sig imagesig.ClassicSignature, digest, image string, signer imagesig.Signer) {
		t.Helper()
		err := c.VerifyClassic(sig, digest, image, signer)
		t.Logf("%s: %v", name, err)
		if err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	refuse("signer on main", d.sig(t), d.Digest, d.Image, mustSigner(t, "projectbluefin/dakota"))
	refuse("another repository", d.sig(t), d.Digest, d.Image, mustSigner(t, "projectbluefin/bluefin@testing"))
	refuse("another owner", d.sig(t), d.Digest, d.Image, mustSigner(t, "someone/dakota@testing"))
	refuse("another digest", d.sig(t), imageDigest("other"), d.Image, testingSigner)
	refuse("another image", d.sig(t), d.Digest, "ghcr.io/someone/dakota", testingSigner)

	noLog := d.sig(t)
	noLog.RekorBundle = nil
	refuse("no transparency log evidence", noLog, d.Digest, d.Image, testingSigner)

	// The signed entry timestamp covers the entry's time and place.
	var rb map[string]any
	if err := json.Unmarshal([]byte(d.RekorBundle), &rb); err != nil {
		t.Fatal(err)
	}
	rb["Payload"].(map[string]any)["integratedTime"] = rb["Payload"].(map[string]any)["integratedTime"].(float64) + 1
	moved, _ := json.Marshal(rb)
	tampered := d.sig(t)
	tampered.RekorBundle = moved
	refuse("log entry with another time", tampered, d.Digest, d.Image, testingSigner)

	noCert := d.sig(t)
	noCert.Certificate = nil
	refuse("no certificate", noCert, d.Digest, d.Image, testingSigner)

	// Evidence or a certificate that cannot be read is not a wrong signer.
	badLog, badPEM, badDER, badPayload, noType := d.sig(t), d.sig(t), d.sig(t), d.sig(t), d.sig(t)
	badPayload.Payload = []byte("not json")
	noType.Payload = []byte("{}")
	badLog.RekorBundle = []byte("not json")
	badPEM.Certificate = []byte("not PEM")
	badDER.Certificate = []byte("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
	for name, sig := range map[string]imagesig.ClassicSignature{"log evidence": badLog, "PEM": badPEM, "DER": badDER, "payload": badPayload, "payload without a type": noType} {
		var me *imagesig.MalformedError
		if err := c.VerifyClassic(sig, d.Digest, d.Image, testingSigner); !errors.As(err, &me) {
			t.Errorf("malformed %s: %v, want a MalformedError", name, err)
		}
	}

	otherPayload := d.sig(t)
	otherPayload.Payload = bytes.Replace(d.Payload, []byte(strings.TrimPrefix(d.Digest, "sha256:")), []byte(strings.TrimPrefix(imageDigest("other"), "sha256:")), 1)
	refuse("payload changed after signing", otherPayload, imageDigest("other"), d.Image, testingSigner)
}
