//! Synthetic NUI-02 audit. No audio, Undo implementation, or product capacity override.
//! Built directly by tests/qualification/run_queue_domain_audit.py.
#![allow(dead_code)] // This standalone diagnostic includes the full production API.
#[path = "../src/reducer.rs"]
mod reducer;
#[path = "../src/types.rs"]
mod types;
use reducer::QueueReducer;
use std::{hint::black_box, time::Instant};
use types::*;

fn entry(index: usize) -> QueueEntry {
    QueueEntry::new(
        QueueEntryId::new((index as u128 + 1).to_be_bytes()).unwrap(),
        CanonicalId::new([1; 16]).unwrap(),
        SelectedSourceId::new([2; 32]).unwrap(),
        RepresentationId::new([3; 32]).unwrap(),
        "/fixture/repeated-track.flac".into(),
    ).unwrap()
}
fn queue(n: usize) -> QueueReducer {
    let mut q = QueueReducer::default();
    q.apply(CommandId(1), &SessionCommand::ReplaceQueue {
        expected_revision: 0, entries: (0..n).map(entry).collect(),
    }).unwrap();
    q
}
fn replace(q: &mut QueueReducer, entries: Vec<QueueEntry>) {
    q.apply(CommandId(2), &SessionCommand::ReplaceQueue {
        expected_revision: q.revision, entries,
    }).unwrap();
}
fn play(q: &mut QueueReducer, index: usize, generation: u64) {
    q.apply(CommandId(3), &SessionCommand::PlayOccurrence {
        expected_revision: q.revision, occurrence: entry(index).id,
    }).unwrap();
    accept(q, generation);
}
fn accept(q: &mut QueueReducer, generation: u64) {
    let intent = q.pending.as_ref().unwrap().intent;
    assert!(q.bind_open(intent, generation));
    assert!(q.activate(generation, generation, 1).is_some());
}
fn peak_kib() -> u64 {
    std::fs::read_to_string("/proc/self/status").unwrap().lines()
        .find_map(|l| l.strip_prefix("VmHWM:")?.split_whitespace().next()?.parse().ok()).unwrap()
}
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let n: usize = args[1].parse().unwrap();
    let operation = &args[2];
    let repeats: usize = args[3].parse().unwrap();
    if operation == "admission" {
        let mut q = QueueReducer::default();
        let before = q.clone();
        let command = SessionCommand::ReplaceQueue {
            expected_revision: 0, entries: (0..n).map(entry).collect(),
        };
        let resources_bounded = command.resources_bounded();
        let start = Instant::now();
        let outcome = q.apply(CommandId(1), &command);
        let ns = start.elapsed().as_nanos();
        if n > MAX_QUEUE {
            assert_eq!(outcome, Err(QueueError::Capacity));
            assert_eq!(q, before);
            assert!(!resources_bounded);
        } else { assert!(outcome.is_ok()); }
        println!("{{\"n\":{n},\"operation\":\"admission\",\"capacity\":{MAX_QUEUE},\"ns\":[{ns}],\"rejected\":{},\"resources_bounded\":{resources_bounded},\"peak_rss_kib\":{}}}", outcome.is_err(), peak_kib());
        return;
    }
    let original = queue(n);
    let lookup = entry(n - 1).id;
    let mut times = Vec::new();
    let mut composition_times = Vec::new();
    for _ in 0..repeats {
        let mut q = original.clone(); // reset outside operation timing
        let composition_start = Instant::now();
        let command = match operation.as_str() {
            "remove" => Some(SessionCommand::RemoveOccurrence { expected_revision: q.revision, occurrence: entry(n / 2).id }),
            "reorder" => Some(SessionCommand::Reorder { expected_revision: q.revision, order: q.entries.iter().rev().map(|e| e.id).collect() }),
            "replace_existing" => Some(SessionCommand::ReplaceQueue { expected_revision: q.revision, entries: q.entries.clone() }),
            "append" | "play_next_insert" => {
                let mut entries = q.entries.clone();
                let at = if operation == "append" { entries.len() } else { 1.min(entries.len()) };
                entries.insert(at, entry(n));
                Some(SessionCommand::ReplaceQueue { expected_revision: q.revision, entries })
            }
            _ => None,
        };
        composition_times.push(composition_start.elapsed().as_nanos());
        let start = Instant::now();
        match operation.as_str() {
            "clone" => { black_box(q.clone()); }
            "snapshot_ids" => { black_box(q.entries.iter().map(|e| e.id).collect::<Vec<_>>()); }
            "lookup_last" => { black_box(q.entry(lookup)); }
            "adapter_membership_equivalent" => {
                let order: Vec<_> = q.entries.iter().map(|e| e.id).collect();
                black_box(q.entries.iter().filter(|e| order.contains(&e.id)).count());
            }
            _ => { black_box(q.apply(CommandId(4), command.as_ref().unwrap()).unwrap()); }
        }
        times.push(start.elapsed().as_nanos());
        // Every successful edit is still bounded; no state leaks into next sample.
        assert!(q.entries.len() <= MAX_QUEUE);
    }
    println!("{{\"n\":{n},\"operation\":\"{operation}\",\"capacity\":{MAX_QUEUE},\"ns\":{times:?},\"composition_ns\":{composition_times:?},\"peak_rss_kib\":{}}}", peak_kib());
}

