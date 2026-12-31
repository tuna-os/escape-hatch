//! Initrd reconstruction for Phase 5: the dracut include trees that carry
//! the ComposeFS loopback and dedicated-`/var` mount units into the initramfs,
//! and the rebuild itself.
//!
//! Split out of `migration::mod` (#178) so `boot.rs` makes one reconstruction
//! request instead of assembling dracut invocations inline.
//!
//! Unit *rendering* is separated from the rebuild that consumes it, so the
//! text of each unit — and in particular its mount options and its ordering
//! around `bootc-root-setup.service` — is testable without invoking dracut.
//! That matters more here than the line count: a wrong mount option in one of
//! these units produced a system that migrated, booted, and could then never
//! take an update (see `prepare_composefs_loopback_include`).

use anyhow::{Context, Result, anyhow};
use std::collections::VecDeque;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::process::Command;

use crate::preflight::system_info::get_free_space;
use crate::registry::extract_kernel_modules_via_registry;

use super::boot::copy_kernel_modules_from_mount;
use super::var_layout;

/// Detect whether LVM volumes are active on the running system.
fn detect_lvm() -> bool {
    match fs::read_dir("/dev/mapper") {
        Ok(entries) => entries
            .filter_map(|e| e.ok())
            .any(|e| e.file_name().to_string_lossy() != "control"),
        Err(_) => false,
    }
}

/// Build a scratch tree (for `dracut --include`) carrying the systemd units that
/// loop-mount the composefs ext4 store at /sysroot/composefs inside the initrd,
/// ordered after sysroot.mount and before bootc-root-setup.service. Returns the
/// tempdir guard; its contents are copied into the initrd by dracut.
///
/// Mounted **rw** even though the initrd itself only reads the EROFS image:
/// this mount is established under /sysroot, and /sysroot *becomes* / at
/// switch-root, so it survives into the running system. The runtime unit that
/// [`deploy::write_runtime_composefs_loopback_mount`] installs cannot correct
/// it — systemd treats an already-mounted target as active and never issues a
/// second mount — so whatever options are chosen here are the options the
/// booted system keeps. With `ro`, day-2 updates fail against the store:
///
/// ```text
/// error: Upgrading composefs: Performing Upgrade Operation: Pulling composefs
/// repository: Pulling image into composefs repository: Repository is not
/// writable: read-only file system
/// ```
///
/// i.e. the migration produces a system that can never update. `rw` is also
/// the more correct choice for an ext4 image on its own terms: recovering an
/// unclean journal requires a writable mount.
fn prepare_composefs_loopback_include() -> Result<tempfile::TempDir> {
    let tmp = tempfile::Builder::new()
        .prefix("bootc-cfsloop-")
        .tempdir_in("/var/tmp")
        .context("failed to create scratch dir for composefs loopback unit")?;
    let unit_dir = tmp.path().join("etc/systemd/system");
    fs::create_dir_all(&unit_dir)?;
    fs::write(
        unit_dir.join("sysroot-composefs.mount"),
        "[Unit]\n\
         Description=ComposeFS Loopback Mount\n\
         After=sysroot.mount\n\
         Before=initrd-root-fs.target bootc-root-setup.service\n\
         DefaultDependencies=no\n\
         \n\
         [Mount]\n\
         What=/sysroot/composefs-loopback.ext4\n\
         Where=/sysroot/composefs\n\
         Type=ext4\n\
         Options=loop,rw\n\
         \n\
         [Install]\n\
         WantedBy=initrd-root-fs.target\n",
    )?;
    // Enable the mount unit and make bootc-root-setup require + order after it.
    let wants_dir = unit_dir.join("initrd-root-fs.target.wants");
    fs::create_dir_all(&wants_dir)?;
    std::os::unix::fs::symlink(
        "../sysroot-composefs.mount",
        wants_dir.join("sysroot-composefs.mount"),
    )
    .context("failed to enable sysroot-composefs.mount")?;
    let dropin_dir = unit_dir.join("bootc-root-setup.service.d");
    fs::create_dir_all(&dropin_dir)?;
    fs::write(
        dropin_dir.join("RequiresLoopback.conf"),
        "[Unit]\nRequires=sysroot-composefs.mount\nAfter=sysroot-composefs.mount\n",
    )?;
    Ok(tmp)
}

