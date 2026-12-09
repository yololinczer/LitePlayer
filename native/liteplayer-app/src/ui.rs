use super::adapter::{Bridge, Command, LibraryAction, LibraryView, Projection};
use super::artwork::{ArtworkLoader, ArtworkView};
use super::imports::{ImportJobs, Update};
use super::providers::transport_message;
use super::source_discovery::{Candidate, DiscoveryJobs, Playback, Update as SourceUpdate};
use liteplayer_library::{ArtworkTarget, Cancellation, ItemId, PlaylistEdit, PlaylistEntryId};
use super::setup::{SetupHandle, SetupState};
use liteplayer_core::{DurationKnowledge, PlaybackState};
use liteplayer_runtime::application::{QueueEntryId, InsertionOrigin, OccurrenceOrigin};
use slint::{ComponentHandle, DataTransfer, ModelRc, VecModel, Model};
use std::{
    cell::{Cell, RefCell},
    collections::HashSet,
    path::PathBuf,
    rc::Rc,
    sync::Arc,
    time::Instant,
};

/// UX-Q02 payload vocabulary: opaque identity text carried by `data-transfer`.
/// Library drags ("lib:<item-id>") mean copy, queue drags ("q:<occurrence>")
/// mean move; the adapter revalidates every identity against the authoritative
/// snapshot, so a stale payload is safely rejected, never guessed.
pub(crate) const LIB_PAYLOAD_PREFIX: &str = "lib:";
pub(crate) const QUEUE_PAYLOAD_PREFIX: &str = "q:";
/// Same contract as the adapter guard (single user-visible wording).
pub(crate) const PLAYING_GUARD: &str = super::adapter::PLAYING_CANNOT_BE_MOVED;
pub(crate) fn occurrence_hex(id: QueueEntryId) -> String {
    id.bytes().iter().map(|b| format!("{b:02x}")).collect()
}
pub(crate) fn occurrence_from_hex(text: &str) -> Option<QueueEntryId> {
    if text.len() != 32 {
        return None;
    }
    let mut bytes = [0u8; 16];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(text.get(i * 2..i * 2 + 2)?, 16).ok()?;
    }
    QueueEntryId::new(bytes).ok()
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum DragPayload {
    Lib(i64),
    Occ(QueueEntryId),
    Unknown,
}
pub(crate) fn parse_payload(transfer: &DataTransfer) -> DragPayload {
    let Ok(text) = transfer.plain_text() else {
        return DragPayload::Unknown;
    };
    if let Some(rest) = text.strip_prefix(LIB_PAYLOAD_PREFIX) {
        return rest.parse::<i64>().map_or(DragPayload::Unknown, DragPayload::Lib);
    }
    if let Some(rest) = text.strip_prefix(QUEUE_PAYLOAD_PREFIX) {
        return occurrence_from_hex(rest).map_or(DragPayload::Unknown, DragPayload::Occ);
    }
    DragPayload::Unknown
}
fn drag_payload(kind: &str, value: String) -> DataTransfer {
    let mut transfer = DataTransfer::default();
    transfer.set_plain_text(format!("{kind}{value}").into());
    transfer
}

// The interface lives in ui/*.slint, compiled by build.rs.
slint::include_modules!();

/// A launcher-visible startup failure, without constructing an application/audio owner.
/// Wayland app_id / X11 WM_CLASS; matches the installed desktop entry and icon name.
pub const APP_ID: &str = "io.github.yololinczer.LitePlayer";

/// Album rows number tracks in the index column: "1.02" with a disc tag,
/// plain "2" without; empty (the row position is shown) when untagged.
fn track_label(number: Option<(i64, i64)>) -> String {
    match number {
        Some((disc, track)) if track > 0 && disc > 0 => format!("{disc}.{track:02}"),
        Some((_, track)) if track > 0 => track.to_string(),
        _ => String::new(),
    }
}

/// Album spread facts line: "2022 · 9 tracks · 31 min". The running time is
/// only shown when every track of the album is on the page.
fn album_meta(year: &str, tracks: i64, total_ms: Option<i64>) -> String {
    let mut parts = Vec::new();
    if !year.is_empty() { parts.push(year.to_string()); }
    parts.push(super::adapter::count_label(tracks.max(0) as usize, "track", "tracks"));
    if let Some(ms) = total_ms.filter(|&ms| ms > 0) {
        let minutes = (ms + 30_000) / 60_000;
        parts.push(if minutes >= 60 { format!("{} h {} min", minutes / 60, minutes % 60) } else { format!("{} min", minutes.max(1)) });
    }
    parts.join(" · ")
}

pub fn show_startup_error(message: &str) -> Result<(), slint::PlatformError> {
    let window = MainWindow::new()?;
    let _ = slint::set_xdg_app_id(APP_ID);
    window.set_error(message.into());
    window.set_library_status("LitePlayer stopped with an error".into());
    window.on_quit(|| { let _ = slint::quit_event_loop(); });
    window.run()
}

