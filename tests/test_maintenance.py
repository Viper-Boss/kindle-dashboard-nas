from contextlib import closing
from pathlib import Path
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import maintenance


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=maintenance.SharedStore(self.root)

    def test_atomic_queue_and_strict_actions(self):
        with patch.object(maintenance,'DATA_ROOT',self.root):
            self.store.write('status.json',{'heartbeat':__import__('time').time(),'busy':False})
            job=maintenance.enqueue('upgrade')
            self.assertEqual(self.store.read(job['id']+'.json',section='jobs')['kind'],'upgrade')
            with self.assertRaises(ValueError):maintenance.enqueue('rm -rf /')
            with self.assertRaises(ValueError):maintenance.enqueue('rollback')

    @unittest.skipUnless(hasattr(os,'O_NOFOLLOW'),'Linux directory-fd safety')
    def test_symlinks_cannot_escape_worker_data_directory(self):
        outside=self.root/'outside';outside.mkdir()
        (self.root/'maintenance').symlink_to(outside,target_is_directory=True)
        with self.assertRaises(OSError):self.store.write('status.json',{'secret':'no'})
        self.assertFalse((outside/'status.json').exists())

    @unittest.skipUnless(hasattr(os,'O_NOFOLLOW'),'Linux directory-fd safety')
    def test_job_file_symlink_is_rejected(self):
        self.store.write('status.json',{})
        private=self.root/'private';private.write_text('{"secret":1}')
        (self.root/'maintenance/settings.json').symlink_to(private)
        with self.assertRaises(OSError):self.store.read('settings.json')
        self.assertEqual(private.read_text(),'{"secret":1}')

    def test_checks_gate_the_exact_main_commit(self):
        sha='a'*40
        commit={'sha':sha,'commit':{'tree':{'sha':'b'*40},'message':'update','committer':{'date':'2026-11-02T00:00:00Z'}}}
        runs={'workflow_runs':[{'path':'.github/workflows/security.yml','head_sha':sha,'head_branch':'main','conclusion':'failure'}]}
        with patch.object(maintenance,'api',side_effect=[commit,runs]):self.assertFalse(maintenance.latest_release()['ready'])
        runs['workflow_runs'][0]['conclusion']='success'
        with patch.object(maintenance,'api',side_effect=[commit,runs]):self.assertTrue(maintenance.latest_release()['ready'])

    def test_github_download_falls_back_on_transport_failure(self):
        import urllib.error
        with patch.object(maintenance.urllib.request,'build_opener') as opener,patch.object(maintenance.urllib.request,'urlopen',return_value='proxy-response') as proxy:
            opener.return_value.open.side_effect=urllib.error.URLError('TLS EOF')
            self.assertEqual(maintenance.open_url('https://api.github.com/anything'),'proxy-response')
            proxy.assert_called_once()

    def test_github_permission_and_rate_limit_failures_are_not_retried(self):
        import urllib.error
        with patch.object(maintenance.urllib.request,'build_opener') as opener,patch.object(maintenance.urllib.request,'urlopen') as proxy:
            failure = urllib.error.HTTPError('https://api.github.com', 403, 'rate limit', {}, None)
            self.addCleanup(failure.close)
            opener.return_value.open.side_effect = failure
            with self.assertRaises(urllib.error.HTTPError):maintenance.open_url('https://api.github.com/anything')
            proxy.assert_not_called()

    def test_log_budget_rotates_and_switch_disables_recording(self):
        with patch.object(maintenance,'MEBIBYTE',1024):
            self.store.write('log-settings.json',{'enabled':True,'maxMB':20})
            self.store.append_log('a'*32,'a'*4000)
            self.store.append_log('b'*32,'b'*4000)
            files=list((self.root/'maintenance/logs').glob('*.log'))
            self.assertLessEqual(sum(p.stat().st_size for p in files),5*1024)
            self.store.append_log('b'*32,'x'*9000)
            self.assertLessEqual(sum(p.stat().st_size for p in (self.root/'maintenance/logs').glob('*.log')),5*1024)
            before=self.store.log('b'*32)
            self.store.write('log-settings.json',{'enabled':False,'maxMB':20})
            self.store.append_log('b'*32,'must not be recorded')
            self.assertEqual(self.store.log('b'*32),before)
        for value in [{'enabled':'false','maxMB':100},{'enabled':True,'maxMB':19},{'enabled':True,'maxMB':501},{'enabled':True,'maxMB':True}]:
            with self.assertRaises(ValueError):maintenance.validate_log_settings(value)

    def test_component_inventory_keeps_proxy_versions_visible_when_offline(self):
        import proxy_admin
        with patch.object(proxy_admin,'api',side_effect=OSError('offline')),patch.object(maintenance.urllib.request,'build_opener',side_effect=OSError('offline')):
            versions=maintenance.components()
        self.assertIn('Mihomo',versions);self.assertIn('Telegram / WhatsApp 转发',versions)
        self.assertIsNone(versions['Mihomo']);self.assertIsNone(versions['Telegram / WhatsApp 转发'])

    def test_auto_sync_switch_is_a_boolean(self):
        with patch.object(maintenance,'DATA_ROOT',self.root):
            with self.assertRaises(ValueError):maintenance.set_auto_sync('false')
            self.assertFalse(maintenance.set_auto_sync(False)['autoSync'])


