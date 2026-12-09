//! Diagnostic-only classification. Explicit mapping bypasses the product44.1
//! gate solely to reproduce failure; this is not product Seek certification.
#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, SourceTimeBase, SourceTimestamp,
};
use liteplayer_engine::PlaybackState;
use liteplayer_ffmpeg::SeekMapping;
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
fn main() {
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(&h, RuntimeCommand::SetVolume { volume: 0.35 }).unwrap();
    command(&h, RuntimeCommand::SetMuted { muted: true }).unwrap();
    let mapping = SeekMapping::certified(
        SourceTimestamp::new(0, SourceTimeBase::new(1, 44100).unwrap()),
        -1024,
        44100,
        2048,
        DurationKnowledge::Exact(MediaDuration::from_millis(5000)),
    )
    .unwrap();
    let mut ended = 0;
    for paused in [true, false] {
        for n in [1_u64, 2, 3, 10, 44, 100, 441, 1000] {
            command(
                &h,
                RuntimeCommand::Open(SourceSpec::SeekableLocal {
                    path: fixture.clone(),
                    mapping,
                }),
            )
            .unwrap();
            until(&h, |s| s.state == PlaybackState::Playing);
            if paused {
                command(&h, RuntimeCommand::Pause).unwrap();
                until(&h, |s| s.execution == ExecutionState::Paused);
            }
            let ns = u128::from(220500 - n) * 1_000_000_000 / 44100;
            let requested = MediaPosition::from_nanos(ns).unwrap();
            let result = command(
                &h,
                RuntimeCommand::Seek {
                    position: requested,
                },
            );
            if n < 22 {
                assert_eq!(result.unwrap_err(), RuntimeError::SeekFailed);
                let s = until(&h, |s| s.state == PlaybackState::Failed && s.worker_done);
                assert_eq!(s.failure, Some(RuntimeError::NoPlayableAudio));
                assert_eq!(s.eof.ended_count, ended);
                assert_eq!(s.eof.session_flushes, 0);
                assert!(!s.output_active);
                assert_eq!(s.volume, 0.35);
                assert!(s.muted);
                println!(
                    "R1_NATIVE {{\"paused_origin\":{paused},\"source_remaining\":{n},\"requested_ns\":{ns},\"status\":\"KNOWN_ROOT_FAILURE\",\"seek_error\":\"SeekFailed\",\"failure\":\"NoPlayableAudio\",\"flush_count\":0,\"Ended_delta\":0,\"runtime_alive\":true,\"volume\":{},\"muted\":{},\"manual_diagnostic_mapping\":true}}",
                    s.volume, s.muted
                );
            } else {
                let s = result.unwrap();
                assert!(s.seek.unwrap().completed);
                let actual = s.seek.unwrap().actual.unwrap();
                assert!(actual >= requested);
                assert!((actual.as_nanos() - ns) * 44100 < 1_000_000_000);
                assert_eq!(s.volume, 0.35);
                assert!(s.muted);
                if paused {
                    assert_eq!(s.execution, ExecutionState::Paused);
                    assert!(!s.output_active);
                    command(&h, RuntimeCommand::Resume).unwrap();
                }
                let s = until(&h, |s| s.state == PlaybackState::Ended);
                ended += 1;
                assert_eq!(s.eof.ended_count, ended);
                assert_eq!(s.eof.session_flushes, 1);
                let summary = s.eof.summary.unwrap();
                assert_eq!(summary.playable_samples, n); // floor(actual source time)+floor(remaining/rate) can be1ns
                // below floor(total source time). Never grant beyond the exact endpoint.
                assert!(summary.endpoint.as_nanos() <= 5_000_000_000);
                assert!(5_000_000_000 - summary.endpoint.as_nanos() <= 1);
                assert_eq!(
                    summary.media.produced_frames,
                    s.output.accepted_media_frames
                );
                assert_eq!(s.output.accepted_silent_frames, 0);
                println!(
                    "R1_NATIVE {{\"paused_origin\":{paused},\"source_remaining\":{n},\"requested_ns\":{ns},\"actual_ns\":{},\"canonical_produced\":{},\"canonical_accepted\":{},\"drained_canonical\":{},\"final_endpoint_ns\":{},\"status\":\"NONEMPTY_DIAGNOSTIC_PATH_PASS\",\"flush_count\":1,\"Ended_delta\":1,\"silence\":0,\"volume\":{},\"muted\":{},\"manual_diagnostic_mapping\":true}}",
                    actual.as_nanos(),
                    summary.media.produced_frames,
                    s.output.accepted_media_frames,
                    summary.converter_tail,
                    summary.endpoint.as_nanos(),
                    s.volume,
                    s.muted
                );
            }
        }
    }
    let final_snapshot = rt.shutdown().unwrap();
    assert_eq!(final_snapshot.state, PlaybackState::Shutdown);
    println!("R1_SHUTDOWN state=Shutdown");
}
