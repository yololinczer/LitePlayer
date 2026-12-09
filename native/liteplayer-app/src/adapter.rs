//! Bounded UI projection. All playback decisions remain in SessionHost.
#[path = "saved_queue.rs"]
mod saved_queue;
use crate::messages;
use liteplayer_core::{MediaPosition, PlaybackState};
use liteplayer_library::{
    AuthorizedLibrarySource, Cancellation, ItemId, ItemSummary, LibraryReader, LibraryRevision,
    ListeningView, PaginationCursor, PlaylistEdit, PlaylistEntryId, PlaylistId, PlaylistSummary, SearchQuery, SearchService, Sort,
};
use liteplayer_runtime::application::*;
use std::{
    collections::{BTreeMap, HashSet, VecDeque},
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, SyncSender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueueRow {
    pub occurrence: QueueEntryId,
    pub item: ItemSummary,
}
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct AlbumFacts {
    pub artist: String,
    pub year: String,
    pub tracks: i64,
}
#[derive(Clone, Debug)]
pub struct Projection {
    pub rows: Arc<Vec<ItemSummary>>,
    pub playlist_entries: Arc<Vec<PlaylistEntryId>>,
    pub playlist_statuses: Arc<Vec<(&'static str, bool)>>,
    pub(crate) playlist_audio: Arc<Vec<Option<crate::source_discovery::Provider>>>,
    pub entities: Arc<Vec<LibraryEntity>>,
    pub heading: String,
    pub view_detail: String,
    /// Album view only: artist, year ("" when untagged) and visible track
    /// count, kept apart so the album spread can set them separately.
    pub album: Option<AlbumFacts>,
    pub playlists: Arc<Vec<PlaylistSummary>>,
    pub view: LibraryView,
    pub query_text: String,
    pub page_start: Option<LibraryCursor>,
    pub page_next: Option<LibraryCursor>,
    pub numbers: Arc<BTreeMap<liteplayer_library::ItemId, (i64, i64)>>,
    pub search_generation: u64,
    pub library_revision: LibraryRevision,
    pub library_status: String,
    pub has_next: bool,
    pub queue: Arc<Vec<QueueRow>>,
    pub current: Option<QueueRow>,
    pub session: SessionSnapshot,
    pub error: String,
    /// The error came from a playback/queue command and is cleared by the
    /// next command that succeeds.
    pub error_transient: bool,
    pub radio: bool,
    pub ready: bool,
    pub retired: bool,
    pub play_intent_ns: Option<u64>,
    pub play_acceptance_ns: Option<u64>,
    pub play_occurrence: Option<QueueEntryId>,
    /// A stale YouTube link of the occurrence the user asked to play is
    /// being refreshed (Stage 1); the UI shows "Getting link…".
    pub refreshing_link: bool,
}
impl Default for Projection {
    fn default() -> Self {
        Self {
            rows: Arc::new(vec![]),
            playlist_entries: Arc::default(),
            playlist_statuses: Arc::default(),
            playlist_audio: Arc::default(),
            entities: Arc::new(vec![]),
            heading: "Tracks".into(),
            view_detail: String::new(),
            album: None,
            playlists: Arc::default(),
            view: LibraryView::Tracks, query_text: String::new(), page_start: None, page_next: None,
            numbers: Arc::default(),
            search_generation: 0,
            library_revision: LibraryRevision(0),
            library_status: "Loading library…".into(),
            has_next: false,
            queue: Arc::new(vec![]),
            current: None,
            session: SessionSnapshot::default(),
            error: String::new(),
            error_transient: false,
            radio: false,
            ready: false,
            retired: false,
            play_intent_ns: None,
            play_acceptance_ns: None,
            play_occurrence: None,
            refreshing_link: false,
        }
    }
}
impl Projection {
    pub fn row_key(&self, index: usize) -> Option<ItemId> {
        let item = self.rows.get(index)?;
        if matches!(self.view, LibraryView::Playlist(_)) {
            return self.playlist_entries.get(index).map(|entry| ItemId(-entry.0));
        }
        Some(item.id)
    }

    pub fn row_index(&self, key: ItemId) -> Option<usize> {
        (0..self.rows.len()).find(|&index| self.row_key(index) == Some(key))
    }
}

/// UX-Q01: how a library selection changes the queue. Every action keeps the
/// existing occurrences, their order and their identity; none reorders and
/// none clears the waiting queue.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LibraryAction {
    /// Play the selected track immediately, keeping the waiting queue. The
    /// previous current track becomes reachable through playback history.
    PlayNow,
    /// Insert immediately after the accepted occurrence, at the head of the
    /// pending queue, after entries consecutively added via Play Next. Does
    /// not interrupt the current track.
    PlayNext,
    /// Append at the end of the queue. Does not interrupt playback.
    Append,
    /// UX-Q02: library drag & drop inserted relative to a specific queue
    /// occurrence (identity, never a transient index). `None` targets an
    /// empty queue (head). Copy semantics: the library item stays, a new
    /// occurrence is born; playback is never interrupted and the drag never
    /// starts the track.
    DropAt {
        expected_revision: u64,
        target: Option<QueueEntryId>,
        after: bool,
    },
}
/// UX-Q02: standalone reorder of a waiting queue occurrence. Only the queue
/// order changes; sources, the accepted occurrence, pending opens and PCM
/// playback are untouched (`SessionCommand::Reorder` has no audio effect).
pub(crate) const PLAYING_CANNOT_BE_MOVED: &str = "The playing track cannot be moved";
#[derive(Clone, Debug)]
pub enum Command {
    Album { album: liteplayer_library::AlbumId, revision: LibraryRevision, play: bool },
    AlbumReady { request: AlbumRequest, items: Vec<ItemSummary>, authorized: Vec<AuthorizedLibrarySource> },
    /// Already-resolved Native sources, e.g. an authorized online integration.
    /// This boundary supplies data only; the existing owner validates and adopts it.
    ResolvedQueue {
        expected_revision: u64,
        sources: Vec<SessionSource>,
        rows: Vec<QueueRow>,
        /// Optional explicit provenance from the trusted resolver/library port.
        /// Empty preserves UnspecifiedLegacy; the owner validates every ID.
        origins: Vec<OccurrenceOrigin>,
        play: Option<QueueEntryId>,
    },
    Select {
        item: ItemSummary,
        revision: LibraryRevision,
        action: LibraryAction,
    },
    QueueSelection {
        items: Vec<ItemSummary>,
        revision: LibraryRevision,
        play_next: bool,
    },
    PlayOnline { source: crate::providers::OnlineSource, item: ItemSummary, action: LibraryAction },
    QueuePlaylist {
        expected_revision: u64,
        sources: Vec<(ItemSummary, PlaylistQueueSource)>,
        action: LibraryAction,
    },
    Next,
    SetRepeat(RepeatMode),
    SetRadio(bool),
    RadioReady { generation: u64, revision: LibraryRevision, item: ItemSummary },
    Shuffle { expected_revision: u64 },
    /// UX-Q01: previous navigation. Longer than 3 s into the current track it
    /// restarts it with a plain seek; otherwise it walks playback history via
    /// the queue authority (`SessionCommand::Previous`, `NoPrevious` if empty).
    Previous,
    Pause,
    Resume,
    Stop,
    Seek(u64),
    Undo { expected_revision: u64, token: CommandId },
    Remove { expected_revision: u64, occurrence: QueueEntryId },
    /// UX-Q02: Queue → Queue = Move. `before: Some(id)` moves `occurrence`
    /// directly before that waiting occurrence, `None` moves it to the end.
    /// Identity-addressed, so translating it into a full permutation is the
    /// adapter's job at the authoritative snapshot, not the UI's guess.
    DragQueue {
        expected_revision: u64,
        occurrence: QueueEntryId,
        before: Option<QueueEntryId>,
    },
    /// 0.6-A4 Enter on the Queue screen: play exactly this occurrence (a
    /// duplicate is never confused with its twin). The queue order does not
    /// change; the playing occurrence restarts.
    PlayQueued {
        expected_revision: u64,
        occurrence: QueueEntryId,
    },
}
#[derive(Clone, Debug)]
pub enum PlaylistQueueSource {
    Local(AuthorizedLibrarySource),
    Online(crate::providers::OnlineSource),
}
#[derive(Clone, Debug)]
pub struct LibraryEntity {
    pub view: LibraryView,
    pub title: String,
    pub detail: String,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum LibraryView {
    #[default]
    Tracks,
    Albums,
    Artists,
    Album(liteplayer_library::AlbumId),
    Artist(liteplayer_library::ArtistId),
    ArtistTracks(liteplayer_library::ArtistId),
    RecentlyAdded,
    Playlists,
    Playlist(PlaylistId),
    Listening(ListeningView),
}
#[derive(Clone, Debug)]
pub enum LibraryCursor {
    Tracks(PaginationCursor), Search(liteplayer_library::SearchCursor), Entities(liteplayer_library::EntityCursor),
    Listening { offset: usize, revision: LibraryRevision },
}
#[derive(Clone, Debug)]
pub struct AlbumRequest {
    album: liteplayer_library::AlbumId, revision: LibraryRevision, play: bool,
    queue_revision: u64, epoch: u64, cancel: Cancellation,
}
#[derive(Clone)]
struct Query {
    generation: u64,
    view: LibraryView,
    text: String,
    start: Option<LibraryCursor>,
    target: Option<(liteplayer_library::ItemId, bool)>,
}
#[derive(Default)]
struct NavigationRequest {
    generation: u64,
    view: LibraryView,
    pending: Option<Query>,
}

enum ListeningEdit {
    Favorite(ItemId),
    Played(ItemId, i64),
}
struct RadioRequest {
    generation: u64,
    excluded: HashSet<ItemId>,
}

#[derive(Clone)]
pub struct Bridge {
    tx: SyncSender<Command>,
    navigation: Arc<Mutex<NavigationRequest>>,
    pub stop: Arc<AtomicBool>,
    pub(crate) network_slots: [liteplayer_http::NetworkSlot; crate::source_discovery::Provider::COUNT],
    startup_cancel: Cancellation,
    latest: Arc<Mutex<Projection>>,
    started: Instant,
    authority: Arc<Mutex<Option<SessionHandle>>>,
    album: Arc<Mutex<Option<AlbumRequest>>>,
    playlist_edits: Arc<Mutex<VecDeque<PlaylistEdit>>>,
    listening_edits: Arc<Mutex<VecDeque<ListeningEdit>>>,
    radio_request: Arc<Mutex<Option<RadioRequest>>>,
}
impl Bridge {
    /// Test-only construction point (RCG-07 UI regressions): the bridge has no
    /// adapter worker, the snapshot is pinned to `initial`, and outbound
    /// commands drain through the returned channel instead of a live owner.
    pub fn detached_for_tests(initial: Projection) -> (Self, mpsc::Receiver<Command>) {
        let (tx, rx) = mpsc::sync_channel(32);
        let bridge = Bridge {
            tx,
            navigation: Arc::new(Mutex::new(NavigationRequest::default())),
            stop: Arc::new(AtomicBool::new(false)),
            network_slots: Default::default(),
            startup_cancel: Cancellation::default(),
            latest: Arc::new(Mutex::new(initial)),
            started: Instant::now(),
            authority: Arc::new(Mutex::new(None)),
            album: Arc::new(Mutex::new(None)),
            playlist_edits: Arc::default(),
            listening_edits: Arc::default(),
            radio_request: Arc::default(),
        };
        (bridge, rx)
    }

    pub fn send(&self, command: Command) -> Result<(), String> {
        if let Command::QueueSelection { items, .. } = &command {
            check_queue_space(0, items.len())?;
        }
        if let Command::ResolvedQueue { sources, rows, origins, .. } = &command
            && (sources.len() > MAX_QUEUE
                || rows.len() > MAX_QUEUE
                || origins.len() > MAX_QUEUE
                || rows.iter().any(|r| {
                    [&r.item.title, &r.item.artist, &r.item.album]
                        .into_iter()
                        .any(|t| t.len() > liteplayer_library::MAX_TEXT)
                }))
        {
            return Err("Resolved queue exceeds projection capacity".into());
        }
        self.tx
            .try_send(command)
            .map_err(|e| format!("Command unavailable: {e}"))
    }
    fn request(
        &self,
        view: Option<LibraryView>,
        text: String,
        start: Option<LibraryCursor>,
        next: bool,
        target: Option<(liteplayer_library::ItemId, bool)>,
    ) -> Result<u64, String> {
        if text.len() > 512 {
            return Err("Search is limited to 512 UTF-8 bytes".into());
        }
        let generation;
        let view = {
            let mut navigation = self.navigation.lock().unwrap();
            generation = navigation
                .generation
                .checked_add(1)
                .ok_or("Generation exhausted")?;
            let view = view.unwrap_or(navigation.view);
            let start = if next {
                let p = self.latest.lock().unwrap();
                if p.search_generation != navigation.generation
                    || p.view != view
                    || p.query_text != text
                    || p.page_next.is_none()
                {
                    return Err("Wait for the current page to load before continuing".into());
                }
                p.page_next.clone()
            } else {
                start
            };
            *navigation = NavigationRequest {
                generation,
                view,
                pending: Some(Query {
                    generation,
                    view,
                    text,
                    start,
                    target,
                }),
            };
            view
        };
        if self.tracing() {
            self.note(&format!(
                "NAV_REQUEST generation={generation} view={view:?} target={target:?}"
            ));
        }
        Ok(generation)
    }
    fn publish_library(&self, q: &Query, publish: impl FnOnce(&mut Projection)) {
        let mut navigation = self.navigation.lock().unwrap();
        if navigation.generation == q.generation {
            navigation.view = q.view;
            let mut p = self.latest.lock().unwrap();
            if !matches!(q.view, LibraryView::Playlist(_)) {
                p.playlist_entries = Arc::default();
                p.playlist_statuses = Arc::default();
                p.playlist_audio = Arc::default();
            }
            publish(&mut p);
        }
    }
    pub fn global_search(&self, text: String) -> Result<u64, String> {
        self.request(Some(LibraryView::Tracks), text, None, false, None)
    }
    pub fn edit_playlist(&self, edit: PlaylistEdit) -> Result<(), String> {
        let mut edits = self.playlist_edits.lock().unwrap();
        if edits.len() >= 16 || self.stop.load(Ordering::Acquire) {
            return Err("Playlist editor is busy. Try again.".into());
        }
        edits.push_back(edit);
        Ok(())
    }
    fn listening_edit(&self, edit: ListeningEdit) -> Result<(), String> {
        let mut edits = self.listening_edits.lock().unwrap();
        if edits.len() >= 64 || self.stop.load(Ordering::Acquire) {
            return Err("Listening history is busy. Try again.".into());
        }
        edits.push_back(edit);
        Ok(())
    }

    pub fn toggle_favorite(&self, item: ItemId) -> Result<(), String> {
        self.listening_edit(ListeningEdit::Favorite(item))
    }

    pub fn set_volume(&self, volume: f32) -> Result<(), String> {
        let guard = self.authority.lock().unwrap();
        let handle = guard.as_ref().ok_or("Audio is starting")?;
        handle.set_volume(volume).map_err(|e| messages::logged("volume", e, messages::runtime(e)))
    }
    pub fn set_muted(&self, muted: bool) -> Result<(), String> {
        let guard = self.authority.lock().unwrap();
        let handle = guard.as_ref().ok_or("Audio is starting")?;
        handle.set_muted(muted).map_err(|e| messages::logged("mute", e, messages::runtime(e)))
    }
    pub fn search(&self, text: String, next: bool) -> Result<u64, String> {
        self.request(None, text, None, next, None)
    }
    pub fn browse(&self, view: LibraryView) -> Result<u64, String> {
        self.request(Some(view), String::new(), None, false, None)
    }
    pub fn restore_page(&self, p: &Projection) -> Result<u64, String> {
        self.request(
            Some(p.view),
            p.query_text.clone(),
            p.page_start.clone(),
            false,
            None,
        )
    }
    pub fn open_track(&self, id: liteplayer_library::ItemId, album: bool) -> Result<u64, String> {
        self.request(
            Some(LibraryView::Tracks),
            String::new(),
            None,
            false,
            Some((id, album)),
        )
    }
    pub fn authoritative_snapshot(&self) -> Option<SessionSnapshot> {
        self.authority.lock().unwrap().as_ref().map(SessionHandle::snapshot)
    }
    pub fn snapshot(&self) -> Projection {
        self.latest.lock().unwrap().clone()
    }
    pub fn report_error(&self, message: String) {
        error(self, message);
    }
    pub fn elapsed_ns(&self) -> u64 {
        self.started.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }
    pub(crate) fn tracing(&self) -> bool {
        std::env::var_os("LITEPLAYER_UI_TRACE").is_some()
    }
    pub fn note(&self, message: &str) {
        if self.tracing() {
            eprintln!("APP_BOUNDARY {} {message}", self.elapsed_ns());
        }
    }
    pub fn shutdown(&self) {
        self.startup_cancel.cancel();
        // Serialize shutdown with acceptance so the library worker can drain
        // the final queue without missing a concurrent submission.
        let _edits = self.playlist_edits.lock().unwrap();
        self.stop.store(true, Ordering::Release);
    }
}
pub struct Application {
    pub bridge: Bridge,
    worker: Option<JoinHandle<Result<(), String>>>,
}
/// UX-Q01 threshold: a track playing/seekable longer than this restarts on
/// Previous; earlier presses walk back through playback history instead.
pub const PREVIOUS_RESTART_AFTER_MS: u64 = 3000;
/// "Previous" as a restart decision: purely a projection of the confirmed
/// snapshot. The queue authority is only involved when this is false.
pub(crate) fn should_restart_for_previous(
    position: Option<MediaPosition>,
    can_seek: bool,
    transport: PlaybackState,
) -> bool {
    matches!(transport, PlaybackState::Playing | PlaybackState::Paused)
        && can_seek
        && position.is_some_and(|p| p.as_millis() > PREVIOUS_RESTART_AFTER_MS)
}
/// UX-Q01 Play Next insertion point: head of the pending queue (immediately
/// after the accepted occurrence, or index 0 without one), after entries
/// consecutively added via Play Next (`streak`, reset by any other queue
/// mutation or playback transition).
pub(crate) fn play_next_insert_index(
    order_len: usize,
    accepted_pos: Option<usize>,
    streak: usize,
) -> usize {
    let start = accepted_pos.map_or(0, |i| i + 1);
    start.saturating_add(streak).min(order_len)
}
fn play_next_reference(snapshot: &SessionSnapshot) -> Option<QueueEntryId> {
    snapshot.pending.as_ref()
        .map(|p| p.entry.id)
        .or_else(|| snapshot.accepted.as_ref().map(|a| a.entry.id))
}
/// UX-Q01.1 Play Now short-circuit: a selection that already exists as a queue
/// occurrence plays that occurrence directly — the queue is never reordered
/// or duplicated, and identity (including intentional duplicates) holds.
pub(crate) fn play_now_in_queue(
    order: &[QueueEntryId],
    rows: &BTreeMap<QueueEntryId, QueueRow>,
    item: &ItemSummary,
) -> Option<QueueEntryId> {
    order
        .iter()
        .find(|id| rows.get(id).is_some_and(|r| r.item.id == item.id))
        .copied()
}
/// UX-Q01.1 Play Now on an occurrence that already waits in the queue: the
/// played occurrence moves to the head of the pending queue (immediately
/// after the accepted one). Only this occurrence changes position; every
/// other entry keeps its relative order and identity, so the projection
/// always shows the real future order. Self-play (occurrence already
/// accepted) yields the unchanged order — a pure restart.
pub(crate) fn play_now_reorder(
    order: &[QueueEntryId],
    accepted: Option<QueueEntryId>,
    occurrence: QueueEntryId,
) -> Option<Vec<QueueEntryId>> {
    let mut ids: Vec<_> = order.to_vec();
    ids.iter().position(|id| id == &occurrence)?; // validate presence first
    ids.retain(|id| id != &occurrence);
    let base = accepted
        .map(|a| ids.iter().position(|id| id == &a).map_or(0, |p| p + 1))
        .unwrap_or(0);
    ids.insert(base.min(ids.len()), occurrence);
    Some(ids)
}
/// UX-Q02: decide a drag reorder against the authoritative snapshot: the
/// playing occurrence never moves, a moved-away anchor never guesses, a drop
/// on the own position is a no-op (`None`) instead of a revision bump.
pub(crate) fn queue_drag_decision(
    order: &[QueueEntryId],
    accepted: Option<QueueEntryId>,
    occurrence: QueueEntryId,
    before: Option<QueueEntryId>,
) -> Result<Option<Vec<QueueEntryId>>, &'static str> {
    if Some(occurrence) == accepted {
        return Err(PLAYING_CANNOT_BE_MOVED);
    }
    match move_before(order, occurrence, before) {
        None => Err("Queue changed since the drag; try again"),
        Some(reordered) if reordered.as_slice() == order => Ok(None),
        Some(reordered) => Ok(Some(reordered)),
    }
}
/// Preserve the revision the user saw, including across asynchronous authorization.
fn check_queue_revision(expected: u64, actual: u64) -> Result<(), &'static str> {
    if expected == actual {
        Ok(())
    } else {
        Err("Queue changed since the action; try again (StaleRevision)")
    }
}

