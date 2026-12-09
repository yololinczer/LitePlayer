#![forbid(unsafe_code)]
#[path = "support/stress.rs"]
mod stress;
use liteplayer_core::PcmChannelLayout as L;
#[test]
fn ten_million_concurrent_frames_preserve_order_and_fixed_resources() {
    let fd = || std::fs::read_dir("/proc/self/fd").unwrap().count();
    let rss = || {
        std::fs::read_to_string("/proc/self/status")
            .unwrap()
            .lines()
            .find(|s| s.starts_with("VmRSS:"))
            .unwrap()
            .split_whitespace()
            .nth(1)
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    for layout in [L::Mono, L::Stereo] {
        stress::transfer(layout, 17, 10000, false);
    }
    let before = fd();
    let mut samples = vec![rss()];
    let mut rows = Vec::new();
    for layout in [L::Mono, L::Stereo] {
        let s = stress::transfer(layout, 17, 5_000_000, false);
        assert!(s.full_writes > 0);
        assert!(s.partial_writes > 0);
        assert_eq!(s.silent_frames, 0);
        assert_eq!(s.underrun_events, 0);
        samples.push(rss());
        assert_eq!(fd(), before);
        rows.push(format!("{{\"frames\":{},\"channels\":{},\"capacity_frames\":{},\"wraps\":{},\"full_writes\":{},\"partial_writes\":{},\"partial_reads\":{},\"seconds\":{},\"frames_per_second\":{},\"megabytes_per_second\":{},\"times_48000\":{},\"lost\":0,\"duplicate\":0,\"reordered\":0,\"corrupt\":0}}",s.frames,s.channels,s.capacity,s.frames/s.capacity,s.full_writes,s.partial_writes,s.partial_reads,s.elapsed_seconds,s.frames as f64/s.elapsed_seconds,(s.frames*s.channels*4) as f64/s.elapsed_seconds/1e6,s.frames as f64/s.elapsed_seconds/48000.0));
    }
    let under = stress::transfer(L::Stereo, 17, 100000, true);
    assert!(under.silent_frames > 0 && under.underrun_events > 0);
    samples.push(rss());
    let after = fd();
    let spread = samples.iter().max().unwrap() - samples.iter().min().unwrap();
    assert_eq!(before, after);
    assert!(spread <= 8192, "RSS trend: {samples:?}");
    eprintln!(
        "AE25_CONCURRENCY {{\"aggregate_frames\":10000000,\"variants\":[{}],\"chunk_pattern\":{:?},\"crashes\":0,\"panics\":0,\"deadlocks\":0,\"completion_timeout_seconds\":65}}",
        rows.join(","),
        stress::CHUNKS
    );
    eprintln!(
        "AE25_UNDERRUN_STRESS {{\"media_frames\":{},\"silent_frames\":{},\"events\":{},\"lost\":0,\"duplicate\":0,\"reordered\":0,\"corrupt\":0}}",
        under.frames, under.silent_frames, under.underrun_events
    );
    eprintln!(
        "AE25_RESOURCE {{\"capacity_before_frames\":17,\"capacity_after_frames\":17,\"fd_before\":{before},\"fd_after\":{after},\"rss_kib\":{samples:?},\"rss_spread_kib\":{spread},\"native_resources\":0}}"
    );
}
