package main

// This file owns the stable Go-to-frontend installation contract. Keep field
// names and JSON tags backward compatible: Wails generates JavaScript bindings
// from these types.

// Image is one bootable variant from the catalog.
type Image struct {
	ID string `json:"id"`
	// Listing is the Bootables OWNER/ID of this system. Links and policy
	// accept it where they accept ID. Empty when Bootables has no listing.
	Listing string `json:"listing,omitempty"`
	Name    string `json:"name"`
	Emoji   string `json:"emoji"`
	// Logo and LogoDark link the project's official logo (LogoDark for dark
	// backgrounds), and Color is its brand colour as #rrggbb, all from its
	// bootables.org listing (catalog/README.md, "Logos and colours"). The
	// Windows shell loads the logo from the link; nothing here is bundled.
	Logo        string `json:"logo,omitempty"`
	LogoDark    string `json:"logoDark,omitempty"`
	Color       string `json:"color,omitempty"`
	Base        string `json:"base"`
	Desktop     string `json:"desktop"`
	DesktopName string `json:"desktopName"`
	// Distinguisher is the short base ("Fedora") that tells two TunaOS
	// images with one desktop apart: "TunaOS GNOME (Fedora base)".
	Distinguisher string `json:"distinguisher,omitempty"`
	ImageRef      string `json:"imageRef"`
	Description   string `json:"description"`
	Bootloader    string `json:"bootloader"` // grub2 | systemd-boot
	ComposeFS     bool   `json:"composeFs"`
	Family        string `json:"family"` // el10 | fedora | arch | debian | custom
	// Status gates what a release channel offers (docs/RELEASING.md):
	//   "green"        — proven end-to-end by the E2E matrix; offered in every channel
	//   "experimental" — builds/works but not yet E2E-green; hidden in alpha
	// Empty is treated as "experimental" (fail safe — never surface an
	// unproven image to an alpha user by omission).
	Status string `json:"status"`
	// MokEnroll is the MokManager password for images that need the
	// distribution's MOK key enrolled under Secure Boot (#248): a kernel
	// signed by that key, or akmods-built modules signed by it.
	// Non-empty means: the deployer queues the enrollment, and the GUI warns
	// the user about the one-time blue MokManager screen with this password.
	MokEnroll string `json:"mokEnroll,omitempty"`
	// MinDiskGiB is the smallest Linux disk (root.disk), in GiB, the image
	// installs into: the catalog's measured minDiskGiB (catalog/README.md,
	// "Disk size"). Zero means the installer's floor, rootDiskFloorGiB.
	MinDiskGiB int `json:"minDiskGiB,omitempty"`
}

// ProfileAccount ties a raw Windows profile directory to its Linux account.
// It is also the editable plan mapping; directory identities are not editable.
type ProfileAccount struct {
	WindowsDir string `json:"windowsDir"`
	LinuxUser  string `json:"linuxUser"`
}