/// Online Playback Reliability Stage 1: Enter/click on a queued occurrence.
#[derive(Debug, PartialEq, Eq)]
enum LinkDecision {
    /// Play as is: not YouTube, link still fresh, the playing/opening
    /// occurrence itself, or an unknown occurrence (the owner rejects it).
    Play,
    /// Resolve this video ID again before playing the waiting occurrence.
    Refresh(String),
}

fn link_decision(
    order: &[QueueEntryId],
    playing: &[QueueEntryId],
    occurrence: QueueEntryId,
    links: &BTreeMap<QueueEntryId, crate::providers::YouTubeLink>,
    now_secs: u64,
) -> LinkDecision {
    if playing.contains(&occurrence) || !order.contains(&occurrence) {
        return LinkDecision::Play;
    }
    match links.get(&occurrence) {
        Some(link) if !link.fresh(now_secs) => LinkDecision::Refresh(link.video_id.clone()),
        _ => LinkDecision::Play,
    }
}

/// Occurrences whose source is never swapped: the accepted (playing or
/// paused) one and the one the owner is opening.
fn playing_occurrences(s: &SessionSnapshot) -> Vec<QueueEntryId> {
    s.accepted.iter().map(|a| a.entry.id)
        .chain(s.pending.iter().map(|p| p.entry.id))
        .collect()
}

fn unix_now() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

/// A refreshed link replaces its stale occurrence in place: same slot,
/// neighbours and insertion origin, the same row metadata. The runtime binds
/// one source per occurrence ID (IdentityReuse), so the fresh source gets a
/// new ID. Generic over the source type so the plan is testable without
/// native sources.
#[derive(Debug, PartialEq)]
struct LinkSwap<S> {
    ordered: Vec<S>,
    origins: Vec<OccurrenceOrigin>,
    rows: BTreeMap<QueueEntryId, QueueRow>,
    sources: BTreeMap<QueueEntryId, S>,
}

#[allow(clippy::too_many_arguments)]
fn link_swap<S: Clone>(
    order: &[QueueEntryId],
    playing: &[QueueEntryId],
    expected_revision: u64,
    revision: u64,
    stale: QueueEntryId,
    fresh: (QueueEntryId, S),
    rows: &BTreeMap<QueueEntryId, QueueRow>,
    sources: &BTreeMap<QueueEntryId, S>,
    origins: &BTreeMap<QueueEntryId, InsertionOrigin>,
) -> Result<LinkSwap<S>, &'static str> {
    if expected_revision != revision {
        return Err("The queue changed while the YouTube link was refreshing. Play the track again.");
    }
    if !order.contains(&stale) {
        return Err("The track left the queue while its YouTube link was refreshing.");
    }
    if playing.contains(&stale) {
        return Err("This track started playing while its YouTube link was refreshing.");
    }
    let (id, source) = fresh;
    if order.contains(&id) || sources.contains_key(&id) {
        return Err("Occurrence identity already in use");
    }
    let row = rows.get(&stale).ok_or("Missing queue row")?;
    let ordered = order
        .iter()
        .map(|entry| {
            if *entry == stale {
                Ok(source.clone())
            } else {
                sources.get(entry).cloned().ok_or("Missing bound source")
            }
        })
        .collect::<Result<Vec<_>, _>>()?;
    let mut new_rows = rows.clone();
    new_rows.remove(&stale);
    new_rows.insert(id, QueueRow { occurrence: id, item: row.item.clone() });
    let mut new_sources = sources.clone();
    new_sources.remove(&stale);
    new_sources.insert(id, source);
    let origins = origins
        .get(&stale)
        .filter(|origin| **origin != InsertionOrigin::UnspecifiedLegacy)
        .map(|&origin| OccurrenceOrigin { occurrence: id, origin })
        .into_iter()
        .collect();
    Ok(LinkSwap { ordered, origins, rows: new_rows, sources: new_sources })
}

/// Why a YouTube link is being resolved again.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RefreshKind {
    /// Stage 1: the user played a waiting occurrence with a stale link.
    Play,
    /// Stage 2: the waiting next occurrence has a stale link; swap it in
    /// place without playing. Silent; user commands do not cancel it.
    Prefetch,
    /// Stage 2: opening the occurrence failed with HTTP 403/410; swap it and
    /// play it once more.
    Retry,
}

/// Whether a finished refresh may touch the queue. `Err(None)`: superseded
/// or no longer wanted, dropped silently (including its cancellation
/// error); `Err(Some(..))`: shown to the user, queue untouched.
fn refresh_admission(
    kind: RefreshKind,
    cancelled: bool,
    same_epoch: bool,
    change_pending: bool,
    idle_playback: bool,
) -> Result<(), Option<&'static str>> {
    if cancelled || (kind != RefreshKind::Prefetch && !same_epoch) {
        // A later user command decides what plays now.
        Err(None)
    } else if kind == RefreshKind::Retry && !idle_playback {
        // Something else started playing meanwhile; never hijack it.
        Err(None)
    } else if change_pending {
        match kind {
            RefreshKind::Prefetch => Err(None),
            _ => Err(Some("Queue transaction pending; play the track again.")),
        }
    } else {
        Ok(())
    }
}

/// HTTP 403/410 from a remote source: the signed stream URL expired or was
/// revoked. Other failures (network, 404, 5xx) are not link problems.
fn expired_link_failure(s: &SessionSnapshot) -> bool {
    let failure = match s.failure {
        Some(liteplayer_runtime::RuntimeError::RemoteSource(failure)) => Some(failure),
        _ => s.remote.and_then(|remote| remote.failure),
    };
    failure.is_some_and(|failure| matches!(failure.status, Some(403 | 410)))
}

/// The occurrence whose open just failed with 403/410. `opening` is the
/// pending occurrence and native generation last seen; the failure must
/// belong to that generation, not to the accepted (earlier) track.
fn failed_open(s: &SessionSnapshot, opening: Option<(QueueEntryId, u64)>) -> Option<QueueEntryId> {
    let (id, generation) = opening?;
    (s.pending.is_none()
        && expired_link_failure(s)
        && s.native_generation == Some(generation)
        && s.accepted.as_ref().is_none_or(|a| a.generation != generation))
    .then_some(id)
}

/// Retry once: only a YouTube occurrence that was not itself produced by a
/// retry, and that is still queued.
fn retry_decision(
    failed: QueueEntryId,
    order: &[QueueEntryId],
    links: &BTreeMap<QueueEntryId, crate::providers::YouTubeLink>,
    retried: &std::collections::BTreeSet<QueueEntryId>,
) -> Option<String> {
    (order.contains(&failed) && !retried.contains(&failed))
        .then(|| links.get(&failed).map(|link| link.video_id.clone()))
        .flatten()
}

/// Prefetch the waiting next occurrence once if its link is stale.
fn prefetch_decision(
    s: &SessionSnapshot,
    links: &BTreeMap<QueueEntryId, crate::providers::YouTubeLink>,
    attempted: &std::collections::BTreeSet<QueueEntryId>,
    now_secs: u64,
) -> Option<(QueueEntryId, String)> {
    let next = s.next_occurrence?;
    if attempted.contains(&next) || playing_occurrences(s).contains(&next) || !s.order.contains(&next) {
        return None;
    }
    links.get(&next)
        .filter(|link| !link.fresh(now_secs))
        .map(|link| (next, link.video_id.clone()))
}

/// Test-only fixture (feature `link-fixtures`): append a YouTube occurrence
/// whose stream link has already expired, as if it had been queued hours
/// ago. Grants the yt-dlp network slot, standing in for the user enabling
/// network and the yt-dlp source. The stale URL is never fetched on the
/// Enter path; refreshing it exercises the production Stage 1 chain.
#[cfg(feature = "link-fixtures")]
pub fn append_expired_youtube_fixture(bridge: &Bridge, video_id: &str, title: &str) -> Result<(), String> {
    use crate::providers::{DirectHttps, SourceProvider, YouTubeLink};
    use crate::source_discovery::Provider;
    if video_id.is_empty() || !video_id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
        return Err("Video ID required".into());
    }
    let slot = bridge.network_slots[Provider::YtDlp as usize].clone();
    let permission = slot.permission().unwrap_or_default();
    slot.set(Some(permission.clone()));
    let url = format!("https://rr1---sn-fixture.googlevideo.com/videoplayback?expire=1&id={video_id}");
    let mut source = DirectHttps(permission)
        .resolve(&url, &Cancellation::default())
        .map_err(|e| format!("{e:?}"))?;
    source.request = source.request.with_slot(slot);
    source.youtube = Some(YouTubeLink { video_id: video_id.into(), expires: Some(1) });
    let item = ItemSummary {
        id: ItemId(0),
        title: title.into(),
        artist: "YouTube fixture".into(),
        album: String::new(),
        duration_ms: 0,
        available: true,
        artwork: false,
    };
    bridge.send(Command::PlayOnline { source, item, action: LibraryAction::Append })
}

/// Test-only fixture (feature `link-fixtures`): resolve `video_id` with
/// yt-dlp on a worker, then break the URL signature by changing its
/// `expire` value, so googlevideo answers 403 while the link still looks
/// fresh to the player. Appends it like a normal YouTube result.
#[cfg(feature = "link-fixtures")]
pub fn append_dead_youtube_fixture(bridge: &Bridge, video_id: &str, title: &str) -> Result<(), String> {
    use crate::providers::{DirectHttps, SourceProvider};
    use crate::source_discovery::Provider;
    let slot = bridge.network_slots[Provider::YtDlp as usize].clone();
    let permission = slot.permission().unwrap_or_default();
    slot.set(Some(permission.clone()));
    let (bridge, video_id, title) = (bridge.clone(), video_id.to_owned(), title.to_owned());
    thread::Builder::new().name("liteplayer-link-fixture".into()).spawn(move || {
        let result = (|| -> Result<(), String> {
            let url = crate::source_discovery::fixture_stream_url(&video_id, &permission)?;
            let expires = crate::providers::link_expiry(&url).ok_or("no expire")?;
            let link = crate::providers::YouTubeLink { video_id: video_id.clone(), expires: Some(expires) };
            let dead = url.replacen(&format!("expire={expires}"), &format!("expire={}", expires - 1), 1);
            if dead == url {
                return Err("expire not found in URL".into());
            }
            let mut source = DirectHttps(permission).resolve(&dead, &Cancellation::default())
                .map_err(|e| format!("{e:?}"))?;
            source.request = source.request.with_slot(slot);
            source.youtube = Some(link);
            let item = ItemSummary { id: ItemId(0), title, artist: "YouTube fixture".into(), album: String::new(),
                duration_ms: 0, available: true, artwork: false };
            bridge.send(Command::PlayOnline { source, item, action: LibraryAction::Append })
        })();
        if let Err(e) = result {
            error(&bridge, format!("Dead-link fixture failed: {e}"));
        }
    }).map_err(|e| e.to_string())?;
    Ok(())
}

/// One link refresh in flight. Any later user command cancels a Play or
/// Retry refresh; a Prefetch is validated against the queue on completion.
struct LinkRefresh {
    kind: RefreshKind,
    stale: QueueEntryId,
    expected_revision: u64,
    epoch: u64,
    cancel: Cancellation,
    result: mpsc::Receiver<Result<crate::providers::OnlineSource, String>>,
}

fn set_refreshing_link(bridge: &Bridge, active: bool) {
    bridge.latest.lock().unwrap().refreshing_link = active;
}

fn spawn_link_refresh(
    bridge: &Bridge,
    kind: RefreshKind,
    video_id: String,
    stale: QueueEntryId,
    expected_revision: u64,
    epoch: u64,
) -> Result<LinkRefresh, &'static str> {
    let cancel = Cancellation::default();
    let worker_cancel = cancel.clone();
    let slot = bridge.network_slots[crate::source_discovery::Provider::YtDlp as usize].clone();
    let (result_tx, result) = mpsc::sync_channel(1);
    thread::Builder::new()
        .name("liteplayer-link-refresh".into())
        .spawn(move || {
            let _ = result_tx.send(crate::source_discovery::refresh_youtube_link(
                &video_id, &slot, &worker_cancel));
        })
        .map_err(|_| "Could not start refreshing the YouTube link.")?;
    if kind != RefreshKind::Prefetch {
        set_refreshing_link(bridge, true);
    }
    Ok(LinkRefresh { kind, stale, expected_revision, epoch, cancel, result })
}

/// Metadata-only read projection. Position ticks share the immutable rows.
fn project_queue(
    p: &mut Projection,
    s: SessionSnapshot,
    rows: &BTreeMap<QueueEntryId, QueueRow>,
    rows_changed: bool,
) {
    if (rows_changed || p.session.queue_revision != s.queue_revision)
        && !p.queue.iter().eq(s.order.iter().filter_map(|id| rows.get(id)))
    {
        p.queue = Arc::new(s.order.iter().filter_map(|id| rows.get(id).cloned()).collect());
    }
    p.current = s.accepted.as_ref().and_then(|a| rows.get(&a.entry.id)).cloned();
    p.session = s;
}
struct Authorize {
    epoch: u64,
    items: Vec<ItemSummary>,
    revision: LibraryRevision,
    action: LibraryAction,
    cancel: Cancellation,
}
/// UX-Q02: translate a drop that landed relative to a *live queue occurrence*
/// into an insertion index of the authoritative order. Identity-addressed:
/// `None` means an empty waiting queue (head), a removed target is rejected
/// instead of guessing the closest position.
pub(crate) fn drop_insert_index(
    order: &[QueueEntryId],
    target: Option<QueueEntryId>,
    after: bool,
) -> Result<usize, &'static str> {
    match target {
        None => Ok(0),
        Some(id) => order
            .iter()
            .position(|x| *x == id)
            .map(|pos| (pos + usize::from(after)).min(order.len()))
            .ok_or("Drop target left the queue; try again"),
    }
}
/// UX-Q02: move a waiting occurrence directly before `before` (or to the
/// end). Everything keeps identity and order except the moved occurrence;
/// moving an unknown occurrence or onto a gone anchor is rejected (`None`),
/// a move onto its own position yields the unchanged order (a no-op).
pub(crate) fn move_before(
    order: &[QueueEntryId],
    occurrence: QueueEntryId,
    before: Option<QueueEntryId>,
) -> Option<Vec<QueueEntryId>> {
    if !order.contains(&occurrence)
        || before.is_some_and(|b| !order.contains(&b))
    {
        return None;
    }
    // Dropping onto the dragged row itself (anchor == occurrence) is a
    // positional no-op returned as the unchanged order, never a revision bump.
    if before == Some(occurrence) {
        return Some(order.to_vec());
    }
    let mut ids: Vec<_> = order.to_vec();
    ids.retain(|id| *id != occurrence);
    match before {
        None => ids.push(occurrence),
        Some(anchor) => {
            let index = ids.iter().position(|id| *id == anchor).expect("validated above");
            ids.insert(index, occurrence);
        }
    }
    Some(ids)
}
struct Authorized {
    request: Authorize,
    sources: Result<Vec<AuthorizedLibrarySource>, String>,
}
struct QueueChange {
    receipt: CommandReceipt,
    rows: BTreeMap<QueueEntryId, QueueRow>,
    sources: BTreeMap<QueueEntryId, SessionSource>,
    play: Option<QueueEntryId>,
    play_next_count: usize,
    epoch: u64,
}
/// "1 track", "2 tracks".
pub(crate) fn count_label(n: usize, one: &str, many: &str) -> String {
    if n == 1 { format!("1 {one}") } else { format!("{n} {many}") }
}
/// Library details read "<artist> · <n> tracks". Untagged items have an empty
/// artist (" · 1 tracks"): drop the dangling separator and fix the singular.
fn tidy_count_detail(detail: &str) -> String {
    let detail = detail.trim().trim_start_matches('·').trim_start();
    if let Some(head) = detail.strip_suffix("1 tracks")
        && (head.is_empty() || head.ends_with("· "))
    {
        return format!("{head}1 track");
    }
    detail.to_string()
}
/// Library selections (Play Now, Play Next, Add, drop-insert, multi-select)
/// queue behind an in-flight queue insert instead of being rejected.
fn waits_for_queue(command: &Command) -> bool {
    matches!(command, Command::Select { .. } | Command::QueueSelection { .. })
}
fn check_queue_space(existing: usize, added: usize) -> Result<(), String> {
    if added == 0 {
        return Err("Select a track first".into());
    }
    if added > MAX_QUEUE.saturating_sub(existing) {
        return Err(format!("Selection does not fit the queue (capacity {MAX_QUEUE}); nothing added"));
    }
    Ok(())
}
fn error(bridge: &Bridge, message: impl Into<String>) {
    let mut p = bridge.latest.lock().unwrap();
    p.error = message.into();
    p.error_transient = false;
}
/// A command-scoped message: the next successful command clears it.
fn notice(bridge: &Bridge, message: impl Into<String>) {
    let mut p = bridge.latest.lock().unwrap();
    p.error = message.into();
    p.error_transient = true;
}
/// Remove a persistent message once its condition is gone, unless another
/// message has replaced it meanwhile.
fn clear_error(bridge: &Bridge, message: &str) {
    let mut p = bridge.latest.lock().unwrap();
    if p.error == message {
        p.error.clear();
    }
}
fn command_succeeded(bridge: &Bridge) {
    let mut p = bridge.latest.lock().unwrap();
    if p.error_transient {
        p.error.clear();
        p.error_transient = false;
    }
}
/// These are exactly the facts read by retention, including Undo expiry at EOF
/// without a queue revision change. Map replacement also invalidates this gate.
fn retention_changed(previous: &SessionSnapshot, next: &SessionSnapshot) -> bool {
    previous.queue_revision != next.queue_revision
        || previous.undo_retained != next.undo_retained
        || previous.accepted.as_ref().map(|a| a.entry.id)
            != next.accepted.as_ref().map(|a| a.entry.id)
}
fn retain_queue_maps<R, S>(
    snapshot: &SessionSnapshot,
    rows: &mut BTreeMap<QueueEntryId, R>,
    sources: &mut BTreeMap<QueueEntryId, S>,
) {
    let retained: HashSet<_> = snapshot.order.iter().chain(&snapshot.undo_retained).copied().collect();
    let current = snapshot.accepted.as_ref().map(|a| a.entry.id);
    rows.retain(|id, _| retained.contains(id) || current == Some(*id));
    sources.retain(|id, _| retained.contains(id));
}
struct OwnerExit(Bridge);
impl Drop for OwnerExit {
    fn drop(&mut self) {
        if !self.0.stop.load(Ordering::Acquire) {
            let mut p = self.0.latest.lock().unwrap();
            p.ready = false;
            p.session.unknown = Some(UnknownReason::OwnerFailed);
            if p.error.is_empty() {
                p.error = "Application owner exited unexpectedly".into();
            }
        }
    }
}
type QueueRows = BTreeMap<QueueEntryId, QueueRow>;
type QueueSources = BTreeMap<QueueEntryId, SessionSource>;

