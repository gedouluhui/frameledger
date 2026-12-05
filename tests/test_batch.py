import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import tracemalloc
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fixtures import make_video

from frameledger import batch
from frameledger.cli import main
from frameledger.errors import InputError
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

    def test_resume_checkpoints_completed_items_and_skips_them(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'resumed-batch'
        original = batch.audit_manifest
        calls = []

        def interrupt_second(video, sample_manifest, **kwargs):
            calls.append(Path(sample_manifest).name)
            if len(calls) == 2:
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)

        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'incomplete')
        self.assertEqual(aggregate['summary'], {
            'total': 1, 'pass': 1, 'fail': 0, 'incomplete': 0, 'error': 0,
        })
        self.assertTrue((out / 'items/item-000001/report.json').is_file())
        self.assertTrue((out / 'index.html').is_file())
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'incomplete')

        calls.clear()
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            result = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 1)
        self.assertEqual(calls, [])
        self.assertEqual(result, {
            'status': 'fail',
            'summary': {'total': 2, 'pass': 1, 'fail': 1, 'incomplete': 0, 'error': 0},
        })
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'fail')

    def test_resume_reruns_changed_video_and_sample_hashes(self):
        second_video = self.root / 'second.mkv'
        make_video(second_video)
        second_samples = self.root / 'second-samples'
        sample_video(second_video, ['0'], second_samples)
        second_manifest = second_samples / 'manifest.json'
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'second.mkv', 'manifest': 'second-samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'changed-input-resume'
        original = batch.audit_manifest
        calls = []

        def interrupt_third(video, sample_manifest, **kwargs):
            calls.append(Path(sample_manifest).name)
            if len(calls) == 3:
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_third):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)

        self.video.write_bytes(self.video.read_bytes() + b'changed source bytes')
        changed = json.loads(second_manifest.read_text())
        changed['samples'][0]['pts'] += 1
        second_manifest.write_text(json.dumps(changed), encoding='utf-8')
        calls.clear()
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 3)
        self.assertEqual(calls, [])
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['items'][0]['findings'][0]['code'], 'source_hash')
        self.assertEqual(aggregate['items'][1]['findings'][0]['code'], 'claim_pts')

    def test_resume_reruns_when_budgets_or_decoder_fingerprint_change(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        original = batch.audit_manifest

        def interrupt_second(video, sample_manifest, **kwargs):
            if Path(sample_manifest).name == 'tampered-manifest.json':
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        budget_out = self.root / 'changed-budget-resume'
        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, budget_out, resume=True)
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(manifest, budget_out, resume=True, max_seconds=119)
        self.assertEqual(audited.call_count, 2)

        decoder_out = self.root / 'changed-decoder-resume'
        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second), \
                patch('frameledger.batch.decoder_fingerprint', return_value='a' * 64):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, decoder_out, resume=True)
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited, \
                patch('frameledger.batch.decoder_fingerprint', return_value='b' * 64):
            batch.audit_dataset(manifest, decoder_out, resume=True)
        self.assertEqual(audited.call_count, 2)

    def test_resume_reruns_when_declared_entry_path_changes(self):
        alias = self.samples / 'alias-manifest.json'
        alias.write_bytes(self.manifest.read_bytes())
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'changed-path-resume'
        original = batch.audit_manifest

        def interrupt_second(video, sample_manifest, **kwargs):
            if Path(sample_manifest).name == 'tampered-manifest.json':
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)
        changed = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/alias-manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(changed, out, resume=True)
        self.assertEqual(audited.call_count, 2)

    def test_resume_does_not_reuse_report_when_inputs_change_during_audit(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ])
        out = self.root / 'input-race-resume'
        original = batch.audit_manifest
        original_bytes = self.manifest.read_bytes()

        def mutate_during_audit(video, sample_manifest, **kwargs):
            changed = json.loads(sample_manifest.read_text())
            changed['samples'][0]['pts'] += 1
            sample_manifest.write_text(json.dumps(changed), encoding='utf-8')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=mutate_during_audit):
            self.assertEqual(batch.audit_dataset(manifest, out, resume=True)['status'], 'fail')
        self.manifest.write_bytes(original_bytes)
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            result = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 1)
        self.assertEqual(result['status'], 'pass')

    def test_resume_reruns_incomplete_report_instead_of_reusing_zero_audits(self):
        incomparable = self.samples / 'incomparable-manifest.json'
        changed = json.loads(self.manifest.read_text())
        changed['tool_version'] = '0.0.0'
        incomparable.write_text(json.dumps(changed), encoding='utf-8')
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/incomparable-manifest.json'},
        ])
        out = self.root / 'incomplete-report-resume'
        original = batch.audit_manifest

        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            first = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(first['status'], 'incomplete')
        self.assertEqual(audited.call_count, 1)
        item_report = json.loads((out / 'items/item-000001/report.json').read_text())
        self.assertEqual(item_report['status'], 'incomplete')
        self.assertEqual([finding['code'] for finding in item_report['findings']],
                         ['version_incomparable'])
        state = json.loads((out / 'resume.json').read_text())
        self.assertIs(state['items'][0]['_checkpointable'], False)

        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            second = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(second['status'], 'incomplete')
        self.assertEqual(audited.call_count, 1)

    def test_failed_atomic_checkpoint_preserves_previous_resumable_state(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ])
        out = self.root / 'atomic-checkpoint-resume'
        original_replace = os.replace
        state_writes = 0

        def fail_later_state_replace(source, destination):
            nonlocal state_writes
            if Path(destination).name == 'resume.json':
                state_writes += 1
                if state_writes >= 2:
                    raise OSError('injected checkpoint replacement failure')
            return original_replace(source, destination)

        with patch('frameledger.resume.os.replace', side_effect=fail_later_state_replace):
            with self.assertRaisesRegex(OSError, 'injected checkpoint replacement failure'):
                batch.audit_dataset(manifest, out, resume=True)
        state = json.loads((out / 'resume.json').read_text())
        self.assertEqual(state['status'], 'incomplete')
        self.assertEqual(state['summary']['total'], 0)
        self.assertEqual(batch.audit_dataset(manifest, out, resume=True)['status'], 'pass')

    def test_resume_reruns_when_exported_png_evidence_changes(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'changed-png-resume'
        original = batch.audit_manifest

        def interrupt_second(video, sample_manifest, **kwargs):
            if Path(sample_manifest).name == 'tampered-manifest.json':
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)
        sample = json.loads(self.manifest.read_text())
        png = self.samples / sample['samples'][0]['png']
        png.write_bytes(png.read_bytes() + b'changed exported evidence')
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 2)
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['items'][0]['status'], 'fail')
        self.assertIn('png_bytes', [finding['code'] for finding in aggregate['items'][0]['findings']])

    def test_resume_reruns_when_checkpoint_json_contains_nonfinite_values(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'corrupt-state-resume'
        original = batch.audit_manifest

        def interrupt_second(video, sample_manifest, **kwargs):
            if Path(sample_manifest).name == 'tampered-manifest.json':
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)
        (out / 'resume.json').write_text(
            '{"schema_version":1,"kind":"frameledger-batch-resume","checksum":"' + 'a' * 64 +
            '","value":NaN}', encoding='utf-8')
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 2)
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'fail')

    def test_resume_reruns_corrupt_completed_artifacts(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ])
        out = self.root / 'corrupt-artifact-resume'
        original = batch.audit_manifest

        def interrupt_second(video, sample_manifest, **kwargs):
            if Path(sample_manifest).name == 'tampered-manifest.json':
                raise RuntimeError('simulated interruption')
            return original(video, sample_manifest, **kwargs)

        with patch('frameledger.batch.audit_manifest', side_effect=interrupt_second):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                batch.audit_dataset(manifest, out, resume=True)
        (out / 'items/item-000001/report.json').write_text('{', encoding='utf-8')
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 2)
        self.assertEqual(json.loads((out / 'items/item-000001/report.json').read_text())['status'], 'pass')

    def test_concurrent_resume_cannot_commit_pass_over_fail_evidence(self):
        passing_manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ], 'passing-dataset.json')
        failing_manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
            {'video': 'source.mkv', 'manifest': 'samples/tampered-manifest.json'},
        ], 'failing-dataset.json')
        out = self.root / 'concurrent-resume'
        original_checkpoint = batch.checkpoint
        passing_ready = threading.Event()
        release_passing = threading.Event()
        failing_finished = threading.Event()
        results = {}

        def run_resume(label, manifest):
            try:
                results[label] = batch.audit_dataset(manifest, out, resume=True)
            except BaseException as exc:
                results[label] = exc
            finally:
                if label == 'failing':
                    failing_finished.set()

        def pause_passing_commit(directory, state, *, complete=False):
            if complete and threading.current_thread().name == 'passing-resume':
                passing_ready.set()
                if not release_passing.wait(20):
                    raise TimeoutError('passing resume was not released')
            return original_checkpoint(directory, state, complete=complete)

        with patch('frameledger.batch.checkpoint', side_effect=pause_passing_commit):
            passing = threading.Thread(target=run_resume, args=('passing', passing_manifest),
                                       name='passing-resume')
            passing.start()
            try:
                self.assertTrue(passing_ready.wait(20), 'passing resume did not reach final commit')
                failing = threading.Thread(target=run_resume, args=('failing', failing_manifest),
                                           name='failing-resume')
                failing.start()
                self.assertTrue(failing_finished.wait(20), 'failing resume did not finish or refuse the lock')
            finally:
                release_passing.set()
            passing.join(20)
            failing.join(20)
        self.assertFalse(passing.is_alive())
        self.assertFalse(failing.is_alive())

        if not isinstance(results['failing'], InputError):
            self.assertEqual(results['passing']['status'], 'pass')
            self.assertEqual(results['failing']['status'], 'fail')
            aggregate = json.loads((out / 'aggregate.json').read_text())
            self.assertEqual(aggregate['status'], 'fail',
                             'a passing resume published over completed failing evidence')
            self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])
        self.assertIsInstance(results['failing'], InputError)
        self.assertIn('another output transaction', str(results['failing']))
        self.assertEqual(results['passing']['status'], 'pass')
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'pass')
        self.assertEqual(len(aggregate['items']), 1)
        self.assertFalse((out / 'items/item-000002').exists())

        result = batch.audit_dataset(failing_manifest, out, resume=True)
        self.assertEqual(result['status'], 'fail')
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'fail')
        self.assertEqual([item['status'] for item in aggregate['items']], ['pass', 'fail'])
        self.assertEqual(json.loads((out / 'items/item-000002/report.json').read_text())['status'], 'fail')
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'fail')

    def test_hard_crash_at_final_checkpoint_write_keeps_visible_state_incomplete(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ])
        out = self.root / 'hard-crash-final-checkpoint'
        crash_script = r'''
import json
import os
from pathlib import Path
import sys
from frameledger import batch
import frameledger.resume as resume

original_replace = os.replace
def crash_before_final_checkpoint(source, destination):
    if Path(destination).name == 'resume.json':
        state = json.loads(Path(source).read_text(encoding='utf-8'))
        if state['status'] == 'pass':
            os._exit(73)
    return original_replace(source, destination)
resume.os.replace = crash_before_final_checkpoint
batch.audit_dataset(Path(sys.argv[1]), Path(sys.argv[2]), resume=True)
'''
        env = dict(os.environ)
        isolated = env.get('LEDGER_TEST_INSTALLED') == '1'
        if isolated:
            env.pop('PYTHONPATH', None)
        else:
            env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src')
        command = [sys.executable, *(['-I'] if isolated else []), '-c', crash_script,
                   str(manifest), str(out)]
        crashed = subprocess.run(command, cwd=self.root, env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(crashed.returncode, 73, crashed.stderr)
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'incomplete')
        aggregate = json.loads((out / 'aggregate.json').read_text())
        self.assertEqual(aggregate['status'], 'incomplete')
        self.assertEqual(aggregate['summary'], {
            'total': 1, 'pass': 1, 'fail': 0, 'incomplete': 0, 'error': 0,
        })
        html = (out / 'index.html').read_text(encoding='utf-8')
        data = json.loads(re.search(
            r'<script type="application/json" id="fleet-data">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(data['status'], 'incomplete')

        original = batch.audit_manifest
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            result = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 0)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'pass')

    def test_interrupted_final_commit_never_publishes_pass(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ])
        out = self.root / 'interrupted-final-commit'
        original_checkpoint = batch.checkpoint

        def interrupt_commit(directory, state, *, complete=False):
            if complete:
                raise RuntimeError('simulated final commit interruption')
            return original_checkpoint(directory, state, complete=complete)

        with patch('frameledger.batch.checkpoint', side_effect=interrupt_commit):
            with self.assertRaisesRegex(RuntimeError, 'simulated final commit interruption'):
                batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(json.loads((out / 'resume.json').read_text())['status'], 'incomplete')
        self.assertEqual(json.loads((out / 'aggregate.json').read_text())['status'], 'incomplete')
        html = (out / 'index.html').read_text(encoding='utf-8')
        data = json.loads(re.search(
            r'<script type="application/json" id="fleet-data">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(data['status'], 'incomplete')
        original = batch.audit_manifest
        with patch('frameledger.batch.audit_manifest', wraps=original) as audited:
            result = batch.audit_dataset(manifest, out, resume=True)
        self.assertEqual(audited.call_count, 0)
        self.assertEqual(result['status'], 'pass')

    def test_resume_is_opt_in_and_cli_reports_the_fleet_dashboard(self):
        manifest = self.dataset([
            {'video': 'source.mkv', 'manifest': 'samples/manifest.json'},
        ])
        out = self.root / 'cli-resume'
        code, stdout, stderr = self.run_batch(manifest, out, extra=('--resume',))
        self.assertEqual(code, 0, stderr)
        result = json.loads(stdout)
        self.assertEqual(Path(result['report']), out / 'aggregate.json')
        self.assertTrue((out / 'resume.json').is_file())
        self.assertTrue((out / 'index.html').is_file())
        code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 2, stderr)
        self.assertIn('output exists', stderr)

    def test_fleet_dashboard_handles_1000_items_offline(self):
        items = [{'video': 'source.mkv', 'manifest': 'samples/manifest.json'}]
        items.extend(
            {'video': f'missing/{number}.mkv', 'manifest': f'missing/{number}.json'}
            for number in range(1, 1000)
        )
        manifest = self.dataset(items, 'thousand-items.json')
        out = self.root / 'thousand-item-batch'
        code, _, stderr = self.run_batch(manifest, out)
        self.assertEqual(code, 2, stderr)
        html = (out / 'index.html').read_text(encoding='utf-8')
        match = re.search(r'<script type="application/json" id="fleet-data">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data['status'], 'incomplete')
        self.assertEqual(data['summary'], {
            'total': 1000, 'pass': 1, 'fail': 0, 'incomplete': 0, 'error': 999,
        })
        self.assertEqual(len(data['items']), 1000)
        self.assertEqual(data['items'][-1]['item'], 1000)
        self.assertEqual(data['items'][0]['report'], 'items/item-000001/report.json')
        self.assertTrue((out / data['items'][0]['report']).is_file())
        self.assertTrue((out / 'items/item-000001/index.html').is_file())
        self.assertEqual(data['items'][1]['findings'][0]['code'], 'input_error')
        self.assertEqual(data['items'][1]['findings'][0]['location']['item'], 2)
        self.assertEqual(data['page_size'], 50)
        self.assertEqual(data['page_count'], 20)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn('http://', html)
        self.assertNotIn('https://', html)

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
