"""Migration routing authority, lazy rollback and pre-Open failure decisions."""
from types import SimpleNamespace as NS
from unittest.mock import patch
import pytest
from audio import backend_policy as policy
from audio.native_backend import NativeRustBackend
import test_native_bridge as bridge


@pytest.mark.parametrize('value,expected', [(None,'auto'),('auto','auto'),('legacy','legacy'),('native','native'),('broken','auto'),(42,'auto')])
def test_stored_policy_defaults_and_corruption(monkeypatch,value,expected):
    monkeypatch.delenv('LITEPLAYER_AUDIO_BACKEND',raising=False)
    assert policy.policy(value)==expected


@pytest.mark.parametrize('override',['auto','legacy','native'])
def test_environment_precedes_settings(monkeypatch,override):
    monkeypatch.setenv('LITEPLAYER_AUDIO_BACKEND',override)
    assert policy.policy('legacy' if override!='legacy' else 'native')==override


@pytest.mark.parametrize('source,expected',[
    ('/tmp/音楽 with spaces.M4A',True),('file:///tmp/a%20b.m4a',True),
    ('file://localhost/tmp/a.mp4',True),('file://server/share/a.m4a',False),
    ('https://example.test/a.m4a',False),('/tmp/a.mp3',False),('/tmp/a.flac',False),
    ('/tmp/a.wav',False),('file://[bad',False)])
def test_source_form_is_only_a_candidate_not_codec_support(source,expected):
    assert policy.native_candidate(source)==expected


def test_local_file_uri_preserves_unicode_and_spaces():
    assert policy.local_path('file:///tmp/%D0%A2%D0%B5%D1%81%D1%82%20a.m4a')=='/tmp/Тест a.m4a'


@pytest.mark.parametrize('automatic,expected',[(True,'preopen'),(False,'failed')])
def test_unavailable_decision_is_before_open_and_mode_specific(qapp,automatic,expected):
    b=NativeRustBackend(automatic_fallback=automatic);events=[]
    b.unavailable.connect(lambda token,code:events.append(('preopen',token,code)))
    b.failed.connect(lambda token,code:events.append(('failed',token,code)))
    try:
        with patch('audio.native_backend.supported_local',return_value=True),patch(
                'audio.native_backend.importlib.import_module',side_effect=ImportError('missing DSO')):
            b.open_local('/tmp/a.m4a',3);bridge.pump(lambda:not b._job_active)
        assert events==[(expected,3,'NativeUnavailable')]
        assert not b.has_runtime
    finally:b.shutdown()


def test_stale_preparation_cannot_fallback_replacement(qapp):
    b=NativeRustBackend(automatic_fallback=True);events=[]
    b.unavailable.connect(lambda *a:events.append(a))
    b._token=9;b._job_active=True
    try:
        b._opened(8,dict(kind='error',code='NativeUnavailable',detail='old'))
        assert events==[] and not b.has_runtime
    finally:b.shutdown()


def test_policy_toggle_does_not_touch_active_host(monkeypatch):
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine);host=object();e._native=host;e._native_active=True
    e.set_backend_policy('legacy')
    assert e._native is host and e._native_active
    e.set_backend_policy('auto')
    assert e._native is host and e._native_active


def test_legacy_only_does_not_even_import_native_adapter(monkeypatch):
    import builtins
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine);e._backend_policy='legacy'
    monkeypatch.delenv('LITEPLAYER_AUDIO_BACKEND',raising=False)
    original=builtins.__import__
    def guarded(name,*args,**kwargs):
        assert name not in ('audio.native_backend','liteplayer_native')
        return original(name,*args,**kwargs)
    with patch('builtins.__import__',side_effect=guarded):
        assert e._route_native('/tmp/a.m4a') is False


def test_metadata_format_gate_does_not_invent_timeline_capability():
    from audio.native_backend import supported_local
    for rate,frames,codec,channels,expected in [(44100,21,'mp4a.40.2',2,True),(44100,22,'mp4a.40.2',2,True),
            (44100,30,'mp4a.40.2',2,True),(48000,21,'mp4a.40.2',2,True),
            (48000,100,'alac',2,False),(48000,100,'mp4a.40.2',1,False)]:
        info=NS(sample_rate=rate,length=frames/rate,codec=codec,channels=channels)
        with patch('mutagen.mp4.MP4',return_value=NS(info=info)):
            assert supported_local('/tmp/a.m4a') is expected


def test_logical_closed_is_not_output_retirement():
    from audio.native_backend import quiesced
    s=bridge.snapshot(state='Closed',generation=None,output_active=True,native_epoch=8,worker_done=False)
    assert not quiesced(s)
    s.output_active=False;s.native_epoch=None
    assert not quiesced(s)
    s.worker_done=True
    assert quiesced(s)


def test_handoff_waits_for_quiescent_closed_snapshot():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine)
    e._closed=False;e._source_generation=7;e._native_active=True;e._native_legacy_pending=(7,'legacy')
    started=[];e._on_native_unsupported=started.append
    s=bridge.snapshot(state='Closed',generation=None,output_active=True,native_epoch=8,worker_done=False)
    e._on_native_snapshot(7,s);assert started==[]
    s.output_active=False;s.native_epoch=None
    e._on_native_snapshot(7,s);assert started==[]
    s.worker_done=True;e._on_native_snapshot(7,s)
    assert started==[7]


