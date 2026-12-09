use crate::{
    Cancellation, Error, ItemId, ItemSummary, Library, LibraryReader, LibraryRevision,
    PlaylistEntryId, RecordingMetadata, Result, normalize, store,
};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};

const LIMIT: usize = 32;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Confidence {
    Exact,
    Likely,
    Ambiguous,
    None,
}

impl Confidence {
    pub(crate) fn label(self) -> &'static str {
        match self {
            Self::Exact => "exact",
            Self::Likely => "likely",
            Self::Ambiguous => "ambiguous",
            Self::None => "unmatched",
        }
    }
}

#[derive(Clone, Debug)]
pub struct MatchCandidate {
    pub item: ItemSummary,
    pub evidence: &'static str,
    score: u8,
    exact: bool,
}

#[derive(Debug)]
pub struct MatchReview {
    pub entry: PlaylistEntryId,
    pub metadata: RecordingMetadata,
    pub confidence: Confidence,
    pub candidates: Vec<MatchCandidate>,
    pub revision: LibraryRevision,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Version {
    Original,
    Live,
    Remix,
    Cover,
    Instrumental,
    SpedUp,
    Remastered,
    Other,
}

fn version(label: &str) -> Option<Version> {
    let n = normalize(label);
    let prefix =
        |wanted: &str| n == wanted || n.strip_prefix(wanted).is_some_and(|s| s.starts_with(' '));
    if prefix("original") || n == "studio version" {
        Some(Version::Original)
    } else if prefix("live") || prefix("in concert") {
        Some(Version::Live)
    } else if n
        .split_whitespace()
        .any(|p| matches!(p, "remix" | "rework" | "mix"))
    {
        Some(Version::Remix)
    } else if prefix("cover") || n.ends_with(" cover") {
        Some(Version::Cover)
    } else if prefix("instrumental") || prefix("karaoke") {
        Some(Version::Instrumental)
    } else if prefix("sped up") || prefix("speed up") || prefix("nightcore") {
        Some(Version::SpedUp)
    } else if n
        .split_whitespace()
        .any(|p| matches!(p, "remaster" | "remastered"))
    {
        Some(Version::Remastered)
    } else if [
        "acoustic",
        "demo",
        "radio edit",
        "session",
        "slowed",
        "reverb",
        "extended",
        "edit",
    ]
    .into_iter()
    .any(prefix)
    {
        Some(Version::Other)
    } else {
        None
    }
}

fn title_version(title: &str) -> (String, Vec<(Version, String)>) {
    let mut rest = title.trim();
    let mut versions = Vec::new();
    loop {
        let split = if let Some(unwrapped) = rest.strip_suffix(')') {
            unwrapped.rsplit_once('(')
        } else if let Some(unwrapped) = rest.strip_suffix(']') {
            unwrapped.rsplit_once('[')
        } else {
            rest.rsplit_once(" - ").or_else(|| rest.rsplit_once(" – "))
        };
        let Some((base, label)) = split else { break };
        let Some(kind) = version(label) else { break };
        let value = if kind == Version::Original {
            String::new()
        } else {
            normalize(label)
        };
        versions.push((kind, value));
        rest = base.trim_end();
    }
    (normalize(rest), versions)
}

fn credits(artists: &[String]) -> Vec<String> {
    let mut names: Vec<_> = artists
        .iter()
        .map(|name| normalize(name))
        .filter(|n| !n.is_empty())
        .collect();
    names.sort_unstable();
    names.dedup();
    names
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct RecordingAssessment {
    pub confidence: Confidence,
    pub evidence: &'static str,
    pub score: u8,
    pub same_version: bool,
}

pub fn assess_recording(
    import: &RecordingMetadata,
    candidate: &RecordingMetadata,
) -> Option<RecordingAssessment> {
    assess(import, candidate, true)
}

fn assess(
    import: &RecordingMetadata,
    local: &RecordingMetadata,
    available: bool,
) -> Option<RecordingAssessment> {
    let (base, mut version) = title_version(&import.title);
    let (candidate_base, mut candidate_version) = title_version(&local.title);
    if (base.is_empty() || base != candidate_base)
        && import
            .isrc
            .as_ref()
            .zip(local.isrc.as_ref())
            .is_none_or(|(a, b)| a != b)
    {
        return None;
    }
    version.retain(|(v, _)| *v != Version::Original);
    candidate_version.retain(|(v, _)| *v != Version::Original);
    let artist = credits(&import.artists);
    let local_artist = credits(&local.artists);
    let same_artists = !artist.is_empty() && artist == local_artist;
    let album = normalize(&import.album);
    let local_album = normalize(&local.album);
    let same_album = !album.is_empty() && album == local_album;
    let album_conflict = !album.is_empty() && !local_album.is_empty() && album != local_album;
    let comparable_code = import.isrc.as_ref().zip(local.isrc.as_ref());
    let same_code = comparable_code.is_some_and(|(a, b)| a == b);
    let code_conflict = comparable_code.is_some_and(|(a, b)| a != b);
    let millis = import
        .duration_ms
        .zip(local.duration_ms)
        .map(|(a, b)| a.abs_diff(b));
    let close_time = millis.is_some_and(|d| d <= 1500);
    let time_conflict = millis.is_some_and(|d| d > 5000);
    let year = import
        .year
        .get(..4)
        .filter(|s| s.bytes().all(|b| b.is_ascii_digit()));
    let local_year = local
        .year
        .get(..4)
        .filter(|s| s.bytes().all(|b| b.is_ascii_digit()));
    let years = year.zip(local_year);
    let year_conflict = years.is_some_and(|(a, b)| a != b);
    // Incomplete local tags can still identify a recording when exact
    // credits, release year and a tightly matching running time agree.
    let close_year_and_time =
        years.is_some_and(|(a, b)| a == b) && millis.is_some_and(|d| d <= 500) && !album_conflict;
    let same_version = version == candidate_version;
    let exact = available
        && base == candidate_base
        && !base.is_empty()
        && same_artists
        && same_version
        && !code_conflict
        && !year_conflict
        && !time_conflict
        && (same_code || (close_time && same_album) || close_year_and_time);
    let evidence = if !same_version {
        "Different or unconfirmed version"
    } else if code_conflict {
        "Different ISRC"
    } else if !same_artists {
        "Artist credits differ or are missing"
    } else if time_conflict {
        "Duration differs"
    } else if year_conflict {
        "Release year differs"
    } else if exact {
        "Recording evidence agrees"
    } else {
        "Some recording evidence is missing"
    };
    let score = u8::from(same_version) * 16
        + u8::from(same_artists) * 8
        + u8::from(same_code) * 4
        + u8::from(close_time) * 2
        + u8::from(same_album);
    let confidence = if exact {
        Confidence::Exact
    } else if same_artists && same_version && !code_conflict && !time_conflict && !year_conflict {
        Confidence::Likely
    } else {
        Confidence::Ambiguous
    };
    Some(RecordingAssessment { confidence, evidence, score, same_version })
}

pub(crate) fn candidates(
    c: &Connection,
    track: &RecordingMetadata,
    cancel: &Cancellation,
) -> Result<(Confidence, Vec<MatchCandidate>)> {
    cancel.check()?;
    let (base, _) = title_version(&track.title);
    let title = normalize(&track.title);
    if base.is_empty() && track.isrc.is_none() {
        return Ok((Confidence::None, Vec::new()));
    }
    let prefix = format!("{base} ");
    let upper = format!("{base}!");
    let ids = c
        .prepare_cached(
            "SELECT id FROM nl_items WHERE title_key=?1 AND ?1<>''
         UNION SELECT id FROM nl_items WHERE title_key=?2 AND ?2<>''
         UNION SELECT id FROM nl_items WHERE title_key>=?3 AND title_key<?4
         UNION SELECT item_id FROM nl_item_isrc WHERE code=?5 ORDER BY id LIMIT ?6",
        )?
        .query_map(
            params![base, title, prefix, upper, track.isrc, (LIMIT + 1) as i64],
            |r| r.get::<_, i64>(0),
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let truncated = ids.len() > LIMIT;
    let mut hits = Vec::new();
    for id in ids.into_iter().take(LIMIT) {
        cancel.check()?;
        let (item, year, isrc) = c.query_row(&format!(
            "SELECT {},i.year,(SELECT code FROM nl_item_isrc WHERE item_id=i.id) FROM {} WHERE i.id=?",
            store::SUMMARY, store::JOINS,
        ), [id], |r| Ok((store::summary(r)?, r.get::<_, String>(7)?, r.get::<_, Option<String>>(8)?)))?;
        let artists = c.prepare_cached(
            "SELECT a.name FROM nl_item_artists t JOIN nl_artists a ON a.id=t.artist_id WHERE t.item_id=? ORDER BY t.position"
        )?.query_map([id], |r| r.get::<_, String>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
        let local = RecordingMetadata {
            title: item.title.clone(),
            artists,
            album: item.album.clone(),
            year,
            duration_ms: (item.duration_ms > 0).then_some(item.duration_ms),
            isrc,
        };
        if let Some(assessment) = assess(track, &local, item.available) {
            hits.push(MatchCandidate {
                item,
                evidence: assessment.evidence,
                score: assessment.score,
                exact: assessment.confidence == Confidence::Exact,
            });
        }
    }
    hits.sort_by_key(|hit| {
        (
            std::cmp::Reverse(hit.exact),
            std::cmp::Reverse(hit.score),
            hit.item.id,
        )
    });
    let confidence = match &hits[..] {
        [] if !truncated => Confidence::None,
        [best, rest @ ..] if !truncated && best.exact && !rest.iter().any(|hit| hit.exact) => {
            Confidence::Exact
        }
        [best] if !truncated && best.score >= 24 => Confidence::Likely,
        _ => Confidence::Ambiguous,
    };
    Ok((confidence, hits))
}

fn recording(c: &Connection, entry: PlaylistEntryId) -> Result<RecordingMetadata> {
    let (mut record, artists) = c
        .query_row(
            "SELECT m.title,m.artists,m.album,m.year,m.duration_ms,m.isrc FROM nl_recordings m
         JOIN nl_playlist_entries e ON e.recording_id=m.id WHERE e.id=?",
            [entry.0],
            |r| {
                Ok((
                    RecordingMetadata {
                        title: r.get(0)?,
                        album: r.get(2)?,
                        year: r.get(3)?,
                        duration_ms: r.get(4)?,
                        isrc: r.get(5)?,
                        artists: Vec::new(),
                    },
                    r.get::<_, String>(1)?,
                ))
            },
        )
        .optional()?
        .ok_or(Error::Unavailable)?;
    record.artists = serde_json::from_str(&artists).map_err(|_| Error::Corrupt)?;
    Ok(record)
}

fn review_candidates(
    c: &Connection,
    entry: PlaylistEntryId,
    metadata: &RecordingMetadata,
    cancel: &Cancellation,
) -> Result<(Confidence, Vec<MatchCandidate>)> {
    cancel.check()?;
    let path: Option<Vec<u8>> = c.query_row(
        "SELECT r.local_path FROM nl_recordings r JOIN nl_playlist_entries e ON e.recording_id=r.id WHERE e.id=?",
        [entry.0], |r| r.get(0),
    )?;
    if let Some(path) = path {
        use std::os::unix::ffi::OsStringExt;
        let path = std::path::PathBuf::from(std::ffi::OsString::from_vec(path));
        if let Some(item) =
            crate::playlists::local_item(c, &path, &crate::playlists::available_roots(c)?)?
        {
            let summary = c.query_row(
                &format!(
                    "SELECT {} FROM {} WHERE i.id=?",
                    store::SUMMARY,
                    store::JOINS
                ),
                [item.0],
                store::summary,
            )?;
            return Ok((
                Confidence::Exact,
                vec![MatchCandidate {
                    item: summary,
                    evidence: "Registered local path matches",
                    score: 31,
                    exact: true,
                }],
            ));
        }
    }
    candidates(c, metadata, cancel)
}

pub(crate) fn is_exact_playlist_match(
    c: &Connection,
    entry: PlaylistEntryId,
    item: ItemId,
    cancel: &Cancellation,
) -> Result<bool> {
    let metadata = recording(c, entry)?;
    let (confidence, hits) = review_candidates(c, entry, &metadata, cancel)?;
    Ok(confidence == Confidence::Exact && hits.first().is_some_and(|hit| hit.item.id == item))
}

impl LibraryReader {
    pub fn playlist_recording(&self, entry: PlaylistEntryId) -> Result<RecordingMetadata> {
        recording(&self.conn, entry)
    }

    pub fn review_match(
        &self,
        entry: PlaylistEntryId,
        cancel: &Cancellation,
    ) -> Result<MatchReview> {
        let tx = self.conn.unchecked_transaction()?;
        let revision = store::revision(&tx)?;
        let metadata = recording(&tx, entry)?;
        let (confidence, candidates) = review_candidates(&tx, entry, &metadata, cancel)?;
        tx.commit()?;
        Ok(MatchReview {
            entry,
            metadata,
            confidence,
            candidates,
            revision,
        })
    }
}

impl Library {
    pub fn confirm_match(
        &mut self,
        entry: PlaylistEntryId,
        item: ItemId,
        rev: LibraryRevision,
        cancel: &Cancellation,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if store::revision(&tx)? != rev {
            return Err(Error::StaleRevision);
        }
        let metadata = recording(&tx, entry)?;
        let (_, hits) = review_candidates(&tx, entry, &metadata, cancel)?;
        if !hits
            .iter()
            .any(|hit| hit.item.id == item && hit.item.available)
        {
            return Err(Error::Unavailable);
        }
        tx.execute(
            "UPDATE nl_playlist_entries SET item_id=?,match_kind='manual' WHERE id=?",
            params![item.0, entry.0],
        )?;
        crate::source_choices::clear(&tx, entry)?;
        store::bump(&tx, None, "playlist match")?;
        cancel.check()?;
        tx.commit()?;
        Ok(())
    }
}
