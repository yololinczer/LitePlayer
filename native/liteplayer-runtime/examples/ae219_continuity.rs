#![forbid(unsafe_code)]
#[cfg(not(feature = "diagnostics"))]
fn main() {}
#[cfg(feature = "diagnostics")]
fn main() {
    use liteplayer_core::{DurationKnowledge, MediaPosition, PlaybackState};
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};
    let args: Vec<_> = std::env::args().collect();
    let mut host = PlaybackRuntime::new().unwrap();
    let handle = host.handle();
    let cmd = |c| handle.try_command(c).unwrap().wait().unwrap();
    let until = |predicate: &dyn Fn(&Snapshot) -> bool| {
        let start = Instant::now();
        loop {
            let s = cmd(RuntimeCommand::Snapshot);
            assert!(s.failure.is_none(), "{:?}", s.failure);
            if predicate(&s) {
                break s;
            }
            assert!(start.elapsed() < Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    liteplayer_pipewire::diagnostics::resource_observer(2);
    for (profile, chunk) in args[1..].as_chunks::<3>().0.iter().enumerate() {
        let path = std::path::PathBuf::from(&chunk[0]);
        let id = LogicalSourceId([9; 32]);
        cmd(RuntimeCommand::Open(SourceSpec::RefreshableHttp {
            identity: id,
            request: Box::new(liteplayer_http::HttpSourceRequest::new(&chunk[1]).unwrap()),
        }));
        let initial = until(&|s| s.execution == ExecutionState::Running && s.capabilities.can_seek);
        cmd(RuntimeCommand::Pause);
        until(&|s| s.execution == ExecutionState::Paused);
        let DurationKnowledge::Exact(duration) = initial.capabilities.duration else {
            panic!("exact timeline required")
        };
        let position = MediaPosition::from_nanos(duration.as_nanos() / 3).unwrap();
        cmd(RuntimeCommand::Seek { position });
        cmd(RuntimeCommand::ExpireSource {
            generation: initial.generation.unwrap(),
            revision: 1,
        });
        let requested = until(&|s| s.refresh.request.is_some());
        let authority = requested.refresh.request.unwrap();
        cmd(RuntimeCommand::ApplyRefreshedSource {
            authority,
            identity: id,
            request: Box::new(liteplayer_http::HttpSourceRequest::new(&chunk[2]).unwrap()),
        });
        let fresh = until(&|s| s.refresh.successes == 1 && s.execution == ExecutionState::Paused);
        assert_eq!(fresh.generation, initial.generation);
        assert_eq!(fresh.refresh.revision, 2);
        let landed = fresh.seek.unwrap().actual.unwrap();
        assert_eq!(landed, authority.resume);
        cmd(RuntimeCommand::Resume);
        let recovered = until(&|s| s.state == PlaybackState::Ended);
        cmd(RuntimeCommand::Stop);
        until(&|s| s.state == PlaybackState::Closed && s.worker_done);
        cmd(RuntimeCommand::Open(SourceSpec::AutomaticLocal(path)));
        until(&|s| s.execution == ExecutionState::Running && s.capabilities.can_seek);
        cmd(RuntimeCommand::Pause);
        until(&|s| s.execution == ExecutionState::Paused);
        let reference_seek = cmd(RuntimeCommand::Seek {
            position: authority.resume,
        });
        assert_eq!(reference_seek.seek.unwrap().actual, Some(landed));
        cmd(RuntimeCommand::Resume);
        let reference = until(&|s| s.state == PlaybackState::Ended);
        let a = recovered.eof.summary.unwrap();
        let b = reference.eof.summary.unwrap();
        assert_eq!(a.playable_samples, b.playable_samples);
        assert_eq!(
            recovered.media.produced_frames,
            reference.media.produced_frames
        );
        assert_eq!(a.endpoint, b.endpoint);
        assert_eq!(recovered.output.underrun_events, 0);
        assert_eq!(reference.output.underrun_events, 0);
        assert_eq!(recovered.output.silent_frames_filled, 0);
        assert_eq!(reference.output.silent_frames_filled, 0);
        println!(
            "AE219_CONTINUITY {{\"profile\":{profile},\"resume_ns\":{},\"actual_ns\":{},\"frames\":{},\"source_samples\":{},\"recovered_hash\":{},\"reference_hash\":{},\"digest_equal\":{},\"media_epoch_before\":{},\"media_epoch_after\":{}}}",
            authority.resume.as_nanos(),
            landed.as_nanos(),
            recovered.media.produced_frames,
            a.playable_samples,
            recovered.diagnostic.pcm_hash,
            reference.diagnostic.pcm_hash,
            recovered.diagnostic.pcm_hash == reference.diagnostic.pcm_hash,
            initial.media_epoch.unwrap().get(),
            fresh.media_epoch.unwrap().get()
        );
        cmd(RuntimeCommand::Stop);
        until(&|s| s.state == PlaybackState::Closed && s.worker_done);
    }
    host.shutdown().unwrap();
}
