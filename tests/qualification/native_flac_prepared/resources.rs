//! Native resource observations, not an extrapolation from struct sizes.
use super::*;
use crate::{application::*, *};
use liteplayer_library::{Library,Cancellation,Sort,d1_research::index::{self,Mode,Policy}};
use std::io::Write;
fn done(r:CommandReceipt){assert_eq!(r.wait_timeout(Duration::from_secs(20)).outcome,Some(CommandOutcome::Completed));}
fn command(h:&SessionHandle,c:SessionCommand){done(h.submit(c).unwrap());}
fn sample(run:&QualificationRun,h:&SessionHandle,n:&PlaybackHandle,phase:&str){
    fs::write(run.out.join("phase.txt"),phase).unwrap();
    let s=h.snapshot();let native=n.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(Duration::from_secs(20)).unwrap().unwrap();
    let paths:Vec<_>=fs::read_dir("/proc/self/fd").unwrap().flatten().filter_map(|f|fs::read_link(f.path()).ok()).collect();
    let media=paths.iter().filter(|p|p.starts_with(&run.fixtures)&&p.extension().is_some_and(|e|e=="m4a"||e=="flac")).count();
    let roots=paths.iter().filter(|p|**p==run.fixtures.join("media")).count();
    let mut f=fs::OpenOptions::new().create(true).append(true).open(run.out.join("resources.jsonl")).unwrap();
    writeln!(f,"{{\"phase\":\"{phase}\",\"total_fd\":{},\"media_fd\":{media},\"root_fd\":{roots},\"tasks\":{},\"undo_charged_bytes\":{},\"undo_depth\":{},\"local_workers\":{},\"prepared_actors\":{}}}",paths.len(),fs::read_dir("/proc/self/task").unwrap().count(),s.undo.retained_bytes,s.undo.depth,native.local_io_workers,native.prepared.media_actors).unwrap();
    fs::write(run.out.join(format!("memory-{phase}.txt")),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    fs::write(run.out.join(format!("snapshot-{phase}.txt")),format!("{s:#?}\n{native:#?}")).unwrap();
}
#[test]
#[ignore="owned private daemon and external watchdog"]
fn d22_resources(){
    let case=std::env::var("RCG01_CASE").unwrap().strip_prefix("d22-").unwrap().to_owned();let parts:Vec<_>=case.split('-').collect();let cold=parts[0]=="cold";let count:usize=parts[1].parse().unwrap();
    let run=QualificationRun::load().unwrap();
    let initial_fd=fs::read_dir("/proc/self/fd").unwrap().count();let initial_tasks=fs::read_dir("/proc/self/task").unwrap().count();
    fs::create_dir(run.fixtures.join("media")).unwrap();
    for i in 0..count {fs::copy(run.fixtures.join("16-48000-stereo.flac"),run.fixtures.join(format!("media/{i:03}.flac"))).unwrap();}
    let mut lib=Library::open(run.out.join("library.db")).unwrap();let root=lib.add_root(run.fixtures.join("media")).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();
    let mut reader=lib.reader().unwrap();let rev=reader.revision().unwrap();let mut cursor=None;let mut rows=Vec::new();
    loop{let page=reader.page(Sort::Title,100,cursor.as_ref()).unwrap();rows.extend(page.rows);cursor=page.next;if cursor.is_none(){break;}}
    assert_eq!(rows.len(),count);
    let mut shared=None;let mut inputs=Vec::new();
    for row in &rows{let c=reader.d1_select(row.id,rev,shared.clone()).unwrap();shared=Some(c.authority());inputs.push(c);}
    let (batch,_)=index::build(inputs,count,Mode::Arena,Policy::R1,0,false).unwrap();let weak=Arc::downgrade(batch.snapshot());
    fs::write(run.out.join("index-metrics.json"),batch.snapshot().metrics().to_string()).unwrap();
    let sources:Vec<_>=if cold{(0..count).map(|i|SessionSource::ColdBoundLocal(ColdSource::new(batch.snapshot().clone(),batch.key_at(i).unwrap(),QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap())).collect()}else{rows.iter().enumerate().map(|(i,row)|{
        let auth=reader.authorize(row.id,rev,&Cancellation::default()).unwrap();let (e,p)=auth.queue_source(QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();SessionSource::BoundLocal(ResolvedLocalSource::new(e,p).unwrap())
    }).collect()};
    let ids:Vec<_>=sources.iter().map(|s|s.entry().id).collect();let mut generation_weak=weak.clone();drop(batch);
    let hooks=crate::tests::application_hooks(run.clone());let mut host=SessionHost::new().unwrap();let h=host.handle();let n=host.native_handle();
    done(h.replace_sources(0,sources).unwrap());sample(&run,&h,&n,"admitted");
    command(&h,SessionCommand::PlayOccurrence{expected_revision:1,occurrence:ids[0]});sample(&run,&h,&n,"playing");
    command(&h,SessionCommand::Pause);sample(&run,&h,&n,"paused");
    done(h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap());
    let began=Instant::now();loop {
        let s=n.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(Duration::from_secs(20)).unwrap().unwrap();
        assert!(s.failure.is_none(),"{s:?}");if s.prepared.state==PreparedState::Armed {break;}assert!(began.elapsed()<Duration::from_secs(20),"{s:?}");std::thread::sleep(Duration::from_millis(1));
    }
    sample(&run,&h,&n,"prepared");
    command(&h,SessionCommand::Stop);sample(&run,&h,&n,"stop-prepared");
    command(&h,SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:ids[0]});
    command(&h,SessionCommand::Resume);
    let long=parts.get(2)==Some(&"longrun");let iterations=if long{100}else{6};let began=Instant::now();let mut eof_count=0;let mut generations=1;
    for i in 0..iterations {
        command(&h,SessionCommand::Next);assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,ids[1]);sample(&run,&h,&n,&format!("next-{i}"));
        command(&h,SessionCommand::Previous);assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id,ids[0]);
        if long && i%10==9 {
            command(&h,SessionCommand::Pause);command(&h,SessionCommand::Resume);
            command(&h,SessionCommand::Stop);
            let mut inputs=Vec::new();for row in &rows{inputs.push(reader.d1_select(row.id,rev,shared.clone()).unwrap());}
            let (next,_)=index::build(inputs,count,Mode::Arena,Policy::R1,0,false).unwrap();
            let all:Vec<_>=(0..count).map(|j|SessionSource::ColdBoundLocal(ColdSource::new(next.snapshot().clone(),next.key_at(j).unwrap(),ids[j]).unwrap())).collect();
            done(h.replace_sources(h.snapshot().queue_revision,vec![all[0].clone()]).unwrap());
            assert!(generation_weak.upgrade().is_none());generation_weak=Arc::downgrade(next.snapshot());generations+=1;
            command(&h,SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:ids[0]});
            let eof_before=h.snapshot().logical_exits;let generation=h.snapshot().native_generation;let start=Instant::now();loop{if h.snapshot().transport==PlaybackState::Ended{break;}assert!(start.elapsed()<Duration::from_secs(10));std::thread::sleep(Duration::from_millis(1));}assert_eq!(h.snapshot().logical_exits,eof_before+1);assert_eq!(h.snapshot().native_generation,generation);eof_count+=1;
            done(h.replace_sources(h.snapshot().queue_revision,all).unwrap());drop(next);
            command(&h,SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:ids[0]});
            sample(&run,&h,&n,&format!("generation-{generations}"));
        }
    }
    fs::write(run.out.join("transitions.json"),format!("{{\"manual_transitions\":{},\"natural_eof\":{eof_count},\"source_table_generations\":{generations},\"elapsed_s\":{},\"multi_hour_soak\":false}}",iterations*2,began.elapsed().as_secs_f64())).unwrap();
    command(&h,SessionCommand::Pause);
    command(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:*ids.last().unwrap()});sample(&run,&h,&n,"undo-retained");
    let s=h.snapshot();done(h.undo(s.queue_revision,s.undo.token.unwrap()).unwrap());sample(&run,&h,&n,"undo-consumed");
    command(&h,SessionCommand::Stop);sample(&run,&h,&n,"stopped");
    assert_eq!(h.snapshot().order.len(),count);
    host.shutdown().unwrap();let final_native=host.final_native();assert_eq!(final_native.diagnostic.owners,[0;7]);assert_eq!(final_native.local_io_workers,0);assert!(final_native.worker_done);
    fs::write(run.out.join("shutdown.txt"),format!("{final_native:#?}")).unwrap();
    let source_counts=liteplayer_ffmpeg::source_counters();let decoder_counts=liteplayer_ffmpeg::decoder_context_counters();assert_eq!(source_counts[0],source_counts[1]);assert_eq!(source_counts[2],source_counts[3]);assert_eq!(source_counts[10],source_counts[11]);assert_eq!(decoder_counts[0],decoder_counts[1]);
    let trace=run.trace.lock().unwrap().take().unwrap();assert!(!trace.overflow);assert_eq!(trace.rejected_buffers,0);assert!(trace.spans[..trace.span_count].iter().all(|s|s.silence==0));
    fs::write(run.out.join("cleanup.json"),format!("{{\"source_open_close\":{source_counts:?},\"decoder_create_destroy\":{decoder_counts:?},\"trace_overflow\":false,\"accepted_silence_frames\":0,\"native_owners\":[0,0,0,0,0,0,0],\"authorization_workers_after_shutdown\":0,\"logical_exits\":{}}}",h.snapshot().logical_exits)).unwrap();
    drop((n,h,host,hooks,lib,reader,shared));
    assert!(weak.upgrade().is_none());assert!(generation_weak.upgrade().is_none());
    assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),initial_fd);
    assert_eq!(fs::read_dir("/proc/self/task").unwrap().count(),initial_tasks);
}
