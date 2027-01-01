package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

const testGiB = uint64(1) << 30

func testLinuxRoomReceipt() LinuxRoomReceipt {
	return LinuxRoomReceipt{
		SchemaVersion:          1,
		DiskGUID:               "22222222-2222-2222-2222-222222222222",
		SourceCPartitionGUID:   "33333333-3333-3333-3333-333333333333",
		SourceCSizeBeforeBytes: 200 * testGiB,
		BootPartitionGUID:      "44444444-4444-4444-4444-444444444444",
		BootSizeBytes:          linuxRoomBootBytes,
		RootPartitionGUID:      "55555555-5555-5555-5555-555555555555",
		RootSizeBytes:          40 * testGiB,
		PartitionType:          linuxRoomPartitionType,
		CreatedAt:              "2026-12-04T00:00:00Z",
	}
}

func TestLinuxRoomReceiptRequiresTwoDedicatedLinuxPartitions(t *testing.T) {
	if err := testLinuxRoomReceipt().validate(); err != nil {
		t.Fatalf("valid receipt refused: %v", err)
	}
	tests := map[string]func(*LinuxRoomReceipt){
		"schema":              func(r *LinuxRoomReceipt) { r.SchemaVersion = 2 },
		"zero GUID":           func(r *LinuxRoomReceipt) { r.DiskGUID = "00000000-0000-0000-0000-000000000000" },
		"invalid GUID":        func(r *LinuxRoomReceipt) { r.RootPartitionGUID = "{55555555-5555-5555-5555-555555555555}" },
		"boot is Windows":     func(r *LinuxRoomReceipt) { r.BootPartitionGUID = r.SourceCPartitionGUID },
		"root is Windows":     func(r *LinuxRoomReceipt) { r.RootPartitionGUID = r.SourceCPartitionGUID },
		"boot is root":        func(r *LinuxRoomReceipt) { r.RootPartitionGUID = r.BootPartitionGUID },
		"basic data type":     func(r *LinuxRoomReceipt) { r.PartitionType = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7" },
		"boot size":           func(r *LinuxRoomReceipt) { r.BootSizeBytes = 512 << 20 },
		"root too small":      func(r *LinuxRoomReceipt) { r.RootSizeBytes = 19 * testGiB },
		"root not whole GiB":  func(r *LinuxRoomReceipt) { r.RootSizeBytes = 40*testGiB + 1 },
		"Windows size":        func(r *LinuxRoomReceipt) { r.SourceCSizeBeforeBytes = 41 * testGiB },
		"timestamp":           func(r *LinuxRoomReceipt) { r.CreatedAt = "yesterday" },
		"uppercase GUID form": func(r *LinuxRoomReceipt) { r.BootPartitionGUID = "AAAAAAAA-4444-4444-4444-444444444444" },
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			r := testLinuxRoomReceipt()
			mutate(&r)
			if r.validate() == nil {
				t.Fatal("unsafe receipt accepted")
			}
		})
	}
}

func TestLinuxRoomReceiptRejectsMalformedRecords(t *testing.T) {
	data, err := json.Marshal(testLinuxRoomReceipt())
	if err != nil {
		t.Fatal(err)
	}
	if receipt, err := decodeLinuxRoomReceipt(data); err != nil || receipt != testLinuxRoomReceipt() {
		t.Fatalf("receipt roundtrip: %v", err)
	}
	for _, bad := range [][]byte{
		append(append([]byte{}, data...), []byte(" {}")...),
		[]byte(strings.Repeat(" ", 4097)),
		[]byte(strings.Replace(string(data), `"schemaVersion":1`, `"unknown":true,"schemaVersion":1`, 1)),
		[]byte(`{}`),
	} {
		if _, err := decodeLinuxRoomReceipt(bad); err == nil {
			t.Fatalf("malformed receipt accepted: %.40s", bad)
		}
	}
}

// Stage 3 reads the partition GUIDs under these names; renaming one breaks
// the handoff silently, so the JSON keys are part of the contract.
func TestLinuxRoomReceiptNamesThePartitionGUIDsForLinux(t *testing.T) {
	data, err := json.Marshal(testLinuxRoomReceipt())
	if err != nil {
		t.Fatal(err)
	}
	var fields map[string]any
	if err := json.Unmarshal(data, &fields); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"bootPartitionGuid", "rootPartitionGuid", "diskGuid", "bootSizeBytes", "rootSizeBytes", "partitionType"} {
		if _, ok := fields[key]; !ok {
			t.Errorf("receipt JSON lacks %q", key)
		}
	}
}

func TestLinuxRoomReceiptPreservesExistingAuthority(t *testing.T) {
	path := filepath.Join(t.TempDir(), linuxRoomReceiptName)
	receipt := testLinuxRoomReceipt()
	if err := persistNewLinuxRoomReceipt(path, receipt); err != nil {
		t.Fatal(err)
	}
	original, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	replacement := receipt
	replacement.RootPartitionGUID = "66666666-6666-6666-6666-666666666666"
	if err := persistNewLinuxRoomReceipt(path, replacement); err == nil {
		t.Fatal("existing ownership replaced")
	}
	if actual, _ := os.ReadFile(path); string(actual) != string(original) {
		t.Fatal("prior authority changed")
	}
	invalid := receipt
	invalid.SchemaVersion = 0
	if err := persistNewLinuxRoomReceipt(filepath.Join(t.TempDir(), "invalid.json"), invalid); err == nil {
		t.Fatal("invalid receipt persisted")
	}
}

