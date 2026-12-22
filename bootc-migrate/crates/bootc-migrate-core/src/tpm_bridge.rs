//! Keep TPM2 auto-unlock working across the switch to systemd-boot (#167 B4).
//!
//! A Bluefin LUKS root that unlocks with the TPM (`ujust
//! setup-luks-tpm-unlock`) has a TPM2 key slot bound to PCR 7. Shim measures
//! its own state into PCR 7 and systemd-boot does not, so after the
//! migration that slot no longer unseals and the first boot would ask for a
//! passphrase the user may not remember.
//!
//! The hand-over, so that no boot asks:
//! 1. During the migration, while the source still boots through shim and
//!    its slot unseals, add a temporary TPM2 slot bound to no PCRs
//!    (`systemd-cryptenroll --unlock-tpm2-device=auto --tpm2-pcrs=`). The
//!    first boot of the target unlocks with it.
//! 2. A one-shot unit on the target enrolls a new slot bound to PCR 7 as
//!    systemd-boot leaves it, unlocking with the temporary slot, and then
//!    wipes only the temporary slot. The source's slot stays, so a boot back
//!    to the source still unlocks. When a step fails, the unit keeps the
//!    temporary slot and its record and tries again on the next boot: the
//!    disk never loses its working unlock.
//!
//! The record holds a slot number, and the disk's owner can put another key
//! in that slot later. So the unit and `rollback` wipe the recorded slot only
//! while the LUKS metadata proves that it is still the temporary one
//! ([`is_temporary_slot`]).
//!
//! The temporary slot unseals for any boot chain until the first boot of the
//! target replaces it. That is the window this trades for no prompt.

use anyhow::{Context, Result, anyhow, bail};
use std::collections::BTreeSet;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::Command;

/// Under the target's `/etc`: one `<LUKS UUID> <temporary key slot>` line per
/// disk. The unit runs while it exists and removes it when every disk has
/// its new slot.
pub const BRIDGE_STATE_REL: &str = "bootc-migrate/tpm-bridge";
/// Under the target's `/etc`: the script the unit runs.
pub const BRIDGE_SCRIPT_REL: &str = "bootc-migrate/tpm-reenroll.sh";
pub const BRIDGE_UNIT: &str = "bootc-migrate-tpm-reenroll.service";

/// The key slots of the `systemd-tpm2` tokens in `cryptsetup luksDump
/// --dump-json-metadata` output.
pub fn tpm2_keyslots(luks_json: &str) -> BTreeSet<String> {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(luks_json) else {
        return BTreeSet::new();
    };
    let Some(tokens) = value.get("tokens").and_then(|t| t.as_object()) else {
        return BTreeSet::new();
    };
    tokens
        .values()
        .filter(|t| t.get("type").and_then(|v| v.as_str()) == Some("systemd-tpm2"))
        .flat_map(|t| {
            t.get("keyslots")
                .and_then(|k| k.as_array())
                .into_iter()
                .flatten()
                .filter_map(|s| s.as_str().map(str::to_string))
        })
        .collect()
}

/// Whether `slot` still holds the temporary key the migration added: a
/// `systemd-tpm2` token names it, and that token binds it to nothing. That
/// means an empty PCR list, no PIN, no signed PCR policy (`tpm2_pubkey*`) and
/// no pcrlock policy (`tpm2_pcrlock*`). systemd writes an empty PCR list for
/// the last three too, so the list alone is not proof.
///
/// [`CHECK_SLOT_SH`] is the same rule for the first-boot unit.
pub fn is_temporary_slot(luks_json: &str, slot: &str) -> bool {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(luks_json) else {
        return false;
    };
    let Some(tokens) = value.get("tokens").and_then(|t| t.as_object()) else {
        return false;
    };
    let mut naming = tokens
        .values()
        .filter(|t| {
            t.get("type").and_then(|v| v.as_str()) == Some("systemd-tpm2")
                && t.get("keyslots") == Some(&serde_json::json!([slot]))
        })
        .peekable();
    naming.peek().is_some() && naming.all(is_unbound)
}

