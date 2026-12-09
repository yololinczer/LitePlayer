//! Isolated immutable source metadata. Does not own queue order or grant access.
use super::*;
use std::{collections::{HashMap,hash_map::DefaultHasher},hash::{Hash,Hasher},sync::atomic::AtomicU64,time::Instant};
use serde_json::{json,Value};

#[derive(Clone,Copy,Debug,PartialEq,Eq,Hash)]
pub enum Policy {R1,R2}
impl Policy {fn renewal(self)->Renewal {match self{Self::R1=>Renewal::StrictFrozen,Self::R2=>Renewal::SameIdentityCurrentRevision}}}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Mode {Baseline,Interned,Arena}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct SourceKey {owner:u64,index:u32}
#[derive(Clone,Copy,Debug)]
pub struct Occurrence {pub id:[u8;16],source:u32,pub origin:u32}
#[derive(Debug)]
pub enum IndexError {WrongTable,InvalidKey,Retired,Capacity,InvalidRelative,PathNotDerived,UnsupportedClass,Bind(ColdError)}
pub type IndexResult<T>=std::result::Result<T,IndexError>;
static NEXT:AtomicU64=AtomicU64::new(1);
fn slot_id(n:usize)->IndexResult<u32>{let v=u32::try_from(n).map_err(|_|IndexError::Capacity)?;if v==u32::MAX{Err(IndexError::Capacity)}else{Ok(v)}}
fn span_end(offset:u32,len:u32)->IndexResult<u32>{offset.checked_add(len).ok_or(IndexError::Capacity)}
fn next_id(counter:&AtomicU64)->IndexResult<u64>{counter.try_update(Ordering::SeqCst,Ordering::SeqCst,|n|n.checked_add(1)).map_err(|_|IndexError::Capacity)}
#[derive(Clone,Copy,Debug,PartialEq,Eq,Hash)]
struct Row {
    item:i64,rep:i64,canonical:[u8;16],selected:[u8;32],digest:[u8;32],
    stamp:[u64;7],birth:[u64;2],context:u32,dir:u32,base:u32,flags:u32,
}
struct Context {authority:Arc<Authority>,revision:LibraryRevision}
#[derive(Clone,Copy)]
struct Span {offset:u32,length:u32}
enum Paths {Boxes(Vec<Box<[u8]>>),Arena{bytes:Vec<u8>,spans:Vec<Span>}}
impl Paths {
    fn new(mode:Mode)->Self {if mode==Mode::Arena {Self::Arena{bytes:Vec::new(),spans:Vec::new()}} else {Self::Boxes(Vec::new())}}
    fn len(&self)->usize {match self {Self::Boxes(v)=>v.len(),Self::Arena{spans,..}=>spans.len()}}
    fn get(&self,key:u32)->&[u8] {match self {Self::Boxes(v)=>&v[key as usize],Self::Arena{bytes,spans}=>{let s=spans[key as usize];&bytes[s.offset as usize..s.offset as usize+s.length as usize]}}}
    fn push(&mut self,b:&[u8])->IndexResult<u32>{let key=slot_id(self.len())?;match self {Self::Boxes(v)=>v.push(b.into()),Self::Arena{bytes,spans}=>{let offset=u32::try_from(bytes.len()).map_err(|_|IndexError::Capacity)?;let length=u32::try_from(b.len()).map_err(|_|IndexError::Capacity)?;span_end(offset,length)?;bytes.extend_from_slice(b);spans.push(Span{offset,length});}}Ok(key)}
    fn shrink(&mut self){match self{Self::Boxes(v)=>v.shrink_to_fit(),Self::Arena{bytes,spans}=>{bytes.shrink_to_fit();spans.shrink_to_fit();}}}
    fn metrics(&self)->Value{match self{Self::Boxes(v)=>json!({"strings":v.len(),"pointer_capacity_bytes":v.capacity()*std::mem::size_of::<Box<[u8]>>(),"payload_bytes":v.iter().map(|x|x.len()).sum::<usize>()}),Self::Arena{bytes,spans}=>json!({"strings":spans.len(),"span_capacity_bytes":spans.capacity()*std::mem::size_of::<Span>(),"payload_bytes":bytes.len(),"payload_capacity":bytes.capacity()})}}
}
enum Data {A(Vec<Arc<ColdLocal>>),Dense(Vec<Row>)}
pub struct Snapshot {id:u64,live:AtomicBool,policy:Policy,data:Data,contexts:Vec<Context>,paths:Paths}
pub struct Batch {snapshot:Arc<Snapshot>,entries:Vec<Occurrence>}
#[derive(Default,Clone,Debug)]
pub struct BuildStats {pub row_ns:u64,pub path_intern_ns:u64,pub dedup_ns:u64,pub publish_ns:u64,pub entries_ns:u64}
fn hash<T:Hash>(value:&T)->u64{let mut h=DefaultHasher::new();value.hash(&mut h);h.finish()}
fn stamp(s:Stamp)->([u64;7],[u64;2],u32){let b=s.birth_ns.unwrap_or(0);([s.dev,s.ino,s.size,s.mtime as u64,s.mtime_ns as u64,s.ctime as u64,s.ctime_ns as u64],[b as u64,(b>>64) as u64],u32::from(s.birth_ns.is_some()))}
fn restore(r:&Row)->Stamp{Stamp{dev:r.stamp[0],ino:r.stamp[1],size:r.stamp[2],mtime:r.stamp[3] as i64,mtime_ns:r.stamp[4] as i64,ctime:r.stamp[5] as i64,ctime_ns:r.stamp[6] as i64,birth_ns:if r.flags&1!=0 {Some(r.birth[0] as u128|((r.birth[1] as u128)<<64))}else{None}}}
fn raw(p:&Path)->&[u8]{use std::os::unix::ffi::OsStrExt;p.as_os_str().as_bytes()}
fn path(b:Vec<u8>)->PathBuf{use std::os::unix::ffi::OsStringExt;PathBuf::from(std::ffi::OsString::from_vec(b))}
fn relative(c:&ColdLocal)->IndexResult<(&[u8],&[u8])>{
    let bytes=raw(&c.relative);let mut depth=0;
    for part in c.relative.components(){depth+=1;if depth>64||!matches!(part,std::path::Component::Normal(_)){return Err(IndexError::InvalidRelative)}}
    if depth==0||bytes.last()==Some(&b'/'){return Err(IndexError::InvalidRelative)}
    // Registered roots are absolute/canonical; preserve all relative OS bytes.
    let root=raw(&c.authority.root_path);let absolute=raw(&c.candidate.path);
    let slash=usize::from(root.last()!=Some(&b'/'));
    if absolute.len()!=root.len()+slash+bytes.len()||!absolute.starts_with(root)||
        (slash==1&&absolute.get(root.len())!=Some(&b'/'))||&absolute[root.len()+slash..]!=bytes{return Err(IndexError::PathNotDerived)}
    let split=bytes.iter().rposition(|b|*b==b'/').map_or(0,|n|n+1);Ok((&bytes[..split],&bytes[split..]))
}
struct StringBuilder {paths:Paths,heads:HashMap<u64,u32>,next:Vec<u32>,force_collision:bool}
impl StringBuilder {
    fn intern(&mut self,b:&[u8])->IndexResult<u32>{let h=if self.force_collision{0}else{hash(&b)};let mut k=self.heads.get(&h).copied().unwrap_or(u32::MAX);while k!=u32::MAX{if self.paths.get(k)==b{return Ok(k)}k=self.next[k as usize];}let id=self.paths.push(b)?;self.next.push(self.heads.get(&h).copied().unwrap_or(u32::MAX));self.heads.insert(h,id);Ok(id)}
}
impl Snapshot {
    pub fn len(&self)->usize{match &self.data{Data::A(v)=>v.len(),Data::Dense(v)=>v.len()}}
    pub fn key(&self,index:u32)->IndexResult<SourceKey>{if index as usize>=self.len(){return Err(IndexError::InvalidKey)}Ok(SourceKey{owner:self.id,index})}
    fn slot(&self,key:SourceKey)->IndexResult<usize>{if key.owner!=self.id{return Err(IndexError::WrongTable)}if key.index as usize>=self.len(){return Err(IndexError::InvalidKey)}Ok(key.index as usize)}
    pub fn lookup_byte(&self,key:SourceKey)->IndexResult<u8>{let n=self.slot(key)?;Ok(match &self.data{Data::A(v)=>v[n].candidate.digest[0],Data::Dense(v)=>v[n].digest[0]})}
    pub fn reconstruct(&self,key:SourceKey)->IndexResult<ColdLocal>{let n=self.slot(key)?;match &self.data{Data::A(v)=>Ok((*v[n]).clone()),Data::Dense(rows)=>{let row=&rows[n];let ctx=&self.contexts[row.context as usize];let mut relative=self.paths.get(row.dir).to_vec();relative.extend_from_slice(self.paths.get(row.base));let relative=path(relative);let candidate=ResolvedPlayableCandidate{item:ItemId(row.item),representation:crate::RepresentationId(row.rep),revision:ctx.revision,path:ctx.authority.root_path.join(&relative),digest:row.digest,stamp:restore(row),canonical:row.canonical,selected:row.selected};Ok(ColdLocal{class:AccessClass::BoundLocal,candidate,relative,authority:ctx.authority.clone()})}}}
    pub fn retire(&self){self.live.store(false,Ordering::Release)}
    pub fn is_live(&self)->bool{self.live.load(Ordering::Acquire)}
    pub fn bind(&self,key:SourceKey,r:&mut LibraryReader,id:QueueEntryId,cancel:&Cancellation)->IndexResult<Lease>{self.slot(key)?;if !self.is_live(){return Err(IndexError::Retired)}let c=self.reconstruct(key)?;if c.class!=AccessClass::BoundLocal{return Err(IndexError::UnsupportedClass)}let grant=c.bind(r,self.policy.renewal(),id,cancel).map_err(IndexError::Bind)?;if !self.is_live(){return Err(IndexError::Retired)}if cancel.cancelled(){return Err(IndexError::Bind(ColdError::Cancelled))}Ok(grant)}
    pub fn metrics(&self)->Value{json!({"sources":self.len(),"access_class":"BoundLocal only; LegacyLocal/Remote explicitly rejected","source_capacity_bytes":match &self.data{Data::A(v)=>v.capacity()*std::mem::size_of::<Arc<ColdLocal>>(),Data::Dense(v)=>v.capacity()*std::mem::size_of::<Row>()},"contexts":self.contexts.len(),"context_capacity_bytes":self.contexts.capacity()*std::mem::size_of::<Context>(),"paths":self.paths.metrics(),"sourcekey_size":std::mem::size_of::<SourceKey>(),"occurrence_size":std::mem::size_of::<Occurrence>(),"row_size":std::mem::size_of::<Row>(),"policy":format!("{:?}",self.policy)})}
}
impl Batch {
    pub fn snapshot(&self)->&Arc<Snapshot>{&self.snapshot}
    pub fn entries(&self)->&[Occurrence]{&self.entries}
    pub fn key_at(&self,n:usize)->IndexResult<SourceKey>{self.snapshot.key(self.entries.get(n).ok_or(IndexError::InvalidKey)?.source)}
}
pub struct Builder {mode:Mode,policy:Policy,stats:BuildStats,sources:Vec<Arc<ColdLocal>>,rows:Vec<Row>,contexts:Vec<Context>,ctx_keys:HashMap<(usize,i64),u32>,strings:StringBuilder,heads:HashMap<u64,u32>,next:Vec<u32>,mapping:Vec<u32>,force_collision:bool}
impl Builder {
 pub fn new(mode:Mode,policy:Policy,expected:usize,force_collision:bool)->Self {Self{mode,policy,stats:BuildStats::default(),sources:Vec::with_capacity(if mode==Mode::Baseline{expected}else{0}),rows:Vec::with_capacity(if mode==Mode::Baseline{0}else{expected}),contexts:Vec::new(),ctx_keys:HashMap::new(),strings:StringBuilder{paths:Paths::new(mode),heads:HashMap::new(),next:Vec::new(),force_collision},heads:HashMap::new(),next:Vec::new(),mapping:Vec::with_capacity(expected),force_collision}}
 pub fn push(&mut self,c:ColdLocal)->IndexResult<()> {
  let Self{mode,policy:_,stats,sources,rows,contexts,ctx_keys,strings,heads,next,mapping,force_collision}=self;

        if c.class!=AccessClass::BoundLocal{return Err(IndexError::UnsupportedClass)}
        if *mode==Mode::Baseline{let t=Instant::now();let k=slot_id(sources.len())?;sources.push(Arc::new(c));mapping.push(k);stats.row_ns+=t.elapsed().as_nanos() as u64;return Ok(())}
        let t=Instant::now();let context_key=(Arc::as_ptr(&c.authority) as usize,c.candidate.revision.0);let ctx=match ctx_keys.get(&context_key){Some(i)=>*i,None=>{let i=slot_id(contexts.len())?;contexts.push(Context{authority:c.authority.clone(),revision:c.candidate.revision});ctx_keys.insert(context_key,i);i}};
        let (dir,base)=relative(&c)?;let dir=strings.intern(dir)?;let base=strings.intern(base)?;stats.path_intern_ns+=t.elapsed().as_nanos() as u64;
        let (stamp,birth,flags)=stamp(c.candidate.stamp);let row=Row{item:c.candidate.item.0,rep:c.candidate.representation.0,canonical:c.candidate.canonical,selected:c.candidate.selected,digest:c.candidate.digest,stamp,birth,context:ctx,dir,base,flags};
        let t=Instant::now();let h=if *force_collision{0}else{hash(&row)};let mut found=heads.get(&h).copied().unwrap_or(u32::MAX);let mut existing=None;while found!=u32::MAX{if rows[found as usize]==row{existing=Some(found);break}found=next[found as usize];}stats.dedup_ns+=t.elapsed().as_nanos() as u64;
        let t=Instant::now();let k=if let Some(i)=existing{i}else{let k=slot_id(rows.len())?;if k==u32::MAX{return Err(IndexError::Capacity)}rows.push(row);next.push(heads.get(&h).copied().unwrap_or(u32::MAX));heads.insert(h,k);k};mapping.push(k);stats.row_ns+=t.elapsed().as_nanos() as u64;
  Ok(())
 }
 pub fn finish(self,n:usize,seed:u64)->IndexResult<(Batch,BuildStats)> {
  let Self{mode,policy,mut stats,mut sources,mut rows,mut contexts,ctx_keys,strings,heads,next,mapping,force_collision:_}=self;
  let mut strings=strings;
    let t=Instant::now();drop(heads);drop(next);drop(ctx_keys);drop(strings.heads);drop(strings.next);strings.paths.shrink();rows.shrink_to_fit();sources.shrink_to_fit();contexts.shrink_to_fit();let snapshot=Arc::new(Snapshot{id:next_id(&NEXT)?,live:AtomicBool::new(true),policy,data:if mode==Mode::Baseline{Data::A(sources)}else{Data::Dense(rows)},contexts,paths:strings.paths});stats.publish_ns=t.elapsed().as_nanos() as u64;
    if mapping.is_empty()&&n>0{return Err(IndexError::InvalidKey)}let t=Instant::now();let mut entries=Vec::with_capacity(n);let mut mapping=mapping;let mut rng=seed;if seed!=0{for i in (1..mapping.len()).rev(){rng^=rng<<13;rng^=rng>>7;rng^=rng<<17;mapping.swap(i,rng as usize%(i+1));}}for i in 0..n{let source=mapping[i%mapping.len()];entries.push(Occurrence{id:(i as u128+1).to_le_bytes(),source,origin:0});}drop(mapping);stats.entries_ns=t.elapsed().as_nanos() as u64;Ok((Batch{snapshot,entries},stats))

 }
}
pub fn build(inputs:Vec<ColdLocal>,n:usize,mode:Mode,policy:Policy,seed:u64,force_collision:bool)->IndexResult<(Batch,BuildStats)>{let mut builder=Builder::new(mode,policy,inputs.len(),force_collision);for c in inputs {builder.push(c)?;}builder.finish(n,seed)}

