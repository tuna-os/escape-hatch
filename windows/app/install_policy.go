package main

import (
	"context"
	"fmt"
	"strings"
	"unicode"
)

// installPolicy consumes observed facts and explicit platform gates. It owns
// validation, not discovery, UI state, or privileged execution. The shell adapter
// supplies the same observations to initial and consent-time validation.
type installPolicy struct {
	support SupportPolicy
	images  func() ([]Image, error)
	// optInImages are the brand's untested images that a plan may name
	// once the person turns on "Show untested systems" (#313). Nil offers none.
	optInImages   func() ([]Image, error)
	systemInfo    func() SystemInfo
	checkPlatform func(InstallConfig) error
	checkSpace    func(context.Context, InstallConfig) error
	// checkRoom is the "Replace Windows" space gate (checkLinuxRoom). It runs
	// only for a plan that asks to replace Windows; nil refuses such a plan.
	checkRoom func(context.Context, InstallConfig) error
	profiles  func(string, []ProfileAccount) ([]ProfileAccount, error)
	// detectedApps is the engine's own app detection. A plan may name only
	// Flatpaks it found on this computer; nil means none were detected.
	detectedApps func() []DetectedApp
	// managed is the organization's Group Policy (managed_policy.go); nil
	// means none. policyCatalog maps the policy's catalog ids to refs,
	// and lists the images that need no signature (withDefaultSigner).
	managed       func() (ManagedPolicy, error)
	policyCatalog func() ([]Image, error)
	// bundle is the offline image bundle on this computer; nil means none.
	bundle func() *BundleInfo
}

// normalizeBootloader validates the requested boot chain and fills in the
// default. "auto" is the contract the GUI and `headless -bootloader` both
// send: the deployer probes the image and picks the backend, which is what
// took dakota/composefs green. "grub2" and "systemd-boot" are explicit
// Advanced overrides. Anything else is a caller bug, not a user choice.
func normalizeBootloader(v string) (string, error) {
	switch v {
	case "":
		return "auto", nil
	case "auto", "grub2", "systemd-boot":
		return v, nil
	default:
		return "", fmt.Errorf("unsupported bootloader %q", v)
	}
}

// Shared policy calculation accepts observations from the caller. It performs
// no filesystem discovery and does not authorize an operation.
func supportPolicyFor(channel string, brand Branding, driveMode bool) SupportPolicy {
	var pol SupportPolicy
	switch channel {
	case "beta":
		// Full matrix green (the beta bar): everything is on the table; the
		// axes that are still red stay explicitly false until their issue closes.
		pol = SupportPolicy{Channel: "beta", ExperimentalImages: true,
			BitLockerSupported: true, CustomImageAllowed: true,
			Reason: "Beta — most images and scenarios supported."}
	case "stable":
		pol = SupportPolicy{Channel: "stable", ExperimentalImages: true,
			BitLockerSupported: true, CustomImageAllowed: true,
			Reason: ""}
	default: // alpha
		pol = SupportPolicy{Channel: "alpha", ExperimentalImages: false,
			BitLockerSupported: false, CustomImageAllowed: false,
			Reason: "Alpha — only fully-tested images and unencrypted disks are offered. More unlock as testing goes green."}
	}
	// A branded installer installs its own distribution: no custom OCI ref,
	// on any channel. This is the backend side of the brand's
	// hideCustomImage — the frontend hiding the field is not enforcement.
	if brand.HideCustomImage {
		pol.CustomImageAllowed = false
	}
	// The E2E harness exists precisely to test images BEFORE they are green;
	// in drive mode the channel gate must not hide them, or a directive for
	// an experimental image finds no card and the run silently installs the
	// default instead (run 32581422435: "bazzite" installed bluefin-lts —
	// the drive loop now also refuses on mismatch, this is the enabling
	// half). Real users never run with this environment variable set.
	// A PC whose only drive is a BitLocker C: gets a new, unencrypted volume
	// for Linux from free space on C:, as setup-wootc.ps1 makes one. E2E
	// nightly 49452507059 installed through it from the GUI: C: stayed
	// fully encrypted, and Linux read the Documents of the person from it.
	// It follows BitLockerSupported, so the alpha channel still refuses (#34).
	pol.bitLockerNewVolume = pol.BitLockerSupported
	if driveMode {
		pol.ExperimentalImages = true
		// "Replace Windows" (#35) deletes Windows for good. Every stage
		// passed in E2E nightly 49196929194, but a cancelled removal
		// (interrupt_removal=cancel) and a power loss during it
		// (interrupt_removal=power-loss) are not run (#949). Only the E2E
		// cell gets the choice until both pass. The Linux "Remove Windows"
		// offer stays, so an install that set space aside can finish.
		pol.ReplaceWindowsOffered = true
		// The BitLocker case of "Replace Windows" (#232) is built, but no
		// E2E run has carried it through yet (nightly 49257556657 stopped
		// at the shell's storage observation, before the install). Only
		// the E2E cell may run it until one does.
		pol.replaceWindowsBitLocker = true
		pol.bitLockerNewVolume = true
		// The composefs case of "Replace Windows" (Bluefin Dakota, #232)
		// is built, but no E2E run has carried it through yet. Only the
		// E2E cell may run it until one does.
		pol.ReplaceWindowsComposefs = true
		// "Switch and keep" (#948): no run through the app has passed yet.
		// A run must pass first; only the E2E cell may choose it until then.
		pol.SwitchKeepOffered = true
	}
	return pol
}

