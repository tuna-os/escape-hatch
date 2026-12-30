//! The firmware boot entry of a package host that switched (#975).
//!
//! The target must start through an entry labelled with its os-release
//! `NAME`. An entry that the old system made (Fedora Cloud's "Fedora") can
//! load the very same shim, so the loader path alone does not identify it.
//! The old entry stays until `commit`, so that `undo` can restore the saved
//! `BootOrder`.

use std::fs;
use std::path::Path;

use anyhow::{Context, Result, bail};

use crate::boot_audit::{BootEntry, parse_efibootmgr_entries};
use crate::migration::rollback;

/// The entry the target should start from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Wanted {
    /// The target's os-release `NAME`.
    pub name: String,
    /// Its shim on the ESP, as `\EFI\<vendor>\shimx64.efi`.
    pub loader: String,
    /// The ESP's partition GUID: an entry on another disk is not the target's.
    pub partuuid: String,
}

/// The os-release `NAME` of the system at `root`.
pub fn system_name(root: &Path) -> Option<String> {
    ["usr/lib/os-release", "etc/os-release"]
        .iter()
        .filter_map(|p| fs::read_to_string(root.join(p)).ok())
        .find_map(|text| os_release_name(&text))
}

/// What the deployment at `deploy_root` wants the firmware to start: its
/// `NAME` and the shim it ships that is on the ESP. `None` when one of these
/// or the ESP's partition GUID is missing.
pub fn wanted(deploy_root: &Path, esp: &Path, partuuid: Option<String>) -> Option<Wanted> {
    let partuuid = partuuid?;
    let name = system_name(deploy_root)?;
    let shim = if cfg!(target_arch = "aarch64") {
        "shimaa64.efi"
    } else {
        "shimx64.efi"
    };
    // bootupd's payload, in its older and newer layouts.
    let mut payloads = vec![deploy_root.join("usr/lib/bootupd/updates")];
    if let Ok(versions) = fs::read_dir(deploy_root.join("usr/lib/efi/shim")) {
        payloads.extend(versions.flatten().map(|v| v.path()));
    }
    let mut vendors: Vec<String> = payloads
        .iter()
        .filter_map(|dir| fs::read_dir(dir.join("EFI")).ok().map(|d| (dir, d)))
        .flat_map(|(dir, entries)| {
            entries.flatten().filter_map(move |e| {
                let vendor = e.file_name().into_string().ok()?;
                dir.join("EFI")
                    .join(&vendor)
                    .join(shim)
                    .is_file()
                    .then_some(vendor)
            })
        })
        .filter(|v| !v.eq_ignore_ascii_case("BOOT") && esp.join("EFI").join(v).join(shim).is_file())
        .collect();
    vendors.sort();
    Some(Wanted {
        name,
        loader: format!("\\EFI\\{}\\{shim}", vendors.first()?),
        partuuid,
    })
}

fn os_release_name(text: &str) -> Option<String> {
    text.lines()
        .find_map(|line| line.trim().strip_prefix("NAME="))
        .map(|v| v.trim_matches(['"', '\'']).to_string())
        .filter(|v| !v.is_empty())
}

/// The partition node (`HD(...)`) of entry `id`, lower-cased. Firmware may
/// print the full device path, with the controller's nodes in front.
fn partition_node(nvram: &str, id: &str) -> Option<String> {
    let prefix = format!("Boot{id}");
    let line = nvram.lines().find(|l| l.starts_with(&prefix))?;
    let (_, path) = line.split_once('\t')?;
    path.split('/')
        .map(str::to_ascii_lowercase)
        .find(|node| node.starts_with("hd("))
}

fn on_partition(nvram: &str, id: &str, partuuid: &str) -> bool {
    partition_node(nvram, id).is_some_and(|node| node.contains(&partuuid.to_ascii_lowercase()))
}

fn loads(entry: &BootEntry, loader: &str) -> bool {
    entry
        .loader_path
        .as_deref()
        .is_some_and(|p| p.eq_ignore_ascii_case(loader))
}

fn named_entry(nvram: &str, wanted: &Wanted) -> Option<String> {
    parse_efibootmgr_entries(nvram)
        .into_iter()
        .find(|e| {
            e.active
                && e.label == wanted.name
                && loads(e, &wanted.loader)
                && on_partition(nvram, &e.id, &wanted.partuuid)
        })
        .map(|e| e.id)
}

