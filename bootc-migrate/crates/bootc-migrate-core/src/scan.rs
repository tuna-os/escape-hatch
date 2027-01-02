//! Target-image capability scan (issue #24).
//!
//! Answers "what can this image be re-based to, on this machine" **before
//! anything is staged**, from a handful of probe files that registry
//! streaming (`crate::registry`) can pull without a full image pull (peak
//! disk ≈ one layer).
//!
//! This module is the pure half: parsers for each probe file and the
//! assembly into [`Capabilities`]. Fetching is a seam — callers hand in
//! [`ProbeFiles`] however they obtained them (registry streaming, a mounted
//! image, fixtures in tests). Routing consumes the result to auto-fill
//! `--target-backend` and refuse impossible routes with evidence instead of
//! mid-phase failures.

use crate::preflight::secure_boot::TargetBootloader;
use serde::{Deserialize, Serialize};
use std::path::Path;

/// Identity of a base image, from `/usr/lib/os-release`, plus the
/// package-manager family its `/usr/bin` reveals (bootc-migrate#256).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BaseInfo {
    pub id: String,
    pub id_like: Option<String>,
    pub version_id: Option<String>,
    /// The package manager the image ships, when a known one is found.
    /// `os-release` alone misclassifies real pairs: Bluefin LTS declares
    /// `ID=centos ID_LIKE="rhel fedora"` and Dakota `ID=bluefin-dakota
    /// ID_LIKE="org.gnome.os"`, which share no name yet are both dnf-managed
    /// Fedora-lineage images with the same `/etc` conventions. The package
    /// manager is the second signal [`lineage`] uses.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pkg_family: Option<PkgFamily>,
}

/// The package-manager family an image is built with. The *frontend*, not
/// the archive format: Fedora and openSUSE both use rpm, and their `/etc`
/// (repositories, PAM, service defaults) still has nothing in common.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PkgFamily {
    /// dnf / dnf5 / microdnf / yum / rpm-ostree: Fedora, RHEL, CentOS and
    /// their derivatives.
    Dnf,
    /// zypper: openSUSE and SUSE.
    Zypp,
    /// apt / dpkg: Debian and Ubuntu.
    Apt,
    /// pacman: Arch.
    Pacman,
    /// apk: Alpine.
    Apk,
}

impl PkgFamily {
    /// The name printed in gate messages.
    pub fn label(self) -> &'static str {
        match self {
            PkgFamily::Dnf => "dnf",
            PkgFamily::Zypp => "zypper",
            PkgFamily::Apt => "apt",
            PkgFamily::Pacman => "pacman",
            PkgFamily::Apk => "apk",
        }
    }
}

/// `usr/bin` names that identify a [`PkgFamily`]. Any one of them is enough;
/// a distribution ships at least one, and image builders keep the frontend
/// even when they strip the rest.
pub const PKG_FAMILY_BINARIES: &[(&str, PkgFamily)] = &[
    ("dnf", PkgFamily::Dnf),
    ("dnf5", PkgFamily::Dnf),
    ("dnf-3", PkgFamily::Dnf),
    ("microdnf", PkgFamily::Dnf),
    ("yum", PkgFamily::Dnf),
    ("rpm-ostree", PkgFamily::Dnf),
    ("zypper", PkgFamily::Zypp),
    ("apt", PkgFamily::Apt),
    ("apt-get", PkgFamily::Apt),
    ("dpkg", PkgFamily::Apt),
    ("pacman", PkgFamily::Pacman),
    ("apk", PkgFamily::Apk),
];

/// The package-manager family of the image rooted at `root`, from the
/// binaries listed in [`PKG_FAMILY_BINARIES`]. A symlink counts even when
/// dangling (`dnf -> dnf5` inside a partial registry extraction), so the
/// check is on the directory entry, not on a resolved target.
pub fn pkg_family_from_root(root: &Path) -> Option<PkgFamily> {
    let bin = root.join("usr/bin");
    PKG_FAMILY_BINARIES
        .iter()
        .find(|(name, _)| std::fs::symlink_metadata(bin.join(name)).is_ok())
        .map(|(_, family)| *family)
}

/// One `/usr/lib/sysusers.d/*.conf` allocation. Only `u`/`g` lines with an
/// explicit numeric id matter for cross-base planning (issue #67); dynamic
/// (`-`) allocations are recorded without an id.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SysusersEntry {
    /// `'u'` (user, possibly with paired group) or `'g'` (group).
    pub kind: char,
    pub name: String,
    pub id: Option<u32>,
}

/// Whether the target's `prepare-root.conf` enables the composefs root, and
/// under which mode. ostree's `[composefs] enabled` accepts `true`/`yes`/`1`
/// (plain enable) and `maybe` (signed-only: composefs is used only when the
/// image carries a valid signature, which in practice means fs-verity
/// sealing is required — see `docs/filesystem-support.md`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposefsMode {
    Disabled,
    Enabled,
    /// `enabled = maybe`: signed-only — composefs requires a valid (i.e.
    /// fs-verity-sealed) signature to activate.
    SignedOnly,
}

impl ComposefsMode {
    pub fn is_enabled(self) -> bool {
        !matches!(self, ComposefsMode::Disabled)
    }

    /// Whether this mode requires fs-verity sealing (tightens Phase 3's
    /// policy — see issue #24's capability-scan acceptance criteria).
    pub fn requires_verity(self) -> bool {
        matches!(self, ComposefsMode::SignedOnly)
    }
}

/// The `[root]`/`[etc]` `transient = true|false` settings from
/// `prepare-root.conf`. Transient means the section is composed fresh from
/// the image's own defaults every boot rather than persisted — affects
/// whether a user's `/etc` edits actually survive a re-base (issue #24).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct PrepareRootInfo {
    pub composefs: Option<ComposefsMode>,
    pub root_transient: bool,
    pub etc_transient: bool,
}

/// The probe files the scan reads. Every field is optional — a missing file
/// is a signal (e.g. no prepare-root.conf ⇒ not an ostree/bootc image), not
/// an error.
#[derive(Debug, Clone, Default)]
pub struct ProbeFiles {
    /// `/usr/lib/os-release` content.
    pub os_release: Option<String>,
    /// `/usr/lib/ostree/prepare-root.conf` content.
    pub prepare_root: Option<String>,
    /// Contents of each `/usr/lib/sysusers.d/*.conf`.
    pub sysusers: Vec<String>,
    /// File names under `/usr/share/xsessions` + `/usr/share/wayland-sessions`.
    pub session_files: Vec<String>,
    /// `/usr/lib/systemd/boot/efi/systemd-boot{x64,aa64,ia32}.efi` present.
    pub has_systemd_boot_payload: bool,
    /// EFI loaders found under the target's systemd-boot and bootupd payloads.
    pub target_bootloaders: Vec<TargetBootloader>,
    /// `/usr/bin/bootc` (or `/usr/lib/bootc/`) present.
    pub has_bootc: bool,
    /// `/usr/bin/bootupctl` present together with `/usr/lib/bootupd/updates`:
    /// the image can install a bootloader through bootupd, which bootc's
    /// ostree backend requires (#260).
    pub has_bootupd: bool,
    /// Any `/usr/lib/dracut/modules.d/*composefs*` directory name present —
    /// signals the image's initramfs already integrates composefs support,
    /// so it likely doesn't need regenerating for that reason.
    pub dracut_module_dir_names: Vec<String>,
    /// Content of a `/usr/lib/bootc/install/*.toml` file, if present (bootc
    /// install config — may declare a `root-fs` filesystem expectation).
    pub bootc_install_config: Option<String>,
    /// The package-manager family found under `usr/bin` (#256).
    pub pkg_family: Option<PkgFamily>,
    /// The target kernel's driver and firmware inventory, for the hardware
    /// compatibility check ([`crate::hardware`]).
    pub kernel: Option<crate::hardware::TargetKernel>,
    /// Packages and system units extracted from the target's package database.
    pub software: std::sync::Arc<crate::software_report::TargetInventory>,
    /// The desktop the image starts, or why it could not be read (#68).
    pub desktop: Option<Result<crate::de_detect::DesktopDetection, String>>,
}

