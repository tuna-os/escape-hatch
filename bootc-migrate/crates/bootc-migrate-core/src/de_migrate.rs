//! DE config stash/restore + migration hook contract (issue #68, M3 scenario
//! E: GNOME ↔ KDE user-state handling around a cross-DE re-base).
//!
//! The DE switch itself (which packages/session files land) is owned by the
//! target image; this module owns the user-state mechanics around it: moving
//! the outgoing DE's per-user config out of the way (never deleting it),
//! restoring it on a later re-base back, extracting a small best-effort
//! "portable subset" of preferences (wallpaper, dark-mode, locale, keyboard
//! layout), and running third-party hook scripts around the switch.
//!
//! Which DE a given image or host actually ships is [`crate::de_detect`]'s
//! job. What this module deliberately does **not** do is apply the portable
//! subset to the target DE: translation is opinionated and explicitly meant
//! to live in hook scripts, not the engine — this module only computes the
//! best-effort mapping as data for a hook to use.

use anyhow::{Context, Result};
use rustix::fd::{AsFd, OwnedFd};
use rustix::fs::{AtFlags, Dir, FileType, Gid, Mode, OFlags, ResolveFlags, Uid};
use rustix::io::Errno;
use serde::{Deserialize, Serialize};
use std::ffi::OsStr;
use std::fmt;
use std::fs;
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

/// A desktop environment this module knows how to stash/restore config for,
/// and that [`crate::de_detect`] knows how to identify in an image or on a
/// live root.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DesktopEnvironment {
    Gnome,
    Kde,
    Cosmic,
    Niri,
    Xfce,
}

impl fmt::Display for DesktopEnvironment {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(de_dir_name(*self))
    }
}

/// Per-user config paths (relative to `$HOME`) considered part of a DE's
/// state, per the issue's scope list. Not exhaustive — a deliberately small,
/// well-known set.
const GNOME_STASH_PATHS: &[&str] = &[
    ".config/dconf/user",
    ".config/gnome-shell",
    ".local/share/gnome-shell",
];

const KDE_STASH_PATHS: &[&str] = &[
    ".config/kdeglobals",
    ".config/kwinrc",
    ".config/plasma-org.kde.plasma.desktop-appletsrc",
    ".config/plasmarc",
    ".local/share/plasma",
];

/// COSMIC keeps each component's settings as RON files under
/// `~/.config/cosmic/<component>/` and its window/workspace state under
/// `~/.local/state/cosmic` — no single rc file to stash.
const COSMIC_STASH_PATHS: &[&str] = &[".config/cosmic", ".local/state/cosmic"];

/// niri is configured by a single KDL file in its own directory.
const NIRI_STASH_PATHS: &[&str] = &[".config/niri"];

/// XFCE's settings live in xfconf channel XML under `~/.config/xfce4`, with
/// the file manager keeping its own directory and the panel/session caches
/// under `~/.local/share/xfce4`.
const XFCE_STASH_PATHS: &[&str] = &[".config/xfce4", ".config/Thunar", ".local/share/xfce4"];

fn stash_paths(de: DesktopEnvironment) -> &'static [&'static str] {
    match de {
        DesktopEnvironment::Gnome => GNOME_STASH_PATHS,
        DesktopEnvironment::Kde => KDE_STASH_PATHS,
        DesktopEnvironment::Cosmic => COSMIC_STASH_PATHS,
        DesktopEnvironment::Niri => NIRI_STASH_PATHS,
        DesktopEnvironment::Xfce => XFCE_STASH_PATHS,
    }
}

/// One entry in a stash/restore plan: a path relative to `$HOME`, and
/// whether the source side of the move currently exists.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PlanEntry {
    pub relative_path: String,
    pub source_exists: bool,
}

/// Compute what a [`stash`] call would move, without touching the
/// filesystem beyond checking existence. `home` is the outgoing DE's user
/// home directory.
pub fn compute_stash_plan(de: DesktopEnvironment, home: &Path) -> Vec<PlanEntry> {
    stash_paths(de)
        .iter()
        .map(|p| PlanEntry {
            relative_path: (*p).to_string(),
            source_exists: home.join(p).exists(),
        })
        .collect()
}

/// Compute what a [`restore`] call would move back, given a stash root
/// previously populated by [`stash`] for `de`.
pub fn compute_restore_plan(de: DesktopEnvironment, stash_root: &Path) -> Vec<PlanEntry> {
    let de_root = stash_root.join(de_dir_name(de));
    stash_paths(de)
        .iter()
        .map(|p| PlanEntry {
            relative_path: (*p).to_string(),
            source_exists: de_root.join(p).exists(),
        })
        .collect()
}

/// The stash sub-directory (and hook-contract `REBASE_*_DE` value) for a DE.
/// Also what [`DesktopEnvironment`]'s [`fmt::Display`] renders, so the CLI,
/// the hook env, and the on-disk layout can never drift apart.
fn de_dir_name(de: DesktopEnvironment) -> &'static str {
    match de {
        DesktopEnvironment::Gnome => "gnome",
        DesktopEnvironment::Kde => "kde",
        DesktopEnvironment::Cosmic => "cosmic",
        DesktopEnvironment::Niri => "niri",
        DesktopEnvironment::Xfce => "xfce",
    }
}

/// Parse a [`DesktopEnvironment`] from its [`de_dir_name`] spelling
/// (case-insensitively) — the inverse of [`fmt::Display`], used by the CLI's
/// `--from-de`/`--to-de` and by display-manager session mapping.
pub fn parse_desktop_environment(name: &str) -> Option<DesktopEnvironment> {
    let lower = name.trim().to_ascii_lowercase();
    [
        DesktopEnvironment::Gnome,
        DesktopEnvironment::Kde,
        DesktopEnvironment::Cosmic,
        DesktopEnvironment::Niri,
        DesktopEnvironment::Xfce,
    ]
    .into_iter()
    .find(|de| de_dir_name(*de) == lower)
}

/// One human account whose per-user DE config a re-base should stash.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct UserHome {
    pub name: String,
    pub uid: u32,
    pub home: PathBuf,
}

/// Lowest uid treated as a human account. Matches `UID_MIN` in
/// `/etc/login.defs` on the Fedora-family bases this tool targets; system
/// accounts below it have no desktop config to move.
const FIRST_HUMAN_UID: u32 = 1000;

