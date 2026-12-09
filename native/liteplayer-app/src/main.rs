#![forbid(unsafe_code)]
mod control;
mod profile;
use liteplayer_app::{
    adapter::{Application, Bridge, Command, LibraryAction},
    ui::{UserInterface, playback_label},
    setup::Setup,
};
use slint::{ComponentHandle, Model};
use std::{cell::RefCell, path::PathBuf, rc::Rc, sync::atomic::Ordering, time::Duration};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let normal_launch = args.is_empty();
    let result = run();
    if normal_launch && let Err(error) = &result {
        // Launcher failures must be visible even when there is no terminal.
        let _ = liteplayer_app::ui::show_startup_error(&error.to_string());
    }
    result
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(1);
    let (mut database, mut create, mut scan, mut socket, mut headless) =
        (None, false, None, None, false);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--show" | "--hide" | "--quit" => {
                let socket = PathBuf::from(
                    args.next()
                        .ok_or("Control command requires a socket path")?,
                );
                control::send(&socket, arg.trim_start_matches("--"))?;
                println!("{} requested", arg.trim_start_matches("--"));
                return Ok(());
            }
            "--library" => {
                database = Some(PathBuf::from(args.next().ok_or("--library requires path")?))
            }
            "--create" => create = true,
            "--scan" => scan = Some(PathBuf::from(args.next().ok_or("--scan requires root")?)),
            "--control" => {
                socket = Some(PathBuf::from(
                    args.next().ok_or("--control requires socket path")?,
                ))
            }
            "--headless" => headless = true,
            "--version" => {
                println!("LitePlayer {}", env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            "--check-profile" => {
                let path = PathBuf::from(args.next().ok_or("--check-profile requires a database path")?);
                let database = profile::database_path(&path, false)?;
                if !database.is_file() { return Err("Profile database does not exist".into()); }
                let socket = profile::socket_path(&database);
                let _instance = profile::Instance::acquire(&database, &socket)?
                    .ok_or("Quit LitePlayer before checking an active profile")?;
                profile::initialize(&database, false)?;
                let library = liteplayer_library::Library::open(&database)
                    .map_err(|e| std::io::Error::other(format!("Profile: {e:?}")))?;
                library.integrity_check()
                    .map_err(|e| std::io::Error::other(format!("Profile: {e:?}")))?;
                let reader = library.reader()
                    .map_err(|e| std::io::Error::other(format!("Profile: {e:?}")))?;
                println!("{}", serde_json::json!({
                    "tracks": library.count().map_err(|e| std::io::Error::other(format!("{e:?}")))?,
                    "playlists": reader.playlists().map_err(|e| std::io::Error::other(format!("{e:?}")))?.len(),
                    "version": env!("CARGO_PKG_VERSION"),
                }));
                return Ok(());
            }
            "--help" => {
                println!(
                    "LitePlayer {}\n  --version | --check-profile PATH\n  --library PATH [--create] [--scan MUSIC_ROOT] [--control SOCKET] [--headless]\n--show SOCKET | --hide SOCKET | --quit SOCKET\nWithout --library, use $XDG_DATA_HOME/liteplayer-0.2/library.db (created on first run).\nX/Quit stops and joins all owners. Explicit Hide keeps music playing; relaunch restores it.\n--control overrides the automatic local endpoint (mode 0600).\n--headless uses the same core for resource baselines; requires --control.", env!("CARGO_PKG_VERSION")
                );
                return Ok(());
            }
            _ => return Err(format!("Unknown argument: {arg}").into()),
        }
    }
    if headless && socket.is_none() {
        return Err("--headless requires --control for explicit shutdown".into());
    }
    let automatic = database.is_none();
    let database = match database { Some(path) => path, None => profile::default_database()? };
    let database = profile::database_path(&database, automatic)?;
    let socket = socket.unwrap_or_else(|| profile::socket_path(&database));
    let _instance = match profile::Instance::acquire(&database, &socket)? {
        Some(guard) => guard,
        None => {
            // Wait through the first owner's startup, without opening SQLite or audio.
            let deadline = std::time::Instant::now() + Duration::from_secs(8);
            while std::time::Instant::now() < deadline {
                if let Ok(endpoint) = profile::Instance::existing_socket(&database)
                    && control::send(&endpoint, "show").is_ok() { return Ok(()); }
                std::thread::sleep(Duration::from_millis(50));
            }
            return Err("Profile is already running; cannot show it (it may be headless or stopping). Use its control endpoint to quit.".into());
        }
    };
    // Only the locked owner may remove a stale endpoint. A live foreign endpoint is never unlinked.
    if socket.exists() {
        match std::os::unix::net::UnixStream::connect(&socket) {
            Ok(_) => return Err("Control endpoint is already in use".into()),
            Err(e) if e.kind() == std::io::ErrorKind::ConnectionRefused => {
                use std::os::unix::fs::FileTypeExt;
                if !std::fs::symlink_metadata(&socket)?.file_type().is_socket() {
                    return Err("Refusing to remove a non-socket endpoint".into());
                }
                std::fs::remove_file(&socket)?;
            }
            Err(e) => return Err(e.into()),
        }
    }
    let control = Some(control::Control::start(socket)?);
    liteplayer_app::termination::install()?;
    profile::initialize(&database, create || (automatic && !database.exists()))?;
    let scanner = Setup::start(database.clone())?;
    let mut application = Application::start_with_saved_queue(database.clone())?;
    let bridge = application.bridge.clone();
    let result = (|| -> Result<(), Box<dyn std::error::Error>> {
        if headless {
            while !bridge.stop.load(Ordering::Acquire) {
                if liteplayer_app::termination::requested() {
                    bridge.shutdown();
                }
                if scan.is_some() && bridge.snapshot().ready {
                    scanner.handle.request(scan.take());
                }
                if let Some(c) = &control {
                    while let Ok(r) = c.requests.try_recv() {
                        let answer = execute(&r.line, &bridge, None);
                        let _ = r.reply.try_send(answer.to_string());
                    }
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            application.join().map_err(std::io::Error::other)?;
            Ok(())
        } else {
            let renderer = if cfg!(feature = "gpu") {
                "femtovg"
            } else {
                "software"
            };
            slint::BackendSelector::new()
                .backend_name("winit".into())
                .renderer_name(renderer.into())
                .select()?;
            slint::set_xdg_app_id(liteplayer_app::ui::APP_ID)?;
            let ui = Rc::new(RefCell::new(UserInterface::new(bridge.clone())));
            ui.borrow_mut().allow_background();
            ui.borrow_mut().configure_setup(scanner.handle.clone());
            ui.borrow_mut().configure_imports(database.clone());
            ui.borrow_mut().configure_artwork(database);
            ui.borrow_mut().show()?;
            let app = Rc::new(RefCell::new(application));
            let timer = slint::Timer::default();
            let ui_tick = ui.clone();
            let app_tick = app.clone();
            let b = bridge.clone();
            let setup = scanner.handle.clone();
            timer.start(
                slint::TimerMode::Repeated,
                Duration::from_millis(25),
                move || {
                    if liteplayer_app::termination::requested() {
                        b.shutdown();
                    }
                    if scan.is_some() && b.snapshot().ready {
                        setup.request(scan.take());
                    }
                    if let Some(c) = &control {
                        for _ in 0..8 {
                            let Ok(r) = c.requests.try_recv() else { break };
                            let answer = execute(&r.line, &b, Some(&mut ui_tick.borrow_mut()));
                            let _ = r.reply.try_send(answer.to_string());
                        }
                    }
                    if ui_tick
                        .borrow()
                        .window
                        .as_ref()
                        .is_some_and(|w| w.window().is_visible())
                    {
                        ui_tick.borrow_mut().refresh();
                    }
                    if b.stop.load(Ordering::Acquire) && app_tick.borrow().finished() {
                        let _ = slint::quit_event_loop();
                    }
                },
            );
            let result = slint::run_event_loop_until_quit();
            timer.stop();
            ui.borrow_mut().release()?;
            bridge.shutdown();
            app.borrow_mut().join().map_err(std::io::Error::other)?;
            result?;
            Ok(())
        }
    })();
    bridge.shutdown();
    drop(scanner);
    result?;
    if !bridge.snapshot().retired {
        return Err("Native retirement unconfirmed".into());
    }
    Ok(())
}

fn execute(line: &str, b: &Bridge, mut ui: Option<&mut UserInterface>) -> serde_json::Value {
    let (command, arg) = line.trim().split_once(' ').unwrap_or((line.trim(), ""));
    let mut raster_size = None;
    let mut geometry = serde_json::Value::Null;
    let result = (|| -> Result<(), String> {
        match command {
            "snapshot" => {}
            #[cfg(feature = "link-fixtures")]
            "fixture-expired-youtube" => {
                let (video, title) = arg.split_once(' ').unwrap_or((arg, "Expired fixture"));
                liteplayer_app::adapter::append_expired_youtube_fixture(b, video, title)?;
            }
            #[cfg(feature = "link-fixtures")]
            "fixture-dead-youtube" => {
                let (video, title) = arg.split_once(' ').unwrap_or((arg, "Dead fixture"));
                liteplayer_app::adapter::append_dead_youtube_fixture(b, video, title)?;
            }
            "quit" => b.shutdown(),
            "play-row" | "play-next-row" | "add-row" => {
                let index: usize = arg.parse().map_err(|_| "Row index required")?;
                let p = b.snapshot();
                let item = p.rows.get(index).ok_or("Row unavailable")?.clone();
                b.send(Command::Select {
                    item,
                    revision: p.library_revision,
                    action: match command {
                        "add-row" => LibraryAction::Append,
                        "play-next-row" => LibraryAction::PlayNext,
                        _ => LibraryAction::PlayNow,
                    },
                })?;
            }
            "previous" => {
                if let Some(w) = ui.as_deref().and_then(|u| u.window.as_ref()) {
                    w.invoke_previous();
                } else {
                    b.send(Command::Previous)?;
                }
            }
            "next" => {
                if let Some(w) = ui.as_deref().and_then(|u| u.window.as_ref()) {
                    w.invoke_next();
                } else {
                    b.send(Command::Next)?;
                }
            }
            "pause" => b.send(Command::Pause)?,
            "undo" => {
                if let Some(w) = ui
                    .as_deref()
                    .and_then(|u| u.window.as_ref())
                    .filter(|w| w.window().is_visible())
                {
                    w.invoke_undo();
                } else {
                    let s = b.snapshot().session;
                    let token = s
                        .undo
                        .token
                        .ok_or_else(|| format!("Undo unavailable: {:?}", s.undo.reason))?;
                    b.send(Command::Undo {
                        expected_revision: s.queue_revision,
                        token,
                    })?;
                }
            }
            "resume" => b.send(Command::Resume)?,
            "stop" => {
                if let Some(w) = ui.as_deref().and_then(|u| u.window.as_ref()) {
                    w.invoke_stop();
                } else {
                    b.send(Command::Stop)?;
                }
            }
            "seek" => {
                let ms = arg
                    .parse::<u64>()
                    .map_err(|_| "seek requires milliseconds")?;
                if let Some(w) = ui.as_deref().and_then(|u| u.window.as_ref()) {
                    w.invoke_seek((ms as f64 / 1000.0) as f32);
                } else {
                    b.send(Command::Seek(ms))?;
                }
            }
            "close" => {
                let w = ui
                    .as_deref()
                    .and_then(|u| u.window.as_ref())
                    .ok_or("UI required")?;
                w.window()
                    .dispatch_event(slint::platform::WindowEvent::CloseRequested);
            }
            "frame" => {
                let w = ui
                    .as_deref()
                    .and_then(|u| u.window.as_ref())
                    .ok_or("UI required")?;
                let frame = w.window().take_snapshot().map_err(|e| e.to_string())?;
                raster_size = Some([frame.width(), frame.height()]);
            }
            "burst-next" => {
                let count: usize = arg.parse().map_err(|_| "burst-next requires a count")?;
                if count > 100 {
                    return Err("burst-next limit is 100".into());
                }
                let w = ui
                    .as_deref()
                    .and_then(|u| u.window.as_ref())
                    .ok_or("UI required")?;
                for _ in 0..count {
                    w.invoke_next();
                }
            }
            "show" => ui
                .as_deref_mut()
                .ok_or("No UI in headless mode")?
                .show()
                .map_err(|e| e.to_string())?,
            "hide" => ui
                .as_deref_mut()
                .ok_or("No UI in headless mode")?
                .hide()
                .map_err(|e| e.to_string())?,
            "release" => ui
                .as_deref_mut()
                .ok_or("No UI in headless mode")?
                .release()
                .map_err(|e| e.to_string())?,
            "browse-folder" => {
                let w = ui.as_deref().and_then(|u| u.window.as_ref()).ok_or("Show UI first")?;
                w.invoke_browse_folder();
            }
            "add-folder" => {
                let w = ui.as_deref().and_then(|u| u.window.as_ref()).ok_or("Show UI first")?;
                w.invoke_add_folder(arg.into());
            }
            "browse" | "open-entity" | "open-track-album" | "open-track-artist" | "back" | "play-album" | "add-album" | "scroll" | "search" | "play" | "play-next" | "add" | "select" | "page" | "remove" | "key"
            | "focus" | "screenshot" => {
                let u = ui
                    .as_deref_mut()
                    .ok_or("UI command requires an attached window")?;
                let w = u.window.as_ref().ok_or("UI released; show it first")?;
                match command {
                    "browse" => {
                        if arg == "queue" || arg == "now" {
                            w.invoke_show_screen(if arg == "queue" { 2 } else { 3 });
                        } else {
                            w.invoke_browse(match arg {
                                "albums" => 1,
                                "artists" => 2,
                                "playlists" => 3,
                                _ => 0,
                            });
                        }
                    }
                    "open-entity"=>w.invoke_open_entity(arg.parse().map_err(|_|"Entity row required")?),
                    "open-track-album"=>w.invoke_open_track(true),
                    "open-track-artist"=>w.invoke_open_track(false),
                    "back"=>w.invoke_back(),
                    "play-album"=>w.invoke_album_action(true),
                    "add-album"=>w.invoke_album_action(false),
                    "scroll"=>{let y=arg.parse::<f32>().map_err(|_|"Scroll position required")?;w.set_track_scroll(y);w.set_entity_scroll(y);},
                    "search" => {
                        w.set_query(arg.into());
                        w.invoke_search(arg.into());
                    }
                    "play" => w.invoke_play(),
                    "play-next" => w.invoke_play_next(),
                    "previous" => w.invoke_previous(),
                    "add" => w.invoke_add(),
                    "select" => {
                        w.set_selected(arg.parse().map_err(|_| "select requires row index")?)
                    }
                    "page" => w.invoke_page(arg == "next"),
                    "remove" => {
                        w.invoke_remove(arg.parse().map_err(|_| "remove requires row index")?)
                    }
                    "focus" => w.invoke_focus_search(),
                    // `key Ctrl+KeyK`, `key KeyK text:л`, `key Shift+KeyJ`,
                    // `key Enter`, `key j`: see keys::SyntheticKey.
                    "key" => u.send_key(arg)?,
                    "screenshot" => {
                        use std::io::Write;
                        let image = w.window().take_snapshot().map_err(|e| e.to_string())?;
                        let mut file = std::fs::OpenOptions::new()
                            .write(true)
                            .create_new(true)
                            .open(arg)
                            .map_err(|e| e.to_string())?;
                        writeln!(file, "{} {}", image.width(), image.height())
                            .map_err(|e| e.to_string())?;
                        file.write_all(image.as_bytes())
                            .map_err(|e| e.to_string())?;
                    }
                    _ => unreachable!(),
                }
                u.refresh();
            }
            "resize" => {
                let (width,height)=arg.split_once('x').ok_or("resize requires WIDTHxHEIGHT")?;
                let width: u32=width.parse().map_err(|_|"invalid width")?;
                let height: u32=height.parse().map_err(|_|"invalid height")?;
                let w=ui.as_deref().and_then(|u|u.window.as_ref()).ok_or("UI required")?;
                w.window().set_size(slint::PhysicalSize::new(width,height));
            }
            "row-center" => {
                // UX-Q02 qualification helper: window-coordinate center of a
                // library row (`lib:<i>`), a queue row (`queue:<i>`) or the
                // empty-queue drop placeholder (`queue-empty`).
                let u = ui
                    .as_deref_mut()
                    .ok_or("UI command requires an attached window")?;
                let w = u.window.as_ref().ok_or("UI released; show it first")?;
                let point = if arg == "queue-empty" {
                    w.invoke_queue_empty_drop_center()
                } else {
                    let (kind, index) = arg
                        .split_once(':')
                        .ok_or("row-center requires lib:<i> or queue:<i>")?;
                    let index: i32 = index.parse().map_err(|_| "Row index required")?;
                    match kind {
                        "lib" => w.invoke_lib_row_center(index),
                        "queue" => w.invoke_queue_row_center(index),
                        _ => return Err("row-center kind must be lib or queue".into()),
                    }
                };
                geometry = serde_json::json!({ "x": point.x, "y": point.y });
            }
            "pointer" => {
                // UX-Q02 qualification helper: raw pointer dispatch, e.g.
                // `pointer press 30 100`, `pointer move 30 310`,
                // `pointer release 30 310`. Coordinates are logical pixels.
                let u = ui
                    .as_deref_mut()
                    .ok_or("UI command requires an attached window")?;
                let w = u.window.as_ref().ok_or("UI released; show it first")?;
                let (verb, rest) = arg
                    .split_once(' ')
                    .ok_or("pointer requires press|move|release and x y")?;
                let (x, y) = rest.split_once(' ').ok_or("pointer requires x y")?;
                let x: f32 = x.parse().map_err(|_| "pointer x must be numeric")?;
                let y: f32 = y.parse().map_err(|_| "pointer y must be numeric")?;
                use slint::platform::WindowEvent;
                use slint::platform::PointerEventButton;
                use slint::LogicalPosition;
                let event = match verb {
                    "press" => WindowEvent::PointerPressed {
                        position: LogicalPosition::new(x, y),
                        button: PointerEventButton::Left,
                    },
                    "move" => WindowEvent::PointerMoved { position: LogicalPosition::new(x, y) },
                    "release" => WindowEvent::PointerReleased {
                        position: LogicalPosition::new(x, y),
                        button: PointerEventButton::Left,
                    },
                    _ => return Err("pointer verb must be press|move|release".into()),
                };
                w.window().dispatch_event(event);
                u.refresh();
            }
            _ => return Err("Unknown control command".into()),
        }
        Ok(())
    })();
    let p = b.snapshot();
    let s = &p.session;
    let occurrence = s
        .accepted
        .as_ref()
        .map(|a| format!("{:02x?}", a.entry.id.bytes()));
    let (visible, released, model_rows, selected, status, query) =
        ui.as_deref()
            .map_or((false, true, 0, -1, String::new(), String::new()), |u| {
                u.window
                    .as_ref()
                    .map_or((false, true, 0, -1, String::new(), String::new()), |w| {
                        (
                            w.window().is_visible(),
                            false,
                            w.get_tracks().row_count(),
                            w.get_selected(),
                            w.get_playback_status().to_string(),
                            w.get_query().to_string(),
                        )
                    })
            });
    let frame_count = ui.as_deref().map_or(0, |u| u.rendered_frames.get());
    let last_frame_ns = ui.as_deref().map_or(0, |u| u.last_frame_ns.get());
    let rendering_observed = ui.as_deref().is_some_and(|u| u.rendering_observed);
    let search_focused = ui
        .as_deref()
        .and_then(|u| u.window.as_ref())
        .is_some_and(|w| w.get_search_focused());
    let timings = ui.as_deref().map(|u| u.timings.borrow().clone());
    let query_versions = ui.as_deref().map(|u| u.query_versions());
    let input_to_intent_ns = timings
        .as_ref()
        .and_then(|t| t.play_requested_ns)
        .zip(p.play_intent_ns)
        .and_then(|(start, end)| end.checked_sub(start));
    let intent_to_acceptance_ns = p
        .play_intent_ns
        .zip(p.play_acceptance_ns)
        .and_then(|(start, end)| end.checked_sub(start));
    let navigation = serde_json::json!({
        "view": format!("{:?}",p.view), "heading":p.heading,"has_next":p.has_next,
        "page_continued":p.page_start.is_some(),
        "entities":p.entities.iter().map(|e|serde_json::json!({"view":format!("{:?}",e.view),"title":e.title,"detail":e.detail})).collect::<Vec<_>>(),
        "ui_library":ui.as_deref().and_then(|u|u.window.as_ref()).map(|w|serde_json::json!({"heading":w.get_heading().to_string(),"entities":w.get_entities().row_count(),"track_scroll":w.get_track_scroll(),"entity_scroll":w.get_entity_scroll(),"can_back":w.get_can_back(),"action_play":[w.get_action_play_x(),w.get_action_play_y(),w.get_action_play_width(),w.get_action_play_height()],"action_first":[w.get_action_first_x(),w.get_action_first_y(),w.get_action_first_width(),w.get_action_first_height()]}))
    });
    let mut response = serde_json::json!({ "ok": result.is_ok(), "error": result.err(), "ready": p.ready, "retired": p.retired,
        "library_status": p.library_status, "search_generation": p.search_generation, "library_revision": p.library_revision.0,
        "rows": p.rows.iter().map(|r| serde_json::json!({"id": r.id.0, "title": r.title, "artist": r.artist, "available": r.available})).collect::<Vec<_>>(),
        "queue": p.queue.iter().map(|r| serde_json::json!({"occurrence": format!("{:02x?}", r.occurrence.bytes()), "title": r.item.title})).collect::<Vec<_>>(),
        "queue_revision": s.queue_revision, "native_queue_count": s.order.len(), "occurrence": occurrence, "native_generation": s.native_generation,
        "native_sequence": s.sequence, "transport": format!("{:?}", s.transport), "playback_label": playback_label(&p),
        "position_ms": s.position.map(|p| p.as_millis()), "can_seek": s.can_seek,
        "failure": format!("{:?}", s.failure), "owner_unknown": format!("{:?}", s.unknown), "application_error": p.error,
        "visible": visible, "released": released, "model_rows": model_rows, "selected": selected, "ui_status": status, "query": query,
        "frame_count": frame_count, "last_frame_ns": last_frame_ns, "rendering_observed": rendering_observed, "search_focused": search_focused,
        "raster_size": raster_size, "search_callback_to_request_ns": timings.as_ref().and_then(|t| t.search_callback_to_request_ns),
        "search_request_to_projection_ns": timings.as_ref().and_then(|t| t.search_request_to_projection_ns),
        "play_callback_to_adapter_ns": timings.as_ref().and_then(|t| t.play_callback_to_adapter_ns),
        "play_input_to_native_intent_ns": input_to_intent_ns, "native_intent_to_acceptance_upper_bound_ns": intent_to_acceptance_ns,
        "play_intent_ns": p.play_intent_ns, "play_acceptance_ns": p.play_acceptance_ns, "ui_query_versions": query_versions,
        "geometry": geometry });
    for (key,value) in navigation.as_object().unwrap() { response[key]=value.clone(); }
    response["observed_ns"] = serde_json::json!(b.elapsed_ns());
    response["process_id"] = serde_json::json!(std::process::id());
    response["authority"] = b.authoritative_snapshot().map(|a| serde_json::json!({
        "sequence":a.sequence,"generation":a.native_generation,"queue_revision":a.queue_revision,
        "occurrence":a.accepted.as_ref().map(|x|format!("{:02x?}",x.entry.id.bytes())),
        "order":a.order.iter().map(|id|format!("{:02x?}",id.bytes())).collect::<Vec<_>>(),
        "transport":format!("{:?}",a.transport),"position_ms":a.position.map(|p|p.as_millis()),
        "duration":format!("{:?}",a.duration),"cause":format!("{:?}",a.activation_cause),
        "pending":a.pending.as_ref().map(|x|format!("{:02x?}",x.entry.id.bytes()))
    })).unwrap_or(serde_json::Value::Null);
    response["setup_status"] = serde_json::json!(ui.as_deref().and_then(|u| u.window.as_ref()).map(|w| w.get_setup_status().to_string()));
    response["setup_busy"] = serde_json::json!(ui.as_deref().and_then(|u| u.window.as_ref()).map(|w| w.get_setup_busy()));
    response["history"] = serde_json::json!(s.history.iter().map(|id| format!("{:02x?}", id.bytes())).collect::<Vec<_>>());
    response["next_occurrence"] = serde_json::json!(s.next_occurrence.map(|id| format!("{:02x?}", id.bytes())));
    response["volume"] = serde_json::json!(s.volume);
    response["muted"] = serde_json::json!(s.muted);
    response["output_lost"] = serde_json::json!(s.output_lost);
    response["ui_title"] = serde_json::json!(ui.as_deref().and_then(|u| u.window.as_ref()).map(|w| w.get_now_title().to_string()));
    response["current_origin"] = serde_json::json!(s.current_origin.map(|o| format!("{o:?}")));
    response["next_origin"] = serde_json::json!(s.next_origin.map(|o| format!("{o:?}")));
    response["activation_cause"] = serde_json::json!(s.activation_cause.map(|o| format!("{o:?}")));
    response["waiting_origins"] = serde_json::json!(s.waiting_origins.iter().map(|o| serde_json::json!({
        "occurrence": format!("{:02x?}", o.occurrence.bytes()), "origin": format!("{:?}", o.origin) })).collect::<Vec<_>>());
    response["undo"] = serde_json::json!({ "token": s.undo.token.map(|t|t.0), "reason": s.undo.reason.map(|r|format!("{r:?}")),
        "depth": s.undo.depth, "retained_bytes": s.undo.retained_bytes });
    response["ui_can_undo"] = serde_json::json!(
        ui.as_deref()
            .and_then(|u| u.window.as_ref())
            .map(|w| w.get_can_undo())
    );
    response["ui_current_origin"] = serde_json::json!(
        ui.as_deref()
            .and_then(|u| u.window.as_ref())
            .map(|w| w.get_current_origin().to_string())
    );
    response
}
