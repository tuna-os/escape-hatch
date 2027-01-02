//! Disk-bounded extraction of files from OCI registry images.
//!
//! Downloads image layers, extracts the needed files and deletes each blob, so
//! peak disk usage is bounded by a few layers instead of the whole image (see
//! docs/architecture.md §1–2). A scan holds up to [`PARALLEL_LAYERS`] layers at
//! a time, every other extraction holds one.
//! This avoids `podman pull`-ing multi-GB images when only a few files
//! (kernel, initrd, bootloader binaries, kernel modules) are needed, and
//! works around composefs EROFS mounts zero-filling large file content.
//!
//! Base- and direction-agnostic: operates on any OCI image reference.

use anyhow::{Context, Result, anyhow, bail};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

use crate::preflight::secure_boot::{
    TargetBootloader, TargetBootloaderKind, inspect_target_bootloader,
};
use crate::registry_http::Get;

/// Where layer blobs are staged while they are being unpacked. `/var/tmp` is
/// disk-backed (unlike `/tmp`, which is a tmpfs on bootc systems and far too
/// small for a multi-hundred-MB layer).
const LAYER_SCRATCH_DIR: &str = "/var/tmp";

/// The scratch directories in use, for [`remove_scratch_dirs`].
static SCRATCH_DIRS: std::sync::Mutex<Vec<PathBuf>> = std::sync::Mutex::new(Vec::new());

/// A temporary directory for image layers. It is removed on drop, and by
/// [`remove_scratch_dirs`] when a signal ends the process: a signal runs no
/// destructors, and one scan can hold gigabytes here.
struct ScratchDir(tempfile::TempDir);

impl ScratchDir {
    fn new(prefix: &str) -> std::io::Result<Self> {
        let dir = tempfile::Builder::new()
            .prefix(prefix)
            .tempdir_in(LAYER_SCRATCH_DIR)?;
        if let Ok(mut dirs) = SCRATCH_DIRS.lock() {
            dirs.push(dir.path().to_path_buf());
        }
        Ok(Self(dir))
    }

    fn path(&self) -> &Path {
        self.0.path()
    }
}

impl Drop for ScratchDir {
    fn drop(&mut self) {
        if let Ok(mut dirs) = SCRATCH_DIRS.lock() {
            dirs.retain(|d| d != self.0.path());
        }
    }
}

/// Remove the scratch directories of this process. Call it only right before
/// the process ends.
pub fn remove_scratch_dirs() {
    let Ok(dirs) = SCRATCH_DIRS.lock() else {
        return;
    };
    for dir in dirs.iter() {
        // A download thread can add a file while the tree is removed.
        for _ in 0..5 {
            if fs::remove_dir_all(dir).is_ok() || !dir.exists() {
                break;
            }
        }
    }
}

pub fn extract_files_via_registry(image_ref: &str, files: &[(&Path, &Path)]) -> Result<()> {
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let manifest_json = endpoint.fetch_manifest(&endpoint.reference)?;

    // Manifest list / OCI index → resolve to current-arch manifest.
    let layers_manifest = if endpoint.is_manifest_index(&manifest_json) {
        let arch = match std::env::consts::ARCH {
            "x86_64" => "amd64",
            "aarch64" => "arm64",
            other => other,
        };
        let entries = manifest_json
            .get("manifests")
            .and_then(|v| v.as_array())
            .ok_or_else(|| anyhow!("manifest index has no manifests array"))?;
        let pick = entries
            .iter()
            .find(|m| {
                m.get("platform")
                    .and_then(|p| p.get("architecture"))
                    .and_then(|a| a.as_str())
                    == Some(arch)
            })
            .ok_or_else(|| anyhow!("manifest index has no entry for arch {}", arch))?;
        let digest = pick
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("manifest index entry has no digest"))?;
        endpoint.fetch_manifest(digest)?
    } else {
        manifest_json
    };

    let layers = layers_manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("image manifest has no layers array"))?;

    let scratch = tempfile::Builder::new()
        .prefix("bootc-migrate-extract-")
        .tempdir_in(LAYER_SCRATCH_DIR)
        .context("failed to create /var/tmp scratch dir for layer streaming")?;

    let mut remaining: Vec<(&Path, &Path)> = files.to_vec();
    for layer in layers.iter().rev() {
        if remaining.is_empty() {
            break;
        }
        let digest = layer
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("layer entry has no digest"))?;

        // Download just this one layer, extract from it, drop it.
        let blob_path = scratch.path().join("layer.blob");
        endpoint
            .download_blob(digest, &blob_path)
            .with_context(|| format!("failed to fetch layer {}", digest))?;

        let mut still_needed: Vec<(&Path, &Path)> = Vec::new();
        for (src, dst) in remaining.into_iter() {
            if extract_one_from_layer(&blob_path, src, dst)? {
                // satisfied
            } else {
                still_needed.push((src, dst));
            }
        }
        remaining = still_needed;
        let _ = fs::remove_file(&blob_path);
    }

    if !remaining.is_empty() {
        let missing: Vec<String> = remaining
            .iter()
            .map(|(s, _)| s.display().to_string())
            .collect();
        return Err(anyhow!(
            "target image is missing files: {}",
            missing.join(", ")
        ));
    }
    Ok(())
}

pub fn extract_subtree_via_registry(image_ref: &str, subtree: &str, dst_dir: &Path) -> Result<()> {
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let manifest_json = endpoint.fetch_manifest(&endpoint.reference)?;
    let layers_manifest = if endpoint.is_manifest_index(&manifest_json) {
        let arch = match std::env::consts::ARCH {
            "x86_64" => "amd64",
            "aarch64" => "arm64",
            other => other,
        };
        let entries = manifest_json
            .get("manifests")
            .and_then(|v| v.as_array())
            .ok_or_else(|| anyhow!("manifest index has no manifests array"))?;
        let pick = entries
            .iter()
            .find(|m| {
                m.get("platform")
                    .and_then(|p| p.get("architecture"))
                    .and_then(|a| a.as_str())
                    == Some(arch)
            })
            .ok_or_else(|| anyhow!("manifest index has no entry for arch {}", arch))?;
        let digest = pick
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("manifest index entry has no digest"))?;
        endpoint.fetch_manifest(digest)?
    } else {
        manifest_json
    };
    let layers = layers_manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("image manifest has no layers array"))?;

    let scratch = tempfile::Builder::new()
        .prefix("bootc-migrate-subtree-")
        .tempdir_in(LAYER_SCRATCH_DIR)
        .context("failed to create /var/tmp scratch dir for subtree streaming")?;

    fs::create_dir_all(dst_dir)
        .with_context(|| format!("failed to create subtree destination {}", dst_dir.display()))?;

    // Iterate oldest → newest so later writes win.
    for layer in layers.iter() {
        let digest = layer
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("layer entry has no digest"))?;

        let blob_path = scratch.path().join("layer.blob");
        endpoint
            .download_blob(digest, &blob_path)
            .with_context(|| format!("failed to fetch layer {}", digest))?;

        // tar will silently produce no output if the prefix is absent in this layer.
        // --strip-components=1 drops the leading directory we asked for so the
        // contents land directly under dst_dir (we want dst_dir to be the merged
        // /etc, not dst_dir/etc).
        let normalized = subtree.trim_end_matches('/');
        for candidate in [format!("./{}", normalized), normalized.to_string()] {
            let _ = Command::new("tar")
                .args([
                    "-xaf",
                    blob_path
                        .to_str()
                        .ok_or_else(|| anyhow!("invalid blob path"))?,
                    "-C",
                    dst_dir
                        .to_str()
                        .ok_or_else(|| anyhow!("invalid dst path"))?,
                    "--overwrite",
                    "--no-same-owner",
                    "--strip-components=1",
                    &candidate,
                ])
                .stderr(std::process::Stdio::null())
                .status();
        }
        let _ = fs::remove_file(&blob_path);
    }
    Ok(())
}

/// Stream `image_ref`'s layers oldest → newest, extracting each of `paths`
/// (archive-relative, e.g. `usr/share/xsessions` — a file or a whole
/// directory) into `dst_root` with its full path preserved, so a caller
/// finds it back at `dst_root/<path>`.
///
/// Later layers overwrite earlier ones (`--overwrite`), matching the overlay
/// semantics of an OCI image. A path that is absent from a layer is not an
/// error — tar simply produces nothing — and a layer whose blob cannot be
/// fetched is skipped with a warning rather than aborting: this is a
/// best-effort inventory of a possibly-large image, and one unreachable blob
/// should degrade the result, not sink the whole probe. The caller decides
/// what a missing path means.
pub fn extract_paths_into_dir(image_ref: &str, paths: &[&str], dst_root: &Path) -> Result<()> {
    extract_paths_into_dir_with(image_ref, paths, dst_root, &mut |_| Vec::new()).map(|_| ())
}

/// [`extract_paths_into_dir`] with a per-layer hook. The hook receives each
/// layer's `tar -tv` listing, oldest layer first, and returns extra paths to
/// extract from that layer. The registry scan uses it to inventory the
/// target kernel (its `modules.*` files and firmware names, see
/// [`crate::hardware`]) during the same pass, without fetching any layer twice.
///
/// Returns how many layers were skipped (no digest, or the blob could not be
/// fetched): an inventory built from a partial pass must not be read as
/// "the image does not ship X".
pub fn extract_paths_into_dir_with(
    image_ref: &str,
    paths: &[&str],
    dst_root: &Path,
    per_layer: &mut dyn FnMut(&str) -> Vec<String>,
) -> Result<usize> {
    let mut skipped = 0usize;
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let manifest_json = endpoint.fetch_manifest(&endpoint.reference)?;
    let layers_manifest = endpoint.arch_layers_manifest(manifest_json)?;
    let layers = layers_manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("image manifest has no layers array"))?;

    fs::create_dir_all(dst_root).with_context(|| {
        format!(
            "failed to create extract destination {}",
            dst_root.display()
        )
    })?;
    let scratch = ScratchDir::new("bootc-migrate-paths-")
        .context("failed to create /var/tmp scratch dir for layer streaming")?;
    let total = layers
        .iter()
        .fold(0u64, |sum, l| sum.saturating_add(layer_size(l)));
    let progress = ScanProgress::new(total, layers.len());

    for_each_layer(
        &endpoint,
        layers,
        scratch.path(),
        Some(&progress),
        &mut |layer, fetched| {
            let (blob_path, listing) = match fetched {
                Ok(fetched) => fetched,
                Err(e) => {
                    let digest = layer["digest"].as_str().unwrap_or("with no digest");
                    eprintln!("Warning: skipping layer {digest} of {image_ref}: {e:#}");
                    skipped += 1;
                    progress.layer_done(Some(layer_size(layer)));
                    return Ok(());
                }
            };

            // ostree-exported layers (fedora-bootc, the base layers of every
            // rpm-ostree-built image) store each file once under
            // sysroot/ostree/repo/objects and put its real path in the archive
            // as a hard link to it. Extracting the path alone then fails ("Cannot
            // hard link"), so the link targets are extracted alongside, into a
            // per-layer staging directory that keeps them out of `dst_root`.
            let extra = per_layer(&listing);
            let mut layer_paths: Vec<&str> = paths.to_vec();
            layer_paths.extend(extra.iter().map(String::as_str));
            let paths = layer_paths.as_slice();
            let link_targets = hardlink_targets_from_listing(&listing, paths);
            let staging = scratch.path().join("staging");
            let _ = fs::remove_dir_all(&staging);
            fs::create_dir_all(&staging)?;
            // `layer_member_args` prefixes the member list with a `--`
            // end-of-options marker. `link_targets` are read from the untrusted
            // image's own tar listing, so a crafted hard-link target that begins
            // with `-` (e.g. `--to-command=…`) must reach tar as a member name,
            // never as an option that would execute while the image is scanned.
            let members = layer_member_args(paths, &link_targets);
            // tar exits non-zero when a member is absent from this layer, which
            // is the common case, so its status is deliberately not checked.
            let _ = Command::new("tar")
                .arg("-xaf")
                .arg(&blob_path)
                .arg("-C")
                .arg(&staging)
                .args(["--overwrite", "--no-same-owner"])
                .args(&members)
                .stderr(std::process::Stdio::null())
                .status();
            for path in paths {
                let src = staging.join(path);
                if fs::symlink_metadata(&src).is_err() {
                    continue;
                }
                let dst = dst_root.join(path);
                if let Some(parent) = dst.parent() {
                    fs::create_dir_all(parent)?;
                }
                // Later layers overwrite earlier ones, whole files and whole
                // directory contents alike (`-a` keeps links and modes).
                let _ = Command::new("cp")
                    .args(["-a", "-f", "-T"])
                    .arg(&src)
                    .arg(&dst)
                    .stderr(std::process::Stdio::null())
                    .status();
            }
            let _ = fs::remove_file(&blob_path);
            progress.layer_done(None);
            Ok(())
        },
    )?;
    Ok(skipped)
}

/// How often one blob is fetched before the fetch counts as failed.
const DOWNLOAD_ATTEMPTS: u32 = 3;

/// How many layers a scan fetches at the same time.
const PARALLEL_LAYERS: usize = 6;

/// How many compressed bytes of layers a scan holds at the same time, so that
/// an image with a few huge layers does not fill `/var/tmp`. One layer larger
/// than this is fetched alone.
const PARALLEL_BYTES: u64 = 1 << 30;

fn layer_size(layer: &serde_json::Value) -> u64 {
    layer["size"].as_u64().unwrap_or(0)
}

