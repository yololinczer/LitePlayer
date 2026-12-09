//! Bounded, offline readers for playlist files. Parsing has no database side effects.
use crate::{Cancellation, Error, MAX_TEXT, Result};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::OpenOptions,
    io::Read,
    os::unix::fs::OpenOptionsExt,
    path::{Component, Path, PathBuf},
};

pub(crate) const MAX_ENTRIES: usize = 10_000;
const MAX_BYTES: u64 = 8 * 1024 * 1024;
const MAX_COLUMNS: usize = 128;
const MAX_ISSUE_EXAMPLES: usize = 120;

#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct RecordingMetadata {
    pub title: String,
    pub artists: Vec<String>,
    pub album: String,
    pub year: String,
    pub duration_ms: Option<i64>,
    pub isrc: Option<String>,
}

#[derive(Debug)]
pub(crate) struct ImportRow {
    pub metadata: RecordingMetadata,
    pub path: Option<PathBuf>,
    pub reference: String,
    pub allow_metadata_match: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ImportIssue {
    pub line: usize,
    pub message: &'static str,
}

#[derive(Debug)]
pub struct PlaylistPreview {
    pub(crate) rows: Vec<ImportRow>,
    pub(crate) fingerprint: [u8; 32],
    pub name: String,
    pub duplicates: usize,
    pub incomplete: usize,
    pub issues: Vec<ImportIssue>,
    pub issue_count: usize,
}

impl PlaylistPreview {
    pub fn len(&self) -> usize {
        self.rows.len()
    }

    pub fn is_empty(&self) -> bool {
        self.rows.is_empty()
    }

