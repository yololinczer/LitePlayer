//! Artwork stays within registered local roots and is read independently of playback.
use crate::scanner::open_authorized_beneath;
use crate::store::{blob_path, revision};
use crate::{AlbumId, Cancellation, Error, ItemId, LibraryReader, LibraryRevision, Result, Stamp};
use std::{collections::HashSet, io::Read, path::PathBuf};

const MAX_ARTWORK_BYTES: usize = 8 * 1024 * 1024;
const IMAGE_EXTENSIONS: &[&str] = &["jpg", "jpeg", "png", "webp"];
const FOLDER_NAMES: &[&str] = &["cover", "folder", "front", "Cover", "Folder", "Front"];

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum ArtworkTarget {
    Track(ItemId),
    Album(AlbumId),
}

struct Candidate {
    root: PathBuf,
    relative: PathBuf,
    anchor: String,
    stamp: String,
    embedded: bool,
}

fn sidecar<T>(
    candidate: &Candidate,
    relative: &std::path::Path,
    decode: &mut impl FnMut(&[u8]) -> Option<T>,
) -> Option<T> {
    let file = open_authorized_beneath(&candidate.root, relative, &candidate.anchor).ok()?;
    if file.metadata().ok()?.len() > MAX_ARTWORK_BYTES as u64 {
        return None;
    }
    let mut bytes = Vec::new();
    file.take(MAX_ARTWORK_BYTES as u64 + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() <= MAX_ARTWORK_BYTES)
        .then(|| decode(&bytes))
        .flatten()
}

impl LibraryReader {
    /// Prefer embedded art, then a matching track sidecar, then a folder cover.
    /// The decoder can reject corrupt or unsupported bytes and continue looking.
    pub fn find_artwork<T>(
        &self,
        target: ArtworkTarget,
        expected: LibraryRevision,
        cancel: &Cancellation,
        mut decode: impl FnMut(&[u8]) -> Option<T>,
    ) -> Result<Option<T>> {
        cancel.check()?;
        let (filter, id) = match target {
            ArtworkTarget::Track(id) => ("r.item_id=?", id.0),
            ArtworkTarget::Album(id) => ("i.effective_album=?", id.0),
        };
        let tx = self.conn.unchecked_transaction()?;
        if revision(&tx)? != expected {
            return Err(Error::StaleRevision);
        }
        let candidates = tx
            .prepare(&format!(
                "SELECT z.path,l.relative,z.anchor,l.stamp,r.artwork
             FROM nl_items i JOIN nl_representations r ON r.item_id=i.id
             JOIN nl_locations l ON l.rep_id=r.id JOIN nl_roots z ON z.id=l.root_id
             WHERE {filter} AND z.status=0 AND l.state=0 AND r.eligible=1
             ORDER BY r.artwork DESC,i.disc,i.track,r.id DESC,l.id LIMIT 16"
            ))?
            .query_map([id], |row| {
                Ok(Candidate {
                    root: blob_path(row.get(0)?),
                    relative: blob_path(row.get(1)?),
                    anchor: row.get(2)?,
                    stamp: row.get(3)?,
                    embedded: row.get(4)?,
                })
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        tx.commit()?;

        for candidate in candidates.iter().filter(|candidate| candidate.embedded) {
            cancel.check()?;
            let Ok(file) =
                open_authorized_beneath(&candidate.root, &candidate.relative, &candidate.anchor)
            else {
                continue;
            };
            let Ok(metadata) = file.metadata() else {
                continue;
            };
            if format!("{:?}", Stamp::read(&metadata)) != candidate.stamp {
                continue;
            }
            let check = cancel.clone();
            if let Ok(Some(bytes)) =
                liteplayer_ffmpeg::extract_library_artwork(file, MAX_ARTWORK_BYTES, move || {
                    check.cancelled()
                })
                && let Some(image) = decode(&bytes)
            {
                return Ok(Some(image));
            }
        }
        let mut folders = HashSet::new();
        for candidate in &candidates {
            for extension in IMAGE_EXTENSIONS {
                cancel.check()?;
                if let Some(image) = sidecar(
                    candidate,
                    &candidate.relative.with_extension(extension),
                    &mut decode,
                ) {
                    return Ok(Some(image));
                }
            }
            let Some(folder) = candidate.relative.parent() else {
                continue;
            };
            if folders.insert((&candidate.root, folder)) {
                for name in FOLDER_NAMES {
                    for extension in IMAGE_EXTENSIONS {
                        cancel.check()?;
                        let path = folder.join(format!("{name}.{extension}"));
                        if let Some(image) = sidecar(candidate, &path, &mut decode) {
                            return Ok(Some(image));
                        }
                    }
                }
            }
        }
        Ok(None)
    }
}
