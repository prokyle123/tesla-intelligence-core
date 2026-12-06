from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import edge
import edge_campaign
import intelligence_desktop
import intelligence_research as research


class IntelligenceResearchTest(unittest.TestCase):
    def test_chronological_fit_and_one_justified_followup(self):
        rows=[]
        day=research.DAY
        for i in range(15):
            timestamp=day*(100+i)+100
            vector=[1.0,.1+.01*i,0.0,0.0,0.0,*([None]*11)]
            rows.append((i,timestamp,timestamp+3600,100+i,vector,30.0,35.0,29.0,1))
        cases=research.prepare([(('cabin_thermal','°C','cabin',60),rows,{})],0)
        _,_,_,_,info,_,train,evaluation,ready=cases[0]
        self.assertTrue(ready)
        self.assertLess(train[-1][2],evaluation[0][1])
        self.assertLess(evaluation[-1][3],info['reserved_days_from'])
        with TemporaryDirectory() as name:
            root=Path(name)
            edge.create_app(root,lambda *args: True)
            with closing(sqlite3.connect(root/'edge.sqlite3')) as db, db:
                db.row_factory=sqlite3.Row
                research.plan(db,cases,0,edge.VERSION,edge.SCHEMA)
                job=db.execute('SELECT * FROM jobs').fetchone()
                spec=json.loads(db.execute('SELECT spec FROM edge_studies').fetchone()[0])
                self.assertEqual(spec['model']['worker_class'],'desktop')
                weights={key:intelligence_desktop.fit(spec['rows'],definition)
                         for key,definition in spec['model']['families'].items()}
                receipt=research.verify(db,job,spec,{'solutions':weights},edge_campaign.certify)
                self.assertFalse(receipt['prospective_eligible'])
                db.execute("UPDATE jobs SET state='finished',receipt=?",(json.dumps(receipt),))
                for _ in range(2):
                    research.plan(db,cases,60,edge.VERSION,edge.SCHEMA)
                self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0],2)
                child=json.loads(db.execute('SELECT spec FROM edge_studies WHERE id!=?',(job['id'],)).fetchone()[0])
                self.assertEqual(child['model']['worker_class'],'mobile')
                self.assertEqual(child['model']['parent'],job['id'])

    def test_disconnected_preferred_worker_only_reassigns_queued_studies(self):
        with TemporaryDirectory() as name:
            root=Path(name)
            edge.create_app(root,lambda *args: True)
            with closing(sqlite3.connect(root/'edge.sqlite3')) as db, db:
                db.execute("INSERT INTO workers VALUES('mobile',500,?)",
                           (json.dumps({'intelligence_class':'mobile','tier':3}),))
                manifest={'rows':[], 'model':{'worker_class':'desktop','protocol':research.POLICY}}
                for job,state in (('queued_job','queued'),('leased_job','leased')):
                    db.execute("INSERT INTO jobs(id,dataset,kind,profile,priority,state) VALUES(?,?,'study',0,155,?)",
                               (job,job,state))
                    db.execute("INSERT INTO edge_studies VALUES(?,?,?,0,0,0,?,?,?,?,?)",
                               (job,'soc','h1',job,json.dumps(manifest),'[]','[]','{}'))
                research.reassign(db,500)
                classes=dict(db.execute("SELECT id,json_extract(spec,'$.model.worker_class') FROM edge_studies"))
                self.assertEqual(classes,{'queued_job':'mobile','leased_job':'desktop'})
