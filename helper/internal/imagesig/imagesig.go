// Package imagesig checks that a custom image was signed by a GitHub
// repository the user names (tuna-os/escape-hatch#212).
//
// A catalog image is trusted because TunaOS built and qualified it. A custom
// image is not: the user picks it. What the helper can still promise is that
// the image is the one the named repository's GitHub Actions built on its main
// branch, and not a copy someone else pushed under a similar name. The check
// is a keyless cosign signature (a Sigstore bundle stored as an OCI referrer
// of the image) whose certificate says:
//
//   - the signing workflow is a file in the named repository, run on main
//     (certificate identity);
//   - GitHub Actions issued the identity (OIDC issuer);
//   - the run belonged to the named repository, on refs/heads/main (Fulcio
//     extensions source repository URI and source repository ref).
//
// The image is then built from the digest that was checked, never from the
// tag again, so a tag that moves after the check cannot change the result.
package imagesig

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"

	"github.com/sigstore/sigstore-go/pkg/bundle"
	"github.com/sigstore/sigstore-go/pkg/fulcio/certificate"
	"github.com/sigstore/sigstore-go/pkg/root"
	"github.com/sigstore/sigstore-go/pkg/verify"

	"github.com/tuna-os/media-writer/helper/internal/registry"
)

// Issuer is the OIDC issuer of a GitHub Actions run.
const Issuer = "https://token.actions.githubusercontent.com"

// MainRef is the only ref a signing run may be on.
const MainRef = "refs/heads/main"

// SignPredicateType is the predicate of a cosign 3 image signature: an
// in-toto statement about the image, not a message signature.
const SignPredicateType = "https://sigstore.dev/cosign/sign/v1"

// bundleMediaType is the layer that carries a Sigstore bundle.
const bundleMediaType = "application/vnd.dev.sigstore.bundle"

// maxBundleBytes caps a fetched Sigstore bundle. Real bundles are a few KiB.
const maxBundleBytes = 4 << 20

// maxCandidates caps how many referrer bundles are tried. An image has one
// signature per build; a long list is junk.
const maxCandidates = 32

// GitHub owner and repository names: an owner is letters, digits and single
// hyphens; a repository is letters, digits, '.', '_' and '-'.
var (
	ownerRE = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$`)
	repoRE  = regexp.MustCompile(`^[A-Za-z0-9._-]{1,100}$`)
)

// Signer is the GitHub repository whose main branch must have signed the
// image.
type Signer struct {
	Owner, Repo string
}

// ParseSigner reads "OWNER/REPO" (a github.com/ prefix or URL is accepted).
func ParseSigner(s string) (Signer, error) {
	s = strings.TrimSpace(s)
	s = strings.TrimPrefix(s, "https://")
	s = strings.TrimPrefix(s, "github.com/")
	s = strings.TrimSuffix(s, "/")
	owner, repo, ok := strings.Cut(s, "/")
	if !ok || !ownerRE.MatchString(owner) || !repoRE.MatchString(repo) || repo == "." || repo == ".." || strings.Contains(owner, "--") {
		return Signer{}, fmt.Errorf("%q is not a GitHub repository; write it as owner/repository", s)
	}
	return Signer{Owner: owner, Repo: repo}, nil
}

func (s Signer) String() string { return s.Owner + "/" + s.Repo }

// URL is the repository's address, as the certificate records it.
func (s Signer) URL() string { return "https://github.com/" + s.String() }

// IdentityRegexp matches a workflow file of the repository at main. GitHub
// names are not case sensitive, so the owner and repository part is matched
// without case.
func (s Signer) IdentityRegexp() string {
	return `^https://github\.com/(?i:` + regexp.QuoteMeta(s.String()) + `)/\.github/workflows/[A-Za-z0-9._-]+\.ya?ml@` + regexp.QuoteMeta(MainRef) + `$`
}

// Checker verifies bundles against a trust root.
type Checker struct {
	// Roots is the Sigstore trust anchor. Nil fails closed.
	Roots root.TrustedMaterial
	// Options overrides the verifier strictness. Nil means a transparency
	// log entry plus an observer timestamp, as for installer images.
	Options []verify.VerifierOption
}

// NewChecker parses a Sigstore trusted root JSON document.
func NewChecker(trustedRootJSON []byte) (*Checker, error) {
	tr, err := root.NewTrustedRootFromJSON(trustedRootJSON)
	if err != nil {
		return nil, fmt.Errorf("sigstore trusted root: %w", err)
	}
	return &Checker{Roots: tr}, nil
}

