//! RCG-04 ordinary remote path. Reuses trace plumbing; never requests a Prepared permit.
use super::*;
use crate::{application::*, *};
use liteplayer_core::{MediaPosition, PlaybackState};
use std::{io::Write, thread};
const WAIT: Duration = Duration::from_secs(15);
const HASHES: &str =
    include_str!("../../../../tests/qualification/fixtures/local-codecs/manifest.tsv");
pub(super) fn until(mut predicate: impl FnMut() -> bool) {
    let start = Instant::now();
    while !predicate() {
        assert!(start.elapsed() < WAIT, "codec watchdog");
        thread::sleep(Duration::from_millis(1));
    }
}
pub(super) fn done(r: &CommandReceipt) -> CommandOutcome {
    r.wait_timeout(WAIT).outcome.expect("command watchdog")
}
pub(super) fn ok(h: &SessionHandle, c: SessionCommand) {
    assert_eq!(done(&h.submit(c).unwrap()), CommandOutcome::Completed);
}
pub(super) fn ns(n: &PlaybackHandle) -> Snapshot {
    n.try_command(RuntimeCommand::Snapshot)
        .unwrap()
        .wait_timeout(WAIT)
        .unwrap()
        .unwrap()
}
pub(super) fn ended(h: &SessionHandle, n: &PlaybackHandle, id: QueueEntryId) {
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
pub(super) fn path(run: &QualificationRun, name: &str) -> PathBuf {
    assert!(!name.contains('/') && !name.contains(".."));
    let p = run.fixtures.join(name);
    let expected = [
        HASHES,
        FIXTURES,
        include_str!("../../../../tests/qualification/fixtures/remote-session/manifest.tsv"),
    ]
    .into_iter()
    .flat_map(str::lines)
    .find_map(|l| {
        l.split_once('\t')
            .filter(|(n, _)| *n == name)
            .map(|(_, h)| h.split('\t').next().unwrap())
    })
    .expect("pinned fixture");
    assert_eq!(digest::file(&p).unwrap(), expected);
    p
}
pub(super) fn entry(run: &QualificationRun, name: &str, i: usize) -> QueueEntry {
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
pub(super) struct Segment {
    pub(super) reference: String,
    pub(super) full: bool,
}
pub(super) fn segment(file: &str, full: bool) -> Segment {
    Segment {
        reference: format!("{file}.reference.f32le"),
        full,
    }
}
pub(super) fn checkpoint(run: &QualificationRun, n: &PlaybackHandle, label: &str) {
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
pub(super) fn save(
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
    super::latency::save_spans(&trace, &run.out);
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

pub(super) fn remote(
    run: &QualificationRun,
    base: &str,
    mode: &str,
    file: &str,
    i: usize,
) -> ResolvedRemoteSource {
    let kind = mode.split('@').next().unwrap();
    let e = entry(run, file, i);
    let e = QueueEntry::remote(e.id, e.canonical, e.selected, e.representation, 7).unwrap();
    let request = liteplayer_http::HttpSourceRequest::new(&format!("{base}/{mode}/{file}"))
        .unwrap()
        .with_headers(&[("Authorization".into(), "Bearer fixture-original".into())])
        .unwrap();
    let mut authorized =
        AuthorizedRemoteRequest::new(request, RemoteAccessPolicy::OwnedLoopback).unwrap();
    if !(matches!(kind, "redirect" | "redirect-change") && mode != "redirect@pinned")
        && !matches!(
            kind,
            "no-validator"
                | "weak"
                | "date-only"
                | "chunked"
                | "truncated-no-validator"
                | "weak-drop"
                | "date-drop"
        )
    {
        authorized = authorized
            .with_entity(RemoteEntityEvidence {
                strong_etag: format!("\"{}\"", digest::file(&path(run, file)).unwrap()),
                length: fs::metadata(path(run, file)).unwrap().len(),
            })
            .unwrap();
    }
    if matches!(
        kind,
        "expired" | "refresh" | "refresh-changed" | "refresh-stall"
    ) {
        let next = liteplayer_http::HttpSourceRequest::new(&format!("{base}/{mode}/{file}"))
            .unwrap()
            .with_headers(&[("Authorization".into(), "Bearer fixture-renewed".into())])
            .unwrap();
        authorized = authorized.with_refresh(next).unwrap();
    }
    ResolvedRemoteSource::new(e, authorized).unwrap()
}
#[test]
#[ignore = "RCG-04 owned HTTP and PipeWire, real accepted PCM, external watchdog"]
fn native_remote_session() {
    let scenario = std::env::var("RCG04_SCENARIO").unwrap();
    let base = std::env::var("RCG04_BASE").unwrap();
    let files: Vec<_> = std::env::var("RCG04_FILES")
        .unwrap()
        .split(',')
        .map(str::to_owned)
        .collect();
    let modes: Vec<_> = std::env::var("RCG04_MODES")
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
    let sources: Vec<_> = files
        .iter()
        .enumerate()
        .map(|(i, file)| {
            let mode = modes.get(i).unwrap_or(&modes[0]);
            if mode == "local" {
                SessionSource::Local(entry(&run, file, i))
            } else {
                SessionSource::Remote(remote(&run, &base, mode, file, i))
            }
        })
        .collect();
    let resolver_data = sources.clone();
    let entries: Vec<_> = sources.iter().map(|s| s.entry().clone()).collect();
    assert_eq!(
        done(&h.replace_sources(0, sources).unwrap()),
        CommandOutcome::Completed
    );
    if matches!(
        scenario.as_str(),
        "rapid-supersession" | "rapid-supersession-error"
    ) {
        hooks
            .hold_application_activation
            .store(true, Ordering::Release);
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
        run.out.join("intent-accepted-ns.txt"),
        start.elapsed().as_nanos().to_string(),
    )
    .unwrap();
    let mut segments = Vec::new();
    let mut outcomes = String::new();
    if scenario == "repeated-failures" {
        assert!(matches!(done(&open), CommandOutcome::Rejected(_)));
        for i in 0..10 {
            if i > 0 {
                let r = h
                    .submit(SessionCommand::PlayOccurrence {
                        expected_revision: 1,
                        occurrence: entries[0].id,
                    })
                    .unwrap();
                assert!(matches!(done(&r), CommandOutcome::Rejected(_)));
            }
            assert!(ns(&n).failure.is_some());
            ok(
                &h,
                SessionCommand::PlayOccurrence {
                    expected_revision: 1,
                    occurrence: entries[1].id,
                },
            );
            segments.push(segment(&files[1], true));
            ended(&h, &n, entries[1].id);
            checkpoint(&run, &n, &format!("failure-recovery-{i:02}"));
        }
    } else if matches!(
        scenario.as_str(),
        "rapid-supersession" | "rapid-supersession-error"
    ) {
        let mut receipts = vec![open];
        for e in &entries[1..] {
            let r = h.submit(SessionCommand::Next).unwrap();
            until(|| {
                h.snapshot()
                    .pending
                    .as_ref()
                    .is_some_and(|p| p.entry.id == e.id)
            });
            receipts.push(r);
        }
        assert!(h.snapshot().accepted.is_none());
        hooks
            .hold_application_activation
            .store(false, Ordering::Release);
        n.0.wake.notify();
        let latest = done(receipts.last().unwrap());
        if scenario == "rapid-supersession-error" {
            assert!(matches!(latest, CommandOutcome::Rejected(_)));
            assert!(h.snapshot().accepted.is_none());
        } else {
            assert_eq!(latest, CommandOutcome::Completed);
        }
        for r in &receipts[..receipts.len() - 1] {
            assert!(matches!(done(r), CommandOutcome::Superseded { .. }));
        }
        if scenario != "rapid-supersession-error" {
            segments.push(segment(files.last().unwrap(), false));
        }
        ok(&h, SessionCommand::Stop);
    } else if scenario == "cancel-opening" {
        until(|| hooks.signals.lock().unwrap().is_some());
        let shut = h.request_shutdown();
        assert_eq!(done(&shut), CommandOutcome::Completed);
        assert!(done(&open) != CommandOutcome::Completed);
    } else if scenario == "error" {
        let result = done(&open);
        outcomes.push_str(&format!("open={result:?}\n"));
        if result == CommandOutcome::Completed {
            until(|| ns(&n).failure.is_some());
            segments.push(segment(&files[0], false));
        } else {
            assert!(matches!(
                result,
                CommandOutcome::Rejected(CommandRejection::Native(_))
            ));
            assert!(h.snapshot().accepted.is_none());
            if ns(&n).output.accepted_media_frames > 0 {
                segments.push(segment(&files[0], false));
            }
        }
        assert!(ns(&n).failure.is_some());
        until(|| h.snapshot().failure.is_some());
        assert_eq!(h.snapshot().failure, ns(&n).failure);
        outcomes.push_str(&format!("error={:#?}\n", ns(&n)));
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
            run.out.join("native-accepted-ns.txt"),
            start.elapsed().as_nanos().to_string(),
        )
        .unwrap();
        assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
        if entries[0].remote_revision().is_some() {
            assert_eq!(h.snapshot().accepted.unwrap().source_revision, 7);
        }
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
            "idempotent-transport" => {
                let epoch = ns(&n).media_epoch;
                ok(&h, SessionCommand::Pause);
                ok(&h, SessionCommand::Pause);
                assert_eq!(h.snapshot().transport, PlaybackState::Paused);
                ok(&h, SessionCommand::Resume);
                ok(&h, SessionCommand::Resume);
                assert_eq!(ns(&n).media_epoch, epoch);
                ended(&h, &n, entries[0].id);
            }
            "pause" => {
                ok(&h, SessionCommand::Pause);
                let accepted = ns(&n).output.accepted_media_frames;
                thread::sleep(Duration::from_millis(20));
                assert_eq!(ns(&n).output.accepted_media_frames, accepted);
                ok(&h, SessionCommand::Resume);
                ended(&h, &n, entries[0].id);
            }
            "seek" | "seek-active" | "seek-unsupported" | "seek-cost" => {
                if scenario != "seek-active" {
                    ok(&h, SessionCommand::Pause);
                }
                let before = ns(&n);
                let target = std::env::var("RCG04_SEEK_MS")
                    .unwrap()
                    .parse::<u64>()
                    .unwrap();
                let receipt = h.seek(MediaPosition::from_millis(target)).unwrap();
                let outcome = done(&receipt);
                if scenario == "seek-unsupported" || scenario == "seek-cost" {
                    assert_eq!(
                        outcome,
                        CommandOutcome::Rejected(CommandRejection::Native(
                            if scenario == "seek-cost" {
                                RuntimeError::RemoteSeekCostExceeded
                            } else {
                                RuntimeError::RemoteSeekUnsupported
                            }
                        ))
                    );
                    assert_eq!(ns(&n).media_epoch, before.media_epoch);
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
                    if scenario == "seek-cost" {
                        segments[0].full = false;
                        ok(&h, SessionCommand::Stop);
                    } else {
                        ok(&h, SessionCommand::Resume);
                        ended(&h, &n, entries[0].id);
                    }
                } else {
                    assert_eq!(outcome, CommandOutcome::Completed);
                    let s = ns(&n);
                    assert!(s.seek.unwrap().completed && s.seek.unwrap().actual.is_some());
                    outcomes.push_str(&format!("seek_native={s:#?}\n"));
                    segments[0].full = false;
                    segments.push(Segment {
                        reference: format!("{}.seek-{target}.f32le", files[0]),
                        full: true,
                    });
                    if scenario == "seek" {
                        ok(&h, SessionCommand::Resume);
                    }
                    ended(&h, &n, entries[0].id);
                }
            }
            "rapid-seek" => {
                ok(&h, SessionCommand::Pause);
                let receipts: Vec<_> = [120, 0, 340, 120]
                    .iter()
                    .map(|ms| h.seek(MediaPosition::from_millis(*ms)).unwrap())
                    .collect();
                for r in &receipts[..3] {
                    outcomes.push_str(&format!("rapid-seek={:?}\n", done(r)));
                }
                assert_eq!(done(&receipts[3]), CommandOutcome::Completed);
                segments[0].full = false;
                segments.push(Segment {
                    reference: format!("{}.seek-120.f32le", files[0]),
                    full: true,
                });
                ok(&h, SessionCommand::Resume);
                ended(&h, &n, entries[0].id);
            }
            "seek-next" => {
                segments[0].full = false;
                ok(&h, SessionCommand::Pause);
                let signals = hooks.signals.lock().unwrap().clone().unwrap();
                let epoch = ns(&n).media_epoch.unwrap().get() + 1;
                signals.seek.hold_epoch.store(epoch, Ordering::Release);
                let seek = h.seek(MediaPosition::from_millis(120)).unwrap();
                until(|| signals.seek.native_returned.load(Ordering::Acquire) == epoch);
                let next = h.submit(SessionCommand::Next).unwrap();
                assert!(done(&seek) != CommandOutcome::Completed);
                signals.seek.hold_epoch.store(0, Ordering::Release);
                n.0.wake.notify();
                assert_eq!(done(&next), CommandOutcome::Completed);
                segments.push(segment(&files[1], true));
                ended(&h, &n, entries[1].id);
            }
            "recovery-stop" | "recovery-next" | "recovery-mutation" | "refresh-stop" => {
                until(|| {
                    let s = ns(&n);
                    assert!(s.failure.is_none(), "{s:#?}");
                    s.http.is_some_and(|h| {
                        h.recovery_attempts > 0
                            && (scenario != "refresh-stop" || h.authorization_refreshes > 0)
                    })
                });
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
                segments[0].full = false;
                checkpoint(&run, &n, "recovering");
                if scenario == "recovery-mutation" {
                    ok(
                        &h,
                        SessionCommand::RemoveOccurrence {
                            expected_revision: 1,
                            occurrence: entries[0].id,
                        },
                    );
                    assert!(h.snapshot().accepted.as_ref().unwrap().detached);
                }
                if scenario == "recovery-stop" || scenario == "refresh-stop" {
                    ok(&h, SessionCommand::Stop);
                } else {
                    ok(&h, SessionCommand::Next);
                    segments.push(segment(&files[1], true));
                    ended(&h, &n, entries[1].id);
                }
            }
            "decoded-superseded" => {
                segments[0].full = false;
                hooks
                    .hold_application_activation
                    .store(true, Ordering::Release);
                let first = h.submit(SessionCommand::Next).unwrap();
                until(|| {
                    h.snapshot()
                        .pending
                        .as_ref()
                        .is_some_and(|p| p.entry.id == entries[1].id)
                });
                until(|| ns(&n).primed);
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
                let last = h.submit(SessionCommand::Next).unwrap();
                until(|| {
                    h.snapshot()
                        .pending
                        .as_ref()
                        .is_some_and(|p| p.entry.id == entries[2].id)
                });
                hooks
                    .hold_application_activation
                    .store(false, Ordering::Release);
                n.0.wake.notify();
                assert!(matches!(done(&first), CommandOutcome::Superseded { .. }));
                assert_eq!(done(&last), CommandOutcome::Completed);
                segments.push(segment(&files[2], true));
                ended(&h, &n, entries[2].id);
            }
            "request-budget" => {
                let old = h.snapshot();
                let template = remote(&run, &base, "normal", &files[0], 1000);
                let request =
                    liteplayer_http::HttpSourceRequest::new(&format!("{base}/normal/{}", files[0]))
                        .unwrap()
                        .with_headers(&[("Authorization".into(), "x".repeat(4000))])
                        .unwrap();
                let authorized =
                    AuthorizedRemoteRequest::new(request, RemoteAccessPolicy::OwnedLoopback)
                        .unwrap();
                let oversized: Vec<_> = (0..256)
                    .map(|i| {
                        let mut e = template.entry.clone();
                        let mut bytes = [8; 16];
                        bytes[..8].copy_from_slice(&(i as u64 + 1).to_le_bytes());
                        e.id = QueueEntryId::new(bytes).unwrap();
                        SessionSource::Remote(
                            ResolvedRemoteSource::new(e, authorized.clone()).unwrap(),
                        )
                    })
                    .collect();
                assert!(matches!(
                    h.replace_sources(old.queue_revision, oversized),
                    Err(SubmitError::Capacity)
                ));
                assert_eq!(h.snapshot().queue_revision, old.queue_revision);
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
                ended(&h, &n, entries[0].id);
            }
            "next" => {
                segments[0].full = false;
                ok(&h, SessionCommand::Next);
                segments.push(segment(&files[1], true));
                ended(&h, &n, entries[1].id);
            }
            "pending-next" | "late-resolver-data" => {
                segments[0].full = false;
                let first = h.submit(SessionCommand::Next).unwrap();
                until(|| {
                    h.snapshot()
                        .pending
                        .as_ref()
                        .is_some_and(|p| p.entry.id == entries[1].id)
                });
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[0]);
                let last = h.submit(SessionCommand::Next).unwrap();
                assert!(matches!(done(&first), CommandOutcome::Superseded { .. }));
                assert_eq!(done(&last), CommandOutcome::Completed);
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, entries[2]);
                if scenario == "late-resolver-data" {
                    ok(&h, SessionCommand::Pause);
                    let accepted = h.snapshot().accepted.unwrap();
                    assert_eq!(
                        done(&h.replace_sources(1, resolver_data.clone()).unwrap()),
                        CommandOutcome::Completed
                    );
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap(), &accepted);
                    assert!(matches!(
                        done(&h.replace_sources(1, resolver_data.clone()).unwrap()),
                        CommandOutcome::Rejected(CommandRejection::Queue(
                            QueueError::StaleRevision
                        ))
                    ));
                    assert_eq!(h.snapshot().accepted.as_ref().unwrap(), &accepted);
                    ok(&h, SessionCommand::Resume);
                }
                segments.push(segment(&files[2], true));
                ended(&h, &n, entries[2].id);
            }
            "buffer" | "stop-buffer" | "next-buffer" | "seek-buffer" => {
                until(|| {
                    let s = ns(&n);
                    assert!(s.failure.is_none(), "{s:#?}");
                    s.rebuffer.count > 0
                });
                checkpoint(&run, &n, "buffering");
                if scenario == "buffer" {
                    ok(&h, SessionCommand::Pause);
                    let accepted = ns(&n).output.accepted_media_frames;
                    thread::sleep(Duration::from_millis(20));
                    assert_eq!(ns(&n).output.accepted_media_frames, accepted);
                    ok(&h, SessionCommand::Resume);
                    ended(&h, &n, entries[0].id);
                } else if scenario == "stop-buffer" {
                    segments[0].full = false;
                    ok(&h, SessionCommand::Stop);
                } else if scenario == "next-buffer" {
                    segments[0].full = false;
                    ok(&h, SessionCommand::Next);
                    segments.push(segment(&files[1], true));
                    ended(&h, &n, entries[1].id);
                } else {
                    let receipt = h.seek(MediaPosition::from_millis(120)).unwrap();
                    assert_eq!(done(&receipt), CommandOutcome::Completed);
                    segments[0].full = false;
                    segments.push(Segment {
                        reference: format!("{}.seek-120.f32le", files[0]),
                        full: false,
                    });
                    until(|| ns(&n).output.accepted_media_frames > 0);
                    ok(&h, SessionCommand::Stop);
                }
            }
            "shutdown-stall" => {
                segments[0].full = false;
            }
            "stress-operations" => {
                let mut current = 0;
                let mut seed = 0x52434704_u64;
                segments[0].full = false;
                for i in 0..100 {
                    seed ^= seed << 13;
                    seed ^= seed >> 7;
                    seed ^= seed << 17;
                    match seed % 3 {
                        0 => {
                            ok(&h, SessionCommand::Pause);
                            let target = if seed & 1 == 0 { 0 } else { 120 };
                            let receipt = h.seek(MediaPosition::from_millis(target)).unwrap();
                            assert_eq!(done(&receipt), CommandOutcome::Completed);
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
            _ => panic!("unknown remote scenario {scenario}"),
        }
    }
    if scenario != "cancel-opening" {
        checkpoint(&run, &n, "settled");
    }
    let observer = hooks
        .signals
        .lock()
        .unwrap()
        .as_ref()
        .and_then(|s| s.http.lock().unwrap().clone());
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
    if let Some(observer) = observer {
        let stats = observer.snapshot().unwrap();
        assert_eq!(stats.workers_created, stats.workers_joined);
        assert_eq!(stats.workers_created, stats.workers_exited);
        assert_eq!(stats.buffered_bytes, 0);
        assert_eq!(stats.buffer_releases, 1);
        assert_eq!(stats.stale_publications, 0);
        fs::write(run.out.join("http-final.txt"), format!("{stats:#?}")).unwrap();
    }
    let counters = liteplayer_http::diagnostics::worker_counters();
    assert_eq!(counters[0], counters[1]);
    assert_eq!(counters[0], counters[2]);
    assert_eq!(counters[0], counters[3]);
    assert_eq!(counters[4], 0);
    assert!(counters[5] <= 2, "HTTP live slots {counters:?}");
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
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{fds},\"after_fds\":{after_fds},\"before_tasks\":{tasks},\"after_tasks\":{after_tasks},\"shutdown_ns\":{shutdown_ns},\"decoder_allocations\":{},\"decoder_frees\":{},\"http_workers_created\":{},\"http_workers_joined\":{},\"http_peak_workers\":{}}}\n",contexts[0],contexts[1],counters[0],counters[2],counters[5])).unwrap();
    assert_eq!(fds, after_fds);
    assert_eq!(tasks, after_tasks);
}
