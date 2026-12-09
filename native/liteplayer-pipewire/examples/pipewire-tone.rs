//! Dev-only finite diagnostic; never loaded by Python or the playback engine.
#![forbid(unsafe_code)]
mod support;
use liteplayer_audio::PcmRingBuffer;
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use liteplayer_pipewire::{BatchSpec, OutputConfig, PipeWireRuntime};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let duration: u64 = args.first().map_or(Ok(500), |s| s.parse())?;
    let frequency: f64 = args.get(1).map_or(Ok(440.), |s| s.parse())?;
    let amplitude: f32 = args.get(2).map_or(Ok(0.1), |s| s.parse())?;
    if !(250..=1000).contains(&duration)
        || !frequency.is_finite()
        || !(20. ..=20000.).contains(&frequency)
        || !amplitude.is_finite()
        || !(0. ..=0.2).contains(&amplitude)
    {
        return Err("diagnostic parameters outside bounded duration/frequency/amplitude".into());
    }
    let f = PcmFormat::new(48000, PcmChannelLayout::Stereo)?;
    let total = duration * 48;
    let (mut producer, consumer) = PcmRingBuffer::new(f, 8192)?.split();
    let mut block = PcmBlock::with_capacity(f, 4096)?;
    let mut sine = support::Sine::new(frequency, amplitude);
    let mut produced = 0;
    // Bounded prefill before native start; producer thread then handles real partial writes.
    while producer.free_frames() >= 4096 && produced < total {
        let frames = (total - produced).min(4096) as usize;
        sine.fill(&mut block, frames);
        produced += producer.write_block_from(&block, 0)?.written_frames as u64;
    }
    let cancel = Arc::new(AtomicBool::new(false));
    let producer_cancel = Arc::clone(&cancel);
    let thread = std::thread::spawn(move || -> Result<u64, liteplayer_audio::RingError> {
        while produced < total && !producer_cancel.load(Ordering::Relaxed) {
            let frames = (total - produced).min(4096) as usize;
            sine.fill(&mut block, frames);
            let mut offset = 0;
            while offset < frames && !producer_cancel.load(Ordering::Relaxed) {
                let write = producer.write_block_from(&block, offset)?;
                offset = write.next_frame;
                produced += write.written_frames as u64;
                if write.written_frames == 0 {
                    std::thread::sleep(Duration::from_millis(1));
                }
            }
        }
        Ok(produced)
    });
    // Construct here rather than move a !Send native owner between threads.
    let run = (|| {
        let mut runtime = PipeWireRuntime::new()?;
        let mut output = runtime.output(OutputConfig::new(f)?, consumer)?;
        let result = output.run_batch_with_test_deadline(
            BatchSpec::MediaFrames {
                media_frames: total,
                max_output_frames: total + 48000,
            },
            Duration::from_secs(5),
        );
        output.close();
        result
    })();
    cancel.store(true, Ordering::Relaxed);
    let produced = thread.join().map_err(|_| "diagnostic producer panic")??;
    let r = run?;
    if produced != total || r.stats.accepted_media_frames != total {
        return Err("finite media accounting mismatch".into());
    }
    println!(
        "{{\"frequency\":{frequency},\"amplitude\":{amplitude},\"source_duration_ms\":{duration},\"produced_media_frames\":{produced},\"media\":{},\"silence\":{},\"accepted\":{},\"callbacks\":{},\"sealed_watermark\":{},\"terminal_watermark\":{},\"drained\":true,\"errors\":{},\"audible_observation\":\"NOT VERIFIED\"}}",
        r.stats.accepted_media_frames,
        r.stats.accepted_silent_frames,
        r.stats.accepted_application_frames,
        r.stats.process_callbacks,
        r.drain.sealed_watermark,
        r.drain.terminal_watermark,
        r.stats.native_errors
    );
    Ok(())
}
