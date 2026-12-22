package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

// ── Signed custom images (escape-hatch #212) ────────────────────────────────
// A custom image is a ref the person typed, not one from the catalog. The
// engine installs it only after the bundled tunaos-media-helper verifies its
// signature with the requested keyless or pinned-key signer. The engine then
// pins the download to the digest that the helper checked, and the deployer
// refuses to fall back to the network for it (wootc.require_bundle=1), so no
// other bytes are installed than the ones that were checked.

// checkedImage is the helper's `signature` event.
type checkedImage struct {
	Image          string `json:"image"`
	SignedBy       string `json:"signedBy"`
	Method         string `json:"method"`
	Branch         string `json:"branch"`
	KeyPath        string `json:"keyPath"`
	KeySHA256      string `json:"keySha256"`
	SignedDigest   string `json:"signedDigest"`
	PlatformDigest string `json:"platformDigest"`
}

// customImageError is the helper's `error` event for a refused image.
type customImageError struct {
	Kind    string `json:"kind"`
	Message string `json:"message"`
	Reason  string `json:"reason"`
}

func (e *customImageError) Error() string { return e.Message }

var signerPattern = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$`)
var branchedSignerPattern = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}@[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$`)
var keySignerPattern = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}@[A-Za-z0-9_][A-Za-z0-9._-]{0,99}:[A-Za-z0-9._/-]+$`)
var keyHashPattern = regexp.MustCompile(`^[A-Fa-f0-9]{64}$`)

var digestPattern = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

type customImageSigner struct {
	SignedBy    string
	SignedByKey string
	KeySHA256   string
}

func (cfg InstallConfig) customImageSigner() customImageSigner {
	return customImageSigner{
		SignedBy:    cfg.SignedBy,
		SignedByKey: cfg.SignedByKey,
		KeySHA256:   strings.ToLower(cfg.KeySHA256),
	}
}

func (s customImageSigner) repository() (string, bool) {
	switch {
	case s.SignedBy != "" && s.SignedByKey == "" && s.KeySHA256 == "" && validSigner(s.SignedBy):
		repo, _, _ := strings.Cut(s.SignedBy, "@")
		return repo, true
	case s.SignedBy == "" && validKeySigner(s.SignedByKey) && keyHashPattern.MatchString(s.KeySHA256):
		repo, _, _ := strings.Cut(s.SignedByKey, "@")
		return repo, true
	default:
		return "", false
	}
}

// validSigner checks the cheap signer syntax; the helper checks the
// signature itself.
func validSigner(s string) bool {
	if !signerPattern.MatchString(s) && !branchedSignerPattern.MatchString(s) {
		return false
	}
	repo, branch, hasBranch := strings.Cut(s, "@")
	owner, name, _ := strings.Cut(repo, "/")
	if strings.Contains(owner, "--") || name == "." || name == ".." || strings.Contains(name, "..") {
		return false
	}
	return !hasBranch || (branch != "" && !strings.Contains(branch, "..") && !strings.HasSuffix(branch, ".") &&
		!strings.HasSuffix(branch, ".lock"))
}

func validKeySigner(s string) bool {
	if !keySignerPattern.MatchString(s) {
		return false
	}
	repo, rest, _ := strings.Cut(s, "@")
	owner, name, _ := strings.Cut(repo, "/")
	branch, keyPath, _ := strings.Cut(rest, ":")
	if strings.Contains(owner, "--") || name == "." || name == ".." || strings.Contains(name, "..") ||
		strings.Contains(branch, "..") || strings.HasSuffix(branch, ".") || strings.HasSuffix(branch, ".lock") ||
		len(keyPath) > 256 {
		return false
	}
	for _, part := range strings.Split(keyPath, "/") {
		if part == "" || part == "." || part == ".." {
			return false
		}
	}
	return true
}

// runCustomImageCheck is helperCheckImage, swappable so tests stand in the
// helper's answers.
var runCustomImageCheck = helperCheckImage

// mediaHelperPath is the bundled helper beside this engine.
var mediaHelperPath = func() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	name := "tunaos-media-helper"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	return filepath.Join(filepath.Dir(exe), name), nil
}

// helperCheckImage runs `tunaos-media-helper check-image` and reads its JSON
// Lines answer. Anything but one well-formed `signature` event for this
// image and signer is a refusal: the check fails closed.
func helperCheckImage(ctx context.Context, imageRef string, signer customImageSigner) (checkedImage, error) {
	helper, err := mediaHelperPath()
	if err != nil {
		return checkedImage{}, fmt.Errorf("finding the image check: %w", err)
	}
	if _, err := os.Stat(helper); err != nil {
		return checkedImage{}, fmt.Errorf("the image check (%s) is missing; install the app again", filepath.Base(helper))
	}
	var stdout bytes.Buffer
	args := []string{"check-image", "--image", imageRef}
	switch {
	case signer.SignedBy != "" && signer.SignedByKey == "" && signer.KeySHA256 == "" && validSigner(signer.SignedBy):
		args = append(args, "--signed-by", signer.SignedBy)
	case signer.SignedBy == "" && validKeySigner(signer.SignedByKey) && keyHashPattern.MatchString(signer.KeySHA256):
		args = append(args, "--signed-by-key", signer.SignedByKey, "--key-sha256", strings.ToLower(signer.KeySHA256))
	default:
		return checkedImage{}, errors.New("the image check needs exactly one valid signer")
	}
	cmd := exec.CommandContext(ctx, helper, args...)
	cmd.Stdout = &stdout
	runErr := cmd.Run()
	if err := ctx.Err(); err != nil {
		return checkedImage{}, err
	}
	return parseCheckImageOutput(stdout.Bytes(), runErr, imageRef, signer)
}

// parseCheckImageOutput is the testable core of helperCheckImage.
func parseCheckImageOutput(out []byte, runErr error, imageRef string, signer customImageSigner) (checkedImage, error) {
	var found *checkedImage
	repository, valid := signer.repository()
	if !valid {
		return checkedImage{}, errors.New("the image check needs exactly one valid signer")
	}
	expectedMethod, expectedBranch, expectedKeyPath, expectedKeySHA256 := "keyless", "main", "", ""
	if signer.SignedByKey != "" {
		expectedMethod = "key"
		_, rest, _ := strings.Cut(signer.SignedByKey, "@")
		expectedBranch, expectedKeyPath, _ = strings.Cut(rest, ":")
		expectedKeySHA256 = strings.ToLower(signer.KeySHA256)
	} else if _, branch, hasBranch := strings.Cut(signer.SignedBy, "@"); hasBranch {
		expectedBranch = branch
	}
	sc := bufio.NewScanner(bytes.NewReader(out))
	sc.Buffer(make([]byte, 64<<10), 1<<20)
	for sc.Scan() {
		line := bytes.TrimSpace(sc.Bytes())
		if len(line) == 0 {
			continue
		}
		var head struct {
			Event string `json:"event"`
		}
		if json.Unmarshal(line, &head) != nil {
			continue
		}
		switch head.Event {
		case "error":
			var e customImageError
			if err := json.Unmarshal(line, &e); err != nil || e.Message == "" {
				return checkedImage{}, errors.New("the image check failed")
			}
			return checkedImage{}, &e
		case "signature":
			if found != nil {
				return checkedImage{}, errors.New("the image check returned more than one signature")
			}
			var c checkedImage
			if err := json.Unmarshal(line, &c); err != nil {
				return checkedImage{}, fmt.Errorf("reading the image check: %w", err)
			}
			found = &c
		}
	}
	if err := sc.Err(); err != nil {
		return checkedImage{}, fmt.Errorf("reading the image check: %w", err)
	}
	if runErr != nil {
		return checkedImage{}, fmt.Errorf("the image check failed: %w", runErr)
	}
	if found == nil {
		return checkedImage{}, errors.New("the image check gave no answer")
	}
	keySHA256Matches := found.KeySHA256 == expectedKeySHA256
	if expectedKeySHA256 != "" {
		keySHA256Matches = keyHashPattern.MatchString(found.KeySHA256) &&
			strings.EqualFold(found.KeySHA256, expectedKeySHA256)
	}
	if found.Image != imageRef || !strings.EqualFold(found.SignedBy, repository) ||
		found.Method != expectedMethod || found.Branch != expectedBranch ||
		found.KeyPath != expectedKeyPath || !keySHA256Matches ||
		!digestPattern.MatchString(found.PlatformDigest) {
		return checkedImage{}, errors.New("the image check did not match the requested image and signer")
	}
	return *found, nil
}

// pinnedRef is imageRef's repository at digest: what the engine downloads
// once the helper checked that digest.
func pinnedRef(imageRef, digest string) (string, error) {
	host, repo, _, err := registryRef(imageRef)
	if err != nil {
		return "", err
	}
	if !digestPattern.MatchString(digest) {
		return "", fmt.Errorf("not a sha256 digest: %q", digest)
	}
	return host + "/" + repo + "@" + digest, nil
}

// imageSources says which images this installer trusts without a signature
// check. A nil reader is a source that holds no image.
type imageSources struct {
	// catalog is the images.json override or the compiled brand catalog,
	// with its experimental entries (policyCatalogAt).
	catalog func() ([]Image, error)
	bundle  func() *BundleInfo
	managed func() (ManagedPolicy, error)
}

// trust reports whether ref needs no signature: the catalog lists it, the
// installer shipped with it, or the organization's AllowedImages allows it.
// A source that exists but cannot be read is an error, never trust.
func (s imageSources) trust(ref string) (bool, error) {
	var catalog []Image
	var err error
	if s.catalog != nil {
		if catalog, err = s.catalog(); err != nil {
			return false, fmt.Errorf("read image catalogue: %w", err)
		}
	}
	for _, img := range catalog {
		if img.ImageRef == ref {
			return true, nil
		}
	}
	if s.bundle != nil {
		// A "predownload" bundle records an earlier choice of the person.
		if b := s.bundle(); b != nil && b.Source != "predownload" && b.Image == ref {
			return true, nil
		}
	}
	if s.managed == nil {
		return false, nil
	}
	m, err := s.managed()
	if err != nil {
		return false, err
	}
	return m.restrictsImages() && m.allowsRef(ref, catalog), nil
}

// withDefaultSigner names the signer of an image that no source trusts and
// for which the caller gave none: the GitHub repository with the image's own
// name. The helper has the same rule (imagesig.DefaultSigner). Only
// ghcr.io/owner/name:tag has a default. A quay.io owner is not a GitHub
// owner, and a longer path does not say which repository built the image.
// customImageGate and the signature check then apply as for a given signer.
func withDefaultSigner(cfg InstallConfig, sources imageSources) (InstallConfig, error) {
	if cfg.SignedBy != "" || cfg.SignedByKey != "" || cfg.KeySHA256 != "" {
		return cfg, nil
	}
	if cfg.ImageRef == "" {
		return cfg, errors.New("no image was given")
	}
	trusted, err := sources.trust(cfg.ImageRef)
	if err != nil || trusted {
		return cfg, err
	}
	host, repo, ref, err := registryRef(cfg.ImageRef)
	if err != nil {
		return cfg, err
	}
	if strings.Contains(cfg.ImageRef, "@") {
		return cfg, fmt.Errorf("%s names a digest; give the image with a tag, such as ghcr.io/owner/name:latest", cfg.ImageRef)
	}
	if host != "ghcr.io" || !validSigner(repo) {
		return cfg, fmt.Errorf("%s does not say which GitHub repository signed it; name the repository with --signed-by or --signed-by-key", cfg.ImageRef)
	}
	// registryRef reads a missing tag as latest.
	if cfg.ImageRef != host+"/"+repo+":"+ref {
		return cfg, fmt.Errorf("%s has no tag; give one, such as %s/%s:latest", cfg.ImageRef, host, repo)
	}
	cfg.SignedBy = repo
	return cfg, nil
}

// customImageGate refuses custom signers where custom images are not offered:
// the alpha channel, and branded installers (hideCustomImage).
func customImageGate(cfg InstallConfig, pol SupportPolicy) error {
	signer := cfg.customImageSigner()
	hasSigner := cfg.SignedBy != "" || cfg.SignedByKey != "" || cfg.KeySHA256 != ""
	if !hasSigner {
		return nil
	}
	if _, ok := signer.repository(); !ok {
		return errors.New("give either -signed-by owner/name[@branch] or -signed-by-key owner/name@branch:path with -key-sha256 as 64 hex digits")
	}
	if !pol.CustomImageAllowed {
		return fmt.Errorf("this installer does not install custom images (%s channel)", pol.Channel)
	}
	if _, _, ref, err := registryRef(cfg.ImageRef); err != nil {
		return err
	} else if strings.HasPrefix(ref, "sha256:") {
		return errors.New("a signed custom image needs a tag, such as ghcr.io/owner/name:latest, so later updates can follow it")
	}
	return nil
}

// requireBundleCmdline tells the deployer to install a signed custom image
// only from the bundle that the engine checked and downloaded, never from
// the network. bundle.json records the signer for menus without it.
func requireBundleCmdline(cfg InstallConfig) string {
	if cfg.SignedBy == "" && cfg.SignedByKey == "" && cfg.KeySHA256 == "" {
		return ""
	}
	return " wootc.require_bundle=1"
}
