//! Direct package host → composefs migration.
//!
//! `bootc install to-existing-root --composefs-backend` installs the target
//! image's composefs deployment beside the running package system, writes a
//! systemd-boot entry for the target's kernel and initramfs on the ESP, and
//! leaves the bootloader to bootc. This module fixes the host-specific inputs
//! that bootc cannot infer, then carries `/etc`, `/var` and `/home` into the
//! composefs state paths and verifies the boot chain before reboot.
//!
//! The two host hazards handled here are:
//!
//! - `bootc` inherits `root=` and `rootflags=` from `/proc/cmdline` on
//!   `to-existing-root`. On a package host whose initramfs rewrote a stale
//!   root UUID at boot (Aurora does this), the inherited `root=` is wrong and
//!   the new system stops in its initramfs. The actual root UUID and btrfs
//!   subvolume are derived from the live mount instead.
//! - On a host kernel without `CONFIG_FS_VERITY`, bootc 1.17 initializes a
//!   strict btrfs composefs repository and fails before pulling. With the
//!   explicit `--allow-missing-verity` opt-in, this module pre-creates the
//!   repository metadata without fs-verity so bootc opens it as an insecure
//!   repository and writes `composefs.digest=?…` kargs. The target kernel
//!   still has fs-verity; only this install session runs on the old kernel.
//!
//! Aurora arm64 hosts also keep their `m1n1/boot.bin` Stage 2 on the ESP.
//! bootc preserves `m1n1/` and `vendorfw/`; this module snapshots the Stage 2
//! hash, checks the target kernel's DT ABI generation against the host's
//! (so the old Stage 2 can load the new kernel before the target can refresh
//! it), and restores the Stage 2 if the install changed it.

use anyhow::{Context, Result, anyhow, bail};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::image_signature;
use crate::migration::{PodmanImageMount, acquire_lock, find_esp_or_mount};
use crate::package_data::{self, HomeLayout};
use crate::package_etc;
use crate::source_host::{self, HostKind};

pub const REPORT_FILE: &str = "package-composefs-report.json";
pub const STATE_DIR: &str = "/var/lib/bootc-rebase";
const PHYSICAL_ROOT: &str = "/";
const CONTAINER_TARGET: &str = "/target";
const NEVER_PULL: &str = "--pull=never";
const RESERVED_BOOT_BYTES: u64 = 8 * 1024 * 1024;

#[derive(Debug, Clone, Copy)]
pub struct PackageComposefsConfig<'a> {
    pub target_image: &'a str,
    pub dry_run: bool,
    pub force: bool,
    pub skip_preflight: bool,
    pub accept_cross_base: bool,
    /// Explicitly accept an insecure composefs repository when the running
    /// kernel lacks fs-verity. Without it the route refuses before changing
    /// anything rather than silently weakening the new deployment.
    pub allow_missing_verity: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PackageComposefsReport {
    pub target_image: String,
    pub deployment: String,
    pub esp: String,
    pub root_uuid: String,
    pub root_fstype: String,
    pub root_fsroot: String,
    pub boot_entry: String,
    pub insecure_repo: bool,
    pub backup_dir: String,
    pub m1n1_boot_bin_sha256: Option<String>,
    pub etc_merge: String,
    pub var_root: String,
    pub package_data: Option<package_data::PackageDataReport>,
    pub bootchain_verified: bool,
}

// ---- Pure planning helpers ------------------------------------------------

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RootLocator {
    pub uuid: String,
    pub fstype: String,
    pub fsroot: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RootKargs {
    /// `--karg-delete` values, applied before the added kargs.
    pub delete: Vec<String>,
    /// `--karg` values, in order.
    pub add: Vec<String>,
}

/// Build the root locator kargs from the live root mount. The host's
/// `/proc/cmdline` is deliberately ignored: initramfs helpers may have
/// rewritten its `root=` at boot while `/proc/cmdline` still carries the
/// image's old UUID.
pub fn root_kargs(locator: &RootLocator) -> RootKargs {
    let mut delete = vec!["root".to_string()];
    let mut add = vec![format!("root=UUID={}", locator.uuid)];
    if locator.fstype == "btrfs" {
        delete.push("rootflags".to_string());
        let subvol = locator.fsroot.trim_matches('/');
        if !subvol.is_empty() {
            add.push(format!("rootflags=subvol={subvol}"));
        }
    }
    RootKargs { delete, add }
}

/// Kernel arguments to carry beyond the root locator. `root=`/`rootflags=`
/// from `/proc/cmdline` are dropped so they cannot override [`root_kargs`].
pub fn extra_kargs(cmdline: &str) -> Vec<String> {
    crate::ostree_install::package_carry_over_kargs(cmdline)
        .into_iter()
        .filter(|k| !k.starts_with("root=") && !k.starts_with("rootflags="))
        .collect()
}

/// The `podman run` argv for a composefs alongside install.
#[allow(clippy::too_many_arguments)]
pub fn composefs_install_command(
    target_image: &str,
    physical_root: &str,
    root: &RootKargs,
    kargs: &[String],
    allow_missing_verity: bool,
    bind_efivars: bool,
) -> Vec<String> {
    let mut argv: Vec<String> = vec![
        "podman".into(),
        "run".into(),
        NEVER_PULL.into(),
        "--rm".into(),
        "--privileged".into(),
        "--pid=host".into(),
        "--security-opt".into(),
        "label=disable".into(),
        "-v".into(),
        "/dev:/dev".into(),
        "-v".into(),
        "/sys:/sys".into(),
        "-v".into(),
        "/var/tmp:/var/tmp".into(),
        "-v".into(),
        "/var/lib/containers:/var/lib/containers".into(),
    ];
    if bind_efivars {
        argv.extend([
            "-v".into(),
            "/sys/firmware/efi/efivars:/sys/firmware/efi/efivars".into(),
        ]);
    }
    argv.extend([
        "--mount".into(),
        format!("type=bind,src={physical_root},dst={CONTAINER_TARGET},bind-propagation=rslave"),
        target_image.into(),
        "bootc".into(),
        "install".into(),
        "to-existing-root".into(),
        "--acknowledge-destructive".into(),
        "--skip-fetch-check".into(),
        "--composefs-backend".into(),
        "--bootloader".into(),
        "systemd".into(),
    ]);
    if allow_missing_verity {
        argv.push("--allow-missing-verity".into());
    }
    for delete in &root.delete {
        argv.push("--karg-delete".into());
        argv.push(delete.clone());
    }
    for karg in root.add.iter().chain(kargs.iter()) {
        argv.push("--karg".into());
        argv.push(karg.clone());
    }
    argv.push(CONTAINER_TARGET.into());
    argv
}

/// Sum the target image's kernel + initramfs sizes and read its DT ABI
/// marker, from a mounted image root.
fn target_boot_info_from_root(root: &Path) -> Result<TargetBootInfo> {
    let modules = root.join("usr/lib/modules");
    let mut dirs: Vec<PathBuf> = fs::read_dir(&modules)
        .with_context(|| format!("reading {}", modules.display()))?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.is_dir())
        .collect();
    dirs.sort();
    let mut kernel = 0u64;
    let mut initrd = 0u64;
    let mut dtb_abi = None;
    for dir in dirs {
        if let Ok(meta) = fs::metadata(dir.join("vmlinuz")) {
            kernel += meta.len();
        }
        if let Ok(meta) = fs::metadata(dir.join("initramfs.img")) {
            initrd += meta.len();
        }
        if dtb_abi.is_none()
            && let Ok(text) = fs::read_to_string(dir.join("dtb-abi"))
            && let Ok(v) = text.trim().parse::<u32>()
        {
            dtb_abi = Some(v);
        }
    }
    if kernel == 0 || initrd == 0 {
        bail!(
            "target image has no /usr/lib/modules/*/vmlinuz or initramfs.img under {}",
            modules.display()
        );
    }
    Ok(TargetBootInfo {
        kernel_bytes: kernel,
        initrd_bytes: initrd,
        dtb_abi,
    })
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TargetBootInfo {
    pub kernel_bytes: u64,
    pub initrd_bytes: u64,
    pub dtb_abi: Option<u32>,
}

impl TargetBootInfo {
    pub fn boot_set_bytes(&self) -> u64 {
        self.kernel_bytes.saturating_add(self.initrd_bytes)
    }
}

/// Whether `available` on the ESP holds one target boot set plus headroom.
pub fn esp_fits(available: u64, info: &TargetBootInfo) -> bool {
    info.boot_set_bytes().saturating_add(RESERVED_BOOT_BYTES) <= available
}

/// Whether the target kernel's DT ABI generation can boot with the host
/// Stage 2's generation.
pub fn dtb_abi_compatible(host: Option<u32>, target: Option<u32>) -> bool {
    match (host, target) {
        (Some(h), Some(t)) => t <= h,
        _ => true,
    }
}

/// Parse a BLS entry's `options` line for the required composefs boot chain.
/// `insecure_repo` requires the `?` optional-fs-verity marker that target
/// initramfs needs when the repository objects were not sealed.
pub fn boot_entry_has_composefs_root(options: &str, root_uuid: &str, insecure_repo: bool) -> bool {
    let words: Vec<&str> = options.split_whitespace().collect();
    let root = format!("root=UUID={root_uuid}");
    let has_root = words.iter().any(|w| *w == root);
    let has_composefs = words
        .iter()
        .any(|w| w.starts_with("composefs=") || w.starts_with("composefs.digest="));
    let optional = words
        .iter()
        .any(|w| w.starts_with("composefs=?") || w.starts_with("composefs.digest=?"));
    has_root && has_composefs && (!insecure_repo || optional)
}

/// Find a loader entry under `entries_dir` whose options name the root UUID
/// and composefs, and whose kernel/initrd files resolve under `esp_root`.
/// Returns the entry file name.
fn verify_loader_entries(
    esp_root: &Path,
    entries_dir: &Path,
    root_uuid: &str,
    insecure_repo: bool,
) -> Result<Option<String>> {
    let Ok(dir) = fs::read_dir(entries_dir) else {
        return Ok(None);
    };
    let mut names: Vec<PathBuf> = dir
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().is_some_and(|e| e == "conf"))
        .collect();
    names.sort();
    for path in names {
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        let mut linux = None;
        let mut initrd = None;
        let mut options = None;
        for line in text.lines() {
            let line = line.trim();
            if let Some(v) = line.strip_prefix("linux ") {
                linux = Some(v.trim());
            } else if let Some(v) = line.strip_prefix("initrd ") {
                initrd = Some(v.trim());
            } else if let Some(v) = line.strip_prefix("options ") {
                options = Some(v.trim());
            }
        }
        let (Some(linux), Some(initrd), Some(options)) = (linux, initrd, options) else {
            continue;
        };
        if !boot_entry_has_composefs_root(options, root_uuid, insecure_repo) {
            continue;
        }
        let kernel_ok = esp_root.join(linux.trim_start_matches('/')).is_file();
        let initrd_ok = esp_root.join(initrd.trim_start_matches('/')).is_file();
        if kernel_ok && initrd_ok {
            return Ok(Some(
                path.file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default(),
            ));
        }
    }
    Ok(None)
}

