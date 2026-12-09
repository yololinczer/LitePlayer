// Frozen NUI-02B1 dirty-tree reference for NUI-02C differential tests.
#![allow(dead_code)]
//! Pure, deterministic queue/product reducer. Called only by the control owner.
use crate::types::*;
use std::collections::BTreeSet;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueueReducer {
    pub revision: u64,
    pub entries: Vec<QueueEntry>,
    pub accepted: Option<AcceptedOccurrence>,
    pub pending: Option<PendingOccurrence>,
    pub desired_paused: bool,
    pub repeat: RepeatMode,
    pub closing: bool,
    pub unknown: Option<UnknownReason>,
    /// UX-Q01 playback history: ids of occurrences that stopped being the
    /// accepted entry because navigation/EOF targeted a different entry.
    /// Older ids are dropped beyond `MAX_QUEUE`; otherwise this grows
    /// unbounded over an infinite session.
    pub history: Vec<QueueEntryId>,
    pub exits: u64,
    last_exit: u64,
    intent: u64,
    detached_next: Option<QueueEntryId>,
}
#[derive(Debug, PartialEq, Eq)]
pub enum Effect {
    None,
    Open(PendingOccurrence),
    Pause(bool),
    Stop,
    Shutdown,
}
#[derive(Debug, PartialEq, Eq)]
pub struct Reduction {
    pub effect: Effect,
    pub superseded: Option<CommandId>,
    pub queue_changed: bool,
}
impl Default for QueueReducer {
    fn default() -> Self {
        Self {
            revision: 0,
            entries: vec![],
            accepted: None,
            pending: None,
            desired_paused: false,
            repeat: RepeatMode::Off,
            closing: false,
            unknown: None,
            history: vec![],
            exits: 0,
            last_exit: 0,
            intent: 0,
            detached_next: None,
        }
    }
}
impl QueueReducer {
    pub fn entry(&self, id: QueueEntryId) -> Option<&QueueEntry> {
        self.entries.iter().find(|e| e.id == id)
    }
    /// UX-Q01: record that the accepted occurrence exits because navigation
    /// targets a different entry. Adjacent duplicates collapse so rapid
    /// navigation before native acceptance cannot grow history. Bounded.
    fn record_exit(&mut self) {
        if let Some(a) = &self.accepted {
            let id = a.entry.id;
            // A detached accepted entry (removed from the queue) cannot be
            // reopened later, so it must never enter history.
            if self.entry(id).is_some() && self.history.last() != Some(&id) {
                self.history.push(id);
                if self.history.len() > MAX_QUEUE {
                    self.history.remove(0);
                }
            }
        }
    }
    fn check_revision(&self, revision: u64) -> Result<(), QueueError> {
        if revision == self.revision {
            Ok(())
        } else {
            Err(QueueError::StaleRevision)
        }
    }
    fn bump(&mut self) -> Result<(), QueueError> {
        self.revision = self
            .revision
            .checked_add(1)
            .ok_or(QueueError::CounterExhausted)?;
        Ok(())
    }
    pub fn next_candidate(&self) -> Option<QueueEntry> {
        let reference = self
            .pending
            .as_ref()
            .map(|p| p.entry.id)
            .or_else(|| self.accepted.as_ref().map(|a| a.entry.id));
        if let Some(id) = reference {
            if let Some(pos) = self.entries.iter().position(|e| e.id == id) {
                return self.entries.get(pos + 1).cloned();
            }
            return self.detached_next.and_then(|id| self.entry(id)).cloned();
        }
        self.entries.first().cloned()
    }
    fn exit(&mut self, generation: u64) -> bool {
        if generation <= self.last_exit {
            return false;
        }
        self.last_exit = generation;
        self.exits += 1;
        true
    }
    fn begin(
        &mut self,
        entry: QueueEntry,
        command: Option<CommandId>,
    ) -> Result<Reduction, QueueError> {
        if self.accepted.as_ref().is_some_and(|a| a.entry.id != entry.id) {
            self.record_exit();
        }
        self.begin_unrecorded(entry, command)
    }
    /// UX-Q01.1: Previous walks back through the history. The track the user
    /// is leaving must NOT re-enter history: it stays forward and reachable
    /// through the queue order (`next_candidate`), so consecutive Previous
    /// presses walk strictly back (C → B → A) with no ping-pong.
    fn begin_unrecorded(
        &mut self,
        entry: QueueEntry,
        command: Option<CommandId>,
    ) -> Result<Reduction, QueueError> {
        let next = self
            .intent
            .checked_add(1)
            .ok_or(QueueError::CounterExhausted)?;
        let superseded = self.pending.as_ref().and_then(|p| p.command);
        if let Some(a) = &self.accepted {
            self.exit(a.generation);
        }
        self.intent = next;
        self.desired_paused = false; // explicit Play/Next starts the selected source
        let pending = PendingOccurrence {
            entry,
            command,
            intent: next,
            generation: None,
        };
        self.pending = Some(pending.clone());
        Ok(Reduction {
            effect: Effect::Open(pending),
            superseded,
            queue_changed: false,
        })
    }
    /// Validate on a clone so every error is atomic, including counter exhaustion.
    pub fn apply(
        &mut self,
        id: CommandId,
        command: &SessionCommand,
    ) -> Result<Reduction, QueueError> {
        let mut next = self.clone();
        let reduction = next.reduce(id, command)?;
        *self = next;
        Ok(reduction)
    }
    fn reduce(&mut self, id: CommandId, command: &SessionCommand) -> Result<Reduction, QueueError> {
        if self.closing && !matches!(command, SessionCommand::Shutdown) {
            return Err(QueueError::Closed);
        }
        if self.unknown.is_some() && !command.is_terminal() {
            return Err(QueueError::Unknown);
        }
        let mut reduction = Reduction {
            effect: Effect::None,
            superseded: None,
            queue_changed: false,
        };
        match command {
            SessionCommand::ReplaceQueue {
                expected_revision,
                entries,
            } => {
                self.check_revision(*expected_revision)?;
                if entries.len() > MAX_QUEUE {
                    return Err(QueueError::Capacity);
                }
                let mut ids = BTreeSet::new();
                for entry in entries {
                    if !ids.insert(entry.id) {
                        return Err(QueueError::DuplicateOccurrence);
                    }
                    let previous = self
                        .entry(entry.id)
                        .or_else(|| {
                            self.accepted
                                .as_ref()
                                .filter(|a| a.entry.id == entry.id)
                                .map(|a| &a.entry)
                        })
                        .or_else(|| {
                            self.pending
                                .as_ref()
                                .filter(|p| p.entry.id == entry.id)
                                .map(|p| &p.entry)
                        });
                    if previous.is_some_and(|e| e != entry) {
                        return Err(QueueError::IdentityReuse);
                    }
                }
                self.bump()?;
                self.entries = entries.clone();
                if let Some(a) = self.accepted.as_mut() {
                    a.detached = !self.entries.iter().any(|e| e.id == a.entry.id);
                    if a.detached {
                        self.detached_next = self.entries.first().map(|e| e.id);
                    }
                }
                if self
                    .pending
                    .as_ref()
                    .is_some_and(|p| self.entry(p.entry.id).is_none())
                {
                    reduction.superseded = self.pending.take().and_then(|p| p.command);
                    reduction.effect = Effect::Stop;
                }
                reduction.queue_changed = true;
            }
            SessionCommand::PlayOccurrence {
                expected_revision,
                occurrence,
            } => {
                self.check_revision(*expected_revision)?;
                return self.begin(
                    self.entry(*occurrence)
                        .cloned()
                        .ok_or(QueueError::MissingOccurrence)?,
                    Some(id),
                );
            }
            SessionCommand::SetRepeat(_) => panic!("repeat is outside the frozen reference contract"),
            SessionCommand::Next => {
                return self.begin(self.next_candidate().ok_or(QueueError::NoNext)?, Some(id));
            }
            SessionCommand::Previous => {
                // Walk the history Newest-first to the most recent entry that
                // still exists as a live queue occurrence. Entries removed
                // from the queue cannot be reopened by the native owner
                // (activate requires a live occurrence), so they are dropped.
                // Atomic: it all happens on the validation clone in `apply`.
                let mut target = None;
                while let Some(id) = self.history.pop() {
                    if let Some(entry) = self.entry(id).cloned() {
                        target = Some(entry);
                        break;
                    }
                }
                return self.begin_unrecorded(target.ok_or(QueueError::NoPrevious)?, Some(id));
            }
            SessionCommand::RemoveOccurrence {
                expected_revision,
                occurrence,
            } => {
                self.check_revision(*expected_revision)?;
                let pos = self
                    .entries
                    .iter()
                    .position(|e| e.id == *occurrence)
                    .ok_or(QueueError::MissingOccurrence)?;
                let next = self.entries.get(pos + 1).map(|e| e.id);
                self.bump()?;
                self.entries.remove(pos);
                if self.detached_next == Some(*occurrence) {
                    self.detached_next = next;
                }
                if let Some(a) = self.accepted.as_mut().filter(|a| a.entry.id == *occurrence) {
                    a.detached = true;
                    self.detached_next = next;
                }
                if self
                    .pending
                    .as_ref()
                    .is_some_and(|p| p.entry.id == *occurrence)
                {
                    reduction.superseded = self.pending.take().and_then(|p| p.command);
                    reduction.effect = Effect::Stop;
                }
                reduction.queue_changed = true;
            }
            SessionCommand::Reorder {
                expected_revision,
                order,
            } => {
                self.check_revision(*expected_revision)?;
                let ids: BTreeSet<_> = order.iter().copied().collect();
                if order.len() != self.entries.len()
                    || ids.len() != order.len()
                    || order.iter().any(|id| self.entry(*id).is_none())
                {
                    return Err(QueueError::InvalidOrder);
                }
                self.bump()?;
                self.entries = order
                    .iter()
                    .map(|id| self.entry(*id).unwrap().clone())
                    .collect();
                reduction.queue_changed = true;
            }
            SessionCommand::Pause => {
                self.desired_paused = true;
                reduction.effect = Effect::Pause(true);
            }
            SessionCommand::Resume => {
                self.desired_paused = false;
                reduction.effect = Effect::Pause(false);
            }
            SessionCommand::Stop | SessionCommand::Shutdown => {
                reduction.superseded = self.pending.take().and_then(|p| p.command);
                if let Some(a) = &self.accepted {
                    self.exit(a.generation);
                }
                self.desired_paused = false;
                if matches!(command, SessionCommand::Shutdown) {
                    self.closing = true;
                    reduction.effect = Effect::Shutdown;
                } else {
                    reduction.effect = Effect::Stop;
                }
            }
        }
        Ok(reduction)
    }
    /// Anchored inverse of a waiting removal. Unlike ReplaceQueue, this keeps
    /// the detached continuation cursor and never changes playback/history.
    pub fn restore_waiting_occurrence(
        &mut self,
        expected_revision: u64,
        entry: QueueEntry,
        left: Option<QueueEntryId>,
        right: Option<QueueEntryId>,
    ) -> Result<(), QueueError> {
        self.check_revision(expected_revision)?;
        if self.closing {
            return Err(QueueError::Closed);
        }
        if self.unknown.is_some() {
            return Err(QueueError::Unknown);
        }
        if self.entries.len() >= MAX_QUEUE {
            return Err(QueueError::Capacity);
        }
        if self.entry(entry.id).is_some()
            || self
                .accepted
                .as_ref()
                .is_some_and(|a| a.entry.id == entry.id)
            || self
                .pending
                .as_ref()
                .is_some_and(|p| p.entry.id == entry.id)
            || self.history.contains(&entry.id)
        {
            return Err(QueueError::DuplicateOccurrence);
        }
        let pos = match left {
            Some(id) => {
                self.entries
                    .iter()
                    .position(|e| e.id == id)
                    .ok_or(QueueError::MissingOccurrence)?
                    + 1
            }
            None => 0,
        };
        if self.entries.get(pos).map(|e| e.id) != right {
            return Err(QueueError::InvalidOrder);
        }
        let reference = self
            .pending
            .as_ref()
            .map(|p| p.entry.id)
            .or_else(|| self.accepted.as_ref().map(|a| a.entry.id));
        let start = reference.map_or(0, |id| {
            self.entries
                .iter()
                .position(|e| e.id == id)
                .map(|i| i + 1)
                .unwrap_or_else(|| {
                    self.next_candidate()
                        .and_then(|e| self.entries.iter().position(|x| x.id == e.id))
                        .unwrap_or(self.entries.len())
                })
        });
        if pos < start {
            return Err(QueueError::InvalidOrder);
        }
        let mut next = self.clone();
        next.bump()?;
        if next.accepted.as_ref().is_some_and(|a| a.detached) && next.detached_next == right {
            next.detached_next = Some(entry.id);
        }
        next.entries.insert(pos, entry);
        *self = next;
        Ok(())
    }
    /// Inverse of a waiting insertion group, including its detached cursor
    /// effect. The clone is validation scratch, never retained as Undo data.
    pub fn remove_waiting_insertions(
        &mut self,
        expected_revision: u64,
        ids: &[QueueEntryId],
        next_before: Option<QueueEntryId>,
    ) -> Result<(), QueueError> {
        self.check_revision(expected_revision)?;
        if self.closing {
            return Err(QueueError::Closed);
        }
        if self.unknown.is_some() {
            return Err(QueueError::Unknown);
        }
        if ids.is_empty() || ids.len() > MAX_QUEUE {
            return Err(QueueError::InvalidOrder);
        }
        let reference = self
            .pending
            .as_ref()
            .map(|p| p.entry.id)
            .or_else(|| self.accepted.as_ref().map(|a| a.entry.id));
        let start = reference.map_or(0, |id| {
            self.entries
                .iter()
                .position(|e| e.id == id)
                .map(|i| i + 1)
                .unwrap_or_else(|| {
                    self.next_candidate()
                        .and_then(|e| self.entries.iter().position(|x| x.id == e.id))
                        .unwrap_or(self.entries.len())
                })
        });
        for id in ids {
            let pos = self
                .entries
                .iter()
                .position(|e| e.id == *id)
                .ok_or(QueueError::MissingOccurrence)?;
            if pos < start
                || self.history.contains(id)
                || self.accepted.as_ref().is_some_and(|a| a.entry.id == *id)
                || self.pending.as_ref().is_some_and(|p| p.entry.id == *id)
            {
                return Err(QueueError::InvalidOrder);
            }
        }
        if next_before.is_some_and(|id| self.entry(id).is_none() || ids.contains(&id)) {
            return Err(QueueError::MissingOccurrence);
        }
        let mut candidate = self.clone();
        for occurrence in ids {
            candidate.reduce(
                CommandId(0),
                &SessionCommand::RemoveOccurrence {
                    expected_revision: candidate.revision,
                    occurrence: *occurrence,
                },
            )?;
        }
        if candidate.accepted.as_ref().is_some_and(|a| a.detached) {
            candidate.detached_next = next_before;
        }
        *self = candidate;
        Ok(())
    }
    pub fn bind_open(&mut self, intent: u64, generation: u64) -> bool {
        if let Some(p) = self.pending.as_mut().filter(|p| p.intent == intent) {
            p.generation = Some(generation);
            true
        } else {
            false
        }
    }
    pub fn activate(
        &mut self,
        generation: u64,
        epoch: u64,
        revision: u64,
    ) -> Option<Option<CommandId>> {
        if self.unknown.is_some() {
            return None;
        }
        let p = self.pending.as_ref()?;
        if p.generation != Some(generation) || self.entry(p.entry.id) != Some(&p.entry) {
            return None;
        }
        let p = self.pending.take()?;
        self.accepted = Some(AcceptedOccurrence {
            entry: p.entry,
            generation,
            media_epoch: epoch,
            source_revision: revision,
            detached: false,
        });
        self.detached_next = None;
        Some(p.command)
    }
    pub fn fail_pending(&mut self, generation: u64) -> Option<CommandId> {
        if self
            .pending
            .as_ref()
            .is_some_and(|p| p.generation == Some(generation))
        {
            self.pending.take().and_then(|p| p.command)
        } else {
            None
        }
    }
    pub fn adopt(
        &mut self,
        expected: &AcceptedOccurrence,
        target: &QueueEntry,
        new_generation: u64,
        new_epoch: u64,
        queue_revision: u64,
    ) -> Result<(), QueueError> {
        if self.unknown.is_some()
            || self.pending.is_some()
            || self.revision != queue_revision
            || self.accepted.as_ref() != Some(expected)
            || self.next_candidate().as_ref() != Some(target)
            || new_generation
                != expected
                    .generation
                    .checked_add(1)
                    .ok_or(QueueError::CounterExhausted)?
            || new_epoch
                != expected
                    .media_epoch
                    .checked_add(1)
                    .ok_or(QueueError::CounterExhausted)?
        {
            return Err(QueueError::StaleRevision);
        }
        if !self.exit(expected.generation) {
            return Err(QueueError::StaleRevision);
        }
        self.record_exit();
        self.accepted = Some(AcceptedOccurrence {
            entry: target.clone(),
            generation: new_generation,
            media_epoch: new_epoch,
            source_revision: 1,
            detached: false,
        });
        Ok(())
    }
    pub fn ended(&mut self, generation: u64) -> Result<Option<PendingOccurrence>, QueueError> {
        if self.pending.is_some()
            || self
                .accepted
                .as_ref()
                .is_none_or(|a| a.generation != generation)
            || !self.exit(generation)
        {
            return Ok(None);
        }
        let Some(entry) = self.next_candidate() else {
            return Ok(None);
        };
        let effect = self.begin(entry, None)?.effect;
        Ok(match effect {
            Effect::Open(p) => Some(p),
            _ => None,
        })
    }
    pub fn stopped(&mut self) {
        self.accepted = None;
        self.pending = None;
        self.detached_next = None;
    }
    pub fn quarantine(&mut self, reason: UnknownReason) {
        self.unknown = Some(reason);
    }
}

