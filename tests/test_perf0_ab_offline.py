"""Only fake measurements and dummy process lifecycle: never product A/B."""
import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from perf import offline_ab as ab


class Fake:
    def __init__(self, fail_preflight=None, fail_arm=None, delta=0):
        self.signals=ab.Signals();self.preflights=0;self.arms=[];self.prepares=0
        self.fail_preflight=fail_preflight;self.fail_arm=fail_arm;self.delta=delta
        self.changed={};self.env={'class':'Wayland/ISOLATED/fake'};self.comparisons=0
        self.api=ab.harness()

    def identity(self,size):
        value=dict(source='source',contract=ab.CONTRACT,instrumentation='instrumentation',
                   manifest='manifest-'+str(size),dataset=size,environment='static-env',
                   procedure='procedure',launcher='launcher',rule=ab.RULE)
        value.update(self.changed);return value

    def dry_run(self,*args):return self.identity(args[-1])
    def guard(self,identity):pass
    def final_guard(self,identity):pass
    def environment(self,batch):return batch['_environment']

    def preflight(self,directory,size):
        self.preflights+=1;directory.mkdir(parents=True,exist_ok=True)
        fail=self.preflights==self.fail_preflight
        batch={'prebatch_busy_pct_machine':5.4 if fail else 1,'_environment':copy.deepcopy(self.env)}
        ab.write(directory/'environment.json',batch)
        return batch,['HOST_PREFLIGHT'] if fail else []

    def prepare(self,directory,profile,size,batch):
        self.prepares+=1;profile.mkdir(parents=True);(profile/'indexed').write_text('fake')

    def arm(self,directory,profile,size,ledger):
        self.arms.append((str(directory),ledger))
        directory.mkdir(parents=True,exist_ok=True)
        # Deliberately distinct prime timings to prove exclusion from aggregates.
        prime=directory.name.startswith('prime-')
        value=9999 if prime else 100+(self.delta if ledger else 0)
        marks=dict(T0=1000000,T3=1000000+int(value*1e6),T4=1000000+int(value*1e6))
        receipt=dict(pid=123,starttime=99,outcome='ACKNOWLEDGED')
        terminal=dict(accounting_complete=True,final_capture_complete=True,clean_observed_exit=True,
                      returncode=0,cleanup_actions=[],errors=[],worker_receipt=receipt,pid=123)
        result=dict(ledger=ledger,tti_ms=float(value),milestones_ns=marks,terminal=terminal,
                    diagnostic_only=True,resource_certification=False)
        group=dict(release_ns=marks['T0'],worker_pid=123,worker_starttime=99,wait_returncode=0,
                   drained=True,cleanup={'success':True},errors=[ab.EXPECTED_CONTROL_ERROR],
                   spawn_accounting={'complete':True},spawn_events=[])
        ab.write(directory/'probe.json',dict(milestones_ns={k:v for k,v in marks.items() if k!='T0'},
                status='DONE',errors=[],indexed_count=size,gui_platform='wayland'))
        ab.write(directory/'receipt.json',receipt);ab.write(directory/'cgroup.json',group)
        ab.write(directory/'timing-control-scope.json',dict(diagnostic_only=True,resource_certification=False,drained=True))
        if ledger:(directory/'spawn-ledger.jsonl').write_text('')
        if self.fail_arm and self.fail_arm(directory,ledger):raise RuntimeError('fake arm failure')
        return result

    def compare(self,rows):
        self.comparisons+=1;return self.api.compare_pairs(rows)


@pytest.fixture(autouse=True)
def isolated(tmp_path,monkeypatch):
    monkeypatch.setattr(ab,'LOCK',tmp_path/'benchmark.lock')


def stopped(tmp_path,count):
    # initial preflight + count pairs + first failing pair
    backend=Fake(fail_preflight=count+2)
    series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    return series,backend


def test_plan_without_workload(tmp_path,monkeypatch,capsys):
    backend=Fake();monkeypatch.setattr(ab,'ExistingHarness',lambda:backend)
    assert ab.main(['plan','--results',str(tmp_path/'new')])==0
    assert backend.arms==[] and backend.preflights==0
    assert '"completed": 0' in capsys.readouterr().out


