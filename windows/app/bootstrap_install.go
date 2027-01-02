package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
)

// ── install --config ─────────────────────────────────────────────────────────
// ADR 0005 delivery items 3 and 4: a bootstrap config for mode "try" or
// "switch-keep" with the "confirm-each" interaction, on a running Windows
// without BitLocker. The same gates as `assess --config` run first;
// switch-replace, confirm-once and unattended are refused. The person confirms at the keyboard and types the
// Linux password; the file never holds one.

const (
	reasonConfigInteractionUnavailable = "config-interaction-unavailable"
	reasonConfirmationDeclined         = "confirmation-declined"
	reasonPasswordMissing              = "password-missing"

	exitConfirmationDeclined = 1
)

// configBlockedResult is blockedResult with a nextAction that fits
// `install --config`: the managed texts would send the caller to another
// command, or to a flag that --config refuses.
func configBlockedResult(code string) ManagedInstallResult {
	r := blockedResult(code)
	switch code {
	case "policy-flag-override", "password-flag-refused":
		r.NextAction = "Run `install --config FILE` with only --no-reboot and --json; the file sets everything else, and the installer asks for the password."
	case reasonPolicyDiskSize:
		r.NextAction = "Set diskSizeGB in the config file to the value of the DiskSizeGB policy, or remove it."
	case reasonConfigNotFound:
		r.NextAction = `Put the file at \tunaos\bootstrap.json on a removable drive, or pass it with --config FILE.`
	case reasonConfigMultipleFound:
		r.NextAction = `Remove every removable drive but the one with \tunaos\bootstrap.json, or pass the file with --config FILE.`
	case reasonConfigModeUnavailable:
		r.NextAction = "Use mode try or switch-keep in the config file; `install --config` supports no other mode."
	case reasonConfigInteractionUnavailable:
		r.NextAction = "Run `install --config` at the keyboard of a person, with a file whose interaction is confirm-each."
	case reasonConfirmationDeclined:
		r.NextAction = "Run the command again and type yes to confirm; nothing was changed."
	case reasonPasswordMissing:
		r.NextAction = "Run the command again and type a password for the new Linux user."
	case "policy-password-missing", "policy-password-file-refused":
		r.NextAction = "Fix the reported problem on this computer, then run the command again."
	default:
		if strings.HasPrefix(code, "policy-managed-") {
			r.NextAction = "Fix the reported problem on this computer, then run the command again."
		}
	}
	return r
}

type installConfigOptions struct {
	path     string
	discover bool // find the file on a removable drive instead of path
	noReboot bool
	json     bool
}

// refuseConfigFlags stops `install --config` before the file is read when a
// flag other than -config, -no-reboot or -json is set. The file holds every
// choice, and a password never comes from the command line.
func refuseConfigFlags(set map[string]bool, asJSON bool, stdout, stderr io.Writer) (int, bool) {
	var code, detail string
	switch {
	case set["password"] || set["password-stdin"]:
		code, detail = "password-flag-refused", "-config takes no password on the command line; the installer asks for it"
	default:
		var others []string
		for _, name := range []string{"managed", "image", "username", "hostname", "disk-size", "signed-by", "signed-by-key",
			"key-sha256", "switch-keep", "bootloader", "flatpaks", "fault-inject"} {
			if set[name] {
				others = append(others, "-"+name)
			}
		}
		if len(others) == 0 {
			return 0, false
		}
		code, detail = "policy-flag-override", "the config file sets "+strings.Join(others, ", ")+"; remove the flag"
	}
	fmt.Fprintf(stderr, "install: %s\n", detail)
	if asJSON {
		writeJSONLine(stdout, configBlockedResult(code))
	}
	return 2, true
}

func runInstallConfig(d managedDeps, opts installConfigOptions, stdout, stderr io.Writer) int {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	// With -json, stdout holds only the result object.
	talk := stdout
	if opts.json {
		talk = stderr
	}
	result, code, detail := installConfig(ctx, d, opts, talk)
	if detail != "" {
		fmt.Fprintf(stderr, "install: %s\n", detail)
	}
	if opts.json {
		writeJSONLine(stdout, result)
	} else if code == exitManagedOK {
		fmt.Fprintf(stdout, "%s\n%s\n", result.State, result.NextAction)
	}
	return code
}

