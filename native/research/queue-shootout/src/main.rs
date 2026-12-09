//! NUI-02D0 isolated logical-order research. Never a runtime queue authority.
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::json;
use std::{alloc::{GlobalAlloc, Layout, System}, collections::{HashMap, HashSet, VecDeque},
    fs, hint::black_box, path::Path, sync::atomic::{AtomicUsize, Ordering::Relaxed}, time::Instant};

struct CountAlloc;
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static CALLS: AtomicUsize = AtomicUsize::new(0);
static BYTES: AtomicUsize = AtomicUsize::new(0);
fn allocated(n: usize) {
    CALLS.fetch_add(1, Relaxed); BYTES.fetch_add(n, Relaxed);
    let live = LIVE.fetch_add(n, Relaxed) + n; PEAK.fetch_max(live, Relaxed);
}
unsafe impl GlobalAlloc for CountAlloc {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        let p = unsafe { System.alloc(l) }; if !p.is_null() { allocated(l.size()); } p
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        unsafe { System.dealloc(p, l) }; LIVE.fetch_sub(l.size(), Relaxed);
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        let q = unsafe { System.realloc(p, l, n) };
        if !q.is_null() { LIVE.fetch_sub(l.size(), Relaxed); allocated(n); } q
    }
}
#[cfg(feature = "count-alloc")]
#[global_allocator] static ALLOC: CountAlloc = CountAlloc;

type Id = [u8; 16];
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Entry { id: Id, source: u32, origin: u32 }
fn entry(n: usize) -> Entry {
    Entry { id: (n as u128 + 1).to_le_bytes(), source: (n % 97) as u32, origin: (n % 7) as u32 }
}
fn entries(n: usize) -> Vec<Entry> { (0..n).map(entry).collect() }

struct Chunked { blocks: Vec<Vec<Entry>>, ends: Vec<usize>, block: usize }
impl Chunked {
    fn new(v: &[Entry], block: usize) -> Self {
        let mut s = Self { blocks: v.chunks(block).map(<[Entry]>::to_vec).collect(), ends: vec![], block };
        s.reindex(); s
    }
    fn reindex(&mut self) {
        self.ends.clear(); let mut n = 0;
        for b in &self.blocks { n += b.len(); self.ends.push(n); }
    }
    fn locate(&self, at: usize) -> (usize, usize) {
        let i = self.ends.partition_point(|&e| e <= at);
        (i, at - if i == 0 { 0 } else { self.ends[i-1] })
    }
    fn splice(&mut self, at: usize, mut count: usize, insert: &[Entry]) {
        while count > 0 {
            let (b, p) = self.locate(at); let take = count.min(self.blocks[b].len()-p);
            self.blocks[b].drain(p..p+take); count -= take;
            if self.blocks[b].is_empty() { self.blocks.remove(b); }
            self.reindex();
        }
        if !insert.is_empty() {
            let (b, p) = self.locate(at);
            if b == self.blocks.len() {
                self.blocks.extend(insert.chunks(self.block).map(<[Entry]>::to_vec));
            } else {
                let tail = self.blocks[b].split_off(p);
                let mut added: Vec<Vec<Entry>> = insert.chunks(self.block).map(<[Entry]>::to_vec).collect();
                if !tail.is_empty() { added.push(tail); }
                self.blocks.splice(b+1..b+1, added);
            }
        }
        self.blocks.retain(|b| !b.is_empty());
        let mut i = 0;
        while i+1 < self.blocks.len() {
            if self.blocks[i].len()+self.blocks[i+1].len() <= self.block {
                let b = self.blocks.remove(i+1); self.blocks[i].extend(b);
            } else { i += 1; }
        }
        self.reindex();
    }
}

