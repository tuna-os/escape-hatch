//! System accounts that only the target image has, on the same-lineage
//! `bootc switch` route (#80, #531).
//!
//! OSTree merges `/etc` by whole file, so a locally modified `/etc/passwd` or
//! `/etc/group` hides every account that the target ships only in its own
//! `/etc`. `albacore:gnome` ships `libstoragemgmt` that way: after a re-base
//! from `albacore:xfce`, `systemd-tmpfiles` could not resolve the group and
//! `libstoragemgmt.service` failed.
//!
//! [`add_missing_accounts`] appends those accounts to the staged deployment's
//! `/etc`. It never changes an existing line, and it never touches the live
//! `/etc` or `/var`.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::io::{self, ErrorKind, Write};
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};

use crate::remap::{self, GroupEntry, PasswdEntry, SYSTEM_ID_LIMIT};

/// What [`add_missing_accounts`] did.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Report {
    /// Added groups, in the target's order.
    pub groups: Vec<Added>,
    /// Added users, in the target's order.
    pub users: Vec<Added>,
    /// One message for each account that could not be added.
    pub warnings: Vec<String>,
}

/// One added user or group.
#[derive(Debug, PartialEq, Eq)]
pub struct Added {
    pub name: String,
    /// The id in the target image.
    pub target_id: u32,
    /// The id in the staged `/etc`. It differs when `target_id` was in use.
    pub id: u32,
}

impl Report {
    /// The line that names the added accounts, or `None` when there are none.
    pub fn summary(&self) -> Option<String> {
        let describe = |kind: &str, added: &Added| {
            if added.id == added.target_id {
                format!("{kind} {} ({})", added.name, added.id)
            } else {
                format!(
                    "{kind} {} ({}, because {} is in use)",
                    added.name, added.id, added.target_id
                )
            }
        };
        let names: Vec<String> = self
            .groups
            .iter()
            .map(|g| describe("group", g))
            .chain(self.users.iter().map(|u| describe("user", u)))
            .collect();
        (!names.is_empty()).then(|| {
            format!(
                "Added the target image's missing system accounts to the staged /etc: {}",
                names.join(", ")
            )
        })
    }
}

/// The accounts of one image or deployment directory, as file contents.
struct Tables {
    passwd: String,
    group: String,
}

impl Tables {
    /// `passwd` and `group` in `dir`, which must both exist.
    fn required(dir: &Path) -> Result<Self> {
        let read = |name: &str| {
            let path = dir.join(name);
            read_regular(&path)?.with_context(|| format!("{} does not exist", path.display()))
        };
        Ok(Self {
            passwd: read("passwd")?,
            group: read("group")?,
        })
    }

    /// `passwd` and `group` in the vendor `/etc` of the deployment `root`. One
    /// that does not exist is empty: the image can keep its accounts in
    /// `usr/lib`. Every OSTree deployment has the directory, so a missing one
    /// means a wrong `root`.
    fn vendor_etc(root: &Path) -> Result<Self> {
        let dir = root.join("usr/etc");
        if !dir.is_dir() {
            bail!("{} is not a directory", dir.display());
        }
        Self::optional(&dir)
    }

    /// `passwd` and `group` in `dir`; one that does not exist is empty.
    fn optional(dir: &Path) -> Result<Self> {
        Ok(Self {
            passwd: read_regular(&dir.join("passwd"))?.unwrap_or_default(),
            group: read_regular(&dir.join("group"))?.unwrap_or_default(),
        })
    }
}

/// Read a file that may be absent. A symbolic link is an error: it could lead
/// out of the deployment, to the live `/etc`.
fn read_regular(path: &Path) -> Result<Option<String>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() => {}
        Ok(_) => bail!("{} is not a regular file", path.display()),
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e).with_context(|| format!("failed to read {}", path.display())),
    }
    fs::read_to_string(path)
        .map(Some)
        .with_context(|| format!("failed to read {}", path.display()))
}

/// Every name in the first field, also on a line whose ids do not parse.
fn names(content: &str) -> impl Iterator<Item = &str> {
    content
        .lines()
        .filter_map(|line| line.split(':').next())
        .map(str::trim)
}

/// One id namespace (uids or gids) of the staged system.
struct Ids {
    /// Ids that a staged or an added entry uses.
    used: BTreeSet<u32>,
    /// Ids that the target's own tables use.
    target: BTreeSet<u32>,
}

