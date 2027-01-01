package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/buildreq"
	"github.com/tuna-os/media-writer/helper/internal/engine"
	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// With FAKE_ENGINE set the test binary stands in for tunaos-media-engine:
// it copies the request it was given and writes a tiny ISO.
func TestMain(m *testing.M) {
	if os.Getenv(standInEnv) != "" {
		os.Exit(runStandIn(m))
	}
	if os.Getenv("FAKE_WRITE_MEDIUM") != "" {
		os.Exit(fakeWriteMedium())
	}
	if os.Getenv("FAKE_ENGINE") != "" {
		fs := flag.NewFlagSet("purebuild", flag.ExitOnError)
		req := fs.String("request", "", "")
		out := fs.String("out", "", "")
		_ = fs.String("workdir", "", "")
		_ = fs.String("registry", "", "")
		platform := fs.String("platform", "", "")
		_ = fs.Parse(os.Args[1:])
		b, err := os.ReadFile(*req)
		if err != nil {
			os.Exit(3)
		}
		_ = os.WriteFile(os.Getenv("FAKE_ENGINE"), b, 0o644)
		_ = os.WriteFile(os.Getenv("FAKE_ENGINE")+".platform", []byte(*platform), 0o644)
		if err := os.WriteFile(*out, []byte("CD001"), 0o644); err != nil {
			os.Exit(4)
		}
		os.Exit(0)
	}
	os.Exit(m.Run())
}

// fakeWriteMedium stands in for `tacklebox write-medium`: same argv shape,
// same stdout summary, so `medium` is exercised without a registry.
func fakeWriteMedium() int {
	args := os.Args[1:]
	if len(args) < 3 || args[0] != "write-medium" {
		fmt.Fprintln(os.Stderr, "usage: write-medium REF-OR-OCI-LAYOUT TARGET")
		return 2
	}
	out := args[2]
	payload := []byte("CELL")
	sum := sha256.Sum256(payload)
	fmt.Fprintf(os.Stderr, "\r100%% (%d / %d MiB)\n", 1, 1)
	if err := os.WriteFile(out, payload, 0o644); err != nil {
		return 3
	}
	fmt.Printf("wrote %d bytes to %s\n", len(payload), out)
	fmt.Println("manifest sha256:5d1e1de95521dd31273571f66b92a8671755cb411d209c13bed4cab65db6f735")
	fmt.Printf("sha256 %s (read back and verified)\n", hex.EncodeToString(sum[:]))
	fmt.Println("chunks written 1, skipped 0")
	return 0
}

// offline points catalog loads at a closed port so they fall back to the
// embedded copy immediately.
const offline = "http://127.0.0.1:1"

func call(t *testing.T, args ...string) (int, []map[string]any) {
	t.Helper()
	var out, errb bytes.Buffer
	code := run(args, &out, &errb)
	var evs []map[string]any
	for _, l := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		if l == "" || !strings.HasPrefix(l, "{") {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal([]byte(l), &m); err != nil {
			t.Fatalf("stdout line %q is not JSON: %v", l, err)
		}
		evs = append(evs, m)
	}
	return code, evs
}

func last(evs []map[string]any) map[string]any {
	if len(evs) == 0 {
		return nil
	}
	return evs[len(evs)-1]
}

func TestVersion(t *testing.T) {
	code, evs := call(t, "version")
	v := last(evs)
	if code != 0 || v["event"] != "version" || v["helper"] != version || v["protocol"] != float64(1) {
		t.Fatalf("%d %v", code, evs)
	}
	// The pin is a pseudo-version (v0.0.0-<time>-<sha>) or a release tag
	// (v0.1.0); both start with "v". Only the "unknown" fallback does not.
	if e, _ := v["engine"].(string); !strings.HasPrefix(e, "v") {
		t.Fatalf("engine version %q", e)
	}
}

func TestUsageErrors(t *testing.T) {
	for _, args := range [][]string{
		{},
		{"frobnicate"},
		{"build", "--out", "x.iso"},
		{"build", "--target", "a", "--request", "b", "--out", "x.iso"},
		{"medium"},
		{"medium", "--cell", "x"},
		{"medium", "--out", "x.img"},
	} {
		code, evs := call(t, args...)
		e := last(evs)
		if code != protocol.ExitUsage || e["event"] != "error" || e["kind"] != "usage" {
			t.Errorf("%v: exit %d events %v", args, code, evs)
		}
	}
}

