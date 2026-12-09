use super::{
    audio_catalogs::{AudioCatalog, CatalogFile},
    playlist::candidate_context,
    *,
};
use liteplayer_http::{AuthorizedRemoteRequest, HttpSourceRequest, RemoteAccessPolicy};
use liteplayer_library::{PlaylistId, PlaylistTrack, RootId};
use std::{
    collections::HashMap,
    fs,
    io::{self, Write},
    os::unix::fs::DirBuilderExt,
    sync::mpsc::{self, Sender},
};
use url::Url;

pub(crate) struct Progress {
    pub index: usize,
    pub total: usize,
    pub title: String,
}

pub(crate) struct DownloadReport {
    pub folder: PathBuf,
    pub downloaded: usize,
    pub already_downloaded: usize,
    pub remaining: usize,
    pub local: usize,
    pub unavailable: usize,
    pub failed: usize,
    pub cancelled: bool,
    pub first_error: Option<String>,
}

fn download_folder(database: &Path) -> PathBuf {
    database.with_file_name("playlist-downloads")
}

#[derive(Default)]
pub(crate) struct DownloadState {
    pub downloaded: usize,
    pub local: usize,
    pub missing: usize,
}

struct SavedDownloads {
    folder: PathBuf,
    files: HashMap<i64, Option<PathBuf>>,
}

impl SavedDownloads {
    fn read(database: &Path) -> io::Result<Self> {
        let folder = download_folder(database);
        let mut files = HashMap::new();
        let entries = match fs::symlink_metadata(&folder) {
            Ok(meta) if meta.is_dir() => Some(fs::read_dir(&folder)?),
            Ok(_) => return Err(io::Error::other("Invalid playlist download folder")),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => return Err(error),
        };
        for entry in entries.into_iter().flatten() {
            let entry = entry?;
            let name = entry.file_name();
            let Some(recording) = name.to_str().and_then(|name| {
                let (id, filename) = name.split_once(" - ")?;
                let (_, extension) = filename.rsplit_once('.')?;
                matches!(extension, "mp3" | "flac" | "m4a" | "mp4" | "aac")
                    .then(|| id.parse::<i64>().ok())
                    .flatten()
            }) else {
                continue;
            };
            let credit = folder.join(format!("{}.license.txt", name.to_string_lossy()));
            if entry.file_type()?.is_file()
                && credit.symlink_metadata().is_ok_and(|meta| meta.is_file())
            {
                // Multiple files for one recording need an explicit choice.
                files
                    .entry(recording)
                    .and_modify(|found| *found = None)
                    .or_insert_with(|| Some(PathBuf::from(name)));
            }
        }
        Ok(Self { folder, files })
    }

