"""mount_block_device: btrfs and composefs roots report major 0 (#220)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'payload/migration/lib'))
import wootc_boot_identity as b  # noqa: E402


def fake_sysfs(t, size=16):
    disk = t / 'host/wootc/disks/root.disk'
    disk.parent.mkdir(parents=True)
    disk.write_bytes(b'\0' * 8192)
    loop = t / 'sys/devices/loop0'
    (loop / 'loop').mkdir(parents=True)
    (loop / 'loop0p3').mkdir()
    (loop / 'loop/backing_file').write_text('/wootc/disks/root.disk\n')
    (loop / 'size').write_text('%d\n' % size)
    (loop / 'loop0p3/partition').write_text('3\n')
    for d in ('sys/dev/block', 'sys/class/block'):
        (t / d).mkdir(parents=True)
    (t / 'sys/dev/block/7:3').symlink_to(loop / 'loop0p3')
    (t / 'sys/class/block/loop0p3').symlink_to(loop / 'loop0p3')
    return disk


def test_real_device_number_uses_dev_block(tmp_path):
    fake_sysfs(tmp_path)
    row = {'device': '7:3', 'source': '/dev/loop0p3'}
    assert b.mount_block_device(row, tmp_path / 'sys') == tmp_path / 'sys/dev/block/7:3'


def test_btrfs_anonymous_device_follows_the_source(tmp_path):
    disk = fake_sysfs(tmp_path)
    row = {'device': '0:37', 'source': '/dev/loop0p3'}
    device = b.mount_block_device(row, tmp_path / 'sys')
    assert device == tmp_path / 'sys/class/block/loop0p3'
    assert b.backed_by_root_disk(device, disk, '/wootc/disks/root.disk')


def test_anonymous_device_on_another_disk_is_refused(tmp_path):
    disk = fake_sysfs(tmp_path, size=32)
    row = {'device': '0:37', 'source': '/dev/loop0p3'}
    device = b.mount_block_device(row, tmp_path / 'sys')
    assert not b.backed_by_root_disk(device, disk, '/wootc/disks/root.disk')


def test_anonymous_device_without_a_block_source_is_refused(tmp_path):
    fake_sysfs(tmp_path)
    with pytest.raises(Exception):
        b.mount_block_device({'device': '0:40', 'source': 'composefs'}, tmp_path / 'sys')