func TestCatalogOfflineFallback(t *testing.T) {
	code, evs := call(t, "catalog", "--base-url", offline)
	if code != 0 || len(evs) != 2 || evs[0]["level"] != "warn" || evs[1]["event"] != "catalog" {
		t.Fatalf("%d %v", code, evs)
	}
	if targets, _ := evs[1]["targets"].([]any); len(targets) == 0 {
		t.Fatal("no targets")
	}
}

func TestDrives(t *testing.T) {
	code, evs := call(t, "drives")
	if code != 0 || last(evs)["event"] != "drives" {
		t.Fatalf("%d %v", code, evs)
	}
	if _, ok := last(evs)["drives"].([]any); !ok {
		t.Fatalf("drives is not an array: %v", last(evs))
	}
}

func fakeEngine(t *testing.T) string {
	t.Helper()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(engine.EnvEngine, exe)
	saved := engine.SpaceCheck
	engine.SpaceCheck = func(string, string, int64, int64, int64) error { return nil }
	savedPin := pinOverlay
	pinOverlay = func(_ context.Context, _ string, doc []byte) ([]byte, buildreq.OverlayPin, error) {
		// The installer's live image has a published overlay.
		if !strings.Contains(string(doc), "tuna-os/bonito") {
			return doc, buildreq.OverlayPin{}, nil
		}
		var m map[string]any
		_ = json.Unmarshal(doc, &m)
		ri, _ := m["resolvedInputs"].(map[string]any)
		ri["liveOverlayDigest"] = "sha256:" + strings.Repeat("a", 64)
		ri["liveOverlayBaseDigest"] = "sha256:" + strings.Repeat("b", 64)
		b, err := json.Marshal(m)
		return b, buildreq.OverlayPin{}, err
	}
	savedVerify := catalogVerify
	catalogVerify = func(_ context.Context, _, digest, _ string, _ imagesig.Signer) (string, error) {
		return digest, nil
	}
	t.Cleanup(func() { engine.SpaceCheck, pinOverlay, catalogVerify = saved, savedPin, savedVerify })
	copyPath := filepath.Join(t.TempDir(), "request-seen-by-engine.json")
	t.Setenv("FAKE_ENGINE", copyPath)
	return copyPath
}

func TestBuildTarget(t *testing.T) {
	seen := fakeEngine(t)
	dir := t.TempDir()
	out := filepath.Join(dir, "tunaos.iso")
	code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", out,
		"--workdir", filepath.Join(dir, "work"), "--flatpaks", "org.mozilla.firefox", "--base-url", offline)
	done := last(evs)
	sum := sha256.Sum256([]byte("CD001"))
	if code != 0 || done["event"] != "done" || done["path"] != out || done["bytes"] != float64(5) ||
		done["sha256"] != hex.EncodeToString(sum[:]) {
		t.Fatalf("%d %v", code, evs)
	}
	var req map[string]any
	b, _ := os.ReadFile(seen)
	if err := json.Unmarshal(b, &req); err != nil {
		t.Fatal(err)
	}
	opts := req["options"].(map[string]any)
	if req["registry"] != "https://ghcr.io" || req["image"] != "ghcr.io/tuna-os/flounder:xfce" ||
		len(opts["flatpaks"].([]any)) != 1 || req["customImage"] != false || req["resolvedInputs"] == nil {
		t.Fatalf("engine got %s", b)
	}
	if left, _ := os.ReadDir(filepath.Join(dir, "work")); len(left) != 0 {
		t.Fatalf("workdir not cleaned: %v", left)
	}
}

func TestBuildRequestFile(t *testing.T) {
	seen := fakeEngine(t)
	dir := t.TempDir()
	reqPath := filepath.Join(dir, "build-request.json")
	browser := `{"schemaVersion":1,"kind":"build-request","customImage":false,"image":"ghcr.io/tuna-os/flounder:xfce","registry":"https://relay.tunaos.org","options":{"label":"TUNAOS","packages":[],"flatpaks":["org.mozilla.firefox"],"extraRun":[],"outputFilename":"x.iso"},"catalogVersion":""}`
	if err := os.WriteFile(reqPath, []byte(browser), 0o644); err != nil {
		t.Fatal(err)
	}
	code, evs := call(t, "build", "--request", reqPath, "--out", filepath.Join(dir, "x.iso"),
		"--workdir", dir, "--flatpaks", "none", "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("%d %v", code, evs)
	}
	b, _ := os.ReadFile(seen)
	var req map[string]any
	_ = json.Unmarshal(b, &req)
	if req["registry"] != "https://ghcr.io" || len(req["options"].(map[string]any)["flatpaks"].([]any)) != 0 {
		t.Fatalf("engine got %s", b)
	}
}