func (p installPolicy) gateScenario(cfg InstallConfig) error {
	pol := p.support
	si := p.systemInfo()
	// BitLocker/FDE path is not green yet (#34).
	if !pol.BitLockerSupported {
		if si.BitLockerOn {
			return fmt.Errorf("BitLocker drive encryption isn't supported in the %s yet — "+
				"we're finishing testing so your files stay safe. It's coming soon; "+
				"for now, %s works on PCs where drive encryption is off", pol.Channel, productName())
		}
	}
	// Secure Boot: can this firmware launch the shim we stage? (#322)
	// Checked here, before a single byte is written, because the failure it
	// prevents ("bad shim signature") happens after the reboot, where the
	// user has no way to find out why Windows came back.
	if v := secureBootChainVerdict(si); v.Blocked {
		return fmt.Errorf("%s", v.Message)
	}
	// Only offer images the channel permits. Enterprise images.json override
	// (custom refs) is trusted; a custom ref typed by the user is gated.
	if !pol.ExperimentalImages {
		imgs, err := p.images()
		if err != nil {
			return fmt.Errorf("read tested image catalogue: %w", err)
		}
		// "Show untested systems" (#313): the person chose to see untested
		// images, so the brand's own untested entries count too. A custom
		// ref is still gated below.
		if cfg.AllowExperimental && p.optInImages != nil {
			extra, err := p.optInImages()
			if err != nil {
				return fmt.Errorf("read untested image catalogue: %w", err)
			}
			imgs = append(append([]Image{}, imgs...), extra...)
		}
		ok := false
		for _, img := range imgs {
			if img.ImageRef == cfg.ImageRef {
				ok = true
				break
			}
		}
		if !ok && !pol.CustomImageAllowed {
			return fmt.Errorf("this image isn't in the tested set for the %s yet. "+
				"Please pick one of the offered images — more become available as testing goes green", pol.Channel)
		}
	}
	return nil
}

