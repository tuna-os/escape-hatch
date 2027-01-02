package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
)

// ── Managed deployment: `assess` and `install --managed` ─────────────────────
// docs/group-policy.md is the admin-facing contract. `assess` is read-only:
// it never writes, arms or reboots. `install --managed` takes every choice
// from the ManagedInstall policy; command-line flags cannot override it.

// Exit codes shared by `assess` and `install --managed`.
const (
	exitManagedOK          = 0  // eligible / armed / rebooting
	exitManagedPolicy      = 10 // blocked by policy
	exitManagedNotEligible = 20 // this computer cannot migrate now
	exitManagedFailed      = 30 // the assessment or the install itself failed
)

// Machine reason codes (exit 20).
const (
	reasonInstallerNotElevated = "installer-not-elevated"
	reasonInstallerAccount     = "installer-account"
	reasonFirmwareNotUEFI      = "firmware-not-uefi"
	reasonNot64Bit             = "not-64-bit"
	reasonBitLockerInProgress  = "bitlocker-in-progress"
	reasonBitLockerUnsupported = "bitlocker-unsupported"
	reasonSecureBootChain      = "secure-boot-chain"
	reasonDiskSpace            = "disk-space"
)

// The default root-disk size of `install` (-disk-size).
const defaultHeadlessDiskSizeGB = 40

// AssessReason is one thing that stops a migration.
type AssessReason struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

// AssessSystem is the SystemInfo subset an administrator needs to read an
// assessment. It names no user and no secret.
type AssessSystem struct {
	OSVersion           string  `json:"osVersion"`
	FreeDiskGB          float64 `json:"freeDiskGB"`
	TotalDiskGB         float64 `json:"totalDiskGB"`
	BitLockerState      string  `json:"bitLockerState"`
	FastStartupOn       bool    `json:"fastStartupOn"`
	IsUEFI              bool    `json:"isUefi"`
	SecureBootOn        bool    `json:"secureBootOn"`
	SecureBootKnown     bool    `json:"secureBootKnown"`
	OnBattery           bool    `json:"onBattery"`
	BatteryKnown        bool    `json:"batteryKnown"`
	PendingReboot       bool    `json:"pendingReboot"`
	PendingRebootReason string  `json:"pendingRebootReason"`
	Hibernated          bool    `json:"hibernated"`
	RAMGB               float64 `json:"ramGB"`
	Is64Bit             bool    `json:"is64Bit"`
}

func assessSystemOf(si SystemInfo) AssessSystem {
	return AssessSystem{
		OSVersion: si.OSVersion, FreeDiskGB: si.FreeDiskGB, TotalDiskGB: si.TotalDiskGB,
		BitLockerState: si.BitLockerState, FastStartupOn: si.FastStartupOn, IsUEFI: si.IsUEFI,
		SecureBootOn: si.SecureBootOn, SecureBootKnown: si.SecureBootKnown,
		OnBattery: si.OnBattery, BatteryKnown: si.BatteryKnown,
		PendingReboot: si.PendingReboot, PendingRebootReason: si.PendingRebootReason,
		Hibernated: si.Hibernated, RAMGB: si.RAMGB, Is64Bit: si.Is64Bit,
	}
}

// AssessReport is the one JSON object `assess --json` prints.
type AssessReport struct {
	SchemaVersion int            `json:"schemaVersion"`
	State         string         `json:"state"` // eligible | blocked
	Image         string         `json:"image"`
	Reasons       []AssessReason `json:"reasons"`
	Policy        ManagedPolicy  `json:"policy"`
	System        AssessSystem   `json:"system"`
	// Plan is set with --config, when the file is valid.
	Plan *ConfigPlan `json:"plan,omitempty"`
}

// ManagedInstallResult is the final JSON object of `install --managed`.
type ManagedInstallResult struct {
	SchemaVersion int    `json:"schemaVersion"`
	State         string `json:"state"` // armed | rebooting | blocked | failed
	ReasonCode    string `json:"reasonCode"`
	Retryable     bool   `json:"retryable"`
	NextAction    string `json:"nextAction"`
}

