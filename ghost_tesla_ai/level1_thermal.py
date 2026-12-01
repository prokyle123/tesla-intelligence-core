"""Local Level 1 heat fit loader and bounded, constant-power thermal response."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
import stat
from pathlib import Path

FIT_PATH = Path('/etc/ghost-tesla-ai/level1-thermal-v52.json')
HORIZON_HOURS = 12
POLICY = 'ghost-level1-thermal-5.2'


def vehicle_key(car):
    return hashlib.sha256(str(car).encode()).hexdigest()


@dataclass(frozen=True)
class Fit:
    trained_through: float
    retention_rate: float
    retention_events: int
    heat_f_per_kwh: float
    sessions: int
    days: int
    power_min_kw: float
    power_max_kw: float

    @property
    def generation(self):
        key = hashlib.sha256(repr(self).encode()).hexdigest()[:16]
        return f'5.2-level1-{key}'


@lru_cache(maxsize=4)
def _load(path, modified_ns, changed_ns):
    with path.open() as stream:
        data = json.loads(stream.read(16385))
    if data['policy'] != POLICY:
        return {}
    fits = {}
    for key, values in data['vehicles'].items():
        fit = Fit(**values)
        if (all(type(value) in (int, float) and math.isfinite(value) for value in values.values())
                and 0 < fit.trained_through < 4e9 and .002 < fit.retention_rate < 1.5
                and fit.retention_events >= 1 and 0 <= fit.heat_f_per_kwh <= 10 and fit.sessions >= 5 and fit.days >= 3
                and .15 < fit.power_min_kw <= fit.power_max_kw <= 2):
            fits[key] = fit
    return fits


def load(car, now, path=None):
    try:
        path = path or FIT_PATH
        info = path.stat(follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > 16384):
            return None
        fit = _load(path, info.st_mtime_ns, info.st_ctime_ns).get(vehicle_key(car))
        return fit if fit and fit.trained_through < now else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def response(rate, hours):
    """Integrated heat input after first-order cooling, in effective hours."""
    return -math.expm1(-rate * hours) / rate
