"""Authority/quality/cancellation guards for production remote migration."""
from dataclasses import replace
from types import SimpleNamespace as NS
import threading
import pytest
from core.cache import StreamInfo
from core.canonical_tracks import Provider,ProviderIdentity
from services.playback_source_refresh import LogicalPlaybackSource
from audio.backend_policy import remote_candidate

def logical(provider=Provider.YOUTUBE,representation='140'):
    return LogicalPlaybackSource(ProviderIdentity(provider,'owned000001'),representation,())

@pytest.mark.parametrize('provider,expected',[(Provider.YOUTUBE,True),(Provider.YTMUSIC,True),(Provider.SPOTIFY,False)])
def test_remote_provider_authority_is_distinct_from_url_extension(provider,expected):
    source=logical(provider)
    assert remote_candidate(StreamInfo('stable','https://example.test/opaque',remote_source=source))is expected
    assert not remote_candidate(StreamInfo('stable','https://example.test/audio.m4a'))

def test_remote_cancellation_also_interrupts_detached_native_probe():
    from audio.remote_preparation import Cancellation
    calls=[];c=Cancellation();c.native=NS(cancel=lambda:calls.append(True));c.set()
    assert c.is_set()and calls==[True]

@pytest.mark.parametrize('formats,expected',[
    ([('140','m4a',128),('251','webm',160)],'140'),
    ([('140','m4a',128),('141','m4a',256),('251','webm',160)],'141'),
    ([('251','webm',160)],'251'),
])
def test_existing_real_ytdlp_selector_preserves_quality_and_fallback(formats,expected):
    import yt_dlp
    from services.streamer import _get_ydl_opts
    opts=_get_ydl_opts();assert opts['format']=='bestaudio[ext=m4a]/140/bestaudio'
    with yt_dlp.YoutubeDL(opts)as y:
        result=y.process_ie_result(dict(id='owned000001',title='Owned',formats=[dict(format_id=id,ext=ext,abr=abr,acodec='mp4a.40.2'if ext=='m4a'else'opus',vcodec='none',url='https://example.test/'+id,protocol='https')for id,ext,abr in formats]),download=False)
    assert result['format_id']==expected


def test_stream_payload_repr_does_not_expose_transport_credentials():
    info=StreamInfo('stable','https://example.test/?signature=SECRET',http_headers={'Authorization':'SECRET'},remote_source=logical())
    assert 'SECRET'not in repr(info)


def test_expiry_invalidates_only_matching_transient_representation(qapp):
    from services.playback_preparation import PlaybackPreparation
    p=PlaybackPreparation(lambda _:None)
    try:
        a=logical();b=logical(representation='141')
        p.cache.put(('a','profile'),StreamInfo('a','https://example.test/a',transient_url=True,remote_source=a))
        p.cache.put(('b','profile'),StreamInfo('b','https://example.test/b',transient_url=True,remote_source=b))
        p.invalidate_native_source(a)
        assert p.cache.get(('a','profile'))is None and p.cache.get(('b','profile'))is not None
    finally:p.shutdown()


def test_remote_renewal_requests_exact_selected_representation(monkeypatch):
    import services.streamer as s
    from services.playback_source_refresh import SourceRefreshError
    calls=[];source=logical(representation='141')
    def resolve(query,**kw):
        calls.append(kw);return StreamInfo(query,'https://example.test/fresh',remote_source=source,http_headers={'Authorization':'owned'})
    monkeypatch.setattr(s,'resolve_playable_stream',resolve)
    result=s.renew_playback_source(source,'Forbidden',cancelled=threading.Event(),deadline=123)
    assert result.source==source and calls[0]['representation_id']=='141'and result.headers==( ('Authorization','owned'), )
    monkeypatch.setattr(s,'resolve_playable_stream',lambda *a,**kw:StreamInfo('stable','https://example.test/fresh',remote_source=logical()))
    with pytest.raises(SourceRefreshError):s.renew_playback_source(source,'Forbidden',cancelled=threading.Event(),deadline=123)


@pytest.mark.parametrize('facts,allowed',[
    ((('ext','m4a'),('acodec','mp4a.40.2'),('asr','44100'),('audio_channels','2')),True),
    ((('ext','webm'),('acodec','opus')),False),
    ((('acodec','mp4a.40.5'),),False),
    ((('asr','48000'),),False),
    ((('audio_channels','1'),),False),
    ((),True),
])
def test_known_provider_conflict_cannot_silently_change_selected_representation(facts,allowed):
    from audio.backend_policy import remote_matches_probe
    source=LogicalPlaybackSource(ProviderIdentity(Provider.YOUTUBE,'owned000001'),'140',facts)
    info=StreamInfo('stable','https://example.test/opaque',remote_source=source)
    actual=NS(sample_rate=44100,channels=2)
    assert remote_matches_probe(info,actual)is allowed


def test_explicit_shutdown_quiesces_audio_before_waiting_for_provider_pool(qapp):
    from audio.native_backend import NativeRustBackend
    order=[];backend=NativeRustBackend()
    backend._shared['player']=NS(shutdown=lambda:order.append('audio_closed'))
    backend._refresh_pool=NS(waitForDone=lambda:order.append('provider_joined'))
    backend.shutdown();backend.shutdown()
    assert order==['audio_closed','provider_joined']
