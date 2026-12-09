"""Offline orchestration around the frozen FIX1 A/B API; no measurement modes.

Run preparation and verification outside measured windows. A sealed full pair is
committed before its checkpoint; a lagging checkpoint can be recovered on explicit
resume. Failed/single/interrupted arms never have a pair commit.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
import datetime as dt
import fcntl
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import platform
import signal
import shlex
import socket
import stat
import sys
import tempfile
import time
import uuid
import shutil

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = 'a00dedcf736ead0248e623a47e4aa5699391a20c32a934a9e8e7ac20e558a324'
RULE = dict(pairs=30, resamples=10000, seed=1701, median_limit_pct=5,
            interval_pct=[-5, 5], cv_limit_pct=20,
            estimator='existing ratio of medians, joint paired-index resampling',
            order='even OFF/ON; odd ON/OFF', candidate='lazy-controlled',
            mode='ISOLATED', cache='WARM_OS', diagnostic_only=True,
            resource_certification=False)
DEFAULT_RESULTS = ROOT/'perf/results/perf0-ab-offline/lazy-v1'
LOCK = ROOT/'perf/work/benchmark.lock'
EXPECTED_CONTROL_ERROR = 'STOP-7: final live cgroup/proc cross-check unavailable'


class Refused(Exception):
    pass


class Interrupted(BaseException):
    def __init__(self, number):
        self.number = number
        super().__init__(signal.Signals(number).name)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode()


def value_hash(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def read(path):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    def constant(value):
        raise ValueError('non-finite JSON')
    try:
        return json.loads(Path(path).read_text(), object_pairs_hook=object_pairs,
                          parse_constant=constant)
    except (OSError, ValueError) as exc:
        raise Refused(f'MALFORMED_EVIDENCE: {path}: {exc}') from exc


def write_bytes(path, data, *, immutable=False):
    """Atomic durable metadata, used only outside the measured arm."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if immutable and path.exists():
        raise Refused(f'IMMUTABLE_RECORD_EXISTS: {path}')
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if immutable:
            os.link(temporary, path)  # atomic create-if-absent
            temporary.unlink()
        else:
            temporary.replace(path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def write(path, value, *, immutable=False):
    write_bytes(path,encoded(value)+b'\n',immutable=immutable)


def artifacts(directory, *, durable=False):
    result={}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():raise Refused('SYMLINKED_EVIDENCE')
        if path.is_file() and path!=directory/'commit.json':
            if durable:
                with path.open('rb') as stream:os.fsync(stream.fileno())
            result[str(path.relative_to(directory))]=digest(path)
    if durable:
        for path in [directory]+[p for p in directory.rglob('*') if p.is_dir()]:
            fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
    return result


def csv_bytes(rows, refs):
    stream=io.StringIO(newline='');writer=csv.writer(stream)
    writer.writerow(['pair_id','attempt_id','off_ms','on_ms'])
    writer.writerows([i,refs[i]['attempt_id'],r['off']['tti_ms'],r['on']['tti_ms']] for i,r in enumerate(rows))
    return stream.getvalue().encode()


def seal(path, payload):
    write(path, dict(payload=payload, sha256=value_hash(payload)), immutable=True)


def unseal(path):
    row = read(path)
    if not isinstance(row, dict) or set(row) != {'payload', 'sha256'} or value_hash(row['payload']) != row['sha256']:
        raise Refused(f'EVIDENCE_DIGEST_MISMATCH: {path}')
    return row['payload']


@contextmanager
def benchmark_lock(path=None):
    path = Path(path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused('BENCHMARK_LOCK_BUSY') from exc
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def source_files():
    """Same relevant paths/bytes as perf.evidence.provenance, without Git.

    Pruning target before traversal is equivalent to that function's filter.
    No measurement source is exempted, including this launcher and old .py
    evidence snapshots selected by the existing provenance definition.
    """
    result = []
    for name in ('main.py','audio','core','integrations','services','ui','utils','native','perf','scripts/perf'):
        base = ROOT/name
        if base.is_file():
            result.append(base)
            continue
        for parent, directories, files in os.walk(base):
            directories[:] = [d for d in directories if d != 'target']
            for name in files:
                p = Path(parent)/name
                if p.suffix in ('.py','.rs','.toml','.lock'):
                    result.append(p)
    return sorted(result)


def source_snapshot():
    files = {str(p.relative_to(ROOT)):digest(p) for p in source_files()}
    h = hashlib.sha256()
    for name, sha in files.items():
        h.update(name.encode()); h.update(bytes.fromhex(sha))
    return dict(sha256=h.hexdigest(), files=files)


def git_head_without_git():
    """Optional descriptive commit; no executable, index refresh or status."""
    try:
        directory = ROOT/'.git'
        if directory.is_file():
            directory = (ROOT/directory.read_text().strip().split('gitdir: ',1)[1]).resolve()
        head = (directory/'HEAD').read_text().strip()
        if not head.startswith('ref: '):
            return head
        ref = head[5:]
        common = directory
        if (directory/'commondir').exists():
            common = (directory/(directory/'commondir').read_text().strip()).resolve()
        for base in (directory,common):
            if (base/ref).exists(): return (base/ref).read_text().strip()
            if (base/'packed-refs').exists():
                for line in (base/'packed-refs').read_text().splitlines():
                    if line.endswith(' '+ref): return line.split()[0]
    except (OSError, ValueError, IndexError):
        pass
    return 'unavailable; source content digest is authoritative'


def harness():
    spec = importlib.util.spec_from_file_location('offline_frozen_fix1', ROOT/'scripts/perf/validate_startup_child_fix1.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Signals:
    """Defer interruption only across launch ownership handoff and cleanup."""
    def __init__(self):
        self.pending = None; self.depth = 0; self.cleaning = False

    def check(self):
        if self.pending and not self.depth and not self.cleaning:
            raise Interrupted(self.pending)

    def handle(self, number, frame):
        self.pending = self.pending or number
        self.check()

    @contextmanager
    def deferred(self):
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1
            self.check()

    @contextmanager
    def installed(self):
        previous = {s:signal.signal(s,self.handle) for s in (signal.SIGINT,signal.SIGTERM)}
        try: yield self
        finally:
            for s,handler in previous.items():signal.signal(s,handler)


class ExistingHarness:
    def __init__(self):
        self.api = harness()
        self.signals = Signals()
        self.cached_provenance = None
        self._source = None

    def identity(self, size):
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR, qVersion
        from perf.spawn import source_contract
        snap = source_snapshot()
        manifest = ROOT/f'perf/work/datasets/DS-{size}/manifest.json'
        native = self.api.NATIVE/'liteplayer_native.abi3.so'
        cpu_fields={}
        for line in Path('/proc/cpuinfo').read_text().split('\n\n',1)[0].splitlines():
            key,separator,value=line.partition(':')
            if separator and key.strip() in ('vendor_id','cpu family','model','model name','stepping','microcode','flags'):
                cpu_fields[key.strip()]=value.strip()
        self._source = snap
        commit = git_head_without_git()
        self.cached_provenance = dict(app_commit=commit,harness_commit=commit,dirty=True,
            dirty_policy='conservative; no Git status/index operation',source_sha256=snap['sha256'],
            contract_sha256=digest(ROOT/'docs/perf/perf0-benchmark-contract.md'),
            python=sys.version,executable=sys.executable,python_optimization=sys.flags.optimize,
            build_mode='existing source checkout/native artifact; build provenance unverified',harness_uncommitted=True)
        # Frozen preflight consults provenance only on failure. Supply the actual
        # precomputed content identity so its INVALID row needs no Git process.
        self.api.runner.provenance = lambda:dict(self.cached_provenance)
        return dict(source=snap['sha256'],contract=self.cached_provenance['contract_sha256'],
            instrumentation={str(p.relative_to(ROOT)):digest(p) for p in (ROOT/'scripts/perf/spawn_ledger').glob('*.py')},
            procedure=digest(ROOT/'scripts/perf/validate_startup_child_fix1.py'),
            launcher={name:digest(ROOT/name) for name in ('perf/offline_ab.py','scripts/perf/run_perf0_ab_offline.py')},
            dataset=size,manifest=digest(manifest),native=digest(native),dependencies=source_contract(),
            runtime=dict(python=sys.version,executable=sys.executable,prefix=sys.prefix,
                qt=QT_VERSION_STR,qt_runtime=qVersion(),pyqt=PYQT_VERSION_STR,kernel=platform.release(),machine=platform.machine(),
                host=digest('/etc/machine-id'),cpu=value_hash(cpu_fields),cpus=os.cpu_count(),
                physical_pages=os.sysconf('SC_PHYS_PAGES')),
            session={key:os.environ.get(key) for key in ('WAYLAND_DISPLAY','XDG_SESSION_TYPE','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','DISPLAY','QT_QPA_PLATFORM')},
            rule=RULE)

    def guard(self, identity):
        # Fixed known source files and one manifest, never a repository traversal
        # or Git in a counted window. Full inventory is repeated after cleanup.
        if any(not (ROOT/name).is_file() or digest(ROOT/name)!=sha for name,sha in self._source['files'].items()):
            raise Refused('SOURCE_CHANGED_DURING_ATTEMPT')
        if digest(ROOT/f'perf/work/datasets/DS-{identity["dataset"]}/manifest.json') != identity['manifest']:
            raise Refused('DATASET_MANIFEST_CHANGED')
        if digest(ROOT/'docs/perf/perf0-benchmark-contract.md') != identity['contract']:
            raise Refused('CONTRACT_CHANGED')
        if digest(self.api.NATIVE/'liteplayer_native.abi3.so') != identity['native']:
            raise Refused('NATIVE_ARTIFACT_CHANGED')
        from perf.spawn import source_contract
        if source_contract()!=identity['dependencies']:raise Refused('SPAWN_DEPENDENCY_CHANGED')

    def final_guard(self, identity):
        self.guard(identity)
        if source_snapshot()['sha256'] != identity['source']:
            raise Refused('SOURCE_INVENTORY_CHANGED')
        self.api.verify_dataset(identity['dataset'])

    def dry_run(self, destination, size):
        if Path.cwd() != ROOT: raise Refused(f'WRONG_CWD: cd {ROOT}')
        if Path(sys.prefix).resolve() != (ROOT/'.venv').resolve(): raise Refused('USE_PROJECT_VENV')
        if sys.flags.optimize:raise Refused('PYTHON_OPTIMIZATION_MUST_BE_ZERO')
        if os.environ.get('XDG_SESSION_TYPE') != 'wayland': raise Refused('WAYLAND_SESSION_REQUIRED')
        if os.environ.get('QT_QPA_PLATFORM') not in (None,'','wayland','wayland-egl'):raise Refused('QT_PLATFORM_OVERRIDE')
        for key in ('PERF0_SPAWN_LEDGER','PERF0_LEDGER_ROOT','PERF0_LEDGER_SOURCES','PERF0_SPAWN_DIAG_LOG'):
            if os.environ.get(key): raise Refused('CONTAMINATED_OFF_ENVIRONMENT: '+key)
        for name in ('spawn_ledger','diag_spawn'):
            if name in os.environ.get('PYTHONPATH',''): raise Refused('CONTAMINATED_PYTHONPATH')
        runtime = Path(os.environ.get('XDG_RUNTIME_DIR',''))
        display = os.environ.get('WAYLAND_DISPLAY')
        if not runtime.is_absolute() or not display or runtime.stat().st_uid != os.getuid(): raise Refused('INVALID_RUNTIME_DIRECTORY')
        wayland = Path(display) if Path(display).is_absolute() else runtime/display
        if not stat.S_ISSOCK(wayland.stat().st_mode): raise Refused('WAYLAND_SOCKET_UNAVAILABLE')
        address = os.environ.get('DBUS_SESSION_BUS_ADDRESS','')
        if not address.startswith('unix:path='): raise Refused('DBUS_UNIX_SESSION_REQUIRED')
        bus = Path(address[10:].split(',',1)[0])
        if not stat.S_ISSOCK(bus.stat().st_mode): raise Refused('DBUS_SOCKET_UNAVAILABLE')
        self.api.verify_dataset(size)  # all content hashes, outside measurement
        identity = self.identity(size)
        if identity['contract'] != CONTRACT: raise Refused('FROZEN_CONTRACT_MISMATCH')
        sys.path.insert(0,str(self.api.NATIVE))
        import liteplayer_native
        from PyQt6 import QtCore
        if not liteplayer_native.headers_match_runtime():raise Refused('NATIVE_HEADERS_RUNTIME_MISMATCH')
        for name in ('vlc','mutagen','numpy'):
            if importlib.util.find_spec(name) is None:raise Refused('MISSING_DEPENDENCY: '+name)
        from perf.cgroup import parent_group, REQUIRED
        parent = parent_group()
        if not REQUIRED <= set((parent/'cgroup.controllers').read_text().split()):raise Refused('CGROUP_CONTROLLERS_UNAVAILABLE')
        if not os.access(parent,os.W_OK):raise Refused('CGROUP_NOT_DELEGATED')
        ancestor = Path(destination)
        while not ancestor.exists(): ancestor=ancestor.parent
        with tempfile.TemporaryFile(dir=ancestor) as stream:stream.write(b'permission probe')
        return identity

    def preflight(self, directory, size):
        return self.api.runner.preflight(self.api.args_for(directory,size))

    @staticmethod
    def environment(batch):
        result={key:batch.get(key) for key in ('python','executable','os_release','kernel','machine','packages','session')}
        result['native_sha256']=batch.get('native',{}).get('sha256')
        result['native_build']=batch.get('native',{}).get('build_fingerprint')
        result['display']=batch.get('probes',{}).get('display',{}).get('stdout')
        result['power']={key:batch.get('probes',{}).get(key,{}).get('stdout') for key in ('power_profile','tuned_profile','power_profile_dbus')}
        return result

    @contextmanager
    def owned_work(self, directory):
        """Ownership registry only; original launch/accounting/finish are called."""
        api=self.api; controller=self.signals; owned=[]
        original=api.WorkloadCgroup; runner_original=api.runner.WorkloadCgroup
        class Tracked(original):
            def __init__(self,*args,**kwargs):
                owned.append(self);self.offline_process=None
                with controller.deferred():super().__init__(*args,**kwargs)
            def launch(self,*args,**kwargs):
                with controller.deferred():
                    self.offline_process=super().launch(*args,**kwargs)
                return self.offline_process
            def finish(self,*args,**kwargs):
                with controller.deferred():return super().finish(*args,**kwargs)
        api.WorkloadCgroup=Tracked;api.runner.WorkloadCgroup=Tracked
        try:
            yield
        finally:
            controller.cleaning=True
            cleanup=[]
            try:
                for group in owned:
                    process=group.offline_process
                    if process is not None:
                        actions=api.runner.terminate(process)
                        if actions:cleanup.append(dict(pid=process.pid,actions=actions))
                    if getattr(group,'path',None) is not None and group.path.exists():
                        # Preserve the original failure record before a safety
                        # cleanup. It can never turn this arm/pair into PASS.
                        write(Path(directory)/'before-safety-cleanup.json',group.record)
                        original.finish(group,process,Path(directory)/'safety-cgroup.json')
                        cleanup.append(dict(cgroup=str(group.path),record=group.record['cleanup']))
                write(Path(directory)/'offline-cleanup.json',dict(actions=cleanup))
            finally:
                api.WorkloadCgroup=original;api.runner.WorkloadCgroup=runner_original
                controller.cleaning=False
            controller.check()

    def prepare(self, directory, profile, size, batch):
        with self.owned_work(directory):
            row=self.api.runner.execute(self.api.args_for(directory,size),'prepare',size,
                ROOT/f'perf/work/datasets/DS-{size}/manifest.json',profile,batch,self.cached_provenance,warmup=True)
        if row['validity']=='INVALID':raise Refused('PREPARE_INVALID: '+str(row['invalid_reason']))

    def arm(self, directory, profile, size, ledger):
        with self.owned_work(directory):
            return self.api.timing_control(directory,profile,size,ledger)

    def compare(self, rows):return self.api.compare_pairs(rows)


def validate_arm(directory, size, ledger):
    """Validate stored frozen-API output, not merely a checkpoint success flag."""
    directory=Path(directory)
    timing=read(directory/'timing.json');probe=read(directory/'probe.json')
    group=read(directory/'cgroup.json');receipt=read(directory/'receipt.json')
    scope=read(directory/'timing-control-scope.json');t=timing['terminal']
    value=timing['tti_ms'];marks=timing['milestones_ns']
    ok=(type(value) in (int,float) and math.isfinite(value) and value>0
        and timing['ledger'] is ledger and timing['diagnostic_only'] is True and timing['resource_certification'] is False
        and marks['T0']==group['release_ns'] and marks['T3']>=marks['T0'] and marks['T4']>=marks['T3']
        and value==(marks['T3']-marks['T0'])/1e6
        and all(marks[k]==probe['milestones_ns'][k] for k in ('T3','T4'))
        and probe['status']=='DONE' and not probe['errors'] and probe['indexed_count']==size
        and probe['gui_platform'].startswith('wayland')
        and t['accounting_complete'] is True and t['final_capture_complete'] is True
        and t['clean_observed_exit'] is True and t['returncode']==0 and not t['cleanup_actions'] and not t['errors']
        and receipt==t['worker_receipt'] and receipt['outcome']=='ACKNOWLEDGED'
        and receipt['pid']==t['pid']==group['worker_pid']
        and receipt['starttime']==group['worker_starttime']
        and group['wait_returncode']==0 and group['drained'] is True and group['cleanup']['success'] is True
        and group['errors']==[EXPECTED_CONTROL_ERROR]
        and scope['diagnostic_only'] is True and scope['resource_certification'] is False and scope['drained'] is True)
    if not ok:raise Refused(f'ARM_EVIDENCE_INVALID: {directory}')
    ledger_path=directory/'spawn-ledger.jsonl'
    if ledger:
        from perf.spawn import read_events
        if not group['spawn_accounting']['complete'] or read_events(ledger_path)!=group['spawn_events']:
            raise Refused('SPAWN_LEDGER_INVALID')
    elif ledger_path.exists():raise Refused('OFF_LEDGER_PRESENT')
    return timing


def environment_compatible(old, current):
    if old!=current:raise Refused('ENVIRONMENT_STRATUM_MISMATCH')


def identity_compatible(old, current):
    for key in old.keys() | current.keys():
        if old.get(key)!=current.get(key):raise Refused(key.upper()+'_IDENTITY_MISMATCH')


def safe_child(base, name):
    path=(Path(base)/name).resolve()
    if not path.is_relative_to(Path(base).resolve()):raise Refused('EVIDENCE_PATH_ESCAPE')
    return path


def order(index):return ['off','on'] if index%2==0 else ['on','off']


def verdict(result):
    if max(result['off']['cv_pct'],result['on']['cv_pct'])>20:return 'INCONCLUSIVE'
    if abs(result['delta_pct'])>5:return 'FAIL'
    return 'PASS' if result['passed'] else 'INCONCLUSIVE'


class Series:
    def __init__(self, root, size, backend):
        self.root=Path(root).resolve();self.size=size;self.directory=self.root/f'DS-{size}';self.backend=backend

    def load(self, *, recover=False, allow_running=False, check_statistics=True):
        try:
            return self._load(recover=recover,allow_running=allow_running,check_statistics=check_statistics)
        except (ValueError,KeyError,TypeError,AttributeError,IndexError) as exc:
            raise Refused('MALFORMED_SERIES: '+str(exc)) from exc

    def _load(self, *, recover=False, allow_running=False, check_statistics=True):
        plan=unseal(self.directory/'plan.json')
        if plan['identity']['rule']!=RULE or plan['identity']['dataset']!=self.size:raise Refused('PLAN_SCHEMA_OR_RULE_MISMATCH')
        refs=[];rows=[];records={}
        for attempt in sorted((self.directory/'attempts').glob('*')):
            if attempt.is_symlink():raise Refused('SYMLINKED_ATTEMPT')
            header=unseal(attempt/'attempt.json');status=read(attempt/'status.json')
            if header['identity']!=plan['identity'] or header['id']!=attempt.name:raise Refused('ATTEMPT_IDENTITY_MISMATCH')
            if status['state'] not in ('RUNNING','STOP','COMPLETE'):raise Refused('MALFORMED_ATTEMPT_STATUS')
            if status['state']=='RUNNING' and not allow_running:raise Refused('UNCLEAN_ATTEMPT: inspect retained ownership/cleanup evidence')
            if (attempt/'invalidated.json').exists():raise Refused('INVALIDATED_ATTEMPT')
            events=[]
            if (attempt/'events.jsonl').exists():
                for line in (attempt/'events.jsonl').read_text().splitlines():
                    try:events.append(json.loads(line))
                    except ValueError as exc:raise Refused('MALFORMED_EVENT_LOG') from exc
            if status['state']!='RUNNING':
                if (not events or events[-1].get('event')!='attempt_end'
                        or any(events[-1].get(key)!=status.get(key) for key in ('state','reason','completed'))):
                    raise Refused('ATTEMPT_CLOSURE_MISMATCH')
            if not allow_running:
                for saved in attempt.rglob('*.json'):read(saved)
            for commit in attempt.glob('pairs/*/commit.json'):
                record=unseal(commit);index=record['pair_id']
                if type(index) is not int or not 0<=index<30 or index in records:raise Refused('DUPLICATE_OR_INVALID_PAIR_ID')
                if record['attempt_id']!=attempt.name or record['identity']!=plan['identity'] or record['order']!=order(index):raise Refused('PAIR_PROVENANCE_MISMATCH')
                pair=commit.parent
                if pair.is_symlink() or not commit.resolve().is_relative_to(attempt.resolve()):raise Refused('EVIDENCE_PATH_ESCAPE')
                if record.get('state')!='COMPLETE':raise Refused('UNCOMMITTED_PAIR')
                actual=artifacts(pair)
                if actual!=record['artifacts']:raise Refused('PAIR_ARTIFACT_HASH_MISMATCH')
                pf=read(pair/'preflight'/'offline-preflight.json')
                if pf['problems'] or not 0<=pf['busy_pct']<5:raise Refused('PAIR_WITHOUT_PASSING_PREFLIGHT')
                raw=read(pair/'preflight'/'environment.json')
                if raw['prebatch_busy_pct_machine']!=pf['busy_pct']:raise Refused('PREFLIGHT_RAW_MISMATCH')
                environment_compatible(pf['environment'],self.backend.environment(raw))
                environment_compatible(plan['environment'],pf['environment'])
                values={arm:validate_arm(pair/arm,self.size,arm=='on') for arm in order(index)}
                records[index]=(record,dict(pair_id=index,attempt_id=attempt.name,commit=str(commit.relative_to(self.directory)),sha256=digest(commit)),values)
        if sorted(records)!=list(range(len(records))):raise Refused('NONCONTIGUOUS_PAIR_IDS')
        for index in sorted(records):
            record,ref,values=records[index];refs.append(ref);rows.append(values)
        checkpoint=read(self.directory/'checkpoint.json')
        if checkpoint['identity']!=plan['identity'] or checkpoint['pairs']!=refs[:len(checkpoint['pairs'])] or checkpoint['n']!=len(checkpoint['pairs']):raise Refused('CHECKPOINT_CORRUPTION')
        lag=len(refs)-checkpoint['n']
        if lag<0:raise Refused('CHECKPOINT_AHEAD_OF_COMMITS')
        if lag and recover:self.checkpoint(plan['identity'],refs)
        if check_statistics and (self.directory/'aggregate/comparison.json').exists():
            if len(rows)!=30:raise Refused('PREMATURE_STATISTICS')
            saved=read(self.directory/'aggregate/comparison.json');computed=self.backend.compare(rows)
            if saved!=dict(comparison=computed,verdict=verdict(computed),n=30):raise Refused('STATISTICS_MISMATCH')
            if (self.directory/'aggregate/pairs.csv').read_bytes()!=csv_bytes(rows,refs):raise Refused('CSV_AGGREGATE_MISMATCH')
        return plan,refs,rows,lag

    def checkpoint(self, identity, refs):
        write(self.directory/'checkpoint.json',dict(identity=identity,n=len(refs),pairs=refs))

    def sequential_gate(self, identity):
        if self.size!=50000:return
        other=Series(self.root,1000,self.backend)
        if not (other.directory/'plan.json').exists():raise Refused('DS1000_QUALIFICATION_REQUIRED')
        plan,refs,rows,lag=other.load()
        if len(rows)!=30 or lag:raise Refused('DS1000_QUALIFICATION_REQUIRED')
        comparison=self.backend.compare(rows)
        if not comparison['passed'] or verdict(comparison)!='PASS':raise Refused('DS1000_NOT_PASS')
        old={k:v for k,v in plan['identity'].items() if k not in ('dataset','manifest')}
        current={k:v for k,v in identity.items() if k not in ('dataset','manifest')}
        identity_compatible(old,current)
        return plan['environment']

    def aggregate(self, rows, refs):
        if len(rows)!=30 or len(refs)!=30:raise Refused('TARGET_NOT_COMPLETE')
        comparison=self.backend.compare(rows);decision=verdict(comparison)
        aggregate=self.directory/'aggregate';path=aggregate/'comparison.json'
        value=dict(comparison=comparison,verdict=decision,n=30)
        csv_path=aggregate/'pairs.csv';data=csv_bytes(rows,refs)
        if csv_path.exists():
            if csv_path.read_bytes()!=data:raise Refused('CSV_AGGREGATE_MISMATCH')
        else:write_bytes(csv_path,data,immutable=True)
        if path.exists():
            if read(path)!=value:raise Refused('STATISTICS_MISMATCH')
        else:write(path,value,immutable=True)
        return decision

    def execute(self, resume=False):
        with benchmark_lock(), self.backend.signals.installed():
            identity=self.backend.dry_run(self.root,self.size)
            expected_environment=self.sequential_gate(identity)
            if resume:
                plan,refs,rows,lag=self.load()
                identity_compatible(plan['identity'],identity)
                expected_environment=plan['environment']
                if lag:self.checkpoint(identity,refs)
                if len(rows)==30:
                    decision=self.aggregate(rows,refs)
                    print(f'DS-{self.size} A/B COMPLETE: n=30; {decision}; no new measurements')
                    return 0 if decision=='PASS' else 2
            else:
                if (self.directory/'plan.json').exists():raise Refused('SERIES_EXISTS; use resume or new --results stratum')
                if self.directory.exists() and any(self.directory.iterdir()):raise Refused('NONEMPTY_SERIES_WITHOUT_PLAN: evidence requires review; use a new stratum')
                refs=[];rows=[];plan=None
            attempt=self.directory/'attempts'/uuid.uuid4().hex
            attempt.mkdir(parents=True)
            seal(attempt/'attempt.json',dict(id=attempt.name,identity=identity,created=now(),operation='resume' if resume else 'run',pid=os.getpid(),
                source_snapshot=getattr(self.backend,'_source',None),
                provenance=getattr(self.backend,'cached_provenance',None)))
            write(attempt/'status.json',dict(state='RUNNING',started=now()))
            state='STOP';reason=None;code=2;invalidated=False
            print(f'PERF0 AB OFFLINE\nDataset: DS-{self.size}\nCandidate: lazy-controlled\nCompleted: {len(rows)}/30\nResults: {self.directory}',flush=True)
            def event(kind,**values):
                with (attempt/'events.jsonl').open('ab',buffering=0) as stream:
                    stream.write(encoded(dict(event=kind,timestamp=now(),attempt_id=attempt.name,**values))+b'\n');os.fsync(stream.fileno())
            def preflight(directory,stage):
                nonlocal plan,expected_environment
                self.backend.guard(identity)
                batch,problems=self.backend.preflight(directory,self.size)
                busy=batch.get('prebatch_busy_pct_machine');env=self.backend.environment(batch)
                evidence=dict(stage=stage,busy_pct=busy,problems=problems,environment=env)
                write(directory/'offline-preflight.json',evidence,immutable=True)
                event('preflight',**evidence)
                if plan is None:
                    plan=dict(identity=identity,environment=expected_environment if expected_environment is not None else env,created=now())
                    seal(self.directory/'plan.json',plan);self.checkpoint(identity,refs)
                    expected_environment=plan['environment']
                if problems or type(busy) not in (int,float) or not math.isfinite(busy) or not 0<=busy<5:
                    raise Refused(f'HOST_PREFLIGHT: machine busy {busy}; required <5%; no automatic retry')
                if expected_environment is not None:environment_compatible(expected_environment,env)
                return batch,env
            try:
                with self.backend.signals.installed():
                    batch,env=preflight(attempt/'initial-preflight','new attempt')
                    expected_environment=plan['environment']
                    with tempfile.TemporaryDirectory(prefix='fix1-ab-',dir=ROOT/'perf/work') as temporary:
                        temp=Path(temporary);profile=temp/'prepared'
                        self.backend.prepare(attempt/'prepare',profile,self.size,batch)
                        for ledger in (False,True):
                            target=temp/f'prime-{ledger}';shutil.copytree(profile,target)
                            prime=attempt/f'prime-{ledger}'
                            value=self.backend.arm(prime,target,self.size,ledger)
                            write(prime/'timing.json',value);validate_arm(prime,self.size,ledger)
                        for index in range(len(rows),30):
                            pair=attempt/'pairs'/f'{index:02d}'
                            batch,_=preflight(pair/'preflight',f'pair {index}')
                            write(pair/'pair-status.json',dict(state='INCOMPLETE',pair_id=index,order=order(index)))
                            values={}
                            for arm in order(index):
                                self.backend.signals.check()
                                directory=pair/arm;target=temp/f'{index}-{arm}'
                                shutil.copytree(profile,target)
                                event('arm_start',pair_id=index,arm=arm)
                                try:
                                    value=self.backend.arm(directory,target,self.size,arm=='on')
                                    self.backend.signals.check()
                                    write(directory/'timing.json',value)
                                    values[arm]=validate_arm(directory,self.size,arm=='on')
                                    write(directory/'arm-status.json',dict(state='COMPLETE'),immutable=True)
                                except BaseException as exc:
                                    write(directory/'arm-status.json',dict(state='INCOMPLETE',reason=str(exc)),immutable=True)
                                    raise
                                finally:
                                    shutil.rmtree(target,ignore_errors=True)
                                event('arm_end',pair_id=index,arm=arm)
                            self.backend.guard(identity);self.backend.signals.check()
                            write(pair/'pair-status.json',dict(state='ARMS_COMPLETE',pair_id=index,order=order(index)))
                            manifest=artifacts(pair,durable=True)
                            self.backend.signals.check()
                            # Both arms finished before this brief durable commit.
                            with self.backend.signals.deferred():
                                commit=pair/'commit.json'
                                seal(commit,dict(state='COMPLETE',pair_id=index,attempt_id=attempt.name,identity=identity,order=order(index),artifacts=manifest))
                                refs.append(dict(pair_id=index,attempt_id=attempt.name,commit=str(commit.relative_to(self.directory)),sha256=digest(commit)))
                                rows.append(values);self.checkpoint(identity,refs)
                            event('pair_complete',pair_id=index)
                            print(f'DS-{self.size}: {len(rows)}/30 pairs; OFF {values["off"]["tti_ms"]:.3f} ms; ON {values["on"]["tti_ms"]:.3f} ms; next {len(rows)}',flush=True)
                    self.backend.final_guard(identity)
                    decision=self.aggregate(rows,refs)
                    state='COMPLETE';reason=decision;code=0 if decision=='PASS' else 2
            except Interrupted as exc:
                reason='INTERRUPTED: '+str(exc);code=128+exc.number
            except Exception as exc:
                reason=type(exc).__name__+': '+str(exc)
            finally:
                self.backend.signals.cleaning=True
                try:
                    self.backend.final_guard(identity)
                except Exception as exc:
                    state='STOP';reason='FINAL_IDENTITY_CHECK: '+str(exc);code=2
                    invalidated=True
                    write(attempt/'invalidated.json',dict(reason=reason),immutable=True)
                write(attempt/'status.json',dict(state=state,reason=reason,completed=len(rows),finished=now()),immutable=False)
                event('attempt_end',state=state,reason=reason,completed=len(rows))
                self.backend.signals.cleaning=False
            if self.backend.signals.pending:
                code=128+self.backend.signals.pending
            print(f'{state}: {reason}\nCompleted pairs: {len(rows)}/30\nEvidence saved: {attempt}\nNo automatic retry performed.',flush=True)
            if state=='STOP':
                if invalidated:print('Attempt invalidated. A new homogeneous --results stratum is required.',flush=True)
                else:print(f'Resume later: .venv/bin/python scripts/perf/run_perf0_ab_offline.py resume --dataset {self.size} --results {shlex.quote(str(self.root))}',flush=True)
            elif self.size==1000:print('DS-50000 eligible: '+('YES (separate explicit run)' if reason=='PASS' else 'NO'),flush=True)
            return code


def parser():
    result=argparse.ArgumentParser(description='Standalone frozen lazy-ledger A/B qualification; run from the project .venv in an idle Wayland terminal.')
    result.add_argument('operation',choices=('plan','dry-run','run','status','resume','verify'))
    result.add_argument('--dataset',type=int,choices=(1000,50000),default=1000)
    result.add_argument('--results',type=Path,default=DEFAULT_RESULTS)
    return result


def main(argv=None):
    args=parser().parse_args(argv)
    try:
        backend=ExistingHarness();series=Series(args.results,args.dataset,backend)
        if args.operation in ('run','resume'):return series.execute(args.operation=='resume')
        if args.operation=='dry-run':
            with benchmark_lock():identity=backend.dry_run(args.results,args.dataset)
            print('DRY-RUN PASS: no preflight/startup workload launched\n'+json.dumps(identity,ensure_ascii=False,indent=2));return 0
        if args.operation=='plan':
            identity=backend.identity(args.dataset);count=0
            if (series.directory/'plan.json').exists():
                plan,refs,rows,lag=series.load();identity_compatible(plan['identity'],identity);count=len(rows)
            elif series.directory.exists() and any(series.directory.iterdir()):raise Refused('PLAN_MISSING')
            print(json.dumps(dict(identity=identity,candidate='lazy-controlled',method='existing timing_control / compare_pairs',required=30,completed=count,remaining=30-count,next_order=order(count) if count<30 else [],results=str(series.directory)),ensure_ascii=False,indent=2));return 0
        if args.operation=='status' and not (series.directory/'plan.json').exists():
            if series.directory.exists() and any(series.directory.iterdir()):raise Refused('PLAN_MISSING')
            print(json.dumps(dict(dataset=args.dataset,completed=0,required=30,state='NOT STARTED',results=str(series.directory)),ensure_ascii=False,indent=2));return 0
        plan,refs,rows,lag=series.load(allow_running=args.operation=='status',check_statistics=args.operation!='status')
        result=dict(dataset=args.dataset,completed=len(rows),required=30,checkpoint_lag=lag,results=str(series.directory),verdict='INCOMPLETE')
        if args.operation=='verify':
            identity_compatible(plan['identity'],backend.identity(args.dataset))
            if len(rows)==30:
                comparison=backend.compare(rows);result.update(verdict=verdict(comparison),comparison=comparison)
            if lag:raise Refused('CHECKPOINT_LAG: explicit resume recovers sealed completed pairs')
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if args.operation=='status' or result['verdict']=='PASS' else 2
    except Interrupted as exc:
        print('STOP: '+str(exc)+'; no automatic retry',file=sys.stderr)
        return 128+exc.number
    except (Refused,OSError,ValueError,KeyError,TypeError,ImportError,AttributeError) as exc:
        print('RESUME REFUSED' if args.operation=='resume' else 'STOP',str(exc),file=sys.stderr)
        print('No new measured runs started.',file=sys.stderr)
        return 2
