//! Differential storage, real authorization, and scoped generation retirement tests.
use super::*;
use std::{fs::{self,File,FileTimes},io::Write,os::unix::fs::symlink,thread,time::Duration};
fn clone_authority(a:&Authority,uuid_delta:bool,root_delta:bool)->Arc<Authority>{let mut library=a.library;if uuid_delta{library[0]^=1}Arc::new(Authority{library,database:a.database.clone(),root_id:a.root_id+i64::from(root_delta),root_path:a.root_path.clone(),root_anchor:a.root_anchor.clone(),root_file:Mutex::new(Weak::new()),live:AtomicBool::new(true)})}
fn trace_cold(c:&ColdLocal)->Value{json!({"item":c.candidate.item.0,"representation":c.candidate.representation.0,"revision":c.candidate.revision.0,"canonical":format!("{:?}",c.candidate.canonical),"selected":format!("{:?}",c.candidate.selected),"digest":format!("{:?}",c.candidate.digest),"stamp":format!("{:?}",c.candidate.stamp),"absolute_hex":raw(&c.candidate.path).iter().map(|b|format!("{b:02x}")).collect::<String>(),"relative_hex":raw(&c.relative).iter().map(|b|format!("{b:02x}")).collect::<String>(),"class":format!("{:?}",c.class),"root_id":c.authority.root_id,"root_anchor":c.authority.root_anchor,"authority_uuid":format!("{:?}",c.authority.library)})}
fn oid(n:u128)->QueueEntryId{QueueEntryId::new((n+1).to_le_bytes()).unwrap()}
fn result<T,E:std::fmt::Debug>(r:std::result::Result<T,E>)->Value{match r{Ok(_)=>json!({"ok":true}),Err(e)=>json!({"ok":false,"error":format!("{e:?}")})}}
pub fn run(db:&Path,out:&Path)->Value {
 fs::create_dir_all(out).unwrap();let out=out.canonicalize().unwrap();let (inputs,_)=load(db,64,0).unwrap();let first=&inputs[0];let mut variants=vec![first.clone()];
 for field in ["item","representation","canonical","selected","digest","revision","inode","size","mtime","ctime","birth_none","birth_zero","birth_max","authority","uuid","root"] {
  let mut c=first.clone();match field{"item"=>c.candidate.item.0+=1,"representation"=>c.candidate.representation.0+=1,"canonical"=>c.candidate.canonical[0]^=1,"selected"=>c.candidate.selected[0]^=1,"digest"=>c.candidate.digest[0]^=1,"revision"=>c.candidate.revision.0+=1,"inode"=>c.candidate.stamp.ino+=1,"size"=>c.candidate.stamp.size+=1,"mtime"=>c.candidate.stamp.mtime=i64::MIN,"ctime"=>c.candidate.stamp.ctime_ns=i64::MAX,"birth_none"=>c.candidate.stamp.birth_ns=None,"birth_zero"=>c.candidate.stamp.birth_ns=Some(0),"birth_max"=>c.candidate.stamp.birth_ns=Some(u128::MAX),"authority"=>c.authority=clone_authority(&c.authority,false,false),"uuid"=>c.authority=clone_authority(&c.authority,true,false),_=>c.authority=clone_authority(&c.authority,false,true)}variants.push(c);
 }
 // Preserve exact raw spellings, including normalized-component equivalents.
 for rel in [b"000//000000.flac".as_slice(),b"back\\slash-\xff.flac",b"Unicode-\xe2\x88\x95.flac"]{let mut c=first.clone();c.relative=path(rel.to_vec());c.candidate.path=c.authority.root_path.join(&c.relative);variants.push(c);}
 let mut rows=Vec::new();
 for mode in [Mode::Baseline,Mode::Interned,Mode::Arena]{
  let (batch,_)=build(inputs.clone(),inputs.len(),mode,Policy::R1,0,false).unwrap();for (i,c) in inputs.iter().enumerate(){assert!(equivalent(c,&batch.snapshot.reconstruct(batch.key_at(i).unwrap()).unwrap()));}
  let (fuzz,_)=build(variants.clone(),variants.len(),mode,Policy::R1,0,mode!=Mode::Baseline).unwrap();for (i,c) in variants.iter().enumerate(){assert!(equivalent(c,&fuzz.snapshot.reconstruct(fuzz.key_at(i).unwrap()).unwrap()),"lossless field {i}");}assert_eq!(fuzz.snapshot.len(),variants.len());
  let (duplicates,_)=build(vec![first.clone();100],100,mode,Policy::R1,0,false).unwrap();assert_eq!(duplicates.snapshot.len(),if mode==Mode::Baseline{100}else{1});assert_ne!(duplicates.entries[0].id,duplicates.entries[1].id);
  let (foreign,_)=build(vec![first.clone()],1,mode,Policy::R2,0,false).unwrap();assert!(matches!(foreign.snapshot.lookup_byte(batch.key_at(0).unwrap()),Err(IndexError::WrongTable)));assert!(matches!(batch.snapshot.lookup_byte(SourceKey{owner:batch.snapshot.id,index:u32::MAX}),Err(IndexError::InvalidKey)));
  for kind in [AccessClass::LegacyLocal,AccessClass::Remote]{let mut c=first.clone();c.class=kind;assert!(matches!(build(vec![c],1,mode,Policy::R1,0,false),Err(IndexError::UnsupportedClass)));}
  if mode!=Mode::Baseline{for bytes in [b"".as_slice(),b"../evil",b"/tmp/evil",b"sub/../evil"]{let mut c=first.clone();c.relative=path(bytes.to_vec());c.candidate.path=c.authority.root_path.join(&c.relative);assert!(matches!(build(vec![c],1,mode,Policy::R1,0,false),Err(IndexError::InvalidRelative)));}}
  let oldkey=batch.key_at(0).unwrap();let old=batch.snapshot.clone();old.retire();assert!(equivalent(first,&old.reconstruct(oldkey).unwrap()));let mut reader=LibraryReader::open(db).unwrap();assert!(matches!(old.bind(oldkey,&mut reader,oid(1),&Cancellation::default()),Err(IndexError::Retired)));assert!(matches!(foreign.snapshot.lookup_byte(oldkey),Err(IndexError::WrongTable)));
  rows.push(json!({"mode":format!("{mode:?}"),"field_variants":variants.len(),"collision_mode":mode!=Mode::Baseline,"full_identity_roundtrips":inputs.len(),"duplicate_occurrences":100,"duplicate_sources":duplicates.snapshot.len(),"key_size":std::mem::size_of::<SourceKey>(),"stale_wrong_invalid_key":"REJECTED","non_bound_classes":"REJECTED_WITHOUT_FALLBACK","retired_read":"original identity retained while Arc lives","retired_bind":"REJECTED"}));
 }
 assert!(slot_id(u32::MAX as usize).is_err());assert!(span_end(u32::MAX,1).is_err());assert!(next_id(&AtomicU64::new(u64::MAX)).is_err());
 fs::write(out.join("roundtrip-contracts.json"),serde_json::to_vec_pretty(&rows).unwrap()).unwrap();json!({"status":"PASS","checks":rows,"layout":layout()})
}
fn setup(out:&Path,fixture:&Path)->(Library,ItemId,PathBuf){fs::create_dir_all(out.join("root/sub")).unwrap();fs::create_dir_all(out.join("replacement/sub")).unwrap();let media=out.join("root/sub/a.flac");fs::copy(fixture,&media).unwrap();fs::hard_link(&media,out.join("replacement/sub/a.flac")).unwrap();let mut l=Library::open(out.join("library.db")).unwrap();let root=l.add_root(out.join("root")).unwrap();l.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let item=l.reader().unwrap().page(Sort::Title,100,None).unwrap().rows[0].id;(l,item,media)}
fn owned_fds(out:&Path)->usize{fs::read_dir("/proc/self/fd").unwrap().flatten().filter_map(|f|fs::read_link(f.path()).ok()).filter(|p|p.starts_with(out)&&!p.file_name().unwrap().to_string_lossy().starts_with("library.")).count()}
pub fn mutations(fixture:&Path,out:&Path)->Value {
 fs::create_dir_all(out).unwrap();let out=out.canonicalize().unwrap();let mut rows=Vec::new();
 for mode in ["unchanged","bytes","size","same_bytes_write","mtime","new_inode_same_bytes","atomic_replace","final_symlink","intermediate_symlink","root_rename","root_symlink","root_replace","metadata_revision","rescan_unchanged","rescan_representation","unavailable_root","revoked_authority","cancel_during_hash","root_swap_after_path_check"]{
  let dir=out.join(mode);let (mut l,item,media)=setup(&dir,fixture);let mut reader=l.reader().unwrap();let rev=l.revision().unwrap();let cold=reader.d1_select(item,rev,None).unwrap();let frozen=trace_cold(&cold);let mut sets=Vec::new();for policy in [Policy::R1,Policy::R2]{for storage in [Mode::Interned,Mode::Arena]{let (b,_)=build(vec![cold.clone()],1,storage,policy,0,false).unwrap();sets.push((policy,storage,b));}}
  match mode {
   "bytes"=>{let mut b=fs::read(&media).unwrap();*b.last_mut().unwrap()^=1;fs::write(&media,b).unwrap();},
   "size"=>{fs::OpenOptions::new().append(true).open(&media).unwrap().write_all(b"changed").unwrap();},
   "same_bytes_write"=>{let b=fs::read(&media).unwrap();fs::write(&media,b).unwrap();},
   "mtime"=>File::open(&media).unwrap().set_times(FileTimes::new().set_modified(std::time::UNIX_EPOCH+Duration::from_secs(1))).unwrap(),
   "new_inode_same_bytes"|"atomic_replace"=>{let mut b=fs::read(&media).unwrap();if mode=="atomic_replace"{*b.last_mut().unwrap()^=1;}fs::write(dir.join("new"),b).unwrap();fs::rename(dir.join("new"),&media).unwrap();},
   "final_symlink"=>{fs::rename(&media,dir.join("original.flac")).unwrap();symlink(dir.join("original.flac"),&media).unwrap();},
   "intermediate_symlink"=>{fs::rename(dir.join("root/sub"),dir.join("original-sub")).unwrap();symlink(dir.join("original-sub"),dir.join("root/sub")).unwrap();},
   "root_rename"=>fs::rename(dir.join("root"),dir.join("original-root")).unwrap(),
   "root_symlink"=>{fs::rename(dir.join("root"),dir.join("original-root")).unwrap();symlink(dir.join("original-root"),dir.join("root")).unwrap();},
   "root_replace"=>{fs::rename(dir.join("root"),dir.join("original-root")).unwrap();fs::rename(dir.join("replacement"),dir.join("root")).unwrap();},
   "metadata_revision"=>{l.set_override(item,OverrideField::Title,Some("metadata revision")).unwrap();},
   "rescan_unchanged"=>{l.scan(RootId(cold.authority.root_id),&Cancellation::default(),true,|_|{}).unwrap();},
   "rescan_representation"=>{let mut b=fs::read(&media).unwrap();let at=b.windows(12).position(|x|x==b"Source000000").unwrap();b[at+11]=b'1';fs::write(&media,b).unwrap();l.scan(RootId(cold.authority.root_id),&Cancellation::default(),true,|_|{}).unwrap();},
   "unavailable_root"=>{rusqlite::Connection::open(l.path()).unwrap().execute("UPDATE nl_roots SET status=1",[]).unwrap();},
   "revoked_authority"=>cold.authority.revoke(),_=>{}
  }
  let mut observations=Vec::new();let mut baselines=HashMap::new();
  for policy in [Policy::R1,Policy::R2]{
   for storage in [Mode::Baseline,Mode::Interned,Mode::Arena]{
    let token=Cancellation::default();let t=token.clone();let d=dir.clone();probe::install(Some(Arc::new(move|point,n|{if mode=="cancel_during_hash"&&point=="hash_read"&&n>0{t.cancel();}if mode=="root_swap_after_path_check"&&point=="after_root_anchor"{fs::rename(d.join("root"),d.join("original-root")).unwrap();fs::rename(d.join("replacement"),d.join("root")).unwrap();}})));
    let before=owned_fds(&dir);let res=if storage==Mode::Baseline{cold.bind(&mut reader,policy.renewal(),oid(2),&token).map_err(IndexError::Bind)}else{let batch=&sets.iter().find(|(p,m,_)|*p==policy&&*m==storage).unwrap().2;batch.snapshot.bind(batch.key_at(0).unwrap(),&mut reader,oid(2),&token)};let stats=probe::stats();let observed=result(res);probe::install(None);assert_eq!(owned_fds(&dir),before);
    if mode=="root_swap_after_path_check" {assert!(!observed["ok"].as_bool().unwrap());assert_eq!(stats.bytes,0);fs::rename(dir.join("root"),dir.join("replacement")).unwrap();fs::rename(dir.join("original-root"),dir.join("root")).unwrap();}
    if storage==Mode::Baseline{baselines.insert(policy,observed.clone());}else{assert_eq!(baselines[&policy],observed,"{mode} {policy:?} {storage:?}");let batch=&sets.iter().find(|(p,m,_)|*p==policy&&*m==storage).unwrap().2;assert_eq!(trace_cold(&batch.snapshot.reconstruct(batch.key_at(0).unwrap()).unwrap()),frozen);}
    observations.push(json!({"policy":format!("{policy:?}"),"storage":format!("{storage:?}"),"result":observed,"hash_bytes":stats.bytes,"hash_cpu_ns":stats.hash_cpu_ns,"fd_after":owned_fds(&dir)}));
   }
  }
  if mode=="unchanged"{assert!(observations.iter().all(|v|v["result"]["ok"]==true));}
  rows.push(json!({"mutation":mode,"frozen":frozen,"observations":observations}));
 }
 // Distinct real DB UUIDs, exact same registered root and encoded file.
 let same=out.join("different_uuid");let (a,item,_)=setup(&same,fixture);let mut b=Library::open(same.join("other.db")).unwrap();let root=b.add_root(same.join("root")).unwrap();b.scan(root,&Cancellation::default(),true,|_|{}).unwrap();let mut ar=a.reader().unwrap();let mut br=b.reader().unwrap();let bi=br.page(Sort::Title,100,None).unwrap().rows[0].id;let ca=ar.d1_select(item,a.revision().unwrap(),None).unwrap();let cb=br.d1_select(bi,b.revision().unwrap(),None).unwrap();assert_eq!(ca.candidate.digest,cb.candidate.digest);assert_ne!(ca.candidate.canonical,cb.candidate.canonical);for mode in [Mode::Interned,Mode::Arena]{let (batch,_)=build(vec![ca.clone(),cb.clone()],2,mode,Policy::R1,0,false).unwrap();assert_eq!(batch.snapshot.len(),2);assert!(!equivalent(&batch.snapshot.reconstruct(batch.key_at(0).unwrap()).unwrap(),&batch.snapshot.reconstruct(batch.key_at(1).unwrap()).unwrap()));}
 fs::write(out.join("mutation-traces.json"),serde_json::to_vec_pretty(&rows).unwrap()).unwrap();json!({"status":"PASS","mutation_cases":rows.len(),"real_uuid_and_equal_bytes":"distinct canonical/selected sources not merged","traces":rows})
}
pub fn rebuild(db:&Path,mode:Mode,memory:fn()->Value){
 let before=memory();let (input,_)=load(db,100000,0).unwrap();let references=input;let fixed=memory();let mut previous:Option<Arc<Snapshot>>=None;
 for cycle in 0..8{let mut ids:Vec<_>=(0..references.len()).collect();let rotate=(cycle*20000)%ids.len();ids.rotate_left(rotate);let mut builder=Builder::new(mode,Policy::R1,ids.len(),false);for i in ids.iter().skip(20000){builder.push(references[*i].clone()).unwrap();}for i in ids.iter().take(20000){builder.push(references[*i].clone()).unwrap();}let (batch,_)=builder.finish(100000,0x12345+cycle as u64).unwrap();let live=memory();if let Some(old)=previous.take(){let key=old.key(0).unwrap();assert!(matches!(batch.snapshot.lookup_byte(key),Err(IndexError::WrongTable)));old.retire();let weak=Arc::downgrade(&old);drop(old);assert!(weak.upgrade().is_none());}println!("{}",json!({"kind":"rebuild","mode":format!("{mode:?}"),"cycle":cycle,"fixed_input":fixed,"two_generations":live,"after_release":memory(),"table":batch.snapshot.metrics(),"remove_then_add":20000,"records":100000}));previous=Some(batch.snapshot);}
 drop(previous);drop(references);println!("{}",json!({"kind":"rebuild_drop","mode":format!("{mode:?}"),"before":before,"after":memory(),"reachable_snapshot_generations":0}));
}

