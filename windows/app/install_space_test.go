package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"
)

// Layer totals of the two images that bracket the deployer failure, as
// `skopeo inspect` reports them (same numbers as deployer-scratch-capacity.bats).
const (
	deckCompressedBytes    int64 = 6757057180 // ghcr.io/ublue-os/bazzite-deck:stable
	bazziteCompressedBytes int64 = 5058316148 // ghcr.io/ublue-os/bazzite:stable
	gibBytes                     = int64(1) << 30
)

func TestScratchNeedGiB(t *testing.T) {
	for _, tc := range []struct {
		bytes int64
		want  int
	}{
		{deckCompressedBytes, 27},
		{bazziteCompressedBytes, 21},
		{gibBytes, 20}, // small images keep the floor
		{0, 20},        // unknown → floor, like the shell
		{-1, 20},
		{scratchDefaultCompressedBytes, 29},
	} {
		if got := scratchNeedGiB(tc.bytes); got != tc.want {
			t.Errorf("scratchNeedGiB(%d) = %d, want %d", tc.bytes, got, tc.want)
		}
	}
	// The default must cover every image we know of, or an unknown size
	// would under-reserve for the very image that motivated this check.
	if scratchNeedGiB(scratchDefaultCompressedBytes) < scratchNeedGiB(deckCompressedBytes) {
		t.Error("the default compressed size reserves less than bazzite-deck needs")
	}
}

func TestNewInstallSpaceReserve(t *testing.T) {
	s := newInstallSpace("ref", deckCompressedBytes, "registry", false)
	if s.ScratchGiB != 27 || s.BundleGiB != 0 || s.ReserveGiB != 29 {
		t.Errorf("deck without preload = %+v, want scratch 27, bundle 0, reserve 29", s)
	}
	// A pre-download still to come lands on the same drive and stays there
	// through the deploy.
	s = newInstallSpace("ref", deckCompressedBytes, "registry", true)
	if s.BundleGiB != 7 || s.ReserveGiB != 36 {
		t.Errorf("deck with preload = %+v, want bundle 7, reserve 36", s)
	}
}

// The failure this exists for (E2E run 38821484138): about 65 GiB free on
// the 80G VM's C:, a 40 GB root.disk, bazzite-deck. The deployer found 5 GiB
// beside its 20 GiB scratch and refused after the reboot; Windows must refuse
// first, and say what would fit.
func TestCheckInstallSpaceRefusesWhatTheDeployerWould(t *testing.T) {
	free := uint64(65 * gibBytes)
	deck := newInstallSpace("ghcr.io/ublue-os/bazzite-deck:stable", deckCompressedBytes, "registry", false)
	err := checkInstallSpaceWith("C", 40, 0, free, 0, deck, "Bazzite")
	if err == nil {
		t.Fatal("40 GB root.disk + bazzite-deck scratch on 65 GB free was accepted")
	}
	msg := err.Error()
	for _, want := range []string{"drive C:", "Bazzite", "40 GB", "about 29 GB", "65 GB free", "36 GB or less"} {
		if !strings.Contains(msg, want) {
			t.Errorf("refusal %q does not say %q", msg, want)
		}
	}
	for _, banned := range []string{"wootc", "TunaOS", "Bluefin"} {
		if strings.Contains(msg, banned) {
			t.Errorf("refusal names a product %q: %s", banned, msg)
		}
	}
	if err := checkInstallSpaceWith("C", 36, 0, free, 0, deck, "Bazzite"); err != nil {
		t.Errorf("the size the refusal offered is refused too: %v", err)
	}
	// The same drive holds a 40 GB disk for an image at the scratch floor.
	small := newInstallSpace("ghcr.io/tuna-os/yellowfin:gnome", 2*gibBytes, "registry", false)
	if err := checkInstallSpaceWith("C", 40, 0, free, 0, small, "Yellowfin"); err != nil {
		t.Errorf("a floor-sized image does not fit 40 GB on 65 GB free: %v", err)
	}
}

