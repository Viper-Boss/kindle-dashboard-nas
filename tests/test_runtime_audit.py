"""Fail closed on incomplete scans, tool errors, new findings and available fixes."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import audit_runtime as audit


class RuntimeAuditTests(unittest.TestCase):
    def setUp(self):
        self.pins = {'pillow': '13.0.0', 'pyyaml': '6.0.5', 'pysocks': '1.7.1',
                     'pycryptodome': '4.8.0'}
        self.advisory = {'id': 'CVE-2026-137940', 'aliases': ['GHSA-rr9w-vmjp-9cg9'],
                         'fix_versions': []}
        self.packages = [{'name': name, 'version': version, 'vulns': []}
                         for name, version in self.pins.items()]
        self.report = {'dependencies': self.packages, 'fixes': []}
        self.clean = 'No known vulnerabilities found\n'
        self.found = 'Found 1 known vulnerability in 1 package\n'

    def run_scan(self, code, stderr, raw=None):
        output = json.dumps(self.report) if raw is None else raw
        result = subprocess.CompletedProcess([], code, output, stderr)
        transcript = io.StringIO()
        with patch.object(audit, 'runtime_pins', return_value=self.pins), \
                patch.object(audit.subprocess, 'run', return_value=result) as run, \
                contextlib.redirect_stdout(transcript), contextlib.redirect_stderr(transcript):
            status = audit.main()
        command = run.call_args.args[0]
        self.assertEqual([command[i + 1] for i, arg in enumerate(command) if arg == '-r'],
                         [str(path) for path in audit.MANIFESTS])
        self.assertIn('--strict', command)
        self.assertNotIn('--ignore-vuln', command)
        return status, transcript.getvalue()

    def test_both_exact_manifests_checked_and_normalized(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / 'a.txt', Path(tmp) / 'b.txt'
            with patch.object(audit, 'MANIFESTS', (a, b)):
                a.write_text('# dashboard\nPillow==13.0.0\n')
                b.write_text('My_Project == 1.2  # relay\n')
                self.assertEqual(audit.runtime_pins(), {'pillow': '13.0.0', 'my-project': '1.2'})
                for bad in ('# empty', 'pillow==13.0.1', 'name>=1', 'name==2.*',
                            '-r other.txt', 'name==1;python_version<"3"'):
                    b.write_text(bad)
                    with self.subTest(bad=bad), self.assertRaises(ValueError):
                        audit.runtime_pins()

    def test_complete_clean_run_and_exact_mitigation(self):
        self.assertEqual(self.run_scan(0, self.clean)[0], 0)
        self.packages[0]['vulns'] = [self.advisory]
        warning = 'WARNING:pip_audit._cli:--no-deps is supported, but users are encouraged to fully hash their pinned dependencies\n'
        status, output = self.run_scan(1, warning + self.found)
        self.assertEqual(status, 0)
        self.assertIn('::warning::pillow CVE-2026-137940', output)

    def test_scanner_exit_and_summary_must_agree_with_report(self):
        for code, text in [(1, self.clean), (0, self.found), (0, '')]:
            with self.subTest(code=code, text=text), self.assertRaises(RuntimeError):
                self.run_scan(code, text)
        self.packages[0]['vulns'] = [self.advisory]
        for code, text in [(0, self.found), (1, 'ERROR:network\n' + self.found), (1, ''),
                           (1, self.found + 'Traceback:\n'), (1, self.clean + self.found),
                           (1, 'WARNING:package skipped\n' + self.found)]:
            with self.subTest(code=code, text=text), self.assertRaises(RuntimeError):
                self.run_scan(code, text)
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_scan(2, self.found)
        with self.assertRaises(json.JSONDecodeError):
            self.run_scan(1, self.found, '{"dependencies":')
        with patch.object(audit.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 180)):
            with self.assertRaises(subprocess.TimeoutExpired):
                audit.main()

    def test_incomplete_skipped_duplicate_and_altered_targets_rejected(self):
        for report in [None, {}, {'dependencies': self.packages}, dict(self.report, fixes=[{}])]:
            with self.assertRaises(ValueError):
                audit.review(report, self.pins)
        for rows in [[], self.packages[:-1], self.packages + self.packages[:1]]:
            with self.assertRaises(ValueError):
                audit.review(dict(self.report, dependencies=rows), self.pins)
        for update in [{'version': '12.1.0'}, {'skip_reason': ''}, {'vulns': {}},
                       {'name': 'other'}, {'vulns': [{'id': self.advisory['id']}]}]:
            rows = [dict(self.packages[0], **update), *self.packages[1:]]
            with self.subTest(update=update), self.assertRaises(ValueError):
                audit.review(dict(self.report, dependencies=rows), self.pins)

    def test_mitigation_does_not_cover_a_fix_another_package_or_other_ids(self):
        for update in [{'fix_versions': ['13.1.0']}, {'id': 'CVE-9999-1234'},
                       {'aliases': ['GHSA-rr9w-vmjp-9cg9'] * 2},
                       {'aliases': ['CVE-2026-137940', 'GHSA-0000-0000-0000']}]:
            self.packages[0]['vulns'] = [dict(self.advisory, **update)]
            with self.subTest(update=update):
                self.assertEqual(self.run_scan(1, self.found)[0], 1)
        self.packages[0]['vulns'] = []
        self.packages[1]['vulns'] = [self.advisory]
        self.assertEqual(self.run_scan(1, self.found)[0], 1)
        self.packages[0]['vulns'] = [self.advisory]
        self.assertEqual(self.run_scan(1, 'Found 2 known vulnerabilities in 2 packages\n')[0], 1)

    def test_mitigation_is_bound_to_one_record_and_one_version(self):
        self.packages[0]['vulns'] = [self.advisory, self.advisory]
        self.assertEqual(self.run_scan(1, 'Found 2 known vulnerabilities in 1 package\n')[0], 1)
        self.pins['pillow'] = self.packages[0]['version'] = '13.0.1'
        self.packages[0]['vulns'] = [self.advisory]
        self.assertEqual(self.run_scan(1, self.found)[0], 1)


if __name__ == '__main__':
    unittest.main()
