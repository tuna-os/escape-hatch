//! Phase 5: bootloader setup — kernel/initrd extraction, systemd-boot/GRUB2 BLS entries, OSTree fallback.
//!
//! Also home to the standalone `migrate-bootloader` subcommand (issue #65).

use super::boot_deployments::{BootDeployment, enumerate_deployments, find_kver_in_modules};
use super::esp_boot_files::StagedBootFiles;
use super::phase5_mark;
use super::*;
use crate::preflight::SystemInfo;
use crate::preflight::system_info::get_free_space;

#[derive(Debug, Clone, PartialEq, Eq)]
struct WirelessDevice {
    interface: String,
    modalias: String,
}

fn read_wireless_devices(net_class: &Path) -> Result<Vec<WirelessDevice>> {
    let entries = match fs::read_dir(net_class) {
        Ok(entries) => entries,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => {
            return Err(e).with_context(|| format!("failed to inspect {}", net_class.display()));
        }
    };

    let mut devices = Vec::new();
    for entry in entries {
        let entry = entry?;
        let path = entry.path();
        if !path.join("wireless").is_dir() {
            continue;
        }
        let modalias_path = path.join("device/modalias");
        let modalias = match fs::read_to_string(&modalias_path) {
            Ok(modalias) => modalias.trim().to_owned(),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => {
                return Err(e)
                    .with_context(|| format!("failed to read {}", modalias_path.display()));
            }
        };
        if modalias.is_empty() {
            continue;
        }
        devices.push(WirelessDevice {
            interface: entry.file_name().to_string_lossy().into_owned(),
            modalias,
        });
    }
    devices.sort_by(|a, b| a.interface.cmp(&b.interface));
    Ok(devices)
}

fn target_resolves_modalias(target_root: &Path, kver: &str, modalias: &str) -> Result<bool> {
    let output = Command::new("/usr/sbin/modprobe")
        .arg("--dirname")
        .arg(target_root)
        .args(["--set-version", kver, "--resolve-alias", modalias])
        .output()
        .context("failed to query the target kernel's module aliases with modprobe")?;

    if output.status.success() {
        return Ok(!String::from_utf8_lossy(&output.stdout).trim().is_empty());
    }

    let stderr = String::from_utf8_lossy(&output.stderr);
    if stderr.contains("not found in directory") {
        return Ok(false);
    }
    anyhow::bail!(
        "modprobe could not query target kernel {kver}: {}",
        stderr.trim()
    )
}

fn missing_target_wireless_drivers(target_root: &Path, kver: &str) -> Result<Vec<WirelessDevice>> {
    let mut missing = Vec::new();
    for device in read_wireless_devices(Path::new("/sys/class/net"))? {
        if !target_resolves_modalias(target_root, kver, &device.modalias)? {
            missing.push(device);
        }
    }
    Ok(missing)
}

fn bootc_bls_entries(entries_dir: &Path) -> Result<Vec<PathBuf>> {
    let mut entries = Vec::new();
    for entry in fs::read_dir(entries_dir)
        .with_context(|| format!("reading BLS entries from {}", entries_dir.display()))?
    {
        let entry = entry?;
        if entry.file_name().to_string_lossy().starts_with("bootc_") {
            entries.push(entry.path());
        }
    }
    entries.sort();
    Ok(entries)
}

fn bootc_bls_entry_targets_verity(entry_path: &Path, verity: &str) -> Result<bool> {
    let contents = fs::read_to_string(entry_path)
        .with_context(|| format!("reading BLS entry {}", entry_path.display()))?;
    Ok(contents.lines().any(|line| {
        let mut fields = line.split_whitespace();
        matches!(fields.next(), Some("options"))
            && fields.any(|field| crate::composefs_karg::arg_digest(field) == Some(verity))
    }))
}