fn remote_queue_entry(
    id: QueueEntryId,
    source: crate::providers::OnlineSource,
) -> Result<SessionSource, String> {
    let digest = source.identity;
    let invalid = |e| format!("Invalid online identity: {e:?}");
    let entry = QueueEntry::remote(
        id,
        CanonicalId::new(digest[..16].try_into().unwrap()).map_err(invalid)?,
        SelectedSourceId::new(digest).map_err(invalid)?,
        RepresentationId::new(digest).map_err(invalid)?,
        1,
    ).map_err(invalid)?;
    ResolvedRemoteSource::new(entry, source.request).map(SessionSource::Remote)
        .map_err(|e| format!("Invalid online audio request: {e:?}"))
}

fn restore_queue(
    database: &std::path::Path,
    handle: &SessionHandle,
    slots: &[liteplayer_http::NetworkSlot; crate::source_discovery::Provider::COUNT],
    cancel: &Cancellation,
) -> Result<(QueueRows, QueueSources, usize), String> {
    let tracks = saved_queue::load(database, MAX_QUEUE).map_err(|e| e.to_string())?;
    if tracks.is_empty() {
        return Ok((BTreeMap::new(), BTreeMap::new(), 0));
    }
    let mut reader = LibraryReader::open(database).map_err(|e| format!("{e:?}"))?;
    let revision = reader.revision().map_err(|e| format!("{e:?}"))?;
    let mut ordered = Vec::with_capacity(tracks.len());
    let mut rows = BTreeMap::new();
    let mut sources = BTreeMap::new();
    let mut missing = 0;
    for (index, track) in tracks.into_iter().enumerate() {
        cancel.check().map_err(|e| format!("{e:?}"))?;
        let occurrence =
            QueueEntryId::new(((index + 1) as u128).to_be_bytes()).map_err(|e| format!("{e:?}"))?;
        let track = match track {
            saved_queue::SavedSource::Local(track) => track,
            saved_queue::SavedSource::Remote { provider, url, title, artist, album, duration_ms } => {
                let Some(source) = crate::source_discovery::Provider::from_key(&provider)
                    .and_then(|provider| crate::providers::restore_online_source(&url, slots[provider as usize].clone()))
                else {
                    missing += 1;
                    continue;
                };
                let source = remote_queue_entry(occurrence, source)?;
                let item = ItemSummary { id: ItemId(0), title, artist, album, duration_ms, available: true, artwork: false };
                rows.insert(occurrence, QueueRow { occurrence, item });
                sources.insert(occurrence, source.clone());
                ordered.push(source);
                continue;
            }
        };
        let id = liteplayer_library::ItemId(track.item);
        let source = match reader.authorize(id, revision, cancel) {
            Ok(source) if source.candidate().canonical == track.canonical => source,
            Ok(_)
            | Err(
                liteplayer_library::Error::Unavailable | liteplayer_library::Error::SourceChanged,
            ) => {
                missing += 1;
                continue;
            }
            Err(liteplayer_library::Error::Io(e))
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::NotFound | std::io::ErrorKind::PermissionDenied
                ) =>
            {
                missing += 1;
                continue;
            }
            Err(e) => return Err(format!("{e:?}")),
        };
        let item = reader.detail(id).map_err(|e| format!("{e:?}"))?.summary;
        let (entry, file) = source
            .queue_source(occurrence)
            .map_err(|e| format!("{e:?}"))?;
        let source = SessionSource::BoundLocal(
            ResolvedLocalSource::new(entry, file).map_err(|e| format!("{e:?}"))?,
        );
        rows.insert(occurrence, QueueRow { occurrence, item });
        sources.insert(occurrence, source.clone());
        ordered.push(source);
    }
    cancel.check().map_err(|e| format!("{e:?}"))?;
    if reader.revision().map_err(|e| format!("{e:?}"))? != revision {
        return Err(
            "Library changed while restoring the queue. Reopen LitePlayer to retry.".into(),
        );
    }
    if !ordered.is_empty() {
        let receipt = handle
            .replace_sources(handle.snapshot().queue_revision, ordered)
            .map_err(|e| messages::logged("restore", e, messages::submit(e)))?;
        loop {
            match receipt.wait_timeout(Duration::from_millis(100)).outcome {
                Some(CommandOutcome::Completed) => break,
                Some(outcome) => {
                    return Err(messages::logged("restore", outcome, "Could not restore the saved queue."));
                }
                None if cancel.cancelled() => break,
                None => {}
            }
        }
    }
    Ok((rows, sources, missing))
}

/// Debounce for incremental queue saves: bursts of edits write once.
const QUEUE_SAVE_DELAY: Duration = Duration::from_millis(750);

fn save_queue(
    database: &std::path::Path,
    order: &[QueueEntryId],
    rows: &QueueRows,
    sources: &QueueSources,
    slots: &[liteplayer_http::NetworkSlot; crate::source_discovery::Provider::COUNT],
) -> std::io::Result<()> {
    let tracks = order
        .iter()
        .filter_map(|id| {
            let row = rows.get(id)?;
            match sources.get(id)? {
                SessionSource::BoundLocal(source) => (row.item.id.0 > 0).then_some(
                    saved_queue::SavedSource::Local(saved_queue::SavedTrack {
                        item: row.item.id.0,
                        canonical: source.entry().canonical.bytes(),
                    }),
                ),
                SessionSource::Remote(source) => {
                    let (url, slot) = source.bookmark()?;
                    let provider = crate::source_discovery::Provider::ALL.into_iter()
                        .find(|provider| slot.same(&slots[*provider as usize]))
                        .filter(|provider| *provider != crate::source_discovery::Provider::YtDlp)?;
                    Some(saved_queue::SavedSource::Remote {
                        provider: provider.key().into(),
                        url: url.into(),
                        title: row.item.title.chars().take(500).collect(),
                        artist: row.item.artist.chars().take(500).collect(),
                        album: row.item.album.chars().take(500).collect(),
                        duration_ms: row.item.duration_ms.max(0),
                    })
                }
                SessionSource::Local(_) => None,
            }
        })
        .collect::<Vec<_>>();
    saved_queue::store(database, &tracks)
}

impl Application {
    /// Construction is nonblocking; native initialization happens on the adapter worker.
    pub fn start(database: PathBuf) -> std::io::Result<Self> {
        Self::start_inner(database, false)
    }

    /// The executable holds the profile lock across startup and retirement.
    pub fn start_with_saved_queue(database: PathBuf) -> std::io::Result<Self> {
        Self::start_inner(database, true)
    }

