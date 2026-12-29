"""Exercise upgrade capacity checks and manual traffic copies without a Docker daemon."""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import maintenance as m
from scripts import maintenance_worker as worker
import traffic_stats


def volume(available):
    return SimpleNamespace(f_frsize=4096, f_bavail=available // 4096,
                           f_bfree=50 * m.GIB // 4096, f_blocks=100 * m.GIB // 4096)


class StorageTests(unittest.TestCase):
    def test_boundaries_measure_available_blocks_on_the_data_volume(self):
        for available, level in [(0, 'critical'), (m.BUILD_FREE - 4096, 'critical'),
                                 (m.BUILD_FREE, 'warning'), (m.WARNING_FREE - 4096, 'warning'),
                                 (m.WARNING_FREE, 'ok')]:
            with (self.subTest(available=available),
                  patch.object(m.os, 'statvfs', return_value=volume(available)) as stat):
                result = m.storage_status()
                stat.assert_called_once_with(m.DATA_ROOT)
                self.assertEqual(result['level'], level)
                self.assertEqual(result['totalBytes'], 100 * m.GIB)
                self.assertEqual(result['availableBytes'], available)

    def test_missing_or_invalid_capacity_never_permits_work(self):
        with patch.object(m.os, 'statvfs',
                          side_effect=[OSError('unmounted'), volume(-4096), volume(101 * m.GIB)]):
            with self.assertRaises(RuntimeError):
                m.require_space('/unmounted', m.SNAPSHOT_FREE)
            for _ in range(2):
                result = m.storage_status()
                self.assertEqual(result['level'], 'unknown')
                self.assertIsNone(result['availableBytes'])

    def test_pending_failed_and_passed_are_distinct_for_the_exact_commit(self):
        sha = 'a' * 40
        current = {'sha': sha, 'commit': {'tree': {'sha': 'b' * 40}, 'message': 'release',
                                         'committer': {'date': '2026-12-29T00:00:00Z'}}}
        build = {'head_sha': sha, 'head_branch': 'main', 'path': '.github/workflows/security.yml',
                 'conclusion': 'success'}
        scan = dict(build, path='dynamic/github-code-scanning/codeql')
        for runs, expected in [
            ([dict(build, head_sha='c' * 40)], 'pending'),
            ([dict(build, head_branch='other')], 'pending'),
            ([build, dict(scan, conclusion=None)], 'pending'),
            ([build, dict(scan, conclusion='failure')], 'failed'),
            ([dict(build, conclusion='failure'), scan], 'failed'),
            ([build, scan, dict(scan, head_sha='c' * 40, conclusion='failure')], 'passed'),
        ]:
            with (self.subTest(runs=runs),
                  patch.object(m, 'api', side_effect=[current, {'workflow_runs': runs}])):
                result = m.latest_release()
                self.assertEqual(result['checkState'], expected)
                self.assertEqual(result['ready'], expected == 'passed')
                self.assertTrue(result['checkedAt'])


class WorkerCapacityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.project = root / 'project'
        self.project.mkdir()
        (self.project / '.env').write_text('')
        self.state = root / 'private'
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch.object(m, 'DATA_ROOT', self.project / 'data'))
        self.worker = worker.Worker(self.project, self.state, m)
        self.worker.shared.write('status.json', self.worker.info)

    def test_heartbeat_consistency_between_overview_and_queue(self):
        with patch.object(m.time, 'time', return_value=1000):
            for stamp in [1001, 910, 909, float('nan'), 'invalid', None]:
                with self.subTest(stamp=stamp):
                    state = {'heartbeat': stamp}
                    self.assertFalse(m.worker_connected(state))
                    self.worker.shared.write('status.json', state)
                    self.assertFalse(m.overview()['worker']['connected'])
                    with self.assertRaises(ValueError):
                        m.enqueue('snapshot')
            for stamp in [1000, 910.01]:
                self.assertTrue(m.worker_connected({'heartbeat': stamp}))

    def test_simultaneous_submission_queues_only_one_job(self):
        start = threading.Barrier(6)

        def submit(_):
            start.wait(timeout=5)
            try:
                return m.enqueue('snapshot')
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = [job for job in pool.map(submit, range(6)) if job]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(self.worker.shared.names('jobs'), [job['id'] + '.json'])
        self.assertTrue(self.worker.valid_request(job))
        self.assertFalse(self.worker.valid_request(dict(job, directory='/other')))
        self.assertFalse(self.worker.valid_request(dict(job, logSettings={'enabled': True})))

    def test_failed_update_check_preserves_last_result_and_forced_retry_refreshes_it(self):
        pending = {'commit': 'a' * 40, 'checkState': 'pending', 'ready': False}
        passed = dict(pending, checkState='passed', ready=True)
        with (patch.object(m, '_cache', None), patch.object(m, '_cache_at', 0),
              patch.object(m, 'latest_release', side_effect=[pending, TimeoutError(), passed]) as check):
            self.assertEqual(m.check_updates(), pending)
            with self.assertRaises(TimeoutError):
                m.check_updates(force=True)
            self.assertEqual(self.worker.shared.read('latest.json'), pending)
            self.assertEqual(m.check_updates(), pending)
            self.assertEqual(m.check_updates(force=True), passed)
            self.assertEqual(self.worker.shared.read('latest.json'), passed)
            self.assertEqual(check.call_count, 3)

    def test_upgrade_stops_before_downloading_when_either_volume_is_low(self):
        for root in (self.project, Path('/docker')):
            def capacity(name):
                return volume(m.BUILD_FREE - 4096 if Path(name) == root else m.BUILD_FREE)
            with (self.subTest(root=root),
                  patch.object(m, 'latest_release', return_value={'commit': 'a' * 40, 'ready': True}),
                  patch.object(m.os, 'statvfs', side_effect=capacity),
                  patch.object(subprocess, 'check_output', return_value='/docker\n'),
                  patch.object(self.worker, 'fetch_source') as fetch,
                  patch.object(self.worker, 'compose') as compose):
                job = m.enqueue('upgrade')
                self.worker.process(job)
                self.assertEqual(job['state'], 'failed')
                self.assertIn('GiB', job['error'])
                fetch.assert_not_called()
                compose.assert_not_called()
                self.assertFalse((self.state / 'apply.json').exists())

    def test_upgrade_rechecks_space_after_build_and_before_installing(self):
        # A build can fit initially but leave too little space for a safe rollout.
        for root in (self.project, Path('/docker')):
            def stat(name):
                if built.called and Path(name) == root:
                    return volume(m.APPLY_FREE - 4096)
                return volume(m.BUILD_FREE)

            with (self.subTest(root=root),
                  patch.object(m, 'latest_release', return_value={'commit': 'b' * 40, 'ready': True}),
                  patch.object(m.os, 'statvfs', side_effect=stat),
                  patch.object(subprocess, 'check_output', return_value='/docker'),
                  patch.object(self.worker, 'fetch_source', return_value=(self.project, {})),
                  patch.object(self.worker, 'build') as built,
                  patch.object(self.worker, 'validate'),
                  patch.object(self.worker, 'selectors'),
                  patch.object(self.worker, 'backup') as backup,
                  patch.object(self.worker, 'install_source') as install,
                  patch.object(self.worker, 'compose') as compose):
                job = m.enqueue('upgrade')
                self.worker.process(job)
                self.assertEqual(job['state'], 'failed')
                self.assertIn('GiB', job['error'])
                built.assert_called_once()
                backup.assert_not_called()
                install.assert_not_called()
                compose.assert_not_called()
                self.assertFalse((self.state / 'apply.json').exists())

    def test_low_space_or_redirected_destination_rejects_manual_snapshot(self):
        with (patch.object(self.worker, 'backup_traffic') as backup,
              patch.object(m.os, 'statvfs', return_value=volume(m.SNAPSHOT_FREE - 4096))):
            job = m.enqueue('snapshot')
            self.worker.process(job)
            self.assertEqual(job['state'], 'failed')
            self.assertFalse((self.state / 'manual-traffic').exists())
            backup.assert_not_called()
        outside = self.state.parent / 'outside'
        outside.mkdir()
        (self.state / 'manual-traffic').symlink_to(outside, target_is_directory=True)
        with (patch.object(self.worker, 'backup_traffic') as backup,
              patch.object(m.os, 'statvfs', return_value=volume(m.SNAPSHOT_FREE))):
            job = m.enqueue('snapshot')
            self.worker.process(job)
            self.assertEqual(job['state'], 'failed')
            backup.assert_not_called()
            self.assertFalse(list(outside.iterdir()))

    def test_manual_copy_reports_verified_metadata_immediately_and_survives_failed_retry(self):
        database = traffic_stats.TrafficStore(self.project / 'data/traffic.sqlite3')
        with database.connect() as db:
            db.executemany('INSERT INTO daily VALUES(?,?,?,?,?)', [
                ('2026-09-30', 'a', 'proxy', 123, 456),
                ('2026-10-01', 'b', 'proxy', 55, 66),
                ('2026-10-01', 'b', 'whatsapp', 0, 22)])
        exported = self.project / 'test.sqlite3'
        database.backup(exported)
        payload = exported.read_bytes()
        rollback = {'directory': str(self.state / 'backups/release-old')}
        self.worker.save_private('rollback.json', rollback)

        def transfer(args, *, stdout, **kwargs):
            self.assertEqual(args[:3], ['docker', 'exec', 'kindle-dashboard'])
            stdout.write(payload)
            return subprocess.CompletedProcess(args, 0)

        with (patch.object(m.os, 'statvfs', return_value=volume(m.SNAPSHOT_FREE)),
              patch.object(subprocess, 'run', side_effect=transfer),
              patch.object(self.worker, 'compose') as compose):
            job = m.enqueue('snapshot')
            self.worker.process(job)
            self.assertEqual(job['state'], 'success')
            path = self.state / 'manual-traffic/traffic.sqlite3'
            original = path.read_bytes()
            self.assertEqual(original, payload)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            meta = self.worker.private('traffic-snapshot.json')
            self.assertEqual(meta['kind'], 'manual')
            self.assertEqual((meta['days'], meta['rows'], meta['sizeBytes']), (2, 3, len(original)))
            self.assertEqual((meta['firstDay'], meta['lastDay']), ('2026-09-30', '2026-10-01'))
            self.assertEqual(m.overview()['worker']['trafficBackup'], meta)
            self.assertEqual(worker.Worker(self.project, self.state, m).info['trafficBackup'], meta)
            payload = b'incomplete output'
            retry = m.enqueue('snapshot')
            self.worker.process(retry)
            self.assertEqual(retry['state'], 'failed')
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(self.worker.private('traffic-snapshot.json'), meta)
            self.assertEqual(self.worker.private('rollback.json'), rollback)
            self.assertEqual(list(path.parent.iterdir()), [path])
            compose.assert_not_called()

    def test_no_space_during_job_reporting_releases_worker_even_if_logging_fails(self):
        job = m.enqueue('snapshot')
        full = OSError(errno.ENOSPC, 'no space left on device')
        with (patch.object(self.worker.shared, 'write', side_effect=full),
              patch.object(self.worker.shared, 'append_log', side_effect=full) as log):
            try:
                self.worker.process(job)
            except OSError as error:
                self.assertEqual(error.errno, errno.ENOSPC)
            log.assert_called()
        self.assertFalse(self.worker.info['busy'])
        self.assertIsNone(self.worker.job)
        self.assertNotIn('job', self.worker.info)
        self.worker.publish_result()
        stored = self.worker.shared.read(job['id'] + '.json', section='jobs')
        self.assertEqual(stored['state'], 'failed')
        self.assertEqual(m.overview()['worker']['lastJob'], job['id'])
        self.assertNotEqual(m.enqueue('snapshot')['id'], job['id'])

    def test_worker_retries_only_the_result_after_successful_snapshot(self):
        # Allow the copy but simulate ENOSPC on the first result write.
        m.set_auto_sync(False)
        job = m.enqueue('snapshot')
        name = job['id'] + '.json'
        original_write = self.worker.shared.write
        failures = []

        def write(filename, payload, *args):
            if filename == name and payload['state'] == 'success' and not failures:
                failures.append(filename)
                raise OSError(errno.ENOSPC, 'no space left on device')
            original_write(filename, payload, *args)

        with (patch.object(self.worker.shared, 'write', side_effect=write),
              patch.object(self.worker, 'snapshot') as snapshot,
              patch.object(threading.Thread, 'start'),
              patch.object(self.worker.stop, 'wait'),
              patch.object(self.worker.stop, 'is_set', side_effect=[False, False, True]),
              patch.object(os, 'execv') as restart):
            self.worker.loop()
            restart.assert_not_called()
            snapshot.assert_called_once_with()
        self.assertEqual(failures, [name])
        self.assertEqual(self.worker.shared.read(name, section='jobs')['state'], 'success')
        self.assertEqual(m.overview()['worker']['lastJob'], job['id'])

    def test_manual_snapshot_does_not_restart_worker_or_reload_services(self):
        job = m.enqueue('snapshot')
        with (patch.object(self.worker, 'snapshot') as snapshot,
              patch.object(threading.Thread, 'start'),
              patch.object(self.worker.stop, 'is_set', side_effect=[False, True]),
              patch.object(os, 'execv') as restart):
            self.worker.loop()
            snapshot.assert_called_once_with()
            restart.assert_not_called()
        self.assertEqual(self.worker.shared.read(job['id'] + '.json', section='jobs')['state'], 'success')

    def test_apply_failure_rolls_back_even_if_logs_and_progress_cannot_be_written(self):
        backup = self.state / 'backups' / 'previous'
        (backup / 'source').mkdir(parents=True)
        (backup / 'source/app.py').write_text('old version')
        (backup / 'release.json').write_text(json.dumps({'commit': 'a' * 40}))
        self.worker.save_private('rollback.json', {'directory': str(backup)})
        job = m.enqueue('upgrade')
        original_write = self.worker.shared.write
        failures = set()
        installing = False

        def install(*_):
            nonlocal installing
            installing = True
            (self.project / 'app.py').write_text('partial install')
            raise RuntimeError('installation interrupted')

        def append(*_):
            if installing:
                failures.add('log')
                raise OSError(errno.ENOSPC, 'log full')

        def write(name, data, section=None):
            if installing and section == 'jobs' and data['state'] == 'running':
                failures.add('progress')
                raise OSError(errno.ENOSPC, 'progress full')
            original_write(name, data, section)

        with (patch.object(m, 'latest_release', return_value={'commit': 'b' * 40, 'ready': True}),
              patch.object(m.os, 'statvfs', return_value=volume(m.BUILD_FREE)),
              patch.object(subprocess, 'check_output', return_value='/docker'),
              patch.object(self.worker, 'fetch_source', return_value=(self.project, {})),
              patch.object(self.worker, 'build', return_value={}),
              patch.object(self.worker, 'validate'),
              patch.object(self.worker, 'selectors'),
              patch.object(self.worker, 'backup'),
              patch.object(self.worker, 'install_source', side_effect=install),
              patch.object(self.worker.shared, 'append_log', side_effect=append),
              patch.object(self.worker.shared, 'write', side_effect=write),
              patch.object(self.worker, 'compose') as compose,
              patch.object(self.worker, 'health') as health):
            self.worker.process(job)
            self.assertEqual(failures, {'log', 'progress'})
            self.assertTrue(m.overview()['worker']['logError'])
            self.assertEqual(job['state'], 'failed')
            self.assertIn('installation interrupted', job['error'])
            self.assertEqual((self.project / 'app.py').read_text(), 'old version')
            self.assertFalse(self.worker.private('apply.json')['pending'])
            self.assertEqual(self.worker.private('current.json')['commit'], 'a' * 40)
            compose.assert_called_once()
            self.assertEqual(compose.call_args.kwargs['extra'], backup / 'images.json')
            health.assert_called_once_with()
            # Only rollback may proceed without a durable job progress marker.
            self.worker.job = {'id': 'c' * 32}
            with self.assertRaisesRegex(OSError, 'progress full'):
                self.worker.stage('normal progress')

    def test_backup_rechecks_project_capacity_before_tagging_or_replacing_rollback(self):
        (self.project / 'proxy').mkdir()
        previous = {'directory': str(self.state / 'backups' / 'old'), 'commit': 'a' * 40}
        self.worker.save_private('rollback.json', previous)
        self.worker.job = {'id': 'b' * 32}
        images = [{'Name': '/' + name, 'Image': 'image-' + name} for name in worker.CONTAINERS.values()]

        def capacity(root):
            if copied.called and Path(root) == self.project:
                return volume(m.APPLY_FREE - 4096)
            return volume(m.BUILD_FREE)

        with (patch.object(self.worker, 'backup_traffic', return_value={'days': 4}) as copied,
              patch.object(m.os, 'statvfs', side_effect=capacity),
              patch.object(subprocess, 'check_output', return_value=json.dumps(images)),
              patch.object(self.worker, 'run') as run):
            with self.assertRaisesRegex(RuntimeError, 'GiB'):
                self.worker.backup({})
            copied.assert_called_once()
            run.assert_not_called()
        self.assertEqual(self.worker.private('rollback.json'), previous)
        self.assertEqual(list((self.state/'backups').glob('release-*')), [])
        self.assertIsNone(self.worker.private('traffic-snapshot.json'))
