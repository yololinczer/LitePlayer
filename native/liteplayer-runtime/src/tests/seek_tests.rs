use super::*;
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, SourceTimeBase, SourceTimestamp,
};
use liteplayer_ffmpeg::SeekMapping;

fn source() -> SourceSpec {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.11/seek45.m4a");
    SourceSpec::SeekableLocal {
        path,
        mapping: SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
            -1024,
            48000,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(45000)),
        )
        .unwrap(),
    }
}
fn receipt(r: Receipt) -> Result<Snapshot, RuntimeError> {
    r.wait_timeout(std::time::Duration::from_secs(15))
        .expect("watchdog only")
}
fn signal(hooks: &Hooks) -> Arc<media::Signals> {
    hooks.signals.lock().unwrap().as_ref().unwrap().clone()
}
fn wait_signal(s: &Arc<media::Signals>, p: impl Fn() -> bool) {
    let start = Instant::now();
    while !p() {
        assert!(start.elapsed().as_secs() < 15, "test checkpoint watchdog");
        s.wake.notify();
        thread::yield_now();
    }
}
fn started() -> (PlaybackRuntime, PlaybackHandle, Arc<Hooks>, Snapshot) {
    let hooks = Arc::new(Hooks::default());
    *HOOKS.get_or_init(|| Mutex::new(None)).lock().unwrap() = Some(hooks.clone());
    let rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(&h, RuntimeCommand::Open(source()));
    let first = until(&h, |s| {
        s.execution == ExecutionState::Running && s.output.accepted_media_frames > 0
    });
    (rt, h, hooks, first)
}
fn seek(h: &PlaybackHandle, ms: u64) -> Receipt {
    h.try_command(RuntimeCommand::Seek {
        position: MediaPosition::from_millis(ms),
    })
    .unwrap()
}

