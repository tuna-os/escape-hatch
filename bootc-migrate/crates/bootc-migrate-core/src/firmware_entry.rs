//! The firmware boot entry of a package-host move (#975).
//!
//! The target's shim often lives at the same path as the old system's
//! (`\EFI\fedora\shimx64.efi`), so an old "Fedora" entry starts the new
//! system but keeps the old name. The move makes sure an entry carries the
//! target's os-release `NAME` and starts it first. The old entry keeps its
//! id, so `undo` can restore the saved `BootOrder`; `commit` removes it.

use std::fs;
use std::path::Path;

use anyhow::{Context, Result};

use crate::boot_audit::{BootEntry, parse_efibootmgr_entries};
use crate::boot_cleanup::live::newly_created_id;
use crate::migration::rollback;

/// Runs `efibootmgr` with the given arguments and returns its stdout.
pub(crate) type Efibootmgr<'a> = dyn FnMut(&[&str]) -> Result<String> + 'a;

/// What the target's firmware entry has to look like.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct TargetEntry {
    /// The target's os-release `NAME`.
    pub label: String,
    /// The firmware loader path of its shim: `\EFI\fedora\shimx64.efi`.
    pub loader: String,
    /// The ESP's partition GUID, when it could be read.
    pub partition: Option<String>,
    /// The ESP's disk and partition number, for `--create`.
    pub disk_part: Option<(String, String)>,
}

/// One entry with the partition its device path names.
struct Located {
    entry: BootEntry,
    partition: Option<String>,
}

fn located_entries(nvram: &str) -> Vec<Located> {
    nvram
        .lines()
        .flat_map(|line| {
            let partition = line
                .split_once(",GPT,")
                .and_then(|(_, rest)| rest.split_once(','))
                .map(|(guid, _)| guid.to_string());
            parse_efibootmgr_entries(line)
                .into_iter()
                .map(move |entry| Located {
                    entry,
                    partition: partition.clone(),
                })
        })
        .collect()
}

/// Whether two partition GUIDs can be the same one. An unknown side matches.
fn same_partition(a: Option<&str>, b: Option<&str>) -> bool {
    a.zip(b).is_none_or(|(a, b)| a.eq_ignore_ascii_case(b))
}

fn loads(entry: &BootEntry, loader: &str) -> bool {
    entry
        .loader_path
        .as_deref()
        .is_some_and(|path| path.eq_ignore_ascii_case(loader))
}

fn named_entry(nvram: &str, target: &TargetEntry) -> Option<String> {
    located_entries(nvram)
        .into_iter()
        .find(|found| {
            found.entry.label == target.label
                && loads(&found.entry, &target.loader)
                && same_partition(found.partition.as_deref(), target.partition.as_deref())
        })
        .map(|found| found.entry.id)
}

fn create_named_entry(
    efibootmgr: &mut Efibootmgr<'_>,
    before: &str,
    target: &TargetEntry,
) -> Result<String> {
    let (disk, part) = target
        .disk_part
        .as_ref()
        .context("the ESP's disk and partition number are unknown")?;
    efibootmgr(&[
        "--create",
        "--disk",
        disk,
        "--part",
        part,
        "--loader",
        &target.loader,
        "--label",
        &target.label,
    ])?;
    newly_created_id(
        &parse_efibootmgr_entries(before),
        &parse_efibootmgr_entries(&efibootmgr(&["-v"])?),
    )
    .context("the new firmware entry is not listed")
}

/// Put the target's entry first in `BootOrder`, keeping every other entry
/// behind it, and create it when the firmware has none. Returns the entry
/// id. Without a `target`, or when the entry cannot be created, the first
/// shim/GRUB entry is used, so the new system still starts. `None` means
/// there is no such entry either.
pub(crate) fn put_target_first(
    efibootmgr: &mut Efibootmgr<'_>,
    target: Option<&TargetEntry>,
) -> Result<Option<String>> {
    let before = efibootmgr(&["-v"])?;
    let named = target.and_then(|target| {
        named_entry(&before, target).or_else(|| {
            create_named_entry(efibootmgr, &before, target)
                .inspect_err(|e| {
                    eprintln!(
                        "Warning: could not make a firmware entry named {:?}: {e:#}",
                        target.label
                    );
                })
                .ok()
        })
    });
    // Read again: `--create` changes BootOrder.
    let txt = efibootmgr(&["-v"])?;
    let Some(id) = named.or_else(|| rollback::parse_ostree_boot_entry_id(&txt)) else {
        return Ok(None);
    };
    let order = rollback::parse_boot_order(&txt).unwrap_or_default();
    efibootmgr(&["--bootorder", &rollback::build_new_boot_order(&order, &id)])?;
    Ok(Some(id))
}

