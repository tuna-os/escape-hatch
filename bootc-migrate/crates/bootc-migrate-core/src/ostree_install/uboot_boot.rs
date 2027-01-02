//! The OSTree-install route's boot entries on U-Boot (#1296).
//!
//! With efivarfs read-only, `efibootmgr` cannot write, and U-Boot keeps its
//! variables in `ubootefi.var` on the ESP. The helpers here edit that file
//! instead. Each takes the bytes or the parsed file and returns the result, so
//! the decisions are unit-tested; the few `*_in_file` functions do the I/O.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};

use crate::migration::rollback;
use crate::package_rollback::{uboot_esp_candidates, uboot_var_file_in};
use crate::uboot_efivars::{VarFile, boot_var_name, loader_on_esp, write_var_file};

/// The description of the systemd-boot entry, as `efibootmgr --label` sets it.
pub(crate) const SYSTEMD_BOOT_LABEL: &str = "Linux Boot Manager";

/// The `ubootefi.var` to edit instead of running `efibootmgr`, or `None` to
/// keep running it: efivarfs is read-only and the ESP at `esp` has the file.
pub(crate) fn var_file_for(proc_mounts: &str, esp: &str) -> Option<PathBuf> {
    uboot_var_file_in(proc_mounts, &uboot_esp_candidates(Path::new(esp)))
}

/// [`var_file_for`] with the mounts of this host.
pub(crate) fn host_var_file(esp: &str) -> Option<PathBuf> {
    var_file_for(
        &std::fs::read_to_string("/proc/mounts").unwrap_or_default(),
        esp,
    )
}

/// systemd-boot's loader on the ESP for CPU architecture `arch`
/// (`std::env::consts::ARCH`), as a firmware path: `\EFI\systemd\...`.
pub(crate) fn systemd_boot_loader(arch: &str) -> String {
    format!(
        "\\{}",
        super::esp_resident::systemd_boot_efi_for(arch).replace('/', "\\")
    )
}

/// The ESP's partition GUID, asked of the directory that holds `var_file`.
/// That directory is the ESP, also when `var_file_for` found the file in
/// `<boot>/efi` or `/efi` and not in `esp` itself. `lookup` maps a directory
/// to the PARTUUID of its partition.
pub(crate) fn var_file_partuuid(
    var_file: &Path,
    lookup: impl Fn(&str) -> Option<String>,
) -> Option<String> {
    lookup(var_file.parent()?.to_str()?)
}

/// On a U-Boot host, register `loader` as `description`, first in
/// `BootOrder`, in `var_file` instead of running `efibootmgr --create`.
/// `None` when there is no file to edit and `efibootmgr` is to run; else
/// whether the entry exists afterwards.
pub(crate) fn register_with(
    var_file: Option<&Path>,
    description: &str,
    loader: &str,
) -> Option<bool> {
    let var_file = var_file?;
    let partuuid = var_file_partuuid(var_file, super::esp_partuuid);
    Some(
        match register_entry_in_file(var_file, description, loader, partuuid.as_deref(), true) {
            Ok(id) => {
                println!(
                    "[nvram] \"{description}\" is Boot{id} in {}",
                    var_file.display()
                );
                true
            }
            Err(e) => {
                eprintln!(
                    "Warning: could not register \"{description}\" in {}: {e:#}",
                    var_file.display()
                );
                false
            }
        },
    )
}

/// [`register_with`] on the `ubootefi.var` of this host's ESP at `esp`.
pub(crate) fn register_on_host(esp: &str, description: &str, loader: &str) -> Option<bool> {
    register_with(host_var_file(esp).as_deref(), description, loader)
}

/// `BootOrder` as `efibootmgr` prints it: `0002,0000`.
fn order_string(file: &VarFile) -> String {
    file.boot_order()
        .iter()
        .map(|n| format!("{n:04X}"))
        .collect::<Vec<_>>()
        .join(",")
}

/// What `efibootmgr -v` would print for `file`, for the parsers that read
/// that: `BootNext`, `BootOrder` and one line per entry. The running kernel
/// does not see an edit of `ubootefi.var` until the next boot, so the file
/// is the state that the next boot will use.
pub(crate) fn nvram_text(file: &VarFile) -> String {
    let mut out = String::new();
    if let Some(next) = file.boot_next() {
        out.push_str(&format!("BootNext: {next:04X}\n"));
    }
    let order = order_string(file);
    if !order.is_empty() {
        out.push_str(&format!("BootOrder: {order}\n"));
    }
    out.push_str(&file.listing());
    out
}

