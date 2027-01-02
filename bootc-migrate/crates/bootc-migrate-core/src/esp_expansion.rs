//! Planner for growing the ESP before a package → composefs migration.
//!
//! ComposeFS with systemd-boot keeps each boot set (`vmlinuz` and
//! `initramfs.img`) on the ESP. A stock 500 MiB ESP that already holds Stage 2,
//! `vendorfw` and the bootloader fits the first boot set but not the one the
//! next `bootc upgrade` adds. This module is pure: it works out whether the
//! ESP is big enough, and the partition math for growing it into an adjacent
//! `/boot`. Nothing here touches a disk.

use serde::Serialize;

const MIB: u64 = 1024 * 1024;
const SECTOR: u64 = 512;
const ALIGN_SECTORS: u64 = MIB / SECTOR;

/// Size of a target boot set when the image is not pulled yet: the kernel and
/// initramfs of an Apple Silicon Aurora image.
pub const ESTIMATED_BOOT_SET_BYTES: u64 = 212 * MIB;

/// Boot sets the ESP must hold: the target one and one for the next update or
/// a rollback.
pub const BOOT_SETS_TO_HOLD: u64 = 2;

/// Space left on `/boot` after a shrink, on top of what it holds.
const BOOT_SHRINK_MARGIN_BYTES: u64 = 64 * MIB;

/// The ESP as the host reports it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct EspUsage {
    pub total_bytes: u64,
    pub used_bytes: u64,
}

impl EspUsage {
    pub fn free_bytes(&self) -> u64 {
        self.total_bytes.saturating_sub(self.used_bytes)
    }
}

/// Where a partition sits on the GPT, in 512-byte sectors.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct PartitionSpan {
    pub start_sector: u64,
    pub sectors: u64,
}

impl PartitionSpan {
    /// The first sector after the partition; `None` when it does not fit in
    /// a `u64`, which no real GPT entry does.
    fn end_sector(&self) -> Option<u64> {
        self.start_sector.checked_add(self.sectors)
    }
}

/// The legacy `/boot` partition. Composefs boots from the ESP, so `/boot` can
/// give up space.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct BootPartition {
    pub span: PartitionSpan,
    pub used_bytes: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct EspLayout {
    pub esp: PartitionSpan,
    /// `None`: there is no separate `/boot` partition.
    pub boot: Option<BootPartition>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub enum EspPlan {
    /// The ESP holds the boot sets as it is.
    Sufficient { free_bytes: u64 },
    /// `/boot` shrinks and moves up; the ESP grows into the space it frees.
    /// The ESP keeps its start sector, so its PARTUUID stays.
    ShrinkBootAndGrow {
        new_esp_sectors: u64,
        new_boot_start_sector: u64,
        new_boot_sectors: u64,
    },
    /// No automatic way to find the space. `grow_bytes` is the least to add.
    OperatorIntervention {
        grow_bytes: u64,
        reason: OperatorReason,
    },
}

/// Why the space cannot be found without the operator.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum OperatorReason {
    LayoutUnknown,
    NoBootPartition,
    BootNotAdjacent,
    BootTooFull,
    /// The GPT entries do not describe a layout that can be computed with.
    InvalidLayout,
}

impl std::fmt::Display for OperatorReason {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::LayoutUnknown => "the partition layout is unknown",
            Self::NoBootPartition => "there is no /boot partition to take space from",
            Self::BootNotAdjacent => "/boot does not directly follow the ESP",
            Self::BootTooFull => "/boot cannot give up enough space",
            Self::InvalidLayout => "the partition table entries are not usable",
        })
    }
}

/// `value` rounded up to a multiple of `to`; `u64::MAX` rather than an
/// overflow.
fn round_up(value: u64, to: u64) -> u64 {
    value.div_ceil(to).saturating_mul(to)
}

/// The ESP size that holds what it holds now plus the boot sets.
pub fn required_total_bytes(used_bytes: u64, boot_set_bytes: u64) -> u64 {
    round_up(
        used_bytes.saturating_add(boot_set_bytes.saturating_mul(BOOT_SETS_TO_HOLD)),
        MIB,
    )
}