// fakeWriteMediumExe points the medium subcommand at this test binary.
func fakeWriteMediumExe(t *testing.T) {
	t.Helper()
	t.Setenv("FAKE_WRITE_MEDIUM", "1")
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("TUNAOS_MEDIA_WRITE_MEDIUM", exe)
}

func TestMediumStagesCell(t *testing.T) {
	fakeWriteMediumExe(t)
	dir := t.TempDir()
	out := filepath.Join(dir, "cell.img")
	code, evs := call(t, "medium", "--cell", "ghcr.io/tuna-os/brussels-installer:brussels-xfce-20261207", "--out", out)
	done := last(evs)
	sum := sha256.Sum256([]byte("CELL"))
	if code != 0 || done["event"] != "done" || done["path"] != out || done["bytes"] != float64(4) ||
		done["sha256"] != hex.EncodeToString(sum[:]) ||
		done["manifest"] != "sha256:5d1e1de95521dd31273571f66b92a8671755cb411d209c13bed4cab65db6f735" ||
		done["verified"] != true {
		t.Fatalf("%d %v", code, evs)
	}
}

func TestBuildRequestWithCellStagesInsteadOfBuilding(t *testing.T) {
	fakeWriteMediumExe(t)
	seen := fakeEngine(t)
	dir := t.TempDir()
	reqPath := filepath.Join(dir, "build-request.json")
	withCell := `{"schemaVersion":1,"kind":"build-request","customImage":true,"image":"ghcr.io/tuna-os/flounder:xfce","registry":"https://relay.tunaos.org","options":{"label":"TUNAOS","packages":[],"flatpaks":[],"extraRun":[],"outputFilename":"x.iso"},"catalogVersion":"","cell":"ghcr.io/tuna-os/brussels-installer:brussels-xfce-20261207"}`
	if err := os.WriteFile(reqPath, []byte(withCell), 0o644); err != nil {
		t.Fatal(err)
	}
	out := filepath.Join(dir, "cell.img")
	code, evs := call(t, "build", "--request", reqPath, "--out", out, "--workdir", dir, "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("%d %v", code, evs)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("cell request reached the ISO builder")
	}
}

