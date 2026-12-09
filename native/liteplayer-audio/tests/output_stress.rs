#![forbid(unsafe_code)]
use liteplayer_audio::{OutputConsumptionModel, OutputSubmission};
use liteplayer_core::{PcmChannelLayout, PcmFormat};
use std::{collections::VecDeque, time::Instant};

/// Independent test oracle expands accepted output into individual media/silence
/// labels. Submission end markers track FIFO records without the model's split logic.
struct Oracle {
    labels: VecDeque<bool>,
    ends: VecDeque<u64>,
    submitted: u64,
    consumed: u64,
    media: u64,
    silent: u64,
}
impl Oracle {
    fn new() -> Self {
        Self {
            labels: VecDeque::with_capacity(128),
            ends: VecDeque::with_capacity(8),
            submitted: 0,
            consumed: 0,
            media: 0,
            silent: 0,
        }
    }
    fn submit(&mut self, media: u64, silent: u64) {
        self.labels
            .extend(std::iter::repeat_n(true, media as usize));
        self.labels
            .extend(std::iter::repeat_n(false, silent as usize));
        self.submitted += media + silent;
        self.ends.push_back(self.submitted);
    }
    fn confirm(&mut self, frames: u64) -> (u64, u64) {
        let (mut media, mut silent) = (0, 0);
        for _ in 0..frames {
            if self.labels.pop_front().unwrap() {
                media += 1
            } else {
                silent += 1
            }
        }
        self.consumed += frames;
        self.media += media;
        self.silent += silent;
        while self.ends.front().is_some_and(|end| *end <= self.consumed) {
            self.ends.pop_front();
        }
        (media, silent)
    }
    fn check(&self, model: &OutputConsumptionModel) {
        let s = model.snapshot();
        assert_eq!(s.submitted_frames_total, self.submitted);
        assert_eq!(s.consumed_frames_total, self.consumed);
        assert_eq!(s.media_frames_consumed, self.media);
        assert_eq!(s.silent_frames_consumed, self.silent);
        assert_eq!(s.outstanding_frames, self.labels.len() as u64);
        assert_eq!(s.pending_submissions, self.ends.len());
        assert_eq!(s.clock.consumed_frames(), self.consumed);
        assert!(s.clock.consumed_frames() <= self.submitted);
        assert_eq!(
            s.consumed_frames_total,
            s.media_frames_consumed + s.silent_frames_consumed
        );
        assert_eq!(
            s.submitted_frames_total,
            s.consumed_frames_total + s.outstanding_frames
        );
    }
}
fn run(cap: usize, operations: u64) -> String {
    let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let mut model = OutputConsumptionModel::new(f, cap).unwrap();
    let mut oracle = Oracle::new();
    let patterns = [(3, 0), (0, 5), (3, 2), (7, 1), (1, 9)];
    let chunks = [1, 2, 3, 7, 31, 64];
    let (mut submissions, mut confirmations, mut partial, mut crossing) = (0u64, 0u64, 0u64, 0u64);
    let started = Instant::now();
    for step in 0..operations {
        if oracle.ends.len() < cap && (step % 17 < 12 || oracle.labels.is_empty()) {
            let (media, silent) = patterns[submissions as usize % patterns.len()];
            model
                .record_submission(OutputSubmission::new(media, silent).unwrap())
                .unwrap();
            oracle.submit(media, silent);
            submissions += 1;
        } else {
            let frames = (chunks[confirmations as usize % chunks.len()] as u64)
                .min(oracle.labels.len() as u64);
            let first = oracle.ends.front().unwrap() - oracle.consumed;
            partial += u64::from(frames < first);
            crossing += u64::from(frames > first);
            let delta = model.confirm_consumed(frames).unwrap();
            let expected = oracle.confirm(frames);
            assert_eq!((delta.media_frames, delta.silent_frames), expected);
            confirmations += 1;
        }
        oracle.check(&model);
        assert_eq!(model.ledger_capacity(), cap);
    }
    if !oracle.labels.is_empty() {
        let frames = oracle.labels.len() as u64;
        let delta = model.confirm_consumed(frames).unwrap();
        let expected = oracle.confirm(frames);
        assert_eq!((delta.media_frames, delta.silent_frames), expected);
        confirmations += 1;
        oracle.check(&model);
    }
    assert_eq!(model.snapshot().pending_submissions, 0);
    assert!(partial > 0 && crossing > 0);
    let elapsed = started.elapsed().as_secs_f64();
    let actual = submissions + confirmations;
    format!(
        "{{\"operations\":{actual},\"submissions\":{submissions},\"confirmations\":{confirmations},\"capacity\":{cap},\"wraps\":{},\"submitted\":{},\"consumed\":{},\"media_consumed\":{},\"silent_consumed\":{},\"partial_confirmations\":{partial},\"cross_record_confirmations\":{crossing},\"seconds\":{elapsed},\"million_operations_per_second\":{},\"accounting_mismatch\":0,\"clock_over_advance\":0,\"clock_under_advance\":0,\"ledger_corruption\":0}}",
        submissions / cap as u64,
        oracle.submitted,
        oracle.consumed,
        oracle.media,
        oracle.silent,
        actual as f64 / elapsed / 1e6
    )
}
#[test]
fn ten_million_accounting_operations_match_expanded_oracle_and_fixed_resources() {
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
    run(3, 10000);
    run(7, 10000);
    let before = fd();
    let mut samples = vec![rss()];
    let mut rows = Vec::new();
    for cap in [3, 7] {
        rows.push(run(cap, 5_000_000));
        samples.push(rss());
        assert_eq!(fd(), before);
    }
    let after = fd();
    let spread = samples.iter().max().unwrap() - samples.iter().min().unwrap();
    assert_eq!(before, after);
    assert!(spread <= 8192, "RSS samples:{samples:?}");
    eprintln!(
        "AE26_STRESS {{\"variants\":[{}],\"accounting_mismatch\":0,\"clock_over_advance\":0,\"clock_under_advance\":0,\"ledger_corruption\":0,\"panics\":0,\"deadlocks\":0,\"oracle\":\"expanded individual media/silence labels plus absolute submission-end markers; checked after every operation\"}}",
        rows.join(",")
    );
    eprintln!(
        "AE26_RESOURCE {{\"ledger_capacities\":[3,7],\"capacity_growth\":0,\"fd_before\":{before},\"fd_after\":{after},\"rss_kib\":{samples:?},\"rss_spread_kib\":{spread},\"audio_handles\":0,\"production_threads\":0}}"
    );
}
