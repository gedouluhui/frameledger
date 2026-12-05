import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import make_video

from frameledger.audit import audit_manifest
from frameledger.decode import scan_video
from frameledger.errors import InputError
from frameledger.manifest import sample_video


class TwoPassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / 'source.mkv'
        make_video(self.video)

    def test_sample_uses_two_streaming_passes_without_full_frame_lists(self):
        destination = self.root / 'sample'
        with patch('frameledger.manifest.scan_video', wraps=scan_video) as scanned:
            report = sample_video(self.video, ['0', '0.14'], destination)
        self.assertEqual(report['status'], 'sampled')
        self.assertEqual(scanned.call_count, 2)
        self.assertTrue(all(not call.kwargs.get('include_frames', False)
                            for call in scanned.call_args_list))
        self.assertIsNotNone(scanned.call_args_list[1].kwargs.get('_on_record'))

    def test_audit_uses_fresh_two_pass_selected_record_decode(self):
        sample = self.root / 'sample'
        sample_video(self.video, ['0', '0.14'], sample)
        with patch('frameledger.audit.scan_video', wraps=scan_video) as scanned:
            report = audit_manifest(self.video, sample / 'manifest.json')
        self.assertEqual(report['status'], 'pass')
        self.assertEqual(scanned.call_count, 2)
        self.assertTrue(all(not call.kwargs.get('include_frames', False)
                            for call in scanned.call_args_list))
        self.assertIsNotNone(scanned.call_args_list[1].kwargs.get('_on_record'))

    def test_sample_second_pass_failure_leaves_no_output(self):
        destination = self.root / 'failed-sample'
        calls = []

        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise InputError('injected second decode failure')
            return scan_video(*args, **kwargs)

        with patch('frameledger.manifest.scan_video', side_effect=fail_second):
            with self.assertRaises(InputError):
                sample_video(self.video, ['0'], destination)
        self.assertFalse(destination.exists())
        self.assertFalse(list(self.root.glob('.failed-sample.stage-*')))

    def test_audit_second_pass_failure_is_incomplete_not_pass(self):
        sample = self.root / 'sample'
        sample_video(self.video, ['0'], sample)
        calls = []

        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise InputError('injected second decode failure')
            return scan_video(*args, **kwargs)

        with patch('frameledger.audit.scan_video', side_effect=fail_second):
            report = audit_manifest(self.video, sample / 'manifest.json')
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['samples'], [])
        self.assertIn('decode_incomplete', {finding['code'] for finding in report['findings']})

    def test_missing_selected_record_fails_closed(self):
        destination = self.root / 'missing-record'
        calls = []

        def drop_second_records(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                kwargs['_on_record'] = lambda index, row: None
            return scan_video(*args, **kwargs)

        with patch('frameledger.manifest.scan_video', side_effect=drop_second_records):
            with self.assertRaises(InputError):
                sample_video(self.video, ['0'], destination)
        self.assertFalse(destination.exists())


if __name__ == '__main__':
    unittest.main()