// managedDeps are the observations and actions both commands use. Tests
// replace them; production reads this computer.
type managedDeps struct {
	policy     func() (ManagedPolicy, error)
	catalog    func() ([]Image, error)
	support    func() SupportPolicy
	systemInfo func() SystemInfo
	account    func() (string, error)
	checkSpace func(context.Context, InstallConfig) error
	// identity reads what a bootstrap config's `match` compares with.
	identity func(context.Context) computerIdentity
	// bundle is the offline image bundle on this computer; nil means none.
	bundle func() *BundleInfo
	// removableRoots lists the removable drives, A to Z, for --discover.
	removableRoots func() ([]string, error)
	stdin          io.Reader
	passwordFile   func(string) (string, error)
	run            func(context.Context, InstallConfig, func(ProgressEvent)) error
	reboot         func() error
}

var headlessManagedDeps = func() managedDeps {
	return managedDeps{
		policy:         managedPolicyReader,
		catalog:        func() ([]Image, error) { return policyCatalogAt(wootcDir()) },
		support:        func() SupportPolicy { return supportPolicyAt(wootcDir()) },
		systemInfo:     headlessSystemInfo,
		account:        installerAccountCheck,
		checkSpace:     checkInstallSpace,
		identity:       readComputerIdentity,
		bundle:         readBundleInfo,
		removableRoots: windowsRemovableRoots,
		stdin:          os.Stdin,
		passwordFile:   readProtectedPasswordFile,
		run: func(ctx context.Context, cfg InstallConfig, emit func(ProgressEvent)) error {
			return newInstallEngine().Run(ctx, cfg, emit)
		},
		reboot: rebootWindows,
	}
}

// machineReasons runs the read-only install preflight: the account gate,
// checkSystem's firmware and BitLocker gates, gateScenario's BitLocker and
// Secure Boot gates, and the free-space check. The image hardware check
// needs the downloaded image, so it runs during the install itself.
func machineReasons(ctx context.Context, d managedDeps, si SystemInfo, cfg InstallConfig) []AssessReason {
	var reasons []AssessReason
	add := func(code, message string) { reasons = append(reasons, AssessReason{Code: code, Message: message}) }
	if code, err := d.account(); err != nil {
		add(code, err.Error())
	}
	if !si.IsUEFI {
		add(reasonFirmwareNotUEFI, "This computer starts Windows in legacy BIOS mode. "+productName()+" needs UEFI.")
	}
	if !si.Is64Bit {
		add(reasonNot64Bit, "This computer does not run 64-bit Windows.")
	}
	switch si.BitLockerState {
	case "encrypting", "decrypting":
		add(reasonBitLockerInProgress, "Windows is still "+si.BitLockerState+" drive C:. Wait for BitLocker to finish.")
	}
	if si.BitLockerOn && !d.support().BitLockerSupported {
		add(reasonBitLockerUnsupported, "BitLocker drive encryption is on. This release cannot migrate an encrypted drive C:.")
	}
	if v := secureBootChainVerdict(si); v.Blocked {
		add(reasonSecureBootChain, v.Message)
	}
	if cfg.ImageRef != "" {
		if err := d.checkSpace(ctx, cfg); err != nil {
			add(reasonDiskSpace, err.Error())
		}
	}
	return reasons
}

// assessImageValue picks what to assess: the --image flag, else the managed
// install image, else the policy default image.
func assessImageValue(flagValue string, m ManagedPolicy) string {
	if v := strings.TrimSpace(flagValue); v != "" {
		return v
	}
	if m.ManagedInstall.Enabled && m.ManagedInstall.Image != "" {
		return m.ManagedInstall.Image
	}
	return m.DefaultImage
}

func headlessAssess(args []string) int {
	return runAssess(args, headlessManagedDeps(), os.Stdout, os.Stderr)
}

