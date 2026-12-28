//! Stale SELinux labels on carried podman containers (#167 D6).
//!
//! podman records an SELinux mount and process label for each container
//! when it creates it, and passes them as `context=` mount options when the
//! container starts. On a source with SELinux (Bluefin) every container has
//! them. A target with SELinux disabled (Dakota) cannot mount with them:
//! `podman start` fails with "failed to mount shm tmpfs …: invalid
//! argument", so every distrobox breaks after the migration, while a
//! container created on the target runs.
//!
//! The labels live in two places, and both are cleared:
//! - podman's database, `db.sql` (SQLite): `ContainerConfig.JSON` has
//!   `MountLabel` and `ProcessLabel`;
//! - containers/storage's `<driver>-containers/containers.json`: each
//!   record's `flags` has `MountLabel` and `ProcessLabel`;
//! - containers/storage's `<driver>-layers/layers.json` (and
//!   `volatile-layers.json`): each container's read-write layer has a
//!   `mountlabel`, which the overlay mount passes as `context=`.
//!
//! Only a host with SELinux disabled is changed; with SELinux enabled the
//! labels are right. The older BoltDB database (`bolt_state.db`) is reported,
//! not changed. The JSON edits are pure functions, table-tested apart from
//! the file and database I/O.

use anyhow::{Context, Result, anyhow, bail};
use serde_json::Value;
use std::fs;
use std::io::Write;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

const LABEL_KEYS: [&str; 2] = ["MountLabel", "ProcessLabel"];

/// Clears the labels in one storage JSON file: the new text and how many
/// records changed, or `None` when nothing changed.
type ClearFn = fn(&str) -> Option<(String, usize)>;

/// One podman container storage and who owns it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ContainerStorage {
    /// The storage root (podman's `graphroot`).
    pub graphroot: PathBuf,
    /// Its owner: 0 for the system storage.
    pub uid: u32,
}

/// The system storage and each user's rootless storage that exists under
/// `root`. `homes` are the users' home directories as `/etc/passwd` names
/// them; they are looked up under `root`.
pub fn container_storages(root: &Path, homes: &[(PathBuf, u32)]) -> Vec<ContainerStorage> {
    let mut out = Vec::new();
    let system = root.join("var/lib/containers/storage");
    if system.is_dir() {
        out.push(ContainerStorage {
            graphroot: system,
            uid: 0,
        });
    }
    for (home, uid) in homes {
        let rel = home.strip_prefix("/").unwrap_or(home);
        let graphroot = root.join(rel).join(".local/share/containers/storage");
        if graphroot.is_dir() {
            out.push(ContainerStorage {
                graphroot,
                uid: *uid,
            });
        }
    }
    out
}

/// A `ContainerConfig.JSON` value with its labels cleared, or `None` when it
/// has none to clear (or is not JSON, which is left alone).
pub fn clear_config_labels(json: &str) -> Option<String> {
    let mut value: Value = serde_json::from_str(json).ok()?;
    let obj = value.as_object_mut()?;
    let mut changed = false;
    for key in LABEL_KEYS {
        if obj
            .get(key)
            .and_then(Value::as_str)
            .is_some_and(|label| !label.is_empty())
        {
            obj.remove(key);
            changed = true;
        }
    }
    changed.then(|| value.to_string())
}

/// A `containers.json` with the labels removed from every record's
/// `flags`, and how many records changed; `None` when nothing changed.
pub fn clear_storage_labels(json: &str) -> Option<(String, usize)> {
    let mut value: Value = serde_json::from_str(json).ok()?;
    let mut changed = 0;
    for record in value.as_array_mut()? {
        let Some(flags) = record.get_mut("flags").and_then(Value::as_object_mut) else {
            continue;
        };
        let before = flags.len();
        for key in LABEL_KEYS {
            flags.remove(key);
        }
        if flags.len() != before {
            changed += 1;
        }
    }
    (changed > 0).then(|| (value.to_string(), changed))
}

