//! `bootc-rebase preflight`: what this computer starts from, read without
//! root and without changing anything.
//!
//! It adds no refusal rule. A package host gets [`package_host::assess`]; a
//! bootc host gets the engine's pending-transaction gate. A value that cannot
//! be read is `"unknown"` (or `null`), and a disk or update state that cannot
//! be read is a warning.

use std::fmt::Write as _;
use std::path::Path;

use serde::Serialize;

use crate::migration::os_release::read_os_release;
use crate::package_host::{self, Check, PackageHostFacts, Verdict};
use crate::preflight::PendingTransactionStatus;
use crate::preflight::system_info::{backend_from_cmdline, pending_ostree_transaction};
use crate::rebase_plan::Backend;
use crate::source_host::{self, HostKind};

#[derive(Debug, Serialize)]
pub struct HostReport {
    /// `ostree`, `composefs`, `package` or `unknown`.
    pub host: &'static str,
    pub distro: String,
    pub root_fs: String,
    pub luks: Option<bool>,
    pub lvm: Option<bool>,
    /// Where the EFI system partition is mounted.
    pub esp: String,
    #[serde(serialize_with = "verdict")]
    pub decision: Verdict,
    /// The checks behind the decision.
    #[serde(skip)]
    pub checks: Vec<Check>,
    /// The details of the checks that refused.
    pub refusals: Vec<String>,
    /// The details of the checks that warned.
    pub warnings: Vec<String>,
}

impl HostReport {
    /// The report as text.
    pub fn render(&self) -> String {
        let yes_no = |v: Option<bool>| match v {
            Some(true) => "yes",
            Some(false) => "no",
            None => "unknown",
        };
        let mut s = format!(
            "{} ({}): root {}, ESP {}\nLUKS: {}, LVM: {}\nDecision: {}\n",
            self.distro,
            self.host,
            self.root_fs,
            self.esp,
            yes_no(self.luks),
            yes_no(self.lvm),
            verdict_name(self.decision),
        );
        for c in self.checks.iter().filter(|c| c.verdict != Verdict::Ready) {
            let _ = write!(s, "{}", package_host::render_check(c));
        }
        s
    }
}

fn verdict<S: serde::Serializer>(v: &Verdict, s: S) -> Result<S::Ok, S::Error> {
    s.serialize_str(verdict_name(*v))
}

fn verdict_name(v: Verdict) -> &'static str {
    match v {
        Verdict::Ready => "ready",
        Verdict::Warning => "warning",
        Verdict::Refused => "refused",
    }
}

/// Read the live system.
pub fn gather() -> HostReport {
    let read = |path| std::fs::read_to_string(path).unwrap_or_default();
    inspect(
        Path::new("/"),
        Path::new("/sys"),
        &read("/proc/cmdline"),
        &read("/proc/self/mountinfo"),
        PackageHostFacts::gather(),
        pending_ostree_transaction,
    )
}

/// The kind of the *booted* system. A disk can hold both ostree and composefs
/// state (an interrupted or rolled-back migration), so the kernel command line
/// decides, then `/run/ostree-booted`, and only then what is on disk.
fn booted_kind(root: &Path, cmdline: &str) -> HostKind {
    match backend_from_cmdline(cmdline) {
        Some(Backend::Ostree) => HostKind::Ostree,
        Some(Backend::Composefs) => HostKind::Composefs,
        _ if root.join("run/ostree-booted").exists() => HostKind::Ostree,
        _ => source_host::detect_host_kind(root),
    }
}

