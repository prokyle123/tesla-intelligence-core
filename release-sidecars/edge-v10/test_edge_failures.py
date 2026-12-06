import json
import sqlite3
import unittest

import edge
import edge_failures as failures
import edge_science as science


class FailureTests(unittest.TestCase):
    def test_repeat_windows_do_not_increase_failure_evidence(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.execute('''CREATE TABLE thermal_issues(id,scenario,label,status,reason,issued_at,session,
                   signed_error_f,absolute_error_f,actual_f,low_f,high_f,resolved_at)''')
        rows=[(1,90,'a',3),(2,91,'a',100),(3,92,'b',5)]
        db.executemany("""INSERT INTO thermal_issues VALUES(?,'charging_passive','h6','SCORED',NULL,?,?,?, ?,70,60,75,99)""",
                       [(i,t,s,e,e) for i,t,s,e in rows])
        evidence=failures.questions(db,100)['charging_passive','h6']
        self.assertEqual([1,3],evidence['issue_ids'])
        self.assertEqual(4,evidence['mean_absolute_error_f'])

    def test_compute_budget_uses_measured_work_and_remaining_checkpoints(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(edge.DATABASE+science.SCHEMA)
        db.execute("INSERT INTO workers VALUES('arm',100,?)",(json.dumps({'tier':1}),))
        db.execute("""INSERT INTO jobs(id,dataset,kind,profile,priority,state,submitted,receipt)
                      VALUES('a','d','train',0,0,'finished',100,?)""",
                   (json.dumps({'compute_ns':10_000_000,'row_gradient_updates':20}),))
        db.execute("""INSERT INTO jobs(id,dataset,kind,profile,priority,checkpoint)
                      VALUES('b','d','train',0,0,8)""")
        spec={'rows':[[]]*2,'model':{'epochs':10}}
        db.execute('INSERT INTO edge_studies VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   ('b','level1','h6',100,80,90,'b',json.dumps(spec),'[]','[]','{}'))
        result=failures.cost(db,100)
        self.assertAlmostEqual(.002,result['estimated_pending_compute_s'])
        self.assertEqual(0,result['estimated_executable_compute_s'])
