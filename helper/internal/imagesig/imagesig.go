// Package imagesig checks that a custom image was signed by a GitHub
// repository the user names (tuna-os/escape-hatch#212, #236).
//
// A catalog image is trusted because TunaOS built and qualified it. A custom
// image is not: the user picks it. What the helper can still promise is that
// the image is the one the named repository signed, and not a copy someone
// else pushed under a similar name. A signer is one of two kinds.
//
// Keyless: a cosign signature (a Sigstore bundle stored as an OCI referrer
// of the image, or a classic signature in the sha256-<hex>.sig tag with its
// certificate and log evidence, see classic.go) whose certificate says:
//
//   - the signing workflow is a file in the named repository, run on the
//     named branch, main by default (certificate identity);
//   - GitHub Actions issued the identity (OIDC issuer);
//   - the run belonged to the named repository, on that branch (Fulcio
//     extensions source repository URI and source repository ref).
//
// Key (keysig.go): a cosign signature made with a key pair whose public key
// is a file on a named branch of the named repository. The helper fetches
// that file itself, refuses it unless its SHA-256 is the one the caller
// pinned, and checks the signature with it.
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

// MainBranch is the branch a signer means when it names none.
const MainBranch = "main"

// MainRef is the ref of MainBranch.
const MainRef = "refs/heads/" + MainBranch

// SignPredicateType is the predicate of a cosign 3 image signature: an
// in-toto statement about the image, not a message signature.
const SignPredicateType = "https://sigstore.dev/cosign/sign/v1"

// bundleMediaType is the layer that carries a Sigstore bundle.
const bundleMediaType = "application/vnd.dev.sigstore.bundle"

// maxBundleBytes caps a fetched Sigstore bundle. Real bundles are a few KiB.
const maxBundleBytes = 4 << 20

// predicateAnnotation is what cosign writes on a referrer to say what its
// bundle states.
const predicateAnnotation = "dev.sigstore.bundle.predicateType"

// maxCandidates caps how many referrer bundles are tried. An image has one
// signature per build; a long list is junk.
const maxCandidates = 32

// GitHub owner, repository and branch names: an owner is letters, digits
// and single hyphens; a repository is letters, digits, '.', '_' and '-'. A
// branch is taken from the same characters as a repository, without a
// leading '.' or '-' (see validBranch); a branch with '/' is not accepted.
var (
	ownerRE  = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$`)
	repoRE   = regexp.MustCompile(`^[A-Za-z0-9._-]{1,100}$`)
	branchRE = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$`)
)

// Signer is the GitHub repository that must have signed the image, and how.
type Signer struct {
	Owner, Repo string
	// Branch is the branch the signing run was on (keyless), or the branch
	// the key file is read from (key). It is never "".
	Branch string
	// Workflow, when set, is the one workflow file (".github/workflows/x.yml")
	// the keyless certificate must name; "" accepts any workflow file of the
	// repository. It does not apply to a key signer.
	Workflow string
	// Key is nil for a keyless signer.
	Key *Key
}

// CatalogSigner is the signer of the catalog images: the reusable build
// workflow of tuna-os/tunaOS on main. It mirrors trustedSigners in
// catalog/catalog.json (a test keeps the two equal).
var CatalogSigner = Signer{Owner: "tuna-os", Repo: "tunaOS", Branch: MainBranch, Workflow: ".github/workflows/reusable-build-image.yml"}

// ParseSigner reads a keyless signer, "OWNER/REPO" or "OWNER/REPO@BRANCH"
// (a github.com/ prefix or URL is accepted). Without a branch it is main.
func ParseSigner(s string) (Signer, error) {
	orig := s
	s = strings.TrimSpace(s)
	s = strings.TrimPrefix(s, "https://")
	s = strings.TrimPrefix(s, "github.com/")
	s = strings.TrimSuffix(s, "/")
	branch := MainBranch
	if repo, b, ok := strings.Cut(s, "@"); ok {
		if !validBranch(b) {
			return Signer{}, fmt.Errorf("%q does not name a branch that the app accepts; write it as owner/repository@branch", strings.TrimSpace(orig))
		}
		s, branch = repo, b
	}
	owner, repo, ok := strings.Cut(s, "/")
	if !ok || !validOwner(owner) || !validRepo(repo) {
		return Signer{}, fmt.Errorf("%q is not a GitHub repository; write it as owner/repository", s)
	}
	return Signer{Owner: owner, Repo: repo, Branch: branch}, nil
}

