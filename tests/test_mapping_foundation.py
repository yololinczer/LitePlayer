"""Offline policy decisions and atomic persistence with isolated SQLite files."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, asdict, replace
import copy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from core.canonical_store import CanonicalTrackStore, ProviderIdentityConflict
from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.mapping_policy import (
    POLICY_VERSION, MappingAction, MappingDecision, MappingOrigin, MappingReason,
    MappingRecord, MappingStatus, evaluate_mapping,
)
from core.mapping_service import CanonicalMappingService, _SELECT
from core.metadata_normalization import normalize_track_fields
from core.track_matcher import MatchDecision, MatchResult, TrackMatchInput, match_tracks
from core.version_classifier import classify_track_version
from utils.sqlite_store import connection

ROOT = Path(__file__).resolve().parents[1]
A = '00000000-0000-4000-8000-000000000001'
B = '00000000-0000-4000-8000-000000000002'
C = '00000000-0000-4000-8000-000000000003'
ID = ProviderIdentity(Provider.YTMUSIC, 'Opaque-Ё夜')
MATRIX = json.loads((ROOT/'tests/fixtures/mapping_policy_matrix.json').read_text())
CORPUS = json.loads((ROOT/'tests/fixtures/track_matcher_pairs.json').read_text())


def prepared(**raw):
    fields = normalize_track_fields(**{key:raw[key] for key in ('title','artists','album','duration_ms') if key in raw})
    return TrackMatchInput(fields, classify_track_version(fields), raw.get('isrc'), raw.get('canonical_id'),
        tuple(ProviderIdentity(**identity) for identity in raw.get('provider_identities', ())))


def result(decision='strong'):
    base = dict(title='Song', artists=('Artist',), duration_ms=180000, album='Album')
    other = base.copy()
    if decision=='exact':base['isrc']=other['isrc']='USAAA0000001'
    if decision=='uncertain':other['duration_ms']=None
    if decision=='reject':other['artists']=('Other',)
    return match_tracks(prepared(**base), prepared(**other))



def bound_result(service, identity, target, decision='strong'):
    """Persistence tests use real compared snapshots, pure policy tests stay unbound."""
    if decision not in ('strong', 'exact'):
        return result(decision)
    track = service.store.get(target)
    candidate = replace(track, canonical_id=target if decision == 'exact' else
                        '00000000-0000-4000-8000-000000000099',
                        provider_identities=(identity,))
    return service.compare_candidate(candidate, identity, target)

def record(owner=A, status=MappingStatus.AUTO_CONFIRMED):
    origin={MappingStatus.AUTO_CONFIRMED:MappingOrigin.AUTO,MappingStatus.USER_CONFIRMED:MappingOrigin.USER,MappingStatus.LEGACY:MappingOrigin.LEGACY}[status]
    if status==MappingStatus.LEGACY:return MappingRecord(ID,owner,status,origin)
    return MappingRecord(ID,owner,status,origin,MatchDecision.STRONG,95,False,False,False,POLICY_VERSION,'created','updated')


@pytest.mark.parametrize('row',MATRIX,ids=lambda row:'-'.join(str(row[k]) for k in row))
def test_independent_policy_matrix(row):
    value=result(row['matcher'])
    negatives=result('reject').contradictions if row['contradictions'] else ()
    value=replace(value,has_anomaly=row['anomaly'],contradictions=negatives)
    state=row['state'];existing=None
    if state.startswith(('same_','other_')):
        status={'auto':MappingStatus.AUTO_CONFIRMED,'user':MappingStatus.USER_CONFIRMED,'legacy':MappingStatus.LEGACY}[state.split('_')[1]]
        existing=record(A if state.startswith('same') else B,status)
    decision=evaluate_mapping(value,target_canonical_id=A,existing=existing,pair_rejected=state=='user_rejected')
    assert decision.action.value==row['expected_action']
    assert decision.auto_allowed==(decision.action==MappingAction.AUTO_MAP)


@pytest.mark.parametrize('row',CORPUS,ids=lambda row:row['id'])
def test_real_matcher_corpus_policy(row):
    value=match_tracks(prepared(**row['a']),prepared(**row['b']))
    expected=(MappingAction.REJECT if value.decision==MatchDecision.REJECT else
              MappingAction.NEEDS_REVIEW if value.decision==MatchDecision.UNCERTAIN or value.contradictions or value.has_anomaly else MappingAction.AUTO_MAP)
    assert evaluate_mapping(value,target_canonical_id=A).action==expected


@pytest.mark.parametrize('value',[
    replace(result('exact'),score=20),replace(result(),score=20),
    replace(result(),contradictions=result('reject').contradictions),
    replace(result(),evidence=()),replace(result(),has_anomaly='bad'),
    MatchResult(MatchDecision.EXACT,100,(),()),
])
def test_malformed_result_never_grants_automatic_permission(value):
    assert evaluate_mapping(value,target_canonical_id=A).action==MappingAction.NEEDS_REVIEW


@pytest.mark.parametrize('provider',list(Provider))
@pytest.mark.parametrize('decision',['exact','strong','uncertain','reject'])
def test_provider_independent_policy_and_frozen_models(provider,decision):
    value=result(decision);saved=copy.deepcopy(value)
    existing=replace(record(),identity=ProviderIdentity(provider,'Opaque'))
    assert evaluate_mapping(value,target_canonical_id=A,existing=existing)==evaluate_mapping(value,target_canonical_id=A,existing=record())
    assert value==saved
    for obj,name in [(value,'score'),(existing,'origin'),(evaluate_mapping(value,target_canonical_id=A),'action')]:
        with pytest.raises(FrozenInstanceError):setattr(obj,name,None)


@pytest.fixture
def service(tmp_path):
    store=CanonicalTrackStore(tmp_path/'isolated.sqlite')
    for key in (A,B,C):store.create(CanonicalTrack(key,'Song',('Artist',),duration_ms=180000))
    return CanonicalMappingService(store)


def snapshot(service):
    with connection(service.store.db_path,transaction=False) as conn:
        return {name:[tuple(row) for row in conn.execute('SELECT * FROM '+name+' ORDER BY 1,2')]
            for name in ['canonical_tracks','canonical_track_artists','provider_identities','canonical_mapping_metadata','canonical_mapping_rejections']}


@pytest.mark.parametrize('kind',['exact','strong'])
def test_auto_map_restart_and_no_churn(service,kind):
    assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,kind)).action==MappingAction.AUTO_MAP
    state=service.get_mapping_state(ID);before=snapshot(service)
    assert state.status==MappingStatus.AUTO_CONFIRMED and state.origin==MappingOrigin.AUTO
    assert state.policy_version==POLICY_VERSION and state.matcher_decision.value==kind
    assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,)).action==MappingAction.KEEP_EXISTING
    for decision in ['uncertain','reject']:
        assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,decision)).action==MappingAction.KEEP_EXISTING
    assert snapshot(service)==before
    reopened=CanonicalMappingService(CanonicalTrackStore(service.store.db_path))
    assert reopened.get_mapping_state(ID)==state and reopened.list_mapping_records(A)==(state,)


@pytest.mark.parametrize('kind',['uncertain','reject'])
def test_unresolved_does_not_write_positive_or_negative(service,kind):
    before=snapshot(service)
    service.apply_auto_mapping(ID,A,bound_result(service,ID,A,kind))
    assert snapshot(service)==before
    assert service.get_mapping_state(ID) is None and not service.is_pair_rejected(ID,A)


@pytest.mark.parametrize('proof',['canonical_id','provider_identities','isrc'])
def test_exact_anomalies_not_persisted(service,proof):
    extra={'canonical_id':A} if proof=='canonical_id' else {'isrc':'USAAA0000001'} if proof=='isrc' else {'provider_identities':[dict(provider='ytmusic',provider_id=ID.provider_id)]}
    left=prepared(title='Song (Live)',artists=('Artist',),duration_ms=180000,**extra)
    right=prepared(title='Other (Remix)',artists=('Other',),duration_ms=500000,**extra)
    value=match_tracks(left,right)
    assert value.decision==MatchDecision.EXACT and value.has_anomaly
    before=snapshot(service)
    assert service.apply_auto_mapping(ID,A,value).action==MappingAction.NEEDS_REVIEW
    assert snapshot(service)==before


@pytest.mark.parametrize('user',[False,True])
def test_existing_other_owner_cannot_be_stolen(service,user):
    if user:service.confirm_mapping(ID,A,result('reject'))
    else:service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    before=snapshot(service)
    assert service.apply_auto_mapping(ID,B,bound_result(service,ID,B,'exact')).action==MappingAction.CONFLICT
    with pytest.raises(ProviderIdentityConflict):service.confirm_mapping(ID,B)
    assert snapshot(service)==before


def test_user_rejection_confirm_and_pair_specific_memory(service):
    rejected=service.reject_mapping(ID,A)
    assert service.reject_mapping(ID,A)==rejected  # Created timestamp retained.
    assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,'exact')).action==MappingAction.REJECT
    service.apply_auto_mapping(ID,B,bound_result(service,ID,B,))
    assert service.get_mapping_state(ID).canonical_id==B
    service.reject_mapping(ID,B)
    confirmed=service.confirm_mapping(ID,A,result('reject'))
    assert confirmed.status==MappingStatus.USER_CONFIRMED and confirmed.override_warning
    assert not service.is_pair_rejected(ID,A) and service.is_pair_rejected(ID,B)
    before=snapshot(service)
    for kind in ['exact','strong','uncertain','reject']:
        assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,kind)).action==MappingAction.KEEP_EXISTING
    assert service.confirm_mapping(ID,A,result())==confirmed
    assert snapshot(service)==before
    service.reject_mapping(ID,A)
    assert service.get_mapping_state(ID) is None
    assert service.store.get(A) is not None  # No canonical garbage collection.
    reopened=CanonicalMappingService(CanonicalTrackStore(service.store.db_path))
    assert reopened.is_pair_rejected(ID,A) and reopened.is_pair_rejected(ID,B)


def test_reject_other_pair_keeps_current_owner(service):
    state=service.confirm_mapping(ID,A)
    service.reject_mapping(ID,B)
    assert service.get_mapping_state(ID)==state
    assert service.is_pair_rejected(ID,B) and not service.is_pair_rejected(ID,A)


def test_explicit_user_reassign_and_stale_expected_owner(service):
    service.confirm_mapping(ID,A)
    service.reject_mapping(ID,B)
    moved=service.reassign_mapping_by_user(ID,A,B,result('uncertain'))
    assert moved.canonical_id==B and moved.status==MappingStatus.USER_CONFIRMED and moved.override_warning
    assert service.is_pair_rejected(ID,A) and not service.is_pair_rejected(ID,B)
    assert service.store.get(A) and service.store.get(B)
    before=snapshot(service)
    with pytest.raises(ProviderIdentityConflict):service.reassign_mapping_by_user(ID,A,C)
    assert snapshot(service)==before


def test_created_timestamp_preserved_on_auto_to_user(service,monkeypatch):
    import core.mapping_service as module
    monkeypatch.setattr(module,'_now',lambda:'2026-01-01T00:00:00+00:00')
    service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    first=service.get_mapping_state(ID)
    monkeypatch.setattr(module,'_now',lambda:'2026-01-02T00:00:00+00:00')
    second=service.confirm_mapping(ID,A)
    assert second.created_at==first.created_at and second.updated_at!=first.updated_at
    assert service.get_mapping_state(ID)==second


@pytest.mark.parametrize('operation,phase',[(op,phase) for op,phases in {
    'auto':['attach','metadata','commit'], 'confirm':['attach','metadata','clear_rejection','commit'],
    'reject':['detach','save_rejection','commit'],
    'reassign':['detach','save_rejection','attach','metadata','clear_rejection','commit'],
}.items() for phase in phases])
def test_whole_transaction_rollback(service,monkeypatch,operation,phase):
    import core.mapping_service as module
    if operation=='confirm':service.reject_mapping(ID,A)
    if operation in ('reject','reassign'):service.confirm_mapping(ID,A)
    before=snapshot(service)
    def fail(*args,**kwargs):raise sqlite3.OperationalError('injected write failure')
    if phase=='commit':
        original=module.connection
        @contextmanager
        def before_commit(*args,**kwargs):
            with original(*args,**kwargs) as conn:
                yield conn
                fail()
        monkeypatch.setattr(module,'connection',before_commit)
    else:
        method={'attach':'_attach_identity','metadata':'_write_metadata','clear_rejection':'_clear_rejection',
                'detach':'_detach','save_rejection':'_save_rejection'}[phase]
        original=getattr(service,method)
        def fail_after(*args,**kwargs):
            original(*args,**kwargs)
            fail()
        monkeypatch.setattr(service,method,fail_after)
    call={'auto':lambda:service.apply_auto_mapping(ID,A,bound_result(service,ID,A,)),'confirm':lambda:service.confirm_mapping(ID,A),
          'reject':lambda:service.reject_mapping(ID,A),'reassign':lambda:service.reassign_mapping_by_user(ID,A,B)}[operation]
    with pytest.raises(sqlite3.OperationalError,match='injected'):call()
    assert snapshot(service)==before


@pytest.mark.parametrize('conflicting',[False,True])
def test_64_concurrent_attempts_one_owner_no_partial_state(service,conflicting):
    barrier=Barrier(64)
    def apply(index):
        barrier.wait(timeout=20)
        return service.apply_auto_mapping(ID,B if conflicting and index%2 else A,bound_result(service,ID,B if conflicting and index%2 else A,)).action.value
    with ThreadPoolExecutor(max_workers=64) as pool:actions=list(pool.map(apply,range(64)))
    counts=Counter(actions)
    assert counts['auto_map']==1
    assert counts['conflict']==(32 if conflicting else 0)
    assert counts['keep_existing']==(31 if conflicting else 63)
    with connection(service.store.db_path,transaction=False) as conn:
        assert conn.execute('SELECT COUNT(*) FROM provider_identities').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM canonical_mapping_metadata').fetchone()[0]==1
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
    out=ROOT/'tests/artifacts/mapping_foundation/concurrency.json'
    data=json.loads(out.read_text()) if out.exists() else {}
    data['conflicting_targets' if conflicting else 'same_target']={'attempts':64,'actions':dict(counts),'owner_count':1,'provenance_count':1,'partial_rows':0}
    out.write_text(json.dumps(data,indent=2)+'\n')


@pytest.mark.parametrize('old_kind',['legacy_database','canonical_only','existing_identities'])
def test_additive_idempotent_migration_preserves_old_rows(tmp_path,old_kind):
    from core.canonical_store import SCHEMA
    path=tmp_path/'old.sqlite'
    with connection(path) as conn:
        conn.execute('CREATE TABLE history(query TEXT,duration INTEGER)')
        conn.execute("INSERT INTO history VALUES ('legacy',123)")
        conn.execute('PRAGMA user_version=7')
        if old_kind!='legacy_database':
            for statement in SCHEMA:
                if 'canonical_mapping_' not in statement and 'provider_identities_relation' not in statement:conn.execute(statement)
            conn.execute("INSERT INTO canonical_tracks(canonical_id,title) VALUES (?,'old')",(A,))
            if old_kind=='existing_identities':conn.execute('INSERT INTO provider_identities VALUES (?,?,?,?)',(A,*((ID.provider.value,ID.entity_type,ID.provider_id))))
    first=CanonicalTrackStore(path);second=CanonicalTrackStore(path)
    service=CanonicalMappingService(second)
    with connection(path,transaction=False) as conn:
        assert tuple(conn.execute('SELECT * FROM history').fetchone())==('legacy',123)
        assert conn.execute('PRAGMA user_version').fetchone()[0]==7
        assert conn.execute('SELECT COUNT(*) FROM canonical_mapping_metadata').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM canonical_mapping_rejections').fetchone()[0]==0
    if old_kind=='existing_identities':
        state=service.get_mapping_state(ID)
        assert state.status==MappingStatus.LEGACY and state.origin==MappingOrigin.LEGACY
        assert service.apply_auto_mapping(ID,A,bound_result(service,ID,A,'reject')).action==MappingAction.KEEP_EXISTING
        assert first.get(A)==second.get(A)


def test_unknown_provider_rows_opaque_unicode_and_future_metadata_retained(service):
    service.confirm_mapping(ID,A)
    with connection(service.store.db_path) as conn:
        conn.execute("INSERT INTO provider_identities VALUES (?,'future','track','夜/Ё?Opaque')",(A,))
        conn.execute("""INSERT INTO canonical_mapping_metadata(provider,entity_type,provider_id,canonical_id,status,origin,override_warning,policy_version,created_at,updated_at)
            VALUES ('future','track','夜/Ё?Opaque',?,'user_confirmed','user',0,1,'created','updated')""",(A,))
    before=snapshot(service)
    assert service.list_mapping_records(A)==(service.get_mapping_state(ID),)
    service.store.update_metadata(A,title='updated',artists=('Artist',))
    after=snapshot(service)
    assert after['provider_identities']==before['provider_identities']
    assert after['canonical_mapping_metadata']==before['canonical_mapping_metadata']
    assert CanonicalTrackStore(service.store.db_path).get(A).provider_identities==(ID,)


def test_constraints_foreign_keys_and_indexed_hot_queries(service):
    service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    with connection(service.store.db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):conn.execute('INSERT INTO provider_identities VALUES (?,?,?,?)',(B,ID.provider.value,ID.entity_type,ID.provider_id))
        with pytest.raises(sqlite3.IntegrityError):conn.execute('UPDATE canonical_mapping_metadata SET canonical_id=?',(B,))
        with pytest.raises(sqlite3.IntegrityError):conn.execute('UPDATE provider_identities SET canonical_id=?',(B,))
        with pytest.raises(sqlite3.IntegrityError):conn.execute("UPDATE canonical_mapping_metadata SET origin='user'")
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0]==1
        queries=[(_SELECT+' WHERE p.provider=? AND p.entity_type=? AND p.provider_id=?',(ID.provider.value,ID.entity_type,ID.provider_id)),
                 (_SELECT+' WHERE p.canonical_id=?',(A,)),
                 ('SELECT 1 FROM canonical_mapping_rejections WHERE provider=? AND entity_type=? AND provider_id=? AND canonical_id=?',(ID.provider.value,ID.entity_type,ID.provider_id,A))]
        for query,args in queries:
            plan=' '.join(row['detail'] for row in conn.execute('EXPLAIN QUERY PLAN '+query,args))
            assert 'SCAN' not in plan and 'SEARCH' in plan


def test_no_merge_propagation_or_mutation(service):
    snapshots=[service.store.get(key) for key in (A,B,C)]
    service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    second=ProviderIdentity(Provider.LOCAL,'/missing/opaque.flac')
    service.apply_auto_mapping(second,B,bound_result(service,second,B,))
    assert service.get_mapping_state(ID).canonical_id==A
    assert service.get_mapping_state(second).canonical_id==B
    assert service.list_mapping_records(C)==()
    assert all(service.store.get(key) for key in (A,B,C))
    assert all(not track.provider_identities for track in snapshots)
    with connection(service.store.db_path,transaction=False) as conn:
        assert conn.execute('SELECT COUNT(*) FROM canonical_tracks').fetchone()[0]==3


def test_pure_import_boundaries_without_qt_db_network(tmp_path):
    code='''
import importlib.abc,sys
sys.path.insert(0,sys.argv[1])
class Blocked(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in {'PyQt6','sqlite3','requests','audio','ui','services','integrations','yt_dlp','ytmusicapi'} or name=='core.canonical_store':raise AssertionError(name)
sys.meta_path.insert(0,Blocked())
from core.mapping_policy import MappingAction,MappingDecision,MappingReason
assert MappingDecision(MappingAction.AUTO_MAP,MappingReason.CLEAN_MATCH,True).auto_allowed
'''
    completed=subprocess.run([sys.executable,'-c',code,str(ROOT)],cwd=tmp_path,capture_output=True,text=True,timeout=20)
    assert completed.returncode==0,completed.stderr


def test_attach_failure_does_not_publish_provenance(service):
    before=snapshot(service)
    with connection(service.store.db_path) as conn:
        conn.execute("CREATE TRIGGER deny_attach BEFORE INSERT ON provider_identities BEGIN SELECT RAISE(ABORT,'attach denied'); END")
    with pytest.raises(sqlite3.IntegrityError,match='attach denied'):
        service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    assert snapshot(service)==before


def test_service_import_and_sqlite_operation_without_qt_or_network(tmp_path):
    code='''
import importlib.abc,sys
sys.path.insert(0,sys.argv[1])
class Blocked(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in {'PyQt6','requests','audio','ui','services','integrations','yt_dlp','ytmusicapi'}:raise AssertionError(name)
sys.meta_path.insert(0,Blocked())
from core.canonical_store import CanonicalTrackStore
from core.canonical_tracks import CanonicalTrack,ProviderIdentity,Provider
from core.mapping_service import CanonicalMappingService
key='00000000-0000-4000-8000-000000000001'
store=CanonicalTrackStore(sys.argv[2]);store.create(CanonicalTrack(key,'Song'))
service=CanonicalMappingService(store);source=ProviderIdentity(Provider.LOCAL,'opaque')
service.confirm_mapping(source,key)
assert service.get_mapping_state(source).canonical_id==key
'''
    completed=subprocess.run([sys.executable,'-c',code,str(ROOT),str(tmp_path/'child.sqlite')],cwd=tmp_path,capture_output=True,text=True,timeout=20)
    assert completed.returncode==0,completed.stderr


@pytest.mark.parametrize('provider',list(Provider))
def test_provider_independent_persistence(service,provider):
    identity=ProviderIdentity(provider,'same-opaque-key')
    assert service.apply_auto_mapping(identity,A,bound_result(service,identity,A,)).action==MappingAction.AUTO_MAP
    assert service.get_mapping_state(identity).origin==MappingOrigin.AUTO
    assert service.apply_auto_mapping(identity,B,bound_result(service,identity,B,'exact')).action==MappingAction.CONFLICT
    service.reject_mapping(identity,A)
    assert service.apply_auto_mapping(identity,A,bound_result(service,identity,A,)).action==MappingAction.REJECT
    assert service.confirm_mapping(identity,A).origin==MappingOrigin.USER


def test_additive_schema_canonical_delete_cascades_without_partial_rows(service):
    service.apply_auto_mapping(ID,A,bound_result(service,ID,A,))
    service.reject_mapping(ProviderIdentity(Provider.LOCAL,'other'),A)
    with connection(service.store.db_path) as conn:conn.execute('DELETE FROM canonical_tracks WHERE canonical_id=?',(A,))
    with connection(service.store.db_path,transaction=False) as conn:
        for table in ['provider_identities','canonical_mapping_metadata','canonical_mapping_rejections']:
            assert conn.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==0
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
