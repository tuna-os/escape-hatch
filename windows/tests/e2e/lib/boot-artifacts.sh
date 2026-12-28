# shellcheck shell=bash
# boot-artifacts.sh — build the boot artifacts a run stages in wootc-files/,
# and write, sign and verify their manifest. No work on source.
#
# Sourced by run-e2e.sh and by build-boot-artifacts.sh, which builds and signs
# them in a job of its own. The caller sets SCRIPT_DIR (tests/e2e) and
# REPO_ROOT, and defines step, info, pass, warn and fail.

# A registry blob copy can die mid-transfer for reasons that have nothing to do
# with this checkout: run 31078332031's bluefin-dakota cell lost the quay.io CDN
# three seconds in (`writing blob ... happened during read: unexpected EOF`
# fetching quay.io/fedora/fedora:45) and burned the whole cell before a single
# VM booted. podman does not retry a broken blob stream, so retry the build here.
# The retry is gated on the output actually naming a transport failure, so a real
# Containerfile or dracut error still fails on the first attempt instead of being
# repeated three times over five minutes.
WOOTC_BUILD_TRANSIENT_RE='unexpected EOF|happened during read|TLS handshake timeout|i/o timeout|connection reset by peer|no such host|[Tt]emporary failure in name resolution|net/http: request canceled|dial tcp|unexpected HTTP status: 5[0-9][0-9]|Bad Gateway|Service Unavailable|Gateway Time|Internal Server Error|toomanyrequests|Too Many Requests|unable to retrieve auth token'

# podman_build_retry <tag> <podman build args...>
podman_build_retry() {
    local tag="$1"; shift
    local log attempt rc
    log="${TMPDIR:-/tmp}/wootc-build-${tag}.$$.log"
    for attempt in 1 2 3; do
        rc=0
        podman build -t "$tag" "$@" 2>&1 | tee "$log" || rc=$?
        if [ "$rc" -eq 0 ]; then
            rm -f "$log"
            return 0
        fi
        if ! grep -qE "$WOOTC_BUILD_TRANSIENT_RE" "$log"; then
            warn "$tag build failed with no registry/transport error in its output; not retrying"
            break
        fi
        if [ "$attempt" -eq 3 ]; then
            warn "$tag build still hitting registry/transport errors after 3 attempts"
            break
        fi
        warn "$tag build hit a registry/transport error (attempt $attempt/3); retrying in $((attempt * 10))s"
        sleep $((attempt * 10))
    done
    rm -f "$log"
    return 1
}

# fetch_verified URL SHA256 FILE — download to FILE only if the bytes match.
# Bounded, so that a slow mirror cannot hang the run.
fetch_verified() {
    local tmp="$3.tmp.$$"
    if curl --fail --location --connect-timeout 30 --max-time 600 \
        --retry 5 --retry-delay 10 --retry-all-errors \
        --output "$tmp" "$1" && echo "$2  $tmp" | sha256sum -c - >&2; then
        mv -f "$tmp" "$3"
        return 0
    fi
    rm -f "$tmp"
    return 1
}