/// Build a scratch tree (for `dracut --include`) carrying a systemd mount unit
/// that mounts the dedicated `/var` volume at the composefs stateroot var path
/// (`/sysroot/state/os/default/var`) inside the initrd, ordered after
/// sysroot.mount and before bootc-root-setup.service.
///
/// bootc-root-setup bind-mounts that path onto the deployment's `/var`, so
/// overmounting it with the real `/var` volume here makes the user's data appear
/// at `/var` — working around bootc composefs ignoring the `/var` fstab entry on
/// systems with a dedicated `/var` partition/LV (see [`detect_separate_var`]).
/// `uuid`/`fstype` identify the volume and `options` retains a direct Btrfs
/// subvolume selection when needed. The LV is activated via the
/// `rd.lvm.lv=<vg>/<lv>` karg emitted by `get_kernel_options`.
fn prepare_stateroot_var_include(var: &var_layout::VarMount) -> Result<tempfile::TempDir> {
    let tmp = tempfile::Builder::new()
        .prefix("bootc-statevar-")
        .tempdir_in("/var/tmp")
        .context("failed to create scratch dir for stateroot var unit")?;
    let unit_dir = tmp.path().join("etc/systemd/system");
    fs::create_dir_all(&unit_dir)?;
    // Mount path /sysroot/state/os/default/var → unit sysroot-state-os-default-var.mount
    let unit_name = "sysroot-state-os-default-var.mount";
    fs::write(
        unit_dir.join(unit_name),
        format!(
            "[Unit]\n\
             Description=Dedicated /var volume (composefs stateroot)\n\
             After=sysroot.mount\n\
             Before=initrd-root-fs.target bootc-root-setup.service\n\
             DefaultDependencies=no\n\
             \n\
             [Mount]\n\
             What=/dev/disk/by-uuid/{uuid}\n\
             Where=/sysroot/state/os/default/var\n\
             Type={fstype}\n\
             Options={options}\n\
             \n\
             [Install]\n\
             WantedBy=initrd-root-fs.target\n",
            uuid = var.uuid,
            fstype = var.fstype,
            options = var.options,
        ),
    )?;
    let wants_dir = unit_dir.join("initrd-root-fs.target.wants");
    fs::create_dir_all(&wants_dir)?;
    std::os::unix::fs::symlink(format!("../{unit_name}"), wants_dir.join(unit_name))
        .context("failed to enable sysroot-state-os-default-var.mount")?;
    let dropin_dir = unit_dir.join("bootc-root-setup.service.d");
    fs::create_dir_all(&dropin_dir)?;
    fs::write(
        dropin_dir.join("RequiresStaterootVar.conf"),
        format!("[Unit]\nRequires={unit_name}\nAfter={unit_name}\n"),
    )?;
    Ok(tmp)
}

/// Build a scratch tree (for `dracut --include`) carrying emergency diagnostic
/// hooks that dump initrd journal and status to the serial console on failure.
///
/// When an initrd unit fails (e.g. sysroot.mount or bootc-root-setup), systemd
/// transitions to emergency.target / rescue.target and dracut invokes emergency
/// hooks. Without this hook, the system drops into an interactive emergency
/// shell that waits silently on stdin until the harness SSH wait times out.
/// This hook dumps `systemctl status sysroot.mount`, failed units, and `journalctl -b`
/// to `/dev/console` so the exact failure reason appears in serial logs.
fn prepare_emergency_diagnostic_include() -> Result<tempfile::TempDir> {
    let tmp = tempfile::Builder::new()
        .prefix("bootc-emergency-")
        .tempdir_in("/var/tmp")
        .context("failed to create scratch dir for emergency diagnostic include")?;
    let unit_dir = tmp.path().join("etc/systemd/system");
    fs::create_dir_all(&unit_dir)?;
    let dump_service = "[Unit]\n\
         Description=Emergency Console Diagnostic Dump\n\
         DefaultDependencies=no\n\
         Before=emergency.service rescue.service dracut-emergency.service\n\
         \n\
         [Service]\n\
         Type=oneshot\n\
         ExecStart=-/bin/sh -c 'echo \"=== EMERGENCY CONSOLE DIAGNOSTIC DUMP ===\" > /dev/console; systemctl status sysroot.mount --no-pager > /dev/console 2>&1 || true; systemctl --failed --no-pager > /dev/console 2>&1 || true; journalctl -b --no-pager | tail -100 > /dev/console 2>&1 || true'\n\
         StandardOutput=journal+console\n\
         StandardError=journal+console\n\
         \n\
         [Install]\n\
         WantedBy=emergency.target rescue.target\n";
    fs::write(unit_dir.join("emergency-dump.service"), dump_service)?;

    let em_wants = unit_dir.join("emergency.target.wants");
    fs::create_dir_all(&em_wants)?;
    std::os::unix::fs::symlink(
        "../emergency-dump.service",
        em_wants.join("emergency-dump.service"),
    )
    .context("failed to link emergency-dump.service to emergency.target.wants")?;

    let rescue_wants = unit_dir.join("rescue.target.wants");
    fs::create_dir_all(&rescue_wants)?;
    std::os::unix::fs::symlink(
        "../emergency-dump.service",
        rescue_wants.join("emergency-dump.service"),
    )
    .context("failed to link emergency-dump.service to rescue.target.wants")?;

    // Also install dracut emergency hook script for dracut-native emergency mode
    let dracut_hook_dir = tmp.path().join("usr/lib/dracut/hooks/emergency");
    fs::create_dir_all(&dracut_hook_dir)?;
    let hook_script = "#!/bin/sh\n\
echo \"=== DRACUT EMERGENCY HOOK DIAGNOSTIC DUMP ===\" > /dev/console\n\
systemctl status sysroot.mount --no-pager > /dev/console 2>&1 || true\n\
systemctl --failed --no-pager > /dev/console 2>&1 || true\n\
journalctl -b --no-pager | tail -100 > /dev/console 2>&1 || true\n";
    let hook_file = dracut_hook_dir.join("99-emergency-dump.sh");
    fs::write(&hook_file, hook_script)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&hook_file, fs::Permissions::from_mode(0o755));
    }

    Ok(tmp)
}

/// Whether a failed rebuild must stop the migration.
///
/// The stock target initrd already assembles dm/crypt roots, so a failed
/// rebuild that only *adds* LVM/DM/crypt modules leaves an initrd that most
/// likely still boots: warn and continue. A root with the ext4 loopback store
/// (XFS and btrfs) is different. The stock initrd does not mount the store,
/// and has no xfs driver, so the system drops to the emergency shell on the
/// first boot. Making that entry the default is worse than stopping, so the
/// migration stops before Phase 5 writes the composefs boot entry or
/// `loader.conf`.
fn rebuild_failure_is_fatal(needs_loopback: bool) -> bool {
    needs_loopback
}

