//! The firmware boot entry of a package host that switched (#975).
//!
//! The target must start through an entry labelled with its os-release
//! `NAME`. An entry that the old system made (Fedora Cloud's "Fedora") can
//! load the very same shim, so the loader path alone does not identify it.
//! The old entry stays until `commit`, so that `undo` can restore the saved
//! `BootOrder`.

use std::fs;
use std::path::Path;

use anyhow::{Context, Result};

use crate::boot_audit::{BootEntry, parse_efibootmgr_entries};
use crate::migration::rollback;

/// The entry the target should start from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Wanted {
    /// The target's os-release `NAME`.
    pub name: String,
    /// Its shim on the ESP, as `\EFI\<vendor>\shimx64.efi`.
    pub loader: String,
    /// The ESP's partition GUID, when it could be read.
    pub partuuid: Option<String>,
}

/// What the deployment at `deploy_root` wants the firmware to start: its
/// `NAME` and the shim it ships that is on the ESP. `None` when either is
/// missing.
pub fn wanted(deploy_root: &Path, esp: &Path, partuuid: Option<String>) -> Option<Wanted> {
    let name = ["usr/lib/os-release", "etc/os-release"]
        .iter()
        .filter_map(|p| fs::read_to_string(deploy_root.join(p)).ok())
        .find_map(|text| os_release_name(&text))?;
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

/// The device node (`HD(...)`) of entry `id`, lower-cased.
fn disk_node(nvram: &str, id: &str) -> Option<String> {
    let prefix = format!("Boot{id}");
    let line = nvram.lines().find(|l| l.starts_with(&prefix))?;
    let (_, path) = line.split_once('\t')?;
    Some(path.split('/').next()?.to_ascii_lowercase())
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
                && wanted.partuuid.as_deref().is_none_or(|uuid| {
                    disk_node(nvram, &e.id)
                        .is_some_and(|node| node.contains(&uuid.to_ascii_lowercase()))
                })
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

/// What `commit` does to the firmware.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Removal {
    /// The target's named entry, which stays.
    pub keep: String,
    /// The old system's shim entries.
    pub remove: Vec<String>,
}

/// The old system's entries to delete. `before` is `efibootmgr -v` from
/// before the install, `now` from the running target. `None` when the
/// target has no entry named after it: then nothing may be deleted.
///
/// An old entry is one that was there before the install, unchanged, on the
/// named entry's disk, and loads either the same shim or the shim or GRUB in
/// the old system's own vendor directory.
pub fn old_entries(before: &str, now: &str, source_id: &str, name: &str) -> Option<Removal> {
    let current = parse_efibootmgr_entries(now);
    let keep = current.iter().find(|e| {
        e.active && e.label == name && e.loader_path.as_deref().is_some_and(is_shim_or_grub)
    })?;
    let loader = keep.loader_path.as_deref()?;
    let disk = disk_node(now, &keep.id)?;
    let vendor = match source_id {
        "rhel" => "redhat",
        id => id,
    };
    let own_dir = format!("\\efi\\{vendor}\\").to_ascii_lowercase();
    let old = parse_efibootmgr_entries(before);
    let remove = current
        .iter()
        .filter(|e| {
            let Some(path) = e.loader_path.as_deref() else {
                return false;
            };
            e.label != name
                && old
                    .iter()
                    .any(|o| o.id == e.id && o.label == e.label && o.loader_path == e.loader_path)
                && disk_node(now, &e.id).as_deref() == Some(disk.as_str())
                && is_shim_or_grub(path)
                && (loads(e, loader) || path.to_ascii_lowercase().starts_with(&own_dir))
        })
        .map(|e| e.id.clone())
        .collect();
    Some(Removal {
        keep: keep.id.clone(),
        remove,
    })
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
            partuuid: Some("11111111-2222-3333-4444-555555555555".into()),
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
        let found = wanted(&deploy, &esp, None).unwrap();
        assert_eq!(found.name, "Bonito");
        assert_eq!(found.loader, format!("\\EFI\\fedora\\{shim}"));
        fs::remove_file(esp.join("EFI/fedora").join(shim)).unwrap();
        assert_eq!(wanted(&deploy, &esp, None), None);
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
        assert_eq!(
            old_entries(&before, &now, "fedora", "Bonito"),
            Some(Removal {
                keep: "0009".into(),
                remove: vec!["0008".into()],
            })
        );
        let after = nvram("0009", &[windows, other, bonito()]);
        assert!(
            old_entries(&before, &after, "fedora", "Bonito")
                .unwrap()
                .remove
                .is_empty()
        );
    }

    #[test]
    fn commit_removes_the_old_entry_of_another_vendor_directory() {
        let ubuntu = line("0002", "ubuntu", "\\EFI\\ubuntu\\shimx64.efi");
        let before = nvram("0002", std::slice::from_ref(&ubuntu));
        let now = nvram("0009,0002", &[ubuntu, bonito()]);
        let removal = old_entries(&before, &now, "ubuntu", "Bonito").unwrap();
        assert_eq!(removal.remove, ["0002"]);
    }

    #[test]
    fn commit_removes_nothing_without_the_named_entry_or_the_old_record() {
        let before = nvram("0008", &[fedora()]);
        assert_eq!(old_entries(&before, &before, "fedora", "Bonito"), None);
        // An entry that the install did not find is not the old system's.
        let now = nvram("0009,0008", &[fedora(), bonito()]);
        assert!(
            old_entries(&nvram("", &[]), &now, "fedora", "Bonito")
                .unwrap()
                .remove
                .is_empty()
        );
    }
}
