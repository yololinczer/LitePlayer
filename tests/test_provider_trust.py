"""Offline source provenance tiers, adapters, spoofing and pure boundaries."""
from dataclasses import asdict, FrozenInstanceError, replace
import copy
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core.canonical_tracks import Provider
from core.provider_trust import (
    MetadataSource, SourceClass, SourceTrustInput, TrustEvidence, TrustLevel,
    TrustProfile, TrustSignal, classify_source_trust,
)
from core.source_trust_adapters import (
    trust_input_from_local, trust_input_from_source,
    trust_input_from_youtube, trust_input_from_ytmusic,
)

ROOT=Path(__file__).resolve().parents[1]
CORPUS_PATH=ROOT/'tests/fixtures/provider_trust.json'
CORPUS=json.loads(CORPUS_PATH.read_text())


def prepared(raw):
    values=dict(raw)
    values['provider']=Provider(values['provider']) if values.get('provider') is not None else None
    if 'metadata_source' in values:values['metadata_source']=MetadataSource(values['metadata_source'])
    return SourceTrustInput(**values)


def case_input(row):
    kind=row['adapter'];raw=row['input']
    if kind=='prepared':return prepared(raw)
    if kind=='ytmusic':return trust_input_from_ytmusic(raw)
    if kind=='youtube':return trust_input_from_youtube(raw)
    from core.cache import YTMusicTrack, SearchResult
    if kind=='ytmusic_track':return trust_input_from_ytmusic(YTMusicTrack(**raw))
    if kind=='youtube_search':return trust_input_from_youtube(SearchResult(**raw))
    raise AssertionError(kind)


@pytest.mark.parametrize('row',CORPUS,ids=lambda row:row['id'])
def test_independent_corpus_classes_and_capability_tiers(row):
    profile=classify_source_trust(case_input(row))
    assert {key:getattr(profile,key) for key in row['expected']}==row['expected']
    assert len(profile.evidence)==5 and len({item.signal for item in profile.evidence})==5
    if row['expected']['source_class'] in ('unknown','community'):
        assert profile.source_class not in (SourceClass.OFFICIAL_CATALOG,SourceClass.OFFICIAL_ARTIST)


@pytest.mark.parametrize('row',CORPUS,ids=lambda row:row['id'])
def test_corpus_repetition_no_mutation_and_bounded_public_evidence(row):
    raw=copy.deepcopy(row);value=case_input(row);saved=copy.deepcopy(value)
    first=classify_source_trust(value)
    assert first==classify_source_trust(value)==classify_source_trust(value)
    assert value==saved and row==raw
    assert max(len(e.detail) for e in first.evidence)<=90
    assert not hasattr(first,'rank_score') and not hasattr(first,'overall_trust')


@pytest.mark.parametrize('flags,available',[(flags,available) for flags in itertools.product((None,False,True),repeat=4) for available in (None,False,True)])
def test_generic_remote_evidence_provider_parity_and_positive_origin_gates(flags,available):
    profiles=[classify_source_trust(SourceTrustInput(provider,*flags,is_available=available))
              for provider in (Provider.YTMUSIC,Provider.YOUTUBE,Provider.SPOTIFY)]
    assert profiles[0]==profiles[1]==profiles[2]
    if not any(flag is True for flag in flags):assert profiles[0].source_class==SourceClass.UNKNOWN
    if profiles[0].source_class==SourceClass.COMMUNITY:assert flags[3] is True
    if profiles[0].has_conflict:assert profiles[0].source_class==SourceClass.UNKNOWN


@pytest.mark.parametrize('field',['is_catalog','is_official_artist','is_topic','is_community','is_available','local_exists','local_readable','metadata_complete'])
@pytest.mark.parametrize('bad',[0,1,'True',[]])
def test_bool_evidence_requires_real_bool_or_none(field,bad):
    with pytest.raises(TypeError):SourceTrustInput(Provider.YTMUSIC,**{field:bad})


