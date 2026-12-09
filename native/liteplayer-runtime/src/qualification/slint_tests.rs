//! Compile the exact product adapter/UI into the existing private oracle binary.
//! No new public authority injection or product PCM capture switch.
#[path = "../../../liteplayer-app/src/adapter.rs"]
mod adapter;
#[allow(dead_code)]
#[path = "../../examples/ae32_reference.rs"]
mod reference;
#[path = "../../../liteplayer-app/src/ui.rs"]
mod ui;
use super::*;
use crate::application::Retirement;
use liteplayer_library::{Cancellation, Library, OverrideField, Sort};
use slint::ComponentHandle;
use std::{
    cell::{Cell, RefCell},
    io::Write,
    rc::Rc,
};

#[test]
#[ignore = "RCG-07 real Slint/private PipeWire and independent PCM oracle"]
fn native_slint_vertical_slice() {
    let run = QualificationRun::load().unwrap();
    let file_text =
        std::env::var("RCG07_FILES").unwrap_or("a-48000.m4a,a-44100.m4a,b-48000.m4a".into());
    let files: Vec<_> = file_text.split(',').collect();
    assert_eq!(files.len(), 3);
    let names = ["Alpha", "Beta", "Gamma"];
    let music = run.fixtures.join("slint-music");
    fs::create_dir(&music).unwrap();
    for (file, name) in files.iter().zip(names) {
        let extension = file.rsplit('.').next().unwrap();
        fs::copy(
            run.fixtures.join(file),
            music.join(format!("{name}.{extension}")),
        )
        .unwrap();
        let reference_path = run.out.join(format!("{name}.reference.f32le"));
        let independent = run.fixtures.join(format!("{file}.reference.f32le"));
        if independent.exists() {
            fs::copy(independent, reference_path).unwrap();
        } else {
            reference::reference(
                run.fixtures.join(file).to_str().unwrap(),
                14695981039346656037,
                &mut fs::File::create(reference_path).unwrap(),
            )
            .unwrap();
        }
    }
    let mut lib = Library::open(run.out.join("library.db")).unwrap();
    let root = lib.add_root(&music).unwrap();
    assert!(
        lib.scan(root, &Cancellation::default(), false, |_| {})
            .unwrap()
            .completed
    );
    let rows = lib
        .reader()
        .unwrap()
        .page(Sort::Title, 100, None)
        .unwrap()
        .rows;
    for row in rows {
        let candidate = lib
            .reader()
            .unwrap()
            .resolve(row.id, lib.revision().unwrap())
            .unwrap();
        let title = candidate.path.file_stem().unwrap().to_str().unwrap();
        lib.set_override(row.id, OverrideField::Title, Some(title))
            .unwrap();
    }
    let hooks = crate::tests::application_hooks(run.clone());
    let app = Rc::new(RefCell::new(
        adapter::Application::start(lib.path().to_path_buf()).unwrap(),
    ));
    let bridge = app.borrow().bridge.clone();
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .renderer_name(std::env::var("RCG07_RENDERER").unwrap_or("femtovg".into()))
        .select()
        .unwrap();
    let ui = Rc::new(RefCell::new(ui::UserInterface::new(bridge.clone())));
    ui.borrow_mut().show().unwrap();
    let phase = Rc::new(Cell::new(0));
    let cycles = Rc::new(Cell::new(0));
    let trace = Rc::new(RefCell::new(Vec::<String>::new()));
    let timer = slint::Timer::default();
    let at = Instant::now();
    let b = bridge.clone();
    let u = ui.clone();
    let a = app.clone();
    let stage = phase.clone();
    let c = cycles.clone();
    let log = trace.clone();
    timer.start(
        slint::TimerMode::Repeated,
        Duration::from_millis(5),
        move || {
            assert!(
                at.elapsed() < Duration::from_secs(40),
                "Slint end-to-end watchdog phase {}",
                stage.get()
            );
            u.borrow_mut().refresh();
            let p = b.snapshot();
            assert!(p.session.unknown.is_none(), "{p:?}");
            assert!(p.session.failure.is_none(), "{p:?}");
            let old = stage.get();
            match old {
                0 if p.ready && p.rows.len() == 3 => {
                    let w = u.borrow();
                    let w = w.window.as_ref().unwrap();
                    w.invoke_focus_search();
                    w.window()
                        .dispatch_event(slint::platform::WindowEvent::KeyPressed {
                            text: "Alpha".into(),
                        });
                    w.window()
                        .dispatch_event(slint::platform::WindowEvent::KeyReleased {
                            text: "Alpha".into(),
                        });
                    stage.set(1);
                }
                1 if p.rows.len() == 1 && p.rows[0].title == "Alpha" => {
                    let w = u.borrow();
                    let w = w.window.as_ref().unwrap();
                    w.window()
                        .dispatch_event(slint::platform::WindowEvent::KeyPressed {
                            text: slint::platform::Key::Return.into(),
                        });
                    w.window()
                        .dispatch_event(slint::platform::WindowEvent::KeyReleased {
                            text: slint::platform::Key::Return.into(),
                        });
                    stage.set(2);
                }
                2 if ui::playback_label(&p) == "Playing" => {
                    let w = u.borrow();
                    let w = w.window.as_ref().unwrap();
                    assert_eq!(w.get_playback_status(), "Playing");
                    w.set_query("Beta".into());
                    w.invoke_search("Beta".into());
                    stage.set(3);
                }
                3 if p.rows.len() == 1 && p.rows[0].title == "Beta" => {
                    u.borrow().window.as_ref().unwrap().invoke_add();
                    stage.set(4);
                }
                4 if p.queue.len() == 2 => {
                    let w = u.borrow();
                    let w = w.window.as_ref().unwrap();
                    w.set_query("Gamma".into());
                    w.invoke_search("Gamma".into());
                    stage.set(5);
                }
                5 if p.rows.len() == 1 && p.rows[0].title == "Gamma" => {
                    u.borrow().window.as_ref().unwrap().invoke_add();
                    stage.set(6);
                }
                6 if p.queue.len() == 3 => {
                    u.borrow().window.as_ref().unwrap().invoke_next();
                    stage.set(7);
                }
                7 if p
                    .session
                    .accepted
                    .as_ref()
                    .is_some_and(|a| a.entry.id == p.queue[1].occurrence) =>
                {
                    u.borrow().hide().unwrap();
                    stage.set(8);
                }
                8 if p
                    .session
                    .accepted
                    .as_ref()
                    .is_some_and(|a| a.entry.id == p.queue[2].occurrence) =>
                {
                    assert!(!u.borrow().window.as_ref().unwrap().window().is_visible());
                    u.borrow_mut().show().unwrap();
                    assert_eq!(u.borrow().window.as_ref().unwrap().get_now_title(), "Gamma");
                    u.borrow().window.as_ref().unwrap().invoke_toggle();
                    stage.set(9);
                }
                9 if p.session.transport == liteplayer_core::PlaybackState::Paused => {
                    u.borrow().window.as_ref().unwrap().invoke_toggle();
                    stage.set(10);
                }
                10 if p.session.transport == liteplayer_core::PlaybackState::Ended => {
                    stage.set(11);
                }
                11 => {
                    let generation = p.session.native_generation;
                    u.borrow().hide().unwrap();
                    u.borrow_mut().show().unwrap();
                    assert_eq!(b.snapshot().session.native_generation, generation);
                    c.set(c.get() + 1);
                    if c.get() == 100 {
                        c.set(0);
                        stage.set(12);
                    }
                }
                12 => {
                    let generation = p.session.native_generation;
                    u.borrow_mut().release().unwrap();
                    assert!(u.borrow().window.is_none());
                    u.borrow_mut().show().unwrap();
                    assert_eq!(b.snapshot().session.native_generation, generation);
                    c.set(c.get() + 1);
                    if c.get() == 100 {
                        b.shutdown();
                        stage.set(13);
                    }
                }
                13 if a.borrow().finished() => {
                    slint::quit_event_loop().unwrap();
                    stage.set(14);
                }
                _ => {}
            }
            if old != stage.get() {
                log.borrow_mut().push(format!(
                    "{} ns phase {} -> {}\n{p:#?}",
                    at.elapsed().as_nanos(),
                    old,
                    stage.get()
                ));
            }
        },
    );
    slint::run_event_loop_until_quit().unwrap();
    timer.stop();
    ui.borrow_mut().release().unwrap();
    app.borrow_mut().join().unwrap();
    assert_eq!(phase.get(), 14);
    assert_eq!(bridge.snapshot().session.retirement, Retirement::Quiescent);
    fs::write(
        run.out.join("ui-pipeline-trace.txt"),
        trace.borrow().join("\n"),
    )
    .unwrap();
    let t = run
        .trace
        .lock()
        .unwrap()
        .take()
        .expect("Native accepted trace");
    assert!(!t.overflow);
    assert_eq!(t.rejected_buffers, 0);
    let refs: Vec<_> = names
        .map(|n| fs::read(run.out.join(format!("{n}.reference.f32le"))).unwrap())
        .into();
    let mut actual = vec![];
    let mut expected = vec![];
    let (mut segment, mut epoch, mut offset) = (0usize, 0, 0);
    let mut spans = fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    for s in &t.spans[..t.span_count] {
        writeln!(
            spans,
            "{}\t{}\t{}\t{}\t{}",
            s.epoch, s.first_frame, s.frames, s.media, s.silence
        )
        .unwrap();
        assert_eq!(s.plan, 0);
        assert_eq!(s.silence, 0);
        if epoch != 0 && s.epoch != epoch {
            if segment == 1 {
                assert_eq!(offset, refs[segment].len(), "hidden EOF boundary");
            }
            segment += 1;
            offset = 0;
        }
        assert!(segment < 3);
        epoch = s.epoch;
        let end = offset + s.media * 8;
        expected.extend_from_slice(&refs[segment][offset..end]);
        offset = end;
        for sample in &t.samples[s.first_frame * 2..(s.first_frame + s.media) * 2] {
            actual.extend_from_slice(&sample.to_le_bytes());
        }
    }
    assert_eq!(segment, 2);
    assert_eq!(offset, refs[2].len(), "final EOF");
    fs::write(run.out.join("accepted.f32le"), &actual).unwrap();
    fs::write(run.out.join("reference.f32le"), &expected).unwrap();
    assert!(!actual.is_empty());
    assert_eq!(actual, expected, "independent PCM bytes");
    assert_eq!(liteplayer_pipewire::diagnostics::snapshot().owners, [0; 7]);
    let counts = liteplayer_ffmpeg::decoder_context_counters();
    assert_eq!(counts[0], counts[1]);
    fs::write(run.out.join("pcm-result.json"), format!("{{\"status\":\"PASS\",\"actual_frames\":{},\"different_frames\":0,\"native_acceptance\":true,\"overflow\":false,\"hide_cycles\":100,\"recreate_cycles\":100,\"acoustic\":\"UNVERIFIED\"}}\n", actual.len() / 8)).unwrap();
    run.release();
    hooks.release();
}