func TestLinuxRoomReceiptDoesNotFollowExistingSymlink(t *testing.T) {
	dir := t.TempDir()
	foreign := filepath.Join(dir, "foreign")
	path := filepath.Join(dir, linuxRoomReceiptName)
	if err := os.WriteFile(foreign, []byte("foreign bytes"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(foreign, path); err != nil {
		t.Skipf("symlinks unavailable: %v", err)
	}
	if err := persistNewLinuxRoomReceipt(path, testLinuxRoomReceipt()); err == nil {
		t.Fatal("followed symlink")
	}
	if actual, _ := os.ReadFile(foreign); string(actual) != "foreign bytes" {
		t.Fatal("foreign target modified")
	}
}

func TestLinuxRoomReceiptPowerShellDeclarationCarriesTheReceipt(t *testing.T) {
	declaration, err := linuxRoomReceiptPowerShell(testLinuxRoomReceipt())
	if err != nil || !strings.HasPrefix(declaration, "$receipt = ") || strings.Contains(declaration, "\"") {
		t.Fatalf("declaration %q: %v", declaration, err)
	}
	bad := testLinuxRoomReceipt()
	bad.PartitionType = ""
	if _, err := linuxRoomReceiptPowerShell(bad); err == nil {
		t.Fatal("invalid receipt declared to PowerShell")
	}
}

func TestLinuxRoomRemovalCompletionCleanupRetries(t *testing.T) {
	for _, failSuffix := range []string{".removal", ".deleted", "", ".complete"} {
		t.Run("failure-at-"+failSuffix, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), linuxRoomReceiptName)
			receipt := testLinuxRoomReceipt()
			for _, suffix := range []string{"", ".removal", ".deleted"} {
				if err := persistNewLinuxRoomReceipt(path+suffix, receipt); err != nil {
					t.Fatal(err)
				}
			}
			read := func(path string) (LinuxRoomReceipt, error) {
				data, err := os.ReadFile(path)
				if err != nil {
					return LinuxRoomReceipt{}, err
				}
				return decodeLinuxRoomReceipt(data)
			}
			failed := false
			remove := func(candidate string) error {
				if !failed && candidate == path+failSuffix {
					failed = true
					return os.ErrPermission
				}
				return os.Remove(candidate)
			}
			if err := finalizeLinuxRoomRemoval(path, receipt, read, remove); err == nil {
				t.Fatal("cleanup failure was hidden")
			}
			if authority, err := read(path + ".complete"); err != nil || authority != receipt {
				t.Fatalf("verified completion lost: %v", err)
			}
			if err := finalizeLinuxRoomRemoval(path, receipt, read, os.Remove); err != nil {
				t.Fatalf("safe cleanup retry: %v", err)
			}
			for _, suffix := range []string{"", ".removal", ".deleted", ".complete"} {
				if _, err := os.Lstat(path + suffix); !os.IsNotExist(err) {
					t.Fatalf("receipt remains: %s %v", suffix, err)
				}
			}
		})
	}
}

// Completion needs an observed deletion that names the same partitions.
func TestLinuxRoomRemovalCompletionNeedsAMatchingDeletion(t *testing.T) {
	path := filepath.Join(t.TempDir(), linuxRoomReceiptName)
	receipt := testLinuxRoomReceipt()
	if err := persistNewLinuxRoomReceipt(path, receipt); err != nil {
		t.Fatal(err)
	}
	read := func(path string) (LinuxRoomReceipt, error) {
		data, err := os.ReadFile(path)
		if err != nil {
			return LinuxRoomReceipt{}, err
		}
		return decodeLinuxRoomReceipt(data)
	}
	if err := finalizeLinuxRoomRemoval(path, receipt, read, os.Remove); err == nil {
		t.Fatal("completion recorded without an observed deletion")
	}
	other := receipt
	other.RootPartitionGUID = "66666666-6666-6666-6666-666666666666"
	if err := persistNewLinuxRoomReceipt(path+".deleted", other); err != nil {
		t.Fatal(err)
	}
	if err := finalizeLinuxRoomRemoval(path, receipt, read, os.Remove); err == nil {
		t.Fatal("completion recorded for another deletion")
	}
	if _, err := os.Lstat(path); err != nil {
		t.Fatalf("creation receipt lost after a refused completion: %v", err)
	}
}

