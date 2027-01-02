//! Preflight for a package-managed source (issue #372, part of #370).
//!
//! A package-based install can have any disk layout, and
//! `bootc install to-existing-root` supports only some of them. Getting this
//! wrong leaves a machine that does not boot, so every check here answers
//! "ready", "warning" or "refused" before anything changes, and each refusal
//! names the fix or the issue that tracks support.
//!
//! [`PackageHostFacts`] is plain data; [`assess`] is pure, so the decision
//! table is tested without a machine. [`PackageHostFacts::gather`] reads the
//! live system.

use crate::esp_expansion::{EspPlan, EspUsage};
use serde::Serialize;
use std::path::Path;

use crate::source_host::{self, HostKind, PackageDb};

/// Root filesystems `bootc install to-existing-root` is used on
/// (docs/filesystem-support.md).
const SUPPORTED_ROOT_FS: &[&str] = &["btrfs", "xfs", "ext4"];

/// Processes that hold the package database while they run.
const PACKAGE_MANAGERS: &[&str] = &[
    "dnf",
    "dnf5",
    "dnf-3",
    "yum",
    "rpm",
    "packagekitd",
    "apt",
    "apt-get",
    "aptitude",
    "dpkg",
    "unattended-upgr",
    "pacman",
    "zypper",
    "apk",
];

/// Minimum free space needed on /boot or ESP for the target boot set (kernel,
/// initramfs, and DTB).
pub const REQUIRED_BOOT_FREE_BYTES: u64 = 200 * 1024 * 1024;

/// Free space needed on the root filesystem, from the target image's
/// compressed size: the pulled image plus the deployment written beside the
/// old system, each about 2.5 × the compressed size, plus 5 GiB of margin.
pub fn required_free_bytes(compressed_image_bytes: u64) -> u64 {
    compressed_image_bytes.saturating_mul(5) + 5 * GIB
}

const GIB: u64 = 1024 * 1024 * 1024;
const MIB: u64 = 1024 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SelinuxMode {
    Disabled,
    Permissive,
    Enforcing,
}

/// One mounted filesystem the checks look at.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize)]
pub struct MountFacts {
    pub fs_type: String,
    pub source: String,
    /// btrfs `subvol=` mount option, without the leading `/`.
    pub btrfs_subvol: Option<String>,
    /// The device stack under the mount has a dm-crypt (LUKS) layer.
    pub on_luks: bool,
    /// The device stack under the mount has an LVM logical volume.
    pub on_lvm: bool,
}

