//! Phase 2: pull the target OCI image into the composefs repository.

use super::*;
use crate::image_signature::VerifiedTarget;

// ---- Phase 2 ----

/// A target image resolved to the platform-specific manifest that Phase 2
/// pulled. `image_reference` is immutable and is used for all content reads
/// during this migration; `target_image` remains the mutable origin reference
/// recorded for future bootc upgrades.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PulledImage {
    pub image_reference: String,
    pub manifest_digest: String,
    pub config_digest: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct ResolvedTargetImage {
    image_reference: String,
    manifest_digest: String,
}

pub fn phase2_pull_image(
    store: &dyn crate::composefs::ComposefsStore,
    target: &VerifiedTarget,
    dry_run: bool,
) -> Result<PulledImage> {
    phase2_pull_image_with_resolver(store, target, dry_run, refresh_target_image)
}

fn phase2_pull_image_with_resolver(
    store: &dyn crate::composefs::ComposefsStore,
    target: &VerifiedTarget,
    dry_run: bool,
    resolve_target: impl FnOnce(&str) -> Result<ResolvedTargetImage>,
) -> Result<PulledImage> {
    let target_image = target.follow.as_str();
    println!("=== Phase 2: Pulling OCI image ===");

    if dry_run {
        println!("[DRY RUN] Would pull image: {}", target_image);
        return Ok(PulledImage {
            image_reference: target_image.to_string(),
            manifest_digest: "dry-run-manifest".into(),
            config_digest: "dry-run-config".into(),
        });
    }

    // The delegated legacy cfs path imports from containers-storage:. Refresh
    // first, then pin it to the selected platform manifest so that the cfs
    // rootfs, /etc merge, and boot artifacts cannot come from different tag
    // generations. It pulls the build whose signature was checked before the
    // migration changed anything, never the tag.
    let resolved = resolve_target(&target.pinned)
        .context("failed to refresh and resolve the target image before ComposeFS import")?;
    println!("Pulling target image: {}...", resolved.image_reference);
    let pull_output = store
        .pull_image(target_image, &resolved.image_reference)
        .context("failed to pull OCI image")?;

    let (manifest_opt, config_opt) = parse_pull_digests(&pull_output);
    if let Some(manifest_digest) = manifest_opt
        && manifest_digest != resolved.manifest_digest
    {
        anyhow::bail!(
            "ComposeFS pulled manifest {manifest_digest}, but podman resolved \
             {} to {}. Refusing to mix image generations",
            target_image,
            resolved.manifest_digest
        );
    }

    let config_digest = config_opt.unwrap_or_default();
    println!(
        "Target image pulled. Manifest: {}, Config: {}",
        resolved.manifest_digest, config_digest
    );
    Ok(PulledImage {
        image_reference: resolved.image_reference,
        manifest_digest: resolved.manifest_digest,
        config_digest,
    })
}

/// The external world Phase 2's podman steps touch: environment, processes and
/// the registry pull. Tests replace it to drive the decision paths.
trait PodmanHost {
    fn env(&self, key: &str) -> Option<String>;
    /// Run `argv`; the trimmed stdout when it exits successfully.
    fn capture(&self, argv: &[String]) -> Option<String>;
    /// Run `save | load`; the stdout of `load` when both exit successfully.
    /// `owner` is the `(uid, gid)` that `save` runs as: the pipe between the two
    /// commands is handed to it, so that `save` can reopen its own stdout.
    fn save_load(&self, save: &[String], load: &[String], owner: (u32, u32)) -> Option<String>;
    /// `podman pull --policy always <image>` into root's store.
    fn pull(&self, image: &str) -> Result<()>;
}

#[derive(Debug)]
struct SystemHost;

/// Commands run from `/`: the migration may be started from a directory the
/// invoking user cannot enter (`runuser` keeps root's working directory), and
/// they never read the terminal.
fn system_command(argv: &[String]) -> Option<Command> {
    use std::process::Stdio;
    let (program, args) = argv.split_first()?;
    let mut cmd = Command::new(program);
    cmd.args(args).current_dir("/").stdin(Stdio::null());
    Some(cmd)
}

/// `save ok`, `load exit status: 1`, or `save not waited for`.
fn describe_exit(what: &str, status: Option<&std::process::ExitStatus>) -> String {
    match status {
        Some(s) if s.success() => format!("{what} ok"),
        Some(s) => format!("{what} {s}"),
        None => format!("{what} status unknown"),
    }
}

impl PodmanHost for SystemHost {
    fn env(&self, key: &str) -> Option<String> {
        std::env::var(key).ok()
    }

    fn capture(&self, argv: &[String]) -> Option<String> {
        let out = system_command(argv)?.output().ok()?;
        if !out.status.success() {
            // Callers fall back on failure; leave a trace of why.
            eprintln!(
                "`{}` failed ({}): {}",
                argv.join(" "),
                out.status,
                String::from_utf8_lossy(&out.stderr).trim()
            );
            return None;
        }
        Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
    }

    fn save_load(&self, save: &[String], load: &[String], owner: (u32, u32)) -> Option<String> {
        use std::process::Stdio;
        let joined = || format!("{} | {}", save.join(" "), load.join(" "));
        // `podman save` without `-o` writes to `/dev/stdout`, which it reopens
        // by path. Reopening a pipe needs write access to its inode, and a
        // pipe that root made belongs to root, so `save` running as the user
        // fails with EACCES. Make the pipe the user's. Nothing touches the disk.
        let (read_end, write_end) = match rustix::pipe::pipe() {
            Ok(ends) => ends,
            Err(e) => {
                eprintln!("`{}` could not start: pipe: {e}", joined());
                return None;
            }
        };
        if let Err(e) = std::os::unix::fs::fchown(&write_end, Some(owner.0), Some(owner.1)) {
            eprintln!(
                "`{}` could not start: giving the pipe to {}:{}: {e}",
                joined(),
                owner.0,
                owner.1
            );
            return None;
        }
        let mut saver_cmd = system_command(save)?;
        saver_cmd.stdout(Stdio::from(write_end));
        let spawned = saver_cmd.spawn();
        // Drop the command now: it holds the last write end in this process, and
        // the loader sees end of input only when the saver holds the only one.
        drop(saver_cmd);
        let mut saver = match spawned {
            Ok(child) => child,
            Err(e) => {
                eprintln!("`{}` could not start: {e}", save.join(" "));
                return None;
            }
        };
        let loaded = match system_command(load) {
            Some(mut cmd) => cmd.stdin(Stdio::from(read_end)).output(),
            None => {
                drop(read_end);
                let _ = saver.wait();
                return None;
            }
        };
        let saved = saver.wait();
        let loaded = match loaded {
            Ok(out) => out,
            Err(e) => {
                eprintln!("`{}` could not start: {e}", load.join(" "));
                return None;
            }
        };
        let saved_ok = saved.as_ref().is_ok_and(|s| s.success());
        if !loaded.status.success() || !saved_ok {
            // The saver's own stderr went to ours; add both exit statuses and the
            // loader's stderr.
            eprintln!(
                "`{}` failed ({}, {}): {}",
                joined(),
                describe_exit("save", saved.as_ref().ok()),
                describe_exit("load", Some(&loaded.status)),
                String::from_utf8_lossy(&loaded.stderr).trim()
            );
            return None;
        }
        Some(String::from_utf8_lossy(&loaded.stdout).trim().to_string())
    }

