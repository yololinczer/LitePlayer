#![forbid(unsafe_code)]

#[cfg(target_os = "linux")]
#[test]
fn thousand_full_drains_and_thousand_failures_return_to_fd_baseline() {
    use liteplayer_ffmpeg::{InputContext, Packet, ReadPacket};
    use std::path::PathBuf;
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
    let fd_count = || std::fs::read_dir("/proc/self/fd").unwrap().count();
    let rss = || {
        std::fs::read_to_string("/proc/self/status")
            .unwrap()
            .lines()
            .find(|line| line.starts_with("VmRSS:"))
            .unwrap()
            .split_whitespace()
            .nth(1)
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    let drain = || {
        let mut input = InputContext::open_local(&root.join("audio.m4a")).unwrap();
        let audio = input.select_audio().unwrap();
        let mut packet = Packet::new().unwrap();
        let mut packets = 0;
        while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
            assert_eq!(packet.metadata().unwrap().stream_index, audio);
            packets += 1;
            assert!(packets < 100);
        }
        assert!(packets > 0);
        packets
    };
    // Warm allocator/demuxer caches before evaluating the retained RSS trend.
    for _ in 0..100 {
        drain();
    }
    let fd_before = fd_count();
    let mut samples = vec![rss()];
    let mut packet_count = 0;
    for cycle in 1..=1000 {
        packet_count += drain();
        if cycle % 100 == 0 {
            assert_eq!(fd_count(), fd_before);
            samples.push(rss());
        }
    }
    let good_fd_after = fd_count();
    for cycle in 0..1000 {
        let name = ["empty.bin", "random.bin", "truncated.m4a", "missing.m4a"][cycle % 4];
        assert!(InputContext::open_local(&root.join(name)).is_err());
        if cycle % 100 == 99 {
            assert_eq!(fd_count(), fd_before);
            samples.push(rss());
        }
    }
    let fd_after = fd_count();
    let spread = samples.iter().max().unwrap() - samples.iter().min().unwrap();
    // RSS equality is not promised; reject substantial retained growth after warmup.
    assert!(spread <= 8192, "RSS growth exceeds 8 MiB: {samples:?}");
    assert_eq!(fd_before, good_fd_after);
    assert_eq!(fd_before, fd_after);
    eprintln!(
        "AE22_STRESS {{\"valid_cycles\":1000,\"failure_attempts\":1000,\"warmup_cycles\":100,\"packets\":{packet_count},\"crashes\":0,\"panics\":0,\"fd_before\":{fd_before},\"fd_after_valid\":{good_fd_after},\"fd_after\":{fd_after},\"rss_kib\":{samples:?},\"rss_spread_kib\":{spread}}}"
    );
}
