//! The composefs kernel and initrd of the systemd-boot path: built off the ESP,
//! then copied there, one copy of each (#1115).
//!
//! `dracut --rebuild` writes the new initrd next to the old one. On a 512 MiB
//! ESP there is no room for two, so the ESP sees only the finished file.

use anyhow::{Context, Result, bail};
use std::fs;
use std::path::{Path, PathBuf};
use tempfile::TempDir;

/// Room to leave on the ESP for the boot loader, the shim chain and the entries.
const ESP_RESERVE_BYTES: u64 = 8 * 1024 * 1024;

/// The boot files in a scratch directory. It is removed on drop.
#[derive(Debug)]
pub(super) struct StagedBootFiles {
    dir: TempDir,
}

impl StagedBootFiles {
    /// Create the files with `build`, which gets the paths of the kernel and
    /// the initrd, in a new directory under `scratch_root`.
    pub(super) fn build(
        scratch_root: &Path,
        build: impl FnOnce(&Path, &Path) -> Result<()>,
    ) -> Result<Self> {
        let dir = tempfile::Builder::new()
            .prefix("bootc-boot-files-")
            .tempdir_in(scratch_root)
            .context("failed to create a scratch directory for the boot files")?;
        build(&dir.path().join("vmlinuz"), &dir.path().join("initrd"))?;
        let staged = Self { dir };
        for (file, _) in staged.files(Path::new("")) {
            if fs::metadata(&file)?.len() == 0 {
                bail!("the boot file {} is empty", file.display());
            }
        }
        Ok(staged)
    }

    /// The files that `build` made, each with its place in `boot_dir`.
    fn files(&self, boot_dir: &Path) -> Vec<(PathBuf, PathBuf)> {
        ["vmlinuz", "initrd"]
            .iter()
            .map(|name| (self.dir.path().join(name), boot_dir.join(name)))
            .filter(|(staged, _)| staged.exists())
            .collect()
    }

    /// Refuse when the files cannot go into `boot_dir` with `free` bytes left
    /// on its filesystem. A file that is there already gives its room back.
    pub(super) fn check_room(&self, boot_dir: &Path, free: u64) -> Result<()> {
        let mut needed = ESP_RESERVE_BYTES;
        let mut available = free;
        for (staged, dst) in self.files(boot_dir) {
            needed += fs::metadata(&staged)?.len();
            available += fs::metadata(&dst).map_or(0, |m| m.len());
        }
        if needed > available {
            let mib = |bytes: u64| bytes.div_ceil(1024 * 1024);
            bail!(
                "the ESP is too small for the composefs kernel and initrd: they need {} MiB and \
                 {} MiB are available for {}. The migration stopped before it changed the ESP \
                 or the boot entries; the system still boots its current deployment. Free space \
                 on the ESP (old directories under EFI/Linux, for example) and run the \
                 migration again",
                mib(needed),
                available / (1024 * 1024),
                boot_dir.display()
            );
        }
        Ok(())
    }

    /// Copy the files into `boot_dir`. No boot entry may name them now: the
    /// old files are removed first, so that there is never a second copy.
    pub(super) fn install(&self, boot_dir: &Path) -> Result<()> {
        fs::create_dir_all(boot_dir)
            .with_context(|| format!("creating ESP boot dir: {}", boot_dir.display()))?;
        let files = self.files(boot_dir);
        for (_, dst) in &files {
            if dst.exists() {
                fs::remove_file(dst).with_context(|| format!("removing {}", dst.display()))?;
            }
        }
        for (staged, dst) in &files {
            fs::copy(staged, dst)
                .and_then(|_| fs::File::open(dst)?.sync_all())
                .with_context(|| format!("copying {} to {}", staged.display(), dst.display()))?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MIB: u64 = 1024 * 1024;

    fn write_sized(path: &Path, len: u64) -> Result<()> {
        fs::File::create(path)?.set_len(len)?;
        Ok(())
    }

    fn names_and_sizes(dir: &Path) -> Vec<(String, u64)> {
        let mut found: Vec<_> = fs::read_dir(dir)
            .map(|entries| {
                entries
                    .map(|e| e.unwrap())
                    .map(|e| {
                        (
                            e.file_name().into_string().unwrap(),
                            e.metadata().unwrap().len(),
                        )
                    })
                    .collect()
            })
            .unwrap_or_default();
        found.sort();
        found
    }

    /// E2E run 52942484813: a 256 MiB initrd and a 512 MiB ESP. The rebuild
    /// runs off the ESP, the ESP needs room for one initrd only, and too
    /// little room is refused with the ESP as it was.
    #[test]
    fn one_initrd_on_the_esp_or_no_change() {
        let scratch = tempfile::tempdir().unwrap();
        let esp = tempfile::tempdir().unwrap();
        let boot_dir = esp.path().join("EFI/Linux/bootc_composefs-abc");
        let need = 4 * MIB + 16 * MIB + ESP_RESERVE_BYTES;
        let staged = StagedBootFiles::build(scratch.path(), |vmlinuz, initrd| {
            assert!(initrd.starts_with(scratch.path()));
            write_sized(vmlinuz, 4 * MIB)?;
            write_sized(initrd, 16 * MIB)
        })
        .unwrap();

        let err = staged.check_room(&boot_dir, need - 1).unwrap_err();
        assert!(format!("{err:#}").contains("ESP"), "{err:#}");
        assert!(!boot_dir.exists(), "a refusal changes nothing");

        staged.check_room(&boot_dir, need).unwrap();
        staged.install(&boot_dir).unwrap();
        let want =
            [("initrd", 16 * MIB), ("vmlinuz", 4 * MIB)].map(|(name, len)| (name.to_string(), len));
        assert_eq!(names_and_sizes(&boot_dir), want);

        // A run again, or after an interrupted copy: what is there gives its
        // room back and is replaced.
        write_sized(&boot_dir.join("initrd"), 3 * MIB).unwrap();
        let free = need - 7 * MIB;
        staged.check_room(&boot_dir, free - 1).unwrap_err();
        staged.check_room(&boot_dir, free).unwrap();
        staged.install(&boot_dir).unwrap();
        assert_eq!(names_and_sizes(&boot_dir), want);
    }

    #[test]
    fn a_failed_or_empty_build_is_an_error() {
        let scratch = tempfile::tempdir().unwrap();
        StagedBootFiles::build(scratch.path(), |_, _| bail!("dracut failed")).unwrap_err();
        StagedBootFiles::build(scratch.path(), |_, initrd| write_sized(initrd, 0)).unwrap_err();
        assert!(names_and_sizes(scratch.path()).is_empty());
    }
}
