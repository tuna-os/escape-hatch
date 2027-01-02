package main

import (
	"bytes"
	"cmp"
	"encoding/binary"
	"encoding/json"
	"os"
	"regexp"
	"slices"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// Scrubbing of the repair bundle (#1136). People attach it to public issues,
// so it removes secrets and personal data from the copies, and the IDs of
// apps, which say what the person has (#1162). When in doubt it removes too
// much. The source files are never written.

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

// Names whose value is removed, in text and in JSON. A secret or account
// value may hold spaces. A host name is one word.
const (
	secretWords = `(?:password|passwd|passphrase|pwd|psk|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|` +
		`authorization|key ?material|key content|recovery[ _-]?(?:key|password)|personsid|ssid(?: name| \d+)?|all user profile)` +
		`(?:[_-]?(?:hash|access[_-]?key|key|id|value))*`
	accountWords = `(?:user[ _-]?name|full[ _-]?name)`
	hostWords    = `(?:host|computer)[ _-]?name`
	// What stands between a name and its value, also in escaped JSON.
	valueSep = `(?:\\*["'])?[ \t]*[:=][ \t]*`
)

// nameRule finds a person's or a computer's name in a line. Group 2 is the
// name. It is removed there, and learned so that it goes everywhere.
type nameRule struct {
	re *regexp.Regexp
	// parts also learns each word of a full name. redactOnly is for a line
	// that also names system accounts, which are not learned.
	parts, redactOnly bool
}

var (
	secretNameRe = regexp.MustCompile(`(?i)(?:` + secretWords + `|` + accountWords + `|` + hostWords + `)$`)
	fullNameRe   = regexp.MustCompile(`(?i)full[ _-]?name$`)

	// Replaced in this order: a Bearer value before "Authorization:", and
	// key blocks before anything can change their markers. An unquoted value
	// can hold any character, so the rest of the line goes.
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
		{regexp.MustCompile(`(://)[^/\s]+@`), "${1}" + redacted + "@"},
		{regexp.MustCompile(`(?im)((?:^|[^\w-])--?[\w-]*(?:password|passwd|passphrase|secret|token|api-?key|private-key|access-key|psk)[ \t]+)[^\r\n]+`), "${1}" + redacted},
		{regexp.MustCompile(`(?i)((?:` + secretWords + `|` + accountWords + `)` + valueSep + `)[^\r\n]+`), "${1}" + redacted},
		{regexp.MustCompile(`\bS-1-(?:5-21|12-1)(?:-\d+)+`), redacted},
		{regexp.MustCompile(`\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b`), redacted},
	}

	// The lines of the deployer and the app that carry a name. The deployer
	// shreds the vault after a finished deploy, so these are what is left.
	nameRules = []nameRule{
		{re: regexp.MustCompile(`(?i)(account full name from windows: )([^\r\n]+)`), parts: true},
		// Case matters: systemd-sysusers writes "Creating user" for its own.
		{re: regexp.MustCompile(`(creating user |no passwd entry for |the image has no wheel group; |new user: name=)([^\s,'<]+)`)},
		{re: regexp.MustCompile(`(Hostname set to <)([^<>\r\n]+)`)},
		{re: regexp.MustCompile(`(?i)(` + hostWords + valueSep + `(?:\\*["'])?)([^\s"'\\,;<>]+)`)},
		{re: regexp.MustCompile(`(?i)(` + accountWords + valueSep + `(?:\\*["'])?)([^"\\\r\n<>]+)`)},
		// Quoted names. A single quote ends one only before a non-letter, so
		// O'Brien stays whole.
		{re: regexp.MustCompile(`(?i)(\b(?:windows profile|linux account(?: name for)?|linux user|computer name) \\*')([^\r\n<]+?)\\*'(?:[^\pL\pN]|$)`)},
		{re: regexp.MustCompile(`(?i)(\b(?:windows profile|linux account(?: name for)?|linux user|computer name) \\*")([^"\r\n<]+?)\\*"`)},
		{re: regexp.MustCompile(`(?i)(\b(?:user|account) \\*')([^\r\n<]+?)\\*'(?:[^\pL\pN]|$)`), redactOnly: true},
	}

	// The deployer's lines about one app (flatpak-install.sh). Group 2 is
	// the ID. It need not be in the app table, or even be a valid ID.
	appLineRules = []*regexp.Regexp{
		regexp.MustCompile(`(flatpak installed: )([^\s"'\\,]+)`),
		regexp.MustCompile(`(flatpak )([^\s:"'\\]+): attempt `),
		regexp.MustCompile(`(flatpak FAILED: )([^\r\n:"\\]+)`),
	}

	emailRe = regexp.MustCompile(`[\pL\pN_.%+'-]+@[\pL\pN.-]+\.\pL{2,}`)
	// getty@tty1.service is a systemd unit, not an address.
	unitRe = regexp.MustCompile(`\.(?:service|socket|target|timer|mount|device|slice|scope|path|swap)$`)

	// The folder after Users or home is an account name. A name can hold
	// spaces, so without a later separator the rest of the line goes too.
	profilePathRe = regexp.MustCompile(`(?i)([\\/]+(?:users|home)[\\/]+)([^\\/"<>|:*?\r\n\t]+)`)
)