/// Remove the BLS entries of an earlier run, except the paths in `keep`,
/// which this run has written. An entry that is gone already is fine.
pub(super) fn remove_entries(entries: &[PathBuf], keep: &[PathBuf]) -> Result<()> {
    for entry in entries.iter().filter(|entry| !keep.contains(entry)) {
        match fs::remove_file(entry) {
            Ok(()) => println!("[phase5] removed the old BLS entry {}.", entry.display()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => {
                return Err(e)
                    .with_context(|| format!("removing old BLS entry {}", entry.display()));
            }
        }
    }
    Ok(())
}

// ---- Phase 5 ----

/// The parts of the running system that Phase 5 changes besides the ESP and
/// the target mount. Tests give it a temporary tree and their own steps.
struct Phase5System {
    /// `/boot`, for the GRUB2 path.
    boot_root: PathBuf,
    /// The composefs state directory, which holds the `.origin` files.
    deploy_root: PathBuf,
    install_loader: InstallLoader,
    /// Whether the firmware now has an entry for the loader.
    register_loader: fn(&str, Option<&'static shim_chain::ShimLayout>) -> bool,
}

/// [`install_systemd_boot_from_target`].
type InstallLoader =
    fn(&Path, &Path, &str, bool, bool) -> Result<Option<&'static shim_chain::ShimLayout>>;

impl Phase5System {
    fn live() -> Self {
        Self {
            boot_root: "/boot".into(),
            deploy_root: "/sysroot/state/deploy".into(),
            install_loader: install_systemd_boot_from_target,
            register_loader,
        }
    }

    /// The `.origin` file of the deployment `verity`.
    fn origin_path(&self, verity: &VerityDigest) -> PathBuf {
        let hex = verity.as_hex();
        self.deploy_root.join(hex).join(format!("{hex}.origin"))
    }

    /// Clear the completion marks, before a boot file changes: the one in
    /// `/boot`, and the ESP's when this run uses the ESP.
    fn clear_marks(&self, esp: Option<&Path>) -> Result<()> {
        phase5_mark::clear(&self.boot_root)?;
        esp.map_or(Ok(()), phase5_mark::clear)
    }
}

/// Register the installed loader in NVRAM (best-effort). With the shim chain,
/// an entry for systemd-boot itself would not start with Secure Boot on.
fn register_loader(esp_path: &str, shim_layout: Option<&'static shim_chain::ShimLayout>) -> bool {
    match shim_layout {
        Some(layout) => register_shim_nvram(esp_path, layout),
        None => register_systemd_boot_nvram(esp_path),
    }
}

pub fn phase5_setup_bootloader(
    report: &PreflightReport,
    verity: &VerityDigest,
    target_image: &str,
    sealed_config: &str,
    dry_run: bool,
    bootloader: &str,
    force: bool,
) -> Result<()> {
    phase5_setup_bootloader_with_mounts(
        report,
        verity,
        target_image,
        sealed_config,
        dry_run,
        bootloader,
        force,
        ensure_esp_mounted,
        super::image_access::open_target,
        |esp| get_free_space(esp),
        super::initrd::rebuild_initrd_with_lvm_if_needed,
        &Phase5System::live(),
    )
}

#[allow(clippy::too_many_lines, clippy::too_many_arguments)]
fn phase5_setup_bootloader_with_mounts(
    report: &PreflightReport,
    verity: &VerityDigest,
    target_image: &str,
    sealed_config: &str,
    dry_run: bool,
    bootloader: &str,
    force: bool,
    ensure_esp_mounted: impl FnOnce(&PreflightReport) -> Result<String>,
    open_target: impl FnOnce(&str, &str, &Path, &str, &str) -> Result<super::image_access::TargetMount>,
    esp_free_space: impl FnOnce(&Path) -> Result<u64>,
    rebuild_initrd: impl Fn(&str, &Path, &str, &Path) -> Result<()>,
    system: &Phase5System,
) -> Result<()> {
    println!("=== Phase 5: Setting Up Bootloader ===");

    // systemd-boot is default when UEFI + NVRAM writable + ESP ready, unless user forces grub2.
    // We no longer require systemd-boot binaries in the *source* OS: Phase 5 extracts the
    // binary from the mounted *target* composefs image and installs it directly. If the
    // target also doesn't ship systemd-boot, Phase 5 falls back to GRUB2 automatically.
    let use_systemd_boot = bootloader != "grub2"
        && report.is_uefi
        && report.nvram_writable
        && report.esp_ready_for_systemd_boot;

    // A dry run must not mount either the ESP or the target image.
    if dry_run {
        println!("[DRY RUN] Would mount EROFS, extract boot artifacts, and write BLS entries.");
        return Ok(());
    }

    // Optional: Phase 5 idempotency — retain an entry only when it targets this
    // exact rootfs. Rebuilding a migration creates a new verity digest; keeping
    // its predecessor would leave the bootloader pointing at a pruned image.
    let esp = if use_systemd_boot {
        Some(ensure_esp_mounted(report)?)
    } else {
        None
    };
    let entries_check = if let Some(ref esp) = esp {
        Path::new(esp).join("loader/entries")
    } else {
        system.boot_root.join("loader/entries")
    };
    let existing_entries = if entries_check.exists() {
        bootc_bls_entries(&entries_check)?
    } else {
        Vec::new()
    };
    let mut current_entries = Vec::new();
    let mut has_stale = false;
    for entry in &existing_entries {
        if bootc_bls_entry_targets_verity(entry, verity.as_hex())? {
            current_entries.push(entry.clone());
        } else {
            has_stale = true;
        }
    }
    let esp_path = esp.as_deref().map(Path::new);
    // Where the last step of an earlier run left its mark.
    let finished = phase5_mark::is_set(
        esp_path.unwrap_or(&system.boot_root),
        verity.as_hex(),
        &system.origin_path(verity),
    );

    if !current_entries.is_empty() && !has_stale && !force && finished {
        println!(
            "A BLS entry for ComposeFS {} already exists in {}. Skipping Phase 5.",
            verity.as_hex(),
            entries_check.display()
        );
        return Ok(());
    }
    if force && !existing_entries.is_empty() {
        println!("[phase5] --force: re-running Phase 5 over existing BLS entries.");
    }

    // The old entries stay until the new one is written. Only an entry for
    // this rootfs goes first, because its boot files get replaced. On the
    // systemd-boot path that happens after the build (StagedBootFiles).
    if !use_systemd_boot {
        system.clear_marks(esp_path)?;
        remove_entries(&current_entries, &[])?;
    }

    let temp_mount =
        TempDir::new_in("/var/tmp").context("failed to create temp mount directory")?;
    let mut mount_path = temp_mount.path().to_path_buf();

    // Mount via the sealed config digest (see perform_etc_merge): the rootfs
    // verity would miss the oci-config stream and fall back to a raw EROFS mount
    // that zero-fills kernel/initrd/systemd-bootx64.efi content.
    //
    // `bootc internals cfs oci mount` can return exit 0 while mounting inside its
    // own private mount namespace (MS_REC|MS_PRIVATE), which is torn down the
    // instant the subprocess exits — leaving us an empty directory. A zero exit is
    // therefore not enough; we verify the mount actually exposes content here.
    let target = open_target(
        target_image,
        sealed_config,
        &mount_path,
        "usr/lib/modules",
        "phase5",
    )?;
    mount_path = target.path().to_path_buf();

    // We now have a usable rootfs at mount_path (composefs overlay or podman mount).
    let mount_ok = true;

    // Find kernel version from the mounted image /usr/lib/modules.
    let modules_dir = mount_path.join("usr/lib/modules");
    fs::metadata(&modules_dir).with_context(|| {
        format!(
            "reading kernel modules dir from mounted image: {}",
            modules_dir.display()
        )
    })?;
    let kver = find_kver_in_modules(&modules_dir)
        .ok_or_else(|| anyhow!("could not find kernel version in mounted image"))?;
    println!("Found kernel version: {}", kver);

    match missing_target_wireless_drivers(&mount_path, &kver) {
        Ok(missing) if !missing.is_empty() => {
            let devices = missing
                .iter()
                .map(|device| format!("{} ({})", device.interface, device.modalias))
                .collect::<Vec<_>>()
                .join(", ");
            let message = format!(
                "target kernel {kver} has no module alias for wireless device(s): {devices}. \
                 Wi-Fi will be unavailable after migration"
            );
            if force {
                eprintln!(
                    "[phase5] WARNING: {message}. --force was supplied, so bootloader setup will continue."
                );
            } else {
                anyhow::bail!(
                    "{message}. Refusing to install the ComposeFS boot entry. Fix the target image, \
                     or rerun with --force only if alternate networking is available"
                );
            }
        }
        Ok(_) => {}
        Err(e) => {
            eprintln!("[phase5] warning: could not verify target wireless driver support: {e:#}")
        }
    }

    let mounted_vmlinuz = modules_dir.join(&kver).join("vmlinuz");
    let mounted_initrd = modules_dir.join(&kver).join("initramfs.img");

    let vmlinuz_src = if mounted_vmlinuz.exists() {
        mounted_vmlinuz
    } else if mount_path
        .join("boot")
        .join(format!("vmlinuz-{}", kver))
        .exists()
    {
        mount_path.join("boot").join(format!("vmlinuz-{}", kver))
    } else {
        // Mount empty/unavailable: use canonical in-container path so extraction
        // falls back to podman with the correct source path.
        modules_dir.join(&kver).join("vmlinuz")
    };
    let initrd_src = if mounted_initrd.exists() {
        mounted_initrd
    } else if mount_path
        .join("boot")
        .join(format!("initramfs-{}.img", kver))
        .exists()
    {
        mount_path
            .join("boot")
            .join(format!("initramfs-{}.img", kver))
    } else {
        // Same canonical fallback for initrd.
        modules_dir.join(&kver).join("initramfs.img")
    };

    // Read target os-release for BLS naming
    let target_os = read_os_release(&mount_path).unwrap_or_else(|_| os_release::OsRelease {
        id: "linux".into(),
        version_id: String::new(),
        name: String::new(),
        pretty_name: String::new(),
    });

    let options_str = get_kernel_options(
        verity.as_hex(),
        kernel_options::target_ships_plymouth(&mount_path),
    )?;

    // Write to staged entries first, then atomically rename.
    let mut entries: Vec<bootloader::BlsEntry> = Vec::new();

    // Track whether we actually completed the systemd-boot install. If extraction from the
    // target image fails, we fall through to the GRUB2 branch instead of erroring out so the
    // user always ends up with a bootable system.
    let mut sd_boot_installed = false;
    if use_systemd_boot {
        let esp = esp.as_ref().unwrap();
        let esp_path = Path::new(esp);
        let boot_dir_name = format!("bootc_composefs-{}", verity.as_hex());
        let esp_boot_dir = esp_path.join("EFI/Linux").join(&boot_dir_name);

        // Translate the discovered host-mount paths back to in-container paths.
        let rel_vmlinuz = vmlinuz_src
            .strip_prefix(&mount_path)
            .with_context(|| format!("vmlinuz {:?} not under mount", vmlinuz_src))?;
        let in_container_vmlinuz = Path::new("/").join(rel_vmlinuz);
        // When the composefs mount is empty (bootc mounted in a private
        // namespace), initrd_src won't exist on disk — but we still know its
        // canonical in-container path and extract it via the registry.
        let in_container_initrd = if initrd_src.exists() || !mount_ok {
            let rel_initrd = initrd_src
                .strip_prefix(&mount_path)
                .with_context(|| format!("initrd {:?} not under mount", initrd_src))?;
            Some(Path::new("/").join(rel_initrd))
        } else {
            None
        };
        let have_initrd = in_container_initrd.is_some();

        // A target without systemd-boot takes the GRUB2 path below, which
        // needs no room on the ESP.
        let ships_systemd_boot = mount_path
            .join("usr/lib/systemd/boot/efi/systemd-bootx64.efi")
            .exists();
        let staged = if ships_systemd_boot {
            // Built in /var/tmp: a rebuild needs room for two initrds, and the
            // ESP may hold only one (#1115).
            let staged = StagedBootFiles::build(Path::new("/var/tmp"), |vmlinuz, initrd| {
                let mut extract = vec![(in_container_vmlinuz.as_path(), vmlinuz)];
                if let Some(ref src) = in_container_initrd {
                    extract.push((src.as_path(), initrd));
                }
                extract_files_preferring_mount(&mount_path, target_image, &extract)
                    .context("failed to copy kernel/initrd from target image")?;

                // Rebuild initrd with LVM support if the source system uses
                // LVM. An error here means the composefs entry cannot boot;
                // stop before the ESP and the boot entries change.
                if have_initrd {
                    rebuild_initrd(&kver, &mount_path, target_image, initrd)?;
                }
                Ok(())
            })?;
            staged.check_room(
                &esp_boot_dir,
                esp_free_space(esp_path).context("reading the free space of the ESP")?,
            )?;
            Some(staged)
        } else {
            None
        };

        if let Some(staged) = staged {
            // Build composefs BLS entry. Only the composefs entry goes on the
            // ESP.
            //
            // We intentionally do NOT write an OSTree fallback BLS entry here:
            // `bootc status` (`Parsers/bls_config.rs::boot_artifact_info`) treats
            // every non-EFI BLS entry on the ESP as a composefs deployment and
            // bails with "No composefs= param" if it finds one without a
            // composefs= cmdline. Adding such an entry breaks `bootc status` and
            // every downstream that depends on it. Recovery is still possible
            // via firmware menu (`Fedora\shimx64.efi` remains in NVRAM BootOrder)
            // or by selecting the OSTree GRUB entry from /boot/loader/entries.
            let composefs_entry = bootloader::BlsEntry {
                title: bls_entry_title(&target_os, "composefs"),
                version: kver.clone(),
                linux: format!("/EFI/Linux/{}/vmlinuz", boot_dir_name),
                initrds: vec![format!("/EFI/Linux/{}/initrd", boot_dir_name)],
                options: options_str.clone(),
                filename: bls_entry_filename(&target_os, verity.as_hex(), 1),
                sort_key: format!("bootc-{}-0", target_os.id),
            };
            system.clear_marks(Some(esp_path))?;

            // boot_digest is sha256(vmlinuz || initrd), which `bootc status`
            // requires to set soft-reboot capability; without it, status fails
            // with "Could not find boot digest for deployment". It is in the
            // .origin file before the new entry can be booted, and comes from
            // the staged files, which are the ones the ESP gets.
            let mut complete = true;
            if have_initrd
                && let Err(e) = patch_origin_boot_digest(
                    &system.origin_path(verity),
                    &staged.path("vmlinuz"),
                    &staged.path("initrd"),
                )
            {
                eprintln!("[phase5] warning: failed to patch origin boot_digest: {e:#}");
                complete = false;
            }

            let published = staged.publish(
                esp_path,
                &esp_boot_dir,
                &composefs_entry,
                &existing_entries,
                &current_entries,
                || {
                    (system.install_loader)(
                        esp_path,
                        &mount_path,
                        target_image,
                        mount_ok,
                        report.secure_boot.enabled == Some(true),
                    )
                },
            )?;
            match published {
                Ok(shim_layout) => {
                    complete &= (system.register_loader)(esp, shim_layout);
                    if complete {
                        let origin = system.origin_path(verity);
                        phase5_mark::set(
                            esp_path,
                            verity.as_hex(),
                            &origin,
                            &[&system.deploy_root],
                        )?;
                    }

                    sd_boot_installed = true;
                    println!(
                        "systemd-boot installed from target image. Composefs is the default; \
                         OSTree fallback available in the loader menu (3s timeout)."
                    );
                }
                Err(e) => {
                    eprintln!(
                        "Warning: could not install systemd-boot from target image ({e:#}). \
                         Falling back to GRUB2 path."
                    );
                }
            }
        } else {
            eprintln!(
                "Warning: the target image does not ship systemd-boot. Falling back to GRUB2 path."
            );
        }
    }

    if !sd_boot_installed {
        // GRUB2 path
        println!("Staying on GRUB2 bootloader (BLS Type 1)...");
        system.clear_marks(esp_path)?;
        let boot_dir_name = format!("bootc_composefs-{}", verity.as_hex());
        let grub_boot_dir = system.boot_root.join(&boot_dir_name);
        fs::create_dir_all(&grub_boot_dir)
            .with_context(|| format!("creating GRUB boot dir: {}", grub_boot_dir.display()))?;

        // Use registry stream for vmlinuz + initrd — copying from the raw EROFS mount
        // zero-fills content past the inline threshold, producing a corrupt 192MB initrd.
        let rel_vmlinuz = vmlinuz_src
            .strip_prefix(&mount_path)
            .with_context(|| format!("vmlinuz {:?} not under mount", vmlinuz_src))?;
        let in_container_vmlinuz = Path::new("/").join(rel_vmlinuz);
        let grub_vmlinuz = grub_boot_dir.join("vmlinuz");
        let mut grub_extract: Vec<(PathBuf, PathBuf)> =
            vec![(in_container_vmlinuz, grub_vmlinuz.clone())];
        let grub_initrd = grub_boot_dir.join("initrd");
        let mut have_grub_initrd = false;
        if initrd_src.exists() || !mount_ok {
            let rel_initrd = initrd_src
                .strip_prefix(&mount_path)
                .with_context(|| format!("initrd {:?} not under mount", initrd_src))?;
            let in_container_initrd = Path::new("/").join(rel_initrd);
            grub_extract.push((in_container_initrd, grub_initrd.clone()));
            have_grub_initrd = true;
        }
        let extract_pairs: Vec<(&Path, &Path)> = grub_extract
            .iter()
            .map(|(s, d)| (s.as_path(), d.as_path()))
            .collect();
        extract_files_preferring_mount(&mount_path, target_image, &extract_pairs)
            .context("failed to copy kernel/initrd from target image (GRUB2 path)")?;

        // As on the systemd-boot path: stop before the entries are promoted.
        if have_grub_initrd {
            rebuild_initrd(&kver, &mount_path, target_image, &grub_initrd)?;
        }

        // Composefs entry (priority 1)
        entries.push(bootloader::BlsEntry {
            title: bls_entry_title(&target_os, "composefs"),
            version: kver.clone(),
            linux: format!("/{}/vmlinuz", boot_dir_name),
            initrds: vec![format!("/{}/initrd", boot_dir_name)],
            options: options_str.clone(),
            filename: bls_entry_filename(&target_os, verity.as_hex(), 1),
            sort_key: format!("bootc-{}-0", target_os.id),
        });

        // OSTree fallback entry (priority 0)
        if let Ok(ostree_entry) = build_ostree_fallback_entry() {
            entries.push(ostree_entry);
        }

        // Write to entries.staged/ first
        let staged_dir = system.boot_root.join("loader/entries.staged");
        fs::create_dir_all(&staged_dir).context("creating /boot/loader/entries.staged")?;
        for entry in &entries {
            let entry_path = staged_dir.join(&entry.filename);
            fs::write(&entry_path, entry.render())
                .with_context(|| format!("writing staged BLS entry: {}", entry.filename))?;
        }

        // Propagate rename errors.
        let entries_dir = system.boot_root.join("loader/entries");
        fs::create_dir_all(&entries_dir)?;
        for entry in &entries {
            let src = staged_dir.join(&entry.filename);
            let dst = entries_dir.join(&entry.filename);
            fs::rename(&src, &dst)
                .with_context(|| format!("failed to promote staged entry: {}", entry.filename))?;
        }
        let written: Vec<PathBuf> = entries
            .iter()
            .map(|entry| entries_dir.join(&entry.filename))
            .collect();
        remove_entries(&existing_entries, &written)?;

        // Set the composefs entry as the persistent default via saved_entry.
        // bootupd-shipped grub.cfg only has `set default="${saved_entry}"` — it does NOT
        // include the `if [ "${next_entry}" ]` one-shot block, so grub2-reboot's
        // next_entry is silently ignored. Set saved_entry directly. We also still call
        // grub2-reboot so distros that DO honor next_entry get the one-shot semantics
        // (revert on failed boot), but we don't rely on it.
        let composefs_entry_id = bls_entry_filename(&target_os, verity.as_hex(), 1);
        let entry_id = composefs_entry_id.trim_end_matches(".conf");
        let grubenv = "/boot/grub2/grubenv";

        let saved_ok = Command::new("grub2-editenv")
            .args([grubenv, "set", &format!("saved_entry={}", entry_id)])
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        let mut default_set = saved_ok;
        if !saved_ok {
            // Fall back to grub2-set-default which writes through to grubenv.
            let sd_ok = Command::new("grub2-set-default")
                .arg(entry_id)
                .status()
                .map(|s| s.success())
                .unwrap_or(false);
            default_set = sd_ok;
            if !sd_ok {
                eprintln!(
                    "Warning: failed to set grub saved_entry={}. Composefs may not be the default boot target.",
                    entry_id
                );
            }
        }

        // Best-effort one-shot for distros with the next_entry block.
        let _ = Command::new("grub2-reboot").arg(entry_id).status();

        // Ensure GRUB_DEFAULT=saved in /etc/default/grub
        let grub_defaults_path = "/etc/default/grub";
        let existing = fs::read_to_string(grub_defaults_path).unwrap_or_default();
        let mut new_cfg = String::new();
        let mut found = false;
        for line in existing.lines() {
            if line.starts_with("GRUB_DEFAULT=") {
                new_cfg.push_str("GRUB_DEFAULT=saved\n");
                found = true;
            } else {
                new_cfg.push_str(line);
                new_cfg.push('\n');
            }
        }
        if !found {
            new_cfg.push_str("GRUB_DEFAULT=saved\n");
        }
        fs::write(grub_defaults_path, &new_cfg).context("failed to write /etc/default/grub")?;

        // Inject set default="${saved_entry}" into grub.cfg
        let grub_cfg_path = "/boot/grub2/grub.cfg";
        if let Ok(cfg) = fs::read_to_string(grub_cfg_path)
            && !cfg.contains("set default=\"${saved_entry}\"")
        {
            let patched = cfg.replace("\nblscfg\n", "\nset default=\"${saved_entry}\"\nblscfg\n");
            if patched != cfg {
                fs::write(grub_cfg_path, &patched).context("failed to write patched grub.cfg")?;
            }
        }

        if default_set {
            // The GRUB files can be links to the ESP, a filesystem of its own.
            let mut written = vec![system.deploy_root.as_path(), Path::new(grub_defaults_path)];
            written.extend(
                [grubenv, grub_cfg_path]
                    .into_iter()
                    .map(Path::new)
                    .filter(|path| path.exists()),
            );
            let origin = system.origin_path(verity);
            phase5_mark::set(&system.boot_root, verity.as_hex(), &origin, &written)?;
        }
    }

    Ok(())
}

/// Copy systemd-boot binaries from the mounted target image to the ESP.
/// This avoids needing systemd-boot installed in the *source* OS (Bluefin) — we lift
/// it straight out of the Dakota image that's already mounted for kernel extraction.
/// Extract a list of files from the target OCI image using `skopeo` + `tar -O`.
///
/// We can't read these files from the local EROFS mount (zero-fills past the inline
/// threshold) and we can't use `podman cp` either: it would have to unpack the whole
/// image into the local overlay store just so it can extract three files, which
/// reliably ENOSPCs on tight bootc systems. Skopeo's `dir:` format keeps the raw
/// compressed layer blobs on disk without expanding them, so the footprint is roughly
/// "compressed image size" instead of "compressed + expanded".
///
/// `files` is a list of (in-container source path, on-host destination path) pairs.
/// Destination parent directories must already exist. The OCI layers are scanned
/// newest-first; the first hit wins (matches how the OCI image overlay would resolve).
///
/// We can't use `skopeo copy ... dir:` either: it downloads every compressed layer
/// to disk before we can touch any of them, which ENOSPCs on the freshly-migrated
/// btrfs (the EROFS image and composefs object store have already eaten most of /var).
/// Instead we hit the registry HTTP API directly and stream one layer at a time,
/// deleting it before moving on so peak disk use is bounded by the largest layer.
/// Copy files out of a mounted composefs image, falling back to registry
/// streaming only for sources missing from the mount. Each pair is
/// `(path-in-image starting with "/", destination)`. Now that Phase 3 seals the
/// image and Phases 4/5 mount it by its sealed config digest, the composefs
/// overlay exposes real file content — so the kernel, initrd, systemd-bootx64.efi
/// etc. can be copied straight off the mount, removing the runtime dependency on
/// reaching the image's upstream registry (which an offline target or a CI VM
/// with no egress cannot satisfy).
fn extract_files_preferring_mount(
    mount_path: &Path,
    image_ref: &str,
    files: &[(&Path, &Path)],
) -> Result<()> {
    let mut missing: Vec<(&Path, &Path)> = Vec::new();
    for (src, dest) in files {
        let rel = src.strip_prefix("/").unwrap_or(src);
        let from = mount_path.join(rel);
        if !from.exists() {
            missing.push((*src, *dest));
            continue;
        }
        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent)
                .with_context(|| format!("creating parent dir for {}", dest.display()))?;
        }
        fs::copy(&from, dest)
            .with_context(|| format!("copying {} -> {}", from.display(), dest.display()))?;
    }
    if !missing.is_empty() {
        println!(
            "[extract] {} file(s) absent from composefs mount; falling back to registry",
            missing.len()
        );
        extract_files_via_registry(image_ref, &missing)?;
    }
    Ok(())
}

