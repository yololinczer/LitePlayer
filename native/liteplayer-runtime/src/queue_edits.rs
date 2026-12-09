//! Owner-side insertion metadata and bounded inverse edits; never a playback/order owner.
use crate::remote_session::SessionSource;
use liteplayer_queue::*;
use std::{
    collections::{BTreeMap, HashSet, VecDeque},
    mem::size_of,
    sync::Arc,
};

pub const UNDO_HISTORY_LIMIT: usize = 8;
pub const UNDO_RETAINED_BYTES: usize = 64 * 1024;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InsertionOrigin {
    UnspecifiedLegacy,
    PlayNow,
    PlayNext,
    Append,
    Drop,
    /// Real ID/revision in this application's selected native Library database.
    Album {
        album_id: i64,
        library_revision: i64,
    },
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OccurrenceOrigin {
    pub occurrence: QueueEntryId,
    pub origin: InsertionOrigin,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ActivationCause {
    PlayNow,
    Next,
    Previous,
    AutomaticContinuation,
    Replay,
    UnspecifiedLegacy,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EditRejection {
    NoUndo,
    TokenNotCurrent,
    StaleRevision,
    PlaybackChanged,
    InvalidAnchor,
    MissingOccurrence,
    NotWaiting,
    Capacity,
    MissingSource,
    IdentityChanged,
    InvalidProvenance,
    NotUndoableEdit,
    RetentionBudget,
    Unknown,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct UndoAvailability {
    pub token: Option<CommandId>,
    pub reason: Option<EditRejection>,
    pub depth: usize,
    /// Conservative record/source payload charge, not allocator or RSS telemetry.
    pub retained_bytes: usize,
}
impl Default for UndoAvailability {
    fn default() -> Self {
        Self {
            token: None,
            reason: Some(EditRejection::NoUndo),
            depth: 0,
            retained_bytes: 0,
        }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct PlaybackFence {
    accepted: Option<(QueueEntryId, u64, u64, u64)>,
    pending: Option<(QueueEntryId, u64, Option<u64>)>,
    generation: Option<u64>,
    epoch: Option<u64>,
    exits: u64,
}
impl PlaybackFence {
    pub fn new(q: &QueueReducer, generation: Option<u64>, epoch: Option<u64>) -> Self {
        Self {
            accepted: q
                .accepted
                .as_ref()
                .map(|a| (a.entry.id, a.generation, a.media_epoch, a.source_revision)),
            pending: q
                .pending
                .as_ref()
                .map(|p| (p.entry.id, p.intent, p.generation)),
            generation,
            epoch,
            exits: q.exits,
        }
    }
}
#[derive(Clone, Debug)]
pub(crate) struct SavedOccurrence {
    pub entry: QueueEntry,
    pub source: Option<SessionSource>,
    pub origin: InsertionOrigin,
}
#[derive(Clone, Debug)]
pub(crate) enum Inverse {
    RemoveInserted {
        entries: Vec<QueueEntry>,
        next_before: Option<QueueEntryId>,
    },
    Reinsert {
        saved: Box<SavedOccurrence>,
        left: Option<QueueEntryId>,
        right: Option<QueueEntryId>,
    },
    Reorder {
        order: Vec<QueueEntryId>,
        start: usize,
    },
}
impl Inverse {
    fn bytes(&self) -> usize {
        let path = |e: &QueueEntry| e.local_path_if_any().map_or(0, |p| p.as_os_str().len());
        size_of::<Record>()
            + match self {
                Self::RemoveInserted { entries, .. } => {
                    entries.capacity() * size_of::<QueueEntry>()
                        + entries.iter().map(path).sum::<usize>()
                }
                Self::Reorder { order, .. } => order.capacity() * size_of::<QueueEntryId>(),
                Self::Reinsert { saved, .. } => {
                    size_of::<SavedOccurrence>()
                        + path(&saved.entry)
                        + saved.source.as_ref().map_or(0, |s| {
                            size_of::<SessionSource>()
                                + path(s.entry())
                                + match s {
                                    SessionSource::Remote(r) => r.request.resource_bytes(),
                                    SessionSource::BoundLocal(r) => r.file.path().as_os_str().len(),
                                    _ => 0,
                                }
                        })
                }
            }
    }
}
struct Record {
    token: CommandId,
    inverse: Inverse,
}
pub(crate) enum UndoMutation {
    Reorder(Vec<QueueEntryId>),
    Remove {
        ids: Vec<QueueEntryId>,
        next_before: Option<QueueEntryId>,
    },
    Insert {
        entry: QueueEntry,
        left: Option<QueueEntryId>,
        right: Option<QueueEntryId>,
    },
}
pub(crate) struct UndoPlan {
    pub mutation: UndoMutation,
    pub restore: Option<SavedOccurrence>,
}
pub(crate) struct QueueEdits {
    pub origins: Arc<BTreeMap<QueueEntryId, InsertionOrigin>>,
    pub activation: Option<ActivationCause>,
    pub waiting: Arc<Vec<OccurrenceOrigin>>,
    waiting_key: Option<(u64, Option<QueueEntryId>, Option<(QueueEntryId, u64)>, u64)>,
    records: VecDeque<Record>,
    fence: Option<PlaybackFence>,
    revision: u64,
    reason: EditRejection,
}
impl Default for QueueEdits {
    fn default() -> Self {
        Self {
            origins: Arc::new(BTreeMap::new()),
            activation: None,
            waiting: Arc::new(vec![]),
            waiting_key: None,
            records: VecDeque::new(),
            fence: None,
            revision: 0,
            reason: EditRejection::NoUndo,
        }
    }
}
impl QueueEdits {
    pub fn origin(&self, id: QueueEntryId) -> InsertionOrigin {
        self.origins
            .get(&id)
            .copied()
            .unwrap_or(InsertionOrigin::UnspecifiedLegacy)
    }
    pub fn refresh_waiting(&mut self, q: &QueueReducer) {
        let key = (
            q.revision,
            q.accepted.as_ref().map(|a| a.entry.id),
            q.pending.as_ref().map(|p| (p.entry.id, p.intent)),
            q.exits,
        );
        if self.waiting_key == Some(key) {
            return;
        }
        // Compute the reference and history membership once per changed view.
        let reference = q.pending.as_ref().map(|p| p.entry.id)
            .or_else(|| q.accepted.as_ref().map(|a| a.entry.id));
        let start = reference.map_or(Some(0), |id| {
            q.entries.iter().position(|e| e.id == id).map(|i| i + 1)
                .or_else(|| q.next_candidate().and_then(|next| {
                    q.entries.iter().position(|e| e.id == next.id)
                }))
        });
        let history: HashSet<_> = q.history.iter().copied().collect();
        self.waiting = Arc::new(
            q.entries.iter().enumerate()
                .filter(|(index, e)| {
                    start.is_some_and(|start| *index >= start)
                        && !history.contains(&e.id)
                        && q.accepted.as_ref().is_none_or(|a| a.entry.id != e.id)
                        && q.pending.as_ref().is_none_or(|p| p.entry.id != e.id)
                })
                .map(|(_, e)| OccurrenceOrigin {
                    occurrence: e.id,
                    origin: self.origin(e.id),
                }).collect(),
        );
        self.waiting_key = Some(key);
    }
    pub fn invalidate(&mut self, reason: EditRejection) {
        self.records.clear();
        self.fence = None;
        self.reason = reason;
    }
    pub fn sync(&mut self, fence: &PlaybackFence) {
        if self.fence.as_ref().is_some_and(|old| old != fence) {
            self.invalidate(EditRejection::PlaybackChanged);
        }
    }
    pub fn validate_origins(
        &self,
        entries: &[QueueEntry],
        origins: &[OccurrenceOrigin],
    ) -> Result<(), EditRejection> {
        let entries: HashSet<_> = entries.iter().map(|e| e.id).collect();
        let mut ids = std::collections::BTreeSet::new();
        for item in origins {
            if !ids.insert(item.occurrence)
                || !entries.contains(&item.occurrence)
                || self
                    .origins
                    .get(&item.occurrence)
                    .is_some_and(|old| *old != item.origin)
                || matches!(item.origin, InsertionOrigin::Album { album_id, library_revision } if album_id <= 0 || library_revision < 0)
            {
                return Err(EditRejection::InvalidProvenance);
            }
        }
        Ok(())
    }
    pub fn project_origins(&mut self, q: &QueueReducer, supplied: &[OccurrenceOrigin]) {
        let live: HashSet<_> = q.entries.iter().map(|e| e.id).collect();
        let mut retained = live.clone();
        retained.extend(q.history.iter().copied());
        retained.extend(q.accepted.as_ref().map(|a| a.entry.id));
        let changed = live.iter().any(|id| !self.origins.contains_key(id))
            || !supplied.is_empty()
            || self.origins.keys().any(|id| !retained.contains(id));
        if changed {
            let map = Arc::make_mut(&mut self.origins);
            map.retain(|id, _| retained.contains(id));
            for entry in &q.entries {
                map.entry(entry.id)
                    .or_insert(InsertionOrigin::UnspecifiedLegacy);
            }
            for item in supplied {
                map.insert(item.occurrence, item.origin);
            }
        }
    }
    pub fn removal(
        &self,
        q: &QueueReducer,
        id: QueueEntryId,
        source: Option<SessionSource>,
    ) -> Option<Inverse> {
        if !waiting(q, &q.entries, id) {
            return None;
        }
        let pos = q.entries.iter().position(|e| e.id == id)?;
        Some(Inverse::Reinsert {
            saved: Box::new(SavedOccurrence {
                entry: q.entries[pos].clone(),
                source,
                origin: self.origin(id),
            }),
            left: pos.checked_sub(1).map(|i| q.entries[i].id),
            right: q.entries.get(pos + 1).map(|e| e.id),
        })
    }
    pub fn reorder(q: &QueueReducer, order: &[QueueEntryId]) -> Option<Inverse> {
        if order.len() != q.entries.len()
            || q.entries.iter().zip(order).any(|(e, id)| {
                e.id != *id && (!waiting(q, &q.entries, e.id) || !waiting(q, &q.entries, *id))
            })
        {
            return None;
        }
        Some(Inverse::Reorder {
            order: q.entries.iter().map(|e| e.id).collect(),
            start: q
                .entries
                .iter()
                .position(|e| waiting(q, &q.entries, e.id))
                .unwrap_or(q.entries.len()),
        })
    }
    pub fn insertion(q: &QueueReducer, entries: &[QueueEntry]) -> Result<Inverse, EditRejection> {
        let live: HashSet<_> = q.entries.iter().map(|e| e.id).collect();
        let remaining: Vec<_> = entries.iter().filter(|e| live.contains(&e.id)).collect();
        if remaining.len() != q.entries.len()
            || remaining.iter().zip(&q.entries).any(|(a, b)| *a != b)
        {
            return Err(EditRejection::NotWaiting);
        }
        let inserted: Vec<_> = entries
            .iter()
            .filter(|e| !live.contains(&e.id))
            .cloned()
            .collect();
        let detached = q.pending.is_none() && q.accepted.as_ref().is_some_and(|a| a.detached);
        if inserted.is_empty()
            || inserted.iter().any(|e| {
                if detached {
                    q.history.contains(&e.id)
                        || q.accepted.as_ref().is_some_and(|a| a.entry.id == e.id)
                } else {
                    !waiting(q, entries, e.id)
                }
            })
        {
            return Err(EditRejection::NotWaiting);
        }
        Ok(Inverse::RemoveInserted {
            entries: inserted,
            next_before: q.next_candidate().map(|e| e.id),
        })
    }
    pub fn push(
        &mut self,
        token: CommandId,
        revision: u64,
        fence: PlaybackFence,
        inverse: Inverse,
    ) {
        self.sync(&fence);
        let bytes = inverse.bytes();
        if bytes > UNDO_RETAINED_BYTES {
            self.invalidate(EditRejection::RetentionBudget);
            return;
        }
        while self.records.len() >= UNDO_HISTORY_LIMIT
            || self.retained_bytes() + bytes > UNDO_RETAINED_BYTES
        {
            self.records.pop_front();
        }
        self.records.push_back(Record { token, inverse });
        self.fence = Some(fence);
        self.revision = revision;
    }
    fn retained_bytes(&self) -> usize {
        self.records.iter().map(|r| r.inverse.bytes()).sum()
    }
    pub fn retained_occurrences(&self) -> Vec<QueueEntryId> {
        self.records
            .iter()
            .filter_map(|r| match &r.inverse {
                Inverse::Reinsert { saved, .. } => Some(saved.entry.id),
                _ => None,
            })
            .collect()
    }
    fn validate(
        &self,
        q: &QueueReducer,
        fence: &PlaybackFence,
        token: CommandId,
        revision: u64,
    ) -> Result<&Inverse, EditRejection> {
        if revision != q.revision {
            return Err(EditRejection::StaleRevision);
        }
        if q.unknown.is_some() || q.closing {
            return Err(EditRejection::Unknown);
        }
        let Some(record) = self.records.back() else {
            return Err(if self.reason == EditRejection::NoUndo {
                EditRejection::TokenNotCurrent
            } else {
                self.reason
            });
        };
        if record.token != token {
            return Err(EditRejection::TokenNotCurrent);
        }
        if self.fence.as_ref() != Some(fence) {
            return Err(EditRejection::PlaybackChanged);
        }
        if self.revision != q.revision {
            return Err(EditRejection::StaleRevision);
        }
        match &record.inverse {
            Inverse::RemoveInserted {
                entries,
                next_before,
            } => {
                if next_before
                    .is_some_and(|id| q.entry(id).is_none() || entries.iter().any(|e| e.id == id))
                {
                    return Err(EditRejection::InvalidAnchor);
                }
                for e in entries {
                    let live = q.entry(e.id).ok_or(EditRejection::MissingOccurrence)?;
                    if live != e {
                        return Err(EditRejection::IdentityChanged);
                    }
                    if !waiting(q, &q.entries, e.id) {
                        return Err(EditRejection::NotWaiting);
                    }
                }
            }
            Inverse::Reorder { order, start } => {
                if order.len() != q.entries.len() || order.iter().any(|id| q.entry(*id).is_none()) {
                    return Err(EditRejection::MissingOccurrence);
                }
                let movable = |id: QueueEntryId| {
                    !q.history.contains(&id)
                        && order
                            .iter()
                            .position(|old| *old == id)
                            .is_some_and(|i| i >= *start)
                };
                if q.entries
                    .iter()
                    .zip(order)
                    .any(|(e, id)| e.id != *id && (!movable(e.id) || !movable(*id)))
                {
                    return Err(EditRejection::NotWaiting);
                }
            }
            Inverse::Reinsert { saved, left, right } => {
                if q.entry(saved.entry.id).is_some() {
                    return Err(EditRejection::IdentityChanged);
                }
                if q.entries.len() >= MAX_QUEUE {
                    return Err(EditRejection::Capacity);
                }
                let source = saved.source.as_ref().ok_or(EditRejection::MissingSource)?;
                if source.entry() != &saved.entry {
                    return Err(EditRejection::IdentityChanged);
                }
                let pos = anchor_index(q, *left, *right)?;
                let reference = q
                    .pending
                    .as_ref()
                    .map(|p| p.entry.id)
                    .or_else(|| q.accepted.as_ref().map(|a| a.entry.id));
                let start = reference.map_or(0, |id| {
                    q.entries
                        .iter()
                        .position(|e| e.id == id)
                        .map(|i| i + 1)
                        .unwrap_or_else(|| {
                            q.next_candidate()
                                .and_then(|e| q.entries.iter().position(|x| x.id == e.id))
                                .unwrap_or(q.entries.len())
                        })
                });
                if pos < start || q.history.contains(&saved.entry.id) {
                    return Err(EditRejection::NotWaiting);
                }
            }
        }
        Ok(&record.inverse)
    }
    pub fn availability(&self, q: &QueueReducer, fence: &PlaybackFence) -> UndoAvailability {
        let mut result = UndoAvailability {
            depth: self.records.len(),
            retained_bytes: self.retained_bytes(),
            ..UndoAvailability::default()
        };
        if let Some(record) = self.records.back() {
            match self.validate(q, fence, record.token, q.revision) {
                Ok(_) => {
                    result.token = Some(record.token);
                    result.reason = None;
                }
                Err(e) => result.reason = Some(e),
            }
        } else {
            result.reason = Some(self.reason);
        }
        result
    }
    pub fn prepare(
        &self,
        q: &QueueReducer,
        fence: &PlaybackFence,
        token: CommandId,
        revision: u64,
    ) -> Result<UndoPlan, EditRejection> {
        let inverse = self.validate(q, fence, token, revision)?;
        let mut restore = None;
        let mutation = match inverse {
            Inverse::Reorder { order, .. } => UndoMutation::Reorder(order.clone()),
            Inverse::RemoveInserted {
                entries,
                next_before,
            } => UndoMutation::Remove {
                ids: entries.iter().map(|e| e.id).collect(),
                next_before: *next_before,
            },
            Inverse::Reinsert { saved, left, right } => {
                restore = Some((**saved).clone());
                UndoMutation::Insert {
                    entry: saved.entry.clone(),
                    left: *left,
                    right: *right,
                }
            }
        };
        Ok(UndoPlan { mutation, restore })
    }
    pub fn consumed(&mut self, revision: u64) {
        self.records.pop_back();
        self.revision = revision;
        if self.records.is_empty() {
            self.fence = None;
            self.reason = EditRejection::NoUndo;
        }
    }
}
fn anchor_index(
    q: &QueueReducer,
    left: Option<QueueEntryId>,
    right: Option<QueueEntryId>,
) -> Result<usize, EditRejection> {
    let index = match left {
        Some(id) => {
            q.entries
                .iter()
                .position(|e| e.id == id)
                .ok_or(EditRejection::InvalidAnchor)?
                + 1
        }
        None => 0,
    };
    if q.entries.get(index).map(|e| e.id) != right {
        return Err(EditRejection::InvalidAnchor);
    }
    Ok(index)
}
fn waiting(q: &QueueReducer, entries: &[QueueEntry], id: QueueEntryId) -> bool {
    if q.history.contains(&id)
        || q.accepted.as_ref().is_some_and(|a| a.entry.id == id)
        || q.pending.as_ref().is_some_and(|p| p.entry.id == id)
    {
        return false;
    }
    let reference = q
        .pending
        .as_ref()
        .map(|p| p.entry.id)
        .or_else(|| q.accepted.as_ref().map(|a| a.entry.id));
    let start = reference.map_or(Some(0), |reference| {
        entries
            .iter()
            .position(|e| e.id == reference)
            .map(|i| i + 1)
            .or_else(|| {
                q.next_candidate()
                    .and_then(|e| entries.iter().position(|x| x.id == e.id))
            })
    });
    start.is_some_and(|start| {
        entries
            .iter()
            .position(|e| e.id == id)
            .is_some_and(|i| i >= start)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn entry(n: usize) -> QueueEntry {
        QueueEntry::new(
            QueueEntryId::new((n as u128).to_be_bytes()).unwrap(),
            CanonicalId::new([1; 16]).unwrap(),
            SelectedSourceId::new([2; 32]).unwrap(),
            RepresentationId::new([3; 32]).unwrap(),
            "/fixture/same.flac".into(),
        )
        .unwrap()
    }
    fn queue(n: usize) -> QueueReducer {
        let mut q = QueueReducer::default();
        q.apply(
            CommandId(1),
            &SessionCommand::ReplaceQueue {
                expected_revision: 0,
                entries: (1..=n).map(entry).collect(),
            },
        )
        .unwrap();
        if n > 0 {
            q.apply(
                CommandId(2),
                &SessionCommand::PlayOccurrence {
                    expected_revision: q.revision,
                    occurrence: entry(1).id,
                },
            )
            .unwrap();
            let intent = q.pending.as_ref().unwrap().intent;
            assert!(q.bind_open(intent, 1));
            assert!(q.activate(1, 1, 1).is_some());
        }
        q
    }
    fn fence(q: &QueueReducer) -> PlaybackFence {
        PlaybackFence::new(
            q,
            q.accepted.as_ref().map(|a| a.generation),
            q.accepted.as_ref().map(|a| a.media_epoch),
        )
    }
    fn remove(q: &mut QueueReducer, edits: &mut QueueEdits, n: usize, token: u64) {
        let inverse = edits
            .removal(q, entry(n).id, Some(SessionSource::Local(entry(n))))
            .unwrap();
        q.apply(
            CommandId(token),
            &SessionCommand::RemoveOccurrence {
                expected_revision: q.revision,
                occurrence: entry(n).id,
            },
        )
        .unwrap();
        edits.project_origins(q, &[]);
        edits.push(CommandId(token), q.revision, fence(q), inverse);
    }
    fn undo(q: &mut QueueReducer, edits: &mut QueueEdits) {
        let token = edits.availability(q, &fence(q)).token.unwrap();
        let plan = edits.prepare(q, &fence(q), token, q.revision).unwrap();
        let accepted = q.accepted.clone();
        let history = q.history.clone();
        match plan.mutation {
            UndoMutation::Reorder(order) => {
                q.apply(
                    CommandId(999),
                    &SessionCommand::Reorder {
                        expected_revision: q.revision,
                        order,
                    },
                )
                .unwrap();
            }
            UndoMutation::Insert { entry, left, right } => q
                .restore_waiting_occurrence(q.revision, entry, left, right)
                .unwrap(),
            UndoMutation::Remove { ids, next_before } => q
                .remove_waiting_insertions(q.revision, &ids, next_before)
                .unwrap(),
        }
        let origins = plan
            .restore
            .map(|s| {
                vec![OccurrenceOrigin {
                    occurrence: s.entry.id,
                    origin: s.origin,
                }]
            })
            .unwrap_or_default();
        edits.project_origins(q, &origins);
        edits.consumed(q.revision);
        assert_eq!(q.accepted, accepted);
        assert_eq!(q.history, history);
    }
    #[test]
    fn insertion_origins_are_immutable_and_legacy_is_explicit() {
        let q = queue(4);
        let mut edits = QueueEdits::default();
        let album = InsertionOrigin::Album {
            album_id: 17,
            library_revision: 6,
        };
        let records = [
            OccurrenceOrigin {
                occurrence: entry(1).id,
                origin: album,
            },
            OccurrenceOrigin {
                occurrence: entry(2).id,
                origin: InsertionOrigin::PlayNext,
            },
        ];
        edits.validate_origins(&q.entries, &records).unwrap();
        edits.project_origins(&q, &records);
        assert_eq!(edits.origin(entry(1).id), album);
        assert_eq!(edits.origin(entry(2).id), InsertionOrigin::PlayNext);
        assert_eq!(
            edits.origin(entry(3).id),
            InsertionOrigin::UnspecifiedLegacy
        );
        assert_eq!(
            edits.validate_origins(
                &q.entries,
                &[OccurrenceOrigin {
                    occurrence: entry(1).id,
                    origin: InsertionOrigin::Append
                }]
            ),
            Err(EditRejection::InvalidProvenance)
        );
        let map = edits.origins.clone();
        edits.project_origins(&q, &[]);
        assert!(Arc::ptr_eq(&map, &edits.origins));
    }
    #[test]
    fn duplicate_remove_undo_restores_exact_identity_origin_and_next() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        edits.project_origins(
            &q,
            &[OccurrenceOrigin {
                occurrence: entry(2).id,
                origin: InsertionOrigin::Append,
            }],
        );
        assert_eq!(q.entries[0].canonical, q.entries[1].canonical);
        remove(&mut q, &mut edits, 2, 10);
        let revision = q.revision;
        assert_eq!(edits.retained_occurrences(), vec![entry(2).id]);
        undo(&mut q, &mut edits);
        assert_eq!(
            q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
            [1, 2, 3, 4].map(|i| entry(i).id)
        );
        assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
        assert_eq!(q.revision, revision + 1);
        assert_eq!(edits.origin(entry(2).id), InsertionOrigin::Append);
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::TokenNotCurrent)
        );
    }
    #[test]
    fn waiting_group_reorder_and_multiple_undo_preserve_playback() {
        let mut q = queue(5);
        let mut edits = QueueEdits::default();
        remove(&mut q, &mut edits, 3, 10);
        let order = [1, 5, 2, 4].map(|i| entry(i).id).to_vec();
        let inverse = QueueEdits::reorder(&q, &order).unwrap();
        q.apply(
            CommandId(11),
            &SessionCommand::Reorder {
                expected_revision: q.revision,
                order,
            },
        )
        .unwrap();
        edits.push(CommandId(11), q.revision, fence(&q), inverse);
        undo(&mut q, &mut edits);
        undo(&mut q, &mut edits);
        assert_eq!(q.entries, (1..=5).map(entry).collect::<Vec<_>>());
        assert_eq!(edits.availability(&q, &fence(&q)).depth, 0);
    }
    #[test]
    fn inserted_group_is_removed_atomically_by_identity() {
        let mut q = queue(3);
        let mut edits = QueueEdits::default();
        let entries = [1, 4, 5, 2, 3].map(entry).to_vec();
        let inverse = QueueEdits::insertion(&q, &entries).unwrap();
        q.apply(
            CommandId(10),
            &SessionCommand::ReplaceQueue {
                expected_revision: q.revision,
                entries,
            },
        )
        .unwrap();
        edits.push(CommandId(10), q.revision, fence(&q), inverse);
        undo(&mut q, &mut edits);
        assert_eq!(q.entries, (1..=3).map(entry).collect::<Vec<_>>());
    }
    #[test]
    fn eof_next_seek_invalidate_but_pause_resume_preserve_fence() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        remove(&mut q, &mut edits, 3, 10);
        for command in [SessionCommand::Pause, SessionCommand::Resume] {
            q.apply(CommandId(11), &command).unwrap();
        }
        assert_eq!(
            edits.availability(&q, &fence(&q)).token,
            Some(CommandId(10))
        );
        let mut seek = fence(&q);
        seek.epoch = Some(2);
        assert_eq!(
            edits.prepare(&q, &seek, CommandId(10), q.revision).err(),
            Some(EditRejection::PlaybackChanged)
        );
        let revision = q.revision;
        q.ended(1).unwrap();
        assert_eq!(q.revision, revision);
        edits.sync(&fence(&q));
        assert!(edits.retained_occurrences().is_empty());
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::PlaybackChanged)
        );
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        remove(&mut q, &mut edits, 3, 10);
        q.apply(CommandId(11), &SessionCommand::Next).unwrap();
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::PlaybackChanged)
        );
    }
    #[test]
    fn stale_and_non_head_tokens_leave_state_unchanged() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        remove(&mut q, &mut edits, 3, 10);
        remove(&mut q, &mut edits, 4, 11);
        let before = q.clone();
        let depth = edits.records.len();
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(11), q.revision - 1)
                .err(),
            Some(EditRejection::StaleRevision)
        );
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::TokenNotCurrent)
        );
        assert_eq!(q, before);
        assert_eq!(edits.records.len(), depth);
    }
    #[test]
    fn missing_anchor_source_occurrence_and_capacity_are_typed_conflicts() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        remove(&mut q, &mut edits, 3, 10);
        // Simulate inconsistent retained input; defenses do not guess a position.
        if let Inverse::Reinsert { left, .. } = &mut edits.records.back_mut().unwrap().inverse {
            *left = Some(entry(99).id);
        }
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::InvalidAnchor)
        );
        if let Inverse::Reinsert { left, saved, .. } =
            &mut edits.records.back_mut().unwrap().inverse
        {
            *left = Some(entry(2).id);
            saved.source = None;
        }
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::MissingSource)
        );
        if let Inverse::Reinsert { saved, .. } = &mut edits.records.back_mut().unwrap().inverse {
            saved.source = Some(SessionSource::Local(entry(3)));
        }
        q.entries.extend((5..=MAX_QUEUE + 1).map(entry));
        edits.revision = q.revision;
        assert!(q.entries.len() >= MAX_QUEUE);
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::Capacity)
        );
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        let inverse = Inverse::RemoveInserted {
            entries: vec![entry(9)],
            next_before: None,
        };
        edits.push(CommandId(10), q.revision, fence(&q), inverse);
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::MissingOccurrence)
        );
        q.entries.push(entry(9));
        if let Inverse::RemoveInserted { entries, .. } =
            &mut edits.records.back_mut().unwrap().inverse
        {
            entries[0] = entry(8);
        }
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::MissingOccurrence)
        );
    }
    #[test]
    fn record_and_byte_budgets_are_bounded_and_release_retention() {
        let q = queue(4);
        let mut edits = QueueEdits::default();
        for token in 10..100 {
            edits.push(
                CommandId(token),
                q.revision,
                fence(&q),
                Inverse::Reorder {
                    order: q.entries.iter().map(|e| e.id).collect(),
                    start: 1,
                },
            );
        }
        assert_eq!(edits.records.len(), UNDO_HISTORY_LIMIT);
        assert!(edits.retained_bytes() <= UNDO_RETAINED_BYTES);
        let entries = (1..=MAX_QUEUE)
            .map(|i| {
                QueueEntry::new(
                    entry(i).id,
                    entry(i).canonical,
                    entry(i).selected,
                    entry(i).representation,
                    format!("/{}", "x".repeat(1000)).into(),
                )
                .unwrap()
            })
            .collect();
        edits.push(
            CommandId(100),
            q.revision,
            fence(&q),
            Inverse::RemoveInserted {
                entries,
                next_before: None,
            },
        );
        assert_eq!(edits.records.len(), 0);
        assert_eq!(
            edits.availability(&q, &fence(&q)).reason,
            Some(EditRejection::RetentionBudget)
        );
    }
    #[test]
    fn removed_source_lease_count_and_record_layout_are_small_and_bounded() {
        let mut q = queue(12);
        let mut edits = QueueEdits::default();
        for (token, n) in (2..=11).enumerate() {
            remove(&mut q, &mut edits, n, 100 + token as u64);
        }
        assert_eq!(edits.retained_occurrences().len(), UNDO_HISTORY_LIMIT);
        assert!(edits.retained_bytes() <= UNDO_RETAINED_BYTES);
        println!(
            "UNDO_LAYOUT record={} saved={} entry={} max_records={} charged_bytes={} leases={}",
            size_of::<Record>(),
            size_of::<SavedOccurrence>(),
            size_of::<QueueEntry>(),
            UNDO_HISTORY_LIMIT,
            edits.retained_bytes(),
            edits.retained_occurrences().len()
        );
        edits.invalidate(EditRejection::PlaybackChanged);
        assert!(edits.retained_occurrences().is_empty());
    }
    #[test]
    fn changed_payload_and_projection_ticks_do_not_undo_the_wrong_occurrence() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        edits.project_origins(&q, &[]);
        edits.refresh_waiting(&q);
        let rows = edits.waiting.clone();
        let origins = edits.origins.clone();
        for _ in 0..100 {
            edits.refresh_waiting(&q);
            edits.project_origins(&q, &[]);
        }
        assert!(Arc::ptr_eq(&rows, &edits.waiting));
        assert!(Arc::ptr_eq(&origins, &edits.origins));
        edits.push(
            CommandId(10),
            q.revision,
            fence(&q),
            Inverse::RemoveInserted {
                entries: vec![entry(3)],
                next_before: None,
            },
        );
        q.entries[2] = QueueEntry::new(
            entry(3).id,
            CanonicalId::new([9; 16]).unwrap(),
            entry(3).selected,
            entry(3).representation,
            "/fixture/same.flac".into(),
        )
        .unwrap();
        let before = q.clone();
        assert_eq!(
            edits
                .prepare(&q, &fence(&q), CommandId(10), q.revision)
                .err(),
            Some(EditRejection::IdentityChanged)
        );
        assert_eq!(q, before);
    }
    #[test]
    fn current_pending_history_edits_are_not_recorded() {
        let mut q = queue(4);
        let edits = QueueEdits::default();
        assert!(
            edits
                .removal(&q, entry(1).id, Some(SessionSource::Local(entry(1))))
                .is_none()
        );
        q.apply(CommandId(10), &SessionCommand::Next).unwrap();
        assert!(
            edits
                .removal(&q, entry(2).id, Some(SessionSource::Local(entry(2))))
                .is_none()
        );
        assert!(
            edits
                .removal(&q, entry(1).id, Some(SessionSource::Local(entry(1))))
                .is_none()
        );
        assert!(QueueEdits::reorder(&q, &[2, 1, 3, 4].map(|i| entry(i).id)).is_none());
    }
    #[test]
    fn reinsert_keeps_detached_continuation_and_errors_are_atomic() {
        let mut q = queue(4);
        let mut edits = QueueEdits::default();
        q.apply(
            CommandId(9),
            &SessionCommand::RemoveOccurrence {
                expected_revision: q.revision,
                occurrence: entry(1).id,
            },
        )
        .unwrap();
        remove(&mut q, &mut edits, 2, 10);
        assert_eq!(q.next_candidate().unwrap().id, entry(3).id);
        undo(&mut q, &mut edits);
        assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
        let before = q.clone();
        assert_eq!(
            q.restore_waiting_occurrence(q.revision, entry(9), Some(entry(99).id), None),
            Err(QueueError::MissingOccurrence)
        );
        assert_eq!(q, before);
        q.revision = u64::MAX;
        let before = q.clone();
        assert_eq!(
            q.restore_waiting_occurrence(q.revision, entry(9), Some(entry(4).id), None),
            Err(QueueError::CounterExhausted)
        );
        assert_eq!(q, before);
    }
    #[test]
    fn detached_insert_and_reorder_undo_restore_the_original_cursor() {
        for head in [false, true] {
            let mut q = queue(5);
            let mut edits = QueueEdits::default();
            q.apply(
                CommandId(8),
                &SessionCommand::RemoveOccurrence {
                    expected_revision: q.revision,
                    occurrence: entry(1).id,
                },
            )
            .unwrap();
            let order = [3, 4, 2, 5].map(|i| entry(i).id).to_vec();
            let inverse = QueueEdits::reorder(&q, &order).unwrap();
            q.apply(
                CommandId(9),
                &SessionCommand::Reorder {
                    expected_revision: q.revision,
                    order,
                },
            )
            .unwrap();
            edits.push(CommandId(9), q.revision, fence(&q), inverse);
            let before = q.entries.clone();
            assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
            let mut entries = before.clone();
            entries.insert(if head { 0 } else { entries.len() }, entry(6));
            let inverse = QueueEdits::insertion(&q, &entries).unwrap();
            q.apply(
                CommandId(10),
                &SessionCommand::ReplaceQueue {
                    expected_revision: q.revision,
                    entries,
                },
            )
            .unwrap();
            edits.push(CommandId(10), q.revision, fence(&q), inverse);
            undo(&mut q, &mut edits);
            assert_eq!(q.entries, before);
            assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
            undo(&mut q, &mut edits);
            assert_eq!(q.entries, (2..=5).map(entry).collect::<Vec<_>>());
            assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
        }
    }
    #[test]
    fn group_inverse_counter_and_duplicate_errors_do_not_partially_remove() {
        let mut q = queue(4);
        let before = q.clone();
        assert_eq!(
            q.remove_waiting_insertions(q.revision, &[entry(2).id, entry(2).id], Some(entry(3).id)),
            Err(QueueError::MissingOccurrence)
        );
        assert_eq!(q, before);
        q.revision = u64::MAX - 1;
        let before = q.clone();
        assert_eq!(
            q.remove_waiting_insertions(q.revision, &[entry(2).id, entry(3).id], Some(entry(4).id)),
            Err(QueueError::CounterExhausted)
        );
        assert_eq!(q, before);
    }
}

