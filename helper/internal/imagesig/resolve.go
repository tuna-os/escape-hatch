package imagesig

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/tuna-os/media-writer/helper/internal/registry"
)

// Platform is the platform a custom image is built for when the caller names
// none.
const Platform = "linux/amd64"

// Hosts are the registries a custom image may come from. The helper reads
// them anonymously: ghcr.io with its /token address, quay.io through the
// Bearer challenge it sends. Any other registry is refused.
var Hosts = []string{"ghcr.io", "quay.io"}

// HostList is Hosts for a message: "ghcr.io or quay.io".
func HostList() string { return strings.Join(Hosts, " or ") }

// Resolved is a custom image after its signature was checked.
type Resolved struct {
	// Image is the reference as the user gave it, with its tag
	// (ghcr.io/owner/name:tag).
	Image string
	Host  string // ghcr.io or quay.io
	Repo  string // owner/name
	Tag   string
	// SignedDigest is the manifest the signature covers: the index, or the
	// platform manifest when only that is signed.
	SignedDigest string
	// IndexDigest is the index the tag named, or "" for a single manifest.
	IndexDigest string
	// PlatformDigest is the platform manifest to build. It is SignedDigest or
	// an entry of the signed index, so the signature covers it.
	PlatformDigest string
	Signer         Signer
	// CompressedSize is the sum of the platform manifest's layer sizes,
	// for the free space check.
	CompressedSize int64
}

func layerBytes(m *registry.Manifest) int64 {
	var n int64
	for _, l := range m.Layers {
		n += l.Size
	}
	return n
}

// ParseRef reads HOST/OWNER/NAME[:TAG], where HOST is one of Hosts. The tag
// defaults to latest. A digest reference is refused: the engine resolves a
// tag, and the helper pins the digest it checked.
func ParseRef(ref string) (host, repo, tag string, err error) {
	s := strings.TrimSpace(ref)
	s = strings.TrimPrefix(s, "docker://")
	var rest string
	for _, h := range Hosts {
		if r, ok := strings.CutPrefix(s, h+"/"); ok {
			host, rest = h, r
			break
		}
	}
	if host == "" {
		return "", "", "", fmt.Errorf("%q is not on %s; only images there can be checked", ref, HostList())
	}
	if strings.Contains(rest, "@") {
		return "", "", "", fmt.Errorf("%q names a digest; give the tag instead", ref)
	}
	repo, tag = rest, "latest"
	if slash := strings.LastIndex(rest, "/"); slash >= 0 {
		if colon := strings.LastIndex(rest[slash:], ":"); colon >= 0 {
			repo, tag = rest[:slash+colon], rest[slash+colon+1:]
		}
	}
	if !strings.Contains(repo, "/") || tag == "" || repo != strings.ToLower(repo) {
		return "", "", "", fmt.Errorf("%q is not an image reference like %s/owner/name:tag", ref, host)
	}
	for _, part := range strings.Split(repo, "/") {
		if part == "" || strings.Trim(part, "abcdefghijklmnopqrstuvwxyz0123456789._-") != "" {
			return "", "", "", fmt.Errorf("%q is not an image reference like %s/owner/name:tag", ref, host)
		}
	}
	if strings.Trim(tag, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") != "" || len(tag) > 128 {
		return "", "", "", fmt.Errorf("%q has a tag that is not valid", ref)
	}
	return host, repo, tag, nil
}

// DefaultSigner is the signer of an image for which the caller names none:
// the GitHub repository with the image's own name, keyless on main. Only
// ghcr.io/owner/name has one. A quay.io owner is not a GitHub owner, and a
// longer path does not say which repository built it.
func DefaultSigner(ref string) (Signer, error) {
	host, repo, _, err := ParseRef(ref)
	if err != nil {
		return Signer{}, err
	}
	if host != "ghcr.io" {
		return Signer{}, fmt.Errorf("an image on %s does not name a GitHub repository", host)
	}
	return ParseSigner(repo)
}

// Resolve reads the tag once, checks the signature of what it names, and
// returns the digests to build from. An index is accepted when the index is
// signed or, failing that, its entry for c.Platform is. cl reads the registry that
// ref names. For a key signer, the key is fetched and checked first.
func (c *Checker) Resolve(ctx context.Context, cl *registry.Client, ref string, signer Signer) (*Resolved, error) {
	return c.resolve(ctx, cl, ref, "", signer)
}

