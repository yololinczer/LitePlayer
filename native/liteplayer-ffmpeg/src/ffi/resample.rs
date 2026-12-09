use super::{FrameOwner, native_error, sys};
use crate::{ConverterInputFormat, FfmpegError, Operation, SampleFormat};
use liteplayer_core::{MAX_PCM_BLOCK_FRAMES, PcmChannelLayout, PcmFormat};
use std::{marker::PhantomData, ptr::NonNull, rc::Rc};

struct LayoutOwner {
    raw: sys::AVChannelLayout,
}
impl LayoutOwner {
    fn new(layout: PcmChannelLayout) -> Self {
        let mut owner = Self {
            raw: sys::AVChannelLayout {
                order: sys::AVChannelOrder::AV_CHANNEL_ORDER_UNSPEC,
                nb_channels: 0,
                u: sys::AVChannelLayout__bindgen_ty_1 { mask: 0 },
                opaque: std::ptr::null_mut(),
            },
        };
        // SAFETY: raw is initialized empty; mono/stereo default creates a valid
        // modern layout. Unique LayoutOwner calls uninit on every exit path.
        unsafe { sys::av_channel_layout_default(&mut owner.raw, layout.channels() as i32) };
        owner
    }
}
impl Drop for LayoutOwner {
    fn drop(&mut self) {
        // SAFETY: this unique layout was initialized once; uninit frees its map
        // if present and resets it. No native child reference escapes its scope.
        unsafe { sys::av_channel_layout_uninit(&mut self.raw) };
    }
}

pub(super) fn canonical_layout(frame: &FrameOwner) -> Result<PcmChannelLayout, FfmpegError> {
    let info = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
    let candidate = match info.channels {
        1 => PcmChannelLayout::Mono,
        2 => PcmChannelLayout::Stereo,
        _ => return Err(FfmpegError::UnsupportedChannelLayout),
    };
    let expected = LayoutOwner::new(candidate);
    // SAFETY: the received frame has a checked valid layout; expected is a live
    // owned modern mono/stereo layout. Both are borrowed only during comparison.
    let actual = unsafe { &frame.raw.as_ref().ch_layout };
    // SAFETY: both initialized layouts remain live; comparison reads and does
    // not retain/transfer either layout. Unknown ordering cannot silently downmix.
    let comparison = unsafe { sys::av_channel_layout_compare(actual, &expected.raw) };
    if comparison == 0 {
        Ok(candidate)
    } else {
        Err(FfmpegError::UnsupportedChannelLayout)
    }
}