    fn restore(
        &self,
        library: &mut Library,
        playlist: PlaylistId,
        cancel: &Cancellation,
    ) -> liteplayer_library::Result<()> {
        if self.files.is_empty() {
            return Ok(());
        }
        let mut reader = library.reader()?;
        let (_, _, tracks) = reader.playlist_tracks(playlist)?;
        let mut root = None;
        let mut recovered = HashMap::<_, Option<ItemId>>::new();
        for track in &tracks {
            cancel.check()?;
            let Some(recording) = track.recording else {
                continue;
            };
            let Some(Some(name)) = self.files.get(&recording) else {
                continue;
            };
            let revision = reader.revision()?;
            let known = track
                .item
                .available
                .then(|| reader.resolve(track.item.id, revision).ok())
                .flatten();
            let item = if let Some(known) = known {
                if known.path != self.folder.join(name) {
                    continue;
                }
                known.item
            } else {
                let root = match root {
                    Some(root) => root,
                    None => {
                        let current = library.registered_root(&self.folder)?;
                        let id = current.map_or_else(|| library.add_root(&self.folder), Ok)?;
                        if library
                            .unavailable_roots()?
                            .iter()
                            .any(|(root, _)| *root == id)
                        {
                            library.scan(id, cancel, false, |_| {})?;
                        }
                        root = Some(id);
                        id
                    }
                };
                match library.index_audio(root, name, cancel) {
                    Ok(item) => item,
                    Err(liteplayer_library::Error::Unsupported) => continue,
                    Err(error) => return Err(error),
                }
            };
            if track.match_kind != "downloaded" || track.item.id != item {
                library.attach_playlist_audio(
                    playlist,
                    &[(track.entry, recording, track.item.id)],
                    item,
                    true,
                )?;
            }
            let metadata = reader.playlist_recording(track.entry)?;
            if reliable_identity(&metadata) {
                recovered
                    .entry((metadata, track.online_source.clone()))
                    .and_modify(|previous| {
                        if *previous != Some(item) {
                            *previous = None;
                        }
                    })
                    .or_insert(Some(item));
            }
        }
        if !recovered.is_empty() {
            // 0.4.2 used one filename for repeated imported occurrences.
            let (_, _, tracks) = reader.playlist_tracks(playlist)?;
            for track in tracks {
                cancel.check()?;
                let Some(recording) = track.recording else {
                    continue;
                };
                if track.match_kind == "downloaded" || self.files.contains_key(&recording) {
                    continue;
                }
                let metadata = reader.playlist_recording(track.entry)?;
                let Some(Some(item)) = recovered.get(&(metadata, track.online_source.clone()))
                else {
                    continue;
                };
                if !track.item.available || track.item.id == *item {
                    library.attach_playlist_audio(
                        playlist,
                        &[(track.entry, recording, track.item.id)],
                        *item,
                        true,
                    )?;
                }
            }
        }
        Ok(())
    }
}

pub(crate) fn restore_saved_downloads(
    database: &Path,
    library: &mut Library,
    cancel: &Cancellation,
) -> liteplayer_library::Result<()> {
    let saved = SavedDownloads::read(database)?;
    if !saved.files.is_empty() {
        for playlist in library.reader()?.playlists()? {
            saved.restore(library, playlist.id, cancel)?;
        }
    }
    Ok(())
}

fn reliable_identity(metadata: &RecordingMetadata) -> bool {
    metadata.isrc.is_some() || (!metadata.artists.is_empty() && metadata.duration_ms.is_some())
}

fn inspect_playlist(
    database: &Path,
    playlist: PlaylistId,
    cancel: &Cancellation,
) -> Result<DownloadState, String> {
    let saved = SavedDownloads::read(database).map_err(|error| error.to_string())?;
    if !saved.files.is_empty() {
        let mut library = Library::open(database).map_err(|_| "Could not open the library.")?;
        saved
            .restore(&mut library, playlist, cancel)
            .map_err(|error| format!("Could not restore saved downloads. {error:?}"))?;
    }
    let mut reader = LibraryReader::open(database).map_err(|_| "Could not open the library.")?;
    let (_, revision, tracks) = reader
        .playlist_tracks(playlist)
        .map_err(|_| "Could not read this playlist.")?;
    download_state(&mut reader, revision, tracks, cancel)
}

fn download_state(
    reader: &mut LibraryReader,
    revision: LibraryRevision,
    tracks: Vec<PlaylistTrack>,
    cancel: &Cancellation,
) -> Result<DownloadState, String> {
    let mut state = DownloadState::default();
    let mut availability = HashMap::new();
    for track in tracks {
        cancel
            .check()
            .map_err(|_| "Checking downloads cancelled.")?;
        if !track.item.available
            || !*availability
                .entry(track.item.id)
                .or_insert_with(|| reader.resolve(track.item.id, revision).is_ok())
        {
            state.missing += 1;
        } else if track.match_kind == "downloaded" {
            state.downloaded += 1;
        } else {
            state.local += 1;
        }
    }
    Ok(state)
}

