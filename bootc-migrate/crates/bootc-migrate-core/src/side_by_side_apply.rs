//! The executor of the set-up step of the move beside the old system (#889,
//! step 3 of docs/side-by-side.md).
//!
//! [`run`] reads the disk with [`observe`], asks [`next_step`] what comes next,
//! does that one action and reads the disk again, until the planner says the
//! step is done. It stops at once when the planner refuses, when a command
//! fails, and when an action leaves the disk in a state that asks for an action
//! that already ran in this call: no action runs twice.
//!
//! Every command, the LUKS passphrase and the install go through an
//! [`Executor`], so tests need no root and no disk. [`Live`] runs the real
//! commands. It is tested against fake runners only and has **not run against
//! a real disk**. Nothing calls it yet. [`Live`] installs only when it has an
//! [`InstallConfig`] ([`Live::with_install`]).

use std::fmt;
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};

use serde::Deserialize;

use crate::side_by_side_observe::{Devices, Host, Output, System, observe};
use crate::side_by_side_resume::{Action, Partition, SavedPlan, Step, next_step, same_id};

/// The LUKS passphrase of the old root. It is not shown by `Debug` and it is
/// overwritten when it is dropped.
pub struct Passphrase(Vec<u8>);

impl Passphrase {
    /// `bytes` is the passphrase as typed, without a newline.
    pub fn new(bytes: Vec<u8>) -> Self {
        Self(bytes)
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.0
    }
}

impl fmt::Debug for Passphrase {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Passphrase(..)")
    }
}

impl Drop for Passphrase {
    fn drop(&mut self) {
        self.0.fill(0);
    }
}

/// What the executor needs of the computer, on top of what the readers need.
pub trait Executor: Host {
    /// Run a command and feed `input` to its standard input. `None`: it could
    /// not be run.
    fn run_with_input(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output>;
    /// The passphrase of the old root. `None`: it is not known.
    fn passphrase(&self) -> Option<Passphrase>;
    /// `Action::Install`: format the two new partitions, hide the old ESP, run
    /// `bootc install` on them and write the install record at `dev.record`.
    /// `esp` and `root` are partition GUIDs.
    fn install(&self, dev: &Devices, esp: &str, root: &str) -> Result<(), String>;
    /// Write the file that says the install is complete, atomically.
    fn write_install_record(&self, path: &Path) -> Result<(), String>;
}

/// Why [`run`] stopped before the end.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ApplyError {
    /// The planner refused, or the plan is not a valid one.
    Refused(String),
    /// An action could not be done. It may have changed the disk in part.
    Failed { action: Action, why: String },
    /// An action was done, and the disk still asks for an action that ran in
    /// this call.
    Stalled(Action),
}

impl fmt::Display for ApplyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Refused(why) => write!(f, "the move stops: {why}"),
            Self::Failed { action, why } => write!(f, "{action:?} failed: {why}"),
            Self::Stalled(action) => write!(
                f,
                "{action:?} ran, and the disk still asks for it or for an earlier action"
            ),
        }
    }
}

impl std::error::Error for ApplyError {}

/// A partition table that holds a GPT can be written at most this large.
const MAX_PLAN_BYTES: u64 = 1024 * 1024;

/// GPT partition type of an EFI system partition.
const ESP_TYPE: &str = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B";
/// GPT partition type of "Linux filesystem data". The new root is a LUKS
/// container, which the discoverable-partition types do not describe.
const ROOT_TYPE: &str = "0FC63DAF-8483-4772-8E79-3D69D8477DE4";

/// Run the actions of the set-up step until the planner says it is done.
/// Returns the actions it ran, in order: none when nothing was left to do.
pub fn run(
    host: &dyn Executor,
    plan: &SavedPlan,
    dev: &Devices,
) -> Result<Vec<Action>, ApplyError> {
    let mut done: Vec<Action> = Vec::new();
    loop {
        match next_step(plan, &observe(host, plan, dev)) {
            Step::Done => return Ok(done),
            Step::Refused(why) => return Err(ApplyError::Refused(why)),
            Step::Next(action) => {
                // The disk changes with each action, so a repeat means that
                // the action did not do what it should. Try nothing twice.
                if done.contains(&action) {
                    return Err(ApplyError::Stalled(action));
                }
                if let Err(why) = apply_action(host, dev, &action) {
                    return Err(ApplyError::Failed { action, why });
                }
                done.push(action);
            }
        }
    }
}

/// Do one action. An action that needs the disk's sector size refuses, before
/// any change, a size that the sector size does not divide.
pub fn apply_action(host: &dyn Executor, dev: &Devices, action: &Action) -> Result<(), String> {
    let name = mapping_name(dev.mapping)?;
    match action {
        Action::ShrinkFilesystem { fs_mib } => {
            // Exit 1 is "errors corrected", which is what `-y` is for.
            command(host, "e2fsck", &["-f", "-y", dev.mapping], &[0, 1])?;
            command(
                host,
                "resize2fs",
                &[dev.mapping, &format!("{fs_mib}M")],
                &[0],
            )?;
        }
        Action::ShrinkMapping { sectors } => {
            let passphrase = need_passphrase(host)?;
            let size = sectors.to_string();
            let args = ["resize", "--key-file", "-", "--size", &size, name];
            input_command(host, "cryptsetup", &args, passphrase.as_bytes())?;
        }
        Action::ShrinkPartition { id, sectors } => {
            shrink_partition(host, dev, name, id, *sectors)?;
        }
        Action::AddEsp(new) => add_partition(host, dev.disk, new, ESP_TYPE)?,
        Action::AddRoot(new) => add_partition(host, dev.disk, new, ROOT_TYPE)?,
        Action::Install { esp, root } => host.install(dev, esp, root)?,
    }
    Ok(())
}

/// The name that `cryptsetup` takes for `/dev/mapper/<name>`.
fn mapping_name(mapping: &str) -> Result<&str, String> {
    mapping
        .strip_prefix("/dev/mapper/")
        .filter(|name| !name.is_empty() && !name.contains('/'))
        .ok_or_else(|| format!("{mapping} is not a device mapper node"))
}

fn need_passphrase(host: &dyn Executor) -> Result<Passphrase, String> {
    host.passphrase()
        .ok_or_else(|| "the passphrase of the old root is not known".to_string())
}

/// The last words of what a command said, for a message.
fn tail(text: &str) -> String {
    let text = text.trim();
    let mut start = text.len().saturating_sub(300);
    while !text.is_char_boundary(start) {
        start += 1;
    }
    text[start..].to_string()
}

fn finished(
    program: &str,
    args: &[&str],
    out: Option<Output>,
    ok: &[i32],
) -> Result<Output, String> {
    let shown = format!("{program} {}", args.first().copied().unwrap_or_default());
    let out = out.ok_or_else(|| format!("{program} could not be run"))?;
    match out.code {
        Some(code) if ok.contains(&code) => Ok(out),
        Some(code) => Err(format!(
            "{} failed with {code}: {}",
            shown.trim(),
            tail(&out.stderr)
        )),
        None => Err(format!("{} was ended by a signal", shown.trim())),
    }
}

/// A command that must end with one of the codes in `ok`.
fn command(
    host: &dyn Executor,
    program: &str,
    args: &[&str],
    ok: &[i32],
) -> Result<Output, String> {
    finished(program, args, host.run(program, args), ok)
}

/// A command with input, that must end with code 0.
fn input_command(
    host: &dyn Executor,
    program: &str,
    args: &[&str],
    input: &[u8],
) -> Result<Output, String> {
    finished(
        program,
        args,
        host.run_with_input(program, args, input),
        &[0],
    )
}

/// One partition as `sfdisk --json` lists it, in the table's sectors.
#[derive(Deserialize)]
struct Entry {
    node: String,
    start: u64,
    uuid: Option<String>,
    #[serde(rename = "type")]
    kind: Option<String>,
}

#[derive(Deserialize)]
struct Listing {
    partitiontable: Table,
}

#[derive(Deserialize)]
struct Table {
    label: String,
    unit: String,
    sectorsize: Option<u64>,
    #[serde(default)]
    partitions: Vec<Entry>,
}

/// The table of `disk`, and the sector size in units of 512 bytes.
fn read_table(host: &dyn Executor, disk: &str) -> Result<(Table, u64), String> {
    let out = command(host, "sfdisk", &["--json", disk], &[0])?;
    let table = serde_json::from_str::<Listing>(&out.stdout)
        .map_err(|e| format!("the partition table of {disk} could not be read: {e}"))?
        .partitiontable;
    let scale = table
        .sectorsize
        .filter(|s| *s != 0 && s % 512 == 0)
        .map(|s| s / 512)
        .filter(|_| table.label == "gpt" && table.unit == "sectors")
        .ok_or_else(|| format!("the partition table of {disk} is not a GPT with a sector size"))?;
    Ok((table, scale))
}

