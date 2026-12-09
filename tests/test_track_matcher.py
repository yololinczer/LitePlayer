"""Pure offline pair labels, decision gates and recording-level regressions."""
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

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.metadata_normalization import DurationUnit, NormalizedTrackFields, normalize_canonical_track, normalize_duration_ms, normalize_track_fields
from core.version_classifier import classify_track_version
from core.track_matcher import (
    EvidenceOutcome, MatchDecision, MatchEvidence, MatchResult, MatchSignal,
    STRONG_THRESHOLD, TrackMatchInput, match_tracks, prepare_match_input,
)

ROOT = Path(__file__).resolve().parents[1]
CORPUS_PATH = ROOT/'tests/fixtures/track_matcher_pairs.json'
CORPUS = json.loads(CORPUS_PATH.read_text())
CID = '00000000-0000-4000-8000-000000000001'
OTHER_CID = '00000000-0000-4000-8000-000000000002'


def prepared(title='Song', artists=('Artist',), album='Album', duration_ms=180000,
             isrc=None, canonical_id=None, provider_identities=()):
    fields = normalize_track_fields(title=title, artists=artists, album=album, duration_ms=duration_ms)
    identities = tuple(ProviderIdentity(**item) if isinstance(item, dict) else item for item in provider_identities)
    return TrackMatchInput(fields, classify_track_version(fields), isrc, canonical_id, identities)


@pytest.mark.parametrize('row', CORPUS, ids=lambda row: row['id'])
def test_golden_pairs(row):
    result = match_tracks(prepared(**row['a']), prepared(**row['b']))
    assert result.decision.value == row['expected']
    assert 0 <= result.score <= 100 and type(result.score) is int
    assert tuple(e for e in result.evidence if e.outcome in (EvidenceOutcome.CONTRADICTION, EvidenceOutcome.HARD_CONTRADICTION)) == result.contradictions


@pytest.mark.parametrize('row', CORPUS, ids=lambda row: row['id'])
def test_corpus_symmetry_and_repeated_permutations(row):
    a, b = prepared(**row['a']), prepared(**row['b'])
    first = match_tracks(a, b)
    for left, right in ((b,a), (a,b), (b,a)):
        assert match_tracks(left, right) == first


def test_balance_hard_negative_subset_and_no_false_auto_matches():
    assert len(CORPUS) == 800
    counts = {decision:sum(row['expected']==decision for row in CORPUS) for decision in ('exact','strong','uncertain','reject')}
    assert counts == dict(exact=120,strong=160,uncertain=240,reject=280)
    negatives = json.loads((ROOT/'tests/fixtures/track_matcher_hard_negatives.json').read_text())
    assert negatives == [row for row in CORPUS if row['expected']=='reject']
    for row in CORPUS:
        if row['expected'] in ('uncertain','reject'):
            assert match_tracks(prepared(**row['a']),prepared(**row['b'])).decision not in (MatchDecision.EXACT,MatchDecision.STRONG)


@pytest.mark.parametrize('identity', ['canonical','provider','isrc'])
def test_authoritative_identity_does_not_hide_metadata_anomalies(identity):
    kwargs = {'canonical':dict(canonical_id=CID),
              'provider':dict(provider_identities=(ProviderIdentity(Provider.YTMUSIC,'Opaque'),)),
              'isrc':dict(isrc='USAAA0000001')}[identity]
    a = prepared(title='Song (Live)', **kwargs)
    b = prepared(title='Other (Remix)', artists=('Cover Band',), duration_ms=500000, **kwargs)
    result = match_tracks(a,b)
    assert result.decision == MatchDecision.EXACT and result.score==100 and result.has_anomaly
    assert any(e.outcome==EvidenceOutcome.HARD_CONTRADICTION for e in result.contradictions)
    assert len(result.evidence)==len(MatchSignal)
    assert result==match_tracks(b,a)


def test_identity_precedence_and_different_ids_are_neutral():
    result = match_tracks(prepared(canonical_id=CID,isrc='USAAA0000001'),
                          prepared(canonical_id=CID,isrc='GBBBB0000001'))
    assert result.decision==MatchDecision.EXACT and result.has_anomaly
    a=prepared(canonical_id=CID,provider_identities=(ProviderIdentity(Provider.YTMUSIC,'A'),))
    b=prepared(canonical_id=OTHER_CID,provider_identities=(ProviderIdentity(Provider.YTMUSIC,'B'),))
    result=match_tracks(a,b)
    assert result.decision==MatchDecision.STRONG and not result.contradictions


