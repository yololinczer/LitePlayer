//! Differential replay against the frozen pre-C implementation; compare every step.
mod types { pub use liteplayer_queue::*; }
#[path = "support/reference_reducer.rs"]
mod reference;
use liteplayer_queue::*;

fn entry(n: u64) -> QueueEntry {
    QueueEntry::new(QueueEntryId::new((n as u128 + 1).to_be_bytes()).unwrap(),
        CanonicalId::new([1;16]).unwrap(), SelectedSourceId::new([2;32]).unwrap(),
        RepresentationId::new([3;32]).unwrap(), "/fixture/same.flac".into()).unwrap()
}
fn same(q: &QueueReducer, r: &reference::QueueReducer) {
    assert_eq!(format!("{q:?}"), format!("{r:?}"));
    assert!(q.entries.len() <= MAX_QUEUE);
    assert!(q.history.len() <= MAX_QUEUE);
    let ids: std::collections::HashSet<_> = q.entries.iter().map(|e| e.id).collect();
    assert_eq!(ids.len(), q.entries.len());
    if let Some(a) = &q.accepted { assert_eq!(a.detached, !ids.contains(&a.entry.id)); }
}
fn apply(q: &mut QueueReducer, r: &mut reference::QueueReducer, c: SessionCommand) {
    let before = q.clone();
    let result = q.apply(CommandId(7), &c);
    assert_eq!(format!("{result:?}"), format!("{:?}", r.apply(CommandId(7), &c)), "{c:?}");
    if result.is_err() { assert_eq!(*q, before); }
    same(q, r);
}
#[test]
fn deterministic_stateful_differential_replay() {
    for seed in [1u64, 17, 42, 0xabcdef, 0x87654321, u64::MAX] {
        let (mut q, mut r) = (QueueReducer::default(), reference::QueueReducer::default());
        let mut random = seed;
        for step in 0..2000u64 {
            random = random.wrapping_mul(6364136223846793005).wrapping_add(1);
            let n = (random >> 32) % 16;
            let revision = if random & 31 == 0 { q.revision.wrapping_sub(1) } else { q.revision };
            let command = match random % 14 {
                0 => SessionCommand::ReplaceQueue { expected_revision: revision, entries: (0..n).map(entry).collect() },
                1 | 2 => {
                    let mut entries = q.entries.clone();
                    let at = if random % 14 == 1 { entries.len() } else { 1.min(entries.len()) };
                    entries.insert(at, entry(16 + step));
                    SessionCommand::ReplaceQueue { expected_revision: revision, entries }
                }
                3 => SessionCommand::RemoveOccurrence { expected_revision: revision, occurrence: entry(n).id },
                4 => { let mut order: Vec<_> = q.entries.iter().rev().map(|e| e.id).collect();
                    if random & 16 == 0 { order.push(entry(n).id); }
                    SessionCommand::Reorder { expected_revision: revision, order } }
                5 => SessionCommand::PlayOccurrence { expected_revision: revision, occurrence: entry(n).id },
                6 => SessionCommand::Next,
                7 => SessionCommand::Previous,
                8 => SessionCommand::Stop,
                9 => SessionCommand::Pause,
                10 => SessionCommand::Resume,
                11 => { // EOF is owner-side and does not bump the queue revision.
                    let generation = q.accepted.as_ref().map_or(0, |a| a.generation);
                    assert_eq!(q.ended(generation), r.ended(generation));
                    same(&q, &r); continue;
                }
                12 => { // Owner-side Undo inverse; original duplicate/error behavior retained.
                    let ids = [entry(n).id];
                    assert_eq!(q.remove_waiting_insertions(revision, &ids, None),
                        r.remove_waiting_insertions(revision, &ids, None));
                    same(&q, &r); continue;
                }
                _ => {
                    let right = q.entries.first().map(|e| e.id);
                    assert_eq!(q.restore_waiting_occurrence(revision, entry(16 + step), None, right),
                        r.restore_waiting_occurrence(revision, entry(16 + step), None, right));
                    same(&q, &r); continue;
                }
            };
            apply(&mut q, &mut r, command);
            if let Some(p) = q.pending.clone() {
                let generation = step + 1;
                assert_eq!(q.bind_open(p.intent, generation), r.bind_open(p.intent, generation));
                same(&q, &r);
                assert_eq!(q.activate(generation, generation, 1), r.activate(generation, generation, 1));
                same(&q, &r);
            }
        }
    }
}
#[test]
fn invalid_permutations_identity_precedence_and_overflow_match_reference() {
    for accepted in [false, true] {
        let (mut q, mut r) = (QueueReducer::default(), reference::QueueReducer::default());
        apply(&mut q, &mut r, SessionCommand::ReplaceQueue { expected_revision: 0, entries: (0..4).map(entry).collect() });
        if accepted {
            let revision = q.revision;
            apply(&mut q, &mut r, SessionCommand::PlayOccurrence { expected_revision: revision, occurrence: entry(0).id });
        }
        for ids in [vec![0,1,1,3], vec![0,1,2,99], vec![], vec![3,2,1,0]] {
            let revision = q.revision;
            apply(&mut q, &mut r, SessionCommand::Reorder { expected_revision: revision, order: ids.into_iter().map(|n| entry(n).id).collect() });
        }
        let mut changed = entry(0); changed.canonical = CanonicalId::new([9;16]).unwrap();
        for entries in [vec![changed.clone(), changed], vec![entry(1),entry(1)], (0..257).map(entry).collect()] {
            let revision = q.revision;
            apply(&mut q, &mut r, SessionCommand::ReplaceQueue { expected_revision: revision, entries });
        }
        q.revision = u64::MAX; r.revision = u64::MAX;
        apply(&mut q, &mut r, SessionCommand::Reorder { expected_revision: u64::MAX, order: (0..4).map(|n| entry(n).id).collect() });
        apply(&mut q, &mut r, SessionCommand::ReplaceQueue { expected_revision: u64::MAX, entries: vec![entry(0)] });
    }
}