    fn start_inner(database: PathBuf, persist_queue: bool) -> std::io::Result<Self> {
        let (tx, rx) = mpsc::sync_channel(32);
        let bridge = Bridge {
            tx,
            navigation: Arc::new(Mutex::new(NavigationRequest::default())),
            stop: Arc::new(AtomicBool::new(false)),
            network_slots: Default::default(),
            startup_cancel: Cancellation::default(),
            latest: Arc::new(Mutex::new(Projection::default())),
            started: Instant::now(),
            authority: Arc::new(Mutex::new(None)),
            album: Arc::new(Mutex::new(None)),
            playlist_edits: Arc::default(),
            listening_edits: Arc::default(),
            radio_request: Arc::default(),
        };
        bridge
            .search(String::new(), false)
            .expect("initial generation");
        let b = bridge.clone();
        let worker = thread::Builder::new()
            .name("liteplayer-app".into())
            .spawn(move || {
                let _owner_exit = OwnerExit(b.clone());
                let mut host = match SessionHost::new() {
                    Ok(h) => h,
                    Err(e) => {
                        error(&b, messages::logged("audio owner", e, messages::runtime(e)));
                        return Ok(());
                    }
                };
                let handle = host.handle();
                *b.authority.lock().unwrap() = Some(handle.clone());
                let (auth_tx, auth_rx) = mpsc::sync_channel::<Authorize>(1);
                let (result_tx, result_rx) = mpsc::sync_channel::<Authorized>(1);
                let library_bridge = b.clone();
                let library_db = database.clone();
                let library = thread::Builder::new()
                    .name("liteplayer-app-library".into())
                    .spawn(move || library_worker(library_db, library_bridge, auth_rx, result_tx));
                let library = match library {
                    Ok(w) => w,
                    Err(e) => {
                        error(&b, e.to_string());
                        let _ = host.shutdown();
                        return Ok(());
                    }
                };
                let (mut rows, mut sources) = if persist_queue {
                    match restore_queue(&database, &handle, &b.network_slots, &b.startup_cancel) {
                        Ok((rows, sources, skipped)) => {
                            if skipped > 0 {
                                notice(&b, format!("{skipped} saved tracks are unavailable. Check your music folders."));
                            }
                            (rows, sources)
                        }
                        Err(e) => {
                            if !b.startup_cancel.cancelled() {
                                error(&b, format!("Cannot restore queue: {e}"));
                            }
                            (BTreeMap::new(), BTreeMap::new())
                        }
                    }
                } else {
                    (BTreeMap::new(), BTreeMap::new())
                };
                let mut preferences = persist_queue.then(|| crate::preferences::Preferences::open(&database, ".playback.json"));
                let mut radio = false;
                match &preferences {
                    Some(Ok(prefs)) => {
                        radio = prefs.get("radio").as_bool().unwrap_or_default();
                        let mode = match prefs.get("repeat").as_str() {
                            Some("one") => RepeatMode::One,
                            Some("all") => RepeatMode::All,
                            _ => RepeatMode::Off,
                        };
                        if mode != RepeatMode::Off {
                            let _ = handle.submit(SessionCommand::SetRepeat(mode));
                        }
                    }
                    Some(Err(e)) => error(&b, format!("Cannot read playback settings: {e}")),
                    None => {}
                }
                let mut listened_generation = None;
                let mut radio_generation = None;
                let initial = handle.snapshot();
                let restored_revision = initial.queue_revision;
                // Queue persistence follows every committed change, so a crash,
                // SIGKILL or a lost audio server keeps the last saved queue.
                let mut saved_revision = restored_revision;
                let mut dirty_since: Option<Instant> = None;
                // The shown save error; a later successful save removes it.
                let mut save_failure: Option<String> = None;
                let mut occurrence = initial.order.iter().map(|id| u128::from_be_bytes(id.bytes())).max().unwrap_or(0);
                {
                    let mut p = b.latest.lock().unwrap();
                    project_queue(&mut p, initial, &rows, true);
                    p.radio = radio;
                    p.ready = true;
                }
                let mut epoch = 0u64;
                let mut cancel = Cancellation::default();
                let mut queue_insert_pending = false;
                // Epoch of the Append/Play Next authorization in flight. Later
                // non-library commands no longer revoke it (see below).
                let mut insert_epoch = 0u64;
                // Library selections that arrived while an earlier queue insert
                // was authorizing or awaiting its receipt. They run in arrival
                // order once the queue is idle instead of being rejected.
                let mut deferred = VecDeque::<Command>::new();
                let mut change: Option<QueueChange> = None;
                // Stage 1: stable YouTube IDs of queued occurrences, apart
                // from their temporary stream URLs; pruned with `sources`.
                let mut youtube_links = BTreeMap::<QueueEntryId, crate::providers::YouTubeLink>::new();
                let mut link_refresh: Option<LinkRefresh> = None;
                // Stage 2: occurrences already prefetched or produced by a
                // retry (one retry each), the last opening occurrence and the
                // native generation whose failure was already handled.
                let mut prefetched = std::collections::BTreeSet::<QueueEntryId>::new();
                let mut retried = std::collections::BTreeSet::<QueueEntryId>::new();
                let mut opening: Option<(QueueEntryId, u64)> = None;
                let mut handled_failure: Option<u64> = None;
                let mut receipts = Vec::<CommandReceipt>::new();
                let mut play_measurement = None;
                // UX-Q01 Play Next bookkeeping: consecutive presses only; reset
                // whenever the pending/accepted occurrence changes or the queue is
                // touched by any other action.
                let mut play_next_streak = 0usize;
                let mut last_play_next_reference = None;
                while !b.stop.load(Ordering::Acquire) {
                    // Commands precede async completions: Stop/Next revoke late lookup/Play.
                    for _ in 0..32 {
                        let queue_busy = queue_insert_pending || change.is_some();
                        let next_deferred = if queue_busy { None } else { deferred.pop_front() };
                        let (command, from_deferred) = match next_deferred {
                            Some(command) => (command, true),
                            None => {
                                let Ok(command) = rx.try_recv() else { break };
                                (command, false)
                            }
                        };
                        let command = match command {
                            Command::SetRadio(enabled) => {
                                let saved = match &mut preferences {
                                    Some(Ok(prefs)) => prefs.set([("radio", enabled.into())]).map_err(|e| e.to_string()),
                                    Some(Err(e)) => Err(e.to_string()),
                                    None => Ok(()),
                                };
                                if let Err(e) = saved {
                                    error(&b, format!("Cannot save Radio preference: {e}"));
                                    continue;
                                }
                                radio = enabled;
                                b.latest.lock().unwrap().radio = enabled;
                                continue;
                            }
                            Command::RadioReady { generation, revision, item } => {
                                let current = handle.snapshot();
                                if !radio || current.repeat != RepeatMode::Off
                                    || current.transport != PlaybackState::Ended
                                    || current.native_generation != Some(generation)
                                    || current.pending.is_some() || current.next_occurrence.is_some()
                                    || change.is_some() || current.order.len() >= MAX_QUEUE
                                {
                                    continue;
                                }
                                Command::Select { item, revision, action: LibraryAction::PlayNow }
                            }
                            command => command,
                        };
                        if receipts.len() >= INGRESS_CAPACITY {
                            error(&b, "Native command backpressure; try again");
                            continue;
                        }
                        if let Command::AlbumReady { request, .. } = &command {
                            if request.epoch != epoch || request.cancel.cancelled() { continue; }
                        }
                        let queue_insert = matches!(
                            &command,
                            Command::QueueSelection { .. } | Command::Select {
                                action: LibraryAction::Append | LibraryAction::PlayNext, ..
                            }
                        );
                        if waits_for_queue(&command)
                            && !from_deferred
                            && (queue_insert_pending || change.is_some() || !deferred.is_empty())
                        {
                            if deferred.len() >= INGRESS_CAPACITY {
                                error(&b, "Native command backpressure; try again");
                            } else {
                                deferred.push_back(command);
                            }
                            continue;
                        }
                        if matches!(command, Command::Stop | Command::Next | Command::Previous) {
                            // Stop/Next/Previous keep revoking a Play Now that has not run yet.
                            deferred.retain(|c| !matches!(c, Command::Select { action: LibraryAction::PlayNow, .. }));
                        }
                        // An Append/Play Next authorization in flight is not
                        // revoked by unrelated commands (Pause, Seek, Remove…):
                        // that used to drop the insert silently.
                        if !queue_insert_pending {
                            cancel.cancel();
                            cancel = Cancellation::default();
                        }
                        let Some(next_epoch) = epoch.checked_add(1) else {
                            error(&b, "Intent counter exhausted");
                            b.shutdown();
                            break;
                        };
                        epoch = next_epoch;
                        if link_refresh.as_ref().is_some_and(|r| r.kind != RefreshKind::Prefetch)
                            && let Some(refresh) = link_refresh.take()
                        {
                            refresh.cancel.cancel();
                            set_refreshing_link(&b, false);
                        }
                        b.note(&format!(
                            "received epoch={epoch} kind={}",
                            match &command {
                                Command::Select {
                                    action: LibraryAction::Append,
                                    ..
                                } => "append",
                                Command::Select {
                                    action: LibraryAction::PlayNext,
                                    ..
                                } => "play-next",
                                Command::Select {
                                    action: LibraryAction::DropAt { .. },
                                    ..
                                } => "drop-insert",
                                Command::Select { .. } => "play-now",
                                Command::QueueSelection { play_next: true, .. } => "play-next-selection",
                                Command::QueueSelection { play_next: false, .. } => "append-selection",
                                Command::DragQueue { .. } => "drag-reorder",
                                Command::PlayQueued { .. } => "play-queued",
                                Command::PlayOnline { .. } => "play-online",
                                Command::QueuePlaylist { .. } => "queue-playlist",
                                Command::Next => "next",
                                Command::SetRepeat(_) => "repeat",
                                Command::SetRadio(_) | Command::RadioReady { .. } => unreachable!("handled before queue commands"),
                                Command::Shuffle { .. } => "shuffle",
                                Command::Previous => "previous",
                                Command::Pause => "pause",
                                Command::Resume => "resume",
                                Command::Stop => "stop",
                                Command::Seek(_) => "seek",
                                Command::Undo { .. } => "undo",
                                Command::Remove { .. } => "remove",
                                Command::ResolvedQueue { .. } => "resolved-queue",
                                Command::Album { .. } => "album",
                                Command::AlbumReady { .. } => "album-ready",
                            }
                        ));
                        play_measurement = None;
                        let snapshot = handle.snapshot();
                        let command = match command {
                            Command::Album { album, revision, play } => {
                                if change.is_some() { error(&b,"Queue transaction pending; try again"); continue; }
                                *b.album.lock().unwrap()=Some(AlbumRequest { album,revision,play,queue_revision:snapshot.queue_revision,epoch,cancel:cancel.clone() });
                                continue;
                            }
                            Command::AlbumReady { request, items, authorized } => {
                                if change.is_some() { error(&b,"Queue transaction pending; try again"); continue; }
                                let result=(|| -> Result<QueueChange,String> {
                                    check_queue_revision(request.queue_revision,snapshot.queue_revision)?;
                                    if items.is_empty() {
                                        return Err("This album has no tracks to queue".into());
                                    }
                                    if items.len() != authorized.len() || snapshot.order.len() + items.len() > MAX_QUEUE {
                                        return Err(format!("Album does not fit the queue (capacity {MAX_QUEUE}); nothing added"));
                                    }
                                    let mut ordered=Vec::new();
                                    let mut new_rows=rows.clone(); let mut new_sources=sources.clone();
                                    for id in &snapshot.order { ordered.push(sources.get(id).ok_or("Missing bound source")?.clone()); }
                                    let index=if request.play { play_next_insert_index(ordered.len(), snapshot.accepted.as_ref().and_then(|a| snapshot.order.iter().position(|id|*id==a.entry.id)),0) } else { ordered.len() };
                                    let mut added=Vec::new(); let mut origins=Vec::new(); let mut first=None;
                                    for (item,auth) in items.into_iter().zip(authorized) {
                                        occurrence=occurrence.checked_add(1).ok_or("Occurrence exhausted")?;
                                        let id=QueueEntryId::new(occurrence.to_be_bytes()).map_err(|e|format!("{e:?}"))?;
                                        let (entry,file)=auth.queue_source(id).map_err(|e|format!("{e:?}"))?;
                                        let source=SessionSource::BoundLocal(ResolvedLocalSource::new(entry,file).map_err(|e|format!("{e:?}"))?);
                                        first.get_or_insert(id); new_rows.insert(id,QueueRow { occurrence:id,item }); new_sources.insert(id,source.clone()); added.push(source);
                                        origins.push(OccurrenceOrigin { occurrence:id,origin:InsertionOrigin::Album { album_id:request.album.0,library_revision:request.revision.0 } });
                                    }
                                    ordered.splice(index..index,added);
                                    let receipt=if request.play { handle.replace_sources_with_origins(snapshot.queue_revision,ordered,origins) } else { handle.insert_sources_with_origins(snapshot.queue_revision,ordered,origins) }.map_err(|e|format!("Album rejected: {e:?}"))?;
                                    Ok(QueueChange { receipt,rows:new_rows,sources:new_sources,play:if request.play { first } else { None },play_next_count:0,epoch })
                                })();
                                match result { Ok(c)=>{ change=Some(c); play_next_streak=0; error(&b,String::new()); },Err(e)=>error(&b,e) }
                                continue;
                            }
                            request @ (Command::PlayOnline { .. } | Command::QueuePlaylist { .. }) => {
                                let (expected_revision, inputs, action) = match request {
                                    Command::PlayOnline { source, item, action } => (
                                        snapshot.queue_revision, vec![(item, PlaylistQueueSource::Online(source))], action,
                                    ),
                                    Command::QueuePlaylist { expected_revision, sources, action } => (expected_revision, sources, action),
                                    _ => unreachable!(),
                                };
                                let result = (|| -> Result<QueueChange, String> {
                                    if change.is_some() {
                                        return Err("Queue transaction pending; try again".into());
                                    }
                                    check_queue_revision(expected_revision, snapshot.queue_revision)?;
                                    if inputs.is_empty() || inputs.len() > MAX_QUEUE - snapshot.order.len() {
                                        return Err(format!("Playlist selection does not fit the queue (capacity {MAX_QUEUE})."));
                                    }
                                    let mut ordered = snapshot.order.iter().map(|id| {
                                        sources.get(id).cloned().ok_or("Missing bound source")
                                    }).collect::<Result<Vec<_>, _>>()?;
                                    let current = play_next_reference(&snapshot)
                                        .and_then(|id| snapshot.order.iter().position(|entry| *entry == id));
                                    let (position, origin, play_next_count) = match action {
                                        LibraryAction::Append => (ordered.len(), InsertionOrigin::Append, 0),
                                        LibraryAction::PlayNext => (
                                            play_next_insert_index(ordered.len(), current, play_next_streak),
                                            InsertionOrigin::PlayNext, inputs.len(),
                                        ),
                                        LibraryAction::PlayNow => (
                                            play_next_insert_index(ordered.len(), current, 0),
                                            InsertionOrigin::PlayNow, 0,
                                        ),
                                        LibraryAction::DropAt { .. } => return Err("Unsupported playlist queue action.".into()),
                                    };
                                    let mut new_rows = rows.clone();
                                    let mut new_sources = sources.clone();
                                    let mut added = Vec::with_capacity(inputs.len());
                                    let mut origins = Vec::with_capacity(inputs.len());
                                    for (item, source) in inputs {
                                        occurrence = occurrence.checked_add(1).ok_or("Occurrence exhausted")?;
                                        let id = QueueEntryId::new(occurrence.to_be_bytes()).map_err(|e| format!("{e:?}"))?;
                                        let source = match source {
                                            PlaylistQueueSource::Local(authorized) => {
                                                let (entry, file) = authorized.queue_source(id).map_err(|e| format!("{e:?}"))?;
                                                SessionSource::BoundLocal(ResolvedLocalSource::new(entry, file).map_err(|e| format!("{e:?}"))?)
                                            }
                                            PlaylistQueueSource::Online(source) => {
                                                if !source.request.permitted() {
                                                    return Err("Online audio was disabled before the queue changed.".into());
                                                }
                                                if let Some(link) = source.youtube.clone() {
                                                    // A rejected insert leaves an unused
                                                    // ID here; it is pruned on commit.
                                                    youtube_links.insert(id, link);
                                                }
                                                remote_queue_entry(id, source)?
                                            }
                                        };
                                        added.push(source.clone());
                                        origins.push(OccurrenceOrigin { occurrence: id, origin });
                                        new_rows.insert(id, QueueRow { occurrence: id, item });
                                        new_sources.insert(id, source);
                                    }
                                    let play = (action == LibraryAction::PlayNow).then_some(origins[0].occurrence);
                                    ordered.splice(position..position, added);
                                    let receipt = handle.insert_sources_with_origins(snapshot.queue_revision, ordered, origins)
                                        .map_err(|e| messages::logged("playlist queue", e, messages::submit(e)))?;
                                    Ok(QueueChange { receipt, rows: new_rows, sources: new_sources,
                                        play, play_next_count, epoch })
                                })();
                                match result {
                                    Ok(request) => {
                                        if action == LibraryAction::PlayNext {
                                            play_next_streak += request.play_next_count;
                                        } else {
                                            play_next_streak = 0;
                                        }
                                        change = Some(request);
                                        error(&b, String::new());
                                    }
                                    Err(message) => error(&b, message),
                                }
                                continue;
                            }
                            Command::ResolvedQueue {
                                expected_revision,
                                sources: resolved,
                                rows: metadata,
                                origins,
                                play,
                            } => {
                                if change.is_some() {
                                    error(&b, "Queue transaction pending; try again");
                                    continue;
                                }
                                play_next_streak = 0;
                                let source_map: BTreeMap<_, _> = resolved
                                    .iter()
                                    .map(|s| {
                                        let id = match s {
                                            SessionSource::Local(e) => e.id,
                                            SessionSource::BoundLocal(s) => s.entry().id,
                                            SessionSource::Remote(s) => s.entry().id,
                                        };
                                        (id, s.clone())
                                    })
                                    .collect();
                                let row_map: BTreeMap<_, _> =
                                    metadata.into_iter().map(|r| (r.occurrence, r)).collect();
                                if source_map.len() != resolved.len()
                                    || row_map.len() != resolved.len()
                                    || row_map.keys().ne(source_map.keys())
                                    || play.is_some_and(|id| !source_map.contains_key(&id))
                                {
                                    error(&b, "Resolved queue metadata/occurrence mismatch");
                                    continue;
                                }
                                match handle.replace_sources_with_origins(expected_revision, resolved, origins) {
                                    Ok(receipt) => {
                                        change = Some(QueueChange {
                                            receipt,
                                            rows: row_map,
                                            sources: source_map,
                                            play,
                                            play_next_count: 0,
                                            epoch,
                                        })
                                    }
                                    Err(e) => notice(&b, messages::logged("Resolved queue rejected", e, messages::submit(e))),
                                }
                                continue;
                            }
                            selection @ (Command::Select { .. } | Command::QueueSelection { .. }) => {
                                let (items, revision, action) = match selection {
                                    Command::Select { item, revision, action } => {
                                        (vec![item], revision, action)
                                    }
                                    Command::QueueSelection { items, revision, play_next } => (
                                        items,
                                        revision,
                                        if play_next { LibraryAction::PlayNext } else { LibraryAction::Append },
                                    ),
                                    _ => unreachable!(),
                                };
                                // UX-Q01: playing a track already in the queue
                                // never duplicates or reorders *anything else*;
                                // UX-Q01.1: the played occurrence joins the
                                // head of the pending queue so the tracks the
                                // user already queued (B, C →) stay next.
                                if action == LibraryAction::PlayNow
                                    && let Some(occurrence) =
                                        play_now_in_queue(&snapshot.order, &rows, &items[0])
                                {
                                    if snapshot
                                        .accepted
                                        .as_ref()
                                        .is_some_and(|a| a.entry.id == occurrence)
                                    {
                                        // Restarting the accepted occurrence:
                                        // no queue mutation at all.
                                        b.note("restarting the accepted occurrence");
                                        match handle.submit(SessionCommand::PlayOccurrence {
                                            expected_revision: snapshot.queue_revision,
                                            occurrence,
                                        }) {
                                            Ok(r) => receipts.push(r),
                                            Err(e) => notice(&b, messages::logged("Play rejected", e, messages::submit(e))),
                                        }
                                        continue;
                                    }
                                    if change.is_some() {
                                        error(&b, "Queue transaction pending; try again");
                                        continue;
                                    }
                                    play_next_streak = 0;
                                    // Explicit, visible single-occurrence move:
                                    // [A, B, X, C] → [A, X, B, C]. Everything
                                    // keeps identity; the waiting order of the
                                    // rest is untouched and displayed as-is.
                                    let new_order = match play_now_reorder(
                                        &snapshot.order,
                                        snapshot.accepted.as_ref().map(|a| a.entry.id),
                                        occurrence,
                                    ) {
                                        Some(order) => order,
                                        None => {
                                            error(&b, "Queue projection changed; try again");
                                            continue;
                                        }
                                    };
                                    let mut order_sources = Vec::with_capacity(new_order.len());
                                    let mut missing = false;
                                    for id in &new_order {
                                        match sources.get(id) {
                                            Some(source) => order_sources.push(source.clone()),
                                            None => {
                                                missing = true;
                                                break;
                                            }
                                        }
                                    }
                                    if missing {
                                        error(&b, "Missing bound source");
                                        continue;
                                    }
                                    match handle.replace_sources(
                                        snapshot.queue_revision,
                                        order_sources,
                                    ) {
                                        Ok(receipt) => {
                                            change = Some(QueueChange {
                                                receipt,
                                                rows: rows.clone(),
                                                sources: sources.clone(),
                                                play: Some(occurrence),
                                                play_next_count: 0,
                                                epoch,
                                            })
                                        }
                                        Err(e) => {
                                            notice(&b, messages::logged("Play now rejected", e, messages::submit(e)))
                                        }
                                    }
                                    continue;
                                }
                                if change.is_some() {
                                    error(&b, "Queue transaction pending; try again");
                                    continue;
                                }
                                if let Err(e) = check_queue_space(snapshot.order.len(), items.len()) {
                                    error(&b, e);
                                    continue;
                                }
                                // Only a consecutive Play Next insert keeps the
                                // streak; any other queue-affecting action resets it.
                                if action != LibraryAction::PlayNext {
                                    play_next_streak = 0;
                                }
                                let request = Authorize {
                                    epoch,
                                    items,
                                    revision,
                                    action,
                                    cancel: cancel.clone(),
                                };
                                if auth_tx.try_send(request).is_err() {
                                    error(&b, "Library authorization busy; try again");
                                } else {
                                    queue_insert_pending = queue_insert;
                                    insert_epoch = epoch;
                                }
                                continue;
                            }
                            Command::SetRadio(_) | Command::RadioReady { .. } => unreachable!("handled before queue commands"),
                            Command::SetRepeat(mode) => SessionCommand::SetRepeat(mode),
                            Command::Shuffle { expected_revision } => {
                                if change.is_some() || expected_revision != snapshot.queue_revision {
                                    error(&b, "Queue changed. Try shuffling again.");
                                    continue;
                                }
                                let mut order = snapshot.order.clone();
                                let start = play_next_reference(&snapshot)
                                    .and_then(|id| order.iter().position(|entry| *entry == id))
                                    .map_or(0, |position| position + 1);
                                if order.len().saturating_sub(start) < 2 {
                                    error(&b, "Add at least two waiting tracks to shuffle.");
                                    continue;
                                }
                                fastrand::shuffle(&mut order[start..]);
                                if order == snapshot.order {
                                    order.swap(start, start + 1);
                                }
                                play_next_streak = 0;
                                SessionCommand::Reorder { expected_revision, order }
                            }
                            Command::DragQueue { expected_revision, occurrence, before } => {
                                // UX-Q02 Queue → Queue = Move via the queue
                                // authority only: no replace_sources, no PCM
                                // restart, no truncated playback. A manual
                                // reorder is a queue-affecting action that is
                                // not a Play Next press, so it resets the
                                // streak (insert-after-current block).
                                play_next_streak = 0;
                                if change.is_some() {
                                    error(&b, "Queue transaction pending; try again");
                                    continue;
                                }
                                let s = handle.snapshot();
                                if let Err(problem) = check_queue_revision(expected_revision, s.queue_revision) {
                                    error(&b, problem);
                                    continue;
                                }
                                match queue_drag_decision(
                                    &s.order,
                                    s.accepted.as_ref().map(|a| a.entry.id),
                                    occurrence,
                                    before,
                                ) {
                                    Err(problem) => error(&b, problem),
                                    Ok(None) => {
                                        // Drop onto the own position: no-op,
                                        // do not bump the queue revision.
                                        b.note("drag reorder is a positional no-op");
                                    }
                                    Ok(Some(order)) => {
                                        match handle.submit(SessionCommand::Reorder {
                                            expected_revision,
                                            order,
                                        }) {
                                            Ok(r) => receipts.push(r),
                                            Err(e) => {
                                                notice(&b, messages::logged("Reorder rejected", e, messages::submit(e)))
                                            }
                                        }
                                    }
                                }
                                continue;
                            }
                            Command::Seek(ms) => {                                if !snapshot.can_seek {
                                    error(&b, "Seek unavailable for current source");
                                    continue;
                                }
                                match handle.seek(MediaPosition::from_millis(ms)) {
                                    Ok(r) => receipts.push(r),
                                    Err(e) => notice(&b, messages::logged("Seek rejected", e, messages::submit(e))),
                                }
                                continue;
                            }
                            Command::Undo {
                                expected_revision,
                                token,
                            } => {
                                play_next_streak = 0;
                                if change.is_some() {
                                    error(&b, "Queue transaction pending; try again");
                                    continue;
                                }
                                match handle.undo(expected_revision, token) {
                                    Ok(receipt) => receipts.push(receipt),
                                    Err(e) => notice(&b, messages::logged("Undo rejected", e, messages::submit(e))),
                                }
                                continue;
                            }
                            Command::Previous => {
                                // UX-Q01: within the restart threshold the
                                // current track is simply rewound; otherwise
                                // playback history drives it through the
                                // queue authority. Nothing is reordered.
                                if should_restart_for_previous(
                                    snapshot.position,
                                    snapshot.can_seek,
                                    snapshot.transport,
                                ) {
                                    match handle.seek(MediaPosition::from_millis(0)) {
                                        Ok(r) => receipts.push(r),
                                        Err(e) => notice(&b, messages::logged("Seek rejected", e, messages::submit(e))),
                                    }
                                    continue;
                                }
                                SessionCommand::Previous
                            }
                            Command::Next => SessionCommand::Next,
                            Command::Pause => SessionCommand::Pause,
                            Command::Resume => SessionCommand::Resume,
                            Command::Stop => SessionCommand::Stop,
                            Command::PlayQueued { expected_revision, occurrence } => {
                                // The queue authority checks the revision and
                                // the occurrence; no reorder, no streak reset
                                // (the playback transition resets it).
                                if change.is_some() {
                                    error(&b, "Queue transaction pending; try again");
                                    continue;
                                }
                                let decision = link_decision(&snapshot.order, &playing_occurrences(&snapshot),
                                    occurrence, &youtube_links, unix_now());
                                if let LinkDecision::Refresh(video_id) = decision {
                                    if let Err(e) = check_queue_revision(expected_revision, snapshot.queue_revision) {
                                        error(&b, e);
                                        continue;
                                    }
                                    // An explicit play outranks a background prefetch.
                                    if let Some(prefetch) = link_refresh.take() {
                                        prefetch.cancel.cancel();
                                    }
                                    match spawn_link_refresh(&b, RefreshKind::Play, video_id, occurrence,
                                        expected_revision, epoch)
                                    {
                                        Ok(refresh) => {
                                            link_refresh = Some(refresh);
                                            error(&b, String::new());
                                        }
                                        Err(e) => error(&b, e),
                                    }
                                    continue;
                                }
                                SessionCommand::PlayOccurrence { expected_revision, occurrence }
                            }
                            Command::Remove { expected_revision, occurrence } => {
                                play_next_streak = 0;
                                SessionCommand::RemoveOccurrence {
                                    expected_revision,
                                    occurrence,
                                }
                            }
                        };
                        match handle.submit(command) {
                            Ok(r) => receipts.push(r),
                            Err(e) => notice(&b, messages::logged("Command rejected", e, messages::submit(e))),
                        }
                    }
                    if let Ok(authorized) = result_rx.try_recv() {
                        let request = authorized.request;
                        b.note(&format!(
                            "authorization result request={} current={epoch} cancelled={}",
                            request.epoch,
                            request.cancel.cancelled()
                        ));
                        let current_request = !request.cancel.cancelled()
                            && (request.epoch == epoch
                                || (queue_insert_pending && request.epoch == insert_epoch));
                        if current_request {
                            queue_insert_pending = false;
                        }
                        if current_request && change.is_none() {
                            match authorized.sources {
                                Err(e) => error(&b, e),
                                Ok(authorized_sources) => {
                                    error(&b, String::new());
                                    let s = handle.snapshot();
                                    let reference = play_next_reference(&s);
                                    let streak = if reference == last_play_next_reference {
                                        play_next_streak
                                    } else {
                                        0
                                    };
                                    let result = (|| -> Result<QueueChange, String> {
                                        let added_count = request.items.len();
                                        check_queue_space(s.order.len(), added_count)?;
                                        let mut new_rows = BTreeMap::new();
                                        let mut new_sources = BTreeMap::new();
                                        let mut order_sources = Vec::with_capacity(s.order.len() + added_count);
                                        // UX-Q01: every action preserves the
                                        // entire existing queue; only the
                                        // insertion point differs.
                                        for old in &s.order {
                                            new_rows.insert(
                                                *old,
                                                rows.get(old)
                                                    .ok_or("Missing queue projection")?
                                                    .clone(),
                                            );
                                            let source = sources
                                                .get(old)
                                                .ok_or("Missing bound source")?
                                                .clone();
                                            new_sources.insert(*old, source.clone());
                                            order_sources.push(source.clone());
                                        }
                                        let accepted_pos = s.accepted.as_ref().and_then(
                                            |a| s.order.iter().position(|id| id == &a.entry.id),
                                        );
                                        let reference_pos = reference.and_then(
                                            |id| s.order.iter().position(|entry| *entry == id),
                                        );
                                        let index = match request.action {
                                            LibraryAction::PlayNext => play_next_insert_index(
                                                order_sources.len(),
                                                reference_pos,
                                                streak,
                                            ),
                                            // UX-Q01.1 Play Now (new occurrence):
                                            // head of the pending queue, so Next
                                            // continues into the tracks the user
                                            // already queued (B, C → preserved).
                                            LibraryAction::PlayNow => play_next_insert_index(
                                                order_sources.len(),
                                                accepted_pos,
                                                0,
                                            ),
                                            // UX-Q02 drag & drop: identity-addressed
                                            // insertion before/after the drop target
                                            // occurrence; `None` targets an empty
                                            // queue (head). Rejected without guessing
                                            // when the target left the queue.
                                            LibraryAction::DropAt { expected_revision, target, after } => {
                                                check_queue_revision(expected_revision, s.queue_revision)?;
                                                drop_insert_index(&s.order, target, after)
                                                    .map_err(|e| e.to_string())?
                                            }
                                            // Add to Queue still appends at the end.
                                            LibraryAction::Append => order_sources.len(),
                                        };
                                        let origin = match request.action {
                                            LibraryAction::PlayNow => InsertionOrigin::PlayNow,
                                            LibraryAction::PlayNext => InsertionOrigin::PlayNext,
                                            LibraryAction::Append => InsertionOrigin::Append,
                                            LibraryAction::DropAt { .. } => InsertionOrigin::Drop,
                                        };
                                        let mut additions = Vec::with_capacity(added_count);
                                        let mut origins = Vec::with_capacity(added_count);
                                        for (item, auth) in request.items.into_iter().zip(authorized_sources) {
                                            occurrence = occurrence.checked_add(1)
                                                .ok_or("Occurrence counter exhausted")?;
                                            let id = QueueEntryId::new(occurrence.to_be_bytes())
                                                .map_err(|e| format!("{e:?}"))?;
                                            let (entry, file) = auth.queue_source(id)
                                                .map_err(|e| format!("{e:?}"))?;
                                            let source = SessionSource::BoundLocal(
                                                ResolvedLocalSource::new(entry, file)
                                                    .map_err(|e| format!("{e:?}"))?,
                                            );
                                            new_rows.insert(id, QueueRow { occurrence: id, item });
                                            new_sources.insert(id, source.clone());
                                            additions.push(source);
                                            origins.push(OccurrenceOrigin { occurrence: id, origin });
                                        }
                                        order_sources.splice(index..index, additions);
                                        // Only Play Now immediately starts a source (always a single item).
                                        let play = (request.action == LibraryAction::PlayNow)
                                            .then(|| origins[0].occurrence);
                                        let receipt = if matches!(
                                            request.action,
                                            LibraryAction::Append | LibraryAction::PlayNext
                                        ) {
                                            handle.insert_sources_with_origins(
                                                s.queue_revision,
                                                order_sources,
                                                origins,
                                            )
                                        } else {
                                            handle.replace_sources_with_origins(
                                                s.queue_revision,
                                                order_sources,
                                                origins,
                                            )
                                        }
                                        .map_err(|e| format!("{e:?}"))?;
                                        Ok(QueueChange {
                                            receipt,
                                            rows: new_rows,
                                            sources: new_sources,
                                            play,
                                            play_next_count: if request.action == LibraryAction::PlayNext {
                                                added_count
                                            } else {
                                                0
                                            },
                                            epoch,
                                        })
                                    })();
                                    match result {
                                        Ok(c) => {
                                            if c.play_next_count != 0 {
                                                last_play_next_reference = reference;
                                                play_next_streak = streak.saturating_add(c.play_next_count);
                                            }
                                            change = Some(c)
                                        }
                                        Err(e) => error(&b, e),
                                    }
                                }
                            }
                        }
                    }
                    // Stage 2 triggers, evaluated on the authoritative snapshot
                    // while no queue transaction is in flight.
                    {
                        let s = handle.snapshot();
                        if let Some(pending) = &s.pending
                            && let Some(generation) = pending.generation
                        {
                            opening = Some((pending.entry.id, generation));
                        }
                        let queue_idle = change.is_none() && !queue_insert_pending && deferred.is_empty();
                        if let Some(failed) = failed_open(&s, opening)
                            && handled_failure != s.native_generation
                            && queue_idle
                            && link_refresh.as_ref().is_none_or(|r| r.kind == RefreshKind::Prefetch)
                        {
                            handled_failure = s.native_generation;
                            if let Some(video_id) = retry_decision(failed, &s.order, &youtube_links, &retried) {
                                b.note("link retry after HTTP 403/410");
                                if let Some(prefetch) = link_refresh.take() {
                                    prefetch.cancel.cancel();
                                }
                                match spawn_link_refresh(&b, RefreshKind::Retry, video_id, failed,
                                    s.queue_revision, epoch)
                                {
                                    Ok(refresh) => link_refresh = Some(refresh),
                                    Err(e) => error(&b, e),
                                }
                            }
                        }
                        if link_refresh.is_none()
                            && queue_idle
                            && let Some((next, video_id)) = prefetch_decision(&s, &youtube_links, &prefetched, unix_now())
                        {
                            prefetched.insert(next);
                            b.note("link prefetch for the next occurrence");
                            match spawn_link_refresh(&b, RefreshKind::Prefetch, video_id, next,
                                s.queue_revision, epoch)
                            {
                                Ok(refresh) => link_refresh = Some(refresh),
                                Err(e) => b.note(e),
                            }
                        }
                    }
                    let refreshed = link_refresh.as_ref().and_then(|r| match r.result.try_recv() {
                        Ok(result) => Some(result),
                        Err(mpsc::TryRecvError::Empty) => None,
                        Err(mpsc::TryRecvError::Disconnected) => {
                            Some(Err("YouTube link refresh stopped unexpectedly.".into()))
                        }
                    });
                    if let Some(result) = refreshed {
                        let refresh = link_refresh.take().unwrap();
                        set_refreshing_link(&b, false);
                        let swap = (|| -> Result<QueueChange, String> {
                            let s = handle.snapshot();
                            let idle_playback = s.pending.is_none() && s.transport != PlaybackState::Playing;
                            refresh_admission(refresh.kind, refresh.cancel.cancelled(), refresh.epoch == epoch,
                                change.is_some(), idle_playback)
                                .map_err(|message| message.unwrap_or_default().to_owned())?;
                            let source = result.map_err(|e| format!("Could not refresh the YouTube link. {e}"))?;
                            let link = source.youtube.clone();
                            let next = occurrence.checked_add(1).ok_or("Occurrence exhausted")?;
                            let id = QueueEntryId::new(next.to_be_bytes()).map_err(|e| format!("{e:?}"))?;
                            let fresh = remote_queue_entry(id, source)?;
                            let plan = link_swap(&s.order, &playing_occurrences(&s), refresh.expected_revision,
                                s.queue_revision, refresh.stale, (id, fresh), &rows, &sources, &s.origins)?;
                            let receipt = handle
                                .replace_sources_with_origins(s.queue_revision, plan.ordered, plan.origins)
                                .map_err(|e| messages::logged("link refresh", e, messages::submit(e)))?;
                            occurrence = next;
                            if let Some(link) = link {
                                youtube_links.insert(id, link);
                            }
                            // The fresh occurrence is never prefetched again,
                            // and a retried one is never retried again.
                            prefetched.insert(id);
                            if refresh.kind == RefreshKind::Retry {
                                retried.insert(id);
                            }
                            let play = (refresh.kind != RefreshKind::Prefetch).then_some(id);
                            let epoch = if refresh.kind == RefreshKind::Prefetch { epoch } else { refresh.epoch };
                            Ok(QueueChange { receipt, rows: plan.rows, sources: plan.sources,
                                play, play_next_count: 0, epoch })
                        })();
                        match swap {
                            Ok(c) => change = Some(c),
                            Err(message) if message.is_empty() => {}
                            Err(message) if refresh.kind == RefreshKind::Prefetch => {
                                b.note(&format!("link prefetch dropped: {message}"));
                            }
                            Err(message) => error(&b, message),
                        }
                    }
                    let mut maps_changed = false;
                    if let Some(outcome) = change.as_ref().and_then(|c| c.receipt.status().outcome)
                    {
                        b.note(&format!("queue receipt {outcome:?}"));
                        let mut c = change.take().unwrap();
                        if outcome == CommandOutcome::Completed {
                            command_succeeded(&b);
                            if let Some(a) = handle.snapshot().accepted
                                && let Some(row) = rows.get(&a.entry.id)
                            {
                                c.rows.entry(a.entry.id).or_insert_with(|| row.clone());
                            }
                            maps_changed = true;
                            rows = c.rows;
                            sources = c.sources;
                            youtube_links.retain(|id, _| sources.contains_key(id));
                            prefetched.retain(|id| sources.contains_key(id));
                            retried.retain(|id| sources.contains_key(id));
                            if c.epoch == epoch
                                && let Some(occurrence) = c.play
                            {
                                let intent_ns = b.elapsed_ns();
                                let prior_generation = handle.snapshot().native_generation;
                                match handle.submit(SessionCommand::PlayOccurrence {
                                    expected_revision: handle.snapshot().queue_revision,
                                    occurrence,
                                }) {
                                    Ok(r) => {
                                        receipts.push(r);
                                        play_measurement = Some((occurrence, prior_generation));
                                        let mut p = b.latest.lock().unwrap();
                                        p.play_intent_ns = Some(intent_ns);
                                        p.play_acceptance_ns = None;
                                        p.play_occurrence = Some(occurrence);
                                    }
                                    Err(e) => notice(&b, messages::logged("Play rejected", e, messages::submit(e))),
                                }
                            }
                        } else {
                            // A rejected insertion did not contribute any waiting entries.
                            play_next_streak = play_next_streak.saturating_sub(c.play_next_count);
                            notice(&b, match messages::outcome(outcome) { Some(text) => messages::logged("queue change", outcome, text), None => String::new() });
                        }
                    }
                    receipts.retain(|r| {
                        let Some(outcome) = r.status().outcome else {
                            return true;
                        };
                        if !matches!(
                            outcome,
                            CommandOutcome::Completed | CommandOutcome::Superseded { .. }
                        ) {
                            if let Some(text) = messages::outcome(outcome) {
                                notice(&b, messages::logged("command", outcome, text));
                            }
                        } else if outcome == CommandOutcome::Completed {
                            command_succeeded(&b);
                        }
                        false
                    });
                    let s = handle.snapshot();
                    let previous = b.snapshot().session.repeat;
                    if s.repeat != previous && let Some(Ok(prefs)) = &mut preferences {
                        let mode = match s.repeat { RepeatMode::Off => "off", RepeatMode::All => "all", RepeatMode::One => "one" };
                        if let Err(e) = prefs.set([("repeat", mode.into())]) {
                            error(&b, format!("Cannot save repeat preference: {e}"));
                        }
                    }
                    if s.transport == PlaybackState::Playing
                        && let Some(accepted) = &s.accepted
                        && s.native_generation == Some(accepted.generation)
                        && listened_generation != Some(accepted.generation)
                        && let Some(row) = rows.get(&accepted.entry.id)
                        && row.item.id.0 > 0
                    {
                        let at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                            .unwrap_or_default().as_millis().min(i64::MAX as u128) as i64;
                        match b.listening_edit(ListeningEdit::Played(row.item.id, at)) {
                            Ok(()) => listened_generation = Some(accepted.generation),
                            Err(e) => error(&b, e),
                        }
                    }
                    if radio && s.repeat == RepeatMode::Off && s.transport == PlaybackState::Ended
                        && s.next_occurrence.is_none() && s.pending.is_none() && change.is_none()
                        && s.order.len() < MAX_QUEUE
                        && let Some(generation) = s.native_generation
                        && radio_generation != Some(generation)
                    {
                        radio_generation = Some(generation);
                        let excluded = s.order.iter().filter_map(|id| rows.get(id)).map(|row| row.item.id).collect();
                        *b.radio_request.lock().unwrap() = Some(RadioRequest { generation, excluded });
                    }
                    if std::env::var_os("LITEPLAYER_UI_TRACE").is_some()
                        && s.sequence != b.latest.lock().unwrap().session.sequence {
                        b.note(&format!("AUTH sequence={} generation={:?} occurrence={:?} revision={} transport={:?} cause={:?} position={:?} duration={:?}", s.sequence, s.native_generation, s.accepted.as_ref().map(|a| a.entry.id), s.queue_revision, s.transport, s.activation_cause, s.position, s.duration));
                    }
                    // UX-Q02 safety observation: a prepared gapless successor
                    // must correspond to the queue's next_candidate. The
                    // authority revokes a prepared successor before executing
                    // any musical queue command (including Reorder), and the
                    // adopt contract re-checks identity + revision; this
                    // note records any observed mismatch.
                    let reference = s
                        .pending
                        .as_ref()
                        .map(|p| p.entry.id)
                        .or_else(|| s.accepted.as_ref().map(|a| a.entry.id));
                    if let Some(grant_target) = s.successor_pending {
                        let expected = if s.repeat == RepeatMode::One && s.pending.is_none() {
                            reference.filter(|id| s.order.contains(id)).or(s.next_occurrence)
                        } else {
                            s.next_occurrence
                        };
                        if expected != Some(grant_target) {
                            b.note(
                                "prepared successor no longer matches next_candidate; \
                                 the authority revokes it before commit",
                            );
                        }
                    }
                    // UX-Q01: the Play Next streak is consecutive only; every
                    // playback transition (Next, Play Now, EOF, failed open)
                    // restarts the block after the new current track.
                    let reference_now = play_next_reference(&s);
                    if reference_now != last_play_next_reference {
                        last_play_next_reference = reference_now;
                        play_next_streak = 0;
                    }
                    if persist_queue && s.queue_revision != saved_revision {
                        let since = *dirty_since.get_or_insert_with(Instant::now);
                        // Wait until an insert in flight has delivered its rows
                        // and sources; a partial map would drop entries.
                        if since.elapsed() >= QUEUE_SAVE_DELAY
                            && change.is_none()
                            && s.order.iter().all(|id| rows.contains_key(id) && sources.contains_key(id))
                        {
                            match save_queue(&database, &s.order, &rows, &sources, &b.network_slots) {
                                Ok(()) => {
                                    saved_revision = s.queue_revision;
                                    dirty_since = None;
                                    if let Some(message) = save_failure.take() {
                                        clear_error(&b, &message);
                                    }
                                }
                                Err(e) => {
                                    let message = format!("Cannot save the queue: {e}");
                                    error(&b, message.clone());
                                    save_failure = Some(message);
                                    dirty_since = Some(Instant::now());
                                }
                            }
                        }
                    }
                    {
                        let mut p = b.latest.lock().unwrap();
                        if maps_changed || retention_changed(&p.session, &s) {
                            retain_queue_maps(&s, &mut rows, &mut sources);
                        }
                        if play_measurement.is_some_and(|(id, prior)| {
                            s.native_generation != prior
                                && s.accepted.as_ref().is_some_and(|a| {
                                    a.entry.id == id && Some(a.generation) == s.native_generation
                                })
                        }) {
                            p.play_acceptance_ns = Some(b.elapsed_ns());
                            play_measurement = None;
                        }
                        project_queue(&mut p, s, &rows, maps_changed);
                    }
                    thread::sleep(Duration::from_millis(10));
                }
                cancel.cancel();
                if let Some(refresh) = link_refresh.take() {
                    refresh.cancel.cancel();
                }
                // All joins run here, after the UI has returned to its event loop.
                let result = host.shutdown();
                drop(auth_tx);
                drop(result_rx);
                let library_result = library
                    .join()
                    .map_err(|_| "Library worker failed during shutdown".to_string())
                    .and_then(|result| result);
                let saved = match &result {
                    Ok(s) if persist_queue
                        && s.retirement == Retirement::Quiescent
                        && s.queue_revision != saved_revision =>
                    {
                        if let Some(c) = change
                            && c.receipt.status().outcome == Some(CommandOutcome::Completed)
                        {
                            rows = c.rows;
                            sources = c.sources;
                        }
                        save_queue(&database, &s.order, &rows, &sources, &b.network_slots)
                            .map_err(|e| format!("Cannot save queue: {e}"))
                    }
                    _ => Ok(()),
                };
                let mut p = b.latest.lock().unwrap();
                match result {
                    Ok(s) => {
                        p.retired = s.retirement == Retirement::Quiescent;
                        p.session = s;
                    }
                    Err(e) => p.error = messages::logged("shutdown", e, "LitePlayer could not stop playback cleanly."),
                }
                let saved = saved.and(library_result);
                if let Err(e) = &saved {
                    p.error = e.clone();
                }
                p.ready = false;
                saved
            })?;
        Ok(Self {
            bridge,
            worker: Some(worker),
        })
    }
    pub fn finished(&self) -> bool {
        self.worker.as_ref().is_none_or(|w| w.is_finished())
    }
    pub fn join(&mut self) -> Result<(), String> {
        self.bridge.shutdown();
        if let Some(w) = self.worker.take() {
            w.join().map_err(|_| "Application worker failed")??;
        }
        Ok(())
    }
}
impl Drop for Application {
    fn drop(&mut self) {
        let _ = self.join();
    }
}

