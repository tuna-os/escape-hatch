//! Check that the target image was signed by the project it comes from, before
//! a move touches the machine. Every route calls [`verify_target`] first, and
//! then installs exactly the digest that it returns.
//!
//! Who must have signed an image comes from the signed Bootables catalog
//! ([`crate::bootables_catalog`]). An image that the catalog does not list
//! must be signed by the TunaOS build ([`unlisted_signers`]).
//!
//! A cosign signature is stored in the registry beside the image, in one of
//! two formats. `helper/internal/imagesig` checks the same two for the Go
//! helper, by the same rules:
//!
//! - classic: a manifest under the tag `sha256-<hex>.sig` whose layers carry
//!   the simple-signing payload and, as annotations, the signature and, for a
//!   keyless signature, the Fulcio certificate and the Rekor evidence;
//! - bundle: a Sigstore bundle stored as a referrer of the image, which holds
//!   a signed in-toto statement and, for a keyless signature, the certificate
//!   and the Rekor entry (every TunaOS image since cosign 3).
//!
//! A keyless signature counts only when all of this holds:
//!
//! - the Fulcio certificate chains to a certificate authority of the vendored
//!   Sigstore trusted root ([`SIGSTORE_TRUSTED_ROOT`]), valid at the time the
//!   Rekor log integrated the entry;
//! - the Rekor signed entry timestamp verifies with a log key of that trusted
//!   root, and the log entry records this signature, certificate and payload;
//! - the certificate names a run of the expected repository, on the expected
//!   branch, that GitHub Actions vouched for ([`KeylessSigner`]);
//! - the signature verifies over the payload with the certificate's key.
//!
//! A key signature counts when the project's public key verifies it. The key
//! file must have the SHA-256 that the catalog names ([`KeySigner`]).
//!
//! In both cases the payload must name the image digest and, in the classic
//! format, the image. A bundle's statement has no image name, so it must be an
//! image signature and not another attestation (an SBOM) of the same digest.
//!
//! The check fails closed: a missing or invalid signature, a signer that is
//! not expected, or a registry that cannot be read is an error. Signed
//! certificate timestamps (the Fulcio CT log) are not checked; the Rekor
//! timestamp already fixes the time of signing.
//!
//! [`UNSIGNED_OPT_OUT_ENV`] switches the check off for third-party images.

use anyhow::{Context, Result, anyhow, bail};
use base64::Engine;
use base64::engine::general_purpose::STANDARD as BASE64;
use openssl::hash::MessageDigest;
use openssl::nid::Nid;
use openssl::pkey::{Id, PKey, Public};
use openssl::sha::sha256;
use openssl::stack::Stack;
use openssl::x509::store::X509StoreBuilder;
use openssl::x509::verify::X509VerifyParam;
use openssl::x509::{X509, X509StoreContext};
use serde_json::Value;

use crate::bootables_catalog::Catalog;
use crate::registry::RawCosignSignature;

/// Sigstore's public-good trusted root, copied from
/// `helper/internal/engine/sigstore-trusted-root.json`. Refresh both files
/// together when Sigstore rotates a key.
pub const SIGSTORE_TRUSTED_ROOT: &[u8] = include_bytes!("sigstore-trusted-root.json");

/// Set to `1` to move to an image that no known project signed. The tool then
/// skips the signature check. The desktop app never sets it.
pub const UNSIGNED_OPT_OUT_ENV: &str = "BOOTC_MIGRATE_ALLOW_UNSIGNED";

/// The OIDC issuer of a GitHub Actions run.
const GITHUB_ACTIONS: &str = "https://token.actions.githubusercontent.com";

/// A workflow run of a GitHub repository, as a keyless certificate names it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeylessSigner {
    /// `OWNER/REPO`. GitHub names are compared without case.
    pub repository: String,
    pub branch: String,
    /// The one workflow file that may sign (`.github/workflows/x.yml`), or
    /// `None` for any workflow file of the repository.
    pub workflow: Option<String>,
}

/// A public key file in a GitHub repository, pinned by its hash.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeySigner {
    /// `OWNER/REPO`.
    pub repository: String,
    pub branch: String,
    /// The key file in the repository, such as `cosign.pub`.
    pub path: String,
    /// The lower-case hex SHA-256 that the key file must have.
    pub sha256: String,
}

/// Who may sign an image.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Signer {
    Keyless(KeylessSigner),
    Key(KeySigner),
}

impl std::fmt::Display for Signer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Keyless(s) => write!(f, "github.com/{} ({})", s.repository, s.branch),
            Self::Key(s) => write!(f, "the key of github.com/{}", s.repository),
        }
    }
}

/// The facts of a keyless certificate that decide whose it is.
#[derive(Debug)]
struct CertificateIdentity {
    issuer: String,
    /// The workflow file and its ref (subject alternative names).
    workflows: Vec<String>,
    /// The repository and the ref that the run belonged to. A reusable
    /// workflow can run for another repository than its own.
    source_repository: String,
    source_ref: String,
}

impl KeylessSigner {
    fn accepts(&self, cert: &CertificateIdentity) -> bool {
        let git_ref = format!("refs/heads/{}", self.branch);
        cert.issuer == GITHUB_ACTIONS
            && cert.source_ref == git_ref
            && strip_repository(&cert.source_repository, &self.repository) == Some("")
            && cert.workflows.iter().any(|w| {
                strip_repository(w, &self.repository)
                    .and_then(|rest| rest.strip_prefix('/'))
                    .and_then(|rest| rest.strip_suffix(&git_ref))
                    .and_then(|rest| rest.strip_suffix('@'))
                    .is_some_and(|file| match &self.workflow {
                        Some(only) => file == only,
                        None => is_workflow_file(file),
                    })
            })
    }
}

/// What follows `https://github.com/REPOSITORY` in `url`, or `None` when the
/// URL is of something else.
fn strip_repository<'a>(url: &'a str, repository: &str) -> Option<&'a str> {
    let rest = url.strip_prefix("https://github.com/")?;
    let (name, rest) = rest.split_at_checked(repository.len())?;
    name.eq_ignore_ascii_case(repository).then_some(rest)
}

fn is_workflow_file(path: &str) -> bool {
    path.strip_prefix(".github/workflows/")
        .and_then(|name| {
            name.strip_suffix(".yml")
                .or_else(|| name.strip_suffix(".yaml"))
        })
        .is_some_and(|stem| {
            !stem.is_empty()
                && stem
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        })
}

/// The run that signs the TunaOS images: `trustedSigners` in
/// `catalog/catalog.json` (a test checks it).
const TUNAOS_BUILD: (&str, &str) = (
    "tuna-os/tunaOS",
    ".github/workflows/reusable-build-image.yml",
);

/// Images that the app offers and Bootables does not list, with the run that
/// signs them. Remove an entry when Bootables lists the image.
const UNLISTED_IMAGES: &[(&str, &str, &str, &str)] = &[(
    "ghcr.io/tuna-os/ohio-nvidia",
    "tuna-os/ohio",
    "testing",
    ".github/workflows/build-ohio.yml",
)];

/// The signers accepted for `image` (`host/repo`) when the Bootables catalog
/// does not list it.
fn unlisted_signers(image: &str) -> Vec<Signer> {
    let (repository, branch, workflow) = UNLISTED_IMAGES
        .iter()
        .find(|(name, ..)| *name == image)
        .map_or((TUNAOS_BUILD.0, "main", TUNAOS_BUILD.1), |&(_, r, b, w)| {
            (r, b, w)
        });
    vec![Signer::Keyless(KeylessSigner {
        repository: repository.to_string(),
        branch: branch.to_string(),
        workflow: Some(workflow.to_string()),
    })]
}

/// The signers accepted for `image_ref`: what the catalog says, else
/// [`unlisted_signers`].
fn signers_for(catalog: &Catalog, image_ref: &str) -> Result<Vec<Signer>> {
    let image = image_repository(image_ref);
    let listed = catalog.signers(&image, image_tag(image_ref))?;
    Ok(if listed.is_empty() {
        unlisted_signers(&image)
    } else {
        listed
    })
}

/// Whether the environment asks to skip the check.
pub fn unsigned_allowed() -> bool {
    std::env::var(UNSIGNED_OPT_OUT_ENV).is_ok_and(|v| v == "1")
}

/// A target image after its check: what to install, and what the installed
/// system follows for its updates.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VerifiedTarget {
    /// The image as the person named it, without a `docker://` prefix.
    pub follow: String,
    /// The image to download: `host/repo@sha256:…` of the build that was
    /// checked. A tag that moves after the check changes nothing.
    pub pinned: String,
}

/// The targets that [`verify_target`] accepted in this process.
static ACCEPTED: std::sync::Mutex<Vec<(String, VerifiedTarget)>> =
    std::sync::Mutex::new(Vec::new());

/// The answer [`verify_target`] already gave for `image_ref` in this process,
/// without resolving or checking anything new.
pub fn accepted_target(image_ref: &str) -> Option<VerifiedTarget> {
    ACCEPTED
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
        .iter()
        .find(|(name, _)| name == image_ref)
        .map(|(_, target)| target.clone())
}