func TestLinuxRoomSpaceDecision(t *testing.T) {
	const disk = 40
	room := linuxRoomBytes(disk)
	if room != linuxRoomBootBytes+disk*testGiB+linuxRoomSlackBytes {
		t.Fatalf("room = %d", room)
	}
	headroom := uint64(linuxRoomWindowsHeadroomGiB) * testGiB
	alsoOnC := uint64(disk+22) * testGiB
	exact := room + alsoOnC + headroom
	if err := checkLinuxRoomWith(disk, exact, alsoOnC); err != nil {
		t.Fatalf("exact fit refused: %v", err)
	}
	for name, c := range map[string]struct{ free, also uint64 }{
		"one byte short":       {exact - 1, alsoOnC},
		"room only, too small": {room + headroom - 1, 0},
	} {
		err := checkLinuxRoomWith(disk, c.free, c.also)
		if err == nil {
			t.Fatalf("%s: accepted", name)
		}
		// The person is not technical: the refusal names no partitions.
		if strings.Contains(strings.ToLower(err.Error()), "partition") {
			t.Fatalf("%s: refusal uses partition jargon", name)
		}
	}
	if err := checkLinuxRoomWith(19, 1<<62, 0); err == nil {
		t.Fatal("a Linux disk below the minimum was accepted")
	}
}

func TestCheckLinuxRoomRefusesARecordedRoomAndCountsRootDiskOnC(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "0")
	oldFree, oldLookup, oldRecorded := storageFreeBytesFn, imageSizeLookup, linuxRoomRecordedFn
	defer func() { storageFreeBytesFn, imageSizeLookup, linuxRoomRecordedFn = oldFree, oldLookup, oldRecorded }()
	imageSizeLookup = func(context.Context, string) (int64, error) { return deckCompressedBytes, nil }
	var asked []string
	free := uint64(0)
	storageFreeBytesFn = func(drive string) (uint64, bool) { asked = append(asked, drive); return free, true }
	linuxRoomRecordedFn = func() (bool, error) { return false, nil }

	cfg := InstallConfig{ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", DiskSizeGB: 40, StorageDrive: "D", ReplaceWindows: true}
	roomOnly := linuxRoomBytes(40) + uint64(linuxRoomWindowsHeadroomGiB)*testGiB
	free = roomOnly
	if err := checkLinuxRoom(context.Background(), cfg); err != nil {
		t.Fatalf("root.disk on D: still counted against C:: %v", err)
	}
	if len(asked) != 1 || asked[0] != "C" {
		t.Fatalf("free space read from %v, want C", asked)
	}
	cfg.StorageDrive = "C"
	if err := checkLinuxRoom(context.Background(), cfg); err == nil {
		t.Fatal("root.disk and its working space on C: were not counted")
	}
	free = 1 << 50
	if err := checkLinuxRoom(context.Background(), cfg); err != nil {
		t.Fatalf("ample space refused: %v", err)
	}

	linuxRoomRecordedFn = func() (bool, error) { return true, nil }
	if err := checkLinuxRoom(context.Background(), cfg); err == nil {
		t.Fatal("a second room was accepted while an earlier one is recorded")
	}
	unreadable := errors.New("receipt directory unsafe")
	linuxRoomRecordedFn = func() (bool, error) { return false, unreadable }
	if err := checkLinuxRoom(context.Background(), cfg); !errors.Is(err, unreadable) {
		t.Fatalf("unreadable record not refused: %v", err)
	}
}

