"""End-to-end collector/worker safety on tiny fixtures, never baseline evidence."""
import importlib.util
import hashlib
import shutil
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from mutagen.flac import FLAC
from perf.datasets import generate_dataset, _queries
from perf.evidence import provenance

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def original_corpus(tmp_path_factory):
    path = tmp_path_factory.mktemp('perf0-unmodified-corpus')
    generate_dataset(path, 120, playback_seconds=1)
    return path


@pytest.fixture(scope='module')
def corpus(original_corpus, tmp_path_factory):
    # Functional tagged control fixture only; never performance baseline data.
    path = tmp_path_factory.mktemp('perf0-tagged-control') / 'corpus'
    shutil.copytree(original_corpus, path)
    manifest_path = path / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    modified = 0
    for row in manifest['files']:
        if row['path'].endswith('.flac') and not row['tags'].get('title'):
            values = {'title': f'Control title {modified}', 'artist': 'Control artist',
                      'album': 'Control album'}
            media = FLAC(path / row['path'])
            for key, value in values.items():
                media[key] = value
            media.save()
            row['tags'].update(values)
            row['sha256'] = hashlib.sha256((path / row['path']).read_bytes()).hexdigest()
            modified += 1
    assert modified == 3
    manifest['fixture_kind'] = 'tagged control for functional tests only; not baseline'
    manifest['queries'] = _queries(manifest['files'])
    manifest['query_count'] = len(manifest['queries'])
    manifest['unique_query_count'] = len({row['query'] for row in manifest['queries']})
    manifest['query_category_counts'] = dict(sorted(Counter(row['kind'] for row in manifest['queries']).items()))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return path


@pytest.mark.parametrize('scenario,changed', [('scan', 0), ('rescan', 0), ('rescan', 1),
                                             ('rescan', 100), ('delete', 0), ('rename', 0)])
def test_real_scanner_workers_and_private_mutation(corpus, tmp_path, scenario, changed):
    profile = tmp_path / 'profile'
    profile.mkdir()
    output = tmp_path / 'output.json'
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(scenario=scenario, changed=changed,
                                      dataset_root=str(corpus), output=str(output))))
    env = dict(os.environ, LITEPLAYER_DATA_DIR=str(profile))
    subprocess.run([sys.executable, str(ROOT/'scripts/perf/backend_worker.py'), str(config)],
                   env=env, cwd=ROOT, check=True, capture_output=True, timeout=30)
    row = json.loads(output.read_text())
    assert row['status']=='DONE' and row['counts']['errors']==0
    assert row['available_count']==(20 if scenario=='delete' else 120)
    assert len(list((corpus/'library').rglob('*.*')))==120
    if scenario=='rescan':
        assert row['counts']['changed']==changed


def test_external_runner_captures_probe_and_live_tree(corpus, tmp_path):
    spec = importlib.util.spec_from_file_location('perf0_runner', ROOT/'scripts/perf/run_perf0.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    args = module.parse_args(['--mode', 'UNCONTROLLED', '--smoke', '--results', str(tmp_path/'results')])
    manifest = corpus/'manifest.json'
    prepared = tmp_path/'profile'
    identity = provenance()
    warmup = module.execute(args, 'prepare', 120, manifest, prepared, {}, identity, warmup=True)
    assert warmup['validity']=='WARMUP', warmup['invalid_reason']
    result = module.execute(args, 'startup', 120, manifest, prepared, {}, identity)
    assert result['validity']=='VALID', result['invalid_reason']
    assert result['diagnostic_only']
    assert result['metrics']['tti_ms'] >= 0
    assert result['raw_probe']['indexed_count']==120
    assert result['resource_samples']
    assert all(sample['tree']['complete'] for sample in result['resource_samples'])
    assert not result['coverage']['certified']


def test_unmodified_missing_flac_tags_import_successfully(original_corpus, tmp_path):
    profile = tmp_path / 'profile'
    profile.mkdir()
    output = tmp_path / 'output.json'
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(dict(scenario='scan', changed=0,
                                      dataset_root=str(original_corpus), output=str(output))))
    env = dict(os.environ, LITEPLAYER_DATA_DIR=str(profile))
    result = subprocess.run([sys.executable, str(ROOT/'scripts/perf/backend_worker.py'), str(config)],
                            env=env, cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert output.exists(), f'stdout={result.stdout} stderr={result.stderr}'
    row = json.loads(output.read_text())
    assert result.returncode == 0, result.stderr
    assert row['status'] == 'DONE'
    assert row['counts']['errors'] == 0
    assert row['available_count'] == 120
    assert not row.get('errors')
    manifest = json.loads((original_corpus/'manifest.json').read_text())
    assert sum(not row['tags'].get('title') for row in manifest['files']) == 10
    for record in manifest['files']:
        assert hashlib.sha256((original_corpus/record['path']).read_bytes()).hexdigest() == record['sha256']
