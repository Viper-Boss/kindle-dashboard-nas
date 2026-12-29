import copy
import json
from pathlib import Path
import struct
import tempfile
import unittest
import urllib.parse
from unittest.mock import patch
import maintenance
import proxy_admin as pa
import service_watchdog as sw


class MemoryStore:
    def __init__(self):
        self.data = {}
    def read(self, name, default=None):
        return copy.deepcopy(self.data.get(name, default))
    def write(self, name, value):
        self.data[name] = copy.deepcopy(value)


class Core:
    def __init__(self):
        self.mode = 'rule'
        self.proxies = {n: {'type': 'Hysteria2', 'name': n} for n in ('A', 'B', 'C')}
        for name in sw.GROUPS.values():
            self.proxies[name] = {'type': 'Selector', 'now': 'A', 'all': ['A', 'B', 'C']}
        self.proxies[sw.PROBE_GROUP] = {'type': 'Selector', 'now': 'A', 'all': ['A', 'B', 'C'], 'hidden': True}
        self.writes, self.deleted = [], []

    def __call__(self, path, method='GET', data=None):
        if path == '/configs':
            return {'mode': self.mode}
        if path == '/providers/proxies':
            return {'providers': {}}
        if path == '/proxies':
            return {'proxies': copy.deepcopy(self.proxies)}
        if path == '/connections':
            return {'connections': [
                {'id': 'wa-old', 'chains': ['A', sw.GROUPS['whatsapp']]},
                {'id': 'tg', 'chains': ['A', sw.GROUPS['telegram']]},
                {'id': 'wa-new', 'chains': ['B', sw.GROUPS['whatsapp']]},
                {'id': 'general', 'chains': ['A', '数据屏代理']}]}
        if path.startswith('/connections/'):
            self.deleted.append(path.rsplit('/', 1)[1])
            return {}
        name = urllib.parse.unquote(path.split('/proxies/', 1)[1])
        if method == 'PUT':
            self.proxies[name]['now'] = data['name']
            self.writes.append((name, data['name']))
            return {}
        return copy.deepcopy(self.proxies[name])


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = MemoryStore()
        self.core = Core()
        self.now = 10000
        self.result = {'A': False, 'B': True, 'C': False}
        self.calls = []
        def tester(service):
            node = self.core.proxies[sw.PROBE_GROUP]['now']
            self.calls.append(node)
            return {'ok': self.result[node], 'checks': [], 'checkedAt': self.now}
        self.engine = sw.Watchdog(self.store, self.core, tester, lambda: self.now)

    def live_writes(self):
        return [x for x in self.core.writes if x[0] != sw.PROBE_GROUP]

    def run_one_iteration(self):
        self.engine.state['services']['telegram']['nextCheckAt'] = self.now + sw.INTERVAL
        with patch.object(self.engine, 'ensure_channel'), \
                patch.object(pa, 'whatsapp_info', return_value={'running': True}), \
                patch.object(self.engine.wake, 'wait', side_effect=lambda _: self.engine.stop_event.set()):
            self.engine.loop()
        self.assertEqual(self.engine.state['engineError'], '')

    def test_history_keeps_latest_sixty_samples_per_service_across_restart(self):
        self.result['A'] = True
        self.engine.check('whatsapp')
        times = []
        for _ in range(65):
            self.now += sw.INTERVAL
            times.append(self.now)
            self.engine.check('telegram')
        snapshot = self.engine.snapshot()['services']
        history = snapshot['telegram']['history']
        self.assertEqual([row['at'] for row in history], times[-60:])
        self.assertEqual(len(snapshot['whatsapp']['history']), 1)
        history[-1]['ok'] = False
        self.engine.save()
        restored = sw.Watchdog(self.store, self.core, self.engine.tester, lambda: self.now)
        saved = restored.snapshot()['services']['telegram']['history']
        self.assertEqual([row['at'] for row in saved], times[-60:])
        self.assertTrue(all(row['ok'] and row['node'] == 'A' for row in saved))

    def test_restore_discards_invalid_history_and_preserves_valid_samples(self):
        sample = {'node': 'A', 'at': self.now, 'ok': False, 'ms': None, 'checks': [True, False]}
        invalid = [None, 'old', {'ok': True}, {'at': 'yesterday', 'ok': False}, {'at': 1, 'ok': 1}]
        self.store.write('service-health.json', {'services': {'whatsapp': {'history': invalid + [sample]}}})
        restored = sw.Watchdog(self.store, self.core, self.engine.tester, lambda: self.now)
        self.assertEqual(restored.snapshot()['services']['whatsapp']['history'], [sample])

    def test_manual_change_during_live_probe_keeps_immediate_recheck_queued(self):
        self.engine.check('whatsapp')
        state = self.engine.state['services']['whatsapp']
        previous = copy.deepcopy(state['history'])
        self.engine.request('whatsapp')

        def switch_during_probe():
            pa.action({'action': 'select', 'group': sw.GROUPS['whatsapp'], 'node': 'B'})
            return {'ok': True, 'checks': []}

        self.engine.relay_tester = switch_during_probe
        with patch.object(pa, 'api', self.core), patch.object(sw, '_engine', self.engine):
            self.run_one_iteration()
        self.assertEqual(self.live_writes(), [(sw.GROUPS['whatsapp'], 'B')])
        self.assertEqual(self.engine.state['services']['telegram']['nextCheckAt'], self.now + sw.INTERVAL)
        self.assertEqual(state['phase'], 'waiting')
        self.assertEqual(state['nextCheckAt'], 0)
        self.assertEqual(state['failures'], 0)
        self.assertEqual(state['history'], previous)
        for key in ('result', 'relayResult', 'candidateResult', 'node', 'lastCheckAt'):
            self.assertIsNone(state.get(key), key)
        self.engine.relay_tester = lambda: {'ok': True, 'checks': []}
        self.engine.check('whatsapp')
        self.assertEqual([r['node'] for r in state['history']], ['A', 'B'])

    def test_late_probe_error_does_not_overwrite_user_pause(self):
        def pause_during_probe():
            self.engine.request('whatsapp', enabled=False)
            raise TimeoutError('old route timed out')

        self.engine.relay_tester = pause_during_probe
        self.run_one_iteration()
        state = self.engine.snapshot()['services']['whatsapp']
        self.assertEqual(state['phase'], 'disabled')
        self.assertEqual(state['history'], [])
        self.assertEqual(self.live_writes(), [])

    def test_manual_change_during_candidate_retest_discards_stale_result(self):
        tester = self.engine.tester

        def switch_during_retest(service):
            result = tester(service)
            if self.calls.count('B') == 2:
                self.core.proxies[sw.GROUPS[service]]['now'] = 'C'
                self.engine.manual_change(service)
            return result

        self.engine.tester = switch_during_retest
        for _ in range(sw.FAILURES):
            self.engine.check('telegram')
        state = self.engine.state['services']['telegram']
        self.assertEqual(self.core.proxies[sw.GROUPS['telegram']]['now'], 'C')
        self.assertEqual(self.live_writes(), [])
        self.assertEqual(state['phase'], 'waiting')
        self.assertIsNone(state.get('candidateResult'))
        self.assertEqual([r['node'] for r in state['history']], ['A'] * sw.FAILURES)

    def test_hourly_summary_uses_latest_target_sample_and_separates_timeout_from_untested(self):
        url = 'https://example.org/health'
        group = {'name': '自动选择', 'interval': 3600, 'url': url, 'lazy': False}
        root = Path(self.temp.name)
        (root / 'config.yaml').write_text(json.dumps({'proxy-groups': [group]}), encoding='utf-8')
        auto = {'all': list('ABCDEF'), 'now': 'A'}
        stamp = '2026-12-28T12:00:00+08:00'
        proxies = {'自动选择': auto, '数据屏代理': {'now': '自动选择'},
                   'A': {'history': [{'delay': 1}], 'extra': {url: {'history': [
                       {'delay': 2}, {'delay': 0, 'time': stamp}]}}},
                   'B': {'history': [{'delay': 1}, {'delay': 42}]},
                   'C': {'history': [{'delay': 18}]},
                   'D': {'history': [{'delay': 18}]},
                   'E': {'history': [{'delay': 80}]}}
        with patch.object(pa, 'ROOT', root):
            result = sw.hourly_summary(proxies)
            self.assertEqual(result['interval'], 3600)
            self.assertFalse(result['lazy'])
            self.assertTrue(result['generalFollowsAuto'])
            self.assertEqual((result['total'], result['tested'], result['available']), (6, 5, 4))
            self.assertEqual(result['latestSampleAt'], stamp)
            self.assertEqual(result['fastest'], [{'node': 'C', 'ms': 18}, {'node': 'D', 'ms': 18},
                                                 {'node': 'B', 'ms': 42}])
            self.assertEqual(result['currentDelay'], 0)
            auto['now'] = 'F'
            self.assertIsNone(sw.hourly_summary(proxies)['currentDelay'])
            auto['now'] = 'E'
            proxies['数据屏代理']['now'] = 'B'
            result = sw.hourly_summary(proxies)
            self.assertEqual(result['currentDelay'], 80)
            self.assertFalse(result['generalFollowsAuto'])

    def test_three_failures_and_two_candidate_successes_then_only_affected_sessions_close(self):
        self.engine.check('whatsapp')
        self.engine.check('whatsapp')
        self.assertEqual(self.live_writes(), [])
        self.engine.check('whatsapp')
        self.assertEqual(self.calls, ['A', 'A', 'A', 'B', 'B'])
        self.assertEqual(self.live_writes(), [(sw.GROUPS['whatsapp'], 'B')])
        self.assertEqual(self.core.deleted, ['wa-old'])
        self.assertEqual(self.core.proxies[sw.GROUPS['telegram']]['now'], 'A')
        state = self.engine.state['services']['whatsapp']
        self.assertEqual(state['failures'], 0)
        self.assertTrue(state['result']['ok'])

    def test_transient_failure_recovers_without_switch(self):
        self.engine.check('whatsapp')
        self.result['A'] = True
        self.engine.check('whatsapp')
        self.assertEqual(self.engine.state['services']['whatsapp']['failures'], 0)
        self.assertEqual(self.live_writes(), [])

    def test_working_whatsapp_relay_takes_precedence_over_isolated_node_probe(self):
        self.engine.relay_tester = lambda: {'ok': True, 'checks': []}
        self.engine.check('whatsapp')
        state = self.engine.state['services']['whatsapp']
        self.assertEqual(state['phase'], 'healthy')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live_writes(), [])

    def test_whatsapp_relay_only_failure_does_not_switch_healthy_node(self):
        self.result['A'] = True
        self.engine.relay_tester = lambda: {'ok': False, 'checks': [{'detail': 'media failed'}]}
        for _ in range(3):
            self.engine.check('whatsapp')
        state = self.engine.state['services']['whatsapp']
        self.assertEqual(state['phase'], 'relay-error')
        self.assertEqual(state['relayResult']['checks'][0]['detail'], 'media failed')
        self.assertTrue(state['result']['ok'])
        self.assertEqual([row['ok'] for row in state['history']], [False] * 3)
        self.assertEqual(self.live_writes(), [])

    def test_whatsapp_switch_waits_for_new_live_path_verification(self):
        self.engine.relay_tester = lambda: {'ok': False, 'durationMs': 222,
                                           'checks': [{'ok': True}, {'ok': False, 'detail': 'media failed'}]}
        for _ in range(3):
            self.engine.check('whatsapp')
        state = self.engine.state['services']['whatsapp']
        self.assertEqual(self.live_writes(), [(sw.GROUPS['whatsapp'], 'B')])
        self.assertEqual(state['phase'], 'waiting')
        self.assertEqual(self.calls, ['A', 'A', 'A', 'B', 'B'])
        self.assertEqual(state['history'], [{'node': 'A', 'at': self.now, 'ms': 222,
                                             'ok': False, 'checks': [True, False]}] * 3)
        self.engine.relay_tester = lambda: {'ok': True, 'checks': []}
        self.engine.check('whatsapp')
        self.assertEqual(state['phase'], 'healthy')
        self.assertEqual([r['node'] for r in state['history']], ['A', 'A', 'A', 'B'])
        self.assertTrue(state['history'][-1]['ok'])

    def test_switch_with_no_active_sessions_does_not_report_cleanup_failure(self):
        original = self.engine.api
        self.engine.api = lambda path, *a, **kw: {'connections': None} if path == '/connections' else original(path, *a, **kw)
        for _ in range(3):
            self.engine.check('whatsapp')
        self.assertEqual([e['kind'] for e in self.engine.state['events']], ['switch'])

    def test_cooldown_survives_restart_and_blocks_churn(self):
        state = self.engine.state['services']['whatsapp']
        state.update(node='A', failures=2, lastSwitchAt=self.now - 1)
        self.engine.save()
        restored = sw.Watchdog(self.store, self.core, self.engine.tester, lambda: self.now)
        restored.state['services']['whatsapp'].update(node='A', failures=2)
        restored.check('whatsapp')
        self.assertEqual(restored.state['services']['whatsapp']['phase'], 'cooldown')
        self.assertEqual(self.live_writes(), [])

    def test_no_healthy_candidate_keeps_live_route(self):
        self.result.update(B=False, C=False)
        self.engine.state['services']['telegram'].update(node='A', failures=2)
        self.engine.check('telegram')
        self.assertEqual(self.live_writes(), [])
        self.assertEqual(self.engine.state['services']['telegram']['phase'], 'unavailable')

    def test_candidate_must_pass_twice(self):
        calls = []
        def tester(service):
            n = self.core.proxies[sw.PROBE_GROUP]['now']
            calls.append(n)
            return {'ok': n == 'B' and calls.count('B') == 1, 'checks': []}
        self.engine.tester = tester
        self.engine.state['services']['telegram'].update(node='A', failures=2)
        self.engine.check('telegram')
        self.assertEqual(self.live_writes(), [])

    def test_exhausted_preferred_nodes_do_not_starve_remaining_candidates(self):
        for node in ['D','E','F','G','H']:
            self.core.proxies[node] = {'type':'Hysteria2','name':node}
            self.result[node] = node == 'H'
        self.result.update(B=False, C=False)
        self.core.proxies[sw.GROUPS['whatsapp']]['all'] = list('ABCDEFGH')
        state = self.engine.state['services']['whatsapp']
        state.update(node='A',failures=2,lastGoodNodes=list('BCDEFG'))
        self.engine.check('whatsapp')
        self.assertEqual(self.live_writes(),[])
        self.engine.check('whatsapp')
        self.assertEqual(self.core.proxies[sw.GROUPS['whatsapp']]['now'],'H')

    def test_external_selection_during_probe_is_not_overwritten(self):
        original = self.engine.tester
        def tester(service):
            if self.core.proxies[sw.PROBE_GROUP]['now'] == 'B':
                self.core.proxies[sw.GROUPS[service]]['now'] = 'C'
            return original(service)
        self.engine.tester = tester
        self.engine.state['services']['whatsapp'].update(node='A', failures=2)
        self.engine.check('whatsapp')
        self.assertEqual(self.core.proxies[sw.GROUPS['whatsapp']]['now'], 'C')
        self.assertEqual(self.live_writes(), [])

    def test_disabling_during_candidate_probe_prevents_commit(self):
        original = self.engine.tester
        def tester(service):
            if self.core.proxies[sw.PROBE_GROUP]['now'] == 'B':
                self.engine.request(service, False)
            return original(service)
        self.engine.tester = tester
        self.engine.state['services']['whatsapp'].update(node='A', failures=2)
        with self.assertRaises(InterruptedError):
            self.engine.check('whatsapp')
        self.assertEqual(self.live_writes(), [])

    def test_general_and_direct_modes_do_not_change_irrelevant_service_selectors(self):
        for mode in ['global', 'direct']:
            self.core.mode = mode
            self.engine.check('telegram')
        self.assertEqual(self.core.writes, [])
        self.assertEqual(self.calls, [])

    def test_channel_failure_is_not_a_node_failure(self):
        self.engine.tester = lambda service: {'ok': False, 'checks': [{'infrastructure': True}]}
        with self.assertRaises(sw.InfrastructureError):
            self.engine.check('whatsapp')
        self.assertEqual(self.engine.state['services']['whatsapp']['failures'], 0)
        self.assertEqual(self.engine.state['services']['whatsapp']['history'], [])
        self.assertEqual(self.live_writes(), [])

    def test_disabled_policy_and_corrupt_policy_never_switch(self):
        self.engine.request('telegram', False)
        self.engine.check('telegram')
        self.assertEqual(self.core.writes, [])
        self.store.write('service-policy.json', {'telegram': 'true'})
        with self.assertRaises(ValueError):
            self.engine.check('telegram')
        self.assertIn('设置损坏', self.engine.snapshot()['engineError'])

    def test_healthy_nested_auto_route_is_pinned_without_dropping_sessions(self):
        self.core.proxies['auto'] = {'type': 'URLTest', 'all': ['A', 'B'], 'now': 'A'}
        obj = self.core.proxies[sw.GROUPS['whatsapp']]
        obj.update(now='auto', all=['auto', 'A', 'B', 'C'])
        self.result['A'] = True
        self.engine.check('whatsapp')
        self.assertEqual(self.live_writes(), [(sw.GROUPS['whatsapp'], 'A')])
        self.assertEqual(self.core.deleted, [])

    def test_prepare_config_is_idempotent_and_preserves_ports_and_rules_without_credentials(self):
        import yaml
        root = Path(self.temp.name)
        (root / 'controller.secret').write_text('test-only-controller')
        original = {'port': 7892, 'secret': 'test-only-controller', 'rules': ['MATCH,服务'],
                    'proxy-groups': [{'name': '服务', 'type': 'select', 'use': ['airport']}],
                    'proxy-providers': {'airport': {'type': 'http', 'url': 'https://example.com/sub'}}}
        with patch.object(pa, 'ROOT', root):
            text = sw.prepare_config(yaml.safe_dump(original))
            self.assertEqual(text, sw.prepare_config(text))
            data = yaml.safe_load(text)
        self.assertEqual(data['rules'], original['rules'])
        self.assertEqual(data['port'], original['port'])
        self.assertNotIn('secret', data)
        self.assertNotIn('test-only-controller', text)
        listener = data['listeners'][0]
        self.assertEqual(listener['proxy'], sw.PROBE_GROUP)
        self.assertNotIn('users', listener)
        self.assertTrue(data['proxy-groups'][-1]['hidden'])


