// Package imagesigtest mints Sigstore bundles and classic keyless
// signatures with a local test CA, and cosign key signatures with a local
// key pair, and serves them from a fake
// ghcr.io or quay.io, so the custom image check is tested without the
// network or the public Sigstore. Only tests import it.
package imagesigtest

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/asn1"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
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
//
// With Challenge set it is a fake quay.io instead: it has no /token, and
// answers every request without its token with 401 and a Bearer challenge
// whose realm is its /v2/auth and whose service is Challenge.
type Registry struct {
	Manifests map[string][]byte // by digest or tag
	Blobs     map[string][]byte
	// Broken names paths ("manifests/<ref>", "blobs/<digest>") that answer
	// with this HTTP status.
	Broken    map[string]int
	Challenge string
}

// challengeToken is the token the fake quay.io issues.
const challengeToken = "quay-token"

// NewRegistry is an empty registry.
func NewRegistry() *Registry {
	return &Registry{Manifests: map[string][]byte{}, Blobs: map[string][]byte{}, Broken: map[string]int{}}
}

func (r *Registry) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	if r.Challenge != "" {
		scope := "repository:" + Repo + ":pull"
		switch {
		case req.URL.Path == "/v2/auth":
			if req.URL.Query().Get("service") != r.Challenge || req.URL.Query().Get("scope") != scope {
				http.Error(w, "wrong service or scope", http.StatusBadRequest)
				return
			}
			_, _ = w.Write([]byte(`{"access_token":"` + challengeToken + `"}`))
			return
		case req.Header.Get("Authorization") != "Bearer "+challengeToken:
			w.Header().Set("WWW-Authenticate", `Bearer realm="http://`+req.Host+`/v2/auth",service="`+r.Challenge+`",scope="`+scope+`"`)
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
	} else if req.URL.Path == "/token" {
		_, _ = w.Write([]byte(`{"token":"t"}`))
		return
	}
	p := strings.TrimPrefix(req.URL.Path, "/v2/"+Repo+"/")
	switch {
	case r.Broken[p] != 0:
		http.Error(w, "broken", r.Broken[p])
		return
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
	return r.PushImageFor(tag, "amd64")
}

// PushImageFor is PushImage for the processor type arch.
func (r *Registry) PushImageFor(tag, arch string) string {
	cfg := []byte(`{"architecture":"` + arch + `","os":"linux"}`)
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
	arm64 := r.PushImageFor(tag+"-arm64", "arm64")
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
	r.AttachReferrer(subject, m)
}

// AttachReferrer lists m, which need not be a readable manifest, as a
// signature referrer of subject.
func (r *Registry) AttachReferrer(subject string, m []byte) {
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

// Label sets the predicate type annotation of the referrer of subject that
// was attached last, as cosign writes it in the referrers index.
func (r *Registry) Label(subject, predicateType string) {
	tag := strings.Replace(subject, ":", "-", 1)
	var idx map[string]any
	_ = json.Unmarshal(r.Manifests[tag], &idx)
	list := idx["manifests"].([]any)
	list[len(list)-1].(map[string]any)["annotations"] = map[string]any{"dev.sigstore.bundle.predicateType": predicateType}
	r.Manifests[tag], _ = json.Marshal(idx)
}

// KeyPair is a cosign key pair, as `cosign generate-key-pair` makes.
type KeyPair struct {
	key *ecdsa.PrivateKey
}

// NewKeyPair makes an ECDSA P-256 key pair.
func NewKeyPair(t testing.TB) *KeyPair {
	t.Helper()
	k, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return &KeyPair{key: k}
}

// PEM is the public key file (cosign.pub).
func (k *KeyPair) PEM(t testing.TB) []byte {
	t.Helper()
	der, err := x509.MarshalPKIXPublicKey(&k.key.PublicKey)
	if err != nil {
		t.Fatal(err)
	}
	return pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})
}

// SHA256 is the hex SHA-256 of PEM.
func (k *KeyPair) SHA256(t testing.TB) string {
	sum := sha256.Sum256(k.PEM(t))
	return hex.EncodeToString(sum[:])
}

// Payload is the simple signing payload cosign signs for image (host/repo)
// at digest.
func Payload(image, digest string) []byte {
	b, _ := json.Marshal(map[string]any{
		"critical": map[string]any{
			"identity": map[string]string{"docker-reference": image},
			"image":    map[string]string{"docker-manifest-digest": digest},
			"type":     "cosign container image signature",
		},
		"optional": nil,
	})
	return b
}