/// A `layers.json` with `mountlabel` removed from every record, and how many
/// records changed; `None` when nothing changed.
pub fn clear_layer_labels(json: &str) -> Option<(String, usize)> {
    let mut value: Value = serde_json::from_str(json).ok()?;
    let mut changed = 0;
    for record in value.as_array_mut()? {
        let Some(obj) = record.as_object_mut() else {
            continue;
        };
        if obj
            .get("mountlabel")
            .and_then(Value::as_str)
            .is_some_and(|label| !label.is_empty())
        {
            obj.remove("mountlabel");
            changed += 1;
        }
    }
    (changed > 0).then(|| (value.to_string(), changed))
}

/// What one storage needed and what was done.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct StorageOutcome {
    /// Containers whose podman record had labels.
    pub db_containers: usize,
    /// Containers whose storage record had labels.
    pub storage_containers: usize,
    /// Layers whose storage record had a mount label.
    pub storage_layers: usize,
    /// A BoltDB database that was not changed.
    pub bolt_db: Option<PathBuf>,
    /// The storage, when it is a link to a folder of another owner. It was
    /// not changed.
    pub linked_elsewhere: Option<PathBuf>,
}

impl StorageOutcome {
    pub fn changed(&self) -> bool {
        self.db_containers + self.storage_containers + self.storage_layers > 0
    }
}

/// Clear the labels in one storage. With `dry_run`, count only.
///
/// A user's storage is the user's to write, so any name in it can be a link
/// that the user put there. The work runs with the owner's file access
/// ([`as_owner`]): the kernel refuses what the owner may not touch, and a
/// file made here belongs to the owner without a `chown`.
pub fn clear_storage(storage: &ContainerStorage, dry_run: bool) -> Result<StorageOutcome> {
    let outcome = as_owner(storage, || clear_storage_as_caller(storage, dry_run))?;
    Ok(outcome.unwrap_or_else(|| StorageOutcome {
        linked_elsewhere: Some(storage.graphroot.clone()),
        ..StorageOutcome::default()
    }))
}

/// The group to work on the storage with: the group of its folder, because
/// the group of a folder that the user owns is a group the user is in.
///
/// A user may link the storage, or a folder above it, to any place. When the
/// folder there has another owner, it is not this user's storage: `None`,
/// and nothing in it is read or changed. Without a link, another owner is
/// damage in the home and an error.
fn owner_group(storage: &ContainerStorage) -> Result<Option<u32>> {
    let dir = fs::metadata(&storage.graphroot)
        .with_context(|| format!("statting {}", storage.graphroot.display()))?;
    if dir.uid() == storage.uid {
        return Ok(Some(dir.gid()));
    }
    // `.local/share/containers/storage`: the folders below the home.
    let linked = storage
        .graphroot
        .ancestors()
        .take(4)
        .any(|p| p.is_symlink());
    if linked {
        return Ok(None);
    }
    bail!(
        "{} does not belong to uid {}: left alone",
        storage.graphroot.display(),
        storage.uid
    )
}

/// Run `work` with the file access of the storage's owner.
///
/// Root takes the owner's identity on a thread of its own. Linux keeps
/// credentials per thread and the thread ends with them, so nothing is
/// restored. Only the effective ids change: they decide file access and the
/// owner of new files, and the real uid stays root, so the owner cannot
/// signal the thread. Without root, only the caller's own storage is
/// accepted. `None` means that the storage is a link to a folder of another
/// owner ([`owner_group`]) and `work` did not run.
fn as_owner<T: Send>(
    storage: &ContainerStorage,
    work: impl FnOnce() -> Result<T> + Send,
) -> Result<Option<T>> {
    let me = rustix::process::geteuid();
    if storage.uid == me.as_raw() {
        return work().map(Some);
    }
    if !me.is_root() {
        bail!(
            "{} belongs to uid {}: only root can change it",
            storage.graphroot.display(),
            storage.uid
        );
    }
    let Some(gid) = owner_group(storage)? else {
        return Ok(None);
    };
    let uid = rustix::fs::Uid::from_raw(storage.uid);
    let gid = rustix::fs::Gid::from_raw(gid);
    std::thread::scope(|scope| {
        scope
            .spawn(move || {
                // The groups first: changing them needs the privilege that
                // the change of uid gives up.
                rustix::thread::set_thread_groups(&[])
                    .and_then(|()| {
                        rustix::thread::set_thread_res_gid(None::<rustix::fs::Gid>, gid, None)
                    })
                    .and_then(|()| {
                        rustix::thread::set_thread_res_uid(None::<rustix::fs::Uid>, uid, None)
                    })
                    .with_context(|| format!("taking the identity of uid {}", uid.as_raw()))?;
                work().map(Some)
            })
            .join()
            .map_err(|_| anyhow!("the label pass on a user's storage panicked"))?
    })
}

