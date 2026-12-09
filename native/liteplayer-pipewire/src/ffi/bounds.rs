#![forbid(unsafe_code)]
use crate::OutputError;
pub(super) fn region(
    max_bytes: usize,
    requested: u64,
    remaining: u64,
) -> Result<(usize, usize), OutputError> {
    if max_bytes == 0 || max_bytes > isize::MAX as usize || !max_bytes.is_multiple_of(8) {
        return Err(OutputError::InvalidBufferCapacity);
    }
    let capacity = max_bytes / 8;
    let suggestion = if requested == 0 {
        capacity as u64
    } else {
        requested
    };
    let frames = usize::try_from((capacity as u64).min(suggestion).min(remaining))
        .map_err(|_| OutputError::FrameOverflow)?;
    if frames == 0 {
        return Err(OutputError::InvalidBufferCapacity);
    }
    let samples = frames.checked_mul(2).ok_or(OutputError::FrameOverflow)?;
    let bytes = samples
        .checked_mul(size_of::<f32>())
        .ok_or(OutputError::FrameOverflow)?;
    if bytes > max_bytes || bytes > u32::MAX as usize {
        return Err(OutputError::InvalidBufferCapacity);
    }
    Ok((frames, bytes))
}