fn persist_playlist_edit(database: &std::path::Path, edit: PlaylistEdit) -> Result<(), String> {
    let deadline = Instant::now() + Duration::from_millis(250);
    loop {
        match liteplayer_library::Library::open(database)
            .and_then(|mut library| library.edit_playlist(edit.clone()))
        {
            Ok(()) => return Ok(()),
            Err(liteplayer_library::Error::Busy) if Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(20));
            }
            Err(e) => return Err(format!("Playlist: {}", messages::logged("playlist edit", &e, messages::library(&e)))),
        }
    }
}

fn flush_playlist_edits(database: &std::path::Path, b: &Bridge) -> Result<(), String> {
    let edits = std::mem::take(&mut *b.playlist_edits.lock().unwrap());
    let mut outcome = Ok(());
    for edit in edits {
        let result = persist_playlist_edit(database, edit);
        outcome = outcome.and(result);
    }
    outcome
}

fn authorize_selection(
    reader: &mut LibraryReader,
    request: &Authorize,
) -> Result<Vec<AuthorizedLibrarySource>, String> {
    request.items.iter().map(|item| {
        reader.authorize(item.id, request.revision, &request.cancel).map_err(|e| {
            if request.items.len() > 1 {
                return match e {
                    liteplayer_library::Error::StaleRevision =>
                        "Source unavailable: The library changed. Refresh the selection and try again; nothing added.".into(),
                    error => format!("Source unavailable: {}: {}; nothing added.", item.title, messages::logged("authorize", &error, messages::library(&error)).trim_end_matches('.')),
                };
            }
            match e {
                liteplayer_library::Error::StaleRevision =>
                    "Source unavailable: The library changed. Select the track again after the list refreshes.".into(),
                liteplayer_library::Error::Unavailable | liteplayer_library::Error::SourceChanged
                | liteplayer_library::Error::Io(_) =>
                    "Source unavailable: Check the music folder or drive, then rescan the folder.".into(),
                _ => format!("Source unavailable: {}", messages::logged("authorize", &e, messages::library(&e))),
            }
        })
    }).collect()
}