fn clear_storage_as_caller(storage: &ContainerStorage, dry_run: bool) -> Result<StorageOutcome> {
    let mut outcome = StorageOutcome::default();
    for db in [
        storage.graphroot.join("db.sql"),
        storage.graphroot.join("libpod/db.sql"),
    ] {
        if db.is_file() {
            outcome.db_containers += clear_database(&db, dry_run)?;
        }
    }
    let bolt = storage.graphroot.join("libpod/bolt_state.db");
    if bolt.is_file() {
        outcome.bolt_db = Some(bolt);
    }
    let Ok(entries) = fs::read_dir(&storage.graphroot) else {
        return Ok(outcome);
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let (files, clear): (&[&str], ClearFn) = if name.ends_with("-containers") {
            (&["containers.json"], clear_storage_labels)
        } else if name.ends_with("-layers") {
            (&["layers.json", "volatile-layers.json"], clear_layer_labels)
        } else {
            continue;
        };
        for file in files {
            let path = entry.path().join(file);
            let Ok(text) = fs::read_to_string(&path) else {
                continue;
            };
            if let Some((new, count)) = clear(&text) {
                if name.ends_with("-layers") {
                    outcome.storage_layers += count;
                } else {
                    outcome.storage_containers += count;
                }
                if !dry_run {
                    replace_keeping_mode(&path, new.as_bytes())?;
                }
            }
        }
    }
    Ok(outcome)
}

/// Clear the labels in a podman SQLite database; the number of containers
/// changed. SQLite makes its -wal, -shm and -journal files as the caller,
/// which [`as_owner`] makes the storage's owner.
fn clear_database(db: &Path, dry_run: bool) -> Result<usize> {
    let conn =
        rusqlite::Connection::open(db).with_context(|| format!("opening {}", db.display()))?;
    // podman (Go database/sql) stores the JSON as a BLOB; older rows or
    // other writers may use TEXT. Read either, and write back the same type.
    let rows: Vec<(String, String, bool)> = {
        let mut stmt = conn
            .prepare("SELECT ID, JSON FROM ContainerConfig")
            .with_context(|| format!("reading ContainerConfig in {}", db.display()))?;
        stmt.query_map([], |row| {
            let id: String = row.get(0)?;
            let (json, blob) = match row.get_ref(1)? {
                rusqlite::types::ValueRef::Text(t) => {
                    (String::from_utf8_lossy(t).into_owned(), false)
                }
                rusqlite::types::ValueRef::Blob(b) => {
                    (String::from_utf8_lossy(b).into_owned(), true)
                }
                _ => (String::new(), false),
            };
            Ok((id, json, blob))
        })?
        .collect::<rusqlite::Result<_>>()?
    };
    let updates: Vec<(String, String, bool)> = rows
        .into_iter()
        .filter_map(|(id, json, blob)| clear_config_labels(&json).map(|new| (id, new, blob)))
        .collect();
    if !dry_run && !updates.is_empty() {
        let tx = conn.unchecked_transaction()?;
        for (id, json, blob) in &updates {
            if *blob {
                tx.execute(
                    "UPDATE ContainerConfig SET JSON = ?1 WHERE ID = ?2",
                    rusqlite::params![json.as_bytes(), id],
                )?;
            } else {
                tx.execute(
                    "UPDATE ContainerConfig SET JSON = ?1 WHERE ID = ?2",
                    rusqlite::params![json, id],
                )?;
            }
        }
        tx.commit()?;
    }
    Ok(updates.len())
}