/// `pending` is asked on an ostree host only; `None` means it could not tell.
fn inspect(
    root: &Path,
    sys: &Path,
    cmdline: &str,
    mountinfo: &str,
    mut facts: PackageHostFacts,
    pending: impl FnOnce() -> Option<PendingTransactionStatus>,
) -> HostReport {
    let mounted = |point| package_host::mounted_at(sys, mountinfo, point);
    let kind = booted_kind(root, cmdline);
    // On a bootc host `/` is an overlay; the disk is mounted at /sysroot.
    let disk_point = match kind {
        HostKind::Ostree | HostKind::Composefs => "/sysroot",
        _ => "/",
    };
    let disk = mounted(disk_point);
    let readable = |m: &package_host::MountFacts| package_host::layers_readable(sys, &m.source);
    let layers = disk.as_ref().filter(|m| readable(m));
    let esp = ["/efi", "/boot/efi", "/boot"]
        .into_iter()
        .find(|p| mounted(p).is_some_and(|m| m.fs_type == "vfat"));
    let check = |name, verdict, detail: String| Check {
        name,
        verdict,
        detail,
    };
    let (host, mut checks) = match kind {
        HostKind::Ostree => (
            "ostree",
            match pending() {
                Some(PendingTransactionStatus::Clean) => Vec::new(),
                Some(found) => vec![check(
                    "Pending transaction",
                    Verdict::Refused,
                    format!("{found}; complete or undeploy it first"),
                )],
                None => vec![check(
                    "Pending transaction",
                    Verdict::Warning,
                    "`ostree admin status` failed, so a pending update cannot be ruled out".into(),
                )],
            },
        ),
        HostKind::Composefs => ("composefs", Vec::new()),
        HostKind::Package(db) => {
            facts.package_db = Some(db);
            facts.root = disk.clone();
            facts.home = mounted("/home");
            facts.boot = mounted("/boot");
            facts.var = mounted("/var");
            ("package", package_host::assess(&facts, None))
        }
        HostKind::Unknown => (
            "unknown",
            vec![check(
                "System",
                Verdict::Refused,
                "neither a bootc deployment nor a package-managed system".into(),
            )],
        ),
    };
    // `assess` takes a layer it cannot read for no layer, so say so.
    let mut unread: Vec<&str> = Vec::new();
    if layers.is_none() {
        unread.push(disk_point);
    }
    if matches!(kind, HostKind::Package(_)) {
        unread.extend(
            ["/boot", "/home"]
                .into_iter()
                .filter(|p| mounted(p).is_some_and(|m| !readable(&m))),
        );
    }
    if !unread.is_empty() {
        checks.push(check(
            "Disk layers",
            Verdict::Warning,
            format!(
                "whether {} is on LUKS or LVM could not be read",
                unread.join(", ")
            ),
        ));
    }
    let details = |verdict| {
        checks
            .iter()
            .filter(|c| c.verdict == verdict)
            .map(|c| c.detail.clone())
            .collect()
    };
    let unknown = || "unknown".to_string();
    HostReport {
        host,
        distro: read_os_release(root)
            .ok()
            .map(|os| os.pretty_name)
            .filter(|name| !name.is_empty())
            .unwrap_or_else(unknown),
        root_fs: disk.as_ref().map_or_else(unknown, |m| m.fs_type.clone()),
        luks: layers.map(|m| m.on_luks),
        lvm: layers.map(|m| m.on_lvm),
        esp: esp.map_or_else(unknown, str::to_string),
        decision: package_host::decision(&checks),
        refusals: details(Verdict::Refused),
        warnings: details(Verdict::Warning),
        checks,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::package_host::SelinuxMode;

    use PendingTransactionStatus::{Clean, StagedDeployment};
    use Verdict::{Ready, Refused, Warning};

    // Device nodes stand for the disks: each has its own device number, which
    // the fixture `/sys` turns into a plain, LUKS or LVM volume.
    const PLAIN: &str = "/dev/zero";
    const LUKS: &str = "/dev/null";
    const LVM: &str = "/dev/full";
    const UNSEEN: &str = "/dev/mapper/not-visible";

    /// `(mount point, filesystem, btrfs subvolume, device)`.
    type Mount = (&'static str, &'static str, &'static str, &'static str);

    fn facts() -> PackageHostFacts {
        PackageHostFacts {
            package_db: None,
            uefi: true,
            secure_boot: Some(true),
            root: None,
            home: None,
            boot: None,
            var: None,
            root_read_only: false,
            free_root_bytes: Some(1 << 40),
            free_boot_bytes: Some(1 << 30),
            esp: None,
            package_managers_running: Vec::new(),
            pacman_lock: false,
            selinux: SelinuxMode::Enforcing,
            ext4_has_verity: Some(true),
        }
    }

    /// Inspect a fixture machine.
    fn run(
        id: &str,
        markers: &[&str],
        cmdline: &str,
        mounts: &[Mount],
        pending: Option<PendingTransactionStatus>,
    ) -> HostReport {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let write = |path: &str, text: &str| {
            std::fs::create_dir_all(root.join(path).parent().unwrap()).unwrap();
            std::fs::write(root.join(path), text).unwrap();
        };
        for marker in markers {
            write(marker, "");
        }
        write("etc/os-release", &format!("ID={id}\nPRETTY_NAME={id}\n"));
        for (dev, uuid) in [(PLAIN, ""), (LUKS, "CRYPT-LUKS2-x"), (LVM, "LVM-x")] {
            use std::os::unix::fs::MetadataExt;
            let rdev = std::fs::metadata(dev).unwrap().rdev();
            let (major, minor) = (rustix::fs::major(rdev), rustix::fs::minor(rdev));
            write(&format!("sys/dev/block/{major}:{minor}/dm/uuid"), uuid);
        }
        let mountinfo: String = mounts
            .iter()
            .map(|(point, fs, subvol, dev)| {
                format!("1 0 0:1 / {point} rw - {fs} {dev} rw,subvol=/{subvol}\n")
            })
            .collect();
        inspect(
            root,
            &root.join("sys"),
            cmdline,
            &mountinfo,
            facts(),
            || pending,
        )
    }

    const ESP: Mount = ("/boot/efi", "vfat", "", PLAIN);
    const BOOT: Mount = ("/boot", "ext4", "", PLAIN);
    const BTRFS: Mount = ("/", "btrfs", "root", PLAIN);
    const BTRFS_LUKS: Mount = ("/", "btrfs", "root", LUKS);
    const EXT4: Mount = ("/", "ext4", "", PLAIN);
    const OVERLAY: Mount = ("/", "overlay", "", UNSEEN);
    const SYSROOT: Mount = ("/sysroot", "btrfs", "root", PLAIN);

    #[test]
    fn package_hosts() {
        const DPKG: &[&str] = &["var/lib/dpkg/status"];
        const RPM: &[&str] = &["var/lib/rpm/x"];
        let no = Some(false);
        let yes = Some(true);
        // They always warn at best: the image size is not asked for.
        type Case<'a> = (
            &'a str,
            &'a [&'a str],
            &'a [Mount],
            (&'a str, Option<bool>, Option<bool>),
            Verdict,
        );
        let cases: &[Case] = &[
            ("debian", DPKG, &[EXT4, ESP], ("ext4", no, no), Warning),
            (
                "debian, LVM root",
                DPKG,
                &[("/", "ext4", "", LVM), ESP],
                ("ext4", no, yes),
                Refused,
            ),
            (
                "ubuntu",
                DPKG,
                &[EXT4, BOOT, ESP],
                ("ext4", no, no),
                Warning,
            ),
            (
                "fedora",
                RPM,
                &[BTRFS, BOOT, ESP],
                ("btrfs", no, no),
                Warning,
            ),
            (
                "fedora, btrfs+LUKS with a plaintext /boot",
                RPM,
                &[BTRFS_LUKS, BOOT, ESP],
                ("btrfs", yes, no),
                Warning,
            ),
            (
                "fedora, btrfs+LUKS with an encrypted /boot",
                RPM,
                &[BTRFS_LUKS, ("/boot", "ext4", "", LUKS), ESP],
                ("btrfs", yes, no),
                Refused,
            ),
        ];
        for &(id, markers, mounts, disk, decision) in cases {
            let r = run(id, markers, "root=UUID=1", mounts, None);
            assert_eq!((r.distro.as_str(), r.host), (id, "package"));
            assert_eq!((r.root_fs.as_str(), r.luks, r.lvm), disk, "{id}");
            assert_eq!(r.esp, "/boot/efi", "{id}");
            assert_eq!(r.decision, decision, "{id}: {:?}", r.checks);
        }
    }

    #[test]
    fn booted_system_wins_over_what_is_on_disk() {
        const BOTH: &[&str] = &["run/ostree-booted", "sysroot/composefs/x"];
        const DISK_ONLY: &[&str] = &["sysroot/composefs/x", "sysroot/ostree/deploy/x"];
        let ostree = "root=UUID=1 ostree=/ostree/boot.1/default/abc/0";
        let composefs = "root=UUID=1 composefs=6f8e";
        let mounts = [OVERLAY, SYSROOT];
        type Case<'a> = (
            &'a [&'a str],
            &'a str,
            Option<PendingTransactionStatus>,
            &'a str,
            Verdict,
        );
        let cases: [Case; 8] = [
            (BOTH, ostree, Some(StagedDeployment), "ostree", Refused),
            (BOTH, "", Some(StagedDeployment), "ostree", Refused),
            (DISK_ONLY, ostree, Some(Clean), "ostree", Ready),
            (
                DISK_ONLY,
                composefs,
                Some(StagedDeployment),
                "composefs",
                Ready,
            ),
            (&["run/ostree-booted"], "", Some(Clean), "ostree", Ready),
            (&["run/ostree-booted"], "", None, "ostree", Warning),
            (&["sysroot/composefs/x"], "", None, "composefs", Ready),
            (&["usr/x"], "", None, "unknown", Refused),
        ];
        for (markers, cmdline, pending, host, decision) in cases {
            let r = run("x", markers, cmdline, &mounts, pending);
            let why = format!("{markers:?} {cmdline:?}: {:?}", r.checks);
            // The unknown system reads `/`, which is the overlay here.
            assert_eq!((r.host, r.decision), (host, decision), "{why}");
        }
    }

    #[test]
    fn a_disk_that_cannot_be_read_is_unknown_and_warns() {
        const BOOTC: &[&str] = &["run/ostree-booted"];
        let luks = ("/sysroot", "btrfs", "root", LUKS);
        let r = run("x", BOOTC, "", &[OVERLAY, luks], Some(Clean));
        assert_eq!(
            (r.luks, r.lvm, r.decision),
            (Some(true), Some(false), Ready)
        );

        for source in [UNSEEN, "/dev/root", "/dev/urandom"] {
            let disk = ("/sysroot", "btrfs", "root", source);
            let r = run("x", BOOTC, "", &[OVERLAY, disk], Some(Clean));
            assert_eq!(
                (r.luks, r.lvm, r.decision),
                (None, None, Warning),
                "{source}"
            );
        }

        let r = run("x", BOOTC, "", &[], Some(Clean));
        assert_eq!(
            (r.root_fs.as_str(), r.luks, r.lvm, r.esp.as_str()),
            ("unknown", None, None, "unknown")
        );
        assert_eq!(r.decision, Warning);

        // A package host's /boot decides whether a LUKS root is accepted.
        let boot = ("/boot", "ext4", "", UNSEEN);
        let r = run("x", &["var/lib/rpm/x"], "", &[BTRFS_LUKS, boot, ESP], None);
        assert!(
            r.warnings.iter().any(|w| w.contains("/boot is on LUKS")),
            "{:?}",
            r.warnings
        );
    }

    #[test]
    fn text_and_json_show_why() {
        let r = run("x", &["run/ostree-booted"], "", &[], None);
        let text = r.render();
        for want in ["Decision: warning", "LUKS: unknown, LVM: unknown"] {
            assert!(text.contains(want), "{text}");
        }
        assert_eq!(text.matches("[WARNING]").count(), 2, "{text}");
        let json = serde_json::to_value(&r).unwrap();
        assert_eq!(json["decision"], "warning");
        assert_eq!(json["warnings"].as_array().unwrap().len(), 2);
        assert!(json["luks"].is_null());

        let r = run("x", &["usr/x"], "", &[EXT4], None);
        let text = r.render();
        for want in ["Decision: refused", "[REFUSED] System", "LUKS: no, LVM: no"] {
            assert!(text.contains(want), "{text}");
        }
    }
}
