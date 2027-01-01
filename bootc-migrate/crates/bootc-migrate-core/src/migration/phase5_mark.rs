//! The mark that Phase 5 finished.
//!
//! Boot entries and `loader.conf` show up while Phase 5 is still under way,
//! and a run over an earlier one finds the earlier one's. So a run clears the
//! mark before it changes a boot file, and writes it after its last step. A
//! run without the mark is done again (#1115).
//!
//! The mark also records the boot digest in the deployment's `.origin`. A
//! `--force` run has Phase 4 write that file anew, with a placeholder, and can
//! fail before Phase 5 clears the mark. The old mark then no longer matches.

use anyhow::{Context, Result};
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::Path;

/// The file name, at the top of the ESP or of `/boot` (GRUB2).
const NAME: &str = "bootc-migrate-phase5-complete";

/// The text of the mark for `verity` with the origin file as it is now.
fn text(verity: &str, origin: &Path) -> Result<String> {
    let content = fs::read_to_string(origin)
        .with_context(|| format!("reading origin {}", origin.display()))?;
    let digest: String = tini::Ini::from_string(&content)
        .map_err(|e| anyhow::anyhow!("parsing origin {}: {e}", origin.display()))?
        .get("boot", "digest")
        .with_context(|| format!("no boot digest in {}", origin.display()))?;
    Ok(format!("{verity}\n{digest}\n"))
}

/// Whether the mark in `dir` is for the deployment `verity` and for the boot
/// digest that its `origin` file has now.
pub(super) fn is_set(dir: &Path, verity: &str, origin: &Path) -> bool {
    fs::read_to_string(dir.join(NAME))
        .is_ok_and(|mark| text(verity, origin).is_ok_and(|now| mark == now))
}

/// Remove the mark in `dir`, if there is one.
pub(crate) fn clear(dir: &Path) -> Result<()> {
    let path = dir.join(NAME);
    match fs::remove_file(&path) {
        Ok(()) => sync_dir(dir),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e).with_context(|| format!("removing {}", path.display())),
    }
}

/// Whether there is a mark in `dir`.
pub(crate) fn exists(dir: &Path) -> bool {
    dir.join(NAME).exists()
}

/// Mark Phase 5 for `verity` as finished. The filesystem of `dir` and those of
/// `written`, which hold what the run wrote, are flushed first, so that a power
/// loss cannot keep the mark and lose the work.
pub(super) fn set(dir: &Path, verity: &str, origin: &Path, written: &[&Path]) -> Result<()> {
    let text = text(verity, origin)?;
    for held in std::iter::once(&dir).chain(written) {
        fs::File::open(held)
            .and_then(|file| Ok(rustix::fs::syncfs(&file)?))
            .with_context(|| format!("flushing the filesystem of {}", held.display()))?;
    }
    let path = dir.join(NAME);
    fs::File::create(&path)
        .and_then(|mut file| {
            file.write_all(text.as_bytes())?;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mark_holds_for_its_deployment_and_boot_digest_only() {
        let dir = tempfile::tempdir().unwrap();
        let origin = dir.path().join("a.origin");
        fs::write(&origin, "[boot]\ndigest = patched\n").unwrap();
        set(dir.path(), "abc", &origin, &[]).unwrap();
        assert!(is_set(dir.path(), "abc", &origin));
        assert!(!is_set(dir.path(), "def", &origin));
        fs::write(&origin, "[boot]\ndigest = placeholder\n").unwrap();
        assert!(!is_set(dir.path(), "abc", &origin));
        fs::remove_file(&origin).unwrap();
        assert!(!is_set(dir.path(), "abc", &origin));
    }

    #[test]
    fn no_mark_without_a_flush_of_what_was_written() {
        let dir = tempfile::tempdir().unwrap();
        let origin = dir.path().join("a.origin");
        fs::write(&origin, "[boot]\ndigest = patched\n").unwrap();
        let gone = dir.path().join("gone");
        set(dir.path(), "abc", &origin, &[&gone]).unwrap_err();
        assert!(!exists(dir.path()));
    }
}