/// What the target image supports, assembled from [`ProbeFiles`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Capabilities {
    /// prepare-root.conf enables the composefs root (`enabled = true|yes|maybe`).
    pub composefs_capable: bool,
    /// The image is ostree-based at all (prepare-root.conf present).
    pub ostree_capable: bool,
    /// Ships the systemd-boot EFI payload (bootloader migration possible
    /// even when the *source* OS lacks the binaries — the phase-5 property).
    pub systemd_boot_payload: bool,
    /// Target EFI loaders and their best-effort Authenticode CA inspection.
    pub target_bootloaders: Vec<TargetBootloader>,
    /// Ships bootc (required for switch-based strategies).
    pub bootc_present: bool,
    /// Ships bootupd (required by `bootc install` on the ostree backend,
    /// the composefs → ostree route's engine; #260).
    pub bootupd_present: bool,
    /// Desktop environments inventoried from session files (`gnome`, `kde`, …).
    pub desktops: Vec<String>,
    /// Base identity for cross-base gating (#67).
    pub base: Option<BaseInfo>,
    /// Statically-allocated sysusers ids, input to the remap planner (#67).
    pub sysusers: Vec<SysusersEntry>,
    /// `enabled = verity`: fs-verity is required, tightening Phase 3's policy.
    pub fs_verity_required: bool,
    /// `[root] transient = true`: the target composes its root fresh every
    /// boot rather than persisting it.
    pub root_transient: bool,
    /// `[etc] transient = true`: the target's `/etc` is composed fresh every
    /// boot — a user's live `/etc` edits will NOT survive on this target
    /// unless the migration's own merge captures them into the deployment
    /// (as `mergetc`/native `bootc switch` merge both already do); this flag
    /// is informational context for that merge, not a gate.
    pub etc_transient: bool,
    /// Whether the image's initramfs already ships a composefs dracut
    /// module (`/usr/lib/dracut/modules.d/*composefs*`) — if not, an
    /// initramfs regeneration may be needed for a composefs boot.
    pub initramfs_has_composefs_module: bool,
    /// The filesystem `bootc install` expects for the root, parsed from
    /// `/usr/lib/bootc/install/*.toml`'s `root-fs` key, when present.
    pub filesystem_expectation: Option<String>,
    /// The target kernel version, when the image ships kernel modules.
    pub kernel_version: Option<String>,
    /// The target kernel's driver and firmware inventory. Not serialized:
    /// it is thousands of entries; [`crate::hardware`] reports on it.
    #[serde(skip)]
    pub kernel: Option<crate::hardware::TargetKernel>,
    /// Target package inventory used by the package-host software report. It is
    /// omitted from the capability JSON; `scan` emits the host comparison
    /// instead of thousands of raw target package names.
    #[serde(skip)]
    pub software: std::sync::Arc<crate::software_report::TargetInventory>,
    /// The desktop the image starts ([`crate::de_detect`]), or why it could
    /// not be read. Not serialized: `scan` reports the change from this host.
    #[serde(skip)]
    pub desktop: Option<Result<crate::de_detect::DesktopDetection, String>>,
}

impl Capabilities {
    /// The machine-readable form (`bootc-rebase scan --json`).
    pub fn to_json(&self) -> String {
        serde_json::to_string_pretty(self).expect("Capabilities serialization cannot fail")
    }
}

/// Strip surrounding single or double quotes, os-release style.
fn unquote(v: &str) -> &str {
    let v = v.trim();
    v.strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .or_else(|| v.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')))
        .unwrap_or(v)
}

/// Parse the identity fields out of os-release content.
pub fn parse_base_info(content: &str) -> Option<BaseInfo> {
    let mut id = None;
    let mut id_like = None;
    let mut version_id = None;
    for line in content.lines() {
        let line = line.trim();
        if let Some(v) = line.strip_prefix("ID=") {
            id = Some(unquote(v).to_string());
        } else if let Some(v) = line.strip_prefix("ID_LIKE=") {
            id_like = Some(unquote(v).to_string());
        } else if let Some(v) = line.strip_prefix("VERSION_ID=") {
            version_id = Some(unquote(v).to_string());
        }
    }
    Some(BaseInfo {
        id: id?,
        id_like,
        version_id,
        pkg_family: None,
    })
}

/// Whether prepare-root.conf enables the composefs root. ostree accepts
/// `true`/`yes`/`1` and the signed-only mode `maybe` — all of them mean the
/// initrd can set up a composefs root.
pub fn prepare_root_enables_composefs(content: &str) -> bool {
    parse_prepare_root_info(content)
        .composefs
        .is_some_and(ComposefsMode::is_enabled)
}

/// Parse `prepare-root.conf`'s `[composefs] enabled`, `[root] transient`,
/// and `[etc] transient` keys (issue #24). Unlike
/// [`prepare_root_enables_composefs`], this walks every section instead of
/// stopping at the first `[composefs] enabled` match, so `root`/`etc`
/// transience is captured regardless of section order.
pub fn parse_prepare_root_info(content: &str) -> PrepareRootInfo {
    let mut info = PrepareRootInfo::default();
    let mut section = "";
    for line in content.lines() {
        let line = line.trim();
        if let Some(name) = line.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
            section = match name.to_ascii_lowercase().as_str() {
                "composefs" => "composefs",
                "root" => "root",
                "etc" => "etc",
                _ => "",
            };
            continue;
        }
        let Some((k, v)) = line.split_once('=') else {
            continue;
        };
        let k = k.trim().to_ascii_lowercase();
        let v = unquote(v).to_ascii_lowercase();
        match (section, k.as_str()) {
            ("composefs", "enabled") if info.composefs.is_none() => {
                info.composefs = Some(match v.as_str() {
                    "maybe" => ComposefsMode::SignedOnly,
                    "true" | "yes" | "1" => ComposefsMode::Enabled,
                    _ => ComposefsMode::Disabled,
                });
            }
            ("root", "transient") => {
                info.root_transient = matches!(v.as_str(), "true" | "yes" | "1")
            }
            ("etc", "transient") => info.etc_transient = matches!(v.as_str(), "true" | "yes" | "1"),
            _ => {}
        }
    }
    info
}

/// Parse sysusers.d content: `u name id …` / `g name id …`. Ranges, `-`,
/// and `uid:gid` forms keep only the leading uid; malformed lines are
/// skipped (the scan reports, it must not fail).
pub fn parse_sysusers(content: &str) -> Vec<SysusersEntry> {
    content
        .lines()
        .filter_map(|line| {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                return None;
            }
            let mut f = line.split_whitespace();
            let kind = match f.next()? {
                "u" | "u!" => 'u',
                "g" => 'g',
                _ => return None, // m/r lines carry no allocation
            };
            let name = f.next()?.to_string();
            let id = f.next().and_then(|tok| {
                let lead = tok.split(&[':', '-'][..]).next().unwrap_or("");
                lead.parse().ok()
            });
            Some(SysusersEntry { kind, name, id })
        })
        .collect()
}

/// Map session-file names to desktop identifiers. Unknown names are kept
/// verbatim (minus extension) so nothing is silently dropped.
pub fn desktops_from_sessions(session_files: &[String]) -> Vec<String> {
    let mut out: Vec<String> = session_files
        .iter()
        .filter_map(|f| {
            let stem = f
                .trim_end_matches(".desktop")
                .to_ascii_lowercase()
                .to_string();
            if stem.is_empty() {
                return None;
            }
            Some(if stem.contains("gnome") {
                "gnome".to_string()
            } else if stem.contains("plasma") {
                "kde".to_string()
            } else if stem.contains("xfce") {
                "xfce".to_string()
            } else if stem.contains("cinnamon") {
                "cinnamon".to_string()
            } else if stem.contains("cosmic") {
                "cosmic".to_string()
            } else if stem.contains("sway") {
                "sway".to_string()
            } else {
                stem
            })
        })
        .collect();
    out.sort();
    out.dedup();
    out
}

