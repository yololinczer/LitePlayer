"""Isolated real production scanner, no fixture metadata reader substitutions."""
from pathlib import Path
import json
import os
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.database import DatabaseManager
from core.local_library import LibraryStore
from services.library_service import LibraryScanner
from perf.terminal import publish_terminal

config = json.loads(Path(sys.argv[1]).read_text())
result = dict(status='ERROR', counts=None, measurements=[], errors=[])
try:
    root = Path(config['dataset_root'])
    manifest = json.loads((root / 'manifest.json').read_text())
    profile = Path(os.environ['LITEPLAYER_DATA_DIR'])
    db = DatabaseManager(profile / 'liteplayer.db')
    store = LibraryStore(db.db_path)
    scenario = config['scenario']
    library = root / 'library'
    if scenario in ('rescan', 'delete', 'rename'):
        # All mutations happen on a private copy; shared corpus is immutable.
        library = profile / 'private-library'
        shutil.copytree(root / 'library', library)
    store.add_folder(library)
    scanner = LibraryScanner(store, artwork_dir=profile / 'covers')
    if scenario in ('rescan', 'delete', 'rename'):
        initial = scanner.scan(store.begin_scan())
        result['initial_counts'] = initial
        if initial['errors']:
            raise ValueError(f'initial metadata errors: {initial["errors"]}')
        assert initial['new'] == manifest['count'], initial
        files = [library / Path(row['path']).relative_to('library') for row in manifest['files']]
        changed = config.get('changed', 1)
        if scenario == 'rescan':
            for path in files[:changed]:
                stat = path.stat()
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns+1_000_000_000))
        elif scenario == 'delete':
            for path in files[:100]:
                path.unlink()
        else:
            for path in files[:100]:
                path.rename(path.with_name('moved-'+path.name))
    start = time.monotonic_ns()
    counts = scanner.scan(store.begin_scan())
    result['counts'] = counts
    end = time.monotonic_ns()
    elapsed = (end-start)/1e6
    result['workload_window'] = dict(start_ns=start, end_ns=end)
    rows = store.tracks()
    if counts['errors']:
        raise ValueError(f'metadata errors: {counts["errors"]}')
    expected = manifest['count']
    assert sum(row['availability'] == 'AVAILABLE' for row in rows) == expected - (100 if scenario == 'delete' else 0)
    if scenario in ('scan', 'prepare'):
        assert counts['new'] == expected
    elif scenario == 'rescan':
        assert counts['changed'] == config['changed'] and counts['unchanged'] == expected-config['changed'], counts
    elif scenario == 'delete':
        assert counts['missing'] == 100, counts
    elif scenario == 'rename':
        assert counts['missing'] == counts['new'] == 100, counts
    result.update(status='DONE', measurements=[dict(metric=f'{scenario}_ms', value=elapsed, changed=config.get('changed'))],
                  indexed_count=len(rows), available_count=sum(row['availability']=='AVAILABLE' for row in rows))
except Exception as exc:
    result['errors'].append(f'{type(exc).__name__}: {exc}')
sys.exit(publish_terminal(config, result))