func (c *Checker) options() []verify.VerifierOption {
	if c.Options != nil {
		return c.Options
	}
	return []verify.VerifierOption{verify.WithTransparencyLog(1), verify.WithObserverTimestamps(1)}
}

// ErrNoSignature means the image has no signature bundle at all.
var ErrNoSignature = errors.New("the image has no signature")

// FetchError is a failure to read from the registry, as opposed to a
// signature that does not verify. A caller reports it as a network fault,
// never as a missing or wrong signature.
type FetchError struct{ Err error }

func (e *FetchError) Error() string { return e.Err.Error() }
func (e *FetchError) Unwrap() error { return e.Err }

// SetupError is a fault in the helper's own signature check (its trust root
// or verifier), not in the image. A caller never reports it as a wrong
// signer.
type SetupError struct{ Err error }

func (e *SetupError) Error() string { return e.Err.Error() }
func (e *SetupError) Unwrap() error { return e.Err }

// VerifyBundle checks one Sigstore bundle: it signs digest, and signer's
// main branch made it.
func (c *Checker) VerifyBundle(raw []byte, digest string, signer Signer) error {
	if c == nil || c.Roots == nil {
		return &SetupError{errors.New("signature check needs a Sigstore trust root")}
	}
	sum, err := digestBytes(digest)
	if err != nil {
		return &FetchError{err}
	}
	sanRE, err := regexp.Compile(signer.IdentityRegexp())
	if err != nil {
		return &SetupError{err}
	}
	id := verify.CertificateIdentity{
		SubjectAlternativeName: verify.SubjectAlternativeNameMatcher{Regexp: *sanRE},
		Issuer:                 verify.IssuerMatcher{Issuer: Issuer},
		Extensions:             certificate.Extensions{SourceRepositoryRef: MainRef},
	}
	v, err := verify.NewVerifier(c.Roots, c.options()...)
	if err != nil {
		return &SetupError{fmt.Errorf("signature verifier: %w", err)}
	}
	var b bundle.Bundle
	if err := b.UnmarshalJSON(raw); err != nil {
		return fmt.Errorf("signature bundle: %w", err)
	}
	res, err := v.Verify(&b, verify.NewPolicy(verify.WithArtifactDigest("sha256", sum), verify.WithCertificateIdentity(id)))
	if err != nil {
		return err
	}
	// The run's repository, compared without case like the identity. A
	// certificate without one is refused.
	if res.Signature == nil || res.Signature.Certificate == nil ||
		!strings.EqualFold(res.Signature.Certificate.SourceRepositoryURI, signer.URL()) {
		got := ""
		if res.Signature != nil && res.Signature.Certificate != nil {
			got = res.Signature.Certificate.SourceRepositoryURI
		}
		return fmt.Errorf("the signing run belongs to %q, not %s", got, signer.URL())
	}
	// Any attestation about the digest verifies above. It is a signature of
	// the image only as a message signature or with the cosign predicate.
	if b.GetDsseEnvelope() != nil {
		env, err := b.Envelope()
		if err != nil {
			return err
		}
		st, err := env.Statement()
		if err != nil {
			return err
		}
		if st.GetPredicateType() != SignPredicateType {
			return fmt.Errorf("predicate type %q is not an image signature", st.GetPredicateType())
		}
	}
	return nil
}

// Verify fetches the signature bundles of repo@digest and accepts the image
// if one of them verifies for signer. Only a bundle that verifies counts, so
// a foreign referrer can hide nothing and prove nothing.
func (c *Checker) Verify(ctx context.Context, cl *registry.Client, repo, digest string, signer Signer) error {
	bundles, err := FetchBundles(ctx, cl, repo, digest)
	if err != nil {
		return err
	}
	if len(bundles) == 0 {
		return ErrNoSignature
	}
	var errs []error
	for _, raw := range bundles {
		err := c.VerifyBundle(raw, digest, signer)
		if err == nil {
			return nil
		}
		var se *SetupError
		var fe *FetchError
		if errors.As(err, &se) || errors.As(err, &fe) {
			return err
		}
		errs = append(errs, err)
	}
	return fmt.Errorf("no signature of %s by %s: %w", digest, signer, errors.Join(errs...))
}

