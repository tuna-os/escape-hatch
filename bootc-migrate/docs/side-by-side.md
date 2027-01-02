# Move beside the old system (package host to composefs)

Status: design. Only the [VM prototype](testing.md#side-by-side-prototype-e2e_modeside-by-side-prototype-889)
and the check (`bootc-rebase side-by-side-check`) exist, and a resume planner
for step 3 and its readers that nothing calls yet. The check is not run on an X13s. Moving, the
way back and the app are not built.

## Why

The in-place route cannot move a package host such as postmarketOS on a
ThinkPad X13s to a composefs image:

- `bootc install to-existing-root` wipes the ESP and then fails when the ESP is
  mounted at `/boot` (seen in an x86_64 VM).
- A composefs repository on ext4 needs fs-verity. The X13s postmarketOS kernel
  lacks it, so the feature must not be enabled on its root.
- A 487 MiB ESP cannot hold the old system and two composefs deployments.

## The move

1. **Check** (old system, read only): disk layout, free space, power,
   architecture and devicetree.
2. **Prepare** (old system): fetch the target image. Add a setup environment
   and a start-once boot entry. Cancel removes them.
3. **Set up** (setup environment, from RAM): unlock the root, shrink the
   filesystem, the LUKS mapping and the partition, then add a boot partition and
   a new encrypted root. Install the image there with
   `bootc install to-filesystem`. Copy accounts, `/home` and settings.
4. **Switch**: start the new system once. Make it the default only after a good
   start.
5. **Finish**, on a separate confirmation: remove the old partitions and grow
   the new filesystem.

The old system stays complete until step 5. Its root becomes smaller.

## What the check accepts

UEFI, GPT and ext4 on LUKS2 on a plain partition, without LVM, on x86_64 or
aarch64. It needs mains power or 50% battery, and a shrink that frees 8704 MiB.
A charger on USB or wireless counts as mains power. It refuses a fact that it
cannot read.

The smallest filesystem size is an estimate: the used space, or the share of the
root that the used inodes need, whichever is larger. It is not compared with
`resize2fs` yet, so step 3 must ask `resize2fs -P` before it shrinks.

## Resume after a stop in step 3

`side_by_side_resume` in `bootc-migrate-core` takes the plan saved before the
first change and what is on the computer now. It gives the next action, "done"
or a refusal: shrink the filesystem, the LUKS mapping and the partition, add
the new ESP, add the new root, install. It resizes a reopened mapping again, and
an install that is not recorded as complete starts again at the format of the
two new partitions.

The saved plan holds the size of the LUKS mapping before the move, and so the
length of the LUKS header, which must be 16 MiB at most. At every stop the open
mapping must hold the filesystem, and either have the planned size or fill its
partition after that header. `resize2fs` can leave the filesystem a little
smaller than asked, so up to 16 MiB under the planned size counts as shrunk.
The plan
also says where the two new partitions start, on 1 MiB boundaries.

The plan also holds the GUIDs of the partitions the disk had before the move.
A partition that is neither one of them nor one of the two new ones is
refused. GUIDs are compared without regard to case.

`side_by_side_observe` reads the state that the planner takes, with read-only
commands only: `sfdisk --json`, `dumpe2fs -h`, `e2fsck -f -n` and
`blockdev --getsz`. `read_plan` makes the plan on an untouched disk, and takes
the smallest size from `resize2fs -P` times the block size, not from the
check's estimate. A fact that cannot be read or parsed is unread, never a
default: a missing tool, unexpected output, a failed command, a mounted
filesystem for `e2fsck`, a partition table without a sector size, or an install
record that cannot be looked up. The planner works in 512-byte sectors, so the
readers convert from the table's sector size. `read_plan` refuses if anything
is unread, the filesystem is not clean, or the disk is not the untouched one.

It is unit-tested on made-up states, and the readers on sample tool output
only: they are **not run against a real disk**. It covers a stop **between**
actions only. A power loss inside `resize2fs` or a partition table write is
**unproven**.

`side_by_side_apply` is the executor of step 3. `save_plan` writes the plan as
JSON: atomically, privately and never over a plan that is saved already.
`load_plan` refuses a file that is too large, not JSON, or not a valid plan.
`run` then loops: it observes the disk, asks `next_step`, does that one action
and observes again, until the planner says done. It stops at once when the
planner refuses, when a command fails, and when the disk asks for an action that
already ran in this call (an action never runs twice). Commands, the LUKS
passphrase and the install go through an `Executor` trait built on `Host`, so
tests need no root and no disk. `Live` runs the real commands.

| Action | Commands |
|---|---|
| `ShrinkFilesystem` | `e2fsck -f -y` (exit 0 or 1), `resize2fs <mapping> <fs_mib>M` |
| `ShrinkMapping` | `cryptsetup resize --key-file - --size <sectors> <name>`, passphrase on stdin |
| `ShrinkPartition` | number from `sfdisk --json`, `cryptsetup close` if the mapping is open, `sfdisk --no-reread -N <num> <disk>`, `partx -u`, `udevadm settle`, `cryptsetup open --key-file -` again (also when the write failed) |
| `AddEsp`, `AddRoot` | `sfdisk --no-reread --append <disk>` with `start=`, `size=`, `uuid=`, `type=` (ESP, or Linux filesystem data for the root), then `partx -u`, `udevadm settle` |
| `Install` | `Executor::install`. `Live` runs it only with an `InstallConfig` (`Live::with_install`) and refuses without one. It reads `sfdisk --json` for the new nodes and the old ESPs and refuses before any change on a missing node, a bad config, no passphrase or an existing `/dev/mapper/<new_mapper>`. Then `cryptsetup luksFormat --type luks2` and `open` (passphrase on stdin), `luksUUID`, `mkfs.btrfs`, `mkfs.vfat -F32`, `mkdir -p` and `mount` of the root and of `<mount_dir>/boot`, `partx -d --nr <n>` of each old ESP, `udevadm settle`, `podman run … bootc install to-filesystem --composefs-backend --bootloader systemd --generic-image`. The clean-up (`partx -a`, `umount`, `cryptsetup close`) runs also when the install fails. The install record is written atomically (private temporary file, fsync, rename, directory fsync) only when the install and the clean-up succeeded |

The plan is in 512-byte sectors. The commands take the table's sector size, so
a start or size that the sector size does not divide is refused before the
first change. A new partition's GUID must be a GUID, because it goes into an
`sfdisk` script. A mapping that is closed when a run starts is refused, not
opened.

It is unit-tested against **fake runners only** and has **not run against a
real disk**, and that includes `Action::Install`. Whether `partx -u` makes the
kernel add a new partition, how `cryptsetup resize` takes its key, and whether
`partx -d` hides the old ESP from the firmware are unproven. The account and
`/home` copy, the setup environment, steps 2, 4 and 5, the start-once boot
entry and the app are not built, and nothing calls the executor.

## Open questions

- A second ESP or an XBOOTLDR partition, and what `bootc` supports.
- How the setup environment gets the passphrase, keyboard and display on a
  devicetree machine.
- How each boot entry gets its `devicetree` line, also after an update.
- How the shrink survives a power loss inside `resize2fs` or a partition table
  write.
- How step 5 adds space that lies before the new root.
