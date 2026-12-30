//! Who signs which image, from the Bootables catalog (tuna-os/bootables).
//!
//! The catalog names, for each image that it lists, the GitHub repository
//! whose workflow or key signs it. It is downloaded from a fixed address and
//! used only when a run of the catalog's own publish workflow on `main` signed
//! it. `helper/internal/bootables` reads the same file by the same rules for
//! the USB stick. This tool runs as root on the host, often without the app
//! and so without that helper, and checks the file itself.
//!
//! The catalog decides only which signer to expect. The image's signature is
//! still checked ([`crate::image_signature`]). That is why an entry counts
//! here even when Bootables hides it or its latest check failed: those say
//! whether to recommend the system, not who signs it.

use anyhow::{Context, Result, anyhow, bail};
use serde::Deserialize;

use crate::image_signature::{KeySigner, KeylessSigner, Signer, TrustRoot, verify_blob};

/// GitHub Pages serves the catalog; bootables.org is behind a proxy that
/// refuses some clients that are not browsers.
const CATALOG_URL: &str = "https://tuna-os.github.io/bootables/v1/catalog.json";
const BUNDLE_URL: &str = "https://tuna-os.github.io/bootables/v1/catalog.json.sigstore.json";
const MAX_CATALOG_BYTES: usize = 16 << 20;
const MAX_BUNDLE_BYTES: usize = 1 << 20;

/// The catalog version that this tool reads.
const SCHEMA_VERSION: u64 = 1;

/// The run that signs the catalog.
fn catalog_signer() -> KeylessSigner {
    KeylessSigner {
        repository: "tuna-os/bootables".into(),
        branch: "main".into(),
        workflow: Some(".github/workflows/publish.yml".into()),
    }
}

/// The part of the catalog that says who signs an image.
#[derive(Debug, Deserialize)]
pub struct Catalog {
    #[serde(rename = "schemaVersion")]
    schema_version: u64,
    entries: Vec<Entry>,
}

#[derive(Debug, Deserialize)]
struct Entry {
    /// `host/repo`, without a tag.
    image: String,
    tag: String,
    #[serde(rename = "escapeHatch")]
    escape_hatch: Option<EscapeHatch>,
}

#[derive(Debug, Deserialize)]
struct EscapeHatch {
    signer: Option<RawSigner>,
}

#[derive(Debug, Deserialize)]
struct RawSigner {
    #[serde(default)]
    keyless: String,
    #[serde(default)]
    key: String,
    #[serde(rename = "keySha256", default)]
    key_sha256: String,
}

impl Catalog {
    /// Download the catalog and check who signed it.
    pub fn fetch(root: &TrustRoot) -> Result<Self> {
        let get = |url, max| crate::registry::fetch_https_file(url, max, true);
        let catalog = get(CATALOG_URL, MAX_CATALOG_BYTES)?;
        let bundle = get(BUNDLE_URL, MAX_BUNDLE_BYTES)?;
        verify_blob(root, &catalog_signer(), &bundle, &catalog)
            .context("the signature of the catalog is not valid")?;
        Self::parse(&catalog)
    }

    fn parse(json: &[u8]) -> Result<Self> {
        let catalog: Self = serde_json::from_slice(json).context("invalid catalog")?;
        if catalog.schema_version != SCHEMA_VERSION {
            bail!(
                "the catalog has version {}, and this tool reads version {SCHEMA_VERSION}",
                catalog.schema_version
            );
        }
        Ok(catalog)
    }

    /// The signers that the catalog names for `image` (`host/repo`), none when
    /// it does not list the image. The entry for `tag` decides. A tag that is
    /// not listed, or a digest (`None`), may have the signer of any listed tag
    /// of the same image. A signer that cannot be read is an error.
    pub fn signers(&self, image: &str, tag: Option<&str>) -> Result<Vec<Signer>> {
        let listed: Vec<(&str, &RawSigner)> = self
            .entries
            .iter()
            .filter(|e| e.image == image)
            .filter_map(|e| Some((e.tag.as_str(), e.escape_hatch.as_ref()?.signer.as_ref()?)))
            .collect();
        let exact: Vec<_> = listed
            .iter()
            .filter(|(t, _)| Some(*t) == tag)
            .copied()
            .collect();
        let chosen = if exact.is_empty() { listed } else { exact };
        let mut signers = Vec::new();
        for (_, raw) in chosen {
            let signer = parse_signer(raw)
                .with_context(|| format!("the catalog's signer of {image} is not valid"))?;
            if !signers.contains(&signer) {
                signers.push(signer);
            }
        }
        Ok(signers)
    }
}

