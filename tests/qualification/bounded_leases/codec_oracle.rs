//! Uses the unchanged RCG-03 independent CLI reference files and exact bits.
use super::*;
pub(super) fn save(run:&QualificationRun,final_native:&Snapshot,segments:&[(&str,bool)]){
    use std::io::Write;
    let trace=run.trace.lock().unwrap().take().unwrap();assert!(!trace.overflow);assert_eq!(trace.rejected_buffers,0);
    let manifest=include_str!("../../../../tests/qualification/fixtures/local-codecs/manifest.tsv");
    let refs:Vec<_>=segments.iter().map(|(name,_)|{
        let name=format!("{name}.reference.f32le");let expected=manifest.lines().find_map(|l|l.split_once('\t').filter(|(n,_)|*n==name).map(|(_,h)|h)).unwrap();let path=run.fixtures.join(name);assert_eq!(digest::file(&path).unwrap(),expected);fs::read(path).unwrap()
    }).collect();
    let actual:Vec<u8>=trace.samples[..trace.sample_count].iter().flat_map(|v|v.to_le_bytes()).collect();
    let mut expected=Vec::new();let mut segment=0;let mut offset=0;let mut epoch=None;
    let mut spans=fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    for s in &trace.spans[..trace.span_count] {
        writeln!(spans,"{s:?}").unwrap();assert_eq!(s.plan,0);assert_eq!(s.silence,0);
        if epoch.is_some_and(|e|e!=s.epoch){if segments[segment].1{assert_eq!(offset,refs[segment].len());}segment+=1;offset=0;}
        epoch=Some(s.epoch);let end=offset+s.media*8;assert!(end<=refs[segment].len());expected.extend_from_slice(&refs[segment][offset..end]);offset=end;
    }
    assert_eq!(segment+1,segments.len());if segments[segment].1{assert_eq!(offset,refs[segment].len());}
    fs::write(run.out.join("accepted.f32le"),&actual).unwrap();fs::write(run.out.join("reference.f32le"),&expected).unwrap();
    let mismatch=actual.iter().zip(&expected).position(|(a,b)|a!=b);let different=actual.chunks_exact(8).zip(expected.chunks_exact(8)).filter(|(a,b)|a!=b).count()+actual.len().abs_diff(expected.len())/8;
    fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{different},\"accepted_switches\":0,\"mismatch_byte\":{}}}",actual.len()/8,expected.len()/8,mismatch.map_or("null".into(),|v|v.to_string()))).unwrap();
    assert_eq!(different,0);assert_eq!(actual,expected);assert_eq!(final_native.diagnostic.owners,[0;7]);assert_eq!(final_native.local_io_workers,0);assert!(final_native.worker_done);
}