/// Rebuild the staged initrd with LVM/DM/crypt and XFS support, using the
/// host's dracut and the target's kernel modules from the composefs overlay
/// mount.
///
/// A failure is an error when the stock initrd cannot mount the root (see
/// [`rebuild_failure_is_fatal`]), and a warning otherwise.
pub(crate) fn rebuild_initrd_with_lvm_if_needed(
    kver: &str,
    mount_path: &Path,
    target_image: &str,
    initrd_dst: &Path,
) -> Result<()> {
    let needs_xfs = Path::new("/sysroot/composefs-loopback.ext4").exists();
    let size_before = fs::metadata(initrd_dst).ok().map(|m| m.len());
    let result = rebuild_initrd(kver, mount_path, target_image, initrd_dst, needs_xfs);
    if result.is_err() {
        report_rebuild_space(initrd_dst, size_before);
    }
    match result {
        Ok(()) => Ok(()),
        Err(e) if rebuild_failure_is_fatal(needs_xfs) => Err(fatal_rebuild_error(e, initrd_dst)),
        Err(e) => {
            eprintln!(
                "[phase5] Warning: {e:#}. The composefs initrd is left as the target ships it; \
                 if the composefs entry does not boot, select the OSTree fallback and run the \
                 migration again."
            );
            Ok(())
        }
    }
}

fn rebuild_initrd(
    kver: &str,
    mount_path: &Path,
    target_image: &str,
    initrd_dst: &Path,
    needs_xfs: bool,
) -> Result<()> {
    // LUKS roots appear as device-mapper nodes (detect_lvm), and XFS roots get
    // an ext4 loopback for the verity store. The stock Dakota initrd already
    // handles dm/crypt and composefs; for XFS it just lacks the xfs driver.
    let needs_dm = detect_lvm();
    // A dedicated /var volume needs a mount unit injected so bootc's composefs
    // boot exposes its data at /var (see prepare_stateroot_var_include).
    let separate_var = var_layout::detect_separate_var()?;
    // A dedicated /var no longer requires an initrd rebuild on its own: its
    // rd.systemd.mount-extra BLS argument is interpreted by the image-provided
    // systemd-fstab-generator. If another reason does require a rebuild, retain
    // the injected unit as a redundant compatibility path.
    if !needs_dm && !needs_xfs {
        return Ok(());
    }
    let mut features: Vec<&str> = Vec::new();
    if needs_dm {
        features.push("LVM/DM/crypt");
    }
    if needs_xfs {
        features.push("loopback store");
    }
    if separate_var.is_some() {
        features.push("dedicated /var");
    }
    let label = features.join(" + ");
    println!("[phase5] Rebuilding composefs initrd with {label} support...");
    if let Some(ref var) = separate_var {
        println!(
            "[phase5] dedicated /var detected ({}, UUID={}, options={}) — will mount it at the composefs stateroot var path",
            var.fstype, var.uuid, var.options
        );
    }

    // Source the target's kernel modules from the sealed composefs overlay mount
    // (real bytes, no network), falling back to registry streaming if they're
    // absent. `_modules_tmp` holds the writable copy alive until the rebuild ends
    // (depmod must write modules.dep.bin, so the read-only mount can't be used
    // directly).
    let (_modules_tmp, modules_src) = match copy_kernel_modules_from_mount(mount_path, kver) {
        Ok(pair) => pair,
        Err(e) => {
            eprintln!("[phase5] kernel modules not available from mount ({e:#}); using registry");
            extract_kernel_modules_via_registry(target_image, kver)
                .context("failed to obtain target kernel modules for initrd rebuild")?
        }
    };

    // The target image ships no dracut binary — only its dracut *modules* — so we
    // run the *source* system's dracut, which carries the same 50ostree/51bootc
    // dracut modules. `--rebuild` then re-runs the target initrd's stored build
    // configuration (preserving the composefs root assembly, crypt, and dm
    // modules) and only ADDS the missing xfs driver (plus dm/crypt/lvm as
    // belt-and-suspenders for the LUKS root).
    //
    // The catch: dracut resolves the kernel module index from the standard
    // /lib/modules/<kver> path and ignores --kmoddir for it. On the source —
    // whose running kernel differs from the target's <kver> — that path is empty,
    // so every driver (erofs, overlay, dm, crypt, xfs) silently drops out and the
    // initrd is unbootable. We fix that by making /lib/modules/<kver> resolve to
    // the target's modules: a staging dir whose <kver> entry symlinks to the
    // mounted target modules is bind-mounted over /usr/lib/modules (= /lib/
    // modules) for the rebuild, then unmounted.
    let dracut_path = ["/usr/bin/dracut", "/usr/sbin/dracut", "dracut"]
        .iter()
        .find(|&&p| Path::new(p).exists())
        .copied()
        .ok_or_else(|| anyhow!("dracut not found on source; cannot rebuild initrd for {label}"))?;

    let modules_root = PathBuf::from("/usr/lib/modules");
    let staging = PathBuf::from("/var/tmp").join(format!("bootc-kmod-root-{}", std::process::id()));
    // staging/<kver> -> <mount>/usr/lib/modules/<kver>. The link target is an
    // absolute path *outside* /usr/lib/modules, so it stays valid after we bind
    // staging over /usr/lib/modules (no self-referential loop).
    let staged_kver = staging.join(kver);

    // For XFS roots the composefs verity store lives in an ext4 loopback file on
    // the XFS root. The initrd must loop-mount it at /sysroot/composefs after the
    // root mounts but before bootc assembles composefs, otherwise bootc-root-setup
    // fails with "Opening ref 'images/<hash>': No such file or directory". Inject
    // a systemd mount unit (+ ordering drop-in) via dracut --include; the ext4 and
    // loop drivers added below let the initrd actually mount it.
    let loop_include = if needs_xfs {
        Some(prepare_composefs_loopback_include()?)
    } else {
        None
    };
    let var_include = match separate_var {
        Some(ref var) => Some(prepare_stateroot_var_include(var)?),
        None => None,
    };
    // Test diagnostics only: `--debug-boot` (the same gate as the debug
    // kernel arguments in kernel_options.rs). A user's initrd gets no extra
    // units.
    let emergency_include = if super::kernel_options::debug_boot() {
        prepare_emergency_diagnostic_include().ok()
    } else {
        None
    };

    // Kept until dracut ends, like the include trees above.
    let confdir = prepare_dracut_confdir(
        Path::new("/etc/dracut.conf.d"),
        Path::new("/usr/lib/dracut/dracut.conf.d"),
    )?;

    let mut bound = false;
    let run_rebuild = |bound: &mut bool| -> Result<()> {
        if staging.exists() {
            let _ = fs::remove_dir_all(&staging);
        }
        fs::create_dir_all(&staging)
            .with_context(|| format!("create kmod staging dir {}", staging.display()))?;
        std::os::unix::fs::symlink(&modules_src, &staged_kver).with_context(|| {
            format!(
                "symlink {} -> {}",
                staged_kver.display(),
                modules_src.display()
            )
        })?;

        let st = Command::new("mount")
            .arg("--bind")
            .arg(&staging)
            .arg(&modules_root)
            .status()
            .with_context(|| {
                format!("bind {} over {}", staging.display(), modules_root.display())
            })?;
        if !st.success() {
            return Err(anyhow!(
                "failed to bind kmod staging over {}",
                modules_root.display()
            ));
        }
        *bound = true;

        // /lib/modules/<kver> now resolves to the target modules (valid
        // modules.dep.bin); `--rebuild` preserves composefs and adds xfs.
        //
        // CRITICAL: the bootc dracut module has check() { return 255; } which
        // means `dracut --rebuild` will NOT include it unless we explicitly ask.
        // Without bootc-root-setup.service in the initrd, the composefs EROFS
        // image is never assembled and systemd tries to switch-root to the raw
        // /sysroot partition — which fails with "os-release file is missing".
        let mut cmd = Command::new(dracut_path);
        cmd.arg("--rebuild")
            .arg(initrd_dst)
            .arg("--kver")
            .arg(kver)
            .arg("--force")
            .arg("--add")
            .arg("bootc");
        if let Some(ref dir) = confdir {
            cmd.arg("--confdir").arg(dir.path());
        }
        if needs_dm {
            cmd.arg("--add").arg("lvm dm crypt");
        }
        if needs_xfs {
            cmd.arg("--add-drivers").arg("xfs ext4 loop");
            if let Some(ref inc) = loop_include {
                cmd.arg("--include").arg(inc.path()).arg("/");
            }
        }
        if let Some(ref inc) = var_include {
            // Ensure xfs/ext4 are present even when there's no composefs loopback
            // (the dedicated /var may be the only reason we rebuild).
            cmd.arg("--add-drivers").arg("xfs ext4");
            cmd.arg("--include").arg(inc.path()).arg("/");
        }
        if let Some(ref inc) = emergency_include {
            cmd.arg("--include").arg(inc.path()).arg("/");
        }
        run_dracut(&mut cmd)
    };

    let result = run_rebuild(&mut bound);

    // Restore the source's /usr/lib/modules and drop the staging dir, regardless
    // of the dracut outcome.
    if bound
        && let Ok(s) = Command::new("umount")
            .arg("--lazy")
            .arg(&modules_root)
            .status()
        && !s.success()
    {
        eprintln!(
            "[phase5] Warning: failed to unmount kmod staging from {}",
            modules_root.display()
        );
    }
    let _ = fs::remove_dir_all(&staging);

    result
        .with_context(|| format!("failed to rebuild the composefs initrd with {label} support"))?;
    println!(
        "[phase5] {label} initrd rebuilt and staged at {}.",
        initrd_dst.display()
    );
    Ok(())
}