func (p installPolicy) validate(ctx context.Context, cfg InstallConfig) (InstallConfig, error) {
	// Organization policy first: a refused migration does not reach a
	// single probe of this computer.
	cfg, err := p.gatePolicy(cfg)
	if err != nil {
		return InstallConfig{}, err
	}
	// Green-gate (docs/RELEASING.md): refuse scenarios the active channel has
	// not proven, so an alpha user can never be walked into a known-red path.
	// The frontend gates the UI too; this is the authoritative backstop.
	if err := p.gateScenario(cfg); err != nil {
		return InstallConfig{}, err
	}
	// An image that this installer does not list needs a signature (#212).
	cfg, err = withDefaultSigner(cfg, imageSources{catalog: p.policyCatalog, bundle: p.bundle, managed: p.managed})
	if err != nil {
		return InstallConfig{}, err
	}
	if err := customImageGate(cfg, p.support); err != nil {
		return InstallConfig{}, err
	}
	if err := newVolumeRefusal(cfg, p.support); err != nil {
		return InstallConfig{}, err
	}
	bootloader, err := normalizeBootloader(cfg.Bootloader)
	if err != nil {
		return InstallConfig{}, err
	}
	cfg.Bootloader = bootloader
	if cfg.Encryption == "" {
		cfg.Encryption = "none"
	}
	switch cfg.Encryption {
	case "none":
	case "tpm2-luks":
		// The deployer's verification step cannot open a TPM-sealed root
		// (fisherman stages TPM enrollment for first boot and only emits a
		// recovery key the deployer never captures), so every such install
		// aborts at verification, and the user is never shown the key the
		// first boot asks for (#551, #33). Refuse it until that path works.
		return InstallConfig{}, fmt.Errorf("TPM auto-unlock is not available yet: the install cannot " +
			"verify a TPM-sealed disk and would not show you its recovery key (#551). " +
			"Choose no encryption, or a passphrase")
	case "luks-passphrase":
		if cfg.LuksPassphrase == "" {
			return InstallConfig{}, fmt.Errorf("a LUKS passphrase is required for passphrase encryption")
		}
		// fisherman refuses these only after the download and the restart.
		if strings.ContainsFunc(cfg.LuksPassphrase, unicode.IsControl) {
			return InstallConfig{}, fmt.Errorf("the LUKS passphrase must not contain control characters, " +
				"such as a line break or a tab: they cannot be typed when the PC starts")
		}
	default:
		return InstallConfig{}, fmt.Errorf("unsupported Linux disk encryption mode %q", cfg.Encryption)
	}
	// useradd would refuse this name only after the download and the restart.
	if !validLinuxUsername(cfg.Username) {
		return InstallConfig{}, fmt.Errorf("the Linux username must be %s", linuxUsernameRule)
	}
	if err := p.checkPlatform(cfg); err != nil {
		return InstallConfig{}, err
	}
	// root.disk AND the deployer's scratch for this image must fit on the
	// storage drive. The deployer checks too, but only after the reboot.
	if err := p.checkSpace(ctx, cfg); err != nil {
		return InstallConfig{}, err
	}
	// "Switch and keep" (#948). The command-line -switch-keep does not come
	// through here.
	if cfg.SwitchKeep {
		switch {
		case !p.support.SwitchKeepOffered:
			return InstallConfig{}, fmt.Errorf("making Linux the default start is not offered in the %s yet", p.support.Channel)
		case p.systemInfo().BitLockerOn:
			return InstallConfig{}, fmt.Errorf("Making Linux the default start is not available yet on a PC with BitLocker drive encryption.")
		case cfg.ReplaceWindows:
			return InstallConfig{}, fmt.Errorf("Choose either to keep Windows or to replace it, not both.")
		}
	}
	// "Replace Windows" also takes space from C: for the Linux partitions.
	if cfg.ReplaceWindows {
		if !p.support.ReplaceWindowsOffered {
			return InstallConfig{}, fmt.Errorf("replacing Windows is not offered in the %s yet", p.support.Channel)
		}
		si := p.systemInfo()
		observed, err := p.withCatalogueBootStack(cfg)
		if err != nil {
			return InstallConfig{}, err
		}
		if err := replaceWindowsRefusal(observed, si, p.support.replaceWindowsBitLocker, p.support.ReplaceWindowsComposefs); err != nil {
			return InstallConfig{}, err
		}
		// A standard-account install gives Linux no key to drive C:.
		if err := replaceWindowsKeyRefusal(true, si.BitLockerOn, !engineActsForAnotherPerson()); err != nil {
			return InstallConfig{}, err
		}
		if p.checkRoom == nil {
			return InstallConfig{}, fmt.Errorf("replacing Windows is not available in this installer")
		}
		// The room depends on where root.disk goes: the second validation,
		// with the observed storage, checks it.
		if !cfg.storageUnbound {
			if err := p.checkRoom(ctx, cfg); err != nil {
				return InstallConfig{}, err
			}
		}
	}
	accounts, err := p.profiles(cfg.Username, cfg.ProfileAccounts)
	if err != nil {
		return InstallConfig{}, err
	}
	cfg.ProfileAccounts = accounts
	// Only read the registry when the plan names apps: an empty list is
	// always valid and needs no detection.
	if len(cfg.Flatpaks) != 0 {
		var detected []DetectedApp
		if p.detectedApps != nil {
			detected = p.detectedApps()
		}
		if err := validateFlatpakSelection(cfg.Flatpaks, detected); err != nil {
			return InstallConfig{}, err
		}
	}
	return cfg, nil
}

// gatePolicy applies DisableMigrate, AllowedImages and DiskSizeGB. A policy
// that exists but cannot be read refuses: an organization's restriction must
// not lapse because of a read error.
func (p installPolicy) gatePolicy(cfg InstallConfig) (InstallConfig, error) {
	if p.managed == nil {
		return cfg, nil
	}
	m, err := p.managed()
	if err != nil {
		return cfg, &policyRefusal{Code: reasonPolicyUnreadable,
			Message: "Your organization's policy for this installer could not be read: " + err.Error()}
	}
	var catalog []Image
	if m.restrictsImages() && p.policyCatalog != nil {
		if catalog, err = p.policyCatalog(); err != nil {
			return cfg, fmt.Errorf("read image catalogue: %w", err)
		}
	}
	return m.gateInstall(cfg, catalog)
}

