package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
)

const (
	testImage     = "ghcr.io/owner/name:latest"
	testSigner    = "owner/name"
	testKeySigner = "ublue-os/bluefin@main:cosign.pub"
	testKeySHA256 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	testDigest    = "sha256:1111111111111111111111111111111111111111111111111111111111111111"
)

func signatureLine(image, signer, digest string) string {
	b, _ := json.Marshal(map[string]string{
		"event": "signature", "image": image, "signedBy": signer,
		"signedByUrl": "https://github.com/" + signer, "method": "keyless", "branch": "main",
		"signedDigest": digest, "platformDigest": digest,
	})
	return string(b) + "\n"
}

func signatureLineWithDetails(image, signer, digest, method, branch, keyPath, keySHA256 string) string {
	b, _ := json.Marshal(map[string]string{
		"event": "signature", "image": image, "signedBy": signer,
		"signedByUrl": "https://github.com/" + signer, "method": method, "branch": branch,
		"keyPath": keyPath, "keySha256": keySHA256,
		"signedDigest": digest, "platformDigest": digest,
	})
	return string(b) + "\n"
}

func TestParseCheckImageOutput(t *testing.T) {
	ok := signatureLine(testImage, testSigner, testDigest)
	signer := customImageSigner{SignedBy: testSigner}
	got, err := parseCheckImageOutput([]byte(`{"event":"log","level":"info","message":"x"}`+"\n"+ok), nil, testImage, signer)
	if err != nil || got.PlatformDigest != testDigest {
		t.Fatalf("got %+v, %v; want the checked digest", got, err)
	}
	// The signer's case does not matter on GitHub.
	if _, err := parseCheckImageOutput([]byte(ok), nil, testImage, customImageSigner{SignedBy: "Owner/Name"}); err != nil {
		t.Fatalf("signer case: %v", err)
	}
	keySigner := customImageSigner{SignedByKey: testKeySigner, KeySHA256: testKeySHA256}
	keyEvent := signatureLineWithDetails(testImage, "Ublue-os/Bluefin", testDigest, "key", "main", "cosign.pub", testKeySHA256)
	if _, err := parseCheckImageOutput([]byte(keyEvent), nil, testImage, keySigner); err != nil {
		t.Fatalf("key signer repository case: %v", err)
	}
	if _, err := parseCheckImageOutput([]byte(signatureLine(testImage, "someone/else", testDigest)), nil, testImage, keySigner); err == nil {
		t.Fatal("a different key repository passed")
	}
	mismatchedKeyEvents := map[string]string{
		"key signer method": signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "keyless", "main", "cosign.pub", testKeySHA256),
		"key signer branch": signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "key", "testing", "cosign.pub", testKeySHA256),
		"key signer path":   signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "key", "main", "other.pub", testKeySHA256),
		"key signer hash":   signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "key", "main", "cosign.pub", strings.Repeat("a", 64)),
	}
	for name, out := range mismatchedKeyEvents {
		if _, err := parseCheckImageOutput([]byte(out), nil, testImage, keySigner); err == nil {
			t.Errorf("%s: accepted a signature from a different signer variant", name)
		}
	}
	if _, err := parseCheckImageOutput([]byte(signatureLineWithDetails(testImage, testSigner, testDigest, "key", "main", "cosign.pub", testKeySHA256)), nil, testImage, signer); err == nil {
		t.Error("key-signed event passed for a keyless signer")
	}
	branchedSigner := customImageSigner{SignedBy: testSigner + "@testing"}
	if _, err := parseCheckImageOutput([]byte(signatureLine(testImage, testSigner, testDigest)), nil, testImage, branchedSigner); err == nil {
		t.Error("keyless event from the wrong branch passed")
	}
	if _, err := parseCheckImageOutput([]byte(signatureLineWithDetails(testImage, testSigner, testDigest, "keyless", "testing", "", "")), nil, testImage, branchedSigner); err != nil {
		t.Errorf("keyless event from the requested branch: %v", err)
	}

	refused := `{"event":"error","kind":"signature","message":"owner/name did not sign this image on its main branch.","reason":"other-signer","signedBy":"owner/name"}` + "\n"
	_, err = parseCheckImageOutput([]byte(refused), errors.New("exit status 1"), testImage, signer)
	var ce *customImageError
	if !errors.As(err, &ce) || ce.Kind != "signature" || ce.Reason != "other-signer" {
		t.Fatalf("refusal = %v, want the helper's signature error", err)
	}

	bad := map[string]struct {
		out    string
		runErr error
	}{
		"no answer":           {"", nil},
		"helper failed":       {"", errors.New("exit status 2")},
		"failed after match":  {ok, errors.New("exit status 1")},
		"another image":       {signatureLine("ghcr.io/owner/other:latest", testSigner, testDigest), nil},
		"another signer":      {signatureLine(testImage, "someone/else", testDigest), nil},
		"no digest":           {signatureLine(testImage, testSigner, "sha256:abc"), nil},
		"multiple signatures": {ok + ok, nil},
		"error after match":   {ok + refused, nil},
	}
	for name, c := range bad {
		if _, err := parseCheckImageOutput([]byte(c.out), c.runErr, testImage, signer); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestHelperCheckImageMissingHelperRefuses(t *testing.T) {
	saved := mediaHelperPath
	defer func() { mediaHelperPath = saved }()
	mediaHelperPath = func() (string, error) { return filepath.Join(t.TempDir(), "tunaos-media-helper"), nil }
	if _, err := helperCheckImage(context.Background(), testImage, customImageSigner{SignedBy: testSigner}); err == nil {
		t.Fatal("a missing helper passed the check")
	}
}

func TestCustomImageGate(t *testing.T) {
	beta := supportPolicyFor("beta", Branding{}, false)
	cases := []struct {
		name string
		cfg  InstallConfig
		pol  SupportPolicy
		ok   bool
	}{
		{"no signer changes nothing", InstallConfig{ImageRef: testImage}, supportPolicyFor("alpha", Branding{}, false), true},
		{"beta", InstallConfig{ImageRef: testImage, SignedBy: testSigner}, beta, true},
		{"stable", InstallConfig{ImageRef: testImage, SignedBy: testSigner}, supportPolicyFor("stable", Branding{}, false), true},
		{"key signer", InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner, KeySHA256: testKeySHA256}, beta, true},
		{"keyless branch", InstallConfig{ImageRef: testImage, SignedBy: "owner/name@testing"}, beta, true},
		{"alpha", InstallConfig{ImageRef: testImage, SignedBy: testSigner}, supportPolicyFor("alpha", Branding{}, false), false},
		{"branded", InstallConfig{ImageRef: testImage, SignedBy: testSigner}, supportPolicyFor("stable", Branding{HideCustomImage: true}, false), false},
		{"key signer alpha", InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner, KeySHA256: testKeySHA256}, supportPolicyFor("alpha", Branding{}, false), false},
		{"key signer branded", InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner, KeySHA256: testKeySHA256}, supportPolicyFor("stable", Branding{HideCustomImage: true}, false), false},
		{"bad signer", InstallConfig{ImageRef: testImage, SignedBy: "owner"}, beta, false},
		{"signer path", InstallConfig{ImageRef: testImage, SignedBy: "owner/name/x"}, beta, false},
		{"digest ref", InstallConfig{ImageRef: "ghcr.io/owner/name@" + testDigest, SignedBy: testSigner}, beta, false},
		{"key signer without hash", InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner}, beta, false},
		{"bad key hash", InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner, KeySHA256: "abc"}, beta, false},
		{"both signers", InstallConfig{ImageRef: testImage, SignedBy: testSigner, SignedByKey: testKeySigner, KeySHA256: testKeySHA256}, beta, false},
		{"bad key path", InstallConfig{ImageRef: testImage, SignedByKey: "owner/name@main:../cosign.pub", KeySHA256: testKeySHA256}, beta, false},
	}
	for _, c := range cases {
		if err := customImageGate(c.cfg, c.pol); (err == nil) != c.ok {
			t.Errorf("%s: err = %v, want ok=%v", c.name, err, c.ok)
		}
	}
}

