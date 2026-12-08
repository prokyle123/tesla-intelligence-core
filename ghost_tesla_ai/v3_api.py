from __future__ import annotations

from pathlib import Path
from contextlib import closing
import math,time
import sqlite3

def _version():
    try:
        return (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip() or "0.4.1"
    except Exception:
        return "0.4.1"
from flask import Blueprint,abort,jsonify,request,send_from_directory
from . import db,config,thermal_trajectory
from .event_engine import rebuild_events,event_summary,recent_events,routine_profile,learned_dynamics
from .readiness import current_readiness,snapshot_readiness,readiness_history
from .departure_learning import learn_schedule,schedule_status
from .event_models import model_status as trip_model_status
from .winter_board import build_winter_board
from .winter_intelligence import recent_findings
from .winter_score_history import attach_score_history
from .trip_energy_preview_v1 import preview as trip_energy_preview

bp=Blueprint('v3_api',__name__)


@bp.get('/research-lab/thermal-twin-assets/<name>')
def lab_twin_asset(name):
    from .research_lab.routes import private_peer
    if name not in {'thermal-twin-research.js', 'thermal-twin-research.css'} or not private_peer():
        abort(404)
    response = send_from_directory(Path(__file__).resolve().parents[1] / 'web' / 'static', name)
    response.headers['Cache-Control'] = 'private, max-age=300'
    return response


@bp.after_app_request
def lab_thermal_twin(response):
    if response.status_code != 200:
        return response
    if request.endpoint == 'ghost_research_lab.platform_data' and response.is_json and not request.args:
        from .thermal_twin import read_status
        packet = response.get_json()
        packet['thermal_twin'] = read_status()
        response.set_data(jsonify(packet).get_data())
    elif request.endpoint in ('ghost_research_lab.page', 'ghost_research_lab.platform_page'):
        source = response.get_data(as_text=True)
        response.set_data(source.replace('</head>',
            '<link rel="stylesheet" href="/research-lab/thermal-twin-assets/thermal-twin-research.css?v=1">\n'
            '<script defer src="/research-lab/thermal-twin-assets/thermal-twin-research.js?v=2"></script>\n</head>', 1))
    return response


@bp.after_app_request
def lab_recovery_forecast(response):
    """Add Pi recovery to the authenticated research route's CUDA history."""
    if (request.endpoint != 'ghost_research_lab.live' or response.status_code != 200
            or not response.is_json):
        return response
    packet=response.get_json()
    status=packet.get('status') or {}
    quality=status.get('quality') or {}
    stamp=quality.get('at')
    now=packet.get('server_at') or time.time()
    if not isinstance(stamp,(int,float)) or not 0 <= now-stamp <= thermal_trajectory.MAX_AGE:
        return response
    try:
        with closing(db.connect()) as con:
            row=con.execute("SELECT * FROM telemetry WHERE source='tessie_api' AND ts=? ORDER BY id DESC LIMIT 1",
                            (stamp,)).fetchone()
        curve=thermal_trajectory.build(row,now,(),recovery_only=True) if row else None
    except (OSError,sqlite3.Error):
        return response
    if curve is None:
        return response
    cards=[curve.card(hour) for hour in (1,3,6)]
    quality['reason']='Pi post-drive forecast. '+', '.join(
        f"{card['hours']}h {card['pack_f']:.1f}°F" for card in cards)+'. '+cards[0]['source']+'.'
    packet['local_forecast']={'issue':stamp,'generated_at':now,'scope':curve.scenario,'cards':cards}
    response.set_data(jsonify(packet).get_data())
    return response

def _f(v):
    try:
        x=float(v);return x if math.isfinite(x) else None
    except Exception:return None

def _challengers():
    out=[]
    with db.connect() as con:
        models=con.execute('SELECT DISTINCT model_name FROM challenger_runs ORDER BY model_name').fetchall()
        for m in models:
            name=m['model_name']
            ch=con.execute('SELECT * FROM challenger_runs WHERE model_name=? ORDER BY generation DESC LIMIT 1',(name,)).fetchone()
            baseline=con.execute('SELECT * FROM model_runs WHERE model_name=? AND feature_version=? ORDER BY generation DESC LIMIT 1',(name,'v3-context-1')).fetchone()
            active=con.execute('SELECT * FROM model_runs WHERE model_name=? AND promoted=1 ORDER BY generation DESC LIMIT 1',(name,)).fetchone()
            if not ch:continue
            cmae=_f(ch['mae']); bmae=None if not baseline else _f(baseline['mae'])
            out.append({'model':name,'backend':ch['backend'],'generation':int(ch['generation']),'trained_at':float(ch['trained_at']),'rows':int(ch['rows_total']),
                        'mae':cmae,'r2':_f(ch['r2']),'baseline_generation':None if not baseline else int(baseline['generation']),'baseline_mae':bmae,
                        'active_generation':None if not active else int(active['generation']),'active_mae':None if not active else _f(active['mae']),
                        'delta_mae':None if cmae is None or bmae is None else round(cmae-bmae,4),'beats_v3_baseline':bool(cmae is not None and bmae is not None and cmae<bmae),
                        'status':'EXPERIMENTAL - NEVER AUTO PROMOTED'})
    state=db.get_state('neural_challenger',{}) or {}
    return {'runs':out,'state':state,'enabled':bool(config.NEURAL_CHALLENGER),'min_rows':int(config.NEURAL_MIN_ROWS)}

@bp.get('/api/v3/overview')
def overview():
    db.init_db()
    return jsonify({'version':_version(),'readiness':current_readiness(),'events':event_summary(),'routine':routine_profile(),'departure_learning':schedule_status(),'dynamics':learned_dynamics(),
                    'challengers':_challengers(),'trip_models':trip_model_status(),'engine':db.get_state('event_engine',{}) or {},'derived':db.get_state('derived_backfill',{}) or {},
                    'intelligence':db.get_state('intelligence_cycle',{}) or {}})

@bp.get('/api/v3/events')
def events():
    limit=request.args.get('limit',80,type=int) or 80
    return jsonify({'summary':event_summary(),'routine':routine_profile(),'departure_learning':schedule_status(),'dynamics':learned_dynamics(),'events':recent_events(limit),'winter_intelligence':recent_findings()})

@bp.get('/api/v3/readiness')
def readiness():
    return jsonify({'current':current_readiness(),'history':readiness_history(120)})

@bp.get('/api/v3/challengers')
def challengers(): return jsonify(_challengers())

@bp.post('/api/v3/rebuild')
def rebuild():
    db.backfill_derived(); ev=rebuild_events(config.EVENT_LOOKBACK_DAYS); dep=learn_schedule(force=True); rd=snapshot_readiness()
    out={'ok':True,'events':ev,'departure_learning':dep,'readiness':rd,'at':time.time()}; db.set_state('intelligence_cycle',out); return jsonify(out)

@bp.get('/api/v3/winter')
def winter_board():
    board = attach_score_history(build_winter_board(record=True))
    board['trip_energy_preview'] = trip_energy_preview()
    board['timeline'] = sorted((board.get('timeline') or []) + [{'ts':e['observed_at'],'type':'thermal','text':e['severity']+': '+e['message']} for e in recent_findings()[:12]], key=lambda e:e.get('ts',0), reverse=True)
    return jsonify(board)
