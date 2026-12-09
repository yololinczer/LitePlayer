use super::*;
use crate::adapter::{LibraryAction, PlaylistQueueSource};
use liteplayer_library::{PlaylistId, PlaylistSourceMatch, PlaylistTrack};

#[derive(Clone)]
pub(crate) struct MatchPreview {
    playlist: PlaylistId,
    revision: LibraryRevision,
    matches: Vec<PlaylistSourceMatch>,
    pub labels: Vec<String>,
    pub kept: usize,
    pub unresolved: usize,
    pub youtube_suggestions: usize,
    pub search_failures: usize,
}

pub(crate) struct QueuePreview {
    pub queue_revision: u64,
    pub sources: Vec<(ItemSummary, PlaylistQueueSource)>,
    pub action: LibraryAction,
    pub skipped: usize,
}

pub(super) fn candidate_context<'a>(
    reader: &'a mut LibraryReader,
    metadata: &'a RecordingMetadata,
    grants: &'a Grants,
    cancel: &'a Cancellation,
) -> ProviderContext<'a> {
    ProviderContext {
        reader,
        review: None,
        metadata: Some(metadata),
        query: None,
        url: None,
        grants,
        cancel,
    }
}

fn catalog_match(
    reader: &mut LibraryReader,
    track: &PlaylistTrack,
    grants: &Grants,
    cancel: &Cancellation,
) -> Result<(Option<CandidateId>, usize, bool), String> {
    let mode = SearchMode {
        local: false,
        catalogs: true,
    };
    let results = discover(reader, Some(track.entry), None, grants, cancel, mode)?;
    let metadata = reader
        .playlist_recording(track.entry)
        .map_err(|_| "Playlist changed. Open the matching dialog again.")?;
    let context = candidate_context(reader, &metadata, grants, cancel);
    let mut failures = results.notes.len();
    let has_youtube = results
        .candidates
        .iter()
        .any(|candidate| {
            candidate.id.provider == Provider::YtDlp && candidate.rating != Ranked::Different
        });
    let mut youtube_checks = 0;
    let mut youtube_match = None;
    let mut youtube_ambiguous = false;
    let mut other_match = None;
    for candidate in results.candidates {
        if !candidate.checkable() {
            continue;
        }
        let youtube = candidate.id.provider == Provider::YtDlp;
        if youtube {
            // Flat search often omits track credits. Inspect the strongest few
            // YouTube candidates, and still require exact full metadata.
            if youtube_checks >= 2 || candidate.rating == Ranked::Different {
                continue;
            }
            youtube_checks += 1;
        } else if candidate.rating != Ranked::Exact {
            continue;
        }
        match with_provider(candidate.id.provider, |provider| {
            provider.get_metadata(&candidate.id, &context)
        }) {
            Ok(checked)
                if checked.playable()
                    && catalogs::catalog_rank(&metadata, &checked) == Ranked::Exact =>
            {
                if !youtube {
                    other_match = Some(checked.id);
                    break;
                }
                youtube_ambiguous |= youtube_match.replace(checked.id).is_some();
            }
            Ok(_) => {}
            Err(_) => failures += 1,
        }
    }
    Ok((
        youtube_match.filter(|_| !youtube_ambiguous).or(other_match),
        failures,
        has_youtube,
    ))
}

