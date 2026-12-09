//! A large immutable context attached to the real owner, without raising queue cap.
use super::*;
use crate::{application::*, *};
use liteplayer_library::d1_research::index::{self,Mode,Policy};
fn done(r:CommandReceipt){assert_eq!(r.wait_timeout(Duration::from_secs(20)).outcome,Some(CommandOutcome::Completed));}
#[test]
#[ignore="private server, existing real corpus and external watchdog"]
fn d2_scale(){
    let run=QualificationRun::load().unwrap();let case=std::env::var("RCG01_CASE").unwrap();let args:Vec<_>=case.split('-').collect();let n:usize=args[1].parse().unwrap();let kind=args[2];
    let db=std::path::PathBuf::from(std::env::var("D2_CORPUS_DB").unwrap());
    let initial_fd=fs::read_dir("/proc/self/fd").unwrap().count();
    let unique=match kind{"distinct"=>n,"mixed"=>n/4,"same"=>1,_=>panic!("kind")};
    let started=Instant::now();let (inputs,timing)=index::load(&db,unique,0).unwrap();assert_eq!(inputs.len(),unique);
    let (batch,_)=index::build(inputs,n,Mode::Arena,Policy::R1,0,false).unwrap();let weak=Arc::downgrade(batch.snapshot());
    fs::write(run.out.join("context.json"),format!("{{\"logical_references\":{n},\"actual_distinct_sources\":{unique},\"native_admitted\":1,\"native_100k\":\"NOT_QUALIFIED\",\"build_ns\":{},\"index\":{},\"selection\":{timing}}}",started.elapsed().as_nanos(),batch.snapshot().metrics())).unwrap();
    let id=QueueEntryId::new([251;16]).unwrap();let cold=ColdSource::new(batch.snapshot().clone(),batch.key_at(0).unwrap(),id).unwrap();
    let detached=cold.extracted().unwrap();let extracted_bytes=detached.metadata_bytes();drop(detached);
    fs::write(run.out.join("memory-table.txt"),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    drop(batch);
    let hooks=crate::tests::application_hooks(run.clone());let mut host=SessionHost::new().unwrap();let h=host.handle();let native=host.native_handle();
    done(h.replace_sources(0,vec![SessionSource::ColdBoundLocal(cold)]).unwrap());
    fs::write(run.out.join("memory-native-with-table.txt"),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    done(h.submit(SessionCommand::RemoveOccurrence{expected_revision:1,occurrence:id}).unwrap());
    let state=h.snapshot();assert_eq!(state.undo.depth,1);assert!(state.undo.retained_bytes<64*1024);assert!(weak.upgrade().is_none(),"Undo must not retain the old table");
    fs::write(run.out.join("memory-undo-only.txt"),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    fs::write(run.out.join("undo.json"),format!("{{\"charged_bytes\":{},\"extracted_metadata_bytes\":{extracted_bytes},\"retained_source_table_generations\":0,\"retained_media_fd\":0,\"strict_fence\":true}}",state.undo.retained_bytes)).unwrap();
    done(h.undo(state.queue_revision,state.undo.token.unwrap()).unwrap());
    done(h.submit(SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:id}).unwrap());
    let active=h.snapshot();assert_eq!(active.accepted.as_ref().unwrap().entry.id,id);
    done(h.submit(SessionCommand::Stop).unwrap());host.shutdown().unwrap();
    fs::write(run.out.join("final-native.txt"),format!("{:#?}",host.final_native())).unwrap();
    drop((h,native,host,hooks));assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),initial_fd);
}
