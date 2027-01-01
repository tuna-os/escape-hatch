//! `bootc-rebase commit` after a package host switched (the "replace" half
//! of "Switch now, keep"): delete the old system's own files from the
//! physical root and its "Previous system" boot entry.
//!
//! `bootc install to-existing-root` puts the OSTree deployment beside the
//! old system on the same filesystem. The old `/usr`, `/etc` and friends
//! stay below `/sysroot` until this command runs. Three rules keep it safe:
//!
//! - It deletes only the top-level names in [`OLD_OS_ENTRIES`]. `home`,
//!   `boot`, `ostree`, `media`, `mnt` and anything unknown stay.
//! - It skips a name when a live mount uses a path inside it: the new
//!   system bind-mounts the old `/home` at `/var/home`, and a carried fstab
//!   can mount more.
//! - It runs only on a booted OSTree deployment that has the package
//!   rollback snapshot, which proves that the package route installed it.

use std::fs::{self, File};
use std::io::{ErrorKind, Write as _};
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{Context, Result, bail};
use serde_json::json;

use crate::firmware_name::{self, Removal};
use crate::ostree_install_commit::{format_bytes, remount_command, tmp_beside, tree_usage};
use crate::package_rollback::{self, ROLLBACK_DIR, ROLLBACK_ENTRY, ROLLBACK_ENTRY_ID};

/// Top-level names below the physical root that belong to the old system.
pub const OLD_OS_ENTRIES: &[&str] = &[
    "bin", "sbin", "lib", "lib32", "lib64", "libx32", "usr", "etc", "opt", "srv", "root", "var",
    "snap", "tmp", "cdrom",
];

/// Where the command looks; [`Layout::host`] on a real system.
#[derive(Debug, Clone)]
pub struct Layout {
    pub physical_root: PathBuf,
    pub boot_root: PathBuf,
    pub state_dir: PathBuf,
}

impl Layout {
    pub fn host() -> Self {
        Self {
            physical_root: PathBuf::from(crate::ostree_install::PHYSICAL_ROOT),
            boot_root: PathBuf::from("/boot"),
            state_dir: PathBuf::from(package_rollback::STATE_DIR),
        }
    }
}

/// One old-system entry to delete.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Target {
    pub name: String,
    pub bytes: u64,
}

/// What `commit` would do. `refusal` set means it does nothing.
#[derive(Debug, Clone, Default)]
pub struct Plan {
    pub targets: Vec<Target>,
    /// Old-system entries that stay, with the reason.
    pub kept: Vec<(String, String)>,
    pub refusal: Option<String>,
}

impl Plan {
    pub fn total_bytes(&self) -> u64 {
        self.targets.iter().map(|t| t.bytes).sum()
    }

    /// The plan for a program to read. `old_system` is "" when it is not
    /// known; `firmware` is as in [`Plan::print`].
    pub fn to_json(
        &self,
        old_system: &str,
        firmware: &Result<Removal, String>,
    ) -> serde_json::Value {
        let delete: Vec<_> = self
            .targets
            .iter()
            .map(|t| json!({ "path": format!("/{}", t.name), "bytes": t.bytes }))
            .collect();
        let keep: Vec<_> = self
            .kept
            .iter()
            .map(|(name, why)| json!({ "path": format!("/{name}"), "reason": why }))
            .collect();
        json!({
            "old_system": (!old_system.is_empty()).then_some(old_system),
            "refusal": self.refusal,
            "delete": delete,
            "keep": keep,
            "firmware": firmware_name::describe(firmware),
            "total_bytes": self.total_bytes(),
        })
    }

    /// `firmware` is what the run does to the firmware entries.
    pub fn print(&self, firmware: &Result<Removal, String>) {
        for target in &self.targets {
            println!("  delete /{} ({})", target.name, format_bytes(target.bytes));
        }
        for (name, why) in &self.kept {
            println!("  keep   /{name}: {why}");
        }
        println!("  delete the \"Previous system\" boot entry and its kernel copies");
        for line in firmware_name::describe(firmware) {
            println!("  {line}");
        }
        println!("Total: {}", format_bytes(self.total_bytes()));
    }
}

/// Whether this host is a package host that switched and still has its
/// old system: the rollback snapshot exists.
pub fn applies(layout: &Layout) -> bool {
    layout
        .state_dir
        .join(package_rollback::SNAPSHOT_FILE)
        .is_file()
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Mount {
    dev: String,
    root: String,
    mountpoint: String,
}

fn unescape(field: &str) -> String {
    let mut out = String::with_capacity(field.len());
    let bytes = field.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'\\'
            && i + 3 < bytes.len()
            && bytes[i + 1..i + 4]
                .iter()
                .all(|b| (b'0'..=b'7').contains(b))
        {
            let code = u8::from_str_radix(&field[i + 1..i + 4], 8).unwrap_or(b'?');
            out.push(code as char);
            i += 4;
        } else {
            out.push(bytes[i] as char);
            i += 1;
        }
    }
    out
}