/// Whether the next layer may be fetched while `count` layers of `bytes`
/// bytes in all are fetched or wait for their turn.
fn may_fetch_next(count: usize, bytes: u64, next: u64) -> bool {
    count == 0 || (count < PARALLEL_LAYERS && bytes.saturating_add(next) <= PARALLEL_BYTES)
}

/// One fetched layer: its blob in the scratch directory, and its `tar -tv`
/// listing.
type FetchedLayer = Result<(PathBuf, String)>;

/// Fetch `layers` a few at a time, and call `apply` for each one in manifest
/// order. The order matters: a later layer overwrites the files of an earlier
/// one.
fn for_each_layer(
    endpoint: &RegistryEndpoint,
    layers: &[serde_json::Value],
    scratch: &Path,
    progress: Option<&ScanProgress>,
    apply: &mut dyn FnMut(&serde_json::Value, FetchedLayer) -> Result<()>,
) -> Result<()> {
    let fetch = |index: usize| -> FetchedLayer {
        let digest = layers[index]["digest"]
            .as_str()
            .ok_or_else(|| anyhow!("the manifest gives no digest for it"))?;
        let blob = scratch.join(format!("layer-{index}.blob"));
        endpoint.download_blob_tracked(digest, &blob, progress)?;
        let listing = layer_listing(&blob);
        Ok((blob, listing))
    };
    let fetch = &fetch;
    std::thread::scope(|scope| {
        let mut waiting = std::collections::VecDeque::new();
        let mut bytes = 0u64;
        let mut next = 0;
        loop {
            while next < layers.len()
                && may_fetch_next(waiting.len(), bytes, layer_size(&layers[next]))
            {
                let index = next;
                waiting.push_back((index, scope.spawn(move || fetch(index))));
                bytes = bytes.saturating_add(layer_size(&layers[index]));
                next += 1;
            }
            let Some((index, worker)) = waiting.pop_front() else {
                return Ok(());
            };
            let fetched = worker
                .join()
                .unwrap_or_else(|_| Err(anyhow!("the download stopped unexpectedly")));
            apply(&layers[index], fetched)?;
            bytes = bytes.saturating_sub(layer_size(&layers[index]));
        }
    })
}

/// Reports how much of an image a scan has read, as throttled
/// `[scan] 42% layer 3/12 512.0/1200.0 MiB ETA 1m05s` lines on stderr. A scan
/// reads every layer, which takes minutes on a slow connection. Download
/// threads report bytes as they arrive, so the value is shared.
struct ScanProgress {
    total: u64,
    layers: usize,
    started: std::time::Instant,
    state: std::sync::Mutex<ProgressState>,
}

#[derive(Default)]
struct ProgressState {
    downloaded: u64,
    skipped: u64,
    layers_done: usize,
    last_key: Option<(u64, usize)>,
    last_report: Option<Duration>,
}

/// The least time between two progress lines, except for the last one.
const SCAN_PROGRESS_INTERVAL: Duration = Duration::from_secs(1);

const MIB: f64 = 1024.0 * 1024.0;

impl ScanProgress {
    fn new(total: u64, layers: usize) -> Self {
        let progress = Self {
            total,
            layers,
            started: std::time::Instant::now(),
            state: Default::default(),
        };
        progress.update(|_| {});
        progress
    }

    /// Bytes of a blob that arrived.
    fn add_bytes(&self, bytes: u64) {
        self.update(|s| s.downloaded = s.downloaded.saturating_add(bytes));
    }

    /// Bytes counted for a download attempt that failed and will be fetched
    /// again, or given up.
    fn rollback(&self, bytes: u64) {
        self.update(|s| s.downloaded = s.downloaded.saturating_sub(bytes));
    }

    /// A layer is applied. `skipped` is the size of a layer that could not be
    /// read: it counts as passed, so that the percentage still reaches 100.
    fn layer_done(&self, skipped: Option<u64>) {
        self.update(|s| {
            s.layers_done += 1;
            s.skipped = s.skipped.saturating_add(skipped.unwrap_or(0));
        });
    }

    fn update(&self, change: impl FnOnce(&mut ProgressState)) {
        let Ok(mut state) = self.state.lock() else {
            return;
        };
        change(&mut state);
        if let Some(line) = self.report(&mut state, self.started.elapsed()) {
            eprintln!("{line}");
        }
    }

    /// The line to print at `elapsed` since the scan began, or `None` when
    /// nothing changed or the last line is too recent.
    fn report(&self, state: &mut ProgressState, elapsed: Duration) -> Option<String> {
        let passed = state.downloaded.saturating_add(state.skipped);
        let percent = (u128::from(passed) * 100).checked_div(u128::from(self.total))?;
        let percent = u64::try_from(percent.min(100)).ok()?;
        let key = (percent, state.layers_done);
        if state.last_key == Some(key) {
            return None;
        }
        let finished = percent == 100 && state.layers_done >= self.layers;
        let recent = state
            .last_report
            .is_some_and(|last| elapsed.saturating_sub(last) < SCAN_PROGRESS_INTERVAL);
        if recent && !finished {
            return None;
        }
        state.last_key = Some(key);
        state.last_report = Some(elapsed);
        let mut line = format!(
            "[scan] {percent}% layer {}/{} {:.1}/{:.1} MiB",
            state.layers_done.min(self.layers),
            self.layers,
            passed as f64 / MIB,
            self.total as f64 / MIB,
        );
        if let Some(eta) = estimate_remaining(
            state.downloaded,
            self.total - passed.min(self.total),
            elapsed,
        ) {
            line.push_str(&format!(" ETA {}", format_eta(eta)));
        }
        Some(line)
    }
}

/// How long the `remaining` bytes take at the rate the `downloaded` bytes
/// arrived in `elapsed`. `None` while there is no rate to go by.
fn estimate_remaining(downloaded: u64, remaining: u64, elapsed: Duration) -> Option<Duration> {
    if downloaded == 0 || remaining == 0 || elapsed.is_zero() {
        return None;
    }
    let seconds = remaining as f64 * elapsed.as_secs_f64() / downloaded as f64;
    Duration::try_from_secs_f64(seconds.ceil()).ok()
}

fn format_eta(eta: Duration) -> String {
    let s = eta.as_secs();
    match s {
        0..60 => format!("{s}s"),
        60..3600 => format!("{}m{:02}s", s / 60, s % 60),
        _ => format!("{}h{:02}m", s / 3600, s % 3600 / 60),
    }
}

/// The zstd frame magic number (RFC 8878, section 3.1.1).
const ZSTD_MAGIC: [u8; 4] = [0x28, 0xb5, 0x2f, 0xfd];

/// Replace a zstd-compressed blob with its decompressed bytes, after its
/// digest is verified. `tar -a` gives zstd to an external `zstd` program, and
/// on a host without one tar fails. Every extraction here ignores tar's
/// status, because a member that is absent from a layer also fails it. So a
/// zstd layer read as empty, and `scan` reported a bootc image as "not an
/// ostree/bootc image". A gzip or plain blob is left as it is.
fn decompress_zstd_in_place(blob: &Path) -> Result<()> {
    use std::io::Read;
    let mut magic = [0u8; 4];
    let is_zstd = fs::File::open(blob)
        .and_then(|mut f| f.read_exact(&mut magic))
        .is_ok()
        && magic == ZSTD_MAGIC;
    if !is_zstd {
        return Ok(());
    }
    let decoded = blob.with_extension("tar");
    {
        let input = fs::File::open(blob)?;
        let mut output = fs::File::create(&decoded)
            .with_context(|| format!("failed to create {}", decoded.display()))?;
        if let Err(e) = zstd::stream::copy_decode(input, &mut output) {
            let _ = fs::remove_file(&decoded);
            return Err(e).context("invalid zstd stream");
        }
    }
    // Not a rename over `blob`: ext4 then writes the whole new file to the disk
    // at once, although it is deleted again after a few seconds.
    fs::remove_file(blob).with_context(|| format!("failed to replace {}", blob.display()))?;
    fs::rename(&decoded, blob).with_context(|| format!("failed to replace {}", blob.display()))
}

/// A layer's `tar -tv` listing. Empty when tar cannot list it; the
/// extraction then proceeds without hard-link targets, as before.
fn layer_listing(blob: &Path) -> String {
    match Command::new("tar").arg("-tvf").arg(blob).output() {
        Ok(out) => String::from_utf8_lossy(&out.stdout).into_owned(),
        Err(_) => String::new(),
    }
}

/// The member name of one `tar -tv` line: the text after the five
/// `perms owner/group size date time` fields, without the ` -> target`
/// (symlink) or ` link to target` (hard link) suffix.
fn listing_line_name(line: &str) -> Option<&str> {
    let mut rest = line;
    for _ in 0..5 {
        rest = rest.trim_start();
        let end = rest.find(char::is_whitespace)?;
        rest = &rest[end..];
    }
    let mut name = rest.trim_start();
    if line.starts_with('l') {
        name = name.rsplit_once(" -> ").map_or(name, |(n, _)| n);
    } else if line.starts_with('h') {
        name = name.rsplit_once(" link to ").map_or(name, |(n, _)| n);
    }
    let name = name.trim_start_matches("./");
    (!name.is_empty()).then_some(name)
}

/// Every member name in a `tar -tv` listing.
pub(crate) fn listing_names(listing: &str) -> Vec<String> {
    listing
        .lines()
        .filter_map(listing_line_name)
        .map(str::to_string)
        .collect()
}

/// The hard-link targets of every archive member under one of `paths`, read
/// from a `tar -tv` listing, which prints a hard link as
/// `h... <name> link to <target>`. Empty when the layer has none.
fn hardlink_targets_from_listing(listing: &str, paths: &[&str]) -> Vec<String> {
    let mut targets = Vec::new();
    for line in listing.lines() {
        if !line.starts_with('h') {
            continue;
        }
        let Some((left, target)) = line.rsplit_once(" link to ") else {
            continue;
        };
        // perms owner/group size date time name: skip five
        // whitespace-separated fields, the rest is the name.
        let mut rest = left;
        let mut ok = true;
        for _ in 0..5 {
            rest = rest.trim_start();
            match rest.find(char::is_whitespace) {
                Some(end) => rest = &rest[end..],
                None => {
                    ok = false;
                    break;
                }
            }
        }
        if !ok {
            continue;
        }
        let name = rest.trim_start().trim_start_matches("./");
        let wanted = paths.iter().any(|p| {
            let p = p.trim_end_matches('/');
            name == p || name.starts_with(&format!("{p}/"))
        });
        if wanted {
            let target = target.trim().to_string();
            if !targets.contains(&target) {
                targets.push(target);
            }
        }
    }
    targets
}

/// Trailing argument list for the per-layer extraction `tar` call: a `--`
/// end-of-options marker, then every member name (each wanted path in both its
/// `./`-prefixed and bare form, then the hard-link targets).
///
/// The `--` is a security boundary, not a nicety. `link_targets` are taken
/// verbatim from the untrusted image's own `tar -tv` listing
/// ([`hardlink_targets_from_listing`]). GNU tar permutes its arguments, so a
/// member name beginning with `-` is parsed as an option wherever it appears.
/// A crafted hard-link whose target is `--to-command=<cmd>` (or
/// `--checkpoint-action=exec=<cmd>`) would then run `<cmd>` as this process —
/// root, during the preflight scan, before the user has agreed to anything.
/// Ending option parsing with `--` turns every such target back into a
/// (non-matching) member name.
fn layer_member_args(paths: &[&str], link_targets: &[String]) -> Vec<String> {
    let mut members = vec!["--".to_string()];
    for path in paths {
        // OCI layer tarballs store paths with or without a leading `./`;
        // ask for both.
        members.push(format!("./{path}"));
        members.push((*path).to_string());
    }
    members.extend(link_targets.iter().cloned());
    members
}

/// Probe paths [`fetch_probe_files_via_registry`] pulls out of a target image.
const PROBE_PATHS: &[&str] = &[
    "usr/lib/os-release",
    "etc/os-release",
    "usr/lib/ostree/prepare-root.conf",
    "usr/lib/sysusers.d",
    "usr/share/xsessions",
    "usr/share/wayland-sessions",
    "usr/lib/systemd/boot/efi/systemd-bootx64.efi",
    "usr/lib/systemd/boot/efi/systemd-bootaa64.efi",
    "usr/lib/systemd/boot/efi/systemd-bootia32.efi",
    "usr/bin/bootc",
    "usr/lib/bootc",
    "usr/bin/bootupctl",
    "usr/lib/bootupd/updates",
    // The shim chain of [`crate::migration::shim_chain::SHIM_LAYOUTS`].
    "usr/lib/dakota/secure-boot",
    "usr/lib/dracut/modules.d",
    "usr/lib/bootc/install",
    // Package-manager frontends, the second lineage signal (#256).
    "usr/bin/dnf",
    "usr/bin/dnf5",
    "usr/bin/dnf-3",
    "usr/bin/microdnf",
    "usr/bin/yum",
    "usr/bin/rpm-ostree",
    "usr/bin/zypper",
    "usr/bin/apt",
    "usr/bin/apt-get",
    "usr/bin/dpkg",
    "usr/bin/pacman",
    "usr/bin/apk",
    // Package databases used by the package-host software report (#377).
    "usr/lib/sysimage/rpm",
    // fedora-bootc 43: usr/lib/sysimage/rpm -> ../../share/rpm, so the
    // database itself is here and the link alone resolves to nothing.
    "usr/share/rpm",
    "var/lib/rpm",
    "var/lib/dpkg/status",
    "var/lib/dpkg/info",
    "var/lib/pacman/local",
    // Units may be generated into the image without package ownership.
    "usr/lib/systemd/system",
    "lib/systemd/system",
    "etc/systemd/system",
];