/// Resolve `image_ref` once and check who signed what it names. Call it before
/// the first change, and install only [`VerifiedTarget::pinned`].
///
/// The commands call it before they read anything of the image, and each route
/// calls it again, so that no caller of a route can skip the check. The second
/// call returns the first answer: one run uses one build, also when the tag
/// moves meanwhile.
///
/// The signature may be on the index or on the image for this computer. With
/// [`UNSIGNED_OPT_OUT_ENV`] the signature is not checked, and an image whose
/// digest cannot be read (one that is not in a registry) is used as named.
pub fn verify_target(image_ref: &str) -> Result<VerifiedTarget> {
    let mut accepted = ACCEPTED
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if let Some((_, target)) = accepted.iter().find(|(name, _)| name == image_ref) {
        return Ok(target.clone());
    }
    let target = verify_target_with(
        image_ref,
        unsigned_allowed(),
        crate::registry::resolve_image_digests,
        verify_image,
    )?;
    accepted.push((image_ref.to_string(), target.clone()));
    Ok(target)
}

fn verify_target_with(
    image_ref: &str,
    allow_unsigned: bool,
    resolve: impl FnOnce(&str) -> Result<crate::registry::ImageDigests>,
    verify: impl FnOnce(&str, &[&str]) -> Result<Signer>,
) -> Result<VerifiedTarget> {
    let follow = image_ref
        .strip_prefix("docker://")
        .unwrap_or(image_ref)
        .to_string();
    let resolved = resolve(image_ref);
    if allow_unsigned {
        eprintln!(
            "WARNING: {UNSIGNED_OPT_OUT_ENV} is set; not checking the signature of {image_ref}."
        );
        let pinned = match resolved {
            Ok(digests) => format!("{}@{}", image_repository(&follow), digests.platform),
            Err(e) => {
                eprintln!("WARNING: using {follow} as it is named: {e:#}");
                follow.clone()
            }
        };
        return Ok(VerifiedTarget { follow, pinned });
    }
    let digests = resolved?;
    let mut candidates = vec![digests.top.as_str()];
    if digests.platform != digests.top {
        candidates.push(&digests.platform);
    }
    let signer = verify(image_ref, &candidates)?;
    println!("Image signature verified: signed by {signer}");
    Ok(VerifiedTarget {
        pinned: format!("{}@{}", image_repository(&follow), digests.platform),
        follow,
    })
}

/// Check that an accepted signer of `image_ref` signed one of `digests`.
fn verify_image(image_ref: &str, digests: &[&str]) -> Result<Signer> {
    let root = TrustRoot::from_json(SIGSTORE_TRUSTED_ROOT)?;
    let catalog = Catalog::fetch(&root).context(
        "could not read the Bootables catalog, which says who must have signed the image; \
         nothing was changed",
    )?;
    let signers = signers_for(&catalog, image_ref)?;
    verify_with_signers(&root, &signers, image_ref, digests)
}

fn verify_with_signers(
    root: &TrustRoot,
    signers: &[Signer],
    image_ref: &str,
    digests: &[&str],
) -> Result<Signer> {
    let image = image_repository(image_ref);
    let mut keys = Vec::new();
    for signer in signers {
        if let Signer::Key(key) = signer {
            keys.push((signer, load_key(key)?));
        }
    }
    // Why each signature was refused, and what could not be read. Only when
    // everything was read is "nobody signed it" a fact about the image.
    let mut refused = Vec::new();
    let mut unread = Vec::new();
    for digest in digests {
        let mut check = |what: &str, fetched: Result<Vec<Stored>>| -> Option<Signer> {
            let stored = match fetched {
                Ok(stored) => stored,
                Err(e) => {
                    unread.push(format!("{e:#}"));
                    return None;
                }
            };
            if stored.is_empty() {
                refused.push(format!("{digest} has no {what}"));
            }
            for one in &stored {
                match check_stored(root, signers, &keys, one, digest, &image) {
                    Ok(signer) => return Some(signer),
                    Err(e) => refused.push(format!("{what}: {e:#}")),
                }
            }
            None
        };
        let bundles = crate::registry::fetch_sigstore_bundles(image_ref, digest)
            .map(|all| all.into_iter().map(Stored::Bundle).collect());
        if let Some(signer) = check("signature bundle", bundles) {
            return Ok(signer);
        }
        let classic = crate::registry::fetch_cosign_signatures(image_ref, digest)
            .map(|all| all.into_iter().map(Stored::Classic).collect());
        if let Some(signer) = check("classic signature", classic) {
            return Ok(signer);
        }
    }
    if !unread.is_empty() {
        bail!(
            "could not read the signatures of {image_ref}; nothing was changed: {}",
            unread.join("; ")
        );
    }
    let expected: Vec<String> = signers.iter().map(ToString::to_string).collect();
    bail!(
        "image {image_ref} is not signed by a trusted signer (expected: {}); \
         nothing was changed. Set {UNSIGNED_OPT_OUT_ENV}=1 to use a third-party image anyway: {}",
        expected.join(" or "),
        refused.join("; ")
    )
}

/// One signature as the registry stores it.
enum Stored {
    Bundle(Vec<u8>),
    Classic(RawCosignSignature),
}

/// The signer that `stored` proves for `digest` of `image`.
fn check_stored(
    root: &TrustRoot,
    signers: &[Signer],
    keys: &[(&Signer, PKey<Public>)],
    stored: &Stored,
    digest: &str,
    image: &str,
) -> Result<Signer> {
    let keyless: Vec<&KeylessSigner> = signers
        .iter()
        .filter_map(|s| match s {
            Signer::Keyless(k) => Some(k),
            Signer::Key(_) => None,
        })
        .collect();
    let mut last = anyhow!("no signer is accepted for {image}");
    for (signer, key) in keys {
        let checked = match stored {
            Stored::Bundle(raw) => verify_key_bundle(key, raw, digest),
            Stored::Classic(sig) => verify_key_signature(key, sig, digest, image),
        };
        match checked {
            Ok(()) => return Ok((*signer).clone()),
            Err(e) => last = e,
        }
    }
    if keyless.is_empty() {
        return Err(last);
    }
    match stored {
        Stored::Bundle(raw) => verify_bundle(root, &keyless, raw, digest),
        Stored::Classic(sig) => verify_one(root, &keyless, sig, digest, image),
    }
    .map(|signer| Signer::Keyless(signer.clone()))
}

/// The most bytes a key file may have. A cosign public key is about 180.
const MAX_KEY_BYTES: usize = 16 << 10;

/// Fetch the key file of `signer` from GitHub and check it against its hash.
fn load_key(signer: &KeySigner) -> Result<PKey<Public>> {
    let url = format!(
        "https://raw.githubusercontent.com/{}/refs/heads/{}/{}",
        signer.repository, signer.branch, signer.path
    );
    let raw = crate::registry::fetch_https_file(&url, MAX_KEY_BYTES, false).with_context(|| {
        format!(
            "could not read the signing key of {}; nothing was changed",
            signer.repository
        )
    })?;
    parse_key(&raw, &signer.sha256).with_context(|| format!("the signing key {url}"))
}

/// The ECDSA P-256 key in `pem`, whose SHA-256 must be `sha256_hex`.
fn parse_key(pem: &[u8], sha256_hex: &str) -> Result<PKey<Public>> {
    let actual = hex_encode(&sha256(pem));
    if actual != sha256_hex {
        bail!("has SHA-256 {actual}, but the catalog names {sha256_hex}");
    }
    let key = PKey::public_key_from_pem(pem).context("is not a PEM public key")?;
    let curve = key.ec_key().ok().and_then(|k| k.group().curve_name());
    if curve != Some(Nid::X9_62_PRIME256V1) {
        bail!("is not an ECDSA P-256 key");
    }
    Ok(key)
}

/// Whether `signature` is `key`'s ECDSA signature over the SHA-256 of `data`.
fn check_signature(key: &PKey<Public>, data: &[u8], signature: &[u8], what: &str) -> Result<()> {
    let mut verifier = openssl::sign::Verifier::new(MessageDigest::sha256(), key)?;
    verifier.update(data)?;
    if !verifier.verify(signature).unwrap_or(false) {
        bail!("the signature does not match the {what}");
    }
    Ok(())
}

/// Check a classic signature made with `key`. It needs no log entry: many
/// projects sign without one.
fn verify_key_signature(
    key: &PKey<Public>,
    sig: &RawCosignSignature,
    digest: &str,
    image: &str,
) -> Result<()> {
    let signature = BASE64
        .decode(sig.signature.trim())
        .context("invalid signature encoding")?;
    check_signature(key, &sig.payload, &signature, "payload")?;
    check_payload(&sig.payload, digest, image)
}

