//! Closed native-FLAC proof. This parses syntax/CRC, never reconstructs PCM.
//! Only the retained source/metadata owner can issue a prepared certificate.
use super::replay::{MetadataReplay,Range,checkpoint,read_exact};
use super::{Error,REPLAY_LIMIT,SCRATCH_LIMIT};
use liteplayer_ffmpeg::{MediaByteSource,SourceSeek,LOCAL_BYTE_CAPACITY};
use std::time::Instant;
pub const MODEL_REVISION:u64=1;
/// Structural validation is implemented, but all native allocation/lifetime
/// multiplicities are not yet certified. Never issue this proposal outside the
/// isolated diagnostics test executable; an AAC production profile cannot opt in.
pub const RESOURCE_MODEL_QUALIFIED:bool=false;
pub const METADATA_LIMIT:usize=32*1024;
pub const REPLAY_BYTES:usize=LOCAL_BYTE_CAPACITY;
pub const FRAME_LIMIT:usize=1024;
pub const MAX_BLOCK:u32=8192;
pub const MAX_COMMENTS:usize=32;
pub const MAX_SEEKPOINTS:usize=128;
pub const PREPARED_STACK:usize=2*1024*1024;
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct FlacLayout{
 pub encoded_bytes:u64,pub metadata_bytes:u64,pub min_block:u32,pub max_block:u32,
 pub min_frame:u32,pub max_frame:u32,pub rate:u32,pub channels:u32,pub bits:u32,
 pub total_samples:u64,pub frames:u64,pub raw_syncs:u64,pub comments:u64,pub seekpoints:u64,
 pub variable_blocks:bool,
}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct FlacEstimate{
 pub fixed_native:u64,pub parser_peak:u64,pub packet_peak:u64,pub index_peak:u64,
 pub metadata_peak:u64,pub decoder_peak:u64,pub converter_peak:u64,pub pcm_peak:u64,
 pub inspector_peak:u64,pub replay_retained:u64,pub worker_stack:u64,pub native_peak:u64,
}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct FlacProof{pub(super) layout:FlacLayout,pub(super) hard:FlacEstimate}
impl FlacProof{pub fn layout(self)->FlacLayout{self.layout}pub fn hard_estimate(self)->FlacEstimate{self.hard}}
fn bad<T>()->Result<T,Error>{Err(Error::PreparedLayoutUnsupported)}
fn budget<T>()->Result<T,Error>{Err(Error::PreparedResourceBudgetExceeded)}
fn add(a:u64,b:u64)->Result<u64,Error>{a.checked_add(b).ok_or(Error::PreparedResourceBudgetExceeded)}
fn mul(a:u64,b:u64)->Result<u64,Error>{a.checked_mul(b).ok_or(Error::PreparedResourceBudgetExceeded)}
fn alloc(n:u64)->Result<u64,Error>{if n==0{Ok(0)}else{Ok(add(n,4239)?/4096*4096)}}
fn fast(n:u64)->Result<u64,Error>{add(add(n,n/16)?,32)}
/// Pinned source/ABI and bounded scalar proof are separate from issued policy.
pub(crate) fn environment()->Result<(),Error>{
 let h=liteplayer_ffmpeg::header_versions();let v=liteplayer_ffmpeg::linked_versions();
 if h!=v || (v.avcodec.major,v.avcodec.minor,v.avcodec.micro)!=(62,28,103)
 || (v.avformat.major,v.avformat.minor,v.avformat.micro)!=(62,12,103)
 || (v.swresample.major,v.swresample.minor,v.swresample.micro)!=(6,3,103){return Err(Error::PreparedRuntimeProfileUncertified)}Ok(())
}
/// Proposed inventory for experimental measurements, not an issued hard bound.
/// ABI slot sizes are checked; simultaneous-object multiplicities remain open.
/// Round each object independently; payloads/old+new realloc overlap are separate.
pub(crate) fn estimate(l:FlacLayout)->Result<FlacEstimate,Error>{
 environment()?;
 if l.encoded_bytes>LOCAL_BYTE_CAPACITY as u64 || l.metadata_bytes>METADATA_LIMIT as u64
 || l.frames==0||l.frames>FRAME_LIMIT as u64||l.max_block>MAX_BLOCK||l.channels>2||l.channels==0
 || !matches!(l.bits,16|24)||!matches!(l.rate,44100|48000){return bad()}
 // Proposed <=4096-byte object slots (ABI checked; counts not certified): input 9, two decoder/probe groups 26,
 // public packet/frame views 3, options 6, metadata dictionaries 2,
 // frame-pool buffer/ref/entry controls 32 (including old pool overlap). No opaque codec allowance here.
 let fixed_native=mul(9+26+3+6+2+32,alloc(4096)?)?;
 // FIFO starts at (FLAC_MIN_HEADERS+3)*8192, grows by max(used,write).
 // Whole-source cap bounds growth and both old+new allocations. Two wrap buffers
 // (scoring and output) plus retained marker nodes cover the complete parser.
 let fifo=add(13*8192,l.encoded_bytes+16)?;
 let parser_peak=add(mul(3,alloc(fifo)?)?,add(mul(4,alloc(fast(l.encoded_bytes+80)?)?)?,mul(l.raw_syncs+1,alloc(128)?)?)?)?;
 // Parsed frames and raw demux fragments, packet list + AVBuffer + reference.
 // No packet can own more than all encoded bytes; rounding adds one page per
 // payload. Native format queue and decoder refs/reallocation overlap included.
 let packets=add(l.frames,(l.encoded_bytes+1023)/1024+4)?;
 let packet_peak=add(mul(mul(packets,3)?,alloc(128)?)?,add(mul(2,alloc(add(l.encoded_bytes,mul(packets,4239)?)?)?)?,mul(4,alloc(l.max_frame as u64+64)?)?)?)?;
 let index_peak=mul(2,alloc(fast(mul(l.frames+l.seekpoints+1,24)?)?)?)?;
 let metadata_peak=add(mul(2,alloc(l.metadata_bytes+64)?)?,mul(l.comments+1,3*alloc(512)?)?)?;
 let frame=add(mul(((l.max_block as u64+31)/32)*32,mul(l.channels as u64,4)?)?,64)?;
 let decoded=alloc(fast(mul(l.max_block as u64,mul(l.channels as u64,4)?)?)?)?;
 // Two possible probe/runtime decoder groups; four outstanding frame buffers per
 // group (buffered/current/view/probe), packed <=32-bit samples; 33bps excluded.
 let decoder_peak=add(mul(2,decoded)?,mul(8,alloc(frame)?)?)?;
 // Same <=2-channel <=2048-sample conversion views; integer input is <=32 bits.
 // Preserve the independently reviewed maximum SWR6 envelope and PCM ring/block.
 let converter_peak=495_616;let pcm_peak=184_320;
 let native_peak=[fixed_native,parser_peak,packet_peak,index_peak,metadata_peak,decoder_peak,converter_peak,pcm_peak].into_iter().try_fold(0,add)?;
 let inspector_peak=add(alloc(REPLAY_BYTES as u64)?,add(alloc((FRAME_LIMIT*size_of::<Frame>()) as u64)?,SCRATCH_LIMIT as u64+4096)?)?;
 Ok(FlacEstimate{fixed_native,parser_peak,packet_peak,index_peak,metadata_peak,decoder_peak,converter_peak,pcm_peak,inspector_peak,replay_retained:alloc(REPLAY_BYTES as u64)?,worker_stack:PREPARED_STACK as u64,native_peak})
}
fn crc8(mut c:u8,b:u8)->u8{c^=b;for _ in 0..8{c=if c&128!=0{(c<<1)^7}else{c<<1};}c}
fn crc16(mut c:u16,b:u8)->u16{c^=(b as u16)<<8;for _ in 0..8{c=if c&0x8000!=0{(c<<1)^0x8005}else{c<<1};}c}
struct Header{variable:bool,block:u32,rate:u32,bits:u32,assignment:u8,number:u64}
fn header(mut next:impl FnMut()->Result<u8,Error>,canonical:bool)->Result<Header,Error>{
 let mut n=0;let mut crc=0u8;let mut get=||{if n==16{return bad()}let b=next()?;n+=1;crc=crc8(crc,b);Ok(b)};
 let a=get()?;let b=get()?;let c=get()?;let d=get()?;
 if a!=255||b&254!=248||d&1!=0||d>>4>10||((d>>1)&7)==3{return bad()}
 let first=get()?;let count=first.leading_ones() as usize;
 let mut number=if count==0{first as u64}else{if !(2..=6).contains(&count){return bad()}(first&((1<<(7-count))-1)) as u64};
 if count>0{for _ in 1..count{let b=get()?;if b&0xc0!=0x80{return bad()}number=(number<<6)|(b&63) as u64;}if canonical&&number<(1u64<<[0,0,7,11,16,21,26][count]){return bad()}}
 let bs=c>>4;let block=match bs{0=>return bad(),1=>192,2..=5=>576u32<<(bs-2),6=>get()? as u32+1,7=>u16::from_be_bytes([get()?,get()?]) as u32+1,8..=15=>256u32<<(bs-8),_=>unreachable!()};
 let sc=c&15;let rate=match sc{0..=11=>[0,88200,176400,192000,8000,16000,22050,24000,32000,44100,48000,96000][sc as usize],12=>get()? as u32*1000,13=>u16::from_be_bytes([get()?,get()?]) as u32,14=>u16::from_be_bytes([get()?,get()?]) as u32*10,_=>return bad()};
 let bits=[0,8,12,0,16,20,24,32][((d>>1)&7) as usize];get()?;drop(get);if crc!=0{return bad()}
 Ok(Header{variable:b&1!=0,block,rate,bits,assignment:d>>4,number})
}
struct Bits<'a,S>{s:&'a mut S,deadline:Instant,buf:[u8;SCRATCH_LIMIT],at:usize,used:usize,pos:u64,end:u64,left:u8,current:u8,crc:u16}
impl<'a,S:MediaByteSource> Bits<'a,S>{
 fn new(s:&'a mut S,deadline:Instant,start:u64,end:u64)->Result<Self,Error>{s.seek(SourceSeek::Start(start)).map_err(|_|Error::PreparedInspectionFailed)?;Ok(Self{s,deadline,buf:[0;SCRATCH_LIMIT],at:0,used:0,pos:start,end,left:0,current:0,crc:0})}
 fn byte(&mut self)->Result<u8,Error>{if self.left!=0{return bad()}if self.pos==self.end{return bad()}if self.at==self.used{checkpoint(self.s,self.deadline)?;let n=(self.end-self.pos).min(SCRATCH_LIMIT as u64) as usize;read_exact(self.s,&mut self.buf[..n],self.deadline)?;self.at=0;self.used=n;}let b=self.buf[self.at];self.at+=1;self.pos+=1;self.crc=crc16(self.crc,b);Ok(b)}
 fn bits(&mut self,n:u32)->Result<u64,Error>{if n>64{return bad()}let mut out=0;for _ in 0..n{if self.left==0{self.current=self.byte()?;self.left=8;}self.left-=1;out=(out<<1)|((self.current>>self.left)&1) as u64;}Ok(out)}
 fn skip(&mut self,mut n:u64)->Result<(),Error>{while n>0{let take=n.min(64) as u32;self.bits(take)?;n-=take as u64;}Ok(())}
 fn unary(&mut self)->Result<u32,Error>{let mut n=0u32;while self.bits(1)?==0{n=n.checked_add(1).ok_or(Error::PreparedLayoutUnsupported)?;if n.is_multiple_of(4096){checkpoint(self.s,self.deadline)?;}}Ok(n)}
 fn residual(&mut self,block:u32,order:u32)->Result<(),Error>{let kind=self.bits(2)?;if kind>1{return bad()}let rice=if kind==0{4}else{5};let po=self.bits(4)? as u32;let parts=1u32<<po;if block%parts!=0||block/parts<=order{return bad()}for p in 0..parts{let count=block/parts-if p==0{order}else{0};let k=self.bits(rice)? as u32;if k==(1<<rice)-1{let bits=self.bits(5)?;self.skip(count as u64*bits)?;}else{for _ in 0..count{let q=self.unary()?;if q>(u32::MAX>>k){return bad()}self.bits(k)?;}}}Ok(())}
 fn subframe(&mut self,block:u32,mut bits:u32)->Result<(),Error>{if self.bits(1)?!=0{return bad()}let kind=self.bits(6)?;if self.bits(1)?!=0{let wasted=self.unary()?.checked_add(1).ok_or(Error::PreparedLayoutUnsupported)?;if wasted>=bits{return bad()}bits-=wasted;}match kind{0=>{self.bits(bits)?;},1=>self.skip(block as u64*bits as u64)?,8..=12=>{let order=kind as u32-8;if order>block{return bad()}self.skip(order as u64*bits as u64)?;self.residual(block,order)?;},32..=63=>{let order=kind as u32-31;if order>block{return bad()}self.skip(order as u64*bits as u64)?;let precision=self.bits(4)? as u32;if precision==15{return bad()}let shift=self.bits(5)?;if shift&16!=0{return bad()}self.skip(order as u64*(precision+1) as u64)?;self.residual(block,order)?;},_=>return bad()}Ok(())}
}
#[derive(Clone,Copy,Debug)]struct Frame{offset:u64,sample:u64,bytes:u32,block:u32}
fn le32(b:&[u8],at:&mut usize)->Result<usize,Error>{let end=at.checked_add(4).ok_or(Error::PreparedLayoutUnsupported)?;let v=b.get(*at..end).ok_or(Error::PreparedLayoutUnsupported)?;*at=end;Ok(u32::from_le_bytes(v.try_into().map_err(|_|Error::PreparedLayoutUnsupported)?) as usize)}
fn comments(b:&[u8])->Result<u64,Error>{let mut at=0;let vendor=le32(b,&mut at)?;if vendor>256{return bad()}at=at.checked_add(vendor).filter(|v|*v<=b.len()).ok_or(Error::PreparedLayoutUnsupported)?;let count=le32(b,&mut at)?;if count>MAX_COMMENTS{return bad()}for _ in 0..count{let len=le32(b,&mut at)?;if len>512{return bad()}let end=at.checked_add(len).ok_or(Error::PreparedLayoutUnsupported)?;let line=std::str::from_utf8(b.get(at..end).ok_or(Error::PreparedLayoutUnsupported)?).map_err(|_|Error::PreparedLayoutUnsupported)?;let (key,value)=line.split_once('=').ok_or(Error::PreparedLayoutUnsupported)?;if value.len()>256||!["title","artist","album","date","genre","tracknumber","discnumber","comment","encoder"].iter().any(|k|key.eq_ignore_ascii_case(k)){return bad()}at=end;}if at!=b.len(){return bad()}Ok(count as u64)}
pub(super) fn inspect<S:MediaByteSource>(mut source:S,deadline:Instant,representation:[u8;32])->Result<(MetadataReplay<S>,FlacProof,u64,usize),Error>{
 if !RESOURCE_MODEL_QUALIFIED && !cfg!(all(test,feature="diagnostics")){return Err(Error::PreparedRuntimeProfileUncertified)}
 environment()?;checkpoint(&source,deadline)?;
 if !source.capabilities().seekable{return Err(Error::PreparedMetadataIdentityUnavailable)}
 let length=source.length().map_err(|_|Error::PreparedMetadataIdentityUnavailable)?.ok_or(Error::PreparedMetadataIdentityUnavailable)?;
 if length>LOCAL_BYTE_CAPACITY as u64{return budget()}if length<42{return bad()}
 source.seek(SourceSeek::Start(0)).map_err(|_|Error::PreparedInspectionFailed)?;
 let mut image=vec![0;REPLAY_BYTES].into_boxed_slice();read_exact(&mut source,&mut image[..4],deadline)?;if &image[..4]!=b"fLaC"{return bad()}
 let mut used=4;let mut blocks=0;let mut layout=None;let mut comment_count=0;let mut saw_comments=false;let mut seekpoints=Vec::with_capacity(MAX_SEEKPOINTS);let mut saw_seektable=false;
 loop{
  checkpoint(&source,deadline)?;if blocks==16||used+4>METADATA_LIMIT{return bad()}read_exact(&mut source,&mut image[used..used+4],deadline)?;let flag=image[used];let kind=flag&127;let n=u32::from_be_bytes([0,image[used+1],image[used+2],image[used+3]]) as usize;
  let start=used+4;let end=start.checked_add(n).filter(|v|*v<=METADATA_LIMIT&&(*v as u64)<length).ok_or(Error::PreparedLayoutUnsupported)?;
  if blocks==0&&(kind!=0||n!=34){return bad()}read_exact(&mut source,&mut image[start..end],deadline)?;let data=&image[start..end];
  match kind{
   0=>{if layout.is_some()||blocks!=0||n!=34{return bad()}let min_block=u16::from_be_bytes(data[..2].try_into().unwrap()) as u32;let max_block=u16::from_be_bytes(data[2..4].try_into().unwrap()) as u32;let min_frame=u32::from_be_bytes([0,data[4],data[5],data[6]]);let max_frame=u32::from_be_bytes([0,data[7],data[8],data[9]]);let x=u64::from_be_bytes(data[10..18].try_into().unwrap());let rate=(x>>44) as u32;let channels=(((x>>41)&7)+1) as u32;let bits=(((x>>36)&31)+1) as u32;let total=x&((1u64<<36)-1);
    if min_block<16||min_block>max_block||max_block>MAX_BLOCK||min_frame==0||max_frame<min_frame||max_frame as u64>length||!matches!(rate,44100|48000)||!matches!(channels,1|2)||!matches!(bits,16|24)||total==0||total>max_block as u64*FRAME_LIMIT as u64{return bad()}
    layout=Some(FlacLayout{encoded_bytes:length,metadata_bytes:0,min_block,max_block,min_frame,max_frame,rate,channels,bits,total_samples:total,frames:0,raw_syncs:0,comments:0,seekpoints:0,variable_blocks:false});
   },
   1=>if data.iter().any(|v|*v!=0){return bad()},
   3=>{if saw_seektable||n%18!=0||n/18>MAX_SEEKPOINTS{return bad()}saw_seektable=true;let mut last=None;let mut placeholders=false;for row in data.chunks_exact(18){let sample=u64::from_be_bytes(row[..8].try_into().unwrap());let offset=u64::from_be_bytes(row[8..16].try_into().unwrap());let count=u16::from_be_bytes(row[16..18].try_into().unwrap()) as u32;if sample==u64::MAX{if offset!=0||count!=0{return bad()}placeholders=true;continue}if placeholders||last.is_some_and(|s|sample<=s){return bad()}last=Some(sample);seekpoints.push((sample,offset,count));}},
   4=>{if saw_comments{return bad()}saw_comments=true;comment_count=comments(data)?;},
   _=>return bad(),
  }
  used=end;blocks+=1;if flag&128!=0{break}
 }
 #[cfg(all(test,feature="diagnostics"))]
 {let hook=crate::control::D2_AUTH_HOOK.lock().unwrap().clone();if let Some(h)=hook{h("flac_metadata",0);}}
 let mut l=layout.ok_or(Error::PreparedLayoutUnsupported)?;l.metadata_bytes=used as u64;l.comments=comment_count;l.seekpoints=seekpoints.len() as u64;
 read_exact(&mut source,&mut image[used..length as usize],deadline)?;
 let mut digest=super::digest::Sha256::default();
 for chunk in image[..length as usize].chunks(SCRATCH_LIMIT){checkpoint(&source,deadline)?;digest.update(chunk).map_err(|_|Error::PreparedInspectionFailed)?;}
 let hex=digest.finish();let mut hash=[0;32];for (i,b) in hash.iter_mut().enumerate(){*b=u8::from_str_radix(&hex[i*2..i*2+2],16).map_err(|_|Error::PreparedInspectionFailed)?;}
 if hash!=representation{return Err(Error::InvalidIdentity)}
 let mut ranges=[Range::default();REPLAY_LIMIT];ranges[0]=Range{start:0,end:length,image:0,reserved:0};
 let mut replay=MetadataReplay{source,image,ranges,count:1,length,position:0};

 let mut frames=Vec::with_capacity(FRAME_LIMIT);let mut samples=0u64;let mut variable:Option<bool>=None;
 {
  let mut b=Bits::new(&mut replay,deadline,used as u64,length)?;
  while b.pos<length{
   checkpoint(b.s,deadline)?;if frames.len()==FRAME_LIMIT{return budget()}if let Some(prev)=frames.last(){let prev:&Frame=prev;if prev.block<l.min_block||(!variable.unwrap()&&prev.block!=l.max_block){return bad()}}
   let start=b.pos;b.crc=0;let h=header(||b.byte(),true)?;
   let channels=if h.assignment<8{h.assignment as u32+1}else{2};
   if channels!=l.channels||(h.rate!=0&&h.rate!=l.rate)||(h.bits!=0&&h.bits!=l.bits)||h.block==0||h.block>l.max_block{return bad()}
   if let Some(v)=variable{if h.variable!=v{return bad()}}else{variable=Some(h.variable)}
   if h.number!=if h.variable{samples}else{frames.len() as u64}{return bad()}
   for channel in 0..l.channels{let side=matches!((h.assignment,channel),(8,1)|(9,0)|(10,1));b.subframe(h.block,l.bits+u32::from(side))?;}
   if b.left!=0{if b.bits(b.left as u32)?!=0{return bad()}}
   b.byte()?;b.byte()?;if b.crc!=0{return bad()}
   let size=b.pos-start;if size<l.min_frame as u64||size>l.max_frame as u64{return bad()}
   frames.push(Frame{offset:start,sample:samples,bytes:size as u32,block:h.block});samples=samples.checked_add(h.block as u64).ok_or(Error::PreparedLayoutUnsupported)?;if samples>l.total_samples{return bad()}
  }
 }
 if samples!=l.total_samples||frames.is_empty(){return bad()}l.frames=frames.len() as u64;l.variable_blocks=variable.unwrap();
 for (sample,offset,count) in seekpoints{let f=frames.binary_search_by_key(&sample,|f|f.sample).ok().map(|i|frames[i]).ok_or(Error::PreparedLayoutUnsupported)?;if f.offset-used as u64!=offset||f.block!=count{return bad()}}
 // Upper-bound all parser marker allocations, including sync words in residuals.
 // Reject any competing valid FFmpeg-style header inside a true frame. This is
 // stricter than unrestricted FLAC, independent of fixture names or audio PCM.
 let mut b=Bits::new(&mut replay,deadline,used as u64,length)?;let mut window=[0u8;17];let mut count=0u64;
 for end in used as u64..length+16{
  if (end-used as u64).is_multiple_of(4096){checkpoint(b.s,deadline)?;}
  let value=if end<length{b.byte()?}else{0};window.copy_within(1..,0);window[16]=value;count+=1;if count<17{continue}let start=end-16;
  if window[0]!=255||window[1]&254!=248{continue}if start+1<length{l.raw_syncs+=1;}
  let mut at=0;let parsed=header(||{let x=*window.get(at).ok_or(Error::PreparedLayoutUnsupported)?;at+=1;Ok(x)},false);
  if parsed.is_ok(){let first=*window.get(at).ok_or(Error::PreparedLayoutUnsupported)?;let t=(first>>1)&63;if first&128==0&&(t==0||t==1||(8..=12).contains(&t)||t>=32){if frames.binary_search_by_key(&start,|f|f.offset).is_err(){return bad()}}}
 }
 let hard=estimate(l)?;replay.seek(SourceSeek::Start(0)).map_err(|_|Error::PreparedInspectionFailed)?;
 Ok((replay,FlacProof{layout:l,hard},length,blocks))
}

impl FlacProof {
 pub(crate) fn validate_native(self,media:&liteplayer_ffmpeg::MediaInfo,decoder:&liteplayer_ffmpeg::DecoderInfo,index:liteplayer_ffmpeg::StreamIndex)->Result<(),Error>{
  use liteplayer_ffmpeg::{AudioCodec,TimeBase};
  let l=self.layout;let stream=media.streams.iter().find(|s|s.index==index).ok_or(Error::InvalidSource)?;
  if media.container_name!="flac"||!media.seekable||media.streams.len()!=1
   ||stream.codec_name!="flac"||decoder.codec!=AudioCodec::Flac
   ||decoder.sample_rate!=Some(l.rate)||decoder.channels!=Some(l.channels)
   ||stream.time_base!=Some(TimeBase{numerator:1,denominator:l.rate as i32})
   ||stream.duration!=Some(l.total_samples as i64)
   ||stream.initial_padding!=0||stream.trailing_padding!=0{return Err(Error::InvalidSource)}
  crate::local_codec::validate(decoder).map_err(|_|Error::InvalidSource)?;Ok(())
 }
}
