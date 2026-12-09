//! D2.1 scoped codec and seek observations on actual owner protocol.
use super::*;
use crate::{application::*,*};
use liteplayer_library::{Library,Cancellation,Sort,d1_research::index::{self,Mode,Policy}};
use std::{thread,io::Write};
#[allow(dead_code)]
#[path="../../examples/ae32_reference.rs"]mod reference;
fn done(r:CommandReceipt){assert_eq!(r.wait_timeout(Duration::from_secs(20)).outcome,Some(CommandOutcome::Completed));}
fn command(h:&SessionHandle,c:SessionCommand){done(h.submit(c).unwrap());}
fn ns(n:&PlaybackHandle)->Snapshot{n.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(Duration::from_secs(20)).unwrap().unwrap()}
fn until(mut f:impl FnMut()->bool){let t=Instant::now();while !f(){assert!(t.elapsed()<Duration::from_secs(20));thread::sleep(Duration::from_millis(1));}}
pub(crate) fn save(run:&QualificationRun,names:&[&str],seek:Option<usize>,prepared:bool){
 let trace=run.trace.lock().unwrap().take().unwrap();assert!(!trace.overflow);assert_eq!(trace.rejected_buffers,0);let refs:Vec<_>=names.iter().enumerate().map(|(i,name)|{let dst=run.out.join(format!("full-reference-{i}.f32le"));if name.ends_with(".m4a"){reference::reference(run.fixtures.join(name).to_str().unwrap(),14695981039346656037,&mut fs::File::create(&dst).unwrap()).unwrap();}else{fs::copy(run.fixtures.join(format!("{name}.reference.f32le")),&dst).unwrap();}fs::read(dst).unwrap()}).collect();
 let actual:Vec<_>=trace.samples[..trace.sample_count].iter().flat_map(|v|v.to_le_bytes()).collect();let mut expected=Vec::new();let mut part=0;let mut offset=0;let mut epoch=None;let mut switches=0;let mut seek_changes=0;let mut spans=fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
 for s in &trace.spans[..trace.span_count]{writeln!(spans,"{s:?}").unwrap();assert_eq!(s.silence,0);if epoch.is_some_and(|e|e!=s.epoch){if let Some(sample)=seek{offset=sample*8;seek_changes+=1;}else{assert_eq!(offset,refs[part].len());part+=1;offset=0;}}epoch=Some(s.epoch);let mut take=|frames:usize|{let end=offset+frames*8;assert!(end<=refs[part].len());expected.extend_from_slice(&refs[part][offset..end]);offset=end;};if s.plan!=0{take(s.old_prefix);assert_eq!(offset,refs[part].len());part+=1;offset=0;switches+=1;let end=s.new_media*8;expected.extend_from_slice(&refs[part][..end]);offset=end;}else{take(s.media);}}
 fs::write(run.out.join("accepted.f32le"),&actual).unwrap();fs::write(run.out.join("reference.f32le"),&expected).unwrap();let differing=actual.chunks_exact(8).zip(expected.chunks_exact(8)).filter(|(a,b)|a!=b).count()+actual.len().abs_diff(expected.len())/8;let mismatch=actual.iter().zip(&expected).position(|(a,b)|a!=b);let max=actual.chunks_exact(4).zip(expected.chunks_exact(4)).map(|(a,b)|(f32::from_le_bytes(a.try_into().unwrap())-f32::from_le_bytes(b.try_into().unwrap())).abs()).fold(0f32,f32::max);
 fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{differing},\"first_mismatch_byte\":{},\"max_sample_error\":{max},\"prepared_switches\":{switches},\"seek_changes\":{seek_changes},\"sample_exact\":{},\"output\":\"48000 stereo f32le\"}}\n",actual.len()/8,expected.len()/8,mismatch.map_or("null".into(),|v|v.to_string()),differing==0)).unwrap();
 assert_eq!(actual.len(),expected.len());assert_eq!(offset,refs[part].len());assert_eq!(switches,usize::from(prepared));if seek.is_none(){assert_eq!(differing,0)}else{assert_eq!(seek_changes,1)}
}
#[test]#[ignore="D2.1 owned daemon; strict evidence, seek is observation"]fn d22_native(){
 let case=std::env::var("RCG01_CASE").unwrap();let run=QualificationRun::load().unwrap();let hooks=crate::tests::application_hooks(run.clone());let initial_fd=fs::read_dir("/proc/self/fd").unwrap().count();
 let seek=case=="d22-seek";let parts=if seek{vec!["matrix","prepared","16320"]}else{vec!["matrix","flac","aac"]};let names=match case.as_str(){
 "d22-seek"=>vec!["16-48000-stereo.flac","24-44100-mono.flac"],
 "d22-flac-flac"=>vec!["16-48000-stereo.flac","24-44100-mono.flac"],
 "d22-flac-same"=>vec!["16-48000-stereo.flac","independent-stereo.flac"],
 "d22-aac-flac"=>vec!["a-48000.m4a","24-44100-mono.flac"],
 "d22-flac-aac"=>vec!["16-48000-stereo.flac","b-44100.m4a"],
 "d22-short-current"=>vec!["tiny-44100.m4a","16-48000-stereo.flac"],
 "d22-short-target"=>vec!["16-48000-stereo.flac","independent-short.flac"],
 "d22-duplicate"=>vec!["16-48000-stereo.flac","16-48000-stereo.flac"],
 "d22-equalbytes"=>vec!["equal-a.flac","equal-b.flac"],
 "d22-variable"=>vec!["a-48000.m4a","independent-variable.flac"],
 "d22-long-quiet"=>vec!["a-48000.m4a","independent-quiet.flac"],
 _=>panic!("case")};
 let mut lib=Library::open(run.out.join("library.db")).unwrap();let root=lib.add_root(&run.fixtures).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut reader=lib.reader().unwrap();let revision=reader.revision().unwrap();let rows=reader.page(Sort::Title,100,None).unwrap().rows;let mut shared=None;let mut inputs=Vec::new();for name in &names{let row=rows.iter().find(|v|reader.resolve(v.id,revision).unwrap().path.file_name().unwrap()==*name).unwrap();let c=reader.d1_select(row.id,revision,shared.clone()).unwrap();shared=Some(c.authority());inputs.push(c);}
 let (batch,_)=index::build(inputs,names.len(),Mode::Arena,Policy::R1,0,false).unwrap();let weak=Arc::downgrade(batch.snapshot());let mut sources=Vec::new();for i in 0..names.len(){let cold=ColdSource::new(batch.snapshot().clone(),batch.key_at(i).unwrap(),QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();if seek&&parts[1]=="warm"{let candidate=batch.snapshot().reconstruct(batch.key_at(i).unwrap()).unwrap();let auth=reader.authorize(candidate.candidate().item,revision,&Cancellation::default()).unwrap();let (e,p)=auth.queue_source(cold.entry.id).unwrap();sources.push(SessionSource::BoundLocal(ResolvedLocalSource::new(e,p).unwrap()));}else{sources.push(SessionSource::ColdBoundLocal(cold));}}
 let ids:Vec<_>=sources.iter().map(|s|s.entry().id).collect();let mut host=SessionHost::new().unwrap();let h=host.handle();let n=host.native_handle();done(h.replace_sources(0,sources).unwrap());command(&h,SessionCommand::PlayOccurrence{expected_revision:1,occurrence:ids[0]});command(&h,SessionCommand::Pause);until(||ns(&n).prepared.active.is_some());let target_sample=if seek{Some(parts[2].parse::<usize>().unwrap())}else{None};if let Some(sample)=target_sample{done(h.seek(liteplayer_core::MediaPosition::from_nanos(sample as u128*1_000_000_000/48000).unwrap()).unwrap());}
 let prepare=!seek||parts[1]=="prepared";if prepare{done(h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap());until(||{let s=ns(&n);s.prepared.state==PreparedState::Armed||s.prepared.failure.is_some()});let s=ns(&n);fs::write(run.out.join("prepared.txt"),format!("{s:#?}")).unwrap();if !seek&&parts[2]!="aac"{assert_eq!(s.prepared.failure,Some(PreparationError::PreparedLayoutUnsupported));assert_eq!(s.prepared.counters.committed,0);fs::write(run.out.join("compatibility.json"),"{\"prepared\":false,\"actual_rejection\":\"PreparedLayoutUnsupported\",\"status\":\"NOT_QUALIFIED\",\"reason\":\"MOV/AAC-only scalar parser, certificate/resource/lead model\"}\n").unwrap();command(&h,SessionCommand::Stop);host.shutdown().unwrap();drop((h,n,host,reader,lib,shared,batch));assert!(weak.upgrade().is_none());hooks.release();return;}assert_eq!(s.prepared.state,PreparedState::Armed);}
 command(&h,SessionCommand::Resume);until(||ns(&n).state==PlaybackState::Ended&&h.snapshot().accepted.as_ref().is_some_and(|x|x.entry.id==*ids.last().unwrap()));let final_play=ns(&n);fs::write(run.out.join("native-final.txt"),format!("{final_play:#?}\n{:#?}",h.snapshot())).unwrap();host.shutdown().unwrap();let final_native=host.final_native();assert_eq!(final_native.diagnostic.owners,[0;7]);assert_eq!(final_native.local_io_workers,0);save(&run,&names,target_sample,prepare);drop((h,n,host,reader,lib,shared,batch));assert!(weak.upgrade().is_none());hooks.release();drop(hooks);assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),initial_fd);run.release();
}