func installConfig(ctx context.Context, d managedDeps, opts installConfigOptions, out io.Writer) (ManagedInstallResult, int, string) {
	path := opts.path
	if opts.discover {
		found, reason, err := discoverBootstrapConfig(d.removableRoots)
		if err != nil {
			r := configBlockedResult(reason)
			r.State = "failed"
			return r, exitManagedFailed, err.Error()
		}
		path = found
	}
	report, code := assessBootstrap(ctx, d, path)
	if code != exitManagedOK {
		reason := AssessReason{Code: "assessment-failed", Message: "the assessment did not pass"}
		if len(report.Reasons) > 0 {
			reason = report.Reasons[0]
		}
		r := configBlockedResult(reason.Code)
		if code == exitManagedFailed {
			r.State = "failed"
		}
		return r, code, reason.Message
	}
	plan := report.Plan
	if plan == nil {
		return ManagedInstallResult{SchemaVersion: 1, State: "failed", ReasonCode: "assessment-failed"}, exitManagedFailed, "the assessment made no plan"
	}
	if plan.Mode != modeTry && plan.Mode != modeSwitchKeep {
		return configBlockedResult(reasonConfigModeUnavailable), exitManagedNotEligible,
			"This release installs from a config file only in mode try or switch-keep."
	}
	if plan.Interaction != "confirm-each" {
		return configBlockedResult(reasonConfigInteractionUnavailable), exitManagedNotEligible,
			"This release installs from a config file only with confirm-each, and a person at the keyboard."
	}

	printConfigPlan(out, plan)
	in := bufio.NewReader(io.LimitReader(d.stdin, maxPasswordFileBytes*4))
	question := "Install " + productName() + " in try mode on this computer? Type yes to continue: "
	if plan.Mode == modeSwitchKeep {
		question = "Install " + productName() + " and make it the default start after its first good boot? " +
			"Windows stays on this computer. Type yes to continue: "
	}
	if !confirmed(in, out, question) {
		return configBlockedResult(reasonConfirmationDeclined), exitConfirmationDeclined, "nothing was confirmed; nothing was changed"
	}
	if plan.Backup == "required" &&
		!confirmed(in, out, "The file requires a backup of your files. Have you made one? Type yes to continue: ") {
		return configBlockedResult(reasonConfirmationDeclined), exitConfirmationDeclined, "the backup was not confirmed; nothing was changed"
	}
	password, err := readConfigPassword(d.stdin, in, out)
	if err != nil {
		return configBlockedResult(reasonPasswordMissing), exitManagedPolicy, err.Error()
	}

	cfg := InstallConfig{ImageRef: plan.ImageRef, SignedBy: plan.SignedBy, DiskSizeGB: plan.DiskSizeGB,
		Username: plan.Username, Hostname: plan.Hostname, Password: password,
		SwitchKeep: plan.Mode == modeSwitchKeep, ReplaceWindows: false, Bootloader: "auto", Encryption: "none", Flatpaks: []string{}}
	newLine := newProgressLine()
	err = d.run(ctx, cfg, func(e ProgressEvent) {
		if e.Error != "" {
			fmt.Fprintf(out, "[%3.0f%%] ERROR %s: %s\n", e.Percent, e.Step, e.Error)
			return
		}
		if newLine(e) {
			fmt.Fprintf(out, "[%3.0f%%] %s\n", e.Percent, e.Message)
		}
	})
	if err != nil {
		reason := "install-failed"
		if errors.Is(err, context.Canceled) {
			reason = "install-cancelled"
		}
		return ManagedInstallResult{SchemaVersion: 1, State: "failed", ReasonCode: reason, NextAction: nextActionFor("install-failed")},
			exitManagedFailed, err.Error()
	}
	armed := ManagedInstallResult{SchemaVersion: 1, State: "armed", NextAction: "Restart the computer to start the migration."}
	if opts.noReboot || !confirmed(in, out, "Restart this computer now to start the migration? Type yes to continue: ") {
		return armed, exitManagedOK, ""
	}
	if err := d.reboot(); err != nil {
		return ManagedInstallResult{SchemaVersion: 1, State: "failed", ReasonCode: "reboot-failed", Retryable: true,
			NextAction: nextActionFor("reboot-failed")}, exitManagedFailed, err.Error()
	}
	return ManagedInstallResult{SchemaVersion: 1, State: "rebooting", NextAction: "None: the computer restarts into the migration."},
		exitManagedOK, ""
}

func printConfigPlan(out io.Writer, p *ConfigPlan) {
	fmt.Fprintf(out, "Plan: mode %s, image %s, %d GB, user %s on %s, backup %s.\n",
		p.Mode, p.ImageRef, p.DiskSizeGB, p.Username, p.Hostname, p.Backup)
	if p.SignedBy != "" {
		fmt.Fprintf(out, "Required signer: %s.\n", p.SignedBy)
	}
	switch p.Signature {
	case signatureVerified:
		fmt.Fprintln(out, "The file is signed: the signature matches the key of the policy.")
	case signatureNoKey:
		fmt.Fprintln(out, "The file is not trusted: it has a signature file, but the policy has no usable key.")
	default:
		fmt.Fprintln(out, "The file is not signed: it has no signature file.")
	}
	for _, m := range p.Match {
		fmt.Fprintf(out, "Match %s: %s.\n", m.Kind, m.Outcome)
	}
}

// confirmed asks one question and is true only for an explicit yes. End of
// input and any other answer decline.
func confirmed(in *bufio.Reader, out io.Writer, question string) bool {
	fmt.Fprint(out, question)
	line, _ := in.ReadString('\n')
	answer := strings.ToLower(strings.TrimSpace(line))
	return answer == "yes" || answer == "y"
}

// readConfigPassword asks for the Linux password. A console does not echo it.
func readConfigPassword(source io.Reader, in *bufio.Reader, out io.Writer) (string, error) {
	restore, err := disableConsoleEcho(source)
	if err != nil {
		return "", err
	}
	defer restore()
	fmt.Fprint(out, "Password for the new Linux user: ")
	line, err := in.ReadString('\n')
	fmt.Fprintln(out)
	if err != nil && !errors.Is(err, io.EOF) {
		return "", fmt.Errorf("the password could not be read: %w", err)
	}
	password, perr := firstPasswordLine([]byte(line))
	if perr != nil {
		return "", fmt.Errorf("no password was given: %w", perr)
	}
	return password, nil
}