#[test]
#[ignore = "RCG-07 real HTTP buffering/failure and Slint projection"]
fn native_slint_remote_recovery() {
    use crate::application::{RemotePhase, SessionSource};
    let run = QualificationRun::load().unwrap();
    let base = std::env::var("RCG04_BASE").unwrap();
    let output_loss = std::env::var("RCG07_OUTPUT_LOSS").as_deref() == Ok("1");
    let file = "long.mp3";
    let a = super::remote_tests::remote(&run, &base, "stall", file, 0);
    let bad = super::remote_tests::remote(&run, &base, "server-errors-always", file, 1);
    let metadata = |id, title: &str| adapter::QueueRow {
        occurrence: id,
        item: liteplayer_library::ItemSummary {
            id: liteplayer_library::ItemId(1),
            title: title.into(),
            artist: "Owned HTTP fixture".into(),
            album: "RCG-07".into(),
            duration_ms: 0,
            available: true,
            artwork: false,
        },
    };
    let rows = vec![
        metadata(a.entry().id, "Remote audio"),
        metadata(bad.entry().id, "Unavailable remote audio"),
    ];
    let lib = Library::open(run.out.join("library.db")).unwrap();
    let hooks = crate::tests::application_hooks(run.clone());
    let app = Rc::new(RefCell::new(
        adapter::Application::start(lib.path().to_path_buf()).unwrap(),
    ));
    let b = app.borrow().bridge.clone();
    b.send(adapter::Command::ResolvedQueue {
        origins: vec![],
        expected_revision: 0,
        sources: vec![SessionSource::Remote(a), SessionSource::Remote(bad)],
        rows,
        play: None,
    })
    .unwrap();
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .renderer_name(std::env::var("RCG07_RENDERER").unwrap_or("femtovg".into()))
        .select()
        .unwrap();
    let u = Rc::new(RefCell::new(ui::UserInterface::new(b.clone())));
    u.borrow_mut().show().unwrap();
    let timer = slint::Timer::default();
    let stage = Rc::new(Cell::new(0));
    let phase = stage.clone();
    let bridge = b.clone();
    let ui_tick = u.clone();
    let app_tick = app.clone();
    let trace = Rc::new(RefCell::new(Vec::<String>::new()));
    let log = trace.clone();
    let out = run.out.clone();
    let at = Instant::now();
    timer.start(
        slint::TimerMode::Repeated,
        Duration::from_millis(10),
        move || {
            assert!(
                at.elapsed() < Duration::from_secs(40),
                "remote UI watchdog {}",
                phase.get()
            );
            ui_tick.borrow_mut().refresh();
            let p = bridge.snapshot();
            let old = phase.get();
            match old {
                0 if p.queue.len() == 2 => {
                    ui_tick.borrow().window.as_ref().unwrap().invoke_next();
                    phase.set(1);
                }
                1 if p
                    .session
                    .remote
                    .is_some_and(|r| r.phase == RemotePhase::Playing) =>
                {
                    assert_eq!(
                        ui_tick
                            .borrow()
                            .window
                            .as_ref()
                            .unwrap()
                            .get_playback_status(),
                        "Playing"
                    );
                    phase.set(2);
                }
                2 if p
                    .session
                    .remote
                    .is_some_and(|r| r.phase == RemotePhase::Buffering) =>
                {
                    assert_eq!(
                        ui_tick
                            .borrow()
                            .window
                            .as_ref()
                            .unwrap()
                            .get_playback_status(),
                        "Buffering…"
                    );
                    ui_tick.borrow().hide().unwrap();
                    phase.set(3);
                }
                3 if p
                    .session
                    .remote
                    .is_some_and(|r| r.phase == RemotePhase::Playing) =>
                {
                    ui_tick.borrow_mut().show().unwrap();
                    assert_eq!(
                        ui_tick.borrow().window.as_ref().unwrap().get_now_title(),
                        "Remote audio"
                    );
                    if output_loss {
                        fs::write(out.join("kill-server.now"), "owned fixture only").unwrap();
                    } else {
                        ui_tick.borrow().window.as_ref().unwrap().invoke_next();
                    }
                    phase.set(4);
                }
                4 if p.session.failure.is_some() || p.session.unknown.is_some() => {
                    assert_ne!(
                        ui_tick
                            .borrow()
                            .window
                            .as_ref()
                            .unwrap()
                            .get_playback_status(),
                        "Playing"
                    );
                    bridge.shutdown();
                    phase.set(5);
                }
                5 if app_tick.borrow().finished() => {
                    slint::quit_event_loop().unwrap();
                    phase.set(6);
                }
                _ => {}
            }
            if old != phase.get() {
                log.borrow_mut().push(format!(
                    "{}ns {}->{} {p:#?}",
                    at.elapsed().as_nanos(),
                    old,
                    phase.get()
                ));
            }
        },
    );
    slint::run_event_loop_until_quit().unwrap();
    timer.stop();
    u.borrow_mut().release().unwrap();
    app.borrow_mut().join().unwrap();
    assert_eq!(stage.get(), 6);
    fs::write(
        run.out.join("ui-pipeline-trace.txt"),
        trace.borrow().join("\n"),
    )
    .unwrap();
    let t = run.trace.lock().unwrap().take().unwrap();
    assert!(!t.overflow);
    let mut actual = vec![];
    for span in &t.spans[..t.span_count] {
        assert_eq!(span.silence, 0);
        for sample in &t.samples[span.first_frame * 2..(span.first_frame + span.media) * 2] {
            actual.extend_from_slice(&sample.to_le_bytes());
        }
    }
    let reference = fs::read(run.fixtures.join(format!("{file}.reference.f32le"))).unwrap();
    assert!(!actual.is_empty());
    assert_eq!(actual, reference[..actual.len()]);
    fs::write(run.out.join("accepted.f32le"), &actual).unwrap();
    fs::write(run.out.join("reference.f32le"), &reference[..actual.len()]).unwrap();
    fs::write(run.out.join("pcm-result.json"), format!("{{\"status\":\"PASS\",\"actual_frames\":{},\"different_frames\":0,\"buffering_recovery\":true,\"output_loss\":{output_loss},\"acoustic\":\"UNVERIFIED\"}}\n", actual.len()/8)).unwrap();
    assert_eq!(liteplayer_pipewire::diagnostics::snapshot().owners, [0; 7]);
    run.release();
    hooks.release();
}