struct Gate(Arc<(Mutex<(bool,bool)>,Condvar)>);
impl Gate {
    fn install(event:&'static str)->Self {
        let state=Arc::new((Mutex::new((false,false)),Condvar::new()));let g=state.clone();
        *crate::control::D2_AUTH_HOOK.lock().unwrap()=Some(Arc::new(move |name,_|if name==event{
            let (lock,changed)=&*g;let mut flags=lock.lock().unwrap();flags.0=true;changed.notify_all();while !flags.1{flags=changed.wait(flags).unwrap();}
        }));Self(state)
    }
    fn reached(&self){until(||self.0.0.lock().unwrap().0);}
    fn release(&self){*crate::control::D2_AUTH_HOOK.lock().unwrap()=None;let mut flags=self.0.0.lock().unwrap();flags.1=true;self.0.1.notify_all();}
}
impl Drop for Gate{fn drop(&mut self){self.release();}}

#[test]#[ignore="Real FLAC owner races, immutable source and native retirement"]fn d22_race(){
 let case=std::env::var("RCG01_CASE").unwrap();let run=QualificationRun::load().unwrap();let hooks=crate::tests::application_hooks(run.clone());let initial_fd=fs::read_dir("/proc/self/fd").unwrap().count();
 let seek=false;let parts=vec!["matrix","flac","aac"];let names=if case=="d22-previous-inspect"{vec!["tiny-44100.m4a","a-48000.m4a","24-44100-mono.flac"]}else if case=="d22-replace"{vec!["a-48000.m4a","24-44100-mono.flac","16-48000-stereo.flac"]}else{vec!["a-48000.m4a","24-44100-mono.flac"]};
 let mut lib=Library::open(run.out.join("library.db")).unwrap();let root=lib.add_root(&run.fixtures).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut reader=lib.reader().unwrap();let revision=reader.revision().unwrap();let rows=reader.page(Sort::Title,100,None).unwrap().rows;let mut shared=None;let mut inputs=Vec::new();for name in &names{let row=rows.iter().find(|v|reader.resolve(v.id,revision).unwrap().path.file_name().unwrap()==*name).unwrap();let c=reader.d1_select(row.id,revision,shared.clone()).unwrap();shared=Some(c.authority());inputs.push(c);}
 let (batch,_)=index::build(inputs,names.len(),Mode::Arena,Policy::R1,0,false).unwrap();let weak=Arc::downgrade(batch.snapshot());let mut sources=Vec::new();for i in 0..names.len(){let cold=ColdSource::new(batch.snapshot().clone(),batch.key_at(i).unwrap(),QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();if seek&&parts[1]=="warm"{let candidate=batch.snapshot().reconstruct(batch.key_at(i).unwrap()).unwrap();let auth=reader.authorize(candidate.candidate().item,revision,&Cancellation::default()).unwrap();let (e,p)=auth.queue_source(cold.entry.id).unwrap();sources.push(SessionSource::BoundLocal(ResolvedLocalSource::new(e,p).unwrap()));}else{sources.push(SessionSource::ColdBoundLocal(cold));}}
 let ids:Vec<_>=sources.iter().map(|s|s.entry().id).collect();let mut host=SessionHost::new().unwrap();let h=host.handle();let n=host.native_handle();done(h.replace_sources(0,sources).unwrap());command(&h,SessionCommand::PlayOccurrence{expected_revision:1,occurrence:ids[0]});command(&h,SessionCommand::Pause);until(||ns(&n).prepared.active.is_some());let target_sample=None::<usize>;if let Some(sample)=target_sample{done(h.seek(liteplayer_core::MediaPosition::from_nanos(sample as u128*1_000_000_000/48000).unwrap()).unwrap());}

 if case=="d22-previous-inspect"{command(&h,SessionCommand::Next);command(&h,SessionCommand::Pause);until(||ns(&n).prepared.active.is_some());}
 if case=="d22-stale-revision"{lib.set_override(rows[0].id,liteplayer_library::OverrideField::Title,Some("changed revision before authorization")).unwrap();}
 let at=Instant::now();
 if case=="d22-source-mutation"{run.hold_checkpoint.store(2,Ordering::Release);}
 let gate=if matches!(case.as_str(),"d22-stop-inspect"|"d22-previous-inspect"){Some(Gate::install("flac_metadata"))}else{None};
 done(h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap());
 if case=="d22-stale-revision"{until(||h.snapshot().successor_pending.is_none());assert_eq!(ns(&n).prepared.counters.requests,0);}else if let Some(g)=gate{g.reached();assert_ne!(ns(&n).prepared.state,PreparedState::Armed);
  if case=="d22-stale-revision"{lib.set_override(rows[0].id,liteplayer_library::OverrideField::Title,Some("changed revision")).unwrap();}
  let receipt=h.submit(if case=="d22-previous-inspect"{SessionCommand::Previous}else{SessionCommand::Stop}).unwrap();
  g.release();done(receipt);until(||h.snapshot().successor_pending.is_none());
 }else if case=="d22-source-mutation"{
  until(||run.reached_checkpoint.load(Ordering::Acquire)==2);
  let path=run.fixtures.join(names[1]);let mut b=fs::read(&path).unwrap();let last=b.len()-1;b[last]^=1;fs::write(path,b).unwrap();run.release();
  until(||ns(&n).prepared.failure.is_some());assert_eq!(ns(&n).prepared.failure,Some(PreparationError::PreparedMetadataChanged));
 }else{
  until(||ns(&n).prepared.state==PreparedState::Armed||ns(&n).prepared.failure.is_some());assert_eq!(ns(&n).prepared.state,PreparedState::Armed);
  match case.as_str(){
   "d22-remove"=>{command(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:ids[1]});command(&h,SessionCommand::Resume);until(||ns(&n).state==PlaybackState::Ended);assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,ids[0]);},
   "d22-replace"=>{command(&h,SessionCommand::Reorder{expected_revision:h.snapshot().queue_revision,order:vec![ids[0],ids[2],ids[1]]});done(h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap());until(||ns(&n).prepared.state==PreparedState::Armed);command(&h,SessionCommand::Resume);until(||ns(&n).state==PlaybackState::Ended&&h.snapshot().accepted.as_ref().is_some_and(|a|a.entry.id==ids[1]));},
   "d22-stop-ready"=>command(&h,SessionCommand::Stop),_=>panic!("case")
  }
 }
 let snapshot=ns(&n);assert_eq!(snapshot.prepared.counters.committed,u64::from(case=="d22-replace"));fs::write(run.out.join("race-result.txt"),format!("elapsed_ns={}\n{snapshot:#?}\n{:#?}",at.elapsed().as_nanos(),h.snapshot())).unwrap();
 command(&h,SessionCommand::Stop);host.shutdown().unwrap();let f=host.final_native();assert_eq!(f.diagnostic.owners,[0;7]);assert_eq!(f.local_io_workers,0);
 if case=="d22-replace"{save(&run,&[names[0],names[2],names[1]],None,true);}else if case=="d22-remove"{save(&run,&[names[0]],None,false);}
 drop((h,n,host,reader,lib,shared,batch));assert!(weak.upgrade().is_none());hooks.release();drop(hooks);assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),initial_fd);run.release();
}