/// Run dracut with its stderr read line by line: each line goes to our
/// stderr unchanged, except a microcode directory `cat` complaint, which
/// becomes one explained note ([`microcode_dir_skipped`]). The error of a
/// failed run quotes the lines that say why ([`DracutStderr`]).
fn run_dracut(cmd: &mut Command) -> Result<()> {
    use std::io::{BufRead, BufReader};
    let mut child = cmd
        .stderr(std::process::Stdio::piped())
        .spawn()
        .context("failed to run dracut --rebuild")?;
    let mut kept = DracutStderr::default();
    if let Some(stderr) = child.stderr.take() {
        for line in BufReader::new(stderr).lines() {
            let line = line.context("failed to read dracut's output")?;
            match microcode_dir_skipped(&line) {
                Some(dir) => println!(
                    "[phase5] early microcode: dracut left out the directory {dir}. It holds \
                     microcode for CPUs with known caveats, which is not loaded by default. \
                     The other microcode files are in the initrd."
                ),
                None => {
                    eprintln!("{line}");
                    kept.push(&line);
                }
            }
        }
    }
    let status = child
        .wait()
        .context("failed to wait for dracut --rebuild")?;
    if !status.success() {
        return Err(anyhow!("dracut failed ({status}): {}", kept.summary()));
    }
    Ok(())
}