// InstallConfig is the parameters collected on Screen 1.
type InstallConfig struct {
	ImageRef   string `json:"imageRef"`
	DiskSizeGB int    `json:"diskSizeGB"`
	Username   string `json:"username"`
	Password   string `json:"password"`
	Hostname   string `json:"hostname"`
	// Bootloader is the deployer boot chain: "auto" (default; the deployer
	// probes the image and picks the backend), "grub2" or "systemd-boot"
	// (explicit Advanced overrides).
	Bootloader string `json:"bootloader"`
	ComposeFS  bool   `json:"composeFs"`
	// StorageDrive is the drive letter (no colon) where root.disk + vault
	// live. Empty means C:. On a BitLocker-protected C:, the GUI sets this
	// to an unencrypted data volume so the deployer can mount it read-write
	// every boot without a decryption prompt (SPEC §3.5). C: stays encrypted.
	StorageDrive string `json:"storageDrive"`
	// Encryption for the Linux root inside root.disk (SPEC §2.6):
	// "none" (the default) | "tpm2-luks" (auto-unlock via TPM; refused until
	// #551/#33 land) | "luks-passphrase" (prompt every boot).
	Encryption     string `json:"encryption"`
	LuksPassphrase string `json:"luksPassphrase"`
	// WindowsLook opts into Windows-Style Mode (SPEC §4.4): bring the user's
	// wallpaper, accent, keyboard layout, taskbar pins and desktop shortcuts
	// over on first login. Default false — we honor the image maker's desktop
	// defaults unless the user asks to make it feel like Windows.
	WindowsLook bool `json:"windowsLook"`
	// ReplaceWindows is the "Replace Windows" choice (#35, stage 1 of keep,
	// then reclaim). Default false: install beside Windows only. When true,
	// the install also shrinks C: and leaves two empty Linux partitions after
	// it, a 2 GiB /boot and a DiskSizeGB root, for a later move off root.disk
	// (linux_room.go). Windows and root.disk stay as before.
	ReplaceWindows bool `json:"replaceWindows"`
	// SwitchKeep is "switch and keep the old system" (#948): after its first
	// good boot, the installed Linux puts its firmware entry first in
	// BootOrder. Windows stays in the list. Default false: Windows stays the
	// default. The app offers it only in E2E drive mode (SwitchKeepOffered),
	// and run 53074825523 proved it through the app in E2E drive mode. It
	// stays closed for people because other texts still say that Windows
	// stays the default.
	SwitchKeep bool `json:"switchKeep,omitempty"`
	// AllowExperimental is the person's "Show untested systems" choice (#313).
	// On a channel that offers only tested images, it lets the plan name one
	// of the brand's own catalog entries that has not passed an install test
	// yet. It never admits a custom ref, an image an organization does not
	// allow, or one outside the brand's catalog. Default false.
	AllowExperimental bool `json:"allowExperimental,omitempty"`
	// Flatpaks are the Flathub IDs of detected Windows apps the person kept
	// checked (SPEC §4.3). Each must be one the engine detected on this
	// computer; the deployer pre-installs them. Empty installs none.
	Flatpaks []string `json:"flatpaks"`
	// SessionConsent is opt-in per app because it authorizes moving auth
	// material. An absent or false entry never stages a session envelope.
	SessionConsent map[string]bool `json:"sessionConsent,omitempty"`
	// ProfileAccounts binds observed Windows profile directories to the account
	// names confirmed in the installation plan. Missing means observed defaults.
	ProfileAccounts []ProfileAccount `json:"profileAccounts,omitempty"`
	// FaultInject injects a simulated failure or cancellation at a specific
	// install boundary (root-disk|image-pull|efi-staging|bcd-arming|pre-reboot).
	FaultInject string `json:"faultInject,omitempty"`
	// SignedBy names the GitHub repository (owner/name[@branch]) whose
	// keyless signature must cover ImageRef. SignedByKey and KeySHA256 name
	// a repository key file and its pinned hash instead. At most one signer
	// form may be set; the engine verifies it before changing the PC, then
	// downloads only the verified digest.
	SignedBy    string `json:"signedBy,omitempty"`
	SignedByKey string `json:"signedByKey,omitempty"`
	KeySHA256   string `json:"keySha256,omitempty"`
	// requireBundle is set only by the engine, when the image step checked
	// the image or found it in an offline installer: the deployer then
	// installs only the bundle on this PC (requireBundleCmdline).
	requireBundle bool
	// newVolume is set only by the engine, from the observed storage the
	// plan is bound to (nativeInstallPlanBinding.apply), never from a
	// request: the install first makes a new, unencrypted volume from free
	// space on the BitLocker C: and stores Linux there.
	newVolume bool
	// storageUnbound is set only by the engine, for the first validation of
	// a native plan, before the storage is observed (validateNativePlan).
	// The checks that depend on the bound storage wait for the second
	// validation, which runs with the observed choice.
	storageUnbound bool
}

// ProgressEvent is emitted during install for the frontend progress bar.
type ProgressEvent struct {
	PhaseID string  `json:"phaseId,omitempty"`
	Step    string  `json:"step"`
	Message string  `json:"message"`
	Percent float64 `json:"percent"`
	Done    bool    `json:"done"`
	Error   string  `json:"error,omitempty"`
	// Warnings persist on the progress screen after the pipeline advances.
	// They disclose degraded or incomplete compatibility checks without
	// turning uncertainty into a refusal.
	Warnings []string `json:"warnings,omitempty"`
	// HostChanges names what the install just changed, or began to change,
	// outside the installation folder (a HostChange value). The view keeps
	// every one, so a failed install says what it really changed.
	HostChanges []string `json:"hostChanges,omitempty"`
}

// The values of ProgressEvent.HostChanges.
const (
	HostChangeDisk         = "disk"          // drive C: shrank, or a partition was made
	HostChangePower        = "power"         // hibernation and Fast Startup
	HostChangeStartupFiles = "startup-files" // files on the EFI system partition
	HostChangeStartupEntry = "startup-entry" // the boot entry and the recovery tasks that guard it
	HostChangeAppsEntry    = "apps-entry"    // the Add/Remove Programs registry key
)

// InstallStatus is the current state of a running or completed install.
type InstallStatus struct {
	Running  bool   `json:"running"`
	Done     bool   `json:"done"`
	Error    string `json:"error,omitempty"`
	Existing bool   `json:"existing"` // root.vhdx already found on startup
}
