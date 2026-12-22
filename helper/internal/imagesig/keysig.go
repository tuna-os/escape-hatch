package imagesig

import (
	"bytes"
	"context"
	"crypto"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/sigstore/sigstore-go/pkg/root"
	"github.com/sigstore/sigstore-go/pkg/verify"
	"github.com/sigstore/sigstore/pkg/signature"

	"github.com/tuna-os/media-writer/helper/internal/registry"
)

// RawBase is where the helper reads a key file: the raw file service of
// GitHub. The helper builds the whole address (KeyURL); it never takes one
// from its caller.
const RawBase = "https://raw.githubusercontent.com"

// maxKeyBytes caps a fetched key file. A cosign public key is about 180
// bytes.
const maxKeyBytes = 16 << 10

// simpleSigningMediaType is the layer of a cosign signature in the classic
// format: a JSON payload (the simple signing format) that names the image,
// signed with the signature in the layer's annotation.
const simpleSigningMediaType = "application/vnd.dev.cosign.simplesigning.v1+json"

// signatureAnnotation holds the base64 signature of a simple signing layer.
const signatureAnnotation = "dev.cosignproject.cosign/signature"

// simpleSigningType is the type of a cosign image signature payload.
const simpleSigningType = "cosign container image signature"

// A path in a repository: components of letters, digits, '.', '_' and '-',
// separated by single slashes.
var (
	pathPartRE = regexp.MustCompile(`^[A-Za-z0-9._-]{1,100}$`)
	sha256RE   = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// Key is a public key file in the signer's repository, pinned by hash.
type Key struct {
	// Path is the file's path in the repository, such as cosign.pub.
	Path string
	// SHA256 is the lower-case hex SHA-256 the file must have.
	SHA256 string

	public *ecdsa.PublicKey // set by LoadKey
}

// ParseKeySigner reads "OWNER/REPO@BRANCH:PATH" and the key file's SHA-256.
// The branch is required: a key signer always names where the key is.
func ParseKeySigner(spec, keySHA256 string) (Signer, error) {
	spec = strings.TrimSpace(spec)
	repoPart, rest, ok := strings.Cut(spec, "@")
	if !ok {
		return Signer{}, fmt.Errorf("%q does not name a branch; write it as owner/repository@branch:path", spec)
	}
	branch, path, ok := strings.Cut(rest, ":")
	if !ok || !validBranch(branch) {
		return Signer{}, fmt.Errorf("%q does not name a branch and a path; write it as owner/repository@branch:path", spec)
	}
	owner, repo, ok := strings.Cut(repoPart, "/")
	if !ok || !validOwner(owner) || !validRepo(repo) {
		return Signer{}, fmt.Errorf("%q is not a GitHub repository; write it as owner/repository@branch:path", repoPart)
	}
	if !validPath(path) {
		return Signer{}, fmt.Errorf("%q is not a file path in a repository, such as cosign.pub", path)
	}
	sum := strings.ToLower(strings.TrimSpace(keySHA256))
	if !sha256RE.MatchString(sum) {
		return Signer{}, fmt.Errorf("%q is not a SHA-256 hash (64 hex digits)", keySHA256)
	}
	return Signer{Owner: owner, Repo: repo, Branch: branch, Key: &Key{Path: path, SHA256: sum}}, nil
}

func validPath(p string) bool {
	if p == "" || len(p) > 256 {
		return false
	}
	for _, part := range strings.Split(p, "/") {
		if !pathPartRE.MatchString(part) || part == "." || part == ".." {
			return false
		}
	}
	return true
}

// KeyURL is the address the key is read from. "refs/heads/" names the
// branch, so a tag of the same name cannot take its place.
func (s Signer) KeyURL() string {
	if s.Key == nil {
		return ""
	}
	return RawBase + "/" + s.String() + "/" + s.Ref() + "/" + s.Key.Path
}

// KeyError is a key that is missing, changed or not usable. Reason is
// KeyMissing, KeyChanged or KeyUnusable.
type KeyError struct {
	Reason string
	Err    error
}

// Key error reasons.
const (
	KeyMissing  = "no-key"
	KeyChanged  = "key-changed"
	KeyUnusable = "bad-key"
)

func (e *KeyError) Error() string { return e.Err.Error() }
func (e *KeyError) Unwrap() error { return e.Err }

// LoadKey fetches the key of a key signer from base (RawBase in the app),
// checks its hash and parses it. A keyless signer is returned unchanged.
func LoadKey(ctx context.Context, hc *http.Client, base string, s Signer) (Signer, error) {
	if s.Key == nil {
		return s, nil
	}
	if hc == nil {
		hc = http.DefaultClient
	}
	u := strings.TrimRight(base, "/") + strings.TrimPrefix(s.KeyURL(), RawBase)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return s, &FetchError{err}
	}
	// A key file is served from its own address; follow no redirect.
	noRedirect := *hc
	noRedirect.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	resp, err := noRedirect.Do(req)
	if err != nil {
		return s, &FetchError{fmt.Errorf("key %s: %w", s.KeyURL(), err)}
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusNotFound:
		return s, &KeyError{KeyMissing, fmt.Errorf("%s has no file %s on branch %s", s, s.Key.Path, s.branch())}
	case resp.StatusCode != http.StatusOK:
		return s, &FetchError{fmt.Errorf("key %s: HTTP %d", s.KeyURL(), resp.StatusCode)}
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxKeyBytes+1))
	if err != nil {
		return s, &FetchError{fmt.Errorf("key %s: %w", s.KeyURL(), err)}
	}
	sum := sha256.Sum256(raw)
	if len(raw) > maxKeyBytes || hex.EncodeToString(sum[:]) != s.Key.SHA256 {
		return s, &KeyError{KeyChanged, fmt.Errorf("the key file %s has SHA-256 %x, not %s", s.KeyURL(), sum, s.Key.SHA256)}
	}
	pub, err := parsePublicKey(raw)
	if err != nil {
		return s, &KeyError{KeyUnusable, fmt.Errorf("the key file %s: %w", s.KeyURL(), err)}
	}
	k := *s.Key
	k.public = pub
	s.Key = &k
	return s, nil
}

