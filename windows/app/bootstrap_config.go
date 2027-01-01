package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"regexp"
	"slices"
	"strings"
)

// ── Bootstrap config (docs/bootstrap-config.md) ──────────────────────────────
// One file that describes a migration. The published schema is
// catalog/schema/bootstrap.v1.schema.json. Only `assess --config` reads it, so
// a file cannot start an install. The parser refuses what it does not know.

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
)

const maxBootstrapConfigBytes = 64 << 10

// The modes of a version 1 file. The Windows engine cannot yet do the last one.
const (
	modeTry           = "try"
	modeSwitchKeep    = "switch-keep"
	modeSwitchReplace = "switch-replace"
)

// The same expression is in the schema: a catalog id, a listing or a ref.
var bootstrapImagePattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*(:[0-9]+)?(/[a-z0-9._-]+)*(:[A-Za-z0-9._-]+|@sha256:[0-9a-f]{64})?$`)

// BootstrapConfig is a version 1 file. It has no field for a secret.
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
}

// ConfigPlan is what a file would do on this computer.
type ConfigPlan struct {
	ConfigSHA256 string `json:"configSha256"`
	// Signed is always false: version 1 has no signature.
	Signed      bool   `json:"signed"`
	Mode        string `json:"mode"`
	Interaction string `json:"interaction"`
	Backup      string `json:"backup"`
	ImageRef    string `json:"imageRef"`
	SignedBy    string `json:"signedBy"`
	DiskSizeGB  int    `json:"diskSizeGB"`
	Username    string `json:"username"`
	Hostname    string `json:"hostname"`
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
	if !json.Valid(data) || json.Unmarshal(data, &doc) != nil {
		return fail(reasonConfigNotJSON, "the file is not one JSON object")
	}
	// First, because a newer file can have keys that this version lacks.
	if doc["schemaVersion"] != float64(1) {
		return fail(reasonConfigSchemaUnsupported, "this version reads only schemaVersion 1")
	}
	if key := duplicateJSONKey(data); key != "" {
		return fail(reasonConfigDuplicateKey, "the key %q is in the file two times", key)
	}
	// encoding/json ignores the case of a key, so compare the exact names.
	account, _ := doc["account"].(map[string]any)
	for _, object := range []struct {
		prefix string
		values map[string]any
		known  []string
	}{
		{"", doc, []string{"schemaVersion", "image", "signedBy", "mode", "interaction", "backup", "diskSizeGB", "account"}},
		{"account.", account, []string{"username", "hostname"}},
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
		}
	}
	if err := json.Unmarshal(data, &c); err != nil {
		return fail(reasonConfigValueInvalid, "a value has the wrong type: %v", err)
	}
	if c.Interaction == "" {
		c.Interaction = "confirm-each"
	}
	if c.Backup == "" {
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
	case c.DiskSizeGB != 0 && (c.DiskSizeGB < policyMinDiskSizeGB || c.DiskSizeGB > policyMaxDiskSizeGB):
		return fail(reasonConfigValueInvalid, "diskSizeGB must be %d to %d", policyMinDiskSizeGB, policyMaxDiskSizeGB)
	case c.SignedBy != "" && !signerPattern.MatchString(c.SignedBy) && !branchedSignerPattern.MatchString(c.SignedBy):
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

// loadBootstrapConfig reads a file and also returns its SHA-256.
func loadBootstrapConfig(path string) (BootstrapConfig, string, string, error) {
	f, err := os.Open(path)
	if err != nil {
		return BootstrapConfig{}, "", reasonConfigUnreadable, err
	}
	defer f.Close()
	data, err := io.ReadAll(io.LimitReader(f, maxBootstrapConfigBytes+1))
	if err == nil && len(data) > maxBootstrapConfigBytes {
		err = errors.New("the file is larger than 64 KiB")
	}
	if err != nil {
		return BootstrapConfig{}, "", reasonConfigUnreadable, err
	}
	c, code, err := parseBootstrapConfig(data)
	return c, fmt.Sprintf("%x", sha256.Sum256(data)), code, err
}
