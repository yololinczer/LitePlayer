"""Optional preparation must leave ordinary playback intact on every miss."""
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from audio.gapless_policy import (GaplessIneligibility, GaplessPreparationDeadline,
                                  GaplessTriggerPolicy, preparation_reason)
from core.gapless import GaplessAuthorityError
from test_gapless_authority import authority, armed  # noqa: F401


@pytest.mark.parametrize('position,due', [(0, False), (24_999_999_999, False),
    (25_000_000_000, True), (29_749_999_999, True), (29_750_000_000, False),
    (30_000_000_000, False)])
def test_native_position_trigger_and_admission_deadline(position, due):
    assert GaplessTriggerPolicy().due(NS(duration_ns=30_000_000_000, position_ns=position)) == due


def test_missing_native_duration_cannot_use_ui_duration():
    assert not GaplessTriggerPolicy().due(NS(duration_ns=None, position_ns=0))


def test_ready_after_deadline_revokes_without_stop_or_commit(authority):
    a = authority
    a.p.s.position_ns, a.p.s.duration_ns = 0, 2_000_000_000
    a.c.prepare(a.p.s, a.sources[1], deadline=GaplessPreparationDeadline(a.p.s.duration_ns))
    a.c.observe(a.p.s)
    a.p.s.position_ns = 1_800_000_000
    a.p.ready()
    for _ in range(4):
        a.c.observe(a.p.s)
    assert a.c.miss_reason == GaplessIneligibility.LATE_PREPARATION
    assert not a.c.holds_authority
    assert 'arm' not in a.p.calls and 'stop' not in a.p.calls
    assert a.q.get_current() is a.entries[0]


def test_already_armed_ready_is_independent_of_python_boundary_timer(authority):
    a = authority
    a.p.s.position_ns = 0
    a.c.prepare(a.p.s, a.sources[1], deadline=GaplessPreparationDeadline(2_000_000_000))
    a.c.observe(a.p.s); armed(a)
    assert a.c.eligible is not None
    a.p.s.position_ns = 2_000_000_000
    assert a.p.accept_terminal()
    a.c.observe(a.p.s)
    assert a.c.adoptions == 1 and a.c.error is None


def test_submission_after_deadline_does_not_create_prepared_source(authority):
    a = authority
    a.p.s.position_ns = 1_900_000_000
    with pytest.raises(GaplessAuthorityError, match='LatePreparation'):
        a.c.prepare(a.p.s, a.sources[1], deadline=GaplessPreparationDeadline(2_000_000_000))
    assert 'prepare' not in a.p.calls and a.c.authority is None


def terminal_fact(a):
    a.p.s.position_ns = 0
    a.c.prepare(a.p.s, a.sources[1])
    a.c.observe(a.p.s); armed(a)
    assert a.p.accept_terminal()
    s = a.p.s
    s.state, s.preparation.active = 'Ended', None
    s.facts_current, s.facts_generation = True, s.generation
    s.terminal_committed, s.ended_count, s.failure = True, 1, None
    s.media_epoch = a.c.authority.media_timeline_epoch + 1
    return s


def test_delayed_commit_observation_after_b_verified_end_adopts_once(authority):
    a = authority; s = terminal_fact(a)
    for _ in range(1000):
        a.c.observe(s)
    assert a.c.adoptions == 1 and a.q.get_current() is a.entries[1]
    assert a.c.adapter._active == a.sources[1] and a.c.error is None


@pytest.mark.parametrize('field,value', [('facts_current', False), ('facts_generation', 1),
    ('terminal_committed', False), ('ended_count', 0), ('state', 'Closed'),
    ('failure', 'BackendFailure'), ('media_epoch', 500)])
def test_terminal_catchup_requires_current_verified_b_completion(authority, field, value):
    a = authority; s = terminal_fact(a)
    setattr(s, field, value)
    with pytest.raises(GaplessAuthorityError, match='SuccessorCommitFactMismatch'):
        a.c.observe(s)
    assert a.c.adoptions == 0 and a.q.get_current() is a.entries[0]


@pytest.mark.parametrize('code,expected', [
    ('PreparedResourceBudgetExceeded', GaplessIneligibility.BUDGET_EXCEEDED),
    ('PreparedLayoutUnsupported', GaplessIneligibility.PREPARATION_REJECTED),
    ('PreparedTimelineMismatch', GaplessIneligibility.TIMELINE_UNSUPPORTED),
    ('StaleQueueEntry', GaplessIneligibility.AUTHORITY_CHANGED)])
def test_typed_ineligibility(code, expected):
    assert preparation_reason(code) == expected


def test_gapless_off_does_not_schedule_work_or_native_commands(qapp, tmp_path):
    from PyQt6.QtCore import QObject, QSettings, pyqtSignal
    from ui.gapless import GaplessViewModel
    class Engine(QObject):
        native_observed = pyqtSignal(object)
    class Window(QObject):
        pass
    w = Window(); w._engine = Engine(w)
    w._settings = QSettings(str(tmp_path/'off.ini'), QSettings.Format.IniFormat)
    w._settings.setValue('gapless_enabled', False)
    vm = GaplessViewModel(w)
    # A snapshot deliberately has no usable fields: OFF must exit first.
    for _ in range(10000):
        vm.observe(object())
    assert vm.job is None and vm.controller is None and not vm.history


def test_local_resolver_job_uses_selected_occurrence_and_recording(qapp, tmp_path):
    from ui.gapless import _SuccessorJob, _Signals
    from core.canonical_store import CanonicalTrackStore
    from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
    from ui.main_window import TrackMetadata
    from uuid import uuid4
    path = tmp_path/'owned.m4a'; path.write_bytes(b'owned')
    identity = ProviderIdentity(Provider.LOCAL, str(path))
    track = CanonicalTrack(str(uuid4()), 'Owned', provider_identities=(identity,))
    store = CanonicalTrackStore(tmp_path/'db.sqlite'); store.create(track)
    entry = TrackMetadata('Owned', '', '', str(path), '', canonical_id=track.canonical_id,
                          selected_source_identity=identity)
    signals = _Signals(); rows=[]
    signals.resolved.connect(lambda *r: rows.append(r))
    job = _SuccessorJob('key', entry, store.db_path if hasattr(store,'db_path') else tmp_path/'db.sqlite', signals, 100)
    job.run()
    assert len(rows) == 1 and rows[0][2] is None
    target, transport = rows[0][1]
    assert target.queue_entry_id == entry.queue_entry_id
    assert target.source.identity == identity and transport is None