pub fn equivalent(a:&ColdLocal,b:&ColdLocal)->bool{a.class==b.class&&same(&a.candidate,&b.candidate)&&a.candidate.revision==b.candidate.revision&&raw(&a.candidate.path)==raw(&b.candidate.path)&&raw(&a.relative)==raw(&b.relative)&&Arc::ptr_eq(&a.authority,&b.authority)}
#[derive(Default,Clone,Copy)]pub struct ResolveStats {pub sql:u64,pub materialize:u64,pub count:u64}
thread_local! {static RESOLVE:std::cell::RefCell<ResolveStats>=std::cell::RefCell::new(ResolveStats::default());}
pub fn note_resolve(sql:u64,materialize:u64){RESOLVE.with(|r|{let mut r=r.borrow_mut();r.sql+=sql;r.materialize+=materialize;r.count+=1;});}
pub fn reset_resolve(){RESOLVE.with(|r|*r.borrow_mut()=ResolveStats::default());}
pub fn resolve_stats()->ResolveStats{RESOLVE.with(|r|*r.borrow())}
pub fn visit(db:&Path,limit:usize,random_seed:u64,mut emit:impl FnMut(ColdLocal))->crate::Result<Value>{
    let conn=rusqlite::Connection::open(db)?;let ids=conn.prepare("SELECT id FROM nl_items ORDER BY id LIMIT ?")?.query_map([limit as i64],|q|Ok(ItemId(q.get(0)?)))?.collect::<rusqlite::Result<Vec<_>>>()?;let mut ids=ids;let mut rng=random_seed;if rng!=0{for i in (1..ids.len()).rev(){rng^=rng<<13;rng^=rng>>7;rng^=rng<<17;ids.swap(i,rng as usize%(i+1));}}
    let mut r=LibraryReader::open(db)?;let revision=r.revision()?;let mut roots:HashMap<i64,Arc<Authority>>=HashMap::new();let mut selection_ns=0u64;reset_resolve();let at=Instant::now();
    for item in ids{let selection_start=Instant::now();let root_id:i64=conn.query_row("SELECT z.id FROM nl_representations x JOIN nl_locations l ON l.rep_id=x.id JOIN nl_roots z ON z.id=l.root_id WHERE x.item_id=? AND l.state=0 AND z.status=0 AND x.eligible=1 ORDER BY x.id DESC,l.id LIMIT 1",[item.0],|q|q.get(0))?;let cold=r.d1_select(item,revision,roots.get(&root_id).cloned()).map_err(|_|Error::SourceChanged)?;roots.entry(root_id).or_insert_with(||cold.authority());selection_ns+=selection_start.elapsed().as_nanos() as u64;emit(cold);}
    let total=at.elapsed().as_nanos() as u64;let rs=resolve_stats();Ok(json!({"library_select_total_ns":selection_ns,"loop_including_consumer_ns":total,"resolve_sql_ns":rs.sql,"candidate_materialization_ns":rs.materialize,"other_selection_ns":selection_ns.saturating_sub(rs.sql+rs.materialize),"resolve_count":rs.count,"roots":roots.len(),"note":"other selection includes additional root-ID lookup for shared-authority pool, real D1 UUID/context/revision queries, DB canonicalization and consumer excluded"}))
}
pub fn load(db:&Path,limit:usize,seed:u64)->crate::Result<(Vec<ColdLocal>,Value)>{let mut result=Vec::with_capacity(limit);let stats=visit(db,limit,seed,|c|result.push(c))?;Ok((result,stats))}

