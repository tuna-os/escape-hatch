package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// ── A missed MokManager countdown (#286) ────────────────────────────────────
// Images with a catalog mokEnroll key need the distribution's key in shim's
// MokList. The deployer queues that request with `mokutil --import`
// (payload/deployer/deploy.sh, queue_mok_enrollment): the EFI variables
// MokNew (the key, as EFI_SIGNATURE_LISTs) and MokAuth (the password hash)
// under the shim GUID. On the next boot shim starts MokManager, which shows
// a blue screen with a 10-second countdown. MokManager deletes MokNew and
// MokAuth when it starts, so when the countdown runs out the request is gone:
// run 38776066218 armed the boot again and shim went straight to GRUB, and
// GRUB refused a kernel signed with the missing key ("bad shim signature").
//
// Recovery, all from Windows and without a technical step:
//   - the deployer keeps a copy of the two variables exactly as mokutil
//     wrote them, in <storage>\wootc\install\mok-request\ (efivarfs format:
//     4 bytes of attributes, then the data);
//   - GRUB records a refused kernel in EFI\wootc\grubenv
//     (wootc_kernel_refused=1) and starts Windows instead of stopping at
//     its menu;
//   - Continue sees that record, writes the same MokAuth and MokNew bytes
//     again, reads them back, clears the record and arms the one-shot. The
//     blue screen appears again.
//
// Windows cannot see whether the key is enrolled: MokList has no runtime
// access, and MokListRT is a volatile copy that shim makes only in a boot
// that it starts. A Windows boot never goes through shim. The engine still
// reads MokListRT and believes it when it is present, but the decision rests
// on GRUB's record, which is positive evidence that the kernel was refused.

const (
	// shimLockGUID is the vendor GUID of every MOK variable.
	shimLockGUID = "{605DAB50-E046-4300-ABB6-3DD810DD8B23}"

	efiVariableNonVolatile       = 0x1
	efiVariableBootServiceAccess = 0x2
	efiVariableRuntimeAccess     = 0x4
	// mokRequestAttributes is what mokutil writes, and the only set the
	// engine writes back. Runtime access is needed to write it from an OS.
	mokRequestAttributes = efiVariableNonVolatile | efiVariableBootServiceAccess | efiVariableRuntimeAccess

	// mokAuthSHA256Size is MokManager's simple hash: SHA-256 over MokNew and
	// the UCS-2 password. mokAuthCryptSize is mokutil's default, its packed
	// pw_crypt_t: method(2) iter_count(8) salt_size(2) salt[32] hash[128].
	mokAuthSHA256Size = 32
	mokAuthCryptSize  = 2 + 8 + 2 + 32 + 128

	mokRequestDirName  = "mok-request"
	mokNewFileName     = "MokNew.efivar"
	mokAuthFileName    = "MokAuth.efivar"
	mokObservationName = "mok-observation.json"
	mokRetriesName     = "mok-retries.json"

	// grubKernelRefusedVar is set by the Phase-2 grub.cfg when `linux`
	// fails, just before it starts Windows (payload/deployer/deploy.sh).
	grubKernelRefusedVar = "wootc_kernel_refused"

	// maxMokRetries bounds how often Continue asks for the key again after a
	// missed countdown. It is a separate count from maxFirstBootResumes: the
	// person who misses the 10-second countdown once is the one most likely
	// to miss it again, and with one shared count two misses would use up
	// the restart that is still needed after the key is enrolled.
	maxMokRetries = 3

	// maxMokVariableSize bounds a saved variable. One certificate is a few
	// kilobytes; firmware variable stores are rarely larger than 64 KiB.
	maxMokVariableSize = 64 * 1024
)

// efiCertSHA256GUID is the other EFI_SIGNATURE_LIST type mokutil writes into
// MokNew, beside efiCertX509GUID (secureboot.go), in on-disk byte order.
var efiCertSHA256GUID = efiGUIDBytes(0xc1c41626, 0x504c, 0x4092, [8]byte{0xac, 0xa9, 0x41, 0xf9, 0x36, 0x93, 0x43, 0x28})

func efiGUIDBytes(a uint32, b, c uint16, d [8]byte) [16]byte {
	var g [16]byte
	binary.LittleEndian.PutUint32(g[0:4], a)
	binary.LittleEndian.PutUint16(g[4:6], b)
	binary.LittleEndian.PutUint16(g[6:8], c)
	copy(g[8:], d[:])
	return g
}

