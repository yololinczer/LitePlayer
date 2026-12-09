//! A child of control: product authority on the SAME native owner thread.
use super::*;
use crate::application::{self as api, *};
use liteplayer_queue::{Effect, QueueReducer};
use crate::queue_edits::{PlaybackFence, QueueEdits, UndoMutation};
use std::{collections::VecDeque, sync::mpsc};

struct Grant {
    id: u64,
    expected: AcceptedOccurrence,
    target: QueueEntry,
    revision: u64,
    prepared: Option<u64>,
    plan: Option<u64>,
    auto_commit: bool,
    product: bool,
}
pub(super) struct ApplicationOwner {
    shared: Arc<api::Shared>,
    rx: mpsc::Receiver<api::Envelope>,
    queue: QueueReducer,
    edits: QueueEdits,
    pending_cause: Option<(u64, ActivationCause)>,
    remote: std::collections::BTreeMap<QueueEntryId, ResolvedRemoteSource>,
    failed: std::collections::BTreeSet<QueueEntryId>,
    bound_local: std::collections::BTreeMap<QueueEntryId, ResolvedLocalSource>,
    deferred: VecDeque<api::Envelope>,
    grant: Option<Grant>,
    revoke: Option<mpsc::Receiver<Result<Snapshot, RuntimeError>>>,
    pause: Option<(CommandId, bool)>,
    seeks: Vec<(CommandId, mpsc::Receiver<Result<Snapshot, RuntimeError>>)>,
    stops: Vec<CommandId>,
    shuts: Vec<CommandId>,
    stopping: bool,
    next_grant: u64,
    attempted_successor: Option<(u64, u64, u64, QueueEntryId)>,
    last_transport: liteplayer_core::PlaybackState,
    #[cfg(all(test, feature = "diagnostics"))]
    hide_terminal: bool,
}
/// Occurrences whose source failed since the last activation are skipped by
/// Next and automatic continuation; an explicit Play still retries them.
fn schedulable(
    entry: &QueueEntry,
    remote: &std::collections::BTreeMap<QueueEntryId, ResolvedRemoteSource>,
    failed: &std::collections::BTreeSet<QueueEntryId>,
) -> bool {
    !failed.contains(&entry.id)
        && (entry.remote_revision().is_none()
            || remote.get(&entry.id).is_some_and(|source| source.request.permitted()))
}

/// A failure that belongs to this local file, not to the output or owner.
fn local_source_fault(entry: &QueueEntry, error: RuntimeError) -> bool {
    entry.remote_revision().is_none()
        && matches!(error, RuntimeError::LocalSource(_) | RuntimeError::NoPlayableAudio)
}

