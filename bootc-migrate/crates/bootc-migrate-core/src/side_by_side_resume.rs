//! Where to continue the set-up step of the move beside the old system (#889,
//! step 3 of docs/side-by-side.md) after a stop between two of its actions.
//!
//! [`next_step`] is pure: it runs no command and writes nothing. Only
//! `side_by_side_apply` calls it, and nothing calls that yet. It does not cover a power loss inside `resize2fs` or inside a
//! partition table write.

use serde::{Deserialize, Serialize};

use crate::side_by_side::{
    HEADROOM_MIB, LUKS_HEADER_MIB, MIB, NEW_ESP_MIB, NEW_ROOT_MIN_MIB, SECTORS_PER_MIB, ShrinkPlan,
    check_room, shrink_plan,
};

/// How far under the asked size a successful `resize2fs` may leave the
/// filesystem. It drops a last block group that is too short for the metadata
/// of the group: with 4 KiB blocks about 6 MiB with the defaults, and under
/// 16 MiB with four times as many inodes.
const RESIZE_SHORT_MIB: u64 = 16;

/// A GPT partition, as the disk has it. Sizes are in 512-byte sectors.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Partition {
    /// The GPT partition GUID.
    pub id: String,
    pub start: u64,
    pub sectors: u64,
}

/// A partition the move adds. Its GUID is chosen before it exists.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct NewPartition {
    pub id: String,
    pub sectors: u64,
}

/// Made once, before anything changes, and saved. Never computed again from a
/// disk that is partly changed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SavedPlan {
    /// What `resize2fs -P` gives, in bytes. Not the estimate of the check.
    pub min_fs_bytes: u64,
    /// The size of the ext4 filesystem before the move.
    pub original_fs_bytes: u64,
    /// The size of the LUKS mapping before the move. The rest of the partition
    /// is what lies before the data: the LUKS header.
    pub original_mapping_sectors: u64,
    pub shrink: ShrinkPlan,
    /// The old root partition before the move.
    pub root: Partition,
    /// Where the new partitions go.
    pub new_esp: Partition,
    pub new_root: Partition,
    /// The GUIDs of all partitions the disk had before the move, the old root
    /// included. Any other partition that is not a new one of the plan did not
    /// come from the move.
    pub partitions_before: Vec<String>,
}

/// What is on the computer now. `None` is a fact that could not be read.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Observed {
    pub root: Option<Partition>,
    pub fs_bytes: Option<u64>,
    /// A forced, read-only `e2fsck` found nothing.
    pub fs_clean: Option<bool>,
    /// The size of the LUKS mapping that is open now. It is not kept on the
    /// disk: a mapping that is opened again fills its partition, less the
    /// header.
    pub mapping_sectors: Option<u64>,
    /// `Some(None)`: there is no such partition.
    pub new_esp: Option<Option<Partition>>,
    pub new_root: Option<Option<Partition>>,
    /// A partition that was not there before the move and is not in the plan.
    pub unexpected_partition: Option<bool>,
    /// The install was recorded as complete.
    pub installed: Option<bool>,
}

