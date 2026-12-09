"""Golden corpus and boundary regressions; no live providers or user data."""
from dataclasses import asdict, FrozenInstanceError, replace
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core.metadata_normalization import (
    DurationUnit, NormalizedTrackFields, extract_featured_artists, normalize_album,
    normalize_artist, normalize_artists, normalize_canonical_track, normalize_duration_ms,
    normalize_text, normalize_title, normalize_track_fields,
)

CORPUS = json.loads((Path(__file__).parent / "fixtures/metadata_normalization.json").read_text())
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("case", CORPUS, ids=lambda row: row["id"])
def test_golden_corpus(case):
    operation, value = case["operation"], case["input"]
    functions = {"text": normalize_text, "artist": normalize_artist, "album": normalize_album,
                 "features": extract_featured_artists, "artists": normalize_artists}
    if operation == "title":
        result = asdict(normalize_title(value))
    elif operation == "duration":
        result = normalize_duration_ms(value, unit=case["unit"])
    else:
        result = functions[operation](value)
    assert json.loads(json.dumps(result, ensure_ascii=False)) == case["expected"]


@pytest.mark.parametrize("case", [row for row in CORPUS if row["operation"] in {"text", "artist", "album"}], ids=lambda row: row["id"])
def test_low_level_idempotence(case):
    helper = {"text": normalize_text, "artist": normalize_artist, "album": normalize_album}[case["operation"]]
    once = helper(case["input"])
    assert helper(once) == once


def test_full_title_keeps_removed_qualifier_information():
    result = normalize_title('Song (Live at Wembley, 1986) [Official Video] {feat. Guest}')
    assert result.title == 'song (live at wembley, 1986) [official video] {feat. guest}'
    assert result.title_core == 'song'
    assert result.qualifiers == ('live at wembley, 1986', 'official video', 'feat. guest')
    assert result.version_hints == ('live',) and result.noise_hints == ('official video',)
    assert result.featured_artists == ('guest',)


def test_unknown_qualifier_retained_and_nested_context_preserved():
    result = normalize_title('Song (From "Movie") (Live at [Hall]) {Unknown Edition}')
    assert result.title_core == 'song (from "movie") {unknown edition}'
    assert result.qualifiers == ('live at [hall]',)
    assert result.version_hints == ('live',)


def test_multiple_dash_suffixes_and_inline_feature():
    result = normalize_title('Song feat. B - Live - Radio Edit [Lyrics]')
    assert result.title_core == 'song' and result.featured_artists == ('b',)
    assert result.version_hints == ('live', 'radio edit') and result.noise_hints == ('lyrics',)
    assert result.qualifiers == ('feat. b', 'live', 'radio edit', 'lyrics')


def test_noise_combination_is_only_explicit_markers():
    assert normalize_title('Song [Official Video / HD]').noise_hints == ('official video', 'hd')
    assert normalize_title('Song (Official Video From Movie)').title_core == 'song (official video from movie)'


@pytest.mark.parametrize("title", ['Song (Live]', 'Song [Acoustic)', 'Song (Unknown', 'Song ]', 'Song (Official Audio?)'])
def test_malformed_or_ambiguous_titles_safe(title):
    parsed = normalize_title(title)
    assert parsed.title == normalize_text(title)
    assert parsed.title_core == normalize_text(title)
    assert not parsed.version_hints and not parsed.noise_hints


def test_structured_order_feature_order_and_caller_not_mutated():
    artists = ['B', 'Artist feat. Guest', 'B', 'P!nk']
    original = copy.deepcopy(artists)
    result = normalize_track_fields(title='Song (ft. Other)', artists=artists,
                                    album='Album (Deluxe)', duration_ms=1234)
    assert result.artists == ('b', 'artist', 'p!nk')
    assert result.featured_artists == ('guest', 'other')
    assert result.album == 'album (deluxe)' and result.duration_ms == 1234
    assert artists == original


def test_immutable_result_and_no_identity_fields():
    result = normalize_track_fields(title='Song')
    assert not hasattr(result, '__dict__') and not hasattr(result, 'canonical_id')
    with pytest.raises(FrozenInstanceError):
        result.title = 'different'
    with pytest.raises((AttributeError, TypeError)):
        result.provider_id = 'forbidden'
    assert hash(result) == hash(normalize_track_fields(title='Song'))
    raw = ['A']
    snapshot = NormalizedTrackFields('t', 't', artists=raw)
    raw.append('B')
    assert snapshot.artists == ('A',)


def test_canonical_and_provider_identity_unchanged_no_store_access():
    from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity, new_canonical_id
    from core.canonical_store import CanonicalTrackStore
    track = CanonicalTrack(new_canonical_id(), 'Song (Live)', ('Björk', 'Ёлка'),
                           'Album (Deluxe)', 120000,
                           provider_identities=(ProviderIdentity(Provider.YTMUSIC, 'OpaqueID'),))
    original = copy.deepcopy(track)
    with patch.object(CanonicalTrackStore, '__init__', side_effect=AssertionError('No storage')):
        normalized = normalize_canonical_track(track)
        similar = replace(track, canonical_id=new_canonical_id())
        assert normalize_canonical_track(similar) == normalized
    assert track == original and track.canonical_id != similar.canonical_id
    assert track.provider_identities[0].provider_id == 'OpaqueID'


def test_high_level_never_reads_identity_properties():
    class Input:
        title, artists, album, duration_ms = 'T', ('A',), None, 100
        @property
        def canonical_id(self): raise AssertionError('identity read')
        @property
        def provider_identities(self): raise AssertionError('provider read')
    assert normalize_canonical_track(Input()).title == 't'


