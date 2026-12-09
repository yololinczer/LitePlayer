use std::{
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};
use unicode_casefold::UnicodeCaseFold;
use unicode_normalization::{UnicodeNormalization, char::is_combining_mark};
pub const MAX_PAGE: usize = 100;
pub const MAX_TEXT: usize = 4096;
pub const MAX_CREDITS: usize = 32;
macro_rules! id {
    ($n:ident) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
        pub struct $n(pub i64);
    };
}
id!(ItemId);
id!(AlbumId);
id!(ArtistId);
id!(RepresentationId);
id!(RootId);
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LibraryRevision(pub i64);
#[derive(Debug)]
pub enum Error {
    Sql(rusqlite::Error),
    Io(std::io::Error),
    Invalid(&'static str),
    StaleRevision,
    SourceChanged,
    Unavailable,
    Unsupported,
    Cancelled,
    Busy,
    Corrupt,
    Migration,
    Exhausted,
}
impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        match &e {
            rusqlite::Error::SqliteFailure(x, _)
                if matches!(
                    x.code,
                    rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked
                ) =>
            {
                Self::Busy
            }
            rusqlite::Error::SqliteFailure(x, _)
                if x.code == rusqlite::ErrorCode::OperationInterrupted =>
            {
                Self::Cancelled
            }
            _ => Self::Sql(e),
        }
    }
}
impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        Self::Io(e)
    }
}
pub type Result<T> = std::result::Result<T, Error>;
#[derive(Clone, Default, Debug)]
pub struct Cancellation(Arc<AtomicBool>);
impl Cancellation {
    pub fn cancel(&self) {
        self.0.store(true, Ordering::Release)
    }
    pub fn cancelled(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }
    pub fn check(&self) -> Result<()> {
        if self.cancelled() {
            Err(Error::Cancelled)
        } else {
            Ok(())
        }
    }
}
/// Search-only NFKD/full case fold/diacritic removal, preserving display values.
pub fn normalize(s: &str) -> String {
    let chars: Vec<char> = s.chars().collect();
    let mut number = String::new();
    for (i, c) in chars.iter().enumerate() {
        if *c == ','
            && i > 0
            && chars[i - 1].is_ascii_digit()
            && chars
                .get(i + 1..i + 4)
                .is_some_and(|s| s.iter().all(char::is_ascii_digit))
            && chars.get(i + 4).is_none_or(|c| !c.is_ascii_digit())
        {
            continue;
        }
        number.push(*c);
    }
    let mut out = String::new();
    let mut space = false;
    for c in number.nfkd().case_fold() {
        if is_combining_mark(c) {
            continue;
        }
        if c.is_alphanumeric() {
            if space && !out.is_empty() {
                out.push(' ')
            }
            out.push(c);
            space = false
        } else {
            space = true
        }
    }
    out
}
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Metadata {
    pub title: String,
    pub title_computed: bool,
    pub artists: Vec<String>,
    pub album: String,
    pub album_artist: String,
    pub disc: i64,
    pub track: i64,
    pub duration_ms: i64,
    pub year: String,
    pub genre: String,
    pub codec: String,
    pub container: String,
    pub sample_rate: i64,
    pub channels: i64,
    pub artwork: bool,
}
impl Metadata {
    pub fn validate(&self) -> Result<()> {
        if self.artists.len() > MAX_CREDITS
            || self.disc < 0
            || self.track < 0
            || self.duration_ms < 0
            || [
                &self.title,
                &self.album,
                &self.album_artist,
                &self.year,
                &self.genre,
                &self.codec,
                &self.container,
            ]
            .into_iter()
            .chain(self.artists.iter())
            .any(|s| s.len() > MAX_TEXT || s.contains('\0'))
        {
            return Err(Error::Invalid("metadata limits"));
        }
        Ok(())
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Availability {
    Available,
    Missing,
    Unavailable,
    Corrupt,
    Unknown,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ItemSummary {
    pub id: ItemId,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration_ms: i64,
    pub available: bool,
    pub artwork: bool,
}
#[derive(Clone, Debug)]
pub struct AlbumSummary {
    pub id: AlbumId,
    pub title: String,
    pub artist: String,
    pub artist_id: ArtistId,
    pub tracks: i64,
    pub ambiguous_label_group: bool,
}
#[derive(Clone, Debug)]
pub struct ArtistSummary {
    pub id: ArtistId,
    pub name: String,
    pub tracks: i64,
    pub ambiguous_label_group: bool,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Sort {
    Title,
    RecentlyAdded,
    Album(AlbumId),
    Artist(ArtistId),
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SortKey {
    pub text: String,
    pub disc: i64,
    pub track: i64,
    pub id: i64,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PaginationCursor {
    pub revision: LibraryRevision,
    pub sort: Sort,
    pub key: SortKey,
}
#[derive(Clone, Debug)]
pub struct Page {
    pub revision: LibraryRevision,
    pub rows: Vec<ItemSummary>,
    /// Disc and track numbers from the same snapshot, populated for album pages.
    pub track_numbers: std::collections::BTreeMap<ItemId, (i64, i64)>,
    pub next: Option<PaginationCursor>,
}
#[derive(Clone, Debug)]
pub struct ArtworkReference {
    pub representation: RepresentationId,
    pub available: bool,
    pub provenance: &'static str,
}
#[derive(Clone, Debug)]
pub struct UserOverrides {
    pub title: Option<String>,
    pub artist: Option<String>,
    pub album: Option<String>,
    pub album_artist: Option<String>,
}
#[derive(Clone, Debug)]
pub struct ItemDetail {
    pub summary: ItemSummary,
    /// Effective SQLite identities, including user overrides. Labels are not keys.
    pub album_id: AlbumId,
    pub artist_ids: Vec<ArtistId>,
    pub album_artist_id: ArtistId,
    pub original: Metadata,
    pub user_title: Option<String>,
    pub overrides: UserOverrides,
    pub provenance: String,
    pub title_origin: String,
    pub possible_duplicate: Option<ItemId>,
    pub artwork: Option<ArtworkReference>,
}
#[derive(Clone, Copy, Debug)]
pub enum OverrideField {
    Title,
    Artist,
    Album,
    AlbumArtist,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Stamp {
    pub dev: u64,
    pub ino: u64,
    pub size: u64,
    pub mtime: i64,
    pub mtime_ns: i64,
    pub ctime: i64,
    pub ctime_ns: i64,
    pub birth_ns: Option<u128>,
}
impl Stamp {
    pub fn read(m: &std::fs::Metadata) -> Self {
        use std::os::unix::fs::MetadataExt;
        Self {
            dev: m.dev(),
            ino: m.ino(),
            size: m.len(),
            mtime: m.mtime(),
            mtime_ns: m.mtime_nsec(),
            ctime: m.ctime(),
            ctime_ns: m.ctime_nsec(),
            birth_ns: m
                .created()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|t| t.as_nanos()),
        }
    }
    pub fn physical_anchor(&self) -> Option<String> {
        self.birth_ns
            .map(|b| format!("{}:{}:{b}", self.dev, self.ino))
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IdentityDecision {
    Unchanged,
    SameAudioNewRepresentation,
    DifferentAudio,
    Ambiguous,
}
pub fn identity(
    old: Stamp,
    new: Stamp,
    old_bytes: [u8; 32],
    new_bytes: [u8; 32],
    old_audio: [u8; 32],
    new_audio: [u8; 32],
) -> IdentityDecision {
    if old == new && old_bytes == new_bytes {
        return IdentityDecision::Unchanged;
    }
    if old.physical_anchor().is_some() && old.physical_anchor() == new.physical_anchor() {
        if old_audio == new_audio {
            IdentityDecision::SameAudioNewRepresentation
        } else {
            IdentityDecision::DifferentAudio
        }
    } else {
        IdentityDecision::Ambiguous
    }
}
#[derive(Clone, Debug)]
pub struct LibraryChangeEvent {
    pub revision: LibraryRevision,
    pub item: Option<ItemId>,
    pub kind: String,
}
#[derive(Clone, Debug, Default)]
pub struct ScanProgress {
    pub scan: i64,
    pub visited: u64,
    pub parsed: u64,
    pub unchanged: u64,
    pub errors: u64,
    pub missing: u64,
    pub cancelled: bool,
    pub completed: bool,
}
#[derive(Clone, Debug)]
pub struct ResolvedPlayableCandidate {
    pub item: ItemId,
    pub representation: RepresentationId,
    pub revision: LibraryRevision,
    pub path: PathBuf,
    pub digest: [u8; 32],
    pub stamp: Stamp,
    pub canonical: [u8; 16],
    pub selected: [u8; 32],
}

/// Bounded entity browsing uses the same revision discipline as track pages.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EntityKind { Albums, Artists, ArtistAlbums(ArtistId) }
#[derive(Clone, Debug)]
pub struct EntityCursor {
    pub revision: LibraryRevision,
    pub kind: EntityKind,
    pub prefix: String,
    pub key: String,
    pub id: i64,
}
#[derive(Clone, Debug)]
pub struct EntitySummary { pub id: i64, pub title: String, pub detail: String }
#[derive(Clone, Debug)]
pub struct EntityPage {
    pub revision: LibraryRevision,
    pub rows: Vec<EntitySummary>,
    pub next: Option<EntityCursor>,
}
