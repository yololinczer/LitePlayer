"""Functional offscreen probe checks; these are not performance evidence."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from core.database import DatabaseManager
from core.local_library import LibraryStore
from perf.datasets import generate_dataset
from services.library_service import LibraryScanner

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def indexed_fixture(tmp_path_factory):
    root = tmp_path_factory.mktemp('perf0-probe')
    dataset = root / 'dataset'
    manifest = generate_dataset(dataset, 12, playback_seconds=1)
    profile = root / 'indexed'
    profile.mkdir()
    db = DatabaseManager(profile / 'liteplayer.db')
    store = LibraryStore(db.db_path)
    store.add_folder(dataset / 'library')
    scanner = LibraryScanner(store, artwork_dir=profile / 'covers')
    counts = scanner.scan(store.begin_scan())
    assert counts['new'] == 12 and counts['errors'] == 0
    assert len(store.tracks()) == 12
    return root, dataset, profile, manifest


def run_probe(indexed_fixture, tmp_path, scenario, **options):
    _, dataset, indexed, _ = indexed_fixture
    profile = tmp_path / 'profile'
    shutil.copytree(indexed, profile)
    output = tmp_path / 'probe.json'
    config = {'scenario': scenario, 'dataset': 12, 'manifest': str(dataset / 'manifest.json'),
              'output': str(output), 'timeout': 75, **options}
    config_path = tmp_path / 'config.json'
    config_path.write_text(json.dumps(config))
    env = os.environ.copy()
    env.update(QT_QPA_PLATFORM='offscreen', LITEPLAYER_DATA_DIR=str(profile),
               LITEPLAYER_PERF_CONFIG=str(config_path), PYTHONHASHSEED='1701')
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/perf/launch_probe.py')],
                            cwd=ROOT, env=env, text=True, capture_output=True, timeout=90)
    logs = f'stdout:\n{result.stdout}\nstderr:\n{result.stderr}'
    assert result.returncode == 0, logs
    assert output.exists(), logs
    data = json.loads(output.read_text())
    assert data['status'] == 'DONE', f"status={data['status']} errors={data['errors']} measurements={len(data['measurements'])}\n{logs}"
    assert not data['errors'], f'{data}\n{logs}'
    assert data['indexed_count'] == 12
    return data


def test_startup(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'startup')
    milestones = data['milestones_ns']
    assert all(key in milestones for key in ('T1', 'T2', 'T3', 'T4'))
    assert milestones['T1'] <= milestones['T3'] <= milestones['T4']


def test_navigation(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'navigation', operations=12)
    rows = [x for x in data['measurements'] if x['metric'] == 'navigation_handler_ms']
    assert len(rows) == 12
    assert len({x['operation'] for x in rows}) == 6


def test_search(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'search')
    for name in ('backend', 'global_ui', 'library_filter'):
        rows = [x for x in data['measurements'] if x['metric'] == f'search_{name}_ms']
        assert len(rows) == 550
        manifest = indexed_fixture[3]
        for row, query in zip(rows, manifest['queries']):
            assert row['count'] == query['expected_total' if name == 'library_filter' else 'expected_limit20']


def test_queue(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'queue', operations=22, queue_size=100)
    rows = [x for x in data['measurements'] if x['metric'] == 'queue_handler_ms']
    assert len(rows) == 22
    assert len({x['operation'] for x in rows}) == 11


def test_reload(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'reload', operations=2)
    assert len([x for x in data['measurements'] if x['metric'] == 'library_reload_ms']) == 2


def test_scroll(indexed_fixture, tmp_path):
    data = run_probe(indexed_fixture, tmp_path, 'scroll', duration=0.2)
    assert any(x['metric'] == 'scroll_loop_interval_ms' for x in data['measurements'])


def test_probe_import_is_guarded_by_opt_in():
    tree = ast.parse((ROOT / 'main.py').read_text())
    guards = [node for node in ast.walk(tree) if isinstance(node, ast.If)
              and any(isinstance(n, ast.Constant) and n.value == 'LITEPLAYER_PERF_CONFIG'
                      for n in ast.walk(node.test))]
    assert any(any(isinstance(n, ast.ImportFrom) and n.module == 'perf.qt_probe'
                   for n in ast.walk(guard)) for guard in guards)
    assert sum(isinstance(n, ast.ImportFrom) and n.module == 'perf.qt_probe'
               for n in ast.walk(tree)) == 1