/// Bytes the ESP must grow by; 0 when it is big enough.
pub fn grow_bytes(esp: EspUsage, boot_set_bytes: u64) -> u64 {
    required_total_bytes(esp.used_bytes, boot_set_bytes).saturating_sub(esp.total_bytes)
}

/// Plan the ESP growth. With no `layout` only the size is known, so a short
/// ESP needs the operator.
pub fn plan(esp: EspUsage, boot_set_bytes: u64, layout: Option<EspLayout>) -> EspPlan {
    let grow = grow_bytes(esp, boot_set_bytes);
    if grow == 0 {
        return EspPlan::Sufficient {
            free_bytes: esp.free_bytes(),
        };
    }
    let operator = |reason| EspPlan::OperatorIntervention {
        grow_bytes: grow,
        reason,
    };
    let Some(layout) = layout else {
        return operator(OperatorReason::LayoutUnknown);
    };
    let Some(boot) = layout.boot else {
        return operator(OperatorReason::NoBootPartition);
    };
    let (Some(esp_end), Some(boot_end)) = (layout.esp.end_sector(), boot.span.end_sector()) else {
        return operator(OperatorReason::InvalidLayout);
    };
    if boot.span.start_sector != esp_end {
        return operator(OperatorReason::BootNotAdjacent);
    }
    // The ESP ends, and `/boot` starts, on a 1 MiB boundary, whatever the
    // alignment of the entries now. Growing by whole sectors and rounding the
    // new boundary up can only make the ESP larger than asked.
    let grow_sectors = grow.div_ceil(SECTOR);
    let new_boot_start_sector = round_up(esp_end.saturating_add(grow_sectors), ALIGN_SECTORS);
    let keep_boot_sectors = round_up(
        boot.used_bytes.saturating_add(BOOT_SHRINK_MARGIN_BYTES),
        MIB,
    ) / SECTOR;
    // `/boot` keeps its end; what is left after the new start must hold its
    // data plus the margin.
    let new_boot_sectors = boot_end.saturating_sub(new_boot_start_sector);
    if new_boot_start_sector == u64::MAX || new_boot_sectors < keep_boot_sectors {
        return operator(OperatorReason::BootTooFull);
    }
    EspPlan::ShrinkBootAndGrow {
        new_esp_sectors: new_boot_start_sector - layout.esp.start_sector,
        new_boot_start_sector,
        new_boot_sectors,
    }
}

/// The identifiers the Apple Stage 1 and fstab refer to the ESP by.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EspIdentity {
    pub partuuid: String,
    pub volume_uuid: String,
}