fn downloadable(
    track: &PlaylistTrack,
    metadata: &RecordingMetadata,
    context: &ProviderContext<'_>,
) -> Result<Option<CatalogFile>, String> {
    let allowed = |provider: Provider| {
        provider.capabilities().download
            && context.grants.enabled[provider as usize]
            && (provider != Provider::OwnServer || context.grants.server.is_some())
    };
    let mut first_error = None;
    if let Some((key, locator)) = &track.online_source
        && let Some(provider) = Provider::from_key(key).filter(|p| allowed(*p))
    {
        let id = CandidateId {
            provider,
            locator: locator.clone(),
        };
        match AudioCatalog(provider).files(&id, context) {
            Ok(file) if file.download.is_some() => return Ok(Some(file)),
            Ok(_) => {}
            Err(error) => {
                first_error = Some(error);
            }
        }
    }
    for provider in [Provider::OwnServer, Provider::Archive]
        .into_iter()
        .filter(|p| allowed(*p))
    {
        let catalog = AudioCatalog(provider);
        let candidates = match catalog.search(context) {
            Ok(results) => results,
            Err(error) => {
                first_error.get_or_insert(error);
                continue;
            }
        };
        // Multiple copies of the same title can be different recordings.
        let mut exact = candidates
            .into_iter()
            .filter(|candidate| candidate.rating == Ranked::Exact);
        let Some(candidate) = exact.next() else {
            continue;
        };
        if exact.next().is_some() {
            continue;
        }
        match catalog.files(&candidate.id, context) {
            Ok(file)
                if file.download.is_some()
                    && catalogs::catalog_rank(metadata, &file.candidate) == Ranked::Exact =>
            {
                return Ok(Some(file));
            }
            Ok(_) => {}
            Err(error) => {
                first_error.get_or_insert(error);
            }
        }
    }
    first_error.map_or(Ok(None), Err)
}

fn destination_name(recording: i64, file: &CatalogFile) -> Option<String> {
    let url = Url::parse(&file.url).ok()?;
    let (_, extension) = url.path_segments()?.next_back()?.rsplit_once('.')?;
    let extension = extension.to_ascii_lowercase();
    if !matches!(extension.as_str(), "mp3" | "flac" | "m4a" | "mp4" | "aac") {
        return None;
    }
    let title: String = file
        .candidate
        .metadata
        .title
        .chars()
        .take(32)
        .map(|c| {
            if c.is_alphanumeric() || c == ' ' || c == '-' {
                c
            } else {
                '_'
            }
        })
        .collect();
    Some(format!("{recording} - {}.{extension}", title.trim()))
}

struct DownloadStage(PathBuf);

impl DownloadStage {
    fn create(folder: &Path) -> io::Result<Self> {
        loop {
            let path = folder.join(format!(".download-{:016x}", fastrand::u64(..)));
            match fs::DirBuilder::new().mode(0o700).create(&path) {
                Ok(()) => return Ok(Self(path)),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error),
            }
        }
    }

    fn publish(&self, name: &str, path: &Path) -> io::Result<bool> {
        match fs::hard_link(self.0.join(name), path) {
            Ok(()) => Ok(true),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => Ok(false),
            Err(error) => Err(error),
        }
    }
}

impl Drop for DownloadStage {
    fn drop(&mut self) {
        let _ = fs::remove_file(self.0.join("audio"));
        let _ = fs::remove_file(self.0.join("attribution"));
        let _ = fs::remove_dir(&self.0);
    }
}

