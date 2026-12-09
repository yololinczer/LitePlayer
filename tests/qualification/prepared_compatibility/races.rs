//! Real owner/LibraryReader/PinnedLocal/Grant/accepted-PCM experiment.
use super::*;
use crate::{application::*, *};
use liteplayer_library::{Library, Cancellation, Sort, d1_research::index::{self, Mode, Policy}};
use std::{thread, io::Write};
#[path="d2_seek_oracle.rs"]
mod seek_oracle;
#[path="d2_codec_oracle.rs"]
mod codec_oracle;
const WAIT:Duration=Duration::from_secs(20);
fn done(r:CommandReceipt)->CommandOutcome {r.wait_timeout(WAIT).outcome.expect("D2 command watchdog")}
fn ok(h:&SessionHandle,c:SessionCommand){assert_eq!(done(h.submit(c).unwrap()),CommandOutcome::Completed);}
fn ns(h:&PlaybackHandle)->Snapshot {h.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(WAIT).unwrap().unwrap()}
fn until(mut p:impl FnMut()->bool){let t=Instant::now();while !p(){assert!(t.elapsed()<WAIT,"D2 watchdog");thread::sleep(Duration::from_millis(1));}}
fn prepare(h:&SessionHandle){assert_eq!(done(h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap()),CommandOutcome::Completed);}
fn drain(sub:&mut Subscriber,events:&mut Vec<SessionEvent>){loop{let page=sub.poll(64).unwrap();if page.events.is_empty(){break;}sub.ack(page.through).unwrap();events.extend(page.events);}}
fn media_fds(root:&std::path::Path)->usize {fs::read_dir("/proc/self/fd").unwrap().flatten().filter_map(|f|fs::read_link(f.path()).ok()).filter(|p|p.starts_with(root)&&p.extension().is_some_and(|e|e=="m4a"||e=="flac"||e=="mp3")).count()}
fn sample(run:&QualificationRun,h:&SessionHandle,n:&PlaybackHandle,state:&str) {
    let s=h.snapshot();let native=ns(n);
    let mut f=fs::OpenOptions::new().create(true).append(true).open(run.out.join("resources.tsv")).unwrap();
    writeln!(f,"{state}\t{}\t{}\t{}\t{}\t{:?}\t{:?}",fs::read_dir("/proc/self/fd").unwrap().count(),media_fds(&run.fixtures),fs::read_dir("/proc/self/task").unwrap().count(),s.undo.retained_bytes,s.undo,native.prepared).unwrap();
    fs::write(run.out.join(format!("memory-{state}.txt")),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    fs::write(run.out.join(format!("snapshot-{state}.txt")),format!("{s:#?}\n{native:#?}")).unwrap();
}
struct Release(Arc<QualificationRun>,Arc<crate::tests::Hooks>);
impl Drop for Release{fn drop(&mut self){self.0.release();self.1.release();}}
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
#[test]
#[ignore="private owned PipeWire daemon and external watchdog"]
fn d21_late_mp3(){
    let actual_case=std::env::var("RCG01_CASE").unwrap();let case=if actual_case=="late-mp3-hash"{"adversarial-r2".to_owned()}else{assert_eq!(actual_case,"late-mp3-eof-hash");"adversarial-eof-r2".to_owned()};
    let run=QualificationRun::load().unwrap();
    let hooks=crate::tests::application_hooks(run.clone());let release=Release(run.clone(),hooks.clone());
    let initial_fd=fs::read_dir("/proc/self/fd").unwrap().count();
    let initial_tasks=fs::read_dir("/proc/self/task").unwrap().count();
    if case=="equalbytes" {for name in ["equal-a.m4a","equal-b.m4a"]{fs::copy(run.fixtures.join("a-48000.m4a"),run.fixtures.join(name)).unwrap();}}
    let mut lib=Library::open(run.out.join("library.db")).unwrap();
    let root=lib.add_root(&run.fixtures).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();
    let mut reader=lib.reader().unwrap();let revision=reader.revision().unwrap();
    let rows=reader.page(Sort::Title,100,None).unwrap().rows;
    let policy=if case.contains("r2"){Policy::R2}else{Policy::R1};
    let names=if case=="undo-warm-budget"{vec!["a-48000.m4a";10]}else if case=="seek-flac-near-eof"{vec!["16-48000-stereo.flac","b-44100.m4a"]}else if case=="replace-prepared"{vec!["a-48000.m4a","b-44100.m4a","a-44100.m4a"]}else if case=="flac-natural"||case=="flac-prepared"{vec!["16-48000-stereo.flac","24-44100-mono.flac"]}else if case=="flac-mp3-prepared"{vec!["16-48000-stereo.flac","cbr-48000-stereo.mp3"]}else if case=="mp3-natural"||case=="mp3-prepared"{vec!["cbr-48000-stereo.mp3","vbr-44100-stereo.mp3"]}else if case=="equalbytes"{vec!["equal-a.m4a","equal-b.m4a"]}else if case.starts_with("adversarial-"){vec!["a-44100.m4a","a-48000.m4a","b-44100.m4a","cbr-48000-stereo.mp3"]}else if case=="duplicate"{vec!["a-48000.m4a","a-48000.m4a"]}else if case=="short"{vec!["tiny-44100.m4a","b-44100.m4a"]}else{vec!["a-48000.m4a","b-44100.m4a"]};
    let mut inputs=Vec::new();let mut shared=None;
    for name in &names {
        let row=rows.iter().find(|row|reader.resolve(row.id,revision).is_ok_and(|c|c.path.file_name().unwrap()==*name)).expect("named real library item");
        let c=reader.d1_select(row.id,revision,shared.clone()).unwrap();shared=Some(c.authority());inputs.push(c);
    }
    let (batch,_)=index::build(inputs,names.len(),Mode::Arena,policy,0,false).unwrap();
    let table=batch.snapshot().clone();
    let sources:Vec<_>=(0..names.len()).map(|i|{
        let cold=ColdSource::new(table.clone(),batch.key_at(i).unwrap(),QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();
        if case=="missing-warm-lease" {
            let candidate=table.reconstruct(batch.key_at(i).unwrap()).unwrap();let auth=reader.authorize(candidate.candidate().item,revision,&Cancellation::default()).unwrap();let (e,p)=auth.queue_source(cold.entry.id).unwrap();SessionSource::BoundLocal(ResolvedLocalSource::new(e,p).unwrap())
        }else{SessionSource::ColdBoundLocal(cold)}
    }).collect();
    let all_entries:Vec<_>=sources.iter().map(|s|s.entry().clone()).collect();
    let a=sources[0].entry().clone();let b=sources[1].entry().clone();
    if case=="equalbytes" {assert_eq!(table.len(),2);assert_eq!(a.representation,b.representation);assert_ne!(a.canonical,b.canonical);assert_ne!(a.selected,b.selected);}
    let table_weak=Arc::downgrade(&table);
    fs::write(run.out.join("index-metrics.json"),table.metrics().to_string()).unwrap();
    let mut host=SessionHost::new().unwrap();let h=host.handle();let n=host.native_handle();
    let mut sub=h.subscribe_from(0);let mut events=Vec::new();
    assert_eq!(done(h.replace_sources(0,sources).unwrap()),CommandOutcome::Completed);
    assert_eq!(media_fds(&run.fixtures),if case=="missing-warm-lease"{2}else{0},"typed admission resource ownership");
    sample(&run,&h,&n,"admitted");
    let first_path=run.fixtures.join(names[0]);
    if case.starts_with("reject-") {
        match case.as_str(){
            "reject-delete"=>fs::remove_file(&first_path).unwrap(),
            "reject-inode"|"reject-rescan-r2"=>{let tmp=run.fixtures.join("replacement");fs::copy(&first_path,&tmp).unwrap();fs::rename(tmp,&first_path).unwrap();if case=="reject-rescan-r2"{lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();}},
            "reject-bytes"=>{let mut bytes=fs::read(&first_path).unwrap();bytes[0]^=1;fs::write(&first_path,bytes).unwrap();},
            "reject-root-symlink"=>{let renamed=run.fixtures.with_file_name("original-fixtures");fs::rename(&run.fixtures,&renamed).unwrap();std::os::unix::fs::symlink(renamed,&run.fixtures).unwrap();},
            "reject-downgrade"=>assert_eq!(done(h.replace_sources(1,vec![SessionSource::Local(a.clone())]).unwrap()),CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource))),
            "reject-namespace"=>{
                let (other,_)=index::build(vec![table.reconstruct(batch.key_at(0).unwrap()).unwrap()],1,Mode::Arena,policy,0,false).unwrap();
                assert!(ColdSource::new(table.clone(),other.key_at(0).unwrap(),a.id).is_err());
                table.retire();
            },
            _=>panic!("unknown rejection"),
        }
        if case!="reject-downgrade" {
            let outcome=done(h.submit(SessionCommand::PlayOccurrence{expected_revision:1,occurrence:a.id}).unwrap());
            fs::write(run.out.join("rejection.txt"),format!("{outcome:?}\n{:#?}",h.snapshot())).unwrap();
            assert!(matches!(outcome,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource))));
        }
        host.shutdown().unwrap();drop((sub,h,n,host,reader,lib,shared,table,batch,release,hooks));
        assert!(table_weak.upgrade().is_none());assert_eq!(media_fds(&run.fixtures),0);return;
    }
    if case=="r1-rescan"||case=="r2-rescan" {
        lib.set_override(rows[0].id,liteplayer_library::OverrideField::Title,Some("revision only")).unwrap();
    }
    let start=Instant::now();
    let gate=if case=="stop-auth"{Some(Gate::install("d2_before_send"))}else{None};
    let play=h.submit(SessionCommand::PlayOccurrence{expected_revision:1,occurrence:a.id}).unwrap();
    if let Some(g)=&gate {
        g.reached();sample(&run,&h,&n,"authorized-held");ok(&h,SessionCommand::Stop);g.release();
        until(||media_fds(&run.fixtures)==0);assert!(matches!(done(play),CommandOutcome::Superseded{..}));
        assert!(h.snapshot().accepted.is_none());host.shutdown().unwrap();drop((sub,h,n,host,reader,lib,shared,table,batch,release,hooks));
        assert!(table_weak.upgrade().is_none());return;
    }
    let outcome=done(play);
    if case=="r1-rescan" {
        assert_eq!(outcome,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));
        assert!(h.snapshot().pending.is_none());assert_eq!(media_fds(&run.fixtures),0);
        host.shutdown().unwrap();drop((h,n,reader,lib,shared,table,batch));
        assert!(table_weak.upgrade().is_none());return;
    }
    assert_eq!(outcome,CommandOutcome::Completed);
    let first=start.elapsed().as_nanos();
    until(||ns(&n).prepared.active.is_some());
    sample(&run,&h,&n,"playing");
    let mut segments=vec![(names[0],false)];let mut switches=0;
    match case.as_str(){
        "prepared-digest-rejected"=>{
            let record=table.reconstruct(batch.key_at(1).unwrap()).unwrap();
            let auth=reader.authorize(record.candidate().item,reader.revision().unwrap(),&Cancellation::default()).unwrap();
            let (entry,pin)=auth.queue_source(b.id).unwrap();assert_eq!(entry,b);drop(auth);
            let mut target=SourceIdentity{canonical:b.canonical.bytes(),queue_entry:b.id.bytes(),selected:b.selected.bytes(),representation:b.representation.bytes()};target.representation[0]^=1;
            let source=SourceSpec::PinnedLocal(pin);
            let outcome=crate::control::d2_validate_pin(&source,target);drop(source);
            assert!(matches!(outcome,Err(RuntimeError::Preparation(PreparationError::InvalidIdentity))));
            fs::write(run.out.join("native-validation.json"),"{\"wrong_digest\":\"InvalidIdentity\",\"scope\":\"shared native validator, before Grant\"}").unwrap();
            assert_eq!(ns(&n).prepared.counters.requests,0);assert!(h.snapshot().successor_pending.is_none());
        },
        "missing-warm-lease"=>{
            assert_eq!(done(h.qualification_message(Message::D2ForgetWarmLease(b.id)).unwrap()),CommandOutcome::Completed);
            assert_eq!(done(h.submit(SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:b.id}).unwrap()),CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,a.id);assert!(h.snapshot().pending.is_none());
        },
        "natural"|"r2-rescan"|"short"|"flac-natural"|"mp3-natural"=>{
            until(||h.snapshot().accepted.as_ref().is_some_and(|x|x.entry.id==b.id)&&ns(&n).state==PlaybackState::Ended);
            segments=vec![(names[0],true),(names[1],true)];
        },
        "prepared"|"delayed-prepared"|"auto-prepared"|"duplicate"|"equalbytes"|"ui-release"|"seek-near-eof"|"seek-flac-near-eof"=>{
            ok(&h,SessionCommand::Pause);
            if case.starts_with("seek-") {assert_eq!(done(h.seek(liteplayer_core::MediaPosition::from_nanos(if case=="seek-flac-near-eof"{340_000_000}else{1_100_000_000}).unwrap()).unwrap()),CommandOutcome::Completed);}
            let delay=if case=="delayed-prepared"{Some(Gate::install("before_publish"))}else{None};
            if case!="auto-prepared"{prepare(&h);}
            if let Some(g)=delay {g.reached();thread::sleep(Duration::from_millis(30));g.release();}
            until(||matches!(ns(&n).prepared.state,PreparedState::Armed));
            sample(&run,&h,&n,"prepared");
            if case=="ui-release" {drop(sub);sub=h.subscribe_from(h.snapshot().sequence);}
            ok(&h,SessionCommand::Resume);
            until(||h.snapshot().accepted.as_ref().is_some_and(|x|x.entry.id==b.id)&&ns(&n).state==PlaybackState::Ended);
            segments=vec![(names[0],true),(names[1],true)];switches=1;
        },
        "remove-prepared"|"replace-prepared"=>{
            ok(&h,SessionCommand::Pause);prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);
            if case=="replace-prepared" {
                ok(&h,SessionCommand::Reorder{expected_revision:h.snapshot().queue_revision,order:vec![a.id,all_entries[2].id,b.id]});
                prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);ok(&h,SessionCommand::Resume);
                until(||h.snapshot().accepted.as_ref().is_some_and(|x|x.entry.id==b.id)&&ns(&n).state==PlaybackState::Ended);
                segments=vec![(names[0],true),(names[2],true),(names[1],true)];switches=1;
            }else{
            ok(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:b.id});
            assert_ne!(h.snapshot().next_occurrence,Some(b.id));
            ok(&h,SessionCommand::Resume);until(||ns(&n).state==PlaybackState::Ended);
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,a.id);segments=vec![(names[0],true)];
            }
        },
        "stop-prepared"=>{
            ok(&h,SessionCommand::Pause);prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);ok(&h,SessionCommand::Stop);
            until(||media_fds(&run.fixtures)==0);sample(&run,&h,&n,"stopped");
            assert_eq!(h.snapshot().order,vec![a.id,b.id]);
        },
        "previous"=>{
            ok(&h,SessionCommand::Next);segments.push((names[1],false));
            ok(&h,SessionCommand::Previous);segments.push((names[0],false));
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,a.id);
        },
        name if name.starts_with("previous-")=>{
            ok(&h,SessionCommand::Next);segments.push((names[1],false));ok(&h,SessionCommand::Pause);
            let path=run.fixtures.join(names[0]);let original=fs::read(&path).unwrap();
            match name {
                "previous-delete"=>fs::remove_file(&path).unwrap(),
                "previous-bytes"=>fs::write(&path,b"changed original bytes").unwrap(),
                "previous-inode"=>{let tmp=run.fixtures.join("replacement");fs::write(&tmp,&original).unwrap();fs::rename(tmp,&path).unwrap();},
                "previous-rescan-r1"|"previous-rescan-r2"=>{lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();assert_ne!(lib.revision().unwrap(),revision);},
                "previous-root-symlink"=>{let renamed=run.fixtures.with_file_name("original-fixtures");fs::rename(&run.fixtures,&renamed).unwrap();std::os::unix::fs::symlink(renamed,&run.fixtures).unwrap();},
                "previous-stop"=>ok(&h,SessionCommand::Stop),
                _=>panic!("unknown Previous case"),
            }
            let result=done(h.submit(SessionCommand::Previous).unwrap());
            fs::write(run.out.join("previous-result.txt"),format!("{result:#?}\n{:#?}",h.snapshot())).unwrap();
            if matches!(name,"previous-stop"|"previous-rescan-r2") {
                assert_eq!(result,CommandOutcome::Completed);segments.push((names[0],false));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,a.id);
            }else{
                assert_eq!(result,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,b.id);
            }
            if matches!(name,"previous-delete"|"previous-bytes"|"previous-inode") {
                // Restore only the reference decoder input after the rejection;
                // no subsequent playback/authorization of A is attempted.
                fs::write(&path,&original).unwrap();
            }
        },
        "undo-cold"|"undo-warm"|"undo-retired-index"=>{
            ok(&h,SessionCommand::Pause);
            if case=="undo-retired-index" {
                table.retire();assert!(table.bind(batch.key_at(1).unwrap(),&mut reader,b.id,&Cancellation::default()).is_err());
            }
            if case=="undo-warm" {prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);}
            ok(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:b.id});
            sample(&run,&h,&n,"undo-retained");
            let snap=h.snapshot();let token=snap.undo.token.unwrap();
            assert_eq!(done(h.undo(snap.queue_revision,token).unwrap()),CommandOutcome::Completed);
            assert_eq!(h.snapshot().order,vec![a.id,b.id]);
            sample(&run,&h,&n,"undo-consumed");
            if case=="undo-retired-index" {ok(&h,SessionCommand::Next);segments.push((names[1],false));}
            if case=="undo-warm" {
                let trace=fs::read_to_string(std::env::var("D2_TRACE").unwrap()).unwrap();
                let records:Vec<serde_json::Value>=trace.lines().filter(|s|s.starts_with('{')).map(|s|serde_json::from_str(s).unwrap()).collect();
                let saved=records.iter().find(|v|v["event"]=="warm_source_saved").unwrap();let restored=records.iter().find(|v|v["event"]=="warm_source_restored").unwrap();assert_eq!(saved["result"],restored["result"],"exact original Arc<File>, not equivalent reopen");
                let renamed=run.fixtures.with_file_name("warm-original-fixtures");fs::rename(&run.fixtures,&renamed).unwrap();std::os::unix::fs::symlink(renamed,&run.fixtures).unwrap();
                // Fresh hardened authorization would reject this parent symlink.
                // The exact previously authorized pin preserves baseline warm rights.
                ok(&h,SessionCommand::Next);segments.push((names[1],false));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,b.id);
                sample(&run,&h,&n,"warm-restored-played");
            }
        },
        "undo-warm-budget"=>{
            ok(&h,SessionCommand::Pause);
            for i in 1..10 {
                prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);
                ok(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:all_entries[i].id});
                drain(&mut sub,&mut events);
                assert_eq!(h.snapshot().undo.depth,i.min(8));
                assert_eq!(media_fds(&run.fixtures),2+i.min(8),"actual independently authorized Undo pins");
            }
            sample(&run,&h,&n,"eight-warm-undo-pins");
            for _ in 0..8 {
                let s=h.snapshot();assert_eq!(done(h.undo(s.queue_revision,s.undo.token.unwrap()).unwrap()),CommandOutcome::Completed);
                drain(&mut sub,&mut events);
                assert_eq!(media_fds(&run.fixtures),10,"consume transfers exact pins into live restored sources");
            }
            assert_eq!(h.snapshot().undo.depth,0);assert_eq!(h.snapshot().order.len(),9);assert!(!h.snapshot().order.contains(&all_entries[1].id));
            sample(&run,&h,&n,"eight-exact-restored-pins");
            ok(&h,SessionCommand::Stop);assert_eq!(media_fds(&run.fixtures),8);
            sample(&run,&h,&n,"stop-exact-warm-retentions");
        },
        "adversarial-r2"|"adversarial-eof-r2"=>{
            // H -> A establishes real Previous history before B's preparation.
            ok(&h,SessionCommand::Next);segments.push((names[1],false));ok(&h,SessionCommand::Pause);
            prepare(&h);until(||ns(&n).prepared.state==PreparedState::Armed);
            sample(&run,&h,&n,"B-prepared");
            // Reorder is authoritative, revokes B, and creates a strict-fence Undo.
            ok(&h,SessionCommand::Reorder{expected_revision:h.snapshot().queue_revision,order:vec![all_entries[0].id,all_entries[1].id,all_entries[3].id,all_entries[2].id]});
            let old_undo=h.snapshot().undo.token.unwrap();
            let gate=Gate::install("hash_read");prepare(&h);gate.reached();sample(&run,&h,&n,"X-hash-held");
            lib.set_override(rows[0].id,liteplayer_library::OverrideField::Title,Some("during X hash")).unwrap();
            let x=run.fixtures.join(names[3]);let tmp=run.fixtures.join("replacement");fs::copy(&x,&tmp).unwrap();fs::rename(tmp,x).unwrap();
            if case=="adversarial-eof-r2" {
                ok(&h,SessionCommand::Resume);
                until(||ns(&n).state==PlaybackState::Ended && h.snapshot().logical_exits==2);
                segments[1].1=true;sample(&run,&h,&n,"A-EOF-before-Previous");
            }
            let exits_before=h.snapshot().logical_exits;
            let previous=h.submit(SessionCommand::Previous).unwrap();
            // The UI projection disappears while authorization is still blocked.
            drop(sub);sub=h.subscribe_from(h.snapshot().sequence);
            gate.release();assert_eq!(done(previous),CommandOutcome::Completed);
            let previous_index=if case=="adversarial-eof-r2"{1}else{0};segments.push((names[previous_index],false));
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,all_entries[previous_index].id);
            let undo=done(h.undo(h.snapshot().queue_revision,old_undo).unwrap());assert!(matches!(undo,CommandOutcome::Rejected(CommandRejection::Edit(_))));
            assert!(h.snapshot().successor_pending.is_none());
            if case=="adversarial-eof-r2"{assert_eq!(h.snapshot().logical_exits,exits_before,"no duplicate A EOF");}
            assert_eq!(ns(&n).prepared.counters.committed,0);
            sample(&run,&h,&n,"late-X-dropped");
        },
        "flac-prepared"|"flac-mp3-prepared"|"mp3-prepared"=>{
            ok(&h,SessionCommand::Pause);prepare(&h);
            until(||ns(&n).prepared.failure.is_some());
            let failure=ns(&n);fs::write(run.out.join("prepared-not-qualified.txt"),format!("{failure:#?}")).unwrap();
            assert_eq!(failure.prepared.failure,Some(PreparationError::PreparedLayoutUnsupported));
            assert_eq!(failure.prepared.counters.committed,0);
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,a.id);
            until(||h.snapshot().successor_pending.is_none());
        },
        _=>panic!("unknown D2 case {case}"),
    }
    sample(&run,&h,&n,"final");
    drain(&mut sub,&mut events);
    fs::write(run.out.join("shutdown.started"),b"shutdown").unwrap();
    host.shutdown().unwrap();let final_native=host.final_native();
    fs::write(run.out.join("shutdown.finished"),b"joined").unwrap();
    let reference_segments:Vec<_>=segments.iter().map(|(name,full)|(if name.starts_with("equal-"){"a-48000.m4a"}else{*name},*full)).collect();
    if case.starts_with("seek-") {seek_oracle::save(&run,&final_native);}else if case.starts_with("flac-")||case.starts_with("mp3-"){codec_oracle::save(&run,&final_native,&segments);}else{application_tests::save(&run,&final_native,&events,&reference_segments,switches);}
    fs::write(run.out.join("latency.json"),format!("{{\"selection_to_first_pcm_receipt_upper_ns\":{first}}}\n")).unwrap();
    drop((sub,h,n,host,reader,lib,shared,table,batch,release,hooks));
    until(||media_fds(&run.fixtures)==0);
    assert!(table_weak.upgrade().is_none(),"source generation leaked");
    assert_eq!(fs::read_dir("/proc/self/task").unwrap().count(),initial_tasks);
    assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),initial_fd);
}