func TestCheckInstallSpaceNoDiskFits(t *testing.T) {
	deck := newInstallSpace("ref", deckCompressedBytes, "registry", false)
	err := checkInstallSpaceWith("D", 20, 0, uint64(40*gibBytes), 0, deck, "")
	short := fmt.Sprintf("%d GB", rootDiskFloorGiB+deck.ReserveGiB-40)
	if err == nil || !strings.Contains(err.Error(), short) || strings.Contains(err.Error(), "or less") {
		t.Fatalf("40 GB free cannot hold any disk plus %d GB, so it must say to free %s; got %v", deck.ReserveGiB, short, err)
	}
	if !strings.Contains(err.Error(), "installing Linux") || !strings.Contains(err.Error(), "drive D:") {
		t.Errorf("unbranded refusal should say Linux and name the drive: %v", err)
	}
}

// A scratch an earlier attempt left behind is already counted against free
// space and is reused by the deployer, so it must not be demanded twice.
func TestCheckInstallSpaceCreditsExistingScratch(t *testing.T) {
	deck := newInstallSpace("ref", deckCompressedBytes, "registry", false)
	free := uint64(50 * gibBytes) // 70 before a 20 GiB scratch was left behind
	if err := checkInstallSpaceWith("C", 40, 0, free, 20*gibBytes, deck, "x"); err != nil {
		t.Errorf("existing 20 GiB scratch not credited: %v", err)
	}
	// The credit never exceeds what this image's scratch needs.
	if err := checkInstallSpaceWith("C", 40, 0, uint64(40*gibBytes), 100*gibBytes, deck, "x"); err == nil {
		t.Error("an oversized leftover scratch was credited beyond the image's need")
	}
}