// FetchBundles returns the signature bundles stored as referrers of
// repo@digest: through the referrers API, or the fallback tag sha256-<hex>
// that cosign writes where the registry has no referrers API (ghcr.io).
// Manifests and blobs are checked against their digests.
func FetchBundles(ctx context.Context, cl *registry.Client, repo, digest string) ([][]byte, error) {
	if _, err := digestBytes(digest); err != nil {
		return nil, err
	}
	const index = "application/vnd.oci.image.index.v1+json"
	raw, err := getSmall(ctx, cl, repo, "referrers/"+digest, index)
	if registry.IsNotFound(err) {
		raw, err = getSmall(ctx, cl, repo, "manifests/"+strings.Replace(digest, ":", "-", 1), index)
	}
	if registry.IsNotFound(err) {
		return nil, nil
	}
	if err != nil {
		return nil, &FetchError{fmt.Errorf("referrers of %s: %w", digest, err)}
	}
	var idx struct {
		Manifests []registry.Descriptor `json:"manifests"`
	}
	if err := json.Unmarshal(raw, &idx); err != nil {
		// The registry sent something that is not a referrers index: a
		// fault in what it served, never a statement about the signer.
		return nil, &FetchError{fmt.Errorf("referrers of %s: %w", digest, err)}
	}
	var out [][]byte
	for _, d := range idx.Manifests {
		if len(out) >= maxCandidates {
			break
		}
		// A referrer or bundle that does not match its digest is skipped:
		// it can prove nothing. Any other failure is reported, so that a
		// network fault is never mistaken for a missing signature.
		raw, err := byDigest(ctx, cl, repo, "manifests/", d.Digest, "application/vnd.oci.image.manifest.v1+json")
		if errors.Is(err, errDigestMismatch) {
			continue
		}
		if err != nil {
			return nil, &FetchError{fmt.Errorf("referrer %s: %w", d.Digest, err)}
		}
		var m registry.Manifest
		if json.Unmarshal(raw, &m) != nil {
			continue
		}
		for _, l := range m.Layers {
			if !strings.HasPrefix(l.MediaType, bundleMediaType) {
				continue
			}
			b, err := byDigest(ctx, cl, repo, "blobs/", l.Digest, "*/*")
			if errors.Is(err, errDigestMismatch) {
				continue
			}
			if err != nil {
				return nil, &FetchError{fmt.Errorf("signature bundle %s: %w", l.Digest, err)}
			}
			if isSignatureBundle(b) {
				out = append(out, b)
			}
		}
	}
	return out, nil
}

func getSmall(ctx context.Context, cl *registry.Client, repo, path, accept string) ([]byte, error) {
	resp, err := cl.Get(ctx, repo, path, http.Header{"Accept": {accept}})
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, maxBundleBytes+1))
	if err != nil {
		return nil, err
	}
	if len(b) > maxBundleBytes {
		return nil, fmt.Errorf("%s is too large", path)
	}
	return b, nil
}

var errDigestMismatch = errors.New("content does not match its digest")

// byDigest fetches a manifest or blob by digest and checks it.
func byDigest(ctx context.Context, cl *registry.Client, repo, kind, digest, accept string) ([]byte, error) {
	if _, err := digestBytes(digest); err != nil {
		return nil, errDigestMismatch
	}
	b, err := getSmall(ctx, cl, repo, kind+digest, accept)
	if err != nil {
		return nil, err
	}
	if registry.Digest(b) != digest {
		return nil, errDigestMismatch
	}
	return b, nil
}

// isSignatureBundle reports, without verifying, whether raw is a message
// signature or a DSSE envelope with the cosign signature predicate.
func isSignatureBundle(raw []byte) bool {
	var top map[string]json.RawMessage
	if json.Unmarshal(raw, &top) != nil {
		return false
	}
	if _, ok := top["messageSignature"]; ok {
		return true
	}
	envRaw, ok := top["dsseEnvelope"]
	if !ok {
		return false
	}
	var env struct {
		Payload string `json:"payload"`
	}
	if json.Unmarshal(envRaw, &env) != nil {
		return false
	}
	payload, err := base64.StdEncoding.DecodeString(env.Payload)
	if err != nil {
		return false
	}
	var st struct {
		PredicateType string `json:"predicateType"`
	}
	return json.Unmarshal(payload, &st) == nil && st.PredicateType == SignPredicateType
}

func digestBytes(d string) ([]byte, error) {
	h, ok := strings.CutPrefix(d, "sha256:")
	raw, err := hex.DecodeString(h)
	if !ok || err != nil || len(raw) != 32 {
		return nil, fmt.Errorf("%q is not a sha256 digest", d)
	}
	return raw, nil
}