/// The directory named by dracut's early-microcode step when it fails on one.
///
/// dracut builds the early microcode archive by running `cat` on every entry
/// of `<firmware>/intel-ucode/` and `amd-ucode/`. linux-firmware ships a
/// subdirectory there (`intel-ucode-with-caveats`), and `cat` then prints
/// `cat: …: Is a directory`. The archive is complete without it, so the
/// line is not an error of the rebuild (seen on the himachal migration,
/// Utah -> Ohio, 2026-12-04).
fn microcode_dir_skipped(line: &str) -> Option<&str> {
    let path = line
        .strip_prefix("cat: ")?
        .strip_suffix(": Is a directory")?;
    ["/intel-ucode/", "/amd-ucode/"]
        .iter()
        .any(|d| path.contains(d))
        .then_some(path)
}

/// Whether a line of dracut's stderr names a reason for a failure.
fn is_dracut_cause(line: &str) -> bool {
    [
        "dracut[F]",
        "dracut[E]",
        "FATAL",
        "ERROR:",
        "No space left on device",
    ]
    .iter()
    .any(|mark| line.contains(mark))
}

/// The part of dracut's stderr that a failure quotes. The summary is one line
/// below 1200 characters, because the E2E triage step cuts each annotation at
/// 1500.
#[derive(Default)]
struct DracutStderr {
    /// The last lines, for a failure that names no cause.
    tail: VecDeque<String>,
    /// The last lines that name a cause, however much output follows them.
    causes: VecDeque<String>,
}

impl DracutStderr {
    const TAIL_LINES: usize = 20;
    const CAUSE_LINES: usize = 5;
    const SUMMARY_CHARS: usize = 1100;

    fn push(&mut self, line: &str) {
        Self::keep(&mut self.tail, line, Self::TAIL_LINES);
        if is_dracut_cause(line) {
            Self::keep(&mut self.causes, line, Self::CAUSE_LINES);
        }
    }

    fn keep(lines: &mut VecDeque<String>, line: &str, limit: usize) {
        if lines.len() == limit {
            lines.pop_front();
        }
        lines.push_back(line.trim().to_string());
    }

    fn summary(&self) -> String {
        let lines = if self.causes.is_empty() {
            &self.tail
        } else {
            &self.causes
        };
        if lines.is_empty() {
            return "dracut wrote nothing to stderr".to_string();
        }
        let share = Self::SUMMARY_CHARS / lines.len() - " | ".len();
        lines
            .iter()
            .map(|line| line.chars().take(share).collect::<String>())
            .collect::<Vec<_>>()
            .join(" | ")
    }
}

/// Whether dracut's `force_drivers` entry `name` is a GPU driver. dracut
/// reads `-` and `_` as the same character.
fn is_gpu_driver(name: &str) -> bool {
    matches!(
        name,
        "nvidia" | "nouveau" | "i915" | "xe" | "amdgpu" | "radeon"
    ) || name.starts_with("nvidia_")
        || name.starts_with("nvidia-")
}

/// `conf` (a dracut configuration file, which is shell) without the GPU
/// drivers in its `force_drivers` assignments, or `None` when it has none.
/// All other text stays as it is.
fn filter_gpu_force_drivers(conf: &str) -> Option<String> {
    const BLANK: [char; 2] = [' ', '\t'];
    let mut out = String::with_capacity(conf.len());
    let mut removed = false;
    let mut rest = conf;
    while !rest.is_empty() {
        let value = rest
            .trim_start_matches(BLANK)
            .strip_prefix("force_drivers")
            .and_then(|r| r.strip_prefix("+=").or_else(|| r.strip_prefix('=')));
        if let Some(value) = value {
            out.push_str(&rest[..rest.len() - value.len()]);
            rest = value;
            // A quoted value can continue on the next line.
            let mut quote = None;
            loop {
                let end = rest
                    .find(|c: char| c.is_ascii_whitespace() || "\"'\\;".contains(c))
                    .unwrap_or(rest.len());
                let (word, tail) = rest.split_at(end);
                if is_gpu_driver(word) {
                    removed = true;
                    rest = match quote {
                        Some(_) => tail.trim_start_matches(BLANK),
                        None => tail,
                    };
                    continue;
                }
                out.push_str(word);
                rest = tail;
                let Some(c) = rest.chars().next() else { break };
                match quote {
                    None if c == '"' || c == '\'' => quote = Some(c),
                    None if c != '\\' => break,
                    Some(open) if open == c => quote = None,
                    _ => {}
                }
                out.push(c);
                rest = &rest[c.len_utf8()..];
            }
        }
        let line_end = rest.find('\n').map_or(rest.len(), |i| i + 1);
        out.push_str(&rest[..line_end]);
        rest = &rest[line_end..];
    }
    removed.then_some(out)
}

/// The `*.conf` files that dracut reads from `dir`: name and content. An
/// absent directory has none.
fn read_dracut_confs(dir: &Path) -> Result<Vec<(OsString, Vec<u8>)>> {
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e).with_context(|| format!("read {}", dir.display())),
    };
    let mut confs = Vec::new();
    for entry in entries {
        let path = entry
            .with_context(|| format!("read {}", dir.display()))?
            .path();
        // dracut skips a dangling link. A link to /dev/null counts: it turns
        // off the file with the same name in /usr.
        if path.extension() != Some(OsStr::new("conf")) || !path.exists() || path.is_dir() {
            continue;
        }
        if let Some(name) = path.file_name() {
            let body = fs::read(&path).with_context(|| format!("read {}", path.display()))?;
            confs.push((name.to_os_string(), body));
        }
    }
    Ok(confs)
}