class ProtocolTests(unittest.TestCase):
    def test_whatsapp_requires_both_chat_and_verified_media(self):
        with patch.object(sw, 'whatsapp_chat_probe', return_value='chat'), \
             patch.object(sw, 'whatsapp_media_probe', side_effect=ssl_error()):
            result = sw.probe('whatsapp')
        self.assertFalse(result['ok'])
        self.assertEqual([c['ok'] for c in result['checks']], [True, False])

    def test_telegram_response_nonce_is_checked(self):
        class Peer:
            def __init__(self, wrong=False):
                self.wrong = wrong
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def sendall(self, request):
                nonce = b'x' * 16 if self.wrong else request[-16:]
                body = struct.pack('<I', 0x05162463) + nonce + b's' * 28
                data = b'\0' * 8 + struct.pack('<QI', 1, len(body)) + body
                self.data = struct.pack('<I', len(data)) + data
            def recv(self, n):
                data, self.data = self.data[:n], self.data[n:]
                return data
        with patch.object(sw, 'socks_connect', return_value=Peer()):
            self.assertIn('nonce', sw.telegram_probe())
        with patch.object(sw, 'socks_connect', return_value=Peer(True)):
            with self.assertRaises(ConnectionError):
                sw.telegram_probe()

    def test_unreachable_probe_listener_never_falls_back_to_direct(self):
        with patch.object(sw.socket, 'create_connection', side_effect=OSError('unreachable')) as dial:
            with self.assertRaises(sw.InfrastructureError):
                sw.socks_connect('g.whatsapp.net', 5222)
        dial.assert_called_once_with(('mihomo', sw.PROBE_PORT), 6)


def ssl_error():
    import ssl
    return ssl.SSLCertVerificationError('test certificate rejected')
