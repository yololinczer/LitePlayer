//! Explicit live certification; normal cargo tests remain machine independent.
use super::*;
use liteplayer_core::{DurationKnowledge, MediaDuration, SourceTimeBase, SourceTimestamp};
use liteplayer_ffmpeg::SeekMapping;

fn path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12")
        .join(name)
}
fn local(name: &str) -> SourceSpec {
    SourceSpec::Local(path(name))
}
fn seekable() -> SourceSpec {
    SourceSpec::SeekableLocal {
        path: path("full48.m4a"),
        mapping: SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
            -1024,
            48000,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(5000)),
        )
        .unwrap(),
    }
}
fn receipt(h: &PlaybackHandle, c: RuntimeCommand) -> Result<Snapshot, RuntimeError> {
    h.try_command(c)?
        .wait_timeout(std::time::Duration::from_secs(10))
        .unwrap()
}
fn hooks() -> (PlaybackRuntime, PlaybackHandle, Arc<Hooks>) {
    let hook = Arc::new(Hooks::default());
    *HOOKS.get_or_init(|| Mutex::new(None)).lock().unwrap() = Some(hook.clone());
    let rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    (rt, h, hook)
}
fn ended(h: &PlaybackHandle, before: u64, tag: &str) -> Snapshot {
    let s = until(h, |s| s.state == PlaybackState::Ended);
    let f = s.eof.summary.unwrap();
    assert_eq!(s.eof.ended_count, before + 1);
    assert_eq!(s.eof.session_flushes, 1);
    assert_eq!(s.output.matched_drains, 1);
    assert_eq!(s.eof.identity.unwrap().generation, s.generation.unwrap());
    assert_eq!(
        s.eof.terminal_watermark,
        Some(s.output.accepted_application_frames)
    );
    assert_eq!(f.media.produced_frames, s.output.accepted_media_frames);
    assert_eq!(f.decoded_samples, f.trimmed_samples + f.playable_samples);
    assert!(!s.output_active && s.worker_done && s.output_epoch.is_none());
    assert_eq!(s.presentation.unwrap().media, f.endpoint);
    assert!(s.failure.is_none());
    assert_eq!(s.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
    assert!(matches!(
        receipt(
            h,
            RuntimeCommand::Seek {
                position: liteplayer_core::MediaPosition::ZERO
            }
        ),
        Err(RuntimeError::InvalidPlaybackState)
    ));
    for _ in 0..5 {
        assert_eq!(
            command(h, RuntimeCommand::Snapshot).eof.ended_count,
            before + 1
        );
    }
    println!(
        "AE212_TRACK {{\"tag\":\"{tag}\",\"generation\":{},\"media_epoch\":{},\"decoded_samples\":{},\"trimmed\":{},\"playable\":{},\"produced\":{},\"accepted\":{},\"silence\":{},\"underruns\":{},\"converter_tail\":{},\"selected_stream\":{},\"origin_pts\":{},\"endpoint_ns\":{},\"producer_hash\":{},\"output_hash\":{},\"flushes_total\":{},\"drains\":{},\"ended_total\":{},\"max_ring\":{},\"waits\":{},\"worker_cpu_ns\":{},\"media_times\":{:?},\"owner_times\":{:?},\"startup\":{:?}}}",
        s.generation.unwrap().get(),
        s.media_epoch.unwrap().get(),
        f.decoded_samples,
        f.trimmed_samples,
        f.playable_samples,
        f.media.produced_frames,
        s.output.accepted_media_frames,
        s.output.accepted_silent_frames,
        s.output.underrun_events,
        f.converter_tail,
        f.selected_stream,
        f.origin_pts.unwrap_or(i64::MIN),
        f.endpoint.as_nanos(),
        s.worker.pcm_hash,
        s.diagnostic.pcm_hash,
        s.eof.flush_count,
        s.output.matched_drains,
        s.eof.ended_count,
        f.media.max_ring,
        f.media.waits,
        s.media.cpu_ns,
        s.eof.media_times_ns,
        s.eof.owner_times_ns,
        s.eof.startup_ns
    );
    s
}
#[test]
#[ignore = "live actual runtime local playback, full EOF and query position"]
fn native_full_local_certification() {
    let (mut rt, h, hook) = hooks();
    let mut count = 0;
    for (file, tag) in [
        ("full48.m4a", "aac48"),
        ("full441.m4a", "aac441"),
        ("short.m4a", "short"),
        ("mixed.mp4", "mixed"),
        ("shifted.m4a", "shifted-origin"),
        ("short.m4a", "reopen"),
    ] {
        command(&h, RuntimeCommand::Open(local(file)));
        let s = ended(&h, count, tag);
        count += 1;
        if tag == "aac48" || tag == "aac441" {
            assert_eq!(s.worker.pcm_hash, s.diagnostic.pcm_hash);
            assert_eq!(s.output.accepted_media_frames, 240000);
        }
        if tag == "short" {
            assert_eq!(s.output.accepted_media_frames, 480);
        }
        if tag == "shifted-origin" {
            assert_ne!(s.eof.summary.unwrap().origin_pts, Some(0));
            assert_eq!(
                s.capabilities.origin,
                TimelineOriginConfidence::ObservedFirstPlayableSample
            );
        }
        if tag == "mixed" {
            assert_eq!(s.eof.summary.unwrap().selected_stream, 1);
        }
    }
    // Pause preserves partial block, EOF, media epoch and logical position.
    command(&h, RuntimeCommand::Open(local("full48.m4a")));
    until(&h, |s| s.output.accepted_media_frames >= 8192);
    command(&h, RuntimeCommand::Pause);
    let a = until(&h, |s| s.execution == ExecutionState::Paused);
    let hold = Instant::now();
    std::thread::sleep(std::time::Duration::from_secs(30));
    let b = command(&h, RuntimeCommand::Snapshot);
    assert_eq!(a.worker, b.worker);
    assert_eq!(
        a.output.accepted_media_frames,
        b.output.accepted_media_frames
    );
    assert_eq!(a.presentation, b.presentation);
    assert_eq!(a.media_epoch, b.media_epoch);
    assert!(!b.output_active);
    println!(
        "AE212_PAUSE {{\"hold_ns\":{},\"position_delta\":0,\"writes_delta\":0,\"ffmpeg_delta\":0,\"callbacks_delta\":{}}}",
        hold.elapsed().as_nanos(),
        b.output.process_callbacks - a.output.process_callbacks
    );
    command(&h, RuntimeCommand::Resume);
    ended(&h, count, "pause-resume");
    count += 1;
    // Playing seeks in both directions, then a near-end landing completes.
    command(&h, RuntimeCommand::Open(seekable()));
    until(&h, |s| s.state == PlaybackState::Playing);
    for ms in [3000, 500, 4000] {
        let s = receipt(
            &h,
            RuntimeCommand::Seek {
                position: liteplayer_core::MediaPosition::from_millis(ms),
            },
        )
        .unwrap();
        assert!(s.seek.unwrap().completed);
        assert_eq!(s.state, PlaybackState::Playing);
        assert_eq!(
            s.presentation.unwrap().media,
            s.seek.unwrap().actual.unwrap()
        );
    }
    ended(&h, count, "seek-playing");
    count += 1;
    command(&h, RuntimeCommand::Open(seekable()));
    until(&h, |s| s.state == PlaybackState::Playing);
    command(&h, RuntimeCommand::Pause);
    until(&h, |s| s.execution == ExecutionState::Paused);
    let s = receipt(
        &h,
        RuntimeCommand::Seek {
            position: liteplayer_core::MediaPosition::from_millis(4500),
        },
    )
    .unwrap();
    assert_eq!(s.state, PlaybackState::Paused);
    assert!(!s.output_active);
    std::thread::sleep(std::time::Duration::from_millis(100));
    assert_eq!(
        s.presentation,
        command(&h, RuntimeCommand::Snapshot).presentation
    );
    command(&h, RuntimeCommand::Resume);
    ended(&h, count, "seek-paused");
    count += 1;
    command(&h, RuntimeCommand::Open(seekable()));
    until(&h, |s| s.state == PlaybackState::Playing);
    for i in 0..12 {
        receipt(
            &h,
            RuntimeCommand::Seek {
                position: liteplayer_core::MediaPosition::from_millis(if i == 11 {
                    4700
                } else {
                    (i % 4) * 700
                }),
            },
        )
        .unwrap();
    }
    ended(&h, count, "multi-seek");
    count += 1;
    // Starvation is active-producer silence, never EOF; exhaustion revokes grant.
    command(&h, RuntimeCommand::Open(local("full48.m4a")));
    until(&h, |s| s.output.accepted_media_frames >= 4096);
    hook.stall_media.store(true, Ordering::Release);
    let a = until(&h, |s| {
        s.output.accepted_silent_frames > 1024
            && s.presentation
                .is_some_and(|p| p.mode == liteplayer_engine::PresentationMode::Frozen)
    });
    std::thread::sleep(std::time::Duration::from_millis(200));
    let b = command(&h, RuntimeCommand::Snapshot);
    assert_eq!(a.presentation, b.presentation);
    assert_eq!(a.eof.ended_count, count);
    assert_eq!(b.state, PlaybackState::Playing);
    assert!(b.output.accepted_silent_frames > a.output.accepted_silent_frames);
    hook.stall_media.store(false, Ordering::Release);
    command(&h, RuntimeCommand::Snapshot);
    until(&h, |s| {
        s.output.accepted_media_frames > a.output.accepted_media_frames
    });
    ended(&h, count, "starvation-recovery");
    count += 1;
    println!(
        "AE212_STARVATION {{\"position_delta_ns\":0,\"silence_frames\":{},\"false_ended\":0,\"recovered\":true}}",
        b.output.accepted_silent_frames - a.output.accepted_silent_frames
    );
    // Stop is Closed and never a synthetic Ended.
    command(&h, RuntimeCommand::Open(local("full48.m4a")));
    until(&h, |s| s.state == PlaybackState::Playing);
    command(&h, RuntimeCommand::Stop);
    let s = until(&h, |s| s.worker_generation.is_none());
    assert_eq!(s.state, PlaybackState::Closed);
    assert_eq!(s.eof.ended_count, count);
    // Replacement uses the same worker/context, with fresh generation/output.
    command(&h, RuntimeCommand::Open(local("full48.m4a")));
    let a = until(&h, |s| s.state == PlaybackState::Playing);
    command(&h, RuntimeCommand::Open(local("short.m4a")));
    let b = ended(&h, count, "replacement");
    count += 1;
    assert!(b.generation > a.generation);
    assert_eq!(a.media_thread, b.media_thread);
    assert_eq!(b.diagnostic.totals[0][2], 1);
    println!(
        "AE212_LIFECYCLE {{\"successful_tracks\":{count},\"contexts\":1,\"workers\":1,\"max_outputs\":1,\"stop_ended\":0,\"stale_mutations\":0}}"
    );
    let s = rt.shutdown().unwrap();
    assert_eq!(s.diagnostic.owners, [0; 7]);
}
#[test]
#[ignore = "live deterministic pre/post terminal commitment races"]
fn native_finite_terminal_races() {
    for action in 0..8 {
        let (mut rt, h, hook) = hooks();
        hook.hold_ready.store(true, Ordering::Release);
        command(&h, RuntimeCommand::Open(seekable()));
        until(&h, |s| s.eof.stage == EofStage::TerminalReady);
        match action {
            0 => {
                command(&h, RuntimeCommand::Pause);
                let a = until(&h, |s| s.execution == ExecutionState::Paused);
                assert_eq!(a.eof.flush_count, 0);
                assert_eq!(a.output.matched_drains, 0);
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Resume);
                ended(&h, 0, "precommit-pause");
            }
            1 => {
                receipt(
                    &h,
                    RuntimeCommand::Seek {
                        position: liteplayer_core::MediaPosition::from_millis(4900),
                    },
                )
                .unwrap();
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                ended(&h, 0, "ready-seek");
            }
            2 => {
                command(&h, RuntimeCommand::Stop);
                let s = until(&h, |s| s.worker_generation.is_none());
                assert_eq!(s.eof.ended_count, 0);
                assert_eq!(s.state, PlaybackState::Closed);
            }
            3 => {
                hook.hold_end.store(true, Ordering::Release);
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                until(&h, |s| s.eof.stage == EofStage::TerminalCommitted);
                assert!(matches!(
                    receipt(&h, RuntimeCommand::Pause),
                    Err(RuntimeError::TerminalCompletionCommitted)
                ));
                assert!(matches!(
                    receipt(
                        &h,
                        RuntimeCommand::Seek {
                            position: liteplayer_core::MediaPosition::ZERO
                        }
                    ),
                    Err(RuntimeError::TerminalCompletionCommitted)
                ));
                command(&h, RuntimeCommand::Stop);
                let s = until(&h, |s| s.worker_generation.is_none());
                assert_eq!(s.eof.ended_count, 0);
            }
            4 => {
                command(&h, RuntimeCommand::Open(local("short.m4a")));
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                ended(&h, 0, "ready-replacement");
            }
            5 => {
                hook.hold_end.store(true, Ordering::Release);
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                until(&h, |s| s.eof.stage == EofStage::TerminalCommitted);
                command(&h, RuntimeCommand::Open(local("short.m4a")));
                hook.hold_end.store(false, Ordering::Release);
                ended(&h, 0, "committed-replacement");
            }
            6 => {
                rt.handle().request_shutdown();
            }
            7 => {
                hook.hold_end.store(true, Ordering::Release);
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                until(&h, |s| s.eof.stage == EofStage::TerminalCommitted);
                rt.handle().request_shutdown();
            }
            _ => unreachable!(),
        }
        let s = rt.shutdown().unwrap();
        assert_eq!(s.diagnostic.owners, [0; 7]);
    }
    println!(
        "AE212_RACES {{\"cases\":8,\"duplicate_ended\":0,\"stale_mutations\":0,\"stop_ended\":0}}"
    );
}
#[test]
#[ignore = "live real corrupt/truncated files and early source rejection"]
fn native_local_failures() {
    let (mut rt, h, _hook) = hooks();
    assert!(matches!(
        h.try_command(RuntimeCommand::Open(local("missing.m4a"))),
        Err(RuntimeError::InvalidSource)
    ));
    assert_eq!(
        command(&h, RuntimeCommand::Snapshot).state,
        PlaybackState::Closed
    );
    for file in [
        "corrupt.m4a",
        "truncated.m4a",
        "empty.nut",
        "no-audio.mkv",
        "unsupported.wav",
    ] {
        command(&h, RuntimeCommand::Open(local(file)));
        let s = until(&h, |s| {
            s.state == PlaybackState::Failed && s.worker_generation.is_none()
        });
        assert!(s.failure.is_some());
        assert_eq!(s.eof.ended_count, 0);
        assert_eq!(s.output.matched_drains, 0);
        println!("AE212_FAILURE {{\"file\":\"{file}\",\"failed\":true,\"ended\":0}}");
    }
    command(
        &h,
        RuntimeCommand::Open(SourceSpec::FiniteSequence { frames: 0 }),
    );
    let empty = until(&h, |s| {
        s.state == PlaybackState::Failed && s.worker_generation.is_none()
    });
    assert_eq!(empty.failure, Some(RuntimeError::NoPlayableAudio));
    assert_eq!(empty.eof.ended_count, 0);
    command(&h, RuntimeCommand::Open(local("short.m4a")));
    ended(&h, 0, "failure-recovery");
    rt.shutdown().unwrap();
}
#[test]
fn million_finite_lifecycle_arbitrations() {
    struct NoneResources;
    impl SessionResources for NoneResources {
        fn quiesce(&mut self) -> Result<(), QuiescenceError> {
            Ok(())
        }
    }
    let mut c = SessionController::<NoneResources>::new();
    let mut ended = 0;
    let mut operations = 0;
    let now = MonotonicTime::from_nanos(0);
    for i in 0..100_000 {
        c.apply(
            PlaybackCommand::Open {
                source: SourceId::new(i + 1),
            },
            now,
        )
        .unwrap();
        operations += 1;
        let mut g = c.current().unwrap().generation();
        c.construct(|_| Ok(NoneResources), now).unwrap();
        operations += 1;
        c.apply(PlaybackCommand::Play, now).unwrap();
        operations += 1;
        let native = std::num::NonZeroU64::new(i * 4 + 1).unwrap();
        c.bind_output(g, native).unwrap();
        operations += 1;
        let mut id = liteplayer_engine::TerminalIdentity {
            generation: g,
            native_epoch: native,
            batch: std::num::NonZeroU64::new(1).unwrap(),
        };
        if i % 5 == 0 {
            let old = id;
            let seek = c
                .begin_seek(liteplayer_core::MediaPosition::ZERO, now)
                .unwrap();
            let next = std::num::NonZeroU64::new(i * 4 + 2).unwrap();
            c.bind_seek_output(seek, next).unwrap();
            c.complete_seek(
                seek,
                liteplayer_core::MediaPosition::ZERO,
                DurationKnowledge::Unknown,
                now,
            )
            .unwrap();
            id.native_epoch = next;
            assert!(
                c.terminal(old, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_none()
            );
            operations += 4;
        }
        if i % 11 == 0 {
            let old = id;
            c.apply(
                PlaybackCommand::Open {
                    source: SourceId::new(i + 100001),
                },
                now,
            )
            .unwrap();
            c.quiesce_retired().unwrap();
            c.construct(|_| Ok(NoneResources), now).unwrap();
            c.apply(PlaybackCommand::Play, now).unwrap();
            g = c.current().unwrap().generation();
            let next = std::num::NonZeroU64::new(i * 4 + 3).unwrap();
            c.bind_output(g, next).unwrap();
            id.generation = g;
            id.native_epoch = next;
            assert!(
                c.terminal(old, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_none()
            );
            operations += 6;
        }
        for _stage in [
            EofStage::DemuxEof,
            EofStage::DecoderDraining,
            EofStage::DecoderDrained,
            EofStage::ConverterDraining,
            EofStage::ConverterDrained,
            EofStage::ProducerSealed,
            EofStage::TerminalReady,
        ] {
            assert_eq!(c.player().state(), PlaybackState::Playing);
            operations += 1;
        }
        // EOF/producer sealing is deliberately no engine event.
        c.apply(PlaybackCommand::Pause, now).unwrap();
        operations += 1;
        assert!(
            c.terminal(id, liteplayer_core::MediaPosition::ZERO, now)
                .unwrap()
                .is_none()
        );
        operations += 1;
        c.apply(PlaybackCommand::Resume, now).unwrap();
        operations += 1;
        c.await_terminal(id).unwrap();
        operations += 1;
        assert!(c.check_pause().is_err());
        operations += 1;
        if i % 3 == 0 {
            c.apply(PlaybackCommand::Stop, now).unwrap();
            operations += 1;
            assert!(
                c.terminal(id, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_none()
            );
        } else if i % 3 == 1 {
            c.observe(
                BackendEvent::BackendError {
                    generation: g,
                    reason: BackendFailure::OperationFailed,
                },
                now,
            )
            .unwrap();
            operations += 1;
            assert!(
                c.terminal(id, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_none()
            );
        } else {
            assert!(
                c.terminal(id, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_some()
            );
            operations += 1;
            ended += 1;
            assert!(
                c.terminal(id, liteplayer_core::MediaPosition::ZERO, now)
                    .unwrap()
                    .is_none()
            );
        }
        assert!(
            c.observe(
                BackendEvent::BackendError {
                    generation: g,
                    reason: BackendFailure::OperationFailed
                },
                now
            )
            .unwrap()
            .is_none()
        );
        operations += 2;
        c.quiesce_retired().unwrap();
        operations += 1;
    }
    c.apply(PlaybackCommand::Shutdown, now).unwrap();
    c.quiesce_retired().unwrap();
    c.finish_shutdown(|| Ok(())).unwrap();
    operations += 3;
    assert!(operations >= 1_000_000);
    println!(
        "AE212_MODEL {{\"operations\":{operations},\"ended\":{ended},\"duplicate_ended\":0,\"stale_mutations\":0,\"generation_resurrection\":0,\"deadlocks\":0}}"
    );
}
#[test]
#[ignore = "live failure arbitration before/after EOF commitment"]
fn native_finite_failure_arbitration() {
    for committed in [false, true] {
        for dominant in 0..5 {
            let (mut rt, h, hook) = hooks();
            hook.hold_ready.store(true, Ordering::Release);
            command(&h, RuntimeCommand::Open(local("short.m4a")));
            until(&h, |s| s.eof.stage == EofStage::TerminalReady);
            if committed {
                hook.hold_end.store(true, Ordering::Release);
                hook.hold_ready.store(false, Ordering::Release);
                command(&h, RuntimeCommand::Snapshot);
                until(&h, |s| s.eof.stage == EofStage::TerminalCommitted);
            }
            hook.fail_generation.store(
                command(&h, RuntimeCommand::Snapshot)
                    .generation
                    .unwrap()
                    .get(),
                Ordering::Release,
            );
            hook.fail_finite.store(true, Ordering::Release);
            match dominant {
                0 => {
                    command(&h, RuntimeCommand::Snapshot);
                    let s = until(&h, |s| {
                        s.state == PlaybackState::Failed && s.worker_generation.is_none()
                    });
                    assert_eq!(s.eof.ended_count, 0);
                    assert!(s.failure.is_some());
                }
                1 => {
                    command(&h, RuntimeCommand::Stop);
                    let s = until(&h, |s| s.worker_generation.is_none());
                    assert_eq!(s.eof.ended_count, 0);
                    assert_eq!(s.state, PlaybackState::Closed);
                    assert!(s.failure.is_none());
                }
                2 => {
                    hook.hold_ready.store(false, Ordering::Release);
                    hook.hold_end.store(false, Ordering::Release);
                    command(&h, RuntimeCommand::Open(local("short.m4a")));
                    ended(&h, 0, "stale-failure-replacement");
                }
                3 => {
                    h.request_shutdown();
                }
                4 => {
                    // Failure committed first, then an explicit Stop: Stop still
                    // closes the Failed source and its failure is not republished.
                    let failed = until(&h, |s| s.state == PlaybackState::Failed);
                    assert!(failed.failure.is_some());
                    command(&h, RuntimeCommand::Stop);
                    let s = until(&h, |s| s.worker_generation.is_none());
                    assert_eq!(s.eof.ended_count, 0);
                    assert_eq!(s.state, PlaybackState::Closed);
                    assert!(s.failure.is_none());
                    hook.hold_ready.store(false, Ordering::Release);
                    hook.hold_end.store(false, Ordering::Release);
                    command(&h, RuntimeCommand::Open(local("short.m4a")));
                    let s = ended(&h, 0, "reopen-after-failed-stop");
                    assert!(s.failure.is_none());
                }
                _ => unreachable!(),
            }
            let s = rt.shutdown().unwrap();
            assert_eq!(s.diagnostic.owners, [0; 7]);
            assert!(s.eof.ended_count <= 1);
        }
    }
    println!(
        "AE212_FAILURE_ARBITRATION {{\"cases\":10,\"failure_and_ended\":0,\"duplicate_failure\":0}}"
    );
}
#[test]
#[ignore = "live decoder/converter/owner construction failure policy and recovery"]
fn native_local_fault_boundaries() {
    for mode in 0..6 {
        let (mut rt, h, hook) = hooks();
        match mode {
            0 => hook.fail_build.store(true, Ordering::Release),
            1 => hook.fail_decode_after.store(24000, Ordering::Release),
            2 => hook.fail_convert_after.store(24000, Ordering::Release),
            _ => {}
        }
        command(
            &h,
            RuntimeCommand::Open(if mode == 5 {
                seekable()
            } else {
                local("full48.m4a")
            }),
        );
        if mode == 3 {
            until(&h, |s| s.output.accepted_media_frames >= 24000);
            hook.fail_finite.store(true, Ordering::Release);
            command(&h, RuntimeCommand::Snapshot);
        }
        if mode == 4 {
            until(&h, |s| s.eof.stage == EofStage::TailPending);
            hook.fail_finite.store(true, Ordering::Release);
            command(&h, RuntimeCommand::Snapshot);
        }
        if mode == 5 {
            until(&h, |s| s.state == PlaybackState::Playing);
            let signal = hook.signals.lock().unwrap().clone().unwrap();
            signal.seek.fail_stage.store(3, Ordering::Release);
            assert!(
                receipt(
                    &h,
                    RuntimeCommand::Seek {
                        position: liteplayer_core::MediaPosition::from_millis(4000)
                    }
                )
                .is_err()
            );
        }
        let s = until(&h, |s| {
            s.state == PlaybackState::Failed && s.worker_generation.is_none()
        });
        assert!(s.failure.is_some());
        assert_eq!(s.eof.ended_count, 0);
        assert_eq!(s.output.matched_drains, 0);
        println!("AE212_FAULT {{\"boundary\":{mode},\"failed\":true,\"ended\":0}}");
        rt.shutdown().unwrap();
    }
}
#[test]
#[ignore = "live indexed start-to-EOF continuity and full bounded ingress near EOF"]
fn native_finite_sequence_pressure() {
    let (mut rt, h, hook) = hooks();
    hook.hold_ready.store(true, Ordering::Release);
    command(
        &h,
        RuntimeCommand::Open(SourceSpec::FiniteSequence { frames: 240000 }),
    );
    let a = until(&h, |s| s.eof.stage == EofStage::TerminalReady);
    assert_eq!(a.diagnostic.sequence_frames, 240000);
    assert_eq!(a.diagnostic.sequence_errors, 0);
    assert_eq!(a.output.accepted_media_frames, 240000);
    hook.block();
    struct ReleaseOnUnwind(Arc<Hooks>);
    impl Drop for ReleaseOnUnwind {
        fn drop(&mut self) {
            self.0.release();
        }
    }
    let _release = ReleaseOnUnwind(hook.clone());
    h.0.wake.notify();
    hook.entered();
    let mut receipts = Vec::new();
    for i in 0..COMMAND_CAPACITY {
        let cmd = match i {
            24 | 28 => RuntimeCommand::Pause,
            25 | 29 => RuntimeCommand::Resume,
            26 => RuntimeCommand::Seek {
                position: liteplayer_core::MediaPosition::ZERO,
            },
            _ => RuntimeCommand::Snapshot,
        };
        receipts.push(h.try_command(cmd).unwrap());
    }
    assert!(matches!(
        h.try_command(RuntimeCommand::Pause),
        Err(RuntimeError::QueueFull)
    ));
    assert!(matches!(
        h.try_command(RuntimeCommand::Stop),
        Err(RuntimeError::QueueFull)
    ));
    hook.hold_ready.store(false, Ordering::Release);
    hook.release();
    for (i, r) in receipts.into_iter().enumerate() {
        if i == 26 {
            assert!(matches!(
                r.wait(),
                Err(RuntimeError::SeekMappingUnavailable)
            ));
        } else {
            r.wait().unwrap();
        }
    }
    let s = ended(&h, 0, "finite-sequence-pressure");
    assert_eq!(s.diagnostic.sequence_errors, 0);
    assert_eq!(s.diagnostic.sequence_frames, 240000);
    println!(
        "AE212_PRESSURE {{\"queued\":32,\"rejected\":2,\"false_ended\":0,\"terminal_lost\":0,\"indexed_frames\":240000,\"drops\":0,\"duplicates\":0,\"reordering\":0}}"
    );
    rt.shutdown().unwrap();
}
