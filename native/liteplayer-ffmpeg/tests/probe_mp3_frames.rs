#![forbid(unsafe_code)]
// Temporary diagnostic probe (EOF-AUTO-02): prints every decoded frame's
// format to find mid-stream format changes that break the successor handoff.
use liteplayer_ffmpeg::{
    AudioDecoder, DecodedAudioFrame, FlushResult, InputContext, Packet, ReadPacket,
    ReceiveFrameResult, SendPacketResult,
};
use std::path::PathBuf;
#[test]
fn probe_frame_format_continuity() {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.12");
    for name in ["full441.mp3", "full48.mp3"] {
        let path = std::fs::canonicalize(dir.join(name)).unwrap();
        println!("=== {name}");
        let mut input = InputContext::open_local(&path).unwrap();
        let audio = input.select_audio().unwrap();
        let mut decoder = AudioDecoder::from_stream(&input, audio).unwrap();
        println!(
            "decoder: rate={:?} ch={:?} layout={:?} fmt={:?}",
            decoder.info().sample_rate,
            decoder.info().channels,
            decoder.info().channel_layout,
            decoder.info().sample_format
        );
        let mut packet = Packet::new().unwrap();
        let mut frame = DecodedAudioFrame::new().unwrap();
        let mut frames = 0u64;
        loop {
            match decoder.receive_frame(&mut frame).unwrap() {
                ReceiveFrameResult::FrameReady => {
                    frames += 1;
                    let m = frame.metadata().unwrap();
                    if frames <= 3 {
                        println!(
                            "frame {frames}: rate={} ch={} layout={:?} fmt={:?} nb={} planes={:?}",
                            m.sample_rate, m.channels, m.channel_layout, m.sample_format,
                            m.nb_samples, m.data_planes
                        );
                    }
                    frame.clear();
                    continue;
                }
                ReceiveFrameResult::NeedInput => {}
                other => {
                    println!("unexpected receive: {other:?}");
                    break;
                }
            }
            match input.read_packet(&mut packet).unwrap() {
                ReadPacket::Available if packet.metadata().unwrap().stream_index == audio => {}
                ReadPacket::Available => continue,
                ReadPacket::Eof => {
                    let mut res = decoder.flush().unwrap();
                    while matches!(res, FlushResult::NeedDrain) {
                        match decoder.receive_frame(&mut frame).unwrap() {
                            ReceiveFrameResult::FrameReady => {
                                frames += 1;
                                frame.clear();
                            }
                            ReceiveFrameResult::NeedInput => break,
                            other => {
                                println!("drain receive unexpected: {other:?}");
                                break;
                            }
                        }
                        res = decoder.flush().unwrap();
                    }
                    println!("EOF reached");
                    break;
                }
            }
            let _ = packet.metadata().unwrap().clone();
            let res = decoder.send_packet(&packet).unwrap();
            match res {
                SendPacketResult::Accepted => packet.clear(),
                SendPacketResult::NeedDrain => {
                    // resend same packet after drain, mirroring real input loop
                }
            }
        }
        println!("total frames: {frames}");
    }
}