// ---- Live helpers ---------------------------------------------------------

fn which(tool: &str) -> Option<PathBuf> {
    std::env::var_os("PATH").and_then(|p| {
        std::env::split_paths(&p)
            .map(|d| d.join(tool))
            .find(|c| c.is_file())
    })
}

fn run_checked(cmd: &mut Command, what: &str) -> Result<()> {
    let status = cmd
        .status()
        .with_context(|| format!("failed to run {what}"))?;
    if !status.success() {
        bail!("{what} failed (exit {status})");
    }
    Ok(())
}

fn sha256_file(path: &Path) -> Result<String> {
    let bytes = fs::read(path).with_context(|| format!("reading {}", path.display()))?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    let raw = hasher.finalize();
    let mut digest = String::with_capacity(raw.len() * 2);
    for b in raw {
        digest.push_str(&format!("{b:02x}"));
    }
    Ok(digest)
}

fn live_root_locator() -> Result<RootLocator> {
    let out = Command::new("findmnt")
        .args(["-nro", "UUID,FSTYPE,FSROOT", "-T", "/"])
        .output()
        .context("running findmnt for the live root")?;
    if !out.status.success() {
        bail!(
            "findmnt could not read the live root: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        );
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut fields = text.split_whitespace();
    let uuid = fields.next().unwrap_or_default().trim().to_string();
    let fstype = fields.next().unwrap_or_default().trim().to_string();
    let fsroot = fields.next().unwrap_or("/").trim().to_string();
    if uuid.is_empty() || uuid == "-" {
        bail!("the live root filesystem reports no UUID; bootc cannot write a stable root= karg");
    }
    if fstype.is_empty() {
        bail!("the live root filesystem reports no fstype");
    }
    Ok(RootLocator {
        uuid,
        fstype,
        fsroot,
    })
}

/// Probe `FS_IOC_ENABLE_VERITY` on the target root filesystem. This is the
/// same ioctl composefs uses; a kernel without `CONFIG_FS_VERITY` returns
/// `FilesystemNotSupported` even on btrfs/ext4.
fn probe_fsverity(root: &Path) -> Result<bool> {
    use composefs::fsverity::{EnableVerityError, Sha512HashValue, enable_verity_with_retry};
    let tmp = tempfile::Builder::new()
        .prefix(".bootc-rebase-fsverity-")
        .tempfile_in(root)
        .context("creating an fs-verity probe file")?;
    fs::write(tmp.path(), b"fs-verity probe")?;
    tmp.as_file().sync_all()?;
    // Keep the TempPath alive while the read-only fd is measured; dropping a
    // NamedTempFile first would unlink the probe and File::open would fail.
    let path = tmp.into_temp_path();
    let file = fs::File::open(&path).context("opening the fs-verity probe file")?;
    let result = enable_verity_with_retry::<Sha512HashValue>(&file);
    drop(file);
    drop(path);
    match result {
        Ok(()) | Err(EnableVerityError::AlreadyEnabled) => Ok(true),
        Err(EnableVerityError::FilesystemNotSupported) => Ok(false),
        Err(e) => Err(anyhow!(
            "probing fs-verity on {} failed: {e}",
            root.display()
        )),
    }
}

/// Pre-create an insecure bootc-compatible composefs repository. `meta.json`
/// itself carries no fs-verity marker, so bootc's `open_path` detects
/// `IntegrityPolicy::Detected(Disabled)` and later accepts the explicit
/// `--allow-missing-verity` session.
fn ensure_insecure_repo(root: &Path) -> Result<()> {
    use composefs::erofs::format::{FormatConfig, FormatVersion};
    use composefs::fsverity::Algorithm;
    use composefs::repository::RepoMetadata;
    let repo_dir = root.join("composefs");
    fs::create_dir_all(&repo_dir).with_context(|| format!("creating {}", repo_dir.display()))?;
    fs::set_permissions(&repo_dir, fs::Permissions::from_mode(0o700))?;
    let meta_path = repo_dir.join("meta.json");
    if meta_path.exists() {
        println!(
            "[composefs] using the existing repository metadata at {}",
            meta_path.display()
        );
        return Ok(());
    }
    let formats = FormatConfig {
        default: FormatVersion::V1,
        extra: [FormatVersion::V2].into(),
    };
    let meta = RepoMetadata::new_with_formats(Algorithm::SHA512, &formats);
    let bytes = meta.to_json().context("serializing composefs metadata")?;
    let tmp = repo_dir.join(".meta.json.tmp");
    fs::write(&tmp, &bytes)?;
    fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600))?;
    fs::rename(&tmp, &meta_path)?;
    println!(
        "[composefs] wrote insecure repository metadata to {} (fs-verity unavailable on the running kernel)",
        meta_path.display()
    );
    Ok(())
}

fn host_is_apple() -> bool {
    fs::read("/proc/device-tree/compatible")
        .ok()
        .is_some_and(|v| v.starts_with(b"apple,"))
}

fn host_dtb_abi(root: &Path) -> Option<u32> {
    let modules = root.join("usr/lib/modules");
    let mut dirs: Vec<PathBuf> = fs::read_dir(modules)
        .ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.is_dir())
        .collect();
    dirs.sort();
    for dir in dirs {
        if let Ok(text) = fs::read_to_string(dir.join("dtb-abi"))
            && let Ok(v) = text.trim().parse::<u32>()
        {
            return Some(v);
        }
    }
    None
}

fn copy_tree_backup(src: &Path, dst: &Path, is_root: bool) -> Result<()> {
    let meta = fs::symlink_metadata(src).with_context(|| format!("stat {}", src.display()))?;
    if meta.file_type().is_symlink() {
        let target = fs::read_link(src)?;
        if let Some(parent) = dst.parent() {
            fs::create_dir_all(parent)?;
        }
        std::os::unix::fs::symlink(target, dst)?;
        return Ok(());
    }
    if meta.is_dir() {
        fs::create_dir_all(dst)?;
        for entry in fs::read_dir(src)? {
            let entry = entry?;
            let name = entry.file_name();
            if is_root
                && matches!(
                    name.to_string_lossy().as_ref(),
                    "efi" | "lost+found" | "boot"
                )
            {
                continue;
            }
            copy_tree_backup(&entry.path(), &dst.join(&name), false)?;
        }
    } else if meta.is_file() {
        if let Some(parent) = dst.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::copy(src, dst)?;
    }
    Ok(())
}

fn timestamp() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn efi_arch_suffix() -> &'static str {
    match std::env::consts::ARCH {
        "aarch64" => "aa64",
        "x86_64" => "x64",
        other => other,
    }
}

fn esp_boot_loader_path(esp: &Path) -> PathBuf {
    let arch = efi_arch_suffix();
    esp.join(format!("EFI/systemd/systemd-boot{arch}.efi"))
}