def test_dry_run_without_startup_or_preflight(tmp_path,monkeypatch):
    backend=Fake();monkeypatch.setattr(ab,'ExistingHarness',lambda:backend)
    assert ab.main(['dry-run','--results',str(tmp_path/'new')])==0
    assert not backend.arms and not backend.preflights


def test_fresh_start_pair_zero_full_checkpoint_and_exclude_primes(tmp_path):
    series,backend=stopped(tmp_path,1)
    plan,refs,rows,lag=series.load()
    assert refs[0]['pair_id']==0 and len(rows)==1 and not lag
    assert rows[0]['off']['tti_ms']==100
    assert rows[0]['on']['tti_ms']==100
    assert backend.comparisons==0
    assert [x[1] for x in backend.arms]==[False,True,False,True]
    assert len(list(series.directory.glob('attempts/*/prime-*/timing.json')))==2


def test_fresh_preflight_failure_zero_pairs_no_retry(tmp_path):
    backend=Fake(fail_preflight=1);series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    assert not backend.arms and backend.preflights==1 and backend.prepares==0
    assert series.load()[1]==[]
    assert len(list(series.directory.glob('attempts/*')))==1


def test_preflight_after_prepare_stops_before_pair_zero(tmp_path):
    series,backend=stopped(tmp_path,0)
    assert len(backend.arms)==2 and len(series.load()[2])==0
    assert backend.preflights==2


def test_stop_after_12_and_resume_preserves_pairs_and_alternation(tmp_path):
    series,first=stopped(tmp_path,12)
    original={str(p):ab.digest(p) for p in series.directory.glob('attempts/*/pairs/*/commit.json')}
    second=Fake();series.backend=second
    assert series.execute(resume=True)==0
    plan,refs,rows,lag=series.load()
    assert len(rows)==30 and not lag
    assert {str(p):ab.digest(p) for p in map(Path,original)}==original
    assert len({ref['pair_id'] for ref in refs})==30
    assert [x[1] for x in second.arms[2:6]]==[False,True,True,False]
    assert len(second.arms)==2+18*2
    stats=ab.read(series.directory/'aggregate/comparison.json')
    assert stats['verdict']=='PASS' and stats['comparison']['off']['median_ms']==100


@pytest.mark.parametrize('field,value',[('source','changed'),('contract','changed'),('manifest','changed'),
    ('environment','changed'),('instrumentation','changed'),('procedure','changed'),('launcher','changed'),('rule',{})])
def test_resume_refuses_identity_changes_before_work(tmp_path,field,value):
    series,_=stopped(tmp_path,1);backend=Fake();backend.changed[field]=value;series.backend=backend
    with pytest.raises(ab.Refused):series.execute(resume=True)
    assert not backend.arms and not backend.preflights
    assert len(series.load()[2])==1


def test_resume_environment_stratum_checked_after_fresh_preflight_before_prepare(tmp_path):
    series,_=stopped(tmp_path,1);backend=Fake();backend.env={'class':'different'};series.backend=backend
    assert series.execute(resume=True)==2
    assert backend.preflights==1 and not backend.arms and not backend.prepares
    assert len(series.load()[2])==1


def test_off_success_on_failure_retained_and_whole_pair_repeated(tmp_path):
    def fail(directory,ledger):return directory.name=='on' and directory.parent.name=='00'
    backend=Fake(fail_arm=fail);series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    assert series.load()[2]==[]
    assert len(list(series.directory.glob('attempts/*/pairs/00/off/timing.json')))==1
    assert len(list(series.directory.glob('attempts/*/pairs/00/on/arm-status.json')))==1
    second=Fake(fail_preflight=3);series.backend=second
    assert series.execute(resume=True)==2
    assert len(series.load()[2])==1
    assert [x[1] for x in second.arms[2:]]==[False,True]


def test_interrupted_pair_not_aggregated(tmp_path):
    def interrupt(directory,ledger):
        if directory.name=='on' and directory.parent.name=='00':raise ab.Interrupted(signal.SIGINT)
    series=ab.Series(tmp_path/'results',1000,Fake(fail_arm=interrupt))
    assert series.execute()==130
    assert not series.load()[2]
    assert not list(series.directory.glob('attempts/*/pairs/*/commit.json'))


def test_duplicate_pair_id_refused(tmp_path):
    series,_=stopped(tmp_path,1)
    attempt=next(series.directory.glob('attempts/*'))
    shutil=__import__('shutil');shutil.copytree(attempt/'pairs/00',attempt/'pairs/duplicate')
    with pytest.raises(ab.Refused,match='DUPLICATE'):series.load()


