#!/usr/bin/env bash
# OCI metadata is a byte pin, not a signature or publisher trust assertion.

# Say why the bundle is rejected, once, where the check fails. On stderr,
# because callers capture stdout. Never [FAIL]: that ends the E2E run, and the
# caller may still use the network. Pass no text from the bundle's metadata.
wootc_bundle_reject() {
    printf '  [WARN] bundle rejected: %s\n' "$1" >&2
    return 1
}

wootc_bundle_json() {
    local file=$1 limit=$2
    [[ -f "$file" && ! -L "$file" && $(stat -c %s "$file") -le "$limit" ]] &&
        wootc-json-check "$limit" < "$file" && return 0
    wootc_bundle_reject "metadata file ${file##*/} is missing, too large or not strict JSON"
}

wootc_bundle_capture() {
    local limit=$1 output result
    shift
    output=$(mktemp) || return 1
    # Read at most bound+1 bytes; pipeline status and the extra byte expose
    # truncation. Do not limit the importer's own database file writes.
    if (set -o pipefail; "$@" | head -c "$((limit+1))" > "$output") &&
        [[ $(stat -c %s "$output") -le "$limit" ]]; then
        result=$(cat "$output")
        rm -f "$output"
        printf '%s' "$result"
    else
        rm -f "$output"
        return 1
    fi
}

wootc_bundle_blob() {
    local layout=$1 digest=$2 bytes=$3 path actual
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ && "$bytes" =~ ^[0-9]+$ ]] ||
        wootc_bundle_reject "metadata has a malformed blob digest or size" || return 1
    path="$layout/blobs/sha256/${digest#sha256:}"
    [[ -f "$path" && ! -L "$path" ]] ||
        wootc_bundle_reject "blob $digest is missing" || return 1
    [[ $(stat -c %s "$path") == "$bytes" ]] ||
        wootc_bundle_reject "blob $digest has the wrong size" || return 1
    actual=$(sha256sum "$path") ||
        wootc_bundle_reject "blob $digest could not be read" || return 1
    [[ ${actual%% *} == "${digest#sha256:}" ]] ||
        wootc_bundle_reject "blob $digest has the wrong digest"
}

wootc_bundle_walk() {
    local layout=$1 digest=$2 bytes=$3 depth=$4 expected_media=${5-} path media rows child child_bytes child_media
    [[ "$depth" -le 8 ]] ||
        wootc_bundle_reject "metadata nests too many manifests" || return 1
    WOOTC_BUNDLE_NODES=$((WOOTC_BUNDLE_NODES+1))
    [[ "$WOOTC_BUNDLE_NODES" -le 64 && "$bytes" -le 1048576 ]] ||
        wootc_bundle_reject "metadata has too many or too large manifests" || return 1
    wootc_bundle_blob "$layout" "$digest" "$bytes" || return 1
    path="$layout/blobs/sha256/${digest#sha256:}"
    wootc_bundle_json "$path" 1048576 || return 1
    jq -e '.schemaVersion == 2' "$path" >/dev/null ||
        wootc_bundle_reject "metadata has an unsupported manifest schema" || return 1
    # OCI makes the top-level mediaType optional. Only when the key is absent,
    # infer the type from the structure; both shapes or neither give no type.
    # The manifest itself stays as it is: its bytes are the signed digest.
    media=$(jq -r '
        if has("mediaType") then .mediaType // empty
        elif has("manifests") then
            if (.manifests | type) == "array" and (has("config") or has("layers") | not)
            then "application/vnd.oci.image.index.v1+json" else empty end
        elif (.config | type) == "object" and (.layers | type) == "array"
        then "application/vnd.oci.image.manifest.v1+json"
        else empty end' "$path") ||
        wootc_bundle_reject "manifest type could not be read" || return 1
    [[ -z "$expected_media" || "$expected_media" == "$media" ]] ||
        wootc_bundle_reject "manifest type differs from its parent descriptor" || return 1
    case "$media" in
        application/vnd.oci.image.index.v1+json|application/vnd.docker.distribution.manifest.list.v2+json)
            jq -e '(.manifests | type) == "array" and (.manifests | length) <= 64' "$path" >/dev/null ||
                wootc_bundle_reject "metadata has an invalid manifest list" || return 1
            rows=$(jq -r '.manifests[] | select((.platform.os == "linux" and .platform.architecture == "amd64" and (.platform.variant // "") == "") or (.platform == null and (.mediaType == "application/vnd.oci.image.index.v1+json" or .mediaType == "application/vnd.docker.distribution.manifest.list.v2+json"))) | [.digest,.size,.mediaType] | @tsv' "$path") ||
                wootc_bundle_reject "metadata has an invalid manifest list" || return 1
            [[ -n "$rows" ]] ||
                wootc_bundle_reject "no linux/amd64 manifest in the image index" || return 1
            while IFS=$'\t' read -r child child_bytes child_media; do
                [[ "$child_bytes" =~ ^[0-9]+$ ]] ||
                    wootc_bundle_reject "metadata has a malformed manifest size" || return 1
                wootc_bundle_walk "$layout" "$child" "$child_bytes" "$((depth+1))" "$child_media" || return 1
            done <<< "$rows"
            ;;
        application/vnd.oci.image.manifest.v1+json|application/vnd.docker.distribution.manifest.v2+json)
            printf '%s\n' "$digest" ;;
        *) wootc_bundle_reject "manifest type is unsupported or ambiguous" ;;
    esac
}