fn read_nvram(target_image: &str) -> Result<String> {
    crate::ostree_install::read_nvram(target_image)
}

/// The target image's efibootmgr with efivarfs explicitly visible. bootc's
/// own helper only binds `/sys`, and on some hosts efivarfs is a separate
/// mount that must be present for writes.
fn target_efibootmgr_prefix_with_efivars(target_image: &str, bind_efivars: bool) -> Vec<String> {
    let mut argv = crate::ostree_install::target_efibootmgr_prefix(target_image);
    if bind_efivars {
        let at = argv
            .iter()
            .position(|a| a == target_image)
            .unwrap_or(argv.len());
        argv.splice(
            at..at,
            [
                "-v".to_string(),
                "/sys/firmware/efi/efivars:/sys/firmware/efi/efivars".to_string(),
            ],
        );
    }
    argv
}

fn target_efibootmgr_argv(target_image: &str, bind_efivars: bool) -> Vec<String> {
    let mut argv = target_efibootmgr_prefix_with_efivars(target_image, bind_efivars);
    argv.extend([
        "--create".into(),
        "--disk".into(),
        String::new(),
        "--part".into(),
        String::new(),
        "--loader".into(),
        format!("\\EFI\\systemd\\systemd-boot{}.efi", efi_arch_suffix()),
        "--label".into(),
        "Linux Boot Manager".into(),
    ]);
    argv
}

/// Register the installed systemd-boot loader when bootctl skipped writing
/// firmware variables. bootc runs `bootctl install --root <staged root>`;
/// systemd skips `install_variables` whenever `--root` is not `/`, so the
/// ESP payload is installed but no BootXXXX entry exists to select it.
fn register_systemd_boot_entry(target_image: &str, esp: &Path) -> Result<()> {
    let (disk, part) = crate::migration::boot::get_esp_disk_and_part(
        esp.to_str()
            .ok_or_else(|| anyhow!("ESP path is not UTF-8: {}", esp.display()))?,
    )
    .ok_or_else(|| {
        anyhow!(
            "could not determine the disk and partition behind the ESP at {}",
            esp.display()
        )
    })?;
    let mut argv = target_efibootmgr_argv(
        target_image,
        Path::new("/sys/firmware/efi/efivars").exists(),
    );
    let disk_at = argv
        .iter()
        .position(|a| a == "--disk")
        .expect("argv contains --disk")
        + 1;
    let part_at = argv
        .iter()
        .position(|a| a == "--part")
        .expect("argv contains --part")
        + 1;
    argv[disk_at] = disk;
    argv[part_at] = part;
    println!("[nvram] {}", argv.join(" "));
    let status = Command::new(&argv[0])
        .args(&argv[1..])
        .status()
        .context("running the target image's efibootmgr --create")?;
    if !status.success() {
        bail!(
            "efibootmgr --create failed (exit {status}); the systemd-boot loader is on the ESP at {}, but no firmware entry selects it",
            esp_boot_loader_path(esp).display()
        );
    }
    Ok(())
}

// ---- U-Boot file-backed EFI variables (Apple Silicon Aurora) -------------
//
// Aurora's U-Boot does not implement SetVariableRT: efivarfs is mounted
// read-only and `efibootmgr --create` fails with EROFS. U-Boot instead loads
// its variables from `ubootefi.var` on the ESP, so update that file directly
// and preserve its CRC32.

const UBOOTEFI_MAGIC: u64 = 0x0161_5669_6645_6255; // "UbEfiVa\1"
const EFI_GLOBAL_GUID: [u8; 16] = [
    0x61, 0xdf, 0xe4, 0x8b, 0xca, 0x93, 0xd2, 0x11, 0xaa, 0x0d, 0x00, 0xe0, 0x98, 0x03, 0x2b, 0x8c,
];

#[derive(Debug, Clone, PartialEq, Eq)]
struct UBootVar {
    attr: u32,
    time: u64,
    guid: [u8; 16],
    name: String,
    data: Vec<u8>,
}

fn crc32_ieee(data: &[u8]) -> u32 {
    let mut crc = 0xffff_ffffu32;
    for byte in data {
        crc ^= *byte as u32;
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xedb8_8320 & mask);
        }
    }
    !crc
}

fn align8(n: usize) -> usize {
    (n + 7) & !7
}

fn parse_ubootefi_var(bytes: &[u8]) -> Result<Vec<UBootVar>> {
    if bytes.len() < 24 {
        bail!("ubootefi.var is shorter than its 24-byte header");
    }
    let reserved = u64::from_le_bytes(bytes[0..8].try_into().unwrap());
    let magic = u64::from_le_bytes(bytes[8..16].try_into().unwrap());
    let length = u32::from_le_bytes(bytes[16..20].try_into().unwrap()) as usize;
    let crc = u32::from_le_bytes(bytes[20..24].try_into().unwrap());
    if reserved != 0 || magic != UBOOTEFI_MAGIC {
        bail!("ubootefi.var has an unrecognized header");
    }
    if length != bytes.len() {
        bail!(
            "ubootefi.var length field {length} differs from file size {}",
            bytes.len()
        );
    }
    if crc32_ieee(&bytes[24..]) != crc {
        bail!("ubootefi.var CRC32 does not match its contents");
    }
    let mut entries = Vec::new();
    let mut off = 24;
    while off < bytes.len() {
        if off + 32 > bytes.len() {
            bail!("ubootefi.var has a truncated entry at offset {off}");
        }
        let data_len = u32::from_le_bytes(bytes[off..off + 4].try_into().unwrap()) as usize;
        let attr = u32::from_le_bytes(bytes[off + 4..off + 8].try_into().unwrap());
        let time = u64::from_le_bytes(bytes[off + 8..off + 16].try_into().unwrap());
        let mut guid = [0u8; 16];
        guid.copy_from_slice(&bytes[off + 16..off + 32]);
        let mut cur = off + 32;
        let mut units = Vec::new();
        loop {
            if cur + 2 > bytes.len() {
                bail!("ubootefi.var has an unterminated entry name at offset {off}");
            }
            let u = u16::from_le_bytes([bytes[cur], bytes[cur + 1]]);
            cur += 2;
            if u == 0 {
                break;
            }
            units.push(u);
        }
        let name = String::from_utf16(&units)
            .with_context(|| format!("ubootefi.var has an invalid name at offset {off}"))?;
        let name_bytes = units.len() * 2 + 2;
        let total = align8(32 + name_bytes + data_len);
        if off + total > bytes.len() {
            bail!("ubootefi.var entry {name} overruns the file");
        }
        let data = bytes[cur..cur + data_len].to_vec();
        entries.push(UBootVar {
            attr,
            time,
            guid,
            name,
            data,
        });
        off += total;
    }
    Ok(entries)
}

fn serialize_ubootefi_var(entries: &[UBootVar]) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(&0u64.to_le_bytes());
    out.extend_from_slice(&UBOOTEFI_MAGIC.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    for entry in entries {
        out.extend_from_slice(&(entry.data.len() as u32).to_le_bytes());
        out.extend_from_slice(&entry.attr.to_le_bytes());
        out.extend_from_slice(&entry.time.to_le_bytes());
        out.extend_from_slice(&entry.guid);
        for unit in entry.name.encode_utf16() {
            out.extend_from_slice(&unit.to_le_bytes());
        }
        out.extend_from_slice(&0u16.to_le_bytes());
        out.extend_from_slice(&entry.data);
        while out.len() % 8 != 0 {
            out.push(0);
        }
    }
    let length = out.len() as u32;
    let crc = crc32_ieee(&out[24..]);
    out[16..20].copy_from_slice(&length.to_le_bytes());
    out[20..24].copy_from_slice(&crc.to_le_bytes());
    out
}

fn utf16z(text: &str) -> Vec<u8> {
    let mut out = Vec::new();
    for unit in text.encode_utf16() {
        out.extend_from_slice(&unit.to_le_bytes());
    }
    out.extend_from_slice(&[0, 0]);
    out
}

fn load_option_description(data: &[u8]) -> Result<(u32, String)> {
    if data.len() < 6 {
        bail!("EFI load option is truncated");
    }
    let attrs = u32::from_le_bytes(data[0..4].try_into().unwrap());
    let rest = &data[6..];
    let mut end = 0;
    while end + 1 < rest.len() {
        if rest[end] == 0 && rest[end + 1] == 0 {
            break;
        }
        end += 2;
    }
    if end + 1 >= rest.len() {
        bail!("EFI load option description is unterminated");
    }
    let desc = String::from_utf16(
        &rest[..end]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect::<Vec<_>>(),
    )
    .context("EFI load option description is not UTF-16")?;
    Ok((attrs, desc))
}