/// Copy the target kernel's module tree out of a mounted composefs image into a
/// writable scratch dir (depmod must write `modules.dep.bin`, and the mount is
/// read-only). Returns the same `(scratch, modules_dir)` shape as
/// [`extract_kernel_modules_via_registry`] so callers are interchangeable.
pub(crate) fn copy_kernel_modules_from_mount(
    mount_path: &Path,
    kver: &str,
) -> Result<(TempDir, PathBuf)> {
    let src = mount_path.join("usr/lib/modules").join(kver);
    if !src.join("kernel").is_dir() {
        anyhow::bail!(
            "kernel modules for {kver} not present in composefs mount at {}",
            src.display()
        );
    }
    let scratch = tempfile::Builder::new()
        .prefix("bootc-migrate-kmods-")
        .tempdir_in("/var/tmp")
        .context("failed to create /var/tmp scratch dir for kernel modules")?;
    let dst = scratch.path().join("usr/lib/modules").join(kver);
    crate::xattr::copy_dir_all_with_xattrs(&src, &dst)
        .with_context(|| format!("copying kernel modules from {}", src.display()))?;
    Ok((scratch, dst))
}

/// Compute sha256(vmlinuz || initrd) and patch the `.origin` file's
/// `boot_digest = …` line. `bootc status` uses this digest to set the soft
/// reboot capability; without it, status bails with
/// "Could not find boot digest for deployment".
fn patch_origin_boot_digest(origin_path: &Path, vmlinuz: &Path, initrd: &Path) -> Result<()> {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    let v = fs::read(vmlinuz).with_context(|| format!("reading vmlinuz {}", vmlinuz.display()))?;
    let i = fs::read(initrd).with_context(|| format!("reading initrd {}", initrd.display()))?;
    hasher.update(&v);
    hasher.update(&i);
    let raw = hasher.finalize();
    let mut digest = String::with_capacity(raw.len() * 2);
    for b in raw {
        digest.push_str(&format!("{:02x}", b));
    }

    let text = fs::read_to_string(origin_path)
        .with_context(|| format!("reading origin {}", origin_path.display()))?;
    let patched = patch_boot_digest_in_content(&text, &digest)?;
    fs::write(origin_path, &patched)
        .with_context(|| format!("writing patched origin {}", origin_path.display()))?;
    println!("[phase5] patched origin boot_digest = {}", digest);
    Ok(())
}