const STEP: i64 = 1 << 32;
struct Disk { c: Connection, compactions: usize }
impl Disk {
    fn new(path: &Path, v: &[Entry]) -> Self {
        let c = Connection::open(path).unwrap();
        c.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA cache_size=-2048;
            CREATE TABLE q(rank INTEGER PRIMARY KEY, id BLOB NOT NULL UNIQUE,
                           source INTEGER NOT NULL, origin INTEGER NOT NULL);").unwrap();
        let s = Self { c, compactions: 0 };
        s.c.execute_batch("BEGIN IMMEDIATE").unwrap(); s.load(v);
        s.c.execute_batch("COMMIT").unwrap(); s
    }
    fn load(&self, v: &[Entry]) {
        self.c.execute("DELETE FROM q", []).unwrap();
        let mut stmt = self.c.prepare_cached("INSERT INTO q VALUES(?,?,?,?)").unwrap();
        for (i,e) in v.iter().enumerate() { stmt.execute(params![(i as i64+1)*STEP,e.id.as_slice(),e.source,e.origin]).unwrap(); }
    }
    fn key(&self, at: usize) -> Option<i64> {
        self.c.query_row("SELECT rank FROM q ORDER BY rank LIMIT 1 OFFSET ?", [at as i64], |r|r.get(0)).optional().unwrap()
    }
    fn compact(&mut self) {
        // Two phases avoid primary-key collisions; both remain in the edit transaction.
        self.c.execute_batch("CREATE TEMP TABLE ranks AS SELECT id, row_number() OVER(ORDER BY rank) AS n FROM q;
            CREATE UNIQUE INDEX ranks_id ON ranks(id);
            UPDATE q SET rank=-rank;
            UPDATE q SET rank=(SELECT n FROM ranks WHERE ranks.id=q.id)*4294967296;
            DROP TABLE ranks;").unwrap();
        self.compactions += 1;
    }
    fn splice(&mut self, at: usize, count: usize, insert: &[Entry]) {
        if count > 0 {
            let first = self.key(at).unwrap(); let last = self.key(at+count-1).unwrap();
            self.c.execute("DELETE FROM q WHERE rank BETWEEN ? AND ?", [first,last]).unwrap();
        }
        if insert.is_empty() { return; }
        let mut left = if at == 0 { 0 } else { self.key(at-1).unwrap() };
        let mut right = self.key(at).unwrap_or(left + STEP * (insert.len() as i64+1));
        if (right-left)/(insert.len() as i64+1) == 0 {
            self.compact();
            left = if at == 0 { 0 } else { self.key(at-1).unwrap() };
            right = self.key(at).unwrap_or(left+STEP*(insert.len() as i64+1));
        }
        let step = (right-left)/(insert.len() as i64+1);
        let mut stmt = self.c.prepare_cached("INSERT INTO q VALUES(?,?,?,?)").unwrap();
        for (i,e) in insert.iter().enumerate() { stmt.execute(params![left+step*(i as i64+1),e.id.as_slice(),e.source,e.origin]).unwrap(); }
    }
}
fn sql_entry(r: &rusqlite::Row<'_>) -> rusqlite::Result<Entry> {
    let id: Vec<u8> = r.get(0)?;
    Ok(Entry { id: id.try_into().unwrap(), source:r.get(1)?, origin:r.get(2)? })
}
enum Store { Vec(Vec<Entry>), Chunk(Chunked), Sql(Disk) }
impl Store {
    fn new(kind: &str, v: &[Entry], path: &Path) -> Self {
        match kind {
            "vec" => Self::Vec(v.to_vec()),
            "sqlite" => Self::Sql(Disk::new(path,v)),
            _ => Self::Chunk(Chunked::new(v,kind.strip_prefix("chunk").unwrap().parse().unwrap())),
        }
    }
    fn transaction(&self, begin: bool) {
        if let Self::Sql(s) = self { s.c.execute_batch(if begin {"BEGIN IMMEDIATE"} else {"COMMIT"}).unwrap(); }
    }
    fn len(&self) -> usize { match self {
        Self::Vec(v) => v.len(), Self::Chunk(s) => s.ends.last().copied().unwrap_or(0),
        Self::Sql(s) => s.c.query_row("SELECT count(*) FROM q",[],|r|r.get::<_,i64>(0)).unwrap() as usize,
    }}
    fn window(&self, at: usize, count: usize) -> Vec<Entry> { match self {
        Self::Vec(v) => v.iter().skip(at).take(count).copied().collect(),
        Self::Chunk(s) => {
            let (b,p) = s.locate(at); s.blocks.iter().skip(b).flatten().skip(p).take(count).copied().collect()
        }
        Self::Sql(s) => s.c.prepare_cached("SELECT id,source,origin FROM q ORDER BY rank LIMIT ? OFFSET ?").unwrap()
            .query_map(params![count as i64,at as i64],sql_entry).unwrap().collect::<rusqlite::Result<_>>().unwrap(),
    }}
    fn snapshot(&self) -> Vec<Entry> { self.window(0,usize::MAX.min(i64::MAX as usize)) }
    fn at(&self, at: usize) -> Option<Entry> { match self {
        Self::Vec(v) => v.get(at).copied(),
        Self::Chunk(s) => { let (b,p)=s.locate(at); s.blocks.get(b).and_then(|v|v.get(p)).copied() },
        _ => self.window(at,1).first().copied(),
    }}
    fn find(&self, id: Id) -> Option<usize> { match self {
        Self::Vec(v) => v.iter().position(|e|e.id==id),
        Self::Chunk(s) => s.blocks.iter().flatten().position(|e|e.id==id),
        Self::Sql(s) => s.c.query_row("SELECT count(*) FROM q WHERE rank<(SELECT rank FROM q WHERE id=?) AND EXISTS(SELECT 1 FROM q WHERE id=?)",
            params![id.as_slice(),id.as_slice()],|r|r.get::<_,i64>(0)).optional().unwrap().map(|n|n as usize).filter(|_| {
                s.c.query_row("SELECT 1 FROM q WHERE id=?",[id.as_slice()],|_|Ok(())).optional().unwrap().is_some()
            }),
    }}
    fn splice(&mut self, at: usize, count: usize, v: &[Entry]) { match self {
        Self::Vec(s) => { s.splice(at..at+count,v.iter().copied()); },
        Self::Chunk(s) => s.splice(at,count,v), Self::Sql(s) => s.splice(at,count,v),
    }}
    fn replace(&mut self, v: &[Entry]) { match self {
        Self::Vec(s) => { s.clear(); s.extend_from_slice(v); },
        Self::Chunk(s) => *s=Chunked::new(v,s.block), Self::Sql(s) => s.load(v),
    }}
    fn edit(&mut self, op: &Op) {
        self.transaction(true);
        match op {
            Op::Splice { at, remove, insert } => self.splice(*at,*remove,insert),
            Op::Move { from, count, to } => {
                let moved=self.window(*from,*count); self.splice(*from,*count,&[]); self.splice(*to,0,&moved);
            }
            Op::Scattered(indices) => for &i in indices.iter().rev() { self.splice(i,1,&[]); },
            Op::Replace(v) => self.replace(v),
        }
        self.transaction(false);
    }
}

#[derive(Clone, Debug)]
enum Op { Splice { at:usize, remove:usize, insert:Vec<Entry> }, Move { from:usize, count:usize, to:usize }, Scattered(Vec<usize>), Replace(Vec<Entry>) }
fn reference(before: &[Entry], op: &Op) -> Result<Vec<Entry>, &'static str> {
    let mut v=before.to_vec();
    match op {
        Op::Splice {at,remove,insert} => {
            if *at>v.len() || *remove>v.len()-*at {return Err("range")}
            v.splice(*at..*at+*remove,insert.iter().copied());
        }
        Op::Move {from,count,to} => {
            if *from>v.len() || *count>v.len()-*from || *to>v.len()-*count {return Err("range")}
            let moved=v.drain(*from..*from+*count).collect::<Vec<_>>(); v.splice(*to..*to,moved);
        }
        Op::Scattered(indices) => {
            if indices.windows(2).any(|p|p[0]>=p[1]) || indices.last().is_some_and(|&i|i>=v.len()) {return Err("range")}
            v = v.into_iter().enumerate().filter_map(|(i,e)|(!indices.contains(&i)).then_some(e)).collect();
        }
        Op::Replace(order) => v=order.clone(),
    }
    let old: HashMap<_,_>=before.iter().map(|e|(e.id,e)).collect(); let mut ids=HashSet::new();
    for e in &v {
        if e.id==[0;16] || !ids.insert(e.id) {return Err("identity")}
        if old.get(&e.id).is_some_and(|&&prior|prior!=*e) {return Err("identity-reuse")}
    }
    Ok(v)
}
// This is deliberately a research contract cost proxy. The real reducer,
// provenance and native fences are qualified separately, never replaced by it.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct Fence {
    accepted:Option<(Id,u64,u64,u64)>,
    pending:Option<(Id,u64,Option<u64>)>,
    generation:Option<u64>, epoch:Option<u64>, exits:u64,
}
struct Inverse { at:usize, remove:usize, insert:Vec<Entry>, token:u64, fence:Fence }
struct Contract { store:Store, revision:u64, fence:Fence, journal:VecDeque<Inverse>, bytes:usize }
impl Contract {
    fn new(store:Store) -> Self {Self {store,revision:0,fence:Fence::default(),journal:VecDeque::new(),bytes:0}}
    fn apply(&mut self, expected:u64, op:&Op) -> Result<(), &'static str> {
        if expected!=self.revision {return Err("revision")}
        let next=self.revision.checked_add(1).ok_or("counter")?;
        let before=self.store.snapshot(); let after=reference(&before,op)?;
        let prefix=before.iter().zip(&after).take_while(|(a,b)|a==b).count();
        let suffix=before[prefix..].iter().rev().zip(after[prefix..].iter().rev()).take_while(|(a,b)|a==b).count();
        let old=before[prefix..before.len()-suffix].to_vec();
        let cost=std::mem::size_of::<Inverse>()+old.capacity()*std::mem::size_of::<Entry>();
        self.store.edit(op); self.revision=next;
        if cost>65536 {self.journal.clear();self.bytes=0;} else {
            while self.journal.len()>=8 || self.bytes+cost>65536 {
                let old=self.journal.pop_front().unwrap(); self.bytes-=std::mem::size_of::<Inverse>()+old.insert.capacity()*std::mem::size_of::<Entry>();
            }
            self.journal.push_back(Inverse {at:prefix,remove:after.len()-prefix-suffix,insert:old,token:next,fence:self.fence});self.bytes+=cost;
        }
        Ok(())
    }
    fn undo(&mut self, expected:u64, token:u64) -> Result<(), &'static str> {
        if expected!=self.revision {return Err("revision")}
        let r=self.journal.back().ok_or("no-undo")?;
        if token!=r.token {return Err("token")}
        if self.fence!=r.fence {return Err("playback")}
        let next=self.revision.checked_add(1).ok_or("counter")?;
        let r=self.journal.pop_back().unwrap();
        self.bytes-=std::mem::size_of::<Inverse>()+r.insert.capacity()*std::mem::size_of::<Entry>();
        self.store.edit(&Op::Splice {at:r.at,remove:r.remove,insert:r.insert});self.revision=next; Ok(())
    }
}