fn replace_loader_path(data: &[u8], path: &str) -> Result<Vec<u8>> {
    if data.len() < 6 {
        bail!("EFI load option is truncated");
    }
    let attrs = &data[0..4];
    let fplen = u16::from_le_bytes(data[4..6].try_into().unwrap()) as usize;
    let rest = &data[6..];
    let mut desc_end = 0;
    while desc_end + 1 < rest.len() {
        if rest[desc_end] == 0 && rest[desc_end + 1] == 0 {
            break;
        }
        desc_end += 2;
    }
    if desc_end + 1 >= rest.len() {
        bail!("EFI load option description is unterminated");
    }
    let fp_start = desc_end + 2;
    if fp_start + fplen > rest.len() {
        bail!("EFI load option file path overruns its data");
    }
    let fp = &rest[fp_start..fp_start + fplen];
    let mut kept = Vec::new();
    let mut off = 0;
    while off + 4 <= fp.len() {
        let ty = fp[off];
        let sub = fp[off + 1];
        let len = u16::from_le_bytes([fp[off + 2], fp[off + 3]]) as usize;
        if len < 4 || off + len > fp.len() {
            bail!("EFI device path has an invalid node length");
        }
        if ty == 0x7f {
            break;
        }
        if !(ty == 0x04 && sub == 0x04) {
            kept.extend_from_slice(&fp[off..off + len]);
        }
        off += len;
    }
    let path_bytes = utf16z(path);
    let node_len = 4 + path_bytes.len();
    if node_len > u16::MAX as usize {
        bail!("EFI loader path is too long");
    }
    let mut new_fp = kept;
    new_fp.extend_from_slice(&[0x04, 0x04]);
    new_fp.extend_from_slice(&(node_len as u16).to_le_bytes());
    new_fp.extend_from_slice(&path_bytes);
    new_fp.extend_from_slice(&[0x7f, 0xff, 0x04, 0x00]);
    if new_fp.len() > u16::MAX as usize {
        bail!("EFI device path is too long");
    }
    let desc = utf16z("Linux Boot Manager");
    let mut out = Vec::new();
    out.extend_from_slice(attrs);
    out.extend_from_slice(&(new_fp.len() as u16).to_le_bytes());
    out.extend_from_slice(&desc);
    out.extend_from_slice(&new_fp);
    Ok(out)
}

fn ubootefi_boot_order(entries: &[UBootVar]) -> Result<Vec<u16>> {
    let order = entries
        .iter()
        .find(|e| e.name == "BootOrder" && e.guid == EFI_GLOBAL_GUID)
        .ok_or_else(|| anyhow!("ubootefi.var has no BootOrder variable"))?;
    if order.data.len() % 2 != 0 {
        bail!("ubootefi.var BootOrder has an odd length");
    }
    Ok(order
        .data
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .collect())
}

fn ubootefi_loader_path(data: &[u8]) -> Result<String> {
    if data.len() < 6 {
        bail!("EFI load option is truncated");
    }
    let fplen = u16::from_le_bytes(data[4..6].try_into().unwrap()) as usize;
    let rest = &data[6..];
    let mut desc_end = 0;
    while desc_end + 1 < rest.len() {
        if rest[desc_end] == 0 && rest[desc_end + 1] == 0 {
            break;
        }
        desc_end += 2;
    }
    let fp = &rest[desc_end + 2..desc_end + 2 + fplen];
    let mut off = 0;
    while off + 4 <= fp.len() {
        let ty = fp[off];
        let sub = fp[off + 1];
        let len = u16::from_le_bytes([fp[off + 2], fp[off + 3]]) as usize;
        if len < 4 || off + len > fp.len() {
            bail!("EFI device path has an invalid node length");
        }
        if ty == 0x7f {
            break;
        }
        if ty == 0x04 && sub == 0x04 {
            let units: Vec<u16> = fp[off + 4..off + len]
                .chunks_exact(2)
                .map(|c| u16::from_le_bytes([c[0], c[1]]))
                .take_while(|u| *u != 0)
                .collect();
            return Ok(String::from_utf16(&units).context("EFI loader path is not UTF-16")?);
        }
        off += len;
    }
    bail!("EFI load option has no file path node")
}

fn efivarfs_is_writable() -> bool {
    let Ok(mounts) = fs::read_to_string("/proc/mounts") else {
        return false;
    };
    mounts.lines().any(|line| {
        let mut fields = line.split_whitespace();
        let _src = fields.next();
        let target = fields.next();
        let _fstype = fields.next();
        let opts = fields.next().unwrap_or_default();
        target == Some("/sys/firmware/efi/efivars") && opts.split(',').any(|o| o == "rw")
    })
}

fn update_ubootefi_var(esp: &Path) -> Result<String> {
    let path = esp.join("ubootefi.var");
    let bytes = fs::read(&path).with_context(|| format!("reading {}", path.display()))?;
    let mut entries = parse_ubootefi_var(&bytes)?;
    let order = ubootefi_boot_order(&entries)?;
    let first = *order
        .first()
        .ok_or_else(|| anyhow!("ubootefi.var BootOrder is empty"))?;
    let name = format!("Boot{first:04x}");
    let entry = entries
        .iter_mut()
        .find(|e| e.name == name && e.guid == EFI_GLOBAL_GUID)
        .ok_or_else(|| anyhow!("ubootefi.var BootOrder names {name}, which has no variable"))?;
    let loader = format!("\\EFI\\systemd\\systemd-boot{}.efi", efi_arch_suffix());
    let (_, desc) = load_option_description(&entry.data)?;
    entry.data = replace_loader_path(&entry.data, &loader)?;
    println!("[nvram] updating ESP ubootefi.var {name} (was {desc:?}) to load {loader}");
    // Verify the rewritten entry is readable before touching the ESP file.
    let new_bytes = serialize_ubootefi_var(&entries);
    let reparse = parse_ubootefi_var(&new_bytes)?;
    let first_after = *ubootefi_boot_order(&reparse)?
        .first()
        .ok_or_else(|| anyhow!("rewritten ubootefi.var has an empty BootOrder"))?;
    let entry_after = reparse
        .iter()
        .find(|e| e.name == format!("Boot{first_after:04x}") && e.guid == EFI_GLOBAL_GUID)
        .ok_or_else(|| anyhow!("rewritten ubootefi.var lost Boot{first_after:04x}"))?;
    let got = ubootefi_loader_path(&entry_after.data)?;
    if got != loader {
        bail!("rewritten ubootefi.var loader path is {got}, expected {loader}");
    }
    let loader_rel = loader.trim_start_matches('\\').replace('\\', "/");
    if !esp.join(&loader_rel).is_file() {
        bail!(
            "systemd-boot loader path {loader} does not exist on the ESP at {}",
            esp.display()
        );
    }
    let tmp = esp.join("ubootefi.var.tmp");
    fs::write(&tmp, &new_bytes).with_context(|| format!("writing {}", tmp.display()))?;
    fs::File::open(&tmp)?.sync_all()?;
    fs::rename(&tmp, &path).with_context(|| format!("replacing {}", path.display()))?;
    let readback = fs::read(&path)?;
    if readback != new_bytes {
        bail!("ubootefi.var read-back does not match the rewritten bytes");
    }
    Ok(format!("{first:04X}"))
}

fn ensure_systemd_boot_first(target_image: &str, esp: &Path) -> Result<String> {
    if !efivarfs_is_writable() && esp.join("ubootefi.var").is_file() {
        return update_ubootefi_var(esp);
    }
    let mut nvram = read_nvram(target_image)?;
    let find_entry = |nvram: &str| {
        crate::ostree_install::esp_resident::parse_systemd_boot_entry_id(nvram).or_else(|| {
            nvram.lines().find_map(|line| {
                let rest = line.trim().strip_prefix("Boot")?;
                let id = rest.get(..4)?;
                if !id.chars().all(|c| c.is_ascii_hexdigit()) {
                    return None;
                }
                let tail = rest[4..].to_ascii_lowercase();
                (tail.contains(&format!("systemd-boot{}", efi_arch_suffix()))
                    || tail.contains(&format!(
                        "systemd-boot{}",
                        efi_arch_suffix().to_ascii_lowercase()
                    )))
                .then(|| id.to_string())
            })
        })
    };
    if find_entry(&nvram).is_none() {
        register_systemd_boot_entry(target_image, esp)?;
        nvram = read_nvram(target_image)?;
    }
    let entry = find_entry(&nvram).ok_or_else(|| {
        anyhow!(
            "systemd-boot is on the ESP at {} but no firmware Boot entry reaches it after efibootmgr registration",
            esp_boot_loader_path(esp).display()
        )
    })?;
    let order = crate::migration::rollback::parse_boot_order(&nvram).unwrap_or_default();
    let first = order.split(',').next().unwrap_or_default().trim();
    if first.eq_ignore_ascii_case(&entry) {
        return Ok(entry);
    }
    let new_order = crate::migration::rollback::build_new_boot_order(&order, &entry);
    let argv = target_efibootmgr_prefix_with_efivars(
        target_image,
        Path::new("/sys/firmware/efi/efivars").exists(),
    );
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]);
    cmd.args(["--bootorder", &new_order]);
    println!(
        "[nvram] systemd-boot entry Boot{entry} was not first in BootOrder; setting {new_order}"
    );
    run_checked(&mut cmd, "efibootmgr --bootorder")?;
    let after = read_nvram(target_image)?;
    let now = crate::migration::rollback::parse_boot_order(&after).unwrap_or_default();
    if now
        .split(',')
        .next()
        .is_some_and(|id| id.trim().eq_ignore_ascii_case(&entry))
    {
        Ok(entry)
    } else {
        bail!(
            "could not make systemd-boot entry Boot{entry} first in firmware BootOrder \
             (esp {}); refusing to report the boot chain as ready",
            esp.display()
        );
    }
}

