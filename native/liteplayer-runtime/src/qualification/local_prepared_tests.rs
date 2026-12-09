use super::*;
use crate::*;
use liteplayer_core::PlaybackState;
use liteplayer_engine::successor::SuccessorState;
use std::{io::Write, thread};
#[allow(dead_code)]
#[path = "../../examples/ae32_reference.rs"]
mod reference;

fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Result<Snapshot, RuntimeError> {
    h.try_command(c)?
        .wait_timeout(Duration::from_secs(10))
        .expect("receipt watchdog")
}
fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let s = command(h, RuntimeCommand::Snapshot).unwrap();
        assert!(s.failure.is_none(), "{s:?}");
        assert!(
            s.local_io_workers <= 2 && s.prepared.inspectors <= 1 && s.prepared.media_actors <= 2
        );
        assert!(
            s.ring_frames <= crate::RING_FRAMES && s.prepared.queued_frames <= crate::RING_FRAMES
        );
        if p(&s) {
            return s;
        }
        assert!(Instant::now() < deadline, "snapshot watchdog {s:?}");
        thread::sleep(Duration::from_millis(1));
    }
}
fn identity(run: &QualificationRun, name: &str, n: u64) -> SourceIdentity {
    let mut occurrence = [7; 16];
    occurrence[..8].copy_from_slice(&n.to_le_bytes());
    let hash = digest::file(&run.fixtures.join(name)).unwrap();
    let mut bytes = [0; 32];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&hash[i * 2..i * 2 + 2], 16).unwrap();
    }
    let mut canonical = [0; 16];
    canonical.copy_from_slice(&bytes[..16]);
    SourceIdentity {
        canonical,
        queue_entry: occurrence,
        selected: bytes,
        representation: bytes,
    }
}
fn spec(active: ActiveAuthority, target: SourceIdentity) -> PreparationSpec {
    PreparationSpec {
        expected: active,
        target,
        semantics: PreparationTarget::Successor,
        alignment: AlignmentConfidence::ExactTimeline,
        prefill_frames: 2048,
    }
}
fn submit_prepare(
    h: &PlaybackHandle,
    run: &QualificationRun,
    s: &Snapshot,
    b: &str,
    id: u64,
) -> Snapshot {
    let active = s.prepared.active.unwrap();
    command(
        h,
        RuntimeCommand::PrepareSuccessor {
            authority_id: id,
            source: SourceSpec::AutomaticLocal(run.fixtures.join(b)),
            spec: Box::new(spec(active, identity(run, b, id + 1))),
        },
    )
    .unwrap()
}
fn prepare(h: &PlaybackHandle, run: &QualificationRun, s: &Snapshot, b: &str, id: u64) -> Snapshot {
    submit_prepare(h, run, s, b, id);
    until(h, |s| {
        assert!(s.prepared.failure.is_none(), "{s:?}");
        s.prepared.state == PreparedState::Ready
    })
}
fn arm(h: &PlaybackHandle, s: &Snapshot) -> Snapshot {
    let s = command(
        h,
        RuntimeCommand::ArmHandoff {
            prepared_id: s.prepared.source_id.unwrap(),
            boundary: HandoffBoundary::ActiveTerminal,
        },
    )
    .unwrap();
    command(
        h,
        RuntimeCommand::CommitHandoff {
            plan_id: s.prepared.plan_id.unwrap(),
        },
    )
    .unwrap()
}
fn save(
    run: &QualificationRun,
    final_snapshot: &Snapshot,
    paths: &[PathBuf],
    expected_switches: usize,
    prefix: bool,
) {
    let trace = run
        .trace
        .lock()
        .unwrap()
        .take()
        .expect("owner trace on join");
    assert!(!trace.overflow, "bounded accepted trace overflow");
    let mut raw = std::io::BufWriter::with_capacity(
        256 * 1024,
        fs::File::create(run.out.join("accepted.f32le")).unwrap(),
    );
    for v in &trace.samples[..trace.sample_count] {
        raw.write_all(&v.to_le_bytes()).unwrap();
    }
    let mut spans = fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    writeln!(
        spans,
        "epoch\tfirst_frame\tframes\tmedia\tsilence\tplan\told_prefix\tnew_media"
    )
    .unwrap();
    for s in &trace.spans[..trace.span_count] {
        writeln!(
            spans,
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
            s.epoch, s.first_frame, s.frames, s.media, s.silence, s.plan, s.old_prefix, s.new_media
        )
        .unwrap();
    }
    fs::write(
        run.out.join("lifecycle-receipts.txt"),
        format!("{:#?}\n{final_snapshot:#?}", run.events.lock().unwrap()),
    )
    .unwrap();
    let mut expected = fs::File::create(run.out.join("reference.f32le")).unwrap();
    let mut expected_frames = 0;
    let mut boundaries = Vec::new();
    for (i, path) in paths.iter().enumerate() {
        if i > 0 {
            boundaries.push(expected_frames as usize);
        }
        expected_frames +=
            reference::reference(path.to_str().unwrap(), 14695981039346656037, &mut expected)
                .unwrap()
                .0;
    }
    drop(raw);
    drop(expected);
    let actual = fs::read(run.out.join("accepted.f32le")).unwrap();
    let expected = fs::read(run.out.join("reference.f32le")).unwrap();
    let differences = actual
        .chunks_exact(8)
        .zip(expected.chunks_exact(8))
        .filter(|(a, b)| a != b)
        .count();
    let switches = trace.spans[..trace.span_count]
        .iter()
        .filter(|s| s.plan != 0)
        .count();
    let silence: usize = trace.spans[..trace.span_count]
        .iter()
        .map(|s| s.silence)
        .sum();
    fs::write(run.out.join("pcm-result.json"),format!(
        "{{\"authority_kind\":\"qualification_local\",\"profile_issued\":false,\"resource_model_qualified\":false,\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{},\"accepted_switches\":{},\"accepted_silence\":{},\"rejected_buffers\":{},\"overflow\":{},\"acoustic\":\"NOT_MEASURED\"}}\n",
        actual.len()/8,expected_frames,differences,switches,silence,trace.rejected_buffers,trace.overflow)).unwrap();
    if prefix {
        assert!(actual.len() <= expected.len(), "accepted prefix length");
    } else {
        assert_eq!(actual.len(), expected.len(), "exact PCM length");
    }
    assert_eq!(differences, 0, "exact accepted PCM A||B");
    assert_eq!(silence, 0);
    assert_eq!(switches, expected_switches);
    let actual_boundaries: Vec<_> = trace.spans[..trace.span_count]
        .iter()
        .filter(|s| s.plan != 0)
        .map(|s| s.first_frame + s.old_prefix)
        .collect();
    assert_eq!(
        actual_boundaries, boundaries,
        "each native switch at exact A/B boundary"
    );
    assert_eq!(
        final_snapshot.diagnostic.owners, [0; 7],
        "all output owners retired"
    );
    assert_eq!(final_snapshot.local_io_workers, 0);
    assert!(final_snapshot.worker_done);
}
struct ReleaseOnDrop(Arc<QualificationRun>);
impl Drop for ReleaseOnDrop {
    fn drop(&mut self) {
        self.0.release();
    }
}
fn atomic_until(p: impl Fn() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while !p() {
        assert!(Instant::now() < deadline, "test barrier watchdog");
        thread::sleep(Duration::from_millis(1));
    }
}
fn paused(h: &PlaybackHandle) -> Snapshot {
    command(h, RuntimeCommand::Pause).unwrap();
    until(h, |s| s.execution == ExecutionState::Paused)
}
fn enter_stage(
    h: &PlaybackHandle,
    run: &QualificationRun,
    bound: &Snapshot,
    b: &str,
    stage: &str,
) -> Snapshot {
    match stage {
        "inspecting" => {
            run.hold_checkpoint.store(1, Ordering::Release);
        }
        "admitted" => {
            run.hold_owner_state.store(1, Ordering::Release);
        }
        "preparing" => {
            run.hold_owner_state.store(2, Ordering::Release);
        }
        "commit-request" => {
            run.hold_before_arm.store(true, Ordering::Release);
        }
        _ => {}
    }
    submit_prepare(h, run, bound, b, 1);
    if stage == "inspecting" {
        atomic_until(|| run.reached_checkpoint.load(Ordering::Acquire) == 1);
        return command(h, RuntimeCommand::Snapshot).unwrap();
    }
    if stage == "admitted" || stage == "preparing" {
        return until(h, |s| {
            s.prepared.state
                == if stage == "admitted" {
                    PreparedState::Admitted
                } else {
                    PreparedState::Preparing
                }
        });
    }
    let ready = until(h, |s| {
        assert!(s.prepared.failure.is_none(), "{s:?}");
        s.prepared.state == PreparedState::Ready
    });
    if stage == "ready" {
        return ready;
    }
    let armed = command(
        h,
        RuntimeCommand::ArmHandoff {
            prepared_id: ready.prepared.source_id.unwrap(),
            boundary: HandoffBoundary::ActiveTerminal,
        },
    )
    .unwrap();
    if stage == "armed" {
        return armed;
    }
    let requested = command(
        h,
        RuntimeCommand::CommitHandoff {
            plan_id: armed.prepared.plan_id.unwrap(),
        },
    )
    .unwrap();
    if stage == "native-armed" {
        atomic_until(|| run.native_arms.load(Ordering::Acquire) == 1);
    }
    requested
}

