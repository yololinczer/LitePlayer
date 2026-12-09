//! Optional RC3 extension of the v2 catalog. Older readers can still open it.
use crate::{
    Cancellation, Error, ItemId, Library, LibraryReader, LibraryRevision, PlaylistEntryId,
    PlaylistId, Result, store,
};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};

pub(crate) fn has_table(conn: &Connection) -> Result<bool> {
    Ok(conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='nl_source_choices')",
        [],
        |row| row.get(0),
    )?)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PlaylistSourceMatch {
    Local(PlaylistEntryId, ItemId),
    Online(PlaylistEntryId, String, String),
}

pub(crate) fn clear(conn: &Connection, entry: PlaylistEntryId) -> Result<()> {
    if has_table(conn)? {
        conn.execute("DELETE FROM nl_source_choices WHERE entry_id=?1", [entry.0])?;
    }
    Ok(())
}

impl LibraryReader {
    pub fn confirmed_online_source(
        &self,
        entry: PlaylistEntryId,
    ) -> Result<Option<(String, String)>> {
        // The read snapshot also covers table creation by a concurrent confirmation.
        let tx = self.conn.unchecked_transaction()?;
        if !has_table(&tx)? {
            return Ok(None);
        }
        let choice = tx
            .query_row(
                "SELECT provider, locator FROM nl_source_choices WHERE entry_id=?1",
                [entry.0],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        tx.commit()?;
        Ok(choice)
    }

    pub fn confirmed_local_source(&self, entry: PlaylistEntryId) -> Result<Option<crate::ItemId>> {
        Ok(self.conn.query_row(
            "SELECT item_id FROM nl_playlist_entries WHERE id=?1 AND match_kind='manual' AND item_id IS NOT NULL",
            [entry.0],
            |row| Ok(crate::ItemId(row.get(0)?)),
        ).optional()?)
    }
}

impl Library {
    pub fn confirm_online_source(
        &mut self,
        entry: PlaylistEntryId,
        provider: &str,
        locator: &str,
        cancel: &Cancellation,
    ) -> Result<()> {
        cancel.check()?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        validate_reference(provider, locator)?;
        ensure_table(&tx)?;
        save_online(&tx, entry, provider, locator)?;
        store::bump(&tx, None, "playlist source")?;
        cancel.check()?;
        tx.commit()?;
        Ok(())
    }