/// Write `bytes` over `path` atomically, with the old file's mode. The new
/// file belongs to the caller, which [`as_owner`] makes the storage's owner.
/// A name that waits at the temporary path is removed, not written through:
/// `create_new` does not follow a link.
fn replace_keeping_mode(path: &Path, bytes: &[u8]) -> Result<()> {
    let meta = fs::metadata(path).with_context(|| format!("statting {}", path.display()))?;
    let tmp = path.with_extension("json.bootc-migrate-tmp");
    match fs::remove_file(&tmp) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(e).with_context(|| format!("removing {}", tmp.display())),
    }
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)
        .with_context(|| format!("creating {}", tmp.display()))?;
    file.write_all(bytes)
        .with_context(|| format!("writing {}", tmp.display()))?;
    file.set_permissions(meta.permissions())?;
    drop(file);
    fs::rename(&tmp, path).with_context(|| format!("replacing {}", path.display()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_labels_are_cleared_and_everything_else_kept() {
        let cases: [(&str, &str, bool); 4] = [
            (
                "labelled",
                r#"{"ID":"a","MountLabel":"system_u:object_r:container_file_t:s0:c1,c2","ProcessLabel":"system_u:system_r:container_t:s0:c1,c2","Name":"box"}"#,
                true,
            ),
            ("no labels", r#"{"ID":"a","Name":"box"}"#, false),
            (
                "empty labels",
                r#"{"ID":"a","MountLabel":"","ProcessLabel":""}"#,
                false,
            ),
            ("not JSON", "not json", false),
        ];
        for (name, json, changed) in cases {
            let out = clear_config_labels(json);
            assert_eq!(out.is_some(), changed, "{name}");
            if let Some(out) = out {
                let v: Value = serde_json::from_str(&out).unwrap();
                assert!(v.get("MountLabel").is_none(), "{name}");
                assert!(v.get("ProcessLabel").is_none(), "{name}");
                assert_eq!(v["Name"], "box", "{name}");
            }
        }
    }

    #[test]
    fn storage_labels_are_removed_from_each_record() {
        let json = r#"[
            {"id":"a","flags":{"MountLabel":"m","ProcessLabel":"p","other":1}},
            {"id":"b","flags":{"other":2}},
            {"id":"c"}
        ]"#;
        let (out, count) = clear_storage_labels(json).unwrap();
        assert_eq!(count, 1);
        let v: Value = serde_json::from_str(&out).unwrap();
        assert_eq!(v[0]["flags"], serde_json::json!({"other": 1}));
        assert_eq!(v[1]["flags"], serde_json::json!({"other": 2}));
        assert!(clear_storage_labels(r#"[{"id":"b","flags":{}}]"#).is_none());
        assert!(clear_storage_labels("{}").is_none());
    }

    #[test]
    fn layer_mount_labels_are_removed() {
        let json = r#"[{"id":"rw","mountlabel":"system_u:object_r:container_file_t:s0:c1,c2","parent":"x"},{"id":"ro"}]"#;
        let (out, count) = clear_layer_labels(json).unwrap();
        assert_eq!(count, 1);
        let v: Value = serde_json::from_str(&out).unwrap();
        assert!(v[0].get("mountlabel").is_none());
        assert_eq!(v[0]["parent"], "x");
        assert!(clear_layer_labels(r#"[{"id":"ro"}]"#).is_none());
    }

    #[test]
    fn clears_a_real_database_and_storage_file_in_place() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let graphroot = root.join("var/home/u/.local/share/containers/storage");
        fs::create_dir_all(graphroot.join("overlay-containers")).unwrap();
        fs::create_dir_all(graphroot.join("overlay-layers")).unwrap();
        fs::write(
            graphroot.join("overlay-layers/layers.json"),
            r#"[{"id":"rw","mountlabel":"m"},{"id":"ro"}]"#,
        )
        .unwrap();
        fs::create_dir_all(root.join("var/lib/containers/storage")).unwrap();
        let conn = rusqlite::Connection::open(graphroot.join("db.sql")).unwrap();
        conn.execute_batch(
            r#"CREATE TABLE ContainerConfig(ID TEXT PRIMARY KEY, Name TEXT, PodID TEXT, JSON TEXT NOT NULL);
               INSERT INTO ContainerConfig VALUES ('a','box',NULL,'{"ID":"a","MountLabel":"m","ProcessLabel":"p"}');
               INSERT INTO ContainerConfig VALUES ('b','new',NULL,'{"ID":"b"}');"#,
        )
        .unwrap();
        // podman writes the JSON as a BLOB.
        conn.execute(
            "INSERT INTO ContainerConfig VALUES ('c','blob',NULL,?1)",
            [br#"{"ID":"c","MountLabel":"m","ProcessLabel":"p"}"#.as_slice()],
        )
        .unwrap();
        drop(conn);
        fs::write(
            graphroot.join("overlay-containers/containers.json"),
            r#"[{"id":"a","flags":{"MountLabel":"m","ProcessLabel":"p"}}]"#,
        )
        .unwrap();

        // The storage is this user's: the files above are.
        let me = rustix::process::geteuid().as_raw();
        let storages = container_storages(root, &[(PathBuf::from("/var/home/u"), me)]);
        assert_eq!(storages.len(), 2, "{storages:?}");
        let user = &storages[1];
        assert_eq!(user.uid, me);

        let dry = clear_storage(user, true).unwrap();
        assert_eq!((dry.db_containers, dry.storage_containers), (2, 1));
        let done = clear_storage(user, false).unwrap();
        assert_eq!((done.db_containers, done.storage_containers), (2, 1));
        let again = clear_storage(user, false).unwrap();
        assert!(!again.changed(), "a second pass changes nothing");

        let conn = rusqlite::Connection::open(graphroot.join("db.sql")).unwrap();
        let json: String = conn
            .query_row("SELECT JSON FROM ContainerConfig WHERE ID='a'", [], |r| {
                r.get(0)
            })
            .unwrap();
        assert!(!json.contains("MountLabel"), "{json}");
        let (kind, blob): (String, Vec<u8>) = conn
            .query_row(
                "SELECT typeof(JSON), JSON FROM ContainerConfig WHERE ID='c'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap();
        assert_eq!(kind, "blob", "the BLOB row stays a BLOB");
        assert!(!String::from_utf8(blob).unwrap().contains("MountLabel"));
        assert_eq!(done.storage_layers, 1);
        let layers = fs::read_to_string(graphroot.join("overlay-layers/layers.json")).unwrap();
        assert!(!layers.contains("mountlabel"), "{layers}");
        let storage =
            fs::read_to_string(graphroot.join("overlay-containers/containers.json")).unwrap();
        assert!(!storage.contains("MountLabel"), "{storage}");
    }

    /// A storage with one labelled record in `containers.json`.
    fn labelled_storage(root: &Path, uid: u32) -> (ContainerStorage, PathBuf) {
        let graphroot = root.join("storage");
        fs::create_dir_all(graphroot.join("overlay-containers")).unwrap();
        let json = graphroot.join("overlay-containers/containers.json");
        fs::write(&json, r#"[{"id":"a","flags":{"MountLabel":"m"}}]"#).unwrap();
        (ContainerStorage { graphroot, uid }, json)
    }

    #[test]
    fn a_link_at_the_temporary_name_is_not_written_through() {
        let dir = tempfile::tempdir().unwrap();
        let me = rustix::process::geteuid().as_raw();
        let (storage, json) = labelled_storage(dir.path(), me);
        let elsewhere = dir.path().join("elsewhere");
        fs::write(&elsewhere, "keep").unwrap();
        let tmp = json.with_extension("json.bootc-migrate-tmp");
        std::os::unix::fs::symlink(&elsewhere, &tmp).unwrap();

        let done = clear_storage(&storage, false).unwrap();

        assert_eq!(done.storage_containers, 1);
        assert_eq!(fs::read_to_string(&elsewhere).unwrap(), "keep");
        assert!(!fs::read_to_string(&json).unwrap().contains("MountLabel"));
        assert!(fs::symlink_metadata(&json).unwrap().is_file());
        assert!(fs::symlink_metadata(&tmp).is_err(), "the link is gone");
    }

    #[test]
    fn the_storage_of_another_user_is_not_changed_without_root() {
        let me = rustix::process::geteuid();
        if me.is_root() {
            // Root takes the other user's identity; that needs a second
            // account and runs in the E2E, not here.
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        let (storage, json) = labelled_storage(dir.path(), me.as_raw() + 1);

        let err = clear_storage(&storage, false).unwrap_err();

        assert!(err.to_string().contains("only root"), "{err:#}");
        assert!(fs::read_to_string(&json).unwrap().contains("MountLabel"));
    }

    /// A user's storage folder that is a link to a labelled storage the user
    /// does not own.
    fn linked_storage(root: &Path, uid: u32) -> (ContainerStorage, PathBuf) {
        let (elsewhere, json) = labelled_storage(&root.join("elsewhere"), uid);
        let parent = root.join("home/.local/share/containers");
        fs::create_dir_all(&parent).unwrap();
        let graphroot = parent.join("storage");
        std::os::unix::fs::symlink(&elsewhere.graphroot, &graphroot).unwrap();
        (ContainerStorage { graphroot, uid }, json)
    }

    #[test]
    fn a_linked_storage_of_another_owner_is_left_alone_without_an_error() {
        let me = rustix::process::geteuid();
        if !me.is_root() {
            // Only root works on another user's storage. The owner check is
            // tested without root below.
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        let (storage, json) = linked_storage(dir.path(), me.as_raw() + 1000);
        let before = fs::read_to_string(&json).unwrap();

        for dry_run in [true, false] {
            let done = clear_storage(&storage, dry_run).unwrap();
            assert!(!done.changed(), "{done:?}");
            assert_eq!(done.linked_elsewhere.as_ref(), Some(&storage.graphroot));
        }

        assert_eq!(fs::read_to_string(&json).unwrap(), before);
        let names = fs::read_dir(json.parent().unwrap()).unwrap().count();
        assert_eq!(names, 1, "nothing was written beside the file");
    }

    #[test]
    fn only_a_link_excuses_a_storage_of_another_owner() {
        let dir = tempfile::tempdir().unwrap();
        let me = rustix::process::geteuid().as_raw();
        let other = me + 1000;
        let (linked, json) = linked_storage(dir.path(), other);

        assert_eq!(owner_group(&linked).unwrap(), None);
        // A folder above the storage can be the link too.
        let home = dir.path().join("home2/.local/share");
        fs::create_dir_all(&home).unwrap();
        std::os::unix::fs::symlink(dir.path().join("elsewhere"), home.join("containers")).unwrap();
        let above = ContainerStorage {
            graphroot: home.join("containers/storage"),
            uid: other,
        };
        assert_eq!(owner_group(&above).unwrap(), None);

        // The same folder without a link is a wrong owner: still an error.
        let graphroot = json.ancestors().nth(2).unwrap().to_path_buf();
        let gid = fs::metadata(&graphroot).unwrap().gid();
        let real = ContainerStorage {
            graphroot,
            uid: other,
        };
        let err = owner_group(&real).unwrap_err();
        assert!(err.to_string().contains("does not belong"), "{err:#}");

        // A link to a folder that the user owns is worked on.
        let own = ContainerStorage { uid: me, ..linked };
        assert_eq!(owner_group(&own).unwrap(), Some(gid));
    }
}
