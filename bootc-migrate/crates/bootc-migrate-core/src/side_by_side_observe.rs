//! Read the state that [`side_by_side_resume::next_step`] needs (#889, step 3 of
//! docs/side-by-side.md), and make the [`SavedPlan`] on an untouched disk.
//!
//! It runs read-only commands and changes nothing. Every command goes through
//! a [`Host`], and the parsers take text, so tests need no root and no disk. A
//! fact that cannot be read or parsed is `None`, never a default. The readers
//! are tested on sample output only: they have not run against a real disk.
//! Only `side_by_side_apply` calls them, and nothing calls that yet.

use std::path::Path;
use std::process::Command;

use serde::Deserialize;

use crate::side_by_side_resume::{
    Action, NewPartition, Observed, Partition, SavedPlan, Step, next_step, same_id,
};

/// What a command printed and how it ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Output {
    /// `None`: a signal ended it.
    pub code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
}

/// The computer, as far as the readers need it.
pub trait Host {
    /// `None`: the command could not be run, for example a missing tool.
    fn run(&self, program: &str, args: &[&str]) -> Option<Output>;
    /// `None`: it is not known whether the file is there.
    fn exists(&self, path: &Path) -> Option<bool>;
}

/// The real computer.
#[derive(Debug)]
pub struct System;

impl Host for System {
    fn run(&self, program: &str, args: &[&str]) -> Option<Output> {
        // The parsers read the untranslated text.
        let out = Command::new(program)
            .args(args)
            .env("LC_ALL", "C")
            .output()
            .ok()?;
        Some(Output {
            code: out.status.code(),
            stdout: String::from_utf8_lossy(&out.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&out.stderr).into_owned(),
        })
    }

    fn exists(&self, path: &Path) -> Option<bool> {
        match std::fs::metadata(path) {
            Ok(_) => Some(true),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(false),
            Err(_) => None,
        }
    }
}

/// Where to look.
#[derive(Debug, Clone, Copy)]
pub struct Devices<'a> {
    /// The disk with the old root, for example `/dev/nvme0n1`.
    pub disk: &'a str,
    /// The unlocked LUKS mapping of the old root, for example
    /// `/dev/mapper/root`.
    pub mapping: &'a str,
    /// The file that says the install is complete.
    pub record: &'a Path,
}

/// A GPT, with every size in 512-byte sectors.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Table {
    pub partitions: Vec<Partition>,
}

impl Table {
    fn find(&self, id: &str) -> Option<&Partition> {
        self.partitions.iter().find(|p| same_id(&p.id, id))
    }
}

/// The size of an ext4 filesystem.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FsSize {
    pub block_size: u64,
    pub bytes: u64,
}

#[derive(Deserialize)]
struct SfdiskOutput {
    partitiontable: SfdiskTable,
}

#[derive(Deserialize)]
struct SfdiskTable {
    label: String,
    unit: String,
    sectorsize: Option<u64>,
    #[serde(default)]
    partitions: Vec<SfdiskPartition>,
}

#[derive(Deserialize)]
struct SfdiskPartition {
    start: u64,
    size: u64,
    uuid: Option<String>,
}

/// From `sfdisk --json`. A table that is not GPT, has no sector size (an old
/// `sfdisk`) or has a partition with no GUID is unread.
pub fn parse_sfdisk(json: &str) -> Option<Table> {
    let table = serde_json::from_str::<SfdiskOutput>(json)
        .ok()?
        .partitiontable;
    if table.label != "gpt" || table.unit != "sectors" {
        return None;
    }
    let sector = table.sectorsize.filter(|s| *s != 0 && s % 512 == 0)?;
    let scale = sector / 512;
    let partitions = table
        .partitions
        .into_iter()
        .map(|p| {
            Some(Partition {
                id: p.uuid.filter(|id| !id.is_empty())?,
                start: p.start.checked_mul(scale)?,
                sectors: p.size.checked_mul(scale)?,
            })
        })
        .collect::<Option<_>>()?;
    Some(Table { partitions })
}

