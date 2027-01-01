"""The subset of a full E2E evidence artifact that extract-evidence.py keeps."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'e2e/extract-evidence.py'
SPEC = importlib.util.spec_from_file_location('extract_evidence', SCRIPT)
extractor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(extractor)


def fake_convert(source, destination):
    destination.write_bytes(b'\x89PNG' + source.read_bytes())
    return True


def write(root, name, data='x'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


class ExtractEvidence(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.output = self.root / 'output'

    def extract(self):
        return extractor.extract(self.source, self.output, fake_convert)

    def kept(self):
        return {p.relative_to(self.output).as_posix() for p in self.output.rglob('*') if p.is_file()}

    def test_keeps_the_logs_and_records_and_nothing_else(self):
        wanted = ['run-e2e-console.log', 'failure-ledger.txt', 'qemu-serial.log', 'run-e2e.current',
                  'deployer.log', 'disk-filesystems.txt', 'r1/recovery/state.json', 'r1/recovery/a/b.txt',
                  'r1/results.jsonl', 'r1/container.log', 'r1/qemu-status.txt', 'r1/qga-info.json',
                  'r1/guest-processes.txt', 'r1/oem-setup.txt', 'r1/oem-setup.log', 'r1/screen.png',
                  'r1/video/markers.txt', 'r1/video/frame-count.txt']
        for name in wanted + ['disk.qcow2', 'r1/disk.img', 'r1/video/run.webm', 'r1/other/x.png']:
            write(self.source, name)
        self.assertEqual(self.extract(), len(wanted))
        self.assertEqual(self.kept(), set(wanted) | {'index.txt'})
        index = (self.output / 'index.txt').read_text()
        self.assertIn('r1/recovery/state.json', index)

    def test_takes_at_most_60_frames_from_the_end_with_the_last_one(self):
        for number in range(1000):
            write(self.source, f'r1/video/frames/f{number:06d}.ppm')
        self.extract()
        numbers = sorted(int(Path(n).stem[1:]) for n in self.kept() if n.endswith('.png'))
        self.assertEqual(len(numbers), 60)
        self.assertEqual(numbers[-1], 999)
        self.assertEqual(numbers[0], 700)
        gaps = {b - a for a, b in zip(numbers, numbers[1:])}
        self.assertLessEqual(max(gaps) - min(gaps), 1)

    def test_a_run_level_ppm_is_converted_and_does_not_replace_a_png(self):
        write(self.source, 'r1/recovery-stage5-no-boot.ppm', 'ppm')
        write(self.source, 'r1/both.ppm', 'ppm')
        write(self.source, 'r1/both.png', 'png')
        self.extract()
        self.assertEqual(self.kept(), {'r1/recovery-stage5-no-boot.png', 'r1/both.png', 'index.txt'})
        self.assertEqual((self.output / 'r1/both.png').read_text(), 'png')

    def test_a_symlink_is_not_followed(self):
        secret = write(self.root, 'outside/secret.log', 'secret')
        write(self.source, 'r1/results.jsonl')
        (self.source / 'qemu-serial.log').symlink_to(secret)
        (self.source / 'r1/recovery').symlink_to(secret.parent, target_is_directory=True)
        (self.source / 'r2').symlink_to(secret.parent, target_is_directory=True)
        (self.source / 'r1/video/frames').mkdir(parents=True)
        (self.source / 'r1/video/frames/f000000.ppm').symlink_to(secret)
        self.extract()
        self.assertEqual(self.kept(), {'r1/results.jsonl', 'index.txt'})

    def test_missing_files_are_listed(self):
        write(self.source, 'qemu-serial.log')
        self.assertEqual(self.extract(), 1)
        self.assertIn('deployer.log', (self.output / 'index.txt').read_text())

    def test_the_caps_hold(self):
        for number in range(500):
            write(self.source, f'r1/recovery/{number:03d}.txt')
        with (self.source / 'qemu-serial.log').open('wb') as big:
            big.truncate(101 * 1024 * 1024)
        self.extract()
        self.assertEqual(len(self.kept()), 400)
        self.assertNotIn('qemu-serial.log', self.kept())
        self.assertIn('qemu-serial.log', (self.output / 'index.txt').read_text())

    def test_nothing_useful_is_an_error(self):
        write(self.source, 'disk.qcow2')
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.source), str(self.output)],
                                capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is absent')
    def test_ffmpeg_converts_a_frame(self):
        frame = self.root / 'f.ppm'
        frame.write_bytes(b'P6\n2 2\n255\n' + bytes(12))
        self.assertTrue(extractor.ffmpeg_convert(frame, self.root / 'f.png'))
        self.assertTrue((self.root / 'f.png').read_bytes().startswith(b'\x89PNG'))


if __name__ == '__main__':
    unittest.main()