/// From 512-byte sectors to the table's.
fn to_table_sectors(sectors: u64, scale: u64, what: &str) -> Result<u64, String> {
    if sectors.is_multiple_of(scale) {
        Ok(sectors / scale)
    } else {
        Err(format!(
            "{what} of {sectors} sectors is not a multiple of the disk's sector size"
        ))
    }
}

/// Whether `id` is a GPT GUID. It goes into an `sfdisk` script, so it must be
/// nothing else.
fn is_guid(id: &str) -> bool {
    id.len() == 36
        && id.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        })
}

fn add_partition(
    host: &dyn Executor,
    disk: &str,
    new: &Partition,
    kind: &str,
) -> Result<(), String> {
    if !is_guid(&new.id) {
        return Err(format!("{:?} is not a partition GUID", new.id));
    }
    let (_, scale) = read_table(host, disk)?;
    let start = to_table_sectors(new.start, scale, "the start")?;
    let size = to_table_sectors(new.sectors, scale, "the size")?;
    let script = format!("start={start}, size={size}, uuid={}, type={kind}\n", new.id);
    input_command(
        host,
        "sfdisk",
        &["--no-reread", "--append", disk],
        script.as_bytes(),
    )?;
    reread(host, disk)
}

/// Tell the kernel of the new table.
fn reread(host: &dyn Executor, disk: &str) -> Result<(), String> {
    command(host, "partx", &["-u", disk], &[0])?;
    command(host, "udevadm", &["settle"], &[0])?;
    Ok(())
}

/// The number of the partition at `node` on `disk`.
fn partition_number(node: &str, disk: &str) -> Result<u32, String> {
    node.strip_prefix(disk)
        .filter(|rest| !rest.is_empty())
        .map(|rest| rest.trim_start_matches('p'))
        .filter(|digits| !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|digits| digits.parse::<u32>().ok())
        .filter(|n| *n != 0)
        .ok_or_else(|| format!("the number of {node} cannot be read"))
}

fn shrink_partition(
    host: &dyn Executor,
    dev: &Devices,
    name: &str,
    id: &str,
    sectors: u64,
) -> Result<(), String> {
    let (table, scale) = read_table(host, dev.disk)?;
    let entry = table
        .partitions
        .iter()
        .find(|p| p.uuid.as_deref().is_some_and(|u| same_id(u, id)))
        .ok_or_else(|| format!("partition {id} is not in the partition table"))?;
    let number = partition_number(&entry.node, dev.disk)?;
    let size = to_table_sectors(sectors, scale, "the size")?;
    let script = format!("start={}, size={size}\n", entry.start);
    // The kernel does not take a new table while the partition is in use.
    let was_open = match host.exists(Path::new(dev.mapping)) {
        Some(open) => open,
        None => return Err(format!("it is not known whether {} is open", dev.mapping)),
    };
    // Every read that needs the passphrase comes before the first change.
    let passphrase = need_passphrase(host)?;
    if was_open {
        command(host, "cryptsetup", &["close", name], &[0])?;
    }
    let written = input_command(
        host,
        "sfdisk",
        &["--no-reread", "-N", &number.to_string(), dev.disk],
        script.as_bytes(),
    )
    .map(drop)
    .and_then(|()| reread(host, dev.disk));
    // The next read needs the mapping, also when the write failed.
    let reopened = if was_open {
        input_command(
            host,
            "cryptsetup",
            &["open", "--key-file", "-", &entry.node, name],
            passphrase.as_bytes(),
        )
        .map(drop)
    } else {
        Ok(())
    };
    match (written, reopened) {
        (Ok(()), reopened) => reopened,
        (Err(why), Ok(())) => Err(why),
        (Err(why), Err(also)) => Err(format!(
            "{why}; and the mapping was not opened again: {also}"
        )),
    }
}

/// What the install needs besides the two partitions.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InstallConfig {
    /// The image that `bootc install` installs. It must be in the local
    /// container storage already.
    pub target_image: String,
    /// The name of the new root's LUKS mapping, for `/dev/mapper/<name>`.
    pub new_mapper: String,
    /// Where the new root is mounted while `bootc install` runs.
    pub mount_dir: String,
    /// Kernel arguments on top of the one that unlocks the new root.
    pub extra_kargs: Vec<String>,
}

/// A name that is safe as an argument: no option, no path, no space.
fn is_plain_name(name: &str) -> bool {
    !name.is_empty()
        && !matches!(name, "." | "..")
        && !name.starts_with('-')
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
}

/// A value that is one argument of a command: not empty, not an option, and
/// no space or control character.
fn is_plain_arg(value: &str) -> bool {
    !value.is_empty()
        && !value.starts_with('-')
        && !value.chars().any(|c| c.is_whitespace() || c.is_control())
}

/// A directory that goes into a comma-separated `--mount` option: absolute,
/// without a comma, a space or a control character, and without an empty,
/// `.` or `..` component.
fn is_mount_dir(dir: &str) -> bool {
    let trimmed = dir.trim_end_matches('/');
    !dir.chars()
        .any(|c| c == ',' || c.is_whitespace() || c.is_control())
        && trimmed
            .strip_prefix('/')
            .is_some_and(|rest| rest.split('/').all(|c| !matches!(c, "" | "." | "..")))
}

impl InstallConfig {
    fn check(&self) -> Result<(), String> {
        if !is_plain_arg(&self.target_image) {
            return Err(format!("{:?} is not an image name", self.target_image));
        }
        if !is_plain_name(&self.new_mapper) {
            return Err(format!("{:?} is not a mapping name", self.new_mapper));
        }
        if !is_mount_dir(&self.mount_dir) {
            return Err(format!("{:?} is not a mount directory", self.mount_dir));
        }
        if let Some(karg) = self.extra_kargs.iter().find(|k| !is_plain_arg(k)) {
            return Err(format!("{karg:?} is not a kernel argument"));
        }
        Ok(())
    }
}

/// The nodes of the new partitions, and the numbers of the other ESPs.
struct InstallTargets {
    esp: String,
    root: String,
    old_esps: Vec<u32>,
}

fn install_targets(
    host: &dyn Executor,
    disk: &str,
    esp: &str,
    root: &str,
) -> Result<InstallTargets, String> {
    let (table, _) = read_table(host, disk)?;
    let node_of = |id: &str, what: &str| {
        table
            .partitions
            .iter()
            .find(|p| p.uuid.as_deref().is_some_and(|u| same_id(u, id)))
            .map(|p| p.node.clone())
            .ok_or_else(|| format!("the new {what} {id} is not in the partition table"))
    };
    let mut old_esps = Vec::new();
    for entry in &table.partitions {
        let is_esp = entry
            .kind
            .as_deref()
            .is_some_and(|k| k.eq_ignore_ascii_case(ESP_TYPE));
        let is_new = entry.uuid.as_deref().is_some_and(|u| same_id(u, esp));
        if is_esp && !is_new {
            old_esps.push(partition_number(&entry.node, disk)?);
        }
    }
    Ok(InstallTargets {
        esp: node_of(esp, "ESP")?,
        root: node_of(root, "root")?,
        old_esps,
    })
}

/// `Action::Install`: the new root and ESP are formatted, `bootc install` runs
/// on them with the old ESPs hidden from the kernel, and the record is written
/// only when everything was cleaned up. Every refusal comes before the first
/// change. After the LUKS container is opened, the hidden ESPs, the mounts and
/// the mapping are put back also when the install fails.
fn install_beside(
    host: &dyn Executor,
    dev: &Devices,
    config: &InstallConfig,
    esp: &str,
    root: &str,
) -> Result<(), String> {
    config.check()?;
    if !is_guid(esp) || !is_guid(root) {
        return Err("the new partitions are not named by GUIDs".into());
    }
    if same_id(esp, root) {
        return Err("the new ESP and the new root are the same partition".into());
    }
    let passphrase = need_passphrase(host)?;
    let targets = install_targets(host, dev.disk, esp, root)?;
    let mapping = format!("/dev/mapper/{}", config.new_mapper);
    match host.exists(Path::new(&mapping)) {
        Some(false) => {}
        Some(true) => return Err(format!("{mapping} exists already")),
        None => return Err(format!("it is not known whether {mapping} exists")),
    }
    input_command(
        host,
        "cryptsetup",
        &[
            "luksFormat",
            "--batch-mode",
            "--type",
            "luks2",
            "--key-file",
            "-",
            &targets.root,
        ],
        passphrase.as_bytes(),
    )?;
    input_command(
        host,
        "cryptsetup",
        &["open", "--key-file", "-", &targets.root, &config.new_mapper],
        passphrase.as_bytes(),
    )?;
    drop(passphrase);

    let mut mounted = Mounts::default();
    let installed = install_opened(host, dev, config, &targets, &mapping, &mut mounted);
    let cleaned = mounted.undo(host, dev.disk, config);
    match (installed, cleaned) {
        (Ok(()), Ok(())) => host.write_install_record(dev.record),
        (Err(why), Ok(())) => Err(why),
        (Ok(()), Err(why)) => Err(format!("the install ran, and the clean-up failed: {why}")),
        (Err(why), Err(also)) => Err(format!("{why}; and the clean-up failed: {also}")),
    }
}

