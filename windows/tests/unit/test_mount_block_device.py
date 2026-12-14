"""mount_block_device: btrfs and composefs roots report major 0 (#220)."""
from pathlib import Path
import sys
import tempfile
import unittest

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


class MountBlockDeviceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_real_device_number_uses_dev_block(self):
        fake_sysfs(self.t)
        row = {'device': '7:3', 'source': '/dev/loop0p3'}
        self.assertEqual(b.mount_block_device(row, self.t / 'sys'), self.t / 'sys/dev/block/7:3')

    def test_btrfs_anonymous_device_follows_the_source(self):
        disk = fake_sysfs(self.t)
        device = b.mount_block_device({'device': '0:37', 'source': '/dev/loop0p3'}, self.t / 'sys')
        self.assertEqual(device, self.t / 'sys/class/block/loop0p3')
        self.assertTrue(b.backed_by_root_disk(device, disk, '/wootc/disks/root.disk'))

    def test_anonymous_device_on_another_disk_is_refused(self):
        disk = fake_sysfs(self.t, size=32)
        device = b.mount_block_device({'device': '0:37', 'source': '/dev/loop0p3'}, self.t / 'sys')
        self.assertFalse(b.backed_by_root_disk(device, disk, '/wootc/disks/root.disk'))

    def test_anonymous_device_without_a_block_source_is_refused(self):
        fake_sysfs(self.t)
        with self.assertRaises(Exception):
            b.mount_block_device({'device': '0:40', 'source': 'composefs'}, self.t / 'sys')


if __name__ == '__main__':
    unittest.main()