    pub fn recordings(&self) -> impl Iterator<Item = &RecordingMetadata> {
        self.rows.iter().map(|row| &row.metadata)
    }
}

#[derive(Default)]
struct Issues {
    examples: Vec<ImportIssue>,
    count: usize,
}

impl Issues {
    fn push(&mut self, issue: ImportIssue) {
        self.count += 1;
        if self.examples.len() < MAX_ISSUE_EXAMPLES {
            self.examples.push(issue);
        }
    }
}

pub fn preview_playlist(path: &Path, cancel: &Cancellation) -> Result<PlaylistPreview> {
    cancel.check()?;
    let path = std::path::absolute(path)?;
    let format = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    let base = path
        .parent()
        .ok_or(Error::Invalid("playlist needs a parent directory"))?;
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(&path)?;
    if !file.metadata()?.is_file() {
        return Err(Error::Invalid("choose a regular playlist file"));
    }
    let mut bytes = Vec::new();
    file.take(MAX_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_BYTES {
        return Err(Error::Invalid("playlist file exceeds 8 MiB"));
    }
    let input = std::str::from_utf8(&bytes)
        .map_err(|_| Error::Invalid("playlist must be UTF-8"))?
        .trim_start_matches('\u{feff}');
    if input.contains('\0') {
        return Err(Error::Invalid("playlist contains a NUL byte"));
    }
    let mut fingerprint = Sha256::new();
    let mut issues = Issues::default();
    let rows = match format.as_str() {
        "csv" => {
            fingerprint.update(b"exportify\0");
            parse_exportify(input, cancel, &mut issues)?
        }
        "m3u" | "m3u8" => {
            fingerprint.update(b"m3u\0");
            parse_m3u(input, base, cancel, &mut issues)?
        }
        _ => return Err(Error::Unsupported),
    };
    fingerprint.update(input.as_bytes());
    drop(bytes);
    let mut seen = HashSet::new();
    let mut duplicates = 0;
    let mut incomplete = 0;
    for row in &rows {
        if let Some(path) = &row.path {
            let path = path.as_os_str().as_encoded_bytes();
            fingerprint.update(path.len().to_le_bytes());
            fingerprint.update(path);
        }
        let m = &row.metadata;
        if m.title.is_empty()
            || m.artists.is_empty()
            || m.album.is_empty()
            || m.duration_ms.is_none()
            || m.isrc.is_none()
        {
            incomplete += 1;
        }
        let by_path = row
            .path
            .as_ref()
            .map(|p| p.as_os_str().to_string_lossy().into_owned());
        let key = match (by_path, row.reference.is_empty()) {
            (Some(path), _) => (path, String::new(), Vec::new(), String::new(), None),
            (_, false) => (
                row.reference.clone(),
                String::new(),
                Vec::new(),
                String::new(),
                None,
            ),
            _ => (
                String::new(),
                crate::normalize(&m.title),
                m.artists.iter().map(|a| crate::normalize(a)).collect(),
                crate::normalize(&m.album),
                m.duration_ms,
            ),
        };
        if !seen.insert(key) {
            duplicates += 1;
        }
    }
    cancel.check()?;
    let mut name = String::new();
    for ch in path
        .file_stem()
        .unwrap_or_default()
        .to_string_lossy()
        .chars()
        .filter(|c| !c.is_control())
    {
        if name.len() + ch.len_utf8() > 256 {
            break;
        }
        name.push(ch);
    }
    if name.trim().is_empty() {
        name = "Imported playlist".into();
    }
    Ok(PlaylistPreview {
        rows,
        fingerprint: fingerprint.finalize().into(),
        name,
        duplicates,
        incomplete,
        issues: issues.examples,
        issue_count: issues.count,
    })
}

fn push_row(rows: &mut Vec<ImportRow>, row: ImportRow) -> Result<()> {
    if rows.len() >= MAX_ENTRIES {
        return Err(Error::Invalid("playlist exceeds 10,000 entries"));
    }
    rows.push(row);
    Ok(())
}

pub fn normalize_isrc(value: &str) -> Option<String> {
    let value: String = value.chars().filter(|c| !matches!(c, '-' | ' ')).collect();
    let bytes = value.as_bytes();
    (bytes.len() == 12
        && bytes[..2].iter().all(u8::is_ascii_alphabetic)
        && bytes[2..5].iter().all(u8::is_ascii_alphanumeric)
        && bytes[5..].iter().all(u8::is_ascii_digit))
    .then(|| value.to_ascii_uppercase())
}

fn parse_exportify(
    input: &str,
    cancel: &Cancellation,
    issues: &mut Issues,
) -> Result<Vec<ImportRow>> {
    let mut csv = Csv::new(input);
    let (_, header, valid) = csv.record()?.ok_or(Error::Invalid("CSV has no header"))?;
    let header: Vec<_> = header
        .iter()
        .map(|h| h.trim().to_ascii_lowercase())
        .collect();
    let col = |names: &[&str]| header.iter().position(|h| names.contains(&h.as_str()));
    let title = col(&["track name"])
        .filter(|_| valid)
        .ok_or(Error::Invalid("missing Exportify Track Name column"))?;
    let artists = col(&["artist name(s)", "artist name"]);
    let album = col(&["album name"]);
    let duration = col(&["track duration (ms)", "duration (ms)"]);
    let year = col(&["release date", "album release date"]);
    let isrc = col(&["isrc"]);
    let reference = col(&["track uri"]);
    let mut rows = Vec::new();
    while let Some((line, fields, valid)) = csv.record()? {
        cancel.check()?;
        if fields.len() == 1 && fields[0].trim().is_empty() {
            continue;
        }
        let row_is_valid = valid && fields.len() == header.len();
        if !row_is_valid {
            issues.push(ImportIssue {
                line,
                message: "malformed CSV row or wrong number of fields",
            });
        }
        let value =
            |index: Option<usize>| index.and_then(|i| fields.get(i)).map_or("", |v| v.trim());
        let duration_ms = value(duration).parse::<i64>().ok().filter(|n| *n > 0);
        let code = normalize_isrc(value(isrc));
        if (!value(duration).is_empty() && duration_ms.is_none())
            || (!value(isrc).is_empty() && code.is_none())
        {
            issues.push(ImportIssue {
                line,
                message: "invalid duration or ISRC",
            });
        }
        // Both exporters put multiple names in one field. The structured artist
        // list in the local catalog is used to check the ambiguous comma form.
        let credits = value(artists);
        let separator = if credits.contains(';') { ';' } else { ',' };
        let artists = credits
            .split(separator)
            .map(str::trim)
            .filter(|a| !a.is_empty())
            .map(str::to_owned)
            .collect();
        push_row(
            &mut rows,
            ImportRow {
                metadata: RecordingMetadata {
                    title: value(Some(title)).into(),
                    artists,
                    album: value(album).into(),
                    year: value(year).split('-').next().unwrap_or_default().into(),
                    duration_ms,
                    isrc: code,
                },
                path: None,
                reference: value(reference).into(),
                allow_metadata_match: row_is_valid,
            },
        )?;
    }
    Ok(rows)
}

fn parse_m3u(
    input: &str,
    base: &Path,
    cancel: &Cancellation,
    issues: &mut Issues,
) -> Result<Vec<ImportRow>> {
    let mut rows = Vec::new();
    let mut description = None;
    for (index, line) in input.lines().enumerate() {
        cancel.check()?;
        let line = line.trim();
        if line.len() > MAX_TEXT {
            return Err(Error::Invalid("playlist line exceeds 4096 UTF-8 bytes"));
        }
        if let Some(info) = line.strip_prefix("#EXTINF:") {
            description = info.split_once(',');
            if description.is_none() {
                issues.push(ImportIssue {
                    line: index + 1,
                    message: "invalid EXTINF",
                });
            }
        } else if !line.is_empty() && !line.starts_with('#') {
            let (seconds, label) = description.take().unwrap_or_default();
            let (artist, title) = label.split_once(" - ").unwrap_or(("", label));
            let path = if line.contains("://") || line.starts_with("file:") {
                issues.push(ImportIssue {
                    line: index + 1,
                    message: "external link kept as an unavailable entry",
                });
                None
            } else {
                Some(local_path(base, Path::new(line)))
            };
            let fallback = Path::new(line)
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or(line);
            push_row(
                &mut rows,
                ImportRow {
                    metadata: RecordingMetadata {
                        title: if title.is_empty() { fallback } else { title }.into(),
                        artists: (!artist.is_empty())
                            .then(|| artist.to_owned())
                            .into_iter()
                            .collect(),
                        duration_ms: seconds
                            .parse::<f64>()
                            .ok()
                            .filter(|s| *s > 0.0 && *s < i64::MAX as f64 / 1000.0)
                            .map(|s| (s * 1000.0).round() as i64),
                        ..RecordingMetadata::default()
                    },
                    path,
                    reference: line.into(),
                    allow_metadata_match: false,
                },
            )?;
        }
    }
    Ok(rows)
}

fn local_path(base: &Path, path: &Path) -> PathBuf {
    let joined = base.join(path);
    let mut result = PathBuf::from("/");
    for component in joined.components() {
        match component {
            Component::ParentDir if result.parent().is_some() => {
                result.pop();
            }
            Component::Normal(part) => result.push(part),
            _ => {}
        }
    }
    result
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Field {
    Start,
    Unquoted,
    Quoted,
    Closed,
}

// Retains source line numbers through quoted newlines and detects broken rows.
struct Csv<'a> {
    chars: std::iter::Peekable<std::str::Chars<'a>>,
    line: usize,
}

impl<'a> Csv<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            chars: input.chars().peekable(),
            line: 1,
        }
    }

    fn record(&mut self) -> Result<Option<(usize, Vec<String>, bool)>> {
        if self.chars.peek().is_none() {
            return Ok(None);
        }
        let line = self.line;
        let mut state = Field::Start;
        let mut fields = Vec::new();
        let mut value = String::new();
        let mut valid = true;
        while let Some(mut ch) = self.chars.next() {
            if ch == '\r' {
                self.chars.next_if_eq(&'\n');
                ch = '\n';
            }
            if ch == '\n' {
                self.line += 1;
            }
            match (state, ch) {
                (Field::Start, '"') => state = Field::Quoted,
                (Field::Quoted, '"') => state = Field::Closed,
                (Field::Closed, '"') => {
                    value.push('"');
                    state = Field::Quoted;
                }
                (Field::Quoted, c) => value.push(c),
                (_, '\n') => break,
                (_, ',') => {
                    if fields.len() + 1 >= MAX_COLUMNS {
                        return Err(Error::Invalid("CSV exceeds 128 columns"));
                    }
                    fields.push(std::mem::take(&mut value));
                    state = Field::Start;
                }
                (_, c) => {
                    valid &= state != Field::Closed && c != '"';
                    value.push(c);
                    state = Field::Unquoted;
                }
            }
            if value.len() > MAX_TEXT {
                return Err(Error::Invalid("CSV field exceeds 4096 UTF-8 bytes"));
            }
        }
        fields.push(value);
        Ok(Some((line, fields, valid && state != Field::Quoted)))
    }
}