func writeOCIBundle(t *testing.T, dir, image string, layers ...int64) {
	t.Helper()
	descs := []map[string]any{}
	for i, n := range layers {
		descs = append(descs, map[string]any{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
			"digest": fmt.Sprintf("sha256:%064x", i+1), "size": n})
	}
	manifest, _ := json.Marshal(map[string]any{"schemaVersion": 2, "mediaType": mtOCIManifest,
		"config": map[string]any{"digest": "sha256:" + strings.Repeat("c", 64), "size": 100}, "layers": descs})
	sum := sha256.Sum256(manifest)
	hexDigest := hex.EncodeToString(sum[:])
	blobs := filepath.Join(dir, "oci", "blobs", "sha256")
	if err := os.MkdirAll(blobs, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(blobs, hexDigest), manifest, 0o644); err != nil {
		t.Fatal(err)
	}
	index, _ := json.Marshal(map[string]any{"schemaVersion": 2, "manifests": []map[string]any{
		{"mediaType": mtOCIManifest, "digest": "sha256:" + hexDigest, "size": len(manifest)}}})
	if err := os.WriteFile(filepath.Join(dir, "oci", "index.json"), index, 0o644); err != nil {
		t.Fatal(err)
	}
	info, _ := json.Marshal(BundleInfo{Image: image, Source: "predownload"})
	if err := os.WriteFile(filepath.Join(dir, "bundle.json"), info, 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestImageCompressedBytesPrefersStagedBundle(t *testing.T) {
	root := t.TempDir()
	writeOCIBundle(t, filepath.Join(root, "bundle"), "ghcr.io/x/y:1", 3*gibBytes, 2*gibBytes)
	old := imageSizeLookup
	defer func() { imageSizeLookup = old }()
	imageSizeLookup = func(context.Context, string) (int64, error) {
		t.Error("the registry was asked although a bundle is staged")
		return 0, errors.New("unexpected")
	}
	n, src := imageCompressedBytes(context.Background(), root, "ghcr.io/x/y:1")
	if n != 5*gibBytes || src != "bundle" {
		t.Errorf("bundle size = %d (%s), want %d (bundle)", n, src, 5*gibBytes)
	}
	if !bundleStagedFor(root, "ghcr.io/x/y:1") || bundleStagedFor(root, "ghcr.io/x/other:1") {
		t.Error("bundleStagedFor does not match the staged image exactly")
	}
}

func TestImageCompressedBytesRegistryThenDefault(t *testing.T) {
	old, oldPause := imageSizeLookup, imageSizeRetryPause
	defer func() { imageSizeLookup, imageSizeRetryPause = old, oldPause }()
	imageSizeRetryPause = time.Millisecond
	calls := 0
	imageSizeLookup = func(_ context.Context, ref string) (int64, error) {
		calls++
		if ref == "ghcr.io/x/down:1" {
			return 0, errors.New("offline")
		}
		return deckCompressedBytes, nil
	}
	root := t.TempDir()
	for i := 0; i < 2; i++ {
		if n, src := imageCompressedBytes(context.Background(), root, "ghcr.io/x/cached:1"); n != deckCompressedBytes || src != "registry" {
			t.Errorf("registry size = %d (%s)", n, src)
		}
	}
	if calls != 1 {
		t.Errorf("registry asked %d times for one ref, want 1 (cached)", calls)
	}
	if n, src := imageCompressedBytes(context.Background(), root, "ghcr.io/x/down:1"); n != scratchDefaultCompressedBytes || src != "default" {
		t.Errorf("unreachable registry = %d (%s), want the documented default", n, src)
	}
	if n, src := imageCompressedBytes(context.Background(), root, ""); n != scratchDefaultCompressedBytes || src != "default" {
		t.Errorf("empty ref = %d (%s), want default without a lookup", n, src)
	}
}

// One stalled registry read made the default image's plan ask for the
// large-image working space and refuse a drive with room (E2E run
// 50057664183). A stalled try is made again; a read that keeps failing is
// remembered for the next checks of the same plan.
func TestImageCompressedBytesRetriesAStalledRead(t *testing.T) {
	old, oldPause := imageSizeLookup, imageSizeRetryPause
	defer func() { imageSizeLookup, imageSizeRetryPause = old, oldPause }()
	imageSizeRetryPause = time.Millisecond
	calls := map[string]int{}
	imageSizeLookup = func(ctx context.Context, ref string) (int64, error) {
		calls[ref]++
		if ref == "ghcr.io/x/stall:1" && calls[ref] == 1 {
			<-ctx.Done() // the first try hangs until its own deadline
			return 0, ctx.Err()
		}
		if ref == "ghcr.io/x/gone:1" {
			return 0, errors.New("HTTP 404")
		}
		return 2 * gibBytes, nil
	}
	root := t.TempDir()
	start := time.Now()
	n, src := imageCompressedBytes(context.Background(), root, "ghcr.io/x/stall:1")
	if n != 2*gibBytes || src != "registry" {
		t.Fatalf("after a stalled try = %d (%s), want the registry size", n, src)
	}
	if took := time.Since(start); took < imageSizeAttemptTimeout || took >= imageSizeLookupTimeout {
		t.Errorf("the second try came after %v, want one attempt timeout (%v)", took, imageSizeAttemptTimeout)
	}
	for i := 0; i < 2; i++ {
		if n, src := imageCompressedBytes(context.Background(), root, "ghcr.io/x/gone:1"); n != scratchDefaultCompressedBytes || src != "default" {
			t.Errorf("unreadable size = %d (%s), want the documented default", n, src)
		}
	}
	if calls["ghcr.io/x/gone:1"] != imageSizeAttempts {
		t.Errorf("registry asked %d times for an unreadable size, want %d (then remembered)", calls["ghcr.io/x/gone:1"], imageSizeAttempts)
	}
}

func TestRegistryCompressedBytesSumsPlatformLayers(t *testing.T) {
	manifest, _ := json.Marshal(map[string]any{"schemaVersion": 2, "mediaType": mtOCIManifest,
		"config": map[string]any{"digest": "sha256:" + strings.Repeat("c", 64), "size": 999999},
		"layers": []map[string]any{{"digest": "sha256:" + strings.Repeat("1", 64), "size": 4 * gibBytes},
			{"digest": "sha256:" + strings.Repeat("2", 64), "size": 2*gibBytes + 7}}})
	sum := sha256.Sum256(manifest)
	digest := "sha256:" + hex.EncodeToString(sum[:])
	index, _ := json.Marshal(map[string]any{"schemaVersion": 2, "mediaType": mtOCIIndex, "manifests": []map[string]any{
		{"digest": "sha256:" + strings.Repeat("a", 64), "platform": map[string]string{"os": "linux", "architecture": "arm64"}},
		{"digest": digest, "platform": map[string]string{"os": "linux", "architecture": "amd64"}}}})
	var srv *httptest.Server
	blobFetched := false
	srv = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/v2/" && r.Header.Get("Authorization") == "":
			w.Header().Set("Www-Authenticate", `Bearer realm="`+srv.URL+`/token",service="test"`)
			w.WriteHeader(http.StatusUnauthorized)
		case r.URL.Path == "/token":
			json.NewEncoder(w).Encode(map[string]string{"token": "t"})
		case strings.HasSuffix(r.URL.Path, "/manifests/stable"):
			w.Write(index)
		case strings.HasSuffix(r.URL.Path, "/manifests/"+digest):
			w.Write(manifest)
		case strings.Contains(r.URL.Path, "/blobs/"):
			blobFetched = true
			w.WriteHeader(http.StatusNotFound)
		default:
			w.WriteHeader(http.StatusOK)
		}
	}))
	defer srv.Close()
	host := strings.TrimPrefix(srv.URL, "https://")
	n, err := registryCompressedBytes(context.Background(), srv.Client(), host+"/org/img:stable")
	if err != nil {
		t.Fatal(err)
	}
	if n != 6*gibBytes+7 {
		t.Errorf("layer total = %d, want %d (config excluded, amd64 manifest)", n, 6*gibBytes+7)
	}
	if blobFetched {
		t.Error("sizing the image downloaded a blob")
	}
}

