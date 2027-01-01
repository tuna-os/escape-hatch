//! `bootc-rebase side-by-side-check`: step 1 of the move beside the old system
//! (#889, docs/side-by-side.md). It says whether this computer can take that
//! move. It reads only: no `e2fsck`, no mount, no unlock, no write.
//!
//! [`Facts`] is plain data and [`assess`] is pure. [`gather`] reads the live
//! system. A fact that cannot be read is `None`, and `None` refuses.

use std::fmt::Write as _;
use std::path::Path;

use serde::Serialize;

use crate::package_host;

// The same sizes as tests/side-by-side-proto.sh.
const LUKS_HEADER_MIB: u64 = 16;
const HEADROOM_MIB: u64 = 2048;
const NEW_ESP_MIB: u64 = 512;
const NEW_ROOT_MIN_MIB: u64 = 8192;

const MIB: u64 = 1024 * 1024;
const SECTORS_PER_MIB: u64 = MIB / 512;

/// A move takes long enough that a low battery can stop it half way.
const MIN_BATTERY_PERCENT: u8 = 50;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Devicetree {
    /// The computer has no devicetree.
    Absent,
    Model(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Power {
    /// On mains power, or no battery.
    Mains,
    /// On battery, at this percentage.
    Battery(u8),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct FsSize {
    /// The least the root filesystem can hold.
    pub bytes: u64,
    /// `bytes` comes from used space, not from `resize2fs -P`.
    pub estimate: bool,
}

/// What the check knows about the computer.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize)]
pub struct Facts {
    pub arch: Option<String>,
    pub devicetree: Option<Devicetree>,
    pub power: Option<Power>,
    pub uefi: Option<bool>,
    /// `gpt`, `dos`, ...: the table that holds the root partition.
    pub partition_table: Option<String>,
    pub root_fs: Option<String>,
    pub luks: Option<bool>,
    /// The LUKS version is 2.
    pub luks2: Option<bool>,
    pub lvm: Option<bool>,
    /// The LUKS mapping sits directly on a partition.
    pub plain_partition: Option<bool>,
    pub partition_bytes: Option<u64>,
    /// The size of the unlocked LUKS mapping.
    pub mapping_bytes: Option<u64>,
    pub fs_size: Option<FsSize>,
}

/// The sizes the old root shrinks to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ShrinkPlan {
    pub fs_mib: u64,
    /// In 512-byte sectors, like `partition_sectors`.
    pub mapping_sectors: u64,
    pub partition_sectors: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Ready,
    Refused,
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub facts: Facts,
    pub decision: Decision,
    pub refusals: Vec<String>,
    /// Only when ready.
    pub shrink: Option<ShrinkPlan>,
}

/// `sbs_shrink_plan`: the filesystem keeps 10% over its minimum plus the
/// headroom, the mapping is as big as the filesystem, and the partition adds
/// the LUKS header. `None` for a size of zero or one that overflows.
fn shrink_plan(min_bytes: u64, headroom_mib: u64) -> Option<ShrinkPlan> {
    if min_bytes == 0 {
        return None;
    }
    let fs_mib = (min_bytes.checked_mul(11)? / 10)
        .div_ceil(MIB)
        .checked_add(headroom_mib)?;
    Some(ShrinkPlan {
        fs_mib,
        mapping_sectors: fs_mib.checked_mul(SECTORS_PER_MIB)?,
        partition_sectors: fs_mib
            .checked_add(LUKS_HEADER_MIB)?
            .checked_mul(SECTORS_PER_MIB)?,
    })
}

/// `sbs_check_room`: shrinking frees room for the new ESP and new root.
fn check_room(current_sectors: u64, new_sectors: u64) -> bool {
    let need = (NEW_ESP_MIB + NEW_ROOT_MIN_MIB) * SECTORS_PER_MIB;
    current_sectors
        .checked_sub(new_sectors)
        .is_some_and(|freed| freed >= need)
}

/// Decide from `facts`.
pub fn assess(facts: Facts) -> Report {
    let mut no: Vec<String> = Vec::new();
    // `None` is a fact that could not be read; `Some(false)` is unsupported.
    let mut need = |ok: Option<bool>, what: &str, refusal: String| match ok {
        Some(true) => {}
        Some(false) => no.push(refusal),
        None => no.push(format!("{what} could not be read")),
    };
    let f = &facts;
    need(
        f.arch.as_deref().map(|a| matches!(a, "x86_64" | "aarch64")),
        "the processor architecture",
        format!(
            "the processor is {}; only x86_64 and aarch64 are supported",
            f.arch.as_deref().unwrap_or_default()
        ),
    );
    need(
        f.devicetree.as_ref().map(|_| true),
        "the devicetree model",
        String::new(),
    );
    need(
        f.power.map(|p| match p {
            Power::Mains => true,
            Power::Battery(percent) => percent >= MIN_BATTERY_PERCENT,
        }),
        "the power supply",
        format!("the battery is below {MIN_BATTERY_PERCENT}%; connect the charger"),
    );
    need(
        f.uefi,
        "the boot mode",
        "the computer did not start with UEFI".into(),
    );
    need(
        f.root_fs.as_deref().map(|fs| fs == "ext4"),
        "the root filesystem",
        format!(
            "the root filesystem is {}; only ext4 is supported",
            f.root_fs.as_deref().unwrap_or_default()
        ),
    );
    need(
        f.luks,
        "whether the root is encrypted",
        "the root is not encrypted with LUKS".into(),
    );
    need(
        f.lvm.map(|lvm| !lvm),
        "whether the root is on LVM",
        "the root is on LVM".into(),
    );
    // The layout below the mapping only means something for a LUKS root.
    if f.luks == Some(true) {
        need(
            f.luks2,
            "the LUKS version",
            "the root uses an encryption format other than LUKS2".into(),
        );
        need(
            f.plain_partition,
            "what the encrypted root is on",
            "the encrypted root is not directly on a disk partition".into(),
        );
    }
    if f.luks == Some(true) && f.plain_partition == Some(true) {
        need(
            f.partition_table.as_deref().map(|t| t == "gpt"),
            "the partition table type",
            format!(
                "the partition table is {}; only GPT is supported",
                f.partition_table.as_deref().unwrap_or_default()
            ),
        );
        need(
            f.partition_bytes.map(|_| true),
            "the size of the root partition",
            String::new(),
        );
        // A header over 16 MiB would be cut short by the planned partition.
        need(
            f.mapping_bytes.map(|mapping| {
                f.partition_bytes
                    .is_none_or(|part| part.saturating_sub(mapping) <= LUKS_HEADER_MIB * MIB)
            }),
            "the size of the unlocked root",
            format!(
                "the encrypted root has more than {LUKS_HEADER_MIB} MiB before its data, \
                 or does not fill its partition"
            ),
        );
    }
    let plan = f
        .fs_size
        .and_then(|size| shrink_plan(size.bytes, HEADROOM_MIB));
    need(
        plan.map(|plan| {
            f.partition_bytes
                .is_none_or(|part| check_room(part / 512, plan.partition_sectors))
        }),
        "the space used on the root filesystem",
        format!(
            "not enough free space: shrinking the root must free at least {} MiB",
            NEW_ESP_MIB + NEW_ROOT_MIN_MIB
        ),
    );
    let ready = no.is_empty();
    Report {
        decision: if ready {
            Decision::Ready
        } else {
            Decision::Refused
        },
        shrink: plan.filter(|_| ready),
        refusals: no,
        facts,
    }
}

impl Report {
    /// The report as text.
    pub fn render(&self) -> String {
        let f = &self.facts;
        let unknown = || "unknown".to_string();
        let yes_no =
            |v: Option<bool>| v.map_or_else(unknown, |v| (if v { "yes" } else { "no" }).into());
        let mib = |v: Option<u64>| v.map_or_else(unknown, |v| format!("{} MiB", v / MIB));
        let mut s = format!(
            "Side-by-side check: {}\n",
            match self.decision {
                Decision::Ready => "ready",
                Decision::Refused => "refused",
            }
        );
        let lines = [
            ("Architecture", f.arch.clone().unwrap_or_else(unknown)),
            (
                "Devicetree",
                match &f.devicetree {
                    Some(Devicetree::Model(model)) => model.clone(),
                    Some(Devicetree::Absent) => "none".into(),
                    None => unknown(),
                },
            ),
            (
                "Power",
                match f.power {
                    Some(Power::Mains) => "mains".into(),
                    Some(Power::Battery(percent)) => format!("battery, {percent}%"),
                    None => unknown(),
                },
            ),
            ("UEFI", yes_no(f.uefi)),
            (
                "Partition table",
                f.partition_table.clone().unwrap_or_else(unknown),
            ),
            ("Root filesystem", f.root_fs.clone().unwrap_or_else(unknown)),
            ("LUKS", yes_no(f.luks)),
            ("LVM", yes_no(f.lvm)),
            ("Root partition", mib(f.partition_bytes)),
            (
                "Smallest filesystem",
                match f.fs_size {
                    Some(size) if size.estimate => {
                        format!("{} (estimate from used space)", mib(Some(size.bytes)))
                    }
                    size => mib(size.map(|size| size.bytes)),
                },
            ),
        ];
        for (name, value) in lines {
            let _ = writeln!(s, "{name}: {value}");
        }
        for refusal in &self.refusals {
            let _ = writeln!(s, "  [REFUSED] {refusal}");
        }
        if let Some(plan) = self.shrink {
            let _ = writeln!(
                s,
                "Shrink to: filesystem {} MiB, mapping {} sectors, partition {} sectors",
                plan.fs_mib, plan.mapping_sectors, plan.partition_sectors
            );
        }
        s
    }
}

/// Read the live system.
pub fn gather() -> Facts {
    let mountinfo = std::fs::read_to_string("/proc/self/mountinfo").unwrap_or_default();
    let free = rustix::fs::statvfs("/")
        .ok()
        .and_then(|v| v.f_bfree.checked_mul(v.f_frsize));
    let uname = rustix::system::uname();
    gather_at(
        Path::new("/"),
        &mountinfo,
        &uname.machine().to_string_lossy(),
        free,
    )
}

/// Read the system under `root`. `free_bytes` is the free space of `/`.
fn gather_at(root: &Path, mountinfo: &str, arch: &str, free_bytes: Option<u64>) -> Facts {
    let sys = root.join("sys");
    let mut facts = Facts {
        arch: Some(arch.to_string()).filter(|a| !a.is_empty()),
        devicetree: devicetree(&root.join("proc/device-tree/model")),
        power: power(&sys.join("class/power_supply")),
        uefi: sys.join("firmware/efi").try_exists().ok(),
        ..Facts::default()
    };
    let Some(mount) = package_host::mounted_at(&sys, mountinfo, "/") else {
        return facts;
    };
    facts.root_fs = Some(mount.fs_type.clone());
    if !package_host::layers_readable(&sys, &mount.source) {
        return facts;
    }
    facts.luks = Some(mount.on_luks);
    facts.lvm = Some(mount.on_lvm);
    let Some(majmin) = package_host::source_majmin(&mount.source) else {
        return facts;
    };
    let device = sys.join("dev/block").join(majmin);
    if !mount.on_luks {
        return facts;
    }
    facts.luks2 = read_trimmed(&device.join("dm/uuid")).map(|u| u.starts_with("CRYPT-LUKS2-"));
    facts.mapping_bytes = sector_bytes(&device.join("size"));
    // Used space, metadata included: `resize2fs -P` needs root, and what it
    // says about a mounted filesystem is not reliable.
    facts.fs_size = facts
        .mapping_bytes
        .zip(free_bytes)
        .and_then(|(size, free)| size.checked_sub(free))
        .map(|bytes| FsSize {
            bytes,
            estimate: true,
        });
    let Ok(slaves) = std::fs::read_dir(device.join("slaves")) else {
        return facts;
    };
    let slaves: Vec<_> = slaves.flatten().map(|entry| entry.path()).collect();
    let [below] = slaves.as_slice() else {
        facts.plain_partition = (!slaves.is_empty()).then_some(false);
        return facts;
    };
    let plain = below.join("partition").exists() && !below.join("dm").exists();
    facts.plain_partition = Some(plain);
    if plain {
        facts.partition_bytes = sector_bytes(&below.join("size"));
        facts.partition_table = read_trimmed(&below.join("dev")).and_then(|dev| {
            // udev's database, which is readable without root.
            let data = read_trimmed(&root.join("run/udev/data").join(format!("b{dev}")))?;
            data.lines()
                .find_map(|line| {
                    line.strip_prefix("E:ID_PART_ENTRY_SCHEME=")
                        .or_else(|| line.strip_prefix("E:ID_PART_TABLE_TYPE="))
                })
                .map(str::to_string)
        });
    }
    facts
}

fn read_trimmed(path: &Path) -> Option<String> {
    std::fs::read_to_string(path)
        .ok()
        .map(|text| text.trim().to_string())
}

/// A sysfs `size` file, which counts 512-byte sectors.
fn sector_bytes(path: &Path) -> Option<u64> {
    read_trimmed(path)?.parse::<u64>().ok()?.checked_mul(512)
}

fn devicetree(model: &Path) -> Option<Devicetree> {
    match std::fs::read_to_string(model) {
        Ok(text) => Some(Devicetree::Model(
            text.trim_end_matches(['\0', '\n']).to_string(),
        )),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(Devicetree::Absent),
        Err(_) => None,
    }
}

/// From `/sys/class/power_supply`. No battery at all means mains.
fn power(class: &Path) -> Option<Power> {
    let mut mains_online = false;
    let mut mains_seen = false;
    let mut batteries: Vec<Option<u8>> = Vec::new();
    for entry in std::fs::read_dir(class).ok()? {
        let dir = entry.ok()?.path();
        // The battery of a mouse or a headset.
        if read_trimmed(&dir.join("scope")).as_deref() == Some("Device") {
            continue;
        }
        match read_trimmed(&dir.join("type"))?.as_str() {
            "Mains" => {
                mains_seen = true;
                mains_online |= read_trimmed(&dir.join("online")).as_deref() == Some("1");
            }
            "Battery" if read_trimmed(&dir.join("present")).as_deref() != Some("0") => {
                batteries.push(read_trimmed(&dir.join("capacity")).and_then(|c| c.parse().ok()));
            }
            _ => {}
        }
    }
    if mains_online || (batteries.is_empty() && !mains_seen) {
        return Some(Power::Mains);
    }
    // The emptiest battery; an adapter that is off with no battery is unknown.
    let levels: Option<Vec<u8>> = batteries.into_iter().collect();
    levels?.into_iter().min().map(Power::Battery)
}

#[cfg(test)]
mod tests {
    use super::*;

    const GIB: u64 = 1024 * MIB;

    /// A ThinkPad X13s that can take the move.
    fn x13s() -> Facts {
        Facts {
            arch: Some("aarch64".into()),
            devicetree: Some(Devicetree::Model("Lenovo ThinkPad X13s".into())),
            power: Some(Power::Mains),
            uefi: Some(true),
            partition_table: Some("gpt".into()),
            root_fs: Some("ext4".into()),
            luks: Some(true),
            luks2: Some(true),
            lvm: Some(false),
            plain_partition: Some(true),
            partition_bytes: Some(100 * GIB),
            mapping_bytes: Some(100 * GIB - 16 * MIB),
            fs_size: Some(FsSize {
                bytes: 10 * GIB,
                estimate: true,
            }),
        }
    }

    #[test]
    fn shrink_arithmetic_matches_the_prototype() {
        let plan = shrink_plan(10 * GIB, HEADROOM_MIB).unwrap();
        assert_eq!(
            (plan.fs_mib, plan.mapping_sectors, plan.partition_sectors),
            (13312, 13312 * 2048, (13312 + 16) * 2048)
        );
        assert_eq!(shrink_plan(1, 0).unwrap().fs_mib, 1);
        assert_eq!(shrink_plan(0, HEADROOM_MIB), None);
        assert_eq!(shrink_plan(u64::MAX, HEADROOM_MIB), None);
    }

    #[test]
    fn the_move_needs_room_for_the_new_esp_and_root() {
        let need = (512 + 8192) * 2048;
        let (big, small) = (100 * 2048 * 1024, 20 * 2048 * 1024);
        let current = 30 * 2048 * 1024;
        for (current, new, want) in [
            (big, small, true),
            (small, small, false),
            (small, big, false),
            (current, current - need + 1, false),
            (current, current - need, true),
        ] {
            assert_eq!(check_room(current, new), want, "{current} {new}");
        }
    }

    #[test]
    fn an_aarch64_devicetree_computer_is_ready() {
        let r = assess(x13s());
        assert_eq!((r.decision, r.refusals.len()), (Decision::Ready, 0));
        assert_eq!(r.shrink.unwrap().fs_mib, 13312);
        let text = r.render();
        for want in ["Lenovo ThinkPad X13s", "ready", "13312", "estimate"] {
            assert!(text.contains(want), "{text}");
        }
        let json = serde_json::to_value(&r).unwrap();
        assert_eq!(json["decision"], "ready");
        assert_eq!(json["shrink"]["fs_mib"], 13312);
        assert_eq!(json["facts"]["fs_size"]["estimate"], true);
    }

    type Change = fn(&mut Facts);

    fn assert_one_refusal(cases: &[(&str, Change)]) {
        for (name, change) in cases {
            let mut facts = x13s();
            change(&mut facts);
            let r = assess(facts);
            assert_eq!(r.decision, Decision::Refused, "{name}");
            assert_eq!(r.refusals.len(), 1, "{name}: {:?}", r.refusals);
            assert_eq!(r.shrink, None, "{name}");
        }
    }

    #[test]
    fn each_unsupported_fact_is_refused() {
        assert_one_refusal(&[
            ("arch", |f| f.arch = Some("riscv64".into())),
            ("battery", |f| f.power = Some(Power::Battery(49))),
            ("bios", |f| f.uefi = Some(false)),
            ("mbr", |f| f.partition_table = Some("dos".into())),
            ("btrfs", |f| f.root_fs = Some("btrfs".into())),
            ("no luks", |f| f.luks = Some(false)),
            ("luks1", |f| f.luks2 = Some(false)),
            ("lvm", |f| f.lvm = Some(true)),
            ("raid", |f| f.plain_partition = Some(false)),
            ("big header", |f| f.mapping_bytes = Some(99 * GIB)),
            ("full", |f| f.fs_size.as_mut().unwrap().bytes = 85 * GIB),
        ]);
        let mut facts = x13s();
        facts.power = Some(Power::Battery(50));
        assert_eq!(assess(facts).decision, Decision::Ready);
    }

    #[test]
    fn each_unreadable_fact_is_refused() {
        assert_one_refusal(&[
            ("arch", |f| f.arch = None),
            ("devicetree", |f| f.devicetree = None),
            ("power", |f| f.power = None),
            ("uefi", |f| f.uefi = None),
            ("table", |f| f.partition_table = None),
            ("root fs", |f| f.root_fs = None),
            ("luks", |f| f.luks = None),
            ("luks version", |f| f.luks2 = None),
            ("lvm", |f| f.lvm = None),
            ("layout", |f| f.plain_partition = None),
            ("partition size", |f| f.partition_bytes = None),
            ("mapping size", |f| f.mapping_bytes = None),
            ("fs size", |f| f.fs_size = None),
        ]);
        let r = assess(Facts::default());
        assert!(r.refusals.len() >= 8, "{:?}", r.refusals);
    }

    fn write(root: &Path, path: &str, text: &str) {
        std::fs::create_dir_all(root.join(path).parent().unwrap()).unwrap();
        std::fs::write(root.join(path), text).unwrap();
    }

    fn majmin(dev: &str) -> String {
        use std::os::unix::fs::MetadataExt;
        let rdev = std::fs::metadata(dev).unwrap().rdev();
        format!("{}:{}", rustix::fs::major(rdev), rustix::fs::minor(rdev))
    }

    // /dev/null stands for the unlocked root.
    const MOUNTINFO: &str = "1 0 0:1 / / rw - ext4 /dev/null rw\n";

    fn fixture() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let dm = format!("sys/dev/block/{}", majmin("/dev/null"));
        write(root, &format!("{dm}/dm/uuid"), "CRYPT-LUKS2-x\n");
        write(
            root,
            &format!("{dm}/size"),
            &format!("{}\n", (100 * 1024 - 16) * 2048),
        );
        let part = format!("{dm}/slaves/sda3");
        write(root, &format!("{part}/dev"), "8:3\n");
        write(root, &format!("{part}/partition"), "3\n");
        write(root, &format!("{part}/size"), "209715200\n");
        write(root, "run/udev/data/b8:3", "E:ID_PART_ENTRY_SCHEME=gpt\n");
        write(root, "proc/device-tree/model", "Lenovo ThinkPad X13s\0");
        write(root, "sys/firmware/efi/x", "");
        let supply = "sys/class/power_supply";
        write(root, &format!("{supply}/ac/type"), "Mains\n");
        write(root, &format!("{supply}/ac/online"), "0\n");
        write(root, &format!("{supply}/bat/type"), "Battery\n");
        write(root, &format!("{supply}/bat/capacity"), "80\n");
        // A mouse battery says nothing about the computer.
        write(root, &format!("{supply}/mouse/type"), "Battery\n");
        write(root, &format!("{supply}/mouse/scope"), "Device\n");
        write(root, &format!("{supply}/mouse/capacity"), "1\n");
        dir
    }

    fn read(root: &Path) -> Facts {
        gather_at(root, MOUNTINFO, "aarch64", Some(90 * GIB))
    }

    #[test]
    fn facts_are_read_from_the_system() {
        let dir = fixture();
        let want = Facts {
            power: Some(Power::Battery(80)),
            fs_size: Some(FsSize {
                bytes: 10 * GIB - 16 * MIB,
                estimate: true,
            }),
            ..x13s()
        };
        assert_eq!(read(dir.path()), want);

        write(dir.path(), "sys/class/power_supply/ac/online", "1\n");
        assert_eq!(read(dir.path()).power, Some(Power::Mains));
        std::fs::remove_file(dir.path().join("proc/device-tree/model")).unwrap();
        assert_eq!(read(dir.path()).devicetree, Some(Devicetree::Absent));
    }

    #[test]
    fn what_cannot_be_read_stays_unknown() {
        let dir = fixture();
        let root = dir.path();
        std::fs::remove_file(root.join("sys/class/power_supply/bat/capacity")).unwrap();
        std::fs::remove_file(root.join("run/udev/data/b8:3")).unwrap();
        // A directory where the file should be: present, but not readable.
        std::fs::remove_file(root.join("proc/device-tree/model")).unwrap();
        std::fs::create_dir(root.join("proc/device-tree/model")).unwrap();
        let f = gather_at(root, MOUNTINFO, "aarch64", None);
        assert_eq!(
            (f.power, f.partition_table, f.devicetree, f.fs_size),
            (None, None, None, None)
        );

        let f = gather_at(root, "", "aarch64", Some(1));
        assert_eq!(
            (
                f.root_fs,
                f.luks,
                f.lvm,
                f.plain_partition,
                f.partition_bytes
            ),
            (None, None, None, None, None)
        );
    }
}