@pytest.mark.parametrize('kind',['checkpoint','arm','commit','plan','statistics'])
def test_malformed_evidence_refuses_resume(tmp_path,kind):
    series,_=stopped(tmp_path,1)
    if kind=='checkpoint':path=series.directory/'checkpoint.json'
    elif kind=='arm':path=next(series.directory.glob('attempts/*/pairs/00/off/probe.json'))
    elif kind=='commit':path=next(series.directory.glob('attempts/*/pairs/00/commit.json'))
    elif kind=='plan':path=series.directory/'plan.json'
    else:
        path=series.directory/'aggregate/comparison.json';path.parent.mkdir()
    path.write_text('{broken')
    with pytest.raises(ab.Refused):series.execute(resume=True)


def test_checkpoint_lag_recovers_sealed_pair_without_repeating(tmp_path):
    series,_=stopped(tmp_path,2)
    cp=ab.read(series.directory/'checkpoint.json');cp['pairs']=cp['pairs'][:1];cp['n']=1
    ab.write(series.directory/'checkpoint.json',cp)
    second=Fake(fail_preflight=2);series.backend=second
    assert series.execute(resume=True)==2
    assert ab.read(series.directory/'checkpoint.json')['n']==2
    assert len(second.arms)==2  # only primes, first counted preflight failed


def test_ds50000_sequential_gate_and_fail_rejection(tmp_path):
    backend=Fake();large=ab.Series(tmp_path/'results',50000,backend)
    with pytest.raises(ab.Refused,match='DS1000'):large.execute()
    assert not backend.arms
    small=ab.Series(tmp_path/'results',1000,Fake(delta=10))
    assert small.execute()==2
    assert ab.read(small.directory/'aggregate/comparison.json')['verdict']=='FAIL'
    with pytest.raises(ab.Refused,match='DS1000_NOT_PASS'):large.execute()
    assert not backend.arms


def test_ds50000_eligible_only_separate_explicit_command(tmp_path):
    backend=Fake();small=ab.Series(tmp_path/'results',1000,backend)
    assert small.execute()==0
    assert not (small.root/'DS-50000').exists()
    second=Fake(fail_preflight=1);large=ab.Series(small.root,50000,second)
    assert large.execute()==2  # allowed, but large initial host gate stops
    assert second.preflights==1


def test_source_change_during_measurement_invalidates_series(tmp_path):
    series,_=stopped(tmp_path,1)
    backend=Fake()
    def guard(identity):raise ab.Refused('SOURCE_CHANGED_DURING_ATTEMPT')
    backend.final_guard=guard;series.backend=backend
    assert series.execute(resume=True)==2
    with pytest.raises(ab.Refused,match='INVALIDATED'):series.load()


