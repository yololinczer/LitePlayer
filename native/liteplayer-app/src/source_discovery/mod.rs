//! Native source discovery for individual tracks and imported playlists.
mod catalogs;
pub(crate) mod downloads;
mod audio_catalogs;
mod playlist;
mod ytdlp;

use crate::preferences::Preferences;

use crate::providers::{
    DirectHttps, OnlineSource, SourceProvider, YouTubeLink, link_expiry, transport_message,
};
use liteplayer_http::{HttpFailure, HttpFailureKind, NetworkPermission, NetworkSlot, probe_audio};
use liteplayer_library::{
    Cancellation, Confidence, ItemId, ItemSummary, Library, LibraryReader, LibraryRevision,
    MatchReview, PlaylistEntryId, RecordingMetadata, assess_recording,
};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
    sync::{Arc, OnceLock},
    thread::{self, JoinHandle},
};

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub(crate) enum Provider {
    Local,
    SoundCloud,
    YouTube,
    Https,
    Archive,
    OwnServer,
    YtDlp,
}

impl Provider {
    pub(crate) const COUNT: usize = Self::YtDlp as usize + 1;
    pub(crate) const ALL: [Self; Self::COUNT] = [Self::Local, Self::SoundCloud, Self::YouTube, Self::Https, Self::Archive, Self::OwnServer, Self::YtDlp];

    pub fn label(self) -> &'static str {
        match self {
            Self::Local => "Local Library",
            Self::SoundCloud => "SoundCloud",
            Self::YouTube => "YouTube",
            Self::Https => "Direct HTTPS",
            Self::Archive => "Internet Archive",
            Self::OwnServer => "Own server",
            Self::YtDlp => "yt-dlp",
        }
    }

    pub(crate) fn key(self) -> &'static str {
        match self {
            Self::Local => "local",
            Self::SoundCloud => "soundcloud",
            Self::YouTube => "youtube",
            Self::Https => "https",
            Self::Archive => "archive",
            Self::OwnServer => "own-server",
            Self::YtDlp => "yt-dlp",
        }
    }

    pub(crate) fn from_key(key: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|provider| provider.key() == key)
    }

    pub(crate) fn embedded_audio(self) -> bool {
        self.capabilities().embedded
    }

    pub fn capabilities(self) -> Capabilities {
        match self {
            Self::Local => Capabilities {
                search: true,
                embedded: true,
                external: false,
                download: false,
            },
            Self::SoundCloud | Self::YouTube => Capabilities {
                search: true,
                embedded: false,
                external: true,
                download: false,
            },
            Self::Archive | Self::OwnServer | Self::YtDlp => Capabilities {
                search: true,
                embedded: true,
                external: self != Self::OwnServer,
                download: self != Self::YtDlp,
            },
            Self::Https => Capabilities {
                search: false,
                embedded: true,
                external: false,
                download: false,
            },
        }
    }
}

pub(crate) struct Capabilities {
    search: bool,
    embedded: bool,
    external: bool,
    download: bool,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Availability {
    Embedded,
    NeedsCheck,
    CatalogPlayable,
    Preview,
    Blocked,
    External,
    Unavailable,
}

impl Availability {
    fn label(self) -> &'static str {
        match self {
            Self::Embedded => "Playable in LitePlayer",
            Self::NeedsCheck => "Audio available to check",
            Self::CatalogPlayable => "Playable on SoundCloud",
            Self::Preview => "Preview on SoundCloud",
            Self::Blocked => "Off-platform playback blocked",
            Self::External => "Open on YouTube",
            Self::Unavailable => "Unavailable",
        }
    }
}

#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub(crate) struct CandidateId {
    provider: Provider,
    locator: String,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Ranked {
    Exact,
    Likely,
    Review,
    Unverified,
    Different,
}

impl Ranked {
    fn label(self) -> &'static str {
        match self {
            Self::Exact => "Exact metadata match",
            Self::Likely => "Likely match",
            Self::Review => "Needs review",
            Self::Unverified => "Manual verification needed",
            Self::Different => "Different title or version",
        }
    }

    fn priority(self) -> u8 {
        match self {
            Self::Exact => 4,
            Self::Likely => 3,
            Self::Review => 2,
            Self::Unverified => 1,
            Self::Different => 0,
        }
    }
}