// On a C:-only BitLocker PC, C: gives the new volume and then the room
// (#232); after both it keeps newVolumeKeepForWindowsGiB.
func TestCheckLinuxRoomCountsTheNewVolume(t *testing.T) {
	const disk, volume = 30, 56
	exact := linuxRoomBytes(disk) + uint64(volume+newVolumeKeepForWindowsGiB)*testGiB
	if err := checkLinuxRoomWithNewVolume(disk, volume, exact); err != nil {
		t.Fatalf("exact space refused: %v", err)
	}
	if err := checkLinuxRoomWithNewVolume(disk, volume, exact-1); err == nil {
		t.Fatal("one byte short accepted")
	}
	if err := checkLinuxRoomWithNewVolume(19, volume, 1<<62); err == nil {
		t.Fatal("a Linux disk under 20 GB accepted")
	}
	if err := checkLinuxRoomWithNewVolume(disk, 0, 1<<62); err == nil {
		t.Fatal("a new volume without a size accepted")
	}

	t.Setenv("WOOTC_PRELOAD", "0")
	oldFree, oldLookup, oldRecorded := storageFreeBytesFn, imageSizeLookup, linuxRoomRecordedFn
	defer func() { storageFreeBytesFn, imageSizeLookup, linuxRoomRecordedFn = oldFree, oldLookup, oldRecorded }()
	imageSizeLookup = func(context.Context, string) (int64, error) { return deckCompressedBytes, nil }
	linuxRoomRecordedFn = func() (bool, error) { return false, nil }
	cfg := InstallConfig{ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", DiskSizeGB: disk, StorageDrive: "C", ReplaceWindows: true, newVolume: true}
	reserve := installSpaceAt(context.Background(), storageWootcDir("C"), cfg.ImageRef).ReserveGiB
	need := linuxRoomBytes(disk) + uint64(newVolumeSizeGiB(disk, reserve)+newVolumeKeepForWindowsGiB)*testGiB
	free := need - 1
	storageFreeBytesFn = func(string) (uint64, bool) { return free, true }
	if err := checkLinuxRoom(context.Background(), cfg); err == nil {
		t.Fatal("the room was accepted without space for the new volume")
	}
	free = need
	if err := checkLinuxRoom(context.Background(), cfg); err != nil {
		t.Fatalf("space for the new volume and the room refused: %v", err)
	}
}

// The plan of a C:-only BitLocker PC: the new volume holds root.disk, so the
// plan is not "Linux stored on the BitLocker C:" (#232). Only E2E drive mode
// allows it until a nightly passes.
func TestReplaceWindowsWithTheNewVolume(t *testing.T) {
	var roomChecks int
	policy := installPolicy{
		policyCatalog: listedTestImages,
		systemInfo:    func() SystemInfo { return SystemInfo{BitLockerOn: true, BitLockerState: "on"} },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		checkRoom:     func(context.Context, InstallConfig) error { roomChecks++; return nil },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	cfg := InstallConfig{ImageRef: testImage, Username: "alice", StorageDrive: "C", ReplaceWindows: true, newVolume: true}
	policy.support = supportPolicyFor("beta", Branding{}, true)
	validated, err := policy.validate(context.Background(), cfg)
	if err != nil || roomChecks != 1 {
		t.Fatalf("drive mode: err=%v room checks=%d", err, roomChecks)
	}
	if !validated.newVolume || !validated.ReplaceWindows {
		t.Fatal("validation dropped a choice of the plan")
	}
	onC := cfg
	onC.newVolume = false
	if _, err := policy.validate(context.Background(), onC); err == nil {
		t.Fatal("Linux stored on the BitLocker C: accepted")
	}
	for _, channel := range []string{"alpha", "beta", "stable"} {
		policy.support = supportPolicyFor(channel, Branding{}, false)
		if _, err := policy.validate(context.Background(), cfg); (err == nil) != policy.support.replaceWindowsBitLocker {
			t.Fatalf("%s: err=%v", channel, err)
		}
	}
	if roomChecks != 1 {
		t.Fatalf("a refused plan reached the room check (%d)", roomChecks)
	}
}

func TestInstallPolicyChecksTheRoomOnlyForReplaceWindows(t *testing.T) {
	var roomChecks int
	refused := errors.New("room refused")
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       SupportPolicy{ExperimentalImages: true, BitLockerSupported: true, ReplaceWindowsOffered: true},
		systemInfo:    func() SystemInfo { return SystemInfo{} },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		checkRoom:     func(context.Context, InstallConfig) error { roomChecks++; return refused },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	if _, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice"}); err != nil || roomChecks != 0 {
		t.Fatalf("beside-Windows plan: err=%v room checks=%d", err, roomChecks)
	}
	if _, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true}); !errors.Is(err, refused) || roomChecks != 1 {
		t.Fatalf("replace-Windows plan: err=%v room checks=%d", err, roomChecks)
	}
	policy.checkRoom = nil
	if _, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true}); err == nil {
		t.Fatal("replace-Windows plan accepted without a room check")
	}
}

// offeredReplacePolicy is a real user's policy with the choice turned on, so
// the per-case refusals stay tested while the choice is hidden (#949).
func offeredReplacePolicy(channel string) SupportPolicy {
	pol := supportPolicyFor(channel, Branding{}, false)
	pol.ReplaceWindowsOffered = true
	return pol
}

// "Replace Windows" deletes Windows for good, and its cancelled and power-loss
// removal proofs have not run (#949): only the E2E cell gets the choice.
func TestReplaceWindowsIsHiddenOutsideDriveMode(t *testing.T) {
	for _, channel := range []string{"alpha", "beta", "stable"} {
		for _, drive := range []bool{false, true} {
			if got := supportPolicyFor(channel, Branding{}, drive).ReplaceWindowsOffered; got != drive {
				t.Errorf("%s (drive mode %v): Replace Windows offered = %v", channel, drive, got)
			}
		}
		refusing := installPolicy{
			images:        listedTestImages,
			policyCatalog: listedTestImages,
			support:       supportPolicyFor(channel, Branding{}, false),
			systemInfo:    func() SystemInfo { return SystemInfo{} },
			checkPlatform: func(InstallConfig) error { return nil },
			checkSpace:    func(context.Context, InstallConfig) error { return nil },
			checkRoom: func(context.Context, InstallConfig) error {
				t.Error("a hidden choice reached the room check")
				return nil
			},
			profiles: func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
		}
		if _, err := refusing.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true}); err == nil {
			t.Errorf("%s: a replaceWindows request was accepted outside drive mode", channel)
		}
	}
}