/// Assemble the capability report from probe files.
pub fn assemble(probe: &ProbeFiles) -> Capabilities {
    let prepare_root_info = probe
        .prepare_root
        .as_deref()
        .map(parse_prepare_root_info)
        .unwrap_or_default();
    Capabilities {
        composefs_capable: prepare_root_info
            .composefs
            .is_some_and(ComposefsMode::is_enabled),
        ostree_capable: probe.prepare_root.is_some(),
        systemd_boot_payload: probe.has_systemd_boot_payload,
        target_bootloaders: probe.target_bootloaders.clone(),
        bootc_present: probe.has_bootc,
        bootupd_present: probe.has_bootupd,
        desktops: desktops_from_sessions(&probe.session_files),
        base: probe
            .os_release
            .as_deref()
            .and_then(parse_base_info)
            .map(|base| BaseInfo {
                pkg_family: probe.pkg_family,
                ..base
            }),
        sysusers: probe
            .sysusers
            .iter()
            .flat_map(|c| parse_sysusers(c))
            .collect(),
        fs_verity_required: prepare_root_info
            .composefs
            .is_some_and(ComposefsMode::requires_verity),
        root_transient: prepare_root_info.root_transient,
        etc_transient: prepare_root_info.etc_transient,
        initramfs_has_composefs_module: probe
            .dracut_module_dir_names
            .iter()
            .any(|n| n.contains("composefs")),
        filesystem_expectation: probe
            .bootc_install_config
            .as_deref()
            .and_then(parse_bootc_install_filesystem),
        kernel_version: probe.kernel.as_ref().map(|k| k.kver.clone()),
        kernel: probe.kernel.clone(),
        software: probe.software.clone(),
        desktop: probe.desktop.clone(),
    }
}

/// Extract the `root-fs` value from a bootc install config TOML, if present.
/// The key can appear top-level or nested under an `[install.filesystem...]`
/// section header — either way this looks for a bare `root-fs = "value"`
/// line, since bootc's own config schema has moved between both shapes
/// across releases and this is advisory context, not a gate.
fn parse_bootc_install_filesystem(content: &str) -> Option<String> {
    for line in content.lines() {
        let line = line.trim();
        let Some(rest) = line.strip_prefix("root-fs") else {
            continue;
        };
        let Some(rest) = rest.trim_start().strip_prefix('=') else {
            continue;
        };
        let value = rest.trim().trim_matches('"').trim_matches('\'');
        if !value.is_empty() {
            return Some(value.to_string());
        }
    }
    None
}

/// Why [`is_compatible`] returned `false`, in user-facing terms — empty when
/// compatible. Kept as a separate function (rather than folding extra
/// advisory-only signals like `bootc_present` into the compatibility gate)
/// so the YES/NO verdict doesn't change behavior for images this scan
/// already reported as usable.
pub fn compatibility_issues(caps: &Capabilities) -> Vec<String> {
    let mut issues = Vec::new();
    if !caps.ostree_capable && !caps.composefs_capable {
        issues.push(
            "no usr/lib/ostree/prepare-root.conf found — not an ostree/bootc image".to_string(),
        );
    }
    issues
}

/// Whether the scanned image is usable as a re-base target at all.
pub fn is_compatible(caps: &Capabilities) -> bool {
    compatibility_issues(caps).is_empty()
}

/// Cross-base gate (#67): true when the target's base family differs from
/// the host's. Same `ID` is same-base; otherwise membership of either side's
/// `ID_LIKE` chain still counts as same family (fedora ↔ "ID_LIKE=fedora").
pub fn is_cross_base(host: &BaseInfo, target: &BaseInfo) -> bool {
    if host.id == target.id {
        return false;
    }
    let like_contains = |like: &Option<String>, id: &str| {
        like.as_deref()
            .map(|l| l.split_whitespace().any(|w| w == id))
            .unwrap_or(false)
    };
    !(like_contains(&host.id_like, &target.id) || like_contains(&target.id_like, &host.id))
}

/// How the base of a target differs from this host, for a frontend that must
/// ask before the move: every value but `None` needs `--accept-cross-base` on
/// at least one route, and the run refuses without it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BaseChange {
    /// The same base: no route asks.
    None,
    /// Another base of the same family. Only the ostree re-base asks (#67).
    Base,
    /// Another family, for example Fedora to openSUSE. Every route asks (#256).
    Family,
    /// The identity of one side is unreadable.
    Unknown,
}

/// The [`BaseChange`] from `host` to `target`, from the same two tests that
/// the routes' own gates use.
pub fn base_change(host: Option<&BaseInfo>, target: Option<&BaseInfo>) -> BaseChange {
    let (Some(host), Some(target)) = (host, target) else {
        return BaseChange::Unknown;
    };
    if lineage(host, target) == Lineage::CrossFamily {
        BaseChange::Family
    } else if is_cross_base(host, target) {
        BaseChange::Base
    } else {
        BaseChange::None
    }
}

/// How two bases relate, at the granularity the composefs conversion route
/// cares about (bootc-migrate#256).
///
/// [`is_cross_base`] answers "do these two images disagree on identity at
/// all?" — Bluefin and Dakota do (different `ID`, diverging `wheel` gid),
/// and the OstreeDeploy route rightly plans a remap for them. But both
/// declare `ID_LIKE=fedora`: they are the same *family*, their `/etc`
/// defaults share a vendor lineage, and the same-lineage 3-way merge is the
/// right merge for them. Fedora → openSUSE shares nothing, and there the
/// same merge quietly carries one family's `/etc` onto the other.
///
/// `ID_LIKE` is one signal, not the verdict. Downstream images relabel
/// themselves freely (Bluefin LTS is `centos`, Dakota is
/// `ID_LIKE="org.gnome.os"`), so the package-manager family the image
/// ships ([`BaseInfo::pkg_family`]) is the second: two dnf-managed images
/// share Fedora's `/etc` conventions whatever their `ID_LIKE` says, and a
/// dnf image and a zypper image never do, whatever theirs say.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Lineage {
    /// Identical `ID`.
    SameBase,
    /// Different `ID`, but a shared family: one side's `ID_LIKE` names the
    /// other's `ID`, the two `ID_LIKE` lists intersect, or both ship the
    /// same package-manager family.
    SameFamily,
    /// No identity overlap and a different package-manager family on each
    /// side: positively cross-family.
    CrossFamily,
    /// No identity overlap and no package-manager evidence on at least one
    /// side. Not proven either way; callers warn and keep the standard
    /// merge rather than refuse or invert the policy on a guess.
    Unknown,
}

/// Classify the relation between `host` and `target` — see [`Lineage`].
pub fn lineage(host: &BaseInfo, target: &BaseInfo) -> Lineage {
    if host.id == target.id {
        return Lineage::SameBase;
    }
    let words = |like: &Option<String>| -> Vec<String> {
        like.as_deref()
            .map(|l| l.split_whitespace().map(str::to_string).collect())
            .unwrap_or_default()
    };
    let host_like = words(&host.id_like);
    let target_like = words(&target.id_like);
    let related = host_like.contains(&target.id)
        || target_like.contains(&host.id)
        || host_like.iter().any(|w| target_like.contains(w));
    if related {
        return Lineage::SameFamily;
    }
    match (host.pkg_family, target.pkg_family) {
        (Some(h), Some(t)) if h == t => Lineage::SameFamily,
        (Some(_), Some(_)) => Lineage::CrossFamily,
        _ => Lineage::Unknown,
    }
}

/// Read this host's own base identity from `/etc/os-release` (falling back
/// to `/usr/lib/os-release`, the same precedence os-release(5) specifies),
/// for cross-base gating (#67) against a target image's scanned identity.
/// `None` if neither file is readable or parseable — callers treat that as
/// "can't establish identity, don't gate."
pub fn read_host_base_info() -> Option<BaseInfo> {
    read_base_info_from(
        Path::new("/etc/os-release"),
        Path::new("/usr/lib/os-release"),
    )
    .map(|base| BaseInfo {
        pkg_family: pkg_family_from_root(Path::new("/")),
        ..base
    })
}