// replaceNames redacts group 2 of each match of re. learn, when not nil, gets
// each name.
func replaceNames(text string, re *regexp.Regexp, learn func(name string, end int)) string {
	var out strings.Builder
	done := 0
	for _, m := range re.FindAllStringSubmatchIndex(text, -1) {
		if learn != nil {
			learn(text[m[4]:m[5]], m[5])
		}
		out.WriteString(text[done:m[4]])
		out.WriteString(redacted)
		done = m[5]
	}
	if done == 0 {
		return text
	}
	out.WriteString(text[done:])
	return out.String()
}

// bundleScrubber also removes the names that are known for this PC, wherever
// they appear.
type bundleScrubber struct {
	known map[string]bool // lower case
	names *regexp.Regexp  // one pattern for all of known, or nil
	apps  *regexp.Regexp  // one pattern for all app IDs, or nil
}

// newBundleScrubber learns names from the environment and from every source:
// the lines that carry a name, profile paths, and the values below a secret
// name in JSON (vault.json, armed.json, the preflight record). extra are
// values that are known to be secret. App IDs come from the app table, from
// the selection in apps.json and from the deployer's lines in any source.
func newBundleScrubber(sources map[string]string, extra ...string) *bundleScrubber {
	s := &bundleScrubber{known: map[string]bool{}}
	host, _ := os.Hostname()
	user := os.Getenv("USERNAME")
	for _, name := range append(extra, user, sanitizeUsername(user), os.Getenv("COMPUTERNAME"), host, sanitizeHostname(host)) {
		s.learn(name, false)
	}
	if profile := os.Getenv("USERPROFILE"); profile != "" {
		s.learn(profile[strings.LastIndexAny(profile, `\/`)+1:], false)
	}
	s.apps = appIDPattern(sources)
	for name, content := range sources {
		if v, ok := decodeBundleJSON(name, content); ok {
			s.learnValue(v, false, false)
		} else {
			s.learnText(content)
		}
	}
	var names []string
	for name := range s.known {
		names = append(names, name)
	}
	// Longest first: a full name goes before its parts.
	slices.SortFunc(names, func(a, b string) int { return cmp.Or(len(b)-len(a), strings.Compare(a, b)) })
	for i := range names {
		names[i] = regexp.QuoteMeta(names[i])
	}
	if len(names) > 0 {
		s.names = regexp.MustCompile(`(?i)(^|[^\pL\pN])(?:` + strings.Join(names, "|") + `)($|[^\pL\pN])`)
	}
	return s
}

// appIDPattern matches every known app ID, also inside a longer ref such as
// app/<id>/x86_64/stable or <id>.Locale. It is nil when none is known.
func appIDPattern(sources map[string]string) *regexp.Regexp {
	var ids []string
	add := func(id string) {
		// Only a real ID is removed everywhere: a stray word would take
		// much of the log with it.
		if flatpakIDPattern.MatchString(id) {
			ids = append(ids, regexp.QuoteMeta(id))
		}
	}
	// The embedded catalog always parses; a test reads it. Every application
	// counts, Edge included: the catalog maps it to Chrome.
	catalog, _ := embeddedAppCatalog()
	for _, app := range catalog.Applications {
		add(app.Flatpak)
	}
	var selection AppsHandoff
	if json.Unmarshal([]byte(sources["apps.json"]), &selection) == nil {
		for _, id := range selection.Flatpaks {
			add(id)
		}
	}
	for _, content := range sources {
		for _, re := range appLineRules {
			replaceNames(content, re, func(id string, _ int) { add(id) })
		}
	}
	if len(ids) == 0 {
		return nil
	}
	// Longest first: an ID that extends another goes whole.
	slices.SortFunc(ids, func(a, b string) int { return cmp.Or(len(b)-len(a), strings.Compare(a, b)) })
	// \n, \r and \t stand before an ID in JSON that does not parse.
	return regexp.MustCompile(`(?i)(^|[^A-Za-z0-9]|\\[nrt])(?:` + strings.Join(slices.Compact(ids), "|") + `)($|[^A-Za-z0-9])`)
}

