//! The mark that Phase 5 finished.
//!
//! Boot entries and `loader.conf` show up while Phase 5 is still under way,
//! and a run over an earlier one finds the earlier one's. So a run clears the
//! mark before it changes a boot file, and writes it after its last step. A
//! run without the mark is done again (#1115).

use anyhow::{Context, Result};
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::Path;

/// The file name, at the top of the ESP or of `/boot` (GRUB2).
const NAME: &str = "bootc-migrate-phase5-complete";

/// Whether the mark in `dir` is for the deployment `verity`.
pub(super) fn is_set(dir: &Path, verity: &str) -> bool {
    fs::read_to_string(dir.join(NAME)).is_ok_and(|text| text.trim() == verity)
}

/// Remove the mark in `dir`, if there is one.
pub(super) fn clear(dir: &Path) -> Result<()> {
    let path = dir.join(NAME);
    match fs::remove_file(&path) {
        Ok(()) => sync_dir(dir),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e).with_context(|| format!("removing {}", path.display())),
    }
}

/// Mark Phase 5 for `verity` as finished.
pub(super) fn set(dir: &Path, verity: &str) -> Result<()> {
    let path = dir.join(NAME);
    fs::File::create(&path)
        .and_then(|mut file| {
            writeln!(file, "{verity}")?;
            file.sync_all()
        })
        .with_context(|| format!("writing {}", path.display()))?;
    sync_dir(dir)
}

fn sync_dir(dir: &Path) -> Result<()> {
    fs::File::open(dir)
        .and_then(|dir| dir.sync_all())
        .with_context(|| format!("syncing {}", dir.display()))
}