/// What [`install_opened`] changed, for the clean-up.
#[derive(Default)]
struct Mounts {
    hidden: Vec<u32>,
    root: bool,
    boot: bool,
}

impl Mounts {
    /// Put everything back. It goes on after a failure and reports all of them.
    fn undo(&self, host: &dyn Executor, disk: &str, config: &InstallConfig) -> Result<(), String> {
        let mut failed: Vec<String> = Vec::new();
        let mut note = |step: Result<Output, String>| {
            if let Err(why) = step {
                failed.push(why);
            }
        };
        for number in &self.hidden {
            let number = number.to_string();
            note(command(host, "partx", &["-a", "--nr", &number, disk], &[0]));
        }
        if !self.hidden.is_empty() {
            note(command(host, "udevadm", &["settle"], &[0]));
        }
        let dir = config.mount_dir.trim_end_matches('/');
        if self.boot {
            note(command(host, "umount", &[&format!("{dir}/boot")], &[0]));
        }
        if self.root {
            note(command(host, "umount", &[dir], &[0]));
        }
        note(command(
            host,
            "cryptsetup",
            &["close", &config.new_mapper],
            &[0],
        ));
        if failed.is_empty() {
            Ok(())
        } else {
            Err(failed.join("; "))
        }
    }
}

fn install_opened(
    host: &dyn Executor,
    dev: &Devices,
    config: &InstallConfig,
    targets: &InstallTargets,
    mapping: &str,
    mounted: &mut Mounts,
) -> Result<(), String> {
    let uuid = command(host, "cryptsetup", &["luksUUID", &targets.root], &[0])?
        .stdout
        .trim()
        .to_string();
    if !is_guid(&uuid) {
        return Err(format!("{uuid:?} is not the UUID of the new root"));
    }
    command(host, "mkfs.btrfs", &["-f", mapping], &[0])?;
    command(host, "mkfs.vfat", &["-F32", &targets.esp], &[0])?;
    let dir = config.mount_dir.trim_end_matches('/');
    let boot = format!("{dir}/boot");
    command(host, "mkdir", &["-p", dir], &[0])?;
    command(host, "mount", &[mapping, dir], &[0])?;
    mounted.root = true;
    // The boot directory is made on the new root, below its mount point.
    command(host, "mkdir", &["-p", &boot], &[0])?;
    command(host, "mount", &[&targets.esp, &boot], &[0])?;
    mounted.boot = true;
    for number in &targets.old_esps {
        command(
            host,
            "partx",
            &["-d", "--nr", &number.to_string(), dev.disk],
            &[0],
        )?;
        mounted.hidden.push(*number);
    }
    if !targets.old_esps.is_empty() {
        command(host, "udevadm", &["settle"], &[0])?;
    }
    let mount = format!("type=bind,src={dir},dst=/target,bind-propagation=rslave");
    let unlock = format!("rd.luks.name={uuid}=root");
    let mut args: Vec<&str> = vec![
        "run",
        "--pull=never",
        "--rm",
        "--privileged",
        "--pid=host",
        "--security-opt",
        "label=disable",
        "-v",
        "/dev:/dev",
        "-v",
        "/sys:/sys",
        "-v",
        "/var/tmp:/var/tmp",
        "-v",
        "/var/lib/containers:/var/lib/containers",
        "--mount",
        &mount,
        &config.target_image,
        "bootc",
        "install",
        "to-filesystem",
        "--composefs-backend",
        "--bootloader",
        "systemd",
        "--generic-image",
        "--skip-fetch-check",
        "--karg",
        &unlock,
    ];
    for karg in &config.extra_kargs {
        args.push("--karg");
        args.push(karg);
    }
    args.push("/target");
    command(host, "podman", &args, &[0])?;
    Ok(())
}

