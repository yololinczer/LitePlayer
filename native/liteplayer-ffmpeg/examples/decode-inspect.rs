#![forbid(unsafe_code)]
#[path = "../tests/support/decode.rs"]
mod decode;
use liteplayer_ffmpeg::{AudioDecoder, InputContext, header_versions, linked_versions};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or("expected local AAC path")?;
    let mut input = InputContext::open_local(std::path::Path::new(&path))?;
    let index = input.select_audio()?;
    let mut decoder = AudioDecoder::from_stream(&input, index)?;
    println!(
        "headers={:?} runtime={:?}",
        header_versions(),
        linked_versions()
    );
    println!("decoder={:?}", decoder.info());
    let stats = decode::decode_all(&mut input, &mut decoder, index)?;
    let info = stats.first_frame.as_ref().ok_or("no decoded frames")?;
    println!("first_frame={info:?}");
    println!(
        "AE23_DECODE {{\"packets\":{},\"skipped_packets\":{},\"frames\":{},\"samples_per_channel\":{},\"frames_before_flush\":{},\"flush_frames\":{},\"decoder_eof\":{},\"sample_rate\":{},\"channels\":{},\"layout\":{:?},\"sample_format\":{:?},\"nb_samples\":{},\"first_pts\":{},\"last_pts\":{},\"max_frame_samples\":{}}}",
        stats.packets,
        stats.skipped,
        stats.frames,
        stats.samples,
        stats.frames_before_flush,
        stats.flush_frames,
        stats.eof,
        info.sample_rate,
        info.channels,
        info.channel_layout,
        format!("{:?}", info.sample_format),
        info.nb_samples,
        stats.first_pts.map_or("null".into(), |p| p.to_string()),
        stats.last_pts.map_or("null".into(), |p| p.to_string()),
        stats.max_frame_samples
    );
    Ok(())
}
