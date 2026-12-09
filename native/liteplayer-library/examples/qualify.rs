//! Reproducible headless measurement/fixture tool. Never opens a default user path.
use liteplayer_library::*;
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
fn resources() -> Value {
    let smaps = fs::read_to_string("/proc/self/smaps_rollup").unwrap();
    let value = |key: &str| {
        smaps
            .lines()
            .find_map(|l| {
                l.strip_prefix(key)
                    .and_then(|s| s.split_whitespace().next()?.parse::<u64>().ok())
            })
            .unwrap_or(0)
    };
    json!({"rss_kib":value("Rss:"),"pss_kib":value("Pss:"),"fds":fs::read_dir("/proc/self/fd").unwrap().count(),"threads":fs::read_dir("/proc/self/task").unwrap().count(),"stat":fs::read_to_string("/proc/self/stat").unwrap()})
}
fn metadata(i: usize) -> Metadata {
    let mut m = Metadata {
        title: format!("Track {i:08}"),
        artists: vec![format!("Artist {}", i % 2000), format!("Guest {}", i % 137)],
        album: format!("Compilation {}", i % 5000),
        album_artist: format!("Various Artists {}", i % 23),
        disc: (i % 4 + 1) as i64,
        track: (i % 23 + 1) as i64,
        duration_ms: 180000 + (i % 30000) as i64,
        genre: format!("Genre {}", i % 12),
        ..Default::default()
    };
    if i % 47 == 0 {
        m.title = format!("Жёлтые листья {i:08}");
        m.artists = vec!["Алёна Свиридова".into()];
    }
    if i % 101 == 0 {
        m.artists = vec!["100 gecs".into()];
        m.album = "10,000 gecs".into();
    }
    if i % 211 == 0 {
        m.title = format!("Beyoncé Straße étoile {i:08}");
    }
    if i % 97 == 0 {
        m.title = format!("Ambiguous title {}", i % 11);
    }
    if i % 1009 == 0 {
        m.title.push_str(&" длинный путь Unicode ".repeat(20));
    }
    if i % 997 == 0 {
        m.title = String::new();
    }
    m
}
fn timed(f: impl FnOnce() -> usize) -> Value {
    let s = Instant::now();
    let count = f();
    json!({"ns":s.elapsed().as_nanos()as u64,"rows":count})
}
fn seed(db: &Path, n: usize) -> Value {
    assert!(!db.exists());
    let before = resources();
    let start = Instant::now();
    let mut l = Library::open(db).unwrap();
    let create_ns = start.elapsed().as_nanos() as u64;
    let mut batches = Vec::new();
    for at in (0..n).step_by(128) {
        let rows = (at..n.min(at + 128)).map(metadata).collect::<Vec<_>>();
        let now = Instant::now();
        l.import_metadata(&rows).unwrap();
        batches.push(now.elapsed().as_nanos() as u64);
    }
    l.integrity_check().unwrap();
    let checkpoint = Instant::now();
    let result = l.checkpoint().unwrap();
    let checkpoint_ns = checkpoint.elapsed().as_nanos() as u64;
    let c = Connection::open(db).unwrap();
    let footprint = c
        .prepare("SELECT name,sum(pgsize) FROM dbstat GROUP BY name ORDER BY name")
        .unwrap()
        .query_map([], |r| {
            Ok(json!({"name":r.get::<_,String>(0)?,"bytes":r.get::<_,i64>(1)?}))
        })
        .unwrap()
        .collect::<rusqlite::Result<Vec<_>>>()
        .unwrap();
    json!({"kind":"synthetic metadata import, not filesystem scan","n":n,"create_ns":create_ns,"total_ns":start.elapsed().as_nanos()as u64,"batch_ns":batches,"checkpoint_ns":checkpoint_ns,"checkpoint":result,"database_bytes":fs::metadata(db).unwrap().len(),"objects":footprint,"before":before,"after":resources()})
}
fn query(db: &Path, repeats: usize) -> Value {
    let before = resources();
    let start = Instant::now();
    let l = Library::open(db).unwrap();
    let open_ns = start.elapsed().as_nanos() as u64;
    let mut r = l.reader().unwrap();
    let first = timed(|| {
        r.search(
            &SearchQuery::new("Track 00000042", 100),
            &Cancellation::default(),
        )
        .unwrap()
        .hits
        .len()
    });
    let mut rows = Vec::new();
    for (label, text, field) in [
        ("exact", "Track 00000042", SearchField::All),
        ("prefix", "Track 0000", SearchField::All),
        ("artist", "Artist 1500", SearchField::Artist),
        ("album", "Compilation 1234", SearchField::Album),
        ("compound", "Artist 42 Track", SearchField::All),
        ("cyrillic", "желтые листья", SearchField::All),
        ("unicode", "beyonce strasse eto", SearchField::All),
        ("punctuation", "100 gecs 10,000 gecs", SearchField::All),
        ("empty", "", SearchField::All),
        ("high_cardinality", "track", SearchField::All),
    ] {
        let q = SearchQuery {
            cursor: None,
            text: text.into(),
            field,
            limit: 100,
        };
        for i in 0..repeats {
            let v = timed(|| {
                let a = r.search(&q, &Cancellation::default()).unwrap();
                assert!(a.hits.len() <= 100);
                a.hits.len()
            });
            rows.push(json!({"case":label,"iteration":i,"sample":v}));
        }
    }
    let mut navigation = Vec::new();
    let c = Connection::open(db).unwrap();
    let count = l.count().unwrap();
    for position in [0, count / 2, count.saturating_sub(100)] {
        let cursor = if position == 0 {
            None
        } else {
            let (title, id): (String, i64) = c
                .query_row(
                    "SELECT title_key,id FROM nl_items ORDER BY title_key,id LIMIT 1 OFFSET ?",
                    [position as i64 - 1],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .unwrap();
            Some(PaginationCursor {
                revision: l.revision().unwrap(),
                sort: Sort::Title,
                key: SortKey {
                    text: title,
                    id,
                    disc: 0,
                    track: 0,
                },
            })
        };
        for _ in 0..repeats {
            navigation.push(json!({"position":position,"method":"keyset","sample":timed(||r.page(Sort::Title,100,cursor.as_ref()).unwrap().rows.len())}));
            navigation.push(json!({"position":position,"method":"offset","sample":timed(||c.prepare("SELECT id,raw_title FROM nl_items ORDER BY title_key,id LIMIT 100 OFFSET ?").unwrap().query_map([position as i64],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?))).unwrap().collect::<rusqlite::Result<Vec<_>>>().unwrap().len())}));
        }
    }
    let mut traversal = 0;
    let mut cursor = None;
    let now = Instant::now();
    loop {
        let p = r.page(Sort::Title, 100, cursor.as_ref()).unwrap();
        traversal += p.rows.len();
        cursor = p.next;
        if cursor.is_none() {
            break;
        }
    }
    assert_eq!(traversal as u64, count);
    let traversal_ns = now.elapsed().as_nanos() as u64;
    let album = r
        .albums("compilation 1234", 1)
        .unwrap()
        .first()
        .map(|a| a.id);
    let artist = r.artists("artist 1500", 1).unwrap().first().map(|a| a.id);
    let mut expansions = Vec::new();
    for sort in album
        .map(Sort::Album)
        .into_iter()
        .chain(artist.map(Sort::Artist))
        .chain([Sort::RecentlyAdded])
    {
        for _ in 0..repeats {
            expansions.push(json!({"sort":format!("{sort:?}"),"sample":timed(||r.page(sort,100,None).unwrap().rows.len())}));
        }
    }
    let mut service = SearchService::start(db).unwrap();
    let mut supersession = Vec::new();
    for _ in 0..100 {
        let start = Instant::now();
        let old = service.submit(SearchQuery::new("track", 100)).unwrap();
        let last = service
            .submit(SearchQuery::new("Track 00000042", 100))
            .unwrap();
        assert!(matches!(
            service.wait(old, Duration::ZERO),
            Err(Error::Cancelled)
        ));
        let p = service
            .wait(last, Duration::from_secs(10))
            .unwrap()
            .unwrap();
        assert_eq!(p.generation, last);
        assert!(!p.results.unwrap().hits.is_empty());
        supersession.push(json!({"wall_ns":start.elapsed().as_nanos()as u64,"queue_ns":p.accepted_to_execution_ns,"execution_ns":p.execution_ns,"publication_ns":p.materialized_to_publication_ns}));
    }
    let active = resources();
    service.shutdown().unwrap();
    let before_idle = resources();
    std::thread::sleep(Duration::from_millis(300));
    let after_idle = resources();
    let plans = r.explain_search(&SearchQuery::new("track", 100)).unwrap();
    json!({"n":count,"mode":"fresh process, filesystem cache not controlled","open_ns":open_ns,"first_query":first,"queries":rows,"navigation":navigation,"expansions":expansions,"traversal_ns":traversal_ns,"supersession":supersession,"plans":plans,"before":before,"active":active,"after":resources(),"idle_before":before_idle,"idle_after":after_idle})
}
fn control(mode: &str, db: &Path, args: &[String]) -> Value {
    let mut l = Library::open(db).unwrap();
    match mode {
        "migrate" => {
            let before = l.count().unwrap();
            let start = Instant::now();
            let imported = l.import_legacy().unwrap();
            let second = l.import_legacy().unwrap();
            l.integrity_check().unwrap();
            json!({"imported":imported,"repeat_imported":second,"before":before,"after":l.count().unwrap(),"migration_ns":start.elapsed().as_nanos()as u64})
        }
        "repair" => {
            l.rebuild_search(&Cancellation::default()).unwrap();
            json!({"repaired":true})
        }
        "scan" | "kill-scan" => {
            let root = l.add_root(&args[0]).unwrap();
            let start = Instant::now();
            let p = l
                .scan(root, &Cancellation::default(), false, |p| {
                    if mode == "kill-scan" && p.parsed == 1 {
                        fs::write(&args[1], "first item committed").unwrap();
                        loop {
                            std::thread::park()
                        }
                    }
                })
                .unwrap();
            json!({"ns":start.elapsed().as_nanos()as u64,"visited":p.visited,"parsed":p.parsed,"unchanged":p.unchanged,"errors":p.errors,"missing":p.missing,"complete":p.completed})
        }
        "kill-transaction" => {
            let c = Connection::open(db).unwrap();
            c.execute_batch("BEGIN IMMEDIATE; UPDATE nl_items SET raw_title='UNCOMMITTED'")
                .unwrap();
            fs::write(&args[0], "uncommitted transaction").unwrap();
            loop {
                std::thread::park()
            }
        }
        "check" => {
            l.integrity_check().unwrap();
            json!({"ok":true,"count":l.count().unwrap()})
        }
        _ => panic!("unknown mode"),
    }
}
fn main() {
    let a = std::env::args().skip(1).collect::<Vec<_>>();
    assert!(a.len() >= 3, "mode explicit-db output-json [n/root]");
    let db = PathBuf::from(&a[1]);
    assert!(db.is_absolute());
    let result = match a[0].as_str() {
        "kill-migration" => {
            let c = Connection::open(&db).unwrap();
            c.execute_batch("BEGIN IMMEDIATE").unwrap();
            c.execute_batch(include_str!("../src/schema.sql")).unwrap();
            fs::write(&a[3], "uncommitted schema migration").unwrap();
            loop {
                std::thread::park()
            }
        }
        "write-test" => {
            let mut l = Library::open(&db).unwrap();
            let result = l.import_metadata(&[Metadata {
                title: "Owned readonly probe".into(),
                ..Default::default()
            }]);
            json!({"write_rejected":result.is_err(),"error":format!("{result:?}")})
        }
        "seed" => seed(&db, a[3].parse().unwrap()),
        "query" => query(&db, a.get(3).map_or(20, |s| s.parse().unwrap())),
        s => control(s, &db, &a[3..]),
    };
    let mut out = fs::File::create(&a[2]).unwrap();
    writeln!(out, "{}", serde_json::to_string_pretty(&result).unwrap()).unwrap();
}
