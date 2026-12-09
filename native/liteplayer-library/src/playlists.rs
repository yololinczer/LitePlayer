//! Persistent playlists and the catalog entries they reference.
use crate::{
    Cancellation, Error, ItemId, ItemSummary, Library, LibraryReader, PlaylistPreview, Result,
    playlist_import::MAX_ENTRIES, store,
};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use std::{
    os::unix::ffi::{OsStrExt, OsStringExt},
    path::{Path, PathBuf},
};

const MAX_PLAYLISTS: i64 = 1_000;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PlaylistId(pub i64);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PlaylistEntryId(pub i64);

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PlaylistSummary {
    pub id: PlaylistId,
    pub name: String,
    pub tracks: i64,
}

#[derive(Clone, Debug)]
pub struct PlaylistTrack {
    pub entry: PlaylistEntryId,
    pub recording: Option<i64>,
    pub match_kind: String,
    pub item: ItemSummary,
    pub online_source: Option<(String, String)>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ImportResult {
    Created(PlaylistId),
    Existing(PlaylistId),
}

#[derive(Clone, Debug)]
pub enum PlaylistEdit {
    Create(String),
    Rename(PlaylistId, String),
    Delete(PlaylistId),
    Add(PlaylistId, Vec<ItemId>),
    Remove(PlaylistId, PlaylistEntryId),
    Move {
        playlist: PlaylistId,
        entry: PlaylistEntryId,
        before: Option<PlaylistEntryId>,
    },
}

pub(crate) fn migrate(c: &Connection) -> Result<()> {
    c.execute_batch(
        "CREATE TABLE IF NOT EXISTS nl_playlists(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL
         );
         CREATE TABLE IF NOT EXISTS nl_playlist_entries(
            playlist_id INTEGER NOT NULL REFERENCES nl_playlists(id) ON DELETE CASCADE,
            item_id INTEGER NOT NULL REFERENCES nl_items(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            PRIMARY KEY(playlist_id, item_id)
         );
         CREATE TABLE nl_item_isrc(
            item_id INTEGER PRIMARY KEY REFERENCES nl_items(id) ON DELETE CASCADE,
            code TEXT NOT NULL
         );
         CREATE INDEX nl_item_isrc_code ON nl_item_isrc(code,item_id);
         CREATE TABLE nl_works(id INTEGER PRIMARY KEY, title TEXT NOT NULL);
         CREATE TABLE nl_recordings(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_id INTEGER REFERENCES nl_works(id) ON DELETE SET NULL,
            title TEXT NOT NULL, artists TEXT NOT NULL, album TEXT NOT NULL,
            year TEXT NOT NULL, duration_ms INTEGER, isrc TEXT,
            reference TEXT NOT NULL, local_path BLOB
         );
         CREATE TABLE nl_playlist_entries_v2(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            playlist_id INTEGER NOT NULL REFERENCES nl_playlists(id) ON DELETE CASCADE,
            item_id INTEGER REFERENCES nl_items(id) ON DELETE SET NULL,
            recording_id INTEGER REFERENCES nl_recordings(id) ON DELETE SET NULL,
            position INTEGER NOT NULL,
            match_kind TEXT NOT NULL DEFAULT 'unmatched'
         );
         INSERT INTO nl_playlist_entries_v2(playlist_id,item_id,position,match_kind)
            SELECT playlist_id,item_id,position,'local' FROM nl_playlist_entries
            ORDER BY playlist_id,position,item_id;
         DROP TABLE nl_playlist_entries;
         ALTER TABLE nl_playlist_entries_v2 RENAME TO nl_playlist_entries;
         CREATE INDEX nl_playlist_order ON nl_playlist_entries(playlist_id,position,id);
         CREATE TABLE nl_playlist_imports(
            fingerprint BLOB PRIMARY KEY CHECK(length(fingerprint)=32),
            playlist_id INTEGER NOT NULL REFERENCES nl_playlists(id) ON DELETE CASCADE
         );
         UPDATE nl_meta SET version=2 WHERE singleton=1;",
    )?;
    Ok(())
}

fn name(value: &str) -> Result<&str> {
    let value = value.trim();
    if value.is_empty() || value.len() > 256 || value.chars().any(char::is_control) {
        return Err(Error::Invalid("playlist name: enter up to 256 UTF-8 bytes"));
    }
    Ok(value)
}

fn create(c: &Connection, value: &str) -> Result<PlaylistId> {
    let count = c.query_row("SELECT count(*) FROM nl_playlists", [], |r| {
        r.get::<_, i64>(0)
    })?;
    if count >= MAX_PLAYLISTS {
        return Err(Error::Invalid("playlist limit reached"));
    }
    c.execute("INSERT INTO nl_playlists(name) VALUES(?)", [name(value)?])?;
    Ok(PlaylistId(c.last_insert_rowid()))
}

fn existing_import(c: &Connection, preview: &PlaylistPreview) -> Result<Option<PlaylistId>> {
    Ok(c.query_row(
        "SELECT playlist_id FROM nl_playlist_imports WHERE fingerprint=?",
        [&preview.fingerprint[..]],
        |r| Ok(PlaylistId(r.get(0)?)),
    )
    .optional()?)
}

pub(crate) fn local_item(
    c: &Connection,
    path: &Path,
    roots: &[(i64, PathBuf)],
) -> Result<Option<ItemId>> {
    let mut statement = c.prepare_cached(
        "SELECT r.item_id FROM nl_locations l JOIN nl_representations r ON r.id=l.rep_id
         WHERE l.root_id=? AND l.relative=? AND l.state=0 AND r.eligible=1",
    )?;
    for (id, root) in roots {
        if let Ok(relative) = path.strip_prefix(root)
            && let Some(item) = statement
                .query_row(params![id, relative.as_os_str().as_bytes()], |r| {
                    Ok(ItemId(r.get(0)?))
                })
                .optional()?
        {
            return Ok(Some(item));
        }
    }
    Ok(None)
}

pub(crate) fn available_roots(c: &Connection) -> Result<Vec<(i64, PathBuf)>> {
    let roots = c
        .prepare("SELECT id,path FROM nl_roots WHERE status=0 ORDER BY id")?
        .query_map([], |r| {
            let root = std::ffi::OsString::from_vec(r.get(1)?);
            Ok((r.get(0)?, PathBuf::from(root)))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(roots)
}

impl Library {
    pub fn import_playlist(
        &mut self,
        preview: &PlaylistPreview,
        title: &str,
        copy: bool,
        cancel: &Cancellation,
    ) -> Result<ImportResult> {
        cancel.check()?;
        if preview.is_empty() {
            return Err(Error::Invalid("playlist has no track rows"));
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = existing_import(&tx, preview)?;
        if let Some(id) = existing.filter(|_| !copy) {
            return Ok(ImportResult::Existing(id));
        }
        let id = create(&tx, title)?;
        let roots = available_roots(&tx)?;
        for (position, row) in preview.rows.iter().enumerate() {
            cancel.check()?;
            let metadata = &row.metadata;
            let artists = serde_json::to_string(&metadata.artists).map_err(|_| Error::Corrupt)?;
            tx.execute(
                "INSERT INTO nl_recordings(title,artists,album,year,duration_ms,isrc,reference,local_path)
                 VALUES(?,?,?,?,?,?,?,?)",
                params![metadata.title, artists, metadata.album, metadata.year, metadata.duration_ms,
                        metadata.isrc, row.reference, row.path.as_ref().map(|p| p.as_os_str().as_bytes())],
            )?;
            let recording = tx.last_insert_rowid();
            let item = match &row.path {
                Some(path) => local_item(&tx, path, &roots)?,
                None => None,
            };
            let (item, kind) = if item.is_some() {
                (item, "local")
            } else if row.allow_metadata_match {
                let (confidence, hits) = crate::matcher::candidates(&tx, metadata, cancel)?;
                let item = (confidence == crate::Confidence::Exact).then(|| hits[0].item.id);
                (item, confidence.label())
            } else {
                (None, "unmatched")
            };
            tx.execute(
                "INSERT INTO nl_playlist_entries(playlist_id,item_id,recording_id,position,match_kind)
                 VALUES(?,?,?,?,?)",
                params![id.0, item.map(|i| i.0), recording, position as i64, kind],
            )?;
        }
        if existing.is_none() {
            tx.execute(
                "INSERT INTO nl_playlist_imports VALUES(?,?)",
                params![&preview.fingerprint[..], id.0],
            )?;
        }
        store::bump(&tx, None, "playlist")?;
        cancel.check()?;
        tx.commit()?;
        Ok(ImportResult::Created(id))
    }

    pub fn edit_playlist(&mut self, edit: PlaylistEdit) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        match edit {
            PlaylistEdit::Create(value) => {
                create(&tx, &value)?;
            }
            PlaylistEdit::Rename(id, value) => {
                if tx.execute(
                    "UPDATE nl_playlists SET name=? WHERE id=?",
                    params![name(&value)?, id.0],
                )? == 0
                {
                    return Err(Error::Unavailable);
                }
            }
            PlaylistEdit::Delete(id) => {
                if tx.execute("DELETE FROM nl_playlists WHERE id=?", [id.0])? == 0 {
                    return Err(Error::Unavailable);
                }
            }
            PlaylistEdit::Add(id, items) => {
                if !tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM nl_playlists WHERE id=?)",
                    [id.0],
                    |r| r.get::<_, bool>(0),
                )? {
                    return Err(Error::Unavailable);
                }
                let (last, count) = tx.query_row(
                    "SELECT coalesce(max(position),-1), count(*) FROM nl_playlist_entries WHERE playlist_id=?",
                    [id.0], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
                )?;
                if items.len() > MAX_ENTRIES.saturating_sub(count as usize) {
                    return Err(Error::Invalid("playlist track limit reached"));
                }
                for (offset, item) in items.into_iter().enumerate() {
                    let position = last
                        .checked_add(offset as i64 + 1)
                        .ok_or(Error::Exhausted)?;
                    tx.execute(
                        "INSERT INTO nl_playlist_entries(playlist_id,item_id,position,match_kind) VALUES(?,?,?,'local')",
                        params![id.0, item.0, position],
                    )?;
                }
            }
            PlaylistEdit::Remove(id, entry) => {
                if tx.execute(
                    "DELETE FROM nl_playlist_entries WHERE playlist_id=? AND id=?",
                    params![id.0, entry.0],
                )? == 0
                {
                    return Err(Error::Unavailable);
                }
            }
            PlaylistEdit::Move {
                playlist,
                entry,
                before,
            } => {
                if before == Some(entry) {
                    return Ok(());
                }
                let mut order = tx.prepare("SELECT id FROM nl_playlist_entries WHERE playlist_id=? ORDER BY position,id")?
                    .query_map([playlist.0], |r| r.get::<_, i64>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
                let from = order
                    .iter()
                    .position(|&id| id == entry.0)
                    .ok_or(Error::Unavailable)?;
                order.remove(from);
                let to = match before {
                    Some(anchor) => order
                        .iter()
                        .position(|&id| id == anchor.0)
                        .ok_or(Error::Unavailable)?,
                    None => order.len(),
                };
                order.insert(to, entry.0);
                let mut update =
                    tx.prepare("UPDATE nl_playlist_entries SET position=? WHERE id=?")?;
                for (position, id) in order.into_iter().enumerate() {
                    update.execute(params![position as i64, id])?;
                }
            }
        }
        tx.execute(
            "DELETE FROM nl_recordings WHERE id NOT IN
                    (SELECT recording_id FROM nl_playlist_entries WHERE recording_id IS NOT NULL)",
            [],
        )?;
        store::bump(&tx, None, "playlist")?;
        tx.commit()?;
        Ok(())
    }
}

impl LibraryReader {
    pub fn find_playlist_import(&self, preview: &PlaylistPreview) -> Result<Option<PlaylistId>> {
        existing_import(&self.conn, preview)
    }

    pub fn playlists(&self) -> Result<Vec<PlaylistSummary>> {
        Ok(self.conn.prepare(
            "SELECT p.id,p.name,count(e.id) FROM nl_playlists p
             LEFT JOIN nl_playlist_entries e ON e.playlist_id=p.id GROUP BY p.id ORDER BY p.name COLLATE NOCASE,p.id",
        )?.query_map([], |r| Ok(PlaylistSummary {
            id: PlaylistId(r.get(0)?), name: r.get(1)?, tracks: r.get(2)?,
        }))?.collect::<rusqlite::Result<_>>()?)
    }

    pub fn playlist_tracks(
        &self,
        id: PlaylistId,
    ) -> Result<(String, crate::LibraryRevision, Vec<PlaylistTrack>)> {
        let tx = self.conn.unchecked_transaction()?;
        let revision = store::revision(&tx)?;
        let title = tx
            .query_row("SELECT name FROM nl_playlists WHERE id=?", [id.0], |r| {
                r.get(0)
            })
            .optional()?
            .ok_or(Error::Unavailable)?;
        let (online_columns, online_join) = if crate::source_choices::has_table(&tx)? {
            ("s.provider,s.locator", "LEFT JOIN nl_source_choices s ON s.entry_id=e.id")
        } else {
            ("NULL,NULL", "")
        };
        let tracks = tx.prepare(&format!(
            "SELECT e.id,e.recording_id,e.item_id,
                    coalesce(nullif(m.title,''),o.title,i.raw_title,'Unknown track'),
                    m.artists,coalesce(a.name,''),coalesce(nullif(m.album,''),b.title,''),
                    coalesce(m.duration_ms,i.duration_ms,0),
                    EXISTS(SELECT 1 FROM nl_representations r JOIN nl_locations l ON l.rep_id=r.id
                           JOIN nl_roots z ON z.id=l.root_id WHERE r.item_id=e.item_id AND r.eligible=1 AND l.state=0 AND z.status=0),
                    EXISTS(SELECT 1 FROM nl_representations r WHERE r.item_id=e.item_id AND r.artwork=1),e.match_kind,{online_columns}
             FROM nl_playlist_entries e
             LEFT JOIN nl_recordings m ON m.id=e.recording_id
             LEFT JOIN nl_items i ON i.id=e.item_id
             LEFT JOIN nl_overrides o ON o.item_id=i.id
             LEFT JOIN nl_artists a ON a.id=i.effective_artist
             LEFT JOIN nl_albums b ON b.id=i.effective_album
             {online_join}
             WHERE e.playlist_id=? ORDER BY e.position,e.id"
        ))?.query_map([id.0], |r| {
            let mut artist: String = r.get(5)?;
            if let Some(json) = r.get::<_, Option<String>>(4)?
                && let Ok(credits) = serde_json::from_str::<Vec<String>>(&json)
                && !credits.is_empty()
            {
                artist = credits.join(", ");
            }
            Ok(PlaylistTrack {
                entry: PlaylistEntryId(r.get(0)?),
                recording: r.get(1)?,
                match_kind: r.get(10)?,
                online_source: r.get::<_, Option<String>>(11)?.zip(r.get(12)?),
                item: ItemSummary {
                    id: ItemId(r.get::<_, Option<i64>>(2)?.unwrap_or_default()), title: r.get(3)?,
                    artist, album: r.get(6)?, duration_ms: r.get(7)?, available: r.get(8)?, artwork: r.get(9)?,
                },
            })
        })?.collect::<rusqlite::Result<_>>()?;
        tx.commit()?;
        Ok((title, revision, tracks))
    }
}