/// Make sure an entry named after the target exists and is first in
/// `BootOrder`, and return its id. `read` gives `efibootmgr -v` output,
/// `create` adds the entry and `order` writes `BootOrder`.
pub fn start_named_entry(
    wanted: &Wanted,
    read: &mut dyn FnMut() -> Result<String>,
    create: &mut dyn FnMut(&Wanted) -> Result<()>,
    order: &mut dyn FnMut(&str) -> Result<()>,
) -> Result<String> {
    let mut text = read()?;
    if named_entry(&text, wanted).is_none() {
        create(wanted)?;
        text = read()?;
    }
    let id = named_entry(&text, wanted)
        .with_context(|| format!("no firmware entry named '{}' appeared", wanted.name))?;
    let current = rollback::parse_boot_order(&text).unwrap_or_default();
    order(&rollback::build_new_boot_order(&current, &id))?;
    Ok(id)
}

/// A firmware entry of the old system.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OldEntry {
    pub id: String,
    pub label: String,
}

/// What `commit` does to the firmware.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Removal {
    /// The target's named entry, which stays.
    pub keep: String,
    /// The old system's shim/GRUB entries. Never empty.
    pub remove: Vec<OldEntry>,
}

/// The old system's entries to delete, or why the firmware stays as it is.
/// `before` is `efibootmgr -v` from before the install, `now` from the running
/// target and `esp` the partition GUID of the running system's ESP.
///
/// Nothing is deleted unless an entry named after the target is on that ESP.
/// An old entry was there before the install, is unchanged, is on the same
/// ESP, loads shim or GRUB, and either loads the named entry's shim or one in
/// the old system's own vendor directory. Some systems use a directory that
/// their `ID` does not give (Linux Mint uses `ubuntu`): when no entry was in
/// that directory, the entry the old system started from counts too.
pub fn old_entries(
    before: &str,
    now: &str,
    source_id: &str,
    name: &str,
    esp: Option<&str>,
) -> Result<Removal, String> {
    let esp = esp.ok_or("the running system's EFI system partition cannot be identified")?;
    let current = parse_efibootmgr_entries(now);
    let named: Vec<&BootEntry> = current
        .iter()
        .filter(|e| {
            e.active
                && e.label == name
                && e.loader_path.as_deref().is_some_and(is_shim_or_grub)
                && on_partition(now, &e.id, esp)
        })
        .collect();
    // Of several, the one that started this system, else the firmware's first.
    let order = rollback::parse_boot_order(now).unwrap_or_default();
    let keep = rollback::parse_boot_current(now)
        .iter()
        .map(String::as_str)
        .chain(order.split(','))
        .find_map(|id| named.iter().find(|e| e.id == id.trim()))
        .or(named.first())
        .ok_or_else(|| format!("no firmware entry on this system's disk is named '{name}'"))?;

    let vendor = match source_id {
        "rhel" => "redhat",
        id => id,
    };
    let own_dir = format!("\\efi\\{vendor}\\").to_ascii_lowercase();
    let in_own_dir = |e: &BootEntry| {
        e.loader_path
            .as_deref()
            .is_some_and(|p| p.to_ascii_lowercase().starts_with(&own_dir))
    };
    let old = parse_efibootmgr_entries(before);
    let started_from = rollback::parse_boot_current(before).filter(|_| {
        !old.iter()
            .any(|e| in_own_dir(e) && on_partition(before, &e.id, esp))
    });
    let remove: Vec<OldEntry> = current
        .iter()
        .filter(|e| {
            e.label != name
                && old
                    .iter()
                    .any(|o| o.id == e.id && o.label == e.label && o.loader_path == e.loader_path)
                && partition_node(before, &e.id) == partition_node(now, &e.id)
                && on_partition(now, &e.id, esp)
                && e.loader_path.as_deref().is_some_and(is_shim_or_grub)
                && (keep.loader_path.as_deref().is_some_and(|l| loads(e, l))
                    || in_own_dir(e)
                    || started_from.as_deref() == Some(e.id.as_str()))
        })
        .map(|e| OldEntry {
            id: e.id.clone(),
            label: e.label.clone(),
        })
        .collect();
    if remove.is_empty() {
        return Err("no old system's firmware entry was identified".into());
    }
    Ok(Removal {
        keep: keep.id.clone(),
        remove,
    })
}

