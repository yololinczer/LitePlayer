use crate::{
    store::{JOINS, SUMMARY, catalog_visibility, configure, revision, summary},
    *,
};
use rusqlite::{Connection, OpenFlags};
use std::{
    path::Path,
    sync::{
        Arc, Condvar, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SearchField {
    All,
    Title,
    Artist,
    Album,
    AlbumArtist,
}
#[derive(Clone, Debug)]
pub struct SearchQuery {
    pub text: String,
    pub field: SearchField,
    pub limit: usize,
    pub cursor: Option<SearchCursor>,
}
impl SearchQuery {
    pub fn new(text: impl Into<String>, limit: usize) -> Self {
        Self {
            text: text.into(),
            field: SearchField::All,
            limit,
            cursor: None,
        }
    }
}
#[derive(Clone, Debug)]
pub struct SearchHit {
    pub item: ItemSummary,
    pub rank: u8,
    pub score: f64,
}
/// Revision-bound continuation of the deterministic native search order.
#[derive(Clone, Debug)]
pub struct SearchCursor {
    pub revision: LibraryRevision,
    text: String,
    field: SearchField,
    rank: u8,
    score: f64,
    title: String,
    id: i64,
}
#[derive(Clone, Debug)]
pub struct SearchResults {
    pub revision: LibraryRevision,
    pub hits: Vec<SearchHit>,
    pub next: Option<SearchCursor>,
}
fn expression(q: &SearchQuery) -> Result<(String, String)> {
    if q.limit == 0 || q.limit > MAX_PAGE || q.text.len() > 512 {
        return Err(Error::Invalid("query limits"));
    }
    let n = normalize(&q.text);
    let tokens: Vec<_> = n.split_whitespace().collect();
    if tokens.len() > 32 {
        return Err(Error::Invalid("query tokens"));
    }
    let body = tokens
        .into_iter()
        .map(|t| format!("\"{t}\"*"))
        .collect::<Vec<_>>()
        .join(" AND ");
    let col = match q.field {
        SearchField::All => "",
        SearchField::Title => "title : ",
        SearchField::Artist => "artists : ",
        SearchField::Album => "album : ",
        SearchField::AlbumArtist => "album_artist : ",
    };
    Ok((
        n,
        if body.is_empty() {
            body
        } else {
            format!("{col}({body})")
        },
    ))
}
impl LibraryReader {
    pub fn search(&mut self, q: &SearchQuery, cancel: &Cancellation) -> Result<SearchResults> {
        cancel.check()?;
        let token = cancel.clone();
        self.search_when(q, move || token.cancelled())
    }
    pub(crate) fn search_when(
        &mut self,
        q: &SearchQuery,
        cancel: impl FnMut() -> bool + Send + 'static,
    ) -> Result<SearchResults> {
        let (normal, fts) = expression(q)?;
        self.conn.progress_handler(1000, Some(cancel))?;
        let result = (|| {
            let t = self.conn.transaction()?;
            let revision = revision(&t)?;
            if q.cursor.as_ref().is_some_and(|c| c.revision != revision) {
                return Err(Error::StaleRevision);
            }
            if q.cursor.as_ref().is_some_and(|c| c.text != normal || c.field != q.field) {
                return Err(Error::Invalid("search cursor query"));
            }
            if !t.query_row("SELECT index_valid FROM nl_meta", [], |r| {
                r.get::<_, bool>(0)
            })? {
                return Err(Error::Unavailable);
            }
            if fts.is_empty() {
                t.commit()?;
                return Ok(SearchResults {
                    revision,
                    hits: Vec::new(),
                    next: None,
                });
            }
            // Local evidence avoids corpus-wide BM25 document-frequency work on
            // every keystroke. Rank classes still dominate the weighted score.
            let tokens = normal.split_whitespace().collect::<Vec<_>>();
            let mut evidence = Vec::with_capacity(tokens.len() * 4);
            for (column, weight) in [
                ("title", 8),
                ("artists", 4),
                ("album", 2),
                ("album_artist", 1),
            ] {
                for i in 0..tokens.len() {
                    evidence.push(format!(
                        "CASE WHEN instr(' '||nl_fts.{column},?{})>0 THEN {weight} ELSE 0 END",
                        i + 9
                    ));
                }
            }
            let score = format!("-({})", evidence.join("+"));
            let visible = catalog_visibility();
            let sql = format!(
                "WITH ranked AS MATERIALIZED (
                    SELECT nl_fts.rowid AS id, CASE WHEN nl_fts.title=?2 THEN 0
                       WHEN substr(nl_fts.title,1,length(?2))=?2 THEN 1 ELSE 2 END AS priority,
                       {score} AS score FROM nl_fts JOIN nl_items i ON i.id=nl_fts.rowid
                    WHERE nl_fts MATCH ?1 AND {visible}
                      AND (?4 IS NULL OR (priority,{score},nl_fts.title,nl_fts.rowid)>(?4,?5,?6,?7))
                    ORDER BY priority,score,nl_fts.title,nl_fts.rowid LIMIT ?3
                 ) SELECT {SUMMARY},ranked.priority,ranked.score FROM {JOINS}
                   JOIN ranked ON ranked.id=i.id ORDER BY ranked.priority,ranked.score,i.title_key,i.id"
            );
            let mut args = vec![
                rusqlite::types::Value::Text(fts),
                normal.clone().into(),
                ((q.limit + 1) as i64).into(),
                q.cursor.as_ref().map_or(rusqlite::types::Value::Null, |c| (c.rank as i64).into()),
                q.cursor.as_ref().map_or(0.0, |c| c.score).into(),
                q.cursor.as_ref().map_or_else(String::new, |c| c.title.clone()).into(),
                q.cursor.as_ref().map_or(0, |c| c.id).into(),
                // Reserve ?8 so token evidence starts at ?9.
                rusqlite::types::Value::Null,
            ];
            args.extend(
                tokens
                    .iter()
                    .map(|token| rusqlite::types::Value::Text(format!(" {token}"))),
            );
            let mut s = t.prepare_cached(&sql)?;
            let mut hits = s
                .query_map(rusqlite::params_from_iter(args), |r| {
                    Ok(SearchHit {
                        item: summary(r)?,
                        rank: r.get(7)?,
                        score: r.get(8)?,
                    })
                })?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            drop(s);
            t.commit()?;
            let more = hits.len() > q.limit;
            hits.truncate(q.limit);
            let next = if more { hits.last().map(|h| SearchCursor {
                revision, text: normal, field: q.field, rank: h.rank,
                score: h.score, title: normalize(&h.item.title), id: h.item.id.0,
            }) } else { None };
            Ok(SearchResults { revision, hits, next })
        })();
        self.conn.progress_handler(0, None::<fn() -> bool>)?;
        if !self.conn.is_autocommit() {
            self.conn.execute_batch("ROLLBACK")?;
        }
        result
    }
    pub fn explain_search(&self, q: &SearchQuery) -> Result<Vec<String>> {
        let (_, fts) = expression(q)?;
        let mut s = self
            .conn
            .prepare("EXPLAIN QUERY PLAN SELECT rowid FROM nl_fts WHERE nl_fts MATCH ? LIMIT 50")?;
        Ok(s.query_map([fts], |r| r.get(3))?
            .collect::<rusqlite::Result<_>>()?)
    }
}
#[derive(Debug)]
pub struct SearchPublication {
    pub generation: u64,
    pub results: Result<SearchResults>,
    pub accepted_to_execution_ns: u64,
    pub execution_ns: u64,
    pub materialized_to_publication_ns: u64,
}
struct Request {
    generation: u64,
    query: SearchQuery,
    accepted: Instant,
}
struct State {
    pending: Option<Request>,
    result: Option<SearchPublication>,
}
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    generation: AtomicU64,
    stop: AtomicBool,
}
/// Explicitly started single reader worker, one replaceable request and one result.
/// No writer/other connection is interrupted. Search replacement has no playback side effects.
pub struct SearchService {
    shared: Arc<Shared>,
    worker: Option<JoinHandle<()>>,
}
impl SearchService {
    pub fn start(path: impl AsRef<Path>) -> Result<Self> {
        // Open synchronously first so errors are visible rather than abandoned in a worker.
        let conn = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )?;
        configure(&conn)?;
        let shared = Arc::new(Shared {
            state: Mutex::new(State {
                pending: None,
                result: None,
            }),
            changed: Condvar::new(),
            generation: AtomicU64::new(0),
            stop: AtomicBool::new(false),
        });
        let task = shared.clone();
        let worker = thread::Builder::new()
            .name("liteplayer-library-search".into())
            .spawn(move || {
                let mut reader = LibraryReader { conn };
                loop {
                    let request = {
                        let mut s = task.state.lock().unwrap();
                        while s.pending.is_none() && !task.stop.load(Ordering::Acquire) {
                            s = task.changed.wait(s).unwrap();
                        }
                        if task.stop.load(Ordering::Acquire) {
                            break;
                        }
                        s.pending.take().unwrap()
                    };
                    let start = Instant::now();
                    let current = task.clone();
                    let generation = request.generation;
                    let result = reader.search_when(&request.query, move || {
                        current.stop.load(Ordering::Acquire)
                            || current.generation.load(Ordering::Acquire) != generation
                    });
                    let done = Instant::now();
                    let mut s = task.state.lock().unwrap();
                    if !task.stop.load(Ordering::Acquire)
                        && task.generation.load(Ordering::Acquire) == generation
                    {
                        s.result = Some(SearchPublication {
                            generation,
                            results: result,
                            accepted_to_execution_ns: start
                                .duration_since(request.accepted)
                                .as_nanos()
                                as u64,
                            execution_ns: done.duration_since(start).as_nanos() as u64,
                            materialized_to_publication_ns: done.elapsed().as_nanos() as u64,
                        });
                        task.changed.notify_all();
                    }
                }
            })?;
        Ok(Self {
            shared,
            worker: Some(worker),
        })
    }
    pub fn submit(&self, query: SearchQuery) -> Result<u64> {
        expression(&query)?;
        let mut s = self.shared.state.lock().unwrap();
        if self.shared.stop.load(Ordering::Acquire) {
            return Err(Error::Cancelled);
        }
        let generation = self
            .shared
            .generation
            .load(Ordering::Acquire)
            .checked_add(1)
            .ok_or(Error::Exhausted)?;
        self.shared.generation.store(generation, Ordering::Release);
        s.pending = Some(Request {
            generation,
            query,
            accepted: Instant::now(),
        });
        s.result = None;
        self.shared.changed.notify_all();
        Ok(generation)
    }
    pub fn cancel(&self) -> Result<()> {
        let mut s = self.shared.state.lock().unwrap();
        let generation = self
            .shared
            .generation
            .load(Ordering::Acquire)
            .checked_add(1)
            .ok_or(Error::Exhausted)?;
        self.shared.generation.store(generation, Ordering::Release);
        s.pending = None;
        s.result = None;
        self.shared.changed.notify_all();
        Ok(())
    }
    pub fn wait(&self, generation: u64, timeout: Duration) -> Result<Option<SearchPublication>> {
        let deadline = Instant::now() + timeout;
        let mut s = self.shared.state.lock().unwrap();
        loop {
            if self.shared.generation.load(Ordering::Acquire) != generation {
                return Err(Error::Cancelled);
            }
            if s.result
                .as_ref()
                .is_some_and(|r| r.generation == generation)
            {
                return Ok(s.result.take());
            }
            let now = Instant::now();
            if now >= deadline {
                return Ok(None);
            }
            s = self
                .shared
                .changed
                .wait_timeout(s, deadline - now)
                .unwrap()
                .0;
        }
    }
    pub fn shutdown(&mut self) -> Result<()> {
        {
            let _guard = self.shared.state.lock().unwrap();
            self.shared.stop.store(true, Ordering::Release);
            self.shared.changed.notify_all();
        }
        if let Some(w) = self.worker.take() {
            w.join()
                .map_err(|_| Error::Invalid("search worker panic"))?;
        }
        Ok(())
    }
}
impl Drop for SearchService {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}