/// Check a Sigstore bundle signed with `key`.
fn verify_key_bundle(key: &PKey<Public>, bundle: &[u8], digest: &str) -> Result<()> {
    let b: Value = serde_json::from_slice(bundle).context("invalid signature bundle")?;
    if b["verificationMaterial"]["publicKey"].is_null() {
        bail!("the bundle is not signed with a key");
    }
    let (payload, signature) = signed_statement(&b)?;
    check_signature(
        key,
        &dsse_pre_auth(IN_TOTO_PAYLOAD, &payload),
        &signature,
        "statement",
    )?;
    check_statement(&payload, digest)
}

/// The tag of an image reference, `latest` when it names none, or `None` for
/// a reference to a digest.
fn image_tag(image_ref: &str) -> Option<&str> {
    let r = image_ref.strip_prefix("docker://").unwrap_or(image_ref);
    if r.contains('@') {
        return None;
    }
    let name = r.rsplit('/').next().unwrap_or(r);
    Some(name.split_once(':').map_or("latest", |(_, tag)| tag))
}

/// `host/repo` of an image reference: no transport, tag or digest.
pub(crate) fn image_repository(image_ref: &str) -> String {
    let r = image_ref.strip_prefix("docker://").unwrap_or(image_ref);
    let r = r.split_once('@').map_or(r, |(name, _)| name);
    match (r.rfind(':'), r.rfind('/')) {
        (Some(colon), Some(slash)) if colon > slash => r[..colon].to_string(),
        _ => r.to_string(),
    }
}

/// The certificate authorities and transparency log keys that a signature may
/// chain to.
#[derive(Debug)]
pub struct TrustRoot {
    cas: Vec<CaChain>,
    tlogs: Vec<TlogKey>,
}

struct CaChain {
    anchor: X509,
    intermediates: Vec<X509>,
}

impl std::fmt::Debug for CaChain {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CaChain")
            .field("intermediates", &self.intermediates.len())
            .finish_non_exhaustive()
    }
}

struct TlogKey {
    key_id: Vec<u8>,
    key: PKey<Public>,
}

impl std::fmt::Debug for TlogKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TlogKey").finish_non_exhaustive()
    }
}

impl TrustRoot {
    /// Read a Sigstore `trusted_root.json`.
    pub fn from_json(json: &[u8]) -> Result<Self> {
        let v: Value = serde_json::from_slice(json).context("invalid Sigstore trusted root")?;
        let mut cas = Vec::new();
        for ca in v["certificateAuthorities"].as_array().into_iter().flatten() {
            let mut chain = Vec::new();
            for cert in ca["certChain"]["certificates"]
                .as_array()
                .into_iter()
                .flatten()
            {
                let der = BASE64.decode(cert["rawBytes"].as_str().unwrap_or_default())?;
                chain.push(X509::from_der(&der).context("invalid CA certificate")?);
            }
            // The chain runs from the intermediate to the root.
            if let Some(anchor) = chain.pop() {
                cas.push(CaChain {
                    anchor,
                    intermediates: chain,
                });
            }
        }
        let mut tlogs = Vec::new();
        for log in v["tlogs"].as_array().into_iter().flatten() {
            let id = BASE64.decode(log["logId"]["keyId"].as_str().unwrap_or_default())?;
            let der = BASE64.decode(log["publicKey"]["rawBytes"].as_str().unwrap_or_default())?;
            tlogs.push(TlogKey {
                key_id: id,
                key: PKey::public_key_from_der(&der).context("invalid transparency log key")?,
            });
        }
        if cas.is_empty() || tlogs.is_empty() {
            bail!("the Sigstore trusted root has no certificate authority or log key");
        }
        Ok(Self { cas, tlogs })
    }
}

/// Check one classic keyless signature; return the signer it proves.
fn verify_one<'a>(
    root: &TrustRoot,
    signers: &[&'a KeylessSigner],
    sig: &RawCosignSignature,
    digest: &str,
    image: &str,
) -> Result<&'a KeylessSigner> {
    let cert_pem = sig
        .certificate
        .as_deref()
        .ok_or_else(|| anyhow!("the signature has no certificate (not a keyless signature)"))?;
    let leaf = X509::from_pem(cert_pem.as_bytes()).context("invalid signature certificate")?;
    let bundle = sig
        .rekor_bundle
        .as_deref()
        .ok_or_else(|| anyhow!("the signature has no transparency log evidence"))?;
    let integrated_time = check_rekor_entry(root, bundle, sig, &leaf)?;
    check_chain(root, &leaf, integrated_time)?;
    let signer = match_signer(&leaf, signers)?;

    let signature = BASE64
        .decode(sig.signature.trim())
        .context("invalid signature encoding")?;
    check_signature(&leaf.public_key()?, &sig.payload, &signature, "payload")?;
    check_payload(&sig.payload, digest, image)?;
    Ok(signer)
}

/// Verify the Rekor signed entry timestamp and that the entry records this
/// signature. Returns the time the log integrated the entry.
fn check_rekor_entry(
    root: &TrustRoot,
    bundle: &str,
    sig: &RawCosignSignature,
    leaf: &X509,
) -> Result<i64> {
    let b: Value = serde_json::from_str(bundle).context("invalid transparency log evidence")?;
    let set = BASE64
        .decode(b["SignedEntryTimestamp"].as_str().unwrap_or_default())
        .context("invalid signed entry timestamp")?;
    let p = &b["Payload"];
    let (Some(body), Some(time), Some(index), Some(log_id)) = (
        p["body"].as_str(),
        p["integratedTime"].as_i64(),
        p["logIndex"].as_i64(),
        p["logID"].as_str(),
    ) else {
        bail!("transparency log evidence is incomplete");
    };
    let log_id = hex_decode(log_id).ok_or_else(|| anyhow!("invalid transparency log id"))?;
    check_entry_timestamp(root, &set, body, time, &log_id, index)?;

    // The entry must be about this signature, not another one.
    let entry: Value =
        serde_json::from_slice(&BASE64.decode(body)?).context("invalid transparency log entry")?;
    let own_sig = BASE64.decode(sig.signature.trim()).unwrap_or_default();
    check_logged_blob(&entry, &sig.payload, &own_sig, leaf)?;
    Ok(time)
}

/// Verify `set`, the log's signature over an entry and the time it was
/// integrated, with the trusted key of the log `log_id`.
fn check_entry_timestamp(
    root: &TrustRoot,
    set: &[u8],
    body: &str,
    time: i64,
    log_id: &[u8],
    index: i64,
) -> Result<()> {
    let log = root
        .tlogs
        .iter()
        .find(|l| l.key_id == log_id)
        .ok_or_else(|| anyhow!("the transparency log is not in the trusted root"))?;
    // What the log signed: the canonical JSON of the entry, keys sorted.
    let canonical = format!(
        "{{\"body\":{},\"integratedTime\":{time},\"logID\":\"{}\",\"logIndex\":{index}}}",
        Value::String(body.to_string()),
        hex_encode(log_id),
    );
    let ok = if log.key.id() == Id::ED25519 {
        openssl::sign::Verifier::new_without_digest(&log.key)?
            .verify_oneshot(set, canonical.as_bytes())
    } else {
        let mut v = openssl::sign::Verifier::new(MessageDigest::sha256(), &log.key)?;
        v.update(canonical.as_bytes())?;
        v.verify(set)
    };
    if !ok.unwrap_or(false) {
        bail!("the transparency log timestamp does not verify");
    }
    Ok(())
}

/// The statement type of a cosign image signature. Any other predicate (an
/// SBOM, provenance) says something about the image, not that it is released.
const SIGN_PREDICATE: &str = "https://sigstore.dev/cosign/sign/v1";
const IN_TOTO_PAYLOAD: &str = "application/vnd.in-toto+json";

/// Check one keyless Sigstore bundle of an image; return the signer it proves.
fn verify_bundle<'a>(
    root: &TrustRoot,
    signers: &[&'a KeylessSigner],
    bundle: &[u8],
    digest: &str,
) -> Result<&'a KeylessSigner> {
    let b: Value = serde_json::from_slice(bundle).context("invalid signature bundle")?;
    let leaf = bundle_certificate(&b)?;
    let (payload, signature) = signed_statement(&b)?;
    let entries = &b["verificationMaterial"]["tlogEntries"];
    let time = check_bundle_entry(root, entries, |logged| {
        check_logged_statement(logged, &payload, &signature, &leaf)
    })?;
    check_chain(root, &leaf, time)?;
    let signer = match_signer(&leaf, signers)?;
    check_signature(
        &leaf.public_key()?,
        &dsse_pre_auth(IN_TOTO_PAYLOAD, &payload),
        &signature,
        "statement",
    )?;
    check_statement(&payload, digest)?;
    Ok(signer)
}

/// Check that `bundle` is `signer`'s keyless signature of the file `blob`, as
/// `cosign verify-blob` does.
pub(crate) fn verify_blob(
    root: &TrustRoot,
    signer: &KeylessSigner,
    bundle: &[u8],
    blob: &[u8],
) -> Result<()> {
    let b: Value = serde_json::from_slice(bundle).context("invalid signature bundle")?;
    let leaf = bundle_certificate(&b)?;
    let signature = BASE64
        .decode(
            b["messageSignature"]["signature"]
                .as_str()
                .ok_or_else(|| anyhow!("the bundle does not sign a file"))?,
        )
        .context("invalid signature encoding")?;
    let entries = &b["verificationMaterial"]["tlogEntries"];
    let time = check_bundle_entry(root, entries, |logged| {
        check_logged_blob(logged, blob, &signature, &leaf)
    })?;
    check_chain(root, &leaf, time)?;
    match_signer(&leaf, &[signer])?;
    check_signature(&leaf.public_key()?, blob, &signature, "file")
}

