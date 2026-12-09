import hashlib

import mutagen
import pytest

from perf.datasets import generate_dataset, load_manifest


def test_dataset_is_deterministic_portable_and_readable(tmp_path):
    first = tmp_path / 'first'
    second = tmp_path / 'second'
    manifest = generate_dataset(first, 18, playback_seconds=1)
    assert manifest == generate_dataset(second, 18, playback_seconds=1)
    assert load_manifest(first) == manifest
    assert manifest['count'] == 18
    assert manifest['distribution'] == {'flac': 6, 'm4a': 6, 'wav': 6}
    assert len(manifest['queries']) == 550
    assert {row['kind'] for row in manifest['queries']} == {'exact_title', 'partial_title', 'artist', 'album', 'prefix', 'substring', 'unicode', 'cyrillic', 'absent', 'common', 'high_cardinality'}
    for record in manifest['files'] + manifest['playback']:
        assert not record['path'].startswith('/')
        path = first / record['path']
        assert hashlib.sha256(path.read_bytes()).hexdigest() == record['sha256']
        assert mutagen.File(path) is not None
    assert all(q['expected_total'] == 0 for q in manifest['queries'] if q['kind'] == 'absent')
    assert all(q['expected_total'] > 0 for q in manifest['queries'] if q['kind'] != 'absent')
    assert manifest['artwork'] == 'none; cover-free corpus'
    assert len(manifest['playback']) == 3
    assert mutagen.File(first / 'playback/tone.m4a').info.sample_rate == 48000
    assert not manifest['files'][0]['tags'].get('title')


def test_nonempty_destination_is_never_overwritten(tmp_path):
    marker = tmp_path / 'keep'
    marker.write_text('mine')
    with pytest.raises(FileExistsError):
        generate_dataset(tmp_path, 3)
    assert marker.read_text() == 'mine'


def test_count_must_be_positive(tmp_path):
    with pytest.raises(ValueError):
        generate_dataset(tmp_path / 'new', 0)


def test_queries_are_diverse_and_counts_match_index_semantics(tmp_path):
    from pathlib import Path
    from core.local_library import search_text

    manifest = generate_dataset(tmp_path / 'corpus', 100, playback_seconds=0.1)
    queries = manifest['queries']
    assert manifest['query_count'] == 550
    assert manifest['unique_query_count'] == len({q['query'] for q in queries})
    assert manifest['unique_query_count'] > 100
    assert set(manifest['query_category_counts'].values()) == {50}
    assert len({q['query'] for q in queries if q['kind'] == 'absent'}) == 50
    assert all(q['query'] == ' '.join(q['query'].split()) for q in queries)
    keys = []
    for row in manifest['files']:
        tags = row['tags']
        keys.append(search_text(' '.join((tags.get('title', Path(row['path']).stem),
                                          tags.get('artist', 'Unknown Artist'),
                                          tags.get('album', 'Unknown Album')))))
    for row in queries:
        expected = sum(search_text(row['query']) in key for key in keys)
        assert row['expected_total'] == expected
        assert row['expected_limit20'] == min(expected, 20)
    assert all(q['expected_total'] > 20 for q in queries if q['kind'] == 'high_cardinality')
    by_kind = {kind: {q['query'] for q in queries if q['kind'] == kind}
               for kind in manifest['query_category_counts']}
    assert all(len(by_kind[kind]) > 10 for kind in ('exact_title', 'artist', 'album', 'substring'))