// End to end through the install gate both the Wails GUI (StartInstall) and
// the native engine use.
func TestValidateInstallConfigRefusesWhenScratchDoesNotFit(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "0")
	oldFree, oldLookup := storageFreeBytesFn, imageSizeLookup
	defer func() { storageFreeBytesFn, imageSizeLookup = oldFree, oldLookup }()
	imageSizeLookup = func(context.Context, string) (int64, error) { return deckCompressedBytes, nil }
	var asked string
	storageFreeBytesFn = func(drive string) (uint64, bool) { asked = drive; return uint64(65 * gibBytes), true }

	a := &App{}
	imgs, err := a.GetImages()
	if err != nil || len(imgs) == 0 {
		t.Fatalf("no catalogue: %v", err)
	}
	cfg := InstallConfig{ImageRef: imgs[0].ImageRef, DiskSizeGB: 40, Encryption: "none", Bootloader: "auto",
		Username: "u", Password: "p", StorageDrive: "e:"}
	if _, err := a.validateInstallConfig(cfg); err == nil || !strings.Contains(err.Error(), "29 GB or less") {
		t.Fatalf("validateInstallConfig accepted or mis-explained an install that cannot fit: %v", err)
	}
	if asked != "E" {
		t.Errorf("free space read from drive %q, want the storage drive E", asked)
	}
	// A catalog image is downloaded before the restart, so its copy counts too.
	cfg.DiskSizeGB = 29
	if _, err := a.validateInstallConfig(cfg); err != nil {
		t.Errorf("29 GB + 36 GB on 65 GB free refused: %v", err)
	}
}

// A network drop while the new volume for Linux is sized: the step assumes
// the large default, and the check after the volume is made passes on it,
// with the network still down.
func TestNewVolumeSizeSurvivesANetworkDrop(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "0")
	oldFree, oldLookup, oldPause := storageFreeBytesFn, imageSizeLookup, imageSizeRetryPause
	defer func() { storageFreeBytesFn, imageSizeLookup, imageSizeRetryPause = oldFree, oldLookup, oldPause }()
	imageSizeRetryPause = time.Millisecond
	imageSizeLookup = func(context.Context, string) (int64, error) {
		return 0, errors.New("connection reset")
	}
	const ref = "ghcr.io/x/dropped-while-sizing:1"
	forget := func() {
		imageSizeCache.Lock()
		defer imageSizeCache.Unlock()
		delete(imageSizeCache.failed, ref)
	}
	forget()
	defer forget()

	space := installSpaceAt(context.Background(), t.TempDir(), ref)
	if space.SizeSource != "default" {
		t.Fatalf("space = %+v, want the default size", space)
	}
	volume := newVolumeSizeGiB(40, space.ReserveGiB)
	storageFreeBytesFn = func(string) (uint64, bool) { return uint64(volume) * uint64(gibBytes), true }
	forget() // the remembered failure can expire while the volume is made
	cfg := InstallConfig{ImageRef: ref, DiskSizeGB: 40, StorageDrive: "e"}
	if err := checkInstallSpace(context.Background(), cfg); err != nil {
		t.Errorf("the new volume of %d GB does not pass its own check: %v", volume, err)
	}
}

// The smallest image's reserve is the engine's minimum until GetInstallSpace
// answers; the native form pins the same constant (next test).
func TestSmallestImageReserveIsMinimum(t *testing.T) {
	if got := newInstallSpace("", 1, "registry", false).ReserveGiB; got != minimumInstallReserveGiB {
		t.Errorf("smallest image reserve = %d, want minimumInstallReserveGiB %d", got, minimumInstallReserveGiB)
	}
}

