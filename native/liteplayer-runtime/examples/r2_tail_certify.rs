//! R2 real automatic runtime terminal-edge certification.
#![forbid(unsafe_code)]
use liteplayer_core::MediaPosition;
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
fn main() {
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(&h, RuntimeCommand::SetVolume { volume: 0.35 }).unwrap();
    command(&h, RuntimeCommand::SetMuted { muted: true }).unwrap();
    let mut ended = 0;
    for paused in [true, false] {
        for n in 1_u64..=128 {
            command(
                &h,
                RuntimeCommand::Open(SourceSpec::AutomaticLocal(fixture.clone())),
            )
            .unwrap();
            let initial = until(&h, |s| {
                s.state == PlaybackState::Playing && s.capabilities.can_seek
            });
            assert_eq!(initial.worker.input_opens, 1);
            assert_eq!(initial.worker.decoder_constructions, 1);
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
            {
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
                assert_eq!(s.output.matched_drains, 1);
                assert_eq!(s.presentation.unwrap().media, summary.endpoint);
                assert_eq!(
                    summary.decoded_samples,
                    summary.trimmed_samples + summary.playable_samples
                );
                println!(
                    "R2_NATIVE {{\"paused_origin\":{paused},\"source_remaining\":{n},\"requested_ns\":{ns},\"actual_ns\":{},\"canonical_produced\":{},\"canonical_accepted\":{},\"drained_canonical\":{},\"final_endpoint_ns\":{},\"status\":\"PASS\",\"flush_count\":1,\"Ended_delta\":1,\"silence\":0,\"volume\":{},\"muted\":{},\"manual_diagnostic_mapping\":false}}",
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
    println!("R2_SHUTDOWN state=Shutdown");
}