fn rank(track: &RecordingMetadata, supplied: &RecordingMetadata) -> Ranked {
    let Some(assessment) = assess_recording(track, supplied) else {
        return Ranked::Different;
    };
    if !assessment.same_version {
        return Ranked::Different;
    }
    if supplied.artists.is_empty() {
        return Ranked::Unverified;
    }
    match assessment.confidence {
        Confidence::Exact => Ranked::Exact,
        Confidence::Likely => Ranked::Likely,
        _ => Ranked::Review,
    }
}

#[derive(Clone)]
pub(crate) struct Candidate {
    id: CandidateId,
    metadata: RecordingMetadata,
    subtitle: String,
    access: Availability,
    local_item: Option<ItemSummary>,
    link: Option<String>,
    confirmed: bool,
    rating: Ranked,
}

impl Candidate {
    pub fn label(&self) -> String {
        let duration = self.metadata.duration_ms.map_or_else(
            || "Unknown length".into(),
            |ms| {
                let seconds = ms / 1000;
                format!("{}:{:02}", seconds / 60, seconds % 60)
            },
        );
        let mut title = self.metadata.title.clone();
        if !self.subtitle.is_empty() {
            title.push_str(" · ");
            title.push_str(&self.subtitle);
        }
        format!(
            "{}\n{} · {} · {} · {}{}",
            title,
            self.id.provider.label(),
            duration,
            self.access.label(),
            self.rating.label(),
            if self.confirmed { " · Saved" } else { "" }
        )
    }

    pub fn confirmed(&self) -> bool {
        self.confirmed
    }

    pub fn playable(&self) -> bool {
        self.access == Availability::Embedded && self.id.provider.capabilities().embedded
    }

    pub fn browser_label(&self) -> &'static str {
        if self.link.is_none() || !self.id.provider.capabilities().external {
            ""
        } else if matches!(self.id.provider, Provider::YouTube | Provider::YtDlp) {
            "Open on YouTube"
        } else {
            "Open in Browser"
        }
    }

    pub fn browser_link(&self) -> Option<&str> {
        (!self.browser_label().is_empty()).then(|| self.link.as_deref()).flatten()
    }

    pub fn checkable(&self) -> bool {
        self.access == Availability::NeedsCheck
    }

    pub fn confirmable(&self) -> bool {
        if self.id.provider == Provider::YtDlp {
            return self.playable();
        }
        (!self.checkable() && (self.playable() || !self.browser_label().is_empty()))
            && (self.id.provider != Provider::Https || durable_https(&self.id.locator))
    }
}

pub(crate) enum Playback {
    Local(ItemSummary, LibraryRevision),
    Remote(OnlineSource, ItemSummary),
    Browser(String),
}

struct ProviderContext<'a> {
    reader: &'a mut LibraryReader,
    review: Option<&'a MatchReview>,
    metadata: Option<&'a RecordingMetadata>,
    query: Option<&'a RecordingMetadata>,
    url: Option<&'a str>,
    grants: &'a Grants,
    cancel: &'a Cancellation,
}

impl ProviderContext<'_> {
    fn recording(&self) -> Option<&RecordingMetadata> {
        self.metadata
            .or_else(|| self.review.map(|review| &review.metadata))
            .or(self.query)
    }

    fn check(&self, provider: Provider) -> Result<(), String> {
        if self.cancel.cancelled() {
            Err("Source discovery cancelled.".into())
        } else if !self.grants.enabled[provider as usize] {
            Err("This provider is disabled.".into())
        } else {
            Ok(())
        }
    }

    fn online(&self, provider: Provider) -> Result<&NetworkPermission, String> {
        self.check(provider)?;
        self.grants.permissions[provider as usize]
            .as_ref()
            .filter(|grant| grant.allowed())
            .ok_or_else(|| "Network access is disabled.".into())
    }
}

trait MusicProvider {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String>;
    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String>;
    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String>;
}

struct Local;

