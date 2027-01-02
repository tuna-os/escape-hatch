//! Subcommand & library helper to automate return to the original OSTree deployment (issue #26).
//!
//! Re-orders UEFI `BootOrder` so the OSTree shim/GRUB boot entry takes priority over systemd-boot.
//! Does not delete the composefs deployment — just changes the default boot entry.

use super::shim_chain;
use crate::tpm_bridge;
use anyhow::{Context, Result, bail};
use std::path::Path;
use std::process::Command;

/// Where the migrated system keeps its own copy of the migration binary
/// for `rollback`: `bootc-migrate`, or `bootc-rebase` when that ran the
/// migration (both have `rollback`). The target image ships neither, and
/// the copy the user ran is wherever they ran it from (or, on a read-only
/// `/usr`, gone), so Phase 4 puts one here, in the `/var` the new system
/// mounts.
pub const ROLLBACK_BIN_DIR: &str = "/var/lib/bootc-migrate/bin";

/// `<ROLLBACK_BIN_DIR>/<file name of binary>`.
pub fn rollback_binary_for(binary: &Path) -> std::path::PathBuf {
    let name = binary
        .file_name()
        .unwrap_or_else(|| std::ffi::OsStr::new("bootc-migrate"));
    Path::new(ROLLBACK_BIN_DIR).join(name)
}

/// Copy `binary` to `dest` (the staged [`rollback_binary_for`]) through a
/// temporary file and a rename, mode 0755. Copying a file onto itself is a
/// no-op.
pub fn stage_rollback_binary(binary: &Path, dest: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    if std::fs::canonicalize(binary).ok() == std::fs::canonicalize(dest).ok() && dest.exists() {
        return Ok(());
    }
    let dir = dest
        .parent()
        .with_context(|| format!("{} has no parent directory", dest.display()))?;
    std::fs::create_dir_all(dir).with_context(|| format!("failed to create {}", dir.display()))?;
    let tmp = dir.join(".bootc-migrate.tmp");
    std::fs::copy(binary, &tmp)
        .with_context(|| format!("failed to copy {} to {}", binary.display(), tmp.display()))?;
    std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o755))
        .with_context(|| format!("failed to make {} executable", tmp.display()))?;
    std::fs::rename(&tmp, dest)
        .with_context(|| format!("failed to move {} to {}", tmp.display(), dest.display()))?;
    Ok(())
}

/// Whether `boot_root` has a boot entry of an OSTree deployment.
fn has_ostree_entry(boot_root: &Path) -> bool {
    std::fs::read_dir(boot_root.join("loader/entries")).is_ok_and(|entries| {
        entries.flatten().any(|e| {
            let name = e.file_name().to_string_lossy().into_owned();
            name.starts_with("ostree-") && name.ends_with(".conf")
        })
    })
}

/// The device that an fstab mounts at `/boot`, if it has its own.
fn separate_boot_device(fstab: &str) -> Option<&str> {
    fstab.lines().find_map(|line| {
        let mut fields = line.split_whitespace();
        let device = fields.next().filter(|device| !device.starts_with('#'))?;
        (fields.next()?.trim_end_matches('/') == "/boot").then_some(device)
    })
}

