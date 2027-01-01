package main

import (
	"encoding/json"
	"regexp"
	"slices"
	"strings"
)

// ── Machine matching (docs/bootstrap-config.md) ──────────────────────────────
// `match` in a version 2 file names the computers that the file is for. It
// prevents mistakes; it is not a security check. No report holds the identity
// of a computer, only the kind and the outcome.

const (
	reasonConfigMatchMismatch   = "config-match-mismatch"
	reasonConfigMatchUnreadable = "config-match-unreadable"
	reasonConfigMatchRequired   = "config-match-required"
)

const (
	matchOK         = "match"
	matchMismatch   = "mismatch"
	matchUnreadable = "unreadable"
)

// BootstrapMatch is `match`. Every kind given must match; within a kind one
// value is enough.
type BootstrapMatch struct {
	SerialNumbers []string `json:"serialNumbers"`
	AssetTags     []string `json:"assetTags"`
	Hostnames     []string `json:"hostnames"`
	MACAddresses  []string `json:"macAddresses"`
}

// MatchResult is the outcome of one kind.
type MatchResult struct {
	Kind    string `json:"kind"`
	Outcome string `json:"outcome"` // match | mismatch | unreadable
}

// computerIdentity is what `match` compares with. An empty field could not be
// read.
type computerIdentity struct {
	SerialNumber string   `json:"serialNumber"`
	AssetTag     string   `json:"assetTag"`
	Hostname     string   `json:"hostname"`
	MACAddresses []string `json:"macAddresses"`
}

// computerIdentityScript only reads. A query that fails leaves its field empty.
const computerIdentityScript = `$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$bios = Get-CimInstance -ClassName Win32_BIOS
$enclosure = Get-CimInstance -ClassName Win32_SystemEnclosure | Select-Object -First 1
$macs = @(Get-CimInstance -ClassName Win32_NetworkAdapter -Filter 'PhysicalAdapter=TRUE' | Where-Object { $_.MACAddress } | ForEach-Object { [string]$_.MACAddress })
[pscustomobject]@{
    serialNumber = [string]$bios.SerialNumber
    assetTag     = [string]$enclosure.SMBIOSAssetTag
    hostname     = [System.Net.Dns]::GetHostName()
    macAddresses = $macs
} | ConvertTo-Json -Compress`

// parseComputerIdentity reads the object that the Windows query prints. Output
// that is not that object reads nothing.
func parseComputerIdentity(out string) computerIdentity {
	var id computerIdentity
	if json.Unmarshal([]byte(strings.TrimSpace(strings.TrimPrefix(out, "\ufeff"))), &id) != nil {
		return computerIdentity{}
	}
	return id
}

// Values that firmware has in place of an identifier, in lowercase.
var placeholderIdentifiers = []string{
	"to be filled by o.e.m.", "default string", "system serial number", "chassis serial number",
	"system asset tag", "asset tag", "no asset tag", "not specified", "not applicable",
	"not available", "none", "n/a", "unknown", "o.e.m.",
}

// readableIdentifiers returns the values that identify a computer.
func readableIdentifiers(values ...string) []string {
	var out []string
	for _, v := range values {
		v = strings.TrimSpace(v)
		// All zeros, with or without separators, is also empty.
		if strings.Trim(v, "0-: ") == "" || slices.Contains(placeholderIdentifiers, strings.ToLower(v)) {
			continue
		}
		out = append(out, v)
	}
	return out
}

// hostnameMatches compares without regard to case; * is the only wildcard.
func hostnameMatches(pattern, name string) bool {
	expr := strings.ReplaceAll(regexp.QuoteMeta(pattern), `\*`, ".*")
	return regexp.MustCompile("(?i)^" + expr + "$").MatchString(name)
}

func macMatches(want, got string) bool {
	return strings.EqualFold(strings.ReplaceAll(want, "-", ":"), strings.ReplaceAll(got, "-", ":"))
}

// evaluateMatch compares each kind that the file gives.
func evaluateMatch(m BootstrapMatch, id computerIdentity) []MatchResult {
	var results []MatchResult
	for _, kind := range []struct {
		name      string
		want, got []string
		same      func(want, got string) bool
	}{
		{"serialNumbers", m.SerialNumbers, []string{id.SerialNumber}, strings.EqualFold},
		{"assetTags", m.AssetTags, []string{id.AssetTag}, strings.EqualFold},
		{"hostnames", m.Hostnames, []string{id.Hostname}, hostnameMatches},
		{"macAddresses", m.MACAddresses, id.MACAddresses, macMatches},
	} {
		if len(kind.want) == 0 {
			continue
		}
		got := readableIdentifiers(kind.got...)
		outcome := matchMismatch
		if len(got) == 0 {
			outcome = matchUnreadable
		} else if slices.ContainsFunc(kind.want, func(want string) bool {
			return slices.ContainsFunc(got, func(g string) bool { return kind.same(want, g) })
		}) {
			outcome = matchOK
		}
		results = append(results, MatchResult{Kind: kind.name, Outcome: outcome})
	}
	return results
}

// matchReasons turns the results into the reasons that stop a move.
func matchReasons(results []MatchResult) []AssessReason {
	var reasons []AssessReason
	for _, r := range []struct{ outcome, code, message string }{
		{matchMismatch, reasonConfigMatchMismatch, "This file is not for this computer. No value matches for: "},
		{matchUnreadable, reasonConfigMatchUnreadable, "This computer gives no usable value for: "},
	} {
		var kinds []string
		for _, result := range results {
			if result.Outcome == r.outcome {
				kinds = append(kinds, result.Kind)
			}
		}
		if len(kinds) > 0 {
			reasons = append(reasons, AssessReason{Code: r.code, Message: r.message + strings.Join(kinds, ", ") + "."})
		}
	}
	return reasons
}