    fn pull(&self, image: &str) -> Result<()> {
        let output = Command::new("podman")
            .args(["pull", "--policy", "always", image])
            .output()
            .context("failed to execute podman pull")?;
        if !output.status.success() {
            anyhow::bail!(
                "podman could not refresh {image}: {}. Refusing to use a \
                 potentially stale local image",
                String::from_utf8_lossy(&output.stderr).trim()
            );
        }
        Ok(())
    }
}

/// Pull the target with an explicit always policy, then resolve the
/// exact platform manifest that podman selected. Failing here is intentional:
/// using an older local tag after a failed refresh can create a rootfs from one
/// image generation and boot artifacts from another.
fn refresh_target_image(target_image: &str) -> Result<ResolvedTargetImage> {
    refresh_target_image_with(&SystemHost, target_image)
}

fn refresh_target_image_with(
    host: &dyn PodmanHost,
    target_image: &str,
) -> Result<ResolvedTargetImage> {
    let podman_image = target_image
        .strip_prefix("docker://")
        .unwrap_or(target_image);
    let transferred = match (pinned_digest(podman_image), invoking_user(host)) {
        (Some(digest), Some(user)) => {
            try_rootless_transfer(host, &user, podman_image, digest).map(|_| digest.to_string())
        }
        _ => None,
    };
    // The copy in root's store carries a digest that podman re-encoded, which
    // no registry serves. The composefs backends pull the returned reference
    // from the registry, so it keeps the verified pinned digest.
    let manifest_digest = match transferred {
        Some(verified_digest) => verified_digest,
        None => {
            host.pull(podman_image)?;
            podman_manifest_digest(host, podman_image).ok_or_else(|| {
                anyhow!(
                    "podman refreshed {podman_image}, but did not report a valid platform manifest digest"
                )
            })?
        }
    };
    let image_reference = pin_image_reference(podman_image, &manifest_digest)?;
    println!("Image refreshed in podman storage: {image_reference}");
    Ok(ResolvedTargetImage {
        image_reference,
        manifest_digest,
    })
}

/// The digest of a reference that is already pinned (`name@sha256:…`).
fn pinned_digest(image: &str) -> Option<&str> {
    image
        .split_once('@')
        .map(|(_, digest)| digest)
        .filter(|digest| is_sha256_digest(digest))
}

/// The unprivileged account that started the migration, with what rootless
/// podman needs to find its store.
#[derive(Debug, Clone, PartialEq, Eq)]
struct RootlessUser {
    name: String,
    uid: u32,
    gid: u32,
    home: String,
}

/// A login name that is safe to put in `user@localhost::image` and in
/// `runuser -u`: it starts with a letter or `_`, so it is neither numeric
/// (`0`) nor option-like (`-x`), and has no whitespace or separators.
fn is_plain_user_name(name: &str) -> bool {
    let mut chars = name.chars();
    chars
        .next()
        .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && name.len() <= 64
        && chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.'))
}

/// Parse a `getent passwd` line into an account that is not root.
fn parse_rootless_user(line: &str) -> Option<RootlessUser> {
    let f: Vec<&str> = line.trim().split(':').collect();
    let (name, uid, gid, home) = (
        *f.first()?,
        f.get(2)?.parse::<u32>().ok()?,
        f.get(3)?.parse::<u32>().ok()?,
        *f.get(5)?,
    );
    (is_plain_user_name(name) && uid != 0 && home.starts_with('/') && !home.contains('\0')).then(
        || RootlessUser {
            name: name.to_string(),
            uid,
            gid,
            home: home.to_string(),
        },
    )
}

/// The unprivileged user that started the migration through pkexec
/// (`PKEXEC_UID`, which the desktop app uses) or sudo (`SUDO_USER`), resolved
/// through the account database. Root, unknown and odd names give `None`.
fn invoking_user(host: &dyn PodmanHost) -> Option<RootlessUser> {
    let (key, expect_uid) = if let Some(uid) = host.env("PKEXEC_UID") {
        let parsed = (!uid.is_empty() && uid.bytes().all(|b| b.is_ascii_digit()))
            .then(|| uid.parse::<u32>().ok())
            .flatten()?;
        (uid, Some(parsed))
    } else {
        let name = host.env("SUDO_USER")?;
        if !is_plain_user_name(&name) {
            return None;
        }
        (name, None)
    };
    let line = host.capture(&["getent".into(), "passwd".into(), key.clone()])?;
    let user = parse_rootless_user(&line)?;
    match expect_uid {
        Some(uid) => (user.uid == uid).then_some(user),
        None => (user.name == key).then_some(user),
    }
}

/// `podman <args>` in the user's own environment. `runuser` keeps root's
/// `HOME` and `XDG_RUNTIME_DIR`, which send rootless podman to `/root`, and
/// root's `USER` and `LOGNAME` (sudo and pkexec set them to root). Rootless
/// podman reads `USER` to look up the subordinate ID ranges for its user
/// namespace, so a root `USER` makes it map the wrong or no ranges, and
/// `podman save` cannot read the layers in the user's store.
fn run_as_user(user: &RootlessUser, podman_args: &[&str]) -> Vec<String> {
    [
        "runuser",
        "-u",
        &user.name,
        "--",
        "env",
        &format!("HOME={}", user.home),
        &format!("XDG_RUNTIME_DIR=/run/user/{}", user.uid),
        &format!("USER={}", user.name),
        &format!("LOGNAME={}", user.name),
        "podman",
    ]
    .into_iter()
    .chain(podman_args.iter().copied())
    .map(String::from)
    .collect()
}

/// `podman image scp` from the user's rootless store to root's store.
/// `setsid --wait` detaches the controlling terminal, so the `ssh` that podman
/// starts fails at once instead of prompting on `/dev/tty` for a host key or
/// password, and the caller falls back to save | load.
fn scp_command(user: &RootlessUser, image: &str) -> Vec<String> {
    ["setsid", "--wait", "podman", "image", "scp"]
        .into_iter()
        .map(String::from)
        .chain([format!("{}@localhost::{image}", user.name)])
        .collect()
}

