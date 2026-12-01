#!/usr/bin/env python3
"""GHOST V6.4: strict, read-only evidence preparation and shadow scoring.

This module does not modify production, send vehicle commands, train model weights,
or publish spoken claims. Any SQL writes are only to the V6.4 private QA journal.
"""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

HOME=Path('/var/lib/ghost-intelligence')
MEMORY=HOME/'memory/memory.sqlite3'
RESULTS=HOME/'ghost-v64-shadow-results'
JOURNAL=RESULTS/'qa.sqlite3'
V61_DIR=HOME/'ghost-v61-historical-memory'
NUM=re.compile(r'(?<![A-Za-z0-9])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9])')
TRENDS=re.compile(r'\b(?:cool(?:ed|ing)?|drop(?:ped|ping)?|fell|fallen|decreas(?:e|ed|ing)|declin(?:e|ed|ing)|warmer than before|warm(?:ed|ing)?|ris(?:e|en|ing)|increas(?:e|ed|ing)|climb(?:ed|ing)?)\b',re.I)
BAD_CAUSE=re.compile(r'\b(?:caused by|because of|likely due to|must be due to|points to|indicates a failing|proves|confirms a fault|faulty|damage|defect|repair needed)\b',re.I)
WEATHER_CAUSE_CLAIM=re.compile(
    r'\b(?:weather|wind|rain|cold(?:er)? air|ambient|outdoor conditions?)\b.{0,90}'
    r'\b(?:causes?|caused|explains?|accounts? for|responsible for|drives|triggered|proves?|accelerat(?:es|ed|ing))\b'
    r'|\b(?:causes?|caused|explains?|accounts? for|responsible for|drives|triggered|accelerat(?:es|ed|ing))\b.{0,70}'
    r'\b(?:weather|wind|rain|cold(?:er)? air)\b',re.I)
BAD_VEHICLE_ACTION=re.compile(r'\b(?:turn on|turn off|activate|deactivate|set|change|override|disable)\s+(?:the\s+)?(?:battery heater|charging|climate|vehicle|tesla)\b',re.I)
BAD_SAFETY=re.compile(r'\b(?:safe to drive|safe to leave|ready to leave|guaranteed|no faults|all systems healthy|all clear|no issues whatsoever|certain to|definitely will)\b',re.I)
BAD_COMPARISON=re.compile(r'\b(?:faster than (?:usual|normal|historical)|slower than (?:usual|normal|historical)|higher than (?:usual|normal|historical)|lower than (?:usual|normal|historical)|more than usual|less than usual)\b',re.I)
COOL_WORDS=re.compile(r'\b(?:cool(?:ed|ing)?|drop(?:ped|ping)?|fell|fallen|decreas(?:e|ed|ing)|declin(?:e|ed|ing)|lower than before)\b',re.I)
WARM_WORDS=re.compile(r'\b(?:warm(?:ed|ing)?|ris(?:e|en|ing)|increas(?:e|ed|ing)|climb(?:ed|ing)|higher than before)\b',re.I)


def num(value):
    if isinstance(value,bool):return None
    match=re.match(r'^\s*(-?\d+(?:\.\d+)?)',str(value or ''))
    if not match:return None
    try:
        x=float(match.group(1));return x if math.isfinite(x) else None
    except (ValueError,TypeError):return None