fn native(entry: &QueueEntry) -> crate::SourceIdentity {
    crate::SourceIdentity {
        canonical: entry.canonical.bytes(),
        queue_entry: entry.id.bytes(),
        selected: entry.selected.bytes(),
        representation: entry.representation.bytes(),
    }
}
impl ApplicationOwner {
    pub(super) fn new(wire: api::Wire) -> Self {
        Self {
            shared: wire.shared,
            rx: wire.rx,
            queue: QueueReducer::default(),
            edits: QueueEdits::default(),
            pending_cause: None,
            remote: Default::default(),
            failed: Default::default(),
            bound_local: Default::default(),
            deferred: VecDeque::with_capacity(INGRESS_CAPACITY),
            grant: None,
            revoke: None,
            pause: None,
            seeks: Vec::with_capacity(INGRESS_CAPACITY),
            stops: vec![],
            shuts: vec![],
            stopping: false,
            next_grant: 0,
            attempted_successor: None,
            last_transport: liteplayer_core::PlaybackState::Closed,
            #[cfg(all(test, feature = "diagnostics"))]
            hide_terminal: false,
        }
    }
    fn unknown(&mut self, hub: &mut api::Hub, reason: UnknownReason) {
        self.edits.invalidate(EditRejection::Unknown);
        if self.queue.unknown.is_none() {
            self.queue.quarantine(reason);
            hub.event(EventKind::Unknown(reason));
        }
        let mut terminal = VecDeque::new();
        while let Some(e) = self.deferred.pop_front() {
            if matches!(
                e.message,
                api::Message::User(SessionCommand::Stop | SessionCommand::Shutdown)
            ) {
                terminal.push_back(e);
            } else {
                hub.resolve(e.id, CommandOutcome::Unknown(reason));
            }
        }
        self.deferred = terminal;
        if let Some(p) = self.queue.pending.as_ref().and_then(|p| p.command) {
            hub.resolve(p, CommandOutcome::Unknown(reason));
        }
    }
    fn snapshot(&mut self, c: &mut Control, hub: &mut api::Hub) {
        let s = c.snapshot();
        let fence = PlaybackFence::new(
            &self.queue,
            s.generation.map(|g| g.get()),
            s.media_epoch.map(|e| e.get()),
        );
        self.edits.sync(&fence);
        self.edits.refresh_waiting(&self.queue);
        let next_occurrence = self.queue.next_candidate_where(|entry| schedulable(entry, &self.remote, &self.failed)).map(|entry| entry.id);
        let accepted_current = s.facts_current
            && self.queue.accepted.as_ref().is_some_and(|a| {
                s.generation.is_some_and(|g| g.get() == a.generation)
                    && s.media_epoch.is_some_and(|e| e.get() == a.media_epoch)
            });
        let remote = s.http.map(|h| {
            let phase = if s.failure.is_some() {
                RemotePhase::Failed
            } else if matches!(
                s.state,
                PlaybackState::Ended | PlaybackState::Closed | PlaybackState::Shutdown
            ) && h.workers_joined == h.workers_created
            {
                RemotePhase::Retired
            } else if s.execution == ExecutionState::RefreshingSource
                || h.flow == liteplayer_http::SourceFlowState::Recovering
            {
                RemotePhase::Recovering
            } else if s.execution == ExecutionState::Rebuffering {
                RemotePhase::Buffering
            } else if s.execution == ExecutionState::Paused {
                RemotePhase::Paused
            } else if s.output.accepted_media_frames > 0 {
                RemotePhase::Playing
            } else if s.primed {
                RemotePhase::Priming
            } else if h.bytes_received > 0 {
                RemotePhase::Receiving
            } else {
                RemotePhase::Connecting
            };
            RemoteTransportSnapshot {
                phase,
                request_epoch: h.transport_epoch,
                request_attempt: h.request_attempt,
                buffered_bytes: h.buffered_bytes,
                rebuffer_count: s.rebuffer.count,
                recovery_attempts: h.recovery_attempts,
                refreshes: h.authorization_refreshes,
                live_workers: h.workers_created.saturating_sub(h.workers_joined),
                can_seek: s.capabilities.can_seek,
                failure: h.failure,
            }
        });
        if let Some(r) = remote {
            if hub.snapshot.remote.is_none_or(|old| {
                (
                    old.phase,
                    old.request_epoch,
                    old.request_attempt,
                    old.failure,
                ) != (r.phase, r.request_epoch, r.request_attempt, r.failure)
            }) {
                hub.event(EventKind::RemoteTransportChanged(r));
            }
        }
        if let Some(error) = s.failure {
            if hub.snapshot.failure != Some(error)
                || hub.snapshot.native_generation != s.generation.map(|g| g.get())
            {
                hub.event(EventKind::PlaybackFailed {
                    generation: s.generation.map(|g| g.get()),
                    error,
                });
            }
        }
        hub.snapshot = SessionSnapshot {
            queue_revision: self.queue.revision,
            repeat: self.queue.repeat,
            order: self.queue.entries.iter().map(|e| e.id).collect(),
            history: self.queue.history.clone(),
            next_occurrence,
            accepted: self.queue.accepted.clone(),
            pending: self.queue.pending.clone(),
            desired_paused: self.queue.desired_paused,
            transport: s.state,
            native_generation: s.generation.map(|g| g.get()),
            sequence: hub.sequence,
            retirement: Retirement::Active,
            unknown: self.queue.unknown,
            logical_exits: self.queue.exits,
            owner_thread: Some(std::thread::current().id()),
            successor_pending: self.grant.as_ref().map(|g| g.target.id),
            remote,
            failure: s.failure,
            output_lost: s.execution == ExecutionState::OutputLost,
            position: accepted_current
                .then_some(s.presentation)
                .flatten()
                .map(|p| p.media),
            duration: if accepted_current {
                s.capabilities.duration
            } else {
                liteplayer_core::DurationKnowledge::Unknown
            },
            can_seek: accepted_current && s.capabilities.can_seek,
            volume: s.volume,
            muted: s.muted,
            origins: self.edits.origins.clone(),
            current_origin: self
                .queue
                .accepted
                .as_ref()
                .map(|a| self.edits.origin(a.entry.id)),
            next_origin: next_occurrence.map(|id| self.edits.origin(id)),
            activation_cause: self.queue.accepted.as_ref().and(self.edits.activation),
            waiting_origins: self.edits.waiting.clone(),
            undo: self.edits.availability(&self.queue, &fence),
            undo_retained: self.edits.retained_occurrences(),
        };
    }
    fn open(
        &mut self,
        c: &mut Control,
        hub: &mut api::Hub,
        p: PendingOccurrence,
        cause: ActivationCause,
    ) {
        self.pending_cause = Some((p.intent, cause));
        let source = if p.entry.remote_revision().is_some() {
            match self.remote.get(&p.entry.id) {
                Some(r) if r.entry == p.entry => r.source(),
                _ => {
                    self.queue.pending = None;
                    if let Some(id) = p.command {
                        hub.resolve(
                            id,
                            CommandOutcome::Rejected(CommandRejection::Native(
                                RuntimeError::InvalidSource,
                            )),
                        );
                    }
                    return;
                }
            }
        } else if let Some(local) = self.bound_local.get(&p.entry.id) {
            if local.entry != p.entry {
                self.queue.pending = None;
                if let Some(id) = p.command {
                    hub.resolve(
                        id,
                        CommandOutcome::Rejected(CommandRejection::Native(
                            RuntimeError::InvalidSource,
                        )),
                    );
                }
                return;
            }
            local.source()
        } else {
            SourceSpec::AutomaticLocal(p.entry.local_path().to_path_buf())
        };
        #[cfg(all(test, feature = "diagnostics"))]
        crate::qualification::latency::note(
            "T4_authorized",
            p.command.map_or(0, |id| id.0),
            c.sessions_started.saturating_add(1),
        );
        let result = c.apply(PlaybackCommand::Open {
            source: SourceId::new(c.sessions_started.saturating_add(1)),
        });
        match result {
            Ok(()) => {
                let generation = c
                    .sessions
                    .player()
                    .generation()
                    .expect("accepted Open generation");
                #[cfg(all(test, feature = "diagnostics"))]
                crate::qualification::latency::note(
                    "generation_bound",
                    p.command.map_or(0, |id| id.0),
                    generation.get(),
                );
                self.queue.bind_open(p.intent, generation.get());
                c.pending = Some(source);
                hub.event(EventKind::SourceOpening {
                    command: p.command,
                    occurrence: p.entry.id,
                    generation: generation.get(),
                });
            }
            Err(e) => {
                self.queue.pending = None;
                if let Some(id) = p.command {
                    hub.resolve(id, CommandOutcome::Rejected(CommandRejection::Native(e)));
                }
            }
        }
    }
    fn observe(&mut self, c: &mut Control, hub: &mut api::Hub) {
        self.seeks.retain(|(id, rx)| {
            match rx.try_recv() {
                Ok(Ok(s)) => {
                    if let Some(a) = self.queue.accepted.as_mut()
                        && s.generation.is_some_and(|g| g.get() == a.generation)
                        && let Some(epoch) = s.media_epoch
                    {
                        a.media_epoch = epoch.get();
                    }
                    hub.resolve(*id, CommandOutcome::Completed);
                }
                Ok(Err(e)) => {
                    hub.resolve(*id, CommandOutcome::Rejected(CommandRejection::Native(e)))
                }
                Err(mpsc::TryRecvError::Disconnected) => hub.resolve(
                    *id,
                    CommandOutcome::Unknown(UnknownReason::LostNativeEvidence),
                ),
                Err(mpsc::TryRecvError::Empty) => return true,
            }
            false
        });
        let s = c.snapshot();
        let visible = {
            #[cfg(all(test, feature = "diagnostics"))]
            {
                !self.hide_terminal
            }
            #[cfg(not(all(test, feature = "diagnostics")))]
            {
                true
            }
        };
        if let Some(grant) = self.grant.as_mut() {
            if let Some(f) = s.prepared.successor.filter(|f| f.authority_id == grant.id) {
                grant.prepared.get_or_insert(f.prepared.id.get());
                if let Some(plan) = f.plan_id {
                    grant.plan.get_or_insert(plan);
                }
                if visible && f.state == crate::SuccessorState::Committed {
                    let correct = f.prepared.spec.expected.identity
                        == native(&grant.expected.entry)
                        && f.prepared.spec.expected.generation.get() == grant.expected.generation
                        && f.prepared.spec.expected.media_epoch.get() == grant.expected.media_epoch
                        && f.prepared.spec.expected.source_revision
                            == grant.expected.source_revision
                        && f.prepared.spec.target == native(&grant.target)
                        && grant.prepared == Some(f.prepared.id.get())
                        && grant.plan == f.plan_id
                        && f.new_generation == s.generation
                        && s.media_epoch.is_some();
                    let target = grant.target.clone();
                    let adopted = correct
                        && self
                            .queue
                            .adopt(
                                &grant.expected,
                                &target,
                                s.generation.map_or(0, |g| g.get()),
                                s.media_epoch.map_or(0, |e| e.get()),
                                grant.revision,
                            )
                            .is_ok();
                    if adopted {
                        self.edits.activation = Some(ActivationCause::AutomaticContinuation);
                        self.pending_cause = None;
                        self.edits.project_origins(&self.queue, &[]);
                        let generation = s.generation.unwrap().get();
                        hub.event(EventKind::NativeActivated {
                            occurrence: target.id,
                            generation,
                            output_epoch: s.output_epoch.map_or(0, |e| e.get()),
                        });
                        hub.event(EventKind::OccurrenceAdopted {
                            occurrence: target.id,
                            generation,
                        });
                        self.grant = None;
                    } else {
                        self.unknown(hub, UnknownReason::ContractMismatch);
                    }
                } else if visible && f.state == crate::SuccessorState::Revoked {
                    self.grant = None;
                }
            }
        }
        let revision = self
            .queue
            .pending
            .as_ref()
            .and_then(|p| p.entry.remote_revision())
            .unwrap_or(s.refresh.revision.max(1));
        let activation = self
            .queue
            .pending
            .as_ref()
            .and_then(|p| self.pending_cause.filter(|(intent, _)| *intent == p.intent))
            .map(|(_, cause)| cause);
        if s.facts_current
            && s.output.accepted_media_frames > 0
            && s.failure.is_none()
            && matches!(
                s.state,
                liteplayer_core::PlaybackState::Playing
                    | liteplayer_core::PlaybackState::Paused
                    | liteplayer_core::PlaybackState::Ended
            )
            && let (Some(g), Some(epoch)) = (s.generation, s.media_epoch)
            && let Some(command) = self.queue.activate(g.get(), epoch.get(), revision)
        {
            self.edits.activation = Some(activation.unwrap_or(ActivationCause::UnspecifiedLegacy));
            self.failed.clear();
            self.pending_cause = None;
            self.edits.project_origins(&self.queue, &[]);
            let entry = self.queue.accepted.as_ref().unwrap().entry.clone();
            hub.event(EventKind::NativeActivated {
                occurrence: entry.id,
                generation: g.get(),
                output_epoch: s.output_epoch.map_or(0, |e| e.get()),
            });
            #[cfg(all(test, feature = "diagnostics"))]
            crate::qualification::latency::note(
                "T12_occurrence_commit",
                command.map_or(0, |id| id.0),
                g.get(),
            );
            hub.event(EventKind::OccurrenceAdopted {
                occurrence: entry.id,
                generation: g.get(),
            });
            if let Some(id) = command {
                hub.resolve(id, CommandOutcome::Completed);
            }
            if matches!(
                c.execution,
                ExecutionState::Running | ExecutionState::Paused
            ) {
                let _ = c.bind_handoff(g, native(&entry));
            }
        }
        if let Some(error) = s.failure {
            self.edits.invalidate(EditRejection::PlaybackChanged);
            self.queue.desired_paused = false;
            if let Some((id, _)) = self.pause.take() {
                hub.resolve(
                    id,
                    CommandOutcome::Rejected(CommandRejection::Native(error)),
                );
            }
            if self.grant.is_some() {
                self.unknown(hub, UnknownReason::LostNativeEvidence);
            }
            if let Some(g) = s.generation {
                let failed_open = self
                    .queue
                    .pending
                    .as_ref()
                    .filter(|pending| pending.generation == Some(g.get()))
                    .map(|pending| {
                        let cause = self
                            .pending_cause
                            .filter(|(intent, _)| *intent == pending.intent)
                            .map(|(_, cause)| cause);
                        (pending.entry.clone(), cause)
                    });
                if let Some((entry, _)) = &failed_open
                    && (entry.remote_revision().is_some() || local_source_fault(entry, error))
                {
                    self.failed.insert(entry.id);
                }
                if let Some(id) = self.queue.fail_pending(g.get()) {
                    hub.resolve(id, CommandOutcome::Rejected(CommandRejection::Native(error)));
                }
                // A missing or unreadable local file is skipped when playback
                // continued by itself or the user asked for Next; an explicit
                // choice (Play, Previous) only reports the failure.
                let free = self.queue.unknown.is_none()
                    && self.grant.is_none()
                    && self.deferred.is_empty()
                    && !self.stopping;
                if free
                    && let Some((entry, Some(ActivationCause::AutomaticContinuation | ActivationCause::Next))) = &failed_open
                    && local_source_fault(entry, error)
                    && let Ok(Some(p)) = self.queue.skip_failed_open_where(|entry| schedulable(entry, &self.remote, &self.failed))
                {
                    self.open(c, hub, p, ActivationCause::AutomaticContinuation);
                } else if free
                    && failed_open.is_none()
                    && self.queue.pending.is_none()
                    && let Some(accepted) = self.queue.accepted.as_ref()
                    && accepted.generation == g.get()
                    && local_source_fault(&accepted.entry, error)
                {
                    // A decode error inside the playing file ends it like EOF.
                    let id = accepted.entry.id;
                    self.failed.insert(id);
                    if let Ok(Some(p)) = self.queue.ended_where(g.get(), |entry| schedulable(entry, &self.remote, &self.failed)) {
                        self.open(c, hub, p, ActivationCause::AutomaticContinuation);
                    }
                }
            }
        }
        if let Some((id, paused)) = self.pause {
            if s.execution
                == if paused {
                    ExecutionState::Paused
                } else {
                    ExecutionState::Running
                }
            {
                hub.resolve(id, CommandOutcome::Completed);
                self.pause = None;
            }
        }
        if self.stopping
            && s.state == liteplayer_core::PlaybackState::Closed
            && s.worker_done
            && s.output_epoch.is_none()
            && s.local_io_workers == 0
            && c.prepared.quiescent()
        {
            self.queue.stopped();
            self.failed.clear();
            self.edits.activation = None;
            self.edits.project_origins(&self.queue, &[]);
            self.stopping = false;
            for id in self.stops.drain(..) {
                hub.resolve(id, CommandOutcome::Completed);
            }
        }
        // Only matched current Native Ended can drive traversal. A commit has
        // already consumed A's logical exit before any command is evaluated.
        if self.queue.unknown.is_none()
            && self.grant.is_none()
            && self.deferred.is_empty()
            && !self.stopping
            && s.state == liteplayer_core::PlaybackState::Ended
            && s.facts_current
            && let Some(g) = s.generation
            && let Ok(Some(p)) = self.queue.ended_where(g.get(), |entry| schedulable(entry, &self.remote, &self.failed))
        {
            self.open(c, hub, p, ActivationCause::AutomaticContinuation);
        }
        if s.state != self.last_transport {
            hub.event(EventKind::TransportChanged(s.state));
            self.last_transport = s.state;
        }
    }
    fn source_for(&self, entry: &QueueEntry) -> Option<SessionSource> {
        if entry.remote_revision().is_some() {
            self.remote
                .get(&entry.id)
                .filter(|s| &s.entry == entry)
                .cloned()
                .map(SessionSource::Remote)
        } else if let Some(source) = self.bound_local.get(&entry.id) {
            (&source.entry == entry).then(|| SessionSource::BoundLocal(source.clone()))
        } else {
            Some(SessionSource::Local(entry.clone()))
        }
    }
    fn undo(
        &mut self,
        c: &mut Control,
        hub: &mut api::Hub,
        id: CommandId,
        revision: u64,
        token: CommandId,
    ) {
        let s = c.snapshot();
        let fence = PlaybackFence::new(
            &self.queue,
            s.generation.map(|g| g.get()),
            s.media_epoch.map(|e| e.get()),
        );
        self.edits.sync(&fence);
        let plan = match self.edits.prepare(&self.queue, &fence, token, revision) {
            Ok(plan) => plan,
            Err(error) => {
                hub.resolve(id, CommandOutcome::Rejected(CommandRejection::Edit(error)));
                return;
            }
        };
        if let Some(saved) = &plan.restore
            && let Some(SessionSource::Remote(source)) = &saved.source
            && self
                .remote
                .values()
                .map(|s| s.request.resource_bytes())
                .sum::<usize>()
                .checked_add(source.request.resource_bytes())
                .is_none_or(|n| n > crate::remote_session::MAX_RESOLVED_REQUEST_BYTES)
        {
            hub.resolve(
                id,
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::Capacity)),
            );
            return;
        }
        let result = match plan.mutation {
            UndoMutation::Reorder(order) => self
                .queue
                .apply(
                    id,
                    &SessionCommand::Reorder {
                        expected_revision: revision,
                        order,
                    },
                )
                .map(|_| ()),
            UndoMutation::Insert { entry, left, right } => self
                .queue
                .restore_waiting_occurrence(revision, entry, left, right),
            UndoMutation::Remove { ids, next_before } => {
                self.queue
                    .remove_waiting_insertions(revision, &ids, next_before)
            }
        };
        if let Err(error) = result {
            hub.resolve(id, CommandOutcome::Rejected(CommandRejection::Queue(error)));
            return;
        }
        let mut origins = vec![];
        if let Some(saved) = plan.restore {
            origins.push(OccurrenceOrigin {
                occurrence: saved.entry.id,
                origin: saved.origin,
            });
            match saved.source.expect("validated source retention") {
                SessionSource::BoundLocal(source) => {
                    self.bound_local.insert(saved.entry.id, source);
                }
                SessionSource::Remote(source) => {
                    self.remote.insert(saved.entry.id, source);
                }
                SessionSource::Local(_) => {}
            }
        }
        let live: std::collections::HashSet<_> = self.queue.entries.iter().map(|e| e.id).collect();
        self.bound_local.retain(|id, _| live.contains(id));
        self.remote.retain(|id, _| live.contains(id));
        self.edits.project_origins(&self.queue, &origins);
        self.edits.consumed(self.queue.revision);
        hub.event(EventKind::QueueChanged {
            revision: self.queue.revision,
        });
        hub.resolve(id, CommandOutcome::Completed);
    }
    fn ask_revoke(&mut self, c: &mut Control) {
        if self.revoke.is_none()
            && let Some(grant) = &self.grant
        {
            let (tx, rx) = mpsc::sync_channel(1);
            c.revoke_successor(grant.id, tx);
            self.revoke = Some(rx);
            c.ingress.wake.notify();
        }
    }
    fn execute(&mut self, c: &mut Control, hub: &mut api::Hub, e: api::Envelope) {
        if let api::Message::Undo {
            expected_revision,
            token,
        } = e.message
        {
            self.undo(c, hub, e.id, expected_revision, token);
            return;
        }
        if let api::Message::Seek(position) = e.message {
            if self.seeks.len() >= INGRESS_CAPACITY {
                hub.resolve(
                    e.id,
                    CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::QueueFull)),
                );
                return;
            }
            let (tx, rx) = mpsc::sync_channel(1);
            self.edits.invalidate(EditRejection::PlaybackChanged);
            c.prepared.cancel(false);
            c.seek_command(position, tx);
            self.seeks.push((e.id, rx));
            // Preflight rejection can already be in rx while Native is paused.
            c.ingress.wake.notify();
            return;
        }
        let mut updates = None;
        let mut origins = vec![];
        let mut insert_inverse = None;
        let command = match e.message {
            api::Message::User(command) => command,
            api::Message::ReplaceSources {
                expected_revision,
                sources,
                origins: supplied,
                undoable_insert,
            } => {
                let entries: Vec<_> = sources.iter().map(|s| s.entry().clone()).collect();
                if expected_revision != self.queue.revision {
                    hub.resolve(
                        e.id,
                        CommandOutcome::Rejected(CommandRejection::Queue(
                            QueueError::StaleRevision,
                        )),
                    );
                    return;
                }
                if let Err(error) = self.edits.validate_origins(&entries, &supplied) {
                    hub.resolve(
                        e.id,
                        CommandOutcome::Rejected(CommandRejection::Edit(error)),
                    );
                    return;
                }
                if undoable_insert {
                    match QueueEdits::insertion(&self.queue, &entries) {
                        Ok(inverse) => insert_inverse = Some(inverse),
                        Err(error) => {
                            hub.resolve(
                                e.id,
                                CommandOutcome::Rejected(CommandRejection::Edit(error)),
                            );
                            return;
                        }
                    }
                }
                origins = supplied;
                let mut remotes = std::collections::BTreeMap::new();
                let mut locals = std::collections::BTreeMap::new();
                for source in &sources {
                    match source {
                        SessionSource::Remote(r) => {
                            if self.remote.get(&r.entry.id).is_some_and(|old| {
                                old.entry != r.entry || !old.request.equivalent(&r.request)
                            }) {
                                hub.resolve(
                                    e.id,
                                    CommandOutcome::Rejected(CommandRejection::Queue(
                                        QueueError::IdentityReuse,
                                    )),
                                );
                                return;
                            }
                            remotes.insert(r.entry.id, r.clone());
                        }
                        SessionSource::BoundLocal(r) => {
                            if self.bound_local.get(&r.entry.id).is_some_and(|old| {
                                old.entry != r.entry || !old.file.equivalent(&r.file)
                            }) {
                                hub.resolve(
                                    e.id,
                                    CommandOutcome::Rejected(CommandRejection::Queue(
                                        QueueError::IdentityReuse,
                                    )),
                                );
                                return;
                            }
                            locals.insert(r.entry.id, r.clone());
                        }
                        SessionSource::Local(entry)
                            if entry.remote_revision().is_some()
                                || self.bound_local.contains_key(&entry.id) =>
                        {
                            hub.resolve(
                                e.id,
                                CommandOutcome::Rejected(CommandRejection::Native(
                                    RuntimeError::InvalidSource,
                                )),
                            );
                            return;
                        }
                        _ => {}
                    }
                }
                updates = Some((remotes, locals));
                SessionCommand::ReplaceQueue {
                    expected_revision,
                    entries,
                }
            }
            _ => {
                #[cfg(all(test, feature = "diagnostics"))]
                self.test_message(c, hub, e);
                return;
            }
        };
        let resume = matches!(command, SessionCommand::Resume);
        // Product Play is not native Resume once an instance has retired.
        // The reducer still selects the successor and validates every open.
        let command = if matches!(command, SessionCommand::Resume)
            && self.queue.pending.is_none()
            && !self.stopping
            && c.sessions.player().state() == PlaybackState::Failed
            && let Some(a) = &self.queue.accepted
            && self.queue.entry(a.entry.id).is_some()
        {
            // Play after a failure (lost audio server or output, damaged
            // file) reopens the current occurrence from its start.
            SessionCommand::PlayOccurrence {
                expected_revision: self.queue.revision,
                occurrence: a.entry.id,
            }
        } else if matches!(command, SessionCommand::Resume)
            && self.queue.pending.is_none()
            && !self.stopping
            && matches!(c.sessions.player().state(), PlaybackState::Closed | PlaybackState::Ended)
        {
            if self.queue.next_candidate_where(|entry| schedulable(entry, &self.remote, &self.failed)).is_some() {
                SessionCommand::Next
            } else if c.sessions.player().state() == PlaybackState::Ended
                && let Some(a) = &self.queue.accepted
                && self.queue.entry(a.entry.id).is_some_and(|entry| schedulable(entry, &self.remote, &self.failed))
            {
                SessionCommand::PlayOccurrence {
                    expected_revision: self.queue.revision,
                    occurrence: a.entry.id,
                }
            } else {
                SessionCommand::Next // an empty queue is the typed NoNext rejection
            }
        } else {
            command
        };
        let inverse = match &command {
            SessionCommand::RemoveOccurrence { occurrence, .. } => self.edits.removal(
                &self.queue,
                *occurrence,
                self.queue
                    .entry(*occurrence)
                    .and_then(|entry| self.source_for(entry)),
            ),
            SessionCommand::Reorder { order, .. } => QueueEdits::reorder(&self.queue, order),
            _ => insert_inverse,
        };
        let reduction = match self.queue.apply_with_availability(e.id, &command,
            |entry| schedulable(entry, &self.remote, &self.failed)) {
            Ok(r) => r,
            Err(error) => {
                hub.resolve(
                    e.id,
                    CommandOutcome::Rejected(CommandRejection::Queue(error)),
                );
                return;
            }
        };
        if let Some((remotes, locals)) = updates {
            self.remote = remotes;
            self.bound_local = locals;
        }
        if reduction.queue_changed {
            let live: std::collections::HashSet<_> = self.queue.entries.iter().map(|e| e.id).collect();
            self.bound_local.retain(|id, _| live.contains(id));
            self.remote.retain(|id, _| live.contains(id));
            self.failed.retain(|id| live.contains(id));
        }
        if let Some(old) = reduction.superseded {
            hub.resolve(old, CommandOutcome::Superseded { by: e.id });
        }
        if reduction.queue_changed {
            self.edits.project_origins(&self.queue, &origins);
            let s = c.snapshot();
            let fence = PlaybackFence::new(
                &self.queue,
                s.generation.map(|g| g.get()),
                s.media_epoch.map(|e| e.get()),
            );
            match inverse {
                Some(inverse) => self.edits.push(e.id, self.queue.revision, fence, inverse),
                None => self.edits.invalidate(EditRejection::NotUndoableEdit),
            }
            hub.event(EventKind::QueueChanged {
                revision: self.queue.revision,
            });
        }
        match reduction.effect {
            Effect::None => hub.resolve(e.id, CommandOutcome::Completed),
            Effect::Open(p) => {
                self.edits.invalidate(EditRejection::PlaybackChanged);
                if let Some((old, _)) = self.pause.take() {
                    hub.resolve(old, CommandOutcome::Superseded { by: e.id });
                }
                for old in self.stops.drain(..) {
                    hub.resolve(old, CommandOutcome::Superseded { by: e.id });
                }
                self.stopping = false;
                let cause = match command {
                    SessionCommand::Previous => ActivationCause::Previous,
                    SessionCommand::Next => ActivationCause::Next,
                    _ if resume => ActivationCause::Replay,
                    _ => ActivationCause::PlayNow,
                };
                self.open(c, hub, p, cause);
            }
            Effect::Pause(value) => {
                if let Some((old, _)) = self.pause.take() {
                    hub.resolve(old, CommandOutcome::Superseded { by: e.id });
                }
                // A committed terminal drain owns the endpoint already. Do
                // not send a pause/resume intent to that retiring instance;
                // normal matched Ended processing will finish/advance it.
                let draining = c.failure.is_none()
                    && c.sessions.player().state() == PlaybackState::Playing
                    && c.sessions.current().is_some_and(|s| {
                        s.phase() == liteplayer_engine::SessionPhase::Draining
                    });
                if draining || (value && c.sessions.player().state() == PlaybackState::Ended) {
                    self.queue.desired_paused = false;
                    hub.resolve(e.id, CommandOutcome::Completed);
                    return;
                }
                match c.intent(value) {
                    Ok(()) => {
                        self.pause = Some((e.id, value));
                        // Idempotent Pause/Resume may already be satisfied and
                        // produce no new native or media event.
                        c.ingress.wake.notify();
                    }
                    Err(error) => {
                        self.queue.desired_paused = c.desired_pause;
                        hub.resolve(
                            e.id,
                            CommandOutcome::Rejected(CommandRejection::Native(error)),
                        );
                    }
                }
            }
            Effect::Stop => {
                self.edits.invalidate(EditRejection::PlaybackChanged);
                if let Some((old, _)) = self.pause.take() {
                    hub.resolve(old, CommandOutcome::Superseded { by: e.id });
                }
                c.pending = None;
                match c.apply(PlaybackCommand::Stop) {
                    Ok(()) => {
                        self.stopping = true;
                        if matches!(command, SessionCommand::Stop) {
                            self.stops.push(e.id);
                        } else {
                            hub.resolve(e.id, CommandOutcome::Completed);
                        }
                    }
                    Err(error) => hub.resolve(
                        e.id,
                        CommandOutcome::Rejected(CommandRejection::Native(error)),
                    ),
                }
            }
            Effect::Shutdown => {
                self.edits.invalidate(EditRejection::PlaybackChanged);
                self.shuts.push(e.id);
                c.ingress.shutdown.store(true, Ordering::Release);
                if self.grant.is_some() {
                    self.unknown(hub, UnknownReason::LostNativeEvidence);
                }
                let _ = c.shutdown();
            }
        }
    }
    pub(super) fn tick(&mut self, c: &mut Control) {
        let shared = self.shared.clone();
        let mut hub = shared.hub.lock().unwrap();
        self.observe(c, &mut hub);
        if let Some(receipt) = &self.revoke {
            match receipt.try_recv() {
                Ok(Ok(_)) => {
                    self.revoke = None;
                }
                Ok(Err(_)) | Err(mpsc::TryRecvError::Disconnected) => {
                    self.revoke = None;
                    if self.grant.is_some() {
                        self.unknown(&mut hub, UnknownReason::LostNativeEvidence);
                    }
                }
                Err(mpsc::TryRecvError::Empty) => {}
            }
        }
        let sticky = c.ingress.shutdown.load(Ordering::Acquire);
        if sticky {
            self.edits.invalidate(EditRejection::PlaybackChanged);
            if let Some(cell) = hub.shutdown.as_ref()
                && cell.state.lock().unwrap().accepted_sequence.is_none()
                && !hub.exhausted
                && hub.sequence < u64::MAX
            {
                let cell = cell.clone();
                let seq = hub.event(EventKind::CommandAccepted(CommandId(u64::MAX)));
                cell.accept(seq);
            }
            if self.queue.unknown.is_none() && self.grant.as_ref().is_some_and(|grant| grant.product) {
                self.ask_revoke(c);
                self.snapshot(c, &mut hub);
                return;
            }
            if self.grant.is_some() {
                self.unknown(&mut hub, UnknownReason::LostNativeEvidence);
            }
            if !self.queue.closing {
                let _ = self
                    .queue
                    .apply(CommandId(u64::MAX), &SessionCommand::Shutdown);
            }
            for _ in 0..INGRESS_CAPACITY {
                if let Ok(e) = self.rx.try_recv() {
                    hub.resolve(
                        e.id,
                        CommandOutcome::Rejected(CommandRejection::Queue(QueueError::Closed)),
                    );
                } else {
                    break;
                }
            }
            while let Some(e) = self.deferred.pop_front() {
                hub.resolve(
                    e.id,
                    CommandOutcome::Unknown(UnknownReason::LostNativeEvidence),
                );
            }
            let _ = c.shutdown();
            self.snapshot(c, &mut hub);
            return;
        }
        if self.queue.unknown.is_some() || (self.grant.is_none() && self.revoke.is_none()) {
            while let Some(e) = self.deferred.pop_front() {
                self.execute(c, &mut hub, e);
            }
        }
        for _ in 0..INGRESS_CAPACITY {
            let Ok(e) = self.rx.try_recv() else {
                break;
            };
            if !hub.accept(e.id) {
                continue;
            }
            let musical = match &e.message {
                api::Message::User(SessionCommand::Pause | SessionCommand::Resume) => false,
                #[cfg(all(test, feature = "diagnostics"))]
                api::Message::LoseTerminalEvidence
                | api::Message::ArmSuccessor
                | api::Message::CommitSuccessor => false,
                _ => true,
            };
            if self.queue.unknown.is_some()
                && !matches!(
                    e.message,
                    api::Message::User(SessionCommand::Stop | SessionCommand::Shutdown)
                )
            {
                hub.resolve(
                    e.id,
                    CommandOutcome::Rejected(CommandRejection::Queue(QueueError::Unknown)),
                );
                continue;
            }
            if self.grant.is_some() && musical && self.queue.unknown.is_none() {
                self.deferred.push_back(e);
                self.ask_revoke(c);
            } else {
                self.execute(c, &mut hub, e);
            }
        }
        if self.grant.is_none() && self.revoke.is_none() && self.deferred.is_empty() {
            self.prepare_library_successor(c);
        }
        if self.grant.as_ref().is_some_and(|g| g.auto_commit) {
            self.progress_prepared(c);
        }
        self.snapshot(c, &mut hub);
    }
    fn prepare_library_successor(&mut self, c: &mut Control) {
        use liteplayer_core::DurationKnowledge;
        if self.queue.unknown.is_some() || self.queue.pending.is_some() || self.stopping {
            return;
        }
        let snapshot = c.snapshot();
        let (Some(accepted), Some(target), Some(expected), Some(position), DurationKnowledge::Exact(duration)) = (
            self.queue.accepted.clone(), self.queue.eof_candidate(), snapshot.prepared.active,
            snapshot.presentation, snapshot.capabilities.duration,
        ) else { return };
        if snapshot.state != PlaybackState::Playing
            || !snapshot.facts_current || snapshot.failure.is_some()
            || duration.as_nanos().saturating_sub(position.media.as_nanos()) > 8_000_000_000
            || expected.generation.get() != accepted.generation
            || expected.media_epoch.get() != accepted.media_epoch
            || expected.identity != native(&accepted.entry)
        {
            return;
        }
        let Some(SessionSource::BoundLocal(source)) = self.source_for(&target) else { return };
        let attempt = (accepted.generation, accepted.media_epoch, self.queue.revision, target.id);
        if self.attempted_successor == Some(attempt) { return; }
        self.attempted_successor = Some(attempt);
        let Some(id) = self.next_grant.checked_add(1) else { return };
        self.next_grant = id;
        if c.prepare_successor(id, source.source(), crate::PreparationSpec {
            expected,
            target: native(&target),
            semantics: crate::PreparationTarget::Successor,
            alignment: crate::AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        }).is_ok() {
            self.grant = Some(Grant {
                id,
                expected: accepted,
                target,
                revision: self.queue.revision,
                prepared: None,
                plan: None,
                auto_commit: true,
                product: true,
            });
            c.ingress.wake.notify();
        }
    }

    pub(super) fn finish(&mut self, c: &mut Control, final_native: &Snapshot) {
        let shared = self.shared.clone();
        let mut hub = shared.hub.lock().unwrap();
        self.observe(c, &mut hub);
        if self.grant.is_some() {
            self.unknown(&mut hub, UnknownReason::LostNativeEvidence);
        }
        let quiescent = final_native.worker_done
            && final_native.local_io_workers == 0
            && final_native.output_epoch.is_none()
            && c.prepared.quiescent();
        let ids: Vec<_> = hub.live.keys().copied().collect();
        for id in ids {
            let terminal = self.shuts.contains(&id) || self.stops.contains(&id);
            hub.resolve(
                id,
                if terminal && quiescent {
                    CommandOutcome::Completed
                } else {
                    CommandOutcome::Unknown(UnknownReason::LostNativeEvidence)
                },
            );
        }
        self.queue.stopped();
        self.edits.invalidate(EditRejection::PlaybackChanged);
        self.edits.activation = None;
        self.snapshot(c, &mut hub);
        hub.snapshot.retirement = if quiescent {
            Retirement::Quiescent
        } else {
            Retirement::Unknown
        };
        hub.event(EventKind::Retired);
        hub.snapshot.sequence = hub.sequence;
        if let Some(cell) = hub.shutdown.take() {
            if cell.state.lock().unwrap().outcome.is_none() {
                let outcome = if quiescent {
                    CommandOutcome::Completed
                } else {
                    CommandOutcome::Unknown(UnknownReason::RetirementUnconfirmed)
                };
                cell.resolve(outcome);
                hub.event(EventKind::CommandResolved {
                    command: CommandId(u64::MAX),
                    outcome,
                });
            }
        }
        hub.finished = true;
    }

    #[cfg(all(test, feature = "diagnostics"))]
    fn test_message(&mut self, c: &mut Control, hub: &mut api::Hub, e: api::Envelope) {
        let result = match e.message {
            api::Message::PrepareSuccessor { commit } => {
                if self.grant.is_some() || self.queue.pending.is_some() {
                    Err(RuntimeError::Protocol)
                } else if let (Some(a), Some(target)) =
                    (self.queue.accepted.clone(), self.queue.eof_candidate())
                {
                    self.next_grant += 1;
                    let id = self.next_grant;
                    let s = c.snapshot();
                    let expected = s.prepared.active.ok_or(RuntimeError::Protocol);
                    match expected {
                        Ok(_)
                            if target.remote_revision().is_some()
                                || self.bound_local.contains_key(&target.id) =>
                        {
                            Err(RuntimeError::InvalidSource)
                        }
                        Ok(expected) => c
                            .prepare_successor(
                                id,
                                SourceSpec::AutomaticLocal(target.local_path().to_path_buf()),
                                crate::PreparationSpec {
                                    expected,
                                    target: native(&target),
                                    semantics: crate::PreparationTarget::Successor,
                                    alignment: crate::AlignmentConfidence::ExactTimeline,
                                    prefill_frames: 2048,
                                },
                            )
                            .map(|()| {
                                self.grant = Some(Grant {
                                    id,
                                    expected: a,
                                    target,
                                    revision: self.queue.revision,
                                    prepared: None,
                                    plan: None,
                                    auto_commit: commit,
                                    product: false,
                                });
                            }),
                        Err(e) => Err(e),
                    }
                } else {
                    Err(RuntimeError::InvalidSource)
                }
            }
            api::Message::ArmSuccessor => self.arm(c),
            api::Message::CommitSuccessor => self.commit(c),
            api::Message::LoseTerminalEvidence => {
                self.hide_terminal = true;
                Ok(())
            }
            _ => Err(RuntimeError::Protocol),
        };
        if result.is_ok() {
            c.ingress.wake.notify();
        }
        hub.resolve(
            e.id,
            match result {
                Ok(()) => CommandOutcome::Completed,
                Err(error) => CommandOutcome::Rejected(CommandRejection::Native(error)),
            },
        );
    }
    fn arm(&mut self, c: &mut Control) -> Result<(), RuntimeError> {
        let s = c.snapshot();
        let id = s.prepared.source_id.ok_or(RuntimeError::Protocol)?;
        c.arm_handoff(id, crate::HandoffBoundary::ActiveTerminal)?;
        let plan = c.snapshot().prepared.plan_id;
        if let Some(g) = self.grant.as_mut() {
            g.prepared = Some(id);
            g.plan = plan;
        }
        Ok(())
    }
    fn commit(&mut self, c: &mut Control) -> Result<(), RuntimeError> {
        c.commit_handoff(
            self.grant
                .as_ref()
                .and_then(|g| g.plan)
                .ok_or(RuntimeError::Protocol)?,
        )
    }
    fn progress_prepared(&mut self, c: &mut Control) {
        let s = c.snapshot();
        if s.prepared.state == crate::PreparedState::Ready {
            if self.arm(c).is_ok() {
                c.ingress.wake.notify();
            }
        }
        let s = c.snapshot();
        if s.prepared.state == crate::PreparedState::Armed && !s.prepared.commit_requested {
            if self.commit(c).is_ok() {
                c.ingress.wake.notify();
            }
        }
    }
}
impl Control {
    pub(super) fn application_tick(&mut self) {
        if let Some(mut owner) = self.application.take() {
            owner.tick(self);
            self.application = Some(owner);
        }
    }
}
