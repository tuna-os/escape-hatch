//! `bootc-rebase preflight`: what this computer starts from, read without
//! root and without changing anything.
//!
//! It adds no refusal rule. A package host gets [`package_host::assess`]; a
//! bootc host gets the engine's pending-transaction gate. A value that cannot
//! be read is `"unknown"` (or `null`).

use std::path::Path;

use serde::Serialize;

use crate::migration::os_release::read_os_release;
use crate::package_host::{self, Check, PackageHostFacts, Verdict};
use crate::preflight::{PendingTransactionStatus, check_pending_ostree_transaction};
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
}

fn verdict<S: serde::Serializer>(v: &Verdict, s: S) -> Result<S::Ok, S::Error> {
    s.serialize_str(match v {
        Verdict::Ready => "ready",
        Verdict::Warning => "warning",
        Verdict::Refused => "refused",
    })
}

/// Read the live system.
pub fn gather() -> HostReport {
    let root = Path::new("/");
    let pending = match source_host::detect_host_kind(root) {
        HostKind::Ostree => check_pending_ostree_transaction(),
        _ => PendingTransactionStatus::Clean,
    };
    let mountinfo = std::fs::read_to_string("/proc/self/mountinfo").unwrap_or_default();
    let facts = PackageHostFacts::gather();
    inspect(root, Path::new("/sys"), &mountinfo, facts, pending)
}

