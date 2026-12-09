#![forbid(unsafe_code)]
use liteplayer_core::*;

#[test]
fn legacy_milliseconds_keep_full_range_and_nanoseconds_keep_fraction() {
    for ms in [0, 1, 999, 1000, u64::MAX] {
        let p = MediaPosition::from_millis(ms);
        assert_eq!(p.as_millis(), ms);
        assert_eq!(p.as_nanos(), u128::from(ms) * 1_000_000);
    }
    let p = MediaPosition::from_nanos(1_999_999).unwrap();
    assert_eq!(p.as_millis(), 1);
    assert_eq!(p.as_nanos(), 1_999_999);
    assert_eq!(
        MediaPosition::from_nanos(MAX_MEDIA_TIME_NANOS)
            .unwrap()
            .as_millis(),
        u64::MAX
    );
    assert_eq!(
        MediaPosition::from_nanos(MAX_MEDIA_TIME_NANOS + 1),
        Err(MediaTimeError::Overflow)
    );
}
#[test]
fn checked_quantities_cannot_wrap_or_turn_backwards() {
    let max = MediaPosition::from_nanos(MAX_MEDIA_TIME_NANOS).unwrap();
    assert_eq!(
        max.checked_add(MediaDuration::from_nanos(1).unwrap()),
        Err(MediaTimeError::Overflow)
    );
    assert_eq!(
        MediaPosition::ZERO.duration_since(MediaPosition::from_millis(1)),
        Err(MediaTimeError::Backwards)
    );
    assert_eq!(
        MediaPosition::from_millis(2).duration_since(MediaPosition::from_millis(1)),
        Ok(MediaDuration::from_millis(1))
    );
    assert_eq!(
        MediaDuration::from_nanos(MAX_MEDIA_TIME_NANOS + 1),
        Err(MediaTimeError::Overflow)
    );
}
#[test]
fn exact_source_time_bases_map_to_one_second() {
    for den in [48000, 44100, 1000, 90000] {
        let b = SourceTimeBase::new(1, den).unwrap();
        let origin = SourceTimestamp::new(0, b);
        assert_eq!(
            SourceTimestamp::new(i64::from(den), b)
                .normalize_against(origin)
                .unwrap()
                .as_nanos(),
            1_000_000_000
        );
    }
    assert_eq!(SourceTimeBase::new(2, 96000), SourceTimeBase::new(1, 48000));
    assert_eq!(
        SourceTimeBase::new(0, 1),
        Err(MediaTimeError::InvalidTimeBase)
    );
    assert_eq!(
        SourceTimeBase::new(1, 0),
        Err(MediaTimeError::InvalidTimeBase)
    );
}
#[test]
fn signed_and_nonzero_origins_normalize_before_rounding() {
    let b = SourceTimeBase::new(1, 48000).unwrap();
    let negative = SourceTimestamp::new(-1024, b);
    assert_eq!(
        negative.normalize_against(negative),
        Ok(MediaPosition::ZERO)
    );
    assert_eq!(
        SourceTimestamp::new(46976, b).normalize_against(negative),
        Ok(MediaPosition::from_millis(1000))
    );
    assert_eq!(
        SourceTimestamp::new(-1025, b).normalize_against(negative),
        Err(MediaTimeError::BeforeOrigin)
    );
    let b = SourceTimeBase::new(1, 1000).unwrap();
    let origin = SourceTimestamp::new(7300, b);
    assert_eq!(
        SourceTimestamp::new(7320, b).normalize_against(origin),
        Ok(MediaPosition::from_millis(20))
    );
}
#[test]
fn distinct_time_bases_and_fractional_source_ticks_are_preserved() {
    let a = SourceTimeBase::new(1, 48000).unwrap();
    let b = SourceTimeBase::new(1, 90000).unwrap();
    assert_eq!(
        SourceTimestamp::new(96000, a).normalize_against(SourceTimestamp::new(90000, b)),
        Ok(MediaPosition::from_millis(1000))
    );
    let b = SourceTimeBase::new(1, 44100).unwrap();
    assert_eq!(
        SourceTimestamp::new(1, b)
            .normalize_against(SourceTimestamp::new(0, b))
            .unwrap()
            .as_nanos(),
        22675
    );
    let base = SourceTimestamp::new(1, b);
    assert_eq!(
        SourceTimestamp::new(2, b)
            .normalize_against(base)
            .unwrap()
            .as_nanos(),
        22675
    ); // subtract then round, not round each absolute PTS
}
#[test]
fn source_extremes_and_long_tracks_have_checked_results() {
    let b = SourceTimeBase::new(u32::MAX, 1).unwrap();
    assert_eq!(
        SourceTimestamp::new(i64::MAX, b).normalize_against(SourceTimestamp::new(i64::MIN, b)),
        Err(MediaTimeError::Overflow)
    );
    let b = SourceTimeBase::new(1, 48000).unwrap();
    for hours in [24i64, 100, 1000] {
        let pts = hours * 3600 * 48000;
        assert_eq!(
            SourceTimestamp::new(pts, b)
                .normalize_against(SourceTimestamp::new(0, b))
                .unwrap()
                .as_nanos(),
            hours as u128 * 3600 * 1_000_000_000
        );
    }
    assert!(MediaTimelineEpoch::new(0).is_none());
    assert_eq!(
        MediaTimelineEpoch::new(u64::MAX).unwrap().checked_next(),
        None
    );
}
#[test]
fn absolute_sample_anchors_avoid_per_block_rounding_drift() {
    let b = SourceTimeBase::new(1, 44100).unwrap();
    let origin = SourceTimestamp::new(0, b);
    let end = SourceTimestamp::new(44100, b)
        .normalize_against(origin)
        .unwrap();
    assert_eq!(end.as_nanos(), 1_000_000_000);
    // Rounding each source sample and summing would lose32500ns; do not use it as timeline truth.
    assert_ne!(22675u128 * 44100, end.as_nanos());
}
