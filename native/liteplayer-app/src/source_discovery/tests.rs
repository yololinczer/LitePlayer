use super::*;
use liteplayer_library::{ImportResult, preview_playlist};
use std::sync::atomic::{AtomicU64, Ordering};

static NEXT: AtomicU64 = AtomicU64::new(0);

pub(super) struct Temp(pub(super) PathBuf);

impl Temp {
    pub(super) fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "liteplayer-discovery-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&path).unwrap();
        Self(path)
    }
}

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn offline_by_default_provider_revocation_and_session_only_urls() {
    let mut grants = Grants::default();
    assert!(!grants.online);
    assert!(grants.permissions.iter().all(Option::is_none));
    grants.online = true;
    grants.update();
    let https = grants.permissions[Provider::Https as usize]
        .clone()
        .unwrap();
    let youtube = grants.permissions[Provider::YouTube as usize]
        .clone()
        .unwrap();
    grants.enabled[Provider::Https as usize] = false;
    grants.update();
    assert!(!https.allowed());
    assert!(youtube.allowed());
    grants.online = false;
    grants.update();
    assert!(!youtube.allowed());
    assert!(!durable_https("https://example.com/file.mp3?token=abc"));
    assert!(durable_https("https://example.com/file.mp3"));
}

#[test]
fn provider_preferences_survive_but_the_network_grant_does_not() {
    let dir = Temp::new();
    let database = dir.0.join("library.db");
    let mut discovery = DiscoveryJobs::new(database.clone());
    discovery.set_network(true);
    discovery.toggle_provider(Provider::YouTube as usize).unwrap();
    assert_eq!(discovery.preferred(), Provider::YtDlp);
    discovery.cycle_preferred().unwrap();
    discovery.set_server("https://example.com/catalog.json").unwrap();
    drop(discovery);
    let discovery = DiscoveryJobs::new(database);
    assert!(!discovery.network());
    assert_eq!(discovery.preferred(), Provider::Local);
    assert!(!discovery.enabled()[Provider::YouTube as usize]);
    assert_eq!(discovery.server(), "https://example.com/catalog.json");
}

#[test]
fn ranking_checks_all_credits_duration_and_versions() {
    let track = RecordingMetadata {
        title: "Song".into(),
        artists: vec!["Artist".into(), "Guest".into()],
        isrc: Some("USABC2400001".into()),
        duration_ms: Some(120_000),
        ..Default::default()
    };
    assert_eq!(rank(&track, &track), Ranked::Exact);
    for different in [
        "Song (Live)",
        "Song (Example Remix)",
        "Song (Cover)",
        "Song (Sped Up)",
    ] {
        assert_eq!(
            rank(
                &track,
                &RecordingMetadata {
                    title: different.into(),
                    ..track.clone()
                }
            ),
            Ranked::Different
        );
    }
    assert_eq!(
        rank(
            &track,
            &RecordingMetadata {
                artists: vec!["Artist".into()],
                ..track.clone()
            }
        ),
        Ranked::Review
    );
    assert_eq!(
        rank(
            &track,
            &RecordingMetadata {
                duration_ms: Some(200_000),
                ..track.clone()
            }
        ),
        Ranked::Review
    );
}

