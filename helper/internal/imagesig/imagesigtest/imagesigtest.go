// Package imagesigtest mints Sigstore bundles with a local test CA and
// serves them from a fake ghcr.io, so the custom image check is tested
// without the network or the public Sigstore. Only tests import it.
package imagesigtest

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/asn1"
	"encoding/hex"
	"encoding/json"
	"math/big"
	"net/http"
	"net/url"
	"strings"
	"testing"
	"time"

	"github.com/secure-systems-lab/go-securesystemslib/dsse"
	protobundle "github.com/sigstore/protobuf-specs/gen/pb-go/bundle/v1"
	common "github.com/sigstore/protobuf-specs/gen/pb-go/common/v1"
	protodsse "github.com/sigstore/protobuf-specs/gen/pb-go/dsse"
	"github.com/sigstore/sigstore-go/pkg/fulcio/certificate"
	"github.com/sigstore/sigstore-go/pkg/root"
	"github.com/sigstore/sigstore-go/pkg/testing/ca"
	"github.com/sigstore/sigstore-go/pkg/verify"
	"google.golang.org/protobuf/encoding/protojson"

	"github.com/tuna-os/media-writer/helper/internal/imagesig"
)

// Repo is the repository the fixtures sign for and serve.
const Repo = "hanthor/bst-template-test"

// Cert is what the leaf certificate of a signing run records. An empty
// field leaves that extension out.
type Cert struct {
	Identity, Issuer, Source, SourceRef string
}

// GoodCert is a run of Repo's build.yml on main.
func GoodCert() Cert {
	return Cert{
		Identity:  "https://github.com/" + Repo + "/.github/workflows/build.yml@refs/heads/main",
		Issuer:    imagesig.Issuer,
		Source:    "https://github.com/" + Repo,
		SourceRef: imagesig.MainRef,
	}
}

// CertFor is a run of owner/repo's build.yml on main.
func CertFor(ownerRepo string) Cert {
	return Cert{
		Identity:  "https://github.com/" + ownerRepo + "/.github/workflows/build.yml@refs/heads/main",
		Issuer:    imagesig.Issuer,
		Source:    "https://github.com/" + ownerRepo,
		SourceRef: imagesig.MainRef,
	}
}

type roots struct {
	root.BaseTrustedMaterial
	cas []root.CertificateAuthority
}

func (r *roots) FulcioCertificateAuthorities() []root.CertificateAuthority { return r.cas }

// CA is a local Fulcio chain.
type CA struct {
	roots    *roots
	inter    *x509.Certificate
	interKey *ecdsa.PrivateKey
}

// NewCA makes a root and an intermediate valid for an hour either side.
func NewCA(t testing.TB) *CA {
	t.Helper()
	rootCert, rootKey, err := ca.GenerateRootCa()
	if err != nil {
		t.Fatal(err)
	}
	inter, interKey, err := ca.GenerateFulcioIntermediate(rootCert, rootKey)
	if err != nil {
		t.Fatal(err)
	}
	return &CA{
		roots: &roots{cas: []root.CertificateAuthority{&root.FulcioCertificateAuthority{
			Root:                rootCert,
			Intermediates:       []*x509.Certificate{inter},
			ValidityPeriodStart: time.Now().Add(-time.Hour),
			ValidityPeriodEnd:   time.Now().Add(time.Hour),
		}}},
		inter: inter, interKey: interKey,
	}
}

// Checker trusts this CA. The fixture bundles carry no log entries or
// timestamps, so the chain is checked against the current time instead.
func (c *CA) Checker() *imagesig.Checker {
	return &imagesig.Checker{Roots: c.roots, Options: []verify.VerifierOption{verify.WithCurrentTime()}}
}