func runAssess(args []string, d managedDeps, stdout, stderr io.Writer) int {
	fs := newHeadlessFlagSet("assess", stderr)
	image := fs.String("image", "", "catalog id, Bootables listing or image ref to assess (default: the policy image)")
	asJSON := fs.Bool("json", false, "print one JSON object")
	configPath := fs.String("config", "", "bootstrap config file to validate and plan (docs/bootstrap-config.md)")
	discover := fs.Bool("discover", false, `use \tunaos\bootstrap.json of the one removable drive that has it`)
	if err := fs.Parse(args); err != nil || fs.NArg() != 0 {
		return 2
	}
	// A flag that is set to "" is still set: a script with an empty variable
	// must not pass without a check of its file.
	set := map[string]bool{}
	fs.Visit(func(f *flag.Flag) { set[f.Name] = true })
	if set["config"] && set["image"] {
		fmt.Fprintln(stderr, "assess: -config names the image; remove -image")
		return 2
	}
	if *discover && (set["config"] || set["image"]) {
		fmt.Fprintln(stderr, "assess: -discover finds the config file; remove -config and -image")
		return 2
	}
	var report AssessReport
	var code int
	if *discover {
		path, reason, err := discoverBootstrapConfig(d.removableRoots)
		if err != nil {
			report, code = blockedReport(), exitManagedFailed
			report.Reasons = append(report.Reasons, AssessReason{Code: reason, Message: err.Error()})
		} else {
			report, code = assessBootstrap(context.Background(), d, path)
		}
	} else if set["config"] {
		report, code = assessBootstrap(context.Background(), d, *configPath)
	} else {
		report, code = assess(context.Background(), d, *image, nil)
	}
	if *asJSON {
		writeJSONLine(stdout, report)
	} else {
		fmt.Fprintf(stdout, "%s: %s\n", report.State, report.Image)
		for _, r := range report.Reasons {
			fmt.Fprintf(stdout, "  %s: %s\n", r.Code, r.Message)
		}
		if p := report.Plan; p != nil {
			fmt.Fprintf(stdout, "Plan (nothing was changed): mode %s, image %s, %d GB, user %s on %s, backup %s, %s.\n",
				p.Mode, p.ImageRef, p.DiskSizeGB, p.Username, p.Hostname, p.Backup, p.Interaction)
			for _, m := range p.Match {
				fmt.Fprintf(stdout, "Match %s: %s.\n", m.Kind, m.Outcome)
			}
			if p.SignedBy != "" {
				fmt.Fprintf(stdout, "Required signer: %s. The image signature was not checked.\n", p.SignedBy)
			}
			switch p.Signature {
			case signatureVerified:
				fmt.Fprintln(stdout, "The file is signed: the signature matches the key of the policy.")
			case signatureNoKey:
				fmt.Fprintln(stdout, "The file is not trusted: it has a signature file, but the policy has no usable "+policyBootstrapKey+".")
			default:
				fmt.Fprintln(stdout, "The file is not signed: it has no signature file.")
			}
			fmt.Fprintln(stdout, "install --config can install from it in mode try, or in mode switch-keep without BitLocker, with confirm-each only (unit tests only, unproven on real Windows hardware); switch-replace and unattended are not supported.")
		}
	}
	return code
}

func blockedReport() AssessReport {
	return AssessReport{SchemaVersion: 1, State: "blocked", Reasons: []AssessReason{},
		Policy: parseManagedPolicy(policyKey(), rawPolicyKey{}, false)}
}

// assessBootstrap is `assess --config`. A refused file is a failed
// assessment (30) and has no plan.
func assessBootstrap(ctx context.Context, d managedDeps, path string) (AssessReport, int) {
	data, digest, code, err := readBootstrapConfigBytes(path)
	if err != nil {
		report := blockedReport()
		report.Reasons = append(report.Reasons, AssessReason{Code: code, Message: err.Error()})
		return report, exitManagedFailed
	}
	signature, refusal := verifyBootstrapSignature(data, path, d.policy)
	if refusal == nil {
		var config BootstrapConfig
		if config, code, err = parseBootstrapConfig(data); err != nil {
			refusal = &AssessReason{Code: code, Message: err.Error()}
		} else {
			report, exit := assess(ctx, d, config.Image, &config)
			if p := report.Plan; p != nil {
				p.ConfigSHA256 = digest
				p.Signature, p.Signed = signature, signature == signatureVerified
				// An unsigned file never runs without a confirmation.
				if !p.Signed {
					p.Interaction = "confirm-each"
				}
			}
			return report, exit
		}
	}
	report := blockedReport()
	report.Reasons = append(report.Reasons, *refusal)
	return report, exitManagedFailed
}