/// The kernel inventory files ([`crate::hardware::TargetKernel`]'s sources)
/// among one layer's member names.
///
/// DTBs are deliberately absent: an arm64 kernel ships ~1500 of them
/// (~70 MB) and only their names are ever read, so they are collected from
/// the layer listing instead ([`crate::hardware::apply_dtb_listing`]).
fn kernel_inventory_paths(names: &[String]) -> Vec<String> {
    const FILES: &[&str] = &[
        "modules.dep",
        "modules.builtin",
        "modules.alias",
        "modules.builtin.alias",
        "modules.builtin.modinfo",
        "devicetree",
    ];
    names
        .iter()
        .filter(|n| {
            n.strip_prefix("usr/lib/modules/")
                .and_then(|rest| rest.split_once('/'))
                .is_some_and(|(kver, file)| !kver.is_empty() && FILES.contains(&file))
        })
        .cloned()
        .collect()
}

/// Build the target kernel inventory from the extracted `modules.*` files
/// and `dtb_names`, the `<kver>/<path>` DTB names the layer listings carried
/// ([`crate::hardware::apply_dtb_listing`]); no DTB blob is extracted.
/// The newest kernel with a `modules.dep` wins (images normally ship one).
/// `None` when the image ships no kernel modules at all.
fn read_target_kernel(
    root: &Path,
    firmware: std::collections::BTreeSet<String>,
    dtb_names: &std::collections::BTreeSet<String>,
) -> Option<crate::hardware::TargetKernel> {
    let modules_dir = root.join("usr/lib/modules");
    let mut kvers: Vec<String> = fs::read_dir(&modules_dir)
        .ok()?
        .flatten()
        .filter(|e| e.path().join("modules.dep").is_file())
        .filter_map(|e| e.file_name().to_str().map(str::to_string))
        .collect();
    kvers.sort();
    let kver = kvers.pop()?;
    let dir = modules_dir.join(&kver);
    let read = |f: &str| fs::read_to_string(dir.join(f)).unwrap_or_default();
    let mut aliases = crate::hardware::parse_module_aliases(&read("modules.alias"));
    aliases.extend(crate::hardware::parse_module_aliases(&read(
        "modules.builtin.alias",
    )));
    // The listing covers every kernel in the image; keep this one's DTBs,
    // named relative to its module directory (`dtb/qcom/<board>.dtb`).
    let kver_prefix = format!("{kver}/");
    let mut dtbs: std::collections::BTreeSet<String> = dtb_names
        .iter()
        .filter_map(|n| n.strip_prefix(&kver_prefix))
        .map(str::to_string)
        .collect();
    let devicetree_symlink = dir.join("devicetree");
    let has_devicetree_file = devicetree_symlink.exists();
    if has_devicetree_file {
        dtbs.insert("devicetree".to_string());
    }
    let has_devicetree = has_devicetree_file || !dtbs.is_empty();
    Some(crate::hardware::TargetKernel {
        modules: crate::hardware::parse_module_list(&read("modules.dep")),
        builtin: {
            let mut b = crate::hardware::parse_module_list(&read("modules.builtin"));
            b.extend(crate::hardware::parse_builtin_modinfo(
                &fs::read(dir.join("modules.builtin.modinfo")).unwrap_or_default(),
            ));
            b
        },
        aliases,
        firmware,
        dtbs,
        has_devicetree,
        kver,
        layers_skipped: 0,
    })
}

/// EFI payload architecture suffixes. An aarch64 image ships
/// `systemd-bootaa64.efi`, `shimaa64.efi` and `bootaa64.efi`; matching only
/// the x86_64 spelling left the Secure Boot preflight (#386) with nothing to
/// inspect on the arm64 targets of #461.
const EFI_ARCH_SUFFIXES: &[&str] = &["x64", "aa64", "ia32"];

/// The systemd-boot payloads the image ships: the archive-relative path of
/// each, paired with its path under `root`.
fn systemd_boot_payloads(root: &Path) -> Vec<(String, PathBuf)> {
    EFI_ARCH_SUFFIXES
        .iter()
        .map(|arch| {
            let logical = format!("usr/lib/systemd/boot/efi/systemd-boot{arch}.efi");
            let path = root.join(&logical);
            (logical, path)
        })
        .filter(|(_, path)| path.is_file())
        .collect()
}

/// Whether `name` (lowercased) is `<stem><arch>.efi` for an EFI architecture:
/// `shimx64.efi`, `shimaa64.efi`, `bootia32.efi`.
fn is_efi_payload(name: &str, stem: &str) -> bool {
    name.strip_prefix(stem)
        .and_then(|rest| rest.strip_suffix(".efi"))
        .is_some_and(|arch| EFI_ARCH_SUFFIXES.contains(&arch))
}

fn collect_target_bootloaders(root: &Path) -> Vec<TargetBootloader> {
    let mut loaders = Vec::new();

    for (logical, path) in systemd_boot_payloads(root) {
        loaders.push(inspect_target_bootloader(
            &path,
            &logical,
            TargetBootloaderKind::SystemdBoot,
        ));
    }

    // A shim the target ships for its own Secure Boot chain (#167 C2).
    for layout in crate::migration::shim_chain::SHIM_LAYOUTS {
        let logical = format!("{}/shimx64.efi", layout.image_dir);
        let path = root.join(&logical);
        if path.is_file() {
            loaders.push(inspect_target_bootloader(
                &path,
                &logical,
                TargetBootloaderKind::Shim,
            ));
        }
    }

    let updates_dir = root.join("usr/lib/bootupd/updates");
    let mut efi_files = Vec::new();
    collect_efi_files(&updates_dir, &mut efi_files);
    efi_files.sort();
    for path in efi_files {
        let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
            continue;
        };
        let lower = name.to_ascii_lowercase();
        if !is_efi_payload(&lower, "shim") && !is_efi_payload(&lower, "boot") {
            continue;
        }
        let logical = path
            .strip_prefix(root)
            .map(|relative| relative.to_string_lossy().replace('\\', "/"))
            .unwrap_or_else(|_| path.to_string_lossy().replace('\\', "/"));
        loaders.push(inspect_target_bootloader(
            &path,
            &logical,
            TargetBootloaderKind::Shim,
        ));
    }
    loaders
}

fn collect_efi_files(dir: &Path, files: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_efi_files(&path, files);
        } else if path.is_file() {
            files.push(path);
        }
    }
}

/// Stream probe files for the target image from the registry without pulling full layers.
/// The target image's compressed size: the sum of its layer sizes in the
/// manifest for this machine's architecture. Reads the manifest only.
pub fn image_compressed_size(image_ref: &str) -> Result<u64> {
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let manifest_json = endpoint.fetch_manifest(&endpoint.reference)?;
    layers_total_size(&endpoint.arch_layers_manifest(manifest_json)?)
}

fn layers_total_size(manifest: &serde_json::Value) -> Result<u64> {
    let layers = manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("image manifest has no layers array"))?;
    Ok(layers
        .iter()
        .filter_map(|l| l.get("size").and_then(|v| v.as_u64()))
        .sum())
}

pub fn fetch_probe_files_via_registry(image_ref: &str) -> Result<crate::scan::ProbeFiles> {
    let scratch = ScratchDir::new("bootc-migrate-scan-")
        .context("failed to create /var/tmp scratch dir for registry scan")?;
    let mut firmware = std::collections::BTreeSet::new();
    let mut dtbs = std::collections::BTreeSet::new();
    // The desktop detection (#68) reads its files from the same pass.
    let mut paths = PROBE_PATHS.to_vec();
    paths.extend(crate::de_detect::evidence_paths());
    paths.sort_unstable();
    paths.dedup();
    let skipped = extract_paths_into_dir_with(image_ref, &paths, scratch.path(), &mut |listing| {
        let names = listing_names(listing);
        crate::hardware::apply_firmware_listing(&mut firmware, &names);
        crate::hardware::apply_dtb_listing(&mut dtbs, &names);
        kernel_inventory_paths(&names)
    })?;

    Ok(probe_from_root(scratch.path(), firmware, &dtbs, skipped))
}

/// Read the probe files from a mounted copy of the image, with no registry
/// traffic. The mount is one flattened root, so no layer is skipped.
pub fn fetch_probe_files_from_root(root: &Path) -> crate::scan::ProbeFiles {
    let mut names = Vec::new();
    collect_relative_names(root, Path::new("usr/lib/firmware"), &mut names, false);
    if let Ok(kvers) = fs::read_dir(root.join("usr/lib/modules")) {
        for kver in kvers.flatten() {
            let rel = Path::new("usr/lib/modules").join(kver.file_name());
            collect_relative_names(root, &rel, &mut names, true);
        }
    }
    names.sort();
    let mut firmware = std::collections::BTreeSet::new();
    let mut dtbs = std::collections::BTreeSet::new();
    crate::hardware::apply_firmware_listing(&mut firmware, &names);
    crate::hardware::apply_dtb_listing(&mut dtbs, &names);
    probe_from_root(root, firmware, &dtbs, 0)
}

/// Push the root-relative name of every entry below `root/rel`, without
/// following symlinks. `skip_kernel_tree` leaves out `kernel/`, the module
/// objects, which the listing consumers never read.
fn collect_relative_names(root: &Path, rel: &Path, out: &mut Vec<String>, skip_kernel_tree: bool) {
    let Ok(entries) = fs::read_dir(root.join(rel)) else {
        return;
    };
    for entry in entries.flatten() {
        let child = rel.join(entry.file_name());
        let Ok(kind) = entry.file_type() else {
            continue;
        };
        if kind.is_dir() {
            if skip_kernel_tree && entry.file_name() == "kernel" {
                continue;
            }
            collect_relative_names(root, &child, out, skip_kernel_tree);
        } else {
            out.push(child.to_string_lossy().into_owned());
        }
    }
}

/// Read every probe file from a directory that holds the image's root: the
/// registry scan's scratch tree, or a local image mount.
fn probe_from_root(
    root: &Path,
    firmware: std::collections::BTreeSet<String>,
    dtbs: &std::collections::BTreeSet<String>,
    skipped: usize,
) -> crate::scan::ProbeFiles {
    let mut probe = crate::scan::ProbeFiles {
        kernel: read_target_kernel(root, firmware, dtbs).map(|k| crate::hardware::TargetKernel {
            layers_skipped: skipped,
            ..k
        }),
        software: std::sync::Arc::new(crate::software_report::target_inventory_from_root(
            root, skipped,
        )),
        desktop: Some(crate::de_detect::detect_root_desktop(root).map_err(|e| format!("{e:#}"))),
        ..Default::default()
    };

    let os_release_usr = root.join("usr/lib/os-release");
    let os_release_etc = root.join("etc/os-release");
    if os_release_usr.exists() {
        probe.os_release = fs::read_to_string(&os_release_usr).ok();
    } else if os_release_etc.exists() {
        probe.os_release = fs::read_to_string(&os_release_etc).ok();
    }

    let prep_path = root.join("usr/lib/ostree/prepare-root.conf");
    if prep_path.exists() {
        probe.prepare_root = fs::read_to_string(&prep_path).ok();
    }

    let sysusers_dir = root.join("usr/lib/sysusers.d");
    if sysusers_dir.is_dir()
        && let Ok(entries) = fs::read_dir(&sysusers_dir)
    {
        let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
        paths.sort();
        for path in paths {
            if path.extension().and_then(|s| s.to_str()) == Some("conf")
                && let Ok(content) = fs::read_to_string(&path)
            {
                probe.sysusers.push(content);
            }
        }
    }

    let mut sessions = Vec::new();
    for sess_dir_name in ["usr/share/xsessions", "usr/share/wayland-sessions"] {
        let sess_dir = root.join(sess_dir_name);
        if sess_dir.is_dir()
            && let Ok(entries) = fs::read_dir(&sess_dir)
        {
            for entry in entries.flatten() {
                if let Some(fname) = entry.file_name().to_str() {
                    sessions.push(fname.to_string());
                }
            }
        }
    }
    sessions.sort();
    probe.session_files = sessions;

    probe.has_systemd_boot_payload = !systemd_boot_payloads(root).is_empty();
    probe.target_bootloaders = collect_target_bootloaders(root);
    probe.has_bootc = root.join("usr/bin/bootc").exists() || root.join("usr/lib/bootc").exists();
    // bootc's own test (`supports_bootupd`): the binary on PATH and the
    // updates directory in the deployment.
    probe.has_bootupd = fs::symlink_metadata(root.join("usr/bin/bootupctl")).is_ok()
        && root.join("usr/lib/bootupd/updates").is_dir();
    probe.pkg_family = crate::scan::pkg_family_from_root(root);

    let dracut_modules_dir = root.join("usr/lib/dracut/modules.d");
    if dracut_modules_dir.is_dir()
        && let Ok(entries) = fs::read_dir(&dracut_modules_dir)
    {
        let mut names: Vec<String> = entries
            .flatten()
            .filter_map(|e| e.file_name().to_str().map(str::to_string))
            .collect();
        names.sort();
        probe.dracut_module_dir_names = names;
    }

    let install_dir = root.join("usr/lib/bootc/install");
    if install_dir.is_dir()
        && let Ok(entries) = fs::read_dir(&install_dir)
    {
        let mut paths: Vec<PathBuf> = entries
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.extension().and_then(|s| s.to_str()) == Some("toml"))
            .collect();
        paths.sort();
        for path in paths {
            if let Ok(content) = fs::read_to_string(&path) {
                probe.bootc_install_config = Some(content);
                break;
            }
        }
    }

    probe
}