def test_isrc_different_has_explicit_cap_even_with_maximal_support():
    a=prepared(title='Song (Live)',artists=('Artist feat. Guest',),isrc='USAAA0000001')
    b=prepared(title='Song [Live]',artists=('Artist feat. Guest',),isrc='GBBBB0000001')
    result=match_tracks(a,b)
    assert result.decision==MatchDecision.UNCERTAIN
    assert any(e.signal==MatchSignal.ISRC for e in result.contradictions)
    # Even if a future threshold is lowered, this explicit cap must hold.
    from unittest.mock import patch
    with patch('core.track_matcher.STRONG_THRESHOLD',0):
        assert match_tracks(a,b).decision==MatchDecision.UNCERTAIN


def test_isrc_validation_uses_existing_domain_contract():
    assert prepared(isrc='us-aaa-00-00001').isrc=='USAAA0000001'
    assert prepared(isrc='bad').isrc is None
    assert match_tracks(prepared(isrc='bad'),prepared()).decision==MatchDecision.STRONG


@pytest.mark.parametrize('title_a,title_b,decision', [
    ('Song','SONG',MatchDecision.STRONG),
    ('Song — Part II','Song - Part II',MatchDecision.STRONG),
    ('The Sound of Silence','Sound of Silence',MatchDecision.UNCERTAIN),
    ('Sound of Silence','Silence of Sound',MatchDecision.UNCERTAIN),
    ('Intro','Intro 2',MatchDecision.REJECT),
    ('Part I','Part II',MatchDecision.REJECT),
    ('Track 1','Track 2',MatchDecision.REJECT),
    ('AC/DC','ACDC',MatchDecision.REJECT),
    ('Beyoncé','Beyonce',MatchDecision.REJECT),
    ('Би-2','Bi-2',MatchDecision.REJECT),
    ('夜に駆ける','夜に駆ける',MatchDecision.STRONG),
    ('','',MatchDecision.UNCERTAIN),
])
def test_title_policy_no_fuzzy_accent_transliteration_or_empty_match(title_a,title_b,decision):
    assert match_tracks(prepared(title=title_a),prepared(title=title_b)).decision==decision


@pytest.mark.parametrize('artists_a,artists_b,decision', [
    (('A','B'),('B','A'),MatchDecision.STRONG),
    (('A','B'),('A',),MatchDecision.UNCERTAIN),
    (('A','B'),('B','C'),MatchDecision.REJECT),
    (('A, B',),('A','B'),MatchDecision.UNCERTAIN),
    (('A & B',),('A','B'),MatchDecision.UNCERTAIN),
    (('Earth, Wind & Fire',),('Earth, Wind & Fire',),MatchDecision.STRONG),
    (('AC/DC',),('AC/DC',),MatchDecision.STRONG),
    (('P!nk',),('P!nk',),MatchDecision.STRONG),
    (('Diddy',),('Puff Daddy',),MatchDecision.REJECT),
    (('Unknown Artist',),('Unknown Artist',),MatchDecision.UNCERTAIN),
    (('Неизвестный исполнитель',),('Неизвестный исполнитель',),MatchDecision.UNCERTAIN),
    ((),(),MatchDecision.UNCERTAIN),
])
def test_artist_order_collapsed_credit_alias_and_placeholder_policy(artists_a,artists_b,decision):
    assert match_tracks(prepared(artists=artists_a),prepared(artists=artists_b)).decision==decision


def test_missing_feature_does_not_reject_and_conflict_caps():
    assert match_tracks(prepared(artists=('A feat. B',)),prepared(artists=('A',))).decision==MatchDecision.STRONG
    assert match_tracks(prepared(artists=('A feat. B',)),prepared(artists=('A feat. C',))).decision==MatchDecision.UNCERTAIN


