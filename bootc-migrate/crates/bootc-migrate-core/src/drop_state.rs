//! `bootc-rebase --drop-state` (issue #1298): retry a failed package-host
//! install from the running system, without a USB installer.
//!
//! A failed `bootc install to-existing-root` leaves its target state on the
//! physical root: `/ostree` for the package -> ostree route that `bootc-rebase`
//! runs today, and `/state` and `/composefs` for a composefs install. The next
//! attempt refuses while the deployment directory is non-empty, and the route's
//! boot-transaction journal and install report make it resume or refuse.
//! [`plan`] lists what a retry drops, [`execute`] removes exactly that list.
//! Both take the root as a parameter so a fixture tree tests them.
//!
//! The list is closed: the target state directories and the route's partial
//! metadata. `/home`, `/var` and the old system's files are never on it. The
//! rollback snapshot and the boot backups under `/var/lib/bootc-rebase` stay.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use anyhow::{Context, Result, bail};

use crate::composefs_karg;
use crate::ostree_install::{
    PACKAGE_OSTREE_STATEROOT_VAR, PACKAGE_PHYSICAL_ROOT, PACKAGE_REPORT_FILE, STATE_DIR,
};
use crate::ostree_install_commit::{mounts_within, parse_mountpoints};
use crate::ostree_install_txn::{BootTxnPhase, JOURNAL_FILE, journal_path, read_journal};

/// Target state directories below the physical root that an install attempt
/// leaves behind: the package route's OSTree root, and the composefs target.
pub const STATE_ENTRIES: &[&str] = &["ostree", "state", "composefs"];

/// Files of the route's partial metadata, relative to [`STATE_DIR`].
const METADATA_FILES: &[&str] = &[JOURNAL_FILE, PACKAGE_REPORT_FILE];

/// Where a composefs install mirrors the journal, relative to the root.
const COMPOSEFS_CARRIED_STATE: &str = "state/os/default/var/lib/bootc-rebase";

/// The phrase the operator types before anything is removed.
pub const CONFIRMATION: &str = "drop state";

/// Whether what the operator typed authorizes the removal.
pub fn confirmed(input: &str) -> bool {
    input.trim().eq_ignore_ascii_case(CONFIRMATION)
}

/// What the running system says about itself, read once by the caller so
/// [`plan`] stays pure.
#[derive(Debug, Clone, Copy)]
pub struct HostFacts<'a> {
    /// `/proc/cmdline`.
    pub cmdline: &'a str,
    /// `/run/ostree-booted` exists.
    pub ostree_booted: bool,
    /// `(mountpoint, filesystem type)` pairs from `/proc/mounts`.
    pub mountpoints: &'a [(String, String)],
}

/// What a drop-state retry would remove. `refusal` set means it removes
/// nothing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DropStatePlan {
    pub paths: Vec<PathBuf>,
    pub refusal: Option<String>,
}

impl DropStatePlan {
    pub fn render(&self) -> String {
        if let Some(why) = &self.refusal {
            return format!("Drop state refused: {why}\n");
        }
        if self.paths.is_empty() {
            return "Drop state: no leftover state found; nothing to remove.\n".to_string();
        }
        let mut out = String::from("Drop state would permanently remove:\n");
        for p in &self.paths {
            out.push_str(&format!("  {}\n", p.display()));
        }
        out.push_str(
            "Left untouched: /home, /var and the files of the running system. \
             The saved boot backup for \"Previous system\" stays where it is.\n",
        );
        out
    }
}

fn booted_from_ostree(facts: &HostFacts<'_>) -> bool {
    facts.ostree_booted
        || facts
            .cmdline
            .split_whitespace()
            .any(|a| a.starts_with("ostree="))
}

/// Why the journal at `path` forbids the removal, if it does. A phase past
/// the point where the boot chain is replaced or armed means the directories
/// below belong to a deployment that can still boot.
fn journal_refusal(path: &Path) -> Option<String> {
    match read_journal(path) {
        Ok(None) => None,
        Ok(Some(txn)) => match txn.phase {
            BootTxnPhase::Begun | BootTxnPhase::EntryCreated | BootTxnPhase::RolledBack => None,
            BootTxnPhase::Prepared | BootTxnPhase::Arming => Some(format!(
                "the boot transaction at {} is prepared and can still be resumed; run \
                 `bootc-rebase` without --drop-state to resume it",
                path.display()
            )),
            BootTxnPhase::Committed | BootTxnPhase::RollbackUnconfirmed => Some(format!(
                "the boot transaction at {} completed or has an unconfirmed rollback, so the \
                 new system may be armed to boot; use `rollback` or `undo` to return to the \
                 previous system instead",
                path.display()
            )),
        },
        Err(e) => Some(format!(
            "cannot read the boot transaction journal {}: {e:#}",
            path.display()
        )),
    }
}