func (c *CA) leaf(t testing.TB, ct Cert) ([]byte, *ecdsa.PrivateKey) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	san, err := url.Parse(ct.Identity)
	if err != nil {
		t.Fatal(err)
	}
	var exts []pkix.Extension
	for _, e := range []struct {
		id    asn1.ObjectIdentifier
		value string
	}{
		{certificate.OIDIssuerV2, ct.Issuer},
		{certificate.OIDSourceRepositoryURI, ct.Source},
		{certificate.OIDSourceRepositoryRef, ct.SourceRef},
	} {
		if e.value == "" {
			continue
		}
		val, err := asn1.MarshalWithParams(e.value, "utf8")
		if err != nil {
			t.Fatal(err)
		}
		exts = append(exts, pkix.Extension{Id: e.id, Value: val})
	}
	der, err := x509.CreateCertificate(rand.Reader, &x509.Certificate{
		SerialNumber:    big.NewInt(2),
		URIs:            []*url.URL{san},
		NotBefore:       time.Now().Add(-time.Minute),
		NotAfter:        time.Now().Add(10 * time.Minute),
		KeyUsage:        x509.KeyUsageDigitalSignature,
		ExtKeyUsage:     []x509.ExtKeyUsage{x509.ExtKeyUsageCodeSigning},
		ExtraExtensions: exts,
	}, c.inter, &key.PublicKey, c.interKey)
	if err != nil {
		t.Fatal(err)
	}
	return der, key
}

// DSSEBundle is what cosign 3 writes: an in-toto statement about digest,
// with predicateType.
func (c *CA) DSSEBundle(t testing.TB, ct Cert, digest, predicateType string) []byte {
	t.Helper()
	leaf, key := c.leaf(t, ct)
	st, _ := json.Marshal(map[string]any{
		"_type":         "https://in-toto.io/Statement/v1",
		"predicateType": predicateType,
		"subject": []map[string]any{{
			"name":   "ghcr.io/" + Repo,
			"digest": map[string]string{"sha256": strings.TrimPrefix(digest, "sha256:")},
		}},
		"predicate": map[string]any{},
	})
	const payloadType = "application/vnd.in-toto+json"
	h := sha256.Sum256(dsse.PAE(payloadType, st))
	sig, err := ecdsa.SignASN1(rand.Reader, key, h[:])
	if err != nil {
		t.Fatal(err)
	}
	return marshal(t, &protobundle.Bundle{
		MediaType:            "application/vnd.dev.sigstore.bundle.v0.3+json",
		VerificationMaterial: material(leaf),
		Content: &protobundle.Bundle_DsseEnvelope{DsseEnvelope: &protodsse.Envelope{
			PayloadType: payloadType, Payload: st, Signatures: []*protodsse.Signature{{Sig: sig}},
		}},
	})
}

// Signature is a cosign 3 image signature over digest.
func (c *CA) Signature(t testing.TB, ct Cert, digest string) []byte {
	return c.DSSEBundle(t, ct, digest, imagesig.SignPredicateType)
}

// MessageBundle is an older cosign signature: a signature over the digest.
func (c *CA) MessageBundle(t testing.TB, ct Cert, digest string) []byte {
	t.Helper()
	leaf, key := c.leaf(t, ct)
	raw, err := hex.DecodeString(strings.TrimPrefix(digest, "sha256:"))
	if err != nil {
		t.Fatal(err)
	}
	sig, err := ecdsa.SignASN1(rand.Reader, key, raw)
	if err != nil {
		t.Fatal(err)
	}
	return marshal(t, &protobundle.Bundle{
		MediaType:            "application/vnd.dev.sigstore.bundle.v0.3+json",
		VerificationMaterial: material(leaf),
		Content: &protobundle.Bundle_MessageSignature{MessageSignature: &common.MessageSignature{
			MessageDigest: &common.HashOutput{Algorithm: common.HashAlgorithm_SHA2_256, Digest: raw},
			Signature:     sig,
		}},
	})
}

func material(leaf []byte) *protobundle.VerificationMaterial {
	return &protobundle.VerificationMaterial{Content: &protobundle.VerificationMaterial_Certificate{
		Certificate: &common.X509Certificate{RawBytes: leaf},
	}}
}

