//! Check that the target image was signed by a trusted CI run before the
//! migration touches the machine.
//!
//! The image's keyless cosign signature is stored in the registry beside the
//! image, in one of two formats. `helper/internal/imagesig` checks the same
//! two for the Go helper:
//!
//! - classic: a manifest under the tag `sha256-<hex>.sig` whose layers carry
//!   the simple-signing payload and, as annotations, the signature, the
//!   Fulcio certificate and the Rekor evidence (Dakota);
//! - bundle: a Sigstore bundle stored as a referrer of the image, which holds
//!   a signed in-toto statement, the certificate and the Rekor entry (every
//!   TunaOS image since cosign 3).
//!
//! A signature counts only when all of this holds:
//!
//! - the Fulcio certificate chains to a certificate authority of the vendored
//!   Sigstore trusted root ([`SIGSTORE_TRUSTED_ROOT`]), valid at the time the
//!   Rekor log integrated the entry;
//! - the Rekor signed entry timestamp verifies with a log key of that trusted
//!   root, and the log entry records this signature, certificate and payload;
//! - the certificate names a signer that [`signers_for`] accepts for this
//!   image's repository (identity and issuer, by exact match, no wildcards);
//! - the signature verifies over the payload with the certificate's key;
//! - the payload names the image digest and, in the classic format, the
//!   image. A bundle's statement has no image name, so it must be an image
//!   signature and not another attestation (an SBOM) of the same digest.
//!
//! The check fails closed: a missing or invalid signature, or a signer that is
//! not trusted, is an error. Signed certificate timestamps (the Fulcio CT log)
//! are not checked; the Rekor timestamp already fixes the time of signing.
//!
//! [`UNSIGNED_OPT_OUT_ENV`] switches the check off for third-party images.

use anyhow::{Context, Result, anyhow, bail};
use base64::Engine;
use base64::engine::general_purpose::STANDARD as BASE64;
use openssl::hash::MessageDigest;
use openssl::pkey::{Id, PKey, Public};
use openssl::sha::sha256;
use openssl::stack::Stack;
use openssl::x509::store::X509StoreBuilder;
use openssl::x509::verify::X509VerifyParam;
use openssl::x509::{X509, X509StoreContext};
use serde_json::Value;

use crate::registry::RawCosignSignature;

/// Sigstore's public-good trusted root, copied from
/// `helper/internal/engine/sigstore-trusted-root.json`. Refresh both files
/// together when Sigstore rotates a key.
pub const SIGSTORE_TRUSTED_ROOT: &[u8] = include_bytes!("sigstore-trusted-root.json");

/// Set to `1` to migrate to an image that is not signed by a trusted signer
/// (a third-party image). The migration then skips the signature check.
pub const UNSIGNED_OPT_OUT_ENV: &str = "BOOTC_MIGRATE_ALLOW_UNSIGNED";

/// A CI identity that may sign an image.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Signer {
    /// The certificate's subject alternative name (the workflow ref).
    pub identity: &'static str,
    /// The OIDC issuer that vouched for the identity.
    pub issuer: &'static str,
}

/// The accepted signers. Keep in step with `trustedSigners` in
/// `catalog/catalog.json` (a test checks it).
pub const TRUSTED_SIGNERS: &[Signer] = &[Signer {
    identity: "https://github.com/tuna-os/tunaOS/.github/workflows/reusable-build-image.yml@refs/heads/main",
    issuer: "https://token.actions.githubusercontent.com",
}];

const GITHUB_ACTIONS: &str = "https://token.actions.githubusercontent.com";

/// Repositories that another project's CI signs, with the only signers
/// accepted for each. A signer here counts for its own repositories and for
/// no other image. These are the images the app offers to move to
/// (`catalog/catalog.json`), signed as their Bootables listings state.
const REPOSITORY_SIGNERS: &[(&[&str], &[Signer])] = &[
    (
        &[
            "ghcr.io/projectbluefin/dakota",
            "ghcr.io/projectbluefin/dakota-nvidia",
        ],
        &[
            Signer {
                identity: "https://github.com/projectbluefin/dakota/.github/workflows/publish.yml@refs/heads/testing",
                issuer: GITHUB_ACTIONS,
            },
            Signer {
                identity: "https://github.com/projectbluefin/dakota/.github/workflows/publish.yml@refs/heads/main",
                issuer: GITHUB_ACTIONS,
            },
        ],
    ),
    (
        &["ghcr.io/tuna-os/ohio", "ghcr.io/tuna-os/ohio-nvidia"],
        &[Signer {
            identity: "https://github.com/tuna-os/ohio/.github/workflows/build-ohio.yml@refs/heads/testing",
            issuer: GITHUB_ACTIONS,
        }],
    ),
];