def test_two_processes_cannot_acquire_benchmark_lock(tmp_path):
    path=tmp_path/'lock'
    with ab.benchmark_lock(path):
        code=f"from perf.offline_ab import benchmark_lock; from pathlib import Path\nwith benchmark_lock(Path({str(path)!r})): pass"
        result=subprocess.run([sys.executable,'-c',code],cwd=ab.ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and 'BENCHMARK_LOCK_BUSY' in result.stderr


def test_no_git_network_or_codex_dependency_and_source_fingerprint_unchanged(tmp_path,monkeypatch):
    before=ab.source_snapshot()
    def forbidden(*args,**kwargs):raise AssertionError('external process/network forbidden')
    monkeypatch.setattr(subprocess,'Popen',forbidden)
    monkeypatch.setattr(__import__('socket'),'socket',forbidden)
    backend=Fake(fail_preflight=2);series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    assert ab.source_snapshot()==before
    assert ab.git_head_without_git()


def test_real_identity_needs_no_git_network_or_external_command(monkeypatch):
    def forbidden(*args,**kwargs):raise AssertionError('external command/network forbidden')
    monkeypatch.setattr(subprocess,'Popen',forbidden)
    monkeypatch.setattr(__import__('socket'),'socket',forbidden)
    backend=ab.ExistingHarness();identity=backend.identity(1000)
    assert identity['contract']==ab.CONTRACT
    assert identity['source']==ab.source_snapshot()['sha256']
    assert backend.cached_provenance['dirty'] is True


@pytest.mark.parametrize('number',[signal.SIGINT,signal.SIGTERM])
def test_real_signal_cleanup_only_dummy_worker(tmp_path,number):
    # Original gate/cgroup launch with a harmless Python child, never LitePlayer.
    output=tmp_path/'proof.json'
    code=f'''
import json,os,signal,subprocess,sys
from pathlib import Path
from perf.offline_ab import ExistingHarness,Interrupted
backend=ExistingHarness()
worker=None
group=None
try:
    with backend.signals.installed(),backend.owned_work(Path({str(tmp_path/'owned')!r})):
        group=backend.api.WorkloadCgroup()
        worker=group.launch([sys.executable,'-u','-c',"import sys; print('READY',flush=True); sys.stdin.buffer.read(1)"],
            env=os.environ.copy(),cwd=Path.cwd(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.PIPE)
        assert worker.stdout.readline()==b'READY\\n'
        os.kill(os.getpid(),{int(number)})
except Interrupted as exc:
    Path({str(output)!r}).write_text(json.dumps(dict(pid=worker.pid,code=worker.returncode,path=str(group.path))))
    raise SystemExit(128+exc.number)
'''
    result=subprocess.run([sys.executable,'-c',code],cwd=ab.ROOT,capture_output=True,text=True,timeout=20)
    assert result.returncode==128+number,result.stderr
    row=json.loads(output.read_text())
    assert row['code'] is not None
    assert not Path(f'/proc/{row["pid"]}').exists()
    assert not Path(row['path']).exists()
    assert (tmp_path/'owned/offline-cleanup.json').exists()


def test_original_source_fingerprint_definition_is_preserved(monkeypatch):
    from perf import evidence
    monkeypatch.setattr(evidence,'command',lambda *args,**kwargs:{'stdout':'no-git-test'})
    assert ab.source_snapshot()['sha256']==evidence.provenance()['source_sha256']


def test_frozen_preflight_failure_writes_invalid_without_git(monkeypatch,tmp_path):
    backend=ab.ExistingHarness();backend.identity(1000)
    monkeypatch.setattr(backend.api.runner,'capture',lambda **kwargs:dict(
        prebatch_busy_pct_machine=5.403,collector_self_check={'complete':True}))
    def forbidden(*args,**kwargs):raise AssertionError('Git/network/external command forbidden')
    monkeypatch.setattr(subprocess,'Popen',forbidden)
    batch,problems=backend.preflight(tmp_path/'preflight',1000)
    assert batch['prebatch_busy_pct_machine']==5.403 and problems
    row=ab.read(next((tmp_path/'preflight/liteplayer/preflight').glob('*.json')))
    assert row['validity']=='INVALID'
    assert row['provenance']['source_sha256']==backend.cached_provenance['source_sha256']


def test_status_of_not_started_series(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(ab,'ExistingHarness',Fake)
    assert ab.main(['status','--results',str(tmp_path/'new')])==0
    assert 'NOT STARTED' in capsys.readouterr().out


def test_frozen_comparison_is_the_original_estimator():
    backend=Fake()
    rows=[dict(off={'tti_ms':100+i},on={'tti_ms':101+i}) for i in range(30)]
    assert backend.compare(rows)==ab.harness().compare_pairs(rows)
    assert ab.RULE['resamples']==10000 and ab.RULE['seed']==1701 and ab.RULE['pairs']==30


def test_no_early_stop_on_bad_interim_median(tmp_path):
    backend=Fake(delta=20);series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    assert len(series.load()[2])==30
    assert len(backend.arms)==62


def test_status_during_active_attempt_can_read_completed_pairs(tmp_path,monkeypatch,capsys):
    series,backend=stopped(tmp_path,1)
    status=next(series.directory.glob('attempts/*/status.json'));row=ab.read(status);row['state']='RUNNING';ab.write(status,row)
    monkeypatch.setattr(ab,'ExistingHarness',lambda:backend)
    assert ab.main(['status','--results',str(series.root)])==0
    assert '"completed": 1' in capsys.readouterr().out
    with pytest.raises(ab.Refused,match='UNCLEAN_ATTEMPT'):series.execute(resume=True)


def test_signal_during_launch_handoff_cannot_orphan_dummy_worker(tmp_path):
    output=tmp_path/'handoff.json'
    code=f'''
import json,os,signal,subprocess,sys
from pathlib import Path
from perf.offline_ab import ExistingHarness,Interrupted
backend=ExistingHarness()
base=backend.api.WorkloadCgroup
class Trigger(base):
    def launch(self,*args,**kwargs):
        child=super().launch(*args,**kwargs)
        os.kill(os.getpid(),signal.SIGINT)
        return child
backend.api.WorkloadCgroup=Trigger
group=None
try:
    with backend.signals.installed(),backend.owned_work(Path({str(tmp_path/'owned')!r})):
        group=backend.api.WorkloadCgroup()
        group.launch([sys.executable,'-c',"import sys; sys.stdin.buffer.read(1)"],
            env=os.environ.copy(),cwd=Path.cwd(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.PIPE)
except Interrupted:
    child=group.offline_process
    Path({str(output)!r}).write_text(json.dumps(dict(pid=child.pid,code=child.returncode,path=str(group.path))))
    raise SystemExit(130)
'''
    result=subprocess.run([sys.executable,'-c',code],cwd=ab.ROOT,capture_output=True,text=True,timeout=20)
    assert result.returncode==130,result.stderr
    row=json.loads(output.read_text())
    assert row['code'] is not None and not Path(f'/proc/{row["pid"]}').exists()
    assert not Path(row['path']).exists()


def test_checkpoint_complete_statistics_recover_without_remeasurement(tmp_path):
    backend=Fake();series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==0
    (series.directory/'aggregate/comparison.json').unlink()
    (series.directory/'aggregate/pairs.csv').unlink()
    next_backend=Fake();series.backend=next_backend
    assert series.execute(resume=True)==0
    assert next_backend.arms==[] and next_backend.preflights==0
    assert ab.read(series.directory/'aggregate/comparison.json')['n']==30


def test_corrupt_csv_refuses_qualification(tmp_path):
    series=ab.Series(tmp_path/'results',1000,Fake())
    assert series.execute()==0
    (series.directory/'aggregate/pairs.csv').write_text('tampered')
    with pytest.raises(ab.Refused,match='CSV'):series.load()


def test_pair_raw_preflight_corruption_cannot_pass(tmp_path):
    series,_=stopped(tmp_path,1)
    path=next(series.directory.glob('attempts/*/pairs/00/preflight/environment.json'))
    value=ab.read(path);value['prebatch_busy_pct_machine']=6;ab.write(path,value)
    with pytest.raises(ab.Refused):series.load()


def test_missing_plan_cannot_reset_or_overwrite_prior_pairs(tmp_path,monkeypatch):
    series,_=stopped(tmp_path,1)
    (series.directory/'plan.json').unlink()
    backend=Fake();series.backend=backend
    with pytest.raises(ab.Refused,match='WITHOUT_PLAN'):series.execute()
    assert backend.preflights==0 and not backend.arms
    monkeypatch.setattr(ab,'ExistingHarness',lambda:backend)
    assert ab.main(['status','--results',str(series.root)])==2
    assert len(list(series.directory.glob('attempts/*/pairs/00/commit.json')))==1


def test_unknown_attempt_status_refused(tmp_path):
    series,_=stopped(tmp_path,1)
    path=next(series.directory.glob('attempts/*/status.json'));row=ab.read(path);row['state']='garbage';ab.write(path,row)
    with pytest.raises(ab.Refused,match='STATUS'):series.execute(resume=True)


def test_attempt_closure_must_match_status(tmp_path):
    series,_=stopped(tmp_path,1)
    path=next(series.directory.glob('attempts/*/status.json'));row=ab.read(path);row['state']='COMPLETE';ab.write(path,row)
    with pytest.raises(ab.Refused,match='CLOSURE'):series.execute(resume=True)


def test_corrupt_incomplete_arm_also_refuses_resume(tmp_path):
    backend=Fake(fail_arm=lambda directory,ledger:directory.name=='on' and directory.parent.name=='00')
    series=ab.Series(tmp_path/'results',1000,backend)
    assert series.execute()==2
    next(series.directory.glob('attempts/*/pairs/00/on/probe.json')).write_text('{corrupt')
    series.backend=Fake()
    with pytest.raises(ab.Refused,match='MALFORMED'):series.execute(resume=True)
