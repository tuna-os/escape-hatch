package main

import (
	"crypto/ed25519"
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"sort"
	"strings"
)

// ── Group Policy (docs/group-policy.md) ──────────────────────────────────────
// An organization steers the engine through machine policy only:
// HKLM\SOFTWARE\Policies\<policyKey>. HKCU is never read, because a user can
// write their own hive. This file holds the types and the pure decisions;
// managed_policy_windows.go reads the registry, and every other OS reads no
// policy at all. No password, token or secret is ever read from the registry:
// HKLM\SOFTWARE\Policies is readable by every user of the computer.

// Policy value names. The engine, the ADMX generator (packaging/admx.py) and
// docs/group-policy.md use exactly this set.
const (
	policyDisableMigrate    = "DisableMigrate"
	policyDisableWriteMedia = "DisableWriteMedia"
	policyAllowedImages     = "AllowedImages"
	policyDefaultImage      = "DefaultImage"
	policyDiskSizeGB        = "DiskSizeGB"
	policyBootstrapKey      = "BootstrapPublicKey"
	policyManagedInstall    = "ManagedInstall"
	policyManagedEnabled    = "Enabled"
	policyManagedImage      = "Image"
	policyManagedUsername   = "Username"
	policyManagedHostname   = "Hostname"
	policyManagedPassword   = "PasswordFile"
	policyManagedReboot     = "RebootPolicy"
)

// Reason codes the engine reports when policy refuses an operation. The
// shell and the headless JSON carry them verbatim.
const (
	reasonPolicyMigrateDisabled = "policy-migrate-disabled"
	reasonPolicyImageNotAllowed = "policy-image-not-allowed"
	reasonPolicyDiskSize        = "policy-disk-size"
	reasonPolicyUnreadable      = "policy-unreadable"
)

// The root-disk sizes the native plan accepts (native_install_plan.go,
// native_storage_windows.go). A policy size outside them is ignored.
const (
	policyMinDiskSizeGB = 20
	policyMaxDiskSizeGB = 2048
)

const defaultPolicyKey = "wootc"

var policyKeyPattern = regexp.MustCompile(`^[A-Za-z0-9]+(\\[A-Za-z0-9]+)*$`)

// policyKey is the compiled brand's policy key. A runtime brand.json overlay
// never moves it: whoever can write C:\wootc must not choose which policy the
// engine obeys.
func policyKey() string {
	if b, ok := embeddedBranding(); ok && policyKeyPattern.MatchString(b.PolicyKey) {
		return b.PolicyKey
	}
	return defaultPolicyKey
}

