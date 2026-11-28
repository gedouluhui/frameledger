from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fixtures import make_video
from frameledger.demo import make_demo
from frameledger.errors import InputError
from frameledger.manifest import sample_video


class PublicationRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root/'source.mkv'
        make_video(self.video)

    def assert_no_transaction_leaks(self, before):
        after = {path.name for path in self.root.iterdir()}
        self.assertEqual(after, before)
        self.assertFalse(any(name.startswith(('.sample.stage-', '.demo.stage-',
                                              '.published.stage-', '.denied.stage-'))
                             for name in after))

    def race_at_final_rename(self, destination):
        original = Path.rename

        def race(path, target):
            if Path(target) == destination and path.name == 'payload':
                destination.mkdir()
                (destination/'concurrent.txt').write_text('created by another writer', encoding='utf-8')
                raise FileExistsError(17, 'destination appeared', str(destination))
            return original(path, target)

        return race

    def deny_final_rename(self, destination, attempts):
        original = Path.rename

        def deny(path, target):
            if Path(target) == destination and path.name == 'payload':
                attempts.append(path)
                raise PermissionError(13, 'Access is denied', str(path))
            return original(path, target)

        return deny

    def test_sample_concurrent_destination_is_not_overwritten(self):
        destination = self.root/'sample'
        before = {path.name for path in self.root.iterdir()}
        with patch.object(Path, 'rename', self.race_at_final_rename(destination)), \
                self.assertRaises(InputError):
            sample_video(self.video, ['0'], destination)
        self.assertEqual({path.name for path in destination.iterdir()}, {'concurrent.txt'})
        self.assertEqual((destination/'concurrent.txt').read_text(encoding='utf-8'),
                         'created by another writer')
        self.assert_no_transaction_leaks(before | {'sample'})

    def test_demo_concurrent_destination_is_not_overwritten(self):
        destination = self.root/'demo'
        before = {path.name for path in self.root.iterdir()}
        with patch.object(Path, 'rename', self.race_at_final_rename(destination)), \
                self.assertRaises(InputError):
            make_demo(destination)
        self.assertEqual({path.name for path in destination.iterdir()}, {'concurrent.txt'})
        self.assertEqual((destination/'concurrent.txt').read_text(encoding='utf-8'),
                         'created by another writer')
        self.assert_no_transaction_leaks(before | {'demo'})

    def test_sample_persistent_permission_error_leaves_no_output(self):
        destination = self.root/'denied'
        before = {path.name for path in self.root.iterdir()}
        attempts = []
        with patch.object(Path, 'rename', self.deny_final_rename(destination, attempts)), \
                patch('frameledger.output.time.sleep'), self.assertRaises(PermissionError):
            sample_video(self.video, ['0'], destination)
        self.assertGreater(len(attempts), 1)
        self.assertLess(len(attempts), 20)
        self.assertFalse(destination.exists())
        self.assert_no_transaction_leaks(before)

    def test_demo_persistent_permission_error_leaves_no_output(self):
        destination = self.root/'denied'
        before = {path.name for path in self.root.iterdir()}
        attempts = []
        with patch.object(Path, 'rename', self.deny_final_rename(destination, attempts)), \
                patch('frameledger.output.time.sleep'), self.assertRaises(PermissionError):
            make_demo(destination)
        self.assertGreater(len(attempts), 1)
        self.assertLess(len(attempts), 20)
        self.assertFalse(destination.exists())
        self.assert_no_transaction_leaks(before)

    def test_sample_retries_transient_denial_and_publishes_complete_payload(self):
        destination = self.root/'published'
        original = Path.rename
        attempts = []

        def flaky(path, target):
            if Path(target) == destination and path.name == 'payload':
                attempts.append(path)
                if len(attempts) <= 2:
                    raise PermissionError(13, 'Access is denied', str(path))
            return original(path, target)

        with patch.object(Path, 'rename', flaky), patch('frameledger.output.time.sleep'):
            result = sample_video(self.video, ['0', '0.14'], destination)
        self.assertEqual(result['status'], 'sampled')
        self.assertEqual(len(attempts), 3)
        for name in ('manifest.json', 'report.json', 'index.html', 'frame-000000.png', 'frame-000002.png'):
            self.assertTrue((destination/name).is_file(), name)

    def test_demo_success_publishes_complete_payload(self):
        destination = self.root/'demo'
        receipt = make_demo(destination)
        self.assertEqual(receipt, {'valid': 'pass', 'tampered': 'fail',
                                   'source_sha256': receipt['source_sha256']})
        for name in ('index.html', 'demo-receipt.json', 'synthetic-vfr.mkv',
                     'samples/manifest.json', 'samples/report.json',
                     'valid/report.json', 'valid/index.html',
                     'tampered/report.json', 'tampered/index.html'):
            self.assertTrue((destination/name).is_file(), name)


if __name__ == '__main__':
    unittest.main()
