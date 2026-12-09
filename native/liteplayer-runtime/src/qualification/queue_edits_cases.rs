//! NUI-02B1 additions to the existing independent PCM oracle.
use super::*;

pub(super) fn initial_origins(h: &SessionHandle, run: &QualificationRun, entries: &[QueueEntry]) {
    // A real native Library AlbumId/revision, not an ID inferred from a label.
    let mut library = liteplayer_library::Library::open(run.out.join("origin-library.db")).unwrap();
    let music = run.fixtures.join("album-origin");
    fs::create_dir(&music).unwrap();
    for e in entries {
        fs::copy(
            e.local_path(),
            music.join(e.local_path().file_name().unwrap()),
        )
        .unwrap();
    }
    let root = library.add_root(&music).unwrap();
    assert_eq!(
        library
            .scan(
                root,
                &liteplayer_library::Cancellation::default(),
                false,
                |_| {}
            )
            .unwrap()
            .parsed,
        3
    );
    let items = library
        .reader()
        .unwrap()
        .page(liteplayer_library::Sort::Title, 100, None)
        .unwrap()
        .rows;
    assert_eq!(items.len(), 3);
    for item in &items {
        library
            .set_override(
                item.id,
                liteplayer_library::OverrideField::AlbumArtist,
                Some("Artist A"),
            )
            .unwrap();
        library
            .set_override(
                item.id,
                liteplayer_library::OverrideField::Album,
                Some("Album A"),
            )
            .unwrap();
    }
    let album_id = library
        .reader()
        .unwrap()
        .detail(items[0].id)
        .unwrap()
        .album_id
        .0;
    for item in &items {
        let mut reader = library.reader().unwrap();
        assert_eq!(reader.detail(item.id).unwrap().album_id.0, album_id);
        let candidate = reader
            .resolve(item.id, library.revision().unwrap())
            .unwrap();
        assert!(
            entries
                .iter()
                .any(|entry| entry.representation.bytes() == candidate.digest)
        );
    }
    let origin = InsertionOrigin::Album {
        album_id,
        library_revision: library.revision().unwrap().0,
    };
    let origins = entries
        .iter()
        .map(|e| OccurrenceOrigin {
            occurrence: e.id,
            origin,
        })
        .collect();
    assert_eq!(
        done(
            &h.replace_sources_with_origins(
                0,
                entries.iter().cloned().map(SessionSource::Local).collect(),
                origins
            )
            .unwrap()
        ),
        CommandOutcome::Completed
    );
}
fn snapshot_equal_playback(before: &SessionSnapshot, after: &SessionSnapshot) {
    assert_eq!(before.accepted, after.accepted);
    assert_eq!(before.history, after.history);
    assert_eq!(before.native_generation, after.native_generation);
    assert_eq!(before.transport, after.transport);
}
fn undo_top(h: &SessionHandle) -> CommandId {
    let s = h.snapshot();
    let token = s.undo.token.expect("Undo available");
    assert_eq!(
        done(&h.undo(s.queue_revision, token).unwrap()),
        CommandOutcome::Completed
    );
    token
}
fn remove(h: &SessionHandle, id: QueueEntryId) -> CommandReceipt {
    let r = h
        .submit(SessionCommand::RemoveOccurrence {
            expected_revision: h.snapshot().queue_revision,
            occurrence: id,
        })
        .unwrap();
    assert_eq!(done(&r), CommandOutcome::Completed);
    r
}
fn reorder(h: &SessionHandle, ids: Vec<QueueEntryId>) {
    ok(
        h,
        SessionCommand::Reorder {
            expected_revision: h.snapshot().queue_revision,
            order: ids,
        },
    );
}
fn insert(h: &SessionHandle, entries: Vec<QueueEntry>, id: QueueEntryId) {
    assert_eq!(
        done(
            &h.insert_sources_with_origins(
                h.snapshot().queue_revision,
                entries.into_iter().map(SessionSource::Local).collect(),
                vec![OccurrenceOrigin {
                    occurrence: id,
                    origin: InsertionOrigin::PlayNext
                }]
            )
            .unwrap()
        ),
        CommandOutcome::Completed
    );
}
pub(super) fn run_case(
    case: &str,
    h: &SessionHandle,
    n: &PlaybackHandle,
    run: &QualificationRun,
    a: &QueueEntry,
    b: &QueueEntry,
    c: &QueueEntry,
    segments: &mut Vec<(&'static str, bool)>,
    switches: &mut usize,
) {
    ok(h, SessionCommand::Pause);
    let before = h.snapshot();
    match case {
        "nui-undo-playing" => {
            remove(h, c.id);
            ok(h, SessionCommand::Resume);
            let playing = h.snapshot();
            undo_top(h);
            let restored = h.snapshot();
            snapshot_equal_playback(&playing, &restored);
            assert_eq!(restored.order, vec![a.id, b.id, c.id]);
            assert!(
                playing
                    .position
                    .zip(restored.position)
                    .is_some_and(|(a, b)| b.as_nanos() >= a.as_nanos())
            );
            native_until(n, |s| {
                s.state == PlaybackState::Ended
                    && s.worker_done
                    && h.snapshot()
                        .accepted
                        .as_ref()
                        .is_some_and(|x| x.entry.id == c.id)
            });
            *segments = vec![
                ("a-48000.m4a", true),
                ("b-44100.m4a", true),
                ("a-44100.m4a", true),
            ];
        }
        "nui-undo-budget" => {
            let path = run.fixtures.join("undo-retained.m4a");
            fs::copy(a.local_path(), &path).unwrap();
            let descriptors = || {
                fs::read_dir("/proc/self/fd")
                    .unwrap()
                    .filter_map(Result::ok)
                    .filter(|fd| fs::read_link(fd.path()).is_ok_and(|target| target == path))
                    .count()
            };
            assert_eq!(descriptors(), 0);
            let mut sources = vec![
                SessionSource::Local(a.clone()),
                SessionSource::Local(b.clone()),
                SessionSource::Local(c.clone()),
            ];
            let mut origins = vec![];
            let mut ids = vec![];
            for number in 4..=12u8 {
                let id = QueueEntryId::new([number; 16]).unwrap();
                let item =
                    QueueEntry::new(id, a.canonical, a.selected, a.representation, path.clone())
                        .unwrap();
                let file = liteplayer_ffmpeg::PinnedLocalFile::verify(
                    fs::File::open(&path).unwrap(),
                    path.clone(),
                    a.representation.bytes(),
                    || false,
                )
                .unwrap();
                sources.push(SessionSource::BoundLocal(
                    ResolvedLocalSource::new(item, file).unwrap(),
                ));
                origins.push(OccurrenceOrigin {
                    occurrence: id,
                    origin: InsertionOrigin::Append,
                });
                ids.push(id);
            }
            assert_eq!(
                done(
                    &h.insert_sources_with_origins(h.snapshot().queue_revision, sources, origins)
                        .unwrap()
                ),
                CommandOutcome::Completed
            );
            assert_eq!(descriptors(), 9);
            for id in ids {
                remove(h, id);
            }
            let retained = h.snapshot();
            assert_eq!(retained.undo.depth, UNDO_HISTORY_LIMIT);
            assert_eq!(retained.undo_retained.len(), UNDO_HISTORY_LIMIT);
            assert!(retained.undo.retained_bytes <= UNDO_RETAINED_BYTES);
            assert_eq!(descriptors(), UNDO_HISTORY_LIMIT);
            ok(h, SessionCommand::Stop);
            assert_eq!(descriptors(), 0);
            assert_eq!(h.snapshot().undo.retained_bytes, 0);
            fs::write(run.out.join("undo-retention.json"),format!("{{\"records\":8,\"fds_before\":0,\"fds_after_insert\":9,\"fds_after_eviction\":8,\"fds_after_stop\":0,\"charged_bytes\":{}}}\n",retained.undo.retained_bytes)).unwrap();
        }
        "nui-origin-playnow" => {
            let album = before.current_origin.unwrap();
            ok(
                h,
                SessionCommand::PlayOccurrence {
                    expected_revision: h.snapshot().queue_revision,
                    occurrence: b.id,
                },
            );
            assert_eq!(h.snapshot().current_origin, Some(album));
            assert_eq!(h.snapshot().next_origin, Some(album));
            assert_eq!(
                h.snapshot().activation_cause,
                Some(ActivationCause::PlayNow)
            );
            segments.push(("b-44100.m4a", false));
        }
        "nui-origin-gapless" => {
            let album = before.current_origin.unwrap();
            assert!(matches!(album,InsertionOrigin::Album{album_id,..} if album_id>0));
            assert_eq!(before.next_origin, Some(album));
            assert_eq!(before.activation_cause, Some(ActivationCause::PlayNow));
            let sources = vec![a.clone(), b.clone(), c.clone()]
                .into_iter()
                .map(SessionSource::Local)
                .collect();
            assert_eq!(
                done(
                    &h.replace_sources_with_origins(
                        before.queue_revision,
                        sources,
                        vec![OccurrenceOrigin {
                            occurrence: a.id,
                            origin: InsertionOrigin::Append
                        }]
                    )
                    .unwrap()
                ),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::InvalidProvenance))
            );
            assert_eq!(h.snapshot().current_origin, Some(album));
            snapshot_equal_playback(&before, &h.snapshot());
            let manual = entry(run, "b-44100.m4a", 4);
            insert(
                h,
                vec![a.clone(), manual.clone(), b.clone(), c.clone()],
                manual.id,
            );
            assert_eq!(h.snapshot().next_origin, Some(InsertionOrigin::PlayNext));
            private(h, Message::PrepareSuccessor { commit: true });
            ok(h, SessionCommand::Resume);
            until(|| {
                h.snapshot()
                    .accepted
                    .as_ref()
                    .is_some_and(|x| x.entry.id == manual.id)
            });
            let s = h.snapshot();
            assert_eq!(s.current_origin, Some(InsertionOrigin::PlayNext));
            assert_eq!(s.next_origin, Some(album));
            assert_eq!(
                s.activation_cause,
                Some(ActivationCause::AutomaticContinuation)
            );
            assert_eq!(s.undo.reason, Some(EditRejection::PlaybackChanged));
            until(|| {
                h.snapshot()
                    .accepted
                    .as_ref()
                    .is_some_and(|x| x.entry.id == b.id)
            });
            assert_eq!(h.snapshot().current_origin, Some(album));
            native_until(n, |s| {
                s.state == PlaybackState::Ended
                    && s.worker_done
                    && h.snapshot()
                        .accepted
                        .as_ref()
                        .is_some_and(|x| x.entry.id == c.id)
            });
            *segments = vec![
                ("a-48000.m4a", true),
                ("b-44100.m4a", true),
                ("b-44100.m4a", true),
                ("a-44100.m4a", true),
            ];
            *switches = 1;
        }
        "nui-undo-remove" | "nui-undo-stale" => {
            remove(h, c.id);
            let s = h.snapshot();
            let token = s.undo.token.unwrap();
            if case == "nui-undo-stale" {
                assert_eq!(
                    done(&h.undo(s.queue_revision - 1, token).unwrap()),
                    CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::StaleRevision))
                );
                assert_eq!(
                    done(&h.undo(s.queue_revision, CommandId(0)).unwrap()),
                    CommandOutcome::Rejected(CommandRejection::Edit(
                        EditRejection::TokenNotCurrent
                    ))
                );
                assert_eq!(h.snapshot().undo.token, Some(token));
                assert_eq!(h.snapshot().order, vec![a.id, b.id]);
            }
            undo_top(h);
            let restored = h.snapshot();
            snapshot_equal_playback(&before, &restored);
            assert_eq!(restored.order, vec![a.id, b.id, c.id]);
            assert_eq!(restored.queue_revision, s.queue_revision + 1);
            assert_eq!(
                done(&h.undo(restored.queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::TokenNotCurrent))
            );
        }
        "nui-undo-detached" => {
            remove(h, a.id);
            assert!(h.snapshot().undo.token.is_none());
            assert_eq!(
                h.snapshot().current_origin,
                Some(InsertionOrigin::UnspecifiedLegacy)
            );
            for head in [false, true] {
                reorder(h, vec![c.id, b.id]);
                let d = entry(run, "a-48000.m4a", if head { 5 } else { 4 });
                let entries = if head {
                    vec![d.clone(), c.clone(), b.clone()]
                } else {
                    vec![c.clone(), b.clone(), d.clone()]
                };
                let origin = if head {
                    InsertionOrigin::PlayNext
                } else {
                    InsertionOrigin::Append
                };
                assert_eq!(
                    done(
                        &h.insert_sources_with_origins(
                            h.snapshot().queue_revision,
                            entries.into_iter().map(SessionSource::Local).collect(),
                            vec![OccurrenceOrigin {
                                occurrence: d.id,
                                origin
                            }]
                        )
                        .unwrap()
                    ),
                    CommandOutcome::Completed
                );
                undo_top(h);
                assert_eq!(h.snapshot().order, vec![c.id, b.id]);
                assert_eq!(h.snapshot().next_occurrence, Some(b.id));
                undo_top(h);
                assert_eq!(h.snapshot().order, vec![b.id, c.id]);
                assert_eq!(h.snapshot().next_occurrence, Some(b.id));
                assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, a.id);
            }
        }
        "nui-undo-reorder" => {
            reorder(h, vec![a.id, c.id, b.id]);
            undo_top(h);
            snapshot_equal_playback(&before, &h.snapshot());
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
        }
        "nui-undo-group" => {
            let d = entry(run, "a-48000.m4a", 4);
            insert(h, vec![a.clone(), b.clone(), c.clone(), d.clone()], d.id);
            reorder(h, vec![a.id, d.id, b.id, c.id]);
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id, d.id]);
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
            snapshot_equal_playback(&before, &h.snapshot());
        }
        "nui-undo-multiple" => {
            remove(h, c.id);
            remove(h, b.id);
            assert_eq!(h.snapshot().undo.depth, 2);
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, b.id]);
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
            snapshot_equal_playback(&before, &h.snapshot());
        }
        "nui-undo-duplicate" => {
            let d = entry(run, "a-48000.m4a", 4);
            assert_eq!(a.canonical, d.canonical);
            assert_ne!(a.id, d.id);
            insert(h, vec![a.clone(), d.clone(), b.clone(), c.clone()], d.id);
            remove(h, d.id);
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, d.id, b.id, c.id]);
            assert_eq!(
                h.snapshot().origins.get(&d.id),
                Some(&InsertionOrigin::PlayNext)
            );
            undo_top(h);
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
            snapshot_equal_playback(&before, &h.snapshot());
        }
        "nui-undo-pause" => {
            remove(h, c.id);
            let token = h.snapshot().undo.token;
            ok(h, SessionCommand::Resume);
            ok(h, SessionCommand::Pause);
            assert_eq!(h.snapshot().undo.token, token);
            undo_top(h);
            snapshot_equal_playback(&before, &h.snapshot());
        }
        "nui-undo-seek" => {
            remove(h, c.id);
            let token = h.snapshot().undo.token.unwrap();
            assert_eq!(
                done(
                    &h.seek(liteplayer_core::MediaPosition::from_millis(30))
                        .unwrap()
                ),
                CommandOutcome::Completed
            );
            assert!(
                h.snapshot().accepted.as_ref().unwrap().media_epoch
                    > before.accepted.as_ref().unwrap().media_epoch
            );
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
        }
        "nui-undo-eof" => {
            remove(h, c.id);
            let token = h.snapshot().undo.token.unwrap();
            ok(h, SessionCommand::Resume);
            native_until(n, |s| {
                s.state == PlaybackState::Ended
                    && s.worker_done
                    && h.snapshot()
                        .accepted
                        .as_ref()
                        .is_some_and(|x| x.entry.id == b.id)
            });
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
            assert_eq!(h.snapshot().order, vec![a.id, b.id]);
            assert_eq!(h.snapshot().history, vec![a.id]);
            *segments = vec![("a-48000.m4a", true), ("b-44100.m4a", true)];
        }
        "nui-undo-next" | "nui-undo-playnow" => {
            if case == "nui-undo-next" {
                reorder(h, vec![a.id, c.id, b.id]);
            } else {
                remove(h, c.id);
            }
            let token = h.snapshot().undo.token.unwrap();
            if case == "nui-undo-next" {
                ok(h, SessionCommand::Next);
                segments.push(("a-44100.m4a", false));
            } else {
                ok(
                    h,
                    SessionCommand::PlayOccurrence {
                        expected_revision: h.snapshot().queue_revision,
                        occurrence: b.id,
                    },
                );
                segments.push(("b-44100.m4a", false));
            }
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
        }
        "nui-undo-stop" => {
            remove(h, c.id);
            let token = h.snapshot().undo.token.unwrap();
            ok(h, SessionCommand::Stop);
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
            assert_eq!(h.snapshot().transport, PlaybackState::Closed);
        }
        "nui-undo-missing-source" => {
            let r = QueueEntry::remote(
                QueueEntryId::new([4; 16]).unwrap(),
                a.canonical,
                a.selected,
                a.representation,
                1,
            )
            .unwrap();
            ok(
                h,
                SessionCommand::ReplaceQueue {
                    expected_revision: h.snapshot().queue_revision,
                    entries: vec![a.clone(), r.clone(), b.clone(), c.clone()],
                },
            );
            let receipt = remove(h, r.id);
            assert_eq!(h.snapshot().undo.reason, Some(EditRejection::MissingSource));
            assert_eq!(
                done(
                    &h.undo(h.snapshot().queue_revision, receipt.status().id)
                        .unwrap()
                ),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::MissingSource))
            );
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
        }
        "nui-undo-bound" => {
            let d = entry(run, "a-48000.m4a", 4);
            let pinned = liteplayer_ffmpeg::PinnedLocalFile::verify(
                fs::File::open(d.local_path()).unwrap(),
                d.local_path().to_path_buf(),
                d.representation.bytes(),
                || false,
            )
            .unwrap();
            let source = ResolvedLocalSource::new(d.clone(), pinned).unwrap();
            assert_eq!(
                done(
                    &h.insert_sources_with_origins(
                        h.snapshot().queue_revision,
                        vec![
                            SessionSource::Local(a.clone()),
                            SessionSource::BoundLocal(source),
                            SessionSource::Local(b.clone()),
                            SessionSource::Local(c.clone())
                        ],
                        vec![OccurrenceOrigin {
                            occurrence: d.id,
                            origin: InsertionOrigin::PlayNext
                        }]
                    )
                    .unwrap()
                ),
                CommandOutcome::Completed
            );
            remove(h, d.id);
            assert_eq!(h.snapshot().undo_retained, vec![d.id]);
            undo_top(h);
            ok(h, SessionCommand::Next);
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry, d);
            segments.push(("a-48000.m4a", false));
        }
        "nui-undo-previous" => {
            ok(h, SessionCommand::Next);
            ok(h, SessionCommand::Pause);
            remove(h, c.id);
            let token = h.snapshot().undo.token.unwrap();
            ok(h, SessionCommand::Previous);
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, a.id);
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
            segments.push(("b-44100.m4a", false));
            segments.push(("a-48000.m4a", false));
        }
        "nui-undo-replay" => {
            ok(h, SessionCommand::Resume);
            native_until(n, |s| {
                s.state == PlaybackState::Ended
                    && s.worker_done
                    && h.snapshot()
                        .accepted
                        .as_ref()
                        .is_some_and(|x| x.entry.id == c.id)
            });
            let ended = h.snapshot();
            let d = entry(run, "a-48000.m4a", 4);
            insert(h, vec![a.clone(), b.clone(), c.clone(), d.clone()], d.id);
            remove(h, d.id);
            let token = h.snapshot().undo.token.unwrap();
            ok(h, SessionCommand::Resume);
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, c.id);
            assert!(h.snapshot().native_generation > ended.native_generation);
            assert_eq!(h.snapshot().activation_cause, Some(ActivationCause::Replay));
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
            *segments = vec![
                ("a-48000.m4a", true),
                ("b-44100.m4a", true),
                ("a-44100.m4a", true),
                ("a-44100.m4a", false),
            ];
        }
        "nui-undo-commit" => {
            reorder(h, vec![a.id, c.id, b.id]);
            let token = h.snapshot().undo.token.unwrap();
            run.hold_promotion.store(true, Ordering::Release);
            private(h, Message::PrepareSuccessor { commit: true });
            ok(h, SessionCommand::Resume);
            until(|| run.accepted_before_promotion.load(Ordering::Acquire));
            let undo = h.undo(h.snapshot().queue_revision, token).unwrap();
            run.hold_promotion.store(false, Ordering::Release);
            assert_eq!(
                done(&undo),
                CommandOutcome::Rejected(CommandRejection::Edit(EditRejection::PlaybackChanged))
            );
            assert_eq!(h.snapshot().accepted.as_ref().unwrap().entry.id, c.id);
            assert_eq!(h.snapshot().order, vec![a.id, c.id, b.id]);
            *segments = vec![("a-48000.m4a", true), ("a-44100.m4a", false)];
            *switches = 1;
        }
        "nui-undo-prepared" => {
            reorder(h, vec![a.id, c.id, b.id]);
            let token = h.snapshot().undo.token.unwrap();
            stage(h, n, run, "ready");
            assert_eq!(
                done(&h.undo(h.snapshot().queue_revision, token).unwrap()),
                CommandOutcome::Completed
            );
            assert!(h.snapshot().successor_pending.is_none());
            assert_eq!(h.snapshot().order, vec![a.id, b.id, c.id]);
            snapshot_equal_playback(&before, &h.snapshot());
        }
        _ => panic!("unknown NUI-02B1 scenario {case}"),
    }
}
