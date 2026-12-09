#!/usr/bin/env python3
"""Reproduce isolated identity/performance/scaling observations with checked exits."""
import argparse,json,subprocess,sqlite3,tempfile,hashlib,os
from pathlib import Path

def run(cmd,out,timeout=1800):
    with out.open('w') as stdout,out.with_suffix('.stderr').open('w') as stderr:
        p=subprocess.run(list(map(str,cmd)),stdout=stdout,stderr=stderr,timeout=timeout)
    assert p.returncode==0,(p.returncode,cmd,out)

def main():
 p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--phase',choices=['truth','scale','perf'],required=True);a=p.parse_args();e=a.out.resolve();b=a.binary.resolve();f=e/'fixtures';runroot=e/'runs';runroot.mkdir(exist_ok=True)
 if a.phase=='truth':
    for fsname,base in [('btrfs',runroot/'truth-btrfs'),('tmpfs',Path(tempfile.mkdtemp(prefix='nui02d1-truth-',dir='/tmp')))]:
        run([b,'truth',base,f/'perf/small.flac'],e/f'truth-{fsname}.jsonl')
        run([b,'faults',base/'faults',f/'perf/normal.flac'],e/f'faults-{fsname}.jsonl')
    rows=[json.loads(l) for l in (e/'truth-btrfs.jsonl').read_text().splitlines() if json.loads(l)['kind']=='truth']
    by={r['scenario']:r for r in rows}
    for scenario in ['unchanged','drop_all_media_fds','duplicate_occurrences']:
        for key in ['baseline_pin','shared_pin','fresh_current','cold_r1','cold_r2','root_r3']:assert by[scenario][key]['ok'],(scenario,key)
    for scenario in ['size','bytes_same_size','same_bytes_write','new_inode_same_bytes','atomic_different','mtime','deleted','final_symlink','root_replaced']:
        for key in ['baseline_pin','shared_pin','cold_r1','cold_r2','root_r3']:assert not by[scenario][key]['ok'],(scenario,key)
    for scenario in ['root_symlink','intermediate_symlink']:
        assert by[scenario]['baseline_pin']['ok'] and not by[scenario]['cold_r1']['ok'],scenario
    for scenario in ['revision_metadata','rescan_unchanged']:
        assert by[scenario]['baseline_pin']['ok'] and not by[scenario]['cold_r1']['ok'] and by[scenario]['cold_r2']['ok'],scenario
    for r in rows:assert r['no_lease_dispatch']=='NeedsAuthorization'
    for fsname in ['btrfs','tmpfs']:
        for r in map(json.loads,(e/f'faults-{fsname}.jsonl').read_text().splitlines()):
            assert r['checkpoint_fired'],r
            if r['scenario'] in ['cancel_mid_sha','revision_before_publish']:assert not r['result']['ok']
            if r['scenario']=='late_cancel':assert r['result']['ok'] and not r['caller_accept_with_existing_cancel_guard']
    (e/'truth-assertions.json').write_text(json.dumps({'status':'PASS','scenarios_per_filesystem':len(rows),'filesystems':['btrfs','tmpfs'],'negative_dispatch':'BoundLocal missing lease -> NeedsAuthorization'},indent=2)+'\n')
 elif a.phase=='scale':
    db=Path(tempfile.mkdtemp(prefix='nui02d1-corpus-',dir='/tmp'))/'library.db';run([b,'scan',db,f/'distinct'],e/'scan-distinct.jsonl',3600)
    src=sqlite3.connect(db);dst=sqlite3.connect(e/'corpus-library.db');src.backup(dst);dst.close();src.close()
    # Run measured references against btrfs backup, not transient builder DB.
    db=e/'corpus-library.db'
    for n in [1000,10000,100000]:
        for mode in ['same','mixed','distinct']:run([b,'scale',db,n,mode],e/f'scale-{mode}-{n}.jsonl',1800)
    (e/'corpus-database.json').write_text(json.dumps({'builder_database':str(db),'construction':'actual Library::scan, DB initially owned tmpfs, then SQLite backup to btrfs','fixture_count':100000,'binary_sha256':hashlib.sha256(b.read_bytes()).hexdigest()},indent=2)+'\n')
 else:
    db=e/'performance-library.db'
    if not db.exists():run([b,'scan',db,f/'perf'],e/'scan-perf.jsonl')
    for cache,reps in [('warm',120),('advisory_cold',30)]:run([b,'perf',db,reps,cache],e/f'perf-{cache}.jsonl')
    run([b,'concurrent',db,30],e/'concurrent.jsonl')
if __name__=='__main__':main()
