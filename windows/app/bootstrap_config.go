package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

// ── Bootstrap config (docs/bootstrap-config.md) ──────────────────────────────
// One file that describes a migration. The published schema is
// catalog/schema/bootstrap.v1.schema.json, and version 2 adds `match`
// (bootstrap.v2.schema.json). `assess --config` and `install --config` read it;
// only mode try or switch-keep with confirm-each can start an install. The parser refuses what it does not know.

const (
	reasonConfigUnreadable        = "config-unreadable"
	reasonConfigNotJSON           = "config-not-json"
	reasonConfigUnknownKey        = "config-unknown-key"
	reasonConfigDuplicateKey      = "config-duplicate-key"
	reasonConfigSchemaUnsupported = "config-schema-unsupported"
	reasonConfigPasswordInline    = "config-password-inline"
	reasonConfigImageInvalid      = "config-image-invalid"
	reasonConfigModeUnsupported   = "config-mode-unsupported"
	reasonConfigModeUnavailable   = "config-mode-unavailable"
	reasonConfigValueInvalid      = "config-value-invalid"
	reasonConfigSignerRequired    = "config-signer-required"
	reasonConfigCustomImage       = "config-custom-image-refused"
	reasonConfigSignatureInvalid  = "config-signature-invalid"
)

const maxBootstrapConfigBytes = 64 << 10

// The results of the signature check, as plan.signature.
const (
	signatureNone     = "none"
	signatureNoKey    = "no-key"
	signatureVerified = "verified"
)

// The modes of a file. The Windows engine cannot yet do the last one.
const (
	modeTry           = "try"
	modeSwitchKeep    = "switch-keep"
	modeSwitchReplace = "switch-replace"
)