class WorkerInputTests(unittest.TestCase):
    def worker_module(self):
        spec=importlib.util.spec_from_file_location('worker',ROOT/'scripts/maintenance_worker.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module

    def traffic_fixture(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        project = root/'project'
        (project/'data').mkdir(parents=True)
        (project/'.env').write_text('')
        module = self.worker_module()
        with patch.dict(os.environ):
            worker = module.Worker(project, root/'private', maintenance)
        return module, worker, project/'data/traffic.sqlite3'

    def test_traffic_backup_executes_command_and_restores_live_wal(self):
        import sqlite3
        import subprocess
        import traffic_stats
        module, worker, db = self.traffic_fixture()
        traffic_stats.TrafficStore(db)
        stale = db.parent/'maintenance-traffic-backup.sqlite3'
        stale.write_bytes(b'stale')
        run = subprocess.run
        def local(args, **kwargs):
            self.assertEqual(args[:-1], ['docker','exec','kindle-dashboard','python','-c'])
            # Run the real command with only the network collector replaced.
            prelude = 'import traffic_stats; traffic_stats.collect_once = lambda: None\n'
            return run([sys.executable, '-c', prelude + args[-1]], cwd=ROOT,
                       env=dict(os.environ, TRAFFIC_DB=str(db)), **kwargs)
        live = sqlite3.connect(db)
        try:
            live.execute("INSERT INTO daily VALUES('2026-01-01','local','proxy',123,456)")
            live.commit()
            self.assertTrue(Path(str(db)+'-wal').exists())
            with patch.object(module.subprocess, 'run', side_effect=local):
                worker.backup_traffic(worker.state)
            live.execute('DELETE FROM daily')
            live.commit()
        finally:
            live.close()
        result = worker.state/'traffic.sqlite3'
        self.assertEqual(result.stat().st_mode & 0o777, 0o600)
        restored = sqlite3.connect(result)
        try:
            self.assertEqual(restored.execute('PRAGMA quick_check').fetchone(), ('ok',))
            self.assertEqual(restored.execute('SELECT upload,download FROM daily').fetchall(), [(123,456)])
        finally:
            restored.close()
        self.assertEqual(stale.read_bytes(), b'stale')

    def test_traffic_backup_rejects_missing_corrupt_and_failed_snapshots(self):
        import subprocess
        module, worker, db = self.traffic_fixture()
        db.write_bytes(b'existing')
        for status, data in [(0,b''), (0,b'corrupt'), (1,b'partial'), (42,b'')]:
            def fake(args, stdout, **kwargs):
                stdout.write(data)
                return subprocess.CompletedProcess(args, status)
            with patch.object(module.subprocess, 'run', side_effect=fake):
                with self.assertRaisesRegex(RuntimeError, '流量备份'):
                    worker.backup_traffic(worker.state)
            self.assertEqual(list(worker.state.iterdir()), [])
        db.unlink()
        with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([],42)):
            worker.backup_traffic(worker.state)
        self.assertEqual(list(worker.state.iterdir()), [])

    def test_traffic_backup_failure_blocks_upgrade_before_replacing_previous_rollback(self):
        module, worker, db = self.traffic_fixture()
        (worker.project/'proxy').mkdir()
        worker.job = {'id':'a'*32}
        previous = {'directory':str(worker.state/'backups/previous')}
        worker.save_private('rollback.json', previous)
        with (patch.object(worker,'backup_traffic',side_effect=RuntimeError('backup failed')),
              patch.object(worker,'compose') as compose):
            with self.assertRaisesRegex(RuntimeError, 'backup failed'):
                worker.backup({})
            compose.assert_not_called()
        self.assertEqual(worker.private('rollback.json'), previous)
        self.assertFalse((worker.state/'apply.json').exists())

    def test_source_archive_cannot_overwrite_runtime_secrets(self):
        module=self.worker_module()
        for name in ['.env','mtproto/config.py','proxy/config.yaml','data/traffic.sqlite3','../etc/passwd','/etc/passwd','.git/config']:
            self.assertFalse(module.allowed_source(name),name)
        for name in ['app.py','proxy/config.example.yaml','mtproto/traffic_accounting.py']:
            self.assertTrue(module.allowed_source(name),name)

    def test_source_backup_and_install_do_not_follow_proxy_symlinks(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);project=root/'project';(project/'proxy').mkdir(parents=True)
            private=root/'private';private.write_text('host-private')
            link=project/'proxy/config.example.yaml';link.symlink_to(private)
            with self.assertRaises(OSError):module.read_source(project,'proxy/config.example.yaml')
            module.write_source(project,'proxy/config.example.yaml',b'safe-template',0o644)
            self.assertEqual(private.read_text(),'host-private')
            self.assertFalse(link.is_symlink());self.assertEqual(link.read_text(),'safe-template')

    def test_failed_ci_does_not_build_or_change_services(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            with patch.object(worker,'run') as run,patch.object(maintenance,'latest_release',return_value={'ready':False,'commit':'a'*40}):
                worker.process({'id':'a'*32,'kind':'upgrade','state':'queued','requestedAt':'2026-11-02T00:00:00Z'})
                run.assert_not_called()
                result=worker.shared.read('a'*32+'.json',section='jobs')
                self.assertEqual(result['state'],'failed')
            with self.assertRaises(ValueError):worker.process({'id':'b'*32,'kind':'upgrade','state':'queued','requestedAt':'now','command':'anything'})

    def test_worker_restart_keeps_rollback_button_available(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            self.assertFalse(worker.info['rollbackAvailable'])
            worker.save_private('rollback.json',{'directory':str(root/'private/backups/previous')})
            restarted=module.Worker(project,root/'private',maintenance)
            self.assertTrue(restarted.info['rollbackAvailable'])

    def test_build_tries_direct_then_existing_proxy_without_disabling_tls(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            command=['docker','build','--build-arg','HTTPS_PROXY=http://proxy:7890','.']
            with patch.object(worker,'run',side_effect=[RuntimeError('transport failed'),None]) as run:
                worker.run_network(command,env={'HTTPS_PROXY':'http://proxy:7890'})
            self.assertEqual(run.call_args_list[0].args[0][3],'HTTPS_PROXY=')
            self.assertEqual(run.call_args_list[0].kwargs['env']['NO_PROXY'],'*')
            self.assertEqual(run.call_args_list[1].args[0],command)
            self.assertNotIn('insecure',repr(run.call_args_list).lower())

    def test_interrupted_jobs_are_released_and_partial_apply_triggers_rollback(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            worker.shared.write('a'*32+'.json',{'id':'a'*32,'state':'running'},'jobs')
            worker.save_private('apply.json',{'pending':True})
            def restore():worker.save_private('apply.json',{'pending':False})
            with patch.object(worker,'rollback',side_effect=restore) as rollback:
                worker.recover_interrupted();rollback.assert_called_once()
            self.assertEqual(worker.shared.read('a'*32+'.json',section='jobs')['state'],'failed')
            self.assertFalse(worker.private('apply.json')['pending'])

    def test_logging_job_applies_bounded_docker_options_without_touching_history(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            (project/'data').mkdir();(project/'data/traffic.sqlite3').write_bytes(b'keep-history')
            worker=module.Worker(project,root/'private',maintenance)
            job={'id':'c'*32,'kind':'logs','state':'queued','requestedAt':'now','logSettings':{'enabled':True,'maxMB':80}}
            with patch.object(worker,'run'),patch.object(worker,'compose'),patch.object(worker,'health'),patch.object(worker,'selectors',return_value={}):
                worker.process(job)
            self.assertEqual(job['state'],'success')
            self.assertEqual(worker.shared.read('log-settings.json'),{'enabled':True,'maxMB':80})
            override=worker.private('logging-override.json')
            self.assertEqual(override['services']['mihomo']['logging']['options'],{'max-size':str(10*1024*1024),'max-file':'2'})
            self.assertEqual((project/'data/traffic.sqlite3').read_bytes(),b'keep-history')
            bad=dict(job,state='queued',logSettings={'enabled':False,'maxMB':1})
            self.assertFalse(worker.valid_request(bad))

    def test_failed_log_configuration_restores_previous_policy(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            job={'id':'d'*32,'kind':'logs','state':'queued','requestedAt':'now','logSettings':{'enabled':False,'maxMB':20}}
            with patch.object(worker,'run'),patch.object(worker,'compose',side_effect=[RuntimeError('config rejected'),None]),patch.object(worker,'health'),patch.object(worker,'selectors',return_value={}):
                worker.process(job)
            self.assertEqual(job['state'],'failed')
            self.assertEqual(worker.shared.read('log-settings.json'),{'enabled':True,'maxMB':100})
            self.assertFalse((worker.state/'logging-override.json').exists())
            self.assertFalse(worker.private('logging-pending.json')['pending'])

    def test_legacy_rollback_cannot_reenable_old_credentials_after_account_change(self):
        module=self.worker_module()
        import sqlite3
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';(project/'data').mkdir(parents=True);(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            (project/'app.py').write_text('new-app')
            with closing(sqlite3.connect(project/'data/auth.sqlite3')) as db, db:
                db.execute('CREATE TABLE account(id INTEGER PRIMARY KEY)');db.execute('INSERT INTO account VALUES(1)')
            worker=module.Worker(project,root/'private',maintenance)
            backup=worker.state/'backups/old';(backup/'source').mkdir(parents=True)
            (backup/'source/app.py').write_text('legacy-app')
            worker.save_private('rollback.json',{'directory':str(backup)})
            self.assertFalse(worker.rollback_available())
            with patch.object(worker,'compose') as compose:
                with self.assertRaises(ValueError):worker.rollback()
                compose.assert_not_called()
            self.assertEqual((project/'app.py').read_text(),'new-app')

    def test_rollback_preserves_history_and_pauses_auto_sync(self):
        module=self.worker_module()
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ):
            root=Path(folder);project=root/'project';project.mkdir();(project/'.env').write_text('ADMIN_PASSWORD=test-password\n')
            worker=module.Worker(project,root/'private',maintenance)
            data=project/'data';data.mkdir();(data/'traffic.sqlite3').write_bytes(b'preserved-history')
            (project/'app.py').write_text('new-version')
            backup=worker.state/'backups'/'old';(backup/'source').mkdir(parents=True)
            (backup/'source/app.py').write_text('old-version');(backup/'images.json').write_text('{}');(backup/'release.json').write_text('{"commit":"old"}')
            worker.save_private('rollback.json',{'directory':str(backup)})
            with patch.object(worker,'compose'),patch.object(worker,'health'):
                worker.rollback()
            self.assertEqual((project/'app.py').read_text(),'old-version')
            self.assertEqual((data/'traffic.sqlite3').read_bytes(),b'preserved-history')
            self.assertFalse(worker.shared.read('settings.json')['autoSync'])


if __name__=='__main__':unittest.main()