// mokVarStore is the firmware variable store under the shim GUID. Get
// reports found=false for a variable that does not exist. Set with empty
// data deletes the variable.
type mokVarStore interface {
	Get(name string) (data []byte, attrs uint32, found bool, err error)
	Set(name string, data []byte, attrs uint32) error
}

// savedMokRequest is the deployer's copy of the request mokutil queued.
type savedMokRequest struct {
	New       []byte
	NewAttrs  uint32
	Auth      []byte
	AuthAttrs uint32
}

func mokRequestDirIn(root string) string {
	return filepath.Join(root, "install", mokRequestDirName)
}

// parseEfivarFile splits an efivarfs file into its attributes and data.
func parseEfivarFile(b []byte) (uint32, []byte, error) {
	if len(b) < 5 {
		return 0, nil, fmt.Errorf("the saved variable is empty")
	}
	if len(b)-4 > maxMokVariableSize {
		return 0, nil, fmt.Errorf("the saved variable is too large")
	}
	return binary.LittleEndian.Uint32(b[:4]), b[4:], nil
}

// validateMokNew checks that data is a whole chain of EFI_SIGNATURE_LISTs of
// the types mokutil writes, and returns the X.509 certificates in it.
func validateMokNew(data []byte) ([][]byte, error) {
	var certs [][]byte
	if len(data) == 0 {
		return nil, fmt.Errorf("MokNew is empty")
	}
	for off := 0; off < len(data); {
		if len(data)-off < 28 {
			return nil, fmt.Errorf("MokNew ends inside a signature list header")
		}
		var typ [16]byte
		copy(typ[:], data[off:off+16])
		listSize := int(binary.LittleEndian.Uint32(data[off+16:]))
		headerSize := int(binary.LittleEndian.Uint32(data[off+20:]))
		sigSize := int(binary.LittleEndian.Uint32(data[off+24:]))
		if listSize < 28 || listSize > len(data)-off || headerSize < 0 || headerSize > listSize-28 || sigSize <= 16 {
			return nil, fmt.Errorf("MokNew has a signature list with invalid sizes")
		}
		body := listSize - 28 - headerSize
		if body == 0 || body%sigSize != 0 {
			return nil, fmt.Errorf("MokNew has a signature list with invalid sizes")
		}
		switch typ {
		case efiCertX509GUID:
			for s := off + 28 + headerSize; s < off+listSize; s += sigSize {
				certs = append(certs, data[s+16:s+sigSize])
			}
		case efiCertSHA256GUID:
			if sigSize != 16+32 {
				return nil, fmt.Errorf("MokNew has a SHA-256 list with invalid sizes")
			}
		default:
			return nil, fmt.Errorf("MokNew has a signature list of an unknown type")
		}
		off += listSize
	}
	return certs, nil
}

func validateMokAuth(data []byte) error {
	if len(data) != mokAuthSHA256Size && len(data) != mokAuthCryptSize {
		return fmt.Errorf("MokAuth has %d bytes, not a MokManager password hash", len(data))
	}
	return nil
}

// loadSavedMokRequestIn reads and checks the deployer's copy under root.
func loadSavedMokRequestIn(root string) (savedMokRequest, error) {
	var r savedMokRequest
	dir := mokRequestDirIn(root)
	newRaw, err := readBoundedFile(filepath.Join(dir, mokNewFileName), maxMokVariableSize+4)
	if err != nil || newRaw == nil {
		return r, fmt.Errorf("the copy of the key request is missing: %v", err)
	}
	authRaw, err := readBoundedFile(filepath.Join(dir, mokAuthFileName), maxMokVariableSize+4)
	if err != nil || authRaw == nil {
		return r, fmt.Errorf("the copy of the key password is missing: %v", err)
	}
	if r.NewAttrs, r.New, err = parseEfivarFile(newRaw); err != nil {
		return r, err
	}
	if r.AuthAttrs, r.Auth, err = parseEfivarFile(authRaw); err != nil {
		return r, err
	}
	if r.NewAttrs != mokRequestAttributes || r.AuthAttrs != mokRequestAttributes {
		return r, fmt.Errorf("the copy of the key request has attributes %#x/%#x, not %#x", r.NewAttrs, r.AuthAttrs, mokRequestAttributes)
	}
	certs, err := validateMokNew(r.New)
	if err != nil {
		return r, err
	}
	if len(certs) == 0 {
		return r, fmt.Errorf("the copy of the key request holds no certificate")
	}
	if err := validateMokAuth(r.Auth); err != nil {
		return r, err
	}
	return r, nil
}

