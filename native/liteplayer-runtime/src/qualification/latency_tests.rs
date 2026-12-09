//! RCG-05 sequential measurements of unchanged execution algorithms.
use super::remote_tests::*;
use super::*;
use crate::{application::*, *};
use std::io::Write;
struct Release(Arc<QualificationRun>, Arc<crate::tests::Hooks>);
impl Drop for Release {
    fn drop(&mut self) {
        self.0.release();
        self.1.release();
    }
}
fn cost_window(run: &QualificationRun, label: &str) {
    fn counters() -> (u64, u64, u64) {
        let stat = fs::read_to_string("/proc/self/stat").unwrap();
        let fields: Vec<_> = stat
            .rsplit_once(')')
            .unwrap()
            .1
            .split_whitespace()
            .collect();
        let cpu = fields[11].parse::<u64>().unwrap() + fields[12].parse::<u64>().unwrap();
        let mut voluntary = 0;
        let mut involuntary = 0;
        for task in fs::read_dir("/proc/self/task").unwrap().flatten() {
            if let Ok(status) = fs::read_to_string(task.path().join("status")) {
                for line in status.lines() {
                    if let Some(v) = line.strip_prefix("voluntary_ctxt_switches:") {
                        voluntary += v.trim().parse::<u64>().unwrap();
                    }
                    if let Some(v) = line.strip_prefix("nonvoluntary_ctxt_switches:") {
                        involuntary += v.trim().parse::<u64>().unwrap();
                    }
                }
            }
        }
        (cpu, voluntary, involuntary)
    }
    fs::write(run.out.join("resource-phase"), label).unwrap();
    let before = counters();
    let start = Instant::now();
    std::thread::sleep(Duration::from_secs(1));
    let elapsed = start.elapsed().as_nanos();
    let after = counters();
    let mut f = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(run.out.join("cost-windows.tsv"))
        .unwrap();
    writeln!(
        f,
        "{label}\t{elapsed}\t{}\t{}\t{}",
        after.0 - before.0,
        after.1.saturating_sub(before.1),
        after.2.saturating_sub(before.2)
    )
    .unwrap();
}
#[test]
#[ignore = "RCG-05 private owned HTTP/PipeWire measurement"]
fn native_latency_session() {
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
    let entries: Vec<_> = sources.iter().map(|s| s.entry().clone()).collect();
    assert_eq!(
        done(&h.replace_sources(0, sources).unwrap()),
        CommandOutcome::Completed
    );
    let mut measurements = fs::File::create(run.out.join("operations.tsv")).unwrap();
    writeln!(
        measurements,
        "iteration\tcommand\tkind\toccurrence\tgeneration\toutput_epoch\tobserved_ns"
    )
    .unwrap();
    let mut http = fs::File::create(run.out.join("http-startup.txt")).unwrap();
    let mut segments = Vec::new();
    if scenario == "cost-windows" {
        cost_window(&run, "idle");
    }
    let iterations = if scenario == "startup" {
        100
    } else if scenario == "seek-repeat" {
        101
    } else {
        entries.len()
    };
    let mut previous_output = None;
    for i in 0..iterations {
        let start = Instant::now();
        let index = if (scenario == "next-stop-next" && i == 2)
            || matches!(scenario.as_str(), "startup" | "seek-repeat")
        {
            0
        } else {
            i
        };
        let kind = if i == 0 || scenario == "startup" {
            "Play"
        } else if scenario == "seek-repeat" {
            "Seek"
        } else {
            "Next"
        };
        if i == 2 && scenario == "next-pause-next" {
            ok(&h, SessionCommand::Pause);
        }
        if i == 1 {
            match scenario.as_str() {
                "next-paused" => ok(&h, SessionCommand::Pause),
                "next-seek" => {
                    assert_eq!(
                        done(
                            &h.seek(liteplayer_core::MediaPosition::from_millis(120))
                                .unwrap()
                        ),
                        CommandOutcome::Completed
                    );
                    until(|| ns(&n).output.accepted_media_frames > 0);
                    segments.push(Segment {
                        reference: format!("{}.seek-120.f32le", files[0]),
                        full: false,
                    });
                }
                "next-prepared" => {
                    assert_eq!(
                        done(
                            &h.qualification_message(Message::PrepareSuccessor { commit: false })
                                .unwrap()
                        ),
                        CommandOutcome::Completed
                    );
                    until(|| ns(&n).prepared.state == PreparedState::Ready);
                }
                "next-before-eof" => {
                    let frames = fs::metadata(path(&run, &format!("{}.reference.f32le", files[0])))
                        .unwrap()
                        .len()
                        / 8;
                    until(|| ns(&n).output.accepted_media_frames >= frames.saturating_sub(1024));
                }
                _ => {}
            }
        }
        let receipt = if kind == "Seek" {
            h.seek(liteplayer_core::MediaPosition::from_millis(120))
                .unwrap()
        } else {
            h.submit(
                if kind == "Play"
                    || (i == 2 && matches!(scenario.as_str(), "next-failure" | "next-stop"))
                {
                    SessionCommand::PlayOccurrence {
                        expected_revision: 1,
                        occurrence: entries[index].id,
                    }
                } else {
                    SessionCommand::Next
                },
            )
            .unwrap()
        };
        if scenario == "cancel-repeat" && i % 2 == 1 {
            until(|| receipt.status().accepted_sequence.is_some());
            let generation = h.snapshot().pending.as_ref().unwrap().generation.unwrap();
            until(|| {
                let guard = hooks.signals.lock().unwrap();
                guard.as_ref().is_some_and(|signals| {
                    signals.generation.get() == generation
                        && signals
                            .http
                            .lock()
                            .unwrap()
                            .as_ref()
                            .and_then(|h| h.snapshot())
                            .is_some_and(|s| s.request_start_ns > 0 && s.headers_ns == 0)
                })
            });
            continue;
        }
        if i == 1 && scenario == "next-failure" {
            assert!(matches!(done(&receipt), CommandOutcome::Rejected(_)));
            assert_eq!(h.snapshot().accepted.unwrap().entry, entries[0]);
            continue;
        }
        if i == 1
            && matches!(
                scenario.as_str(),
                "next-stop" | "next-supersede" | "next-stop-next"
            )
        {
            until(|| receipt.status().accepted_sequence.is_some());
            if matches!(scenario.as_str(), "next-stop" | "next-stop-next") {
                ok(&h, SessionCommand::Stop);
                assert!(matches!(done(&receipt), CommandOutcome::Superseded { .. }));
            }
            continue;
        }
        assert_eq!(done(&receipt), CommandOutcome::Completed);
        if kind == "Seek" {
            until(|| {
                let s = ns(&n);
                s.facts_current
                    && s.output.accepted_media_frames > 0
                    && s.output_epoch != previous_output
            });
        }
        let elapsed = start.elapsed().as_nanos();
        let session = h.snapshot();
        assert_eq!(session.accepted.as_ref().unwrap().entry, entries[index]);
        let s = ns(&n);
        assert!(s.facts_current && s.output.accepted_media_frames > 0);
        previous_output = s.output_epoch;
        assert!(s.local_io_workers <= 2 && s.ring_frames <= RING_FRAMES);
        writeln!(
            measurements,
            "{i}\t{}\t{kind}\t{:?}\t{}\t{}\t{elapsed}",
            receipt.status().id.0,
            entries[index].id,
            s.generation.unwrap().get(),
            s.output_epoch.unwrap().get()
        )
        .unwrap();
        writeln!(
            http,
            "iteration={i} generation={} remote={:#?}",
            s.generation.unwrap().get(),
            s.http
        )
        .unwrap();
        segments.push(if kind == "Seek" {
            Segment {
                reference: format!("{}.seek-120.f32le", files[index]),
                full: false,
            }
        } else {
            segment(&files[index], false)
        });
        if scenario == "cost-windows" {
            cost_window(&run, "playing");
            ok(&h, SessionCommand::Pause);
            cost_window(&run, "paused");
            ok(&h, SessionCommand::Resume);
            ok(&h, SessionCommand::Stop);
            cost_window(&run, "stopped");
        }
        if scenario == "startup" {
            ok(&h, SessionCommand::Stop);
        }
    }
    drop(measurements);
    drop(http);
    fs::write(run.out.join("measurement.finished"), "operations complete").unwrap();
    checkpoint(&run, &n, "settled");
    fs::write(run.out.join("shutdown.started"), "join").unwrap();
    let start = Instant::now();
    let final_session = host.shutdown().unwrap();
    let shutdown_ns = start.elapsed().as_nanos();
    fs::write(run.out.join("shutdown.finished"), "joined").unwrap();
    assert_eq!(final_session.retirement, Retirement::Quiescent);
    let events = {
        let hub = h.shared.hub.lock().unwrap();
        assert!(hub.live.is_empty() && !hub.audit_overflow);
        hub.audit.clone()
    };
    if matches!(
        scenario.as_str(),
        "next-failure" | "next-stop" | "next-supersede" | "next-stop-next"
    ) {
        assert!(!events.iter().any(|e|matches!(&e.kind,EventKind::OccurrenceAdopted{occurrence,..} if *occurrence==entries[1].id)), "cancelled/failed source adopted");
    }
    if scenario == "next-prepared" {
        super::application_tests::save(
            &run,
            &host.final_native(),
            &events,
            &[(files[0].as_str(), false), (files[1].as_str(), false)],
            0,
        );
    } else {
        save(&run, &segments, &host.final_native(), &events);
    }
    super::latency::finish(&run.out);
    let counters = liteplayer_http::diagnostics::worker_counters();
    assert_eq!(counters[0], counters[1]);
    assert_eq!(counters[0], counters[2]);
    assert_eq!(counters[0], counters[3]);
    assert_eq!(counters[4], 0);
    assert!(counters[5] <= 2);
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

#[test]
#[ignore = "RCG-05 owned server loss while 100 intents supersede; terminal Unknown is not recovery"]
fn output_loss_supersession() {
    let run = QualificationRun::load().unwrap();
    let base = std::env::var("RCG04_BASE").unwrap();
    let fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let hooks = crate::tests::application_hooks(run.clone());
    let release = Release(run.clone(), hooks.clone());
    let mut host = SessionHost::new().unwrap();
    let h = host.handle();
    let n = host.native_handle();
    let first = entry(&run, "perf.mp3", 0);
    let mut sources = vec![SessionSource::Local(first.clone())];
    for i in 1..=100 {
        sources.push(SessionSource::Remote(remote(
            &run,
            &base,
            "delay-headers",
            "perf.mp3",
            i,
        )));
    }
    assert_eq!(
        done(&h.replace_sources(0, sources).unwrap()),
        CommandOutcome::Completed
    );
    ok(
        &h,
        SessionCommand::PlayOccurrence {
            expected_revision: 1,
            occurrence: first.id,
        },
    );
    let epoch = ns(&n).output_epoch.unwrap().get();
    let mut receipts = Vec::new();
    for _ in 0..100 {
        let r = h.submit(SessionCommand::Next).unwrap();
        until(|| r.status().accepted_sequence.is_some());
        receipts.push(r);
    }
    fs::write(run.out.join("kill-server.now"), "owned daemon only").unwrap();
    let start = Instant::now();
    let latest = done(receipts.last().unwrap());
    assert!(matches!(
        latest,
        CommandOutcome::Unknown(_) | CommandOutcome::Rejected(_)
    ));
    assert!(start.elapsed() < Duration::from_secs(12));
    let elapsed = start.elapsed().as_nanos();
    for r in &receipts[..99] {
        assert!(matches!(done(r), CommandOutcome::Superseded { .. }));
    }
    assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, first);
    let events = {
        let hub = h.shared.hub.lock().unwrap();
        assert!(hub.live.is_empty() && !hub.audit_overflow);
        hub.audit.clone()
    };
    assert!(!events.iter().any(
        |e| matches!(e.kind,EventKind::OccurrenceAdopted{occurrence,..} if occurrence!=first.id)
    ));
    fs::write(
        run.out.join("application-events.txt"),
        format!("{events:#?}"),
    )
    .unwrap();
    let result = host.shutdown();
    assert!(
        result.is_err(),
        "dead output server cannot be reported as recovered"
    );
    fs::write(run.out.join("output-loss-result.json"),format!("{{\"commands\":100,\"last_outcome\":\"{latest:?}\",\"completion_after_loss_request_ns\":{elapsed},\"recovery\":\"UNSUPPORTED_ONE_SHOT_HOST\",\"shutdown\":\"{result:?}\"}}\n")).unwrap();
    let trace = run.trace.lock().unwrap().take().unwrap();
    assert!(!trace.overflow && trace.rejected_buffers == 0);
    assert!(
        trace.spans[..trace.span_count]
            .iter()
            .all(|s| s.epoch == epoch && s.silence == 0)
    );
    let mut actual = Vec::with_capacity(trace.sample_count * 4);
    for s in &trace.samples[..trace.sample_count] {
        actual.extend_from_slice(&s.to_le_bytes());
    }
    let reference = fs::read(path(&run, "perf.mp3.reference.f32le")).unwrap();
    assert!(!actual.is_empty() && actual == reference[..actual.len()]);
    fs::write(run.out.join("accepted.f32le"), &actual).unwrap();
    fs::write(run.out.join("reference.f32le"), &reference[..actual.len()]).unwrap();
    fs::write(run.out.join("pcm-result.json"),format!("{{\"actual_frames\":{},\"different_frames\":0,\"native_acceptance\":true,\"oracle\":\"declared old prefix; no new epoch\"}}\n",actual.len()/8)).unwrap();
    drop(trace);
    drop(n);
    drop(h);
    drop(host);
    drop(release);
    drop(hooks);
    let after_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let after_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let contexts = liteplayer_ffmpeg::decoder_context_counters();
    let counts = liteplayer_http::diagnostics::worker_counters();
    assert_eq!(fds, after_fds);
    assert_eq!(tasks, after_tasks);
    assert_eq!(contexts[0], contexts[1]);
    assert_eq!(counts[0], counts[1]);
    assert_eq!(counts[0], counts[2]);
    assert_eq!(counts[0], counts[3]);
    assert_eq!(counts[4], 0);
    assert!(counts[5] <= 2);
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{fds},\"after_fds\":{after_fds},\"before_tasks\":{tasks},\"after_tasks\":{after_tasks},\"decoder_allocations\":{},\"decoder_frees\":{},\"http_workers_created\":{},\"http_workers_joined\":{},\"http_peak_workers\":{}}}\n",contexts[0],contexts[1],counts[0],counts[2],counts[5])).unwrap();
}