/// What the preflight knows about the host. Every field is plain data so
/// tests can build any machine.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PackageHostFacts {
    pub package_db: Option<PackageDb>,
    pub uefi: bool,
    /// `Some(true)`/`Some(false)`: the Secure Boot efivar's state. `None`:
    /// BIOS, or the efivar is unavailable or malformed
    /// (`preflight::secure_boot`).
    pub secure_boot: Option<bool>,
    pub root: Option<MountFacts>,
    /// `None`: `/home` is a directory on the root filesystem.
    pub home: Option<MountFacts>,
    /// `None`: `/boot` is a directory on the root filesystem.
    pub boot: Option<MountFacts>,
    /// `None`: `/var` is a directory on the root filesystem.
    pub var: Option<MountFacts>,
    pub root_read_only: bool,
    pub free_root_bytes: Option<u64>,
    pub free_boot_bytes: Option<u64>,
    /// The mounted ESP's size and use; `None` when it is not mounted.
    pub esp: Option<EspUsage>,
    /// An ESP is mounted, whether or not its size could be read.
    pub esp_mounted: bool,
    /// Running package managers, as `name (pid N)`.
    pub package_managers_running: Vec<String>,
    /// pacman's lock file exists (pacman holds no process lock).
    pub pacman_lock: bool,
    pub selinux: SelinuxMode,
    pub ext4_has_verity: Option<bool>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Verdict {
    Ready,
    Warning,
    Refused,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Check {
    pub name: &'static str,
    pub verdict: Verdict,
    pub detail: String,
}

fn check(name: &'static str, verdict: Verdict, detail: impl Into<String>) -> Check {
    Check {
        name,
        verdict,
        detail: detail.into(),
    }
}

fn gib(bytes: u64) -> String {
    format!("{:.1} GiB", bytes as f64 / GIB as f64)
}

/// Render a size the way an operator reads it: MiB below a gibibyte, so the
/// /boot budget does not collapse into "0.0 GiB".
fn size(bytes: u64) -> String {
    if bytes < GIB {
        format!("{:.0} MiB", bytes as f64 / MIB as f64)
    } else {
        gib(bytes)
    }
}

/// Assess `facts` for the package → ostree install. `compressed_image_bytes`
/// is the target image's size in the registry, when known.
#[allow(clippy::too_many_lines)]
pub fn assess(facts: &PackageHostFacts, compressed_image_bytes: Option<u64>) -> Vec<Check> {
    use Verdict::*;
    let mut out = Vec::new();

    out.push(match facts.package_db {
        Some(db) => check("Package manager", Ready, format!("{db} database found")),
        None => check(
            "Package manager",
            Refused,
            "no rpm, dpkg, pacman or apk database: this is not a package-managed system",
        ),
    });

    out.push(if facts.uefi {
        check("Boot mode", Ready, "UEFI")
    } else {
        check(
            "Boot mode",
            Refused,
            "legacy BIOS boot is not supported yet; UEFI comes first and BIOS follows \
             with its own E2E cell (#370)",
        )
    });

    let Some(root) = &facts.root else {
        out.push(check(
            "Root filesystem",
            Refused,
            "the root filesystem could not be read from /proc/self/mountinfo",
        ));
        return out;
    };
    out.push(if SUPPORTED_ROOT_FS.contains(&root.fs_type.as_str()) {
        check("Root filesystem", Ready, root.fs_type.clone())
    } else {
        check(
            "Root filesystem",
            Refused,
            format!(
                "{} is not supported; the root must be btrfs, xfs or ext4 \
                 (docs/filesystem-support.md)",
                root.fs_type
            ),
        )
    });

    // Encrypted and LVM roots need their own E2E cells first (#305 for LUKS).
    let stack = |m: &MountFacts| match (m.on_luks, m.on_lvm) {
        (true, true) => Some("LVM on LUKS"),
        (true, false) => Some("LUKS"),
        (false, true) => Some("LVM"),
        (false, false) => None,
    };
    out.push(match stack(root) {
        None => check("Root device", Ready, root.source.clone()),
        Some("LUKS") if facts.boot.as_ref().is_some_and(|b| !b.on_luks && !b.on_lvm) => {
            check("Root device", Ready, format!("LUKS ({})", root.source))
        }
        Some("LUKS") => check(
            "Root device",
            Refused,
            format!(
                "the root is on LUKS ({}); encrypted roots require an unencrypted /boot or ESP (#305)",
                root.source
            ),
        ),
        Some(kind) => check(
            "Root device",
            Refused,
            format!(
                "the root is on {kind} ({}); LVM roots are not supported in the first slice (#370)",
                root.source
            ),
        ),
    });

    if root.fs_type == "btrfs" {
        out.push(match &root.btrfs_subvol {
            Some(sv) if !sv.is_empty() => check(
                "btrfs subvolume",
                Ready,
                format!("root is subvolume `{sv}`"),
            ),
            _ => check(
                "btrfs subvolume",
                Refused,
                "the root is the top level of the btrfs filesystem, not a subvolume; \
                 the old and new systems cannot be kept apart (#370)",
            ),
        });
    }
    if root.fs_type == "ext4" {
        out.push(match facts.ext4_has_verity {
            Some(true) => check("ext4 fs-verity", Ready, "verity feature enabled"),
            Some(false) => check(
                "ext4 fs-verity",
                Warning,
                "root ext4 filesystem does not have the verity feature enabled, so composefs \
                 cannot seal its images with fs-verity; an OSTree migration still works. Enable \
                 it only if /sys/fs/ext4/features/verity exists, with `tune2fs -O verity \
                 <device>` offline from a live image: a kernel without fs-verity support \
                 cannot mount such a filesystem for writing",
            ),
            None => check(
                "ext4 fs-verity",
                Warning,
                "the root ext4 feature list could not be read (tune2fs missing or failed), \
                 so whether composefs can seal its images with fs-verity is unknown",
            ),
        });
    }

    out.push(match &facts.boot {
        None if stack(root).is_some() => check(
            "/boot",
            Refused,
            "/boot is on the encrypted root; bootc needs a readable /boot (#305)",
        ),
        None => check("/boot", Ready, "a directory on the root filesystem"),
        Some(b) if stack(b).is_some() => check(
            "/boot",
            Refused,
            format!(
                "/boot is on {} ({}); it must be readable by the firmware's loader",
                stack(b).unwrap_or_default(),
                b.source
            ),
        ),
        Some(b) => check(
            "/boot",
            Ready,
            format!("separate {} filesystem ({})", b.fs_type, b.source),
        ),
    });
    if facts.boot.is_some() {
        out.push(match facts.free_boot_bytes {
            Some(free) if free >= REQUIRED_BOOT_FREE_BYTES => check(
                "/boot free space",
                Ready,
                format!(
                    "{} free on /boot (about {} needed)",
                    size(free),
                    size(REQUIRED_BOOT_FREE_BYTES)
                ),
            ),
            Some(free) => check(
                "/boot free space",
                Refused,
                format!(
                    "{} free on /boot, about {} needed for the target boot set (kernel, \
                     initramfs and DTB). Free up space on /boot and run again.",
                    size(free),
                    size(REQUIRED_BOOT_FREE_BYTES)
                ),
            ),
            None => check(
                "/boot free space",
                Warning,
                format!(
                    "free space on /boot could not be read; the target boot set needs \
                     about {} free",
                    size(REQUIRED_BOOT_FREE_BYTES)
                ),
            ),
        });
    }

    // Advisory only. `assess` gates the package -> ostree route, which boots
    // with GRUB and keeps kernels on /boot, so a small ESP must not block it.
    // The ESP matters for a later ostree -> composefs conversion. An ESP
    // mounted at /boot is already gated by the /boot free-space check.
    if let Some(esp) = facts.esp {
        let boot_set = crate::esp_expansion::ESTIMATED_BOOT_SET_BYTES;
        let free = esp.free_bytes();
        out.push(match crate::esp_expansion::plan(esp, boot_set, None) {
            EspPlan::OperatorIntervention { grow_bytes, .. } => check(
                "ESP free space",
                Warning,
                format!(
                    "the {} ESP has {} free, which cannot hold two composefs boot sets \
                     (about {} each: the target and one for the next update or rollback); \
                     it needs to be {} larger. This does not block this migration, which \
                     keeps kernels on /boot. It matters for a later ostree -> composefs \
                     conversion, which keeps boot sets on the ESP. Grow the ESP by at \
                     least {} with its PARTUUID and volume UUID unchanged before then. \
                     The migration does not resize it.",
                    size(esp.total_bytes),
                    size(free),
                    size(boot_set),
                    size(grow_bytes),
                    size(grow_bytes)
                ),
            ),
            _ => check(
                "ESP free space",
                Ready,
                format!(
                    "{} free on the ESP (two boot sets of about {} fit)",
                    size(free),
                    size(boot_set)
                ),
            ),
        });
    }

    if facts.esp_mounted && facts.esp.is_none() {
        out.push(check(
            "ESP free space",
            Warning,
            format!(
                "free space on the ESP could not be read; a later ostree -> composefs \
                 conversion keeps the target boot set on it (about {}) and one more for \
                 the next update or rollback. This does not block this migration.",
                size(crate::esp_expansion::ESTIMATED_BOOT_SET_BYTES)
            ),
        ));
    }

    out.push(match &facts.home {
        None => check(
            "/home",
            Ready,
            "a directory on the root filesystem; it moves to /var/home at commit",
        ),
        Some(h) if stack(h).is_some() => check(
            "/home",
            Refused,
            format!(
                "/home is on {} ({}); not supported in the first slice (#370)",
                stack(h).unwrap_or_default(),
                h.source
            ),
        ),
        Some(h) => match &h.btrfs_subvol {
            Some(sv) => check(
                "/home",
                Ready,
                format!("btrfs subvolume `{sv}`; mounted at /var/home after the migration"),
            ),
            None => check(
                "/home",
                Ready,
                format!(
                    "separate {} filesystem ({}); mounted at /var/home after the migration",
                    h.fs_type, h.source
                ),
            ),
        },
    });

    out.push(if facts.root_read_only {
        check(
            "Root writable",
            Refused,
            "the root filesystem is mounted read-only",
        )
    } else {
        check("Root writable", Ready, "read-write")
    });

    out.push(match (facts.free_root_bytes, compressed_image_bytes) {
        (Some(free), Some(img)) => {
            let need = required_free_bytes(img);
            if free >= need {
                check(
                    "Free space",
                    Ready,
                    format!("{} free, about {} needed", gib(free), gib(need)),
                )
            } else {
                check(
                    "Free space",
                    Refused,
                    format!(
                        "{} free on the root filesystem, about {} needed (the image is \
                         {} compressed; the deployment is written beside the old system). \
                         Free up space and run again.",
                        gib(free),
                        gib(need),
                        gib(img)
                    ),
                )
            }
        }
        (Some(free), None) => check(
            "Free space",
            Warning,
            format!(
                "{} free; the target image size is unknown, so the need is not checked",
                gib(free)
            ),
        ),
        (None, _) => check(
            "Free space",
            Warning,
            "the free space on the root filesystem could not be read",
        ),
    });

    let mut busy = facts.package_managers_running.clone();
    if facts.pacman_lock {
        busy.push("pacman lock /var/lib/pacman/db.lck".into());
    }
    out.push(if busy.is_empty() {
        check(
            "Package transaction",
            Ready,
            "no package manager is running",
        )
    } else {
        check(
            "Package transaction",
            Refused,
            format!(
                "a package manager is busy ({}); let it finish, then run again",
                busy.join(", ")
            ),
        )
    });

    out.push(match facts.selinux {
        SelinuxMode::Disabled => check(
            "SELinux",
            Warning,
            "disabled on this system; if the target enforces SELinux, every carried file \
             is relabelled on the first boot, which takes a while",
        ),
        SelinuxMode::Permissive => check("SELinux", Ready, "permissive"),
        SelinuxMode::Enforcing => check("SELinux", Ready, "enforcing"),
    });

    out
}

/// The worst verdict in `checks`.
pub fn decision(checks: &[Check]) -> Verdict {
    checks
        .iter()
        .map(|c| c.verdict)
        .max()
        .unwrap_or(Verdict::Ready)
}

pub fn render(checks: &[Check]) -> String {
    let mut s = String::from("=== Package host readiness ===\n");
    for c in checks {
        s.push_str(&render_check(c));
    }
    s
}

/// One check as a line of a report.
pub(crate) fn render_check(c: &Check) -> String {
    let tag = match c.verdict {
        Verdict::Ready => "ok",
        Verdict::Warning => "WARNING",
        Verdict::Refused => "REFUSED",
    };
    format!("  [{tag}] {}: {}\n", c.name, c.detail)
}

/// One line of /proc/self/mountinfo, for the fields the checks use.
#[derive(Debug, Clone, PartialEq, Eq)]
struct MountInfoLine {
    mount_point: String,
    options: String,
    fs_type: String,
    source: String,
    super_options: String,
}

/// mountinfo(5): `id parent maj:min root mount-point options [optional...] -
/// fstype source super-options`. Octal escapes (`\040`) are decoded.
fn parse_mountinfo(text: &str) -> Vec<MountInfoLine> {
    let unescape = |s: &str| {
        let mut out = String::new();
        let b = s.as_bytes();
        let mut i = 0;
        while i < b.len() {
            if b[i] == b'\\'
                && i + 3 < b.len()
                && b[i + 1..i + 4].iter().all(|c| (b'0'..=b'7').contains(c))
            {
                let v = u8::from_str_radix(&s[i + 1..i + 4], 8).unwrap_or(b'?');
                out.push(v as char);
                i += 4;
            } else {
                out.push(b[i] as char);
                i += 1;
            }
        }
        out
    };
    text.lines()
        .filter_map(|line| {
            let (pre, post) = line.split_once(" - ")?;
            let pre: Vec<&str> = pre.split(' ').collect();
            let post: Vec<&str> = post.split(' ').collect();
            Some(MountInfoLine {
                mount_point: unescape(pre.get(4)?),
                options: pre.get(5)?.to_string(),
                fs_type: post.first()?.to_string(),
                source: unescape(post.get(1)?),
                super_options: post.get(2).unwrap_or(&"").to_string(),
            })
        })
        .collect()
}

/// The last mount at `point` (the visible one, when mounts are stacked).
fn mount_at<'a>(mounts: &'a [MountInfoLine], point: &str) -> Option<&'a MountInfoLine> {
    mounts.iter().rev().find(|m| m.mount_point == point)
}

