//! Measure actual authorization separately from source-index metadata lookup.
use liteplayer_library::{d1_research::{index::*, probe, Renewal}, *};
use liteplayer_queue::QueueEntryId;
use serde_json::json;
use std::{path::Path, time::Instant};

fn fds() -> usize { std::fs::read_dir("/proc/self/fd").unwrap().count() }

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let db = Path::new(&args[1]);
    let (inputs, _) = load(db, 100, 23456789).unwrap();
    assert_eq!(inputs.len(), 100);
    let library = Library::open(db).unwrap();
    let mut reader = library.reader().unwrap();
    // Fixed layout order and warm filesystem; this is not a cold-cache SLA.
    for policy in [Policy::R1, Policy::R2] {
        for mode in [Mode::Baseline, Mode::Interned, Mode::Arena] {
            let batch = build(inputs.clone(), inputs.len(), mode, policy, 0, false).unwrap().0;
            let mut samples = Vec::new();
            for (i, cold) in inputs.iter().enumerate() {
                let key = batch.key_at(i).unwrap();
                assert!(equivalent(cold, &batch.snapshot().reconstruct(key).unwrap()));
                let id = QueueEntryId::new((i as u128 + 1).to_le_bytes()).unwrap();
                let before = fds();
                probe::install(None);
                let start = Instant::now();
                let lease = if mode == Mode::Baseline {
                    let renewal = match policy {
                        Policy::R1 => Renewal::StrictFrozen,
                        Policy::R2 => Renewal::SameIdentityCurrentRevision,
                    };
                    cold.bind(&mut reader, renewal, id, &Cancellation::default()).unwrap()
                } else {
                    batch.snapshot().bind(key, &mut reader, id, &Cancellation::default()).unwrap()
                };
                let bind_ns = start.elapsed().as_nanos();
                let stats = probe::stats();
                assert_eq!(lease.entry.id, id);
                assert_eq!(stats.bytes, cold.candidate().stamp.size);
                drop(lease);
                assert_eq!(fds(), before);
                samples.push(json!({"bind_ns": bind_ns, "hash_wall_ns": stats.hash_wall_ns,
                    "hash_cpu_ns": stats.hash_cpu_ns, "hash_bytes": stats.bytes,
                    "fd_after_drop_delta": 0}));
            }
            println!("{}", json!({"status":"PASS", "mode":format!("{mode:?}"),
                "policy":format!("{policy:?}"), "sources":inputs.len(), "samples":samples,
                "scope":"warm real 574-byte corpus; fixed layout order; direct unchanged D1 bind baseline; compact B/C adapter; not native preparation"}));
        }
    }
}