fn bundle_certificate(bundle: &Value) -> Result<X509> {
    let der = BASE64
        .decode(
            bundle["verificationMaterial"]["certificate"]["rawBytes"]
                .as_str()
                .ok_or_else(|| {
                    anyhow!("the bundle has no certificate (not a keyless signature)")
                })?,
        )
        .context("invalid certificate encoding")?;
    X509::from_der(&der).context("invalid signature certificate")
}

/// The in-toto statement of a bundle and its signature.
fn signed_statement(bundle: &Value) -> Result<(Vec<u8>, Vec<u8>)> {
    // Exactly one signature: which one the log entry covers is then certain.
    let envelope = &bundle["dsseEnvelope"];
    let signature = match envelope["signatures"].as_array().map(Vec::as_slice) {
        Some([one]) => one["sig"].as_str().unwrap_or_default(),
        _ => bail!("the bundle does not hold exactly one signed statement"),
    };
    if envelope["payloadType"] != IN_TOTO_PAYLOAD {
        bail!("the signed statement has an unknown type");
    }
    let payload = BASE64
        .decode(envelope["payload"].as_str().unwrap_or_default())
        .context("invalid statement encoding")?;
    let signature = BASE64
        .decode(signature)
        .context("invalid signature encoding")?;
    Ok((payload, signature))
}

/// DSSE's pre-authentication encoding: the bytes the signature covers.
fn dsse_pre_auth(payload_type: &str, payload: &[u8]) -> Vec<u8> {
    let mut out = format!(
        "DSSEv1 {} {payload_type} {} ",
        payload_type.len(),
        payload.len()
    )
    .into_bytes();
    out.extend_from_slice(payload);
    out
}

/// Find a transparency log entry of the bundle that verifies and that
/// `records` accepts as being about this signature. Returns its integration
/// time.
fn check_bundle_entry(
    root: &TrustRoot,
    entries: &Value,
    records: impl Fn(&Value) -> Result<()>,
) -> Result<i64> {
    let mut last = anyhow!("the bundle has no transparency log evidence");
    for entry in entries.as_array().into_iter().flatten() {
        match check_one_bundle_entry(root, entry, &records) {
            Ok(time) => return Ok(time),
            Err(e) => last = e,
        }
    }
    Err(last)
}

fn check_one_bundle_entry(
    root: &TrustRoot,
    entry: &Value,
    records: &impl Fn(&Value) -> Result<()>,
) -> Result<i64> {
    // Protobuf JSON writes 64-bit integers as strings.
    let int = |v: &Value| v.as_str().and_then(|s| s.parse::<i64>().ok());
    let (Some(body), Some(time), Some(index), Some(log_id), Some(set)) = (
        entry["canonicalizedBody"].as_str(),
        int(&entry["integratedTime"]),
        int(&entry["logIndex"]),
        entry["logId"]["keyId"].as_str(),
        entry["inclusionPromise"]["signedEntryTimestamp"].as_str(),
    ) else {
        bail!("transparency log evidence is incomplete");
    };
    let log_id = BASE64
        .decode(log_id)
        .context("invalid transparency log id")?;
    let set = BASE64
        .decode(set)
        .context("invalid signed entry timestamp")?;
    check_entry_timestamp(root, &set, body, time, &log_id, index)?;
    let logged: Value =
        serde_json::from_slice(&BASE64.decode(body)?).context("invalid transparency log entry")?;
    records(&logged)?;
    Ok(time)
}

/// The log entry must be about this statement, signature and certificate.
fn check_logged_statement(
    logged: &Value,
    payload: &[u8],
    signature: &[u8],
    leaf: &X509,
) -> Result<()> {
    if logged["kind"] != "dsse" {
        bail!("the transparency log entry is not a signed statement");
    }
    let spec = &logged["spec"];
    if !is_sha256_of(&spec["payloadHash"], payload) {
        bail!("the transparency log entry is for another statement");
    }
    let Some([logged_sig]) = spec["signatures"].as_array().map(Vec::as_slice) else {
        bail!("the transparency log entry does not hold exactly one signature");
    };
    check_logged_signature(
        &logged_sig["signature"],
        &logged_sig["verifier"],
        signature,
        leaf,
    )
}

/// The log entry must be about this file, signature and certificate.
fn check_logged_blob(logged: &Value, blob: &[u8], signature: &[u8], leaf: &X509) -> Result<()> {
    if logged["kind"] != "hashedrekord" {
        bail!("the transparency log entry is not a hashedrekord");
    }
    let spec = &logged["spec"];
    if !is_sha256_of(&spec["data"]["hash"], blob) {
        bail!("the transparency log entry is for another payload");
    }
    check_logged_signature(
        &spec["signature"]["content"],
        &spec["signature"]["publicKey"]["content"],
        signature,
        leaf,
    )
}

fn is_sha256_of(hash: &Value, data: &[u8]) -> bool {
    hash["algorithm"] == "sha256"
        && hash["value"]
            .as_str()
            .is_some_and(|v| v.eq_ignore_ascii_case(&hex_encode(&sha256(data))))
}

fn check_logged_signature(
    logged_signature: &Value,
    logged_certificate: &Value,
    signature: &[u8],
    leaf: &X509,
) -> Result<()> {
    let logged = BASE64.decode(logged_signature.as_str().unwrap_or_default())?;
    if logged.is_empty() || logged != signature {
        bail!("the transparency log entry is for another signature");
    }
    if !is_same_certificate(logged_certificate.as_str().unwrap_or_default(), leaf) {
        bail!("the transparency log entry is for another certificate");
    }
    Ok(())
}

/// Whether `pem_base64`, a certificate as the log records it, is `leaf`.
fn is_same_certificate(pem_base64: &str, leaf: &X509) -> bool {
    BASE64
        .decode(pem_base64)
        .ok()
        .and_then(|pem| X509::from_pem(&pem).ok())
        .and_then(|c| Some(c.to_der().ok()? == leaf.to_der().ok()?))
        .unwrap_or(false)
}

/// The statement must be an image signature and name the digest.
fn check_statement(payload: &[u8], digest: &str) -> Result<()> {
    let s: Value = serde_json::from_slice(payload).context("invalid signed statement")?;
    if s["predicateType"] != SIGN_PREDICATE {
        bail!("the statement is an attestation, not an image signature");
    }
    let hex = digest
        .strip_prefix("sha256:")
        .ok_or_else(|| anyhow!("unsupported image digest {digest}"))?;
    let named = s["subject"]
        .as_array()
        .into_iter()
        .flatten()
        .any(|subject| subject["digest"]["sha256"] == hex);
    if !named {
        bail!("the signed statement is for another image digest");
    }
    Ok(())
}

/// The leaf must chain to a certificate authority of the trusted root, at the
/// time the log recorded the signature (Fulcio certificates live minutes).
fn check_chain(root: &TrustRoot, leaf: &X509, at: i64) -> Result<()> {
    let mut failures = Vec::new();
    for ca in &root.cas {
        let mut param = X509VerifyParam::new()?;
        param.set_time(at);
        let mut store = X509StoreBuilder::new()?;
        store.add_cert(ca.anchor.clone())?;
        store.set_param(&param)?;
        let store = store.build();
        let mut chain = Stack::new()?;
        for c in &ca.intermediates {
            chain.push(c.clone())?;
        }
        let mut ctx = X509StoreContext::new()?;
        match ctx.init(&store, leaf, &chain, |c| {
            c.verify_cert().map(|ok| (ok, c.error().to_string()))
        }) {
            Ok((true, _)) => return Ok(()),
            Ok((false, why)) => failures.push(why),
            Err(e) => failures.push(e.to_string()),
        }
    }
    bail!(
        "the certificate does not chain to the Sigstore trusted root ({})",
        failures.join(", ")
    )
}

// Fulcio's extensions, 1.3.6.1.4.1.57264.1.N: .1 is the issuer as a raw string,
// .8 the issuer, .12 the source repository and .14 its ref, as DER strings.
const OID_ISSUER_V1: [u8; 10] = [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x01];
const OID_ISSUER_V2: [u8; 10] = [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x08];
const OID_SOURCE_REPOSITORY: [u8; 10] =
    [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x0c];
const OID_SOURCE_REF: [u8; 10] = [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x0e];

