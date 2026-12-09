//! Live SDK experiments; never used by the production owner or process callback.
#![forbid(unsafe_code)]
use super::*;
use crate::TerminalState;
use std::{os::fd::AsFd, os::unix::net::UnixDatagram, time::Instant};
thread_local! {
    static FLUSHES: Cell<u64> = const { Cell::new(0) };
    static ACTIVES: Cell<u64> = const { Cell::new(0) };
    static DRAINED: Cell<u64> = const { Cell::new(0) };
    static STATES: Cell<([i32;16],usize)> = const { Cell::new(([0;16],0)) };
}
pub(in super::super) fn flush_committed() {
    FLUSHES.with(|v| v.set(v.get() + 1));
}
pub(in super::super) fn set_active_called() {
    ACTIVES.with(|v| v.set(v.get() + 1));
}
pub(in super::super) fn drained_observed() {
    DRAINED.with(|v| v.set(v.get() + 1));
}
pub(in super::super) fn state_observed(state: i32) {
    STATES.with(|v| {
        let (mut a, n) = v.get();
        if n < a.len() {
            a[n] = state;
        }
        v.set((a, n + 1));
    });
}
fn reset() {
    FLUSHES.with(|v| v.set(0));
    ACTIVES.with(|v| v.set(0));
    DRAINED.with(|v| v.set(0));
    STATES.with(|v| v.set(([0; 16], 0)));
}
fn drive(o: &mut Owner<'_>, fd: &UnixDatagram, predicate: impl Fn(&Owner<'_>) -> bool) {
    let start = Instant::now();
    while !predicate(o) {
        assert!(
            start.elapsed() < Duration::from_secs(10),
            "native watchdog, not an ordering oracle"
        );
        o.dispatch(fd.as_fd()).unwrap();
    }
}
#[test]
#[ignore = "live PipeWire 1.6.9 native drain mutation diagnostic"]
fn native_terminal_set_active_experiment() {
    println!("AE210R2_NATIVE_START pid={}", std::process::id());
    let fd0 = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let th0 = std::fs::read_dir("/proc/self/task").unwrap().count();
    let (wake, _writer) = UnixDatagram::pair().unwrap();
    let mut rt = crate::PipeWireRuntime::new().unwrap();
    let mut totals = [0u64; 4];
    for mode in ['A', 'B', 'C', 'D'] {
        for iteration in 0..100 {
            reset();
            let (c, expected) = consumer(4096);
            audit::expect(expected);
            let mut o = Owner::new(&rt.owner, c).unwrap();
            let epoch = o.epoch();
            let spec = BatchSpec::MediaFrames {
                media_frames: 4096,
                max_output_frames: 16384,
            };
            if mode == 'A' || mode == 'B' {
                CANCEL_POINT.with(|v| v.set(3));
                CANCELLED.with(|v| v.set(false));
                assert_eq!(
                    o.run(spec, Some(Duration::from_secs(10))),
                    Err(OutputError::UnmatchedDrain)
                );
                assert!(matches!(o.terminal_state(), TerminalState::Committed(_)));
                assert_eq!(
                    DRAINED.with(Cell::get),
                    0,
                    "commit hook yields before any drained delivery"
                );
                o.probe_native_active(false).unwrap();
                o.probe_native_active(true).unwrap();
                CANCEL_POINT.with(|v| v.set(0));
                CANCELLED.with(|v| v.set(false));
                let before = o.stats().process_callbacks;
                // Real native requests resume after do_stop_drain; no sleep or
                // timeout is used to decide a race. Absence is a finite observed
                // window; exact source proves the original drain flags were erased.
                drive(&mut o, &wake, |o| {
                    o.stats().process_callbacks >= before + 8 || o.stats().matched_drains > 0
                });
                o.settle_for_diagnostics().unwrap();
                assert_eq!(
                    o.stats().matched_drains,
                    0,
                    "native suspend cannot preserve the committed drain"
                );
                if mode == 'B' {
                    o.probe_native_reflush().unwrap();
                    drive(&mut o, &wake, |o| o.stats().matched_drains == 1);
                }
            } else {
                o.start_managed(spec).unwrap();
                if mode == 'D' {
                    // Producer already sealed; real final media remains queued.
                    let tail = o.queued_frames();
                    assert!(tail > 0);
                    o.set_active(false).unwrap();
                    o.settle_for_diagnostics().unwrap();
                    assert_eq!(o.queued_frames(), tail);
                    assert_eq!(FLUSHES.with(Cell::get), 0);
                    o.set_active(true).unwrap();
                }
                drive(&mut o, &wake, |o| {
                    matches!(o.terminal_state(), TerminalState::Ready(_))
                });
                let ready = o.terminal_state();
                let before = o.stats();
                o.set_active(false).unwrap();
                assert_eq!(o.commit_terminal(), Err(OutputError::InvalidState));
                o.settle_for_diagnostics().unwrap();
                assert_eq!(o.terminal_state(), ready);
                assert_eq!(FLUSHES.with(Cell::get), 0);
                assert_eq!(
                    o.stats().accepted_media_frames,
                    before.accepted_media_frames
                );
                o.set_active(true).unwrap();
                let id = o.commit_terminal().unwrap();
                let active_calls = ACTIVES.with(Cell::get);
                for _ in 0..3 {
                    assert_eq!(
                        o.set_active(false),
                        Err(OutputError::TerminalCompletionCommitted)
                    );
                }
                assert_eq!(ACTIVES.with(Cell::get), active_calls);
                assert_eq!(o.set_active(true), Err(OutputError::InvalidState));
                assert_eq!(o.terminal_state(), TerminalState::Committed(id));
                assert_eq!(
                    o.commit_terminal(),
                    Err(OutputError::TerminalCompletionCommitted)
                );
                drive(&mut o, &wake, |o| o.stats().matched_drains == 1);
                let final_stats = o.stats();
                o.probe_duplicate_drained();
                assert_eq!(o.stats(), final_stats);
                assert!(matches!(o.terminal_state(), TerminalState::Completed(_)));
                assert_eq!(FLUSHES.with(Cell::get), 1);
            }
            assert_eq!(o.epoch(), epoch);
            assert_eq!(o.stats().accepted_media_frames, 4096);
            assert_eq!(audit::observed(), (8192, 0));
            assert_eq!(o.stats().native_errors, 0);
            assert_eq!(o.stats().matched_drains, u64::from(mode != 'A'));
            totals[(mode as u8 - b'A') as usize] += o.stats().matched_drains;
            let (states, n) = STATES.with(Cell::get);
            println!(
                "AE210R2_NATIVE {{\"mode\":\"{mode}\",\"iteration\":{iteration},\"epoch\":{epoch},\"stream\":\"{:p}\",\"accepted_media\":4096,\"matched_drains\":{},\"native_drained_callbacks\":{},\"injected_duplicate_callbacks\":{},\"state_callbacks\":{:?},\"flushes\":{},\"native_flags\":\"private; source audit only\"}}",
                o.stream.unwrap().as_ptr(),
                o.stats().matched_drains,
                DRAINED.with(Cell::get) - u64::from(mode == 'C' || mode == 'D'),
                u64::from(mode == 'C' || mode == 'D'),
                &states[..n.min(16)],
                FLUSHES.with(Cell::get) + u64::from(mode == 'B')
            );
            o.close();
            drop(o);
            assert_eq!(live(), [1, 1, 1, 1, 0, 0, 0]);
        }
    }
    rt.close();
    drop(rt);
    drop(wake);
    drop(_writer);
    assert_eq!(live(), [0; 7]);
    assert_eq!(std::fs::read_dir("/proc/self/fd").unwrap().count(), fd0);
    assert_eq!(std::fs::read_dir("/proc/self/task").unwrap().count(), th0);
    let a = audit::snapshot();
    assert_eq!(a[0], 0);
    assert_eq!(a[1], 0);
    println!(
        "AE210R2_NATIVE_FINAL matched={totals:?} iterations_per_mode=100 callback_alloc=0 callback_realloc=0 owners=0 fd_restored=true threads_restored=true"
    );
}