fn is_unbound(token: &serde_json::Value) -> bool {
    let is_off = |v: &serde_json::Value| {
        v.is_null()
            || v == &serde_json::json!(false)
            || v == &serde_json::json!("")
            || v == &serde_json::json!([])
    };
    token.get("tpm2-pcrs") == Some(&serde_json::json!([]))
        && token.as_object().is_some_and(|fields| {
            fields.iter().all(|(key, value)| {
                let key = key.replace('-', "_");
                let binds = ["tpm2_pin", "tpm2_pubkey", "tpm2_pcrlock"]
                    .iter()
                    .any(|family| key.starts_with(family));
                !binds || is_off(value)
            })
        })
}

/// [`is_temporary_slot`] for the first-boot unit, with only the tools that
/// every target has. A systemd-tpm2 token holds no nested object, so with the
/// white space gone each one is a `{...}` with no brace inside.
const CHECK_SLOT_SH: &str = r#"# 0: slot $2 of $1 is still the temporary one. 1: it is not. 2: cannot tell.
check_slot() {
    case $2 in '' | *[!0-9]*) return 1 ;; esac
    json=$(cryptsetup luksDump --dump-json-metadata "$1") && [ -n "$json" ] || return 2
    tokens=$(printf '%s' "$json" | tr -d '[:space:]' | grep -o '{[^{}]*}' \
        | grep -F '"type":"systemd-tpm2"' | grep -F "\"keyslots\":[\"$2\"]")
    [ -n "$tokens" ] || return 1
    if printf '%s\n' "$tokens" | grep -qvF '"tpm2-pcrs":[]'; then return 1; fi
    # Drop the fields that are off. A field that is left binds the slot.
    if printf '%s\n' "$tokens" \
        | sed -E 's/"tpm2[-_](pin|pubkey|pcrlock)[^"]*":(false|null|""|\[\])//g' \
        | grep -qE '"tpm2[-_](pin|pubkey|pcrlock)'; then return 1; fi
    return 0
}"#;

/// The one key slot that `after` has and `before` does not.
pub fn new_tpm2_keyslot(before: &str, after: &str) -> Option<String> {
    let before = tpm2_keyslots(before);
    let added: Vec<String> = tpm2_keyslots(after)
        .into_iter()
        .filter(|s| !before.contains(s))
        .collect();
    match added.as_slice() {
        [one] => Some(one.clone()),
        _ => None,
    }
}

/// The script the one-shot unit runs on the target.
pub fn render_script() -> String {
    format!(
        r#"#!/bin/sh
# bootc-migrate: replace the temporary TPM2 key slot that the migration added
# with one bound to PCR 7 as this boot chain measures it (#167 B4).
state=/etc/{BRIDGE_STATE_REL}
[ -f "$state" ] || exit 0
{CHECK_SLOT_SH}
left=$(mktemp)
while read -r uuid slot; do
    [ -n "$uuid" ] || continue
    dev=/dev/disk/by-uuid/$uuid
    check_slot "$dev" "$slot"
    case $? in
    0) ;;
    1)
        echo "bootc-migrate: key slot $slot on $dev is not the temporary TPM2 slot of the migration; no key slot changed" >&2
        continue
        ;;
    *)
        echo "bootc-migrate: cannot read the key slots of $dev; no key slot changed, and the next boot tries again" >&2
        echo "$uuid $slot" >> "$left"
        continue
        ;;
    esac
    if systemd-cryptenroll --unlock-tpm2-device=auto --tpm2-device=auto --tpm2-pcrs=7 "$dev" \
        && systemd-cryptenroll --wipe-slot="$slot" "$dev"; then
        echo "bootc-migrate: $dev unlocks with a TPM2 key slot bound to PCR 7; temporary slot $slot removed"
    else
        echo "bootc-migrate: could not replace the temporary TPM2 slot $slot on $dev; it stays, and the next boot tries again" >&2
        echo "$uuid $slot" >> "$left"
    fi
done < "$state"
if [ -s "$left" ]; then
    cat "$left" > "$state"
    rm -f "$left"
    exit 1