fn certificate_identity(leaf: &X509) -> Result<CertificateIdentity> {
    let der = leaf.to_der()?;
    Ok(CertificateIdentity {
        issuer: extension_string(&der, &OID_ISSUER_V2, true)
            .or_else(|| extension_string(&der, &OID_ISSUER_V1, false))
            .ok_or_else(|| anyhow!("the certificate names no OIDC issuer"))?,
        workflows: leaf
            .subject_alt_names()
            .into_iter()
            .flatten()
            .filter_map(|n| n.uri().map(str::to_string))
            .collect(),
        source_repository: extension_string(&der, &OID_SOURCE_REPOSITORY, true)
            .ok_or_else(|| anyhow!("the certificate names no source repository"))?,
        source_ref: extension_string(&der, &OID_SOURCE_REF, true)
            .ok_or_else(|| anyhow!("the certificate names no source ref"))?,
    })
}

fn match_signer<'a>(leaf: &X509, signers: &[&'a KeylessSigner]) -> Result<&'a KeylessSigner> {
    let cert = certificate_identity(leaf)?;
    signers
        .iter()
        .copied()
        .find(|s| s.accepts(&cert))
        .ok_or_else(|| {
            anyhow!(
                "signer {} (a run of {} at {}, issuer {}) is not trusted",
                cert.workflows.join(", "),
                cert.source_repository,
                cert.source_ref,
                cert.issuer
            )
        })
}

/// The string value of the extension with `oid` in a DER certificate. The
/// certificate has already been verified, so a plain scan for the OID's DER
/// encoding is enough; `der_string` says the value is a DER UTF8String.
fn extension_string(cert: &[u8], oid: &[u8], der_string: bool) -> Option<String> {
    let mut needle = vec![0x06, u8::try_from(oid.len()).ok()?];
    needle.extend_from_slice(oid);
    let at = cert.windows(needle.len()).position(|w| w == needle)? + needle.len();
    let mut rest = &cert[at..];
    // Optional `critical` BOOLEAN.
    if rest.starts_with(&[0x01, 0x01]) {
        rest = rest.get(3..)?;
    }
    let (tag, octets, _) = der_tlv(rest)?;
    if tag != 0x04 {
        return None;
    }
    let value = if der_string {
        let (tag, s, _) = der_tlv(octets)?;
        if tag != 0x0c {
            return None;
        }
        s
    } else {
        octets
    };
    String::from_utf8(value.to_vec()).ok()
}

/// Split one DER TLV: (tag, content, remainder).
fn der_tlv(b: &[u8]) -> Option<(u8, &[u8], &[u8])> {
    let (&tag, b) = b.split_first()?;
    let (&first, b) = b.split_first()?;
    let (len, b) = if first < 0x80 {
        (usize::from(first), b)
    } else {
        let n = usize::from(first & 0x7f);
        if n == 0 || n > 4 || b.len() < n {
            return None;
        }
        let len = b[..n]
            .iter()
            .fold(0usize, |l, &x| (l << 8) | usize::from(x));
        (len, &b[n..])
    };
    (b.len() >= len).then(|| (tag, &b[..len], &b[len..]))
}

/// The payload must name the digest and the image the signature was asked for.
fn check_payload(payload: &[u8], digest: &str, image: &str) -> Result<()> {
    let p: Value = serde_json::from_slice(payload).context("invalid signature payload")?;
    let critical = &p["critical"];
    if critical["image"]["docker-manifest-digest"] != digest {
        bail!("the signed payload is for another image digest");
    }
    if critical["type"] != "cosign container image signature" {
        bail!("the signed payload is not an image signature");
    }
    // A tag or digest after the repository says nothing more than the digest
    // that was checked above.
    let named = critical["identity"]["docker-reference"]
        .as_str()
        .map(image_repository);
    if named.as_deref() != Some(image) {
        bail!("the signed payload is for another image");
    }
    Ok(())
}

