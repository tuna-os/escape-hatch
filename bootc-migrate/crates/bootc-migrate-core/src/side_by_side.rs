//! `bootc-rebase side-by-side-check`: step 1 of the move beside the old system
//! (#889, docs/side-by-side.md). It says whether this computer can take that
//! move. It reads only: no `e2fsck`, no mount, no unlock, no write.
//!
//! [`Facts`] is plain data and [`assess`] is pure. [`gather`] reads the live
//! system. A fact that cannot be read is `None`, and `None` refuses.

use std::fmt::Write as _;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::package_host;

// The same sizes as tests/side-by-side-proto.sh.
pub(crate) const LUKS_HEADER_MIB: u64 = 16;
pub(crate) const HEADROOM_MIB: u64 = 2048;
pub(crate) const NEW_ESP_MIB: u64 = 512;
pub(crate) const NEW_ROOT_MIN_MIB: u64 = 8192;

pub(crate) const MIB: u64 = 1024 * 1024;
pub(crate) const SECTORS_PER_MIB: u64 = MIB / 512;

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
    /// On external power (mains, USB or wireless), or no battery.
    Mains,
    /// On battery, at this percentage.
    Battery(u8),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct FsSize {
    /// The least the root filesystem can hold: its used space, or the share
    /// of it that its used inodes need, whichever is larger.
    pub bytes: u64,
    /// `bytes` comes from `statvfs`, not from `resize2fs -P`.
    pub estimate: bool,
}

/// What `statvfs` says about `/`.
#[derive(Debug, Clone, Copy)]
struct Space {
    free_bytes: u64,
    inodes: u64,
    free_inodes: u64,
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
    /// The root filesystem is on a LUKS mapping that sits directly on a
    /// partition.
    pub plain_partition: Option<bool>,
    pub partition_bytes: Option<u64>,
    /// The size of the unlocked LUKS mapping.
    pub mapping_bytes: Option<u64>,
    pub fs_size: Option<FsSize>,
}