fi
rm -f "$left" "$state"
"#
    )
}

pub fn render_unit() -> String {
    format!(
        "[Unit]\n\
         Description=bootc-migrate: TPM2 disk unlock for the new boot chain\n\
         ConditionPathExists=/etc/{BRIDGE_STATE_REL}\n\
         After=cryptsetup.target local-fs.target\n\
         \n\
         [Service]\n\
         Type=oneshot\n\
         StandardOutput=journal+console\n\
         ExecStart=/bin/sh /etc/{BRIDGE_SCRIPT_REL}\n\
         \n\
         [Install]\n\
         WantedBy=multi-user.target\n"
    )
}

/// Write the state, the script and the enabled unit into `etc_dir`.
pub fn install(etc_dir: &Path, entries: &[(String, String)]) -> Result<()> {
    let dir = etc_dir.join("bootc-migrate");
    std::fs::create_dir_all(&dir)?;
    let state: String = entries
        .iter()
        .map(|(uuid, slot)| format!("{uuid} {slot}\n"))
        .collect();
    std::fs::write(etc_dir.join(BRIDGE_STATE_REL), state)?;
    let script = etc_dir.join(BRIDGE_SCRIPT_REL);
    std::fs::write(&script, render_script())?;
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o755))?;
    let units = etc_dir.join("systemd/system");
    let wants = units.join("multi-user.target.wants");
    std::fs::create_dir_all(&wants)?;
    std::fs::write(units.join(BRIDGE_UNIT), render_unit())?;
    let link = wants.join(BRIDGE_UNIT);
    if std::fs::symlink_metadata(&link).is_ok() {
        std::fs::remove_file(&link)?;
    }
    std::os::unix::fs::symlink(format!("../{BRIDGE_UNIT}"), &link)
        .with_context(|| format!("failed to enable {BRIDGE_UNIT}"))?;
    Ok(())
}