// policyRegistryPath is the key below HKEY_LOCAL_MACHINE.
func policyRegistryPath(key string) string {
	return `SOFTWARE\Policies\` + key
}

// ManagedPolicy is the effective machine policy. It never holds a password
// or any other secret.
type ManagedPolicy struct {
	// Source is the registry key the engine read.
	Source string `json:"source"`
	// Present is true when the policy key exists.
	Present           bool `json:"present"`
	DisableMigrate    bool `json:"disableMigrate"`
	DisableWriteMedia bool `json:"disableWriteMedia"`
	// AllowedImages holds catalog ids, their Bootables listings and exact
	// image refs. Empty means no
	// restriction. Never null on the wire.
	AllowedImages []string `json:"allowedImages"`
	// DefaultImage is the raw preselection; consumers ignore it when it is
	// not offered.
	DefaultImage string `json:"defaultImage"`
	// DiskSizeGB fixes the root-disk size. 0 means not fixed.
	DiskSizeGB int `json:"diskSizeGB"`
	// BootstrapPublicKey is the Ed25519 key, as 64 lowercase hex characters,
	// that must have signed a bootstrap config. Empty means no usable key.
	BootstrapPublicKey string               `json:"bootstrapPublicKey"`
	ManagedInstall     ManagedInstallPolicy `json:"managedInstall"`
	// Invalid names the values the engine ignored because of a wrong type
	// or range, for example "DiskSizeGB" or `ManagedInstall\RebootPolicy`.
	Invalid []string `json:"invalid"`
	// imagesListed is true when the AllowedImages subkey holds any value,
	// valid or not. A list whose every value is malformed then allows no
	// image: a broken allow-list must not widen what an organization allows.
	imagesListed bool
}

// ManagedInstallPolicy is the unattended migration (`install --managed`).
type ManagedInstallPolicy struct {
	Enabled  bool   `json:"enabled"`
	Image    string `json:"image"`
	Username string `json:"username"`
	Hostname string `json:"hostname"`
	// PasswordFile is the path of an administrator-only file that holds the
	// initial password. The engine reads the file only at install time.
	PasswordFile string `json:"passwordFile"`
	// RebootPolicy is "defer" (default) or "now".
	RebootPolicy string `json:"rebootPolicy"`
}

type policyValueKind int

const (
	policyValueOther policyValueKind = iota
	policyValueDWord
	policyValueString
	policyValueMultiString
)

// rawPolicyValue is one registry value as read, before any interpretation.
type rawPolicyValue struct {
	Kind    policyValueKind
	DWord   uint32
	Strings []string
}

// rawPolicyKey is the policy key with its AllowedImages and ManagedInstall
// subkeys.
type rawPolicyKey struct {
	Values  map[string]rawPolicyValue
	Subkeys map[string]rawPolicyKey
}

// Registry names are case-insensitive.
func (k rawPolicyKey) value(name string) (rawPolicyValue, bool) {
	for n, v := range k.Values {
		if strings.EqualFold(n, name) {
			return v, true
		}
	}
	return rawPolicyValue{}, false
}

func (k rawPolicyKey) subkey(name string) (rawPolicyKey, bool) {
	for n, v := range k.Subkeys {
		if strings.EqualFold(n, name) {
			return v, true
		}
	}
	return rawPolicyKey{}, false
}

// policyKeyReader reads HKLM\<path> and its policy subkeys. A missing key is
// (zero, false, nil); only a key that exists and cannot be read is an error.
type policyKeyReader func(path string) (rawPolicyKey, bool, error)

// managedPolicyReader is the effective policy of this computer, swappable so
// tests stand in a policy the build host does not have.
var managedPolicyReader = func() (ManagedPolicy, error) {
	return loadManagedPolicy(readPolicyKey, policyKey())
}

func loadManagedPolicy(read policyKeyReader, key string) (ManagedPolicy, error) {
	raw, present, err := read(policyRegistryPath(key))
	if err != nil {
		return ManagedPolicy{}, fmt.Errorf(`read Group Policy HKLM\%s: %w`, policyRegistryPath(key), err)
	}
	return parseManagedPolicy(key, raw, present), nil
}

var windowsAbsolutePath = regexp.MustCompile(`^[A-Za-z]:\\[^\x00-\x1f]+$`)

// parseManagedPolicy interprets a raw key. A value of the wrong type or range
// is ignored and named in Invalid; it never turns a restriction off by
// itself being unreadable, and it never turns a refusal on.
func parseManagedPolicy(key string, raw rawPolicyKey, present bool) ManagedPolicy {
	p := ManagedPolicy{
		Source:         `HKLM\` + policyRegistryPath(key),
		Present:        present,
		AllowedImages:  []string{},
		Invalid:        []string{},
		ManagedInstall: ManagedInstallPolicy{RebootPolicy: "defer"},
	}
	if !present {
		return p
	}
	flag := func(k rawPolicyKey, label, name string) bool {
		v, ok := k.value(name)
		if !ok {
			return false
		}
		if v.Kind != policyValueDWord {
			p.Invalid = append(p.Invalid, label+name)
			return false
		}
		return v.DWord != 0
	}
	text := func(k rawPolicyKey, label, name string) string {
		v, ok := k.value(name)
		if !ok {
			return ""
		}
		if v.Kind != policyValueString || len(v.Strings) != 1 {
			p.Invalid = append(p.Invalid, label+name)
			return ""
		}
		return strings.TrimSpace(v.Strings[0])
	}
	p.DisableMigrate = flag(raw, "", policyDisableMigrate)
	p.DisableWriteMedia = flag(raw, "", policyDisableWriteMedia)
	p.DefaultImage = text(raw, "", policyDefaultImage)
	if v, ok := raw.value(policyDiskSizeGB); ok {
		if v.Kind == policyValueDWord && v.DWord >= policyMinDiskSizeGB && v.DWord <= policyMaxDiskSizeGB {
			p.DiskSizeGB = int(v.DWord)
		} else {
			p.Invalid = append(p.Invalid, policyDiskSizeGB)
		}
	}
	if v, ok := raw.value(policyBootstrapKey); ok {
		key := ""
		if v.Kind == policyValueString && len(v.Strings) == 1 {
			key = strings.ToLower(strings.TrimSpace(v.Strings[0]))
		}
		if decoded, err := hex.DecodeString(key); err == nil && len(decoded) == ed25519.PublicKeySize {
			p.BootstrapPublicKey = key
		} else {
			p.Invalid = append(p.Invalid, policyBootstrapKey)
		}
	}
	if allowed, ok := raw.subkey(policyAllowedImages); ok {
		names := make([]string, 0, len(allowed.Values))
		for name := range allowed.Values {
			names = append(names, name)
		}
		sort.Strings(names)
		seen := map[string]bool{}
		for _, name := range names {
			v := allowed.Values[name]
			p.imagesListed = true
			if v.Kind != policyValueString && v.Kind != policyValueMultiString {
				p.Invalid = append(p.Invalid, policyAllowedImages+`\`+name)
				continue
			}
			for _, entry := range v.Strings {
				if entry = strings.TrimSpace(entry); entry != "" && !seen[entry] {
					seen[entry] = true
					p.AllowedImages = append(p.AllowedImages, entry)
				}
			}
		}
	}
	if managed, ok := raw.subkey(policyManagedInstall); ok {
		label := policyManagedInstall + `\`
		m := &p.ManagedInstall
		m.Enabled = flag(managed, label, policyManagedEnabled)
		m.Image = text(managed, label, policyManagedImage)
		m.Username = text(managed, label, policyManagedUsername)
		m.Hostname = text(managed, label, policyManagedHostname)
		if path := text(managed, label, policyManagedPassword); path != "" {
			if windowsAbsolutePath.MatchString(path) {
				m.PasswordFile = path
			} else {
				p.Invalid = append(p.Invalid, label+policyManagedPassword)
			}
		}
		switch reboot := strings.ToLower(text(managed, label, policyManagedReboot)); reboot {
		case "", "defer":
		case "now":
			m.RebootPolicy = "now"
		default:
			p.Invalid = append(p.Invalid, label+policyManagedReboot)
		}
	}
	return p
}

// policyRefusal is an operation the organization's policy refuses. Code is
// one of the reasonPolicy* constants.
type policyRefusal struct {
	Code    string
	Message string
}

func (e *policyRefusal) Error() string { return e.Message }

// policyReasonCode is the refusal's code, or "" for any other error.
func policyReasonCode(err error) string {
	var refusal *policyRefusal
	if errors.As(err, &refusal) {
		return refusal.Code
	}
	return ""
}

// policyErrorData is the JSON-RPC error data for a policy refusal.
func policyErrorData(err error) any {
	if code := policyReasonCode(err); code != "" {
		return map[string]string{"reasonCode": code}
	}
	return nil
}

func migrateDisabledRefusal() error {
	return &policyRefusal{Code: reasonPolicyMigrateDisabled, Message: "Turned off by your organization."}
}

func (m ManagedPolicy) restrictsImages() bool { return m.imagesListed || len(m.AllowedImages) > 0 }

// namedBy reports whether value is this image's catalog id or listing. An
// image without one of them is never named by an empty value.
func (img Image) namedBy(value string) bool {
	return value != "" && (value == img.ID || value == img.Listing)
}

// allowsImage matches a catalog entry by id, listing or exact image ref.
func (m ManagedPolicy) allowsImage(img Image) bool {
	if !m.restrictsImages() {
		return true
	}
	for _, allowed := range m.AllowedImages {
		if img.namedBy(allowed) || allowed == img.ImageRef {
			return true
		}
	}
	return false
}

// allowsRef reports whether an install may target ref: the policy lists it
// exactly, or lists the id of a catalog entry with that ref.
func (m ManagedPolicy) allowsRef(ref string, catalog []Image) bool {
	if !m.restrictsImages() {
		return true
	}
	if m.allowsImage(Image{ImageRef: ref}) {
		return true
	}
	for _, img := range catalog {
		if img.ImageRef == ref && m.allowsImage(img) {
			return true
		}
	}
	return false
}

// filterImages keeps the offered entries the policy allows, in order.
func (m ManagedPolicy) filterImages(images []Image) []Image {
	if !m.restrictsImages() {
		return images
	}
	kept := []Image{}
	for _, img := range images {
		if m.allowsImage(img) {
			kept = append(kept, img)
		}
	}
	return kept
}

// applySupport removes the custom image entry when policy restricts images.
func (m ManagedPolicy) applySupport(pol SupportPolicy) SupportPolicy {
	if m.restrictsImages() {
		pol.CustomImageAllowed = false
	}
	return pol
}

// gateInstall is the policy half of install validation: DisableMigrate,
// AllowedImages and DiskSizeGB. A zero disk size takes the policy size.
func (m ManagedPolicy) gateInstall(cfg InstallConfig, catalog []Image) (InstallConfig, error) {
	if m.DisableMigrate {
		return cfg, migrateDisabledRefusal()
	}
	if !m.allowsRef(cfg.ImageRef, catalog) {
		return cfg, &policyRefusal{Code: reasonPolicyImageNotAllowed,
			Message: "Your organization does not allow this image. Choose one of the offered images."}
	}
	if m.DiskSizeGB != 0 {
		if cfg.DiskSizeGB == 0 {
			cfg.DiskSizeGB = m.DiskSizeGB
		} else if cfg.DiskSizeGB != m.DiskSizeGB {
			return cfg, &policyRefusal{Code: reasonPolicyDiskSize,
				Message: fmt.Sprintf("Your organization sets the Linux disk size to %d GB.", m.DiskSizeGB)}
		}
	}
	return cfg, nil
}

// listingPattern is the OWNER/ID form of a Bootables listing, as the shell
// and the Linux app check it.
var listingPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[a-z0-9][a-z0-9-]{1,62}$`)

// resolvePolicyImage turns a policy or command-line image value (a catalog
// id, a listing or an image ref) into an image. A ref outside the catalog is
// a custom image with no id. A listing that no entry records is unknown: it
// must not become a custom image on a registry host named like its owner.
func resolvePolicyImage(value string, catalog []Image) (Image, bool) {
	value = strings.TrimSpace(value)
	if value == "" {
		return Image{}, false
	}
	for _, img := range catalog {
		if img.namedBy(value) || img.ImageRef == value {
			return img, true
		}
	}
	if listingPattern.MatchString(value) {
		return Image{}, false
	}
	if _, _, _, err := registryRef(value); err != nil || strings.ContainsAny(value, " \t\r\n") {
		return Image{}, false
	}
	return Image{ImageRef: value}, true
}

// policyCatalogAt is every image this build knows, before channel and policy
// filtering: the enterprise images.json override when present, else the
// compiled brand catalog. Policy matches ids against it.
func policyCatalogAt(root string) ([]Image, error) {
	if override, ok := overrideImagesAt(root); ok {
		return override, nil
	}
	return catalogForBrand(brandFS, brandID)
}
