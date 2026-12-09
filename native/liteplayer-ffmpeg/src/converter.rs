#![forbid(unsafe_code)]
use crate::{DecodedAudioFrame, FfmpegError, SampleFormat, ffi};
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use std::num::NonZeroU32;

/// Conservative supported rate envelope bounds native ratio/filter resources.
pub const MIN_CONVERTER_RATE: u32 = 8000;
pub const MAX_CONVERTER_RATE: u32 = 192000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ConverterInputFormat {
    sample_rate: NonZeroU32,
    sample_format: SampleFormat,
    channel_layout: PcmChannelLayout,
}
impl ConverterInputFormat {
    pub fn new(
        rate: u32,
        format: SampleFormat,
        layout: PcmChannelLayout,
    ) -> Result<Self, FfmpegError> {
        validate_rate(rate)?;
        if matches!(format, SampleFormat::Unknown(_)) {
            return Err(FfmpegError::UnsupportedInputFormat);
        }
        Ok(Self {
            sample_rate: NonZeroU32::new(rate).ok_or(FfmpegError::UnsupportedInputFormat)?,
            sample_format: format,
            channel_layout: layout,
        })
    }
    pub fn from_frame(frame: &DecodedAudioFrame) -> Result<Self, FfmpegError> {
        let info = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
        Self::new(
            info.sample_rate,
            info.sample_format,
            frame.native.canonical_layout()?,
        )
    }
    pub const fn sample_rate(self) -> NonZeroU32 {
        self.sample_rate
    }
    pub const fn sample_format(self) -> SampleFormat {
        self.sample_format
    }
    pub const fn channel_layout(self) -> PcmChannelLayout {
        self.channel_layout
    }
}
fn validate_rate(rate: u32) -> Result<(), FfmpegError> {
    if !(MIN_CONVERTER_RATE..=MAX_CONVERTER_RATE).contains(&rate) {
        Err(FfmpegError::UnsupportedInputFormat)
    } else {
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConverterState {
    AcceptingFrames,
    Flushing,
    Drained,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConvertResult {
    Produced(usize),
    NeedMoreInput,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConverterFlushResult {
    Produced(usize),
    Drained,
}

/// Independent native resampler owner; output is canonical Rust-owned PCM.
/// ```compile_fail
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_ffmpeg::AudioConverter>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_ffmpeg::AudioConverter>();
/// ```
pub struct AudioConverter {
    native: ffi::ResamplerOwner,
    input: ConverterInputFormat,
    output: PcmFormat,
    state: ConverterState,
}
impl AudioConverter {
    pub fn new(input: ConverterInputFormat, output: PcmFormat) -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        validate_rate(output.sample_rate().get())?;
        if input.channel_layout() != output.channel_layout() {
            return Err(FfmpegError::UnsupportedChannelLayout);
        }
        Self::configured(input, output)
    }
    fn configured(input: ConverterInputFormat, output: PcmFormat) -> Result<Self, FfmpegError> {
        Ok(Self {
            native: ffi::ResamplerOwner::new(input, output)?,
            input,
            output,
            state: ConverterState::AcceptingFrames,
        })
    }
    pub fn from_frame(frame: &DecodedAudioFrame, target_rate: u32) -> Result<Self, FfmpegError> {
        let input = ConverterInputFormat::from_frame(frame)?;
        let output = PcmFormat::new(target_rate, input.channel_layout())
            .map_err(|_| FfmpegError::UnsupportedInputFormat)?;
        Self::new(input, output)
    }
    /// Canonical Native output is stereo. Mono uses libswresample's standard
    /// center -> L/R matrix (sqrt(1/2) per channel), pinned by reference tests.
    pub fn for_native_output(frame: &DecodedAudioFrame) -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        let input = ConverterInputFormat::from_frame(frame)?;
        let output = PcmFormat::new(48000, PcmChannelLayout::Stereo)
            .map_err(|_| FfmpegError::UnsupportedInputFormat)?;
        Self::configured(input, output)
    }
    pub const fn input_format(&self) -> ConverterInputFormat {
        self.input
    }
    pub const fn output_format(&self) -> PcmFormat {
        self.output
    }
    pub const fn state(&self) -> ConverterState {
        self.state
    }

    pub fn convert_into(
        &mut self,
        frame: &DecodedAudioFrame,
        output: &mut PcmBlock,
    ) -> Result<ConvertResult, FfmpegError> {
        output.clear();
        if self.state != ConverterState::AcceptingFrames {
            return Err(FfmpegError::InvalidConverterState);
        }
        self.validate_output(output)?;
        let actual = ConverterInputFormat::from_frame(frame).map_err(|error| match error {
            FfmpegError::UnsupportedInputFormat | FfmpegError::UnsupportedChannelLayout => {
                FfmpegError::InputFormatChanged
            }
            other => other,
        })?;
        if actual != self.input {
            return Err(FfmpegError::InputFormatChanged);
        }
        let frames = frame
            .metadata()
            .ok_or(FfmpegError::InvalidFrameMetadata)?
            .nb_samples;
        let capacity = self.native.output_capacity(frames)?;
        output
            .resize_frames(capacity)
            .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        let written = match self
            .native
            .convert(Some(&frame.native), output.samples_mut(), capacity)
        {
            Ok(written) => written,
            Err(error) => {
                output.clear();
                return Err(error);
            }
        };
        output
            .truncate_frames(written)
            .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        Ok(if written == 0 {
            ConvertResult::NeedMoreInput
        } else {
            ConvertResult::Produced(written)
        })
    }
    pub fn flush_into(
        &mut self,
        output: &mut PcmBlock,
    ) -> Result<ConverterFlushResult, FfmpegError> {
        output.clear();
        self.validate_output(output)?;
        if self.state == ConverterState::Drained {
            return Ok(ConverterFlushResult::Drained);
        }
        let capacity = self.native.output_capacity(0)?;
        output
            .resize_frames(capacity)
            .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        // Flush starts only once output capacity is valid; no input may follow.
        self.state = ConverterState::Flushing;
        let written = match self.native.convert(None, output.samples_mut(), capacity) {
            Ok(written) => written,
            Err(error) => {
                output.clear();
                return Err(error);
            }
        };
        output
            .truncate_frames(written)
            .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        if written == 0 {
            self.state = ConverterState::Drained;
            Ok(ConverterFlushResult::Drained)
        } else {
            Ok(ConverterFlushResult::Produced(written))
        }
    }
    fn validate_output(&self, output: &PcmBlock) -> Result<(), FfmpegError> {
        if output.format() != self.output {
            Err(FfmpegError::OutputFormatMismatch)
        } else {
            Ok(())
        }
    }
}
impl std::fmt::Debug for AudioConverter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AudioConverter")
            .field("input", &self.input)
            .field("output", &self.output)
            .field("state", &self.state)
            .finish()
    }
}