fn rng(s:&mut u64) -> u64 {*s^=*s<<13;*s^=*s>>7;*s^=*s<<17;*s}
fn shuffled(v:&[Entry],seed:u64) -> Vec<Entry> {let mut s=seed;let mut v=v.to_vec();for i in (1..v.len()).rev(){let j=rng(&mut s) as usize%(i+1);v.swap(i,j)}v}

fn resources() -> serde_json::Value {
    let text=fs::read_to_string("/proc/self/smaps_rollup").unwrap();
    let mut r=serde_json::Map::new();
    for line in text.lines() {let p=line.split_whitespace().collect::<Vec<_>>();if p.len()==3 {if let Ok(v)=p[1].parse::<u64>() {r.insert(p[0].trim_end_matches(':').into(),json!(v));}}}
    r.insert("fds".into(),json!(fs::read_dir("/proc/self/fd").unwrap().count()));json!(r)
}
fn sqlite_memory(reset:bool) -> (i64,i64) {
    let (mut now,mut high)=(0,0);
    let code=unsafe {rusqlite::ffi::sqlite3_status64(rusqlite::ffi::SQLITE_STATUS_MEMORY_USED,&mut now,&mut high,reset as i32)};
    assert_eq!(code,0);(now,high)
}
fn reset_after(s:&mut Contract,name:&str,n:usize,input:&[Entry]) {
    s.store.transaction(true);
    match name {
        "append1"|"append10"|"append100"|"append10000"=>s.store.splice(n,name[6..].parse().unwrap(),&[]),
        "remove1"=>s.store.splice(n/2,0,&input[n/2..n/2+1]),
        "remove100"=>for i in 0..100.min(n) {let at=i*n/100.min(n);s.store.splice(at,0,&input[at..at+1]);},
        "adjacent"|"far_move"|"first_last"|"last_first"|"group"=>{
            let (from,count,to)=match name {
                "adjacent"=>(n/2,1,n/2+1),"far_move"=>(50000.min(n-1),1,20.min(n-1)),
                "first_last"=>(0,1,n-1),"last_first"=>(n-1,1,0),_=>(n/2,8,20.min(n-8)),
            };
            let moved=s.store.window(to,count);s.store.splice(to,count,&[]);s.store.splice(from,0,&moved);
        },
        "shuffle"|"mixed"=>s.store.replace(input),
        _=>{},
    }
    s.store.transaction(false);
}
fn run_operation(s:&mut Contract,name:&str,n:usize,contract:bool,bulk:&[Entry],perm:&[Entry]) {
    let op=match name {
        "append1"|"append10"|"append100"|"append10000" => {let k=name[6..].parse::<usize>().unwrap();Some(Op::Splice{at:n,remove:0,insert:bulk[..k].to_vec()})},
        "remove1" => Some(Op::Splice{at:n/2,remove:1,insert:vec![]}),
        "remove100" => Some(Op::Scattered((0..100.min(n)).map(|i|i*n/100.min(n)).collect())),
        "adjacent" => Some(Op::Move{from:n/2,count:1,to:n/2+1}),
        "far_move" => Some(Op::Move{from:50000.min(n-1),count:1,to:20.min(n-1)}),
        "first_last" => Some(Op::Move{from:0,count:1,to:n-1}),
        "last_first" => Some(Op::Move{from:n-1,count:1,to:0}),
        "group" => Some(Op::Move{from:n/2,count:8,to:20.min(n-8)}),
        "shuffle" => Some(Op::Replace(perm.to_vec())),
        "restore" => Some(Op::Replace(perm.to_vec())),
        "undo" => {s.undo(s.revision,s.journal.back().unwrap().token).unwrap();None},
        "get" => {black_box(s.store.at(n/2));None},
        "find" => {black_box(s.store.find(entry(n-1).id));None},
        "window50"|"window500" => {black_box(s.store.window(n/2,name[6..].parse().unwrap()));None},
        "snapshot" => {black_box(s.store.snapshot());None},
        "mixed" => {
            for i in 0..256 {
                let op=Op::Move{from:(i*7919)%n,count:1,to:(i*3571)%n};
                if contract {s.apply(s.revision,&op).unwrap()}else{s.store.edit(&op)}
            } None
        },
        _=>unreachable!("{name}"),
    };
    if let Some(op)=op {if contract {s.apply(s.revision,&op).unwrap()}else{s.store.edit(&op)}}
}
fn bench(kind:&str,n:usize,suite:&str,path:&Path,repeats:usize) {
    let input=entries(n); let start_live=LIVE.load(Relaxed);let start=Instant::now();
    let store=Store::new(kind,&input,path);let create_ns=start.elapsed().as_nanos();
    let retained=LIVE.load(Relaxed)-start_live;let resident=resources();
    let sql_bytes=sqlite_memory(false);
    println!("{}",json!({"kind":kind,"n":n,"suite":suite,"operation":"create","ns":[create_ns],"rust_retained_bytes":retained,
        "entry_size":std::mem::size_of::<Entry>(),"resources":resident,"sqlite_memory":sql_bytes,"allocation_instrumented":cfg!(feature="count-alloc"),
        "input_bytes_excluded_from_retained":input.capacity()*std::mem::size_of::<Entry>()}));
    let mut s=Contract::new(store);let bulk=(n..n+10000).map(entry).collect::<Vec<_>>();let perm=shuffled(&input,0x02d0);
    let names=["append1","append10","append100","append10000","remove1","remove100","adjacent","far_move","first_last","last_first","group","get","find","window50","window500","snapshot","shuffle","restore","undo","mixed"];
    for name in names {
        let count=if name=="far_move" && n==100000 && !cfg!(feature="count-alloc") {1001.max(repeats)}
            else if name=="mixed" {repeats.min(if n>=500000 {1}else if n>=100000 {3}else{11})}
            else if kind=="sqlite" && matches!(name,"shuffle"|"restore"|"append10000") {repeats.min(if n>=500000 {3}else{11})}
            else{repeats};
        let mut samples=Vec::new();
        for _ in 0..count {
            // Restore the identical starting order outside timing/counters.
            // Local inverses avoid timing a warm database rebuild per edit.
            s.journal.clear();s.bytes=0;
            if name=="restore" {s.store.edit(&Op::Replace(perm.clone()));}
            if name=="undo" {s.apply(s.revision,&Op::Splice{at:n/2,remove:1,insert:vec![]}).unwrap();}
            let sql_before=sqlite_memory(true).0;
            let live=LIVE.load(Relaxed);PEAK.store(live,Relaxed);let calls=CALLS.load(Relaxed);let bytes=BYTES.load(Relaxed);
            let at=Instant::now();run_operation(&mut s,name,n,suite=="contract",&bulk,if name=="restore"{&input}else{&perm});
            let ns=at.elapsed().as_nanos();
            let measured_calls=CALLS.load(Relaxed)-calls;
            let measured_bytes=BYTES.load(Relaxed)-bytes;
            let measured_peak=PEAK.load(Relaxed).saturating_sub(live);
            let measured_delta=LIVE.load(Relaxed) as i64-live as i64;
            let sql_after=sqlite_memory(false);
            samples.push(json!({"ns":ns,"rust_allocations":measured_calls,"rust_allocated_bytes":measured_bytes,
                "rust_peak_extra_bytes":measured_peak,"rust_live_delta":measured_delta,
                "sqlite_live_bytes":sql_after.0,"sqlite_peak_extra_bytes":sql_after.1-sql_before}));
            reset_after(&mut s,name,n,&input);
        }
        println!("{}",json!({"kind":kind,"n":n,"suite":suite,"operation":name,"samples":samples,"resources_after":resources(),
            "sqlite_compactions":if let Store::Sql(d)=&s.store{d.compactions}else{0},"allocation_instrumented":cfg!(feature="count-alloc"),"mixed_steps":if name=="mixed"{256}else{1}}));
        assert_eq!(s.store.snapshot(),input,"baseline reset {name}");
    }
}
fn main() {
    let a=std::env::args().collect::<Vec<_>>();
    if a[1]=="bench" {bench(&a[2],a[3].parse().unwrap(),&a[4],Path::new(&a[5]),a[6].parse().unwrap());}
    if a[1]=="mixed-check" {mixed_check(&a[2],a[3].parse().unwrap(),&a[4],Path::new(&a[5]),a[6].parse().unwrap());}
    if a[1]=="crash-delete" {
        use std::io::Write;
        let c=Connection::open(&a[2]).unwrap();
        c.execute_batch("PRAGMA synchronous=FULL; BEGIN IMMEDIATE; DELETE FROM q;").unwrap();
        println!("UNCOMMITTED_DELETE_READY");std::io::stdout().flush().unwrap();
        std::thread::park();
    }
}