/// The signers accepted for the image repository `image` (`host/repo`): its
/// own entry in [`REPOSITORY_SIGNERS`], else [`TRUSTED_SIGNERS`].
pub fn signers_for(image: &str) -> &'static [Signer] {
    REPOSITORY_SIGNERS
        .iter()
        .find(|(repos, _)| repos.contains(&image))
        .map_or(TRUSTED_SIGNERS, |(_, signers)| signers)
}

/// Whether the environment asks to skip the check.
pub fn unsigned_allowed() -> bool {
    std::env::var(UNSIGNED_OPT_OUT_ENV).is_ok_and(|v| v == "1")
}

/// Check the signature of `manifest_digest` of `image_ref` against the
/// vendored trusted root and the signers of its repository
/// ([`signers_for`]). `image_ref` may carry a transport, a tag or a digest;
/// only the repository counts.
pub fn verify_image(image_ref: &str, manifest_digest: &str) -> Result<()> {
    let root = TrustRoot::from_json(SIGSTORE_TRUSTED_ROOT)?;
    let image = image_repository(image_ref);
    let signers = signers_for(&image);
    let classic = || {
        let sigs = crate::registry::fetch_cosign_signatures(image_ref, manifest_digest)?;
        verify_signatures(&root, signers, &sigs, manifest_digest, &image)
    };
    let bundles = || {
        let bundles = crate::registry::fetch_sigstore_bundles(image_ref, manifest_digest)?;
        verify_bundles(&root, signers, &bundles, manifest_digest)
    };
    let signer = first_verified(bundles, classic).with_context(|| {
        format!(
            "image {image_ref} ({manifest_digest}) is not signed by a trusted signer; \
             set {UNSIGNED_OPT_OUT_ENV}=1 to migrate to a third-party image anyway"
        )
    })?;
    println!("Image signature verified: signed by {}", signer.identity);
    Ok(())
}

/// The signer from the bundles, else from the classic signatures. When
/// neither verifies, the error names both reasons.
fn first_verified(
    bundles: impl FnOnce() -> Result<&'static Signer>,
    classic: impl FnOnce() -> Result<&'static Signer>,
) -> Result<&'static Signer> {
    bundles().or_else(|bundle| {
        classic().map_err(|classic| {
            anyhow!("Sigstore bundle: {bundle:#}; classic signature: {classic:#}")
        })
    })
}

/// `host/repo` of an image reference: no transport, tag or digest.
fn image_repository(image_ref: &str) -> String {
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

/// Accept `sigs` when at least one is a valid signature of `digest` for
/// `image` (`host/repo`) by one of `signers`; return that signer. Otherwise
/// fail, naming why each signature was refused.
pub fn verify_signatures<'a>(
    root: &TrustRoot,
    signers: &'a [Signer],
    sigs: &[RawCosignSignature],
    digest: &str,
    image: &str,
) -> Result<&'a Signer> {
    if sigs.is_empty() {
        bail!("the image has no signature");
    }
    let mut reasons = Vec::new();
    for sig in sigs {
        match verify_one(root, signers, sig, digest, image) {
            Ok(signer) => return Ok(signer),
            Err(e) => reasons.push(format!("{e:#}")),
        }
    }
    bail!("no valid signature: {}", reasons.join("; "))
}

