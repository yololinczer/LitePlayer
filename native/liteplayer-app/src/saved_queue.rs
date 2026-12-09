//! Profile-local queue order. Entries are hints and must be authorized again.
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const MAGIC: &[u8; 8] = b"LPQUEUE\x01";
const RECORD_BYTES: usize = 24;
const MIXED_MAGIC: &[u8; 8] = b"LPQUEUE\x02";
const MIXED_MAXIMUM: usize = 2 * 1024 * 1024;

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
pub(super) struct SavedTrack {
    pub item: i64,
    pub canonical: [u8; 16],
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub(super) enum SavedSource {
    Local(SavedTrack),
    Remote {
        provider: String,
        url: String,
        title: String,
        artist: String,
        album: String,
        duration_ms: i64,
    },
}

fn sidecar(database: &Path, suffix: &str) -> PathBuf {
    let mut path = database.as_os_str().to_os_string();
    path.push(suffix);
    path.into()
}

pub(super) fn load(database: &Path, capacity: usize) -> io::Result<Vec<SavedSource>> {
    let path = sidecar(database, ".queue");
    let file = match File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(vec![]),
        Err(error) => return Err(error),
    };
    let maximum = MAGIC.len() + RECORD_BYTES * capacity;
    let mut bytes = Vec::new();
    file.take((MIXED_MAXIMUM + 1) as u64)
        .read_to_end(&mut bytes)?;
    if let Some(payload) = bytes.strip_prefix(MIXED_MAGIC) {
        if bytes.len() > MIXED_MAXIMUM {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Saved queue is too large",
            ));
        }
        let tracks: Vec<SavedSource> = serde_json::from_slice(payload)?;
        if tracks.len() > capacity
            || tracks.iter().any(|entry| match entry {
                SavedSource::Local(track) => track.item <= 0 || track.canonical == [0; 16],
                SavedSource::Remote {
                    provider,
                    url,
                    title,
                    artist,
                    album,
                    duration_ms,
                } => {
                    !matches!(provider.as_str(), "https" | "archive" | "own-server")
                        || url.len() > 2048
                        || title.len() > 2048
                        || artist.len() > 2048
                        || album.len() > 2048
                        || *duration_ms < 0
                }
            })
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Invalid saved queue entry",
            ));
        }
        return Ok(tracks);
    }
    let payload = bytes
        .strip_prefix(MAGIC)
        .filter(|payload| bytes.len() <= maximum && payload.len().is_multiple_of(RECORD_BYTES))
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Invalid saved queue"))?;
    payload
        .chunks_exact(RECORD_BYTES)
        .map(|record| {
            let item = i64::from_le_bytes(record[..8].try_into().unwrap());
            let canonical = record[8..].try_into().unwrap();
            if item <= 0 || canonical == [0; 16] {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Invalid saved track identity",
                ));
            }
            Ok(SavedSource::Local(SavedTrack { item, canonical }))
        })
        .collect()
}

pub(super) fn store(database: &Path, tracks: &[SavedSource]) -> io::Result<()> {
    let destination = sidecar(database, ".queue");
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let temporary = sidecar(
        database,
        &format!(".queue.{}.{nonce}.tmp", std::process::id()),
    );
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temporary)?;
    let result = (|| {
        if tracks
            .iter()
            .all(|entry| matches!(entry, SavedSource::Local(_)))
        {
            file.write_all(MAGIC)?;
            for entry in tracks {
                let SavedSource::Local(track) = entry else {
                    unreachable!()
                };
                file.write_all(&track.item.to_le_bytes())?;
                file.write_all(&track.canonical)?;
            }
        } else {
            let payload = serde_json::to_vec(tracks)?;
            if payload.len() + MIXED_MAGIC.len() > MIXED_MAXIMUM {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Saved queue is too large",
                ));
            }
            file.write_all(MIXED_MAGIC)?;
            file.write_all(&payload)?;
        }
        file.sync_all()?;
        fs::rename(&temporary, &destination)?;
        let parent = destination
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(temporary);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn queue_file_round_trip_and_rejects_invalid_data() {
        let dir =
            std::env::temp_dir().join(format!("liteplayer-queue-test-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let database = dir.join("library.db");
        assert!(load(&database, 3).unwrap().is_empty());
        let first = SavedTrack {
            item: 99,
            canonical: [1; 16],
        };
        let second = SavedTrack {
            item: 42,
            canonical: [2; 16],
        };
        let first = SavedSource::Local(first);
        let second = SavedSource::Local(second);
        let local = [first.clone(), second, first.clone()];
        store(&database, &local).unwrap();
        assert_eq!(load(&database, 3).unwrap(), local);
        assert!(load(&database, 2).is_err());
        fs::OpenOptions::new()
            .append(true)
            .open(sidecar(&database, ".queue"))
            .unwrap()
            .write_all(b"?")
            .unwrap();
        assert!(load(&database, 3).is_err());
        let remote = SavedSource::Remote {
            provider: "archive".into(),
            url: "https://example.com/encoded%20file.flac".into(),
            title: "Public audio".into(),
            artist: "Artist".into(),
            album: "Collection".into(),
            duration_ms: 12_000,
        };
        let mixed = [first, remote.clone(), remote];
        store(&database, &mixed).unwrap();
        assert_eq!(load(&database, 3).unwrap(), mixed);
        assert!(load(&database, 2).is_err());
        store(&database, &[]).unwrap();
        assert!(load(&database, 3).unwrap().is_empty());
        fs::remove_dir_all(dir).unwrap();
    }
}
