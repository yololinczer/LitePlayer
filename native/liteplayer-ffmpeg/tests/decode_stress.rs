#![forbid(unsafe_code)]
#[path = "support/decode.rs"]
mod support;
#[cfg(target_os = "linux")]
#[test]
fn thousand_full_aac_decodes_flush_and_release_all_owners() {
    use liteplayer_ffmpeg::{AudioDecoder, InputContext};
    let path = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/ae2.3/stereo.m4a");
    let fd = || std::fs::read_dir("/proc/self/fd").unwrap().count();
    let rss = || {
        std::fs::read_to_string("/proc/self/status")
            .unwrap()
            .lines()
            .find(|l| l.starts_with("VmRSS:"))
            .unwrap()
            .split_whitespace()
            .nth(1)
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    let run = || {
        let mut input = InputContext::open_local(&path).unwrap();
        let audio = input.select_audio().unwrap();
        let mut decoder = AudioDecoder::from_stream(&input, audio).unwrap();
        let stats = support::decode_all(&mut input, &mut decoder, audio).unwrap();
        assert!(stats.eof && stats.frames > 0 && stats.samples > 0);
        stats
    };
    for _ in 0..100 {
        run();
    }
    let fd_before = fd();
    let mut samples = vec![rss()];
    let mut frames = 0;
    let mut decoded_samples = 0;
    for cycle in 1..=1000 {
        let s = run();
        frames += s.frames;
        decoded_samples += s.samples;
        if cycle % 100 == 0 {
            assert_eq!(fd(), fd_before);
            samples.push(rss());
        }
    }
    let fd_after = fd();
    let spread = samples.iter().max().unwrap() - samples.iter().min().unwrap();
    assert_eq!(fd_before, fd_after);
    assert!(spread <= 8192, "unbounded retained RSS: {samples:?}");
    eprintln!(
        "AE23_STRESS {{\"cycles\":1000,\"warmup_cycles\":100,\"frames_decoded\":{frames},\"samples_per_channel\":{decoded_samples},\"crashes\":0,\"panics\":0,\"deadlocks\":0,\"fd_before\":{fd_before},\"fd_after\":{fd_after},\"rss_kib\":{samples:?},\"rss_spread_kib\":{spread}}}"
    );
}