/// The old system's shim entries that `commit` removes. Such an entry was in
/// the firmware before the move (`saved`), has another name than the target,
/// and loads the same file from the same partition as the entry named
/// `name`. Without that named entry there is none. The entry that started
/// this system is never one.
pub(crate) fn old_system_entries(
    nvram: &str,
    name: &str,
    partition: Option<&str>,
    saved: &[BootEntry],
) -> Vec<BootEntry> {
    let current = rollback::parse_boot_current(nvram);
    let (named, others): (Vec<_>, Vec<_>) = located_entries(nvram)
        .into_iter()
        .partition(|found| found.entry.label == name);
    others
        .into_iter()
        .filter(|old| {
            let Some(loader) = old.entry.loader_path.as_deref() else {
                return false;
            };
            loader.to_ascii_lowercase().contains("\\shim")
                && current.as_deref() != Some(old.entry.id.as_str())
                && saved
                    .iter()
                    .any(|s| s.label == old.entry.label && loads(s, loader))
                && named.iter().any(|new| {
                    loads(&new.entry, loader)
                        && old.partition == new.partition
                        && same_partition(new.partition.as_deref(), partition)
                })
        })
        .map(|found| found.entry)
        .collect()
}

const SHIM_NAMES: [&str; 2] = ["shimx64.efi", "shimaa64.efi"];