impl MusicProvider for Local {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String> {
        context.check(Provider::Local)?;
        let Some(review) = context.review else {
            return Ok(Vec::new());
        };
        Ok(review
            .candidates
            .iter()
            .map(|hit| {
                let item = hit.item.clone();
                let availability = if item.available {
                    Availability::Embedded
                } else {
                    Availability::Unavailable
                };
                let rating = if hit.evidence.starts_with("Different or unconfirmed version") {
                    Ranked::Different
                } else if matches!(
                    hit.evidence,
                    "Recording evidence agrees" | "Registered local path matches"
                ) {
                    if review.confidence == Confidence::Exact {
                        Ranked::Exact
                    } else {
                        Ranked::Review
                    }
                } else if review.confidence == Confidence::Likely {
                    Ranked::Likely
                } else {
                    Ranked::Review
                };
                Candidate {
                    id: CandidateId {
                        provider: Provider::Local,
                        locator: item.id.0.to_string(),
                    },
                    metadata: RecordingMetadata {
                        title: item.title.clone(),
                        duration_ms: (item.duration_ms > 0).then_some(item.duration_ms),
                        ..Default::default()
                    },
                    subtitle: item.artist.clone(),
                    access: availability,
                    local_item: Some(item),
                    link: None,
                    confirmed: false,
                    rating,
                }
            })
            .collect())
    }

    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String> {
        self.search(context)?
            .into_iter()
            .find(|candidate| candidate.id == *id)
            .ok_or_else(|| "This local file is no longer available.".into())
    }

    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String> {
        let candidate = self.get_metadata(&candidate.id, context)?;
        let item = candidate
            .local_item
            .ok_or("This local file is no longer available.")?;
        let revision = context
            .review
            .ok_or("This entry has no local match.")?
            .revision;
        context
            .reader
            .authorize(item.id, revision, context.cancel)
            .map_err(|_| "The local file could not be opened. Refresh your matches.")?;
        Ok(Playback::Local(item, revision))
    }
}

struct Https;

fn catalog_url(raw: &str) -> Option<String> {
    let parsed = url::Url::parse(raw).ok()?;
    if raw.len() > 2048 || !durable_https(raw) || parsed.fragment().is_some() {
        return None;
    }
    DirectHttps(NetworkPermission::default())
        .resolve(&parsed.to_string(), &Cancellation::default()).ok()?;
    Some(parsed.into())
}

fn durable_https(url: &str) -> bool {
    // Links carrying a query can contain temporary credentials. Keep these
    // usable for the current playback only.
    url::Url::parse(url).is_ok_and(|url| url.query().is_none() && url.fragment().is_none())
}

impl Https {
    fn request(id: &CandidateId, context: &ProviderContext<'_>) -> Result<OnlineSource, String> {
        if id.provider != Provider::Https {
            return Err("Invalid HTTPS audio source.".into());
        }
        DirectHttps(context.online(Provider::Https)?.clone())
            .resolve(&id.locator, context.cancel)
            .map_err(|_| "Enter a public HTTPS audio URL.".into())
    }
}

impl MusicProvider for Https {
    fn search(&self, context: &ProviderContext<'_>) -> Result<Vec<Candidate>, String> {
        let Some(url) = context.url else {
            return Ok(Vec::new());
        };
        let permit = context.online(Provider::Https)?;
        let urls = DirectHttps(permit.clone())
            .search(url, context.cancel)
            .map_err(|_| "Enter a public HTTPS audio URL.")?;
        urls.into_iter()
            .map(|locator| {
                self.get_metadata(
                    &CandidateId {
                        provider: Provider::Https,
                        locator,
                    },
                    context,
                )
            })
            .collect()
    }

    fn get_metadata(
        &self,
        id: &CandidateId,
        context: &ProviderContext<'_>,
    ) -> Result<Candidate, String> {
        let online = Self::request(id, context)?;
        let cancel = context.cancel.clone();
        let duration_ms =
            probe_audio(&online.request, move || cancel.cancelled()).map_err(http_message)?;
        let title = url::Url::parse(&id.locator)
            .ok()
            .and_then(|url| url.host_str().map(str::to_owned))
            .unwrap_or_else(|| "Direct HTTPS audio".into());
        Ok(Candidate {
            id: id.clone(),
            metadata: RecordingMetadata {
                title,
                duration_ms,
                ..Default::default()
            },
            subtitle: String::new(),
            access: Availability::Embedded,
            local_item: None,
            link: None,
            confirmed: false,
            rating: Ranked::Unverified,
        })
    }

    fn resolve_playback(
        &self,
        candidate: &Candidate,
        context: &mut ProviderContext<'_>,
    ) -> Result<Playback, String> {
        let mut source = Self::request(&candidate.id, context)?;
        source.request = source.request.with_slot(context.grants.slots[Provider::Https as usize].clone());
        let track = context.recording();
        let item = ItemSummary {
            id: ItemId(0),
            title: track.map_or_else(|| candidate.metadata.title.clone(), |m| m.title.clone()),
            artist: track.map_or_else(|| "Direct HTTPS".into(), |m| m.artists.join(", ")),
            album: track.map_or_else(String::new, |m| m.album.clone()),
            duration_ms: candidate.metadata.duration_ms.unwrap_or_default(),
            available: true,
            artwork: false,
        };
        Ok(Playback::Remote(source, item))
    }
}