// withCatalogueBootStack returns the plan with the boot stack that the
// catalogues record for its image. The shell sends the defaults ("auto",
// composeFs false) for every image, so the plan alone does not tell (#547).
// The result is for replaceWindowsRefusal only: the install keeps the plan's
// own values, and the deployer probes the image. An image in no catalogue
// keeps the plan's values.
func (p installPolicy) withCatalogueBootStack(cfg InstallConfig) (InstallConfig, error) {
	for _, read := range []func() ([]Image, error){p.images, p.optInImages, p.policyCatalog} {
		if read == nil {
			continue
		}
		images, err := read()
		if err != nil {
			return cfg, fmt.Errorf("read image catalogue: %w", err)
		}
		for _, img := range images {
			if img.ImageRef != cfg.ImageRef {
				continue
			}
			cfg.ComposeFS = cfg.ComposeFS || img.ComposeFS
			if img.Bootloader == "systemd-boot" {
				cfg.Bootloader = img.Bootloader
			}
		}
	}
	return cfg, nil
}

// replaceWindowsRefusal refuses "Replace Windows" for the cases no E2E has
// carried through every stage yet (#35). The proven case: an unencrypted
// C: that holds root.disk, an unencrypted Linux root, an ostree image on
// GRUB. With bitLockerAllowed (E2E drive mode only, until proven), also a
// fully encrypted C: with root.disk on another, unencrypted drive (#232):
// a drive that exists, or the new volume the install makes from C: first.
// With composefsAllowed (E2E drive mode only, until proven), also a
// composefs image. Stage 3 itself refuses what stays refused; refusing here
// keeps a person from giving up space for a move that cannot happen.
func replaceWindowsRefusal(cfg InstallConfig, si SystemInfo, bitLockerAllowed, composefsAllowed bool) error {
	const later = "Replacing Windows is not available yet %s. You can still install Linux beside Windows."
	// The new-volume offer carries the drive letter of C:, the drive that
	// gives the space, but root.disk goes on the new volume.
	onC := !cfg.newVolume && (cfg.StorageDrive == "" || strings.EqualFold(strings.TrimSuffix(cfg.StorageDrive, ":"), "C"))
	switch {
	case si.BitLockerOn && !bitLockerAllowed:
		return fmt.Errorf(later, "on a PC with BitLocker drive encryption")
	case si.BitLockerOn && si.BitLockerState != "on":
		return fmt.Errorf(later, "while Windows is still changing the encryption of drive C:")
	case si.BitLockerOn && onC && !cfg.storageUnbound:
		// A BitLocker C: keeps Linux on an unencrypted drive (#61); Linux
		// cannot start from a file inside the encrypted C:.
		return fmt.Errorf(later, "when Linux is stored on the BitLocker drive C:")
	case !si.BitLockerOn && !onC:
		// Proven only for BitLocker (#232), where Linux must be stored
		// elsewhere.
		return fmt.Errorf(later, "when Linux is stored on a drive other than C:")
	case cfg.Encryption != "" && cfg.Encryption != "none":
		return fmt.Errorf(later, "with an encrypted Linux system")
	case (cfg.ComposeFS || cfg.Bootloader == "systemd-boot") && !composefsAllowed:
		// A composefs image (systemd-boot in the catalog) boots through the
		// signed GRUB on Windows. Its move is root only (payload/graduate);
		// any other layout refuses in Linux before it writes.
		return fmt.Errorf(later, "for this system image")
	}
	return nil
}

// newVolumeRefusal keeps the new volume for Linux (native_storage_offer.go)
// to the cases the policy allows. With "Replace Windows" the new volume holds
// root.disk and the room goes between C: and it (#232); that pair follows
// the BitLocker case of "Replace Windows" (replaceWindowsBitLocker).
func newVolumeRefusal(cfg InstallConfig, pol SupportPolicy) error {
	if !cfg.newVolume {
		return nil
	}
	if !pol.BitLockerSupported || !pol.bitLockerNewVolume {
		return fmt.Errorf("making a new drive for Linux from space on drive C: is not available in the %s yet", pol.Channel)
	}
	if cfg.ReplaceWindows && !pol.replaceWindowsBitLocker {
		return fmt.Errorf("Replacing Windows is not available yet when the install first makes a new drive for Linux. You can still install Linux beside Windows.")
	}
	return nil
}