# Independent boundary labels: fixed maximum avoids moving relative limits.
DURATION_BOUNDARIES = [
    (maximum,delta,weight,decision)
    for maximum,bounds in [(45000,(450,900,1350,10000)),(180000,(1500,3000,5000,18000)),(600000,(1500,3000,5000,60000))]
    for boundary,weight_before,weight_after,decision_before,decision_after in [
        (bounds[0],20,18,'strong','strong'),
        (bounds[1],18,8,'strong','uncertain'),
        (bounds[2],8,-20,'uncertain','uncertain'),
        (bounds[3],-20,-30,'uncertain','reject'),
    ]
    for delta,weight,decision in [(boundary-1,weight_before,decision_before),
                                  (boundary,weight_before,decision_before),
                                  (boundary+1,weight_after,decision_after)]
]


@pytest.mark.parametrize('maximum,delta,weight,decision',DURATION_BOUNDARIES)
def test_duration_threshold_boundaries(maximum,delta,weight,decision):
    result=match_tracks(prepared(duration_ms=maximum),prepared(duration_ms=maximum-delta))
    assert result.decision.value==decision
    assert next(e.weight for e in result.evidence if e.signal==MatchSignal.DURATION)==weight


def test_relative_duration_and_missing_duration_gate():
    short=match_tracks(prepared(duration_ms=45000),prepared(duration_ms=40000))
    long=match_tracks(prepared(duration_ms=600000),prepared(duration_ms=595000))
    assert next(e.weight for e in short.evidence if e.signal==MatchSignal.DURATION)==-20
    assert next(e.weight for e in long.evidence if e.signal==MatchSignal.DURATION)==8
    assert match_tracks(prepared(duration_ms=None),prepared()).decision==MatchDecision.UNCERTAIN


@pytest.mark.parametrize('left,right,decision', [
    ('Live','Live Version','strong'), ('Live','Remix','reject'),
    ('Slowed','Sped Up','reject'), ('Slowed + Reverb','Slowed + Reverb','strong'),
    ('Slowed + Reverb','Slowed','uncertain'), ('Acoustic',None,'uncertain'),
    ('Karaoke',None,'uncertain'), ('Cover',None,'uncertain'), ('Nightcore',None,'uncertain'),
    ('2011 Remaster',None,'uncertain'), ('Radio Edit',None,'uncertain'),
    ('Special Version','Special Version','uncertain'), ('Slowed Sped Up','Live','uncertain'),
    ('Live at Remix Club','Live at Remix Club','strong'),
    ('Live at Remix Club','Live at Concert Hall','uncertain'),
    ('Tiësto Remix','Fred again.. Remix','uncertain'),
    ('Tiësto Remix','Remix','uncertain'), ('2011 Remaster','2024 Remaster','uncertain'),
])
def test_version_recording_details_and_uncertainty(left,right,decision):
    def title(suffix):return 'Song'+(f' ({suffix})' if suffix else '')
    assert match_tracks(prepared(title=title(left)),prepared(title=title(right))).decision.value==decision


def test_album_support_never_rescues_bad_core_and_placeholders_neutral():
    assert match_tracks(prepared(),prepared(album='Compilation')).decision==MatchDecision.STRONG
    assert match_tracks(prepared(),prepared(title='Other',artists=('Other',))).decision==MatchDecision.REJECT
    result=match_tracks(prepared(album='Unknown Album'),prepared(album='Unknown Album'))
    assert next(e.weight for e in result.evidence if e.signal==MatchSignal.ALBUM)==0
    assert match_tracks(prepared(duration_ms=None),prepared(duration_ms=None)).decision==MatchDecision.UNCERTAIN


@pytest.mark.parametrize('left_provider,right_provider',list(itertools.product(Provider,repeat=2)))
def test_provider_names_cannot_change_metadata_result(left_provider,right_provider):
    result=match_tracks(prepared(provider_identities=(ProviderIdentity(left_provider,'Distinct-A'),)),
                        prepared(provider_identities=(ProviderIdentity(right_provider,'Distinct-B'),)))
    assert result==match_tracks(prepared(),prepared())


def test_provider_id_opaque_case_and_no_secret_or_path_echo():
    result=match_tracks(prepared(provider_identities=(ProviderIdentity(Provider.YTMUSIC,'AbC'),)),
                        prepared(provider_identities=(ProviderIdentity(Provider.YTMUSIC,'abc'),)))
    assert result.decision==MatchDecision.STRONG
    secret='https://signed.invalid/audio?token=DO_NOT_ECHO'
    source=ProviderIdentity(Provider.LOCAL,secret)
    result=match_tracks(prepared(provider_identities=(source,)),prepared(provider_identities=(source,)))
    assert result.decision==MatchDecision.EXACT
    assert secret not in json.dumps(asdict(result)) and 'DO_NOT_ECHO' not in repr(result)