// A catalog target with a pinned installer image is staged with medium
// instead of built, exactly like a cell in a build request. The pin values
// are Ohio's published installer image (image-installer run 49049779386).
func TestBuildTargetWithPinnedCellStagesInsteadOfBuilding(t *testing.T) {
	fakeWriteMediumExe(t)
	seen := fakeEngine(t)
	digest := "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	snapshot := `{"schemaVersion":1,"kind":"catalog-snapshot","snapshotDigest":"` + digest + `","targets":[{` +
		`"targetKey":"ohio:tuna:linux/amd64","availability":{"available":true},` +
		`"facts":{"compressedSize":1625549436},"publication":{"ref":"ghcr.io/tuna-os/ohio:stable"},` +
		`"target":{"variant":"ohio","flavor":"tuna","platform":"linux/amd64"},` +
		`"resolvedInputs":{},"qualification":{},"installer":` +
		`{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213","manifestDigest":"sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed","sha256":"sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921","sizeBytes":22579003904,"receiptDigest":"sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6","cosignIdentity":"https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f"}` +
		`}]}`
	config := `{"schema_version":2,` +
		`"desktops":[{"id":"tuna","default_flatpaks":[]}],` +
		`"output":{"filename_prefix":"tunaos","volume_label":"TUNAOS"},` +
		`"default_selection":{"kind":"leaf","leaf_id":"ohio:tuna:linux/amd64"},` +
		`"selection":{"facets":[` +
		`{"id":"desktop","label":"Desktop","values":[{"id":"tuna","label":"Tuna Desktop","description":""}]},` +
		`{"id":"base","label":"Base","values":[{"id":"ohio","label":"GNOME OS"}]},` +
		`{"id":"edition","label":"Edition","values":[{"id":"standard","label":"Standard"}]},` +
		`{"id":"hardware","label":"Hardware","values":[{"id":"generic","label":"Generic"}]},` +
		`{"id":"platform","label":"Platform","values":[{"id":"linux/amd64","label":"64-bit PC"}]}]}}`
	guided := `{"schemaVersion":1,"kind":"guided-image-catalog","snapshotDigest":"` + digest + `","leaves":[{` +
		`"id":"ohio:tuna:linux/amd64","source":{"kind":"target","targetKey":"ohio:tuna:linux/amd64"},` +
		`"facets":{"desktop":["tuna"],"base":["ohio"],"edition":["standard"],"hardware":["generic"],"platform":["linux/amd64"]}}]}`
	docs := map[string]string{
		"catalog-snapshot.json": snapshot,
		"builder-config.json":   config,
		"guided-catalog.json":   guided,
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if doc, ok := docs[strings.TrimPrefix(r.URL.Path, "/")]; ok {
			_, _ = w.Write([]byte(doc))
			return
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()

	dir := t.TempDir()
	out := filepath.Join(dir, "cell.img")
	code, evs := call(t, "build", "--target", "ohio:tuna:linux/amd64", "--out", out,
		"--workdir", dir, "--flatpaks", "none", "--base-url", srv.URL+"/")
	done := last(evs)
	sum := sha256.Sum256([]byte("CELL"))
	if code != 0 || done["event"] != "done" || done["path"] != out || done["bytes"] != float64(4) ||
		done["sha256"] != hex.EncodeToString(sum[:]) ||
		done["manifest"] != "sha256:5d1e1de95521dd31273571f66b92a8671755cb411d209c13bed4cab65db6f735" ||
		done["verified"] != true {
		t.Fatalf("%d %v", code, evs)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("pinned target reached the ISO builder")
	}
}

func TestBuildStopsOnImageMismatchBeforeTheEngine(t *testing.T) {
	seen := fakeEngine(t)
	var gotRegistry string
	pinOverlay = func(_ context.Context, reg string, _ []byte) ([]byte, buildreq.OverlayPin, error) {
		gotRegistry = reg
		return nil, buildreq.OverlayPin{}, protocol.Errorf(protocol.KindImageMismatch, "The live session files do not fit.")
	}
	code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
	if code != protocol.ExitFailure || last(evs)["kind"] != "image-mismatch" || gotRegistry != "https://ghcr.io" {
		t.Fatalf("%d %v (registry %q)", code, evs, gotRegistry)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("the engine ran after an image mismatch")
	}
}

func TestBuildUsesTheRepinnedRequest(t *testing.T) {
	seen := fakeEngine(t)
	pinOverlay = func(_ context.Context, _ string, doc []byte) ([]byte, buildreq.OverlayPin, error) {
		var m map[string]any
		_ = json.Unmarshal(doc, &m)
		m["resolvedInputs"].(map[string]any)["liveOverlayDigest"] = "sha256:" + strings.Repeat("e", 64)
		b, _ := json.Marshal(m)
		return b, buildreq.OverlayPin{From: "sha256:old", Base: "sha256:new", Overlay: "sha256:o"}, nil
	}
	dir := t.TempDir()
	code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(dir, "x.iso"),
		"--workdir", filepath.Join(dir, "work"), "--base-url", offline)
	if code != 0 {
		t.Fatalf("%d %v", code, evs)
	}
	b, _ := os.ReadFile(seen)
	if !strings.Contains(string(b), strings.Repeat("e", 64)) {
		t.Fatalf("engine got %s", b)
	}
	logged := false
	for _, e := range evs {
		logged = logged || (e["event"] == "log" && strings.Contains(e["message"].(string), "sha256:new"))
	}
	if !logged {
		t.Fatalf("re-pin not logged: %v", evs)
	}
}

func TestBuildUnknownTarget(t *testing.T) {
	fakeEngine(t)
	code, evs := call(t, "build", "--target", "nope:nope:linux/amd64", "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
	if code != protocol.ExitUsage || last(evs)["kind"] != "usage" {
		t.Fatalf("%d %v", code, evs)
	}
}

func TestEventsFileAndPreCancelled(t *testing.T) {
	dir := t.TempDir()
	events := filepath.Join(dir, "events.jsonl")
	cancel := filepath.Join(dir, "cancel")
	_ = os.WriteFile(cancel, nil, 0o644)
	fakeEngine(t)
	code, stdout := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(dir, "x.iso"),
		"--base-url", offline, "--events", events, "--cancel-file", cancel)
	if len(stdout) != 0 {
		t.Fatalf("events leaked to stdout with --events: %v", stdout)
	}
	b, _ := os.ReadFile(events)
	lines := strings.Split(strings.TrimSpace(string(b)), "\n")
	var e map[string]any
	_ = json.Unmarshal([]byte(lines[len(lines)-1]), &e)
	if code != protocol.ExitCancelled || e["kind"] != "cancelled" {
		t.Fatalf("exit %d, events:\n%s", code, b)
	}
}

func TestBuildTargetChecksTheCatalogSigner(t *testing.T) {
	seen := fakeEngine(t)
	var gotSigner imagesig.Signer
	var gotDigest string
	catalogVerify = func(_ context.Context, _, digest, _ string, s imagesig.Signer) (string, error) {
		gotSigner, gotDigest = s, digest
		return digest, nil
	}
	dir := t.TempDir()
	code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(dir, "x.iso"),
		"--workdir", filepath.Join(dir, "work"), "--base-url", offline)
	if code != 0 || gotSigner.IdentityRegexp() != imagesig.CatalogSigner.IdentityRegexp() || !strings.HasPrefix(gotDigest, "sha256:") {
		t.Fatalf("%d %v signer %v digest %q", code, evs, gotSigner, gotDigest)
	}
	if _, err := os.Stat(seen); err != nil {
		t.Fatal("a signed image did not reach the engine")
	}
}