fn btrfs_subvol(super_options: &str) -> Option<String> {
    super_options
        .split(',')
        .find_map(|o| o.strip_prefix("subvol="))
        .map(|s| s.trim_start_matches('/').to_string())
}

/// The device-mapper layers under block device `maj:min`, read from
/// `/sys/dev/block/<maj:min>/dm/uuid` and its `slaves`, recursively.
/// Returns (luks, lvm).
fn dm_stack(sys: &Path, majmin: &str, depth: u8) -> (bool, bool) {
    if depth > 8 {
        return (false, false);
    }
    let dev = sys.join("dev/block").join(majmin);
    let uuid = std::fs::read_to_string(dev.join("dm/uuid")).unwrap_or_default();
    let mut luks = uuid.starts_with("CRYPT-");
    let mut lvm = uuid.starts_with("LVM-");
    if let Ok(slaves) = std::fs::read_dir(dev.join("slaves")) {
        for slave in slaves.flatten() {
            if let Ok(mm) = std::fs::read_to_string(slave.path().join("dev")) {
                let (l, v) = dm_stack(sys, mm.trim(), depth + 1);
                luks |= l;
                lvm |= v;
            }
        }
    }
    (luks, lvm)
}

pub(crate) fn source_majmin(source: &str) -> Option<String> {
    use std::os::unix::fs::MetadataExt;
    let rdev = std::fs::metadata(source).ok()?.rdev();
    Some(format!(
        "{}:{}",
        rustix::fs::major(rdev),
        rustix::fs::minor(rdev)
    ))
}