fn remote_playback(source: OnlineSource, metadata: RecordingMetadata) -> Playback {
    Playback::Remote(source, ItemSummary {
        id: ItemId(0),
        title: metadata.title,
        artist: metadata.artists.join(", "),
        album: metadata.album,
        duration_ms: metadata.duration_ms.unwrap_or_default(),
        available: true,
        artwork: false,
    })
}

fn catalog_json(provider: Provider, url: url::Url, context: &ProviderContext<'_>) -> Result<serde_json::Value, String> {
    let permit = context.online(provider)?;
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build()
        .map_err(|_| "Could not start the provider worker.")?;
    let result = runtime.block_on(async {
        let client = liteplayer_http::PublicHttp::new().map_err(http_message)?;
        let bytes = client.get(url, reqwest::header::HeaderMap::new(), permit, || context.cancel.cancelled())
            .await.map_err(http_message)?;
        serde_json::from_slice(&bytes).map_err(|_| "The provider returned invalid catalog data.".into())
    });
    runtime.shutdown_background();
    result
}

fn with_provider<T>(provider: Provider, operation: impl FnOnce(&dyn MusicProvider) -> T) -> T {
    match provider {
        Provider::Local => operation(&Local),
        Provider::Https => operation(&Https),
        Provider::YouTube | Provider::SoundCloud => operation(&catalogs::Catalog(provider)),
        Provider::Archive | Provider::OwnServer => operation(&audio_catalogs::AudioCatalog(provider)),
        Provider::YtDlp => operation(&ytdlp::YtDlp),
    }
}

fn http_message(failure: HttpFailure) -> String {
    match failure.kind {
        HttpFailureKind::Protocol => {
            "Unsupported audio format or invalid provider response.".into()
        }
        _ => transport_message(failure).into(),
    }
}

#[derive(Clone)]
struct Grants {
    online: bool,
    enabled: [bool; Provider::COUNT],
    permissions: [Option<NetworkPermission>; Provider::COUNT],
    slots: [NetworkSlot; Provider::COUNT],
    preferred: Provider,
    server: Option<String>,
    own_catalog: Option<Arc<OnceLock<Result<Arc<serde_json::Value>, String>>>>,
}

impl Default for Grants {
    fn default() -> Self {
        Self {
            online: false,
            enabled: [true; Provider::COUNT],
            preferred: Provider::YtDlp,
            server: None,
            own_catalog: None,
            permissions: Default::default(),
            slots: Default::default(),
        }
    }
}

impl Grants {
    fn update(&mut self) {
        for provider in Provider::ALL
            .into_iter()
            .filter(|&provider| provider != Provider::Local)
        {
            let index = provider as usize;
            if self.online && self.enabled[index] {
                self.permissions[index].get_or_insert_with(NetworkPermission::default);
            } else if let Some(grant) = self.permissions[index].take() {
                grant.revoke();
            }
            self.slots[index].set(self.permissions[index].clone());
        }
    }
}

pub(crate) struct SearchResults {
    pub candidates: Vec<Candidate>,
    pub notes: Vec<String>,
    pub title: String,
}

#[derive(Clone, Copy)]
struct SearchMode {
    local: bool,
    catalogs: bool,
}

fn discover(
    reader: &mut LibraryReader,
    entry: Option<PlaylistEntryId>,
    url: Option<&str>,
    grants: &Grants,
    cancel: &Cancellation,
    mode: SearchMode,
) -> Result<SearchResults, String> {
    discover_for(reader, entry, url, grants, cancel, mode, None)
}