build_boot_artifacts() {
    step "Building deployer initramfs..."
    cd "$REPO_ROOT" || exit 1

    # Serialize concurrent-instance builds (run-matrix --jobs): same checkout
    # → identical artifacts; the waiting slot then rebuilds from a hot podman
    # cache in seconds instead of racing a duplicate multi-minute build.
    exec 8>"$SCRIPT_DIR/.build.lock"
    flock 8

    podman_build_retry wootc-deployer -f payload/deployer/Containerfile . || {
        fail "Deployer build failed"
        exit 1
    }

    mkdir -p "$SCRIPT_DIR/wootc-files"
    printf '\xEF\xBB\xBF' > "$SCRIPT_DIR/wootc-files/setup-wootc.ps1"
    sed 's/$/\r/' "$SCRIPT_DIR/setup-wootc.ps1" >> "$SCRIPT_DIR/wootc-files/setup-wootc.ps1"
    # The image keeps its generated artifacts under /out. Do not bind-mount
    # wootc-files there: that hides the image's /out and leaves the host with
    # no deployer kernel or initramfs. Stream each artifact out first and
    # rename it only after podman succeeds so a failed extraction cannot leave
    # a plausible-looking partial payload for the OEM handoff.
    # The small startup stage (ADR 0007), from the same build, only when asked.
    local artifacts=(deployer-vmlinuz deployer-initramfs.img)
    [ "${WOOTC_E2E_STAGE1:-0}" != 1 ] || artifacts+=(stage1-initramfs.img)
    for artifact in "${artifacts[@]}"; do
        output="$SCRIPT_DIR/wootc-files/$artifact"
        tmp_output="$output.tmp.$$"
        if ! podman run --rm --entrypoint /bin/cat wootc-deployer \
            "/out/$artifact" > "$tmp_output"; then
            rm -f "$tmp_output"
            fail "Deployer extraction failed: $artifact"
            exit 1
        fi
        mv -f "$tmp_output" "$output"
    done

    podman_build_retry wootc-wubildr -f payload/wubildr/Containerfile . || {
        info "wubildr EFI build failed (non-fatal — using signed shim chain instead)"
    }
    if podman image exists wootc-wubildr 2>/dev/null; then
        podman run --rm --entrypoint /bin/cat wootc-wubildr /out/wubildr.efi \
            > "$SCRIPT_DIR/wootc-files/wubildr.efi" 2>/dev/null || true
    fi

    for f in deployer-vmlinuz deployer-initramfs.img; do
        if [ ! -f "$SCRIPT_DIR/wootc-files/$f" ]; then
            fail "Deployer output missing: wootc-files/$f"
            exit 1
        fi
    done

    mkdir -p "$SCRIPT_DIR/wootc-files/grub"
    # Stage the same GRUB configs embedded in the production installer. Keeping
    # E2E on this path prevents the boot contract from acquiring a test-only
    # copy that can drift from the application binary.
    cp "$REPO_ROOT/app/grub/"*.cfg "$SCRIPT_DIR/wootc-files/grub/" 2>/dev/null || true

    # Extract signed shim + GRUB from a Fedora container. These are
    # Microsoft/Fedora-signed and form the Secure Boot chain:
    #   firmware → shimx64.efi → grubx64.efi → grub.cfg
    # setup-wootc.ps1 copies them to the ESP via the Samba share.
    if [ ! -f "$SCRIPT_DIR/wootc-files/shimx64.efi" ] || \
       [ ! -f "$SCRIPT_DIR/wootc-files/grubx64.efi" ] || \
       [ ! -f "$SCRIPT_DIR/wootc-files/mmx64.efi" ]; then
        info "Extracting signed shim + GRUB from Fedora container..."
        # Keep the stopped container until after podman cp. With `--rm`, the
        # previous `podman wait` deleted it before either signed EFI binary
        # could be extracted.
        # The SAME pinned, dual-signed shim the release stages (#322). A
        # harness that proves a 2011-only chain while the release ships a
        # dual-signed one is testing a different product; keep this NVR in
        # step with .github/workflows/windows-release.yml.
        SHIM_NVR="shim-x64-16.1-7.x86_64"
        SHIM_SHA256="0a119f3488e5da27ca55c1864ee8e131afa5ecf27689385ba09b805eb00dd608"
        SHIM_RPM="https://kojipkgs.fedoraproject.org/packages/shim/16.1/7/x86_64/${SHIM_NVR}.rpm"
        # dnf checks no signature on a package it gets by URL: check the bytes
        # here, then install the local file.
        _shim_dir=$(mktemp -d)
        if ! fetch_verified "$SHIM_RPM" "$SHIM_SHA256" "$_shim_dir/shim.rpm"; then
            rm -rf "$_shim_dir"
            fail "Shim package unavailable or not the pinned bytes: $SHIM_RPM"
            exit 1
        fi
        CID=$(podman create quay.io/fedora/fedora:44 \
            bash -c "dnf install -y -q /tmp/shim.rpm grub2-efi-x64 2>/dev/null && \
              for f in shimx64.efi mmx64.efi; do \
                cp /usr/lib/efi/shim/*/EFI/fedora/\$f /tmp/ 2>/dev/null || \
                cp /boot/efi/EFI/fedora/\$f /tmp/; done && \
              cp /boot/efi/EFI/fedora/grubx64.efi /tmp/ && echo DONE")
        if ! podman cp "$_shim_dir/shim.rpm" "$CID:/tmp/shim.rpm"; then
            rm -rf "$_shim_dir"
            podman rm "$CID" >/dev/null 2>&1 || true
            fail "Could not copy the shim package into the Fedora container"
            exit 1
        fi
        rm -rf "$_shim_dir"
        # The dnf install fetches from the Fedora mirrors. One
        # transient fetch failure ended nightly 49479596684 before the
        # install, so retry the whole container a few times.
        for _attempt in 1 2 3; do
            podman start -a "$CID" 2>&1 | grep -q DONE && break
            warn "Fetch of signed shim + GRUB failed (attempt $_attempt of 3); retrying in 20s"
            sleep 20
        done
        podman cp "$CID:/tmp/shimx64.efi" "${SCRIPT_DIR}/wootc-files/shimx64.efi" 2>/dev/null || true
        podman cp "$CID:/tmp/grubx64.efi" "${SCRIPT_DIR}/wootc-files/grubx64.efi" 2>/dev/null || true
        # MokManager: shim launches it for the MOK enrollment custom-kernel
        # images queue (#248); same signed package as shim itself.
        podman cp "$CID:/tmp/mmx64.efi" "${SCRIPT_DIR}/wootc-files/mmx64.efi" 2>/dev/null || true
        podman rm "$CID" >/dev/null 2>&1 || true
        if [ -s "$SCRIPT_DIR/wootc-files/shimx64.efi" ]; then
            info "shimx64.efi: $(du -sh "$SCRIPT_DIR/wootc-files/shimx64.efi" | cut -f1)"
        fi
        if [ -s "$SCRIPT_DIR/wootc-files/grubx64.efi" ]; then
            info "grubx64.efi: $(du -sh "$SCRIPT_DIR/wootc-files/grubx64.efi" | cut -f1)"
        fi
    else
        info "Signed shim + GRUB already cached in wootc-files/"
    fi

    # Fail if signed EFI chain is missing — Secure Boot needs it.
    [ -s "$SCRIPT_DIR/wootc-files/shimx64.efi" ] || {
        fail "Missing wootc-files/shimx64.efi (signed Fedora shim required for Secure Boot)"
        exit 1
    }
    [ -s "$SCRIPT_DIR/wootc-files/grubx64.efi" ] || {
        fail "Missing wootc-files/grubx64.efi (signed Fedora GRUB required for Secure Boot)"
        exit 1
    }

    pass "Deployer built: $(du -sh "$SCRIPT_DIR/wootc-files/deployer-vmlinuz" | cut -f1) kernel, $(du -sh "$SCRIPT_DIR/wootc-files/deployer-initramfs.img" | cut -f1) initramfs"
    cd "$SCRIPT_DIR" || exit 1
    flock -u 8
}