def test_immutable_models_copy_evidence_and_strict_api():
    value=SourceTrustInput(Provider.YTMUSIC,is_catalog=True)
    profile=classify_source_trust(value)
    copied=list(profile.evidence);second=TrustProfile(profile.source_class,profile.metadata,profile.playback,copied)
    copied.clear();assert second==profile
    for obj,field in [(value,'provider'),(profile,'metadata'),(profile.evidence[0],'detail')]:
        assert not hasattr(obj,'__dict__')
        with pytest.raises(FrozenInstanceError):setattr(obj,field,None)
    with pytest.raises(TypeError):SourceTrustInput('future')
    with pytest.raises(TypeError):classify_source_trust({})
    with pytest.raises(TypeError):TrustEvidence(TrustSignal.CONFLICT,TrustLevel.LOW,[])
    with pytest.raises(TypeError):SourceTrustInput(Provider.LOCAL,metadata_source='embedded_tags')


@pytest.mark.parametrize('rtype,vtype,source,conflict',[
    ('song',None,SourceClass.OFFICIAL_CATALOG,False),
    ('song','MUSIC_VIDEO_TYPE_ATV',SourceClass.OFFICIAL_CATALOG,False),
    ('video','MUSIC_VIDEO_TYPE_OMV',SourceClass.OFFICIAL_ARTIST,False),
    ('video','MUSIC_VIDEO_TYPE_UGC',SourceClass.COMMUNITY,False),
    (None,'MUSIC_VIDEO_TYPE_ATV',SourceClass.OFFICIAL_CATALOG,False),
    ('video',None,SourceClass.UNKNOWN,False),
    ('song','MUSIC_VIDEO_TYPE_UGC',SourceClass.UNKNOWN,True),
    ('song','MUSIC_VIDEO_TYPE_OMV',SourceClass.UNKNOWN,True),
    ('video','MUSIC_VIDEO_TYPE_ATV',SourceClass.UNKNOWN,True),
    ('upload',None,SourceClass.UNKNOWN,True),
    ('artist','MUSIC_VIDEO_TYPE_ATV',SourceClass.UNKNOWN,True),
    ('song','UNKNOWN_NEW_TYPE',SourceClass.UNKNOWN,True),
    ('song',{},SourceClass.UNKNOWN,True),
])
def test_actual_ytmusic_structural_type_contract(rtype,vtype,source,conflict):
    profile=classify_source_trust(trust_input_from_ytmusic(dict(resultType=rtype,videoType=vtype,title='Official Video')))
    assert profile.source_class==source and profile.has_conflict==conflict


@pytest.mark.parametrize('title',['Official Video','Official Audio','Official Music Video','Topic','Artist Official','Официальное видео'])
@pytest.mark.parametrize('adapter',[trust_input_from_youtube,trust_input_from_ytmusic])
def test_display_and_invented_flags_never_prove_official_or_topic(title,adapter):
    raw=dict(title=title,channel=title,uploader=title,description='Provided to YouTube',
             channel_is_verified=True,is_catalog=True,isOfficial=True,isTopic=True,is_topic=True)
    profile=classify_source_trust(adapter(raw))
    assert profile.source_class==SourceClass.UNKNOWN


@pytest.mark.parametrize('available',[True,False,None])
def test_unavailable_official_changes_playback_not_origin(available):
    profile=classify_source_trust(trust_input_from_ytmusic({'resultType':'song','isAvailable':available}))
    assert profile.source_class==SourceClass.OFFICIAL_CATALOG and profile.metadata==TrustLevel.HIGH
    assert profile.playback=={True:TrustLevel.HIGH,False:TrustLevel.LOW,None:TrustLevel.UNKNOWN}[available]
    assert not profile.has_conflict


@pytest.mark.parametrize('bad',['true',1,{},[]])
def test_malformed_ytmusic_available_downgrades(bad):
    profile=classify_source_trust(trust_input_from_ytmusic({'resultType':'song','isAvailable':bad}))
    assert profile.has_conflict and profile.source_class==SourceClass.UNKNOWN


@pytest.mark.parametrize('availability,tier',[('public',TrustLevel.MEDIUM),('unlisted',TrustLevel.MEDIUM),
    ('private',TrustLevel.LOW),('needs_auth',TrustLevel.LOW),('premium_only',TrustLevel.LOW),
    ('subscriber_only',TrustLevel.LOW),(None,TrustLevel.UNKNOWN),('new_unknown',TrustLevel.UNKNOWN)])