/// Read a mounted image's base identity from its root: `usr/lib/os-release`
/// first (the vendor copy, always present in a bootc image), then
/// `etc/os-release`. Registry-independent — this is what Phase 4 uses to
/// decide the cross-family policy authoritatively (#256).
pub fn read_base_info_from_root(root: &Path) -> Option<BaseInfo> {
    read_base_info_from(
        &root.join("usr/lib/os-release"),
        &root.join("etc/os-release"),
    )
    .map(|base| BaseInfo {
        pkg_family: pkg_family_from_root(root),
        ..base
    })
}

/// Testable core of [`read_host_base_info`]: try `primary`, falling back to
/// `secondary`, parsing whichever is readable first.
fn read_base_info_from(primary: &Path, secondary: &Path) -> Option<BaseInfo> {
    let content = std::fs::read_to_string(primary)
        .or_else(|_| std::fs::read_to_string(secondary))
        .ok()?;
    parse_base_info(&content)
}

/// Fetch probe files from an image ref via registry streaming.
pub fn fetch_probe_files(image_ref: &str) -> anyhow::Result<ProbeFiles> {
    crate::registry::fetch_probe_files_via_registry(image_ref)
}

type ScanCache = std::sync::Mutex<std::collections::HashMap<String, Capabilities>>;

/// Set to `1` to neither read nor write the scan cache on disk.
pub const NO_SCAN_CACHE_ENV: &str = "BOOTC_MIGRATE_NO_SCAN_CACHE";
/// Where the scan cache lives instead of the default for this user (tests).
pub const SCAN_CACHE_DIR_ENV: &str = "BOOTC_MIGRATE_SCAN_CACHE_DIR";

/// Bumped whenever [`CachedScan`] or what a scan extracts changes, so that an
/// older entry is scanned again.
const SCAN_CACHE_VERSION: u32 = 1;

/// The scan cache directory: root's own, so that no other user can plant an
/// entry that root would trust, else one under the user's cache home.
fn scan_cache_dir(
    is_root: bool,
    env: impl Fn(&str) -> Option<String>,
) -> Option<std::path::PathBuf> {
    use std::path::PathBuf;
    if env(NO_SCAN_CACHE_ENV).as_deref() == Some("1") {
        return None;
    }
    let absolute = |name: &str| env(name).map(PathBuf::from).filter(|p| p.is_absolute());
    if let Some(dir) = absolute(SCAN_CACHE_DIR_ENV) {
        return Some(dir);
    }
    if is_root {
        return Some("/var/cache/bootc-migrate/scans".into());
    }
    absolute("XDG_CACHE_HOME")
        .or_else(|| absolute("HOME").map(|h| h.join(".cache")))
        .map(|d| d.join("bootc-migrate/scans"))
}

/// What a scan stores on disk. [`Capabilities`] leaves the kernel inventory,
/// the package inventory and the desktop out of its JSON, so they are kept
/// beside it.
#[derive(Serialize)]
struct CachedScanRef<'a> {
    version: u32,
    digest: &'a str,
    capabilities: &'a Capabilities,
    kernel: Option<&'a crate::hardware::TargetKernel>,
    software: &'a crate::software_report::TargetInventory,
    desktop: &'a Option<Result<crate::de_detect::DesktopDetection, String>>,
}

#[derive(Deserialize)]
struct CachedScan {
    version: u32,
    digest: String,
    capabilities: Capabilities,
    kernel: Option<crate::hardware::TargetKernel>,
    software: crate::software_report::TargetInventory,
    desktop: Option<Result<crate::de_detect::DesktopDetection, String>>,
}

/// A scan read through a layer that skipped or lost part of the image says
/// "absent" where the image may ship the file; it is not kept.
fn is_complete(caps: &Capabilities) -> bool {
    !caps.kernel.as_ref().is_some_and(|k| k.layers_skipped > 0) && caps.software.complete
}

/// Scans of images with one verified digest, kept between runs.
struct DiskScanCache {
    dir: std::path::PathBuf,
    /// The verified `sha256:…` digest.
    digest: String,
}

impl DiskScanCache {
    /// `None` unless the digest is a well-formed sha256 (it names a file) and
    /// the cache is not switched off.
    fn new(dir: Option<std::path::PathBuf>, digest: &str) -> Option<Self> {
        let hex = digest.strip_prefix("sha256:")?;
        let well_formed =
            hex.len() == 64 && hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
        well_formed.then_some(())?;
        Some(Self {
            dir: dir?,
            digest: digest.to_string(),
        })
    }

    fn path(&self) -> std::path::PathBuf {
        self.dir
            .join(format!("{}.json", self.digest.replace(':', "-")))
    }