pub fn layout()->Value{json!({"cold_size":std::mem::size_of::<ColdLocal>(),"cold_alignment":std::mem::align_of::<ColdLocal>(),"candidate_size":std::mem::size_of::<ResolvedPlayableCandidate>(),"stamp_size":std::mem::size_of::<Stamp>(),"stamp_alignment":std::mem::align_of::<Stamp>(),"option_u128":std::mem::size_of::<Option<u128>>(),"arc_handle":std::mem::size_of::<Arc<ColdLocal>>(),"arc_header_two_usizes":2*std::mem::size_of::<usize>(),"pathbuf":std::mem::size_of::<PathBuf>(),"authority_size":std::mem::size_of::<Authority>(),"row_size":std::mem::size_of::<Row>(),"span_size":std::mem::size_of::<Span>(),"context_size":std::mem::size_of::<Context>(),"key_size":std::mem::size_of::<SourceKey>(),"occurrence_size":std::mem::size_of::<Occurrence>(),"cold_offsets":{"class":std::mem::offset_of!(ColdLocal,class),"candidate":std::mem::offset_of!(ColdLocal,candidate),"relative":std::mem::offset_of!(ColdLocal,relative),"authority":std::mem::offset_of!(ColdLocal,authority)}})}
pub fn cardinality(inputs:&[ColdLocal])->Value{let mut roots=std::collections::HashSet::new();let mut dirs=std::collections::HashSet::new();let mut bases=std::collections::HashSet::new();let mut reps=std::collections::HashSet::new();let mut digests=std::collections::HashSet::new();let mut lengths=Vec::new();let mut absolute_cap=0;let mut relative_cap=0;for c in inputs{roots.insert(Arc::as_ptr(&c.authority) as usize);if let Ok((d,b))=relative(c){dirs.insert(d.to_vec());bases.insert(b.to_vec());}reps.insert((c.authority.library,c.candidate.representation.0));digests.insert(c.candidate.digest);lengths.push(raw(&c.relative).len());absolute_cap+=c.candidate.path.capacity();relative_cap+=c.relative.capacity();}lengths.sort();json!({"sources":inputs.len(),"roots":roots.len(),"directory_prefixes":dirs.len(),"basenames":bases.len(),"representations":reps.len(),"digests":digests.len(),"relative_path_min":lengths.first(),"relative_path_max":lengths.last(),"relative_path_p50":lengths.get(lengths.len()/2),"absolute_path_total_capacity":absolute_cap,"relative_path_total_capacity":relative_cap,"authority_fields_shared_per_root":true})}

