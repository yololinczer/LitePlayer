use crate::*;
use crate::scanner::{REMOVED_ROOT, RETIRED_LOCATION};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use sha2::{Digest, Sha256};
use std::{
    os::unix::ffi::{OsStrExt, OsStringExt},
    path::{Path, PathBuf},
    time::Duration,
};
pub(crate) const SUMMARY: &str = "i.id,coalesce(o.title,i.raw_title),a.name,b.title,i.duration_ms,exists(select 1 from nl_representations r join nl_locations l on l.rep_id=r.id join nl_roots z on z.id=l.root_id where r.item_id=i.id and r.eligible=1 and l.state=0 and z.status=0),exists(select 1 from nl_representations r where r.item_id=i.id and r.artwork=1)";
pub(crate) const JOINS: &str = "nl_items i left join nl_overrides o on o.item_id=i.id join nl_artists a on a.id=i.effective_artist join nl_albums b on b.id=i.effective_album";
pub(crate) fn catalog_visibility() -> String {
    format!(
        "(i.provenance <> 'file' OR EXISTS(
            SELECT 1 FROM nl_representations r
            JOIN nl_locations l ON l.rep_id=r.id
            JOIN nl_roots z ON z.id=l.root_id
            WHERE r.item_id=i.id AND l.state<>{RETIRED_LOCATION} AND z.status<>{REMOVED_ROOT}
        ))"
    )
}
pub(crate) fn summary(r: &rusqlite::Row<'_>) -> rusqlite::Result<ItemSummary> {
    Ok(ItemSummary {
        id: ItemId(r.get(0)?),
        title: r.get(1)?,
        artist: r.get(2)?,
        album: r.get(3)?,
        duration_ms: r.get(4)?,
        available: r.get(5)?,
        artwork: r.get(6)?,
    })
}
pub(crate) fn configure(c: &Connection) -> Result<()> {
    c.busy_timeout(Duration::from_millis(50))?;
    c.execute_batch(
        "PRAGMA foreign_keys=ON;PRAGMA cache_size=-2048;PRAGMA mmap_size=0;PRAGMA temp_store=FILE;",
    )?;
    c.set_prepared_statement_cache_capacity(16);
    Ok(())
}
pub(crate) fn revision(c: &Connection) -> Result<LibraryRevision> {
    Ok(LibraryRevision(c.query_row(
        "SELECT revision FROM nl_meta WHERE singleton=1",
        [],
        |r| r.get(0),
    )?))
}
pub(crate) fn bump(c: &Connection, item: Option<i64>, kind: &str) -> Result<LibraryRevision> {
    if c.execute(
        "UPDATE nl_meta SET revision=revision+1 WHERE singleton=1 AND revision<9223372036854775807",
        [],
    )? != 1
    {
        return Err(Error::Exhausted);
    }
    let r = revision(c)?;
    c.execute(
        "INSERT INTO nl_changes VALUES(?,?,?)",
        params![r.0, item, kind],
    )?;
    c.execute("DELETE FROM nl_changes WHERE rowid <= (SELECT coalesce(max(rowid),0)-1024 FROM nl_changes)",[])?;
    Ok(r)
}
pub(crate) fn label(c: &Connection, name: &str) -> Result<i64> {
    if name.len() > MAX_TEXT || name.contains('\0') {
        return Err(Error::Invalid("artist"));
    }
    c.execute(
        "INSERT OR IGNORE INTO nl_artists(name,key) VALUES(?,?)",
        params![name, normalize(name)],
    )?;
    Ok(
        c.query_row("SELECT id FROM nl_artists WHERE name=?", [name], |r| {
            r.get(0)
        })?,
    )
}
pub(crate) fn album(c: &Connection, title: &str, artist: i64) -> Result<i64> {
    c.execute(
        "INSERT OR IGNORE INTO nl_albums(title,artist_id,key) VALUES(?,?,?)",
        params![title, artist, normalize(title)],
    )?;
    let id = c.query_row(
        "SELECT id FROM nl_albums WHERE title=? AND artist_id=?",
        params![title, artist],
        |r| r.get(0),
    )?;
    c.execute(
        "INSERT OR IGNORE INTO nl_album_artists VALUES(?,?,0)",
        params![id, artist],
    )?;
    Ok(id)
}
pub(crate) fn project(c: &Connection, id: i64) -> Result<()> {
    c.execute("UPDATE nl_items SET effective_artist=coalesce((SELECT artist_id FROM nl_overrides WHERE item_id=?1),artist_id),effective_album=coalesce((SELECT album_id FROM nl_overrides WHERE item_id=?1),album_id),effective_album_artist=coalesce((SELECT album_artist_id FROM nl_overrides WHERE item_id=?1),CASE WHEN (SELECT name FROM nl_artists WHERE id=album_artist_id)='' THEN coalesce((SELECT artist_id FROM nl_overrides WHERE item_id=?1),artist_id) ELSE album_artist_id END) WHERE id=?1",[id])?;
    let (title,artist,al,aa,aa_id,album_aa):(String,String,String,String,i64,i64)=c.query_row(&format!("SELECT coalesce(o.title,i.raw_title),a.name,b.title,aa.name,i.effective_album_artist,b.artist_id FROM {JOINS} join nl_artists aa on aa.id=i.effective_album_artist WHERE i.id=?"),[id],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?)))?;
    if aa_id != album_aa {
        let group = album(c, &al, aa_id)?;
        c.execute(
            "UPDATE nl_items SET effective_album=? WHERE id=?",
            params![group, id],
        )?;
    }
    c.execute(
        "UPDATE nl_items SET title_key=? WHERE id=?",
        params![normalize(&title), id],
    )?;
    c.execute("DELETE FROM nl_fts WHERE rowid=?", [id])?;
    let credits:String=c.query_row("SELECT coalesce(group_concat(a.name,' '),'') FROM nl_item_artists t JOIN nl_artists a ON a.id=t.artist_id WHERE t.item_id=?",[id],|r|r.get(0))?;
    let override_artist: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM nl_overrides WHERE item_id=? AND artist_id IS NOT NULL)",
        [id],
        |r| r.get(0),
    )?;
    c.execute("DELETE FROM nl_effective_artists WHERE item_id=?", [id])?;
    if override_artist {
        c.execute("INSERT INTO nl_effective_artists VALUES(?,(SELECT effective_artist FROM nl_items WHERE id=?))",params![id,id])?;
    } else {
        c.execute("INSERT OR IGNORE INTO nl_effective_artists SELECT item_id,artist_id FROM nl_item_artists WHERE item_id=?",[id])?;
    }
    c.execute(
        "INSERT INTO nl_fts(rowid,title,artists,album,album_artist) VALUES(?,?,?,?,?)",
        params![
            id,
            normalize(&title),
            normalize(if override_artist { &artist } else { &credits }),
            normalize(&al),
            normalize(&aa)
        ],
    )?;
    Ok(())
}
pub(crate) fn put_item(
    c: &Connection,
    m: &Metadata,
    existing: Option<i64>,
    provenance: &str,
    duplicate: Option<i64>,
) -> Result<ItemId> {
    m.validate()?;
    let artist = label(c, m.artists.first().map_or("", String::as_str))?;
    let aa = label(c, &m.album_artist)?;
    let group_aa = if m.album_artist.is_empty() {
        artist
    } else {
        aa
    };
    let al = album(c, &m.album, group_aa)?;
    let rev = revision(c)?.0;
    let id = if let Some(id) = existing {
        c.execute("UPDATE nl_items SET raw_title=?,artist_id=?,album_id=?,album_artist_id=?,duration_ms=?,disc=?,track=?,year=?,genre=? WHERE id=?",params![m.title,artist,al,aa,m.duration_ms,m.disc,m.track,m.year,m.genre,id])?;
        id
    } else {
        c.execute("INSERT INTO nl_items(raw_title,title_key,artist_id,album_id,album_artist_id,effective_artist,effective_album,effective_album_artist,duration_ms,disc,track,year,genre,added_revision,provenance,possible_duplicate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",params![m.title,normalize(&m.title),artist,al,aa,artist,al,aa,m.duration_ms,m.disc,m.track,m.year,m.genre,rev,provenance,duplicate])?;
        c.last_insert_rowid()
    };
    c.execute("DELETE FROM nl_item_artists WHERE item_id=?", [id])?;
    for (pos, name) in m.artists.iter().enumerate() {
        let artist = label(c, name)?;
        c.execute(
            "INSERT INTO nl_item_artists VALUES(?,?,?)",
            params![id, artist, pos as i64],
        )?;
    }
    c.execute(
        "UPDATE nl_items SET title_origin=? WHERE id=?",
        params![
            if m.title_computed {
                "filename-computed"
            } else {
                provenance
            },
            id
        ],
    )?;
    project(c, id)?;
    Ok(ItemId(id))
}
pub struct Library {
    pub(crate) conn: Connection,
    pub(crate) path: PathBuf,
}
impl Library {
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let mut c = Connection::open(path.as_ref())?;
        let path = path.as_ref().canonicalize()?;
        configure(&c)?;
        c.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;PRAGMA wal_autocheckpoint=2048;PRAGMA journal_size_limit=67108864;")?;
        let version = |c: &Connection| -> Result<Option<i64>> {
            let has: bool = c.query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='nl_meta')",
                [], |r| r.get(0),
            )?;
            if !has { return Ok(None); }
            Ok(Some(c.query_row("SELECT version FROM nl_meta WHERE singleton=1", [], |r| r.get(0))?))
        };
        if version(&c)? != Some(2) {
            let tx = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            match version(&tx)? {
                None => {
                    tx.execute_batch(include_str!("schema.sql"))?;
                    crate::playlists::migrate(&tx)?;
                    if tx.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))? != "ok" {
                        return Err(Error::Corrupt);
                    }
                }
                Some(1) => {
                    tx.execute_batch("CREATE INDEX IF NOT EXISTS nl_albums_key ON nl_albums(key,id);")?;
                    crate::playlists::migrate(&tx)?;
                }
                Some(2) => {}
                _ => return Err(Error::Migration),
            }
            tx.commit()?;
        }
        Ok(Self { conn: c, path })
    }
    pub fn path(&self) -> &Path {
        &self.path
    }
    pub fn revision(&self) -> Result<LibraryRevision> {
        revision(&self.conn)
    }
    pub fn count(&self) -> Result<u64> {
        Ok(self
            .conn
            .query_row("SELECT count(*) FROM nl_items", [], |r| r.get::<_, i64>(0))?
            as u64)
    }
    pub fn reader(&self) -> Result<LibraryReader> {
        LibraryReader::open(&self.path)
    }
    pub fn integrity_check(&self) -> Result<()> {
        if self
            .conn
            .query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))?
            != "ok"
            || self.conn.prepare("PRAGMA foreign_key_check")?.exists([])?
        {
            return Err(Error::Corrupt);
        }
        Ok(())
    }
    pub fn checkpoint(&self) -> Result<(i64, i64, i64)> {
        Ok(self
            .conn
            .query_row("PRAGMA wal_checkpoint(PASSIVE)", [], |r| {
                Ok((r.get(0)?, r.get(1)?, r.get(2)?))
            })?)
    }
    /// Bounded synthetic/explicit metadata import, not a filesystem benchmark.
    pub fn import_metadata(&mut self, rows: &[Metadata]) -> Result<Vec<ItemId>> {
        if rows.len() > 128 {
            return Err(Error::Invalid("batch >128"));
        }
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let mut ids = Vec::with_capacity(rows.len());
        for m in rows {
            ids.push(put_item(&t, m, None, "explicit-metadata", None)?)
        }
        bump(&t, None, "metadata batch")?;
        t.commit()?;
        Ok(ids)
    }
    pub fn set_override(
        &mut self,
        id: ItemId,
        field: OverrideField,
        value: Option<&str>,
    ) -> Result<LibraryRevision> {
        if value.is_some_and(|v| v.len() > MAX_TEXT || v.contains('\0')) {
            return Err(Error::Invalid("override"));
        }
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let present: bool = t.query_row(
            "SELECT EXISTS(SELECT 1 FROM nl_items WHERE id=?)",
            [id.0],
            |r| r.get(0),
        )?;
        if !present {
            return Err(Error::Unavailable);
        }
        t.execute(
            "INSERT OR IGNORE INTO nl_overrides(item_id) VALUES(?)",
            [id.0],
        )?;
        match field {
            OverrideField::Title => {
                t.execute(
                    "UPDATE nl_overrides SET title=? WHERE item_id=?",
                    params![value, id.0],
                )?;
            }
            OverrideField::Artist | OverrideField::AlbumArtist => {
                let a = value.map(|v| label(&t, v)).transpose()?;
                let col = if matches!(field, OverrideField::Artist) {
                    "artist_id"
                } else {
                    "album_artist_id"
                };
                t.execute(
                    &format!("UPDATE nl_overrides SET {col}=? WHERE item_id=?"),
                    params![a, id.0],
                )?;
            }
            OverrideField::Album => {
                let aa: i64 = t.query_row(
                    "SELECT effective_album_artist FROM nl_items WHERE id=?",
                    [id.0],
                    |r| r.get(0),
                )?;
                let a = value.map(|v| album(&t, v, aa)).transpose()?;
                t.execute(
                    "UPDATE nl_overrides SET album_id=? WHERE item_id=?",
                    params![a, id.0],
                )?;
            }
        }
        project(&t, id.0)?;
        let rev = bump(&t, Some(id.0), "override")?;
        t.commit()?;
        Ok(rev)
    }
    /// Readers refuse search while repair is incomplete. Each commit touches at most
    /// 128 items; cancellation/crash leaves an explicit resumable repair state.
    pub fn rebuild_search(&mut self, cancel: &Cancellation) -> Result<()> {
        use std::fs::OpenOptions;
        use std::os::unix::fs::OpenOptionsExt;
        let repair_lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
            .open(self.path.with_extension("nl-repair.lock"))?;
        repair_lock.try_lock().map_err(|_| Error::Busy)?;
        let t = self
            .conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        t.execute("UPDATE nl_meta SET index_valid=0", [])?;
        bump(&t, None, "search repair started")?;
        t.commit()?;
        // Clear in bounded commits, including orphan/corrupt index rows. Search
        // remains explicitly unavailable until the complete projection is restored.
        loop {
            cancel.check()?;
            let t = self
                .conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            let ids = {
                let mut q = t.prepare("SELECT rowid FROM nl_fts LIMIT 128")?;
                q.query_map([], |r| r.get::<_, i64>(0))?
                    .collect::<rusqlite::Result<Vec<_>>>()?
            };
            if ids.is_empty() {
                t.commit()?;
                break;
            }
            for id in ids {
                t.execute("DELETE FROM nl_fts WHERE rowid=?", [id])?;
            }
            t.commit()?;
        }
        let mut last = 0;
        loop {
            cancel.check()?;
            let t = self
                .conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            let ids = {
                let mut q =
                    t.prepare("SELECT id FROM nl_items WHERE id>? ORDER BY id LIMIT 128")?;
                q.query_map([last], |r| r.get::<_, i64>(0))?
                    .collect::<rusqlite::Result<Vec<_>>>()?
            };
            if ids.is_empty() {
                t.execute("UPDATE nl_meta SET index_valid=1", [])?;
                bump(&t, None, "search repair complete")?;
                t.commit()?;
                break;
            }
            for id in ids {
                cancel.check()?;
                project(&t, id)?;
                last = id;
            }
            t.commit()?;
        }
        Ok(())
    }
    pub fn changes_since(
        &self,
        rev: LibraryRevision,
        limit: usize,
    ) -> Result<Vec<LibraryChangeEvent>> {
        if limit > MAX_PAGE {
            return Err(Error::Invalid("limit"));
        }
        let oldest: Option<i64> =
            self.conn
                .query_row("SELECT min(revision) FROM nl_changes", [], |r| r.get(0))?;
        if oldest.is_some_and(|x| rev.0 < x - 1) {
            return Err(Error::StaleRevision);
        }
        let mut s=self.conn.prepare("SELECT revision,item_id,kind FROM nl_changes WHERE revision>? ORDER BY revision,rowid LIMIT ?")?;
        let a = s
            .query_map(params![rev.0, limit as i64], |r| {
                Ok(LibraryChangeEvent {
                    revision: LibraryRevision(r.get(0)?),
                    item: r.get::<_, Option<i64>>(1)?.map(ItemId),
                    kind: r.get(2)?,
                })
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(a)
    }
    pub fn import_legacy(&mut self) -> Result<usize> {
        let has: bool = self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='library_tracks')",
            [],
            |r| r.get(0),
        )?;
        if !has {
            return Ok(0);
        }
        let mut last = String::new();
        let mut n = 0;
        loop {
            let batch = {
                let mut s=self.conn.prepare("SELECT path,title,artist,album,album_artist,duration,disc_no,track_no FROM library_tracks WHERE path>? ORDER BY path LIMIT 128")?;
                s.query_map([&last], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        Metadata {
                            title: r.get(1)?,
                            artists: vec![r.get(2)?],
                            album: r.get(3)?,
                            album_artist: r.get(4)?,
                            duration_ms: (r.get::<_, f64>(5)?.max(0.0) * 1000.0)
                                .min(i64::MAX as f64)
                                as i64,
                            disc: r.get::<_, i64>(6)?.max(0),
                            track: r.get::<_, i64>(7)?.max(0),
                            ..Metadata::default()
                        },
                    ))
                })?
                .collect::<rusqlite::Result<Vec<_>>>()?
            };
            if batch.is_empty() {
                break;
            }
            let t = self
                .conn
                .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            let before = n;
            for (path, m) in &batch {
                last = path.clone();
                if t.query_row(
                    "SELECT EXISTS(SELECT 1 FROM nl_items WHERE legacy_path=?)",
                    [path.as_bytes()],
                    |r| r.get::<_, bool>(0),
                )? {
                    continue;
                }
                let id = put_item(&t, m, None, "legacy-unknown-preserved", None)?;
                t.execute(
                    "UPDATE nl_items SET legacy_path=? WHERE id=?",
                    params![path.as_bytes(), id.0],
                )?;
                n += 1;
            }
            if n != before {
                bump(&t, None, "legacy import")?;
            }
            t.commit()?;
        }
        Ok(n)
    }
}
pub struct LibraryReader {
    pub(crate) conn: Connection,
}
impl LibraryReader {
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let conn = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )?;
        configure(&conn)?;
        Ok(Self { conn })
    }
    pub fn revision(&self) -> Result<LibraryRevision> {
        revision(&self.conn)
    }
    pub fn page(
        &mut self,
        sort: Sort,
        limit: usize,
        cursor: Option<&PaginationCursor>,
    ) -> Result<Page> {
        if limit == 0 || limit > MAX_PAGE {
            return Err(Error::Invalid("page size"));
        }
        if cursor.is_some_and(|c| c.key.text.len() > MAX_TEXT * 16) {
            return Err(Error::Invalid("cursor key"));
        }
        let t = self.conn.transaction()?;
        let rev = revision(&t)?;
        if cursor.is_some_and(|c| c.revision != rev || c.sort != sort) {
            return Err(Error::StaleRevision);
        }
        let empty = SortKey {
            text: String::new(),
            disc: -1,
            track: -1,
            id: 0,
        };
        let key = cursor.map_or(&empty, |c| &c.key);
        let order = if matches!(sort, Sort::RecentlyAdded) {
            "i.id DESC"
        } else if matches!(sort, Sort::Album(_)) {
            "i.disc,i.track,i.title_key,i.id"
        } else {
            "i.title_key,i.id"
        };
        let mut cond = catalog_visibility();
        let mut args = Vec::<rusqlite::types::Value>::new();
        if let Sort::Album(id) = sort {
            cond.push_str(" AND i.effective_album=?");
            args.push(id.0.into());
        }
        if let Sort::Artist(id) = sort {
            cond.push_str(
                " AND i.id IN (SELECT item_id FROM nl_effective_artists WHERE artist_id=?)",
            );
            args.push(id.0.into());
        }
        if cursor.is_some() {
            match sort {
                Sort::RecentlyAdded => {
                    cond.push_str(" AND i.id<?");
                    args.push(key.id.into())
                }
                Sort::Album(_) => {
                    cond.push_str(" AND (i.disc,i.track,i.title_key,i.id)>(?,?,?,?)");
                    args.extend([
                        key.disc.into(),
                        key.track.into(),
                        key.text.clone().into(),
                        key.id.into(),
                    ])
                }
                _ => {
                    cond.push_str(" AND (i.title_key,i.id)>(?,?)");
                    args.extend([key.text.clone().into(), key.id.into()])
                }
            }
        }
        args.push((limit as i64 + 1).into());
        let sql = format!(
            "SELECT {SUMMARY},i.title_key,i.disc,i.track FROM {JOINS} WHERE {cond} ORDER BY {order} LIMIT ?"
        );
        let mut s = t.prepare_cached(&sql)?;
        let mut mapped = s.query(rusqlite::params_from_iter(args))?;
        let mut values = Vec::new();
        let mut keys = Vec::new();
        while let Some(row) = mapped.next()? {
            values.push(summary(row)?);
            keys.push(SortKey {
                text: row.get(7)?,
                disc: row.get(8)?,
                track: row.get(9)?,
                id: row.get(0)?,
            });
        }
        drop(mapped);
        drop(s);
        let more = values.len() > limit;
        if more {
            let _ = values.pop();
            let _ = keys.pop();
        }
        let track_numbers = if matches!(sort, Sort::Album(_)) {
            keys.iter()
                .map(|key| (ItemId(key.id), (key.disc, key.track)))
                .collect()
        } else {
            Default::default()
        };
        let next = if more {
            keys.pop().map(|key| PaginationCursor {
                revision: rev,
                sort,
                key,
            })
        } else {
            None
        };
        t.commit()?;
        Ok(Page {
            revision: rev,
            rows: values,
            track_numbers,
            next,
        })
    }
    pub fn detail(&self, id: ItemId) -> Result<ItemDetail> {
        let tx = self.conn.unchecked_transaction()?;
        let detail = self.detail_snapshot(id)?;
        tx.commit()?;
        Ok(detail)
    }
    fn detail_snapshot(&self, id: ItemId) -> Result<ItemDetail> {
        let summary = self.conn.query_row(
            &format!("SELECT {SUMMARY} FROM {JOINS} WHERE i.id=?"),
            [id.0],
            summary,
        )?;
        let (title,artist,album,aa,duration,disc,track,year,genre,ov):(String,String,String,String,i64,i64,i64,String,String,Option<String>)=self.conn.query_row("SELECT i.raw_title,a.name,b.title,aa.name,i.duration_ms,i.disc,i.track,i.year,i.genre,o.title FROM nl_items i JOIN nl_artists a ON a.id=i.artist_id JOIN nl_albums b ON b.id=i.album_id JOIN nl_artists aa ON aa.id=i.album_artist_id LEFT JOIN nl_overrides o ON o.item_id=i.id WHERE i.id=?",[id.0],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?,r.get(6)?,r.get(7)?,r.get(8)?,r.get(9)?)))?;
        let art=self.conn.query_row("SELECT id,artwork FROM nl_representations WHERE item_id=? ORDER BY id DESC LIMIT 1",[id.0],|r|Ok(ArtworkReference{representation:RepresentationId(r.get(0)?),available:r.get(1)?,provenance:"embedded-reference-only"})).optional()?;
        let _ = artist;
        let artists=self.conn.prepare("SELECT a.name FROM nl_item_artists c JOIN nl_artists a ON a.id=c.artist_id WHERE c.item_id=? ORDER BY c.position")?.query_map([id.0],|r|r.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let overrides=self.conn.query_row("SELECT o.title,a.name,b.title,aa.name FROM nl_overrides o LEFT JOIN nl_artists a ON a.id=o.artist_id LEFT JOIN nl_albums b ON b.id=o.album_id LEFT JOIN nl_artists aa ON aa.id=o.album_artist_id WHERE o.item_id=?",[id.0],|r|Ok(UserOverrides{title:r.get(0)?,artist:r.get(1)?,album:r.get(2)?,album_artist:r.get(3)?})).optional()?.unwrap_or(UserOverrides{title:None,artist:None,album:None,album_artist:None});
        let (provenance, title_origin, possible_duplicate) = self.conn.query_row(
            "SELECT provenance,title_origin,possible_duplicate FROM nl_items WHERE id=?",
            [id.0],
            |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get::<_, Option<i64>>(2)?.map(ItemId),
                ))
            },
        )?;
        let (codec,container,sample_rate,channels,has_art):(String,String,i64,i64,bool)=self.conn.query_row("SELECT codec,container,sample_rate,channels,artwork FROM nl_representations WHERE item_id=? ORDER BY id DESC LIMIT 1",[id.0],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?))).optional()?.unwrap_or_default();
        Ok(ItemDetail {
            summary,
            album_id: AlbumId(self.conn.query_row(
                "SELECT effective_album FROM nl_items WHERE id=?", [id.0], |r| r.get(0),
            )?),
            artist_ids: self.conn.prepare(
                "SELECT artist_id FROM nl_effective_artists WHERE item_id=? ORDER BY artist_id",
            )?.query_map([id.0], |r| Ok(ArtistId(r.get(0)?)))?
                .collect::<rusqlite::Result<_>>()?,
            album_artist_id: ArtistId(self.conn.query_row(
                "SELECT effective_album_artist FROM nl_items WHERE id=?", [id.0], |r| r.get(0),
            )?),
            original: Metadata {
                title,
                artists,
                album,
                album_artist: aa,
                duration_ms: duration,
                disc,
                track,
                year,
                genre,
                codec,
                container,
                sample_rate,
                channels,
                artwork: has_art,
                title_computed: title_origin == "filename-computed",
            },
            user_title: ov,
            overrides,
            provenance,
            title_origin,
            possible_duplicate,
            artwork: art,
        })
    }
    pub fn artists(&self, prefix: &str, limit: usize) -> Result<Vec<ArtistSummary>> {
        if limit > MAX_PAGE || prefix.len() > 512 {
            return Err(Error::Invalid("prefix/limit"));
        }
        let p = normalize(prefix);
        let upper = format!("{p}\u{10ffff}");
        let mut s=self.conn.prepare("SELECT a.id,a.name,(SELECT count(*) FROM nl_effective_artists c WHERE c.artist_id=a.id) FROM nl_artists a WHERE key>=? AND key<? ORDER BY key,id LIMIT ?")?;
        Ok(s.query_map(params![p, upper, limit as i64], |r| {
            Ok(ArtistSummary {
                id: ArtistId(r.get(0)?),
                name: r.get(1)?,
                tracks: r.get(2)?,
                ambiguous_label_group: true,
            })
        })?
        .collect::<rusqlite::Result<_>>()?)
    }
    pub fn albums(&self, prefix: &str, limit: usize) -> Result<Vec<AlbumSummary>> {
        if limit > MAX_PAGE || prefix.len() > 512 {
            return Err(Error::Invalid("prefix/limit"));
        }
        let p = normalize(prefix);
        let upper = format!("{p}\u{10ffff}");
        let mut s=self.conn.prepare("SELECT b.id,b.title,a.name,(SELECT count(*) FROM nl_items i WHERE i.effective_album=b.id),b.artist_id FROM nl_albums b JOIN nl_artists a ON a.id=b.artist_id WHERE b.key>=? AND b.key<? ORDER BY b.key,b.id LIMIT ?")?;
        Ok(s.query_map(params![p, upper, limit as i64], |r| {
            Ok(AlbumSummary {
                id: AlbumId(r.get(0)?),
                title: r.get(1)?,
                artist: r.get(2)?,
                artist_id: ArtistId(r.get(4)?),
                tracks: r.get(3)?,
                ambiguous_label_group: true,
            })
        })?
        .collect::<rusqlite::Result<_>>()?)
    }
    pub fn resolve(
        &mut self,
        id: ItemId,
        expected: LibraryRevision,
    ) -> Result<ResolvedPlayableCandidate> {
        self.choose_source(id, expected, &Cancellation::default(), false, |candidate, _, _, _| {
            Ok(candidate)
        })
    }

    pub(crate) fn choose_source<T>(
        &mut self,
        id: ItemId,
        expected: LibraryRevision,
        cancel: &Cancellation,
        verify_alternate_bytes: bool,
        mut validate: impl FnMut(ResolvedPlayableCandidate, &Path, &Path, &str) -> Result<T>,
    ) -> Result<T> {
        cancel.check()?;
        let t = self.conn.transaction()?;
        if revision(&t)? != expected {
            return Err(Error::StaleRevision);
        }
        let uuid: Vec<u8> = t.query_row("SELECT uuid FROM nl_meta", [], |r| r.get(0))?;
        let mut hash = Sha256::new();
        hash.update(&uuid);
        hash.update(id.0.to_le_bytes());
        let mut canonical = [0; 16];
        canonical.copy_from_slice(&hash.finalize()[..16]);

        let result = {
            let mut locations = t.prepare_cached(
                "SELECT r.id,z.path,l.relative,r.digest,l.stamp,z.anchor,r.anchor
                 FROM nl_representations r JOIN nl_locations l ON l.rep_id=r.id
                 JOIN nl_roots z ON z.id=l.root_id
                 WHERE r.item_id=? AND l.state=0 AND z.status=0 AND r.eligible=1
                 ORDER BY r.id DESC,l.id",
            )?;
            let mut rows = locations.query([id.0])?;
            let mut first_error = None;
            loop {
                cancel.check()?;
                let Some(row) = rows.next()? else {
                    break Err(first_error.unwrap_or(Error::Unavailable));
                };
                let representation: i64 = row.get(0)?;
                let root = blob_path(row.get(1)?);
                let relative = blob_path(row.get(2)?);
                let digest: Vec<u8> = row.get(3)?;
                let expected_stamp: String = row.get(4)?;
                let root_anchor: String = row.get(5)?;
                let representation_anchor: Option<String> = row.get(6)?;
                let path = root.join(&relative);
                let attempt = (|| {
                    let stamp = Stamp::read(&std::fs::symlink_metadata(&path)?);
                    if format!("{stamp:?}") != expected_stamp {
                        // Unlinking another hard link changes ctime on this file.
                        // Only the descriptor authorizer may recover an alternate
                        // with the same physical identity and the indexed digest.
                        if !verify_alternate_bytes
                            || first_error.is_none()
                            || representation_anchor.is_none()
                            || stamp.physical_anchor() != representation_anchor
                        {
                            return Err(Error::SourceChanged);
                        }
                    }
                    let mut hash = Sha256::new();
                    hash.update(&uuid);
                    hash.update(representation.to_le_bytes());
                    let candidate = ResolvedPlayableCandidate {
                        item: id,
                        representation: RepresentationId(representation),
                        revision: expected,
                        path,
                        digest: digest.try_into().map_err(|_| Error::Corrupt)?,
                        stamp,
                        canonical,
                        selected: hash.finalize().into(),
                    };
                    validate(candidate, &root, &relative, &root_anchor)
                })();
                match attempt {
                    Err(error @ (Error::Unavailable | Error::SourceChanged | Error::Io(_))) => {
                        let _ = first_error.get_or_insert(error);
                    }
                    result => break result,
                }
            }
        };
        t.commit()?;
        let source = result?;
        cancel.check()?;
        if self.revision()? != expected {
            return Err(Error::StaleRevision);
        }
        Ok(source)
    }
}
pub(crate) fn blob_path(b: Vec<u8>) -> PathBuf {
    PathBuf::from(std::ffi::OsString::from_vec(b))
}
pub(crate) fn path_blob(p: &Path) -> &[u8] {
    p.as_os_str().as_bytes()
}

