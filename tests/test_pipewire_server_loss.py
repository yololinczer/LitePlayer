"""Whole-server loss is a backend lifecycle failure, never target fallback."""
from types import SimpleNamespace as NS

import pytest

from audio.output_route import OutputRouteController, OutputRouteModel


def test_server_loss_retires_pending_route_and_rejects_old_facts_and_intents():
    events = []
    calls = []
    c = OutputRouteController(lambda: NS(try_request_output_route=lambda e: calls.append(e)),
                              lambda e, m: events.append((e, m)))
    c.model = OutputRouteModel(requested=20, effective=10, pending=object(),
                               revision=8, state='Switching', publication=3)
    c._receipt = object()
    c._desired = object()
    c.server_lost()
    assert c.model.state == 'OutputLost' and c.model.effective is None
    assert c.model.failure == 'PipeWireServerLost' and c.model.publication == 3
    assert c._receipt is None and c._desired is None
    assert c.request(NS(serial=20, server_cookie=7)) is False
    assert c.observe(NS()) is False
    assert not calls and len(events) == 1 and events[0][0] == 'PipeWireServerLost'


@pytest.mark.parametrize('as_snapshot', [False, True])
def test_native_bridge_reports_same_controlled_loss_for_receipt_or_snapshot(as_snapshot, qapp):
    from audio.native_backend import NativeRustBackend
    backend = NativeRustBackend()
    fact = NS(server_cookie=7, connection_generation=1, object_id=0, res=-32)
    class Player:
        reads = 0
        @property
        def pipewire_server_loss(self):
            self.reads += 1
            return None if self.reads == 1 else fact
    player = Player()
    backend._shared['player'] = player
    backend._token = 9
    backend._generation = 1
    result = NS(error_code=None if as_snapshot else 'PipeWireServerLost', detail='transport lost',
                snapshot=NS(failure='PipeWireServerLost') if as_snapshot else None)
    backend._pending['snapshot'] = NS(poll=lambda: result)
    failures = []
    backend.failed.connect(lambda token, code: failures.append((token, code)))
    try:
        backend.poll()
        backend.poll()
        assert failures == [(9, 'PipeWireServerLost')]
        assert backend.server_loss is fact and backend.snapshot is None
        assert backend.output_route.model.state == 'OutputLost'
        assert backend.output_route.model.effective is None
        assert not backend._pending and backend._intent is None
    finally:
        backend._shared.pop('player', None)
        backend.shutdown()
        qapp.processEvents()


def test_server_loss_cancels_legacy_continuation_after_native_retirement():
    from audio.engine import AudioEngine, PlaybackState
    calls = []
    backend = NS(snapshot=None, retire_failed_host=lambda: calls.append('retire'))
    engine = NS(_closed=False, _source_generation=4, _native_active=True,
                _native_legacy_pending=(4, 'pending-legacy'), _native=backend,
                _native_unavailable_reason=None, _native_terminal=None,
                _set_state=lambda state, **kw: calls.append(state),
                _report_source_error=lambda message: calls.append(message))
    AudioEngine._on_native_failure(engine, 4, 'PipeWireServerLost')
    assert engine._native_legacy_pending is None
    assert calls[0] == 'retire' and calls[1] == PlaybackState.STOPPED
    assert 'Звуковой сервер' in calls[2]
    assert engine._native_terminal == (4, 'Failed')


@pytest.mark.parametrize('proof', [False, True])
def test_retirement_requires_native_join_completion_even_when_shutdown_returns_failure(proof):
    from audio.native_backend import _RetireJob
    results = []
    player = NS(retirement_complete=proof)
    player.shutdown = lambda: (_ for _ in ()).throw(RuntimeError('PipeWireServerLost'))
    shared = {'player': player}
    job = _RetireJob(3, shared, NS(done=NS(emit=lambda token, result: results.append(result))))
    job.run()
    if proof:
        assert results[0]['kind'] == 'retired' and 'player' not in shared
        assert results[0]['terminal_failure'] == 'PipeWireServerLost'
    else:
        assert results[0]['code'] == 'NativeRetirementFailed' and shared['player'] is player


def test_known_native_server_loss_dominates_unread_old_playing_snapshot(qapp):
    from audio.native_backend import NativeRustBackend
    backend = NativeRustBackend()
    backend._shared['player'] = NS(pipewire_server_loss=NS(server_cookie=7))
    backend._pending['snapshot'] = NS(poll=lambda: pytest.fail('Old snapshot must not be published'))
    backend._token = 1
    try:
        backend.poll()
        assert backend.error_code == 'PipeWireServerLost'
        assert backend.snapshot is None and backend.output_route.model.effective is None
    finally:
        backend._shared.pop('player', None)
        backend.shutdown()