/// `nobody` — inside the human uid range on modern Fedora (systemd moved it
/// to 65534), but never an account with a real home directory.
const NOBODY_UID: u32 = 65534;

/// Login shells that mean "this account cannot log in", so it has no
/// desktop session and no DE config, whatever its uid.
const NOLOGIN_SHELLS: &[&str] = &[
    "/sbin/nologin",
    "/usr/sbin/nologin",
    "/bin/false",
    "/usr/bin/false",
];

/// Parse `/etc/passwd` content into the human accounts a cross-DE re-base
/// should stash config for: uid at or above [`FIRST_HUMAN_UID`], not
/// `nobody`, a real login shell, and an absolute home that isn't `/`.
///
/// Pure — the caller reads `/etc/passwd` (or a fixture) and hands the
/// content in. `crate::remap::parse_passwd` deliberately drops the home and
/// shell fields (it only needs ids), so this parses its own.
pub fn parse_user_homes(passwd_content: &str) -> Vec<UserHome> {
    passwd_content
        .lines()
        .filter_map(|line| {
            let mut f = line.split(':');
            let name = f.next()?.trim();
            if name.is_empty() || name.starts_with('#') {
                return None;
            }
            let _password = f.next()?;
            let uid: u32 = f.next()?.trim().parse().ok()?;
            let _gid = f.next()?;
            let _gecos = f.next()?;
            let home = f.next()?.trim();
            let shell = f.next().unwrap_or("").trim();
            if uid < FIRST_HUMAN_UID || uid == NOBODY_UID {
                return None;
            }
            if NOLOGIN_SHELLS.contains(&shell) {
                return None;
            }
            if home.is_empty() || home == "/" || !home.starts_with('/') {
                return None;
            }
            Some(UserHome {
                name: name.to_string(),
                uid,
                home: PathBuf::from(home),
            })
        })
        .collect()
}

/// Move `home`'s config for `de` under `stash_root/<de>/`, per the plan from
/// [`compute_stash_plan`]. Paths that don't exist are skipped. Uses a rename
/// (never a delete) — content is relocated, not destroyed. Returns the
/// relative paths actually moved. No-op (but still returns what *would*
/// move) when `dry_run` is set.
///
/// A path that leaves the home through a link is left where it is, with a
/// warning: see [`Place`].
pub fn stash(
    de: DesktopEnvironment,
    home: &Path,
    stash_root: &Path,
    dry_run: bool,
) -> Result<Vec<String>> {
    // No home: nothing to stash.
    let Some(home_dir) = open_dir(home)? else {
        return Ok(Vec::new());
    };
    let from = Place::home(home, &home_dir)?;
    let present = present_entries(&from, de)
        .with_context(|| format!("reading the {de} config of {}", home.display()))?;
    if dry_run || present.is_empty() {
        return Ok(present);
    }
    let to = Place::stash(home, &home_dir, stash_root, de, true)?
        .with_context(|| format!("stash dir {} is gone", stash_root.display()))?;
    move_entries(&from, &to, &present)
        .with_context(|| format!("stashing the {de} config of {}", home.display()))
}

/// Inverse of [`stash`]: move `stash_root/<de>/...` back under `home`.
pub fn restore(
    de: DesktopEnvironment,
    home: &Path,
    stash_root: &Path,
    dry_run: bool,
) -> Result<Vec<String>> {
    let home_dir = open_dir(home)?;
    let from = match &home_dir {
        Some(home_dir) => Place::stash(home, home_dir, stash_root, de, false)?,
        None => Place::outside(stash_root, de)?,
    };
    // No stash: nothing to restore.
    let Some(from) = from else {
        return Ok(Vec::new());
    };
    let present = present_entries(&from, de)
        .with_context(|| format!("reading the {de} stash in {}", stash_root.display()))?;
    if dry_run || present.is_empty() {
        return Ok(present);
    }
    let home_dir = match home_dir {
        Some(home_dir) => home_dir,
        // As before: a home that is absent is made when there is a stash
        // from another place to restore into it.
        None => {
            fs::create_dir_all(home).with_context(|| format!("creating {}", home.display()))?;
            open_dir(home)?.with_context(|| format!("{} is gone", home.display()))?
        }
    };
    let to = Place::home(home, &home_dir)?;
    move_entries(&from, &to, &present)
        .with_context(|| format!("restoring the {de} config of {}", home.display()))
}

/// The planned paths of `de` that are in `from`.
fn present_entries(from: &Place, de: DesktopEnvironment) -> Result<Vec<String>> {
    let mut present = Vec::new();
    for rel in stash_paths(de) {
        if entry_parent(from, Path::new(rel))?.is_some() {
            present.push((*rel).to_string());
        }
    }
    Ok(present)
}

/// Move each of `entries` from `from` to `to`; the ones that moved.
fn move_entries(from: &Place, to: &Place, entries: &[String]) -> Result<Vec<String>> {
    let mut moved = Vec::new();
    for rel in entries {
        if move_entry(from, to, Path::new(rel)).with_context(|| format!("moving {rel}"))? {
            moved.push(rel.clone());
        }
    }
    Ok(moved)
}

/// One side of a move: an open directory, and the path below it where the
/// planned paths start.
///
/// A home is the account's to write, so any name in it can be a link that
/// the account put there, and a re-base runs as root. Root must not follow
/// such a link out of the home: it would move a file of the account into a
/// directory of the system, or a file of another account into this stash.
///
/// So no path is resolved from `/` here. The kernel resolves each parent
/// directory from `dir` with `RESOLVE_BENEATH`: a link that stays below
/// `dir` is followed, as before, and a path that leaves `dir` is an error.
/// The entry is then moved by its name from one open directory to the other
/// and is never followed, so a directory that changes after the lookup
/// cannot change where the entry goes.
#[derive(Debug)]
struct Place {
    dir: OwnedFd,
    below: PathBuf,
    /// `dir` as a path, for messages only.
    shown: PathBuf,
}

impl Place {
    fn home(home: &Path, home_dir: &OwnedFd) -> Result<Self> {
        Ok(Self {
            dir: home_dir
                .try_clone()
                .context("duplicating the home handle")?,
            below: PathBuf::new(),
            shown: home.to_path_buf(),
        })
    }