func TestBuildRefusesUnsignedAndWrongSignerBeforeTheEngine(t *testing.T) {
	for name, tc := range map[string]struct {
		err    error
		kind   protocol.Kind
		reason string
	}{
		"unsigned":     {imagesig.ErrNoSignature, protocol.KindSignature, "unsigned"},
		"other-signer": {errors.New("no signature of sha256:x by tuna-os/tunaOS"), protocol.KindSignature, "other-signer"},
		"network":      {&imagesig.FetchError{Err: errors.New("registry unavailable")}, protocol.KindNetwork, ""},
	} {
		t.Run(name, func(t *testing.T) {
			seen := fakeEngine(t)
			catalogVerify = func(context.Context, string, string, string, imagesig.Signer) (string, error) {
				return "", tc.err
			}
			code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
			e := last(evs)
			if code != protocol.ExitFailure || e["kind"] != string(tc.kind) || (tc.reason != "" && e["reason"] != tc.reason) {
				t.Fatalf("%d %v", code, evs)
			}
			if _, err := os.Stat(seen); !os.IsNotExist(err) {
				t.Fatal("the engine ran for an image that is not signed by the catalog signer")
			}
		})
	}
}

// The real catalog check against a fake registry: each fault is reported by
// its cause, and none reaches the engine.
func TestBuildTargetReportsSignatureFaultsByCause(t *testing.T) {
	realVerify := catalogVerify
	type fixture struct {
		ca              *imagesigtest.CA
		reg             *imagesigtest.Registry
		index, platform string
	}
	other := func(t *testing.T, f *fixture, subject string) {
		f.reg.Attach(subject, f.ca.Signature(t, imagesigtest.CertFor("someone/else"), subject))
	}
	sigTag := func(digest string) string { return "manifests/" + strings.Replace(digest, ":", "-", 1) }
	for name, tc := range map[string]struct {
		setup  func(*testing.T, *fixture)
		kind   protocol.Kind
		reason any
	}{
		"unsigned":                      {func(*testing.T, *fixture) {}, protocol.KindSignature, "unsigned"},
		"malformed bundle":              {func(_ *testing.T, f *fixture) { f.reg.Attach(f.platform, []byte("{}")) }, protocol.KindNetwork, nil},
		"malformed bundle on the index": {func(_ *testing.T, f *fixture) { f.reg.Attach(f.index, []byte("{}")) }, protocol.KindNetwork, nil},
		"malformed payload": {func(_ *testing.T, f *fixture) {
			f.reg.Attach(f.platform, []byte(`{"dsseEnvelope":{"payload":"bm90IGpzb24="}}`))
		}, protocol.KindNetwork, nil},
		"malformed classic signature": {func(_ *testing.T, f *fixture) {
			f.reg.AttachClassic(f.platform, imagesigtest.Payload("ghcr.io/"+imagesigtest.Repo, f.platform), nil)
		}, protocol.KindNetwork, nil},
		"wrong signer":              {func(t *testing.T, f *fixture) { other(t, f, f.platform) }, protocol.KindSignature, "other-signer"},
		"wrong signer on the index": {func(t *testing.T, f *fixture) { other(t, f, f.index) }, protocol.KindSignature, "other-signer"},
		"missing bundle blob": {func(t *testing.T, f *fixture) {
			f.reg.Attach(f.platform, []byte("{}"))
			delete(f.reg.Blobs, imagesigtest.Digest([]byte("{}")))
		}, protocol.KindNetwork, nil},
		"missing classic payload": {func(t *testing.T, f *fixture) {
			f.reg.AttachClassic(f.platform, []byte("payload"), []byte("signature"))
			delete(f.reg.Blobs, imagesigtest.Digest([]byte("payload")))
		}, protocol.KindNetwork, nil},
		"signatures not served":              {func(_ *testing.T, f *fixture) { f.reg.Broken[sigTag(f.platform)] = 500 }, protocol.KindNetwork, nil},
		"signatures of the index not served": {func(_ *testing.T, f *fixture) { f.reg.Broken[sigTag(f.index)] = 500 }, protocol.KindNetwork, nil},
		"index not served":                   {func(_ *testing.T, f *fixture) { f.reg.Broken["manifests/"+f.index] = 500 }, protocol.KindNetwork, nil},
		// The request pins the index, so a registry that does not have it is
		// at fault: the user typed no name to check. The index may hold the
		// catalog signature, so this also comes before another signer.
		"index not found": {func(_ *testing.T, f *fixture) { delete(f.reg.Manifests, f.index) }, protocol.KindNetwork, nil},
		"index not found, wrong signer": {func(t *testing.T, f *fixture) {
			other(t, f, f.platform)
			delete(f.reg.Manifests, f.index)
		}, protocol.KindNetwork, nil},
		"index refused":                      {func(_ *testing.T, f *fixture) { f.reg.Broken["manifests/"+f.index] = 403 }, protocol.KindNetwork, nil},
		"signatures refused":                 {func(_ *testing.T, f *fixture) { f.reg.Broken[sigTag(f.platform)] = 403 }, protocol.KindNetwork, nil},
		"classic signatures refused":         {func(_ *testing.T, f *fixture) { f.reg.Broken[sigTag(f.platform)+".sig"] = 403 }, protocol.KindNetwork, nil},
		"signatures of the index refused":    {func(_ *testing.T, f *fixture) { f.reg.Broken[sigTag(f.index)] = 403 }, protocol.KindNetwork, nil},
		"index that differs from its digest": {func(_ *testing.T, f *fixture) { f.reg.Manifests[f.index] = []byte("{}") }, protocol.KindNetwork, nil},
		"broken trust root": {func(t *testing.T, f *fixture) {
			other(t, f, f.platform)
			customChecker = func() (*imagesig.Checker, error) { return imagesig.NewChecker([]byte("{")) }
		}, protocol.KindEngine, nil},
		// Only the index has a signature, so only its check needs the root.
		"no trust root for the index": {func(t *testing.T, f *fixture) {
			other(t, f, f.index)
			customChecker = func() (*imagesig.Checker, error) { return &imagesig.Checker{}, nil }
		}, protocol.KindEngine, nil},
	} {
		t.Run(name, func(t *testing.T) {
			seen := fakeEngine(t)
			f := &fixture{}
			f.ca, f.reg, _ = fakeCustomRegistry(t)
			f.index, f.platform = f.reg.PushIndex("catalog")
			tc.setup(t, f)
			// The catalog pins digests of its own; check the fake image.
			catalogVerify = func(ctx context.Context, _, _, _ string, s imagesig.Signer) (string, error) {
				return realVerify(ctx, customRef, f.platform, f.index, s)
			}
			code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
			if e := last(evs); code != protocol.ExitFailure || e["kind"] != string(tc.kind) || e["reason"] != tc.reason {
				t.Fatalf("%d %v", code, evs)
			}
			if _, err := os.Stat(seen); !os.IsNotExist(err) {
				t.Fatal("the engine ran for an image that did not pass the check")
			}
		})
	}
}

