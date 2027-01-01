package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// #286: a missed MokManager countdown deletes the key request, and GRUB then
// refuses a kernel signed with the missing key. Continue asks for the key
// again with the deployer's copy of the request, byte for byte.

// mokutilESL builds MokNew the way `mokutil --import <cert>` does: one
// EFI_SIGNATURE_LIST of type X.509 with no header, one entry, owned by the
// shim GUID.
func mokutilESL(cert []byte) []byte {
	var b bytes.Buffer
	b.Write(efiCertX509GUID[:])
	_ = binary.Write(&b, binary.LittleEndian, uint32(28+16+len(cert)))
	_ = binary.Write(&b, binary.LittleEndian, uint32(0))
	_ = binary.Write(&b, binary.LittleEndian, uint32(16+len(cert)))
	owner := efiGUIDBytes(0x605dab50, 0xe046, 0x4300, [8]byte{0xab, 0xb6, 0x3d, 0xd8, 0x10, 0xdd, 0x8b, 0x23})
	b.Write(owner[:])
	b.Write(cert)
	return b.Bytes()
}

func efivarFile(attrs uint32, data []byte) []byte {
	out := make([]byte, 4, 4+len(data))
	binary.LittleEndian.PutUint32(out, attrs)
	return append(out, data...)
}

var (
	testCert    = bytes.Repeat([]byte{0x30, 0x82, 0x03, 0x11}, 200) // stands in for DER
	testOther   = bytes.Repeat([]byte{0x30, 0x82, 0x02, 0x22}, 150)
	testMokNew  = mokutilESL(testCert)
	testMokAuth = func() []byte { // a pw_crypt_t: SHA-512 crypt, 16-byte salt
		b := make([]byte, mokAuthCryptSize)
		binary.LittleEndian.PutUint16(b[0:], 1)
		binary.LittleEndian.PutUint64(b[2:], 5000)
		binary.LittleEndian.PutUint16(b[10:], 16)
		for i := 12; i < len(b); i++ {
			b[i] = byte(i * 7)
		}
		return b
	}()
)

// saveTestRequest writes the deployer's copy as deploy.sh does: the raw
// efivarfs files.
func saveTestRequest(t *testing.T, root string, newAttrs, authAttrs uint32) {
	t.Helper()
	dir := mokRequestDirIn(root)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, mokNewFileName), efivarFile(newAttrs, testMokNew), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, mokAuthFileName), efivarFile(authAttrs, testMokAuth), 0o644); err != nil {
		t.Fatal(err)
	}
}

type fakeVar struct {
	data  []byte
	attrs uint32
}

type fakeMokStore struct {
	vars     map[string]fakeVar
	writes   []string
	failSet  string
	corrupt  string
	failRead bool
}

func newFakeMokStore() *fakeMokStore { return &fakeMokStore{vars: map[string]fakeVar{}} }

func (f *fakeMokStore) Get(name string) ([]byte, uint32, bool, error) {
	if f.failRead {
		return nil, 0, false, errors.New("ERROR_PRIVILEGE_NOT_HELD")
	}
	v, ok := f.vars[name]
	if !ok {
		return nil, 0, false, nil
	}
	return append([]byte(nil), v.data...), v.attrs, true, nil
}

func (f *fakeMokStore) Set(name string, data []byte, attrs uint32) error {
	if len(data) == 0 {
		f.writes = append(f.writes, "delete "+name)
		delete(f.vars, name)
		return nil
	}
	f.writes = append(f.writes, "set "+name)
	if name == f.failSet {
		return errors.New("ERROR_INVALID_PARAMETER")
	}
	d := append([]byte(nil), data...)
	if name == f.corrupt {
		d[len(d)-1] ^= 0xff
	}
	f.vars[name] = fakeVar{d, attrs}
	return nil
}