/// Check that the ESP kept both identifiers; each difference is one string.
pub fn verify_identity(before: &EspIdentity, after: &EspIdentity) -> Result<(), Vec<String>> {
    let mut problems = Vec::new();
    if !before.partuuid.eq_ignore_ascii_case(&after.partuuid) {
        problems.push(format!(
            "ESP PARTUUID changed from {} to {}",
            before.partuuid, after.partuuid
        ));
    }
    if !before.volume_uuid.eq_ignore_ascii_case(&after.volume_uuid) {
        problems.push(format!(
            "ESP volume UUID changed from {} to {}",
            before.volume_uuid, after.volume_uuid
        ));
    }
    if problems.is_empty() {
        Ok(())
    } else {
        Err(problems)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn esp(total_mib: u64, used_mib: u64) -> EspUsage {
        EspUsage {
            total_bytes: total_mib * MIB,
            used_bytes: used_mib * MIB,
        }
    }

    /// ESP at 1 MiB, 500 MiB long, followed by a 1 GiB `/boot`.
    fn apple_layout(boot_used_mib: u64) -> EspLayout {
        EspLayout {
            esp: PartitionSpan {
                start_sector: ALIGN_SECTORS,
                sectors: 500 * ALIGN_SECTORS,
            },
            boot: Some(BootPartition {
                span: PartitionSpan {
                    start_sector: 501 * ALIGN_SECTORS,
                    sectors: 1024 * ALIGN_SECTORS,
                },
                used_bytes: boot_used_mib * MIB,
            }),
        }
    }

    #[test]
    fn stock_apple_esp_is_too_small_for_two_boot_sets() {
        let e = esp(500, 249);
        assert_eq!(grow_bytes(e, ESTIMATED_BOOT_SET_BYTES), 173 * MIB);
        assert!(matches!(
            plan(e, ESTIMATED_BOOT_SET_BYTES, None),
            EspPlan::OperatorIntervention { grow_bytes, .. } if grow_bytes == 173 * MIB
        ));
    }

    #[test]
    fn roomy_esp_is_sufficient() {
        assert_eq!(
            plan(esp(1270, 249), ESTIMATED_BOOT_SET_BYTES, None),
            EspPlan::Sufficient {
                free_bytes: 1021 * MIB
            }
        );
        // The exact fit.
        assert_eq!(grow_bytes(esp(673, 249), ESTIMATED_BOOT_SET_BYTES), 0);
        assert_eq!(grow_bytes(esp(672, 249), ESTIMATED_BOOT_SET_BYTES), MIB);
    }

    #[test]
    fn growth_rounds_up_to_a_mebibyte() {
        let e = EspUsage {
            total_bytes: 500 * MIB,
            used_bytes: 249 * MIB + 1,
        };
        assert_eq!(grow_bytes(e, ESTIMATED_BOOT_SET_BYTES), 174 * MIB);
    }

    #[test]
    fn boot_shrinks_and_esp_grows_in_place() {
        let layout = apple_layout(100);
        let EspPlan::ShrinkBootAndGrow {
            new_esp_sectors,
            new_boot_start_sector,
            new_boot_sectors,
        } = plan(esp(500, 249), ESTIMATED_BOOT_SET_BYTES, Some(layout))
        else {
            panic!("expected a shrink and grow plan");
        };
        assert_eq!(new_esp_sectors, 673 * ALIGN_SECTORS);
        // The ESP starts where it did, so its PARTUUID and start stay.
        assert_eq!(new_boot_start_sector, 674 * ALIGN_SECTORS);
        // /boot keeps its end and all of its data.
        let boot = layout.boot.unwrap().span;
        assert_eq!(
            new_boot_start_sector + new_boot_sectors,
            boot.end_sector().unwrap()
        );
        assert!(new_boot_sectors * SECTOR >= 100 * MIB);
        assert_eq!(new_boot_start_sector % ALIGN_SECTORS, 0);
    }

    #[test]
    fn operator_is_needed_when_space_cannot_be_found() {
        let e = esp(500, 249);
        let mut no_boot = apple_layout(100);
        no_boot.boot = None;
        let mut gap = apple_layout(100);
        gap.boot.as_mut().unwrap().span.start_sector += ALIGN_SECTORS;
        for (layout, why) in [
            (Some(no_boot), OperatorReason::NoBootPartition),
            (Some(gap), OperatorReason::BootNotAdjacent),
            (Some(apple_layout(900)), OperatorReason::BootTooFull),
            (None, OperatorReason::LayoutUnknown),
        ] {
            match plan(e, ESTIMATED_BOOT_SET_BYTES, layout) {
                EspPlan::OperatorIntervention { reason, .. } => assert_eq!(reason, why),
                other => panic!("expected operator intervention, got {other:?}"),
            }
        }
    }

    #[test]
    fn unaligned_esp_start_aligns_boot_up() {
        // A valid GPT entry: the ESP starts at sector 40 and /boot follows it.
        let mut layout = apple_layout(100);
        layout.esp.start_sector = 40;
        layout.esp.sectors = 500 * ALIGN_SECTORS;
        layout.boot.as_mut().unwrap().span.start_sector = 40 + 500 * ALIGN_SECTORS;
        let boot_end = layout.boot.unwrap().span.end_sector().unwrap();
        let EspPlan::ShrinkBootAndGrow {
            new_esp_sectors,
            new_boot_start_sector,
            new_boot_sectors,
        } = plan(esp(500, 249), ESTIMATED_BOOT_SET_BYTES, Some(layout))
        else {
            panic!("expected a shrink and grow plan");
        };
        assert_eq!(new_boot_start_sector % ALIGN_SECTORS, 0);
        // The ESP still starts at sector 40 and ends where /boot now starts.
        assert_eq!(40 + new_esp_sectors, new_boot_start_sector);
        assert!(new_esp_sectors * SECTOR >= 673 * MIB);
        assert_eq!(new_boot_start_sector + new_boot_sectors, boot_end);
    }

    #[test]
    fn alignment_is_counted_in_what_boot_keeps() {
        // ESP at sector 40 ends 512 bytes past a mebibyte boundary, so the
        // grown ESP ends one mebibyte further on than the bare sum.
        let unaligned = |boot_sectors| {
            let mut layout = apple_layout(100);
            layout.esp.start_sector = 40;
            layout.boot.as_mut().unwrap().span.start_sector = 40 + 500 * ALIGN_SECTORS;
            layout.boot.as_mut().unwrap().span.sectors = boot_sectors;
            plan(esp(500, 249), ESTIMATED_BOOT_SET_BYTES, Some(layout))
        };
        // 100 MiB of data and the 64 MiB margin, 173 MiB of growth, and the
        // sectors the alignment takes, less one.
        let keep_and_grow = (164 + 173) * ALIGN_SECTORS;
        assert_eq!(
            unaligned(keep_and_grow + ALIGN_SECTORS - 41),
            EspPlan::OperatorIntervention {
                grow_bytes: 173 * MIB,
                reason: OperatorReason::BootTooFull
            }
        );
        assert!(matches!(
            unaligned(keep_and_grow + ALIGN_SECTORS - 40),
            EspPlan::ShrinkBootAndGrow { .. }
        ));
    }

    #[test]
    fn extreme_values_do_not_overflow() {
        let e = esp(500, 249);
        let mut huge_used = apple_layout(100);
        huge_used.boot.as_mut().unwrap().used_bytes = u64::MAX - 10;
        let mut far_end = apple_layout(100);
        far_end.esp.start_sector = u64::MAX - 10;
        far_end.boot.as_mut().unwrap().span.start_sector = u64::MAX;
        let mut huge_esp = apple_layout(100);
        huge_esp.esp.sectors = u64::MAX - ALIGN_SECTORS;
        huge_esp.boot.as_mut().unwrap().span.start_sector = huge_esp.esp.end_sector().unwrap();
        for (layout, why) in [
            (huge_used, OperatorReason::BootTooFull),
            (far_end, OperatorReason::InvalidLayout),
            (huge_esp, OperatorReason::InvalidLayout),
        ] {
            match plan(e, ESTIMATED_BOOT_SET_BYTES, Some(layout)) {
                EspPlan::OperatorIntervention { reason, .. } => assert_eq!(reason, why),
                other => panic!("expected operator intervention, got {other:?}"),
            }
        }
        let full = EspUsage {
            total_bytes: 500 * MIB,
            used_bytes: u64::MAX,
        };
        assert!(matches!(
            plan(full, u64::MAX, None),
            EspPlan::OperatorIntervention { .. }
        ));
    }

    #[test]
    fn identity_must_survive_the_resize() {
        let before = EspIdentity {
            partuuid: "ABCDEF01-02".into(),
            volume_uuid: "5E2E-13B8".into(),
        };
        let same = EspIdentity {
            partuuid: "abcdef01-02".into(),
            volume_uuid: "5e2e-13b8".into(),
        };
        assert_eq!(verify_identity(&before, &same), Ok(()));
        let moved = EspIdentity {
            partuuid: "other".into(),
            volume_uuid: "0000-0000".into(),
        };
        assert_eq!(verify_identity(&before, &moved).unwrap_err().len(), 2);
    }
}
