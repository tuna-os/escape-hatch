# Move beside the old system (package host to composefs)

Status: design. Only the [VM prototype](testing.md#side-by-side-prototype-e2e_modeside-by-side-prototype-889)
and the check (`bootc-rebase side-by-side-check`) exist, and a resume planner
for step 3 that nothing calls yet. The check is not run on an X13s. Moving, the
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

It is unit-tested on made-up states. It covers a stop **between** actions only.
A power loss inside `resize2fs` or a partition table write is **unproven**. The
setup environment, the code that reads the state and runs the actions, the
start-once entry and the app are not built.

## Open questions

- A second ESP or an XBOOTLDR partition, and what `bootc` supports.
- How the setup environment gets the passphrase, keyboard and display on a
  devicetree machine.
- How each boot entry gets its `devicetree` line, also after an update.
- How the shrink survives a power loss inside `resize2fs` or a partition table
  write.
- How step 5 adds space that lies before the new root.
