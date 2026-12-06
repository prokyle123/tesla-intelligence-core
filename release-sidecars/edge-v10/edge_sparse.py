"""Persist strictly observed small cohorts for development studies only."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time

from ghost_tesla_ai import thermal_trajectory
from ghost_tesla_ai.research_lab import archive


ROOT = Path('/var/lib/ghost-research-lab-pi')
SOURCE = Path('/var/lib/ghost-tesla-ai/ghost_ai.sqlite3')
FILENAME = 'edge-sparse-development.json'
POLICY = 'strict-observed-small-cohort-v1'
MIN_DAYS = 11
RESERVE = 3


def collect(root=ROOT, source=SOURCE, now=None):
    now = time.time() if now is None else now
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.row_factory = sqlite3.Row
        cohorts = archive.collect(db,now,thermal_trajectory)
    result = {'policy':POLICY,'at':now,'cohorts':[
        {'scope':scope,'label':label,'rows':rows}
        for (scope,label),rows in sorted(cohorts.items())
        if MIN_DAYS <= len({int(row[0]//archive.DAY) for row in rows}) < archive.MIN_VISITS
    ]}
    previous = root/FILENAME
    reserved = json.loads(previous.read_text(encoding='utf-8')).get('reserved_days',{}) if previous.is_file() else {}
    for item in result['cohorts']:
        days = sorted({int(row[0]//archive.DAY) for row in item['rows']})
        reserved.setdefault(f"{item['scope']}/{item['label']}",
                            list(range(days[-RESERVE],int(item['rows'][-1][1]//archive.DAY)+1)))
    result['reserved_days'] = reserved
    with tempfile.NamedTemporaryFile(dir=root,mode='w',encoding='utf-8',delete=False) as target:
        temporary = Path(target.name)
        try:
            json.dump(result,target,separators=(',',':'),allow_nan=False)
            target.flush()
            temporary.replace(root/FILENAME)
        finally:
            temporary.unlink(missing_ok=True)
    print('Eligible sparse exploratory cohorts:',len(result['cohorts']),flush=True)


if __name__ == '__main__':
    collect()