func validOwner(o string) bool { return ownerRE.MatchString(o) && !strings.Contains(o, "--") }
func validRepo(r string) bool  { return repoRE.MatchString(r) && r != "." && r != ".." }

// validBranch accepts a git branch name of one path component.
func validBranch(b string) bool {
	return branchRE.MatchString(b) && !strings.Contains(b, "..") && !strings.HasSuffix(b, ".") && !strings.HasSuffix(b, ".lock")
}

// String is "owner/repo", the repository alone.
func (s Signer) String() string { return s.Owner + "/" + s.Repo }

// Spec is the signer as the caller wrote it: "owner/repo" for a keyless
// signer on main, "owner/repo@branch" for another branch, and
// "owner/repo@branch:path" for a key.
func (s Signer) Spec() string {
	switch {
	case s.Key != nil:
		return s.String() + "@" + s.branch() + ":" + s.Key.Path
	case s.branch() != MainBranch:
		return s.String() + "@" + s.branch()
	}
	return s.String()
}

func (s Signer) branch() string {
	if s.Branch == "" {
		return MainBranch
	}
	return s.Branch
}

// Ref is the git ref of the signer's branch.
func (s Signer) Ref() string { return "refs/heads/" + s.branch() }

// URL is the repository's address, as the certificate records it.
func (s Signer) URL() string { return "https://github.com/" + s.String() }

// IdentityRegexp matches a workflow file of the repository at the signer's
// branch, or only Workflow when it is set. GitHub names are not case sensitive, so the owner and repository
// part is matched without case.
func (s Signer) IdentityRegexp() string {
	if s.Workflow != "" {
		return `^https://github\.com/(?i:` + regexp.QuoteMeta(s.String()) + `)/` + regexp.QuoteMeta(s.Workflow) + `@` + regexp.QuoteMeta(s.Ref()) + `$`
	}
	return `^https://github\.com/(?i:` + regexp.QuoteMeta(s.String()) + `)/\.github/workflows/[A-Za-z0-9._-]+\.ya?ml@` + regexp.QuoteMeta(s.Ref()) + `$`
}