#[cfg(test)]
mod nui02c_projection_tests {
    use super::*;
    fn entry(n: usize) -> QueueEntry {
        QueueEntry::new(QueueEntryId::new((n as u128 + 1).to_be_bytes()).unwrap(),
            CanonicalId::new([1;16]).unwrap(), SelectedSourceId::new([2;32]).unwrap(),
            RepresentationId::new([3;32]).unwrap(), "/fixture/a.flac".into()).unwrap()
    }
    fn check(q: &QueueReducer, edits: &mut QueueEdits) {
        let expected: Vec<_> = q.entries.iter().filter(|e| waiting(q, &q.entries, e.id))
            .map(|e| OccurrenceOrigin { occurrence: e.id, origin: edits.origin(e.id) }).collect();
        edits.refresh_waiting(q);
        assert_eq!(*edits.waiting, expected);
        let shared = edits.waiting.clone();
        edits.refresh_waiting(q);
        assert!(Arc::ptr_eq(&shared, &edits.waiting));
        let mut expected = (*edits.origins).clone();
        expected.retain(|id, _| q.entry(*id).is_some() || q.history.contains(id)
            || q.accepted.as_ref().is_some_and(|a| a.entry.id == *id));
        for e in &q.entries { expected.entry(e.id).or_insert(InsertionOrigin::UnspecifiedLegacy); }
        edits.project_origins(q, &[]);
        assert_eq!(*edits.origins, expected);
    }
    #[test]
    fn waiting_and_origin_projection_match_original_predicates_after_each_step() {
        for seed in [1u64, 42, 9999] {
            let mut q = QueueReducer::default(); let mut edits = QueueEdits::default(); let mut random = seed;
            for step in 0..1000 {
                random = random.wrapping_mul(6364136223846793005).wrapping_add(1);
                let revision = q.revision;
                let c = match random % 7 {
                    0 => SessionCommand::ReplaceQueue { expected_revision: revision, entries: (0..16).map(entry).collect() },
                    1 => SessionCommand::Next,
                    2 => SessionCommand::Previous,
                    3 => SessionCommand::RemoveOccurrence { expected_revision: revision, occurrence: entry((random >> 32) as usize % 16).id },
                    4 => SessionCommand::Reorder { expected_revision: revision, order: q.entries.iter().rev().map(|e| e.id).collect() },
                    5 => SessionCommand::Stop,
                    _ => SessionCommand::PlayOccurrence { expected_revision: revision, occurrence: entry((random >> 32) as usize % 16).id },
                };
                let _ = q.apply(CommandId(step), &c); check(&q, &mut edits);
                if let Some(p) = q.pending.clone() {
                    q.bind_open(p.intent, step + 1); q.activate(step + 1, step + 1, 1);
                    check(&q, &mut edits);
                }
                if random & 8 == 0 {
                    let _ = q.ended(step + 1); check(&q, &mut edits);
                }
            }
        }
    }
    #[test]
    #[ignore = "explicit release-mode synthetic performance measurement"]
    fn nui02c_waiting_benchmark() {
        use std::{hint::black_box, time::Instant};
        for n in [32,128,256] {
            let mut q = QueueReducer::default();
            q.apply(CommandId(1), &SessionCommand::ReplaceQueue { expected_revision: 0, entries: (0..n).map(entry).collect() }).unwrap();
            let mut edits = QueueEdits::default();
            for mode in ["old", "indexed", "unchanged_gate"] {
                let mut samples = vec![];
                for _ in 0..101 {
                    if mode != "unchanged_gate" { edits.waiting_key = None; }
                    let start = Instant::now();
                    if mode == "old" {
                        black_box(q.entries.iter().filter(|e| waiting(&q, &q.entries, e.id))
                            .map(|e| OccurrenceOrigin { occurrence: e.id, origin: edits.origin(e.id) }).collect::<Vec<_>>());
                    } else { edits.refresh_waiting(black_box(&q)); black_box(&edits.waiting); }
                    samples.push(start.elapsed().as_nanos());
                }
                println!("NUI02C {{\"operation\":\"waiting_projection\",\"n\":{n},\"mode\":\"{mode}\",\"ns\":{samples:?}}}");
            }
        }
    }
}
