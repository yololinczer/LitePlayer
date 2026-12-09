//! RCG-03 ordinary path. Reuses trace plumbing; never requests a Prepared permit.
use super::*;
use crate::{application::*, *};
use liteplayer_core::{MediaPosition, PlaybackState};
use std::{io::Write, thread};
const WAIT: Duration = Duration::from_secs(15);
const HASHES: &str =
    include_str!("../../../../tests/qualification/fixtures/local-codecs/manifest.tsv");
fn until(mut predicate: impl FnMut() -> bool) {
    let start = Instant::now();
    while !predicate() {
        assert!(start.elapsed() < WAIT, "codec watchdog");
        thread::sleep(Duration::from_millis(1));
    }
}
fn done(r: &CommandReceipt) -> CommandOutcome {
    r.wait_timeout(WAIT).outcome.expect("command watchdog")
}
fn ok(h: &SessionHandle, c: SessionCommand) {
    assert_eq!(done(&h.submit(c).unwrap()), CommandOutcome::Completed);
}
fn ns(n: &PlaybackHandle) -> Snapshot {
    n.try_command(RuntimeCommand::Snapshot)
        .unwrap()
        .wait_timeout(WAIT)
        .unwrap()
        .unwrap()
}
fn ended(h: &SessionHandle, n: &PlaybackHandle, id: QueueEntryId) {
    until(|| {
        let s = ns(n);
        assert!(s.failure.is_none(), "{s:#?}");
        // Native Snapshot replies before ApplicationOwner publishes its next
        // reconciliation. Observe both authorities before asserting queue EOF.
        let session = h.snapshot();
        s.state == PlaybackState::Ended
            && s.worker_done
            && session.transport == PlaybackState::Ended
            && session.native_generation == s.generation.map(|g| g.get())
            && session.accepted.as_ref().is_some_and(|a| a.entry.id == id)
    });
}
fn path(run: &QualificationRun, name: &str) -> PathBuf {
    assert!(!name.contains('/') && !name.contains(".."));
    let p = run.fixtures.join(name);
    let expected = HASHES
        .lines()
        .find_map(|l| {
            l.split_once('\t')
                .filter(|(n, _)| *n == name)
                .map(|(_, h)| h)
        })
        .expect("pinned fixture");
    assert_eq!(digest::file(&p).unwrap(), expected);
    p
}
fn entry(run: &QualificationRun, name: &str, i: usize) -> QueueEntry {
    let p = path(run, name);
    let hash = digest::file(&p).unwrap();
    let mut b = [0; 32];
    for (i, v) in b.iter_mut().enumerate() {
        *v = u8::from_str_radix(&hash[i * 2..i * 2 + 2], 16).unwrap();
    }
    let mut canonical = [0; 16];
    canonical.copy_from_slice(&b[..16]);
    let mut id = [9; 16];
    id[..8].copy_from_slice(&(i as u64 + 1).to_le_bytes());
    QueueEntry::new(
        QueueEntryId::new(id).unwrap(),
        CanonicalId::new(canonical).unwrap(),
        SelectedSourceId::new(b).unwrap(),
        RepresentationId::new(b).unwrap(),
        p,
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
#[derive(Debug)]
struct Segment {
    reference: String,
    full: bool,
}
fn segment(file: &str, full: bool) -> Segment {
    Segment {
        reference: format!("{file}.reference.f32le"),
        full,
    }
}
fn checkpoint(run: &QualificationRun, n: &PlaybackHandle, label: &str) {
    let s = ns(n);
    assert!(s.local_io_workers <= 2 && s.ring_frames <= RING_FRAMES);
    let mut f = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(run.out.join("checkpoints.txt"))
        .unwrap();
    writeln!(
        f,
        "{label}\nfds={} threads={} decoder_contexts={:?} source_counters={:?}\n{s:#?}",
        fs::read_dir("/proc/self/fd").unwrap().count(),
        fs::read_dir("/proc/self/task").unwrap().count(),
        liteplayer_ffmpeg::decoder_context_counters(),
        liteplayer_ffmpeg::source_counters()
    )
    .unwrap();
    fs::write(
        run.out.join(format!("{label}-status.txt")),
        fs::read_to_string("/proc/self/status").unwrap(),
    )
    .unwrap();
    fs::write(
        run.out.join(format!("{label}-smaps.txt")),
        fs::read_to_string("/proc/self/smaps_rollup").unwrap(),
    )
    .unwrap();
}
fn save(
    run: &QualificationRun,
    segments: &[Segment],
    final_native: &Snapshot,
    events: &[SessionEvent],
) {
    let trace = run
        .trace
        .lock()
        .unwrap()
        .take()
        .expect("actual native trace");
    let mut f = fs::File::create(run.out.join("accepted.f32le")).unwrap();
    for s in &trace.samples[..trace.sample_count] {
        f.write_all(&s.to_le_bytes()).unwrap();
    }
    drop(f);
    fs::write(
        run.out.join("application-events.txt"),
        format!("{events:#?}"),
    )
    .unwrap();
    fs::write(
        run.out.join("native-final.txt"),
        format!("{final_native:#?}\nsegments={segments:#?}"),
    )
    .unwrap();
    assert!(!trace.overflow);
    assert_eq!(trace.rejected_buffers, 0);
    let mut expected = Vec::new();
    let mut segment = 0;
    let mut epoch = 0;
    let mut offset = 0;
    let refs: Vec<_> = segments
        .iter()
        .map(|s| fs::read(path(run, &s.reference)).unwrap())
        .collect();
    let mut spans = fs::File::create(run.out.join("accepted-spans.tsv")).unwrap();
    writeln!(spans, "epoch\tfirst_frame\tframes\tmedia\tsilence\tplan").unwrap();
    for s in &trace.spans[..trace.span_count] {
        writeln!(
            spans,
            "{}\t{}\t{}\t{}\t{}\t{}",
            s.epoch, s.first_frame, s.frames, s.media, s.silence, s.plan
        )
        .unwrap();
        assert_eq!(s.plan, 0, "ordinary path must never hand off Prepared");
        assert_eq!(s.silence, 0);
        if epoch != 0 && epoch != s.epoch {
            if segments[segment].full {
                assert_eq!(offset, refs[segment].len());
            }
            segment += 1;
            offset = 0;
        }
        epoch = s.epoch;
        assert!(segment < refs.len(), "unexpected accepted epoch");
        let end = offset + s.media * 8;
        assert!(end <= refs[segment].len(), "too many accepted samples");
        expected.extend_from_slice(&refs[segment][offset..end]);
        offset = end;
    }
    if !segments.is_empty() {
        assert_eq!(segment + 1, segments.len());
        if segments[segment].full {
            assert_eq!(offset, refs[segment].len(), "EOF sample count");
        }
    }
    fs::write(run.out.join("reference.f32le"), &expected).unwrap();
    let actual = fs::read(run.out.join("accepted.f32le")).unwrap();
    let different = actual
        .chunks_exact(8)
        .zip(expected.chunks_exact(8))
        .filter(|(a, b)| a != b)
        .count()
        + actual.len().abs_diff(expected.len()) / 8;
    fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"expected_frames\":{},\"different_frames\":{different},\"native_acceptance\":{},\"overflow\":false,\"acoustic\":\"NOT_MEASURED\"}}\n",actual.len()/8,expected.len()/8,!actual.is_empty())).unwrap();
    assert_eq!(different, 0, "independent CLI PCM exact bits");
    assert_eq!(final_native.diagnostic.owners, [0; 7]);
    assert_eq!(final_native.local_io_workers, 0);
    assert!(final_native.worker_done);
    let contexts = liteplayer_ffmpeg::decoder_context_counters();
    assert_eq!(contexts[0], contexts[1]);
    let sources = liteplayer_ffmpeg::source_counters();
    assert_eq!(sources[0], sources[1]);
    assert_eq!(sources[2], sources[3]);
    assert_eq!(sources[10], sources[11]);
    for (i, e) in events.iter().enumerate() {
        assert_eq!(e.sequence, i as u64 + 1);
        if let EventKind::OccurrenceAdopted {
            occurrence,
            generation,
        } = e.kind
        {
            assert!(
                matches!(events[i-1].kind,EventKind::NativeActivated{occurrence:o,generation:g,..} if o==occurrence&&g==generation)
            );
        }
        if let EventKind::CommandAccepted(id) = e.kind {
            assert_eq!(
                events
                    .iter()
                    .filter(
                        |e| matches!(e.kind,EventKind::CommandResolved{command,..} if command==id)
                    )
                    .count(),
                1
            );
        }
    }
    assert_eq!(
        run.nonce.load(Ordering::Acquire),
        0,
        "no Prepared authority used"
    );
}
#[test]
#[ignore = "RCG-03 isolated owned daemon, external watchdog"]
fn native_local_codecs() {
    let scenario = std::env::var("RCG03_SCENARIO").unwrap();
    let files: Vec<_> = std::env::var("RCG03_FILES")
        .unwrap()
        .split(',')
        .map(str::to_owned)
        .collect();
    let run = QualificationRun::load().unwrap();
    let fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let hooks = crate::tests::application_hooks(run.clone());
    let release = Release(run.clone(), hooks.clone());
    let mut host = SessionHost::new().unwrap();
    let h = host.handle();
    let n = host.native_handle();
    let entries: Vec<_> = files
        .iter()
        .enumerate()
        .map(|(i, f)| entry(&run, f, i))
        .collect();
    ok(
        &h,
        SessionCommand::ReplaceQueue {
            expected_revision: 0,
            entries: entries.clone(),
        },
    );
    if scenario.ends_with("-opening") {
        hooks
            .hold_application_activation
            .store(true, Ordering::Release);
        hooks.hold_ready.store(true, Ordering::Release);
    }
    if scenario == "missing" {
        fs::remove_file(run.fixtures.join(&files[0])).unwrap();
    }
    if scenario == "permission" {
        fs::set_permissions(run.fixtures.join(&files[0]), fs::Permissions::from_mode(0)).unwrap();
    }
    let start = Instant::now();
    let open = h
        .submit(SessionCommand::PlayOccurrence {
            expected_revision: 1,
            occurrence: entries[0].id,
        })
        .unwrap();
    until(|| open.status().accepted_sequence.is_some() || open.status().outcome.is_some());
    fs::write(
        run.out.join("command-acceptance-ns.txt"),
        start.elapsed().as_nanos().to_string(),
    )
    .unwrap();
    let mut segments = vec![];
    let mut outcomes = String::new();
    if scenario == "shutdown-opening" || scenario == "stop-opening" {
        // An immediately submitted terminal command must prevent fabricated adoption.
        let terminal = if scenario == "shutdown-opening" {
            h.request_shutdown()
        } else {
            h.submit(SessionCommand::Stop).unwrap()
        };
        assert_eq!(done(&terminal), CommandOutcome::Completed);
        let outcome = done(&open);
        outcomes.push_str(&format!("open={outcome:?}\n"));
        assert!(outcome != CommandOutcome::Completed);
    } else if matches!(scenario.as_str(), "error" | "missing" | "permission") {
        let result = done(&open);
        let truncated = files[0].starts_with("truncated");
        if truncated && result == CommandOutcome::Completed {
            until(|| ns(&n).failure.is_some());
            assert!(matches!(ns(&n).failure, Some(RuntimeError::LocalSource(_))));
            assert_ne!(ns(&n).state, PlaybackState::Ended);
        } else {
            assert!(
                matches!(
                    result,
                    CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::LocalSource(
                        _
                    )))
                ),
                "{result:?}"
            );
            assert!(h.snapshot().accepted.is_none());
        }
        if ns(&n).output.accepted_media_frames > 0 {
            segments.push(segment(
                if files[0].ends_with("mp3") {
                    "vbr-48000-stereo.mp3"
                } else {
                    "24-48000-stereo.flac"
                },
                false,
            ));
        }
        outcomes.push_str(&format!("open={result:?}\nfailure={:#?}\n", ns(&n)));
        ok(
            &h,
            SessionCommand::PlayOccurrence {
                expected_revision: 1,
                occurrence: entries[1].id,
            },
        );
        segments.push(segment(&files[1], true));
        ended(&h, &n, entries[1].id);
    } else {
        assert_eq!(done(&open), CommandOutcome::Completed);
        fs::write(
            run.out.join("open-ns.txt"),
            start.elapsed().as_nanos().to_string(),
        )
        .unwrap();
        checkpoint(&run, &n, "opened");
        segments.push(segment(&files[0], true));
        match scenario.as_str() {
            "eof" | "natural" => {
                ended(&h, &n, entries.last().unwrap().id);
                for f in &files[1..] {
                    segments.push(segment(f, true));
                }
                assert_eq!(h.snapshot().logical_exits, entries.len() as u64);
            }
            "pause" => {
                ok(&h, SessionCommand::Pause);
                let before = ns(&n).output.accepted_media_frames;
                thread::sleep(Duration::from_millis(15));
                assert_eq!(ns(&n).output.accepted_media_frames, before);
                ok(&h, SessionCommand::Resume);
                ended(&h, &n, entries[0].id);
            }
            "seek" | "rapid-seek" | "seek-active" => {
                let paused = scenario != "seek-active";
                if paused {
                    ok(&h, SessionCommand::Pause);
                }
                segments[0].full = false;
                let target = std::env::var("RCG03_SEEK_MS")
                    .unwrap()
                    .parse::<u64>()
                    .unwrap();
                if scenario == "rapid-seek" {
                    let receipts: Vec<_> = [120, 0, 340, target]
                        .iter()
                        .map(|ms| h.seek(MediaPosition::from_millis(*ms)).unwrap())
                        .collect();
                    for r in &receipts[..receipts.len() - 1] {
                        outcomes.push_str(&format!("seek={:?}\n", done(r)));
                    }
                    assert_eq!(done(receipts.last().unwrap()), CommandOutcome::Completed);
                } else {
                    let receipt = h.seek(MediaPosition::from_millis(target)).unwrap();
                    let started = Instant::now();
                    while receipt.status().outcome.is_none()
                        && started.elapsed() < Duration::from_secs(5)
                    {
                        thread::sleep(Duration::from_millis(5));
                    }
                    if receipt.status().outcome.is_none() {
                        fs::write(
                            run.out.join("seek-timeout.txt"),
                            format!("{:#?}\n{:#?}", ns(&n), h.snapshot()),
                        )
                        .unwrap();
                        panic!("Seek receipt required an unrelated Snapshot wake");
                    }
                    assert_eq!(done(&receipt), CommandOutcome::Completed);
                }
                let s = ns(&n);
                assert_eq!(
                    s.execution,
                    if paused {
                        ExecutionState::Paused
                    } else {
                        ExecutionState::Running
                    }
                );
                assert!(s.seek.unwrap().actual.is_some());
                outcomes.push_str(&format!("seek_native={s:#?}\n"));
                segments.push(Segment {
                    reference: format!("{}.seek-{target}.f32le", files[0]),
                    full: true,
                });
                if paused {
                    ok(&h, SessionCommand::Resume);
                }
                ended(&h, &n, entries[0].id);
            }
            "next" | "stress-transitions" => {
                segments[0].full = false;
                for (i, e) in entries.iter().enumerate().skip(1) {
                    ok(&h, SessionCommand::Next);
                    segments.push(segment(&files[i], false));
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, e.id);
                    if i % 10 == 0 {
                        checkpoint(&run, &n, &format!("transition-{i:03}"));
                    }
                }
                ok(&h, SessionCommand::Stop);
            }
            "next-error" => {
                let accepted = h.snapshot().accepted.unwrap();
                segments[0].full = false;
                let receipt = h.submit(SessionCommand::Next).unwrap();
                assert!(matches!(
                    done(&receipt),
                    CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::LocalSource(
                        _
                    )))
                ));
                assert_eq!(
                    h.snapshot().accepted.as_ref().unwrap().entry,
                    accepted.entry
                );
                assert!(ns(&n).failure.is_some());
                ok(
                    &h,
                    SessionCommand::PlayOccurrence {
                        expected_revision: 1,
                        occurrence: entries[2].id,
                    },
                );
                segments.push(segment(&files[2], true));
                ended(&h, &n, entries[2].id);
            }
            "stress-operations" => {
                segments[0].full = false;
                let mut current = 0;
                let mut seed = 0x52434703_u64;
                for i in 0..100 {
                    seed ^= seed << 13;
                    seed ^= seed >> 7;
                    seed ^= seed << 17;
                    match seed % 3 {
                        0 => {
                            ok(&h, SessionCommand::Pause);
                            let target = [0, 120, 120][(seed as usize / 3) % 3];
                            assert_eq!(
                                done(&h.seek(MediaPosition::from_millis(target)).unwrap()),
                                CommandOutcome::Completed
                            );
                            ok(&h, SessionCommand::Resume);
                            until(|| ns(&n).output.accepted_media_frames > 0);
                            segments.push(Segment {
                                reference: format!("{}.seek-{target}.f32le", files[current]),
                                full: false,
                            });
                        }
                        1 => {
                            ok(&h, SessionCommand::Stop);
                            current = (current + 1) % entries.len();
                            ok(
                                &h,
                                SessionCommand::PlayOccurrence {
                                    expected_revision: 1,
                                    occurrence: entries[current].id,
                                },
                            );
                            segments.push(segment(&files[current], false));
                        }
                        _ => {
                            if current + 1 < entries.len() {
                                ok(&h, SessionCommand::Next);
                                current += 1;
                            } else {
                                current = 0;
                                ok(
                                    &h,
                                    SessionCommand::PlayOccurrence {
                                        expected_revision: 1,
                                        occurrence: entries[0].id,
                                    },
                                );
                            }
                            segments.push(segment(&files[current], false));
                        }
                    }
                    outcomes.push_str(&format!("operation={i} seed={seed} choice={}\n", seed % 3));
                    if i % 10 == 9 {
                        checkpoint(&run, &n, &format!("operation-{i:03}"));
                    }
                }
                ok(&h, SessionCommand::Stop);
            }
            "decode-error" | "source-change" | "seek-error" => {
                segments[0].full = false;
                let old = h.snapshot().accepted.unwrap();
                if scenario == "decode-error" {
                    let signals = hooks.signals.lock().unwrap().clone().unwrap();
                    signals.fail_decode_after.store(12000, Ordering::Release);
                } else if scenario == "source-change" {
                    ok(&h, SessionCommand::Pause);
                    fs::write(run.fixtures.join(&files[0]), b"changed").unwrap();
                    let _ = done(&h.seek(MediaPosition::from_millis(120)).unwrap());
                } else {
                    ok(&h, SessionCommand::Pause);
                    let signals = hooks.signals.lock().unwrap().clone().unwrap();
                    signals.seek.fail_stage.store(1, Ordering::Release);
                    assert!(matches!(
                        done(&h.seek(MediaPosition::from_millis(120)).unwrap()),
                        CommandOutcome::Rejected(_)
                    ));
                }
                until(|| ns(&n).failure.is_some());
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, old.entry);
                outcomes.push_str(&format!("failure={:#?}\n", ns(&n)));
                ok(
                    &h,
                    SessionCommand::PlayOccurrence {
                        expected_revision: 1,
                        occurrence: entries[1].id,
                    },
                );
                segments.push(segment(&files[1], true));
                ended(&h, &n, entries[1].id);
            }
            "reopen" => {
                ended(&h, &n, entries[0].id);
                checkpoint(&run, &n, "cold-ended");
                let warm_start = Instant::now();
                ok(
                    &h,
                    SessionCommand::PlayOccurrence {
                        expected_revision: 1,
                        occurrence: entries[0].id,
                    },
                );
                fs::write(
                    run.out.join("warm-open-ns.txt"),
                    warm_start.elapsed().as_nanos().to_string(),
                )
                .unwrap();
                checkpoint(&run, &n, "warm-opened");
                segments.push(segment(&files[0], true));
                ended(&h, &n, entries[0].id);
            }
            "stop" => {
                segments[0].full = false;
                ok(&h, SessionCommand::Stop);
            }
            _ => panic!("unknown scenario {scenario}"),
        }
    }
    if !scenario.ends_with("-opening") {
        checkpoint(&run, &n, "settled");
    }
    hooks
        .hold_application_activation
        .store(false, Ordering::Release);
    hooks.hold_ready.store(false, Ordering::Release);
    fs::write(run.out.join("outcomes.txt"), outcomes).unwrap();
    fs::write(run.out.join("shutdown.started"), "join").unwrap();
    let start = Instant::now();
    let final_session = host.shutdown().unwrap();
    let shutdown_ns = start.elapsed().as_nanos();
    fs::write(run.out.join("shutdown.finished"), "joined").unwrap();
    assert_eq!(final_session.retirement, Retirement::Quiescent);
    assert!(h.shared.hub.lock().unwrap().live.is_empty());
    let events = {
        let hub = h.shared.hub.lock().unwrap();
        assert!(!hub.audit_overflow);
        hub.audit.clone()
    };
    save(&run, &segments, &host.final_native(), &events);
    fs::write(
        run.out.join("session-final.txt"),
        format!("{final_session:#?}"),
    )
    .unwrap();
    drop(n);
    drop(h);
    drop(host);
    drop(release);
    drop(hooks);
    let after_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let after_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let contexts = liteplayer_ffmpeg::decoder_context_counters();
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{fds},\"after_fds\":{after_fds},\"before_tasks\":{tasks},\"after_tasks\":{after_tasks},\"shutdown_ns\":{shutdown_ns},\"decoder_allocations\":{},\"decoder_frees\":{}}}\n",contexts[0],contexts[1])).unwrap();
    assert_eq!(fds, after_fds);
    assert_eq!(tasks, after_tasks);
}