/// The vendor directories below `efi_dir` that hold a shim.
fn shim_vendors(efi_dir: &Path) -> Vec<(String, &'static str)> {
    let Ok(dirs) = fs::read_dir(efi_dir) else {
        return Vec::new();
    };
    let mut found: Vec<(String, &'static str)> = dirs
        .flatten()
        .filter_map(|dir| {
            let vendor = dir.file_name().into_string().ok()?;
            if vendor.eq_ignore_ascii_case("BOOT") {
                return None;
            }
            let shim = SHIM_NAMES
                .into_iter()
                .find(|shim| dir.path().join(shim).is_file())?;
            Some((vendor, shim))
        })
        .collect();
    found.sort();
    found
}

/// The firmware path of the target's shim on the ESP mounted at `esp`: the
/// vendor directory that the image at `deploy_root` ships for bootupd. When
/// the image does not say, the only one on the ESP.
pub(crate) fn target_shim_loader(deploy_root: &Path, esp: &Path) -> Option<String> {
    let mut payloads = vec![deploy_root.join("usr/lib/bootupd/updates/EFI")];
    if let Ok(versions) = fs::read_dir(deploy_root.join("usr/lib/efi/shim")) {
        payloads.extend(versions.flatten().map(|v| v.path().join("EFI")));
    }
    let shipped: Vec<String> = payloads
        .iter()
        .flat_map(|dir| shim_vendors(dir))
        .map(|(vendor, _)| vendor)
        .collect();
    let mut on_esp = shim_vendors(&esp.join("EFI"));
    if !shipped.is_empty() {
        on_esp.retain(|(vendor, _)| shipped.iter().any(|s| s.eq_ignore_ascii_case(vendor)));
    }
    match on_esp.as_slice() {
        [(vendor, shim)] => Some(format!("\\EFI\\{vendor}\\{shim}")),
        _ => None,
    }
}

/// The partition GUID of the filesystem that holds `path`.
pub(crate) fn partition_guid(path: &Path) -> Option<String> {
    let out = std::process::Command::new("findmnt")
        .args(["-n", "-o", "PARTUUID", "-T"])
        .arg(path)
        .output()
        .ok()?;
    let guid = String::from_utf8_lossy(&out.stdout).trim().to_string();
    (out.status.success() && !guid.is_empty()).then_some(guid)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ESP: &str = "1111-aaaa";
    const SHIM: &str = r"\EFI\fedora\shimx64.efi";

    fn line(id: &str, label: &str, partition: &str) -> String {
        format!("Boot{id}* {label}\tHD(1,GPT,{partition},0x800,0x100000)/File({SHIM})")
    }

    /// NVRAM that applies `--create` and `--bootorder` the way efibootmgr does.
    struct Firmware {
        current: String,
        order: Vec<String>,
        entries: Vec<String>,
        creates: usize,
    }

    impl Firmware {
        fn new(order: &str, entries: &[(&str, &str)]) -> Self {
            Self {
                current: order.split(',').next().unwrap().into(),
                order: order.split(',').map(str::to_string).collect(),
                entries: entries.iter().map(|(i, l)| line(i, l, ESP)).collect(),
                creates: 0,
            }
        }

        fn show(&self) -> String {
            format!(
                "BootCurrent: {}\nBootOrder: {}\n{}\n",
                self.current,
                self.order.join(","),
                self.entries.join("\n")
            )
        }

        fn run(&mut self, args: &[&str]) -> Result<String> {
            match args {
                ["--create", .., "--label", label] => {
                    self.creates += 1;
                    let id = format!("00A{}", self.creates);
                    self.entries.push(line(&id, label, ESP));
                    self.order.insert(0, id);
                }
                ["--bootorder", order] => {
                    self.order = order.split(',').map(str::to_string).collect();
                }
                ["-v"] => {}
                other => panic!("unexpected efibootmgr {other:?}"),
            }
            Ok(self.show())
        }

        fn put(&mut self) -> Option<String> {
            let target = target();
            put_target_first(&mut |a| self.run(a), Some(&target)).unwrap()
        }
    }

    fn target() -> TargetEntry {
        TargetEntry {
            label: "Bonito".into(),
            loader: SHIM.into(),
            partition: Some(ESP.into()),
            disk_part: Some(("/dev/vda".into(), "1".into())),
        }
    }

    #[test]
    fn an_old_fedora_entry_gets_a_named_one_in_front_of_it() {
        let mut fw = Firmware::new("0001,0002", &[("0001", "Fedora"), ("0002", "UiApp")]);
        assert_eq!(fw.put().as_deref(), Some("00A1"));
        assert_eq!(fw.order, ["00A1", "0001", "0002"]);
        assert!(fw.show().contains("Boot0001* Fedora"));
    }

    #[test]
    fn an_existing_named_entry_is_used_and_not_duplicated() {
        let mut fw = Firmware::new("0001,0008", &[("0001", "Fedora"), ("0008", "Bonito")]);
        assert_eq!(fw.put().as_deref(), Some("0008"));
        assert_eq!(fw.order, ["0008", "0001"]);
        assert_eq!(fw.creates, 0);
    }

    #[test]
    fn a_resumed_run_adds_no_second_entry() {
        let mut fw = Firmware::new("0001", &[("0001", "Fedora")]);
        let first = fw.put();
        assert_eq!(fw.put(), first);
        assert_eq!(fw.creates, 1);
    }

    #[test]
    fn a_named_entry_on_another_disk_does_not_count() {
        let mut fw = Firmware::new("0001", &[("0001", "Fedora")]);
        fw.entries.push(line("0005", "Bonito", "2222-bbbb"));
        assert_eq!(fw.put().as_deref(), Some("00A1"));
    }

    #[test]
    fn a_firmware_that_refuses_the_new_entry_still_boots_shim() {
        let mut fw = Firmware::new("0002,0001", &[("0001", "Fedora"), ("0002", "UiApp")]);
        let target = target();
        let id = put_target_first(
            &mut |a| {
                anyhow::ensure!(a[0] != "--create", "NVRAM full");
                fw.run(a)
            },
            Some(&target),
        )
        .unwrap();
        assert_eq!(id.as_deref(), Some("0001"));
    }

    fn saved() -> Vec<BootEntry> {
        parse_efibootmgr_entries(&line("0001", "Fedora", ESP))
    }

    fn removed(fw: &Firmware) -> Vec<String> {
        old_system_entries(&fw.show(), "Bonito", Some(ESP), &saved())
            .into_iter()
            .map(|e| e.id)
            .collect()
    }

    #[test]
    fn commit_removes_the_old_entry_next_to_the_named_one() {
        let mut fw = Firmware::new("0008,0001", &[("0001", "Fedora"), ("0008", "Bonito")]);
        // Another system's entry for the same loader on another disk stays.
        fw.entries.push(line("0003", "Fedora", "2222-bbbb"));
        // An entry that was not there before the move stays.
        fw.entries.push(line("0004", "Mine", ESP));
        assert_eq!(removed(&fw), ["0001"]);
    }

    #[test]
    fn commit_keeps_the_old_entry_without_a_named_one_or_when_booted() {
        let fw = Firmware::new("0001", &[("0001", "Fedora")]);
        assert!(removed(&fw).is_empty());
        let fw = Firmware::new("0001,0008", &[("0001", "Fedora"), ("0008", "Bonito")]);
        assert!(removed(&fw).is_empty(), "BootCurrent must stay");
    }

    #[test]
    fn after_commit_there_is_nothing_left_to_remove() {
        let fw = Firmware::new("0008", &[("0008", "Bonito")]);
        assert!(removed(&fw).is_empty());
    }

    #[test]
    fn the_shim_is_the_one_the_target_image_ships() {
        let tmp = tempfile::tempdir().unwrap();
        let (root, esp) = (tmp.path().join("root"), tmp.path().join("esp"));
        for file in [
            root.join("usr/lib/efi/shim/15.8-3/EFI/fedora/shimx64.efi"),
            esp.join("EFI/BOOT/shimx64.efi"),
            esp.join("EFI/ubuntu/shimx64.efi"),
            esp.join("EFI/fedora/shimx64.efi"),
        ] {
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(file, "shim").unwrap();
        }
        assert_eq!(target_shim_loader(&root, &esp).as_deref(), Some(SHIM));
        // bootupd's older payload layout.
        fs::remove_dir_all(root.join("usr/lib/efi")).unwrap();
        let updates = root.join("usr/lib/bootupd/updates/EFI/fedora");
        fs::create_dir_all(&updates).unwrap();
        fs::write(updates.join("shimx64.efi"), "shim").unwrap();
        assert_eq!(target_shim_loader(&root, &esp).as_deref(), Some(SHIM));
        // No payload to read and two vendors on the ESP: do not guess.
        fs::remove_dir_all(root.join("usr")).unwrap();
        assert_eq!(target_shim_loader(&root, &esp), None);
        fs::remove_dir_all(esp.join("EFI/ubuntu")).unwrap();
        assert_eq!(target_shim_loader(&root, &esp).as_deref(), Some(SHIM));
    }
}