fn inspect(
    root: &Path,
    sys: &Path,
    mountinfo: &str,
    mut facts: PackageHostFacts,
    pending: PendingTransactionStatus,
) -> HostReport {
    let mounted = |point| package_host::mounted_at(sys, mountinfo, point);
    let kind = source_host::detect_host_kind(root);
    // On a bootc host `/` is an overlay; the disk is mounted at /sysroot.
    let disk = mounted(match kind {
        HostKind::Ostree | HostKind::Composefs => "/sysroot",
        _ => "/",
    });
    let esp = ["/efi", "/boot/efi", "/boot"]
        .into_iter()
        .find(|p| mounted(p).is_some_and(|m| m.fs_type == "vfat"));
    let refused = |name, detail: String| {
        vec![Check {
            name,
            verdict: Verdict::Refused,
            detail,
        }]
    };
    let (host, checks) = match kind {
        HostKind::Ostree if pending != PendingTransactionStatus::Clean => (
            "ostree",
            refused(
                "Pending transaction",
                format!("{pending}; complete or undeploy it first"),
            ),
        ),
        HostKind::Ostree => ("ostree", Vec::new()),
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
            refused(
                "System",
                "neither a bootc deployment nor a package-managed system".into(),
            ),
        ),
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
        luks: disk.as_ref().map(|m| m.on_luks),
        lvm: disk.as_ref().map(|m| m.on_lvm),
        esp: esp.map_or_else(unknown, str::to_string),
        decision: package_host::decision(&checks),
        refusals: checks
            .iter()
            .filter(|c| c.verdict == Verdict::Refused)
            .map(|c| c.detail.clone())
            .collect(),
        checks,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::package_host::SelinuxMode;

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
            package_managers_running: Vec::new(),
            pacman_lock: false,
            selinux: SelinuxMode::Enforcing,
            ext4_has_verity: Some(true),
        }
    }

    /// Inspect a fixture machine. `mounts` are `(point, fs, btrfs subvol)`;
    /// all are on one device, which `dm` turns into a device-mapper volume.
    fn run(
        id: &str,
        marker: &str,
        mounts: &[(&str, &str, &str)],
        dm: Option<&str>,
        pending: PendingTransactionStatus,
    ) -> HostReport {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        for path in [marker, "etc/os-release", "dev", "sys/dev/block/0:0/dm/uuid"] {
            std::fs::create_dir_all(root.join(path).parent().unwrap()).unwrap();
            std::fs::write(root.join(path), "").unwrap();
        }
        std::fs::write(
            root.join("etc/os-release"),
            format!("ID={id}\nPRETTY_NAME={id}\n"),
        )
        .unwrap();
        std::fs::write(root.join("sys/dev/block/0:0/dm/uuid"), dm.unwrap_or("")).unwrap();
        // A regular file has device number 0:0.
        let dev = root.join("dev").display().to_string();
        let mountinfo: String = mounts
            .iter()
            .map(|(point, fs, subvol)| {
                format!("1 0 0:1 / {point} rw - {fs} {dev} rw,subvol=/{subvol}\n")
            })
            .collect();
        inspect(root, &root.join("sys"), &mountinfo, facts(), pending)
    }

    #[test]
    fn fixture_table() {
        use PendingTransactionStatus::{Clean, StagedDeployment};
        use Verdict::{Refused, Warning};
        let luks = Some("CRYPT-LUKS2-x");
        let fedora: &[_] = &[
            ("/", "btrfs", "root"),
            ("/boot", "ext4", ""),
            ("/boot/efi", "vfat", ""),
        ];
        let debian: &[_] = &[("/", "ext4", ""), ("/boot/efi", "vfat", "")];
        let ubuntu: &[_] = &[
            ("/", "ext4", ""),
            ("/boot", "ext4", ""),
            ("/boot/efi", "vfat", ""),
        ];
        let bootc: &[_] = &[("/", "overlay", ""), ("/sysroot", "btrfs", "root")];
        // Package hosts always warn here: the image size is not asked for.
        let cases = [
            (
                "debian",
                "var/lib/dpkg/status",
                debian,
                None,
                Clean,
                "package",
                Warning,
            ),
            (
                "debian",
                "var/lib/dpkg/status",
                debian,
                Some("LVM-x"),
                Clean,
                "package",
                Refused,
            ),
            (
                "fedora",
                "var/lib/rpm",
                fedora,
                None,
                Clean,
                "package",
                Warning,
            ),
            (
                "fedora",
                "var/lib/rpm",
                fedora,
                luks,
                Clean,
                "package",
                Refused,
            ),
            (
                "ubuntu",
                "var/lib/dpkg/status",
                ubuntu,
                None,
                Clean,
                "package",
                Warning,
            ),
            (
                "bluefin",
                "run/ostree-booted",
                bootc,
                luks,
                Clean,
                "ostree",
                Verdict::Ready,
            ),
            (
                "bluefin",
                "run/ostree-booted",
                bootc,
                None,
                StagedDeployment,
                "ostree",
                Refused,
            ),
            (
                "dakota",
                "sysroot/composefs",
                bootc,
                None,
                StagedDeployment,
                "composefs",
                Verdict::Ready,
            ),
            ("other", "usr/x", debian, None, Clean, "unknown", Refused),
        ];
        for (id, marker, mounts, dm, pending, host, decision) in cases {
            let r = run(id, marker, mounts, dm, pending);
            let got = (r.distro.as_str(), r.host, r.decision);
            assert_eq!(got, (id, host, decision), "{:?}", r.checks);
        }
    }

    #[test]
    fn reports_the_disk_of_a_bootc_host_and_unknown_when_unreadable() {
        let mounts = [
            ("/", "overlay", ""),
            ("/sysroot", "btrfs", "root"),
            ("/efi", "vfat", ""),
        ];
        let clean = PendingTransactionStatus::Clean;
        let r = run(
            "bluefin",
            "run/ostree-booted",
            &mounts,
            Some("CRYPT-x"),
            clean.clone(),
        );
        assert_eq!(
            (r.root_fs.as_str(), r.luks, r.lvm),
            ("btrfs", Some(true), Some(false))
        );
        assert_eq!(r.esp, "/efi");
        let r = run("bluefin", "run/ostree-booted", &[], None, clean);
        assert_eq!(
            (r.root_fs.as_str(), r.luks, r.esp.as_str()),
            ("unknown", None, "unknown")
        );
    }
}