/// Plan the removal below `physical_root` (`/` on a package host). The plan
/// refuses when the running system boots from composefs or OSTree (the state
/// then belongs to it), when a boot transaction may still boot the new
/// system, or when a mount lies at or below a directory it would remove.
pub fn plan(physical_root: &Path, facts: &HostFacts<'_>) -> DropStatePlan {
    let refuse = |why: String| DropStatePlan {
        paths: Vec::new(),
        refusal: Some(why),
    };
    if composefs_karg::present(facts.cmdline) {
        return refuse(
            "the running system boots from composefs, so its state is in use and not a \
             leftover"
                .to_string(),
        );
    }
    if booted_from_ostree(facts) {
        return refuse(
            "the running system boots from OSTree, so /ostree is in use and not a leftover"
                .to_string(),
        );
    }

    let rel = |abs: &str| physical_root.join(abs.trim_start_matches('/'));
    let state_dir = rel(STATE_DIR);
    let journals = [
        journal_path(&state_dir),
        journal_path(&rel(PACKAGE_OSTREE_STATEROOT_VAR).join("lib/bootc-rebase")),
        journal_path(&physical_root.join(COMPOSEFS_CARRIED_STATE)),
    ];
    if let Some(why) = journals.iter().find_map(|j| journal_refusal(j)) {
        return refuse(why);
    }

    let mut paths: Vec<PathBuf> = STATE_ENTRIES
        .iter()
        .map(|n| physical_root.join(n))
        .filter(|p| p.symlink_metadata().is_ok())
        .collect();
    let mounted: Vec<String> = paths
        .iter()
        .flat_map(|p| mounts_within(p, facts.mountpoints))
        .collect();
    if !mounted.is_empty() {
        return refuse(format!(
            "{} mounted at or below the paths it would remove; unmount {} first",
            mounted.join(", "),
            if mounted.len() == 1 { "it" } else { "them" },
        ));
    }
    paths.extend(
        METADATA_FILES
            .iter()
            .map(|n| state_dir.join(n))
            .filter(|p| p.symlink_metadata().is_ok()),
    );
    DropStatePlan {
        paths,
        refusal: None,
    }
}

/// Plan against the running host: reads `/proc/cmdline`, `/run/ostree-booted`
/// and `/proc/mounts`. Unreadable facts are an error: a guard that cannot see
/// the system must not pass.
pub fn plan_host() -> Result<DropStatePlan> {
    let cmdline = fs::read_to_string("/proc/cmdline").context("reading /proc/cmdline")?;
    let mounts = fs::read_to_string("/proc/mounts").context("reading /proc/mounts")?;
    let mountpoints = parse_mountpoints(&mounts);
    let facts = HostFacts {
        cmdline: &cmdline,
        ostree_booted: Path::new("/run/ostree-booted").exists(),
        mountpoints: &mountpoints,
    };
    Ok(plan(Path::new(PACKAGE_PHYSICAL_ROOT), &facts))
}

/// Remove a directory tree. OSTree and bootc deployments can be Btrfs
/// subvolumes or carry immutable flags, and a plain recursive delete then
/// fails with EPERM, so try the subvolume delete first and clear the flags
/// before falling back. Only called on paths [`plan`] found free of mounts.
fn remove_tree(path: &Path) -> std::io::Result<()> {
    let quiet = |cmd: &mut Command| {
        cmd.stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success())
    };
    if quiet(
        Command::new("btrfs")
            .args(["subvolume", "delete"])
            .arg(path),
    ) && path.symlink_metadata().is_err()
    {
        return Ok(());
    }
    // Not fatal: a filesystem without the flag support says so for every entry.
    quiet(Command::new("chattr").args(["-R", "-i"]).arg(path));
    fs::remove_dir_all(path)
}

