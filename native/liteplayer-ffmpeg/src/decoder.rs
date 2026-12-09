#![forbid(unsafe_code)]
use crate::{
    DecodedAudioFrame, FfmpegError, InputContext, Packet, SampleFormat, StreamIndex, TimeBase, ffi,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AudioCodec {
    Aac,
    Mp3,
    Flac,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DecoderInfo {
    pub codec: AudioCodec,
    pub profile: Option<i32>,
    pub sample_rate: Option<u32>,
    pub channels: Option<u32>,
    pub channel_layout: Option<String>,
    pub sample_format: Option<SampleFormat>,
    pub time_base: Option<TimeBase>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DecoderState {
    AcceptingPackets,
    Flushing,
    Drained,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SendPacketResult {
    Accepted,
    NeedDrain,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReceiveFrameResult {
    FrameReady,
    NeedInput,
    Eof,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FlushResult {
    Started,
    NeedDrain,
    AlreadyFlushing,
    AlreadyDrained,
}

/// Local audio decoder owner, independent of the input after codec parameters are copied.
/// ```compile_fail
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_ffmpeg::AudioDecoder>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_ffmpeg::AudioDecoder>();
/// ```
pub struct AudioDecoder {
    native: ffi::DecoderOwner,
    state: DecoderState,
}

impl AudioDecoder {
    pub fn from_stream(input: &InputContext, index: StreamIndex) -> Result<Self, FfmpegError> {
        Ok(Self {
            native: input.decoder_owner(index)?,
            state: DecoderState::AcceptingPackets,
        })
    }
    pub fn info(&self) -> &DecoderInfo {
        self.native.info()
    }
    pub fn state(&self) -> DecoderState {
        self.state
    }

    /// Accepted input is fully consumed/referenced by FFmpeg; Packet may then be
    /// cleared/dropped. NeedDrain leaves the packet pending for an identical retry.
    pub fn send_packet(&mut self, packet: &Packet) -> Result<SendPacketResult, FfmpegError> {
        if self.state != DecoderState::AcceptingPackets {
            return Err(FfmpegError::InvalidDecoderState);
        }
        self.native.send(&packet.native)
    }

    pub fn receive_frame(
        &mut self,
        frame: &mut DecodedAudioFrame,
    ) -> Result<ReceiveFrameResult, FfmpegError> {
        if self.state == DecoderState::Drained {
            frame.clear();
            return Ok(ReceiveFrameResult::Eof);
        }
        let outcome = self.native.receive(&mut frame.native)?;
        match outcome {
            ReceiveFrameResult::Eof => self.state = DecoderState::Drained,
            // FFmpeg's strict API promises no more input is needed after accepted flush.
            ReceiveFrameResult::NeedInput if self.state == DecoderState::Flushing => {
                return Err(FfmpegError::InvalidDecoderState);
            }
            _ => {}
        }
        Ok(outcome)
    }

    /// Discard old codec references and reopen packet acceptance after a seek,
    /// including after EOF. This is NOT the null-packet natural-EOF drain.
    pub fn flush_after_seek(&mut self) {
        self.native.flush_after_seek();
        self.state = DecoderState::AcceptingPackets;
    }

    /// Begin drain with an explicit null packet. NeedDrain means the null packet
    /// was not accepted: receive queued frames, then retry flush. Repeats are no-ops.
    pub fn flush(&mut self) -> Result<FlushResult, FfmpegError> {
        match self.state {
            DecoderState::Flushing => Ok(FlushResult::AlreadyFlushing),
            DecoderState::Drained => Ok(FlushResult::AlreadyDrained),
            DecoderState::AcceptingPackets => match self.native.flush()? {
                SendPacketResult::Accepted => {
                    self.state = DecoderState::Flushing;
                    Ok(FlushResult::Started)
                }
                SendPacketResult::NeedDrain => Ok(FlushResult::NeedDrain),
            },
        }
    }
}

impl std::fmt::Debug for AudioDecoder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AudioDecoder")
            .field("info", self.info())
            .field("state", &self.state)
            .finish()
    }
}