// For a custom image, only the manifest that the user named can be "not
// found". What the registry lists or serves after that is its own fault.
func TestCheckImageReportsRegistryFaultsByCause(t *testing.T) {
	sigTag := func(digest string) string { return "manifests/" + strings.Replace(digest, ":", "-", 1) }
	for name, tc := range map[string]struct {
		setup func(reg *imagesigtest.Registry, index, platform string)
		kind  protocol.Kind
	}{
		"image not found": {func(reg *imagesigtest.Registry, _, _ string) { delete(reg.Manifests, "latest") }, protocol.KindUsage},
		"image refused":   {func(reg *imagesigtest.Registry, _, _ string) { reg.Broken["manifests/latest"] = 403 }, protocol.KindUsage},
		"platform manifest not found": {func(reg *imagesigtest.Registry, _, platform string) {
			delete(reg.Manifests, platform)
		}, protocol.KindNetwork},
		"platform manifest refused": {func(reg *imagesigtest.Registry, _, platform string) {
			reg.Broken["manifests/"+platform] = 403
		}, protocol.KindNetwork},
		"signatures refused":         {func(reg *imagesigtest.Registry, index, _ string) { reg.Broken[sigTag(index)] = 403 }, protocol.KindNetwork},
		"classic signatures refused": {func(reg *imagesigtest.Registry, index, _ string) { reg.Broken[sigTag(index)+".sig"] = 403 }, protocol.KindNetwork},
	} {
		t.Run(name, func(t *testing.T) {
			_, reg, _ := fakeCustomRegistry(t)
			index, platform := reg.PushIndex("latest")
			tc.setup(reg, index, platform)
			signer, err := imagesig.ParseSigner(imagesigtest.Repo)
			if err != nil {
				t.Fatal(err)
			}
			_, err = checkImage(context.Background(), io.Discard, customRef, "", "", signer)
			var pe *protocol.Error
			if !errors.As(err, &pe) || pe.Kind != tc.kind {
				t.Fatalf("%v, want kind %s", err, tc.kind)
			}
		})
	}
}