// The native form pins the engine's two numbers, and its
// decoder checks the reserve as the sum newInstallSpace makes.
func TestNativeFormSpaceConstantsMatchEngine(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "shell", "Wootc.Shell.Core", "ConsumerConfiguration.cs"))
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]int{"MinimumInstallReserveGb": minimumInstallReserveGiB, "WindowsHeadroomGb": 15} {
		m := regexp.MustCompile(`public const int ` + name + ` = (\d+);`).FindSubmatch(src)
		if m == nil {
			t.Fatalf("ConsumerConfiguration.cs no longer defines %s", name)
		}
		if n, _ := strconv.Atoi(string(m[1])); n != want {
			t.Errorf("ConsumerConfiguration.%s=%d, want %d", name, n, want)
		}
	}
	decoder, err := os.ReadFile(filepath.Join("..", "shell", "Wootc.Shell.Native", "NativeProtocol.cs"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(decoder, []byte(fmt.Sprintf("space.ReserveGiB != space.ScratchGiB + space.BundleGiB + %d", scratchDriveSlackGiB+deployerArtifactsGiB))) {
		t.Error("NativeProtocol.DecodeInstallSpace no longer checks the engine's reserve sum")
	}
}

// aurora-dx:stable: 5377 MiB of compressed layers (E2E run 49731242313).
const auroraDXCompressedBytes int64 = 5377 << 20

// A Linux disk smaller than the image's catalog minimum is refused before
// anything is written, and the refusal names both sizes and the way out.
func TestCheckDiskSizeRefusesBelowTheImageMinimum(t *testing.T) {
	err := checkDiskSizeWith(30, 45, "Aurora DX")
	if err == nil {
		t.Fatal("a 30 GB disk for an image that needs 45 GB was accepted")
	}
	for _, want := range []string{"Aurora DX", "45 GB", "30 GB"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("refusal %q does not say %q", err, want)
		}
	}
	for _, ok := range [][2]int{{45, 45}, {60, 45}, {0, 45}, {20, 20}} {
		if err := checkDiskSizeWith(ok[0], ok[1], "x"); err != nil {
			t.Errorf("checkDiskSizeWith(%d, %d) refused: %v", ok[0], ok[1], err)
		}
	}
}

// The free-space advice never offers a disk smaller than the image takes:
// when even its minimum does not fit, it says how much to free instead.
func TestCheckInstallSpaceAdviceRespectsTheImageMinimum(t *testing.T) {
	dx := newInstallSpace("ghcr.io/ublue-os/aurora-dx:stable", auroraDXCompressedBytes, "registry", false)
	if dx.ScratchGiB != 23 {
		t.Fatalf("aurora-dx scratch = %d GiB, want the 23 the deployer asked for in run 49731242313", dx.ScratchGiB)
	}
	free := uint64(58 * gibBytes) // C: of the E2E base image before the install
	largest := 58 - dx.ReserveGiB
	// Without a minimum the advice offers the largest disk that fits.
	err := checkInstallSpaceWith("C", 45, 0, free, 0, dx, "Aurora")
	if err == nil || !strings.Contains(err.Error(), fmt.Sprintf("%d GB or less", largest)) {
		t.Fatalf("no-minimum advice: %v", err)
	}
	// With a 45 GB minimum that disk is too small to offer.
	err = checkInstallSpaceWith("C", 45, 45, free, 0, dx, "Aurora")
	if err == nil {
		t.Fatal("45 GB + working space on 58 GB free was accepted")
	}
	msg := err.Error()
	short := 45 + dx.ReserveGiB - 58
	for _, want := range []string{"drive C:", "45 GB", "58 GB free", fmt.Sprintf("%d GB", short)} {
		if !strings.Contains(msg, want) {
			t.Errorf("refusal %q does not say %q", msg, want)
		}
	}
	if strings.Contains(msg, fmt.Sprintf("%d GB or less", largest)) {
		t.Errorf("refusal offers a %d GB disk, below the 45 GB minimum: %s", largest, msg)
	}
	// Freeing exactly that much makes it fit.
	if err := checkInstallSpaceWith("C", 45, 45, free+uint64(short)*uint64(gibBytes), 0, dx, "Aurora"); err != nil {
		t.Errorf("after freeing %d GB the install still does not fit: %v", short, err)
	}
}

