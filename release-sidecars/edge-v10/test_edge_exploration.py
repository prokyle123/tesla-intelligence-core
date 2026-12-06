import json
import sqlite3
import unittest

import edge_exploration as exploration
import edge_science as science


class ExplorationTests(unittest.TestCase):
    def test_rolling_origins_keep_day_blocks_and_purge_crossing_labels(self):
        day = science.DAY
        rows = [[i*day+1,i*day+3601] for i in range(1,17)]
        crossing = [6*day-60,6*day+3600]
        rows.insert(5,crossing)
        folds = list(exploration.origins(rows,day))
        self.assertEqual(len(folds),2)
        for train,test in folds:
            self.assertLess(max(row[1] for row in train),test[0][0])
            self.assertTrue(all(row[1] < (test[0][0]//day)*day for row in train))
        self.assertLess(folds[0][1][-1][0],folds[1][1][0][0])
        self.assertNotIn(crossing,folds[0][0])

    def test_prior_reserved_days_survive_a_rolling_archive(self):
        day = science.DAY
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE archive_replays(scope,label,manifest)')
            for start in (1,5):
                archive = {'rows':[[i*day+1,i*day+3601] for i in range(start,start+24)]}
                db.execute('INSERT INTO archive_replays VALUES(?,?,?)', ('level1','h1',json.dumps(archive)))
            self.assertEqual(exploration.sealed_days(db,'level1','h1',day),set(range(19,29)))