// Where the choice is offered, it still refuses the cases no E2E has carried
// through.
func TestReplaceWindowsIsOfferedOnlyForTheProvenCase(t *testing.T) {
	for _, channel := range []string{"alpha", "beta", "stable"} {
		for _, drive := range []bool{false, true} {
			// The shell hides the choice for a composefs image by this field.
			wire, err := json.Marshal(supportPolicyFor(channel, Branding{}, drive))
			if err != nil {
				t.Fatal(err)
			}
			if want := fmt.Sprintf(`"replaceWindowsComposefs":%v`, drive); !strings.Contains(string(wire), want) {
				t.Fatalf("%s (drive mode %v): the policy does not tell the shell %s: %s", channel, drive, want, wire)
			}
		}
	}
	var roomChecks int
	si := SystemInfo{}
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       offeredReplacePolicy("stable"),
		systemInfo:    func() SystemInfo { return si },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		checkRoom:     func(context.Context, InstallConfig) error { roomChecks++; return nil },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	ok := InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true}
	if _, err := policy.validate(context.Background(), ok); err != nil || roomChecks != 1 {
		t.Fatalf("the proven case was refused: err=%v room checks=%d", err, roomChecks)
	}
	for name, cfg := range map[string]InstallConfig{
		"Linux encrypted": {ImageRef: testImage, Username: "alice", ReplaceWindows: true, Encryption: "luks-passphrase"},
		"composefs":       {Username: "alice", ReplaceWindows: true, ComposeFS: true},
		"systemd-boot":    {Username: "alice", ReplaceWindows: true, Bootloader: "systemd-boot"},
		"other drive":     {Username: "alice", ReplaceWindows: true, StorageDrive: "D"},
	} {
		if _, err := policy.validate(context.Background(), cfg); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	// A composefs image (Bluefin Dakota, #232) is not proven yet: only the
	// E2E cell may replace Windows with it.
	drive := installPolicy{support: supportPolicyFor("stable", Branding{}, true), systemInfo: policy.systemInfo,
		checkPlatform: policy.checkPlatform, checkSpace: policy.checkSpace, checkRoom: func(context.Context, InstallConfig) error { return nil },
		profiles: policy.profiles, policyCatalog: policy.policyCatalog}
	for _, cfg := range []InstallConfig{
		{ImageRef: testImage, Username: "alice", ReplaceWindows: true, ComposeFS: true, Bootloader: "systemd-boot"},
		{ImageRef: testImage, Username: "alice", ReplaceWindows: true, Bootloader: "systemd-boot"},
	} {
		if _, err := drive.validate(context.Background(), cfg); err != nil {
			t.Errorf("E2E drive mode refused composefs %+v: %v", cfg, err)
		}
	}
	if _, err := drive.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true, ComposeFS: true, Encryption: "luks-passphrase"}); err == nil {
		t.Error("E2E drive mode accepted an encrypted composefs Linux")
	}
	// A BitLocker C: (#232) is not proven yet: refused for real users.
	si = SystemInfo{BitLockerOn: true, BitLockerState: "on"}
	if _, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true, StorageDrive: "D"}); err == nil {
		t.Error("BitLocker C: accepted outside E2E drive mode")
	}
	// In E2E drive mode: only with Linux stored on another drive, and only
	// once Windows has finished encrypting C:.
	policy.support = supportPolicyFor("stable", Branding{}, true)
	if _, err := policy.validate(context.Background(), ok); err == nil {
		t.Error("BitLocker C: accepted with Linux stored on C:")
	}
	if _, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true, StorageDrive: "C:"}); err == nil {
		t.Error("BitLocker C: accepted with Linux stored on C:")
	}
	if roomChecks != 1 {
		t.Fatalf("a refused plan reached the room check (%d)", roomChecks)
	}
	other := InstallConfig{ImageRef: testImage, Username: "alice", ReplaceWindows: true, StorageDrive: "D"}
	if _, err := policy.validate(context.Background(), other); err != nil || roomChecks != 2 {
		t.Fatalf("BitLocker C: with Linux on D: refused: err=%v room checks=%d", err, roomChecks)
	}
	si.BitLockerState = "encrypting"
	if _, err := policy.validate(context.Background(), other); err == nil {
		t.Error("accepted while C: is still being encrypted")
	}
	// The alpha channel still installs nothing on a BitLocker PC (#34).
	policy.support = supportPolicyFor("alpha", Branding{}, true)
	si.BitLockerState = "on"
	if _, err := policy.validate(context.Background(), other); err == nil {
		t.Error("alpha accepted a BitLocker PC")
	}
	if roomChecks != 2 {
		t.Fatalf("a refused plan reached the room check (%d)", roomChecks)
	}
}