impl Ids {
    /// The highest and the lowest id that a renumbered account can get.
    const FREE_RANGE: std::ops::RangeInclusive<u32> = 201..=SYSTEM_ID_LIMIT - 1;

    /// Reserve `wanted`, or the highest free id when `wanted` is in use.
    fn take(&mut self, wanted: u32) -> Option<u32> {
        let id = if self.used.contains(&wanted) {
            Self::FREE_RANGE
                .rev()
                .find(|id| !self.used.contains(id) && !self.target.contains(id))?
        } else {
            wanted
        };
        self.used.insert(id);
        Some(id)
    }
}

fn is_system_id(id: u32) -> bool {
    (1..SYSTEM_ID_LIMIT).contains(&id)
}

/// The text to append to `content` so that each of `lines` is a line in it.
fn text_to_append(content: &str, lines: &[String]) -> String {
    let mut out = String::new();
    if !content.is_empty() && !content.ends_with('\n') {
        out.push('\n');
    }
    for line in lines {
        out.push_str(line);
        out.push('\n');
    }
    out
}

/// The text to append to one file.
struct Addition {
    path: PathBuf,
    text: String,
}

/// Append every addition with `write`, in order. Appending keeps the existing
/// content safe when a write stops halfway, and the file keeps its owner, mode
/// and SELinux label. After a failure, every file gets its old length back; the
/// error names each file for which that failed too.
fn append_all(
    additions: &[Addition],
    write: impl Fn(&mut File, &[u8]) -> io::Result<()>,
) -> Result<()> {
    let open = |path: &Path| -> io::Result<(File, u64)> {
        let file = OpenOptions::new().append(true).open(path)?;
        let len = file.metadata()?.len();
        Ok((file, len))
    };
    // Open all of them first, so that this cannot fail between two writes.
    let mut files = Vec::new();
    for Addition { path, .. } in additions {
        files.push(open(path).with_context(|| format!("failed to open {}", path.display()))?);
    }
    for (i, Addition { path, text }) in additions.iter().enumerate() {
        let Err(e) = write(&mut files[i].0, text.as_bytes()) else {
            continue;
        };
        let not_restored: Vec<String> = files[..=i]
            .iter()
            .zip(additions)
            .filter(|((file, len), _)| file.set_len(*len).is_err())
            .map(|(_, addition)| addition.path.display().to_string())
            .collect();
        let state = if not_restored.is_empty() {
            "no account was added".to_string()
        } else {
            format!(
                "new lines could not be removed again from {}",
                not_restored.join(", ")
            )
        };
        return Err(e).with_context(|| format!("failed to append to {}; {state}", path.display()));
    }
    Ok(())
}

/// Everything that the step reads, before it writes anything.
struct Inputs {
    booted_etc: Tables,
    booted_lib: Tables,
    target_etc: Tables,
    /// The target's `usr/lib`, which the staged system also uses.
    target_lib: Tables,
    staged: Tables,
    shadow: Option<String>,
    gshadow: Option<String>,
}

impl Inputs {
    fn read(booted_root: &Path, staged_root: &Path, staged_etc: &Path) -> Result<Self> {
        Ok(Self {
            booted_etc: Tables::vendor_etc(booted_root)?,
            booted_lib: Tables::optional(&booted_root.join("usr/lib"))?,
            target_etc: Tables::vendor_etc(staged_root)?,
            target_lib: Tables::optional(&staged_root.join("usr/lib"))?,
            staged: Tables::required(staged_etc)?,
            shadow: read_regular(&staged_etc.join("shadow"))?,
            gshadow: read_regular(&staged_etc.join("gshadow"))?,
        })
    }

    fn target_users(&self) -> Vec<PasswdEntry> {
        let mut users = remap::parse_passwd(&self.target_etc.passwd);
        users.extend(remap::parse_passwd(&self.target_lib.passwd));
        users
    }

    fn target_groups(&self) -> Vec<GroupEntry> {
        let mut groups = remap::parse_group(&self.target_etc.group);
        groups.extend(remap::parse_group(&self.target_lib.group));
        groups
    }

    /// The staged system's users. `/etc` comes first, as in nsswitch.conf.
    fn staged_users(&self) -> Vec<PasswdEntry> {
        let mut users = remap::parse_passwd(&self.staged.passwd);
        users.extend(remap::parse_passwd(&self.target_lib.passwd));
        users
    }

