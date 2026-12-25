#!/bin/bash
# module-setup.sh of the dracut module wootc-stage1: the small startup
# initramfs of ADR 0007 (docs/adr/0007-small-esp-first-stage.md). Only test runs
# boot it (run 51799757566 did). It holds the storage drivers that find the Windows volume, ntfs3,
# keyboard drivers for the restart offer, the stage's tools, and its /init
# (stage1-init.sh; init.sh in the module).

# Only when asked for by name. The deployer's --no-hostonly build would
# otherwise include every module whose check passes.
check() {
    return 255
}

depends() {
    echo "udev-rules"
    return 0
}

installkernel() {
    # hostonly='': one image for every PC, not for the build machine.
    # SATA/IDE and eMMC/SD by directory; the rest by name, so that the large
    # SCSI and fabric driver trees stay out.
    hostonly='' instmods \
        ntfs3 nls_utf8 \
        =drivers/ata =drivers/mmc \
        nvme vmd sd_mod \
        megaraid_sas mpt3sas mptspi mptsas smartpqi aacraid \
        hv_vmbus hv_storvsc vmw_pvscsi virtio_pci virtio_blk virtio_scsi \
        xhci_pci ehci_pci usb_storage uas \
        usbhid hid-generic hid-logitech-dj i8042 atkbd \
        hyperv-keyboard hid-hyperv virtio_input
}

install() {
    inst_multiple \
        bash sh mount umount modprobe udevadm blkid \
        cat stat mkdir cp rm sha256sum \
        cpio zstd gzip xz lz4 dd switch_root \
        od sleep /usr/lib/systemd/systemd-udevd
    # An image initrd can start with an uncompressed microcode cpio; this finds
    # the compressed archive behind it. dracut defines dracutbasedir.
    # shellcheck disable=SC2154
    inst "$dracutbasedir/skipcpio"
    # In place of the /init of the base module, which runs before this one.
    # dracut defines moddir and initdir.
    # shellcheck disable=SC2154
    rm -f "$initdir/init"
    # shellcheck disable=SC2154
    inst_simple "$moddir/init.sh" /init
    chmod 0755 "$initdir/init"
}