fn mount_facts(sys: &Path, m: &MountInfoLine) -> MountFacts {
    let (on_luks, on_lvm) = source_majmin(&m.source)
        .map(|mm| dm_stack(sys, &mm, 0))
        .unwrap_or_default();
    MountFacts {
        fs_type: m.fs_type.clone(),
        source: m.source.clone(),
        btrfs_subvol: (m.fs_type == "btrfs")
            .then(|| btrfs_subvol(&m.super_options))
            .flatten(),
        on_luks,
        on_lvm,
    }
}

/// The filesystem mounted at `point` in a mountinfo text.
pub(crate) fn mounted_at(sys: &Path, mountinfo: &str, point: &str) -> Option<MountFacts> {
    mount_at(&parse_mountinfo(mountinfo), point).map(|m| mount_facts(sys, m))
}

/// Whether the layers under `source` can be read at all. When not,
/// [`MountFacts::on_luks`] and `on_lvm` are `false` without meaning "no".
pub(crate) fn layers_readable(sys: &Path, source: &str) -> bool {
    source_majmin(source).is_some_and(|mm| sys.join("dev/block").join(mm).exists())
}

/// `name (pid N)` for every running process whose comm is a package manager.
fn running_package_managers(proc_root: &Path) -> Vec<String> {
    let Ok(entries) = std::fs::read_dir(proc_root) else {
        return Vec::new();
    };
    let mut found: Vec<(u32, String)> = entries
        .flatten()
        .filter_map(|e| {
            let pid: u32 = e.file_name().to_str()?.parse().ok()?;
            let comm = std::fs::read_to_string(e.path().join("comm")).ok()?;
            let comm = comm.trim().to_string();
            if !PACKAGE_MANAGERS.contains(&comm.as_str()) {
                return None;
            }
            // comm is cut to 15 bytes: Ubuntu's idle
            // `unattended-upgrade-shutdown --wait-for-signal` daemon, which
            // runs on every boot, shares `unattended-upgr` with a real run.
            let cmdline = std::fs::read(e.path().join("cmdline")).unwrap_or_default();
            if String::from_utf8_lossy(&cmdline).contains("unattended-upgrade-shutdown") {
                return None;
            }
            Some((pid, comm))
        })
        .collect();
    found.sort();
    found
        .into_iter()
        .map(|(pid, comm)| format!("{comm} (pid {pid})"))
        .collect()
}