    /// The staged system's groups, in the same order.
    fn staged_groups(&self) -> Vec<GroupEntry> {
        let mut groups = remap::parse_group(&self.staged.group);
        groups.extend(remap::parse_group(&self.target_lib.group));
        groups
    }

    /// The names that must not be added, from the table that `pick` selects:
    /// the staged system has them, or the person removed them.
    fn known<'a>(&'a self, pick: impl Fn(&'a Tables) -> &'a str) -> BTreeSet<&'a str> {
        [
            &self.staged,
            &self.target_lib,
            &self.booted_etc,
            &self.booted_lib,
        ]
        .into_iter()
        .flat_map(|tables| names(pick(tables)))
        .collect()
    }
}

/// Choose the groups to add. Each comes with the target's member list.
fn plan_groups(inputs: &Inputs, report: &mut Report) -> Vec<String> {
    let target_users = inputs.target_users();
    // A local user's primary gid is in use even when no group has it. A user
    // that the target ships with the same gid means the target's group, which
    // can be the one to add.
    let local_users = remap::parse_passwd(&inputs.staged.passwd)
        .into_iter()
        .filter(|u| {
            !target_users
                .iter()
                .any(|t| t.name == u.name && t.gid == u.gid)
        });
    let mut gids = Ids {
        used: inputs
            .staged_groups()
            .iter()
            .map(|g| g.gid)
            .chain(local_users.map(|u| u.gid))
            .collect(),
        target: inputs
            .target_groups()
            .iter()
            .map(|g| g.gid)
            .chain(target_users.iter().map(|u| u.gid))
            .collect(),
    };
    let mut known = inputs.known(|t| &t.group);
    let mut members = Vec::new();
    for line in inputs.target_etc.group.lines() {
        let Some(entry) = remap::parse_group(line).pop() else {
            continue;
        };
        let fields: Vec<&str> = line.split(':').collect();
        if entry.name == "root" || !is_system_id(entry.gid) || !known.insert(fields[0].trim()) {
            continue;
        }
        let Some(id) = gids.take(entry.gid) else {
            report.warnings.push(format!(
                "group {} was not added: gid {} is in use and no system gid is free",
                entry.name, entry.gid
            ));
            continue;
        };
        members.push(fields.get(3).copied().unwrap_or_default().to_string());
        report.groups.push(Added {
            name: entry.name,
            target_id: entry.gid,
            id,
        });
    }
    members
}

/// Choose the users to add, after [`plan_groups`]. Returns their lines.
fn plan_users(inputs: &Inputs, report: &mut Report) -> Vec<String> {
    let target_groups = inputs.target_groups();
    let mut final_gids: BTreeMap<String, u32> = BTreeMap::new();
    for group in inputs.staged_groups() {
        final_gids.entry(group.name).or_insert(group.gid);
    }
    final_gids.extend(report.groups.iter().map(|g| (g.name.clone(), g.id)));

    let mut uids = Ids {
        used: inputs.staged_users().iter().map(|u| u.uid).collect(),
        target: inputs.target_users().iter().map(|u| u.uid).collect(),
    };
    let mut known = inputs.known(|t| &t.passwd);
    let mut lines = Vec::new();
    for line in inputs.target_etc.passwd.lines() {
        let Some(entry) = remap::parse_passwd(line).pop() else {
            continue;
        };
        let fields: Vec<&str> = line.split(':').collect();
        let name = fields[0].trim();
        if name == "root" || !is_system_id(entry.uid) || !known.insert(name) {
            continue;
        }
        let &[_, _, _, _, gecos, home, shell] = fields.as_slice() else {
            report.warnings.push(format!(
                "user {name} was not added: its line in the target image is malformed"
            ));
            continue;
        };
        // The target's number means the group that the target gives it to.
        let Some(&gid) = target_groups
            .iter()
            .find(|g| g.gid == entry.gid)
            .and_then(|g| final_gids.get(&g.name))
        else {
            report.warnings.push(format!(
                "user {name} was not added: its primary group (gid {} in the target image) \
                 is not in the staged system",
                entry.gid
            ));
            continue;
        };
        let Some(uid) = uids.take(entry.uid) else {
            report.warnings.push(format!(
                "user {name} was not added: uid {} is in use and no system uid is free",
                entry.uid
            ));
            continue;
        };
        lines.push(format!("{name}:x:{uid}:{gid}:{gecos}:{home}:{shell}"));
        report.users.push(Added {
            name: name.to_string(),
            target_id: entry.uid,
            id: uid,
        });
    }
    lines
}

