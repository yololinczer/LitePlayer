use super::*;
use liteplayer_ffmpeg::FileByteSource;
use std::{path::{Path,PathBuf},time::{Duration,Instant}};
fn file(name:&str)->PathBuf{Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/qualification/fixtures/local-codecs").join(name)}
fn authority(hash:[u8;32])->liteplayer_engine::prepared::PreparationAuthority{
 use liteplayer_engine::prepared::*;use liteplayer_core::{PlaybackGeneration,MediaTimelineEpoch};let id=SourceIdentity{canonical:[1;16],queue_entry:[2;16],selected:[3;32],representation:hash};PreparedLifecycle::default().begin(PreparationSpec{expected:ActiveAuthority{generation:PlaybackGeneration::FIRST,media_epoch:MediaTimelineEpoch::FIRST,source_revision:1,identity:id},target:id,semantics:PreparationTarget::Successor,alignment:AlignmentConfidence::ExactTimeline,prefill_frames:2048}).unwrap()
}
#[test]fn actual_native_flac_has_separate_proof_and_policy(){
 for name in ["16-48000-stereo.flac","24-44100-mono.flac"]{
  let text=super::digest::file(&file(name)).unwrap();let mut hash=[0;32];for(i,b)in hash.iter_mut().enumerate(){*b=u8::from_str_radix(&text[i*2..i*2+2],16).unwrap();}let a=authority(hash);let mut inspected=inspect(FileByteSource::open(&file(name)).unwrap(),a,2,Instant::now()+Duration::from_secs(15)).unwrap();let c=inspected.certificate();assert!(c.layout().is_none());assert!(c.hard_estimate().is_none());assert!(c.encoded_lead_model().is_none());let p=c.native_flac().unwrap();assert_eq!(p.layout().frames,4);assert_eq!(p.layout().max_block,4608);assert!(matches!(Policy::proposed().charge(c,false),Err(Error::PreparedRuntimeProfileUncertified)));let charge=Policy::qualification_native_flac().charge(c,false).unwrap();eprintln!("D22_FLAC_MODEL {name} {p:#?} {charge:#?}");assert!(charge.predicted<=charge.budget);inspected.verify(a,2,Instant::now()+Duration::from_secs(15)).unwrap();
 }
}
fn extra(name:&str)->PathBuf{Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/qualification/fixtures/native-flac-prepared").join(name)}
fn hash_bytes(b:&[u8])->[u8;32]{let mut h=super::digest::Sha256::default();h.update(b).unwrap();let s=h.finish();std::array::from_fn(|i|u8::from_str_radix(&s[2*i..2*i+2],16).unwrap())}
fn inspect_bytes(b:&[u8],tag:&str)->Result<InspectedSource<FileByteSource>,Error>{let p=std::env::temp_dir().join(format!("d22-{}-{tag}.flac",std::process::id()));std::fs::write(&p,b).unwrap();let s=FileByteSource::open(&p).unwrap();std::fs::remove_file(p).unwrap();inspect(s,authority(hash_bytes(b)),2,Instant::now()+Duration::from_secs(5))}
#[test]fn independent_valid_and_budget_failures(){
 for name in ["independent-stereo.flac","independent-short.flac","independent-variable.flac","independent-quiet.flac","independent-metadata.flac","24-48000-stereo.flac","16-44100-mono.flac"]{let b=std::fs::read(extra(name)).unwrap();let i=inspect_bytes(&b,name).unwrap();let c=i.certificate();eprintln!("D22_VALID {name} {:?} {:?}",c.native_flac(),Policy::qualification_native_flac().charge(c,false));}
 let b=std::fs::read(extra("frame-budget.flac")).unwrap();let c=inspect_bytes(&b,"budget").unwrap().certificate();assert!(Policy::qualification_native_flac().charge(c,false).unwrap().predicted>Policy::qualification_native_flac().budget);
 let b=std::fs::read(extra("frame-limit.flac")).unwrap();assert!(matches!(inspect_bytes(&b,"frames"),Err(Error::PreparedLayoutUnsupported)));
 let mut b=std::fs::read(extra("independent-stereo.flac")).unwrap();b.resize(128*1024+1,0);assert!(matches!(inspect_bytes(&b,"size"),Err(Error::PreparedResourceBudgetExceeded)));
}
#[test]fn malformed_and_adversarial_bytes_fail_closed(){
 let b=std::fs::read(extra("independent-variable.flac")).unwrap();let mut cases:Vec<(String,Vec<u8>)>=Vec::new();
 for n in [0,1,3,4,7,8,20,41,42,43,b.len()-1]{cases.push((format!("truncated-{n}"),b[..n].to_vec()));}
 for (name,at,value) in [("marker",0,1),("metadata-length",7,255),("max-block",10,255),("sample-rate",18,255),("channels-bits",20,255),("total-samples",25,255),("frame-sync",42,1),("frame-number",46,1),("header-crc",49,1),("payload",52,1),("footer",b.len()-1,1),("picture",4,134),("application",4,130),("ogg",0,b'O')]{let mut x=b.clone();x[at]^=value;cases.push((name.into(),x));}
 let mut x=b.clone();x[0]=0;cases.push(("invalid-marker".into(),x));
 let mut x=b.clone();x[4]=0;cases.push(("missing-last-metadata".into(),x));
 for(name,x)in cases{let result=inspect_bytes(&x,&name);eprintln!("D22_REJECT {name}: {:?}",result.as_ref().err());assert!(result.is_err(),"{name}");}
 for step in 1..=64{let at=42+(step*173)%(b.len()-42);let mut x=b.clone();x[at]^=1;assert!(inspect_bytes(&x,&format!("flip-{step}")).is_err());}
}
#[test]fn full_replay_authority_mutation_and_deadline(){
 use liteplayer_ffmpeg::{MediaByteSource,SourceSeek,SourceRead};
 let bytes=std::fs::read(extra("independent-stereo.flac")).unwrap();let p=std::env::temp_dir().join(format!("d22-mutation-{}.flac",std::process::id()));std::fs::write(&p,&bytes).unwrap();let a=authority(hash_bytes(&bytes));let mut inspected=inspect(FileByteSource::open(&p).unwrap(),a,2,Instant::now()+Duration::from_secs(5)).unwrap();
 assert_eq!(inspected.certificate().check_authority(authority([8;32]),2),Err(Error::StalePreparation));assert_eq!(inspected.certificate().check_authority(a,3),Err(Error::StalePreparation));
 let mut changed=bytes.clone();let last=changed.len()-1;changed[last]^=1;std::fs::write(&p,&changed).unwrap();assert_eq!(inspected.verify(a,2,Instant::now()+Duration::from_secs(5)),Err(Error::PreparedMetadataChanged));
 let mut replay=inspected.into_replay();replay.seek(SourceSeek::Start(0)).unwrap();let mut got=vec![0;bytes.len()];assert_eq!(replay.read(&mut got),SourceRead::Data(bytes.len()));assert_eq!(got,bytes);drop(replay);std::fs::remove_file(&p).unwrap();
 let p=extra("independent-stereo.flac");assert!(matches!(inspect(FileByteSource::open(&p).unwrap(),a,2,Instant::now()-Duration::from_millis(1)),Err(Error::PreparedAdmissionCancelled)));
 assert!(matches!(inspect(FileByteSource::open(&p).unwrap(),authority([7;32]),2,Instant::now()+Duration::from_secs(5)),Err(Error::InvalidIdentity)));
}