/// Extract the target image's kernel modules for `kver` from the registry into a
/// fresh /var/tmp directory, returning the tempdir guard plus the path to the
/// extracted `usr/lib/modules/<kver>` tree.
///
/// The composefs cfs mount used elsewhere in Phase 5 can fall back to a raw
/// EROFS mount, where files past the inline threshold (xfs.ko, modules.dep.bin,
/// …) read back as zeros — so dracut cannot rebuild an initrd from that mount.
/// The registry layer stream returns real bytes, so we source the modules tree
/// from there instead (the same mechanism that extracts vmlinuz + initrd).
pub fn extract_kernel_modules_via_registry(
    image_ref: &str,
    kver: &str,
) -> Result<(tempfile::TempDir, PathBuf)> {
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let manifest_json = endpoint.fetch_manifest(&endpoint.reference)?;
    let layers_manifest = endpoint.arch_layers_manifest(manifest_json)?;
    let layers = layers_manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("image manifest has no layers array"))?;

    let scratch = tempfile::Builder::new()
        .prefix("bootc-migrate-kmods-")
        .tempdir_in(LAYER_SCRATCH_DIR)
        .context("failed to create /var/tmp scratch dir for kernel module streaming")?;
    let blob_path = scratch.path().join("layer.blob");
    let want = format!("usr/lib/modules/{kver}");

    // Newest → oldest with --skip-old-files so the newest copy of each file
    // wins (overlay semantics). The module tree is split across layers — bootc
    // images regenerate modules.dep.bin in a later layer than the kernel's .ko
    // files — so we can't stop at the first layer; we keep going until the
    // filesystem drivers the composefs+LUKS+XFS initrd actually needs (xfs,
    // erofs, overlay — shipped together in the kernel-modules layer) are present.
    // Full paths (no --strip-components) land the tree deterministically at
    // <scratch>/usr/lib/modules/<kver> regardless of the layer's leading `./`.
    let mods = scratch.path().join(&want);
    let needed_kos = [
        mods.join("kernel/fs/xfs/xfs.ko"),
        mods.join("kernel/fs/erofs/erofs.ko"),
        mods.join("kernel/fs/overlayfs/overlay.ko"),
    ];
    for layer in layers.iter().rev() {
        let digest = layer
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("layer entry has no digest"))?;
        endpoint
            .download_blob(digest, &blob_path)
            .with_context(|| format!("failed to fetch layer {}", digest))?;
        for candidate in [format!("./{want}"), want.clone()] {
            let _ = Command::new("tar")
                .arg("-xaf")
                .arg(&blob_path)
                .arg("-C")
                .arg(scratch.path())
                .args(["--skip-old-files", "--no-same-owner"])
                .arg(&candidate)
                .stderr(std::process::Stdio::null())
                .status();
        }
        let _ = fs::remove_file(&blob_path);
        if needed_kos.iter().all(|p| p.exists()) {
            break;
        }
    }

    let missing: Vec<String> = needed_kos
        .iter()
        .filter(|p| !p.exists())
        .map(|p| p.display().to_string())
        .collect();
    if !mods.join("modules.dep.bin").exists() || !missing.is_empty() {
        return Err(anyhow!(
            "incomplete kernel modules for {kver} from {image_ref} via registry \
             (missing: {})",
            if missing.is_empty() {
                "modules.dep.bin".to_string()
            } else {
                missing.join(", ")
            }
        ));
    }
    Ok((scratch, mods))
}

/// One classic cosign signature of an image, as the registry stores it: a
/// layer of the `sha256-<hex>.sig` manifest. Nothing here is verified yet.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RawCosignSignature {
    /// The simple-signing payload (the layer blob).
    pub payload: Vec<u8>,
    /// The `dev.cosignproject.cosign/signature` annotation (base64).
    pub signature: String,
    /// The `dev.sigstore.cosign/certificate` annotation (PEM), keyless only.
    pub certificate: Option<String>,
    /// The `dev.sigstore.cosign/bundle` annotation (JSON), keyless only.
    pub rekor_bundle: Option<String>,
}

/// Fetch the classic cosign signatures stored beside `image_ref` for
/// `manifest_digest`, under the tag `sha256-<hex>.sig`. The list is empty
/// when the registry has none; an error means that it could not be read.
pub fn fetch_cosign_signatures(
    image_ref: &str,
    manifest_digest: &str,
) -> Result<Vec<RawCosignSignature>> {
    let hex = sha256_digest_hex(manifest_digest)?;
    let (host, repo, _) = parse_image_ref(image_ref)?;
    let endpoint = RegistryEndpoint::resolve(&format!("{host}/{repo}:sha256-{hex}.sig"))?;
    let Some(manifest) = endpoint
        .fetch_manifest_if_present(&endpoint.reference)
        .with_context(|| format!("reading the signatures of {repo}@{manifest_digest}"))?
    else {
        return Ok(Vec::new());
    };
    let layers = manifest
        .get("layers")
        .and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("signature manifest has no layers"))?;
    let scratch = tempfile::tempdir_in(LAYER_SCRATCH_DIR)
        .or_else(|_| tempfile::tempdir())
        .context("failed to create a scratch directory for signatures")?;
    let mut out = Vec::new();
    for (i, layer) in layers.iter().enumerate() {
        let annotations = layer.get("annotations");
        let annotation = |key: &str| {
            annotations
                .and_then(|a| a.get(key))
                .and_then(|v| v.as_str())
                .map(str::to_string)
        };
        let (Some(digest), Some(signature)) = (
            layer.get("digest").and_then(|v| v.as_str()),
            annotation("dev.cosignproject.cosign/signature"),
        ) else {
            continue;
        };
        let blob = scratch.path().join(format!("payload-{i}"));
        endpoint.download_blob(digest, &blob)?;
        out.push(RawCosignSignature {
            payload: fs::read(&blob).context("failed to read signature payload")?,
            signature,
            certificate: annotation("dev.sigstore.cosign/certificate"),
            rekor_bundle: annotation("dev.sigstore.cosign/bundle"),
        });
    }
    Ok(out)
}

/// The media type (without its version) of a Sigstore bundle layer.
const SIGSTORE_BUNDLE_MEDIA_TYPE: &str = "application/vnd.dev.sigstore.bundle";

/// How many referrers of an image are read at most. An image has one
/// signature per signer plus a few attestations.
const MAX_SIGNATURE_REFERRERS: usize = 16;

/// Fetch the Sigstore bundles stored as referrers of `manifest_digest`: the
/// format cosign 3 writes. They are read from the fallback tag
/// `sha256-<hex>`, an index of the referrers, because ghcr.io has no
/// referrers API. Nothing is verified here except the blob digests. Bundles
/// that are attestations (an SBOM, provenance) are returned too; the
/// signature check tells them apart. The list is empty when the registry has
/// none; an error means that it could not be read.
pub fn fetch_sigstore_bundles(image_ref: &str, manifest_digest: &str) -> Result<Vec<Vec<u8>>> {
    let hex = sha256_digest_hex(manifest_digest)?;
    let (host, repo, _) = parse_image_ref(image_ref)?;
    let endpoint = RegistryEndpoint::resolve(&format!("{host}/{repo}:sha256-{hex}"))?;
    let Some(index) = endpoint
        .fetch_manifest_if_present(&endpoint.reference)
        .with_context(|| format!("reading the signature bundles of {repo}@{manifest_digest}"))?
    else {
        return Ok(Vec::new());
    };
    let scratch = tempfile::tempdir_in(LAYER_SCRATCH_DIR)
        .or_else(|_| tempfile::tempdir())
        .context("failed to create a scratch directory for signatures")?;
    let mut out = Vec::new();
    for (i, digest) in bundle_referrers(&index).into_iter().enumerate() {
        let manifest = endpoint.fetch_manifest(digest)?;
        for (j, layer) in bundle_layers(&manifest).into_iter().enumerate() {
            let blob = scratch.path().join(format!("bundle-{i}-{j}"));
            endpoint.download_blob(layer, &blob)?;
            out.push(fs::read(&blob).context("failed to read signature bundle")?);
        }
    }
    Ok(out)
}

/// The digests of the referrers in `index` that can hold a Sigstore bundle.
/// A referrer that names no artifact type may hold one too.
fn bundle_referrers(index: &serde_json::Value) -> Vec<&str> {
    index["manifests"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|m| {
            m["artifactType"]
                .as_str()
                .is_none_or(|t| t.starts_with(SIGSTORE_BUNDLE_MEDIA_TYPE))
        })
        .filter_map(|m| m["digest"].as_str())
        .take(MAX_SIGNATURE_REFERRERS)
        .collect()
}

/// The digests of the Sigstore bundle layers of a referrer manifest.
fn bundle_layers(manifest: &serde_json::Value) -> Vec<&str> {
    manifest["layers"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|l| {
            l["mediaType"]
                .as_str()
                .is_some_and(|t| t.starts_with(SIGSTORE_BUNDLE_MEDIA_TYPE))
        })
        .filter_map(|l| l["digest"].as_str())
        .collect()
}

/// What an image reference names in its registry at one moment.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ImageDigests {
    /// The manifest that the reference names: an index, or a single image.
    pub top: String,
    /// The image for this computer's architecture: an entry of the index, or
    /// `top` again. The index holds this digest, so a signature of `top`
    /// covers it.
    pub platform: String,
}

/// Read once what `image_ref` names. The digests come from the bytes that the
/// registry sent, never from a header.
pub fn resolve_image_digests(image_ref: &str) -> Result<ImageDigests> {
    let endpoint = RegistryEndpoint::resolve(image_ref)?;
    let body = endpoint
        .fetch_manifest_bytes(&endpoint.reference)
        .with_context(|| format!("failed to fetch the manifest of {image_ref}"))?;
    image_digests(&body, host_oci_arch()).with_context(|| format!("reading {image_ref}"))
}

/// This computer's architecture as an OCI index names it.
fn host_oci_arch() -> &'static str {
    match std::env::consts::ARCH {
        "x86_64" => "amd64",
        "aarch64" => "arm64",
        other => other,
    }
}

/// [`ImageDigests`] of a manifest's bytes, for the architecture `arch`.
fn image_digests(body: &[u8], arch: &str) -> Result<ImageDigests> {
    let manifest: serde_json::Value =
        serde_json::from_slice(body).context("failed to parse manifest JSON")?;
    let top = format!("sha256:{}", sha256_hex(body));
    if !is_manifest_index(&manifest) {
        return Ok(ImageDigests {
            platform: top.clone(),
            top,
        });
    }
    let platform = manifest["manifests"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|m| m["platform"]["architecture"] == arch)
        .and_then(|m| m["digest"].as_str())
        .ok_or_else(|| anyhow!("the index has no image for {arch}"))?;
    sha256_digest_hex(platform)?;
    Ok(ImageDigests {
        platform: platform.to_string(),
        top,
    })
}

/// Download a small file over HTTPS. At most `max_bytes` are accepted. With
/// `redirects` false, an answer that points elsewhere is an error.
pub(crate) fn fetch_https_file(url: &str, max_bytes: usize, redirects: bool) -> Result<Vec<u8>> {
    let response = Get {
        url,
        max_redirects: if redirects { 5 } else { 0 },
        timeout: Some(Duration::from_secs(120)),
        ..Get::default()
    }
    .send()
    .with_context(|| format!("failed to fetch {url}"))?;
    let status = response.status().as_u16();
    if status != 200 {
        bail!("failed to fetch {url}: HTTP {status}");
    }
    let mut body = Vec::new();
    response
        .into_body()
        .into_reader()
        .take(max_bytes as u64 + 1)
        .read_to_end(&mut body)
        .with_context(|| format!("failed to fetch {url}"))?;
    if body.len() > max_bytes {
        bail!("{url} is larger than {max_bytes} bytes");
    }
    Ok(body)
}

/// Resolved registry endpoint: base URL (scheme + host), repository, reference, and
/// optional Bearer token. Built once per image and reused for the manifest + every
/// blob fetch.
struct RegistryEndpoint {
    base_url: String,
    repo: String,
    reference: String,
    bearer: Option<String>,
}

impl RegistryEndpoint {
    fn resolve(image_ref: &str) -> Result<Self> {
        let (host, repo, reference) = parse_image_ref(image_ref)?;

        // Local development registries are allowed to use plain HTTP. Every other
        // registry must use HTTPS: falling back after a TLS failure would let a
        // network attacker turn an image pull into an unsigned plaintext fetch.
        // We probe /v2/ to confirm reachability and to discover any bearer
        // challenge.
        let candidates = registry_schemes(&host);

        // Keep every scheme's failure. Discarding them (this used to be
        // `Err(_) => continue`) collapsed a missing client, DNS failure, a
        // TLS rejection, a proxy's 403, and a 401 with no challenge into one
        // indistinguishable "could not reach registry" — which is precisely
        // the information needed to fix any of them. See bootc-migrate#187:
        // the cross-base E2E cell could not be diagnosed because the guest's
        // real failure was never reported.
        let mut failures: Vec<(String, String)> = Vec::new();
        for scheme in candidates {
            let base = format!("{}://{}", scheme, host);
            match probe_v2(&base, &repo) {
                Ok(bearer) => {
                    return Ok(RegistryEndpoint {
                        base_url: base,
                        repo,
                        reference,
                        bearer,
                    });
                }
                Err(e) => failures.push(((*scheme).to_string(), format!("{e:#}"))),
            }
        }
        Err(anyhow!(unreachable_registry_message(&host, &failures)))
    }