// The same expression is in the schema: a catalog id, a listing or a ref.
var bootstrapImagePattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*(:[0-9]+)?(/[a-z0-9._-]+)*(:[A-Za-z0-9._-]+|@sha256:[0-9a-f]{64})?$`)

// The references that the helper's check-image reads (imagesig.ParseRef):
// ghcr.io or quay.io, a lowercase OWNER/NAME path and a tag.
var checkableImagePattern = regexp.MustCompile(`^(ghcr\.io|quay\.io)/[a-z0-9._-]+(/[a-z0-9._-]+)+(:[A-Za-z0-9._-]{1,128})?$`)

// bootstrapImageGates applies to cfg the image rules that `install` applies
// before it writes data. They are local: the signature itself is not checked.
// It returns cfg with the signer that an install would require, or a reason.
func bootstrapImageGates(cfg InstallConfig, sources imageSources, support SupportPolicy) (InstallConfig, *AssessReason) {
	signed, err := withDefaultSigner(cfg, sources)
	if err != nil {
		return cfg, &AssessReason{Code: reasonConfigSignerRequired,
			Message: fmt.Sprintf("%v. In a config file, signedBy names the repository.", err)}
	}
	refused := func(message string) (InstallConfig, *AssessReason) {
		return signed, &AssessReason{Code: reasonConfigCustomImage, Message: message}
	}
	if err := customImageGate(signed, support); err != nil {
		return refused(err.Error())
	}
	if signed.SignedBy != "" && !checkableImagePattern.MatchString(signed.ImageRef) {
		return refused(fmt.Sprintf("%s cannot be checked: a signed image is on ghcr.io or quay.io, as HOST/owner/name:tag", signed.ImageRef))
	}
	return signed, nil
}

// BootstrapConfig is a file. It has no field for a secret.
type BootstrapConfig struct {
	SchemaVersion int    `json:"schemaVersion"`
	Image         string `json:"image"`
	SignedBy      string `json:"signedBy"`
	Mode          string `json:"mode"`
	Interaction   string `json:"interaction"`
	Backup        string `json:"backup"`
	DiskSizeGB    int    `json:"diskSizeGB"`
	Account       struct {
		Username string `json:"username"`
		Hostname string `json:"hostname"`
	} `json:"account"`
	// Match is nil without `match`, which only a version 2 file can have.
	Match *BootstrapMatch `json:"match"`
}

// ConfigPlan is what a file would do on this computer.
type ConfigPlan struct {
	ConfigSHA256 string `json:"configSha256"`
	// Signature is none, no-key or verified. Signed is true only for verified.
	Signature   string `json:"signature"`
	Signed      bool   `json:"signed"`
	Mode        string `json:"mode"`
	Interaction string `json:"interaction"`
	Backup      string `json:"backup"`
	ImageRef    string `json:"imageRef"`
	SignedBy    string `json:"signedBy"`
	DiskSizeGB  int    `json:"diskSizeGB"`
	Username    string `json:"username"`
	Hostname    string `json:"hostname"`
	// Match is the outcome of each kind in `match`, never an identifier.
	Match []MatchResult `json:"match,omitempty"`
}

// parseBootstrapConfig returns the file with its defaults, or a reason code.
func parseBootstrapConfig(data []byte) (BootstrapConfig, string, error) {
	var c BootstrapConfig
	fail := func(code, format string, args ...any) (BootstrapConfig, string, error) {
		return BootstrapConfig{}, code, fmt.Errorf(format, args...)
	}
	// Windows Notepad can add a byte order mark.
	data = bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf})
	var doc map[string]any
	if !json.Valid(data) || json.Unmarshal(data, &doc) != nil || doc == nil {
		return fail(reasonConfigNotJSON, "the file is not one JSON object")
	}
	// First, because a newer file can have keys that this version lacks.
	version := doc["schemaVersion"]
	if version != float64(1) && version != float64(2) {
		return fail(reasonConfigSchemaUnsupported, "this version reads only schemaVersion 1 and 2")
	}
	if key := duplicateJSONKey(data); key != "" {
		return fail(reasonConfigDuplicateKey, "the key %q is in the file two times", key)
	}
	// encoding/json ignores the case of a key, so compare the exact names.
	account, _ := doc["account"].(map[string]any)
	match, _ := doc["match"].(map[string]any)
	known := []string{"schemaVersion", "image", "signedBy", "mode", "interaction", "backup", "diskSizeGB", "account"}
	matchKinds := []string{"serialNumbers", "assetTags", "hostnames", "macAddresses"}
	if version == float64(2) {
		known = append(known, "match")
	}
	for _, object := range []struct {
		prefix string
		values map[string]any
		known  []string
	}{
		{"", doc, known},
		{"account.", account, []string{"username", "hostname"}},
		{"match.", match, matchKinds},
	} {
		keys := slices.Sorted(maps.Keys(object.values))
		for _, key := range keys {
			if strings.Contains(strings.ToLower(key), "password") {
				return fail(reasonConfigPasswordInline, "remove %s%s: a config file must not hold a password", object.prefix, key)
			}
		}
		for _, key := range keys {
			if !slices.Contains(object.known, key) {
				return fail(reasonConfigUnknownKey, "unknown key %s%s", object.prefix, key)
			}
			// A template that renders no value must not select a default.
			if object.values[key] == nil {
				return fail(reasonConfigValueInvalid, "%s%s is null: give a value or remove the key", object.prefix, key)
			}
		}
	}
	// The schema takes 64.0 as an integer. A second encoding writes it as 64.
	normal, err := json.Marshal(doc)
	if err == nil {
		err = json.Unmarshal(normal, &c)
	}
	if err != nil {
		return fail(reasonConfigValueInvalid, "a value has the wrong type: %v", err)
	}
	if c.Match != nil {
		if len(match) == 0 {
			return fail(reasonConfigValueInvalid, "match is empty: give a value or remove the key")
		}
		for _, kind := range matchKinds {
			// A null element is read as "". A value with a space at an end
			// can never match, because the computer's values are trimmed.
			values, ok := match[kind].([]any)
			if ok && (len(values) == 0 || slices.ContainsFunc(values, func(v any) bool {
				s, _ := v.(string)
				return s == "" || s != strings.TrimSpace(s)
			})) {
				return fail(reasonConfigValueInvalid, "match.%s must be a list of values that are not empty and have no space at an end", kind)
			}
		}
	}
	// A default applies only to an absent key, never to an empty value.
	has := func(key string) bool { _, ok := doc[key]; return ok }
	if !has("interaction") {
		c.Interaction = "confirm-each"
	}
	if !has("backup") {
		c.Backup = "recommended"
	}
	switch {
	case !bootstrapImagePattern.MatchString(c.Image):
		return fail(reasonConfigImageInvalid, "image %q is not a catalog id, a listing or an image reference", c.Image)
	case !slices.Contains([]string{modeTry, modeSwitchKeep, modeSwitchReplace}, c.Mode):
		return fail(reasonConfigModeUnsupported, "mode %q is not try, switch-keep or switch-replace", c.Mode)
	case !slices.Contains([]string{"confirm-each", "confirm-once", "unattended"}, c.Interaction):
		return fail(reasonConfigValueInvalid, "interaction %q is not confirm-each, confirm-once or unattended", c.Interaction)
	case c.Backup != "recommended" && c.Backup != "required":
		return fail(reasonConfigValueInvalid, "backup %q is not recommended or required", c.Backup)
	case !validLinuxUsername(c.Account.Username):
		return fail(reasonConfigValueInvalid, "account.username must be %s", linuxUsernameRule)
	case sanitizeHostname(c.Account.Hostname) != c.Account.Hostname:
		return fail(reasonConfigValueInvalid, "account.hostname must be a Linux host name: lowercase letters, digits and -")
	case has("diskSizeGB") && (c.DiskSizeGB < policyMinDiskSizeGB || c.DiskSizeGB > policyMaxDiskSizeGB):
		return fail(reasonConfigValueInvalid, "diskSizeGB must be %d to %d", policyMinDiskSizeGB, policyMaxDiskSizeGB)
	case has("signedBy") && !validSigner(c.SignedBy):
		return fail(reasonConfigValueInvalid, "signedBy must be owner/name or owner/name@branch")
	}
	return c, "", nil
}

// duplicateJSONKey returns a key that one object of the valid JSON in data has
// two times, or "".
func duplicateJSONKey(data []byte) string {
	dec := json.NewDecoder(bytes.NewReader(data))
	var walk func() string
	walk = func() string {
		token, err := dec.Token()
		if err != nil || (token != json.Delim('{') && token != json.Delim('[')) {
			return ""
		}
		seen := map[string]bool{}
		for dec.More() {
			if token == json.Delim('{') {
				name, _ := dec.Token()
				key, _ := name.(string)
				if seen[key] {
					return key
				}
				seen[key] = true
			}
			if key := walk(); key != "" {
				return key
			}
		}
		_, _ = dec.Token() // the closing delimiter
		return ""
	}
	return walk()
}

// readBootstrapConfigBytes reads a file one time, and also returns its SHA-256.
func readBootstrapConfigBytes(path string) ([]byte, string, string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, "", reasonConfigUnreadable, err
	}
	defer f.Close()
	data, err := io.ReadAll(io.LimitReader(f, maxBootstrapConfigBytes+1))
	if err == nil && len(data) > maxBootstrapConfigBytes {
		err = errors.New("the file is larger than 64 KiB")
	}
	if err != nil {
		return nil, "", reasonConfigUnreadable, err
	}
	return data, fmt.Sprintf("%x", sha256.Sum256(data)), "", nil
}

// signatureFileExists says whether `<path>.sig` is there, without reading it.
// It is false only when the file is certainly absent. Lstat does not follow a
// link, so a dangling link counts as present and then fails to read.
func signatureFileExists(path string) bool {
	_, err := os.Lstat(path + ".sig")
	return !errors.Is(err, fs.ErrNotExist)
}

// readSignatureFile reads the file beside a config: `<path>.sig`. An
// unreadable or wrong-sized file has an error. It is a variable so a test can
// see when it is called.
var readSignatureFile = func(path string) ([]byte, error) {
	f, err := os.Open(path + ".sig")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	sig, err := io.ReadAll(io.LimitReader(f, ed25519.SignatureSize+1))
	if err == nil && len(sig) != ed25519.SignatureSize {
		err = fmt.Errorf("the signature file must be exactly %d bytes", ed25519.SignatureSize)
	}
	return sig, err
}

// verifyBootstrapSignature checks the exact bytes of a config against the
// signature file and the machine's key. It returns the plan.signature value,
// or a reason when a usable key is set and the signature is not good. The key
// comes only from the policy.
func verifyBootstrapSignature(data []byte, path string, policy func() (ManagedPolicy, error)) (string, *AssessReason) {
	if !signatureFileExists(path) {
		return signatureNone, nil
	}
	m, err := policy()
	if err != nil {
		return "", &AssessReason{Code: reasonPolicyUnreadable, Message: err.Error()}
	}
	key, err := hex.DecodeString(m.BootstrapPublicKey)
	if err != nil || len(key) != ed25519.PublicKeySize {
		return signatureNoKey, nil
	}
	refused := func(format string, args ...any) (string, *AssessReason) {
		return "", &AssessReason{Code: reasonConfigSignatureInvalid, Message: fmt.Sprintf(format, args...)}
	}
	sig, sigErr := readSignatureFile(path)
	if sigErr != nil {
		return refused("the signature file %s.sig cannot be used: %v", filepath.Base(path), sigErr)
	}
	if !ed25519.Verify(key, data, sig) {
		return refused("the signature does not match the file and the key of the policy %s", policyBootstrapKey)
	}
	return signatureVerified, nil
}