    /// Attach a playable local file while respecting concurrent playlist edits.
    pub fn attach_playlist_audio(
        &mut self,
        playlist: PlaylistId,
        entries: &[(PlaylistEntryId, i64, ItemId)],
        item: ItemId,
        downloaded: bool,
    ) -> Result<usize> {
        let tx = self.conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let available: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM nl_representations r
             JOIN nl_locations l ON l.rep_id=r.id JOIN nl_roots z ON z.id=l.root_id
             WHERE r.item_id=?1 AND r.eligible=1 AND l.state=0 AND z.status=0)",
            [item.0],
            |row| row.get(0),
        )?;
        if !available {
            return Err(Error::Unavailable);
        }
        let kind = if downloaded { "downloaded" } else { "local-copy" };
        let mut changed = 0;
        for (entry, recording, previous) in entries {
            changed += tx.execute(
                "UPDATE nl_playlist_entries SET item_id=?1,match_kind=?6
                 WHERE id=?2 AND playlist_id=?3 AND recording_id=?4 AND coalesce(item_id,0)=?5
                   AND (coalesce(item_id,0)!=?1 OR match_kind!=?6)",
                params![item.0, entry.0, playlist.0, recording, previous.0, kind],
            )?;
        }
        if changed > 0 {
            store::bump(&tx, None, "playlist local audio")?;
        }
        tx.commit()?;
        Ok(changed)
    }

    /// Commit a preview as one edit. A concurrent playlist/source edit or scan
    /// invalidates the preview, including changes made from another window.
    pub fn apply_playlist_source_matches(
        &mut self,
        playlist: PlaylistId,
        revision: LibraryRevision,
        matches: &[PlaylistSourceMatch],
        cancel: &Cancellation,
    ) -> Result<()> {
        cancel.check()?;
        if matches.is_empty() {
            return Ok(());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if store::revision(&tx)? != revision {
            return Err(Error::StaleRevision);
        }
        if matches
            .iter()
            .any(|m| matches!(m, PlaylistSourceMatch::Online(..)))
        {
            ensure_table(&tx)?;
        }
        let online_exists = has_table(&tx)?;
        let mut seen = std::collections::HashSet::new();
        for choice in matches {
            cancel.check()?;
            let entry = match choice {
                PlaylistSourceMatch::Local(entry, _) | PlaylistSourceMatch::Online(entry, ..) => {
                    *entry
                }
            };
            let eligible: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM nl_playlist_entries WHERE id=?1 AND playlist_id=?2
                     AND recording_id IS NOT NULL AND match_kind!='manual')",
                params![entry.0, playlist.0],
                |row| row.get(0),
            )?;
            let has_online = online_exists
                && tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM nl_source_choices WHERE entry_id=?1)",
                    [entry.0],
                    |row| row.get::<_, bool>(0),
                )?;
            if !eligible || has_online || !seen.insert(entry.0) {
                return Err(Error::Unavailable);
            }
            match choice {
                PlaylistSourceMatch::Local(_, item) => {
                    if !crate::matcher::is_exact_playlist_match(&tx, entry, *item, cancel)? {
                        return Err(Error::Unavailable);
                    }
                    tx.execute(
                        "UPDATE nl_playlist_entries SET item_id=?1,match_kind='exact' WHERE id=?2",
                        params![item.0, entry.0],
                    )?;
                }
                PlaylistSourceMatch::Online(_, provider, locator) => {
                    if !matches!(provider.as_str(), "archive" | "own-server" | "yt-dlp") {
                        return Err(Error::Invalid("provider does not supply catalog audio"));
                    }
                    validate_reference(provider, locator)?;
                    save_online(&tx, entry, provider, locator)?;
                }
            }
        }
        store::bump(&tx, None, "playlist sources")?;
        cancel.check()?;
        tx.commit()?;
        Ok(())
    }
}

fn validate_reference(provider: &str, locator: &str) -> Result<()> {
    if !matches!(
        provider,
        "https" | "soundcloud" | "youtube" | "archive" | "own-server" | "yt-dlp"
    ) || locator.is_empty()
        || locator.len() > 2048
        || locator.chars().any(char::is_control)
    {
        return Err(Error::Invalid("invalid source reference"));
    }
    if provider == "yt-dlp"
        && (locator.len() != 11
            || !locator
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')))
    {
        return Err(Error::Invalid("invalid YouTube video identifier"));
    }
    Ok(())
}

fn ensure_table(conn: &Connection) -> Result<()> {
    let legacy_schema = conn
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='nl_source_choices'",
            [],
            |row| row.get::<_, String>(0),
        )
        .optional()?
        .is_some_and(|sql| !sql.contains("'yt-dlp'"));
    if legacy_schema {
        conn.execute_batch("ALTER TABLE nl_source_choices RENAME TO nl_source_choices_legacy;")?;
    }
    conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS nl_source_choices(
                entry_id INTEGER PRIMARY KEY REFERENCES nl_playlist_entries(id) ON DELETE CASCADE,
                provider TEXT NOT NULL CHECK(provider IN ('https','soundcloud','youtube','archive','own-server','yt-dlp')),
                locator TEXT NOT NULL CHECK(length(locator) BETWEEN 1 AND 2048)
             );",
        )?;
    if legacy_schema {
        conn.execute_batch(
                "INSERT INTO nl_source_choices SELECT entry_id, provider, locator FROM nl_source_choices_legacy;
                 DROP TABLE nl_source_choices_legacy;",
            )?;
    }
    Ok(())
}

