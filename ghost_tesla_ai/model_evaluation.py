"""Chronological model evidence and simple forecast references."""
from __future__ import annotations

import hashlib
import json
import time

import numpy as np

from .features import FEATURE_VERSION, V3_FEATURES

# Bump when dataset eligibility, split policy, or estimator settings change.
TRAINING_POLICY = "causal-origin-purged-target-v2"
TARGET_TREND = {
    "battery_level": "soc_delta_15m",
    "battery_temp_c": "pack_temp_delta_15m",
    "inside_temp_c": "cabin_temp_delta_15m",
}


def dataset_fingerprint(X, y, source_ids, source_ts, evidence, train_end, split, estimator=None):
    digest = hashlib.sha256()
    digest.update(json.dumps([TRAINING_POLICY, FEATURE_VERSION, V3_FEATURES, train_end, split, estimator], sort_keys=True).encode())
    for values, dtype in ((X, "<f8"), (y, "<f8"), (source_ids, "<i8"),
                          (source_ts, "<f8"), ([item[0] for item in evidence], "<f8"),
                          ([item[1] for item in evidence], "?")):
        array = np.ascontiguousarray(values, dtype=dtype)
        digest.update(str(array.shape).encode())
        digest.update(memoryview(array).cast("B"))
    return digest.hexdigest()


def purged_train_end(evidence, source_ts, split):
    """Remove all training labels reaching the first validation origin."""
    boundary = source_ts[split]
    return next((index for index in range(split) if evidence[index][0] >= boundary), split)


def independent_rows(old, source_ts, evidence, split, horizon_minutes):
    """Use live origin and outcome observations strictly beyond known incumbent data."""
    boundary = 0.0
    if old is not None:
        if old['test_end_ts'] is None or old['trained_at'] is None:
            return []
        horizon = horizon_minutes * 60
        boundary = max(float(old['trained_at']),
                       float(old['test_end_ts']) + horizon + max(300, horizon * .25))
    selected = []
    end = boundary
    for i in range(split, len(source_ts)):
        if evidence[i][1] and source_ts[i] > boundary and source_ts[i] >= end:
            selected.append(i)
            end = evidence[i][0]
    return selected


def coverage(indexes, source_ts, evidence):
    sessions = {(evidence[i][2], evidence[i][3]) for i in indexes if len(evidence[i]) >= 4}
    return {"windows": len(indexes), "days": day_count(source_ts[i] for i in indexes),
            "sessions": len(sessions)}


def genuine_improvement(truth, candidate, incumbent, baselines, groups, margin):
    if not len(truth) or not np.all(np.isfinite(candidate)):
        return False
    if any(not np.all(np.isfinite(reference)) for reference in baselines.values()):
        return False
    mae = error_stats(truth, candidate)["mae"]
    references = list(baselines.values())
    if incumbent is not None:
        references.append(incumbent)
    if not references or any(mae >= error_stats(truth, ref)["mae"] * margin for ref in references):
        return False
    # Withhold promotion when a meaningful live regime is insufficiently
    # sampled, or when aggregate improvement conceals regime-specific harm.
    for indexes, support in groups:
        if support["windows"] < 6 or support["days"] < 3 or support["sessions"] < 3:
            return False
        reference = min(error_stats(truth[indexes], ref[indexes])["mae"] for ref in references)
        candidate_mae = error_stats(truth[indexes], candidate[indexes])["mae"]
        if candidate_mae > max(reference * 1.10, reference + .15):
            return False
    return True


def day_count(times):
    return len({time.strftime('%Y-%m-%d', time.localtime(ts)) for ts in times})


def error_stats(actual, predicted):
    residual = np.asarray(predicted) - np.asarray(actual)
    return {"rows": int(residual.size), "mae": float(np.mean(np.abs(residual))),
            "bias": float(np.mean(residual))}


def baseline_predictions(X, spec, train_X, train_y):
    target = spec["target"]
    now = X[:, V3_FEATURES.index(target)]
    delta = X[:, V3_FEATURES.index(TARGET_TREND[target])]
    trend = now + np.nan_to_num(delta, nan=0.0) * (spec["horizon"] / 15)
    if target == "battery_level":
        trend = np.clip(trend, 0, 100)
    baselines = {"persistence": now, "recent_trend": trend}
    if target == "battery_temp_c":
        # Fit relaxation to ambient using only the training part of this split.
        temp_column = V3_FEATURES.index(target)
        outside_column = V3_FEATURES.index("outside_temp_c")
        gap = train_X[:, outside_column] - train_X[:, temp_column]
        actual_change = train_y - train_X[:, temp_column]
        def passive(matrix):
            return ((matrix[:, V3_FEATURES.index("active_fraction_15m")] == 0.0)
                    & (matrix[:, V3_FEATURES.index("speed_kmh")] == 0.0))
        valid = np.isfinite(gap) & (np.abs(gap) >= 1) & passive(train_X)
        if np.count_nonzero(valid) >= 40:
            weight = np.clip(np.median(actual_change[valid] / gap[valid]), 0, 1)
            outside = X[:, outside_column]
            baselines["ambient_relaxation"] = now + weight * np.where(np.isfinite(outside) & passive(X), outside - now, 0)
    return baselines
