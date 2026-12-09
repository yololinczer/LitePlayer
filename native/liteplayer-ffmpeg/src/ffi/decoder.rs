use super::{InputOwner, PacketOwner, frame, native_error, sys};
use crate::{
    AudioCodec, DecoderInfo, FfmpegError, Operation, ReceiveFrameResult, SendPacketResult,
    StreamIndex, TimeBase,
};
use std::{ptr::NonNull, rc::Rc};

pub(crate) struct DecoderOwner {
    raw: NonNull<sys::AVCodecContext>,
    source: Rc<()>,
    index: StreamIndex,
    info: DecoderInfo,
}

impl DecoderOwner {
    pub(crate) fn from_input(input: &InputOwner, index: StreamIndex) -> Result<Self, FfmpegError> {
        // SAFETY: input owns a successfully opened live context; this local read
        // never escapes or overlaps a context mutation. Index is checked below.
        let context = unsafe { input.raw.as_ref() };
        if index.0 >= context.nb_streams as usize || context.streams.is_null() {
            return Err(FfmpegError::InvalidMetadata);
        }
        // SAFETY: index is within FFmpeg's nb_streams array, whose parent is
        // borrowed for this entire construction. Non-null children are checked.
        let stream = unsafe { *context.streams.add(index.0) };
        let stream = NonNull::new(stream).ok_or(FfmpegError::InvalidMetadata)?;
        // SAFETY: this checked stream belongs to the borrowed live input. Only
        // construction-local metadata/parameter reads use this reference.
        let stream = unsafe { stream.as_ref() };
        let params = NonNull::new(stream.codecpar).ok_or(FfmpegError::InvalidMetadata)?;
        // SAFETY: FFmpeg owns these parameters through the live stream; copy to
        // the decoder occurs while input is borrowed and no pointer is retained.
        let parameters = unsafe { params.as_ref() };
        if parameters.codec_type != sys::AVMediaType::AVMEDIA_TYPE_AUDIO {
            return Err(FfmpegError::UnsupportedCodec);
        }
        let audio_codec = match parameters.codec_id {
            sys::AVCodecID::AV_CODEC_ID_AAC => AudioCodec::Aac,
            sys::AVCodecID::AV_CODEC_ID_MP3 => AudioCodec::Mp3,
            sys::AVCodecID::AV_CODEC_ID_FLAC => AudioCodec::Flac,
            _ => return Err(FfmpegError::UnsupportedCodec),
        };
        let time_base =
            (stream.time_base.num > 0 && stream.time_base.den > 0).then_some(TimeBase {
                numerator: stream.time_base.num,
                denominator: stream.time_base.den,
            });
        let codec = find_decoder(parameters.codec_id)?;
        // SAFETY: codec is the checked static descriptor returned by FFmpeg;
        // allocation initializes the context, with null handled by the owner gate.
        let raw = unsafe { sys::avcodec_alloc_context3(codec.as_ptr()) };
        let mut owner = Self::from_allocation(raw, Rc::clone(&input.source), index)?;
        // SAFETY: context has a unique owner and parameters belong to the live
        // input. The API copies/reallocates parameter-owned data into context.
        let ret =
            unsafe { sys::avcodec_parameters_to_context(owner.raw.as_ptr(), params.as_ptr()) };
        owner = owner.complete_stage(Operation::CodecParameters, ret)?;
        // SAFETY: owner exclusively owns a freshly initialized, unopened context;
        // set scalar options before open. No native reference is retained afterward.
        unsafe {
            let ctx = owner.raw.as_mut();
            ctx.thread_count = 1;
            ctx.thread_type = 0;
            if let Some(base) = time_base {
                ctx.pkt_timebase = sys::AVRational {
                    num: base.numerator,
                    den: base.denominator,
                };
            }
        }
        // SAFETY: parameters were copied into the exclusively owned context;
        // codec is a static descriptor. Null options request library defaults.
        let ret =
            unsafe { sys::avcodec_open2(owner.raw.as_ptr(), codec.as_ptr(), std::ptr::null_mut()) };
        owner = owner.complete_stage(Operation::DecoderOpen, ret)?;
        // SAFETY: the successfully opened context is exclusively owned; all
        // diagnostic values are copied, and no context/stream borrow escapes.
        let ctx = unsafe { owner.raw.as_ref() };
        owner.info = DecoderInfo {
            codec: audio_codec,
            profile: (ctx.profile >= 0).then_some(ctx.profile),
            sample_rate: (ctx.sample_rate > 0).then_some(ctx.sample_rate as u32),
            channels: (ctx.ch_layout.nb_channels > 0).then_some(ctx.ch_layout.nb_channels as u32),
            channel_layout: if ctx.ch_layout.nb_channels > 0 {
                Some(frame::channel_description(&ctx.ch_layout)?)
            } else {
                None
            },
            sample_format: (ctx.sample_fmt as i32 >= 0)
                .then(|| frame::sample_format(ctx.sample_fmt as i32)),
            time_base,
        };
        Ok(owner)
    }