fn mixed_check(kind:&str,n:usize,suite:&str,path:&Path,steps:usize) {
    let input=entries(n);
    let mut s=Contract::new(Store::new(kind,&input,path));
    let mut random=0x02d0u64;let mut len=n;let mut fresh=n+10000;
    let mut program=Vec::new();
    for step in 0..steps {
        let r=rng(&mut random) as usize;
        let (name,op)=match step%7 {
            0=>{fresh+=1;let op=Op::Splice{at:len,remove:0,insert:vec![entry(fresh)]};len+=1;("append1",op)},
            1=>{let op=Op::Splice{at:r%len,remove:1,insert:vec![]};len-=1;("remove1",op)},
            2=>("move1",Op::Move{from:r%len,count:1,to:(r/11)%len}),
            3=>("group8",Op::Move{from:r%(len-7),count:8,to:(r/17)%(len-7)}),
            4=>{fresh+=1;("replace_occurrence",Op::Splice{at:r%len,remove:1,insert:vec![entry(fresh)]})},
            5=>{let v=(fresh+1..fresh+11).map(entry).collect();fresh+=10;let op=Op::Splice{at:len,remove:0,insert:v};len+=10;("append10",op)},
            _=>{let op=Op::Splice{at:r%(len-9),remove:10,insert:vec![]};len-=10;("remove10",op)},
        };
        program.push((name,op));
    }
    let initial_resources=resources();let mut model=input;let mut rows=Vec::new();let mut total_ns=0;
    for (step,(name,op)) in program.iter().enumerate() {
        let live=LIVE.load(Relaxed);PEAK.store(live,Relaxed);
        let calls=CALLS.load(Relaxed);let bytes=BYTES.load(Relaxed);let sql=sqlite_memory(true).0;
        let at=Instant::now();
        if suite=="contract" {s.apply(s.revision,op).unwrap()}else{s.store.edit(op)}
        let ns=at.elapsed().as_nanos();total_ns+=ns;
        let measured=(CALLS.load(Relaxed)-calls,BYTES.load(Relaxed)-bytes,PEAK.load(Relaxed).saturating_sub(live),LIVE.load(Relaxed) as i64-live as i64);
        let sql_after=sqlite_memory(false);
        // Verification is outside the latency/allocation sample. It runs after
        // every edit without retaining N full expected snapshots in memory.
        model=reference(&model,op).unwrap();
        assert_eq!(s.store.snapshot(),model,"mixed step {step} {kind}");
        assert!(s.bytes<=65536 && s.journal.len()<=8);
        rows.push(json!({"step":step,"operation":name,"ns":ns,"len":model.len(),"revision":s.revision,
            "rust_allocations":measured.0,"rust_allocated_bytes":measured.1,"rust_peak_extra_bytes":measured.2,
            "rust_live_delta":measured.3,"sqlite_peak_extra_bytes":sql_after.1-sql}));
    }
    println!("{}",json!({"status":"PASS","kind":kind,"n":n,"suite":suite,"operation":"mixed_edits","step_count":steps,
        "total_operation_ns":total_ns,"seed":0x02d0,"allocation_instrumented":cfg!(feature="count-alloc"),"steps":rows,
        "resources_initial":initial_resources,"resources_final":resources(),
        "timing_scope":"pre-generated commands; per-step reference/snapshot verification excluded; one dependent sequence, no percentile qualification"}));
}

