"""Phase 13.1: real storage and adapters, disposable paths, no provider I/O."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
import copy
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import UUID

import pytest

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity, new_canonical_id
from core.canonical_store import CanonicalTrackStore, ProviderIdentityConflict
from core.track_adapters import (canonical_from_legacy_track, canonical_from_local_track,
                                 canonical_from_ytmusic_track, legacy_track_from_canonical)
from utils.sqlite_store import connection


def identity(value="AbC123", provider=Provider.YTMUSIC):
    return ProviderIdentity(provider, value)


def snapshot(*identities, **metadata):
    return CanonicalTrack(new_canonical_id(), metadata.pop("title", "Композиция 音楽 🎵"),
                          provider_identities=identities, **metadata)


@pytest.fixture
def store(tmp_path):
    return CanonicalTrackStore(tmp_path / "player.db")


def test_minimal_snapshot_uuid_and_unknown_metadata():
    track = snapshot()
    assert UUID(track.canonical_id).version == 4
    assert track.artists == () and track.album is None and track.duration_ms is None
    assert track.isrc is None and track.provider_identities == ()
    assert not hasattr(track, "__dict__")


def test_metadata_snapshot_equality_is_not_entity_identity():
    track = snapshot(identity(), artists=["A", "Б"], album="Album", duration_ms=1234)
    changed = replace(track, title="Corrected", album="Other")
    assert track.canonical_id == changed.canonical_id and track != changed
    assert changed.provider_identities == track.provider_identities
    assert track.artists == ("A", "Б")
    assert hash(track) == hash(replace(track))
    with pytest.raises(FrozenInstanceError):
        track.title = "Oops"
    with pytest.raises((AttributeError, TypeError)):
        track.extra = 1


@pytest.mark.parametrize("duration", [-1, 0, 1.5, True, "12", 2**63])
def test_invalid_domain_duration(duration):
    with pytest.raises(ValueError):
        snapshot(duration_ms=duration)


@pytest.mark.parametrize("isrc,expected", [("us-wb1-03-00929", "USWB10300929"),
    (" US WB1 03 00929 ", "USWB10300929"), ("bad", None), ("ЖЖABC1234567", None), (None, None)])
def test_isrc_normalization(isrc, expected):
    assert snapshot(isrc=isrc).isrc == expected


@pytest.mark.parametrize("field,value", [("canonical_id", "title-based"), ("title", None),
    ("artists", "A, B"), ("artists", [" "]), ("album", {})])
def test_domain_validation(field, value):
    data = dict(canonical_id=new_canonical_id(), title="T")
    data[field] = value
    with pytest.raises(ValueError):
        CanonicalTrack(**data)


def test_identity_opaque_case_and_hash_and_entity_type():
    first = ProviderIdentity("ytmusic", " AbC ")
    assert first == identity("AbC") and hash(first) == hash(identity("AbC"))
    assert first != identity("abc") and first != identity("AbC", Provider.YOUTUBE)
    assert first != ProviderIdentity(Provider.YTMUSIC, "AbC", "album")
    assert first.provider_id == "AbC" and not hasattr(first, "__dict__")
    with pytest.raises(FrozenInstanceError):
        first.provider_id = "different"


@pytest.mark.parametrize("value", ["", " ", None, 42])
def test_empty_or_wrong_identity_rejected(value):
    with pytest.raises(ValueError):
        identity(value)


def test_duplicate_identities_rejected_multiple_same_provider_allowed():
    with pytest.raises(ValueError, match="Duplicate"):
        snapshot(identity(), identity())
    track = snapshot(identity("B"), identity("A"))
    assert [item.provider_id for item in track.provider_identities] == ["A", "B"]
    with pytest.raises(ValueError):
        snapshot(ProviderIdentity(Provider.YTMUSIC, "browse", "album"))


def test_local_adapter_uses_existing_path_not_metadata(tmp_path):
    path = tmp_path / "Музыка.flac"
    data = {"path": str(path), "artist": "Björk", "title": "音楽 🎵", "duration": 2.5}
    identifier = new_canonical_id()
    track = canonical_from_local_track(data, canonical_id=identifier)
    again = canonical_from_local_track({**data, "title": "Updated"}, canonical_id=identifier)
    assert track.provider_identities == (ProviderIdentity(Provider.LOCAL, str(path.resolve())),)
    assert track.duration_ms == 2500 and track.artists == ("Björk",)
    assert again.canonical_id == track.canonical_id
    assert data["duration"] == 2.5 and not path.exists()  # missing files still have identity


def test_symlink_alias_and_move_identity(tmp_path):
    path = tmp_path / "a.mp3"; path.touch()
    alias = tmp_path / "alias.mp3"; alias.symlink_to(path)
    identifier = new_canonical_id()
    a = canonical_from_local_track({"file_path": str(path)}, canonical_id=identifier)
    b = canonical_from_local_track({"file_path": str(alias)}, canonical_id=identifier)
    assert a.provider_identities == b.provider_identities
    moved = tmp_path / "b.mp3"; path.rename(moved)
    c = canonical_from_local_track({"file_path": str(moved)}, canonical_id=identifier)
    assert a.provider_identities != c.provider_identities  # documented limitation


def test_ytmusic_real_dataclass_and_raw_search_payload():
    from core.cache import YTMusicTrack
    identifier = new_canonical_id()
    data = YTMusicTrack("VideoID", "Live (Remix)", ["A", "Б"], "Album", "3:12")
    track = canonical_from_ytmusic_track(data, canonical_id=identifier)
    data.artists.append("Later")
    assert track.artists == ("A", "Б") and track.duration_ms == 192000
    assert track.provider_identities == (identity("VideoID"),)
    raw = {"videoId": "VideoID", "resultType": "song", "title": "Live (Remix)",
           "artists": [{"name": "A"}, {"name": "Б"}], "album": {"name": "Album"},
           "duration_seconds": 192}
    assert canonical_from_ytmusic_track(raw, canonical_id=identifier) == track


def test_categorized_search_preserves_ms_and_artist_display_as_one_name():
    from integrations.search_integration import CategorizedSearchResult
    result = CategorizedSearchResult("Songs", "Title", "Song • A, B", "cover", "Vid", "A, B", 123456)
    track = canonical_from_ytmusic_track(result, canonical_id=new_canonical_id())
    assert track.duration_ms == 123456 and track.artists == ("A, B",)


@pytest.mark.parametrize("data", [
    {"type": "Album", "video_id": "Vid", "browse_id": "MPREb_Album"},
    {"browse_id": "ArtistOnly"}, {"title": "No ID"}, {"video_id": "https://signed/audio"},
    {"video_id": "Vid", "is_artist": True},
])
def test_non_track_or_missing_native_id_rejected(data):
    with pytest.raises(ValueError):
        canonical_from_ytmusic_track(data, canonical_id=new_canonical_id())


@pytest.mark.parametrize("duration", [None, "bad", float("nan"), float("inf"), -1, True, 0])
def test_missing_invalid_adapter_metadata_is_unknown(duration):
    track = canonical_from_ytmusic_track({"videoId": "V", "duration": duration,
                                        "artists": [None, {}, "Unknown Artist"]}, canonical_id=new_canonical_id())
    assert track.title == "" and track.artists == () and track.duration_ms is None


def test_ambiguous_remote_requires_explicit_provider_and_id_never_generated():
    data = {"track_id": "youtube:V", "title": "T"}
    with pytest.raises(ValueError, match="Ambiguous"):
        canonical_from_legacy_track(data, canonical_id=new_canonical_id())
    with pytest.raises(TypeError):
        canonical_from_ytmusic_track(data)
    assert canonical_from_legacy_track(data, canonical_id=new_canonical_id(), provider=Provider.YOUTUBE).provider_identities == (
        identity("V", Provider.YOUTUBE),)


def test_legacy_compatibility_uses_selected_source_and_preserves_cache_keys():
    from core.cache import StreamInfo
    from services.playback_preparation import source_key
    track = snapshot(identity("V"), identity("/music/a.mp3", Provider.LOCAL), artists=("A",), duration_ms=2500)
    for source in track.provider_identities:
        payload = legacy_track_from_canonical(track, identity=source)
        adapted = canonical_from_legacy_track(payload, canonical_id=track.canonical_id, provider=source.provider)
        assert adapted.canonical_id == track.canonical_id and adapted.provider_identities == (source,)
        info = StreamInfo(payload["query"], payload["stream_url"], track_id=payload["track_id"], video_id=payload["video_id"])
        assert info.cache_key == payload["track_id"]
        assert source_key(payload["query"], "vlc")[0] == payload["track_id"]
    with pytest.raises(ValueError):
        legacy_track_from_canonical(snapshot(identity("S", Provider.SPOTIFY)), identity=identity("S", Provider.SPOTIFY))


def test_adapter_does_not_mutate_actual_queue(qapp):
    from ui.main_window import PlaylistManager, TrackMetadata
    queue = PlaylistManager()
    a = TrackMetadata("T", "A", "cover", "https://www.youtube.com/watch?v=V", "V", 2, album="Album")
    queue.add_track(a)
    queue.insert_next(TrackMetadata("B", "A", "", "https://www.youtube.com/watch?v=B", "B"))
    before = (copy.deepcopy(queue.items), queue.current_index, copy.deepcopy(queue.session_snapshot()))
    canonical_from_legacy_track(a, canonical_id=new_canonical_id(), provider=Provider.YTMUSIC)
    assert (queue.items, queue.current_index, queue.session_snapshot()) == before
    assert queue.items[0] is a


def test_restart_get_and_exact_provider_key(store):
    track = snapshot(identity(), artists=("A", "Б"), album="Album", isrc="USWB10300929")
    assert store.create(track) == track
    reopened = CanonicalTrackStore(store.db_path)
    assert reopened.get(track.canonical_id) == track
    assert reopened.get_by_provider_identity(identity()) == track
    assert reopened.get_by_provider_identity(identity("abc123")) is None
    assert reopened.get("absent") is None


def test_conflict_create_rolls_back_entire_entity(store):
    original = snapshot(identity()); store.create(original)
    other = snapshot(identity(), identity("Other"), artists=("Different",))
    with pytest.raises(ProviderIdentityConflict):
        store.create(other)
    assert store.get(other.canonical_id) is None
    assert store.get_by_provider_identity(identity("Other")) is None
    assert store.get(original.canonical_id) == original


def test_attach_conflict_idempotence_and_metadata_duplicate_allowed(store):
    a, b = snapshot(identity()), snapshot()
    store.create(a); store.create(b)
    with pytest.raises(ProviderIdentityConflict):
        store.attach_provider_identity(b.canonical_id, identity())
    assert store.attach_provider_identity(a.canonical_id, identity()) == a
    updated = store.attach_provider_identity(a.canonical_id, identity("Local", Provider.LOCAL))
    assert store.list_identities(a.canonical_id) == updated.provider_identities
    assert store.get(b.canonical_id) == b and a.canonical_id != b.canonical_id
    with pytest.raises(KeyError):
        store.attach_provider_identity(new_canonical_id(), identity("Missing"))


def test_db_constraints_and_foreign_keys_cascade(store):
    a, b = snapshot(identity()), snapshot()
    store.create(a); store.create(b)
    with pytest.raises(sqlite3.IntegrityError):
        with connection(store.db_path) as conn:
            conn.execute("INSERT INTO provider_identities VALUES (?,?,?,?)", (b.canonical_id, "ytmusic", "track", "AbC123"))
    with pytest.raises(sqlite3.IntegrityError):
        with connection(store.db_path) as conn:
            conn.execute("INSERT INTO provider_identities VALUES (?,?,?,?)", ("missing", "ytmusic", "track", "X"))
    with connection(store.db_path) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        conn.execute("DELETE FROM canonical_tracks WHERE canonical_id=?", (a.canonical_id,))
        assert not conn.execute("SELECT * FROM provider_identities WHERE canonical_id=?", (a.canonical_id,)).fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_metadata_update_preserves_identity_and_isrc_and_order(store):
    track = snapshot(identity(), artists=("A", "B")); store.create(track)
    changed = store.update_metadata(track.canonical_id, title="Correction", artists=("B", "A"), duration_ms=3000, isrc="us-wb1-03-00929")
    assert changed.canonical_id == track.canonical_id
    assert changed.provider_identities == track.provider_identities
    assert changed.artists == ("B", "A") and changed.isrc == "USWB10300929"
    assert store.get_by_provider_identity(identity()) == changed


def test_lazy_repeat_and_concurrent_creation_reuse_uuid(store):
    data = {"videoId": "same", "title": "First"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        tracks = list(pool.map(lambda _: store.get_or_create_from_legacy(data, provider=Provider.YTMUSIC), range(12)))
    assert len({track.canonical_id for track in tracks}) == 1
    new = CanonicalTrackStore(store.db_path).get_or_create_from_legacy({**data, "title": "Stale"}, provider=Provider.YTMUSIC)
    assert new == tracks[0] and new.title == "First"


def test_metadata_write_failure_rolls_back(store):
    track = snapshot(identity(), artists=("Original",)); store.create(track)
    with connection(store.db_path) as conn:
        conn.execute("CREATE TRIGGER reject_artist BEFORE INSERT ON canonical_track_artists BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic write failure"):
        store.update_metadata(track.canonical_id, title="Incomplete", artists=("New",))
    assert store.get(track.canonical_id) == track


def test_default_path_honors_isolated_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("LITEPLAYER_DATA_DIR", str(tmp_path))
    store = CanonicalTrackStore()
    assert store.db_path == tmp_path / "liteplayer.db"


@pytest.mark.parametrize("artists,expected", [(42, ()), ({"name": "А"}, ("А",))])
def test_malformed_optional_artist_metadata(artists, expected):
    result = canonical_from_ytmusic_track({"videoId": "V", "artists": artists}, canonical_id=new_canonical_id())
    assert result.artists == expected


def test_unknown_provider_and_entity_rows_retained_on_update(store):
    track = snapshot(identity()); store.create(track)
    with connection(store.db_path) as conn:
        conn.execute("INSERT INTO provider_identities VALUES (?,?,?,?)", (track.canonical_id, "future", "track", "Opaque"))
        conn.execute("INSERT INTO provider_identities VALUES (?,?,?,?)", (track.canonical_id, "youtube", "future-kind", "Entity"))
    assert store.get(track.canonical_id) == track
    store.update_metadata(track.canonical_id, title="Updated")
    with connection(store.db_path, transaction=False) as conn:
        assert conn.execute("SELECT count(*) FROM provider_identities").fetchone()[0] == 3


def test_additive_migration_50k_library_and_legacy_rows_untouched(tmp_path):
    from core.database import DatabaseManager
    from core.local_library import LibraryStore
    from core.recommendations import PlayStatsStore
    path = tmp_path / "existing.db"
    db = DatabaseManager(path); LibraryStore(path); PlayStatsStore(path)
    db.add_to_history({"video_id": "VideoID", "query": "Q", "title": "T"})
    with connection(path) as conn:
        conn.executemany("INSERT INTO library_tracks(path,size,mtime_ns,title,artist,album,availability,search_key) VALUES (?,1,1,'T','A','B','AVAILABLE','t')",
                         ((f"/synthetic/{i}.mp3",) for i in range(50000)))
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        before = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    CanonicalTrackStore(path); CanonicalTrackStore(path); DatabaseManager(path)
    with connection(path, transaction=False) as conn:
        assert before == {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}
        assert conn.execute("SELECT count(*) FROM canonical_tracks").fetchone()[0] == 0
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version


def test_pre_versioned_database_and_canonical_first_safe(tmp_path):
    from core.database import DatabaseManager
    path = tmp_path / "old.db"
    with connection(path) as conn:
        conn.execute("CREATE TABLE history(id INTEGER PRIMARY KEY,query TEXT NOT NULL,video_id TEXT,title TEXT,artist TEXT,thumbnail TEXT,duration INTEGER,played_at TIMESTAMP)")
        conn.execute("INSERT INTO history VALUES(1,'Q','abcdefghijk','T','A','',1,'2025-01-01')")
    store = CanonicalTrackStore(path); track = snapshot(identity()); store.create(track)
    DatabaseManager(path)
    assert store.get(track.canonical_id) == track
    with connection(path, transaction=False) as conn:
        assert conn.execute("SELECT title FROM history WHERE id=1").fetchone()[0] == "T"


def test_provider_and_canonical_lookup_query_plans(store):
    with connection(store.db_path, transaction=False) as conn:
        queries = [("SELECT canonical_id FROM provider_identities WHERE provider=? AND entity_type=? AND provider_id=?", ("ytmusic", "track", "V")),
                   ("SELECT * FROM canonical_tracks WHERE canonical_id=?", (new_canonical_id(),)),
                   ("SELECT * FROM provider_identities WHERE canonical_id=?", (new_canonical_id(),))]
        for sql, args in queries:
            plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, args))
            assert "SEARCH" in plan and "INDEX" in plan and "SCAN" not in plan


def test_pure_model_boundary_in_fresh_interpreter():
    code = '''
import sys
import core.canonical_tracks
import core.track_adapters
assert not any(name.startswith(('PyQt', 'requests', 'ytmusicapi', 'yt_dlp', 'sqlite3', 'ui.', 'audio.')) for name in sys.modules)
assert 'core.player' not in sys.modules
'''
    subprocess.run([sys.executable, "-c", code], check=True, timeout=10,
                   cwd=Path(__file__).resolve().parents[1])


def test_legacy_core_exports_preserved():
    from core import AudioEngine, STATE_PLAYING
    from core.player import AudioEngine as LegacyEngine, STATE_PLAYING as legacy_state
    assert AudioEngine is LegacyEngine and STATE_PLAYING == legacy_state