def test_actual_production_payload_shapes():
    from core.cache import YTMusicTrack
    from integrations.search_integration import CategorizedSearchResult
    from integrations.playlist_manager import PlaylistTrack
    from ui.main_window import TrackMetadata
    # Unit decisions remain at this conversion boundary, not a guessed integer.
    ytm = YTMusicTrack('V', 'Live (Remix)', ['A', 'Б'], 'Album', '3:12')
    raw = {'videoId': 'V', 'title': 'Live (Remix)', 'artists': [{'name': 'A'}, {'name': 'Б'}],
           'album': {'name': 'Album'}, 'duration_seconds': 192}
    first = normalize_track_fields(title=ytm.title, artists=ytm.artists, album=ytm.album,
        duration_ms=normalize_duration_ms(ytm.duration, unit=DurationUnit.CLOCK))
    second = normalize_track_fields(title=raw['title'], artists=tuple(a['name'] for a in raw['artists']),
        album=raw['album']['name'], duration_ms=normalize_duration_ms(raw['duration_seconds'], unit=DurationUnit.SECONDS))
    assert first == second and first.artists == ('a', 'б') and first.duration_ms == 192000
    queue = TrackMetadata('Song', 'Artist', '', 'path', '', 2.5, album='Album')
    search = CategorizedSearchResult('Songs', 'Song', '', '', 'V', 'Artist', 2500, 'Album')
    local = dict(title='Song', artist='Artist', album='Album', duration=2.5)
    outputs = [normalize_track_fields(title=queue.title, artists=queue.artist, album=queue.album,
                   duration_ms=normalize_duration_ms(queue.duration_s, unit=DurationUnit.SECONDS)),
               normalize_track_fields(title=search.title, artists=search.artist, album=search.album, duration_ms=search.duration_ms),
               normalize_track_fields(title=local['title'], artists=local['artist'], album=local['album'],
                   duration_ms=normalize_duration_ms(local['duration'], unit=DurationUnit.SECONDS))]
    assert outputs[0] == outputs[1] == outputs[2]
    saved = PlaylistTrack(1, 'V', 'Song', 'Artist', duration=2500)
    assert normalize_track_fields(title=saved.title, artists=saved.artist,
        duration_ms=normalize_duration_ms(saved.duration, unit=DurationUnit.MILLISECONDS)).duration_ms == 2500


def test_no_equivalence_beyond_explicit_text_policy():
    for a, b in [('Москва', 'Moskva'), ('Beyoncé', 'Beyonce'), ('2', 'two'),
                 ('II', '2'), ('The Song', 'Song'), ('A & B', 'A and B')]:
        assert normalize_text(a) != normalize_text(b)
    assert normalize_title('Live Forever').version_hints == ()


def test_repeat_determinism_and_title_idempotence():
    value = dict(title='Song (Live at Wembley) [Lyrics]', artists=('Björk', 'Ёлка'), album='Deluxe')
    first = normalize_track_fields(**value)
    for _ in range(1000):
        assert normalize_track_fields(**value) == first
        assert hash(normalize_track_fields(**value)) == hash(first)
    title = normalize_title(value['title'])
    assert normalize_title(title.title) == title


def test_fresh_process_determinism_and_pure_import_boundary(tmp_path):
    code = '''
import json,sys,hashlib
from dataclasses import asdict
from core.metadata_normalization import normalize_track_fields
assert not any(name.startswith(('PyQt', 'sqlite3', 'requests', 'ytmusicapi', 'yt_dlp', 'ui.', 'audio.')) for name in sys.modules)
assert 'core.canonical_store' not in sys.modules
result=normalize_track_fields(title='Song (Live) [Lyrics]',artists=['Björk','Ёлка'])
payload=json.dumps(asdict(result),ensure_ascii=False,sort_keys=True).encode()
print(hashlib.sha256(payload).hexdigest())
'''
    outputs = []
    for seed in ('1', '2', 'random'):
        env = {**os.environ, 'PYTHONHASHSEED': seed, 'PYTHONDONTWRITEBYTECODE': '1'}
        outputs.append(subprocess.check_output([sys.executable, '-c', code], cwd=ROOT, env=env, timeout=10))
    assert len(set(outputs)) == 1


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -1.5, [], {}])
def test_invalid_durations_no_exception(value):
    assert normalize_duration_ms(value, unit=DurationUnit.SECONDS) is None


def test_duration_unit_required_and_fractional_policy():
    with pytest.raises(TypeError):
        normalize_duration_ms(185)
    assert normalize_duration_ms(185, unit=DurationUnit.SECONDS) == 185000
    assert normalize_duration_ms(185, unit=DurationUnit.MILLISECONDS) == 185
    assert normalize_duration_ms(1.5, unit=DurationUnit.MILLISECONDS) == 2
    assert normalize_duration_ms(2.5, unit=DurationUnit.MILLISECONDS) == 2
    assert normalize_duration_ms(185, unit='unknown') is None


def test_long_malformed_and_many_qualifiers_no_truncation():
    title = 'Ёлка ' + '(' * 20000 + 'Live' + ')' * 19999
    parsed = normalize_title(title)
    assert parsed.title == normalize_text(title) and parsed.title_core == parsed.title
    repeated = normalize_title('Song ' + '[Live] ' * 3000)
    assert repeated.title_core == 'song' and repeated.version_hints == ('live',)
    assert len(repeated.qualifiers) == 3000
