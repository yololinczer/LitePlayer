//! Live automatic 44.1 kHz multi-seek regression on the production
//! AutomaticLocal path (no caller mapping). Forward, backward, alternating,
//! near-EOF and final-sample chains, each step played to Ended; final-epoch
//! frame accounting must equal the AE2.14-R2 full-drain canonical reference.
#![forbid(unsafe_code)]
mod live {
    use liteplayer_core::MediaPosition;
    use liteplayer_engine::PlaybackState;
    use liteplayer_runtime::*;
    use std::{
        thread,
        time::{Duration, Instant},
    };

    const TOTAL: u128 = 220_500;
    const WATCHDOG: Duration = Duration::from_secs(15);

    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Result<Snapshot, RuntimeError> {
        h.try_command(c)?.wait_timeout(WATCHDOG).expect("watchdog")
    }
    fn until(h: &PlaybackHandle, what: &str, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
        let start = Instant::now();
        loop {
            let s = command(h, RuntimeCommand::Snapshot).unwrap();
            if p(&s) {
                return s;
            }
            assert!(
                start.elapsed() < WATCHDOG,
                "watchdog waiting for {what}: {s:?}"
            );
            thread::sleep(Duration::from_millis(1));
        }
    }
    fn fds() -> usize {
        std::fs::read_dir("/proc/self/fd").unwrap().count()
    }
    fn tail_ns(tail: u128) -> u128 {
        (TOTAL - tail) * 1_000_000_000 / 44100
    }
    /// tail -> full-drain canonical 48 kHz frames for full441.m4a, from the
    /// AE2.14-R2 near-EOF helper reference (SWR 6.3.103, near-eof-helper-4096.csv,
    /// sha256 8eabf4cccb89f212b233e9166e4933096cd3ca82e173335da701ba7cb16139ff).
    /// SWR 7.6.100 reproduced these rows byte-for-byte (Phase 4C-A).
    fn reference(tail: u128) -> u64 {
        match tail {
            1 => 1,
            2 => 2,
            31 => 34,
            64 => 70,
            4096 => 4458,
            _ => unreachable!("no reference row for tail {tail}"),
        }
    }
    fn seek(h: &PlaybackHandle, tail: u128) -> Snapshot {
        let requested = MediaPosition::from_nanos(tail_ns(tail)).unwrap();
        let before = command(h, RuntimeCommand::Snapshot).unwrap();
        let s = match command(
            h,
            RuntimeCommand::Seek {
                position: requested,
            },
        ) {
            Ok(s) => s,
            Err(e) => panic!(
                "seek tail {tail} -> {e:?}; before: state={:?} execution={:?} presentation={:?} eof_stage={:?} produced={} accepted={}",
                before.state,
                before.execution,
                before.presentation,
                before.eof.stage,
                before.media.produced_frames,
                before.output.accepted_media_frames
            ),
        };
        let seek = s.seek.unwrap();
        assert!(seek.completed, "tail {tail}: {s:?}");
        let actual = seek.actual.unwrap();
        assert!(actual >= requested);
        // Source precision: below one 44.1 kHz source sample.
        assert!((actual.as_nanos() - tail_ns(tail)) * 44100 < 1_000_000_000);
        s
    }

    struct Step {
        name: &'static str,
        /// Seeks applied before the final one; odd indices are issued while Playing
        /// after a short playback interval, even indices while Paused.
        chain: &'static [u128],
        final_tail: u128,
        final_paused: bool,
    }

    const STEPS: &[Step] = &[
        Step {
            name: "forward",
            chain: &[200_000, 150_000, 100_000, 50_000],
            final_tail: 4096,
            final_paused: true,
        },
        Step {
            name: "backward",
            chain: &[2, 31, 64, 4096, 50_000, 150_000, 200_000],
            final_tail: 4096,
            final_paused: false,
        },
        Step {
            name: "alternating",
            chain: &[100_000, 2, 150_000, 31, 200_000, 4096, 120_000],
            final_tail: 64,
            final_paused: true,
        },
        Step {
            name: "near-eof-4096",
            chain: &[],
            final_tail: 4096,
            final_paused: false,
        },
        Step {
            name: "near-eof-64",
            chain: &[],
            final_tail: 64,
            final_paused: true,
        },
        Step {
            name: "near-eof-31",
            chain: &[],
            final_tail: 31,
            final_paused: false,
        },
        Step {
            name: "near-eof-2",
            chain: &[],
            final_tail: 2,
            final_paused: true,
        },
        Step {
            name: "last-sample-paused",
            chain: &[4096, 64],
            final_tail: 1,
            final_paused: true,
        },
        Step {
            name: "last-sample-playing",
            chain: &[31, 2, 4096],
            final_tail: 1,
            final_paused: false,
        },
    ];

