import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixtures import make_video


class CLITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.video=self.root/'source.mkv';make_video(self.video)

    def cli(self,*args):
        env=dict(os.environ)
        isolated=env.get('LEDGER_TEST_INSTALLED')=='1'
        if isolated:env.pop('PYTHONPATH',None)
        else:env['PYTHONPATH']=str(Path(__file__).resolve().parents[1]/'src')
        command=[sys.executable,*(['-I'] if isolated else []),'-m','frameledger',*map(str,args)]
        return subprocess.run(command,cwd=self.root,env=env,
                              capture_output=True,text=True,timeout=30)

    def test_real_sample_audit_and_tamper_cli(self):
        out=self.root/'samples'
        p=self.cli('sample',self.video,'--times','0,0.14,0.16','--out',out)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertTrue((out/'manifest.json').is_file())
        self.assertTrue((out/'index.html').is_file())
        audit=self.root/'audit'
        p=self.cli('audit',self.video,out/'manifest.json','--out',audit)
        self.assertEqual(p.returncode,0,p.stderr)
        report=json.loads((audit/'report.json').read_text())
        self.assertEqual(report['status'],'pass')
        self.assertTrue(report['samples'][0]['png_evidence'].get('preview_png'))
        m=json.loads((out/'manifest.json').read_text());m['samples'][0]['pts']+=1
        (out/'manifest.json').write_text(json.dumps(m))
        p=self.cli('audit',self.video,out/'manifest.json','--out',self.root/'bad')
        self.assertEqual(p.returncode,1,p.stderr)

    def test_no_overwrite_or_invalid_success(self):
        p=self.cli('sample',self.video,'--times','nan','--out',self.root/'bad')
        self.assertEqual(p.returncode,2)
        self.assertFalse((self.root/'bad').exists())
        self.assertEqual(self.cli('sample',self.video,'--times','0','--out',self.root).returncode,2)

    def test_budget_flags_reject_invalid_limits_without_output(self):
        valid = self.root / 'valid-samples'
        self.assertEqual(self.cli('sample', self.video, '--times', '0', '--out', valid).returncode, 0)
        cases = [
            ('sample', '--max-seconds', '0'), ('sample', '--max-seconds', 'nan'),
            ('sample', '--max-seconds', '86401'), ('sample', '--max-pixels', '0'),
            ('audit', '--max-seconds', '-1'), ('audit', '--max-seconds', 'inf'),
            ('audit', '--max-pixels', '-1'),
        ]
        for command, flag, value in cases:
            out = self.root / f'bad-{command}-{flag[2:]}-{value}'
            args = [command, self.video]
            if command == 'sample':
                args += ['--times', '0']
            else:
                args += [valid / 'manifest.json']
            p = self.cli(*args, flag, value, '--out', out)
            with self.subTest(command=command, flag=flag, value=value):
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertFalse(out.exists())

    def test_pixel_budget_exhaustion_writes_fail_closed_reports(self):
        samples = self.root / 'budget-samples'
        p = self.cli('sample', self.video, '--times', '0', '--max-pixels', '1', '--out', samples)
        self.assertEqual(p.returncode, 2, p.stderr)
        sampled = json.loads((samples / 'report.json').read_text())
        self.assertEqual(sampled['status'], 'incomplete')
        self.assertEqual(sampled['samples'], [])
        self.assertEqual(sampled['findings'][0]['code'], 'budget_exhausted')
        self.assertEqual(sampled['findings'][0]['budget'], 'pixels')
        self.assertFalse((samples / 'manifest.json').exists())

        normal = self.root / 'normal-samples'
        self.assertEqual(self.cli('sample', self.video, '--times', '0', '--out', normal).returncode, 0)
        audit = self.root / 'budget-audit'
        p = self.cli('audit', self.video, normal / 'manifest.json', '--max-pixels', '1', '--out', audit)
        self.assertEqual(p.returncode, 2, p.stderr)
        report = json.loads((audit / 'report.json').read_text())
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['samples'], [])
        self.assertEqual(report['findings'][0]['code'], 'budget_exhausted')
        self.assertEqual(report['findings'][0]['budget'], 'pixels')

    def test_demo_runs_both_controls(self):
        out=self.root/'demo'
        p=self.cli('demo','--out',out)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertTrue((out/'index.html').exists())
        self.assertTrue((out/'tampered'/'report.json').exists())
        self.assertEqual(json.loads((out/'valid'/'report.json').read_text())['status'],'pass')
        self.assertEqual(json.loads((out/'tampered'/'report.json').read_text())['status'],'fail')
        self.assertEqual(self.cli('demo','--out',out).returncode,2)


if __name__=='__main__':unittest.main()
