import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fixtures import make_video
from frameledger.demo import make_demo
from frameledger.errors import InputError
from frameledger.manifest import sample_video
from frameledger.output import output_transaction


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
                destination.mkdir(exist_ok=True)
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

    @unittest.skipUnless(os.name == 'posix', 'POSIX empty-directory rename control')
    def test_posix_empty_destination_created_at_rename_is_not_replaced(self):
        destination = self.root/'empty-race'
        destination.mkdir()
        before = {path.name for path in self.root.iterdir()}
        with patch('frameledger.output.os.path.lexists', return_value=False), \
                self.assertRaises(InputError):
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('must not replace', encoding='utf-8')
        self.assertTrue(destination.is_dir())
        self.assertEqual(list(destination.iterdir()), [])
        self.assert_no_transaction_leaks(before)

    def test_crashed_stale_stage_and_legacy_lock_are_recovered(self):
        destination = self.root/'crashed'
        stale = self.root/'.crashed.stage-stale'
        (stale/'payload').mkdir(parents=True)
        (stale/'payload'/'partial.txt').write_text('partial', encoding='utf-8')
        (self.root/'.crashed.lock').write_bytes(b'')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')
        self.assertFalse(stale.exists())
        self.assertFalse((self.root/'.crashed.lock').exists())

    def test_cleanup_error_after_publication_does_not_report_failure(self):
        destination = self.root/'published-cleanup'
        original = Path.unlink

        def deny_legacy_lock(path, *args, **kwargs):
            if path.name == '.published-cleanup.lock':
                raise PermissionError('injected legacy lock cleanup failure')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'unlink', deny_legacy_lock):
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')

    def test_stale_stage_cleanup_uses_literal_destination_prefix(self):
        destination = self.root/'victim[1]'
        other = self.root/'.victim1.stage-active'
        (other/'payload').mkdir(parents=True)
        (other/'payload'/'keep.txt').write_text('active', encoding='utf-8')
        with output_transaction(destination) as staging:
            (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((other/'payload'/'keep.txt').read_text(encoding='utf-8'), 'active')

    def test_guard_unlock_failure_does_not_mask_successful_publication(self):
        destination = self.root/'unlock-failure'
        if os.name == 'nt':
            import msvcrt
            original = msvcrt.locking

            def fail_unlock(descriptor, mode, length):
                if mode == msvcrt.LK_UNLCK:
                    raise PermissionError('injected unlock failure')
                return original(descriptor, mode, length)

            patcher = patch('msvcrt.locking', fail_unlock)
        else:
            import fcntl
            original = fcntl.flock

            def fail_unlock(descriptor, mode):
                if mode == fcntl.LOCK_UN:
                    raise PermissionError('injected unlock failure')
                return original(descriptor, mode)

            patcher = patch('fcntl.flock', fail_unlock)
        with patcher:
            with output_transaction(destination) as staging:
                (staging/'result.txt').write_text('complete', encoding='utf-8')
        self.assertEqual((destination/'result.txt').read_text(encoding='utf-8'), 'complete')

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