fn discover_for(
    reader: &mut LibraryReader,
    entry: Option<PlaylistEntryId>,
    url: Option<&str>,
    grants: &Grants,
    cancel: &Cancellation,
    mode: SearchMode,
    query: Option<&RecordingMetadata>,
) -> Result<SearchResults, String> {
    let review = entry
        .filter(|_| grants.enabled[Provider::Local as usize] && mode.local && url.is_none())
        .map(|entry| reader.review_match(entry, cancel))
        .transpose()
        .map_err(|_| "Could not read local matches.")?;
    let metadata = if review.is_none() {
        entry
            .map(|entry| reader.playlist_recording(entry))
            .transpose()
            .map_err(|_| "The playlist entry is unavailable.")?
    } else {
        None
    };
    let stored = entry
        .map(|entry| reader.confirmed_online_source(entry))
        .transpose()
        .map_err(|_| "Could not read the saved source.")?
        .flatten()
        .and_then(|(key, locator)| {
            let provider = Provider::ALL.into_iter().find(|p| p.key() == key)?;
            Some(CandidateId { provider, locator })
        });
    let local_choice = entry
        .map(|entry| reader.confirmed_local_source(entry))
        .transpose()
        .map_err(|_| "Could not read the saved local source.")?
        .flatten();
    let context = ProviderContext {
        reader,
        review: review.as_ref(),
        metadata: metadata.as_ref(),
        query,
        url,
        grants,
        cancel,
    };
    let mut results = SearchResults {
        candidates: Vec::new(),
        notes: Vec::new(),
        title: context
            .recording()
            .map_or_else(|| "Direct HTTPS audio".into(), |track| track.title.clone()),
    };

    let first = grants.preferred;
    for provider in std::iter::once(first).chain(Provider::ALL.into_iter().filter(|p| *p != first)) {
        if cancel.cancelled() {
            return Err("Source discovery cancelled.".into());
        }
        let saved = stored.as_ref().filter(|choice| choice.provider == provider);
        if !grants.enabled[provider as usize] || (provider != Provider::Local && !grants.online) {
            if saved.is_some() && url.is_none() {
                results.notes.push(format!(
                    "{} · Saved source. Enable its provider and network to use it.",
                    provider.label()
                ));
            }
            continue;
        }
        let lookup = if url.is_some() {
            provider == Provider::Https
        } else if provider == Provider::Local {
            mode.local && entry.is_some()
        } else {
            mode.catalogs && (entry.is_some() || query.is_some()) && provider.capabilities().search
                && (provider != Provider::OwnServer || grants.server.is_some())
        };
        let restore = url.is_none() && mode.catalogs && saved.is_some();
        if !lookup && !restore {
            if saved.is_some() && url.is_none() {
                results.notes.push(format!(
                    "{} · Saved source. Search online to check availability.",
                    provider.label()
                ));
            }
            continue;
        }
        let mut candidates = with_provider(provider, |adapter| {
            let mut hits = if lookup {
                match adapter.search(&context) {
                    Ok(hits) => hits,
                    Err(message) => {
                        results
                            .notes
                            .push(format!("{} · {message}", provider.label()));
                        Vec::new()
                    }
                }
            } else {
                Vec::new()
            };
            if let Some(id) = saved.filter(|_| restore)
                && !hits.iter().any(|candidate| candidate.id == *id)
            {
                match adapter.get_metadata(id, &context) {
                    Ok(mut candidate) => {
                        if provider.capabilities().search
                            && provider != Provider::Local
                            && let Some(track) = context.recording()
                        {
                            candidate.rating = catalogs::catalog_rank(track, &candidate);
                        }
                        hits.push(candidate);
                    }
                    Err(message) => results.notes.push(format!(
                        "{} · Saved source could not be checked. {message}",
                        provider.label()
                    )),
                }
            }
            hits
        });
        let mut seen = HashSet::new();
        candidates.retain(|candidate| seen.insert(candidate.id.clone()));
        let multiple_exact = candidates
            .iter()
            .filter(|candidate| candidate.rating == Ranked::Exact)
            .count()
            > 1;
        for candidate in &mut candidates {
            candidate.confirmed = saved == Some(&candidate.id)
                || (stored.is_none()
                    && provider == Provider::Local
                    && candidate.local_item.as_ref().map(|item| item.id) == local_choice);
            if multiple_exact && candidate.rating == Ranked::Exact {
                candidate.rating = Ranked::Review;
            }
        }
        candidates.sort_by_key(|candidate| {
            std::cmp::Reverse((candidate.confirmed, candidate.rating.priority()))
        });
        results.candidates.extend(candidates);
    }
    results.candidates.sort_by_key(|candidate| {
        std::cmp::Reverse((candidate.confirmed, candidate.id.provider == grants.preferred))
    });
    Ok(results)
}

