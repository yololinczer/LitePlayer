use super::{native_error, sys, timestamp};
use crate::{AudioFrameInfo, FfmpegError, Operation, SampleFormat, TimeBase};
use std::{ffi::CStr, marker::PhantomData, ptr::NonNull, rc::Rc};

pub(crate) struct FrameOwner {
    pub(super) raw: NonNull<sys::AVFrame>,
    info: Option<AudioFrameInfo>,
    _confined: PhantomData<Rc<()>>,
}

impl FrameOwner {
    pub(crate) fn new() -> Result<Self, FfmpegError> {
        // SAFETY: frame allocation has no prerequisites; null is checked before
        // constructing the unique owner, which frees only real allocated frames.
        let raw = unsafe { sys::av_frame_alloc() };
        Self::from_allocation(raw)
    }
    fn from_allocation(raw: *mut sys::AVFrame) -> Result<Self, FfmpegError> {
        let raw = NonNull::new(raw).ok_or(FfmpegError::FrameAllocation)?;
        #[cfg(test)]
        super::counts::frame_alloc();
        Ok(Self {
            raw,
            info: None,
            _confined: PhantomData,
        })
    }
    pub(crate) fn clear(&mut self) {
        // SAFETY: this uniquely borrowed live frame owns its buffer references;
        // unref accepts an empty frame and resets it without freeing the owner.
        unsafe { sys::av_frame_unref(self.raw.as_ptr()) };
        self.info = None;
    }
    pub(crate) fn metadata(&self) -> Option<&AudioFrameInfo> {
        self.info.as_ref()
    }
    pub(crate) fn reference_range(
        &mut self,
        source: &Self,
        start: usize,
        count: usize,
    ) -> Result<(), FfmpegError> {
        self.clear();
        let info = source.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
        if count == 0
            || start
                .checked_add(count)
                .is_none_or(|end| end > info.nb_samples)
        {
            return Err(FfmpegError::InvalidFrameMetadata);
        }
        // SAFETY: distinct exclusively owned allocated destination and immutable
        // live received source. av_frame_ref retains FFmpeg buffer references;
        // no sample copy or raw pointer escapes, and clear/drop releases them.
        let ret = unsafe { sys::av_frame_ref(self.raw.as_ptr(), source.raw.as_ptr()) };
        if ret < 0 {
            return Err(native_error(Operation::ReceiveFrame, ret));
        }
        let result = (|| {
            self.capture(info.time_base)?;
            self.discard_prefix(start)?;
            self.retain_prefix(count)
        })();
        if result.is_err() {
            self.clear();
        }
        result
    }
    pub(crate) fn discard_prefix(&mut self, samples: usize) -> Result<(), FfmpegError> {
        let info = self
            .info
            .as_ref()
            .ok_or(FfmpegError::InvalidFrameMetadata)?;
        if samples == 0 {
            return Ok(());
        }
        if samples >= info.nb_samples {
            return Err(FfmpegError::InvalidFrameMetadata);
        }
        let planar = info
            .sample_format
            .is_planar()
            .ok_or(FfmpegError::UnsupportedInputFormat)?;
        let planes = if planar { info.channels as usize } else { 1 };
        let offset = samples
            .checked_mul(
                info.sample_format
                    .bytes_per_sample()
                    .ok_or(FfmpegError::UnsupportedInputFormat)?,
            )
            .and_then(|n| n.checked_mul(if planar { 1 } else { info.channels as usize }))
            .ok_or(FfmpegError::InvalidFrameMetadata)?;
        let base = info.time_base;
        // SAFETY: capture proved each full plane lies within its AVBufferRef.
        // samples < nb_samples ensures offsets and remaining samples remain in
        // those live allocations. Only this exclusively owned AVFrame's pointer
        // metadata changes; referenced sample buffers remain immutable. FFmpeg
        // unref frees AVBufferRef owners, not these interior data pointers.
        unsafe {
            let frame = self.raw.as_mut();
            for plane in 0..planes {
                let data = (*frame.extended_data.add(plane)).add(offset);
                *frame.extended_data.add(plane) = data;
                if plane < frame.data.len() {
                    frame.data[plane] = data;
                }
            }
            frame.nb_samples -= samples as i32;
            frame.pts = sys::AV_NOPTS_VALUE;
            frame.duration = 0;
        }
        self.capture(base)
    }
    pub(crate) fn retain_prefix(&mut self, samples: usize) -> Result<(), FfmpegError> {
        let info = self
            .info
            .as_ref()
            .ok_or(FfmpegError::InvalidFrameMetadata)?;
        if samples == 0 || samples > info.nb_samples {
            return Err(FfmpegError::InvalidFrameMetadata);
        }
        let base = info.time_base;
        // SAFETY: exclusively owned validated audio frame; reducing sample count
        // keeps every plane within its already validated buffer bounds.
        unsafe {
            let frame = self.raw.as_mut();
            frame.nb_samples = samples as i32;
            frame.duration = 0;
        }
        self.capture(base)
    }

