//! Independent sequential decode; explicit 1.1s seek offset, no inferred cut.
#[allow(dead_code)]
#[path="../../examples/ae32_reference.rs"]
mod reference;
use super::*;
pub(super) fn save(run:&QualificationRun,final_native:&Snapshot){
    use std::io::Write;
    let trace=run.trace.lock().unwrap().take().unwrap();assert!(!trace.overflow);assert_eq!(trace.rejected_buffers,0);
    let lossless=std::env::var("RCG01_CASE").as_deref()==Ok("seek-flac-near-eof");let seek_frame=if lossless{16_320}else{52_800};
    let mut refs=Vec::new();for name in [if lossless{"16-48000-stereo.flac"}else{"a-48000.m4a"},"b-44100.m4a"] {
        if name.ends_with(".flac"){refs.push(fs::read(run.fixtures.join(format!("{name}.reference.f32le"))).unwrap());continue;}
        let path=run.out.join(format!("seek-reference-{}.f32le",refs.len()));let mut f=fs::File::create(&path).unwrap();reference::reference(run.fixtures.join(name).to_str().unwrap(),14695981039346656037,&mut f).unwrap();drop(f);refs.push(fs::read(path).unwrap());
    }
    let actual:Vec<u8>=trace.samples[..trace.sample_count].iter().flat_map(|v|v.to_le_bytes()).collect();
    fs::write(run.out.join("accepted.f32le"),&actual).unwrap();
    let mut expected=Vec::new();let mut segment=0;let mut offset=0;let mut epoch=None;let mut seek_seen=false;let mut switches=0;
    let mut spans=fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    for s in &trace.spans[..trace.span_count] {
        writeln!(spans,"{s:?}").unwrap();assert_eq!(s.silence,0);
        if epoch.is_some_and(|e|e!=s.epoch){assert!(!seek_seen,"one declared seek epoch");seek_seen=true;offset=seek_frame*8;}
        epoch=Some(s.epoch);
        let take=|frames:usize,segment:usize,offset:&mut usize,expected:&mut Vec<u8>|{let end=*offset+frames*8;assert!(end<=refs[segment].len());expected.extend_from_slice(&refs[segment][*offset..end]);*offset=end;};
        if s.plan!=0 {
            take(s.old_prefix,segment,&mut offset,&mut expected);assert_eq!(offset,refs[segment].len());segment=1;offset=0;switches+=1;take(s.new_media,segment,&mut offset,&mut expected);
        }else{take(s.media,segment,&mut offset,&mut expected);}
    }
    fs::write(run.out.join("reference.f32le"),&expected).unwrap();
    let mismatch=actual.iter().zip(&expected).position(|(a,b)|a!=b);
    let differing_frames=actual.chunks_exact(8).zip(expected.chunks_exact(8)).filter(|(a,b)|a!=b).count();
    fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{differing_frames},\"accepted_switches\":{switches},\"seek_frame\":{seek_frame},\"mismatch_byte\":{}}}",actual.len()/8,expected.len()/8,mismatch.map_or("null".into(),|v|v.to_string()))).unwrap();
    assert!(mismatch.is_none(),"seek PCM mismatch byte {mismatch:?}");assert_eq!(actual.len(),expected.len());assert!(seek_seen);assert_eq!(switches,1);assert_eq!(segment,1);assert_eq!(offset,refs[1].len());
    assert_eq!(final_native.diagnostic.owners,[0;7]);assert_eq!(final_native.local_io_workers,0);assert!(final_native.worker_done);
}