/// Fallback: `podman save` in the user's store, piped into a rootful `podman load`.
fn save_load_commands(user: &RootlessUser, image: &str) -> (Vec<String>, Vec<String>) {
    (
        run_as_user(user, &["save", "--format", "oci-archive", image]),
        vec!["podman".into(), "load".into()],
    )
}

fn rootless_digest_matches(reported: &str, pinned: &str) -> bool {
    is_sha256_digest(pinned) && reported.trim() == pinned
}

/// The image `podman load` (or `image scp`) reports on stdout:
/// `Loaded image: <name or id>`. `None` unless exactly one is named.
fn parse_loaded_image(output: &str) -> Option<String> {
    let list = output.lines().rev().find_map(|line| {
        let line = line.trim();
        line.strip_prefix("Loaded image:")
            .or_else(|| line.strip_prefix("Loaded image(s):"))
    })?;
    let mut refs = list.split(',').map(str::trim).filter(|r| !r.is_empty());
    let one = refs.next()?;
    (refs.next().is_none() && !one.contains(char::is_whitespace) && !one.starts_with('-'))
        .then(|| one.to_string())
}

/// Best-effort removal of an image a failed transfer left in root's store.
/// Without `--force`, so an image that a container uses is kept.
fn discard_from_root(host: &dyn PodmanHost, refs: &[&str]) {
    for r in refs {
        let _ = host.capture(&["podman".into(), "rmi".into(), (*r).into()]);
    }
}