impl LibraryReader {
    pub fn entity_page(&mut self, kind: EntityKind, prefix: &str, limit: usize, cursor: Option<&EntityCursor>) -> Result<EntityPage> {
        if limit == 0 || limit > MAX_PAGE || prefix.len() > 512 { return Err(Error::Invalid("entity page")); }
        let prefix = normalize(prefix);
        let t = self.conn.transaction()?;
        let revision = revision(&t)?;
        if cursor.is_some_and(|c| c.revision != revision || c.kind != kind || c.prefix != prefix) { return Err(Error::StaleRevision); }
        let (key, id) = cursor.map_or(("", 0), |c| (c.key.as_str(), c.id));
        let visible = catalog_visibility();
        let sql = match kind {
            EntityKind::Artists => format!(
                "SELECT a.id,a.name, (SELECT count(*) FROM nl_effective_artists c JOIN nl_items i ON i.id=c.item_id
                 WHERE c.artist_id=a.id AND {visible}) || ' tracks' AS detail,a.key
                 FROM nl_artists a WHERE a.key>=?1 AND a.key<?2 AND (a.key,a.id)>(?3,?4)
                 AND EXISTS(SELECT 1 FROM nl_effective_artists c JOIN nl_items i ON i.id=c.item_id
                     WHERE c.artist_id=a.id AND {visible}) ORDER BY a.key,a.id LIMIT ?5"
            ),
            _ => format!(
                "SELECT b.id,b.title,a.name || ' · ' || (SELECT count(*) FROM nl_items i
                 WHERE i.effective_album=b.id AND {visible}) || ' tracks',b.key
                 FROM nl_albums b JOIN nl_artists a ON a.id=b.artist_id
                 WHERE b.key>=?1 AND b.key<?2 AND (b.key,b.id)>(?3,?4)
                 AND EXISTS(SELECT 1 FROM nl_items i WHERE i.effective_album=b.id AND {visible}
                     AND (?6=0 OR EXISTS(SELECT 1 FROM nl_effective_artists c WHERE c.item_id=i.id AND c.artist_id=?6)))
                 ORDER BY b.key,b.id LIMIT ?5"
            ),
        };
        let mut args: Vec<rusqlite::types::Value> = vec![prefix.clone().into(), format!("{prefix}\u{10ffff}").into(), key.to_string().into(), id.into(), ((limit+1) as i64).into()];
        if !matches!(kind, EntityKind::Artists) { args.push(match kind { EntityKind::ArtistAlbums(id) => id.0, _ => 0 }.into()); }
        let mut statement = t.prepare(&sql)?;
        let mut found = statement.query_map(rusqlite::params_from_iter(args), |r| Ok((EntitySummary { id:r.get(0)?, title:r.get(1)?, detail:r.get(2)? }, r.get::<_,String>(3)?)))?.collect::<rusqlite::Result<Vec<_>>>()?;
        drop(statement);
        let more = found.len()>limit;
        found.truncate(limit);
        let next = if more { found.last().map(|(row,key)| EntityCursor { revision,kind,prefix,key:key.clone(),id:row.id }) } else { None };
        t.commit()?;
        Ok(EntityPage { revision, rows:found.into_iter().map(|(r,_)|r).collect(), next })
    }
    pub fn album_heading(&self, id: AlbumId) -> Result<String> {
        Ok(self.conn.query_row("SELECT b.title,a.name,COALESCE((SELECT MIN(NULLIF(i.year,'')) FROM nl_items i WHERE i.effective_album=b.id),'') FROM nl_albums b JOIN nl_artists a ON a.id=b.artist_id WHERE b.id=?", [id.0], |r| {
            let (title,artist,year):(String,String,String)=(r.get(0)?,r.get(1)?,r.get(2)?);
            Ok(if year.is_empty() { format!("{title} · {artist}") } else { format!("{title} · {artist} · {year}") })
        })?)
    }
    /// Album title, artist, earliest year ("" when untagged) and the number of
    /// visible tracks: the separate facts behind `album_header`.
    pub fn album_facts(&self, id: AlbumId) -> Result<(String, String, String, i64)> {
        let visible = catalog_visibility();
        Ok(self.conn.query_row(
            &format!("SELECT b.title, a.name, coalesce(min(nullif(i.year,'')),''), count(i.id)
             FROM nl_albums b JOIN nl_artists a ON a.id=b.artist_id
             LEFT JOIN nl_items i ON i.effective_album=b.id AND {visible} WHERE b.id=? GROUP BY b.id"),
            [id.0], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
        )?)
    }
    pub fn album_header(&self, id: AlbumId) -> Result<(String, String)> {
        let (title, artist, year, count) = self.album_facts(id)?;
        let mut parts = [artist, year].into_iter().filter(|value| !value.is_empty()).collect::<Vec<_>>();
        parts.push(format!("{count} tracks"));
        Ok((title, parts.join(" · ")))
    }
    pub fn artist_heading(&self, id: ArtistId) -> Result<String> {
        Ok(self.conn.query_row("SELECT name FROM nl_artists WHERE id=?", [id.0], |r|r.get(0))?)
    }
}