/// Build the directory for `dracut --confdir` that keeps the source's GPU
/// `force_drivers` out of the target's initrd, or `None` when the source has
/// no such entry and dracut can read its default directories.
///
/// The rebuild runs the *source's* dracut, so the source's configuration
/// applies to the target's initrd. The NVIDIA Bluefin images force-load
/// i915, amdgpu and nvidia* there (`99-nvidia.conf`). Hypothesis, not proven:
/// these drivers and their firmware are why the rebuild failed in E2E run
/// 51230171067 (#167 A6/A7), for lack of space on the ESP or in /var/tmp.
///
/// `--confdir` replaces only `etc`. dracut still reads `usr`, but a file in
/// `--confdir` wins over the file with the same name there. So the directory
/// holds every file of `etc`, and a filtered copy of each file of `usr` that
/// has a GPU entry and that `etc` does not already override.
fn prepare_dracut_confdir(etc: &Path, usr: &Path) -> Result<Option<tempfile::TempDir>> {
    let filter = |body: &[u8]| {
        filter_gpu_force_drivers(std::str::from_utf8(body).ok()?).map(String::into_bytes)
    };
    let mut filtered = Vec::new();
    let mut confs = read_dracut_confs(etc)?;
    for (name, body) in &mut confs {
        if let Some(new) = filter(body) {
            *body = new;
            filtered.push(etc.join(name));
        }
    }
    for (name, body) in read_dracut_confs(usr)? {
        if confs.iter().any(|(n, _)| *n == name) {
            continue;
        }
        if let Some(new) = filter(&body) {
            filtered.push(usr.join(&name));
            confs.push((name, new));
        }
    }
    if filtered.is_empty() {
        return Ok(None);
    }
    for path in &filtered {
        println!(
            "[phase5] The GPU drivers that {} force-loads stay out of the target's initrd.",
            path.display()
        );
    }
    let tmp = tempfile::Builder::new()
        .prefix("bootc-dracut-conf-")
        .tempdir_in("/var/tmp")
        .context("failed to create scratch dir for the dracut configuration")?;
    for (name, body) in confs {
        let path = tmp.path().join(name);
        fs::write(&path, body).with_context(|| format!("write {}", path.display()))?;
    }
    Ok(Some(tmp))
}

/// The directory whose filesystem holds the staged initrd.
fn initrd_dir(initrd_dst: &Path) -> &Path {
    initrd_dst.parent().unwrap_or(Path::new("/"))
}

/// Where the staged initrd needs room besides /var/tmp. The systemd-boot path
/// stages it in a scratch directory there, which is gone after a failure.
fn initrd_dir_outside_var_tmp(initrd_dst: &Path) -> Option<&Path> {
    Some(initrd_dir(initrd_dst)).filter(|dir| !dir.starts_with("/var/tmp"))
}

/// Print the space figures that tell a full disk from another cause.
fn report_rebuild_space(initrd_dst: &Path, size_before: Option<u64>) {
    let mib = |bytes: Option<u64>| {
        bytes.map_or("unknown".to_string(), |b| {
            format!("{} MiB", b / 1024 / 1024)
        })
    };
    let other = initrd_dir_outside_var_tmp(initrd_dst).map_or(String::new(), |dir| {
        format!(", {} {}", dir.display(), mib(get_free_space(dir).ok()))
    });
    // dracut has removed its work files by now, so /var/tmp can have had less.
    eprintln!(
        "[phase5] initrd rebuild failed; free space now: /var/tmp {}{other}; the initrd was {} \
         before the rebuild.",
        mib(get_free_space("/var/tmp").ok()),
        mib(size_before),
    );
}

