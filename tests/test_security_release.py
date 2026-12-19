import contextlib
import io
import os
from pathlib import Path
import ssl
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import yaml
import maintenance
import proxy_admin as pa
import service_watchdog as sw
from mtproto import mtprotoproxy as tg


class ReleaseSecurityTests(unittest.TestCase):
    def test_reload_keeps_controller_and_probe_secrets_out_of_yaml(self):
        source = """
"secret": old-token
external-controller: 0.0.0.0:9090
external-controller-unix: /tmp/untrusted
proxy-providers:
  airport: {type: http, url: https://example.com/list}
listeners:
  - name: __kindle_service_probe
    users: [{username: kindle-probe, password: old-probe}]
"""
        result = pa.managed_config(source)
        data = yaml.safe_load(result)
        self.assertNotIn('old-token', result)
        self.assertNotIn('old-probe', result)
        self.assertNotIn('external-controller', result)
        self.assertEqual(data['listeners'][0]['port'], sw.PROBE_PORT)
        self.assertEqual(data['proxy-providers']['airport']['type'], 'http')
        self.assertEqual(sw.prepare_config(result), result)

    def test_empty_profile_also_drops_controller_key(self):
        self.assertNotIn('secret', yaml.safe_load(sw.prepare_config("secret: old\nrules: []")))

    def test_config_rollback_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pa, 'ROOT', Path(tmp)):
            p = Path(tmp) / 'config.yaml'
            pa.write_config(p, 'mode: rule\n')
            with patch.object(pa, 'api', side_effect=[OSError(), {}]):
                with self.assertRaises(ValueError):
                    pa.save_and_reload('mode: global\n')
            self.assertEqual(p.read_text(), 'mode: rule\n')
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_log_name_is_local_and_cannot_follow_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = maintenance.SharedStore(tmp)
            self.assertEqual(store.log('a' * 32), '')
            for value in ('../log', '/tmp/foo', '0' * 32 + '\n', 'F' * 32):
                with self.assertRaises(ValueError):
                    store.log(value)
            (Path(tmp) / 'maintenance/logs' / ('b' * 32 + '.log')).symlink_to('/dev/null')
            with self.assertRaises(OSError):
                store.log('b' * 32)

    def test_media_requires_modern_tls_and_certificate_validation(self):
        context = ssl.create_default_context()
        with patch.object(sw.ssl, 'create_default_context', return_value=context), \
             patch.object(context, 'wrap_socket', side_effect=ssl.SSLError()), \
             self.assertRaises(ssl.SSLError):
            sw.whatsapp_media_probe(MagicMock())
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_nas_telegram_config_and_logs(self):
        secret = '62' * 16
        config = {'USERS': {'test': secret}, 'USE_MIDDLE_PROXY': False,
                  'SOCKS5_HOST': 'mihomo', 'SOCKS5_PORT': 7891}
        output = io.StringIO()
        with patch.object(sys, 'argv', ['proxy', 'config.py']), \
             patch.object(tg.runpy, 'run_path', return_value=config), \
             patch.object(tg, 'config', {}), contextlib.redirect_stdout(output), \
             contextlib.redirect_stderr(output):
            tg.init_config()
            tg.print_tg_info()
            self.assertEqual(tg.config.SOCKS5_PORT, 7891)
            self.assertNotIn(secret, output.getvalue())
            config['USE_MIDDLE_PROXY'] = True
            with self.assertRaises(ValueError):
                tg.init_config()