fn preview_matches(
    reader: &mut LibraryReader,
    playlist: PlaylistId,
    grants: &Grants,
    cancel: &Cancellation,
) -> Result<MatchPreview, String> {
    let (_, revision, tracks) = reader
        .playlist_tracks(playlist)
        .map_err(|_| "Could not open this playlist.")?;
    let mut preview = MatchPreview {
        playlist,
        revision,
        matches: Vec::new(),
        labels: Vec::new(),
        kept: 0,
        unresolved: 0,
        youtube_suggestions: 0,
        search_failures: 0,
    };
    for track in tracks.into_iter().filter(|track| track.recording.is_some()) {
        cancel.check().map_err(|_| "Playlist matching cancelled.")?;
        if track.online_source.is_some() || track.item.available || track.match_kind == "manual" {
            preview.kept += 1;
            continue;
        }
        if grants.enabled[Provider::Local as usize] {
            let review = reader
                .review_match(track.entry, cancel)
                .map_err(|_| "Could not review this playlist.")?;
            if review.confidence == Confidence::Exact
                && let Some(hit) = review.candidates.first()
                && reader.authorize(hit.item.id, revision, cancel).is_ok()
            {
                preview
                    .matches
                    .push(PlaylistSourceMatch::Local(track.entry, hit.item.id));
                preview.labels.push(format!(
                    "{} · {}",
                    track.item.title,
                    Provider::Local.label()
                ));
                continue;
            }
        }
        if grants.online {
            let (candidate, failures, has_youtube) = catalog_match(reader, &track, grants, cancel)?;
            preview.search_failures += failures;
            if let Some(id) = candidate {
                preview.matches.push(PlaylistSourceMatch::Online(
                    track.entry,
                    id.provider.key().into(),
                    id.locator,
                ));
                preview
                    .labels
                    .push(format!("{} · {}", track.item.title, id.provider.label()));
                continue;
            }
            preview.youtube_suggestions += usize::from(has_youtube);
        }
        preview.unresolved += 1;
    }
    if reader.revision().ok() != Some(revision) {
        return Err("Playlist or library changed. Run matching again.".into());
    }
    Ok(preview)
}

fn resolve_saved_audio(
    reader: &mut LibraryReader,
    track: &PlaylistTrack,
    grants: &Grants,
    cancel: &Cancellation,
) -> Result<crate::providers::OnlineSource, String> {
    let (key, locator) = track
        .online_source
        .as_ref()
        .ok_or("No online audio has been saved for this entry.")?;
    let provider = Provider::from_key(key)
        .filter(|p| p.capabilities().embedded)
        .ok_or("This source opens in a browser.")?;
    if !grants.online || !grants.enabled[provider as usize] {
        return Err("Enable the saved source's provider and network to play it.".into());
    }
    let metadata = reader
        .playlist_recording(track.entry)
        .map_err(|_| "Could not read the saved recording.")?;
    let mut context = candidate_context(reader, &metadata, grants, cancel);
    let candidate = Candidate {
        id: CandidateId {
            provider,
            locator: locator.clone(),
        },
        metadata: metadata.clone(),
        subtitle: String::new(),
        access: Availability::Embedded,
        local_item: None,
        link: None,
        confirmed: true,
        rating: Ranked::Unverified,
    };
    match with_provider(provider, |adapter| {
        adapter.resolve_playback(&candidate, &mut context)
    })? {
        Playback::Remote(source, _) => Ok(source),
        _ => Err("The saved source did not resolve to audio.".into()),
    }
}

fn queue_preview(
    reader: &mut LibraryReader,
    tracks: impl IntoIterator<Item = PlaylistTrack>,
    revision: LibraryRevision,
    queue_revision: u64,
    capacity: usize,
    action: LibraryAction,
    grants: &Grants,
    cancel: &Cancellation,
) -> Result<QueuePreview, String> {
    let mut sources = Vec::new();
    let mut skipped = 0;
    let mut first_error = None;
    for track in tracks {
        cancel.check().map_err(|_| "Playlist queue cancelled.")?;
        let local_download = (matches!(track.match_kind.as_str(), "local-copy" | "downloaded")
            && track.item.available && grants.enabled[Provider::Local as usize])
            .then(|| reader.authorize(track.item.id, revision, cancel).ok())
            .flatten();
        let source = local_download.map(PlaylistQueueSource::Local).map(Ok).unwrap_or_else(|| {
            resolve_saved_audio(reader, &track, grants, cancel).map(PlaylistQueueSource::Online)
        });
        let remote_error = match source {
            Ok(source) => {
                sources.push((track.item, source));
                if sources.len() > capacity {
                    return Err("The selected tracks do not fit in the queue. Free space or select fewer tracks.".into());
                }
                continue;
            }
            Err(error) if track.online_source.is_some() => Some(error),
            Err(_) => None,
        };
        if track.item.available
            && grants.enabled[Provider::Local as usize]
            && let Ok(authorized) = reader.authorize(track.item.id, revision, cancel)
        {
            sources.push((track.item, PlaylistQueueSource::Local(authorized)));
            if sources.len() > capacity {
                return Err("The selected tracks do not fit in the queue. Free space or select fewer tracks.".into());
            }
        } else {
            first_error = first_error.or(remote_error);
            skipped += 1;
        }
    }
    cancel.check().map_err(|_| "Playlist queue cancelled.")?;
    if reader.revision().ok() != Some(revision) {
        return Err("Playlist or library changed. Try adding the tracks again.".into());
    }
    if sources.is_empty() {
        return Err(first_error.unwrap_or_else(|| {
            "No selected playlist tracks are available. Use Match sources first.".into()
        }));
    }
    Ok(QueuePreview {
        queue_revision,
        sources,
        action,
        skipped,
    })
}

