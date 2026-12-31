package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"unicode/utf16"
)

// Scrubbing of the repair bundle (#1136). People attach it to public issues,
// so it removes secrets and personal data from the copies. When in doubt it
// removes too much. The source files are never written.

const redacted = "<redacted>"

// bundleDiagnostics is diagnostics.json: what a maintainer asks for first.
type bundleDiagnostics struct {
	Version   string      `json:"version"`
	State     string      `json:"state,omitempty"`
	Phase     string      `json:"phase,omitempty"`
	PhaseID   string      `json:"phaseId,omitempty"`
	Error     string      `json:"error,omitempty"`
	Preflight *SystemInfo `json:"preflight,omitempty"`
}

// secretNames are the names whose value is removed, in text and in JSON.
const secretNames = `(?:password|passwd|passphrase|pwd|psk|secret|token|api[_-]?key|authorization|key ?material|key content|` +
	`recovery[ _-]?(?:key|password)|user[_-]?name|full[_-]?name|host[_-]?name|computer[_-]?name|personsid|ssid(?: name)?)(?:[_-]?hash)?`

var (
	secretNameRe = regexp.MustCompile(`(?i)` + secretNames + `$`)

	// Replaced in this order: a Bearer value before "Authorization:", and
	// key blocks before anything can change their markers.
	scrubRules = []struct {
		re   *regexp.Regexp
		with string
	}{
		{regexp.MustCompile(`(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\z)`), redacted},
		{regexp.MustCompile(`(?is)(<keyMaterial>).*?(</keyMaterial>|\z)`), "${1}" + redacted + "${2}"},
		{regexp.MustCompile(`(?i)\b(bearer|basic) +[A-Za-z0-9._~+/=-]{8,}`), "${1} " + redacted},
		{regexp.MustCompile(`\$(?:1|2[abxy]?|5|6|7|y|gy|argon2(?:id|i|d))\$[^\s"':]+`), redacted},
		{regexp.MustCompile(`\b\d{6}(?:-\d{6}){7}\b`), redacted},
		{regexp.MustCompile(`\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)`), redacted},
		{regexp.MustCompile(`(://)[^/\s"'@]+@`), "${1}" + redacted + "@"},
		{regexp.MustCompile(`(?i)(` + secretNames + `(?:\\*["'])?[ \t]*[:=][ \t]*)(?:\\+"[^"\r\n]*"|"(?:[^"\\\r\n]|\\.)*"|'[^'\r\n]*'|[^\s"',;&}<][^\s"',;&}]*)`), "${1}" + redacted},
		{regexp.MustCompile(`(?i)\b(windows profile|user|account) '[^'\r\n]+'`), "${1} '" + redacted + "'"},
		{regexp.MustCompile(`\bS-1-(?:5-21|12-1)(?:-\d+)+`), redacted},
		{regexp.MustCompile(`\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b`), redacted},
	}

	emailRe = regexp.MustCompile(`[\w.%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`)
	// getty@tty1.service is a systemd unit, not an address.
	unitRe = regexp.MustCompile(`\.(?:service|socket|target|timer|mount|device|slice|scope|path|swap)$`)

	// The folder after Users or home is an account name. A name can hold
	// spaces, so without a later separator the rest of the line goes too.
	profilePathRe = regexp.MustCompile(`(?i)([\\/]+(?:users|home)[\\/]+)([^\\/"'<>|:*?\r\n\t]+)`)
)

// bundleScrubber also removes the names that are known for this PC, wherever
// they appear.
type bundleScrubber struct{ names []*regexp.Regexp }