def test_reflexivity_without_fake_identity_and_nontransitive_duration_edge():
    assert match_tracks(prepared(),prepared()).decision==MatchDecision.STRONG
    assert match_tracks(prepared(canonical_id=CID),prepared(canonical_id=CID)).decision==MatchDecision.EXACT
    assert match_tracks(prepared(title='',artists=(),duration_ms=None),prepared(title='',artists=(),duration_ms=None)).decision==MatchDecision.UNCERTAIN
    a,b,c=(prepared(duration_ms=value,album=None) for value in (180000,182600,185200))
    assert match_tracks(a,b).decision==match_tracks(b,c).decision==MatchDecision.STRONG
    assert match_tracks(a,c).decision==MatchDecision.UNCERTAIN


def test_explicit_canonical_helper_no_mutation_or_storage():
    track=CanonicalTrack(CID,'Song (Live)',('Artist',),'Album',180000,'USAAA0000001',
                         (ProviderIdentity(Provider.YTMUSIC,'Opaque'),))
    norm=normalize_canonical_track(track);version=classify_track_version(norm)
    originals=copy.deepcopy((track,norm,version,track.provider_identities))
    value=prepare_match_input(track,norm,version)
    assert value.normalized is norm and value.version is version
    result=match_tracks(value,value)
    assert result.decision==MatchDecision.EXACT
    assert (track,norm,version,track.provider_identities)==originals
    for obj,name,new in [(value,'isrc',None),(result,'score',1),(result.evidence[0],'detail','changed')]:
        assert not hasattr(obj,'__dict__')
        with pytest.raises(FrozenInstanceError):setattr(obj,name,new)
    ids=list(value.provider_identities)
    copied=TrackMatchInput(norm,version,provider_identities=ids);ids.clear()
    assert copied.provider_identities==value.provider_identities
    evidence=list(result.evidence);contradictions=list(result.contradictions)
    copied_result=MatchResult(result.decision,result.score,evidence,contradictions)
    evidence.clear();contradictions.clear()
    assert copied_result==result


@pytest.mark.parametrize('duration', [0,-1,True,'180000',1.5,2**63])
def test_invalid_prepared_duration_rejected_without_guessing_units(duration):
    fields=NormalizedTrackFields('song','song',artists=('artist',),duration_ms=duration)
    with pytest.raises(ValueError,match='duration'):TrackMatchInput(fields,classify_track_version(fields))


def test_input_types_invalid_identity_and_inconsistent_profile_rejected():
    with pytest.raises(TypeError):match_tracks({},prepared())
    with pytest.raises(TypeError):prepare_match_input({},prepared().normalized,prepared().version)
    with pytest.raises(ValueError):prepared(canonical_id='not-a-uuid')
    with pytest.raises(ValueError):prepared(provider_identities=(ProviderIdentity(Provider.YTMUSIC,'Album','album'),))
    value=prepared(title='Song (Live)')
    with pytest.raises(ValueError,match='supporting'):TrackMatchInput(value.normalized,replace(value.version,evidence=()))
    with pytest.raises(ValueError,match='immutable'):MatchEvidence(MatchSignal.TITLE,EvidenceOutcome.EXACT,40,[])
    with pytest.raises(ValueError,match='immutable'):MatchResult(MatchDecision.STRONG,90,[{}],[])


