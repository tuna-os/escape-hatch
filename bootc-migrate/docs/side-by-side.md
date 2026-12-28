# Move beside the old system (package host to composefs)

Status: design. Nothing here is implemented or proven.

## Why

The in-place route cannot move a package host such as postmarketOS on a
ThinkPad X13s to a composefs image:

- `bootc install to-existing-root` wipes the ESP and then fails when the ESP is
  mounted at `/boot` (seen in an x86_64 VM).
- A composefs repository on ext4 needs fs-verity. The X13s postmarketOS kernel
  has no `CONFIG_FS_VERITY`, so the feature must not be enabled on its root.
- A 487 MiB ESP cannot hold the old system and two composefs deployments.

## The move

1. **Check** (old system, read only): disk layout, free space, power, target
   architecture and devicetree.
2. **Prepare** (old system): fetch the target image. Add a setup environment
   and a start-once boot entry. Cancel removes them.
3. **Set up** (setup environment, from RAM and the target's kernel): unlock the
   root, shrink the filesystem, the LUKS mapping and the partition, then add a
   boot partition and a new encrypted root. Install the image there with
   `bootc install to-filesystem`. Copy accounts, `/home` and settings.
4. **Switch**: start the new system once. It becomes the default only after it
   reports a good start.
5. **Finish**, on a separate confirmation: remove the old partitions and add
   their space to the new filesystem.

The old system stays complete until step 5. Its root becomes smaller.

## Open questions, to answer with the prototype

- A second ESP or an XBOOTLDR partition, and what `bootc` supports.
- How the setup environment gets the passphrase, keyboard and display on a
  devicetree machine.
- How each new boot entry gets its `devicetree` line, also after an update.
- How the shrink survives a power loss at each step.
- How step 5 adds space that lies before the new root (for example
  `btrfs device add`).