#[cfg(test)]
impl Catalog {
    /// `image:tag` of every entry that names a signer.
    pub(crate) fn listed_references(&self) -> Vec<String> {
        self.entries
            .iter()
            .filter(|e| e.escape_hatch.as_ref().is_some_and(|h| h.signer.is_some()))
            .map(|e| format!("{}:{}", e.image, e.tag))
            .collect()
    }
}

/// Exactly one of `keyless`, or `key` with `keySha256`.
fn parse_signer(raw: &RawSigner) -> Result<Signer> {
    let is_key = !raw.key.is_empty() || !raw.key_sha256.is_empty();
    match (raw.keyless.is_empty(), is_key) {
        (false, false) => parse_keyless(&raw.keyless).map(Signer::Keyless),
        (true, true) => parse_key(&raw.key, &raw.key_sha256).map(Signer::Key),
        (false, true) => bail!("it is both keyless and a key"),
        (true, false) => bail!("it is empty"),
    }
}

/// `OWNER/REPO[@BRANCH]`; the branch is `main` when it is not named.
fn parse_keyless(spec: &str) -> Result<KeylessSigner> {
    let (repository, branch) = spec.split_once('@').unwrap_or((spec, "main"));
    if !is_repository(repository) || !is_branch(branch) {
        bail!("{spec:?} is not owner/repository[@branch]");
    }
    Ok(KeylessSigner {
        repository: repository.into(),
        branch: branch.into(),
        workflow: None,
    })
}

/// `OWNER/REPO@BRANCH:PATH` and the key file's SHA-256.
fn parse_key(spec: &str, sha256: &str) -> Result<KeySigner> {
    let invalid = || anyhow!("{spec:?} is not owner/repository@branch:path");
    let (repository, rest) = spec.split_once('@').ok_or_else(invalid)?;
    let (branch, path) = rest.split_once(':').ok_or_else(invalid)?;
    if !is_repository(repository) || !is_branch(branch) || !is_path(path) {
        return Err(invalid());
    }
    let sha256 = sha256.to_ascii_lowercase();
    if sha256.len() != 64 || !sha256.bytes().all(|b| b.is_ascii_hexdigit()) {
        bail!("{sha256:?} is not a SHA-256 hash");
    }
    Ok(KeySigner {
        repository: repository.into(),
        branch: branch.into(),
        path: path.into(),
        sha256,
    })
}

/// These parts go into an address, so only plain names are taken: letters,
/// digits, `.`, `_` and `-`, and never `.` or `..`.
fn is_name(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 100
        && s != "."
        && s != ".."
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}

fn is_repository(s: &str) -> bool {
    s.split_once('/')
        .is_some_and(|(owner, repo)| is_name(owner) && is_name(repo))
}

fn is_branch(s: &str) -> bool {
    is_name(s) && !s.starts_with(['.', '-']) && !s.contains("..")
}

fn is_path(s: &str) -> bool {
    s.len() <= 256 && s.split('/').all(is_name)
}

#[cfg(test)]
mod tests {
    use super::*;

    const KEY_HASH: &str = "af78ecfda6eb21c35195af3739341715e9cfc3f2f5911dd9c10b0670547bf6e8";

    fn catalog(entries: serde_json::Value) -> Catalog {
        let json = serde_json::json!({"schemaVersion": 1, "entries": entries});
        Catalog::parse(json.to_string().as_bytes()).unwrap()
    }

    fn entry(image: &str, tag: &str, signer: serde_json::Value) -> serde_json::Value {
        serde_json::json!({"image": image, "tag": tag, "escapeHatch": {"signer": signer}})
    }

