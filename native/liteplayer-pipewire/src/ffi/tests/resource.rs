#![forbid(unsafe_code)]
use super::*;
use std::io::{Read, Write};
use std::os::fd::AsFd;
fn resource_sample(mode: &str, cycle: u64, mut runtime: Option<&mut crate::PipeWireRuntime>) {
    let d = super::super::diagnostics::snapshot();
    let m = super::super::diagnostics::memory();
    let stage = if runtime.is_some() {
        "checkpoint"
    } else {
        "released"
    };
    println!(
        "RESOURCE {{\"mode\":\"{mode}\",\"cycle\":{cycle},\"stage\":\"{stage}\",\"pid\":{},\"mallinfo2\":{:?},\"rust_live\":{},\"owners\":{:?},\"created\":{:?},\"destroyed\":{:?},\"sources\":{:?},\"callback_alloc\":{},\"callback_realloc\":{}}}",
        std::process::id(),
        m,
        d.rust_live_bytes,
        d.owners,
        d.totals[0],
        d.totals[1],
        d.sources,
        d.callback[0],
        d.callback[1]
    );
    std::io::stdout().flush().unwrap();
    let input = std::io::stdin();
    while !super::super::diagnostics::input_ready() {
        if let Some(ref mut r) = runtime {
            r.dispatch(input.as_fd()).unwrap();
        } else {
            break;
        }
    }
    std::io::stdin().read_exact(&mut [0]).unwrap();
}
#[test]
#[ignore = "version-matched historical cancellation diagnostic, memory gate reported separately"]
fn native_resource_cancellation() {
    let mode = std::env::var("LP_HMODE").unwrap_or("H2".into());
    let audited = mode != "H3";
    super::super::diagnostics::resource_observer(if mode == "H1" {
        1
    } else if audited {
        2
    } else {
        0
    });
    println!("RESOURCE_READY {{\"pid\":{}}}", std::process::id());
    use std::io::{Read, Write};
    std::io::stdout().flush().unwrap();
    std::io::stdin().read_exact(&mut [0]).unwrap();
    let fd0 = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let th0 = std::fs::read_dir("/proc/self/task").unwrap().count();
    let mut runtime = crate::PipeWireRuntime::new().unwrap();
    resource_sample(&mode, 0, Some(&mut runtime));
    let baseline = [1, 1, 1, 1, 0, 0, 0];
    let mut callbacks = 0;
    let mut accepted = 0;
    let mut warm = Vec::new();
    let anon = || {
        let s = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        s.lines()
            .find_map(|l| l.strip_prefix("Anonymous:"))
            .unwrap()
            .split_whitespace()
            .next()
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    // Source-specific nonzero/asymmetric bit pattern is audited inside real process.
    // 1000 sequential outputs satisfy both native replacement and warm-memory gates.
    for cycle in 0..1000 {
        let point = if cycle < 3 { cycle as u8 + 1 } else { 1 };
        let (mut producer, c) = PcmRingBuffer::new(format(), 4096).unwrap().split();
        let mut block = PcmBlock::with_capacity(format(), 4096).unwrap();
        block.resize_frames(4096).unwrap();
        for (i, lr) in block
            .samples_mut()
            .as_chunks_mut::<2>()
            .0
            .iter_mut()
            .enumerate()
        {
            lr[0] = (cycle + 1) as f32 / 1048576.0 + (i % 17) as f32 / 33554432.0;
            lr[1] = -lr[0] * 0.5;
        }
        producer.write_block_from(&block, 0).unwrap();
        if audited {
            audit::expect(block.samples().to_vec());
        }
        CANCELLED.with(|v| v.set(false));
        CANCEL_POINT.with(|v| v.set(point));
        let mut owner = Owner::new(&runtime.owner, c).unwrap();
        // Point1: partially accepted with residual ring; point2: sealed awaiting
        // drain action; point3: actual successful flush, pending drained callback.
        let spec = BatchSpec::OutputFrames(if point == 1 { 8192 } else { 32 });
        assert_eq!(
            owner.run(spec, Some(Duration::from_secs(5))),
            Err(OutputError::UnmatchedDrain)
        );
        assert!(cancelled());
        let stats = owner.stats();
        assert!(stats.accepted_media_frames > 0);
        assert_eq!(stats.native_errors, 0);
        assert_eq!(stats.matched_drains, 0);
        if audited {
            assert_eq!(
                audit::observed(),
                (stats.accepted_media_frames as usize * 2, 0)
            );
        }
        assert!(producer.queued_frames() > 0);
        let s = owner.callback.state.borrow();
        let b = s.batch.unwrap();
        assert_eq!(b.flush_ok, point == 3);
        assert!(s.result.is_none());
        drop(s);
        callbacks += stats.process_callbacks;
        accepted += stats.accepted_media_frames;
        owner.close();
        owner.close();
        assert_eq!(owner.stats(), stats);
        drop(owner);
        drop(producer);
        drop(block);
        assert_eq!(live(), baseline);
        if cycle % 100 == 99 {
            if audited {
                memory_checkpoint(cycle + 1);
                warm.push(anon());
            }
            resource_sample(&mode, (cycle + 1) as u64, Some(&mut runtime));
        }
        CANCEL_POINT.with(|v| v.set(0));
        CANCELLED.with(|v| v.set(false));
    }
    let span = if audited {
        let warm = &warm[1..];
        warm.iter().max().unwrap() - warm.iter().min().unwrap()
    } else {
        0
    };
    println!(
        "RESOURCE_HISTORICAL {{\"mode\":\"{mode}\",\"source_anon_span_kib\":{},\"source_rss_gate_pass\":{},\"old_threshold_kib\":32,\"measurement_in_target\":{audited}}}",
        if audited { span as i64 } else { -1 },
        audited && span <= 32
    );
    // Actual existing safe public output close API, before first media, no drain.
    // Private harness above exercises the pending native call yield with no new unsafe.
    for media in [0, 4096] {
        let (consumer, _) = consumer(media);
        let mut output = runtime
            .output(crate::OutputConfig::new(format()).unwrap(), consumer)
            .unwrap();
        output.close();
        output.close();
        assert_eq!(output.state(), BackendState::Closed);
        assert_eq!(output.stats().process_callbacks, 0);
        drop(output);
        assert_eq!(live(), baseline);
    }
    for step in 4..=6 {
        FAULT.with(|v| v.set(step));
        let (consumer, _) = consumer(0);
        assert!(
            runtime
                .output(crate::OutputConfig::new(format()).unwrap(), consumer)
                .is_err()
        );
        FAULT.with(|v| v.set(0));
        assert_eq!(live(), baseline);
    }
    runtime.close();
    runtime.close();
    drop(runtime);
    resource_sample(&mode, 1000, None);
    assert_eq!(live(), [0; 7]);
    let fd1 = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let th1 = std::fs::read_dir("/proc/self/task").unwrap().count();
    assert_eq!(fd0, fd1);
    assert_eq!(th0, th1);
    let totals = TOTAL.with(Cell::get);
    assert_eq!(totals[0], totals[1]);
    let a = audit::snapshot();
    assert_eq!(a[0], 0);
    assert_eq!(a[1], 0);
    println!(
        "AE28_PW {{\"runtime_contexts\":1,\"outputs\":1002,\"cancelled_active_outputs\":1000,\"before_first_media_closes\":2,\"partial_output_faults\":3,\"callbacks\":{callbacks},\"accepted_frames\":{accepted},\"normal_cancel_flushes\":0,\"cancelled_pending_flushes\":1,\"matched_drains\":0,\"stale_pcm\":0,\"stale_submissions\":0,\"fd_before\":{fd0},\"fd_after\":{fd1},\"threads_before\":{th0},\"threads_after\":{th1},\"anonymous_warm_span_kib\":{span},\"owners_created\":{:?},\"owners_destroyed\":{:?},\"callback_allocations\":{},\"callback_reallocations\":{},\"native_errors\":0}}",
        totals[0], totals[1], a[0], a[1]
    );
}
