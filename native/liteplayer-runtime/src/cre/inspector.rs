//! Closed-layout scalar validator. FFmpeg remains the payload demuxer/decoder.
use super::replay::{MetadataReplay, Range, checkpoint, read_exact};
use super::{
    ATOM_LIMIT, DEPTH_LIMIT, Error, HardEstimate, IMAGE_LIMIT, Layout, MODEL_REVISION,
    REPLAY_LIMIT, estimate,
};
use liteplayer_engine::prepared::PreparationAuthority;
use liteplayer_ffmpeg::{EncodedLeadModel, MediaByteSource, SourceSeek};
use std::{
    sync::atomic::{AtomicU64, Ordering},
    time::Instant,
};

fn bad<T>() -> Result<T, Error> {
    Err(Error::PreparedLayoutUnsupported)
}
fn add(a: u64, b: u64) -> Result<u64, Error> {
    a.checked_add(b).ok_or(Error::PreparedLayoutUnsupported)
}
fn mul(a: u64, b: u64) -> Result<u64, Error> {
    a.checked_mul(b).ok_or(Error::PreparedLayoutUnsupported)
}
fn u32at(b: &[u8], p: usize) -> Result<u64, Error> {
    let e = p.checked_add(4).ok_or(Error::PreparedLayoutUnsupported)?;
    let a = b.get(p..e).ok_or(Error::PreparedLayoutUnsupported)?;
    Ok(u32::from_be_bytes(a.try_into().map_err(|_| Error::PreparedLayoutUnsupported)?) as u64)
}
fn u64at(b: &[u8], p: usize) -> Result<u64, Error> {
    let e = p.checked_add(8).ok_or(Error::PreparedLayoutUnsupported)?;
    let a = b.get(p..e).ok_or(Error::PreparedLayoutUnsupported)?;
    Ok(u64::from_be_bytes(
        a.try_into().map_err(|_| Error::PreparedLayoutUnsupported)?,
    ))
}
fn index(base: usize, n: u64, width: u64) -> Result<usize, Error> {
    usize::try_from(add(base as u64, mul(n, width)?)?).map_err(|_| Error::PreparedLayoutUnsupported)
}
#[derive(Clone, Copy, Default)]
#[repr(C)]
struct Atom {
    offset: u64,
    size: u64,
    image: u32,
    body: u32,
    kind: [u8; 4],
    parent: u8,
    header: u8,
    pad: [u8; 2],
}
#[derive(Clone, Copy, Default)]
#[repr(C)]
struct Walk {
    pos: u64,
    end: u64,
    parent: u64,
    pad: u64,
}
const _: () = assert!(size_of::<Atom>() == 32 && size_of::<Walk>() == 32);
static NEXT: AtomicU64 = AtomicU64::new(0);
/// Private issuance fields: callers cannot turn supplied counts into a byte
/// certificate. The unique replay owner, not a collision-prone digest, carries
/// exact metadata authority. A certificate alone cannot construct an input.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PreparedInspectionCertificate {
    authority: PreparationAuthority,
    metadata_identity: u64,
    model_revision: u64,
    runtime_revision: u64,
    layout: Layout,
    hard: HardEstimate,
    bytes_read: u64,
    atoms: usize,
    lead: EncodedLeadModel,
}
const _: () = assert!(size_of::<PreparedInspectionCertificate>() <= 2048);
impl PreparedInspectionCertificate {
    pub fn encoded_lead_model(&self) -> EncodedLeadModel {
        self.lead
    }
    pub fn layout(&self) -> Layout {
        self.layout
    }
    pub fn hard_estimate(&self) -> HardEstimate {
        self.hard
    }
    pub fn bytes_read(&self) -> u64 {
        self.bytes_read
    }
    pub fn atoms(&self) -> usize {
        self.atoms
    }
    pub fn check_authority(
        &self,
        current: PreparationAuthority,
        runtime_revision: u64,
    ) -> Result<(), Error> {
        if self.authority != current
            || self.model_revision != MODEL_REVISION
            || self.runtime_revision != runtime_revision
        {
            return Err(Error::StalePreparation);
        }
        Ok(())
    }
}
/// Single-use issuance result; moving the original source and retained image
/// together avoids path-based reopening and separate unbound transport owners.
pub struct InspectedSource<S> {
    certificate: PreparedInspectionCertificate,
    pub(super) replay: MetadataReplay<S>,
}
impl<S: MediaByteSource> InspectedSource<S> {
    pub fn certificate(&self) -> PreparedInspectionCertificate {
        self.certificate
    }
    pub fn verify(
        &mut self,
        current: PreparationAuthority,
        runtime_revision: u64,
        deadline: Instant,
    ) -> Result<(), Error> {
        self.certificate
            .check_authority(current, runtime_revision)?;
        self.replay.verify_metadata(deadline)
    }
    /// This is a byte source, not an admission grant. Production still requires
    /// a separate issued runtime/budget/admission capability before native open.
    pub fn into_replay(self) -> MetadataReplay<S> {
        self.replay
    }
}
pub fn inspect<S: MediaByteSource>(
    source: S,
    authority: PreparationAuthority,
    runtime_revision: u64,
    deadline: Instant,
) -> Result<InspectedSource<S>, Error> {
    let (replay, layout, atoms, lead, reads) = read_metadata(source, deadline)?;
    let hard = estimate(layout)?;
    let identity = NEXT
        .try_update(Ordering::Relaxed, Ordering::Relaxed, |n| n.checked_add(1))
        .map_err(|_| Error::CounterExhausted)?
        .checked_add(1)
        .ok_or(Error::CounterExhausted)?;
    let certificate = PreparedInspectionCertificate {
        authority,
        metadata_identity: identity,
        model_revision: MODEL_REVISION,
        runtime_revision,
        layout,
        hard,
        bytes_read: reads,
        atoms,
        lead,
    };
    Ok(InspectedSource {
        certificate,
        replay,
    })
}
/// Ordinary Open uses only the scalar layout facts. This function does not issue
/// a prepared authority or bypass CRE admission. Unsupported layouts keep normal
/// playback, with no claim of a certified time lead.
pub(crate) fn playback_lead(
    source: &mut impl MediaByteSource,
    deadline: Instant,
) -> Option<EncodedLeadModel> {
    // Borrow forwarding is private: the descriptor/async owner is never replaced.
    struct Borrowed<'a, S>(&'a mut S);
    impl<S: MediaByteSource> MediaByteSource for Borrowed<'_, S> {
        fn capabilities(&self) -> liteplayer_ffmpeg::SourceCapabilities {
            self.0.capabilities()
        }
        fn cancelled(&self) -> bool {
            self.0.cancelled()
        }
        fn read(&mut self, b: &mut [u8]) -> liteplayer_ffmpeg::SourceRead {
            self.0.read(b)
        }
        fn seek(&mut self, t: SourceSeek) -> Result<u64, liteplayer_ffmpeg::SourceError> {
            self.0.seek(t)
        }
        fn position(&self) -> u64 {
            self.0.position()
        }
        fn length(&mut self) -> Result<Option<u64>, liteplayer_ffmpeg::SourceError> {
            self.0.length()
        }
    }
    let lead = read_metadata(Borrowed(source), deadline)
        .ok()
        .map(|(_, _, _, lead, _)| lead);
    source.seek(SourceSeek::Start(0)).ok()?;
    lead
}
type Metadata<S> = (MetadataReplay<S>, Layout, usize, EncodedLeadModel, u64);
fn read_metadata<S: MediaByteSource>(
    mut source: S,
    deadline: Instant,
) -> Result<Metadata<S>, Error> {
    checkpoint(&source, deadline)?;
    let length = source
        .length()
        .map_err(|_| Error::PreparedMetadataIdentityUnavailable)?
        .filter(|n| *n >= 8)
        .ok_or(Error::PreparedMetadataIdentityUnavailable)?;
    if !source.capabilities().seekable {
        return Err(Error::PreparedMetadataIdentityUnavailable);
    }
    let mut image = vec![0; IMAGE_LIMIT].into_boxed_slice();
    let mut ranges = [Range::default(); REPLAY_LIMIT];
    let (mut count, mut used, mut offset, mut reads) = (0, 0usize, 0u64, 0u64);
    while offset < length {
        if count == REPLAY_LIMIT {
            return bad();
        }
        checkpoint(&source, deadline)?;
        source
            .seek(SourceSeek::Start(offset))
            .map_err(|_| Error::PreparedInspectionFailed)?;
        let mut head = [0; 16];
        read_exact(&mut source, &mut head[..8], deadline)?;
        reads = add(reads, 8)?;
        let mut size = u32at(&head, 0)?;
        let mut header = 8;
        if size == 1 {
            read_exact(&mut source, &mut head[8..], deadline)?;
            reads = add(reads, 8)?;
            size = u64at(&head, 8)?;
            header = 16;
        }
        let end = add(offset, size)?;
        if size < header || end > length || size == 0 {
            return bad();
        }
        let kind = &head[4..8];
        if !matches!(kind, b"ftyp" | b"moov" | b"free" | b"mdat") || (count == 0 && kind != b"ftyp")
        {
            return bad();
        }
        let retained = if kind == b"mdat" { header } else { size };
        let n = usize::try_from(retained).map_err(|_| Error::PreparedLayoutUnsupported)?;
        let next = used
            .checked_add(n)
            .filter(|n| *n <= IMAGE_LIMIT)
            .ok_or(Error::PreparedLayoutUnsupported)?;
        image[used..index(used, header, 1)?].copy_from_slice(&head[..header as usize]);
        if retained > header {
            read_exact(
                &mut source,
                &mut image[index(used, header, 1)?..next],
                deadline,
            )?;
            reads = add(reads, retained - header)?;
        }
        ranges[count] = Range {
            start: offset,
            end: add(offset, retained)?,
            image: used as u64,
            reserved: 0,
        };
        count = count
            .checked_add(1)
            .ok_or(Error::PreparedLayoutUnsupported)?;
        used = next;
        offset = end;
    }
    let (layout, atoms, lead) = validate(&image[..used], &ranges[..count], &source, deadline)?;
    Ok((
        MetadataReplay {
            source,
            image,
            ranges,
            count,
            length,
            position: 0,
        },
        layout,
        atoms,
        lead,
        reads,
    ))
}