/// Write the install record: a private temporary file next to it, synced and
/// renamed, and then the directory synced.
fn write_record(path: &Path) -> Result<(), String> {
    let dir = path
        .parent()
        .filter(|d| !d.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let failed = |what: &str, e: std::io::Error| format!("{what} {}: {e}", path.display());
    let mut file = tempfile::NamedTempFile::new_in(dir).map_err(|e| failed("cannot write", e))?;
    file.write_all(b"installed\n")
        .and_then(|()| file.as_file().sync_all())
        .map_err(|e| failed("cannot write", e))?;
    file.persist(path)
        .map_err(|e| failed("cannot save", e.error))?;
    std::fs::File::open(dir)
        .and_then(|d| d.sync_all())
        .map_err(|e| failed("cannot sync the directory of", e))
}

/// Save the plan as JSON. The write is atomic and never replaces a saved plan:
/// the plan is made once, on the untouched disk.
pub fn save_plan(path: &Path, plan: &SavedPlan) -> Result<(), String> {
    plan.check()?;
    let text = serde_json::to_string_pretty(plan).map_err(|e| e.to_string())?;
    let dir = path
        .parent()
        .filter(|d| !d.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let failed = |what: &str, e: std::io::Error| format!("{what} {}: {e}", path.display());
    // A temporary file next to the plan, so that the rename stays on one
    // filesystem. It is private, and it is removed when anything fails.
    let mut file = tempfile::NamedTempFile::new_in(dir).map_err(|e| failed("cannot write", e))?;
    file.write_all(text.as_bytes())
        .and_then(|()| file.write_all(b"\n"))
        .and_then(|()| file.as_file().sync_all())
        .map_err(|e| failed("cannot write", e))?;
    file.persist_noclobber(path).map_err(|e| {
        if e.error.kind() == std::io::ErrorKind::AlreadyExists {
            format!("a plan is saved at {} already", path.display())
        } else {
            failed("cannot save", e.error)
        }
    })?;
    // The rename is on disk only when its directory is.
    std::fs::File::open(dir)
        .and_then(|d| d.sync_all())
        .map_err(|e| failed("cannot sync the directory of", e))
}

/// Load a saved plan, and refuse one that is not valid.
pub fn load_plan(path: &Path) -> Result<SavedPlan, String> {
    let failed = |what: &str, e: &dyn fmt::Display| format!("{what} {}: {e}", path.display());
    let file = std::fs::File::open(path).map_err(|e| failed("cannot read", &e))?;
    let mut text = String::new();
    file.take(MAX_PLAN_BYTES + 1)
        .read_to_string(&mut text)
        .map_err(|e| failed("cannot read", &e))?;
    if text.len() as u64 > MAX_PLAN_BYTES {
        return Err(format!("{} is too large for a plan", path.display()));
    }
    let plan: SavedPlan = serde_json::from_str(&text).map_err(|e| failed("not a plan:", &e))?;
    plan.check()
        .map_err(|why| format!("the plan at {} is not valid: {why}", path.display()))?;
    Ok(plan)
}

/// The real computer. [`Executor::install`] refuses until [`Live`] has an
/// [`InstallConfig`].
#[derive(Debug)]
pub struct Live {
    passphrase: Passphrase,
    install: Option<InstallConfig>,
}

impl Live {
    pub fn new(passphrase: Passphrase) -> Self {
        Self {
            passphrase,
            install: None,
        }
    }

    pub fn with_install(passphrase: Passphrase, install: InstallConfig) -> Self {
        Self {
            passphrase,
            install: Some(install),
        }
    }
}

impl Host for Live {
    fn run(&self, program: &str, args: &[&str]) -> Option<Output> {
        System.run(program, args)
    }

    fn exists(&self, path: &Path) -> Option<bool> {
        System.exists(path)
    }
}

impl Executor for Live {
    fn run_with_input(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output> {
        let mut child = Command::new(program)
            .args(args)
            .env("LC_ALL", "C")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .ok()?;
        // The input is short, so it fits the pipe. Closing it ends the input.
        let mut stdin = child.stdin.take()?;
        let written = stdin.write_all(input);
        drop(stdin);
        let out = child.wait_with_output().ok()?;
        // A command that stopped reading is judged by its own exit status.
        if written.is_err() && out.status.success() {
            return None;
        }
        Some(Output {
            code: out.status.code(),
            stdout: String::from_utf8_lossy(&out.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&out.stderr).into_owned(),
        })
    }

    fn passphrase(&self) -> Option<Passphrase> {
        Some(Passphrase::new(self.passphrase.as_bytes().to_vec()))
    }

    fn install(&self, dev: &Devices, esp: &str, root: &str) -> Result<(), String> {
        let config = self
            .install
            .as_ref()
            .ok_or("the install is not configured: there is no image to install")?;
        install_beside(self, dev, config, esp, root)
    }

    fn write_install_record(&self, path: &Path) -> Result<(), String> {
        write_record(path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::side_by_side::{MIB, SECTORS_PER_MIB};
    use crate::side_by_side_resume::NewPartition;
    use std::cell::RefCell;

    const GIB_SECTORS: u64 = 1024 * SECTORS_PER_MIB;
    const HEADER: u64 = 16 * SECTORS_PER_MIB;
    const START: u64 = 3_000_000;
    const RECORD: &str = "/boot/installed";
    const MAP: &str = "/dev/mapper/root";
    const ROOT: &str = "11111111-1111-4111-8111-111111111111";
    const ESP: &str = "22222222-2222-4222-8222-222222222222";
    const NEW: &str = "33333333-3333-4333-8333-333333333333";
    const OTHER: &str = "44444444-4444-4444-8444-444444444444";
    const PASS: &[u8] = b"correct horse";
    const ESP_TYPE: &str = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B";
    const ROOT_TYPE: &str = "0FC63DAF-8483-4772-8E79-3D69D8477DE4";

    fn plan() -> SavedPlan {
        SavedPlan::new(
            10 * 1024 * MIB,
            (100 * 1024 - 16) * MIB,
            100 * GIB_SECTORS - HEADER,
            Partition {
                id: ROOT.into(),
                start: START,
                sectors: 100 * GIB_SECTORS,
            },
            NewPartition {
                id: ESP.into(),
                sectors: 512 * SECTORS_PER_MIB,
            },
            NewPartition {
                id: NEW.into(),
                sectors: 8192 * SECTORS_PER_MIB,
            },
            vec![ROOT.into(), OTHER.into()],
        )
        .unwrap()
    }

    fn dev() -> Devices<'static> {
        Devices {
            disk: "/dev/vda",
            mapping: MAP,
            record: Path::new(RECORD),
        }
    }

    fn out(code: i32, stdout: &str) -> Option<Output> {
        Some(Output {
            code: Some(code),
            stdout: stdout.into(),
            stderr: String::new(),
        })
    }

    /// The disk behind the fake tools. Partition sizes are in 512-byte sectors.
    #[derive(Clone)]
    struct Disk {
        /// The table's sector size, in units of 512 bytes.
        scale: u64,
        parts: Vec<(String, u64, u64)>,
        types: Vec<(String, String)>,
        fs_bytes: u64,
        /// The size of the open mapping. `None`: it is closed.
        mapping: Option<u64>,
        installed: bool,
        /// A command that starts with the text ends with this code, or cannot
        /// be run.
        fail: Vec<(&'static str, Option<i32>)>,
        /// A command that starts with the text succeeds and changes nothing.
        noop: Vec<&'static str>,
    }

    impl Disk {
        fn untouched(scale: u64) -> Self {
            Self {
                scale,
                parts: vec![
                    (ROOT.into(), START, 100 * GIB_SECTORS),
                    (OTHER.into(), 2048, 1_000_000),
                ],
                types: vec![],
                fs_bytes: (100 * 1024 - 16) * MIB,
                mapping: Some(100 * GIB_SECTORS - HEADER),
                installed: false,
                fail: vec![],
                noop: vec![],
            }
        }
    }

    struct Fake {
        disk: RefCell<Disk>,
        /// Every command, as one line.
        log: RefCell<Vec<String>>,
        /// What each `sfdisk` that writes was given.
        scripts: RefCell<Vec<String>>,
        passphrase: Option<&'static [u8]>,
        install_fails: bool,
        install_noop: bool,
    }

    impl Fake {
        fn new(disk: Disk) -> Self {
            Self {
                disk: RefCell::new(disk),
                log: RefCell::default(),
                scripts: RefCell::default(),
                passphrase: Some(PASS),
                install_fails: false,
                install_noop: false,
            }
        }

        /// The commands that change something.
        fn writes(&self) -> Vec<String> {
            let reads = ["dumpe2fs", "blockdev", "sfdisk --json", "e2fsck -f -n"];
            self.log
                .borrow()
                .iter()
                .filter(|line| !reads.iter().any(|r| line.starts_with(r)))
                .cloned()
                .collect()
        }

        fn count(&self, prefix: &str) -> usize {
            self.log
                .borrow()
                .iter()
                .filter(|l| l.starts_with(prefix))
                .count()
        }

        fn exec(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output> {
            let key = format!("{program} {}", args.join(" "));
            self.log.borrow_mut().push(key.clone());
            let mut d = self.disk.borrow_mut();
            if let Some((_, code)) = d.fail.iter().find(|(p, _)| key.starts_with(p)) {
                return code.and_then(|c| out(c, ""));
            }
            if d.noop.iter().any(|p| key.starts_with(p)) {
                return out(0, "");
            }
            let scale = d.scale;
            let sfdisk_field = |script: &str, name: &str| -> String {
                let text = script.trim();
                text.split(", ")
                    .find_map(|f| f.strip_prefix(&format!("{name}=")))
                    .unwrap_or_default()
                    .to_string()
            };
            let script = String::from_utf8_lossy(input).into_owned();
            if key == "sfdisk --json /dev/vda" {
                let parts: Vec<String> = d
                    .parts
                    .iter()
                    .enumerate()
                    .map(|(i, (id, start, size))| {
                        let kind = d
                            .types
                            .iter()
                            .find(|(t, _)| t == id)
                            .map_or(ROOT_TYPE, |(_, k)| k);
                        format!(
                            r#"{{"node": "/dev/vda{}", "start": {}, "size": {}, "type": "{kind}", "uuid": "{}"}}"#,
                            i + 1,
                            start / scale,
                            size / scale,
                            id.to_ascii_uppercase()
                        )
                    })
                    .collect();
                return out(
                    0,
                    &format!(
                        r#"{{"partitiontable": {{"label": "gpt", "unit": "sectors", "sectorsize": {}, "partitions": [{}]}}}}"#,
                        512 * scale,
                        parts.join(",")
                    ),
                );
            }
            if key == format!("dumpe2fs -h {MAP}") {
                let blocks = d.fs_bytes / 4096;
                return d
                    .mapping
                    .and_then(|_| out(0, &format!("Block count: {blocks}\nBlock size: 4096\n")));
            }
            if key == format!("e2fsck -f -n {MAP}") {
                return out(if d.mapping.is_some() { 0 } else { 8 }, "");
            }
            if key == format!("blockdev --getsz {MAP}") {
                return d.mapping.map_or(out(1, ""), |m| out(0, &m.to_string()));
            }
            if key == format!("e2fsck -f -y {MAP}") {
                return out(0, "");
            }
            if let Some(size) = key
                .strip_prefix(&format!("resize2fs {MAP} "))
                .and_then(|s| s.strip_suffix('M'))
            {
                d.fs_bytes = size.parse::<u64>().unwrap() * MIB;
                return out(0, "");
            }
            if let Some(size) = key.strip_prefix("cryptsetup resize --key-file - --size ") {
                let (size, name) = size.split_once(' ').unwrap();
                assert_eq!(name, "root");
                if input != PASS {
                    return out(2, "");
                }
                d.mapping = Some(size.parse().unwrap());
                return out(0, "");
            }
            if key == "cryptsetup close root" {
                d.mapping = None;
                return out(0, "");
            }
            if let Some(node) = key.strip_prefix("cryptsetup open --key-file - /dev/vda") {
                let (n, name) = node.split_once(' ').unwrap();
                assert_eq!(name, "root");
                if input != PASS {
                    return out(2, "");
                }
                d.mapping = Some(d.parts[n.parse::<usize>().unwrap() - 1].2 - HEADER);
                return out(0, "");
            }
            if let Some(n) = key.strip_prefix("sfdisk --no-reread -N ") {
                let n: usize = n.strip_suffix(" /dev/vda").unwrap().parse().unwrap();
                if d.mapping.is_some() {
                    // The kernel cannot reread a table with a partition in use.
                    return out(1, "busy");
                }
                self.scripts.borrow_mut().push(script.clone());
                assert_eq!(
                    sfdisk_field(&script, "start").parse::<u64>().unwrap() * scale,
                    d.parts[n - 1].1
                );
                d.parts[n - 1].2 = sfdisk_field(&script, "size").parse::<u64>().unwrap() * scale;
                return out(0, "");
            }
            if key == "sfdisk --no-reread --append /dev/vda" {
                self.scripts.borrow_mut().push(script.clone());
                let id = sfdisk_field(&script, "uuid");
                d.types.push((id.clone(), sfdisk_field(&script, "type")));
                d.parts.push((
                    id,
                    sfdisk_field(&script, "start").parse::<u64>().unwrap() * scale,
                    sfdisk_field(&script, "size").parse::<u64>().unwrap() * scale,
                ));
                return out(0, "");
            }
            if key == "partx -u /dev/vda" || key == "udevadm settle" {
                return out(0, "");
            }
            None
        }
    }

    impl Host for Fake {
        fn run(&self, program: &str, args: &[&str]) -> Option<Output> {
            self.exec(program, args, &[])
        }

        fn exists(&self, path: &Path) -> Option<bool> {
            let d = self.disk.borrow();
            if path == Path::new(MAP) {
                Some(d.mapping.is_some())
            } else if path == Path::new(RECORD) {
                Some(d.installed)
            } else {
                None
            }
        }
    }

    impl Executor for Fake {
        fn run_with_input(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output> {
            self.exec(program, args, input)
        }

        fn passphrase(&self) -> Option<Passphrase> {
            self.passphrase.map(|p| Passphrase::new(p.to_vec()))
        }

        fn write_install_record(&self, _path: &Path) -> Result<(), String> {
            self.disk.borrow_mut().installed = true;
            Ok(())
        }

        fn install(&self, _dev: &Devices, esp: &str, root: &str) -> Result<(), String> {
            self.log.borrow_mut().push(format!("install {esp} {root}"));
            if self.install_fails {
                return Err("no space".into());
            }
            let mut d = self.disk.borrow_mut();
            if !self.install_noop {
                for id in [esp, root] {
                    if !d.parts.iter().any(|p| p.0.eq_ignore_ascii_case(id)) {
                        return Err(format!("{id} is not on the disk"));
                    }
                }
                d.installed = true;
            }
            Ok(())
        }
    }

    fn kind(action: &Action) -> &'static str {
        match action {
            Action::ShrinkFilesystem { .. } => "shrink-fs",
            Action::ShrinkMapping { .. } => "shrink-mapping",
            Action::ShrinkPartition { .. } => "shrink-partition",
            Action::AddEsp(_) => "add-esp",
            Action::AddRoot(_) => "add-root",
            Action::Install { .. } => "install",
        }
    }

    const KINDS: [&str; 6] = [
        "shrink-fs",
        "shrink-mapping",
        "shrink-partition",
        "add-esp",
        "add-root",
        "install",
    ];

    fn kinds(actions: &[Action]) -> Vec<&'static str> {
        actions.iter().map(kind).collect()
    }

    /// What each action leaves on the disk, in order. The mapping of the root
    /// is open again when the partition has shrunk.
    fn leave(disk: &mut Disk, index: usize) {
        let plan = plan();
        match index {
            0 => disk.fs_bytes = plan.shrink.fs_mib * MIB,
            1 => disk.mapping = Some(plan.shrink.mapping_sectors),
            2 => {
                disk.parts[0].2 = plan.shrink.partition_sectors;
                disk.mapping = Some(plan.shrink.partition_sectors - HEADER);
            }
            3 => disk.parts.push((
                ESP.to_ascii_uppercase(),
                plan.new_esp.start,
                plan.new_esp.sectors,
            )),
            4 => disk.parts.push((
                NEW.to_ascii_uppercase(),
                plan.new_root.start,
                plan.new_root.sectors,
            )),
            5 => disk.installed = true,
            _ => unreachable!(),
        }
    }

    fn at_boundary(scale: u64, done: usize) -> Disk {
        let mut disk = Disk::untouched(scale);
        for index in 0..done {
            leave(&mut disk, index);
        }
        disk
    }

    fn run_on(fake: &Fake) -> Result<Vec<Action>, ApplyError> {
        run(fake, &plan(), &dev())
    }

    #[test]
    fn a_full_run_does_the_six_actions_in_order() {
        for scale in [1, 8] {
            let fake = Fake::new(Disk::untouched(scale));
            let plan = plan();
            let done = run_on(&fake).unwrap();
            assert_eq!(kinds(&done), KINDS, "scale {scale}");
            let d = fake.disk.borrow();
            assert!(d.installed);
            assert_eq!(d.parts.len(), 4);
            let s = scale;
            let script = |p: &Partition, kind: &str| {
                format!(
                    "start={}, size={}, uuid={}, type={kind}\n",
                    p.start / s,
                    p.sectors / s,
                    p.id
                )
            };
            assert_eq!(
                *fake.scripts.borrow(),
                [
                    format!(
                        "start={}, size={}\n",
                        START / s,
                        plan.shrink.partition_sectors / s
                    ),
                    script(&plan.new_esp, ESP_TYPE),
                    script(&plan.new_root, ROOT_TYPE),
                ],
                "scale {scale}"
            );
            if scale == 1 {
                let sectors = plan.shrink.mapping_sectors;
                assert_eq!(
                    fake.writes(),
                    [
                        format!("e2fsck -f -y {MAP}"),
                        format!("resize2fs {MAP} {}M", plan.shrink.fs_mib),
                        format!("cryptsetup resize --key-file - --size {sectors} root"),
                        "cryptsetup close root".to_string(),
                        "sfdisk --no-reread -N 1 /dev/vda".to_string(),
                        "partx -u /dev/vda".to_string(),
                        "udevadm settle".to_string(),
                        "cryptsetup open --key-file - /dev/vda1 root".to_string(),
                        "sfdisk --no-reread --append /dev/vda".to_string(),
                        "partx -u /dev/vda".to_string(),
                        "udevadm settle".to_string(),
                        "sfdisk --no-reread --append /dev/vda".to_string(),
                        "partx -u /dev/vda".to_string(),
                        "udevadm settle".to_string(),
                        format!("install {ESP} {NEW}"),
                    ]
                );
            }
        }
    }

    #[test]
    fn a_run_resumes_from_every_boundary() {
        for scale in [1, 8] {
            for done in 0..=6 {
                let fake = Fake::new(at_boundary(scale, done));
                let got = run_on(&fake).unwrap_or_else(|e| panic!("{scale} {done}: {e}"));
                assert_eq!(kinds(&got), KINDS[done..], "scale {scale}, done {done}");
                assert!(fake.disk.borrow().installed);
                if done == 6 {
                    assert!(fake.writes().is_empty(), "a finished move is left alone");
                }
            }
        }
    }

    #[test]
    fn a_reopened_mapping_after_the_partition_shrank_is_not_shrunk_again() {
        let fake = Fake::new(at_boundary(1, 3));
        let got = run_on(&fake).unwrap();
        assert_eq!(kinds(&got), ["add-esp", "add-root", "install"]);
        assert_eq!(fake.count("cryptsetup"), 0);
        assert_eq!(fake.count("resize2fs"), 0);
    }

    #[test]
    fn a_stale_mapping_after_the_partition_shrank_is_refused() {
        // The partition has shrunk, and the mapping that is open is the old
        // size: the move cannot tell that the disk is sound.
        let mut disk = at_boundary(1, 3);
        disk.mapping = Some(plan().original_mapping_sectors);
        let fake = Fake::new(disk);
        assert!(matches!(run_on(&fake), Err(ApplyError::Refused(_))));
        assert!(fake.writes().is_empty());
    }

    #[test]
    fn a_closed_mapping_is_refused_before_any_change() {
        for done in [0, 3] {
            let mut disk = at_boundary(1, done);
            disk.mapping = None;
            let fake = Fake::new(disk);
            let got = run_on(&fake);
            assert!(
                matches!(got, Err(ApplyError::Refused(_))),
                "{done}: {got:?}"
            );
            assert!(fake.writes().is_empty(), "{done}");
        }
    }

    #[test]
    fn the_run_stops_at_a_refusal() {
        type Change = fn(&mut Disk);
        let cases: [(&str, Change); 4] = [
            ("stranger", |d| d.parts.push(("stranger".into(), 9, 9))),
            ("fs size off the plan", |d| d.fs_bytes = 77 * MIB),
            ("move went past shrink", |d| {
                leave(d, 3);
            }),
            ("root moved", |d| d.parts[0].1 += 2048),
        ];
        for (name, change) in cases {
            let mut disk = Disk::untouched(1);
            change(&mut disk);
            let fake = Fake::new(disk);
            let got = run_on(&fake);
            assert!(
                matches!(got, Err(ApplyError::Refused(_))),
                "{name}: {got:?}"
            );
            assert!(fake.writes().is_empty(), "{name}");
        }
    }

    #[test]
    fn a_plan_that_is_not_valid_is_refused() {
        let mut bad = plan();
        bad.min_fs_bytes += MIB;
        let fake = Fake::new(Disk::untouched(1));
        assert!(matches!(
            run(&fake, &bad, &dev()),
            Err(ApplyError::Refused(_))
        ));
        assert!(fake.writes().is_empty());
    }

    #[test]
    fn a_failed_command_stops_the_run() {
        type Setup = fn(&mut Disk);
        let cases: [(&str, Setup, &str, &str); 9] = [
            (
                "fsck finds an error it cannot fix",
                |d| d.fail.push(("e2fsck -f -y", Some(4))),
                "shrink-fs",
                "resize2fs",
            ),
            (
                "fsck is not there",
                |d| d.fail.push(("e2fsck -f -y", None)),
                "shrink-fs",
                "resize2fs",
            ),
            (
                "resize2fs fails",
                |d| d.fail.push(("resize2fs /dev", Some(1))),
                "shrink-fs",
                "cryptsetup",
            ),
            (
                "cryptsetup resize fails",
                |d| d.fail.push(("cryptsetup resize", Some(1))),
                "shrink-mapping",
                "sfdisk --no-reread",
            ),
            (
                "the mapping does not close",
                |d| d.fail.push(("cryptsetup close", Some(5))),
                "shrink-partition",
                "sfdisk --no-reread",
            ),
            (
                "sfdisk cannot write the shrink",
                |d| d.fail.push(("sfdisk --no-reread -N", Some(1))),
                "shrink-partition",
                "partx",
            ),
            (
                "partx fails",
                |d| d.fail.push(("partx", Some(1))),
                "shrink-partition",
                "sfdisk --no-reread --append",
            ),
            (
                "sfdisk cannot add the ESP",
                |d| {
                    leave(d, 0);
                    leave(d, 1);
                    leave(d, 2);
                    d.fail.push(("sfdisk --no-reread --append", Some(1)));
                },
                "add-esp",
                "partx",
            ),
            (
                "udevadm is not there",
                |d| {
                    leave(d, 0);
                    leave(d, 1);
                    leave(d, 2);
                    d.fail.push(("udevadm", None));
                },
                "add-esp",
                "install",
            ),
        ];
        for (name, setup, action, never) in cases {
            let mut disk = Disk::untouched(1);
            setup(&mut disk);
            let fake = Fake::new(disk);
            let got = run_on(&fake);
            match &got {
                Err(ApplyError::Failed { action: a, .. }) => assert_eq!(kind(a), action, "{name}"),
                other => panic!("{name}: {other:?}"),
            }
            assert_eq!(
                fake.count(never),
                0,
                "{name}: {never} ran after the failure"
            );
        }
    }

    #[test]
    fn fsck_that_repaired_something_is_accepted() {
        let mut disk = Disk::untouched(1);
        disk.fail.push(("e2fsck -f -y", Some(1)));
        let fake = Fake::new(disk);
        assert_eq!(kinds(&run_on(&fake).unwrap()), KINDS);
        let mut disk = Disk::untouched(1);
        disk.fail.push(("e2fsck -f -y", Some(2)));
        assert!(matches!(
            run_on(&Fake::new(disk)),
            Err(ApplyError::Failed { .. })
        ));
    }

    #[test]
    fn an_action_that_changes_nothing_is_not_run_twice() {
        type Setup = fn(&mut Disk);
        let cases: [(&str, Setup, &str); 5] = [
            (
                "resize2fs does nothing",
                |d| d.noop.push("resize2fs /dev"),
                "resize2fs /dev",
            ),
            (
                "cryptsetup resize does nothing",
                |d| {
                    leave(d, 0);
                    d.noop.push("cryptsetup resize");
                },
                "cryptsetup resize",
            ),
            (
                "the table write does nothing",
                |d| {
                    leave(d, 0);
                    leave(d, 1);
                    d.noop.push("sfdisk --no-reread -N");
                },
                "sfdisk --no-reread -N",
            ),
            (
                "the ESP is not added",
                |d| {
                    for i in 0..3 {
                        leave(d, i);
                    }
                    d.noop.push("sfdisk --no-reread --append");
                },
                "sfdisk --no-reread --append",
            ),
            (
                "the install writes no record",
                |d| {
                    for i in 0..5 {
                        leave(d, i);
                    }
                },
                "install",
            ),
        ];
        for (name, setup, command) in cases {
            let mut disk = Disk::untouched(1);
            setup(&mut disk);
            let mut fake = Fake::new(disk);
            fake.install_noop = true;
            let got = run_on(&fake);
            assert!(
                matches!(got, Err(ApplyError::Stalled(_))),
                "{name}: {got:?}"
            );
            assert_eq!(fake.count(command), 1, "{name}: ran once only");
        }
    }

    #[test]
    fn the_passphrase_goes_to_standard_input_and_a_wrong_one_stops_the_run() {
        let mut fake = Fake::new(at_boundary(1, 1));
        fake.passphrase = Some(b"wrong");
        let got = run_on(&fake);
        assert!(matches!(
            got,
            Err(ApplyError::Failed {
                action: Action::ShrinkMapping { .. },
                ..
            })
        ));
        assert_eq!(fake.count("sfdisk --no-reread"), 0);
        let mut fake = Fake::new(at_boundary(1, 1));
        fake.passphrase = None;
        assert!(matches!(run_on(&fake), Err(ApplyError::Failed { .. })));
        assert_eq!(fake.count("cryptsetup"), 0);
    }

    #[test]
    fn the_mapping_is_opened_again_when_the_partition_write_fails() {
        for failing in ["sfdisk --no-reread -N", "partx", "udevadm"] {
            let mut disk = at_boundary(1, 2);
            disk.fail.push((failing, Some(1)));
            let fake = Fake::new(disk);
            assert!(matches!(run_on(&fake), Err(ApplyError::Failed { .. })));
            assert!(fake.disk.borrow().mapping.is_some(), "{failing}");
            assert_eq!(fake.count("cryptsetup open"), 1, "{failing}");
        }
    }

    #[test]
    fn a_mapping_that_does_not_open_again_is_an_error() {
        let mut disk = at_boundary(1, 2);
        disk.fail.push(("cryptsetup open", Some(2)));
        let fake = Fake::new(disk);
        let got = run_on(&fake);
        match got {
            Err(ApplyError::Failed { action, .. }) => {
                assert_eq!(kind(&action), "shrink-partition");
            }
            other => panic!("{other:?}"),
        }
        assert_eq!(fake.count("sfdisk --no-reread --append"), 0);
    }

    #[test]
    fn the_installer_failing_stops_the_run() {
        let mut fake = Fake::new(at_boundary(1, 5));
        fake.install_fails = true;
        match run_on(&fake) {
            Err(ApplyError::Failed { action, .. }) => assert_eq!(kind(&action), "install"),
            other => panic!("{other:?}"),
        }
        assert!(!fake.disk.borrow().installed);
    }

    #[test]
    fn a_size_that_the_sector_size_does_not_divide_is_refused_before_any_change() {
        let plan = plan();
        let partition = |start, sectors| Partition {
            id: ESP.into(),
            start,
            sectors,
        };
        let cases: [(&str, Action); 5] = [
            (
                "partition size",
                Action::ShrinkPartition {
                    id: ROOT.into(),
                    sectors: plan.shrink.partition_sectors + 1,
                },
            ),
            (
                "esp start",
                Action::AddEsp(partition(plan.new_esp.start + 1, 8)),
            ),
            (
                "esp size",
                Action::AddEsp(partition(plan.new_esp.start, 12)),
            ),
            (
                "root start",
                Action::AddRoot(partition(plan.new_esp.start + 4, 8)),
            ),
            (
                "root size",
                Action::AddRoot(partition(plan.new_esp.start, 4)),
            ),
        ];
        for (name, action) in cases {
            let fake = Fake::new(Disk::untouched(8));
            assert!(apply_action(&fake, &dev(), &action).is_err(), "{name}");
            assert!(fake.writes().is_empty(), "{name}: {:?}", fake.writes());
        }
        // The same sizes are fine on a 512-byte table.
        let fake = Fake::new(Disk::untouched(1));
        let action = Action::AddEsp(partition(plan.new_esp.start + 1, 12));
        assert_eq!(apply_action(&fake, &dev(), &action), Ok(()));
    }

    #[test]
    fn a_partition_identity_that_is_not_a_guid_is_refused() {
        for id in [
            "",
            "esp",
            "22222222-2222-4222-8222-22222222222\n",
            "22222222-2222-4222-8222-222222222222, type=x",
            "2222222g-2222-4222-8222-222222222222",
        ] {
            let fake = Fake::new(Disk::untouched(1));
            let plan = plan();
            let action = Action::AddEsp(Partition {
                id: id.into(),
                ..plan.new_esp
            });
            assert!(apply_action(&fake, &dev(), &action).is_err(), "{id:?}");
            assert!(fake.writes().is_empty(), "{id:?}");
        }
    }

    #[test]
    fn a_partition_that_is_not_on_the_disk_is_refused() {
        let fake = Fake::new(Disk::untouched(1));
        let action = Action::ShrinkPartition {
            id: NEW.into(),
            sectors: 2048,
        };
        assert!(apply_action(&fake, &dev(), &action).is_err());
        assert!(fake.writes().is_empty());
    }

    #[test]
    fn a_mapping_outside_dev_mapper_is_refused() {
        let fake = Fake::new(Disk::untouched(1));
        let bad = Devices {
            mapping: "/dev/vdb",
            ..dev()
        };
        let action = Action::ShrinkMapping { sectors: 2048 };
        assert!(apply_action(&fake, &bad, &action).is_err());
        assert!(fake.writes().is_empty());
    }

    #[test]
    fn a_saved_plan_round_trips() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("plan.json");
        let plan = plan();
        save_plan(&path, &plan).unwrap();
        assert_eq!(load_plan(&path).unwrap(), plan);
        // Nothing but the plan is left in the directory.
        let names: Vec<_> = std::fs::read_dir(dir.path())
            .unwrap()
            .map(|e| e.unwrap().file_name())
            .collect();
        assert_eq!(names, ["plan.json"]);
    }

    #[test]
    fn a_plan_is_saved_once() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("plan.json");
        save_plan(&path, &plan()).unwrap();
        let before = std::fs::read(&path).unwrap();
        let mut other = plan();
        other.root.start += 2048;
        assert!(save_plan(&path, &other).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), before);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
    }

    #[test]
    fn a_plan_that_is_not_valid_is_not_saved() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("plan.json");
        let mut bad = plan();
        bad.partitions_before.clear();
        assert!(save_plan(&path, &bad).is_err());
        assert!(!path.exists());
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 0);
        assert!(save_plan(&dir.path().join("missing/plan.json"), &plan()).is_err());
    }

    #[test]
    fn a_saved_plan_is_private() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("plan.json");
        save_plan(&path, &plan()).unwrap();
        let mode = std::fs::metadata(&path).unwrap().permissions().mode();
        assert_eq!(mode & 0o077, 0);
    }

    #[test]
    fn a_plan_that_was_changed_is_not_loaded() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("plan.json");
        save_plan(&path, &plan()).unwrap();
        let text = std::fs::read_to_string(&path).unwrap();
        let value: serde_json::Value = serde_json::from_str(&text).unwrap();
        type Change = fn(&mut serde_json::Value);
        let cases: [(&str, Change); 7] = [
            ("min size", |v| v["min_fs_bytes"] = 1.into()),
            ("shrink", |v| v["shrink"]["fs_mib"] = 1.into()),
            ("root size", |v| v["root"]["sectors"] = 1.into()),
            ("new esp", |v| v["new_esp"]["start"] = 1.into()),
            ("same identity", |v| {
                v["new_root"]["id"] = v["new_esp"]["id"].clone()
            }),
            ("partitions before", |v| {
                v["partitions_before"] = serde_json::json!([])
            }),
            ("a field less", |v| {
                v.as_object_mut().unwrap().remove("shrink");
            }),
        ];
        for (name, change) in cases {
            let mut changed = value.clone();
            change(&mut changed);
            std::fs::write(&path, changed.to_string()).unwrap();
            assert!(load_plan(&path).is_err(), "{name}");
        }
        for (name, text) in [
            ("empty", String::new()),
            ("not json", "plan".to_string()),
            ("truncated", text[..text.len() / 2].to_string()),
            ("too large", " ".repeat(2 * 1024 * 1024)),
        ] {
            std::fs::write(&path, text).unwrap();
            assert!(load_plan(&path).is_err(), "{name}");
        }
        assert!(load_plan(&dir.path().join("missing.json")).is_err());
    }

    #[test]
    fn the_passphrase_is_not_shown() {
        let secret = Passphrase::new(b"hunter2".to_vec());
        assert!(!format!("{secret:?}").contains("hunter2"));
        assert_eq!(secret.as_bytes(), b"hunter2");
        let live = Live::new(Passphrase::new(b"hunter2".to_vec()));
        assert!(!format!("{live:?}").contains("hunter2"));
    }

    #[test]
    fn the_live_system_runs_commands_with_input() {
        let live = Live::new(Passphrase::new(b"pw".to_vec()));
        let got = live.run_with_input("cat", &[], b"hello").unwrap();
        assert_eq!((got.code, got.stdout.as_str()), (Some(0), "hello"));
        assert_eq!(live.run("true", &[]).unwrap().code, Some(0));
        assert_eq!(live.run("false", &[]).unwrap().code, Some(1));
        assert!(live.run("no-such-program-for-the-move", &[]).is_none());
        assert_eq!(live.exists(Path::new("/")), Some(true));
        assert_eq!(live.passphrase().unwrap().as_bytes(), b"pw");
        // Without an install configuration, it refuses.
        assert!(live.install(&dev(), ESP, NEW).is_err());
    }

    const LUKS: &str = "55555555-5555-4555-8555-555555555555";

    /// A disk with an old ESP (1), the old root (2) and the two new partitions.
    struct Bench {
        log: RefCell<Vec<String>>,
        inputs: RefCell<Vec<(String, Vec<u8>)>>,
        fail: Option<&'static str>,
        passphrase: bool,
        mapper_exists: Option<bool>,
        table: String,
        records: RefCell<Vec<String>>,
    }

    impl Bench {
        fn new() -> Self {
            let part = |n: u32, kind: &str, id: &str| {
                format!(
                    r#"{{"node": "/dev/vda{n}", "start": {}, "size": 2048, "type": "{kind}", "uuid": "{}"}}"#,
                    n * 4096,
                    id.to_ascii_uppercase()
                )
            };
            let parts = [
                part(1, ESP_TYPE, OTHER),
                part(2, ROOT_TYPE, ROOT),
                part(3, ESP_TYPE, ESP),
                part(4, ROOT_TYPE, NEW),
            ];
            Self {
                log: RefCell::default(),
                inputs: RefCell::default(),
                fail: None,
                passphrase: true,
                mapper_exists: Some(false),
                table: format!(
                    r#"{{"partitiontable": {{"label": "gpt", "unit": "sectors", "sectorsize": 512, "partitions": [{}]}}}}"#,
                    parts.join(",")
                ),
                records: RefCell::default(),
            }
        }

        fn exec(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output> {
            let key = format!("{program} {}", args.join(" "));
            self.log.borrow_mut().push(key.clone());
            if !input.is_empty() {
                self.inputs.borrow_mut().push((key.clone(), input.to_vec()));
            }
            if self.fail.is_some_and(|f| key.starts_with(f)) {
                return Some(Output {
                    code: Some(5),
                    stdout: String::new(),
                    stderr: "boom".into(),
                });
            }
            out(
                0,
                match program {
                    "sfdisk" => &self.table,
                    "cryptsetup" if args[0] == "luksUUID" => LUKS,
                    _ => "",
                },
            )
        }

        fn count(&self, prefix: &str) -> usize {
            self.log
                .borrow()
                .iter()
                .filter(|l| l.starts_with(prefix))
                .count()
        }

        /// The commands that changed something, after the table read.
        fn changes(&self) -> Vec<String> {
            self.log
                .borrow()
                .iter()
                .filter(|l| {
                    !l.starts_with("sfdisk --json") && !l.starts_with("cryptsetup luksUUID")
                })
                .cloned()
                .collect()
        }
    }

    impl Host for Bench {
        fn run(&self, program: &str, args: &[&str]) -> Option<Output> {
            self.exec(program, args, &[])
        }

        fn exists(&self, _path: &Path) -> Option<bool> {
            self.mapper_exists
        }
    }

    impl Executor for Bench {
        fn run_with_input(&self, program: &str, args: &[&str], input: &[u8]) -> Option<Output> {
            self.exec(program, args, input)
        }

        fn passphrase(&self) -> Option<Passphrase> {
            self.passphrase.then(|| Passphrase::new(PASS.to_vec()))
        }

        fn install(&self, _dev: &Devices, _esp: &str, _root: &str) -> Result<(), String> {
            unreachable!("the bench runs install_beside directly")
        }

        fn write_install_record(&self, path: &Path) -> Result<(), String> {
            self.records.borrow_mut().push(path.display().to_string());
            Ok(())
        }
    }

    fn config() -> InstallConfig {
        InstallConfig {
            target_image: "localhost/ohio:latest".into(),
            new_mapper: "newroot".into(),
            mount_dir: "/run/move/target".into(),
            extra_kargs: vec!["console=ttyS0".into()],
        }
    }

    fn install_on(bench: &Bench, config: &InstallConfig) -> Result<(), String> {
        install_beside(bench, &dev(), config, ESP, NEW)
    }

    const PODMAN: &str = "podman run --pull=never --rm --privileged --pid=host --security-opt label=disable -v /dev:/dev -v /sys:/sys -v /var/tmp:/var/tmp -v /var/lib/containers:/var/lib/containers --mount type=bind,src=/run/move/target,dst=/target,bind-propagation=rslave localhost/ohio:latest bootc install to-filesystem --composefs-backend --bootloader systemd --generic-image --skip-fetch-check --karg rd.luks.name=55555555-5555-4555-8555-555555555555=root --karg console=ttyS0 /target";

    const SETUP: [&str; 11] = [
        "cryptsetup luksFormat --batch-mode --type luks2 --key-file - /dev/vda4",
        "cryptsetup open --key-file - /dev/vda4 newroot",
        "mkfs.btrfs -f /dev/mapper/newroot",
        "mkfs.vfat -F32 /dev/vda3",
        "mkdir -p /run/move/target",
        "mount /dev/mapper/newroot /run/move/target",
        "mkdir -p /run/move/target/boot",
        "mount /dev/vda3 /run/move/target/boot",
        "partx -d --nr 1 /dev/vda",
        "udevadm settle",
        PODMAN,
    ];

    const CLEANUP: [&str; 5] = [
        "partx -a --nr 1 /dev/vda",
        "udevadm settle",
        "umount /run/move/target/boot",
        "umount /run/move/target",
        "cryptsetup close newroot",
    ];

    #[test]
    fn the_install_runs_its_commands_in_order_and_then_writes_the_record() {
        let bench = Bench::new();
        install_on(&bench, &config()).unwrap();
        let want: Vec<&str> = SETUP.iter().chain(&CLEANUP).copied().collect();
        assert_eq!(bench.changes(), want);
        assert_eq!(*bench.records.borrow(), [RECORD]);
        let inputs = bench.inputs.borrow();
        assert_eq!(inputs.len(), 2);
        assert!(inputs.iter().all(|(_, input)| input == PASS));
    }

    #[test]
    fn a_failed_step_cleans_up_what_it_did_and_writes_no_record() {
        // Each case: the command that fails, and how many of SETUP had run.
        let cases = [
            ("mkfs.btrfs", 3, vec![CLEANUP[4]]),
            ("mkfs.vfat", 4, vec![CLEANUP[4]]),
            ("mount /dev/mapper", 6, vec![CLEANUP[4]]),
            ("mount /dev/vda3", 8, vec![CLEANUP[3], CLEANUP[4]]),
            ("partx -d", 9, vec![CLEANUP[2], CLEANUP[3], CLEANUP[4]]),
            ("podman", 11, CLEANUP.to_vec()),
        ];
        for (fail, ran, cleanup) in cases {
            let mut bench = Bench::new();
            bench.fail = Some(fail);
            let err = install_on(&bench, &config()).unwrap_err();
            assert!(
                err.contains("boom") || err.contains("failed"),
                "{fail}: {err}"
            );
            let want: Vec<&str> = SETUP[..ran].iter().chain(&cleanup).copied().collect();
            assert_eq!(bench.changes(), want, "{fail}");
            assert!(bench.records.borrow().is_empty(), "{fail}");
        }
    }

    #[test]
    fn a_failed_clean_up_is_an_error_and_writes_no_record() {
        for fail in [
            "partx -a",
            "umount /run/move/target/boot",
            "cryptsetup close",
        ] {
            let mut bench = Bench::new();
            bench.fail = Some(fail);
            let err = install_on(&bench, &config()).unwrap_err();
            assert!(err.contains("clean-up"), "{fail}: {err}");
            // The other clean-up steps still ran.
            assert_eq!(bench.count("cryptsetup close"), 1, "{fail}");
            assert!(bench.records.borrow().is_empty(), "{fail}");
        }
    }

    #[test]
    fn the_install_refuses_before_any_change() {
        type Setup = fn(&mut Bench, &mut InstallConfig);
        let cases: [(&str, Setup); 23] = [
            ("no image", |_, c| c.target_image.clear()),
            ("an option as image", |_, c| c.target_image = "--rm".into()),
            ("a space in the image", |_, c| {
                c.target_image = "a b".into();
            }),
            ("a control character in the image", |_, c| {
                c.target_image = "a\0b".into();
            }),
            ("a dot as mapping name", |_, c| c.new_mapper = ".".into()),
            ("two dots as mapping name", |_, c| {
                c.new_mapper = "..".into()
            }),
            ("a relative mount directory", |_, c| {
                c.mount_dir = "run/move".into();
            }),
            ("the root as mount directory", |_, c| {
                c.mount_dir = "//".into();
            }),
            ("a comma in the mount directory", |_, c| {
                c.mount_dir = "/run/a,b".into();
            }),
            ("a space in the mount directory", |_, c| {
                c.mount_dir = "/run/a b".into();
            }),
            ("a newline in the mount directory", |_, c| {
                c.mount_dir = "/run/a\nb".into();
            }),
            ("a dot in the mount directory", |_, c| {
                c.mount_dir = "/run/./a".into();
            }),
            ("dots in the mount directory", |_, c| {
                c.mount_dir = "/run/../a".into();
            }),
            ("an empty mount directory component", |_, c| {
                c.mount_dir = "/run//a".into();
            }),
            ("an empty kernel argument", |_, c| {
                c.extra_kargs = vec![String::new()];
            }),
            ("an option as kernel argument", |_, c| {
                c.extra_kargs = vec!["--help".into()];
            }),
            ("a space in a kernel argument", |_, c| {
                c.extra_kargs = vec!["a b".into()];
            }),
            ("a newline in a kernel argument", |_, c| {
                c.extra_kargs = vec!["a\nb".into()];
            }),
            ("no mapping name", |_, c| c.new_mapper.clear()),
            ("a path as mapping name", |_, c| c.new_mapper = "a/b".into()),
            ("no passphrase", |b, _| b.passphrase = false),
            ("the mapping exists", |b, _| b.mapper_exists = Some(true)),
            ("unknown mapping", |b, _| b.mapper_exists = None),
        ];
        for (name, setup) in cases {
            let mut bench = Bench::new();
            let mut config = config();
            setup(&mut bench, &mut config);
            assert!(install_on(&bench, &config).is_err(), "{name}");
            assert!(bench.changes().is_empty(), "{name}: {:?}", bench.changes());
            assert!(bench.records.borrow().is_empty(), "{name}");
        }
        // One partition named as both the ESP and the root, also in another
        // case.
        for root in [ESP.to_string(), ESP.to_ascii_lowercase()] {
            let bench = Bench::new();
            let why = install_beside(&bench, &dev(), &config(), &ESP.to_ascii_uppercase(), &root)
                .unwrap_err();
            assert!(why.contains("same partition"), "{why}");
            assert!(bench.changes().is_empty(), "{:?}", bench.changes());
        }
        // A new partition that is not in the table, and a number that cannot
        // be read.
        let bench = Bench::new();
        assert!(
            install_beside(
                &bench,
                &dev(),
                &config(),
                ESP,
                ROOT.replace('1', "9").as_str()
            )
            .is_err()
        );
        let mut bench = Bench::new();
        bench.table = bench.table.replace("/dev/vda1", "/dev/sda1");
        assert!(install_on(&bench, &config()).is_err());
        assert!(bench.changes().is_empty());
    }

    #[test]
    fn a_plain_run_without_an_install_configuration_refuses_the_install() {
        let live = Live::new(Passphrase::new(PASS.to_vec()));
        let why = live.install(&dev(), ESP, NEW).unwrap_err();
        assert!(why.contains("not configured"), "{why}");
        let live = Live::with_install(Passphrase::new(PASS.to_vec()), config());
        assert!(format!("{live:?}").contains("localhost/ohio"));
        assert!(!format!("{live:?}").contains("correct horse"));
    }

    #[test]
    fn the_install_record_is_written_atomically_and_privately() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("installed");
        let live = Live::new(Passphrase::new(PASS.to_vec()));
        live.write_install_record(&path).unwrap();
        assert!(
            std::fs::read_to_string(&path)
                .unwrap()
                .starts_with("installed")
        );
        // Writing it again replaces it, and no temporary file is left.
        live.write_install_record(&path).unwrap();
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&path).unwrap().permissions().mode();
        assert_eq!(mode & 0o077, 0);
        let missing = dir.path().join("no-such-dir").join("installed");
        assert!(live.write_install_record(&missing).is_err());
        assert!(!missing.exists());
    }
}
