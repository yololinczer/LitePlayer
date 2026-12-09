#![forbid(unsafe_code)]
use liteplayer_audio::{PcmRingBuffer, WriteStatus};
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::sync_channel,
    },
    time::{Duration, Instant},
};
pub const CHUNKS: [usize; 8] = [1, 2, 3, 7, 31, 64, 127, 255];
#[derive(Debug)]
pub struct TransferStats {
    pub frames: usize,
    pub channels: usize,
    pub capacity: usize,
    pub full_writes: usize,
    pub partial_writes: usize,
    pub partial_reads: usize,
    pub silent_frames: u64,
    pub underrun_events: u64,
    pub elapsed_seconds: f64,
}
fn fill(block: &mut PcmBlock, start: usize) {
    let channels = block.format().channels();
    for (i, out) in block.samples_mut().chunks_exact_mut(channels).enumerate() {
        out[0] = (start + i) as f32 + 0.25;
        if channels == 2 {
            out[1] = -((start + i) as f32 + 0.75);
        }
    }
}
fn verify(data: &[f32], start: usize, channels: usize) {
    for (i, s) in data.chunks_exact(channels).enumerate() {
        assert_eq!(
            s[0].to_bits(),
            ((start + i) as f32 + 0.25).to_bits(),
            "mono/left sequence corruption"
        );
        if channels == 2 {
            assert_eq!(
                s[1].to_bits(),
                (-((start + i) as f32 + 0.75)).to_bits(),
                "right channel corruption"
            );
        }
    }
}
/// Test/dev harness only. Timeout, scheduling and completion control are not ring hot paths.
pub fn transfer(
    layout: PcmChannelLayout,
    capacity: usize,
    total: usize,
    output_demand: bool,
) -> TransferStats {
    let format = PcmFormat::new(48000, layout).unwrap();
    let channels = format.channels();
    let ring = PcmRingBuffer::new(format, capacity).unwrap();
    let (mut producer, mut consumer) = ring.split();
    let ready = Arc::new(AtomicBool::new(false));
    let abort = Arc::new(AtomicBool::new(false));
    let deadline = Instant::now() + Duration::from_secs(60);
    // Bounded test-only completion control; never transports PCM or enters ring code.
    let (completion_tx, completion_rx) = sync_channel(2);
    let producer_ready = Arc::clone(&ready);
    let producer_abort = Arc::clone(&abort);
    let producer_tx = completion_tx.clone();
    let started = Instant::now();
    let p = std::thread::spawn(move || {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut source = PcmBlock::with_capacity(format, 255).unwrap();
            let mut base = 0;
            let mut step = 0;
            let mut full = 0;
            let mut partial = 0;
            if output_demand {
                while !producer_ready.load(Ordering::Acquire) {
                    assert!(Instant::now() < deadline && !producer_abort.load(Ordering::Relaxed));
                    std::thread::yield_now();
                }
            }
            while base < total {
                let n = CHUNKS[step % CHUNKS.len()].min(total - base);
                source.resize_frames(n).unwrap();
                fill(&mut source, base);
                let mut offset = 0;
                while offset < n {
                    assert!(
                        Instant::now() < deadline && !producer_abort.load(Ordering::Relaxed),
                        "producer timeout/peer failure"
                    );
                    let result = producer.write_block_from(&source, offset).unwrap();
                    offset = result.next_frame;
                    if result.status == WriteStatus::Partial {
                        partial += 1;
                    }
                    if result.status == WriteStatus::Full {
                        full += 1;
                        producer_ready.store(true, Ordering::Release);
                        std::thread::yield_now();
                    }
                }
                base += n;
                step += 1;
                if output_demand {
                    std::thread::yield_now();
                }
            }
            assert_eq!(producer.capacity_frames(), capacity);
            (full, partial)
        }));
        if result.is_err() {
            producer_abort.store(true, Ordering::Relaxed);
        }
        producer_tx.send(result.is_ok()).unwrap();
        result
    });
    let consumer_abort = Arc::clone(&abort);
    let c = std::thread::spawn(move || {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut output = [777.0; 510];
            let mut consumed = 0;
            let mut step = 0;
            let mut partial = 0;
            let mut silence = 0u64;
            let mut events = 0u64;
            if output_demand {
                let first = consumer
                    .fill_or_silence(&mut output[..17 * channels])
                    .unwrap();
                assert_eq!(first.media_frames, 0);
                assert_eq!(first.silent_frames, 17);
                assert!(output[..17 * channels].iter().all(|s| s.to_bits() == 0));
                silence += 17;
                events += 1;
                ready.store(true, Ordering::Release);
            } else {
                while !ready.load(Ordering::Acquire) {
                    assert!(Instant::now() < deadline && !consumer_abort.load(Ordering::Relaxed));
                    std::thread::yield_now();
                }
            }
            while consumed < total {
                assert!(
                    Instant::now() < deadline && !consumer_abort.load(Ordering::Relaxed),
                    "consumer timeout/peer failure"
                );
                let request = CHUNKS[(step + 3) % CHUNKS.len()].min(total - consumed);
                let slice = &mut output[..request * channels];
                let media = if output_demand {
                    let fill = consumer.fill_or_silence(slice).unwrap();
                    assert_eq!(
                        fill.requested_frames,
                        fill.media_frames + fill.silent_frames
                    );
                    assert!(
                        slice[fill.media_frames * channels..]
                            .iter()
                            .all(|s| s.to_bits() == 0)
                    );
                    silence += fill.silent_frames as u64;
                    events += u64::from(fill.silent_frames != 0);
                    fill.media_frames
                } else {
                    consumer.read_into(slice).unwrap().read_frames
                };
                verify(&slice[..media * channels], consumed, channels);
                consumed += media;
                if media < request {
                    partial += 1;
                }
                if media == 0 {
                    std::thread::yield_now();
                }
                step += 1;
            }
            assert_eq!(consumer.queued_frames(), 0);
            assert_eq!(consumer.capacity_frames(), capacity);
            let counters = consumer.underruns();
            assert_eq!((counters.events, counters.frames), (events, silence));
            (partial, silence, events)
        }));
        if result.is_err() {
            consumer_abort.store(true, Ordering::Relaxed);
        }
        completion_tx.send(result.is_ok()).unwrap();
        result
    });
    for _ in 0..2 {
        match completion_rx.recv_timeout(Duration::from_secs(65)) {
            Ok(true) => {}
            other => {
                abort.store(true, Ordering::Relaxed);
                panic!("bounded thread completion failed: {other:?}");
            }
        }
    }
    let (full, partial) = p.join().unwrap().unwrap();
    let (reads, silence, events) = c.join().unwrap().unwrap();
    TransferStats {
        frames: total,
        channels,
        capacity,
        full_writes: full,
        partial_writes: partial,
        partial_reads: reads,
        silent_frames: silence,
        underrun_events: events,
        elapsed_seconds: started.elapsed().as_secs_f64(),
    }
}
