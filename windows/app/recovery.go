package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// ── Recovery Guard (§2, Borrowed from Libertix) ─────────────────────────────
// The recovery guard ensures that when Windows restarts after an armed install,
// wootc explains what happened, guarantees Windows remains unharmed, and provides
// actionable choices (Try again, Remove, Repair boot).
//
// Stored files under C:\wootc\install\:
//   - armed.json: BCD GUID, ESP partition GUID, staged ESP files & hashes,
//     prior power state, storage drive, image ref, timestamp, and exe hash.
//   - deployer-started.json: written by deploy.sh upon mounting NTFS.
//   - recovery-verdict.json: atomic verdict evaluated by recover --startup.

const (
	VerdictNeverBooted = "one-shot-never-booted"
	VerdictInterrupted = "interrupted"
	VerdictFailed      = "failed"
	VerdictDeployed    = "deployed"
	VerdictHealthy     = "healthy"
)

// PriorPowerState records hibernation and Fast Startup states before install.
type PriorPowerState struct {
	HibernateEnabled string `json:"hibernateEnabled,omitempty"`
	HiberbootEnabled string `json:"hiberbootEnabled,omitempty"`
}

// ArmedState is persisted at C:\wootc\install\armed.json when configureBCD runs.
type ArmedState struct {
	BcdGuid          string            `json:"bcdGuid"`
	EspPartitionGuid string            `json:"espPartitionGuid,omitempty"`
	EspFiles         []string          `json:"espFiles"`
	EspFileHashes    map[string]string `json:"espFileHashes,omitempty"`
	PriorPowerState  PriorPowerState   `json:"priorPowerState,omitempty"`
	StorageDrive     string            `json:"storageDrive"`
	ImageRef         string            `json:"imageRef"`
	Bootloader       string            `json:"bootloader,omitempty"`
	Timestamp        string            `json:"timestamp"`
	ExeHash          string            `json:"exeHash"`
	// ShellPath and ShellHash name the installed app that did the install
	// (#276). The logon task opens it when Continue is offered. A headless
	// install leaves them empty.
	ShellPath string `json:"shellPath,omitempty"`
	ShellHash string `json:"shellHash,omitempty"`
	// PersonSID is the standard account the install was for, when an
	// administrator elevated the engine for it. Empty when the
	// installing account was itself the administrator.
	PersonSID string `json:"personSid,omitempty"`
	// BootParams are the install choices that Repair boot must put back on
	// the deployer's command line (#613). Nil in a record written before
	// they were kept: repair then refuses, because it cannot know whether
	// encryption or a signed image was chosen.
	BootParams *ArmedBootParams `json:"bootParams,omitempty"`
}

// ArmedBootParams holds only non-secret choices. NEVER add LuksPassphrase,
// Password or Username here: they travel in the ACL-restricted vault.json.
type ArmedBootParams struct {
	Encryption string `json:"encryption"`
	Hostname   string `json:"hostname"`
	ComposeFS  bool   `json:"composeFs"`
	// The signer fields, not a flag: requireBundleCmdline derives
	// wootc.require_bundle=1 from them.
	SignedBy    string `json:"signedBy,omitempty"`
	SignedByKey string `json:"signedByKey,omitempty"`
	KeySHA256   string `json:"keySha256,omitempty"`
	SwitchKeep  bool   `json:"switchKeep,omitempty"`
	// RequireBundle is InstallConfig.requireBundle: a checked image of the
	// installer's catalog has no signer fields here.
	RequireBundle bool `json:"requireBundle,omitempty"`
}

// RecoveryVerdict is persisted at C:\wootc\install\recovery-verdict.json.
type RecoveryVerdict struct {
	PhaseID     string   `json:"phaseId,omitempty"`
	Verdict     string   `json:"verdict"`
	Phase       string   `json:"phase,omitempty"`
	Title       string   `json:"title"`
	Message     string   `json:"message"`
	Details     string   `json:"details,omitempty"`
	LogTail     []string `json:"logTail,omitempty"`
	Untouched   bool     `json:"untouched"`
	CanTryAgain bool     `json:"canTryAgain"`
	CanRemove   bool     `json:"canRemove"`
	CanRepair   bool     `json:"canRepairBoot"`
	// CanContinue: Windows started before the installed system recorded
	// its first boot, and one more one-shot into it is allowed (#270).
	CanContinue bool `json:"canContinue,omitempty"`
	// keyRequestPending: Continue leads to the blue screen next. It is not
	// part of the verdict file; logonStatusFor copies it.
	keyRequestPending bool
	Timestamp         string `json:"timestamp"`
}