pub fn asynchronous(fixture:&Path,out:&Path)->Value {
 fs::create_dir_all(out).unwrap();let out=out.canonicalize().unwrap();let mut traces=Vec::new();
 for storage in [Mode::Interned,Mode::Arena]{for event in ["retire_only","catalog_and_file_changed","cancel_hash"]{
  let dir=out.join(format!("{storage:?}-{event}"));let (mut library,item,media)=setup(&dir,fixture);let mut r=library.reader().unwrap();let cold=r.d1_select(item,library.revision().unwrap(),None).unwrap();let original=trace_cold(&cold);let (batch,_)=build(vec![cold.clone()],1,storage,Policy::R1,0,false).unwrap();let old_key=batch.key_at(0).unwrap();let old_weak=Arc::downgrade(&batch.snapshot);let owned=batch.snapshot.clone();let path=library.path().to_owned();let token=Cancellation::default();let worker_token=token.clone();let (ready_tx,ready_rx)=std::sync::mpsc::sync_channel(1);let (resume_tx,resume_rx)=std::sync::mpsc::sync_channel(1);let resumed=Arc::new(Mutex::new(resume_rx));
  let worker=thread::spawn(move||{let mut reader=LibraryReader::open(&path).unwrap();let once=Arc::new(AtomicBool::new(false));let done=once.clone();probe::install(Some(Arc::new(move|point,n|{let target=if event=="cancel_hash" {point=="hash_read"&&n>0}else{point=="before_publish"};if target&&!done.swap(true,Ordering::SeqCst){ready_tx.send(()).unwrap();resumed.lock().unwrap().recv_timeout(Duration::from_secs(10)).unwrap();}})));let outcome=owned.bind(old_key,&mut reader,oid(99),&worker_token);probe::install(None);assert_eq!(trace_cold(&owned.reconstruct(old_key).unwrap()),original);result(outcome)});
  ready_rx.recv_timeout(Duration::from_secs(10)).unwrap();assert!(old_weak.upgrade().is_some());batch.snapshot.retire();let (new,_)=build(vec![cold],1,storage,Policy::R1,0,false).unwrap();assert!(matches!(new.snapshot.lookup_byte(old_key),Err(IndexError::WrongTable)));
  match event{"catalog_and_file_changed"=>{let data=fs::read(&media).unwrap();fs::write(dir.join("new.flac"),data).unwrap();fs::rename(dir.join("new.flac"),&media).unwrap();library.set_override(item,OverrideField::Title,Some("after selection")).unwrap();},"cancel_hash"=>token.cancel(),_=>{}}
  drop(batch);assert!(old_weak.upgrade().is_some(),"outstanding reader must retain original snapshot");resume_tx.send(()).unwrap();let outcome=worker.join().unwrap();assert_eq!(outcome["ok"],false);if event=="retire_only"{assert_eq!(outcome["error"],"Retired");}assert!(old_weak.upgrade().is_none());assert_eq!(owned_fds(&dir),0);
  traces.push(json!({"storage":format!("{storage:?}"),"event":event,"outcome":outcome,"wrong_generation_rejected":true,"snapshot_retained_while_reading":true,"released_after_worker":true,"source_fd_after":0,"scope":"real Library authorization in worker and isolated snapshot acceptance guard; not native owner/Grant qualification"}));
 }}fs::write(out.join("async-traces.json"),serde_json::to_vec_pretty(&traces).unwrap()).unwrap();json!({"status":"PASS","traces":traces})
}
