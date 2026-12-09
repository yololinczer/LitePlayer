"""Methodology safety, frozen statistics, invalid evidence and aggregation."""
import copy
import json
import math

import pytest

from perf.environment import invalid_state
from perf.evidence import new_run, validate, write_run
from perf.reporting import aggregate, generate, load_runs
from perf.stats import percentile, summarize


def run():
    identity = dict(app_commit='app', contract_sha256='contract', source_sha256='source')
    row = new_run('liteplayer', 'search', 50000, 'WARM_OS', 'ISOLATED', identity, {})
    row.update(validity='VALID', invalid_reason=None)
    row['metrics']['observations'] = [dict(metric='search_ms', value=i) for i in range(1, 6)]
    return row


def test_statistics_hand_calculated_and_outliers_retained():
    data = [1, 2, 3, 4, 100]
    stats = summarize(data)
    assert stats['n'] == 5 and stats['mean'] == 22 and stats['median'] == 3
    assert stats['p95'] == pytest.approx(80.8) and stats['p99'] == pytest.approx(96.16)
    assert stats['stddev'] == pytest.approx(math.sqrt(1522))
    assert stats['high_variance']
    assert percentile([7], .99) == 7
    assert summarize([]) == {'n': 0}
    for data in ([], [float('nan')], [float('inf')]):
        with pytest.raises(ValueError):
            percentile(data, .5)


def test_validation_and_invalid_runs_survive_roundtrip(tmp_path):
    row = run()
    path = write_run(tmp_path, row)
    assert json.loads(path.read_text()) == row
    invalid = copy.deepcopy(row)
    invalid.update(validity='INVALID', invalid_reason='missed input', run_id='invalid')
    write_run(tmp_path, invalid)
    loaded, rejected = load_runs(tmp_path)
    assert len(loaded) == 2 and not rejected
    assert aggregate(loaded)[0]['n'] == 5
    invalid['invalid_reason'] = None
    with pytest.raises(ValueError):
        validate(invalid)
    row['metrics']['bad'] = float('nan')
    with pytest.raises(ValueError):
        write_run(tmp_path, row)


def test_aggregation_never_mixes_cache_contract_source_or_diagnostics():
    row = run()
    others = []
    for field, value in [('cache_mode', 'COLD_OS'), ('mode', 'UNCONTROLLED'), ('diagnostic_only', True)]:
        other = copy.deepcopy(row)
        other[field] = value
        others.append(other)
    other = copy.deepcopy(row)
    other['provenance']['contract_sha256'] = 'different'
    others.append(other)
    other = copy.deepcopy(row)
    other['provenance']['source_sha256'] = 'different'
    others.append(other)
    for state in ({'governor': {'cpu': 'powersave'}}, {'governor': {'cpu': 'performance'}}):
        other = copy.deepcopy(row)
        other['environment']['state'] = state
        others.append(other)
    warmup = copy.deepcopy(row)
    warmup['validity'] = 'WARMUP'
    groups = aggregate([row, *others, warmup])
    assert len(groups) == 8
    assert all(group['n'] == 5 for group in groups)


def test_report_does_not_turn_empty_evidence_into_pass(tmp_path):
    results = tmp_path / 'results'
    docs = tmp_path / 'docs'
    results.mkdir()
    generated = generate(results, docs)
    assert generated['aggregates'] == 0
    assert 'INCONCLUSIVE' in (docs / 'perf0-report.md').read_text()
    assert 'NOT MEASURED' in (docs / 'perf0-liteplayer-baseline.md').read_text()
    assert json.loads((results / 'liteplayer-baseline.json').read_text())['status'] == 'INCOMPLETE'


def test_hwmon_thermal_source_and_power_invalidation():
    baseline = dict(hwmon={'class/hwmon/hwmon0/name': 'k10temp',
                           'class/hwmon/hwmon0/temp1_input': '50000'},
                    thermal_throttle={'cpu/count': '0'}, governor={'cpu': 'performance'},
                    power_supply={'BAT0/capacity': '80', 'BAT0/status': 'Discharging'})
    after = copy.deepcopy(baseline)
    after['power_supply']['BAT0/capacity'] = '79'
    assert invalid_state(baseline, after) == []
    after['hwmon']['class/hwmon/hwmon0/temp1_input'] = '85000'
    after['thermal_throttle']['cpu/count'] = '1'
    reasons = invalid_state(baseline, after)
    assert any('85C' in r for r in reasons) and any('throttling' in r for r in reasons)
    after['power_supply']['BAT0/status'] = 'Charging'
    assert any('power source' in r for r in invalid_state(baseline, after))


def test_json_schema_matches_run(tmp_path):
    from perf.evidence import ROOT
    schema = json.loads((ROOT / 'perf/schemas/run.schema.json').read_text())
    row = run()
    assert set(schema['required']) <= row.keys()
    assert set(schema['properties']['validity']['enum']) == {'VALID', 'INVALID', 'WARMUP'}
    for field, bad in [('dataset', '50000'), ('metrics', []), ('app', None), ('invalid_reason', 17)]:
        invalid = copy.deepcopy(row)
        invalid[field] = bad
        with pytest.raises(ValueError):
            validate(invalid)