fn parent_allowed(kind: [u8; 4], parent: [u8; 4]) -> bool {
    match &kind {
        b"ftyp" | b"moov" | b"free" | b"mdat" => parent == [0; 4],
        b"mvhd" | b"trak" | b"udta" => parent == *b"moov",
        b"tkhd" | b"edts" | b"mdia" => parent == *b"trak",
        b"elst" => parent == *b"edts",
        b"mdhd" | b"minf" => parent == *b"mdia",
        b"hdlr" => matches!(&parent, b"mdia" | b"meta"),
        b"smhd" | b"dinf" | b"stbl" => parent == *b"minf",
        b"dref" => parent == *b"dinf",
        b"url " => parent == *b"dref",
        b"stsd" | b"stts" | b"stsc" | b"stsz" | b"stco" | b"sgpd" | b"sbgp" => parent == *b"stbl",
        b"mp4a" => parent == *b"stsd",
        b"esds" | b"btrt" => parent == *b"mp4a",
        b"meta" => parent == *b"udta",
        b"ilst" => parent == *b"meta",
        [169, b't', b'o', b'o'] => parent == *b"ilst",
        _ => false,
    }
}
fn validate(
    image: &[u8],
    ranges: &[Range],
    source: &impl MediaByteSource,
    deadline: Instant,
) -> Result<(Layout, usize, EncodedLeadModel), Error> {
    let mut atoms = [Atom::default(); ATOM_LIMIT];
    let mut count = 0;
    let mut stack = [Walk::default(); DEPTH_LIMIT + 1];
    for range in ranges {
        let mut depth = 0;
        stack[0] = Walk {
            pos: range.image,
            end: add(range.image, range.end - range.start)?,
            parent: 255,
            pad: 0,
        };
        loop {
            checkpoint(source, deadline)?;
            let w = stack[depth];
            if w.pos == w.end {
                if depth == 0 {
                    break;
                }
                depth -= 1;
                continue;
            }
            if count == ATOM_LIMIT || w.end.checked_sub(w.pos).is_none_or(|n| n < 8) {
                return bad();
            }
            let p = usize::try_from(w.pos).map_err(|_| Error::PreparedLayoutUnsupported)?;
            let kind: [u8; 4] = image
                .get(index(p, 4, 1)?..index(p, 8, 1)?)
                .ok_or(Error::PreparedLayoutUnsupported)?
                .try_into()
                .map_err(|_| Error::PreparedLayoutUnsupported)?;
            let mut size = u32at(image, p)?;
            let mut header = 8;
            if size == 1 {
                size = u64at(image, index(p, 8, 1)?)?;
                header = 16;
            }
            let end = add(w.pos, size)?;
            if size < header
                || (kind != *b"mdat" && end > w.end)
                || (kind == *b"mdat" && (depth != 0 || add(w.pos, header)? != w.end))
            {
                return bad();
            }
            let parent = if w.parent == 255 {
                [0; 4]
            } else {
                atoms[w.parent as usize].kind
            };
            if !parent_allowed(kind, parent) {
                return bad();
            }
            // Every kind is single-owner except the two distinct handler parents.
            if atoms[..count]
                .iter()
                .any(|a| a.kind == kind && (kind != *b"hdlr" || a.parent == w.parent as u8))
            {
                return bad();
            }
            let body = add(w.pos, header)?;
            atoms[count] = Atom {
                offset: add(range.start, w.pos - range.image)?,
                size,
                image: p as u32,
                body: body as u32,
                kind,
                parent: w.parent as u8,
                header: header as u8,
                pad: [0; 2],
            };
            let atom_index = count;
            count = count
                .checked_add(1)
                .ok_or(Error::PreparedLayoutUnsupported)?;
            stack[depth].pos = if kind == *b"mdat" { w.end } else { end };
            let skip = match &kind {
                b"moov" | b"trak" | b"mdia" | b"minf" | b"stbl" | b"edts" | b"dinf" | b"udta"
                | b"ilst" => Some(0),
                b"meta" => {
                    if u32at(image, body as usize)? != 0 {
                        return bad();
                    }
                    Some(4)
                }
                b"stsd" | b"dref" => {
                    if u32at(image, body as usize)? != 0
                        || u32at(image, index(body as usize, 4, 1)?)? != 1
                    {
                        return bad();
                    }
                    Some(8)
                }
                b"mp4a" => Some(28),
                _ => None,
            };
            if let Some(skip) = skip {
                if depth == DEPTH_LIMIT || add(body, skip)? > end {
                    return bad();
                }
                depth = depth
                    .checked_add(1)
                    .ok_or(Error::PreparedLayoutUnsupported)?;
                stack[depth] = Walk {
                    pos: add(body, skip)?,
                    end,
                    parent: atom_index as u64,
                    pad: 0,
                };
            }
        }
    }
    let find = |kind: [u8; 4]| -> Result<Atom, Error> {
        atoms[..count]
            .iter()
            .find(|a| a.kind == kind)
            .copied()
            .ok_or(Error::PreparedLayoutUnsupported)
    };
    let bytes = |a: Atom| -> Result<&[u8], Error> {
        let start = a.body as usize;
        let n = usize::try_from(a.size - a.header as u64)
            .map_err(|_| Error::PreparedLayoutUnsupported)?;
        image
            .get(
                start
                    ..start
                        .checked_add(n)
                        .ok_or(Error::PreparedLayoutUnsupported)?,
            )
            .ok_or(Error::PreparedLayoutUnsupported)
    };
    for kind in [
        *b"ftyp", *b"moov", *b"mdat", *b"mvhd", *b"trak", *b"tkhd", *b"edts", *b"mdia", *b"mdhd",
        *b"minf", *b"smhd", *b"dinf", *b"url ", *b"stbl", *b"stsd", *b"dref", *b"mp4a", *b"esds",
        *b"elst",
    ] {
        find(kind)?;
    }
    let f = bytes(find(*b"ftyp")?)?;
    if f.len() > 504 || f.len() < 12 || !matches!(&f[..4], b"M4A " | b"isom") || f.len() % 4 != 0 {
        return bad();
    }
    let a = bytes(find(*b"mp4a")?)?;
    if a.len() < 28
        || a[..6] != [0; 6]
        || a[6..8] != [0, 1]
        || a[8..16] != [0; 8]
        || a[16..24] != [0, 2, 0, 16, 0, 0, 0, 0]
    {
        return bad();
    }
    let rate = u32at(a, 24)? >> 16;
    if !matches!(rate, 44100 | 48000) || u32at(a, 24)? & 65535 != 0 {
        return bad();
    }
    // Exact ordinary AAC-LC ASC family observed in R2A; bitrate bytes may vary.
    let e = bytes(find(*b"esds")?)?;
    if e.len() != 46
        || e[..20]
            != [
                0, 0, 0, 0, 3, 128, 128, 128, 37, 0, 1, 0, 4, 128, 128, 128, 23, 64, 21, 0,
            ]
        || e[20..23] != [0; 3]
        || e[30..35] != [5, 128, 128, 128, 5]
        || e[35..40]
            != if rate == 44100 {
                [0x12, 0x10, 0x56, 0xe5, 0]
            } else {
                [0x11, 0x90, 0x56, 0xe5, 0]
            }
        || e[40..] != [6, 128, 128, 128, 1, 2][..]
    {
        return bad();
    }
    if bytes(find(*b"url ")?)? != [0, 0, 0, 1] {
        return bad();
    }
    let md = bytes(find(*b"mdhd")?)?;
    if md.len() != 24 || u32at(md, 0)? != 0 || u32at(md, 12)? != rate {
        return bad();
    }
    for a in &atoms[..count] {
        if a.kind == *b"hdlr" {
            let b = bytes(*a)?;
            let parent = atoms[a.parent as usize].kind;
            if b.len() < 24
                || u32at(b, 0)? != 0
                || (parent == *b"mdia" && &b[8..12] != b"soun")
                || (parent == *b"meta" && &b[8..12] != b"mdir")
            {
                return bad();
            }
        }
    }
    for (kind, size) in [(*b"mvhd", 100usize), (*b"tkhd", 84), (*b"smhd", 8)] {
        let b = bytes(find(kind)?)?;
        if b.len() != size || b[0] != 0 {
            return bad();
        }
    }
    if bytes(find(*b"smhd")?)? != [0; 8] {
        return bad();
    }
    if u32at(bytes(find(*b"tkhd")?)?, 12)? != 1 || u32at(bytes(find(*b"mvhd")?)?, 12)? == 0 {
        return bad();
    }
    let el = bytes(find(*b"elst")?)?;
    if el.len() != 20
        || u32at(el, 0)? != 0
        || u32at(el, 4)? != 1
        || u32at(el, 8)? == 0
        || u32at(el, 12)? > 1024
        || u32at(el, 16)? != 65536
    {
        return bad();
    }
    let mut layout = Layout {
        rate,
        edit_time: u32at(el, 12)?,
        min_delta: u64::MAX,
        ..Default::default()
    };
    let sz = bytes(find(*b"stsz")?)?;
    if u32at(sz, 0)? != 0 || u32at(sz, 4)? != 0 {
        return bad();
    }
    layout.samples = u32at(sz, 8)?;
    if !(1..=1_048_576).contains(&layout.samples)
        || sz.len() as u64 != add(12, mul(layout.samples, 4)?)?
    {
        return bad();
    }
    let mut total_payload = 0;
    let mut max_packet_bytes = 0;
    for (i, sample) in sz[12..].as_chunks::<4>().0.iter().enumerate() {
        if i % 1024 == 0 {
            checkpoint(source, deadline)?;
        }
        let n = u32at(sample, 0)?;
        if n == 0 || n > 1_048_576 {
            return bad();
        }
        total_payload = add(total_payload, n)?;
        max_packet_bytes = max_packet_bytes.max(n);
    }
    let table = |kind: [u8; 4], width: u64| -> Result<&[u8], Error> {
        let b = bytes(find(kind)?)?;
        if u32at(b, 0)? != 0 || b.len() as u64 != add(8, mul(u32at(b, 4)?, width)?)? {
            return bad();
        }
        Ok(b)
    };
    let ts = table(*b"stts", 8)?;
    layout.timing = u32at(ts, 4)?;
    let mut timed = 0;
    let mut min_nonterminal = u64::MAX;
    for (i, row) in ts[8..].as_chunks::<8>().0.iter().enumerate() {
        if i % 1024 == 0 {
            checkpoint(source, deadline)?;
        }
        let n = u32at(row, 0)?;
        let d = u32at(row, 4)?;
        if n == 0 || !(1..=i32::MAX as u64).contains(&d) {
            return bad();
        }
        timed = add(timed, n)?;
        if timed < layout.samples || n > 1 {
            min_nonterminal = min_nonterminal.min(d);
        }
        layout.min_delta = layout.min_delta.min(d);
    }
    if timed != layout.samples {
        return bad();
    }
    let co = table(*b"stco", 4)?;
    layout.chunks = u32at(co, 4)?;
    let sc = table(*b"stsc", 12)?;
    layout.mapping = u32at(sc, 4)?;
    estimate(layout)?; // validates all scalar domains before table iteration
    let mdat = find(*b"mdat")?;
    let payload_start = add(mdat.offset, mdat.header as u64)?;
    let payload_end = add(mdat.offset, mdat.size)?;
    let mut sample_index = 0u64;
    let mut map_index = 0usize;
    let mut last_end = payload_start;
    for chunk in 1..=layout.chunks {
        if chunk % 1024 == 0 {
            checkpoint(source, deadline)?;
        }
        if index(map_index, 1, 1)? < layout.mapping as usize
            && u32at(sc, index(8, index(map_index, 1, 1)? as u64, 12)?)? == chunk
        {
            map_index = index(map_index, 1, 1)?;
        }
        let row = index(8, map_index as u64, 12)?;
        let first = u32at(sc, row)?;
        let n = u32at(sc, index(row, 4, 1)?)?;
        let desc = u32at(sc, index(row, 8, 1)?)?;
        if first == 0 || first > chunk || (chunk == 1 && first != 1) || n == 0 || desc != 1 {
            return bad();
        }
        if index(map_index, 1, 1)? < layout.mapping as usize
            && u32at(sc, index(8, index(map_index, 1, 1)? as u64, 12)?)? <= first
        {
            return bad();
        }
        let offset = u32at(
            co,
            index(
                8,
                chunk
                    .checked_sub(1)
                    .ok_or(Error::PreparedLayoutUnsupported)?,
                4,
            )?,
        )?;
        if offset < last_end || offset < payload_start || offset > payload_end {
            return bad();
        }
        let next_sample = add(sample_index, n)?;
        if next_sample > layout.samples {
            return bad();
        }
        let mut end = offset;
        while sample_index < next_sample {
            if sample_index.is_multiple_of(1024) {
                checkpoint(source, deadline)?;
            }
            end = add(end, u32at(sz, index(12, sample_index, 4)?)?)?;
            sample_index = add(sample_index, 1)?;
        }
        if end > payload_end {
            return bad();
        }
        last_end = end;
    }
    if sample_index != layout.samples
        || index(map_index, 1, 1)? != layout.mapping as usize
        || total_payload > mdat.size - mdat.header as u64
    {
        return bad();
    }
    for a in &atoms[..count] {
        let structural = matches!(
            &a.kind,
            b"stsz"
                | b"stts"
                | b"stsc"
                | b"stco"
                | b"moov"
                | b"mdat"
                | b"trak"
                | b"mdia"
                | b"minf"
                | b"stbl"
                | b"edts"
                | b"dinf"
                | b"udta"
                | b"meta"
                | b"ilst"
                | b"stsd"
                | b"dref"
                | b"mp4a"
        );
        if !structural {
            if a.size > 512 {
                return bad();
            }
            layout.small = add(layout.small, a.size)?;
        }
        if a.kind == *b"sgpd"
            && bytes(*a)?
                != [
                    1, 0, 0, 0, b'r', b'o', b'l', b'l', 0, 0, 0, 2, 0, 0, 0, 1, 255, 255,
                ]
        {
            return bad();
        }
        if a.kind == *b"sbgp" {
            let b = bytes(*a)?;
            if b.len() != 20
                || b[..12] != [0, 0, 0, 0, b'r', b'o', b'l', b'l', 0, 0, 0, 1]
                || u32at(b, 12)? != layout.samples
                || u32at(b, 16)? != 1
            {
                return bad();
            }
        }
    }
    estimate(layout)?;
    Ok((
        layout,
        count,
        EncodedLeadModel {
            payload_start,
            payload_end,
            max_packet_bytes,
            min_packet_samples: if min_nonterminal == u64::MAX {
                0
            } else {
                min_nonterminal.min(1024)
            },
            sample_rate: rate,
            total_gap_bytes: payload_end - payload_start - total_payload,
        },
    ))
}