def test_fatal_retirement_joins_before_runtime_owner_disappears(qapp):
    import threading
    b=NativeRustBackend();entered=threading.Event();release=threading.Event();retired=[]
    class HeldPlayer:
        def shutdown(self):entered.set();assert release.wait(5)
    player=HeldPlayer();b._shared['player']=player
    b.retired.connect(lambda:retired.append(True))
    try:
        b.retire_failed_host();assert entered.wait(5)
        assert b.has_runtime and b.retiring and retired==[]
        b.stop_for(9);assert b.has_runtime
        release.set();bridge.pump(lambda:bool(retired))
        assert not b.has_runtime and b._retired
        errors=[];b.failed.connect(lambda *a:errors.append(a))
        b.open_local('/tmp/next.m4a',10)
        assert errors==[(10,'NativeRuntimeRestartUnsupported')]
    finally:release.set();b.shutdown()


def test_file_disappears_after_probe_is_typed_before_open(qapp,tmp_path):
    b=NativeRustBackend(check_runtime=True);p=bridge.Player();errors=[];path=tmp_path/'source.m4a';path.write_bytes(b'header')
    b.failed.connect(lambda *a:errors.append(a))
    def module(_name):
        path.unlink()
        return NS(NativePlayer=lambda:p,inspect_local=lambda _:NS(can_play=True))
    try:
        with patch('audio.native_backend.supported_local',return_value=True),patch(
                'audio.backend_policy.runtime_compatibility',return_value={}),patch(
                'audio.native_backend.importlib.import_module',side_effect=module):
            b.open_local(path,3);bridge.pump(lambda:not b._job_active)
        assert errors==[(3,'InvalidSource')]
        assert not any(cmd[0]=='open' for cmd in p.commands)
    finally:b.shutdown()


def test_slow_preparation_does_not_block_qt(qapp):
    import threading
    from PyQt6.QtCore import QTimer
    b=NativeRustBackend();entered=threading.Event();release=threading.Event();beats=[]
    timer=QTimer();timer.setInterval(1);timer.timeout.connect(lambda:beats.append(True));timer.start()
    def slow(_path):entered.set();assert release.wait(5);return False
    try:
        with patch('audio.native_backend.supported_local',side_effect=slow):
            b.open_local('/tmp/slow.m4a',1);assert entered.wait(5)
            bridge.pump(lambda:len(beats)>=5)
            assert b._job_active
            b.command('stop');release.set();bridge.pump(lambda:not b._job_active)
        assert not b.has_runtime
    finally:release.set();timer.stop();b.shutdown()


def test_stale_failure_does_not_touch_current_legacy():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine);e._closed=False;e._native_active=False;e._source_generation=12
    e._on_native_failure(11,'BackendFailure')
    assert e.error_occurred.events==[]


def test_failure_during_pending_legacy_retires_without_failing_new_source():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine);calls=[]
    e._closed=False;e._native_active=True;e._source_generation=12;e._native_legacy_pending=(12,'legacy')
    e._native=NS(retire_failed_host=lambda:calls.append('retire'))
    e._on_native_failure(12,'RuntimeClosed')
    assert calls==['retire'] and e.error_occurred.events==[]
    e._on_native_unsupported=lambda generation:calls.append(generation)
    e._on_native_retired()
    assert calls==['retire',12]


def test_terminal_dedup_does_not_skip_subsequent_fatal_host_retirement():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine);calls=[]
    e._closed=False;e._native_active=True;e._source_generation=4
    e._native_legacy_pending=None;e._native_terminal=(4,'Failed')
    e._native=NS(snapshot=None,retire_failed_host=lambda:calls.append('retire'))
    e._on_native_failure(4,'RuntimeClosed');e._on_native_failure(4,'RuntimeClosed')
    assert calls==['retire'] and e._native_unavailable_reason=='RetiredFatal'
    assert e.error_occurred.events==[]


def test_committed_legacy_attempt_does_not_silently_change_transport():
    import test_critical_scenarios as c
    calls=[]
    e=NS(_attempt_backend_identity='LEGACY_VLC',_source_generation=7,
         _equalizer=NS(detach_vlc_backend=lambda:calls.append('detach')),
         _teardown_vlc=lambda:calls.append('joined-vlc-stop'),
         backend_changed=NS(emit=lambda value:calls.append(value)),
         _report_source_error=lambda value:calls.append('error'),
         _set_state=lambda *a,**kw:calls.append('stopped'),
         _play_stream_qt=lambda *_:pytest.fail('committed attempt restarted in Qt'))
    c.eng.AudioEngine._fallback_to_qt(e,'local.mp3','failure')
    assert calls==['detach','joined-vlc-stop',c.eng.BACKEND_QT,'error','stopped']
    assert e._attempt_backend_identity=='LEGACY_VLC'


def test_corrupt_mp4_is_source_failure_not_unsupported_codec(tmp_path):
    from audio.native_backend import supported_local
    p=tmp_path/'invalid.m4a';p.write_bytes(b'not a container')
    with pytest.raises(ValueError,match='InvalidSource'):supported_local(p)


def test_mp4_without_audio_is_typed_source_failure():
    from audio.native_backend import supported_local
    with patch('mutagen.mp4.MP4',return_value=NS(info=NS(length=0,codec='',channels=0,sample_rate=0))):
        with pytest.raises(ValueError,match='InvalidSource'):supported_local('/tmp/no-audio.m4a')


def test_non_regular_input_rejected_before_metadata_can_block(qapp,tmp_path):
    import os
    path=tmp_path/'pipe.m4a';os.mkfifo(path)
    b=NativeRustBackend(check_runtime=True);errors=[]
    b.failed.connect(lambda *a:errors.append(a))
    try:
        with patch('audio.native_backend.supported_local',side_effect=AssertionError('FIFO metadata opened')):
            b.open_local(path,2);bridge.pump(lambda:not b._job_active)
        assert errors==[(2,'InvalidSource')] and not b.has_runtime
    finally:b.shutdown()
