//! Actual native process callback, one stream, exact split and retirement proof.
#![forbid(unsafe_code)]
use super::*;
use std::{os::fd::AsFd, os::unix::net::UnixDatagram, time::Instant};
fn indexed(first: usize, frames: usize) -> (PcmConsumer, Vec<f32>) {
    let (mut p, c) = PcmRingBuffer::new(format(), frames.max(1)).unwrap().split();
    let mut block = PcmBlock::with_capacity(format(), frames.max(1)).unwrap();
    block.resize_frames(frames).unwrap();
    for (i, lr) in block
        .samples_mut()
        .as_chunks_mut::<2>()
        .0
        .iter_mut()
        .enumerate()
    {
        let x = (first + i + 1) as f32 / 32768.;
        *lr = [x, -x];
    }
    let expected = block.samples().to_vec();
    p.write_block_from(&block, 0).unwrap();
    (c, expected)
}
#[test]
#[ignore = "requires certified live PipeWire; explicit AE3 owner-loop handoff certification"]
fn native_handoff_same_buffer_and_paused_retirement() {
    let mut runtime = crate::PipeWireRuntime::new().unwrap();
    let (wake, _writer) = UnixDatagram::pair().unwrap();
    for (a, b, paused) in [
        (1, 23, false),
        (511, 513, false),
        (4096, 4096, false),
        (0, 23, true),
    ] {
        let (c, mut expected) = indexed(0, a);
        let (next, tail) = indexed(a, b);
        expected.extend(tail);
        audit::expect(expected);
        let mut output = Owner::new(&runtime.owner, c).unwrap();
        let epoch = output.epoch();
        output
            .prepare_managed(BatchSpec::OutputFrames(u64::MAX))
            .unwrap();
        if a > 0 {
            output.seal_media(a as u64).unwrap();
        }
        output
            .arm_handoff(next, 1, Some(a as u64), Some(b as u64))
            .unwrap();
        let allocations = audit::snapshot();
        let frees = audit::reclaims();
        if paused {
            output.commit_paused_handoff(1).unwrap();
            assert_eq!(output.stats().accepted_media_frames, 0);
        }
        output.set_active(true).unwrap();
        let start = Instant::now();
        let mut notice = None;
        while !matches!(output.terminal_state(), TerminalState::Ready(_)) {
            assert!(start.elapsed() < Duration::from_secs(10));
            output.dispatch(wake.as_fd()).unwrap();
            if let Some(n) = output.take_handoff_commit() {
                notice = Some(n);
            }
        }
        if notice.is_none() {
            notice = output.take_handoff_commit();
        }
        let notice = notice.unwrap();
        assert_eq!(notice.old_media_frames, a as u64);
        assert_eq!(output.epoch(), epoch);
        assert_eq!(output.stats().accepted_media_frames, (a + b) as u64);
        assert_eq!(output.source_stats().accepted_media_frames, b as u64);
        assert_eq!(output.stats().accepted_silent_frames, 0);
        assert_eq!(audit::observed(), ((a + b) * 2, 0));
        assert_eq!(audit::snapshot()[0..2], allocations[0..2]);
        assert_eq!(
            audit::reclaims(),
            frees,
            "old ring must not be freed inside callback"
        );
        output.retire_handoff();
        assert!(
            output
                .callback
                .state
                .borrow_mut()
                .consumer
                .retire()
                .is_none()
        );
        output.commit_terminal().unwrap();
        while !matches!(output.terminal_state(), TerminalState::Completed(_)) {
            assert!(start.elapsed() < Duration::from_secs(10));
            output.dispatch(wake.as_fd()).unwrap();
        }
        output.close();
        println!(
            "AE3_NATIVE_HANDOFF old={a} new={b} paused={paused} wrong=0 silence=0 callback_alloc=0 callback_free=0 output_epoch={epoch}"
        );
    }
    runtime.close();
}