impl PackageHostFacts {
    /// Read the live system.
    pub fn gather() -> Self {
        let mountinfo = std::fs::read_to_string("/proc/self/mountinfo").unwrap_or_default();
        let mounts = parse_mountinfo(&mountinfo);
        let sys = Path::new("/sys");
        let root_line = mount_at(&mounts, "/");
        // Only a separate filesystem counts; a btrfs subvolume of the root's
        // own filesystem mounted at /home is still a separate mount.
        let separate = |point: &str| mount_at(&mounts, point).map(|m| mount_facts(sys, m));
        let package_db = match source_host::detect_host_kind(Path::new("/")) {
            HostKind::Package(db) => Some(db),
            _ => None,
        };
        let selinux = match std::fs::read_to_string("/sys/fs/selinux/enforce") {
            Ok(v) if v.trim() == "1" => SelinuxMode::Enforcing,
            Ok(_) => SelinuxMode::Permissive,
            Err(_) => SelinuxMode::Disabled,
        };
        let uefi = Path::new("/sys/firmware/efi").exists();
        // Secure Boot is a UEFI concept; on BIOS the efivar simply does not
        // exist, so only probe it when UEFI, rather than reporting a BIOS
        // host as "efivar unavailable" indistinguishably from a UEFI one
        // whose firmware actually hides it.
        let secure_boot = uefi
            .then(|| {
                crate::preflight::secure_boot::read_from_efivars(Path::new(
                    "/sys/firmware/efi/efivars",
                ))
                .enabled
            })
            .flatten();
        let esp_point = esp_mount_point(&mountinfo);
        PackageHostFacts {
            package_db,
            uefi,
            secure_boot,
            root: root_line.map(|m| mount_facts(sys, m)),
            home: separate("/home"),
            boot: separate("/boot"),
            var: separate("/var"),
            root_read_only: root_line.is_some_and(|m| m.options.split(',').any(|o| o == "ro")),
            free_root_bytes: crate::preflight::system_info::get_free_space("/").ok(),
            free_boot_bytes: crate::preflight::system_info::get_free_space("/boot").ok(),
            esp: esp_point.and_then(|point| esp_usage(Path::new(point))),
            esp_mounted: esp_point.is_some(),
            package_managers_running: running_package_managers(Path::new("/proc")),
            pacman_lock: Path::new("/var/lib/pacman/db.lck").exists(),
            selinux,
            ext4_has_verity: root_line.and_then(|m| {
                if m.fs_type == "ext4" {
                    check_ext4_verity(&m.source)
                } else {
                    None
                }
            }),
        }
    }
}

/// Where the ESP is mounted: the first of `/efi`, `/boot/efi` and `/boot`
/// that holds a vfat filesystem. The same places the host report looks in.
pub(crate) fn esp_mount_point(mountinfo: &str) -> Option<&'static str> {
    let mounts = parse_mountinfo(mountinfo);
    ESP_MOUNT_CANDIDATES
        .into_iter()
        .find(|p| mount_at(&mounts, p).is_some_and(|m| m.fs_type == "vfat"))
}

const ESP_MOUNT_CANDIDATES: [&str; 3] = ["/efi", "/boot/efi", "/boot"];

/// Size and use of the ESP mounted at `path`.
fn esp_usage(path: &Path) -> Option<EspUsage> {
    let st = rustix::fs::statvfs(path).ok()?;
    Some(esp_usage_from_blocks(
        st.f_frsize,
        st.f_bsize,
        st.f_blocks,
        st.f_bfree,
    ))
}

/// statvfs counts in fragments of `frsize` bytes (`bsize` when that is 0).
fn esp_usage_from_blocks(frsize: u64, bsize: u64, blocks: u64, free_blocks: u64) -> EspUsage {
    let block = if frsize > 0 { frsize } else { bsize };
    EspUsage {
        total_bytes: block.saturating_mul(blocks),
        used_bytes: block.saturating_mul(blocks.saturating_sub(free_blocks)),
    }
}

