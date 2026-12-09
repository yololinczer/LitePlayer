#![forbid(unsafe_code)]

use liteplayer_ffmpeg::ENGINE_GENERATION;

#[test]
fn engine_generation_is_public() {
    assert_eq!(ENGINE_GENERATION, "audio-engine-v2");
}
