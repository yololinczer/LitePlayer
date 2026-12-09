#![forbid(unsafe_code)]
use liteplayer_audio::{
    MAX_RING_CAPACITY_FRAMES, PcmRingBuffer, RingError, UnderrunCounters, WriteStatus,
};
use liteplayer_core::{PcmBlock, PcmChannelLayout as L, PcmFormat};
fn format(layout: L) -> PcmFormat {
    PcmFormat::new(48000, layout).unwrap()
}
fn block(format: PcmFormat, start: usize, frames: usize) -> PcmBlock {
    let mut b = PcmBlock::with_capacity(format, frames).unwrap();
    b.resize_frames(frames).unwrap();
    pattern(&mut b, start);
    b
}
fn pattern(block: &mut PcmBlock, start: usize) {
    let channels = block.format().channels();
    for (i, s) in block.samples_mut().chunks_exact_mut(channels).enumerate() {
        s[0] = (start + i) as f32 + 0.25;
        if channels == 2 {
            s[1] = -((start + i) as f32 + 0.75);
        }
    }
}
fn verify(data: &[f32], start: usize, channels: usize) {
    for (i, s) in data.chunks_exact(channels).enumerate() {
        assert_eq!(s[0].to_bits(), ((start + i) as f32 + 0.25).to_bits());
        if channels == 2 {
            assert_eq!(s[1].to_bits(), (-((start + i) as f32 + 0.75)).to_bits());
        }
    }
}
#[test]
fn capacity_units_bounds_duration_and_handle_traits() {
    fn send<T: Send>() {}
    send::<liteplayer_audio::PcmProducer>();
    send::<liteplayer_audio::PcmConsumer>();
    let f = format(L::Stereo);
    assert!(matches!(
        PcmRingBuffer::new(f, 0),
        Err(RingError::InvalidCapacity)
    ));
    assert!(matches!(
        PcmRingBuffer::new(f, usize::MAX),
        Err(RingError::CapacityOverflow)
    ));
    assert!(matches!(
        PcmRingBuffer::new(f, MAX_RING_CAPACITY_FRAMES + 1),
        Err(RingError::InvalidCapacity)
    ));
    let ring = PcmRingBuffer::new(f, 48000).unwrap();
    assert_eq!(ring.capacity_frames(), 48000);
    assert_eq!(ring.payload_bytes(), 384000);
    assert_eq!(ring.capacity_duration().as_secs(), 1);
    let (p, c) = ring.split();
    assert_eq!(p.format(), f);
    assert_eq!(c.free_frames(), 48000);
    assert_eq!(p.queued_duration().as_nanos(), 0);
}
#[test]
fn exact_full_partial_write_and_explicit_continuation_preserve_order() {
    for layout in [L::Mono, L::Stereo] {
        let f = format(layout);
        let (mut p, mut c) = PcmRingBuffer::new(f, 5).unwrap().split();
        let a = block(f, 0, 3);
        let b = block(f, 3, 4);
        assert_eq!(p.write_block_from(&a, 0).unwrap().written_frames, 3);
        let result = p.write_block_from(&b, 0).unwrap();
        assert_eq!(
            (
                result.written_frames,
                result.remaining_frames,
                result.next_frame
            ),
            (2, 2, 2)
        );
        assert_eq!(result.status, WriteStatus::Partial);
        assert_eq!(p.free_frames(), 0);
        assert_eq!(c.queued_frames(), 5);
        let full = p.write_block_from(&b, result.next_frame).unwrap();
        assert_eq!(full.written_frames, 0);
        assert_eq!(full.status, WriteStatus::Full);
        let mut output = vec![555.0; 5 * f.channels()];
        assert_eq!(c.read_into(&mut output).unwrap().read_frames, 5);
        verify(&output, 0, f.channels());
        assert_eq!(
            p.write_block_from(&b, result.next_frame)
                .unwrap()
                .written_frames,
            2
        );
        let read = c.read_into(&mut output).unwrap();
        assert_eq!(
            (
                read.requested_frames,
                read.read_frames,
                read.remaining_frames
            ),
            (5, 2, 3)
        );
        verify(&output[..2 * f.channels()], 5, f.channels());
        assert_eq!(c.queued_frames(), 0);
        assert_eq!(c.underruns(), UnderrunCounters::default());
    }
}
#[test]
fn mismatches_invalid_offset_and_misalignment_do_not_mutate_queue_or_output() {
    let f = format(L::Stereo);
    let (mut p, mut c) = PcmRingBuffer::new(f, 7).unwrap().split();
    p.write_block_from(&block(f, 0, 3), 0).unwrap();
    for bad in [PcmFormat::new(44100, L::Stereo).unwrap(), format(L::Mono)] {
        assert_eq!(
            p.write_block_from(&block(bad, 20, 2), 0),
            Err(RingError::FormatMismatch)
        );
        assert_eq!(p.queued_frames(), 3);
    }
    assert_eq!(
        p.write_block_from(&block(f, 0, 1), usize::MAX),
        Err(RingError::InvalidOffset)
    );
    let mut odd = [777.0; 127];
    assert_eq!(
        c.fill_or_silence(&mut odd),
        Err(RingError::InvalidOutputBuffer)
    );
    assert_eq!(odd, [777.0; 127]);
    assert_eq!(c.underruns(), UnderrunCounters::default());
    assert_eq!(c.queued_frames(), 3);
    let mut out = [0.0; 6];
    c.read_into(&mut out).unwrap();
    verify(&out, 0, 2);
}
#[test]
fn raw_read_leaves_suffix_and_output_demand_zeroes_it_with_local_accounting() {
    let f = format(L::Stereo);
    let (mut p, mut c) = PcmRingBuffer::new(f, 5).unwrap().split();
    let mut output = [777.0; 10];
    assert_eq!(c.read_into(&mut output).unwrap().read_frames, 0);
    assert_eq!(output, [777.0; 10]);
    assert_eq!(c.underruns(), UnderrunCounters::default());
    p.write_block_from(&block(f, 0, 3), 0).unwrap();
    let read = c.read_into(&mut output).unwrap();
    assert_eq!(read.read_frames, 3);
    verify(&output[..6], 0, 2);
    assert_eq!(&output[6..], &[777.0; 4]);
    p.write_block_from(&block(f, 3, 3), 0).unwrap();
    let fill = c.fill_or_silence(&mut output).unwrap();
    assert_eq!(
        (fill.requested_frames, fill.media_frames, fill.silent_frames),
        (5, 3, 2)
    );
    verify(&output[..6], 3, 2);
    assert!(output[6..].iter().all(|s| s.to_bits() == 0));
    let empty = c.fill_or_silence(&mut output).unwrap();
    assert_eq!((empty.media_frames, empty.silent_frames), (0, 5));
    assert!(output.iter().all(|s| s.to_bits() == 0));
    assert_eq!(
        c.underruns(),
        UnderrunCounters {
            events: 2,
            frames: 7
        }
    );
    c.fill_or_silence(&mut []).unwrap();
    assert_eq!(c.underruns().events, 2);
    eprintln!(
        "AE25_UNDERRUN {{\"first_requested\":5,\"first_media\":3,\"first_silence\":2,\"second_media\":0,\"second_silence\":5,\"events\":2,\"frames\":7,\"raw_empty_events\":0,\"overflow_policy\":\"saturating\"}}"
    );
}
#[test]
fn wraparound_capacities_and_varied_chunks_are_bit_exact_for_mono_and_stereo() {
    let mut rows = Vec::new();
    for layout in [L::Mono, L::Stereo] {
        let f = format(layout);
        let ch = f.channels();
        for capacity in [3, 5, 7, 8, 17] {
            let (mut p, mut c) = PcmRingBuffer::new(f, capacity).unwrap().split();
            let chunks = [1, 2, 3, 7, 31, 64, 127, 255];
            let mut produced = 0;
            let mut consumed = 0;
            let total = 10001;
            let mut step = 0;
            let mut current = block(f, 0, chunks[0]);
            let mut offset = 0;
            let mut output = [0.0; 510];
            while consumed < total {
                if produced < total {
                    let written = p.write_block_from(&current, offset).unwrap();
                    offset = written.next_frame;
                    produced += written.written_frames;
                    if written.remaining_frames == 0 && produced < total {
                        let n = chunks[step % chunks.len()].min(total - produced);
                        current = block(f, produced, n);
                        offset = 0;
                    }
                }
                let request = chunks[(step + 3) % chunks.len()];
                let read = c.read_into(&mut output[..request * ch]).unwrap();
                verify(&output[..read.read_frames * ch], consumed, ch);
                consumed += read.read_frames;
                assert_eq!(produced, consumed + c.queued_frames());
                assert_eq!(p.capacity_frames(), capacity);
                step += 1;
                assert!(step < 100000);
            }
            assert_eq!(produced, total);
            assert_eq!(p.queued_frames(), 0);
            rows.push(format!("{{\"channels\":{ch},\"capacity_frames\":{capacity},\"frames\":{total},\"wraps\":{},\"lost\":0,\"duplicate\":0,\"reordered\":0,\"corrupt\":0}}",total/capacity));
        }
    }
    eprintln!("AE25_WRAP [{}]", rows.join(","));
}
#[test]
fn oversized_block_and_pcm_allocation_reuse_do_not_couple_block_to_ring_capacity() {
    let f = format(L::Stereo);
    let mut source = block(f, 0, 4096);
    let pointer = source.samples().as_ptr();
    let (mut p, mut c) = PcmRingBuffer::new(f, 1024).unwrap().split();
    let mut out = [0.0; 2048];
    let mut offset = 0;
    while offset < source.frames() {
        let result = p.write_block_from(&source, offset).unwrap();
        assert!(result.written_frames > 0);
        let read = c.read_into(&mut out).unwrap();
        verify(&out[..read.read_frames * 2], offset, 2);
        offset = result.next_frame;
    }
    assert_eq!(offset, 4096);
    source.clear();
    source.resize_frames(4096).unwrap();
    pattern(&mut source, 4096);
    assert_eq!(source.samples().as_ptr(), pointer);
    let result = p.write_block_from(&source, 4096).unwrap();
    assert_eq!(result.status, WriteStatus::Complete);
    assert_eq!(result.written_frames, 0);
}
#[test]
fn either_endpoint_may_outlive_the_other_without_media_eof_or_dangling_storage() {
    let f = format(L::Stereo);
    let (mut p, mut c) = PcmRingBuffer::new(f, 3).unwrap().split();
    let source = block(f, 0, 3);
    p.write_block_from(&source, 0).unwrap();
    drop(source);
    drop(p);
    let mut out = [0.0; 6];
    assert_eq!(c.read_into(&mut out).unwrap().read_frames, 3);
    verify(&out, 0, 2);
    assert_eq!(c.read_into(&mut out).unwrap().read_frames, 0);
    let (mut p, c) = PcmRingBuffer::new(f, 3).unwrap().split();
    drop(c);
    let source = block(f, 0, 3);
    assert_eq!(p.write_block_from(&source, 0).unwrap().written_frames, 3);
    assert_eq!(
        p.write_block_from(&source, 0).unwrap().status,
        WriteStatus::Full
    );
}