    fn from_allocation(
        raw: *mut sys::AVCodecContext,
        source: Rc<()>,
        index: StreamIndex,
    ) -> Result<Self, FfmpegError> {
        let raw = NonNull::new(raw).ok_or(FfmpegError::DecoderAllocation)?;
        #[cfg(test)]
        super::counts::codec_alloc();
        #[cfg(feature = "diagnostics")]
        crate::source_diagnostics::decoder_event(0);
        Ok(Self {
            raw,
            source,
            index,
            info: DecoderInfo {
                codec: AudioCodec::Aac,
                profile: None,
                sample_rate: None,
                channels: None,
                channel_layout: None,
                sample_format: None,
                time_base: None,
            },
        })
    }

    fn complete_stage(self, operation: Operation, ret: i32) -> Result<Self, FfmpegError> {
        if ret < 0 {
            Err(native_error(operation, ret))
        } else {
            Ok(self)
        }
    }

    pub(crate) fn info(&self) -> &DecoderInfo {
        &self.info
    }

    pub(crate) fn send(&mut self, packet: &PacketOwner) -> Result<SendPacketResult, FfmpegError> {
        if packet
            .info
            .is_none_or(|p| p.size == 0 || p.stream_index != self.index)
            || packet
                .source
                .as_ref()
                .is_none_or(|s| !Rc::ptr_eq(s, &self.source))
        {
            return Err(FfmpegError::InvalidPacket);
        }
        // SAFETY: this is a live owned packet initialized by av_read_frame;
        // checking data avoids accidentally treating an empty packet as flush.
        let packet_data = unsafe { packet.raw.as_ref().data };
        if packet_data.is_null() {
            return Err(FfmpegError::InvalidPacket);
        }
        // SAFETY: decoder is opened and exclusive; packet is a live read-only
        // FFmpeg-padded/refcounted allocation from the same input/selected stream.
        // FFmpeg references/copies data on acceptance and does not mutate the packet.
        let ret = unsafe { sys::avcodec_send_packet(self.raw.as_ptr(), packet.raw.as_ptr()) };
        send_result(ret)
    }

    pub(crate) fn flush_after_seek(&mut self) {
        // SAFETY: exclusively borrowed successfully opened decoder; FFmpeg
        // discards queued references and resets draining state without freeing it.
        unsafe { sys::avcodec_flush_buffers(self.raw.as_ptr()) };
    }

    pub(crate) fn flush(&mut self) -> Result<SendPacketResult, FfmpegError> {
        // SAFETY: context is opened/exclusive; null is FFmpeg's documented drain
        // signal. The safe decoder facade controls when this operation is allowed.
        let ret = unsafe { sys::avcodec_send_packet(self.raw.as_ptr(), std::ptr::null()) };
        send_result(ret)
    }

    pub(crate) fn receive(
        &mut self,
        frame: &mut frame::FrameOwner,
    ) -> Result<ReceiveFrameResult, FfmpegError> {
        frame.clear();
        // SAFETY: both opened context and allocated frame have exclusive owners;
        // FFmpeg fills a reference-counted frame. No sample/child references escape.
        let ret = unsafe { sys::avcodec_receive_frame(self.raw.as_ptr(), frame.raw.as_ptr()) };
        let result = match receive_result(ret) {
            Ok(result) => result,
            Err(error) => {
                frame.clear();
                return Err(error);
            }
        };
        if result == ReceiveFrameResult::FrameReady
            && let Err(error) = frame.capture(self.info.time_base)
        {
            frame.clear();
            return Err(error);
        }
        if result == ReceiveFrameResult::FrameReady && self.info.codec == AudioCodec::Mp3 {
            frame.normalize_sample_timestamps()?;
        }
        Ok(result)
    }
}