    /// MP3 demux uses a 1/14112000 clock. Preserve exact decoded sample
    /// coordinates after libavcodec has applied SKIP_SAMPLES; never trim again.
    pub(crate) fn normalize_sample_timestamps(&mut self) -> Result<(), FfmpegError> {
        let info = self
            .info
            .as_ref()
            .ok_or(FfmpegError::InvalidFrameMetadata)?;
        let base = info.time_base.ok_or(FfmpegError::InvalidFrameMetadata)?;
        let rate = info.sample_rate;
        let scale = |v: i64| -> Result<i64, FfmpegError> {
            let n = i128::from(v) * i128::from(base.numerator) * i128::from(rate);
            if base.denominator <= 0 || n % i128::from(base.denominator) != 0 {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
            i64::try_from(n / i128::from(base.denominator))
                .map_err(|_| FfmpegError::InvalidFrameMetadata)
        };
        let pts = info.pts.map(scale).transpose()?;
        let duration = info.duration.map(scale).transpose()?;
        // SAFETY: exclusively owned received frame. Only timestamp metadata is
        // changed; sample buffers and FFmpeg's already-applied skip remain intact.
        unsafe {
            let frame = self.raw.as_mut();
            frame.pts = pts.unwrap_or(sys::AV_NOPTS_VALUE);
            frame.duration = duration.unwrap_or(0);
            frame.time_base = sys::AVRational {
                num: 1,
                den: rate as i32,
            };
        }
        self.capture(Some(TimeBase {
            numerator: 1,
            denominator: rate as i32,
        }))
    }

    pub(crate) fn canonical_layout(
        &self,
    ) -> Result<liteplayer_core::PcmChannelLayout, FfmpegError> {
        super::resample::canonical_layout(self)
    }

    #[cfg(test)]
    pub(super) fn planar_f32_prefix(&self, count: usize) -> Result<Vec<Vec<f32>>, FfmpegError> {
        let info = self.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
        if info.sample_format != SampleFormat::F32Planar || count > 64 || count > info.nb_samples {
            return Err(FfmpegError::UnsupportedInputFormat);
        }
        // SAFETY: capture validated all planar channel pointers and full byte
        // ranges in this received frame. It remains immutably borrowed/live.
        let frame = unsafe { self.raw.as_ref() };
        let mut snapshot = Vec::new();
        for channel in 0..info.channels as usize {
            // SAFETY: validated extended_data has one live plane per channel;
            // count <= nb_samples and <=64. Test-only copies use unaligned reads,
            // never expose pointers/slices or outlive frame-owned buffers.
            let values = unsafe {
                let data = *frame.extended_data.add(channel);
                (0..count)
                    .map(|i| std::ptr::read_unaligned(data.cast::<f32>().add(i)))
                    .collect()
            };
            snapshot.push(values);
        }
        Ok(snapshot)
    }

    pub(super) fn capture(
        &mut self,
        packet_time_base: Option<TimeBase>,
    ) -> Result<(), FfmpegError> {
        // SAFETY: receive succeeded into this uniquely owned, live frame; copied
        // metadata and local native reads cannot outlive its allocation.
        let frame = unsafe { self.raw.as_ref() };
        if frame.sample_rate <= 0
            || frame.nb_samples <= 0
            || frame.format < 0
            || frame.ch_layout.nb_channels <= 0
            || frame.ch_layout.nb_channels > 64
            || frame.extended_data.is_null()
            || frame.linesize[0] <= 0
        {
            return Err(FfmpegError::InvalidFrameMetadata);
        }
        let channels = frame.ch_layout.nb_channels as usize;
        let format = sample_format(frame.format); // AVFrame.format is an integer, not a Rust enum.
        let planes = if format.is_planar() == Some(true) {
            channels
        } else {
            1
        };
        let required = if let Some(bytes) = format.bytes_per_sample() {
            (frame.nb_samples as usize)
                .checked_mul(bytes)
                .and_then(|n| n.checked_mul(if planes == 1 { channels } else { 1 }))
                .ok_or(FfmpegError::InvalidFrameMetadata)?
        } else {
            1
        }; // Unknown future format: prove a buffer exists, never interpret samples.
        if (frame.linesize[0] as usize) < required {
            return Err(FfmpegError::InvalidFrameMetadata);
        }
        for plane in 0..planes {
            // SAFETY: for a received audio frame extended_data has one pointer
            // per planar channel or one packed pointer; channels/format bound it.
            let data = unsafe { *frame.extended_data.add(plane) };
            if data.is_null() {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
            // SAFETY: the live received frame owns reference-counted buffers; this
            // API returns a borrowed buffer for the checked audio plane index.
            let buffer = unsafe { sys::av_frame_get_plane_buffer(self.raw.as_ptr(), plane as i32) };
            let buffer = NonNull::new(buffer).ok_or(FfmpegError::InvalidFrameMetadata)?;
            // SAFETY: the checked buffer reference is owned by this live frame;
            // only allocation bounds are read, never an unchecked sample slice.
            let buffer = unsafe { buffer.as_ref() };
            let start = buffer.data as usize;
            let end = start
                .checked_add(buffer.size)
                .ok_or(FfmpegError::InvalidFrameMetadata)?;
            let data_end = (data as usize)
                .checked_add(required)
                .ok_or(FfmpegError::InvalidFrameMetadata)?;
            if start == 0 || (data as usize) < start || data_end > end {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
        }
        let base = if frame.time_base.num > 0 && frame.time_base.den > 0 {
            Some(TimeBase {
                numerator: frame.time_base.num,
                denominator: frame.time_base.den,
            })
        } else {
            packet_time_base
        };
        self.info = Some(AudioFrameInfo {
            sample_rate: frame.sample_rate as u32,
            sample_format: format,
            channels: channels as u32,
            channel_layout: channel_description(&frame.ch_layout)?,
            nb_samples: frame.nb_samples as usize,
            pts: timestamp(frame.pts),
            duration: (frame.duration > 0).then_some(frame.duration),
            time_base: base,
            data_planes: format.is_planar().map(|_| planes),
            line_size: frame.linesize[0] as usize,
        });
        Ok(())
    }
}

impl Drop for FrameOwner {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: this sole non-Clone owner frees its allocated frame once;
        // av_frame_free unreferences buffers even if decoder/input were dropped.
        unsafe { sys::av_frame_free(&mut raw) };
        #[cfg(test)]
        super::counts::frame_free();
    }
}

pub(super) fn channel_description(layout: &sys::AVChannelLayout) -> Result<String, FfmpegError> {
    // SAFETY: layout belongs to a live initialized context/frame and is borrowed
    // for this call. Validation reads it without transferring ownership.
    if unsafe { sys::av_channel_layout_check(layout) } == 0 {
        return Err(FfmpegError::InvalidFrameMetadata);
    }
    let mut buffer = [0 as std::ffi::c_char; 512];
    // SAFETY: valid borrowed modern layout and exclusive bounded writable buffer;
    // describe writes a NUL-terminated string and reports required length.
    let ret = unsafe { sys::av_channel_layout_describe(layout, buffer.as_mut_ptr(), buffer.len()) };
    if ret < 0 {
        return Err(native_error(Operation::ChannelLayout, ret));
    }
    if ret as usize >= buffer.len() {
        return Err(FfmpegError::InvalidFrameMetadata);
    }
    // SAFETY: successful describe with required length inside buffer terminated it.
    Ok(unsafe { CStr::from_ptr(buffer.as_ptr()) }
        .to_string_lossy()
        .into_owned())
}

pub(super) fn sample_format(raw: i32) -> SampleFormat {
    use sys::AVSampleFormat as N;
    match raw {
        v if v == N::AV_SAMPLE_FMT_U8 as i32 => SampleFormat::U8,
        v if v == N::AV_SAMPLE_FMT_S16 as i32 => SampleFormat::S16,
        v if v == N::AV_SAMPLE_FMT_S32 as i32 => SampleFormat::S32,
        v if v == N::AV_SAMPLE_FMT_FLT as i32 => SampleFormat::F32,
        v if v == N::AV_SAMPLE_FMT_DBL as i32 => SampleFormat::F64,
        v if v == N::AV_SAMPLE_FMT_U8P as i32 => SampleFormat::U8Planar,
        v if v == N::AV_SAMPLE_FMT_S16P as i32 => SampleFormat::S16Planar,
        v if v == N::AV_SAMPLE_FMT_S32P as i32 => SampleFormat::S32Planar,
        v if v == N::AV_SAMPLE_FMT_FLTP as i32 => SampleFormat::F32Planar,
        v if v == N::AV_SAMPLE_FMT_DBLP as i32 => SampleFormat::F64Planar,
        v if v == N::AV_SAMPLE_FMT_S64 as i32 => SampleFormat::S64,
        v if v == N::AV_SAMPLE_FMT_S64P as i32 => SampleFormat::S64Planar,
        v => SampleFormat::Unknown(v),
    }
}

#[cfg(test)]
mod tests {
    #![forbid(unsafe_code)]
    use super::*;
    #[test]
    fn frame_allocation_null_and_repeated_clear_have_deterministic_cleanup() {
        assert!(matches!(
            FrameOwner::from_allocation(std::ptr::null_mut()),
            Err(FfmpegError::FrameAllocation)
        ));
        let before = super::super::counts::snapshot();
        for _ in 0..100 {
            let mut frame = FrameOwner::new().unwrap();
            frame.clear();
            frame.clear();
            assert!(frame.metadata().is_none());
        }
        let after = super::super::counts::snapshot();
        assert_eq!(after[2] - before[2], 100);
        assert_eq!(after[3] - before[3], 100);
    }
    #[test]
    fn unknown_format_is_an_integer_value_without_enum_transmutation() {
        assert_eq!(sample_format(12345), SampleFormat::Unknown(12345));
        assert_eq!(sample_format(-1), SampleFormat::Unknown(-1));
        assert_eq!(sample_format(8), SampleFormat::F32Planar);
        assert_eq!(sample_format(10), SampleFormat::S64);
    }
}
