"""Synthetic fixtures for testing portable EDGE APIs. No vehicle observations."""
from contextlib import closing
import json
import sqlite3

from ghost_tesla_ai.research_lab import archive


def manifest(label):
    hours=archive.HORIZONS[label]
    rows=[]
    for day in range(32):
        issue=(20750+day)*86400+600
        pack=49+day%7
        ambient=24+(3*day)%13
        power=0.75+(day%5)*.2
        row=[issue,issue+hours*3600,pack,ambient,power,0]
        row[-1]=archive.predict(row,.05,1.8)+.35*((day%3)-1)
        rows.append(row)
    result={"scope":"level1","label":label,"rows":rows}
    archive.validate(result)
    return result


def write_archive(root):
    with closing(sqlite3.connect(root/'archive.sqlite3')) as db, db:
        db.execute('CREATE TABLE archive_replays(id TEXT,scope TEXT,label TEXT,manifest TEXT,last_end REAL)')
        for label in archive.HORIZONS:
            item=manifest(label)
            db.execute('INSERT INTO archive_replays VALUES(?,?,?,?,?)',
                       (archive.digest(item),item['scope'],label,json.dumps(item),item['rows'][-1][1]))