fn save_audio(
    library: &mut Library,
    root: RootId,
    folder: &Path,
    recording: i64,
    file: CatalogFile,
    grants: &Grants,
    cancel: &Cancellation,
) -> Result<(ItemId, bool), String> {
    let name = destination_name(recording, &file)
        .ok_or("The catalog file has no supported audio extension.")?;
    let target = folder.join(&name);
    if target.symlink_metadata().is_ok() {
        return library
            .index_audio(root, Path::new(&name), cancel)
            .map(|item| (item, false))
            .map_err(|_| "An existing download could not be read. Its file was kept.".into());
    }
    let provider = file.candidate.id.provider;
    let permission = grants.permissions[provider as usize]
        .clone()
        .ok_or("Download provider is disabled.")?;
    let policy = if provider == Provider::Archive {
        RemoteAccessPolicy::InternetArchive
    } else {
        RemoteAccessPolicy::TrustedHttpsOrigin
    };
    let request = HttpSourceRequest::new(&file.url)
        .and_then(|request| AuthorizedRemoteRequest::new(request, policy))
        .and_then(|request| request.with_permission(permission.clone()))
        .map_err(|_| "The catalog provided an invalid audio URL.")?;
    let stage = DownloadStage::create(folder)
        .map_err(|error| format!("Could not create the download staging folder. {error}"))?;
    let mut staged = fs::File::create_new(stage.0.join("audio"))
        .map_err(|error| format!("Could not create the download file. {error}"))?;
    let interrupt = cancel.clone();
    liteplayer_http::copy_audio(&request, &mut staged, move || interrupt.cancelled())
        .map_err(|error| format!("{} download failed. {error}", provider.label()))?;
    staged
        .sync_all()
        .map_err(|error| format!("Could not save downloaded audio. {error}"))?;
    if !permission.allowed() || cancel.cancelled() {
        return Err("Download cancelled.".into());
    }
    let mut credit = fs::File::create_new(stage.0.join("attribution"))
        .map_err(|error| format!("Could not save download attribution. {error}"))?;
    writeln!(
        credit,
        "{}\n{}\n{}\n{}",
        file.candidate.metadata.title,
        file.candidate.metadata.artists.join(", "),
        file.candidate.link.as_deref().unwrap_or(&file.url),
        file.download.as_deref().unwrap_or_default()
    )
    .map_err(|error| format!("Could not save download attribution. {error}"))?;
    finish_audio(library, root, folder, &name, stage, cancel)
}

fn finish_audio(
    library: &mut Library,
    root: RootId,
    folder: &Path,
    name: &str,
    stage: DownloadStage,
    cancel: &Cancellation,
) -> Result<(ItemId, bool), String> {
    let credit_path = folder.join(format!("{name}.license.txt"));
    let target = folder.join(name);
    stage
        .publish("attribution", &credit_path)
        .map_err(|error| format!("Could not publish download attribution. {error}"))?;
    let published = stage
        .publish("audio", &target)
        .map_err(|error| format!("Could not publish downloaded audio. {error}"))?;
    // Unlink the staging hard link before the library records file ctime.
    drop(stage);
    match library.index_audio(root, Path::new(name), cancel) {
        Ok(item) => Ok((item, published)),
        Err(liteplayer_library::Error::Unsupported) if published => {
            let _ = fs::remove_file(target);
            let _ = fs::remove_file(credit_path);
            Err("The downloaded file has an unsupported audio format.".into())
        }
        Err(error) => Err(format!("Could not index the downloaded file. {error:?}")),
    }
}

fn playlist_entries<'a>(
    tracks: impl Iterator<Item = &'a PlaylistTrack>,
) -> Vec<(PlaylistEntryId, i64, ItemId)> {
    tracks
        .filter_map(|track| Some((track.entry, track.recording?, track.item.id)))
        .collect()
}

