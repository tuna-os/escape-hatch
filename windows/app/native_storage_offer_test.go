package main

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
)

func bitLockerC(status, protection string, percentage int) nativeStorageRow {
	return nativeStorageRow{DriveLetter: "C", DiskGUID: "11111111-1111-1111-1111-111111111111",
		PartitionGUID: "22222222-2222-2222-2222-222222222222", VolumeStatus: status,
		ProtectionStatus: protection, EncryptionPercentage: percentage}
}

func TestNewVolumeOfferOnlyFromFullyEncryptedC(t *testing.T) {
	free := uint64(120) << 30
	want := 120 - newVolumeKeepForWindowsGiB - minimumInstallReserveGiB - newVolumeHeadroomGiB
	for _, protection := range []string{"On", "Off"} {
		offer, ok := newVolumeOffer(bitLockerC("FullyEncrypted", protection, 100), "0123456789abcdef", free)
		if !ok || !offer.NewVolume || offer.DriveLetter != "C" || offer.MaximumRootDiskSizeGB != want || offer.FreeBytes != int64(free) || len(offer.ID) != 64 {
			t.Fatalf("protection %s: offer = %+v, %v", protection, offer, ok)
		}
	}
	refused := []struct {
		name   string
		row    nativeStorageRow
		serial string
		free   uint64
	}{
		{"encrypting", bitLockerC("EncryptionInProgress", "On", 60), "0123456789abcdef", free},
		{"decrypting", bitLockerC("DecryptionInProgress", "Off", 60), "0123456789abcdef", free},
		{"suspended", bitLockerC("EncryptionSuspended", "Off", 60), "0123456789abcdef", free},
		{"locked", bitLockerC("FullyEncrypted", "Unknown", 100), "0123456789abcdef", free},
		{"unencrypted", bitLockerC("FullyDecrypted", "Off", 0), "0123456789abcdef", free},
		{"not C", func() nativeStorageRow { r := bitLockerC("FullyEncrypted", "On", 100); r.DriveLetter = "D"; return r }(), "0123456789abcdef", free},
		{"no serial", bitLockerC("FullyEncrypted", "On", 100), "", free},
		{"too little room", bitLockerC("FullyEncrypted", "On", 100), "0123456789abcdef", uint64(65) << 30},
	}
	for _, c := range refused {
		if offer, ok := newVolumeOffer(c.row, c.serial, c.free); ok {
			t.Errorf("%s: unexpected offer %+v", c.name, offer)
		}
	}
	big, ok := newVolumeOffer(bitLockerC("FullyEncrypted", "On", 100), "0123456789abcdef", uint64(8192)<<30)
	if !ok || big.MaximumRootDiskSizeGB != newVolumeMaximumGiB {
		t.Fatalf("large C: offer = %+v", big)
	}
	other, _ := newVolumeOffer(bitLockerC("FullyEncrypted", "On", 100), "fedcba9876543210", free)
	if other.ID == big.ID {
		t.Fatal("the offer must bind to the NTFS identity of C:")
	}
}

func TestNewVolumeOfferOnlyWithoutAnotherVolume(t *testing.T) {
	if !offerNewVolume(nil) || offerNewVolume([]NativeConfigurationStorage{{DriveLetter: "F"}}) {
		t.Fatal("the offer exists only when no observed volume can hold Linux")
	}
}

func TestNewVolumeOfferFollowsPolicy(t *testing.T) {
	storage := []NativeConfigurationStorage{{DriveLetter: "C", NewVolume: true}, {DriveLetter: "F"}}
	cases := []struct {
		name string
		pol  SupportPolicy
		want int
	}{
		{"alpha", supportPolicyFor("alpha", Branding{}, false), 1},
		{"alpha in drive mode", supportPolicyFor("alpha", Branding{}, true), 1},
		{"beta", supportPolicyFor("beta", Branding{}, false), 2},
		{"beta in drive mode", supportPolicyFor("beta", Branding{}, true), 2},
		{"stable", supportPolicyFor("stable", Branding{}, false), 2},
	}
	for _, c := range cases {
		got := filterNewVolumeOffers(storage, c.pol)
		if len(got) != c.want || got[len(got)-1].DriveLetter != "F" {
			t.Errorf("%s: kept %+v", c.name, got)
		}
	}
}

