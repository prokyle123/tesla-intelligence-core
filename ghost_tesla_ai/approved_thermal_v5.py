"""Read-only serving adapter for locally approved passive thermal corrections."""
import hashlib
import json
import math
import os
from pathlib import Path
import stat

MANIFEST=Path('/etc/ghost-tesla-ai/v5-approved-thermal.json')
POLICY='ghost-v5-passive-thermal-1'
SCOPES={'charging_passive','charge_complete_passive','unplugged_passive','stopped_passive'}


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),
                                     allow_nan=False).encode()).hexdigest()


def root_authorized(info):
    return info.st_uid==0 and not info.st_mode & 0o022


def load(path=MANIFEST):
    try:
        if not root_authorized(path.parent.stat(follow_symlinks=False)):
            return []
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
            metadata=os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or not root_authorized(metadata) or metadata.st_size>16384:
                return []
            data=json.loads(stream.read(16385))
        if data['policy']!=POLICY or set(data)!={'policy','records','sha256'}:
            return []
        if len(data['records'])>12 or data['sha256']!=digest({'policy':POLICY,'records':data['records']}):
            return []
        return [record for record in data['records'] if valid(record)]
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return []


def finite(value,low,high):
    return type(value) in (int,float) and low<=value<=high


def qualified(report):
    # Matches the existing prospective thermal assessor eligibility gate.
    return (report['state']=='qualified_shadow' and report['windows']>=20 and report['days']>=7
        and report['sessions']>=10 and finite(report['coverage'],.8,1)
        and finite(report['bias'],-1.5,1.5) and finite(report['corrected_mae'],0,100)
        and finite(report['original_mae'],0,100) and report['corrected_mae']<.95*report['original_mae'])


def valid(record):
    try:
        scope=record['scenario']
        return (scope in SCOPES and record['hours'] in (3,6) and len(record['vehicle_key'])==64
            and record['band'] in ('below_20f','20_to_32f','above_freezing')
            and isinstance(record['source'],str) and 0<len(record['source'])<=300
            and isinstance(record['generation'],str) and 1<=len(record['generation'])<=32
            and len(record['coefficients'])==3 and all(finite(c,-15,15) for c in record['coefficients'])
            and finite(record['half_width_f'],.1,30) and qualified(record['historical'])
            and qualified(record['prospective']) and 0<record['approved_at']<4e9)
    except (TypeError,KeyError,AttributeError):
        return False


def apply(cards, car, scenario, now, path=MANIFEST):
    eligible=load(path)
    if not eligible:
        return
    vehicle=digest(str(car))
    for card in cards:
        pack,outside=card.get('pack_f'),card.get('outside_f')
        if not card.get('range_calibrated') or not all(finite(value,-100,200) for value in (pack,outside)):
            continue
        band='below_20f' if outside<20 else '20_to_32f' if outside<32 else 'above_freezing'
        for record in eligible:
            if (record['vehicle_key'],record['scenario'],record['hours'],record['source'],record['band'])!=(
                    vehicle,scenario,card['hours'],card['source'],band) or record['approved_at']>now:
                continue
            a,b,c=record['coefficients']
            correction=max(-15,min(15,a+b*(pack-50)/30+c*(outside-50)/30))
            prediction=round(pack+correction,1)
            radius=record['half_width_f']
            card.update(pack_f=prediction,margin_f=round(prediction-outside,1),
                        range_f=[math.floor((prediction-radius)*10)/10,
                                 math.ceil((prediction+radius)*10)/10])
            card['range_evidence']={'status':'CALIBRATED','basis':'approved prospective passive thermal correction',
                'generation':record['generation'],'coverage':record['prospective']['coverage']}
            card['source']+=' · approved V5 thermal correction'
            break