fn run(
    database: &Path,
    playlist: PlaylistId,
    grants: &Grants,
    cancel: &Cancellation,
    progress: &Sender<Progress>,
) -> Result<DownloadReport, String> {
    let state = inspect_playlist(database, playlist, cancel)?;
    let mut reader = LibraryReader::open(database).map_err(|_| "Could not open the library.")?;
    let (_, revision, tracks) = reader
        .playlist_tracks(playlist)
        .map_err(|_| "Could not read this playlist.")?;
    let folder = download_folder(database);
    let mut report = DownloadReport {
        folder: folder.clone(),
        downloaded: 0,
        already_downloaded: 0,
        remaining: state.missing,
        local: 0,
        unavailable: 0,
        failed: 0,
        cancelled: false,
        first_error: None,
    };
    if state.missing == 0 {
        report.already_downloaded = state.downloaded;
        report.local = state.local;
        return Ok(report);
    }
    let mut groups = Vec::<(RecordingMetadata, Vec<PlaylistTrack>)>::new();
    let mut positions = HashMap::new();
    for track in tracks {
        cancel.check().map_err(|_| "Download cancelled.")?;
        if let Some(recording) = track.recording {
            let metadata = reader
                .playlist_recording(track.entry)
                .map_err(|_| "The playlist changed. Try downloading again.")?;
            let weak = !reliable_identity(&metadata);
            let key = (
                metadata.clone(),
                track.online_source.clone(),
                weak.then_some(recording),
            );
            let index = *positions.entry(key).or_insert_with(|| {
                let index = groups.len();
                groups.push((metadata, Vec::new()));
                index
            });
            groups[index].1.push(track);
        } else if track.item.available {
            report.local += 1;
        } else {
            report.unavailable += 1;
        }
    }

    let mut destination = None;
    let total = groups.len();
    for (index, (metadata, tracks)) in groups.into_iter().enumerate() {
        if cancel.cancelled() {
            break;
        }
        let track = &tracks[0];
        let _ = progress.send(Progress {
            index: index + 1,
            total,
            title: track.item.title.clone(),
        });
        let current_rev = reader.revision().unwrap_or(revision);
        let existing = tracks
            .iter()
            .find(|track| {
                track.item.available && reader.authorize(track.item.id, current_rev, cancel).is_ok()
            })
            .map(|track| (track.item.id, track.match_kind == "downloaded"));
        let found = existing.or_else(|| {
            let review = reader.review_match(track.entry, cancel).ok()?;
            let candidate = review.candidates.first()?;
            (review.confidence == Confidence::Exact)
                .then(|| {
                    reader
                        .authorize(candidate.item.id, review.revision, cancel)
                        .ok()
                })
                .flatten()
                .map(|source| {
                    (
                        candidate.item.id,
                        source.candidate().path.starts_with(&folder),
                    )
                })
        });
        if let Some((item, downloaded)) = found {
            if downloaded {
                report.already_downloaded += tracks.len();
            } else {
                report.local += tracks.len();
            }
            let entries = playlist_entries(tracks.iter().filter(|track| !track.item.available));
            if !entries.is_empty() {
                let attached = Library::open(database).and_then(|mut library| {
                    library.attach_playlist_audio(playlist, &entries, item, downloaded)
                });
                if attached.is_err() {
                    report.failed += 1;
                    report.first_error.get_or_insert(
                        "Could not attach an existing local file to the playlist.".into(),
                    );
                }
            }
            continue;
        }
        let outcome = (|| {
            let context = candidate_context(&mut reader, &metadata, grants, cancel);
            let Some(file) = downloadable(track, &metadata, &context)? else {
                return Ok(None);
            };
            cancel.check().map_err(|_| "Download cancelled.")?;
            if destination.is_none() {
                fs::DirBuilder::new()
                    .mode(0o700)
                    .recursive(true)
                    .create(&folder)
                    .map_err(|error| format!("Could not create playlist downloads. {error}"))?;
                if !folder.symlink_metadata().is_ok_and(|meta| meta.is_dir()) {
                    return Err("The download folder is unavailable.".into());
                }
                let mut library = Library::open(database)
                    .map_err(|_| "Could not open the library for downloads.")?;
                let registered = library
                    .registered_root(&folder)
                    .map_err(|_| "Could not find the download folder in the library.")?;
                let root = registered
                    .map_or_else(|| library.add_root(&folder), Ok)
                    .map_err(|_| "Could not register the download folder.")?;
                destination = Some((library, root));
            }
            let (library, root) = destination.as_mut().expect("download folder initialized");
            let recording = track
                .recording
                .ok_or("The playlist entry has no imported recording.")?;
            let (item, transferred) =
                save_audio(library, *root, &folder, recording, file, grants, cancel)?;
            let attached = library
                .attach_playlist_audio(playlist, &playlist_entries(tracks.iter()), item, true)
                .map_err(|_| "The file was saved. Could not attach it to the playlist.")?;
            if attached == 0 {
                return Err("The file was saved, but the playlist changed. Reopen it to reload saved files.".into());
            }
            Ok(Some(transferred))
        })();
        match outcome {
            Ok(Some(true)) => report.downloaded += 1,
            Ok(Some(false)) => report.already_downloaded += tracks.len(),
            Ok(None) => report.unavailable += tracks.len(),
            Err(_) if cancel.cancelled() => break,
            Err(error) => {
                report.failed += 1;
                report.first_error.get_or_insert(error);
            }
        }
    }
    report.cancelled = cancel.cancelled();
    let (_, revision, tracks) = reader
        .playlist_tracks(playlist)
        .map_err(|_| "Could not refresh the playlist.")?;
    report.remaining =
        download_state(&mut reader, revision, tracks, &Cancellation::default())?.missing;
    Ok(report)
}

