#![forbid(unsafe_code)]
#[path = "support/decode.rs"]
mod support;
use liteplayer_ffmpeg::{
    AudioDecoder, DecodedAudioFrame, DecoderState, FfmpegError, FlushResult, InputContext, Packet,
    ReadPacket, ReceiveFrameResult, SampleFormat, SendPacketResult,
};
use std::path::PathBuf;
fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/ae2.3")
        .join(name)
}
fn next_audio(input: &mut InputContext, packet: &mut Packet) {
    let index = input.select_audio().unwrap();
    while input.read_packet(packet).unwrap() == ReadPacket::Available {
        if packet.metadata().unwrap().stream_index == index {
            return;
        }
    }
    panic!("fixture ran out of audio packets");
}
#[test]
fn stereo_aac_full_decode_and_flush_reach_stable_eof() {
    let mut input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let audio = input.select_audio().unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, audio).unwrap();
    assert_eq!(decoder.state(), DecoderState::AcceptingPackets);
    let stats = support::decode_all(&mut input, &mut decoder, audio).unwrap();
    assert!(stats.packets > 0 && stats.frames > 0 && stats.samples > 0 && stats.eof);
    let frame = stats.first_frame.unwrap();
    assert_eq!(frame.sample_rate, 48000);
    assert_eq!(frame.channels, 2);
    assert_eq!(frame.sample_format, SampleFormat::F32Planar);
    assert_eq!(frame.channel_layout, "stereo");
    assert!(frame.nb_samples > 0 && frame.data_planes == Some(2) && frame.line_size > 0);
    // AAC priming/edit lists and final padding can account for one frame at each
    // boundary. Derive tolerance from observed frame size rather than assuming 1024.
    assert!(stats.samples.abs_diff(9600) <= 2 * stats.max_frame_samples);
    assert_eq!(decoder.state(), DecoderState::Drained);
    let mut empty = DecodedAudioFrame::new().unwrap();
    for _ in 0..3 {
        assert_eq!(
            decoder.receive_frame(&mut empty).unwrap(),
            ReceiveFrameResult::Eof
        );
    }
    assert_eq!(decoder.flush().unwrap(), FlushResult::AlreadyDrained);
    assert_eq!(
        decoder.send_packet(&Packet::new().unwrap()),
        Err(FfmpegError::InvalidDecoderState)
    );
}
#[test]
fn mixed_stream_packets_are_filtered_without_treating_video_as_error() {
    let mut input = InputContext::open_local(&fixture("mixed.mkv")).unwrap();
    let audio = input.select_audio().unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, audio).unwrap();
    let stats = support::decode_all(&mut input, &mut decoder, audio).unwrap();
    assert!(stats.skipped > 0 && stats.frames > 0 && stats.eof);
    assert!(stats.samples.abs_diff(9600) <= 2 * stats.max_frame_samples);
}
#[test]
fn non_aac_is_typed_unsupported_and_video_only_stays_no_audio() {
    let input = InputContext::open_local(&fixture("unsupported.wav")).unwrap();
    assert!(matches!(
        AudioDecoder::from_stream(&input, input.select_audio().unwrap()),
        Err(FfmpegError::UnsupportedCodec)
    ));
    let video = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/video.mkv");
    assert_eq!(
        InputContext::open_local(&video).unwrap().select_audio(),
        Err(FfmpegError::NoAudioStream)
    );
}
#[test]
fn receive_before_input_and_actual_send_backpressure_are_distinct() {
    let mut input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    let mut frame = DecodedAudioFrame::new().unwrap();
    assert_eq!(
        decoder.receive_frame(&mut frame).unwrap(),
        ReceiveFrameResult::NeedInput
    );
    assert!(frame.metadata().is_none());
    let mut packet = Packet::new().unwrap();
    let mut need_drain = false;
    for _ in 0..8 {
        next_audio(&mut input, &mut packet);
        let before = packet.metadata().unwrap();
        if decoder.send_packet(&packet).unwrap() == SendPacketResult::NeedDrain {
            need_drain = true;
            assert_eq!(packet.metadata(), Some(before));
            assert_eq!(
                decoder.receive_frame(&mut frame).unwrap(),
                ReceiveFrameResult::FrameReady
            );
            while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {}
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            break;
        }
        packet.clear();
    }
    assert!(need_drain, "expected real native decoder backpressure");
}
#[test]
fn flush_is_explicit_and_idempotent_and_normal_send_is_rejected_after_start() {
    let input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    assert_eq!(decoder.flush().unwrap(), FlushResult::Started);
    assert_eq!(decoder.state(), DecoderState::Flushing);
    assert_eq!(decoder.flush().unwrap(), FlushResult::AlreadyFlushing);
    assert_eq!(
        decoder.send_packet(&Packet::new().unwrap()),
        Err(FfmpegError::InvalidDecoderState)
    );
    let mut frame = DecodedAudioFrame::new().unwrap();
    assert_eq!(
        decoder.receive_frame(&mut frame).unwrap(),
        ReceiveFrameResult::Eof
    );
}
#[test]
fn decoder_does_not_borrow_input_and_frame_can_outlive_decoder() {
    for _ in 0..100 {
        let mut input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
        let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
        let mut packets = Vec::new();
        loop {
            let mut packet = Packet::new().unwrap();
            if input.read_packet(&mut packet).unwrap() == ReadPacket::Eof {
                break;
            }
            packets.push(packet);
            assert!(packets.len() < 32);
        }
        drop(input);
        let mut frame = DecodedAudioFrame::new().unwrap();
        let mut ready = false;
        for packet in packets {
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            drop(packet);
            match decoder.receive_frame(&mut frame).unwrap() {
                ReceiveFrameResult::FrameReady => {
                    ready = true;
                    break;
                }
                ReceiveFrameResult::NeedInput => {}
                ReceiveFrameResult::Eof => panic!("unexpected EOF before flush"),
            }
        }
        assert!(ready);
        let metadata = frame.metadata().unwrap().clone();
        drop(decoder);
        assert_eq!(frame.metadata(), Some(&metadata));
        frame.clear();
        frame.clear();
        assert!(frame.metadata().is_none());
    }
}