// parsePublicKey reads one PEM "PUBLIC KEY" block that holds an ECDSA P-256
// key, the kind `cosign generate-key-pair` makes. Other kinds are refused.
func parsePublicKey(raw []byte) (*ecdsa.PublicKey, error) {
	block, rest := pem.Decode(raw)
	if block == nil || block.Type != "PUBLIC KEY" || len(bytes.TrimSpace(rest)) != 0 {
		return nil, errors.New("it is not one PEM public key")
	}
	k, err := x509.ParsePKIXPublicKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	pub, ok := k.(*ecdsa.PublicKey)
	if !ok || pub.Curve != elliptic.P256() {
		return nil, errors.New("it is not an ECDSA P-256 key")
	}
	return pub, nil
}

// ClassicSignature is one cosign signature in the classic format: the
// simple signing payload and the signature over it. A keyless signature
// also carries the signing certificate (PEM) and the transparency log
// evidence that cosign stores beside it (see classic.go).
type ClassicSignature struct {
	Payload, Signature []byte
	// Certificate is the PEM leaf certificate of a keyless signature.
	Certificate []byte
	// RekorBundle is the JSON transparency log evidence of a keyless
	// signature: the signed entry timestamp and the entry it covers.
	RekorBundle []byte
}

// FetchClassic returns the classic cosign signatures of repo@digest, from
// the tag sha256-<hex>.sig. Payloads are checked against their digests.
//
// malformed is the first signature layer whose signature cannot be read or
// whose payload differs from its digest, or nil. As in FetchBundles, it is
// apart from the signatures and hides none of them.
func FetchClassic(ctx context.Context, cl *registry.Client, repo, digest string) (sigs []ClassicSignature, malformed *MalformedError, err error) {
	if _, err := digestBytes(digest); err != nil {
		return nil, nil, err
	}
	tag := strings.Replace(digest, ":", "-", 1) + ".sig"
	raw, err := getSmall(ctx, cl, repo, "manifests/"+tag, "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json")
	if registry.IsNotFound(err) {
		return nil, nil, nil
	}
	if err != nil {
		return nil, nil, &FetchError{fmt.Errorf("signatures of %s: %w", digest, err)}
	}
	var m registry.Manifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, nil, &FetchError{fmt.Errorf("signatures of %s: %w", digest, err)}
	}
	for _, l := range m.Layers {
		if len(sigs) >= maxCandidates {
			break
		}
		if l.MediaType != simpleSigningMediaType {
			continue
		}
		sig, err := base64.StdEncoding.DecodeString(l.Annotations[signatureAnnotation])
		if err == nil && len(sig) == 0 {
			err = errors.New("the signature is empty")
		}
		if err != nil {
			malformed = firstMalformed(malformed, "signature of payload", l.Digest, err)
			continue
		}
		payload, err := byDigest(ctx, cl, repo, "blobs/", l.Digest, "*/*")
		if errors.Is(err, errDigestMismatch) {
			malformed = firstMalformed(malformed, "signature payload", l.Digest, err)
			continue
		}
		if err != nil {
			return nil, nil, listedError("signature payload", l.Digest, err)
		}
		sigs = append(sigs, ClassicSignature{
			Payload: payload, Signature: sig,
			Certificate: []byte(l.Annotations[certificateAnnotation]),
			RekorBundle: []byte(l.Annotations[rekorBundleAnnotation]),
		})
	}
	return sigs, malformed, nil
}