fn parse_mountinfo(text: &str) -> Vec<Mount> {
    text.lines()
        .filter_map(|line| {
            let fields: Vec<&str> = line.split_whitespace().collect();
            if fields.len() < 5 {
                return None;
            }
            Some(Mount {
                dev: fields[2].to_string(),
                root: unescape(fields[3]),
                mountpoint: unescape(fields[4]),
            })
        })
        .collect()
}

fn inside(path: &str, dir: &str) -> bool {
    let dir = dir.trim_end_matches('/');
    path == dir
        || path
            .strip_prefix(dir)
            .is_some_and(|rest| rest.starts_with('/'))
}

/// Why `name` below the physical root must stay because a live mount uses
/// it, or None.
fn busy(name: &str, mounts: &[Mount], physical: &Mount) -> Option<String> {
    let base = physical.root.trim_end_matches('/');
    let on_disk = format!("{base}/{name}");
    let below_mountpoint = format!("{}/{name}", physical.mountpoint.trim_end_matches('/'));
    for mount in mounts {
        if mount == physical {
            continue;
        }
        if mount.dev == physical.dev && inside(&mount.root, &on_disk) {
            return Some(format!("{} uses it", mount.mountpoint));
        }
        if inside(&mount.mountpoint, &below_mountpoint) {
            return Some(format!("{} is mounted inside it", mount.mountpoint));
        }
    }
    None
}

/// What `commit` would delete on this host. `cmdline` is
/// `/proc/cmdline`, `mountinfo` is `/proc/self/mountinfo`.
pub fn plan(layout: &Layout, cmdline: &str, mountinfo: &str) -> Result<Plan> {
    let refuse = |why: String| {
        Ok(Plan {
            refusal: Some(why),
            ..Plan::default()
        })
    };
    if !cmdline
        .split_whitespace()
        .any(|arg| arg.starts_with("ostree="))
    {
        return refuse(
            "this system did not start from the new OSTree deployment; restart into it first"
                .into(),
        );
    }
    if !applies(layout) {
        return refuse(format!(
            "no package rollback snapshot in {}; this system has no previous package system",
            layout.state_dir.display()
        ));
    }
    let mounts = parse_mountinfo(mountinfo);
    let physical_mountpoint = layout.physical_root.to_string_lossy().to_string();
    let Some(physical) = mounts
        .iter()
        .rev()
        .find(|m| m.mountpoint == physical_mountpoint)
        .cloned()
    else {
        return refuse(format!("{physical_mountpoint} is not mounted"));
    };

    let mut plan = Plan::default();
    for name in OLD_OS_ENTRIES {
        let path = layout.physical_root.join(name);
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == ErrorKind::NotFound => continue,
            Err(e) => return Err(e).with_context(|| format!("inspecting {}", path.display())),
        };
        if let Some(why) = busy(name, &mounts, &physical) {
            plan.kept.push((name.to_string(), why));
            continue;
        }
        let bytes = if meta.file_type().is_symlink() {
            0
        } else {
            tree_usage(&path).with_context(|| format!("measuring {}", path.display()))?
        };
        plan.targets.push(Target {
            name: name.to_string(),
            bytes,
        });
    }
    Ok(plan)
}

/// Remove the rollback menu entry from a GRUB custom.cfg, keeping every
/// other line (the entry-selection block and the user's own entries) byte
/// for byte.
fn without_rollback_menuentry(content: &[u8]) -> Vec<u8> {
    let id = format!("--id {ROLLBACK_ENTRY_ID} ");
    let mut out = Vec::new();
    let mut skipping = false;
    for whole in content.split_inclusive(|&b| b == b'\n') {
        let line = whole.trim_ascii_end();
        if !skipping
            && line.starts_with(b"menuentry ")
            && line.windows(id.len()).any(|w| w == id.as_bytes())
        {
            skipping = true;
        } else if !skipping {
            out.extend_from_slice(whole);
        } else if line == b"}" {
            skipping = false;
        }
    }
    out
}

/// What [`execute`] did.
#[derive(Debug, Clone, Default)]
pub struct Outcome {
    pub deleted: Vec<String>,
    pub reclaimed_bytes: u64,
}

/// Make the names added to and removed from `dir` survive a power cut.
fn sync_dir(dir: &Path) -> std::io::Result<()> {
    match File::open(dir) {
        Ok(dir) => dir.sync_all(),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
    }
}