impl DiscoveryJobs {
    pub fn match_playlist(&mut self, playlist: PlaylistId, online: bool) -> Result<(), String> {
        if online && !self.network() {
            return Err("Enable the network in Sources before searching online.".into());
        }
        self.playlist_matches = None;
        self.start(move |database, _, mut grants, cancel| {
            grants.online = online;
            grants.own_catalog = Some(Default::default());
            // A browser result can never become a bulk audio match.
            for provider in [Provider::SoundCloud, Provider::YouTube, Provider::Https] {
                grants.enabled[provider as usize] = false;
            }
            let mut reader =
                LibraryReader::open(database).map_err(|_| "Could not open the library.")?;
            preview_matches(&mut reader, playlist, &grants, cancel).map(Update::PlaylistMatched)
        })
    }

    pub fn apply_playlist_matches(&mut self) -> Result<(), String> {
        let preview = self
            .playlist_matches
            .as_ref()
            .cloned()
            .ok_or("Preview matches first.")?;
        self.start(move |database, _, grants, cancel| {
            for choice in &preview.matches {
                if let PlaylistSourceMatch::Online(_, key, _) = choice
                    && !Provider::from_key(key)
                        .is_some_and(|p| grants.online && grants.enabled[p as usize])
                {
                    return Err("An online provider was disabled. Preview matches again.".into());
                }
            }
            let mut library = Library::open(database).map_err(|_| "Could not open the library.")?;
            library
                .apply_playlist_source_matches(
                    preview.playlist,
                    preview.revision,
                    &preview.matches,
                    cancel,
                )
                .map_err(|error| format!("Could not save matches ({error:?}). Preview again."))?;
            Ok(Update::PlaylistMatchesSaved(preview.matches.len()))
        })
    }

