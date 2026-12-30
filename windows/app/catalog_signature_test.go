package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
)

const (
	catalogTestImage   = "ghcr.io/ublue-os/bluefin:stable"
	catalogTestListing = "ublue-os/bluefin"
)

func listingLine(listing, image string) string {
	b, _ := json.Marshal(map[string]string{"event": "bootables", "listing": listing, "image": image, "digest": testDigest})
	return string(b) + "\n"
}

func TestParseCheckListingOutput(t *testing.T) {
	key := signatureLineWithDetails(catalogTestImage, "ublue-os/bluefin", testDigest, "key", "main", "cosign.pub", testKeySHA256)
	keyless := signatureLineWithDetails(catalogTestImage, "ublue-os/bluefin", testDigest, "keyless", "testing", "", "")
	listed := listingLine(catalogTestListing, catalogTestImage)
	for out, want := range map[string]customImageSigner{
		listed + key:     {SignedByKey: "ublue-os/bluefin@main:cosign.pub", KeySHA256: testKeySHA256},
		listed + keyless: {SignedBy: "ublue-os/bluefin@testing"},
	} {
		checked, signer, err := parseCheckListingOutput([]byte(out), nil, catalogTestImage, catalogTestListing)
		if err != nil || signer != want || checked.PlatformDigest != testDigest {
			t.Errorf("got %+v, %+v, %v; want signer %+v", checked, signer, err, want)
		}
	}
	refused := `{"event":"error","kind":"signature","message":"no","reason":"unsigned","signedBy":"ublue-os/bluefin"}` + "\n"
	for name, c := range map[string]struct {
		out    string
		runErr error
	}{
		"no answer":          {"", nil},
		"no listing event":   {key, nil},
		"no signature":       {listed, nil},
		"helper failed":      {listed + key, errors.New("exit status 1")},
		"refused":            {listed + refused, errors.New("exit status 1")},
		"error after match":  {listed + key + refused, nil},
		"two listings":       {listed + listed + key, nil},
		"two signatures":     {listed + key + key, nil},
		"another listing":    {listingLine("ublue-os/aurora", catalogTestImage) + key, nil},
		"listing of another": {listingLine(catalogTestListing, testImage) + key, nil},
		"signature of another": {listed + signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "key", "main",
			"cosign.pub", testKeySHA256), nil},
		"no digest": {listed + signatureLineWithDetails(catalogTestImage, "ublue-os/bluefin", "sha256:abc", "keyless", "main", "", ""), nil},
		"no method": {listed + signatureLineWithDetails(catalogTestImage, "ublue-os/bluefin", testDigest, "", "main", "", ""), nil},
		"no signer": {listed + signatureLineWithDetails(catalogTestImage, "", testDigest, "keyless", "main", "", ""), nil},
	} {
		if _, _, err := parseCheckListingOutput([]byte(c.out), c.runErr, catalogTestImage, catalogTestListing); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func stubBootablesCatalog(t *testing.T, status int, body string, fail error) {
	t.Helper()
	saved := bootablesHTTPClient
	t.Cleanup(func() { bootablesHTTPClient = saved })
	bootablesHTTPClient = func() *http.Client {
		return &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
			if fail != nil {
				return nil, fail
			}
			return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: http.Header{}}, nil
		})}
	}
}

const catalogTestJSON = `{"entries":[
 {"owner":"ublue-os","id":"bluefin-lts","image":"ghcr.io/ublue-os/bluefin","tag":"lts"},
 {"owner":"ublue-os","id":"bluefin","image":"ghcr.io/ublue-os/bluefin","tag":"stable"}]}`

func TestFindBootablesListingMatchesTheWholeReference(t *testing.T) {
	stubBootablesCatalog(t, http.StatusOK, catalogTestJSON, nil)
	if got, err := findBootablesListing(context.Background(), catalogTestImage); err != nil || got != catalogTestListing {
		t.Errorf("listing = %q, %v", got, err)
	}
	for _, ref := range []string{"ghcr.io/ublue-os/bluefin:stab", "ghcr.io/ublue-os/bluefin", "ghcr.io/ublue-os/bluefin:stable-daily"} {
		if got, err := findBootablesListing(context.Background(), ref); !errors.Is(err, errNoListing) {
			t.Errorf("%s: listing %q, %v", ref, got, err)
		}
	}
}

// Every refusal names the system, and tells a missing network from a wrong
// signature.
func TestCatalogImageRefusals(t *testing.T) {
	img := Image{Name: "Bluefin Classic", ImageRef: catalogTestImage}
	savedHelper := mediaHelperPath
	t.Cleanup(func() { mediaHelperPath = savedHelper })
	mediaHelperPath = func() (string, error) { return filepath.Join(t.TempDir(), "missing"), nil }

	messages := map[string]string{}
	refused := func(name string) {
		_, _, err := checkCatalogImage(context.Background(), img)
		var refusal *catalogCheckError
		if !errors.As(err, &refusal) || !strings.Contains(err.Error(), img.Name) {
			t.Errorf("%s: err = %v", name, err)
			return
		}
		messages[name] = refusal.Message
	}
	stubBootablesCatalog(t, 0, "", errors.New("no such host"))
	refused("no network")
	stubBootablesCatalog(t, http.StatusOK, `{"entries":[]}`, nil)
	refused("no listing")
	stubBootablesCatalog(t, http.StatusOK, catalogTestJSON, nil)
	refused("no helper")
	unsigned := catalogRefusal(img, &customImageError{Kind: "signature", Reason: "unsigned", SignedBy: "ublue-os/bluefin", Message: "x"})
	if !strings.Contains(unsigned.Error(), "ublue-os/bluefin") {
		t.Errorf("the refusal does not name the project: %v", unsigned)
	}
	messages["unsigned"] = unsigned.Error()
	seen := map[string]string{}
	for name, m := range messages {
		if other, ok := seen[m]; ok {
			t.Errorf("%s and %s have the same message %q", name, other, m)
		}
		seen[m] = name
	}
}

// stubCatalogCheck answers the check of listed images.
func stubCatalogCheck(t *testing.T, answer func(Image) (checkedImage, customImageSigner, error)) {
	t.Helper()
	saved := runCatalogImageCheck
	t.Cleanup(func() { runCatalogImageCheck = saved })
	runCatalogImageCheck = func(_ context.Context, img Image) (checkedImage, customImageSigner, error) { return answer(img) }
}