fn save_online(
    conn: &Connection,
    entry: PlaylistEntryId,
    provider: &str,
    locator: &str,
) -> Result<()> {
    let changed = conn.execute(
            "INSERT INTO nl_source_choices(entry_id,provider,locator)
             SELECT id,?2,?3 FROM nl_playlist_entries WHERE id=?1 AND recording_id IS NOT NULL
             ON CONFLICT(entry_id) DO UPDATE SET provider=excluded.provider, locator=excluded.locator",
            params![entry.0, provider, locator],
        )?;
    if changed != 1 {
        return Err(Error::Unavailable);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ImportResult, PlaylistEdit, preview_playlist};

    #[test]
    fn online_choices_are_scoped_to_playlist_occurrences_and_survive_reopen() {
        let dir =
            std::env::temp_dir().join(format!("liteplayer-source-choices-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let database = dir.join("library.db");
        let csv = dir.join("playlist.csv");
        std::fs::write(
            &csv,
            "Track Name,Artist Name(s)\nTrack,Artist\nTrack,Artist\n",
        )
        .unwrap();
        let cancel = Cancellation::default();
        let mut library = Library::open(&database).unwrap();
        let playlist = preview_playlist(&csv, &cancel).unwrap();
        let ImportResult::Created(id) = library
            .import_playlist(&playlist, "Saved sources", false, &cancel)
            .unwrap()
        else {
            panic!("expected a new playlist")
        };
        let reader = library.reader().unwrap();
        let rows = reader.playlist_tracks(id).unwrap().2;
        let [first, second] = [rows[0].entry, rows[1].entry];
        assert_eq!(reader.confirmed_online_source(first).unwrap(), None);
        // RC3 restricted the provider names in an optional extension table.
        library
            .conn
            .execute_batch(
                "CREATE TABLE nl_source_choices(
                entry_id INTEGER PRIMARY KEY REFERENCES nl_playlist_entries(id) ON DELETE CASCADE,
                provider TEXT NOT NULL CHECK(provider IN ('https','soundcloud','youtube')),
                locator TEXT NOT NULL
             );",
            )
            .unwrap();
        library
            .conn
            .execute(
                "INSERT INTO nl_source_choices VALUES(?1, 'youtube', 'abcdefghijk')",
                [second.0],
            )
            .unwrap();

        library
            .confirm_online_source(first, "archive", "item/recording.mp3", &cancel)
            .unwrap();
        assert_eq!(
            reader.confirmed_online_source(second).unwrap(),
            Some(("youtube".into(), "abcdefghijk".into()))
        );
        library
            .confirm_online_source(second, "soundcloud", "soundcloud:tracks:123", &cancel)
            .unwrap();
        library
            .confirm_online_source(first, "https", "https://example.com/song.flac", &cancel)
            .unwrap();
        let cancelled = Cancellation::default();
        cancelled.cancel();
        assert!(matches!(
            library.confirm_online_source(first, "youtube", "abcdefghijk", &cancelled),
            Err(Error::Cancelled)
        ));
        assert!(matches!(
            library.confirm_online_source(PlaylistEntryId(-1), "youtube", "abcdefghijk", &cancel),
            Err(Error::Unavailable)
        ));
        drop(reader);
        drop(library);

        let mut library = Library::open(&database).unwrap();
        let reader = library.reader().unwrap();
        assert_eq!(
            reader.confirmed_online_source(first).unwrap(),
            Some(("https".into(), "https://example.com/song.flac".into()))
        );
        assert_eq!(
            reader.confirmed_online_source(second).unwrap(),
            Some(("soundcloud".into(), "soundcloud:tracks:123".into()))
        );
        assert_eq!(reader.playlist_tracks(id).unwrap().2.len(), 2);
        assert!(matches!(
            library.confirm_online_source(first, "yt-dlp", "https://example.com", &cancel),
            Err(Error::Invalid(_))
        ));
        library
            .confirm_online_source(first, "yt-dlp", "abcDEF_1234", &cancel)
            .unwrap();
        assert_eq!(
            reader.confirmed_online_source(first).unwrap(),
            Some(("yt-dlp".into(), "abcDEF_1234".into()))
        );
        assert_eq!(
            reader.confirmed_online_source(second).unwrap(),
            Some(("soundcloud".into(), "soundcloud:tracks:123".into()))
        );
        library
            .edit_playlist(PlaylistEdit::Remove(id, first))
            .unwrap();
        assert_eq!(reader.confirmed_online_source(first).unwrap(), None);
        library.integrity_check().unwrap();
        drop(reader);
        drop(library);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