fn library_worker(
    database: PathBuf,
    b: Bridge,
    auth_rx: mpsc::Receiver<Authorize>,
    results: SyncSender<Authorized>,
) -> Result<(), String> {
    let opened = (|| {
        let reader = LibraryReader::open(&database)?;
        reader.revision()?;
        Ok::<_, liteplayer_library::Error>((reader, SearchService::start(&database)?))
    })();
    let (mut reader, mut search) = match opened {
        Ok(v) => v,
        Err(e) => {
            let message = format!("Library unavailable: {e:?}");
            b.latest.lock().unwrap().library_status = message.clone();
            return Err(message);
        }
    };
    let mut pending: Option<(u64,Query)> = None;
    let mut current: Option<Query> = None;
    let mut checked_revision = Instant::now();
    let mut playlist_revision = None;
    let mut playlist_failure = None;
    let mut listening_writer = None;
    let mut listening_changed = false;
    while !b.stop.load(Ordering::Acquire) {
        let listening = b.listening_edits.lock().unwrap().pop_front();
        if let Some(edit) = listening {
            match persist_listening(&database, &mut listening_writer, edit) {
                Ok(()) => listening_changed = true,
                Err(e) => error(&b, e),
            }
        }
        let radio = b.radio_request.lock().unwrap().take();
        if let Some(request) = radio {
            let recommendation = (|| -> liteplayer_library::Result<_> {
                let mut offset = 0;
                loop {
                    let (revision, items, next) = reader.listening_page(ListeningView::Recommendations, "", offset, None)?;
                    if let Some(item) = items.into_iter().find(|item| !request.excluded.contains(&item.id)) {
                        return Ok(Some((revision, item)));
                    }
                    if !next || offset >= MAX_QUEUE { return Ok(None); }
                    offset += 100;
                }
            })();
            match recommendation {
                Ok(Some((revision, item))) => {
                    if let Err(e) = b.send(Command::RadioReady { generation: request.generation, revision, item }) {
                        error(&b, e);
                    }
                }
                Ok(None) => {}
                Err(e) => error(&b, format!("Local Radio: {}", messages::logged("radio", &e, messages::library(&e)))),
            }
        }
        let edit = b.playlist_edits.lock().unwrap().pop_front();
        if let Some(edit) = edit {
            match persist_playlist_edit(&database, edit) {
                Ok(()) => {
                    playlist_revision = None;
                    let mut projection = b.latest.lock().unwrap();
                    if projection.error.starts_with("Playlist: ") {
                        projection.error.clear();
                    }
                }
                Err(e) => {
                    if b.stop.load(Ordering::Acquire) {
                        playlist_failure = Some(e.clone());
                    }
                    error(&b, e);
                }
            }
        }
        if playlist_revision.is_none()
            && let Ok(revision) = reader.revision()
            && let Ok(playlists) = reader.playlists()
        {
            playlist_revision = Some(revision);
            let mut projection = b.latest.lock().unwrap();
            if *projection.playlists != playlists {
                projection.playlists = Arc::new(playlists);
            }
        }
        if let Ok(request)=auth_rx.try_recv() {
            let sources = authorize_selection(&mut reader, &request);
            if !request.cancel.cancelled() {
                let _ = results.send(Authorized { request, sources });
            }
        }
        let album_request=b.album.lock().unwrap().take();
        if let Some(request)=album_request {
            let result=(|| -> Result<_,String> {
                let mut items=Vec::new(); let mut cursor=None;
                loop {
                    request.cancel.check().map_err(|e|format!("{e:?}"))?;
                    let page=reader.page(Sort::Album(request.album),100,cursor.as_ref()).map_err(|e|format!("Album: {e:?}"))?;
                    if page.revision!=request.revision { return Err("Library changed; refresh album".into()); }
                    if items.len()+page.rows.len()+b.snapshot().session.order.len()>MAX_QUEUE { return Err("Album does not fit the queue (capacity 256); nothing added".into()); }
                    items.extend(page.rows);
                    cursor=page.next; if cursor.is_none() { break; }
                }
                let authorized=items.iter().map(|i|reader.authorize(i.id,request.revision,&request.cancel).map_err(|e|format!("Album source unavailable: {e:?}; nothing added"))).collect::<Result<Vec<_>,_>>()?;
                if reader.revision().map_err(|e|format!("{e:?}"))?!=request.revision { return Err("Library changed; nothing added".into()); }
                Ok((items,authorized))
            })();
            match result { Ok((items,authorized))=>{ if let Err(e)=b.send(Command::AlbumReady { request,items,authorized }) { error(&b,e); } },Err(e)=>error(&b,e) }
        }
        let mut query = b.navigation.lock().unwrap().pending.take();
        if listening_changed {
            listening_changed = false;
            if query.is_none() && let Some(q) = &current
                && matches!(q.view, LibraryView::Listening(_)) && q.start.is_none()
            {
                query = Some(q.clone());
            }
        }
        if query.is_none() && pending.is_none() && checked_revision.elapsed() >= Duration::from_millis(500) {
            checked_revision=Instant::now();
            let published = b.snapshot();
            let revision = reader.revision().ok();
            if revision != playlist_revision { playlist_revision = None; }
            if current.as_ref().is_some_and(|q| q.generation != published.search_generation)
                || revision.is_some_and(|r| r != published.library_revision)
            {
                query = current.clone().map(|mut q| { q.start = None; q });
            }
        }
        if let Some(mut q)=query {
            let _=search.cancel(); pending=None;
            if let Some((id,album))=q.target.take() {
                match reader.detail(id) {
                    Ok(detail)=>q.view=if album { LibraryView::Album(detail.album_id) } else { detail.artist_ids.first().copied().map(LibraryView::Artist).unwrap_or(LibraryView::Artist(detail.album_artist_id)) },
                    Err(_) => {
                        q.target = Some((id, album));
                        current = Some(q.clone());
                        publish_library_error(&b, &q, "Track unavailable. Choose Back or First page.".into());
                        continue;
                    }
                }
            }
            if !q.text.trim().is_empty() && matches!(q.view,LibraryView::Album(_)) { q.view=LibraryView::Tracks; }
            current=Some(q.clone());
            let entity_kind=match q.view { LibraryView::Albums=>Some(liteplayer_library::EntityKind::Albums),LibraryView::Artists=>Some(liteplayer_library::EntityKind::Artists),LibraryView::Artist(id)=>Some(liteplayer_library::EntityKind::ArtistAlbums(id)),_=>None };
            if q.view == LibraryView::Playlists {
                match reader.revision().and_then(|revision| reader.playlists().map(|lists| (revision, lists))) {
                    Ok((revision, lists)) => b.publish_library(&q, |p| {
                        if *p.playlists != lists {
                            p.playlists = Arc::new(lists);
                        }
                        p.entities = Arc::new(p.playlists.iter().map(|list| LibraryEntity {
                            view: LibraryView::Playlist(list.id),
                            title: list.name.clone(),
                            detail: count_label(list.tracks.max(0) as usize, "track", "tracks"),
                        }).collect());
                        p.rows = Arc::default();
                        p.numbers = Arc::default();
                        p.view = q.view;
                        p.heading = "Playlists".into();
                        p.view_detail.clear();
                        p.query_text = q.text.clone();
                        p.page_start = None;
                        p.page_next = None;
                        p.has_next = false;
                        p.library_revision = revision;
                        p.search_generation = q.generation;
                        p.library_status = if p.entities.is_empty() { "No playlists yet".into() } else { count_label(p.entities.len(), "playlist", "playlists") };
                    }),
                    Err(e) => publish_library_error(&b, &q, format!("Playlists: {}", messages::logged("playlists", &e, messages::library(&e)))),
                }
            } else if let LibraryView::Playlist(id) = q.view {
                match reader.playlist_tracks(id) {
                    Ok((title, revision, tracks)) => b.publish_library(&q, |p| {
                        p.heading = title;
                        p.view_detail = count_label(tracks.len(), "track", "tracks");
                        p.library_status = if tracks.is_empty() { "No tracks in this playlist".into() } else { String::new() };
                        p.playlist_entries = Arc::new(tracks.iter().map(|track| track.entry).collect());
                        p.playlist_audio = Arc::new(tracks.iter().map(|track| track.online_source.as_ref()
                            .and_then(|(key, _)| crate::source_discovery::Provider::from_key(key))
                            .filter(|provider| provider.embedded_audio())).collect());
                        p.playlist_statuses = Arc::new(tracks.iter().zip(p.playlist_audio.iter()).map(|(track, audio)| {
                            let status = if track.item.available && track.match_kind == "downloaded" { "Downloaded" }
                            else if track.match_kind == "downloaded" && audio.is_none() { "Downloaded file missing" }
                            else if audio.is_some() && track.item.available { "Saved online · local fallback" }
                            else if audio.is_some() { "Saved online" }
                            else if track.item.available { "Local file" }
                            else if track.online_source.is_some() { "Saved browser link" }
                            else if matches!(track.match_kind.as_str(), "ambiguous" | "likely") { "Needs review" }
                            else { "Unavailable" };
                            (status, track.recording.is_some())
                        }).collect());
                        p.rows = Arc::new(tracks.into_iter().map(|track| track.item).collect());
                        p.entities = Arc::default();
                        p.numbers = Arc::default();
                        p.view = q.view;
                        p.query_text = q.text.clone();
                        p.page_start = None;
                        p.page_next = None;
                        p.has_next = false;
                        p.library_revision = revision;
                        p.search_generation = q.generation;
                    }),
                    Err(e) => publish_library_error(&b, &q, format!("Playlist: {}", messages::logged("playlist", &e, messages::library(&e)))),
                }
            } else if let LibraryView::Listening(view) = q.view {
                let (offset, expected) = match q.start {
                    Some(LibraryCursor::Listening { offset, revision }) => (offset, Some(revision)),
                    _ => (0, None),
                };
                match reader.listening_page(view, &q.text, offset, expected) {
                    Ok((revision, rows, more)) => publish_page(
                        &b, &reader, &q, revision, rows, BTreeMap::new(),
                        more.then_some(LibraryCursor::Listening { offset: offset + 100, revision }),
                    ),
                    Err(e) => publish_library_error(&b, &q, format!("Listening library: {} Choose First page.", messages::logged("listening", &e, messages::library(&e)))),
                }
            } else if let Some(kind)=entity_kind {
                let cursor=match &q.start { Some(LibraryCursor::Entities(c))=>Some(c),_=>None };
                let result=reader.entity_page(kind,&q.text,100,cursor);
                match result {
                    Ok(page)=>{
                        let heading=match q.view { LibraryView::Artist(id)=>reader.artist_heading(id).unwrap_or_else(|_|"Artist unavailable".into()),LibraryView::Artists=>"Artists".into(),_=>"Albums".into() };
                        let entities=page.rows.into_iter().map(|e|LibraryEntity { view:if matches!(kind,liteplayer_library::EntityKind::Artists) { LibraryView::Artist(liteplayer_library::ArtistId(e.id)) } else { LibraryView::Album(liteplayer_library::AlbumId(e.id)) },
                            title:if !e.title.is_empty() { e.title } else if matches!(kind,liteplayer_library::EntityKind::Artists) { "Unknown artist".into() } else { crate::artwork::UNKNOWN_ALBUM.into() },
                            detail:tidy_count_detail(&e.detail) }).collect::<Vec<_>>();
                        if !matches!(q.view, LibraryView::Artist(_))
                            || reader.revision().is_ok_and(|r| r == page.revision)
                        {
                            b.publish_library(&q, |p| {
                            p.entities=Arc::new(entities); p.rows=Arc::new(vec![]);p.numbers = Arc::default();
                            p.heading=heading;p.view_detail.clear();p.view=q.view;p.query_text=q.text.clone();p.page_start=q.start.clone();p.page_next=page.next.map(LibraryCursor::Entities);p.has_next=p.page_next.is_some();p.library_revision=page.revision;p.search_generation=q.generation;
                            p.library_status=if p.entities.is_empty(){"No items found".into()}else{count_label(p.entities.len(),"item on this page","items on this page")};
                            });
                        }
                    }
                    Err(e)=>publish_library_error(&b,&q,format!("Library: {e:?}. Choose Refresh / First page")),
                }
            } else if !q.text.trim().is_empty() {
                let mut request=SearchQuery::new(q.text.clone(),100);
                request.cursor=match &q.start {Some(LibraryCursor::Search(c))=>Some(c.clone()),_=>None};
                match search.submit(request) {Ok(g)=>pending=Some((g,q)),Err(e)=>publish_library_error(&b,&q,format!("Search: {e:?}. Refresh / First page"))}
            } else {
                let cursor=match &q.start {Some(LibraryCursor::Tracks(c))=>Some(c),_=>None};
                let sort = match q.view {
                    LibraryView::Album(id) => Sort::Album(id),
                    LibraryView::ArtistTracks(id) => Sort::Artist(id),
                    LibraryView::RecentlyAdded => Sort::RecentlyAdded,
                    _ => Sort::Title,
                };
                match reader.page(sort,100,cursor) {
                    Ok(page) => publish_page(
                        &b, &reader, &q, page.revision, page.rows, page.track_numbers,
                        page.next.map(LibraryCursor::Tracks),
                    ),
                    Err(e)=>publish_library_error(&b,&q,format!("Library: {e:?}. Choose Refresh / First page")),
                }
            }
        }
        if let Some((g,q))=pending.clone() {
            match search.wait(g,Duration::ZERO) {
                Ok(Some(publication))=>{
                    pending=None;
                    match publication.results {
                        Ok(r) => publish_page(
                            &b, &reader, &q, r.revision, r.hits.into_iter().map(|h| h.item).collect(),
                            BTreeMap::new(), r.next.map(LibraryCursor::Search),
                        ),
                        Err(e)=>publish_library_error(&b,&q,format!("Search: {e:?}. Choose Refresh / First page")),
                    }
                }
                Err(_)=>pending=None,Ok(None)=>{}
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
    let flushed = flush_playlist_edits(&database, &b);
    let mut listening_result = Ok(());
    for edit in b.listening_edits.lock().unwrap().drain(..) {
        listening_result = listening_result.and(persist_listening(&database, &mut listening_writer, edit));
    }
    let search_result = search.shutdown().map_err(|e| format!("Search shutdown: {e:?}"));
    playlist_failure.map_or(Ok(()), Err).and(flushed).and(listening_result).and(search_result)
}
fn persist_listening(
    database: &std::path::Path,
    writer: &mut Option<liteplayer_library::Library>,
    edit: ListeningEdit,
) -> Result<(), String> {
    if writer.is_none() {
        let db = liteplayer_library::Library::open(database).map_err(|e| format!("Listening history: {e:?}"))?;
        db.init_listening().map_err(|e| format!("Listening history: {e:?}"))?;
        *writer = Some(db);
    }
    let db = writer.as_mut().expect("initialized writer");
    match edit {
        ListeningEdit::Favorite(item) => db.toggle_favorite(item).map(|_| ()),
        ListeningEdit::Played(item, at) => db.record_listen(item, at),
    }.map_err(|e| format!("Listening history: {e:?}"))
}

fn publish_page(
    b: &Bridge,
    reader: &LibraryReader,
    q: &Query,
    revision: LibraryRevision,
    rows: Vec<ItemSummary>,
    numbers: BTreeMap<liteplayer_library::ItemId, (i64, i64)>,
    next: Option<LibraryCursor>,
) {
    let (album_title, view_detail) = if let LibraryView::Album(id) = q.view {
        reader.album_header(id).map(|(title, detail)| {
            (if title.is_empty() { crate::artwork::UNKNOWN_ALBUM.into() } else { title }, tidy_count_detail(&detail))
        }).unwrap_or_else(|_| ("Album unavailable".into(), String::new()))
    } else {
        (String::new(), String::new())
    };
    let album = if let LibraryView::Album(id) = q.view {
        reader.album_facts(id).ok().map(|(_, artist, year, tracks)| AlbumFacts { artist, year, tracks })
    } else {
        None
    };
    let heading = match q.view {
        LibraryView::Album(_) => album_title,
        LibraryView::Listening(ListeningView::Favorites) => "Favorites".into(),
        LibraryView::Listening(ListeningView::History) => "Listening history".into(),
        LibraryView::Listening(ListeningView::Recommendations) => "Recommended".into(),
        LibraryView::ArtistTracks(id) => reader.artist_heading(id).unwrap_or_else(|_| "Artist unavailable".into()),
        _ if q.text.trim().is_empty() => "Tracks".into(),
        _ => format!("Search · {}", q.text),
    };
    if matches!(q.view, LibraryView::Album(_) | LibraryView::ArtistTracks(_)) && !reader.revision().is_ok_and(|r| r == revision) {
        return;
    }
    b.publish_library(q, |p| {
        p.library_status = if rows.is_empty() {
            if q.text.trim().is_empty() {
                "No tracks found".into()
            } else {
                "No matching tracks".into()
            }
        } else {
            count_label(rows.len(), "track on this page", "tracks on this page")
        };
        p.rows = Arc::new(rows);
        p.entities = Arc::default();
        p.numbers = Arc::new(numbers);
        p.heading = heading;
        p.view_detail = view_detail;
        p.album = album;
        p.view = q.view;
        p.query_text = q.text.clone();
        p.page_start = q.start.clone();
        p.has_next = next.is_some();
        p.page_next = next;
        p.library_revision = revision;
        p.search_generation = q.generation;
    });
}

fn publish_library_error(b: &Bridge, q: &Query, message: String) {
    b.publish_library(q, |p| {
        p.rows = Arc::new(vec![]);
        p.entities = Arc::new(vec![]);
        p.numbers = Arc::default();
        p.view = q.view;
        p.heading = match q.view {
            LibraryView::Albums | LibraryView::Album(_) => "Albums",
            LibraryView::Artists | LibraryView::Artist(_) | LibraryView::ArtistTracks(_) => "Artists",
            LibraryView::Playlists | LibraryView::Playlist(_) => "Playlists",
            LibraryView::Tracks | LibraryView::RecentlyAdded => "Tracks",
            LibraryView::Listening(ListeningView::Favorites) => "Favorites",
            LibraryView::Listening(ListeningView::History) => "Listening history",
            LibraryView::Listening(ListeningView::Recommendations) => "Recommended",
        }
        .into();
        p.view_detail.clear();
        p.query_text = q.text.clone();
        p.page_start = None;
        p.page_next = None;
        p.search_generation = q.generation;
        p.library_status = message;
        p.has_next = false;
    });
}
#[cfg(test)]
mod ux_q01_semantics {
    use super::*;
    use liteplayer_library::ItemId;
    use std::collections::BTreeMap;

    #[test]
    fn clean_shutdown_durably_applies_accepted_playlist_edits_in_order() {
        let temp = std::env::temp_dir().join(format!("lp-playlist-quit-{}", std::process::id()));
        std::fs::create_dir(&temp).unwrap();
        let database = temp.join("library.db");
        let mut library = liteplayer_library::Library::open(&database).unwrap();
        library.edit_playlist(PlaylistEdit::Create("Initial".into())).unwrap();
        let id = library.reader().unwrap().playlists().unwrap()[0].id;
        let (bridge, _) = Bridge::detached_for_tests(Projection::default());
        bridge.edit_playlist(PlaylistEdit::Rename(id, "First".into())).unwrap();
        bridge.edit_playlist(PlaylistEdit::Rename(id, "Final".into())).unwrap();
        bridge.shutdown();
        assert!(bridge.edit_playlist(PlaylistEdit::Delete(id)).is_err());

        let (_, auth_rx) = mpsc::sync_channel(1);
        let (results, _) = mpsc::sync_channel(1);
        library_worker(database, bridge, auth_rx, results).unwrap();
        assert_eq!(library.reader().unwrap().playlists().unwrap()[0].name, "Final");
        drop(library);
        std::fs::remove_dir_all(temp).unwrap();
    }

    fn summary(id: i64) -> ItemSummary {
        ItemSummary {
            id: ItemId(id),
            title: format!("Track {id}"),
            artist: "Artist".into(),
            album: "Album".into(),
            duration_ms: 0,
            available: true,
            artwork: false,
        }
    }
    fn row(occurrence: QueueEntryId, id: i64) -> (QueueEntryId, QueueRow) {
        (occurrence, QueueRow { occurrence, item: summary(id) })
    }

    /// Regression 3: Previous after more than 3 s restarts the current track;
    /// earlier (or without a confirmed position) it walks history instead.
    #[test]
    fn previous_restart_threshold_is_projection_only() {
        let playing = (PlaybackState::Playing, true);
        let paused = (PlaybackState::Paused, true);
        let ended = (PlaybackState::Ended, true);
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(3001)),
                playing.1,
                playing.0
            ),
            true
        );
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(3000)),
                playing.1,
                playing.0
            ),
            false,
            "exactly 3 s still counts as within the track"
        );
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(2000)),
                playing.1,
                playing.0
            ),
            false
        );
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(40_000)),
                paused.1,
                paused.0
            ),
            true
        );
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(40_000)),
                ended.1,
                ended.0
            ),
            false,
            "after the queue ends, Previous must walk history, not rewind"
        );
        assert_eq!(
            should_restart_for_previous(None, playing.1, playing.0),
            false,
            "no confirmed position: never restart blindly"
        );
        assert_eq!(
            should_restart_for_previous(
                Some(MediaPosition::from_millis(40_000)),
                false,
                PlaybackState::Playing
            ),
            false
        );
    }

    #[test]
    fn counts_and_untagged_details_read_naturally() {
        assert_eq!(count_label(1, "track", "tracks"), "1 track");
        assert_eq!(count_label(0, "track", "tracks"), "0 tracks");
        assert_eq!(count_label(11, "track", "tracks"), "11 tracks");
        assert_eq!(tidy_count_detail(" · 1 tracks"), "1 track");
        assert_eq!(tidy_count_detail("Ada Reyes · 1 tracks"), "Ada Reyes · 1 track");
        assert_eq!(tidy_count_detail("Ada Reyes · 11 tracks"), "Ada Reyes · 11 tracks");
        assert_eq!(tidy_count_detail("21 tracks"), "21 tracks");
        assert_eq!(tidy_count_detail("Ada Reyes · 5 tracks"), "Ada Reyes · 5 tracks");
    }

    #[test]
    fn only_library_selections_wait_behind_a_queue_insert() {
        let item = liteplayer_library::ItemSummary {
            id: liteplayer_library::ItemId(1), title: "T".into(), artist: String::new(),
            album: String::new(), duration_ms: 0, available: true, artwork: false,
        };
        for action in [LibraryAction::Append, LibraryAction::PlayNext, LibraryAction::PlayNow] {
            assert!(waits_for_queue(&Command::Select { item: item.clone(), revision: LibraryRevision(1), action }));
        }
        for command in [Command::Pause, Command::Resume, Command::Stop, Command::Next, Command::Previous] {
            assert!(!waits_for_queue(&command));
        }
    }

    /// Regression 5: Play Next inserts at the head of the pending queue,
    /// after entries consecutively added via Play Next; Add to Queue appends.
    #[test]
    fn play_next_insertion_is_head_of_pending_with_streak() {
        // No accepted occurrence: the pending queue starts at index 0.
        assert_eq!(play_next_insert_index(3, None, 0), 0);
        // Accepted at index 1: pending starts at index 2.
        assert_eq!(play_next_insert_index(3, Some(1), 0), 2);
        // Consecutive presses stack up behind the current track in press order.
        assert_eq!(play_next_insert_index(4, Some(1), 1), 3);
        assert_eq!(play_next_insert_index(5, Some(1), 2), 4);
        // The stack is bounded by the queue length.
        assert_eq!(play_next_insert_index(3, Some(1), 9), 3);
    }

    #[test]
    fn group_uses_available_queue_capacity_as_a_unit() {
        assert!(check_queue_space(MAX_QUEUE - 2, 2).is_ok());
        assert!(check_queue_space(MAX_QUEUE - 1, 2).unwrap_err().contains("nothing added"));
        assert!(check_queue_space(0, 0).is_err());
        // A second group belongs after the entire first group.
        assert_eq!(play_next_insert_index(5, Some(0), 2), 3);
    }

    #[test]
    fn queue_selection_authorizes_every_source_before_returning_the_group() {
        let temp = std::env::temp_dir().join(format!("lp-queue-selection-{}", std::process::id()));
        let music = temp.join("music");
        std::fs::create_dir_all(&music).unwrap();
        for (title, frequency) in [("First", 440), ("Second", 660)] {
            let status = std::process::Command::new("ffmpeg")
                .args(["-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i"])
                .arg(format!("sine=frequency={frequency}:sample_rate=48000:duration=0.2"))
                .args(["-ac", "2", "-c:a", "flac", "-metadata", &format!("title={title}")])
                .arg(music.join(format!("{title}.flac")))
                .status().unwrap();
            assert!(status.success());
        }
        let mut library = liteplayer_library::Library::open(temp.join("library.db")).unwrap();
        let root = library.add_root(&music).unwrap();
        let cancel = Cancellation::default();
        library.scan(root, &cancel, false, |_| {}).unwrap();
        let mut reader = library.reader().unwrap();
        let page = reader.page(Sort::Title, 10, None).unwrap();
        assert_eq!(page.rows.len(), 2);
        let request = Authorize {
            epoch: 1,
            items: page.rows,
            revision: page.revision,
            action: LibraryAction::Append,
            cancel,
        };
        let group = authorize_selection(&mut reader, &request).unwrap();
        assert!(group.iter().map(|source| source.candidate().item).eq(request.items.iter().map(|item| item.id)));
        drop(group);
        std::fs::remove_file(music.join("Second.flac")).unwrap();
        let error = authorize_selection(&mut reader, &request).unwrap_err();
        assert!(error.contains("Second") && error.contains("nothing added"), "{error}");
        drop(reader);
        drop(library);
        std::fs::remove_dir_all(temp).unwrap();
    }

    /// Regression 6: repeated instances stay distinct occurrences; Play Now
    /// reuses the first live occurrence of the same canonical item.
    #[test]
    fn play_now_reuses_existing_occurrence_without_reordering() {
        let a1 = QueueEntryId::new([1; 16]).unwrap();
        let other = QueueEntryId::new([2; 16]).unwrap();
        let a2 = QueueEntryId::new([3; 16]).unwrap(); // intentional duplicate
        let rows: BTreeMap<_, _> = [row(a1, 10), row(other, 11), row(a2, 10)].into_iter().collect();
        assert_eq!(
            play_now_in_queue(&[a1, other, a2], &rows, &summary(10)),
            Some(a1),
            "the earliest live occurrence wins; the queue is not touched"
        );
        assert_eq!(play_now_in_queue(&[other], &rows, &summary(10)), None);
    }

    /// UX-Q01.1 Scenario A, case 2 (existing occurrence): the played
    /// occurrence joins the head of the pending queue; everything else keeps
    /// order and identity, duplicates stay distinct, self-play is a no-op.
    #[test]
    fn play_now_on_a_queued_occurrence_moves_it_to_pending_head() {
        let a = QueueEntryId::new([21; 16]).unwrap(); // accepted (playing)
        let b = QueueEntryId::new([22; 16]).unwrap(); // waiting
        let x = QueueEntryId::new([23; 16]).unwrap(); // waiting, user plays now
        let c = QueueEntryId::new([24; 16]).unwrap(); // waiting
        // [A, B, X, C] → X plays now: [A, X, B, C]; Next then reaches B and C.
        assert_eq!(
            play_now_reorder(&[a, b, x, c], Some(a), x),
            Some(vec![a, x, b, c])
        );
        // Intentional duplicates: the first matching occurrence moves; the
        // second instance keeps its slot.
        let x2 = QueueEntryId::new([25; 16]).unwrap();
        assert_eq!(
            play_now_reorder(&[a, x, b, x2, c], Some(a), x),
            Some(vec![a, x, b, x2, c])
        );
        // Detached accepted (current removed from the queue): head of the
        // remaining queue.
        assert_eq!(play_now_reorder(&[b, x, c], None, x), Some(vec![x, b, c]));
        // Self-play: zero change, restart only.
        assert_eq!(play_now_reorder(&[a, b, c], Some(a), a), Some(vec![a, b, c]));
        // Unknown occurrence: rejected (projection race).
        let missing = QueueEntryId::new([26; 16]).unwrap();
        assert_eq!(play_now_reorder(&[a, b], Some(a), missing), None);
    }
}

