"""Preserve BoundLocal class even when a warm pin is missing or current detached."""
from prepare import replace
def install(rt):
    owner=rt/'src/application_owner.rs'
    replace(owner,'    cold: std::collections::BTreeMap<QueueEntryId, ColdSource>,','    known_bound:std::collections::HashSet<QueueEntryId>,\n    cold: std::collections::BTreeMap<QueueEntryId, ColdSource>,')
    replace(owner,'            cold: Default::default(),','            known_bound:Default::default(),\n            cold: Default::default(),')
    replace(owner,'        } else {\n            SourceSpec::AutomaticLocal(p.entry.local_path().to_path_buf())','''        } else if self.known_bound.contains(&p.entry.id) {
            self.cold_note_binding("missing_warm_lease_rejected","BoundLocal needs authority; no LegacyLocal fallback",&p.entry);
            self.queue.pending=None;
            if let Some(id)=p.command{hub.resolve(id,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));}
            return;
        } else {
            SourceSpec::AutomaticLocal(p.entry.local_path().to_path_buf())''')
    replace(owner,'        } else {\n            Some(SessionSource::Local(entry.clone()))','        } else if self.known_bound.contains(&entry.id) {None} else {\n            Some(SessionSource::Local(entry.clone()))')
    replace(owner,'                updates = Some((remotes, locals, colds));','''                let classes=sources.iter().filter(|s|matches!(s,SessionSource::BoundLocal(_)|SessionSource::ColdBoundLocal(_))).map(|s|s.entry().id).collect::<std::collections::HashSet<_>>();
                updates = Some((remotes, locals, colds,classes));''')
    replace(owner,'        if let Some((remotes, locals, colds)) = updates {\n            self.cold=colds;','''        if let Some((remotes, locals, mut colds,mut classes)) = updates {
            if let Some(a)=&self.queue.accepted {
                if self.known_bound.contains(&a.entry.id){classes.insert(a.entry.id);}
                if let Some(c)=self.cold.get(&a.entry.id){colds.entry(a.entry.id).or_insert_with(||c.extracted().unwrap_or_else(|_|c.clone()));}
            }
            self.known_bound=classes;
            self.cold=colds;''')
    replace(owner,'|| self.cold.contains_key(&entry.id) =>','|| self.known_bound.contains(&entry.id) =>')
    replace(owner,'                    self.bound_local.insert(saved.entry.id, source);','                    self.known_bound.insert(saved.entry.id);\n                    self.bound_local.insert(saved.entry.id, source);')
    replace(owner,'SessionSource::ColdBoundLocal(source)=>{self.cold.insert(saved.entry.id,source);}','SessionSource::ColdBoundLocal(source)=>{self.known_bound.insert(saved.entry.id);self.cold.insert(saved.entry.id,source);}')
    # Both Undo and ordinary queue edits retain metadata for a detached current.
    s=owner.read_text();s=s.replace('self.cold.retain(|id,_|live.contains(id));','self.cold.retain(|id,_|live.contains(id)||self.queue.accepted.as_ref().is_some_and(|a|a.entry.id==*id)||self.queue.pending.as_ref().is_some_and(|p|p.entry.id==*id));');owner.write_text(s)
    replace(owner,'        let cold=&self.cold;','''        let live:std::collections::HashSet<_>=self.queue.entries.iter().map(|e|e.id).chain(self.queue.accepted.as_ref().map(|a|a.entry.id)).chain(self.queue.pending.as_ref().map(|p|p.entry.id)).collect();
        self.cold.retain(|id,_|live.contains(id));
        let retained=self.edits.retained_occurrences();self.known_bound.retain(|id|live.contains(id)||retained.contains(id));
        let cold=&self.cold;''')
    # Fault injection stays on the pre-existing private qualification message port.
    app=rt/'src/application.rs'
    replace(app,'    LoseTerminalEvidence,','    LoseTerminalEvidence,\n    #[cfg(all(test,feature="diagnostics"))]\n    D2ForgetWarmLease(QueueEntryId),')
    replace(owner,'        let result = match e.message {','        let result = match e.message {\n            api::Message::D2ForgetWarmLease(id)=>{self.bound_local.remove(&id);Ok(())},')
