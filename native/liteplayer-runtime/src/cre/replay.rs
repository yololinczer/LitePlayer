//! Immutable metadata overlay; payload remains on the original byte-source owner.
use super::{Error, IMAGE_LIMIT, REPLAY_LIMIT, SCRATCH_LIMIT};
use liteplayer_ffmpeg::{
    MediaByteSource, SourceCapabilities, SourceError, SourceErrorKind, SourceOperation, SourceRead,
    SourceSeek,
};
use std::time::Instant;

#[derive(Clone, Copy, Default, Debug)]
#[repr(C)]
pub(super) struct Range {
    pub start: u64,
    pub end: u64,
    pub image: u64,
    pub reserved: u64,
}
const _: () = assert!(size_of::<Range>() == 32);

pub(super) fn checkpoint(source: &impl MediaByteSource, deadline: Instant) -> Result<(), Error> {
    if source.cancelled() || Instant::now() >= deadline {
        Err(Error::PreparedAdmissionCancelled)
    } else {
        Ok(())
    }
}
pub(super) fn read_exact(
    source: &mut impl MediaByteSource,
    bytes: &mut [u8],
    deadline: Instant,
) -> Result<(), Error> {
    let mut done = 0;
    while done < bytes.len() {
        checkpoint(source, deadline)?;
        let end = done
            .checked_add(SCRATCH_LIMIT)
            .ok_or(Error::PreparedInspectionFailed)?
            .min(bytes.len());
        match source.read(&mut bytes[done..end]) {
            SourceRead::Data(n) if n > 0 && n <= end - done => {
                done = done.checked_add(n).ok_or(Error::PreparedInspectionFailed)?
            }
            SourceRead::Cancelled => return Err(Error::PreparedAdmissionCancelled),
            _ => return Err(Error::PreparedInspectionFailed),
        }
    }
    checkpoint(source, deadline)
}
/// No constructor outside the bounded inspector. No Clone, no independently
/// replaceable source, no per-sample allocations, and no whole-media cache.
pub struct MetadataReplay<S> {
    pub(super) source: S,
    pub(super) image: Box<[u8]>,
    pub(super) ranges: [Range; REPLAY_LIMIT],
    pub(super) count: usize,
    pub(super) length: u64,
    pub(super) position: u64,
}
impl<S: MediaByteSource> MetadataReplay<S> {
    /// Recheck every stored allocation-driving byte immediately before native
    /// construction. The immutable overlay also protects the later race window.
    pub fn verify_metadata(&mut self, deadline: Instant) -> Result<(), Error> {
        if self
            .source
            .length()
            .map_err(|_| Error::PreparedMetadataChanged)?
            != Some(self.length)
        {
            return Err(Error::PreparedMetadataChanged);
        }
        let mut scratch = [0; SCRATCH_LIMIT];
        for index in 0..self.count {
            let r = self.ranges[index];
            self.source
                .seek(SourceSeek::Start(r.start))
                .map_err(|_| Error::PreparedMetadataChanged)?;
            let mut remaining = r
                .end
                .checked_sub(r.start)
                .ok_or(Error::PreparedMetadataChanged)?;
            let mut image = usize::try_from(r.image).map_err(|_| Error::PreparedMetadataChanged)?;
            while remaining > 0 {
                let n = usize::try_from(remaining.min(SCRATCH_LIMIT as u64))
                    .map_err(|_| Error::PreparedMetadataChanged)?;
                read_exact(&mut self.source, &mut scratch[..n], deadline).map_err(|e| {
                    if e == Error::PreparedAdmissionCancelled {
                        e
                    } else {
                        Error::PreparedMetadataChanged
                    }
                })?;
                let end = image.checked_add(n).ok_or(Error::PreparedMetadataChanged)?;
                if self.image.get(image..end) != Some(&scratch[..n]) {
                    return Err(Error::PreparedMetadataChanged);
                }
                image = end;
                remaining = remaining
                    .checked_sub(n as u64)
                    .ok_or(Error::PreparedMetadataChanged)?;
            }
        }
        self.position = 0;
        Ok(())
    }
    pub fn replay_ranges(&self) -> usize {
        self.count
    }
}
fn invalid(op: SourceOperation) -> SourceError {
    SourceError::new(op, SourceErrorKind::InvalidSeek)
}
impl<S: MediaByteSource> MediaByteSource for MetadataReplay<S> {
    fn capabilities(&self) -> SourceCapabilities {
        self.source.capabilities()
    }
    fn cancelled(&self) -> bool {
        self.source.cancelled()
    }
    fn failure(&self) -> Option<SourceError> {
        self.source.failure()
    }
    fn position(&self) -> u64 {
        self.position
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        Ok(Some(self.length))
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        let position = match target {
            SourceSeek::Start(n) => n,
            SourceSeek::Current(n) => self
                .position
                .checked_add_signed(n)
                .ok_or_else(|| invalid(SourceOperation::Seek))?,
            SourceSeek::End(n) => self
                .length
                .checked_add_signed(n)
                .ok_or_else(|| invalid(SourceOperation::Seek))?,
        };
        if position > self.length {
            return Err(invalid(SourceOperation::Seek));
        }
        self.position = position;
        Ok(position)
    }
    fn read(&mut self, destination: &mut [u8]) -> SourceRead {
        if self.cancelled() {
            return SourceRead::Cancelled;
        }
        if destination.is_empty() {
            return SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::EmptyBuffer,
            ));
        }
        if self.position >= self.length {
            return SourceRead::Eof;
        }
        for r in &self.ranges[..self.count] {
            if self.position >= r.start && self.position < r.end {
                let n = (r.end - self.position).min(destination.len() as u64) as usize;
                let Some(at) = self
                    .position
                    .checked_sub(r.start)
                    .and_then(|n| r.image.checked_add(n))
                    .and_then(|n| usize::try_from(n).ok())
                else {
                    return SourceRead::Failure(invalid(SourceOperation::Read));
                };
                let Some(end) = at.checked_add(n) else {
                    return SourceRead::Failure(invalid(SourceOperation::Read));
                };
                let Some(bytes) = self.image.get(at..end) else {
                    return SourceRead::Failure(invalid(SourceOperation::Read));
                };
                destination[..n].copy_from_slice(bytes);
                let Some(position) = self.position.checked_add(n as u64) else {
                    return SourceRead::Failure(invalid(SourceOperation::Read));
                };
                self.position = position;
                return SourceRead::Data(n);
            }
        }
        // A payload read must end at the next metadata boundary. Never let a
        // broad AVIO read consume mutable moov bytes from the underlying source.
        let boundary = self.ranges[..self.count]
            .iter()
            .filter(|r| r.start > self.position)
            .map(|r| r.start)
            .min()
            .unwrap_or(self.length);
        let n = (boundary - self.position).min(destination.len() as u64) as usize;
        if self.source.seek(SourceSeek::Start(self.position)).is_err() {
            return SourceRead::Failure(invalid(SourceOperation::Seek));
        }
        let result = self.source.read(&mut destination[..n]);
        match result {
            SourceRead::Data(got) if got > 0 && got <= n => {
                let Some(position) = self.position.checked_add(got as u64) else {
                    return SourceRead::Failure(invalid(SourceOperation::Read));
                };
                self.position = position;
                SourceRead::Data(got)
            }
            SourceRead::Data(_) => SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::InvalidRead,
            )),
            other => other,
        }
    }
}
const _: () = assert!(IMAGE_LIMIT <= u32::MAX as usize);
