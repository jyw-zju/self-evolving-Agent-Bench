import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import delivery_hygiene
import export_delivery
from delivery import review_acceptance
from test_acceptance_receipts import make_implementation_fixture


class DeliveryHygiene(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_prose_history_versions_and_working_archives(self):
        for text in ('补件清单', '与历史结果一致', '上一轮评审',
                     '生成器 v6', '生成器 `v6`', '修复后通过', '# Review 0.2.4', 'previous review'):
            with self.subTest(text=text):
                self.write('README.md', text)
                self.assertTrue(delivery_hygiene.inspect(self.root))
        self.write('README.md', 'Current findings')
        self.write('incoming-original/list.json', '{}')
        self.assertTrue(delivery_hygiene.inspect(self.root))

    def test_versioned_document_name(self):
        self.write('review-v6.md', 'Current findings')
        self.assertTrue(any('versioned document' in s for s in delivery_hygiene.inspect(self.root)))

    def test_allowed_public_sources_container_paths_and_machine_metadata(self):
        self.write('README.md', 'Python 3.12.3\n/workspace/data /logs/verifier /tests/private\n'
                   '[Source](https://doi.org/10.6084/m9.figshare.29182196.v2)\n'
                   '回归用例通过，模型难度尚未验证。')
        self.write('task.toml', 'version="0.2.4"\nschema_version="1.4"')
        self.write('run.json', '{"api_key": null, "job_name": "oracle-v024"}')
        self.assertEqual(delivery_hygiene.inspect(self.root, links=True), [])

    def test_sensitive_values_never_echoed(self):
        values = ['/home/private-person/project', '/mnt/cluster/private/job',
                  'C:\\Users\\private-person\\file', r'\\fileserver\private\file', 'sk-' + 'x' * 28,
                  'Bearer ' + 'x' * 24, 'https://user:private-password@example.org',
                  '"api_key": "' + 'z' * 25 + '"']
        for value in values:
            with self.subTest(value=values.index(value)):
                self.write('run.log', value)
                findings = delivery_hygiene.inspect(self.root)
                self.assertTrue(findings)
                self.assertNotIn(value, '\n'.join(findings))

    def test_json_and_native_json_lines_decode_escapes_before_scanning(self):
        event = {'command': 'print("hello")\nprint("world")\n', 'output': 'one\ntwo\n', 'escaped_code': r'print("\\n\\n")'}
        self.write('trajectory.json', json.dumps({'events': [event]}, indent=2))
        self.write('native.txt', json.dumps(event) + '\n' + json.dumps(event))
        self.assertEqual(delivery_hygiene.inspect(self.root), [])
        self.write('trajectory.json', json.dumps({'path': '/home/private-person/job'}))
        self.assertTrue(any('host path' in s for s in delivery_hygiene.inspect(self.root)))

    def test_json_encoded_secret_is_detected_without_echoing_value(self):
        secret = 'sk-' + 'x' * 24
        encoded = json.dumps({'value': secret}).replace('sk-', r'\u0073k-')
        self.write('config.json', encoded)
        findings = delivery_hygiene.inspect(self.root)
        self.assertTrue(any('credential value' in s for s in findings))
        self.assertNotIn(secret, '\n'.join(findings))

    def test_environment_file_and_missing_links(self):
        self.write('.env', 'EMPTY=')
        self.write('README.md', '[missing](absent.md)\n[outside](../outside.md)')
        found = delivery_hygiene.inspect(self.root, links=True)
        self.assertTrue(any('credential file' in s for s in found))
        self.assertEqual(sum('local link' in s for s in found), 2)

    def test_symbolic_link_rejected(self):
        target = self.write('README.md', 'Public materials.')
        try:
            (self.root / 'alias').symlink_to(target)
        except OSError as error:
            if os.name == 'nt' and error.winerror == 1314:
                self.skipTest('Windows did not grant permission to create a symbolic link')
            raise
        self.assertTrue(any('symlink' in issue for issue in delivery_hygiene.inspect(self.root, links=True)))

    def test_export_checks_all_evidence_and_publishes_atomically(self):
        task = self.root / 'task'
        evidence = self.root / 'evidence'
        self.write('task/task.toml', '[task]')
        checksum = 'a' * 64
        receipt = {'task': 'example/audit', 'version': '1', 'task_checksum': checksum}
        opinion = f'- 题包指纹：`{checksum}`\n'
        for heading, items in review_acceptance.CHAPTERS:
            opinion += f'\n{heading}\n\n'
            opinion += ''.join(f'| {item} | 通过 | Fixture check. |\n' for item in items)
        self.write('evidence/review/' + export_delivery.review_ready.PRE_MODEL_REVIEW, opinion)
        make_implementation_fixture(evidence / 'review' / review_acceptance.IMPLEMENTATION_DIR, checksum, slug='audit')
        for stage, reward in review_acceptance.REFERENCE_REWARDS.items():
            trial = f'evidence/runs/20000101T000000Z-{stage}/jobs/j/t'
            self.write(trial + '/result.json', json.dumps({
                'task_checksum': checksum, 'verifier_result': {'rewards': {'reward': reward}},
            }))
            self.write(trial + '/artifacts/manifest.json', '[{"status": "ok"}]')
        self.write('evidence/review/freeze.json', json.dumps(receipt))
        self.write('evidence/checks/local.json', '{}')
        self.write('evidence/runs/job.log', '/home/private-person/project')
        readme = self.write('index.md', '[Review](评审意见.md)')
        report = self.write('report.md', opinion)
        output = self.root / 'export'
        argv = ['export_delivery.py', str(task), str(output), '--evidence', str(evidence),
                '--report', str(report), '--readme', str(readme)]
        with patch('sys.argv', argv), \
             patch.object(export_delivery.review_ready, 'inspect', return_value=[]), \
             patch.object(export_delivery.review_ready, 'receipt', return_value=receipt), \
             patch.object(export_delivery.review_ready, 'defensive_checks', return_value=[]), \
             patch.object(export_delivery.official_checks, 'placement', return_value=('science', 'field', 'audit')):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                export_delivery.main()
            self.assertFalse(output.exists())
            self.write('evidence/runs/job.log', '[HOST_PATH_REDACTED]')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(export_delivery.main(), 0)
            self.assertEqual((output / 'evidence/runs/job.log').read_text(), '[HOST_PATH_REDACTED]')
            self.assertEqual(delivery_hygiene.inspect(output, links=True), [])


if __name__ == '__main__':
    unittest.main()
