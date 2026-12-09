#![forbid(unsafe_code)]
use liteplayer_core::PcmBlock;
use liteplayer_ffmpeg::{
    AudioConverter, AudioDecoder, ConverterFlushResult, ConverterInputFormat, DecodedAudioFrame,
    FfmpegError, FlushResult, InputContext, Packet, ReadPacket, ReceiveFrameResult,
    SendPacketResult,
};
use std::path::Path;

#[derive(Debug, Default)]
pub struct PcmStats {
    pub decoder_frames: usize,
    pub input_sample_frames: usize,
    pub input_format: Option<ConverterInputFormat>,
    pub output_frames: usize,
    pub output_samples: usize,
    pub frames_before_flush: usize,
    pub flush_frames: usize,
    pub decoder_eof: bool,
    pub converter_drained: bool,
    pub nan: usize,
    pub inf: usize,
    pub peak: f32,
    pub max_pcm_capacity: usize,
    pub max_produced_block_frames: usize,
    pub first_samples: Vec<f32>,
}
struct Pipeline {
    decoder: AudioDecoder,
    frame: DecodedAudioFrame,
    converter: Option<AudioConverter>,
    block: Option<PcmBlock>,
    stats: PcmStats,
    target_rate: u32,
}
impl Pipeline {
    fn receive(&mut self) -> Result<ReceiveFrameResult, FfmpegError> {
        loop {
            let outcome = self.decoder.receive_frame(&mut self.frame)?;
            if outcome != ReceiveFrameResult::FrameReady {
                return Ok(outcome);
            }
            if self.converter.is_none() {
                let converter = AudioConverter::from_frame(&self.frame, self.target_rate)?;
                self.stats.input_format = Some(converter.input_format());
                self.block = Some(
                    PcmBlock::new(converter.output_format())
                        .map_err(|_| FfmpegError::OutputCapacityOverflow)?,
                );
                self.converter = Some(converter);
            }
            self.stats.decoder_frames += 1;
            self.stats.input_sample_frames += self
                .frame
                .metadata()
                .ok_or(FfmpegError::InvalidFrameMetadata)?
                .nb_samples;
            let block = self
                .block
                .as_mut()
                .ok_or(FfmpegError::InvalidConverterState)?;
            self.converter
                .as_mut()
                .ok_or(FfmpegError::InvalidConverterState)?
                .convert_into(&self.frame, block)?;
            observe(&mut self.stats, block);
        }
    }
}
// Full sample scans are diagnostic/test-only, never in production converter code.
fn observe(stats: &mut PcmStats, block: &PcmBlock) {
    stats.output_frames += block.frames();
    stats.output_samples += block.samples().len();
    stats.max_pcm_capacity = stats.max_pcm_capacity.max(block.capacity());
    stats.max_produced_block_frames = stats.max_produced_block_frames.max(block.frames());
    for value in block.samples() {
        stats.nan += usize::from(value.is_nan());
        stats.inf += usize::from(value.is_infinite());
        stats.peak = stats.peak.max(value.abs());
    }
    if stats.first_samples.is_empty() && !block.samples().is_empty() {
        stats.first_samples.extend(block.samples().iter().take(8));
    }
}
pub fn convert_all(path: &Path, target_rate: u32) -> Result<PcmStats, FfmpegError> {
    let mut input = InputContext::open_local(path)?;
    let index = input.select_audio()?;
    let mut pipeline = Pipeline {
        decoder: AudioDecoder::from_stream(&input, index)?,
        frame: DecodedAudioFrame::new()?,
        converter: None,
        block: None,
        stats: PcmStats::default(),
        target_rate,
    };
    let mut packet = Packet::new()?;
    while input.read_packet(&mut packet)? == ReadPacket::Available {
        if packet
            .metadata()
            .ok_or(FfmpegError::InvalidPacket)?
            .stream_index
            != index
        {
            continue;
        }
        loop {
            match pipeline.decoder.send_packet(&packet)? {
                SendPacketResult::Accepted => {
                    packet.clear();
                    break;
                }
                SendPacketResult::NeedDrain => {
                    let before = pipeline.stats.decoder_frames;
                    if pipeline.receive()? != ReceiveFrameResult::NeedInput
                        || before == pipeline.stats.decoder_frames
                    {
                        return Err(FfmpegError::InvalidDecoderState);
                    }
                }
            }
        }
        if pipeline.receive()? != ReceiveFrameResult::NeedInput {
            return Err(FfmpegError::InvalidDecoderState);
        }
    }
    loop {
        match pipeline.decoder.flush()? {
            FlushResult::Started => break,
            FlushResult::NeedDrain => {
                let before = pipeline.stats.decoder_frames;
                if pipeline.receive()? != ReceiveFrameResult::NeedInput
                    || before == pipeline.stats.decoder_frames
                {
                    return Err(FfmpegError::InvalidDecoderState);
                }
            }
            _ => return Err(FfmpegError::InvalidDecoderState),
        }
    }
    if pipeline.receive()? != ReceiveFrameResult::Eof {
        return Err(FfmpegError::InvalidDecoderState);
    }
    pipeline.stats.decoder_eof = true;
    pipeline.stats.frames_before_flush = pipeline.stats.output_frames;
    let converter = pipeline
        .converter
        .as_mut()
        .ok_or(FfmpegError::InvalidConverterState)?;
    let block = pipeline
        .block
        .as_mut()
        .ok_or(FfmpegError::InvalidConverterState)?;
    while let ConverterFlushResult::Produced(_) = converter.flush_into(block)? {
        observe(&mut pipeline.stats, block);
    }
    for _ in 0..2 {
        if converter.flush_into(block)? != ConverterFlushResult::Drained
            || !block.samples().is_empty()
        {
            return Err(FfmpegError::InvalidConverterState);
        }
    }
    pipeline.stats.flush_frames = pipeline.stats.output_frames - pipeline.stats.frames_before_flush;
    pipeline.stats.converter_drained = true;
    Ok(pipeline.stats)
}