/// The number after `key:` on its own line.
fn number_after(text: &str, key: &str) -> Option<u64> {
    let mut found = text
        .lines()
        .filter_map(|line| line.strip_prefix(key)?.strip_prefix(':'))
        .map(|rest| rest.trim().parse::<u64>().ok());
    // Two lines for one fact are not trusted.
    match (found.next(), found.next()) {
        (Some(n), None) => n,
        _ => None,
    }
}

/// From `dumpe2fs -h`: the block count times the block size.
pub fn parse_dumpe2fs(text: &str) -> Option<FsSize> {
    let block_size = number_after(text, "Block size").filter(|b| *b != 0)?;
    let blocks = number_after(text, "Block count")?;
    Some(FsSize {
        block_size,
        bytes: blocks.checked_mul(block_size)?,
    })
}

/// From `resize2fs -P`, in bytes.
pub fn parse_min_size(text: &str, block_size: u64) -> Option<u64> {
    number_after(text, "Estimated minimum size of the filesystem")?.checked_mul(block_size)
}

/// From `blockdev --getsz`: 512-byte sectors.
pub fn parse_getsz(text: &str) -> Option<u64> {
    text.trim().parse().ok().filter(|n| *n != 0)
}

/// From the exit status of `e2fsck -f -n`. Only a clean check is `Some(true)`.
/// A mounted filesystem is not checked reliably, and any status other than
/// "clean" or "errors left" says the check did not run to its end.
pub fn parse_fsck(out: &Output) -> Option<bool> {
    let mounted = |text: &str| text.to_ascii_lowercase().contains("is mounted");
    if mounted(&out.stdout) || mounted(&out.stderr) {
        return None;
    }
    match out.code? {
        0 => Some(true),
        4 => Some(false),
        _ => None,
    }
}

fn run_ok(host: &dyn Host, program: &str, args: &[&str]) -> Option<String> {
    let out = host.run(program, args)?;
    (out.code == Some(0)).then_some(out.stdout)
}

fn read_table(host: &dyn Host, disk: &str) -> Option<Table> {
    parse_sfdisk(&run_ok(host, "sfdisk", &["--json", disk])?)
}

fn read_fs(host: &dyn Host, mapping: &str) -> Option<FsSize> {
    parse_dumpe2fs(&run_ok(host, "dumpe2fs", &["-h", mapping])?)
}

fn read_clean(host: &dyn Host, mapping: &str) -> Option<bool> {
    parse_fsck(&host.run("e2fsck", &["-f", "-n", mapping])?)
}

fn read_mapping_sectors(host: &dyn Host, mapping: &str) -> Option<u64> {
    parse_getsz(&run_ok(host, "blockdev", &["--getsz", mapping])?)
}

/// What the readers found, before it is set against a plan.
struct Reads {
    table: Option<Table>,
    fs: Option<FsSize>,
    clean: Option<bool>,
    mapping_sectors: Option<u64>,
    installed: Option<bool>,
}

impl Reads {
    fn read(host: &dyn Host, dev: &Devices) -> Self {
        Self {
            table: read_table(host, dev.disk),
            fs: read_fs(host, dev.mapping),
            clean: read_clean(host, dev.mapping),
            mapping_sectors: read_mapping_sectors(host, dev.mapping),
            installed: host.exists(dev.record),
        }
    }

    fn observe(&self, plan: &SavedPlan) -> Observed {
        // A partition is given with the GUID as the plan spells it.
        let find = |want: &Partition| {
            self.table.as_ref().map(|t| {
                t.find(&want.id).map(|p| Partition {
                    id: want.id.clone(),
                    ..p.clone()
                })
            })
        };
        let known = |id: &str| {
            [&plan.new_esp.id, &plan.new_root.id]
                .into_iter()
                .chain(&plan.partitions_before)
                .any(|known| same_id(known, id))
        };
        Observed {
            // A root that is not in a table that was read is unread too: the
            // planner has no step for a disk with no old root.
            root: find(&plan.root).flatten(),
            fs_bytes: self.fs.map(|fs| fs.bytes),
            fs_clean: self.clean,
            mapping_sectors: self.mapping_sectors,
            new_esp: find(&plan.new_esp),
            new_root: find(&plan.new_root),
            unexpected_partition: self
                .table
                .as_ref()
                .map(|t| t.partitions.iter().any(|p| !known(&p.id))),
            installed: self.installed,
        }
    }
}