/// [`nvram_text`] of the file at `path`.
pub(crate) fn read_nvram_in_file(path: &Path) -> Result<String> {
    let bytes = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    Ok(nvram_text(&VarFile::parse(&bytes)?))
}

/// Delete `BootNext` from the file at `path`, and read it back. Nothing is
/// written when it is not set.
pub(crate) fn clear_boot_next_in_file(path: &Path) -> Result<()> {
    let current = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    let mut file = VarFile::parse(&current)?;
    if !file.clear_boot_next() {
        return Ok(());
    }
    write_var_file(path, &file.serialize())?;
    let written = VarFile::parse(
        &std::fs::read(path).with_context(|| format!("reading {}", path.display()))?,
    )?;
    if let Some(next) = written.boot_next() {
        bail!("BootNext clear was not observed: Boot{next:04X} remains armed");
    }
    Ok(())
}

/// Make the entry `description` on the ESP partition `partuuid` load
/// `loader`, and return its number. Fails when the loader is not on the ESP
/// at `esp`, or when no existing entry gives the hard-drive node.
pub(crate) fn register_entry(
    file: &mut VarFile,
    esp: &Path,
    description: &str,
    loader: &str,
    partuuid: Option<&str>,
) -> Result<u16> {
    if !loader_on_esp(esp, loader) {
        bail!("{loader} is not on the ESP at {}", esp.display());
    }
    let prefix = file.esp_device_prefix(partuuid)?;
    file.upsert_boot_entry(description, loader, &prefix)
}

/// The `ubootefi.var` bytes with the entry registered and first in
/// `BootOrder`, when `first` is set, and its number.
pub(crate) fn entry_file_bytes(
    bytes: &[u8],
    esp: &Path,
    description: &str,
    loader: &str,
    partuuid: Option<&str>,
    first: bool,
) -> Result<(Vec<u8>, u16)> {
    let mut file = VarFile::parse(bytes)?;
    let num = register_entry(&mut file, esp, description, loader, partuuid)?;
    if first {
        file.put_boot_first(num);
    }
    Ok((file.serialize(), num))
}

/// Check that `bytes` hold entry `num` loading `loader` and, when `first`,
/// leading `BootOrder`.
fn verify_entry(bytes: &[u8], num: u16, loader: &str, first: bool) -> Result<()> {
    let file = VarFile::parse(bytes)?;
    let name = boot_var_name(num);
    if !file
        .loader_of(num)
        .is_some_and(|l| l.eq_ignore_ascii_case(loader))
    {
        bail!("{name} does not load {loader} in the file just written");
    }
    if first && file.boot_order().first() != Some(&num) {
        bail!("{name} is not first in BootOrder in the file just written");
    }
    Ok(())
}

/// Write the entry into the file at `path` and read it back. Returns the
/// number, as four hex digits.
pub(crate) fn register_entry_in_file(
    path: &Path,
    description: &str,
    loader: &str,
    partuuid: Option<&str>,
    first: bool,
) -> Result<String> {
    let esp = path.parent().context("ubootefi.var has no directory")?;
    let current = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    let (bytes, num) = entry_file_bytes(&current, esp, description, loader, partuuid, first)?;
    if bytes != current {
        write_var_file(path, &bytes)?;
    }
    let written = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    verify_entry(&written, num, loader, first)?;
    Ok(format!("{num:04X}"))
}

/// The `ubootefi.var` bytes with `BootOrder` set to `order` (`0002,0000`).
/// Fails on an empty or malformed order.
pub(crate) fn order_file_bytes(bytes: &[u8], order: &str) -> Result<Vec<u8>> {
    if order.is_empty() {
        bail!("refusing to write an empty UEFI BootOrder");
    }
    crate::package_rollback::boot_order_file_bytes(bytes, order)
}