    /// The stash of `de` under `stash_root`. A stash in the home is reached
    /// from the home, so that it cannot leave the home. Any other stash
    /// directory is the caller's own choice and is opened as given. `None`:
    /// the stash directory is absent and `create` is not set.
    fn stash(
        home: &Path,
        home_dir: &OwnedFd,
        stash_root: &Path,
        de: DesktopEnvironment,
        create: bool,
    ) -> Result<Option<Self>> {
        if let Some(below_home) = path_below(home_dir, stash_root) {
            return Ok(Some(Self {
                dir: home_dir
                    .try_clone()
                    .context("duplicating the home handle")?,
                below: below_home.join(de_dir_name(de)),
                shown: home.to_path_buf(),
            }));
        }
        if create {
            fs::create_dir_all(stash_root)
                .with_context(|| format!("creating stash dir {}", stash_root.display()))?;
        }
        Self::outside(stash_root, de)
    }

    /// A stash directory that is not in the home, opened as given.
    fn outside(stash_root: &Path, de: DesktopEnvironment) -> Result<Option<Self>> {
        Ok(open_dir(stash_root)?.map(|dir| Self {
            dir,
            below: PathBuf::from(de_dir_name(de)),
            shown: stash_root.to_path_buf(),
        }))
    }
}

const DIR_FLAGS: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::CLOEXEC);

/// Open a directory by its path. `None`: no directory is there (some
/// accounts have a home such as `/dev/null`).
fn open_dir(path: &Path) -> Result<Option<OwnedFd>> {
    match rustix::fs::open(path, DIR_FLAGS, Mode::empty()) {
        Ok(dir) => Ok(Some(dir)),
        Err(Errno::NOENT | Errno::NOTDIR) => Ok(None),
        Err(e) => Err(e).with_context(|| format!("opening {}", path.display())),
    }
}

/// `path` relative to the open home, when the home is one of its ancestors.
///
/// The ancestors are compared with the home by device and inode, shortest
/// first, so `/home/u` and `/var/home/u` are the same home. The search stops
/// at the home: nothing below it is looked at by path.
fn path_below(home_dir: &OwnedFd, path: &Path) -> Option<PathBuf> {
    let home = rustix::fs::fstat(home_dir).ok()?;
    let mut ancestors: Vec<&Path> = path.ancestors().collect();
    ancestors.reverse();
    for ancestor in ancestors {
        let Ok(meta) = fs::metadata(ancestor) else {
            continue;
        };
        if meta.dev() == home.st_dev && meta.ino() == home.st_ino {
            return path.strip_prefix(ancestor).ok().map(Path::to_path_buf);
        }
    }
    None
}

/// Open the directory `rel` below `root`, without leaving `root`. With
/// `create`, make the directories that are missing. `None`: it is not there.
fn open_beneath(root: &OwnedFd, rel: &Path, create: bool) -> rustix::io::Result<Option<OwnedFd>> {
    let rel = if rel.as_os_str().is_empty() {
        Path::new(".")
    } else {
        rel
    };
    // The kernel answers EAGAIN when a rename ran during the lookup.
    let mut tries = 0;
    let opened = loop {
        match rustix::fs::openat2(root, rel, DIR_FLAGS, Mode::empty(), ResolveFlags::BENEATH) {
            Err(Errno::AGAIN) if tries < 32 => tries += 1,
            other => break other,
        }
    };
    match opened {
        Ok(dir) => Ok(Some(dir)),
        Err(Errno::NOENT) if create => {
            let (Some(parent), Some(name)) = (rel.parent(), rel.file_name()) else {
                return Err(Errno::NOENT);
            };
            let parent = open_beneath(root, parent, true)?.ok_or(Errno::NOENT)?;
            match rustix::fs::mkdirat(&parent, name, Mode::RWXU | Mode::RWXG | Mode::RWXO) {
                Ok(()) | Err(Errno::EXIST) => {}
                Err(e) => return Err(e),
            }
            // A name that is there and is not a directory is a link that
            // points nowhere. It is not followed.
            rustix::fs::openat(&parent, name, DIR_FLAGS | OFlags::NOFOLLOW, Mode::empty()).map(Some)
        }
        Err(Errno::NOENT) => Ok(None),
        Err(e) => Err(e),
    }
}

/// The open parent directory of the entry `rel` in `place`, when the entry
/// is there. The entry itself is not followed: a link counts as an entry.
fn entry_parent(place: &Place, rel: &Path) -> Result<Option<OwnedFd>> {
    let (Some(parent), Some(name)) = (rel.parent(), rel.file_name()) else {
        return Ok(None);
    };
    let Some(dir) = open_parent(place, parent, false)? else {
        return Ok(None);
    };
    match rustix::fs::statat(&dir, name, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(_) => Ok(Some(dir)),
        Err(Errno::NOENT) => Ok(None),
        Err(e) => Err(e).with_context(|| format!("reading {}", rel.display())),
    }
}

/// Move the entry `rel` from `from` to the same path in `to`. `false`: the
/// entry is not there, or its path leaves one of the two places.
fn move_entry(from: &Place, to: &Place, rel: &Path) -> Result<bool> {
    let (Some(parent), Some(name)) = (rel.parent(), rel.file_name()) else {
        return Ok(false);
    };
    let Some(src) = entry_parent(from, rel)? else {
        return Ok(false);
    };
    let Some(dst) = open_parent(to, parent, true)? else {
        return Ok(false);
    };
    match rustix::fs::renameat(&src, name, &dst, name) {
        Ok(()) => Ok(true),
        // The two places are on different filesystems. Stash roots under
        // `~/.local/share` are normally same-fs as `$HOME`, but don't assume it.
        Err(Errno::XDEV) => {
            copy_entry(&src, &dst, name)
                .and_then(|()| remove_entry(&src, name))
                .with_context(|| format!("copying {} to another filesystem", rel.display()))?;
            Ok(true)
        }
        Err(e) => Err(e).with_context(|| format!("moving {}", rel.display())),
    }
}

/// The open parent directory of a planned path in `place`. `None`: it is
/// absent, or it is behind a link that leaves the place.
fn open_parent(place: &Place, parent: &Path, create: bool) -> Result<Option<OwnedFd>> {
    let rel = place.below.join(parent);
    match open_beneath(&place.dir, &rel, create) {
        Ok(dir) => Ok(dir),
        // What RESOLVE_BENEATH answers for a path that leaves the directory.
        // A link with an absolute target counts as one, also when the target
        // is in the directory.
        Err(Errno::XDEV) => {
            eprintln!(
                "Warning: {} leaves {} through a link; desktop config there is left where it is.",
                rel.display(),
                place.shown.display()
            );
            Ok(None)
        }
        Err(e) => Err(e).with_context(|| format!("opening {}", rel.display())),
    }
}

