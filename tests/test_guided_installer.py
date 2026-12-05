import http.server
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from scripts import check_source, manage_release

REPO = Path(__file__).resolve().parents[1]


class TestSourceDiscovery(unittest.TestCase):
    def test_tessie_validates_auth_and_redacts_failure(self):
        calls = []

        class Fixture(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                valid = self.headers.get('Authorization') == 'Bearer fixture'
                self.send_response(200 if valid else 401)
                self.end_headers()
                if valid:
                    self.wfile.write(json.dumps({'vehicles':[{'vin':'AAAAAAAAAAAA00002'},
                                                              {'vin':'AAAAAAAAAAAA00001'}]}).encode())
                else:
                    self.wfile.write(b'fixture-secret-must-not-be-displayed')

            def log_message(self, *_):
                pass

        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                self.assertEqual(check_source.tessie('fixture',base), ['AAAAAAAAAAAA00001','AAAAAAAAAAAA00002'])
                with self.assertRaisesRegex(ValueError, 'rejected the token') as context:
                    check_source.tessie('bad',base)
                self.assertNotIn('must-not-be-displayed',str(context.exception))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(calls, ['/vehicles','/vehicles'])

    def test_mqtt_uses_real_broker_when_fixture_endpoint_is_supplied(self):
        port = os.environ.get('TIC_TEST_MQTT_PORT')
        if not port:
            self.skipTest('Independent broker fixture is exercised by the Debian integration workflow')
        vehicles = check_source.teslamate('127.0.0.1',int(port),'fixture','fixture-pw',False,wait=1)
        self.assertEqual(vehicles,['2'])
        with self.assertRaisesRegex(ValueError,'refused login'):
            check_source.teslamate('127.0.0.1',int(port),'fixture','wrong-password',False,wait=1)


class TestReleaseTransaction(unittest.TestCase):
    def test_upgrade_and_rollback_keep_data_and_local_unit_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            app = base/'app'
            (app/'venv/bin').mkdir(parents=True)
            (app/'venv/bin/python').write_text('fixture')
            (app/'VERSION').write_text('1.0.0\n')
            data = base/'data'
            data.mkdir()
            with sqlite3.connect(data/'ghost_ai.sqlite3') as db:
                db.execute('create table private_history(rows int)')
                db.execute('insert into private_history values (2)')
            (data/'model_fixture').write_bytes(b'unchanged')
            conf = base/'ghost.env'
            conf.write_text('GHOST_AI_PORT=12345\n')
            units = base/'units'
            units.mkdir()
            (units/manage_release.WEB).write_text('previous web unit')
            (units/manage_release.COLLECTOR).write_text('previous collector unit')
            saves = base/'backups'
            saves.mkdir()

            def control(*args,check=True):
                return subprocess.CompletedProcess(args,0,
                            stdout='fixture' if args[0]=='show' else '',stderr='')

            with patch.multiple(manage_release,APP=app,CONFIG=conf,DATA=data,SYSTEMD=units,
                                BACKUPS=saves,systemctl=control), patch.object(manage_release,'healthy') as health, patch.object(subprocess,'run'):
                manage_release.upgrade(REPO)
                self.assertEqual((app/'VERSION').read_text(),(REPO/'VERSION').read_text())
                backup = Path((saves/'latest').read_text().strip())
                with sqlite3.connect(backup/'history.sqlite3') as history:
                    self.assertEqual(history.execute('select rows from private_history').fetchone(),(2,))
                manage_release.restore(backup)
                self.assertEqual((app/'VERSION').read_text(),'1.0.0\n')
                self.assertEqual((units/manage_release.WEB).read_text(),'previous web unit')
                self.assertEqual((data/'model_fixture').read_bytes(),b'unchanged')
                self.assertEqual(conf.read_text(),'GHOST_AI_PORT=12345\n')
                self.assertEqual(health.call_count,2)
