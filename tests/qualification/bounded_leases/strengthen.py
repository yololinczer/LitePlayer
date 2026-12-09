#!/usr/bin/env python3
"""Additional isolated guards discovered by call-site/Undo audit."""
from pathlib import Path
import argparse
from prepare import replace
def main():
    a=argparse.ArgumentParser();a.add_argument('--evidence',type=Path,required=True);e=a.parse_args().evidence.resolve();rt=e/'isolated/native/liteplayer-runtime'
    remote=rt/'src/remote_session.rs'
    replace(remote,'    pub(crate) file: liteplayer_ffmpeg::PinnedLocalFile,','    pub(crate) file: liteplayer_ffmpeg::PinnedLocalFile,\n    pub(crate) frozen:Option<ColdSource>,')
    replace(remote,'        Ok(Self { entry, file })','        Ok(Self { entry, file, frozen:None })')
    owner=rt/'src/application_owner.rs'
    replace(owner,'(&source.entry == entry).then(|| SessionSource::BoundLocal(source.clone()))','''(&source.entry == entry).then(|| {
                let mut source=source.clone();
                if let Some(cold)=self.cold.get(&entry.id){source.frozen=cold.extracted().ok();}
                SessionSource::BoundLocal(source)
            })''')
    replace(owner,'                    self.bound_local.insert(saved.entry.id, source);','                    if let Some(cold)=source.frozen.clone(){self.cold.insert(saved.entry.id,cold);}\n                    self.bound_local.insert(saved.entry.id, source);')
    replace(owner,'                        SessionSource::BoundLocal(r) => {','''                        SessionSource::BoundLocal(r) => {
                            if self.cold.contains_key(&r.entry.id) {
                                hub.resolve(e.id,CommandOutcome::Rejected(CommandRejection::Queue(QueueError::IdentityReuse)));return;
                            }''')
    # Plain ReplaceQueue never erases source class, including when no warm pin remains.
    replace(owner,'        let resume = matches!(command, SessionCommand::Resume);','''        if let SessionCommand::ReplaceQueue{entries,..}=&command {
            if updates.is_none() && entries.iter().any(|entry|self.cold.get(&entry.id).is_some_and(|s|s.entry!=*entry)) {
                hub.resolve(e.id,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));return;
            }
        }
        let resume = matches!(command, SessionCommand::Resume);''')
    edits=rt/'src/queue_edits.rs'
    replace(edits,'SessionSource::BoundLocal(r) => r.file.path().as_os_str().len(),','SessionSource::BoundLocal(r) => r.file.path().as_os_str().len()+r.frozen.as_ref().map_or(0,|s|s.metadata_bytes()),')
    # Deterministic test hooks run only on the authorization thread, never the callback.
    owner_text=owner.read_text();old='                let result=source.bind(&token);\n                let _=tx.send(result);wake.notify();'
    assert owner_text.count(old)==1
    owner_text=owner_text.replace(old,'''                #[cfg(all(test,feature="diagnostics"))]
                liteplayer_ffmpeg::d1_probe::install(D2_AUTH_HOOK.lock().unwrap().clone());
                let started=std::time::Instant::now();
                let cpu=liteplayer_ffmpeg::d1_probe::cpu();
                let result=source.bind(&token);
                let elapsed=started.elapsed().as_nanos();let cpu=liteplayer_ffmpeg::d1_probe::cpu()-cpu;
                let stats=liteplayer_ffmpeg::d1_probe::stats();
                liteplayer_ffmpeg::d1_probe::event("d2_before_send",stats.bytes);
                #[cfg(all(test,feature="diagnostics"))]
                if let Ok(path)=std::env::var("D2_TRACE") {use std::io::Write;let mut f=std::fs::OpenOptions::new().create(true).append(true).open(std::path::PathBuf::from(path).with_extension("authorization.tsv")).unwrap();writeln!(f,"authorization_result\\toccurrence={:?}\\twall_ns={elapsed}\\tcpu_ns={cpu}\\tbytes={}\\tcancelled={}\\tok={}",source.entry.id,stats.bytes,token.cancelled(),result.is_ok()).unwrap();}
                let _=(elapsed,cpu);
                let _=tx.send(result);wake.notify();''')
    owner.write_text(owner_text)
    with owner.open('a') as f:f.write('\n#[cfg(all(test,feature="diagnostics"))]\npub(crate) static D2_AUTH_HOOK:std::sync::Mutex<Option<Arc<dyn Fn(&str,u64)+Send+Sync>>>=std::sync::Mutex::new(None);\n')
    with (rt/'src/control.rs').open('a') as f:f.write('\n#[cfg(all(test,feature="diagnostics"))]\npub(crate) use application_owner::D2_AUTH_HOOK;\n')
    replace(owner,'    cold_request: Option<ColdRequest>,','    cold_auto:bool,\n    cold_plan:Option<(u64,u64,u64,QueueEntryId)>,\n    cold_request: Option<ColdRequest>,')
    replace(owner,'            cold: Default::default(),cold_request:None,cold_worker:None,next_auth:0,','            cold: Default::default(),cold_request:None,cold_worker:None,next_auth:0,cold_auto:std::env::var("D2_AUTO_PREPARE").as_deref()==Ok("1"),cold_plan:None,')
    replace(owner,'        self.cold_tick(c,&mut hub);','''        self.cold_tick(c,&mut hub);
        if self.cold_auto && self.grant.is_none() && self.queue.pending.is_none() && self.cold_worker.is_none() && self.cold_request.is_none()
            && let (Some(a),Some(next))=(self.queue.accepted.as_ref(),self.queue.next_candidate())
            && self.cold.contains_key(&next.id) && c.snapshot().prepared.active.is_some() {
                let plan=(self.queue.revision,a.generation,a.media_epoch,next.id);
                if self.cold_plan!=Some(plan){self.cold_plan=Some(plan);let _=self.request_cold_successor(c,true,None);}
        }''')
    q=rt/'src/qualification.rs'
    replace(q,'        if p.parent() != Some(self.fixtures.as_path()) {','        if p.parent() != Some(self.fixtures.as_path()) && p.parent()!=Some(self.fixtures.join("media").as_path()) {')
    replace(q,'        let expected = FIXTURES','''        let name=if (p.parent()==Some(self.fixtures.join("media").as_path()) && name.len()==7 && name.as_bytes()[..3].iter().all(|b|b.is_ascii_digit()) && name.ends_with(".m4a")) || matches!(name,"equal-a.m4a"|"equal-b.m4a") {"a-48000.m4a"}else{name};
        let expected = FIXTURES''')
    replace(q,'        let expected = FIXTURES\n            .lines()','        let expected = FIXTURES\n            .lines().chain(include_str!("../../../tests/qualification/fixtures/local-codecs/manifest.tsv").lines())')
    for src,dest in [('native.rs','d2_tests.rs'),('resources.rs','d2_resources.rs'),('scale.rs','d2_scale.rs'),('seek_oracle.rs','d2_seek_oracle.rs'),('codec_oracle.rs','d2_codec_oracle.rs')]:
        import shutil
        shutil.copy2(Path(__file__).resolve().parent/src,rt/'src/qualification'/dest)
    with (rt/'src/qualification.rs').open('a') as f:f.write('\nmod d2_tests;\nmod d2_resources;\nmod d2_scale;\n')
    from observe import install
    install(rt)
    from adapter import install as install_adapter
    install_adapter(rt)
    from typed import install as install_typed
    install_typed(rt)
if __name__=='__main__':main()