// signatureListsContain reports whether every certificate is in the
// EFI_SIGNATURE_LIST chain list (MokListRT).
func signatureListsContain(list []byte, certs [][]byte) bool {
	have, err := validateMokNew(list)
	if err != nil {
		return false
	}
	for _, c := range certs {
		found := false
		for _, h := range have {
			if bytes.Equal(c, h) {
				found = true
				break
			}
		}
		if !found {
			return false
		}
	}
	return len(certs) > 0
}

// MokListRT states in MokObservation.
const (
	mokListAbsent      = "absent"
	mokListEnrolled    = "enrolled"
	mokListNotEnrolled = "not-enrolled"
	mokListUnreadable  = "unreadable"
)

// Actions in MokObservation.
const (
	mokActionNone     = "none"
	mokActionRecreate = "recreate"
	mokActionCannot   = "cannot"
	mokActionLimit    = "limit"
)

// MokObservation is what Windows saw of the key request, written by the
// startup task to <storage>\wootc\install\mok-observation.json so the verdict
// and the E2E harness read the same facts.
type MokObservation struct {
	SchemaVersion int    `json:"schemaVersion"`
	Observed      string `json:"observed"`
	KernelRefused bool   `json:"kernelRefused"`
	// FirmwareRead is true when MokNew could be read (found or not found).
	FirmwareRead   bool   `json:"firmwareRead"`
	RequestPending bool   `json:"requestPending"`
	MokListRT      string `json:"mokListRT"`
	SavedRequest   bool   `json:"savedRequest"`
	Retries        int    `json:"retries"`
	Action         string `json:"action"`
	Reason         string `json:"reason,omitempty"`
}

// decideMokAction is the one rule for a missed countdown. It asks for the
// key again only on positive evidence that the kernel was refused, and
// never while a request is still waiting or the key is known to be in.
func decideMokAction(needsMok bool, o MokObservation) (string, string) {
	switch {
	case !needsMok:
		return mokActionNone, "this image needs no key"
	case o.RequestPending:
		return mokActionNone, "the key request is still waiting for the blue screen"
	case o.MokListRT == mokListEnrolled:
		return mokActionNone, "the key is enrolled"
	case !o.KernelRefused:
		return mokActionNone, "no refused start was recorded"
	case !o.FirmwareRead:
		return mokActionCannot, "the firmware's key variables cannot be read from Windows"
	case !o.SavedRequest:
		return mokActionCannot, "the copy of the key request is missing"
	case o.Retries >= maxMokRetries:
		return mokActionLimit, fmt.Sprintf("the key was asked for again %d times", o.Retries)
	}
	return mokActionRecreate, "the countdown ran out and the kernel was refused"
}

// observeMokWith gathers the facts. grubenv is the content of
// EFI\wootc\grubenv (nil when it cannot be read).
func observeMokWith(store mokVarStore, root string, grubenv []byte, needsMok bool) (MokObservation, savedMokRequest) {
	o := MokObservation{SchemaVersion: 1, Observed: time.Now().UTC().Format(time.RFC3339), MokListRT: mokListUnreadable}
	o.KernelRefused = grubEnvValue(grubenv, grubKernelRefusedVar) == "1"
	o.Retries = readMokRetriesIn(root)
	saved, savedErr := loadSavedMokRequestIn(root)
	o.SavedRequest = savedErr == nil
	if store != nil {
		if _, _, found, err := store.Get("MokNew"); err == nil {
			o.FirmwareRead = true
			o.RequestPending = found
		}
		switch list, _, found, err := store.Get("MokListRT"); {
		case err != nil:
		case !found:
			o.MokListRT = mokListAbsent
		case savedErr == nil:
			certs, _ := validateMokNew(saved.New)
			if signatureListsContain(list, certs) {
				o.MokListRT = mokListEnrolled
			} else {
				o.MokListRT = mokListNotEnrolled
			}
		}
	}
	o.Action, o.Reason = decideMokAction(needsMok, o)
	if o.Action == mokActionCannot && o.FirmwareRead && savedErr != nil {
		o.Reason += ": " + savedErr.Error()
	}
	return o, saved
}