/// Copy the entry `name` of `src` into `dst`, which is on another
/// filesystem. A link is copied as a link and never followed; owner and mode
/// are kept. A file that is there already is replaced, as a rename does.
fn copy_entry(src: &OwnedFd, dst: &OwnedFd, name: &OsStr) -> io::Result<()> {
    let stat = rustix::fs::statat(src, name, AtFlags::SYMLINK_NOFOLLOW)?;
    match FileType::from_raw_mode(stat.st_mode) {
        FileType::Directory => {
            match rustix::fs::mkdirat(dst, name, Mode::RWXU) {
                Ok(()) | Err(Errno::EXIST) => {}
                Err(e) => return Err(e.into()),
            }
            let from = rustix::fs::openat(src, name, DIR_FLAGS | OFlags::NOFOLLOW, Mode::empty())?;
            let to = rustix::fs::openat(dst, name, DIR_FLAGS | OFlags::NOFOLLOW, Mode::empty())?;
            for child in children(&from)? {
                copy_entry(&from, &to, OsStr::from_bytes(&child))?;
            }
            keep_owner_and_mode(&from, &to)?;
        }
        FileType::RegularFile => {
            // Not blocking: the name can be a FIFO by now.
            let from = rustix::fs::openat(
                src,
                name,
                OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            if FileType::from_raw_mode(rustix::fs::fstat(&from)?.st_mode) != FileType::RegularFile {
                return Err(io::Error::other(format!(
                    "{} changed during the copy",
                    name.display()
                )));
            }
            remove_name(dst, name)?;
            let to = rustix::fs::openat(
                dst,
                name,
                OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::RUSR | Mode::WUSR,
            )?;
            let (mut from, mut to) = (fs::File::from(from), fs::File::from(to));
            io::copy(&mut from, &mut to)?;
            keep_owner_and_mode(&from, &to)?;
        }
        FileType::Symlink => {
            let target = rustix::fs::readlinkat(src, name, Vec::new())?;
            remove_name(dst, name)?;
            rustix::fs::symlinkat(target, dst, name)?;
            rustix::fs::chownat(
                dst,
                name,
                Some(Uid::from_raw(stat.st_uid)),
                Some(Gid::from_raw(stat.st_gid)),
                AtFlags::SYMLINK_NOFOLLOW,
            )?;
        }
        _ => {
            return Err(io::Error::other(format!(
                "{} is not a file, a directory or a link",
                name.display()
            )));
        }
    }
    Ok(())
}

/// Give the open copy `to` the owner and mode of the open file or directory
/// `from`. Both come from the file that gave the bytes, not from its name:
/// the name can be another file by now.
fn keep_owner_and_mode(from: impl AsFd, to: impl AsFd) -> io::Result<()> {
    let stat = rustix::fs::fstat(from)?;
    rustix::fs::fchown(
        &to,
        Some(Uid::from_raw(stat.st_uid)),
        Some(Gid::from_raw(stat.st_gid)),
    )?;
    Ok(rustix::fs::fchmod(&to, Mode::from_raw_mode(stat.st_mode))?)
}

/// The names in an open directory, without `.` and `..`.
fn children(dir: &OwnedFd) -> io::Result<Vec<Vec<u8>>> {
    let mut names = Vec::new();
    for entry in Dir::read_from(dir)? {
        let entry = entry?;
        let name = entry.file_name().to_bytes();
        if name != b"." && name != b".." {
            names.push(name.to_vec());
        }
    }
    Ok(names)
}

/// Remove a name that is not a directory. An absent name is not an error.
fn remove_name(dir: &OwnedFd, name: &OsStr) -> io::Result<()> {
    match rustix::fs::unlinkat(dir, name, AtFlags::empty()) {
        Ok(()) | Err(Errno::NOENT) => Ok(()),
        Err(e) => Err(e.into()),
    }
}

/// Remove the entry `name` of `dir` and all below it. No link is followed.
fn remove_entry(dir: &OwnedFd, name: &OsStr) -> io::Result<()> {
    match rustix::fs::unlinkat(dir, name, AtFlags::empty()) {
        // Linux answers EISDIR for a directory.
        Err(Errno::ISDIR) => {}
        other => return Ok(other?),
    }
    let sub = rustix::fs::openat(dir, name, DIR_FLAGS | OFlags::NOFOLLOW, Mode::empty())?;
    for child in children(&sub)? {
        remove_entry(&sub, OsStr::from_bytes(&child))?;
    }
    Ok(rustix::fs::unlinkat(dir, name, AtFlags::REMOVEDIR)?)
}

/// A small, explicitly best-effort subset of DE preferences considered
/// portable across GNOME ↔ KDE: wallpaper, dark-mode/accent, locale,
/// keyboard layout.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct PortableSubset {
    pub wallpaper_path: Option<String>,
    pub dark_mode: Option<bool>,
    pub accent_color: Option<String>,
    pub locale: Option<String>,
    pub keyboard_layout: Option<String>,
}

/// Extract the portable subset from a `dconf dump /` (or `dconf dump
/// /org/gnome/`) text blob. Parses `key=value` lines under the relevant
/// section headers; unrecognized keys are ignored. Best-effort: a dump
/// missing a key just leaves that field `None`.
pub fn extract_portable_subset_gnome(dconf_dump: &str) -> PortableSubset {
    let mut subset = PortableSubset::default();
    let mut section = String::new();
    for line in dconf_dump.lines() {
        let line = line.trim();
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].to_string();
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let key = key.trim();
        let value = value.trim().trim_matches('\'').to_string();
        match (section.as_str(), key) {
            ("org/gnome/desktop/background", "picture-uri") => {
                subset.wallpaper_path = Some(value);
            }
            ("org/gnome/desktop/interface", "color-scheme") => {
                subset.dark_mode = Some(value.contains("dark"));
            }
            ("org/gnome/desktop/interface", "accent-color") => {
                subset.accent_color = Some(value);
            }
            ("org/gnome/system/locale", "region") | ("org/gnome/desktop/interface", "locale") => {
                subset.locale = Some(value);
            }
            ("org/gnome/desktop/input-sources", "sources") => {
                subset.keyboard_layout = Some(value);
            }
            _ => {}
        }
    }
    subset
}