def test_real_provider_local_queue_playlist_and_history_boundaries(tmp_path):
    from core.cache import YTMusicTrack
    from core.track_adapters import canonical_from_local_track,canonical_from_ytmusic_track
    from integrations.playlist_manager import PlaylistTrack
    from ui.main_window import TrackMetadata
    from integrations.search_integration import CategorizedSearchResult
    def candidate(track):
        fields=normalize_canonical_track(track)
        return prepare_match_input(track,fields,classify_track_version(fields))
    raw={'videoId':'V','title':'Local Song','artists':[{'name':'Artist'}],'album':{'name':'Album'},'duration_seconds':123}
    remote=canonical_from_ytmusic_track(raw,canonical_id=CID)
    cached=canonical_from_ytmusic_track(YTMusicTrack('V','Local Song',['Artist'],'Album','2:03'),canonical_id=OTHER_CID)
    assert match_tracks(candidate(remote),candidate(cached)).decision==MatchDecision.EXACT
    local=canonical_from_local_track(dict(path=str(tmp_path/'missing.flac'),title='Local Song',artist='Artist',duration=123),canonical_id=OTHER_CID)
    assert match_tracks(candidate(remote),candidate(local)).decision==MatchDecision.STRONG
    queue=TrackMetadata('Local Song','Artist','','','V',duration_s=123)
    search=CategorizedSearchResult('Songs','Local Song','','','V','Artist',123000,'Album')
    playlist=PlaylistTrack(1,'V','Local Song','Artist',duration=123000)
    history=dict(title='Local Song',artist='Artist',duration=123)
    inputs=[prepared(title=queue.title,artists=(queue.artist,),duration_ms=normalize_duration_ms(queue.duration_s,unit=DurationUnit.SECONDS)),
            prepared(title=search.title,artists=(search.artist,),duration_ms=search.duration_ms),
            prepared(title=playlist.title,artists=(playlist.artist,),duration_ms=normalize_duration_ms(playlist.duration,unit=DurationUnit.MILLISECONDS)),
            prepared(title=history['title'],artists=(history['artist'],),duration_ms=normalize_duration_ms(history['duration'],unit=DurationUnit.SECONDS))]
    for value in inputs:assert match_tracks(candidate(remote),value).decision==MatchDecision.STRONG
    assert not (tmp_path/'missing.flac').exists()


@pytest.mark.parametrize('seed',['0','1','107','random'])
def test_fresh_process_digest_pure_import_and_no_provider_branch(seed,tmp_path):
    code='''
import hashlib,importlib.abc,json,sys
from dataclasses import asdict
from pathlib import Path
sys.path.insert(0,sys.argv[1])
class Blocked(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'PyQt6','sqlite3','requests','ytmusicapi','yt_dlp','audio','ui','services','integrations'} or fullname=='core.canonical_store':
   raise AssertionError('Forbidden dependency: '+fullname)
sys.meta_path.insert(0,Blocked())
from core.canonical_tracks import ProviderIdentity
from core.metadata_normalization import normalize_track_fields
from core.version_classifier import classify_track_version
from core.track_matcher import TrackMatchInput,match_tracks
def prepare(raw):
 fields=normalize_track_fields(**{key:raw[key] for key in ('title','artists','album','duration_ms') if key in raw})
 return TrackMatchInput(fields,classify_track_version(fields),raw.get('isrc'),raw.get('canonical_id'),tuple(ProviderIdentity(**p) for p in raw.get('provider_identities',())))
rows=json.loads(Path(sys.argv[2]).read_text());results=[]
for row in rows:
 a,b=prepare(row['a']),prepare(row['b']);result=match_tracks(a,b)
 assert result.decision.value==row['expected'] and result==match_tracks(b,a),row['id']
 results.append(asdict(result))
assert not any(name.split('.')[0] in {'PyQt6','sqlite3','requests','audio','ui','services','integrations'} for name in sys.modules)
print(hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest())
'''
    env=os.environ.copy();env.pop('PYTHONPATH',None);env['PYTHONHASHSEED']=seed
    completed=subprocess.run([sys.executable,'-c',code,str(ROOT),str(CORPUS_PATH)],cwd=tmp_path,env=env,text=True,capture_output=True,timeout=30)
    assert completed.returncode==0,completed.stderr
    results=[asdict(match_tracks(prepared(**row['a']),prepared(**row['b']))) for row in CORPUS]
    assert completed.stdout.strip()==hashlib.sha256(json.dumps(results,sort_keys=True).encode()).hexdigest()


def test_no_provider_specific_or_runtime_import_branches():
    import ast
    tree=ast.parse((ROOT/'core/track_matcher.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node,ast.ImportFrom):assert node.module in ('dataclasses','enum','uuid','core.canonical_tracks','core.metadata_normalization','core.version_classifier','core.recording_variants','core.match_authority')
        if isinstance(node,ast.Import):assert all(alias.name=='re' for alias in node.names)
        if isinstance(node,ast.Attribute):assert not (isinstance(node.value,ast.Name) and node.value.id=='Provider')
    assert STRONG_THRESHOLD==88