// The shell sends the catalogue defaults (bootloader "auto", composeFs false)
// for every image, so the engine must refuse from the image's own catalogue
// entry, whichever of its catalogues lists it (#547).
func TestReplaceWindowsReadsTheBootStackOfTheCatalogueImage(t *testing.T) {
	catalog, err := policyCatalogAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	list := func(images ...Image) func() ([]Image, error) {
		return func() ([]Image, error) { return images, nil }
	}
	newPolicy := func(driveMode bool) installPolicy {
		support := supportPolicyFor("stable", Branding{}, driveMode)
		support.ReplaceWindowsOffered = true
		return installPolicy{
			support: support,
			images:  list(), optInImages: list(), policyCatalog: list(),
			systemInfo:    func() SystemInfo { return SystemInfo{} },
			checkPlatform: func(InstallConfig) error { return nil },
			checkSpace:    func(context.Context, InstallConfig) error { return nil },
			checkRoom:     func(context.Context, InstallConfig) error { return nil },
			profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
		}
	}
	plan := func(ref string) InstallConfig {
		return InstallConfig{ImageRef: ref, Username: "alice", Bootloader: "auto", ReplaceWindows: true}
	}
	images := append([]Image{
		{ID: "only-composefs", ImageRef: "ghcr.io/example/composefs:1", ComposeFS: true, Bootloader: "auto"},
		{ID: "only-systemd-boot", ImageRef: "ghcr.io/example/sdboot:1", Bootloader: "systemd-boot"},
	}, catalog...)
	var dakota, grub bool
	for _, img := range images {
		unproven := img.ComposeFS || img.Bootloader == "systemd-boot"
		dakota = dakota || (img.ID == "dakota" && unproven)
		grub = grub || !unproven
		for source, place := range map[string]func(*installPolicy){
			"images":         func(p *installPolicy) { p.images = list(img) },
			"opt-in images":  func(p *installPolicy) { p.optInImages = list(img) },
			"policy catalog": func(p *installPolicy) { p.policyCatalog = list(img) },
		} {
			for _, driveMode := range []bool{false, true} {
				policy := newPolicy(driveMode)
				place(&policy)
				got, err := policy.validate(context.Background(), plan(img.ImageRef))
				if refused := err != nil; refused != (unproven && !driveMode) {
					t.Errorf("%s from %s (drive mode %v): err=%v", img.ID, source, driveMode, err)
				}
				// The deployer still picks the backend itself.
				if err == nil && (got.Bootloader != "auto" || got.ComposeFS) {
					t.Errorf("%s: validation changed the boot stack of the plan: %+v", img.ID, got)
				}
			}
			policy := newPolicy(false)
			place(&policy)
			beside := plan(img.ImageRef)
			beside.ReplaceWindows = false
			if _, err := policy.validate(context.Background(), beside); err != nil {
				t.Errorf("%s beside Windows: %v", img.ID, err)
			}
		}
	}
	if !dakota || !grub {
		t.Fatalf("the catalogue must cover both cases: dakota=%v grub=%v", dakota, grub)
	}
	// A custom image is in no catalogue: the plan's own values decide.
	custom := plan("ghcr.io/example/custom:1")
	if _, err := newPolicy(false).validate(context.Background(), custom); err != nil {
		t.Errorf("custom image: %v", err)
	}
	custom.ComposeFS = true
	if _, err := newPolicy(false).validate(context.Background(), custom); err == nil {
		t.Error("custom composefs image accepted")
	}
	// Without its catalogue the engine cannot know the boot stack.
	unreadable := newPolicy(false)
	unreadable.policyCatalog = func() ([]Image, error) { return nil, errors.New("unreadable") }
	if _, err := unreadable.validate(context.Background(), plan("ghcr.io/example/custom:1")); err == nil {
		t.Error("accepted with an unreadable catalogue")
	}
}

// On a BitLocker C:, Linux reads C: with its recovery key to copy the
// person's files before Windows is removed (#232). Without the key no space
// is taken from Windows.
func TestReplaceWindowsKeepsTheRecoveryKeyBeforeTheRoom(t *testing.T) {
	const key = "111111-222222-333333-444444-555555-666666-777777-888888"
	var written []string
	capture := func(k string) func(string) string { return func(string) string { return k } }
	write := func(err error) func(string) error {
		return func(k string) error { written = append(written, k); return err }
	}
	if err := keepRoomRecoveryKey("off", capture(""), write(nil)); err != nil || len(written) != 0 {
		t.Fatalf("an unencrypted C: needs no key: %v %v", err, written)
	}
	if err := keepRoomRecoveryKey("on", capture(key), write(nil)); err != nil || strings.Join(written, ",") != key {
		t.Fatalf("the key was not stored: %v %v", err, written)
	}
	if err := keepRoomRecoveryKey("on", capture(""), write(nil)); err == nil {
		t.Fatal("a BitLocker C: without a readable key was accepted")
	}
	if err := keepRoomRecoveryKey("on", capture(key), write(errors.New("acl"))); err == nil {
		t.Fatal("a key that could not be stored was accepted")
	}
	for _, state := range []string{"encrypting", "decrypting", "unknown"} {
		if err := keepRoomRecoveryKey(state, capture(key), write(nil)); err == nil {
			t.Fatalf("%s accepted", state)
		}
	}
}