func TestBuildChecksTheRepinnedBase(t *testing.T) {
	fakeEngine(t)
	newBase := "sha256:" + strings.Repeat("d", 64)
	pinOverlay = func(_ context.Context, _ string, doc []byte) ([]byte, buildreq.OverlayPin, error) {
		var m map[string]any
		_ = json.Unmarshal(doc, &m)
		m["resolvedInputs"].(map[string]any)["platformManifestDigest"] = newBase
		b, _ := json.Marshal(m)
		return b, buildreq.OverlayPin{From: "x", Base: newBase, Overlay: "sha256:o"}, nil
	}
	var checked []string
	catalogVerify = func(_ context.Context, _, digest, _ string, _ imagesig.Signer) (string, error) {
		checked = append(checked, digest)
		if digest == newBase {
			return "", imagesig.ErrNoSignature
		}
		return digest, nil
	}
	code, evs := call(t, "build", "--target", "flounder:xfce:linux/amd64", "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
	if code == 0 || last(evs)["kind"] != "signature" || len(checked) != 2 || checked[1] != newBase {
		t.Fatalf("%d %v checked %v", code, evs, checked)
	}
}

func TestBuildRequestCustomImageIsRefused(t *testing.T) {
	seen := fakeEngine(t)
	reqPath := filepath.Join(t.TempDir(), "build-request.json")
	if err := os.WriteFile(reqPath, []byte(`{"schemaVersion":1,"kind":"build-request","customImage":true,"image":"ghcr.io/someone/else:latest","registry":"https://ghcr.io","options":{}}`), 0o644); err != nil {
		t.Fatal(err)
	}
	code, evs := call(t, "build", "--request", reqPath, "--out", filepath.Join(t.TempDir(), "x.iso"), "--base-url", offline)
	if code != protocol.ExitUsage || last(evs)["kind"] != "usage" {
		t.Fatalf("%d %v", code, evs)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("a custom image request reached the engine")
	}
}