func (s *bundleScrubber) learn(name string, parts bool) {
	name = strings.ToLower(strings.Trim(name, " \t\r\n\"'."))
	switch name {
	// Names that every install has say nothing about the person.
	case "tunaos", "root", "system", "public", "default", "all users", "localhost", "winuser", redacted,
		sanitizeHostname(effectiveBranding().Name):
		return
	}
	if utf8.RuneCountInString(name) < 2 {
		return
	}
	s.known[name] = true
	if parts {
		for _, part := range strings.Fields(name) {
			if len(part) > 2 {
				s.learn(part, false)
			}
		}
	}
}

func (s *bundleScrubber) learnText(text string) {
	for _, rule := range nameRules {
		if !rule.redactOnly {
			replaceNames(text, rule.re, func(name string, _ int) { s.learn(name, rule.parts) })
		}
	}
	replaceNames(text, profilePathRe, func(name string, end int) {
		// A quote before a space may close the path, or be part of the name,
		// so both readings are learned. Otherwise only a name that a
		// separator or a quote ends is known to be whole.
		if before, _, found := strings.Cut(name, "' "); found {
			s.learn(before, false)
		} else if !strings.HasSuffix(name, "'") && (end == len(text) || !strings.ContainsRune(`\/`, rune(text[end]))) {
			return
		}
		s.learn(name, false)
	})
}

func (s *bundleScrubber) learnValue(v any, secret, parts bool) {
	switch v := v.(type) {
	case string:
		if secret {
			s.learn(v, parts)
		}
		s.learnText(v)
	case []any:
		for _, item := range v {
			s.learnValue(item, secret, parts)
		}
	case map[string]any:
		for key, item := range v {
			s.learnText(key)
			// The vault maps each Windows profile to its Linux account.
			if profiles, ok := item.(map[string]any); ok && key == "profile_map" {
				for windows, linux := range profiles {
					s.learn(windows, false)
					name, _ := linux.(string)
					s.learn(name, false)
				}
			}
			s.learnValue(item, secret || isSecretKey(key), parts || fullNameRe.MatchString(key))
		}
	}
}

func isSecretKey(key string) bool {
	return secretNameRe.MatchString(key) || strings.HasPrefix(key, "suggested")
}

// decodeBundleJSON decodes a .json file that holds one JSON value.
func decodeBundleJSON(name, content string) (any, bool) {
	if !strings.HasSuffix(name, ".json") {
		return nil, false
	}
	dec := json.NewDecoder(strings.NewReader(content))
	dec.UseNumber()
	var v any
	return v, dec.Decode(&v) == nil && !dec.More()
}

func (s *bundleScrubber) text(in string) string {
	// App IDs go first: a later rule that changes a part of one would leave
	// the rest, and one that reads "…token: " would take the failure reason.
	for _, re := range appLineRules {
		in = replaceNames(in, re, nil)
	}
	if s.apps != nil {
		// Twice, as for the names below.
		for range 2 {
			in = s.apps.ReplaceAllString(in, "${1}"+redacted+"${2}")
		}
	}
	for _, rule := range scrubRules {
		in = rule.re.ReplaceAllString(in, rule.with)
	}
	in = emailRe.ReplaceAllStringFunc(in, func(m string) string {
		if unitRe.MatchString(m) {
			return m
		}
		return redacted
	})
	for _, rule := range nameRules {
		in = replaceNames(in, rule.re, nil)
	}
	in = replaceNames(in, profilePathRe, nil)
	if s.names != nil {
		// Twice: two matches that share a separator overlap.
		for range 2 {
			in = s.names.ReplaceAllString(in, "${1}"+redacted+"${2}")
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
	case json.Number:
		if secret {
			return redacted
		}
	case []any:
		for i := range v {
			v[i] = s.value(v[i], secret)
		}
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, item := range v {
			out[s.text(key)] = s.value(item, secret || isSecretKey(key))
		}
		return out
	}
	return v
}

// file scrubs one bundle file. A .json file that parses is scrubbed value by
// value, so it stays JSON; anything else is scrubbed as text.
func (s *bundleScrubber) file(name, content string) []byte {
	if v, ok := decodeBundleJSON(name, content); ok {
		if data, err := marshalJSON(s.value(v, false)); err == nil {
			// marshalJSON escapes the brackets of the marker.
			return bytes.ReplaceAll(data, []byte(`\u003credacted\u003e`), []byte(redacted))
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
