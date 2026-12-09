//! Observation-only resource harness for the original dirty runtime.
use super::*;
use crate::{application::*,*};
use liteplayer_library::{Library,Cancellation,Sort};
fn done(r:CommandReceipt){assert_eq!(r.wait_timeout(Duration::from_secs(20)).outcome,Some(CommandOutcome::Completed));}
fn sample(run:&QualificationRun,h:&SessionHandle,n:&PlaybackHandle,phase:&str){
    use std::io::Write;
    fs::write(run.out.join("phase.txt"),phase).unwrap();
    let paths:Vec<_>=fs::read_dir("/proc/self/fd").unwrap().flatten().filter_map(|f|fs::read_link(f.path()).ok()).collect();
    let media=paths.iter().filter(|p|p.starts_with(&run.fixtures)&&p.extension().is_some_and(|e|e=="m4a")).count();
    let roots=paths.iter().filter(|p|**p==run.fixtures.join("media")).count();
    let mut f=fs::OpenOptions::new().create(true).append(true).open(run.out.join("resources.jsonl")).unwrap();
    writeln!(f,"{{\"phase\":\"{phase}\",\"total_fd\":{},\"media_fd\":{media},\"root_fd\":{roots}}}",paths.len()).unwrap();
    fs::write(run.out.join(format!("memory-{phase}.txt")),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    let state=n.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(Duration::from_secs(20)).unwrap().unwrap();
    fs::write(run.out.join(format!("snapshot-{phase}.txt")),format!("{:#?}\n{state:#?}",h.snapshot())).unwrap();
}
#[test]
#[ignore="original dirty baseline; private owned daemon"]
fn d2_resources(){
    let case=std::env::var("RCG01_CASE").unwrap();let count:usize=case.split('-').nth(1).unwrap().parse().unwrap();let run=QualificationRun::load().unwrap();
    let before=fs::read_dir("/proc/self/fd").unwrap().count();let before_tasks=fs::read_dir("/proc/self/task").unwrap().count();
    let music=run.fixtures.join("media");fs::create_dir(&music).unwrap();for i in 0..count{fs::copy(run.fixtures.join("a-48000.m4a"),music.join(format!("{i:03}.m4a"))).unwrap();}
    let mut lib=Library::open(run.out.join("library.db")).unwrap();let root=lib.add_root(&music).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut r=lib.reader().unwrap();let rev=r.revision().unwrap();let mut cursor=None;let mut ids=Vec::new();
    loop{let page=r.page(Sort::Title,100,cursor.as_ref()).unwrap();ids.extend(page.rows.into_iter().map(|v|v.id));cursor=page.next;if cursor.is_none(){break;}}
    assert_eq!(ids.len(),count);
    let start=Instant::now();let sources:Vec<_>=ids.iter().enumerate().map(|(i,id)|{let a=r.authorize(*id,rev,&Cancellation::default()).unwrap();let (e,p)=a.queue_source(QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();SessionSource::BoundLocal(ResolvedLocalSource::new(e,p).unwrap())}).collect();
    fs::write(run.out.join("admission-materialization-ns.txt"),start.elapsed().as_nanos().to_string()).unwrap();
    let first=sources[0].entry().id;
    let hooks=crate::tests::application_hooks(run.clone());let mut host=SessionHost::new().unwrap();let h=host.handle();let n=host.native_handle();
    done(h.replace_sources(0,sources).unwrap());sample(&run,&h,&n,"admitted");
    done(h.submit(SessionCommand::PlayOccurrence{expected_revision:1,occurrence:first}).unwrap());sample(&run,&h,&n,"playing");
    done(h.submit(SessionCommand::Pause).unwrap());sample(&run,&h,&n,"paused");
    done(h.submit(SessionCommand::Stop).unwrap());sample(&run,&h,&n,"stopped");
    assert_eq!(h.snapshot().order.len(),count);host.shutdown().unwrap();drop((host,h,n,hooks,r,lib));
    assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),before);assert_eq!(fs::read_dir("/proc/self/task").unwrap().count(),before_tasks);
}