#[test]
#[ignore = "live certified-local seek, cooperative checkpoints and failure injection"]
fn native_seek_races_and_failures() {
    let (mut rt, h, hooks, first) = started();
    let s = signal(&hooks);
    // Exact duration preflight leaves all epoch/output identities and work intact.
    command(&h, RuntimeCommand::Pause);
    let paused = until(&h, |s| s.execution == ExecutionState::Paused);
    assert_eq!(
        receipt(seek(&h, 45000)).unwrap_err(),
        RuntimeError::SeekTargetOutOfRange
    );
    let after = command(&h, RuntimeCommand::Snapshot);
    assert_eq!(
        (
            after.generation,
            after.media_epoch,
            after.output_epoch,
            after.worker
        ),
        (
            paused.generation,
            paused.media_epoch,
            paused.output_epoch,
            paused.worker
        )
    );
    // Full ring: hold owner dispatch while the source reaches its real full flag.
    command(&h, RuntimeCommand::Resume);
    until(&h, |s| s.execution == ExecutionState::Running);
    s.full.store(false, Ordering::Release);
    hooks.block();
    let wake = h.try_command(RuntimeCommand::Snapshot).unwrap();
    hooks.entered();
    wait_signal(&s, || s.full.load(Ordering::Acquire));
    let r = seek(&h, 40000);
    hooks.release();
    receipt(wake).unwrap();
    let done = receipt(r).unwrap();
    assert_eq!(done.generation, first.generation);
    assert!(done.seek.unwrap().completed);
    println!("AE211_CASE {{\"case\":\"full-ring\",\"pass\":true}}");
    // Hold a real demux seek result at its cooperative return checkpoint. A newer
    // request must release/suppress it before the pause gate can park it.
    let epoch = done.media_epoch.unwrap().checked_next().unwrap();
    s.seek.hold_epoch.store(epoch.get(), Ordering::Release);
    let old = seek(&h, 1000);
    wait_signal(&s, || {
        s.seek.native_returned.load(Ordering::Acquire) == epoch.get()
    });
    command(&h, RuntimeCommand::Pause);
    let pending = command(&h, RuntimeCommand::Snapshot);
    assert_eq!(pending.state, PlaybackState::Seeking);
    assert!(!pending.seek.unwrap().completed);
    let new = seek(&h, 25000);
    assert_eq!(receipt(old).unwrap_err(), RuntimeError::Superseded);
    let done = receipt(new).unwrap();
    assert_eq!(done.state, PlaybackState::Paused);
    assert!(!done.output_active);
    assert_eq!(
        done.seek.unwrap().requested,
        MediaPosition::from_millis(25000)
    );
    println!("AE211_CASE {{\"case\":\"native-work-supersession-pause\",\"pass\":true}}");
    // Resume intent during Seeking, without a second demux seek or forced Pause.
    let epoch = done.media_epoch.unwrap().checked_next().unwrap();
    s.seek.hold_epoch.store(epoch.get(), Ordering::Release);
    let r = seek(&h, 3000);
    wait_signal(&s, || {
        s.seek.native_returned.load(Ordering::Acquire) == epoch.get()
    });
    command(&h, RuntimeCommand::Resume);
    s.seek.hold_epoch.store(0, Ordering::Release);
    rt.handle.0.wake.notify();
    // Worker unparks at every owner dispatch; no timer in the media implementation.
    let done = receipt(r).unwrap();
    assert_eq!(done.state, PlaybackState::Playing);
    assert!(done.output_active);
    println!("AE211_CASE {{\"case\":\"resume-during-seek\",\"pass\":true}}");
    command(&h, RuntimeCommand::Pause);
    until(&h, |s| s.execution == ExecutionState::Paused);
    s.checkpoint_entered.store(false, Ordering::Release);
    s.hold_pause_ack.store(true, Ordering::Release);
    let r = seek(&h, 8000);
    wait_signal(&s, || {
        s.seek.ready_epoch.load(Ordering::Acquire) == s.seek.epoch.load(Ordering::Acquire)
            && s.checkpoint_entered.load(Ordering::Acquire)
    });
    assert_eq!(
        command(&h, RuntimeCommand::Snapshot).state,
        PlaybackState::Seeking
    );
    command(&h, RuntimeCommand::Resume);
    s.hold_pause_ack.store(false, Ordering::Release);
    let ready = receipt(r).unwrap();
    assert_eq!(ready.state, PlaybackState::Playing);
    let reads = ready.worker.reads;
    until(&h, |s| {
        s.worker.reads > reads && s.output.accepted_media_frames > 0
    });
    println!("AE211_CASE {{\"case\":\"resume-during-seek-pause-ack\",\"pass\":true}}");
    s.checkpoint_entered.store(false, Ordering::Release);
    s.hold_pause_ack.store(true, Ordering::Release);
    command(&h, RuntimeCommand::Pause);
    until(&h, |s| s.execution == ExecutionState::Pausing);
    wait_signal(&s, || s.checkpoint_entered.load(Ordering::Acquire));
    let r = seek(&h, 9000);
    until(&h, |s| s.state == PlaybackState::Seeking);
    s.hold_pause_ack.store(false, Ordering::Release);
    command(&h, RuntimeCommand::Snapshot);
    let paused = receipt(r).unwrap();
    assert_eq!(paused.state, PlaybackState::Paused);
    assert!(!paused.output_active);
    println!("AE211_CASE {{\"case\":\"seek-during-pausing\",\"pass\":true}}");
    hooks.stall_media.store(true, Ordering::Release);
    command(&h, RuntimeCommand::Resume);
    until(&h, |s| {
        s.output.accepted_silent_frames > 0 && s.ring_frames == 0
    });
    command(&h, RuntimeCommand::Pause);
    until(&h, |s| s.execution == ExecutionState::Paused);
    command(&h, RuntimeCommand::Resume);
    until(&h, |s| {
        s.execution == ExecutionState::Resuming && s.state == PlaybackState::Paused
    });
    let r = seek(&h, 11000);
    until(&h, |s| s.state == PlaybackState::Seeking);
    hooks.stall_media.store(false, Ordering::Release);
    let resumed = receipt(r).unwrap();
    assert_eq!(resumed.state, PlaybackState::Playing);
    assert!(resumed.output_active);
    println!("AE211_CASE {{\"case\":\"seek-during-resuming\",\"pass\":true}}");
    let epoch = resumed.media_epoch.unwrap().checked_next().unwrap();
    s.seek.hold_epoch.store(epoch.get(), Ordering::Release);
    let old = seek(&h, 16000);
    wait_signal(&s, || {
        s.seek.native_returned.load(Ordering::Acquire) == epoch.get()
    });
    s.seek.fail_stage.store(1, Ordering::Release);
    let new = seek(&h, 17000);
    assert_eq!(receipt(old).unwrap_err(), RuntimeError::Superseded);
    let current = receipt(new).unwrap();
    assert_eq!(current.state, PlaybackState::Playing);
    assert!(current.failure.is_none());
    println!("AE211_CASE {{\"case\":\"stale-native-failure\",\"pass\":true}}");
    // Real starvation: existing test stall prevents PCM publication, output runs
    // empty; Seek remains non-authoritative until its new epoch is primed.
    hooks.stall_media.store(true, Ordering::Release);
    until(&h, |s| {
        s.output.accepted_silent_frames > 0 && s.ring_frames == 0
    });
    let r = seek(&h, 10000);
    let pending = until(&h, |s| s.state == PlaybackState::Seeking);
    assert!(pending.seek.unwrap().actual.is_none());
    hooks.stall_media.store(false, Ordering::Release);
    receipt(r).unwrap();
    println!("AE211_CASE {{\"case\":\"starvation\",\"pass\":true}}");
    // Natural demux/decoder/converter EOF remains abandonable before commit.
    let done = receipt(seek(&h, 44980)).unwrap();
    let epoch = done.media_epoch.unwrap().get();
    wait_signal(&s, || s.seek.sealed_epoch.load(Ordering::Acquire) == epoch);
    assert!(!s.done.load(Ordering::Acquire));
    let back = receipt(seek(&h, 0)).unwrap();
    assert_eq!(back.worker.input_opens, 1);
    assert_eq!(back.worker.decoder_constructions, 1);
    println!("AE211_CASE {{\"case\":\"post-eof-precommit\",\"pass\":true}}");
    rt.shutdown().unwrap();
    // Whole-session cancellation dominates a pending epoch/native return/pause.
    for action in ["stop", "replacement", "shutdown"] {
        let (mut rt, h, hooks, first) = started();
        let s = signal(&hooks);
        let epoch = first.media_epoch.unwrap().checked_next().unwrap();
        s.seek.hold_epoch.store(epoch.get(), Ordering::Release);
        let r = seek(&h, 20000);
        wait_signal(&s, || {
            s.seek.native_returned.load(Ordering::Acquire) == epoch.get()
        });
        match action {
            "stop" => {
                command(&h, RuntimeCommand::Stop);
                until(&h, |s| s.worker_generation.is_none());
            }
            "replacement" => {
                command(&h, RuntimeCommand::Open(source()));
                let b = until(&h, |s| {
                    s.execution == ExecutionState::Running && s.generation != first.generation
                });
                assert_ne!(b.generation, first.generation);
            }
            _ => {
                rt.shutdown().unwrap();
            }
        }
        assert!(matches!(
            receipt(r),
            Err(RuntimeError::Superseded | RuntimeError::Closed)
        ));
        if action != "shutdown" {
            rt.shutdown().unwrap();
        }
        println!("AE211_CASE {{\"case\":\"{action}-during-seek\",\"pass\":true}}");
    }
    // Each destructive stage fails the logical session once, never rolls back.
    for stage in 1..=5 {
        let (mut rt, h, hooks, _) = started();
        let s = signal(&hooks);
        s.seek.fail_stage.store(stage, Ordering::Release);
        let r = seek(&h, 20000);
        assert_eq!(receipt(r).unwrap_err(), RuntimeError::SeekFailed);
        let failed = until(&h, |s| {
            s.state == PlaybackState::Failed && s.worker_generation.is_none()
        });
        assert!(!failed.output_active);
        assert_eq!(failed.sessions, 1);
        assert_eq!(failed.failure, Some(RuntimeError::SeekFailed));
        rt.shutdown().unwrap();
        println!("AE211_CASE {{\"case\":\"failure-stage-{stage}\",\"pass\":true}}");
    }
    // An ordinary uncertified file must never be assigned an origin of zero.
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    let SourceSpec::SeekableLocal { path, .. } = source() else {
        unreachable!()
    };
    command(&h, RuntimeCommand::Open(SourceSpec::Local(path)));
    until(&h, |s| s.execution == ExecutionState::Running);
    assert_eq!(
        receipt(seek(&h, 1000)).unwrap_err(),
        RuntimeError::SeekMappingUnavailable
    );
    rt.shutdown().unwrap();
    println!("AE211_CASE {{\"case\":\"unknown-mapping\",\"pass\":true}}");
}