pub(crate) struct ResamplerOwner {
    raw: NonNull<sys::SwrContext>,
    channels: usize,
    _confined: PhantomData<Rc<()>>,
}
impl ResamplerOwner {
    pub(crate) fn new(input: ConverterInputFormat, output: PcmFormat) -> Result<Self, FfmpegError> {
        let layout = LayoutOwner::new(input.channel_layout());
        let output_layout = LayoutOwner::new(output.channel_layout());
        let mut raw = std::ptr::null_mut();
        let format = native_format(input.sample_format())?;
        // SAFETY: null slot requests allocation; live owned input/output layout
        // (explicit output matrix) is copied by opts2. Rates were bounded/validated.
        // On failure FFmpeg frees the context and sets raw null, before ownership.
        let ret = unsafe {
            sys::swr_alloc_set_opts2(
                &mut raw,
                &output_layout.raw,
                sys::AVSampleFormat::AV_SAMPLE_FMT_FLT,
                output.sample_rate().get() as i32,
                &layout.raw,
                format,
                input.sample_rate().get() as i32,
                0,
                std::ptr::null_mut(),
            )
        };
        if ret < 0 {
            return Err(native_error(Operation::ResamplerConfigure, ret));
        }
        let owner = Self::from_allocation(raw, output.channels())?;
        // SAFETY: sole owner guards configured context; native defaults initialize
        // the resampler. Every init error drops owner and frees partial state.
        let ret = unsafe { sys::swr_init(owner.raw.as_ptr()) };
        owner.complete_init(ret)
    }
    fn from_allocation(raw: *mut sys::SwrContext, channels: usize) -> Result<Self, FfmpegError> {
        let raw = NonNull::new(raw).ok_or(FfmpegError::ResamplerAllocation)?;
        #[cfg(test)]
        super::counts::resampler_alloc();
        Ok(Self {
            raw,
            channels,
            _confined: PhantomData,
        })
    }
    fn complete_init(self, ret: i32) -> Result<Self, FfmpegError> {
        if ret < 0 {
            Err(native_error(Operation::ResamplerInit, ret))
        } else {
            Ok(self)
        }
    }
    pub(crate) fn output_capacity(&self, input_frames: usize) -> Result<usize, FfmpegError> {
        if input_frames > MAX_PCM_BLOCK_FRAMES {
            return Err(FfmpegError::OutputCapacityOverflow);
        }
        let input_count =
            i32::try_from(input_frames).map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        // SAFETY: live initialized confined context, valid per-channel frame
        // count; this documented upper bound includes delay/rate conversion.
        // No native state-changing call occurs before the following conversion.
        let upper = unsafe { sys::swr_get_out_samples(self.raw.as_ptr(), input_count) };
        checked_output_capacity(upper)
    }
    pub(crate) fn convert(
        &mut self,
        input: Option<&FrameOwner>,
        output: &mut [f32],
        capacity_frames: usize,
    ) -> Result<usize, FfmpegError> {
        let samples = capacity_frames
            .checked_mul(self.channels)
            .ok_or(FfmpegError::OutputCapacityOverflow)?;
        let _bytes = samples
            .checked_mul(std::mem::size_of::<f32>())
            .ok_or(FfmpegError::OutputCapacityOverflow)?;
        if capacity_frames == 0 || capacity_frames > MAX_PCM_BLOCK_FRAMES || output.len() != samples
        {
            return Err(FfmpegError::OutputCapacityOverflow);
        }
        let (data, count) = if let Some(frame) = input {
            let info = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
            let count =
                i32::try_from(info.nb_samples).map_err(|_| FfmpegError::OutputCapacityOverflow)?;
            if info.nb_samples > MAX_PCM_BLOCK_FRAMES {
                return Err(FfmpegError::OutputCapacityOverflow);
            }
            // SAFETY: received frame metadata validated every known plane/buffer
            // bound; its borrowed immutable data remains live through swr_convert.
            let data = unsafe { frame.raw.as_ref().extended_data };
            (data.cast::<*const u8>(), count)
        } else {
            (std::ptr::null_mut(), 0)
        };
        let out = [output.as_mut_ptr().cast::<u8>()];
        // SAFETY: unique initialized Rust f32 slice has capacity_frames*channels
        // samples. FLT is packed, so one aligned output plane is sufficient.
        // Counts are per-channel frames, NOT total f32 samples. Live validated
        // input planes are borrowed only for this synchronous call; null/zero
        // input drains native delay. No pointers or borrowed data escape.
        let ret = unsafe {
            sys::swr_convert(
                self.raw.as_ptr(),
                out.as_ptr(),
                capacity_frames as i32,
                data,
                count,
            )
        };
        if ret < 0 {
            return Err(native_error(
                if input.is_some() {
                    Operation::Convert
                } else {
                    Operation::Flush
                },
                ret,
            ));
        }
        let written = ret as usize;
        if written > capacity_frames {
            return Err(FfmpegError::OutputCapacityOverflow);
        }
        Ok(written)
    }
}
impl Drop for ResamplerOwner {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: unique non-Clone context owner frees allocation/delay buffers
        // exactly once. Rust-owned output samples are independent of this context.
        unsafe { sys::swr_free(&mut raw) };
        #[cfg(test)]
        super::counts::resampler_free();
    }
}
fn checked_output_capacity(bound: i32) -> Result<usize, FfmpegError> {
    if bound < 0 {
        return Err(native_error(Operation::OutputCapacity, bound));
    }
    let frames = (bound as usize).max(1); // Permit a final zero-output flush call.
    if frames > MAX_PCM_BLOCK_FRAMES {
        Err(FfmpegError::OutputCapacityOverflow)
    } else {
        Ok(frames)
    }
}
fn native_format(format: SampleFormat) -> Result<sys::AVSampleFormat, FfmpegError> {
    use sys::AVSampleFormat as N;
    Ok(match format {
        SampleFormat::U8 => N::AV_SAMPLE_FMT_U8,
        SampleFormat::S16 => N::AV_SAMPLE_FMT_S16,
        SampleFormat::S32 => N::AV_SAMPLE_FMT_S32,
        SampleFormat::F32 => N::AV_SAMPLE_FMT_FLT,
        SampleFormat::F64 => N::AV_SAMPLE_FMT_DBL,
        SampleFormat::S64 => N::AV_SAMPLE_FMT_S64,
        SampleFormat::U8Planar => N::AV_SAMPLE_FMT_U8P,
        SampleFormat::S16Planar => N::AV_SAMPLE_FMT_S16P,
        SampleFormat::S32Planar => N::AV_SAMPLE_FMT_S32P,
        SampleFormat::F32Planar => N::AV_SAMPLE_FMT_FLTP,
        SampleFormat::F64Planar => N::AV_SAMPLE_FMT_DBLP,
        SampleFormat::S64Planar => N::AV_SAMPLE_FMT_S64P,
        SampleFormat::Unknown(_) => return Err(FfmpegError::UnsupportedInputFormat),
    })
}