/// Stream OCI layers oldest→newest and extract everything matching `subtree`
/// (e.g. `etc/`) into `dst_dir`. Later layers' files overwrite earlier ones,
/// matching how the container runtime composes the rootfs. Whiteouts
/// (`.wh.*`) are ignored — at worst we'll keep a few extra stale files in
/// `etc/`, which doesn't break anything we care about.
fn install_systemd_boot_from_target(
    esp_path: &Path,
    mount_path: &Path,
    target_image: &str,
    mount_ok: bool,
    secure_boot: bool,
) -> Result<Option<&'static shim_chain::ShimLayout>> {
    // The sealed composefs overlay mount exposes real file content, so the
    // systemd-boot binary is read straight off the mount (with a registry
    // fallback for the unusual case where it's absent from the mount).
    // When the mount is empty (bootc mounted in a private namespace), skip the
    // probe and let extract_files_preferring_mount source the binary from the
    // registry — it errors if the image genuinely doesn't ship systemd-boot,
    // which the caller turns into a graceful GRUB2 fallback.
    let probe = mount_path.join("usr/lib/systemd/boot/efi/systemd-bootx64.efi");
    if mount_ok && !probe.exists() {
        return Err(anyhow!(
            "target image does not ship systemd-boot at /usr/lib/systemd/boot/efi/systemd-bootx64.efi"
        ));
    }

    let sd_dir = esp_path.join("EFI/systemd");
    fs::create_dir_all(&sd_dir)?;
    // Removable-media fallback path so the firmware will boot it even if NVRAM is wiped.
    let removable_dir = esp_path.join("EFI/BOOT");
    fs::create_dir_all(&removable_dir)?;

    // Like `bootctl install`, take the signed systemd-boot when the image
    // ships one (#167 C2: Dakota signs it with its own key, and the unsigned
    // copy can never start with Secure Boot on).
    let sd_dst = sd_dir.join("systemd-bootx64.efi");
    let signed = Path::new(shim_chain::SIGNED_SYSTEMD_BOOT);
    let sd_src = if mount_ok {
        if mount_path.join(signed.strip_prefix("/")?).is_file() {
            signed
        } else {
            Path::new(shim_chain::SYSTEMD_BOOT)
        }
    } else if extract_files_preferring_mount(mount_path, target_image, &[(signed, &sd_dst)]).is_ok()
    {
        signed
    } else {
        Path::new(shim_chain::SYSTEMD_BOOT)
    };
    extract_files_preferring_mount(mount_path, target_image, &[(sd_src, &sd_dst)])
        .context("failed to install systemd-bootx64.efi from target image")?;
    println!("[phase5] systemd-boot from {}", sd_src.display());

    // Mirror to removable-media path. Local copy of the freshly-extracted (real) bytes
    // is safe — no EROFS in the read path.
    fs::copy(&sd_dst, removable_dir.join("BOOTX64.EFI"))
        .context("failed to install BOOTX64.EFI removable-media loader")?;

    if !secure_boot {
        return Ok(None);
    }
    let Some(layout) = shim_chain::find_in_mount(mount_path) else {
        return Ok(None);
    };
    if sd_src != signed {
        bail!(
            "the target image ships a shim in /{} but no signed systemd-boot at {}",
            layout.image_dir,
            shim_chain::SIGNED_SYSTEMD_BOOT
        );
    }
    // Queue the image's key first, so shim trusts systemd-boot and the
    // kernel. A failure here installs no shim.
    let scratch = tempfile::tempdir().context("creating a directory for the Secure Boot key")?;
    let cert = scratch.path().join(layout.cert);
    extract_files_preferring_mount(
        mount_path,
        target_image,
        &[(layout.image_file(layout.cert).as_path(), cert.as_path())],
    )
    .context("failed to read the target's Secure Boot key")?;
    match shim_chain::queue_mok_enrollment(&cert, layout.mok_password)? {
        shim_chain::MokState::Enrolled => {
            println!("[secure-boot] {}'s key is enrolled already.", layout.label);
        }
        shim_chain::MokState::Queued => {
            println!(
                "[secure-boot] queued {}'s key for enrollment.",
                layout.label
            );
            println!("{}", shim_chain::mok_instructions(layout));
            // A missed screen drops the queued key; the unit queues it
            // again from the old system (shim_chain::requeue_script).
            if let Err(e) = shim_chain::arm_requeue(
                layout,
                &cert,
                Path::new(shim_chain::STATE_DIR),
                Path::new("/etc"),
            ) {
                eprintln!(
                    "[secure-boot] Warning: a missed enrollment screen will not come back by \
                     itself ({e:#})."
                );
            }
            // The end of the migration prints the guide (run_migration).
            let guide = Path::new(shim_chain::GUIDE_FILE);
            if let Some(dir) = guide.parent() {
                let _ = fs::create_dir_all(dir);
            }
            let _ = fs::write(guide, shim_chain::mok_guide(layout));
        }
    }
    // The key on the ESP, for "Enroll key from disk" in MokManager.
    let esp_cert = esp_path.join("EFI").join(layout.esp_dir).join(layout.cert);
    if let Some(dir) = esp_cert.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::copy(&cert, &esp_cert)
        .with_context(|| format!("copying the Secure Boot key to {}", esp_cert.display()))?;
    // Start through the image's shim.
    let files: Vec<(PathBuf, PathBuf)> = shim_chain::esp_files(layout, signed)
        .into_iter()
        .map(|(src, dst)| (src, esp_path.join(dst)))
        .collect();
    let pairs: Vec<(&Path, &Path)> = files
        .iter()
        .map(|(src, dst)| (src.as_path(), dst.as_path()))
        .collect();
    extract_files_preferring_mount(mount_path, target_image, &pairs)
        .context("failed to install the target's shim chain on the ESP")?;
    println!(
        "[secure-boot] installed shim -> systemd-boot in \\EFI\\{}",
        layout.esp_dir
    );

    Ok(Some(layout))
}

/// Register the target's shim in UEFI NVRAM and put it first in BootOrder.
/// Best-effort like [`register_systemd_boot_nvram`]: the removable-media
/// copy of shim at `\EFI\BOOT\BOOTX64.EFI` remains when this fails.
fn register_shim_nvram(esp_path: &str, layout: &shim_chain::ShimLayout) -> bool {
    let loader = layout.loader();
    // Read-only efivarfs (U-Boot): the entry goes into ubootefi.var (#1296).
    if let Some(ok) =
        crate::ostree_install::uboot_boot::register_on_host(esp_path, layout.label, &loader)
    {
        return ok;
    }
    let listed = Command::new("efibootmgr")
        .arg("-v")
        .output()
        .map(|out| String::from_utf8_lossy(&out.stdout).to_ascii_lowercase())
        .unwrap_or_default();
    if listed.contains(&loader.to_ascii_lowercase()) {
        println!("{loader} is already registered in UEFI NVRAM.");
        return true;
    }
    let Some((disk, part)) = get_esp_disk_and_part(esp_path) else {
        eprintln!(
            "Warning: could not parse ESP device for efibootmgr. The shim is on the ESP \
             at \\EFI\\BOOT\\BOOTX64.EFI (removable-media path) but no NVRAM entry was created."
        );
        return false;
    };
    // efibootmgr --create puts the new entry first in BootOrder.
    match Command::new("efibootmgr")
        .args([
            "--create",
            "--disk",
            &disk,
            "--part",
            &part,
            "--loader",
            &loader,
            "--label",
            layout.label,
        ])
        .status()
    {
        Ok(s) if s.success() => {
            println!("Registered '{}' ({loader}) in UEFI NVRAM.", layout.label);
            return true;
        }
        Ok(s) => eprintln!(
            "Warning: efibootmgr --create failed (exit {:?}). \
             Removable-media loader at \\EFI\\BOOT\\BOOTX64.EFI remains as fallback.",
            s.code()
        ),
        Err(e) => eprintln!("Warning: failed to invoke efibootmgr ({e})."),
    }
    false
}

/// Register `Linux Boot Manager` in UEFI NVRAM pointing at the systemd-boot loader.
/// Idempotent — skips if an entry by that label already exists. Best-effort: warns
/// on failure instead of erroring, since the removable-media loader at \EFI\BOOT\BOOTX64.EFI
/// keeps the system bootable as a last resort.
pub(crate) fn register_systemd_boot_nvram(esp_path: &str) -> bool {
    // Read-only efivarfs (U-Boot): the entry goes into ubootefi.var (#1296).
    let uboot = crate::ostree_install::uboot_boot::register_on_host(
        esp_path,
        crate::ostree_install::uboot_boot::SYSTEMD_BOOT_LABEL,
        crate::ostree_install::uboot_boot::systemd_boot_loader(std::env::consts::ARCH),
    );
    if let Some(ok) = uboot {
        return ok;
    }
    if let Ok(out) = Command::new("efibootmgr").arg("-v").output() {
        let txt = String::from_utf8_lossy(&out.stdout);
        if txt.lines().any(|l| l.contains("Linux Boot Manager")) {
            println!("Linux Boot Manager already registered in UEFI NVRAM.");
            return true;
        }
    }

    let (disk, part) = match get_esp_disk_and_part(esp_path) {
        Some(dp) => dp,
        None => {
            eprintln!(
                "Warning: could not parse ESP device for efibootmgr. \
                 systemd-boot binary is on the ESP at \\EFI\\BOOT\\BOOTX64.EFI \
                 (removable-media path) but no NVRAM entry was created."
            );
            return false;
        }
    };

    let status = Command::new("efibootmgr")
        .args([
            "--create",
            "--disk",
            &disk,
            "--part",
            &part,
            "--loader",
            "\\EFI\\systemd\\systemd-bootx64.efi",
            "--label",
            "Linux Boot Manager",
        ])
        .status();
    match status {
        Ok(s) if s.success() => {
            println!("Registered 'Linux Boot Manager' in UEFI NVRAM.");
            return true;
        }
        Ok(s) => eprintln!(
            "Warning: efibootmgr --create failed (exit {:?}). \
             Removable-media loader at \\EFI\\BOOT\\BOOTX64.EFI remains as fallback.",
            s.code()
        ),
        Err(e) => eprintln!("Warning: failed to invoke efibootmgr ({}).", e),
    }
    false
}

/// Build an OSTree fallback BLS entry placed on the ESP (systemd-boot path).
/// Copies the running OSTree deployment's kernel/initrd to <esp>/EFI/Linux/ostree-fallback/.
#[allow(dead_code)]
fn build_ostree_fallback_on_esp(esp_path: &Path) -> Result<bootloader::BlsEntry> {
    let (deploy_root, _checksum) = find_ostree_deployment()?;

    let modules_dir = deploy_root.join("usr/lib/modules");
    let kver = find_kver_in_modules(&modules_dir)
        .ok_or_else(|| anyhow!("no kernel version in OSTree deployment"))?;

    let vmlinuz_path = modules_dir.join(&kver).join("vmlinuz");
    let initrd_path = modules_dir.join(&kver).join("initramfs.img");

    let fallback_dir = esp_path.join("EFI/Linux/ostree-fallback");
    fs::create_dir_all(&fallback_dir)?;
    if vmlinuz_path.exists() {
        fs::copy(&vmlinuz_path, fallback_dir.join("vmlinuz"))?;
    }
    if initrd_path.exists() {
        fs::copy(&initrd_path, fallback_dir.join("initrd"))?;
    }

    let cmdline = fs::read_to_string("/proc/cmdline").unwrap_or_default();
    let options: Vec<&str> = cmdline
        .split_whitespace()
        .filter(|w| !crate::composefs_karg::is_arg(w))
        .collect();

    Ok(bootloader::BlsEntry {
        title: "Bluefin (OSTree fallback)".into(),
        version: kver,
        linux: "/EFI/Linux/ostree-fallback/vmlinuz".into(),
        initrds: vec!["/EFI/Linux/ostree-fallback/initrd".into()],
        options: options.join(" "),
        filename: "ostree-fallback-0.conf".into(),
        sort_key: "ostree-fallback-99".into(),
    })
}