/// Delete a boot menu entry file and sync its directory, so that the entry
/// is gone from disk before what it boots is deleted. A missing file is
/// fine. Returns whether this call deleted it.
pub(crate) fn remove_boot_entry(entry: &Path) -> std::io::Result<bool> {
    let removed = match fs::remove_file(entry) {
        Ok(()) => true,
        Err(e) if e.kind() == ErrorKind::NotFound => false,
        Err(e) => return Err(e),
    };
    // Also when it was gone already: an earlier run may not have synced.
    entry.parent().map_or(Ok(()), sync_dir)?;
    Ok(removed)
}

/// Replace `path` so that a power cut or a full disk leaves the old or the
/// new content, never a part: write beside it, sync, rename over it.
fn replace_file(path: &Path, content: &[u8]) -> std::io::Result<()> {
    let path = fs::canonicalize(path)?;
    let tmp = tmp_beside(&path);
    let written = File::create(&tmp).and_then(|mut file| {
        file.write_all(content)?;
        file.set_permissions(fs::metadata(&path)?.permissions())?;
        file.sync_all()?;
        fs::rename(&tmp, &path)
    });
    if written.is_err() {
        // A part file would keep the last free space.
        let _ = fs::remove_file(&tmp);
    }
    written?;
    path.parent().map_or(Ok(()), sync_dir)
}

/// [`replace_file`], or a test's stand-in for it.
type MenuWriter<'a> = &'a dyn Fn(&Path, &[u8]) -> std::io::Result<()>;

/// Take the "Previous system" entry out of the boot menu. Succeeds only
/// when no menu has the entry any more, as far as the disk knows.
fn remove_menu_entries(layout: &Layout, write: MenuWriter) -> Result<()> {
    let entry = layout.boot_root.join("loader/entries").join(ROLLBACK_ENTRY);
    if remove_boot_entry(&entry).with_context(|| format!("deleting {}", entry.display()))? {
        println!("[commit] deleted {}", entry.display());
    }
    for custom in [
        layout.boot_root.join("grub2/custom.cfg"),
        layout.boot_root.join("grub/custom.cfg"),
    ] {
        let content = match fs::read(&custom) {
            Ok(content) => content,
            Err(e) if e.kind() == ErrorKind::NotFound => continue,
            Err(e) => {
                return Err(e).with_context(|| format!("reading {}", custom.display()));
            }
        };
        let kept = without_rollback_menuentry(&content);
        if kept != content {
            write(&custom, &kept).with_context(|| format!("rewriting {}", custom.display()))?;
            println!(
                "[commit] removed the Previous system entry from {}",
                custom.display()
            );
        } else if let Some(dir) = custom.parent() {
            sync_dir(dir).with_context(|| format!("syncing {}", dir.display()))?;
        }
    }
    Ok(())
}

/// Delete the entry's kernel copies below `/boot`.
fn remove_kernel_copies(layout: &Layout) -> Result<()> {
    let copies = layout.boot_root.join(ROLLBACK_DIR);
    match fs::remove_dir_all(&copies) {
        Ok(()) => println!("[commit] deleted {}", copies.display()),
        Err(e) if e.kind() == ErrorKind::NotFound => {}
        Err(e) => return Err(e).with_context(|| format!("deleting {}", copies.display())),
    }
    // /boot can be its own filesystem: on disk before the snapshot goes.
    sync_dir(&layout.boot_root).with_context(|| format!("syncing {}", layout.boot_root.display()))
}

/// Delete the rollback state, the snapshot last: [`applies`] needs it, so a
/// run that stops part way can be run again.
fn forget_state(state_dir: &Path) -> std::io::Result<()> {
    if !state_dir.is_dir() {
        return Ok(());
    }
    for entry in fs::read_dir(state_dir)? {
        let entry = entry?;
        if entry.file_name() == package_rollback::SNAPSHOT_FILE {
            continue;
        }
        if entry.file_type()?.is_dir() {
            fs::remove_dir_all(entry.path())?;
        } else {
            fs::remove_file(entry.path())?;
        }
    }
    fs::remove_dir_all(state_dir)
}

/// Delete the "Previous system" entry, the plan's targets, the entry's kernel
/// copies and the rollback state (so the app stops offering the way back).
/// Nothing of the old system goes while a menu still has the entry.
/// `remove_firmware` runs while a second run is still possible.
pub fn execute(layout: &Layout, plan: &Plan, remove_firmware: impl FnOnce()) -> Result<Outcome> {
    execute_with(layout, plan, remove_firmware, &replace_file)
}

