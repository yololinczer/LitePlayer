//! SQLite-backed library data, never a playback or queue owner.
#![forbid(unsafe_code)]
mod identity;
mod artwork;
mod playlists;
mod playlist_import;
mod matcher;
mod scanner;
mod search;
mod store;
pub use identity::*;
pub use artwork::ArtworkTarget;
pub use playlists::*;
pub use matcher::{Confidence, MatchCandidate, MatchReview, RecordingAssessment, assess_recording};
mod source_choices;
pub use source_choices::PlaylistSourceMatch;
mod listening;
pub use listening::ListeningView;
pub use playlist_import::{ImportIssue, PlaylistPreview, RecordingMetadata, normalize_isrc, preview_playlist};
pub use scanner::*;
pub use search::*;
pub use store::*;

mod authorization;
pub use authorization::AuthorizedLibrarySource;
#[cfg(test)]
mod tests;

#[cfg(test)]
mod root_authority_tests;