#[test]
#[ignore = "RCG-07 real renderer: 100/1000 native metadata rows, scroll and resize"]
fn slint_render_workloads() {
    use slint::Model;
    let run = QualificationRun::load().unwrap();
    let database = PathBuf::from(std::env::var_os("RCG07_LARGE_LIBRARY").unwrap());
    let mut reader = liteplayer_library::LibraryReader::open(&database).unwrap();
    let mut rows = vec![];
    let mut cursor = None;
    for _ in 0..10 {
        let p = reader.page(Sort::Title, 100, cursor.as_ref()).unwrap();
        rows.extend(p.rows);
        cursor = p.next;
    }
    assert_eq!(rows.len(), 1000);
    let rows = Rc::new(rows);
    let hooks = crate::tests::application_hooks(run.clone());
    let app = Rc::new(RefCell::new(adapter::Application::start(database).unwrap()));
    let bridge = app.borrow().bridge.clone();
    slint::BackendSelector::new()
        .backend_name("winit".into())
        .renderer_name(std::env::var("RCG07_RENDERER").unwrap_or("software".into()))
        .select()
        .unwrap();
    let u = Rc::new(RefCell::new(ui::UserInterface::new(bridge.clone())));
    u.borrow_mut().show().unwrap();
    let timer = slint::Timer::default();
    let phase = Rc::new(Cell::new(0));
    let count = Rc::new(Cell::new(0));
    let samples = Rc::new(RefCell::new(Vec::<(usize, u128)>::new()));
    let times = samples.clone();
    let stage = phase.clone();
    let step = count.clone();
    let b = bridge.clone();
    let a = app.clone();
    let view = u.clone();
    let out = run.out.clone();
    let started = Instant::now();
    timer.start(
        slint::TimerMode::Repeated,
        Duration::from_millis(16),
        move || {
            assert!(started.elapsed() < Duration::from_secs(30));
            if stage.get() == 0 {
                view.borrow_mut().refresh();
                if !b.snapshot().ready || b.snapshot().rows.len() != 100 {
                    return;
                }
                stage.set(1);
            }
            if stage.get() == 4 {
                if a.borrow().finished() {
                    slint::quit_event_loop().unwrap();
                    stage.set(5);
                }
                return;
            }
            let v = view.borrow();
            let w = v.window.as_ref().unwrap();
            if stage.get() == 2 && step.get() == 0 {
                let model = rows
                    .iter()
                    .map(|r| ui::TrackRow {
                        title: r.title.clone().into(),
                        artist: r.artist.clone().into(),
                        album: r.album.clone().into(),
                        available: r.available,
                    })
                    .collect::<Vec<_>>();
                w.set_tracks(Rc::new(slint::VecModel::from(model)).into());
                w.set_selected(500);
                assert_eq!(w.get_tracks().row_count(), 1000);
            }
            if stage.get() == 3 {
                let (width, height) =
                    [(760, 520), (1200, 820), (800, 600), (1000, 720)][step.get() % 4];
                w.window().set_size(slint::PhysicalSize::new(width, height));
            }
            let at = Instant::now();
            w.invoke_move_selection(if step.get() % 2 == 0 { 17 } else { -17 });
            let frame = w.window().take_snapshot().unwrap();
            assert!(frame.width() > 0 && frame.height() > 0);
            times.borrow_mut().push((
                if stage.get() == 1 {
                    100
                } else if stage.get() == 2 {
                    1000
                } else {
                    0
                },
                at.elapsed().as_nanos(),
            ));
            assert!(
                b.snapshot().session.native_generation.is_none(),
                "rendering must never Open audio"
            );
            step.set(step.get() + 1);
            if step.get() == 30 {
                fs::write(
                    out.join(format!("render-phase-{}-smaps.txt", stage.get())),
                    fs::read_to_string("/proc/self/smaps_rollup").unwrap(),
                )
                .unwrap();
                step.set(0);
                stage.set(stage.get() + 1);
                if stage.get() == 4 {
                    b.shutdown();
                }
            }
        },
    );
    slint::run_event_loop_until_quit().unwrap();
    timer.stop();
    u.borrow_mut().release().unwrap();
    app.borrow_mut().join().unwrap();
    assert_eq!(phase.get(), 5);
    assert_eq!(bridge.snapshot().session.retirement, Retirement::Quiescent);
    let mut f = fs::File::create(run.out.join("render-results.json")).unwrap();
    write!(f,"{{\"status\":\"PASS\",\"scope\":\"Explicit renderer experiment; 1000 native metadata records, product remains capped at 100\",\"physical_presentation\":\"UNVERIFIED\",\"samples\":[").unwrap();
    for (i, (rows, ns)) in samples.borrow().iter().enumerate() {
        if i > 0 {
            write!(f, ",").unwrap();
        }
        write!(
            f,
            "{{\"model_rows\":{rows},\"scroll_and_raster_snapshot_ns\":{ns}}}"
        )
        .unwrap();
    }
    writeln!(f, "]}}").unwrap();
    run.release();
    hooks.release();
}
