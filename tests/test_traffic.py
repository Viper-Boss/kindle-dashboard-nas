import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'mtproto'))
import traffic_stats
import traffic_accounting as relay


class TrafficStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'traffic.db';self.store=traffic_stats.TrafficStore(self.path)
        self.day=datetime.now(traffic_stats.ZONE).date().isoformat()

    def report(self, epoch='a', up=100, down=200, client='192.168.1.8', day=None, service='proxy'):
        return {'epoch':epoch,'clients':[dict(day=day or self.day,client=client,service=service,upload=up,download=down)]}

    def test_client_and_service_filters_apply_to_all_breakdowns_but_not_global_cards(self):
        self.store.ingest('core', self.report())
        self.store.ingest('relay', self.report(service='telegram', up=10, down=20))
        self.store.ingest('relay', self.report(service='whatsapp', up=4, down=5))
        self.store.ingest('relay', self.report(service='whatsapp', up=2, down=3, client='192.168.1.9'))
        self.store.alias('192.168.1.8', 'Kindle')
        result = self.store.summary('day', self.day[:7], client='192.168.1.8', service='whatsapp')
        self.assertEqual(result['service'], 'whatsapp')
        self.assertEqual(result['totals'], {'upload': 4, 'download': 5})
        self.assertEqual(result['series'], [{'bucket': self.day, 'upload': 4, 'download': 5}])
        self.assertEqual(result['services'], [{'service': 'whatsapp', 'upload': 4, 'download': 5}])
        self.assertEqual([(r['id'], r['label'], r['upload'], r['download']) for r in result['clients']],
                         [('192.168.1.8', 'Kindle', 4, 5)])
        for key in ('today', 'month', 'year'):
            self.assertEqual(result['cards'][key], {'upload': 116, 'download': 228})
        both = self.store.summary('month', self.day[:4], service='whatsapp')
        self.assertEqual(both['series'], [{'bucket': self.day[:7], 'upload': 6, 'download': 8}])
        empty = self.store.summary('year', client='192.168.1.9', service='telegram')
        self.assertEqual(empty['totals'], {'upload': 0, 'download': 0})
        for key in ('clients', 'services', 'series'):
            self.assertEqual(empty[key], [])
        for bad_service in ('other', '', 'WhatsApp'):
            with self.subTest(service=bad_service), self.assertRaises(ValueError):
                self.store.summary(service=bad_service)

    def test_seven_day_overview_crosses_new_year_and_ranks_only_today(self):
        # Shortly after midnight in Shanghai, the UTC date is still the previous day.
        with patch.object(traffic_stats, 'datetime') as clock:
            clock.now.return_value = datetime(2026, 1, 2, 0, 3, tzinfo=traffic_stats.ZONE)
            for day in ('2025-12-26', '2025-12-27', '2025-12-31', '2026-01-01'):
                self.store.ingest('core', self.report(day=day))
            for i, up in enumerate((9, 9, 7, 4, 1), start=1):
                self.store.ingest('core', self.report(client=f'192.168.1.{i}', day='2026-01-02', up=up, down=1))
            self.store.ingest('relay', self.report(client='192.168.1.5', day='2026-01-02',
                                                   service='telegram', up=1, down=10))
            self.store.alias('192.168.1.5', 'Phone')
            report = self.store.overview()
            clock.now.assert_called_with(traffic_stats.ZONE)
        self.assertEqual([(r['day'], r['upload'], r['download']) for r in report['days']], [
            ('2025-12-27', 100, 200), ('2025-12-28', None, None), ('2025-12-29', None, None),
            ('2025-12-30', None, None), ('2025-12-31', 100, 200), ('2026-01-01', 100, 200),
            ('2026-01-02', 31, 15)])
        self.assertEqual([(r['id'], r['total']) for r in report['leaders']], [
            ('192.168.1.5', 13), ('192.168.1.1', 10), ('192.168.1.2', 10), ('192.168.1.3', 8)])
        self.assertEqual(report['leaders'][0]['label'], 'Phone')

    def test_simultaneous_identical_reports_charge_bytes_once(self):
        barrier = threading.Barrier(6, timeout=10)
        report = self.report()

        def post(_):
            barrier.wait()
            return self.store.ingest('core', report)

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sorted(pool.map(post, range(6))), [0, 0, 0, 0, 0, 300])
        self.assertEqual(self.store.summary('year')['totals'], {'upload': 100, 'download': 200})

    def test_read_snapshots_do_not_mix_an_intervening_commit_into_breakdowns(self):
        self.store.ingest('core', self.report())
        writer = traffic_stats.TrafficStore(self.path)
        connect = self.store.connect

        @contextmanager
        def write_after_first_daily_query():
            with connect() as db:
                wrote = False

                def execute(sql, *args):
                    nonlocal wrote
                    cursor = db.execute(sql, *args)
                    if not wrote and 'from daily' in sql.lower():
                        writer.ingest('core', self.report(up=updated))
                        wrote = True
                    return cursor

                yield Mock(execute=execute)
                self.assertTrue(wrote)

        updated = 150
        with patch.object(self.store, 'connect', write_after_first_daily_query):
            report = self.store.summary()
        for entry in (report['totals'], report['series'][0], report['clients'][0],
                      report['services'][0], report['cards']['today']):
            self.assertEqual(entry['upload'], 100)
        updated = 300
        with patch.object(self.store, 'connect', write_after_first_daily_query):
            overview = self.store.overview()
        self.assertEqual(overview['days'][-1]['upload'], 150)
        self.assertEqual(overview['leaders'][0]['total'], 350)
        self.assertEqual(self.store.overview()['leaders'][0]['total'], 500)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'collector runs in Linux containers')
    def test_collector_locks_separate_file_through_sampling_and_releases_on_error(self):
        import fcntl
        lock_path = Path(str(self.path) + '.collect.lock')

        def interrupted_sample(store, _):
            with lock_path.open('rb') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise RuntimeError('interrupted sample')

        with patch.object(traffic_stats, 'TrafficStore', return_value=self.store), \
                patch.object(traffic_stats, '_collect_locked', interrupted_sample), \
                self.assertRaisesRegex(RuntimeError, 'interrupted sample'):
            traffic_stats.collect_once()
        with lock_path.open('rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_repeated_snapshots_and_restarts_do_not_double_count(self):
        self.store.ingest('core',self.report())
        self.store.ingest('core',self.report())
        self.store=traffic_stats.TrafficStore(self.path)
        self.store.ingest('core',self.report(up=150,down=300))
        self.store.ingest('core',self.report(epoch='b',up=20,down=40))
        result=self.store.summary('year')
        self.assertEqual(result['totals'],{'upload':170,'download':340})
        self.assertEqual(sum(x['upload'] for x in result['clients']),170)

    def test_day_month_year_boundaries_and_counter_rollback(self):
        for day in ['2025-12-31','2026-01-01']:
            self.store.ingest('core',self.report(day=day))
        self.store.ingest('core',self.report(day='2026-01-01',up=10,down=20))
        self.store.ingest('core',self.report(day='2026-01-01',up=15,down=30))
        self.assertEqual(self.store.summary('month','2025')['totals']['upload'],100)
        self.assertEqual(self.store.summary('day','2026-01')['totals']['download'],210)
        self.assertEqual(self.store.summary('year')['totals']['upload'],205)

    def test_internal_relay_is_excluded_and_original_client_is_counted(self):
        self.store.ingest('core',self.report(client='172.18.0.3'),excluded={'172.18.0.3'})
        self.store.ingest('relay',self.report(service='whatsapp'))
        result=self.store.summary('year')
        self.assertEqual(result['totals'],{'upload':100,'download':200})
        self.assertEqual(result['clients'][0]['id'],'192.168.1.8')

    def test_collector_excludes_dashboard_relay_probes_and_double_counted_core_traffic(self):
        # Core sees the relay's address, but only the relay knows the original client.
        core = self.report(client='172.18.0.3')
        core['clients'] += self.report(client='172.18.0.2', up=5, down=6)['clients']
        forwarded = self.report(service='whatsapp')
        forwarded['clients'] += self.report(service='whatsapp', client='172.18.0.2')['clients']
        response = io.BytesIO(json.dumps({'clientTraffic': forwarded}).encode())
        admin = Mock()
        admin.api.return_value = core
        addresses = {'mtproto': {'172.18.0.3'}, 'nas-mtproto': set(), 'dashboard': {'172.18.0.2'}}
        with patch.object(traffic_stats, '_addresses', addresses.__getitem__), \
                patch.object(traffic_stats.socket, 'gethostname', return_value='dashboard'), \
                patch.object(traffic_stats.urllib.request, 'build_opener') as opener, \
                patch.object(traffic_stats, '_status', {}) as status:
            opener.return_value.open.return_value = response
            traffic_stats._collect_locked(self.store, admin)
            self.assertEqual(status['errors'], {})
        totals = self.store.summary('year')
        self.assertEqual(totals['totals'], {'upload': 105, 'download': 206})
        self.assertEqual([(row['id'], row['upload']) for row in totals['clients']],
                         [('192.168.1.8', 100), ('server:dashboard', 5)])
        self.assertEqual([r['id'] for r in self.store.summary(service='whatsapp')['clients']], ['192.168.1.8'])

    def test_idle_source_is_not_recharged_when_other_source_is_active(self):
        old=(datetime.now(traffic_stats.ZONE).date()-timedelta(days=90)).isoformat()
        self.store.ingest('relay',self.report(day=old,service='telegram'))
        for _ in range(3):
            self.store.ingest('core',self.report())
            self.store.ingest('relay',self.report(day=old,service='telegram'))
        self.assertEqual(self.store.summary('year')['totals']['upload'],200)

    def test_alias_filter_and_online_backup(self):
        self.store.ingest('core',self.report())
        self.store.alias('192.168.1.8','客厅 Kindle')
        result=self.store.summary('year',client='192.168.1.8')
        self.assertEqual(result['clients'][0]['label'],'客厅 Kindle')
        target=Path(self.temp.name)/'backup.db';self.store.backup(target)
        self.assertEqual(traffic_stats.TrafficStore(target).summary('year')['totals'],result['totals'])

    def test_invalid_counters_and_names_cannot_pollute_history(self):
        report=self.report();report['clients'][0]['upload']=-1
        self.store.ingest('core',report)
        self.store.ingest('core',self.report(client='../../private'))
        self.assertEqual(self.store.summary('year')['totals']['upload'],0)
        with self.assertRaises(ValueError):self.store.summary('bad')


class RelayAccountingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        relay._rows.clear();relay._counts.clear();relay._last_day=''

    async def test_closed_short_flow_and_partial_read_are_retained(self):
        reader=asyncio.StreamReader();reader.feed_data(b'abc');reader.feed_eof()
        wrapped=relay.CountingReader(reader,'telegram','192.168.1.9')
        with self.assertRaises(asyncio.IncompleteReadError):await wrapped.readexactly(5)
        report=relay.snapshot()
        self.assertEqual(report['clients'][0]['upload'],3)
        self.assertEqual((await wrapped.read()),b'')
        self.assertEqual(relay.snapshot()['clients'][0]['upload'],3)

    async def test_relay_service_and_midnight_are_separate(self):
        t=datetime(2025,12,31,23,59,59,tzinfo=relay.ZONE).timestamp()
        relay.record('telegram','::ffff:192.168.1.9',upload=5,now=t)
        relay.record('whatsapp','192.168.1.9',download=7,now=t+1)
        rows=relay.snapshot()['clients']
        self.assertEqual({x['day'] for x in rows},{'2025-12-31','2026-01-01'})
        self.assertEqual({x['client'] for x in rows},{'192.168.1.9'})


if __name__=='__main__':unittest.main()
