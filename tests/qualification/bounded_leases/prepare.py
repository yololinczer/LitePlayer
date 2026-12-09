#!/usr/bin/env python3
"""Install D2 in a hash-verified copy. Production files are never destinations."""
from pathlib import Path
import argparse, shutil, json, hashlib

def replace(p,old,new):
    s=p.read_text();assert s.count(old)==1,(str(p),old);p.write_text(s.replace(old,new))

def main():
    a=argparse.ArgumentParser();a.add_argument('--evidence',type=Path,required=True);e=a.parse_args().evidence.resolve()
    iso=e/'isolated';r=Path(__file__).resolve().parents[3];here=Path(__file__).resolve().parent
    assert iso!=r and (e/'initial-hashes.json').exists()
    lib=iso/'native/liteplayer-library';runtime=iso/'native/liteplayer-runtime';ff=iso/'native/liteplayer-ffmpeg'
    # Reuse D1 frozen identity and D1.2 AoS/arena code byte-exact, with small accessors.
    cold=(r/'tests/qualification/source_identity/cold.rs').read_text().replace('    fn entry(&self,id:', '    pub fn entry(&self,id:')
    cold+='\n#[path="d12_index.rs"]\npub mod index;\nimpl Authority { pub fn database(&self)->&Path {&self.database} pub fn retained_bytes(&self)->usize {std::mem::size_of::<Self>()+2*std::mem::size_of::<usize>()+self.database.capacity()+self.root_path.capacity()+self.root_anchor.capacity()} }\nimpl ColdLocal {pub fn retained_bytes(&self)->usize {std::mem::size_of::<Self>()+self.candidate.path.capacity()+self.relative.capacity()+self.authority.retained_bytes()}}\n'
    (lib/'src/d1_research.rs').write_text(cold)
    for src,dst in [('index.rs','d12_index.rs'),('contracts.rs','d12_contracts.rs')]:shutil.copy2(r/'tests/qualification/compact_source'/src,lib/'src'/dst)
    with (lib/'src/d12_index.rs').open('a') as f:f.write('\nimpl Snapshot {pub fn policy(&self)->Policy {self.policy}}\n')
    shutil.copy2(r/'tests/qualification/source_identity/probe.rs',ff/'src/d1_probe.rs')
    for p,module in [(lib/'src/lib.rs','d1_research'),(ff/'src/lib.rs','d1_probe')]:
        with p.open('a') as f:f.write(f'\npub mod {module};\n')
    with (lib/'src/scanner.rs').open('a') as f:f.write('\npub(crate) fn d1_open_from_root(file: File,relative:&Path)->Result<File>{open_relative(file,relative)}\n')
    replace(ff/'Cargo.toml','[dependencies]','[dependencies]\nlibc="0.2"')
    replace(lib/'Cargo.toml','[dependencies]','[dependencies]\nserde_json="1"')
    replace(runtime/'Cargo.toml','[dependencies]','[dependencies]\nliteplayer-library={path="../liteplayer-library"}')
    replace(lib/'src/authorization.rs','        let file = crate::scanner::open_authorized_beneath','        liteplayer_ffmpeg::d1_probe::event("after_root_anchor",0);\n        let file = crate::scanner::open_authorized_beneath')
    replace(lib/'src/authorization.rs','        if self.revision()? != expected {','        liteplayer_ffmpeg::d1_probe::event("before_publish",0);\n        if self.revision()? != expected {')
    # The existing SHA loop, cancellation and all source/root validation remain intact.
    replace(ff/'src/library.rs','            if n == 0 {','            crate::d1_probe::read(n);\n            if n == 0 {')
    # Typed ColdBoundLocal is never a LegacyLocal request.
    shutil.copy2(here/'source.rs',runtime/'src/d2_source.rs')
    remote=runtime/'src/remote_session.rs'
    with remote.open('a') as f:f.write('\n#[path="d2_source.rs"]\nmod d2_source;\npub use d2_source::ColdSource;\n')
    replace(remote,'    BoundLocal(ResolvedLocalSource),','    BoundLocal(ResolvedLocalSource),\n    ColdBoundLocal(ColdSource),')
    replace(remote,'            Self::Local(e) => e,','            Self::Local(e) => e,\n            Self::ColdBoundLocal(c)=>c.entry(),')
    replace(runtime/'src/application.rs','pub use crate::remote_session::{','pub use crate::remote_session::{ColdSource,')
    owner=runtime/'src/application_owner.rs'
    replace(owner,'    deferred: VecDeque<api::Envelope>,','    cold: std::collections::BTreeMap<QueueEntryId, ColdSource>,\n    cold_request: Option<ColdRequest>,\n    cold_worker: Option<ColdWorker>,\n    next_auth:u64,\n    deferred: VecDeque<api::Envelope>,')
    replace(owner,'            deferred: VecDeque::with_capacity(INGRESS_CAPACITY),','            cold: Default::default(),cold_request:None,cold_worker:None,next_auth:0,\n            deferred: VecDeque::with_capacity(INGRESS_CAPACITY),')
    replace(owner,'        self.pending_cause = Some((p.intent, cause));','''        self.pending_cause = Some((p.intent, cause));
        if let Some(source)=self.cold.get(&p.entry.id) {
            if source.entry!=p.entry {self.queue.pending=None;if let Some(id)=p.command {hub.resolve(id,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));}return;}
            if !self.bound_local.contains_key(&p.entry.id) {
                let source=source.clone();self.cancel_cold();
                self.next_auth=self.next_auth.checked_add(1).expect("research authorization counter");
                self.cold_request=Some(ColdRequest{source,command:p.command,epoch:self.next_auth,revision:self.queue.revision,purpose:ColdPurpose::Open(p,cause)});
                c.ingress.wake.notify();return;
            }
        }''')
    replace(owner,'        } else {\n            Some(SessionSource::Local(entry.clone()))','''        } else if let Some(source)=self.cold.get(&entry.id) {
            (source.entry==*entry).then(||source.extracted().ok().map(SessionSource::ColdBoundLocal)).flatten()
        } else {
            Some(SessionSource::Local(entry.clone()))''')
    replace(owner,'                SessionSource::Local(_) => {}','                SessionSource::ColdBoundLocal(source)=>{self.cold.insert(saved.entry.id,source);},\n                SessionSource::Local(_) => {}')
    replace(owner,'                let mut locals = std::collections::BTreeMap::new();','                let mut locals = std::collections::BTreeMap::new();\n                let mut colds = std::collections::BTreeMap::new();')
    replace(owner,'                        SessionSource::Remote(r) => {','''                        SessionSource::ColdBoundLocal(r)=>{
                            if r.record().is_err() || self.bound_local.contains_key(&r.entry.id)&&!self.cold.contains_key(&r.entry.id) || self.cold.get(&r.entry.id).is_some_and(|old|!old.same(r)) {
                                hub.resolve(e.id,CommandOutcome::Rejected(CommandRejection::Queue(QueueError::IdentityReuse)));return;
                            }
                            if let Some(warm)=self.bound_local.get(&r.entry.id){locals.insert(r.entry.id,warm.clone());}
                            colds.insert(r.entry.id,r.clone());
                        },
                        SessionSource::Remote(r) => {''')
    replace(owner,'                                || self.bound_local.contains_key(&entry.id) =>','                                || self.bound_local.contains_key(&entry.id) || self.cold.contains_key(&entry.id) =>')
    replace(owner,'                updates = Some((remotes, locals));','                updates = Some((remotes, locals, colds));')
    replace(owner,'        if let Some((remotes, locals)) = updates {','        if let Some((remotes, locals, colds)) = updates {\n            self.cold=colds;')
    replace(owner,'        if reduction.queue_changed {\n            let live:', '        if reduction.queue_changed {\n            self.cancel_cold();\n            let live:')
    # Both ordinary removal and Undo retire no-longer-live logical bindings.
    s=owner.read_text().replace('self.bound_local.retain(|id, _| live.contains(id));','self.bound_local.retain(|id, _| live.contains(id));\n        self.cold.retain(|id,_|live.contains(id));');owner.write_text(s)
    replace(owner,'            Effect::Stop => {','            Effect::Stop => {\n                self.cancel_cold();')
    replace(owner,'            Effect::Shutdown => {','            Effect::Shutdown => {\n                self.cancel_cold();')
    replace(owner,'        if sticky {','        if sticky {\n            self.cancel_cold();')
    replace(owner,'        // Arm/Commit are shared Native operations, never fabricated receipts.','        self.cold_tick(c,&mut hub);\n        // Arm/Commit are shared Native operations, never fabricated receipts.')
    replace(owner,'        let shared = self.shared.clone();\n        let mut hub = shared.hub.lock().unwrap();\n        self.observe(c, &mut hub);\n        if self.grant.is_some() {','''        self.cancel_cold();
        if let Some(w)=self.cold_worker.take(){let _=w.join.join();drop(w.rx);}
        self.cold_request=None;
        let shared = self.shared.clone();
        let mut hub = shared.hub.lock().unwrap();
        self.observe(c, &mut hub);
        if self.grant.is_some() {''')
    replace(owner,'            api::Message::PrepareSuccessor { commit } => {','''            api::Message::PrepareSuccessor { commit } if self.queue.next_candidate().is_some_and(|t|self.cold.contains_key(&t.id)) => self.request_cold_successor(c,commit,Some(e.id)),
            api::Message::PrepareSuccessor { commit } => {''')
    replace(owner,'                                || self.bound_local.contains_key(&target.id) =>','                                =>')
    replace(owner,'                                SourceSpec::AutomaticLocal(target.local_path().to_path_buf()),','                                self.bound_local.get(&target.id).map_or_else(||SourceSpec::AutomaticLocal(target.local_path().to_path_buf()),|s|s.source()),')
    with owner.open('a') as f:f.write('\n'+(here/'owner.rs').read_text())
    # Native validator keeps the digest identity check, inspector consumes the pin.
    prepared=runtime/'src/control/prepared.rs'
    replace(prepared,'        SourceSpec::AutomaticLocal(_)\n','''        SourceSpec::PinnedLocal(file) if file.digest()!=target.representation => Err(error(PreparationError::InvalidIdentity)),
        SourceSpec::PinnedLocal(_) | SourceSpec::AutomaticLocal(_)
''')
    replace(runtime/'src/cre/owner.rs','            SourceSpec::AutomaticLocal(path) =>','''            SourceSpec::PinnedLocal(pin)=>Ok(Self::Local(LocalInspectedSource::inspect_pinned(pin,authority,revision,deadline,cancel,budget)?,None)),
            SourceSpec::AutomaticLocal(path) =>''')
    with (runtime/'src/cre/local.rs').open('a') as f:f.write('''
impl LocalInspectedSource {
    pub(crate) fn inspect_pinned(pin:liteplayer_ffmpeg::PinnedLocalFile,authority:PreparationAuthority,runtime_revision:u64,deadline:Instant,cancel:impl Fn()->bool+'static,budget:LocalIoBudget)->Result<Self,Error> {
        pin.check().map_err(|_|Error::PreparedMetadataChanged)?;
        let path=pin.path().to_path_buf();
        let fd=pin.descriptor().map_err(|_|Error::PreparedMetadataChanged)?;
        let before=stamp(fd.metadata().map_err(|_|Error::PreparedMetadataChanged)?)?;
        let source=FileByteSource::from_authorized_file(fd,cancel).and_then(|s|s.into_async(budget,false)).map_err(|_|Error::PreparedInspectionFailed)?;
        let inspected=inspect(source,authority,runtime_revision,deadline)?;
        pin.check().map_err(|_|Error::PreparedMetadataChanged)?;
        let owner=Self{path,stamp:before,inspected};owner.check_identity()?;Ok(owner)
    }
}
''')
    # Extend only private fixture admission to the same fixed manifest and same digest.
    q=runtime/'src/qualification.rs'
    replace(q,'        let SourceSpec::AutomaticLocal(path) = source else {\n            return Err(Error::InvalidSource);\n        };','''        let path=match source {SourceSpec::AutomaticLocal(p)=>p.as_path(),SourceSpec::PinnedLocal(pin)=>{pin.check().map_err(|_|Error::PreparedMetadataChanged)?;pin.path()},_=>return Err(Error::InvalidSource)};''')
    edits=runtime/'src/queue_edits.rs'
    replace(edits,'                                    SessionSource::Remote(r) => r.request.resource_bytes(),','                                    SessionSource::ColdBoundLocal(r)=>r.metadata_bytes(),\n                                    SessionSource::Remote(r) => r.request.resource_bytes(),')
    # Adapter's unchanged warm path compiles; cold path drops its pin after admission.
    adapter=iso/'native/liteplayer-app/src/adapter.rs'
    replace(adapter,'                                            SessionSource::Local(e) => e.id,','                                            SessionSource::ColdBoundLocal(s)=>s.entry().id,\n                                            SessionSource::Local(e) => e.id,')
    (e/'install.json').write_text(json.dumps({'isolated_only':True,'sha256_preserved':True,'root_verifier_body_preserved':True,'compact_index':'D1.2 exact + policy accessor','automatic_successor':'explicit diagnostic request initially'},indent=2)+'\n')
if __name__=='__main__':main()