// Checker verifies bundles against a trust root.
type Checker struct {
	// Roots is the Sigstore trust anchor. Nil fails closed.
	Roots root.TrustedMaterial
	// Options overrides the verifier strictness. Nil means a transparency
	// log entry plus an observer timestamp, as for installer images.
	Options []verify.VerifierOption
	// KeyBase is where key files are read; "" means RawBase. Tests point
	// it at a fake.
	KeyBase string
	// HTTP fetches key files; nil means http.DefaultClient.
	HTTP *http.Client
	// Platform is the build that Resolve picks, "linux/amd64" or
	// "linux/arm64". An image that is one manifest must then be for that
	// processor. "" picks the Platform constant and does not read what a
	// single manifest is for.
	Platform string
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

// MalformedError is signature data from the registry that cannot be read as
// a signature. It says nothing about who signed the image, so a caller
// reports it as a network fault, as a FetchError. It is not a FetchError
// because it does not end the search: another signature can still pass.
type MalformedError struct{ Err error }

func (e *MalformedError) Error() string { return e.Err.Error() }
func (e *MalformedError) Unwrap() error { return e.Err }

// VerifyBundle checks one Sigstore bundle: it signs digest, and a run of
// signer's branch made it. For a key signer it checks the bundle with the
// key instead (see verifyKeyBundle).
func (c *Checker) VerifyBundle(raw []byte, digest string, signer Signer) error {
	if signer.Key != nil {
		return verifyKeyBundle(raw, digest, signer.Key)
	}
	if c == nil || c.Roots == nil {
		return &SetupError{errors.New("signature check needs a Sigstore trust root")}
	}
	sum, err := digestBytes(digest)
	if err != nil {
		return &FetchError{err}
	}
	b, err := parseBundle(raw)
	if err != nil {
		return err
	}
	if err := c.verifyKeyless(b, verify.WithArtifactDigest("sha256", sum), signer, c.options()); err != nil {
		return err
	}
	return checkPredicate(b)
}

// parseBundle reads a Sigstore bundle. An error is a MalformedError.
func parseBundle(raw []byte) (*bundle.Bundle, error) {
	var b bundle.Bundle
	if err := b.UnmarshalJSON(raw); err != nil {
		return nil, &MalformedError{fmt.Errorf("signature bundle: %w", err)}
	}
	if err := checkReadable(&b); err != nil {
		return nil, err
	}
	return &b, nil
}

// checkReadable refuses a bundle whose certificate, signature or signed
// statement cannot be read, which the verifier would report like a signature
// that does not pass.
func checkReadable(b *bundle.Bundle) error {
	if _, err := b.VerificationContent(); err != nil {
		return &MalformedError{fmt.Errorf("signature bundle: %w", err)}
	}
	sc, err := b.SignatureContent()
	if err != nil {
		return &MalformedError{fmt.Errorf("signature bundle: %w", err)}
	}
	if len(sc.Signature()) == 0 {
		return &MalformedError{errors.New("signature bundle: the signature is empty")}
	}
	if m := sc.MessageSignatureContent(); m != nil && len(m.Digest()) == 0 {
		return &MalformedError{errors.New("signature bundle: the message has no digest")}
	}
	if b.GetDsseEnvelope() == nil {
		return nil
	}
	env, err := b.Envelope()
	if err != nil {
		return &MalformedError{fmt.Errorf("signature bundle: %w", err)}
	}
	st, err := env.Statement()
	if err != nil {
		return &MalformedError{fmt.Errorf("signed statement: %w", err)}
	}
	if st.GetPredicateType() == "" {
		return &MalformedError{errors.New("signed statement: it has no predicate type")}
	}
	return nil
}

// verifyKeyless checks a keyless signature against the trust root with
// opts: it signs artifact, and its certificate is of a run of signer's
// branch in signer's repository, issued by GitHub Actions.
func (c *Checker) verifyKeyless(b *bundle.Bundle, artifact verify.ArtifactPolicyOption, signer Signer, opts []verify.VerifierOption) error {
	sanRE, err := regexp.Compile(signer.IdentityRegexp())
	if err != nil {
		return &SetupError{err}
	}
	id := verify.CertificateIdentity{
		SubjectAlternativeName: verify.SubjectAlternativeNameMatcher{Regexp: *sanRE},
		Issuer:                 verify.IssuerMatcher{Issuer: Issuer},
		Extensions:             certificate.Extensions{SourceRepositoryRef: signer.Ref()},
	}
	v, err := verify.NewVerifier(c.Roots, opts...)
	if err != nil {
		return &SetupError{fmt.Errorf("signature verifier: %w", err)}
	}
	res, err := v.Verify(b, verify.NewPolicy(artifact, verify.WithCertificateIdentity(id)))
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
	return nil
}

// checkPredicate refuses a DSSE bundle that is not an image signature. Any
// attestation about the digest verifies; it is a signature of the image
// only as a message signature or with the cosign predicate.
func checkPredicate(b *bundle.Bundle) error {
	if b.GetDsseEnvelope() == nil {
		return nil
	}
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
	return nil
}

// Verify fetches the signatures of host/repo@digest and accepts the image
// if one of them verifies for signer. Only a signature that verifies
// counts, so a foreign referrer can hide nothing and prove nothing. A key
// signer must have its key loaded (LoadKey) first.
//
// A keyless signature is read from the Sigstore bundles first, then from the
// classic sha256-<hex>.sig tag (tuna-os/escape-hatch#254), which is read
// only when no bundle passes. Both are held to the same certificate rules.
//
// Signature data that cannot be read does not end the search. When nothing
// passes, the error is then a MalformedError and never ErrNoSignature.
func (c *Checker) Verify(ctx context.Context, cl *registry.Client, host, repo, digest string, signer Signer) error {
	bundles, malformed, err := FetchBundles(ctx, cl, repo, digest)
	if err != nil {
		return err
	}
	var errs []error
	if malformed != nil {
		errs = append(errs, malformed)
	}
	var classic []ClassicSignature
	fetchClassic := func() error {
		if classic, malformed, err = FetchClassic(ctx, cl, repo, digest); err != nil {
			return err
		}
		if malformed != nil {
			errs = append(errs, malformed)
		}
		if len(bundles) == 0 && len(classic) == 0 && len(errs) == 0 {
			return ErrNoSignature
		}
		return nil
	}
	if signer.Key != nil {
		if signer.Key.public == nil {
			return &SetupError{errors.New("the signing key was not loaded")}
		}
		if err := fetchClassic(); err != nil {
			return err
		}
	}
	// try reports whether err ends the search: a pass, or a fault that is
	// not a statement about the signer.
	try := func(err error) bool {
		if err == nil {
			return true
		}
		var se *SetupError
		var fe *FetchError
		if errors.As(err, &se) || errors.As(err, &fe) {
			return true
		}
		errs = append(errs, err)
		return false
	}
	for _, sig := range classic {
		err := sig.Verify(signer.Key, digest, host+"/"+repo)
		if err == nil {
			return nil
		}
		errs = append(errs, err)
	}
	for _, raw := range bundles {
		if err := c.VerifyBundle(raw, digest, signer); try(err) {
			return err
		}
	}
	if signer.Key == nil {
		if err := fetchClassic(); err != nil {
			return err
		}
		for _, sig := range classic {
			if err := c.VerifyClassic(sig, digest, host+"/"+repo, signer); try(err) {
				return err
			}
		}
	}
	return fmt.Errorf("no signature of %s by %s: %w", digest, signer.Spec(), errors.Join(errs...))
}

// FetchBundles returns the signature bundles stored as referrers of
// repo@digest: through the referrers API, or the fallback tag sha256-<hex>
// that cosign writes where the registry has no referrers API (ghcr.io).
// Manifests and blobs are checked against their digests.
//
// malformed is the first referrer or bundle that differs from its digest or
// cannot be read, or nil. It is apart from the bundles, so that it does not
// use up maxCandidates and hide a good signature.
func FetchBundles(ctx context.Context, cl *registry.Client, repo, digest string) (bundles [][]byte, malformed *MalformedError, err error) {
	if _, err := digestBytes(digest); err != nil {
		return nil, nil, err
	}
	const index = "application/vnd.oci.image.index.v1+json"
	raw, err := getSmall(ctx, cl, repo, "referrers/"+digest, index)
	if registry.IsNotFound(err) {
		raw, err = getSmall(ctx, cl, repo, "manifests/"+strings.Replace(digest, ":", "-", 1), index)
	}
	if registry.IsNotFound(err) {
		return nil, nil, nil
	}
	if err != nil {
		return nil, nil, RegistryFault("referrers of", digest, err)
	}
	var idx struct {
		Manifests []registry.Descriptor `json:"manifests"`
	}
	if err := json.Unmarshal(raw, &idx); err != nil {
		// The registry sent something that is not a referrers index: a
		// fault in what it served, never a statement about the signer.
		return nil, nil, &FetchError{fmt.Errorf("referrers of %s: %w", digest, err)}
	}
	for _, d := range idx.Manifests {
		if len(bundles) >= maxCandidates {
			break
		}
		// An attestation, such as an SBOM, is stored the same way as a
		// signature and can be many MiB. The index says what each one is, so
		// only signatures are downloaded. A wrong label can only hide a
		// referrer, which the registry can also do by not listing it.
		if p := d.Annotations[predicateAnnotation]; p != "" && p != SignPredicateType {
			continue
		}
		// A referrer or bundle that does not match its digest can prove
		// nothing, but the image is not unsigned. Any other failure ends
		// the search, so that a network fault is never mistaken for a
		// missing signature.
		raw, err := byDigest(ctx, cl, repo, "manifests/", d.Digest, "application/vnd.oci.image.manifest.v1+json")
		if errors.Is(err, errDigestMismatch) {
			malformed = firstMalformed(malformed, "referrer", d.Digest, err)
			continue
		}
		if err != nil {
			return nil, nil, RegistryFault("referrer", d.Digest, err)
		}
		var m registry.Manifest
		if err := json.Unmarshal(raw, &m); err != nil {
			malformed = firstMalformed(malformed, "referrer", d.Digest, err)
			continue
		}
		for _, l := range m.Layers {
			if !strings.HasPrefix(l.MediaType, bundleMediaType) {
				continue
			}
			// A registry that gives no label: too large to be a signature,
			// which leaves the other referrers to be read.
			if l.Size > maxBundleBytes {
				malformed = firstMalformed(malformed, "signature bundle", l.Digest, errors.New("it is too large"))
				continue
			}
			b, err := byDigest(ctx, cl, repo, "blobs/", l.Digest, "*/*")
			if errors.Is(err, errDigestMismatch) {
				malformed = firstMalformed(malformed, "signature bundle", l.Digest, err)
				continue
			}
			if err != nil {
				return nil, nil, RegistryFault("signature bundle", l.Digest, err)
			}
			if !isSignatureBundle(b) {
				continue
			}
			if _, err := parseBundle(b); err != nil {
				malformed = firstMalformed(malformed, "signature bundle", l.Digest, err)
				continue
			}
			bundles = append(bundles, b)
		}
	}
	return bundles, malformed, nil
}

// firstMalformed keeps the first piece of malformed signature data: one is
// enough to tell the cause, and a registry can list any number.
func firstMalformed(first *MalformedError, what, digest string, err error) *MalformedError {
	if first != nil {
		return first
	}
	return &MalformedError{fmt.Errorf("%s %s: %w", what, digest, err)}
}

// RegistryFault is a failure to read what a digest names: a manifest that the
// request or an index pins, or the signatures of one. It hides the HTTP
// status: a 404 or 403 here is a fault of the registry and does not say that
// the image was not found. Only the manifest that the user named can say that.
func RegistryFault(what, digest string, err error) *FetchError {
	return &FetchError{fmt.Errorf("%s %s: %v", what, digest, err)}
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
// signature or a DSSE envelope with the cosign signature predicate. Only a
// bundle that names another predicate, such as an SBOM attestation, is not
// one: a malformed bundle counts, so that it is reported (parseBundle) and
// the image does not pass for unsigned.
func isSignatureBundle(raw []byte) bool {
	var top map[string]json.RawMessage
	if json.Unmarshal(raw, &top) != nil {
		return true
	}
	envRaw, ok := top["dsseEnvelope"]
	if !ok {
		return true
	}
	var env struct {
		Payload string `json:"payload"`
	}
	if json.Unmarshal(envRaw, &env) != nil {
		return true
	}
	payload, err := base64.StdEncoding.DecodeString(env.Payload)
	if err != nil {
		return true
	}
	var st struct {
		PredicateType string `json:"predicateType"`
	}
	if json.Unmarshal(payload, &st) != nil {
		return true
	}
	return st.PredicateType == "" || st.PredicateType == SignPredicateType
}

func digestBytes(d string) ([]byte, error) {
	h, ok := strings.CutPrefix(d, "sha256:")
	raw, err := hex.DecodeString(h)
	if !ok || err != nil || len(raw) != 32 {
		return nil, fmt.Errorf("%q is not a sha256 digest", d)
	}
	return raw, nil
}
