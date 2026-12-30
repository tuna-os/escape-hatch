package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// ── Signed catalog images (escape-hatch #939) ───────────────────────────────
// An image that this installer lists itself gets the same signature check as a
// custom image (custom_image.go). The signed Bootables catalog names who must
// have signed it. The bundled helper verifies that catalog and then the image.
// The engine only finds which listing to ask for, so its own copy of the
// catalog needs no signature: a wrong listing cannot pass, because the helper's
// answer must name the image that the person chose.

// listedInstallerImage returns the entry of ref in the catalog compiled into
// this installer. An organization's images.json and AllowedImages do not count
// here: they choose images, but they do not turn off the check of ours.
func listedInstallerImage(ref string) (*Image, error) {
	catalog, err := catalogForBrand(brandFS, brandID)
	if err != nil {
		return nil, fmt.Errorf("read image catalogue: %w", err)
	}
	for i := range catalog {
		if catalog[i].ImageRef == ref {
			return &catalog[i], nil
		}
	}
	return nil, nil
}

// imageShippedAt reports whether an offline installer brought ref itself, as
// the OCI layout that the deployer installs from. A legacy store does not
// count: the deployer downloads the image again for it.
func imageShippedAt(dir, ref string) bool {
	b := readBundleInfoAt(dir)
	if b == nil || b.Source == "predownload" || b.Image != ref {
		return false
	}
	if _, err := os.Stat(filepath.Join(dir, "oci", "index.json")); err != nil {
		return false
	}
	st, err := os.Stat(filepath.Join(dir, "oci", "blobs", "sha256"))
	return err == nil && st.IsDir()
}

const (
	bootablesCatalogURL      = "https://tuna-os.github.io/bootables/v1/catalog.json"
	maxBootablesCatalogBytes = 16 << 20
)

// bootablesHTTPClient reads the Bootables catalog; tests replace it.
var bootablesHTTPClient = func() *http.Client { return &http.Client{Timeout: 2 * time.Minute} }

// catalogCheckError is a refused catalog image: Message is for the person, Err
// is the cause.
type catalogCheckError struct {
	Message string
	Err     error
}

func (e *catalogCheckError) Error() string {
	// A cause that the sentence already tells is not said twice.
	var refusal *customImageError
	if errors.Is(e.Err, errNoListing) || (errors.As(e.Err, &refusal) && refusal.Kind == "signature") {
		return e.Message
	}
	return e.Message + " (" + e.Err.Error() + ")"
}

func (e *catalogCheckError) Unwrap() error { return e.Err }

var errNoListing = errors.New("no Bootables listing")

// findBootablesListing returns OWNER/ID of the listing whose image and tag are
// ref. The answer is a hint: the helper reads the listing again, from the
// catalog whose signature it checks.
func findBootablesListing(ctx context.Context, ref string) (string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, bootablesCatalogURL, nil)
	if err != nil {
		return "", err
	}
	resp, err := bootablesHTTPClient().Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("%s: HTTP %d", bootablesCatalogURL, resp.StatusCode)
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxBootablesCatalogBytes+1))
	if err != nil {
		return "", err
	}
	if len(raw) > maxBootablesCatalogBytes {
		return "", fmt.Errorf("%s is larger than %d bytes", bootablesCatalogURL, maxBootablesCatalogBytes)
	}
	var catalog struct {
		Entries []struct {
			Owner string `json:"owner"`
			ID    string `json:"id"`
			Image string `json:"image"`
			Tag   string `json:"tag"`
		} `json:"entries"`
	}
	if err := json.Unmarshal(raw, &catalog); err != nil {
		return "", fmt.Errorf("%s: %w", bootablesCatalogURL, err)
	}
	for _, e := range catalog.Entries {
		if e.Image+":"+e.Tag == ref {
			return e.Owner + "/" + e.ID, nil
		}
	}
	return "", errNoListing
}

// runCatalogImageCheck is checkCatalogImage, swappable so tests stand in the
// answers of the network and the helper.
var runCatalogImageCheck = checkCatalogImage