/// What the plan says about the firmware, one line each.
pub fn describe(firmware: &Result<Removal, String>) -> Vec<String> {
    match firmware {
        Ok(removal) => removal
            .remove
            .iter()
            .map(|e| format!("delete firmware entry Boot{} '{}'", e.id, e.label))
            .collect(),
        Err(why) => vec![format!("keep   the firmware boot entries: {why}")],
    }
}

/// Delete the old entries. The named one goes first in `BootOrder` before
/// another one goes away. `run` runs one command and says whether it worked.
pub fn remove_entries(
    removal: &Removal,
    now: &str,
    run: &mut dyn FnMut(&[String]) -> Result<bool>,
) -> Result<()> {
    let mut checked = |argv: &[&str]| -> Result<()> {
        let argv: Vec<String> = argv.iter().map(ToString::to_string).collect();
        if !run(&argv)? {
            bail!("{} failed", argv.join(" "));
        }
        Ok(())
    };
    let order = rollback::parse_boot_order(now).unwrap_or_default();
    let order = rollback::build_new_boot_order(&order, &removal.keep);
    checked(&["efibootmgr", "--bootorder", &order])?;
    for entry in &removal.remove {
        checked(&["efibootmgr", "-b", &entry.id, "-B"])?;
        println!(
            "[commit] deleted the old system's firmware entry Boot{} '{}'",
            entry.id, entry.label
        );
    }
    Ok(())
}

/// The one disk in `lsblk -n -s -l -p -o NAME,TYPE <device>` output.
pub fn only_disk(lsblk: &str) -> Option<String> {
    only(lsblk.lines().filter_map(|line| {
        let (name, kind) = line.trim().split_once(char::is_whitespace)?;
        (kind.trim() == "disk").then(|| name.to_string())
    }))
}

/// The partition GUID of the one ESP in `lsblk -n -l -o PARTTYPE,PARTUUID
/// <disk>` output.
pub fn only_esp(lsblk: &str) -> Option<String> {
    only(lsblk.lines().filter_map(|line| {
        let mut fields = line.split_whitespace();
        let kind = fields.next()?;
        let uuid = fields.next()?;
        kind.eq_ignore_ascii_case("c12a7328-f81f-11d2-ba4b-00a0c93ec93b")
            .then(|| uuid.to_string())
    }))
}

fn only(mut values: impl Iterator<Item = String>) -> Option<String> {
    let first = values.next()?;
    values.all(|v| v == first).then_some(first)
}

fn is_shim_or_grub(loader: &str) -> bool {
    let file = loader
        .rsplit('\\')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    (file.starts_with("shim") || file.starts_with("grub")) && file.ends_with(".efi")
}

#[cfg(test)]
mod tests {
    use super::*;

    const UUID: &str = "11111111-2222-3333-4444-555555555555";
    const ESP: &str = "HD(2,GPT,11111111-2222-3333-4444-555555555555,0x1000,0x100000)";

    fn line(id: &str, label: &str, loader: &str) -> String {
        format!("Boot{id}* {label}\t{ESP}/File({loader})\n")
    }

    fn nvram(order: &str, lines: &[String]) -> String {
        format!("BootCurrent: 0008\nBootOrder: {order}\n{}", lines.concat())
    }

    fn fedora() -> String {
        line("0008", "Fedora", "\\EFI\\fedora\\shimx64.efi")
    }

    fn bonito() -> String {
        line("0009", "Bonito", "\\EFI\\fedora\\shimx64.efi")
    }

    fn bonito_wanted() -> Wanted {
        Wanted {
            name: "Bonito".into(),
            loader: "\\EFI\\fedora\\shimx64.efi".into(),
            partuuid: UUID.into(),
        }
    }

    /// Run against a fake NVRAM: the chosen id, the number of entries
    /// created and the `BootOrder` written.
    fn start(entries: &mut Vec<String>) -> (Option<String>, usize, String) {
        let state = std::cell::RefCell::new((entries.clone(), 0, "0008".to_string()));
        let id = start_named_entry(
            &bonito_wanted(),
            &mut || {
                let s = state.borrow();
                Ok(nvram(&s.2, &s.0))
            },
            &mut |w| {
                let mut s = state.borrow_mut();
                s.0.push(line("0009", &w.name, &w.loader));
                s.1 += 1;
                Ok(())
            },
            &mut |o| {
                state.borrow_mut().2 = o.to_string();
                Ok(())
            },
        )
        .unwrap();
        let (now, created, order) = state.into_inner();
        *entries = now;
        (Some(id), created, order)
    }

