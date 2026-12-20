//! Check that the target image was signed by a trusted CI run before the
//! migration touches the machine.
//!
//! The image's keyless cosign signature is stored in the registry beside the
//! image, in the classic format: a manifest under the tag `sha256-<hex>.sig`
//! whose layers carry the simple-signing payload and, as annotations, the
//! signature, the Fulcio certificate and the Rekor evidence. It is the same
//! format `helper/internal/imagesig` checks for the Go helper.
//!
//! A signature counts only when all of this holds:
//!
//! - the Fulcio certificate chains to a certificate authority of the vendored
//!   Sigstore trusted root ([`SIGSTORE_TRUSTED_ROOT`]), valid at the time the
//!   Rekor log integrated the entry;
//! - the Rekor signed entry timestamp verifies with a log key of that trusted
//!   root, and the log entry records this signature, certificate and payload;
//! - the certificate names a signer of [`TRUSTED_SIGNERS`] (identity and
//!   issuer, by exact match, no wildcards);
//! - the signature verifies over the payload with the certificate's key;
//! - the payload names the image digest and the image.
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

/// Whether the environment asks to skip the check.
pub fn unsigned_allowed() -> bool {
    std::env::var(UNSIGNED_OPT_OUT_ENV).is_ok_and(|v| v == "1")
}

/// Check the signature of `manifest_digest` of `image_ref` against the
/// vendored trusted root and [`TRUSTED_SIGNERS`]. `image_ref` may carry a
/// transport, a tag or a digest; only the repository counts.
pub fn verify_image(image_ref: &str, manifest_digest: &str) -> Result<()> {
    let root = TrustRoot::from_json(SIGSTORE_TRUSTED_ROOT)?;
    let sigs = crate::registry::fetch_cosign_signatures(image_ref, manifest_digest)?;
    let signer = verify_signatures(
        &root,
        TRUSTED_SIGNERS,
        &sigs,
        manifest_digest,
        &image_repository(image_ref),
    )
    .with_context(|| {
        format!(
            "image {image_ref} ({manifest_digest}) is not signed by a trusted signer; \
             set {UNSIGNED_OPT_OUT_ENV}=1 to migrate to a third-party image anyway"
        )
    })?;
    println!("Image signature verified: signed by {}", signer.identity);
    Ok(())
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
    let log = root
        .tlogs
        .iter()
        .find(|l| l.key_id == log_id)
        .ok_or_else(|| anyhow!("the transparency log is not in the trusted root"))?;

    // What the log signed: the canonical JSON of the entry, keys sorted.
    let canonical = format!(
        "{{\"body\":{},\"integratedTime\":{time},\"logID\":{},\"logIndex\":{index}}}",
        Value::String(body.to_string()),
        Value::String(p["logID"].as_str().unwrap_or_default().to_string()),
    );
    let ok = if log.key.id() == Id::ED25519 {
        openssl::sign::Verifier::new_without_digest(&log.key)?
            .verify_oneshot(&set, canonical.as_bytes())
    } else {
        let mut v = openssl::sign::Verifier::new(MessageDigest::sha256(), &log.key)?;
        v.update(canonical.as_bytes())?;
        v.verify(&set)
    };
    if !ok.unwrap_or(false) {
        bail!("the transparency log timestamp does not verify");
    }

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
    let logged_cert = BASE64.decode(
        spec["signature"]["publicKey"]["content"]
            .as_str()
            .unwrap_or_default(),
    )?;
    let same_cert = X509::from_pem(&logged_cert)
        .ok()
        .and_then(|c| Some(c.to_der().ok()? == leaf.to_der().ok()?))
        .unwrap_or(false);
    if !same_cert {
        bail!("the transparency log entry is for another certificate");
    }
    Ok(time)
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
