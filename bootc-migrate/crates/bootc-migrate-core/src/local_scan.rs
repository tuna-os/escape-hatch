//! Scan a target image that is already in rootful podman storage (#1295).
//!
//! The registry scan streams every layer of the image. When the verified
//! build is already in local containers storage, mounting it gives the same
//! probe files with no network traffic. The mount is used only when its
//! digest is the one that was signature-checked; any doubt falls back to the
//! registry scan.

use anyhow::{Context, Result, bail};
use std::process::Command;

use crate::image_signature::VerifiedTarget;
use crate::scan::ProbeFiles;

/// Set to `1` to scan a locally stored target image instead of streaming it
/// from the registry. Off by default.
pub const LOCAL_SCAN_ENV: &str = "BOOTC_MIGRATE_LOCAL_SCAN";

pub(crate) fn enabled() -> bool {
    std::env::var(LOCAL_SCAN_ENV).is_ok_and(|v| v == "1")
}

/// The `sha256:…` part of a `repo@sha256:…` reference.
pub(crate) fn pinned_digest(pinned: &str) -> Option<&str> {
    pinned.rsplit_once('@').map(|(_, digest)| digest)
}

/// The image ID from `podman image inspect --format '{{.Id}}\n{{.Digest}}\n
/// {{range .RepoDigests}}…'` output, when the output names `want`. The first
/// line is the ID; the rest are digests or `repo@digest` references.
pub(crate) fn image_id_if_target(inspect_output: &str, want: &str) -> Option<String> {
    let mut lines = inspect_output.lines().map(str::trim);
    let id = lines.next().filter(|l| !l.is_empty())?;
    lines
        .any(|l| !l.is_empty() && (l == want || pinned_digest(l) == Some(want)))
        .then(|| id.to_string())
}

fn inspect_id(image: &str, want: &str) -> Result<String> {
    let out = Command::new("podman")
        .args([
            "image",
            "inspect",
            "--format",
            "{{.Id}}\n{{.Digest}}\n{{range .RepoDigests}}{{.}}\n{{end}}",
            image,
        ])
        .output()
        .context("failed to execute podman image inspect")?;
    if !out.status.success() {
        bail!(
            "{image} is not in local podman storage: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        );
    }
    image_id_if_target(&String::from_utf8_lossy(&out.stdout), want)
        .with_context(|| format!("local {image} is not the verified build {want}"))
}

/// The immutable ID of the local image that is the verified build: found by
/// its pinned digest first, else by the name the person gave.
fn local_target_image_id(target: &VerifiedTarget) -> Result<String> {
    let want = pinned_digest(&target.pinned)
        .with_context(|| format!("{} is not pinned to a digest", target.pinned))?;
    inspect_id(&target.pinned, want).or_else(|_| inspect_id(&target.follow, want))
}

/// Probe the locally stored image that was verified as `target`. Fails, so
/// that the caller streams from the registry, unless this is root and the
/// local image is that exact build.
pub(crate) fn fetch_probe_files(target: &VerifiedTarget) -> Result<ProbeFiles> {
    if !rustix::process::geteuid().is_root() {
        bail!("local image scan needs rootful podman storage");
    }
    // Mount by image ID, so a tag that moves after the check changes nothing.
    let id = local_target_image_id(target)?;
    let mount = crate::migration::PodmanImageMount::new(&id)?;
    Ok(crate::registry::fetch_probe_files_from_root(&mount.path))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inspect_output_must_name_the_verified_digest() {
        let out = "sha256:id1\nsha256:aaa\nghcr.io/x/y@sha256:aaa\nghcr.io/x/y@sha256:bbb\n";
        for (want, id) in [
            ("sha256:aaa", Some("sha256:id1")),
            ("sha256:bbb", Some("sha256:id1")),
            ("sha256:ccc", None),
            ("", None),
        ] {
            assert_eq!(image_id_if_target(out, want).as_deref(), id, "{want}");
        }
        assert_eq!(image_id_if_target("\n\n", "sha256:aaa"), None);
        assert_eq!(image_id_if_target("", "sha256:aaa"), None);
        // An ID alone, with no digest that matches, is not the target.
        assert_eq!(image_id_if_target("sha256:aaa\n", "sha256:aaa"), None);
    }

    #[test]
    fn pinned_digest_is_the_part_after_the_at() {
        assert_eq!(pinned_digest("ghcr.io/x/y@sha256:aaa"), Some("sha256:aaa"));
        assert_eq!(pinned_digest("ghcr.io/x/y:latest"), None);
    }
}