// ResolvePinned is Resolve for the manifest digest pin instead of the
// manifest that the tag names now. The tag stays in Image: the installed
// system follows the tag for its updates. A caller that knows which bytes
// were checked elsewhere (the Bootables catalog) uses it, so that a tag
// that moved since then does not change what is built.
func (c *Checker) ResolvePinned(ctx context.Context, cl *registry.Client, ref, pin string, signer Signer) (*Resolved, error) {
	if _, err := digestBytes(pin); err != nil {
		return nil, err
	}
	return c.resolve(ctx, cl, ref, pin, signer)
}

func (c *Checker) resolve(ctx context.Context, cl *registry.Client, ref, pin string, signer Signer) (*Resolved, error) {
	host, repo, tag, err := ParseRef(ref)
	if err != nil {
		return nil, err
	}
	manifest := tag
	if pin != "" {
		manifest = pin
	}
	if signer.Key != nil {
		base := c.KeyBase
		if base == "" {
			base = RawBase
		}
		if signer, err = LoadKey(ctx, c.HTTP, base, signer); err != nil {
			return nil, err
		}
	}
	m, top, err := cl.Manifest(ctx, repo, manifest)
	if err != nil {
		return nil, &FetchError{err}
	}
	r := &Resolved{Image: host + "/" + repo + ":" + tag, Host: host, Repo: repo, Tag: tag, Signer: signer}
	if len(m.Manifests) == 0 {
		if err := c.Verify(ctx, cl, host, repo, top, signer); err != nil {
			return nil, err
		}
		if c.Platform != "" {
			if err := checkArchitecture(ctx, cl, repo, m, c.Platform); err != nil {
				return nil, fmt.Errorf("%s: %w", r.Image, err)
			}
		}
		r.SignedDigest, r.PlatformDigest, r.CompressedSize = top, top, layerBytes(m)
		return r, nil
	}
	platform := c.Platform
	if platform == "" {
		platform = Platform
	}
	pick := registry.PickPlatform(m.Manifests, platform)
	if pick == nil {
		return nil, fmt.Errorf("%s has no %s image: %w", r.Image, platform, registry.PlatformNotFound)
	}
	r.IndexDigest, r.PlatformDigest = top, pick.Digest
	pm, _, err := cl.Manifest(ctx, repo, pick.Digest)
	if err != nil {
		return nil, RegistryFault("platform manifest", pick.Digest, err)
	}
	if len(pm.Manifests) > 0 {
		return nil, fmt.Errorf("%s@%s is an index, not a platform manifest: %w", repo, pick.Digest, registry.PlatformNotFound)
	}
	r.CompressedSize = layerBytes(pm)
	indexErr := c.Verify(ctx, cl, host, repo, top, signer)
	var fe *FetchError
	var se *SetupError
	if errors.As(indexErr, &fe) || errors.As(indexErr, &se) {
		return nil, indexErr
	}
	if indexErr == nil {
		r.SignedDigest = top
		return r, nil
	}
	if err := c.Verify(ctx, cl, host, repo, pick.Digest, signer); err != nil {
		if errors.As(err, &fe) || errors.As(err, &se) {
			return nil, err
		}
		return nil, JoinFailures(indexErr, err)
	}
	r.SignedDigest = pick.Digest
	return r, nil
}

// checkArchitecture reads the configuration of a single manifest, which the
// signed digest covers, and refuses one that is not for platform.
func checkArchitecture(ctx context.Context, cl *registry.Client, repo string, m *registry.Manifest, platform string) error {
	b, err := byDigest(ctx, cl, repo, "blobs/", m.Config.Digest, "*/*")
	if err != nil {
		return RegistryFault("image configuration", m.Config.Digest, err)
	}
	var cfg struct {
		Architecture string `json:"architecture"`
	}
	if err := json.Unmarshal(b, &cfg); err != nil {
		return RegistryFault("image configuration", m.Config.Digest, err)
	}
	if "linux/"+cfg.Architecture != platform {
		return fmt.Errorf("the image is for %q, not %s: %w", cfg.Architecture, platform, registry.PlatformNotFound)
	}
	return nil
}

// JoinFailures is the failure of an image of which neither the index nor the
// platform manifest passed. The image has no signature (ErrNoSignature) only
// when neither has one; otherwise the other failure is the cause.
func JoinFailures(index, platform error) error {
	switch {
	case errors.Is(index, ErrNoSignature):
		return platform
	case errors.Is(platform, ErrNoSignature):
		return index
	}
	return errors.Join(index, platform)
}