fn check_ext4_verity(dev: &str) -> Option<bool> {
    let output = std::process::Command::new("tune2fs")
        .args(["-l", dev])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    for line in stdout.lines() {
        if let Some(features) = line.strip_prefix("Filesystem features:") {
            return Some(features.split_whitespace().any(|f| f == "verity"));
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mount(fs: &str, source: &str) -> MountFacts {
        MountFacts {
            fs_type: fs.into(),
            source: source.into(),
            ..Default::default()
        }
    }

    /// Fedora Workstation's default: btrfs `root` and `home` subvolumes,
    /// ext4 /boot, UEFI.
    fn fedora() -> PackageHostFacts {
        PackageHostFacts {
            package_db: Some(PackageDb::Rpm),
            uefi: true,
            secure_boot: Some(true),
            root: Some(MountFacts {
                btrfs_subvol: Some("root".into()),
                ..mount("btrfs", "/dev/nvme0n1p3")
            }),
            home: Some(MountFacts {
                btrfs_subvol: Some("home".into()),
                ..mount("btrfs", "/dev/nvme0n1p3")
            }),
            boot: Some(mount("ext4", "/dev/nvme0n1p2")),
            var: None,
            root_read_only: false,
            free_root_bytes: Some(200 * GIB),
            free_boot_bytes: Some(GIB),
            esp: None,
            esp_mounted: false,
            package_managers_running: vec![],
            pacman_lock: false,
            selinux: SelinuxMode::Enforcing,
            ext4_has_verity: Some(true),
        }
    }

    fn check_named<'a>(checks: &'a [Check], name: &str) -> &'a Check {
        checks
            .iter()
            .find(|c| c.name == name)
            .unwrap_or_else(|| panic!("no check {name}: {checks:?}"))
    }

    fn verdict_of(checks: &[Check], name: &str) -> Verdict {
        check_named(checks, name).verdict
    }

    #[test]
    fn fedora_default_layout_is_ready() {
        let checks = assess(&fedora(), Some(4 * GIB));
        assert_eq!(decision(&checks), Verdict::Ready, "{}", render(&checks));
    }

    #[test]
    fn refusal_table() {
        type Mutate = fn(&mut PackageHostFacts);
        let cases: &[(&str, Mutate, &str, &str)] = &[
            ("bios", |f| f.uefi = false, "Boot mode", "#370"),
            (
                "no db",
                |f| f.package_db = None,
                "Package manager",
                "not a package-managed",
            ),
            (
                "zfs root",
                |f| f.root = Some(mount("zfs", "rpool/ROOT")),
                "Root filesystem",
                "btrfs, xfs or ext4",
            ),
            (
                "luks root without separate boot",
                |f| {
                    f.root = Some(MountFacts {
                        on_luks: true,
                        ..mount("xfs", "/dev/mapper/luks-1")
                    });
                    f.home = None;
                    f.boot = None;
                },
                "Root device",
                "#305",
            ),
            (
                "lvm root",
                |f| {
                    f.root = Some(MountFacts {
                        on_lvm: true,
                        ..mount("ext4", "/dev/mapper/vg-root")
                    });
                    f.home = None;
                },
                "Root device",
                "LVM",
            ),
            (
                "luks root without separate /boot",
                |f| {
                    f.root = Some(MountFacts {
                        on_luks: true,
                        ..mount("ext4", "/dev/mapper/luks-1")
                    });
                    f.boot = None;
                },
                "/boot",
                "readable /boot",
            ),
            (
                "btrfs top-level root",
                |f| f.root.as_mut().unwrap().btrfs_subvol = Some(String::new()),
                "btrfs subvolume",
                "top level",
            ),
            (
                "/home on luks",
                |f| {
                    f.home = Some(MountFacts {
                        on_luks: true,
                        ..mount("ext4", "/dev/mapper/home")
                    })
                },
                "/home",
                "LUKS",
            ),
            (
                "read-only root",
                |f| f.root_read_only = true,
                "Root writable",
                "read-only",
            ),
            (
                "too little space",
                |f| f.free_root_bytes = Some(10 * GIB),
                "Free space",
                "Free up space",
            ),
            (
                "dnf running",
                |f| f.package_managers_running = vec!["dnf (pid 42)".into()],
                "Package transaction",
                "dnf (pid 42)",
            ),
            (
                "pacman lock",
                |f| f.pacman_lock = true,
                "Package transaction",
                "db.lck",
            ),
        ];
        for (label, mutate, name, needle) in cases {
            let mut f = fedora();
            mutate(&mut f);
            let checks = assess(&f, Some(4 * GIB));
            let c = checks
                .iter()
                .find(|c| c.name == *name)
                .unwrap_or_else(|| panic!("{label}: no check {name}"));
            assert_eq!(c.verdict, Verdict::Refused, "{label}: {}", render(&checks));
            assert!(
                c.detail.contains(needle),
                "{label}: {:?} lacks {needle:?}",
                c.detail
            );
            assert_eq!(decision(&checks), Verdict::Refused, "{label}");
        }
    }

    #[test]
    fn warnings_do_not_refuse() {
        let mut f = fedora();
        f.selinux = SelinuxMode::Disabled;
        let checks = assess(&f, None);
        assert_eq!(verdict_of(&checks, "SELinux"), Verdict::Warning);
        assert_eq!(verdict_of(&checks, "Free space"), Verdict::Warning);
        assert_eq!(decision(&checks), Verdict::Warning);
    }

    #[test]
    fn plain_layouts_are_ready() {
        // ext4 root with /home and /boot as directories (Ubuntu, Arch).
        let mut f = fedora();
        f.package_db = Some(PackageDb::Dpkg);
        f.root = Some(mount("ext4", "/dev/sda2"));
        f.home = None;
        f.boot = None;
        f.selinux = SelinuxMode::Permissive;
        let checks = assess(&f, Some(3 * GIB));
        assert_eq!(decision(&checks), Verdict::Ready, "{}", render(&checks));
        assert!(!checks.iter().any(|c| c.name == "btrfs subvolume"));
    }

    #[test]
    fn free_space_need_scales_with_the_image() {
        assert_eq!(required_free_bytes(4 * GIB), 25 * GIB);
        let mut f = fedora();
        f.free_root_bytes = Some(25 * GIB);
        assert_eq!(
            verdict_of(&assess(&f, Some(4 * GIB)), "Free space"),
            Verdict::Ready
        );
        f.free_root_bytes = Some(25 * GIB - 1);
        assert_eq!(
            verdict_of(&assess(&f, Some(4 * GIB)), "Free space"),
            Verdict::Refused
        );
    }

    #[test]
    fn mountinfo_parsing() {
        let text = "\
22 1 0:33 /root / rw,relatime shared:1 - btrfs /dev/nvme0n1p3 rw,seclabel,compress=zstd:1,subvol=/root
40 22 259:2 / /boot rw,relatime shared:2 - ext4 /dev/nvme0n1p2 rw,seclabel
41 22 0:33 /home /home rw,relatime shared:3 - btrfs /dev/nvme0n1p3 rw,subvol=/home
42 22 0:50 / /mnt/my\\040disk ro,relatime - vfat /dev/sdb1 ro
";
        let m = parse_mountinfo(text);
        assert_eq!(m.len(), 4);
        let root = mount_at(&m, "/").unwrap();
        assert_eq!(root.fs_type, "btrfs");
        assert_eq!(btrfs_subvol(&root.super_options).as_deref(), Some("root"));
        assert_eq!(mount_at(&m, "/boot").unwrap().source, "/dev/nvme0n1p2");
        assert_eq!(
            btrfs_subvol(&mount_at(&m, "/home").unwrap().super_options).as_deref(),
            Some("home")
        );
        let usb = mount_at(&m, "/mnt/my disk").unwrap();
        assert!(usb.options.split(',').any(|o| o == "ro"));
        assert!(mount_at(&m, "/var").is_none());
    }

    #[test]
    fn dm_stack_finds_lvm_on_luks() {
        let dir = tempfile::tempdir().unwrap();
        let sys = dir.path();
        let dev = |mm: &str, uuid: &str, slaves: &[(&str, &str)]| {
            let d = sys.join("dev/block").join(mm);
            std::fs::create_dir_all(d.join("dm")).unwrap();
            std::fs::write(d.join("dm/uuid"), uuid).unwrap();
            std::fs::create_dir_all(d.join("slaves")).unwrap();
            for (name, slave_mm) in slaves {
                let s = d.join("slaves").join(name);
                std::fs::create_dir_all(&s).unwrap();
                std::fs::write(s.join("dev"), format!("{slave_mm}\n")).unwrap();
            }
        };
        dev("253:0", "CRYPT-LUKS2-abc-luks-abc", &[]);
        dev("253:1", "LVM-xyz", &[("dm-0", "253:0")]);
        dev("253:2", "", &[]);
        assert_eq!(dm_stack(sys, "253:1", 0), (true, true));
        assert_eq!(dm_stack(sys, "253:0", 0), (true, false));
        assert_eq!(dm_stack(sys, "253:2", 0), (false, false));
        assert_eq!(dm_stack(sys, "8:1", 0), (false, false));
    }

    #[test]
    fn package_managers_are_found_by_comm() {
        let dir = tempfile::tempdir().unwrap();
        for (pid, comm, cmdline) in [
            ("1", "systemd", "/usr/lib/systemd/systemd"),
            ("42", "dnf5", "dnf5\0upgrade"),
            ("7", "apt-get", "apt-get\0install"),
            ("x", "dnf", "dnf"),
            (
                "864",
                "unattended-upgr",
                "/usr/bin/python3\0/usr/share/unattended-upgrades/unattended-upgrade-shutdown\0--wait-for-signal",
            ),
            (
                "900",
                "unattended-upgr",
                "/usr/bin/python3\0/usr/bin/unattended-upgrade",
            ),
        ] {
            std::fs::create_dir_all(dir.path().join(pid)).unwrap();
            std::fs::write(dir.path().join(pid).join("comm"), format!("{comm}\n")).unwrap();
            std::fs::write(dir.path().join(pid).join("cmdline"), cmdline).unwrap();
        }
        // The idle shutdown helper (864) is not a transaction; a real
        // unattended-upgrade run (900) is.
        assert_eq!(
            running_package_managers(dir.path()),
            vec![
                "apt-get (pid 7)".to_string(),
                "dnf5 (pid 42)".to_string(),
                "unattended-upgr (pid 900)".to_string()
            ]
        );
    }

    #[test]
    fn apk_host_is_ready() {
        let mut f = fedora();
        f.package_db = Some(PackageDb::Apk);
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "Package manager"), Verdict::Ready);
    }

    #[test]
    fn luks_root_with_unencrypted_boot_is_ready() {
        let mut f = fedora();
        f.root = Some(MountFacts {
            on_luks: true,
            ..mount("ext4", "/dev/mapper/root")
        });
        f.boot = Some(mount("vfat", "/dev/nvme0n1p1"));
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "Root device"), Verdict::Ready);
    }

    #[test]
    fn boot_free_space_refusal_reads_in_mib() {
        let mut f = fedora();
        f.free_boot_bytes = Some(50 * MIB); // 50 MiB < 200 MiB
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "/boot free space");
        assert_eq!(c.verdict, Verdict::Refused);
        assert!(
            c.detail
                .starts_with("50 MiB free on /boot, about 200 MiB needed"),
            "MiB-scale sizes must not collapse into GiB: {:?}",
            c.detail
        );
    }

    #[test]
    fn esp_short_of_a_second_boot_set_warns() {
        let mut f = fedora();
        f.esp = Some(EspUsage {
            total_bytes: 500 * MIB,
            used_bytes: 249 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "ESP free space");
        assert_eq!(c.verdict, Verdict::Warning);
        f.esp = Some(EspUsage {
            total_bytes: 1270 * MIB,
            used_bytes: 249 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "ESP free space"), Verdict::Ready);
        f.esp = None;
        assert!(
            assess(&f, Some(4 * GIB))
                .iter()
                .all(|c| c.name != "ESP free space")
        );
    }

    #[test]
    fn esp_short_of_the_first_boot_set_warns() {
        let mut f = fedora();
        // 100 MiB ESP, as on many x86 machines: no room for one boot set.
        f.esp = Some(EspUsage {
            total_bytes: 100 * MIB,
            used_bytes: 20 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "ESP free space"), Verdict::Warning);
        // One boot set fits exactly, but not two.
        f.esp = Some(EspUsage {
            total_bytes: 400 * MIB,
            used_bytes: 188 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "ESP free space"), Verdict::Warning);
        // Less than one boot set.
        f.esp = Some(EspUsage {
            total_bytes: 400 * MIB,
            used_bytes: 189 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        assert_eq!(verdict_of(&checks, "ESP free space"), Verdict::Warning);
    }

    #[test]
    fn small_esp_does_not_refuse_an_otherwise_ready_host() {
        let mut f = fedora();
        f.esp = Some(EspUsage {
            total_bytes: 100 * MIB,
            used_bytes: 20 * MIB,
        });
        let checks = assess(&f, Some(4 * GIB));
        assert_ne!(decision(&checks), Verdict::Refused, "{}", render(&checks));
        assert_eq!(decision(&checks), Verdict::Warning);
    }

    #[test]
    fn esp_is_found_at_each_place_a_host_mounts_it() {
        let line = |point: &str, fs: &str| {
            format!("30 22 259:1 / {point} rw,relatime - {fs} /dev/nvme0n1p1 rw\n")
        };
        for (point, found) in [
            ("/efi", Some("/efi")),
            ("/boot/efi", Some("/boot/efi")),
            ("/boot", Some("/boot")),
            ("/mnt/usb", None),
        ] {
            let info = format!("{}{}", line("/", "ext4"), line(point, "vfat"));
            assert_eq!(esp_mount_point(&info), found, "{point}");
        }
        // Only a vfat mount is an ESP.
        let info = format!("{}{}", line("/", "xfs"), line("/boot", "ext4"));
        assert_eq!(esp_mount_point(&info), None);
        // `/efi` wins over `/boot/efi`, as in the host report.
        let info = format!("{}{}", line("/boot/efi", "vfat"), line("/efi", "vfat"));
        assert_eq!(esp_mount_point(&info), Some("/efi"));
    }

    #[test]
    fn esp_usage_from_statvfs_counts_blocks_and_does_not_overflow() {
        // 4096-byte blocks: 128000 blocks are 500 MiB, 63744 of them used.
        assert_eq!(
            esp_usage_from_blocks(4096, 512, 128_000, 128_000 - 63_744),
            EspUsage {
                total_bytes: 500 * MIB,
                used_bytes: 249 * MIB
            }
        );
        // No fragment size: the block size is used.
        assert_eq!(esp_usage_from_blocks(0, 512, 2048, 2048).total_bytes, MIB);
        let huge = esp_usage_from_blocks(u64::MAX, 1, u64::MAX, 0);
        assert_eq!(huge.total_bytes, u64::MAX);
        assert_eq!(huge.used_bytes, u64::MAX);
    }

    #[test]
    fn unreadable_esp_space_warns_instead_of_skipping_the_check() {
        let mut f = fedora();
        f.esp_mounted = true;
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "ESP free space");
        assert_eq!(c.verdict, Verdict::Warning);
        assert_eq!(decision(&checks), Verdict::Warning);
    }

    #[test]
    fn unreadable_boot_free_space_warns_instead_of_passing() {
        let mut f = fedora();
        f.free_boot_bytes = None;
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "/boot free space");
        assert_eq!(c.verdict, Verdict::Warning);
        assert!(c.detail.contains("200 MiB"), "{:?}", c.detail);
        assert_eq!(decision(&checks), Verdict::Warning);
    }

    #[test]
    fn sizes_switch_from_mib_to_gib_at_one_gibibyte() {
        assert_eq!(size(0), "0 MiB");
        assert_eq!(size(REQUIRED_BOOT_FREE_BYTES), "200 MiB");
        assert_eq!(size(GIB - MIB), "1023 MiB");
        assert_eq!(size(GIB), "1.0 GiB");
        assert_eq!(size(3 * GIB / 2), "1.5 GiB");
    }

    #[test]
    fn ext4_verity_warning() {
        let mut f = fedora();
        f.root = Some(mount("ext4", "/dev/nvme0n1p3"));
        f.ext4_has_verity = Some(false);
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "ext4 fs-verity");
        assert_eq!(c.verdict, Verdict::Warning);
        assert!(
            c.detail.contains("offline from a live image"),
            "advice must be followable on a mounted root: {:?}",
            c.detail
        );
    }

    #[test]
    fn unreadable_ext4_verity_warns_instead_of_passing() {
        let mut f = fedora();
        f.root = Some(mount("ext4", "/dev/nvme0n1p3"));
        f.ext4_has_verity = None;
        let checks = assess(&f, Some(4 * GIB));
        let c = check_named(&checks, "ext4 fs-verity");
        assert_eq!(c.verdict, Verdict::Warning);
        assert!(
            c.detail.contains("could not be read"),
            "an unreadable feature list must say so: {:?}",
            c.detail
        );
    }
}
