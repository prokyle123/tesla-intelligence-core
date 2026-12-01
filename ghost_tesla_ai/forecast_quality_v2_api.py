"""Isolated read-only Flask view of the hourly Forecast Quality v2 report."""
from pathlib import Path
import json,time
from flask import Blueprint,jsonify,render_template
from contextlib import closing
import sqlite3
from . import db, thermal_outcomes, thermal_trajectory

bp=Blueprint('ghost_forecast_quality_v2',__name__)
REPORT=Path('/var/lib/ghost-tesla-ai/quality/v2-latest.json')

@bp.get('/forecast-quality')
def page():
    return render_template('forecast_quality_v2.html')

@bp.get('/api/forecast-quality/v2')
def data():
    try:
        d=json.loads(REPORT.read_text(encoding='utf-8'))
        d['ok']=True
        d['age_minutes']=round(max(0.0,time.time()-float(d['generated_epoch']))/60,1)
        d['thermal_v51'] = thermal_scorecard(time.time())
        return jsonify(d)
    except Exception as e:
        return jsonify({'ok':False,'reason':'Report not yet ready','detail':type(e).__name__}),503



def thermal_scorecard(now):
    try:
        with closing(db.connect()) as connection:
            vehicle = connection.execute('SELECT car_id FROM telemetry ORDER BY ts DESC LIMIT 1').fetchone()
        if not vehicle:
            return {'status':'NO_TELEMETRY','scopes':{}}
        scopes = {}
        for scenario, _ in thermal_trajectory.PASSIVE.values():
            rows = thermal_outcomes.read_cohort(vehicle['car_id'], scenario, now)
            generation = rows[-1]['served_model'] if rows else None
            scopes[scenario] = thermal_outcomes.summary(rows, generation, now)
        return {'status':'EVALUATING' if any(scope['verified_windows'] for scope in scopes.values()) else 'COLLECTING',
                'error_unit':'F', 'scopes':scopes}
    except (OSError, sqlite3.Error):
        return {'status':'UNAVAILABLE','scopes':{}}
