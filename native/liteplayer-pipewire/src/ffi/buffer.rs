use super::{bounds, spa, sys};
use crate::OutputError;
use std::ptr::NonNull;
/// Borrow from its stream until explicit successful commit; Drop only returns unused data.
pub(super) struct Lease {
    stream: NonNull<sys::pw_stream>,
    raw: NonNull<sys::pw_buffer>,
    data: NonNull<u8>,
    chunk: NonNull<spa::spa_chunk>,
    max_bytes: usize,
    pub(super) requested: u64,
    committed: bool,
}
impl Lease {
    pub(super) fn dequeue(stream: NonNull<sys::pw_stream>) -> Result<Option<Self>, OutputError> {
        // SAFETY: owner loop holds the live stream, no external buffer access or RT_PROCESS.
        let Some(raw) = NonNull::new(unsafe { sys::pw_stream_dequeue_buffer(stream.as_ptr()) })
        else {
            return Ok(None);
        };
        // SAFETY: dequeue transfers the lease of one stream-owned initialized pw_buffer.
        let b = unsafe { raw.as_ref() };
        let requested = b.requested;
        let validated = (|| {
            let native = NonNull::new(b.buffer).ok_or(OutputError::InvalidBufferLayout)?;
            // SAFETY: native is the live buffer descriptor attached to the dequeued buffer.
            let native = unsafe { native.as_ref() };
            if native.n_datas != 1 {
                return Err(OutputError::InvalidBufferLayout);
            }
            let d = NonNull::new(native.datas).ok_or(OutputError::InvalidBufferLayout)?;
            // SAFETY: one valid data descriptor exists; this is still an exclusive lease.
            let d = unsafe { d.as_ref() };
            let data = NonNull::new(d.data.cast::<u8>()).ok_or(OutputError::InvalidBufferLayout)?;
            if !(data.as_ptr() as usize).is_multiple_of(align_of::<f32>()) {
                return Err(OutputError::MisalignedBuffer);
            }
            if d.flags & spa::SPA_DATA_FLAG_WRITABLE == 0 {
                return Err(OutputError::InvalidBufferLayout);
            }
            let chunk = NonNull::new(d.chunk).ok_or(OutputError::InvalidBufferLayout)?;
            // SAFETY: chunk descriptor belongs to this native lease, not submitted yet.
            let stride = unsafe { chunk.as_ref().stride };
            if stride != 0 && stride != 8 {
                return Err(OutputError::InvalidBufferLayout);
            }
            bounds::region(d.maxsize as usize, requested, u64::MAX)?;
            Ok(Self {
                stream,
                raw,
                data,
                chunk,
                max_bytes: d.maxsize as usize,
                requested,
                committed: false,
            })
        })();
        match validated {
            Ok(lease) => Ok(Some(lease)),
            Err(error) => {
                // SAFETY: unsuccessful validation wrote nothing; return the same live lease once.
                unsafe {
                    sys::pw_stream_return_buffer(stream.as_ptr(), raw.as_ptr());
                }
                Err(error)
            }
        }
    }
    pub(super) fn capacity_bytes(&self) -> usize {
        self.max_bytes
    }
    pub(super) fn frames(&self, remaining: u64) -> Result<usize, OutputError> {
        Ok(bounds::region(self.max_bytes, self.requested, remaining)?.0)
    }
    pub(super) fn samples(&mut self, frames: usize) -> Result<&mut [f32], OutputError> {
        let (_, bytes) = bounds::region(self.max_bytes, frames as u64, frames as u64)?;
        // SAFETY: mapped memory is writable/aligned and bytes<=maxsize. Initialize before
        // creating f32 references: native memory may not have initialized Rust values.
        unsafe {
            std::ptr::write_bytes(self.data.as_ptr(), 0, bytes);
        }
        // SAFETY: complete stereo frames, checked isize/byte bounds; all sample bits initialized.
        // Borrow cannot outlive &mut lease and is relinquished before native publication.
        Ok(unsafe { std::slice::from_raw_parts_mut(self.data.as_ptr().cast::<f32>(), bytes / 4) })
    }
    pub(super) fn commit(mut self, frames: usize) -> Result<(), OutputError> {
        let (_, bytes) = bounds::region(self.max_bytes, frames as u64, frames as u64)?;
        // SAFETY: live exclusive native descriptors; samples initialized by samples/fill.
        // Only this region is published, with client-frame pw_buffer.size units.
        unsafe {
            let chunk = self.chunk.as_mut();
            chunk.offset = 0;
            chunk.stride = 8;
            chunk.size = bytes as u32;
            chunk.flags = 0;
            self.raw.as_mut().size = frames as u64;
        }
        // SAFETY: one initialized lease from this live stream; no Rust sample references remain.
        let result =
            unsafe { sys::pw_stream_queue_buffer(self.stream.as_ptr(), self.raw.as_ptr()) };
        if result < 0 {
            return Err(OutputError::QueueBuffer(result));
        }
        self.committed = true;
        Ok(())
    }
}
impl Drop for Lease {
    fn drop(&mut self) {
        if !self.committed {
            // SAFETY: no successful queue occurred, so the unused lease is still ours to return.
            unsafe {
                sys::pw_stream_return_buffer(self.stream.as_ptr(), self.raw.as_ptr());
            }
        }
    }
}