/// Remove what the plan lists. A refused plan removes nothing. Missing paths
/// are skipped so a second run after a partial one finishes the job.
pub fn execute(plan: &DropStatePlan) -> Result<()> {
    if let Some(why) = &plan.refusal {
        bail!("drop state refused: {why}");
    }
    for p in &plan.paths {
        let meta = match p.symlink_metadata() {
            Ok(m) => m,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e).with_context(|| format!("stat {}", p.display())),
        };
        let removed = if meta.is_dir() {
            remove_tree(p)
        } else {
            fs::remove_file(p)
        };
        removed.with_context(|| format!("removing {}", p.display()))?;
        println!("Removed {}", p.display());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ostree_install_txn::{BootTransaction, write_journal};
    use std::collections::BTreeMap;

    const NO_MOUNTS: &[(String, String)] = &[];

    fn write(path: &Path, text: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn facts(cmdline: &str) -> HostFacts<'_> {
        HostFacts {
            cmdline,
            ostree_booted: false,
            mountpoints: NO_MOUNTS,
        }
    }

    const PLAIN_CMDLINE: &str = "BOOT_IMAGE=/vmlinuz root=UUID=1 ro quiet";

    /// The state directory the real constant names, below a fixture root.
    fn state_dir(root: &Path) -> PathBuf {
        root.join(STATE_DIR.trim_start_matches('/'))
    }

    fn journal_in(dir: &Path, phase: BootTxnPhase) {
        let mut txn = BootTransaction::new(
            "img",
            Path::new("/boot/efi"),
            Path::new("/snap"),
            BTreeMap::new(),
            "0001".to_string(),
        );
        txn.phase = phase;
        write_journal(&journal_path(dir), &txn).unwrap();
    }

    /// A physical root after an interrupted install, beside data that must
    /// survive. Holds the leftovers of both routes.
    fn failed_attempt(root: &Path) {
        write(
            &root.join("ostree/deploy/default/deploy/abc.0/etc/hostname"),
            "h",
        );
        write(&root.join("ostree/deploy/default/var/lib/x"), "x");
        write(&root.join("state/deploy/abc123/etc/hostname"), "h");
        write(&root.join("composefs/objects/00/ff"), "x");
        write(&root.join("home/user/doc.txt"), "keep");
        write(&root.join("var/lib/app/data"), "keep");
        write(&root.join("usr/bin/tool"), "keep");
        write(
            &state_dir(root).join("package-rollback/snapshot.json"),
            "keep",
        );
        write(&state_dir(root).join(PACKAGE_REPORT_FILE), "{}");
        journal_in(&state_dir(root), BootTxnPhase::Begun);
    }

    fn is_empty_or_gone(dir: &Path) -> bool {
        fs::read_dir(dir)
            .map(|mut d| d.next().is_none())
            .unwrap_or(true)
    }

    #[test]
    fn retry_after_failed_install_drops_state_and_keeps_user_data() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        failed_attempt(root);
        // What each route's retry check trips over today.
        assert!(!is_empty_or_gone(
            &root.join("ostree/deploy/default/deploy")
        ));
        assert!(!is_empty_or_gone(&root.join("state/deploy")));

        let p = plan(root, &facts(PLAIN_CMDLINE));
        assert_eq!(p.refusal, None);
        execute(&p).unwrap();

        assert!(is_empty_or_gone(&root.join("ostree/deploy/default/deploy")));
        assert!(is_empty_or_gone(&root.join("state/deploy")));
        assert!(!root.join("ostree").exists());
        assert!(!root.join("composefs").exists());
        assert!(!state_dir(root).join(PACKAGE_REPORT_FILE).exists());
        assert!(!state_dir(root).join(JOURNAL_FILE).exists());
        for kept in [
            "home/user/doc.txt",
            "var/lib/app/data",
            "usr/bin/tool",
            "var/lib/bootc-rebase/package-rollback/snapshot.json",
        ] {
            assert!(root.join(kept).exists(), "{kept} must survive");
        }
        // A second run after the first finds nothing left.
        let again = plan(root, &facts(PLAIN_CMDLINE));
        assert!(again.paths.is_empty() && again.refusal.is_none());
    }

    #[test]
    fn plan_lists_only_target_state_and_route_metadata() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        failed_attempt(root);
        let p = plan(root, &facts(PLAIN_CMDLINE));
        assert_eq!(
            p.paths,
            vec![
                root.join("ostree"),
                root.join("state"),
                root.join("composefs"),
                state_dir(root).join(JOURNAL_FILE),
                state_dir(root).join(PACKAGE_REPORT_FILE),
            ]
        );
        let text = p.render();
        assert!(!text.contains("home/user"));
        assert!(!text.contains("snapshot.json"));
    }

    #[test]
    fn plan_is_empty_on_a_clean_host_and_execute_is_a_no_op() {
        let tmp = tempfile::tempdir().unwrap();
        let p = plan(tmp.path(), &facts(PLAIN_CMDLINE));
        assert!(p.paths.is_empty() && p.refusal.is_none());
        execute(&p).unwrap();
    }

    #[test]
    fn booted_system_state_is_refused_and_nothing_is_removed() {
        let cases = [
            ("composefs=abc", false),
            ("root=x composefs.digest=sha512:abc", false),
            ("root=x ostree=/ostree/boot.1/default/abc/0", false),
            (PLAIN_CMDLINE, true),
        ];
        for (cmdline, ostree_booted) in cases {
            let tmp = tempfile::tempdir().unwrap();
            let root = tmp.path();
            failed_attempt(root);
            let f = HostFacts {
                ostree_booted,
                ..facts(cmdline)
            };
            let p = plan(root, &f);
            assert!(p.refusal.is_some(), "{cmdline:?} {ostree_booted}");
            assert!(p.paths.is_empty());
            assert!(execute(&p).is_err());
            assert!(root.join("state/deploy/abc123").exists());
            assert!(root.join("ostree/deploy/default/deploy/abc.0").exists());
            assert!(state_dir(root).join(JOURNAL_FILE).exists());
        }
    }

    #[test]
    fn journal_phase_decides_whether_the_new_system_may_still_boot() {
        use BootTxnPhase::*;
        for (phase, refused) in [
            (Begun, false),
            (EntryCreated, false),
            (RolledBack, false),
            (Prepared, true),
            (Arming, true),
            (Committed, true),
            (RollbackUnconfirmed, true),
        ] {
            let tmp = tempfile::tempdir().unwrap();
            let root = tmp.path();
            failed_attempt(root);
            journal_in(&state_dir(root), phase);
            let p = plan(root, &facts(PLAIN_CMDLINE));
            assert_eq!(p.refusal.is_some(), refused, "{phase:?}");
            assert_eq!(p.paths.is_empty(), refused, "{phase:?}");
        }
    }

    #[test]
    fn a_committed_journal_in_a_carried_stateroot_refuses() {
        for carried in [
            "ostree/deploy/default/var/lib/bootc-rebase",
            "state/os/default/var/lib/bootc-rebase",
        ] {
            let tmp = tempfile::tempdir().unwrap();
            let root = tmp.path();
            failed_attempt(root);
            journal_in(&root.join(carried), BootTxnPhase::Committed);
            let p = plan(root, &facts(PLAIN_CMDLINE));
            assert!(p.refusal.is_some(), "{carried}");
        }
    }

    #[test]
    fn an_unreadable_journal_refuses_and_removes_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        failed_attempt(root);
        write(&state_dir(root).join(JOURNAL_FILE), "not json");
        let p = plan(root, &facts(PLAIN_CMDLINE));
        let why = p.refusal.clone().expect("refused");
        assert!(why.contains(JOURNAL_FILE), "{why}");
        assert!(execute(&p).is_err());
        assert!(root.join("ostree/deploy/default/deploy/abc.0").exists());
    }

    #[test]
    fn a_mount_inside_a_target_refuses() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        failed_attempt(root);
        let inside = root.join("state/os/default/var").display().to_string();
        let mounts = vec![
            (root.join("home").display().to_string(), "ext4".to_string()),
            (inside.clone(), "btrfs".to_string()),
        ];
        let f = HostFacts {
            mountpoints: &mounts,
            ..facts(PLAIN_CMDLINE)
        };
        let p = plan(root, &f);
        let why = p.refusal.clone().expect("refused");
        assert!(why.contains(&inside), "{why}");
        assert!(!why.contains("home"), "{why}");
        assert!(execute(&p).is_err());
        assert!(root.join("state/deploy/abc123").exists());
    }

    #[test]
    fn a_mount_elsewhere_does_not_refuse() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        failed_attempt(root);
        // `/statement` shares a prefix with `/state` and is not below it.
        let mounts = vec![
            (
                root.join("statement").display().to_string(),
                "ext4".to_string(),
            ),
            (root.join("var").display().to_string(), "btrfs".to_string()),
        ];
        let f = HostFacts {
            mountpoints: &mounts,
            ..facts(PLAIN_CMDLINE)
        };
        assert_eq!(plan(root, &f).refusal, None);
    }

    #[test]
    fn symlinked_state_is_unlinked_not_followed() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("root");
        let elsewhere = tmp.path().join("elsewhere");
        write(&elsewhere.join("keep"), "k");
        fs::create_dir_all(&root).unwrap();
        std::os::unix::fs::symlink(&elsewhere, root.join("state")).unwrap();
        let p = plan(&root, &facts(PLAIN_CMDLINE));
        execute(&p).unwrap();
        assert!(root.join("state").symlink_metadata().is_err());
        assert!(elsewhere.join("keep").exists());
    }

    #[test]
    fn only_the_typed_phrase_confirms() {
        assert!(confirmed(" Drop State\n"));
        for no in ["", "y", "yes", "drop", "drop-state"] {
            assert!(!confirmed(no), "{no:?}");
        }
    }
}