func TestFindCatalogueImageMatchesPinnedRefsAndEarlierSources(t *testing.T) {
	override := []Image{{ID: "dx", ImageRef: "ghcr.io/ublue-os/aurora-dx:stable", MinDiskGiB: 60}}
	embedded := []Image{{ID: "dx", ImageRef: "ghcr.io/ublue-os/aurora-dx:stable", MinDiskGiB: 45}}
	img, ok := findCatalogueImage([][]Image{override, embedded}, "ghcr.io/ublue-os/aurora-dx:stable@sha256:"+strings.Repeat("a", 64))
	if !ok || img.MinDiskGiB != 60 {
		t.Fatalf("pinned ref found %+v %v, want the override's 60", img, ok)
	}
	if _, ok := findCatalogueImage([][]Image{embedded}, "ghcr.io/example/other:1"); ok {
		t.Error("an unlisted ref matched")
	}
}

func TestMinDiskGiBForAndDefaultDiskSize(t *testing.T) {
	old := catalogueImageFor
	defer func() { catalogueImageFor = old }()
	catalogueImageFor = func(ref string) (Image, bool) {
		switch ref {
		case "big":
			return Image{Name: "Aurora DX", MinDiskGiB: 45}, true
		case "small":
			return Image{Name: "Yellowfin"}, true
		}
		return Image{}, false
	}
	if n, name := minDiskGiBFor("big"); n != 45 || name != "Aurora DX" {
		t.Errorf("big = %d %q", n, name)
	}
	for _, ref := range []string{"small", "unknown"} {
		if n, _ := minDiskGiBFor(ref); n != rootDiskFloorGiB {
			t.Errorf("%s = %d, want the floor %d", ref, n, rootDiskFloorGiB)
		}
	}
	if got := defaultDiskSizeFor("big", defaultHeadlessDiskSizeGB); got != 45 {
		t.Errorf("default for big = %d, want 45", got)
	}
	if got := defaultDiskSizeFor("small", defaultHeadlessDiskSizeGB); got != defaultHeadlessDiskSizeGB {
		t.Errorf("default for small = %d, want it unchanged", got)
	}
}

// End to end through the install gate: a plan below the image's minimum is
// refused before the free space is even read.
func TestValidateInstallConfigRefusesDiskBelowImageMinimum(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "0")
	oldFree, oldLookup, oldCatalogue := storageFreeBytesFn, imageSizeLookup, catalogueImageFor
	defer func() { storageFreeBytesFn, imageSizeLookup, catalogueImageFor = oldFree, oldLookup, oldCatalogue }()
	imageSizeLookup = func(context.Context, string) (int64, error) { return auroraDXCompressedBytes, nil }
	reads := 0
	storageFreeBytesFn = func(string) (uint64, bool) { reads++; return uint64(200 * gibBytes), true }

	a := &App{}
	imgs, err := a.GetImages()
	if err != nil || len(imgs) == 0 {
		t.Fatalf("no catalogue: %v", err)
	}
	ref := imgs[0].ImageRef
	catalogueImageFor = func(r string) (Image, bool) {
		return Image{Name: "Big Image", ImageRef: ref, MinDiskGiB: 45}, r == ref
	}
	cfg := InstallConfig{ImageRef: ref, DiskSizeGB: 30, Encryption: "none", Bootloader: "auto",
		Username: "u", Password: "p", StorageDrive: "C:"}
	if _, err := a.validateInstallConfig(cfg); err == nil || !strings.Contains(err.Error(), "45 GB") {
		t.Fatalf("a 30 GB disk for a 45 GB image was accepted or mis-explained: %v", err)
	}
	if reads != 0 {
		t.Errorf("free space read %d times before the disk size was refused", reads)
	}
	cfg.DiskSizeGB = 45
	if _, err := a.validateInstallConfig(cfg); err != nil {
		t.Errorf("a 45 GB disk on 200 GB free refused: %v", err)
	}
}

// The embedded catalogue carries minDiskGiB from catalog/catalog.json.
func TestEmbeddedCatalogueMinDiskIsAtLeastTheFloor(t *testing.T) {
	for _, img := range embeddedCatalog {
		if img.MinDiskGiB != 0 && img.MinDiskGiB < rootDiskFloorGiB {
			t.Errorf("%s: minDiskGiB %d is below the %d GB floor", img.ID, img.MinDiskGiB, rootDiskFloorGiB)
		}
	}
}