    /// The cache directory, opened without following a link, when it is ours
    /// and nobody else can write it: then no one else can swap or add entries.
    fn open_private_dir(&self) -> Option<rustix::fd::OwnedFd> {
        use rustix::fs::{Mode, OFlags};
        let fd = rustix::fs::open(
            &self.dir,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .ok()?;
        let st = rustix::fs::fstat(&fd).ok()?;
        let ours = st.st_uid == rustix::process::geteuid().as_raw() && st.st_mode & 0o022 == 0;
        ours.then_some(fd)
    }

    fn load(&self) -> Option<Capabilities> {
        use rustix::fs::{FileType, Mode, OFlags};
        use std::io::Read;
        let dir = self.open_private_dir()?;
        let name = format!("{}.json", self.digest.replace(':', "-"));
        // The checks are made on the descriptor that is then read.
        let fd = rustix::fs::openat(
            &dir,
            &name,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .ok()?;
        let st = rustix::fs::fstat(&fd).ok()?;
        // Only our own file that nobody else can write.
        let ours = FileType::from_raw_mode(st.st_mode) == FileType::RegularFile
            && st.st_uid == rustix::process::geteuid().as_raw()
            && st.st_mode & 0o022 == 0;
        if !ours {
            return None;
        }
        let mut bytes = Vec::new();
        std::fs::File::from(fd).read_to_end(&mut bytes).ok()?;
        let cached: CachedScan = serde_json::from_slice(&bytes).ok()?;
        if cached.version != SCAN_CACHE_VERSION || cached.digest != self.digest {
            return None;
        }
        let mut caps = cached.capabilities;
        caps.kernel = cached.kernel;
        caps.software = std::sync::Arc::new(cached.software);
        caps.desktop = cached.desktop;
        is_complete(&caps).then_some(caps)
    }

    fn store(&self, caps: &Capabilities) -> anyhow::Result<()> {
        use anyhow::Context;
        use std::io::Write;
        use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
        if !is_complete(caps) {
            return Ok(());
        }
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o755)
            .create(&self.dir)
            .with_context(|| format!("failed to create {}", self.dir.display()))?;
        anyhow::ensure!(
            self.open_private_dir().is_some(),
            "{} is not a directory that only this user can write",
            self.dir.display()
        );
        let json = serde_json::to_vec(&CachedScanRef {
            version: SCAN_CACHE_VERSION,
            digest: &self.digest,
            capabilities: caps,
            kernel: caps.kernel.as_ref(),
            software: &caps.software,
            desktop: &caps.desktop,
        })?;
        let mut tmp = tempfile::NamedTempFile::new_in(&self.dir)?;
        tmp.as_file()
            .set_permissions(std::fs::Permissions::from_mode(0o644))?;
        tmp.write_all(&json)?;
        tmp.persist(self.path())
            .map_err(|e| e.error)
            .with_context(|| format!("failed to write {}", self.path().display()))?;
        Ok(())
    }
}

/// Scan a target image and return its [`Capabilities`].
///
/// One run asks for the same image's capabilities several times (the
/// composefs gate, the cross-base gate, the hardware check), and each registry
/// scan streams every layer of the image. Successful scans are cached for the
/// life of the process, keyed by the verified digest once the image has been
/// verified ([`crate::image_signature::verify_target`]) so that two names for
/// one build share a scan; failures are not cached, so a retry really retries.
///
/// A complete scan of a verified digest is also saved in the scan cache
/// directory, so `--dry-run` and the real run share it. An image
/// that was not verified has no digest to name a file by, and is never read
/// from or written to the disk cache.
///
/// Unless [`crate::local_scan::LOCAL_SCAN_ENV`] is `0`, a verified image that
/// is already in rootful podman storage with the same digest is read from its
/// mount instead of the registry.
pub fn scan_target_image(image_ref: &str) -> anyhow::Result<Capabilities> {
    static CACHE: std::sync::OnceLock<ScanCache> = std::sync::OnceLock::new();
    let cache = CACHE.get_or_init(Default::default);
    let accepted = crate::image_signature::accepted_target(image_ref);
    let disk = accepted.as_ref().and_then(|t| {
        let digest = crate::local_scan::pinned_digest(&t.pinned)?;
        let dir = scan_cache_dir(rustix::process::geteuid().is_root(), |name| {
            std::env::var(name).ok()
        });
        DiskScanCache::new(dir, digest)
    });
    scan_target_image_with(
        cache,
        image_ref,
        accepted.as_ref(),
        crate::local_scan::enabled(),
        disk.as_ref(),
        crate::local_scan::fetch_probe_files,
        fetch_probe_files,
    )
}

/// The body of [`scan_target_image`] with its inputs passed in, so a test can
/// drive the cache and local-image paths without podman or a registry.
fn scan_target_image_with(
    cache: &ScanCache,
    image_ref: &str,
    accepted: Option<&crate::image_signature::VerifiedTarget>,
    local_enabled: bool,
    disk: Option<&DiskScanCache>,
    fetch_local: impl FnOnce(&crate::image_signature::VerifiedTarget) -> anyhow::Result<ProbeFiles>,
    fetch_registry: impl FnOnce(&str) -> anyhow::Result<ProbeFiles>,
) -> anyhow::Result<Capabilities> {
    let key = scan_cache_key(image_ref, accepted.map(|t| t.pinned.as_str()));
    scan_through_cache(cache, &key, disk, || {
        if local_enabled && let Some(target) = accepted {
            match fetch_local(target) {
                Ok(probe) => {
                    eprintln!("Scanning the local copy of {}", target.follow);
                    return Ok(probe);
                }
                Err(e) => {
                    eprintln!("Local image scan unavailable ({e:#}); streaming from the registry.")
                }
            }
        }
        fetch_registry(image_ref)
    })
}

fn scan_cache_key(image_ref: &str, verified_pin: Option<&str>) -> String {
    verified_pin.unwrap_or(image_ref).to_string()
}

fn scan_through_cache(
    cache: &ScanCache,
    key: &str,
    disk: Option<&DiskScanCache>,
    fetch: impl FnOnce() -> anyhow::Result<ProbeFiles>,
) -> anyhow::Result<Capabilities> {
    if let Some(caps) = cache.lock().ok().and_then(|c| c.get(key).cloned()) {
        return Ok(caps);
    }
    let saved = disk.and_then(|d| d.load());
    let from_disk = saved.is_some();
    let caps = match saved {
        Some(caps) => {
            eprintln!("Using the saved scan of {key}");
            caps
        }
        None => assemble(&fetch()?),
    };
    if !from_disk
        && let Some(disk) = disk
        && let Err(e) = disk.store(&caps)
    {
        eprintln!("Warning: the scan was not saved for later runs: {e:#}");
    }
    if let Ok(mut c) = cache.lock() {
        c.insert(key.to_string(), caps.clone());
    }
    Ok(caps)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scan_cache_is_keyed_by_verified_digest_and_skips_failures() {
        let cache = ScanCache::default();
        let calls = std::cell::Cell::new(0);
        let probe = || {
            calls.set(calls.get() + 1);
            Ok(ProbeFiles {
                prepare_root: Some("[composefs]\nenabled = true\n".into()),
                ..Default::default()
            })
        };
        let pin = "ghcr.io/x/y@sha256:aaa";
        // Two names for one verified build share one scan.
        let k1 = scan_cache_key("ghcr.io/x/y:latest", Some(pin));
        let k2 = scan_cache_key("ghcr.io/x/y:stable", Some(pin));
        assert!(
            scan_through_cache(&cache, &k1, None, probe)
                .unwrap()
                .composefs_capable
        );
        assert!(
            scan_through_cache(&cache, &k2, None, probe)
                .unwrap()
                .composefs_capable
        );
        assert_eq!(calls.get(), 1);
        // Another digest, or an unverified name, is a miss.
        let other = scan_cache_key("ghcr.io/x/y:latest", Some("ghcr.io/x/y@sha256:bbb"));
        scan_through_cache(&cache, &other, None, probe).unwrap();
        scan_through_cache(
            &cache,
            &scan_cache_key("ghcr.io/x/y:latest", None),
            None,
            probe,
        )
        .unwrap();
        assert_eq!(calls.get(), 3);
        // A failed scan is not cached.
        assert!(scan_through_cache(&cache, "bad", None, || anyhow::bail!("down")).is_err());
        scan_through_cache(&cache, "bad", None, probe).unwrap();
        assert_eq!(calls.get(), 4);
    }

    const DIGEST_A: &str =
        "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const DIGEST_B: &str =
        "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

    fn full_probe() -> ProbeFiles {
        ProbeFiles {
            prepare_root: Some("[composefs]\nenabled = true\n".into()),
            kernel: Some(crate::hardware::TargetKernel {
                kver: "6.12.0".into(),
                modules: ["xfs".to_string()].into(),
                aliases: vec![("pci:*".into(), "xfs".into())],
                ..Default::default()
            }),
            software: std::sync::Arc::new(crate::software_report::TargetInventory {
                packages: ["bash".to_string()].into(),
                package_db: Some(crate::source_host::PackageDb::Rpm),
                complete: true,
                ..Default::default()
            }),
            desktop: Some(Ok(crate::de_detect::DesktopDetection::Single(
                crate::de_migrate::DesktopEnvironment::Gnome,
            ))),
            ..Default::default()
        }
    }

    fn disk(dir: &Path, digest: &str) -> DiskScanCache {
        DiskScanCache::new(Some(dir.to_path_buf()), digest).unwrap()
    }

    const STDOUT_CHILD: &str = "BOOTC_SCAN_STDOUT_CHILD";

    fn target() -> crate::image_signature::VerifiedTarget {
        crate::image_signature::VerifiedTarget {
            follow: "ghcr.io/x/y:latest".into(),
            pinned: format!("ghcr.io/x/y@{DIGEST_A}"),
        }
    }

    /// Run `name` again in a child and return its stderr. The child points
    /// fd 1 at a pipe around `f`, so a stray `println!` lands in the bytes it
    /// checks for JSON.
    fn stderr_of_child(name: &str) -> String {
        let output = std::process::Command::new(std::env::current_exe().expect("test binary"))
            .args(["--exact", name, "--nocapture"])
            .env(STDOUT_CHILD, "1")
            .output()
            .expect("run the test binary");
        assert!(
            output.status.success(),
            "{}{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        String::from_utf8_lossy(&output.stderr).into_owned()
    }

    fn assert_stdout_is_json(f: impl FnOnce() -> Capabilities) {
        use std::io::{Read, Write};
        let (read, write) = rustix::pipe::pipe().unwrap();
        let saved = rustix::io::dup(rustix::stdio::stdout()).unwrap();
        std::io::stdout().flush().unwrap();
        rustix::stdio::dup2_stdout(&write).unwrap();
        drop(write);
        let caps = f();
        println!("{}", caps.to_json());
        std::io::stdout().flush().unwrap();
        rustix::stdio::dup2_stdout(&saved).unwrap();
        let mut bytes = Vec::new();
        std::fs::File::from(read).read_to_end(&mut bytes).unwrap();
        serde_json::from_slice::<serde_json::Value>(&bytes)
            .unwrap_or_else(|e| panic!("stdout is not JSON ({e}): {bytes:?}"));
    }

    #[test]
    fn local_image_hit_keeps_stdout_clean() {
        const NAME: &str = "scan::tests::local_image_hit_keeps_stdout_clean";
        if std::env::var_os(STDOUT_CHILD).is_none() {
            let err = stderr_of_child(NAME);
            assert!(err.contains("Scanning the local copy of "), "{err}");
            return;
        }
        let t = target();
        assert_stdout_is_json(|| {
            scan_target_image_with(
                &ScanCache::default(),
                "ghcr.io/x/y:latest",
                Some(&t),
                true,
                None,
                |_| Ok(full_probe()),
                |_| panic!("registry must not be used"),
            )
            .unwrap()
        });
    }

    #[test]
    fn disk_cache_hit_keeps_stdout_clean() {
        const NAME: &str = "scan::tests::disk_cache_hit_keeps_stdout_clean";
        if std::env::var_os(STDOUT_CHILD).is_none() {
            let err = stderr_of_child(NAME);
            assert!(err.contains("Using the saved scan of "), "{err}");
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        let t = target();
        let d = disk(dir.path(), DIGEST_A);
        d.store(&assemble(&full_probe())).unwrap();
        assert_stdout_is_json(|| {
            scan_target_image_with(
                &ScanCache::default(),
                "ghcr.io/x/y:latest",
                Some(&t),
                true,
                Some(&d),
                |_| panic!("local image must not be used"),
                |_| panic!("registry must not be used"),
            )
            .unwrap()
        });
    }

    #[test]
    fn disk_cache_is_reused_by_a_later_run_of_the_same_digest_only() {
        let dir = tempfile::tempdir().unwrap();
        let calls = std::cell::Cell::new(0);
        let probe = || {
            calls.set(calls.get() + 1);
            Ok(full_probe())
        };
        // Each run has its own in-process cache, as a new process would.
        let run = |digest: &str| {
            scan_through_cache(
                &ScanCache::default(),
                digest,
                Some(&disk(dir.path(), digest)),
                probe,
            )
            .unwrap()
        };
        let first = run(DIGEST_A);
        assert_eq!(calls.get(), 1);
        let second = run(DIGEST_A);
        assert_eq!(calls.get(), 1, "a saved scan is a hit");
        // Everything `Capabilities::to_json` leaves out comes back too.
        assert_eq!(second, first);
        assert_eq!(second.kernel, first.kernel);
        assert_eq!(second.software, first.software);
        assert_eq!(second.desktop, first.desktop);
        assert!(second.kernel.is_some() && second.software.complete);
        assert_eq!(second.to_json(), first.to_json());
        run(DIGEST_B);
        assert_eq!(calls.get(), 2, "another digest is a miss");
        assert!(
            dir.path()
                .join(format!("{}.json", DIGEST_A.replace(':', "-")))
                .exists()
        );
    }

    #[test]
    fn disk_cache_keeps_no_partial_scan_and_ignores_unusable_entries() {
        let dir = tempfile::tempdir().unwrap();
        let cache = disk(dir.path(), DIGEST_A);
        let scan = |probe: ProbeFiles| assemble(&probe);

        let mut skipped = full_probe();
        skipped.kernel.as_mut().unwrap().layers_skipped = 1;
        cache.store(&scan(skipped)).unwrap();
        let mut incomplete = full_probe();
        incomplete.software = Default::default();
        cache.store(&scan(incomplete)).unwrap();
        assert!(!cache.path().exists(), "partial scans are not saved");

        let good = scan(full_probe());
        cache.store(&good).unwrap();
        assert_eq!(cache.load().as_ref(), Some(&good));

        // An entry of another version, for another digest, that is partial,
        // or that is not JSON is a miss.
        let text = std::fs::read_to_string(cache.path()).unwrap();
        for (why, edited) in [
            (
                "version",
                text.replacen("\"version\":1", "\"version\":99", 1),
            ),
            ("digest", text.replacen(DIGEST_A, DIGEST_B, 1)),
            (
                "partial",
                text.replacen("\"complete\":true", "\"complete\":false", 1),
            ),
            ("garbage", "{".to_string()),
        ] {
            assert_ne!(edited, text, "{why}");
            std::fs::write(cache.path(), edited).unwrap();
            assert!(cache.load().is_none(), "{why}");
        }

        // A file that others can write is not trusted.
        std::fs::write(cache.path(), &text).unwrap();
        assert!(cache.load().is_some());
        std::fs::set_permissions(
            cache.path(),
            std::os::unix::fs::PermissionsExt::from_mode(0o666),
        )
        .unwrap();
        assert!(cache.load().is_none());
    }

    #[test]
    fn disk_cache_refuses_a_symlinked_entry_and_an_open_directory() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let cache = disk(dir.path(), DIGEST_A);
        let good = assemble(&full_probe());
        cache.store(&good).unwrap();
        assert!(cache.load().is_some());

        // A link to a file of ours, even a valid one, is not followed.
        let real = dir.path().join("real.json");
        std::fs::rename(cache.path(), &real).unwrap();
        std::os::unix::fs::symlink(&real, cache.path()).unwrap();
        assert!(cache.load().is_none());
        std::fs::remove_file(cache.path()).unwrap();
        std::fs::rename(&real, cache.path()).unwrap();
        assert!(cache.load().is_some());

        // Others who can write the directory can swap the entry.
        let set = |mode| {
            std::fs::set_permissions(dir.path(), std::fs::Permissions::from_mode(mode)).unwrap()
        };
        set(0o777);
        assert!(cache.load().is_none());
        assert!(cache.store(&good).is_err());
        set(0o755);
        assert!(cache.load().is_some());

        // A directory that is itself a link is not followed.
        let link = dir.path().join("link");
        std::os::unix::fs::symlink(dir.path(), &link).unwrap();
        assert!(disk(&link, DIGEST_A).load().is_none());
    }

    #[test]
    fn disk_cache_needs_a_well_formed_digest_and_a_directory() {
        let dir = Some(std::path::PathBuf::from("/x"));
        for bad in [
            "",
            "sha256:abc",
            "sha512:aa",
            "../../etc",
            &format!("sha256:{}", "A".repeat(64)),
        ] {
            assert!(DiskScanCache::new(dir.clone(), bad).is_none(), "{bad:?}");
        }
        assert!(DiskScanCache::new(None, DIGEST_A).is_none());
    }

    #[test]
    fn scan_cache_dir_depends_on_who_runs_and_the_overrides() {
        let env = |pairs: &'static [(&'static str, &'static str)]| {
            move |name: &str| {
                pairs
                    .iter()
                    .find(|(k, _)| *k == name)
                    .map(|(_, v)| v.to_string())
            }
        };
        let p = |s: &str| Some(std::path::PathBuf::from(s));
        let home: &[(&str, &str)] = &[("HOME", "/home/u")];
        assert_eq!(
            scan_cache_dir(true, env(home)),
            p("/var/cache/bootc-migrate/scans")
        );
        assert_eq!(
            scan_cache_dir(false, env(home)),
            p("/home/u/.cache/bootc-migrate/scans")
        );
        assert_eq!(
            scan_cache_dir(
                false,
                env(&[("HOME", "/home/u"), ("XDG_CACHE_HOME", "/xdg")])
            ),
            p("/xdg/bootc-migrate/scans")
        );
        assert_eq!(
            scan_cache_dir(true, env(&[(SCAN_CACHE_DIR_ENV, "/tmp/c")])),
            p("/tmp/c")
        );
        assert_eq!(scan_cache_dir(false, env(&[])), None);
        assert_eq!(scan_cache_dir(false, env(&[("HOME", "relative")])), None);
        assert_eq!(
            scan_cache_dir(
                true,
                env(&[(NO_SCAN_CACHE_ENV, "1"), (SCAN_CACHE_DIR_ENV, "/tmp/c")])
            ),
            None
        );
    }

    #[test]
    fn base_change_names_what_the_gates_ask_about() {
        let base = |id: &str, like: Option<&str>, family| BaseInfo {
            id: id.into(),
            id_like: like.map(str::to_string),
            version_id: None,
            pkg_family: family,
        };
        let fedora = base("fedora", None, Some(PkgFamily::Dnf));
        let bluefin = base("bluefin", Some("fedora"), Some(PkgFamily::Dnf));
        let aurora = base("aurora", Some("fedora"), Some(PkgFamily::Dnf));
        let suse = base("opensuse", Some("suse"), Some(PkgFamily::Zypp));
        for (host, target, want) in [
            (Some(&fedora), Some(&fedora), BaseChange::None),
            (Some(&fedora), Some(&bluefin), BaseChange::None),
            (Some(&bluefin), Some(&aurora), BaseChange::Base),
            (Some(&fedora), Some(&suse), BaseChange::Family),
            (None, Some(&fedora), BaseChange::Unknown),
            (Some(&fedora), None, BaseChange::Unknown),
        ] {
            assert_eq!(base_change(host, target), want, "{host:?} -> {target:?}");
        }
    }

    #[test]
    fn read_base_info_from_prefers_primary() {
        let dir = tempfile::tempdir().unwrap();
        let primary = dir.path().join("etc-os-release");
        let secondary = dir.path().join("usr-os-release");
        std::fs::write(&primary, "ID=dakota\n").unwrap();
        std::fs::write(&secondary, "ID=fallback\n").unwrap();
        let b = read_base_info_from(&primary, &secondary).unwrap();
        assert_eq!(b.id, "dakota");
    }

    #[test]
    fn read_base_info_from_falls_back_when_primary_missing() {
        let dir = tempfile::tempdir().unwrap();
        let primary = dir.path().join("does-not-exist");
        let secondary = dir.path().join("usr-os-release");
        std::fs::write(&secondary, "ID=fallback\n").unwrap();
        let b = read_base_info_from(&primary, &secondary).unwrap();
        assert_eq!(b.id, "fallback");
    }

    #[test]
    fn read_base_info_from_none_when_neither_exists() {
        let dir = tempfile::tempdir().unwrap();
        let primary = dir.path().join("nope1");
        let secondary = dir.path().join("nope2");
        assert!(read_base_info_from(&primary, &secondary).is_none());
    }

    #[test]
    fn base_info_parses_quoted_and_unquoted() {
        let b = parse_base_info("NAME=\"Fedora Linux\"\nID=fedora\nVERSION_ID=44\n").unwrap();
        assert_eq!(b.id, "fedora");
        assert_eq!(b.version_id.as_deref(), Some("44"));
        assert_eq!(b.id_like, None);

        let b = parse_base_info("ID='centos'\nID_LIKE=\"rhel fedora\"\n").unwrap();
        assert_eq!(b.id, "centos");
        assert_eq!(b.id_like.as_deref(), Some("rhel fedora"));
    }

    #[test]
    fn prepare_root_variants() {
        assert!(prepare_root_enables_composefs(
            "[composefs]\nenabled = true\n"
        ));
        assert!(prepare_root_enables_composefs(
            "[etc]\ntransient = false\n[composefs]\nenabled = maybe\n"
        ));
        assert!(!prepare_root_enables_composefs(
            "[composefs]\nenabled = false\n"
        ));
        // `enabled` under a different section must not count.
        assert!(!prepare_root_enables_composefs(
            "[root]\nenabled = true\n[composefs]\n"
        ));
        assert!(!prepare_root_enables_composefs(""));
    }

    #[test]
    fn prepare_root_info_plain_enabled() {
        let info = parse_prepare_root_info("[composefs]\nenabled = true\n");
        assert_eq!(info.composefs, Some(ComposefsMode::Enabled));
        assert!(!info.composefs.unwrap().requires_verity());
        assert!(!info.root_transient);
        assert!(!info.etc_transient);
    }

    #[test]
    fn prepare_root_info_signed_only_requires_verity() {
        let info = parse_prepare_root_info("[composefs]\nenabled = maybe\n");
        assert_eq!(info.composefs, Some(ComposefsMode::SignedOnly));
        assert!(info.composefs.unwrap().requires_verity());
        assert!(info.composefs.unwrap().is_enabled());
    }

    #[test]
    fn prepare_root_info_disabled_does_not_require_verity() {
        let info = parse_prepare_root_info("[composefs]\nenabled = false\n");
        assert_eq!(info.composefs, Some(ComposefsMode::Disabled));
        assert!(!info.composefs.unwrap().is_enabled());
        assert!(!info.composefs.unwrap().requires_verity());
    }

    #[test]
    fn prepare_root_info_captures_transient_root_and_etc_regardless_of_order() {
        let info = parse_prepare_root_info(
            "[etc]\ntransient = true\n[composefs]\nenabled = true\n[root]\ntransient = yes\n",
        );
        assert_eq!(info.composefs, Some(ComposefsMode::Enabled));
        assert!(info.root_transient);
        assert!(info.etc_transient);
    }

    #[test]
    fn prepare_root_info_transient_false_is_not_transient() {
        let info = parse_prepare_root_info("[root]\ntransient = false\n[etc]\ntransient = 0\n");
        assert!(!info.root_transient);
        assert!(!info.etc_transient);
    }

    #[test]
    fn prepare_root_info_transient_outside_its_section_is_ignored() {
        // A `transient` key under [composefs] (or any other section) must
        // not be mistaken for [root]/[etc] transience.
        let info = parse_prepare_root_info("[composefs]\ntransient = true\nenabled = true\n");
        assert!(!info.root_transient);
        assert!(!info.etc_transient);
    }

    #[test]
    fn prepare_root_info_empty_content_is_all_defaults() {
        let info = parse_prepare_root_info("");
        assert_eq!(info.composefs, None);
        assert!(!info.root_transient);
        assert!(!info.etc_transient);
    }

    #[test]
    fn assemble_wires_fs_verity_and_transient_flags() {
        let probe = ProbeFiles {
            prepare_root: Some(
                "[composefs]\nenabled = maybe\n[root]\ntransient = true\n[etc]\ntransient = true\n"
                    .to_string(),
            ),
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert!(caps.composefs_capable);
        assert!(caps.fs_verity_required);
        assert!(caps.root_transient);
        assert!(caps.etc_transient);
    }

    #[test]
    fn sysusers_lines_parse_with_id_forms() {
        let entries = parse_sysusers(
            "# comment\n\
             u dnsmasq 983 \"Dnsmasq DHCP\" /var/lib/dnsmasq -\n\
             u! locked 984 - -\n\
             g render 105 - -\n\
             u dynamic - \"no static id\"\n\
             u paired 60:61 - -\n\
             m dnsmasq render\n",
        );
        assert_eq!(entries.len(), 5);
        assert_eq!(
            (entries[0].kind, entries[0].name.as_str(), entries[0].id),
            ('u', "dnsmasq", Some(983))
        );
        assert_eq!(entries[1].id, Some(984));
        assert_eq!((entries[2].kind, entries[2].id), ('g', Some(105)));
        assert_eq!(entries[3].id, None);
        assert_eq!(entries[4].id, Some(60));
    }

    #[test]
    fn desktops_map_and_dedupe() {
        let d = desktops_from_sessions(&[
            "gnome.desktop".into(),
            "gnome-xorg.desktop".into(),
            "plasma.desktop".into(),
            "plasmawayland.desktop".into(),
            "weirdwm.desktop".into(),
        ]);
        assert_eq!(d, vec!["gnome", "kde", "weirdwm"]);
    }

    #[test]
    fn assemble_full_probe() {
        let probe = ProbeFiles {
            os_release: Some("ID=fedora\nVERSION_ID=44\n".into()),
            prepare_root: Some("[composefs]\nenabled = true\n".into()),
            sysusers: vec!["u dnsmasq 983 - -\n".into()],
            session_files: vec!["gnome.desktop".into()],
            has_systemd_boot_payload: true,
            has_bootc: true,
            has_bootupd: true,
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert!(caps.composefs_capable);
        assert!(caps.ostree_capable);
        assert!(caps.systemd_boot_payload);
        assert!(caps.bootc_present);
        assert!(caps.bootupd_present);
        assert_eq!(caps.desktops, vec!["gnome"]);
        assert_eq!(caps.base.as_ref().unwrap().id, "fedora");
        assert_eq!(caps.sysusers.len(), 1);
        let json = caps.to_json();
        assert!(json.contains("\"composefs_capable\": true"));
    }

    #[test]
    fn assemble_non_ostree_image() {
        let caps = assemble(&ProbeFiles::default());
        assert!(!caps.composefs_capable);
        assert!(!caps.ostree_capable);
        assert!(caps.base.is_none());
    }

    #[test]
    fn assemble_detects_composefs_dracut_module() {
        let probe = ProbeFiles {
            dracut_module_dir_names: vec!["90bootc".into(), "37composefs".into()],
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert!(caps.initramfs_has_composefs_module);

        let probe = ProbeFiles {
            dracut_module_dir_names: vec!["90bootc".into()],
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert!(!caps.initramfs_has_composefs_module);
    }

    #[test]
    fn parse_bootc_install_filesystem_bare_key() {
        assert_eq!(
            parse_bootc_install_filesystem("root-fs = \"xfs\"\n"),
            Some("xfs".to_string())
        );
        assert_eq!(
            parse_bootc_install_filesystem("[install.filesystem.root]\nroot-fs = 'btrfs'\n"),
            Some("btrfs".to_string())
        );
    }

    #[test]
    fn parse_bootc_install_filesystem_missing_key_is_none() {
        assert_eq!(
            parse_bootc_install_filesystem("[install]\nkargs = [\"quiet\"]\n"),
            None
        );
        assert_eq!(parse_bootc_install_filesystem(""), None);
    }

    #[test]
    fn assemble_wires_filesystem_expectation_from_probe() {
        let probe = ProbeFiles {
            bootc_install_config: Some("root-fs = \"xfs\"\n".to_string()),
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert_eq!(caps.filesystem_expectation.as_deref(), Some("xfs"));
    }

    #[test]
    fn compatibility_issues_empty_when_ostree_or_composefs_capable() {
        let probe = ProbeFiles {
            prepare_root: Some("[composefs]\nenabled = true\n".to_string()),
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert!(compatibility_issues(&caps).is_empty());
        assert!(is_compatible(&caps));
    }

    #[test]
    fn compatibility_issues_flags_non_ostree_image() {
        let caps = assemble(&ProbeFiles::default());
        let issues = compatibility_issues(&caps);
        assert_eq!(issues.len(), 1);
        assert!(issues[0].contains("prepare-root.conf"));
        assert!(!is_compatible(&caps));
    }

    #[test]
    fn cross_base_respects_id_like() {
        let fedora = BaseInfo {
            id: "fedora".into(),
            id_like: None,
            version_id: None,
            pkg_family: None,
        };
        let dakota = BaseInfo {
            id: "dakota".into(),
            id_like: Some("fedora".into()),
            version_id: None,
            pkg_family: None,
        };
        let centos = BaseInfo {
            id: "centos".into(),
            id_like: Some("rhel".into()),
            version_id: None,
            pkg_family: None,
        };
        assert!(!is_cross_base(&fedora, &fedora));
        assert!(!is_cross_base(&fedora, &dakota));
        assert!(!is_cross_base(&dakota, &fedora));
        assert!(is_cross_base(&fedora, &centos));
        assert!(is_cross_base(&dakota, &centos));
    }

    /// The composefs route keys on family, not bare identity: Bluefin and
    /// Dakota are cross-base to `is_cross_base` (and correctly so for the
    /// OstreeDeploy remap) yet same-family here, so the MVP path keeps its
    /// same-lineage merge; Fedora and openSUSE are the pair that must not.
    /// `ID_LIKE` decides when it can; the package-manager family decides
    /// the rest (Bluefin LTS is `centos`, Dakota `ID_LIKE=org.gnome.os`).
    #[test]
    fn lineage_table() {
        use PkgFamily::*;
        let base = |id: &str, like: Option<&str>, pkg: Option<PkgFamily>| BaseInfo {
            id: id.into(),
            id_like: like.map(Into::into),
            version_id: None,
            pkg_family: pkg,
        };
        let cases = [
            (
                "fedora",
                None,
                None,
                "fedora",
                None,
                None,
                Lineage::SameBase,
            ),
            // Same ID, even with different ID_LIKE noise.
            (
                "fedora",
                None,
                None,
                "fedora",
                Some("rhel"),
                None,
                Lineage::SameBase,
            ),
            // One side's ID_LIKE names the other's ID (either direction).
            (
                "fedora",
                None,
                None,
                "dakota",
                Some("fedora"),
                None,
                Lineage::SameFamily,
            ),
            (
                "dakota",
                Some("fedora"),
                None,
                "fedora",
                None,
                None,
                Lineage::SameFamily,
            ),
            // Both derive from the same parent: the ID_LIKE lists intersect.
            (
                "bluefin",
                Some("fedora"),
                None,
                "dakota",
                Some("fedora"),
                None,
                Lineage::SameFamily,
            ),
            (
                "centos",
                Some("rhel fedora"),
                None,
                "dakota",
                Some("fedora"),
                None,
                Lineage::SameFamily,
            ),
            // ID_LIKE contradicts nothing but proves nothing: the package
            // manager decides. The real Bluefin LTS -> Dakota pair.
            (
                "centos",
                Some("rhel fedora"),
                Some(Dnf),
                "bluefin-dakota",
                Some("org.gnome.os"),
                Some(Dnf),
                Lineage::SameFamily,
            ),
            // Same archive format, different family: rpm is not a lineage.
            (
                "fedora",
                None,
                Some(Dnf),
                "opensuse-tumbleweed",
                Some("opensuse suse"),
                Some(Zypp),
                Lineage::CrossFamily,
            ),
            (
                "bluefin",
                Some("fedora"),
                Some(Dnf),
                "opensuse-tumbleweed",
                Some("opensuse suse"),
                Some(Zypp),
                Lineage::CrossFamily,
            ),
            (
                "fedora",
                None,
                Some(Dnf),
                "debian",
                None,
                Some(Apt),
                Lineage::CrossFamily,
            ),
            (
                "ubuntu",
                Some("debian"),
                Some(Apt),
                "arch",
                None,
                Some(Pacman),
                Lineage::CrossFamily,
            ),
            // ID_LIKE overlap wins over a package-manager mismatch.
            (
                "fedora",
                None,
                Some(Dnf),
                "dakota",
                Some("fedora"),
                None,
                Lineage::SameFamily,
            ),
            // No overlap and no package-manager evidence on one side:
            // neither proven nor refuted.
            (
                "fedora",
                None,
                Some(Dnf),
                "debian",
                None,
                None,
                Lineage::Unknown,
            ),
            ("fedora", None, None, "debian", None, None, Lineage::Unknown),
            (
                "centos",
                Some("rhel fedora"),
                Some(Dnf),
                "bluefin-dakota",
                Some("org.gnome.os"),
                None,
                Lineage::Unknown,
            ),
        ];
        for (h, hl, hp, t, tl, tp, want) in cases {
            assert_eq!(
                lineage(&base(h, hl, hp), &base(t, tl, tp)),
                want,
                "{h} ({hl:?}, {hp:?}) -> {t} ({tl:?}, {tp:?})"
            );
        }
    }

    /// The package-manager fingerprint is read off directory entries, so a
    /// dangling symlink (a partial registry extraction) still counts.
    #[test]
    fn pkg_family_from_root_table() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        assert_eq!(pkg_family_from_root(root), None);
        std::fs::create_dir_all(root.join("usr/bin")).unwrap();
        assert_eq!(pkg_family_from_root(root), None);
        std::os::unix::fs::symlink("dnf5", root.join("usr/bin/dnf")).unwrap();
        assert_eq!(pkg_family_from_root(root), Some(PkgFamily::Dnf));
        std::fs::remove_file(root.join("usr/bin/dnf")).unwrap();
        std::fs::write(root.join("usr/bin/zypper"), b"").unwrap();
        assert_eq!(pkg_family_from_root(root), Some(PkgFamily::Zypp));
    }

    #[test]
    fn assemble_attaches_pkg_family_to_base() {
        let probe = ProbeFiles {
            os_release: Some("ID=fedora\n".into()),
            pkg_family: Some(PkgFamily::Dnf),
            ..Default::default()
        };
        let caps = assemble(&probe);
        assert_eq!(caps.base.as_ref().unwrap().pkg_family, Some(PkgFamily::Dnf));
        assert!(caps.to_json().contains("\"pkg_family\": \"dnf\""));
    }
}