#[cfg(test)]
mod ux_q02_drag_semantics {
    use super::*;

    fn occ(n: u8) -> QueueEntryId {
        QueueEntryId::new([n; 16]).unwrap()
    }

    // -------- UX-Q02 regression 2: library drop insertion points -------- //
    /// Library → Queue = Copy: the drop landed relative to a specific
    /// *occurrence*; a bare `None` targets an empty queue; a gone target is
    /// rejected without guessing the closest position.
    #[test]
    fn drop_insert_index_is_identity_addressed() {
        let waiting = [occ(1), occ(2), occ(3)];
        // Head, middle, end — before/after halves of concrete rows.
        assert_eq!(drop_insert_index(&waiting, Some(occ(1)), false), Ok(0));
        assert_eq!(drop_insert_index(&waiting, Some(occ(1)), true), Ok(1));
        assert_eq!(drop_insert_index(&waiting, Some(occ(2)), false), Ok(1));
        assert_eq!(drop_insert_index(&waiting, Some(occ(2)), true), Ok(2));
        assert_eq!(drop_insert_index(&waiting, Some(occ(3)), true), Ok(3));
        // The accepted/playing occurrence is part of the order: dropping
        // "after" it is the head of the pending queue.
        assert_eq!(
            drop_insert_index(&[occ(9), occ(1), occ(2)], Some(occ(9)), true),
            Ok(1)
        );
        // Empty queue placeholder.
        assert_eq!(drop_insert_index(&[], None, true), Ok(0));
        assert_eq!(drop_insert_index(&[], None, false), Ok(0));
        // A removed target is a deterministic rejection, never a guess.
        assert_eq!(
            drop_insert_index(&waiting, Some(occ(7)), true),
            Err("Drop target left the queue; try again")
        );
    }

    // -------- UX-Q02 regression 4/5/8: reorder translation -------- //
    #[test]
    fn move_before_keeps_identity_and_order_except_the_moved_occurrence() {
        let order = [occ(1), occ(2), occ(3), occ(4)];
        // Down (D before B): [A, B, C, D] → D lands before B.
        assert_eq!(
            move_before(&order, occ(4), Some(occ(2))),
            Some(vec![occ(1), occ(4), occ(2), occ(3)])
        );
        // Up (B to the end): everything else keeps its relative order.
        assert_eq!(
            move_before(&order, occ(2), None),
            Some(vec![occ(1), occ(3), occ(4), occ(2)])
        );
        // No duplicates, no loss: every id exactly once.
        for (src, anchor) in [
            (occ(3), Some(occ(1))),
            (occ(1), Some(occ(4))),
            (occ(2), Some(occ(4))),
        ] {
            let Some(moved) = move_before(&order, src, anchor) else {
                panic!("valid drag rejected: {src:?}");
            };
            assert_eq!(&moved, move_before(&order, src, anchor).as_ref().unwrap().as_slice());
            let mut sorted = moved.clone();
            sorted.sort();
            assert_eq!(sorted, order, "a reorder is a permutation, never a mutation");
        }
        // Unknown occurrence and removed anchor are rejected; the order the
        // queue authority sees never changes silently.
        let missing = occ(9);
        assert_eq!(move_before(&order, missing, None), None);
        assert_eq!(move_before(&order, occ(1), Some(missing)), None);
        // Moving the first occurrence to `None` (the end) is a real reorder,
        // not a no-op: every anchor identity change is honoured.
        assert_eq!(
            move_before(&order, occ(1), None),
            Some(vec![occ(2), occ(3), occ(4), occ(1)])
        );
    }

    /// UX-Q02 regression 5: dragging an occurrence onto its own position
    /// (either half) is a no-op — no command reaches the queue authority and
    /// the revision does not move.
    #[test]
    fn dropping_onto_the_own_position_is_a_no_op() {
        let order = [occ(1), occ(2), occ(3)];
        let accepted = Some(occ(1));
        // Upper and lower half of its own row: the lower half anchors to the
        // next occurrence (the queue row *after* the dragged one).
        for before in [Some(occ(2)), Some(occ(3))] {
            assert_eq!(
                queue_drag_decision(&order, accepted, occ(2), before),
                Ok(None),
                "self drop must not reorder or bump the revision"
            );
        }
        // The dragged row's anchor equals itself: still a no-op.
        assert_eq!(
            queue_drag_decision(&order, accepted, occ(2), Some(occ(2))),
            Ok(None)
        );
    }

    /// UX-Q02 regression 6: the playing occurrence is never moved by a drag.
    #[test]
    fn the_playing_occurrence_cannot_be_dragged() {
        let order = [occ(1), occ(2), occ(3)];
        assert_eq!(
            queue_drag_decision(&order, Some(occ(1)), occ(1), None),
            Err(PLAYING_CANNOT_BE_MOVED)
        );
        assert_eq!(
            queue_drag_decision(&order, Some(occ(3)), occ(3), Some(occ(1))),
            Err(PLAYING_CANNOT_BE_MOVED)
        );
        // Detached accepted (removed earlier) is equally out of reach.
        assert_eq!(
            queue_drag_decision(&order, Some(occ(9)), occ(9), None),
            Err(PLAYING_CANNOT_BE_MOVED)
        );
        // A waiting occurrence may move even while another one plays.
        assert!(queue_drag_decision(&order, Some(occ(1)), occ(3), Some(occ(2))).is_ok());
    }

    /// UX-Q02 regression 2: a dropped library occurrence never starts the
    /// track and never reorders anything else: the adapter's Select contract
    /// for `DropAt` mirrors the Play Next insertion (play: None). The pure
    /// decision helpers above are the only pieces that differ.
    #[test]
    fn dropped_library_item_parity_with_play_next_contract() {
        // The streak rule: a dragged insertion is a queue-affecting action
        // that is not a Play Next press, so it must reset the streak. This is
        // enforced by the ingress arm (`play_next_streak = 0`) and covered by
        // the headless UI tests; here the index math only must match
        // play_next_insert_index's bounds.
        let waiting = [occ(1), occ(2), occ(3)];
        assert_eq!(drop_insert_index(&waiting, Some(occ(3)), true), Ok(3));
        assert_eq!(play_next_insert_index(3, None, 3), 3);
    }
}

#[cfg(test)]
mod nui01_contract_tests {
    use super::*;
    use liteplayer_library::ItemId;

    #[test]
    fn queue_projection_shares_rows_on_ticks_and_keeps_duplicate_track_occurrences() {
        let first = QueueEntryId::new([1; 16]).unwrap();
        let second = QueueEntryId::new([2; 16]).unwrap();
        let item = ItemSummary { id: ItemId(7), title: "Same track".into(), artist: "Artist".into(),
            album: "Album".into(), duration_ms: 1234, available: true, artwork: true };
        let mut rows = BTreeMap::from([
            (first, QueueRow { occurrence: first, item: item.clone() }),
            (second, QueueRow { occurrence: second, item }),
        ]);
        let mut s = SessionSnapshot::default();
        s.order = vec![first, second];
        s.history = vec![first];
        let mut p = Projection::default();
        project_queue(&mut p, s.clone(), &rows, true);
        let initial = p.queue.clone();
        for ms in 0..100 {
            s.position = Some(MediaPosition::from_millis(ms));
            project_queue(&mut p, s.clone(), &rows, false);
            assert!(Arc::ptr_eq(&initial, &p.queue));
            assert_eq!(p.session.history, vec![first]);
        }
        assert_eq!(p.queue.len(), 2);
        assert_ne!(p.queue[0].occurrence, p.queue[1].occurrence);
        s.order.swap(0, 1);
        s.queue_revision += 1;
        project_queue(&mut p, s.clone(), &rows, true);
        assert_eq!(p.queue[0].occurrence, second);
        assert!(!Arc::ptr_eq(&initial, &p.queue));
        let reordered = p.queue.clone();
        rows.get_mut(&second).unwrap().item.title = "Updated metadata".into();
        project_queue(&mut p, s, &rows, true);
        assert!(!Arc::ptr_eq(&reordered, &p.queue));
        assert_eq!(p.queue[0].item.title, "Updated metadata");
    }

