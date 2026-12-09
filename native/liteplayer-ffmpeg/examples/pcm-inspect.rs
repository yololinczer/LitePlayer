#![forbid(unsafe_code)]
#[path = "../tests/support/pcm.rs"]
mod pcm;
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(1);
    let path = args.next().ok_or("expected local AAC path")?;
    let rate = args
        .next()
        .ok_or("expected target sample rate")?
        .to_str()
        .ok_or("invalid rate")?
        .parse::<u32>()?;
    println!(
        "headers={:?} runtime={:?}",
        liteplayer_ffmpeg::header_versions(),
        liteplayer_ffmpeg::linked_versions()
    );
    let s = pcm::convert_all(std::path::Path::new(&path), rate)?;
    let input = s.input_format.ok_or("no frames")?;
    println!(
        "AE24_PCM {{\"decoder_frames\":{},\"input_sample_frames\":{},\"input_rate\":{},\"input_format\":{:?},\"layout\":{:?},\"output_rate\":{},\"output_frames\":{},\"output_samples\":{},\"frames_before_flush\":{},\"flush_frames\":{},\"decoder_eof\":{},\"converter_drained\":{},\"nan\":{},\"inf\":{},\"peak\":{},\"max_pcm_capacity_frames\":{},\"max_produced_block_frames\":{},\"first_samples\":{:?}}}",
        s.decoder_frames,
        s.input_sample_frames,
        input.sample_rate(),
        format!("{:?}", input.sample_format()),
        format!("{:?}", input.channel_layout()),
        rate,
        s.output_frames,
        s.output_samples,
        s.frames_before_flush,
        s.flush_frames,
        s.decoder_eof,
        s.converter_drained,
        s.nan,
        s.inf,
        s.peak,
        s.max_pcm_capacity,
        s.max_produced_block_frames,
        s.first_samples
    );
    Ok(())
}