fn find_composefs_deployment() -> Result<(String, PathBuf)> {
    let root = Path::new("/state/deploy");
    let entries = fs::read_dir(root)
        .with_context(|| format!("reading {}", root.display()))?
        .filter_map(|e| e.ok())
        .filter(|e| {
            let p = e.path();
            p.is_dir()
                && e.file_name()
                    .to_str()
                    .is_some_and(|n| n.len() == 128 && n.chars().all(|c| c.is_ascii_hexdigit()))
        })
        .collect::<Vec<_>>();
    let names: Vec<String> = entries
        .iter()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    if names.len() != 1 {
        bail!(
            "expected exactly one composefs deployment under /state/deploy after bootc install, found {:?}",
            names
        );
    }
    let id = names[0].clone();
    let dir = PathBuf::from("/state/deploy").join(&id);
    if !dir.join(format!("{id}.origin")).is_file() {
        bail!("composefs deployment {} has no origin file", id);
    }
    Ok((id, dir))
}

fn target_mount_path(target_image: &str) -> Result<PodmanImageMount> {
    PodmanImageMount::new(target_image).context("mounting the cached target image")
}

fn merge_host_etc(state_etc: &Path, target_root: &Path, target_image: &str) -> Result<String> {
    let db = match source_host::detect_host_kind(Path::new("/")) {
        HostKind::Package(db) => db,
        _ => bail!("package→composefs requires a package-managed host"),
    };
    // The state /etc is bootc's pristine copy of the image's /etc. Keep it as
    // the target side before package_etc::merge_etc clears the output tree.
    let tmp = tempfile::tempdir().context("creating an /etc merge scratch directory")?;
    let target_etc = tmp.path().join("target-etc");
    fs::create_dir_all(&target_etc)?;
    crate::xattr::copy_dir_all_with_xattrs(state_etc, &target_etc)
        .context("snapshotting the image's pristine /etc")?;
    let inventory = package_etc::gather_live(db);
    let (plan, _identity) =
        package_etc::merge_etc(Path::new("/etc"), &target_etc, state_etc, &inventory)
            .context("merging the package host's /etc into the composefs deployment")?;
    let supplemented =
        crate::ostree_install::supplement_identity_from_usr_lib(target_root, state_etc)?;
    if supplemented > 0 {
        println!("[etc] supplemented {supplemented} identity DB(s) from the target's /usr/lib");
    }
    let _ = crate::mergetc::prune_dangling_symlinks(state_etc, target_root);
    let _ = target_image;
    print!("{}", package_etc::render_plan(&plan, &inventory));
    let carried = plan
        .classes
        .iter()
        .filter(|(_, class)| !matches!(class, package_etc::PackagePathClass::VendorDefault))
        .count();
    Ok(format!(
        "merged (package host: vendor defaults from the target, user edits kept; {carried} carried path(s))"
    ))
}

fn write_composefs_fstab(state_etc: &Path, home: &HomeLayout) -> Result<()> {
    let source = fs::read_to_string("/etc/fstab").unwrap_or_default();
    let mut out = String::new();
    for line in source.lines() {
        let body = line.trim();
        if body.is_empty() || body.starts_with('#') {
            if !body.is_empty() {
                out.push_str(line);
                out.push('\n');
            }
            continue;
        }
        let mountpoint = body.split_whitespace().nth(1).unwrap_or_default();
        if matches!(
            mountpoint,
            "/" | "/var" | "/boot" | "/boot/efi" | "/home" | "/var/home"
        ) {
            continue;
        }
        out.push_str(line);
        out.push('\n');
    }
    out.push_str(&home.fstab_entry_at("/home"));
    let path = state_etc.join("fstab");
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::write(&path, out).with_context(|| format!("writing {}", path.display()))?;
    Ok(())
}

fn target_ships_docker(target_root: &Path) -> bool {
    ["usr/bin/docker", "usr/sbin/dockerd", "usr/bin/dockerd"]
        .iter()
        .any(|p| target_root.join(p).exists())
}

fn root_store_has_images() -> bool {
    Command::new("podman")
        .args(["images", "--quiet"])
        .output()
        .is_ok_and(|o| o.status.success() && !String::from_utf8_lossy(&o.stdout).trim().is_empty())
}

fn backup_source_boot(esp: &Path) -> Result<(PathBuf, Option<String>)> {
    fs::create_dir_all(STATE_DIR)?;
    let backup_dir = Path::new(STATE_DIR).join(format!("composefs-backup-{}", timestamp()));
    fs::create_dir_all(&backup_dir)?;
    copy_tree_backup(Path::new("/boot"), &backup_dir.join("boot"), true)
        .context("backing up /boot before the composefs install")?;
    for name in ["EFI", "loader"] {
        let src = esp.join(name);
        if src.exists() {
            copy_tree_backup(&src, &backup_dir.join("esp").join(name), false)
                .with_context(|| format!("backing up ESP {name} before the composefs install"))?;
        }
    }
    let ubootefi = esp.join("ubootefi.var");
    if ubootefi.is_file() {
        fs::copy(&ubootefi, backup_dir.join("esp/ubootefi.var"))
            .context("backing up ESP ubootefi.var before the composefs install")?;
    }
    let stage2 = esp.join("m1n1/boot.bin");
    let hash = if stage2.is_file() {
        let digest = sha256_file(&stage2)?;
        let dst = backup_dir.join("m1n1-boot.bin");
        if let Some(parent) = dst.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::copy(&stage2, &dst)?;
        Some(digest)
    } else {
        None
    };
    Ok((backup_dir, hash))
}

/// Put the package host's pre-install boot chain back after a failed install.
fn restore_source_boot(backup_dir: &Path, esp: &Path) -> Result<()> {
    let boot = Path::new("/boot");
    if boot.is_dir() {
        for entry in fs::read_dir(boot)? {
            let entry = entry?;
            let name = entry.file_name();
            if matches!(name.to_string_lossy().as_ref(), "efi" | "lost+found") {
                continue;
            }
            let path = entry.path();
            let meta = fs::symlink_metadata(&path)?;
            if meta.is_dir() && !meta.file_type().is_symlink() {
                fs::remove_dir_all(&path)?;
            } else {
                fs::remove_file(&path)?;
            }
        }
        let saved_boot = backup_dir.join("boot");
        if saved_boot.is_dir() {
            copy_tree_backup(&saved_boot, boot, false)?;
        }
    }
    for name in ["EFI", "loader"] {
        let dst = esp.join(name);
        if dst.exists() {
            if dst.is_dir() {
                fs::remove_dir_all(&dst)?;
            } else {
                fs::remove_file(&dst)?;
            }
        }
        let saved = backup_dir.join("esp").join(name);
        if saved.exists() {
            copy_tree_backup(&saved, &dst, false)?;
        }
    }
    let saved_ubootefi = backup_dir.join("esp/ubootefi.var");
    if saved_ubootefi.is_file() {
        fs::copy(&saved_ubootefi, esp.join("ubootefi.var"))
            .context("restoring ESP ubootefi.var")?;
    }
    let saved_stage2 = backup_dir.join("m1n1-boot.bin");
    let stage2 = esp.join("m1n1/boot.bin");
    if saved_stage2.is_file() {
        if let Some(parent) = stage2.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::copy(&saved_stage2, &stage2)?;
    }
    println!(
        "[restore] restored the pre-install /boot and ESP bootloader from {}",
        backup_dir.display()
    );
    Ok(())
}

struct RestoreGuard {
    backup_dir: PathBuf,
    esp: PathBuf,
    armed: bool,
}

impl RestoreGuard {
    fn new(backup_dir: &Path, esp: PathBuf) -> Self {
        Self {
            backup_dir: backup_dir.to_path_buf(),
            esp,
            armed: true,
        }
    }

    fn disarm(&mut self) {
        self.armed = false;
    }
}

impl Drop for RestoreGuard {
    fn drop(&mut self) {
        if !self.armed {
            return;
        }
        if let Err(e) = restore_source_boot(&self.backup_dir, &self.esp) {
            eprintln!(
                "Warning: could not restore the pre-install boot chain from {}: {e:#}",
                self.backup_dir.display()
            );
        }
    }
}

