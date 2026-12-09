"""Frozen percentile convention; invalid rows never enter aggregates."""
from __future__ import annotations

import math
import statistics


def percentile(values, p):
    values = sorted(float(v) for v in values)
    if not values or not 0 <= p <= 1 or not all(math.isfinite(v) for v in values):
        raise ValueError('finite nonempty samples and percentile in [0,1] required')
    at = (len(values) - 1) * p
    low, high = math.floor(at), math.ceil(at)
    return values[low] + (values[high] - values[low]) * (at - low)


def summarize(values):
    values = list(values)
    if not values:
        return {'n': 0}
    percentile(values, .5)  # Validate before statistics can mask NaN/Inf.
    mean = statistics.mean(values)
    sd = statistics.pstdev(values)
    return dict(n=len(values), min=min(values), median=statistics.median(values),
                mean=mean, p90=percentile(values, .9), p95=percentile(values, .95),
                p99=percentile(values, .99), stddev=sd,
                high_variance=bool(mean and abs(sd / mean) > .2))