// armedBootParams returns the boot choices of cfg that armed.json keeps.
func armedBootParams(cfg InstallConfig) *ArmedBootParams {
	p := &ArmedBootParams{
		Encryption:  cfg.Encryption,
		Hostname:    cfg.Hostname,
		ComposeFS:   cfg.ComposeFS,
		SignedBy:    cfg.SignedBy,
		SignedByKey: cfg.SignedByKey,
		KeySHA256:   cfg.KeySHA256,
		SwitchKeep:  cfg.SwitchKeep,

		RequireBundle: cfg.requireBundle,
	}
	if p.Encryption == "" {
		p.Encryption = "none"
	}
	return p
}

// repairConfigFromArmed rebuilds the config that Repair boot stages from. It
// refuses a record that does not prove the original choices: a guessed default
// could install Linux without the encryption or the signed image the person
// chose (#613).
func repairConfigFromArmed(armed ArmedState) (InstallConfig, error) {
	refuse := func(why string) (InstallConfig, error) {
		return InstallConfig{}, fmt.Errorf("%s, so the boot files cannot be repaired safely. Nothing was changed. "+
			"You can keep Windows only, or remove this installation and start it again", why)
	}
	p := armed.BootParams
	if p == nil {
		return refuse("the original install choices, such as disk encryption, were not recorded")
	}
	switch p.Encryption {
	case "none", "luks-passphrase", "tpm2-luks":
	default:
		return refuse(fmt.Sprintf("the recorded disk encryption choice %q is not known", p.Encryption))
	}
	if _, _, _, err := registryRef(armed.ImageRef); err != nil || !bootArgumentSafe(armed.ImageRef) {
		return refuse(fmt.Sprintf("the recorded system image %q is not valid", armed.ImageRef))
	}
	if !bootArgumentSafe(p.Hostname) {
		return refuse(fmt.Sprintf("the recorded computer name %q is not valid", p.Hostname))
	}
	cfg := InstallConfig{
		ImageRef:     armed.ImageRef,
		StorageDrive: armed.StorageDrive,
		Bootloader:   armed.Bootloader,
		Encryption:   p.Encryption,
		Hostname:     p.Hostname,
		ComposeFS:    p.ComposeFS,
		SignedBy:     p.SignedBy,
		SignedByKey:  p.SignedByKey,
		KeySHA256:    p.KeySHA256,
		SwitchKeep:   p.SwitchKeep,

		requireBundle: p.RequireBundle,
	}
	if cfg.Bootloader == "" {
		cfg.Bootloader = "auto"
	}
	if cfg.SignedBy != "" || cfg.SignedByKey != "" || cfg.KeySHA256 != "" {
		if _, ok := cfg.customImageSigner().repository(); !ok {
			return refuse("the recorded signer of the system image is not valid")
		}
	}
	return cfg, nil
}

// bootArgumentSafe reports whether s stays one kernel argument in the GRUB
// menu and the loader entry. It is wider than sanitizeHostname on purpose: the
// install accepts names, such as upper-case ones, that sanitizeHostname changes.
func bootArgumentSafe(s string) bool {
	return !strings.ContainsFunc(s, func(r rune) bool {
		return r <= ' ' || r > '~' || strings.ContainsRune("\"'\\$;&|<>{}#", r)
	})
}

func armedPath() string {
	return filepath.Join(wootcDir(), "install", "armed.json")
}

func verdictPath() string {
	return filepath.Join(wootcDir(), "install", "recovery-verdict.json")
}

func deployerStartedPath() string {
	return filepath.Join(wootcDir(), "install", "deployer-started.json")
}

// vaultPathIn is the credential file that the deployer reads. Windows keeps
// only the hash of the account password, so nothing can make it again after the
// install.
func vaultPathIn(root string) string {
	return filepath.Join(root, "install", "vault.json")
}

