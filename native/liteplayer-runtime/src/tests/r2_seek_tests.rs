//! Live preparation checkpoints. Feature behavior supplements the historical R1
//! low-level fresh-tail regressions, whose zero-output assertions stay intact.
use super::*;
use liteplayer_core::MediaPosition;
fn source() -> SourceSpec {
    SourceSpec::AutomaticLocal(
        std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a"),
    )
}
fn receipt(r: Receipt) -> Result<Snapshot, RuntimeError> {
    r.wait_timeout(std::time::Duration::from_secs(15))
        .expect("watchdog")
}
fn seek(h: &PlaybackHandle, tail: u128) -> Receipt {
    h.try_command(RuntimeCommand::Seek {
        position: MediaPosition::from_nanos((220500 - tail) * 1_000_000_000 / 44100).unwrap(),
    })
    .unwrap()
}
fn wait(s: &Arc<media::Signals>, p: impl Fn() -> bool) {
    let start = Instant::now();
    while !p() {
        assert!(start.elapsed().as_secs() < 15);
        s.wake.notify();
        thread::yield_now();
    }
}
fn start() -> (
    PlaybackRuntime,
    PlaybackHandle,
    Arc<media::Signals>,
    Snapshot,
) {
    let hooks = Arc::new(Hooks::default());
    *HOOKS.get_or_init(|| Mutex::new(None)).lock().unwrap() = Some(hooks.clone());
    let rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(&h, RuntimeCommand::Open(source()));
    until(&h, |s| {
        s.execution == ExecutionState::Running && s.capabilities.can_seek
    });
    command(&h, RuntimeCommand::Pause);
    let paused = until(&h, |s| s.execution == ExecutionState::Paused);
    let signals = hooks.signals.lock().unwrap().as_ref().unwrap().clone();
    (rt, h, signals, paused)
}
#[test]
#[ignore = "live automatic44.1 staged crop supersession and Stop/Open/Shutdown domination"]
fn native_r2_staged_pcm_races() {
    let (mut rt, h, s, paused) = start();
    let epoch = paused.media_epoch.unwrap().checked_next().unwrap();
    let produced = s.facts().produced;
    s.seek
        .hold_staged_epoch
        .store(epoch.get(), Ordering::Release);
    let old = seek(&h, 1);
    wait(&s, || {
        s.seek.staged_epoch.load(Ordering::Acquire) == epoch.get()
    });
    assert_eq!(s.facts().produced, produced);
    assert_ne!(s.seek.sealed_epoch.load(Ordering::Acquire), epoch.get());
    let new = seek(&h, 3);
    assert_eq!(receipt(old).unwrap_err(), RuntimeError::Superseded);
    let done = receipt(new).unwrap();
    assert!(done.seek.unwrap().completed);
    assert_eq!(done.state, PlaybackState::Paused);
    assert_eq!(done.worker.input_opens, 1);
    assert_eq!(done.worker.decoder_constructions, 1);
    println!(
        "R2_RACE {{\"case\":\"staged-supersession\",\"stale_writes\":0,\"old_sealed\":false,\"final_tail\":3}}"
    );
    let mut receipts = Vec::new();
    let mut submitted = 0;
    for batch in 0..64 {
        for j in 0..16 {
            let tail = 1 + (batch * 16 + j) % 4096;
            receipts.push(seek(&h, tail));
            submitted += 1;
        }
        for r in receipts.drain(..) {
            assert!(matches!(receipt(r), Ok(_) | Err(RuntimeError::Superseded)));
        }
    }
    let final_seek = receipt(seek(&h, 1)).unwrap();
    assert!(final_seek.seek.unwrap().completed);
    assert_eq!(
        final_seek.seek.unwrap().requested,
        MediaPosition::from_nanos(4_999_977_324).unwrap()
    );
    println!(
        "R2_RACE {{\"case\":\"rapid-seeks\",\"requests\":{submitted},\"final_tail\":1,\"deadlock\":false}}"
    );
    rt.shutdown().unwrap();
    for action in ["stop", "replacement", "shutdown"] {
        let (mut rt, h, s, paused) = start();
        let epoch = paused.media_epoch.unwrap().checked_next().unwrap();
        let before = s.facts().produced;
        s.seek
            .hold_staged_epoch
            .store(epoch.get(), Ordering::Release);
        let pending = seek(&h, 1);
        wait(&s, || {
            s.seek.staged_epoch.load(Ordering::Acquire) == epoch.get()
        });
        assert_eq!(s.facts().produced, before);
        match action {
            "stop" => {
                command(&h, RuntimeCommand::Stop);
                until(&h, |s| s.worker_generation.is_none());
            }
            "replacement" => {
                command(&h, RuntimeCommand::Open(source()));
                until(&h, |s| {
                    s.execution == ExecutionState::Running && s.generation != paused.generation
                });
            }
            _ => {
                rt.shutdown().unwrap();
            }
        }
        assert!(matches!(
            receipt(pending),
            Err(RuntimeError::Superseded | RuntimeError::Closed)
        ));
        wait(&s, || s.done.load(Ordering::Acquire));
        assert_eq!(s.facts().produced, before);
        if action != "shutdown" {
            rt.shutdown().unwrap();
        }
        println!(
            "R2_RACE {{\"case\":\"{action}-during-preroll\",\"staged_frames\":1,\"stale_writes\":0,\"old_epoch_quiescent\":true}}"
        );
    }
}