impl PackageComposefsConfig<'_> {
    /// Run the direct package → composefs migration.
    #[allow(clippy::too_many_lines)]
    pub fn run(&self) -> Result<()> {
        crate::rebase_controller::validate_target_image(self.target_image)?;
        let target_image = self
            .target_image
            .strip_prefix("docker://")
            .unwrap_or(self.target_image);
        if self.dry_run {
            println!("*** DRY RUN MODE — no changes will be made ***");
        }
        let _lock = if self.dry_run {
            None
        } else {
            Some(acquire_lock()?)
        };
        if !Path::new("/sys/firmware/efi").exists() {
            bail!("the package → composefs route requires UEFI firmware (NVRAM boot entries)");
        }
        if which("podman").is_none() {
            bail!("`podman` is required for the package → composefs route and was not found");
        }
        if which("efibootmgr").is_none() {
            println!(
                "Note: this host has no `efibootmgr`; NVRAM checks run the target image's own \
                 `efibootmgr` through podman."
            );
        }
        let target = image_signature::verify_target(self.target_image)?;
        if !self.skip_preflight {
            let caps = crate::cross_base::scan_target_capabilities_with_retries(
                self.target_image,
                "package → composefs capability check",
            );
            match &caps {
                Some(caps) => {
                    if !caps.composefs_capable && !self.force {
                        bail!(
                            "target image {} has no composefs-enabled prepare-root.conf; \
                             it is not a composefs target. Use --force to try anyway.",
                            self.target_image
                        );
                    }
                    if !caps.bootc_present && !self.force {
                        bail!(
                            "target image {} ships no bootc; `bootc install to-existing-root` \
                             runs the target's own bootc. Use --force to try anyway.",
                            self.target_image
                        );
                    }
                    if !caps.systemd_boot_payload && !self.force {
                        bail!(
                            "target image {} ships no systemd-boot EFI payload; the composefs \
                             route installs systemd-boot from the target image. Use --force to try anyway.",
                            self.target_image
                        );
                    }
                }
                None => eprintln!(
                    "Warning: could not scan target image {}; proceeding without the capability check.",
                    self.target_image
                ),
            }
            crate::cross_family::gate_with_caps(
                self.accept_cross_base,
                caps.as_ref(),
                "The /etc merge cannot decide an unknown lineage on this route; pass \
                 --accept-cross-base if the target is another family.",
            )?;
        }
        let cmdline = fs::read_to_string("/proc/cmdline").unwrap_or_default();
        println!(
            "{}",
            step(1, 8, "Preflight: root, ESP and target boot chain")
        );
        let esp = find_esp_or_mount().context("locating the EFI system partition")?;
        let root = live_root_locator()?;
        let root_kargs = root_kargs(&root);
        println!(
            "[root] live root is UUID={} {} fsroot={} (cmdline root= is overridden)",
            root.uuid, root.fstype, root.fsroot
        );
        let kargs = extra_kargs(&cmdline);

        // A previous failed composefs install can leave state that bootc
        // would reuse; refuse early instead of merging into it.
        if Path::new("/state/deploy").is_dir()
            && fs::read_dir("/state/deploy")
                .ok()
                .is_some_and(|mut d| d.next().is_some())
            && !self.force
        {
            bail!(
                "a composefs deployment already exists under /state/deploy; boot it or remove \
                 the partial deployment before retrying (use --force to overwrite)"
            );
        }

        let boot_info = if self.dry_run {
            match target_mount_path(&target.follow) {
                Ok(mount) => match target_boot_info_from_root(&mount.path) {
                    Ok(info) => Some(info),
                    Err(e) => {
                        eprintln!("Warning: could not inspect target boot files: {e:#}");
                        None
                    }
                },
                Err(e) => {
                    eprintln!(
                        "Warning: target image is not cached locally for dry-run inspection ({e:#}); \
                         the real run checks ESP space after pulling."
                    );
                    None
                }
            }
        } else {
            None
        };
        let verity_supported = match probe_fsverity(Path::new(PHYSICAL_ROOT)) {
            Ok(v) => Some(v),
            Err(e) if self.dry_run => {
                eprintln!("Warning: could not probe fs-verity without root: {e:#}");
                None
            }
            Err(e) => return Err(e),
        };
        let need_insecure_repo = verity_supported == Some(false);
        if need_insecure_repo && !self.allow_missing_verity && !self.dry_run {
            bail!(
                "the running kernel does not support fs-verity on the target root filesystem \
                 (FS_IOC_ENABLE_VERITY returns EOPNOTSUPP). bootc 1.17 initializes a strict \
                 composefs repository on btrfs/ext4 and fails before pulling; pass \
                 --allow-missing-verity to install an insecure composefs repository now \
                 (the target kernel still has fs-verity, and the boot entry will carry \
                 composefs.digest=?…)."
            );
        }
        if let Some(info) = &boot_info {
            check_boot_chain_preconditions(
                &esp,
                info,
                &root,
                need_insecure_repo,
                self.allow_missing_verity,
            )?;
        } else if self.dry_run {
            println!(
                "[DRY RUN] Would check ESP free space against the target kernel + initramfs, \
                 the target kernel DT ABI generation against the host Stage 2, and the ESP \
                 m1n1/boot.bin presence."
            );
        }

        if self.dry_run {
            println!("[DRY RUN] Would pull {} with podman.", target.pinned);
            let argv = composefs_install_command(
                target_image,
                PHYSICAL_ROOT,
                &root_kargs,
                &kargs,
                need_insecure_repo || self.allow_missing_verity,
                Path::new("/sys/firmware/efi/efivars").exists(),
            );
            println!("[DRY RUN] Would run: {}", argv.join(" "));
            println!(
                "[DRY RUN] Would merge /etc into /state/deploy/<digest>/etc, carry /var into \
                 /state/os/default/var, keep /home mounted at /home, verify the ESP \
                 systemd-boot loader and NVRAM BootOrder, and keep m1n1/boot.bin unchanged."
            );
            return Ok(());
        }
        if need_insecure_repo && !self.allow_missing_verity {
            bail!("fs-verity is unavailable and --allow-missing-verity was not given");
        }

        let carry_root_containers = root_store_has_images();
        println!("{}", step(2, 8, &format!("Pull: {}", self.target_image)));
        crate::ostree_install::pull_target(&target)?;

        // The real target boot files are available now that the image is
        // pulled. Re-check ESP capacity and the Aurora Stage 2 DT ABI before
        // bootc touches /boot or the ESP.
        let mount = target_mount_path(&target.follow)?;
        let info = target_boot_info_from_root(&mount.path)?;
        let loader = esp_boot_loader_path(Path::new(&esp));
        let loader_in_image = mount.path.join(format!(
            "usr/lib/systemd/boot/efi/systemd-boot{}.efi",
            efi_arch_suffix()
        ));
        if !loader_in_image.is_file() && !self.force {
            bail!(
                "target image {:?} ships no systemd-boot payload at {}; bootc would fail \
                 at the bootloader step after wiping the ESP. Use --force to try anyway.",
                target_image,
                loader_in_image.display()
            );
        }
        check_boot_chain_preconditions(
            &esp,
            &info,
            &root,
            need_insecure_repo,
            self.allow_missing_verity,
        )?;
        let target_root = mount.path.clone();
        let ships_docker = target_ships_docker(&target_root);
        drop(mount);

        println!("{}", step(3, 8, "Back up the old boot chain"));
        let (backup_dir, stage2_before) = backup_source_boot(Path::new(&esp))?;
        let mut restore_guard = RestoreGuard::new(&backup_dir, PathBuf::from(&esp));
        println!(
            "[backup] old /boot, ESP bootloader and Stage 2 saved in {}",
            backup_dir.display()
        );

        if need_insecure_repo || self.allow_missing_verity {
            ensure_insecure_repo(Path::new(PHYSICAL_ROOT))?;
        }

        // Notice: composefs bootchain entries are on the ESP; keep the final
        // command construction after the root override and preflight checks.
        let argv = composefs_install_command(
            target_image,
            PHYSICAL_ROOT,
            &root_kargs,
            &kargs,
            need_insecure_repo || self.allow_missing_verity,
            Path::new("/sys/firmware/efi/efivars").exists(),
        );
        println!(
            "{}",
            step(
                4,
                8,
                "Deploy: bootc install to-existing-root --composefs-backend"
            )
        );
        println!("[deploy] {}", argv.join(" "));
        let status = Command::new(&argv[0])
            .args(&argv[1..])
            .status()
            .context("failed to execute podman")?;
        if !status.success() {
            bail!(
                "bootc install to-existing-root --composefs-backend failed (exit {status}); \
                 the old boot chain is backed up in {}",
                backup_dir.display()
            );
        }

        println!("{}", step(5, 8, "Verify the boot chain and carry data"));
        let (deployment, deploy_dir) = find_composefs_deployment()?;
        let state_etc = deploy_dir.join("etc");
        let shared_var = Path::new("/state/os/default/var");
        let carried_state = shared_var.join("lib/bootc-rebase");
        fs::create_dir_all(&carried_state)?;
        let backup_name = backup_dir
            .file_name()
            .map(|n| n.to_os_string())
            .unwrap_or_else(|| "composefs-backup".into());
        let carried_backup = carried_state.join(backup_name);
        if backup_dir.is_dir() && !carried_backup.exists() {
            copy_tree_backup(&backup_dir, &carried_backup, false)
                .context("copying the pre-install backup into the new /var")?;
        }
        let backup_dir = carried_backup;
        if !state_etc.is_dir() {
            bail!(
                "composefs deployment {} has no /state/deploy/{}/etc",
                deployment,
                deployment
            );
        }

        // Aurora Stage 2: bootc's clean_esp_bootloader_dirs preserves m1n1/
        // and vendorfw/; verify the Stage 2 file boot still uses is intact and
        // restore it from the pre-install backup if anything changed.
        let stage2_path = Path::new(&esp).join("m1n1/boot.bin");
        if let Some(before) = stage2_before.as_deref() {
            let after = stage2_path
                .is_file()
                .then(|| sha256_file(&stage2_path).ok())
                .flatten();
            if after.as_deref() != Some(before) {
                let saved = backup_dir.join("m1n1-boot.bin");
                if saved.is_file() {
                    if let Some(parent) = stage2_path.parent() {
                        fs::create_dir_all(parent)?;
                    }
                    fs::copy(&saved, &stage2_path)
                        .context("restoring m1n1/boot.bin after the install")?;
                    println!("[aurora] restored m1n1/boot.bin from backup");
                } else {
                    bail!(
                        "m1n1/boot.bin changed or disappeared during the install and no backup \
                         exists; the ESP is at {}",
                        esp
                    );
                }
            }
        }

        // Verify systemd-boot loader, BLS entries and firmware BootOrder.
        if !loader.is_file() {
            bail!(
                "bootc install did not write the systemd-boot loader expected at {}",
                loader.display()
            );
        }
        let entries_dir = Path::new(&esp).join("loader/entries");
        let insecure_repo = need_insecure_repo || self.allow_missing_verity;
        let boot_entry = verify_loader_entries(
            Path::new(&esp),
            &entries_dir,
            &root.uuid,
            insecure_repo,
        )?
        .ok_or_else(|| {
            anyhow!(
                "no ESP loader entry under {} names root=UUID={} and a composefs digest with \
                     existing kernel/initrd files; refusing to reboot into an unproven boot chain",
                entries_dir.display(),
                root.uuid
            )
        })?;
        println!("[bootchain] verified systemd-boot loader and entry {boot_entry}");
        let nvram_id = ensure_systemd_boot_first(target_image, Path::new(&esp))?;
        println!("[bootchain] firmware BootOrder starts with systemd-boot entry Boot{nvram_id}");

        println!("{}", step(6, 8, "/etc: merge into the deployment state"));
        // /etc merge, then the composefs fstab: keep /home at /home (the
        // host's user home paths are /home/<user>), drop the old root/boot/var
        // lines that would fight the composefs initramfs and bootc kargs.
        let etc_merge = merge_host_etc(&state_etc, &target_root, target_image)?;
        let mountinfo = fs::read_to_string("/proc/self/mountinfo").unwrap_or_default();
        let fstab = fs::read_to_string("/etc/fstab").unwrap_or_default();
        let home = package_data::detect_home_layout(&mountinfo, &fstab);
        write_composefs_fstab(&state_etc, &home)?;

        println!(
            "{}",
            step(7, 8, "/var: carrying the live tree into the composefs /var")
        );
        // /var carry: bootc already copied the image's /var skeleton into
        // /state/os/default/var. The data stage overlays allowlisted host
        // trees. The temporary deploy root only satisfies the stage helper's
        // /opt and /usr/local link checks; the composefs image owns those
        // paths itself.
        let stage_tmp = tempfile::tempdir().context("creating a data-stage scratch directory")?;
        fs::create_dir_all(stage_tmp.path().join("etc"))?;
        let mut data_report = package_data::stage(
            Path::new("/"),
            shared_var,
            stage_tmp.path(),
            &home,
            ships_docker,
            carry_root_containers,
        )
        .context("carrying package-host data into the composefs /var")?;
        data_report.home.destination = "/home".to_string();
        data_report.home.fstab_entry = home.fstab_entry_at("/home");
        let _ = crate::flatpak_preinstall::keep_preinstalled_apps(shared_var);
        let _ = crate::firstboot_verify::install_verify_probe(&state_etc);
        fs::create_dir_all(shared_var.join("home"))?;

        println!(
            "{}",
            step(8, 8, "Bootloader: finalize the migration report")
        );
        let report = PackageComposefsReport {
            target_image: self.target_image.to_string(),
            deployment: deployment.clone(),
            esp: esp.clone(),
            root_uuid: root.uuid.clone(),
            root_fstype: root.fstype.clone(),
            root_fsroot: root.fsroot.clone(),
            boot_entry,
            insecure_repo,
            backup_dir: backup_dir.display().to_string(),
            m1n1_boot_bin_sha256: stage2_before,
            etc_merge: etc_merge.clone(),
            var_root: shared_var.display().to_string(),
            package_data: Some(data_report),
            bootchain_verified: true,
        };
        let rendered = serde_json::to_string_pretty(&report)?;
        let report_live = Path::new(STATE_DIR).join(REPORT_FILE);
        fs::write(&report_live, &rendered)
            .with_context(|| format!("writing {}", report_live.display()))?;
        fs::write(carried_state.join(REPORT_FILE), &rendered)?;
        println!("Report written to {}", report_live.display());
        restore_guard.disarm();
        println!(
            "Composefs deployment {deployment} staged. Reboot to enter Ohio. The systemd-boot \
             entry is first in BootOrder; the old package system's files remain under /sysroot, \
             and the old boot artifacts are backed up in {}.",
            backup_dir.display()
        );
        Ok(())
    }
}

