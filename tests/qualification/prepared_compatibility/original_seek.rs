//! Observation on original dirty implementation: warm AAC seek, no prepared path.
use super::*;
use crate::{application::*,*};
use liteplayer_library::{Library,Cancellation,Sort};
#[allow(dead_code)]
#[path="../../examples/ae32_reference.rs"]
mod reference;
fn done(r:CommandReceipt){assert_eq!(r.wait_timeout(Duration::from_secs(20)).outcome,Some(CommandOutcome::Completed));}
#[test]
#[ignore="original dirty baseline and owned private daemon"]
fn d2_baseline_seek(){
    let seek_sample:usize=std::env::var("RCG01_CASE").unwrap().rsplit('-').next().unwrap().parse().unwrap();let run=QualificationRun::load().unwrap();let mut lib=Library::open(run.out.join("library.db")).unwrap();let root=lib.add_root(&run.fixtures).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut r=lib.reader().unwrap();let rev=r.revision().unwrap();let rows=r.page(Sort::Title,100,None).unwrap().rows;let row=rows.iter().find(|row|r.resolve(row.id,rev).unwrap().path.file_name().unwrap()=="a-48000.m4a").unwrap();
    let auth=r.authorize(row.id,rev,&Cancellation::default()).unwrap();let id=QueueEntryId::new([231;16]).unwrap();let (entry,pin)=auth.queue_source(id).unwrap();drop(auth);
    let hooks=crate::tests::application_hooks(run.clone());let mut host=SessionHost::new().unwrap();let h=host.handle();
    done(h.replace_sources(0,vec![SessionSource::BoundLocal(ResolvedLocalSource::new(entry,pin).unwrap())]).unwrap());
    done(h.submit(SessionCommand::PlayOccurrence{expected_revision:1,occurrence:id}).unwrap());done(h.submit(SessionCommand::Pause).unwrap());
    done(h.seek(liteplayer_core::MediaPosition::from_nanos(seek_sample as u128*1_000_000_000/48000).unwrap()).unwrap());done(h.submit(SessionCommand::Resume).unwrap());
    let start=Instant::now();while h.snapshot().transport!=PlaybackState::Ended{assert!(start.elapsed()<Duration::from_secs(20));std::thread::sleep(Duration::from_millis(1));}
    host.shutdown().unwrap();
    let trace=run.trace.lock().unwrap().take().unwrap();assert!(!trace.overflow);assert_eq!(trace.rejected_buffers,0);
    let path=run.out.join("full-reference.f32le");let mut f=fs::File::create(&path).unwrap();reference::reference(run.fixtures.join("a-48000.m4a").to_str().unwrap(),14695981039346656037,&mut f).unwrap();drop(f);let reference=fs::read(path).unwrap();
    let actual:Vec<u8>=trace.samples[..trace.sample_count].iter().flat_map(|v|v.to_le_bytes()).collect();let mut expected=Vec::new();let mut epoch=None;let mut offset=0;let mut seeks=0;
    for s in &trace.spans[..trace.span_count]{assert_eq!(s.plan,0);assert_eq!(s.silence,0);if epoch.is_some_and(|v|v!=s.epoch){offset=seek_sample*8;seeks+=1;}epoch=Some(s.epoch);let end=offset+s.media*8;expected.extend_from_slice(&reference[offset..end]);offset=end;}
    assert_eq!(seeks,1);assert_eq!(offset,reference.len());assert_eq!(actual.len(),expected.len());
    let different=actual.chunks_exact(8).zip(expected.chunks_exact(8)).filter(|(a,b)|a!=b).count();let first=actual.iter().zip(&expected).position(|(a,b)|a!=b);
    fs::write(run.out.join("accepted.f32le"),&actual).unwrap();fs::write(run.out.join("reference.f32le"),&expected).unwrap();
    fs::write(run.out.join("seek-control.json"),format!("{{\"scope\":\"original dirty runtime, warm pinned AAC, no preparation\",\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{different},\"first_mismatch_byte\":{}}}\n",actual.len()/8,expected.len()/8,first.map_or("null".into(),|v|v.to_string()))).unwrap();
    drop((host,h,hooks,r,lib));
}