    #[test]
    fn only_the_old_entry_gets_a_named_one_in_front_once() {
        let mut entries = vec![fedora()];
        assert_eq!(
            start(&mut entries),
            (Some("0009".into()), 1, "0009,0008".into())
        );
        // A resumed or repeated run adds no duplicate.
        assert_eq!(start(&mut entries).1, 0);
        assert_eq!(entries.len(), 2);
    }

    #[test]
    fn an_existing_named_entry_wins_over_an_earlier_old_one() {
        let mut entries = vec![fedora(), bonito()];
        assert_eq!(
            start(&mut entries),
            (Some("0009".into()), 0, "0009,0008".into())
        );
    }

    #[test]
    fn a_named_entry_on_another_disk_does_not_count() {
        let other = bonito()
            .replace("11111111", "99999999")
            .replace("0009", "0003");
        let mut entries = vec![fedora(), other];
        assert_eq!(start(&mut entries).1, 1);
    }

    #[test]
    fn the_wanted_entry_comes_from_the_deployment_and_the_esp() {
        let tmp = tempfile::tempdir().unwrap();
        let (deploy, esp) = (tmp.path().join("deploy"), tmp.path().join("esp"));
        let shim = if cfg!(target_arch = "aarch64") {
            "shimaa64.efi"
        } else {
            "shimx64.efi"
        };
        for dir in [
            deploy.join("usr/lib/efi/shim/15.8-3/EFI/fedora"),
            esp.join("EFI/fedora"),
            esp.join("EFI/ubuntu"),
        ] {
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join(shim), "").unwrap();
        }
        fs::write(
            deploy.join("usr/lib/os-release"),
            "ID=bonito\nNAME=\"Bonito\"\n",
        )
        .unwrap();
        let found = wanted(&deploy, &esp, Some(UUID.into())).unwrap();
        assert_eq!(found.name, "Bonito");
        assert_eq!(found.loader, format!("\\EFI\\fedora\\{shim}"));
        // An unknown ESP would let another disk's entry count.
        assert_eq!(wanted(&deploy, &esp, None), None);
        fs::remove_file(esp.join("EFI/fedora").join(shim)).unwrap();
        assert_eq!(wanted(&deploy, &esp, Some(UUID.into())), None);
    }

    fn old(before: &str, now: &str, source_id: &str) -> Result<Removal, String> {
        old_entries(before, now, source_id, "Bonito", Some(UUID))
    }

    fn removed(removal: Result<Removal, String>) -> Vec<String> {
        removal.unwrap().remove.into_iter().map(|e| e.id).collect()
    }

    fn other_disk(id: &str, label: &str) -> String {
        line(id, label, "\\EFI\\fedora\\shimx64.efi").replace("11111111", "99999999")
    }

    #[test]
    fn commit_removes_the_old_entry_and_nothing_the_second_time() {
        let windows = line("0001", "Windows", "\\EFI\\Microsoft\\Boot\\bootmgfw.efi");
        let other = line("0002", "Ubuntu", "\\EFI\\ubuntu\\shimx64.efi");
        let before = nvram("0008", &[windows.clone(), other.clone(), fedora()]);
        let now = nvram(
            "0008",
            &[windows.clone(), other.clone(), fedora(), bonito()],
        );
        let removal = old(&before, &now, "fedora");
        assert_eq!(removal.as_ref().unwrap().keep, "0009");
        assert_eq!(
            describe(&removal),
            ["delete firmware entry Boot0008 'Fedora'"]
        );
        assert_eq!(removed(removal), ["0008"]);
        let after = nvram("0009", &[windows, other, bonito()]);
        assert!(old(&before, &after, "fedora").is_err());
    }

    #[test]
    fn commit_keeps_the_entry_on_the_running_systems_disk() {
        let others = [other_disk("0001", "Fedora"), other_disk("0003", "Bonito")];
        let before = nvram("0008", &[others[0].clone(), others[1].clone(), fedora()]);
        let now = nvram(
            "0009",
            &[others[0].clone(), others[1].clone(), fedora(), bonito()],
        );
        let removal = old(&before, &now, "fedora");
        assert_eq!(removal.as_ref().unwrap().keep, "0009");
        assert_eq!(removed(removal), ["0008"]);
        // The only entry with the name is another disk's, or the ESP is unknown.
        let unnamed = nvram("0008", &[others[1].clone(), fedora()]);
        assert!(old(&before, &unnamed, "fedora").is_err());
        assert!(old_entries(&before, &now, "fedora", "Bonito", None).is_err());
    }

    #[test]
    fn commit_removes_the_old_entry_of_another_vendor_directory() {
        let ubuntu = line("0002", "ubuntu", "\\EFI\\ubuntu\\shimx64.efi");
        let before = nvram("0002", std::slice::from_ref(&ubuntu));
        let now = nvram("0009,0002", &[ubuntu, bonito()]);
        assert_eq!(removed(old(&before, &now, "ubuntu")), ["0002"]);
    }

    #[test]
    fn commit_finds_the_old_entry_when_the_id_is_not_its_directory() {
        for (source_id, directory) in [
            ("linuxmint", "ubuntu"),
            ("arch", "GRUB"),
            ("opensuse-tumbleweed", "opensuse"),
        ] {
            let entry = line("0008", "old", &format!("\\EFI\\{directory}\\grubx64.efi"));
            let before = nvram("0008", std::slice::from_ref(&entry));
            let now = nvram("0009,0008", &[entry, bonito()]);
            assert_eq!(removed(old(&before, &now, source_id)), ["0008"]);
        }
    }

    #[test]
    fn another_loader_that_started_a_system_with_its_own_entry_stays() {
        // Ubuntu's GRUB chainloaded the old Fedora.
        let ubuntu = line("0002", "ubuntu", "\\EFI\\ubuntu\\shimx64.efi");
        let entries = [ubuntu, line("0007", "Fedora", "\\EFI\\fedora\\shimx64.efi")];
        let before = nvram("0002", &entries).replace("BootCurrent: 0008", "BootCurrent: 0002");
        let now = nvram("0009", &[entries[0].clone(), entries[1].clone(), bonito()]);
        assert_eq!(removed(old(&before, &now, "fedora")), ["0007"]);
    }

    #[test]
    fn commit_removes_nothing_without_the_named_entry_or_the_old_record() {
        let before = nvram("0008", &[fedora()]);
        let why = old(&before, &before, "fedora");
        assert!(describe(&why)[0].starts_with("keep"), "{why:?}");
        // An entry that the install did not find is not the old system's.
        let now = nvram("0009,0008", &[fedora(), bonito()]);
        assert!(old(&nvram("", &[]), &now, "fedora").is_err());
    }

    #[test]
    fn the_named_entry_goes_first_before_the_old_one_is_deleted() {
        let removal = Removal {
            keep: "0009".into(),
            remove: vec![OldEntry {
                id: "0008".into(),
                label: "Fedora".into(),
            }],
        };
        let now = nvram("0008,0009", &[fedora(), bonito()]);
        let mut calls = Vec::new();
        remove_entries(&removal, &now, &mut |argv| {
            calls.push(argv.join(" "));
            Ok(true)
        })
        .unwrap();
        assert_eq!(
            calls,
            ["efibootmgr --bootorder 0009,0008", "efibootmgr -b 0008 -B"]
        );
        // A failed BootOrder write deletes nothing.
        let mut count = 0;
        assert!(
            remove_entries(&removal, &now, &mut |_| {
                count += 1;
                Ok(false)
            })
            .is_err()
        );
        assert_eq!(count, 1);
    }

    #[test]
    fn a_full_device_path_names_the_same_partition() {
        let full = bonito().replace("HD(", "PciRoot(0x0)/Pci(0x2,0x0)/HD(");
        let mut entries = vec![fedora(), full];
        assert_eq!(start(&mut entries).1, 0);
    }

    #[test]
    fn the_running_esp_is_the_one_esp_of_the_one_disk() {
        let disk = only_disk("/dev/vda3 part\n/dev/vda  disk\n");
        assert_eq!(disk.as_deref(), Some("/dev/vda"));
        assert_eq!(
            only_disk("/dev/md0 raid1\n/dev/vda disk\n/dev/vdb disk\n"),
            None
        );
        let esp = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b";
        let linux = "0fc63daf-8483-4772-8e79-3d69d8477de4 aaaa\n";
        assert_eq!(
            only_esp(&format!("\n{linux}{esp} bbbb\n")).as_deref(),
            Some("bbbb")
        );
        assert_eq!(only_esp(&format!("{esp} bbbb\n{esp} cccc\n")), None);
        assert_eq!(only_esp(linux), None);
    }
}
