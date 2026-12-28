#!/usr/bin/env bats
# shellcheck disable=SC2034  # the recipe block eval'd from deploy.sh reads these
# deployer-recipe-source.bats — which source the deployer's recipe gives
# fisherman (#212). First boot compares the booted digest with the checked
# bundle's. For composefs, fisherman exports a containers-storage image to a new
# OCI layout, which can change the manifest digest, so an unchanged bundle image
# must be installed from the checked layout itself (run 51625765678).

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    IMAGE=ghcr.io/hanthor/bst-template-test:latest
    SOURCE_IMAGE="$IMAGE"
}

# render — run deploy.sh's own recipe-writing block and leave the recipe in
# $BATS_TEST_TMPDIR/recipe.json.
render() {
    LOOP_DEV=/dev/loop0 FILESYSTEM=xfs COMPOSEFS="${COMPOSEFS:-1}" GENERIC_IMAGE=0 BOOTLOADER=systemd
    HOSTNAME=tunaos LUKS_JSON='"encryption": {"type":"none"}'
    SETTINGS_JSON='' USER_JSON='' BUNDLE_JSON=''
    BUNDLE_OCI=/mnt/ntfs/wootc/bundle/oci
    eval "$(sed -n '/^RECIPE_IMAGE="\$IMAGE"$/,/^EOF$/p' "$DEPLOY" |
        sed "s|^RECIPE=.*|RECIPE=\"$BATS_TEST_TMPDIR/recipe.json\"|")"
}

recipe() { jq -r "$1" "$BATS_TEST_TMPDIR/recipe.json"; }

@test "an unchanged bundle image is installed from the checked layout and tracks the selected image" {
    WOOTC_OFFLINE=1
    render
    [ "$(recipe .image)" = oci:/mnt/ntfs/wootc/bundle/oci ]
    [ "$(recipe .targetImgref)" = "$IMAGE" ]
}

@test "a derived image keeps the recipe that names it" {
    WOOTC_OFFLINE=1 IMAGE=localhost/wootc-ntfs-injected:latest
    render
    [ "$(recipe .image)" = localhost/wootc-ntfs-injected:latest ]
    [ "$(recipe 'has("targetImgref")')" = false ]
}

@test "without an ingested bundle the recipe names the selected image" {
    WOOTC_OFFLINE=0
    render
    [ "$(recipe .image)" = "$IMAGE" ]
    [ "$(recipe 'has("targetImgref")')" = false ]
}

# fisherman does not re-export for ostree. An oci: source there would make it
# import a second copy of the image into redirected storage.
@test "an ostree install keeps the recipe that names the selected image" {
    WOOTC_OFFLINE=1 COMPOSEFS=0
    render
    [ "$(recipe .composeFsBackend)" = false ]
    [ "$(recipe .image)" = "$IMAGE" ]
    [ "$(recipe 'has("targetImgref")')" = false ]
}