/// Fresh stream URL for a queued YouTube occurrence (Stage 1 link refresh).
/// Runs yt-dlp on the caller's thread; the adapter calls it from a worker.
pub(crate) fn refresh_youtube_link(
    video_id: &str,
    slot: &NetworkSlot,
    cancel: &Cancellation,
) -> Result<OnlineSource, String> {
    ytdlp::refresh(video_id, slot, cancel)
}

#[cfg(feature = "link-fixtures")]
pub(crate) fn fixture_stream_url(video_id: &str, permission: &NetworkPermission) -> Result<String, String> {
    ytdlp::fixture_stream_url(video_id, permission)
}

pub(crate) enum Update {
    Search(SearchResults, bool),
    Play(Playback, crate::adapter::LibraryAction),
    Saved(usize),
    Checked(usize, Candidate),
    PlaylistMatched(playlist::MatchPreview),
    PlaylistMatchesSaved(usize),
    PlaylistQueued(playlist::QueuePreview),
    PlaylistDownloaded(downloads::DownloadReport),
    PlaylistDownloadChecked(downloads::DownloadState),
}

pub(crate) struct DiscoveryJobs {
    database: PathBuf,
    entry: Option<PlaylistEntryId>,
    candidates: Vec<Candidate>,
    grants: Grants,
    active: Option<(Cancellation, JoinHandle<Result<Update, String>>)>,
    preferences: Result<Preferences, std::io::Error>,
    playlist_matches: Option<playlist::MatchPreview>,
    download_progress: Option<std::sync::mpsc::Receiver<downloads::Progress>>,
}

impl DiscoveryJobs {
    #[cfg(test)]
    pub fn new(database: PathBuf) -> Self {
        Self::with_slots(database, Default::default())
    }
    pub fn with_slots(database: PathBuf, slots: [NetworkSlot; Provider::COUNT]) -> Self {
        let preferences = Preferences::open(&database, ".sources.json");
        let mut grants = Grants { slots, ..Grants::default() };
        if let Ok(prefs) = &preferences {
            for provider in Provider::ALL {
                if let Some(enabled) = prefs.get(provider.key()).as_bool() {
                    grants.enabled[provider as usize] = enabled;
                }
            }
            grants.preferred = Provider::ALL.into_iter()
                .find(|provider| Some(provider.key()) == prefs.get("preferred").as_str())
                .unwrap_or(Provider::YtDlp);
            grants.server = prefs.get("catalog_url").as_str().and_then(catalog_url);
        }
        Self {
            database,
            entry: None,
            candidates: Vec::new(),
            grants,
            active: None,
            preferences,
            playlist_matches: None,
            download_progress: None,
        }
    }

    pub fn browser_link(&self, index: usize) -> Option<&str> {
        let candidate = self.candidates.get(index)?;
        (self.grants.online && self.grants.enabled[candidate.id.provider as usize])
            .then(|| candidate.browser_link()).flatten()
    }

    pub fn network(&self) -> bool {
        self.grants.online
    }

    pub fn set_network(&mut self, enable: bool) {
        self.grants.online = enable;
        self.grants.update();
        self.cancel();
        self.candidates
            .retain(|candidate| candidate.id.provider == Provider::Local);
    }

    pub fn enabled(&self) -> Vec<bool> {
        self.grants.enabled.to_vec()
    }

    fn preference(&mut self, key: &'static str, value: serde_json::Value) -> Result<(), String> {
        self.preferences.as_mut().map_err(|e| format!("Could not read source settings: {e}"))?
            .set([(key, value)]).map_err(|e| format!("Could not save source settings: {e}"))
    }

    pub fn preferred(&self) -> Provider {
        self.grants.preferred
    }

    pub fn cycle_preferred(&mut self) -> Result<(), String> {
        let next = (self.grants.preferred as usize + 1) % Provider::ALL.len();
        let provider = Provider::ALL[next];
        self.preference("preferred", provider.key().into())?;
        self.grants.preferred = provider;
        self.cancel();
        self.candidates.sort_by_key(|candidate| {
            std::cmp::Reverse((candidate.confirmed, candidate.id.provider == provider))
        });
        Ok(())
    }

    pub fn server(&self) -> &str {
        self.grants.server.as_deref().unwrap_or_default()
    }