/// Mount `device` read-only at a private place and look for an OSTree entry.
fn device_has_ostree_entry(device: &str) -> Result<bool> {
    let dir = tempfile::tempdir().context("failed to create a temporary mount point")?;
    let output = Command::new("mount")
        .args(["-o", "ro", "--", device])
        .arg(dir.path())
        .output()
        .context("failed to execute mount")?;
    if !output.status.success() {
        bail!(boot_unreadable_message(
            device,
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    let found = has_ostree_entry(dir.path());
    let unmounted = Command::new("umount").arg(dir.path()).status();
    if !unmounted.is_ok_and(|status| status.success()) {
        eprintln!("Warning: could not unmount {}.", dir.path().display());
    }
    Ok(found)
}

/// Whether the old system can still start from its own `/boot`.
///
/// The new system may mount something else at `/boot`: Dakota mounts the ESP
/// there. Then the old `/boot` is a directory of the root filesystem
/// (`/sysroot/boot`), or a partition that only the fstab of the old
/// deployment names.
fn old_system_has_boot_entry(
    boot_roots: &[&Path],
    deploy_root: &Path,
    device_has_entry: impl Fn(&str) -> Result<bool>,
) -> Result<bool> {
    if boot_roots.iter().any(|root| has_ostree_entry(root)) {
        return Ok(true);
    }
    let subdirs = |dir: &Path| {
        std::fs::read_dir(dir)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .collect::<Vec<_>>()
    };
    for stateroot in subdirs(deploy_root) {
        for deployment in subdirs(&stateroot.join("deploy")) {
            let Ok(fstab) = std::fs::read_to_string(deployment.join("etc/fstab")) else {
                continue;
            };
            if let Some(device) = separate_boot_device(&fstab)
                && device_has_entry(device)?
            {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

// The refusals of `rollback` before it changes the boot order. The Linux app
// (linux/tunaos_media_writer/migrate_controller.py) matches short substrings
// of these: "rollback requires", "/sysroot/ostree not found",
// "already booted on OSTree", "No OSTree boot entry", "cannot read the old
// system's /boot partition" and "the firmware did not keep the new Fedora boot
// entry".
const NEEDS_UEFI_MESSAGE: &str = "rollback requires UEFI firmware.";
const OSTREE_REMOVED_MESSAGE: &str = "/sysroot/ostree not found — commit has already removed the OSTree deployment. \
     Rollback is not possible after commit.";
const ALREADY_ON_OSTREE_MESSAGE: &str = "already booted on OSTree — nothing to rollback.";
const NO_BOOT_ENTRY_MESSAGE: &str = "No OSTree boot entry (loader/entries/ostree-*.conf) found in /boot, \
     /sysroot/boot or the old system's own /boot partition.";
const FIRMWARE_DID_NOT_KEEP_MESSAGE: &str =
    "the firmware did not keep the new Fedora boot entry; the boot order is unchanged";

fn boot_unreadable_message(device: &str, mount_error: &str) -> String {
    format!("cannot read the old system's /boot partition {device}: {mount_error}")
}

/// Check prerequisites for rolling back to OSTree.
pub fn verify_rollback_prerequisites() -> Result<()> {
    // 1. UEFI firmware check
    if !Path::new("/sys/firmware/efi").exists() {
        bail!(NEEDS_UEFI_MESSAGE);
    }

    // 2. Commit check: /sysroot/ostree (or /ostree) must exist
    if !Path::new("/sysroot/ostree").exists() && !Path::new("/ostree").exists() {
        bail!(OSTREE_REMOVED_MESSAGE);
    }

    // 3. Booted state check: must currently be booted into composefs deployment
    let cmdline = std::fs::read_to_string("/proc/cmdline").unwrap_or_default();
    if !crate::composefs_karg::present(&cmdline) {
        bail!(ALREADY_ON_OSTREE_MESSAGE);
    }

    // 4. OSTree BLS entry check: the old system's /boot must still list it
    if !old_system_has_boot_entry(
        &[Path::new("/boot"), Path::new("/sysroot/boot")],
        Path::new("/sysroot/ostree/deploy"),
        device_has_ostree_entry,
    )? {
        bail!(NO_BOOT_ENTRY_MESSAGE);
    }

    Ok(())
}

/// Substrings that identify the pre-migration OSTree/GRUB boot entry — the
/// rollback escape hatch this module exists to restore. Matched
/// case-insensitively against an entry's label and its loader path.
///
/// Shared with [`crate::boot_cleanup`], which must never let a boot-entry
/// cleanup delete the very entry `run_rollback` would re-order back to the
/// front; both therefore have to agree on what "the rollback entry" is.
pub const OSTREE_ROLLBACK_MARKERS: &[&str] = &["fedora", "shim", "efi\\fedora", "grub"];

/// Whether an entry's label (and loader path, when it has one) identifies
/// it as the OSTree/GRUB rollback entry.
pub fn is_ostree_rollback_entry(label: &str, loader_path: Option<&str>) -> bool {
    let haystack = match loader_path {
        Some(p) => format!("{label} {p}"),
        None => label.to_string(),
    }
    .to_ascii_lowercase();
    OSTREE_ROLLBACK_MARKERS.iter().any(|m| haystack.contains(m))
}

/// Parse output of `efibootmgr` or `efibootmgr -v` to locate the OSTree/Fedora boot entry ID.
/// Searches for lines starting with `BootXXXX` matching any of
/// [`OSTREE_ROLLBACK_MARKERS`].
pub fn parse_ostree_boot_entry_id(efibootmgr_output: &str) -> Option<String> {
    for line in efibootmgr_output.lines() {
        let line_trim = line.trim();
        if let Some(rest) = line_trim.strip_prefix("Boot")
            && rest.len() >= 4
            && rest[..4].chars().all(|c| c.is_ascii_hexdigit())
        {
            let id = &rest[..4];
            let line_lower = line_trim[8..].to_ascii_lowercase();
            // The target's own shim (#167 C2) names "shim" too, and is not
            // the way back.
            let target_shim = super::shim_chain::SHIM_LAYOUTS
                .iter()
                .any(|layout| line_lower.contains(&format!("\\efi\\{}\\", layout.esp_dir)));
            if !target_shim
                && OSTREE_ROLLBACK_MARKERS
                    .iter()
                    .any(|m| line_lower.contains(m))
            {
                return Some(id.to_string());
            }
        }
    }
    None
}

/// Parse current `BootOrder: XXXX,YYYY,...` line from `efibootmgr` output.
pub fn parse_boot_order(efibootmgr_output: &str) -> Option<String> {
    parse_nvram_scalar(efibootmgr_output, "BootOrder:")
}

/// Parse the `BootCurrent: XXXX` line from `efibootmgr` output — the entry
/// the running system actually booted from, which no cleanup may delete.
pub fn parse_boot_current(efibootmgr_output: &str) -> Option<String> {
    parse_nvram_scalar(efibootmgr_output, "BootCurrent:")
}

fn parse_nvram_scalar(efibootmgr_output: &str, key: &str) -> Option<String> {
    for line in efibootmgr_output.lines() {
        let line_trim = line.trim();
        if let Some(value) = line_trim.strip_prefix(key) {
            return Some(value.trim().to_string());
        }
    }
    None
}

/// Build new `BootOrder` putting `target_id` first.
pub fn build_new_boot_order(current_order: &str, target_id: &str) -> String {
    let mut ids: Vec<String> = vec![target_id.to_string()];
    for id in current_order.split(',') {
        let id_trim = id.trim();
        if !id_trim.is_empty() && !id_trim.eq_ignore_ascii_case(target_id) {
            ids.push(id_trim.to_string());
        }
    }
    ids.join(",")
}

/// The note for a target whose signing key is still in the MOK list after a
/// rollback. Removing the key needs a MokManager confirmation on the next
/// start, and the user may come back to the target later, so rollback tells
/// them how instead of removing it.
///
/// `test_key_output` is what `mokutil --ignore-keyring --test-key` said;
/// `None` means the key file is absent or mokutil is missing, and then there
/// is nothing to say and nothing to fail the rollback over. Its exit codes
/// differ between versions, so its message decides, not its status.
pub fn mok_rollback_note(
    layout: &shim_chain::ShimLayout,
    key_present: bool,
    test_key_output: Option<&str>,
) -> Option<String> {
    if !key_present {
        return None;
    }
    if !test_key_output.is_some_and(shim_chain::test_key_says_enrolled) {
        return None;
    }
    let cert = layout.image_file(layout.cert);
    Some(format!(
        "Secure Boot: {}'s signing key is still in the MOK list, so shim on this \
         computer still trusts software signed by {}. To remove it, run `sudo mokutil \
         --delete {}` before you reboot. The next start then shows the blue MokManager \
         screen once: choose \"Delete MOK\" and confirm.",
        layout.label,
        layout.label,
        cert.display()
    ))
}

/// Print [`mok_rollback_note`] for each layout whose key is still enrolled.
/// A missing mokutil or an absent key prints nothing.
fn print_mok_rollback_notes() {
    for layout in shim_chain::SHIM_LAYOUTS {
        let cert = layout.image_file(layout.cert);
        let key_present = cert.exists();
        let test_key_output = if key_present {
            Command::new("mokutil")
                .args(["--ignore-keyring", "--test-key"])
                .arg(&cert)
                .output()
                .ok()
                // mokutil's exit codes differ between versions, so read the
                // message even when it exits non-zero.
                .map(|out| {
                    format!(
                        "{}{}",
                        String::from_utf8_lossy(&out.stdout),
                        String::from_utf8_lossy(&out.stderr)
                    )
                })
        } else {
            None
        };
        if let Some(note) = mok_rollback_note(layout, key_present, test_key_output.as_deref()) {
            println!("{note}");
        }
    }
}

fn set_boot_order_and_report(
    target_id: &str,
    new_order: &str,
    dry_run: bool,
    set_boot_order: impl FnOnce(&str) -> Result<()>,
    report_mok_notes: impl FnOnce(),
) -> Result<()> {
    println!("Reordering UEFI BootOrder to prioritize entry {target_id} (Fedora/OSTree)...");
    if dry_run {
        println!("[DRY RUN] Would execute: efibootmgr --bootorder {new_order}");
    } else {
        set_boot_order(new_order)?;
        println!("Successfully set UEFI BootOrder to: {new_order}");
    }

    report_mok_notes();
    Ok(())
}

/// The output of `efibootmgr -v`: every boot entry and the boot order.
fn read_boot_entries() -> Result<String> {
    let output = Command::new("efibootmgr")
        .arg("-v")
        .output()
        .context("failed to invoke efibootmgr")?;
    if !output.status.success() {
        bail!(
            "efibootmgr failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

/// Remove the temporary TPM2 key slots that the first-boot unit did not
/// ([`crate::tpm_bridge`]): after a rollback the unit does not run, and such
/// a slot unlocks the disk for any boot chain.
///
/// Only a slot that a deployment's record names by number, and that the LUKS
/// metadata proves is still the temporary one, is wiped. Any other slot stays.
/// A failure never stops the rollback. The record line goes with its slot.
fn remove_temporary_slots(
    deploy_root: &Path,
    dry_run: bool,
    read_metadata: impl Fn(&str) -> Result<String>,
    mut wipe: impl FnMut(&str, &str) -> Result<()>,
) {
    let Ok(deployments) = std::fs::read_dir(deploy_root) else {
        return;
    };
    for deployment in deployments.flatten() {
        let record = deployment
            .path()
            .join("etc")
            .join(tpm_bridge::BRIDGE_STATE_REL);
        let Ok(text) = std::fs::read_to_string(&record) else {
            continue;
        };
        let mut left = String::new();
        for line in text.lines() {
            let removed = match line.split_whitespace().collect::<Vec<_>>()[..] {
                [uuid, slot] => {
                    let dev = format!("/dev/disk/by-uuid/{uuid}");
                    remove_temporary_slot(&dev, slot, dry_run, &read_metadata, &mut wipe)
                }
                _ => false,
            };
            if !removed {
                left.push_str(line);
                left.push('\n');
            }
        }
        if left == text {
            continue;
        }
        let saved = if left.is_empty() {
            std::fs::remove_file(&record)
        } else {
            std::fs::write(&record, left)
        };
        if let Err(e) = saved {
            // Harmless: a later run checks the slot again and finds it gone.
            eprintln!("Warning: could not update {}: {e}", record.display());
        }
    }
}

/// Whether `slot` was the temporary one and is now gone from `dev`.
fn remove_temporary_slot(
    dev: &str,
    slot: &str,
    dry_run: bool,
    read_metadata: impl Fn(&str) -> Result<String>,
    mut wipe: impl FnMut(&str, &str) -> Result<()>,
) -> bool {
    match read_metadata(dev) {
        Err(e) => {
            eprintln!("Warning: cannot read the key slots of {dev} ({e:#}); slot {slot} stays.");
            false
        }
        Ok(json) if !tpm_bridge::is_temporary_slot(&json, slot) => {
            println!(
                "Key slot {slot} on {dev} is not the temporary TPM2 slot of the migration; it stays."
            );
            false
        }
        Ok(_) if dry_run => {
            println!("[DRY RUN] Would remove the temporary TPM2 key slot {slot} from {dev}");
            false
        }
        Ok(_) => match wipe(dev, slot) {
            Ok(()) => {
                println!("Removed the temporary TPM2 key slot {slot} from {dev}.");
                true
            }
            Err(e) => {
                eprintln!(
                    "Warning: could not remove the temporary TPM2 key slot {slot} from {dev} \
                     ({e:#}). It unlocks the disk for any system on this computer. To remove \
                     it, run `sudo systemd-cryptenroll --wipe-slot={slot} {dev}`."
                );
                false
            }
        },
    }
}

fn wipe_slot(dev: &str, slot: &str) -> Result<()> {
    let status = Command::new("systemd-cryptenroll")
        .arg(format!("--wipe-slot={slot}"))
        .arg(dev)
        .status()
        .context("failed to execute systemd-cryptenroll")?;
    if !status.success() {
        bail!("systemd-cryptenroll failed: {status}");
    }
    Ok(())
}

/// Execute rollback: re-orders UEFI BootOrder to prioritize OSTree deployment.
pub fn run_rollback(reboot: bool, dry_run: bool) -> Result<()> {
    if !dry_run {
        verify_rollback_prerequisites()?;
        // Going back on purpose: stop queuing the target's Secure Boot key.
        super::shim_chain::disarm_requeue();
    }

    if dry_run {
        println!("*** DRY RUN MODE — no changes will be made ***");
    }

    println!("Checking UEFI NVRAM boot entries...");

    let mut txt = read_boot_entries()?;
    let target_id = parse_ostree_boot_entry_id(&txt);

    let target_id = match target_id {
        Some(id) => id,
        None => {
            println!("No existing Fedora entry found in NVRAM; attempting to re-register...");
            if !dry_run {
                let status = Command::new("efibootmgr")
                    .args([
                        "--create",
                        "--label",
                        "Fedora",
                        "--loader",
                        "\\EFI\\fedora\\shimx64.efi",
                    ])
                    .status()
                    .context("failed to execute efibootmgr --create")?;
                if !status.success() {
                    bail!("Failed to re-register Fedora boot entry in UEFI NVRAM via efibootmgr.");
                }
                // The firmware picks the number of the new entry, and
                // efibootmgr puts it into the boot order: read both again.
                txt = read_boot_entries()?;
                parse_ostree_boot_entry_id(&txt).context(FIRMWARE_DID_NOT_KEEP_MESSAGE)?
            } else {
                println!(
                    "[DRY RUN] Would execute: efibootmgr --create --label Fedora --loader \\EFI\\fedora\\shimx64.efi"
                );
                "(new entry)".to_string()
            }
        }
    };

    let current_order = parse_boot_order(&txt).unwrap_or_default();
    let new_order = build_new_boot_order(&current_order, &target_id);

    set_boot_order_and_report(
        &target_id,
        &new_order,
        dry_run,
        |new_order| {
            let status = Command::new("efibootmgr")
                .args(["--bootorder", new_order])
                .status()
                .context("failed to execute efibootmgr --bootorder")?;
            if !status.success() {
                bail!("Failed to set UEFI BootOrder via efibootmgr.");
            }
            Ok(())
        },
        print_mok_rollback_notes,
    )?;

    // After the boot order: if that fails, the new system still starts next
    // and still needs the slot.
    remove_temporary_slots(
        Path::new(crate::rebase_controller::COMPOSEFS_DEPLOY_ROOT),
        dry_run,
        tpm_bridge::luks_json,
        wipe_slot,
    );

    if reboot {
        println!("Triggering reboot into OSTree deployment...");
        if dry_run {
            println!("[DRY RUN] Would execute: systemctl reboot");
        } else {
            let status = Command::new("systemctl")
                .arg("reboot")
                .status()
                .context("failed to execute systemctl reboot")?;
            if !status.success() {
                bail!("Failed to trigger systemctl reboot.");
            }
        }
    } else {
        println!(
            "Reboot now to return to the old OSTree system. \
             Run bootc-migrate commit when ready to finalize."
        );
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refusals_keep_the_substrings_the_linux_app_matches() {
        // linux/tunaos_media_writer/migrate_controller.py matches these.
        for (message, needle) in [
            (NEEDS_UEFI_MESSAGE.to_string(), "rollback requires"),
            (
                OSTREE_REMOVED_MESSAGE.to_string(),
                "/sysroot/ostree not found",
            ),
            (NO_BOOT_ENTRY_MESSAGE.to_string(), "No OSTree boot entry"),
            (
                boot_unreadable_message("UUID=boot", "wrong fs type"),
                "cannot read the old system's /boot partition",
            ),
            (
                FIRMWARE_DID_NOT_KEEP_MESSAGE.to_string(),
                "the firmware did not keep the new Fedora boot entry",
            ),
            (
                ALREADY_ON_OSTREE_MESSAGE.to_string(),
                "already booted on OSTree",
            ),
        ] {
            assert!(message.contains(needle), "{message:?} lost {needle:?}");
        }
    }

    #[test]
    fn the_old_boot_entry_is_found_wherever_the_old_boot_is() {
        // Run 52783076497: Dakota mounts the ESP at /boot, so the entry of the
        // old system is under /sysroot/boot, and rollback refused.
        let entry = "loader/entries/ostree-1.conf";
        let fstab = "# /boot is separate\nUUID=root / btrfs subvol=root 0 0\n\
                     UUID=esp /boot/efi vfat umask=0077 0 2\nUUID=boot /boot ext4 defaults 1 2\n";
        // (the file with the entry, the old fstab, the device with one, found)
        for (file, fstab, device, expected) in [
            (Some("boot"), "", None, true),
            (Some("sysroot-boot"), "", None, true),
            (None, fstab, Some("UUID=boot"), true),
            (None, fstab, None, false),
            (
                None,
                "UUID=esp /boot/efi vfat defaults 0 2\n",
                Some("UUID=esp"),
                false,
            ),
            (None, "", None, false),
        ] {
            let dir = tempfile::tempdir().unwrap();
            let etc = dir.path().join("deploy/default/deploy/abc.0/etc");
            std::fs::create_dir_all(&etc).unwrap();
            std::fs::write(etc.join("fstab"), fstab).unwrap();
            if let Some(boot) = file {
                let path = dir.path().join(boot).join(entry);
                std::fs::create_dir_all(path.parent().unwrap()).unwrap();
                std::fs::write(path, "").unwrap();
            }
            let roots = [dir.path().join("boot"), dir.path().join("sysroot-boot")];
            let found = old_system_has_boot_entry(
                &[&roots[0], &roots[1]],
                &dir.path().join("deploy"),
                |asked| Ok(Some(asked) == device),
            )
            .unwrap();
            assert_eq!(found, expected, "{file:?} {fstab:?} {device:?}");
        }
    }

    #[test]
    fn an_old_boot_partition_that_cannot_be_read_stops_the_rollback() {
        let dir = tempfile::tempdir().unwrap();
        let etc = dir.path().join("default/deploy/abc.0/etc");
        std::fs::create_dir_all(&etc).unwrap();
        std::fs::write(etc.join("fstab"), "UUID=boot /boot ext4 defaults 1 2\n").unwrap();
        assert!(old_system_has_boot_entry(&[], dir.path(), |_| bail!("no device")).is_err());
    }

    #[test]
    fn rollback_binary_is_staged_executable_and_idempotent() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let src = dir.path().join("bootc-migrate");
        std::fs::write(&src, b"#!/bin/sh\n").unwrap();
        let dest = dir.path().join("var/lib/bootc-migrate/bin/bootc-migrate");
        stage_rollback_binary(&src, &dest).unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"#!/bin/sh\n");
        let mode = std::fs::metadata(&dest).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o755);
        // Again, and from the staged copy itself.
        stage_rollback_binary(&src, &dest).unwrap();
        stage_rollback_binary(&dest, &dest).unwrap();
        assert_eq!(std::fs::read(&dest).unwrap(), b"#!/bin/sh\n");
        assert!(!dest.with_file_name(".bootc-migrate.tmp").exists());
        assert_eq!(
            rollback_binary_for(Path::new("/var/usrlocal/bin/bootc-rebase")),
            Path::new("/var/lib/bootc-migrate/bin/bootc-rebase")
        );
    }

    #[test]
    fn test_parse_ostree_boot_entry_id() {
        let sample = "\
BootCurrent: 0001\n\
Timeout: 1 seconds\n\
BootOrder: 0001,0000,0002\n\
Boot0000* Fedora\tHD(1,GPT,123)/File(\\EFI\\fedora\\shimx64.efi)\n\
Boot0001* Linux Boot Manager\tHD(1,GPT,123)/File(\\EFI\\systemd\\systemd-bootx64.efi)\n\
";
        assert_eq!(parse_ostree_boot_entry_id(sample), Some("0000".to_string()));
    }

    /// #167 C2: with Secure Boot on, the target starts through its own shim,
    /// which a "shim" marker alone would take for the way back.
    #[test]
    fn the_targets_own_shim_is_not_the_rollback_entry() {
        let sample = "\
BootCurrent: 0000\n\
BootOrder: 0000,0003\n\
Boot0000* Dakota\tHD(1,GPT,123)/File(\\EFI\\dakota\\shimx64.efi)\n\
Boot0003* Fedora\tHD(1,GPT,123)/File(\\EFI\\fedora\\shimx64.efi)\n\
";
        assert_eq!(parse_ostree_boot_entry_id(sample), Some("0003".to_string()));
    }

    #[test]
    fn mok_rollback_note_needs_the_key_and_an_enrolled_test() {
        let layout = &shim_chain::SHIM_LAYOUTS[0];
        let cert = layout.image_file(layout.cert);
        let note = mok_rollback_note(layout, true, Some("... is already enrolled"))
            .expect("an enrolled key gets a note");
        assert!(note.contains("mokutil --delete"));
        assert!(note.contains(&cert.display().to_string()));
        assert!(note.contains(layout.label));

        assert_eq!(mok_rollback_note(layout, true, Some("not enrolled")), None);
        assert_eq!(
            mok_rollback_note(layout, false, Some("already enrolled")),
            None
        );
        assert_eq!(mok_rollback_note(layout, true, None), None);
    }

    #[test]
    fn rollback_reports_an_enrolled_key_after_reordering_succeeds() {
        use std::cell::RefCell;

        let events = RefCell::new(Vec::new());
        let layout = &shim_chain::SHIM_LAYOUTS[0];
        set_boot_order_and_report(
            "0000",
            "0000,0001",
            false,
            |order| {
                events.borrow_mut().push(format!("boot-order:{order}"));
                Ok(())
            },
            || {
                let note = mok_rollback_note(layout, true, Some("already enrolled"))
                    .expect("enrolled key gets a rollback note");
                events.borrow_mut().push(format!("notice:{note}"));
            },
        )
        .unwrap();

        let events = events.into_inner();
        assert!(events[0].starts_with("boot-order:"));
        assert!(events[1].starts_with("notice:Secure Boot:"));
        assert!(events[1].contains("mokutil --delete"));

        let notice_printed = RefCell::new(false);
        let result = set_boot_order_and_report(
            "0000",
            "0000,0001",
            false,
            |_| anyhow::bail!("efibootmgr failed"),
            || *notice_printed.borrow_mut() = true,
        );
        assert!(result.is_err());
        assert!(!notice_printed.into_inner());
    }

    /// Slot 1 is the source's PCR 7 slot, slot 2 the temporary one.
    const LUKS: &str = r#"{"keyslots":{"0":{},"1":{},"2":{}},"tokens":{"0":{"type":"systemd-tpm2","keyslots":["1"],"tpm2-pcrs":[7]},"1":{"type":"systemd-tpm2","keyslots":["2"],"tpm2-pcrs":[]}}}"#;

    /// Run the slot removal over one deployment with `record`. Returns the
    /// `(device, slot)` wipes and the record that is left.
    fn remove_slots(
        record: Option<&str>,
        dry_run: bool,
        metadata: Option<&str>,
        wipe_works: bool,
    ) -> (Vec<(String, String)>, Option<String>) {
        let dir = tempfile::tempdir().unwrap();
        let etc = dir.path().join("0123abcd/etc");
        std::fs::create_dir_all(etc.join("bootc-migrate")).unwrap();
        let state = etc.join(tpm_bridge::BRIDGE_STATE_REL);
        if let Some(record) = record {
            std::fs::write(&state, record).unwrap();
        }
        let mut wiped = Vec::new();
        remove_temporary_slots(
            dir.path(),
            dry_run,
            |_| metadata.map(str::to_string).context("unreadable"),
            |dev, slot| {
                wiped.push((dev.to_string(), slot.to_string()));
                anyhow::ensure!(wipe_works, "wipe failed");
                Ok(())
            },
        );
        (wiped, std::fs::read_to_string(&state).ok())
    }

    #[test]
    fn rollback_removes_the_recorded_temporary_slot() {
        let wipe = |uuid: &str| (format!("/dev/disk/by-uuid/{uuid}"), "2".to_string());
        assert_eq!(
            remove_slots(Some("uuid-1 2\nuuid-2 2\n"), false, Some(LUKS), true),
            (vec![wipe("uuid-1"), wipe("uuid-2")], None)
        );
        // A failed wipe keeps the record, for the next rollback or boot.
        assert_eq!(
            remove_slots(Some("uuid-1 2\n"), false, Some(LUKS), false),
            (vec![wipe("uuid-1")], Some("uuid-1 2\n".to_string()))
        );
    }

    /// #504: the source's PCR 7 slot and passphrases always stay.
    #[test]
    fn rollback_wipes_nothing_without_proof() {
        // (what, record, dry run, metadata)
        let cases = [
            ("no record", None, false, Some(LUKS)),
            ("empty record", Some(""), false, Some(LUKS)),
            ("no slot in the record", Some("uuid-1\n"), false, Some(LUKS)),
            (
                "a type, not a slot",
                Some("uuid-1 tpm2\n"),
                false,
                Some(LUKS),
            ),
            ("a passphrase", Some("uuid-1 0\n"), false, Some(LUKS)),
            ("the source's slot", Some("uuid-1 1\n"), false, Some(LUKS)),
            ("a slot that is gone", Some("uuid-1 3\n"), false, Some(LUKS)),
            ("unreadable metadata", Some("uuid-1 2\n"), false, None),
            ("dry run", Some("uuid-1 2\n"), true, Some(LUKS)),
        ];
        for (what, record, dry_run, metadata) in cases {
            let (wiped, left) = remove_slots(record, dry_run, metadata, true);
            assert!(wiped.is_empty(), "{what}: {wiped:?}");
            assert_eq!(left.as_deref(), record, "{what}: the record stays");
        }
    }

    #[test]
    fn test_parse_boot_order() {
        let sample = "\
BootCurrent: 0001\n\
Timeout: 1 seconds\n\
BootOrder: 0001,0000,0002\n\
";
        assert_eq!(parse_boot_order(sample), Some("0001,0000,0002".to_string()));
    }

    #[test]
    fn test_parse_boot_current() {
        let sample = "\
BootCurrent: 0001\n\
Timeout: 1 seconds\n\
BootOrder: 0001,0000,0002\n\
";
        assert_eq!(parse_boot_current(sample), Some("0001".to_string()));
        assert_eq!(parse_boot_current("BootOrder: 0001\n"), None);
    }

    #[test]
    fn test_build_new_boot_order() {
        assert_eq!(
            build_new_boot_order("0001,0000,0002", "0000"),
            "0000,0001,0002"
        );
        assert_eq!(build_new_boot_order("0000,0001", "0000"), "0000,0001");
        assert_eq!(build_new_boot_order("", "0000"), "0000");
    }

    #[test]
    fn is_ostree_rollback_entry_cases() {
        // (label, loader_path, expected) — the rollback entry has to be
        // recognizable from either half, since firmware labels vary.
        let cases: &[(&str, Option<&str>, bool)] = &[
            ("Fedora", Some("\\EFI\\fedora\\shimx64.efi"), true),
            // Label alone is generic, but the loader path names shim.
            ("UEFI OS", Some("\\EFI\\fedora\\shimx64.efi"), true),
            // Loader path alone is generic, but the label names GRUB.
            ("GRUB2 bootloader", Some("\\EFI\\BOOT\\BOOTX64.EFI"), true),
            // No loader path at all: label still decides.
            ("Fedora", None, true),
            // systemd-boot is the *migrated* entry, never the rollback one.
            (
                "Linux Boot Manager",
                Some("\\EFI\\systemd\\systemd-bootx64.efi"),
                false,
            ),
            (
                "Windows Boot Manager",
                Some("\\EFI\\Microsoft\\Boot\\bootmgfw.efi"),
                false,
            ),
            ("UEFI OS", Some("\\EFI\\BOOT\\BOOTX64.EFI"), false),
            // Case-insensitive on both halves.
            ("FEDORA LINUX", None, true),
        ];
        for (label, loader, expected) in cases {
            assert_eq!(
                is_ostree_rollback_entry(label, *loader),
                *expected,
                "label={label} loader={loader:?}"
            );
        }
    }
}
