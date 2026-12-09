//! Copy into the frozen runtime examples; ordinary public APIs, three real sources and strict-fence Undo.
use liteplayer_library::{Cancellation, Library, Sort};
use liteplayer_runtime::application::*;
use liteplayer_core::PlaybackState;
use std::{fs, os::unix::fs::symlink, path::Path, thread, time::{Duration, Instant}};

const WAIT:Duration=Duration::from_secs(10);
fn until(h:&SessionHandle,p:impl Fn(&SessionSnapshot)->bool)->SessionSnapshot {
    let at=Instant::now();loop {let s=h.snapshot();if p(&s){return s}
        assert!(at.elapsed()<WAIT,"native previous watchdog {s:?}");thread::sleep(Duration::from_millis(2));}
}
fn command(h:&SessionHandle,c:SessionCommand)->CommandOutcome {
    h.submit(c).unwrap().wait_timeout(WAIT).outcome.expect("command watchdog")
}
fn trace(out:&Path,label:&str,h:&SessionHandle) {fs::write(out.join(format!("{label}.txt")),format!("{:#?}",h.snapshot())).unwrap();}
fn c_leases()->usize {fs::read_dir("/proc/self/fd").unwrap().filter_map(|p|p.ok().and_then(|p|fs::read_link(p.path()).ok())).filter(|p|p.file_name().is_some_and(|n|n=="c.flac")).count()}
fn main() {
    let a=std::env::args().collect::<Vec<_>>();let mode=&a[1];let out=Path::new(&a[2]);let fixtures=Path::new(&a[3]);
    fs::create_dir_all(out.join("music")).unwrap();let music=out.join("music");
    fs::copy(fixtures.join("000.flac"),music.join("a.flac")).unwrap();
    fs::copy(fixtures.join("001.flac"),music.join("b.flac")).unwrap();
    fs::copy(fixtures.join("002.flac"),music.join("c.flac")).unwrap();
    let mut lib=Library::open(out.join("library.sqlite")).unwrap();let root=lib.add_root(&music).unwrap();
    lib.scan(root,&Cancellation::default(),false,|_|{}).unwrap();let rev=lib.revision().unwrap();let mut reader=lib.reader().unwrap();
    let items=reader.page(Sort::Title,100,None).unwrap().rows;assert_eq!(items.len(),3);
    let mut sources=Vec::new();let mut first=None;
    for item in items {
        let auth=reader.authorize(item.id,rev,&Cancellation::default()).unwrap();
        let is_first=auth.candidate().path.file_name().unwrap()=="a.flac";
        let id=QueueEntryId::new([if is_first {1}else if auth.candidate().path.file_name().unwrap()=="b.flac" {2}else{3};16]).unwrap();
        let (entry,pin)=auth.queue_source(id).unwrap();
        if is_first {first=Some((item.id,entry.clone(),pin.clone()));}
        sources.push(SessionSource::BoundLocal(ResolvedLocalSource::new(entry,pin).unwrap()));
    }
    sources.sort_by_key(|s|match s {SessionSource::BoundLocal(r)=>r.entry().id.bytes(),_=>unreachable!()});
    let (item,entry,pin)=first.unwrap();let second=QueueEntryId::new([2;16]).unwrap();
    let mut host=SessionHost::new().unwrap();let h=host.handle();
    assert_eq!(h.replace_sources(0,sources).unwrap().wait_timeout(WAIT).outcome,Some(CommandOutcome::Completed));
    assert_eq!(command(&h,SessionCommand::PlayOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:entry.id}),CommandOutcome::Completed);
    until(&h,|s|s.accepted.as_ref().is_some_and(|p|p.entry.id==entry.id)&&s.transport==PlaybackState::Playing&&s.position.is_some_and(|p|p.as_millis()>=100));
    trace(out,"playing-a",&h);
    assert_eq!(command(&h,SessionCommand::Next),CommandOutcome::Completed);
    until(&h,|s|s.accepted.as_ref().is_some_and(|p|p.entry.id==second)&&s.transport==PlaybackState::Playing&&s.position.is_some_and(|p|p.as_millis()>=100));
    trace(out,"playing-b-before-mutation",&h);
    assert_eq!(command(&h,SessionCommand::RemoveOccurrence{expected_revision:h.snapshot().queue_revision,occurrence:QueueEntryId::new([3;16]).unwrap()}),CommandOutcome::Completed);
    let saved=until(&h,|s|s.undo.token.is_some());let undo=saved.undo.token.unwrap();
    assert!(c_leases()>=1,"removed waiting source must be retained by Undo");
    trace(out,"undo-retains-removed-c",&h);
    let revision=h.snapshot().queue_revision;
    match mode.as_str() {
        "unchanged"=>{},
        "deleted"=>fs::remove_file(music.join("a.flac")).unwrap(),
        "replaced"|"identical-bytes-new-inode"=>{
            fs::copy(if mode=="replaced" {fixtures.join("001.flac")}else{fixtures.join("000.flac")},out.join("replacement.flac")).unwrap();
            fs::rename(out.join("replacement.flac"),music.join("a.flac")).unwrap();
        },
        "root-symlink"=>{fs::rename(&music,out.join("original-root")).unwrap();symlink(out.join("original-root"),&music).unwrap();},
        _=>panic!("unknown mode"),
    }
    let pin_allowed=pin.check().is_ok();let reauthorize_allowed=reader.authorize(item,rev,&Cancellation::default()).is_ok();
    let outcome=command(&h,SessionCommand::Previous);println!("previous_outcome\t{outcome:?}");
    let allowed=mode=="unchanged"||mode=="root-symlink";
    if allowed {
        assert_eq!(outcome,CommandOutcome::Completed);
        until(&h,|s|s.failure.is_none()&&s.accepted.as_ref().is_some_and(|p|p.entry.id==entry.id)&&s.transport==PlaybackState::Playing&&s.position.is_some_and(|p|p.as_millis()>=100));
    } else {
        until(&h,|s|s.failure.is_some()||matches!(outcome,CommandOutcome::Rejected(_)));
    }
    trace(out,"after-previous",&h);let final_state=h.snapshot();
    assert_eq!(final_state.queue_revision,revision);assert_eq!(final_state.order,vec![entry.id,second]);
    assert_eq!(pin_allowed,allowed);
    assert_eq!(reauthorize_allowed,mode=="unchanged");
    let undo_outcome=h.undo(revision,undo).unwrap().wait_timeout(WAIT).outcome.unwrap();
    assert_eq!(undo_outcome,CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged)));
    let at=Instant::now();while c_leases()!=0 {assert!(at.elapsed()<WAIT,"Undo source cleanup watchdog");thread::sleep(Duration::from_millis(2));}
    println!("undo_after_previous\t{undo_outcome:?}\nremoved_c_leases_after_fence\t{}",c_leases());
    println!("pin_allowed\t{pin_allowed}\nreauthorize_allowed\t{reauthorize_allowed}\nprevious_playable\t{allowed}\nfailure\t{:?}\nqueue_revision\t{revision}",final_state.failure);
    host.shutdown().unwrap();trace(out,"shutdown",&h);
    println!("status\tPASS_MECHANISM_NOT_PCM_OR_100K_QUALIFICATION");
}
