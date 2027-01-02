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

/// Pull the target with an explicit always policy, then resolve the
/// exact platform manifest that podman selected. Failing here is intentional:
/// using an older local tag after a failed refresh can create a rootfs from one
/// image generation and boot artifacts from another.
fn refresh_target_image(target_image: &str) -> Result<ResolvedTargetImage> {
    let podman_image = target_image
        .strip_prefix("docker://")
        .unwrap_or(target_image);
    let transferred = match (pinned_digest(podman_image), invoking_user()) {
        (Some(digest), Some(user)) => try_rootless_transfer(&user, podman_image, digest),
        _ => false,
    };
    if !transferred {
        let output = Command::new("podman")
            .args(["pull", "--policy", "always", podman_image])
            .output()
            .context("failed to execute podman pull")?;
        if !output.status.success() {
            anyhow::bail!(
                "podman could not refresh {podman_image}: {}. Refusing to use a \
                 potentially stale local image",
                String::from_utf8_lossy(&output.stderr).trim()
            );
        }
    }

    let manifest_digest = podman_manifest_digest(podman_image).ok_or_else(|| {
        anyhow!(
            "podman refreshed {podman_image}, but did not report a valid platform manifest digest"
        )
    })?;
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

/// The unprivileged user that started the migration through sudo or pkexec.
fn invoking_user() -> Option<String> {
    let user = std::env::var("SUDO_USER").ok()?;
    (!user.is_empty() && user != "root" && !user.contains(char::is_whitespace)).then_some(user)
}

fn run_as_user(user: &str, podman_args: &[&str]) -> Vec<String> {
    ["runuser", "-u", user, "--", "podman"]
        .into_iter()
        .chain(podman_args.iter().copied())
        .map(String::from)
        .collect()
}

/// `podman image scp` from the user's rootless store to root's store.
fn scp_command(user: &str, image: &str) -> Vec<String> {
    vec![
        "podman".into(),
        "image".into(),
        "scp".into(),
        format!("{user}@localhost::{image}"),
    ]
}

/// Fallback: `podman save` in the user's store, piped into a rootful `podman load`.
fn save_load_commands(user: &str, image: &str) -> (Vec<String>, Vec<String>) {
    (
        run_as_user(user, &["save", "--format", "oci-archive", image]),
        vec!["podman".into(), "load".into()],
    )
}

fn rootless_digest_matches(reported: &str, pinned: &str) -> bool {
    is_sha256_digest(pinned) && reported.trim() == pinned
}

fn run_capture(argv: &[String]) -> Option<String> {
    let (program, args) = argv.split_first()?;
    let out = Command::new(program).args(args).output().ok()?;
    out.status
        .success()
        .then(|| String::from_utf8_lossy(&out.stdout).trim().to_string())
}

fn run_save_load(save: &[String], load: &[String]) -> bool {
    use std::process::Stdio;
    let (Some((sp, sa)), Some((lp, la))) = (save.split_first(), load.split_first()) else {
        return false;
    };
    let Ok(mut saver) = Command::new(sp).args(sa).stdout(Stdio::piped()).spawn() else {
        return false;
    };
    let Some(stdout) = saver.stdout.take() else {
        return false;
    };
    let loaded = Command::new(lp)
        .args(la)
        .stdin(stdout)
        .stdout(Stdio::null())
        .status()
        .is_ok_and(|s| s.success());
    saver.wait().is_ok_and(|s| s.success()) && loaded
}

/// Copy `image` from the invoking user's rootless store into root's store when
/// the rootless copy has exactly the signature-verified pinned digest. Returns
/// true only when root's store then reports that same digest; the caller pulls
/// from the registry otherwise.
fn try_rootless_transfer(user: &str, image: &str, pinned: &str) -> bool {
    let reported = run_capture(&run_as_user(
        user,
        &["image", "inspect", "--format", "{{.Digest}}", image],
    ));
    if !reported
        .as_deref()
        .is_some_and(|d| rootless_digest_matches(d, pinned))
    {
        return false;
    }
    if let Some(size) = run_capture(&run_as_user(
        user,
        &["image", "inspect", "--format", "{{.Size}}", image],
    ))
    .and_then(|s| s.parse::<u64>().ok())
    {
        println!(
            "Found {image} in {user}'s rootless podman store (~{:.1} GB); copying it instead of pulling",
            size as f64 / 1e9
        );
    }
    let scp = scp_command(user, image);
    let mut ok = run_capture(&scp).is_some();
    let mut path = "podman image scp";
    if !ok {
        let (save, load) = save_load_commands(user, image);
        ok = run_save_load(&save, &load);
        path = "podman save | podman load";
    }
    if ok && podman_manifest_digest(image).as_deref() == Some(pinned) {
        println!("Copied the image into the rootful store with {path}; skipping the registry pull");
        return true;
    }
    println!("Could not reuse the rootless image; pulling from the registry");
    false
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

/// Read the OCI manifest digest (`sha256:…`) of a locally-cached image via
/// `podman image inspect`. Returns None if podman/the image is unavailable.
fn podman_manifest_digest(image: &str) -> Option<String> {
    let out = Command::new("podman")
        .args(["image", "inspect", "--format", "{{.Digest}}", image])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let d = String::from_utf8_lossy(&out.stdout).trim().to_string();
    is_sha256_digest(&d).then_some(d)
}

#[cfg(test)]
mod tests {
    use super::*;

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

    #[test]
    fn transfer_commands_prefer_scp_then_save_load() {
        assert_eq!(
            scp_command("alice", "ex.io/a@sha256:1"),
            [
                "podman",
                "image",
                "scp",
                "alice@localhost::ex.io/a@sha256:1"
            ]
        );
        let (save, load) = save_load_commands("alice", "ex.io/a@sha256:1");
        assert_eq!(
            save,
            [
                "runuser",
                "-u",
                "alice",
                "--",
                "podman",
                "save",
                "--format",
                "oci-archive",
                "ex.io/a@sha256:1"
            ]
        );
        assert_eq!(load, ["podman", "load"]);
    }

    #[test]
    fn rootless_image_with_another_digest_is_refused() {
        let other = "sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff";
        assert!(rootless_digest_matches(&format!("{MANIFEST}\n"), MANIFEST));
        assert!(!rootless_digest_matches(other, MANIFEST));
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