fn hex_encode(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn hex_decode(s: &str) -> Option<Vec<u8>> {
    if s.is_empty() || !s.len().is_multiple_of(2) || !s.is_ascii() {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use openssl::asn1::{Asn1Object, Asn1OctetString, Asn1Time};
    use openssl::bn::BigNum;
    use openssl::ec::{EcGroup, EcKey};
    use openssl::nid::Nid;
    use openssl::pkey::Private;
    use openssl::x509::extension::{BasicConstraints, SubjectAlternativeName};
    use openssl::x509::{X509Builder, X509Extension, X509NameBuilder};

    const DIGEST: &str = "sha256:1111111111111111111111111111111111111111111111111111111111111111";
    const IMAGE: &str = "ghcr.io/tuna-os/example";

    #[test]
    fn accepted_target_returns_only_what_verify_target_accepted() {
        let name = "ghcr.io/tuna-os/accepted-target-test:stable";
        assert_eq!(accepted_target(name), None);
        let target = VerifiedTarget {
            follow: name.to_string(),
            pinned: format!("ghcr.io/tuna-os/accepted-target-test@{DIGEST}"),
        };
        ACCEPTED
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .push((name.to_string(), target.clone()));
        assert_eq!(accepted_target(name), Some(target));
        assert_eq!(accepted_target("ghcr.io/tuna-os/other:stable"), None);
    }
    /// What a test certificate says about the run that it was issued to.
    #[derive(Clone, Copy)]
    struct Run {
        workflow: &'static str,
        issuer: &'static str,
        repository: &'static str,
        git_ref: &'static str,
    }

    const RUN: Run = Run {
        workflow: "https://github.com/tuna-os/example/.github/workflows/wf.yml@refs/heads/main",
        issuer: GITHUB_ACTIONS,
        repository: "https://github.com/tuna-os/example",
        git_ref: "refs/heads/main",
    };

    /// The signer that [`RUN`] satisfies.
    fn signer() -> KeylessSigner {
        KeylessSigner {
            repository: "tuna-os/example".into(),
            branch: "main".into(),
            workflow: None,
        }
    }

    fn ec_key() -> PKey<Private> {
        let group = EcGroup::from_curve_name(Nid::X9_62_PRIME256V1).unwrap();
        PKey::from_ec_key(EcKey::generate(&group).unwrap()).unwrap()
    }

    fn cert(key: &PKey<Private>, ca: Option<(&X509, &PKey<Private>)>, run: Option<&Run>) -> X509 {
        let mut name = X509NameBuilder::new().unwrap();
        name.append_entry_by_text("CN", if ca.is_some() { "leaf" } else { "root" })
            .unwrap();
        let name = name.build();
        let mut b = X509Builder::new().unwrap();
        b.set_version(2).unwrap();
        let serial = BigNum::from_u32(7).unwrap().to_asn1_integer().unwrap();
        b.set_serial_number(&serial).unwrap();
        b.set_subject_name(&name).unwrap();
        b.set_issuer_name(ca.map_or(&name, |(c, _)| c.subject_name()))
            .unwrap();
        b.set_pubkey(key).unwrap();
        b.set_not_before(&Asn1Time::days_from_now(0).unwrap())
            .unwrap();
        b.set_not_after(&Asn1Time::days_from_now(30).unwrap())
            .unwrap();
        if ca.is_none() {
            b.append_extension(BasicConstraints::new().ca().build().unwrap())
                .unwrap();
        }
        if let Some(run) = run {
            let ext = SubjectAlternativeName::new()
                .uri(run.workflow)
                .build(&b.x509v3_context(ca.map(|(c, _)| c.as_ref()), None))
                .unwrap();
            b.append_extension(ext).unwrap();
            // Fulcio's v1 issuer extension holds the raw string, the later
            // ones a DER UTF8String (short enough here for a one-byte length).
            let der = |text: &str| {
                let mut out = vec![0x0c, u8::try_from(text.len()).unwrap()];
                out.extend_from_slice(text.as_bytes());
                out
            };
            for (n, value) in [
                (1, run.issuer.as_bytes().to_vec()),
                (12, der(run.repository)),
                (14, der(run.git_ref)),
            ] {
                let oid = Asn1Object::from_str(&format!("1.3.6.1.4.1.57264.1.{n}")).unwrap();
                let value = Asn1OctetString::new_from_bytes(&value).unwrap();
                b.append_extension(X509Extension::new_from_der(&oid, false, &value).unwrap())
                    .unwrap();
            }
        }
        b.sign(ca.map_or(key, |(_, k)| k), MessageDigest::sha256())
            .unwrap();
        b.build()
    }

    fn sign(key: &PKey<Private>, data: &[u8]) -> Vec<u8> {
        let mut s = openssl::sign::Signer::new(MessageDigest::sha256(), key).unwrap();
        s.update(data).unwrap();
        s.sign_to_vec().unwrap()
    }

    /// A trust root with one CA and one log, and the means to sign with them.
    struct Pki {
        ca_cert: X509,
        ca_key: PKey<Private>,
        log_key: PKey<Private>,
    }

    impl Pki {
        fn new() -> Self {
            let ca_key = ec_key();
            Self {
                ca_cert: cert(&ca_key, None, None),
                ca_key,
                log_key: ec_key(),
            }
        }

        fn log_key_id(&self) -> Vec<u8> {
            sha256(&self.log_key.public_key_to_der().unwrap()).to_vec()
        }

        fn root(&self) -> TrustRoot {
            let json = serde_json::json!({
                "certificateAuthorities": [{"certChain": {"certificates": [
                    {"rawBytes": BASE64.encode(self.ca_cert.to_der().unwrap())}
                ]}}],
                "tlogs": [{
                    "logId": {"keyId": BASE64.encode(self.log_key_id())},
                    "publicKey": {"rawBytes": BASE64.encode(self.log_key.public_key_to_der().unwrap())},
                }],
            });
            TrustRoot::from_json(json.to_string().as_bytes()).unwrap()
        }

        /// A keyless signature as cosign stores it.
        fn signature(&self, who: &Run, digest: &str, image: &str) -> RawCosignSignature {
            let payload = serde_json::json!({
                "critical": {
                    "identity": {"docker-reference": image},
                    "image": {"docker-manifest-digest": digest},
                    "type": "cosign container image signature",
                },
                "optional": null,
            })
            .to_string()
            .into_bytes();
            let leaf_key = ec_key();
            let leaf = cert(&leaf_key, Some((&self.ca_cert, &self.ca_key)), Some(who));
            let signature = BASE64.encode(sign(&leaf_key, &payload));
            let leaf_pem = leaf.to_pem().unwrap();
            let body = BASE64.encode(
                serde_json::json!({
                    "apiVersion": "0.0.1",
                    "kind": "hashedrekord",
                    "spec": {
                        "data": {"hash": {"algorithm": "sha256", "value": hex_encode(&sha256(&payload))}},
                        "signature": {
                            "content": signature,
                            "publicKey": {"content": BASE64.encode(&leaf_pem)},
                        },
                    },
                })
                .to_string(),
            );
            let time = i64::try_from(
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_secs(),
            )
            .unwrap();
            let log_id = hex_encode(&self.log_key_id());
            let canonical = format!(
                "{{\"body\":\"{body}\",\"integratedTime\":{time},\"logID\":\"{log_id}\",\"logIndex\":42}}"
            );
            let bundle = serde_json::json!({
                "SignedEntryTimestamp": BASE64.encode(sign(&self.log_key, canonical.as_bytes())),
                "Payload": {"body": body, "integratedTime": time, "logIndex": 42, "logID": log_id},
            });
            RawCosignSignature {
                payload,
                signature,
                certificate: Some(String::from_utf8(leaf_pem).unwrap()),
                rekor_bundle: Some(bundle.to_string()),
            }
        }
    }

    /// A Sigstore bundle as cosign 3 stores it.
    fn bundle(pki: &Pki, who: &Run, digest: &str, predicate: &str) -> Value {
        let payload = serde_json::json!({
            "_type": "https://in-toto.io/Statement/v1",
            "subject": [{"digest": {"sha256": digest.trim_start_matches("sha256:")}}],
            "predicateType": predicate,
            "predicate": {},
        })
        .to_string()
        .into_bytes();
        let leaf_key = ec_key();
        let leaf = cert(&leaf_key, Some((&pki.ca_cert, &pki.ca_key)), Some(who));
        let sig = BASE64.encode(sign(&leaf_key, &dsse_pre_auth(IN_TOTO_PAYLOAD, &payload)));
        let body = BASE64.encode(
            serde_json::json!({"apiVersion": "0.0.1", "kind": "dsse", "spec": {
                "payloadHash": {"algorithm": "sha256", "value": hex_encode(&sha256(&payload))},
                "signatures": [{"signature": sig, "verifier": BASE64.encode(leaf.to_pem().unwrap())}],
            }})
            .to_string(),
        );
        let time = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs();
        let canonical = format!(
            "{{\"body\":\"{body}\",\"integratedTime\":{time},\"logID\":\"{}\",\"logIndex\":42}}",
            hex_encode(&pki.log_key_id())
        );
        serde_json::json!({
            "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
            "verificationMaterial": {
                "certificate": {"rawBytes": BASE64.encode(leaf.to_der().unwrap())},
                "tlogEntries": [{
                    "logIndex": "42",
                    "logId": {"keyId": BASE64.encode(pki.log_key_id())},
                    "kindVersion": {"kind": "dsse", "version": "0.0.1"},
                    "integratedTime": time.to_string(),
                    "inclusionPromise": {
                        "signedEntryTimestamp": BASE64.encode(sign(&pki.log_key, canonical.as_bytes())),
                    },
                    "canonicalizedBody": body,
                }],
            },
            "dsseEnvelope": {
                "payload": BASE64.encode(&payload),
                "payloadType": IN_TOTO_PAYLOAD,
                "signatures": [{"sig": sig}],
            },
        })
    }

    fn first_accepted<T>(all: &[T], check: impl Fn(&T) -> Result<()>) -> Result<()> {
        all.iter()
            .map(check)
            .find(Result::is_ok)
            .unwrap_or_else(|| Err(anyhow!("none was accepted")))
    }

    fn check_bundles(pki: &Pki, bundles: &[Value]) -> Result<()> {
        let raw: Vec<Vec<u8>> = bundles.iter().map(|b| b.to_string().into_bytes()).collect();
        first_accepted(&raw, |b| {
            verify_bundle(&pki.root(), &[&signer()], b, DIGEST).map(|_| ())
        })
    }

    #[test]
    fn accepts_a_bundle_among_attestations() {
        let pki = Pki::new();
        let sbom = bundle(&pki, &RUN, DIGEST, "https://spdx.dev/Document");
        let good = bundle(&pki, &RUN, DIGEST, SIGN_PREDICATE);
        check_bundles(&pki, &[sbom, good]).unwrap();
    }

    #[test]
    fn refuses_bundles_that_do_not_sign_this_image() {
        let pki = Pki::new();
        let evil = Run {
            repository: "https://github.com/evil/example",
            workflow: "https://github.com/evil/example/.github/workflows/wf.yml@refs/heads/main",
            ..RUN
        };
        let good = || bundle(&pki, &RUN, DIGEST, SIGN_PREDICATE);
        let other = || bundle(&pki, &RUN, DIGEST, SIGN_PREDICATE);
        let mut cases = vec![
            ("no bundle", vec![]),
            (
                "attestation only",
                vec![bundle(&pki, &RUN, DIGEST, "https://spdx.dev/Document")],
            ),
            (
                "other digest",
                vec![bundle(&pki, &RUN, "sha256:22", SIGN_PREDICATE)],
            ),
            (
                "other signer",
                vec![bundle(&pki, &evil, DIGEST, SIGN_PREDICATE)],
            ),
            (
                "other CA and log",
                vec![bundle(&Pki::new(), &RUN, DIGEST, SIGN_PREDICATE)],
            ),
        ];
        let mut b = good();
        b["verificationMaterial"]["tlogEntries"] = serde_json::json!([]);
        cases.push(("no log evidence", vec![b]));
        let mut b = good();
        b["verificationMaterial"]["tlogEntries"] =
            other()["verificationMaterial"]["tlogEntries"].clone();
        cases.push(("log entry of another signature", vec![b]));
        let mut b = good();
        b["verificationMaterial"]["tlogEntries"][0]["integratedTime"] = "1000".into();
        cases.push(("changed log time", vec![b]));
        let mut b = good();
        b["verificationMaterial"]["certificate"] =
            other()["verificationMaterial"]["certificate"].clone();
        cases.push(("swapped certificate", vec![b]));
        let mut b = good();
        b["dsseEnvelope"]["payload"] = BASE64.encode(b"{}").into();
        cases.push(("changed statement", vec![b]));
        let mut b = good();
        b["dsseEnvelope"]["signatures"] = serde_json::json!([]);
        cases.push(("no signature", vec![b]));
        for (what, bundles) in cases {
            assert!(check_bundles(&pki, &bundles).is_err(), "accepted: {what}");
        }
    }

    #[test]
    fn an_image_that_no_listing_names_needs_the_tunaos_build() {
        let workflow = |image: &str| match unlisted_signers(image).as_slice() {
            [Signer::Keyless(k)] => (k.repository.clone(), k.branch.clone(), k.workflow.clone()),
            other => panic!("{other:?}"),
        };
        let run = |r: &str, b: &str, w: &str| (r.to_string(), b.to_string(), Some(w.to_string()));
        assert_eq!(
            workflow("ghcr.io/tuna-os/ohio-nvidia"),
            run(
                "tuna-os/ohio",
                "testing",
                ".github/workflows/build-ohio.yml"
            )
        );
        for other in [
            "ghcr.io/tuna-os/ohio-evil",
            "evil.example/tuna-os/ohio-nvidia",
        ] {
            assert_eq!(
                workflow(other),
                run(
                    "tuna-os/tunaOS",
                    "main",
                    ".github/workflows/reusable-build-image.yml"
                ),
                "{other}"
            );
        }
    }

    /// Every image that the app offers to move to, and every image that
    /// Bootables lists, must pass the real check: a gap here is a move that
    /// the engine refuses. Needs the network:
    /// `cargo test -- --ignored live_listed`.
    #[test]
    #[ignore = "reads the live registries"]
    fn live_listed_images_verify() {
        let root = TrustRoot::from_json(SIGSTORE_TRUSTED_ROOT).unwrap();
        let catalog = Catalog::fetch(&root).unwrap();
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../catalog/catalog.json");
        let app: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let mut refs: Vec<String> = app["entries"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|e| e["platforms"]["linux"]["imageRef"].as_str().map(Into::into))
            .collect();
        assert!(!refs.is_empty());
        refs.extend(catalog.listed_references());
        refs.sort();
        refs.dedup();
        let next = std::sync::atomic::AtomicUsize::new(0);
        let failures = std::sync::Mutex::new(Vec::new());
        std::thread::scope(|scope| {
            for _ in 0..8 {
                scope.spawn(|| {
                    while let Some(r) =
                        refs.get(next.fetch_add(1, std::sync::atomic::Ordering::Relaxed))
                    {
                        let checked = crate::registry::resolve_image_digests(r).and_then(|d| {
                            let signers = signers_for(&catalog, r)?;
                            verify_with_signers(&root, &signers, r, &[&d.top, &d.platform])
                        });
                        match checked {
                            Ok(signer) => println!("{r}: {signer}"),
                            Err(e) => failures.lock().unwrap().push(format!("{r}: {e:#}")),
                        }
                    }
                });
            }
        });
        let failures = failures.into_inner().unwrap();
        println!("{} images checked", refs.len());
        assert!(failures.is_empty(), "{}", failures.join("\n"));
    }

    fn check(pki: &Pki, sigs: &[RawCosignSignature]) -> Result<()> {
        first_accepted(sigs, |sig| {
            verify_one(&pki.root(), &[&signer()], sig, DIGEST, IMAGE).map(|_| ())
        })
    }

    #[test]
    fn accepts_a_valid_signature() {
        let pki = Pki::new();
        let sig = pki.signature(&RUN, DIGEST, IMAGE);
        assert_eq!(
            verify_one(&pki.root(), &[&signer()], &sig, DIGEST, IMAGE).unwrap(),
            &signer()
        );
    }

    #[test]
    fn accepts_when_any_signature_is_valid() {
        let pki = Pki::new();
        let bad = pki.signature(&RUN, "sha256:other", IMAGE);
        let good = pki.signature(&RUN, DIGEST, IMAGE);
        check(&pki, &[bad, good]).unwrap();
    }

    #[test]
    fn refuses_an_unsigned_image() {
        let pki = Pki::new();
        assert!(check(&pki, &[]).is_err());
    }

    #[test]
    fn refuses_a_signature_without_certificate_or_log_evidence() {
        let pki = Pki::new();
        let mut no_cert = pki.signature(&RUN, DIGEST, IMAGE);
        no_cert.certificate = None;
        assert!(check(&pki, &[no_cert]).is_err());
        let mut no_log = pki.signature(&RUN, DIGEST, IMAGE);
        no_log.rekor_bundle = None;
        assert!(check(&pki, &[no_log]).is_err());
    }

    #[test]
    fn a_certificate_must_name_the_expected_run() {
        let pki = Pki::new();
        let workflow = "https://github.com/tuna-os/example/.github/workflows/";
        let any = signer();
        let pinned = KeylessSigner {
            workflow: Some(".github/workflows/wf.yml".into()),
            ..signer()
        };
        let leak = |s: String| -> &'static str { Box::leak(s.into_boxed_str()) };
        let named = |file: &str| Run {
            workflow: leak(format!("{workflow}{file}")),
            ..RUN
        };
        for (what, run, for_any, for_pinned) in [
            ("the run", RUN, true, true),
            (
                "names in another case",
                Run {
                    workflow: "https://github.com/Tuna-OS/Example/.github/workflows/wf.yml@refs/heads/main",
                    repository: "https://github.com/Tuna-OS/Example",
                    ..RUN
                },
                true,
                true,
            ),
            (
                "another workflow file",
                named("other.yaml@refs/heads/main"),
                true,
                false,
            ),
            (
                "a longer branch",
                named("wf.yml@refs/heads/main-evil"),
                false,
                false,
            ),
            ("a tag", named("wf.yml@refs/tags/main"), false, false),
            (
                "not a workflow file",
                named("a/b.yml@refs/heads/main"),
                false,
                false,
            ),
            (
                "another issuer",
                Run {
                    issuer: "https://other-issuer.test",
                    ..RUN
                },
                false,
                false,
            ),
            (
                "a longer repository name",
                Run {
                    workflow: "https://github.com/tuna-os/example-evil/.github/workflows/wf.yml@refs/heads/main",
                    repository: "https://github.com/tuna-os/example-evil",
                    ..RUN
                },
                false,
                false,
            ),
            (
                "a run for another repository",
                Run {
                    repository: "https://github.com/other/example",
                    ..RUN
                },
                false,
                false,
            ),
            (
                "a run on another branch",
                Run {
                    git_ref: "refs/heads/dev",
                    ..RUN
                },
                false,
                false,
            ),
        ] {
            let sig = pki.signature(&run, DIGEST, IMAGE);
            for (signer, want) in [(&any, for_any), (&pinned, for_pinned)] {
                let got = verify_one(&pki.root(), &[signer], &sig, DIGEST, IMAGE);
                assert_eq!(got.is_ok(), want, "{what}: {signer:?}");
            }
        }
    }

    fn pem(key: &PKey<Private>) -> Vec<u8> {
        key.public_key_to_pem().unwrap()
    }

    fn public(key: &PKey<Private>) -> PKey<Public> {
        PKey::public_key_from_pem(&pem(key)).unwrap()
    }

    fn key_signature(key: &PKey<Private>, digest: &str, image: &str) -> RawCosignSignature {
        // The payload is that of a keyless signature; the rest is dropped.
        let payload = Pki::new().signature(&RUN, digest, image).payload;
        RawCosignSignature {
            signature: BASE64.encode(sign(key, &payload)),
            payload,
            certificate: None,
            rekor_bundle: None,
        }
    }

    #[test]
    fn a_key_signature_needs_the_key_the_digest_and_the_image() {
        let key = ec_key();
        let tagged = format!("{IMAGE}:stable");
        for (what, sig, want) in [
            ("signed", key_signature(&key, DIGEST, IMAGE), true),
            ("names the tag", key_signature(&key, DIGEST, &tagged), true),
            (
                "another key",
                key_signature(&ec_key(), DIGEST, IMAGE),
                false,
            ),
            (
                "another digest",
                key_signature(&key, "sha256:22", IMAGE),
                false,
            ),
            (
                "another image",
                key_signature(&key, DIGEST, "ghcr.io/tuna-os/other"),
                false,
            ),
        ] {
            let got = verify_key_signature(&public(&key), &sig, DIGEST, IMAGE);
            assert_eq!(got.is_ok(), want, "{what}");
        }
        let mut changed = key_signature(&key, DIGEST, IMAGE);
        changed.payload.push(b' ');
        assert!(verify_key_signature(&public(&key), &changed, DIGEST, IMAGE).is_err());
    }

    #[test]
    fn a_key_bundle_needs_the_key_the_digest_and_an_image_signature() {
        let key = ec_key();
        let signed = |by: &PKey<Private>, digest: &str, predicate: &str| -> Vec<u8> {
            let mut b = bundle(&Pki::new(), &RUN, digest, predicate);
            let payload = BASE64
                .decode(b["dsseEnvelope"]["payload"].as_str().unwrap())
                .unwrap();
            let sig = sign(by, &dsse_pre_auth(IN_TOTO_PAYLOAD, &payload));
            b["dsseEnvelope"]["signatures"][0]["sig"] = BASE64.encode(sig).into();
            b["verificationMaterial"] = serde_json::json!({"publicKey": {"hint": "x"}});
            b.to_string().into_bytes()
        };
        for (what, raw, want) in [
            ("signed", signed(&key, DIGEST, SIGN_PREDICATE), true),
            (
                "another key",
                signed(&ec_key(), DIGEST, SIGN_PREDICATE),
                false,
            ),
            (
                "another digest",
                signed(&key, "sha256:22", SIGN_PREDICATE),
                false,
            ),
            (
                "an attestation",
                signed(&key, DIGEST, "https://spdx.dev/Document"),
                false,
            ),
            (
                "a keyless bundle",
                bundle(&Pki::new(), &RUN, DIGEST, SIGN_PREDICATE)
                    .to_string()
                    .into_bytes(),
                false,
            ),
        ] {
            let got = verify_key_bundle(&public(&key), &raw, DIGEST);
            assert_eq!(got.is_ok(), want, "{what}");
        }
    }

    #[test]
    fn a_key_file_must_have_the_pinned_hash_and_be_p256() {
        let file = pem(&ec_key());
        let hash = hex_encode(&sha256(&file));
        assert!(parse_key(&file, &hash).is_ok());
        assert!(parse_key(&pem(&ec_key()), &hash).is_err(), "changed file");
        let group = EcGroup::from_curve_name(Nid::SECP384R1).unwrap();
        let p384 = pem(&PKey::from_ec_key(EcKey::generate(&group).unwrap()).unwrap());
        for (what, file) in [("P-384", p384), ("not a key", b"hello".to_vec())] {
            let hash = hex_encode(&sha256(&file));
            assert!(parse_key(&file, &hash).is_err(), "{what}");
        }
    }

    /// The bundle of [`verify_blob`], as `cosign sign-blob` writes it.
    fn blob_bundle(pki: &Pki, who: &Run, blob: &[u8]) -> Value {
        let key = ec_key();
        let leaf = cert(&key, Some((&pki.ca_cert, &pki.ca_key)), Some(who));
        let sig = BASE64.encode(sign(&key, blob));
        let body = BASE64.encode(
            serde_json::json!({"apiVersion": "0.0.1", "kind": "hashedrekord", "spec": {
                "data": {"hash": {"algorithm": "sha256", "value": hex_encode(&sha256(blob))}},
                "signature": {
                    "content": sig,
                    "publicKey": {"content": BASE64.encode(leaf.to_pem().unwrap())},
                },
            }})
            .to_string(),
        );
        let mut b = bundle(pki, who, DIGEST, SIGN_PREDICATE);
        let entry = &mut b["verificationMaterial"]["tlogEntries"][0];
        let canonical = format!(
            "{{\"body\":\"{body}\",\"integratedTime\":{},\"logID\":\"{}\",\"logIndex\":42}}",
            entry["integratedTime"].as_str().unwrap(),
            hex_encode(&pki.log_key_id())
        );
        entry["inclusionPromise"]["signedEntryTimestamp"] = BASE64
            .encode(sign(&pki.log_key, canonical.as_bytes()))
            .into();
        entry["canonicalizedBody"] = body.into();
        b["verificationMaterial"]["certificate"]["rawBytes"] =
            BASE64.encode(leaf.to_der().unwrap()).into();
        b["dsseEnvelope"] = Value::Null;
        b["messageSignature"] = serde_json::json!({"signature": sig});
        b
    }

    #[test]
    fn a_signed_file_needs_the_expected_run_and_the_same_bytes() {
        let pki = Pki::new();
        let blob = b"{\"schemaVersion\":1}";
        let evil = Run {
            repository: "https://github.com/evil/example",
            ..RUN
        };
        let raw = |b: Value| b.to_string().into_bytes();
        for (what, root, bundle, blob, want) in [
            (
                "signed",
                pki.root(),
                raw(blob_bundle(&pki, &RUN, blob)),
                &blob[..],
                true,
            ),
            (
                "changed file",
                pki.root(),
                raw(blob_bundle(&pki, &RUN, blob)),
                b"{}",
                false,
            ),
            (
                "another run",
                pki.root(),
                raw(blob_bundle(&pki, &evil, blob)),
                blob,
                false,
            ),
            (
                "another authority",
                Pki::new().root(),
                raw(blob_bundle(&pki, &RUN, blob)),
                blob,
                false,
            ),
            (
                "an image signature",
                pki.root(),
                raw(bundle(&pki, &RUN, DIGEST, SIGN_PREDICATE)),
                blob,
                false,
            ),
        ] {
            let got = verify_blob(&root, &signer(), &bundle, blob);
            assert_eq!(got.is_ok(), want, "{what}: {got:?}");
        }
    }

    #[test]
    fn a_target_is_pinned_to_the_checked_build_and_follows_its_tag() {
        use crate::registry::ImageDigests;
        let digests = |top: &str| ImageDigests {
            top: top.into(),
            platform: "sha256:p".into(),
        };
        let ok = |_: &str, _: &[&str]| Ok(Signer::Keyless(signer()));
        let refuse = |_: &str, _: &[&str]| Err(anyhow!("not signed"));
        let no_registry = |_: &str| Err(anyhow!("no registry"));

        let got = verify_target_with(
            "docker://localhost:5000/a/b:stable",
            false,
            |_| Ok(digests("sha256:i")),
            |_, candidates| {
                assert_eq!(candidates, ["sha256:i", "sha256:p"]);
                ok("", &[])
            },
        )
        .unwrap();
        assert_eq!(got.follow, "localhost:5000/a/b:stable");
        assert_eq!(got.pinned, "localhost:5000/a/b@sha256:p");

        for (what, result) in [
            (
                "a refused image",
                verify_target_with("a.b/c/d:e", false, |_| Ok(digests("sha256:p")), refuse),
            ),
            (
                "an image that cannot be read",
                verify_target_with("a.b/c/d:e", false, no_registry, ok),
            ),
        ] {
            assert!(result.is_err(), "accepted {what}");
        }

        // The opt-out skips the check, and still pins what it can.
        let got = verify_target_with("a.b/c/d:e", true, |_| Ok(digests("sha256:p")), refuse);
        assert_eq!(got.unwrap().pinned, "a.b/c/d@sha256:p");
        let got = verify_target_with("localhost/d:e", true, no_registry, refuse);
        assert_eq!(got.unwrap().pinned, "localhost/d:e");
    }

    #[test]
    fn image_tag_defaults_to_latest_and_is_none_for_a_digest() {
        for (input, want) in [
            ("docker://ghcr.io/a/b:lts", Some("lts")),
            ("localhost:5000/a/b", Some("latest")),
            ("localhost:5000/a/b:v1", Some("v1")),
            ("ghcr.io/a/b@sha256:abc", None),
            ("ghcr.io/a/b:lts@sha256:abc", None),
        ] {
            assert_eq!(image_tag(input), want, "{input}");
        }
    }

    #[test]
    fn refuses_a_signature_for_another_digest_or_image() {
        let pki = Pki::new();
        let other_digest = pki.signature(&RUN, "sha256:other", IMAGE);
        assert!(check(&pki, &[other_digest]).is_err());
        let other_image = pki.signature(&RUN, DIGEST, "ghcr.io/tuna-os/other");
        assert!(check(&pki, &[other_image]).is_err());
    }

    #[test]
    fn refuses_a_tampered_payload_or_signature() {
        let pki = Pki::new();
        let mut tampered = pki.signature(&RUN, DIGEST, IMAGE);
        tampered.payload.push(b' ');
        assert!(check(&pki, &[tampered]).is_err());
        let mut other_sig = pki.signature(&RUN, DIGEST, IMAGE);
        other_sig.signature = pki.signature(&RUN, DIGEST, IMAGE).signature;
        assert!(check(&pki, &[other_sig]).is_err());
    }

    #[test]
    fn refuses_a_certificate_from_another_authority() {
        let pki = Pki::new();
        let sig = Pki::new().signature(&RUN, DIGEST, IMAGE);
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn refuses_log_evidence_from_another_log() {
        let pki = Pki::new();
        let mut sig = pki.signature(&RUN, DIGEST, IMAGE);
        sig.rekor_bundle = Pki::new().signature(&RUN, DIGEST, IMAGE).rekor_bundle;
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn refuses_a_certificate_outside_its_validity_at_log_time() {
        let pki = Pki::new();
        let mut sig = pki.signature(&RUN, DIGEST, IMAGE);
        // Re-sign the log entry with a time long before the certificate existed.
        let mut b: Value = serde_json::from_str(sig.rekor_bundle.as_deref().unwrap()).unwrap();
        let body = b["Payload"]["body"].as_str().unwrap().to_string();
        let log_id = b["Payload"]["logID"].as_str().unwrap().to_string();
        let canonical = format!(
            "{{\"body\":\"{body}\",\"integratedTime\":1000,\"logID\":\"{log_id}\",\"logIndex\":42}}"
        );
        b["Payload"]["integratedTime"] = 1000.into();
        b["SignedEntryTimestamp"] = BASE64
            .encode(sign(&pki.log_key, canonical.as_bytes()))
            .into();
        sig.rekor_bundle = Some(b.to_string());
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn vendored_trusted_root_loads() {
        TrustRoot::from_json(SIGSTORE_TRUSTED_ROOT).unwrap();
    }

    #[test]
    fn trusted_signers_match_the_catalog() {
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../catalog/catalog.json");
        let Ok(text) = std::fs::read_to_string(path) else {
            return; // built outside the escape-hatch checkout
        };
        let catalog: Value = serde_json::from_str(&text).unwrap();
        let catalog: Vec<(&str, &str)> = catalog["trustedSigners"]
            .as_array()
            .unwrap()
            .iter()
            .map(|s| {
                (
                    s["identity"].as_str().unwrap(),
                    s["issuer"].as_str().unwrap(),
                )
            })
            .collect();
        let ours = format!(
            "https://github.com/{}/{}@refs/heads/main",
            TUNAOS_BUILD.0, TUNAOS_BUILD.1
        );
        assert_eq!(catalog, [(ours.as_str(), GITHUB_ACTIONS)]);
    }

    #[test]
    fn image_repository_drops_transport_tag_and_digest() {
        for (input, want) in [
            ("docker://ghcr.io/a/b:latest", "ghcr.io/a/b"),
            ("ghcr.io/a/b@sha256:abc", "ghcr.io/a/b"),
            ("localhost:5000/a/b", "localhost:5000/a/b"),
            ("localhost:5000/a/b:v1", "localhost:5000/a/b"),
        ] {
            assert_eq!(image_repository(input), want);
        }
    }
}
