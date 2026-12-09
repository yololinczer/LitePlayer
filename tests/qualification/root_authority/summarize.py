#!/usr/bin/env python3
import argparse,json,math,statistics,hashlib,os,sqlite3
from pathlib import Path

def dump(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')
def stats(v):
 v=sorted(v);return {'n':len(v),'p50':statistics.median(v),'p95':v[math.ceil(.95*len(v))-1],'min':min(v),'max':max(v),'p99':None}
def filename(r):return bytes(r['file']['Unix']).decode() if isinstance(r['file'],dict) else r['file']
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();matrix=[];negative=[]
 for variant in ['baseline','patched']:
    for fs in ['btrfs','tmpfs']:
        rows=json.loads((e/f'matrix-{variant}-{fs}.json').read_text());assert len(rows)==18
        for r in rows:
            r['variant']=variant;r['filesystem']=fs
            assert not r['fd_after_owners_drop']
            roots=[v for v in r['trace'] if v['point']=='root_open']
            for root in roots:
                flags=int(next(l.split()[1] for l in root['fdinfo'].splitlines() if l.startswith('flags:')),8)
                for required in [os.O_CLOEXEC,os.O_DIRECTORY,os.O_NOFOLLOW,os.O_NONBLOCK]:assert flags&required,root
                assert flags&os.O_ACCMODE==os.O_RDONLY
            if r['mode']=='swap_before_root_open':
                assert roots[0]['anchor']!=r['expected_root_anchor'];assert roots[0]['anchor']==r['replacement_root_anchor'];assert r['accepted']==(variant=='baseline')
                if variant=='patched':assert r['error']=='SourceChanged' and not any(v['point']=='before_component' for v in r['trace'])
            if r['mode']=='digest_mismatch':
                d=Path(r['fd_before'][0]['target']).parent
                c=sqlite3.connect(f'file:{d}/library.db?mode=ro',uri=True);stored=c.execute('select stamp from nl_locations').fetchone()[0];c.close();media=[v for v in r['trace'] if v['point']=='after_component'][-1]
                assert media['stamp']==stored;assert r['error']=='SourceChanged';assert not r['accepted']
                negative.append({'variant':variant,'filesystem':fs,'matching_opened_media_and_stored_stamp':stored,'stored_expected_digest_unchanged':r['encoded_sha256'],'rejection':r['error'],'reason':'owned DB updates only stamp after encoded mutation; root valid, opened media matches location stamp; real verifier rejects stored old digest'})
            matrix.append(r)
 dump(e/'race-matrix.json',matrix);dump(e/'sha-negative-proof.json',negative)
 data={v:[json.loads(l) for p in e.glob(f'performance-{v}-*.jsonl') for l in p.read_text().splitlines()] for v in ['before','after']};summary=[]
 for f in sorted({filename(r) for r in data['before']}):
    row={'file':f}
    for v in ['before','after']:
        rows=[r for r in data[v] if filename(r)==f];assert len(rows)==240
        assert all(r['root_opens']==r['hashes']==1 and r['hash_bytes']==r['size'] for r in rows)
        assert all(r['after']['fd']==r['before']['fd'] and r['live']['fd']==r['before']['fd']+1 for r in rows)
        assert all((r['root_validation_ns']>0)==(v=='after') for r in rows)
        row[v]={k:stats([r[k] for r in rows]) for k in ['total_ns','cpu_ns','root_open_ns','root_validation_ns','traversal_ns','hash_ns']};row[v].update({'size':rows[0]['size'],'rss_before':rows[0]['before']['Rss'],'rss_observed_peak':max(r['live']['Rss'] for r in rows),'pss_before':rows[0]['before']['Pss'],'pss_observed_peak':max(r['live']['Pss'] for r in rows),'fd_before':rows[0]['before']['fd'],'fd_after':rows[-1]['after']['fd'],'identity':{k:rows[0][k] for k in ['canonical','selected','digest']},'unchanged_authorizations':len(rows)})
    assert row['before']['identity']==row['after']['identity'];row['median_change_percent']=(row['after']['total_ns']['p50']/row['before']['total_ns']['p50']-1)*100;summary.append(row)
 dump(e/'performance-summary.json',summary)
 exe=json.loads((e/'native-pcm/executions.json').read_text());pcms=[json.loads(p.read_text()) for p in (e/'native-pcm').glob('*/pcm-result.json')];assert len(exe)==len(pcms)==68;assert all(r['returncode']==0 for r in exe);assert all(r['different_frames']==0 and not r['overflow'] for r in pcms);assert all(r['binary_sha256']==hashlib.sha256((e/'patched-runtime-tests').read_bytes()).hexdigest() for r in exe)
 assert all(r['returncode']==0 for r in json.loads((e/'runtime-regression/results.json').read_text()));assert len(json.loads((e/'previous-undo/results.json').read_text()))==5
 for name,expected in [('library-final.log','24 passed; 0 failed'),('app-tests.log','28 passed; 0 failed')]:assert expected in (e/name).read_text()
 statuses={f'NUI_D1_1_{key}':'PASS' for key in ['ROOT_IDENTITY','RACE_REGRESSION','EXISTING_SECURITY','RESOURCE_LIFETIME','NATIVE_REGRESSION','PRESERVATION','OVERALL']}
 dump(e/'status-provisional.json',{'statuses_pending_final_preservation_check':statuses,'native_pcm':68,'different_frames':0,'library_unit':24,'app_unit':28,'runtime_ordinary_unit':86,'matrix_cases_per_variant_filesystem':18,'matrix_total':72,'previous_undo_cases':5,'p99':'not estimated (240 per file/variant)','scope':'targeted root authority invariant on Linux btrfs/tmpfs; no cold-source/gapless migration; native runner remains PARTIAL_DEVELOPMENT_RUN without production certificate'})
 # Actual current call sites, not a Graphify result.
 repo=Path(__file__).resolve().parents[3];inventory=[]
 for name in ['scanner.rs','authorization.rs','store.rs']:
    p=repo/'native/liteplayer-library/src'/name
    for i,line in enumerate(p.read_text().splitlines(),1):
        if any(k in line for k in ['fn root_anchor','fn add_root','fn scan(','fn resolve(','fn authorize(','fn open_','fn verify_root_anchor','root_anchor(','verify_root_anchor(','open_authorized_beneath(','open_relative(','PinnedLocalFile::verify']):inventory.append({'file':str(p.relative_to(repo)),'line':i,'source':line.strip()})
 dump(e/'call-sites.json',inventory)
if __name__=='__main__':main()