// recreateMokRequest writes MokAuth, then MokNew: shim starts MokManager as
// soon as MokNew exists, and MokManager needs the password hash. Both are
// read back. On any failure both are deleted again, so a half request never
// reaches the blue screen.
func recreateMokRequest(store mokVarStore, saved savedMokRequest) error {
	undo := func() {
		_ = store.Set("MokNew", nil, mokRequestAttributes)
		_ = store.Set("MokAuth", nil, mokRequestAttributes)
	}
	for _, v := range []struct {
		name string
		data []byte
	}{{"MokAuth", saved.Auth}, {"MokNew", saved.New}} {
		if err := store.Set(v.name, v.data, mokRequestAttributes); err != nil {
			undo()
			return fmt.Errorf("writing %s: %w", v.name, err)
		}
	}
	for _, v := range []struct {
		name string
		data []byte
	}{{"MokAuth", saved.Auth}, {"MokNew", saved.New}} {
		got, attrs, found, err := store.Get(v.name)
		if err != nil || !found || !bytes.Equal(got, v.data) || attrs&mokRequestAttributes != mokRequestAttributes {
			undo()
			return fmt.Errorf("%s does not hold what was written (found=%t, attributes %#x, err %v)", v.name, found, attrs, err)
		}
	}
	return nil
}

// ── grubenv ────────────────────────────────────────────────────────────────

// grubEnvValue returns the value of key in a GRUB environment block.
func grubEnvValue(block []byte, key string) string {
	for _, line := range strings.Split(string(block), "\n") {
		if k, v, ok := strings.Cut(line, "="); ok && !strings.HasPrefix(line, "#") && k == key {
			return v
		}
	}
	return ""
}

// grubEnvWithout returns block with key removed and every other variable kept.
func grubEnvWithout(block []byte, key string) ([]byte, error) {
	if len(block) != grubEnvSize || !bytes.HasPrefix(block, []byte("# GRUB Environment Block\n")) {
		return nil, fmt.Errorf("not a GRUB environment block")
	}
	var vars [][2]string
	for _, line := range strings.Split(string(block), "\n") {
		if k, v, ok := strings.Cut(line, "="); ok && !strings.HasPrefix(line, "#") && k != key {
			vars = append(vars, [2]string{k, v})
		}
	}
	return grubEnvBlock(vars)
}

// ── retry count ────────────────────────────────────────────────────────────

// MokRetries is persisted at <storage>\wootc\install\mok-retries.json.
// MokNewSHA256 lets the E2E harness compare what was written with the
// deployer's copy.
type MokRetries struct {
	Attempts     int    `json:"attempts"`
	Last         string `json:"last,omitempty"`
	MokNewSHA256 string `json:"mokNewSha256,omitempty"`
	Verified     bool   `json:"verified"`
}

func mokRetriesPathIn(root string) string {
	return filepath.Join(root, "install", mokRetriesName)
}

// readMokRetriesIn returns the recorded count. A record that cannot be read
// counts as the limit, as readFirstBootResumesIn does.
func readMokRetriesIn(root string) int {
	data, err := os.ReadFile(mokRetriesPathIn(root))
	if errors.Is(err, os.ErrNotExist) {
		return 0
	}
	if err != nil {
		return maxMokRetries
	}
	var r MokRetries
	if unmarshalJSON(data, &r) != nil || r.Attempts < 0 {
		return maxMokRetries
	}
	return r.Attempts
}

// writeMokRetryIn records attempts requests made so far. verified is true
// once the written MokAuth and MokNew were read back unchanged.
func writeMokRetryIn(root string, attempts int, mokNew []byte, verified bool) error {
	path := mokRetriesPathIn(root)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	sum := sha256.Sum256(mokNew)
	return marshalJSONToFile(path, MokRetries{
		Attempts:     attempts,
		Last:         time.Now().UTC().Format(time.RFC3339),
		MokNewSHA256: hex.EncodeToString(sum[:]),
		Verified:     verified,
	})
}

func mokObservationPathIn(root string) string {
	return filepath.Join(root, "install", mokObservationName)
}

// readMokObservationIn returns the startup task's observation, if any.
func readMokObservationIn(root string) (MokObservation, bool) {
	data, err := readBoundedFile(mokObservationPathIn(root), 64*1024)
	if err != nil || data == nil {
		return MokObservation{}, false
	}
	var o MokObservation
	if unmarshalJSON(data, &o) != nil || o.SchemaVersion != 1 {
		return MokObservation{}, false
	}
	return o, true
}

// clearMokRetriesIn forgets the count and the observation when the install
// is armed again from the start or has finished.
func clearMokRetriesIn(root string) {
	_ = os.Remove(mokRetriesPathIn(root))
	clearMokObservationIn(root)
}

func clearMokObservationIn(root string) {
	_ = os.Remove(mokObservationPathIn(root))
}