/// The sizes the old root shrinks to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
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
pub(crate) fn shrink_plan(min_bytes: u64, headroom_mib: u64) -> Option<ShrinkPlan> {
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
pub(crate) fn check_room(current_sectors: u64, new_sectors: u64) -> bool {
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
    // Only a LUKS root is shrunk, and only its size is read.
    if f.luks == Some(true) {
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
    }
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
                        format!(
                            "{} (estimate from used space and inodes)",
                            mib(Some(size.bytes))
                        )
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
    let space = rustix::fs::statvfs("/").ok().and_then(|v| {
        Some(Space {
            free_bytes: v.f_bfree.checked_mul(v.f_frsize)?,
            inodes: v.f_files,
            free_inodes: v.f_ffree,
        })
    });
    let uname = rustix::system::uname();
    gather_at(
        Path::new("/"),
        &mountinfo,
        &uname.machine().to_string_lossy(),
        space,
    )
}

/// Read the system under `root`. `space` is that of `/`.
fn gather_at(root: &Path, mountinfo: &str, arch: &str, space: Option<Space>) -> Facts {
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
    facts.luks2 = luks2(&sys, &device, 0);
    // LVM or another layer can sit between the filesystem and LUKS.
    let on_mapping = read_trimmed(&device.join("dm/uuid")).map(|u| u.starts_with("CRYPT-"));
    let device_bytes = sector_bytes(&device.join("size"));
    if on_mapping == Some(true) {
        facts.mapping_bytes = device_bytes;
    }
    // `resize2fs -P` needs root, and what it says about a mounted filesystem
    // is not reliable.
    facts.fs_size = device_bytes
        .zip(space)
        .and_then(|(size, space)| smallest_size(size, space))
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
    let plain =
        on_mapping == Some(true) && below.join("partition").exists() && !below.join("dm").exists();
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

/// Whether the first dm-crypt layer at or under `device` is LUKS2.
fn luks2(sys: &Path, device: &Path, depth: u8) -> Option<bool> {
    if let Some(uuid) = read_trimmed(&device.join("dm/uuid"))
        && uuid.starts_with("CRYPT-")
    {
        return Some(uuid.starts_with("CRYPT-LUKS2-"));
    }
    if depth > 8 {
        return None;
    }
    std::fs::read_dir(device.join("slaves"))
        .ok()?
        .flatten()
        .find_map(|slave| {
            let majmin = read_trimmed(&slave.path().join("dev"))?;
            luks2(sys, &sys.join("dev/block").join(majmin), depth + 1)
        })
}

/// The used space of a filesystem on `size` bytes, metadata included. ext4 has
/// a fixed number of inodes per block group, so the used inodes also set how
/// many groups, and so what share of `size`, it must keep.
fn smallest_size(size: u64, space: Space) -> Option<u64> {
    let used = size.checked_sub(space.free_bytes)?;
    let used_inodes = space.inodes.checked_sub(space.free_inodes)?;
    // A filesystem with no fixed inodes (btrfs) reports zero of them.
    let for_inodes = (u128::from(size) * u128::from(used_inodes))
        .checked_div(u128::from(space.inodes))
        .unwrap_or(0);
    Some(used.max(u64::try_from(for_inodes).ok()?))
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

fn read_number(path: &Path) -> Option<u64> {
    read_trimmed(path)?.parse().ok()
}

/// `capacity`, which some drivers do not have (`qcom_battmgr` on the X13s in
/// Linux 6.12), or else the energy or the charge as a share of the full value.
fn battery_percent(dir: &Path) -> Option<u8> {
    if let Some(percent) = read_number(&dir.join("capacity")) {
        return u8::try_from(percent).ok();
    }
    ["energy", "charge"].into_iter().find_map(|kind| {
        let now = read_number(&dir.join(format!("{kind}_now")))?;
        let full = read_number(&dir.join(format!("{kind}_full")))?;
        let percent = now.checked_mul(100)?.checked_div(full)?;
        // A worn or new battery can hold more than its `full` value.
        u8::try_from(percent.min(100)).ok()
    })
}

/// From `/sys/class/power_supply`. No battery at all means mains.
fn power(class: &Path) -> Option<Power> {
    let mut external = false;
    let mut mains_seen = false;
    let mut batteries: Vec<Option<u8>> = Vec::new();
    for entry in std::fs::read_dir(class).ok()? {
        let dir = entry.ok()?.path();
        // The battery of a mouse or a headset.
        if read_trimmed(&dir.join("scope")).as_deref() == Some("Device") {
            continue;
        }
        // `online` is 1, or 2 for a programmable USB supply.
        let online = || read_number(&dir.join("online")).is_some_and(|v| v > 0);
        match read_trimmed(&dir.join("type"))?.as_str() {
            "Mains" => {
                mains_seen = true;
                external |= online();
            }
            // A charger on USB (`USB`, `USB_PD`, ...) or wireless. An unused
            // port says nothing about whether the computer has mains.
            kind if kind.starts_with("USB") || kind == "Wireless" => external |= online(),
            "Battery" if read_trimmed(&dir.join("present")).as_deref() != Some("0") => {
                batteries.push(battery_percent(&dir));
            }
            _ => {}
        }
    }
    if external || (batteries.is_empty() && !mains_seen) {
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
        assert_eq!(r.refusals.len(), 7, "{:?}", r.refusals);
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
        gather_at(root, MOUNTINFO, "aarch64", Some(space(1000, 950)))
    }

    /// 90 GiB free.
    fn space(inodes: u64, free_inodes: u64) -> Space {
        Space {
            free_bytes: 90 * GIB,
            inodes,
            free_inodes,
        }
    }

    const SUPPLY: &str = "sys/class/power_supply";

    #[test]
    fn a_root_without_luks_has_one_refusal() {
        let dir = fixture();
        let dm = format!("sys/dev/block/{}", majmin("/dev/null"));
        std::fs::remove_dir_all(dir.path().join(&dm)).unwrap();
        write(dir.path(), &format!("{dm}/partition"), "3\n");
        let r = assess(read(dir.path()));
        assert_eq!(r.facts.luks, Some(false));
        assert_eq!(r.refusals.len(), 1, "{:?}", r.refusals);
    }

    /// The root's device is a layer with `uuid` over an unlocked `crypt`.
    fn stacked(uuid: &str, crypt: &str) -> Report {
        let dir = fixture();
        let root = dir.path();
        let top = format!("sys/dev/block/{}", majmin("/dev/null"));
        std::fs::remove_dir_all(root.join(&top)).unwrap();
        write(root, &format!("{top}/dm/uuid"), uuid);
        write(root, &format!("{top}/size"), "209715168\n");
        write(root, &format!("{top}/slaves/dm-0/dev"), "253:0\n");
        write(root, "sys/dev/block/253:0/dm/uuid", crypt);
        write(root, "sys/dev/block/253:0/slaves/sda3/dev", "8:3\n");
        assess(read(root))
    }

    #[test]
    fn a_layer_above_luks_does_not_change_the_luks_version() {
        for (uuid, lvm, refusals) in [("LVM-x", true, 2), ("mpath-x", false, 1)] {
            let r = stacked(uuid, "CRYPT-LUKS2-x\n");
            let f = &r.facts;
            assert_eq!(
                (f.luks, f.luks2, f.lvm, f.mapping_bytes),
                (Some(true), Some(true), Some(lvm), None),
                "{uuid}"
            );
            assert_eq!(r.refusals.len(), refusals, "{uuid}: {:?}", r.refusals);

            let r = stacked(uuid, "CRYPT-LUKS1-x\n");
            assert_eq!(r.facts.luks2, Some(false), "{uuid}");
        }
    }

    #[test]
    fn a_usb_or_wireless_charger_is_external_power() {
        for (kind, online, want) in [
            ("USB", "1", Power::Mains),
            ("USB_PD", "1", Power::Mains),
            // A programmable USB PD supply.
            ("USB", "2", Power::Mains),
            ("Wireless", "1", Power::Mains),
            ("USB", "0", Power::Battery(80)),
        ] {
            let dir = fixture();
            write(dir.path(), &format!("{SUPPLY}/other/type"), kind);
            write(dir.path(), &format!("{SUPPLY}/other/online"), online);
            assert_eq!(read(dir.path()).power, Some(want), "{kind} {online}");

            write(dir.path(), &format!("{SUPPLY}/other/scope"), "Device\n");
            assert_eq!(read(dir.path()).power, Some(Power::Battery(80)), "{kind}");
        }
        // A computer with no battery and an unused USB port is on mains.
        let dir = fixture();
        for name in ["ac", "bat"] {
            std::fs::remove_dir_all(dir.path().join(SUPPLY).join(name)).unwrap();
        }
        write(dir.path(), &format!("{SUPPLY}/port/type"), "USB\n");
        write(dir.path(), &format!("{SUPPLY}/port/online"), "0\n");
        assert_eq!(read(dir.path()).power, Some(Power::Mains));
    }

    #[test]
    fn a_battery_without_capacity_gives_its_level_from_energy_or_charge() {
        type Files = &'static [(&'static str, &'static str)];
        let cases: [(Files, Option<Power>); 5] = [
            (
                &[("energy_now", "30"), ("energy_full", "40")],
                Some(Power::Battery(75)),
            ),
            (
                &[("charge_now", "1"), ("charge_full", "4")],
                Some(Power::Battery(25)),
            ),
            (
                &[
                    ("energy_now", "1"),
                    ("energy_full", "0"),
                    ("charge_now", "41"),
                    ("charge_full", "40"),
                ],
                Some(Power::Battery(100)),
            ),
            (&[("energy_now", "1"), ("energy_full", "0")], None),
            (&[("charge_now", "1")], None),
        ];
        for (files, want) in cases {
            let dir = fixture();
            let bat = format!("{SUPPLY}/bat");
            std::fs::remove_file(dir.path().join(&bat).join("capacity")).unwrap();
            for (name, value) in files {
                write(dir.path(), &format!("{bat}/{name}"), value);
            }
            assert_eq!(read(dir.path()).power, want, "{files:?}");
        }
    }

    #[test]
    fn used_inodes_limit_how_far_the_root_shrinks() {
        let dir = fixture();
        let facts = gather_at(dir.path(), MOUNTINFO, "aarch64", Some(space(1000, 400)));
        let mapping = 100 * GIB - 16 * MIB;
        assert_eq!(facts.fs_size.unwrap().bytes, mapping * 600 / 1000);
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

        let f = gather_at(root, "", "aarch64", Some(space(1, 1)));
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