func TestNewVolumeSizeAndRoom(t *testing.T) {
	if got := newVolumeSizeGiB(30, 25); got != 30+25+newVolumeHeadroomGiB {
		t.Fatalf("size = %d", got)
	}
	if got := newVolumeSizeGiB(30, 0); got != 30+minimumInstallReserveGiB+newVolumeHeadroomGiB {
		t.Fatalf("size with an unknown reserve = %d", got)
	}
	if err := newVolumeRoomRefusal(56, 0, false); err == nil {
		t.Fatal("unknown free space must refuse")
	}
	if err := newVolumeRoomRefusal(56, uint64(75)<<30, true); err == nil {
		t.Fatal("C: must keep room for Windows")
	}
	if err := newVolumeRoomRefusal(56, uint64(76)<<30, true); err != nil {
		t.Fatalf("room refused: %v", err)
	}
	if err := newVolumeRoomRefusal(0, uint64(500)<<30, true); err == nil {
		t.Fatal("an empty size must refuse")
	}
}

func TestNewVolumeBindingIsEngineOwned(t *testing.T) {
	offer, _ := newVolumeOffer(bitLockerC("FullyEncrypted", "On", 100), "0123456789abcdef", uint64(120)<<30)
	snapshot := NativeConfigurationSnapshot{StorageStatus: "observed", Storage: []NativeConfigurationStorage{offer},
		Images: []NativeConfigurationImage{{Image: Image{ImageRef: "ghcr.io/tuna-os/yellowfin:gnome"}, Admitted: true}}}
	plan := InstallConfig{ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", StorageDrive: "C", DiskSizeGB: 30}
	binding, err := bindNativeInstallPlan(snapshot, plan)
	if err != nil {
		t.Fatal(err)
	}
	if plan.newVolume {
		t.Fatal("the request cannot carry the new-volume choice")
	}
	if !binding.apply(plan).newVolume {
		t.Fatal("a plan bound to the offer must make the new volume")
	}
	// The same letter as an ordinary volume is another plan.
	plain := snapshot
	plain.Storage = []NativeConfigurationStorage{offer}
	plain.Storage[0].NewVolume = false
	if err := binding.unchangedIn(plain, plan); err == nil {
		t.Fatal("an offer that became an ordinary volume must refuse")
	}
	if err := binding.unchangedIn(snapshot, plan); err != nil {
		t.Fatalf("unchanged offer refused: %v", err)
	}
}

func TestNewVolumeRefusal(t *testing.T) {
	cfg := InstallConfig{newVolume: true}
	if err := newVolumeRefusal(cfg, supportPolicyFor("beta", Branding{}, false)); err != nil {
		t.Fatalf("beta offers the new volume since nightly 49452507059: %v", err)
	}
	if err := newVolumeRefusal(cfg, supportPolicyFor("alpha", Branding{}, false)); err == nil {
		t.Fatal("alpha supports no BitLocker PC")
	}
	if err := newVolumeRefusal(cfg, supportPolicyFor("alpha", Branding{}, true)); err == nil {
		t.Fatal("alpha supports no BitLocker PC")
	}
	if err := newVolumeRefusal(cfg, supportPolicyFor("beta", Branding{}, true)); err != nil {
		t.Fatalf("drive mode refused: %v", err)
	}
	// Replace Windows with a new volume (#232) follows the BitLocker case
	// of Replace Windows: E2E drive mode only, until a nightly passes it.
	cfg.ReplaceWindows = true
	if err := newVolumeRefusal(cfg, supportPolicyFor("beta", Branding{}, true)); err != nil {
		t.Fatalf("drive mode refused Replace Windows with a new volume: %v", err)
	}
	for _, channel := range []string{"alpha", "beta", "stable"} {
		pol := supportPolicyFor(channel, Branding{}, false)
		if err := newVolumeRefusal(cfg, pol); (err == nil) != pol.replaceWindowsBitLocker {
			t.Fatalf("%s: Replace Windows with a new volume: err=%v, allowed=%v", channel, err, pol.replaceWindowsBitLocker)
		}
	}
	if err := newVolumeRefusal(InstallConfig{}, SupportPolicy{}); err != nil {
		t.Fatalf("an ordinary plan refused: %v", err)
	}
}

func TestInstallEngineMakesNewVolumeBeforePrepare(t *testing.T) {
	platform := &recordingInstallPlatform{newVolume: "F", pipeline: []installPipelineStep{{name: "step"}}}
	engine := &installEngine{platform: platform}
	if err := engine.Run(context.Background(), InstallConfig{StorageDrive: "C", newVolume: true}, func(ProgressEvent) {}); err != nil {
		t.Fatal(err)
	}
	if platform.volumeCalls != 1 || platform.preparedOn != "F" || len(platform.run) != 1 {
		t.Fatalf("calls=%d prepared on %q run=%v", platform.volumeCalls, platform.preparedOn, platform.run)
	}

	ordinary := &recordingInstallPlatform{pipeline: []installPipelineStep{{name: "step"}}}
	if err := (&installEngine{platform: ordinary}).Run(context.Background(), InstallConfig{StorageDrive: "F"}, func(ProgressEvent) {}); err != nil {
		t.Fatal(err)
	}
	if ordinary.volumeCalls != 0 || ordinary.preparedOn != "F" {
		t.Fatalf("an ordinary plan made a volume: calls=%d prepared on %q", ordinary.volumeCalls, ordinary.preparedOn)
	}

	for _, c := range []struct {
		letter string
		err    error
	}{{"", errors.New("refused")}, {"C", nil}, {"", nil}, {"FF", nil}} {
		failed := &recordingInstallPlatform{newVolume: c.letter, newVolumeErr: c.err, pipeline: []installPipelineStep{{name: "step"}}}
		if err := (&installEngine{platform: failed}).Run(context.Background(), InstallConfig{StorageDrive: "C", newVolume: true}, func(ProgressEvent) {}); err == nil {
			t.Fatalf("letter %q, error %v: the install went on", c.letter, c.err)
		}
		if failed.prepared || len(failed.run) != 0 || len(failed.states) != 0 {
			t.Fatalf("letter %q: a failed new volume reached the install: %+v", c.letter, failed)
		}
	}
}

func TestInstallPolicyKeepsTheNewVolumeChoice(t *testing.T) {
	policy := installPolicy{
		policyCatalog: listedTestImages,
		systemInfo:    func() SystemInfo { return SystemInfo{BitLockerOn: true, BitLockerState: "on"} },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	cfg := InstallConfig{ImageRef: testImage, Username: "alice", StorageDrive: "C", newVolume: true}
	policy.support = supportPolicyFor("alpha", Branding{}, false)
	if _, err := policy.validate(context.Background(), cfg); err == nil {
		t.Fatal("alpha must refuse a plan with a new volume")
	}
	policy.support = supportPolicyFor("beta", Branding{}, true)
	validated, err := policy.validate(context.Background(), cfg)
	if err != nil {
		t.Fatal(err)
	}
	if !validated.newVolume {
		t.Fatal("validation dropped the new-volume choice")
	}
}

// The native plan check validates first, then binds the observed storage
// and validates again (#232). The new-volume choice, and the "Replace
// Windows" case of a C:-only BitLocker PC with it, comes only from the
// observation. Nightly 49492576042 refused that case when the check
// validated once before binding.
func TestValidateNativePlanTakesTheNewVolumeOnlyFromTheObservation(t *testing.T) {
	const image = "ghcr.io/tuna-os/yellowfin:gnome"
	offer, _ := newVolumeOffer(bitLockerC("FullyEncrypted", "On", 100), "0123456789abcdef", uint64(200)<<30)
	snapshot := NativeConfigurationSnapshot{StorageStatus: "observed", Storage: []NativeConfigurationStorage{offer},
		Images: []NativeConfigurationImage{{Image: Image{ImageRef: image}, Admitted: true}}}
	var rooms int
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       supportPolicyFor("beta", Branding{}, true),
		systemInfo:    func() SystemInfo { return SystemInfo{BitLockerOn: true, BitLockerState: "on"} },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		checkRoom: func(_ context.Context, cfg InstallConfig) error {
			rooms++
			if !cfg.newVolume || cfg.storageUnbound {
				return errors.New("room checked without the observed storage")
			}
			return nil
		},
		profiles: func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	var order []string
	validate := func(cfg InstallConfig) (InstallConfig, error) {
		order = append(order, fmt.Sprintf("validate unbound=%v new=%v", cfg.storageUnbound, cfg.newVolume))
		return policy.validate(context.Background(), cfg)
	}
	observe := func() (NativeConfigurationSnapshot, error) { order = append(order, "observe"); return snapshot, nil }
	forged := InstallConfig{Username: "alice", ImageRef: image, StorageDrive: "C", DiskSizeGB: 30, ReplaceWindows: true, newVolume: true}
	validated, binding, err := validateNativePlan(forged, validate, observe)
	if err != nil {
		t.Fatalf("Replace Windows through the observed new volume refused: %v", err)
	}
	want := []string{"validate unbound=true new=false", "observe", "validate unbound=false new=true"}
	if fmt.Sprint(order) != fmt.Sprint(want) {
		t.Fatalf("order %v, want %v", order, want)
	}
	if !validated.newVolume || validated.storageUnbound || !binding.volume.NewVolume || rooms != 1 {
		t.Fatalf("validated=%+v rooms=%d", validated, rooms)
	}

	// The same letter as an ordinary volume: the second validation refuses
	// Linux on the BitLocker C:, whatever the request said.
	plain := snapshot
	plain.Storage = []NativeConfigurationStorage{offer}
	plain.Storage[0].NewVolume = false
	if _, _, err := validateNativePlan(forged, validate, func() (NativeConfigurationSnapshot, error) { return plain, nil }); err == nil {
		t.Fatal("a request lifted the refusal without the observed offer")
	}

	// Outside drive mode the pair stays refused (until an E2E passes).
	policy.support = supportPolicyFor("stable", Branding{}, false)
	if _, _, err := validateNativePlan(forged, validate, observe); err == nil {
		t.Fatal("stable accepted Replace Windows through the new volume")
	}
	policy.support = supportPolicyFor("beta", Branding{}, true)

	// A plan the first validation refuses never reaches the observation.
	order = nil
	if _, _, err := validateNativePlan(InstallConfig{Username: "alice", ImageRef: image, StorageDrive: "C", DiskSizeGB: 30, Encryption: "tpm2-luks"}, validate, observe); err == nil || len(order) != 1 {
		t.Fatalf("refused plan: err=%v order=%v", err, order)
	}
}

// A failed storage read returns its own cause, not only "could not
// observe" (nightly 49514805141 recorded no reason).
func TestValidateNativePlanReturnsTheObservationError(t *testing.T) {
	cause := errors.New("native storage query: context deadline exceeded in phase read-protection")
	validate := func(cfg InstallConfig) (InstallConfig, error) { return cfg, nil }
	_, _, err := validateNativePlan(InstallConfig{StorageDrive: "C"}, validate,
		func() (NativeConfigurationSnapshot, error) { return NativeConfigurationSnapshot{}, cause })
	if !errors.Is(err, cause) || !strings.Contains(err.Error(), "read-protection") {
		t.Fatalf("the cause was lost: %v", err)
	}
}

// The shell gets the cause that stops the install at the drive choice: the
// filter that emptied the list, or the BitLocker gate that refuses each drive.
func TestStorageBlockNamesItsCause(t *testing.T) {
	alpha, beta := supportPolicyFor("alpha", Branding{}, false), supportPolicyFor("beta", Branding{}, false)
	offer := []NativeConfigurationStorage{{DriveLetter: "C", NewVolume: true}}
	other := []NativeConfigurationStorage{{DriveLetter: "D"}}
	on := func(row nativeStorageRow, lowSpace ...string) nativeStorageDrops {
		return nativeStorageDrops{encryptedC: &row, lowSpace: lowSpace}
	}
	encrypted, clearKey := bitLockerC("FullyEncrypted", "On", 100), bitLockerC("FullyEncrypted", "Off", 100)
	encrypting, encryptionPaused := bitLockerC("EncryptionInProgress", "Off", 40), bitLockerC("EncryptionPaused", "Off", 40)
	decrypting, decryptionPaused := bitLockerC("DecryptionInProgress", "Off", 40), bitLockerC("DecryptionPaused", "Off", 40)
	cases := []struct {
		name    string
		storage []NativeConfigurationStorage
		drops   nativeStorageDrops
		policy  SupportPolicy
		want    storageBlock
	}{
		{"alpha drops the offer on C:", offer, on(encrypted), alpha, storageBlockBitLocker},
		{"alpha, device encryption without a key backup", offer, on(clearKey), alpha, storageBlockBitLocker},
		{"alpha, and a small second drive", offer, on(encrypted, "D"), alpha, storageBlockBitLocker},
		{"alpha, and a second drive with space", other, on(encrypted), alpha, storageBlockBitLocker},
		{"alpha, C: too full for an offer", nil, on(encrypted), alpha, storageBlockBitLocker},
		{"alpha, encrypting", nil, on(encrypting), alpha, storageBlockBitLocker},
		{"alpha, encryption paused", nil, on(encryptionPaused), alpha, storageBlockBitLocker},
		{"alpha, decrypting", nil, on(decrypting), alpha, storageBlockBitLockerBusy},
		{"alpha, decryption paused", nil, on(decryptionPaused), alpha, storageBlockBitLockerPaused},
		{"alpha, decrypting, and a second drive with space", other, on(decrypting), alpha, storageBlockNone},
		{"beta shows the offer", offer, on(encrypted), beta, storageBlockNone},
		{"beta, and a second drive with space", other, on(encrypted), beta, storageBlockNone},
		{"beta, C: too full for an offer", nil, on(encrypted), beta, storageBlockBitLockerSpace},
		{"beta, encrypting", nil, on(encrypting), beta, storageBlockBitLockerBusy},
		{"beta, encryption paused", nil, on(encryptionPaused), beta, storageBlockBitLockerPaused},
		{"beta, decrypting", nil, on(decrypting), beta, storageBlockBitLockerBusy},
		{"beta, decryption paused", nil, on(decryptionPaused), beta, storageBlockBitLockerPaused},
		{"C: too full", nil, nativeStorageDrops{lowSpace: []string{"C"}}, alpha, storageBlockSpace},
		{"no usable drive", nil, nativeStorageDrops{}, alpha, storageBlockNoDrive},
		{"an unencrypted drive", other, nativeStorageDrops{}, alpha, storageBlockNone},
	}
	reasons := map[string]storageBlock{}
	for _, c := range cases {
		got := storageBlockFor(c.storage, c.drops, c.policy)
		if got != c.want {
			t.Errorf("%s: block = %q, want %q", c.name, got, c.want)
		}
		reason := got.reason(c.drops)
		if (reason == "") != (got == storageBlockNone) {
			t.Errorf("%s: reason = %q", c.name, reason)
		}
		if strings.Contains(string(got), "bitlocker") && !strings.Contains(reason, "BitLocker") {
			t.Errorf("%s: the reason does not name BitLocker: %q", c.name, reason)
		}
		if block, seen := reasons[reason]; seen && block != got {
			t.Errorf("%q and %q give the same reason: %q", block, got, reason)
		}
		reasons[reason] = got

		// The cause "bitlocker" is the one that no drive and no wait solves. It
		// must agree with the install gate, asked for an unencrypted D:.
		if c.drops.encryptedC == nil {
			continue
		}
		state := classifyBitLockerVolume(c.drops.encryptedC.VolumeStatus, c.drops.encryptedC.ProtectionStatus)
		gate := installPolicy{support: c.policy,
			images:     func() ([]Image, error) { return []Image{{ImageRef: "ghcr.io/example/linux:lts"}}, nil },
			systemInfo: func() SystemInfo { return SystemInfo{BitLockerOn: bitLockerStateOn(state), BitLockerState: state} }}
		refusal := gate.gateScenario(InstallConfig{ImageRef: "ghcr.io/example/linux:lts", StorageDrive: "D"})
		if (refusal != nil) != (got == storageBlockBitLocker) {
			t.Errorf("%s: block = %q, but the install gate says %v for drive D:", c.name, got, refusal)
		}
	}
	if reason := storageBlockSpace.reason(nativeStorageDrops{lowSpace: []string{"C", "D"}}); !strings.Contains(reason, "C:") || !strings.Contains(reason, "D:") {
		t.Errorf("the reason does not name the full drives: %q", reason)
	}
}
