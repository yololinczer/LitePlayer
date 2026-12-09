"""Install raw causality/resource diagnostics only in the isolated tests."""
from prepare import replace

def install(rt):
    replace(rt/'Cargo.toml','[dev-dependencies]','[dev-dependencies]\nserde_json="1"')
    lib=rt.parent/'liteplayer-library'
    with (rt.parent/'liteplayer-ffmpeg/src/library.rs').open('a') as f:f.write('\nimpl PinnedLocalFile {pub fn d2_owner_id(&self)->usize {Arc::as_ptr(&self.file) as usize}}\n')
    with (lib/'src/d12_index.rs').open('a') as f:f.write('\nimpl SourceKey {pub fn coordinates(self)->(u64,u32){(self.owner,self.index)}}\n')
    with (rt/'src/d2_source.rs').open('a') as f:f.write('''
impl ColdSource {pub(crate) fn coordinates(&self)->Option<(u64,u32)>{match &self.metadata{Metadata::Indexed(_,key)=>Some(key.coordinates()),Metadata::Extracted(_,_)=>None}}}
''')
    with (rt/'src/queue_edits.rs').open('a') as f:f.write('''
#[cfg(all(test,feature="diagnostics"))]
impl QueueEdits {
    pub(crate) fn d2_retention(&self)->(usize,usize) {
        let mut pins=0;let mut generations=std::collections::HashSet::new();
        for r in &self.records{if let Inverse::Reinsert{saved,..}=&r.inverse {
            match &saved.source {Some(SessionSource::BoundLocal(s))=>{pins+=1;if let Some(c)=&s.frozen{if let Some((g,_))=c.coordinates(){generations.insert(g);}}},Some(SessionSource::ColdBoundLocal(c))=>{if let Some((g,_))=c.coordinates(){generations.insert(g);}},_=>{}}
        }}(pins,generations.len())
    }
}
''')
    owner=rt/'src/application_owner.rs'
    s=owner.read_text();start=s.index('            writeln!(f,"event={event}');end=s.index('\n',start)
    s=s[:start]+'''            let entry=binding.or_else(||source.map(|s|&s.entry)).or_else(||self.cold_worker.as_ref().map(|w|&w.request.source.entry)).or_else(||self.queue.pending.as_ref().map(|p|&p.entry)).or_else(||self.grant.as_ref().map(|g|&g.target)).or_else(||self.queue.accepted.as_ref().map(|a|&a.entry));
            let coordinates=source.or_else(||entry.and_then(|e|self.cold.get(&e.id))).and_then(|s|s.coordinates());
            let fingerprint=entry.map(|e|e.canonical.bytes().into_iter().chain(e.selected.bytes()).chain(e.representation.bytes()).map(|b|format!("{b:02x}")).collect::<String>());
            let (undo_pins,undo_generations)=self.edits.d2_retention();
            let data=serde_json::json!({"event_id":D2_EVENT_ID.fetch_add(1,Ordering::Relaxed),"event":event,"causal_parent":request.and_then(|r|r.command).or_else(||self.queue.pending.as_ref().and_then(|p|p.command)).map(|c|c.0),"command_id":request.and_then(|r|r.command).or_else(||self.queue.pending.as_ref().and_then(|p|p.command)).map(|c|c.0),"queue_revision":self.queue.revision,"occurrence_id":entry.map(|e|e.id.bytes()),"source_key_namespace":coordinates.map(|v|v.0),"source_key_index":coordinates.map(|v|v.1),"source_candidate_fingerprint":fingerprint,"source_access_class":entry.map(|e|if source.is_some()||self.known_bound.contains(&e.id)||self.cold.contains_key(&e.id)||self.bound_local.contains_key(&e.id){"BoundLocal"}else if self.remote.contains_key(&e.id){"Remote"}else{"LegacyLocal"}),"accepted":self.queue.accepted.as_ref().map(|a|a.entry.id.bytes()),"pending":self.queue.pending.as_ref().map(|p|p.entry.id.bytes()),"native_generation":self.queue.accepted.as_ref().map(|a|a.generation),"media_epoch":self.queue.accepted.as_ref().map(|a|a.media_epoch),"preparation_plan_token":self.grant.as_ref().and_then(|g|g.plan),"grant_identity":self.grant.as_ref().map(|g|g.id),"authorization_request_epoch":request.map(|r|r.epoch),"cancellation_state":cancellation.or_else(||self.cold_worker.as_ref().map(|w|w.cancel.cancelled())),"active_lease_count":self.queue.accepted.as_ref().map_or(0,|a|usize::from(self.bound_local.contains_key(&a.entry.id))),"prepared_lease_count":self.grant.as_ref().map_or(0,|g|usize::from(self.bound_local.contains_key(&g.target.id))),"authorization_in_flight":usize::from(self.cold_worker.is_some()),"exact_restored_lease_count":self.bound_local.values().filter(|s|s.frozen.is_some()).count(),"undo_retained_lease_count":undo_pins,"undo_source_table_generations":undo_generations,"source_table_generation":coordinates.map(|v|v.0),"actual_native_action":event,"result":result});
            writeln!(f,"{data}").unwrap();'''+s[end:];owner.write_text(s)
    replace(owner,'        self.pending_cause = Some((p.intent, cause));','        self.cold_note("open_requested","typed source lookup");\n        self.pending_cause = Some((p.intent, cause));')
    replace(owner,'                let mut source=source.clone();','                self.cold_note_binding("warm_source_saved",&format!("pin_owner={}",source.file.d2_owner_id()),&source.entry);\n                let mut source=source.clone();')
    replace(owner,'                    if let Some(cold)=source.frozen.clone(){self.cold.insert(saved.entry.id,cold);}','                    self.cold_note_binding("warm_source_restored",&format!("pin_owner={}",source.file.d2_owner_id()),&source.entry);\n                    if let Some(cold)=source.frozen.clone(){self.cold.insert(saved.entry.id,cold);}')
    replace(owner,'    fn execute(&mut self, c: &mut Control, hub: &mut api::Hub, e: api::Envelope) {','    fn execute(&mut self, c: &mut Control, hub: &mut api::Hub, e: api::Envelope) {\n        self.cold_note("owner_command",&format!("command_id={}",e.id.0));')
    replace(owner,'                    if adopted {','                    if adopted {\n                        self.cold_note("prepared_committed","existing Grant adoption passed");')
    with owner.open('a') as f:f.write('\n#[cfg(all(test,feature="diagnostics"))]\nstatic D2_EVENT_ID:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(1);\n')
    with (rt/'src/control/prepared.rs').open('a') as f:f.write('\n#[cfg(all(test,feature="diagnostics"))]\npub(crate) fn d2_validate_pin(source:&SourceSpec,target:SourceIdentity)->Result<(),RuntimeError>{validate_source_identity(source,target)}\n')
    with (rt/'src/control.rs').open('a') as f:f.write('\n#[cfg(all(test,feature="diagnostics"))]\npub(crate) use prepared::d2_validate_pin;\n')