// assess returns the report and its exit code. Precedence: a failed
// assessment (30), then policy (10), then this computer (20). With a
// bootstrap config, the policy still wins over the file.
func assess(ctx context.Context, d managedDeps, imageFlag string, config *BootstrapConfig) (AssessReport, int) {
	report := blockedReport()
	m, err := d.policy()
	if err != nil {
		report.Reasons = append(report.Reasons, AssessReason{Code: reasonPolicyUnreadable, Message: err.Error()})
		return report, exitManagedFailed
	}
	report.Policy = m
	report.Image = assessImageValue(imageFlag, m)
	si := d.systemInfo()
	report.System = assessSystemOf(si)

	cfg := InstallConfig{DiskSizeGB: defaultHeadlessDiskSizeGB}
	if m.DiskSizeGB != 0 {
		cfg.DiskSizeGB = m.DiskSizeGB
	}
	diskFixed := m.DiskSizeGB != 0
	var policyReasons []AssessReason
	if config != nil && config.DiskSizeGB != 0 {
		if diskFixed && config.DiskSizeGB != m.DiskSizeGB {
			policyReasons = append(policyReasons, AssessReason{Code: reasonPolicyDiskSize,
				Message: fmt.Sprintf("Your organization sets the Linux disk size to %d GB.", m.DiskSizeGB)})
		} else {
			cfg.DiskSizeGB, diskFixed = config.DiskSizeGB, true
		}
	}
	if m.DisableMigrate {
		policyReasons = append(policyReasons, AssessReason{Code: reasonPolicyMigrateDisabled, Message: migrateDisabledRefusal().Error()})
	}
	if report.Image != "" {
		catalog, err := d.catalog()
		if err != nil {
			report.Reasons = append(report.Reasons, AssessReason{Code: "catalog-unreadable", Message: err.Error()})
			return report, exitManagedFailed
		}
		img, ok := resolvePolicyImage(report.Image, catalog)
		if !ok {
			code := "image-unknown"
			if config != nil {
				code = reasonConfigImageInvalid
			}
			report.Reasons = append(report.Reasons, AssessReason{Code: code,
				Message: fmt.Sprintf("%q is not a catalog id, a listing in the catalog or an image reference.", report.Image)})
			return report, exitManagedFailed
		}
		cfg.ImageRef = img.ImageRef
		if !diskFixed && cfg.DiskSizeGB < img.MinDiskGiB {
			cfg.DiskSizeGB = img.MinDiskGiB
		}
		if !m.allowsRef(img.ImageRef, catalog) {
			policyReasons = append(policyReasons, AssessReason{Code: reasonPolicyImageNotAllowed,
				Message: "Your organization does not allow this image."})
		}
	}
	machine := machineReasons(ctx, d, si, cfg)
	if config != nil {
		hostname := config.Account.Hostname
		if hostname == "" {
			hostname = suggestHostname("")
		}
		report.Plan = &ConfigPlan{Mode: config.Mode, Interaction: config.Interaction, Backup: config.Backup,
			ImageRef: cfg.ImageRef, DiskSizeGB: cfg.DiskSizeGB,
			Username: config.Account.Username, Hostname: hostname}
		cfg.SignedBy = config.SignedBy
		signed, refusal := bootstrapImageGates(cfg,
			imageSources{catalog: d.catalog, bundle: d.bundle, managed: d.policy}, d.support())
		report.Plan.SignedBy = signed.SignedBy
		if refusal != nil {
			machine = append(machine, *refusal)
		}
		if config.Mode == modeSwitchKeep && si.BitLockerOn && !hasReason(machine, reasonBitLockerUnsupported) {
			machine = append(machine, AssessReason{Code: reasonBitLockerUnsupported,
				Message: "BitLocker drive encryption is on. This release cannot keep Windows and add Linux on an encrypted drive C:."})
		}
		if config.Mode == modeSwitchReplace {
			machine = append(machine, AssessReason{Code: reasonConfigModeUnavailable,
				Message: "This release cannot replace Windows from a config file."})
		}
		if config.Match != nil {
			report.Plan.Match = evaluateMatch(*config.Match, d.identity(ctx))
			machine = append(machine, matchReasons(report.Plan.Match)...)
		}
		// A hostname or a MAC address is never the only identity.
		if config.SchemaVersion == 2 && config.Interaction == "unattended" &&
			(config.Match == nil || len(config.Match.SerialNumbers) == 0 && len(config.Match.AssetTags) == 0) {
			machine = append(machine, AssessReason{Code: reasonConfigMatchRequired,
				Message: "An unattended file must match the computer by serialNumbers or assetTags."})
		}
	}
	report.Reasons = append(append(report.Reasons, policyReasons...), machine...)
	switch {
	case len(policyReasons) > 0:
		return report, exitManagedPolicy
	case len(machine) > 0:
		return report, exitManagedNotEligible
	}
	report.State = "eligible"
	return report, exitManagedOK
}

