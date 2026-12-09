#![forbid(unsafe_code)]
#[path = "../tests/support/stress.rs"]
mod stress;
fn main() {
    let s = stress::transfer(
        liteplayer_core::PcmChannelLayout::Stereo,
        17,
        1000000,
        false,
    );
    println!(
        "AE25_INSPECT {{\"frames\":{},\"capacity_frames\":{},\"frames_per_second\":{},\"megabytes_per_second\":{},\"times_48000\":{},\"full_writes\":{},\"partial_writes\":{},\"partial_reads\":{},\"silent_frames\":{},\"underrun_events\":{}}}",
        s.frames,
        s.capacity,
        s.frames as f64 / s.elapsed_seconds,
        (s.frames * s.channels * 4) as f64 / s.elapsed_seconds / 1e6,
        s.frames as f64 / s.elapsed_seconds / 48000.0,
        s.full_writes,
        s.partial_writes,
        s.partial_reads,
        s.silent_frames,
        s.underrun_events
    );
}
