#!/usr/bin/env python3
"""Orchestrate owned native children; preserve the existing PCM oracle verbatim."""
import argparse, json, sys, shutil, uuid, os, threading, time, subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_local_prepared as rcg

class CodecFixtures(rcg.Server):
    def identity(self):
        # one_case creates fixtures before obtaining the owned daemon identity.
        destination=self.runtime/'fixtures'
        if destination.is_dir():
            root=rcg.ROOT/'tests/qualification/fixtures/local-codecs'
            for name in ['16-48000-stereo.flac','24-44100-mono.flac','cbr-48000-stereo.mp3','vbr-44100-stereo.mp3']:
                shutil.copy2(root/name,destination/name)
                shutil.copy2(root/(name+'.reference.f32le'),destination/(name+'.reference.f32le'))
            extra=rcg.ROOT/'reports/rust_core/nui02d22/fixtures'
            for path in extra.iterdir():
                if path.name.endswith(('.flac','.f32le')):shutil.copy2(path,destination/path.name)
        return super().identity()

def main():
    p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--mode',choices=['baseline','rejected','d2','resources','scale'],required=True);p.add_argument('--cases');p.add_argument('--test');a=p.parse_args()
    destination=a.out.resolve();destination.mkdir(parents=True,exist_ok=True)
    rcg.OUT=rcg.ROOT/'reports/rust_core_migration_gate_review/rcg01/runs'/('nui02d3q0-'+uuid.uuid4().hex)
    rcg.OUT.mkdir(parents=True,exist_ok=False)
    if a.mode=='baseline':
        import run_headless_authority as head
        cases=a.cases.split(',') if a.cases else head.CASES
        rcg.TEST=head.TEST;rcg.validate_case=head.validate
    else:
        rcg.Server=CodecFixtures
        rcg.TEST={'rejected':'qualification::d2_rejected::d2_original_rejected','d2':'qualification::d2_tests::d2_native','resources':'qualification::d2_resources::d2_resources','scale':'qualification::d2_scale::d2_scale'}[a.mode]
        cases=a.cases.split(',') if a.cases else ['original-rejected']
        rcg.validate_case=lambda d,n: {'scope':a.mode}
    rows=[]
    if a.test:rcg.TEST=a.test
    listing=subprocess.check_output([str(a.binary.resolve()),'--list'],text=True)
    assert rcg.TEST+': test' in listing, f'NOT_RUN: missing test {rcg.TEST}'
    original_validation=rcg.validate_case
    def verified_case(directory,name):
        log=(directory/'native.txt').read_text()
        assert 'running 1 test' in log and '1 passed; 0 failed' in log, 'NOT_RUN or failed behavioral test'
        return {**original_validation(directory,name),'actual_tests_passed':1}
    rcg.validate_case=verified_case
    for case in cases:
        os.environ['D2_TRACE']=str(rcg.OUT/case/'owner-events.jsonl')
        os.environ['D2_AUTO_PREPARE']='1' if case=='auto-prepared' else '0'
        stop=threading.Event();samples=[]
        def observe():
            children=Path(f'/proc/self/task/{os.getpid()}/children')
            while not stop.wait(.01):
                for pid in children.read_text().split():
                    proc=Path('/proc')/pid
                    try:
                        if (proc/'exe').resolve()!=a.binary.resolve():continue
                        stat=(proc/'stat').read_text().rsplit(')',1)[1].split()
                        paths=[os.readlink(p) for p in (proc/'fd').iterdir()]
                        memory=(proc/'smaps_rollup').read_text()
                        metrics={k:int(v.split()[0]) for k,v in (line.split(':',1) for line in memory.splitlines() if ':' in line)}
                        peak_rss=int(next((line.split()[1] for line in (proc/'status').read_text().splitlines() if line.startswith('VmHWM:')),'0'))
                        phase=rcg.OUT/case/'phase.txt'
                        samples.append(dict(t_ns=time.monotonic_ns(),pid=int(pid),phase=phase.read_text() if phase.exists() else 'native',total_fd=len(paths),media_fd=sum(p.endswith(('.m4a','.flac','.mp3')) for p in paths),root_fd=sum(p.endswith(('/media','/fixtures','/fixtures/distinct')) for p in paths),fd_paths=paths,peak_rss_kib=peak_rss,rss_kib=metrics['Rss'],pss_kib=metrics['Pss'],cpu_ticks=int(stat[11])+int(stat[12]),tasks=len(list((proc/'task').iterdir()))))
                    except (OSError,ValueError,RuntimeError):continue
        monitor=threading.Thread(target=observe,daemon=True);monitor.start()
        try:
            row=rcg.one_case(a.binary.resolve(),case,'a-48000.m4a','b-44100.m4a');rows.append(row)
            (rcg.OUT/'results.json').write_text(json.dumps(rows,indent=2)+'\n')
        finally:
            stop.set();monitor.join(timeout=2);assert not monitor.is_alive()
            (rcg.OUT/case/'process-samples.jsonl').write_text(''.join(json.dumps(s)+'\n' for s in samples))
            shutil.copytree(rcg.OUT,destination,dirs_exist_ok=True)
        print(case,row.get('status'),flush=True)
    assert all(r.get('returncode')==0 for r in rows),rows
if __name__=='__main__':main()
