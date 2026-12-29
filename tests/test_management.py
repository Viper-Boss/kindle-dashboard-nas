import io,json,sys,unittest
import sqlite3
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import management

class Handler:
    def __init__(self,path,method="GET",body=None,headers=None):
        self.path,self.command=path,method
        raw=json.dumps(body).encode() if body is not None else b""
        self.headers={"Host":"nas:8787","Content-Length":str(len(raw)),**(headers or {})}
        self.rfile,self.wfile=io.BytesIO(raw),io.BytesIO();self.response={}
    def send_response(self,code):self.code=code
    def send_header(self,key,value):self.response[key]=value
    def end_headers(self):pass

class ManagementTests(unittest.TestCase):
    def test_authentication_protects_all_feature_endpoints(self):
        for path in ["traffic/status","traffic/export","maintenance/overview","maintenance/status","maintenance/log?job=bad"]:
            h=Handler("/admin/"+path);management.handle(h,lambda headers:False)
            self.assertEqual(h.code,401);self.assertEqual(h.response["Cache-Control"],"no-store")
    def test_cross_origin_and_missing_csrf_header_are_rejected(self):
        for headers in [{},{"X-Requested-With":"KindleAdmin","Origin":"http://evil.example"}]:
            h=Handler("/admin/maintenance/job","POST",{"kind":"upgrade"},headers)
            with patch.object(management.maintenance,"enqueue") as enqueue:
                management.handle(h,lambda headers:True);self.assertEqual(h.code,403);enqueue.assert_not_called()
    def test_csv_formulas_are_escaped_and_counts_remain_numeric(self):
        h=Handler("/admin/traffic/export?kind=clients")
        data={"clients":[{"id":"192.168.1.2","label":" =HYPERLINK(1)","upload":3,"download":4}]}
        with patch.object(management.traffic_stats,"TrafficStore") as store:
            store.return_value.summary.return_value=data
            management.handle(h,lambda headers:True)
        self.assertEqual(h.code,200);self.assertTrue(h.wfile.getvalue().startswith(b"\xef\xbb\xbf"))
        self.assertIn("' =HYPERLINK(1)",h.wfile.getvalue().decode("utf-8-sig"))
        self.assertIn(",3,4,7",h.wfile.getvalue().decode("utf-8-sig"))
    def test_valid_upgrade_request_uses_only_fixed_job_kind(self):
        h=Handler("/admin/maintenance/job","POST",{"kind":"upgrade"},{"X-Requested-With":"KindleAdmin","Origin":"http://nas:8787"})
        with patch.object(management.maintenance,"enqueue",return_value={"id":"a"*32}) as enqueue:
            management.handle(h,lambda headers:True);enqueue.assert_called_once_with("upgrade")
        self.assertEqual(h.code,202)

    def test_overview_shows_worker_and_traffic_without_network_probes(self):
        handler = Handler('/admin/maintenance/overview')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commit = 'a' * 40
            (root / 'deployment.json').write_text(json.dumps({'commit': commit}))
            worker = {'heartbeat': time.time(), 'trafficBackup': {'days': 3}}
            management.maintenance.SharedStore(root).write('status.json', worker)
            database = management.traffic_stats.TrafficStore(root / 'traffic.sqlite3')
            with (patch.object(management.maintenance, 'DATA_ROOT', root),
                  patch.object(management.traffic_stats, 'TrafficStore', return_value=database),
                  patch.object(management.maintenance, 'components') as components,
                  patch.object(management.maintenance, 'api') as github):
                management.handle(handler, lambda _: True)
                components.assert_not_called()
                github.assert_not_called()
            self.assertEqual(handler.code, 200)
            overview = json.loads(handler.wfile.getvalue())
            self.assertEqual(overview['worker'], dict(worker, connected=True))
            self.assertEqual(overview['commit'], commit)
            self.assertEqual(len(overview['traffic']['days']), 7)
            self.assertIn('availableBytes', overview['storage'])

    def test_overview_keeps_storage_visible_when_traffic_database_is_unavailable(self):
        for error in (OSError('disk full'), sqlite3.OperationalError('database is locked')):
            handler = Handler('/admin/maintenance/overview')
            storage = {'availableBytes': 0, 'level': 'critical'}
            with (self.subTest(error=error),
                  patch.object(management.maintenance, 'overview', return_value={'storage': storage}),
                  patch.object(management.traffic_stats, 'TrafficStore', side_effect=error)):
                management.handle(handler, lambda _: True)
                self.assertEqual(handler.code, 200)
                self.assertEqual(handler.response['Cache-Control'], 'no-store')
                result = json.loads(handler.wfile.getvalue())
                self.assertEqual(result['storage'], storage)
                self.assertIsNone(result['traffic'])

    def test_snapshot_requires_login_and_same_origin_header(self):
        headers = {'X-Requested-With': 'KindleAdmin', 'Origin': 'http://nas:8787'}
        for logged_in, request_headers, code in (
            (False, headers, 401), (True, {}, 403),
            (True, dict(headers, Origin='https://other.invalid'), 403), (True, headers, 202),
        ):
            handler = Handler('/admin/maintenance/job', 'POST', {'kind': 'snapshot'}, request_headers)
            with (self.subTest(code=code, headers=request_headers),
                  patch.object(management.maintenance, 'enqueue', return_value={'id': 'a'*32}) as enqueue):
                management.handle(handler, lambda _: logged_in)
                self.assertEqual(handler.code, code)
                if code == 202:
                    enqueue.assert_called_once_with('snapshot')
                else:
                    enqueue.assert_not_called()
