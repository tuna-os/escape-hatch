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

/// Whether `podman image inspect --format '{{.Digest}} {{range .RepoDigests}}…'`
/// output names `want`. The output is one digest or reference per line.
pub(crate) fn inspect_names_digest(inspect_output: &str, want: &str) -> bool {
    inspect_output
        .lines()
        .map(str::trim)
        .any(|l| !l.is_empty() && (l == want || pinned_digest(l) == Some(want)))
}

fn local_image_is_target(target: &VerifiedTarget) -> Result<()> {
    let want = pinned_digest(&target.pinned)
        .with_context(|| format!("{} is not pinned to a digest", target.pinned))?;
    let out = Command::new("podman")
        .args([
            "image",
            "inspect",
            "--format",
            "{{.Digest}}\n{{range .RepoDigests}}{{.}}\n{{end}}",
            &target.follow,
        ])
        .output()
        .context("failed to execute podman image inspect")?;
    if !out.status.success() {
        bail!(
            "{} is not in local podman storage: {}",
            target.follow,
            String::from_utf8_lossy(&out.stderr).trim()
        );
    }
    if !inspect_names_digest(&String::from_utf8_lossy(&out.stdout), want) {
        bail!("local {} is not the verified build {want}", target.follow);
    }
    Ok(())
}

/// Probe the locally stored image that was verified as `target`. Fails, so
/// that the caller streams from the registry, unless this is root and the
/// local image is that exact build.
pub(crate) fn fetch_probe_files(target: &VerifiedTarget) -> Result<ProbeFiles> {
    if !rustix::process::geteuid().is_root() {
        bail!("local image scan needs rootful podman storage");
    }
    local_image_is_target(target)?;
    let mount = crate::migration::PodmanImageMount::new(&target.follow)?;
    Ok(crate::registry::fetch_probe_files_from_root(&mount.path))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inspect_output_must_name_the_verified_digest() {
        let out = "sha256:aaa\nghcr.io/x/y@sha256:aaa\nghcr.io/x/y@sha256:bbb\n";
        for (want, ok) in [
            ("sha256:aaa", true),
            ("sha256:bbb", true),
            ("sha256:ccc", false),
            ("", false),
        ] {
            assert_eq!(inspect_names_digest(out, want), ok, "{want}");
        }
        assert!(!inspect_names_digest("\n\n", "sha256:aaa"));
    }

    #[test]
    fn pinned_digest_is_the_part_after_the_at() {
        assert_eq!(pinned_digest("ghcr.io/x/y@sha256:aaa"), Some("sha256:aaa"));
        assert_eq!(pinned_digest("ghcr.io/x/y:latest"), None);
    }
}