fn verify_one<'a>(
    root: &TrustRoot,
    signers: &'a [Signer],
    sig: &RawCosignSignature,
    digest: &str,
    image: &str,
) -> Result<&'a Signer> {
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
    let key = leaf.public_key()?;
    let mut verifier = openssl::sign::Verifier::new(MessageDigest::sha256(), &key)?;
    verifier.update(&sig.payload)?;
    if !verifier.verify(&signature).unwrap_or(false) {
        bail!("the signature does not match the payload");
    }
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
    let spec = &entry["spec"];
    if entry["kind"] != "hashedrekord" {
        bail!("the transparency log entry is not a hashedrekord");
    }
    let logged_hash = spec["data"]["hash"]["value"].as_str().unwrap_or_default();
    if spec["data"]["hash"]["algorithm"] != "sha256"
        || !logged_hash.eq_ignore_ascii_case(&hex_encode(&sha256(&sig.payload)))
    {
        bail!("the transparency log entry is for another payload");
    }
    let logged_sig = BASE64.decode(spec["signature"]["content"].as_str().unwrap_or_default())?;
    let own_sig = BASE64.decode(sig.signature.trim()).unwrap_or_default();
    if logged_sig.is_empty() || logged_sig != own_sig {
        bail!("the transparency log entry is for another signature");
    }
    let logged_cert = spec["signature"]["publicKey"]["content"]
        .as_str()
        .unwrap_or_default();
    if !is_same_certificate(logged_cert, leaf) {
        bail!("the transparency log entry is for another certificate");
    }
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

/// Accept `bundles` when at least one is a valid image signature of `digest`
/// by one of `signers`; return that signer. Otherwise fail, naming why each
/// bundle was refused.
pub fn verify_bundles<'a>(
    root: &TrustRoot,
    signers: &'a [Signer],
    bundles: &[Vec<u8>],
    digest: &str,
) -> Result<&'a Signer> {
    if bundles.is_empty() {
        bail!("the image has no signature bundle");
    }
    let mut reasons = Vec::new();
    for bundle in bundles {
        match verify_bundle(root, signers, bundle, digest) {
            Ok(signer) => return Ok(signer),
            Err(e) => reasons.push(format!("{e:#}")),
        }
    }
    bail!("no valid signature: {}", reasons.join("; "))
}

fn verify_bundle<'a>(
    root: &TrustRoot,
    signers: &'a [Signer],
    bundle: &[u8],
    digest: &str,
) -> Result<&'a Signer> {
    let b: Value = serde_json::from_slice(bundle).context("invalid signature bundle")?;
    let material = &b["verificationMaterial"];
    let der = BASE64
        .decode(
            material["certificate"]["rawBytes"]
                .as_str()
                .ok_or_else(|| {
                    anyhow!("the bundle has no certificate (not a keyless signature)")
                })?,
        )
        .context("invalid certificate encoding")?;
    let leaf = X509::from_der(&der).context("invalid signature certificate")?;

    // Exactly one signature: which one the log entry covers is then certain.
    let envelope = &b["dsseEnvelope"];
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

    let time = check_dsse_entry(root, &material["tlogEntries"], &payload, &signature, &leaf)?;
    check_chain(root, &leaf, time)?;
    let signer = match_signer(&leaf, signers)?;

    let key = leaf.public_key()?;
    let mut verifier = openssl::sign::Verifier::new(MessageDigest::sha256(), &key)?;
    verifier.update(&dsse_pre_auth(IN_TOTO_PAYLOAD, &payload))?;
    if !verifier.verify(&signature).unwrap_or(false) {
        bail!("the signature does not match the statement");
    }
    check_statement(&payload, digest)?;
    Ok(signer)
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

/// Find a transparency log entry of the bundle that verifies and records this
/// statement, signature and certificate. Returns its integration time.
fn check_dsse_entry(
    root: &TrustRoot,
    entries: &Value,
    payload: &[u8],
    signature: &[u8],
    leaf: &X509,
) -> Result<i64> {
    let mut last = anyhow!("the bundle has no transparency log evidence");
    for entry in entries.as_array().into_iter().flatten() {
        match check_one_dsse_entry(root, entry, payload, signature, leaf) {
            Ok(time) => return Ok(time),
            Err(e) => last = e,
        }
    }
    Err(last)
}