    pub fn set_server(&mut self, value: &str) -> Result<(), String> {
        let value = value.trim();
        let server = if value.is_empty() { None } else {
            Some(catalog_url(value).ok_or("Enter a stable public HTTPS catalog URL.")?)
        };
        self.preference("catalog_url", serde_json::json!(server))?;
        let index = Provider::OwnServer as usize;
        if let Some(permit) = self.grants.permissions[index].take() {
            permit.revoke();
        }
        self.grants.server = server;
        self.grants.update();
        self.cancel();
        self.candidates.retain(|candidate| candidate.id.provider != Provider::OwnServer);
        Ok(())
    }

    pub fn toggle_provider(&mut self, index: usize) -> Result<(), String> {
        let provider = Provider::ALL.get(index).ok_or("Unknown provider.")?;
        let enabled = !self.grants.enabled[index];
        self.preference(provider.key(), enabled.into())?;
        self.grants.enabled[index] = enabled;
        self.grants.update();
        self.cancel();
        self.candidates
            .retain(|candidate| candidate.id.provider as usize != index);
        Ok(())
    }

    pub fn candidates(&self) -> &[Candidate] {
        &self.candidates
    }

    pub fn cancel(&self) {
        if let Some((cancel, _)) = &self.active {
            cancel.cancel();
        }
    }

    pub fn close(&mut self) {
        self.cancel();
        self.entry = None;
        self.candidates.clear();
        self.playlist_matches = None;
    }

    pub fn pending(&self) -> bool {
        self.active.is_some()
    }

    fn start(
        &mut self,
        operation: impl FnOnce(
            &Path,
            Option<PlaylistEntryId>,
            Grants,
            &Cancellation,
        ) -> Result<Update, String>
        + Send
        + 'static,
    ) -> Result<(), String> {
        if self.pending() {
            return Err("Wait for the previous source operation to finish.".into());
        }
        let entry = self.entry;
        let grants = self.grants.clone();
        let database = self.database.clone();
        let cancel = Cancellation::default();
        let worker_cancel = cancel.clone();
        let worker = thread::Builder::new()
            .name("source-discovery".into())
            .spawn(move || operation(&database, entry, grants, &worker_cancel))
            .map_err(|_| "Could not start source discovery.")?;
        self.active = Some((cancel, worker));
        Ok(())
    }

    pub fn open(&mut self, entry: Option<PlaylistEntryId>) -> Result<(), String> {
        self.close();
        self.entry = entry;
        self.search(self.network(), None)
    }

    pub fn search_catalogs(&mut self, query: String) -> Result<(), String> {
        let query: String = query.trim().chars().take(240).collect();
        if query.is_empty() { return Err("Enter a title or artist.".into()); }
        let recording = RecordingMetadata { title: query, ..Default::default() };
        self.start(move |database, _, grants, cancel| {
            let mut reader = LibraryReader::open(database).map_err(|_| "Could not open the catalog.")?;
            let mode = SearchMode { local: false, catalogs: true };
            discover_for(&mut reader, None, None, &grants, cancel, mode, Some(&recording))
                .map(|results| Update::Search(results, false))
        })
    }

    pub fn check(&mut self, index: usize) -> Result<(), String> {
        let selected = self.candidates.get(index).filter(|candidate| candidate.checkable())
            .cloned().ok_or("Choose a source to check.")?;
        self.start(move |database, entry, grants, cancel| {
            let mut reader = LibraryReader::open(database).map_err(|_| "Could not open the catalog.")?;
            let metadata = entry.map(|entry| reader.playlist_recording(entry)).transpose()
                .map_err(|_| "Could not read the playlist recording.")?;
            let context = ProviderContext { reader: &mut reader, review: None, metadata: metadata.as_ref(), query: None, url: None, grants: &grants, cancel };
            let mut checked = with_provider(selected.id.provider, |adapter| adapter.get_metadata(&selected.id, &context))?;
            checked.rating = if selected.id.provider == Provider::YtDlp {
                metadata.as_ref().map_or(selected.rating, |track| catalogs::catalog_rank(track, &checked))
            } else { selected.rating };
            checked.confirmed = selected.confirmed;
            Ok(Update::Checked(index, checked))
        })
    }

    pub fn search(&mut self, online: bool, url: Option<String>) -> Result<(), String> {
        self.start(move |database, entry, grants, cancel| {
            let mut reader =
                LibraryReader::open(database).map_err(|_| "Could not open the catalog.")?;
            let append = url.is_some();
            let mode = SearchMode {
                local: !append,
                catalogs: online,
            };
            discover(&mut reader, entry, url.as_deref(), &grants, cancel, mode)
                .map(|results| Update::Search(results, append))
        })
    }