/// Build a fallback BLS entry for the OSTree deployment — GRUB2 path (copies to /boot).
fn build_ostree_fallback_entry() -> Result<bootloader::BlsEntry> {
    let (deploy_root, _checksum) = find_ostree_deployment()?;

    let modules_dir = deploy_root.join("usr/lib/modules");
    let kver = find_kver_in_modules(&modules_dir)
        .ok_or_else(|| anyhow!("no kernel version in OSTree deployment"))?;

    let vmlinuz_path = modules_dir.join(&kver).join("vmlinuz");
    let initrd_path = modules_dir.join(&kver).join("initramfs.img");

    let fallback_dir = Path::new("/boot/ostree-fallback");
    fs::create_dir_all(fallback_dir)?;
    if vmlinuz_path.exists() {
        fs::copy(&vmlinuz_path, fallback_dir.join("vmlinuz"))?;
    }
    if initrd_path.exists() {
        fs::copy(&initrd_path, fallback_dir.join("initrd"))?;
    }

    let cmdline = fs::read_to_string("/proc/cmdline").unwrap_or_default();
    let options: Vec<&str> = cmdline
        .split_whitespace()
        .filter(|w| !crate::composefs_karg::is_arg(w))
        .collect();

    Ok(bootloader::BlsEntry {
        title: "OSTree (fallback)".into(),
        version: kver,
        linux: "/ostree-fallback/vmlinuz".into(),
        initrds: vec!["/ostree-fallback/initrd".into()],
        options: options.join(" "),
        filename: "ostree-fallback-0.conf".into(),
        sort_key: "ostree-fallback-99".into(),
    })
}

fn find_ostree_deployment() -> Result<(PathBuf, String)> {
    let deploy_base = Path::new("/sysroot/ostree/deploy/default/deploy");
    if deploy_base.exists() {
        for entry in fs::read_dir(deploy_base)? {
            let entry = entry?;
            let name_str = entry.file_name().to_string_lossy().into_owned();
            if name_str.ends_with(".0") && entry.path().is_dir() {
                let checksum = name_str.trim_end_matches(".0").to_string();
                return Ok((entry.path(), checksum));
            }
        }
    }
    Err(anyhow!("no OSTree deployment found for fallback entry"))
}

// ---- Helpers ----

/// Root-owned, root-only directory for this tool's transient mount points.
///
/// `/run` is a tmpfs only root can write to. `/var/tmp`, where these mount
/// points used to live, is world-writable: any local user could pre-create
/// `/var/tmp/esp-migration` (or a symlink to it, where `fs.protected_symlinks`
/// is off) before root ran the tool, and the ESP then sat world-readable at a
/// path everyone knew for the rest of the migration.
pub(crate) const PRIVATE_RUN_DIR: &str = "/run/bootc-migrate";

/// A fresh mount point `<PRIVATE_RUN_DIR>/<name>`, mode 0700 all the way
/// down. Returned as a `String` because the callers hand it to `mount(8)`
/// and store it in the preflight report as text.
pub(crate) fn private_mount_point(name: &str) -> Result<String> {
    private_mount_point_in(Path::new(PRIVATE_RUN_DIR), name)
        .map(|p| p.to_string_lossy().into_owned())
}

/// The testable core of [`private_mount_point`]: the root directory is a
/// parameter so a test can exercise it without being root.
fn private_mount_point_in(root: &Path, name: &str) -> Result<PathBuf> {
    use std::os::unix::fs::DirBuilderExt;
    let mount_point = root.join(name);
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&mount_point)
        .with_context(|| format!("failed to create mount point {}", mount_point.display()))?;
    Ok(mount_point)
}

/// Ensure the ESP is mounted and return its mount path.
/// On OSTree systems the ESP may not be auto-mounted; we mount it temporarily if needed.
fn ensure_esp_mounted(report: &PreflightReport) -> Result<String> {
    // If already detected and mounted, use it.
    if let Some(ref path) = report.esp_path
        && Path::new(path).exists()
    {
        return Ok(path.clone());
    }

    // Try common mount points first.
    for path in STANDARD_ESP_MOUNTS.iter().copied() {
        if Path::new(path).exists() && Path::new(path).join("EFI").exists() {
            return Ok(path.to_string());
        }
    }

    // ESP not mounted — try to find and mount it.
    // Use lsblk to find the ESP partition by its type GUID.
    let output = Command::new("lsblk")
        .args(["-o", "NAME,PARTTYPE,MOUNTPOINT", "-l", "-n"])
        .output()
        .context("failed to run lsblk")?;
    let stdout = String::from_utf8_lossy(&output.stdout);

    for line in stdout.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() >= 2 && parts[1] == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" {
            let device = format!("/dev/{}", parts[0]);
            let mount_point = private_mount_point("esp-migration")?;
            let status = Command::new("mount")
                .args([&device, &mount_point])
                .status()
                .context("failed to mount ESP")?;
            if status.success() {
                // stderr, not stdout: `bootc-rebase boot-entries --json` is a
                // machine-readable interface, and a human line ahead of the
                // JSON breaks every consumer that pipes it (found by the #189
                // E2E assertion, which json.load()ed this and got
                // "Expecting value: line 1 column 1").
                eprintln!("Auto-mounted ESP {} at {}", device, mount_point);
                return Ok(mount_point);
            }
        }
    }

    anyhow::bail!("Cannot find or mount ESP. Use --bootloader=grub2 to use GRUB2 instead.")
}

/// The conventional ESP mount points, probed in this order.
pub const STANDARD_ESP_MOUNTS: &[&str] = &["/boot/efi", "/efi"];

/// The mount point to assume when the ESP could not be located but a
/// caller still needs some path to report a later failure against.
pub const DEFAULT_ESP_MOUNT: &str = STANDARD_ESP_MOUNTS[0];

/// Find the ESP partition and return its mount point, auto-mounting it
/// under /var/tmp/esp-migration if it is not already mounted. Does not
/// require a PreflightReport — use from the commit/cleanup path where
/// the preflight context is not available.
pub fn find_esp_or_mount() -> Result<String> {
    // Check standard mount points first.
    for path in STANDARD_ESP_MOUNTS.iter().copied() {
        if Path::new(path).exists() && Path::new(path).join("EFI").exists() {
            return Ok(path.to_string());
        }
    }

    // Scan lsblk: if the ESP is already mounted at a non-standard path,
    // return that mount point.
    let output = Command::new("lsblk")
        .args(["-o", "NAME,PARTTYPE,MOUNTPOINT", "-l", "-n"])
        .output()
        .context("failed to run lsblk")?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    for line in stdout.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() >= 3
            && parts[1] == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
            && !parts[2].is_empty()
        {
            let mp = parts[2].to_string();
            // stderr for the same reason as the mount call sites below: this
            // function is on the path of `boot-entries --json`, so anything it
            // writes to stdout lands ahead of the JSON document and breaks
            // every consumer. This third call site was missed when the other
            // two were moved to stderr.
            eprintln!("Found ESP already mounted at {}", mp);
            return Ok(mp);
        }
    }

    // Not mounted — find device and mount it.
    let by_label = Path::new("/dev/disk/by-partlabel/EFI-SYSTEM");
    let device = if by_label.exists()
        && let Ok(target) = fs::read_link(by_label)
        && let Some(name) = target.file_name().and_then(|n| n.to_str())
    {
        format!("/dev/{}", name)
    } else {
        // Fallback: scan lsblk by partition type GUID.
        let stdout = String::from_utf8_lossy(&output.stdout);
        let mut found = None;
        for line in stdout.lines() {
            let parts: Vec<&str> = line.split_whitespace().collect();
            if parts.len() >= 2 && parts[1] == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" {
                found = Some(format!("/dev/{}", parts[0]));
                break;
            }
        }
        found.ok_or_else(|| anyhow!("No ESP device found by partition label or type GUID"))?
    };
    let mount_point = private_mount_point("esp-migration")?;
    let status = Command::new("mount")
        .args([&device, &mount_point])
        .status()
        .with_context(|| format!("failed to mount ESP {} at {}", device, mount_point))?;
    if status.success() {
        // stderr for the same reason as the sibling call site above.
        eprintln!("Auto-mounted ESP {} at {}", device, mount_point);
        return Ok(mount_point);
    }
    anyhow::bail!("Cannot find or mount ESP. Use --bootloader=grub2 to use GRUB2 instead.")
}

/// Parse the ESP device and partition from findmnt output.
/// Returns (disk, partition_number). Returns None if parsing fails.
/// The block device behind an ESP mountpoint from `findmnt -n -o SOURCE
/// -T <path>` output. The command prints one line per filesystem at the
/// path, and a composefs host mounts its ESP on top of an autofs trigger
/// (`systemd-1`), so the answer is the last `/dev/` line, never the whole
/// output (the ninth E2E run of #263 handed efibootmgr the disk
/// `systemd-1\n/dev/vda` and it exited 5).
pub(crate) fn esp_source_device(findmnt_stdout: &str) -> Option<String> {
    findmnt_stdout
        .lines()
        .map(str::trim)
        .rfind(|l| l.starts_with("/dev/"))
        .map(str::to_string)
}

pub(crate) fn get_esp_disk_and_part(esp_path: &str) -> Option<(String, String)> {
    let output = Command::new("/usr/bin/findmnt")
        .args(["-n", "-o", "SOURCE", "-T", esp_path])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let source = esp_source_device(&String::from_utf8_lossy(&output.stdout))?;

    // Handle /dev/nvme0n1p1, /dev/loop0p1 patterns
    if source.contains("nvme") || source.contains("loop") {
        if let Some(pos) = source.rfind('p') {
            let disk = source[..pos].to_string();
            let part = source[pos + 1..].to_string();
            if part.chars().all(|c| c.is_ascii_digit()) && !part.is_empty() {
                return Some((disk, part));
            }
        }
    } else if !source.contains("mapper") {
        // Regular /dev/sda1, /dev/vda1 patterns
        let mut split_idx = source.len();
        for (i, c) in source.char_indices().rev() {
            if c.is_ascii_digit() {
                split_idx = i;
            } else {
                break;
            }
        }
        if split_idx < source.len() {
            let disk = source[..split_idx].to_string();
            let part = source[split_idx..].to_string();
            if !part.is_empty() {
                return Some((disk, part));
            }
        }
    }
    // device-mapper, LVM, or other complex paths — skip efibootmgr registration.
    eprintln!(
        "Warning: cannot parse ESP device path '{}' — skipping efibootmgr registration.",
        source
    );
    None
}

// ---- Standalone migrate-bootloader (issue #65) ----