/// An image must not put a person's account in a group, so a new group keeps
/// only the members that are system accounts in the staged system.
fn keep_system_members(inputs: &Inputs, report: &Report, members: &mut [String]) {
    let mut final_uids: BTreeMap<String, u32> = BTreeMap::new();
    for user in inputs.staged_users() {
        final_uids.entry(user.name).or_insert(user.uid);
    }
    final_uids.extend(report.users.iter().map(|u| (u.name.clone(), u.id)));
    for list in members {
        let kept: Vec<&str> = list
            .split(',')
            .map(str::trim)
            .filter(|m| final_uids.get(*m).is_some_and(|uid| is_system_id(*uid)))
            .collect();
        *list = kept.join(",");
    }
}

/// Add the system accounts that only the target image has to `staged_etc`.
///
/// A candidate is a user or a group in the target's `usr/etc` that neither
/// `staged_etc` nor the target's `usr/lib` has. A name that the booted image
/// ships is not added, because the person removed it. Existing lines stay as
/// they are, so an added account whose id is in use gets a free one.
///
/// Every input is read before the first write: an input that cannot be read
/// is an error that leaves all files unchanged. A failed write is undone. Run
/// it after the staged deployment is finalized, because finalization merges the
/// live `/etc`.
pub fn add_missing_accounts(
    booted_root: &Path,
    staged_root: &Path,
    staged_etc: &Path,
) -> Result<Report> {
    let inputs = Inputs::read(booted_root, staged_root, staged_etc)?;
    let mut report = Report::default();
    // Groups first: a user's line needs the final gid of its group.
    let mut members = plan_groups(&inputs, &mut report);
    let passwd_lines = plan_users(&inputs, &mut report);
    keep_system_members(&inputs, &report, &mut members);

    let has_name = |file: &Option<String>, name: &str| {
        file.as_deref()
            .is_some_and(|content| names(content).any(|n| n == name))
    };
    let groups = || report.groups.iter().zip(&members);
    let group_lines: Vec<String> = groups()
        .map(|(g, members)| format!("{}:x:{}:{members}", g.name, g.id))
        .collect();
    let gshadow_lines: Vec<String> = groups()
        .filter(|(g, _)| !has_name(&inputs.gshadow, &g.name))
        .map(|(g, members)| format!("{}:!*::{members}", g.name))
        .collect();
    let shadow_lines: Vec<String> = report
        .users
        .iter()
        .filter(|u| !has_name(&inputs.shadow, &u.name))
        .map(|u| format!("{}:!*:::::::", u.name))
        .collect();

    let additions: Vec<Addition> = [
        ("group", Some(&inputs.staged.group), &group_lines),
        ("gshadow", inputs.gshadow.as_ref(), &gshadow_lines),
        ("passwd", Some(&inputs.staged.passwd), &passwd_lines),
        ("shadow", inputs.shadow.as_ref(), &shadow_lines),
    ]
    .into_iter()
    .filter(|(_, _, lines)| !lines.is_empty())
    .filter_map(|(name, content, lines)| {
        Some(Addition {
            path: staged_etc.join(name),
            text: text_to_append(content?, lines),
        })
    })
    .collect();
    append_all(&additions, |file, text| {
        file.write_all(text)?;
        // Some file systems report a full disk only here.
        file.sync_all()
    })?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    use std::path::PathBuf;

    const SOURCE_PASSWD: &str =
        "root:x:0:0:root:/root:/bin/bash\ngreetd:x:976:976::/var/lib/greetd:/sbin/nologin\n";
    const SOURCE_GROUP: &str = "root:x:0:\ngreetd:x:976:\n";
    const HUMAN_PASSWD: &str = "ana:x:1000:1000::/home/ana:/bin/bash\n";
    const HUMAN_GROUP: &str = "ana:x:1000:\n";
    const LSM_PASSWD: &str =
        "libstoragemgmt:x:976:976:daemon account for libstoragemgmt:/:/usr/sbin/nologin\n";
    const LSM_GROUP: &str = "libstoragemgmt:x:976:\n";

    struct Fixture {
        dir: tempfile::TempDir,
    }

    impl Fixture {
        /// The host's vendor files, its modified `/etc`, and a target that
        /// ships `target_passwd` and `target_group` in its own `/etc`.
        fn new(target_passwd: &str, target_group: &str) -> Self {
            let fixture = Self {
                dir: tempfile::tempdir().unwrap(),
            };
            let root = "root:x:0:0:root:/root:/bin/bash\n";
            for (path, content) in [
                ("booted/usr/etc/passwd", SOURCE_PASSWD.to_string()),
                ("booted/usr/etc/group", SOURCE_GROUP.to_string()),
                ("staged/usr/etc/passwd", format!("{root}{target_passwd}")),
                ("staged/usr/etc/group", format!("root:x:0:\n{target_group}")),
                (
                    "staged/etc/passwd",
                    format!("{SOURCE_PASSWD}{HUMAN_PASSWD}"),
                ),
                ("staged/etc/group", format!("{SOURCE_GROUP}{HUMAN_GROUP}")),
                (
                    "staged/etc/shadow",
                    "root:$6$hash:1::::::\nana:$6$hash:1::::::\n".to_string(),
                ),
                ("staged/etc/gshadow", "root:::\nana:!::\n".to_string()),
            ] {
                fixture.write(path, content);
            }
            fixture
        }

        fn path(&self, path: &str) -> PathBuf {
            self.dir.path().join(path)
        }

        fn write(&self, path: &str, content: impl AsRef<[u8]>) {
            let path = self.path(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, content).unwrap();
        }

        fn append(&self, path: &str, content: &str) {
            self.write(path, self.read(path) + content);
        }

        fn read(&self, path: &str) -> String {
            fs::read_to_string(self.path(path)).unwrap()
        }

        fn etc(&self) -> Vec<Option<Vec<u8>>> {
            ["group", "gshadow", "passwd", "shadow"]
                .iter()
                .map(|n| fs::read(self.path("staged/etc").join(n)).ok())
                .collect()
        }

        fn run(&self) -> Result<Report> {
            add_missing_accounts(
                &self.path("booted"),
                &self.path("staged"),
                &self.path("staged/etc"),
            )
        }

        fn user(&self, name: &str) -> Option<remap::PasswdEntry> {
            remap::parse_passwd(&self.read("staged/etc/passwd"))
                .into_iter()
                .find(|u| u.name == name)
        }

        fn gid(&self, name: &str) -> Option<u32> {
            remap::parse_group(&self.read("staged/etc/group"))
                .into_iter()
                .find(|g| g.name == name)
                .map(|g| g.gid)
        }
    }

    /// #531: `albacore:xfce` gives 976 to greetd, `albacore:gnome` gives it to
    /// libstoragemgmt.
    #[test]
    fn albacore_account_gets_a_free_id_and_greetd_stays() {
        let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
        let before = f.etc();
        let modes = |f: &Fixture| {
            ["group", "gshadow", "passwd", "shadow"].map(|n| {
                let m = fs::metadata(f.path("staged/etc").join(n)).unwrap();
                (m.ino(), m.mode())
            })
        };
        fs::set_permissions(
            f.path("staged/etc/shadow"),
            fs::Permissions::from_mode(0o600),
        )
        .unwrap();
        let modes_before = modes(&f);

        let report = f.run().unwrap();

        let lsm = f.user("libstoragemgmt").unwrap();
        assert_eq!((lsm.uid, Some(lsm.gid)), (999, f.gid("libstoragemgmt")));
        assert_eq!(lsm.gid, 999);
        assert_eq!(f.user("greetd").unwrap().uid, 976);
        assert_eq!(f.gid("greetd"), Some(976));
        assert!(f.read("staged/etc/passwd").ends_with(
            "libstoragemgmt:x:999:999:daemon account for libstoragemgmt:/:/usr/sbin/nologin\n"
        ));
        assert!(
            f.read("staged/etc/shadow")
                .ends_with("\nlibstoragemgmt:!*:::::::\n")
        );
        assert!(
            f.read("staged/etc/gshadow")
                .ends_with("\nlibstoragemgmt:!*::\n")
        );
        // Every old byte is still there, in the same file.
        for (old, new) in before.iter().zip(f.etc()) {
            assert!(new.unwrap().starts_with(old.as_ref().unwrap()));
        }
        assert_eq!(modes(&f), modes_before);
        let summary = report.summary().unwrap();
        assert!(summary.contains("libstoragemgmt") && summary.contains("976"));

        // A second run changes nothing.
        let after = f.etc();
        assert_eq!(f.run().unwrap(), Report::default());
        assert_eq!(f.etc(), after);
    }

    #[test]
    fn a_free_target_id_is_kept_for_uid_and_gid_separately() {
        // uid 976 is taken by greetd, gid 970 is free.
        let f = Fixture::new("lsm:x:976:970::/:/sbin/nologin\n", "lsm:x:970:\n");
        f.run().unwrap();
        assert_eq!(f.gid("lsm"), Some(970));
        let user = f.user("lsm").unwrap();
        assert_eq!((user.uid, user.gid), (999, 970));

        let f = Fixture::new("lsm:x:970:970::/:/sbin/nologin\n", "lsm:x:970:\n");
        let report = f.run().unwrap();
        assert_eq!(f.user("lsm").unwrap().uid, 970);
        assert_eq!(report.users[0].id, report.users[0].target_id);
    }

    #[test]
    fn a_new_id_avoids_the_staged_the_vendor_and_the_target_tables() {
        let f = Fixture::new(
            &format!("{LSM_PASSWD}late:x:999:999::/:/sbin/nologin\n"),
            &format!("{LSM_GROUP}late:x:999:\n"),
        );
        f.write(
            "staged/usr/lib/passwd",
            "vendor:x:998:998::/:/sbin/nologin\n",
        );
        f.write("staged/usr/lib/group", "vendor:x:998:\n");
        f.append("staged/etc/passwd", "local:x:997:997::/:/sbin/nologin\n");
        f.append("staged/etc/group", "local:x:997:\n");
        f.run().unwrap();
        assert_eq!(f.user("libstoragemgmt").unwrap().uid, 996);
        assert_eq!(f.gid("libstoragemgmt"), Some(996));
        assert_eq!(f.user("late").unwrap().uid, 999);
        assert_eq!(f.gid("late"), Some(999));
    }

    #[test]
    fn accounts_that_must_not_be_added() {
        for (label, passwd, group, extra) in [
            (
                "in the target's usr/lib",
                LSM_PASSWD,
                LSM_GROUP,
                vec![
                    ("staged/usr/lib/passwd", LSM_PASSWD),
                    ("staged/usr/lib/group", LSM_GROUP),
                ],
            ),
            (
                "removed by the person, from usr/etc",
                LSM_PASSWD,
                LSM_GROUP,
                vec![
                    ("booted/usr/etc/passwd", LSM_PASSWD),
                    ("booted/usr/etc/group", LSM_GROUP),
                ],
            ),
            (
                "removed by the person, from usr/lib",
                LSM_PASSWD,
                LSM_GROUP,
                vec![
                    ("booted/usr/lib/passwd", LSM_PASSWD),
                    ("booted/usr/lib/group", LSM_GROUP),
                ],
            ),
            (
                "human, root and overflow ids",
                "bob:x:1000:1000::/home/bob:/bin/bash\ntoor:x:0:0::/root:/bin/bash\n\
                 nobody:x:65534:65534::/:/sbin/nologin\n",
                "bob:x:1000:\ntoor:x:0:\nnobody:x:65534:\n",
                vec![],
            ),
        ] {
            let f = Fixture::new(passwd, group);
            for (path, content) in extra {
                f.write(path, content);
            }
            let before = f.etc();
            assert_eq!(f.run().unwrap(), Report::default(), "{label}");
            assert_eq!(f.etc(), before, "{label}");
        }
    }

    #[test]
    fn root_is_never_added() {
        let f = Fixture::new("", "");
        f.write("staged/etc/passwd", HUMAN_PASSWD);
        f.write("staged/etc/group", HUMAN_GROUP);
        f.write("booted/usr/etc/passwd", "");
        f.write("booted/usr/etc/group", "");
        assert_eq!(f.run().unwrap(), Report::default());
    }

    #[test]
    fn primary_group_follows_the_name_and_an_unresolved_one_skips_the_user() {
        // `shared` exists on the host with another gid; gid 555 has no name.
        let f = Fixture::new(
            "daemon1:x:971:300::/:/sbin/nologin\norphan:x:972:555::/:/sbin/nologin\n",
            "shared:x:300:\n",
        );
        f.append("staged/etc/group", "shared:x:400:\n");
        let report = f.run().unwrap();
        assert_eq!(f.user("daemon1").unwrap().gid, 400);
        assert_eq!(f.user("orphan"), None);
        assert_eq!(report.warnings.len(), 1);
        assert!(report.warnings[0].contains("orphan"));
    }

    #[test]
    fn no_free_id_skips_the_name_with_a_warning() {
        let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
        let full: String = (201..=999).map(|id| format!("g{id}:x:{id}:\n")).collect();
        f.write("staged/etc/group", full);
        let before = f.etc();
        let report = f.run().unwrap();
        // The user goes too: its group could not be added.
        assert_eq!(report.warnings.len(), 2);
        assert_eq!(f.etc(), before);
    }

    #[test]
    fn no_password_comes_from_the_image() {
        let f = Fixture::new(
            "svc:$6$image:970:970::/:/sbin/nologin\n",
            "svc:$6$image:970:\n",
        );
        f.write("staged/usr/etc/shadow", "svc:$6$image:1::::::\n");
        f.write("staged/usr/etc/gshadow", "svc:$6$image::\n");
        f.run().unwrap();
        for name in ["passwd", "group", "shadow", "gshadow"] {
            let content = f.read(&format!("staged/etc/{name}"));
            assert!(content.contains("svc:") && !content.contains("image"));
        }
    }

    #[test]
    fn a_new_group_keeps_only_system_members() {
        // An image must not put a person's account in a group.
        let f = Fixture::new(
            "svc:x:970:970::/:/sbin/nologin\n",
            "svc:x:970:greetd,ana,ghost,svc\n",
        );
        f.run().unwrap();
        assert!(
            f.read("staged/etc/group")
                .ends_with("svc:x:970:greetd,svc\n")
        );
        assert!(
            f.read("staged/etc/gshadow")
                .ends_with("svc:!*::greetd,svc\n")
        );
    }

    #[test]
    fn a_new_group_does_not_take_the_gid_of_a_local_user() {
        // `local`'s group was in the source's usr/lib only.
        let f = Fixture::new("", "lsm:x:970:\n");
        f.append("staged/etc/passwd", "local:x:500:970::/:/sbin/nologin\n");
        f.run().unwrap();
        assert_eq!(f.gid("lsm"), Some(999));

        // The target's own user means the target's group, so the id stays.
        let f = Fixture::new("lsm:x:970:970::/:/sbin/nologin\n", "lsm:x:970:\n");
        f.append("staged/etc/passwd", "lsm:x:970:970::/:/sbin/nologin\n");
        f.run().unwrap();
        assert_eq!(f.gid("lsm"), Some(970));
    }

    #[test]
    fn a_missing_shadow_is_not_created_and_a_missing_newline_is_added() {
        let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
        fs::remove_file(f.path("staged/etc/shadow")).unwrap();
        fs::remove_file(f.path("staged/etc/gshadow")).unwrap();
        f.write("staged/etc/group", "root:x:0:\ngreetd:x:976:");
        f.run().unwrap();
        assert!(!f.path("staged/etc/shadow").exists());
        assert!(!f.path("staged/etc/gshadow").exists());
        assert_eq!(
            f.read("staged/etc/group"),
            "root:x:0:\ngreetd:x:976:\nlibstoragemgmt:x:999:\n"
        );
    }

    #[test]
    fn an_unreadable_input_leaves_every_file_unchanged() {
        for path in [
            "booted/usr/etc/passwd",
            "booted/usr/etc/group",
            "booted/usr/lib/passwd",
            "staged/usr/etc/passwd",
            "staged/usr/etc/group",
            "staged/usr/lib/group",
            "staged/etc/passwd",
            "staged/etc/group",
            "staged/etc/shadow",
            "staged/etc/gshadow",
        ] {
            let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
            f.write(path, b"bad:\xff:1:1\n");
            let before = f.etc();
            assert!(f.run().is_err(), "not UTF-8: {path}");
            assert_eq!(f.etc(), before, "not UTF-8: {path}");

            // A link could lead out of the deployment, to the live /etc.
            let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
            f.write("outside", "x:x:5:5::/:/x\n");
            f.write(path, "");
            fs::remove_file(f.path(path)).unwrap();
            std::os::unix::fs::symlink(f.path("outside"), f.path(path)).unwrap();
            let before = f.etc();
            assert!(f.run().is_err(), "link: {path}");
            assert_eq!(f.etc(), before, "link: {path}");
        }
        for path in ["staged/etc/passwd", "staged/etc/group"] {
            let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
            fs::remove_file(f.path(path)).unwrap();
            let before = f.etc();
            assert!(f.run().is_err(), "missing: {path}");
            assert_eq!(f.etc(), before, "missing: {path}");
        }
        // A wrong root must not look like an image without accounts.
        for path in ["booted/usr/etc", "staged/usr/etc"] {
            let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
            fs::remove_dir_all(f.path(path)).unwrap();
            let before = f.etc();
            assert!(f.run().is_err(), "missing: {path}");
            assert_eq!(f.etc(), before, "missing: {path}");
        }
    }

    /// An image can keep its system accounts only in `usr/lib`.
    #[test]
    fn an_image_without_account_files_in_usr_etc_is_not_an_error() {
        for (label, absent, added) in [
            (
                "the target has neither",
                vec!["staged/usr/etc/passwd", "staged/usr/etc/group"],
                (0, 0),
            ),
            (
                "the target has no passwd",
                vec!["staged/usr/etc/passwd"],
                (1, 0),
            ),
            // The user's group cannot be resolved, which is one warning.
            (
                "the target has no group",
                vec!["staged/usr/etc/group"],
                (0, 0),
            ),
            (
                "the booted image has neither",
                vec!["booted/usr/etc/passwd", "booted/usr/etc/group"],
                (1, 1),
            ),
        ] {
            let f = Fixture::new(LSM_PASSWD, LSM_GROUP);
            for path in absent {
                fs::remove_file(f.path(path)).unwrap();
            }
            let before = f.etc();
            let report = f.run().unwrap_or_else(|e| panic!("{label}: {e:#}"));
            assert_eq!((report.groups.len(), report.users.len()), added, "{label}");
            if added == (0, 0) {
                assert_eq!(f.etc(), before, "{label}");
            }
        }
    }

    #[test]
    fn a_failed_write_leaves_every_file_unchanged() {
        const NAMES: [&str; 4] = ["group", "gshadow", "passwd", "shadow"];
        let additions = |f: &Fixture| {
            NAMES.map(|name| Addition {
                path: f.path("staged/etc").join(name),
                text: format!("new:{name}\n"),
            })
        };
        for failing in NAMES {
            let f = Fixture::new("", "");
            let before = f.etc();
            let error = append_all(&additions(&f), |file, text| {
                if text.ends_with(format!(":{failing}\n").as_bytes()) {
                    // A full disk: only a part of the text is written.
                    file.write_all(&text[..3])?;
                    return Err(ErrorKind::StorageFull.into());
                }
                file.write_all(text)
            })
            .unwrap_err();
            assert_eq!(f.etc(), before, "{failing}");
            let failed_path = f.path("staged/etc").join(failing);
            assert!(format!("{error:#}").contains(failed_path.to_str().unwrap()));
        }

        // A file that cannot be opened stops the step before the first write.
        let f = Fixture::new("", "");
        fs::remove_file(f.path("staged/etc/shadow")).unwrap();
        let before = f.etc();
        append_all(&additions(&f), |file, text| file.write_all(text)).unwrap_err();
        assert_eq!(f.etc(), before);
    }

    #[test]
    fn a_file_that_cannot_be_restored_is_named() {
        let f = Fixture::new("", "");
        let additions = ["group", "passwd"].map(|name| Addition {
            path: f.path("staged/etc").join(name),
            text: format!("new:{name}\n"),
        });
        let error = append_all(&additions, |file, text| {
            file.write_all(text)?;
            if text == b"new:passwd\n" {
                return Err(ErrorKind::StorageFull.into());
            }
            // A read-only handle cannot be truncated.
            *file = File::open(&additions[0].path)?;
            Ok(())
        })
        .unwrap_err();
        assert!(f.read("staged/etc/group").ends_with("new:group\n"));
        assert!(!f.read("staged/etc/passwd").contains("new:"));
        assert!(format!("{error:#}").contains(additions[0].path.to_str().unwrap()));
    }
}