func TestNativeInstallPlanCarriesReplaceWindows(t *testing.T) {
	with := strings.Replace(nativeInstallPlanFixture, `"windowsLook":false`, `"windowsLook":false,"replaceWindows":true`, 1)
	plan, err := decodeNativeInstallPlan(json.RawMessage(with))
	if err != nil || !plan.ReplaceWindows {
		t.Fatalf("replace-Windows plan: %+v %v", plan, err)
	}
	plan, err = decodeNativeInstallPlan(json.RawMessage(nativeInstallPlanFixture))
	if err != nil || plan.ReplaceWindows {
		t.Fatalf("plan without the choice must install beside Windows: %+v %v", plan, err)
	}
	for _, bad := range []string{
		strings.Replace(nativeInstallPlanFixture, `"windowsLook":false`, `"windowsLook":false,"replaceWindows":null`, 1),
		strings.Replace(nativeInstallPlanFixture, `"windowsLook":false`, `"windowsLook":false,"replaceWindows":"yes"`, 1),
		strings.Replace(nativeInstallPlanFixture, `"windowsLook":false`, `"windowsLook":false,"replaceWindows":true,"replaceWindows":true`, 1),
	} {
		if _, err := decodeNativeInstallPlan(json.RawMessage(bad)); err == nil {
			t.Fatalf("malformed choice accepted: %s", bad)
		}
	}
}

func TestNativeMaintenanceGivesBackTheLinuxRoomOnlyWhenVerified(t *testing.T) {
	plan := NativeMaintenancePlan{Action: nativeMaintenanceUninstall, RemovePartition: true}
	info := UninstallInfo{Found: true, Orphaned: true, StorageDrive: "C"}
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{Info: info}); err == nil {
		t.Fatal("give-back admitted without any verified space")
	}
	info.LinuxRoomReason = "kept for a reason"
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{Info: info}); err == nil || !strings.Contains(err.Error(), info.LinuxRoomReason) {
		t.Fatalf("the engine's reason was not passed on: %v", err)
	}
	info.LinuxRoomReason = ""
	info.LinuxRoom, info.LinuxRoomGB = true, 41
	facts, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{Info: info})
	if err != nil {
		t.Fatalf("verified space refused: %v", err)
	}
	changed := info
	changed.LinuxRoomGB = 61
	if other, _ := admitNativeMaintenance(plan, nativeMaintenanceObservation{Info: changed}); other == facts {
		t.Fatal("a changed room does not change the admitted facts")
	}
	if got := linuxRoomGrantGB(plan, info); got != 41 {
		t.Fatalf("grant names %v GB", got)
	}
	if got := linuxRoomGrantGB(NativeMaintenancePlan{Action: nativeMaintenanceUninstall}, info); got != 0 {
		t.Fatalf("a keep-the-space uninstall names %v GB", got)
	}
}

// The room's file on the storage volume is an install output, and the data
// partition audit must know it as a product file.
func TestLinuxRoomHandoffIsAKnownInstallFile(t *testing.T) {
	root := t.TempDir()
	if hasInstallAttempt(root) {
		t.Fatal("empty root reported as an install attempt")
	}
	if err := os.MkdirAll(filepath.Join(root, "install"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "install", linuxRoomHandoffName), []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	if !hasInstallAttempt(root) {
		t.Fatal("the Linux room copy is not an install attempt")
	}
	policy, err := os.ReadFile("partition-policy.ps1")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(policy), "'wootc/install/"+linuxRoomHandoffName+"'") {
		t.Fatal("the partition contents audit does not list the Linux room copy")
	}
}

// Windows passes the embedded policy on the powershell.exe command line,
// which holds at most 32767 characters.
func TestPartitionPoliciesFitTheWindowsCommandLine(t *testing.T) {
	for _, policy := range []string{"partition-policy-linux-room.ps1", "partition-policy-data-volume.ps1"} {
		total := 0
		for _, name := range []string{"partition-policy.ps1", policy} {
			data, err := os.ReadFile(name)
			if err != nil {
				t.Fatal(err)
			}
			for _, b := range data {
				if b > 0x7e || (b < 0x20 && b != '\n' && b != '\r' && b != '\t') {
					t.Fatalf("%s holds a byte that is not printable ASCII", name)
				}
			}
			total += len(data)
		}
		if total > 28000 {
			t.Fatalf("policy scripts with %s are %d bytes; the command line leaves too little room", policy, total)
		}
	}
}

// Stage 3 copies the /boot of root.disk block for block, and that /boot is
// 2 GiB: a 1 GiB room refused the copy (E2E run 47524509890). A receipt of
// the old 1 GiB room does not validate, so stage 3 is never armed for it.
func TestLinuxRoomBootHoldsTheRootDiskBoot(t *testing.T) {
	if linuxRoomBootBytes < 2*testGiB {
		t.Fatalf("the /boot room is %d bytes, smaller than the 2 GiB /boot of root.disk", linuxRoomBootBytes)
	}
	old := testLinuxRoomReceipt()
	old.BootSizeBytes = testGiB
	if err := old.validate(); err == nil {
		t.Fatal("a 1 GiB /boot room validated")
	}
}

func createdLinuxRoomOutput(t *testing.T, receipt LinuxRoomReceipt) string {
	t.Helper()
	data, err := json.Marshal(map[string]any{"rolledBack": false, "error": "", "receipt": receipt})
	if err != nil {
		t.Fatal(err)
	}
	return "WARNING: a warning line\r\n" + string(data) + "\r\n"
}