/// Render the portable subset as `kwriteconfig5` invocations that *would*
/// apply it to KDE — returned as argv vectors (data, not executed). Actually
/// running these is a hook script's job, not this module's: cross-DE
/// preference translation is opinionated and belongs outside the engine per
/// the issue's hook-contract design.
pub fn portable_subset_to_kde_kwriteconfig_args(subset: &PortableSubset) -> Vec<Vec<String>> {
    let mut cmds = Vec::new();
    let arg = |s: &str| s.to_string();
    if let Some(wallpaper) = &subset.wallpaper_path {
        cmds.push(vec![
            arg("kwriteconfig5"),
            arg("--file"),
            arg("plasma-org.kde.plasma.desktop-appletsrc"),
            arg("--group"),
            arg("Wallpaper"),
            arg("--key"),
            arg("Image"),
            wallpaper.clone(),
        ]);
    }
    if let Some(dark) = subset.dark_mode {
        cmds.push(vec![
            arg("kwriteconfig5"),
            arg("--file"),
            arg("kdeglobals"),
            arg("--group"),
            arg("General"),
            arg("--key"),
            arg("ColorScheme"),
            arg(if dark { "BreezeDark" } else { "BreezeLight" }),
        ]);
    }
    if let Some(layout) = &subset.keyboard_layout {
        cmds.push(vec![
            arg("kwriteconfig5"),
            arg("--file"),
            arg("kxkbrc"),
            arg("--group"),
            arg("Layout"),
            arg("--key"),
            arg("LayoutList"),
            layout.clone(),
        ]);
    }
    cmds
}

/// Hook contract dirs, per #68's design.
pub const PRE_SWITCH_HOOK_DIR: &str = "/usr/lib/bootc-rebase/hooks/pre-switch.d";
pub const POST_SWITCH_HOOK_DIR: &str = "/usr/lib/bootc-rebase/hooks/post-switch.d";

/// List executable regular files directly under `dir`, sorted by filename —
/// the run order a hook directory implies. Missing `dir` yields an empty
/// list (no hooks installed is the common case, not an error).
pub fn discover_hooks(dir: &Path) -> Result<Vec<PathBuf>> {
    let read_dir = match fs::read_dir(dir) {
        Ok(rd) => rd,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e).with_context(|| format!("reading hook dir {}", dir.display())),
    };
    let mut hooks = Vec::new();
    for entry in read_dir {
        let entry = entry?;
        let path = entry.path();
        let meta = fs::metadata(&path)?;
        if meta.is_file() && meta.permissions().mode() & 0o111 != 0 {
            hooks.push(path);
        }
    }
    hooks.sort();
    Ok(hooks)
}

/// Build the env vars a hook script receives, per #68's hook contract.
pub fn build_hook_env(
    from_de: DesktopEnvironment,
    to_de: DesktopEnvironment,
    stash_dir: &Path,
    home: &Path,
) -> Vec<(String, String)> {
    vec![
        (
            "REBASE_FROM_DE".to_string(),
            de_dir_name(from_de).to_string(),
        ),
        ("REBASE_TO_DE".to_string(), de_dir_name(to_de).to_string()),
        (
            "REBASE_STASH_DIR".to_string(),
            stash_dir.display().to_string(),
        ),
        ("REBASE_HOME".to_string(), home.display().to_string()),
    ]
}

/// Outcome of running one hook.
#[derive(Debug, Clone, Serialize)]
pub struct HookResult {
    pub path: String,
    pub success: bool,
    pub exit_code: Option<i32>,
}

/// Report each hook's outcome. Shared by the `de-migrate` subcommand and by
/// the re-base desktop-migration steps so both render hooks identically.
pub fn print_hook_results(results: &[HookResult]) {
    if results.is_empty() {
        println!("No hooks found.");
        return;
    }
    for r in results {
        let status = if r.success { "ok" } else { "FAILED" };
        println!("  hook {} [{status}]", r.path);
    }
}