fn check_one_dsse_entry(
    root: &TrustRoot,
    entry: &Value,
    payload: &[u8],
    signature: &[u8],
    leaf: &X509,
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
    if logged["kind"] != "dsse" {
        bail!("the transparency log entry is not a signed statement");
    }
    let spec = &logged["spec"];
    let logged_hash = spec["payloadHash"]["value"].as_str().unwrap_or_default();
    if spec["payloadHash"]["algorithm"] != "sha256"
        || !logged_hash.eq_ignore_ascii_case(&hex_encode(&sha256(payload)))
    {
        bail!("the transparency log entry is for another statement");
    }
    let Some([logged_sig]) = spec["signatures"].as_array().map(Vec::as_slice) else {
        bail!("the transparency log entry does not hold exactly one signature");
    };
    let sig = BASE64.decode(logged_sig["signature"].as_str().unwrap_or_default())?;
    if sig.is_empty() || sig != signature {
        bail!("the transparency log entry is for another signature");
    }
    if !is_same_certificate(logged_sig["verifier"].as_str().unwrap_or_default(), leaf) {
        bail!("the transparency log entry is for another certificate");
    }
    Ok(time)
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

// OIDs 1.3.6.1.4.1.57264.1.1 (issuer, raw string) and .1.8 (issuer, DER string).
const OID_ISSUER_V1: [u8; 10] = [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x01];
const OID_ISSUER_V2: [u8; 10] = [0x2b, 0x06, 0x01, 0x04, 0x01, 0x83, 0xbf, 0x30, 0x01, 0x08];

fn match_signer<'a>(leaf: &X509, signers: &'a [Signer]) -> Result<&'a Signer> {
    let der = leaf.to_der()?;
    let issuer = extension_string(&der, &OID_ISSUER_V2, true)
        .or_else(|| extension_string(&der, &OID_ISSUER_V1, false))
        .ok_or_else(|| anyhow!("the certificate names no OIDC issuer"))?;
    let identities: Vec<String> = leaf
        .subject_alt_names()
        .into_iter()
        .flatten()
        .filter_map(|n| n.uri().map(str::to_string))
        .collect();
    signers
        .iter()
        .find(|s| s.issuer == issuer && identities.iter().any(|i| i == s.identity))
        .ok_or_else(|| {
            anyhow!(
                "signer {} (issuer {issuer}) is not trusted",
                identities.join(", ")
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
    if critical["identity"]["docker-reference"] != image {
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
    const SIGNER: Signer = Signer {
        identity: "https://example.test/wf.yml@refs/heads/main",
        issuer: "https://issuer.test",
    };

    fn ec_key() -> PKey<Private> {
        let group = EcGroup::from_curve_name(Nid::X9_62_PRIME256V1).unwrap();
        PKey::from_ec_key(EcKey::generate(&group).unwrap()).unwrap()
    }

    fn cert(
        key: &PKey<Private>,
        ca: Option<(&X509, &PKey<Private>)>,
        san: Option<&str>,
        issuer_ext: Option<&str>,
    ) -> X509 {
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
        if let Some(san) = san {
            let ext = SubjectAlternativeName::new()
                .uri(san)
                .build(&b.x509v3_context(ca.map(|(c, _)| c.as_ref()), None))
                .unwrap();
            b.append_extension(ext).unwrap();
        }
        if let Some(issuer) = issuer_ext {
            // Sigstore's v1 issuer extension: the raw string as the value.
            let oid = Asn1Object::from_str("1.3.6.1.4.1.57264.1.1").unwrap();
            let value = Asn1OctetString::new_from_bytes(issuer.as_bytes()).unwrap();
            b.append_extension(X509Extension::new_from_der(&oid, false, &value).unwrap())
                .unwrap();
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
                ca_cert: cert(&ca_key, None, None, None),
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
        fn signature(&self, who: &Signer, digest: &str, image: &str) -> RawCosignSignature {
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
            let leaf = cert(
                &leaf_key,
                Some((&self.ca_cert, &self.ca_key)),
                Some(who.identity),
                Some(who.issuer),
            );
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
    fn bundle(pki: &Pki, who: &Signer, digest: &str, predicate: &str) -> Value {
        let payload = serde_json::json!({
            "_type": "https://in-toto.io/Statement/v1",
            "subject": [{"digest": {"sha256": digest.trim_start_matches("sha256:")}}],
            "predicateType": predicate,
            "predicate": {},
        })
        .to_string()
        .into_bytes();
        let leaf_key = ec_key();
        let leaf = cert(
            &leaf_key,
            Some((&pki.ca_cert, &pki.ca_key)),
            Some(who.identity),
            Some(who.issuer),
        );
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

    fn check_bundles(pki: &Pki, bundles: &[Value]) -> Result<()> {
        let raw: Vec<Vec<u8>> = bundles.iter().map(|b| b.to_string().into_bytes()).collect();
        verify_bundles(&pki.root(), &[SIGNER], &raw, DIGEST).map(|_| ())
    }

    #[test]
    fn accepts_a_bundle_among_attestations() {
        let pki = Pki::new();
        let sbom = bundle(&pki, &SIGNER, DIGEST, "https://spdx.dev/Document");
        let good = bundle(&pki, &SIGNER, DIGEST, SIGN_PREDICATE);
        check_bundles(&pki, &[sbom, good]).unwrap();
    }

    #[test]
    fn refuses_bundles_that_do_not_sign_this_image() {
        let pki = Pki::new();
        let evil = Signer {
            identity: "https://example.test/evil.yml@refs/heads/main",
            ..SIGNER
        };
        let good = || bundle(&pki, &SIGNER, DIGEST, SIGN_PREDICATE);
        let other = || bundle(&pki, &SIGNER, DIGEST, SIGN_PREDICATE);
        let mut cases = vec![
            ("no bundle", vec![]),
            (
                "attestation only",
                vec![bundle(&pki, &SIGNER, DIGEST, "https://spdx.dev/Document")],
            ),
            (
                "other digest",
                vec![bundle(&pki, &SIGNER, "sha256:22", SIGN_PREDICATE)],
            ),
            (
                "other signer",
                vec![bundle(&pki, &evil, DIGEST, SIGN_PREDICATE)],
            ),
            (
                "other CA and log",
                vec![bundle(&Pki::new(), &SIGNER, DIGEST, SIGN_PREDICATE)],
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
    fn a_signer_counts_for_its_own_repositories_only() {
        let names = |image: &str| -> Vec<&str> {
            signers_for(image)
                .iter()
                .map(|s| s.identity.split("/.github/").next().unwrap())
                .collect()
        };
        let dakota = "https://github.com/projectbluefin/dakota";
        assert_eq!(names("ghcr.io/projectbluefin/dakota"), [dakota, dakota]);
        assert_eq!(
            names("ghcr.io/projectbluefin/dakota-nvidia"),
            [dakota, dakota]
        );
        assert_eq!(
            names("ghcr.io/tuna-os/ohio"),
            ["https://github.com/tuna-os/ohio"]
        );
        assert_eq!(
            names("ghcr.io/tuna-os/ohio-nvidia"),
            ["https://github.com/tuna-os/ohio"]
        );
        for other in [
            "ghcr.io/tuna-os/marlin",
            "ghcr.io/tuna-os/ohio-evil",
            "ghcr.io/projectbluefin/dakota/x",
            "evil.example/projectbluefin/dakota",
        ] {
            assert_eq!(
                names(other),
                ["https://github.com/tuna-os/tunaOS"],
                "{other}"
            );
        }
    }

    /// Every composefs image the app offers must pass the real check: a gap
    /// here is a move that the engine refuses after the download. Needs the
    /// network: `cargo test -- --ignored live_offered`.
    #[test]
    #[ignore = "reads the live registry"]
    fn live_offered_composefs_images_verify() {
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../catalog/catalog.json");
        let catalog: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let refs: Vec<String> = catalog["entries"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|e| e["backend"] == "composefs")
            .filter_map(|e| e["platforms"]["linux"]["imageRef"].as_str().map(Into::into))
            .collect();
        assert!(!refs.is_empty());
        let failures: Vec<String> = std::thread::scope(|scope| {
            let checks: Vec<_> = refs
                .iter()
                .map(|r| {
                    scope.spawn(move || {
                        crate::registry::platform_manifest_digest(r)
                            .and_then(|digest| verify_image(r, &digest))
                            .err()
                            .map(|e| format!("{r}: {e:#}"))
                    })
                })
                .collect();
            checks
                .into_iter()
                .filter_map(|c| c.join().unwrap())
                .collect()
        });
        assert!(failures.is_empty(), "{}", failures.join("\n"));
    }

    fn check(pki: &Pki, sigs: &[RawCosignSignature]) -> Result<()> {
        verify_signatures(&pki.root(), &[SIGNER], sigs, DIGEST, IMAGE).map(|_| ())
    }

    #[test]
    fn accepts_a_valid_signature() {
        let pki = Pki::new();
        let sig = pki.signature(&SIGNER, DIGEST, IMAGE);
        assert_eq!(
            verify_signatures(&pki.root(), &[SIGNER], &[sig], DIGEST, IMAGE).unwrap(),
            &SIGNER
        );
    }

    #[test]
    fn accepts_when_any_signature_is_valid() {
        let pki = Pki::new();
        let bad = pki.signature(&SIGNER, "sha256:other", IMAGE);
        let good = pki.signature(&SIGNER, DIGEST, IMAGE);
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
        let mut no_cert = pki.signature(&SIGNER, DIGEST, IMAGE);
        no_cert.certificate = None;
        assert!(check(&pki, &[no_cert]).is_err());
        let mut no_log = pki.signature(&SIGNER, DIGEST, IMAGE);
        no_log.rekor_bundle = None;
        assert!(check(&pki, &[no_log]).is_err());
    }

    #[test]
    fn refuses_a_signer_that_is_not_trusted() {
        let pki = Pki::new();
        let other_identity = Signer {
            identity: "https://example.test/evil.yml@refs/heads/main",
            ..SIGNER
        };
        let other_issuer = Signer {
            issuer: "https://other-issuer.test",
            ..SIGNER
        };
        for who in [other_identity, other_issuer] {
            let sig = pki.signature(&who, DIGEST, IMAGE);
            assert!(check(&pki, &[sig]).is_err());
        }
    }

    #[test]
    fn matches_signer_identity_exactly() {
        let pki = Pki::new();
        let longer = Signer {
            identity: "https://example.test/wf.yml@refs/heads/main-evil",
            ..SIGNER
        };
        let sig = pki.signature(&longer, DIGEST, IMAGE);
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn refuses_a_signature_for_another_digest_or_image() {
        let pki = Pki::new();
        let other_digest = pki.signature(&SIGNER, "sha256:other", IMAGE);
        assert!(check(&pki, &[other_digest]).is_err());
        let other_image = pki.signature(&SIGNER, DIGEST, "ghcr.io/tuna-os/other");
        assert!(check(&pki, &[other_image]).is_err());
    }

    #[test]
    fn refuses_a_tampered_payload_or_signature() {
        let pki = Pki::new();
        let mut tampered = pki.signature(&SIGNER, DIGEST, IMAGE);
        tampered.payload.push(b' ');
        assert!(check(&pki, &[tampered]).is_err());
        let mut other_sig = pki.signature(&SIGNER, DIGEST, IMAGE);
        other_sig.signature = pki.signature(&SIGNER, DIGEST, IMAGE).signature;
        assert!(check(&pki, &[other_sig]).is_err());
    }

    #[test]
    fn refuses_a_certificate_from_another_authority() {
        let pki = Pki::new();
        let sig = Pki::new().signature(&SIGNER, DIGEST, IMAGE);
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn refuses_log_evidence_from_another_log() {
        let pki = Pki::new();
        let mut sig = pki.signature(&SIGNER, DIGEST, IMAGE);
        sig.rekor_bundle = Pki::new().signature(&SIGNER, DIGEST, IMAGE).rekor_bundle;
        assert!(check(&pki, &[sig]).is_err());
    }

    #[test]
    fn refuses_a_certificate_outside_its_validity_at_log_time() {
        let pki = Pki::new();
        let mut sig = pki.signature(&SIGNER, DIGEST, IMAGE);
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
        let ours: Vec<(&str, &str)> = TRUSTED_SIGNERS
            .iter()
            .map(|s| (s.identity, s.issuer))
            .collect();
        assert_eq!(ours, catalog);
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
