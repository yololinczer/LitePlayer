#![forbid(unsafe_code)]
use liteplayer_core::{MAX_PCM_BLOCK_FRAMES, PcmBlock, PcmChannelLayout as L, PcmError, PcmFormat};
#[test]
fn pcm_is_interleaved_with_explicit_rate_layout_and_chunk_duration() {
    let f = PcmFormat::new(44100, L::Stereo).unwrap();
    let mut block = PcmBlock::with_capacity(f, 128).unwrap();
    block.resize_frames(2).unwrap();
    block
        .samples_mut()
        .copy_from_slice(&[1.25, -1.5, 0.125, 0.25]);
    assert_eq!(block.samples(), &[1.25, -1.5, 0.125, 0.25]);
    assert_eq!(block.samples().len(), block.frames() * f.channels());
    assert_eq!(block.duration().as_nanos(), 2_000_000_000u128 / 44100);
    block.truncate_frames(1).unwrap();
    assert_eq!(block.samples().len(), 2);
    block.clear();
    assert_eq!(block.frames(), 0);
    assert_eq!(block.capacity(), 128);
    block.resize_frames(2).unwrap();
    assert_eq!(block.samples(), &[0.0; 4]);
}
#[test]
fn pcm_bounds_overflows_and_invalid_rate_are_rejected_before_allocation() {
    assert_eq!(PcmFormat::new(0, L::Mono), Err(PcmError::InvalidSampleRate));
    let f = PcmFormat::new(48000, L::Stereo).unwrap();
    assert_eq!(
        f.samples_for_frames(usize::MAX),
        Err(PcmError::CapacityOverflow)
    );
    assert_eq!(
        f.samples_for_frames(usize::MAX / 2),
        Err(PcmError::CapacityOverflow)
    );
    assert_eq!(
        f.samples_for_frames(MAX_PCM_BLOCK_FRAMES + 1),
        Err(PcmError::BlockTooLarge)
    );
    assert!(matches!(
        PcmBlock::with_capacity(f, MAX_PCM_BLOCK_FRAMES + 1),
        Err(PcmError::BlockTooLarge)
    ));
    let mut block = PcmBlock::with_capacity(f, 4).unwrap();
    block.resize_frames(2).unwrap();
    assert_eq!(block.resize_frames(5), Err(PcmError::CapacityExceeded));
    assert_eq!(block.frames(), 2);
    assert_eq!(block.truncate_frames(3), Err(PcmError::InvalidLength));
    assert_eq!(block.frames(), 2);
    assert_eq!(
        PcmBlock::with_capacity(f, MAX_PCM_BLOCK_FRAMES)
            .unwrap()
            .capacity(),
        MAX_PCM_BLOCK_FRAMES
    );
}
#[test]
fn pcm_send_sync_and_ownership_are_ordinary_rust_data() {
    fn require_send_sync<T: Send + Sync>() {}
    require_send_sync::<PcmBlock>();
    let mut block = PcmBlock::new(PcmFormat::new(96000, L::Mono).unwrap()).unwrap();
    block.resize_frames(3).unwrap();
    block.samples_mut().copy_from_slice(&[0.2, -0.3, 2.0]);
    assert_eq!(block.samples(), &[0.2, -0.3, 2.0]);
    assert_eq!(block.samples().len(), block.frames());
}