// Sign signs payload as cosign does: ECDSA over its SHA-256, ASN.1.
func (k *KeyPair) Sign(t testing.TB, payload []byte) []byte {
	t.Helper()
	h := sha256.Sum256(payload)
	sig, err := ecdsa.SignASN1(rand.Reader, k.key, h[:])
	if err != nil {
		t.Fatal(err)
	}
	return sig
}

// MessageBundle is a cosign 3 key signature: a Sigstore bundle with a
// message signature over digest and a public key hint.
func (k *KeyPair) MessageBundle(t testing.TB, digest string) []byte {
	t.Helper()
	raw, err := hex.DecodeString(strings.TrimPrefix(digest, "sha256:"))
	if err != nil {
		t.Fatal(err)
	}
	sig, err := ecdsa.SignASN1(rand.Reader, k.key, raw)
	if err != nil {
		t.Fatal(err)
	}
	return marshal(t, &protobundle.Bundle{
		MediaType: "application/vnd.dev.sigstore.bundle.v0.3+json",
		VerificationMaterial: &protobundle.VerificationMaterial{Content: &protobundle.VerificationMaterial_PublicKey{
			PublicKey: &common.PublicKeyIdentifier{Hint: "cosign.pub"},
		}},
		Content: &protobundle.Bundle_MessageSignature{MessageSignature: &common.MessageSignature{
			MessageDigest: &common.HashOutput{Algorithm: common.HashAlgorithm_SHA2_256, Digest: raw},
			Signature:     sig,
		}},
	})
}

// AttachClassic stores a classic cosign signature of subject: the tag
// sha256-<hex>.sig, a manifest with one simple signing layer per call.
func (r *Registry) AttachClassic(subject string, payload, sig []byte) {
	r.attachClassic(subject, payload, map[string]string{"dev.cosignproject.cosign/signature": base64.StdEncoding.EncodeToString(sig)})
}

// ClassicKeyless is a keyless cosign signature in the classic format: the
// simple signing payload for image (host/repo) at digest, signed by a
// leaf certificate of ct (PEM). It carries no transparency log evidence.
func (c *CA) ClassicKeyless(t testing.TB, ct Cert, image, digest string) (payload, sig, cert []byte) {
	t.Helper()
	leaf, key := c.leaf(t, ct)
	payload = Payload(image, digest)
	h := sha256.Sum256(payload)
	sig, err := ecdsa.SignASN1(rand.Reader, key, h[:])
	if err != nil {
		t.Fatal(err)
	}
	return payload, sig, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: leaf})
}

// AttachClassicKeyless stores a keyless classic signature of subject: a
// simple signing layer in the tag sha256-<hex>.sig, with the signature and
// the certificate in its annotations.
func (r *Registry) AttachClassicKeyless(subject string, payload, sig, cert []byte) {
	r.attachClassic(subject, payload, map[string]string{
		"dev.cosignproject.cosign/signature": base64.StdEncoding.EncodeToString(sig),
		"dev.sigstore.cosign/certificate":    string(cert),
	})
}

func (r *Registry) attachClassic(subject string, payload []byte, annotations map[string]string) {
	pd := Digest(payload)
	r.Blobs[pd] = payload
	tag := strings.Replace(subject, ":", "-", 1) + ".sig"
	var m struct {
		SchemaVersion int              `json:"schemaVersion"`
		MediaType     string           `json:"mediaType"`
		Config        map[string]any   `json:"config"`
		Layers        []map[string]any `json:"layers"`
	}
	if old, ok := r.Manifests[tag]; ok {
		_ = json.Unmarshal(old, &m)
	}
	cfg := []byte(`{}`)
	r.Blobs[Digest(cfg)] = cfg
	m.SchemaVersion, m.MediaType = 2, "application/vnd.oci.image.manifest.v1+json"
	m.Config = map[string]any{"mediaType": "application/vnd.oci.image.config.v1+json", "digest": Digest(cfg), "size": len(cfg)}
	m.Layers = append(m.Layers, map[string]any{
		"mediaType": "application/vnd.dev.cosign.simplesigning.v1+json", "digest": pd, "size": len(payload),
		"annotations": annotations,
	})
	r.Manifests[tag], _ = json.Marshal(m)
}

// KeyServer is a fake raw.githubusercontent.com: Files by path, such as
// "/owner/repo/refs/heads/main/cosign.pub".
type KeyServer struct {
	Files map[string][]byte
}

func (k *KeyServer) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	if b, ok := k.Files[req.URL.Path]; ok {
		_, _ = w.Write(b)
		return
	}
	http.NotFound(w, req)
}
