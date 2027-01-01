//! Where to continue the set-up step of the move beside the old system (#889,
//! step 3 of docs/side-by-side.md) after a stop between two of its actions.
//!
//! [`next_step`] is pure: it runs no command and writes nothing. Nothing calls
//! it yet. It does not cover a power loss inside `resize2fs` or inside a
//! partition table write.

use serde::{Deserialize, Serialize};

use crate::side_by_side::{
    HEADROOM_MIB, LUKS_HEADER_MIB, MIB, NEW_ESP_MIB, NEW_ROOT_MIN_MIB, SECTORS_PER_MIB, ShrinkPlan,
    check_room, shrink_plan,
};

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
    pub shrink: ShrinkPlan,
    /// The old root partition before the move.
    pub root: Partition,
    pub new_esp: NewPartition,
    pub new_root: NewPartition,
}

/// What is on the computer now. `None` is a fact that could not be read.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Observed {
    pub root: Option<Partition>,
    pub fs_bytes: Option<u64>,
    /// A forced, read-only `e2fsck` found nothing.
    pub fs_clean: Option<bool>,
    /// The size of the LUKS mapping that is open now. It is not kept on the
    /// disk: a mapping that is opened again fills its partition.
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
    AddEsp(NewPartition),
    AddRoot(NewPartition),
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

impl SavedPlan {
    /// The plan for a computer that nothing has changed yet.
    pub fn new(
        min_fs_bytes: u64,
        original_fs_bytes: u64,
        root: Partition,
        new_esp: NewPartition,
        new_root: NewPartition,
    ) -> Result<Self, String> {
        let shrink = shrink_plan(min_fs_bytes, HEADROOM_MIB)
            .ok_or("the smallest filesystem size is not usable")?;
        let plan = Self {
            min_fs_bytes,
            original_fs_bytes,
            shrink,
            root,
            new_esp,
            new_root,
        };
        plan.check()?;
        Ok(plan)
    }

    /// A saved plan is read from a file, so it is checked before each use.
    fn check(&self) -> Result<(), String> {
        let refuse = |ok: bool, why: &str| ok.then_some(()).ok_or_else(|| why.to_string());
        refuse(
            shrink_plan(self.min_fs_bytes, HEADROOM_MIB) == Some(self.shrink),
            "the saved sizes do not follow from the smallest filesystem size",
        )?;
        // `shrink_plan` checked these products for overflow, or they are smaller.
        refuse(
            self.shrink.fs_mib.checked_mul(MIB).is_some_and(|planned| {
                planned < self.original_fs_bytes
                    && self.original_fs_bytes / 512 <= self.root.sectors
            }),
            "the filesystem cannot shrink to the planned size",
        )?;
        refuse(
            self.root.start.checked_add(self.root.sectors).is_some()
                && check_room(self.root.sectors, self.shrink.partition_sectors),
            "shrinking the root does not free enough room",
        )?;
        let freed = self.root.sectors - self.shrink.partition_sectors;
        refuse(
            self.new_esp.sectors >= NEW_ESP_MIB * SECTORS_PER_MIB
                && self.new_root.sectors >= NEW_ROOT_MIN_MIB * SECTORS_PER_MIB
                && self
                    .new_esp
                    .sectors
                    .checked_add(self.new_root.sectors)
                    .is_some_and(|both| both <= freed),
            "the new partitions are too small or do not fit in the freed space",
        )?;
        let [old, esp, new] = [&self.root.id, &self.new_esp.id, &self.new_root.id];
        refuse(
            ![old, esp, new].iter().any(|id| id.is_empty())
                && old != esp
                && old != new
                && esp != new,
            "the partitions do not each have their own identity",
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
    if root.id != plan.root.id || root.start != plan.root.start {
        return Err("the old root partition is not the one in the plan".into());
    }
    let planned_fs = plan.shrink.fs_mib * MIB;
    let shrunk = root.sectors != plan.root.sectors;
    // The original partition can have a LUKS header under 16 MiB.
    let needed = fs_bytes.checked_add(LUKS_HEADER_MIB * MIB);
    if shrunk && needed.is_none_or(|needed| root.sectors < needed.div_ceil(512)) {
        return Err("the old root partition is too small for its filesystem".into());
    }
    if shrunk && root.sectors != plan.shrink.partition_sectors {
        return Err("the old root partition has a size that is not in the plan".into());
    }
    if fs_bytes != plan.original_fs_bytes && fs_bytes != planned_fs {
        return Err("the old filesystem has a size that is not in the plan".into());
    }

    if !shrunk {
        if esp.is_some() || new_root.is_some() || installed {
            return Err("the move went past the shrink, but the old root is not shrunk".into());
        }
        return Ok(Some(if fs_bytes != planned_fs {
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

    // A new partition lies wholly in the space that the shrink freed.
    let freed = root.start + root.sectors..plan.root.start + plan.root.sectors;
    let as_planned = |seen: &Partition, new: &NewPartition| {
        seen.id == new.id
            && seen.sectors == new.sectors
            && seen.start >= freed.start
            && seen
                .start
                .checked_add(seen.sectors)
                .is_some_and(|end| end <= freed.end)
    };
    if !esp.as_ref().is_none_or(|p| as_planned(p, &plan.new_esp))
        || !new_root
            .as_ref()
            .is_none_or(|p| as_planned(p, &plan.new_root))
    {
        return Err("a new partition is not the one in the plan".into());
    }
    if let (Some(a), Some(b)) = (esp, new_root)
        && a.start < b.start + b.sectors
        && b.start < a.start + a.sectors
    {
        return Err("the new partitions overlap".into());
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
            Partition {
                id: "old".into(),
                start: START,
                sectors: 100 * GIB_SECTORS,
            },
            new_partition("esp", 512),
            new_partition("new", 8192),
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

    fn added(new: NewPartition, after_mib: u64) -> Option<Option<Partition>> {
        Some(Some(Partition {
            id: new.id,
            start: START + plan().shrink.partition_sectors + after_mib * SECTORS_PER_MIB,
            sectors: new.sectors,
        }))
    }

    fn esp_added(o: &mut Observed) {
        o.new_esp = added(plan().new_esp, 0);
    }

    fn root_added(o: &mut Observed) {
        o.new_root = added(plan().new_root, 512);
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

    fn other(slot: &mut Option<Option<Partition>>) -> &mut Partition {
        slot.as_mut().unwrap().as_mut().unwrap()
    }

    #[test]
    fn a_plan_that_was_changed_or_cannot_work_is_refused() {
        type Edit = fn(&mut SavedPlan);
        let cases: [(&str, Edit); 10] = [
            ("smaller fs", |p| p.shrink.fs_mib -= 1),
            ("smaller mapping", |p| p.shrink.mapping_sectors -= 1),
            ("smaller partition", |p| p.shrink.partition_sectors -= 1),
            ("no minimum", |p| p.min_fs_bytes = 0),
            ("fs would grow", |p| p.original_fs_bytes = 1024 * MIB),
            ("no room", |p| p.root.sectors = 20 * GIB_SECTORS),
            ("small esp", |p| p.new_esp.sectors -= 1),
            ("small root", |p| p.new_root.sectors -= 1),
            ("too big", |p| p.new_root.sectors = 90 * GIB_SECTORS),
            ("same id", |p| p.new_root.id = "old".into()),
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