# Manifest for the app's fail-closed artifact verification (#53/#194): the
# GUI/headless installer refuses boot artifacts it cannot check against a
# SHA256SUMS. E2E stages the artifacts itself, so it stages their manifest
# beside them (the app prefers a pre-staged install\SHA256SUMS over the
# release fetch — the offline-bundle contract). Without this, every
# GUI-driven cell died at 'SHA256SUMS manifest unavailable: HTTP 404'
# the moment #194 landed (run 32549251225).
write_boot_manifest() {
    (
        cd "$SCRIPT_DIR/wootc-files" || exit 1
        : > SHA256SUMS
        for f in deployer-vmlinuz deployer-initramfs.img shimx64.efi grubx64.efi mmx64.efi wubildr.efi; do
            [ ! -f "$f" ] || sha256sum "$f" >> SHA256SUMS
        done
    )
    [ -s "$SCRIPT_DIR/wootc-files/SHA256SUMS" ] || {
        fail "wootc-files/SHA256SUMS is empty — no boot artifacts to checksum"
        exit 1
    }
}

# sign_boot_manifest SEED
sign_boot_manifest() {
    (cd "$REPO_ROOT/app" && go run ./tools/signmanifest sign "$1" \
        "$SCRIPT_DIR/wootc-files/SHA256SUMS" "$SCRIPT_DIR/wootc-files/SHA256SUMS.sig")
}

# verify_boot_manifest PUBLIC_HEX
verify_boot_manifest() {
    (cd "$REPO_ROOT/app" && go run ./tools/signmanifest verify "$1" \
        "$SCRIPT_DIR/wootc-files/SHA256SUMS" "$SCRIPT_DIR/wootc-files/SHA256SUMS.sig")
}
