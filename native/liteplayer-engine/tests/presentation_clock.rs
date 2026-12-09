#![forbid(unsafe_code)]
use liteplayer_core::{DurationKnowledge, MediaDuration, MediaTimelineEpoch};
use liteplayer_engine::*;
fn p(ms: u64) -> MediaPosition {
    MediaPosition::from_millis(ms)
}
fn t(ms: u64) -> MonotonicTime {
    MonotonicTime::from_nanos(u128::from(ms) * 1_000_000)
}
fn e(n: u64) -> MediaTimelineEpoch {
    MediaTimelineEpoch::new(n).unwrap()
}
fn anchored(pos: u64, duration: DurationKnowledge) -> PresentationClock {
    let mut c = PresentationClock::new();
    c.anchor_new_epoch(e(1), p(pos), t(100000), duration)
        .unwrap();
    c
}
#[test]
fn initial_unknown_then_source_open_anchor_is_frozen() {
    let mut c = PresentationClock::new();
    assert_eq!(c.position_at(t(0)), Ok(None));
    c.anchor_new_epoch(e(1), p(10000), t(100000), DurationKnowledge::Unknown)
        .unwrap();
    assert_eq!(c.position_at(t(100500)).unwrap().unwrap().media, p(10000));
    assert_eq!(c.mode(), PresentationMode::Frozen);
}
#[test]
fn logical_start_pause_resume_uses_fresh_anchor_without_native_inputs() {
    let mut c = anchored(10000, DurationKnowledge::Unknown);
    c.start(e(1), t(100000), p(20000)).unwrap();
    assert_eq!(c.position_at(t(100500)).unwrap().unwrap().media, p(10500));
    c.freeze(e(1), t(100500)).unwrap();
    assert_eq!(c.position_at(t(130500)).unwrap().unwrap().media, p(10500));
    c.start(e(1), t(130500), p(20000)).unwrap();
    assert_eq!(c.position_at(t(131500)).unwrap().unwrap().media, p(11500));
    assert_eq!(c.position_at(t(131500)).unwrap().unwrap().epoch, e(1));
}
#[test]
fn nanosecond_precision_survives_repeated_freeze_resume() {
    let mut c = PresentationClock::new();
    c.anchor_new_epoch(e(1), p(0), t(0), DurationKnowledge::Unknown)
        .unwrap();
    for i in 0..100u128 {
        c.start(e(1), MonotonicTime::from_nanos(i * 3), p(1000))
            .unwrap();
        c.freeze(e(1), MonotonicTime::from_nanos(i * 3 + 1))
            .unwrap();
    }
    assert_eq!(
        c.position_at(MonotonicTime::from_nanos(300))
            .unwrap()
            .unwrap()
            .media
            .as_nanos(),
        100
    );
}
#[test]
fn actual_seek_forward_backward_and_new_track_use_new_epochs() {
    let mut c = anchored(40000, DurationKnowledge::Unknown);
    c.anchor_new_epoch(e(2), p(119940), t(100100), DurationKnowledge::Unknown)
        .unwrap();
    assert_eq!(c.position_at(t(100100)).unwrap().unwrap().media, p(119940)); // actual differs from120s preview
    c.anchor_new_epoch(e(3), p(59940), t(100200), DurationKnowledge::Unknown)
        .unwrap();
    assert_eq!(c.position_at(t(100200)).unwrap().unwrap().media, p(59940));
    c.anchor_new_epoch(e(4), p(0), t(100300), DurationKnowledge::Unknown)
        .unwrap();
    assert_eq!(c.position_at(t(100300)).unwrap().unwrap().media, p(0));
}
#[test]
fn stale_events_and_old_query_times_are_atomic_errors() {
    let mut c = anchored(0, DurationKnowledge::Unknown);
    c.anchor_new_epoch(e(2), p(60000), t(100100), DurationKnowledge::Unknown)
        .unwrap();
    let before = c.clone();
    assert_eq!(
        c.freeze(e(1), t(100200)),
        Err(PresentationError::StaleEpoch)
    );
    assert_eq!(c, before);
    assert_eq!(
        c.anchor_new_epoch(e(1), p(0), t(100200), DurationKnowledge::Unknown),
        Err(PresentationError::StaleEpoch)
    );
    assert_eq!(c, before);
    assert_eq!(
        c.position_at(t(100099)),
        Err(PresentationError::TimeBackwards)
    );
    assert_eq!(c, before);
    c.position_at(t(100200)).unwrap();
    let before = c.clone();
    assert_eq!(
        c.start(e(2), t(100100), p(61000)),
        Err(PresentationError::TimeBackwards)
    );
    assert_eq!(c, before);
}
#[test]
fn expired_media_horizon_freezes_without_catch_up_or_eof() {
    let mut c = anchored(0, DurationKnowledge::Unknown);
    c.start(e(1), t(100000), p(500)).unwrap();
    assert_eq!(
        c.extend_horizon(e(1), t(100500), p(2000)),
        Err(PresentationError::PermissionExpired)
    );
    assert_eq!(c.position_at(t(200000)).unwrap().unwrap().media, p(500));
    assert_eq!(c.mode(), PresentationMode::Frozen);
    c.start(e(1), t(200000), p(2000)).unwrap();
    assert_eq!(c.position_at(t(200100)).unwrap().unwrap().media, p(600));
}
#[test]
fn unexpired_grants_extend_without_resetting_original_anchor() {
    let mut c = anchored(0, DurationKnowledge::Unknown);
    c.start(e(1), t(100000), p(500)).unwrap();
    c.extend_horizon(e(1), t(100250), p(2000)).unwrap();
    assert_eq!(c.position_at(t(100750)).unwrap().unwrap().media, p(750));
    assert_eq!(
        c.extend_horizon(e(1), t(100800), p(1999)),
        Err(PresentationError::InvalidHorizon)
    );
}
#[test]
fn exact_duration_is_a_validated_boundary_estimate_is_not_a_cap() {
    let mut c = anchored(
        0,
        DurationKnowledge::Exact(MediaDuration::from_millis(1000)),
    );
    assert_eq!(
        c.start(e(1), t(100000), p(1001)),
        Err(PresentationError::BeyondDuration)
    );
    c.start(e(1), t(100000), p(1000)).unwrap();
    assert_eq!(c.position_at(t(200000)).unwrap().unwrap().media, p(1000));
    assert_eq!(c.mode(), PresentationMode::Frozen); // not automaticEnded
    let mut c = anchored(
        2000,
        DurationKnowledge::Estimated(MediaDuration::from_millis(1000)),
    );
    c.start(e(1), t(100000), p(3000)).unwrap();
    assert_eq!(c.position_at(t(100500)).unwrap().unwrap().media, p(2500));
    assert_eq!(
        c.duration(),
        DurationKnowledge::Estimated(MediaDuration::from_millis(1000))
    );
}
#[test]
fn explicit_end_freezes_and_recovery_reanchors_without_epoch_change() {
    let mut c = anchored(73200, DurationKnowledge::Unknown);
    c.reanchor_forward(e(1), p(73200), t(100100)).unwrap();
    assert_eq!(
        c.reanchor_forward(e(1), p(73199), t(100200)),
        Err(PresentationError::PositionBackwards)
    );
    c.start(e(1), t(100100), p(74000)).unwrap();
    c.end(e(1), p(74000), t(100900)).unwrap();
    assert_eq!(c.mode(), PresentationMode::Ended);
    assert_eq!(c.position_at(t(200000)).unwrap().unwrap().media, p(74000));
    assert_eq!(
        c.start(e(1), t(200000), p(75000)),
        Err(PresentationError::InvalidMode)
    );
}
#[test]
fn later_queries_are_monotonic_within_one_permitted_epoch() {
    let mut c = anchored(10000, DurationKnowledge::Unknown);
    c.start(e(1), t(100000), p(20000)).unwrap();
    let mut previous = p(10000);
    for step in 0..20000u64 {
        let value = c.position_at(t(100000 + step)).unwrap().unwrap().media;
        assert!(value >= previous && value <= p(20000));
        previous = value;
    }
}
#[test]
fn long_tracks_and_timestamp_overflow_are_deterministic() {
    for hours in [24, 100, 1000] {
        let ms = hours * 3600 * 1000;
        let mut c = PresentationClock::new();
        c.anchor_new_epoch(e(1), p(0), t(0), DurationKnowledge::Unknown)
            .unwrap();
        c.start(e(1), t(0), p(ms + 1)).unwrap();
        assert_eq!(c.position_at(t(ms)).unwrap().unwrap().media, p(ms));
    }
    assert_eq!(
        MonotonicTime::from_nanos(u128::MAX).checked_add(MediaDuration::from_nanos(1).unwrap()),
        Err(PresentationError::Overflow)
    );
    let mut c = PresentationClock::new();
    c.anchor_new_epoch(
        e(1),
        p(0),
        MonotonicTime::from_nanos(u128::MAX - 1),
        DurationKnowledge::Unknown,
    )
    .unwrap();
    c.start(e(1), MonotonicTime::from_nanos(u128::MAX - 1), p(1))
        .unwrap();
    assert_eq!(
        c.position_at(MonotonicTime::from_nanos(u128::MAX))
            .unwrap()
            .unwrap()
            .media
            .as_nanos(),
        1
    );
}
#[test]
fn closed_source_cannot_reuse_an_old_epoch() {
    let mut c = anchored(0, DurationKnowledge::Unknown);
    c.clear(t(100001)).unwrap();
    assert_eq!(c.position_at(t(100002)), Ok(None));
    assert_eq!(
        c.anchor_new_epoch(e(1), p(0), t(100003), DurationKnowledge::Unknown),
        Err(PresentationError::StaleEpoch)
    );
    c.anchor_new_epoch(e(2), p(0), t(100003), DurationKnowledge::Unknown)
        .unwrap();
}
