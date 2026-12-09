//! Test-only streaming PCM reference and actual output-boundary comparison.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
#[path = "ae30/reference.rs"]
mod reference;
#[cfg(not(feature = "diagnostics"))]
fn main() {}
#[cfg(feature = "diagnostics")]
fn main() {
    use liteplayer_core::PlaybackState;
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};
    let args: Vec<_> = std::env::args().skip(1).collect();
    let boundary = std::env::var("AE30_CONTINUATION_FRAME")
        .ok()
        .map(|v| v.parse::<u64>().unwrap())
        .unwrap_or(96000);
    let successor_path = std::env::var("AE30_SUCCESSOR_PATH").ok();
    let successor_url = std::env::var("AE30_SUCCESSOR_URL").ok();
    let only = std::env::var("AE30_ONLY_MODE").ok();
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
            assert!(
                start.elapsed() < Duration::from_secs(25),
                "{:?}",
                s.prepared
            );
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    let mut authority_id = 0;
    for (profile, pair) in args.as_chunks::<2>().0.iter().enumerate() {
        let (n, continuation_hash) = reference::reference(&pair[0], 14695981039346656037).unwrap();
        let (nb, successor_hash) = reference::reference(
            successor_path.as_deref().unwrap_or(&pair[0]),
            continuation_hash,
        )
        .unwrap();
        for (left, right) in [(false, false), (false, true), (true, false), (true, true)] {
            for successor in [false, true] {
                if only.as_deref()
                    == Some(if successor {
                        "continuation"
                    } else {
                        "successor"
                    })
                {
                    continue;
                }
                let make_source = |remote, selected| {
                    let path = if successor && selected == 5 {
                        successor_path.as_deref().unwrap_or(&pair[0])
                    } else {
                        &pair[0]
                    };
                    let url = if successor && selected == 5 {
                        successor_url.as_deref().unwrap_or(&pair[1])
                    } else {
                        &pair[1]
                    };
                    if remote {
                        SourceSpec::RefreshableHttp {
                            identity: LogicalSourceId([selected; 32]),
                            request: Box::new(
                                liteplayer_http::HttpSourceRequest::new(url).unwrap(),
                            ),
                        }
                    } else {
                        SourceSpec::AutomaticLocal(path.into())
                    }
                };
                cmd(RuntimeCommand::Open(make_source(left, 3)));
                let s = until(&|s| s.execution == ExecutionState::Running);
                let identity = SourceIdentity {
                    canonical: [1; 16],
                    queue_entry: [2; 16],
                    selected: [3; 32],
                    representation: [4; 32],
                };
                cmd(RuntimeCommand::BindHandoffIdentity {
                    generation: s.generation.unwrap(),
                    identity,
                });
                let initial = cmd(RuntimeCommand::Snapshot);
                let mut target = identity;
                target.selected = [5; 32];
                if successor {
                    target.canonical = [6; 16];
                    target.queue_entry = [7; 16];
                }
                let spec = Box::new(PreparationSpec {
                    expected: initial.prepared.active.unwrap(),
                    target,
                    semantics: if successor {
                        PreparationTarget::Successor
                    } else {
                        PreparationTarget::Continuation {
                            canonical_frame: boundary,
                        }
                    },
                    alignment: AlignmentConfidence::ExactTimeline,
                    prefill_frames: 2048,
                });
                let source = make_source(right, 5);
                cmd(if successor {
                    authority_id += 1;
                    RuntimeCommand::PrepareSuccessor {
                        authority_id,
                        source,
                        spec,
                    }
                } else {
                    RuntimeCommand::PrepareSource { source, spec }
                });
                let ready = until(&|s| s.prepared.state == PreparedState::Ready);
                cmd(RuntimeCommand::ArmHandoff {
                    prepared_id: ready.prepared.source_id.unwrap(),
                    boundary: if successor {
                        HandoffBoundary::ActiveTerminal
                    } else {
                        HandoffBoundary::CanonicalFrame(boundary)
                    },
                });
                let armed = cmd(RuntimeCommand::Snapshot);
                cmd(RuntimeCommand::CommitHandoff {
                    plan_id: armed.prepared.plan_id.unwrap(),
                });
                let committed = until(&|s| s.prepared.state == PreparedState::Committed);
                assert!(
                    committed.output_epoch == initial.output_epoch
                        || committed.state == PlaybackState::Ended
                );
                assert_eq!(committed.outputs, initial.outputs);
                let ended = until(&|s| s.state == PlaybackState::Ended);
                assert_eq!(ended.output.accepted_silent_frames, 0);
                assert_eq!(ended.output.underrun_events, 0);
                let expected = if successor {
                    successor_hash
                } else {
                    continuation_hash
                };
                assert_eq!(
                    ended.diagnostic.pcm_hash, expected,
                    "profile={profile} remote={left}/{right} successor={successor}"
                );
                let total = if successor { n + nb } else { n };
                let prefix = if successor { n } else { boundary };
                assert_eq!(prefix + ended.output.accepted_media_frames, total);
                assert_eq!(ended.diagnostic.callback[0], 0);
                assert_eq!(ended.diagnostic.callback_reclaims, 0);
                println!(
                    "AE30_CONTINUITY {{\"profile\":{profile},\"remote_a\":{left},\"remote_b\":{right},\"successor\":{successor},\"frames\":{total},\"expected_hash\":{expected},\"actual_hash\":{},\"skipped\":0,\"duplicate\":0,\"wrong\":0,\"synthetic_silence\":0,\"callback_alloc\":0,\"callback_free\":0}}",
                    ended.diagnostic.pcm_hash
                );
                cmd(RuntimeCommand::Stop);
                until(&|s| {
                    s.state == PlaybackState::Closed
                        && s.worker_done
                        && s.prepared.media_actors == 1
                });
            }
        }
    }
    host.shutdown().unwrap();
}