#[cfg(test)]
mod tests {
    use super::*;
    fn model_apply(before:&[Entry],op:&Op)->Result<Vec<Entry>, &'static str> {
        // Independent, deliberately slow VecDeque model, separate from the
        // contract planner and all optimized store operations.
        let mut q:VecDeque<_>=before.iter().copied().collect();
        match op {
            Op::Splice {at,remove,insert}=>{
                if *at>q.len() || *remove>q.len()-*at {return Err("invalid")}
                for _ in 0..*remove {q.remove(*at);}
                for (i,e) in insert.iter().enumerate(){q.insert(*at+i,*e);}
            }
            Op::Move {from,count,to}=>{
                if *from>q.len() || *count>q.len()-*from || *to>q.len()-*count{return Err("invalid")}
                let mut moved=VecDeque::new();for _ in 0..*count{moved.push_back(q.remove(*from).unwrap());}
                for (i,e) in moved.into_iter().enumerate(){q.insert(*to+i,e);}
            }
            Op::Scattered(indices)=>{
                let mut seen=std::collections::BTreeSet::new();
                for &i in indices{if i>=q.len() || !seen.insert(i){return Err("invalid")}}
                for &i in seen.iter().rev(){q.remove(i);}
            }
            Op::Replace(v)=>q=v.iter().copied().collect(),
        }
        let mut seen=std::collections::BTreeSet::new();
        for e in &q {
            if e.id==[0;16] || !seen.insert(e.id){return Err("invalid")}
            if before.iter().find(|prior|prior.id==e.id).is_some_and(|prior|prior!=e){return Err("invalid")}
        }
        Ok(q.into_iter().collect())
    }
    fn store(kind:&str,n:usize,tag:&str)->Store {
        let p=std::env::temp_dir().join(format!("nui02d0-{}-{kind}-{tag}.sqlite",std::process::id()));
        let _=fs::remove_file(&p);Store::new(kind,&entries(n),&p)
    }
    #[test]
    fn differential_every_step() {
        for kind in ["vec","chunk128","chunk256","chunk512","chunk1024","sqlite"] {
            for seed in [0x02d0,0xcafe,0xfeed] {
                let mut s=Contract::new(store(kind,256,&seed.to_string()));let mut model=entries(256);let mut random=seed;
                for step in 0..3000 {
                    let n=model.len();let r=rng(&mut random) as usize;
                    let op=match r%9 {
                        0=>Op::Splice{at:r%(n+1),remove:0,insert:vec![entry(1000+step)]},
                        1 if n>0=>Op::Splice{at:r%n,remove:1,insert:vec![]},
                        2 if n>8=>Op::Move{from:r%(n-7),count:8,to:(r/17)%(n-7)},
                        3=>Op::Replace(shuffled(&model,random)),
                        4 if n>0=>Op::Splice{at:0,remove:0,insert:vec![model[0]]},
                        5=>Op::Move{from:n+1,count:1,to:0},
                        6 if n>0=>{let mut e=model[0];e.origin+=1;Op::Replace(std::iter::once(e).chain(model[1..].iter().copied()).collect())},
                        _ if n>0=>Op::Move{from:r%n,count:1,to:(r/11)%n},
                        _=>Op::Splice{at:0,remove:0,insert:vec![entry(1000+step)]},
                    };
                    let before=s.store.snapshot();let revision=s.revision;
                    let expected=model_apply(&model,&op);
                    if step%17==0 {assert!(s.apply(revision+1,&op).is_err());assert_eq!(s.store.snapshot(),before);}
                    let actual=s.apply(revision,&op);assert_eq!(actual.is_ok(),expected.is_ok(),"{kind} {seed} {step}");
                    if let Ok(v)=expected {model=v;}else{assert_eq!(s.revision,revision);}
                    assert_eq!(s.store.snapshot(),model,"{kind} {seed} {step}");
                    assert_eq!(s.store.len(),model.len());
                    if !model.is_empty() {let at=r%model.len();assert_eq!(s.store.at(at),Some(model[at]));assert_eq!(s.store.find(model[at].id),Some(at));}
                    assert_eq!(s.store.at(model.len()),None);
                    assert_eq!(s.store.find([255;16]),None);
                    assert_eq!(s.store.window(model.len()/2,50),model.iter().skip(model.len()/2).take(50).copied().collect::<Vec<_>>());
                    if step%13==0 && actual.is_ok() && !s.journal.is_empty() {
                        let token=s.journal.back().unwrap().token;
                        assert!(s.undo(s.revision,token+1).is_err());
                        s.undo(s.revision,token).unwrap();model=before;assert_eq!(s.store.snapshot(),model);
                    }
                    assert!(s.bytes<=65536 && s.journal.len()<=8);
                }
            }
        }
    }
    #[test]
    fn strict_fence_each_component_and_counter_exhaustion() {
        for kind in ["vec","chunk256","sqlite"] {
            let mut s=Contract::new(store(kind,100,"fence"));
            let op=Op::Splice{at:50,remove:1,insert:vec![]};s.apply(0,&op).unwrap();
            let before=s.store.snapshot();let saved=s.fence;
            for field in 0..5 {
                s.fence=saved;
                match field {0=>s.fence.accepted=Some((entry(1).id,1,2,3)),1=>s.fence.pending=Some((entry(1).id,1,Some(2))),2=>s.fence.generation=Some(1),3=>s.fence.epoch=Some(1),_=>s.fence.exits+=1}
                assert_eq!(s.undo(s.revision,1),Err("playback"));assert_eq!(s.store.snapshot(),before);
            }
            s.fence=saved;s.undo(s.revision,1).unwrap();assert_eq!(s.store.snapshot(),entries(100));
            s.revision=u64::MAX;assert_eq!(s.apply(u64::MAX,&op),Err("counter"));assert_eq!(s.store.snapshot(),entries(100));
        }
    }
    #[test]
    fn sqlite_compaction_recovery_and_rollback() {
        let mut s=store("sqlite",256,"recovery");
        for i in 0..80 {s.edit(&Op::Splice{at:1,remove:0,insert:vec![entry(1000+i)]});}
        let Store::Sql(d)=&s else{unreachable!()};assert!(d.compactions>0);
        let before=s.snapshot();d.c.execute_batch("BEGIN IMMEDIATE; DELETE FROM q; ROLLBACK;").unwrap();assert_eq!(s.snapshot(),before);
        d.c.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)").unwrap();
        let path=d.c.path().unwrap().to_owned();drop(s);
        let c=Connection::open(path).unwrap();let mut stmt=c.prepare("SELECT id,source,origin FROM q ORDER BY rank").unwrap();
        assert_eq!(stmt.query_map([],sql_entry).unwrap().collect::<rusqlite::Result<Vec<_>>>().unwrap(),before);
    }
}
