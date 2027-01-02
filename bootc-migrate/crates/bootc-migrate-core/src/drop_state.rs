//! `bootc-rebase --drop-state` (issue #1298): retry a failed package-host
//! composefs install from the running system, without a USB installer.
//!
//! A failed `bootc install to-existing-root --composefs-backend` leaves
//! `/state` and `/composefs` on the physical root, and the next attempt
//! refuses while `/state/deploy` is non-empty. [`plan`] lists what a retry
//! drops, [`execute`] removes exactly that list. Both take the root as a
//! parameter so a fixture tree tests them.
//!
//! The list is closed: the composefs target state and the route's partial
//! metadata. `/home`, `/var` and the old system's files are never on it.

use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};

use crate::ostree_install::PACKAGE_REPORT_FILE;
use crate::ostree_install_txn::{BootTxnPhase, JOURNAL_FILE, read_journal};

/// Target state directories below the physical root that an install attempt
/// leaves behind.
pub const STATE_ENTRIES: &[&str] = &["state", "composefs"];

/// Files of the route's partial metadata, relative to the state directory.
const METADATA_FILES: &[&str] = &[JOURNAL_FILE, PACKAGE_REPORT_FILE];

/// The phrase the operator types before anything is removed.
pub const CONFIRMATION: &str = "drop state";

/// Whether what the operator typed authorizes the removal.
pub fn confirmed(input: &str) -> bool {
    input.trim().eq_ignore_ascii_case(CONFIRMATION)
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

/// Plan the removal. `physical_root` is `/` on a package host; `state_dir`
/// holds the route's metadata. `booted_from_composefs` refuses the plan: the
/// state then belongs to the running system.
pub fn plan(physical_root: &Path, state_dir: &Path, booted_from_composefs: bool) -> DropStatePlan {
    let refuse = |why: String| DropStatePlan {
        paths: Vec::new(),
        refusal: Some(why),
    };
    if booted_from_composefs {
        return refuse(
            "the running system boots from composefs, so its state is in use and not a \
             leftover"
                .to_string(),
        );
    }
    match read_journal(&crate::ostree_install_txn::journal_path(state_dir)) {
        Ok(Some(txn)) if txn.phase == BootTxnPhase::Committed => {
            return refuse(
                "the last install completed and is armed to boot; use `rollback` or `undo` \
                 to return to the previous system instead"
                    .to_string(),
            );
        }
        Ok(_) => {}
        Err(e) => return refuse(format!("cannot read the boot transaction journal: {e:#}")),
    }
    let mut paths: Vec<PathBuf> = STATE_ENTRIES
        .iter()
        .map(|n| physical_root.join(n))
        .filter(|p| p.symlink_metadata().is_ok())
        .collect();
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

/// Remove what the plan lists. A refused plan removes nothing.
pub fn execute(plan: &DropStatePlan) -> Result<()> {
    if let Some(why) = &plan.refusal {
        bail!("drop state refused: {why}");
    }
    for p in &plan.paths {
        let meta = p
            .symlink_metadata()
            .with_context(|| format!("stat {}", p.display()))?;
        let removed = if meta.is_dir() {
            fs::remove_dir_all(p)
        } else {
            fs::remove_file(p)
        };
        removed.with_context(|| format!("removing {}", p.display()))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn write(path: &Path, text: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    /// A physical root after an interrupted composefs install, beside data
    /// that must survive.
    fn failed_attempt(root: &Path) -> PathBuf {
        write(&root.join("state/deploy/abc123/etc/hostname"), "h");
        write(&root.join("composefs/objects/00/ff"), "x");
        write(&root.join("home/user/doc.txt"), "keep");
        write(&root.join("var/lib/app/data"), "keep");
        write(&root.join("usr/bin/tool"), "keep");
        let state_dir = root.join("var/lib/bootc-rebase/package-rollback");
        write(&state_dir.join(PACKAGE_REPORT_FILE), "{}");
        state_dir
    }

    fn deploy_is_empty(root: &Path) -> bool {
        fs::read_dir(root.join("state/deploy"))
            .map(|mut d| d.next().is_none())
            .unwrap_or(true)
    }

    #[test]
    fn retry_after_failed_install_drops_state_and_keeps_user_data() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let state_dir = failed_attempt(root);
        assert!(!deploy_is_empty(root), "fixture must trip the check");

        let p = plan(root, &state_dir, false);
        assert_eq!(p.refusal, None);
        execute(&p).unwrap();

        assert!(deploy_is_empty(root));
        assert!(!root.join("composefs").exists());
        assert!(!state_dir.join(PACKAGE_REPORT_FILE).exists());
        for kept in ["home/user/doc.txt", "var/lib/app/data", "usr/bin/tool"] {
            assert!(root.join(kept).exists(), "{kept} must survive");
        }
    }

    #[test]
    fn plan_lists_only_state_composefs_and_metadata() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let state_dir = failed_attempt(root);
        let p = plan(root, &state_dir, false);
        assert_eq!(
            p.paths,
            vec![
                root.join("state"),
                root.join("composefs"),
                state_dir.join(PACKAGE_REPORT_FILE)
            ]
        );
        let text = p.render();
        assert!(!text.contains("home/user"));
    }

    #[test]
    fn plan_is_empty_on_a_clean_host_and_execute_is_a_no_op() {
        let tmp = tempfile::tempdir().unwrap();
        let p = plan(tmp.path(), &tmp.path().join("none"), false);
        assert!(p.paths.is_empty() && p.refusal.is_none());
        execute(&p).unwrap();
    }

    #[test]
    fn composefs_boot_refuses_and_removes_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let state_dir = failed_attempt(root);
        let p = plan(root, &state_dir, true);
        assert!(p.refusal.is_some());
        assert!(execute(&p).is_err());
        assert!(root.join("state/deploy/abc123").exists());
    }

    #[test]
    fn symlinked_state_is_unlinked_not_followed() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("root");
        let elsewhere = tmp.path().join("elsewhere");
        write(&elsewhere.join("keep"), "k");
        fs::create_dir_all(&root).unwrap();
        std::os::unix::fs::symlink(&elsewhere, root.join("state")).unwrap();
        let p = plan(&root, &root.join("none"), false);
        execute(&p).unwrap();
        assert!(!root.join("state").exists());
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