/// One action of the set-up step, with all that it may change.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    ShrinkFilesystem {
        fs_mib: u64,
    },
    ShrinkMapping {
        sectors: u64,
    },
    ShrinkPartition {
        id: String,
        sectors: u64,
    },
    AddEsp(Partition),
    AddRoot(Partition),
    /// Format the two new partitions, then install on them. The old root is
    /// not formatted.
    Install {
        esp: String,
        root: String,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Step {
    Next(Action),
    Done,
    /// Why the move cannot continue.
    Refused(String),
}

impl Partition {
    /// The same partition: GUIDs are equal whatever their case.
    fn is(&self, other: &Partition) -> bool {
        self.id.eq_ignore_ascii_case(&other.id)
            && self.start == other.start
            && self.sectors == other.sectors
    }
}

/// Whether two partition GUIDs are the same, whatever their case.
pub(crate) fn same_id(a: &str, b: &str) -> bool {
    a.eq_ignore_ascii_case(b)
}

impl SavedPlan {
    /// The plan for a computer that nothing has changed yet.
    pub fn new(
        min_fs_bytes: u64,
        original_fs_bytes: u64,
        original_mapping_sectors: u64,
        root: Partition,
        new_esp: NewPartition,
        new_root: NewPartition,
        partitions_before: Vec<String>,
    ) -> Result<Self, String> {
        let shrink = shrink_plan(min_fs_bytes, HEADROOM_MIB)
            .ok_or("the smallest filesystem size is not usable")?;
        // From the first 1 MiB boundary after the shrunk root.
        let esp_start = root
            .start
            .checked_add(shrink.partition_sectors)
            .and_then(|end| end.checked_next_multiple_of(SECTORS_PER_MIB));
        let root_start = esp_start.and_then(|start| start.checked_add(new_esp.sectors));
        let (Some(esp_start), Some(root_start)) = (esp_start, root_start) else {
            return Err("the new partitions do not fit on a disk".into());
        };
        let place = |new: NewPartition, start| Partition {
            id: new.id,
            start,
            sectors: new.sectors,
        };
        let plan = Self {
            min_fs_bytes,
            original_fs_bytes,
            original_mapping_sectors,
            shrink,
            root,
            new_esp: place(new_esp, esp_start),
            new_root: place(new_root, root_start),
            partitions_before,
        };
        plan.check()?;
        Ok(plan)
    }

    /// A saved plan is read from a file, so it is checked before each use.
    pub(crate) fn check(&self) -> Result<(), String> {
        let refuse = |ok: bool, why: &str| ok.then_some(()).ok_or_else(|| why.to_string());
        refuse(
            shrink_plan(self.min_fs_bytes, HEADROOM_MIB) == Some(self.shrink),
            "the saved sizes do not follow from the smallest filesystem size",
        )?;
        refuse(
            self.shrink.fs_mib.checked_mul(MIB).is_some_and(|planned| {
                planned < self.original_fs_bytes
                    && self
                        .original_mapping_sectors
                        .checked_mul(512)
                        .is_some_and(|mapping| self.original_fs_bytes <= mapping)
            }),
            "the filesystem cannot shrink to the planned size",
        )?;
        // A longer header would be cut short by the planned partition.
        refuse(
            self.root
                .sectors
                .checked_sub(self.original_mapping_sectors)
                .is_some_and(|header| header <= LUKS_HEADER_MIB * SECTORS_PER_MIB),
            "the unlocked root does not fit its partition with a LUKS header",
        )?;
        let Some(end) = self.root.start.checked_add(self.root.sectors) else {
            return Err("the old root partition does not fit on a disk".into());
        };
        refuse(
            check_room(self.root.sectors, self.shrink.partition_sectors),
            "shrinking the root does not free enough room",
        )?;
        // No overflow: the shrunk root is smaller than the original one.
        let freed = self.root.start + self.shrink.partition_sectors;
        let fits = |new: &Partition, min_mib: u64| {
            new.sectors >= min_mib * SECTORS_PER_MIB
                && new.sectors.is_multiple_of(SECTORS_PER_MIB)
                && new.start.is_multiple_of(SECTORS_PER_MIB)
                && new.start >= freed
                && new
                    .start
                    .checked_add(new.sectors)
                    .is_some_and(|new_end| new_end <= end)
        };
        let (a, b) = (&self.new_esp, &self.new_root);
        refuse(
            fits(a, NEW_ESP_MIB)
                && fits(b, NEW_ROOT_MIN_MIB)
                && (a.start + a.sectors <= b.start || b.start + b.sectors <= a.start),
            "the new partitions are too small or do not fit in the freed space",
        )?;
        let [old, esp, new] = [&self.root.id, &self.new_esp.id, &self.new_root.id];
        refuse(
            ![old, esp, new].iter().any(|id| id.is_empty())
                && !same_id(old, esp)
                && !same_id(old, new)
                && !same_id(esp, new),
            "the partitions do not each have their own identity",
        )?;
        let before = &self.partitions_before;
        refuse(
            before.iter().any(|id| same_id(id, old))
                && !before
                    .iter()
                    .any(|id| id.is_empty() || same_id(id, esp) || same_id(id, new)),
            "the partitions from before the move do not fit the plan",
        )
    }
}

/// The next action of the set-up step, from the saved plan and the disk now.
pub fn next_step(plan: &SavedPlan, seen: &Observed) -> Step {
    match plan.check().and_then(|()| decide(plan, seen)) {
        Ok(Some(action)) => Step::Next(action),
        Ok(None) => Step::Done,
        Err(why) => Step::Refused(why),
    }
}

/// `None` is done. `plan` has passed [`SavedPlan::check`].
fn decide(plan: &SavedPlan, seen: &Observed) -> Result<Option<Action>, String> {
    let unread = |what: &str| format!("{what} could not be read");
    let root = seen
        .root
        .as_ref()
        .ok_or_else(|| unread("the old root partition"))?;
    let fs_bytes = seen.fs_bytes.ok_or_else(|| unread("the filesystem size"))?;
    let clean = seen
        .fs_clean
        .ok_or_else(|| unread("the filesystem check"))?;
    let mapping = seen
        .mapping_sectors
        .ok_or_else(|| unread("the size of the unlocked root"))?;
    let esp = seen.new_esp.as_ref().ok_or_else(|| unread("the new ESP"))?;
    let new_root = seen
        .new_root
        .as_ref()
        .ok_or_else(|| unread("the new root"))?;
    let unexpected = seen
        .unexpected_partition
        .ok_or_else(|| unread("the partition table"))?;
    let installed = seen.installed.ok_or_else(|| unread("the install record"))?;

    if !clean {
        return Err("the old filesystem has errors".into());
    }
    if unexpected {
        return Err("the disk has a partition that the move did not make".into());
    }
    if !same_id(&root.id, &plan.root.id) || root.start != plan.root.start {
        return Err("the old root partition is not the one in the plan".into());
    }
    let planned_fs = plan.shrink.fs_mib * MIB;
    let fs_shrunk = (planned_fs - RESIZE_SHORT_MIB * MIB..=planned_fs).contains(&fs_bytes);
    let shrunk = root.sectors != plan.root.sectors;
    // What a mapping covers when it is opened and fills the partition. The
    // header is as long as before the move.
    let filled = root
        .sectors
        .checked_sub(plan.root.sectors - plan.original_mapping_sectors);
    let holds_fs = |sectors: u64| {
        sectors
            .checked_mul(512)
            .is_some_and(|bytes| bytes >= fs_bytes)
    };
    if shrunk && !filled.is_some_and(holds_fs) {
        return Err("the old root partition is too small for its filesystem".into());
    }
    if shrunk && root.sectors != plan.shrink.partition_sectors {
        return Err("the old root partition has a size that is not in the plan".into());
    }
    // The partition shrinks last, so the filesystem has shrunk by then.
    if !fs_shrunk && (shrunk || fs_bytes != plan.original_fs_bytes) {
        return Err("the old filesystem has a size that is not in the plan".into());
    }
    if !holds_fs(mapping) {
        return Err("the unlocked root is smaller than its filesystem".into());
    }
    if mapping != plan.shrink.mapping_sectors && Some(mapping) != filled {
        return Err("the unlocked root has a size that is not in the plan".into());
    }

    if !shrunk {
        if esp.is_some() || new_root.is_some() || installed {
            return Err("the move went past the shrink, but the old root is not shrunk".into());
        }
        return Ok(Some(if !fs_shrunk {
            Action::ShrinkFilesystem {
                fs_mib: plan.shrink.fs_mib,
            }
        } else if mapping != plan.shrink.mapping_sectors {
            Action::ShrinkMapping {
                sectors: plan.shrink.mapping_sectors,
            }
        } else {
            Action::ShrinkPartition {
                id: plan.root.id.clone(),
                sectors: plan.shrink.partition_sectors,
            }
        }));
    }

    if esp.as_ref().is_some_and(|p| !p.is(&plan.new_esp))
        || new_root.as_ref().is_some_and(|p| !p.is(&plan.new_root))
    {
        return Err("a new partition is not the one in the plan".into());
    }
    match (esp, new_root) {
        (Some(_), Some(_)) if installed => Ok(None),
        (Some(_), Some(_)) => Ok(Some(Action::Install {
            esp: plan.new_esp.id.clone(),
            root: plan.new_root.id.clone(),
        })),
        _ if installed => Err("the install is recorded, but a new partition is missing".into()),
        (None, None) => Ok(Some(Action::AddEsp(plan.new_esp.clone()))),
        (Some(_), None) => Ok(Some(Action::AddRoot(plan.new_root.clone()))),
        (None, Some(_)) => Err("the new root exists without the new ESP".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GIB_SECTORS: u64 = 1024 * SECTORS_PER_MIB;
    const START: u64 = 3_000_000;

    fn new_partition(id: &str, mib: u64) -> NewPartition {
        NewPartition {
            id: id.into(),
            sectors: mib * SECTORS_PER_MIB,
        }
    }

    fn plan() -> SavedPlan {
        SavedPlan::new(
            10 * 1024 * MIB,
            (100 * 1024 - 16) * MIB,
            100 * GIB_SECTORS - 16 * SECTORS_PER_MIB,
            Partition {
                id: "old".into(),
                start: START,
                sectors: 100 * GIB_SECTORS,
            },
            new_partition("esp", 512),
            new_partition("new", 8192),
            vec!["old".into(), "other".into()],
        )
        .unwrap()
    }

    /// Before the move.
    fn untouched() -> Observed {
        let plan = plan();
        Observed {
            fs_bytes: Some(plan.original_fs_bytes),
            fs_clean: Some(true),
            mapping_sectors: Some(plan.root.sectors - 16 * SECTORS_PER_MIB),
            root: Some(plan.root),
            new_esp: Some(None),
            new_root: Some(None),
            unexpected_partition: Some(false),
            installed: Some(false),
        }
    }

    type Change = fn(&mut Observed);

    fn fs_shrunk(o: &mut Observed) {
        o.fs_bytes = Some(plan().shrink.fs_mib * MIB);
    }

    fn mapping_shrunk(o: &mut Observed) {
        o.mapping_sectors = Some(plan().shrink.mapping_sectors);
    }

    fn partition_shrunk(o: &mut Observed) {
        o.root.as_mut().unwrap().sectors = plan().shrink.partition_sectors;
    }

    fn esp_added(o: &mut Observed) {
        o.new_esp = Some(Some(plan().new_esp));
    }

    fn root_added(o: &mut Observed) {
        o.new_root = Some(Some(plan().new_root));
    }

    fn installed(o: &mut Observed) {
        o.installed = Some(true);
    }

    /// What each action leaves behind, in order.
    const BOUNDARIES: [Change; 6] = [
        fs_shrunk,
        mapping_shrunk,
        partition_shrunk,
        esp_added,
        root_added,
        installed,
    ];

    fn after(actions: usize) -> Observed {
        let mut seen = untouched();
        for change in &BOUNDARIES[..actions] {
            change(&mut seen);
        }
        seen
    }

    fn actions() -> [Action; 6] {
        let p = plan();
        [
            Action::ShrinkFilesystem {
                fs_mib: p.shrink.fs_mib,
            },
            Action::ShrinkMapping {
                sectors: p.shrink.mapping_sectors,
            },
            Action::ShrinkPartition {
                id: "old".into(),
                sectors: p.shrink.partition_sectors,
            },
            Action::AddEsp(p.new_esp),
            Action::AddRoot(p.new_root),
            Action::Install {
                esp: "esp".into(),
                root: "new".into(),
            },
        ]
    }

    #[test]
    fn each_boundary_gives_the_next_action() {
        for (done, action) in actions().into_iter().enumerate() {
            let got = next_step(&plan(), &after(done));
            assert_eq!(got, Step::Next(action), "after {done} actions");
        }
        assert_eq!(next_step(&plan(), &after(6)), Step::Done);
    }

    #[test]
    fn guids_are_compared_without_regard_to_case() {
        let mut seen = after(5);
        seen.root.as_mut().unwrap().id = "OLD".into();
        other(&mut seen.new_esp).id = "ESP".into();
        assert_eq!(next_step(&plan(), &seen), Step::Next(actions()[5].clone()));
    }

    #[test]
    fn a_reopened_mapping_is_resized_again() {
        let mut seen = after(2);
        seen.mapping_sectors = untouched().mapping_sectors;
        assert_eq!(next_step(&plan(), &seen), Step::Next(actions()[1].clone()));
    }

    #[test]
    fn a_saved_plan_survives_a_restart() {
        let text = serde_json::to_string(&plan()).unwrap();
        assert_eq!(serde_json::from_str::<SavedPlan>(&text).unwrap(), plan());
    }

    fn assert_refused(plan: &SavedPlan, seen: &Observed, name: &str) {
        let got = next_step(plan, seen);
        assert!(matches!(got, Step::Refused(_)), "{name}: {got:?}");
    }

    #[test]
    fn an_unread_fact_is_refused_at_every_boundary() {
        let cases: [Change; 8] = [
            |o| o.root = None,
            |o| o.fs_bytes = None,
            |o| o.fs_clean = None,
            |o| o.mapping_sectors = None,
            |o| o.new_esp = None,
            |o| o.new_root = None,
            |o| o.unexpected_partition = None,
            |o| o.installed = None,
        ];
        for done in 0..=6 {
            for (case, change) in cases.iter().enumerate() {
                let mut seen = after(done);
                change(&mut seen);
                assert_refused(&plan(), &seen, &format!("case {case} after {done}"));
            }
        }
    }

    #[test]
    fn a_disk_the_order_cannot_produce_is_refused() {
        let cases: [(&str, usize, Change); 17] = [
            ("dirty", 1, |o| o.fs_clean = Some(false)),
            ("unexpected", 3, |o| o.unexpected_partition = Some(true)),
            ("other root", 0, |o| {
                o.root.as_mut().unwrap().id = "x".into()
            }),
            ("moved root", 3, |o| o.root.as_mut().unwrap().start += 1),
            ("fs size", 1, |o| *o.fs_bytes.as_mut().unwrap() += MIB),
            ("partition size", 3, |o| {
                o.root.as_mut().unwrap().sectors += 1
            }),
            ("small partition", 3, |o| {
                o.root.as_mut().unwrap().sectors -= 1
            }),
            ("partition before fs", 0, partition_shrunk),
            ("esp before shrink", 2, esp_added),
            ("root before shrink", 0, root_added),
            ("root before esp", 3, root_added),
            ("installed too soon", 4, installed),
            ("other esp", 4, |o| other(&mut o.new_esp).id = "x".into()),
            ("esp size", 4, |o| other(&mut o.new_esp).sectors += 1),
            ("root size", 5, |o| other(&mut o.new_root).sectors -= 1),
            ("esp on old root", 4, |o| other(&mut o.new_esp).start -= 1),
            ("new overlap", 5, |o| other(&mut o.new_root).start -= 1),
        ];
        for (name, done, change) in cases {
            let mut seen = after(done);
            change(&mut seen);
            assert_refused(&plan(), &seen, name);
        }
    }

    /// The mapping must hold the filesystem and be a size that the order
    /// leaves: the planned one, or one that fills its partition.
    #[test]
    fn a_wrong_mapping_size_is_refused_at_every_boundary() {
        type Size = fn(u64) -> u64;
        let cases: [(&str, Size); 4] = [
            // What a data offset of 32 MiB leaves after the shrink.
            ("under the filesystem", |_| {
                plan().shrink.mapping_sectors - 16 * SECTORS_PER_MIB
            }),
            ("over the partition", |partition| partition + 1),
            ("fills the partition but for one sector", |partition| {
                partition - 16 * SECTORS_PER_MIB - 1
            }),
            ("another data offset", |partition| {
                partition - 8 * SECTORS_PER_MIB
            }),
        ];
        for done in 0..=6 {
            for (name, size) in cases {
                let mut seen = after(done);
                let partition = seen.root.as_ref().unwrap().sectors;
                seen.mapping_sectors = Some(size(partition));
                assert_refused(&plan(), &seen, &format!("{name} after {done}"));
            }
        }
        // The mapping does not shrink before the filesystem.
        let mut seen = untouched();
        mapping_shrunk(&mut seen);
        assert_refused(&plan(), &seen, "mapping before filesystem");
    }

    #[test]
    fn a_mapping_that_is_open_over_the_partition_shrink_is_accepted() {
        for done in 3..=6 {
            let mut reopened = after(done);
            reopened.mapping_sectors = Some(plan().shrink.partition_sectors - 16 * SECTORS_PER_MIB);
            assert_eq!(
                next_step(&plan(), &reopened),
                next_step(&plan(), &after(done)),
                "after {done}"
            );
        }
    }

    /// A partition tool starts a partition on a 1 MiB boundary.
    #[test]
    fn new_partitions_are_placed_on_mib_boundaries() {
        let old = Partition {
            start: START + 1,
            ..plan().root
        };
        let with_root = |sectors: u64| {
            SavedPlan::new(
                plan().min_fs_bytes,
                plan().original_fs_bytes,
                plan().original_mapping_sectors,
                old.clone(),
                new_partition("esp", 512),
                NewPartition {
                    id: "new".into(),
                    sectors,
                },
                plan().partitions_before,
            )
        };
        let made = with_root(8192 * SECTORS_PER_MIB).unwrap();
        assert_eq!(made.new_esp.start % SECTORS_PER_MIB, 0);
        assert_eq!(made.new_root.start % SECTORS_PER_MIB, 0);
        // All of the freed space: the ESP starts later, so this cannot fit.
        let freed = old.sectors - plan().shrink.partition_sectors;
        assert!(with_root(freed - 512 * SECTORS_PER_MIB).is_err());
        assert!(with_root(8192 * SECTORS_PER_MIB + 1).is_err());
    }

    #[test]
    fn a_filesystem_that_resize2fs_left_a_little_short_is_accepted() {
        let planned = plan().shrink.fs_mib * MIB;
        // `resize2fs` can drop a short last block group and still succeed.
        for short in [
            4096,
            MIB,
            2 * MIB,
            3 * MIB,
            4 * MIB,
            5 * MIB,
            6 * MIB,
            16 * MIB,
        ] {
            for done in 1..=6 {
                let mut seen = after(done);
                seen.fs_bytes = Some(planned - short);
                assert_eq!(
                    next_step(&plan(), &seen),
                    next_step(&plan(), &after(done)),
                    "{short} bytes short after {done}"
                );
            }
        }
        for done in 1..=6 {
            for size in [planned - 16 * MIB - 4096, planned / 2, planned + 4096] {
                let mut seen = after(done);
                seen.fs_bytes = Some(size);
                assert_refused(&plan(), &seen, &format!("{size} after {done}"));
            }
        }
    }

    /// With a short LUKS header, the shrunk partition has room to spare, so a
    /// filesystem that is only a little too large still fits in it.
    #[test]
    fn a_partition_that_shrank_before_its_filesystem_is_refused() {
        let mapping = 100 * GIB_SECTORS - 4 * SECTORS_PER_MIB;
        for over in [1, 4, 12] {
            let original_fs = (plan().shrink.fs_mib + over) * MIB;
            let close = SavedPlan::new(
                plan().min_fs_bytes,
                original_fs,
                mapping,
                plan().root,
                new_partition("esp", 512),
                new_partition("new", 8192),
                plan().partitions_before,
            )
            .unwrap();
            let mut seen = untouched();
            partition_shrunk(&mut seen);
            seen.fs_bytes = Some(original_fs);
            seen.mapping_sectors = Some(close.shrink.partition_sectors - 4 * SECTORS_PER_MIB);
            assert_refused(&close, &seen, &format!("{over} MiB over"));
        }
    }

    fn other(slot: &mut Option<Option<Partition>>) -> &mut Partition {
        slot.as_mut().unwrap().as_mut().unwrap()
    }

    #[test]
    fn a_plan_that_was_changed_or_cannot_work_is_refused() {
        type Edit = fn(&mut SavedPlan);
        let cases: [(&str, Edit); 22] = [
            ("header over 16 MiB", |p| {
                p.original_mapping_sectors -= 1;
                p.original_fs_bytes -= 512;
            }),
            ("mapping over partition", |p| {
                p.original_mapping_sectors = p.root.sectors + 1
            }),
            ("fs over mapping", |p| p.original_fs_bytes += 512),
            ("root off boundary", |p| p.new_root.start += 1),
            ("esp on old root", |p| p.new_esp.start -= SECTORS_PER_MIB),
            ("root on esp", |p| p.new_root.start -= SECTORS_PER_MIB),
            ("root past the end", |p| {
                p.new_root.start = (p.root.start + p.root.sectors).next_multiple_of(SECTORS_PER_MIB)
            }),
            ("part of a MiB", |p| p.new_root.sectors += 1),
            ("start overflows", |p| p.new_root.start = u64::MAX - 2047),
            ("smaller fs", |p| p.shrink.fs_mib -= 1),
            ("smaller mapping", |p| p.shrink.mapping_sectors -= 1),
            ("smaller partition", |p| p.shrink.partition_sectors -= 1),
            ("no minimum", |p| p.min_fs_bytes = 0),
            ("fs would grow", |p| p.original_fs_bytes = 1024 * MIB),
            ("no room", |p| {
                p.root.sectors = 20 * GIB_SECTORS;
                p.original_mapping_sectors = p.root.sectors - 16 * SECTORS_PER_MIB;
                p.original_fs_bytes = p.original_mapping_sectors * 512;
            }),
            ("small esp", |p| p.new_esp.sectors -= SECTORS_PER_MIB),
            ("small root", |p| p.new_root.sectors -= SECTORS_PER_MIB),
            ("too big", |p| p.new_root.sectors = 90 * GIB_SECTORS),
            ("same id", |p| p.new_root.id = "old".into()),
            ("same id in another case", |p| p.new_root.id = "OLD".into()),
            ("old root not before", |p| p.partitions_before.clear()),
            ("new root before", |p| {
                p.partitions_before.push("NEW".into())
            }),
        ];
        for (name, edit) in cases {
            let mut changed = plan();
            edit(&mut changed);
            assert_refused(&changed, &untouched(), name);
        }
    }

    #[test]
    fn no_action_goes_beyond_the_plan() {
        // Every mix of the boundaries, reachable or not.
        for mix in 0..1u32 << BOUNDARIES.len() {
            let mut seen = untouched();
            for (bit, change) in BOUNDARIES.iter().enumerate() {
                if mix & (1 << bit) != 0 {
                    change(&mut seen);
                }
            }
            if let Step::Next(action) = next_step(&plan(), &seen) {
                assert!(actions().contains(&action), "{mix}: {action:?}");
            }
        }
    }
}
