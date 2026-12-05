from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ghost_tesla_ai import config, db, historical_evidence


class EvidenceSelection(unittest.TestCase):
    def test_equivalent_overlap_prefers_live_and_historical_gap_keeps_provenance(self):
        with TemporaryDirectory() as root, patch.object(config,'DB_PATH',Path(root)/'live.sqlite3'):
            db.init_db()
            with closing(db.connect()) as connection, connection:
                connection.execute("""INSERT INTO telemetry(ts,car_id,source,battery_temp_c)
                                      VALUES(1000,'car','tessie_api',15)""")
                connection.execute("""CREATE TABLE tessie_history_reconciled(
                    car_id TEXT, measured_at REAL, retrieved_at REAL, observation TEXT)""")
                data=[(1020,15.1),(1040,18),(1600,15)]
                connection.executemany("INSERT INTO tessie_history_reconciled VALUES('car',?,2000,?)",
                    [(ts,json.dumps({'ts':ts,'car_id':'car','battery_temp_c':temp})) for ts,temp in data])
                rows=historical_evidence.select(connection,'car',0,1900,
                                                ('id','ts','source','battery_temp_c','retrieved_at'))
                self.assertEqual([r['ts'] for r in rows],[1000,1040,1600])
                self.assertEqual([r['source'] for r in rows],['tessie_api','tessie_history','tessie_history'])
                self.assertEqual([r['retrieved_at'] for r in rows],[None,2000,2000])
                self.assertTrue(all(row['id']<0 for row in rows[1:]))
                self.assertEqual(connection.execute('SELECT count(*) FROM telemetry').fetchone()[0],1)