fn execute_with(
    layout: &Layout,
    plan: &Plan,
    remove_firmware: impl FnOnce(),
    write: MenuWriter,
) -> Result<Outcome> {
    if let Some(why) = &plan.refusal {
        bail!("commit refused: {why}");
    }
    // First, so that a stop cannot leave an entry that boots a half-deleted
    // system.
    if let Err(error) = remove_menu_entries(layout, write) {
        let full = error
            .downcast_ref::<std::io::Error>()
            .is_some_and(|e| e.kind() == ErrorKind::StorageFull);
        if !full {
            return Err(error.context("nothing of the old system was deleted"));
        }
        // The kernel copies are on the full filesystem, and the entry is of
        // no use once the person has asked for the removal.
        remove_kernel_copies(layout)?;
        remove_menu_entries(layout, write).context(
            "/boot is full; the old system's files are still there. Free some space on /boot",
        )?;
    }
    let mut outcome = Outcome::default();
    for target in &plan.targets {
        // Checked again right before the delete: only a known plain name.
        if !OLD_OS_ENTRIES.contains(&target.name.as_str()) {
            bail!(
                "refusing to delete /{}: not an old-system entry",
                target.name
            );
        }
        let path = layout.physical_root.join(&target.name);
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == ErrorKind::NotFound => continue,
            Err(e) => return Err(e).with_context(|| format!("inspecting {}", path.display())),
        };
        if meta.is_dir() {
            fs::remove_dir_all(&path)
        } else {
            fs::remove_file(&path)
        }
        .with_context(|| format!("deleting {}", path.display()))?;
        println!("[commit] deleted {}", path.display());
        outcome.deleted.push(target.name.clone());
        outcome.reclaimed_bytes += target.bytes;
    }

    remove_kernel_copies(layout)?;
    remove_firmware();
    forget_state(&layout.state_dir)
        .with_context(|| format!("deleting {}", layout.state_dir.display()))?;
    Ok(outcome)
}

fn run(argv: &[String]) -> Result<bool> {
    Ok(Command::new(&argv[0])
        .args(&argv[1..])
        .status()
        .with_context(|| format!("running {}", argv.join(" ")))?
        .success())
}