// vaultGoneAdvice tells the person what is left to do without the vault.
const vaultGoneAdvice = "The account details for Linux are no longer on this PC, so this attempt cannot run again. Remove the installation, then install again."

// retryBlockedAdvice tells the person why Try again is not offered (#716).
const retryBlockedAdvice = "The files that start the Linux installer could not be put back, so Try again cannot work. Repair the startup entry, or remove the installation."

func vaultMissingIn(root string) bool {
	_, err := os.Lstat(vaultPathIn(root))
	return os.IsNotExist(err)
}

// retryCredentialsAvailable refuses to arm the deployer again when the
// account it must create is gone (#612). A deployed system has its account
// already, and its boot entry starts that system, not the deployer.
func retryCredentialsAvailable(root string, ls LifecycleState) error {
	if installFinished(ls) || !vaultMissingIn(root) {
		return nil
	}
	return fmt.Errorf("the account details for Linux (vault.json) are no longer on this PC, so this attempt cannot run again; remove the installation, then install again")
}

// installFinished reports a deploy that ended well: the boot entry starts the
// installed system, and the deployer has shredded the vault.
func installFinished(ls LifecycleState) bool {
	return ls.State == StateDeployed || ls.State == StateHealthy
}

// tryAgainIn decides what Try again does with the install under root. A
// finished install is started as Continue starts it, and its record stays: a
// reset to "armed" would lose the reason why the vault is gone. Any other
// attempt arms the deployer again, and only while the vault is there. This is
// checked here too, because a verdict from an older version may offer it.
func tryAgainIn(root string, startInstalled, armDeployer func() error) error {
	ls, _ := readStateFrom(filepath.Join(root, "state.json"))
	if installFinished(ls) {
		return startInstalled()
	}
	if err := retryCredentialsAvailable(root, ls); err != nil {
		return err
	}
	if ls.RetryBlocked {
		return fmt.Errorf("the files that start the Linux installer could not be put back on the EFI partition, so this attempt cannot run again; repair the startup entry, or remove the installation")
	}
	return armDeployer()
}

// resetForRetryIn forgets the last attempt once the deployer is armed again.
// Never call it for a finished install (tryAgainIn, planBootRepair).
func resetForRetryIn(root string) {
	writeStateAt(filepath.Join(root, "state.json"), StateArmed, "", "")
	clearFirstBootResumesIn(root)
	_ = os.Remove(filepath.Join(root, "install", "deployer-started.json"))
	_ = os.Remove(filepath.Join(root, "install", "recovery-verdict.json"))
}

// retireHealthyInstallIn ends recovery for an install that Linux reported
// healthy. The deployer shreds the vault, but a power loss just before that
// leaves it. The next start cleans up only while armed.json and the startup
// task exist, so both stay until the scrub has succeeded. The tasks go before
// the records: a task without its record could run an old binary.
//
// The same power loss can leave bitlocker-key.txt. It stays here on purpose
// (#683): the deployer also leaves it when it could not copy the key into
// Linux, and then the bridge needs it on every start. No record that Windows
// can read tells the two cases apart. Removing the installation scrubs it.
func retireHealthyInstallIn(root string, unregisterTasks func() error) error {
	if err := scrubFile(vaultPathIn(root)); err != nil {
		return fmt.Errorf("scrubbing vault.json after a healthy install: %w", err)
	}
	if err := unregisterTasks(); err != nil {
		return fmt.Errorf("cleaning recovery tasks after a healthy install: %w", err)
	}
	for _, name := range []string{"armed.json", "recovery-verdict.json", "logon-open.json"} {
		_ = os.Remove(filepath.Join(root, "install", name))
	}
	clearFirstBootResumesIn(root)
	return nil
}

// writeArmedJSON persists armed.json atomically.
func writeArmedJSON(armed ArmedState) error {
	path := armedPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("creating install dir: %w", err)
	}
	return marshalJSONToFile(path, armed)
}