    #[test]
    fn stale_queue_revision_and_library_publication_are_rejected() {
        assert!(check_queue_revision(4, 4).is_ok());
        assert!(check_queue_revision(4, 5).is_err());
        let (bridge, _commands) = Bridge::detached_for_tests(Projection::default());
        let old = bridge.search("old".into(), false).unwrap();
        let latest = bridge.search("latest".into(), false).unwrap();
        let path=std::env::temp_dir().join(format!("ui1-publication-{}.db",std::process::id()));
        let library=liteplayer_library::Library::open(&path).unwrap();
        let reader=library.reader().unwrap();
        let query=|generation, view| Query { generation, view, text:String::new(), start:None, target:None };
        let revision=reader.revision().unwrap();
        publish_page(&bridge, &reader, &query(latest, LibraryView::Tracks), revision, vec![], BTreeMap::new(), None);
        publish_page(&bridge, &reader, &query(old, LibraryView::Albums), revision, vec![], BTreeMap::new(), None);
        publish_library_error(&bridge, &query(old, LibraryView::Albums), "stale failure".into());
        assert_eq!(bridge.navigation.lock().unwrap().view, LibraryView::Tracks);
        drop(reader);drop(library);let _=std::fs::remove_file(path);
        let p = bridge.snapshot();
        assert_eq!(p.search_generation, latest);
        assert_eq!(p.library_revision, revision);
        assert!(p.rows.is_empty());
        assert_ne!(p.library_status, "stale failure");
    }
}

#[cfg(test)]
mod nui02c_retention_tests {
    use super::*;
    fn id(n: usize) -> QueueEntryId { QueueEntryId::new((n as u128 + 1).to_be_bytes()).unwrap() }
    #[test]
    fn retention_gate_and_maps_cover_eof_undo_eviction_and_detached_metadata() {
        let mut s = SessionSnapshot::default();
        s.order = vec![id(0), id(1)]; s.undo_retained = vec![id(2)];
        let before = s.clone();
        s.sequence += 1;
        s.position = Some(MediaPosition::from_millis(100));
        assert!(!retention_changed(&before, &s));
        let entry = QueueEntry::new(id(3), CanonicalId::new([1;16]).unwrap(),
            SelectedSourceId::new([2;32]).unwrap(), RepresentationId::new([3;32]).unwrap(),
            "/fixture/a.flac".into()).unwrap();
        s.accepted = Some(AcceptedOccurrence { entry, generation: 1, media_epoch: 1,
            source_revision: 1, detached: true });
        assert!(retention_changed(&before, &s));
        let mut rows: BTreeMap<_,_> = (0..5).map(|n| (id(n), n)).collect();
        let mut sources = rows.clone();
        retain_queue_maps(&s, &mut rows, &mut sources);
        assert_eq!(rows.keys().copied().collect::<Vec<_>>(), (0..4).map(id).collect::<Vec<_>>());
        assert_eq!(sources.keys().copied().collect::<Vec<_>>(), (0..3).map(id).collect::<Vec<_>>());
        let before = s.clone();
        s.undo_retained.clear(); // Strict fence can evict Undo at unchanged queue revision.
        assert!(retention_changed(&before, &s));
        retain_queue_maps(&s, &mut rows, &mut sources);
        assert!(!sources.contains_key(&id(2)) && !rows.contains_key(&id(2)));
        let before = s.clone(); s.accepted = None;
        assert!(retention_changed(&before, &s));
        retain_queue_maps(&s, &mut rows, &mut sources);
        assert!(!rows.contains_key(&id(3)));
        let before = s.clone(); s.queue_revision += 1;
        assert!(retention_changed(&before, &s));
    }
    #[test]
    #[ignore = "explicit release-mode synthetic performance measurement"]
    fn nui02c_retention_benchmark() {
        use std::hint::black_box;
        for n in [32,128,256,1000,10000] {
            let mut s = SessionSnapshot::default(); s.order = (0..n).map(id).collect();
            let original: BTreeMap<_,_> = (0..n+8).map(|i| (id(i), i)).collect();
            for mode in ["old", "indexed", "unchanged_gate"] {
                let mut samples = vec![];
                for _ in 0..31 {
                    let mut rows = original.clone(); let mut sources = original.clone();
                    let start = Instant::now();
                    match mode {
                        "old" => {
                            rows.retain(|id,_| s.order.contains(id) || s.undo_retained.contains(id)
                                || s.accepted.as_ref().is_some_and(|a| a.entry.id == *id));
                            sources.retain(|id,_| s.order.contains(id) || s.undo_retained.contains(id));
                        }
                        "indexed" => retain_queue_maps(&s, &mut rows, &mut sources),
                        _ => { black_box(retention_changed(black_box(&s), black_box(&s))); }
                    }
                    samples.push(start.elapsed().as_nanos());
                    black_box((&rows, &sources));
                    if mode != "unchanged_gate" { assert_eq!(sources.len(), n); assert_eq!(rows.len(), n); }
                }
                println!("NUI02C {{\"operation\":\"adapter_retention\",\"n\":{n},\"mode\":\"{mode}\",\"ns\":{samples:?}}}");
            }
        }
    }
}

#[cfg(test)]
mod link_refresh_stage1 {
    //! Online Playback Reliability Stage 1: a stale YouTube link of a waiting
    //! occurrence is resolved again on explicit play and swapped in place.
    use super::*;
    use crate::providers::{LINK_MARGIN_SECS, YouTubeLink};

    const NOW: u64 = 1_800_000_000;

    fn occ(n: u8) -> QueueEntryId {
        QueueEntryId::new([n; 16]).unwrap()
    }
    fn link(video: &str, expires: Option<u64>) -> YouTubeLink {
        YouTubeLink { video_id: video.into(), expires }
    }
    fn row(n: u8) -> (QueueEntryId, QueueRow) {
        let item = ItemSummary {
            id: ItemId(0),
            title: format!("Track {n}"),
            artist: "Band".into(),
            album: String::new(),
            duration_ms: 180_000,
            available: true,
            artwork: false,
        };
        (occ(n), QueueRow { occurrence: occ(n), item })
    }

    #[test]
    fn a_fresh_link_plays_without_yt_dlp_and_a_stale_one_is_refreshed() {
        let order = [occ(1), occ(2), occ(3)];
        let fresh = Some(NOW + LINK_MARGIN_SECS + 60);
        let mut links = BTreeMap::new();
        links.insert(occ(2), link("fresh_video", fresh));
        assert_eq!(link_decision(&order, &[occ(1)], occ(2), &links, NOW), LinkDecision::Play);
        // Expiring soon, already expired and unknown expiry are all refreshed.
        for expires in [Some(NOW + 60), Some(NOW - 1), None] {
            links.insert(occ(2), link("stale_video", expires));
            assert_eq!(
                link_decision(&order, &[occ(1)], occ(2), &links, NOW),
                LinkDecision::Refresh("stale_video".into()),
                "{expires:?}"
            );
        }
        // Local/HTTPS occurrences carry no YouTube link: unchanged path.
        assert_eq!(link_decision(&order, &[occ(1)], occ(3), &links, NOW), LinkDecision::Play);
    }

    #[test]
    fn the_playing_or_opening_occurrence_is_never_refreshed() {
        let order = [occ(1), occ(2)];
        let mut links = BTreeMap::new();
        links.insert(occ(1), link("video", Some(NOW - 1)));
        assert_eq!(link_decision(&order, &[occ(1)], occ(1), &links, NOW), LinkDecision::Play);
        assert_eq!(link_decision(&order, &[occ(9), occ(1)], occ(1), &links, NOW), LinkDecision::Play);
        // A projection race (occurrence gone): the owner rejects the play.
        links.insert(occ(7), link("video", Some(NOW - 1)));
        assert_eq!(link_decision(&order, &[], occ(7), &links, NOW), LinkDecision::Play);
    }

    #[test]
    fn duplicates_are_decided_and_swapped_by_occurrence() {
        // The same video queued twice: only the selected occurrence changes.
        let order = [occ(1), occ(2), occ(3), occ(4)];
        let mut links = BTreeMap::new();
        links.insert(occ(2), link("same", Some(NOW + LINK_MARGIN_SECS + 60)));
        links.insert(occ(4), link("same", Some(NOW - 1)));
        assert_eq!(link_decision(&order, &[occ(1)], occ(2), &links, NOW), LinkDecision::Play);
        assert_eq!(
            link_decision(&order, &[occ(1)], occ(4), &links, NOW),
            LinkDecision::Refresh("same".into())
        );
        let rows: BTreeMap<_, _> = [1, 2, 3, 4].map(row).into_iter().collect();
        let sources: BTreeMap<_, _> = [(occ(1), 'a'), (occ(2), 'y'), (occ(3), 'c'), (occ(4), 'y')].into();
        let swap = link_swap(&order, &[occ(1)], 5, 5, occ(4), (occ(9), 'Y'), &rows, &sources,
            &BTreeMap::new()).unwrap();
        assert_eq!(swap.ordered, vec!['a', 'y', 'c', 'Y']);
        assert_eq!(swap.sources.get(&occ(2)), Some(&'y'));
        assert!(!swap.sources.contains_key(&occ(4)));
    }

    #[test]
    fn a_swap_keeps_position_neighbours_metadata_and_origin() {
        let order = [occ(1), occ(2), occ(3), occ(4)];
        let rows: BTreeMap<_, _> = [1, 2, 3, 4].map(row).into_iter().collect();
        let sources: BTreeMap<_, _> = [(occ(1), 1), (occ(2), 2), (occ(3), 3), (occ(4), 4)].into();
        let origins: BTreeMap<_, _> = [
            (occ(2), InsertionOrigin::Append),
            (occ(3), InsertionOrigin::PlayNext),
        ].into();
        let swap = link_swap(&order, &[occ(1)], 7, 7, occ(3), (occ(10), 30), &rows, &sources, &origins)
            .unwrap();
        assert_eq!(swap.ordered, vec![1, 2, 30, 4]);
        assert_eq!(
            swap.origins,
            vec![OccurrenceOrigin { occurrence: occ(10), origin: InsertionOrigin::PlayNext }]
        );
        assert_eq!(swap.rows.get(&occ(10)).map(|r| (&r.item, r.occurrence)),
            Some((&rows[&occ(3)].item, occ(10))));
        assert!(!swap.rows.contains_key(&occ(3)));
        for n in [1, 2, 4] {
            assert_eq!(swap.rows.get(&occ(n)), rows.get(&occ(n)));
            assert_eq!(swap.sources.get(&occ(n)), sources.get(&occ(n)));
        }
        // A legacy occurrence has no provenance to carry over (owner default).
        let swap = link_swap(&order, &[occ(1)], 7, 7, occ(4), (occ(11), 40), &rows, &sources, &origins)
            .unwrap();
        assert!(swap.origins.is_empty());
    }

    #[test]
    fn a_changed_queue_is_never_swapped_blindly() {
        let order = [occ(1), occ(2), occ(3)];
        let rows: BTreeMap<_, _> = [1, 2, 3].map(row).into_iter().collect();
        let sources: BTreeMap<_, _> = [(occ(1), 1), (occ(2), 2), (occ(3), 3)].into();
        let none = BTreeMap::new();
        let swap = |order: &[QueueEntryId], playing: &[QueueEntryId], revision, stale, id| {
            link_swap(order, playing, 4, revision, stale, (id, 0), &rows, &sources, &none)
        };
        // StaleRevision: the user edited the queue while yt-dlp ran.
        assert!(swap(&order, &[occ(1)], 5, occ(2), occ(9)).unwrap_err().contains("queue changed"));
        // Removed, or started playing meanwhile.
        assert!(swap(&[occ(1), occ(3)], &[occ(1)], 4, occ(2), occ(9)).unwrap_err().contains("left the queue"));
        assert!(swap(&order, &[occ(2)], 4, occ(2), occ(9)).unwrap_err().contains("started playing"));
        // A fresh ID must not collide with a live occurrence.
        assert!(swap(&order, &[occ(1)], 4, occ(2), occ(3)).is_err());
        // Inconsistent maps are refused rather than guessed.
        let partial: BTreeMap<_, _> = [(occ(1), 1), (occ(2), 2)].into();
        assert_eq!(
            link_swap(&order, &[], 4, 4, occ(2), (occ(9), 0), &rows, &partial, &none),
            Err("Missing bound source")
        );
    }

    #[test]
    fn a_finished_refresh_is_admitted_only_for_the_same_idle_intent() {
        use RefreshKind::*;
        assert_eq!(refresh_admission(Play, false, true, false, false), Ok(()));
        // Cancelled or superseded by any later command: dropped silently, so a
        // cancellation error from yt-dlp never reaches the user.
        assert_eq!(refresh_admission(Play, true, true, false, true), Err(None));
        assert_eq!(refresh_admission(Play, false, false, false, true), Err(None));
        assert_eq!(refresh_admission(Play, true, false, true, true), Err(None));
        // Another queue transaction in flight: a visible conflict, no swap.
        assert!(matches!(refresh_admission(Play, false, true, true, true), Err(Some(_))));
    }
}

#[cfg(test)]
mod link_refresh_stage2 {
    //! Online Playback Reliability Stage 2: prefetch of the next occurrence's
    //! stale link, and one retry after HTTP 403/410 on open.
    use super::*;
    use crate::providers::{LINK_MARGIN_SECS, YouTubeLink};
    use std::collections::BTreeSet;

    const NOW: u64 = 1_800_000_000;

    fn occ(n: u8) -> QueueEntryId {
        QueueEntryId::new([n; 16]).unwrap()
    }
    fn entry(n: u8) -> QueueEntry {
        QueueEntry::remote(
            occ(n),
            CanonicalId::new([n; 16]).unwrap(),
            SelectedSourceId::new([n; 32]).unwrap(),
            RepresentationId::new([n; 32]).unwrap(),
            1,
        ).unwrap()
    }
    fn link(expires: Option<u64>) -> YouTubeLink {
        YouTubeLink { video_id: "abcDEF_1234".into(), expires }
    }
    fn http(status: u16) -> Option<liteplayer_runtime::RuntimeError> {
        let kind = if status == 403 { liteplayer_http::HttpFailureKind::Authorization }
            else { liteplayer_http::HttpFailureKind::HttpStatus };
        Some(liteplayer_runtime::RuntimeError::RemoteSource(liteplayer_http::HttpFailure { kind, status: Some(status) }))
    }
    /// A played track (generation 4) was followed by a failed open of
    /// occurrence 2 (generation 5).
    fn failed_snapshot(failure: Option<liteplayer_runtime::RuntimeError>) -> SessionSnapshot {
        SessionSnapshot {
            order: vec![occ(1), occ(2), occ(3)],
            accepted: Some(AcceptedOccurrence { entry: entry(1), generation: 4, media_epoch: 1,
                source_revision: 1, detached: false }),
            native_generation: Some(5),
            failure,
            ..SessionSnapshot::default()
        }
    }

    #[test]
    fn only_403_and_410_count_as_an_expired_link() {
        assert!(expired_link_failure(&failed_snapshot(http(403))));
        assert!(expired_link_failure(&failed_snapshot(http(410))));
        for status in [401, 404, 429, 500] {
            assert!(!expired_link_failure(&failed_snapshot(http(status))), "{status}");
        }
        assert!(!expired_link_failure(&failed_snapshot(None)));
    }

    #[test]
    fn a_failed_open_is_attributed_to_the_occurrence_that_was_opening() {
        let s = failed_snapshot(http(403));
        assert_eq!(failed_open(&s, Some((occ(2), 5))), Some(occ(2)));
        // An older opening (another generation) or none: no guess.
        assert_eq!(failed_open(&s, Some((occ(2), 3))), None);
        assert_eq!(failed_open(&s, None), None);
        // Still opening: not failed yet.
        let mut opening = s.clone();
        opening.pending = Some(PendingOccurrence { entry: entry(2), command: None, intent: 1, generation: Some(5) });
        assert_eq!(failed_open(&opening, Some((occ(2), 5))), None);
        // The failure belongs to the accepted track itself (mid-stream).
        let mut mid = s.clone();
        mid.accepted.as_mut().unwrap().generation = 5;
        assert_eq!(failed_open(&mid, Some((occ(2), 5))), None);
        // A network error is not a link problem.
        assert_eq!(failed_open(&failed_snapshot(http(404)), Some((occ(2), 5))), None);
    }

    #[test]
    fn a_retry_happens_once_per_queued_youtube_occurrence() {
        let order = [occ(1), occ(2), occ(3)];
        let links: BTreeMap<_, _> = [(occ(2), link(Some(NOW + LINK_MARGIN_SECS * 3)))].into();
        let mut retried = BTreeSet::new();
        // Even a "fresh" link is retried: the server said it is dead.
        assert_eq!(retry_decision(occ(2), &order, &links, &retried), Some("abcDEF_1234".into()));
        // Local/HTTPS occurrence, removed occurrence: no retry.
        assert_eq!(retry_decision(occ(3), &order, &links, &retried), None);
        assert_eq!(retry_decision(occ(2), &[occ(1)], &links, &retried), None);
        // The occurrence produced by a retry is never retried again.
        retried.insert(occ(2));
        assert_eq!(retry_decision(occ(2), &order, &links, &retried), None);
    }

    #[test]
    fn retry_admission_never_hijacks_playback_and_yields_to_user_commands() {
        use RefreshKind::*;
        assert_eq!(refresh_admission(Retry, false, true, false, true), Ok(()));
        // Something started playing meanwhile, or the user acted: silent.
        assert_eq!(refresh_admission(Retry, false, true, false, false), Err(None));
        assert_eq!(refresh_admission(Retry, false, false, false, true), Err(None));
        assert!(matches!(refresh_admission(Retry, false, true, true, true), Err(Some(_))));
    }

    #[test]
    fn prefetch_targets_the_stale_waiting_next_occurrence_once() {
        let mut s = failed_snapshot(None);
        s.next_occurrence = Some(occ(2));
        let mut links: BTreeMap<_, _> = [(occ(2), link(Some(NOW + 60)))].into();
        let mut attempted = BTreeSet::new();
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), Some((occ(2), "abcDEF_1234".into())));
        attempted.insert(occ(2));
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), None, "one attempt per occurrence");
        attempted.clear();
        // Fresh link, no link (local), or the next one is already opening.
        links.insert(occ(2), link(Some(NOW + LINK_MARGIN_SECS + 60)));
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), None);
        links.clear();
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), None);
        links.insert(occ(2), link(None));
        s.pending = Some(PendingOccurrence { entry: entry(2), command: None, intent: 1, generation: None });
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), None);
        s.pending = None;
        s.next_occurrence = None;
        assert_eq!(prefetch_decision(&s, &links, &attempted, NOW), None);
    }

    #[test]
    fn prefetch_is_silent_and_survives_user_commands() {
        use RefreshKind::*;
        // A Pause/seek (new epoch) does not drop a prefetch; the swap itself
        // is still checked against the queue revision by link_swap.
        assert_eq!(refresh_admission(Prefetch, false, false, false, false), Ok(()));
        assert_eq!(refresh_admission(Prefetch, true, true, false, true), Err(None));
        assert_eq!(refresh_admission(Prefetch, false, true, true, true), Err(None));
    }
}