func refusedGrubEnv(t *testing.T) []byte {
	t.Helper()
	b, err := grubEnvBlock([][2]string{{"wootc_graduate", ""}, {grubKernelRefusedVar, "1"}})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestEfiGUIDBytesMatchesTheX509ListType(t *testing.T) {
	got := efiGUIDBytes(0xa5c059a1, 0x94e4, 0x4aa7, [8]byte{0x87, 0xb5, 0xab, 0x15, 0x5c, 0x2b, 0xf0, 0x72})
	if got != efiCertX509GUID {
		t.Fatalf("efiGUIDBytes = %x, want %x", got, efiCertX509GUID)
	}
}

func TestSavedMokRequestIsReadExactly(t *testing.T) {
	root := t.TempDir()
	saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
	r, err := loadSavedMokRequestIn(root)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(r.New, testMokNew) || !bytes.Equal(r.Auth, testMokAuth) {
		t.Fatal("the saved request is not the bytes mokutil wrote")
	}
	certs, err := validateMokNew(r.New)
	if err != nil || len(certs) != 1 || !bytes.Equal(certs[0], testCert) {
		t.Fatalf("certificates = %d, err %v", len(certs), err)
	}
}

func TestSavedMokRequestRefusesWhatShimWouldNotAccept(t *testing.T) {
	cases := map[string]func(root string){
		"missing": func(root string) {},
		"authenticated attributes": func(root string) {
			saveTestRequest(t, root, mokRequestAttributes|0x20, mokRequestAttributes)
		},
		"no runtime access": func(root string) {
			saveTestRequest(t, root, mokRequestAttributes, efiVariableNonVolatile|efiVariableBootServiceAccess)
		},
		"truncated list": func(root string) {
			saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
			p := filepath.Join(mokRequestDirIn(root), mokNewFileName)
			b, _ := os.ReadFile(p)
			_ = os.WriteFile(p, b[:len(b)-1], 0o644)
		},
		"password hash of the wrong size": func(root string) {
			saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
			_ = os.WriteFile(filepath.Join(mokRequestDirIn(root), mokAuthFileName), efivarFile(mokRequestAttributes, []byte("universalblue")), 0o644)
		},
	}
	for name, setup := range cases {
		t.Run(name, func(t *testing.T) {
			root := t.TempDir()
			setup(root)
			if _, err := loadSavedMokRequestIn(root); err == nil {
				t.Fatal("accepted")
			}
		})
	}
}

func TestMokAuthAcceptsBothMokManagerHashes(t *testing.T) {
	if validateMokAuth(make([]byte, mokAuthSHA256Size)) != nil || validateMokAuth(make([]byte, mokAuthCryptSize)) != nil {
		t.Fatal("a MokManager password hash was refused")
	}
	if mokAuthCryptSize != 172 {
		t.Fatalf("pw_crypt_t is 172 bytes packed, not %d", mokAuthCryptSize)
	}
}

func TestMokListRTDetection(t *testing.T) {
	both := append(mokutilESL(testOther), mokutilESL(testCert)...)
	if !signatureListsContain(both, [][]byte{testCert}) {
		t.Fatal("an enrolled key was not found")
	}
	if signatureListsContain(mokutilESL(testOther), [][]byte{testCert}) {
		t.Fatal("another key was taken for this one")
	}
	if signatureListsContain(both, nil) {
		t.Fatal("no certificate counts as enrolled")
	}
}

func TestDecideMokAction(t *testing.T) {
	refused := MokObservation{KernelRefused: true, FirmwareRead: true, SavedRequest: true, MokListRT: mokListAbsent}
	cases := []struct {
		name     string
		needsMok bool
		mutate   func(*MokObservation)
		want     string
	}{
		{"missed countdown", true, func(o *MokObservation) {}, mokActionRecreate},
		{"image needs no key", false, func(o *MokObservation) {}, mokActionNone},
		{"request still pending", true, func(o *MokObservation) { o.RequestPending = true }, mokActionNone},
		{"key enrolled", true, func(o *MokObservation) { o.MokListRT = mokListEnrolled }, mokActionNone},
		{"MokListRT unreadable", true, func(o *MokObservation) { o.MokListRT = mokListUnreadable }, mokActionRecreate},
		// The usual return after MokManager enrolled the key and reset.
		{"no refused start", true, func(o *MokObservation) { o.KernelRefused = false }, mokActionNone},
		{"no saved copy", true, func(o *MokObservation) { o.SavedRequest = false }, mokActionCannot},
		// Unreadable firmware is never taken as "no request pending".
		{"firmware unreadable", true, func(o *MokObservation) { o.FirmwareRead = false }, mokActionCannot},
		{"firmware unreadable, nothing refused", true, func(o *MokObservation) { o.FirmwareRead = false; o.KernelRefused = false }, mokActionNone},
		{"retries used", true, func(o *MokObservation) { o.Retries = maxMokRetries }, mokActionLimit},
		{"last retry", true, func(o *MokObservation) { o.Retries = maxMokRetries - 1 }, mokActionRecreate},
	}
	for _, c := range cases {
		o := refused
		c.mutate(&o)
		if got, _ := decideMokAction(c.needsMok, o); got != c.want {
			t.Errorf("%s: %s, want %s", c.name, got, c.want)
		}
	}
}

func TestObserveMokReadsGrubFirmwareAndCopy(t *testing.T) {
	root := t.TempDir()
	saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
	store := newFakeMokStore()

	o, _ := observeMokWith(store, root, refusedGrubEnv(t), true)
	if !o.KernelRefused || o.RequestPending || o.MokListRT != mokListAbsent || !o.SavedRequest || o.Action != mokActionRecreate {
		t.Fatalf("missed countdown: %+v", o)
	}
	store.vars["MokNew"] = fakeVar{testMokNew, mokRequestAttributes}
	if o, _ := observeMokWith(store, root, refusedGrubEnv(t), true); !o.RequestPending || o.Action != mokActionNone {
		t.Fatalf("pending request: %+v", o)
	}
	delete(store.vars, "MokNew")
	store.vars["MokListRT"] = fakeVar{mokutilESL(testCert), efiVariableBootServiceAccess | efiVariableRuntimeAccess}
	if o, _ := observeMokWith(store, root, refusedGrubEnv(t), true); o.MokListRT != mokListEnrolled || o.Action != mokActionNone {
		t.Fatalf("enrolled key: %+v", o)
	}
	empty, _ := grubEnvBlock(nil)
	if o, _ := observeMokWith(newFakeMokStore(), root, empty, true); o.KernelRefused || o.Action != mokActionNone {
		t.Fatalf("no refusal recorded: %+v", o)
	}
	// No firmware access and no grubenv: nothing is decided on a guess.
	if o, _ := observeMokWith(nil, root, nil, true); o.Action != mokActionNone || o.MokListRT != mokListUnreadable {
		t.Fatalf("nothing readable: %+v", o)
	}
	// A refused start with unreadable firmware: the request is not rewritten
	// blind over one that might still be waiting.
	failing := newFakeMokStore()
	failing.failRead = true
	if o, _ := observeMokWith(failing, root, refusedGrubEnv(t), true); o.FirmwareRead || o.Action != mokActionCannot {
		t.Fatalf("unreadable firmware: %+v", o)
	}
}

func TestRecreateWritesTheSameBytesPasswordFirst(t *testing.T) {
	root := t.TempDir()
	saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
	saved, err := loadSavedMokRequestIn(root)
	if err != nil {
		t.Fatal(err)
	}
	store := newFakeMokStore()
	if err := recreateMokRequest(store, saved); err != nil {
		t.Fatal(err)
	}
	if len(store.writes) != 2 || store.writes[0] != "set MokAuth" || store.writes[1] != "set MokNew" {
		t.Fatalf("writes %v: MokAuth must exist before MokNew", store.writes)
	}
	for name, want := range map[string][]byte{"MokNew": testMokNew, "MokAuth": testMokAuth} {
		v := store.vars[name]
		if !bytes.Equal(v.data, want) {
			t.Errorf("%s is not the bytes mokutil wrote", name)
		}
		if v.attrs != efiVariableNonVolatile|efiVariableBootServiceAccess|efiVariableRuntimeAccess {
			t.Errorf("%s attributes %#x", name, v.attrs)
		}
	}
}

func TestRecreateLeavesNoHalfRequest(t *testing.T) {
	root := t.TempDir()
	saveTestRequest(t, root, mokRequestAttributes, mokRequestAttributes)
	saved, _ := loadSavedMokRequestIn(root)
	for _, f := range []func(*fakeMokStore){
		func(s *fakeMokStore) { s.failSet = "MokNew" },
		func(s *fakeMokStore) { s.corrupt = "MokNew" },
		func(s *fakeMokStore) { s.corrupt = "MokAuth" },
	} {
		store := newFakeMokStore()
		f(store)
		if err := recreateMokRequest(store, saved); err == nil {
			t.Fatal("a failed write was reported as written")
		}
		if len(store.vars) != 0 {
			t.Fatalf("left behind %v after %v", store.vars, store.writes)
		}
	}
}

func TestGrubEnvWithoutKeepsTheOtherVariables(t *testing.T) {
	block, _ := grubEnvBlock([][2]string{{"wootc_graduate", "a,b"}, {grubKernelRefusedVar, "1"}})
	if grubEnvValue(block, grubKernelRefusedVar) != "1" {
		t.Fatal("the record was not read")
	}
	out, err := grubEnvWithout(block, grubKernelRefusedVar)
	if err != nil {
		t.Fatal(err)
	}
	if len(out) != grubEnvSize || grubEnvValue(out, grubKernelRefusedVar) != "" || grubEnvValue(out, "wootc_graduate") != "a,b" {
		t.Fatalf("cleared block %q", out)
	}
	if _, err := grubEnvWithout([]byte("not a block"), grubKernelRefusedVar); err == nil {
		t.Fatal("a non-block was rewritten")
	}
}

// The block GRUB's save_env needs must already exist: deploy.sh writes this
// exact empty block (a header, then '#' to 1024 bytes).
func TestEmptyGrubEnvMatchesTheDeployerBlock(t *testing.T) {
	b, _ := grubEnvBlock(nil)
	want := append([]byte("# GRUB Environment Block\n"), bytes.Repeat([]byte("#"), grubEnvSize-25)...)
	if !bytes.Equal(b, want) {
		t.Fatal("the empty block differs from the deployer's")
	}
}

func TestMokRetriesCountSeparatelyAndStopAtTheLimit(t *testing.T) {
	root := t.TempDir()
	for i := 1; i <= maxMokRetries; i++ {
		if err := writeMokRetryIn(root, readMokRetriesIn(root)+1, testMokNew, true); err != nil {
			t.Fatal(err)
		}
	}
	if got := readMokRetriesIn(root); got != maxMokRetries {
		t.Fatalf("count %d", got)
	}
	if readFirstBootResumesIn(root) != 0 {
		t.Fatal("a key request counted as a first-boot restart")
	}
	_ = os.WriteFile(mokRetriesPathIn(root), []byte("{"), 0o644)
	if readMokRetriesIn(root) != maxMokRetries {
		t.Fatal("an unreadable count allowed another request")
	}
}

func TestTimedOutVerdictOffersContinueThenStops(t *testing.T) {
	base := firstBootPendingVerdict(true, 0, "", "")
	retry := mokTimedOutVerdict(base, MokObservation{Action: mokActionRecreate})
	if !retry.CanContinue || retry.Message == base.Message || retry.Message == "" {
		t.Fatalf("missed countdown: %+v", retry)
	}
	for _, action := range []string{mokActionLimit, mokActionCannot} {
		if v := mokTimedOutVerdict(base, MokObservation{Action: action, Retries: maxMokRetries}); v.CanContinue || v.Message == retry.Message {
			t.Errorf("%s still offers Continue: %+v", action, v)
		}
	}
	if v := mokTimedOutVerdict(base, MokObservation{Action: mokActionNone}); v.Message != base.Message || v.Title != base.Title || v.CanContinue != base.CanContinue {
		t.Error("no missed countdown changed the verdict")
	}
	stopped := firstBootPendingVerdict(true, maxFirstBootResumes, "", "")
	if v := mokTimedOutVerdict(stopped, MokObservation{Action: mokActionRecreate}); v.CanContinue {
		t.Error("a missed countdown reopened Continue past the first-boot limit")
	}
}

func TestEvaluateRecoveryReadsTheStartupObservation(t *testing.T) {
	root := t.TempDir()
	ref := "ghcr.io/ublue-os/bazzite:stable"
	if !imageNeedsMok(ref) {
		t.Skip("this brand's catalog has no image that needs the key")
	}
	plain := EvaluateRecovery(ArmedState{ImageRef: ref}, true, LifecycleState{State: StateDeployed}, root)
	if err := os.MkdirAll(filepath.Join(root, "install"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := marshalJSONToFile(mokObservationPathIn(root), MokObservation{SchemaVersion: 1, Action: mokActionRecreate}); err != nil {
		t.Fatal(err)
	}
	v := EvaluateRecovery(ArmedState{ImageRef: ref}, true, LifecycleState{State: StateDeployed}, root)
	if !v.CanContinue || v.Message == plain.Message {
		t.Fatalf("the verdict ignored the missed countdown: %+v", v)
	}
	clearMokRetriesIn(root)
	if _, ok := readMokObservationIn(root); ok {
		t.Fatal("a fresh start kept the old observation")
	}
}

// On a real PC the first Windows start comes before the blue screen
// (rearm_bootnext arms nothing), so the Continue screen has to warn about it.
func TestContinueWarnsWhileTheKeyRequestIsStillPending(t *testing.T) {
	root := t.TempDir()
	ref := "ghcr.io/ublue-os/bazzite:stable"
	if !imageNeedsMok(ref) {
		t.Skip("this brand's catalog has no image that needs the key")
	}
	if err := os.MkdirAll(filepath.Join(root, "install"), 0o755); err != nil {
		t.Fatal(err)
	}
	evaluate := func(pending bool) RecoveryVerdict {
		o := MokObservation{SchemaVersion: 1, FirmwareRead: true, RequestPending: pending, Action: mokActionNone}
		if err := marshalJSONToFile(mokObservationPathIn(root), o); err != nil {
			t.Fatal(err)
		}
		return EvaluateRecovery(ArmedState{ImageRef: ref}, true, LifecycleState{State: StateDeployed}, root)
	}
	enrolled, pending := evaluate(false), evaluate(true)
	if !pending.CanContinue || !pending.CanTryAgain || pending.Message == enrolled.Message {
		t.Fatalf("a pending key request: %+v", pending)
	}
	if !strings.Contains(pending.Message, mokGuideShortURL) {
		t.Fatalf("the warning does not say where the steps are: %q", pending.Message)
	}
	// This Continue leads to the blue screen, not to the system.
	if pending.Details == enrolled.Details {
		t.Fatalf("the details still promise a start: %q", pending.Details)
	}
	// A standard account reads only the status file before its Continue.
	for verdict, want := range map[*RecoveryVerdict]bool{&pending: true, &enrolled: false} {
		status, ok := logonStatusFor(ArmedState{PersonSID: testPersonSID}, *verdict, time.Now())
		if !ok {
			t.Fatal("no logon status")
		}
		data, err := marshalJSON(status)
		if err != nil {
			t.Fatal(err)
		}
		var file map[string]any
		if err := unmarshalJSON(data, &file); err != nil {
			t.Fatal(err)
		}
		if got := file["keyRequestPending"] == true; got != want {
			t.Fatalf("keyRequestPending = %v, want %v: %s", got, want, data)
		}
	}
	// Past the resume limit there is no Continue and no blue screen to warn about.
	stopped := firstBootPendingVerdict(true, maxFirstBootResumes, "", "")
	if v := mokTimedOutVerdict(stopped, MokObservation{RequestPending: true, Action: mokActionNone}); v.CanContinue || v.Message != stopped.Message {
		t.Fatalf("past the limit: %+v", v)
	}
}