    fn fetch_manifest(&self, reference: &str) -> Result<serde_json::Value> {
        let body = self.fetch_manifest_bytes(reference)?;
        serde_json::from_slice(&body).context("failed to parse manifest JSON")
    }

    /// [`Self::fetch_manifest`], or `None` when the registry answers that it
    /// has no such manifest. Every other failure is an error.
    fn fetch_manifest_if_present(&self, reference: &str) -> Result<Option<serde_json::Value>> {
        let Some(body) = self.request_manifest(reference)? else {
            return Ok(None);
        };
        serde_json::from_slice(&body)
            .map(Some)
            .context("failed to parse manifest JSON")
    }

    fn fetch_manifest_bytes(&self, reference: &str) -> Result<Vec<u8>> {
        self.request_manifest(reference)?.ok_or_else(|| {
            anyhow!(
                "manifest fetch failed: the registry has no {}:{reference} (HTTP 404)",
                self.repo
            )
        })
    }

    /// The bytes of a manifest, or `None` for HTTP 404.
    fn request_manifest(&self, reference: &str) -> Result<Option<Vec<u8>>> {
        let url = format!("{}/v2/{}/manifests/{}", self.base_url, self.repo, reference);
        let response = Get {
            url: &url,
            allow_plain_http: self.base_url.starts_with("http://"),
            accept: Some(MANIFEST_ACCEPT),
            bearer: self.bearer.as_deref(),
            max_redirects: MAX_REDIRECTS,
            ..Get::default()
        }
        .send()
        .context("manifest fetch failed")?;
        let status = response.status().as_u16();
        if status == 404 {
            return Ok(None);
        }
        if status != 200 {
            bail!("manifest fetch failed: HTTP {status} from {url}");
        }
        let mut body = Vec::new();
        response
            .into_body()
            .into_reader()
            .read_to_end(&mut body)
            .with_context(|| format!("manifest fetch failed: {url}"))?;
        // A digest reference (every index -> manifest hop, and any
        // `image@sha256:...` ref) is content-addressed: check the body
        // against it before trusting a single byte of the JSON.
        if reference.contains(':') {
            verify_sha256(reference, &sha256_hex(&body))
                .with_context(|| format!("manifest {reference} failed integrity check"))?;
        }
        Ok(Some(body))
    }

    fn is_manifest_index(&self, m: &serde_json::Value) -> bool {
        is_manifest_index(m)
    }

    /// Fetch one blob and verify it against `digest` before returning. The
    /// digest is the only integrity the registry protocol offers (there is
    /// no signature on a blob), and what comes back feeds kernels, initrds,
    /// bootloaders and kernel modules that are installed as root, so a
    /// mismatch is an error, never a warning.
    fn download_blob(&self, digest: &str, dst: &Path) -> Result<()> {
        self.download_blob_tracked(digest, dst, None)
    }

    /// [`Self::download_blob`] that reports the bytes it reads to `progress`.
    fn download_blob_tracked(
        &self,
        digest: &str,
        dst: &Path,
        progress: Option<&ScanProgress>,
    ) -> Result<()> {
        // Refuse up front rather than fetch something we cannot check.
        sha256_digest_hex(digest)?;
        let mut attempt = 1;
        while let Err(e) = self.try_download_blob(digest, dst, progress) {
            // Never leave a blob that failed verification where a later
            // step could pick it up.
            let _ = fs::remove_file(dst);
            if attempt == DOWNLOAD_ATTEMPTS {
                return Err(e);
            }
            attempt += 1;
        }
        decompress_zstd_in_place(dst)
            .with_context(|| format!("failed to decompress zstd blob {digest}"))
    }

    /// One attempt to fetch a blob into `dst` and check its digest. The digest
    /// is computed on the way, so it needs no second read of the file.
    /// Bytes counted for an attempt that fails are taken back from `progress`.
    fn try_download_blob(
        &self,
        digest: &str,
        dst: &Path,
        progress: Option<&ScanProgress>,
    ) -> Result<()> {
        let mut counted = 0u64;
        let result = self.stream_blob(digest, dst, progress, &mut counted);
        if result.is_err()
            && let Some(progress) = progress
        {
            progress.rollback(counted);
        }
        result
    }

    fn stream_blob(
        &self,
        digest: &str,
        dst: &Path,
        progress: Option<&ScanProgress>,
        counted: &mut u64,
    ) -> Result<()> {
        use std::io::Write;
        let response = Get {
            url: &format!("{}/v2/{}/blobs/{digest}", self.base_url, self.repo),
            allow_plain_http: self.base_url.starts_with("http://"),
            bearer: self.bearer.as_deref(),
            max_redirects: MAX_REDIRECTS,
            ..Get::default()
        }
        .send()
        .with_context(|| format!("blob fetch failed for {digest}"))?;
        let status = response.status().as_u16();
        if status != 200 {
            bail!("blob fetch failed for {digest}: HTTP {status}");
        }
        let mut body = response.into_body().into_reader();
        let mut file =
            fs::File::create(dst).with_context(|| format!("failed to create {}", dst.display()))?;
        let mut hasher = Sha256::new();
        let mut buf = vec![0u8; 1 << 16];
        loop {
            let n = body.read(&mut buf).context("failed to read the blob")?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
            file.write_all(&buf[..n])
                .with_context(|| format!("failed to write {}", dst.display()))?;
            if let Some(progress) = progress {
                *counted += n as u64;
                progress.add_bytes(n as u64);
            }
        }
        verify_sha256(digest, &to_hex(&hasher.finalize()))
    }

    /// Resolve a (possibly multi-arch) manifest to the concrete image manifest
    /// for the current architecture.
    fn arch_layers_manifest(&self, manifest_json: serde_json::Value) -> Result<serde_json::Value> {
        if !self.is_manifest_index(&manifest_json) {
            return Ok(manifest_json);
        }
        let arch = match std::env::consts::ARCH {
            "x86_64" => "amd64",
            "aarch64" => "arm64",
            other => other,
        };
        let entries = manifest_json
            .get("manifests")
            .and_then(|v| v.as_array())
            .ok_or_else(|| anyhow!("manifest index has no manifests array"))?;
        let pick = entries
            .iter()
            .find(|m| {
                m.get("platform")
                    .and_then(|p| p.get("architecture"))
                    .and_then(|a| a.as_str())
                    == Some(arch)
            })
            .ok_or_else(|| anyhow!("manifest index has no entry for arch {}", arch))?;
        let digest = pick
            .get("digest")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("manifest index entry has no digest"))?;
        self.fetch_manifest(digest)
    }
}

fn is_manifest_index(m: &serde_json::Value) -> bool {
    match m.get("mediaType").and_then(|v| v.as_str()) {
        Some(mt) => mt.contains("manifest.list") || mt.contains("image.index"),
        None => m.get("manifests").is_some(),
    }
}

/// What a manifest request accepts.
const MANIFEST_ACCEPT: &str = "application/vnd.oci.image.manifest.v1+json, \
    application/vnd.oci.image.index.v1+json, \
    application/vnd.docker.distribution.manifest.v2+json, \
    application/vnd.docker.distribution.manifest.list.v2+json";

/// A registry can redirect a manifest or a blob, mostly to its storage.
const MAX_REDIRECTS: u32 = 10;

/// The hex part of an OCI `sha256:<64 lowercase hex>` digest.
///
/// Only sha256 is accepted: it is the one algorithm every registry uses and
/// the only one this module can verify. A manifest naming any other
/// algorithm (or a malformed digest) is refused rather than fetched
/// unchecked — a digest the client does not verify is no integrity at all.
fn sha256_digest_hex(digest: &str) -> Result<&str> {
    let hex = digest.strip_prefix("sha256:").ok_or_else(|| {
        anyhow!("unsupported digest {digest:?}: only sha256 digests can be verified")
    })?;
    if hex.len() != 64 || !hex.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        return Err(anyhow!("malformed sha256 digest {digest:?}"));
    }
    Ok(hex)
}

/// Compare the sha256 (lowercase hex) of some content against the OCI
/// digest it was requested by; fails closed on any difference.
fn verify_sha256(digest: &str, actual_hex: &str) -> Result<()> {
    let expected = sha256_digest_hex(digest)?;
    if expected != actual_hex {
        return Err(anyhow!(
            "digest mismatch: expected {digest}, got sha256:{actual_hex}"
        ));
    }
    Ok(())
}

/// Lowercase hex of a digest output.
fn to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn sha256_hex(bytes: &[u8]) -> String {
    to_hex(&sha2::Sha256::digest(bytes))
}

/// Local-development hosts that are allowed to use plain HTTP.
///
/// Public numeric addresses must not be treated as local just because they have a
/// port: that would allow a TLS failure to downgrade an image pull to HTTP.
fn host_is_plain_http(host: &str) -> bool {
    let host_only = host.rsplit_once(':').map_or(host, |(name, _)| name);
    if host_only == "localhost" {
        return true;
    }
    // IPv4-with-port like 10.0.2.2:5000. The E2E VM uses this QEMU host
    // address; loopback and RFC1918 ranges are intentional local exceptions.
    let Ok(ip) = host_only.parse::<std::net::Ipv4Addr>() else {
        return false;
    };
    ip.is_loopback() || ip.is_private()
}

fn registry_schemes(host: &str) -> &'static [&'static str] {
    if host_is_plain_http(host) {
        &["http"]
    } else {
        &["https"]
    }
}

/// Build the failure message for a registry we could not reach, naming what
/// each scheme actually did.
///
/// Pure so the shape is testable without a network: the value of this message
/// is that it distinguishes causes, and a regression to a single opaque line
/// would be invisible to any test that only checked for "could not reach".
fn unreachable_registry_message(host: &str, failures: &[(String, String)]) -> String {
    if failures.is_empty() {
        return format!("could not reach registry {host}: no scheme was attempted");
    }
    let detail = failures
        .iter()
        .map(|(scheme, err)| format!("{scheme}: {err}"))
        .collect::<Vec<_>>()
        .join("; ");
    format!("could not reach registry {host} ({detail})")
}

/// Probe `/v2/` (or `/v2/<repo>/tags/list`) to determine if the registry is reachable
/// and whether it requires a Bearer token. Returns Ok(Some(token)) if a Bearer
/// challenge was issued and we obtained a token, Ok(None) for anonymous access, Err
/// on transport failure.
fn probe_v2(base_url: &str, repo: &str) -> Result<Option<String>> {
    let url = format!("{}/v2/", base_url);
    let response = Get {
        url: &url,
        allow_plain_http: base_url.starts_with("http://"),
        timeout: Some(Duration::from_secs(10)),
        ..Get::default()
    }
    .send()
    .with_context(|| format!("probe of {url} failed"))?;
    let status = response.status();
    if status.is_success() {
        return Ok(None);
    }
    if status.as_u16() == 401 {
        // Parse Www-Authenticate: Bearer realm="...",service="...",scope="..."
        let challenge = response
            .headers()
            .get("www-authenticate")
            .and_then(|v| v.to_str().ok())
            .ok_or_else(|| anyhow!("registry returned 401 with no Www-Authenticate header"))?;
        let token = fetch_bearer_token(challenge, repo)?;
        return Ok(Some(token));
    }
    Err(anyhow!(
        "unexpected status from {}: {}",
        url,
        status.as_u16()
    ))
}

/// Build the token-endpoint URL for pull access to `repo`.
///
/// Pure so the scope can be pinned by a test: the registry's own challenge
/// scope is not trustworthy (see [`fetch_bearer_token`]), and a regression to
/// using it would otherwise only surface as a 403 inside an E2E guest.
fn token_url(realm: &str, service: Option<&str>, repo: &str) -> String {
    let scope = format!("repository:{repo}:pull");
    let mut url = format!("{}?scope={}", realm, urlencode(&scope));
    if let Some(svc) = service {
        url.push_str(&format!("&service={}", urlencode(svc)));
    }
    url
}

/// Parse the value `Bearer realm="...",service="...",scope="..."` of a
/// `Www-Authenticate` header and fetch an anonymous token. If the challenge didn't include a scope, build one for
/// pull access to `repo`.
fn fetch_bearer_token(challenge: &str, repo: &str) -> Result<String> {
    let bearer_part = challenge
        .trim()
        .strip_prefix("Bearer ")
        .ok_or_else(|| anyhow!("Www-Authenticate is not a Bearer challenge: {}", challenge))?;

    let mut realm: Option<String> = None;
    let mut service: Option<String> = None;
    let mut scope: Option<String> = None;
    for kv in bearer_part.split(',') {
        let mut it = kv.splitn(2, '=');
        let k = it.next().unwrap_or("").trim();
        let v = it.next().unwrap_or("").trim().trim_matches('"');
        match k {
            "realm" => realm = Some(v.to_string()),
            "service" => service = Some(v.to_string()),
            "scope" => scope = Some(v.to_string()),
            _ => {}
        }
    }
    let realm = realm.ok_or_else(|| anyhow!("Bearer challenge missing realm"))?;

    // Deliberately ignore the challenge's own scope. ghcr.io answers a bare
    // `/v2/` probe with a *template*:
    //
    //     Www-Authenticate: Bearer realm="https://ghcr.io/token",
    //         service="ghcr.io",scope="repository:user/image:pull"
    //
    // where `user/image` is a literal placeholder, not the repository being
    // requested. Believing it asks the token endpoint for a repo that does not
    // exist, and ghcr.io answers 403 — which is what blocked the cross-base
    // and desktop-detection scans (see bootc-migrate#187). The scope we need is
    // always derivable from the repository we are about to read, so build it.
    let _ = scope;
    let url = token_url(&realm, service.as_deref(), repo);

    let response = Get {
        url: &url,
        max_redirects: MAX_REDIRECTS,
        timeout: Some(Duration::from_secs(120)),
        ..Get::default()
    }
    .send()
    .context("token fetch failed")?;
    let status = response.status().as_u16();
    if status != 200 {
        bail!("token fetch failed: HTTP {status}");
    }
    let body: serde_json::Value = serde_json::from_reader(response.into_body().into_reader())
        .context("token endpoint did not return JSON")?;
    let token = body
        .get("token")
        .or_else(|| body.get("access_token"))
        .and_then(|v| v.as_str())
        .ok_or_else(|| anyhow!("token endpoint response has no token field"))?;
    Ok(token.to_string())
}