func TestRequireBundleCmdline(t *testing.T) {
	if got := requireBundleCmdline(InstallConfig{ImageRef: testImage}); got != "" {
		t.Errorf("unsigned image: %q", got)
	}
	if got := requireBundleCmdline(InstallConfig{ImageRef: testImage, SignedBy: testSigner}); got != " wootc.require_bundle=1" {
		t.Errorf("signed image: %q", got)
	}
	if got := requireBundleCmdline(InstallConfig{ImageRef: testImage, SignedByKey: testKeySigner, KeySHA256: testKeySHA256}); got != " wootc.require_bundle=1" {
		t.Errorf("key-signed image: %q", got)
	}
}

func TestPinnedRef(t *testing.T) {
	got, err := pinnedRef(testImage, testDigest)
	if err != nil || got != "ghcr.io/owner/name@"+testDigest {
		t.Fatalf("got %q, %v", got, err)
	}
	if _, err := pinnedRef(testImage, "latest"); err == nil {
		t.Fatal("a tag was taken as a digest")
	}
}

func TestPreloadStopsWhenTheSignatureIsRefused(t *testing.T) {
	saved := runCustomImageCheck
	defer func() { runCustomImageCheck = saved }()
	staged := false
	runCustomImageCheck = func(context.Context, string, customImageSigner) (checkedImage, error) {
		return checkedImage{}, &customImageError{Kind: "signature", Message: "no signature", Reason: "unsigned"}
	}
	savedClient := ociHTTPClient
	defer func() { ociHTTPClient = savedClient }()
	ociHTTPClient = func() *http.Client { staged = true; return &http.Client{} }
	err := preloadAndCheckImageHardware(context.Background(), testImage, customImageSigner{SignedBy: testSigner}, func(ProgressEvent) {})
	var refusal *customImageError
	if !errors.As(err, &refusal) || refusal.Kind != "signature" || refusal.Reason != "unsigned" {
		t.Fatalf("refusal = %+v, err = %v", refusal, err)
	}
	if staged {
		t.Fatal("the image was downloaded after a refused signature")
	}
}

