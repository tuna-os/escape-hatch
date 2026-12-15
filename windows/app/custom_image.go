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
// A custom image is a ref the person typed, not one from the catalog. With
// InstallConfig.SignedBy set, the engine installs it only when the main
// branch of that GitHub repository signed it (keyless cosign, as the Linux
// helper checks for a custom ISO). The bundled tunaos-media-helper does the
// check: it is the same code the Linux app uses, and it already ships beside
// wootc-engine.exe for USB writing. The engine then pins the download to the
// digest that the helper checked, and the deployer refuses to fall back to
// the network for it (wootc.require_bundle=1), so no other bytes are
// installed than the ones that were checked.

// checkedImage is the helper's `signature` event.
type checkedImage struct {
	Image          string `json:"image"`
	SignedBy       string `json:"signedBy"`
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

var digestPattern = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

// validSigner is the cheap shape check before anything runs; the helper
// checks the signature itself.
func validSigner(s string) bool {
	return signerPattern.MatchString(s) && !strings.Contains(s, "..")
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
func helperCheckImage(ctx context.Context, imageRef, signedBy string) (checkedImage, error) {
	helper, err := mediaHelperPath()
	if err != nil {
		return checkedImage{}, fmt.Errorf("finding the image check: %w", err)
	}
	if _, err := os.Stat(helper); err != nil {
		return checkedImage{}, fmt.Errorf("the image check (%s) is missing; install the app again", filepath.Base(helper))
	}
	var stdout bytes.Buffer
	cmd := exec.CommandContext(ctx, helper, "check-image", "--image", imageRef, "--signed-by", signedBy)
	cmd.Stdout = &stdout
	runErr := cmd.Run()
	if err := ctx.Err(); err != nil {
		return checkedImage{}, err
	}
	return parseCheckImageOutput(stdout.Bytes(), runErr, imageRef, signedBy)
}

// parseCheckImageOutput is the testable core of helperCheckImage.
func parseCheckImageOutput(out []byte, runErr error, imageRef, signedBy string) (checkedImage, error) {
	var found *checkedImage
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
			var c checkedImage
			if err := json.Unmarshal(line, &c); err != nil {
				return checkedImage{}, fmt.Errorf("reading the image check: %w", err)
			}
			found = &c
		}
	}
	if runErr != nil {
		return checkedImage{}, fmt.Errorf("the image check failed: %w", runErr)
	}
	if found == nil {
		return checkedImage{}, errors.New("the image check gave no answer")
	}
	if found.Image != imageRef || !strings.EqualFold(found.SignedBy, signedBy) ||
		!digestPattern.MatchString(found.PlatformDigest) {
		return checkedImage{}, fmt.Errorf("the image check answered for %s signed by %s, not %s signed by %s",
			found.Image, found.SignedBy, imageRef, signedBy)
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

// customImageGate refuses -signed-by where custom images are not offered:
// the alpha channel, and branded installers (hideCustomImage).
func customImageGate(cfg InstallConfig, pol SupportPolicy) error {
	if cfg.SignedBy == "" {
		return nil
	}
	if !validSigner(cfg.SignedBy) {
		return fmt.Errorf("-signed-by %q is not a GitHub repository written as owner/name", cfg.SignedBy)
	}
	if !pol.CustomImageAllowed {
		return fmt.Errorf("this installer does not install custom images (%s channel)", pol.Channel)
	}
	if _, _, ref, err := registryRef(cfg.ImageRef); err != nil {
		return err
	} else if strings.HasPrefix(ref, "sha256:") {
		return errors.New("-signed-by needs an image tag, such as ghcr.io/owner/name:latest, so later updates can follow it")
	}
	return nil
}

// requireBundleCmdline tells the deployer to install a signed custom image
// only from the bundle that the engine checked and downloaded, never from
// the network. bundle.json's signedBy says the same for menus without it.
func requireBundleCmdline(cfg InstallConfig) string {
	if cfg.SignedBy == "" {
		return ""
	}
	return " wootc.require_bundle=1"
}
