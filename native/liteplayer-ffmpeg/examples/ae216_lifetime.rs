// Diagnostic example is auto-discovered only when its source is present.
// Production sdist deliberately excludes examples; no explicit manifest target.
#[cfg(feature = "diagnostics")]
mod diagnostic {
    //! Diagnostic-only, bounded-storage ownership/reuse stress; no output/host.
    use liteplayer_core::{DurationKnowledge, MediaPosition};
    use liteplayer_ffmpeg::*;
    fn resource(cycle: usize) {
        let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
        let status = std::fs::read_to_string("/proc/self/status").unwrap();
        let rss = status
            .lines()
            .find(|s| s.starts_with("VmRSS:"))
            .unwrap()
            .split_whitespace()
            .nth(1)
            .unwrap();
        println!(
            "AE216_RESOURCE {{\"cycle\":{cycle},\"fd\":{fd},\"rss_kib\":{rss},\"counts\":{:?}}}",
            source_counters()
        );
    }
    fn descriptor(input: &mut InputContext) -> LocalTimelineDescriptor {
        let index = input.select_audio().unwrap();
        let mut probe = LocalTimelineProbe::new(input.media_info(), index);
        let mut decoder = AudioDecoder::from_stream(input, index).unwrap();
        let mut packet = Packet::new().unwrap();
        let mut frame = DecodedAudioFrame::new().unwrap();
        loop {
            assert_eq!(
                input.read_packet(&mut packet).unwrap(),
                ReadPacket::Available
            );
            if packet.metadata().unwrap().stream_index != index {
                continue;
            }
            probe.observe_packet(packet.metadata().unwrap());
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                if let Some(d) = probe.observe_frame(frame.metadata().unwrap()) {
                    return d;
                }
            }
        }
    }
    pub(super) fn run() {
        let args: Vec<_> = std::env::args_os().collect();
        let mode = &args[1];
        let path = std::path::Path::new(&args[2]);
        resource(0);
        if mode == "opens" {
            for i in 1..=10_000 {
                let input = InputContext::open_local(path).unwrap();
                assert!(input.select_audio().is_ok());
                drop(input);
                if [1, 10, 100, 1000, 2500, 5000, 7500, 10000].contains(&i) {
                    resource(i);
                }
            }
            let n = source_counters();
            assert_eq!(n[0], 10_000);
            assert_eq!(n[0], n[1]);
            assert_eq!(n[2], n[3]);
            assert_eq!(n[10], n[11]);
        } else {
            let mut input = InputContext::open_local(path).unwrap();
            let index = input.select_audio().unwrap();
            let d = descriptor(&mut input);
            let DurationKnowledge::Exact(duration) = d.mapping.duration() else {
                panic!("exact duration required")
            };
            let mut packet = Packet::new().unwrap();
            let mut seed = 216_u64;
            for i in 1..=3000 {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
                let request =
                    MediaPosition::from_nanos(u128::from(seed) % (duration.as_nanos() - 1_000_000))
                        .unwrap();
                input
                    .seek(index, d.mapping, d.mapping.plan(request).unwrap())
                    .unwrap();
                assert_eq!(
                    input.read_packet(&mut packet).unwrap(),
                    ReadPacket::Available
                );
                if [1, 100, 1000, 2000, 3000].contains(&i) {
                    resource(i);
                }
            }
            let n = source_counters();
            assert_eq!(n[0], 1);
            assert_eq!(n[1], 0);
            assert_eq!(n[2], 1);
            assert_eq!(n[3], 0);
            assert_eq!(n[10], 1);
            drop(input);
            resource(3001);
            let n = source_counters();
            assert_eq!(n[0], n[1]);
            assert_eq!(n[2], n[3]);
            assert_eq!(n[10], n[11]);
        }
    }
}

#[cfg(feature = "diagnostics")]
fn main() {
    diagnostic::run()
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