fn check_boot_chain_preconditions(
    esp: &str,
    info: &TargetBootInfo,
    root: &RootLocator,
    need_insecure_repo: bool,
    allow_missing_verity: bool,
) -> Result<()> {
    let free = crate::preflight::system_info::get_free_space(esp)
        .with_context(|| format!("reading free space on the ESP at {esp}"))?;
    if !esp_fits(free, info) {
        bail!(
            "the ESP at {esp} has only {} MiB free, but the target kernel + initramfs need \
             {} MiB (plus {} MiB headroom); bootc would fill the ESP and the target would not \
             boot. Free space on the ESP or choose a target with a smaller initramfs.",
            free / (1024 * 1024),
            info.boot_set_bytes() / (1024 * 1024),
            RESERVED_BOOT_BYTES / (1024 * 1024)
        );
    }
    let remaining = free - info.boot_set_bytes();
    if remaining < info.boot_set_bytes() {
        eprintln!(
            "Warning: after one target kernel + initramfs the ESP at {esp} has only {} MiB \
             left, less than a second boot set; a future `bootc upgrade` may fail on this ESP.",
            remaining / (1024 * 1024)
        );
    }
    if need_insecure_repo && !allow_missing_verity {
        bail!(
            "the running kernel lacks fs-verity on the root filesystem and --allow-missing-verity \
             was not given; bootc would fail initializing its btrfs composefs repository"
        );
    }
    if host_is_apple() {
        let boot_bin = Path::new(esp).join("m1n1/boot.bin");
        if !boot_bin.is_file() {
            bail!(
                "this Apple Silicon host has no m1n1/boot.bin Stage 2 at {}; Aurora's boot \
                 chain would lose its Stage 2. Refusing before bootc wipes the ESP.",
                boot_bin.display()
            );
        }
        let host_abi = host_dtb_abi(Path::new(PHYSICAL_ROOT));
        let target_abi = info.dtb_abi;
        let compatible = match (host_abi, target_abi) {
            (Some(h), Some(t)) => t <= h,
            _ => true,
        };
        if !compatible {
            bail!(
                "target kernel needs DT ABI generation {}, but this host's Stage 2 boot.bin \
                 carries generation {}; the old Stage 2 cannot boot the new kernel, and the \
                 new system is what refreshes Stage 2. Refusing.",
                target_abi.unwrap_or_default(),
                host_abi.unwrap_or_default()
            );
        }
        match (host_abi, target_abi) {
            (Some(h), Some(t)) => println!(
                "[aurora] host Stage 2 DT ABI generation {h} can boot target kernel generation {t}"
            ),
            _ => eprintln!(
                "Warning: DT ABI generation missing on the host or target; relying on the \
                 existing Stage 2 boot.bin (kept on the ESP)."
            ),
        }
    }
    let _ = root;
    Ok(())
}