fn full441() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a")
}
fn seekable441() -> SourceSpec {
    SourceSpec::SeekableLocal {
        path: full441(),
        mapping: SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 44100).unwrap()),
            -1024,
            44100,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(5000)),
        )
        .unwrap(),
    }
}
/// Fresh runtime whose control owner sees `uncertified` as the converter verdict.
fn profiled(uncertified: bool) -> (PlaybackRuntime, PlaybackHandle) {
    let hooks = Arc::new(Hooks::default());
    hooks
        .uncertified_resampler
        .store(uncertified, Ordering::Release);
    *HOOKS.get_or_init(|| Mutex::new(None)).lock().unwrap() = Some(hooks);
    let rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    (rt, h)
}
/// Last 44.1 kHz source sample of the 5 s fixture.
const LAST441_NS: u128 = 4_999_977_324;

#[test]
#[ignore = "live: caller-certified and automatic 44.1 kHz share the converter-profile fence"]
fn native_seekable_local_converter_profile_fence() {
    use crate::TimelineOriginConfidence::{AutomaticVerified, CallerCertified};
    let last = MediaPosition::from_nanos(LAST441_NS).unwrap();
    // 1+2. Uncertified converter: SeekableLocal 44.1 is not seekable and Seek is
    // refused before any epoch, output or playback mutation.
    {
        let (mut rt, h) = profiled(true);
        command(&h, RuntimeCommand::Open(seekable441()));
        let before = until(&h, |s| {
            s.state == PlaybackState::Playing && s.execution == ExecutionState::Running
        });
        assert!(!before.capabilities.can_seek, "{before:?}");
        assert_eq!(before.capabilities.origin, CallerCertified);
        assert_eq!(
            receipt(
                h.try_command(RuntimeCommand::Seek { position: last })
                    .unwrap()
            )
            .unwrap_err(),
            RuntimeError::SeekOutputUnrealizable
        );
        let after = command(&h, RuntimeCommand::Snapshot);
        assert_eq!(
            (before.generation, before.media_epoch, before.output_epoch),
            (after.generation, after.media_epoch, after.output_epoch)
        );
        assert_eq!(
            (before.sessions, before.outputs),
            (after.sessions, after.outputs)
        );
        assert_eq!(after.state, PlaybackState::Playing);
        assert!(after.seek.is_none() && after.failure.is_none());
        assert!(!after.capabilities.can_seek);
        rt.shutdown().unwrap();
        println!(
            "P4D_CASE {{\"case\":\"seekable441-uncertified\",\"can_seek\":false,\"seek\":\"SeekOutputUnrealizable\",\"mutations\":0,\"pass\":true}}"
        );
    }
    // 3. Certified converter: the same mapping lands the final source sample.
    {
        let (mut rt, h) = profiled(false);
        command(&h, RuntimeCommand::Open(seekable441()));
        let s = until(&h, |s| s.state == PlaybackState::Playing);
        assert!(s.capabilities.can_seek && s.capabilities.origin == CallerCertified);
        let done = receipt(
            h.try_command(RuntimeCommand::Seek { position: last })
                .unwrap(),
        )
        .unwrap();
        assert!(done.seek.unwrap().completed);
        let e = until(&h, |s| s.state == PlaybackState::Ended);
        let summary = e.eof.summary.unwrap();
        assert_eq!(summary.media.produced_frames, 1);
        assert_eq!(e.output.accepted_media_frames, 1);
        assert_eq!(e.output.accepted_silent_frames, 0);
        rt.shutdown().unwrap();
        println!(
            "P4D_CASE {{\"case\":\"seekable441-certified\",\"can_seek\":true,\"last_sample\":1,\"pass\":true}}"
        );
    }
    // 4. 48 kHz caller-certified identity conversion is independent of the verdict.
    for uncertified in [true, false] {
        let (mut rt, h) = profiled(uncertified);
        command(&h, RuntimeCommand::Open(source()));
        let s = until(&h, |s| s.execution == ExecutionState::Running);
        assert!(s.capabilities.can_seek && s.capabilities.origin == CallerCertified);
        let done = receipt(seek(&h, 1000)).unwrap();
        assert!(done.seek.unwrap().completed);
        rt.shutdown().unwrap();
        println!(
            "P4D_CASE {{\"case\":\"seekable48\",\"uncertified\":{uncertified},\"can_seek\":true,\"pass\":true}}"
        );
    }
    // 5. AutomaticLocal reaches the same decision as SeekableLocal for each verdict.
    for uncertified in [true, false] {
        let (mut rt, h) = profiled(uncertified);
        command(
            &h,
            RuntimeCommand::Open(SourceSpec::AutomaticLocal(full441())),
        );
        let s = until(&h, |s| {
            s.state == PlaybackState::Playing && s.capabilities.origin == AutomaticVerified
        });
        assert_eq!(s.capabilities.can_seek, !uncertified, "{s:?}");
        let r = receipt(
            h.try_command(RuntimeCommand::Seek { position: last })
                .unwrap(),
        );
        if uncertified {
            assert_eq!(r.unwrap_err(), RuntimeError::SeekOutputUnrealizable);
            let after = command(&h, RuntimeCommand::Snapshot);
            assert_eq!(
                (s.media_epoch, s.output_epoch),
                (after.media_epoch, after.output_epoch)
            );
        } else {
            assert!(r.unwrap().seek.unwrap().completed);
        }
        rt.shutdown().unwrap();
        println!(
            "P4D_CASE {{\"case\":\"automatic441\",\"uncertified\":{uncertified},\"can_seek\":{},\"pass\":true}}",
            !uncertified
        );
    }
}