func marshal(t testing.TB, pb *protobundle.Bundle) []byte {
	t.Helper()
	out, err := protojson.Marshal(pb)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

// Digest is the sha256 digest of b.
func Digest(b []byte) string {
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// Registry is a fake ghcr.io for Repo: anonymous tokens, manifests by tag
// or digest, blobs, and cosign's fallback tag sha256-<hex> (there is no
// referrers API, as on ghcr.io).
type Registry struct {
	Manifests map[string][]byte // by digest or tag
	Blobs     map[string][]byte
}

// NewRegistry is an empty registry.
func NewRegistry() *Registry {
	return &Registry{Manifests: map[string][]byte{}, Blobs: map[string][]byte{}}
}

func (r *Registry) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	if req.URL.Path == "/token" {
		_, _ = w.Write([]byte(`{"token":"t"}`))
		return
	}
	p := strings.TrimPrefix(req.URL.Path, "/v2/"+Repo+"/")
	switch {
	case strings.HasPrefix(p, "manifests/"):
		if b, ok := r.Manifests[strings.TrimPrefix(p, "manifests/")]; ok {
			_, _ = w.Write(b)
			return
		}
	case strings.HasPrefix(p, "blobs/"):
		if b, ok := r.Blobs[strings.TrimPrefix(p, "blobs/")]; ok {
			_, _ = w.Write(b)
			return
		}
	}
	http.NotFound(w, req)
}

// PushImage stores a single-platform amd64 image under tag and returns its
// manifest digest.
func (r *Registry) PushImage(tag string) string {
	cfg := []byte(`{"architecture":"amd64","os":"linux"}`)
	r.Blobs[Digest(cfg)] = cfg
	m, _ := json.Marshal(map[string]any{
		"schemaVersion": 2,
		"mediaType":     "application/vnd.oci.image.manifest.v1+json",
		"config":        map[string]any{"mediaType": "application/vnd.oci.image.config.v1+json", "digest": Digest(cfg), "size": len(cfg)},
		"layers":        []any{},
		"annotations":   map[string]string{"tag": tag},
	})
	d := Digest(m)
	r.Manifests[d], r.Manifests[tag] = m, m
	return d
}

// PushIndex stores an index with an amd64 and an arm64 entry under tag and
// returns the index digest and the amd64 manifest digest.
func (r *Registry) PushIndex(tag string) (index, amd64 string) {
	amd64 = r.PushImage(tag + "-amd64")
	arm64 := r.PushImage(tag + "-arm64")
	idx, _ := json.Marshal(map[string]any{
		"schemaVersion": 2,
		"mediaType":     "application/vnd.oci.image.index.v1+json",
		"manifests": []map[string]any{
			{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": amd64, "size": len(r.Manifests[amd64]), "platform": map[string]string{"architecture": "amd64", "os": "linux"}},
			{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": arm64, "size": len(r.Manifests[arm64]), "platform": map[string]string{"architecture": "arm64", "os": "linux"}},
		},
	})
	index = Digest(idx)
	r.Manifests[index], r.Manifests[tag] = idx, idx
	return index, amd64
}

// Attach stores bundle as a referrer of subject, the way cosign does on a
// registry without the referrers API.
func (r *Registry) Attach(subject string, bundle []byte) {
	bd := Digest(bundle)
	r.Blobs[bd] = bundle
	m, _ := json.Marshal(map[string]any{
		"schemaVersion": 2,
		"mediaType":     "application/vnd.oci.image.manifest.v1+json",
		"artifactType":  "application/vnd.dev.sigstore.bundle.v0.3+json",
		"config":        map[string]any{"mediaType": "application/vnd.oci.empty.v1+json", "digest": Digest([]byte("{}")), "size": 2},
		"layers":        []map[string]any{{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json", "digest": bd, "size": len(bundle)}},
		"subject":       map[string]any{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": subject},
	})
	md := Digest(m)
	r.Manifests[md] = m
	tag := strings.Replace(subject, ":", "-", 1)
	var idx struct {
		SchemaVersion int              `json:"schemaVersion"`
		MediaType     string           `json:"mediaType"`
		Manifests     []map[string]any `json:"manifests"`
	}
	if old, ok := r.Manifests[tag]; ok {
		_ = json.Unmarshal(old, &idx)
	}
	idx.SchemaVersion, idx.MediaType = 2, "application/vnd.oci.image.index.v1+json"
	idx.Manifests = append(idx.Manifests, map[string]any{
		"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": md, "size": len(m),
		"artifactType": "application/vnd.dev.sigstore.bundle.v0.3+json",
	})
	r.Manifests[tag], _ = json.Marshal(idx)
}