#[test]
#[ignore = "set LITEPLAYER_DISCOVERY_CSV and optionally LITEPLAYER_DISCOVERY_MUSIC"]
fn playlist_discovery_audit() {
    let dir = Temp::new();
    let mut library = Library::open(dir.0.join("library.db")).unwrap();
    let cancel = Cancellation::default();
    if let Some(root) = std::env::var_os("LITEPLAYER_DISCOVERY_MUSIC") {
        let root = library.add_root(PathBuf::from(root)).unwrap();
        library.scan(root, &cancel, true, |_| {}).unwrap();
    }
    let csv = PathBuf::from(std::env::var_os("LITEPLAYER_DISCOVERY_CSV").unwrap());
    let preview = preview_playlist(&csv, &cancel).unwrap();
    let ImportResult::Created(playlist) = library
        .import_playlist(&preview, "Offline audit", false, &cancel)
        .unwrap()
    else {
        panic!("expected new playlist");
    };
    let mut reader = library.reader().unwrap();
    let tracks = reader.playlist_tracks(playlist).unwrap().2;
    assert_eq!(tracks.len(), preview.len());
    let grants = Grants::default();
    let run = |tracks: &[liteplayer_library::PlaylistTrack], reader: &mut LibraryReader| {
        let mut counts = [0usize; 7];
        for track in tracks {
            let results = discover(
                reader,
                Some(track.entry),
                None,
                &grants,
                &cancel,
                SearchMode {
                    local: true,
                    catalogs: false,
                },
            )
            .unwrap();
            counts[0] += usize::from(!results.candidates.is_empty());
            counts[1] += results.candidates.len();
            counts[2] += usize::from(
                results
                    .candidates
                    .iter()
                    .any(|item| item.rating == Ranked::Exact),
            );
            for candidate in &results.candidates {
                if candidate.rating == Ranked::Different {
                    counts[4] += 1;
                }
                if !candidate.playable() {
                    continue;
                }
                let review = reader.review_match(track.entry, &cancel).unwrap();
                let mut context = ProviderContext {
                    reader,
                    review: Some(&review),
                    metadata: None,
                    query: None,
                    url: None,
                    grants: &grants,
                    cancel: &cancel,
                };
                if Local.resolve_playback(candidate, &mut context).is_ok() {
                    counts[3] += 1;
                }
            }
            counts[5] += usize::from(track.match_kind == "exact");
            counts[6] += usize::from(!track.item.available);
        }
        eprintln!(
            "rows={} with_candidates={} candidates={} exact_metadata_rows={} authorized_candidates={} version_conflicts={} inherited_exact_rows={} unavailable_rows={}",
            tracks.len(),
            counts[0],
            counts[1],
            counts[2],
            counts[3],
            counts[4],
            counts[5],
            counts[6]
        );
    };
    eprintln!(
        "catalog_items={} csv_duplicates={} incomplete={} import_issues={}",
        library.count().unwrap(),
        preview.duplicates,
        preview.incomplete,
        preview.issue_count
    );
    run(&tracks[..tracks.len().min(40)], &mut reader);
    run(&tracks, &mut reader);
    library.integrity_check().unwrap();
}