/// The error that stops the migration: the cause first, then what it means.
fn fatal_rebuild_error(cause: anyhow::Error, initrd_dst: &Path) -> anyhow::Error {
    let other = initrd_dir_outside_var_tmp(initrd_dst).map_or(String::new(), |dir| {
        format!(" or on {} (the initrd)", dir.display())
    });
    anyhow!(
        "{cause:#}. This root needs the ext4 loopback store, and the target's own initrd does \
         not mount it, so the composefs entry cannot boot without the rebuild. The migration \
         stopped before it wrote the new boot entry; the system still boots its current \
         deployment. If the cause above is a lack of space, free some on /var/tmp (dracut's work \
         directory){other}, and run the migration again"
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The scratch directory is gone when the user reads the error (#1115).
    #[test]
    fn rebuild_error_names_only_places_that_stay() {
        for (dst, named) in [
            ("/var/tmp/bootc-boot-files-x1/initrd", None),
            (
                "/boot/bootc_composefs-ab/initrd",
                Some("/boot/bootc_composefs-ab"),
            ),
        ] {
            let dst = Path::new(dst);
            assert_eq!(initrd_dir_outside_var_tmp(dst), named.map(Path::new));
            let error = fatal_rebuild_error(anyhow!("cause"), dst).to_string();
            assert!(!error.contains("bootc-boot-files"), "{error}");
            assert_eq!(error.contains("bootc_composefs-ab"), named.is_some());
        }
    }

    #[test]
    fn microcode_directory_lines_table() {
        for (line, expected) in [
            (
                "cat: /lib/firmware/intel-ucode/intel-ucode-with-caveats: Is a directory",
                Some("/lib/firmware/intel-ucode/intel-ucode-with-caveats"),
            ),
            (
                "cat: /usr/lib/firmware/amd-ucode/extra: Is a directory",
                Some("/usr/lib/firmware/amd-ucode/extra"),
            ),
            // Any other cat failure is a real problem and stays visible.
            (
                "cat: /lib/firmware/intel-ucode/06-8c-01: Permission denied",
                None,
            ),
            ("cat: /etc/somedir: Is a directory", None),
            ("dracut: *** Creating image file ***", None),
        ] {
            assert_eq!(microcode_dir_skipped(line), expected, "{line}");
        }
    }

    /// The stock target initrd has no xfs driver: booting it on an XFS root
    /// fails `sysroot.mount` and lands in the emergency shell. The LUKS E2E
    /// cell reproduced this twice when dracut ran out of space under /var/tmp
    /// and the migration still made the entry the default.
    #[test]
    fn failed_rebuild_stops_the_migration_only_for_xfs_roots() {
        assert!(rebuild_failure_is_fatal(true));
        assert!(!rebuild_failure_is_fatal(false));
    }

    /// This is the binding copy of the mount options. The unit is established
    /// under /sysroot, which becomes / at switch-root, so the mount survives
    /// into the running system and the runtime unit
    /// (`deploy::write_runtime_composefs_loopback_mount`) never gets to issue
    /// a second mount — systemd sees the target already mounted and marks it
    /// active. `ro` here therefore means a migrated XFS system can never take
    /// a day-2 update, which both loopback E2E cells reproduced as
    /// "Repository is not writable: read-only file system".
    #[test]
    fn initrd_composefs_loopback_mount_is_writable() {
        let tmp = prepare_composefs_loopback_include().unwrap();

        let unit = tmp
            .path()
            .join("etc/systemd/system/sysroot-composefs.mount");
        let body = std::fs::read_to_string(&unit).unwrap();
        let opts = body
            .lines()
            .find_map(|l| l.trim().strip_prefix("Options="))
            .expect("mount unit has no Options= line");
        assert!(
            opts.split(',').any(|o| o == "rw"),
            "initrd composefs loopback mount must be rw — it is the mount the \
             booted system keeps; got Options={opts}"
        );
        assert!(body.contains("Where=/sysroot/composefs"));

        let link = tmp
            .path()
            .join("etc/systemd/system/initrd-root-fs.target.wants/sysroot-composefs.mount");
        assert!(link.is_symlink(), "mount unit was written but not enabled");

        // bootc-root-setup must not run before the store is mounted.
        let dropin = tmp
            .path()
            .join("etc/systemd/system/bootc-root-setup.service.d/RequiresLoopback.conf");
        let dropin_body = std::fs::read_to_string(&dropin).unwrap();
        assert!(dropin_body.contains("Requires=sysroot-composefs.mount"));
        assert!(dropin_body.contains("After=sysroot-composefs.mount"));
    }

    #[test]
    fn initrd_emergency_diagnostic_include_renders_correctly() {
        let tmp = prepare_emergency_diagnostic_include().unwrap();

        let unit = tmp.path().join("etc/systemd/system/emergency-dump.service");
        let body = std::fs::read_to_string(&unit).unwrap();
        assert!(body.contains("Description=Emergency Console Diagnostic Dump"));
        assert!(body.contains("systemctl status sysroot.mount"));
        assert!(body.contains("journalctl -b"));

        let link_em = tmp
            .path()
            .join("etc/systemd/system/emergency.target.wants/emergency-dump.service");
        assert!(link_em.is_symlink());

        let link_rescue = tmp
            .path()
            .join("etc/systemd/system/rescue.target.wants/emergency-dump.service");
        assert!(link_rescue.is_symlink());

        let hook = tmp
            .path()
            .join("usr/lib/dracut/hooks/emergency/99-emergency-dump.sh");
        let hook_body = std::fs::read_to_string(&hook).unwrap();
        assert!(hook_body.contains("DRACUT EMERGENCY HOOK DIAGNOSTIC DUMP"));
        assert!(hook_body.contains("systemctl status sysroot.mount"));
    }

    #[test]
    fn gpu_force_drivers_filter_table() {
        for (label, conf, expected) in [
            (
                "the line of the Universal Blue NVIDIA images",
                "force_drivers+=\" i915 amdgpu nvidia nvidia_modeset nvidia_uvm nvidia_drm \"\n",
                Some("force_drivers+=\" \"\n"),
            ),
            (
                "GPU and storage drivers mixed, other lines kept",
                "# storage\nhostonly=\"no\"\nforce_drivers+=\" nvme nvidia-drm vmd xe \"\nadd_drivers+=\" nvidia \"\n",
                Some(
                    "# storage\nhostonly=\"no\"\nforce_drivers+=\" nvme vmd \"\nadd_drivers+=\" nvidia \"\n",
                ),
            ),
            (
                "other assignment forms",
                "  force_drivers='nouveau radeon dm_crypt' # nvidia\nforce_drivers+=nvidia\n",
                Some("  force_drivers='dm_crypt' # nvidia\nforce_drivers+=\n"),
            ),
            (
                "a value over two lines",
                "force_drivers+=\" nvidia \\\n  nvidia_drm nvme \"\nomit_drivers+=\" nouveau \"\n",
                Some("force_drivers+=\" \\\n  nvme \"\nomit_drivers+=\" nouveau \"\n"),
            ),
            ("no force_drivers", "omit_drivers+=\" nouveau \"\n", None),
            ("a commented line", "#force_drivers+=\" nvidia \"\n", None),
            (
                "storage only",
                "force_drivers+=\" nvme xen_blkfront \"\n",
                None,
            ),
        ] {
            assert_eq!(
                filter_gpu_force_drivers(conf).as_deref(),
                expected,
                "{label}"
            );
        }
    }

    /// dracut takes a file in --confdir over the file with the same name in
    /// /usr/lib/dracut/dracut.conf.d.
    #[test]
    fn dracut_confdir_overrides_only_what_the_filter_changes() {
        const GPU: &str = "force_drivers+=\" nvidia nvme \"\n";
        const FILTERED: &str = "force_drivers+=\" nvme \"\n";
        type Files = &'static [(&'static str, &'static str)];
        let cases: [(&str, Files, Files, Option<Files>); 5] = [
            (
                "no GPU entry: dracut keeps its default directories",
                &[("10-local.conf", "compress=zstd\n")],
                &[("01-dist.conf", "hostonly=no\n")],
                None,
            ),
            (
                "a GPU entry in /usr",
                &[("10-local.conf", "compress=zstd\n"), ("README", GPU)],
                &[("99-nvidia.conf", GPU), ("01-dist.conf", "hostonly=no\n")],
                Some(&[
                    ("10-local.conf", "compress=zstd\n"),
                    ("99-nvidia.conf", FILTERED),
                ]),
            ),
            (
                "/etc already overrides the /usr file",
                &[("99-nvidia.conf", "")],
                &[("99-nvidia.conf", GPU)],
                None,
            ),
            (
                "the /etc override of another file stays an override",
                &[("50-x.conf", "")],
                &[("50-x.conf", GPU), ("99-nvidia.conf", GPU)],
                Some(&[("50-x.conf", ""), ("99-nvidia.conf", FILTERED)]),
            ),
            (
                "a GPU entry in /etc",
                &[("99-nvidia.conf", GPU)],
                &[],
                Some(&[("99-nvidia.conf", FILTERED)]),
            ),
        ];
        for (label, etc_files, usr_files, expected) in cases {
            let root = tempfile::tempdir().unwrap();
            let (etc, usr) = (root.path().join("etc"), root.path().join("usr"));
            for (dir, files) in [(&etc, etc_files), (&usr, usr_files)] {
                // An absent directory is normal: leave it out when empty.
                for (name, body) in files {
                    fs::create_dir_all(dir).unwrap();
                    fs::write(dir.join(name), body).unwrap();
                }
            }
            let confdir = prepare_dracut_confdir(&etc, &usr).unwrap();
            let got = confdir.map(|dir| {
                let mut files: Vec<(String, String)> = fs::read_dir(dir.path())
                    .unwrap()
                    .map(|e| e.unwrap())
                    .map(|e| {
                        (
                            e.file_name().into_string().unwrap(),
                            fs::read_to_string(e.path()).unwrap(),
                        )
                    })
                    .collect();
                files.sort();
                files
            });
            let expected = expected.map(|files| {
                files
                    .iter()
                    .map(|(n, b)| (n.to_string(), b.to_string()))
                    .collect::<Vec<_>>()
            });
            assert_eq!(got, expected, "{label}");
        }
    }

    /// `/etc/dracut.conf.d/x.conf -> /dev/null` turns off the /usr file.
    #[test]
    fn dracut_confdir_keeps_a_dev_null_mask() {
        let root = tempfile::tempdir().unwrap();
        let (etc, usr) = (root.path().join("etc"), root.path().join("usr"));
        fs::create_dir_all(&etc).unwrap();
        fs::create_dir_all(&usr).unwrap();
        std::os::unix::fs::symlink("/dev/null", etc.join("50-x.conf")).unwrap();
        fs::write(usr.join("50-x.conf"), "compress=zstd\n").unwrap();
        fs::write(usr.join("99-nvidia.conf"), "force_drivers+=\" nvidia \"\n").unwrap();
        let confdir = prepare_dracut_confdir(&etc, &usr)
            .unwrap()
            .expect("there is a GPU entry");
        assert_eq!(fs::read(confdir.path().join("50-x.conf")).unwrap(), b"");
    }

    #[test]
    fn dracut_stderr_summary_table() {
        let noise = |n: usize| (0..n).map(|i| format!("noise {i}")).collect::<Vec<_>>();
        let enospc = "cp: error writing '/var/tmp/x': No space left on device";
        let fatal = "dracut[F]: Creation of /esp/initrd failed";

        // The lines that matter survive any amount of output after them.
        let mut early = vec![enospc.to_string(), fatal.to_string()];
        early.extend(noise(100));
        // With no such line, the last lines are the best evidence.
        let plain = noise(100);

        for (label, lines, present, absent) in [
            ("early cause", early, vec![enospc, fatal], vec!["noise 99"]),
            (
                "no cause",
                plain,
                vec!["noise 99", "noise 80"],
                vec!["noise 79"],
            ),
        ] {
            let mut stderr = DracutStderr::default();
            for line in &lines {
                stderr.push(line);
            }
            let summary = stderr.summary();
            for text in present {
                assert!(summary.contains(text), "{label}: {summary}");
            }
            for text in absent {
                assert!(!summary.contains(text), "{label}: {summary}");
            }
            // One line: the triage step makes one annotation per line.
            assert!(!summary.contains('\n'), "{label}: {summary}");
        }

        // A flood of long lines stays below the 1500-character annotation.
        let mut stderr = DracutStderr::default();
        for i in 0..50 {
            stderr.push(&format!("dracut[E]: {i} {}", "é".repeat(5000)));
        }
        assert!(stderr.summary().chars().count() < 1200);
    }

    #[test]
    fn failed_dracut_names_its_cause_first() {
        let err = run_dracut(
            Command::new("sh")
                .arg("-c")
                .arg("echo 'dracut[I]: start' >&2; echo 'dracut[F]: the cause' >&2; exit 3"),
        )
        .expect_err("a non-zero exit is an error");
        let text = format!(
            "{:#}",
            fatal_rebuild_error(err, Path::new("/esp/dir/initrd"))
        );

        let cause = text.find("dracut[F]: the cause").expect(&text);
        // The advice on space names both filesystems, after the cause.
        for path in ["/var/tmp", "/esp/dir"] {
            assert!(text.find(path).expect(&text) > cause, "{text}");
        }
        assert!(!text.contains("dracut[I]: start"), "{text}");
        assert!(!text.contains('\n'), "{text}");
        run_dracut(&mut Command::new("true")).unwrap();
    }
}
