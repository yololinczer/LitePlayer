"""Real queue/widgets/publication and native adapter with controlled native facts."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch
import json

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtTest import QSignalSpy

from audio.engine import PlaybackState
from audio.gapless import GaplessController
from audio.native_backend import NativeRustBackend
from core.cache import StreamInfo
from core.canonical_store import CanonicalTrackStore
from core.gapless import GaplessAuthorityError
from services.playback_source_refresh import LogicalPlaybackSource
from ui.main_window import TrackMetadata
from test_appearance_foundation import production_window  # noqa: F401
from test_gapless_authority import ScheduledNative, Receipt, request
from test_prepared_playback import context


@pytest.fixture
def product(production_window, monkeypatch):  # noqa: F811
    w, _, _ = production_window
    store = CanonicalTrackStore(w._db.db_path)
    contexts = []
    for _ in range(3):
        item = context(store)
        source = LogicalPlaybackSource(item.source.identity, 'native-aac-v1')
        contexts.append(replace(item, source=source, exact_representation=source.key))
    entries = [TrackMetadata(chr(65+i), 'Owned', '', item.source.identity.provider_id, '',
        canonical_id=item.playback.track.canonical_id, queue_entry_id=item.queue_entry_id)
        for i, item in enumerate(contexts)]
    w._playlist.set_tracks(entries)
    w._playing_queue_entry = entries[0]
    w._playing_queue_key = w._playlist._track_key(entries[0])
    w._orchestration.plan = contexts[0].playback
    w._orchestration.current_identity = contexts[0].source.identity
    p = ScheduledNative(contexts[0])
    p.s.position_ns, p.s.duration_ns = 0, 3_000_000_000
    p.s.native_epoch, p.s.can_seek = 1, True
    p.s.failure = None
    p.s.duration_confidence = 'Exact'
    b = NativeRustBackend()
    b._timer.stop()
    b._shared['player'] = p
    b._generation, b._token, b.snapshot = 1, 4, p.s
    e = w._engine
    e._native, e._native_active, e._source_generation = b, True, 4
    e._current_info = StreamInfo(url=contexts[0].source.identity.provider_id,
                                 query=contexts[0].source.identity.provider_id)
    e._current_url = e._current_info.url
    e._seek_timer = QTimer(e)
    e._seek_guard_until = 0
    e._state = PlaybackState.PLAYING
    e._transport_stopped = False
    w._current_track_info = e._current_info
    monkeypatch.setattr(type(e), 'backend', property(lambda own: 'native' if own is e else 'qt'))
    c = GaplessController(p, store, w._playlist, native=NS(PreparationRequest=request),
                         adopted=w._gapless._adopted, authorized=b.register_successor)
    w._gapless.controller = c
    c.bind(p.s, contexts[0]); c.observe(p.s)
    yield NS(w=w, p=p, b=b, c=c, contexts=contexts, entries=entries)
    w._gapless.controller = None
    w._playlist._successor_gate = None
    b._shared.pop('player', None)
    b.shutdown()
    e._native, e._native_active = None, False


def arm(product):
    s = product
    s.w._gapless.prepare_successor(s.contexts[1])
    s.w._gapless.observe(s.p.s)
    s.p.ready()
    for _ in range(5): s.w._gapless.observe(s.p.s)
    assert s.p.s.preparation.commit_requested


def test_product_publication_persistence_stats_lyrics_exactly_once(product):
    s = product; w = s.w
    arm(s)
    started = QSignalSpy(w._engine.source_started)
    adopted = QSignalSpy(w._gapless.adopted)
    completed = QSignalSpy(w._gapless.logical_completed)
    current = QSignalSpy(w._playlist.current_changed)
    with patch.object(w, '_fetch_lyrics_for_current_track') as lyrics, \
         patch.object(w, '_on_show_track_title_from_metadata', wraps=w._on_show_track_title_from_metadata) as metadata, \
         patch.object(w, '_record_play_for_recommendations') as stats:
        assert not started and not adopted
        s.p.accept_terminal()
        s.b.snapshot = s.p.s
        w._gapless.observe(s.p.s)
        assert w._gapless.last_error is None
        for _ in range(100): w._gapless.observe(s.p.s)
        w._engine._last_completed_native_generation = 1
        w._on_playback_finished()
        assert len(started) == len(adopted) == len(completed) == len(current) == 1
        assert lyrics.call_count == metadata.call_count == stats.call_count == 1
        assert w._playlist.get_current() is s.entries[1]
        assert w._playing_queue_entry is s.entries[1]
        assert w._engine.source_generation() == 5
        assert w._engine._native._generation == 2
        assert w._engine._native.snapshot.generation == 2
    with patch.object(w, '_save_queue_state', wraps=w._save_queue_state) as persist:
        w._flush_queue_side_effects()
        assert persist.call_count == 1
    raw = w._settings.value('queue_state')
    saved = json.loads(raw)
    assert saved['items'][saved['index']]['queue_entry_id'] == s.entries[1].queue_entry_id
    assert 'authority_id' not in raw and 'handoff_plan_id' not in raw


def test_explicit_source_shift_waits_for_successor_revocation(product):
    from core.source_shift import CandidateState, SourceShiftError
    s = product; arm(s)
    s.p.hold_revoke = True
    candidate = NS(state=CandidateState.AVAILABLE)
    with patch.object(s.w._source_shift, '_context', side_effect=SourceShiftError('Unsupported')) as context:
        pending = s.w._source_shift.select(candidate)
        assert not pending.done
        context.assert_not_called()
        s.p.ack_revoke()
        for _ in range(3): s.w._gapless.observe(s.p.s)
        context.assert_called_once()
    assert s.p.s.preparation.successor.state == 'Revoked'
    assert not s.p.accept_terminal()


def test_queued_ui_play_next_actions_capture_clicked_occurrences(product):
    s = product; arm(s); s.p.hold_revoke = True
    first = s.w._queue_row_next(2) # C
    second = s.w._queue_row_next(index=1) # B, before C insertion is published.
    assert not first.done and not second.done
    s.p.ack_revoke()
    for _ in range(3): s.w._gapless.observe(s.p.s)
    assert first.done and second.done
    assert s.w._playlist.snapshot_factual_successor().to_queue_entry_id == s.entries[1].queue_entry_id


def test_successor_cannot_prepare_while_explicit_shift_resolves(product):
    s = product
    s.w._source_shift._wanted = object()
    with pytest.raises(GaplessAuthorityError, match='ExplicitSourceShiftHasPriority'):
        s.w._gapless.prepare_successor(s.contexts[1])
    assert 'prepare' not in s.p.calls
    s.w._source_shift._wanted = None


def test_backend_drops_unbound_generation_and_fails_if_bound_commit_is_unadopted(product):
    s = product; arm(s)
    s.p.accept_terminal()
    old = s.b.snapshot
    binding, s.b._successor_binding = s.b._successor_binding, None
    s.p.try_snapshot = lambda: Receipt(s.p.s)
    s.b._pending['snapshot'] = Receipt(s.p.s)
    s.b.poll()
    assert s.b.snapshot is old and s.b._generation == 1
    s.b._successor_binding = binding
    s.b._pending['snapshot'] = Receipt(s.p.s)
    s.b.poll() # No engine/controller observer is attached to this isolated backend.
    assert s.b.error_code == 'SuccessorAdoptionMissing'
    assert 'stop' in s.p.calls