#[test]
fn flush_with_queued_output_drains_without_confusing_again_with_eof() {
    let mut input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    let mut packet = Packet::new().unwrap();
    for _ in 0..8 {
        next_audio(&mut input, &mut packet);
        if decoder.send_packet(&packet).unwrap() == SendPacketResult::NeedDrain {
            break;
        }
    }
    let mut frame = DecodedAudioFrame::new().unwrap();
    loop {
        match decoder.flush().unwrap() {
            FlushResult::Started => break,
            FlushResult::NeedDrain => {
                let mut frames = 0;
                while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                    frames += 1;
                }
                assert!(frames > 0);
            }
            other => panic!("unexpected initial flush result: {other:?}"),
        }
    }
    while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {}
    assert_eq!(decoder.state(), DecoderState::Drained);
    assert_eq!(
        decoder.receive_frame(&mut frame).unwrap(),
        ReceiveFrameResult::Eof
    );
}
#[test]
fn accepted_packet_can_be_cleared_and_reused_before_receive() {
    let mut input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    let mut packet = Packet::new().unwrap();
    let mut frame = DecodedAudioFrame::new().unwrap();
    next_audio(&mut input, &mut packet);
    let mut ready = false;
    for _ in 0..8 {
        assert_eq!(
            decoder.send_packet(&packet).unwrap(),
            SendPacketResult::Accepted
        );
        packet.clear();
        next_audio(&mut input, &mut packet);
        match decoder.receive_frame(&mut frame).unwrap() {
            ReceiveFrameResult::FrameReady => {
                ready = true;
                break;
            }
            ReceiveFrameResult::NeedInput => {}
            ReceiveFrameResult::Eof => panic!("unexpected EOF before flush"),
        }
    }
    assert!(ready);
    assert!(frame.metadata().unwrap().nb_samples > 0);
    drop(frame);
    drop(packet);
    drop(decoder);
    drop(input);
}
#[test]
fn empty_foreign_input_and_wrong_stream_packets_are_rejected() {
    let input = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut decoder = AudioDecoder::from_stream(&input, input.select_audio().unwrap()).unwrap();
    assert_eq!(
        decoder.send_packet(&Packet::new().unwrap()),
        Err(FfmpegError::InvalidPacket)
    );
    let mut foreign = InputContext::open_local(&fixture("stereo.m4a")).unwrap();
    let mut packet = Packet::new().unwrap();
    next_audio(&mut foreign, &mut packet);
    assert_eq!(
        decoder.send_packet(&packet),
        Err(FfmpegError::InvalidPacket)
    );
    let mut mixed = InputContext::open_local(&fixture("mixed.mkv")).unwrap();
    let audio = mixed.select_audio().unwrap();
    let mut d = AudioDecoder::from_stream(&mixed, audio).unwrap();
    let mut found = false;
    while mixed.read_packet(&mut packet).unwrap() == ReadPacket::Available {
        if packet.metadata().unwrap().stream_index != audio {
            found = true;
            assert_eq!(d.send_packet(&packet), Err(FfmpegError::InvalidPacket));
            break;
        }
    }
    assert!(found);
}
#[test]
fn corrupted_encoded_payload_and_truncated_container_never_panic() {
    assert!(InputContext::open_local(&fixture("truncated.m4a")).is_err());
    match InputContext::open_local(&fixture("corrupt.m4a")) {
        Err(FfmpegError::Native(_)) => {}
        Err(other) => panic!("unexpected corrupt-input category: {other:?}"),
        Ok(mut input) => {
            let audio = input.select_audio().unwrap();
            let mut decoder = AudioDecoder::from_stream(&input, audio).unwrap();
            match support::decode_all(&mut input, &mut decoder, audio) {
                Err(FfmpegError::Native(_)) => {}
                Ok(stats) => assert!(stats.eof), // concealment is a valid native behavior
                Err(other) => panic!("unexpected decode failure: {other:?}"),
            }
        }
    }
}