fn output(program: &str, args: &[&str]) -> Option<String> {
    let out = Command::new(program).args(args).output().ok()?;
    out.status
        .success()
        .then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

/// The partition GUID of the ESP on the disk that holds the physical root.
/// Not the ESP that happens to be mounted: that can be another disk's.
fn running_esp(physical_root: &str) -> Option<String> {
    let source = output(
        "findmnt",
        &["-n", "-v", "-o", "SOURCE", "-T", physical_root],
    )?;
    let device = crate::migration::boot::esp_source_device(&source)?;
    let parents = output(
        "lsblk",
        &["-n", "-s", "-l", "-p", "-o", "NAME,TYPE", &device],
    )?;
    let disk = firmware_name::only_disk(&parents)?;
    let partitions = output("lsblk", &["-n", "-l", "-o", "PARTTYPE,PARTUUID", &disk])?;
    firmware_name::only_esp(&partitions)
}

/// The old system's firmware entries to delete (#975), and the firmware
/// listing they came from. Read before [`execute`] deletes the snapshot.
fn firmware_plan(layout: &Layout) -> (Result<Removal, String>, String) {
    let mut now = String::new();
    let removal = (|| {
        let snapshot = package_rollback::read_snapshot(&layout.state_dir)
            .map_err(|e| format!("the rollback snapshot cannot be read ({e:#})"))?;
        let before = snapshot
            .nvram
            .ok_or("the rollback snapshot has no firmware entries from before the install")?
            .efibootmgr_v;
        let name = firmware_name::system_name(Path::new("/"))
            .ok_or("this system's os-release has no NAME")?;
        now = crate::boot_audit::read_efibootmgr_verbose()
            .map_err(|e| format!("the firmware entries cannot be read ({e:#})"))?;
        let esp = running_esp(&layout.physical_root.to_string_lossy());
        firmware_name::old_entries(&before, &now, &snapshot.source.id, &name, esp.as_deref())
    })();
    (removal, now)
}

/// The plan of this host, from `/proc`.
fn host_plan(layout: &Layout) -> Result<Plan> {
    let cmdline = fs::read_to_string("/proc/cmdline").context("reading /proc/cmdline")?;
    let mountinfo =
        fs::read_to_string("/proc/self/mountinfo").context("reading /proc/self/mountinfo")?;
    plan(layout, &cmdline, &mountinfo)
}

/// `bootc-rebase commit --plan-json`: print the plan as one JSON object and
/// change nothing. A refused plan is printed too, and is an error.
pub fn print_host_plan_json() -> Result<()> {
    let layout = Layout::host();
    let plan = host_plan(&layout)?;
    let (old_system, firmware) = match &plan.refusal {
        Some(why) => (String::new(), Err(why.clone())),
        None => (
            package_rollback::read_snapshot(&layout.state_dir)
                .map(|s| s.source.pretty_name)
                .unwrap_or_default(),
            firmware_plan(&layout).0,
        ),
    };
    println!("{}", plan.to_json(&old_system, &firmware));
    if let Some(why) = &plan.refusal {
        bail!("commit refused: {why}");
    }
    Ok(())
}

/// `bootc-rebase commit` on a package host that switched. Without `apply`
/// it only prints the plan. `confirm` gets the total size and says whether
/// to go ahead.
pub fn run_host(apply: bool, confirm: &dyn Fn(&str) -> Result<bool>) -> Result<()> {
    println!("=== Commit: remove the previous package system ===");
    let layout = Layout::host();
    let plan = host_plan(&layout)?;
    if let Some(why) = &plan.refusal {
        println!("Refused: {why}");
        bail!("commit refused: {why}");
    }
    let (firmware, now) = firmware_plan(&layout);
    plan.print(&firmware);
    if !apply {
        println!("Dry run complete: nothing was deleted. Re-run with --apply to delete.");
        return Ok(());
    }
    if !confirm(&format_bytes(plan.total_bytes()))? {
        println!("Not confirmed: nothing was deleted.");
        return Ok(());
    }
    let physical = layout.physical_root.to_string_lossy().to_string();
    if !run(&remount_command(&physical, false))? {
        bail!("could not make {physical} writable; nothing was deleted");
    }
    // /boot is read-only on some OSTree systems. If it stays so, the boot
    // menu step fails and nothing of the old system is deleted.
    let _ = run(&remount_command("/boot", false));
    let result = execute(&layout, &plan, || {
        if let Ok(removal) = &firmware
            && let Err(e) = firmware_name::remove_entries(removal, &now, &mut run)
        {
            eprintln!("Warning: the old system's firmware entry may remain: {e:#}");
        }
    });
    let _ = run(&remount_command(&physical, true));
    let outcome = result?;
    println!(
        "Commit complete: {} old-system path(s) deleted, {} reclaimed. The previous system \
         is gone, and this system is the only one installed.",
        outcome.deleted.len(),
        format_bytes(outcome.reclaimed_bytes)
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    const OSTREE_CMDLINE: &str =
        "BOOT_IMAGE=/vmlinuz root=UUID=1 rw ostree=/ostree/boot.1/default/abc/0";

    fn layout(root: &Path) -> Layout {
        Layout {
            physical_root: root.join("sysroot"),
            boot_root: root.join("boot"),
            state_dir: root.join("state"),
        }
    }

    fn old_system(root: &Path) -> Layout {
        let layout = layout(root);
        let sysroot = &layout.physical_root;
        for dir in [
            "usr/bin",
            "etc",
            "var/lib",
            "home/user",
            "ostree/repo",
            "boot",
            "mnt/data",
        ] {
            fs::create_dir_all(sysroot.join(dir)).unwrap();
        }
        fs::write(sysroot.join("usr/bin/bash"), "old bash").unwrap();
        fs::write(sysroot.join("home/user/notes.txt"), "keep me").unwrap();
        std::os::unix::fs::symlink("usr/bin", sysroot.join("bin")).unwrap();
        fs::create_dir_all(&layout.state_dir).unwrap();
        fs::write(layout.state_dir.join(package_rollback::SNAPSHOT_FILE), "{}").unwrap();
        layout
    }

    /// The physical root at /sysroot, and /var/home bound from its /home.
    fn mountinfo(layout: &Layout) -> String {
        let sysroot = layout.physical_root.display();
        format!(
            "22 1 252:3 / {sysroot} rw - ext4 /dev/vda3 rw\n\
             23 1 252:3 /ostree/deploy/default/deploy/abc.0 / rw - ext4 /dev/vda3 rw\n\
             24 23 252:3 /home /var/home rw - ext4 /dev/vda3 rw\n"
        )
    }

    #[test]
    fn plan_lists_only_old_system_entries_and_keeps_home() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        assert!(plan.refusal.is_none());
        let names: Vec<&str> = plan.targets.iter().map(|t| t.name.as_str()).collect();
        assert_eq!(names, ["bin", "usr", "etc", "var"]);
        assert!(plan.total_bytes() > 0);
    }

    #[test]
    fn an_entry_that_a_live_mount_uses_stays() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        // A carried fstab bind-mounts the old /srv somewhere, and something
        // is mounted inside the old /opt.
        fs::create_dir_all(layout.physical_root.join("srv/www")).unwrap();
        fs::create_dir_all(layout.physical_root.join("opt/disk")).unwrap();
        let info = format!(
            "{}30 23 252:3 /srv/www /var/www rw - ext4 /dev/vda3 rw\n\
             31 22 8:1 / {}/opt/disk rw - vfat /dev/vda1 rw\n",
            mountinfo(&layout),
            layout.physical_root.display()
        );
        let plan = plan(&layout, OSTREE_CMDLINE, &info).unwrap();
        let names: Vec<&str> = plan.targets.iter().map(|t| t.name.as_str()).collect();
        assert!(
            !names.contains(&"srv") && !names.contains(&"opt"),
            "{names:?}"
        );
        let kept: Vec<&str> = plan.kept.iter().map(|(n, _)| n.as_str()).collect();
        assert_eq!(kept, ["opt", "srv"]);
    }

    #[test]
    fn btrfs_subvolume_roots_are_compared_below_the_physical_root() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let sysroot = layout.physical_root.display();
        // Fedora: the physical root is subvolume /root; /home is its own
        // subvolume /home, which is not inside /root/home.
        let info = format!(
            "22 1 0:30 /root {sysroot} rw - btrfs /dev/vda3 rw\n\
             24 23 0:30 /home /var/home rw - btrfs /dev/vda3 rw\n\
             25 23 0:30 /root/etc /mnt/oldetc rw - btrfs /dev/vda3 rw\n"
        );
        let plan = plan(&layout, OSTREE_CMDLINE, &info).unwrap();
        let names: Vec<&str> = plan.targets.iter().map(|t| t.name.as_str()).collect();
        assert_eq!(names, ["bin", "usr", "var"]);
        assert_eq!(plan.kept[0].0, "etc");
    }

    #[test]
    fn refuses_without_an_ostree_boot_or_a_snapshot() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let info = mountinfo(&layout);
        assert!(
            plan(&layout, "root=UUID=1 rw", &info)
                .unwrap()
                .refusal
                .is_some()
        );
        fs::remove_dir_all(&layout.state_dir).unwrap();
        let refused = plan(&layout, OSTREE_CMDLINE, &info).unwrap();
        assert!(refused.refusal.is_some() && refused.targets.is_empty());
        assert!(execute(&layout, &refused, || {}).is_err());
    }

    #[test]
    fn execute_deletes_the_old_system_and_its_boot_entry_only() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let entries = layout.boot_root.join("loader/entries");
        fs::create_dir_all(&entries).unwrap();
        fs::write(entries.join(ROLLBACK_ENTRY), "title Previous system\n").unwrap();
        fs::write(entries.join("ostree-1.conf"), "title Bluefin\n").unwrap();
        fs::create_dir_all(layout.boot_root.join(ROLLBACK_DIR)).unwrap();
        fs::write(layout.boot_root.join(ROLLBACK_DIR).join("vmlinuz"), "k").unwrap();

        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        let outcome = execute(&layout, &plan, || {}).unwrap();
        assert_eq!(outcome.deleted, ["bin", "usr", "etc", "var"]);
        let sysroot = &layout.physical_root;
        for gone in ["bin", "usr", "etc", "var"] {
            assert!(fs::symlink_metadata(sysroot.join(gone)).is_err(), "{gone}");
        }
        assert_eq!(
            fs::read_to_string(sysroot.join("home/user/notes.txt")).unwrap(),
            "keep me"
        );
        for kept in ["ostree/repo", "boot", "mnt/data"] {
            assert!(sysroot.join(kept).is_dir(), "{kept}");
        }
        assert!(!entries.join(ROLLBACK_ENTRY).exists());
        assert!(entries.join("ostree-1.conf").exists());
        assert!(!layout.boot_root.join(ROLLBACK_DIR).exists());
        assert!(!layout.state_dir.exists());
    }

    #[test]
    fn grub_custom_cfg_loses_only_the_rollback_entry() {
        let content = format!(
            "menuentry 'Mine' --id mine {{\n    linux /a\n}}\n\
             menuentry 'Previous system (Ubuntu)' --id {ROLLBACK_ENTRY_ID} {{\n    linux /b\n    initrd /c\n}}\n\
             ### BEGIN bootc-rebase entry selection ###\nset x=1\n### END bootc-rebase entry selection ###\n"
        );
        let out = String::from_utf8(without_rollback_menuentry(content.as_bytes())).unwrap();
        assert!(!out.contains(ROLLBACK_ENTRY_ID));
        assert!(out.contains("--id mine") && out.contains("linux /a"));
        assert!(out.contains("### BEGIN bootc-rebase entry selection ###"));
        assert!(!out.contains("linux /b"));
    }

    #[test]
    fn json_plan_lists_a_populated_srv_with_its_size() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        fs::create_dir_all(layout.physical_root.join("srv/www")).unwrap();
        fs::write(layout.physical_root.join("srv/www/index.html"), "site").unwrap();
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        let json = plan.to_json("Ubuntu 24.04 LTS", &Err("no entries".into()));
        assert_eq!(json["old_system"], "Ubuntu 24.04 LTS");
        assert!(json["refusal"].is_null());
        assert_eq!(json["total_bytes"], plan.total_bytes());
        let delete = json["delete"].as_array().unwrap();
        let srv = delete.iter().find(|t| t["path"] == "/srv").unwrap();
        assert!(srv["bytes"].as_u64().unwrap() > 0);
        assert!(!delete.iter().any(|t| t["path"] == "/home"));
        assert!(!json["firmware"].as_array().unwrap().is_empty());
        assert!(layout.physical_root.join("srv/www/index.html").exists());
    }

    #[test]
    fn json_plan_of_a_refusal_says_why_and_lists_nothing() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let plan = plan(&layout, "root=UUID=1 rw", &mountinfo(&layout)).unwrap();
        let json = plan.to_json("", &Err("not read".into()));
        assert!(!json["refusal"].as_str().unwrap().is_empty());
        assert_eq!(json["delete"].as_array().unwrap().len(), 0);
        assert!(json["old_system"].is_null());
        assert!(execute(&layout, &plan, || {}).is_err());
        assert!(layout.physical_root.join("usr/bin/bash").exists());
    }

    /// Plan and run again, as "Remove" does after a stop.
    fn remove_again(layout: &Layout) {
        let plan = plan(layout, OSTREE_CMDLINE, &mountinfo(layout)).unwrap();
        execute(layout, &plan, || {}).unwrap();
        assert!(fs::symlink_metadata(layout.physical_root.join("usr")).is_err());
        assert!(!layout.state_dir.exists());
    }

    fn with_boot_entries(layout: &Layout) -> (PathBuf, PathBuf) {
        let entry = layout.boot_root.join("loader/entries").join(ROLLBACK_ENTRY);
        let custom = layout.boot_root.join("grub2/custom.cfg");
        for path in [&entry, &custom] {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
        }
        fs::write(&entry, "title Previous system\n").unwrap();
        let menu = format!("menuentry 'Old' --id {ROLLBACK_ENTRY_ID} {{\n}}\n# mine\n");
        fs::write(&custom, menu).unwrap();
        (entry, custom)
    }

    #[test]
    fn a_second_run_finishes_after_a_stop_at_each_boundary() {
        type Stop = fn(&Layout);
        let stops: [Stop; 4] = [
            // Some directories gone, one partly deleted.
            |l| {
                fs::remove_file(l.physical_root.join("bin")).unwrap();
                fs::remove_file(l.physical_root.join("usr/bin/bash")).unwrap();
            },
            // All directories gone.
            |l| {
                for name in ["usr", "etc", "var"] {
                    fs::remove_dir_all(l.physical_root.join(name)).unwrap();
                }
            },
            // The boot entry gone too.
            |l| fs::remove_file(l.boot_root.join("loader/entries").join(ROLLBACK_ENTRY)).unwrap(),
            // The state directory partly deleted: the snapshot goes last.
            |l| fs::remove_dir_all(l.state_dir.join("artifacts")).unwrap(),
        ];
        for stop in stops {
            let tmp = tempdir().unwrap();
            let layout = old_system(tmp.path());
            with_boot_entries(&layout);
            fs::create_dir_all(layout.state_dir.join("artifacts")).unwrap();
            stop(&layout);
            remove_again(&layout);
        }
    }

    #[test]
    fn the_boot_menu_drops_the_old_system_before_its_files_go() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let (entry, custom) = with_boot_entries(&layout);
        let mut plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        // Stop the run at the first old-system delete.
        plan.targets.insert(
            0,
            Target {
                name: "home".into(),
                bytes: 0,
            },
        );
        assert!(execute(&layout, &plan, || {}).is_err());
        assert!(layout.physical_root.join("usr/bin/bash").is_file());
        assert!(!entry.exists());
        assert_eq!(fs::read_to_string(custom).unwrap(), "# mine\n");
    }

    #[test]
    fn firmware_entries_go_while_a_second_run_is_still_possible() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        let mut could_run_again = false;
        execute(&layout, &plan, || could_run_again = applies(&layout)).unwrap();
        assert!(could_run_again && !applies(&layout));
    }

    #[test]
    fn the_snapshot_outlives_a_failed_state_delete() {
        use std::os::unix::fs::PermissionsExt;
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let locked = layout.state_dir.join("artifacts");
        fs::create_dir(&locked).unwrap();
        fs::write(locked.join("vmlinuz"), "k").unwrap();
        fs::set_permissions(&locked, fs::Permissions::from_mode(0o500)).unwrap();
        // Root ignores the mode, and then the delete just succeeds.
        if forget_state(&layout.state_dir).is_err() {
            assert!(applies(&layout));
            fs::set_permissions(&locked, fs::Permissions::from_mode(0o700)).unwrap();
        }
    }

    #[test]
    fn a_failed_grub_rewrite_leaves_the_old_file_and_a_second_run_works() {
        use std::os::unix::fs::PermissionsExt;
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let (_, custom) = with_boot_entries(&layout);
        fs::set_permissions(&custom, fs::Permissions::from_mode(0o700)).unwrap();
        let before = fs::read_to_string(&custom).unwrap();
        // The temporary file cannot be written, and no delete would help.
        let blocker = custom.with_extension("cfg.tmp");
        fs::create_dir(&blocker).unwrap();
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        assert!(execute(&layout, &plan, || {}).is_err());
        assert_eq!(fs::read_to_string(&custom).unwrap(), before);
        assert!(layout.physical_root.join("usr/bin/bash").is_file());
        assert!(applies(&layout));

        fs::remove_dir(&blocker).unwrap();
        // A half-written temporary file from a power cut does not block.
        fs::write(&blocker, "half").unwrap();
        remove_again(&layout);
        assert_eq!(fs::read_to_string(&custom).unwrap(), "# mine\n");
        let mode = fs::metadata(&custom).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o700);
        assert!(!blocker.exists());
    }

    #[test]
    fn a_full_boot_frees_the_kernel_copies_before_the_old_system_goes() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let (_, custom) = with_boot_entries(&layout);
        let copies = layout.boot_root.join(ROLLBACK_DIR);
        fs::create_dir_all(&copies).unwrap();
        fs::write(copies.join("vmlinuz"), "k").unwrap();
        let usr = layout.physical_root.join("usr/bin/bash");
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();

        // A /boot that stays full: nothing of the old system goes.
        let full = |_: &Path, _: &[u8]| Err(std::io::ErrorKind::StorageFull.into());
        assert!(execute_with(&layout, &plan, || {}, &full).is_err());
        assert!(usr.is_file() && applies(&layout));

        // A /boot that has room only once the copies are gone.
        fs::create_dir_all(&copies).unwrap();
        fs::write(copies.join("vmlinuz"), "k").unwrap();
        let full_until_freed = |path: &Path, content: &[u8]| {
            if copies.exists() {
                return Err(std::io::ErrorKind::StorageFull.into());
            }
            assert!(usr.is_file(), "the entry goes before the old system");
            replace_file(path, content)
        };
        execute_with(&layout, &plan, || {}, &full_until_freed).unwrap();
        assert_eq!(fs::read_to_string(&custom).unwrap(), "# mine\n");
        assert!(!usr.exists() && !applies(&layout));
    }

    #[test]
    fn a_full_disk_leaves_the_menu_whole_and_no_temporary_file() {
        let tmp = tempdir().unwrap();
        let custom = tmp.path().join("custom.cfg");
        fs::write(&custom, "old\n").unwrap();
        let temporary = tmp_beside(&custom);
        // Every write to /dev/full fails with "no space left".
        std::os::unix::fs::symlink("/dev/full", &temporary).unwrap();
        let error = replace_file(&custom, b"new\n").unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::StorageFull);
        assert_eq!(fs::read_to_string(&custom).unwrap(), "old\n");
        assert!(fs::symlink_metadata(&temporary).is_err());
    }

    #[test]
    fn a_menu_that_cannot_be_read_deletes_nothing() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        fs::create_dir_all(layout.boot_root.join("grub2/custom.cfg")).unwrap();
        let plan = plan(&layout, OSTREE_CMDLINE, &mountinfo(&layout)).unwrap();
        assert!(execute(&layout, &plan, || {}).is_err());
        assert!(layout.physical_root.join("usr/bin/bash").is_file());
        assert!(applies(&layout));
    }

    #[test]
    fn a_menu_with_other_encodings_keeps_its_bytes() {
        let tmp = tempdir().unwrap();
        let layout = old_system(tmp.path());
        let (_, custom) = with_boot_entries(&layout);
        let mut menu = fs::read(&custom).unwrap();
        menu.extend_from_slice(b"# caf\xe9\r\n");
        fs::write(&custom, menu).unwrap();
        remove_again(&layout);
        assert_eq!(fs::read(&custom).unwrap(), b"# mine\n# caf\xe9\r\n");
    }
}