/// The LUKS metadata of `dev`, as [`is_temporary_slot`] reads it.
pub fn luks_json(dev: &str) -> Result<String> {
    let out = Command::new("cryptsetup")
        .args(["luksDump", "--dump-json-metadata", dev])
        .output()
        .with_context(|| format!("running cryptsetup luksDump {dev}"))?;
    if !out.status.success() {
        bail!("cryptsetup luksDump {dev} failed");
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

/// Add the temporary TPM2 slot on each device; the `(LUKS UUID, slot)` of
/// each.
fn add_temporary_slots(devices: &[String]) -> Result<Vec<(String, String)>> {
    let mut entries = Vec::new();
    for dev in devices {
        let uuid = Command::new("cryptsetup")
            .args(["luksUUID", dev])
            .output()
            .ok()
            .filter(|o| o.status.success())
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
            .ok_or_else(|| anyhow!("cannot read the LUKS UUID of {dev}"))?;
        let before = luks_json(dev)?;
        let status = Command::new("systemd-cryptenroll")
            .args([
                "--unlock-tpm2-device=auto",
                "--tpm2-device=auto",
                "--tpm2-pcrs=",
                dev,
            ])
            .status()
            .context("running systemd-cryptenroll")?;
        if !status.success() {
            bail!("systemd-cryptenroll could not add a temporary TPM2 slot on {dev}");
        }
        let slot = new_tpm2_keyslot(&before, &luks_json(dev)?)
            .ok_or_else(|| anyhow!("cannot find the new TPM2 slot on {dev}"))?;
        println!(
            "[tpm] {dev}: temporary TPM2 key slot {slot} for the first boot of the new system"
        );
        entries.push((uuid, slot));
    }
    Ok(entries)
}

/// Add the temporary slots and arm the unit in the staged `etc_dir`. On a
/// failure, nothing is armed: the first boot then asks for the passphrase,
/// as the readiness report warned it might.
pub fn bridge_and_stage(etc_dir: &Path, devices: &[String]) -> Result<usize> {
    let entries = add_temporary_slots(devices)?;
    install(etc_dir, &entries)?;
    Ok(entries.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    const BEFORE: &str = r#"{"keyslots":{"0":{},"1":{}},"tokens":{"0":{"type":"systemd-tpm2","keyslots":["1"],"tpm2-pcrs":[7]}}}"#;
    const AFTER: &str = r#"{"keyslots":{"0":{},"1":{},"2":{}},"tokens":{"0":{"type":"systemd-tpm2","keyslots":["1"],"tpm2-pcrs":[7]},"1":{"type":"systemd-tpm2","keyslots":["2"],"tpm2-pcrs":[]}}}"#;

    #[test]
    fn finds_the_added_tpm2_slot() {
        assert_eq!(tpm2_keyslots(BEFORE), BTreeSet::from(["1".to_string()]));
        assert_eq!(new_tpm2_keyslot(BEFORE, AFTER), Some("2".to_string()));
        assert_eq!(new_tpm2_keyslot(AFTER, AFTER), None);
        assert_eq!(
            new_tpm2_keyslot("not json", AFTER),
            None,
            "two new slots are ambiguous"
        );
    }

    #[test]
    fn the_unit_replaces_only_the_temporary_slot_and_retries_on_failure() {
        let script = render_script();
        assert!(script.contains("--tpm2-pcrs=7"));
        assert!(script.contains("--wipe-slot=\"$slot\""));
        assert!(
            !script.contains("--wipe-slot=tpm2"),
            "the source's slot stays"
        );
        assert!(
            script.contains("exit 1"),
            "a failure keeps the state for the next boot"
        );
        let unit = render_unit();
        assert!(unit.contains(&format!("ConditionPathExists=/etc/{BRIDGE_STATE_REL}")));
    }

    /// LUKS metadata with the source's PCR 7 slot 1, a passphrase in slot 0,
    /// and `token` naming slot 2. Laid out over several lines, as cryptsetup
    /// prints it.
    fn metadata(token: &str) -> String {
        format!(
            r#"{{
  "keyslots":{{ "0":{{"type":"luks2"}}, "1":{{"type":"luks2"}}, "2":{{"type":"luks2","kdf":{{"type":"pbkdf2"}}}} }},
  "tokens":{{
    "0":{{ "type":"systemd-tpm2", "keyslots":[ "1" ], "tpm2-pcrs":[ 7 ], "tpm2_pcrlock":false }},
    "1":{{ {token} }}
  }}
}}"#
        )
    }

    /// `(what, metadata, recorded slot, whether it is the temporary slot)`.
    fn slot_cases() -> Vec<(&'static str, String, &'static str, bool)> {
        let ours = r#""type":"systemd-tpm2", "keyslots":[ "2" ], "tpm2-pcrs":[ ]"#;
        let with = |extra: &str| metadata(&format!("{ours}, {extra}"));
        vec![
            ("temporary", metadata(ours), "2", true),
            (
                "policy fields that are off",
                with(r#""tpm2-pin":false, "tpm2_pcrlock":false, "tpm2_pubkey_pcrs":[ ]"#),
                "2",
                true,
            ),
            ("the source's PCR 7 slot", metadata(ours), "1", false),
            ("a passphrase", metadata(ours), "0", false),
            ("a slot that is gone", metadata(ours), "3", false),
            ("not a slot number", metadata(ours), "tpm2", false),
            ("a pattern", metadata(ours), ".", false),
            (
                "PCR 7 now in the recorded slot",
                metadata(r#""type":"systemd-tpm2", "keyslots":[ "2" ], "tpm2-pcrs":[ 7 ]"#),
                "2",
                false,
            ),
            (
                "a security key now in the recorded slot",
                metadata(r#""type":"systemd-fido2", "keyslots":[ "2" ], "tpm2-pcrs":[ ]"#),
                "2",
                false,
            ),
            ("PIN", with(r#""tpm2-pin":true"#), "2", false),
            ("key", with(r#""tpm2_pubkey":"cHVi""#), "2", false),
            ("key PCRs", with(r#""tpm2_pubkey_pcrs":[ 11 ]"#), "2", false),
            ("pcrlock", with(r#""tpm2_pcrlock":true"#), "2", false),
            (
                "pcrlock NV",
                with(r#""tpm2_pcrlock_nv":"cGl2""#),
                "2",
                false,
            ),
        ]
    }

    #[test]
    fn only_the_unbound_tpm2_slot_is_the_temporary_one() {
        for (what, json, slot, ours) in slot_cases() {
            assert_eq!(is_temporary_slot(&json, slot), ours, "{what}");
        }
        assert!(!is_temporary_slot("not json", "2"));
    }

    /// Run the unit's script against stub tools. `metadata` is what
    /// cryptsetup prints (`None`: it fails). Returns the systemd-cryptenroll
    /// calls and the record that is left.
    fn run_script(record: &str, metadata: Option<&str>) -> (String, Option<String>) {
        let dir = tempfile::tempdir().unwrap();
        let path = |name: &str| dir.path().join(name);
        let stub = |name: &str, body: String| {
            std::fs::write(path(name), format!("#!/bin/sh\n{body}\n")).unwrap();
            std::fs::set_permissions(path(name), std::fs::Permissions::from_mode(0o755)).unwrap();
        };
        std::fs::write(path("record"), record).unwrap();
        std::fs::write(path("calls"), "").unwrap();
        std::fs::write(path("json"), metadata.unwrap_or_default()).unwrap();
        stub(
            "cryptsetup",
            match metadata {
                Some(_) => format!("cat '{}'", path("json").display()),
                None => "exit 1".to_string(),
            },
        );
        stub(
            "systemd-cryptenroll",
            format!("echo \"$*\" >> '{}'", path("calls").display()),
        );
        let script = render_script().replace(
            &format!("/etc/{BRIDGE_STATE_REL}"),
            path("record").to_str().unwrap(),
        );
        let path_var = format!(
            "{}:{}",
            dir.path().display(),
            std::env::var("PATH").unwrap_or_default()
        );
        Command::new("/bin/sh")
            .args(["-c", &script])
            .env("PATH", path_var)
            .status()
            .unwrap();
        (
            std::fs::read_to_string(path("calls")).unwrap(),
            std::fs::read_to_string(path("record")).ok(),
        )
    }

    /// #504: a slot number alone is not proof. The disk's owner can have
    /// put another key in that slot since the migration.
    #[test]
    fn the_unit_wipes_only_the_slot_the_metadata_proves() {
        for (what, json, slot, ours) in slot_cases() {
            let (calls, record) = run_script(&format!("uuid-1 {slot}\n"), Some(&json));
            if ours {
                assert!(calls.contains("--tpm2-pcrs=7"), "{what}: {calls}");
                assert!(
                    calls.contains(&format!("--wipe-slot={slot} /dev/disk/by-uuid/uuid-1")),
                    "{what}: {calls}"
                );
            } else {
                assert_eq!(calls, "", "{what}: the disk stays as it is");
            }
            assert_eq!(record, None, "{what}: nothing is left to retry");
        }
    }

    #[test]
    fn the_unit_keeps_the_record_when_the_metadata_is_unreadable() {
        let (calls, record) = run_script("uuid-1 2\n", None);
        assert_eq!(calls, "");
        assert_eq!(record.as_deref(), Some("uuid-1 2\n"));
    }

    #[test]
    fn install_writes_state_script_and_enabled_unit() {
        let dir = tempfile::tempdir().unwrap();
        let etc = dir.path();
        install(etc, &[("uuid-1".into(), "2".into())]).unwrap();
        assert_eq!(
            std::fs::read_to_string(etc.join(BRIDGE_STATE_REL)).unwrap(),
            "uuid-1 2\n"
        );
        assert!(etc.join(BRIDGE_SCRIPT_REL).is_file());
        assert_eq!(
            std::fs::read_link(
                etc.join("systemd/system/multi-user.target.wants")
                    .join(BRIDGE_UNIT)
            )
            .unwrap(),
            Path::new(&format!("../{BRIDGE_UNIT}"))
        );
    }
}