fn step(n: u8, total: u8, title: &str) -> String {
    format!("=== Step {n}/{total} · {title} ===")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn root_kargs_override_stale_cmdline_root_and_keep_btrfs_subvolume() {
        let loc = RootLocator {
            uuid: "fd6941c5-5bda-4f5b-a7be-1aeb319861c8".into(),
            fstype: "btrfs".into(),
            fsroot: "/root".into(),
        };
        let got = root_kargs(&loc);
        assert_eq!(got.delete, ["root", "rootflags"]);
        assert_eq!(
            got.add,
            [
                "root=UUID=fd6941c5-5bda-4f5b-a7be-1aeb319861c8",
                "rootflags=subvol=root"
            ]
        );
        let extra = extra_kargs(
            "BOOT_IMAGE=/vmlinuz quiet root=UUID=30e823f5-abf1-4b2e-b552-78200ade1230 rootflags=subvol=root console=tty0",
        );
        assert!(!extra.iter().any(|k| k.starts_with("root=")));
        assert!(!extra.iter().any(|k| k.starts_with("rootflags=")));
        assert!(extra.iter().any(|k| k == "console=tty0"));
    }

    #[test]
    fn install_command_requests_composefs_systemd_and_efivars() {
        let root = RootKargs {
            delete: vec!["root".into(), "rootflags".into()],
            add: vec!["root=UUID=abc".into(), "rootflags=subvol=root".into()],
        };
        let argv = composefs_install_command(
            "ghcr.io/tuna-os/ohio:aurora-experimental",
            "/",
            &root,
            &["console=tty0".into()],
            true,
            true,
        );
        let joined = argv.join(" ");
        assert!(joined.contains("--composefs-backend"));
        assert!(joined.contains("--bootloader systemd"));
        assert!(joined.contains("--allow-missing-verity"));
        assert!(joined.contains("--karg-delete root --karg-delete rootflags"));
        assert!(
            joined
                .contains("--karg root=UUID=abc --karg rootflags=subvol=root --karg console=tty0")
        );
        assert!(joined.contains("/sys/firmware/efi/efivars:/sys/firmware/efi/efivars"));
    }

    #[test]
    fn esp_capacity_table_uses_the_real_boot_set() {
        let info = TargetBootInfo {
            kernel_bytes: 38_000_000,
            initrd_bytes: 185_000_000,
            dtb_abi: Some(1),
        };
        assert!(esp_fits(251 * 1024 * 1024, &info));
        assert!(!esp_fits(200 * 1024 * 1024, &info));
        assert!(!esp_fits(info.boot_set_bytes(), &info));
    }

    #[test]
    fn boot_entry_requires_both_root_uuid_and_composefs_digest() {
        let opts = "root=UUID=fd69 rootflags=subvol=root rw composefs.digest=v1-sha512-12:abcd";
        assert!(boot_entry_has_composefs_root(opts, "fd69", false));
        assert!(boot_entry_has_composefs_root(
            "root=UUID=fd69 composefs=?abcd",
            "fd69",
            true
        ));
        assert!(boot_entry_has_composefs_root(
            "root=UUID=fd69 composefs=?abcd",
            "fd69",
            false
        ));
        assert!(!boot_entry_has_composefs_root(
            "root=UUID=30e8 composefs.digest=?abcd",
            "fd69",
            true
        ));
        assert!(!boot_entry_has_composefs_root(
            "root=UUID=fd69 rw",
            "fd69",
            false
        ));
    }

    #[test]
    fn loader_entry_verification_requires_existing_kernel_and_initrd() {
        let tmp = tempfile::tempdir().unwrap();
        let esp = tmp.path();
        fs::create_dir_all(esp.join("loader/entries")).unwrap();
        fs::create_dir_all(esp.join("EFI/Linux/bootc_composefs-abc")).unwrap();
        fs::write(
            esp.join("loader/entries/ohio.conf"),
            "title Ohio\nlinux /EFI/Linux/bootc_composefs-abc/vmlinuz\ninitrd /EFI/Linux/bootc_composefs-abc/initrd\noptions root=UUID=fd69 rw composefs.digest=v1-sha512-12:abcd\n",
        )
        .unwrap();
        assert_eq!(
            verify_loader_entries(esp, &esp.join("loader/entries"), "fd69", false).unwrap(),
            None,
            "entry must not pass before its kernel and initrd exist"
        );
        fs::write(esp.join("EFI/Linux/bootc_composefs-abc/vmlinuz"), b"k").unwrap();
        fs::write(esp.join("EFI/Linux/bootc_composefs-abc/initrd"), b"i").unwrap();
        assert_eq!(
            verify_loader_entries(esp, &esp.join("loader/entries"), "fd69", false)
                .unwrap()
                .as_deref(),
            Some("ohio.conf")
        );
    }

    #[test]
    fn dtb_abi_comparison_allows_same_or_newer_host_stage2_only() {
        assert!(dtb_abi_compatible(Some(1), Some(1)));
        assert!(!dtb_abi_compatible(Some(1), Some(2)));
        assert!(dtb_abi_compatible(Some(2), Some(1)));
        assert!(dtb_abi_compatible(None, Some(2)));
    }

    #[test]
    fn ubootefi_var_round_trips_and_rewrites_the_loader_path() {
        let boot_data = {
            // Boot0003-like load option: HD node + old file path node + end.
            let mut d = Vec::new();
            d.extend_from_slice(&1u32.to_le_bytes());
            let hd = hex_bytes(
                "04012a00040000007642bf020000000000f40100000000002d3ea747d06b7748adbf4477a3fa85460202",
            );
            let old_path = utf16z("\\EFI\\fedora\\shimaa64.efi");
            let mut fp = hd.clone();
            fp.extend_from_slice(&[0x04, 0x04]);
            fp.extend_from_slice(&((4 + old_path.len()) as u16).to_le_bytes());
            fp.extend_from_slice(&old_path);
            fp.extend_from_slice(&[0x7f, 0xff, 0x04, 0x00]);
            d.extend_from_slice(&(fp.len() as u16).to_le_bytes());
            d.extend_from_slice(&utf16z("Fedora"));
            d.extend_from_slice(&fp);
            d
        };
        let entries = vec![
            UBootVar {
                attr: 7,
                time: 0,
                guid: EFI_GLOBAL_GUID,
                name: "BootOrder".into(),
                data: vec![3, 0, 0, 0, 1, 0, 2, 0],
            },
            UBootVar {
                attr: 7,
                time: 0,
                guid: EFI_GLOBAL_GUID,
                name: "Boot0003".into(),
                data: boot_data,
            },
        ];
        let bytes = serialize_ubootefi_var(&entries);
        let parsed = parse_ubootefi_var(&bytes).unwrap();
        assert_eq!(parsed, entries);
        let rewritten =
            replace_loader_path(&parsed[1].data, "\\EFI\\systemd\\systemd-bootaa64.efi").unwrap();
        assert_eq!(
            ubootefi_loader_path(&rewritten).unwrap(),
            "\\EFI\\systemd\\systemd-bootaa64.efi"
        );
        let (attrs, desc) = load_option_description(&rewritten).unwrap();
        assert_eq!(attrs, 1);
        assert_eq!(desc, "Linux Boot Manager");
        // The ESP hard-drive node must be preserved.
        let hd = hex_bytes(
            "04012a00040000007642bf020000000000f40100000000002d3ea747d06b7748adbf4477a3fa85460202",
        );
        assert!(rewritten.windows(hd.len()).any(|w| w == hd));
    }

    fn hex_bytes(text: &str) -> Vec<u8> {
        (0..text.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
            .collect()
    }

    #[test]
    fn registration_command_targets_the_arch_loader_with_efivars() {
        let argv = target_efibootmgr_argv("ghcr.io/tuna-os/ohio:aurora-experimental", true);
        let joined = argv.join(" ");
        assert!(joined.contains("efibootmgr --create --disk"));
        assert!(
            joined.contains(&format!(
                "\\EFI\\systemd\\systemd-boot{}.efi",
                efi_arch_suffix()
            )),
            "{joined}"
        );
        assert!(joined.contains("/sys/firmware/efi/efivars:/sys/firmware/efi/efivars"));
        assert_eq!(argv.last().map(String::as_str), Some("Linux Boot Manager"));
    }

    #[test]
    fn insecure_repo_metadata_is_bootc_compatible_and_unveritied() {
        let tmp = tempfile::tempdir().unwrap();
        ensure_insecure_repo(tmp.path()).unwrap();
        let path = tmp.path().join("composefs/meta.json");
        let text = fs::read_to_string(&path).unwrap();
        assert!(text.contains("\"algorithm\": \"fsverity-sha512-12\""));
        assert!(text.contains("\"erofs_formats\""));
        let meta = composefs::repository::RepoMetadata::from_json(text.as_bytes()).unwrap();
        assert_eq!(meta.algorithm.to_string(), "fsverity-sha512-12");
        // The metadata file has no fs-verity xattr; on this host enabling it
        // is unsupported, and the insecure layout is what bootc opens.
        let f = fs::File::open(&path).unwrap();
        let measured =
            composefs::fsverity::measure_verity_opt::<composefs::fsverity::Sha512HashValue>(&f);
        assert!(matches!(measured, Ok(None) | Err(_)));
    }
}
