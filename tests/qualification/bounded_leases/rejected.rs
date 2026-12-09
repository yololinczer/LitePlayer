//! Observation on the unmodified dirty runtime (before the integration patch).
use super::application_tests::*;
use super::*;
use crate::{application::*, *};
#[test]
#[ignore = "owned private PipeWire server"]
fn d2_original_rejected() {
    use liteplayer_library::*;
    let run = QualificationRun::load().unwrap();
    let hooks = crate::tests::application_hooks(run.clone());
    let mut library = Library::open(run.out.join("library.db")).unwrap();
    let root = library.add_root(&run.fixtures).unwrap();
    library.scan(root, &Cancellation::default(), true, |_| {}).unwrap();
    let mut reader = library.reader().unwrap();
    let rows = reader.page(Sort::Title, 100, None).unwrap().rows;
    let sources: Vec<_> = rows.iter().take(2).enumerate().map(|(i,row)| {
        let auth = reader.authorize(row.id, reader.revision().unwrap(), &Cancellation::default()).unwrap();
        let (entry, pin) = auth.queue_source(QueueEntryId::new((i as u128+1).to_le_bytes()).unwrap()).unwrap();
        SessionSource::BoundLocal(ResolvedLocalSource::new(entry, pin).unwrap())
    }).collect();
    let first = sources[0].entry().id;
    let mut host = SessionHost::new().unwrap(); let h = host.handle();
    assert_eq!(h.replace_sources(0, sources).unwrap().wait_timeout(Duration::from_secs(12)).outcome, Some(CommandOutcome::Completed));
    assert_eq!(h.submit(SessionCommand::PlayOccurrence{expected_revision:1,occurrence:first}).unwrap().wait_timeout(Duration::from_secs(12)).outcome,Some(CommandOutcome::Completed));
    let result = h.qualification_message(Message::PrepareSuccessor{commit:true}).unwrap().wait_timeout(Duration::from_secs(12));
    let n=host.native_handle();
    let state=n.try_command(RuntimeCommand::Snapshot).unwrap().wait_timeout(Duration::from_secs(12)).unwrap().unwrap();
    fs::write(run.out.join("rejected.txt"),format!("{result:#?}\n{state:#?}\n{:#?}",h.snapshot())).unwrap();
    assert_eq!(result.outcome,Some(CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource))));
    host.shutdown().unwrap(); drop(hooks);
}