/// An image ID: the lowercase hex of the SHA-256 of the image config, as
/// `podman image inspect --format '{{.Id}}'` prints it.
fn is_image_id(id: &str) -> bool {
    id.len() == 64 && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// The manifest digest of the image with this ID in root's store, when the ID
/// is exactly `image_id`.
fn root_digest_of_id(host: &dyn PodmanHost, image_id: &str) -> Option<String> {
    let out = host.capture(&[
        "podman".into(),
        "image".into(),
        "inspect".into(),
        "--format".into(),
        "{{.Id}} {{.Digest}}".into(),
        image_id.into(),
    ])?;
    let mut fields = out.split_whitespace();
    let (id, digest) = (fields.next()?, fields.next()?);
    (id == image_id && is_sha256_digest(digest)).then(|| digest.to_string())
}

/// After a transfer, root's store must hold the image with ID `image_id`, and
/// `name@digest` must resolve to it. Returns that manifest digest.
///
/// The digest is not the pinned one: `podman save | load` and `image scp`
/// re-encode the manifest (podman-image-scp(1): digest references to the
/// original blobs are not preserved). The image ID is kept, and it is the
/// digest of the config that the verified manifest names, with the layer
/// digests inside it that the load checks. An untagged archive loads without a
/// `name@digest` entry, so the image is given a tag in the repository of
/// `image`, which makes `name@digest` resolve. Anything else is removed again
/// and refused.
fn verify_transfer(
    host: &dyn PodmanHost,
    image: &str,
    image_id: &str,
    transfer_out: &str,
) -> Option<String> {
    let Some(root_digest) = root_digest_of_id(host, image_id) else {
        eprintln!("root's store has no image with ID {image_id} after the transfer");
        // Not the image that was asked for, or nothing: drop what was loaded.
        if let Some(loaded) = parse_loaded_image(transfer_out) {
            discard_from_root(host, &[&loaded]);
        }
        return None;
    };
    let resolves = |host: &dyn PodmanHost, reference: &str| {
        podman_manifest_digest(host, reference).as_deref() == Some(root_digest.as_str())
    };
    let Ok(pinned_ref) = pin_image_reference(image, &root_digest) else {
        discard_from_root(host, &[image_id]);
        return None;
    };
    if resolves(host, &pinned_ref) {
        return Some(root_digest);
    }
    let tag = pinned_ref.split_once('@').map(|(repo, _)| {
        let short = image_id.get(..12).unwrap_or(image_id);
        format!("{repo}:tunaos-migrate-{short}")
    });
    if let Some(tag) = tag {
        let tagged = host
            .capture(&["podman".into(), "tag".into(), image_id.into(), tag.clone()])
            .is_some();
        if tagged && resolves(host, &pinned_ref) {
            return Some(root_digest);
        }
        discard_from_root(host, &[&tag]);
    }
    eprintln!("{pinned_ref} does not resolve to image {image_id} in root's store after tagging");
    discard_from_root(host, &[image_id]);
    None
}

/// Copy `image` from the invoking user's rootless store into root's store when
/// the rootless copy has exactly the signature-verified pinned digest. Returns
/// the manifest digest of root's copy, which has the same image ID, only when
/// root's store then holds that image; the caller pulls from the registry
/// otherwise.
fn try_rootless_transfer(
    host: &dyn PodmanHost,
    user: &RootlessUser,
    image: &str,
    pinned: &str,
) -> Option<String> {
    let inspected = host.capture(&run_as_user(
        user,
        &[
            "image",
            "inspect",
            "--format",
            "{{.Digest}} {{.Id}} {{.Size}}",
            image,
        ],
    ))?;
    let mut fields = inspected.split_whitespace();
    if !fields
        .next()
        .is_some_and(|d| rootless_digest_matches(d, pinned))
    {
        println!(
            "{}'s rootless copy of {image} is not the verified build; pulling from the registry",
            user.name
        );
        return None;
    }
    let Some(image_id) = fields.next().filter(|id| is_image_id(id)) else {
        println!(
            "{}'s rootless copy of {image} has no usable image ID; pulling from the registry",
            user.name
        );
        return None;
    };
    if let Some(size) = fields.next().and_then(|s| s.parse::<u64>().ok()) {
        println!(
            "Found {image} in {}'s rootless podman store (~{:.1} GB); copying it instead of pulling",
            user.name,
            size as f64 / 1e9
        );
    }
    let copied = |how: &str, root_digest: &str| {
        println!(
            "Copied the image into the rootful store with {how}; skipping the registry pull \
             (image ID {image_id}, manifest {root_digest} after podman re-encoded it)"
        );
    };
    if let Some(out) = host.capture(&scp_command(user, image))
        && let Some(root_digest) = verify_transfer(host, image, image_id, &out)
    {
        copied("podman image scp", &root_digest);
        return Some(root_digest);
    }
    let (save, load) = save_load_commands(user, image);
    if let Some(out) = host.save_load(&save, &load, (user.uid, user.gid))
        && let Some(root_digest) = verify_transfer(host, image, image_id, &out)
    {
        copied("podman save | podman load", &root_digest);
        return Some(root_digest);
    }
    println!("Could not reuse the rootless image; pulling from the registry");
    None
}

/// Convert a tag or existing digest reference into an immutable registry
/// reference. The result deliberately has no transport prefix so it can be
/// used by both podman and `containers-storage:`.
fn pin_image_reference(image: &str, manifest_digest: &str) -> Result<String> {
    if !is_sha256_digest(manifest_digest) {
        anyhow::bail!("invalid OCI manifest digest {manifest_digest:?}");
    }
    let image = image.strip_prefix("docker://").unwrap_or(image);
    if image.contains("://") {
        anyhow::bail!("unsupported image transport in {image:?}");
    }
    let name = image.split_once('@').map_or(image, |(name, _)| name);
    let without_tag = match (name.rfind(':'), name.rfind('/')) {
        (Some(colon), Some(slash)) if colon > slash => &name[..colon],
        (Some(colon), None) => &name[..colon],
        _ => name,
    };
    if without_tag.is_empty() {
        anyhow::bail!("invalid image reference {image:?}");
    }
    Ok(format!("{without_tag}@{manifest_digest}"))
}

fn is_sha256_digest(digest: &str) -> bool {
    let Some(hex) = digest.strip_prefix("sha256:") else {
        return false;
    };
    hex.len() == 64 && hex.bytes().all(|byte| byte.is_ascii_hexdigit())
}

/// Parse `bootc internals cfs oci pull` stdout into `(manifest_digest, config_digest)`.
///
/// Handles the 1.13.0 format that prints only `config <sha256>` + `verity <hash>`
/// (no `manifest` line). Critically, never yields a multi-line `manifest_digest` —
/// a newline in that value corrupts the deployment `.origin` ini and breaks
/// `bootc status`. The config digest falls back to the first `sha256:` token.
pub(crate) fn parse_pull_digests(pull_output: &str) -> (Option<String>, Option<String>) {
    let mut manifest = None;
    let mut config = None;
    for line in pull_output.lines() {
        let t = line.trim();
        if let Some(r) = t.strip_prefix("manifest ") {
            manifest = Some(r.trim().to_string());
        } else if let Some(r) = t.strip_prefix("config ") {
            config = Some(r.trim().to_string());
        }
    }
    // A valid digest is a single non-empty token; reject anything else.
    let manifest = manifest.filter(|m| !m.is_empty() && !m.contains(char::is_whitespace));
    let config = config
        .filter(|c| !c.is_empty() && !c.contains(char::is_whitespace))
        .or_else(|| {
            pull_output
                .split_whitespace()
                .find(|x| x.starts_with("sha256:"))
                .map(String::from)
        });
    (manifest, config)
}

/// Read the OCI manifest digest (`sha256:…`) of an image in root's store via
/// `podman image inspect`. Returns None if podman/the image is unavailable.
fn podman_manifest_digest(host: &dyn PodmanHost, image: &str) -> Option<String> {
    let d = host.capture(&[
        "podman".into(),
        "image".into(),
        "inspect".into(),
        "--format".into(),
        "{{.Digest}}".into(),
        image.into(),
    ])?;
    is_sha256_digest(&d).then_some(d)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::collections::HashMap;

    const MANIFEST: &str =
        "sha256:0000000000000000000000000000000000000000000000000000000000000000";

    fn target() -> VerifiedTarget {
        VerifiedTarget {
            follow: "example.invalid/mock:latest".into(),
            pinned: format!("example.invalid/mock@{MANIFEST}"),
        }
    }

    #[test]
    fn parse_pull_digests_kanpur_format_no_manifest_line() {
        // bootc 1.13.0: config + verity, no "manifest" line. The old code used the
        // whole multi-line output as manifest_digest, corrupting the .origin ini.
        let out = "config sha256:39f5731c23efd9\nverity b0e7a7dabb84cb9d";
        let (manifest, config) = parse_pull_digests(out);
        // No usable manifest digest from this output (caller falls back to podman).
        assert_eq!(manifest, None);
        // Config digest is parsed clean and single-line.
        assert_eq!(config.as_deref(), Some("sha256:39f5731c23efd9"));
    }

    #[test]
    fn parse_pull_digests_with_manifest_line() {
        let out = "manifest sha256:aaa\nconfig sha256:bbb\nverity ccc";
        let (manifest, config) = parse_pull_digests(out);
        assert_eq!(manifest.as_deref(), Some("sha256:aaa"));
        assert_eq!(config.as_deref(), Some("sha256:bbb"));
    }

    #[test]
    fn parse_pull_digests_single_line_fallback() {
        // Single bare digest line → config via the sha256: token fallback.
        let (manifest, config) = parse_pull_digests("sha256:deadbeef");
        assert_eq!(manifest, None);
        assert_eq!(config.as_deref(), Some("sha256:deadbeef"));
    }

    #[test]
    fn parse_pull_digests_never_returns_multiline() {
        // Even a malformed multi-token "manifest" line must be rejected, never
        // passed through to corrupt the .origin ini.
        let (manifest, _) = parse_pull_digests("manifest sha256:x extra junk");
        assert_eq!(manifest, None);
    }

    #[test]
    fn pin_image_reference_replaces_a_tag_but_preserves_a_registry_port() {
        let digest = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
        assert_eq!(
            pin_image_reference("ghcr.io/projectbluefin/dakota-nvidia:testing", digest).unwrap(),
            format!("ghcr.io/projectbluefin/dakota-nvidia@{digest}")
        );
        assert_eq!(
            pin_image_reference("docker://localhost:5000/ns/image:testing", digest).unwrap(),
            format!("localhost:5000/ns/image@{digest}")
        );
        assert_eq!(
            pin_image_reference(
                "ghcr.io/projectbluefin/dakota-nvidia@sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
                digest
            )
            .unwrap(),
            format!("ghcr.io/projectbluefin/dakota-nvidia@{digest}")
        );
    }

    #[test]
    fn phase2_pulls_and_imports_the_checked_build_and_not_the_tag() {
        use crate::composefs::MockComposefsStore;
        let store = MockComposefsStore::default();
        let result = phase2_pull_image_with_resolver(&store, &target(), false, |image| {
            assert_eq!(image, target().pinned);
            Ok(ResolvedTargetImage {
                image_reference: image.into(),
                manifest_digest: MANIFEST.into(),
            })
        })
        .unwrap();
        assert_eq!(result.manifest_digest, MANIFEST);
        assert!(result.config_digest.starts_with("sha256:1111"));
        let calls = store.calls.lock().unwrap();
        assert_eq!(
            calls.as_slice(),
            [format!("pull_image {}", target().pinned)]
        );
    }

    #[test]
    fn phase2_dry_run_does_not_resolve_or_pull() {
        use crate::composefs::MockComposefsStore;
        let store = MockComposefsStore::default();
        let result = phase2_pull_image_with_resolver(&store, &target(), true, |_| {
            panic!("dry run must not resolve the target image")
        })
        .unwrap();
        assert_eq!(result.image_reference, "example.invalid/mock:latest");
        assert!(store.calls.lock().unwrap().is_empty());
    }

    #[test]
    fn phase2_rejects_a_store_manifest_from_another_generation() {
        use crate::composefs::MockComposefsStore;
        let store = MockComposefsStore::default();
        let result = phase2_pull_image_with_resolver(&store, &target(), false, |_| {
            Ok(ResolvedTargetImage {
                    image_reference: "example.invalid/mock@sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff".into(),
                    manifest_digest: "sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff".into(),
                })
        });
        assert!(result.is_err());
    }

    #[test]
    fn phase2_does_not_pull_when_resolution_fails() {
        use crate::composefs::MockComposefsStore;
        let store = MockComposefsStore::default();
        let result = phase2_pull_image_with_resolver(&store, &target(), false, |_| {
            Err(anyhow!("test resolver failure"))
        });
        assert!(result.is_err());
        assert!(store.calls.lock().unwrap().is_empty());
    }

    const OTHER: &str = "sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff";
    const REPO: &str = "ex.io/a";
    /// The image ID (config digest, no `sha256:` prefix) of the verified build.
    const IMAGE_ID: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const OTHER_ID: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    /// The manifest digest of a copy that `podman save | load` re-encoded.
    const REENCODED: &str =
        "sha256:2222222222222222222222222222222222222222222222222222222222222222";

    fn alice() -> RootlessUser {
        RootlessUser {
            name: "alice".into(),
            uid: 1000,
            gid: 1000,
            home: "/home/alice".into(),
        }
    }

    fn pinned_ref() -> String {
        format!("{REPO}@{MANIFEST}")
    }

    /// What `podman save | podman load` or `image scp` leaves in root's store.
    #[derive(Debug, Clone, Copy, PartialEq)]
    enum Transfer {
        /// Fails, or is not attempted.
        Fails,
        /// Loads an untagged image with this ID and manifest digest, and prints
        /// its ID. Podman re-encodes the manifest, so the digest is not the
        /// registry's.
        Untagged(&'static str, &'static str),
        /// Loads the image with the pinned name already resolvable.
        Named,
    }

    /// A scripted host: a passwd database, the user's rootless store and root's
    /// store. Records every command and registry pull.
    #[derive(Debug)]
    struct FakeHost {
        env: Vec<(&'static str, &'static str)>,
        passwd: Vec<&'static str>,
        /// `(manifest digest, image ID, size)` of the image in the user's store.
        rootless: Option<(&'static str, &'static str, u64)>,
        scp: Transfer,
        save_load: Transfer,
        pull_fails: bool,
        /// `podman tag` succeeds but does not make `name@digest` resolve.
        tag_is_inert: bool,
        /// Root's store: name or image ID -> (image ID, manifest digest).
        root: RefCell<HashMap<String, (String, String)>>,
        calls: RefCell<Vec<Vec<String>>>,
        pulls: RefCell<Vec<String>>,
        /// The `(uid, gid)` each `save | load` handed its pipe to.
        owners: RefCell<Vec<(u32, u32)>>,
    }

    const ALICE_PASSWD: &str = "alice:x:1000:1000:Alice:/home/alice:/bin/bash";

    impl FakeHost {
        fn new() -> Self {
            FakeHost {
                env: vec![("SUDO_USER", "alice")],
                passwd: vec![ALICE_PASSWD, "root:x:0:0:root:/root:/bin/bash"],
                rootless: Some((MANIFEST, IMAGE_ID, 10_300_000_000)),
                scp: Transfer::Fails,
                save_load: Transfer::Fails,
                pull_fails: false,
                tag_is_inert: false,
                root: RefCell::default(),
                calls: RefCell::default(),
                pulls: RefCell::default(),
                owners: RefCell::default(),
            }
        }

        fn env(mut self, pairs: &[(&'static str, &'static str)]) -> Self {
            self.env = pairs.to_vec();
            self
        }

        fn run_transfer(&self, how: Transfer) -> Option<String> {
            let mut root = self.root.borrow_mut();
            match how {
                Transfer::Fails => None,
                Transfer::Named => {
                    root.insert(IMAGE_ID.into(), (IMAGE_ID.into(), MANIFEST.into()));
                    root.insert(pinned_ref(), (IMAGE_ID.into(), MANIFEST.into()));
                    Some(format!("Loaded image: {}", pinned_ref()))
                }
                Transfer::Untagged(id, digest) => {
                    root.insert(id.into(), (id.into(), digest.into()));
                    Some(format!("Loaded image: sha256:{id}"))
                }
            }
        }

        fn ran(&self, needle: &str) -> bool {
            self.calls
                .borrow()
                .iter()
                .any(|argv| argv.join(" ").contains(needle))
        }

        /// Root's store resolves a name, or an ID with or without `sha256:`.
        fn lookup(&self, image: &str) -> Option<(String, String)> {
            let key = image.strip_prefix("sha256:").unwrap_or(image);
            self.root.borrow().get(key).cloned()
        }
    }

    impl PodmanHost for FakeHost {
        fn env(&self, key: &str) -> Option<String> {
            self.env
                .iter()
                .find(|(k, _)| *k == key)
                .map(|(_, v)| v.to_string())
        }

        fn capture(&self, argv: &[String]) -> Option<String> {
            self.calls.borrow_mut().push(argv.to_vec());
            let a: Vec<&str> = argv.iter().map(String::as_str).collect();
            match a.as_slice() {
                ["getent", "passwd", key] => self
                    .passwd
                    .iter()
                    .find(|l| {
                        let f: Vec<&str> = l.split(':').collect();
                        f[0] == *key || f[2] == *key
                    })
                    .map(|l| l.to_string()),
                ["runuser", ..] => self
                    .rootless
                    .map(|(digest, id, size)| format!("{digest} {id} {size}")),
                ["setsid", "--wait", "podman", "image", "scp", _] => self.run_transfer(self.scp),
                [
                    "podman",
                    "image",
                    "inspect",
                    "--format",
                    "{{.Digest}}",
                    image,
                ] => self.lookup(image).map(|(_, digest)| digest),
                [
                    "podman",
                    "image",
                    "inspect",
                    "--format",
                    "{{.Id}} {{.Digest}}",
                    image,
                ] => self
                    .lookup(image)
                    .map(|(id, digest)| format!("{id} {digest}")),
                ["podman", "tag", src, dst] => {
                    let (id, digest) = self.lookup(src)?;
                    if !self.tag_is_inert {
                        let mut root = self.root.borrow_mut();
                        // A name makes `repo@digest` resolve (RepoDigests).
                        let repo = dst.rsplit_once(':')?.0;
                        root.insert(dst.to_string(), (id.clone(), digest.clone()));
                        root.insert(format!("{repo}@{digest}"), (id, digest));
                    } else {
                        self.root.borrow_mut().insert(dst.to_string(), (id, digest));
                    }
                    Some(String::new())
                }
                ["podman", "rmi", r] => {
                    // Removes the image and every name it has.
                    let (id, _) = self.lookup(r)?;
                    self.root.borrow_mut().retain(|_, (i, _)| *i != id);
                    Some(String::new())
                }
                other => panic!("unexpected command {other:?}"),
            }
        }

        fn save_load(&self, save: &[String], load: &[String], owner: (u32, u32)) -> Option<String> {
            self.owners.borrow_mut().push(owner);
            self.calls.borrow_mut().push(save.to_vec());
            self.calls.borrow_mut().push(load.to_vec());
            self.run_transfer(self.save_load)
        }

        fn pull(&self, image: &str) -> Result<()> {
            self.pulls.borrow_mut().push(image.to_string());
            if self.pull_fails {
                anyhow::bail!("registry unreachable");
            }
            self.root
                .borrow_mut()
                .insert(image.into(), (IMAGE_ID.into(), MANIFEST.into()));
            Ok(())
        }
    }

    #[test]
    fn transfer_commands_prefer_scp_then_save_load() {
        assert_eq!(
            scp_command(&alice(), "ex.io/a@sha256:1"),
            [
                "setsid",
                "--wait",
                "podman",
                "image",
                "scp",
                "alice@localhost::ex.io/a@sha256:1"
            ]
        );
        let (save, load) = save_load_commands(&alice(), "ex.io/a@sha256:1");
        assert_eq!(
            save,
            run_as_user(
                &alice(),
                &["save", "--format", "oci-archive", "ex.io/a@sha256:1"]
            )
        );
        assert_eq!(load, ["podman", "load"]);
    }

    #[test]
    fn rootless_image_with_another_digest_is_refused() {
        assert!(rootless_digest_matches(&format!("{MANIFEST}\n"), MANIFEST));
        assert!(!rootless_digest_matches(OTHER, MANIFEST));
        assert!(!rootless_digest_matches("sha256:abc", "sha256:abc"));
    }

    #[test]
    fn pinned_digest_is_only_taken_from_a_full_digest_reference() {
        let pinned = format!("ex.io/a@{MANIFEST}");
        assert_eq!(pinned_digest(&pinned), Some(MANIFEST));
        assert_eq!(pinned_digest("ex.io/a:latest"), None);
        assert_eq!(pinned_digest("ex.io/a@sha256:short"), None);
    }

    #[test]
    fn loaded_image_is_read_from_podman_output() {
        assert_eq!(
            parse_loaded_image("Getting image source signatures\nLoaded image: sha256:abc\n"),
            Some("sha256:abc".into())
        );
        assert_eq!(
            parse_loaded_image("Loaded image(s): localhost/x:1"),
            Some("localhost/x:1".into())
        );
        assert_eq!(parse_loaded_image("Loaded image: a, b"), None);
        assert_eq!(parse_loaded_image("Loaded image: -f"), None);
        assert_eq!(parse_loaded_image(""), None);
    }

    #[test]
    fn invoking_user_comes_from_sudo_or_pkexec() {
        let by_sudo = FakeHost::new();
        assert_eq!(invoking_user(&by_sudo), Some(alice()));
        let by_pkexec = FakeHost::new().env(&[("PKEXEC_UID", "1000")]);
        assert_eq!(invoking_user(&by_pkexec), Some(alice()));
        // pkexec sets its own variable; it decides when both are present.
        let both = FakeHost::new().env(&[("PKEXEC_UID", "1000"), ("SUDO_USER", "root")]);
        assert_eq!(invoking_user(&both), Some(alice()));
    }

    #[test]
    fn invoking_user_rejects_root_and_odd_names() {
        for env in [
            vec![],
            vec![("SUDO_USER", "")],
            vec![("SUDO_USER", "root")],
            vec![("SUDO_USER", "0")],
            vec![("SUDO_USER", "1000")],
            vec![("SUDO_USER", "-x")],
            vec![("SUDO_USER", "al ice")],
            vec![("SUDO_USER", "bob")],
            vec![("PKEXEC_UID", "0")],
            vec![("PKEXEC_UID", "+1000")],
            vec![("PKEXEC_UID", "alice")],
            vec![("PKEXEC_UID", "")],
            vec![("PKEXEC_UID", "1001")],
        ] {
            let host = FakeHost::new().env(&env);
            assert_eq!(invoking_user(&host), None, "{env:?}");
        }
    }

    #[test]
    fn invoking_user_refuses_an_account_that_is_not_what_was_asked_for() {
        let mut host = FakeHost::new().env(&[("SUDO_USER", "alice")]);
        host.passwd = vec!["bob:x:1000:1000::/home/bob:/bin/bash"];
        // getent matched by uid 1000 only through the fake; the name differs.
        assert_eq!(invoking_user(&host), None);
        for passwd in [
            "alice:x:0:0::/home/alice:/bin/bash",
            "alice:x:1000:1000::home/alice:/bin/bash",
            "alice:x:1000",
        ] {
            let mut host = FakeHost::new();
            host.passwd = vec![passwd];
            assert_eq!(invoking_user(&host), None, "{passwd}");
        }
    }

    #[test]
    fn a_digest_matching_rootless_image_skips_the_registry_pull() {
        let mut host = FakeHost::new();
        host.scp = Transfer::Named;
        let resolved = refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert_eq!(resolved.manifest_digest, MANIFEST);
        assert_eq!(resolved.image_reference, pinned_ref());
        assert!(host.pulls.borrow().is_empty());
        assert!(!host.ran("podman save"), "scp succeeded, no save|load");
        assert!(!host.ran("podman tag"), "already resolvable, no tag");
    }

    #[test]
    fn scp_failure_falls_back_to_save_load_without_a_pull() {
        let mut host = FakeHost::new();
        host.save_load = Transfer::Named;
        refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert!(host.pulls.borrow().is_empty());
        assert!(host.ran("image scp"));
        assert!(host.ran("podman save --format oci-archive"));
        // `podman save` runs as alice, so the pipe it writes to must be hers.
        assert_eq!(*host.owners.borrow(), [(1000, 1000)]);
    }

    /// Real podman re-encodes the manifest on `save | load` and `image scp`
    /// (podman-image-scp(1): digest references are not preserved), so root's copy
    /// has another manifest digest. The image ID, a digest of the config that
    /// the verified manifest names, is what the copy is checked by.
    #[test]
    fn a_copy_with_a_re_encoded_manifest_is_accepted_by_its_image_id() {
        for (scp, save_load) in [
            (Transfer::Untagged(IMAGE_ID, REENCODED), Transfer::Fails),
            (Transfer::Fails, Transfer::Untagged(IMAGE_ID, REENCODED)),
        ] {
            let mut host = FakeHost::new();
            host.scp = scp;
            host.save_load = save_load;
            let resolved = refresh_target_image_with(&host, &pinned_ref()).unwrap();
            assert!(host.pulls.borrow().is_empty(), "no registry pull");
            // The re-encoded digest is local to root's store: the reference
            // that the composefs backends pull from the registry stays pinned.
            assert_eq!(resolved.manifest_digest, MANIFEST);
            assert_eq!(resolved.image_reference, pinned_ref());
            assert_eq!(
                host.lookup(IMAGE_ID),
                Some((IMAGE_ID.into(), REENCODED.into()))
            );
            assert!(host.ran(&format!(
                "podman tag {IMAGE_ID} {REPO}:tunaos-migrate-aaaaaaaaaaaa"
            )));
            assert!(!host.ran("podman rmi"));
        }
    }

    #[test]
    fn a_copy_with_another_image_id_is_refused_and_removed() {
        let mut host = FakeHost::new();
        host.scp = Transfer::Untagged(OTHER_ID, MANIFEST);
        host.save_load = Transfer::Untagged(OTHER_ID, MANIFEST);
        refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert_eq!(*host.pulls.borrow(), [pinned_ref()]);
        assert!(host.ran(&format!("podman rmi sha256:{OTHER_ID}")));
        assert!(!host.ran("podman tag"));
        assert!(host.lookup(OTHER_ID).is_none(), "nothing left behind");
    }

    #[test]
    fn a_copy_that_tagging_cannot_resolve_is_removed_again() {
        let mut host = FakeHost::new();
        host.scp = Transfer::Untagged(IMAGE_ID, REENCODED);
        host.save_load = Transfer::Untagged(IMAGE_ID, REENCODED);
        host.tag_is_inert = true;
        let resolved = refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert_eq!(*host.pulls.borrow(), [pinned_ref()]);
        assert_eq!(resolved.manifest_digest, MANIFEST);
        assert!(host.ran(&format!("podman rmi {REPO}:tunaos-migrate-aaaaaaaaaaaa")));
        assert!(
            host.root
                .borrow()
                .keys()
                .all(|name| !name.contains("tunaos-migrate")),
            "nothing left behind"
        );
    }

    #[test]
    fn a_rootless_image_with_another_digest_is_pulled_instead() {
        let mut host = FakeHost::new();
        host.rootless = Some((OTHER, IMAGE_ID, 1));
        host.scp = Transfer::Named;
        let resolved = refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert_eq!(*host.pulls.borrow(), [pinned_ref()]);
        assert!(!host.ran("image scp") && !host.ran("podman save"));
        assert_eq!(resolved.manifest_digest, MANIFEST);
    }

    #[test]
    fn a_rootless_image_without_an_image_id_is_pulled_instead() {
        for inspected in [None, Some((MANIFEST, "not-an-id", 1))] {
            let mut host = FakeHost::new();
            host.rootless = inspected;
            host.scp = Transfer::Named;
            refresh_target_image_with(&host, &pinned_ref()).unwrap();
            assert_eq!(*host.pulls.borrow(), [pinned_ref()]);
            assert!(!host.ran("image scp") && !host.ran("podman save"));
        }
    }

    #[test]
    fn failed_transfers_fall_back_to_the_registry_pull() {
        let host = FakeHost::new();
        refresh_target_image_with(&host, &pinned_ref()).unwrap();
        assert_eq!(*host.pulls.borrow(), [pinned_ref()]);
    }

    #[test]
    fn tags_and_unprivileged_runs_never_use_the_rootless_store() {
        // A tag is not a pinned digest, so the verified build cannot be checked.
        let mut tagged = FakeHost::new();
        tagged.scp = Transfer::Named;
        refresh_target_image_with(&tagged, "ex.io/a:latest").unwrap();
        assert_eq!(*tagged.pulls.borrow(), ["ex.io/a:latest"]);
        assert!(!tagged.ran("runuser"));
        // Started as root without sudo or pkexec: there is no user store.
        let mut plain = FakeHost::new().env(&[]);
        plain.scp = Transfer::Named;
        refresh_target_image_with(&plain, &pinned_ref()).unwrap();
        assert_eq!(*plain.pulls.borrow(), [pinned_ref()]);
        assert!(!plain.ran("runuser"));
    }

    #[test]
    fn a_failed_pull_after_a_failed_transfer_is_an_error() {
        let mut host = FakeHost::new();
        host.pull_fails = true;
        let err = refresh_target_image_with(&host, &pinned_ref()).unwrap_err();
        assert!(err.to_string().contains("registry unreachable"));
    }

    #[test]
    fn rootless_commands_run_in_the_users_environment() {
        let argv = run_as_user(&alice(), &["image", "inspect", "x"]);
        assert_eq!(argv[..5], ["runuser", "-u", "alice", "--", "env"]);
        // Under sudo and pkexec `USER` and `LOGNAME` name root. Rootless podman
        // reads `USER` to find the subordinate ID ranges it maps the user
        // namespace with, so they must name the user as well.
        let podman = argv.iter().position(|a| a == "podman").unwrap();
        let env = &argv[5..podman];
        for want in [
            "HOME=/home/alice",
            "XDG_RUNTIME_DIR=/run/user/1000",
            "USER=alice",
            "LOGNAME=alice",
        ] {
            assert!(env.iter().any(|a| a == want), "{want} missing in {env:?}");
        }
        assert_eq!(argv[podman..], ["podman", "image", "inspect", "x"]);
    }

    /// The `(uid, gid)` of this process, for the pipe owner in process tests.
    fn own_ids() -> (u32, u32) {
        (
            rustix::process::getuid().as_raw(),
            rustix::process::getgid().as_raw(),
        )
    }

    /// `podman save` reopens `/dev/stdout`, which fails with EACCES on a pipe that
    /// root made when it runs as another user. The pipe must belong to the
    /// `owner` that `save` runs as. The saver reports the owner of its stdout.
    #[test]
    fn the_save_load_pipe_belongs_to_the_saving_user() {
        let (uid, gid) = if own_ids().0 == 0 {
            // Root can hand the pipe to anyone.
            (4242, 4243)
        } else {
            own_ids()
        };
        let out = SystemHost
            .save_load(
                &[
                    "stat".into(),
                    "-L".into(),
                    "-c".into(),
                    "%u:%g".into(),
                    "/dev/stdout".into(),
                ],
                &[
                    "sh".into(),
                    "-c".into(),
                    "read l; echo Loaded image: $l".into(),
                ],
                (uid, gid),
            )
            .unwrap();
        assert_eq!(out, format!("Loaded image: {uid}:{gid}"));
        // A pipe that cannot be handed over is an error, not a root-owned pipe:
        // an unprivileged caller cannot give it to root.
        if own_ids().0 != 0 {
            assert!(
                SystemHost
                    .save_load(&["true".into()], &["cat".into()], (0, 0))
                    .is_none()
            );
        }
    }

    #[test]
    fn exit_statuses_are_described_for_both_sides() {
        use std::os::unix::process::ExitStatusExt;
        let ok = std::process::ExitStatus::from_raw(0);
        let failed = std::process::ExitStatus::from_raw(1 << 8);
        assert_eq!(describe_exit("save", Some(&ok)), "save ok");
        assert_eq!(describe_exit("load", Some(&failed)), "load exit status: 1");
        assert_eq!(describe_exit("save", None), "save status unknown");
    }

    #[test]
    fn system_commands_run_from_root_dir_without_a_terminal() {
        let cmd = system_command(&["true".to_string()]).unwrap();
        assert_eq!(cmd.get_current_dir(), Some(std::path::Path::new("/")));
        assert!(system_command(&[]).is_none());
        // Real processes: the save | load pipe hands load's stdout back.
        let me = own_ids();
        let out = SystemHost
            .save_load(
                &["echo".into(), "archive".into()],
                &[
                    "sh".into(),
                    "-c".into(),
                    "read l; echo Loaded image: $l".into(),
                ],
                me,
            )
            .unwrap();
        assert_eq!(out, "Loaded image: archive");
        assert!(
            SystemHost
                .save_load(&["false".into()], &["cat".into()], me)
                .is_none()
        );
        // Either side failing is a failure, and a loader that stops reading
        // does not hang the saver.
        assert!(
            SystemHost
                .save_load(&["echo".into(), "x".into()], &["false".into()], me)
                .is_none()
        );
        assert!(
            SystemHost
                .save_load(&["no-such-program-for-save".into()], &["cat".into()], me)
                .is_none()
        );
        assert_eq!(SystemHost.capture(&["pwd".into()]).as_deref(), Some("/"));
    }

    /// Real podman, as root under `sudo` (the CI job `rootless-podman-transfer`):
    /// `BOOTC_MIGRATE_IT_IMAGE` is a `name@sha256:…` ref that the invoking user
    /// already pulled rootless. The job names it in a registry that does not
    /// resolve, so a registry pull cannot succeed. It uses only `podman` and
    /// `refresh_target_image`, so it also builds against the code before the
    /// transfer existed, and fails there on the first assertion.
    #[test]
    #[ignore = "needs root, SUDO_USER and a rootless podman image (BOOTC_MIGRATE_IT_IMAGE)"]
    fn rootless_transfer_on_a_real_podman_host() {
        fn run(argv: &[&str]) -> Option<String> {
            let out = Command::new(argv[0])
                .args(&argv[1..])
                .current_dir("/")
                .stdin(std::process::Stdio::null())
                .output()
                .ok()?;
            out.status
                .success()
                .then(|| String::from_utf8_lossy(&out.stdout).trim().to_string())
        }

        let Ok(image) = std::env::var("BOOTC_MIGRATE_IT_IMAGE") else {
            return;
        };
        let (repo, pinned) = image
            .split_once('@')
            .expect("BOOTC_MIGRATE_IT_IMAGE must be name@sha256:<digest>");
        assert_eq!(run(&["id", "-u"]).as_deref(), Some("0"), "run as root");
        let user = std::env::var("SUDO_USER").expect("SUDO_USER");
        let passwd = run(&["getent", "passwd", &user]).expect("passwd entry of SUDO_USER");
        let fields: Vec<&str> = passwd.split(':').collect();
        let (uid, home) = (fields[2], fields[5]);
        let rootless_id = run(&[
            "runuser",
            "-u",
            &user,
            "--",
            "env",
            &format!("HOME={home}"),
            &format!("XDG_RUNTIME_DIR=/run/user/{uid}"),
            &format!("USER={user}"),
            &format!("LOGNAME={user}"),
            "podman",
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            &image,
        ])
        .unwrap_or_else(|| panic!("{user} has not pulled {image} rootless"));

        // Start from an empty rootful store; the image may not be there yet.
        let _ = run(&["podman", "rmi", &rootless_id]);
        let _ = run(&["podman", "rmi", &image]);
        assert!(
            run(&["podman", "image", "inspect", &rootless_id]).is_none(),
            "root's store still has the image"
        );

        // The registry does not resolve: only a copy from the user's store works.
        let resolved = refresh_target_image(&image)
            .expect("the rootless copy must be used instead of a registry pull");
        // Podman re-encodes the manifest on save | load and on image scp, so the
        // copy's own digest differs. The reference stays the verified one, which
        // the composefs backends pull from the registry.
        assert_eq!(resolved.manifest_digest, pinned);
        assert_eq!(resolved.image_reference, image);
        // Root now holds the same image (same ID).
        assert_eq!(
            run(&[
                "podman",
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                &rootless_id
            ])
            .as_deref(),
            Some(rootless_id.as_str()),
            "root's store holds the rootless image"
        );

        // Same repo, another valid digest: the rootless copy must be refused, so
        // the registry pull runs, and fails here.
        let other = format!("{repo}@{OTHER}");
        let err = refresh_target_image(&other).expect_err("mismatch is refused");
        assert!(err.to_string().contains(&other), "{err}");
    }

    #[test]
    fn sha256_digest_validation_requires_full_hex_digest() {
        assert!(is_sha256_digest(
            "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        ));
        assert!(!is_sha256_digest("sha256:deadbeef"));
        assert!(!is_sha256_digest(
            "sha512:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        ));
    }
}