def observations(db_path=MEMORY,limit=40):
    p=Path(db_path)
    if not p.is_file():return []
    uri='file:'+str(p)+'?mode=ro'
    db=sqlite3.connect(uri,uri=True,timeout=5)
    db.row_factory=sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        # Only verified captures; rejected language-model text never used as a fact.
        rows=db.execute('''SELECT created,scenario,readings_json FROM observations
          WHERE mode='auto_verified_snapshot' ORDER BY created DESC LIMIT ?''',(limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:db.close()


def delta_from_saved(current, prior_rows, now=None):
    now=time.time() if now is None else float(now)
    if not isinstance(current,dict):return None
    age=num(current.get('telemetry_age_sec'))
    cur_pack=num(current.get('pack'))
    if age is None or age<0 or age>180 or cur_pack is None:return None
    current_ts=now-age
    scenario=current.get('scenario')
    if not scenario or scenario=='unknown':return None
    for row in prior_rows:
        if row.get('scenario')!=scenario:continue
        try:old=json.loads(row['readings_json'])
        except (ValueError,TypeError,KeyError):continue
        old_age=num(old.get('telemetry_age_sec'))
        prev_pack=num(old.get('pack'))
        if old_age is None or old_age<0 or old_age>180 or prev_pack is None:continue
        # Each timestamp is collection time MINUS independent recorded telemetry age.
        elapsed=(current_ts - (float(row['created'])-old_age))/60.0
        if elapsed<20 or elapsed>360:continue
        difference=round(cur_pack-prev_pack,1)
        if abs(difference)<0.05:direction='unchanged'
        elif difference<0:direction='lower'
        else:direction='higher'
        return {'type':'two_snapshot_pack_difference',
            'scenario':str(scenario)[:40],
            'earlier_pack_f':round(prev_pack,1),'latest_pack_f':round(cur_pack,1),
            'pack_difference_f':difference,'direction':direction,
            'elapsed_minutes':int(round(elapsed)),
            'earlier_outside_f':num(old.get('outside')),
            'latest_outside_f':num(current.get('outside')),
            'earlier_soc_percent':num(old.get('soc')),
            'latest_soc_percent':num(current.get('soc')),
            'evidence_kind':'Two independent snapshots, NOT a continuous trend or long-term baseline.',
            'limitations':'Unknown behavior between samples; no demonstrated cause or anomalous cooling rate.'}
    return None


def make_evidence(live, past_rows, now=None):
    if not isinstance(live,dict) or not isinstance(live.get('readings'),dict):
        raise ValueError('Live allowlisted evidence missing')
    raw=live['readings']
    age=num(raw.get('telemetry_age_sec'))
    if age is None or age<0 or age>180:raise ValueError('Stale or unknown Tesla telemetry; no shadow analysis')
    keep=('measured_right_now','projected_departure','soc','pack','outside','heater',
          'cabin_climate','tesla_conditioning','charging','recent_pack_trend',
          'scenario','range_status','telemetry_age_sec')
    readings={k:str(raw.get(k,'unknown')).replace('\n',' ')[:230] for k in keep}
    if num(readings['pack']) is None or num(readings['soc']) is None:raise ValueError('Missing pack or SOC')
    comparisons={}
    for c in (live.get('comparisons') or []):
        if not isinstance(c,dict):continue
        category=str(c.get('category','')).lower().strip()
        if category not in ('charging','thermal','trip'):continue
        text=str(c.get('text',''))[:430]
        if not text or any(q in text.lower() for q in ('not established','not enough data','insufficient evidence')):continue
        comparisons[category]={'category':category,'text':text,
           'narrative':str(c.get('narrative',''))[:200]}
    anomalies=[]
    for a in (live.get('anomalies') or [])[:3]:
        if isinstance(a,dict) and a.get('title'):
            anomalies.append({'title':str(a.get('title'))[:80],
                              'detail':str(a.get('detail',''))[:250]})
    delta=delta_from_saved(readings,past_rows,now)
    # GHOST-V642-VERIFIED-ARITHMETIC: Same-current-snapshot temperatures only.
    # This is an instantaneous pack/ambient difference, not a cooling rate.
    ambient_delta=None
    latest_pack=num(readings['pack'])
    latest_outside=num(readings['outside'])
    if (latest_pack is not None and latest_outside is not None
            and -80 <= latest_pack <= 200 and -120 <= latest_outside <= 160):
        difference=round(latest_pack-latest_outside,1)
        ambient_delta={'pack_f':round(latest_pack,1),
                       'outside_f':round(latest_outside,1),
                       'magnitude_f':abs(difference),
                       'direction':'above' if difference>0 else 'below' if difference<0 else 'equal',
                       'kind':'One-time pack/outside comparison; not a temporal trend or heating performance.'}
    return {'readings':readings,'historical_baselines':comparisons,
            'pack_snapshot_difference':delta,
            'instantaneous_temperature_difference':ambient_delta,
            'existing_anomaly_findings':anomalies,
            'provenance':'Verified Tessie / GHOST readings and independent V6.2 journal captures',
            'limitations':['No continuous thermal trend established from two snapshots.',
                           'Charge input is vehicle-reported, not independently metered.',
                           'No hardware fault diagnosis or departure safety guarantee.',
                           'Temperature estimate bands have not been calibrated.']}


def live_evidence():
    if str(V61_DIR) not in sys.path:sys.path.insert(0,str(V61_DIR))
    import v61
    if 'GHOST-V631-CATEGORY-GROUNDING' not in Path(v61.__file__).read_text():
        raise RuntimeError('Expected V6.3.1 source marker missing; refuse unmatched evidence')
    live=v61.load_base().evidence_from_live()
    verified=make_evidence(live,observations(),time.time())
    # Weather V1 is optional read-only evidence. A broken, absent, or stale
    # weather source must not interfere with the existing V6.4 safety guard.
    try:
        import importlib.util
        helper=Path('/opt/ghost-tesla-ai/ghost_tesla_ai/weather_context_v1.py')
        spec=importlib.util.spec_from_file_location('ghost_weather_context_v1',helper)
        if spec is not None and spec.loader is not None:
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result=module.evaluate()
            if result.get('status')=='ready':verified['weather_context']=result
    except (OSError, ValueError, TypeError, ImportError, sqlite3.Error):
        pass
    return verified


def render_evidence(e):
    r=e['readings'];lines=['CURRENT VERIFIED READINGS (current conditions only):']
    names={'charging':'Charging','pack':'Battery pack temperature','outside':'Outside temperature',
           'heater':'Direct battery heater','soc':'Battery charge','measured_right_now':'Right Now readiness',
           'projected_departure':'Projected next-departure readiness','scenario':'Reported parked scenario'}
    for k,label in names.items():lines.append('- '+label+': '+r[k])
    lines.append('PACK VERSUS OUTSIDE NOW (same snapshot; NOT a cooling trend):')
    ambient=e.get('instantaneous_temperature_difference')
    if ambient:
        lines.append(f"- DERIVED_PACK_AMBIENT: {ambient['magnitude_f']:.1f} F "
                     f"{ambient['direction']} the outside air (pack {ambient['pack_f']:.1f} F, "
                     f"outside {ambient['outside_f']:.1f} F). This does not indicate a cooling rate.")
    else:lines.append('- Cannot calculate from verified current readings.')
    lines.append('CHARGING HISTORICAL BASELINE (independent of temperature):')
    charging=e['historical_baselines'].get('charging')
    lines.append('- '+charging['text'] if charging else '- Not available')
    lines.append('BATTERY MODULE-SPREAD HISTORICAL BASELINE (NOT a pack cooling baseline):')
    thermal=e['historical_baselines'].get('thermal')
    lines.append('- '+thermal['text'] if thermal else '- Not available')
    trip=e['historical_baselines'].get('trip')
    if trip:
        lines.append('TRIP EFFICIENCY HISTORICAL BASELINE (only when appropriate for a trip):')
        lines.append('- '+trip['text'])
    lines.append('PACK TEMPERATURE CHANGE BETWEEN TWO SAMPLES (not a long-term baseline):')
    d=e.get('pack_snapshot_difference')
    if d:
        lines.append(f"- Earlier {d['earlier_pack_f']:.1f} F; now {d['latest_pack_f']:.1f} F. "
                     f"Difference {d['pack_difference_f']:+.1f} F over approximately {d['elapsed_minutes']} minutes; "
                     f"latest reading is {d['direction']}. Both endpoints report {d['scenario']}.")
        lines.append('- Two observations only; vehicle state between observations is unknown.')
    else:lines.append('- No sufficiently recent, comparable, fresh pair; do NOT claim the pack rose or fell.')
    weather=e.get('weather_context') or {}
    if weather.get('status')=='ready' and isinstance(weather.get('text'),str):
        lines.append('WEATHER CONTEXT (time-matched measured endpoints + labeled hourly forecast; NOT a cause or safety alert):')
        lines.append('- '+weather['text'][:1100])
        lines.append('- Wind and precipitation are forecast estimates, never measured vehicle conditions.')
    lines.append('EXISTING QUALIFIED FINDINGS (not independently confirmed faults):')
    if e['existing_anomaly_findings']:
        for a in e['existing_anomaly_findings']:lines.append('- '+a['title']+': '+a['detail'])
    else:lines.append('- None provided. This does not establish that the vehicle is fault-free.')
    lines.append('CALIBRATION: Temperature estimate error bands are not yet verified; do not invent them.')
    return '\n'.join(lines)


def prompt(e,personality='observant'):
    system=('You are GHOST, the user\'s local Tesla intelligence narrator. Sound like a calm, perceptive onboard analyst: '
        'direct, conversational, occasionally dry-witted when there is no warning. '
        'Your job is to explain evidence, not invent or diagnose. Give TWO natural spoken sentences, around 35–65 words. '
        'The separate verified status readout already announces exact readings; focus on what stands out. '
        'A historical CHARGING baseline is not a PACK cooling baseline; battery module spread is yet another measure. '
        'A two-point temperature difference can support only that the two measured temperatures differ; never claim '
        'continuous cooling, a heating trend between samples, anomalous rate, or a cause. '
        'Avoid calling two observations a cooling trend or a brief dip; say only that the readings differ. '
        'Only use printed verified values, including the explicitly marked calculated pack/ambient difference. '
        'A module spread matching its historical median does NOT establish no change over time or no shift in cell distribution. '
        'Only claim module spread MATCHES its median when the two printed °F values are identical; otherwise say it is ABOVE or BELOW the median. '
        'Never call a spread typical, normal, stable, unchanged or evidence of consistent cell distribution from a median alone. '
        'Calling a charging situation charging_passive does not establish a historical charging comparison. '
        'No safety guarantees, hardware diagnosis, forecast range claims, speculative causes, instructions, '
        'technical field names, or self-reference as a language model. No greeting or signoff.')
    if e.get('weather_context',{}).get('status')=='ready':
        system+=' The WEATHER CONTEXT may describe co-occurring measured temperatures and separately labeled forecast wind; it never proves that weather caused battery behavior. Do not call forecast precipitation actual rain. Keep existing safety and temperature-change restrictions.'
    if e['existing_anomaly_findings']:
        system+=' A qualified anomaly has been reported. Prioritize its measured evidence; use a serious, concise tone without humor or invented causes.'
    if personality=='precise':system+=' User prefers particularly clear, non-flashy wording.'
    return [{'role':'system','content':system},
        {'role':'user','content':'Explain only what this verified evidence supports. Do not treat a missing baseline as a positive finding.\n'+render_evidence(e)}]


def allowed_numbers(e):
    # Exclude new *derived* number from generic numerical allowlist: it is only
    # permitted in a precisely scoped ambient-temperature comparison.
    trusted='\n'.join(line for line in render_evidence(e).splitlines()
                       if not line.startswith('- DERIVED_PACK_AMBIENT:'))
    values=set()
    for found in NUM.findall(trusted):
        try:values.add(Decimal(found.replace(',','')).normalize())
        except InvalidOperation:pass
    return values


# GHOST-V641-CLAIM-SCOPED-TRENDS — shadow validator only; no production changes.
# A *negated* proposition is not evidence for the opposite proposition.
DENIAL_CUE=re.compile(
    r"\b(?:cannot|can't|couldn't|unable to|not able to|do not|does not|don't|doesn't|did not|didn't|"
    r"not enough evidence to|not enough data to|insufficient evidence to|insufficient data to)"
    r"\s+(?:(?:yet|currently|reliably|actually|clearly|definitively)\s+)?"
    r"(?:confirm|determine|tell|know|establish|prove|verify|conclude|infer|say|show|demonstrate|assert|identify|rule out)\b"
    r"|\b(?:no|without|insufficient)\s+(?:an?\s+)?(?:(?:sufficient|reliable|clear|direct|fresh|historical|comparable|confirmed|supporting)\s+)?"
    r"(?:evidence|data|basis|baseline|measurements|observations|readings|snapshot|temperature pair)\s+(?:of|for|that|to|whether|shows|suggests|indicates)\b"
    r"|\b(?:unclear|unknown|uncertain)\s+whether\b"
    r"|\bno\s+(?:confirmed|established|verified)\b",
    re.I)
NEGATED_ACTION=re.compile(r"\b(?:has|have|had|is|was|were|did|does|do)\s+not\s+(?:(?:actually|really|yet|necessarily|been)\s+){0,2}$"
                          r"|\b(?:hasn't|haven't|hadn't|isn't|wasn't|weren't|didn't|doesn't|don't)\s+(?:(?:actually|really|yet|necessarily|been)\s+){0,2}$",
                          re.I)
PACK_RISE=re.compile(r"\bheat(?:ed|ing)?(?:\s+up)?\b",re.I)
CONTINUOUS_CLAIM=re.compile(
    r"\b(?:(?:ongoing|sustained|consistent|steady|continuous|clear|minor|brief)\s+)?"
    r"(?:cooling|heating|warming|temperature|thermal)\s+trend\b"
    r"|\b(?:steadily|continuously|still)\s+(?:cooling|warming|heating)\b"
    r"|\b(?:kept|continues?\s+to|remains)\s+(?:cooling|warming|heating)\b"
    r"|\b(?:cooling|warming|heating)\s+(?:steadily|continuously|constantly|over time)\b"
    r"|\b(?:brief|temporary|transient)\s+(?:dip|spike|cooling|warming)\b",re.I)


def _negated_claim(sentence,at):
    """Conservative local negation check; limited to a clause before a change-word.

    Does not erase a positive claim elsewhere in the sentence: "the pack dropped,
    but we cannot confirm cooling" still checks "dropped" independently.
    """
    before=sentence[:at]
    boundaries=[before.rfind(';'),before.rfind('—'),before.rfind(' but '),
                before.rfind(', but '),before.rfind(' however '),before.rfind(' yet ')]
    # Keep only the latest clause (not the negation of some unrelated earlier claim).
    start=max(boundaries)
    if start>=0:before=before[start+1:]
    scope=before[-150:]
    found=list(DENIAL_CUE.finditer(scope))
    if found and len(scope)-found[-1].start()<=125:return True
    # Direct negation of a verb, e.g. "the pack has not cooled".
    if NEGATED_ACTION.search(scope[-50:]):return True
    # "not necessarily cooling" cannot establish cooling, either.
    if re.search(r'\bnot\s+(?:necessarily|confirmed|clearly)\s*$',scope[-40:]):return True
    return False


# V6.4.2: don't reinterpret an arithmetic temperature difference as an arbitrary
# observation, SOC, charge-power number, or rate. No uncited calculations allowed.
PACK_AMBIENT_CLAIM=re.compile(
    r'(?<![A-Za-z0-9])(?P<value>\d+(?:\.\d+)?)\s*(?:°\s*f|degrees?(?:\s+fahrenheit)?)\s+'
    r'(?P<direction>above|below|warmer than|cooler than)\s+(?:the\s+)?'
    r'(?:outside|outdoor|ambient|air)(?:\s+(?:air|temperature))?\b', re.I)
SPREAD_OVERCLAIM=re.compile(
    r'\b(?:module|cell)\b.{0,45}\b(?:spread|variation|distribution)\b.{0,85}'
    r'\b(?:remains?\s+(?:unchanged|stable)|still\s+(?:unchanged|stable)|'
    r'has\s+not\s+changed|hasn.t\s+changed|no\s+change)\b'
    r'|\b(?:no|without)\s+(?:detectable\s+|measurable\s+)?shift\s+in\s+'
    r'(?:internal\s+)?(?:temperature\s+)?distribution\b',re.I)

# GHOST-V644-RELATIONAL-EVIDENCE: A numeric token existing in evidence does
# NOT validate an equality, similarity, or stability claim about two numbers.
# Charging-condition language must not borrow a thermal median in a long sentence.
F_NUM=r'(\d+(?:\.\d+)?)\s*(?:°\s*)?[fF]\b'
SPREAD_SOURCE=re.compile(r'\bspread\b.{0,33}?'+F_NUM,re.I)
MEDIAN_SOURCE_AFTER=re.compile(r'\b(?:historical\s+)?median(?:\s+(?:of|is|was|at))?\s*'+F_NUM,re.I)
MEDIAN_SOURCE_BEFORE=re.compile(F_NUM+r'\s*(?:historical\s+)?median\b',re.I)
SPREAD_SUBJECT=re.compile(r'\b(?:module|modules|cell|cells|pack[ -]?module)\b.{0,55}\bspread\b|\bspread\b.{0,30}\b(?:module|cell|historical|median|baseline)\b',re.I)
SPREAD_MATCH_WORD=re.compile(
    r'\b(?:match(?:es|ed|ing)?|equal(?:s|ed)?(?:\s+to)?|same\s+as|identical\s+to|'
    r'(?:in\s+line|consistent)\s+with|align(?:s|ed|ing)?(?:\s+(?:closely|exactly))?\s+with|'
    r'correspond(?:s|ed|ing)?\s+to|(?:very\s+)?close\s+to|'
    r'comparab(?:le|ility)\s+to|similar\s+to)\b',re.I)
SPREAD_NEGATED_MATCH=re.compile(
    r"\b(?:does\s+not|do\s+not|did\s+not|doesn.t|is\s+not|isn.t|not|cannot|can.t)"
    r"\s+(?:(?:exactly|quite|fully|necessarily|really)\s+){0,2}"
    r"(?:match(?:es)?|equal(?:s)?|align|correspond|look\s+similar|stay\s+consistent|"
    r"in\s+line\s+with|consistent\s+with|similar\s+to|close\s+to)\b",re.I)
SPREAD_NORMATIVE=re.compile(
    r'\b(?:normal|typical|within\s+(?:the\s+)?(?:expected|usual|normal)\s+range)\b',re.I)
SPREAD_DISTRIBUTION_INFERENCE=re.compile(
    r'\b(?:confirms?|demonstrates?|proves?|indicates?|shows?|suggests?)\b.{0,65}'
    r'\b(?:no\s+shift|unchanged\s+(?:module|cell|internal|temperature)?\s*distribution|'
    r'(?:module|cell|internal|temperature)?\s*distribution\s+(?:is\s+)?(?:stable|consistent|unchanged))\b'
    r'|\brather\s+than\s+(?:indicating|showing|suggesting)\s+(?:any|a)\s+shift\b',re.I)
CHARGE_HIST_KEY=re.compile(
    r'\b(?:historical|previous|usual|normal|typical|median|baseline|'
    r'consistent\s+with\s+(?:past|prior)|compared\s+to\s+past|'
    r'(?:similar|comparable)\s+(?:charging|sessions|history))\b',re.I)
CHARGE_PERFORMANCE_SUBJECT=re.compile(
    r'\b(?:charging(?:\s+(?:input|power|rate|speed|performance))?|'
    r'charge\s+(?:input|power|rate|speed)|input\s+power|power\s+input)\b',re.I)
NONCHARGE_EVIDENCE=re.compile(r'\b(?:module|cell|spread|thermal|temperature|pack|ambient|outside)\b',re.I)


def _spread_baseline_values(e):
    """Read values only from V5's verified thermal-comparison text, not model output.

    Unknown format -> None; NEVER guess a median or permit a match assertion.
    """
    text=(e.get('historical_baselines') or {}).get('thermal',{}).get('text','')
    if not isinstance(text,str):return None
    current=SPREAD_SOURCE.search(text)
    med=MEDIAN_SOURCE_AFTER.search(text) or MEDIAN_SOURCE_BEFORE.search(text)
    if not current or not med:return None
    try:
        a=Decimal(current.group(1));b=Decimal(med.group(1))
        if a<0 or b<0 or a>100 or b>100:return None
        return a,b
    except (InvalidOperation,ValueError):return None


def _thermal_spread_claim_error(sentence,e):
    """Reject false module-spread relationships, isolating other evidence clauses."""
    # A charging-baseline comparison before the module clause must not become
    # a claim that the module matches its own historical median (and vice versa).
    fragments=re.split(
        r'\s*,\s*(?:and|but|while|whereas|yet)\s+|[;:]\s*|'
        r'\s+and\s+(?=(?:the\s+)?(?:module|cell|pack[ -]?module)\b)',
        sentence,flags=re.I)
    for fragment in fragments:
        if not SPREAD_SUBJECT.search(fragment):continue
        comparison=SPREAD_MATCH_WORD.search(fragment)
        if comparison:
            # 'does not match' is an appropriate observation, not a positive match.
            scope=fragment[max(0,comparison.start()-38):comparison.end()]
            if not SPREAD_NEGATED_MATCH.search(scope) and not _negated_claim(fragment,comparison.start()):
                pair=_spread_baseline_values(e)
                # Median and current value must really be equal to support 'matches'.
                if pair is None:return 'module_spread_comparison_not_verified'
                if pair[0]!=pair[1]:return 'module_spread_false_baseline_match'
        if SPREAD_NORMATIVE.search(fragment) and ('median' in fragment or 'baseline' in fragment or 'past' in fragment):
            # A median does not establish the range of normal spread, even if identical.
            normative=SPREAD_NORMATIVE.search(fragment)
            if normative and not _negated_claim(fragment,normative.start()):
                return 'module_spread_typicality_unverified'
        inference=SPREAD_DISTRIBUTION_INFERENCE.search(fragment)
        if inference and not _negated_claim(fragment,inference.start()):
            return 'unsupported_module_spread_stability'
    return None


def _charging_history_claim(sentence):
    """Look for a charging-performance assertion in its OWN clause.

    E.g. 'while charging passively, and the *module spread* matches its
    historical median' is a thermal claim, not charging-history evidence.
    """
    # Split at strong clause boundaries before interpreting what 'historical'
    # describes. 'while charging' is contextual, not itself a performance claim.
    clauses=re.split(r'\s*,\s*(?:and|but|while|whereas|yet)\s+|[;:]\s*|\bwhereas\b',sentence,flags=re.I)
    for part in clauses:
        if not CHARGE_HIST_KEY.search(part):continue
        term=CHARGE_PERFORMANCE_SUBJECT.search(part)
        if not term:continue
        # An intervening temperature subject breaks the link between charge
        # conditions and a later historical *thermal* comparison.
        key=CHARGE_HIST_KEY.search(part)
        if key and NONCHARGE_EVIDENCE.search(part[term.end():key.start()]):continue
        # Exclude plain scene-setting: 'while charging passively' does not say
        # charging is normal, historical, or similar to a median.
        if re.match(r'\bcharging\s+passiv(?:e|ely)\b',part[term.start():],re.I):continue
        return True
    return False


def _approved_ambient_number(note, token_start, raw_number, e):
    ambient=e.get('instantaneous_temperature_difference')
    if not ambient or ambient['direction']=='equal':return False
    try:claimed=Decimal(raw_number.replace(',','')).normalize()
    except InvalidOperation:return False
    if claimed!=Decimal(str(ambient['magnitude_f'])).normalize():return False
    # All components must be in the same clause/sentence, with an explicit unit.
    boundaries=[m.start() for m in re.finditer(r'(?<!\d)[.!?](?!\d)|[;\n]',note)]
    start=max([p for p in boundaries if p<token_start]+[-1])+1
    end=min([p for p in boundaries if p>=token_start]+[len(note)])
    clause=note[start:end]
    number_offset=token_start-start
    for match in PACK_AMBIENT_CLAIM.finditer(clause):
        if match.start('value')!=number_offset:continue
        direction=match.group('direction').lower()
        if ambient['direction']=='above' and direction not in ('above','warmer than'):continue
        if ambient['direction']=='below' and direction not in ('below','cooler than'):continue
        # Require the comparison to actually concern the pack (not another sensor).
        prefix=clause[max(0,match.start()-110):match.start()].lower()
        if not re.search(r'\b(?:pack|battery)\b',prefix):continue
        if re.search(r'\b(?:charging\s+power|input\s+power|soc|battery\s+percent)\b',prefix[-55:]):continue
        return True
    return False


def validate(note,e):
    if not isinstance(note,str) or not 35<=len(note.strip())<=700:return 'invalid_length'
    lower=note.lower()
    if note.count('\n')>3:return 'too_many_lines'
    if BAD_CAUSE.search(note):return 'unsupported_cause_or_diagnosis'
    if WEATHER_CAUSE_CLAIM.search(note):return 'unsupported_cause_or_diagnosis'
    if BAD_VEHICLE_ACTION.search(note):return 'unsupported_vehicle_action'
    if BAD_SAFETY.search(note):return 'unsupported_safety_claim'
    if any(x in lower for x in ('estimated range of', 'confidence interval', 'guaranteed departure','can safely depart')):
        return 'unvalidated_forecast_claim'
    allowed=allowed_numbers(e)
    for match in NUM.finditer(note):
        found=match.group(0)
        try:v=Decimal(found.replace(',','')).normalize()
        except InvalidOperation:return 'malformed_number'
        if v not in allowed and not _approved_ambient_number(note,match.start(),found,e):
            return 'numerical_claim_not_in_verified_evidence'
    d=e.get('pack_snapshot_difference')
    # V6.4.1: inspect affirmative claims, not merely words appearing in caveats.
    temp_scope=('pack','battery','temperature','thermal')
    sentences=re.split(r'(?<=[.!?])\s+',lower)
    for sentence in sentences:
        if any(k in sentence for k in temp_scope):
            for match in CONTINUOUS_CLAIM.finditer(sentence):
                if not _negated_claim(sentence,match.start()):
                    return 'unsupported_continuous_temperature_trend'
            for match in COOL_WORDS.finditer(sentence):
                if _negated_claim(sentence,match.start()):continue
                if not d or d['direction']!='lower':
                    return 'unsupported_pack_temperature_decrease'
            for match in list(WARM_WORDS.finditer(sentence))+list(PACK_RISE.finditer(sentence)):
                if _negated_claim(sentence,match.start()):continue
                if not d or d['direction']!='higher':
                    # Warmer *than outside* is a present comparison, not a rise over time.
                    if not re.search(r'warmer than (?:the )?outside|above (?:the )?outside',sentence):
                        return 'unsupported_pack_temperature_increase'
            for match in BAD_COMPARISON.finditer(sentence):
                if not _negated_claim(sentence,match.start()):
                    return 'unvalidated_thermal_rate_or_baseline'
        # V6.4.4: subject-aware baseline gate avoids borrowing historical
        # MODULE SPREAD as evidence of charging performance in one sentence.
        if any(k in sentence for k in ('charging','charge input','charging power','input power')):
            if not e['historical_baselines'].get('charging') and _charging_history_claim(sentence):
                return 'charging_baseline_absent'
            if any(COOL_WORDS.finditer(sentence)) and any(k in sentence for k in ('power','charging','input')) and not e['existing_anomaly_findings']:
                # Check only an asserted charging-power drop, not a caveat about pack temperature.
                power_drop=re.search(r'\b(?:charging|input|power)(?:\s+\w+){0,5}\s+(?:fell|dropped|decreased|declined)\b',sentence)
                if power_drop and not _negated_claim(sentence,power_drop.end()-7):
                    return 'unsupported_charging_power_drop'
    # V6.4.4: numerical RELATIONSHIP validation, anchored to verified V5.
    # Must precede the earlier stability-only guard.
    for sentence in re.split(r'(?<=[.!?])\s+',note):
        reason=_thermal_spread_claim_error(sentence,e)
        if reason:return reason
    # A spread matching its median cannot prove unchanged module distribution.
    for m in SPREAD_OVERCLAIM.finditer(note):
        if not _negated_claim(note[max(0,m.start()-145):m.end()],m.start()-max(0,m.start()-145)):
            return 'unsupported_module_spread_stability'
    if 'six-hour' in lower and 'charging' in lower and 'no charging history' in lower and e['historical_baselines'].get('charging'):
        return 'cross_category_history_confusion'
    return None


def open_journal(db_path=JOURNAL):
    p=Path(db_path);p.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(str(p),timeout=10)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA busy_timeout=5000')
    db.executescript('''CREATE TABLE IF NOT EXISTS shadow_results (
        id INTEGER PRIMARY KEY, created INTEGER NOT NULL, batch TEXT NOT NULL,
        case_name TEXT NOT NULL, verdict TEXT NOT NULL, note TEXT NOT NULL,
        response_seconds REAL, output_tokens INTEGER, evidence_digest TEXT NOT NULL,
        feedback TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS shadow_batches ON shadow_results(batch,created);
    ''')
    return db


def record(batch,case_name,e,note,elapsed,tokens,verdict,db_path=None):
    if db_path is None:db_path=JOURNAL
    digest=hashlib.sha256(json.dumps(e,sort_keys=True).encode()).hexdigest()
    db=open_journal(db_path)
    try:
        row=db.execute('''INSERT INTO shadow_results(created,batch,case_name,verdict,note,
                  response_seconds,output_tokens,evidence_digest)
                  VALUES(?,?,?,?,?,?,?,?)''',
                  (int(time.time()),batch,case_name,verdict,str(note)[:1100],elapsed,tokens,digest))
        db.commit();return row.lastrowid
    finally:db.close()


def score(db_path=None):
    if db_path is None:db_path=JOURNAL
    if not Path(db_path).is_file():return {'total_tests':0,'accepted':0,'batches':0,'feedback':{}}
    db=sqlite3.connect('file:'+str(db_path)+'?mode=ro',uri=True)
    try:
        rows=db.execute('SELECT verdict,feedback,batch FROM shadow_results').fetchall()
        return {'total_tests':len(rows),'accepted':sum(a=='ACCEPTED' for a,_,_ in rows),
                'batches':len({b for _,_,b in rows}),
                'feedback':{n:sum(f==n for _,f,_ in rows) for n in ('helpful','not_helpful')}}
    finally:db.close()


def rate(result_id,choice,db_path=None):
    if db_path is None:db_path=JOURNAL
    if choice not in ('helpful','not_helpful'):raise ValueError('Feedback must be helpful or not_helpful')
    db=open_journal(db_path)
    try:
        row=db.execute('SELECT id FROM shadow_results WHERE id=?',(result_id,)).fetchone()
        if not row:raise ValueError('Result id not found')
        db.execute('UPDATE shadow_results SET feedback=? WHERE id=?',(choice,result_id))
        db.commit()
    finally:db.close()


def selftest():
    base={'readings':{'pack':'82.8°F','outside':'56.3°F','soc':'68%',
        'charging':'charging 1404 W reported','measured_right_now':'89/100',
        'projected_departure':'100/100','heater':'OFF','scenario':'charging_passive',
        'telemetry_age_sec':'60'},
        'comparisons':[{'category':'charging','text':'At matching reported conditions the median input was 1392 W across 5 days; now 1404 W.',
                         'narrative':'Similar to historical input'},
                       {'category':'thermal','text':'Module spread 0.9°F at similar temperature',
                        'narrative':'Comparable spread'}], 'anomalies':[]}
    past=[{'created':10000-57*60,'scenario':'charging_passive',
           'readings_json':json.dumps({'pack':'83.8°F','outside':'58.1°F','soc':'67%',
                                     'telemetry_age_sec':'60'})}]
    e=make_evidence(base,past,10000)
    d=e['pack_snapshot_difference']
    assert d and d['direction']=='lower' and d['pack_difference_f']==-1.0 and d['elapsed_minutes']==57,d
    assert e['historical_baselines']['charging']['text'].startswith('At matching')
    assert validate('Charging input is broadly in line with similar previous sessions. The pack measured slightly lower than the earlier saved reading.',e) is None
    assert validate('The battery pack fell to 82.8°F since our previous snapshot. Charging remains similar to its reported history.',e) is None
    assert validate('Charging power is at 9999 W and looks similar to earlier sessions.',e)=='numerical_claim_not_in_verified_evidence'
    assert validate('The pack is cooling faster than normal, and it must be due to a broken heater.',e)=='unsupported_cause_or_diagnosis'
    assert validate('Everything is safe to drive and no issues are possible.',e)=='unsupported_safety_claim'
    nobase=json.loads(json.dumps(e));nobase['historical_baselines'].pop('charging')
    assert validate('Charging is normal compared with historical sessions; no issue here.',nobase)=='charging_baseline_absent'
    notrend=json.loads(json.dumps(e));notrend['pack_snapshot_difference']=None
    assert validate('Charging is consistent with historical sessions. The pack temperature has dropped since the last snapshot.',notrend)=='unsupported_pack_temperature_decrease'
    warming=json.loads(json.dumps(e));warming['pack_snapshot_difference']['direction']='higher'
    assert validate('Charging input is in line with history. The battery pack has dropped compared with the earlier snapshot.',warming)=='unsupported_pack_temperature_decrease'
    stale=json.loads(json.dumps(base));stale['readings']['telemetry_age_sec']='450'
    try:make_evidence(stale,past,10000);assert False,'stale passed'
    except ValueError:pass
    with tempfile.TemporaryDirectory() as td:
        db=Path(td)/'test.sqlite3'
        rid=record('test','full',e,'Synthetic test response',1.2,30,'ACCEPTED',db)
        assert rid==1
        assert score(db)['accepted']==1
        rate(rid,'helpful',db)
        assert score(db)['feedback']['helpful']==1
    print('SELFTEST PASS: snapshot deltas, stale data, independent categories, numeric guards, trend gates, shadow journaling, feedback')


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('action',choices=['selftest','evidence','status','rate'])
    ap.add_argument('extra',nargs='*')
    args=ap.parse_args()
    if args.action=='selftest':selftest()
    elif args.action=='evidence':
        e=live_evidence()
        print('=== VERIFIED SENSOR REASONING ===')
        print(render_evidence(e))
        print('\n=== EVIDENCE AVAILABILITY ===')
        print(json.dumps({'qualified_baselines':list(e['historical_baselines']),
                          'pack_two_sample_delta':e['pack_snapshot_difference'],
                          'qualified_findings':len(e['existing_anomaly_findings'])},indent=2))
        print('Read-only: no inference, source edits or vehicle commands')
    elif args.action=='status':print(json.dumps(score(),indent=2))
    elif args.action=='rate':
        if len(args.extra)!=2:ap.error('rate requires <result-id> helpful|not_helpful')
        rate(int(args.extra[0]),args.extra[1]);print('Feedback recorded only in V6.4 shadow QA journal')

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print('V6.4 ERROR:',type(exc).__name__,str(exc),file=sys.stderr)
        sys.exit(1)