// pinRegistry serves one repository whose tag points at one manifest while
// another manifest is reachable only by digest.
type pinRegistry struct {
	srv      *httptest.Server
	mu       sync.Mutex
	requests []string
	tagged   string // digest the tag answers with
	byDigest map[string][]byte
	blobs    map[string][]byte
}

func digestOf(b []byte) string {
	s := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(s[:])
}

func newPinRegistry(t *testing.T) (*pinRegistry, string, string) {
	r := &pinRegistry{byDigest: map[string][]byte{}, blobs: map[string][]byte{}}
	manifest := func(layer string) string {
		cfg := []byte(`{"architecture":"amd64","os":"linux"}`)
		r.blobs[digestOf(cfg)] = cfg
		l := []byte(layer)
		r.blobs[digestOf(l)] = l
		m, _ := json.Marshal(map[string]any{
			"schemaVersion": 2, "mediaType": mtOCIManifest,
			"config": map[string]any{"mediaType": "application/vnd.oci.image.config.v1+json", "digest": digestOf(cfg), "size": len(cfg)},
			"layers": []map[string]any{{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": digestOf(l), "size": len(l)}},
		})
		r.byDigest[digestOf(m)] = m
		return digestOf(m)
	}
	checked := manifest("checked layer")
	moved := manifest("the tag moved here")
	r.tagged = moved
	r.srv = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		r.mu.Lock()
		r.requests = append(r.requests, req.URL.Path)
		r.mu.Unlock()
		path := strings.TrimPrefix(req.URL.Path, "/v2/owner/name/")
		switch {
		case req.URL.Path == "/v2/":
			w.WriteHeader(http.StatusOK)
		case path == "manifests/latest":
			w.Header().Set("Content-Type", mtOCIManifest)
			w.Write(r.byDigest[r.tagged])
		case strings.HasPrefix(path, "manifests/"):
			b, ok := r.byDigest[strings.TrimPrefix(path, "manifests/")]
			if !ok {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			w.Header().Set("Content-Type", mtOCIManifest)
			w.Write(b)
		case strings.HasPrefix(path, "blobs/"):
			b, ok := r.blobs[strings.TrimPrefix(path, "blobs/")]
			if !ok {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			w.Write(b)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	t.Cleanup(r.srv.Close)
	saved := ociHTTPClient
	ociHTTPClient = func() *http.Client { return r.srv.Client() }
	t.Cleanup(func() { ociHTTPClient = saved })
	return r, checked, moved
}

func (r *pinRegistry) fetched(path string) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, p := range r.requests {
		if p == path {
			return true
		}
	}
	return false
}

func TestStageImageBundlePinsTheCheckedDigest(t *testing.T) {
	reg, checked, moved := newPinRegistry(t)
	image := strings.TrimPrefix(reg.srv.URL, "https://") + "/owner/name:latest"
	dir := t.TempDir()

	keyless := customImageSigner{SignedBy: testSigner}
	if err := stageImageBundleAt(context.Background(), dir, image, checked, keyless, nil); err != nil {
		t.Fatalf("stage: %v", err)
	}
	if reg.fetched("/v2/owner/name/manifests/latest") {
		t.Fatal("the pinned download asked the registry for the tag")
	}
	b := readBundleInfoAt(dir)
	if b == nil || b.Image != image || b.Digest != checked || b.SignedBy != testSigner {
		t.Fatalf("bundle.json = %+v; want the tag, the checked digest and the signer", b)
	}
	var index struct {
		Manifests []struct {
			Digest      string            `json:"digest"`
			Annotations map[string]string `json:"annotations"`
		} `json:"manifests"`
	}
	raw, err := os.ReadFile(filepath.Join(dir, "oci", "index.json"))
	if err != nil || json.Unmarshal(raw, &index) != nil || len(index.Manifests) != 1 {
		t.Fatalf("index.json: %s, %v", raw, err)
	}
	if m := index.Manifests[0]; m.Digest != checked || m.Annotations["org.opencontainers.image.ref.name"] != image {
		t.Fatalf("index.json names %+v; want the tag at the checked digest", m)
	}

	// A bundle of the same tag that holds other bytes is not reused.
	other := t.TempDir()
	if err := stageImageBundleAt(context.Background(), other, image, "", customImageSigner{}, nil); err != nil {
		t.Fatalf("stage the tag: %v", err)
	}
	if b := readBundleInfoAt(other); b.Digest != moved || b.SignedBy != "" {
		t.Fatalf("unpinned bundle = %+v", b)
	}
	if err := stageImageBundleAt(context.Background(), other, image, checked, keyless, nil); err != nil {
		t.Fatalf("stage pinned over it: %v", err)
	}
	if b := readBundleInfoAt(other); b.Digest != checked || b.SignedBy != testSigner {
		t.Fatalf("a bundle of other bytes was reused: %+v", b)
	}

	// A registry that answers the pinned digest with other bytes is refused.
	reg.byDigest[checked] = reg.byDigest[moved]
	if err := stageImageBundleAt(context.Background(), t.TempDir(), image, checked, keyless, nil); err == nil {
		t.Fatal("bytes that do not hash to the checked digest were staged")
	}
}

func TestStageImageBundleMatchesEverySignerField(t *testing.T) {
	reg, checked, _ := newPinRegistry(t)
	image := strings.TrimPrefix(reg.srv.URL, "https://") + "/owner/name:latest"
	dir := t.TempDir()
	signer := customImageSigner{SignedByKey: testKeySigner, KeySHA256: testKeySHA256}
	if err := stageImageBundleAt(context.Background(), dir, image, checked, signer, nil); err != nil {
		t.Fatalf("stage key-signed image: %v", err)
	}
	if b := readBundleInfoAt(dir); b == nil || b.SignedByKey != testKeySigner || b.KeySHA256 != testKeySHA256 {
		t.Fatalf("bundle signer = %+v", b)
	}

	changed := customImageSigner{
		SignedByKey: "ublue-os/bluefin@testing:cosign.pub",
		KeySHA256:   strings.Repeat("a", 64),
	}
	if err := stageImageBundleAt(context.Background(), dir, image, checked, changed, nil); err != nil {
		t.Fatalf("reuse digest for a different verified signer: %v", err)
	}
	if b := readBundleInfoAt(dir); b == nil || b.SignedByKey != changed.SignedByKey || b.KeySHA256 != changed.KeySHA256 {
		t.Fatalf("bundle reused stale signer metadata: %+v", b)
	}
}

func TestHeadlessSignedByOnlyWhereCustomImagesAreOffered(t *testing.T) {
	saved, savedCheck := headlessSupportPolicy, runCustomImageCheck
	t.Cleanup(func() { headlessSupportPolicy, runCustomImageCheck = saved, savedCheck })
	runCustomImageCheck = func(context.Context, string, customImageSigner) (checkedImage, error) {
		t.Fatal("the signature check ran for a refused request")
		return checkedImage{}, nil
	}
	cases := map[string]struct {
		pol   SupportPolicy
		flags []string
	}{
		"alpha channel":  {supportPolicyFor("alpha", Branding{}, false), []string{"-signed-by", testSigner}},
		"branded":        {supportPolicyFor("stable", Branding{HideCustomImage: true}, false), []string{"-signed-by", testSigner}},
		"not owner/name": {supportPolicyFor("beta", Branding{}, false), []string{"-signed-by", "https://github.com/owner/name"}},
		"alpha key signer": {supportPolicyFor("alpha", Branding{}, false), []string{
			"-signed-by-key", testKeySigner, "-key-sha256", testKeySHA256,
		}},
	}
	for name, c := range cases {
		headlessSupportPolicy = func() SupportPolicy { return c.pol }
		var code int
		stdout := captureStdout(t, func() {
			args := []string{"-image", testImage}
			args = append(args, c.flags...)
			args = append(args, "-username", "user", "-password", "pw")
			code = headlessInstall(args)
		})
		if code != 2 {
			t.Errorf("%s: headlessInstall = %d, want 2", name, code)
		}
		if strings.Contains(stdout, "[wootc") {
			t.Errorf("%s: the pipeline started:\n%s", name, stdout)
		}
	}
}

func TestHeadlessKeySignerRespectsAllowedImagesAndManagedGates(t *testing.T) {
	savedPolicy, savedSupport := managedPolicyReader, headlessSupportPolicy
	t.Cleanup(func() { managedPolicyReader, headlessSupportPolicy = savedPolicy, savedSupport })
	headlessSupportPolicy = func() SupportPolicy { return supportPolicyFor("beta", Branding{}, false) }
	managedPolicyReader = func() (ManagedPolicy, error) {
		return ManagedPolicy{AllowedImages: []string{"ghcr.io/other/image:latest"}}, nil
	}
	if code := headlessInstall([]string{
		"-image", testImage, "-signed-by-key", testKeySigner, "-key-sha256", testKeySHA256,
		"-username", "user", "-password", "pw",
	}); code != exitManagedPolicy {
		t.Errorf("key signer outside AllowedImages exited %d, want %d", code, exitManagedPolicy)
	}

	if code := headlessInstall([]string{"-managed", "-signed-by-key", testKeySigner, "-key-sha256", testKeySHA256}); code != exitManagedPolicy {
		t.Errorf("key signer with --managed exited %d, want %d", code, exitManagedPolicy)
	}
}

func TestHelperCheckImageRunsTheBundledHelper(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("the stand-in helper is a shell script")
	}
	dir := t.TempDir()
	helper := filepath.Join(dir, "tunaos-media-helper")
	script := "#!/bin/sh\n" +
		"[ \"$*\" = \"check-image --image " + testImage + " --signed-by-key " + testKeySigner + " --key-sha256 " + testKeySHA256 + "\" ] || exit 9\n" +
		"printf '%s' '" + strings.TrimSpace(signatureLineWithDetails(testImage, "ublue-os/bluefin", testDigest, "key", "main", "cosign.pub", testKeySHA256)) + "'\n"
	if err := os.WriteFile(helper, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	saved := mediaHelperPath
	t.Cleanup(func() { mediaHelperPath = saved })
	mediaHelperPath = func() (string, error) { return helper, nil }
	signer := customImageSigner{SignedByKey: testKeySigner, KeySHA256: testKeySHA256}
	got, err := helperCheckImage(context.Background(), testImage, signer)
	if err != nil || got.PlatformDigest != testDigest {
		t.Fatalf("got %+v, %v", got, err)
	}
	if _, err := helperCheckImage(context.Background(), testImage, customImageSigner{SignedByKey: "owner/other@main:cosign.pub", KeySHA256: testKeySHA256}); err == nil {
		t.Fatal("a failed helper run passed")
	}
}
