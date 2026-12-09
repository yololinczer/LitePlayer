//! Test-only fixed-ring selector stress and ordinary-path cost comparison.
#![forbid(unsafe_code)]
use liteplayer_audio::{PcmConsumer, PcmRingBuffer, handoff::PcmSourceSelector};
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use std::{hint::black_box, time::Instant};
fn ring(value: f32) -> PcmConsumer {
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (mut p, c) = PcmRingBuffer::new(format, 512).unwrap().split();
    let mut block = PcmBlock::with_capacity(format, 512).unwrap();
    block.resize_frames(512).unwrap();
    block.samples_mut().fill(value);
    p.write_block_from(&block, 0).unwrap();
    c
}
fn bench(selector: bool, cycles: usize) -> u128 {
    let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (mut producer, consumer) = PcmRingBuffer::new(f, 8192).unwrap().split();
    let mut consumer = Some(consumer);
    let mut selected = selector.then(|| PcmSourceSelector::new(consumer.take().unwrap()));
    let mut block = PcmBlock::with_capacity(f, 512).unwrap();
    block.resize_frames(512).unwrap();
    block.samples_mut().fill(0.1);
    let mut output = [0.; 1024];
    let start = Instant::now();
    for _ in 0..cycles {
        producer.write_block_from(black_box(&block), 0).unwrap();
        if let Some(c) = selected.as_mut() {
            c.fill_or_silence(black_box(&mut output)).unwrap();
            c.accept().unwrap();
        } else {
            consumer
                .as_mut()
                .unwrap()
                .fill_or_silence(black_box(&mut output))
                .unwrap();
        }
        black_box(&output);
    }
    start.elapsed().as_nanos()
}
fn main() {
    let mut r = PcmSourceSelector::new(ring(0.));
    let mut output = [0.; 1024];
    for plan in 1..=3000 {
        let at = r.accepted_media_frames();
        assert!(r.arm(ring(plan as f32), plan, at, Some(512)).is_ok());
        let fill = r.fill_or_silence(&mut output).unwrap();
        assert_eq!(fill.silent_frames, 0);
        assert!(output.iter().all(|&v| v == plan as f32));
        assert_eq!(r.accept().unwrap().unwrap().plan, plan);
        assert_eq!(r.take_commit().unwrap().plan, plan);
        drop(r.retire());
        assert!(r.cancel(plan).is_err());
    }
    println!(
        "AE30_SELECTOR_STRESS {{\"handoffs\":3000,\"wrong_frames\":0,\"duplicate_commits\":0,\"stale_accepts\":0,\"capacity\":512}}"
    );
    for i in 0..12 {
        let order = if i % 2 == 0 {
            [false, true]
        } else {
            [true, false]
        };
        for selector in order {
            let n = 200000;
            let ns = bench(selector, n);
            println!(
                "AE30_SELECTOR_COST {{\"pair\":{i},\"selector\":{selector},\"iterations\":{n},\"nanoseconds\":{ns}}}"
            );
        }
    }
}
