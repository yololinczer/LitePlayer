"""Offline regressions for observed contracts, not hypotheses about the CDN."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest
from PyQt6.QtCore import QUrl
from audio.engine import AudioEngine
from core.cache import StreamInfo
OUT=Path(__file__).parent/'artifacts/qt_ffmpeg_early_eof'
def module(name):
 spec=importlib.util.spec_from_file_location(name,OUT/(name+'.py'));obj=importlib.util.module_from_spec(spec);spec.loader.exec_module(obj);return obj
probe=module('semantics_probe');fixture=module('request_fixture')

@pytest.mark.parametrize('profile,ua,ref',[('default',False,False),('qt-equivalent',True,False),('ua-only',True,False),('referer-only',True,True),('exact',True,True),('vlc-equivalent',True,True)])
def test_profile_changes_only_declared_headers(profile,ua,ref):
 opts=probe.profile_options(profile,{'User-Agent':'custom','Referer':'public','Sec-Fetch-Mode':'navigate','Cookie':'SECRET','Authorization':'SECRET'})
 assert ('user_agent' in opts)==ua and ('referer' in opts)==ref
 assert 'SECRET' not in str(opts)
 if profile=='exact':assert 'sec-fetch-mode: navigate' in opts['headers']

def test_sanitized_native_output_never_retains_signed_url_or_credentials():
 raw='https://cdn.googlevideo.invalid/audio?sig=SECRET\nCookie: SECRET\nAuthorization: SECRET\nUser-Agent: Lavf/61.7.100\nRange: bytes=0-\n[tls] IO error: Error number -104 occurred\n'
 result=probe.safe_native_log(raw)
 assert result['ranges']==['bytes=0-'] and result['errno_codes']==[-104]
 assert 'SECRET' not in str(result) and 'googlevideo' not in str(result)
 assert probe.sanitized_headers({'Authorization':'SECRET'})['credentials_present']

@pytest.mark.parametrize('value',['x\r\ny','x\x00y'])
def test_invalid_headers_cannot_inject_options(value):
 with pytest.raises(ValueError):probe.profile_options('exact',{'Referer':value})

@pytest.mark.parametrize('mode,headers,status',[('healthy',{},200),('require-user-agent',{},403),('require-user-agent',{'User-Agent':fixture.UA},200),('require-referer',{},403),('require-referer',{'Referer':fixture.REF},200),('require-both',{'User-Agent':fixture.UA},403),('require-both',{'User-Agent':fixture.UA,'Referer':fixture.REF},200)])
def test_fixture_reacts_to_headers_not_client_name(tmp_path,mode,headers,status):
 from urllib.request import Request,urlopen
 from urllib.error import HTTPError
 media=tmp_path/'data';media.write_bytes(b'a'*8192);server=fixture.RequestFixture(media,mode)
 try:
  url=server.start()
  try:response=urlopen(Request(url,headers=headers),timeout=2)
  except HTTPError as exc:response=exc
  with response:assert response.status==status
 finally:server.close()

def test_open_range_policy_is_observable_and_bounded_range_stays_complete(tmp_path):
 from urllib.request import Request,urlopen
 from http.client import IncompleteRead
 media=tmp_path/'data';media.write_bytes(b'a'*16384);server=fixture.RequestFixture(media,'open-ended-range-special-case')
 try:
  url=server.start()
  with urlopen(Request(url,headers={'Range':'bytes=0-'}),timeout=2) as response:
   with pytest.raises(IncompleteRead):response.read()
  with urlopen(Request(url,headers={'Range':'bytes=0-16383'}),timeout=2) as response:assert len(response.read())==16384
 finally:server.close()

@pytest.mark.parametrize('available,expected',[(True,'vlc'),(False,'qt')])
def test_existing_backend_selection_contract(qtbot,monkeypatch,available,expected):
 import audio.engine as audio
 if available and not audio._VLC_AVAILABLE:pytest.skip('NOT VERIFIED — environment dependency missing: libVLC')
 monkeypatch.setattr(audio,'_VLC_AVAILABLE',available)
 engine=AudioEngine()
 try:assert engine.backend==expected
 finally:engine.cleanup()

def test_vlc_media_boundary_preserves_resolver_ua_referer(caplog):
 options=[];urls=[]
 media=SimpleNamespace(add_option=options.append,release=lambda:None)
 headers={'User-Agent':'ResolverUA','Referer':'https://public.invalid/ref','Accept':'*/*'}
 info=StreamInfo(query='logical',url='https://media.invalid/audio?sig=SECRET',http_headers=headers)
 player=SimpleNamespace(stop=lambda:None,set_media=lambda _:None,play=lambda:0)
 owner=SimpleNamespace(_vlc_instance=SimpleNamespace(media_new=lambda url:urls.append(url) or media),_vlc_mp=player,
  _current_info=info,_trace_event=lambda *_:None,_watch_vlc_start=lambda:None,
  _equalizer=SimpleNamespace(reattach_vlc_player=lambda _:None),_restore_audio_levels=lambda:None,_vlc_volume_int=lambda:80)
 AudioEngine._play_stream_vlc(owner,info.url)
 assert ':http-user-agent=ResolverUA' in options and ':http-referrer=https://public.invalid/ref' in options
 assert urls==[info.url] and info.http_headers==headers
 assert 'SECRET' not in caplog.text

def test_qt_media_boundary_is_url_only_characterization(caplog):
 accepted=[];headers={'User-Agent':'ResolverUA','Referer':'https://public.invalid/ref'}
 info=StreamInfo(query='logical',url='https://media.invalid/audio?sig=SECRET',http_headers=headers)
 owner=SimpleNamespace(_player=SimpleNamespace(stop=lambda:None,setSource=accepted.append,play=lambda:None),
  _current_info=info,_trace_event=lambda *_:None,_restore_audio_levels=lambda:None,_volume=.8)
 AudioEngine._play_stream_qt(owner,info.url)
 assert len(accepted)==1 and isinstance(accepted[0],QUrl) and accepted[0].toString()==info.url
 assert info.http_headers==headers
 assert 'SECRET' not in caplog.text

@pytest.mark.parametrize('mode',['truncate-if-header-missing','truncate-after-N-bytes'])
def test_truncation_is_failure_not_successful_representation(tmp_path,mode):
 from urllib.request import Request,urlopen
 from http.client import IncompleteRead
 media=tmp_path/'data';media.write_bytes(b'a'*16384);server=fixture.RequestFixture(media,mode)
 try:
  with urlopen(server.start(),timeout=2) as response:
   with pytest.raises(IncompleteRead):response.read()
  assert server.requests[0]['bytes']<16384 and 'closed_early_ns' in server.requests[0]
 finally:server.close()