// checkCatalogImage checks that the project behind a listed image signed it.
// It returns the digest that passed and the signer that Bootables names.
func checkCatalogImage(ctx context.Context, img Image) (checkedImage, customImageSigner, error) {
	refuse := func(err error) (checkedImage, customImageSigner, error) {
		if ctx.Err() != nil {
			return checkedImage{}, customImageSigner{}, ctx.Err()
		}
		return checkedImage{}, customImageSigner{}, catalogRefusal(img, err)
	}
	listing, err := findBootablesListing(ctx, img.ImageRef)
	switch {
	case errors.Is(err, errNoListing):
		return refuse(err)
	case err != nil:
		return refuse(&customImageError{Kind: "network", Message: err.Error()})
	}
	checked, signer, err := helperCheckListing(ctx, img.ImageRef, listing)
	if err != nil {
		return refuse(err)
	}
	return checked, signer, nil
}

// catalogRefusal says in plain words why a listed image is not installed.
func catalogRefusal(img Image, err error) error {
	name := img.Name
	if name == "" {
		name = img.ImageRef
	}
	say := func(format string, args ...any) error {
		return &catalogCheckError{Message: fmt.Sprintf(format, args...) + " Windows was not changed.", Err: err}
	}
	var refusal *customImageError
	switch {
	case errors.Is(err, errNoListing):
		return say("%s cannot be installed yet: Bootables does not list %s, so the app cannot tell who must have signed it. Choose another system.", name, img.ImageRef)
	case !errors.As(err, &refusal):
		return say("The app could not check who signed %s, so it did not install it.", name)
	case refusal.Kind == "network":
		return say("The app could not check who signed %s. Check the internet connection and try again.", name)
	case refusal.Kind == "signature" && refusal.Reason == "catalog":
		return say("The app could not check who signed %s: the Bootables list does not have a valid signature. Try again later.", name)
	case refusal.Kind == "signature" && refusal.SignedBy != "":
		return say("%s was not installed: this copy does not have a valid signature from its project, %s.", name, refusal.SignedBy)
	case refusal.Kind == "usage":
		return say("%s cannot be installed now, because Bootables or its registry does not offer a copy that the app can check. Try again later, or choose another system.", name)
	}
	return say("The app could not check who signed %s, so it did not install it.", name)
}

// helperCheckListing runs `tunaos-media-helper check-image --bootables`.
func helperCheckListing(ctx context.Context, imageRef, listing string) (checkedImage, customImageSigner, error) {
	helper, err := foundMediaHelper()
	if err != nil {
		return checkedImage{}, customImageSigner{}, err
	}
	var stdout bytes.Buffer
	// "=" keeps a listing from being read as another flag.
	cmd := exec.CommandContext(ctx, helper, "check-image", "--bootables="+listing)
	cmd.Stdout = &stdout
	runErr := cmd.Run()
	if err := ctx.Err(); err != nil {
		return checkedImage{}, customImageSigner{}, err
	}
	return parseCheckListingOutput(stdout.Bytes(), runErr, imageRef, listing)
}

// parseCheckListingOutput is the testable core of helperCheckListing. It takes
// only one `bootables` and one `signature` event that both name imageRef.
func parseCheckListingOutput(out []byte, runErr error, imageRef, listing string) (checkedImage, customImageSigner, error) {
	fail := func(err error) (checkedImage, customImageSigner, error) {
		return checkedImage{}, customImageSigner{}, err
	}
	found, listed, err := readCheckImageEvents(out, runErr)
	if err != nil {
		return fail(err)
	}
	if listed == nil || listed.Listing != listing || listed.Image != imageRef || found.Image != imageRef ||
		!digestPattern.MatchString(found.PlatformDigest) {
		return fail(errors.New("the image check did not match the requested image and listing"))
	}
	signer := customImageSigner{}
	switch found.Method {
	case "keyless":
		signer.SignedBy = found.SignedBy + "@" + found.Branch
	case "key":
		signer.SignedByKey = found.SignedBy + "@" + found.Branch + ":" + found.KeyPath
		signer.KeySHA256 = strings.ToLower(found.KeySHA256)
	}
	if _, ok := signer.repository(); !ok {
		return fail(errors.New("the image check named no valid signer"))
	}
	return *found, signer, nil
}
