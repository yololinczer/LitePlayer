#![forbid(unsafe_code)]
#[path = "support/pcm.rs"]
mod support;
use liteplayer_core::{PcmBlock, PcmChannelLayout as L, PcmFormat};
use liteplayer_ffmpeg::{
    AudioConverter, AudioDecoder, ConverterFlushResult, ConverterInputFormat, ConverterState,
    DecodedAudioFrame, FfmpegError, InputContext, Packet, ReadPacket, ReceiveFrameResult,
    SampleFormat, SendPacketResult,
};
use std::path::PathBuf;
fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/ae2.4")
        .join(name)
}
fn first_frame(name: &str) -> (InputContext, AudioDecoder, DecodedAudioFrame) {
    let mut input = InputContext::open_local(&fixture(name)).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    let mut packet = Packet::new().unwrap();
    let mut frame = DecodedAudioFrame::new().unwrap();
    while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
        assert_eq!(
            decoder.send_packet(&packet).unwrap(),
            SendPacketResult::Accepted
        );
        packet.clear();
        if decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
            return (input, decoder, frame);
        }
    }
    panic!("no fixture frame")
}
#[test]
fn same_rate_preserves_every_decoded_sample_frame_without_padding_trim() {
    let s = support::convert_all(&fixture("stereo48.m4a"), 48000).unwrap();
    // stereo48.m4a is a 0.2 s, 48 kHz lavfi sine (ae2.3/manifest.json): 9600
    // useful samples in 11 AAC packets. The first packet carries Skip Samples
    // 1024 (encoder priming) and the last one, 384 samples long, carries
    // discard_padding 640. FFmpeg 9.1's decoder applies both and yields 10
    // frames (9 x 1024 + 384) = 9600 samples. The former 10240 also counted
    // the 640 padding samples past the source end, as decoded with FFmpeg
    // 8.1.3 when the fixture was made. LitePlayer itself never trims: the
    // converter must pass every decoded frame through unchanged.
    assert_eq!(s.decoder_frames, 10);
    assert_eq!(s.input_sample_frames, 9600);
    // Independent bound against premature trimming: the decoded frames cover
    // the container's declared stream length (duration_ts in 1/48000 units).
    let input = InputContext::open_local(&fixture("stereo48.m4a")).unwrap();
    let stream = &input.media_info().streams[0];
    assert_eq!(
        stream.time_base.map(|t| (t.numerator, t.denominator)),
        Some((1, 48000))
    );
    assert_eq!(stream.duration, Some(s.input_sample_frames as i64));
    assert_eq!(s.output_frames, s.input_sample_frames);
    assert_eq!(s.output_samples, s.output_frames * 2);
    assert_eq!(s.flush_frames, 0);
    assert!(s.decoder_eof && s.converter_drained);
    assert_eq!((s.nan, s.inf), (0, 0));
}
#[test]
fn resampling_ratio_and_flush_are_accounted_in_per_channel_frames() {
    let s = support::convert_all(&fixture("stereo44.m4a"), 48000).unwrap();
    assert_eq!(s.input_format.unwrap().sample_rate().get(), 44100);
    assert!(s.output_frames > 0 && s.decoder_eof && s.converter_drained);
    let error =
        (s.output_frames as i64 * 44100 - s.input_sample_frames as i64 * 48000).unsigned_abs();
    assert!(error <= 44100, "more than one output frame rational error");
    assert_eq!(s.output_frames, s.frames_before_flush + s.flush_frames);
    assert_eq!(s.output_samples, s.output_frames * 2);
    assert_eq!((s.nan, s.inf), (0, 0));
}
#[test]
fn mono_layout_is_preserved_and_surround_is_typed_unsupported() {
    let s = support::convert_all(&fixture("mono48.m4a"), 48000).unwrap();
    assert_eq!(s.input_format.unwrap().channel_layout(), L::Mono);
    assert_eq!(s.output_frames, s.input_sample_frames);
    assert_eq!(s.output_samples, s.output_frames);
    let (_, _, frame) = first_frame("surround.m4a");
    assert!(matches!(
        AudioConverter::from_frame(&frame, 48000),
        Err(FfmpegError::UnsupportedChannelLayout)
    ));
}
#[test]
fn invalid_formats_rates_format_changes_and_output_mismatch_are_typed() {
    assert_eq!(
        ConverterInputFormat::new(0, SampleFormat::F32Planar, L::Stereo),
        Err(FfmpegError::UnsupportedInputFormat)
    );
    assert_eq!(
        ConverterInputFormat::new(48000, SampleFormat::Unknown(9999), L::Stereo),
        Err(FfmpegError::UnsupportedInputFormat)
    );
    assert_eq!(
        ConverterInputFormat::new(u32::MAX, SampleFormat::F32, L::Mono),
        Err(FfmpegError::UnsupportedInputFormat)
    );
    let (_, _, frame) = first_frame("stereo48.m4a");
    let output = PcmFormat::new(48000, L::Stereo).unwrap();
    for input in [
        ConverterInputFormat::new(44100, SampleFormat::F32Planar, L::Stereo).unwrap(),
        ConverterInputFormat::new(48000, SampleFormat::S16Planar, L::Stereo).unwrap(),
    ] {
        let mut converter = AudioConverter::new(input, output).unwrap();
        let mut block = PcmBlock::new(output).unwrap();
        assert_eq!(
            converter.convert_into(&frame, &mut block),
            Err(FfmpegError::InputFormatChanged)
        );
        assert_eq!(block.frames(), 0);
    }
    let input = ConverterInputFormat::from_frame(&frame).unwrap();
    let (_, _, changed_layout) = first_frame("surround.m4a");
    let mut fixed = AudioConverter::new(input, output).unwrap();
    let mut destination = PcmBlock::new(output).unwrap();
    assert_eq!(
        fixed.convert_into(&changed_layout, &mut destination),
        Err(FfmpegError::InputFormatChanged)
    );
    assert!(matches!(
        AudioConverter::new(input, PcmFormat::new(48000, L::Mono).unwrap()),
        Err(FfmpegError::UnsupportedChannelLayout)
    ));
    let mut converter = AudioConverter::from_frame(&frame, 48000).unwrap();
    let mut block = PcmBlock::new(PcmFormat::new(44100, L::Stereo).unwrap()).unwrap();
    assert_eq!(
        converter.convert_into(&frame, &mut block),
        Err(FfmpegError::OutputFormatMismatch)
    );
    let mut block = PcmBlock::new(output).unwrap();
    assert_eq!(
        converter.convert_into(&DecodedAudioFrame::new().unwrap(), &mut block),
        Err(FfmpegError::InvalidFrameMetadata)
    );
}
#[test]
fn insufficient_capacity_rejects_before_consumption_and_flush_is_terminal() {
    let (_, _, frame) = first_frame("stereo48.m4a");
    let mut converter = AudioConverter::from_frame(&frame, 48000).unwrap();
    let mut small = PcmBlock::with_capacity(converter.output_format(), 1).unwrap();
    assert_eq!(
        converter.convert_into(&frame, &mut small),
        Err(FfmpegError::OutputCapacityOverflow)
    );
    assert_eq!(small.frames(), 0);
    let mut block = PcmBlock::new(converter.output_format()).unwrap();
    converter.convert_into(&frame, &mut block).unwrap();
    assert_eq!(block.frames(), frame.metadata().unwrap().nb_samples);
    while converter.flush_into(&mut block).unwrap() != ConverterFlushResult::Drained {}
    assert_eq!(converter.state(), ConverterState::Drained);
    assert_eq!(
        converter.convert_into(&frame, &mut block),
        Err(FfmpegError::InvalidConverterState)
    );
    assert_eq!(
        converter.flush_into(&mut block).unwrap(),
        ConverterFlushResult::Drained
    );
    assert_eq!(block.frames(), 0);
}
#[test]
fn pcm_outlives_all_native_resources_and_buffer_storage_is_reused() {
    for _ in 0..100 {
        let (input, decoder, frame) = first_frame("stereo44.m4a");
        let mut converter = AudioConverter::from_frame(&frame, 48000).unwrap();
        let mut block = PcmBlock::new(converter.output_format()).unwrap();
        converter.convert_into(&frame, &mut block).unwrap();
        let prefix = block.samples()[..4].to_vec();
        let pointer = block.samples().as_ptr();
        let count = block.frames();
        let capacity = block.capacity();
        drop(frame);
        drop(converter);
        drop(decoder);
        drop(input);
        assert_eq!(&block.samples()[..4], prefix);
        assert_eq!(block.frames(), count);
        assert!(block.samples().iter().all(|s| s.is_finite()));
        block.clear();
        block.resize_frames(count).unwrap();
        assert_eq!(block.samples().as_ptr(), pointer);
        assert_eq!(block.capacity(), capacity);
    }
}

#[test]
fn convert_after_flush_start_is_rejected_even_with_delayed_output_remaining() {
    let (_, _, frame) = first_frame("stereo44.m4a");
    let mut converter = AudioConverter::from_frame(&frame, 48000).unwrap();
    let mut block = PcmBlock::new(converter.output_format()).unwrap();
    converter.convert_into(&frame, &mut block).unwrap();
    let first = converter.flush_into(&mut block).unwrap();
    if matches!(first, ConverterFlushResult::Produced(_)) {
        assert_eq!(converter.state(), ConverterState::Flushing);
    }
    assert_eq!(
        converter.convert_into(&frame, &mut block),
        Err(FfmpegError::InvalidConverterState)
    );
    while converter.flush_into(&mut block).unwrap() != ConverterFlushResult::Drained {}
    assert_eq!(
        converter.flush_into(&mut block).unwrap(),
        ConverterFlushResult::Drained
    );
}