func hasReason(reasons []AssessReason, code string) bool {
	for _, r := range reasons {
		if r.Code == code {
			return true
		}
	}
	return false
}

// nextActionFor tells an administrator what to do about a reason code.
func nextActionFor(code string) string {
	switch code {
	case reasonInstallerAccount, reasonInstallerNotElevated:
		return "Run the command in the signed-in user's session with administrator rights, for example as a " +
			"scheduled task at logon with highest privileges, or a ConfigMgr or RMM job that runs as the logged-on " +
			"user, elevated. The engine refuses SYSTEM and every other account."
	case reasonPolicyMigrateDisabled:
		return "Clear the DisableMigrate policy to allow migration on this computer."
	case reasonPolicyImageNotAllowed:
		return "Add the image to the AllowedImages policy, or choose an allowed image."
	case reasonPolicyDiskSize:
		return "Remove the disk size from the command; the DiskSizeGB policy sets it."
	case reasonPolicyUnreadable:
		return "Check that the policy key can be read, then run the command again."
	case "policy-managed-install-off":
		return "Turn on the ManagedInstall policy (Enabled = 1)."
	case "policy-password-missing":
		return "Set ManagedInstall PasswordFile, or pass the password with --password-stdin."
	case "policy-password-file-refused":
		return "Store the password file where only SYSTEM and Administrators can read it, owned by one of them."
	case "policy-flag-override", "password-flag-refused":
		return "Run `install --managed` with only --password-stdin and --json; the policy sets everything else."
	case reasonDiskSpace:
		return "Free up space on drive C:, or lower the DiskSizeGB policy, then run the command again."
	case "install-failed":
		return "Run the status command, then the recover command, and read the install log before you try again."
	case "reboot-failed":
		return "Restart the computer to start the migration."
	}
	if strings.HasPrefix(code, "policy-managed-") {
		return "Correct the ManagedInstall policy values, then run the command again."
	}
	return "Fix the reported problem on this computer, then run the command again."
}

type managedInstallFlags struct {
	passwordStdin bool
	json          bool
	explicit      []string // every other flag the caller set
}

func blockedResult(code string) ManagedInstallResult {
	return ManagedInstallResult{SchemaVersion: 1, State: "blocked", ReasonCode: code, NextAction: nextActionFor(code)}
}