#[cfg(test)]
mod tests {
    #![forbid(unsafe_code)]
    use super::*;
    use crate::{
        AudioConverter, AudioDecoder, DecodedAudioFrame, InputContext, Packet, ReadPacket,
        ReceiveFrameResult, SendPacketResult,
    };
    use liteplayer_core::PcmBlock;
    fn first_frame(name: &str) -> DecodedAudioFrame {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/ae2.4")
            .join(name);
        let mut input = InputContext::open_local(&path).unwrap();
        let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
        let mut frame = DecodedAudioFrame::new().unwrap();
        let mut packet = Packet::new().unwrap();
        while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            packet.clear();
            if decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                return frame;
            }
        }
        panic!("fixture has no frame")
    }
    #[test]
    fn native_planar_interleave_oracle_and_output_guard_regions_are_exact() {
        let _guard = super::super::INPUT_TEST_LOCK.lock().unwrap();
        let frame = first_frame("asymmetric48.m4a");
        let prefix = frame.native.planar_f32_prefix(64).unwrap();
        assert!(
            prefix[0]
                .iter()
                .zip(&prefix[1])
                .any(|(l, r)| (l - r).abs() > 0.00001)
        );
        let mut converter = AudioConverter::from_frame(&frame, 48000).unwrap();
        let mut block = PcmBlock::new(converter.output_format()).unwrap();
        converter.convert_into(&frame, &mut block).unwrap();
        assert_eq!(block.frames(), frame.metadata().unwrap().nb_samples);
        let mut evidence = Vec::new();
        for i in 0..64 {
            for (channel, plane) in prefix.iter().enumerate() {
                assert!((block.samples()[i * 2 + channel] - plane[i]).abs() <= 0.000001);
            }
            if i < 4 {
                evidence.push([
                    prefix[0][i],
                    prefix[1][i],
                    block.samples()[i * 2],
                    block.samples()[i * 2 + 1],
                ]);
            }
        }
        eprintln!("AE24_INTERLEAVE {evidence:?}");
        for name in ["asymmetric48.m4a", "stereo44.m4a"] {
            let frame = first_frame(name);
            let input = ConverterInputFormat::from_frame(&frame).unwrap();
            let output = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
            let mut owner = ResamplerOwner::new(input, output).unwrap();
            let mut input_frame = Some(&frame.native);
            loop {
                let capacity = owner
                    .output_capacity(if input_frame.is_some() {
                        frame.metadata().unwrap().nb_samples
                    } else {
                        0
                    })
                    .unwrap();
                let count = capacity * 2;
                let mut guarded = vec![12345.0; count + 4];
                let written = owner
                    .convert(input_frame, &mut guarded[2..count + 2], capacity)
                    .unwrap();
                assert_eq!(&guarded[..2], &[12345.0; 2]);
                assert_eq!(&guarded[count + 2..], &[12345.0; 2]);
                if input_frame.is_none() && written == 0 {
                    break;
                }
                input_frame = None;
            }
        }
    }
    #[test]
    fn resampler_init_error_owner_cleanup_and_capacity_classification() {
        assert!(matches!(
            ResamplerOwner::from_allocation(std::ptr::null_mut(), 2),
            Err(FfmpegError::ResamplerAllocation)
        ));
        let input =
            ConverterInputFormat::new(44100, SampleFormat::F32Planar, PcmChannelLayout::Stereo)
                .unwrap();
        let output = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let before = super::super::counts::snapshot();
        for _ in 0..100 {
            let owner = ResamplerOwner::new(input, output).unwrap();
            // Fault injection after real successful init, through the same
            // consumed-owner error path. No allocator/native API monkeypatch.
            assert!(owner.complete_init(sys::AVERROR_INVALIDDATA).is_err());
        }
        let after = super::super::counts::snapshot();
        assert_eq!(after[4] - before[4], 100);
        assert_eq!(after[5] - before[5], 100);
        assert_eq!(
            checked_output_capacity(i32::MAX),
            Err(FfmpegError::OutputCapacityOverflow)
        );
        assert_eq!(checked_output_capacity(0), Ok(1));
        assert!(matches!(
            native_format(SampleFormat::Unknown(10000)),
            Err(FfmpegError::UnsupportedInputFormat)
        ));
        let owner = ResamplerOwner::new(input, output).unwrap();
        assert_eq!(
            owner.output_capacity(usize::MAX),
            Err(FfmpegError::OutputCapacityOverflow)
        );
    }
}