#[derive(Clone, Default)]
pub struct UiTimings {
    pub search_callback_to_request_ns: Option<u64>,
    pub search_request_to_projection_ns: Option<u64>,
    pub play_callback_to_adapter_ns: Option<u64>,
    pub play_requested_ns: Option<u64>,
    search_requested_at: Option<Instant>,
    presented_generation: u64,
}
#[derive(Clone)]
struct ViewContext {
    page: Projection,
    selection: Option<Selection>,
    track_scroll: f32,
    entity_scroll: f32,
    search_focus: bool,
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum Selection { Track(liteplayer_library::ItemId), Entity(super::adapter::LibraryView) }
fn selected_identity(w:&MainWindow,p:&Projection)->Option<Selection> {
    let i=usize::try_from(w.get_selected()).ok()?;
    if !p.entities.is_empty() { p.entities.get(i).map(|e|Selection::Entity(e.view)) }
    else { p.row_key(i).map(Selection::Track) }
}
fn capture_context(w:&MainWindow,p:&Projection)->ViewContext {
    ViewContext { page:p.clone(),selection:selected_identity(w,p),track_scroll:w.get_track_scroll(),entity_scroll:w.get_entity_scroll(),search_focus:w.get_search_focused() }
}
fn start_view(w:&MainWindow,b:&Bridge,wanted:&Cell<u64>,result:Result<u64,String>) {
    match result {
        Ok(g)=>{wanted.set(g);w.set_tracks(ModelRc::default());w.set_entities(ModelRc::default());w.set_selected(-1);w.set_track_scroll(0.0);w.set_entity_scroll(0.0);w.set_library_status("Loading…".into());w.set_has_next(false);w.set_can_first(false);w.set_actions_open(false);w.set_marked(ModelRc::default());w.set_marked_count(0);w.invoke_focus_results();}
        Err(e)=>{b.report_error(e.clone());w.set_error(e.into());}
    }
}
/// Larger than any loaded page, small enough not to overflow in Slint.
const SELECTION_JUMP: i32 = 1_000_000;
/// Routes root key presses through the shortcut table in `keys`.
/// Separate from `attach` so tests can wire a bare window.
pub(crate) fn attach_keyboard(w: &MainWindow, keyboard: &crate::keys::Keyboard) {
    use crate::keys::{Context, KeyInput, Resolution};
    crate::keys::winit_input::install(w.window(), keyboard.physical.clone(), keyboard.keymap.clone());
    let keymap = keyboard.keymap.clone();
    let physical = keyboard.physical.clone();
    let weak = w.as_weak();
    w.on_key_input(move |text, ctrl, alt, shift, repeat| {
        // Taken, not read: a code is only valid for the press it came with.
        let physical = physical.take();
        let Some(w) = weak.upgrade() else { return false };
        let input = KeyInput { text: text.into(), physical, ctrl, alt, shift, repeat };
        let context = Context {
            library: w.get_screen() == 0,
            grid: w.get_album_grid(),
            queue: w.get_screen() == 2,
            search_focused: w.get_search_focused(),
            view: key_view(&w),
        };
        match keymap.resolve(&input, context, Instant::now()) {
            Resolution::Run(action) => {
                run_key_action(&w, action);
                true
            }
            Resolution::Swallow => true,
            Resolution::Ignore => false,
        }
    });
}
/// What is shown, for `keys::Context::view`: a pending `g` must not
/// complete after the screen, section or open album/artist changed.
fn key_view(w: &MainWindow) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    (
        w.get_screen(),
        w.get_active_section(),
        w.get_album_detail(),
        w.get_artist_detail(),
        w.get_artist_tracks(),
        w.get_playlist_detail(),
    )
        .hash(&mut h);
    h.finish()
}
/// Each action calls an existing window function: the ones the 0.5 key
/// handler called, `next`/`previous` (the transport buttons) and the
/// clamped `move-selection` for first/last.
fn run_key_action(w: &MainWindow, action: crate::keys::Action) {
    use crate::keys::Action;
    // 0.6-A4: on the Queue screen the list keys drive the queue cursor
    // (selection, never playback); the Library cursor stays where it was.
    if w.get_screen() == 2 {
        match action {
            Action::CursorUp => return w.invoke_move_queue_cursor(-1),
            Action::CursorDown => return w.invoke_move_queue_cursor(1),
            Action::CursorFirst => return w.invoke_move_queue_cursor(-SELECTION_JUMP),
            Action::CursorLast => return w.invoke_move_queue_cursor(SELECTION_JUMP),
            Action::Activate => return w.invoke_queue_activate(),
            Action::MoveItemDown => return w.invoke_queue_move(true),
            Action::MoveItemUp => return w.invoke_queue_move(false),
            _ => {}
        }
    }
    let row = if w.get_album_grid() { w.get_art_columns() } else { 1 };
    match action {
        Action::FocusSearch => w.invoke_focus_search(),
        Action::Back => w.invoke_go_back(),
        Action::SelectAll => w.invoke_select_all(),
        Action::Dismiss if w.get_actions_open() => w.set_actions_open(false),
        Action::Dismiss => w.invoke_go_back(),
        Action::TogglePlay => w.invoke_toggle(),
        Action::CursorUp => w.invoke_move_selection(-row),
        Action::CursorDown => w.invoke_move_selection(row),
        Action::CursorLeft => w.invoke_move_selection(-1),
        Action::CursorRight => w.invoke_move_selection(1),
        // move-selection clamps to the loaded page and scrolls into view.
        Action::CursorFirst => w.invoke_move_selection(-SELECTION_JUMP),
        Action::CursorLast => w.invoke_move_selection(SELECTION_JUMP),
        Action::Activate => w.invoke_activate_selection(),
        Action::NextTrack => w.invoke_next(),
        Action::PreviousTrack => w.invoke_previous(),
        // Bound to the Queue screen only (handled above).
        Action::MoveItemDown | Action::MoveItemUp => {}
    }
}
/// 0.6-A4 keyboard move of the queue row at `cursor`: the occurrence and
/// the `before` anchor of the same `DragQueue` a mouse drag would send.
/// `None` is a silent no-op: an edge row, the playing row, no row.
/// Down puts the row after its next neighbour (before the one after that,
/// or at the end); up puts it before its previous neighbour. Crossing the
/// playing row is allowed, as it is for a drag.
pub(crate) fn queue_key_move(
    order: &[QueueEntryId],
    accepted: Option<QueueEntryId>,
    cursor: usize,
    down: bool,
) -> Option<(QueueEntryId, Option<QueueEntryId>)> {
    let occurrence = *order.get(cursor)?;
    if Some(occurrence) == accepted {
        return None;
    }
    if down {
        if cursor + 1 >= order.len() {
            return None;
        }
        Some((occurrence, order.get(cursor + 2).copied()))
    } else {
        Some((occurrence, Some(*order.get(cursor.checked_sub(1)?)?)))
    }
}
/// How long a sent keyboard move blocks the next one while the queue
/// revision it was based on is still displayed. A press inside it would
/// only fail as stale; a lost reply cannot block moves for longer.
const QUEUE_MOVE_SETTLE: std::time::Duration = std::time::Duration::from_secs(1);
pub struct UserInterface {
    pub window: Option<MainWindow>,
    bridge: Bridge,
    setup: Option<SetupHandle>,
    last_setup: Option<SetupState>,
    artwork: Option<ArtworkLoader>,
    can_background: bool,
    dark_mode: bool,
    compact_window: bool,
    appearance: Option<Rc<RefCell<crate::preferences::Preferences>>>,
    dense: bool,
    screen: i32,
    previous_screen: i32,
    queue_open: bool,
    marked: Rc<RefCell<HashSet<ItemId>>>,
    last_playlists: Option<Arc<Vec<liteplayer_library::PlaylistSummary>>>,
    imports: Option<Rc<RefCell<ImportJobs>>>,
    discovery: Option<Rc<RefCell<DiscoveryJobs>>>,
    folder_path: String,
    window_size: Option<slint::PhysicalSize>,
    search_focused: bool,
    displayed: Rc<RefCell<Projection>>,
    wanted: Rc<Cell<u64>>,
    query: String,
    navigation: Rc<RefCell<Vec<ViewContext>>>,
    selected: i32,
    restore_context: Rc<RefCell<Option<ViewContext>>>,
    pending_scroll: Rc<Cell<Option<(u64,f32,f32)>>>,
    last_rows: Option<Arc<Vec<liteplayer_library::ItemSummary>>>,
    last_queue: Option<Arc<Vec<super::adapter::QueueRow>>>,
    last_accepted: Option<QueueEntryId>,
    last_waiting: Option<Arc<Vec<OccurrenceOrigin>>>,
    // Queue summary: duration of everything after the current occurrence
    // (or of the whole queue when nothing is current), rebuilt with the rows.
    queue_tail_ms: i64,
    pub rendered_frames: Rc<Cell<u64>>,
    pub last_frame_ns: Rc<Cell<u64>>,
    pub rendering_observed: bool,
    started: Instant,
    pub timings: Rc<RefCell<UiTimings>>,
    keyboard: crate::keys::Keyboard,
}
impl UserInterface {
    pub fn query_versions(&self) -> (u64, u64, usize) {
        let p = self.displayed.borrow();
        (self.wanted.get(), p.search_generation, p.rows.len())
    }
    pub fn new(bridge: Bridge) -> Self {
        Self {
            window: None,
            displayed: Rc::new(RefCell::new(bridge.snapshot())),
            bridge,
            setup: None,
            last_setup: None,
            artwork: None,
            can_background: false,
            // Paper Light for new users; a saved `dark` preference in
            // `.appearance.json` still wins (see `configure_imports`).
            dark_mode: false,
            compact_window: false,
            appearance: None,
            dense: false,
            screen: 0,
            previous_screen: 0,
            queue_open: false,
            marked: Rc::default(),
            last_playlists: None,
            imports: None,
            discovery: None,
            folder_path: String::new(),
            window_size: None,
            search_focused: false,
            wanted: Rc::new(Cell::new(1)),
            query: String::new(),
            navigation: Rc::new(RefCell::new(vec![])),
            selected: 0,
            restore_context: Rc::new(RefCell::new(None)),
            pending_scroll: Rc::new(Cell::new(None)),
            last_rows: None,
            last_queue: None,
            keyboard: crate::keys::Keyboard {
                keymap: crate::keys::Keymap::new(crate::keys::MatchMode::from_env()),
                ..Default::default()
            },
            last_accepted: None,
            last_waiting: None,
            queue_tail_ms: 0,
            rendered_frames: Rc::new(Cell::new(0)),
            last_frame_ns: Rc::new(Cell::new(0)),
            rendering_observed: false,
            started: Instant::now(),
            timings: Rc::new(RefCell::new(UiTimings::default())),
        }
    }
    pub fn configure_setup(&mut self, setup: SetupHandle) { self.setup = Some(setup); }
    pub fn configure_imports(&mut self, database: std::path::PathBuf) {
        match crate::preferences::Preferences::open(&database, ".appearance.json") {
            Ok(prefs) => {
                self.dark_mode = prefs.get("dark").as_bool().unwrap_or(self.dark_mode);
                self.dense = prefs.get("dense").as_bool().unwrap_or(self.dense);
                self.compact_window = prefs.get("compact").as_bool().unwrap_or(false);
                self.appearance = Some(Rc::new(RefCell::new(prefs)));
            }
            Err(e) => self.bridge.report_error(format!("Could not read appearance settings: {e}")),
        }
        self.discovery = Some(Rc::new(RefCell::new(DiscoveryJobs::with_slots(database.clone(), self.bridge.network_slots.clone()))));
        self.imports = Some(Rc::new(RefCell::new(ImportJobs::new(database))));
    }
    pub fn configure_artwork(&mut self, database: std::path::PathBuf) {
        self.artwork = ArtworkLoader::start(database).ok();
    }
    pub fn allow_background(&mut self) { self.can_background = true; }
    /// Synthetic key press for the control socket and tests: `Ctrl+KeyK`,
    /// `KeyK text:л`, `Shift+KeyJ`, `Enter`, `j` (see `keys::SyntheticKey`).
    /// Modifiers are pressed around the key as a keyboard would.
    pub fn send_key(&self, spec: &str) -> Result<(), String> {
        use slint::platform::{Key, WindowEvent};
        let key = crate::keys::SyntheticKey::parse(spec)?;
        let w = self.window.as_ref().ok_or("Show UI first")?;
        let modifiers: Vec<slint::SharedString> = [
            (key.ctrl, Key::Control),
            (key.alt, Key::Alt),
            (key.shift, Key::Shift),
        ]
        .into_iter()
        .filter(|(on, _)| *on)
        .map(|(_, k)| k.into())
        .collect();
        for m in &modifiers {
            self.keyboard.physical.set(None);
            w.window().dispatch_event(WindowEvent::KeyPressed { text: m.clone() });
        }
        self.keyboard.physical.set(key.physical);
        w.window().dispatch_event(WindowEvent::KeyPressed { text: key.text.clone() });
        self.keyboard.physical.set(None);
        w.window().dispatch_event(WindowEvent::KeyReleased { text: key.text });
        for m in modifiers.into_iter().rev() {
            w.window().dispatch_event(WindowEvent::KeyReleased { text: m });
        }
        Ok(())
    }
    pub fn show(&mut self) -> Result<(), slint::PlatformError> {
        if self.window.is_none() {
            self.attach()?;
        }
        self.refresh();
        self.window.as_ref().unwrap().show()
    }
    pub fn hide(&self) -> Result<(), slint::PlatformError> {
        if !self.can_background { return Err(slint::PlatformError::Other("No restore channel".into())); }
        if let Some(w) = &self.window {
            w.hide()?;
        }
        Ok(())
    }
    pub fn release(&mut self) -> Result<(), slint::PlatformError> {
        if let Some(jobs) = &self.discovery { jobs.borrow_mut().close(); }
        if let Some(w) = self.window.take() {
            if self.displayed.borrow().search_generation==self.wanted.get() {
                let mut context=capture_context(&w,&self.displayed.borrow());
                if let Some((g,x,y))=self.pending_scroll.get() { if g==self.wanted.get() {context.track_scroll=x;context.entity_scroll=y;} }
                *self.restore_context.borrow_mut()=Some(context);
            }
            self.dark_mode = w.get_dark_mode();
            self.dense = w.get_dense();
            self.compact_window = w.get_compact_window();
            self.screen = w.get_screen();
            self.previous_screen = w.get_previous_screen();
            self.queue_open = w.get_queue_open();
            self.query = w.get_query().to_string();
            self.selected = w.get_selected();
            self.search_focused = w.get_search_focused();
            self.folder_path = w.get_folder_path().to_string();
            self.window_size = Some(w.window().size());
            w.hide()?;
        }
        self.last_rows = None;
        self.last_setup = None;
        self.last_queue = None;
        self.last_waiting = None;
        self.last_playlists = None;
        if let Some(artwork) = &mut self.artwork {
            artwork.redraw();
        }
        // UI-only retained projection is not a source/authority owner.
        Ok(())
    }
    fn attach(&mut self) -> Result<(), slint::PlatformError> {
        let w = MainWindow::new()?;
        let covers = w.global::<CoverArt>();
        covers.on_monogram(|name| super::artwork::placeholder_monogram(&name).into());
        covers.on_tone(|name| super::artwork::placeholder_tone(&name));
        let frames = self.rendered_frames.clone();
        let last_frame = self.last_frame_ns.clone();
        let started = self.started;
        self.rendering_observed = w
            .window()
            .set_rendering_notifier(move |state, _| {
                if matches!(state, slint::RenderingState::AfterRendering) {
                    frames.set(frames.get().saturating_add(1));
                    last_frame.set(started.elapsed().as_nanos() as u64);
                }
            })
            .is_ok();
        w.set_app_version(env!("CARGO_PKG_VERSION").into());
        let b = self.bridge.clone();
        w.on_shuffle_queue(move || {
            if let Err(message) = b.send(Command::Shuffle { expected_revision: b.snapshot().session.queue_revision }) {
                b.report_error(message);
            }
        });
        let b = self.bridge.clone();
        w.on_cycle_repeat(move || {
            use liteplayer_runtime::application::RepeatMode;
            let mode = match b.snapshot().session.repeat {
                RepeatMode::Off => RepeatMode::All,
                RepeatMode::All => RepeatMode::One,
                RepeatMode::One => RepeatMode::Off,
            };
            if let Err(message) = b.send(Command::SetRepeat(mode)) {
                b.report_error(message);
            }
        });
        w.invoke_set_dark_mode(self.dark_mode);
        w.set_dense(self.dense);
        w.set_compact_window(self.compact_window);
        let appearance = self.appearance.clone();
        let appearance_window = w.as_weak();
        let compact_window = Cell::new(self.compact_window);
        let normal_size = Cell::new(self.window_size.filter(|_| !self.compact_window));
        w.on_appearance_changed(move || {
            let Some(w) = appearance_window.upgrade() else { return };
            let compact = w.get_compact_window();
            if compact != compact_window.replace(compact) {
                if compact {
                    normal_size.set(Some(w.window().size()));
                    w.window().set_size(slint::LogicalSize::new(760., 620.));
                } else if let Some(size) = normal_size.get() {
                    w.window().set_size(size);
                } else {
                    w.window().set_size(slint::LogicalSize::new(1120., 720.));
                }
            }
            if let Some(store) = &appearance
                && let Err(error) = store.borrow_mut().set([
                    ("dark", w.get_dark_mode().into()),
                    ("dense", w.get_dense().into()),
                    ("compact", w.get_compact_window().into()),
                ])
            {
                w.set_dialog_error(format!("Could not save appearance: {error}").into());
            }
        });
        let b = self.bridge.clone();
        w.on_set_radio(move || {
            if let Err(message) = b.send(Command::SetRadio(!b.snapshot().radio)) {
                b.report_error(message);
            }
        });
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let weak = w.as_weak();
        w.on_favorite(move || {
            let Some(w) = weak.upgrade() else { return };
            let projection = displayed.borrow();
            if projection.search_generation == wanted.get()
                && let Some(item) = projection.rows.get(w.get_selected() as usize)
                && item.available && item.id.0 > 0
                && let Err(message) = b.toggle_favorite(item.id)
            {
                b.report_error(message);
            }
        });
        w.set_screen(self.screen);
        w.set_previous_screen(self.previous_screen);
        w.set_queue_open(self.queue_open);
        w.set_can_background(self.can_background);
        w.set_setup_enabled(self.setup.is_some());
        w.set_folder_path(self.folder_path.clone().into());
        if let Some(size) = self.window_size {
            w.window().set_size(size);
        } else if self.compact_window {
            w.window().set_size(slint::LogicalSize::new(760., 620.));
        }
        if let Some(setup) = self.setup.clone() {
            let rescan = setup.clone();
            w.on_rescan(move |i| {
                if let Some(path) = usize::try_from(i).ok().and_then(|i| rescan.state().roots.get(i).cloned()) { rescan.request(Some(path)); }
            });
            let remove = setup.clone();
            w.on_remove_folder(move |i| {
                if let Some(path) = usize::try_from(i).ok().and_then(|i| remove.state().roots.get(i).cloned()) {
                    remove.remove(path);
                }
            });
            let add = setup.clone();
            w.on_add_folder(move |path| add.request(Some(std::path::PathBuf::from(path.as_str()))));
            w.on_browse_folder(move || setup.request(None));
        }
        let nav=self.navigation.clone();let bridge=self.bridge.clone();let wanted=self.wanted.clone();let weak=w.as_weak();let restore=self.restore_context.clone();
        w.on_browse(move |index| {
            if let Some(w)=weak.upgrade() {
                nav.borrow_mut().clear();restore.borrow_mut().take();
                let view = match index {
                    1 => LibraryView::Albums,
                    2 => LibraryView::Artists,
                    3 => LibraryView::Playlists,
                    4 => LibraryView::Listening(liteplayer_library::ListeningView::Favorites),
                    5 => LibraryView::Listening(liteplayer_library::ListeningView::History),
                    6 => LibraryView::Listening(liteplayer_library::ListeningView::Recommendations),
                    _ => LibraryView::Tracks,
                };
                w.set_screen(0);
                w.set_active_section(index.clamp(0, 3));
                w.set_query("".into());start_view(&w,&bridge,&wanted,bridge.browse(view));
            }
        });
        let nav=self.navigation.clone();let bridge=self.bridge.clone();let displayed=self.displayed.clone();let wanted=self.wanted.clone();let weak=w.as_weak();
        w.on_open_entity(move |index| {
            let Some(w)=weak.upgrade() else{return};let p=displayed.borrow();
            if p.search_generation!=wanted.get(){return;}
            if let Some(e)=usize::try_from(index).ok().and_then(|i|p.entities.get(i)) {
                if nav.borrow().len()>=16 { w.set_error("Navigation limit reached; go Back first".into());return; }
                nav.borrow_mut().push(capture_context(&w,&p));w.set_query("".into());start_view(&w,&bridge,&wanted,bridge.browse(e.view));
            }
        });
        let nav=self.navigation.clone();let bridge=self.bridge.clone();let displayed=self.displayed.clone();let wanted=self.wanted.clone();let weak=w.as_weak();
        w.on_open_track(move |album| {
            let Some(w)=weak.upgrade() else{return};let p=displayed.borrow();
            if p.search_generation!=wanted.get(){return;}
            if let Some(item)=usize::try_from(w.get_selected()).ok().and_then(|i|p.rows.get(i)) {
                if nav.borrow().len()>=16 { w.set_error("Navigation limit reached; go Back first".into());return; }
                nav.borrow_mut().push(capture_context(&w,&p));w.set_query("".into());start_view(&w,&bridge,&wanted,bridge.open_track(item.id,album));
            }
        });
        let bridge = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let weak = w.as_weak();
        w.on_sort_tracks(move || {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            if p.search_generation == wanted.get() {
                let view = if p.view == LibraryView::RecentlyAdded { LibraryView::Tracks } else { LibraryView::RecentlyAdded };
                start_view(&w, &bridge, &wanted, bridge.browse(view));
            }
        });
        let bridge = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let weak = w.as_weak();
        w.on_artist_tab(move |tracks| {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            if p.search_generation != wanted.get() { return; }
            let artist = match p.view {
                LibraryView::Artist(id) | LibraryView::ArtistTracks(id) => id,
                _ => return,
            };
            let view = if tracks { LibraryView::ArtistTracks(artist) } else { LibraryView::Artist(artist) };
            if view != p.view { start_view(&w, &bridge, &wanted, bridge.browse(view)); }
        });
        let nav=self.navigation.clone();let bridge=self.bridge.clone();let wanted=self.wanted.clone();let weak=w.as_weak();let restore=self.restore_context.clone();
        w.on_back(move || {
            if let Some(w)=weak.upgrade() {
                if let Some(context)=nav.borrow_mut().pop() {
                    w.set_query(context.page.query_text.clone().into());
                    start_view(&w,&bridge,&wanted,bridge.restore_page(&context.page));
                    *restore.borrow_mut()=Some(context);
                }
            }
        });
        let bridge=self.bridge.clone();let displayed=self.displayed.clone();let wanted=self.wanted.clone();let weak=w.as_weak();
        w.on_album_action(move |play| {
            let p=displayed.borrow();if p.search_generation!=wanted.get(){return;}
            if let super::adapter::LibraryView::Album(album)=p.view {
                if let Err(e)=bridge.send(Command::Album {album,revision:p.library_revision,play}) { if let Some(w)=weak.upgrade(){w.set_error(e.into());} }
            }
        });
        w.set_query(self.query.clone().into());
        w.set_selected(self.selected);
        if self.search_focused { w.invoke_focus_search(); }
        let weak = w.as_weak();
        let b = self.bridge.clone();
        let wanted = self.wanted.clone();
        let timings = self.timings.clone();
        let restore=self.restore_context.clone();
        let nav = self.navigation.clone();
        let displayed = self.displayed.clone();
        let search = move |text: slint::SharedString, global: bool| {
            restore.borrow_mut().take();
            let at = Instant::now();
            if let Some(w) = weak.upgrade() {
                if global && text.is_empty() && !nav.borrow().is_empty() {
                    w.invoke_back();
                    return;
                }
                let previous = displayed.borrow();
                let retain_context = global && !text.is_empty() && previous.query_text.is_empty()
                    && !matches!(previous.view, LibraryView::Tracks)
                    && previous.search_generation == wanted.get();
                let context = retain_context.then(|| capture_context(&w, &previous));
                drop(previous);
                let request = if global { b.global_search(text.to_string()) } else { b.search(text.to_string(), false) };
                match request {
                    Ok(g) => {
                        if let Some(context) = context { nav.borrow_mut().push(context); }
                        if global { w.set_active_section(0); }
                        let mut t = timings.borrow_mut();
                        t.search_callback_to_request_ns = Some(at.elapsed().as_nanos() as u64);
                        t.search_requested_at = Some(Instant::now());
                        wanted.set(g);
                        w.set_selected(-1);w.set_track_scroll(0.0);w.set_entity_scroll(0.0);
                        w.set_library_status("Searching…".into());
                        w.set_has_next(false);
                        w.set_can_first(false);
                        w.set_actions_open(false);
                        w.set_entities(ModelRc::default());
                        w.set_tracks(ModelRc::default());
                    }
                    Err(e) => {
                        wanted.set(0);
                        w.set_selected(-1);
                        w.set_tracks(ModelRc::default());
                        w.set_entities(ModelRc::default());
                        w.set_has_next(false);
                        w.set_library_status("Search unavailable".into());
                        b.report_error(e.clone());
                        w.set_error(e.into());
                    }
                }
            }
        };
        let search = Rc::new(search);
        let global_search = search.clone();
        w.on_search(move |text| search(text, false));
        w.on_global_search(move |text| global_search(text, true));

        let b = self.bridge.clone();
        w.on_set_volume(move |value| {
            if let Err(e) = b.set_volume(value) { b.report_error(e); }
        });
        let b = self.bridge.clone();
        w.on_set_muted(move |muted| {
            if let Err(e) = b.set_muted(muted) { b.report_error(e); }
        });
        let b = self.bridge.clone();
        let weak = w.as_weak();
        w.on_dismiss_error(move || {
            b.report_error(String::new());
            if let Some(w) = weak.upgrade() { w.set_error("".into()); }
        });

        attach_keyboard(&w, &self.keyboard);
        self.attach_playlist_controls(&w);
        self.attach_import_controls(&w);
        self.attach_source_controls(&w);
        #[derive(Clone, Copy, PartialEq)]
        enum Slot { Play, PlayNext, Add }
        for (action, slot) in [
            (LibraryAction::PlayNow, Slot::Play),
            (LibraryAction::PlayNext, Slot::PlayNext),
            (LibraryAction::Append, Slot::Add),
        ] {
            let weak = w.as_weak();
            let b = self.bridge.clone();
            let displayed = self.displayed.clone();
            let wanted = self.wanted.clone();
            let timings = self.timings.clone();
            let marked = self.marked.clone();
            let discovery = self.discovery.clone();
            let callback = move || {
                let at = Instant::now();
                let requested_ns = b.elapsed_ns();
                let Some(w) = weak.upgrade() else { return };
                let p = displayed.borrow();
                b.note(&format!(
                    "UI selection action={action:?} displayed={} wanted={} selected={}",
                    p.search_generation,
                    wanted.get(),
                    w.get_selected()
                ));
                if p.search_generation != wanted.get() {
                    let message =
                        "Search is still updating; select a result when it is ready".to_string();
                    b.report_error(message.clone());
                    w.set_error(message.into());
                    return;
                }
                let marked = marked.borrow();
                if let (LibraryView::Playlist(playlist), Some(jobs)) = (p.view, &discovery) {
                    let selected: Vec<_> = if action != LibraryAction::PlayNow && !marked.is_empty() {
                        p.playlist_entries.iter().enumerate().filter_map(|(i, entry)| {
                            p.row_key(i).filter(|key| marked.contains(key)).map(|_| (i, *entry))
                        }).collect()
                    } else {
                        let index = w.get_selected() as usize;
                        p.playlist_entries.get(index).map(|entry| (index, *entry)).into_iter().collect()
                    };
                    let saved_audio = w.get_online_enabled() && selected.iter().any(|(i, _)| {
                        p.playlist_audio.get(*i).and_then(|provider| *provider).is_some_and(|provider| {
                            w.get_discovery_providers().row_data(provider as usize) == Some(true)
                        })
                    });
                    if saved_audio || (action != LibraryAction::PlayNow && !selected.is_empty()) {
                        let entries = selected.into_iter().map(|(_, entry)| entry).collect();
                        match jobs.borrow_mut().queue_playlist(playlist, Some(entries), p.session.queue_revision,
                            liteplayer_runtime::application::MAX_QUEUE.saturating_sub(p.session.order.len()), action)
                        {
                            Ok(()) => w.set_discovery_busy(true),
                            Err(message) => { b.report_error(message.clone()); w.set_error(message.into()); }
                        }
                        return;
                    }
                }
                if action == LibraryAction::PlayNow && w.get_can_review()
                    && p.rows.get(w.get_selected() as usize).is_some_and(|row| !row.available)
                {
                    drop(p);
                    w.invoke_online_action(0, "".into());
                    return;
                }
                let command = if action != LibraryAction::PlayNow && !marked.is_empty() {
                    Some(Command::QueueSelection {
                        items: p.rows.iter().enumerate().filter(|(i, _)| p.row_key(*i).is_some_and(|key| marked.contains(&key))).map(|(_, item)| item.clone()).collect(),
                        revision: p.library_revision,
                        play_next: action == LibraryAction::PlayNext,
                    })
                } else {
                    usize::try_from(w.get_selected()).ok().and_then(|i| p.rows.get(i))
                        .map(|item| Command::Select {
                            item: item.clone(),
                            revision: p.library_revision,
                            action,
                        })
                };
                if let Some(command) = command {
                    match b.send(command) {
                        Ok(()) if action == LibraryAction::PlayNow => {
                            let mut t = timings.borrow_mut();
                            t.play_requested_ns = Some(requested_ns);
                            t.play_callback_to_adapter_ns = Some(at.elapsed().as_nanos() as u64);
                        }
                        Ok(()) => {}
                        Err(e) => {
                            b.report_error(e.clone());
                            w.set_error(e.into());
                        }
                    }
                } else {
                    let message = "Select a track first".to_string();
                    b.report_error(message.clone());
                    w.set_error(message.into());
                }
            };
            match slot {
                Slot::Play => w.on_play(callback),
                Slot::PlayNext => w.on_play_next(callback),
                Slot::Add => w.on_add(callback),
            }
        }
        let b = self.bridge.clone();
        let weak = w.as_weak();
        w.on_previous(move || {
            // UX-Q01: the adapter decides restart-vs-history from the
            // confirmed snapshot; the button itself never guesses.
            if let Err(e) = b.send(Command::Previous)
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let weak = w.as_weak();
        let b = self.bridge.clone();
        w.on_toggle(move || {
            let command = if matches!(b.snapshot().session.transport,
                PlaybackState::Closed | PlaybackState::Ended | PlaybackState::Paused)
            {
                Command::Resume
            } else {
                Command::Pause
            };
            if let Err(e) = b.send(command)
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let b = self.bridge.clone();
        let weak = w.as_weak();
        w.on_next(move || {
            if let Err(e) = b.send(Command::Next)
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let b = self.bridge.clone();
        let weak = w.as_weak();
        w.on_stop(move || {
            if let Err(e) = b.send(Command::Stop)
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let weak = w.as_weak();
        w.on_undo(move || {
            let p = displayed.borrow();
            if let Some(token) = p.session.undo.token
                && let Err(e) = b.send(Command::Undo {
                    expected_revision: p.session.queue_revision,
                    token,
                })
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let b = self.bridge.clone();
        let weak = w.as_weak();
        w.on_seek(move |seconds| {
            if seconds.is_finite()
                && seconds >= 0.0
                && let Err(e) = b.send(Command::Seek((seconds as f64 * 1000.0).round() as u64))
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let b = self.bridge.clone();
        let wanted = self.wanted.clone();
        let weak = w.as_weak();
        let restore=self.restore_context.clone();
        w.on_page(move |next| {
            restore.borrow_mut().take();
            if let Some(w) = weak.upgrade() {
                match b.search(w.get_query().to_string(), next) {
                    Ok(g) => {
                        wanted.set(g);w.set_selected(-1);w.set_track_scroll(0.0);w.set_entity_scroll(0.0);w.set_entities(ModelRc::default());
                        w.set_library_status("Loading…".into());
                        w.set_has_next(false);
                        w.set_tracks(ModelRc::default());
                    }
                    Err(e) => {
                        b.report_error(e.clone());
                        w.set_error(e.into());
                    }
                }
            }
        });
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let weak = w.as_weak();
        w.on_remove(move |index| {
            let p = displayed.borrow();
            if let Some(row) = usize::try_from(index)
                .ok()
                .and_then(|i| p.queue.get(i))
                && let Err(e) = b.send(Command::Remove {
                    expected_revision: p.session.queue_revision, occurrence: row.occurrence,
                })
                && let Some(w) = weak.upgrade()
            {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        // 0.6-A4: keyboard moves reuse the drag contract (identity +
        // anchor + revision); Enter plays the selected occurrence itself.
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let weak = w.as_weak();
        let in_flight: Rc<Cell<Option<(u64, Instant)>>> = Rc::default();
        w.on_queue_move(move |down| {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            let revision = p.session.queue_revision;
            if in_flight.get().is_some_and(|(r, at)| r == revision && at.elapsed() < QUEUE_MOVE_SETTLE) {
                return;
            }
            let order: Vec<QueueEntryId> = p.queue.iter().map(|q| q.occurrence).collect();
            let accepted = p.session.accepted.as_ref().map(|a| a.entry.id);
            let Ok(cursor) = usize::try_from(w.get_queue_cursor()) else { return };
            let Some((occurrence, before)) = queue_key_move(&order, accepted, cursor, down) else { return };
            w.set_keyboard_cursor(true);
            match b.send(Command::DragQueue { expected_revision: revision, occurrence, before }) {
                Ok(()) => in_flight.set(Some((revision, Instant::now()))),
                Err(e) => {
                    b.report_error(e.clone());
                    w.set_error(e.into());
                }
            }
        });
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let weak = w.as_weak();
        w.on_queue_activate(move || {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            let Some(row) = usize::try_from(w.get_queue_cursor()).ok().and_then(|i| p.queue.get(i)) else { return };
            if let Err(e) = b.send(Command::PlayQueued {
                expected_revision: p.session.queue_revision, occurrence: row.occurrence,
            }) {
                b.report_error(e.clone());
                w.set_error(e.into());
            }
        });
        let weak = w.as_weak();
        let can_background = self.can_background;
        w.on_hide_ui(move || {
            if !can_background { return; }
            if let Some(w) = weak.upgrade() {
                let _ = w.hide();
            }
        });
        let b = self.bridge.clone();
        w.on_quit(move || b.shutdown());
        let displayed = self.displayed.clone();
        w.on_lib_payload(move |index| {
            // Built once at drag start from the *displayed* page: the payload
            // is the library item identity, so a page flip mid-drag cannot
            // silently insert a different track.
            let p = displayed.borrow();
            p.row_key(index as usize)
                .map(|key| drag_payload(LIB_PAYLOAD_PREFIX, key.0.to_string()))
                .unwrap_or_default()
        });
        w.on_q_payload(move |occurrence| {
            // The delegate passes its own occurrence identity straight from
            // the authoritative projection.
            drag_payload(QUEUE_PAYLOAD_PREFIX, occurrence.to_string())
        });
        let displayed = self.displayed.clone();
        let weak = w.as_weak();
        w.on_q_can_drop(move |target: i32, before: bool, transfer: DataTransfer| {
            // Drop feedback + validity from the confirmed projection. In
            // particular: the playing occurrence is never a valid target and
            // a stale payload never becomes one.
            let Some(w) = weak.upgrade() else { return false };
            let p = displayed.borrow().clone();
            let playing = p.session.accepted.as_ref().map(|a| a.entry.id);
            let payload_ok = match parse_payload(&transfer) {
                DragPayload::Lib(id) => p.row_index(ItemId(id)).is_some_and(|i| p.rows[i].available),
                DragPayload::Occ(src) => {
                    // The source must still be a live occurrence and must not
                    // be the playing one (its DragArea is disabled anyway).
                    Some(src) != playing
                        && p.queue.iter().any(|r| r.occurrence == src)
                }
                DragPayload::Unknown => false,
            };
            let target_ok = match target {
                -1 => p.queue.is_empty(),
                t if t >= 0 => match p.queue.get(t as usize) {
                    // Insertion relative to the playing occurrence can create
                    // an unreachable region (above the current track); it is
                    // not offered at all.
                    Some(row) => Some(row.occurrence) != playing,
                    None => false,
                },
                _ => false,
            };
            let ok = target_ok && payload_ok;
            if ok {
                if target >= 0 {
                    w.set_drop_index(target);
                    w.set_drop_after(!before);
                } else {
                    w.set_drop_index(-1);
                    w.set_drop_after(false);
                }
                w.set_drop_zone_active(true);
            }
            ok
        });
        let b = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let weak = w.as_weak();
        w.on_q_drop(move |target, before, transfer| {
            if let Some(w) = weak.upgrade() {
                w.set_drop_zone_active(false);
                w.set_drop_index(-1);
                w.set_drop_after(false);
            }
            let p = displayed.borrow().clone();
            let payload = parse_payload(&transfer);
            b.note(&format!("drag dropped target={target} payload={payload:?}"));
            if p.search_generation != wanted.get() {
                let message = "Library is updating; drop again when it is ready".to_string();
                b.report_error(message.clone());
                if let Some(w) = weak.upgrade() {
                    w.set_error(message.into());
                }
                return;
            }
            let playing = p.session.accepted.as_ref().map(|a| a.entry.id);
            let target_row = usize::try_from(target).ok().and_then(|i| p.queue.get(i).cloned());
            let fail = |message: &str| {
                b.report_error(message.to_string());
                if let Some(w) = weak.upgrade() {
                    w.set_error(message.into());
                }
            };
            if target >= 0 && target_row.is_none() {
                fail("The drop target left the queue; try again");
                return;
            }
            match payload {
                DragPayload::Lib(_) => {
                    // Library → Queue = Copy. The payload holds the item
                    // identity; the current displayed page resolves it into
                    // the exact Select contract UX-Q01 uses.
                    let DragPayload::Lib(item_id) = payload else { unreachable!("arm checked") };
                    let Some(item) = p.row_index(ItemId(item_id)).and_then(|index| p.rows.get(index)).filter(|item| item.available).cloned() else {
                        fail("The dragged track left this page; drag it again");
                        return;
                    };
                    // `before` carries the insertion side: row top half =
                    // before the target, bottom half = after it. An empty
                    // queue targets the head, so the half is meaningless.
                    let after = !before && target >= 0;
                    let waiting_target = if target < 0 {
                        // Placeholder drop: if the queue grew meanwhile, the
                        // head is still the deterministic empty-queue choice.
                        None
                    } else if let Some(row) = target_row {
                        Some(row.occurrence)
                    } else {
                        fail("The drop target left the queue; try again");
                        return;
                    };
                    if let Err(e) = b.send(Command::Select {
                        item,
                        revision: p.library_revision,
                        action: LibraryAction::DropAt {
                            expected_revision: p.session.queue_revision, target: waiting_target, after,
                        },
                    }) {
                        fail(&e);
                    }
                }
                DragPayload::Occ(src) => {
                    // Queue → Queue = Move. `before` is the identity of the
                    // next waiting occurrence (None = end of the queue).
                    if Some(src) == playing {
                        fail(PLAYING_GUARD);
                        return;
                    }
                    if !p.queue.iter().any(|r| r.occurrence == src) {
                        fail("The dragged queue item is gone; try again");
                        return;
                    }
                    let before_id = if before {
                        target_row.as_ref().map(|r| r.occurrence)
                    } else {
                        // Dropping in the lower half: insert directly before
                        // the *next* row (None at the end of the queue).
                        let Some(target_pos) = target_row.as_ref()
                            .map(|r| {
                                p.queue.iter().position(|q| q.occurrence == r.occurrence)
                            })
                            .flatten() else {
                                fail("The drop target left the queue; try again");
                                return;
                            };
                        p.queue.get(target_pos + 1).map(|r| r.occurrence)
                    };
                    if let Err(e) = b.send(Command::DragQueue {
                        expected_revision: p.session.queue_revision, occurrence: src, before: before_id,
                    }) {
                        fail(&e);
                    }
                }
                DragPayload::Unknown => {
                    fail("Unsupported drag payload");
                }
            }
        });
        let weak = w.as_weak();
        w.on_drag_reset(move || {
            // Fires from drag-finished for cancelled drags and releases
            // outside every drop target; confirmed queue state is untouched.
            if let Some(w) = weak.upgrade() {
                w.set_drop_zone_active(false);
                w.set_drop_index(-1);
                w.set_drop_after(false);
            }
        });
        let b = self.bridge.clone();
        w.window().on_close_requested(move || {
            b.shutdown();
            slint::CloseRequestResponse::KeepWindowShown
        });
        self.window = Some(w);
        Ok(())
    }
    fn attach_playlist_controls(&self, w: &MainWindow) {
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let marked = self.marked.clone();
        let weak = w.as_weak();
        w.on_select_row(move |index, extend| {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            if p.search_generation != wanted.get() { return; }
            let Some(key) = usize::try_from(index).ok().and_then(|i| p.row_key(i)) else { return };
            let previous_index = w.get_selected();
            w.set_selected(index);
            let mut marked = marked.borrow_mut();
            if extend {
                if marked.is_empty() {
                    // The focused row remains part of the first extended selection.
                    if let Some(previous) = p.row_key(previous_index as usize) {
                        marked.insert(previous);
                    }
                }
                if !marked.remove(&key) { marked.insert(key); }
            } else {
                marked.clear();
            }
            set_marked(&w, &p, &marked);
        });
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let marked = self.marked.clone();
        let weak = w.as_weak();
        w.on_select_all(move || {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            if p.search_generation != wanted.get() || p.rows.is_empty() { return; }
            let mut marked = marked.borrow_mut();
            *marked = (0..p.rows.len()).filter_map(|i| p.row_key(i)).collect();
            set_marked(&w, &p, &marked);
            w.set_actions_open(true);
        });

        let bridge = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let marked = self.marked.clone();
        let weak = w.as_weak();
        w.on_edit_playlist(move |operation, name, index| {
            let Some(w) = weak.upgrade() else { return };
            let p = displayed.borrow();
            if p.search_generation != wanted.get() { return; }
            let selection = usize::try_from(w.get_selected()).ok();
            let selected = selection.and_then(|i| p.rows.get(i));
            let edit = match (operation, p.view) {
                (0, LibraryView::Playlists) => PlaylistEdit::Create(name.to_string()),
                (1, LibraryView::Playlist(id)) => PlaylistEdit::Rename(id, name.to_string()),
                (2, LibraryView::Playlist(id)) => PlaylistEdit::Delete(id),
                (3, _) => {
                    let Some(list) = usize::try_from(index).ok().and_then(|i| p.playlists.get(i)) else { return };
                    let marked = marked.borrow();
                    let tracks = if marked.is_empty() {
                        selected.iter().filter(|track| track.id.0 > 0).map(|track| track.id).collect()
                    } else {
                        p.rows.iter().enumerate().filter(|(i, track)| track.id.0 > 0 && p.row_key(*i).is_some_and(|key| marked.contains(&key))).map(|(_, track)| track.id).collect()
                    };
                    PlaylistEdit::Add(list.id, tracks)
                }
                (4, LibraryView::Playlist(id)) => {
                    let Some(entry) = selection.and_then(|i| p.playlist_entries.get(i)) else { return };
                    PlaylistEdit::Remove(id, *entry)
                }
                _ => return,
            };
            if operation <= 1 && (name.trim().is_empty() || name.trim().len() > 256 || name.trim().chars().any(char::is_control)) {
                w.set_dialog_error("Enter a name of up to 256 UTF-8 bytes.".into());
                return;
            }
            match bridge.edit_playlist(edit) {
                Ok(()) => {
                    w.invoke_dismiss_dialog();
                    if operation == 2 { w.invoke_back(); }
                }
                Err(error) => bridge.report_error(error),
            }
        });

        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        w.on_is_playlist_payload(move |transfer| {
            let p = displayed.borrow();
            matches!(p.view, LibraryView::Playlist(_)) && p.search_generation == wanted.get()
                && matches!(parse_payload(&transfer), DragPayload::Lib(id) if p.row_index(ItemId(id)).is_some())
        });
        let bridge = self.bridge.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        w.on_move_playlist_track(move |index, before_half, transfer| {
            let p = displayed.borrow();
            if p.search_generation != wanted.get() { return; }
            if let (LibraryView::Playlist(playlist), DragPayload::Lib(id), Ok(index)) =
                (p.view, parse_payload(&transfer), usize::try_from(index))
            {
                if !p.row_index(ItemId(id)).is_some() || index >= p.rows.len() { return; }
                let anchor = p.playlist_entries.get(index + usize::from(!before_half)).copied();
                if let Err(error) = bridge.edit_playlist(PlaylistEdit::Move { playlist, entry: PlaylistEntryId(-id), before: anchor }) {
                    bridge.report_error(error);
                }
            }
        });
    }
    fn show_source_candidates(w: &MainWindow, candidates: &[Candidate], selection: i32) {
        w.set_discovery_selection(-1);
        w.set_discovery_rows(Rc::new(VecModel::from(candidates.iter()
            .map(|candidate| slint::SharedString::from(candidate.label())).collect::<Vec<_>>())).into());
        w.set_discovery_checkable(Rc::new(VecModel::from(candidates.iter()
            .map(Candidate::checkable).collect::<Vec<_>>())).into());
        w.set_discovery_playable(Rc::new(VecModel::from(candidates.iter()
            .map(Candidate::playable).collect::<Vec<_>>())).into());
        w.set_discovery_saveable(Rc::new(VecModel::from(candidates.iter()
            .map(Candidate::confirmable).collect::<Vec<_>>())).into());
        w.set_discovery_browser(Rc::new(VecModel::from(candidates.iter()
            .map(|candidate| slint::SharedString::from(candidate.browser_label())).collect::<Vec<_>>())).into());
        w.set_discovery_selection(selection);
    }

    fn attach_source_controls(&self, w: &MainWindow) {
        let Some(jobs) = self.discovery.clone() else { return };
        w.set_online_enabled(jobs.borrow().network());
        w.set_preferred_source(jobs.borrow().preferred().label().into());
        w.set_catalog_url(jobs.borrow().server().into());
        w.set_discovery_providers(Rc::new(VecModel::from(jobs.borrow().enabled())).into());

        let weak = w.as_weak();
        let gate = jobs.clone();
        w.on_change_network(move |enable| {
            let Some(w) = weak.upgrade() else { return };
            let mut jobs = gate.borrow_mut();
            jobs.set_network(enable);
            w.set_online_enabled(enable);
            Self::show_source_candidates(&w, jobs.candidates(), -1);
            w.set_online_url("".into());
            w.set_online_status(if enable {
                "Network enabled for this session. Find Source sends titles and artists to enabled providers, including YouTube if yt-dlp is enabled."
            } else {
                "Network disabled. Local files remain available."
            }.into());
        });
        let weak = w.as_weak();
        let providers = jobs.clone();
        w.on_toggle_provider(move |index| {
            let Some(w) = weak.upgrade() else { return };
            let mut jobs = providers.borrow_mut();
            if let Err(message) = jobs.toggle_provider(index as usize) {
                w.set_online_status(message.into());
                return;
            }
            w.set_discovery_providers(Rc::new(VecModel::from(jobs.enabled())).into());
            Self::show_source_candidates(&w, jobs.candidates(), -1);
            w.set_online_status("Provider setting updated. Refresh to search again.".into());
        });

        let weak = w.as_weak();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let batch = jobs.clone();
        w.on_playlist_source_action(move |action| {
            let Some(w) = weak.upgrade() else { return };
            let mut jobs = batch.borrow_mut();
            if action == 4 {
                jobs.close();
                w.set_playlist_match_rows(ModelRc::default());
                return;
            }
            if action == 8 {
                jobs.stop_download();
                w.set_playlist_source_status("Stopping after the current transfer…".into());
                return;
            }
            let p = displayed.borrow();
            let LibraryView::Playlist(playlist) = p.view else { return };
            if p.search_generation != wanted.get() { return; }
            let result = match action {
                0 => {
                    w.set_playlist_match_rows(ModelRc::default());
                    w.set_playlist_source_status("Preview exact matches for entries that still need a source.".into());
                    w.set_dialog(11);
                    return;
                }
                6 => {
                    w.set_playlist_download_needed(false);
                    w.set_dialog(12);
                    jobs.check_playlist_downloads(playlist)
                }
                7 => jobs.download_playlist(playlist),
                1 | 2 => jobs.match_playlist(playlist, action == 2),
                3 => jobs.apply_playlist_matches(),
                5 => jobs.queue_playlist(playlist, None, p.session.queue_revision,
                    liteplayer_runtime::application::MAX_QUEUE.saturating_sub(p.session.order.len()), LibraryAction::Append),
                _ => return,
            };
            match result {
                Ok(()) => {
                    if action != 5 { w.set_playlist_match_rows(ModelRc::default()); }
                    w.set_discovery_busy(true);
                    w.set_playlist_source_status(match action {
                        3 => "Saving matches…",
                        5 => "Checking saved and local sources for the queue…",
                        6 => "Checking downloaded and local files…",
                        7 => "Looking for downloadable recordings…",
                        _ => "Matching playlist entries…",
                    }.into());
                }
                Err(message) => w.set_playlist_source_status(message.into()),
            }
        });

        let weak = w.as_weak();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let searches = jobs.clone();
        w.on_online_action(move |action, url| {
            let Some(w) = weak.upgrade() else { return };
            let mut jobs = searches.borrow_mut();
            let result = match action {
                0 | 1 => {
                    let p = displayed.borrow();
                    let entry = if action == 0 {
                        if p.search_generation != wanted.get() { return; }
                        let Some(entry) = p.playlist_entries.get(w.get_selected() as usize) else { return };
                        Some(*entry)
                    } else { None };
                    w.set_discovery_track(entry.is_some());
                    Self::show_source_candidates(&w, &[], -1);
                    w.set_online_url("".into());
                    w.set_dialog(10);
                    jobs.open(entry)
                }
                2 => {
                    let online = jobs.network();
                    jobs.search(online, None)
                }
                3 => jobs.search(false, Some(url.to_string())),
                4 => { jobs.close(); return; }
                5 => {
                    jobs.cancel();
                    w.set_online_status("Source discovery cancelled.".into());
                    return;
                }
                6 => jobs.search_catalogs(url.to_string()),
                7 => {
                    match jobs.cycle_preferred() {
                        Ok(()) => {
                            w.set_preferred_source(jobs.preferred().label().into());
                            Self::show_source_candidates(&w, jobs.candidates(), -1);
                        }
                        Err(message) => w.set_online_status(message.into()),
                    }
                    return;
                }
                8 => {
                    match jobs.set_server(url.as_str()) {
                        Ok(()) => {
                            w.set_catalog_url(jobs.server().into());
                            Self::show_source_candidates(&w, jobs.candidates(), -1);
                            w.set_online_status("Server setting saved.".into());
                        }
                        Err(message) => w.set_online_status(message.into()),
                    }
                    return;
                }
                _ => return,
            };
            match result {
                Ok(()) => {
                    w.set_discovery_busy(true);
                    w.set_online_status(if action == 3 { "Checking HTTPS audio…" } else { "Finding sources…" }.into());
                }
                Err(message) => w.set_online_status(message.into()),
            }
        });

        let weak = w.as_weak();
        let checking = jobs.clone();
        let check_window = w.as_weak();
        w.on_check_source(move |index| {
            let Some(w) = check_window.upgrade() else { return };
            match checking.borrow_mut().check(index as usize) {
                Ok(()) => {
                    w.set_discovery_busy(true);
                    w.set_online_status("Checking audio…".into());
                }
                Err(message) => w.set_online_status(message.into()),
            }
        });
        let browser = jobs.clone();
        let browse_window = w.as_weak();
        w.on_browse_source(move |index| {
            let Some(w) = browse_window.upgrade() else { return };
            if let Some(url) = browser.borrow().browser_link(index as usize) {
                w.invoke_open_source_link(url.into());
            }
        });
        let queue = jobs.clone();
        let queue_window = w.as_weak();
        w.on_queue_source(move |index, play_next| {
            let Some(w) = queue_window.upgrade() else { return };
            let action = if play_next { LibraryAction::PlayNext } else { LibraryAction::Append };
            match queue.borrow_mut().act_with_queue(index as usize, false, action) {
                Ok(()) => {
                    w.set_discovery_busy(true);
                    w.set_online_status("Preparing queue source…".into());
                }
                Err(message) => w.set_online_status(message.into()),
            }
        });
        w.on_source_candidate(move |index, save| {
            let Some(w) = weak.upgrade() else { return };
            match jobs.borrow_mut().act(index as usize, save) {
                Ok(()) => {
                    w.set_discovery_busy(true);
                    w.set_online_status(if save { "Saving source…" } else { "Opening source…" }.into());
                }
                Err(message) => w.set_online_status(message.into()),
            }
        });
    }

    fn refresh_sources(&self, w: &MainWindow) {
        let Some(jobs) = &self.discovery else { return };
        let (update, pending, progress) = {
            let mut jobs = jobs.borrow_mut();
            let progress = jobs.download_progress();
            (jobs.poll(), jobs.pending(), progress)
        };
        if pending && w.get_dialog() == 12 && let Some(progress) = progress {
            w.set_playlist_source_status(format!("Checking {} of {} · {}", progress.index, progress.total, progress.title).into());
        }
        if w.get_discovery_busy() != pending { w.set_discovery_busy(pending); }
        match update {
            Some(Ok(SourceUpdate::Checked(index, _))) => {
                Self::show_source_candidates(w, jobs.borrow().candidates(), index as i32);
                w.set_online_status("Audio verified. You can play this source.".into());
            }
            Some(Ok(SourceUpdate::Search(results, appended))) => {
                let jobs = jobs.borrow();
                let count = results.candidates.len();
                let selection = if appended && count == 1 {
                    jobs.candidates().len() as i32 - 1
                } else {
                    jobs.candidates().iter().position(Candidate::confirmed).map_or(-1, |index| index as i32)
                };
                Self::show_source_candidates(w, jobs.candidates(), selection);
                let mut message = if appended {
                    if count == 0 { "Could not open HTTPS audio.".into() } else { "HTTPS audio available. Verify the recording before saving.".into() }
                } else if w.get_discovery_track() || !w.get_online_query().trim().is_empty() {
                    format!("{} · {} candidates", results.title, count)
                } else {
                    "Enable the network to search catalogs or check a public audio URL.".into()
                };
                if !results.notes.is_empty() {
                    message.push('\n');
                    message.push_str(&results.notes.join("
"));
                }
                w.set_online_status(message.into());
            }
            Some(Ok(SourceUpdate::Saved(index))) => {
                Self::show_source_candidates(w, jobs.borrow().candidates(), index as i32);
                w.set_online_status("Source saved for this playlist entry.".into());
                let view = self.displayed.borrow().view;
                start_view(w, &self.bridge, &self.wanted, self.bridge.browse(view));
            }
            Some(Ok(SourceUpdate::PlaylistMatched(preview))) => {
                let failed = if preview.search_failures == 0 { String::new() } else {
                    format!(" · {} catalog or audio checks failed", preview.search_failures)
                };
                let suggestions = if preview.youtube_suggestions == 0 { String::new() } else {
                    format!("\n{} unresolved tracks have YouTube candidates. Use Find Source to review them.", preview.youtube_suggestions)
                };
                w.set_playlist_source_status(format!("{} exact matches · {} existing sources kept · {} unresolved{failed}{suggestions}",
                    preview.labels.len(), preview.kept, preview.unresolved).into());
                w.set_playlist_match_rows(Rc::new(VecModel::from(preview.labels.into_iter()
                    .map(slint::SharedString::from).collect::<Vec<_>>())).into());
            }
            Some(Ok(SourceUpdate::PlaylistMatchesSaved(count))) => {
                w.set_playlist_source_status(format!("Saved {count} exact matches.").into());
                let view = self.displayed.borrow().view;
                start_view(w, &self.bridge, &self.wanted, self.bridge.browse(view));
            }
            Some(Ok(SourceUpdate::PlaylistDownloadChecked(state))) => {
                if w.get_dialog() == 12 {
                    w.set_playlist_download_needed(state.missing > 0);
                    let detail = if state.missing == 0 {
                        "All tracks are available offline."
                    } else {
                        "Downloads use licensed Internet Archive files and your own server."
                    };
                    w.set_playlist_source_status(format!(
                        "{} already downloaded · {} other local entries · {} missing.\n{detail}",
                        state.downloaded, state.local, state.missing,
                    ).into());
                    let view = self.displayed.borrow().view;
                    start_view(w, &self.bridge, &self.wanted, self.bridge.browse(view));
                }
            }
            Some(Ok(SourceUpdate::PlaylistDownloaded(report))) => {
                if w.get_dialog() == 12 {
                    let prefix = if report.cancelled { "Download stopped. " } else { "" };
                    let detail = report.first_error.map_or(String::new(), |error| format!("\n{error}"));
                    let folder = if report.downloaded > 0 { format!("\n{}", report.folder.display()) } else { String::new() };
                    w.set_playlist_download_needed(report.remaining > 0);
                    w.set_playlist_source_status(format!(
                        "{prefix}{} new files · {} already downloaded · {} other local entries · {} without a downloadable source · {} failed · {} still missing{detail}{folder}",
                        report.downloaded, report.already_downloaded, report.local, report.unavailable, report.failed, report.remaining,
                    ).into());
                }
                let view = self.displayed.borrow().view;
                start_view(w, &self.bridge, &self.wanted, self.bridge.browse(view));
            }
            Some(Ok(SourceUpdate::PlaylistQueued(preview))) => {
                let count = preview.sources.len();
                let skipped = preview.skipped;
                let command = Command::QueuePlaylist { expected_revision: preview.queue_revision,
                    sources: preview.sources, action: preview.action };
                match self.bridge.send(command) {
                    Ok(()) if w.get_dialog() == 11 => w.set_playlist_source_status(
                        format!("Sent {count} tracks to the queue · {skipped} unavailable skipped.").into()),
                    Ok(()) => {}
                    Err(message) if w.get_dialog() == 11 => w.set_playlist_source_status(message.into()),
                    Err(message) => self.bridge.report_error(message),
                }
            }
            Some(Ok(SourceUpdate::Play(Playback::Browser(link), _))) => {
                w.set_online_status("Opening in your browser…".into());
                w.invoke_open_source_link(link.into());
            }
            Some(Ok(SourceUpdate::Play(playback, action))) => {
                let command = match playback {
                    Playback::Local(item, revision) => Command::Select { item, revision, action },
                    Playback::Remote(source, item) => Command::PlayOnline { source, item, action },
                    Playback::Browser(_) => unreachable!(),
                };
                match self.bridge.send(command) {
                    Ok(()) => w.invoke_dismiss_dialog(),
                    Err(message) => w.set_online_status(message.into()),
                }
            }
            Some(Err(message)) if matches!(w.get_dialog(), 11 | 12) => w.set_playlist_source_status(message.into()),
            Some(Err(message)) if w.get_dialog() == 10 => w.set_online_status(message.into()),
            Some(Err(message)) => self.bridge.report_error(message),
            None => {}
        }
    }

    fn request_csv_picker(
        w: &MainWindow,
        imports: &RefCell<ImportJobs>,
        picker: impl FnOnce(&Cancellation) -> Result<Option<PathBuf>, String> + Send + 'static,
    ) {
        match imports.borrow_mut().choose_csv(picker) {
            Ok(()) => w.set_import_busy(true),
            Err(message) => w.set_dialog_error(message.into()),
        }
    }

    fn read_import_path(w: &MainWindow, jobs: &mut ImportJobs, path: PathBuf) -> Result<(), String> {
        jobs.read(path)?;
        w.set_dialog_error("".into());
        w.set_import_ready(false);
        w.set_import_existing(false);
        w.set_import_rows(ModelRc::default());
        Ok(())
    }

    fn attach_import_controls(&self, w: &MainWindow) {
        let Some(imports) = self.imports.clone() else { return };
        w.set_imports_enabled(true);
        let weak = w.as_weak();
        let picker_jobs = imports.clone();
        let picker_window = w.as_weak();
        w.on_choose_spotify_csv(move || {
            if let Some(w) = picker_window.upgrade() {
                Self::request_csv_picker(&w, &picker_jobs, super::csv_picker::choose_csv);
            }
        });
        let review_jobs = imports.clone();
        let displayed = self.displayed.clone();
        let wanted = self.wanted.clone();
        let review_window = w.as_weak();
        w.on_review_match(move |index| {
            let Some(w) = review_window.upgrade() else { return };
            let mut jobs = review_jobs.borrow_mut();
            let result = if index < 0 {
                let p = displayed.borrow();
                if p.search_generation != wanted.get() { return; }
                let Some(entry) = p.playlist_entries.get(w.get_selected() as usize) else { return };
                w.set_dialog(9);
                w.set_review_matches(ModelRc::default());
                w.set_review_available(ModelRc::default());
                jobs.review(*entry)
            } else {
                jobs.confirm(index as usize)
            };
            match result {
                Ok(()) => {
                    w.set_import_busy(true);
                    w.set_review_status(if index < 0 { "Searching local library…" } else { "Saving selected match…" }.into());
                }
                Err(message) => w.set_review_status(message.into()),
            }
        });
        w.on_import_action(move |action, value| {
            let Some(w) = weak.upgrade() else { return };
            let mut jobs = imports.borrow_mut();
            let result = match action {
                0 => Self::read_import_path(&w, &mut jobs, PathBuf::from(value.as_str())),
                1 | 2 => jobs.save(value.to_string(), action == 2),
                3 | 4 => {
                    jobs.close();
                    w.set_import_ready(false);
                    w.set_import_existing(false);
                    w.set_import_rows(ModelRc::default());
                    w.set_import_status("".into());
                    if action == 3 { w.set_import_path("".into()); }
                    return;
                }
                _ => return,
            };
            match result {
                Ok(()) => {
                    w.set_import_busy(true);
                    w.set_import_status(if action == 0 { "Reading playlist…" } else { "Saving playlist…" }.into());
                }
                Err(message) => w.set_import_status(message.into()),
            }
        });
    }

    fn refresh_import(&self, w: &MainWindow) {
        let Some(jobs) = &self.imports else { return };
        let (update, pending) = {
            let mut jobs = jobs.borrow_mut();
            (jobs.poll(), jobs.pending())
        };
        if w.get_import_busy() != pending { w.set_import_busy(pending); }
        match update {
            Some(Ok(Update::CsvChosen(Ok(Some(path))))) if w.get_dialog() == 8 => {
                w.set_import_path(path.to_string_lossy().as_ref().into());
                match Self::read_import_path(w, &mut jobs.borrow_mut(), path) {
                    Ok(()) => {
                        w.set_import_busy(true);
                        w.set_import_status("Reading playlist…".into());
                    }
                    Err(message) => w.set_dialog_error(message.into()),
                }
            }
            Some(Ok(Update::CsvChosen(Err(message)))) if w.get_dialog() == 8 => {
                w.set_dialog_error(message.into());
            }
            Some(Ok(Update::CsvChosen(_))) => {}
            Some(Ok(Update::Preview(preview, existing))) => {
                let summary = format!("{} tracks · {} possible repeats · {} with missing fields · {} issues",
                    preview.len(), preview.duplicates, preview.incomplete, preview.issue_count);
                w.set_import_status(if existing.is_some() {
                    format!("{summary}\nThis file has already been imported.")
                } else { summary }.into());
                w.set_import_name(preview.name.as_str().into());
                w.set_import_ready(!preview.is_empty());
                w.set_import_existing(existing.is_some());
                let rows = preview.issues.iter().take(12)
                    .map(|issue| format!("Line {} · {}", issue.line, issue.message))
                    .chain(preview.recordings().take(24).enumerate().map(|(i, r)| {
                        let title = if r.title.is_empty() { "(Unknown track)" } else { &r.title };
                        format!("{}. {} · {}", i + 1, title, r.artists.join(", "))
                    })).map(slint::SharedString::from).collect::<Vec<_>>();
                w.set_import_rows(Rc::new(VecModel::from(rows)).into());
            }
            Some(Ok(Update::Saved(result))) => {
                let id = match result {
                    liteplayer_library::ImportResult::Created(id) | liteplayer_library::ImportResult::Existing(id) => id,
                };
                if w.get_dialog() == 8 {
                    let result = self.bridge.browse(LibraryView::Playlist(id));
                    let displayed = self.displayed.borrow();
                    self.navigation.borrow_mut().push(capture_context(w, &displayed));
                    w.invoke_dismiss_dialog();
                    start_view(w, &self.bridge, &self.wanted, result);
                }
            }
            Some(Ok(Update::Review(review))) => {
                let confidence = match review.confidence {
                    liteplayer_library::Confidence::Exact => "Exact match",
                    liteplayer_library::Confidence::Likely => "Likely match",
                    liteplayer_library::Confidence::Ambiguous => "Needs review",
                    liteplayer_library::Confidence::None => "No local matches",
                };
                w.set_review_status(format!("{} · {confidence}", review.metadata.title).into());
                let labels = review.candidates.iter().map(|candidate| {
                    let item = &candidate.item;
                    format!("{} · {} · {} · {}", item.title, item.artist, item.album, candidate.evidence).into()
                }).collect::<Vec<slint::SharedString>>();
                w.set_review_matches(Rc::new(VecModel::from(labels)).into());
                w.set_review_available(Rc::new(VecModel::from(review.candidates.iter().map(|candidate| candidate.item.available).collect::<Vec<_>>())).into());
            }
            Some(Ok(Update::Matched)) => {
                if w.get_dialog() == 9 { w.invoke_dismiss_dialog(); }
            }
            Some(Err(message)) => {
                if w.get_dialog() == 9 { w.set_review_status(message.into()); }
                else { w.set_import_status(message.into()); }
            }
            None => {}
        }
    }

    pub fn refresh(&mut self) {
        if self.window.is_none() {
            return;
        }
        let p = self.bridge.snapshot();
        self.refresh_projection(&p);
        if let Some(w) = &self.window {
            self.refresh_import(w);
            self.refresh_sources(w);
        }
        if let (Some(w), Some(setup)) = (&self.window, &self.setup) {
            let state = setup.state();
            if self.last_setup.as_ref().is_none_or(|old| old.roots != state.roots) {
                w.set_source_paths(Rc::new(VecModel::from(
                    state.roots.iter().map(|p| p.to_string_lossy().into_owned().into())
                        .collect::<Vec<slint::SharedString>>()
                )).into());
            }
            if self.last_setup.as_ref() != Some(&state) {
                w.set_setup_busy(state.busy);
                w.set_setup_status(state.message.clone().into());
                self.last_setup = Some(state);
            }
        }
    }
    /// Apply one snapshot to the window. Split from `refresh` so RCG-07
    /// regression tests can drive confirmed snapshots without an audio owner.
    pub(crate) fn refresh_projection(&mut self, p: &Projection) {
        let Some(w) = &self.window else { return };
        let compact = w.get_compact_window()
            || (w.window().size().width as f32) / w.window().scale_factor() < 1050.0;
        w.set_radio_on(p.radio);
        if w.get_compact() != compact { w.set_compact(compact); }
        if self.last_playlists.as_ref().is_none_or(|lists| !Arc::ptr_eq(lists, &p.playlists)) && w.get_dialog() != 6 {
            w.set_playlist_names(Rc::new(VecModel::from(p.playlists.iter()
                .map(|list| slint::SharedString::from(list.name.as_str())).collect::<Vec<_>>())).into());
            self.last_playlists = Some(p.playlists.clone());
        }
        let library_matches = p.search_generation != 0 && p.search_generation == self.wanted.get();
        if library_matches {
            let previous_selection=if self.displayed.borrow().search_generation==p.search_generation {selected_identity(w,&self.displayed.borrow())}else{None};
            if self
                .last_rows
                .as_ref()
                .is_none_or(|old| !Arc::ptr_eq(old, &p.rows))
            {
                let old = self.displayed.borrow();
                let mut marked = self.marked.borrow_mut();
                if old.search_generation != p.search_generation {
                    marked.clear();
                } else if !marked.is_empty() {
                        let visible = (0..p.rows.len()).filter_map(|i| p.row_key(i)).collect::<HashSet<_>>();
                        marked.retain(|id| visible.contains(id));
                }
                set_marked(w, p, &marked);
                let selected = (old.search_generation == p.search_generation)
                    .then(|| {
                        usize::try_from(w.get_selected())
                            .ok()
                            .and_then(|i| old.row_key(i))
                    })
                    .flatten();
                let selected = selected
                    .and_then(|id| p.row_index(id))
                    .map_or(0, |i| i as i32);
                // In a partly numbered album an untagged track shows a dash, so
                // its row position never reads as a track number.
                let numbered = p.numbers.values().any(|&(_, track)| track > 0);
                let rows = p
                    .rows
                    .iter()
                    .enumerate()
                    .map(|(i, r)| TrackRow {
                        title: r.title.clone().into(),
                        number: match track_label(p.numbers.get(&r.id).copied()) {
                            label if label.is_empty() && numbered => "–".into(),
                            label => label.into(),
                        },
                        artist: r.artist.clone().into(),
                        album: r.album.clone().into(),
                        duration: format!("{}:{:02}", r.duration_ms.max(0) / 60000, r.duration_ms.max(0) / 1000 % 60).into(),
                        available: r.available,
                        identity: p.row_key(i).unwrap_or(r.id).0.to_string().into(),
                    })
                    .collect::<Vec<_>>();
                w.set_tracks(Rc::new(VecModel::from(rows)).into());
                w.set_track_statuses(Rc::new(VecModel::from(
                    p.playlist_statuses.iter().map(|&(label, _)| slint::SharedString::from(label)).collect::<Vec<_>>()
                )).into());
                w.set_playlist_audio_providers(Rc::new(VecModel::from(p.playlist_audio.iter()
                    .map(|provider| provider.map_or(-1, |provider| provider as i32)).collect::<Vec<_>>())).into());
                w.set_selected(if p.rows.is_empty() { -1 } else { selected });
                self.last_rows = Some(p.rows.clone());
            }
            if !Arc::ptr_eq(&self.displayed.borrow().entities, &p.entities) || w.get_entities().row_count() != p.entities.len() {
            if !p.entities.is_empty() { w.set_selected(w.get_selected().max(0).min(p.entities.len() as i32 - 1)); }
            w.set_entities(Rc::new(VecModel::from(p.entities.iter().map(|e| TrackRow {
                title: e.title.clone().into(), artist: e.detail.clone().into(),
                album: "".into(), duration: "".into(), available: true, identity: "".into(), number: "".into(),
            }).collect::<Vec<_>>())).into());
            }
            w.set_current_track_id(p.current.as_ref().filter(|r| r.item.id.0 > 0).map(|r| r.item.id.0.to_string()).unwrap_or_default().into());
            w.set_active_section(match p.view {
                LibraryView::Albums | LibraryView::Album(_) => 1,
                LibraryView::Artists | LibraryView::Artist(_) | LibraryView::ArtistTracks(_) => 2,
                LibraryView::Playlists | LibraryView::Playlist(_) => 3,
                LibraryView::Listening(_) => 4,
                _ => 0,
            });
            w.set_heading(p.heading.clone().into());
            w.set_view_detail(p.view_detail.clone().into());
            w.set_album_detail(matches!(p.view, LibraryView::Album(_)));
            let facts = p.album.clone().filter(|_| matches!(p.view, LibraryView::Album(_))).unwrap_or_default();
            w.set_album_artist(facts.artist.clone().into());
            let complete = !p.has_next && p.rows.len() as i64 == facts.tracks;
            let total = complete.then(|| p.rows.iter().map(|r| r.duration_ms.max(0)).sum());
            w.set_album_meta(album_meta(&facts.year, facts.tracks, total).into());
            w.set_artist_detail(matches!(p.view, LibraryView::Artist(_)));
            w.set_artist_tracks(matches!(p.view, LibraryView::ArtistTracks(_)));
            w.set_playlist_detail(matches!(p.view, LibraryView::Playlist(_)));
            w.set_listening_view(matches!(p.view, LibraryView::Listening(_)));
            w.set_recent_sort(p.view == LibraryView::RecentlyAdded);
            w.set_can_first(p.page_start.is_some() || (p.rows.is_empty() && p.library_status.contains("First page")));
            w.set_can_back(!self.navigation.borrow().is_empty());
            let restore=self.restore_context.borrow_mut().take();
            let identity=restore.as_ref().and_then(|c|c.selection).or(previous_selection);
            if let Some(identity)=identity {
                let index=match identity {Selection::Track(id)=>p.row_index(id),Selection::Entity(view)=>p.entities.iter().position(|e|e.view==view)};
                w.set_selected(index.map_or(-1,|i|i as i32));
            }
            if let Some(context)=restore {
                if context.page.library_revision==p.library_revision {
                    // ListView clamps content-y before its new rows have layout.
                    // Restore after one frame, guarded against a newer navigation intent.
                    let target=(p.search_generation,context.track_scroll,context.entity_scroll);
                    self.pending_scroll.set(Some(target));
                    let pending=self.pending_scroll.clone();let wanted=self.wanted.clone();let weak=w.as_weak();
                    slint::Timer::single_shot(std::time::Duration::from_millis(30),move || {
                        if wanted.get()==target.0 && pending.get()==Some(target) {
                            if let Some(w)=weak.upgrade() {w.set_track_scroll(target.1);w.set_entity_scroll(target.2);pending.set(None);}
                        }
                    });
                }
                if context.search_focus {w.invoke_focus_search();}else{w.invoke_focus_results();}
            }
            w.set_library_status(p.library_status.clone().into());
            w.set_has_next(p.has_next);
            let mut t = self.timings.borrow_mut();
            if t.presented_generation != p.search_generation {
                t.presented_generation = p.search_generation;
                t.search_request_to_projection_ns = t
                    .search_requested_at
                    .map(|at| at.elapsed().as_nanos() as u64);
            }
        } else if p.search_generation == 0 && self.wanted.get() != 0 {
            w.set_library_status(p.library_status.clone().into());
        }
        let s = &p.session;
        w.set_ready(p.ready);
        w.set_transport_active(p.ready && !matches!(
            s.transport,
            PlaybackState::Closed | PlaybackState::Ended | PlaybackState::Paused
                | PlaybackState::ShuttingDown | PlaybackState::Shutdown
        ));
        w.set_muted(s.muted);
        if !w.get_changing_volume() { w.set_volume_value(s.volume); }
        let accepted = s.accepted.as_ref();
        let current = p.current.as_ref();
        w.set_now_title(
            current
                .map_or("Nothing playing".into(), |r| r.item.title.clone())
                .into(),
        );
        // Same name the library gives an untagged album, so the placeholder
        // monogram and tone match the album grid and the album spread.
        let album = current.map_or("", |r| if r.item.album.is_empty() { super::artwork::UNKNOWN_ALBUM } else { r.item.album.as_str() });
        if w.get_now_album() != album { w.set_now_album(album.into()); }
        w.set_now_detail(
            current
                .map_or(String::new(), |r| {
                    [r.item.artist.as_str(), r.item.album.as_str(), if r.item.id.0 == 0 && s.remote.is_some() { "HTTPS audio" } else { "" }].into_iter()
                        .filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" · ")
                })
                .into(),
        );
        // Now Playing spread: the same facts, unglued, so each takes its own
        // line and an absent tag simply leaves its line out.
        w.set_now_artist(current.map_or("", |r| r.item.artist.as_str()).into());
        w.set_now_album_title(current.map_or("", |r| r.item.album.as_str()).into());
        w.set_now_facts(current.map_or(String::new(), |r| {
            let place = p.queue.iter().position(|q| q.occurrence == r.occurrence)
                .filter(|_| p.queue.len() > 1)
                .map(|i| format!("{} of {} in queue", i + 1, p.queue.len()));
            [
                (r.item.duration_ms > 0).then(|| time_label(r.item.duration_ms as f64 / 1000.0)),
                place,
                (r.item.id.0 == 0 && s.remote.is_some()).then(|| "HTTPS audio".to_string()),
            ].into_iter().flatten().collect::<Vec<_>>().join(" · ")
        }).into());
        // Next block: the reducer's own successor (repeat and skips included),
        // never a guess from queue order.
        let next = s.next_occurrence.and_then(|id| p.queue.iter().find(|q| q.occurrence == id));
        w.set_up_next(next.is_some());
        w.set_up_next_title(next.map_or("", |q| q.item.title.as_str()).into());
        w.set_up_next_artist(next.map_or("", |q| q.item.artist.as_str()).into());
        let next_album = next.map_or("", |q| if q.item.album.is_empty() { super::artwork::UNKNOWN_ALBUM } else { q.item.album.as_str() });
        if w.get_up_next_album() != next_album { w.set_up_next_album(next_album.into()); }
        let status = playback_label(&p);
        w.set_playback_status(status.into());
        let failure = match p.session.failure {
            Some(liteplayer_runtime::RuntimeError::RemoteSource(failure)) => Some(failure),
            _ => p.session.remote.and_then(|remote| remote.failure),
        };
        // A local or output failure explains itself too, not only online ones.
        let online_error = match p.session.failure {
            Some(error) => crate::messages::runtime(error),
            None if p.session.output_lost => {
                crate::messages::runtime(liteplayer_runtime::RuntimeError::OutputLost)
            }
            None => failure.map(transport_message).unwrap_or_default(),
        };
        w.set_error(if p.error.is_empty() { online_error } else { &p.error }.into());
        w.set_can_undo(s.undo.token.is_some());
        use liteplayer_runtime::application::RepeatMode;
        w.set_repeat_active(s.repeat != RepeatMode::Off);
        w.set_repeat_label(match s.repeat {
            RepeatMode::Off => "Repeat off",
            RepeatMode::All => "Repeat all",
            RepeatMode::One => "Repeat one",
        }.into());
        w.set_undo_unavailable(
            s.undo
                .reason
                .map_or(String::new(), |r| format!("{r:?}"))
                .into(),
        );
        w.set_current_origin(origin_label(s.current_origin).into());
        w.set_next_origin(origin_label(s.next_origin).into());
        // UX-Q02: the queue projection carries the authoritative occurrence
        // identity, the human label and the playing flag. It is only
        // rebuilt when the authoritative queue actually changed; drop
        // feedback never rewrites it.
        let accepted_id = accepted.map(|a| a.entry.id);
        if self.last_queue.as_ref().is_none_or(|old| !Arc::ptr_eq(old, &p.queue))
            || self.last_accepted != accepted_id
            || self
                .last_waiting
                .as_ref()
                .is_none_or(|old| !Arc::ptr_eq(old, &s.waiting_origins))
        {
            let origin_of = |q: &super::adapter::QueueRow| s.origins.get(&q.occurrence).copied().unwrap_or(InsertionOrigin::UnspecifiedLegacy);
            let current_at = p.queue.iter().position(|q| accepted_id == Some(q.occurrence));
            self.queue_tail_ms = p.queue.iter().skip(current_at.map_or(0, |i| i + 1))
                .map(|q| q.item.duration_ms.max(0)).sum();
            let mut groups = 0;
            let mut previous: Option<QueueGroup> = None;
            let rows: Vec<UpNextRow> = p
                .queue
                .iter()
                .enumerate()
                .map(|(i, q)| {
                    let group = queue_group(i, current_at, origin_of(q));
                    // A header opens every run of rows with the same origin
                    // (album runs also split by album id).
                    let (header, header_detail) = if previous != Some(group) {
                        groups += 1;
                        group_header(group, &q.item.album)
                    } else {
                        ("", String::new())
                    };
                    previous = Some(group);
                    UpNextRow {
                        occurrence: occurrence_hex(q.occurrence).into(),
                        label: format!("{}\n{}", q.item.title, q.item.artist).into(),
                        title: q.item.title.as_str().into(),
                        artist: q.item.artist.as_str().into(),
                        duration: if q.item.duration_ms > 0 { time_label(q.item.duration_ms as f64 / 1000.0) } else { String::new() }.into(),
                        playing: Some(i) == current_at,
                        origin: origin_label(Some(origin_of(q))).into(),
                        waiting: s
                            .waiting_origins
                            .iter()
                            .any(|o| o.occurrence == q.occurrence),
                        group: header.into(),
                        group_detail: header_detail.into(),
                        groups,
                    }
                })
                .collect();
            // 0.6-A4: the queue cursor follows its occurrence across a
            // reorder; a removed one leaves the cursor on the same row
            // index, clamped to the shorter queue.
            let cursor = w.get_queue_cursor();
            let followed = usize::try_from(cursor)
                .ok()
                .and_then(|i| w.get_upnext().row_data(i))
                .and_then(|old| rows.iter().position(|r| r.occurrence == old.occurrence));
            let cursor = match followed {
                Some(i) => i as i32,
                None if cursor < 0 || rows.is_empty() => -1,
                None => cursor.min(rows.len() as i32 - 1),
            };
            w.set_queue_current(current_at.map_or(-1, |i| i as i32));
            w.set_upnext(Rc::new(VecModel::from(rows)).into());
            w.set_queue_cursor(cursor);
            self.last_queue = Some(p.queue.clone());
            self.last_accepted = accepted_id;
            self.last_waiting = Some(s.waiting_origins.clone());
        }
        w.set_queue_revision(format!("rev {}", s.queue_revision).into());
        let summary = queue_summary(
            p.queue.len(),
            self.queue_tail_ms,
            p.current.as_ref().map(|r| {
                let played = s.position.map_or(0, |pos| (pos.as_nanos() / 1_000_000) as i64);
                (r.item.duration_ms - played).max(0)
            }),
        );
        if w.get_queue_summary() != summary.as_str() { w.set_queue_summary(summary.into()); }
        let duration = match s.duration {
            DurationKnowledge::Exact(d) => Some(d.as_nanos() as f64 / 1e9),
            _ => None,
        };
        let position = s.position.map(|p| p.as_nanos() as f64 / 1e9);
        w.set_position(position.unwrap_or(0.0) as f32);
        w.set_duration(duration.unwrap_or(0.0) as f32);
        w.set_can_seek(s.can_seek && position.is_some() && duration.is_some());
        // While the user is dragging the slider, the dragged preview value owns
        // the handle; confirmed engine updates must not stomp it. After release
        // (`scrubbing` is false again) the mirror resnaps to whatever the
        // Native Core confirmed — including a rejected or unchanged position.
        if !w.get_scrubbing() {
            w.set_scrub_value(position.unwrap_or(0.0) as f32);
        }
        w.set_position_text(
            match position {
                Some(pos) => format!(
                    "{} / {}",
                    time_label(pos),
                    duration.map_or("—".into(), time_label)
                ),
                None => "— / —".into(),
            }
            .into(),
        );
        if let Some(loader) = &mut self.artwork {
            let library_visible = library_matches && w.get_screen() == 0;
            let gallery_len = if library_visible && matches!(p.view, LibraryView::Albums | LibraryView::Artist(_)) {
                p.entities.len()
            } else {
                0
            };
            let start = (w.get_art_first().max(0) as usize).min(gallery_len);
            let end = (w.get_art_end().max(0) as usize).clamp(start, gallery_len);
            let view = ArtworkView {
                playing: p.current.as_ref().map(|row| ArtworkTarget::Track(row.item.id)),
                next: (w.get_screen() == 3)
                    .then(|| s.next_occurrence.and_then(|id| p.queue.iter().find(|q| q.occurrence == id)))
                    .flatten()
                    .map(|q| ArtworkTarget::Track(q.item.id)),
                detail: if library_visible {
                    match p.view {
                        LibraryView::Album(album) => Some(ArtworkTarget::Album(album)),
                        LibraryView::Playlist(_) => p.rows.iter().find(|item| item.available)
                            .map(|item| ArtworkTarget::Track(item.id)),
                        _ => None,
                    }
                } else {
                    None
                },
                gallery_len,
                gallery: p.entities[start..end].iter().enumerate().filter_map(|(offset, entity)| {
                    match entity.view {
                        LibraryView::Album(album) => Some((start + offset, ArtworkTarget::Album(album))),
                        _ => None,
                    }
                }).collect(),
            };
            if let Some(images) = loader.refresh(p.library_revision, view) {
                // Quiet mat tone for Now Playing; no picture, no tone.
                match super::artwork::cover_tone(&images.playing) {
                    Some((r, g, b)) => {
                        w.set_now_tone(slint::Color::from_rgb_u8(r, g, b));
                        w.set_now_has_tone(true);
                    }
                    None => w.set_now_has_tone(false),
                }
                w.set_up_next_cover(images.next);
                w.set_playing_cover(images.playing);
                w.set_playing_cover_large(images.playing_large);
                w.set_detail_cover(images.detail);
                w.set_gallery_covers(Rc::new(VecModel::from(images.gallery)).into());
            }
        }
        let reviewed = p.playlist_statuses.get(w.get_selected() as usize).is_some_and(|&(_, can_review)| can_review);
        if w.get_can_review() != reviewed { w.set_can_review(reviewed); }
        let mut displayed = self.displayed.borrow_mut();
        if library_matches {
            let dialog_playlists = (w.get_dialog() == 6).then(|| displayed.playlists.clone());
            *displayed = p.clone();
            if let Some(lists) = dialog_playlists { displayed.playlists = lists; }
        } else {
            // Queue actions still need the latest confirmed revision while a
            // different library page is loading.
            displayed.queue = p.queue.clone();
            displayed.session = p.session.clone();
        }
    }
}
fn set_marked(w: &MainWindow, page: &Projection, ids: &HashSet<ItemId>) {
    let mask = if ids.is_empty() { Vec::new() } else { (0..page.rows.len()).map(|i| page.row_key(i).is_some_and(|key| ids.contains(&key))).collect() };
    w.set_marked_count(ids.len() as i32);
    w.set_marked(Rc::new(VecModel::from(mask)).into());
}

/// Queue screen grouping: history before the current occurrence, the current
/// one, then runs by insertion origin.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum QueueGroup {
    Earlier,
    Current,
    Origin(InsertionOrigin),
}

fn queue_group(index: usize, current: Option<usize>, origin: InsertionOrigin) -> QueueGroup {
    match current {
        Some(c) if index < c => QueueGroup::Earlier,
        Some(c) if index == c => QueueGroup::Current,
        _ => QueueGroup::Origin(origin),
    }
}

/// Header label and, for albums, the album name (set in serif italic).
fn group_header(group: QueueGroup, album: &str) -> (&'static str, String) {
    match group {
        QueueGroup::Earlier => ("Earlier", String::new()),
        QueueGroup::Current => ("Now playing", String::new()),
        QueueGroup::Origin(InsertionOrigin::Album { .. }) => (
            "Album",
            if album.is_empty() { super::artwork::UNKNOWN_ALBUM.into() } else { album.into() },
        ),
        QueueGroup::Origin(InsertionOrigin::PlayNext) => ("Play next", String::new()),
        QueueGroup::Origin(InsertionOrigin::PlayNow) => ("Play now", String::new()),
        QueueGroup::Origin(InsertionOrigin::Append) => ("Added", String::new()),
        QueueGroup::Origin(InsertionOrigin::Drop) => ("Added by drag", String::new()),
        QueueGroup::Origin(InsertionOrigin::UnspecifiedLegacy) => ("Queued", String::new()),
    }
}

/// "3 tracks · 12 min left": count of the whole queue, time still to play
/// (rest of the current track plus everything after it). No time when no
/// duration is known.
fn queue_summary(tracks: usize, tail_ms: i64, current_left_ms: Option<i64>) -> String {
    let count = if tracks == 1 { "1 track".to_string() } else { format!("{tracks} tracks") };
    let left = tail_ms + current_left_ms.unwrap_or(0);
    if tracks == 0 || left <= 0 {
        return if tracks == 0 { String::new() } else { count };
    }
    let minutes = (left + 59_999) / 60_000;
    let time = if minutes >= 60 { format!("{} h {:02} min", minutes / 60, minutes % 60) } else { format!("{minutes} min") };
    format!("{count} · {time} {}", if current_left_ms.is_some() { "left" } else { "in total" })
}

fn origin_label(origin: Option<InsertionOrigin>) -> &'static str {
    match origin {
        None => "",
        Some(InsertionOrigin::UnspecifiedLegacy) => "Origin unavailable",
        Some(InsertionOrigin::PlayNow) => "Play now",
        Some(InsertionOrigin::PlayNext) => "Play next",
        Some(InsertionOrigin::Append) => "Added manually",
        Some(InsertionOrigin::Drop) => "Added by drag",
        Some(InsertionOrigin::Album { .. }) => "Album",
    }
}
pub fn playback_label(p: &Projection) -> &'static str {
    let s = &p.session;
    if s.unknown.is_some() {
        return "Playback unknown / owner failed";
    }
    if p.refreshing_link {
        // Stage 1: a stale YouTube link is being resolved again; this
        // outranks the failure left by the expired link.
        return "Getting link…";
    }
    if s.failure.is_some() {
        return "Playback error";
    }
    if s.output_lost {
        return "No audio output";
    }
    if !p.ready {
        return if p.retired {
            "Shutdown"
        } else {
            "Starting / unavailable"
        };
    }
    if s.pending.is_some() {
        return "Opening…";
    }
    if let Some(r) = s.remote {
        use liteplayer_runtime::application::RemotePhase;
        match r.phase {
            RemotePhase::Buffering => return "Buffering…",
            RemotePhase::Recovering => return "Retrying…",
            _ => {}
        }
    }
    match s.transport {
        PlaybackState::Playing
            if s.accepted
                .as_ref()
                .is_some_and(|a| Some(a.generation) == s.native_generation) =>
        {
            "Playing"
        }
        PlaybackState::Paused
            if s.accepted
                .as_ref()
                .is_some_and(|a| Some(a.generation) == s.native_generation) =>
        {
            "Paused"
        }
        PlaybackState::Ended => "Ended",
        PlaybackState::Closed => "Stopped",
        PlaybackState::Shutdown => "Shutdown",
        _ => "Waiting for native acceptance…",
    }
}
fn time_label(seconds: f64) -> String {
    format!("{}:{:02}", seconds as u64 / 60, seconds as u64 % 60)
}


#[cfg(all(test, feature = "rcg07-tests"))]
mod rcg07_regressions {
    use super::*;
    use liteplayer_core::{MediaDuration, MediaPosition};
    use liteplayer_runtime::application::SessionSnapshot;
    use slint::platform::{PointerEventButton, WindowEvent};
    use std::panic::catch_unwind;

    fn testing_backend() {
        // The Slint platform context is thread-local: every test thread must
        // install its own testing backend (threading: false semantics). If the
        // current thread already owns a platform, re-init panics; swallow it.
        catch_unwind(|| i_slint_backend_testing::init_no_event_loop()).ok();
    }

    fn session_with(
        position_ms: Option<u64>,
        duration_ms: u64,
        can_seek: bool,
    ) -> SessionSnapshot {
        let mut session = SessionSnapshot::default();
        session.position = position_ms.map(MediaPosition::from_millis);
        session.duration = liteplayer_core::DurationKnowledge::Exact(MediaDuration::from_millis(duration_ms));
        session.can_seek = can_seek;
        session
    }

    fn scrub_projection(session: SessionSnapshot) -> Projection {
        Projection {
            session,
            ready: true,
            ..Projection::default()
        }
    }

    #[test]
    fn import_dialog_reads_and_saves_offline_duplicates() {
        testing_backend();
        let dir = std::env::temp_dir().join(format!("liteplayer-import-ui-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("library.db");
        let csv = dir.join("tracks.csv");
        std::fs::write(&csv, "Track Name,Artist Name(s),Album Name,Duration (ms)\nFirst,Band,Album,2000\nFirst,Band,Album,2000\n").unwrap();
        let library = liteplayer_library::Library::open(&db).unwrap();
        let (bridge, _) = Bridge::detached_for_tests(Projection::default());
        let mut ui = UserInterface::new(bridge);
        ui.configure_imports(db);
        ui.attach().unwrap();
        let window = ui.window.as_ref().unwrap();
        window.set_dialog(8);
        assert!(!window.get_online_enabled());
        window.invoke_import_action(0, csv.to_string_lossy().as_ref().into());
        let settle = || {
            let deadline = Instant::now() + std::time::Duration::from_secs(4);
            while window.get_import_busy() {
                assert!(Instant::now() < deadline, "the playlist worker did not finish");
                std::thread::sleep(std::time::Duration::from_millis(5));
                ui.refresh_import(window);
            }
        };
        settle();
        assert!(window.get_import_ready());
        assert!(window.get_import_status().contains("2 tracks"));
        assert!(window.get_import_status().contains("1 possible repeats"));
        window.invoke_import_action(1, window.get_import_name());
        settle();
        let reader = library.reader().unwrap();
        let lists = reader.playlists().unwrap();
        assert_eq!(lists.len(), 1);
        let tracks = reader.playlist_tracks(lists[0].id).unwrap().2;
        assert_eq!(tracks.len(), 2);
        assert_ne!(tracks[0].entry, tracks[1].entry);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn find_source_confirms_and_reopens_local_file_without_network() {
        use liteplayer_library::{ImportResult, Library, preview_playlist};

        testing_backend();
        let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let dir = std::env::temp_dir().join(format!("liteplayer-sources-ui-{}-{nonce}", std::process::id()));
        let root = dir.join("music");
        std::fs::create_dir_all(&root).unwrap();
        let audio = root.join("fixture.flac");
        assert!(std::process::Command::new("ffmpeg").args([
            "-v", "error", "-nostdin", "-y", "-f", "lavfi",
            "-i", "sine=frequency=420:sample_rate=48000:duration=2",
            "-c:a", "flac", "-metadata", "title=Track", "-metadata", "artist=Band",
            "-metadata", "album=Album",
        ]).arg(&audio).status().unwrap().success());

        let db = dir.join("library.db");
        let csv = dir.join("tracks.csv");
        std::fs::write(&csv, "Track Name,Artist Name(s),Album Name,Duration (ms)\nTrack,Band,Album,2000\n").unwrap();
        let cancel = Cancellation::default();
        let mut library = Library::open(&db).unwrap();
        let root = library.add_root(&root).unwrap();
        library.scan(root, &cancel, true, |_| {}).unwrap();
        let preview = preview_playlist(&csv, &cancel).unwrap();
        let ImportResult::Created(playlist) = library.import_playlist(&preview, "Source test", false, &cancel).unwrap()
            else { panic!("expected import") };
        let (_, revision, tracks) = library.reader().unwrap().playlist_tracks(playlist).unwrap();
        let entry = tracks[0].entry;

        let projection = Projection {
            view: LibraryView::Playlist(playlist),
            library_revision: revision,
            search_generation: 1,
            rows: Arc::new(tracks.iter().map(|track| track.item.clone()).collect()),
            playlist_entries: Arc::new(vec![entry]),
            ..Projection::default()
        };
        let open = || {
            let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
            let mut ui = UserInterface::new(bridge);
            ui.configure_imports(db.clone());
            ui.attach().unwrap();
            (ui, commands)
        };
        let settle = |ui: &UserInterface, w: &MainWindow| {
            let deadline = Instant::now() + std::time::Duration::from_secs(5);
            while w.get_discovery_busy() {
                assert!(Instant::now() < deadline, "source operation did not finish");
                std::thread::sleep(std::time::Duration::from_millis(5));
                ui.refresh_sources(w);
            }
        };
        {
            let (ui, commands) = open();
            let w = ui.window.as_ref().unwrap();
            w.invoke_playlist_source_action(0);
            assert_eq!(w.get_dialog(), 11);
            w.invoke_playlist_source_action(1);
            settle(&ui, w);
            assert!(w.get_playlist_source_status().contains("1 existing sources kept"));
            w.invoke_playlist_source_action(5);
            settle(&ui, w);
            assert!(matches!(commands.try_recv(), Ok(Command::QueuePlaylist {
                sources, action: LibraryAction::Append, ..
            }) if sources.len() == 1));
            w.invoke_dismiss_dialog();
            w.set_selected(0);
            w.invoke_online_action(0, "".into());
            assert_eq!(w.get_dialog(), 10);
            assert!(!w.get_online_enabled());
            settle(&ui, w);
            assert_eq!(w.get_discovery_rows().row_count(), 1);
            assert_eq!(w.get_discovery_playable().row_data(0), Some(true));
            w.invoke_source_candidate(0, true);
            settle(&ui, w);
            assert!(w.get_online_status().contains("Source saved"));
        }

        {
            let (ui, commands) = open();
            let w = ui.window.as_ref().unwrap();
            w.set_selected(0);
            w.invoke_online_action(0, "".into());
            settle(&ui, w);
            assert!(w.get_discovery_rows().row_data(0).unwrap().contains("Saved"));
            w.invoke_source_candidate(0, false);
            settle(&ui, w);
            assert!(matches!(commands.try_recv(), Ok(Command::Select { action: LibraryAction::PlayNow, .. })));
            // Catalog availability can go stale if a file is removed outside the app.
            std::fs::remove_file(&audio).unwrap();
            w.set_selected(0);
            w.invoke_online_action(0, "".into());
            settle(&ui, w);
            w.invoke_source_candidate(0, false);
            settle(&ui, w);
            assert!(w.get_online_status().contains("could not be opened"));
            assert!(commands.try_recv().is_err());
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn exportify_buttons_use_system_url_and_preserve_playlist_on_cancel_and_repeat() {
        use i_slint_backend_testing::{TestingBackend, TestingBackendOptions};
        let backend = TestingBackend::new(TestingBackendOptions {
            renderer_name: Some("software".into()),
            ..Default::default()
        });
        let opened_url = backend.open_url.clone();
        slint::platform::set_platform(Box::new(backend)).unwrap();

        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "liteplayer-exportify-ui-{}-{nonce}",
            std::process::id()
        ));
        std::fs::create_dir(&dir).unwrap();
        let mut library = liteplayer_library::Library::open(dir.join("library.db")).unwrap();
        let csv = dir.join("Exportify Liked Songs.csv");
        std::fs::write(
            &csv,
            concat!(
                "Track Name,Artist Name(s),Album Name,Duration (ms),ISRC\n",
                "Second,Band,Album,2000,USABC2400002\n",
                "First,Band,Album,3000,USABC2400001\n",
                "Second,Band,Album,2000,USABC2400002\n",
            ),
        )
        .unwrap();
        let (bridge, _) = Bridge::detached_for_tests(Projection::default());
        bridge.browse(LibraryView::Playlists).unwrap();
        let mut ui = UserInterface::new(bridge);
        ui.configure_imports(dir.join("library.db"));
        ui.show().unwrap();
        let window = ui.window.as_ref().unwrap();
        window.set_heading("Playlists".into());
        window.set_library_status("No playlists yet".into());
        window.set_active_section(3);
        window.set_dialog(8);

        if let Some(path) = std::env::var_os("LITEPLAYER_IMPORT_HUB_SCREENSHOT") {
            let frame = window.window().take_snapshot().unwrap();
            image::save_buffer(
                path,
                frame.as_bytes(),
                frame.width(),
                frame.height(),
                image::ColorType::Rgba8,
            )
            .unwrap();
        }
        window.invoke_open_exportify();
        assert_eq!(
            opened_url.borrow().as_ref().unwrap().as_str(),
            "https://exportify.app/"
        );
        assert!(!window.get_online_enabled());

        let set_picker = |path: Option<PathBuf>| {
            let weak = window.as_weak();
            let imports = ui.imports.clone().unwrap();
            window.on_choose_spotify_csv(move || {
                let path = path.clone();
                UserInterface::request_csv_picker(&weak.upgrade().unwrap(), &imports, move |_| {
                    Ok(path)
                });
            });
        };
        let settle = || {
            let deadline = Instant::now() + std::time::Duration::from_secs(4);
            while window.get_import_busy() {
                assert!(
                    Instant::now() < deadline,
                    "the playlist worker did not finish"
                );
                std::thread::sleep(std::time::Duration::from_millis(5));
                ui.refresh_import(window);
            }
        };

        set_picker(Some(csv.clone()));
        window.invoke_choose_spotify_csv();
        settle();
        assert!(window.get_import_ready());
        assert!(window.get_import_status().contains("3 tracks"));
        assert!(window.get_import_status().contains("1 possible repeats"));

        let revision_before_cancel = library.revision().unwrap();
        let preview_before_cancel = window.get_import_status();
        set_picker(None);
        window.invoke_choose_spotify_csv();
        settle();
        assert_eq!(window.get_import_status(), preview_before_cancel);
        assert!(window.get_import_ready());
        assert_eq!(library.revision().unwrap(), revision_before_cancel);
        assert!(library.reader().unwrap().playlists().unwrap().is_empty());

        let prior_generation = ui.query_versions().0;
        window.invoke_import_action(1, window.get_import_name());
        settle();
        assert_eq!(window.get_dialog(), 0);
        assert!(
            ui.query_versions().0 > prior_generation,
            "import navigates to the saved playlist"
        );
        let reader = library.reader().unwrap();
        let id = reader.playlists().unwrap()[0].id;
        let tracks = reader.playlist_tracks(id).unwrap().2;
        assert_eq!(
            tracks
                .iter()
                .map(|track| track.item.title.as_str())
                .collect::<Vec<_>>(),
            ["Second", "First", "Second"]
        );
        assert_eq!(tracks[0].item.album, "Album");
        assert_eq!(tracks[0].item.artist, "Band");
        assert_eq!(tracks[0].item.duration_ms, 2000);
        assert_ne!(tracks[0].entry, tracks[2].entry);
        library
            .edit_playlist(PlaylistEdit::Rename(id, "My edited playlist".into()))
            .unwrap();
        library
            .edit_playlist(PlaylistEdit::Remove(id, tracks[1].entry))
            .unwrap();
        let revision_after_edits = library.revision().unwrap();

        window.set_dialog(8);
        set_picker(Some(csv.clone()));
        window.invoke_choose_spotify_csv();
        settle();
        assert!(window.get_import_existing());
        window.invoke_import_action(1, window.get_import_name());
        settle();
        assert_eq!(window.get_dialog(), 0);
        assert_eq!(library.revision().unwrap(), revision_after_edits);
        let (name, _, tracks) = reader.playlist_tracks(id).unwrap();
        assert_eq!(name, "My edited playlist");
        assert_eq!(tracks.len(), 2);
        assert_eq!(reader.playlists().unwrap().len(), 1);

        window.set_dialog(8);
        set_picker(Some(csv));
        window.invoke_choose_spotify_csv();
        settle();
        window.invoke_import_action(2, "Explicit copy".into());
        settle();
        let lists = reader.playlists().unwrap();
        assert_eq!(lists.len(), 2);
        let copy = lists
            .iter()
            .find(|list| list.name == "Explicit copy")
            .unwrap();
        assert_ne!(copy.id, id);
        assert_eq!(reader.playlist_tracks(copy.id).unwrap().2.len(), 3);

        if let Some(path) = std::env::var_os("LITEPLAYER_EXPORTIFY_CSV") {
            let path = PathBuf::from(path);
            let reference =
                liteplayer_library::preview_playlist(&path, &Cancellation::default()).unwrap();
            window.set_dialog(8);
            set_picker(Some(path));
            window.invoke_choose_spotify_csv();
            settle();
            assert!(window.get_import_ready());
            println!(
                "Exportify preview: {} tracks, {} issues",
                reference.len(),
                reference.issue_count
            );
            window.invoke_import_action(1, window.get_import_name());
            settle();
            assert_eq!(window.get_dialog(), 0);
            let created = reader
                .playlists()
                .unwrap()
                .into_iter()
                .find(|list| list.id != id && list.id != copy.id)
                .unwrap();
            let tracks = reader.playlist_tracks(created.id).unwrap().2;
            assert_eq!(tracks.len(), reference.len());
            for (track, recording) in tracks.iter().zip(reference.recordings()) {
                assert_eq!(track.item.title, recording.title);
                assert_eq!(track.item.artist, recording.artists.join(", "));
                assert_eq!(track.item.album, recording.album);
            }
            println!("Exportify import: {} tracks saved in order", tracks.len());
        }
        drop((reader, library, ui));
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn ux_q01_2_transport_toggle_does_not_play_a_library_selection() {
        testing_backend();
        for state in [PlaybackState::Closed, PlaybackState::Ended, PlaybackState::Paused, PlaybackState::Playing] {
            let mut projection = Projection { ready: true, ..Projection::default() };
            projection.session.transport = state;
            let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
            let mut ui = UserInterface::new(bridge);
            ui.attach().unwrap();
            ui.refresh_projection(&projection);
            ui.window.as_ref().unwrap().invoke_toggle();
            match commands.try_recv() {
                Ok(Command::Pause) if state == PlaybackState::Playing => {}
                Ok(Command::Resume) if state != PlaybackState::Playing => {}
                other => panic!("transport toggle in {state:?}: {other:?}"),
            }
            assert!(commands.try_recv().is_err(), "one action sends exactly one command");
            assert_eq!(playback_label(&projection), if state == PlaybackState::Ended { "Ended" } else if state == PlaybackState::Closed { "Stopped" } else { "Waiting for native acceptance…" });
        }
    }

    #[test]
    fn rcg07_seek_slider_and_ctrl_k_regressions() {
        testing_backend();

        // -------- RCG-07 bug 1: seek slider tracking -------- //
        let (bridge, commands) = Bridge::detached_for_tests(Projection::default());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("scrub window");
        let confirmed = scrub_projection(session_with(Some(10_000), 100_000, true));

        ui.refresh_projection(&confirmed);
        let origin = {
            let w = ui.window.as_ref().unwrap();
            let tracked = w.get_scrub_value();
            assert!(
                (tracked - 10.0).abs() < 1e-3,
                "slider mirror must track confirmed position, got {tracked}"
            );
            (
                w.get_scrub_x(),
                w.get_scrub_y(),
                w.get_scrub_width(),
                w.get_scrub_height(),
            )
        };
        let (origin_x, origin_y, width, height) = origin;
        assert!(
            width > 0.0 && height > 0.0,
            "slider must expose geometry (width {width}, height {height})"
        );
        let press = slint::LogicalPosition::new(
            origin_x + width * 0.5,
            origin_y + height * 0.5,
        );
        let drag = slint::LogicalPosition::new(
            origin_x + width * 0.25,
            origin_y + height * 0.5,
        );
        let preview = {
            let w = ui.window.as_ref().unwrap();
            w.window().dispatch_event(WindowEvent::PointerMoved { position: press });
            w.window().dispatch_event(WindowEvent::PointerPressed {
                position: press,
                button: PointerEventButton::Left,
            });
            let pressed = w.get_scrub_value();
            w.window().dispatch_event(WindowEvent::PointerMoved { position: drag });
            let scrubbing = w.get_scrubbing();
            let dragged = w.get_scrub_value();
            assert!(
                scrubbing && dragged < pressed - 1.0,
                "press must flag scrubbing and the drag must move the preview: \
                 scrubbing={scrubbing} press-preview={pressed} drag-preview={dragged}"
            );
            dragged
        };

        // Confirmed playback ticks keep arriving while the user is scrubbing;
        // they must not stomp the active drag preview.
        ui.refresh_projection(&confirmed);
        {
            let w = ui.window.as_ref().unwrap();
            let after_tick = w.get_scrub_value();
            assert!(
                (after_tick - preview).abs() < 1.0,
                "confirmed 25 ms updates must not fight the active scrub: \
                 tick {after_tick} vs preview {preview}"
            );
            assert!(
                w.get_scrubbing(),
                "scrub must still be active before the pointer is released"
            );
            w.window().dispatch_event(WindowEvent::PointerReleased {
                position: drag,
                button: PointerEventButton::Left,
            });
            assert!(
                !w.get_scrubbing(),
                "release must clear scrubbing immediately"
            );
        }
        match commands.try_recv() {
            Ok(Command::Seek(ms)) => {
                assert!(
                    ms > 1_000 && ms < 100_000,
                    "the released preview must go through the existing seek authority: {ms}"
                );
            }
            other => panic!("released scrub must send one Seek, got {other:?}"),
        }
        // The confirmed core state is authoritative after release: an unchanged
        // (e.g. rejected) position pulls the handle back to 10 s.
        ui.refresh_projection(&confirmed);
        {
            let w = ui.window.as_ref().unwrap();
            let resnapped = w.get_scrub_value();
            assert!(
                (resnapped - 10.0).abs() < 1e-3,
                "after release the mirror must resnap to the confirmed position, got {resnapped}"
            );
        }

        // Pause/track change: the mirror follows whatever the confirmed
        // snapshot declares, never the last preview.
        let paused = scrub_projection(session_with(None, 100_000, false));
        ui.refresh_projection(&paused);
        {
            let w = ui.window.as_ref().unwrap();
            assert!(!w.get_can_seek(), "no position => no seek capability");
            let following = w.get_scrub_value();
            assert!(
                (following - 0.0).abs() < 1e-3,
                "mirror must follow unavailable positions, got {following}"
            );
            let disabled_origin_x = w.get_scrub_x();
            let disabled_origin_y = w.get_scrub_y();
            let disabled_width = w.get_scrub_width();
            let disabled_height = w.get_scrub_height();
            let disabled_press = slint::LogicalPosition::new(
                disabled_origin_x + disabled_width * 0.5,
                disabled_origin_y + disabled_height * 0.5,
            );
            w.window()
                .dispatch_event(WindowEvent::PointerMoved { position: disabled_press });
            w.window().dispatch_event(WindowEvent::PointerPressed {
                position: disabled_press,
                button: PointerEventButton::Left,
            });
            assert!(!w.get_scrubbing(), "disabled slider ignores input");
        }
        assert!(
            commands.try_recv().is_err(),
            "disabled slider must not send seek"
        );

        let next_track = scrub_projection(session_with(Some(30_000), 90_000, true));
        ui.refresh_projection(&next_track);
        {
            let w = ui.window.as_ref().unwrap();
            let teleported = w.get_scrub_value();
            assert!(
                (teleported - 30.0).abs() < 1e-3,
                "mirror must follow a track change, got {teleported}"
            );
        }

        // -------- RCG-07 bug 2: Ctrl+K on Latin and Russian layouts -------- //
        // 0.6-A1: the shortcut follows the physical K key, whatever glyph the
        // active layout (or Caps Lock) produces for it.
        let (bridge, _commands) = Bridge::detached_for_tests(Projection::default());
        let mut keys_ui = UserInterface::new(bridge);
        keys_ui.attach().expect("keyboard window");
        let k = keys_ui.window.as_ref().unwrap();

        k.invoke_focus_results();
        assert!(
            !k.get_search_focused(),
            "focus must start outside the search field"
        );
        for glyph in ["k", "K", "л", "Л"] {
            keys_ui.send_key(&format!("Ctrl+KeyK text:{glyph}")).unwrap();
            assert!(
                k.get_search_focused(),
                "Ctrl+{glyph} on the K key must focus the search field"
            );
            k.invoke_focus_results();
            assert!(
                !k.get_search_focused(),
                "focus-results must restore the keyboard scope"
            );
        }
        // Without a physical code (IME, synthetic text) only the Latin glyph
        // is a shortcut: the 0.5 table of Cyrillic copies is gone.
        keys_ui.send_key("Ctrl+л").unwrap();
        assert!(!k.get_search_focused(), "logical Ctrl+л is not a shortcut");
        keys_ui.send_key("Ctrl+k").unwrap();
        assert!(k.get_search_focused(), "logical Ctrl+k still is");

        // With search focused the LineEdit branch owns Ctrl+л. Accepting it
        // there must not double-fire through the outer FocusScope.
        keys_ui.send_key("Ctrl+KeyK text:л").unwrap();
        assert!(k.get_search_focused(), "LineEdit branch keeps search focus");

        // Plain Cyrillic typing stays plain text entry: no focus escape, and
        // the physical Slash key types into the field instead of searching.
        k.set_query("".into());
        keys_ui.send_key("KeyK text:л").unwrap();
        keys_ui.send_key("Slash text:.").unwrap();
        assert!(k.get_search_focused(), "plain Cyrillic must not move focus");
        assert_eq!(k.get_query().as_str(), "л.", "typed text reaches the field");

        // Outside the field the physical Slash key focuses search on both
        // layouts; US Shift+Slash (`?`) does not.
        // The bare `/` glyph (Russian Shift+Backslash) too, as in 0.5.
        for spec in ["Slash", "Slash text:.", "Shift+/"] {
            k.invoke_focus_results();
            keys_ui.send_key(spec).unwrap();
            assert!(k.get_search_focused(), "{spec} must focus search");
        }
        k.invoke_focus_results();
        keys_ui.send_key("Shift+Slash").unwrap();
        assert!(!k.get_search_focused(), "Shift+Slash is not search");
    }

    /// 0.6-A2: letter navigation in a track list, text entry in search, and
    /// a mouse-clicked button that must not swallow Space/Enter.
    #[test]
    fn a2_keyboard_navigation_text_entry_and_clicked_buttons() {
        testing_backend();
        let item = |id: i64| liteplayer_library::ItemSummary {
            id: liteplayer_library::ItemId(id),
            title: format!("Track {id}"),
            artist: "Artist".into(),
            album: "Album".into(),
            duration_ms: 0,
            available: true,
            artwork: false,
        };
        let projection = Projection {
            search_generation: 1,
            ready: true,
            rows: Arc::new((0..5).map(item).collect()),
            ..Default::default()
        };
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("a2 window");
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        w.window().set_size(slint::LogicalSize::new(1440.0, 900.0));
        w.show().unwrap();
        w.set_selected(0);
        w.invoke_focus_results();
        let drain = || std::iter::from_fn(|| commands.try_recv().ok()).collect::<Vec<_>>();
        drain();
        let key = |spec: &str| {
            ui.send_key(spec).unwrap();
            w.get_selected()
        };

        // j/k on US, Russian (о/л) and with Caps Lock (J, no Shift).
        assert_eq!(key("KeyJ"), 1);
        assert_eq!(key("KeyJ text:о"), 2);
        assert_eq!(key("KeyK text:л"), 1);
        assert_eq!(key("KeyJ text:J"), 2, "Caps Lock j");
        assert!(w.get_keyboard_cursor(), "letters switch on the focus ring");
        // h/l mean nothing outside the album grid.
        assert_eq!(key("KeyH"), 2);
        assert_eq!(key("KeyL text:д"), 2);
        // End/Home and Shift+G / g g.
        assert_eq!(key("End"), 4);
        assert_eq!(key("Home"), 0);
        assert_eq!(key("Shift+KeyG text:П"), 4);
        assert_eq!(key("KeyG text:п"), 4, "first g only waits");
        assert_eq!(key("KeyG text:п"), 0, "g g goes to the first row");
        // g then j: the j is not swallowed.
        assert_eq!(key("KeyG"), 0);
        assert_eq!(key("KeyJ"), 1);
        // g, another view, g: no jump there (the second g starts over),
        // and none after coming back either.
        assert_eq!(key("KeyG"), 1);
        w.set_active_section(2);
        key("KeyG");
        w.set_active_section(0);
        w.set_selected(1);
        assert_eq!(key("KeyG"), 1, "a g from another view does not complete g g");
        assert_eq!(key("KeyG"), 0, "a fresh g g still works");
        assert_eq!(key("KeyJ"), 1);
        assert!(drain().is_empty(), "navigation sends no commands");

        // n / Shift+N: next / previous track (Russian т/Т too).
        key("KeyN text:т");
        key("Shift+KeyN text:Т");
        let sent = drain();
        assert!(
            matches!(sent.as_slice(), [Command::Next, Command::Previous]),
            "n, N must send Next, Previous; got {sent:?}"
        );

        // In the search field every one of these keys is text.
        w.invoke_focus_search();
        w.set_query("".into());
        for spec in ["KeyJ", "KeyG", "KeyG", "KeyN", "Shift+KeyG", "Space", "Slash", "KeyK text:л"] {
            ui.send_key(spec).unwrap();
        }
        assert_eq!(w.get_query().as_str(), "jggnG /л", "typed text reaches the field");
        assert!(w.get_search_focused(), "typing never leaves the field");
        assert!(
            !drain().iter().any(|c| matches!(c, Command::Next | Command::Previous | Command::Pause | Command::Resume)),
            "no shortcut fired while typing"
        );
        ui.send_key("Escape").unwrap();
        assert!(!w.get_search_focused());
        drain();

        // Mouse click on the Next button, then Space: play/pause, not a second
        // Next. Enter activates the selected row, not the button.
        let center = slint::LogicalPosition::new(
            w.get_transport_next_x() + w.get_transport_next_width() / 2.0,
            w.get_transport_next_y() + w.get_transport_next_height() / 2.0,
        );
        w.window().dispatch_event(WindowEvent::PointerMoved { position: center });
        w.window().dispatch_event(WindowEvent::PointerPressed { position: center, button: PointerEventButton::Left });
        w.window().dispatch_event(WindowEvent::PointerReleased { position: center, button: PointerEventButton::Left });
        let clicked = drain();
        assert!(matches!(clicked.as_slice(), [Command::Next]), "click sends Next; got {clicked:?}");
        ui.send_key("Space").unwrap();
        let space = drain();
        assert!(
            matches!(space.as_slice(), [Command::Resume | Command::Pause]),
            "Space after a click must toggle playback, got {space:?}"
        );
        ui.send_key("Enter").unwrap();
        let enter = drain();
        assert!(
            !enter.iter().any(|c| matches!(c, Command::Next)),
            "Enter after a click must not press the button again, got {enter:?}"
        );
        w.hide().unwrap();
    }

    /// UX-Q01: transparent queue and playback navigation. The buttons and the
    /// double-click path must emit the exact queue contracts; the adapter owns
    /// all semantics, the UI must not guess.
    #[test]
    fn ux_q01_queue_navigation_regressions() {
        testing_backend();
        let item = |id: i64, title: &str| liteplayer_library::ItemSummary {
            id: liteplayer_library::ItemId(id),
            title: title.into(),
            artist: "Artist".into(),
            album: "Album".into(),
            duration_ms: 0,
            available: true,
            artwork: false,
        };
        let mut projection = Projection::default();
        projection.search_generation = 1;
        projection.ready = true;
        projection.rows = Arc::new(vec![item(10, "One"), item(11, "Two"), item(12, "Three")]);
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("ux-q01 window");
        // The displayed projection must match the requested generation before
        // the selection callbacks accept input.
        ui.refresh_projection(&projection);
        {
            let w = ui.window.as_ref().unwrap();
            assert_eq!(w.get_tracks().row_count(), 3);
            assert!(w.get_selected() >= 0, "a row stays selected");
            // Double-click "Play now" path: PlayNow keeps the waiting queue.
            w.set_selected(0);
            w.invoke_play();
            // Play Next inserts at the head of the pending queue.
            w.invoke_play_next();
            // Add to Queue appends at the end.
            w.invoke_add();
            // Playback bar navigation.
            w.invoke_previous();
            w.invoke_next();
        }
        let expected =
            |want: fn(&super::super::adapter::Command) -> bool, label: &str| {
                match commands.try_recv() {
                    Ok(c) if want(&c) => {}
                    other => panic!("{label} must map to its adapter command, got {other:?}"),
                }
            };
        use super::super::adapter::LibraryAction;
        expected(
            |c| matches!(c, Command::Select { action: LibraryAction::PlayNow, .. }),
            "double-click/play",
        );
        expected(
            |c| matches!(c, Command::Select { action: LibraryAction::PlayNext, .. }),
            "play next",
        );
        expected(
            |c| matches!(c, Command::Select { action: LibraryAction::Append, .. }),
            "add to queue",
        );
        expected(|c| matches!(c, Command::Previous), "previous");
        expected(|c| matches!(c, Command::Next), "next");
        assert!(commands.try_recv().is_err(), "no stray commands");
    }
}

#[cfg(all(test, feature = "rcg07-tests"))]
mod ux_q02_drag_and_drop {
    //! UX-Q02 headless qualification: real pointer press → move → release
    //! sequences through the window event pipeline (Slint 1.18.1 DragArea /
    //! DropArea / data-transfer), never a direct callback call. The queue
    //! authority semantics live in `adapter::ux_q02_drag_semantics` and the
    //! reducer; these tests prove the pointer gesture itself delivers the
    //! right intents and that invalid gestures never deliver any.
    use super::*;
    use super::super::adapter::QueueRow;
    use liteplayer_library::{ItemId, ItemSummary};
    use liteplayer_runtime::application::{
        AcceptedOccurrence, CanonicalId, RepresentationId, SelectedSourceId,
    };
    use slint::platform::{PointerEventButton, WindowEvent};

    fn testing_backend() {
        // The Slint platform context is thread-local: every test thread must
        // install its own testing backend (threading: false semantics).
        i_slint_backend_testing::init_no_event_loop();
    }

    fn item(id: i64, title: &str) -> ItemSummary {
        ItemSummary {
            id: ItemId(id),
            title: title.into(),
            artist: "Artist".into(),
            album: "Album".into(),
            duration_ms: 0,
            available: true,
            artwork: false,
        }
    }

    fn occurrence(n: u8) -> QueueEntryId {
        QueueEntryId::new([n; 16]).unwrap()
    }

    fn accepted(entry_byte: u8, _item_id: i64) -> AcceptedOccurrence {
        let id = occurrence(entry_byte);
        let entry = liteplayer_runtime::application::QueueEntry::new(
            id,
            CanonicalId::new([entry_byte + 1; 16]).unwrap_or_else(|_| CanonicalId::new([9; 16]).unwrap()),
            SelectedSourceId::new([entry_byte + 2; 32]).unwrap(),
            RepresentationId::new([entry_byte + 3; 32]).unwrap(),
            "/fixture/drag.m4a".into(),
        )
        .unwrap();
        AcceptedOccurrence {
            entry,
            generation: 2,
            media_epoch: 1,
            source_revision: 1,
            detached: false,
        }
    }

    /// [A(play), B, C] waiting queue with a live accepted occurrence, plus a
    /// library page of three tracks.
    fn playing_projection() -> Projection {
        let mut p = Projection::default();
        p.search_generation = 1;
        p.ready = true;
        p.rows = Arc::new(vec![item(10, "One"), item(11, "Two"), item(12, "Three")]);
        p.queue = Arc::new(vec![
            QueueRow { occurrence: occurrence(1), item: item(20, "Playing") },
            QueueRow { occurrence: occurrence(2), item: item(21, "Beta") },
            QueueRow { occurrence: occurrence(3), item: item(22, "Gamma") },
        ]);
        p.session.accepted = Some(accepted(1, 20));
        p
    }

    fn empty_projection() -> Projection {
        let mut p = Projection::default();
        p.search_generation = 1;
        p.ready = true;
        p.rows = Arc::new(vec![item(10, "One"), item(11, "Two"), item(12, "Three")]);
        p
    }

    /// 0.6-A4: Queue screen with a keyboard, wired like the real window.
    /// The testing backend is installed once per test thread by the caller.
    fn queue_screen(projection: &Projection) -> (UserInterface, std::sync::mpsc::Receiver<Command>) {
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.refresh_projection(projection);
        ui.window.as_ref().unwrap().set_screen(2);
        // `changed screen` runs in the event loop; tests drive it here.
        slint::platform::update_timers_and_animations();
        (ui, commands)
    }

    #[test]
    fn a4_queue_cursor_moves_by_keyboard_and_clamps_at_the_edges() {
        testing_backend();
        let projection = playing_projection();
        let (ui, commands) = queue_screen(&projection);
        let w = ui.window.as_ref().unwrap();
        let library_selected = w.get_selected();
        assert_eq!(w.get_queue_cursor(), 0, "entering the Queue screen selects the playing row");
        assert!(!w.get_keyboard_cursor(), "no focus ring before a key");
        for (key, cursor) in [
            ("KeyJ", 1), ("KeyJ text:о", 2), ("j", 2), ("KeyK text:л", 1), ("k", 0), ("KeyK", 0),
            ("Down", 1), ("Up", 0), ("End", 2), ("Home", 0), ("Shift+KeyG", 2),
            ("KeyG", 2), ("KeyG text:п", 0),
        ] {
            ui.send_key(key).unwrap();
            assert_eq!(w.get_queue_cursor(), cursor, "after {key}");
        }
        assert!(w.get_keyboard_cursor(), "keyboard moves draw the focus ring");
        assert_eq!(w.get_selected(), library_selected, "the Library cursor does not move");
        assert_eq!(w.get_screen(), 2);
        assert!(commands.try_recv().is_err(), "moving the cursor never touches playback or the queue");
        // Holding j keeps moving (auto-repeat is movement).
        ui.send_key("j").unwrap();
        assert_eq!(w.get_queue_cursor(), 1);
    }

    #[test]
    fn a4_shift_j_k_send_the_drag_reorder_and_the_cursor_follows() {
        testing_backend();
        let mut projection = playing_projection();
        projection.session.queue_revision = 7;
        let (mut ui, commands) = queue_screen(&projection);
        // On the playing row: silent no-op.
        ui.send_key("Shift+KeyJ").unwrap();
        ui.send_key("Shift+KeyK").unwrap();
        assert!(commands.try_recv().is_err(), "the playing row never moves");
        assert!(ui.window.as_ref().unwrap().get_error().is_empty(), "and no error is shown");
        ui.send_key("j").unwrap();
        ui.send_key("Shift+KeyJ text:О").unwrap();
        match commands.try_recv() {
            Ok(Command::DragQueue { expected_revision: 7, occurrence: src, before: None }) => {
                assert_eq!(src, occurrence(2), "Beta moves below Gamma (to the end)");
            }
            other => panic!("Shift+J must send DragQueue: {other:?}"),
        }
        // A second press before the queue answered would be stale: dropped.
        ui.send_key("Shift+KeyJ").unwrap();
        assert!(commands.try_recv().is_err(), "no stale second move");
        // The queue answers: the cursor follows Beta to its new row.
        let mut moved = projection.clone();
        moved.session.queue_revision = 8;
        moved.queue = Arc::new(vec![projection.queue[0].clone(), projection.queue[2].clone(), projection.queue[1].clone()]);
        ui.refresh_projection(&moved);
        let w = ui.window.as_ref().unwrap();
        assert_eq!(w.get_queue_cursor(), 2, "the cursor stays on the moved occurrence");
        assert!(w.get_upnext().row_data(0).unwrap().playing, "the playing row is unchanged");
        // Last row: Shift+J is a no-op; Shift+K moves it back up.
        ui.send_key("Shift+KeyJ").unwrap();
        assert!(commands.try_recv().is_err(), "nothing below the last row");
        ui.send_key("Shift+KeyK text:Л").unwrap();
        match commands.try_recv() {
            Ok(Command::DragQueue { expected_revision: 8, occurrence: src, before }) => {
                assert_eq!(src, occurrence(2));
                assert_eq!(before, Some(occurrence(3)), "Beta goes back above Gamma");
            }
            other => panic!("Shift+K must send DragQueue: {other:?}"),
        }
        // A removed occurrence leaves the cursor on the same (clamped) row.
        let mut removed = moved.clone();
        removed.session.queue_revision = 9;
        removed.queue = Arc::new(vec![moved.queue[0].clone(), moved.queue[1].clone()]);
        ui.refresh_projection(&removed);
        assert_eq!(ui.window.as_ref().unwrap().get_queue_cursor(), 1);
    }

    #[test]
    fn a4_enter_plays_exactly_the_selected_occurrence_even_a_duplicate() {
        testing_backend();
        let mut projection = playing_projection();
        // Beta queued twice: two occurrences of one item.
        projection.queue = Arc::new(vec![
            projection.queue[0].clone(),
            QueueRow { occurrence: occurrence(2), item: item(21, "Beta") },
            QueueRow { occurrence: occurrence(3), item: item(21, "Beta") },
        ]);
        projection.session.queue_revision = 4;
        let (ui, commands) = queue_screen(&projection);
        ui.send_key("End").unwrap();
        ui.send_key("Enter").unwrap();
        match commands.try_recv() {
            Ok(Command::PlayQueued { expected_revision: 4, occurrence: o }) => {
                assert_eq!(o, occurrence(3), "the second Beta, not its twin");
            }
            other => panic!("Enter must send PlayQueued: {other:?}"),
        }
        ui.send_key("k").unwrap();
        ui.send_key("Enter").unwrap();
        assert!(matches!(commands.try_recv(), Ok(Command::PlayQueued { occurrence: o, .. }) if o == occurrence(2)));
        // Enter on the playing row restarts that occurrence.
        ui.send_key("Home").unwrap();
        ui.send_key("Enter").unwrap();
        assert!(matches!(commands.try_recv(), Ok(Command::PlayQueued { occurrence: o, .. }) if o == occurrence(1)));
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn a4_queue_keys_on_an_empty_queue_and_a_single_row() {
        testing_backend();
        let (ui, commands) = queue_screen(&empty_projection());
        let w = ui.window.as_ref().unwrap();
        for key in ["j", "k", "Down", "Up", "Home", "End", "Shift+KeyG", "Enter", "Shift+KeyJ", "Shift+KeyK"] {
            ui.send_key(key).unwrap();
            assert_eq!(w.get_queue_cursor(), -1, "after {key}");
        }
        ui.send_key("KeyG").unwrap();
        ui.send_key("KeyG").unwrap();
        assert!(commands.try_recv().is_err(), "an empty queue sends nothing");
        let mut single = playing_projection();
        single.queue = Arc::new(vec![single.queue[1].clone()]);
        single.session.accepted = None;
        let (ui, commands) = queue_screen(&single);
        let w = ui.window.as_ref().unwrap();
        for key in ["j", "k", "End", "Home", "Shift+KeyJ", "Shift+KeyK"] {
            ui.send_key(key).unwrap();
            assert_eq!(w.get_queue_cursor(), 0, "after {key}");
        }
        assert!(commands.try_recv().is_err(), "one row cannot move");
        ui.send_key("Enter").unwrap();
        assert!(matches!(commands.try_recv(), Ok(Command::PlayQueued { occurrence: o, .. }) if o == occurrence(2)));
    }

    #[test]
    fn a4_library_and_now_playing_keep_their_keys() {
        testing_backend();
        let projection = playing_projection();
        let (ui, commands) = queue_screen(&projection);
        let w = ui.window.as_ref().unwrap();
        // Library: j/k move the Library cursor, Shift+J does nothing.
        w.set_screen(0);
        slint::platform::update_timers_and_animations();
        w.invoke_focus_results();
        let queue_cursor = w.get_queue_cursor();
        w.set_selected(0);
        ui.send_key("j").unwrap();
        assert_eq!(w.get_selected(), 1);
        ui.send_key("Shift+KeyJ").unwrap();
        ui.send_key("Shift+KeyK").unwrap();
        assert_eq!(w.get_queue_cursor(), queue_cursor, "Library keys never move the queue cursor");
        assert!(commands.try_recv().is_err(), "no queue moves outside the Queue screen");
        // Now Playing (screen 3): no list keys at all.
        w.set_screen(3);
        slint::platform::update_timers_and_animations();
        ui.send_key("j").unwrap();
        ui.send_key("Enter").unwrap();
        ui.send_key("Shift+KeyJ").unwrap();
        assert_eq!(w.get_selected(), 1);
        assert_eq!(w.get_queue_cursor(), queue_cursor);
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn a4_keyboard_moves_keep_every_occurrence_and_the_playing_one() {
        use super::super::adapter::queue_drag_decision;
        let ids: Vec<_> = (1..=6).map(occurrence).collect();
        let accepted = Some(ids[2]);
        let mut order = ids.clone();
        // A walk of keyboard moves from every row, both directions, applied
        // the way the adapter applies a drag.
        let mut seed = 0x5eedu32;
        for _ in 0..400 {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            let cursor = (seed >> 16) as usize % order.len();
            let down = seed & 0x8000 != 0;
            let before_move = order.clone();
            match queue_key_move(&order, accepted, cursor, down) {
                None => {
                    let playing = Some(order[cursor]) == accepted;
                    let edge = if down { cursor + 1 == order.len() } else { cursor == 0 };
                    assert!(playing || edge, "only edges and the playing row are no-ops");
                }
                Some((occ, before)) => {
                    let next = queue_drag_decision(&order, accepted, occ, before)
                        .expect("a keyboard move is a valid drag")
                        .expect("a keyboard move is never a positional no-op");
                    let to = next.iter().position(|id| *id == occ).unwrap();
                    assert_eq!(to as isize - cursor as isize, if down { 1 } else { -1 }, "one row");
                    order = next;
                }
            }
            let mut sorted = order.clone();
            sorted.sort_by_key(|id| id.bytes());
            assert_eq!(sorted, ids, "no loss, no duplicate");
            let at = |o: &[QueueEntryId]| o.iter().position(|id| Some(*id) == accepted);
            if before_move != order {
                // The playing occurrence is never the one moved; only a
                // neighbour crossing it shifts its index by one.
                assert!(at(&before_move).unwrap().abs_diff(at(&order).unwrap()) <= 1);
            }
        }
        assert_eq!(queue_key_move(&[], None, 0, true), None);
        assert_eq!(queue_key_move(&ids, None, 9, false), None);
    }

    #[test]
    fn queue_actions_use_marked_tracks_in_display_order() {
        testing_backend();
        let mut projection = empty_projection();
        projection.library_revision = liteplayer_library::LibraryRevision(21);
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge.clone());
        ui.attach().unwrap();
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();

        // Select in reverse order and move keyboard focus to the unmarked row.
        w.invoke_select_row(2, false);
        w.invoke_select_row(0, true);
        w.invoke_move_selection(1);
        assert_eq!(w.get_marked_count(), 2);
        for play_next in [false, true] {
            if play_next { w.invoke_play_next(); } else { w.invoke_add(); }
            let Command::QueueSelection { items, revision, play_next: next } = commands.try_recv().unwrap()
                else { panic!("marked rows must generate one queue command"); };
            assert_eq!(items.iter().map(|item| item.id).collect::<Vec<_>>(), [ItemId(10), ItemId(12)]);
            assert_eq!(revision, projection.library_revision);
            assert_eq!(next, play_next);
        }

        w.invoke_play();
        assert!(matches!(commands.try_recv(), Ok(Command::Select { item, action: LibraryAction::PlayNow, .. }) if item.id == ItemId(11)));
        w.invoke_select_all();
        w.invoke_add();
        assert!(matches!(commands.try_recv(), Ok(Command::QueueSelection { items, .. }) if items.len() == 3));

        ui.wanted.set(projection.search_generation + 1);
        w.invoke_add();
        assert!(commands.try_recv().is_err());
        assert!(bridge.snapshot().error.contains("Search is still updating"));
    }

    fn point_center(w: &MainWindow, lib: Option<i32>, queue: Option<i32>) -> slint::LogicalPosition {
        // Instantiate pending rows and their table header before sampling geometry.
        i_slint_backend_testing::mock_elapsed_time(std::time::Duration::ZERO);
        match (lib, queue) {
            (Some(i), _) => w.invoke_lib_row_center(i),
            (_, Some(i)) => w.invoke_queue_row_center(i),
            _ => unreachable!(),
        }
    }

    fn dispatch(
        w: &MainWindow,
        event: WindowEvent,
    ) {
        w.window().dispatch_event(event);
    }

    fn press(w: &MainWindow, at: slint::LogicalPosition) {
        dispatch(
            w,
            WindowEvent::PointerMoved { position: at },
        );
        dispatch(
            w,
            WindowEvent::PointerPressed { position: at, button: PointerEventButton::Left },
        );
    }

    fn move_to(w: &MainWindow, at: slint::LogicalPosition) {
        dispatch(w, WindowEvent::PointerMoved { position: at });
    }

    fn release(w: &MainWindow, at: slint::LogicalPosition) {
        dispatch(
            w,
            WindowEvent::PointerReleased { position: at, button: PointerEventButton::Left },
        );
    }

    /// Drag from a library row (offset along x so the middle of the row gets
    /// pressed) to a queue row, choosing the before/after half by |offset_y| < 31px.
    fn drag_from_library_to_queue(ui: &UserInterface, lib: i32, queue: i32, from_top_half: bool) {
        let w = ui.window.as_ref().unwrap();
        let from = point_center(w, Some(lib), None);
        let to = point_center(w, None, Some(queue));
        press(w, from);
        // Cross the drag threshold and travel across the window.
        move_to(w, slint::LogicalPosition { x: from.x + 24.0, y: from.y });
        let dy = if from_top_half { -15.0 } else { 15.0 };
        let target = slint::LogicalPosition { x: to.x, y: to.y + dy };
        move_to(w, target);
        release(w, target);
    }

    #[test]
    fn ux_q02_library_drag_copies_before_a_waiting_row() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        assert_eq!(w.get_upnext().row_count(), 3);
        drag_from_library_to_queue(&ui, 0, 1, true);
        match commands.try_recv() {
            Ok(Command::Select { item, revision, action }) => {
                assert_eq!(item.id, ItemId(10), "the dragged track's identity travels");
                assert_eq!(revision, projection.library_revision);
                match action {
                    LibraryAction::DropAt { target, after, .. } => {
                        assert_eq!(target, Some(occurrence(2)), "identity-addressed target");
                        assert!(!after, "upper half of the row inserts before it");
                    }
                    other => panic!("a library drag must insert a copy: {other:?}"),
                }
            }
            other => panic!("pointer drag must deliver the Select contract: {other:?}"),
        }
        assert!(commands.try_recv().is_err(), "one drag, one command");
    }

    #[test]
    fn ux_q02_library_drag_lower_half_inserts_after() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        drag_from_library_to_queue(&ui, 2, 2, false);
        match commands.try_recv() {
            Ok(Command::Select { item, action, .. }) => {
                assert_eq!(item.id, ItemId(12));
                match action {
                    LibraryAction::DropAt { target, after, .. } => {
                        assert_eq!(target, Some(occurrence(3)));
                        assert!(after, "lower half = after the target row");
                    }
                    other => panic!("{other:?}"),
                }
            }
            other => panic!("{other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// Regression 1: an empty waiting queue accepts library drops on the
    /// placeholder (target None = the head).
    #[test]
    fn ux_q02_library_drag_into_empty_queue() {
        testing_backend();
        let projection = empty_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        let from = point_center(w, Some(1), None);
        let to = w.invoke_queue_empty_drop_center();
        press(w, from);
        move_to(w, slint::LogicalPosition { x: from.x + 24.0, y: from.y });
        move_to(w, to);
        assert!(w.get_drop_zone_active(), "the empty queue highlights while hovered");
        release(w, to);
        match commands.try_recv() {
            Ok(Command::Select { item, action, .. }) => {
                assert_eq!(item.id, ItemId(11));
                match action {
                    LibraryAction::DropAt { target, after, .. } => {
                        assert_eq!(target, None, "empty queue = head");
                        assert!(!after);
                    }
                    other => panic!("{other:?}"),
                }
            }
            other => panic!("{other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// Regression 4: Queue → Queue = Move, one identity-addressed intent.
    #[test]
    fn ux_q02_queue_drag_moves_a_waiting_occurrence() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        // Drag row 2 (Gamma) onto row 1's (Beta) upper half: Gamma before Beta.
        let w = ui.window.as_ref().unwrap();
        let from = point_center(w, None, Some(2));
        let to = point_center(w, None, Some(1));
        press(w, from);
        move_to(w, slint::LogicalPosition { x: from.x + 20.0, y: from.y });
        let target = slint::LogicalPosition { x: to.x, y: to.y - 15.0 };
        move_to(w, target);
        assert!(w.get_drop_zone_active(), "queue rows highlight while a drag hovers");
        release(w, target);
        match commands.try_recv() {
            Ok(Command::DragQueue { occurrence: src, before, .. }) => {
                assert_eq!(src, occurrence(3), "the grabbed occurrence moves");
                assert_eq!(before, Some(occurrence(2)), "dropped before Beta");
            }
            other => panic!("pointer queue drag must deliver DragQueue: {other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// The same move on the Queue screen, where origin headers sit above
    /// rows: the target row's midline still splits before/after.
    #[test]
    fn ux_q02_queue_screen_drag_crosses_group_headers() {
        testing_backend();
        let mut projection = playing_projection();
        projection.session.origins = Arc::new(std::collections::BTreeMap::from([
            (occurrence(2), InsertionOrigin::PlayNext),
            (occurrence(3), InsertionOrigin::Append),
        ]));
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().invoke_show_screen(2);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        // Three groups: Now playing, Play next, Added.
        assert_eq!(w.get_upnext().row_data(2).unwrap().groups, 3);
        let from = point_center(w, None, Some(2));
        let to = point_center(w, None, Some(1));
        press(w, from);
        move_to(w, slint::LogicalPosition { x: from.x + 20.0, y: from.y });
        let target = slint::LogicalPosition { x: to.x, y: to.y - 15.0 };
        move_to(w, target);
        assert!(w.get_drop_zone_active());
        release(w, target);
        match commands.try_recv() {
            Ok(Command::DragQueue { occurrence: src, before, .. }) => {
                assert_eq!(src, occurrence(3));
                assert_eq!(before, Some(occurrence(2)));
            }
            other => panic!("Queue screen drag must deliver DragQueue: {other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// Dropping into the lower half of another row inserts after it (the
    /// "next" row identity becomes the anchor).
    #[test]
    fn ux_q02_queue_drag_lower_half_anchors_to_the_next_row() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        let from = point_center(w, None, Some(1));
        let to = point_center(w, None, Some(2));
        press(w, from);
        move_to(w, slint::LogicalPosition { x: from.x + 20.0, y: from.y });
        let target = slint::LogicalPosition { x: to.x, y: to.y + 15.0 };
        move_to(w, target);
        release(w, target);
        match commands.try_recv() {
            Ok(Command::DragQueue { occurrence: src, before, .. }) => {
                assert_eq!(src, occurrence(2));
                // The dragged row's lower half inserts *after* the target
                // occurrence: Gamma is the last waiting row, so the anchor is
                // `None` (the end of the queue), never a fabricated position.
                assert_eq!(before, None, "after Gamma's row = the queue tail");
            }
            other => panic!("{other:?}"),
        }
    }

    /// Regressions 6/7: the playing row is not grabbable and not a valid
    /// target; a drag released outside the queue (or cancelled) mutates
    /// nothing but resets the drop feedback.
    #[test]
    fn ux_q02_playing_row_and_outside_release_are_inert() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        // Try to grab the playing row.
        let playing = point_center(w, None, Some(0));
        press(w, playing);
        move_to(w, slint::LogicalPosition { x: playing.x + 30.0, y: playing.y });
        move_to(w, point_center(w, None, Some(1)));
        release(w, point_center(w, None, Some(1)));
        assert!(commands.try_recv().is_err(), "no drag starts from the playing row");
        assert!(!w.get_drop_zone_active(), "the playing row never set drop feedback");
        // Also: a cancelled drag (released over the library half).
        let from = point_center(w, None, Some(2));
        press(w, from);
        move_to(w, slint::LogicalPosition { x: from.x + 20.0, y: from.y });
        move_to(w, point_center(w, None, Some(1)));
        assert!(w.get_drop_zone_active());
        let abort = slint::LogicalPosition { x: from.x, y: point_center(w, Some(0), None).y };
        move_to(w, abort);
        release(w, abort);
        assert!(
            commands.try_recv().is_err(),
            "a drag released outside the queue must change nothing"
        );
        assert!(
            !w.get_drop_zone_active(),
            "drag reset clears the highlighted drop zone"
        );
        assert!(w.get_drop_index() == -1 && !w.get_drop_after(), "indicator cleared");
    }

    /// Regression 9: selection and double-click Play Now survive the drag
    /// wrappers: single click selects, double-click starts Play Now, and the
    /// drag gesture is not a click.
    #[test]
    fn ux_q02_selection_and_double_click_survive_drag_support() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        let at = point_center(w, Some(1), None);
        press(w, at);
        release(w, at);
        assert_eq!(w.get_selected(), 1, "plain click still selects the row");
        move_to(w, slint::LogicalPosition { x: at.x + 60.0, y: at.y + 40.0 });
        release(w, at); // stray release after a threshold move: not a click
        assert!(
            commands.try_recv().is_err(),
            "a pointer drag that crossed the threshold is not a click"
        );
        // Double-click → Play Now (UX-Q01.1 contract).
        press(w, at);
        release(w, at);
        press(w, at);
        release(w, at);
        match commands.try_recv() {
            Ok(Command::Select { item, action, .. }) => {
                assert_eq!(item.id, ItemId(11));
                assert!(matches!(action, LibraryAction::PlayNow));
            }
            other => panic!("double-click must Play Now: {other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// Regression 13: removing via × still reaches the button inside the
    /// DragArea/DropArea wrappers, and every authoritative queue row keeps a
    /// distinct identity in the projection payloads.
    #[test]
    fn ux_q02_queue_row_identities_and_remove_button_survive() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        let rows: Vec<UpNextRow> = (0..w.get_upnext().row_count())
            .filter_map(|i| w.get_upnext().row_data(i as usize))
            .collect();
        let ids: std::collections::HashSet<_> =
            rows.iter().map(|r| r.occurrence.clone()).collect();
        assert_eq!(ids.len(), rows.len(), "no duplicate identities projected");
        assert!(rows[0].playing, "the accepted occurrence is flagged");
        // The × removal button inside the wrapped row: invoke the same
        // remove(index) contract (the button maps 1:1).
        w.invoke_remove(2);
        match commands.try_recv() {
            Ok(Command::Remove { occurrence: occ, .. }) => assert_eq!(occ, occurrence(3)),
            other => panic!("{other:?}"),
        }
        assert!(commands.try_recv().is_err());
    }

    /// Regression 12: hide/reopen does not change queue state; the
    /// projection is re-attached from the same authoritative snapshot.
    #[test]
    fn ux_q02_hide_and_reopen_preserve_queue_projection() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let before: Vec<String> = {
            let w = ui.window.as_ref().unwrap();
            (0..w.get_upnext().row_count())
                .filter_map(|i| w.get_upnext().row_data(i as usize))
                .map(|r| format!("{}|{}|{}", r.occurrence, r.playing, r.label))
                .collect()
        };
        ui.release().expect("release");
        assert!(
            commands.try_recv().is_err(),
            "hiding never touches the queue authority"
        );
        ui.attach().expect("reattach");
        ui.refresh_projection(&projection);
        let after: Vec<String> = {
            let w = ui.window.as_ref().unwrap();
            (0..w.get_upnext().row_count())
                .filter_map(|i| w.get_upnext().row_data(i as usize))
                .map(|r| format!("{}|{}|{}", r.occurrence, r.playing, r.label))
                .collect()
        };
        assert_eq!(before, after, "reopen projects the identical queue");
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn ui0_repeated_release_expires_weak_and_close_quits() {
        testing_backend();
        let p = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(p.clone());
        let mut ui = UserInterface::new(bridge.clone());
        ui.allow_background();
        for _ in 0..12 {
            ui.show().unwrap();
            let w = ui.window.as_ref().unwrap();
            w.set_selected(1);
            w.set_folder_path("/музыка с пробелами".into());
            let weak = w.as_weak();
            ui.hide().unwrap();
            ui.show().unwrap();
            assert_eq!(ui.window.as_ref().unwrap().get_selected(), 1);
            ui.release().unwrap();
            assert!(weak.upgrade().is_none(), "old component must expire");
            assert!(!bridge.stop.load(std::sync::atomic::Ordering::Acquire));
            assert!(commands.try_recv().is_err(), "lifecycle must not emit playback");
            ui.show().unwrap();
            let w = ui.window.as_ref().unwrap();
            assert_eq!(w.get_selected(), 1);
            assert_eq!(w.get_folder_path(), "/музыка с пробелами");
            assert_eq!(w.get_upnext().row_count(), p.queue.len());
            w.invoke_next();
            assert!(matches!(commands.try_recv(), Ok(Command::Next)));
            assert!(commands.try_recv().is_err(), "one callback per action");
            ui.release().unwrap();
        }
        ui.show().unwrap();
        ui.window.as_ref().unwrap().window().dispatch_event(slint::platform::WindowEvent::CloseRequested);
        assert!(bridge.stop.load(std::sync::atomic::Ordering::Acquire));
        assert!(commands.try_recv().is_err());
    }

    /// Regressions 2/8 (UI level): payloads are identity strings; an unknown
    /// or malformed payload can never drop (can-drop rejects all feedback).
    #[test]
    fn ux_q02_unknown_payload_hovers_inert() {
        testing_backend();
        let projection = playing_projection();
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().expect("window");
        ui.window.as_ref().unwrap().set_queue_open(true);
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        // Forge a foreign transfer: opaque to the queue column.
        let mut foreign = DataTransfer::default();
        foreign.set_plain_text("weird:payload".into());
        for (target, before) in [(2, true), (-1, false)] {
            let accepted = w.invoke_q_can_drop(target, before, foreign.clone());
            assert!(
                !accepted,
                "foreign payload must not become a valid drop: {target}"
            );
            w.invoke_q_drop(target, before, foreign.clone());
            assert!(commands.try_recv().is_err(), "no command from a foreign payload");
        }
        assert!(!w.get_drop_zone_active(), "no false hover highlight");
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn nui01_queue_callbacks_keep_displayed_revision_and_reject_missing_drop_target() {
        testing_backend();
        let mut projection = playing_projection();
        projection.session.queue_revision = 42;
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().unwrap();
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        w.invoke_remove(2);
        assert!(matches!(commands.try_recv(), Ok(Command::Remove {
            expected_revision: 42, occurrence: id,
        }) if id == occurrence(3)));
        let payload = drag_payload(QUEUE_PAYLOAD_PREFIX, occurrence_hex(occurrence(3)));
        w.invoke_q_drop(1, true, payload.clone());
        assert!(matches!(commands.try_recv(), Ok(Command::DragQueue {
            expected_revision: 42, occurrence: id, before: Some(anchor),
        }) if id == occurrence(3) && anchor == occurrence(2)));
        for before in [true, false] {
            w.invoke_q_drop(99, before, payload.clone());
            assert!(commands.try_recv().is_err());
            assert!(w.get_error().contains("left the queue"));
        }
        let payload = drag_payload(LIB_PAYLOAD_PREFIX, "10".into());
        w.invoke_q_drop(1, true, payload);
        assert!(matches!(commands.try_recv(), Ok(Command::Select {
            action: LibraryAction::DropAt { expected_revision: 42, .. }, ..
        })));
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn nui01_projection_updates_do_not_emit_intents_or_rebuild_queue_on_position_ticks() {
        testing_backend();
        let mut projection = playing_projection();
        projection.current = Some(projection.queue[0].clone());
        let (bridge, commands) = Bridge::detached_for_tests(projection.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().unwrap();
        ui.refresh_projection(&projection);
        let initial = ui.window.as_ref().unwrap().get_upnext();
        projection.session.position = Some(liteplayer_core::MediaPosition::from_millis(100));
        ui.refresh_projection(&projection);
        assert!(initial == ui.window.as_ref().unwrap().get_upnext());
        projection.session.accepted = Some(accepted(2, 21));
        projection.current = Some(projection.queue[1].clone());
        ui.refresh_projection(&projection);
        let w = ui.window.as_ref().unwrap();
        assert!(!w.get_upnext().row_data(0).unwrap().playing);
        assert!(w.get_upnext().row_data(1).unwrap().playing);
        assert_eq!(w.get_now_title(), "Beta");
        assert!(commands.try_recv().is_err(), "projection changes must not feed back as commands");
    }

    #[test]
    fn queue_rows_group_by_origin_and_count_headers_for_geometry() {
        testing_backend();
        let mut p = playing_projection();
        let album = InsertionOrigin::Album { album_id: 7, library_revision: 1 };
        {
            let queue = Arc::make_mut(&mut p.queue);
            queue.push(QueueRow { occurrence: occurrence(4), item: item(23, "Delta") });
            queue.push(QueueRow { occurrence: occurrence(5), item: item(24, "Epsilon") });
            for q in queue.iter_mut() { q.item.duration_ms = 60_000; }
            queue[4].item.artist.clear();
        }
        // [Earlier: 1] [Now playing: 2] [Album: 3, 4] [Play next: 5]
        p.session.accepted = Some(accepted(2, 21));
        p.current = Some(p.queue[1].clone());
        p.session.position = Some(liteplayer_core::MediaPosition::from_millis(30_000));
        p.session.origins = Arc::new(std::collections::BTreeMap::from([
            (occurrence(1), album),
            (occurrence(2), album),
            (occurrence(3), album),
            (occurrence(4), album),
            (occurrence(5), InsertionOrigin::PlayNext),
        ]));
        let (bridge, commands) = Bridge::detached_for_tests(p.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().unwrap();
        ui.refresh_projection(&p);
        let w = ui.window.as_ref().unwrap();
        let rows: Vec<UpNextRow> = (0..w.get_upnext().row_count()).filter_map(|i| w.get_upnext().row_data(i)).collect();
        let headers: Vec<(&str, &str, i32)> = rows.iter().map(|r| (r.group.as_str(), r.group_detail.as_str(), r.groups)).collect();
        assert_eq!(headers, [
            ("Earlier", "", 1),
            ("Now playing", "", 2),
            ("Album", "Album", 3),
            ("", "", 3),
            ("Play next", "", 4),
        ]);
        assert_eq!(rows[0].title, "Playing");
        assert_eq!(rows[4].artist, "");
        assert_eq!(rows[1].duration, "1:00");
        assert!(rows[1].playing && !rows[2].playing);
        // 5 tracks; 30 s left of the current one plus three minutes after it.
        assert_eq!(w.get_queue_summary(), "5 tracks · 4 min left");
        // Geometry: on the Queue screen every header above a row adds one
        // group height; the Library side panel has no headers.
        // Size.queue-row / Size.queue-group (theme.slint).
        let (row, group) = (62.0, 34.0);
        let y = |i| w.invoke_queue_row_center(i).y - w.get_queue_origin_y();
        assert_eq!(y(3), 3.0 * row + row / 2.0);
        w.invoke_show_screen(2);
        assert_eq!(y(0), row / 2.0 + group);
        assert_eq!(y(3), 3.0 * row + row / 2.0 + 3.0 * group);
        assert_eq!(y(4), 4.0 * row + row / 2.0 + 4.0 * group);
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn queue_summary_counts_tracks_and_time_left() {
        assert_eq!(super::queue_summary(0, 0, None), "");
        assert_eq!(super::queue_summary(1, 0, Some(0)), "1 track");
        assert_eq!(super::queue_summary(3, 600_000, Some(90_000)), "3 tracks · 12 min left");
        assert_eq!(super::queue_summary(3, 600_000, None), "3 tracks · 10 min in total");
        assert_eq!(super::queue_summary(40, 3_900_000, Some(0)), "40 tracks · 1 h 05 min left");
    }

    #[test]
    fn now_playing_spread_unglues_facts_and_follows_the_reducer_successor() {
        testing_backend();
        let mut p = playing_projection();
        p.current = Some(p.queue[0].clone());
        {
            let queue = Arc::make_mut(&mut p.queue);
            queue[0].item.duration_ms = 241_000;
            queue[0].item.album.clear();
            queue[2].item.artist.clear();
        }
        p.current = Some(p.queue[0].clone());
        // The reducer skips Beta (e.g. unschedulable): Next is Gamma, not
        // the following queue row.
        p.session.next_occurrence = Some(occurrence(3));
        let (bridge, commands) = Bridge::detached_for_tests(p.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().unwrap();
        ui.refresh_projection(&p);
        let w = ui.window.as_ref().unwrap();
        assert_eq!(w.get_now_title(), "Playing");
        assert_eq!(w.get_now_artist(), "Artist");
        assert_eq!(w.get_now_album_title(), "", "absent album tag is not invented");
        assert_eq!(w.get_now_album(), "Unknown album", "placeholder key matches the library");
        // D1: through the window's own CoverArt handlers, the untagged
        // album keys the neutral icon (no monogram, no tone), not a "U".
        let covers = w.global::<CoverArt>();
        assert_eq!(covers.invoke_monogram(w.get_now_album()), "");
        assert_eq!(covers.invoke_tone(w.get_now_album()), -1);
        assert_eq!(covers.invoke_monogram(w.get_up_next_album()), "A");
        assert_eq!(w.get_now_facts(), "4:01 · 1 of 3 in queue");
        assert!(w.get_up_next());
        assert_eq!(w.get_up_next_title(), "Gamma");
        assert_eq!(w.get_up_next_artist(), "");
        assert_eq!(w.get_up_next_album(), "Album");
        p.session.next_occurrence = None;
        ui.refresh_projection(&p);
        let w = ui.window.as_ref().unwrap();
        assert!(!w.get_up_next());
        assert_eq!(w.get_up_next_title(), "");
        assert!(commands.try_recv().is_err());
    }

    #[test]
    fn nui02b1_readonly_origins_and_undo_route_displayed_token_without_feedback() {
        use liteplayer_runtime::application::{CommandId, EditRejection, UndoAvailability};
        testing_backend();
        let mut p = playing_projection();
        p.session.queue_revision = 42;
        let album = InsertionOrigin::Album {
            album_id: 12,
            library_revision: 3,
        };
        p.session.current_origin = Some(album);
        p.session.next_origin = Some(InsertionOrigin::PlayNext);
        p.session.origins = Arc::new(std::collections::BTreeMap::from([
            (occurrence(1), album),
            (occurrence(2), InsertionOrigin::PlayNext),
        ]));
        p.session.waiting_origins = Arc::new(vec![OccurrenceOrigin {
            occurrence: occurrence(2),
            origin: InsertionOrigin::PlayNext,
        }]);
        p.session.undo = UndoAvailability {
            token: Some(CommandId(77)),
            reason: None,
            depth: 1,
            retained_bytes: 128,
        };
        let (bridge, commands) = Bridge::detached_for_tests(p.clone());
        let mut ui = UserInterface::new(bridge);
        ui.attach().unwrap();
        ui.refresh_projection(&p);
        let w = ui.window.as_ref().unwrap();
        assert!(w.get_can_undo());
        assert_eq!(w.get_current_origin(), "Album");
        assert_eq!(w.get_next_origin(), "Play next");
        assert!(w.get_upnext().row_data(1).unwrap().waiting);
        assert_eq!(
            w.get_upnext().row_data(2).unwrap().origin,
            "Origin unavailable"
        );
        assert!(commands.try_recv().is_err());
        w.invoke_undo();
        assert!(matches!(
            commands.try_recv(),
            Ok(Command::Undo {
                expected_revision: 42,
                token: CommandId(77)
            })
        ));
        ui.release().unwrap();
        ui.show().unwrap();
        assert!(ui.window.as_ref().unwrap().get_can_undo());
        assert!(commands.try_recv().is_err());
        p.session.queue_revision = 43;
        p.session.undo.token = Some(CommandId(78));
        ui.refresh_projection(&p);
        ui.window.as_ref().unwrap().invoke_undo();
        assert!(matches!(
            commands.try_recv(),
            Ok(Command::Undo {
                expected_revision: 43,
                token: CommandId(78)
            })
        ));
        p.session.undo.token = None;
        p.session.undo.reason = Some(EditRejection::PlaybackChanged);
        ui.refresh_projection(&p);
        let w = ui.window.as_ref().unwrap();
        assert!(!w.get_can_undo());
        assert_eq!(w.get_undo_unavailable(), "PlaybackChanged");
        w.invoke_undo();
        assert!(commands.try_recv().is_err());
    }
    #[test]
    fn ui1_entities_open_by_id_and_ignore_late_projection() {
        testing_backend();
        let mut p = playing_projection();
        p.entities = Arc::new(vec![super::super::adapter::LibraryEntity {
            view: super::super::adapter::LibraryView::Album(liteplayer_library::AlbumId(42)),
            title: "Same title".into(), detail: "Artist A".into(),
        }]);
        p.rows = Arc::new(vec![]);
        let (bridge, commands) = Bridge::detached_for_tests(p.clone());
        let mut ui = UserInterface::new(bridge.clone());
        ui.attach().unwrap();
        ui.refresh_projection(&p);
        assert_eq!(ui.window.as_ref().unwrap().get_entities().row_count(), 1);
        // Align the detached bridge's counter with the initial projection.
        bridge.search(String::new(), false).unwrap();
        ui.window.as_ref().unwrap().invoke_open_entity(0);
        assert_eq!(ui.query_versions().0, 2);
        ui.refresh_projection(&p);
        assert_eq!(ui.window.as_ref().unwrap().get_entities().row_count(), 0);
        ui.release().unwrap();
        ui.attach().unwrap();
        assert_eq!(ui.navigation.borrow().len(), 1);
        assert!(commands.try_recv().is_err(), "browsing never changes playback");
    }

    #[test]
    fn ui1_a2_back_restores_page_identity_focus_and_release_detail() {
        testing_backend();
        let mut parent=playing_projection();
        parent.query_text="Beta".into();
        parent.page_start=Some(super::super::adapter::LibraryCursor::Tracks(liteplayer_library::PaginationCursor {
            revision:parent.library_revision,sort:liteplayer_library::Sort::Title,
            key:liteplayer_library::SortKey {text:"A".into(),disc:0,track:0,id:8},
        }));
        let (bridge,commands)=Bridge::detached_for_tests(parent.clone());
        bridge.search("Beta".into(),false).unwrap();
        let mut ui=UserInterface::new(bridge);ui.attach().unwrap();ui.refresh_projection(&parent);
        let w=ui.window.as_ref().unwrap();w.set_query("Beta".into());w.set_selected(1);w.invoke_focus_search();
        let chosen=parent.rows[1].id;
        w.invoke_open_track(true);
        let mut detail=parent.clone();detail.search_generation=2;detail.view=super::super::adapter::LibraryView::Album(liteplayer_library::AlbumId(42));detail.query_text=String::new();detail.page_start=None;
        ui.refresh_projection(&detail);ui.release().unwrap();ui.attach().unwrap();ui.refresh_projection(&detail);
        assert!(ui.window.as_ref().unwrap().get_album_detail());
        ui.window.as_ref().unwrap().invoke_back();
        parent.search_generation=3;ui.refresh_projection(&parent);
        let w=ui.window.as_ref().unwrap();assert_eq!(w.get_query(),"Beta");assert!(w.get_search_focused());
        assert_eq!(parent.rows[w.get_selected() as usize].id,chosen);
        assert!(ui.displayed.borrow().page_start.is_some());assert!(ui.navigation.borrow().is_empty());
        let mut updated=parent.clone();let mut rows=(*parent.rows).clone();rows.reverse();updated.rows=Arc::new(rows);ui.refresh_projection(&updated);
        assert_eq!(updated.rows[ui.window.as_ref().unwrap().get_selected() as usize].id,chosen);
        updated.rows=Arc::new(updated.rows.iter().filter(|r|r.id!=chosen).cloned().collect());ui.refresh_projection(&updated);
        assert_eq!(ui.window.as_ref().unwrap().get_selected(),-1);
        assert!(commands.try_recv().is_err());
    }

}

#[cfg(test)]
mod presentation {
    #[test]
    fn album_numbers_omit_a_missing_disc_or_track() {
        assert_eq!(super::track_label(Some((0, 1))), "1");
        assert_eq!(super::track_label(Some((2, 3))), "2.03");
        assert_eq!(super::track_label(Some((0, 443))), "443");
        assert_eq!(super::track_label(Some((0, 0))), "");
        assert_eq!(super::track_label(None), "");
        assert_eq!(super::album_meta("2022", 9, Some(31 * 60_000 + 10_000)), "2022 · 9 tracks · 31 min");
        assert_eq!(super::album_meta("", 1, Some(20_000)), "1 track · 1 min");
        assert_eq!(super::album_meta("2023", 14, Some(72 * 60_000)), "2023 · 14 tracks · 1 h 12 min");
        assert_eq!(super::album_meta("", 3, None), "3 tracks");
        assert_eq!(super::track_label(Some((1, 0))), "");
    }
}

#[cfg(test)]
mod design_tokens {
    //! Contrast of the semantic colour pairs, read from the compiled
    //! `Theme` global in both themes (WCAG 2.x relative luminance).
    use super::{MainWindow, Theme};
    use slint::{Color, ComponentHandle};

    fn over(fg: Color, bg: Color) -> Color {
        let a = f32::from(fg.alpha()) / 255.0;
        let mix = |f: u8, b: u8| (f32::from(f) * a + f32::from(b) * (1.0 - a)).round() as u8;
        Color::from_rgb_u8(mix(fg.red(), bg.red()), mix(fg.green(), bg.green()), mix(fg.blue(), bg.blue()))
    }
    fn luminance(c: Color) -> f64 {
        let lin = |v: u8| {
            let v = f64::from(v) / 255.0;
            if v <= 0.04045 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) }
        };
        0.2126 * lin(c.red()) + 0.7152 * lin(c.green()) + 0.0722 * lin(c.blue())
    }
    fn ratio(a: Color, b: Color) -> f64 {
        let (x, y) = (luminance(a), luminance(b));
        (x.max(y) + 0.05) / (x.min(y) + 0.05)
    }

    #[test]
    fn semantic_pairs_meet_contrast_in_both_themes() {
        std::panic::catch_unwind(|| i_slint_backend_testing::init_no_event_loop()).ok();
        let w = MainWindow::new().unwrap();
        let t = w.global::<Theme>();
        assert!(!t.get_dark(), "Paper Light must be the default theme");
        let mut failures = Vec::new();
        let mut extra = Vec::new();
        for dark in [false, true] {
            t.set_dark(dark);
            let name = if dark { "Warm Dark" } else { "Paper Light" };
            let surfaces = [
                ("background", t.get_background()),
                ("surface", t.get_surface()),
                ("surface-raised", t.get_surface_raised()),
                ("surface-hover", t.get_surface_hover()),
                ("row-selected/surface", over(t.get_row_selected(), t.get_surface())),
                ("row-marked/background", over(t.get_row_marked(), t.get_background())),
                ("row-marked/surface-raised", over(t.get_row_marked(), t.get_surface_raised())),
                // Hover stacks on top of the selected and marked fills.
                ("row-selected+hover/surface", over(t.get_row_hover(), over(t.get_row_selected(), t.get_surface()))),
                ("row-selected+hover/background", over(t.get_row_hover(), over(t.get_row_selected(), t.get_background()))),
                ("row-marked+hover/background", over(t.get_row_hover(), over(t.get_row_marked(), t.get_background()))),
            ];
            // Text needs 4.5:1; focus ring, accent bar/icons and the next
            // marker are non-text indicators and need 3:1.
            let foregrounds = [
                ("text", t.get_text(), 4.5),
                ("text-secondary", t.get_text_secondary(), 4.5),
                ("text-muted", t.get_text_muted(), 4.5),
                ("accent-text", t.get_accent_text(), 4.5),
                ("accent", t.get_accent(), 3.0),
                ("focus", t.get_focus(), 3.0),
                ("next", t.get_next(), 3.0),
            ];
            for (fg_name, fg, min) in foregrounds {
                for (bg_name, bg) in surfaces {
                    let r = ratio(fg, bg);
                    if r < min { failures.push(format!("{name}: {fg_name} on {bg_name} = {r:.2} < {min}")); }
                }
            }
            // Now Playing's artwork mat: the quiet field of any cover colour
            // keeps every text token readable, even at the extremes.
            for (r, g, b) in [(0, 0, 0), (255, 255, 255), (176, 38, 32), (246, 226, 80), (22, 48, 120), (30, 140, 70), (255, 0, 255)] {
                let field = t.invoke_quiet_field(Color::from_rgb_u8(r, g, b));
                for (fg_name, fg) in [("text", t.get_text()), ("text-secondary", t.get_text_secondary()), ("text-muted", t.get_text_muted())] {
                    let ratio = ratio(fg, field);
                    if ratio < 4.5 { failures.push(format!("{name}: {fg_name} on quiet-field(#{r:02x}{g:02x}{b:02x}) = {ratio:.2} < 4.5")); }
                }
            }
            let mut pair = |label: &str, fg: Color, bg: Color| {
                let r = ratio(fg, bg);
                if r < 4.5 { failures.push(format!("{name}: {label} = {r:.2} < 4.5")); }
            };
            pair("on-accent on accent", t.get_on_accent(), t.get_accent());
            pair("on-accent on accent-hover", t.get_on_accent(), t.get_accent_hover());
            pair("danger on its banner", t.get_danger(), over(t.get_danger_muted(), t.get_surface_raised()));
            pair("warning on its banner", t.get_warning(), over(t.get_warning_muted(), t.get_surface_raised()));
            pair("danger on surface-raised", t.get_danger(), t.get_surface_raised());
            // Placeholder monograms on every cover tone (and the neutral one).
            for index in -1..6 {
                let tone = t.invoke_cover_tone(index);
                pair(&format!("cover-ink on cover-tone({index})"), t.get_cover_ink(), tone);
                let icon = ratio(t.get_text_muted(), tone);
                if icon < 3.0 { extra.push(format!("{name}: placeholder icon on cover-tone({index}) = {icon:.2} < 3")); }
            }
            // Tones are distinct from each other and from the neutral one.
            let tones: Vec<Color> = (-1..6).map(|i| t.invoke_cover_tone(i)).collect();
            for (i, a) in tones.iter().enumerate() {
                for b in &tones[i + 1..] {
                    if a == b { extra.push(format!("{name}: duplicate cover tone {a:?}")); }
                }
            }
            // The prepared quiet cover field keeps every text token readable
            // whatever the artwork colour, including fully saturated ones.
            let quiet = t.get_quiet_field_strength();
            assert!((0.0..=0.12).contains(&quiet), "quiet field must stay quiet");
            let canvas = t.get_background();
            for raw in [Color::from_rgb_u8(255, 0, 0), Color::from_rgb_u8(0, 0, 255), Color::from_rgb_u8(0, 0, 0), Color::from_rgb_u8(255, 255, 255), Color::from_rgb_u8(20, 160, 40)] {
                let field = t.invoke_quiet_field(raw);
                // The field is mostly canvas: `quiet` of the tone at most.
                let expected = over(Color::from_argb_u8((quiet * 255.0).round() as u8, raw.red(), raw.green(), raw.blue()), canvas);
                let drift = [(field.red(), expected.red()), (field.green(), expected.green()), (field.blue(), expected.blue())]
                    .iter().map(|&(a, b)| a.abs_diff(b)).max().unwrap();
                if drift > 2 { extra.push(format!("{name}: quiet-field({raw:?}) = {field:?}, expected about {expected:?}")); }
                for (label, fg) in [("text", t.get_text()), ("text-secondary", t.get_text_secondary()), ("text-muted", t.get_text_muted()), ("accent-text", t.get_accent_text())] {
                    pair(&format!("{label} on quiet-field({raw:?})"), fg, field);
                }
            }
        }
        failures.extend(extra);
        assert!(failures.is_empty(), "contrast failures:\n{}", failures.join("\n"));
    }
}

#[cfg(test)]
mod album_grid {
    //! Library album grid: columns, cover size and the virtualised cover
    //! window all derive from the measured grid width.
    use super::MainWindow;
    use slint::ComponentHandle;

    #[test]
    fn geometry_fills_the_width_and_virtual_window_matches_scroll() {
        std::panic::catch_unwind(|| i_slint_backend_testing::init_no_event_loop()).ok();
        let w = MainWindow::new().unwrap();
        // (window width, measured grid width, expected columns, minimum cover)
        for (window, grid, columns, min_cover) in [
            (938.0, 858.0, 4, 184.0),
            (1440.0, 1208.0, 5, 184.0),
            (1920.0, 1688.0, 6, 230.0),
            (700.0, 300.0, 2, 100.0),
        ] {
            w.window().set_size(slint::LogicalSize::new(window, 900.0));
            w.set_grid_width(grid);
            w.set_grid_height(600.0);
            w.set_entity_scroll(0.0);
            let (cols, cover, step) = (w.get_art_columns(), w.get_art_cover(), w.get_art_step());
            assert_eq!(cols, columns, "columns at {window}px");
            assert!(cover >= min_cover, "cover {cover} at {window}px");
            // Usable width: grid minus scrollbar gutter (12) and the focus-ring
            // inset on both sides (2 × 4).
            let usable = grid - 12.0 - 8.0;
            let used = cols as f32 * cover + (cols - 1) as f32 * 20.0;
            assert!(used <= usable + 0.5, "grid overflows at {window}px: {used} > {usable}");
            assert!(used >= usable - cols as f32, "grid leaves a gap at {window}px: {used}");
            assert!(step > cover, "row pitch includes the caption");
            assert_eq!(w.get_art_first(), 0);
            for rows in [0, 1, 3, 10] {
                // 12 px top inset precedes the first row.
                w.set_entity_scroll(-(rows as f32) * step - 12.0 - 1.0);
                let (first, end) = (w.get_art_first(), w.get_art_end());
                assert_eq!(first, rows * cols, "first visible tile after {rows} rows at {window}px");
                assert_eq!(first % cols, 0);
                // The window reaches past the bottom edge of the viewport.
                assert!(12.0 + (end / cols) as f32 * step >= 12.0 + rows as f32 * step + 1.0 + 600.0);
            }
        }
    }

    #[test]
    fn long_now_playing_text_never_squeezes_the_seek_bar() {
        // D2: a long artist line used to take the transport's free width
        // and leave the position bar ~30 px wide in a compact window.
        std::panic::catch_unwind(|| i_slint_backend_testing::init_no_event_loop()).ok();
        let long = "The Extraordinarily Long-Named Chamber Ensemble of the Northern Coastal Provinces and Friends";
        for (width, compact) in [(640.0, true), (938.0, true), (1050.0, false), (1440.0, false)] {
            let w = MainWindow::new().unwrap();
            w.window().set_size(slint::LogicalSize::new(width, 900.0));
            w.set_compact(compact);
            w.set_now_title(long.into());
            w.set_now_detail(format!("{long} · Yellow Fields").into());
            w.show().unwrap();
            let seek = w.get_scrub_width();
            assert!(seek >= 200.0, "{width} px: seek bar {seek} px");
            // The text still gets its share: the bar is not simply wider
            // than everything else.
            assert!(w.get_scrub_x() >= if compact { 120.0 } else { 206.0 }, "{width} px: info block {}", w.get_scrub_x());
            w.hide().unwrap();
        }
        // With room to spare the bar is as wide as before (no new cap).
        let w = MainWindow::new().unwrap();
        w.window().set_size(slint::LogicalSize::new(1440.0, 900.0));
        w.set_now_title("Fields".into());
        w.set_now_detail("Ilse Varga · Paper Moons".into());
        w.show().unwrap();
        assert!(w.get_scrub_width() > 500.0, "short text: {}", w.get_scrub_width());
    }

    #[test]
    fn arrow_keys_move_by_row_and_tile_in_the_grid() {
        use super::TrackRow;
        use slint::platform::{Key, WindowEvent};
        use slint::{ModelRc, VecModel};
        use std::rc::Rc;
        std::panic::catch_unwind(|| i_slint_backend_testing::init_no_event_loop()).ok();
        let w = MainWindow::new().unwrap();
        w.window().set_size(slint::LogicalSize::new(938.0, 900.0));
        w.set_grid_width(858.0);
        w.set_grid_height(600.0);
        let row = |i: usize| TrackRow { title: format!("Album {i}").into(), ..Default::default() };
        w.set_entities(ModelRc::from(Rc::new(VecModel::from((0..10).map(row).collect::<Vec<_>>()))));
        w.set_active_section(1);
        w.set_selected(0);
        let keyboard = crate::keys::Keyboard::default();
        super::attach_keyboard(&w, &keyboard);
        w.show().unwrap();
        w.invoke_focus_results();
        // The shown grid measures its real viewport; expectations follow it.
        let c = w.get_art_columns();
        assert!((2..=4).contains(&c), "columns {c}");
        let press = |key: Key| {
            let text: slint::SharedString = key.into();
            w.window().dispatch_event(WindowEvent::KeyPressed { text: text.clone() });
            w.window().dispatch_event(WindowEvent::KeyReleased { text });
            w.get_selected()
        };
        let last = 9;
        assert_eq!(press(Key::DownArrow), c, "Down moves one row");
        assert_eq!(press(Key::RightArrow), c + 1, "Right moves one tile");
        let mut at = c + 1;
        while at + c <= last {
            at += c;
            assert_eq!(press(Key::DownArrow), at);
        }
        assert_eq!(press(Key::DownArrow), last, "Down clamps to the last tile");
        assert_eq!(press(Key::DownArrow), last);
        assert_eq!(press(Key::LeftArrow), last - 1);
        assert_eq!(press(Key::UpArrow), last - 1 - c, "Up moves one row");
        assert_eq!(press(Key::LeftArrow), last - 2 - c);
        for _ in 0..5 { press(Key::UpArrow); }
        assert_eq!(press(Key::UpArrow), 0, "Up clamps to the first tile");
        assert!(w.get_keyboard_cursor(), "arrows switch on the focus ring");
        // 0.6-A2: h/l and j/k (physical keys, Russian glyphs), Home/End, g g, G.
        let letter = |key: crate::keys::PhysKey, text: &str, shift: bool| {
            if shift { w.window().dispatch_event(WindowEvent::KeyPressed { text: Key::Shift.into() }); }
            keyboard.physical.set(Some(key));
            let text: slint::SharedString = text.into();
            w.window().dispatch_event(WindowEvent::KeyPressed { text: text.clone() });
            w.window().dispatch_event(WindowEvent::KeyReleased { text });
            if shift { w.window().dispatch_event(WindowEvent::KeyReleased { text: Key::Shift.into() }); }
            w.get_selected()
        };
        use crate::keys::PhysKey as P;
        assert_eq!(letter(P::L, "д", false), 1, "l moves one tile right");
        assert_eq!(letter(P::J, "о", false), 1 + c, "j moves one row down");
        assert_eq!(letter(P::H, "р", false), c, "h moves one tile left");
        assert_eq!(letter(P::K, "л", false), 0, "k moves one row up");
        assert_eq!(press(Key::End), last, "End: last tile");
        assert_eq!(press(Key::Home), 0, "Home: first tile");
        assert_eq!(letter(P::G, "П", true), last, "Shift+G: last tile");
        assert_eq!(letter(P::G, "п", false), last);
        assert_eq!(letter(P::G, "п", false), 0, "g g: first tile");
        // Outside the grid (track list) Up/Down stay one row, Left/Right do nothing.
        w.set_entities(ModelRc::default());
        w.set_tracks(ModelRc::from(Rc::new(VecModel::from((0..10).map(row).collect::<Vec<_>>()))));
        w.set_active_section(0);
        w.set_selected(0);
        assert_eq!(press(Key::DownArrow), 1);
        assert_eq!(press(Key::RightArrow), 1);
        w.hide().unwrap();
    }
}