wootc_bundle_validate() {
    local bundle=$1 selected=$2 layout="$1/oci" digest descriptor bytes manifest kind config layer source_digest source_path leaves
    for kind in "$bundle" "$layout" "$layout/blobs" "$layout/blobs/sha256"; do
        [[ -d "$kind" && ! -L "$kind" ]] ||
            wootc_bundle_reject "folder ${kind##*/} is missing" || return 1
    done
    for kind in bundle.json oci/index.json oci/oci-layout; do
        [[ -f "$bundle/$kind" && ! -L "$bundle/$kind" && $(stat -c %s "$bundle/$kind") -le 65536 ]] ||
            wootc_bundle_reject "metadata file ${kind##*/} is missing or too large" || return 1
    done
    wootc_bundle_json "$bundle/bundle.json" 65536 || return 1
    wootc_bundle_json "$layout/index.json" 65536 || return 1
    wootc_bundle_json "$layout/oci-layout" 65536 || return 1
    jq -e --arg selected "$selected" '.image == $selected and (.digest | test("^sha256:[0-9a-f]{64}$"))' "$bundle/bundle.json" >/dev/null ||
        wootc_bundle_reject "metadata names another image or no digest" || return 1
    jq -e '.imageLayoutVersion == "1.0.0"' "$layout/oci-layout" >/dev/null ||
        wootc_bundle_reject "metadata has an unsupported layout version" || return 1
    digest=$(jq -r '.digest' "$bundle/bundle.json") &&
        source_digest=$(jq -r '.sourceDigest // .digest' "$bundle/bundle.json") &&
        [[ "$source_digest" =~ ^sha256:[0-9a-f]{64}$ ]] ||
        wootc_bundle_reject "metadata has a malformed source digest" || return 1
    if [[ "$selected" == *@* ]]; then
        [[ ${selected##*@} == "$source_digest" ]] ||
            wootc_bundle_reject "identity mismatch: the selected digest is not the bundle's" || return 1
    fi
    source_path="$layout/blobs/sha256/${source_digest#sha256:}"
    [[ -f "$source_path" && ! -L "$source_path" ]] ||
        wootc_bundle_reject "blob $source_digest is missing" || return 1
    WOOTC_BUNDLE_NODES=0
    leaves=$(wootc_bundle_walk "$layout" "$source_digest" "$(stat -c %s "$source_path")" 0) || return 1
    [[ "$leaves" == "$digest" ]] ||
        wootc_bundle_reject "identity mismatch: the source does not lead to exactly the bundle's manifest" || return 1
    jq -e --arg digest "$digest" '.schemaVersion == 2 and (.manifests | length) == 1 and .manifests[0].digest == $digest and (.manifests[0].size | type) == "number" and .manifests[0].size >= 0 and (.manifests[0].size | floor) == .manifests[0].size' "$layout/index.json" >/dev/null ||
        wootc_bundle_reject "metadata file index.json does not name exactly the bundle's manifest" || return 1
    bytes=$(jq -r '.manifests[0].size' "$layout/index.json") && [[ "$bytes" -le 1048576 ]] ||
        wootc_bundle_reject "metadata has a too large manifest" || return 1
    wootc_bundle_blob "$layout" "$digest" "$bytes" || return 1
    manifest="$layout/blobs/sha256/${digest#sha256:}"
    wootc_bundle_json "$manifest" 1048576 || return 1
    jq -e '.schemaVersion == 2 and (.config.digest | type) == "string" and (.layers | type) == "array" and (.layers | length) <= 1024 and (.manifests == null) and .config.size <= 16777216 and ([.config] + .layers | all(.size >= 0 and .size <= 34359738368 and (.size | floor) == .size))' "$manifest" >/dev/null ||
        wootc_bundle_reject "metadata has an invalid image manifest" || return 1
    descriptor=$(jq -r '[.config] + .layers | .[] | [.digest, .size] | @tsv' "$manifest") ||
        wootc_bundle_reject "metadata has an invalid image manifest" || return 1
    while IFS=$'\t' read -r layer bytes; do
        wootc_bundle_blob "$layout" "$layer" "$bytes" || return 1
    done <<< "$descriptor"
    config=$(jq -r '.config.digest' "$manifest") ||
        wootc_bundle_reject "metadata has an invalid image manifest" || return 1
    wootc_bundle_json "$layout/blobs/sha256/${config#sha256:}" 16777216 || return 1
    jq -e '.os == "linux" and .architecture == "amd64"' "$layout/blobs/sha256/${config#sha256:}" >/dev/null ||
        wootc_bundle_reject "the image is not for linux/amd64" || return 1
    printf '%s\t%s\n' "$digest" "$config"
}

wootc_bundle_ingest() {
    local bundle=$1 selected=$2 identity again digest config imported inspected
    identity=$(wootc_bundle_validate "$bundle" "$selected") || return 1
    IFS=$'\t' read -r digest config <<< "$identity"
    imported=$(wootc_bundle_capture 4096 timeout 1800 podman pull -q "oci:$bundle/oci") &&
        [[ "$imported" =~ ^(sha256:)?[0-9a-f]{64}$ ]] ||
        wootc_bundle_reject "podman import failed" || return 1
    inspected=$(wootc_bundle_capture 1048576 timeout 60 podman image inspect "$imported") &&
        printf '%s' "$inspected" | wootc-json-check 1048576 ||
        wootc_bundle_reject "podman import could not be read back" || return 1
    jq -e --arg digest "$digest" --arg config "$config" 'length == 1 and .[0].Digest == $digest and (.[0].Id | sub("^sha256:"; "")) == ($config | sub("^sha256:"; ""))' <<< "$inspected" >/dev/null ||
        wootc_bundle_reject "identity mismatch: podman imported another image" || return 1
    again=$(wootc_bundle_validate "$bundle" "$selected") || return 1
    [[ "$again" == "$identity" ]] ||
        wootc_bundle_reject "identity mismatch: the bundle changed during the import" || return 1
    # After tag publication is attempted, local reference identity is unknown
    # until its successful exact readback. The caller must stop on status2.
    timeout 60 podman tag "$imported" "$selected" || return 2
    inspected=$(wootc_bundle_capture 1048576 timeout 60 podman image inspect "$selected") || return 2
    printf '%s' "$inspected" | wootc-json-check 1048576 || return 2
    jq -e --arg digest "$digest" --arg config "$config" 'length == 1 and .[0].Digest == $digest and (.[0].Id | sub("^sha256:"; "")) == ($config | sub("^sha256:"; ""))' <<< "$inspected" >/dev/null || return 2
    # What this boot verified, for wootc_record_installed_digest.
    # shellcheck disable=SC2034  # deploy.sh reads them.
    WOOTC_BUNDLE_DIGEST=$digest WOOTC_BUNDLE_CONFIG=$config
}

# A composefs install re-exports the image from containers-storage, which can
# rewrite the manifest: bootc then reports another digest than the bundle's.
# Record the pair only when the manifest that the deployment names, read from
# its own bytes, has the verified bundle's config digest. The config holds the
# ordered diff_ids, so equal config digests mean equal content. Anything that
# cannot be proven records nothing, and Windows then sees the mismatch.
# The caller's `log` prints the lines. Always returns 0.
wootc_record_installed_digest() {
    local sysroot=$1 deploy=$2 source_digest=$3 config=$4
    local record="$2/etc/wootc/verified-image-digest" installed candidates candidate actual searched=0
    # An image must not supply its own record.
    rm -f "$record"
    [[ "$source_digest" =~ ^sha256:[0-9a-f]{64}$ && "$config" =~ ^sha256:[0-9a-f]{64}$ ]] || return 0
    installed=$(sed -n 's/^manifest_digest[[:space:]]*=[[:space:]]*//p' "$deploy/${deploy##*/}.origin" 2>/dev/null) || installed=""
    if [[ ! "$installed" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        log "  [WARN] image digest: bundle ${source_digest}; the deployment names no composefs manifest, content not compared"
        return 0
    fi
    # composefs keeps a manifest's exact bytes as one object file. Only an
    # object that names the config can be a manifest with the same content.
    # find exits 1 when a grep batch has no match. That is normal, so it must
    # not reach the caller's ERR trap, as it would from a process substitution.
    candidates=$(timeout 900 find "$sysroot/composefs/objects" -type f -size -1048577c \
        -exec grep -lF -- "$config" {} + 2>/dev/null) || searched=$?
    [[ "$searched" != 124 ]] ||
        log "  [WARN] image digest: the search of the composefs store ran out of time"
    while IFS= read -r candidate; do
        [[ -n "$candidate" ]] || continue
        actual=$(sha256sum "$candidate") || continue
        [[ "sha256:${actual%% *}" == "$installed" ]] || continue
        wootc-json-check 1048576 < "$candidate" || continue
        jq -e --arg config "$config" '.config.digest == $config' "$candidate" >/dev/null || continue
        printf '%s %s\n' "$source_digest" "$installed" > "$record" || return 0
        log "  [PASS] image digest: bundle ${source_digest}, installed ${installed}; content matches (same config ${config})"
        return 0
    done <<< "$candidates"
    log "  [WARN] image digest: bundle ${source_digest}, installed ${installed}; content match NOT proven (config ${config})"
}
