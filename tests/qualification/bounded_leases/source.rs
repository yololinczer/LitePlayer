//! Isolated typed selection. A key locates immutable metadata; it grants no I/O.
use crate::{RuntimeError, application::QueueEntry};
use liteplayer_library::{Cancellation, LibraryReader, d1_research::{ColdLocal, Renewal, index::{Snapshot, SourceKey, Policy}}};
use std::sync::Arc;

#[derive(Clone)]
enum Metadata {
    Indexed(Arc<Snapshot>, SourceKey),
    Extracted(Box<ColdLocal>, Policy),
}
#[derive(Clone)]
pub struct ColdSource { pub(crate) entry: QueueEntry, metadata: Metadata }
impl std::fmt::Debug for ColdSource {
    fn fmt(&self,f:&mut std::fmt::Formatter<'_>)->std::fmt::Result {
        f.debug_struct("ColdBoundLocal").field("occurrence",&self.entry.id).finish()
    }
}
impl ColdSource {
    pub fn new(table:Arc<Snapshot>,key:SourceKey,id:liteplayer_queue::QueueEntryId)->Result<Self,RuntimeError> {
        let c=table.reconstruct(key).map_err(|_|RuntimeError::InvalidSource)?;
        if !table.is_live(){return Err(RuntimeError::InvalidSource)}
        let entry=c.entry(id).map_err(|_|RuntimeError::InvalidSource)?;
        Ok(Self{entry,metadata:Metadata::Indexed(table,key)})
    }
    pub fn entry(&self)->&QueueEntry {&self.entry}
    pub(crate) fn record(&self)->Result<(ColdLocal,Policy),RuntimeError> {
        match &self.metadata {
            Metadata::Indexed(t,k) if t.is_live()=>Ok((t.reconstruct(*k).map_err(|_|RuntimeError::InvalidSource)?,t.policy())),
            Metadata::Extracted(c,p)=>Ok(((**c).clone(),*p)),
            _=>Err(RuntimeError::InvalidSource),
        }
    }
    // Undo owns ONE original record, never the full old table generation.
    pub fn extracted(&self)->Result<Self,RuntimeError> {
        // Metadata retirement cancels indexed jobs, not the library authority.
        // A detached Undo selection still needs a NEW guarded authorization.
        let (c,p)=match &self.metadata {Metadata::Indexed(t,k)=>(t.reconstruct(*k).map_err(|_|RuntimeError::InvalidSource)?,t.policy()),Metadata::Extracted(c,p)=>((**c).clone(),*p)};
        Ok(Self{entry:self.entry.clone(),metadata:Metadata::Extracted(Box::new(c),p)})
    }
    pub(crate) fn metadata_bytes(&self)->usize {
        fn bytes(c:&ColdLocal)->usize {c.retained_bytes()}
        match &self.metadata {Metadata::Extracted(c,_)=>bytes(c),Metadata::Indexed(_,_)=>self.record().map_or(usize::MAX/2,|(c,_)|bytes(&c))}
    }
    pub(crate) fn same(&self,other:&Self)->bool {
        self.entry==other.entry && self.record().and_then(|(a,p)|other.record().map(|(b,q)|(a,b,p,q))).is_ok_and(|(a,b,p,q)|p==q&&liteplayer_library::d1_research::index::equivalent(&a,&b))
    }
    pub(crate) fn bind(&self,cancel:&Cancellation)->Result<super::ResolvedLocalSource,String> {
        let (cold,policy)=self.record().map_err(|e|format!("{e:?}"))?;
        let mut reader=LibraryReader::open(cold.authority().database()).map_err(|e|format!("{e:?}"))?;
        let lease=match &self.metadata {
            Metadata::Indexed(t,k)=>t.bind(*k,&mut reader,self.entry.id,cancel).map_err(|e|format!("{e:?}"))?,
            Metadata::Extracted(_,_)=>cold.bind(&mut reader,match policy{Policy::R1=>Renewal::StrictFrozen,Policy::R2=>Renewal::SameIdentityCurrentRevision},self.entry.id,cancel).map_err(|e|format!("{e:?}"))?,
        };
        if lease.entry!=self.entry {return Err("FrozenEntryMismatch".into())}
        super::ResolvedLocalSource::new(lease.entry,lease.pin).map_err(|e|format!("{e:?}"))
    }
}
