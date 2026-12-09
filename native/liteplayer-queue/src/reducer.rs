//! Pure, deterministic queue/product reducer. Called only by the control owner.
use crate::types::*;
use std::collections::{BTreeSet, HashMap};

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
        self.next_candidate_where(|_| true)
    }

    pub fn next_candidate_where(&self, mut available: impl FnMut(&QueueEntry) -> bool) -> Option<QueueEntry> {
        let reference = self
            .pending
            .as_ref()
            .map(|p| p.entry.id)
            .or_else(|| self.accepted.as_ref().map(|a| a.entry.id));
        let index_of = |id| self.entries.iter().position(|entry| entry.id == id);
        let start = reference.map_or(0, |id| index_of(id).map(|index| index + 1)
            .or_else(|| self.detached_next.and_then(index_of)).unwrap_or(self.entries.len()));
        self.entries[start..].iter().find(|entry| available(entry)).or_else(|| {
            (self.repeat == RepeatMode::All).then(|| self.entries[..start].iter().find(|entry| available(entry))).flatten()
        }).cloned()
    }

    pub fn eof_candidate(&self) -> Option<QueueEntry> {
        self.eof_candidate_where(|_| true)
    }

    fn eof_candidate_where(&self, mut available: impl FnMut(&QueueEntry) -> bool) -> Option<QueueEntry> {
        if self.repeat == RepeatMode::One && self.pending.is_none()
            && let Some(accepted) = &self.accepted
            && let Some(entry) = self.entry(accepted.entry.id)
            && available(entry)
        {
            return Some(entry.clone());
        }
        self.next_candidate_where(available)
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
        self.apply_with_availability(id, command, |_| true)
    }

    pub fn apply_with_availability(
        &mut self,
        id: CommandId,
        command: &SessionCommand,
        available: impl FnMut(&QueueEntry) -> bool,
    ) -> Result<Reduction, QueueError> {
        let mut next = self.clone();
        let reduction = next.reduce(id, command, available)?;
        *self = next;
        Ok(reduction)
    }
    fn reduce(&mut self, id: CommandId, command: &SessionCommand, available: impl FnMut(&QueueEntry) -> bool) -> Result<Reduction, QueueError> {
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
                let previous_entries: HashMap<_, _> =
                    self.entries.iter().map(|e| (e.id, e)).collect();
                let mut ids = BTreeSet::new();
                for entry in entries {
                    if !ids.insert(entry.id) {
                        return Err(QueueError::DuplicateOccurrence);
                    }
                    let previous = previous_entries
                        .get(&entry.id).copied()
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
            SessionCommand::SetRepeat(mode) => self.repeat = *mode,
            SessionCommand::Next => {
                return self.begin(self.next_candidate_where(available).ok_or(QueueError::NoNext)?, Some(id));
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
                if order.len() != self.entries.len() {
                    return Err(QueueError::InvalidOrder);
                }
                // Local validation index; removing also detects duplicate IDs.
                let mut entries: HashMap<_, _> =
                    self.entries.iter().map(|e| (e.id, e)).collect();
                let reordered = order
                    .iter()
                    .map(|id| entries.remove(id).cloned().ok_or(QueueError::InvalidOrder))
                    .collect::<Result<Vec<_>, _>>()?;
                self.bump()?;
                self.entries = reordered;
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
                |_| true,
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
            || self.eof_candidate().as_ref() != Some(target)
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
        if target.id != expected.entry.id { self.record_exit(); }
        self.accepted = Some(AcceptedOccurrence {
            entry: target.clone(),
            generation: new_generation,
            media_epoch: new_epoch,
            source_revision: 1,
            detached: false,
        });
        Ok(())
    }
    /// After a failed open, continue with the next available occurrence as
    /// Next would. The caller marks the failed occurrence unavailable first.
    pub fn skip_failed_open_where(
        &mut self,
        available: impl FnMut(&QueueEntry) -> bool,
    ) -> Result<Option<PendingOccurrence>, QueueError> {
        if self.pending.is_some() || self.unknown.is_some() || self.closing {
            return Ok(None);
        }
        let Some(entry) = self.next_candidate_where(available) else {
            return Ok(None);
        };
        Ok(match self.begin(entry, None)?.effect {
            Effect::Open(p) => Some(p),
            _ => None,
        })
    }
    pub fn ended(&mut self, generation: u64) -> Result<Option<PendingOccurrence>, QueueError> {
        self.ended_where(generation, |_| true)
    }

    pub fn ended_where(
        &mut self,
        generation: u64,
        available: impl FnMut(&QueueEntry) -> bool,
    ) -> Result<Option<PendingOccurrence>, QueueError> {
        if self.pending.is_some()
            || self
                .accepted
                .as_ref()
                .is_none_or(|a| a.generation != generation)
            || !self.exit(generation)
        {
            return Ok(None);
        }
        let Some(entry) = self.eof_candidate_where(available) else {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unavailable_waiting_occurrence_can_be_skipped_without_mutating_order() {
        let mut queue = ready_at(1);
        let second = queue.entries[1].id;
        let third = queue.entries[2].id;
        let allowed = |entry: &QueueEntry| entry.id != second;
        let order = queue.entries.clone();
        let reduction = queue.apply_with_availability(CommandId(90), &SessionCommand::Next, allowed).unwrap();
        assert!(matches!(reduction.effect, Effect::Open(pending) if pending.entry.id == third));
        assert_eq!(queue.entries, order);

        let mut queue = ready_at(1);
        let generation = queue.accepted.as_ref().unwrap().generation;
        assert_eq!(queue.ended_where(generation, allowed).unwrap().unwrap().entry.id, third);
        assert_eq!(queue.entries, order);
    }

    #[test]
    fn a_failed_open_continues_past_the_failed_occurrence() {
        let mut queue = ready_at(1);
        let second = queue.entries[1].id;
        let third = queue.entries[2].id;
        let order = queue.entries.clone();
        let Effect::Open(pending) = queue
            .apply(CommandId(90), &SessionCommand::Next)
            .unwrap()
            .effect
        else {
            panic!("Next opens");
        };
        assert_eq!(pending.entry.id, second);
        assert!(queue.bind_open(pending.intent, 7));
        // Pending blocks a skip until its failure is recorded.
        assert!(queue.skip_failed_open_where(|_| true).unwrap().is_none());
        assert_eq!(queue.fail_pending(7), Some(CommandId(90)));
        let next = queue
            .skip_failed_open_where(|entry| entry.id != second)
            .unwrap()
            .unwrap();
        assert_eq!((next.entry.id, next.command), (third, None));
        assert_eq!(queue.entries, order);
        // Nothing left to skip to: no open, no error.
        let mut queue = ready_at(3);
        let last = queue.accepted.as_ref().unwrap().entry.id;
        assert!(queue.skip_failed_open_where(|entry| entry.id == last).unwrap().is_none());
    }

    #[test]
    fn repeat_one_keeps_explicit_next_and_repeat_all_wraps_at_eof() {
        let mut queue = ready_at(1);
        let first = queue.entries[0].clone();
        let second = queue.entries[1].clone();
        queue.apply(CommandId(90), &SessionCommand::SetRepeat(RepeatMode::One)).unwrap();
        assert_eq!(queue.eof_candidate(), Some(first.clone()));
        assert_eq!(queue.next_candidate(), Some(second));
        let generation = queue.accepted.as_ref().unwrap().generation;
        assert_eq!(queue.ended(generation).unwrap().unwrap().entry.id, first.id);

        let mut queue = ready_at(3);
        let final_entry = queue.accepted.as_ref().unwrap().clone();
        assert!(queue.next_candidate().is_none());
        queue.apply(CommandId(91), &SessionCommand::SetRepeat(RepeatMode::All)).unwrap();
        assert_eq!(queue.next_candidate(), Some(first.clone()));
        assert_eq!(queue.ended(final_entry.generation).unwrap().unwrap().entry.id, first.id);
    }

    fn ready_at(index: u8) -> QueueReducer {
        let mut queue = QueueReducer::default();
        queue.apply(CommandId(1), &SessionCommand::ReplaceQueue {
            expected_revision: 0,
            entries: vec![entry(1), entry(2), entry(3)],
        }).unwrap();
        queue.apply(CommandId(2), &SessionCommand::PlayOccurrence {
            expected_revision: queue.revision,
            occurrence: entry(index).id,
        }).unwrap();
        queue.bind_open(queue.pending.as_ref().unwrap().intent, 1);
        assert!(queue.activate(1, 1, 1).is_some());
        queue
    }
    fn entry(n: u8) -> QueueEntry {
        QueueEntry::new(
            QueueEntryId::new([n; 16]).unwrap(),
            CanonicalId::new([1; 16]).unwrap(),
            SelectedSourceId::new([2; 32]).unwrap(),
            RepresentationId::new([3; 32]).unwrap(),
            "/fixture/same.m4a".into(),
        )
        .unwrap()
    }
    fn queue() -> QueueReducer {
        let mut q = QueueReducer::default();
        q.apply(
            CommandId(1),
            &SessionCommand::ReplaceQueue {
                expected_revision: 0,
                entries: vec![entry(1), entry(2), entry(3)],
            },
        )
        .unwrap();
        q
    }
    fn activate(q: &mut QueueReducer, id: u8, generation: u64) {
        q.apply(
            CommandId(generation + 10),
            &SessionCommand::PlayOccurrence {
                expected_revision: q.revision,
                occurrence: entry(id).id,
            },
        )
        .unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, generation);
        q.activate(generation, generation, 1).unwrap();
    }
    /// UX-Q01: replace the queue with `entries` preserving the existing
    /// operation, the way the adapter submits Play Now / Play Next / Add.
    /// UX-Q01.1 helper: apply a PlayOccurrence and drive it to acceptance,
    /// exactly like the native owner does (submit → bind_open → activate).
    fn accept(q: &mut QueueReducer, occurrence: &[u8; 16], generation: u64, id: CommandId) {
        q.apply(
            id,
            &SessionCommand::PlayOccurrence {
                expected_revision: q.revision,
                occurrence: QueueEntryId::new(*occurrence).unwrap(),
            },
        )
        .unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, generation);
        q.activate(generation, generation, 1).unwrap();
    }
    // -------- UX-Q01.1 adversarial verification -------- //
    /// Scenario A, case 1: A plays, B and C wait; the user Play Now's a NEW
    /// track X (adapter expresses this as ReplaceQueue with X at the head of
    /// the pending queue + PlayOccurrence). X must play immediately, Next
    /// must hand over to B and then C, nothing destroyed or reordered.
    #[test]
    fn ux_q01_1_scenario_a_play_now_new_occurrence_continues_into_waiting_queue() {
        let mut q = queue(); // [A=1, B=2, C=3]
        activate(&mut q, 1, 1);
        q = replace(q, vec![entry(1), entry(4), entry(2), entry(3)]);
        accept(&mut q, &[4; 16], 2, CommandId(60));
        assert_eq!(
            q.accepted.as_ref().unwrap().entry,
            entry(4),
            "X must start playing immediately"
        );
        assert_eq!(
            q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
            [entry(1).id, entry(4).id, entry(2).id, entry(3).id],
            "B and C stay, in order; the projection shows the real future order"
        );
        assert_eq!(
            q.next_candidate().map(|e| e.id),
            Some(entry(2).id),
            "Next after X must play B"
        );
        q.apply(CommandId(61), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 3);
        q.activate(3, 3, 1).unwrap();
        q.apply(CommandId(62), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(3), "then Next plays C");
    }
    /// Scenario A, case 2: X is an occurrence already waiting in the queue
    /// (e.g. [A, B, X, C]); the adapter moves it to the head of the pending
    /// queue (immediately after the accepted occurrence) and plays it. Only X
    /// changes position; B, C keep order/identity and remain reachable.
    #[test]
    fn ux_q01_1_scenario_a_play_now_existing_occurrence_moves_to_pending_head() {
        let x = QueueEntry::new(
            QueueEntryId::new([9; 16]).unwrap(),
            entry(4).canonical,
            entry(4).selected,
            entry(4).representation,
            "/fixture/x.m4a".into(),
        )
        .unwrap();
        let mut q = replace(queue(), vec![entry(1), entry(2), x.clone(), entry(3)]);
        activate(&mut q, 1, 1);
        // Adapter Play Now on an existing occurrence: explicit visible move.
        q = replace(
            q,
            vec![entry(1), x.clone(), entry(2), entry(3)],
        );
        q.apply(
            CommandId(63),
            &SessionCommand::PlayOccurrence {
                expected_revision: q.revision,
                occurrence: x.id,
            },
        )
        .unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, x, "X must play immediately");
        assert_eq!(
            q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
            [entry(1).id, x.id, entry(2).id, entry(3).id],
            "X occupies the front of the pending queue; no duplicate, no loss"
        );
        assert_eq!(
            q.next_candidate().map(|e| e.id),
            Some(entry(2).id),
            "Next after X must continue into B, then C"
        );
    }
    /// Scenario B: A → B → C played back to back; two Previous presses within
    /// the restart threshold must go C → B → A. The outgoing entry of a
    /// Previous must NOT re-enter history, otherwise it ping-pongs.
    #[test]
    fn ux_q01_1_scenario_b_consecutive_previous_walks_back_without_ping_pong() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        q.apply(CommandId(64), &SessionCommand::Next).unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        q.apply(CommandId(65), &SessionCommand::Next).unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 3);
        q.activate(3, 3, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(3));
        assert_eq!(q.history, vec![entry(1).id, entry(2).id]);
        // First Previous (within 3 s of C): back to B.
        q.apply(CommandId(66), &SessionCommand::Previous).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 4);
        q.activate(4, 4, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(2));
        assert_eq!(
            q.history,
            vec![entry(1).id],
            "Previous must not push the track it is leaving back onto history"
        );
        // Second Previous (still within 3 s): back to A — not back to C.
        q.apply(CommandId(67), &SessionCommand::Previous).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(1));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 5);
        q.activate(5, 5, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(1));
        // Then history is exhausted: deterministic rejection, no ping-pong.
        assert_eq!(
            q.apply(CommandId(68), &SessionCommand::Previous),
            Err(QueueError::NoPrevious)
        );
        // Forward path stays clear and predictable through the queue order.
        q.apply(CommandId(69), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
    }
    fn replace(mut q: QueueReducer, entries: Vec<QueueEntry>) -> QueueReducer {
        let id = CommandId(50);
        q.apply(
            id,
            &SessionCommand::ReplaceQueue {
                expected_revision: q.revision,
                entries,
            },
        )
        .unwrap();
        q
    }
    /// UX-Q01 regression 1: a Play Now started by a double-click on a track
    /// (authorize => append occurrence => PlayOccurrence) keeps the existing
    /// waiting queue, never reorders or destroys it, and moves the previous
    /// current track into history.
    #[test]
    fn ux_q01_play_now_preserves_queue_and_moves_previous_to_history() {
        // Play Now joins the head of the pending queue [.. X, B, C] while
        // entry(2) is accepted (the adapter expresses it exactly this way).
        let mut q = queue();
        activate(&mut q, 2, 1);
        q = replace(q, vec![entry(1), entry(2), entry(4), entry(3)]);
        q.apply(
            CommandId(51),
            &SessionCommand::PlayOccurrence {
                expected_revision: q.revision,
                occurrence: entry(4).id,
            },
        )
        .unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        assert_eq!(
            q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
            [entry(1).id, entry(2).id, entry(4).id, entry(3).id],
            "the waiting queue must survive a Play Now untouched"
        );
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(4));
        assert_eq!(
            q.next_candidate().map(|e| e.id),
            Some(entry(3).id),
            "Next continues into the tracks the user already queued"
        );
        assert_eq!(
            q.history,
            vec![entry(2).id],
            "the previous current track becomes reachable through history"
        );
    }
    /// UX-Q01 regression 2: Previous from history, and NoPrevious without
    /// history — rejected atomically, never an unpredictable action.
    #[test]
    fn ux_q01_previous_walks_history_and_rejects_without_it() {
        let mut q = queue();
        let before = q.clone();
        assert_eq!(
            q.apply(CommandId(52), &SessionCommand::Previous),
            Err(QueueError::NoPrevious)
        );
        assert_eq!(q, before, "no history: Previous is rejected atomically");
        // Play A, then Next to B, then Previous returns to A.
        activate(&mut q, 1, 1);
        q.apply(CommandId(53), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
        let reduction = q.apply(CommandId(54), &SessionCommand::Previous).unwrap();
        assert_eq!(reduction.superseded, Some(CommandId(53)));
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(1));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(1));
        // The forward path is kept clear: Next continues the queue order.
        q.apply(CommandId(55), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 3);
        q.activate(3, 3, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(2));
        // A history target that left the live queue is skipped, not replayed.
        q.apply(
            CommandId(56),
            &SessionCommand::RemoveOccurrence {
                expected_revision: q.revision,
                occurrence: entry(2).id,
            },
        )
        .unwrap();
        q.apply(CommandId(57), &SessionCommand::Previous).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(1));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 4);
        q.activate(4, 4, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(1));
        assert_eq!(
            q.history,
            vec![],
            "the removed history target must not linger"
        );
        // And afterwards there is nothing unpredictable left to do.
        assert_eq!(
            q.apply(CommandId(58), &SessionCommand::Previous),
            Err(QueueError::NoPrevious)
        );
    }
    /// UX-Q01 regression 3: EOF auto-advance (ended / gapless adopt) records
    /// history so Previous can return to the just-finished track.
    #[test]
    fn ux_q01_eof_and_adopt_record_history_and_next_continues_order() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        // EOF transition: begin(entry(2)) pushed entry(1) to history.
        let open = q.ended(1).unwrap().unwrap();
        assert_eq!(open.entry, entry(2));
        assert_eq!(q.history, vec![entry(1).id]);
        let token = open.intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        // Gapless commit path: adopt(entry(3)) also records history.
        let a = q.accepted.clone().unwrap();
        q.adopt(&a, &entry(3), 3, 3, q.revision).unwrap();
        assert_eq!(q.history, vec![entry(1).id, entry(2).id]);
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(3));
        // Previous as usual: back to the adopted track's predecessor.
        q.apply(CommandId(57), &SessionCommand::Previous).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(2));
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 4);
        q.activate(4, 4, 1).unwrap();
        // Clear way forward: Next continues through the existing queue order.
        q.apply(CommandId(58), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(3));
    }
    /// UX-Q01 regression 4/6: Play Next insertion via ReplaceQueue preserves
    /// order and intentional duplicate occurrences of the same canonical.
    #[test]
    fn ux_q01_play_next_insertion_preserves_order_and_duplicates() {
        let duplicate = QueueEntry::new(
            QueueEntryId::new([7; 16]).unwrap(),
            entry(1).canonical,
            entry(1).selected,
            entry(1).representation,
            "/fixture/same.m4a".into(),
        )
        .unwrap();
        let mut q = queue();
        activate(&mut q, 1, 1);
        // Play Next inserts right after the accepted occurrence.
        q = replace(q, vec![entry(1), duplicate.clone(), entry(2), entry(3)]);
        q.apply(
            CommandId(59),
            &SessionCommand::PlayOccurrence {
                expected_revision: q.revision,
                occurrence: duplicate.id,
            },
        )
        .unwrap();
        let token = q.pending.as_ref().unwrap().intent;
        q.bind_open(token, 2);
        q.activate(2, 2, 1).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, duplicate);
        assert_eq!(
            q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
            [entry(1).id, duplicate.id, entry(2).id, entry(3).id]
        );
        assert_eq!(
            q.next_candidate().map(|e| e.id),
            Some(entry(2).id),
            "Next after the duplicate continues the original order"
        );
        // A second instance of the same canonical remains a distinct occurrence.
        assert_ne!(entry(1).id, duplicate.id);
        assert_eq!(entry(1).local_path(), duplicate.local_path());
    }
    #[test]
    fn duplicates_are_occurrences_and_identity_reuse_is_atomic() {
        let mut q = queue();
        assert_eq!(q.entries[0].local_path(), q.entries[1].local_path());
        assert_ne!(q.entries[0].id, q.entries[1].id);
        let before = q.clone();
        assert_eq!(
            q.apply(
                CommandId(2),
                &SessionCommand::ReplaceQueue {
                    expected_revision: 1,
                    entries: vec![entry(1), entry(1)]
                }
            ),
            Err(QueueError::DuplicateOccurrence)
        );
        assert_eq!(q, before);
        activate(&mut q, 1, 1);
        let before = q.clone();
        let mut changed = entry(1);
        changed.canonical = CanonicalId::new([8; 16]).unwrap();
        assert_eq!(
            q.apply(
                CommandId(3),
                &SessionCommand::ReplaceQueue {
                    expected_revision: 1,
                    entries: vec![changed]
                }
            ),
            Err(QueueError::IdentityReuse)
        );
        assert_eq!(q, before);
    }
    #[test]
    fn remove_reorder_active_pending_and_stale_facts() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        let accepted = q.accepted.clone().unwrap();
        q.apply(
            CommandId(20),
            &SessionCommand::RemoveOccurrence {
                expected_revision: 1,
                occurrence: entry(1).id,
            },
        )
        .unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, accepted.entry);
        assert!(q.accepted.as_ref().unwrap().detached);
        q.apply(
            CommandId(21),
            &SessionCommand::Reorder {
                expected_revision: 2,
                order: vec![entry(3).id, entry(2).id],
            },
        )
        .unwrap();
        assert_eq!(q.next_candidate(), Some(entry(2)));
        q.apply(CommandId(22), &SessionCommand::Next).unwrap();
        let pending = q.pending.clone().unwrap();
        assert!(q.activate(9, 9, 1).is_none());
        assert_eq!(q.pending.as_ref(), Some(&pending));
        let reduction = q
            .apply(
                CommandId(23),
                &SessionCommand::RemoveOccurrence {
                    expected_revision: 3,
                    occurrence: entry(2).id,
                },
            )
            .unwrap();
        assert_eq!(reduction.superseded, Some(CommandId(22)));
        assert_eq!(reduction.effect, Effect::Stop);
        assert!(q.pending.is_none());
        assert_eq!(q.accepted.as_ref().unwrap().entry, accepted.entry);
    }
    #[test]
    fn pending_never_adopts_and_rapid_next_supersedes_navigation_intent() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        q.apply(CommandId(20), &SessionCommand::Next).unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(1));
        let reduction = q.apply(CommandId(21), &SessionCommand::Next).unwrap();
        assert_eq!(reduction.superseded, Some(CommandId(20)));
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(3));
        let intent = q.pending.as_ref().unwrap().intent;
        q.bind_open(intent, 3);
        assert_eq!(q.activate(2, 2, 1), None);
        assert_eq!(q.activate(3, 3, 1), Some(Some(CommandId(21))));
        assert_eq!(q.exits, 1);
    }
    #[test]
    fn commit_before_next_uses_b_and_ended_a_cannot_exit_b() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        let a = q.accepted.clone().unwrap();
        q.adopt(&a, &entry(2), 2, 2, 1).unwrap();
        assert!(q.ended(1).unwrap().is_none());
        q.apply(CommandId(20), &SessionCommand::Next).unwrap();
        assert_eq!(q.pending.as_ref().unwrap().entry, entry(3));
        assert_eq!(q.exits, 2);
    }
    #[test]
    fn unknown_does_not_fabricate_commit_and_terminal_operations_converge() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        let a = q.accepted.clone();
        q.quarantine(UnknownReason::LostNativeEvidence);
        assert_eq!(
            q.apply(CommandId(20), &SessionCommand::Next),
            Err(QueueError::Unknown)
        );
        assert_eq!(q.accepted, a);
        q.apply(CommandId(21), &SessionCommand::Stop).unwrap();
        assert_eq!(q.accepted, a);
        q.stopped();
        assert!(q.accepted.is_none());
        q.apply(CommandId(22), &SessionCommand::Shutdown).unwrap();
        assert_eq!(
            q.apply(CommandId(23), &SessionCommand::Resume),
            Err(QueueError::Closed)
        );
    }
    #[test]
    fn revision_order_capacity_and_counter_errors_are_atomic() {
        let mut q = queue();
        let before = q.clone();
        assert_eq!(
            q.apply(
                CommandId(2),
                &SessionCommand::Reorder {
                    expected_revision: 0,
                    order: vec![]
                }
            ),
            Err(QueueError::StaleRevision)
        );
        assert_eq!(q, before);
        assert_eq!(
            q.apply(
                CommandId(2),
                &SessionCommand::Reorder {
                    expected_revision: 1,
                    order: vec![entry(1).id, entry(1).id, entry(3).id]
                }
            ),
            Err(QueueError::InvalidOrder)
        );
        assert_eq!(q, before);
        q.revision = u64::MAX;
        let before = q.clone();
        assert_eq!(
            q.apply(
                CommandId(2),
                &SessionCommand::ReplaceQueue {
                    expected_revision: u64::MAX,
                    entries: vec![]
                }
            ),
            Err(QueueError::CounterExhausted)
        );
        assert_eq!(q, before);
    }
    #[test]
    fn full_commit_tuple_rejects_stale_epoch_revision_identity_and_duplicate_facts() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        let a = q.accepted.clone().unwrap();
        for (generation, epoch, revision, target) in [
            (1, 2, 1, entry(2)),
            (2, 1, 1, entry(2)),
            (2, 3, 1, entry(2)),
            (2, 2, 0, entry(2)),
            (2, 2, 1, entry(3)),
        ] {
            let before = q.clone();
            assert!(q.adopt(&a, &target, generation, epoch, revision).is_err());
            assert_eq!(q, before);
        }
        let mut stale = a.clone();
        stale.source_revision = 2;
        let before = q.clone();
        assert!(q.adopt(&stale, &entry(2), 2, 2, 1).is_err());
        assert_eq!(q, before);
        q.adopt(&a, &entry(2), 2, 2, 1).unwrap();
        let before = q.clone();
        for _ in 0..100 {
            assert!(q.adopt(&a, &entry(2), 2, 2, 1).is_err());
            assert!(q.ended(1).unwrap().is_none());
            assert_eq!(q, before);
        }
    }
    #[test]
    fn failed_open_preserves_accepted_identity_and_unknown_cannot_activate() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        let accepted = q.accepted.clone();
        q.apply(CommandId(20), &SessionCommand::Next).unwrap();
        let intent = q.pending.as_ref().unwrap().intent;
        q.bind_open(intent, 2);
        assert_eq!(q.fail_pending(1), None);
        assert_eq!(q.fail_pending(2), Some(CommandId(20)));
        assert_eq!(q.accepted, accepted);
        assert!(q.pending.is_none());
        q.apply(CommandId(21), &SessionCommand::Next).unwrap();
        let intent = q.pending.as_ref().unwrap().intent;
        q.bind_open(intent, 3);
        q.quarantine(UnknownReason::LostNativeEvidence);
        let before = q.clone();
        assert!(q.activate(3, 3, 1).is_none());
        assert_eq!(q, before);
    }
    // -------- UX-Q02: Queue → Queue = Move through the queue authority -------- //
    #[test]
    fn ux_q01_2_final_eof_is_once_and_additions_wait_for_explicit_play() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        for generation in 1..=2 {
            let p = q.ended(generation).unwrap().unwrap();
            assert_eq!(p.entry, entry(generation as u8 + 1));
            assert!(q.ended(generation).unwrap().is_none());
            q.bind_open(p.intent, generation + 1);
            q.activate(generation + 1, generation + 1, 1).unwrap();
        }
        assert!(q.ended(3).unwrap().is_none());
        assert_eq!(q.exits, 3);
        assert_eq!(q.history, vec![entry(1).id, entry(2).id]);
        q = replace(q, vec![entry(1), entry(2), entry(3), entry(4), entry(5)]);
        assert!(q.pending.is_none(), "adding after EOF never starts playback");
        assert!(q.ended(3).unwrap().is_none(), "the old EOF stays consumed");
        assert_eq!(q.next_candidate(), Some(entry(4)));
        q.apply(CommandId(90), &SessionCommand::Next).unwrap();
        let p = q.pending.clone().unwrap();
        q.bind_open(p.intent, 4);
        q.activate(4, 4, 1).unwrap();
        assert!(q.ended(3).unwrap().is_none(), "late EOF cannot exit the new track");
        assert_eq!(q.next_candidate(), Some(entry(5)));
    }

    #[test]
    fn ux_q01_2_replay_final_occurrence_preserves_previous_history() {
        let mut q = queue();
        activate(&mut q, 1, 1);
        for generation in 1..=2 {
            let p = q.ended(generation).unwrap().unwrap();
            q.bind_open(p.intent, generation + 1);
            q.activate(generation + 1, generation + 1, 1).unwrap();
        }
        q.ended(3).unwrap();
        accept(&mut q, &entry(3).id.bytes(), 4, CommandId(91));
        assert_eq!(q.history, vec![entry(1).id, entry(2).id], "replay is not a history transition");
        for (target, generation) in [(2, 5), (1, 6)] {
            q.apply(CommandId(91 + generation), &SessionCommand::Previous).unwrap();
            let p = q.pending.clone().unwrap();
            assert_eq!(p.entry, entry(target));
            q.bind_open(p.intent, generation);
            q.activate(generation, generation, 1).unwrap();
        }
        assert!(q.history.is_empty());
        assert_eq!(q.apply(CommandId(99), &SessionCommand::Previous), Err(QueueError::NoPrevious));
    }

    /// Regression 4/10: a manual reorder is a pure order permutation. The
    /// playing element is untouched, Next after the reorder commits exactly
    /// the new waiting order (D first, then B, then C), and no source, PCM
    /// restart or pending open is disturbed.
    #[test]
    fn ux_q02_reorder_between_waiting_occurrences_reorders_next_candidate() {
        let mut q = queue(); // [A=1, B=2, C=3] rows; D added below
        activate(&mut q, 1, 1);
        let d = QueueEntry::new(
            QueueEntryId::new([4; 16]).unwrap(),
            entry(4).canonical,
            entry(4).selected,
            entry(4).representation,
            "/fixture/d.m4a".into(),
        )
        .unwrap();
        q = replace(q, vec![entry(1), entry(2), entry(3), d.clone()]);
        assert_eq!(q.next_candidate().map(|e| e.id), Some(entry(2).id));
        // Drag D before B: A keeps playing, D becomes the next candidate.
        q.apply(
            CommandId(70),
            &SessionCommand::Reorder {
                expected_revision: q.revision,
                order: vec![entry(1).id, d.id, entry(2).id, entry(3).id],
            },
        )
        .unwrap();
        assert_eq!(q.accepted.as_ref().unwrap().entry, entry(1));
        assert_eq!(
            q.next_candidate().map(|e| e.id),
            Some(d.id),
            "the manual order is authoritative immediately"
        );
        // Next → D, then Next → B, then Next → C, exactly as reordered.
        for (expected, id) in [(d.id, 71), (entry(2).id, 72), (entry(3).id, 73)] {
            q.apply(CommandId(id), &SessionCommand::Next).unwrap();
            assert_eq!(q.pending.as_ref().unwrap().entry.id, expected);
            let token = q.pending.as_ref().unwrap().intent;
            q.bind_open(token, id);
            q.activate(id, id, 1).unwrap();
        }
        assert_eq!(q.history, vec![entry(1).id, d.id, entry(2).id]);
        // Regression 13 point: no duplicate and no lost occurrence.
        let mut seen = std::collections::BTreeSet::new();
        for e in &q.entries {
            assert!(seen.insert(e.id), "duplicate occurrence appeared");
        }
        assert_eq!(seen.len(), 4);
    }

    /// Regression 11: a reorder after a gapless successor was prepared must
    /// not have the stale prepared successor play contrary to the new order.
    /// The adopt contract re-checks `revision` and `next_candidate`, so the
    /// old grant's commit is deterministically rejected (the native owner
    /// revokes the grant before executing any musical command).
    #[test]
    fn ux_q02_reorder_invalidates_a_stale_prepared_successor_commit() {
        let mut q = queue(); // [A, B, C], A accepted; the grant targets B
        activate(&mut q, 1, 1);
        let grant_revision = q.revision;
        let grant_target = Some(entry(2));
        assert_eq!(q.next_candidate(), grant_target);
        // Reorder: B after C — the successor promise is now outdated.
        q.apply(
            CommandId(74),
            &SessionCommand::Reorder {
                expected_revision: q.revision,
                order: vec![entry(1).id, entry(3).id, entry(2).id],
            },
        )
        .unwrap();
        assert_eq!(q.next_candidate().map(|e| e.id), Some(entry(3).id));
        let a = q.accepted.clone().unwrap();
        assert!(
            q.adopt(&a, &entry(2), 2, 2, grant_revision).is_err(),
            "a stale successor grant must never commit a wrong next track"
        );
        assert_eq!(q.next_candidate().map(|e| e.id), Some(entry(3).id));
        // EOF continues with the *new* order, and the exact-timeline restart
        // is preserved (same revision as the reorder itself won't be, but a
        // fresh grant against D would).
        assert!(
            q.adopt(&a, &entry(3), 2, 2, q.revision)
                .is_ok(),
            "a successor prepared against the new order is accepted"
        );
    }

    /// Regression 8: the queue authority rejects a reorder when the revision
    /// is stale, an occurrence in the order is gone, the requested order is
    /// not a permutation of the live occurrences, or the reducer is
    /// quarantined. Every rejection is atomic: nothing mutates.
    #[test]
    fn ux_q02_reorder_rejections_are_atomic() {
        let mut q = queue();
        let accepted = q.accepted.is_none();
        let before = q.clone();
        assert!(accepted, "fixtures play nothing yet");
        // Stale revision.
        assert_eq!(
            q.apply(
                CommandId(75),
                &SessionCommand::Reorder {
                    expected_revision: q.revision + 1,
                    order: vec![entry(2), entry(3), entry(1)]
                        .iter()
                        .map(|e| e.id)
                        .collect(),
                },
            ),
            Err(QueueError::StaleRevision)
        );
        assert_eq!(q, before);
        // Removed occurrence in the order.
        assert_eq!(
            q.apply(
                CommandId(76),
                &SessionCommand::Reorder {
                    expected_revision: q.revision,
                    order: vec![entry(1).id, entry(2).id, entry(3).id, QueueEntryId::new([7; 16]).unwrap()],
                },
            ),
            Err(QueueError::InvalidOrder)
        );
        assert_eq!(q, before);
        // Not a permutation (missing C).
        assert_eq!(
            q.apply(
                CommandId(77),
                &SessionCommand::Reorder {
                    expected_revision: q.revision,
                    order: vec![entry(1).id, entry(2).id],
                },
            ),
            Err(QueueError::InvalidOrder)
        );
        assert_eq!(q, before);
        // A quarantined (unknown) authority: rejected, never destructive; an
        // explicit Stop remains available.
        q.quarantine(UnknownReason::LostNativeEvidence);
        assert_eq!(
            q.apply(
                CommandId(78),
                &SessionCommand::Reorder {
                    expected_revision: q.revision,
                    order: vec![entry(2).id, entry(3).id, entry(1).id],
                },
            ),
            Err(QueueError::Unknown)
        );
        q.apply(CommandId(79), &SessionCommand::Stop).unwrap();
        q.stopped();
    }

    /// Regression 7 (authority level): a drag cancelled before delivery never
    /// reaches the reducer; nothing to assert beyond the identity guard, and
    /// the same revision stays current after a no-op-looking Reorder is not
    /// even submitted. Covered here: a Reorder that *would* be rejected
    /// cannot corrupt state that was concurrently reordered...
    /// (Checked redundantly above; this marks the取消 case mapping.)
    #[test]
    fn ux_q02_cancelled_drag_leaves_queue_state_untouched() {
        let mut q = queue();
        let before = q.clone();
        // The UI cancels the drag: no command is sent at all. Simulate the
        // "what if it had completed with a stale snapshot anyway" race: the
        // anchor moved away in the meantime is rejected atomically.
        assert_eq!(
            q.apply(
                CommandId(80),
                &SessionCommand::Reorder {
                    expected_revision: q.revision,
                    order: vec![entry(3).id, entry(2).id, entry(1).id, QueueEntryId::new([9; 16]).unwrap()],
                },
            ),
            Err(QueueError::InvalidOrder)
        );
        assert_eq!(q, before);
    }

    #[test]
    fn exhaustive_bounded_commands_and_native_orderings_preserve_invariants() {
        // Independent invariants over 7^5 bounded action sequences, not a copy
        // of reducer transitions. Native facts exist only inside this test.
        fn visit(q: QueueReducer, depth: u8, count: &mut usize) {
            if depth == 0 {
                *count += 1;
                return;
            }
            for op in 0..7 {
                let mut s = q.clone();
                let before = s.accepted.clone();
                match op {
                    0 => {
                        let _ = s.apply(CommandId(30 + depth as u64), &SessionCommand::Next);
                    }
                    1 => {
                        let _ = s.ended(1);
                    }
                    2 => {
                        if let Some(a) = s.accepted.clone() {
                            let _ = s.adopt(&a, &entry(2), 2, 2, s.revision);
                        }
                    }
                    3 => {
                        let _ = s.apply(CommandId(40), &SessionCommand::Stop);
                    }
                    4 => {
                        let _ = s.apply(CommandId(41), &SessionCommand::Shutdown);
                    }
                    5 => {
                        let snapshot = s.clone();
                        assert!(s.activate(999, 999, 1).is_none());
                        assert_eq!(s, snapshot);
                    }
                    _ => {
                        let _ = s.apply(
                            CommandId(42),
                            &SessionCommand::RemoveOccurrence {
                                expected_revision: s.revision,
                                occurrence: entry(2).id,
                            },
                        );
                    }
                }
                assert!(s.exits <= 2);
                assert_eq!(
                    s.entries
                        .iter()
                        .map(|e| e.id)
                        .collect::<BTreeSet<_>>()
                        .len(),
                    s.entries.len()
                );
                if let (Some(old), Some(new)) = (before, s.accepted.as_ref()) {
                    if old.generation == new.generation {
                        assert_eq!(old.entry, new.entry);
                    }
                }
                if let Some(p) = s.pending.as_ref() {
                    assert_eq!(s.entry(p.entry.id), Some(&p.entry));
                }
                visit(s, depth - 1, count);
            }
        }
        let mut q = queue();
        activate(&mut q, 1, 1);
        let mut count = 0;
        visit(q, 5, &mut count);
        assert_eq!(count, 16807);
    }
}
