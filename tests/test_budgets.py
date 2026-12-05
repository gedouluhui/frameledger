import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import make_video

from frameledger import audit as audit_module
from frameledger.audit import audit_manifest
from frameledger.decode import scan_video
from frameledger.errors import InputError
from frameledger.manifest import sample_video


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / 'source.mkv'
        make_video(self.video)
        self.samples = self.root / 'samples'
        sample_video(self.video, ['0', '0.14', '0.16'], self.samples)
        self.manifest = self.samples / 'manifest.json'

    def test_invalid_api_budgets_are_rejected_before_output(self):
        invalid = [
            {'max_seconds': 0}, {'max_seconds': -1}, {'max_seconds': True},
            {'max_seconds': float('nan')}, {'max_seconds': float('inf')},
            {'max_seconds': 86401}, {'max_pixels': 0}, {'max_pixels': -1},
            {'max_pixels': True}, {'max_pixels': 1.5},
        ]
        for number, kwargs in enumerate(invalid):
            out = self.root / f'invalid-sample-{number}'
            with self.subTest(operation='sample', kwargs=kwargs), self.assertRaises(InputError):
                sample_video(self.video, ['0'], out, **kwargs)
            self.assertFalse(out.exists())
            with self.subTest(operation='audit', kwargs=kwargs), self.assertRaises(InputError):
                audit_manifest(self.video, self.manifest, **kwargs)

    def test_decoder_time_budget_stops_between_frames(self):
        clock = iter([0.0, 2.0])
        with patch('frameledger.decode.time', SimpleNamespace(monotonic=lambda: next(clock))):
            with self.assertRaisesRegex(InputError, 'time budget'):
                scan_video(self.video, max_seconds=1)

    def test_sample_timeout_publishes_incomplete_report_without_manifest(self):
        clock = [0.0]
        original = scan_video

        def slow_scan(*args, **kwargs):
            clock[0] += 2.0
            return original(*args, **kwargs)

        out = self.root / 'timed-out-sample'
        with patch('frameledger.manifest.scan_video', side_effect=slow_scan), \
                patch('time.monotonic', side_effect=lambda: clock[0]):
            report = sample_video(self.video, ['0'], out, max_seconds=1)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['samples'], [])
        self.assertEqual(report['findings'][0]['code'], 'budget_exhausted')
        self.assertEqual(report['findings'][0]['budget'], 'seconds')
        self.assertFalse((out / 'manifest.json').exists())
        saved = json.loads((out / 'report.json').read_text())
        self.assertEqual(saved['status'], 'incomplete')
        self.assertEqual(saved['samples'], [])

    def test_audit_deadline_includes_both_decode_passes(self):
        clock = [0.0]
        original = scan_video

        def slow_scan(*args, **kwargs):
            clock[0] += 2.0
            return original(*args, **kwargs)

        with patch('frameledger.audit.scan_video', side_effect=slow_scan), \
                patch('time.monotonic', side_effect=lambda: clock[0]):
            report = audit_manifest(self.video, self.manifest, max_seconds=1)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['samples'], [])
        self.assertEqual(report['findings'][0]['code'], 'budget_exhausted')
        self.assertEqual(report['findings'][0]['budget'], 'seconds')

    def test_late_timeout_discards_already_verified_samples(self):
        clock = [0.0]
        original = audit_module._png_evidence

        def slow_png(path):
            evidence = original(path)
            clock[0] += 2.0
            return evidence

        with patch('frameledger.audit._png_evidence', side_effect=slow_png), \
                patch('time.monotonic', side_effect=lambda: clock[0]):
            report = audit_manifest(self.video, self.manifest, max_seconds=1)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['samples'], [])
        self.assertEqual(report['findings'][-1]['code'], 'budget_exhausted')
        self.assertEqual(report['findings'][-1]['budget'], 'seconds')


if __name__ == '__main__':
    unittest.main()
