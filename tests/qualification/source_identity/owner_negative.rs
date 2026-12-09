// Included only in isolated ApplicationOwner module.
#[cfg(test)]
mod d1_owner_negative {
 use super::*;
 #[test]
 fn d1_missing_bound_binding_is_current_legacy_fallback() {
  use liteplayer_library::{Library,Cancellation,Sort,d1_research::{dispatch,AccessClass,Dispatch}};
  let dir=std::path::PathBuf::from(std::env::var_os("D1_OWNER_FIXTURE_DIR").unwrap());
  let mut l=Library::open(dir.join("owner.db")).unwrap();let root=l.add_root(dir.join("music")).unwrap();l.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut r=l.reader().unwrap();let item=r.page(Sort::Title,100,None).unwrap().rows[0].id;
  let a=r.authorize(item,r.revision().unwrap(),&Cancellation::default()).unwrap();let (entry,pin)=a.queue_source(QueueEntryId::new([151;16]).unwrap()).unwrap();
  let mut owner=ApplicationOwner::new(api::d1_empty_wire());owner.bound_local.insert(entry.id,ResolvedLocalSource::new(entry.clone(),pin).unwrap());
  assert!(matches!(owner.source_for(&entry),Some(SessionSource::BoundLocal(_))));let saved=owner.bound_local.remove(&entry.id).unwrap();
  assert!(matches!(owner.source_for(&entry),Some(SessionSource::Local(_))),"actual existing hazard must stay visible");
  owner.bound_local.insert(entry.id,saved);assert!(matches!(owner.source_for(&entry),Some(SessionSource::BoundLocal(_))));
  assert_eq!(dispatch(AccessClass::BoundLocal,false),Dispatch::NeedsAuthorization);assert_eq!(dispatch(AccessClass::Remote,false),Dispatch::MissingRemoteRequest);assert_eq!(dispatch(AccessClass::LegacyLocal,false),Dispatch::LegacyPath);
  println!("D1 actual source_for: BoundLocal -> missing binding -> Local; research dispatch: NeedsAuthorization; no unsafe native open performed");
 }
}
