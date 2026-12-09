#![forbid(unsafe_code)]
use liteplayer_core::{DurationKnowledge, MediaPosition};
use liteplayer_engine::PlaybackState;
use liteplayer_runtime::*;
use std::{
    thread,
    time::{Duration, Instant},
};
fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Result<Snapshot, RuntimeError> {
    h.try_command(c)?
        .wait_timeout(Duration::from_secs(15))
        .expect("watchdog")
}
fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
    let start = Instant::now();
    loop {
        let s = command(h, RuntimeCommand::Snapshot).unwrap();
        if p(&s) {
            return s;
        }
        assert!(start.elapsed() < Duration::from_secs(15), "{s:?}");
        thread::sleep(Duration::from_millis(1));
    }
}
#[test]
#[ignore = "live automatic 44.1k final-sample Seek, terminal accounting and 48k replacement"]
fn automatic_441_final_sample_seek_completes_without_caller_mapping() {
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(
        &h,
        RuntimeCommand::Open(SourceSpec::AutomaticLocal(fixture.clone())),
    )
    .unwrap();
    let s = until(&h, |s| {
        s.state == PlaybackState::Playing && s.capabilities.duration != DurationKnowledge::Unknown
    });
    // R2 replaces the historical capability exclusion. The underlying R1
    // fresh-suffix-alone zero-output tests remain unchanged in FFmpeg tests.
    assert!(s.capabilities.can_seek);
    command(&h, RuntimeCommand::Pause).unwrap();
    until(&h, |s| s.execution == ExecutionState::Paused);
    let done = command(
        &h,
        RuntimeCommand::Seek {
            position: MediaPosition::from_nanos(4_999_977_324).unwrap(),
        },
    )
    .unwrap();
    assert!(done.seek.unwrap().completed);
    assert_eq!(done.seek.unwrap().actual.unwrap().as_nanos(), 4_999_977_324);
    command(&h, RuntimeCommand::Resume).unwrap();
    let ended = until(&h, |s| s.state == PlaybackState::Ended);
    assert_eq!(ended.eof.ended_count, 1);
    assert_eq!(ended.eof.session_flushes, 1);
    assert_eq!(ended.output.matched_drains, 1);
    assert_eq!(ended.eof.summary.unwrap().media.produced_frames, 1);
    assert_eq!(ended.output.accepted_media_frames, 1);
    assert_eq!(ended.output.accepted_silent_frames, 0);
    command(&h, RuntimeCommand::SetVolume { volume: 0.42 }).unwrap();
    assert_eq!(command(&h, RuntimeCommand::Snapshot).unwrap().volume, 0.42);
    command(
        &h,
        RuntimeCommand::Open(SourceSpec::AutomaticLocal(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full48.m4a"),
        )),
    )
    .unwrap();
    until(&h, |s| {
        s.state == PlaybackState::Playing && s.capabilities.can_seek
    });
    rt.shutdown().unwrap();
    println!(
        "AE214_R2_TAIL automatic_441_can_seek=true last_sample=1 terminal_once=true runtime_alive=true replacement_48k=true"
    );
}