    pub fn queue_playlist(
        &mut self,
        playlist: PlaylistId,
        entries: Option<Vec<PlaylistEntryId>>,
        queue_revision: u64,
        capacity: usize,
        action: LibraryAction,
    ) -> Result<(), String> {
        self.start(move |database, _, mut grants, cancel| {
            let mut reader =
                LibraryReader::open(database).map_err(|_| "Could not open the library.")?;
            grants.own_catalog = Some(Default::default());
            let (_, revision, tracks) = reader
                .playlist_tracks(playlist)
                .map_err(|_| "Could not read this playlist.")?;
            let entries = entries.map(|entries| {
                entries
                    .into_iter()
                    .map(|entry| entry.0)
                    .collect::<HashSet<_>>()
            });
            let tracks = tracks.into_iter().filter(|track| {
                entries
                    .as_ref()
                    .is_none_or(|entries| entries.contains(&track.entry.0))
            });
            queue_preview(
                &mut reader,
                tracks,
                revision,
                queue_revision,
                capacity,
                action,
                &grants,
                cancel,
            )
            .map(Update::PlaylistQueued)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_library::{ImportResult, preview_playlist};

    #[test]
    fn imported_duplicates_can_be_matched_and_queued_with_a_saved_online_entry() {
        // Reuse the source test's private directory and generate owned audio.
        let dir = super::super::tests::Temp::new();
        let database = dir.0.join("library.db");
        let csv = dir.0.join("playlist.csv");
        let music = dir.0.join("music");
        std::fs::create_dir(&music).unwrap();
        std::fs::write(
            &csv,
            concat!(
                "Track Name,Artist Name(s),Album Name,Duration (ms)\n",
                "Local,Band,Album,2000\n",
                "Remote,Band,Album,2000\n",
                "Local,Band,Album,2000\n",
                "Local (Live),Band,Album,2000\n",
            ),
        )
        .unwrap();
        let cancel = Cancellation::default();
        let mut library = Library::open(&database).unwrap();
        let csv = preview_playlist(&csv, &cancel).unwrap();
        let ImportResult::Created(playlist) = library
            .import_playlist(&csv, "Mixed sources", false, &cancel)
            .unwrap()
        else {
            panic!("expected a new playlist")
        };
        let mut reader = library.reader().unwrap();
        let (_, _, entries) = reader.playlist_tracks(playlist).unwrap();
        let online = entries[1].entry;
        library
            .confirm_online_source(online, "https", "https://example.com/allowed.flac", &cancel)
            .unwrap();
        assert!(
            std::process::Command::new("ffmpeg")
                .args([
                    "-v",
                    "error",
                    "-nostdin",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=420:duration=2",
                    "-c:a",
                    "flac",
                    "-metadata",
                    "title=Local",
                    "-metadata",
                    "artist=Band",
                    "-metadata",
                    "album=Album",
                ])
                .arg(music.join("local.flac"))
                .status()
                .unwrap()
                .success()
        );
        let root = library.add_root(&music).unwrap();
        library.scan(root, &cancel, true, |_| {}).unwrap();

        let mut grants = Grants::default();
        let planned = preview_matches(&mut reader, playlist, &grants, &cancel).unwrap();
        assert_eq!(
            (planned.matches.len(), planned.kept, planned.unresolved),
            (2, 1, 1)
        );
        assert_ne!(planned.matches[0], planned.matches[1]);
        assert!(
            reader
                .playlist_tracks(playlist)
                .unwrap()
                .2
                .iter()
                .all(|track| !track.item.available)
        );

        let mut invalid = planned.matches.clone();
        invalid.push(PlaylistSourceMatch::Online(
            online,
            "archive".into(),
            "unexpected/item.flac".into(),
        ));
        assert!(
            library
                .apply_playlist_source_matches(playlist, planned.revision, &invalid, &cancel)
                .is_err()
        );
        assert!(
            reader
                .playlist_tracks(playlist)
                .unwrap()
                .2
                .iter()
                .all(|track| !track.item.available)
        );
        library
            .apply_playlist_source_matches(playlist, planned.revision, &planned.matches, &cancel)
            .unwrap();
        assert!(matches!(
            library.apply_playlist_source_matches(
                playlist,
                planned.revision,
                &planned.matches,
                &cancel
            ),
            Err(liteplayer_library::Error::StaleRevision)
        ));
        let (_, revision, entries) = reader.playlist_tracks(playlist).unwrap();
        assert_eq!(entries[0].item.id, entries[2].item.id);
        assert_ne!(entries[0].entry, entries[2].entry);
        assert_eq!(entries[1].online_source.as_ref().unwrap().0, "https");

        let offline = queue_preview(
            &mut reader,
            entries.clone(),
            revision,
            10,
            3,
            LibraryAction::Append,
            &grants,
            &cancel,
        )
        .unwrap();
        assert_eq!((offline.sources.len(), offline.skipped), (2, 2));
        grants.online = true;
        grants.update();
        let mixed = queue_preview(
            &mut reader,
            entries.clone(),
            revision,
            10,
            3,
            LibraryAction::PlayNext,
            &grants,
            &cancel,
        )
        .unwrap();
        assert_eq!(mixed.skipped, 1);
        assert_eq!(mixed.queue_revision, 10);
        assert!(matches!(
            mixed.sources.as_slice(),
            [
                (_, PlaylistQueueSource::Local(_)),
                (_, PlaylistQueueSource::Online(_)),
                (_, PlaylistQueueSource::Local(_)),
            ]
        ));
        assert!(
            queue_preview(
                &mut reader,
                entries,
                revision,
                10,
                2,
                LibraryAction::Append,
                &grants,
                &cancel
            )
            .is_err()
        );
    }
}