    fn repositories(signers: &[Signer]) -> Vec<&str> {
        signers
            .iter()
            .map(|s| match s {
                Signer::Keyless(k) => k.repository.as_str(),
                Signer::Key(k) => k.repository.as_str(),
            })
            .collect()
    }

    #[test]
    fn the_listed_tag_decides_the_signer() {
        let c = catalog(serde_json::json!([
            entry("ghcr.io/a/x", "stable", serde_json::json!({"keyless": "a/x"})),
            entry("ghcr.io/a/x", "lts", serde_json::json!({"keyless": "a/x-lts@release"})),
            entry("ghcr.io/a/y", "stable", serde_json::json!({"keyless": "a/y"})),
            {"image": "ghcr.io/a/z", "tag": "stable"},
        ]));
        for (image, tag, want) in [
            ("ghcr.io/a/x", Some("stable"), vec!["a/x"]),
            ("ghcr.io/a/x", Some("lts"), vec!["a/x-lts"]),
            ("ghcr.io/a/x", Some("testing"), vec!["a/x", "a/x-lts"]),
            ("ghcr.io/a/x", None, vec!["a/x", "a/x-lts"]),
            ("ghcr.io/a/x-evil", Some("stable"), vec![]),
            ("evil.example/a/x", Some("stable"), vec![]),
            // Listed, but the catalog names no signer.
            ("ghcr.io/a/z", Some("stable"), vec![]),
        ] {
            let got = c.signers(image, tag).unwrap();
            assert_eq!(repositories(&got), want, "{image} {tag:?}");
        }
    }

    #[test]
    fn signer_forms() {
        let parse = |v: serde_json::Value| parse_signer(&serde_json::from_value(v).unwrap());
        assert_eq!(
            parse(serde_json::json!({"keyless": "tuna-os/ohio@testing"})).unwrap(),
            Signer::Keyless(KeylessSigner {
                repository: "tuna-os/ohio".into(),
                branch: "testing".into(),
                workflow: None,
            })
        );
        assert_eq!(
            parse(serde_json::json!({"key": "a/b@live:keys/cosign.pub", "keySha256": KEY_HASH}))
                .unwrap(),
            Signer::Key(KeySigner {
                repository: "a/b".into(),
                branch: "live".into(),
                path: "keys/cosign.pub".into(),
                sha256: KEY_HASH.into(),
            })
        );
        for bad in [
            serde_json::json!({}),
            serde_json::json!({"keyless": "a/b", "key": "a/b@main:k", "keySha256": KEY_HASH}),
            serde_json::json!({"keyless": "a"}),
            serde_json::json!({"keyless": "a/b/c"}),
            serde_json::json!({"keyless": "a/b@"}),
            serde_json::json!({"keyless": "a/b@x/y"}),
            serde_json::json!({"keyless": "https://github.com/a/b"}),
            serde_json::json!({"key": "a/b@main:cosign.pub"}),
            serde_json::json!({"keySha256": KEY_HASH}),
            serde_json::json!({"key": "a/b@main:cosign.pub", "keySha256": "abc"}),
            serde_json::json!({"key": "a/b:cosign.pub", "keySha256": KEY_HASH}),
            serde_json::json!({"key": "a/b@main:../x", "keySha256": KEY_HASH}),
            serde_json::json!({"key": "a/b@main:/x", "keySha256": KEY_HASH}),
            serde_json::json!({"key": "a/b@main:x?y", "keySha256": KEY_HASH}),
        ] {
            assert!(parse(bad.clone()).is_err(), "accepted {bad}");
        }
    }

    #[test]
    fn a_broken_signer_is_an_error_and_not_an_unlisted_image() {
        let c = catalog(serde_json::json!([entry(
            "ghcr.io/a/x",
            "stable",
            serde_json::json!({"key": "a/x@main:cosign.pub"})
        )]));
        assert!(c.signers("ghcr.io/a/x", Some("stable")).is_err());
    }

    #[test]
    fn refuses_another_catalog_version() {
        assert!(Catalog::parse(br#"{"schemaVersion": 2, "entries": []}"#).is_err());
        assert!(Catalog::parse(b"[]").is_err());
    }
}