#[path="d12_contracts.rs"]
pub mod contracts;

pub fn seal_start(policy:Policy)->sha2::Sha256{use sha2::Digest;let mut h=sha2::Sha256::new();h.update([match policy{Policy::R1=>0,Policy::R2=>1}]);h}
pub fn seal(h:&mut sha2::Sha256,c:&ColdLocal){use sha2::Digest;fn bytes(h:&mut sha2::Sha256,v:&[u8]){h.update((v.len() as u64).to_le_bytes());h.update(v)}h.update([c.class as u8]);h.update((Arc::as_ptr(&c.authority) as usize).to_le_bytes());h.update(c.authority.library);h.update(c.authority.root_id.to_le_bytes());bytes(h,raw(&c.authority.database));bytes(h,raw(&c.authority.root_path));bytes(h,c.authority.root_anchor.as_bytes());h.update(c.candidate.item.0.to_le_bytes());h.update(c.candidate.representation.0.to_le_bytes());h.update(c.candidate.revision.0.to_le_bytes());h.update(c.candidate.canonical);h.update(c.candidate.selected);h.update(c.candidate.digest);let (s,b,f)=stamp(c.candidate.stamp);for x in s{h.update(x.to_le_bytes())}for x in b{h.update(x.to_le_bytes())}h.update(f.to_le_bytes());bytes(h,raw(&c.relative));bytes(h,raw(&c.candidate.path));}
pub fn seal_end(h:sha2::Sha256)->[u8;32]{use sha2::Digest;h.finalize().into()}