    pub fn run() {
        let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
        let fd_baseline = fds();
        let mut rt = PlaybackRuntime::new().unwrap();
        let h = rt.handle();
        let mut ended = 0_u64;
        for step in STEPS {
            command(
                &h,
                RuntimeCommand::Open(SourceSpec::AutomaticLocal(fixture.clone())),
            )
            .unwrap();
            let opened = until(&h, "automatic can_seek", |s| {
                s.state == PlaybackState::Playing && s.capabilities.can_seek
            });
            assert_eq!(
                opened.capabilities.origin,
                TimelineOriginConfidence::AutomaticVerified
            );
            assert_eq!(opened.worker.input_opens, 1);
            command(&h, RuntimeCommand::Pause).unwrap();
            until(&h, "paused", |s| s.execution == ExecutionState::Paused);
            // Never resume onto a suffix short enough to reach Terminal Commitment
            // during the 20 ms play interval: Seek after commitment is rejected by
            // the documented R2 contract (TerminalCompletionCommitted).
            let mut prev = TOTAL;
            for (i, tail) in step.chain.iter().enumerate() {
                let playing = i % 2 == 1 && prev >= 2048;
                prev = *tail;
                if playing {
                    command(&h, RuntimeCommand::Resume).unwrap();
                    until(&h, "running", |s| s.execution == ExecutionState::Running);
                    thread::sleep(Duration::from_millis(20));
                }
                let s = seek(&h, *tail);
                assert_eq!(
                    s.state,
                    if playing {
                        PlaybackState::Playing
                    } else {
                        PlaybackState::Paused
                    },
                    "{}:{tail}",
                    step.name
                );
                if playing {
                    command(&h, RuntimeCommand::Pause).unwrap();
                    until(&h, "paused", |s| s.execution == ExecutionState::Paused);
                }
            }
            assert!(
                step.final_paused || prev >= 2048,
                "{}: playing final needs a long prior suffix",
                step.name
            );
            if !step.final_paused {
                command(&h, RuntimeCommand::Resume).unwrap();
                until(&h, "running", |s| s.execution == ExecutionState::Running);
                thread::sleep(Duration::from_millis(20));
            }
            let done = seek(&h, step.final_tail);
            if step.final_paused {
                assert_eq!(done.execution, ExecutionState::Paused);
                assert!(!done.output_active);
                command(&h, RuntimeCommand::Resume).unwrap();
            }
            let s = until(&h, "Ended", |s| s.state == PlaybackState::Ended);
            ended += 1;
            let summary = s.eof.summary.unwrap();
            let expected = reference(step.final_tail);
            let row = format!(
                "AUTOMATIC_MULTISEEK {{\"step\":\"{}\",\"chain\":{:?},\"final_tail\":{},\"final_paused\":{},\"ended_count\":{},\"session_flushes\":{},\"matched_drains\":{},\"produced\":{},\"accepted_media\":{},\"accepted_silent\":{},\"reference_canonical\":{},\"playable_samples\":{},\"endpoint_ns\":{},\"input_opens\":{},\"decoders\":{}}}",
                step.name,
                step.chain,
                step.final_tail,
                step.final_paused,
                s.eof.ended_count,
                s.eof.session_flushes,
                s.output.matched_drains,
                summary.media.produced_frames,
                s.output.accepted_media_frames,
                s.output.accepted_silent_frames,
                expected,
                summary.playable_samples,
                summary.endpoint.as_nanos(),
                s.worker.input_opens,
                s.worker.decoder_constructions
            );
            println!("{row}");
            assert_eq!(s.eof.ended_count, ended, "{row}");
            assert_eq!(s.eof.session_flushes, 1, "{row}");
            assert_eq!(s.output.matched_drains, 1, "{row}");
            assert_eq!(summary.playable_samples, step.final_tail as u64, "{row}");
            assert_eq!(summary.media.produced_frames, expected, "{row}");
            assert_eq!(s.output.accepted_media_frames, expected, "{row}");
            assert_eq!(s.output.accepted_silent_frames, 0, "{row}");
            assert!(
                summary.endpoint.as_nanos() <= 5_000_000_000
                    && 5_000_000_000 - summary.endpoint.as_nanos() <= 1,
                "{row}"
            );
            assert_eq!(s.worker.input_opens, 1, "{row}");
            assert_eq!(s.worker.decoder_constructions, 1, "{row}");
        }
        let final_snapshot = rt.shutdown().unwrap();
        assert_eq!(final_snapshot.state, PlaybackState::Shutdown);
        #[cfg(feature = "diagnostics")]
        assert_eq!(final_snapshot.diagnostic.owners, [0; 7]);
        drop(h);
        drop(rt);
        let fd_final = fds();
        println!(
            "AUTOMATIC_MULTISEEK_FINAL {{\"steps\":{},\"ended\":{ended},\"fd_baseline\":{fd_baseline},\"fd_final\":{fd_final}}}",
            STEPS.len()
        );
        assert!(
            fd_final <= fd_baseline,
            "fd {fd_final} > baseline {fd_baseline}"
        );
    }
}

#[test]
#[ignore = "live automatic 44.1k multi-seek chains, each step to Ended against R2 canonical frames"]
fn automatic_441_multiseek_each_step_to_ended() {
    live::run();
}
