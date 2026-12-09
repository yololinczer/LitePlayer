"""Isolated library admission carries frozen selection, not a permanent pin."""
from prepare import replace
import shutil
from pathlib import Path

def install(rt):
    app=rt.parent/'liteplayer-app';p=app/'src/adapter.rs'
    replace(p,'    AuthorizedLibrarySource, Cancellation,','    d1_research::{ColdLocal, index::{self,Mode,Policy}}, Cancellation,')
    replace(p,'    source: Result<AuthorizedLibrarySource, String>,','    source: Result<ColdLocal, String>,')
    replace(p,'                .authorize(request.item.id, request.revision, &request.cancel)','                .d1_select(request.item.id, request.revision, None)\n                .and_then(|cold|if request.cancel.cancelled(){Err(liteplayer_library::d1_research::ColdError::Cancelled)}else{Ok(cold)})')
    old='''                                        let (entry, file) =
                                            auth.queue_source(id).map_err(|e| format!("{e:?}"))?;
                                        let source = SessionSource::BoundLocal(
                                            ResolvedLocalSource::new(entry, file)
                                                .map_err(|e| format!("{e:?}"))?,
                                        );'''
    new='''                                        let (batch,_) = index::build(vec![auth],1,Mode::Arena,Policy::R1,0,false).map_err(|e|format!("{e:?}"))?;
                                        let source=SessionSource::ColdBoundLocal(ColdSource::new(batch.snapshot().clone(),batch.key_at(0).map_err(|e|format!("{e:?}"))?,id).map_err(|e|format!("{e:?}"))?);'''
    replace(p,old,new)
    replace(p,'                            retain_queue_maps(&s, &mut rows, &mut sources);','                            retain_queue_maps(&s, &mut rows, &mut sources);\n                            d2_detach_undo_sources(&s,&mut sources);')
    with p.open('a') as f:f.write('''
// Producer cache must not retain an entire old SourceTable through Undo hints.
pub(crate) fn d2_detach_undo_sources(snapshot:&SessionSnapshot,sources:&mut BTreeMap<QueueEntryId,SessionSource>) {
    let live:HashSet<_>=snapshot.order.iter().copied().collect();
    for id in snapshot.undo_retained.iter().filter(|id|!live.contains(id)) {
        if let Some(SessionSource::ColdBoundLocal(source))=sources.get_mut(id) {
            *source=source.extracted().expect("validated immutable source key");
        }
    }
}
''')
    shutil.copy2(Path(__file__).resolve().parent/'adapter_test.rs',app/'src/d2_tests.rs')
    with (app/'src/lib.rs').open('a') as f:f.write('\n#[cfg(test)]\nmod d2_tests;\n')
