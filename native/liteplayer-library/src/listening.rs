use crate::{
    ItemId, ItemSummary, Library, LibraryReader, LibraryRevision, Result,
    store::{JOINS, SUMMARY, bump, catalog_visibility, revision, summary},
};
use rusqlite::{OptionalExtension, TransactionBehavior, params};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ListeningView {
    Favorites,
    History,
    Recommendations,
}

const SCHEMA: &str = "
    CREATE TABLE IF NOT EXISTS nl_listening(
        item_id INTEGER PRIMARY KEY REFERENCES nl_items(id) ON DELETE CASCADE,
        favorite INTEGER NOT NULL DEFAULT 0 CHECK(favorite IN (0,1)),
        plays INTEGER NOT NULL DEFAULT 0 CHECK(plays >= 0),
        last_played INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS nl_listening_recent ON nl_listening(last_played DESC, item_id)
        WHERE plays > 0;
";

impl Library {
    pub fn init_listening(&self) -> Result<()> {
        self.conn.execute_batch(SCHEMA)?;
        Ok(())
    }

    pub fn toggle_favorite(&mut self, item: ItemId) -> Result<bool> {
        self.init_listening()?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let favorite = tx
            .query_row(
                "INSERT INTO nl_listening(item_id, favorite)
             SELECT id, 1 FROM nl_items WHERE id=?1
             ON CONFLICT(item_id) DO UPDATE SET favorite = 1 - favorite RETURNING favorite",
                [item.0],
                |row| row.get(0),
            )
            .optional()?
            .ok_or(crate::Error::Unavailable)?;
        bump(&tx, Some(item.0), "favorite")?;
        tx.commit()?;
        Ok(favorite)
    }

    pub fn record_listen(&self, item: ItemId, time_ms: i64) -> Result<()> {
        self.conn.execute(
            "INSERT INTO nl_listening(item_id, plays, last_played)
             SELECT id, 1, ?2 FROM nl_items WHERE id=?1
             ON CONFLICT(item_id) DO UPDATE SET
               plays = min(plays + 1, 1000000000),
               last_played = max(last_played, excluded.last_played)",
            params![item.0, time_ms],
        )?;
        Ok(())
    }
}

impl LibraryReader {
    pub fn listening_page(
        &self,
        view: ListeningView,
        query: &str,
        offset: usize,
        expected: Option<LibraryRevision>,
    ) -> Result<(LibraryRevision, Vec<ItemSummary>, bool)> {
        let tx = self.conn.unchecked_transaction()?;
        let revision = revision(&tx)?;
        if expected.is_some_and(|expected| expected != revision) {
            return Err(crate::Error::StaleRevision);
        }
        let exists: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='nl_listening')",
            [],
            |row| row.get(0),
        )?;
        if !exists {
            return Ok((revision, Vec::new(), false));
        }
        let recommendations = "
            WITH preferred AS MATERIALIZED (
                SELECT p.effective_artist, sum(h.plays + 10 * h.favorite) AS weight
                FROM nl_listening h JOIN nl_items p ON p.id=h.item_id
                GROUP BY p.effective_artist
                ORDER BY weight DESC LIMIT 40
            )";
        let (prefix, join, filter, order) = match view {
            ListeningView::Favorites => (
                "",
                "JOIN nl_listening h ON h.item_id=i.id",
                "h.favorite=1",
                "i.title_key, i.id",
            ),
            ListeningView::History => (
                "",
                "JOIN nl_listening h ON h.item_id=i.id",
                "h.plays>0",
                "h.last_played DESC, i.id",
            ),
            ListeningView::Recommendations => (
                recommendations,
                "JOIN preferred p ON p.effective_artist=i.effective_artist
                 LEFT JOIN nl_listening h ON h.item_id=i.id",
                "coalesce(h.favorite,0)=0 AND EXISTS(
                    SELECT 1 FROM nl_representations r JOIN nl_locations l ON l.rep_id=r.id
                    JOIN nl_roots z ON z.id=l.root_id
                    WHERE r.item_id=i.id AND r.eligible=1 AND l.state=0 AND z.status=0
                )",
                "(coalesce(h.plays,0)>0), p.weight DESC, coalesce(h.last_played,0), i.title_key, i.id",
            ),
        };
        let mut statement = tx.prepare(&format!(
            "{prefix} SELECT {SUMMARY} FROM {JOINS} {join} WHERE ({filter}) AND {}
             AND (?1 = '' OR instr(i.title_key, ?1)>0 OR instr(a.key, ?1)>0 OR instr(b.key, ?1)>0)
             ORDER BY {order} LIMIT 101 OFFSET ?2",
            catalog_visibility(),
        ))?;
        let mut rows = statement
            .query_map(
                params![
                    crate::normalize(query),
                    i64::try_from(offset).unwrap_or(i64::MAX)
                ],
                summary,
            )?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        let next = rows.len() > 100;
        rows.truncate(100);
        Ok((revision, rows, next))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn favorites_and_local_history_survive_reopening_a_legacy_profile() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("liteplayer-listening-{stamp}"));
        fs::create_dir(&dir).unwrap();
        let database = dir.join("profile.db");
        let mut library = Library::open(&database).unwrap();
        library
            .import_metadata(&[crate::Metadata {
                title: "Test track".into(),
                ..Default::default()
            }])
            .unwrap();
        let mut reader = library.reader().unwrap();
        let item = reader.page(crate::Sort::Title, 1, None).unwrap().rows[0].id;
        assert!(
            reader
                .listening_page(ListeningView::Favorites, "", 0, None)
                .unwrap()
                .1
                .is_empty()
        );
        assert!(library.toggle_favorite(item).unwrap());
        library.record_listen(item, 1500).unwrap();
        drop(reader);
        drop(library);

        let mut library = Library::open(&database).unwrap();
        let reader = library.reader().unwrap();
        for view in [ListeningView::Favorites, ListeningView::History] {
            let rows = reader.listening_page(view, "test", 0, None).unwrap().1;
            assert_eq!(rows.iter().map(|row| row.id).collect::<Vec<_>>(), [item]);
        }
        assert!(!library.toggle_favorite(item).unwrap());
        assert!(
            reader
                .listening_page(ListeningView::Favorites, "", 0, None)
                .unwrap()
                .1
                .is_empty()
        );
        library.integrity_check().unwrap();
        drop(reader);
        drop(library);
        fs::remove_dir_all(dir).unwrap();
    }
}
