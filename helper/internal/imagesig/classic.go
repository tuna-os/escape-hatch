package imagesig

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"

	protobundle "github.com/sigstore/protobuf-specs/gen/pb-go/bundle/v1"
	protocommon "github.com/sigstore/protobuf-specs/gen/pb-go/common/v1"
	protorekor "github.com/sigstore/protobuf-specs/gen/pb-go/rekor/v1"
	"github.com/sigstore/sigstore-go/pkg/bundle"
	"github.com/sigstore/sigstore-go/pkg/verify"
)

// A keyless signature in the classic format (tuna-os/escape-hatch#254)
// stores what a Sigstore bundle holds in annotations of its simple signing
// layer: the Fulcio certificate, and the transparency log evidence.
const (
	certificateAnnotation = "dev.sigstore.cosign/certificate"
	rekorBundleAnnotation = "dev.sigstore.cosign/bundle"
)

// classicBundleMediaType is the bundle version whose log evidence is an
// inclusion promise (a signed entry timestamp), the only evidence a classic
// signature carries.
const classicBundleMediaType = "application/vnd.dev.sigstore.bundle+json;version=0.1"

// VerifyClassic checks one classic signature of digest in image (host/repo)
// for signer. A key signer is checked with its key (ClassicSignature.Verify).
//
// A keyless signature is turned into the Sigstore bundle it stands for and
// checked as a bundle is (VerifyBundle): the same trust root, certificate
// identity, issuer, branch and source repository. It also needs a signed
// certificate timestamp from the trust root's certificate transparency log,
// as cosign does. The signature is over the payload, so the payload must
// then name digest and image, as a classic key signature must.
func (c *Checker) VerifyClassic(sig ClassicSignature, digest, image string, signer Signer) error {
	if signer.Key != nil {
		return sig.Verify(signer.Key, digest, image)
	}
	if c == nil || c.Roots == nil {
		return &SetupError{errors.New("signature check needs a Sigstore trust root")}
	}
	if _, err := digestBytes(digest); err != nil {
		return &FetchError{err}
	}
	p, err := parsePayload(sig.Payload)
	if err != nil {
		return err
	}
	b, err := sig.keylessBundle()
	if err != nil {
		return err
	}
	opts := c.Options
	if opts == nil {
		opts = append(c.options(), verify.WithSignedCertificateTimestamps(1))
	}
	if err := c.verifyKeyless(b, verify.WithArtifact(bytes.NewReader(sig.Payload)), signer, opts); err != nil {
		return err
	}
	return p.check(digest, image)
}

// keylessBundle is the Sigstore bundle a keyless classic signature stands
// for: a message signature over the payload, the leaf certificate, and the
// transparency log entry with its inclusion promise. A signature without
// log evidence gives a bundle without a log entry, which the verifier then
// refuses.
func (s ClassicSignature) keylessBundle() (*bundle.Bundle, error) {
	if len(s.Certificate) == 0 {
		return nil, errors.New("the signature has no certificate")
	}
	block, rest := pem.Decode(s.Certificate)
	if block == nil || block.Type != "CERTIFICATE" || len(bytes.TrimSpace(rest)) != 0 {
		return nil, &MalformedError{errors.New("the signature's certificate is not one PEM certificate")}
	}
	sum := sha256.Sum256(s.Payload)
	pb := &protobundle.Bundle{
		MediaType: classicBundleMediaType,
		VerificationMaterial: &protobundle.VerificationMaterial{
			Content: &protobundle.VerificationMaterial_X509CertificateChain{
				X509CertificateChain: &protocommon.X509CertificateChain{
					Certificates: []*protocommon.X509Certificate{{RawBytes: block.Bytes}},
				},
			},
		},
		Content: &protobundle.Bundle_MessageSignature{MessageSignature: &protocommon.MessageSignature{
			MessageDigest: &protocommon.HashOutput{Algorithm: protocommon.HashAlgorithm_SHA2_256, Digest: sum[:]},
			Signature:     s.Signature,
		}},
	}
	if len(s.RekorBundle) > 0 {
		e, err := rekorEntry(s.RekorBundle)
		if err != nil {
			return nil, &MalformedError{err}
		}
		pb.VerificationMaterial.TlogEntries = []*protorekor.TransparencyLogEntry{e}
	}
	b, err := bundle.NewBundle(pb)
	if err != nil {
		return nil, &MalformedError{fmt.Errorf("signature bundle: %w", err)}
	}
	if err := checkReadable(b); err != nil {
		return nil, err
	}
	return b, nil
}

// rekorEntry reads cosign's transparency log evidence: the entry body, its
// place in the log, and the log's signed entry timestamp over them. The
// verifier checks the timestamp with the log's key from the trust root, and
// that the entry records this signature, certificate and payload digest.
func rekorEntry(raw []byte) (*protorekor.TransparencyLogEntry, error) {
	var rb struct {
		SignedEntryTimestamp []byte `json:"SignedEntryTimestamp"`
		Payload              struct {
			Body           []byte `json:"body"`
			IntegratedTime int64  `json:"integratedTime"`
			LogIndex       int64  `json:"logIndex"`
			LogID          string `json:"logID"`
		} `json:"Payload"`
	}
	if err := json.Unmarshal(raw, &rb); err != nil {
		return nil, fmt.Errorf("transparency log evidence: %w", err)
	}
	logID, err := hex.DecodeString(rb.Payload.LogID)
	if err != nil || len(logID) == 0 || len(rb.SignedEntryTimestamp) == 0 || len(rb.Payload.Body) == 0 {
		return nil, errors.New("transparency log evidence is incomplete")
	}
	var kind struct {
		Kind       string `json:"kind"`
		APIVersion string `json:"apiVersion"`
	}
	if err := json.Unmarshal(rb.Payload.Body, &kind); err != nil || kind.Kind == "" || kind.APIVersion == "" {
		return nil, errors.New("transparency log entry has no kind")
	}
	return &protorekor.TransparencyLogEntry{
		LogIndex:          rb.Payload.LogIndex,
		LogId:             &protocommon.LogId{KeyId: logID},
		KindVersion:       &protorekor.KindVersion{Kind: kind.Kind, Version: kind.APIVersion},
		IntegratedTime:    rb.Payload.IntegratedTime,
		InclusionPromise:  &protorekor.InclusionPromise{SignedEntryTimestamp: rb.SignedEntryTimestamp},
		CanonicalizedBody: rb.Payload.Body,
	}, nil
}
