#![forbid(unsafe_code)]
use liteplayer_core::{DurationKnowledge, MediaPosition, SourceId};
use liteplayer_engine::*;
struct Empty;
impl SessionResources for Empty {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        Ok(())
    }
}
fn at(ms: u128) -> MonotonicTime {
    MonotonicTime::from_nanos(ms * 1_000_000)
}
#[test]
fn accepted_media_grants_expire_without_starvation_catchup_and_pause_revokes_them() {
    let mut c = SessionController::<Empty>::new();
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(1),
        },
        at(0),
    )
    .unwrap();
    c.construct(|_| Ok(Empty), at(0)).unwrap();
    c.apply(PlaybackCommand::Play, at(0)).unwrap();
    let g = c.player().generation().unwrap();
    let epoch = c.current().unwrap().media_epoch();
    c.anchor_presentation(g, MediaPosition::ZERO, at(0), DurationKnowledge::Unknown)
        .unwrap();
    c.grant_presentation(g, epoch, at(0), MediaPosition::from_millis(100))
        .unwrap();
    c.grant_presentation(g, epoch, at(50), MediaPosition::from_millis(200))
        .unwrap();
    assert_eq!(
        c.presentation_at(at(150)).unwrap().unwrap().media,
        MediaPosition::from_millis(150)
    );
    let frozen = c.presentation_at(at(250)).unwrap().unwrap();
    assert_eq!(frozen.media, MediaPosition::from_millis(200));
    assert_eq!(frozen.mode, PresentationMode::Frozen);
    assert!(
        !c.grant_presentation(g, epoch, at(1000), MediaPosition::from_millis(200))
            .unwrap()
    );
    c.grant_presentation(g, epoch, at(2000), MediaPosition::from_millis(300))
        .unwrap();
    assert_eq!(
        c.presentation_at(at(2010)).unwrap().unwrap().media,
        MediaPosition::from_millis(210)
    );
    c.apply(PlaybackCommand::Pause, at(2010)).unwrap();
    assert!(
        !c.grant_presentation(g, epoch, at(3000), MediaPosition::from_millis(400))
            .unwrap()
    );
    assert_eq!(
        c.presentation_at(at(4000)).unwrap().unwrap().media,
        MediaPosition::from_millis(210)
    );
    c.apply(PlaybackCommand::Resume, at(4000)).unwrap();
    c.grant_presentation(g, epoch, at(5000), MediaPosition::from_millis(400))
        .unwrap();
    assert_eq!(
        c.presentation_at(at(5010)).unwrap().unwrap().media,
        MediaPosition::from_millis(220)
    );
}
#[test]
fn stale_media_grants_cannot_revive_replacement_or_seek_epoch() {
    let mut c = SessionController::<Empty>::new();
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(1),
        },
        at(0),
    )
    .unwrap();
    c.construct(|_| Ok(Empty), at(0)).unwrap();
    c.apply(PlaybackCommand::Play, at(0)).unwrap();
    let old_g = c.player().generation().unwrap();
    let old_epoch = c.current().unwrap().media_epoch();
    c.anchor_presentation(
        old_g,
        MediaPosition::ZERO,
        at(0),
        DurationKnowledge::Unknown,
    )
    .unwrap();
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(2),
        },
        at(1),
    )
    .unwrap();
    c.quiesce_retired().unwrap();
    c.construct(|_| Ok(Empty), at(1)).unwrap();
    c.apply(PlaybackCommand::Play, at(1)).unwrap();
    let g = c.player().generation().unwrap();
    let epoch = c.current().unwrap().media_epoch();
    c.anchor_presentation(
        g,
        MediaPosition::from_millis(10),
        at(1),
        DurationKnowledge::Unknown,
    )
    .unwrap();
    assert!(
        !c.grant_presentation(old_g, old_epoch, at(2), MediaPosition::from_millis(100))
            .unwrap()
    );
    assert!(
        !c.grant_presentation(g, old_epoch, at(2), MediaPosition::from_millis(100))
            .unwrap()
    );
    let p = c.presentation_at(at(3)).unwrap().unwrap();
    assert_eq!(p.epoch, epoch);
    assert_eq!(p.media, MediaPosition::from_millis(10));
    assert_eq!(p.mode, PresentationMode::Frozen);
}