/// Set `BootOrder` in the file at `path` and read it back.
pub(crate) fn set_boot_order_in_file(path: &Path, order: &str) -> Result<()> {
    let current = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    write_var_file(path, &order_file_bytes(&current, order)?)?;
    let written = VarFile::parse(
        &std::fs::read(path).with_context(|| format!("reading {}", path.display()))?,
    )?;
    let observed = order_string(&written);
    if !observed.eq_ignore_ascii_case(order) {
        bail!("BootOrder write was not observed: wanted {order}, found {observed}");
    }
    Ok(())
}

/// The firmware entry of the old system's shim or GRUB that the fallback in
/// `put_grub_first` puts first, found in the file the way it is in
/// `efibootmgr -v` output.
pub(crate) fn ostree_entry_in(file: &VarFile) -> Option<u16> {
    let id = rollback::parse_ostree_boot_entry_id(&file.listing())?;
    u16::from_str_radix(&id, 16).ok()
}

/// Put the existing shim/GRUB entry first, in the file at `path`. `None` when
/// there is no such entry.
pub(crate) fn put_ostree_entry_first_in_file(path: &Path) -> Result<Option<String>> {
    let current = std::fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    let mut file = VarFile::parse(&current)?;
    let Some(num) = ostree_entry_in(&file) else {
        return Ok(None);
    };
    file.put_boot_first(num);
    let bytes = file.serialize();
    if bytes != current {
        write_var_file(path, &bytes)?;
    }
    let written = VarFile::parse(&std::fs::read(path)?)?;
    if written.boot_order().first() != Some(&num) {
        bail!(
            "{} is not first in BootOrder in the file just written",
            boot_var_name(num)
        );
    }
    Ok(Some(format!("{num:04X}")))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::uboot_efivars::{FILE_NAME, GLOBAL_GUID};

    const RO: &str = "efivarfs /sys/firmware/efi/efivars efivarfs ro,nosuid 0 0\n";
    const RW: &str = "efivarfs /sys/firmware/efi/efivars efivarfs rw,nosuid 0 0\n";
    const PARTUUID: &str = "11223344-5566-7788-99aa-bbccddeeff00";
    const SHIM: &str = "\\EFI\\fedora\\shimaa64.efi";
    const SDBOOT: &str = "\\EFI\\systemd\\systemd-bootaa64.efi";

    /// A hard-drive node on GPT partition 1 with signature `PARTUUID`.
    fn hd(partuuid_bytes: [u8; 16]) -> Vec<u8> {
        let mut n = vec![0x04, 0x01, 42, 0];
        n.extend_from_slice(&1u32.to_le_bytes());
        n.extend_from_slice(&2048u64.to_le_bytes());
        n.extend_from_slice(&4096u64.to_le_bytes());
        n.extend_from_slice(&partuuid_bytes);
        n.extend_from_slice(&[0x02, 0x02]);
        n
    }

    fn esp_signature() -> [u8; 16] {
        [
            0x44, 0x33, 0x22, 0x11, 0x66, 0x55, 0x88, 0x77, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee,
            0xff, 0x00,
        ]
    }

    /// A U-Boot file with an unrelated variable, a Fedora entry on the ESP
    /// and `BootOrder` 0001,0000.
    fn sample() -> VarFile {
        let mut f = VarFile::new();
        f.set([7; 16], "Other", 3, vec![1, 2, 3, 4, 5]);
        f.set_boot_entry(1, "Fedora", &hd(esp_signature()), SHIM);
        f.set_boot_order(&[1, 0]);
        f
    }

    /// An ESP directory holding `ubootefi.var` and the loaders.
    fn esp_with(file: &VarFile, loaders: &[&str]) -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join(FILE_NAME), file.serialize()).unwrap();
        for l in loaders {
            let p = loaders_path(dir.path(), l);
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::fs::write(p, b"x").unwrap();
        }
        dir
    }

    fn loaders_path(esp: &Path, loader: &str) -> PathBuf {
        loader
            .split('\\')
            .filter(|p| !p.is_empty())
            .fold(esp.to_path_buf(), |p, c| p.join(c))
    }

    #[test]
    fn chooses_the_file_backend_only_when_efivarfs_is_read_only_and_the_file_exists() {
        let file = sample();
        let esp = esp_with(&file, &[]);
        let bare = tempfile::tempdir().unwrap();
        let esp_str = esp.path().to_str().unwrap();
        let bare_str = bare.path().to_str().unwrap();
        for (mounts, dir, want) in [
            (RO, esp_str, true),
            (RW, esp_str, false),
            (RO, bare_str, false),
            ("", esp_str, false),
        ] {
            assert_eq!(var_file_for(mounts, dir).is_some(), want, "{mounts} {dir}");
        }
        assert_eq!(
            var_file_for(RO, esp_str),
            Some(esp.path().join(FILE_NAME)),
            "the file, not efibootmgr"
        );
    }

    #[test]
    fn registering_edits_the_file_and_leaves_efibootmgr_to_other_hosts() {
        let before = sample();
        let esp = esp_with(&before, &[SDBOOT]);
        let path = esp.path().join(FILE_NAME);
        assert_eq!(register_with(None, "X", SDBOOT), None);
        let missing = "\\EFI\\none.efi";
        assert_eq!(register_with(Some(&path), "X", missing), Some(false));
        assert_eq!(std::fs::read(&path).unwrap(), before.serialize());
        assert_eq!(register_with(Some(&path), "X", SDBOOT), Some(true));
        let after = VarFile::parse(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(after.boot_order().first(), Some(&0));
        assert_eq!(after.loader_of(0).as_deref(), Some(SDBOOT));
    }

    #[test]
    fn the_systemd_boot_loader_follows_the_architecture() {
        assert_eq!(systemd_boot_loader("aarch64"), SDBOOT);
        assert_eq!(
            systemd_boot_loader("riscv64"),
            systemd_boot_loader("x86_64")
        );
        assert_eq!(
            systemd_boot_loader("x86_64"),
            "\\EFI\\systemd\\systemd-bootx64.efi"
        );
    }

    #[test]
    fn the_partuuid_is_asked_of_the_directory_that_holds_the_file() {
        // `var_file_for` finds the file in `<boot>/efi`, not in `<boot>`: the
        // ESP is the directory of the file, and the parent mount's PARTUUID
        // would name the wrong partition.
        let asked = std::cell::RefCell::new(Vec::new());
        let lookup = |dir: &str| {
            asked.borrow_mut().push(dir.to_string());
            (dir == "/boot/efi").then(|| PARTUUID.to_string())
        };
        let var_file = Path::new("/boot/efi").join(FILE_NAME);
        assert_eq!(
            var_file_partuuid(&var_file, lookup).as_deref(),
            Some(PARTUUID)
        );
        assert_eq!(*asked.borrow(), ["/boot/efi"]);
    }

    #[test]
    fn the_nvram_text_lists_boot_next_order_and_entries() {
        let mut f = sample();
        assert_eq!(
            nvram_text(&f),
            format!("BootOrder: 0001,0000\nBoot0001* Fedora\tFile({SHIM})\n")
        );
        f.set(GLOBAL_GUID, "BootNext", 0x7, 1u16.to_le_bytes().to_vec());
        assert!(nvram_text(&f).starts_with("BootNext: 0001\nBootOrder: 0001,0000\n"));
    }

    #[test]
    fn boot_next_is_cleared_in_the_file_and_only_when_set() {
        let mut armed = sample();
        armed.set(GLOBAL_GUID, "BootNext", 0x7, 1u16.to_le_bytes().to_vec());
        let esp = esp_with(&armed, &[]);
        let path = esp.path().join(FILE_NAME);
        clear_boot_next_in_file(&path).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), sample().serialize());
        let cleared = std::fs::read(&path).unwrap();
        std::fs::remove_file(path.with_file_name("ubootefi.var.bak")).unwrap();
        clear_boot_next_in_file(&path).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), cleared);
        assert!(
            !path.with_file_name("ubootefi.var.bak").exists(),
            "no write"
        );
    }

    #[test]
    fn the_file_in_a_sub_candidate_is_the_one_edited() {
        let before = sample();
        let boot = tempfile::tempdir().unwrap();
        let efi = boot.path().join("efi");
        std::fs::create_dir_all(&efi).unwrap();
        std::fs::write(efi.join(FILE_NAME), before.serialize()).unwrap();
        let found = uboot_var_file_in(RO, &uboot_esp_candidates(boot.path()));
        assert_eq!(found, Some(efi.join(FILE_NAME)));
    }

    #[test]
    fn a_new_systemd_boot_entry_keeps_the_drive_node_and_the_crc_is_valid() {
        let before = sample();
        let esp = esp_with(&before, &[SDBOOT]);
        let (bytes, num) = entry_file_bytes(
            &before.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            false,
        )
        .unwrap();
        assert_eq!(num, 0, "the lowest free number");
        // parse verifies magic, length and CRC.
        let after = VarFile::parse(&bytes).unwrap();
        assert_eq!(after.loader_of(0).as_deref(), Some(SDBOOT));
        assert_eq!(after.description_of(0).as_deref(), Some(SYSTEMD_BOOT_LABEL));
        assert!(after.is_active(0));
        assert_eq!(after.device_prefix_of(0), Some(hd(esp_signature())));
        assert_eq!(after.boot_order(), vec![1, 0], "not moved when not asked");
        assert_eq!(
            after.get(&[7; 16], "Other"),
            before.get(&[7; 16], "Other"),
            "unrelated variable"
        );
        assert_eq!(
            after.get(&GLOBAL_GUID, "Boot0001"),
            before.get(&GLOBAL_GUID, "Boot0001")
        );
    }

    #[test]
    fn unrelated_variables_keep_their_bytes_and_order() {
        let before = sample();
        let esp = esp_with(&before, &[SDBOOT]);
        let (bytes, _) = entry_file_bytes(
            &before.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            true,
        )
        .unwrap();
        let after = VarFile::parse(&bytes).unwrap();
        // The old variables come first, unchanged, in the old order.
        assert_eq!(
            &after.vars[..before.vars.len() - 1],
            &before.vars[..before.vars.len() - 1]
        );
        let old = before.serialize();
        assert_eq!(&bytes[24..24 + 40], &old[24..24 + 40], "first entry bytes");
        assert_eq!(after.boot_order(), vec![0, 1]);
    }

    #[test]
    fn an_existing_entry_is_reused_and_repointed() {
        let mut before = sample();
        before.set_boot_entry(
            3,
            SYSTEMD_BOOT_LABEL,
            &hd(esp_signature()),
            "\\EFI\\old\\loader.efi",
        );
        let esp = esp_with(&before, &[SDBOOT]);
        let (bytes, num) = entry_file_bytes(
            &before.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            true,
        )
        .unwrap();
        assert_eq!(num, 3);
        let after = VarFile::parse(&bytes).unwrap();
        assert_eq!(after.loader_of(3).as_deref(), Some(SDBOOT));
        assert_eq!(after.boot_numbers().len(), 2, "no second entry");
    }

    #[test]
    fn a_missing_loader_is_rejected() {
        let before = sample();
        let esp = esp_with(&before, &[]);
        let err = entry_file_bytes(
            &before.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            true,
        )
        .unwrap_err();
        assert!(format!("{err:#}").contains("is not on the ESP"), "{err:#}");
        // And the file on disk is untouched.
        let path = esp.path().join(FILE_NAME);
        assert!(
            register_entry_in_file(&path, SYSTEMD_BOOT_LABEL, SDBOOT, Some(PARTUUID), true)
                .is_err()
        );
        assert_eq!(std::fs::read(&path).unwrap(), before.serialize());
        assert!(!esp.path().join("ubootefi.var.bak").exists());
    }

    #[test]
    fn no_drive_node_is_invented() {
        let mut bare = VarFile::new();
        bare.set([7; 16], "Other", 3, vec![1]);
        let esp = esp_with(&bare, &[SDBOOT]);
        let err = entry_file_bytes(
            &bare.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            true,
        )
        .unwrap_err();
        assert!(format!("{err:#}").contains("not inventing"), "{err:#}");

        // An entry on another partition is not the ESP's.
        let other = {
            let mut f = VarFile::new();
            f.set_boot_entry(1, "Other disk", &hd([9; 16]), SHIM);
            f
        };
        let err = entry_file_bytes(
            &other.serialize(),
            esp.path(),
            SYSTEMD_BOOT_LABEL,
            SDBOOT,
            Some(PARTUUID),
            true,
        )
        .unwrap_err();
        assert!(
            format!("{err:#}").contains("is on the ESP partition"),
            "{err:#}"
        );
    }

    #[test]
    fn without_a_partition_guid_the_entries_must_agree() {
        let esp = esp_with(&sample(), &[SDBOOT]);
        let one = sample();
        assert!(register_entry(&mut one.clone(), esp.path(), "X", SDBOOT, None).is_ok());
        let mut two = sample();
        two.set_boot_entry(2, "Other disk", &hd([9; 16]), SHIM);
        assert!(register_entry(&mut two, esp.path(), "X", SDBOOT, None).is_err());
    }

    #[test]
    fn a_registered_entry_is_written_backed_up_and_read_back() {
        let before = sample();
        let esp = esp_with(&before, &[SDBOOT]);
        let path = esp.path().join(FILE_NAME);
        let id = register_entry_in_file(&path, SYSTEMD_BOOT_LABEL, SDBOOT, Some(PARTUUID), true)
            .unwrap();
        assert_eq!(id, "0000");
        let after = VarFile::parse(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(after.boot_order(), vec![0, 1]);
        assert_eq!(
            std::fs::read(esp.path().join("ubootefi.var.bak")).unwrap(),
            before.serialize(),
            "the first version is kept"
        );
        assert!(!esp.path().join("ubootefi.var.tmp").exists());
        // A second run changes nothing.
        let written = std::fs::read(&path).unwrap();
        register_entry_in_file(&path, SYSTEMD_BOOT_LABEL, SDBOOT, Some(PARTUUID), true).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), written);
    }

    #[test]
    fn boot_order_is_set_and_verified() {
        let before = sample();
        let esp = esp_with(&before, &[]);
        let path = esp.path().join(FILE_NAME);
        set_boot_order_in_file(&path, "0000,0001").unwrap();
        let after = VarFile::parse(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(after.boot_order(), vec![0, 1]);
        assert_eq!(after.get(&[7; 16], "Other"), before.get(&[7; 16], "Other"));
        assert_eq!(
            after.get(&GLOBAL_GUID, "Boot0001"),
            before.get(&GLOBAL_GUID, "Boot0001")
        );
        assert_eq!(
            std::fs::read(esp.path().join("ubootefi.var.bak")).unwrap(),
            before.serialize()
        );
        assert!(order_file_bytes(&before.serialize(), "").is_err());
        assert!(order_file_bytes(&before.serialize(), "zz").is_err());
        assert!(order_file_bytes(b"junk", "0001").is_err());
    }

    #[test]
    fn grub_is_put_first_and_an_unrelated_entry_is_left_alone() {
        let mut f = sample();
        f.set_boot_entry(
            2,
            "Windows",
            &hd(esp_signature()),
            "\\EFI\\Microsoft\\bootmgfw.efi",
        );
        f.set_boot_order(&[2, 1]);
        let esp = esp_with(&f, &[]);
        let path = esp.path().join(FILE_NAME);
        assert_eq!(
            put_ostree_entry_first_in_file(&path).unwrap().as_deref(),
            Some("0001")
        );
        let after = VarFile::parse(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(after.boot_order(), vec![1, 2]);
        assert_eq!(after.get(&[7; 16], "Other"), f.get(&[7; 16], "Other"));

        let mut none = VarFile::new();
        none.set_boot_entry(
            2,
            "Windows",
            &hd(esp_signature()),
            "\\EFI\\Microsoft\\bootmgfw.efi",
        );
        let esp = esp_with(&none, &[]);
        assert_eq!(
            put_ostree_entry_first_in_file(&esp.path().join(FILE_NAME)).unwrap(),
            None
        );
    }

    #[test]
    fn a_named_entry_for_the_target_goes_first() {
        let before = sample();
        let esp = esp_with(&before, &["\\EFI\\tuna\\shimaa64.efi"]);
        let path = esp.path().join(FILE_NAME);
        let id = register_entry_in_file(
            &path,
            "TunaOS",
            "\\EFI\\tuna\\shimaa64.efi",
            Some(PARTUUID),
            true,
        )
        .unwrap();
        assert_eq!(id, "0000");
        let after = VarFile::parse(&std::fs::read(&path).unwrap()).unwrap();
        assert_eq!(after.boot_order(), vec![0, 1]);
        assert_eq!(after.description_of(0).as_deref(), Some("TunaOS"));
        assert_eq!(after.device_prefix_of(0), Some(hd(esp_signature())));
        // The old system's entry stays for `undo`.
        assert_eq!(after.loader_of(1).as_deref(), Some(SHIM));
    }
}
