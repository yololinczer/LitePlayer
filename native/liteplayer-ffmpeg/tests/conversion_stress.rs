#![forbid(unsafe_code)]
#[path = "support/pcm.rs"]
mod support;
#[cfg(target_os = "linux")]
#[test]
fn two_thousand_full_conversion_cycles_are_resource_bounded() {
    let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.4");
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
    for name in ["stereo48.m4a", "stereo44.m4a"] {
        for _ in 0..100 {
            support::convert_all(&root.join(name), 48000).unwrap();
        }
    }
    let before = fd();
    let mut samples = vec![rss()];
    let mut frames = [0usize; 2];
    let mut max_capacity = 0;
    for (variant, name) in ["stereo48.m4a", "stereo44.m4a"].into_iter().enumerate() {
        for n in 1..=1000 {
            let s = support::convert_all(&root.join(name), 48000).unwrap();
            assert!(s.decoder_eof && s.converter_drained);
            assert_eq!((s.nan, s.inf), (0, 0));
            frames[variant] += s.output_frames;
            max_capacity = max_capacity.max(s.max_pcm_capacity);
            assert!(s.max_pcm_capacity <= liteplayer_core::MAX_PCM_BLOCK_FRAMES);
            if n % 100 == 0 {
                assert_eq!(fd(), before);
                samples.push(rss());
            }
        }
    }
    let after = fd();
    let spread = samples.iter().max().unwrap() - samples.iter().min().unwrap();
    assert_eq!(before, after);
    assert!(spread <= 8192, "RSS growth: {samples:?}");
    eprintln!(
        "AE24_STRESS {{\"cycles\":2000,\"same_rate_cycles\":1000,\"resampling_cycles\":1000,\"warmup_cycles\":200,\"same_rate_pcm_frames\":{},\"resampled_pcm_frames\":{},\"crashes\":0,\"panics\":0,\"deadlocks\":0,\"fd_before\":{},\"fd_after\":{},\"rss_kib\":{:?},\"rss_spread_kib\":{},\"max_pcm_capacity_frames\":{}}}",
        frames[0], frames[1], before, after, samples, spread, max_capacity
    );
}