    pub fn act(&mut self, index: usize, save: bool) -> Result<(), String> {
        self.act_with_queue(index, save, crate::adapter::LibraryAction::PlayNow)
    }

    pub fn act_with_queue(&mut self, index: usize, save: bool, action: crate::adapter::LibraryAction) -> Result<(), String> {
        let candidate = self
            .candidates
            .get(index)
            .cloned()
            .ok_or("Choose a source.")?;
        if !save && candidate.checkable() {
            return Err("Check this audio source before playing.".into());
        }
        if save && !candidate.confirmable() {
            return Err(
                "This source cannot be saved. Check audio or use a stable HTTPS link.".into(),
            );
        }
        self.start(move |database, entry, grants, cancel| {
            let provider = candidate.id.provider;
            let mut reader =
                LibraryReader::open(database).map_err(|_| "Could not open the catalog.")?;
            let review = if provider == Provider::Local {
                let entry = entry.ok_or("This entry has no local match.")?;
                Some(
                    reader
                        .review_match(entry, cancel)
                        .map_err(|_| "Could not refresh local matches.")?,
                )
            } else {
                None
            };
            let metadata = if review.is_none() {
                entry
                    .map(|entry| reader.playlist_recording(entry))
                    .transpose()
                    .map_err(|_| "The playlist entry is unavailable.")?
            } else {
                None
            };
            let mut context = ProviderContext {
                reader: &mut reader,
                review: review.as_ref(),
                metadata: metadata.as_ref(),
                query: None,
                url: None,
                grants: &grants,
                cancel,
            };
            context.check(provider)?;
            if provider != Provider::Local {
                context.online(provider)?;
            }
            if !save {
                return with_provider(provider, |adapter| {
                    adapter.resolve_playback(&candidate, &mut context)
                })
                .map(|playback| Update::Play(playback, action));
            }
            let entry = entry.ok_or("Open an imported track to save a source.")?;
            let mut library =
                Library::open(database).map_err(|_| "Could not open the catalog for saving.")?;
            let saved = if let Some(review) = &review {
                let Playback::Local(item, _) = Local.resolve_playback(&candidate, &mut context)?
                else {
                    return Err("This entry has no local file.".into());
                };
                library.confirm_match(entry, item.id, review.revision, cancel)
            } else {
                library.confirm_online_source(entry, provider.key(), &candidate.id.locator, cancel)
            };
            saved.map_err(|_| "Could not save this source. Refresh the results.")?;
            Ok(Update::Saved(index))
        })
    }

    pub fn poll(&mut self) -> Option<Result<Update, String>> {
        if !self.active.as_ref()?.1.is_finished() {
            return None;
        }
        let (cancel, worker) = self.active.take()?;
        let update = worker
            .join()
            .unwrap_or_else(|_| Err("Source discovery stopped unexpectedly.".into()));
        self.download_progress = None;
        if cancel.cancelled() && !matches!(update, Ok(Update::PlaylistDownloaded(_))) {
            return None;
        }
        match &update {
            Ok(Update::Search(results, append)) => {
                if !append {
                    self.candidates.clear();
                }
                for candidate in &results.candidates {
                    if *append {
                        // Keep one new pasted URL alongside any existing confirmed URL.
                        self.candidates.retain(|row| {
                            row.id != candidate.id
                                && (row.id.provider != Provider::Https || row.confirmed)
                        });
                    }
                    self.candidates.push(candidate.clone());
                }
            }
            Ok(Update::Checked(index, checked)) => {
                if let Some(candidate) = self.candidates.get_mut(*index)
                    && candidate.id == checked.id
                {
                    *candidate = checked.clone();
                }
            }
            Ok(Update::Saved(index)) => {
                for (i, candidate) in self.candidates.iter_mut().enumerate() {
                    candidate.confirmed = i == *index;
                }
            }
            Ok(Update::PlaylistMatched(preview)) => self.playlist_matches = Some(preview.clone()),
            Ok(Update::PlaylistMatchesSaved(_)) => self.playlist_matches = None,
            _ => {}
        }
        Some(update)
    }
}

impl Drop for DiscoveryJobs {
    fn drop(&mut self) {
        self.cancel();
        // Grants belong to the UI. Transfer ownership in the normal playback
        // bridge prevents a search cancellation from stopping current audio.
        for grant in self.grants.permissions.iter().flatten() {
            grant.revoke();
        }
        if let Some((_, worker)) = self.active.take() {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests;
