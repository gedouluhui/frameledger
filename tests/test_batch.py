from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import re
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch

from fixtures import make_video
from frameledger.cli import main
from frameledger.manifest import sample_video


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / 'source.mkv'
        make_video(self.video)
        self.samples = self.root / 'samples'
        sample_video(self.video, ['0', '0.14', '0.16'], self.samples)
        self.manifest = self.samples / 'manifest.json'
        original = json.loads(self.manifest.read_text())
        tampered = copy.deepcopy(original)
        tampered['samples'][0]['pts'] += 1
        self.tampered = self.samples / 'tampered-manifest.json'
        self.tampered.write_text(json.dumps(tampered), encoding='utf-8')

    def run_batch(self, manifest, out, extra=()):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(['batch', str(manifest), '--out', str(out), *extra])
        return code, stdout.getvalue(), stderr.getvalue()

    def dataset(self, items, name='dataset.json'):
        path = self.root / name
        path.write_text(json.dumps({'schema_version': 1, 'items': items}), encoding='utf-8')
        return path

    def test_mixed_pass_and_tamper_batch_has_item_failure_locations(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'batch'
        code, stdout, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 1, stderr)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'fail')
        self.assertEqual(aggregate['summary'], {
            'total': 2, 'pass': 1, 'fail': 1, 'incomplete': 0, 'error': 0,
        })
        self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])
        self.assertEqual(aggregate['items'][0]['findings'], [])
        failure = aggregate['items'][1]['findings'][0]
        self.assertEqual(failure['code'], 'claim_pts')
        self.assertEqual(failure['location'], {
            'item': 2, 'report': 'items/item-000002/report.json', 'sample': 0,
        })
        self.assertEqual(json.loads((out / 'items/item-000001/report.json').read_text())['status'], 'pass')
        self.assertEqual(json.loads((out / 'items/item-000002/report.json').read_text())['status'], 'fail')
        result = json.loads(stdout)
        self.assertEqual(result['status'], 'fail')
        self.assertEqual(Path(result['report']), out / 'aggregate.json')

    def test_item_input_error_is_isolated_and_located(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
            {'video': 'source.mkv', 'manifest': 'missing-manifest.json'},
        ])
        out = self.root / 'batch-with-error'
        code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 2, stderr)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'incomplete')
        self.assertEqual(aggregate['summary'], {
            'total': 3, 'pass': 1, 'fail': 1, 'incomplete': 0, 'error': 1,
        })
        error = aggregate['items'][2]['findings'][0]
        self.assertEqual(error['code'], 'input_error')
        self.assertEqual(error['location']['item'], 3)
        self.assertEqual(error['location']['manifest'], 'missing-manifest.json')
        self.assertNotIn('report', error['location'])

    def test_jsonl_manifest_is_supported(self):
        manifest = self.root / 'dataset.jsonl'
        rows = [
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ]
        manifest.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        out = self.root / 'jsonl-batch'
        code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 1, stderr)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['summary']['total'], 2)
        self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])

    def test_reruns_are_byte_stable_except_generated_at(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        first = self.root / 'first'
        second = self.root / 'second'
        self.assertEqual(self.run_batch(manifest, first)[0], 1)
        self.assertEqual(self.run_batch(manifest, second)[0], 1)

        def without_timestamp(path):
            return re.sub(rb'("generated_at": )"[^"]*"', rb'\1"<timestamp>"', path.read_bytes())

        self.assertEqual(without_timestamp(first / 'aggregate.json'),
                         without_timestamp(second / 'aggregate.json'))
        for item in ('item-000001', 'item-000002'):
            self.assertEqual((first / 'items' / item / 'report.json').read_bytes(),
                             (second / 'items' / item / 'report.json').read_bytes())
            self.assertEqual((first / 'items' / item / 'index.html').read_bytes(),
                             (second / 'items' / item / 'index.html').read_bytes())

    def test_array_manifest_is_supported(self):
        manifest = self.root / 'dataset-array.json'
        rows = [
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ]
        manifest.write_text(json.dumps(rows), encoding='utf-8')
        out = self.root / 'array-batch'
        code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 1, stderr)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])

    def test_invalid_dataset_manifests_fail_without_output(self):
        valid = json.dumps({'video': 'source.mkv', 'manifest': 'samples/manifest.json'})
        cases = [
            '{', '[]', '{}', '\u00a0' + '{"schema_version":1,"items":[' + valid + ']}',
            '{"schema_version":1,"schema_version":1,"items":[' + valid + ']}',
            '{"schema_version":1,"items":[' + valid + ',]}',
            '{"schema_version":1,"items":[' + valid + ']} trailing',
            '{"schema_version":1,"items":[{"video":"source.mkv"}]}',
            '{"schema_version":1,"items":[{"video":1,"manifest":"samples/manifest.json"}]}',
        ]
        for number, text in enumerate(cases):
            manifest = self.root / f'invalid-dataset-{number}.json'
            manifest.write_text(text, encoding='utf-8')
            out = self.root / f'invalid-batch-{number}'
            code, _, stderr = self.run_batch(manifest, out)
            with self.subTest(number=number):
                self.assertEqual(code, 2, stderr)
                self.assertFalse(out.exists())

    def test_batch_rejects_invalid_budgets_without_output(self):
        manifest = self.dataset([{'video': 'source.mkv', 'manifest': 'samples/manifest.json'}])
        for number, (flag, value) in enumerate([
                ('--max-seconds', '0'), ('--max-seconds', 'nan'),
                ('--max-pixels', '0'), ('--max-frames', '-1')]):
            out = self.root / f'invalid-budget-batch-{number}'
            code, _, stderr = self.run_batch(manifest, out, extra=(flag, value))
            with self.subTest(flag=flag, value=value):
                self.assertEqual(code, 2, stderr)
                self.assertFalse(out.exists())

    def test_report_write_failure_aborts_batch_without_output(self):
        manifest = self.dataset([{'video': 'source.mkv', 'manifest': 'samples/manifest.json'}])
        out = self.root / 'failed-batch-publication'
        with patch('frameledger.batch._write_into', side_effect=OSError('injected report write failure')):
            code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 2, stderr)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob('.failed-batch-publication.stage-*')))

    def test_large_manifest_metadata_is_streamed_with_bounded_memory(self):
        padding = 'x' * 1800
        items = [
            {'video': f'missing/{padding}/{number}.mkv',
             'manifest': f'missing/{padding}/{number}.json'}
            for number in range(1200)
        ]
        manifest = self.dataset(items, 'large-dataset.json')
        self.assertGreater(manifest.stat().st_size, 2 * 1024 * 1024)
        original_loads = json.loads

        def reject_wholesale_parse(value, *args, **kwargs):
            if isinstance(value, (str, bytes)) and len(value) > 64 * 1024:
                self.fail('batch parsed the complete dataset manifest into memory')
            return original_loads(value, *args, **kwargs)

        out = self.root / 'large-batch'
        tracemalloc.start()
        try:
            with patch('json.loads', side_effect=reject_wholesale_parse), \
                    patch('json.load', side_effect=AssertionError('batch used json.load')):
                code, _, stderr = self.run_batch(manifest, out)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(code, 2, stderr)
        self.assertLess(peak, 4 * 1024 * 1024)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['summary']['total'], len(items))
        self.assertEqual(aggregate['summary']['error'], len(items))


if __name__ == '__main__':
    unittest.main()
