//! Headless application commands/projections. No Native fact injection API.
use crate::{PlaybackHandle, PlaybackRuntime, RuntimeError};
use liteplayer_core::PlaybackState;
use std::{
    collections::{BTreeMap, VecDeque},
    sync::{Arc, Condvar, Mutex, mpsc},
    time::Duration,
};

pub use crate::remote_session::{
    AuthorizedRemoteRequest, RemoteAccessPolicy, RemoteEntityEvidence, RemotePhase,
    RemoteTransportSnapshot, ResolvedLocalSource, ResolvedRemoteSource, SessionSource,
};
pub use crate::queue_edits::{
    ActivationCause, EditRejection, InsertionOrigin, OccurrenceOrigin, UndoAvailability,
    UNDO_HISTORY_LIMIT, UNDO_RETAINED_BYTES,
};
pub const MAX_QUEUE: usize = 256;
pub const INGRESS_CAPACITY: usize = 32;
pub const EVENT_CAPACITY: usize = 64;
pub const EVENT_SCHEMA_VERSION: u16 = 1;
pub use liteplayer_queue::{
    AcceptedOccurrence, CanonicalId, CommandId, PendingOccurrence, QueueEntry, QueueEntryId,
    QueueError, RepeatMode, RepresentationId, SelectedSourceId, SessionCommand, UnknownReason,
};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CommandRejection {
    Queue(QueueError),
    Native(RuntimeError),
    Edit(EditRejection),
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CommandOutcome {
    Completed,
    Rejected(CommandRejection),
    Superseded { by: CommandId },
    Unknown(UnknownReason),
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CommandStatus {
    pub id: CommandId,
    pub accepted_sequence: Option<u64>,
    pub outcome: Option<CommandOutcome>,
}
pub(crate) struct Cell {
    pub(crate) state: Mutex<CommandStatus>,
    changed: Condvar,
}
impl Cell {
    fn new(id: CommandId) -> Self {
        Self {
            state: Mutex::new(CommandStatus {
                id,
                accepted_sequence: None,
                outcome: None,
            }),
            changed: Condvar::new(),
        }
    }
    pub(crate) fn accept(&self, sequence: u64) {
        let mut s = self.state.lock().unwrap();
        if s.outcome.is_none() {
            s.accepted_sequence = Some(sequence);
            self.changed.notify_all();
        }
    }
    pub(crate) fn resolve(&self, outcome: CommandOutcome) {
        let mut s = self.state.lock().unwrap();
        assert!(s.outcome.is_none(), "command resolved twice");
        s.outcome = Some(outcome);
        self.changed.notify_all();
    }
}
#[derive(Clone)]
pub struct CommandReceipt(pub(crate) Arc<Cell>);
impl CommandReceipt {
    pub fn status(&self) -> CommandStatus {
        *self.0.state.lock().unwrap()
    }
    pub fn wait_timeout(&self, timeout: Duration) -> CommandStatus {
        let s = self.0.state.lock().unwrap();
        *self
            .0
            .changed
            .wait_timeout_while(s, timeout, |s| s.outcome.is_none())
            .unwrap()
            .0
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Retirement {
    Active,
    Quiescent,
    Unknown,
}
#[derive(Clone, Debug, PartialEq)]
pub struct SessionSnapshot {
    pub queue_revision: u64,
    pub repeat: RepeatMode,
    pub order: Vec<QueueEntryId>,
    /// Reducer-owned navigation history, oldest first; not inferred from order.
    pub history: Vec<QueueEntryId>,
    /// Reducer-selected successor, including continuation after current removal.
    pub next_occurrence: Option<QueueEntryId>,
    pub accepted: Option<AcceptedOccurrence>,
    pub pending: Option<PendingOccurrence>,
    pub desired_paused: bool,
    pub transport: PlaybackState,
    pub native_generation: Option<u64>,
    pub sequence: u64,
    pub retirement: Retirement,
    pub unknown: Option<UnknownReason>,
    pub logical_exits: u64,
    pub owner_thread: Option<std::thread::ThreadId>,
    pub successor_pending: Option<QueueEntryId>,
    pub remote: Option<RemoteTransportSnapshot>,
    pub failure: Option<RuntimeError>,
    /// The audio output is gone or unusable; playback waits paused until a
    /// usable default output appears.
    pub output_lost: bool,
    /// Current-generation logical presentation; never a device consumption receipt.
    pub position: Option<liteplayer_core::MediaPosition>,
    pub duration: liteplayer_core::DurationKnowledge,
    pub can_seek: bool,
    /// Native owner targets, not a receipt that a device applied the gain.
    pub volume: f32,
    pub muted: bool,
    pub origins: Arc<BTreeMap<QueueEntryId, InsertionOrigin>>,
    pub current_origin: Option<InsertionOrigin>,
    pub next_origin: Option<InsertionOrigin>,
    pub activation_cause: Option<ActivationCause>,
    pub waiting_origins: Arc<Vec<OccurrenceOrigin>>,
    pub undo: UndoAvailability,
    /// Cache retention hint only; at most one removed occurrence per Undo record.
    pub undo_retained: Vec<QueueEntryId>,
}
impl Default for SessionSnapshot {
    fn default() -> Self {
        Self {
            queue_revision: 0,
            repeat: RepeatMode::Off,
            order: vec![],
            history: vec![],
            next_occurrence: None,
            accepted: None,
            pending: None,
            desired_paused: false,
            transport: PlaybackState::Closed,
            native_generation: None,
            sequence: 0,
            retirement: Retirement::Active,
            unknown: None,
            logical_exits: 0,
            owner_thread: None,
            successor_pending: None,
            remote: None,
            failure: None,
            output_lost: false,
            position: None,
            duration: liteplayer_core::DurationKnowledge::Unknown,
            can_seek: false,
            volume: 1.0,
            muted: false,
            origins: Arc::new(BTreeMap::new()),
            current_origin: None,
            next_origin: None,
            activation_cause: None,
            waiting_origins: Arc::new(vec![]),
            undo: UndoAvailability::default(),
            undo_retained: vec![],
        }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EventKind {
    CommandAccepted(CommandId),
    SourceOpening {
        command: Option<CommandId>,
        occurrence: QueueEntryId,
        generation: u64,
    },
    NativeActivated {
        occurrence: QueueEntryId,
        generation: u64,
        output_epoch: u64,
    },
    OccurrenceAdopted {
        occurrence: QueueEntryId,
        generation: u64,
    },
    QueueChanged {
        revision: u64,
    },
    CommandResolved {
        command: CommandId,
        outcome: CommandOutcome,
    },
    TransportChanged(PlaybackState),
    RemoteTransportChanged(RemoteTransportSnapshot),
    PlaybackFailed {
        generation: Option<u64>,
        error: RuntimeError,
    },
    Unknown(UnknownReason),
    Retired,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SessionEvent {
    pub schema_version: u16,
    pub sequence: u64,
    pub kind: EventKind,
}
#[derive(Clone, Debug)]
pub struct EventBatch {
    pub events: Vec<SessionEvent>,
    pub through: u64,
}
#[derive(Clone, Debug)]
pub enum EventReadError {
    ResyncRequired(SessionSnapshot),
    InvalidLimit,
    InvalidAcknowledgement,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SubmitError {
    Full,
    Closed,
    Capacity,
    CounterExhausted,
}

pub(crate) enum Message {
    User(SessionCommand),
    ReplaceSources {
        expected_revision: u64,
        sources: Vec<SessionSource>,
        origins: Vec<OccurrenceOrigin>,
        undoable_insert: bool,
    },
    Undo {
        expected_revision: u64,
        token: CommandId,
    },
    Seek(liteplayer_core::MediaPosition),
    #[cfg(all(test, feature = "diagnostics"))]
    PrepareSuccessor {
        commit: bool,
    },
    #[cfg(all(test, feature = "diagnostics"))]
    ArmSuccessor,
    #[cfg(all(test, feature = "diagnostics"))]
    CommitSuccessor,
    #[cfg(all(test, feature = "diagnostics"))]
    LoseTerminalEvidence,
}
pub(crate) struct Envelope {
    pub id: CommandId,
    pub message: Message,
}
pub(crate) struct Hub {
    pub snapshot: SessionSnapshot,
    pub events: VecDeque<SessionEvent>,
    pub live: BTreeMap<CommandId, Arc<Cell>>,
    next_command: u64,
    pub sequence: u64,
    pub exhausted: bool,
    pub shutdown: Option<Arc<Cell>>,
    pub finished: bool,
    #[cfg(all(test, feature = "diagnostics"))]
    pub audit: Vec<SessionEvent>,
    #[cfg(all(test, feature = "diagnostics"))]
    pub audit_overflow: bool,
}
impl Hub {
    pub fn event(&mut self, kind: EventKind) -> u64 {
        let Some(seq) = self.sequence.checked_add(1) else {
            self.exhausted = true;
            return self.sequence;
        };
        self.sequence = seq;
        if self.events.len() == EVENT_CAPACITY {
            self.events.pop_front();
        }
        let event = SessionEvent {
            schema_version: EVENT_SCHEMA_VERSION,
            sequence: seq,
            kind,
        };
        #[cfg(all(test, feature = "diagnostics"))]
        {
            if self.audit.len() < 4096 {
                self.audit.push(event.clone());
            } else {
                self.audit_overflow = true;
            }
        }
        self.events.push_back(event);
        seq
    }
    pub fn accept(&mut self, id: CommandId) -> bool {
        if self.exhausted || self.sequence == u64::MAX {
            self.exhausted = true;
            self.resolve(
                id,
                CommandOutcome::Rejected(CommandRejection::Queue(QueueError::CounterExhausted)),
            );
            return false;
        }
        #[cfg(all(test, feature = "diagnostics"))]
        crate::qualification::latency::note("T1_owner_admission", id.0, 0);
        let seq = self.event(EventKind::CommandAccepted(id));
        if let Some(cell) = self.live.get(&id) {
            cell.accept(seq);
        }
        true
    }
    pub fn resolve(&mut self, id: CommandId, outcome: CommandOutcome) {
        if let Some(cell) = self.live.remove(&id) {
            cell.resolve(outcome);
            self.event(EventKind::CommandResolved {
                command: id,
                outcome,
            });
        }
    }
}
pub(crate) struct Shared {
    pub hub: Mutex<Hub>,
    pub native: Mutex<Option<PlaybackHandle>>,
}
impl Shared {
    pub(crate) fn owner_exited(&self) {
        let mut hub = self.hub.lock().unwrap();
        if !hub.finished {
            let ids: Vec<_> = hub.live.keys().copied().collect();
            for id in ids {
                hub.resolve(id, CommandOutcome::Unknown(UnknownReason::OwnerFailed));
            }
            if let Some(cell) = hub.shutdown.take() {
                if cell.state.lock().unwrap().outcome.is_none() {
                    cell.resolve(CommandOutcome::Unknown(
                        UnknownReason::RetirementUnconfirmed,
                    ));
                }
            }
            hub.snapshot.retirement = Retirement::Unknown;
            hub.snapshot.unknown = Some(UnknownReason::OwnerFailed);
            hub.event(EventKind::Unknown(UnknownReason::OwnerFailed));
            hub.event(EventKind::Retired);
            hub.snapshot.sequence = hub.sequence;
            hub.finished = true;
        }
        *self.native.lock().unwrap() = None;
    }
}
pub(crate) struct Wire {
    pub shared: Arc<Shared>,
    pub rx: mpsc::Receiver<Envelope>,
}
#[derive(Clone)]
pub struct SessionHandle {
    pub(crate) shared: Arc<Shared>,
    tx: mpsc::SyncSender<Envelope>,
}
impl SessionHandle {
    fn submit_message(&self, message: Message) -> Result<CommandReceipt, SubmitError> {
        let mut hub = self.shared.hub.lock().unwrap();
        if hub.finished || hub.shutdown.is_some() {
            return Err(SubmitError::Closed);
        }
        if hub.exhausted || hub.next_command == u64::MAX - 1 {
            return Err(SubmitError::CounterExhausted);
        }
        if hub.live.len() == INGRESS_CAPACITY {
            return Err(SubmitError::Full);
        }
        hub.next_command += 1;
        let id = CommandId(hub.next_command);
        let cell = Arc::new(Cell::new(id));
        self.tx
            .try_send(Envelope { id, message })
            .map_err(|e| match e {
                mpsc::TrySendError::Full(_) => SubmitError::Full,
                mpsc::TrySendError::Disconnected(_) => SubmitError::Closed,
            })?;
        #[cfg(all(test, feature = "diagnostics"))]
        crate::qualification::latency::note("T0_ingress", id.0, 0);
        hub.live.insert(id, cell.clone());
        drop(hub);
        if let Some(native) = self.shared.native.lock().unwrap().as_ref() {
            native.0.wake.notify();
        }
        Ok(CommandReceipt(cell))
    }
    /// Gain controls share the runtime's output owner without changing queue intent.
    pub fn set_volume(&self, volume: f32) -> Result<(), RuntimeError> {
        self.set_levels(crate::RuntimeCommand::SetVolume { volume })
    }

    pub fn set_muted(&self, muted: bool) -> Result<(), RuntimeError> {
        self.set_levels(crate::RuntimeCommand::SetMuted { muted })
    }

    fn set_levels(&self, command: crate::RuntimeCommand) -> Result<(), RuntimeError> {
        let guard = self.shared.native.lock().unwrap();
        guard.as_ref().ok_or(RuntimeError::Closed)?.try_command(command)?;
        Ok(())
    }

    /// Completion follows native epoch landing/output readiness, including paused seeks.
    pub fn seek(
        &self,
        position: liteplayer_core::MediaPosition,
    ) -> Result<CommandReceipt, SubmitError> {
        self.submit_message(Message::Seek(position))
    }
    /// Resolver results are atomically bound to queue occurrence/representation
    /// revision on the existing owner. No network/resolver callback runs here.
    pub fn replace_sources(
        &self,
        expected_revision: u64,
        sources: Vec<SessionSource>,
    ) -> Result<CommandReceipt, SubmitError> {
        self.sources_with_origins(expected_revision, sources, vec![], false)
    }
    /// Provenance belongs to occurrences in this session, never to a UI label.
    /// Existing occurrence origins are immutable; legacy entries default to unspecified.
    pub fn replace_sources_with_origins(
        &self,
        expected_revision: u64,
        sources: Vec<SessionSource>,
        origins: Vec<OccurrenceOrigin>,
    ) -> Result<CommandReceipt, SubmitError> {
        self.sources_with_origins(expected_revision, sources, origins, false)
    }
    /// Only inserts waiting occurrences, preserving every existing entry/order.
    pub fn insert_sources_with_origins(
        &self,
        expected_revision: u64,
        sources: Vec<SessionSource>,
        origins: Vec<OccurrenceOrigin>,
    ) -> Result<CommandReceipt, SubmitError> {
        self.sources_with_origins(expected_revision, sources, origins, true)
    }
    fn sources_with_origins(
        &self,
        expected_revision: u64,
        sources: Vec<SessionSource>,
        origins: Vec<OccurrenceOrigin>,
        undoable_insert: bool,
    ) -> Result<CommandReceipt, SubmitError> {
        if sources.len() > MAX_QUEUE
            || origins.len() > MAX_QUEUE
            || sources
                .iter()
                .filter_map(|s| match s {
                    SessionSource::Remote(r) => Some(r.request.resource_bytes()),
                    _ => None,
                })
                .try_fold(0usize, usize::checked_add)
                .is_none_or(|n| n > crate::remote_session::MAX_RESOLVED_REQUEST_BYTES)
        {
            return Err(SubmitError::Capacity);
        }
        self.submit_message(Message::ReplaceSources {
            expected_revision,
            sources,
            origins,
            undoable_insert,
        })
    }
    pub fn undo(
        &self,
        expected_revision: u64,
        token: CommandId,
    ) -> Result<CommandReceipt, SubmitError> {
        self.submit_message(Message::Undo {
            expected_revision,
            token,
        })
    }
    pub fn submit(&self, command: SessionCommand) -> Result<CommandReceipt, SubmitError> {
        if !command.resources_bounded() {
            return Err(SubmitError::Capacity);
        }
        self.submit_message(Message::User(command))
    }
    /// Capacity-independent, idempotent terminal intent. This is not retirement.
    pub fn request_shutdown(&self) -> CommandReceipt {
        let mut hub = self.shared.hub.lock().unwrap();
        let cell = hub
            .shutdown
            .get_or_insert_with(|| Arc::new(Cell::new(CommandId(u64::MAX))))
            .clone();
        if hub.finished && cell.state.lock().unwrap().outcome.is_none() {
            cell.resolve(if hub.snapshot.retirement == Retirement::Quiescent {
                CommandOutcome::Completed
            } else {
                CommandOutcome::Unknown(UnknownReason::RetirementUnconfirmed)
            });
        }
        drop(hub);
        if let Some(native) = self.shared.native.lock().unwrap().as_ref() {
            native.request_shutdown();
        }
        CommandReceipt(cell)
    }
    pub fn snapshot(&self) -> SessionSnapshot {
        let hub = self.shared.hub.lock().unwrap();
        let mut s = hub.snapshot.clone();
        s.sequence = hub.sequence;
        s
    }
    pub fn subscribe(&self) -> Subscriber {
        let sequence = self.shared.hub.lock().unwrap().sequence;
        Subscriber {
            shared: self.shared.clone(),
            cursor: sequence,
            offered: sequence,
        }
    }
    pub fn subscribe_from(&self, sequence: u64) -> Subscriber {
        Subscriber {
            shared: self.shared.clone(),
            cursor: sequence,
            offered: sequence,
        }
    }
    #[cfg(all(test, feature = "diagnostics"))]
    pub(crate) fn qualification_message(
        &self,
        message: Message,
    ) -> Result<CommandReceipt, SubmitError> {
        self.submit_message(message)
    }
}
pub struct Subscriber {
    shared: Arc<Shared>,
    cursor: u64,
    offered: u64,
}
impl Subscriber {
    /// Publication is not acknowledgement. Until ack, polling can repeat events.
    pub fn poll(&mut self, limit: usize) -> Result<EventBatch, EventReadError> {
        if limit == 0 || limit > EVENT_CAPACITY {
            return Err(EventReadError::InvalidLimit);
        }
        let hub = self.shared.hub.lock().unwrap();
        let oldest = hub
            .events
            .front()
            .map_or(hub.sequence.saturating_add(1), |e| e.sequence);
        if self.cursor > hub.sequence || self.cursor.saturating_add(1) < oldest || hub.exhausted {
            let mut s = hub.snapshot.clone();
            s.sequence = hub.sequence;
            return Err(EventReadError::ResyncRequired(s));
        }
        let events: Vec<_> = hub
            .events
            .iter()
            .filter(|e| e.sequence > self.cursor)
            .take(limit)
            .cloned()
            .collect();
        let through = events.last().map_or(self.cursor, |e| e.sequence);
        self.offered = self.offered.max(through);
        Ok(EventBatch { events, through })
    }
    pub fn ack(&mut self, through: u64) -> Result<(), EventReadError> {
        if through < self.cursor || through > self.offered {
            return Err(EventReadError::InvalidAcknowledgement);
        }
        self.cursor = through;
        Ok(())
    }
    pub fn resync(&mut self) -> SessionSnapshot {
        let hub = self.shared.hub.lock().unwrap();
        self.cursor = hub.sequence;
        self.offered = self.cursor;
        let mut s = hub.snapshot.clone();
        s.sequence = self.cursor;
        s
    }
}
static SESSION_HOST: std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(0);
pub struct SessionHost {
    runtime: Option<PlaybackRuntime>,
    handle: SessionHandle,
    #[cfg(all(test, feature = "diagnostics"))]
    final_native: Option<crate::Snapshot>,
}
impl SessionHost {
    pub fn new() -> Result<Self, RuntimeError> {
        SESSION_HOST
            .compare_exchange(
                0,
                1,
                std::sync::atomic::Ordering::AcqRel,
                std::sync::atomic::Ordering::Acquire,
            )
            .map_err(|_| RuntimeError::Closed)?;
        let (tx, rx) = mpsc::sync_channel(INGRESS_CAPACITY);
        let shared = Arc::new(Shared {
            hub: Mutex::new(Hub {
                snapshot: SessionSnapshot::default(),
                events: VecDeque::with_capacity(EVENT_CAPACITY),
                live: BTreeMap::new(),
                next_command: 0,
                sequence: 0,
                exhausted: false,
                shutdown: None,
                finished: false,
                #[cfg(all(test, feature = "diagnostics"))]
                audit: Vec::new(),
                #[cfg(all(test, feature = "diagnostics"))]
                audit_overflow: false,
            }),
            native: Mutex::new(None),
        });
        let runtime = PlaybackRuntime::new_application(Wire {
            shared: shared.clone(),
            rx,
        })
        .inspect_err(|_| {
            SESSION_HOST.store(2, std::sync::atomic::Ordering::Release);
        })?;
        Ok(Self {
            runtime: Some(runtime),
            handle: SessionHandle { shared, tx },
            #[cfg(all(test, feature = "diagnostics"))]
            final_native: None,
        })
    }
    pub fn handle(&self) -> SessionHandle {
        self.handle.clone()
    }
    pub fn shutdown(&mut self) -> Result<SessionSnapshot, RuntimeError> {
        self.handle.request_shutdown();
        if let Some(mut runtime) = self.runtime.take() {
            let result = runtime.shutdown();
            #[cfg(all(test, feature = "diagnostics"))]
            {
                self.final_native = result.as_ref().ok().copied();
            }
            self.handle.shared.owner_exited();
            SESSION_HOST.store(2, std::sync::atomic::Ordering::Release);
            result?;
        }
        Ok(self.handle.snapshot())
    }
    #[cfg(all(test, feature = "diagnostics"))]
    pub(crate) fn native_handle(&self) -> PlaybackHandle {
        self.runtime.as_ref().unwrap().handle()
    }
    #[cfg(all(test, feature = "diagnostics"))]
    pub(crate) fn final_native(&self) -> crate::Snapshot {
        self.final_native.unwrap()
    }
}
impl Drop for SessionHost {
    fn drop(&mut self) {
        if self.runtime.is_some() {
            let _ = self.shutdown();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn detached() -> (SessionHandle, mpsc::Receiver<Envelope>) {
        let (tx, rx) = mpsc::sync_channel(INGRESS_CAPACITY);
        let shared = Arc::new(Shared {
            hub: Mutex::new(Hub {
                snapshot: SessionSnapshot::default(),
                events: VecDeque::with_capacity(EVENT_CAPACITY),
                live: BTreeMap::new(),
                next_command: 0,
                sequence: 0,
                exhausted: false,
                shutdown: None,
                finished: false,
                #[cfg(all(test, feature = "diagnostics"))]
                audit: Vec::new(),
                #[cfg(all(test, feature = "diagnostics"))]
                audit_overflow: false,
            }),
            native: Mutex::new(None),
        });
        (SessionHandle { shared, tx }, rx)
    }
    #[test]
    fn submitted_accepted_completed_are_distinct_and_resolution_survives_event_overflow() {
        let (h, rx) = detached();
        let receipt = h.submit(SessionCommand::Next).unwrap();
        let id = receipt.status().id;
        assert_eq!(receipt.status().accepted_sequence, None);
        assert_eq!(receipt.status().outcome, None);
        let mut subscriber = h.subscribe_from(0);
        rx.try_recv().unwrap();
        {
            let mut hub = h.shared.hub.lock().unwrap();
            hub.accept(id);
        }
        assert!(receipt.status().accepted_sequence.is_some());
        assert!(receipt.status().outcome.is_none());
        {
            let mut hub = h.shared.hub.lock().unwrap();
            hub.resolve(id, CommandOutcome::Completed);
            for _ in 0..100 {
                hub.event(EventKind::QueueChanged { revision: 1 });
            }
        }
        assert!(matches!(
            subscriber.poll(8),
            Err(EventReadError::ResyncRequired(_))
        ));
        assert_eq!(receipt.status().outcome, Some(CommandOutcome::Completed));
        subscriber.resync();
        assert!(subscriber.poll(8).unwrap().events.is_empty());
    }
    #[test]
    fn event_publication_is_not_delivery_or_ack_and_reentrant_submit_is_queued() {
        let (h, rx) = detached();
        let mut subscriber = h.subscribe();
        h.shared
            .hub
            .lock()
            .unwrap()
            .event(EventKind::QueueChanged { revision: 1 });
        let first = subscriber.poll(8).unwrap();
        assert_eq!(subscriber.poll(8).unwrap().through, first.through);
        let receipt = h.submit(SessionCommand::Next).unwrap();
        assert!(receipt.status().accepted_sequence.is_none());
        assert!(rx.try_recv().is_ok());
        assert!(subscriber.ack(first.through + 1).is_err());
        subscriber.ack(first.through).unwrap();
        assert!(subscriber.poll(8).unwrap().events.is_empty());
        drop(subscriber);
        let attached = h.subscribe();
        assert_eq!(attached.cursor, first.through);
    }
    #[test]
    fn full_ingress_and_outstanding_work_have_explicit_backpressure_sticky_shutdown_is_separate() {
        let (h, rx) = detached();
        let receipts: Vec<_> = (0..INGRESS_CAPACITY)
            .map(|_| h.submit(SessionCommand::Next).unwrap())
            .collect();
        assert!(matches!(
            h.submit(SessionCommand::Stop),
            Err(SubmitError::Full)
        ));
        let shutdown = h.request_shutdown();
        assert_eq!(shutdown.status().id, CommandId(u64::MAX));
        assert!(matches!(
            h.submit(SessionCommand::Next),
            Err(SubmitError::Closed)
        ));
        for _ in 0..INGRESS_CAPACITY {
            rx.try_recv().unwrap();
        }
        h.shared.owner_exited();
        assert!(receipts.iter().all(|r| matches!(
            r.status().outcome,
            Some(CommandOutcome::Unknown(UnknownReason::OwnerFailed))
        )));
        assert_eq!(
            shutdown.status().outcome,
            Some(CommandOutcome::Unknown(
                UnknownReason::RetirementUnconfirmed
            ))
        );
        assert_eq!(h.snapshot().retirement, Retirement::Unknown);
    }
    #[test]
    fn command_and_event_exhaustion_never_wraps_or_claims_delivery() {
        let (pending, _receiver) = detached();
        let receipt = pending.submit(SessionCommand::Next).unwrap();
        {
            let mut hub = pending.shared.hub.lock().unwrap();
            hub.sequence = u64::MAX;
            assert!(!hub.accept(receipt.status().id));
        }
        assert_eq!(receipt.status().accepted_sequence, None);
        assert_eq!(
            receipt.status().outcome,
            Some(CommandOutcome::Rejected(CommandRejection::Queue(
                QueueError::CounterExhausted
            )))
        );
        let (h, _) = detached();
        h.shared.hub.lock().unwrap().next_command = u64::MAX - 1;
        assert!(matches!(
            h.submit(SessionCommand::Next),
            Err(SubmitError::CounterExhausted)
        ));
        {
            let mut hub = h.shared.hub.lock().unwrap();
            hub.sequence = u64::MAX;
            hub.event(EventKind::Retired);
            assert!(hub.exhausted);
        }
        assert!(matches!(
            h.subscribe_from(0).poll(1),
            Err(EventReadError::ResyncRequired(_))
        ));
    }
}