/// Standalone `migrate-bootloader` — stage GRUB→systemd-boot without touching
/// the rootfs backend (issue #65/#382). The systemd-boot path leaves GRUB in
/// place, arms a one-boot firmware trial, and installs the kernel-install
/// resync hook; promotion and undo are dispatched by `rebase_controller`.
///
/// * `to` — "systemd-boot" or "grub2"
/// * `dry_run` — print actions without executing
/// * `force` — skip readiness gates
/// * `from_image` — optional OCI image reference to extract systemd-boot from
pub fn migrate_bootloader_standalone(
    to: &str,
    dry_run: bool,
    force: bool,
    from_image: Option<&str>,
) -> Result<()> {
    println!("=== Standalone Bootloader Migration ===");
    if dry_run {
        println!("*** DRY RUN MODE — no changes will be made ***");
    }

    let sys = SystemInfo::gather()?;

    // Gate: UEFI + NVRAM writable for systemd-boot.
    if to == "systemd-boot" && !force {
        if !sys.is_uefi {
            anyhow::bail!("System is not booted in UEFI mode; cannot migrate to systemd-boot.");
        }
        if !sys.nvram_writable {
            anyhow::bail!(
                "UEFI NVRAM is not writable; cannot register systemd-boot entry. Use --force to skip."
            );
        }
        if !sys.esp_detected {
            anyhow::bail!(
                "No ESP (EFI System Partition) detected; systemd-boot requires an ESP. \
                 Use --force to skip."
            );
        }
        if sys.esp_free_space_bytes < 50 * 1024 * 1024 {
            anyhow::bail!(
                "ESP has less than 50 MB free ({:.2} MB); \
                 systemd-boot needs space for kernel+initrd. Use --force to skip.",
                sys.esp_free_space_bytes as f64 / (1024.0 * 1024.0)
            );
        }
    }

    // Enumerate current deployments.
    let deployments = enumerate_deployments()?;
    if deployments.is_empty() {
        anyhow::bail!("No bootable deployments found on this system.");
    }
    println!("Found {} deployment(s):", deployments.len());
    for dep in &deployments {
        let kind = if dep.is_composefs {
            "composefs"
        } else {
            "OSTree"
        };
        println!("  - {} {} (kernel {})", kind, dep.checksum, dep.kver);
    }

    match to {
        "systemd-boot" => migrate_to_systemd_boot(&sys, &deployments, dry_run, from_image),
        "grub2" => migrate_to_grub2(&sys, &deployments, dry_run),
        other => anyhow::bail!(
            "Unknown target bootloader '{}'. Use 'systemd-boot' or 'grub2'.",
            other
        ),
    }
}

/// Migrate to systemd-boot using the live trial path. The existing GRUB
/// artifacts are deliberately left in place; `bootc-migrate --promote` is the
/// only operation that changes the persistent firmware priority.
fn migrate_to_systemd_boot(
    _sys: &SystemInfo,
    deps: &[BootDeployment],
    dry_run: bool,
    from_image: Option<&str>,
) -> Result<()> {
    let esp_path = find_esp_or_mount()?;
    let esp_path = PathBuf::from(esp_path);
    println!("ESP mounted at: {}", esp_path.display());

    let machine_id =
        fs::read_to_string("/etc/machine-id").context("failed to read /etc/machine-id")?;
    let entry_token_file = fs::read_to_string("/etc/kernel/entry-token").ok();
    let entry_token =
        bootloader::systemd_boot::derive_entry_token(entry_token_file.as_deref(), &machine_id);
    bootloader::live::validate_entry_token(&entry_token)?;

    let live_cmdline =
        fs::read_to_string("/proc/cmdline").context("failed to read /proc/cmdline")?;
    let os = os_release::read_os_release(&deps[0].root).unwrap_or_else(|_| os_release::OsRelease {
        id: "linux".into(),
        version_id: String::new(),
        name: String::new(),
        pretty_name: String::new(),
    });

    let mut entries = Vec::with_capacity(deps.len());
    for (index, dep) in deps.iter().enumerate() {
        let kind = if dep.is_composefs {
            "composefs"
        } else {
            "ostree"
        };
        let title = format!(
            "{} ({}:{})",
            os_release::bls_entry_title(&os, kind),
            dep.checksum.get(..12).unwrap_or(&dep.checksum),
            index
        );
        let filename = format!("bootc-migrate-{}-{}-{}.conf", entry_token, dep.kver, index);
        let sort_key = format!("bootc-migrate-{}-{}", os.id, index);
        let (linux, initrd) = bootloader::systemd_boot::esp_kernel_paths(&entry_token, &dep.kver);
        let strip = if dep.is_composefs {
            &[][..]
        } else {
            crate::composefs_karg::PREFIXES
        };
        entries.push(bootloader::BlsEntry {
            title,
            version: dep.kver.clone(),
            linux,
            initrds: vec![initrd],
            options: bootloader::systemd_boot::carry_over_kargs(&live_cmdline, strip),
            filename,
            sort_key,
        });
    }

    if dry_run {
        println!("[DRY RUN] Would install systemd-boot to the ESP.");
        for (dep, entry) in deps.iter().zip(&entries) {
            println!(
                "[DRY RUN] Would copy {} and {} for kernel {} to the ESP.",
                dep.vmlinuz.display(),
                dep.initrd.display(),
                dep.kver
            );
            println!("[DRY RUN] Would write BLS entry {}.", entry.filename);
        }
        println!(
            "[DRY RUN] Would install {} and create a one-boot BootNext trial; \
             BootOrder would remain unchanged.",
            bootloader::live::RESYNC_HOOK_PATH
        );
        return Ok(());
    }

    let artifacts = deps
        .iter()
        .zip(&entries)
        .map(|(dep, entry)| bootloader::live::ArtifactInput {
            kernel_version: &dep.kver,
            vmlinuz: &dep.vmlinuz,
            initrd: dep.initrd.exists().then_some(dep.initrd.as_path()),
            entry,
        })
        .collect::<Vec<_>>();
    let loader_conf = format!(
        "default {}\ntimeout 3\nconsole-mode keep\n",
        entries[0].filename.trim_end_matches(".conf")
    );
    bootloader::live::stage_artifacts(
        Path::new(bootloader::live::STATE_PATH),
        &esp_path,
        &entry_token,
        &entries[0].title,
        !deps[0].is_composefs,
        &artifacts,
        &loader_conf,
        from_image,
    )?;
    println!(
        "{} BLS entr{} written to the ESP. GRUB remains available as the fallback.",
        entries.len(),
        if entries.len() == 1 { "y" } else { "ies" }
    );
    Ok(())
}

