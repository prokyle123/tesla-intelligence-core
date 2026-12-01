"""Conservative, read-only historical behavior checks. No diagnosis or vehicle action."""
import math, statistics
from datetime import datetime, timezone
import adaptive_v4 as a

OPTIONAL=('charger_voltage','charge_current_request','plugged_in')

def field(r,k):
    try: return a.num(r[k])
    except (KeyError,IndexError): return None

def comparable(r, anchor, kind):
    expected='charging' if kind=='CHARGE_POWER' else 'disconnected'
    if a.mode(r)!=expected or a.mode(anchor)!=expected: return False
    for key,tol in (('outside_temp_c',3),):
        x,y=field(r,key),field(anchor,key)
        if x is None or y is None or abs(x-y)>tol: return False
    soc=field(r,'battery_level'); pack=field(r,'battery_temp_c')
    if soc is None or not 0<=soc<=100 or pack is None or not -50<=pack<=110: return False
    if kind=='CHARGE_POWER':
        if field(r,'plugged_in')!=1: return False
        for key,tol in (('charger_voltage',5),('charge_current_request',1)):
            x,y=field(r,key),field(anchor,key)
            if x is None or y is None or x<=0 or y<=0 or abs(x-y)>tol: return False
        p=field(r,'charge_input_kw')
        if p is None or not 0<=p<=3: return False
    else:
        if field(r,'plugged_in')!=0: return False
    return True

def start_match(r,anchor):
    return all(field(r,k) is not None and field(anchor,k) is not None and abs(field(r,k)-field(anchor,k))<=tol for k,tol in (('battery_level',10),('battery_temp_c',3)))

def metric(rows,kind):
    h=(rows[-1]['ts']-rows[0]['ts'])/3600
    if kind=='PARK_DRAIN': return (field(rows[0],'battery_level')-field(rows[-1],'battery_level'))/h
    # Time-weighted trapezoidal average of directly reported charging input, not efficiency.
    return sum((field(x,'charge_input_kw')+field(y,'charge_input_kw'))*.5*(y['ts']-x['ts']) for x,y in zip(rows,rows[1:]))/(h*3600)*1000

def assess(rows,kind):
    duration=1800 if kind=='CHARGE_POWER' else 7200
    margin=200 if kind=='CHARGE_POWER' else 0.75
    result={'status':'no_comparable_current_window'}
    if not rows:return result
    end=rows[-1]; current=[]
    for r in reversed(rows):
        if not comparable(r,end,kind) or (current and not 0<current[-1]['ts']-r['ts']<=300): break
        current.append(r)
        if end['ts']-r['ts']>=duration-150: break
    if not current or not duration-150<=end['ts']-current[-1]['ts']<=duration+150:return result
    current.reverse(); start=current[0]; actual=metric(current,kind)
    samples=[]; days=set(); window=[]; previous=None
    for r in rows:
        if r['ts']>=start['ts']:break
        good=comparable(r,end,kind)
        if not good or (previous is not None and not 0<r['ts']-previous<=300):window=[]
        if good:
            if not window and start_match(r,start):window=[r]
            elif window:
                window.append(r); elapsed=r['ts']-window[0]['ts']
                if elapsed>=duration-150:
                    if elapsed<=duration+150:
                        samples.append(metric(window,kind)); days.add(datetime.fromtimestamp(window[0]['ts'],timezone.utc).date())
                    window=[]
        previous=r['ts']
    result={'status':'collecting','observed':round(actual,2),'windows':len(samples),'days':len(days),'unit':'W' if kind=='CHARGE_POWER' else 'percentage points/h'}
    if len(samples)<12 or len(days)<3:return result
    low,high=a.quantile(samples,.1),a.quantile(samples,.9)
    alert=actual<low-margin if kind=='CHARGE_POWER' else actual>high+margin
    result.update(status='watch' if alert else 'no_watch_threshold_crossed',p10=round(low,2),p90=round(high,2),median=round(statistics.median(samples),2),margin=margin)
    return result

def evaluate(rows):
    out={}; findings=[]
    for kind,title in (('CHARGE_POWER','Sustained reported charging input'),('PARK_DRAIN','Parked unplugged SOC loss')):
        r=assess(rows,kind);out[kind]=r
        if r['status']=='no_comparable_current_window':continue
        unit=r['unit']; desc=f"{title}: {r['observed']:g} {unit}. "
        if r['status']=='collecting':desc+=f"Comparable history collecting ({r['windows']} nonoverlapping windows, {r['days']} UTC days); no classification."
        else:
            desc+=f"Historical central 80%: {r['p10']:g} to {r['p90']:g} {unit} ({r['windows']} windows, {r['days']} UTC days). "
            desc+='Watch threshold crossed; cause unknown.' if r['status']=='watch' else 'One-sided watch threshold not crossed.'
        desc+= ' Reported input, not wall efficiency.' if kind=='CHARGE_POWER' else ' SOC is not a direct energy meter.'
        findings.append({'id':kind,'severity':'watch' if r['status']=='watch' else 'info','text':desc})
    return out,findings
