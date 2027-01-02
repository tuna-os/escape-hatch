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

/// Where a partition sits on the GPT, in 512-byte sectors.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct PartitionSpan {
    pub start_sector: u64,
    pub sectors: u64,
}

impl PartitionSpan {
    fn end_sector(&self) -> u64 {
        self.start_sector + self.sectors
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
    OperatorIntervention { grow_bytes: u64, reason: String },
}

fn round_up(value: u64, to: u64) -> u64 {
    value.div_ceil(to) * to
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
            free_bytes: esp.total_bytes.saturating_sub(esp.used_bytes),
        };
    }
    let operator = |reason: &str| EspPlan::OperatorIntervention {
        grow_bytes: grow,
        reason: reason.to_string(),
    };
    let Some(layout) = layout else {
        return operator("the partition layout is unknown");
    };
    let Some(boot) = layout.boot else {
        return operator("there is no /boot partition to take space from");
    };
    if boot.span.start_sector != layout.esp.end_sector() {
        return operator("/boot does not directly follow the ESP");
    }
    let keep_boot = round_up(boot.used_bytes + BOOT_SHRINK_MARGIN_BYTES, MIB);
    let keep_boot_sectors = keep_boot / SECTOR;
    let grow_sectors = grow / SECTOR;
    if boot.span.sectors < keep_boot_sectors + grow_sectors {
        return operator("/boot cannot give up enough space");
    }
    let new_esp_sectors = layout.esp.sectors + grow_sectors;
    let new_boot_start_sector = layout.esp.start_sector + new_esp_sectors;
    let new_boot_sectors = boot.span.end_sector() - new_boot_start_sector;
    debug_assert_eq!(new_boot_start_sector % ALIGN_SECTORS, 0);
    EspPlan::ShrinkBootAndGrow {
        new_esp_sectors,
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
        assert_eq!(new_boot_start_sector + new_boot_sectors, boot.end_sector());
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
            (no_boot, "no /boot partition"),
            (gap, "directly follow"),
            (apple_layout(900), "cannot give up"),
        ] {
            match plan(e, ESTIMATED_BOOT_SET_BYTES, Some(layout)) {
                EspPlan::OperatorIntervention { reason, .. } => {
                    assert!(reason.contains(why), "{reason}");
                }
                other => panic!("expected operator intervention, got {other:?}"),
            }
        }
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
