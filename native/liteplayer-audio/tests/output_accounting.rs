#![forbid(unsafe_code)]
#[path = "support/fake_output.rs"]
mod fake_output;
use fake_output::FakeAudioOutput;
use liteplayer_audio::{
    MAX_PENDING_OUTPUT_SUBMISSIONS, OutputConsumptionModel as Model, OutputFill,
    OutputModelError as E, OutputSubmission as Sub, PcmRingBuffer,
};
use liteplayer_core::{PcmBlock, PcmChannelLayout as L, PcmFormat};
use std::time::Duration;
fn format(rate: u32, layout: L) -> PcmFormat {
    PcmFormat::new(rate, layout).unwrap()
}
fn model(cap: usize) -> Model {
    Model::new(format(48000, L::Stereo), cap).unwrap()
}
fn invariants(m: &Model) {
    let s = m.snapshot();
    assert_eq!(
        s.consumed_frames_total,
        s.media_frames_consumed + s.silent_frames_consumed
    );
    assert_eq!(
        s.submitted_frames_total,
        s.consumed_frames_total + s.outstanding_frames
    );
    assert_eq!(s.clock.consumed_frames(), s.consumed_frames_total);
    assert!(s.consumed_frames_total <= s.submitted_frames_total);
}
#[test]
fn constructor_bounds_metadata_cost_and_safe_auto_traits() {
    fn send_sync<T: Send + Sync>() {}
    send_sync::<Model>();
    send_sync::<liteplayer_audio::OutputClockSnapshot>();
    let f = format(48000, L::Stereo);
    assert!(matches!(Model::new(f, 0), Err(E::InvalidLedgerCapacity)));
    assert!(matches!(
        Model::new(f, usize::MAX),
        Err(E::CapacityOverflow)
    ));
    assert!(matches!(
        Model::new(f, MAX_PENDING_OUTPUT_SUBMISSIONS + 1),
        Err(E::InvalidLedgerCapacity)
    ));
    let m = Model::new(f, 256).unwrap();
    assert_eq!(m.ledger_capacity(), 256);
    assert_eq!(m.ledger_storage_bytes(), 4096);
    assert_eq!(m.format(), f);
    invariants(&m);
}
#[test]
fn submission_full_overrun_and_zero_noops_preserve_state() {
    let mut m = model(4);
    for _ in 0..4 {
        m.record_submission(Sub::new(300, 180).unwrap()).unwrap();
    }
    let before = m.snapshot();
    assert_eq!(before.clock.consumed_frames(), 0);
    assert_eq!(
        m.record_submission(Sub::new(1, 0).unwrap()),
        Err(E::PendingLedgerFull)
    );
    assert_eq!(m.snapshot(), before);
    assert_eq!(
        m.confirm_consumed(1921),
        Err(E::ConsumptionExceedsSubmitted)
    );
    assert_eq!(m.snapshot(), before);
    m.record_submission(Sub::new(0, 0).unwrap()).unwrap();
    assert_eq!(m.confirm_consumed(0).unwrap().output_frames, 0);
    assert_eq!(m.snapshot(), before);
    m.confirm_consumed(480).unwrap();
    m.record_submission(Sub::new(1, 0).unwrap()).unwrap();
    assert_eq!(m.snapshot().pending_submissions, 4);
    invariants(&m);
}
#[test]
fn huge_counts_and_submission_overflow_do_not_need_pcm_memory() {
    assert_eq!(Sub::new(u64::MAX, 1), Err(E::CounterOverflow));
    let mut m = model(2);
    m.record_submission(Sub::new(u64::MAX - 1, 1).unwrap())
        .unwrap();
    let before = m.snapshot();
    assert_eq!(
        m.record_submission(Sub::new(1, 0).unwrap()),
        Err(E::CounterOverflow)
    );
    assert_eq!(m.snapshot(), before);
    let d = m.confirm_consumed(u64::MAX).unwrap();
    assert_eq!((d.media_frames, d.silent_frames), (u64::MAX - 1, 1));
    invariants(&m);
    assert_eq!(m.snapshot().outstanding_frames, 0);
}
#[test]
fn exact_integer_duration_for_rates_layouts_and_nonround_counts() {
    for layout in [L::Mono, L::Stereo] {
        for (rate, frames, expected) in [
            (48000, 48000, Duration::from_secs(1)),
            (48000, 24000, Duration::from_millis(500)),
            (44100, 44100, Duration::from_secs(1)),
            (44100, 1, Duration::from_nanos(22675)),
            (48000, 1, Duration::from_nanos(20833)),
            (44100, 44101, Duration::new(1, 22675)),
        ] {
            let mut m = Model::new(format(rate, layout), 1).unwrap();
            m.record_submission(Sub::new(frames, 0).unwrap()).unwrap();
            assert_eq!(
                m.snapshot().clock.confirmed_output_duration(),
                Duration::ZERO
            );
            m.confirm_consumed(frames).unwrap();
            assert_eq!(m.snapshot().clock.confirmed_output_duration(), expected);
        }
    }
}
#[test]
fn prefix_acceptance_and_invalid_public_fill_are_checked() {
    let fill = OutputFill {
        requested_frames: 480,
        media_frames: 300,
        silent_frames: 180,
    };
    for (accepted, media, silent) in [
        (0, 0, 0),
        (120, 120, 0),
        (300, 300, 0),
        (350, 300, 50),
        (480, 300, 180),
    ] {
        let s = Sub::from_accepted_fill(fill, accepted).unwrap();
        assert_eq!(
            (s.media_frames(), s.silent_frames(), s.total_frames()),
            (media, silent, accepted)
        );
    }
    assert_eq!(
        Sub::from_accepted_fill(fill, 481),
        Err(E::AcceptanceExceedsPrepared)
    );
    assert_eq!(
        Sub::from_fill(OutputFill {
            requested_frames: 480,
            media_frames: 300,
            silent_frames: 179
        }),
        Err(E::InvalidOutputFill)
    );
    assert_eq!(
        Sub::from_fill(OutputFill {
            requested_frames: 0,
            media_frames: usize::MAX,
            silent_frames: 1
        }),
        Err(E::CounterOverflow)
    );
}
#[test]
fn fake_partial_acceptance_tracks_only_accepted_prefix_and_exact_small_deltas() {
    let mut m = model(2);
    let mut backend = FakeAudioOutput::default();
    let fill = OutputFill {
        requested_frames: 480,
        media_frames: 300,
        silent_frames: 180,
    };
    backend.accept(&mut m, fill, 350).unwrap();
    backend.delay(&m);
    assert_eq!(
        (
            m.snapshot().submitted_frames_total,
            m.snapshot().clock.consumed_frames()
        ),
        (350, 0)
    );
    assert_eq!(
        (
            backend.confirm(&mut m, 349).media_frames,
            m.snapshot().silent_frames_consumed
        ),
        (300, 49)
    );
    assert_eq!(backend.confirm(&mut m, 1).silent_frames, 1);
    invariants(&m);
    let mut m = model(1);
    m.record_submission(Sub::new(480, 0).unwrap()).unwrap();
    m.confirm_consumed(1).unwrap();
    assert_eq!(m.snapshot().clock.consumed_frames(), 1);
    m.confirm_consumed(479).unwrap();
    assert_eq!(m.snapshot().clock.consumed_frames(), 480);
    invariants(&m);
}
#[test]
fn exact_ring_simulation_media_mixed_and_silence_only() {
    let mut rows = Vec::new();
    for media in [480, 300, 0] {
        let f = format(48000, L::Stereo);
        let (mut p, mut c) = PcmRingBuffer::new(f, 480).unwrap().split();
        let mut block = PcmBlock::with_capacity(f, 480).unwrap();
        block.resize_frames(media).unwrap();
        for (i, frame) in block
            .samples_mut()
            .as_chunks_mut::<2>()
            .0
            .iter_mut()
            .enumerate()
        {
            frame[0] = i as f32 + 0.25;
            frame[1] = -(i as f32 + 0.75);
        }
        p.write_block_from(&block, 0).unwrap();
        let mut output = [777.0; 960];
        let mut m = model(4);
        let mut backend = FakeAudioOutput::default();
        let before = m.snapshot();
        let fill = c.fill_or_silence(&mut output).unwrap();
        assert_eq!(m.snapshot(), before);
        assert_eq!(
            (fill.media_frames, fill.silent_frames),
            (media, 480 - media)
        );
        for (i, frame) in output[..media * 2].as_chunks::<2>().0.iter().enumerate() {
            assert_eq!(frame[0].to_bits(), (i as f32 + 0.25).to_bits());
            assert_eq!(frame[1].to_bits(), (-(i as f32 + 0.75)).to_bits());
        }
        assert!(output[media * 2..].iter().all(|s| s.to_bits() == 0));
        backend.accept(&mut m, fill, 480).unwrap();
        for _ in 0..10000 {
            backend.delay(&m);
            assert_eq!(m.snapshot().clock.consumed_frames(), 0);
        }
        let chunks = if media == 300 {
            [120, 230, 130]
        } else {
            [240, 240, 0]
        };
        let mut confirmed = 0;
        for n in chunks {
            backend.confirm(&mut m, n);
            confirmed += n;
            let s = m.snapshot();
            assert_eq!(s.consumed_frames_total, confirmed);
            assert_eq!(s.media_frames_consumed, confirmed.min(media as u64));
            assert_eq!(
                s.silent_frames_consumed,
                confirmed.saturating_sub(media as u64)
            );
            invariants(&m);
        }
        assert_eq!(m.snapshot().outstanding_frames, 0);
        rows.push(format!("{{\"ring_media\":{media},\"requested\":480,\"submitted\":480,\"clock_before_confirmation\":0,\"consumed\":480,\"media_consumed\":{media},\"silent_consumed\":{},\"confirmation_chunks\":{chunks:?},\"outstanding\":0}}",480-media));
    }
    eprintln!("AE26_INTEGRATION [{}]", rows.join(","));
}
#[test]
fn media_to_silence_and_cross_record_fifo_confirmations() {
    let mut m = model(3);
    m.record_submission(Sub::new(300, 180).unwrap()).unwrap();
    m.record_submission(Sub::new(480, 0).unwrap()).unwrap();
    m.record_submission(Sub::new(100, 380).unwrap()).unwrap();
    let a = m.confirm_consumed(240).unwrap();
    assert_eq!((a.media_frames, a.silent_frames), (240, 0));
    let b = m.confirm_consumed(100).unwrap();
    assert_eq!((b.media_frames, b.silent_frames), (60, 40));
    let c = m.confirm_consumed(701).unwrap();
    assert_eq!((c.media_frames, c.silent_frames), (561, 140));
    assert_eq!(m.snapshot().pending_submissions, 1);
    invariants(&m);
    m.confirm_consumed(399).unwrap();
    let s = m.snapshot();
    assert_eq!(
        (
            s.consumed_frames_total,
            s.media_frames_consumed,
            s.silent_frames_consumed,
            s.outstanding_frames
        ),
        (1440, 880, 560, 0)
    );
    eprintln!(
        "AE26_ACCOUNTING {{\"submitted\":1440,\"consumed\":1440,\"media\":880,\"silence\":560,\"outstanding\":0,\"cross_media_silence\":true,\"cross_record\":true,\"zero_noop\":true,\"overflow_atomic\":true}}"
    );
}
#[test]
fn delayed_ten_buffers_then_odd_and_single_frame_confirmations() {
    for tiny in [false, true] {
        let mut m = model(10);
        for _ in 0..10 {
            m.record_submission(Sub::new(300, 180).unwrap()).unwrap();
        }
        let delayed = m.snapshot();
        assert_eq!(
            (
                delayed.submitted_frames_total,
                delayed.consumed_frames_total,
                delayed.outstanding_frames
            ),
            (4800, 0, 4800)
        );
        for _ in 0..10000 {
            assert_eq!(m.snapshot(), delayed);
        }
        let chunks = [137, 991, 1, 2048];
        let mut i = 0;
        while m.snapshot().outstanding_frames != 0 {
            let n = if tiny { 1 } else { chunks[i % chunks.len()] };
            m.confirm_consumed(n.min(m.snapshot().outstanding_frames))
                .unwrap();
            invariants(&m);
            i += 1;
        }
        let s = m.snapshot();
        assert_eq!(
            (
                s.consumed_frames_total,
                s.media_frames_consumed,
                s.silent_frames_consumed
            ),
            (4800, 3000, 1800)
        );
    }
}
#[test]
fn identical_event_sequences_produce_identical_results_and_owned_snapshots() {
    let mut a = model(3);
    let mut b = model(3);
    // (submit?, media-or-confirmed, silence). Includes delayed, partial, cross
    // record, zero, full, overrun and overflow events; no time/scheduling input.
    let events = [
        (true, 300, 180),
        (true, 480, 0),
        (false, 0, 0),
        (false, 137, 0),
        (true, 100, 380),
        (true, 1, 0),
        (false, 991, 0),
        (true, 0, 34),
        (false, 1, 0),
        (false, 345, 0),
        (false, 1, 0),
        (true, u64::MAX, 0),
    ];
    for (submit, frames, silence) in events {
        let apply = |m: &mut Model| {
            if submit {
                m.record_submission(Sub::new(frames, silence).unwrap())
            } else {
                m.confirm_consumed(frames).map(|_| ())
            }
        };
        assert_eq!(apply(&mut a), apply(&mut b));
        assert_eq!(a.snapshot(), b.snapshot());
        invariants(&a);
        invariants(&b);
    }
    assert_eq!(a.snapshot().outstanding_frames, 0);
}
#[test]
fn ledger_capacities_repeatedly_wrap_and_match_expanded_frame_oracle() {
    let mut rows = Vec::new();
    for cap in [1, 2, 3, 5, 7] {
        let mut m = model(cap);
        let mut confirmed = 0;
        for _ in 0..10001 {
            for _ in 0..cap {
                m.record_submission(Sub::new(3, 2).unwrap()).unwrap();
            }
            let before = m.snapshot();
            assert_eq!(
                m.record_submission(Sub::new(1, 0).unwrap()),
                Err(E::PendingLedgerFull)
            );
            assert_eq!(m.snapshot(), before);
            for i in 0..cap * 5 {
                let d = m.confirm_consumed(1).unwrap();
                assert_eq!(
                    (d.media_frames, d.silent_frames),
                    if i % 5 < 3 { (1, 0) } else { (0, 1) }
                );
                confirmed += 1;
                invariants(&m);
            }
            assert_eq!(m.snapshot().pending_submissions, 0);
        }
        assert_eq!(m.snapshot().consumed_frames_total, confirmed);
        rows.push(format!("{{\"capacity\":{cap},\"wraps\":10001,\"consumed\":{confirmed},\"ledger_corruption\":0,\"full_rejection_atomic\":true}}"));
    }
    eprintln!("AE26_LEDGER [{}]", rows.join(","));
}