// Verify checks that key signed the payload, and that the payload is a
// cosign image signature of digest in the repository image (host/repo).
func (c ClassicSignature) Verify(key *Key, digest, image string) error {
	if key == nil || key.public == nil {
		return &SetupError{errors.New("the signing key was not loaded")}
	}
	p, err := parsePayload(c.Payload)
	if err != nil {
		return err
	}
	h := sha256.Sum256(c.Payload)
	if !ecdsa.VerifyASN1(key.public, h[:], c.Signature) {
		return errors.New("a signature does not match the key")
	}
	return p.check(digest, image)
}

// simplePayload is the signed payload of a classic signature.
type simplePayload struct {
	Critical struct {
		Identity struct {
			DockerReference string `json:"docker-reference"`
		} `json:"identity"`
		Image struct {
			DockerManifestDigest string `json:"docker-manifest-digest"`
		} `json:"image"`
		Type string `json:"type"`
	} `json:"critical"`
}

// parsePayload reads the payload of a classic signature. An error is a
// MalformedError. A caller reads the payload before it checks the signature:
// one that cannot be read tells nothing about the signer.
func parsePayload(raw []byte) (*simplePayload, error) {
	var p simplePayload
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, &MalformedError{fmt.Errorf("signed payload: %w", err)}
	}
	if p.Critical.Type == "" {
		return nil, &MalformedError{errors.New("signed payload: it has no type")}
	}
	return &p, nil
}

// check checks that the payload is a cosign image signature of digest in the
// repository image (host/repo).
func (p *simplePayload) check(digest, image string) error {
	switch {
	case p.Critical.Type != simpleSigningType:
		return fmt.Errorf("signed payload of type %q is not an image signature", p.Critical.Type)
	case p.Critical.Image.DockerManifestDigest != digest:
		return fmt.Errorf("the signature is of %s, not %s", p.Critical.Image.DockerManifestDigest, digest)
	case repositoryOf(p.Critical.Identity.DockerReference) != image:
		return fmt.Errorf("the signature is of an image of %q, not %s", p.Critical.Identity.DockerReference, image)
	}
	return nil
}

// repositoryOf drops a tag or digest from an image reference.
func repositoryOf(ref string) string {
	if i := strings.Index(ref, "@"); i >= 0 {
		ref = ref[:i]
	}
	if i := strings.LastIndex(ref, ":"); i > strings.LastIndex(ref, "/") {
		ref = ref[:i]
	}
	return ref
}

// verifyKeyBundle checks a Sigstore bundle made with the key (cosign 3
// writes these for `cosign sign --key`): it signs digest, and is a message
// signature or carries the cosign signature predicate. It needs no
// transparency log entry or timestamp, as a classic signature does not.
func verifyKeyBundle(raw []byte, digest string, key *Key) error {
	if key == nil || key.public == nil {
		return &SetupError{errors.New("the signing key was not loaded")}
	}
	sum, err := digestBytes(digest)
	if err != nil {
		return &FetchError{err}
	}
	sv, err := signature.LoadECDSAVerifier(key.public, crypto.SHA256)
	if err != nil {
		return &SetupError{err}
	}
	k := root.NewExpiringKey(sv, time.Time{}, time.Time{})
	tm := root.NewTrustedPublicKeyMaterial(func(string) (root.TimeConstrainedVerifier, error) { return k, nil })
	v, err := verify.NewVerifier(tm, verify.WithNoObserverTimestamps())
	if err != nil {
		return &SetupError{fmt.Errorf("signature verifier: %w", err)}
	}
	b, err := parseBundle(raw)
	if err != nil {
		return err
	}
	if _, err := v.Verify(b, verify.NewPolicy(verify.WithArtifactDigest("sha256", sum), verify.WithKey())); err != nil {
		return err
	}
	return checkPredicate(b)
}