#[test]
#[ignore = "sends playlist metadata to the explicitly selected online catalogs"]
fn playlist_online_coverage_audit() {
    let csv = PathBuf::from(std::env::var_os("LITEPLAYER_DISCOVERY_CSV").unwrap());
    let selection = std::env::var("LITEPLAYER_DISCOVERY_CATALOGS")
        .expect("Select archive, own-server, or archive,own-server explicitly");
    let mut grants = Grants {
        online: true,
        enabled: [false; Provider::COUNT],
        ..Grants::default()
    };
    for key in selection.split(',') {
        let provider = match Provider::from_key(key.trim()) {
            Some(provider @ (Provider::Archive | Provider::OwnServer)) => provider,
            _ => panic!("Only archive and own-server support embedded audio in this audit"),
        };
        grants.enabled[provider as usize] = true;
    }
    let provider_count = grants.enabled.iter().filter(|&&enabled| enabled).count();
    if grants.enabled[Provider::OwnServer as usize] {
        grants.server = Some(
            std::env::var("LITEPLAYER_DISCOVERY_SERVER")
                .ok()
                .and_then(|url| catalog_url(&url))
                .expect("Set LITEPLAYER_DISCOVERY_SERVER to a stable public HTTPS catalog URL"),
        );
    }
    grants.update();

    let dir = Temp::new();
    let mut library = Library::open(dir.0.join("library.db")).unwrap();
    let cancel = Cancellation::default();
    let preview = preview_playlist(&csv, &cancel).unwrap();
    let ImportResult::Created(playlist) = library
        .import_playlist(&preview, "Coverage audit", false, &cancel)
        .unwrap()
    else {
        panic!("expected new playlist");
    };
    let mut reader = library.reader().unwrap();
    let tracks = reader.playlist_tracks(playlist).unwrap().2;
    let limit = std::env::var("LITEPLAYER_DISCOVERY_LIMIT").map_or(tracks.len(), |value| {
        value.parse::<usize>().expect("Use a positive row limit")
    });
    assert!(limit > 0 && !tracks.is_empty(), "The audit needs at least one row");

    let mut rows = 0;
    let mut with_candidates = 0;
    let mut exact_metadata = 0;
    let mut verified = 0;
    let mut search_errors = 0;
    let mut probe_errors = 0;
    for track in tracks.into_iter().take(limit) {
        let mode = SearchMode {
            local: false,
            catalogs: true,
        };
        let results = discover(&mut reader, Some(track.entry), None, &grants, &cancel, mode).unwrap();
        assert!(
            rows != 0 || results.notes.len() < provider_count,
            "All selected catalogs failed: {:?}", results.notes
        );
        rows += 1;
        search_errors += results.notes.len();
        with_candidates += usize::from(!results.candidates.is_empty());
        let mut exact = results
            .candidates
            .iter()
            .filter(|candidate| candidate.rating == Ranked::Exact)
            .peekable();
        exact_metadata += usize::from(exact.peek().is_some());
        let metadata = reader.playlist_recording(track.entry).unwrap();
        let context = ProviderContext {
            reader: &mut reader,
            metadata: Some(&metadata),
            review: None,
            query: None,
            url: None,
            grants: &grants,
            cancel: &cancel,
        };
        for candidate in exact {
            match with_provider(candidate.id.provider, |adapter| {
                adapter.get_metadata(&candidate.id, &context)
            }) {
                Ok(checked)
                    if checked.playable() && rank(&metadata, &checked.metadata) == Ranked::Exact =>
                {
                    verified += 1;
                    break;
                }
                Ok(_) => {}
                Err(_) => probe_errors += 1,
            }
        }
    }
    eprintln!("rows={rows} with_candidates={with_candidates} exact_metadata_rows={exact_metadata} verified_exact_audio_rows={verified} catalog_search_errors={search_errors} audio_probe_errors={probe_errors}");
    library.integrity_check().unwrap();
}

/// Stage 1 live check: `cargo test -p liteplayer-app -- --ignored live_youtube`.
/// Resolves a public video through the system yt-dlp, as the queue does when
/// a stale link is played. Needs network access, yt-dlp and node.
#[test]
#[ignore = "live: needs network, yt-dlp and node"]
fn live_youtube_link_refresh_resolves_a_fresh_stream_and_honours_the_slot() {
    let slot = NetworkSlot::default();
    let cancel = Cancellation::default();
    // Off: no permission in the slot, no yt-dlp run.
    assert!(refresh_youtube_link("jNQXAC9IVRw", &slot, &cancel).unwrap_err().contains("Turn on"));
    slot.set(Some(NetworkPermission::default()));
    let started = std::time::Instant::now();
    let source = refresh_youtube_link("jNQXAC9IVRw", &slot, &cancel).unwrap();
    let link = source.youtube.clone().expect("a YouTube link keeps its video ID");
    assert_eq!(link.video_id, "jNQXAC9IVRw");
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    assert!(link.fresh(now), "a just-resolved link is fresh: {link:?}");
    assert!(source.request.permitted());
    eprintln!(
        "live refresh: {:?}, expires in {} min",
        started.elapsed(),
        link.expires.unwrap().saturating_sub(now) / 60
    );
    // Revoking the provider's grant revokes the refreshed request too.
    slot.set(None);
    assert!(!source.request.permitted());
    // A cancelled refresh stops before or during yt-dlp.
    let cancelled = Cancellation::default();
    cancelled.cancel();
    slot.set(Some(NetworkPermission::default()));
    assert!(refresh_youtube_link("jNQXAC9IVRw", &slot, &cancelled).is_err());
}
