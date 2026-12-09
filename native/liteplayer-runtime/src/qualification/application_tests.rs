//! The application gate runs in the SAME private cfg(test,diagnostics) binary.
use super::*;
use crate::{application::*, *};
use liteplayer_core::PlaybackState;
use std::{io::Write, thread};
#[allow(dead_code)]
#[path = "../../examples/ae32_reference.rs"]
mod reference;
#[path = "queue_edits_cases.rs"]
mod queue_edits_cases;
const WAIT: Duration = Duration::from_secs(12);
fn until(p: impl Fn() -> bool) {
    let start = Instant::now();
    while !p() {
        assert!(start.elapsed() < WAIT, "application watchdog");
        thread::sleep(Duration::from_millis(1));
    }
}
fn done(r: &CommandReceipt) -> CommandOutcome {
    r.wait_timeout(WAIT).outcome.expect("command watchdog")
}
fn submit(h: &SessionHandle, c: SessionCommand) -> CommandOutcome {
    done(&h.submit(c).unwrap())
}
fn ok(h: &SessionHandle, c: SessionCommand) {
    assert_eq!(submit(h, c), CommandOutcome::Completed);
}
fn private(h: &SessionHandle, c: Message) {
    assert_eq!(
        done(&h.qualification_message(c).unwrap()),
        CommandOutcome::Completed
    );
}
fn ns(h: &PlaybackHandle) -> Snapshot {
    h.try_command(RuntimeCommand::Snapshot)
        .unwrap()
        .wait_timeout(WAIT)
        .unwrap()
        .unwrap()
}
fn native_until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
    let start = Instant::now();
    loop {
        let s = ns(h);
        assert!(s.failure.is_none(), "{s:?}");
        assert!(
            s.local_io_workers <= 2 && s.prepared.inspectors <= 1 && s.prepared.media_actors <= 2
        );
        if p(&s) {
            return s;
        }
        assert!(start.elapsed() < WAIT, "native watchdog {s:?}");
        thread::sleep(Duration::from_millis(1));
    }
}
fn entry(run: &QualificationRun, name: &str, n: u8) -> QueueEntry {
    let sha = digest::file(&run.fixtures.join(name)).unwrap();
    let mut hash = [0; 32];
    for (i, b) in hash.iter_mut().enumerate() {
        *b = u8::from_str_radix(&sha[i * 2..i * 2 + 2], 16).unwrap();
    }
    let mut canonical = [0; 16];
    canonical.copy_from_slice(&hash[..16]);
    QueueEntry::new(
        QueueEntryId::new([n; 16]).unwrap(),
        CanonicalId::new(canonical).unwrap(),
        SelectedSourceId::new(hash).unwrap(),
        RepresentationId::new(hash).unwrap(),
        run.fixtures.join(name),
    )
    .unwrap()
}
struct Release(Arc<QualificationRun>, Arc<crate::tests::Hooks>);
impl Drop for Release {
    fn drop(&mut self) {
        self.0.release();
        self.1.release();
        self.1
            .hold_application_activation
            .store(false, Ordering::Release);
    }
}
fn stage(h: &SessionHandle, n: &PlaybackHandle, run: &QualificationRun, stage: &str) {
    match stage {
        "inspecting" => run.hold_checkpoint.store(1, Ordering::Release),
        "admitted" => run.hold_owner_state.store(1, Ordering::Release),
        "preparing" => run.hold_owner_state.store(2, Ordering::Release),
        "commit-request" => run.hold_before_arm.store(true, Ordering::Release),
        _ => {}
    }
    private(h, Message::PrepareSuccessor { commit: false });
    if stage == "inspecting" {
        until(|| run.reached_checkpoint.load(Ordering::Acquire) == 1);
        return;
    }
    if stage == "admitted" || stage == "preparing" {
        native_until(n, |s| {
            s.prepared.state
                == if stage == "admitted" {
                    PreparedState::Admitted
                } else {
                    PreparedState::Preparing
                }
        });
        return;
    }
    native_until(n, |s| s.prepared.state == PreparedState::Ready);
    if stage == "ready" {
        return;
    }
    private(h, Message::ArmSuccessor);
    if stage == "armed" {
        return;
    }
    private(h, Message::CommitSuccessor);
    if stage == "native-armed" {
        until(|| run.native_arms.load(Ordering::Acquire) == 1);
    }
}
// Compare every accepted stereo frame with independent sequential FFmpeg
// references. Cuts are declared by the scenario, never inferred as success.
pub(super) fn save(
    run: &QualificationRun,
    final_native: &Snapshot,
    events: &[SessionEvent],
    segments: &[(&str, bool)],
    switches: usize,
) {
    let trace = run
        .trace
        .lock()
        .unwrap()
        .take()
        .expect("actual Native trace");
    assert!(!trace.overflow);
    assert_eq!(trace.rejected_buffers, 0);
    let mut raw = fs::File::create(run.out.join("accepted.f32le")).unwrap();
    for v in &trace.samples[..trace.sample_count] {
        raw.write_all(&v.to_le_bytes()).unwrap();
    }
    drop(raw);
    let mut refs = Vec::new();
    for (name, _) in segments {
        let path = run.out.join(format!("reference-{}.f32le", refs.len()));
        let mut file = fs::File::create(&path).unwrap();
        reference::reference(
            run.fixtures.join(name).to_str().unwrap(),
            14695981039346656037,
            &mut file,
        )
        .unwrap();
        drop(file);
        refs.push(fs::read(path).unwrap());
    }
    let actual = fs::read(run.out.join("accepted.f32le")).unwrap();
    assert!(!actual.is_empty(), "no actual output acceptance");
    let mut expected = Vec::new();
    let mut segment = 0;
    let mut offset = 0;
    let mut epoch = 0;
    let mut count = 0;
    let mut spans = fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    writeln!(
        spans,
        "epoch\tfirst_frame\tframes\tmedia\tsilence\tplan\told_prefix\tnew_media"
    )
    .unwrap();
    let advance = |segment: &mut usize, offset: &mut usize| {
        if segments[*segment].1 {
            assert_eq!(
                *offset,
                refs[*segment].len(),
                "full segment {}",
                segments[*segment].0
            );
        }
        *segment += 1;
        assert!(*segment < refs.len(), "unexpected accepted source");
        *offset = 0;
    };
    for s in &trace.spans[..trace.span_count] {
        writeln!(
            spans,
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
            s.epoch, s.first_frame, s.frames, s.media, s.silence, s.plan, s.old_prefix, s.new_media
        )
        .unwrap();
        assert_eq!(s.silence, 0);
        if epoch != 0 && s.epoch != epoch {
            advance(&mut segment, &mut offset);
        }
        epoch = s.epoch;
        let mut take = |frames: usize, segment: usize, offset: &mut usize| {
            let end = *offset + frames * 8;
            assert!(end <= refs[segment].len(), "too many accepted frames");
            expected.extend_from_slice(&refs[segment][*offset..end]);
            *offset = end;
        };
        if s.plan != 0 {
            count += 1;
            take(s.old_prefix, segment, &mut offset);
            assert_eq!(
                offset,
                refs[segment].len(),
                "Prepared exact terminal boundary"
            );
            advance(&mut segment, &mut offset);
            take(s.new_media, segment, &mut offset);
        } else {
            take(s.media, segment, &mut offset);
        }
    }
    assert_eq!(segment + 1, segments.len(), "missing accepted segment");
    if segments[segment].1 {
        assert_eq!(offset, refs[segment].len());
    }
    assert_eq!(count, switches);
    fs::write(run.out.join("reference.f32le"), &expected).unwrap();
    assert_eq!(actual, expected, "independent accepted PCM oracle");
    fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"different_frames\":0,\"accepted_switches\":{count},\"overflow\":false,\"native_acceptance\":true,\"acoustic\":\"NOT_MEASURED\"}}\n",actual.len()/8)).unwrap();
    fs::write(
        run.out.join("application-events.txt"),
        format!("{events:#?}"),
    )
    .unwrap();
    fs::write(
        run.out.join("lifecycle-receipts.txt"),
        format!(
            "{:#?}\n{final_native:#?}\nsegments={segments:?}",
            run.events.lock().unwrap()
        ),
    )
    .unwrap();
    assert_eq!(final_native.diagnostic.owners, [0; 7]);
    assert_eq!(final_native.local_io_workers, 0);
    assert!(final_native.worker_done);
}
#[test]
#[ignore = "RCG-02 private daemon; external watchdog; one session per process"]
fn headless_authority() {
    let case = std::env::var("RCG01_CASE").unwrap();
    let run = QualificationRun::load().expect("owned isolated runtime");
    let before_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let before_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let hooks = crate::tests::application_hooks(run.clone());
    let _release = Release(run.clone(), hooks.clone());
    let mut host = SessionHost::new().unwrap();
    assert!(SessionHost::new().is_err(), "one host per process");
    let h = host.handle();
    let n = host.native_handle();
    // NUI-01: projection reads native levels, not UI defaults. Restore before
    // opening audio so the existing independent PCM oracle stays unchanged.
    for (volume, muted) in [(0.25, true), (1.0, false)] {
        let r = n.try_command(RuntimeCommand::SetVolume { volume }).unwrap();
        r.wait_timeout(WAIT).unwrap().unwrap();
        let r = n.try_command(RuntimeCommand::SetMuted { muted }).unwrap();
        r.wait_timeout(WAIT).unwrap().unwrap();
        until(|| h.snapshot().volume == volume && h.snapshot().muted == muted);
    }
    let a = entry(&run, "a-48000.m4a", 1);
    let b = entry(
        &run,
        if case == "tiny-terminal" {
            "tiny-44100.m4a"
        } else {
            "b-44100.m4a"
        },
        2,
    );
    let c = entry(&run, "a-44100.m4a", 3);
    let mut events = Vec::new();
    let mut sub = h.subscribe_from(0);
    if case.starts_with("nui-origin-") {
        queue_edits_cases::initial_origins(&h,&run,&[a.clone(),b.clone(),c.clone()]);
    } else { ok(
        &h,
        SessionCommand::ReplaceQueue {
            expected_revision: 0,
            entries: vec![a.clone(), b.clone(), c.clone()],
        },
    ); }
    ok(
        &h,
        SessionCommand::PlayOccurrence {
            expected_revision: 1,
            occurrence: a.id,
        },
    );
    let playing = native_until(&n, |s| {
        s.output.accepted_media_frames > 0 && s.prepared.active.is_some()
    });
    assert_eq!(run.nonce.load(Ordering::Acquire), 0);
    assert_eq!(playing.prepared.candidate_input_opens, 0);
    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
    assert_eq!(h.snapshot().next_occurrence, Some(b.id));
    let mut segments = vec![("a-48000.m4a", false)];
    let mut switches = 0;
    let mut receipts = Vec::new();
    if let Some(stage_name) = case
        .strip_prefix("stop-")
        .or_else(|| case.strip_prefix("shutdown-"))
        .filter(|s| *s != "opening")
    {
        ok(&h, SessionCommand::Pause);
        stage(&h, &n, &run, stage_name);
        let receipt = if case.starts_with("stop-") {
            h.submit(SessionCommand::Stop).unwrap()
        } else {
            h.request_shutdown()
        };
        run.release();
        assert_eq!(done(&receipt), CommandOutcome::Completed);
        receipts.push(receipt.status());
    } else {
        match case.as_str() {
            name if name.starts_with("nui-") => queue_edits_cases::run_case(
                name,
                &h,
                &n,
                &run,
                &a,
                &b,
                &c,
                &mut segments,
                &mut switches,
            ),
            "terminal-pause" | "terminal-resume" => {
                hooks.hold_end.store(true, Ordering::Release);
                ok(&h, SessionCommand::ReplaceQueue {
                    expected_revision: 1,
                    entries: vec![a.clone()],
                });
                native_until(&n, |s| s.output.matched_drains == 1);
                let generation = h.snapshot().native_generation;
                let outcome = submit(&h, if case == "terminal-pause" { SessionCommand::Pause } else { SessionCommand::Resume });
                hooks.hold_end.store(false, Ordering::Release);
                ns(&n); // wake the held native owner, without a playback command
                native_until(&n, |s| s.state == PlaybackState::Ended);
                assert_eq!(outcome, CommandOutcome::Completed);
                assert!(!h.snapshot().desired_paused);
                assert_eq!(h.snapshot().native_generation, generation);
                segments = vec![("a-48000.m4a", true)];
            }
            "ended-pause" | "ended-replay" | "ended-history" | "ended-add" | "ended-next" | "ended-play-now" => {
                native_until(&n, |s| {
                    s.state == PlaybackState::Ended
                        && s.worker_done
                        && h.snapshot().accepted.as_ref().is_some_and(|x| x.entry.id == c.id)
                });
                until(|| h.snapshot().logical_exits == 3);
                segments = vec![
                    ("a-48000.m4a", true),
                    ("b-44100.m4a", true),
                    ("a-44100.m4a", true),
                ];
                let ended = h.snapshot();
                assert_eq!(ended.history, vec![a.id, b.id]);
                if case == "ended-pause" {
                    ok(&h, SessionCommand::Pause);
                    assert_eq!(h.snapshot().transport, PlaybackState::Ended);
                    assert!(!h.snapshot().desired_paused);
                } else {
                    let target = match case.as_str() {
                        "ended-add" | "ended-next" => {
                            let d = entry(&run, "b-44100.m4a", 4);
                            ok(&h, SessionCommand::ReplaceQueue {
                                expected_revision: ended.queue_revision,
                                entries: vec![a.clone(), b.clone(), c.clone(), d.clone()],
                            });
                            // A completed-generation EOF must not implicitly
                            // start an addition, even on subsequent owner turns.
                            for _ in 0..8 {
                                assert_eq!(ns(&n).state, PlaybackState::Ended);
                                assert_eq!(h.snapshot().native_generation, ended.native_generation);
                            }
                            segments.push(("b-44100.m4a", false));
                            d.id
                        }
                        "ended-play-now" => {
                            segments.push(("a-48000.m4a", false));
                            a.id
                        }
                        _ => {
                            segments.push(("a-44100.m4a", false));
                            c.id
                        }
                    };
                    ok(&h, if case == "ended-play-now" {
                        SessionCommand::PlayOccurrence {
                            expected_revision: h.snapshot().queue_revision,
                            occurrence: target,
                        }
                    } else {
                        SessionCommand::Resume
                    });
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, target);
                    assert!(h.snapshot().native_generation > ended.native_generation);
                    native_until(&n, |s| s.execution == ExecutionState::Running);
                    if case == "ended-history" {
                        assert_eq!(h.snapshot().history, vec![a.id, b.id]);
                        for (target, name) in [(b.id, "b-44100.m4a"), (a.id, "a-48000.m4a")] {
                            ok(&h, SessionCommand::Previous);
                            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, target);
                            segments.push((name, false));
                        }
                        assert_eq!(submit(&h, SessionCommand::Previous), CommandOutcome::Rejected(CommandRejection::Queue(QueueError::NoPrevious)));
                        assert!(h.snapshot().history.is_empty());
                    }
                    ok(&h, SessionCommand::Pause);
                    ok(&h, SessionCommand::Resume);
                    ok(&h, SessionCommand::Stop);
                }
            }
            "missing-source" => {
                ok(&h, SessionCommand::Pause);
                let missing = QueueEntry::new(
                    QueueEntryId::new([8; 16]).unwrap(),
                    b.canonical,
                    b.selected,
                    b.representation,
                    run.fixtures.join("missing.m4a"),
                )
                .unwrap();
                ok(
                    &h,
                    SessionCommand::ReplaceQueue {
                        expected_revision: 1,
                        entries: vec![a.clone(), missing],
                    },
                );
                assert!(matches!(
                    submit(&h, SessionCommand::Next),
                    CommandOutcome::Rejected(CommandRejection::Native(_))
                ));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                assert!(h.snapshot().pending.is_none());
            }
            "pause-failure" | "resume-failure" => {
                if case == "pause-failure" {
                    hooks.fail_pause.store(true, Ordering::Release);
                } else {
                    ok(&h, SessionCommand::Pause);
                    hooks.fail_resume.store(true, Ordering::Release);
                }
                let receipt = h
                    .submit(if case == "pause-failure" {
                        SessionCommand::Pause
                    } else {
                        SessionCommand::Resume
                    })
                    .unwrap();
                let outcome = done(&receipt);
                assert!(matches!(
                    outcome,
                    CommandOutcome::Rejected(CommandRejection::Native(
                        RuntimeError::NativePauseFailed(_) | RuntimeError::NativeResumeFailed(_)
                    ))
                ));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                assert!(!h.snapshot().desired_paused);
                receipts.push(receipt.status());
            }
            "counter-terminal" => {
                {
                    let mut hub = h.shared.hub.lock().unwrap();
                    hub.sequence = u64::MAX;
                }
                let receipt = h.request_shutdown();
                assert_eq!(done(&receipt), CommandOutcome::Completed);
                assert_eq!(receipt.status().accepted_sequence, None);
                assert!(matches!(
                    sub.poll(64),
                    Err(EventReadError::ResyncRequired(_))
                ));
                assert!(matches!(
                    h.submit(SessionCommand::Next),
                    Err(SubmitError::Closed)
                ));
                receipts.push(receipt.status());
            }
            "shutdown-command" => {
                let receipt = h.submit(SessionCommand::Shutdown).unwrap();
                assert_eq!(done(&receipt), CommandOutcome::Completed);
                receipts.push(receipt.status());
            }
            "ordinary" => {
                ok(&h, SessionCommand::Pause);
                assert!(h.snapshot().desired_paused);
                ok(&h, SessionCommand::Resume);
                ok(&h, SessionCommand::Next);
                segments.push(("b-44100.m4a", false));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, b);
                ok(&h, SessionCommand::Stop);
                until(|| h.snapshot().accepted.is_none());
                assert!(matches!(
                    submit(&h, SessionCommand::Pause),
                    CommandOutcome::Rejected(CommandRejection::Native(_))
                ));
                assert!(!h.snapshot().desired_paused);
                assert_eq!(run.nonce.load(Ordering::Acquire), 0);
            }
            "natural" => {
                native_until(&n, |s| {
                    s.state == PlaybackState::Ended
                        && s.worker_done
                        && h.snapshot()
                            .accepted
                            .as_ref()
                            .is_some_and(|x| x.entry.id == c.id)
                });
                segments = vec![
                    ("a-48000.m4a", true),
                    ("b-44100.m4a", true),
                    ("a-44100.m4a", true),
                ];
                assert_eq!(h.snapshot().logical_exits, 3);
            }
            "duplicates-remove-reorder" => {
                ok(&h, SessionCommand::Pause);
                let duplicate = entry(&run, "a-48000.m4a", 4);
                ok(
                    &h,
                    SessionCommand::ReplaceQueue {
                        expected_revision: 1,
                        entries: vec![a.clone(), duplicate.clone(), b.clone()],
                    },
                );
                ok(
                    &h,
                    SessionCommand::RemoveOccurrence {
                        expected_revision: 2,
                        occurrence: a.id,
                    },
                );
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                assert!(h.snapshot().accepted.as_ref().unwrap().detached);
                assert_eq!(h.snapshot().next_occurrence, Some(duplicate.id));
                ok(
                    &h,
                    SessionCommand::Reorder {
                        expected_revision: 3,
                        order: vec![b.id, duplicate.id],
                    },
                );
                assert_eq!(h.snapshot().next_occurrence, Some(duplicate.id));
                ok(&h, SessionCommand::Next);
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, duplicate);
                segments.push(("a-48000.m4a", false));
            }
            "pending-remove" | "pending-reorder" | "rapid" => {
                ok(&h, SessionCommand::Pause);
                hooks
                    .hold_application_activation
                    .store(true, Ordering::Release);
                let first = h.submit(SessionCommand::Next).unwrap();
                until(|| {
                    h.snapshot()
                        .pending
                        .as_ref()
                        .is_some_and(|p| p.entry.id == b.id)
                });
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                assert!(first.status().outcome.is_none());
                if case == "pending-remove" {
                    ok(
                        &h,
                        SessionCommand::RemoveOccurrence {
                            expected_revision: 1,
                            occurrence: b.id,
                        },
                    );
                    assert!(matches!(done(&first), CommandOutcome::Superseded { .. }));
                } else if case == "pending-reorder" {
                    ok(
                        &h,
                        SessionCommand::Reorder {
                            expected_revision: 1,
                            order: vec![c.id, b.id, a.id],
                        },
                    );
                    hooks
                        .hold_application_activation
                        .store(false, Ordering::Release);
                    assert_eq!(done(&first), CommandOutcome::Completed);
                    segments.push(("b-44100.m4a", false));
                } else {
                    let last = h.submit(SessionCommand::Next).unwrap();
                    until(|| {
                        h.snapshot()
                            .pending
                            .as_ref()
                            .is_some_and(|p| p.entry.id == c.id)
                    });
                    assert!(matches!(done(&first), CommandOutcome::Superseded { .. }));
                    hooks
                        .hold_application_activation
                        .store(false, Ordering::Release);
                    assert_eq!(done(&last), CommandOutcome::Completed);
                    segments.push(("a-44100.m4a", false));
                    receipts.push(last.status());
                }
                receipts.push(first.status());
                hooks
                    .hold_application_activation
                    .store(false, Ordering::Release);
            }
            "prepared" | "commit-next" | "commit-mutation" | "lost-commit" | "tiny-terminal" => {
                run.hold_promotion.store(true, Ordering::Release);
                if case == "tiny-terminal" {
                    run.hold_owner_state.store(2, Ordering::Release);
                }
                private(&h, Message::PrepareSuccessor { commit: true });
                if case == "tiny-terminal" {
                    native_until(&n, |s| {
                        s.prepared.state == PreparedState::Preparing
                            && s.prepared.queued_frames == 240
                            && s.prepared_local.is_none()
                    });
                    run.hold_owner_state.store(0, Ordering::Release);
                    n.0.wake.notify();
                }
                if case == "lost-commit" {
                    private(&h, Message::LoseTerminalEvidence);
                }
                until(|| run.accepted_before_promotion.load(Ordering::Acquire));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                segments[0].1 = true;
                segments.push((
                    if case == "tiny-terminal" {
                        "tiny-44100.m4a"
                    } else {
                        "b-44100.m4a"
                    },
                    case == "tiny-terminal",
                ));
                switches = 1;
                let pending = if case == "commit-next" {
                    Some(h.submit(SessionCommand::Next).unwrap())
                } else if case == "commit-mutation" {
                    Some(
                        h.submit(SessionCommand::RemoveOccurrence {
                            expected_revision: 1,
                            occurrence: a.id,
                        })
                        .unwrap(),
                    )
                } else {
                    None
                };
                run.hold_promotion.store(false, Ordering::Release);
                if let Some(receipt) = pending {
                    assert_eq!(done(&receipt), CommandOutcome::Completed);
                    receipts.push(receipt.status());
                    if case == "commit-next" {
                        assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, c);
                        segments.push(("a-44100.m4a", false));
                    } else {
                        assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, b);
                    }
                } else if case == "tiny-terminal" {
                    until(|| {
                        h.snapshot()
                            .accepted
                            .as_ref()
                            .is_some_and(|x| x.entry.id == c.id)
                    });
                    segments.push(("a-44100.m4a", false));
                    assert_eq!(h.snapshot().logical_exits, 2);
                } else if case == "lost-commit" {
                    native_until(&n, |s| s.generation != playing.generation);
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                } else {
                    until(|| {
                        h.snapshot()
                            .accepted
                            .as_ref()
                            .is_some_and(|x| x.entry.id == b.id)
                    });
                }
                if case != "lost-commit" {
                    ok(&h, SessionCommand::Pause);
                    let snapshot = h.snapshot();
                    for _ in 0..100 {
                        ns(&n);
                    }
                    assert_eq!(h.snapshot().logical_exits, snapshot.logical_exits);
                    assert_eq!(
                        h.snapshot().accepted.as_ref().unwrap().entry,
                        snapshot.accepted.unwrap().entry
                    );
                }
            }
            "revoke-next" | "revoke-mutation" | "lost-revoke" => {
                ok(&h, SessionCommand::Pause);
                stage(&h, &n, &run, "native-armed");
                if case == "lost-revoke" {
                    private(&h, Message::LoseTerminalEvidence);
                }
                let receipt = h
                    .submit(if case == "revoke-mutation" {
                        SessionCommand::RemoveOccurrence {
                            expected_revision: 1,
                            occurrence: b.id,
                        }
                    } else {
                        SessionCommand::Next
                    })
                    .unwrap();
                if case == "lost-revoke" {
                    until(|| receipt.status().accepted_sequence.is_some());
                    native_until(&n, |s| {
                        s.prepared
                            .successor
                            .is_some_and(|f| f.state == SuccessorState::Revoked)
                    });
                    assert!(receipt.status().outcome.is_none());
                    let shut = h.request_shutdown();
                    assert!(matches!(done(&receipt), CommandOutcome::Unknown(_)));
                    assert_eq!(done(&shut), CommandOutcome::Completed);
                } else {
                    assert_eq!(done(&receipt), CommandOutcome::Completed);
                    if case == "revoke-next" {
                        segments.push(("b-44100.m4a", false));
                        assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, b);
                    } else {
                        assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, a);
                    }
                    assert_eq!(ns(&n).prepared.counters.committed, 0);
                }
                receipts.push(receipt.status());
            }
            "full-ingress" => {
                ok(&h, SessionCommand::Pause);
                hooks.block();
                let wake = n.try_command(RuntimeCommand::Snapshot).unwrap();
                hooks.entered();
                let full: Vec<_> = (0..INGRESS_CAPACITY)
                    .map(|_| h.submit(SessionCommand::Next).unwrap())
                    .collect();
                assert!(matches!(
                    h.submit(SessionCommand::Stop),
                    Err(SubmitError::Full)
                ));
                assert!(full.iter().all(|r| r.status().accepted_sequence.is_none()));
                let shut = h.request_shutdown();
                hooks.release();
                let _ = wake.wait_timeout(WAIT);
                assert_eq!(done(&shut), CommandOutcome::Completed);
                for r in full {
                    assert!(done(&r) != CommandOutcome::Completed);
                    receipts.push(r.status());
                }
            }
            "subscriber" => {
                ok(&h, SessionCommand::Pause);
                let mut slow = h.subscribe_from(0);
                for _ in 0..40 {
                    ok(
                        &h,
                        SessionCommand::Reorder {
                            expected_revision: h.snapshot().queue_revision,
                            order: vec![a.id, b.id, c.id],
                        },
                    );
                }
                assert!(matches!(
                    slow.poll(64),
                    Err(EventReadError::ResyncRequired(_))
                ));
                slow.resync();
                drop(slow);
                let mut attached = h.subscribe();
                ok(&h, SessionCommand::Resume);
                let batch = attached.poll(64).unwrap();
                assert!(!batch.events.is_empty());
                assert_eq!(attached.poll(64).unwrap().through, batch.through);
                let reentrant = h.submit(SessionCommand::Pause).unwrap();
                attached.ack(batch.through).unwrap();
                assert_eq!(done(&reentrant), CommandOutcome::Completed);
            }
            "stop-opening" | "shutdown-opening" => {
                ok(&h, SessionCommand::Pause);
                hooks
                    .hold_application_activation
                    .store(true, Ordering::Release);
                let open = h.submit(SessionCommand::Next).unwrap();
                until(|| h.snapshot().pending.is_some());
                let terminal = if case == "stop-opening" {
                    h.submit(SessionCommand::Stop).unwrap()
                } else {
                    h.request_shutdown()
                };
                assert_eq!(done(&terminal), CommandOutcome::Completed);
                hooks
                    .hold_application_activation
                    .store(false, Ordering::Release);
                assert!(matches!(
                    done(&open),
                    CommandOutcome::Superseded { .. }
                        | CommandOutcome::Unknown(_)
                        | CommandOutcome::Rejected(_)
                ));
                receipts.push(open.status());
                receipts.push(terminal.status());
            }
            _ => panic!("unknown case {case}"),
        }
    }
    if case != "subscriber" && case != "counter-terminal" {
        let batch = sub.poll(64).expect("test event collector overflow");
        events.extend(batch.events);
        sub.ack(batch.through).unwrap();
    } else {
        sub.resync();
    }
    run.release();
    hooks.release();
    fs::write(run.out.join("shutdown.started"), "join").unwrap();
    let start = Instant::now();
    let final_session = host.shutdown().unwrap();
    let shutdown_ms = start.elapsed().as_millis();
    fs::write(run.out.join("shutdown.finished"), "joined").unwrap();
    assert_eq!(final_session.retirement, Retirement::Quiescent);
    assert!(h.shared.hub.lock().unwrap().live.is_empty());
    assert!(SessionHost::new().is_err());
    if case.starts_with("lost-") {
        assert_eq!(
            final_session.unknown,
            Some(UnknownReason::LostNativeEvidence)
        );
    }
    if let Ok(batch) = sub.poll(64) {
        events.extend(batch.events);
    }
    {
        let hub = h.shared.hub.lock().unwrap();
        assert!(!hub.audit_overflow);
        events = hub.audit.clone();
    }
    for (i, event) in events.iter().enumerate() {
        assert_eq!(event.sequence, i as u64 + 1);
        if let EventKind::CommandAccepted(id) = event.kind {
            assert_eq!(
                events
                    .iter()
                    .filter(
                        |e| matches!(e.kind,EventKind::CommandResolved{command,..} if command==id)
                    )
                    .count(),
                1,
                "every accepted command resolved exactly once"
            );
        }
    }
    let activations: Vec<_> = events
        .iter()
        .filter_map(|e| {
            if let EventKind::NativeActivated {
                occurrence,
                generation,
                ..
            } = e.kind
            {
                Some((occurrence, generation))
            } else {
                None
            }
        })
        .collect();
    let adoptions: Vec<_> = events
        .iter()
        .filter_map(|e| {
            if let EventKind::OccurrenceAdopted {
                occurrence,
                generation,
            } = e.kind
            {
                Some((occurrence, generation))
            } else {
                None
            }
        })
        .collect();
    assert_eq!(activations, adoptions);
    for (i, event) in events.iter().enumerate() {
        if let EventKind::OccurrenceAdopted {
            occurrence,
            generation,
        } = event.kind
        {
            assert!(
                matches!(events[i-1].kind,EventKind::NativeActivated{occurrence:o,generation:g,..} if o==occurrence&&g==generation)
            );
        }
    }
    let expected = match case.as_str() {
        "nui-undo-playing" => vec![a.id,b.id,c.id],
        "nui-origin-gapless" => vec![a.id, QueueEntryId::new([4; 16]).unwrap(), b.id, c.id],
        "nui-origin-playnow" => vec![a.id, b.id],
        "nui-undo-eof" | "nui-undo-playnow" => vec![a.id, b.id],
        "nui-undo-next" => vec![a.id, c.id],
        "nui-undo-commit" => vec![a.id, c.id],
        "nui-undo-bound" => vec![a.id, QueueEntryId::new([4; 16]).unwrap()],
        "nui-undo-previous" => vec![a.id, b.id, a.id],
        "nui-undo-replay" => vec![a.id, b.id, c.id, c.id],
        "ended-pause" => vec![a.id, b.id, c.id],
        "ended-replay" => vec![a.id, b.id, c.id, c.id],
        "ended-history" => vec![a.id, b.id, c.id, c.id, b.id, a.id],
        "ended-add" | "ended-next" => vec![a.id, b.id, c.id, QueueEntryId::new([4; 16]).unwrap()],
        "ended-play-now" => vec![a.id, b.id, c.id, a.id],
        "natural" | "commit-next" | "tiny-terminal" => vec![a.id, b.id, c.id],
        "ordinary" | "pending-reorder" | "prepared" | "commit-mutation" | "revoke-next" => {
            vec![a.id, b.id]
        }
        "rapid" => vec![a.id, c.id],
        "duplicates-remove-reorder" => vec![a.id, QueueEntryId::new([4; 16]).unwrap()],
        _ => vec![a.id],
    };
    assert_eq!(
        adoptions.iter().map(|a| a.0).collect::<Vec<_>>(),
        expected,
        "confirmed product sequence"
    );
    fs::write(
        run.out.join("session-result.txt"),
        format!("case={case}\n{final_session:#?}\nreceipts={receipts:#?}\n"),
    )
    .unwrap();
    save(&run, &host.final_native(), &events, &segments, switches);
    drop(n);
    drop(h);
    drop(sub);
    drop(host);
    drop(_release);
    drop(hooks);
    let after_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let after_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{before_fds},\"after_fds\":{after_fds},\"before_tasks\":{before_tasks},\"after_tasks\":{after_tasks},\"shutdown_ms\":{shutdown_ms}}}\n")).unwrap();
    assert_eq!(before_fds, after_fds);
    assert_eq!(before_tasks, after_tasks);
    assert!(shutdown_ms < 15000);
}