#[cfg(test)]
mod contract_probes {
    use super::*;

    #[test]
    fn production_capacity_rejections_are_atomic_at_requested_sizes() {
        assert_eq!(MAX_QUEUE, 256);
        for n in [257, 1_000, 10_000, 100_000] {
            let mut q = queue(3);
            let before = q.clone();
            assert_eq!(q.apply(CommandId(8), &SessionCommand::ReplaceQueue {
                expected_revision: q.revision, entries: (0..n).map(entry).collect(),
            }), Err(QueueError::Capacity));
            assert_eq!(q, before);
        }
    }
    #[test]
    fn queue_revision_alone_cannot_validate_undo_across_eof() {
        let mut q = queue(4);
        play(&mut q, 0, 1);
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: entry(2).id,
        }).unwrap();
        let edit_revision = q.revision;
        assert!(q.ended(1).unwrap().is_some());
        accept(&mut q, 2);
        assert_eq!(q.revision, edit_revision);
        assert_eq!(q.accepted.as_ref().unwrap().entry.id, entry(1).id);
        assert_eq!(q.history, vec![entry(0).id]);
    }
    #[test]
    fn whole_state_restore_would_rewind_physical_playback() {
        let mut q = queue(4);
        play(&mut q, 0, 1);
        let snapshot = q.clone();
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: entry(2).id,
        }).unwrap();
        q.ended(1).unwrap(); accept(&mut q, 2);
        assert_ne!(snapshot.accepted, q.accepted);
        assert_ne!(snapshot.history, q.history);
        assert!(snapshot.revision < q.revision);
    }
    #[test]
    fn waiting_only_reinsert_primitive_preserves_current_and_history_after_eof() {
        let mut q = queue(4); play(&mut q, 0, 1);
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: entry(2).id,
        }).unwrap();
        q.ended(1).unwrap(); accept(&mut q, 2);
        let accepted = q.accepted.clone(); let history = q.history.clone();
        // Diagnostic primitive only: no Undo token/admissibility/source authorization exists.
        let mut entries = q.entries.clone(); entries.insert(2, entry(2)); replace(&mut q, entries);
        assert_eq!(q.accepted, accepted); assert_eq!(q.history, history);
        assert_eq!(q.next_candidate().unwrap().id, entry(2).id);
    }
    #[test]
    fn inverse_group_reorder_after_next_can_strand_unplayed_occurrences() {
        let mut q = queue(4); play(&mut q, 0, 1);
        q.apply(CommandId(4), &SessionCommand::Reorder { expected_revision: q.revision,
            order: [0, 3, 1, 2].map(|i| entry(i).id).to_vec(), }).unwrap();
        q.apply(CommandId(5), &SessionCommand::Next).unwrap(); accept(&mut q, 2);
        let accepted = q.accepted.clone(); let history = q.history.clone();
        q.apply(CommandId(6), &SessionCommand::Reorder { expected_revision: q.revision,
            order: [0, 1, 2, 3].map(|i| entry(i).id).to_vec(), }).unwrap();
        assert_eq!(q.accepted, accepted); assert_eq!(q.history, history);
        assert!(q.next_candidate().is_none(), "unplayed B/C are now before current D");
    }
    #[test]
    fn removed_identity_is_not_a_global_tombstone_and_duplicates_stay_distinct() {
        let mut q = queue(3); let original = q.entries[1].clone();
        assert_eq!(q.entries[0].canonical, original.canonical);
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: original.id,
        }).unwrap();
        let mut entries = q.entries.clone(); entries.insert(1, original.clone()); replace(&mut q, entries);
        assert_eq!(q.entries[1], original);
        assert_ne!(q.entries[0].id, q.entries[1].id);
        q.apply(CommandId(5), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: original.id,
        }).unwrap();
        let different = QueueEntry::new(original.id, CanonicalId::new([9;16]).unwrap(),
            original.selected, original.representation, "/fixture/other.flac".into()).unwrap();
        let mut entries = q.entries.clone(); entries.push(different); replace(&mut q, entries);
        // Current identity checks bind live/accepted/pending, not retired lifetime IDs.
        assert_eq!(q.entries.last().unwrap().canonical, CanonicalId::new([9;16]).unwrap());
    }
    #[test]
    fn history_limit_is_independent_of_materialized_length() {
        let mut q = queue(2);
        for generation in 1..=600 { play(&mut q, generation as usize % 2, generation); }
        assert_eq!(q.entries.len(), 2);
        assert_eq!(q.history.len(), MAX_QUEUE);
    }

    #[test]
    fn history_is_a_navigation_stack_not_a_durable_played_ledger() {
        let mut q = queue(3); play(&mut q, 0, 1); play(&mut q, 1, 2);
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: entry(0).id,
        }).unwrap();
        assert_eq!(q.history, vec![entry(0).id]);
        let before = q.clone();
        assert_eq!(q.apply(CommandId(5), &SessionCommand::Previous), Err(QueueError::NoPrevious));
        assert_eq!(q, before, "failed Previous rolls back pruning too");
    }

    #[test]
    fn manual_insert_primitive_returns_to_remaining_order_without_collapsing_duplicates() {
        let mut q = queue(3); play(&mut q, 0, 1);
        let mut entries = q.entries.clone(); entries.insert(1, entry(3)); replace(&mut q, entries);
        assert_eq!(q.entries.iter().map(|e| e.id).collect::<Vec<_>>(),
                   [0, 3, 1, 2].map(|i| entry(i).id));
        q.ended(1).unwrap(); accept(&mut q, 2);
        assert_eq!(q.accepted.as_ref().unwrap().entry.id, entry(3).id);
        assert_eq!(q.next_candidate().unwrap().id, entry(1).id);
        assert_eq!(q.entries[0].canonical, q.entries[1].canonical);
    }

    #[test]
    fn inverse_primitive_with_stale_edit_revision_is_atomic() {
        let mut q = queue(4); play(&mut q, 0, 1);
        let original = q.entries.clone();
        q.apply(CommandId(4), &SessionCommand::RemoveOccurrence {
            expected_revision: q.revision, occurrence: entry(2).id,
        }).unwrap();
        let edit_revision = q.revision;
        q.apply(CommandId(5), &SessionCommand::Reorder {
            expected_revision: q.revision, order: [0, 3, 1].map(|i| entry(i).id).to_vec(),
        }).unwrap();
        let before = q.clone();
        assert_eq!(q.apply(CommandId(6), &SessionCommand::ReplaceQueue {
            expected_revision: edit_revision, entries: original,
        }), Err(QueueError::StaleRevision));
        assert_eq!(q, before);
    }
}