// managedInstall runs `install --managed`. The result is printed by the
// caller; out receives progress.
func managedInstall(ctx context.Context, d managedDeps, flags managedInstallFlags, out io.Writer) (ManagedInstallResult, int, string) {
	for _, name := range flags.explicit {
		if name == "password" {
			return blockedResult("password-flag-refused"), exitManagedPolicy,
				"--password cannot be used with --managed: a password on the command line is visible to other processes"
		}
	}
	if len(flags.explicit) > 0 {
		return blockedResult("policy-flag-override"), exitManagedPolicy,
			"the ManagedInstall policy sets " + strings.Join(flags.explicit, ", ") + "; remove the flag"
	}
	m, err := d.policy()
	if err != nil {
		r := blockedResult(reasonPolicyUnreadable)
		r.State, r.Retryable = "failed", true
		return r, exitManagedFailed, err.Error()
	}
	mi := m.ManagedInstall
	if !mi.Enabled {
		return blockedResult("policy-managed-install-off"), exitManagedPolicy, "the ManagedInstall policy is not turned on"
	}
	if m.DisableMigrate {
		return blockedResult(reasonPolicyMigrateDisabled), exitManagedPolicy, migrateDisabledRefusal().Error()
	}
	if mi.Image == "" {
		return blockedResult("policy-managed-image-missing"), exitManagedPolicy, "the ManagedInstall policy names no image"
	}
	catalog, err := d.catalog()
	if err != nil {
		r := blockedResult("catalog-unreadable")
		r.State, r.Retryable = "failed", true
		return r, exitManagedFailed, err.Error()
	}
	img, ok := resolvePolicyImage(mi.Image, catalog)
	if !ok {
		return blockedResult("policy-managed-image-unknown"), exitManagedPolicy,
			fmt.Sprintf("ManagedInstall Image %q is not a catalog id, a listing in the catalog or an image reference", mi.Image)
	}
	if !m.allowsRef(img.ImageRef, catalog) {
		return blockedResult(reasonPolicyImageNotAllowed), exitManagedPolicy, "the AllowedImages policy does not allow the ManagedInstall image"
	}
	if !validLinuxUsername(mi.Username) {
		return blockedResult("policy-managed-username-invalid"), exitManagedPolicy,
			"ManagedInstall Username must be " + linuxUsernameRule
	}
	hostname := mi.Hostname
	if hostname == "" {
		hostname = suggestHostname("")
	}
	if sanitizeHostname(hostname) != hostname {
		return blockedResult("policy-managed-hostname-invalid"), exitManagedPolicy,
			"ManagedInstall Hostname must be a Linux host name: lowercase letters, digits and -"
	}
	cfg := InstallConfig{ImageRef: img.ImageRef, Username: mi.Username, Hostname: hostname,
		DiskSizeGB: defaultHeadlessDiskSizeGB, Bootloader: "auto", Encryption: "none", Flatpaks: []string{}}
	if m.DiskSizeGB != 0 {
		cfg.DiskSizeGB = m.DiskSizeGB
	} else if cfg.DiskSizeGB < img.MinDiskGiB {
		// The image needs more than the default; a policy size is checked
		// by checkSpace, never changed.
		cfg.DiskSizeGB = img.MinDiskGiB
	}
	switch {
	case flags.passwordStdin:
		line, err := bufio.NewReader(io.LimitReader(d.stdin, maxPasswordFileBytes+1)).ReadString('\n')
		if err != nil && !errors.Is(err, io.EOF) {
			r := blockedResult("password-stdin-unreadable")
			r.State = "failed"
			return r, exitManagedFailed, err.Error()
		}
		if cfg.Password, err = firstPasswordLine([]byte(line)); err != nil {
			return blockedResult("policy-password-missing"), exitManagedPolicy, "standard input held no password: " + err.Error()
		}
	case mi.PasswordFile != "":
		if cfg.Password, err = d.passwordFile(mi.PasswordFile); err != nil {
			return blockedResult("policy-password-file-refused"), exitManagedPolicy, err.Error()
		}
	default:
		return blockedResult("policy-password-missing"), exitManagedPolicy, "no password: set ManagedInstall PasswordFile or use --password-stdin"
	}

	if reasons := machineReasons(ctx, d, d.systemInfo(), cfg); len(reasons) > 0 {
		r := blockedResult(reasons[0].Code)
		r.Retryable = true
		return r, exitManagedNotEligible, reasons[0].Message
	}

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
		code := "install-failed"
		if errors.Is(err, context.Canceled) {
			code = "install-cancelled"
		}
		return ManagedInstallResult{SchemaVersion: 1, State: "failed", ReasonCode: code, NextAction: nextActionFor("install-failed")},
			exitManagedFailed, err.Error()
	}
	if mi.RebootPolicy == "now" {
		if err := d.reboot(); err != nil {
			return ManagedInstallResult{SchemaVersion: 1, State: "failed", ReasonCode: "reboot-failed", Retryable: true,
				NextAction: nextActionFor("reboot-failed")}, exitManagedFailed, err.Error()
		}
		return ManagedInstallResult{SchemaVersion: 1, State: "rebooting", NextAction: "None: the computer restarts into the migration."},
			exitManagedOK, ""
	}
	return ManagedInstallResult{SchemaVersion: 1, State: "armed", NextAction: "Restart the computer to start the migration."},
		exitManagedOK, ""
}