def test_youtube_current_availability_does_not_supply_origin(availability,tier):
    profile=classify_source_trust(trust_input_from_youtube({'availability':availability}))
    assert profile.source_class==SourceClass.UNKNOWN and profile.playback==tier


@pytest.mark.parametrize('origin,tags,tier',[
    (MetadataSource.EMBEDDED_TAGS,dict(title='Song',artist='Artist'),TrustLevel.MEDIUM),
    (MetadataSource.EMBEDDED_TAGS,dict(title='Song',artist='Unknown Artist'),TrustLevel.LOW),
    (MetadataSource.EMBEDDED_TAGS,dict(title='Song',artist='Неизвестный исполнитель'),TrustLevel.LOW),
    (MetadataSource.EMBEDDED_TAGS,dict(title='',artist='Artist'),TrustLevel.LOW),
    (MetadataSource.FILENAME,dict(title='Song',artist='Artist'),TrustLevel.LOW),
    (MetadataSource.UNKNOWN,dict(title='Song',artist='Artist'),TrustLevel.UNKNOWN),
])
def test_local_probe_tag_origin_and_placeholder_policy(tmp_path,origin,tags,tier):
    path=tmp_path/'track.bin';path.write_bytes(b'not decoded by trust')
    value=trust_input_from_local(dict(path=path,**tags),metadata_source=origin)
    profile=classify_source_trust(value)
    assert profile.source_class==SourceClass.LOCAL_EXACT and profile.metadata==tier and profile.playback==TrustLevel.HIGH
    assert str(path) not in repr(profile)
    assert path.read_bytes()==b'not decoded by trust'


def test_local_missing_empty_directory_unreadable_and_vanishing(tmp_path,monkeypatch):
    for path in [tmp_path/'missing',tmp_path]:
        profile=classify_source_trust(trust_input_from_local({'path':path}))
        assert profile.source_class==SourceClass.UNKNOWN and profile.playback==TrustLevel.LOW
    path=tmp_path/'empty';path.touch()
    assert classify_source_trust(trust_input_from_local({'path':path})).source_class==SourceClass.UNKNOWN
    path.write_bytes(b'x')
    for error in [PermissionError('unreadable'),FileNotFoundError('vanished')]:
        with monkeypatch.context() as patch:
            def deny(*args,**kwargs):raise error
            patch.setattr(Path,'open',deny)
            profile=classify_source_trust(trust_input_from_local({'path':path}))
            assert profile.source_class==SourceClass.UNKNOWN and profile.playback==TrustLevel.LOW
    assert classify_source_trust(trust_input_from_local({})).playback==TrustLevel.UNKNOWN


def test_local_symlink_probe_and_stale_index_availability(tmp_path):
    path=tmp_path/'file';path.write_bytes(b'x');link=tmp_path/'link';link.symlink_to(path)
    real=classify_source_trust(trust_input_from_local({'path':path,'availability':'MISSING'}))
    alias=classify_source_trust(trust_input_from_local({'path':link,'availability':'AVAILABLE'}))
    assert real==alias and real.source_class==SourceClass.LOCAL_EXACT
    path.unlink()
    assert classify_source_trust(trust_input_from_local({'path':link,'availability':'AVAILABLE'})).source_class==SourceClass.UNKNOWN


def test_core_never_opens_files_or_changes_identity_layer(monkeypatch):
    import builtins
    def fail(*args,**kwargs):raise AssertionError('I/O in classifier')
    monkeypatch.setattr(builtins,'open',fail);monkeypatch.setattr(Path,'stat',fail)
    profile=classify_source_trust(SourceTrustInput(Provider.LOCAL,local_exists=True,local_readable=True))
    assert profile.source_class==SourceClass.LOCAL_EXACT


