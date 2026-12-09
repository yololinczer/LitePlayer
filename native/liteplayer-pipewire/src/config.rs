#![forbid(unsafe_code)]
use crate::OutputError;
use liteplayer_core::{PcmChannelLayout, PcmFormat};
#[derive(Clone, Copy, Debug)]
pub struct OutputConfig {
    format: PcmFormat,
}
impl OutputConfig {
    pub fn new(format: PcmFormat) -> Result<Self, OutputError> {
        if format.sample_rate().get() != 48000
            || format.channel_layout() != PcmChannelLayout::Stereo
        {
            return Err(OutputError::UnsupportedOutputFormat);
        }
        Ok(Self { format })
    }
    pub const fn format(self) -> PcmFormat {
        self.format
    }
}
/// Finite budget, not an EOF signal inferred from an empty ring.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BatchSpec {
    /// Exactly this many accepted output frames, including zero-filled underruns.
    OutputFrames(u64),
    /// Stop immediately after this many media frames; bound all media+silence.
    MediaFrames {
        media_frames: u64,
        max_output_frames: u64,
    },
}
impl BatchSpec {
    pub(crate) fn validate(self) -> Result<(), OutputError> {
        match self {
            Self::OutputFrames(n) if n > 0 => Ok(()),
            Self::MediaFrames {
                media_frames,
                max_output_frames,
            } if media_frames > 0 && max_output_frames >= media_frames => Ok(()),
            _ => Err(OutputError::InvalidBatch),
        }
    }
    pub(crate) fn remaining(self, output: u64, media: u64) -> Result<u64, OutputError> {
        match self {
            Self::OutputFrames(n) => n.checked_sub(output).ok_or(OutputError::FrameOverflow),
            Self::MediaFrames {
                media_frames,
                max_output_frames,
            } => {
                let media_left = media_frames
                    .checked_sub(media)
                    .ok_or(OutputError::FrameOverflow)?;
                if media_left == 0 {
                    return Ok(0);
                }
                let output_left = max_output_frames
                    .checked_sub(output)
                    .ok_or(OutputError::FrameOverflow)?;
                if output_left == 0 {
                    return Err(OutputError::OutputBudgetExhausted);
                }
                Ok(media_left.min(output_left))
            }
        }
    }
}