// runManagedInstall prints the result: one JSON object on stdout with
// --json (progress then goes to stderr), else plain lines.
func runManagedInstall(d managedDeps, flags managedInstallFlags, stdout, stderr io.Writer) int {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	progress := stdout
	if flags.json {
		progress = stderr
	}
	result, code, detail := managedInstall(ctx, d, flags, progress)
	if detail != "" {
		fmt.Fprintf(stderr, "install: %s\n", detail)
	}
	if flags.json {
		writeJSONLine(stdout, result)
	} else {
		fmt.Fprintf(stdout, "%s %s\n%s\n", result.State, result.ReasonCode, result.NextAction)
	}
	return code
}

func writeJSONLine(w io.Writer, v any) {
	data, err := json.Marshal(v)
	if err != nil {
		data = []byte(`{"schemaVersion":1,"state":"failed","reasonCode":"encode"}`)
	}
	fmt.Fprintln(w, string(data))
}

// ── Password file ────────────────────────────────────────────────────────────

// maxPasswordFileBytes bounds a password file or standard-input line.
const maxPasswordFileBytes = 4096

// firstPasswordLine is the password: the first line, without a UTF-8 BOM or
// line ending. The rest of the file is ignored.
func firstPasswordLine(data []byte) (string, error) {
	if len(data) > maxPasswordFileBytes {
		return "", fmt.Errorf("the password is longer than %d bytes", maxPasswordFileBytes)
	}
	data = bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf})
	if i := bytes.IndexByte(data, '\n'); i >= 0 {
		data = data[:i]
	}
	line := strings.TrimSuffix(string(data), "\r")
	if line == "" {
		return "", fmt.Errorf("the password is empty")
	}
	return line, nil
}

// passwordFileACE is one DACL entry of a password file, as Windows reports
// it. Type is the ACE type byte; SID is empty for an unsupported type.
type passwordFileACE struct {
	Type        uint8
	InheritOnly bool
	Mask        uint32
	SID         string
}

const (
	sidLocalSystem    = "S-1-5-18"
	sidAdministrators = "S-1-5-32-544"
	sidOwnerRights    = "S-1-3-4"
	aceTypeAllowed    = 0
	aceTypeDenied     = 1
	// Rights that let a principal read the file or grant itself that:
	// FILE_READ_DATA, GENERIC_ALL, GENERIC_READ, WRITE_DAC and WRITE_OWNER.
	passwordReadMask = 0x1 | 0x10000000 | 0x80000000 | 0x40000 | 0x80000
)

// checkPasswordFileACL accepts a password file only when SYSTEM or
// Administrators owns it and no other principal holds a right to read it.
// Deny entries are skipped rather than trusted, and an unknown entry type
// fails closed. A missing DACL grants everyone access.
func checkPasswordFileACL(owner string, daclPresent bool, aces []passwordFileACE) error {
	trusted := func(sid string) bool { return sid == sidLocalSystem || sid == sidAdministrators }
	if !trusted(owner) {
		return fmt.Errorf("the password file must be owned by SYSTEM or Administrators, not %s", owner)
	}
	if !daclPresent {
		return fmt.Errorf("the password file has no access list, so every user can read it")
	}
	for _, ace := range aces {
		if ace.InheritOnly {
			continue // applies to children only; a file has none
		}
		switch ace.Type {
		case aceTypeDenied:
			continue
		case aceTypeAllowed:
			// OWNER RIGHTS stands for the owner, which is trusted here.
			if ace.Mask&passwordReadMask != 0 && !trusted(ace.SID) && ace.SID != sidOwnerRights {
				return fmt.Errorf("%s can read the password file; allow only SYSTEM and Administrators", ace.SID)
			}
		default:
			return fmt.Errorf("the password file's access list has an entry this check does not support (type %d)", ace.Type)
		}
	}
	return nil
}
