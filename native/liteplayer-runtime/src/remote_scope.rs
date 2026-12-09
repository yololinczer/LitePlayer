//! Certified remote representation policy, shared by preparation and media Open.
//! Independent of provider claims, URLs and output ownership.
use liteplayer_ffmpeg::{DecoderInfo, MediaInfo, StreamIndex, TimeBase};
pub fn remote_scope(
    media: &MediaInfo,
    decoder: &DecoderInfo,
    index: StreamIndex,
) -> Result<(u32, u64), &'static str> {
    if !media.container_name.split(',').any(|n| n == "mov") {
        return Err("UnsupportedContainer");
    }
    let stream = media
        .streams
        .iter()
        .find(|s| s.index == index)
        .ok_or("UnsupportedCodec")?;
    if stream.codec_name != "aac" || stream.codec_profile != 1 || decoder.profile != Some(1) {
        return Err("UnsupportedCodec");
    }
    let Some(rate @ (44100 | 48000)) = decoder.sample_rate else {
        return Err("UnsupportedRate");
    };
    if decoder.channels != Some(2) {
        return Err("UnsupportedChannels");
    }
    if !media.seekable {
        return Err("SeekCapabilityInsufficient");
    }
    if stream.start_time.is_none()
        || stream.time_base
            != Some(TimeBase {
                numerator: 1,
                denominator: rate as i32,
            })
        || stream.initial_padding < 0
        || stream.trailing_padding != 0
    {
        return Err("TimelineUnsupported");
    }
    let samples = stream
        .duration
        .and_then(|v| u64::try_from(v).ok())
        .filter(|n| *n > 0)
        .ok_or("TimelineUnsupported")?;
    if rate == 44100 && samples < 31 {
        return Err("SeekCapabilityInsufficient");
    }
    Ok((rate, samples))
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_ffmpeg::{AudioDecoder, InputContext};
    #[test]
    fn actual_aac_and_non_aac_inputs_obey_certified_remote_scope() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.4");
        for name in ["stereo44.m4a", "stereo48.m4a"] {
            let input = InputContext::open_local(&root.join(name)).unwrap();
            let index = input.select_audio().unwrap();
            let decoder = AudioDecoder::from_stream(&input, index).unwrap();
            assert!(remote_scope(input.media_info(), decoder.info(), index).is_ok());
            let mut media = input.media_info().clone();
            let mut info = decoder.info().clone();
            media.container_name = "matroska,webm".into();
            assert_eq!(
                remote_scope(&media, &info, index),
                Err("UnsupportedContainer")
            );
            media = input.media_info().clone();
            media.streams[index.as_usize()].codec_profile = 4;
            assert_eq!(remote_scope(&media, &info, index), Err("UnsupportedCodec"));
            media = input.media_info().clone();
            info.sample_rate = Some(96000);
            assert_eq!(remote_scope(&media, &info, index), Err("UnsupportedRate"));
            info = decoder.info().clone();
            info.channels = Some(6);
            assert_eq!(
                remote_scope(&media, &info, index),
                Err("UnsupportedChannels")
            );
            info = decoder.info().clone();
            media.streams[index.as_usize()].start_time = None;
            assert_eq!(
                remote_scope(&media, &info, index),
                Err("TimelineUnsupported")
            );
        }
    }
    #[test]
    fn remote_requires_actual_seek_and_realizable_exact_timeline() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.4/stereo44.m4a");
        let input = InputContext::open_local(&root).unwrap();
        let index = input.select_audio().unwrap();
        let d = AudioDecoder::from_stream(&input, index).unwrap();
        let mut m = input.media_info().clone();
        m.seekable = false;
        assert_eq!(
            remote_scope(&m, d.info(), index),
            Err("SeekCapabilityInsufficient")
        );
        m.seekable = true;
        m.streams[index.as_usize()].duration = Some(30);
        assert_eq!(
            remote_scope(&m, d.info(), index),
            Err("SeekCapabilityInsufficient")
        );
        m.streams[index.as_usize()].duration = Some(31);
        assert!(remote_scope(&m, d.info(), index).is_ok());
    }
}
