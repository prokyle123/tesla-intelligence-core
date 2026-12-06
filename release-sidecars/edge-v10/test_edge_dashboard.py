"""Dashboard transport, evidence accounting and privacy regressions."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from edge import create_app
import edge_dashboard as dashboard


class DashboardTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1800000000
        self.app = create_app(self.root, lambda addr, _: addr == '192.0.2.15', lambda: self.now)
        self.client = self.app.test_client()

    def view(self, name, **kwargs):
        return self.client.get('/api/edge/v2/'+name, environ_overrides={'REMOTE_ADDR':'192.0.2.15'}, **kwargs)

    def test_tailnet_boundary_and_range_validation(self):
        self.assertEqual(404, self.client.get('/api/edge/v2/live').status_code)
        self.assertEqual(404, self.view('science', headers={'X-Forwarded-For':'192.0.2.15'}).status_code)
        self.assertEqual(400, self.view('history?range=ever').status_code)
        self.assertEqual(404, self.view('diagnostics').status_code)
        self.assertEqual('private, no-store',self.view('live').headers.get('Cache-Control'))

    def test_heartbeat_and_hardware_array(self):
        p = self.root/'snapshot.json'
        data = {'connected_at':self.now-6,'transport_error':None,'desktop':{
          'worker':{'at':self.now-5,'state':'idle'},
          'hardware':[{'at':self.now-6,'gpu':{'model':'TITAN X','utilization_pct':0}}]}}
        p.write_text(json.dumps(data))
        reply = self.view('live').json
        self.assertEqual('idle',reply['desktop']['state'])
        self.assertFalse(reply['desktop']['stale'])
        self.assertEqual(0,reply['desktop']['gpu_utilization_pct'])
        self.assertTrue(dashboard.desktop_status(p,self.now+130)['stale'])

    def test_native_receipts_available_without_legacy_agenda(self):
        snapshot={'connected_at':self.now-240,'desktop':{
            'worker':{'state':'active'},'native_research':{'protocol':1},
            'hardware':{'latest':{'at':self.now-240,'gpu':{'temperature_c':64,'uuid':'omit'}}}}}
        (self.root/'snapshot.json').write_text(json.dumps(snapshot),encoding='utf-8')
        reply=self.view('desktop-research').json
        self.assertFalse(reply['available'])
        native=reply['native_live']
        self.assertTrue(native['worker']['stale'])
        self.assertEqual(64,native['gpu']['temperature_c'])
        self.assertNotIn('uuid',native['gpu'])

    def test_history_counts_only_certified_work_and_omits_tokens(self):
        with closing(sqlite3.connect(self.root/'edge.sqlite3')) as db, db:
            receipt={'validation':'PI_RIDGE_CERTIFIED','candidate_count':9,'backend':'ARM CPU'}
            db.execute("""INSERT INTO jobs(id,dataset,kind,profile,priority,lease,state,receipt,submitted)
                          VALUES('a','d','study',0,12,'private-lease','finished',?,?)""",
                       (json.dumps(receipt),self.now-20))
            db.execute("""INSERT INTO jobs(id,dataset,kind,profile,priority,lease,state)
                          VALUES('b','d','replay',0,10,'private-lease','queued')""")
            dashboard.record_device(db,'phone',self.now,{'battery_pct':81,'power_w':0})
        science=self.view('science')
        self.assertEqual(9,science.json['fits'])
        self.assertNotIn('private-lease',science.text)
        self.assertNotIn('private-lease',self.view('live').text)
        points=self.view('history?range=1h').json
        self.assertEqual(9,points['events'][0]['fits'])
        self.assertEqual(0,points['devices']['phone'][0]['power_w'])
        self.assertLessEqual(len(points['events']),102)

    def test_monitoring_filters_invalid_or_unrecognized_values(self):
        result=dashboard.safe_metrics({'battery_pct':0,'power_w':float('nan'),'gpu_dispatch':False,
                                       'thermal':True,'reason':'policy','authorization':'secret'})
        self.assertEqual({'battery_pct':0,'gpu_dispatch':False,'reason':'policy'},result)


if __name__ == '__main__':
    unittest.main()