/// Run each hook in order with the given env vars set, stopping only for
/// I/O errors spawning a hook — a hook that exits non-zero is recorded in
/// its [`HookResult`] but does not abort the remaining hooks (matches
/// kernel-install's own hook-runner semantics: one broken script shouldn't
/// block every other hook). No-op (returns an empty result per hook,
/// `success: true`) when `dry_run` is set.
pub fn run_hooks(
    hooks: &[PathBuf],
    env: &[(String, String)],
    dry_run: bool,
) -> Result<Vec<HookResult>> {
    let mut results = Vec::new();
    for hook in hooks {
        if dry_run {
            results.push(HookResult {
                path: hook.display().to_string(),
                success: true,
                exit_code: None,
            });
            continue;
        }
        let mut cmd = Command::new(hook);
        for (k, v) in env {
            cmd.env(k, v);
        }
        let status = cmd
            .status()
            .with_context(|| format!("running hook {}", hook.display()))?;
        results.push(HookResult {
            path: hook.display().to_string(),
            success: status.success(),
            exit_code: status.code(),
        });
    }
    Ok(results)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn write_file(path: &Path, content: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, content).unwrap();
    }

    #[test]
    fn stash_plan_reports_existing_and_missing_paths() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        write_file(&home.join(".config/dconf/user"), "x");
        let plan = compute_stash_plan(DesktopEnvironment::Gnome, &home);
        let dconf = plan
            .iter()
            .find(|e| e.relative_path == ".config/dconf/user")
            .unwrap();
        assert!(dconf.source_exists);
        let shell = plan
            .iter()
            .find(|e| e.relative_path == ".config/gnome-shell")
            .unwrap();
        assert!(!shell.source_exists);
    }

    #[test]
    fn stash_moves_existing_paths_and_skips_missing() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let stash_root = tmp.path().join("stash");
        write_file(&home.join(".config/dconf/user"), "gnome dconf data");

        let moved = stash(DesktopEnvironment::Gnome, &home, &stash_root, false).unwrap();

        assert_eq!(moved, vec![".config/dconf/user".to_string()]);
        assert!(!home.join(".config/dconf/user").exists());
        let stashed = stash_root.join("gnome/.config/dconf/user");
        assert_eq!(fs::read_to_string(&stashed).unwrap(), "gnome dconf data");
    }

    #[test]
    fn stash_dry_run_touches_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let stash_root = tmp.path().join("stash");
        write_file(&home.join(".config/dconf/user"), "data");

        let moved = stash(DesktopEnvironment::Gnome, &home, &stash_root, true).unwrap();

        assert_eq!(moved, vec![".config/dconf/user".to_string()]);
        assert!(
            home.join(".config/dconf/user").exists(),
            "dry-run must not move"
        );
        assert!(!stash_root.exists(), "dry-run must not create the stash");
    }

    #[test]
    fn restore_moves_stashed_paths_back() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let stash_root = tmp.path().join("stash");
        write_file(&home.join(".config/kdeglobals"), "kde data");

        stash(DesktopEnvironment::Kde, &home, &stash_root, false).unwrap();
        assert!(!home.join(".config/kdeglobals").exists());

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_root, false).unwrap();

        assert_eq!(restored, vec![".config/kdeglobals".to_string()]);
        assert_eq!(
            fs::read_to_string(home.join(".config/kdeglobals")).unwrap(),
            "kde data"
        );
    }

    #[test]
    fn stash_never_deletes_missing_source_is_noop() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let stash_root = tmp.path().join("stash");
        fs::create_dir_all(&home).unwrap();

        let moved = stash(DesktopEnvironment::Kde, &home, &stash_root, false).unwrap();
        assert!(moved.is_empty());
    }

    #[test]
    fn every_desktop_environment_has_stash_paths_and_a_round_tripping_name() {
        for de in [
            DesktopEnvironment::Gnome,
            DesktopEnvironment::Kde,
            DesktopEnvironment::Cosmic,
            DesktopEnvironment::Niri,
            DesktopEnvironment::Xfce,
        ] {
            let paths = stash_paths(de);
            assert!(!paths.is_empty(), "{de} has no stash paths");
            assert!(
                paths
                    .iter()
                    .all(|p| p.starts_with('.') && !p.contains("..")),
                "{de} stash paths must be dotfile paths relative to $HOME: {paths:?}"
            );
            assert_eq!(parse_desktop_environment(&de.to_string()), Some(de));
            assert_eq!(
                parse_desktop_environment(&de.to_string().to_uppercase()),
                Some(de)
            );
        }
        assert_eq!(parse_desktop_environment("mate"), None);
    }

    #[test]
    fn parse_user_homes_selects_only_loginable_human_accounts() {
        let passwd = "\
root:x:0:0:root:/root:/bin/bash
bin:x:1:1:bin:/bin:/sbin/nologin
nobody:x:65534:65534:Kernel Overflow User:/:/sbin/nologin
systemd-oom:x:999:999:systemd Userspace OOM Killer:/:/usr/sbin/nologin
alice:x:1000:1000:Alice:/home/alice:/bin/bash
bob:x:1001:1001:Bob:/var/home/bob:/usr/bin/zsh
locked:x:1002:1002:Locked:/home/locked:/usr/sbin/nologin
rootless:x:1003:1003:No Home::/bin/bash
# comment:x:1004:1004::/home/nope:/bin/bash
malformed-line-without-fields
";
        let homes = parse_user_homes(passwd);
        assert_eq!(
            homes,
            vec![
                UserHome {
                    name: "alice".to_string(),
                    uid: 1000,
                    home: PathBuf::from("/home/alice"),
                },
                UserHome {
                    name: "bob".to_string(),
                    uid: 1001,
                    home: PathBuf::from("/var/home/bob"),
                },
            ]
        );
    }

    #[test]
    fn stash_and_restore_round_trip_for_every_desktop_environment() {
        for de in [
            DesktopEnvironment::Gnome,
            DesktopEnvironment::Kde,
            DesktopEnvironment::Cosmic,
            DesktopEnvironment::Niri,
            DesktopEnvironment::Xfce,
        ] {
            let tmp = tempfile::tempdir().unwrap();
            let home = tmp.path().join("home");
            let stash_root = tmp.path().join("stash");
            // Populate the DE's first stash path as a file with known content.
            let first = stash_paths(de)[0];
            write_file(&home.join(first), &format!("{de} config"));

            let moved = stash(de, &home, &stash_root, false).unwrap();
            assert_eq!(moved, vec![first.to_string()], "stash plan for {de}");
            assert!(!home.join(first).exists(), "{de}: source must have moved");
            assert_eq!(
                fs::read_to_string(stash_root.join(de.to_string()).join(first)).unwrap(),
                format!("{de} config"),
                "{de}: stash must land under its own directory"
            );

            let restored = restore(de, &home, &stash_root, false).unwrap();
            assert_eq!(restored, vec![first.to_string()], "restore plan for {de}");
            assert_eq!(
                fs::read_to_string(home.join(first)).unwrap(),
                format!("{de} config"),
                "{de}: restore must put the content back"
            );
        }
    }

    /// The stash of the `rebase` flow: in the home.
    fn stash_in(home: &Path) -> PathBuf {
        home.join(".local/share/de-migrate")
    }

    fn is_empty(dir: &Path) -> bool {
        fs::read_dir(dir).unwrap().next().is_none()
    }

    #[test]
    fn a_stash_in_the_home_round_trips() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        write_file(&home.join(".config/kdeglobals"), "kde data");

        let moved = stash(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert_eq!(moved, vec![".config/kdeglobals".to_string()]);
        assert!(!home.join(".config/kdeglobals").exists());
        assert_eq!(
            fs::read_to_string(stash_in(&home).join("kde/.config/kdeglobals")).unwrap(),
            "kde data"
        );

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert_eq!(restored, vec![".config/kdeglobals".to_string()]);
        assert_eq!(
            fs::read_to_string(home.join(".config/kdeglobals")).unwrap(),
            "kde data"
        );
    }

    #[test]
    fn a_home_that_is_not_a_directory_has_nothing_to_stash() {
        let tmp = tempfile::tempdir().unwrap();
        let stash_root = tmp.path().join("stash");
        for dry_run in [true, false] {
            let moved = stash(
                DesktopEnvironment::Gnome,
                Path::new("/dev/null"),
                &stash_root,
                dry_run,
            )
            .unwrap();
            assert!(moved.is_empty());
        }
        assert!(!stash_root.exists());
    }

    #[test]
    fn stash_does_not_follow_a_link_out_of_the_home() {
        // The account puts a link on the way to its stash. Root must not
        // move the account's file through it into another directory.
        for link in [
            ".local",
            ".local/share",
            ".local/share/de-migrate",
            ".local/share/de-migrate/kde",
            ".local/share/de-migrate/kde/.config",
        ] {
            let tmp = tempfile::tempdir().unwrap();
            let home = tmp.path().join("home");
            let outside = tmp.path().join("outside");
            fs::create_dir_all(&outside).unwrap();
            write_file(&home.join(".config/kwinrc"), "of the account");
            fs::create_dir_all(home.join(link).parent().unwrap()).unwrap();
            std::os::unix::fs::symlink(&outside, home.join(link)).unwrap();

            let moved = stash(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

            assert!(moved.is_empty(), "link at {link}: {moved:?}");
            assert!(
                is_empty(&outside),
                "link at {link}: something was put outside the home"
            );
            assert_eq!(
                fs::read_to_string(home.join(".config/kwinrc")).unwrap(),
                "of the account",
                "link at {link}: the config stays where it is"
            );
        }
    }

    #[test]
    fn stash_does_not_take_config_from_outside_the_home() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let other = tmp.path().join("other");
        write_file(&other.join(".config/kdeglobals"), "of another account");
        fs::create_dir_all(&home).unwrap();
        std::os::unix::fs::symlink(other.join(".config"), home.join(".config")).unwrap();

        // A dry run and a real run say the same.
        for dry_run in [true, false] {
            let moved = stash(DesktopEnvironment::Kde, &home, &stash_in(&home), dry_run).unwrap();
            assert!(moved.is_empty(), "dry_run {dry_run}: {moved:?}");
        }

        assert_eq!(
            fs::read_to_string(other.join(".config/kdeglobals")).unwrap(),
            "of another account"
        );
        assert!(!stash_in(&home).exists(), "nothing was stashed");
    }

    #[test]
    fn restore_does_not_follow_a_link_out_of_the_home() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        let stashed = stash_in(&home).join("kde/.config/kdeglobals");
        write_file(&stashed, "stashed");
        std::os::unix::fs::symlink(&outside, home.join(".config")).unwrap();

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert!(restored.is_empty(), "{restored:?}");
        assert!(is_empty(&outside), "something was put outside the home");
        assert_eq!(fs::read_to_string(&stashed).unwrap(), "stashed");
    }

    #[test]
    fn restore_does_not_take_a_stash_from_outside_the_home() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let other = tmp.path().join("other-share");
        let theirs = other.join("de-migrate/kde/.config/kdeglobals");
        write_file(&theirs, "of another account");
        fs::create_dir_all(home.join(".local")).unwrap();
        std::os::unix::fs::symlink(&other, home.join(".local/share")).unwrap();

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert!(restored.is_empty(), "{restored:?}");
        assert_eq!(fs::read_to_string(&theirs).unwrap(), "of another account");
        assert!(!home.join(".config").exists());
    }

    #[test]
    fn the_home_by_another_path_is_still_the_home() {
        // `/home` is a link to `/var/home` on these systems, so the home and
        // the stash directory can be spelled in two ways.
        let tmp = tempfile::tempdir().unwrap();
        let real = tmp.path().join("var/home/u");
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        write_file(&real.join(".config/kwinrc"), "of the account");
        std::os::unix::fs::symlink(tmp.path().join("var/home"), tmp.path().join("home")).unwrap();
        std::os::unix::fs::symlink(&outside, real.join(".local")).unwrap();
        let home = tmp.path().join("home/u");

        let moved = stash(DesktopEnvironment::Kde, &home, &stash_in(&real), false).unwrap();

        assert!(moved.is_empty(), "{moved:?}");
        assert!(is_empty(&outside), "something was put outside the home");
    }

    #[test]
    fn a_link_that_stays_in_the_home_is_followed() {
        // A home that keeps its config in another directory of the home.
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        write_file(&home.join("dotfiles/config/kdeglobals"), "kde data");
        std::os::unix::fs::symlink("dotfiles/config", home.join(".config")).unwrap();

        let moved = stash(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert_eq!(moved, vec![".config/kdeglobals".to_string()]);
        assert!(!home.join("dotfiles/config/kdeglobals").exists());

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_in(&home), false).unwrap();

        assert_eq!(restored, vec![".config/kdeglobals".to_string()]);
        assert_eq!(
            fs::read_to_string(home.join("dotfiles/config/kdeglobals")).unwrap(),
            "kde data"
        );
    }

    #[test]
    fn an_entry_that_is_a_link_moves_as_a_link() {
        // The planned path itself can be a link (a dotfiles manager makes
        // them). The link moves; what it points to is not touched.
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path().join("home");
        let target = tmp.path().join("dotfiles/niri");
        write_file(&target.join("config.kdl"), "niri data");
        fs::create_dir_all(home.join(".config")).unwrap();
        std::os::unix::fs::symlink(&target, home.join(".config/niri")).unwrap();

        let moved = stash(DesktopEnvironment::Niri, &home, &stash_in(&home), false).unwrap();

        assert_eq!(moved, vec![".config/niri".to_string()]);
        assert!(fs::symlink_metadata(home.join(".config/niri")).is_err());
        assert_eq!(
            fs::read_link(stash_in(&home).join("niri/.config/niri")).unwrap(),
            target
        );
        assert_eq!(
            fs::read_to_string(target.join("config.kdl")).unwrap(),
            "niri data"
        );
    }

    #[test]
    fn a_stash_on_another_filesystem_is_copied_without_following_links() {
        // /dev/shm is a tmpfs of its own; the temp dir is normally not on it.
        let (Ok(shm), tmp) = (
            tempfile::tempdir_in("/dev/shm"),
            tempfile::tempdir().unwrap(),
        ) else {
            eprintln!("not run: no /dev/shm");
            return;
        };
        if fs::metadata(shm.path()).unwrap().dev() == fs::metadata(tmp.path()).unwrap().dev() {
            eprintln!("not run: the temp dir is on /dev/shm");
            return;
        }
        let home = shm.path().join("home");
        let stash_root = tmp.path().join("stash");
        let secret = tmp.path().join("secret");
        fs::write(&secret, "not for the stash").unwrap();
        let plasma = home.join(".local/share/plasma");
        write_file(&plasma.join("look/theme"), "theme");
        fs::set_permissions(plasma.join("look/theme"), fs::Permissions::from_mode(0o640)).unwrap();
        fs::set_permissions(plasma.join("look"), fs::Permissions::from_mode(0o750)).unwrap();
        std::os::unix::fs::symlink(&secret, plasma.join("link")).unwrap();

        let moved = stash(DesktopEnvironment::Kde, &home, &stash_root, false).unwrap();

        assert_eq!(moved, vec![".local/share/plasma".to_string()]);
        assert!(!plasma.exists(), "the source is gone after the copy");
        let copy = stash_root.join("kde/.local/share/plasma");
        assert_eq!(
            fs::read_to_string(copy.join("look/theme")).unwrap(),
            "theme"
        );
        let mode = |p: &Path| fs::symlink_metadata(p).unwrap().permissions().mode() & 0o7777;
        assert_eq!(mode(&copy.join("look/theme")), 0o640);
        assert_eq!(mode(&copy.join("look")), 0o750);
        assert_eq!(
            fs::read_link(copy.join("link")).unwrap(),
            secret,
            "a link is copied as a link, not as the file behind it"
        );
        assert_eq!(fs::read_to_string(&secret).unwrap(), "not for the stash");

        let restored = restore(DesktopEnvironment::Kde, &home, &stash_root, false).unwrap();

        assert_eq!(restored, vec![".local/share/plasma".to_string()]);
        assert_eq!(
            fs::read_to_string(plasma.join("look/theme")).unwrap(),
            "theme"
        );
        assert_eq!(fs::read_link(plasma.join("link")).unwrap(), secret);
        assert!(!copy.exists(), "the stash is gone after the copy back");
    }

    #[test]
    fn extract_portable_subset_parses_known_gnome_keys() {
        let dump = r#"
[org/gnome/desktop/background]
picture-uri='file:///usr/share/backgrounds/foo.jpg'

[org/gnome/desktop/interface]
color-scheme='prefer-dark'
accent-color='blue'

[org/gnome/desktop/input-sources]
sources=[('xkb', 'us')]
"#;
        let subset = extract_portable_subset_gnome(dump);
        assert_eq!(
            subset.wallpaper_path.as_deref(),
            Some("file:///usr/share/backgrounds/foo.jpg")
        );
        assert_eq!(subset.dark_mode, Some(true));
        assert_eq!(subset.accent_color.as_deref(), Some("blue"));
        assert_eq!(subset.keyboard_layout.as_deref(), Some("[('xkb', 'us')]"));
    }

    #[test]
    fn extract_portable_subset_missing_keys_are_none() {
        let subset = extract_portable_subset_gnome("[org/gnome/desktop/background]\n");
        assert_eq!(subset.wallpaper_path, None);
        assert_eq!(subset.dark_mode, None);
    }

    #[test]
    fn portable_subset_kde_args_only_emitted_for_present_fields() {
        let subset = PortableSubset {
            wallpaper_path: Some("/tmp/wall.jpg".to_string()),
            ..Default::default()
        };
        let cmds = portable_subset_to_kde_kwriteconfig_args(&subset);
        assert_eq!(cmds.len(), 1);
        assert!(cmds[0].contains(&"plasma-org.kde.plasma.desktop-appletsrc".to_string()));
    }

    #[test]
    fn discover_hooks_lists_only_executable_files_sorted() {
        let tmp = tempfile::tempdir().unwrap();
        let hooks_dir = tmp.path().join("hooks.d");
        fs::create_dir_all(&hooks_dir).unwrap();

        let exec_hook = hooks_dir.join("20-second.sh");
        fs::write(&exec_hook, "#!/bin/sh\ntrue\n").unwrap();
        let mut perms = fs::metadata(&exec_hook).unwrap().permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&exec_hook, perms).unwrap();

        let exec_hook_first = hooks_dir.join("10-first.sh");
        fs::write(&exec_hook_first, "#!/bin/sh\ntrue\n").unwrap();
        let mut perms = fs::metadata(&exec_hook_first).unwrap().permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&exec_hook_first, perms).unwrap();

        let non_exec = hooks_dir.join("README");
        fs::write(&non_exec, "not a hook").unwrap();

        let hooks = discover_hooks(&hooks_dir).unwrap();
        assert_eq!(hooks, vec![exec_hook_first, exec_hook]);
    }

    #[test]
    fn discover_hooks_missing_dir_is_empty_not_error() {
        let tmp = tempfile::tempdir().unwrap();
        let hooks = discover_hooks(&tmp.path().join("does-not-exist")).unwrap();
        assert!(hooks.is_empty());
    }

    #[test]
    fn build_hook_env_contains_contract_vars() {
        let env = build_hook_env(
            DesktopEnvironment::Gnome,
            DesktopEnvironment::Kde,
            Path::new("/stash"),
            Path::new("/home/user"),
        );
        assert!(env.contains(&("REBASE_FROM_DE".to_string(), "gnome".to_string())));
        assert!(env.contains(&("REBASE_TO_DE".to_string(), "kde".to_string())));
        assert!(env.contains(&("REBASE_STASH_DIR".to_string(), "/stash".to_string())));
    }

    #[test]
    fn run_hooks_dry_run_executes_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let hook = tmp.path().join("hook.sh");
        // A script that would fail loudly if actually run.
        fs::write(&hook, "#!/bin/sh\nexit 1\n").unwrap();
        let mut perms = fs::metadata(&hook).unwrap().permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&hook, perms).unwrap();

        let results = run_hooks(&[hook], &[], true).unwrap();
        assert_eq!(results.len(), 1);
        assert!(results[0].success);
    }

    #[test]
    fn run_hooks_records_failure_but_continues() {
        let tmp = tempfile::tempdir().unwrap();
        let failing = tmp.path().join("10-fail.sh");
        fs::write(&failing, "#!/bin/sh\nexit 3\n").unwrap();
        fs::set_permissions(&failing, fs::Permissions::from_mode(0o755)).unwrap();
        let passing = tmp.path().join("20-pass.sh");
        fs::write(&passing, "#!/bin/sh\nexit 0\n").unwrap();
        fs::set_permissions(&passing, fs::Permissions::from_mode(0o755)).unwrap();

        let results = run_hooks(&[failing, passing], &[], false).unwrap();

        assert_eq!(results.len(), 2);
        assert!(!results[0].success);
        assert_eq!(results[0].exit_code, Some(3));
        assert!(results[1].success);
    }
}