impl DiscoveryJobs {
    pub fn check_playlist_downloads(&mut self, playlist: PlaylistId) -> Result<(), String> {
        self.start(move |database, _, _, cancel| {
            inspect_playlist(database, playlist, cancel).map(Update::PlaylistDownloadChecked)
        })
    }

    pub fn download_playlist(&mut self, playlist: PlaylistId) -> Result<(), String> {
        if !self.network() {
            return Err("Enable the network to download playlist tracks.".into());
        }
        let (sender, receiver) = mpsc::channel();
        self.start(move |database, _, mut grants, cancel| {
            grants.own_catalog = Some(Default::default());
            run(database, playlist, &grants, cancel, &sender).map(Update::PlaylistDownloaded)
        })?;
        self.download_progress = Some(receiver);
        Ok(())
    }

    pub fn stop_download(&self) {
        self.cancel();
    }

    pub fn download_progress(&self) -> Option<Progress> {
        self.download_progress.as_ref()?.try_iter().last()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_library::{ImportResult, preview_playlist};
    use serde_json::json;

    fn song(path: &Path, title: &str) {
        assert!(
            std::process::Command::new("ffmpeg")
                .args([
                    "-v",
                    "error",
                    "-nostdin",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=duration=2",
                    "-c:a",
                    "flac",
                    "-metadata",
                    "artist=Band",
                    "-metadata",
                    "album=Album"
                ])
                .arg("-metadata")
                .arg(format!("title={title}"))
                .args(["-f", "flac"])
                .arg(path)
                .status()
                .unwrap()
                .success()
        );
    }

    #[test]
    fn playlist_download_skips_local_audio_and_attaches_one_file_to_repeated_entries() {
        let temp = super::super::tests::Temp::new();
        let database = temp.0.join("library.db");
        let local = temp.0.join("music");
        let folder = download_folder(&database);
        fs::create_dir(&local).unwrap();
        fs::create_dir(&folder).unwrap();
        song(&local.join("local.flac"), "Local");
        let mut library = Library::open(&database).unwrap();
        let root = library.add_root(&local).unwrap();
        let cancel = Cancellation::default();
        library.scan(root, &cancel, true, |_| {}).unwrap();
        let csv = temp.0.join("playlist.csv");
        fs::write(&csv, "Track Name,Artist Name(s),Album Name,Duration (ms)\nLocal,Band,Album,2000\nRemote,Band,Album,2000\nRemote,Band,Album,2000\nPreview,Band,Album,2000\n").unwrap();
        let preview = preview_playlist(&csv, &cancel).unwrap();
        let ImportResult::Created(playlist) = library
            .import_playlist(&preview, "Playlist", false, &cancel)
            .unwrap()
        else {
            panic!("playlist was not created");
        };
        let mut reader = library.reader().unwrap();
        let pending = reader.playlist_tracks(playlist).unwrap().2;
        assert!(pending[0].item.available);
        assert!(!pending[1].item.available);
        assert_ne!(pending[1].recording, pending[2].recording);

        let data = json!({"tracks":[
            {"id":"remote","title":"Remote","artists":["Band"],"album":"Album","duration_ms":2000,
             "playback_allowed":true,"download_allowed":true,"audio_url":"https://example.com/remote.flac"},
            {"id":"preview","title":"Preview","artists":["Band"],"album":"Album","duration_ms":2000,
             "playback_allowed":true,"audio_url":"https://example.com/preview.flac"}
        ]});
        let grants = Grants {
            online: true,
            server: Some("https://example.com/catalog.json".into()),
            own_catalog: Some(Arc::new(OnceLock::from(Ok(Arc::new(data))))),
            ..Grants::default()
        };
        let mut grants = grants;
        grants.enabled[Provider::Archive as usize] = false;
        grants.update();
        // Reproduce 0.4.2 indexing the file before the staging link was unlinked.
        let root = library.add_root(&folder).unwrap();
        let name = format!("{} - Remote.flac", pending[1].recording.unwrap());
        let target = folder.join(&name);
        let stage = DownloadStage::create(&folder).unwrap();
        song(&stage.0.join("audio"), "Remote");
        assert!(stage.publish("audio", &target).unwrap());
        fs::write(
            folder.join(format!("{name}.license.txt")),
            "test attribution",
        )
        .unwrap();
        let stale = library
            .index_audio(root, Path::new(&name), &cancel)
            .unwrap();
        assert_eq!(
            library
                .attach_playlist_audio(
                    playlist,
                    &playlist_entries(pending[1..2].iter()),
                    stale,
                    false
                )
                .unwrap(),
            1
        );
        drop(stage);
        assert!(
            reader
                .authorize(stale, reader.revision().unwrap(), &cancel)
                .is_err()
        );

        // Startup recovery has no provider grant and repairs both occurrences.
        restore_saved_downloads(&database, &mut library, &cancel).unwrap();
        let state = inspect_playlist(&database, playlist, &cancel).unwrap();
        assert_eq!((state.downloaded, state.local, state.missing), (2, 1, 1));
        let (sender, _receiver) = mpsc::channel();
        let report = run(&database, playlist, &grants, &cancel, &sender).unwrap();
        assert_eq!(
            (
                report.downloaded,
                report.already_downloaded,
                report.local,
                report.unavailable,
                report.failed
            ),
            (0, 2, 1, 1, 0)
        );
        let (_, revision, entries) = reader.playlist_tracks(playlist).unwrap();
        assert_eq!(entries[1].item.id, entries[2].item.id);
        assert_eq!(entries[1].match_kind, "downloaded");
        assert!(
            reader
                .authorize(entries[1].item.id, revision, &cancel)
                .is_ok()
        );
        let repeated = run(&database, playlist, &grants, &cancel, &sender).unwrap();
        assert_eq!(
            (
                repeated.downloaded,
                repeated.already_downloaded,
                repeated.local,
                repeated.unavailable
            ),
            (0, 2, 1, 1)
        );
    }

    #[test]
    fn a_new_download_is_playable_immediately_after_publication() {
        let temp = super::super::tests::Temp::new();
        let database = temp.0.join("library.db");
        let mut library = Library::open(&database).unwrap();
        let folder = download_folder(&database);
        fs::create_dir(&folder).unwrap();
        let root = library.add_root(&folder).unwrap();
        let cancel = Cancellation::default();
        let stage = DownloadStage::create(&folder).unwrap();
        song(&stage.0.join("audio"), "New download");
        fs::write(stage.0.join("attribution"), "test attribution").unwrap();
        let (item, transferred) = finish_audio(
            &mut library,
            root,
            &folder,
            "1 - New download.flac",
            stage,
            &cancel,
        )
        .unwrap();
        assert!(transferred);
        let mut reader = library.reader().unwrap();
        let revision = reader.revision().unwrap();
        assert!(reader.authorize(item, revision, &cancel).is_ok());
    }

    #[test]
    fn staging_does_not_overwrite_an_existing_file() {
        let temp = super::super::tests::Temp::new();
        let target = temp.0.join("song.flac");
        fs::write(&target, b"existing").unwrap();
        let stage = DownloadStage::create(&temp.0).unwrap();
        fs::write(stage.0.join("audio"), b"incoming").unwrap();
        assert!(!stage.publish("audio", &target).unwrap());
        let stage_path = stage.0.clone();
        drop(stage);
        assert!(!stage_path.exists());
        assert_eq!(fs::read(&target).unwrap(), b"existing");
    }
}
