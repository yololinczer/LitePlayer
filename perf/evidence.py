"""Run provenance, strict finite JSON, validation and durable evidence."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / 'docs/perf/perf0-benchmark-contract.md'


def command(args, timeout=10):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=timeout, cwd=ROOT)
        return dict(command=args, returncode=result.returncode,
                    stdout=result.stdout.strip(), stderr=result.stderr.strip())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return dict(command=args, returncode=None, stdout='', stderr=str(exc))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def provenance():
    paths = sorted(p for base in ('main.py', 'audio', 'core', 'integrations', 'services',
                                  'ui', 'utils', 'native', 'perf', 'scripts/perf')
                   for p in ([ROOT / base] if (ROOT / base).is_file() else (ROOT / base).rglob('*'))
                   if p.is_file() and p.suffix in ('.py', '.rs', '.toml', '.lock')
                   and 'target' not in p.relative_to(ROOT).parts)
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(bytes.fromhex(sha(path)))
    return dict(app_commit=command(['git', 'rev-parse', 'HEAD'])['stdout'],
                harness_commit=command(['git', 'rev-parse', 'HEAD'])['stdout'],
                dirty=bool(command(['git', 'status', '--porcelain'])['stdout']),
                source_sha256=digest.hexdigest(), contract_sha256=sha(CONTRACT),
                python=sys.version, executable=sys.executable,
                python_optimization=sys.flags.optimize,
                build_mode='source checkout; native artifact separately identified',
                harness_uncommitted=True)


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def validate(row):
    required = ('schema_version', 'run_id', 'timestamp', 'app', 'version', 'scenario',
                'dataset', 'cache_mode', 'mode', 'environment', 'metrics', 'validity',
                'invalid_reason', 'provenance')
    if any(key not in row for key in required):
        raise ValueError('missing required run fields')
    for key in ('run_id', 'timestamp', 'app', 'version', 'scenario'):
        if not isinstance(row[key], str) or not row[key]:
            raise ValueError(f'{key} must be a nonempty string')
    if type(row['dataset']) is not int or row['dataset'] < 0:
        raise ValueError('dataset must be a nonnegative integer')
    if any(not isinstance(row[key], dict) for key in ('environment', 'metrics', 'provenance')):
        raise ValueError('environment/metrics/provenance must be objects')
    if row['schema_version'] != 1 or row['validity'] not in ('VALID', 'INVALID', 'WARMUP'):
        raise ValueError('invalid schema version/validity')
    if row['validity'] == 'INVALID' and not row['invalid_reason']:
        raise ValueError('invalid run requires reason')
    if row['invalid_reason'] is not None and not isinstance(row['invalid_reason'], str):
        raise ValueError('invalid reason must be string or null')
    if row['validity'] == 'VALID' and row['invalid_reason']:
        raise ValueError('valid run cannot contain invalid reason')
    if row['cache_mode'] not in ('COLD_OS', 'WARM_OS', 'WARM_APP', 'N/A'):
        raise ValueError('unknown cache mode')
    if row['mode'] not in ('ISOLATED', 'REALISTIC_WORKLOAD', 'UNCONTROLLED'):
        raise ValueError('unknown environment mode')
    def check(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('nonfinite evidence')
        if isinstance(value, dict):
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
    check(row)
    return row


def new_run(app, scenario, dataset, cache_mode, mode, identity, environment):
    return dict(schema_version=1, run_id=uuid.uuid4().hex, timestamp=timestamp(),
                app=app, version=identity['app_commit'], scenario=scenario, dataset=dataset,
                cache_mode=cache_mode, mode=mode, provenance=identity,
                environment=environment, metrics={}, validity='INVALID',
                invalid_reason='collector has not completed')


def write_run(directory, row):
    validate(row)
    directory = Path(directory) / row['app'] / row['scenario']
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (row['run_id'] + '.json')
    temporary = path.with_suffix('.tmp')
    with temporary.open('x', encoding='utf-8') as handle:
        json.dump(row, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    return path