// newBundleScrubber learns names from the environment, the account vault, the
// recovery key file and every profile path in texts.
func newBundleScrubber(root string, texts []string) *bundleScrubber {
	known := []string{os.Getenv("USERNAME"), os.Getenv("COMPUTERNAME")}
	if profile := os.Getenv("USERPROFILE"); profile != "" {
		known = append(known, profile[strings.LastIndexAny(profile, `\/`)+1:])
	}
	var vault map[string]any
	if data, err := os.ReadFile(filepath.Join(root, "install", "vault.json")); err == nil && json.Unmarshal(data, &vault) == nil {
		for _, key := range []string{"username", "full_name", "hostname", "password_hash", "luks_passphrase"} {
			value, _ := vault[key].(string)
			known = append(known, value)
			if key == "full_name" {
				for _, part := range strings.Fields(value) {
					if len(part) > 2 {
						known = append(known, part)
					}
				}
			}
		}
	}
	if data, err := os.ReadFile(filepath.Join(root, "install", "bitlocker-key.txt")); err == nil {
		known = append(known, strings.TrimSpace(plainText(data)))
	}
	for _, text := range texts {
		for _, m := range profilePathRe.FindAllStringSubmatch(text, -1) {
			// Only a name that a separator ends is known to be whole.
			if i := strings.Index(text, m[0]); i >= 0 && strings.IndexAny(text[i+len(m[0]):], `\/`) == 0 {
				known = append(known, m[2])
			}
		}
	}
	// Longest first: a full name goes before its parts.
	slices.SortFunc(known, func(a, b string) int { return len(b) - len(a) })
	s := &bundleScrubber{}
	for _, name := range slices.Compact(known) {
		switch strings.ToLower(name) {
		case "", "tunaos", "root", "system", "public", "default", "all users", redacted:
			continue
		}
		if len(name) < 2 {
			continue
		}
		s.names = append(s.names, regexp.MustCompile(`(?i)(^|[^\pL\pN])`+regexp.QuoteMeta(name)+`($|[^\pL\pN])`))
	}
	return s
}

func (s *bundleScrubber) text(in string) string {
	for _, rule := range scrubRules {
		in = rule.re.ReplaceAllString(in, rule.with)
	}
	in = emailRe.ReplaceAllStringFunc(in, func(m string) string {
		if unitRe.MatchString(m) {
			return m
		}
		return redacted
	})
	in = profilePathRe.ReplaceAllString(in, "${1}"+redacted)
	for _, name := range s.names {
		// Twice: two matches that share a separator overlap.
		for range 2 {
			in = name.ReplaceAllString(in, "${1}"+redacted+"${2}")
		}
	}
	return in
}

// value scrubs a decoded JSON value. secret is true below a secret name.
func (s *bundleScrubber) value(v any, secret bool) any {
	switch v := v.(type) {
	case string:
		if secret && v != "" {
			return redacted
		}
		return s.text(v)
	case []any:
		for i := range v {
			v[i] = s.value(v[i], secret)
		}
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, item := range v {
			out[s.text(key)] = s.value(item, secret || secretNameRe.MatchString(key) || strings.HasPrefix(key, "suggested"))
		}
		return out
	}
	return v
}

// file scrubs one bundle file. A .json file that parses is scrubbed value by
// value, so it stays JSON; anything else is scrubbed as text.
func (s *bundleScrubber) file(name, content string) []byte {
	if strings.HasSuffix(name, ".json") {
		dec := json.NewDecoder(strings.NewReader(content))
		dec.UseNumber()
		var v any
		if dec.Decode(&v) == nil && !dec.More() {
			if data, err := marshalJSON(s.value(v, false)); err == nil {
				// marshalJSON escapes the brackets of the marker.
				return bytes.ReplaceAll(data, []byte(`\u003credacted\u003e`), []byte(redacted))
			}
		}
	}
	return []byte(s.text(content))
}

// plainText decodes what Windows tools write. UTF-16 with a byte order mark
// becomes UTF-8, and NUL bytes go, so no rule is blind to a wide string.
func plainText(data []byte) string {
	if len(data) >= 2 && (data[0] == 0xff && data[1] == 0xfe || data[0] == 0xfe && data[1] == 0xff) {
		var order binary.ByteOrder = binary.LittleEndian
		if data[0] == 0xfe {
			order = binary.BigEndian
		}
		units := make([]uint16, 0, len(data)/2)
		for i := 2; i+1 < len(data); i += 2 {
			units = append(units, order.Uint16(data[i:]))
		}
		return string(utf16.Decode(units))
	}
	return strings.ReplaceAll(string(data), "\x00", "")
}