// A room that the script undid changed nothing: no disk change is reported
// (#614), the marker goes, and a retry succeeds and reports its change.
func TestLinuxRoomRolledBackReportsNoChangeAndCanBeRetried(t *testing.T) {
	path := filepath.Join(t.TempDir(), linuxRoomReceiptName)
	var changes []string
	changed := func(change string) { changes = append(changes, change) }
	var handedOff []LinuxRoomReceipt
	handoff := func(receipt LinuxRoomReceipt) error { handedOff = append(handedOff, receipt); return nil }
	err := makeLinuxRoomWith(path, 40*testGiB, func() (string, error) {
		if _, err := os.Lstat(path + ".pending"); err != nil {
			t.Errorf("storage work started without the pending marker: %v", err)
		}
		return `{"rolledBack":true,"error":"reason from Windows","receipt":null}` + "\r\n", nil
	}, handoff, changed)
	if err == nil || !strings.Contains(err.Error(), "reason from Windows") {
		t.Fatalf("the refusal does not carry its reason: %v", err)
	}
	if len(changes) != 0 || len(handedOff) != 0 {
		t.Errorf("an attempt that changed nothing reported %v and handed off %v", changes, handedOff)
	}
	for _, name := range []string{path, path + ".pending"} {
		if _, err := os.Lstat(name); !os.IsNotExist(err) {
			t.Errorf("%s is left after an attempt that changed nothing: %v", filepath.Base(name), err)
		}
	}

	want := testLinuxRoomReceipt()
	if err := makeLinuxRoomWith(path, 40*testGiB, func() (string, error) { return createdLinuxRoomOutput(t, want), nil }, handoff, changed); err != nil {
		t.Fatalf("retry refused: %v", err)
	}
	if !slices.Equal(changes, []string{HostChangeDisk}) {
		t.Errorf("the created room reported %v", changes)
	}
	if !slices.Equal(handedOff, []LinuxRoomReceipt{want}) {
		t.Errorf("handed off %v", handedOff)
	}
	if data, err := os.ReadFile(path); err != nil {
		t.Error(err)
	} else if saved, err := decodeLinuxRoomReceipt(data); err != nil || saved != want {
		t.Errorf("saved receipt = %+v, %v", saved, err)
	}
	if _, err := os.Lstat(path + ".pending"); !os.IsNotExist(err) {
		t.Errorf("the pending marker is left after a finished creation: %v", err)
	}
}

// Anything but a verified "nothing changed" reports a disk change and keeps
// the marker: C: may be smaller, or hold partitions that no receipt names.
func TestLinuxRoomUnverifiedFailureReportsAChangeAndKeepsTheMarker(t *testing.T) {
	created := createdLinuxRoomOutput(t, testLinuxRoomReceipt())
	invalid := testLinuxRoomReceipt()
	invalid.PartitionType = ""
	saved := func(LinuxRoomReceipt) error { return nil }
	for name, tc := range map[string]struct {
		out       string
		err       error
		rootBytes uint64
		handoff   func(LinuxRoomReceipt) error
	}{
		"script error":                  {"Mock shrink failure", errors.New("exit status 1"), 40 * testGiB, saved},
		"rollback claimed by a failure": {`{"rolledBack":true,"error":"x"}`, errors.New("exit status 1"), 40 * testGiB, saved},
		"unparsable output":             {"not JSON", nil, 40 * testGiB, saved},
		"no output":                     {"", nil, 40 * testGiB, saved},
		"no receipt":                    {`{"rolledBack":false,"error":"","receipt":null}`, nil, 40 * testGiB, saved},
		"invalid receipt":               {createdLinuxRoomOutput(t, invalid), nil, 40 * testGiB, saved},
		"wrong size":                    {created, nil, 41 * testGiB, saved},
		"failed copy for Linux":         {created, nil, 40 * testGiB, func(LinuxRoomReceipt) error { return errors.New("disk full") }},
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), linuxRoomReceiptName)
			var changes []string
			changed := func(change string) { changes = append(changes, change) }
			if err := makeLinuxRoomWith(path, tc.rootBytes, func() (string, error) { return tc.out, tc.err }, tc.handoff, changed); err == nil {
				t.Fatal("an unverified room was reported as done")
			}
			if !slices.Equal(changes, []string{HostChangeDisk}) {
				t.Errorf("an unverified room reported %v, want one disk change", changes)
			}
			if _, err := os.Lstat(path + ".pending"); err != nil {
				t.Fatalf("the pending marker is gone: %v", err)
			}
			changes = nil
			if err := makeLinuxRoomWith(path, tc.rootBytes, func() (string, error) {
				t.Error("storage work ran again before the first attempt was inspected")
				return "", nil
			}, tc.handoff, changed); err == nil {
				t.Fatal("a second room was accepted")
			}
			if len(changes) != 0 {
				t.Errorf("the refused second room reported %v", changes)
			}
		})
	}
}