// readArmedJSON reads and parses armed.json.
func readArmedJSON() (ArmedState, error) {
	data, err := os.ReadFile(armedPath())
	if err != nil {
		return ArmedState{}, err
	}
	var armed ArmedState
	if err := unmarshalJSON(data, &armed); err != nil {
		return ArmedState{}, fmt.Errorf("parsing armed.json: %w", err)
	}
	return armed, nil
}

// writeRecoveryVerdict persists recovery-verdict.json atomically.
func writeRecoveryVerdict(v RecoveryVerdict) error {
	path := verdictPath()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("creating install dir: %w", err)
	}
	return marshalJSONToFile(path, v)
}

// readRecoveryVerdict reads and parses recovery-verdict.json.
func readRecoveryVerdict() (RecoveryVerdict, error) {
	data, err := os.ReadFile(verdictPath())
	if err != nil {
		return RecoveryVerdict{}, err
	}
	var v RecoveryVerdict
	if err := unmarshalJSON(data, &v); err != nil {
		return RecoveryVerdict{}, fmt.Errorf("parsing recovery-verdict.json: %w", err)
	}
	return v, nil
}

// hashFile returns the SHA-256 hex digest of a file.
func hashFile(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// friendlySplashMessageForPhase translates internal deployer phase words into
// calm, non-technical words matching the deployer's splash screen.
func friendlySplashMessageForPhase(phase string) (string, string) {
	switch phase {
	case StepDeployerNtfsMounted, StepDeployerScratchSetup:
		return displayStepLabel(phase), "Setup stopped while preparing the disk workspace."
	case StepDeployerNetworkWait:
		return displayStepLabel(phase), "Setup stopped while waiting for a network connection."
	case StepDeployerBundleIngest:
		return displayStepLabel(phase), "Setup stopped while loading the downloaded system image."
	case StepDeployerRegistryPreflight:
		return displayStepLabel(phase), "Setup stopped while connecting to the software registry."
	case StepDeployerFisherman:
		return displayStepLabel(phase), "Setup stopped while downloading and installing the system."
	case StepDeployerVerification:
		return displayStepLabel(phase), "Setup stopped while verifying the installed system."
	case StepDeployerReboot:
		return displayStepLabel(phase), "Setup stopped before restarting into the new system."
	default:
		if observedStepID(phase) != "" {
			return displayStepLabel(phase), "Setup could not finish this time."
		}
		return "Setting up Linux", "Setup could not finish this time."
	}
}

// readLastLogLines returns up to n non-empty trailing lines from deployer log files.
func readLastLogLines(logDir string, n int) []string {
	candidates := []string{
		filepath.Join(logDir, "logs", "deployer-last-journal.log"),
		filepath.Join(logDir, "logs", "deployer.log"),
		filepath.Join(logDir, "deployer.log"),
	}
	var data []byte
	var err error
	for _, c := range candidates {
		data, err = os.ReadFile(c)
		if err == nil && len(data) > 0 {
			break
		}
	}
	if len(data) == 0 {
		return nil
	}
	lines := strings.Split(string(data), "\n")
	var result []string
	for _, l := range lines {
		l = strings.TrimSpace(l)
		if l != "" {
			result = append(result, l)
		}
	}
	if len(result) > n {
		result = result[len(result)-n:]
	}
	return result
}

// EvaluateRecovery applies the Libertix-derived decision table to determine
// the recovery verdict based on armed state, marker files, and lifecycle state.
func EvaluateRecovery(armed ArmedState, startedExists bool, ls LifecycleState, logDir string) RecoveryVerdict {
	v := recoveryDecision(armed, startedExists, ls, logDir)
	if err := retryCredentialsAvailable(logDir, ls); err != nil {
		v.CanTryAgain = false
		v.CanRepair = false
		v.Message += " " + vaultGoneAdvice
	} else if ls.RetryBlocked {
		v.CanTryAgain = false
		v.Message += " " + retryBlockedAdvice
	}
	return v
}

// recoveryDecision is the decision table itself, before EvaluateRecovery
// checks that a retry still has its credentials.
func recoveryDecision(armed ArmedState, startedExists bool, ls LifecycleState, logDir string) RecoveryVerdict {
	now := time.Now().UTC().Format(time.RFC3339)
	phaseID := observedStepID(ls.PhaseID)
	if phaseID == "" {
		phaseID = observedStepID(ls.Phase)
	}

	// Decision 1: armed.json present, deployer-started absent -> one-shot never booted Linux
	if !startedExists && ls.State != StateDeployed && ls.State != StateHealthy {
		return RecoveryVerdict{
			Verdict:     VerdictNeverBooted,
			Phase:       VerdictNeverBooted,
			Title:       "Windows started instead of the Linux installer",
			Message:     "Your computer restarted directly into Windows without starting the Linux installer.",
			Details:     "The one-time boot was not selected by firmware. Your Windows installation and all files remain completely safe and untouched.",
			Untouched:   true,
			CanTryAgain: true,
			CanRemove:   true,
			CanRepair:   true,
			Timestamp:   now,
		}
	}

	// Decision 2: deployer-started present, state=deploying -> died without reaching cleanup (interrupted)
	if ls.State == StateDeploying {
		return RecoveryVerdict{
			Verdict:     VerdictInterrupted,
			Phase:       StateDeploying,
			PhaseID:     phaseID,
			Title:       "Installation was interrupted unexpectedly",
			Message:     "The setup process was interrupted before it could finish (for example, by a power loss or unexpected restart).",
			Details:     "The deployer started but did not reach cleanup. Your Windows installation and all files remain completely safe and untouched.",
			Untouched:   true,
			CanTryAgain: true,
			CanRemove:   true,
			CanRepair:   true,
			Timestamp:   now,
		}
	}

	// Decision 3: deployer-started present, state=failed -> failed cleanly with phase
	if ls.State == StateFailed {
		phase := ls.Phase
		if phaseID != "" {
			phase = phaseID
		}
		title, msg := friendlySplashMessageForPhase(phase)
		logTail := readLastLogLines(logDir, 30)
		return RecoveryVerdict{
			Verdict:     VerdictFailed,
			Phase:       ls.Phase,
			PhaseID:     phaseID,
			Title:       title,
			Message:     msg,
			Details:     ls.Error,
			LogTail:     logTail,
			Untouched:   true,
			CanTryAgain: true,
			CanRemove:   true,
			CanRepair:   true,
			Timestamp:   now,
		}
	}

	// Decision 4: deployer-started present, state=deployed -> Windows started
	// before the installed system recorded its first boot (#270). No one-shot
	// was armed (a queued MOK enrollment), or it was used (MokManager's
	// reset, or a firmware that dropped BootNext); the app offers Continue,
	// at most maxFirstBootResumes times.
	if ls.State == StateDeployed {
		v := firstBootPendingVerdict(imageNeedsMok(armed.ImageRef), readFirstBootResumesIn(logDir), phaseID, now)
		if o, ok := readMokObservationIn(logDir); ok && imageNeedsMok(armed.ImageRef) {
			v = mokTimedOutVerdict(v, o)
		}
		// Try again starts this system the same way, with the same limit.
		v.CanTryAgain = v.CanContinue
		return v
	}

	// Decision 5: state=healthy -> Phase-2 userspace reached and verified
	if ls.State == StateHealthy {
		return RecoveryVerdict{
			Verdict:     VerdictHealthy,
			Phase:       StateHealthy,
			PhaseID:     phaseID,
			Title:       "Linux installation complete",
			Message:     "Phase-2 userspace reached and healthy.",
			Untouched:   false,
			CanTryAgain: false,
			CanRemove:   false,
			CanRepair:   false,
			Timestamp:   now,
		}
	}

	// Fallback for unrecognized combination
	return RecoveryVerdict{
		Verdict:     VerdictNeverBooted,
		Title:       "Windows started normally",
		Message:     "Your computer restarted back into Windows.",
		Untouched:   true,
		CanTryAgain: true,
		CanRemove:   true,
		CanRepair:   true,
		Timestamp:   now,
	}
}

// armThenReboot arms the one-time boot and, unless noReboot is set, restarts
// into it. A failed arm never restarts the computer.
func armThenReboot(noReboot bool, arm, reboot func() error) error {
	if err := arm(); err != nil {
		return err
	}
	if noReboot {
		return nil
	}
	return reboot()
}
