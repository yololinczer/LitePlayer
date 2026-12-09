//! Research extension copied ONLY into a frozen library. No production module.
//! C always calls the existing LibraryReader authorization. D derives a root
//! capability from a successful existing authorization and reuses its traversal
//! and PinnedLocalFile verifier. Neither token is an authorization by pathname.
use crate::*;
use liteplayer_ffmpeg::PinnedLocalFile;
use liteplayer_queue::{QueueEntry,QueueEntryId};
use rusqlite::OptionalExtension;
use std::{fs::{File,OpenOptions},path::{Path,PathBuf},os::unix::fs::OpenOptionsExt,
    sync::{Arc,Mutex,Weak,atomic::{AtomicBool,Ordering}}};

#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum AccessClass {BoundLocal,LegacyLocal,Remote}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Dispatch {BoundLease,NeedsAuthorization,LegacyPath,AuthorizedRemote,MissingRemoteRequest}
pub fn dispatch(class:AccessClass,lease:bool)->Dispatch {
    match (class,lease) {(AccessClass::BoundLocal,true)=>Dispatch::BoundLease,
        (AccessClass::BoundLocal,false)=>Dispatch::NeedsAuthorization,
        (AccessClass::LegacyLocal,_)=>Dispatch::LegacyPath,
        (AccessClass::Remote,true)=>Dispatch::AuthorizedRemote,
        (AccessClass::Remote,false)=>Dispatch::MissingRemoteRequest}
}
#[derive(Debug)]
pub enum ColdError {Library(Error),AuthorityMismatch,Revoked,IdentityChanged,Cancelled}
impl From<Error> for ColdError {fn from(e:Error)->Self{Self::Library(e)}}
impl From<std::io::Error> for ColdError {fn from(e:std::io::Error)->Self{Self::Library(Error::Io(e))}}
pub type ColdResult<T>=std::result::Result<T,ColdError>;
#[derive(Debug)]
pub struct Authority {
    library:[u8;16], database:PathBuf, root_id:i64, root_path:PathBuf, root_anchor:String,
    root_file:Mutex<Weak<File>>,
    // Explicit research revocation. Production pins do NOT consult this flag.
    live:AtomicBool,
}
impl Authority {
    pub fn revoke(&self){self.live.store(false,Ordering::Release)}
    pub fn root_path(&self)->&Path{&self.root_path}
    pub fn root_id(&self)->i64{self.root_id}
}
#[derive(Clone,Debug)]
pub struct ColdLocal {
    class:AccessClass, candidate:ResolvedPlayableCandidate, relative:PathBuf,
    authority:Arc<Authority>,
}
#[derive(Clone,Copy,Debug)]
pub enum Renewal {StrictFrozen,SameIdentityCurrentRevision}
pub struct Lease {pub entry:QueueEntry,pub pin:PinnedLocalFile}
#[derive(Debug)]
pub struct RootCapability {authority:Arc<Authority>,root:Arc<File>,original:ResolvedPlayableCandidate}
fn uuid(r:&LibraryReader)->ColdResult<[u8;16]> {
    let v:Vec<u8>=r.conn.query_row("SELECT uuid FROM nl_meta WHERE singleton=1",[],|q|q.get(0)).map_err(Error::from)?;
    v.try_into().map_err(|_|ColdError::AuthorityMismatch)
}
fn context(r:&LibraryReader,c:&ResolvedPlayableCandidate)->ColdResult<(i64,PathBuf,PathBuf,String)> {
    let row=r.conn.query_row("SELECT z.id,z.path,l.relative,z.anchor FROM nl_locations l JOIN nl_roots z ON z.id=l.root_id WHERE l.rep_id=? AND l.state=0 AND z.status=0 ORDER BY l.id LIMIT 1",[c.representation.0],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Vec<u8>>(1)?,r.get::<_,Vec<u8>>(2)?,r.get::<_,String>(3)?))).optional().map_err(Error::from)?.ok_or(Error::Unavailable)?;
    let root=crate::store::blob_path(row.1);let relative=crate::store::blob_path(row.2);
    if root.join(&relative)!=c.path{return Err(ColdError::IdentityChanged)}
    Ok((row.0,root,relative,row.3))
}
fn same(a:&ResolvedPlayableCandidate,b:&ResolvedPlayableCandidate)->bool {
    a.item==b.item&&a.representation==b.representation&&a.path==b.path&&a.stamp==b.stamp
        &&a.digest==b.digest&&a.canonical==b.canonical&&a.selected==b.selected
}
impl LibraryReader {
    /// Resolve-only selection. NO media descriptor, digest verification or grant.
    pub fn d1_select(&mut self,id:ItemId,revision:LibraryRevision,shared:Option<Arc<Authority>>)->ColdResult<ColdLocal> {
        let c=self.resolve(id,revision)?;let library=uuid(self)?;
        let database=PathBuf::from(self.conn.path().ok_or(ColdError::AuthorityMismatch)?).canonicalize()?;
        let (root_id,root_path,relative,root_anchor)=context(self,&c)?;
        let authority=match shared {
            Some(a)=>{if a.library!=library||a.database!=database||a.root_id!=root_id||a.root_path!=root_path||a.root_anchor!=root_anchor{return Err(ColdError::AuthorityMismatch)}a},
            None=>Arc::new(Authority{library,database,root_id,root_path,root_anchor,live:AtomicBool::new(true),root_file:Mutex::new(Weak::new())}),
        };
        if self.revision()?!=revision{return Err(Error::StaleRevision.into())}
        Ok(ColdLocal{class:AccessClass::BoundLocal,candidate:c,relative,authority})
    }
}
impl ColdLocal {
    pub fn candidate(&self)->&ResolvedPlayableCandidate{&self.candidate}
    pub fn authority(&self)->Arc<Authority>{self.authority.clone()}
    pub fn class(&self)->AccessClass{self.class}
    pub fn relative(&self)->&Path{&self.relative}
    fn check(&self,r:&LibraryReader,cancel:&Cancellation)->ColdResult<()> {
        if cancel.cancelled(){return Err(ColdError::Cancelled)}
        if !self.authority.live.load(Ordering::Acquire){return Err(ColdError::Revoked)}
        if uuid(r)?!=self.authority.library{return Err(ColdError::AuthorityMismatch)}
        if PathBuf::from(r.conn.path().ok_or(ColdError::AuthorityMismatch)?).canonicalize()?!=self.authority.database{return Err(ColdError::AuthorityMismatch)}
        Ok(())
    }
    /// Reuse is permitted only after a fresh successful admission authorization.
    pub fn bind(&self,r:&mut LibraryReader,policy:Renewal,id:QueueEntryId,cancel:&Cancellation)->ColdResult<Lease> {
        self.check(r,cancel)?;
        let revision=match policy {Renewal::StrictFrozen=>self.candidate.revision,Renewal::SameIdentityCurrentRevision=>r.revision()?};
        let authorized=r.authorize(self.candidate.item,revision,cancel)?;
        if !same(&self.candidate,authorized.candidate()){return Err(ColdError::IdentityChanged)}
        let (root,path,relative,anchor)=context(r,authorized.candidate())?;
        if root!=self.authority.root_id||path!=self.authority.root_path||relative!=self.relative||anchor!=self.authority.root_anchor{return Err(ColdError::AuthorityMismatch)}
        self.check(r,cancel)?;
        if r.revision()?!=revision{return Err(Error::StaleRevision.into())}
        let (entry,pin)=authorized.queue_source(id)?;
        Ok(Lease{entry,pin})
    }
    /// NOT a general exact-open-file-description guarantee after dropping FDs.
    pub fn root_capability(&self,r:&mut LibraryReader,cancel:&Cancellation)->ColdResult<Arc<RootCapability>> {
        let warm=self.bind(r,Renewal::StrictFrozen,QueueEntryId::new([255;16]).unwrap(),cancel)?;
        let mut pool=self.authority.root_file.lock().unwrap();
        let root=match pool.upgrade(){Some(root)=>root,None=>{
            let file=OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY|libc::O_NOFOLLOW|libc::O_CLOEXEC|libc::O_NONBLOCK).open(&self.authority.root_path)?;
            let file=Arc::new(file);*pool=Arc::downgrade(&file);file
        }};
        drop(pool);
        if crate::scanner::root_anchor(&root.metadata()?)!=self.authority.root_anchor{return Err(ColdError::AuthorityMismatch)}
        let cap=Arc::new(RootCapability{authority:self.authority.clone(),root,original:self.candidate.clone()});
        let check=cap.bind(self,QueueEntryId::new([254;16]).unwrap(),cancel)?;
        if !warm.pin.equivalent(&check.pin){return Err(ColdError::IdentityChanged)}
        self.check(r,cancel)?;
        if r.revision()?!=self.candidate.revision{return Err(Error::StaleRevision.into())}
        Ok(cap)
    }
    fn entry(&self,id:QueueEntryId)->ColdResult<QueueEntry> {
        let c=&self.candidate;
        QueueEntry::new(id,liteplayer_queue::CanonicalId::new(c.canonical).map_err(|_|Error::Corrupt)?,
            liteplayer_queue::SelectedSourceId::new(c.selected).map_err(|_|Error::Corrupt)?,
            liteplayer_queue::RepresentationId::new(c.digest).map_err(|_|Error::Corrupt)?,c.path.clone()).map_err(|_|Error::Corrupt.into())
    }
}
impl RootCapability {
    pub fn bind(&self,c:&ColdLocal,id:QueueEntryId,cancel:&Cancellation)->ColdResult<Lease> {
        if cancel.cancelled(){return Err(ColdError::Cancelled)}
        if !self.authority.live.load(Ordering::Acquire){return Err(ColdError::Revoked)}
        if !Arc::ptr_eq(&self.authority,&c.authority){return Err(ColdError::AuthorityMismatch)}
        if !same(&self.original,&c.candidate){return Err(ColdError::IdentityChanged)}
        if crate::scanner::root_anchor(&self.root.metadata()?)!=self.authority.root_anchor{return Err(ColdError::AuthorityMismatch)}
        // Shared ORIGINAL open_beneath traversal, not a second path resolver.
        let file=crate::scanner::d1_open_from_root(self.root.try_clone()?,&c.relative)?;
        if Stamp::read(&file.metadata()?)!=c.candidate.stamp{return Err(ColdError::IdentityChanged)}
        let pin=PinnedLocalFile::verify(file,c.candidate.path.clone(),c.candidate.digest,||cancel.cancelled())
            .map_err(|_|ColdError::Library(Error::SourceChanged))?;
        if cancel.cancelled(){return Err(ColdError::Cancelled)}
        if !self.authority.live.load(Ordering::Acquire){return Err(ColdError::Revoked)}
        Ok(Lease{entry:c.entry(id)?,pin})
    }
}

/// Optional deterministic checkpoints and byte/CPU evidence. Library-only probe,
/// never the audio callback; disabled unless a research caller installs a hook.
pub use liteplayer_ffmpeg::d1_probe as probe;