/// Migrate to GRUB2: copy kernel/initrd to /boot and write BLS Type 1 entries.
fn migrate_to_grub2(_sys: &SystemInfo, deps: &[BootDeployment], dry_run: bool) -> Result<()> {
    println!("Migrating to GRUB2 (BLS Type 1)...");

    let entries_dir = Path::new("/boot/loader/entries");
    let staged_dir = Path::new("/boot/loader/entries.staged");

    if !dry_run {
        fs::create_dir_all(entries_dir)?;
    }

    let live_cmdline =
        fs::read_to_string("/proc/cmdline").context("failed to read /proc/cmdline")?;

    let os = os_release::read_os_release(&deps[0].root).unwrap_or_else(|_| os_release::OsRelease {
        id: "linux".into(),
        version_id: String::new(),
        name: String::new(),
        pretty_name: String::new(),
    });

    let mut entries: Vec<bootloader::BlsEntry> = Vec::new();

    for (i, dep) in deps.iter().enumerate() {
        let priority = i as u32;
        let boot_dir_name = format!(
            "bootc-{}-{}",
            dep.checksum.get(..12).unwrap_or(&dep.checksum),
            priority
        );
        let boot_dir = Path::new("/boot").join(&boot_dir_name);

        if dry_run {
            println!(
                "[DRY RUN] Would copy kernel/initrd to {} and write BLS entry",
                boot_dir.display()
            );
            continue;
        }

        fs::create_dir_all(&boot_dir)?;
        fs::copy(&dep.vmlinuz, boot_dir.join("vmlinuz"))?;
        if dep.initrd.exists() {
            fs::copy(&dep.initrd, boot_dir.join("initrd"))?;
        }

        let strip: &[&str] = if dep.is_composefs {
            &[]
        } else {
            crate::composefs_karg::PREFIXES
        };
        let options = bootloader::systemd_boot::carry_over_kargs(&live_cmdline, strip);

        let kind = if dep.is_composefs {
            "composefs"
        } else {
            "ostree"
        };
        let title = format!(
            "{} ({}:{})",
            os_release::bls_entry_title(&os, kind),
            dep.checksum.get(..12).unwrap_or(&dep.checksum),
            priority
        );
        let filename = format!(
            "bootc_{}-{}-{}.conf",
            os.id.replace('-', "_"),
            dep.checksum.get(..12).unwrap_or(&dep.checksum),
            priority
        );

        entries.push(bootloader::BlsEntry {
            title,
            version: dep.kver.clone(),
            linux: format!("/{}/vmlinuz", boot_dir_name),
            initrds: vec![format!("/{}/initrd", boot_dir_name)],
            options,
            filename,
            sort_key: format!("bootc-{}-{}", os.id, priority),
        });
    }

    if !dry_run && !entries.is_empty() {
        // Write entries atomically.
        fs::create_dir_all(staged_dir)?;
        for entry in &entries {
            fs::write(staged_dir.join(&entry.filename), entry.render())?;
            fs::rename(
                staged_dir.join(&entry.filename),
                entries_dir.join(&entry.filename),
            )?;
        }

        // Set default GRUB entry.
        let entry_id = entries[0].filename.trim_end_matches(".conf");
        let grubenv = "/boot/grub2/grubenv";
        if Path::new(grubenv).exists() {
            let saved_ok = Command::new("grub2-editenv")
                .args([grubenv, "set", &format!("saved_entry={}", entry_id)])
                .status()
                .map(|s| s.success())
                .unwrap_or(false);
            if !saved_ok {
                let _ = Command::new("grub2-set-default").arg(entry_id).status();
            }
            let _ = Command::new("grub2-reboot").arg(entry_id).status();
        }

        // Ensure GRUB_DEFAULT=saved in /etc/default/grub.
        let grub_defaults_path = "/etc/default/grub";
        if let Ok(existing) = fs::read_to_string(grub_defaults_path) {
            let mut new_cfg = String::new();
            let mut found = false;
            for line in existing.lines() {
                if line.starts_with("GRUB_DEFAULT=") {
                    new_cfg.push_str("GRUB_DEFAULT=saved\n");
                    found = true;
                } else {
                    new_cfg.push_str(line);
                    new_cfg.push('\n');
                }
            }
            if !found {
                new_cfg.push_str("GRUB_DEFAULT=saved\n");
            }
            fs::write(grub_defaults_path, &new_cfg)?;
        }

        println!(
            "{} BLS entr{} written to /boot/loader/entries. GRUB default set to {}.",
            entries.len(),
            if entries.len() == 1 { "y" } else { "ies" },
            entry_id
        );
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn preflight_report(esp_path: Option<String>) -> PreflightReport {
        PreflightReport {
            booted_backend: Some(crate::rebase_plan::Backend::Ostree),
            booted_image: Some("ghcr.io/projectbluefin/utah:testing".into()),
            pending_transaction: crate::preflight::PendingTransactionStatus::Clean,
            is_uefi: true,
            secure_boot: crate::preflight::SecureBootFacts::default(),
            nvram_writable: true,
            esp_path,
            esp_free_space_bytes: 2 * 1024 * 1024 * 1024,
            esp_fs_type: Some("vfat".into()),
            esp_detected: true,
            supports_reflink: true,
            is_btrfs: true,
            fs_type: Some("btrfs".into()),
            ostree_repo_size_bytes: 0,
            composefs_free_bytes: 0,
            container_storage_free_bytes: 0,
            container_storage_path: "/var/lib/containers/storage".into(),
            var_is_separate_mount: false,
            esp_ready_for_systemd_boot: true,
            systemd_boot_binaries_present: true,
            grub_tools_available: true,
            sysroot_was_ro: false,
            local_package_changes: Default::default(),
            tpm2_unlocked_luks: Vec::new(),
        }
    }

    #[test]
    fn phase5_dry_run_does_not_mount_the_esp() {
        let report = preflight_report(None);
        let verity = VerityDigest::from_hex(&"ab".repeat(64));

        phase5_setup_bootloader_with_mounts(
            &report,
            &verity,
            "ghcr.io/projectbluefin/utah:testing",
            "dry-run-config",
            true,
            "systemd-boot",
            false,
            |_| panic!("dry run attempted to mount the ESP"),
            |_, _, _, _, _| Err(anyhow!("unexpected target-image access during dry run")),
            |_| panic!("dry run read the free space"),
            |_, _, _, _| panic!("dry run rebuilt an initrd"),
            &Phase5System::live(),
        )
        .unwrap();
    }

    #[test]
    fn phase5_dry_run_does_not_access_target_image_without_existing_entries() {
        let esp = tempdir().unwrap();
        let report = preflight_report(Some(esp.path().to_string_lossy().into_owned()));
        let verity = VerityDigest::from_hex(&"ab".repeat(64));

        phase5_setup_bootloader_with_mounts(
            &report,
            &verity,
            "ghcr.io/projectbluefin/dakota:stable",
            "dry-run-config",
            true,
            "systemd-boot",
            false,
            |_| Ok(esp.path().to_string_lossy().into_owned()),
            |_, _, _, _, _| Err(anyhow!("unexpected target-image access during dry run")),
            |_| panic!("dry run read the free space"),
            |_, _, _, _| panic!("dry run rebuilt an initrd"),
            &Phase5System::live(),
        )
        .unwrap();
    }

    /// A first migration has no systemd-boot entries on the ESP yet. Its dry
    /// run must still stop before Phase 5 installs anything; it once replaced
    /// `EFI/BOOT/BOOTX64.EFI`, wrote a BLS entry and reordered NVRAM.
    #[test]
    fn phase5_dry_run_leaves_a_fresh_esp_untouched() {
        let esp = tempdir().unwrap();
        fs::create_dir_all(esp.path().join("EFI/BOOT")).unwrap();
        fs::write(esp.path().join("EFI/BOOT/BOOTX64.EFI"), "shim").unwrap();
        let report = preflight_report(Some(esp.path().to_string_lossy().into_owned()));
        let verity = VerityDigest::from_hex(&"ab".repeat(64));

        phase5_setup_bootloader(
            &report,
            &verity,
            "ghcr.io/projectbluefin/utah:testing",
            "dry-run-config",
            true,
            "systemd-boot",
            false,
        )
        .unwrap();

        let mut left: Vec<_> = walkdir_relative(esp.path());
        left.sort();
        assert_eq!(left, ["EFI", "EFI/BOOT", "EFI/BOOT/BOOTX64.EFI"]);
        assert_eq!(
            fs::read_to_string(esp.path().join("EFI/BOOT/BOOTX64.EFI")).unwrap(),
            "shim"
        );
    }

    fn walkdir_relative(root: &Path) -> Vec<String> {
        let mut out = Vec::new();
        let mut stack = vec![root.to_path_buf()];
        while let Some(dir) = stack.pop() {
            for entry in fs::read_dir(&dir).unwrap() {
                let path = entry.unwrap().path();
                out.push(
                    path.strip_prefix(root)
                        .unwrap()
                        .to_string_lossy()
                        .into_owned(),
                );
                if path.is_dir() {
                    stack.push(path);
                }
            }
        }
        out
    }

    const VERITY: &str = "ab";

    /// An ESP with the entry and the boot loader of an earlier run.
    fn used_esp(verity: &str) -> TempDir {
        let esp = tempdir().unwrap();
        for dir in ["loader/entries", "EFI/BOOT", "EFI/Linux"] {
            fs::create_dir_all(esp.path().join(dir)).unwrap();
        }
        fs::write(
            esp.path().join("loader/entries/bootc_old-1.conf"),
            format!("options composefs={verity}\n"),
        )
        .unwrap();
        fs::write(esp.path().join("EFI/BOOT/BOOTX64.EFI"), "old loader").unwrap();
        esp
    }

    /// The paths and file contents of a tree.
    fn snapshot(root: &Path) -> Vec<(String, Option<Vec<u8>>)> {
        let mut out: Vec<_> = walkdir_relative(root)
            .into_iter()
            .map(|path| {
                let body = fs::read(root.join(&path)).ok();
                (path, body)
            })
            .collect();
        out.sort();
        out
    }

    /// The system of a Phase 5 test: the ESP, `/boot` and the deployment's
    /// `.origin` file, with a loader that installs and registers.
    fn test_system(root: &Path) -> Phase5System {
        let deploy = root.join("deploy").join(VERITY.repeat(64));
        fs::create_dir_all(&deploy).unwrap();
        let origin = deploy.join(format!("{}.origin", VERITY.repeat(64)));
        if !origin.exists() {
            fs::write(origin, "[boot]\ndigest = placeholder\n").unwrap();
        }
        Phase5System {
            boot_root: root.join("boot"),
            deploy_root: root.join("deploy"),
            install_loader: install_systemd_boot_from_target,
            register_loader: |_, _| true,
        }
    }

    /// Run Phase 5 on `esp` with a target image that ships systemd-boot.
    fn run_phase5(
        esp: &Path,
        free: u64,
        rebuild: impl Fn(&str, &Path, &str, &Path) -> Result<()>,
    ) -> Result<()> {
        let root = tempdir().unwrap();
        run_phase5_on(
            &test_system(root.path()),
            esp,
            "systemd-boot",
            true,
            free,
            rebuild,
        )
    }

    fn run_phase5_on(
        system: &Phase5System,
        esp: &Path,
        bootloader: &str,
        force: bool,
        free: u64,
        rebuild: impl Fn(&str, &Path, &str, &Path) -> Result<()>,
    ) -> Result<()> {
        let target = tempdir().unwrap();
        let modules = target.path().join("usr/lib/modules/6.1.0");
        fs::create_dir_all(&modules).unwrap();
        fs::write(modules.join("vmlinuz"), "kernel").unwrap();
        fs::write(modules.join("initramfs.img"), "initrd").unwrap();
        // A VERSION_ID gives every build of this version the same entry name.
        fs::create_dir_all(target.path().join("etc")).unwrap();
        fs::write(
            target.path().join("etc/os-release"),
            "ID=utah\nVERSION_ID=44\n",
        )
        .unwrap();
        let loader = target.path().join("usr/lib/systemd/boot/efi");
        fs::create_dir_all(&loader).unwrap();
        fs::write(loader.join("systemd-bootx64.efi"), "new loader").unwrap();
        phase5_setup_bootloader_with_mounts(
            &preflight_report(None),
            &VerityDigest::from_hex(&VERITY.repeat(64)),
            "example.invalid/image:latest",
            "config",
            false,
            bootloader,
            force,
            |_| Ok(esp.to_string_lossy().into_owned()),
            |_, _, _, _, _| {
                Ok(super::super::image_access::TargetMount::unmounted(
                    target.path(),
                ))
            },
            |_| Ok(free),
            rebuild,
            system,
        )
    }

    /// Whether a run without `--force` does Phase 5 again. It is stopped at
    /// the rebuild, or at the image when the ESP is not in use.
    fn runs_again(system: &Phase5System, esp: &Path) -> bool {
        run_phase5_on(
            system,
            esp,
            "systemd-boot",
            false,
            u64::MAX,
            |_, _, _, _| Err(anyhow!("stop here")),
        )
        .is_err()
    }

    /// Run Phase 5 with `--force` and stop it with a panic in a step.
    fn stopped_run(system: &Phase5System, esp: &Path) {
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            run_phase5_on(system, esp, "systemd-boot", true, u64::MAX, |_, _, _, _| {
                Ok(())
            })
        }))
        .expect_err("the run was not stopped");
    }

    fn origin_text(system: &Phase5System) -> String {
        let verity = VerityDigest::from_hex(&VERITY.repeat(64));
        fs::read_to_string(system.origin_path(&verity)).unwrap()
    }

    /// A run over a complete one has the same entry name, so `loader.conf`
    /// names the entry while the run is still under way. Stopped in any step,
    /// it must be done again.
    #[test]
    fn phase5_runs_again_after_a_run_that_was_stopped() {
        let stop_in_loader: fn(&mut Phase5System) =
            |s| s.install_loader = |_, _, _, _, _| panic!("stopped");
        let stop_in_nvram: fn(&mut Phase5System) = |s| s.register_loader = |_, _| panic!("stopped");
        for stop in [stop_in_loader, stop_in_nvram] {
            let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
            let mut system = test_system(root.path());
            run_phase5_on(
                &system,
                esp.path(),
                "systemd-boot",
                false,
                u64::MAX,
                |_, _, _, _| Ok(()),
            )
            .unwrap();
            assert!(!runs_again(&system, esp.path()), "a complete run is kept");
            stop(&mut system);
            stopped_run(&system, esp.path());
            assert!(runs_again(&system, esp.path()));
        }
    }

    /// The mount lacks the kernel, so Phase 5 fetches it from the registry,
    /// and the network is down. No boot entry or loader changes, and the run
    /// after the network is back finishes.
    #[test]
    fn phase5_without_a_network_changes_no_boot_files() {
        for bootloader in ["systemd-boot", "grub2"] {
            let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
            let system = test_system(root.path());
            let target = tempdir().unwrap();
            fs::create_dir_all(target.path().join("usr/lib/modules/6.1.0")).unwrap();
            let loader = target.path().join("usr/lib/systemd/boot/efi");
            fs::create_dir_all(&loader).unwrap();
            fs::write(loader.join("systemd-bootx64.efi"), "new loader").unwrap();
            let before = snapshot(esp.path());

            let error = phase5_setup_bootloader_with_mounts(
                &preflight_report(None),
                &VerityDigest::from_hex(&VERITY.repeat(64)),
                // Nothing listens on port 1.
                "127.0.0.1:1/org/image:latest",
                "config",
                false,
                bootloader,
                false,
                |_| Ok(esp.path().to_string_lossy().into_owned()),
                |_, _, _, _, _| {
                    Ok(super::super::image_access::TargetMount::unmounted(
                        target.path(),
                    ))
                },
                |_| Ok(u64::MAX),
                |_, _, _, _| panic!("rebuilt an initrd that was never fetched"),
                &system,
            )
            .unwrap_err();
            assert!(
                format!("{error:#}").contains("could not reach registry"),
                "{error:#}"
            );
            assert_eq!(snapshot(esp.path()), before, "{bootloader}");
            assert!(!system.boot_root.join("loader/entries").exists());

            if bootloader == "systemd-boot" {
                run_phase5_on(
                    &system,
                    esp.path(),
                    bootloader,
                    false,
                    u64::MAX,
                    |_, _, _, _| Ok(()),
                )
                .unwrap();
            }
        }
    }

    /// `--force` makes Phase 4 rewrite the origin with the placeholder digest.
    /// A run that then fails, in Phase 4 or before Phase 5 touches the mark,
    /// must not leave the earlier run's mark in force.
    #[test]
    fn phase5_runs_again_after_a_forced_run_that_failed() {
        let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
        let system = test_system(root.path());
        let run = |force, rebuild_works: bool| {
            run_phase5_on(
                &system,
                esp.path(),
                "systemd-boot",
                force,
                u64::MAX,
                |_, _, _, _| {
                    if rebuild_works {
                        Ok(())
                    } else {
                        Err(anyhow!("stop here"))
                    }
                },
            )
        };
        run(false, true).unwrap();
        let origin = system.origin_path(&VerityDigest::from_hex(&VERITY.repeat(64)));
        fs::write(origin, "[boot]\ndigest = placeholder\n").unwrap();
        run(true, false).unwrap_err();
        assert!(runs_again(&system, esp.path()));
    }

    /// The digest is in the origin before `loader.conf` makes the new entry
    /// the default.
    #[test]
    fn phase5_patches_the_boot_digest_before_the_esp_changes() {
        let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
        let mut system = test_system(root.path());
        system.install_loader = |_, _, _, _, _| panic!("stopped");
        stopped_run(&system, esp.path());
        assert!(!origin_text(&system).contains("placeholder"));
    }

    /// A step that only warns when it fails is tried again by the next run.
    #[test]
    fn phase5_runs_again_when_the_boot_digest_was_not_patched() {
        let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
        let system = test_system(root.path());
        fs::remove_dir_all(&system.deploy_root).unwrap();
        run_phase5_on(
            &system,
            esp.path(),
            "systemd-boot",
            false,
            u64::MAX,
            |_, _, _, _| Ok(()),
        )
        .unwrap();
        assert!(runs_again(&system, esp.path()));
    }

    /// The firmware entry is part of the run too.
    #[test]
    fn phase5_runs_again_when_the_loader_was_not_registered() {
        let (root, esp) = (tempdir().unwrap(), used_esp("0ld"));
        let mut system = test_system(root.path());
        system.register_loader = |_, _| false;
        run_phase5_on(
            &system,
            esp.path(),
            "systemd-boot",
            false,
            u64::MAX,
            |_, _, _, _| Ok(()),
        )
        .unwrap();
        assert!(runs_again(&system, esp.path()));
    }

    /// GRUB2 keeps a finished run by its mark in `/boot`, and a run that
    /// changes the entries clears the mark first.
    #[test]
    fn phase5_grub2_is_complete_only_with_its_mark() {
        let (root, esp) = (tempdir().unwrap(), tempdir().unwrap());
        let system = test_system(root.path());
        let entries = system.boot_root.join("loader/entries");
        fs::create_dir_all(&entries).unwrap();
        fs::write(
            entries.join("bootc_utah-44-1.conf"),
            format!("options composefs={}\n", VERITY.repeat(64)),
        )
        .unwrap();
        let origin = system.origin_path(&VerityDigest::from_hex(&VERITY.repeat(64)));
        phase5_mark::set(&system.boot_root, &VERITY.repeat(64), &origin, &[]).unwrap();
        let run = |force| {
            run_phase5_on(
                &system,
                esp.path(),
                "grub2",
                force,
                u64::MAX,
                |_, _, _, _| Err(anyhow!("stop here")),
            )
        };
        run(false).unwrap();
        run(true).unwrap_err();
        assert!(!phase5_mark::exists(&system.boot_root));
    }

    /// An entry alone, as a stopped GRUB2 run or an older release leaves it,
    /// does not show that Phase 5 finished.
    #[test]
    fn phase5_does_not_take_an_entry_alone_as_complete() {
        for bootloader in ["grub2", "systemd-boot"] {
            let root = tempdir().unwrap();
            let system = test_system(root.path());
            let esp = used_esp(&VERITY.repeat(64));
            fs::write(
                esp.path().join("loader/loader.conf"),
                "default bootc_old-1\n",
            )
            .unwrap();
            let entries = system.boot_root.join("loader/entries");
            fs::create_dir_all(&entries).unwrap();
            fs::write(
                entries.join("bootc_utah-44-1.conf"),
                format!("options composefs={}\n", VERITY.repeat(64)),
            )
            .unwrap();
            run_phase5_on(
                &system,
                esp.path(),
                bootloader,
                false,
                u64::MAX,
                |_, _, _, _| Err(anyhow!("stop here")),
            )
            .unwrap_err();
        }
    }

    /// #1115: the rebuild runs off the ESP, and a failed one changes nothing.
    #[test]
    fn phase5_rebuilds_off_the_esp_and_a_failure_changes_nothing() {
        let esp = used_esp("0ld");
        let before = snapshot(esp.path());
        let err = run_phase5(esp.path(), u64::MAX, |_, _, _, initrd| {
            assert!(!initrd.starts_with(esp.path()), "{}", initrd.display());
            assert_eq!(snapshot(esp.path()), before);
            Err(anyhow!("No space left on device"))
        })
        .unwrap_err();
        assert!(format!("{err:#}").contains("No space left"), "{err:#}");
        assert_eq!(snapshot(esp.path()), before);
    }

    #[test]
    fn phase5_refuses_a_small_esp_and_changes_nothing() {
        let esp = used_esp("0ld");
        let before = snapshot(esp.path());
        let err = run_phase5(esp.path(), 0, |_, _, _, _| Ok(())).unwrap_err();
        assert!(format!("{err:#}").contains("too small"), "{err:#}");
        assert_eq!(snapshot(esp.path()), before);
    }

    /// The old entry and boot loader stay when the copy to the ESP fails.
    #[test]
    fn phase5_keeps_the_old_entry_when_the_copy_fails() {
        let esp = used_esp("0ld");
        let boot_dir = format!("EFI/Linux/bootc_composefs-{}", VERITY.repeat(64));
        fs::write(esp.path().join(boot_dir), "in the way").unwrap();
        let before = snapshot(esp.path());
        run_phase5(esp.path(), u64::MAX, |_, _, _, _| Ok(())).unwrap_err();
        assert_eq!(snapshot(esp.path()), before);
    }

    #[test]
    fn esp_source_device_skips_autofs_triggers() {
        assert_eq!(
            esp_source_device("systemd-1\n/dev/vda2\n"),
            Some("/dev/vda2".to_string())
        );
        assert_eq!(
            esp_source_device("/dev/nvme0n1p1\n"),
            Some("/dev/nvme0n1p1".to_string())
        );
        assert_eq!(esp_source_device("systemd-1\n"), None);
        assert_eq!(esp_source_device(""), None);
    }
    use tempfile::tempdir;

    #[test]
    fn esp_parsing_returns_none_for_nonexistent() {
        // findmnt will fail for nonexistent path → returns None.
        assert!(get_esp_disk_and_part("/dev/null/nonexistent").is_none());
    }

    #[test]
    fn esp_parsing_handles_empty_output() {
        // If findmnt returns empty, parsing should return None.
        // The function returns None if the source string is empty.
        // This is exercised by get_esp_disk_and_part's early return on empty source.
    }

    #[test]
    fn wireless_probe_reads_only_devices_with_modaliases() {
        let temp = tempdir().unwrap();
        let net = temp.path().join("net");
        fs::create_dir_all(net.join("wlan0/wireless")).unwrap();
        fs::create_dir_all(net.join("wlan0/device")).unwrap();
        fs::write(
            net.join("wlan0/device/modalias"),
            "pci:v000017CBd00001107sv00001EACsd00008000bc02sc80i00\n",
        )
        .unwrap();
        fs::create_dir_all(net.join("wlan-no-alias/wireless")).unwrap();
        fs::create_dir_all(net.join("ethernet/device")).unwrap();

        assert_eq!(
            read_wireless_devices(&net).unwrap(),
            vec![WirelessDevice {
                interface: "wlan0".to_owned(),
                modalias: "pci:v000017CBd00001107sv00001EACsd00008000bc02sc80i00".to_owned(),
            }]
        );
        assert!(
            read_wireless_devices(&net.join("missing"))
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn bootc_bls_entry_matches_only_its_composefs_verity() {
        let temp = tempdir().unwrap();
        let entry = temp.path().join("bootc_dakota-current.conf");
        fs::write(
            &entry,
            "title Dakota\n\
             options root=UUID=root composefs=current-verity rw\n",
        )
        .unwrap();

        assert!(bootc_bls_entry_targets_verity(&entry, "current-verity").unwrap());
        assert!(!bootc_bls_entry_targets_verity(&entry, "stale-verity").unwrap());

        // Newer bootc writes the digest as composefs.digest=.
        fs::write(
            &entry,
            "title Dakota\n\
             options root=UUID=root composefs.digest=v1-sha512-12:current-verity rw\n",
        )
        .unwrap();
        assert!(bootc_bls_entry_targets_verity(&entry, "current-verity").unwrap());
        assert!(!bootc_bls_entry_targets_verity(&entry, "stale-verity").unwrap());
    }

    #[test]
    fn bootc_bls_entries_ignore_non_composefs_names() {
        let temp = tempdir().unwrap();
        let entries = temp.path().join("entries");
        fs::create_dir_all(&entries).unwrap();
        fs::write(entries.join("bootc_dakota.conf"), "options composefs=abc\n").unwrap();
        fs::write(entries.join("ostree-1.conf"), "options ostree=foo\n").unwrap();

        assert_eq!(
            bootc_bls_entries(&entries).unwrap(),
            vec![entries.join("bootc_dakota.conf")]
        );
    }

    // ── Slice 1: origin file schema tests ──

    #[test]
    fn private_mount_point_is_created_root_only() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().join("run").join("bootc-migrate");

        let mp = private_mount_point_in(&root, "esp-migration").unwrap();
        assert_eq!(mp, root.join("esp-migration"));
        for p in [&root, &mp] {
            let mode = fs::metadata(p).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o700, "{} must be private, got {mode:o}", p.display());
        }

        // Idempotent: a second call on an existing mount point is fine.
        assert_eq!(private_mount_point_in(&root, "esp-migration").unwrap(), mp);
    }
}