fn urlencode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char);
            }
            _ => out.push_str(&format!("%{:02X}", b)),
        }
    }
    out
}

/// Parse `host[:port]/repo[:tag|@digest]` into (host, repo, reference).
/// Reference is the digest if `@` was present, otherwise the tag (default `latest`).
fn parse_image_ref(image_ref: &str) -> Result<(String, String, String)> {
    let trimmed = image_ref
        .strip_prefix("docker://")
        .unwrap_or(image_ref)
        .trim_start_matches('/');
    let (host, rest) = trimmed
        .split_once('/')
        .ok_or_else(|| anyhow!("image ref {} has no repository component", image_ref))?;

    // Split reference. `@` (digest) takes priority over `:` (tag) since digest contains `:`.
    let (repo, reference) = if let Some((r, d)) = rest.split_once('@') {
        let tag_separator = r
            .rfind(':')
            .filter(|colon| r.rfind('/').is_none_or(|slash| *colon > slash));
        let repo = tag_separator.map_or(r, |colon| &r[..colon]);
        (repo.to_string(), d.to_string())
    } else if let Some((r, t)) = rest.rsplit_once(':') {
        (r.to_string(), t.to_string())
    } else {
        (rest.to_string(), "latest".to_string())
    };
    Ok((host.to_string(), repo, reference))
}