#[test]
#[ignore = "RCG-01 owned private PipeWire runner only; external watchdog"]
fn qualified_local_pipeline() {
    let case = std::env::var("RCG01_CASE").unwrap_or_default();
    if case == "negative-env" || case == "negative-pid" {
        assert!(
            QualificationRun::load().is_err(),
            "unowned environment must fail before native host"
        );
        return;
    }
    let mut run = QualificationRun::load().expect("BLOCKED_ENV private fixture identity");
    if case == "negative-expired" {
        Arc::get_mut(&mut run).unwrap().deadline = Instant::now() - Duration::from_secs(1);
        assert!(
            run.grant_local(
                &SourceSpec::AutomaticLocal(run.fixtures.join("b-48000.m4a")),
                run.cookie
            )
            .is_err()
        );
        assert_eq!(run.nonce.load(Ordering::Acquire), 0);
        return;
    }
    let baseline_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let baseline_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    crate::tests::qualification_hooks(run.clone());
    let mut runtime = PlaybackRuntime::new().expect("BLOCKED_ENV native host");
    let _release = ReleaseOnDrop(run.clone());
    let h = runtime.handle();
    let a = std::env::var("RCG01_A").unwrap_or("a-48000.m4a".into());
    let b = std::env::var("RCG01_B").unwrap_or("b-48000.m4a".into());
    run.fixture(&SourceSpec::AutomaticLocal(run.fixtures.join(&a)))
        .unwrap();
    run.fixture(&SourceSpec::AutomaticLocal(run.fixtures.join(&b)))
        .unwrap();
    command(
        &h,
        RuntimeCommand::Open(SourceSpec::AutomaticLocal(run.fixtures.join(&a))),
    )
    .unwrap();
    let playing = until(&h, |s| {
        s.state == PlaybackState::Playing
            && s.route.server_cookie != 0
            && s.output.accepted_media_frames > 0
    });
    assert_eq!(playing.prepared.inspectors, 0);
    assert_eq!(playing.prepared.inspection_bytes, 0);
    assert_eq!(
        run.nonce.load(Ordering::Acquire),
        0,
        "ordinary Open has no experimental authority"
    );
    run.note(format!("initial_playing {playing:?}"));
    let mut bound = command(
        &h,
        RuntimeCommand::BindHandoffIdentity {
            generation: playing.generation.unwrap(),
            identity: identity(&run, &a, 1),
        },
    )
    .unwrap();
    let mut expected = vec![run.fixtures.join(&a)];
    let mut switches = 0;
    let mut prefix = false;
    if let Some(stage) = case
        .strip_prefix("revoke-")
        .or_else(|| case.strip_prefix("stop-"))
        .or_else(|| case.strip_prefix("shutdown-"))
    {
        paused(&h);
        let at = enter_stage(&h, &run, &bound, &b, stage);
        run.note(format!("at_stage={stage} {at:?}"));
        if case.starts_with("revoke-") {
            let revoked = command(&h, RuntimeCommand::RevokeSuccessor { authority_id: 1 }).unwrap();
            assert_eq!(
                revoked.prepared.successor.unwrap().state,
                SuccessorState::Revoked
            );
            assert_eq!(revoked.prepared.counters.committed, 0);
            run.note(format!("effective_revoke {revoked:?}"));
            run.release();
            until(&h, |s| {
                s.prepared.inspectors == 0 && s.prepared.media_actors == 1
            });
            command(&h, RuntimeCommand::Resume).unwrap();
        } else {
            prefix = true;
            if case.starts_with("stop-") {
                let stopped = command(&h, RuntimeCommand::Stop).unwrap();
                run.note(format!("stop_receipt {stopped:?}"));
                run.release();
                until(&h, |s| {
                    s.state == PlaybackState::Closed
                        && s.worker_done
                        && s.local_io_workers == 0
                        && s.prepared.inspectors == 0
                });
            } else {
                let shutting = command(&h, RuntimeCommand::Shutdown).unwrap();
                run.note(format!("shutdown_receipt {shutting:?}"));
                run.release();
            }
        }
    } else if case == "negative-cookie" || case == "negative-outside" {
        paused(&h);
        let source = if case == "negative-outside" {
            SourceSpec::AutomaticLocal(
                PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .join("../../tests/qualification/fixtures/local-prepared/b-48000.m4a"),
            )
        } else {
            SourceSpec::AutomaticLocal(run.fixtures.join(&b))
        };
        command(
            &h,
            RuntimeCommand::PrepareSuccessor {
                authority_id: 1,
                source,
                spec: Box::new(spec(bound.prepared.active.unwrap(), identity(&run, &b, 2))),
            },
        )
        .unwrap();
        let refused = until(&h, |s| s.prepared.failure.is_some());
        assert_eq!(refused.prepared.candidate_input_opens, 0);
        assert_eq!(refused.prepared.counters.committed, 0);
        assert_eq!(run.nonce.load(Ordering::Acquire), 0);
        run.note(format!("isolation_refused {refused:?}"));
        command(&h, RuntimeCommand::Resume).unwrap();
    } else if case == "negative-permit" {
        paused(&h);
        let source = SourceSpec::AutomaticLocal(run.fixtures.join(&b));
        let mut permit = run
            .grant_local(&source, playing.route.server_cookie)
            .unwrap();
        assert!(
            run.grant_local(&source, playing.route.server_cookie)
                .is_err(),
            "one in-flight permit"
        );
        permit.checkpoint(0).unwrap();
        assert!(permit.checkpoint(0).is_err(), "inspection replay");
        permit.checkpoint(1).unwrap();
        assert!(permit.checkpoint(1).is_err(), "opening replay");
        assert!(permit.checkpoint(2).is_err(), "no third authorization");
        drop(permit);
        assert_eq!(bound.prepared.candidate_input_opens, 0);
        command(&h, RuntimeCommand::Resume).unwrap();
    } else if case == "supersede" {
        paused(&h);
        let old = prepare(&h, &run, &bound, &b, 1);
        let replacement = "b-44100.m4a";
        let latest = prepare(&h, &run, &bound, replacement, 2);
        assert_ne!(old.prepared.source_id, latest.prepared.source_id);
        assert!(
            command(
                &h,
                RuntimeCommand::ArmHandoff {
                    prepared_id: old.prepared.source_id.unwrap(),
                    boundary: HandoffBoundary::ActiveTerminal
                }
            )
            .is_err()
        );
        arm(&h, &latest);
        command(&h, RuntimeCommand::Resume).unwrap();
        let committed = until(&h, |s| {
            s.prepared
                .successor
                .is_some_and(|f| f.state == SuccessorState::Committed)
        });
        assert_eq!(committed.prepared.successor.unwrap().authority_id, 2);
        assert_eq!(committed.prepared.counters.committed, 1);
        run.note(format!(
            "superseded_old={:?} committed={committed:?}",
            old.prepared.source_id
        ));
        expected.push(run.fixtures.join(replacement));
        switches = 1;
    } else if case == "decode-failure" || case == "budget-refusal" {
        paused(&h);
        let candidate = if case == "decode-failure" {
            "corrupt-48000.m4a"
        } else {
            "budget-44100.m4a"
        };
        submit_prepare(&h, &run, &bound, candidate, 1);
        let failed = until(&h, |s| s.prepared.failure.is_some());
        assert_eq!(failed.prepared.counters.committed, 0);
        if case == "budget-refusal" {
            assert_eq!(
                failed.prepared.failure,
                Some(PreparationError::PreparedResourceBudgetExceeded)
            );
            assert_eq!(failed.prepared.candidate_input_opens, 0);
        } else {
            // Prepared preroll maps a real FFmpeg AAC decode rejection to
            // InvalidSource; it does not fail the still-valid active track.
            assert_eq!(
                failed.prepared.failure,
                Some(PreparationError::InvalidSource)
            );
            let events = run.events.lock().unwrap();
            assert!(
                events
                    .iter()
                    .any(|s| s.contains("candidate_worker_finished")
                        && s.contains("input_opens: 1")
                        && s.contains("decoder_constructions: 1"))
            );
        }
        run.note(format!("candidate_refused {failed:?}"));
        run.release();
        command(&h, RuntimeCommand::Resume).unwrap();
    } else if case == "metadata-change" {
        paused(&h);
        run.hold_checkpoint.store(2, Ordering::Release);
        submit_prepare(&h, &run, &bound, &b, 1);
        atomic_until(|| run.reached_checkpoint.load(Ordering::Acquire) == 2);
        let path = run.fixtures.join(&b);
        let mut bytes = fs::read(&path).unwrap();
        let end = bytes.len() - 1;
        bytes[end] ^= 1;
        fs::write(path, bytes).unwrap();
        run.release();
        let failed = until(&h, |s| s.prepared.failure.is_some());
        assert_eq!(
            failed.prepared.failure,
            Some(PreparationError::PreparedMetadataChanged)
        );
        assert_eq!(failed.prepared.candidate_input_opens, 0);
        run.note(format!("metadata_refused {failed:?}"));
        command(&h, RuntimeCommand::Resume).unwrap();
    } else {
        let count = if case == "stress-100" { 100 } else { 1 };
        for id in 1..=count {
            if case == "stale-duplicate" || case == "commit-wins" || case == "paused-progress" {
                paused(&h);
            }
            let ready = if case == "paused-progress" {
                run.hold_checkpoint.store(2, Ordering::Release);
                submit_prepare(&h, &run, &bound, &b, id);
                atomic_until(|| run.reached_checkpoint.load(Ordering::Acquire) == 2);
                run.note(
                    "paused Admitted->Opening progressed without client Snapshot polling".into(),
                );
                run.release();
                until(&h, |s| s.prepared.state == PreparedState::Ready)
            } else {
                prepare(&h, &run, &bound, &b, id)
            };
            run.note(format!("ready {ready:?}"));
            if case == "stale-duplicate" {
                for component in 0..4 {
                    let mut stale = ready.prepared.active.unwrap();
                    match component {
                        0 => stale.generation = stale.generation.checked_next().unwrap(),
                        1 => stale.media_epoch = stale.media_epoch.checked_next().unwrap(),
                        2 => stale.source_revision += 1,
                        _ => stale.identity.queue_entry = [99; 16],
                    }
                    assert!(
                        command(
                            &h,
                            RuntimeCommand::PrepareSuccessor {
                                authority_id: 2,
                                source: SourceSpec::AutomaticLocal(run.fixtures.join(&b)),
                                spec: Box::new(spec(stale, identity(&run, &b, 3)))
                            }
                        )
                        .is_err()
                    );
                }
                assert!(
                    command(
                        &h,
                        RuntimeCommand::ArmHandoff {
                            prepared_id: ready.prepared.source_id.unwrap() + 1,
                            boundary: HandoffBoundary::ActiveTerminal
                        }
                    )
                    .is_err()
                );
            }
            if case == "commit-wins" {
                run.hold_promotion.store(true, Ordering::Release);
            }
            let requested = arm(&h, &ready);
            run.note(format!("commit_request {requested:?}"));
            if case == "stale-duplicate" || case == "commit-wins" || case == "paused-progress" {
                command(&h, RuntimeCommand::Resume).unwrap();
            }
            if case == "commit-wins" {
                atomic_until(|| run.accepted_before_promotion.load(Ordering::Acquire));
                let revoke = h
                    .try_command(RuntimeCommand::RevokeSuccessor { authority_id: id })
                    .unwrap();
                run.note("actual_output_accept_before_owner_promotion_and_revoke".into());
                run.release();
                let fact = revoke
                    .wait_timeout(Duration::from_secs(10))
                    .unwrap()
                    .unwrap();
                assert_eq!(
                    fact.prepared.successor.unwrap().state,
                    SuccessorState::Committed
                );
                run.note(format!("commit_wins_revoke_receipt {fact:?}"));
            }
            bound = until(&h, |s| {
                s.prepared
                    .successor
                    .is_some_and(|f| f.state == SuccessorState::Committed && f.authority_id == id)
            });
            assert_eq!(bound.prepared.counters.committed, id);
            assert_eq!(bound.generation.unwrap().get(), id + 1);
            assert_eq!(
                bound.prepared.successor.unwrap().prepared.spec.target,
                identity(&run, &b, id + 1)
            );
            if let Some(active) = bound.prepared.active {
                assert_eq!(active.identity, identity(&run, &b, id + 1));
            } else {
                assert_eq!(
                    bound.state,
                    PlaybackState::Ended,
                    "short B terminal catch-up"
                );
                assert!(bound.facts_current);
            }
            assert_eq!(
                bound.outputs, 1,
                "one native stream across Prepared promotion"
            );
            assert!(bound.local_io_workers <= 2);
            run.note(format!("committed {bound:?}"));
            if case == "stale-duplicate" {
                assert!(
                    command(
                        &h,
                        RuntimeCommand::CommitHandoff {
                            plan_id: bound.prepared.plan_id.unwrap() + 1
                        }
                    )
                    .is_err()
                );
                assert!(
                    command(
                        &h,
                        RuntimeCommand::CommitHandoff {
                            plan_id: bound.prepared.plan_id.unwrap()
                        }
                    )
                    .is_err()
                );
                assert!(
                    command(
                        &h,
                        RuntimeCommand::RevokeSuccessor {
                            authority_id: id + 100
                        }
                    )
                    .is_err()
                );
                let duplicate =
                    command(&h, RuntimeCommand::RevokeSuccessor { authority_id: id }).unwrap();
                assert_eq!(
                    duplicate.prepared.successor.unwrap().state,
                    SuccessorState::Committed
                );
                for _ in 0..100 {
                    let duplicate = command(&h, RuntimeCommand::Snapshot).unwrap();
                    assert_eq!(duplicate.prepared.counters.committed, 1);
                    assert_eq!(
                        duplicate.prepared.successor.unwrap().new_generation,
                        bound.generation
                    );
                }
            }
            expected.push(run.fixtures.join(&b));
            switches += 1;
        }
    }
    if !prefix {
        let ended = until(&h, |s| {
            s.state == PlaybackState::Ended && s.worker_done && s.local_io_workers == 0
        });
        run.note(format!("ended {ended:?}"));
    }
    run.release();
    fs::write(run.out.join("shutdown.started"), "join").unwrap();
    let started = Instant::now();
    let final_snapshot = runtime.shutdown().unwrap();
    assert!(
        run.grant_local(
            &SourceSpec::AutomaticLocal(run.fixtures.join(&b)),
            playing.route.server_cookie
        )
        .is_err(),
        "run authority revoked on host retirement"
    );
    assert!(started.elapsed() < Duration::from_secs(15));
    let shutdown_ms = started.elapsed().as_millis();
    fs::write(run.out.join("shutdown.finished"), "joined").unwrap();
    save(&run, &final_snapshot, &expected, switches, prefix);
    drop(h);
    drop(runtime);
    let fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let tasks = fs::read_dir("/proc/self/task").unwrap().count();
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{baseline_fds},\"after_fds\":{fds},\"before_tasks\":{baseline_tasks},\"after_tasks\":{tasks},\"shutdown_ms\":{shutdown_ms}}}\n")).unwrap();
    assert_eq!(fds, baseline_fds, "FD retirement");
    assert_eq!(tasks, baseline_tasks, "thread retirement");
}
