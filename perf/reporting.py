"""Homogeneous aggregation and coverage; no claims from diagnostic runs."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from perf.evidence import validate
from perf.stats import summarize


def load_runs(directory):
    rows, rejected = [], []
    paths = [path for app in ('liteplayer', 'strawberry', 'audacious', 'tauon', 'deadbeef')
             for path in (Path(directory) / app).glob('*/*.json')]
    for path in sorted(paths):
        try:
            row = validate(json.loads(path.read_text()))
            row['evidence_file'] = str(path)
            rows.append(row)
        except (ValueError, TypeError, KeyError) as exc:
            rejected.append(dict(path=str(path), error=str(exc)))
    return rows, rejected


def aggregate(rows):
    groups = defaultdict(list)
    for row in rows:
        if row['validity'] != 'VALID':
            continue
        # Diagnostics are kept in a separate stratum and never count toward baseline.
        identity = row['provenance']
        env = row['environment']
        stable = {key: env.get(key) for key in ('kernel', 'machine', 'session', 'packages', 'native', 'os_release')}
        stable['probes'] = {key: {field: env.get('probes', {}).get(key, {}).get(field)
                                 for field in ('returncode', 'stdout')}
                            for key in ('cpu', 'storage', 'filesystem', 'display', 'desktop_version',
                                        'power_profile', 'power_services', 'tuned_profile', 'power_profile_dbus')}
        state = env.get('state', {})
        stable['power'] = {key: state.get(key) for key in ('governor', 'epp', 'platform_profile')}
        stable['ram_total'] = next((line for line in (state.get('meminfo') or '').splitlines()
                                    if line.startswith('MemTotal:')), None)
        stable['power_sources'] = {key: value for key, value in state.get('power_supply', {}).items()
                                   if key.endswith(('/online', '/status', '/type'))}
        stable['workload'] = env.get('synthetic_workload', {}).get('config_sha256')
        fingerprint = json.dumps(stable, sort_keys=True)
        prefix = (row['app'], row['scenario'], row['dataset'], row['cache_mode'], row['mode'],
                  identity['contract_sha256'], identity['source_sha256'], fingerprint,
                  row.get('manifest_sha256'), bool(row.get('diagnostic_only')),
                  row.get('configuration', {}).get('queue_size') if row['scenario']=='queue' else None,
                  row.get('configuration', {}).get('changed') if row['scenario']=='rescan' else None)
        observations = list(row['metrics'].get('observations', []))
        observations.extend(dict(metric=key, value=value) for key, value in row['metrics'].items()
                            if isinstance(value, (int, float)) and not isinstance(value, bool))
        for observation in observations:
            if observation.get('value') is not None:
                key = prefix + (observation['metric'], observation.get('operation', ''), observation.get('kind', ''))
                groups[key].append((observation['value'], row['run_id']))
                if observation.get('kind'):
                    groups[prefix+(observation['metric'], '', 'ALL')].append((observation['value'], row['run_id']))
    output = []
    for key, samples in sorted(groups.items(), key=lambda item: str(item[0])):
        app, scenario, dataset, cache, mode, contract, source, fingerprint, manifest, diagnostic, queue_size, changed, metric, operation, kind = key
        stats = summarize([value for value, _run in samples])
        output.append(dict(app=app, scenario=scenario, dataset=dataset, cache_mode=cache, mode=mode,
            contract_sha256=contract, source_sha256=source, environment_identity=fingerprint,
            manifest_sha256=manifest, diagnostic_only=diagnostic, queue_size=queue_size,
            changed=changed, metric=metric, operation=operation, kind=kind,
            run_count=len(set(run for _value, run in samples)), **stats))
    return output


def write_csv(path, rows):
    fields = list(rows[0]) if rows else ['app', 'scenario', 'dataset', 'metric', 'n', 'median', 'p95']
    with Path(path).open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def generate(results, docs):
    docs = Path(docs)
    results = Path(results)
    docs.mkdir(parents=True, exist_ok=True)
    rows, rejected = load_runs(results)
    aggregates = aggregate(rows)
    write_csv(results / 'perf0-results.csv', aggregates)
    baseline = [a for a in aggregates if a['app']=='liteplayer' and not a['diagnostic_only']]
    write_csv(results / 'liteplayer-baseline.csv', baseline)
    (results / 'liteplayer-baseline.json').write_text(json.dumps(dict(
        status='INCOMPLETE', aggregates=baseline, rejected_evidence=rejected,
        invalid_runs=[dict(file=r.get('evidence_file'), reason=r['invalid_reason']) for r in rows if r['validity']=='INVALID']), indent=2))
    invalid = Counter(row['invalid_reason'] for row in rows if row['validity']=='INVALID')
    counts = Counter(row['validity'] for row in rows)
    lines = ['# PERF0 report', '', 'Generated from retained evidence. Certification status: **D — INCONCLUSIVE**.', '',
             'No complete equivalent competitor baseline and manual gates are recorded. A valid individual',
             'sample is not a completed baseline. Diagnostic/offscreen/UNCONTROLLED values are excluded',
             'from the product comparison. No budget or winner is inferred.', '',
             f'Runs: {dict(counts)}. Rejected malformed evidence: {len(rejected)}.', '',
             '## Valid homogeneous aggregates', '',
             '| App | Scenario | Dataset | Metric | Operation/category | Diagnostic | n | Median | p95 | p99 |',
             '|---|---|---:|---|---|---|---:|---:|---:|---:|']
    for a in aggregates:
        label = a['operation'] or a['kind'] or '—'
        lines.append(f'| {a["app"]} | {a["scenario"]} | {a["dataset"]} | {a["metric"]} | {label} | {a["diagnostic_only"]} | {a["n"]} | {a["median"]:.3f} | {a["p95"]:.3f} | {a["p99"]:.3f} |')
    if not aggregates:
        lines.append('| — | — | — | NOT MEASURED | — | — | 0 | — | — | — |')
    lines.extend(['', '## Invalid runs (retained)', ''])
    lines.extend(f'- {count} × {reason}' for reason, count in invalid.items())
    lines.extend(['', '## Malformed evidence', '', '```json', json.dumps(rejected, ensure_ascii=False, indent=2), '```', '',
                  '## Evidence index', ''])
    lines.extend(f'- `{r["evidence_file"]}` — {r["validity"]}' for r in rows)
    (docs / 'perf0-report.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    baseline_lines = ['# LitePlayer baseline', '', '**INCOMPLETE — no performance certification.**', '',
                      '| Metric | 1k | 5k | 20k | 50k |', '|---|---|---|---|---|']
    for label, metric, stat in (('Startup TTI (ms)', 'tti_ms', 'median'),
                                ('Stable PSS (bytes)', 'median_stable_pss_bytes', 'median'),
                                ('Search backend p95 (ms)', 'search_backend_ms', 'p95'),
                                ('Reimport scan (ms)', 'scan_ms', 'median'),
                                ('Navigation handler (ms)', 'navigation_handler_ms', 'median')):
        cells = []
        for size in (1000, 5000, 20000, 50000):
            values = [a for a in baseline if a['dataset']==size and a['metric']==metric
                      and a['kind'] in ('', 'ALL')]
            if len(values)==1:
                a = values[0]
                cells.append(f'{a[stat]:.3f} (n={a["n"]}; partial coverage)')
            elif values:
                cells.append('multiple strata; see CSV')
            else:
                cells.append('NOT MEASURED')
        baseline_lines.append('| '+label+' | '+' | '.join(cells)+' |')
    baseline_lines.extend(['', 'Separate idle CPU, playback CPU, hidden CPU, background IO and physical TTFA:',
                           '**NOT MEASURED** in a controlled, certifiable series.', '',
                           'See perf0-report.md for any diagnostic or partial per-scenario aggregates.'])
    (docs / 'perf0-liteplayer-baseline.md').write_text('\n'.join(baseline_lines)+'\n')
    (results / 'liteplayer-baseline.md').write_text('\n'.join(baseline_lines)+'\n')
    return dict(rows=len(rows), aggregates=len(aggregates), invalid=dict(invalid), rejected=rejected)