/// Try to extract a single file from one OCI layer blob to `dst`. Returns Ok(true)
/// if found, Ok(false) if the path wasn't in this layer (caller continues to the
/// next layer), Err on unexpected tar/IO failure.
///
/// OCI layer tarballs are gzip- or zstd-compressed and may store paths with or
/// without a leading `./`, so we try both forms. `tar -xaf` autodetects compression.
fn extract_one_from_layer(blob: &Path, src: &Path, dst: &Path) -> Result<bool> {
    let src_no_leading = src
        .strip_prefix("/")
        .unwrap_or(src)
        .to_string_lossy()
        .into_owned();
    let candidates = [format!("./{}", src_no_leading), src_no_leading.clone()];

    for candidate in &candidates {
        // Stream directly to disk — initrds can be ~200 MB, no reason to buffer.
        let dst_file = fs::File::create(dst).with_context(|| {
            format!(
                "failed to open destination {} for tar extract",
                dst.display()
            )
        })?;
        let status = Command::new("tar")
            .args([
                "-xaf",
                blob.to_str().ok_or_else(|| anyhow!("invalid blob path"))?,
                "-O",
                candidate,
            ])
            .stdout(dst_file)
            .stderr(std::process::Stdio::null())
            .status()
            .context("failed to invoke tar for layer extraction")?;
        if status.success() {
            // tar emitted to stdout — verify we got actual bytes (some tar versions
            // exit 0 even when the path isn't in the archive, just producing empty).
            if let Ok(meta) = fs::metadata(dst)
                && meta.len() > 0
            {
                return Ok(true);
            }
        }
        // Clean the empty destination so the next attempt starts fresh.
        let _ = fs::remove_file(dst);
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// ostree-exported layers: the real path is a hard link to the object.
    #[test]
    fn zstd_layers_are_decoded_before_tar_reads_them() {
        let dir = tempfile::tempdir().unwrap();
        let tree = dir.path().join("tree");
        fs::create_dir_all(tree.join("usr/lib/ostree")).unwrap();
        fs::write(
            tree.join("usr/lib/ostree/prepare-root.conf"),
            "[composefs]\n",
        )
        .unwrap();
        let tar_path = dir.path().join("layer.tar");
        assert!(
            Command::new("tar")
                .arg("-cf")
                .arg(&tar_path)
                .arg("-C")
                .arg(&tree)
                .arg("usr")
                .status()
                .unwrap()
                .success()
        );
        let plain = fs::read(&tar_path).unwrap();

        // zstd: replaced by the plain tar, which tar reads with no zstd program.
        let blob = dir.path().join("layer.blob");
        fs::write(&blob, zstd::encode_all(&plain[..], 3).unwrap()).unwrap();
        decompress_zstd_in_place(&blob).unwrap();
        assert_eq!(fs::read(&blob).unwrap(), plain);
        assert!(layer_listing(&blob).contains("usr/lib/ostree/prepare-root.conf"));

        // gzip and plain blobs are left for tar's own detection.
        let gz = [0x1f, 0x8b, 0x08, 0x00, 1, 2, 3];
        fs::write(&blob, gz).unwrap();
        decompress_zstd_in_place(&blob).unwrap();
        assert_eq!(fs::read(&blob).unwrap(), gz);

        // A corrupt zstd stream is an error, not an empty layer.
        let mut bad = ZSTD_MAGIC.to_vec();
        bad.extend_from_slice(b"not a zstd frame");
        fs::write(&blob, &bad).unwrap();
        assert!(decompress_zstd_in_place(&blob).is_err());
        assert!(!blob.with_extension("tar").exists());
    }

    #[test]
    fn the_download_window_is_bounded_by_count_and_bytes() {
        const MB: u64 = 1 << 20;
        for (count, bytes, next, want) in [
            // Always make progress, even with one huge layer.
            (0, 0, 50 * PARALLEL_BYTES, true),
            (1, MB, MB, true),
            (PARALLEL_LAYERS, MB, MB, false),
            (1, PARALLEL_BYTES, 1, false),
            (1, 1, u64::MAX, false),
        ] {
            assert_eq!(
                may_fetch_next(count, bytes, next),
                want,
                "{count} {bytes} {next}"
            );
        }
    }

    #[test]
    fn scan_progress_reports_layers_bytes_and_eta_throttled() {
        let mib = 1024 * 1024;
        let p = ScanProgress::new(0, 4);
        let mut st = ProgressState::default();
        // No size to go by: nothing to report.
        assert_eq!(p.report(&mut st, Duration::ZERO), None);

        let p = ScanProgress::new(1000 * mib, 4);
        let mut st = ProgressState::default();
        assert_eq!(
            p.report(&mut st, Duration::ZERO).unwrap(),
            "[scan] 0% layer 0/4 0.0/1000.0 MiB"
        );
        // Unchanged, and a change inside the throttle interval, print nothing.
        assert_eq!(p.report(&mut st, Duration::from_secs(5)), None);
        st.downloaded = 100 * mib;
        assert_eq!(p.report(&mut st, Duration::from_millis(500)), None);
        // 100 MiB in 10 s leaves 900 MiB: 90 s.
        assert_eq!(
            p.report(&mut st, Duration::from_secs(10)).unwrap(),
            "[scan] 10% layer 0/4 100.0/1000.0 MiB ETA 1m30s"
        );
        st.layers_done = 1;
        st.skipped = 400 * mib;
        assert_eq!(
            p.report(&mut st, Duration::from_secs(20)).unwrap(),
            "[scan] 50% layer 1/4 500.0/1000.0 MiB ETA 1m40s"
        );
        // The last line is never throttled, and has no ETA.
        st.downloaded = 600 * mib;
        st.layers_done = 4;
        assert_eq!(
            p.report(&mut st, Duration::from_millis(20_100)).unwrap(),
            "[scan] 100% layer 4/4 1000.0/1000.0 MiB"
        );
        // A manifest can understate its sizes.
        st.downloaded = 5000 * mib;
        assert_eq!(p.report(&mut st, Duration::from_secs(60)), None);
    }

    #[test]
    fn scan_progress_takes_back_bytes_of_a_failed_attempt() {
        let p = ScanProgress::new(1000, 1);
        p.add_bytes(300);
        p.rollback(300);
        p.rollback(1);
        assert_eq!(p.state.lock().unwrap().downloaded, 0);
    }

    #[test]
    fn eta_is_formatted_in_its_largest_units() {
        for (secs, want) in [(5, "5s"), (65, "1m05s"), (3600, "1h00m"), (7320, "2h02m")] {
            assert_eq!(format_eta(Duration::from_secs(secs)), want);
        }
        assert_eq!(estimate_remaining(0, 10, Duration::from_secs(1)), None);
        assert_eq!(estimate_remaining(1, u64::MAX, Duration::MAX), None);
        assert_eq!(
            estimate_remaining(1, u64::MAX, Duration::from_secs(u64::MAX)),
            None
        );
        assert_eq!(
            estimate_remaining(10, 30, Duration::from_secs(2)),
            Some(Duration::from_secs(6))
        );
    }

    #[test]
    fn scratch_dirs_are_forgotten_on_drop() {
        let dir = ScratchDir::new("bootc-migrate-test-").unwrap();
        let path = dir.path().to_path_buf();
        assert!(SCRATCH_DIRS.lock().unwrap().contains(&path));
        drop(dir);
        assert!(!path.exists());
        assert!(!SCRATCH_DIRS.lock().unwrap().contains(&path));
    }

    #[test]
    fn layer_member_args_end_option_parsing_before_untrusted_targets() {
        // A hard-link target lifted from an untrusted image's tar listing that
        // happens to look like a tar option (`--to-command=…` runs a command
        // per extracted file).
        let injected = "--to-command=touch /tmp/pwned".to_string();
        let args = layer_member_args(&["usr/lib/os-release"], std::slice::from_ref(&injected));

        // The `--` marker is mandatory and must come first, so GNU tar stops
        // parsing options before it ever sees the untrusted target.
        assert_eq!(args.first().map(String::as_str), Some("--"));
        let dashdash = args.iter().position(|a| a == "--").unwrap();
        let injected_at = args.iter().position(|a| *a == injected).unwrap();
        assert!(
            dashdash < injected_at,
            "`--` must precede any untrusted member so it cannot be read as an option"
        );

        // The legitimate members are still present in both forms.
        assert!(args.iter().any(|a| a == "./usr/lib/os-release"));
        assert!(args.iter().any(|a| a == "usr/lib/os-release"));
    }

    #[test]
    fn local_root_probe_reports_the_same_facts_as_the_registry_scan() {
        let root = tempfile::tempdir().unwrap();
        let write = |rel: &str, body: &str| {
            let path = root.path().join(rel);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, body).unwrap();
        };
        write("usr/lib/os-release", "ID=fedora\n");
        write(
            "usr/lib/ostree/prepare-root.conf",
            "[composefs]\nenabled = true\n",
        );
        write("usr/bin/bootc", "");
        write("usr/lib/systemd/boot/efi/systemd-bootx64.efi", "");
        write("usr/lib/firmware/amdgpu/x.bin", "");
        write(
            "usr/lib/modules/6.17.1/modules.dep",
            "kernel/fs/xfs/xfs.ko:\n",
        );
        write("usr/lib/modules/6.17.1/dtb/qcom/board.dtb", "");
        write("usr/lib/modules/6.17.1/kernel/fs/xfs/xfs.ko", "");

        let probe = fetch_probe_files_from_root(root.path());
        assert!(probe.has_bootc);
        assert!(probe.has_systemd_boot_payload);
        assert!(probe.os_release.is_some() && probe.prepare_root.is_some());
        let kernel = probe.kernel.unwrap();
        assert_eq!(kernel.kver, "6.17.1");
        assert!(kernel.firmware.contains("amdgpu/x.bin"));
        assert!(kernel.dtbs.contains("dtb/qcom/board.dtb"));
        assert_eq!(kernel.layers_skipped, 0);
    }

    #[test]
    fn listing_names_strip_fields_and_link_suffixes() {
        let listing = "\
-rw-r--r-- root/root    1024 2026-09-01 00:00 ./usr/lib/firmware/iwlwifi-cc-a0-77.ucode.xz
lrwxrwxrwx root/root       0 2026-09-01 00:00 usr/lib/firmware/nvidia/ad103 -> ad102
hrw-r--r-- root/root       0 2026-09-01 00:00 usr/lib/modules/6.17.1/modules.dep link to sysroot/ostree/repo/objects/ab/cd.file
drwxr-xr-x root/root       0 2026-09-01 00:00 usr/lib/firmware/
-rw-r--r-- root/root      12 2026-09-01 00:00 usr/share/doc/a file with spaces
garbage
";
        assert_eq!(
            listing_names(listing),
            vec![
                "usr/lib/firmware/iwlwifi-cc-a0-77.ucode.xz",
                "usr/lib/firmware/nvidia/ad103",
                "usr/lib/modules/6.17.1/modules.dep",
                "usr/lib/firmware/",
                "usr/share/doc/a file with spaces",
            ]
        );
    }

    #[test]
    fn kernel_inventory_paths_pick_only_the_modules_index_files() {
        let names: Vec<String> = [
            "usr/lib/modules/6.17.1/modules.dep",
            "usr/lib/modules/6.17.1/modules.dep.bin",
            "usr/lib/modules/6.17.1/modules.alias",
            "usr/lib/modules/6.17.1/modules.builtin.alias",
            "usr/lib/modules/6.17.1/modules.builtin",
            "usr/lib/modules/6.17.1/modules.builtin.modinfo",
            "usr/lib/modules/6.17.1/devicetree",
            "usr/lib/modules/6.17.1/kernel/fs/xfs/xfs.ko.xz",
            // An arm64 kernel ships ~1500 of these, nested per vendor, and
            // only their names are read: extracting them is pure cost.
            "usr/lib/modules/6.17.1/dtb/qcom/sc8280xp-lenovo-thinkpad-x13s.dtb",
            "usr/lib/modules/6.17.1/dtbs/rockchip/rk3399-pinephone-pro.dtb",
            "usr/lib/modules/6.17.1/sc8280xp.dtb",
            "usr/lib/modules//modules.dep",
            "usr/lib/firmware/modules.dep",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        assert_eq!(
            kernel_inventory_paths(&names),
            vec![
                "usr/lib/modules/6.17.1/modules.dep",
                "usr/lib/modules/6.17.1/modules.alias",
                "usr/lib/modules/6.17.1/modules.builtin.alias",
                "usr/lib/modules/6.17.1/modules.builtin",
                "usr/lib/modules/6.17.1/modules.builtin.modinfo",
                "usr/lib/modules/6.17.1/devicetree",
            ]
        );
    }

    #[test]
    fn target_kernel_built_from_extracted_index_files() {
        let root = tempfile::tempdir().unwrap();
        // No modules at all: no inventory, which the hardware check reports
        // as "could not check", never as a pass.
        assert_eq!(
            read_target_kernel(root.path(), Default::default(), &Default::default()),
            None
        );

        let old = root.path().join("usr/lib/modules/6.16.0");
        let new = root.path().join("usr/lib/modules/6.17.1");
        let half = root.path().join("usr/lib/modules/6.99.0");
        for d in [&old, &new, &half] {
            fs::create_dir_all(d).unwrap();
        }
        fs::write(old.join("modules.dep"), "kernel/old.ko.xz:\n").unwrap();
        // A newer directory without modules.dep (leftover) is not a kernel.
        fs::write(half.join("modules.alias"), "alias x y\n").unwrap();
        fs::write(
            new.join("modules.dep"),
            "kernel/drivers/net/wireless/intel/iwlwifi/iwlwifi.ko.xz: kernel/net/wireless/cfg80211.ko.xz\n",
        )
        .unwrap();
        fs::write(
            new.join("modules.builtin"),
            "kernel/drivers/hid/hid-generic.ko\n",
        )
        .unwrap();
        fs::write(
            new.join("modules.alias"),
            "alias pci:v00008086d0000A0F0sv*sd*bc*sc*i* iwlwifi\n",
        )
        .unwrap();
        fs::write(
            new.join("modules.builtin.alias"),
            "alias hid:b*g0001v*p* hid_generic\n",
        )
        .unwrap();
        let fw: std::collections::BTreeSet<String> = ["iwlwifi-cc-a0-77.ucode".to_string()].into();
        let k = read_target_kernel(root.path(), fw.clone(), &Default::default()).unwrap();
        assert_eq!(k.kver, "6.17.1");
        assert!(
            k.modules.contains("iwlwifi") && k.modules.len() == 1,
            "{:?}",
            k.modules
        );
        assert!(k.builtin.contains("hid_generic"));
        assert!(
            !k.builtin.contains("acpi"),
            "no modules.builtin.modinfo yet"
        );
        fs::write(
            new.join("modules.builtin.modinfo"),
            b"acpi.parm=ec_event_clearing:x\0",
        )
        .unwrap();
        let k = read_target_kernel(root.path(), fw.clone(), &Default::default()).unwrap();
        assert!(k.builtin.contains("acpi") && k.builtin.contains("hid_generic"));
        assert_eq!(k.aliases.len(), 2);
        assert_eq!(k.firmware, fw);
    }

    /// The real shape of an arm64 target: the DTB lives three directories
    /// below the module directory and is never extracted, so the inventory
    /// has to come from the layer listing alone (#461).
    #[test]
    fn nested_dtbs_are_discovered_from_the_layer_listing() {
        let listing = "\
-rw-r--r-- root/root  1048576 2026-09-01 00:00 ./usr/lib/modules/6.17.1/modules.dep
-rw-r--r-- root/root    71680 2026-09-01 00:00 usr/lib/modules/6.17.1/dtb/qcom/sc8280xp-lenovo-thinkpad-x13s.dtb
-rw-r--r-- root/root    71680 2026-09-01 00:00 usr/lib/modules/6.16.0/dtb/qcom/sc8280xp-crd.dtb
-rw-r--r-- root/root   123456 2026-09-01 00:00 usr/lib/modules/6.17.1/kernel/fs/xfs/xfs.ko.xz
";
        let names = listing_names(listing);
        assert!(
            !kernel_inventory_paths(&names)
                .iter()
                .any(|p| p.ends_with(".dtb")),
            "no DTB blob may be extracted"
        );
        let mut dtb_names = std::collections::BTreeSet::new();
        crate::hardware::apply_dtb_listing(&mut dtb_names, &names);

        let root = tempfile::tempdir().unwrap();
        let dir = root.path().join("usr/lib/modules/6.17.1");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("modules.dep"), "kernel/fs/xfs/xfs.ko.xz:\n").unwrap();
        let k = read_target_kernel(root.path(), Default::default(), &dtb_names).unwrap();
        assert!(k.has_devicetree);
        // Only this kernel's DTBs, named below its own module directory.
        assert_eq!(
            k.dtbs,
            ["dtb/qcom/sc8280xp-lenovo-thinkpad-x13s.dtb".to_string()].into()
        );
    }

    /// #386's Secure Boot preflight inspects the loaders collected here; on
    /// an aarch64 image they are the `aa64` payloads, and matching only the
    /// `x64` names left it with nothing to inspect.
    #[test]
    fn bootloaders_are_collected_for_every_efi_architecture() {
        let root = tempfile::tempdir().unwrap();
        let efi = root.path().join("usr/lib/systemd/boot/efi");
        let updates = root.path().join("usr/lib/bootupd/updates/EFI/postmarketos");
        fs::create_dir_all(&efi).unwrap();
        fs::create_dir_all(&updates).unwrap();
        fs::write(efi.join("systemd-bootaa64.efi"), b"not a PE image").unwrap();
        for name in ["shimaa64.efi", "BOOTAA64.EFI", "grubaa64.efi", "mmaa64.efi"] {
            fs::write(updates.join(name), b"not a PE image").unwrap();
        }

        let loaders = collect_target_bootloaders(root.path());
        let found: Vec<(TargetBootloaderKind, &str)> =
            loaders.iter().map(|l| (l.kind, l.path.as_str())).collect();
        assert_eq!(
            found,
            vec![
                (
                    TargetBootloaderKind::SystemdBoot,
                    "usr/lib/systemd/boot/efi/systemd-bootaa64.efi"
                ),
                (
                    TargetBootloaderKind::Shim,
                    "usr/lib/bootupd/updates/EFI/postmarketos/BOOTAA64.EFI"
                ),
                (
                    TargetBootloaderKind::Shim,
                    "usr/lib/bootupd/updates/EFI/postmarketos/shimaa64.efi"
                ),
            ],
            "second-stage loaders (grub, MokManager) are not firmware-launched"
        );
        assert!(!systemd_boot_payloads(root.path()).is_empty());
    }

    #[test]
    fn efi_payload_names_match_only_known_architectures() {
        for name in ["shimx64.efi", "shimaa64.efi", "shimia32.efi"] {
            assert!(is_efi_payload(name, "shim"), "{name}");
        }
        for name in [
            "shim.efi",
            "shimriscv64.efi",
            "shimx64.efi.signed",
            "shimx64",
        ] {
            assert!(!is_efi_payload(name, "shim"), "{name}");
        }
        assert!(is_efi_payload("bootaa64.efi", "boot"));
        assert!(!is_efi_payload("bootaa64.efi", "shim"));
    }

    #[test]
    fn hardlink_targets_from_tar_listing() {
        let listing = "\
-rw-r--r-- root/root       197 2026-09-01 00:00 sysroot/ostree/repo/objects/ab/cdef.file
hrw-r--r-- root/root         0 2026-09-01 00:00 usr/lib/os-release link to sysroot/ostree/repo/objects/ab/cdef.file
hrwxr-xr-x root/root         0 2026-09-01 00:00 ./usr/bin/bootupctl link to sysroot/ostree/repo/objects/12/3456.file
hrw-r--r-- root/root         0 2026-09-01 00:00 usr/lib/sysusers.d/basic.conf link to sysroot/ostree/repo/objects/78/9abc.file
hrw-r--r-- root/root         0 2026-09-01 00:00 usr/share/doc/x link to sysroot/ostree/repo/objects/de/f012.file
lrwxrwxrwx root/root         0 2026-09-01 00:00 etc/os-release -> ../usr/lib/os-release
";
        let got = hardlink_targets_from_listing(
            listing,
            &[
                "usr/lib/os-release",
                "usr/bin/bootupctl",
                "usr/lib/sysusers.d",
            ],
        );
        assert_eq!(
            got,
            vec![
                "sysroot/ostree/repo/objects/ab/cdef.file",
                "sysroot/ostree/repo/objects/12/3456.file",
                "sysroot/ostree/repo/objects/78/9abc.file",
            ]
        );
    }

    #[test]
    #[ignore]
    fn live_ghcr_scan_smoke() {
        // Exercises RegistryEndpoint::resolve + fetch_manifest against the real
        // ghcr.io. Ignored by default (needs network); run with --ignored.
        let caps = crate::scan::scan_target_image("ghcr.io/projectbluefin/dakota:stable");
        match caps {
            Ok(_) => println!("LIVE OK: scanned ghcr.io/projectbluefin/dakota:stable"),
            Err(e) => panic!("LIVE FAIL: {e:#}"),
        }
    }

    /// ghcr.io answers a bare `/v2/` probe with a TEMPLATE scope —
    /// `repository:user/image:pull`, where `user/image` is a literal
    /// placeholder. Asking the token endpoint for that placeholder returns
    /// 403, which is what blocked the cross-base and desktop-detection scans
    /// (bootc-migrate#187). Verified against the live endpoint:
    /// `scope=repository%3Auser%2Fimage%3Apull` -> HTTP 403;
    /// `scope=repository%3Aprojectbluefin%2Fdakota%3Apull` -> HTTP 200.
    ///
    /// So the scope must come from the repository we are about to read, never
    /// from the challenge.
    #[test]
    fn token_url_scopes_to_the_requested_repo_not_the_challenge_placeholder() {
        let url = token_url(
            "https://ghcr.io/token",
            Some("ghcr.io"),
            "projectbluefin/dakota",
        );

        assert!(
            url.contains("scope=repository%3Aprojectbluefin%2Fdakota%3Apull"),
            "scope must name the real repo, urlencoded: {url}"
        );
        assert!(
            !url.contains("user%2Fimage"),
            "the ghcr.io placeholder must never reach the token endpoint: {url}"
        );
        assert!(url.starts_with("https://ghcr.io/token?"), "{url}");
        assert!(
            url.contains("&service=ghcr.io"),
            "service must be forwarded: {url}"
        );
    }

    /// A registry whose challenge omits `service` still gets a usable URL.
    #[test]
    fn token_url_omits_service_when_the_challenge_had_none() {
        let url = token_url("https://example.test/token", None, "org/img");
        assert_eq!(
            url,
            "https://example.test/token?scope=repository%3Aorg%2Fimg%3Apull"
        );
    }

    /// The whole point of this message is that it separates causes. #187
    /// stalled because every failure mode collapsed into one opaque
    /// "could not reach registry", so a guest that simply lacked `curl` was
    /// indistinguishable from one with no route to the registry.
    #[test]
    fn unreachable_registry_message_names_each_scheme_failure() {
        let failures = vec![
            (
                "https".to_string(),
                "probe of https://ghcr.io/v2/ failed: certificate verify failed".to_string(),
            ),
            (
                "http".to_string(),
                "probe of http://ghcr.io/v2/ failed: Could not resolve host".to_string(),
            ),
        ];
        let msg = unreachable_registry_message("ghcr.io", &failures);

        assert!(msg.contains("ghcr.io"), "must name the host: {msg}");
        // Both attempts must survive, and be attributable to their scheme.
        assert!(
            msg.contains("https:"),
            "must attribute the https failure: {msg}"
        );
        assert!(
            msg.contains("http:"),
            "must attribute the http failure: {msg}"
        );
        assert!(
            msg.contains("certificate verify failed"),
            "the first scheme's cause must stay legible: {msg}"
        );
        assert!(
            msg.contains("Could not resolve host"),
            "the second scheme's distinct cause must not be dropped: {msg}"
        );
    }

    /// Defensive: an empty failure list must not render as a bare, causeless
    /// "could not reach registry" that looks like the old opaque message.
    #[test]
    fn unreachable_registry_message_is_explicit_when_nothing_was_tried() {
        let msg = unreachable_registry_message("example.test", &[]);
        assert!(msg.contains("no scheme was attempted"), "{msg}");
    }

    #[test]
    fn image_digests_pick_the_entry_of_this_architecture() {
        let hex = |c: char| format!("sha256:{}", c.to_string().repeat(64));
        let single = br#"{"mediaType":"application/vnd.oci.image.manifest.v1+json"}"#;
        let own = format!("sha256:{}", sha256_hex(single));
        assert_eq!(
            image_digests(single, "amd64").unwrap(),
            ImageDigests {
                top: own.clone(),
                platform: own
            }
        );
        let index = |digest: &str| {
            serde_json::json!({
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [
                    {"digest": hex('a'), "platform": {"architecture": "arm64"}},
                    {"digest": digest, "platform": {"architecture": "amd64"}},
                ],
            })
            .to_string()
            .into_bytes()
        };
        let body = index(&hex('b'));
        let got = image_digests(&body, "amd64").unwrap();
        assert_eq!(got.platform, hex('b'));
        assert_eq!(got.top, format!("sha256:{}", sha256_hex(&body)));
        assert!(image_digests(&body, "riscv64").is_err());
        assert!(image_digests(&index("sha256:short"), "amd64").is_err());
    }

    #[test]
    fn bundle_referrers_skip_other_artifacts() {
        let index = serde_json::json!({"manifests": [
            {"digest": "sha256:a", "artifactType": "application/vnd.dev.sigstore.bundle.v0.3+json"},
            {"digest": "sha256:b", "artifactType": "application/vnd.spdx+json"},
            {"digest": "sha256:c"},
        ]});
        assert_eq!(bundle_referrers(&index), ["sha256:a", "sha256:c"]);
        assert!(bundle_referrers(&serde_json::json!({})).is_empty());
        let manifest = serde_json::json!({"layers": [
            {"digest": "sha256:d", "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"},
            {"digest": "sha256:e", "mediaType": "text/plain"},
        ]});
        assert_eq!(bundle_layers(&manifest), ["sha256:d"]);
    }

    #[test]
    fn image_ref_with_tag() {
        let (host, repo, r) = parse_image_ref("ghcr.io/projectbluefin/dakota:stable").unwrap();
        assert_eq!(host, "ghcr.io");
        assert_eq!(repo, "projectbluefin/dakota");
        assert_eq!(r, "stable");
    }

    #[test]
    fn image_ref_docker_prefix_and_default_tag() {
        let (host, repo, r) = parse_image_ref("docker://quay.io/fedora/fedora-bootc").unwrap();
        assert_eq!(host, "quay.io");
        assert_eq!(repo, "fedora/fedora-bootc");
        assert_eq!(r, "latest");
    }

    #[test]
    fn image_ref_digest_wins_over_colon() {
        // The digest itself contains ':' — '@' must take priority.
        let (_, repo, r) = parse_image_ref("ghcr.io/org/img@sha256:abcdef0123456789").unwrap();
        assert_eq!(repo, "org/img");
        assert_eq!(r, "sha256:abcdef0123456789");
    }

    #[test]
    fn image_ref_digest_drops_tag_from_repository() {
        for (image_ref, expected_host) in [
            ("ghcr.io/org/img:stable@sha256:abcdef0123456789", "ghcr.io"),
            (
                "127.0.0.1:5000/org/img:stable@sha256:abcdef0123456789",
                "127.0.0.1:5000",
            ),
        ] {
            let (host, repo, reference) = parse_image_ref(image_ref).unwrap();
            assert_eq!(host, expected_host);
            assert_eq!(repo, "org/img");
            assert_eq!(reference, "sha256:abcdef0123456789");
        }
    }

    #[test]
    fn image_ref_with_registry_port() {
        // rsplit_once(':') must pick the TAG colon, not the port colon.
        let (host, repo, r) = parse_image_ref("127.0.0.1:5000/bluefin:stable").unwrap();
        assert_eq!(host, "127.0.0.1:5000");
        assert_eq!(repo, "bluefin");
        assert_eq!(r, "stable");
    }

    #[test]
    fn image_ref_without_repo_component_errors() {
        assert!(parse_image_ref("just-a-name").is_err());
    }

    #[test]
    fn plain_http_hosts() {
        assert!(host_is_plain_http("localhost"));
        assert!(host_is_plain_http("localhost:5000"));
        assert!(host_is_plain_http("10.0.2.2:5000"));
        assert!(host_is_plain_http("127.0.0.1"));
        assert!(host_is_plain_http("192.168.1.10:5000"));
        assert!(host_is_plain_http("172.16.0.1:5000"));
        assert!(!host_is_plain_http("ghcr.io"));
        assert!(!host_is_plain_http("quay.io:443"));
        assert!(!host_is_plain_http("localhost.attacker.example"));
        assert!(!host_is_plain_http("8.8.8.8:5000"));
        assert!(!host_is_plain_http("172.32.0.1:5000"));
        // Not a full dotted quad — must stay HTTPS.
        assert!(!host_is_plain_http("10.0.2"));
    }

    #[test]
    fn transport_policy_has_no_remote_plaintext_retry() {
        for (host, expected) in [
            ("ghcr.io", &["https"][..]),
            ("quay.io:443", &["https"][..]),
            ("8.8.8.8:5000", &["https"][..]),
            ("localhost.attacker.example", &["https"][..]),
            ("localhost:5000", &["http"][..]),
            ("10.0.2.2:5000", &["http"][..]),
        ] {
            assert_eq!(registry_schemes(host), expected, "{host}");
        }
    }

    #[test]
    fn urlencode_reserved_and_unreserved() {
        assert_eq!(urlencode("repo/pull:read"), "repo%2Fpull%3Aread");
        assert_eq!(urlencode("abc-XYZ_0.9~"), "abc-XYZ_0.9~");
    }

    #[test]
    fn layers_total_size_sums_layer_sizes() {
        let m = serde_json::json!({"layers": [{"size": 10}, {"size": 32}, {"digest": "x"}]});
        assert_eq!(layers_total_size(&m).unwrap(), 42);
        assert!(layers_total_size(&serde_json::json!({})).is_err());
    }

    #[test]
    fn manifest_index_detection() {
        let ep = RegistryEndpoint {
            base_url: "https://example.invalid".into(),
            repo: "r".into(),
            reference: "t".into(),
            bearer: None,
        };
        let index: serde_json::Value = serde_json::json!({
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": []
        });
        let list: serde_json::Value = serde_json::json!({
            "mediaType": "application/vnd.docker.distribution.manifest.list.v2+json"
        });
        let image: serde_json::Value = serde_json::json!({
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "layers": []
        });
        // Media-type-less docker registries: presence of `manifests` decides.
        let bare: serde_json::Value = serde_json::json!({ "manifests": [] });
        assert!(ep.is_manifest_index(&index));
        assert!(ep.is_manifest_index(&list));
        assert!(!ep.is_manifest_index(&image));
        assert!(ep.is_manifest_index(&bare));
    }

    #[test]
    fn arch_manifest_passthrough_for_plain_manifest() {
        let ep = RegistryEndpoint {
            base_url: "https://example.invalid".into(),
            repo: "r".into(),
            reference: "t".into(),
            bearer: None,
        };
        let image: serde_json::Value = serde_json::json!({
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "layers": [{"digest": "sha256:aaa"}]
        });
        // A non-index manifest must pass through untouched (no network).
        let out = ep.arch_layers_manifest(image.clone()).unwrap();
        assert_eq!(out, image);
    }

    const EMPTY_SHA256: &str = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
    const ABC_SHA256: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

    #[test]
    fn sha256_digest_hex_accepts_only_well_formed_sha256() {
        let good = format!("sha256:{EMPTY_SHA256}");
        assert_eq!(sha256_digest_hex(&good).unwrap(), EMPTY_SHA256);

        let bad = [
            ("no algorithm", EMPTY_SHA256.to_string()),
            (
                "other algorithm",
                format!("sha512:{EMPTY_SHA256}{EMPTY_SHA256}"),
            ),
            ("too short", format!("sha256:{}", &EMPTY_SHA256[..63])),
            ("too long", format!("sha256:{EMPTY_SHA256}0")),
            (
                "uppercase hex",
                format!("sha256:{}", EMPTY_SHA256.to_uppercase()),
            ),
            ("non-hex", format!("sha256:{}zz", &EMPTY_SHA256[..62])),
            ("empty", String::new()),
        ];
        for (why, digest) in bad {
            assert!(sha256_digest_hex(&digest).is_err(), "{why}: {digest:?}");
        }
    }

    #[test]
    fn verify_sha256_fails_closed_on_mismatch() {
        let digest = format!("sha256:{ABC_SHA256}");
        assert!(verify_sha256(&digest, ABC_SHA256).is_ok());

        let err = verify_sha256(&digest, EMPTY_SHA256).unwrap_err();
        let msg = format!("{err:#}");
        assert!(msg.contains("digest mismatch"), "{msg}");
        assert!(msg.contains(ABC_SHA256), "expected digest named: {msg}");
        assert!(msg.contains(EMPTY_SHA256), "actual digest named: {msg}");

        // A digest we cannot check is a failure, not a pass.
        assert!(verify_sha256("sha512:abc", ABC_SHA256).is_err());
    }

    #[test]
    fn sha256_hex_matches_known_vectors() {
        assert_eq!(sha256_hex(b""), EMPTY_SHA256);
        assert_eq!(sha256_hex(b"abc"), ABC_SHA256);
    }

    /// Serve `blobs` (path suffix, delay, body) over HTTP on localhost.
    fn serve_blobs(blobs: Vec<(String, u64, Vec<u8>)>) -> String {
        use std::io::{BufRead, BufReader, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let blobs = std::sync::Arc::new(blobs);
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let (mut stream, blobs) = (stream.unwrap(), blobs.clone());
                std::thread::spawn(move || {
                    let mut lines = BufReader::new(stream.try_clone().unwrap()).lines();
                    let request = lines.next().unwrap().unwrap();
                    while !lines.next().unwrap().unwrap().is_empty() {}
                    let path = request.split(' ').nth(1).unwrap();
                    match blobs.iter().find(|(suffix, ..)| path.ends_with(suffix)) {
                        Some((_, delay, body)) => {
                            std::thread::sleep(std::time::Duration::from_millis(*delay));
                            let head = format!(
                                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                                body.len()
                            );
                            stream.write_all(head.as_bytes()).unwrap();
                            stream.write_all(body).unwrap();
                        }
                        None => stream
                            .write_all(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
                            .unwrap(),
                    }
                });
            }
        });
        url
    }

    /// A blob that fails its digest check leaves no bytes counted; one that
    /// passes leaves its size.
    #[test]
    fn blob_download_counts_bytes_and_rolls_back_failed_attempts() {
        let good = b"good layer".to_vec();
        let good_digest = format!("sha256:{}", sha256_hex(&good));
        let bad_digest = format!("sha256:{}", sha256_hex(b"expected"));
        let endpoint = RegistryEndpoint {
            base_url: serve_blobs(vec![
                (good_digest.clone(), 0, good.clone()),
                (bad_digest.clone(), 0, b"corrupt".to_vec()),
            ]),
            repo: "org/image".into(),
            reference: "latest".into(),
            bearer: None,
        };
        let dir = tempfile::tempdir().unwrap();
        let progress = ScanProgress::new(1000, 2);
        endpoint
            .download_blob_tracked(&bad_digest, &dir.path().join("bad"), Some(&progress))
            .unwrap_err();
        assert_eq!(progress.state.lock().unwrap().downloaded, 0);
        endpoint
            .download_blob_tracked(&good_digest, &dir.path().join("good"), Some(&progress))
            .unwrap();
        assert_eq!(progress.state.lock().unwrap().downloaded, good.len() as u64);
    }

    /// Layers that finish out of order are still applied in manifest order,
    /// and a layer that is missing or corrupt is an error for that layer only.
    #[test]
    fn layers_are_applied_in_manifest_order() {
        let count = PARALLEL_LAYERS + 3;
        let mut blobs = Vec::new();
        let mut layers = Vec::new();
        for i in 0..count {
            let body = format!("layer {i}").into_bytes();
            let digest = format!("sha256:{}", sha256_hex(&body));
            layers.push(serde_json::json!({ "digest": digest, "size": body.len() }));
            // The earlier the layer, the later it arrives.
            let delay = 40 * (count - i) as u64;
            match i {
                1 => blobs.push((digest, 0, b"corrupt".to_vec())),
                2 => {}
                _ => blobs.push((digest, delay, body)),
            }
        }
        layers.push(serde_json::json!({ "size": 1 }));
        let endpoint = RegistryEndpoint {
            base_url: serve_blobs(blobs),
            repo: "org/image".into(),
            reference: "latest".into(),
            bearer: None,
        };
        let scratch = tempfile::tempdir().unwrap();
        let mut seen = Vec::new();
        for_each_layer(
            &endpoint,
            &layers,
            scratch.path(),
            None,
            &mut |_, fetched| {
                seen.push(fetched.ok().map(|(blob, _)| {
                    let body = fs::read_to_string(&blob).unwrap();
                    fs::remove_file(&blob).unwrap();
                    body
                }));
                Ok(())
            },
        )
        .unwrap();
        let mut want: Vec<_> = (0..count).map(|i| Some(format!("layer {i}"))).collect();
        want[1] = None;
        want[2] = None;
        want.push(None);
        assert_eq!(seen, want);
        assert_eq!(fs::read_dir(scratch.path()).unwrap().count(), 0);
    }

    #[test]
    fn probe_from_root_sorts_directory_listings() {
        let root = tempfile::tempdir().unwrap();
        for m in ["51bootc", "50ostree", "90x"] {
            fs::create_dir_all(root.path().join("usr/lib/dracut/modules.d").join(m)).unwrap();
        }
        let install = root.path().join("usr/lib/bootc/install");
        fs::create_dir_all(&install).unwrap();
        fs::write(install.join("20-b.toml"), "b").unwrap();
        fs::write(install.join("10-a.toml"), "a").unwrap();
        let probe = fetch_probe_files_from_root(root.path());
        assert_eq!(
            probe.dracut_module_dir_names,
            ["50ostree", "51bootc", "90x"]
        );
        assert_eq!(probe.bootc_install_config.as_deref(), Some("a"));
    }
}