impl Drop for DecoderOwner {
    fn drop(&mut self) {
        let mut raw = self.raw.as_ptr();
        // SAFETY: this sole non-Clone owner frees its allocated context exactly
        // once, including partially initialized construction and buffered data.
        unsafe { sys::avcodec_free_context(&mut raw) };
        #[cfg(test)]
        super::counts::codec_free();
        #[cfg(feature = "diagnostics")]
        crate::source_diagnostics::decoder_event(1);
    }
}

fn find_decoder(codec: sys::AVCodecID) -> Result<NonNull<sys::AVCodec>, FfmpegError> {
    // SAFETY: generated codec ID is valid; lookup returns a library-owned static
    // descriptor, never a caller-owned allocation. Null is checked below.
    let codec = unsafe { sys::avcodec_find_decoder(codec) };
    NonNull::new(codec.cast_mut()).ok_or(FfmpegError::DecoderNotFound)
}

fn again(ret: i32) -> bool {
    ret.checked_neg().is_some_and(|e| {
        std::io::Error::from_raw_os_error(e).kind() == std::io::ErrorKind::WouldBlock
    })
}
fn send_result(ret: i32) -> Result<SendPacketResult, FfmpegError> {
    if ret >= 0 {
        Ok(SendPacketResult::Accepted)
    } else if again(ret) {
        Ok(SendPacketResult::NeedDrain)
    } else {
        Err(native_error(Operation::SendPacket, ret))
    }
}
fn receive_result(ret: i32) -> Result<ReceiveFrameResult, FfmpegError> {
    if ret >= 0 {
        Ok(ReceiveFrameResult::FrameReady)
    } else if ret == sys::AVERROR_EOF {
        Ok(ReceiveFrameResult::Eof)
    } else if again(ret) {
        Ok(ReceiveFrameResult::NeedInput)
    } else {
        Err(native_error(Operation::ReceiveFrame, ret))
    }
}

#[cfg(test)]
mod tests {
    #![forbid(unsafe_code)]
    use super::*;
    use crate::InputContext;
    #[test]
    fn native_outcomes_do_not_conflate_again_eof_or_errors() {
        assert_eq!(send_result(0), Ok(SendPacketResult::Accepted));
        #[cfg(target_os = "linux")]
        {
            assert_eq!(send_result(-11), Ok(SendPacketResult::NeedDrain));
            assert_eq!(receive_result(-11), Ok(ReceiveFrameResult::NeedInput));
        }
        assert_eq!(
            receive_result(sys::AVERROR_EOF),
            Ok(ReceiveFrameResult::Eof)
        );
        assert!(matches!(
            receive_result(sys::AVERROR_INVALIDDATA),
            Err(FfmpegError::Native(_))
        ));
        assert!(matches!(
            send_result(sys::AVERROR_EOF),
            Err(FfmpegError::Native(_))
        ));
    }
    #[test]
    fn decoder_construction_error_branches_free_owned_contexts() {
        let _guard = super::super::INPUT_TEST_LOCK.lock().unwrap();
        assert!(matches!(
            find_decoder(sys::AVCodecID::AV_CODEC_ID_NONE),
            Err(FfmpegError::DecoderNotFound)
        ));
        assert!(matches!(
            DecoderOwner::from_allocation(std::ptr::null_mut(), Rc::new(()), StreamIndex(0)),
            Err(FfmpegError::DecoderAllocation)
        ));
        let before = super::super::counts::snapshot();
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/audio.m4a");
        let input = InputContext::open_local(&path).unwrap();
        for op in [Operation::CodecParameters, Operation::DecoderOpen] {
            for _ in 0..100 {
                // Fault injection exercises the same consumed-owner failure path
                // after real parameter copy/open, without monkeypatching C allocators.
                let owner = input.decoder_owner(input.select_audio().unwrap()).unwrap();
                assert!(matches!(
                    owner.complete_stage(op, sys::AVERROR_INVALIDDATA),
                    Err(FfmpegError::Native(_))
                ));
            }
        }
        let after = super::super::counts::snapshot();
        assert_eq!(after[0] - before[0], 200);
        assert_eq!(after[1] - before[1], 200);
    }
}
