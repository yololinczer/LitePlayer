//! Actual Adapter + Slint lifecycle, no UI-issued security or preparation grant.
use crate::{adapter::*,ui::UserInterface};
use liteplayer_library::{Library,Cancellation,Sort};
use liteplayer_core::PlaybackState;
use std::{fs,path::PathBuf,time::{Duration,Instant},thread};
fn until(label:&str,bridge:&Bridge,mut f:impl FnMut()->bool){let start=Instant::now();while !f(){assert!(start.elapsed()<Duration::from_secs(15),"{label}: {:#?}",bridge.snapshot());thread::sleep(Duration::from_millis(1));}}
fn media(root:&std::path::Path)->usize{fs::read_dir("/proc/self/fd").unwrap().flatten().filter_map(|f|fs::read_link(f.path()).ok()).filter(|p|p.starts_with(root)&&p.extension().is_some_and(|e|e=="m4a")).count()}
#[test]
#[ignore="owned private daemon; Slint testing backend"]
fn d2_adapter_lifecycle(){
    i_slint_backend_testing::init_no_event_loop();
    let dir=PathBuf::from(std::env::var_os("D2_APP_DIR").unwrap());let music=dir.join("music");fs::create_dir_all(&music).unwrap();
    let fixture=PathBuf::from(std::env::var_os("D2_APP_FIXTURE").unwrap());
    for i in 0..64{fs::copy(&fixture,music.join(format!("{i:03}.m4a"))).unwrap();}
    let before=fs::read_dir("/proc/self/fd").unwrap().count();
    let db=dir.join("library.db");let mut lib=Library::open(&db).unwrap();let root=lib.add_root(&music).unwrap();lib.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut reader=lib.reader().unwrap();let revision=reader.revision().unwrap();let rows=reader.page(Sort::Title,100,None).unwrap().rows;assert_eq!(rows.len(),64);
    let mut app=Application::start(db).unwrap();let bridge=app.bridge.clone();until("ready",&bridge,||bridge.snapshot().ready);
    for (i,item) in rows.into_iter().enumerate(){
        let began=Instant::now();
        'admission: loop {
            bridge.report_error(String::new());
            bridge.send(Command::Select{item:item.clone(),revision,action:LibraryAction::Append}).unwrap();
            loop {
                let p=bridge.snapshot();
                if p.session.order.len()==i+1 {break 'admission;}
                assert!(began.elapsed()<Duration::from_secs(15),"admission: {p:#?}");
                if p.error.contains("Queue transaction pending") {break;}
                assert!(p.error.is_empty(),"admission: {}",p.error);
                thread::sleep(Duration::from_millis(1));
            }
        }
    }
    assert_eq!(media(&music),0,"Adapter sources map must hold no queue pins");
    let mut ui=UserInterface::new(bridge.clone());ui.show().unwrap();ui.hide().unwrap();ui.release().unwrap();assert!(ui.window.is_none());
    bridge.send(Command::Resume).unwrap();until("first PCM",&bridge,||bridge.snapshot().session.accepted.is_some());
    bridge.send(Command::Pause).unwrap();until("pause",&bridge,||bridge.snapshot().session.transport==PlaybackState::Paused);assert_eq!(media(&music),2);
    let generation=bridge.snapshot().session.native_generation;
    ui.show().unwrap();ui.hide().unwrap();ui.release().unwrap();assert_eq!(bridge.snapshot().session.native_generation,generation);assert_eq!(media(&music),2);
    bridge.send(Command::Resume).unwrap();until("resume",&bridge,||bridge.snapshot().session.transport==PlaybackState::Playing);ui.show().unwrap();ui.release().unwrap();
    bridge.send(Command::Stop).unwrap();until("stop/release",&bridge,||bridge.snapshot().session.transport==PlaybackState::Closed&&media(&music)==0);assert_eq!(bridge.snapshot().session.order.len(),64);
    app.join().unwrap();assert!(bridge.snapshot().retired);drop((app,bridge,ui,lib,reader));assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),before);
    fs::write(dir.join("result.json"),"{\"admitted_media_fd\":0,\"playing_media_fd\":2,\"paused_media_fd\":2,\"stopped_media_fd\":0,\"queue\":64,\"actual_adapter\":true,\"slint_released\":true,\"prepared_ui_handoff\":\"NOT_QUALIFIED\"}\n").unwrap();
}
#[test]
#[ignore="100k real-source producer-cache lifetime qualification"]
fn d2_adapter_index_retention(){
    use liteplayer_library::d1_research::index::{self,Mode,Policy};
    use liteplayer_runtime::application::*;
    use std::{collections::BTreeMap,sync::Arc};
    let dir=PathBuf::from(std::env::var_os("D2_APP_DIR").unwrap());
    let db=PathBuf::from(std::env::var_os("D2_CORPUS_DB").unwrap());
    let before=fs::read_dir("/proc/self/fd").unwrap().count();
    let (inputs,_)=index::load(&db,100_000,0).unwrap();assert_eq!(inputs.len(),100_000);
    let (batch,_)=index::build(inputs,100_000,Mode::Arena,Policy::R1,0,false).unwrap();
    let metrics=batch.snapshot().metrics();let weak=Arc::downgrade(batch.snapshot());let id=QueueEntryId::new([249;16]).unwrap();
    let source=ColdSource::new(batch.snapshot().clone(),batch.key_at(0).unwrap(),id).unwrap();drop(batch);
    let mut sources=BTreeMap::from([(id,SessionSource::ColdBoundLocal(source))]);
    let mut snapshot=SessionSnapshot::default();snapshot.undo_retained=vec![id];
    fs::write(dir.join("memory-before.txt"),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    crate::adapter::d2_detach_undo_sources(&snapshot,&mut sources);
    assert!(weak.upgrade().is_none(),"producer cache retained a 100k-source generation");
    fs::write(dir.join("memory-after.txt"),fs::read_to_string("/proc/self/smaps_rollup").unwrap()).unwrap();
    assert!(matches!(sources.get(&id),Some(SessionSource::ColdBoundLocal(_))));
    assert_eq!(fs::read_dir("/proc/self/fd").unwrap().count(),before);
    fs::write(dir.join("result.json"),format!("{{\"real_sources_before\":100000,\"source_table_generations_after\":0,\"detached_records\":1,\"media_fd\":0,\"index\":{metrics}}}\n")).unwrap();
}