def test_future_provider_and_spotify_reservation_no_payload_assumptions():
    noise={'resultType':'song','videoType':'MUSIC_VIDEO_TYPE_ATV','channel_is_verified':True}
    assert classify_source_trust(trust_input_from_source('future',noise)).source_class==SourceClass.UNKNOWN
    assert classify_source_trust(trust_input_from_source(Provider.SPOTIFY,noise)).source_class==SourceClass.UNKNOWN
    for provider in Provider:
        assert classify_source_trust(SourceTrustInput(provider)).source_class==SourceClass.UNKNOWN


def test_public_evidence_never_echoes_secrets_and_actual_cached_shapes():
    from core.cache import SearchResult,StreamInfo,YTMusicTrack
    secret='https://signed.invalid/media?token=DO_NOT_ECHO'
    raw=StreamInfo(query=secret,url=secret,title='Official Video',http_headers={'Authorization':'DO_NOT_ECHO'})
    profiles=[classify_source_trust(trust_input_from_youtube(raw)),
              classify_source_trust(trust_input_from_ytmusic(YTMusicTrack('Opaque','Official Audio',['Artist']))),
              classify_source_trust(trust_input_from_youtube(SearchResult('Topic','Opaque',secret,uploader='Artist Official')))]
    assert all(p.source_class==SourceClass.UNKNOWN for p in profiles)
    assert 'DO_NOT_ECHO' not in repr(profiles)


@pytest.mark.parametrize('seed',['0','1','107','random'])
def test_fresh_process_determinism_and_forbidden_imports(seed,tmp_path):
    code='''
import importlib.abc,sys,json,hashlib
from dataclasses import asdict
from pathlib import Path
sys.path.insert(0,sys.argv[1])
class Blocked(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in {'PyQt6','sqlite3','requests','audio','ui','services','integrations','yt_dlp','ytmusicapi'} or name in {'core.track_matcher','core.mapping_policy','core.mapping_service','core.canonical_store'}:raise AssertionError(name)
sys.meta_path.insert(0,Blocked())
from core.canonical_tracks import Provider
from core.provider_trust import SourceTrustInput,MetadataSource,classify_source_trust
from core.source_trust_adapters import trust_input_from_ytmusic,trust_input_from_youtube
from core.cache import YTMusicTrack,SearchResult
rows=json.loads(Path(sys.argv[2]).read_text());results=[]
for row in rows:
 raw=dict(row['input']);kind=row['adapter']
 if kind=='prepared':
  raw['provider']=Provider(raw['provider']) if raw.get('provider') is not None else None
  if 'metadata_source' in raw:raw['metadata_source']=MetadataSource(raw['metadata_source'])
  value=SourceTrustInput(**raw)
 elif kind=='ytmusic':value=trust_input_from_ytmusic(raw)
 elif kind=='youtube':value=trust_input_from_youtube(raw)
 elif kind=='ytmusic_track':value=trust_input_from_ytmusic(YTMusicTrack(**raw))
 else:value=trust_input_from_youtube(SearchResult(**raw))
 result=classify_source_trust(value)
 assert {key:getattr(result,key) for key in row['expected']}==row['expected']
 results.append(asdict(result))
print(hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest())
'''
    env=os.environ.copy();env['PYTHONHASHSEED']=seed;env.pop('PYTHONPATH',None)
    child=subprocess.run([sys.executable,'-c',code,str(ROOT),str(CORPUS_PATH)],cwd=tmp_path,env=env,capture_output=True,text=True,timeout=20)
    assert child.returncode==0,child.stderr
    payload=[asdict(classify_source_trust(case_input(row))) for row in CORPUS]
    assert child.stdout.strip()==hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


def test_core_static_dependencies_and_no_selection_or_identity_coupling():
    import ast
    tree=ast.parse((ROOT/'core/provider_trust.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node,ast.ImportFrom):assert node.module in ('dataclasses','enum','core.canonical_tracks')
        assert not isinstance(node,ast.Import)
    assert set(SourceTrustInput.__dataclass_fields__).isdisjoint({'title','title_core','score','matcher_score','mapping_status','source_id','url'})


def test_corpus_international_annotations_describe_actual_input():
    for row in CORPUS:
        has_unicode=any(ord(char)>127 for char in json.dumps(row['input'],ensure_ascii=False))
        assert ('international' in row['tags'])==has_unicode