/// What is on the computer now, for [`next_step`].
pub fn observe(host: &dyn Host, plan: &SavedPlan, dev: &Devices) -> Observed {
    Reads::read(host, dev).observe(plan)
}

/// The [`SavedPlan`] for a computer that nothing has changed yet.
/// `root_id` is the GUID of the partition with the old root. The new
/// partitions' GUIDs are chosen by the caller.
pub fn read_plan(
    host: &dyn Host,
    dev: &Devices,
    root_id: &str,
    new_esp: NewPartition,
    new_root: NewPartition,
) -> Result<SavedPlan, String> {
    let unread = |what: &str| format!("{what} could not be read");
    let reads = Reads::read(host, dev);
    let table = reads
        .table
        .as_ref()
        .ok_or_else(|| unread("the partition table"))?;
    let root = table
        .find(root_id)
        .ok_or("the old root partition is not in the partition table")?;
    let fs = reads.fs.ok_or_else(|| unread("the filesystem size"))?;
    match reads.clean {
        None => return Err(unread("the filesystem check")),
        Some(false) => return Err("the old filesystem has errors".into()),
        Some(true) => {}
    }
    let mapping = reads
        .mapping_sectors
        .ok_or_else(|| unread("the size of the unlocked root"))?;
    // The check only estimates this. `resize2fs -P` asks the filesystem.
    let min_fs_bytes = run_ok(host, "resize2fs", &["-P", dev.mapping])
        .and_then(|text| parse_min_size(&text, fs.block_size))
        .ok_or_else(|| unread("the smallest filesystem size"))?;
    let plan = SavedPlan::new(
        min_fs_bytes,
        fs.bytes,
        mapping,
        Partition {
            id: root_id.to_string(),
            ..root.clone()
        },
        new_esp,
        new_root,
        table.partitions.iter().map(|p| p.id.clone()).collect(),
    )?;
    // The disk is untouched when the first action of the plan is the next one.
    match next_step(&plan, &reads.observe(&plan)) {
        Step::Next(Action::ShrinkFilesystem { .. }) => Ok(plan),
        Step::Refused(why) => Err(why),
        _ => Err("the disk is not the untouched disk that the move starts from".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::side_by_side::{MIB, SECTORS_PER_MIB};
    use std::collections::HashMap;

    const BLOCK: u64 = 4096;
    const GIB_SECTORS: u64 = 1024 * SECTORS_PER_MIB;
    const START: u64 = 3_000_000;
    const RECORD: &str = "/boot/installed";

    fn out(code: i32, stdout: &str) -> Option<Output> {
        Some(Output {
            code: Some(code),
            stdout: stdout.into(),
            stderr: String::new(),
        })
    }

    #[test]
    fn sfdisk_is_parsed() {
        let sample = |label: &str, sector: &str, parts: &str| {
            format!(
                r#"{{"partitiontable": {{"label": "{label}", "id": "1", "device": "/dev/vda",
                "unit": "sectors", {sector} "partitions": [{parts}]}}}}"#
            )
        };
        let part = |uuid: &str| {
            format!(r#"{{"node": "/dev/vda1", "start": 2048, "size": 1000, {uuid} "type": "x"}}"#)
        };
        let one = Some(Table {
            partitions: vec![Partition {
                id: "AB-1".into(),
                start: 2048,
                sectors: 1000,
            }],
        });
        let cases = [
            (
                "gpt",
                sample("gpt", r#""sectorsize": 512,"#, &part(r#""uuid": "AB-1","#)),
                one.clone(),
            ),
            (
                "4k sectors",
                sample("gpt", r#""sectorsize": 4096,"#, &part(r#""uuid": "AB-1","#)),
                Some(Table {
                    partitions: vec![Partition {
                        id: "AB-1".into(),
                        start: 2048 * 8,
                        sectors: 8000,
                    }],
                }),
            ),
            (
                "no partitions",
                sample("gpt", r#""sectorsize": 512,"#, ""),
                Some(Table { partitions: vec![] }),
            ),
            (
                "no sector size",
                sample("gpt", "", &part(r#""uuid": "AB-1","#)),
                None,
            ),
            (
                "odd sector size",
                sample("gpt", r#""sectorsize": 100,"#, &part(r#""uuid": "AB-1","#)),
                None,
            ),
            (
                "zero sector size",
                sample("gpt", r#""sectorsize": 0,"#, &part(r#""uuid": "AB-1","#)),
                None,
            ),
            (
                "dos",
                sample("dos", r#""sectorsize": 512,"#, &part(r#""uuid": "AB-1","#)),
                None,
            ),
            (
                "no guid",
                sample("gpt", r#""sectorsize": 512,"#, &part("")),
                None,
            ),
            (
                "empty guid",
                sample("gpt", r#""sectorsize": 512,"#, &part(r#""uuid": "","#)),
                None,
            ),
            (
                "overflow",
                sample(
                    "gpt",
                    r#""sectorsize": 512,"#,
                    r#"{"start": 1, "size": 18446744073709551615, "uuid": "a"}"#,
                )
                .replace("512,", "1024,"),
                None,
            ),
            ("not json", "sfdisk: cannot open".into(), None),
            ("empty", String::new(), None),
        ];
        for (name, text, want) in cases {
            assert_eq!(parse_sfdisk(&text), want, "{name}");
        }
    }

    #[test]
    fn dumpe2fs_is_parsed() {
        let head = "Filesystem volume name:   <none>\nFilesystem state:         clean\n";
        let cases = [
            (
                "good",
                format!(
                    "{head}Block count:              26214400\nBlock size:               4096\n"
                ),
                Some(26_214_400 * 4096),
            ),
            (
                "1k blocks",
                format!("{head}Block count:              100\nBlock size:               1024\n"),
                Some(102_400),
            ),
            (
                "no count",
                format!("{head}Block size:               4096\n"),
                None,
            ),
            (
                "no size",
                format!("{head}Block count:              100\n"),
                None,
            ),
            (
                "zero size",
                format!("{head}Block count: 100\nBlock size: 0\n"),
                None,
            ),
            (
                "not a number",
                format!("{head}Block count: many\nBlock size: 4096\n"),
                None,
            ),
            (
                "twice",
                format!("{head}Block count: 1\nBlock count: 2\nBlock size: 4096\n"),
                None,
            ),
            (
                "other field",
                format!("{head}Reserved block count: 5\nBlock size: 4096\n"),
                None,
            ),
            (
                "overflow",
                "Block count: 18446744073709551615\nBlock size: 4096\n".into(),
                None,
            ),
            (
                "error",
                "dumpe2fs: Bad magic number in super-block\n".into(),
                None,
            ),
            ("empty", String::new(), None),
        ];
        for (name, text, want) in cases {
            assert_eq!(parse_dumpe2fs(&text).map(|fs| fs.bytes), want, "{name}");
        }
    }

    #[test]
    fn the_minimum_size_is_in_blocks() {
        let line = "Estimated minimum size of the filesystem: 2621440\n";
        assert_eq!(parse_min_size(line, BLOCK), Some(2_621_440 * BLOCK));
        for text in [
            "",
            "resize2fs 1.47.0\n",
            "Estimated minimum size of the filesystem: x\n",
            "Estimated minimum size of the filesystem:\n",
            "Please run 'e2fsck -f /dev/x' first.\n",
            "Estimated minimum size of the filesystem: 18446744073709551615\n",
        ] {
            assert_eq!(parse_min_size(text, BLOCK), None, "{text:?}");
        }
    }

    #[test]
    fn getsz_is_parsed() {
        assert_eq!(parse_getsz("209715200\n"), Some(209_715_200));
        for text in ["", "0\n", "-1\n", "blockdev: no such device\n", "1 2\n"] {
            assert_eq!(parse_getsz(text), None, "{text:?}");
        }
    }

    #[test]
    fn only_a_clean_read_only_check_is_clean() {
        let run = |code: Option<i32>, stdout: &str, stderr: &str| Output {
            code,
            stdout: stdout.into(),
            stderr: stderr.into(),
        };
        let cases = [
            ("clean", run(Some(0), "clean, 1/2 files\n", ""), Some(true)),
            ("errors left", run(Some(4), "Pass 1\n", ""), Some(false)),
            ("fixed", run(Some(1), "", ""), None),
            ("reboot", run(Some(2), "", ""), None),
            ("operational", run(Some(8), "", ""), None),
            ("usage", run(Some(16), "", ""), None),
            ("cancelled", run(Some(32), "", ""), None),
            ("signal", run(None, "", ""), None),
            (
                "mounted, clean",
                run(Some(0), "Warning!  /dev/x is mounted.\n", ""),
                None,
            ),
            (
                "mounted, errors",
                run(Some(4), "", "Warning!  /dev/x is mounted.\n"),
                None,
            ),
        ];
        for (name, output, want) in cases {
            assert_eq!(parse_fsck(&output), want, "{name}");
        }
    }

    /// A disk as the tools would show it, with the commands that run on it.
    #[derive(Clone)]
    struct Disk {
        partitions: Vec<(String, u64, u64)>,
        fs_bytes: u64,
        mapping_sectors: u64,
        min_blocks: u64,
        fsck: i32,
        installed: bool,
    }

    impl Disk {
        fn commands(&self) -> HashMap<String, Option<Output>> {
            let parts: Vec<String> = self
                .partitions
                .iter()
                .map(|(id, start, size)| {
                    format!(r#"{{"node": "/dev/vda", "start": {start}, "size": {size}, "uuid": "{id}"}}"#)
                })
                .collect();
            let table = format!(
                r#"{{"partitiontable": {{"label": "gpt", "unit": "sectors", "sectorsize": 512, "partitions": [{}]}}}}"#,
                parts.join(",")
            );
            let dump = format!(
                "Block count: {}\nBlock size: {BLOCK}\n",
                self.fs_bytes / BLOCK
            );
            let min = format!(
                "Estimated minimum size of the filesystem: {}\n",
                self.min_blocks
            );
            HashMap::from([
                ("sfdisk --json /dev/vda".into(), out(0, &table)),
                ("dumpe2fs -h /dev/mapper/root".into(), out(0, &dump)),
                ("e2fsck -f -n /dev/mapper/root".into(), out(self.fsck, "")),
                (
                    "blockdev --getsz /dev/mapper/root".into(),
                    out(0, &self.mapping_sectors.to_string()),
                ),
                ("resize2fs -P /dev/mapper/root".into(), out(0, &min)),
            ])
        }
    }

    struct Fake {
        commands: HashMap<String, Option<Output>>,
        installed: Option<bool>,
    }

    impl Host for Fake {
        fn run(&self, program: &str, args: &[&str]) -> Option<Output> {
            let key = format!("{program} {}", args.join(" "));
            self.commands.get(&key)?.clone()
        }

        fn exists(&self, path: &Path) -> Option<bool> {
            assert_eq!(path, Path::new(RECORD));
            self.installed
        }
    }

    fn host(disk: &Disk) -> Fake {
        Fake {
            commands: disk.commands(),
            installed: Some(disk.installed),
        }
    }

    fn dev() -> Devices<'static> {
        Devices {
            disk: "/dev/vda",
            mapping: "/dev/mapper/root",
            record: Path::new(RECORD),
        }
    }

    fn untouched() -> Disk {
        Disk {
            partitions: vec![
                ("ROOT-GUID".into(), START, 100 * GIB_SECTORS),
                ("other".into(), 1, 2),
            ],
            fs_bytes: (100 * 1024 - 16) * MIB,
            mapping_sectors: 100 * GIB_SECTORS - 16 * SECTORS_PER_MIB,
            min_blocks: 10 * 1024 * MIB / BLOCK,
            fsck: 0,
            installed: false,
        }
    }

    fn new_partition(id: &str, mib: u64) -> NewPartition {
        NewPartition {
            id: id.into(),
            sectors: mib * SECTORS_PER_MIB,
        }
    }

    fn read(disk: &Disk) -> Result<SavedPlan, String> {
        read_plan(
            &host(disk),
            &dev(),
            "root-guid",
            new_partition("esp-guid", 512),
            new_partition("new-guid", 8192),
        )
    }

    #[test]
    fn a_plan_is_read_from_an_untouched_disk() {
        let plan = read(&untouched()).unwrap();
        assert_eq!(plan.min_fs_bytes, 10 * 1024 * MIB);
        assert_eq!(plan.original_fs_bytes, (100 * 1024 - 16) * MIB);
        assert_eq!(
            plan.original_mapping_sectors,
            100 * GIB_SECTORS - 16 * SECTORS_PER_MIB
        );
        assert_eq!(plan.root.start, START);
        assert_eq!(plan.root.sectors, 100 * GIB_SECTORS);
        assert_eq!(plan.partitions_before, ["ROOT-GUID", "other"]);
        assert!(plan.shrink.fs_mib * MIB > plan.min_fs_bytes);
    }

    #[test]
    fn a_plan_is_refused_when_a_fact_is_unread() {
        let broken: [(&str, &str); 5] = [
            ("no table", "sfdisk --json /dev/vda"),
            ("no size", "dumpe2fs -h /dev/mapper/root"),
            ("no check", "e2fsck -f -n /dev/mapper/root"),
            ("no mapping", "blockdev --getsz /dev/mapper/root"),
            ("no minimum", "resize2fs -P /dev/mapper/root"),
        ];
        for (name, command) in broken {
            for missing in [true, false] {
                let mut fake = host(&untouched());
                // A tool that is missing, or one that fails.
                fake.commands
                    .insert(command.into(), (!missing).then(|| out(1, "")).flatten());
                let got = read_plan(
                    &fake,
                    &dev(),
                    "root-guid",
                    new_partition("esp-guid", 512),
                    new_partition("new-guid", 8192),
                );
                let why = got.expect_err(name);
                assert!(why.contains("could not be read"), "{name}: {why}");
            }
        }
    }

    #[test]
    fn a_plan_is_refused_on_a_disk_that_is_not_untouched() {
        type Change = fn(&mut Disk);
        let cases: [(&str, Change); 8] = [
            ("errors", |d| d.fsck = 4),
            ("no root", |d| d.partitions.remove(0).0.clear()),
            ("new esp exists", |d| {
                d.partitions.push(("ESP-GUID".into(), 1, 1))
            }),
            ("new root exists", |d| {
                d.partitions.push(("NEW-GUID".into(), 1, 1))
            }),
            ("install recorded", |d| d.installed = true),
            ("shrunk fs", |d| d.fs_bytes = 13312 * MIB),
            ("mapping too small", |d| d.mapping_sectors = 1000),
            ("minimum over size", |d| d.min_blocks = u64::MAX / BLOCK),
        ];
        for (name, change) in cases {
            let mut disk = untouched();
            change(&mut disk);
            assert!(read(&disk).is_err(), "{name}");
        }
    }

    #[test]
    fn an_unknown_install_record_is_refused() {
        let mut fake = host(&untouched());
        fake.installed = None;
        let got = read_plan(
            &fake,
            &dev(),
            "root-guid",
            new_partition("esp-guid", 512),
            new_partition("new-guid", 8192),
        );
        assert!(got.is_err());
    }

    fn observed(disk: &Disk, plan: &SavedPlan) -> Observed {
        observe(&host(disk), plan, &dev())
    }

    /// Each action of the set-up step and what it leaves on the disk.
    fn apply(disk: &mut Disk, action: &Action) {
        match action {
            Action::ShrinkFilesystem { fs_mib } => disk.fs_bytes = fs_mib * MIB,
            Action::ShrinkMapping { sectors } => disk.mapping_sectors = *sectors,
            Action::ShrinkPartition { sectors, .. } => {
                disk.partitions[0].2 = *sectors;
            }
            Action::AddEsp(p) | Action::AddRoot(p) => {
                // The tool may write the GUID in upper case.
                disk.partitions
                    .push((p.id.to_ascii_uppercase(), p.start, p.sectors));
            }
            Action::Install { .. } => disk.installed = true,
        }
    }

    #[test]
    fn the_plan_then_each_boundary_gives_the_next_action() {
        let mut disk = untouched();
        let plan = read(&disk).unwrap();
        let mut seen = Vec::new();
        loop {
            match next_step(&plan, &observed(&disk, &plan)) {
                Step::Next(action) => {
                    apply(&mut disk, &action);
                    // A reopened mapping fills its partition after a shrink.
                    if matches!(action, Action::ShrinkPartition { .. }) {
                        disk.mapping_sectors = disk.partitions[0].2
                            - (plan.root.sectors - plan.original_mapping_sectors);
                    }
                    seen.push(action);
                }
                Step::Done => break,
                Step::Refused(why) => panic!("refused after {} actions: {why}", seen.len()),
            }
            assert!(seen.len() <= 6);
        }
        assert_eq!(seen.len(), 6);
        assert!(matches!(seen[0], Action::ShrinkFilesystem { .. }));
        assert!(matches!(seen[5], Action::Install { .. }));
    }

    #[test]
    fn an_unread_fact_is_none_and_the_planner_refuses() {
        let disk = untouched();
        let plan = read(&disk).unwrap();
        type Check = fn(&Observed) -> bool;
        let cases: [(&str, &str, Check); 5] = [
            ("table", "sfdisk --json /dev/vda", |o| {
                o.root.is_none()
                    && o.new_esp.is_none()
                    && o.new_root.is_none()
                    && o.unexpected_partition.is_none()
            }),
            ("size", "dumpe2fs -h /dev/mapper/root", |o| {
                o.fs_bytes.is_none()
            }),
            ("check", "e2fsck -f -n /dev/mapper/root", |o| {
                o.fs_clean.is_none()
            }),
            ("mapping", "blockdev --getsz /dev/mapper/root", |o| {
                o.mapping_sectors.is_none()
            }),
            ("none", "resize2fs -P /dev/mapper/root", |o| {
                o.root.is_some()
            }),
        ];
        for (name, command, check) in cases {
            for result in [None, out(1, "")] {
                let mut fake = host(&disk);
                fake.commands.insert(command.into(), result);
                let got = observe(&fake, &plan, &dev());
                assert!(check(&got), "{name}: {got:?}");
                if name != "none" {
                    assert!(matches!(next_step(&plan, &got), Step::Refused(_)), "{name}");
                }
            }
        }
        let mut fake = host(&disk);
        fake.installed = None;
        let got = observe(&fake, &plan, &dev());
        assert_eq!(got.installed, None);
        assert!(matches!(next_step(&plan, &got), Step::Refused(_)));
    }

    #[test]
    fn a_missing_partition_is_absent_only_in_a_table_that_was_read() {
        let disk = untouched();
        let plan = read(&disk).unwrap();
        let got = observed(&disk, &plan);
        assert_eq!(got.new_esp, Some(None));
        assert_eq!(got.new_root, Some(None));
        assert_eq!(got.installed, Some(false));
        assert_eq!(got.unexpected_partition, Some(false));
    }

    #[test]
    fn a_partition_from_outside_the_move_is_unexpected() {
        let mut disk = untouched();
        let plan = read(&disk).unwrap();
        disk.partitions.push(("stranger".into(), 9, 9));
        assert_eq!(observed(&disk, &plan).unexpected_partition, Some(true));
        assert!(matches!(
            next_step(&plan, &observed(&disk, &plan)),
            Step::Refused(_)
        ));
    }

    #[test]
    fn a_sector_size_of_4k_is_converted() {
        let disk = untouched();
        let plan = read(&disk).unwrap();
        let mut fake = host(&disk);
        let table = format!(
            r#"{{"partitiontable": {{"label": "gpt", "unit": "sectors", "sectorsize": 4096,
            "partitions": [{{"start": {}, "size": {}, "uuid": "ROOT-GUID"}}, {{"start": 1, "size": 1, "uuid": "other"}}]}}}}"#,
            START / 8,
            100 * GIB_SECTORS / 8
        );
        fake.commands
            .insert("sfdisk --json /dev/vda".into(), out(0, &table));
        let got = observe(&fake, &plan, &dev());
        assert_eq!(
            got.root.as_ref().map(|p| (p.start, p.sectors)),
            Some((START, 100 * GIB_SECTORS))
        );
    }
}
