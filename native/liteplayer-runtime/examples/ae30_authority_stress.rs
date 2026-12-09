//! Synthetic authority/clock/selector composition; no real-time track waits.
#![forbid(unsafe_code)]
use liteplayer_audio::{PcmConsumer, PcmRingBuffer, handoff::PcmSourceSelector};
use liteplayer_core::{DurationKnowledge, MediaPosition, PcmBlock, PcmChannelLayout, PcmFormat};
use liteplayer_engine::prepared::PreparedLifecycle;
use liteplayer_engine::{
    CancellationToken, CommittedSourceHandoff, MonotonicTime, PlaybackCommand, QuiescenceError,
    SessionController, SessionResources, SourceId,
};
use liteplayer_runtime::*;
struct Empty;
impl SessionResources for Empty {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        Ok(())
    }
}
fn ring(value: f32) -> PcmConsumer {
    let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (mut p, c) = PcmRingBuffer::new(f, 512).unwrap().split();
    let mut b = PcmBlock::with_capacity(f, 512).unwrap();
    b.resize_frames(512).unwrap();
    b.samples_mut().fill(value);
    p.write_block_from(&b, 0).unwrap();
    c
}
fn main() {
    let native = std::num::NonZeroU64::new(1).unwrap();
    let at = MonotonicTime::from_nanos;
    let mut sessions = SessionController::new();
    sessions
        .apply(
            PlaybackCommand::Open {
                source: SourceId::new(1),
            },
            at(0),
        )
        .unwrap();
    sessions.construct(|_| Ok(Empty), at(0)).unwrap();
    let g = sessions.current().unwrap().generation();
    sessions.bind_output(g, native).unwrap();
    sessions.apply(PlaybackCommand::Play, at(0)).unwrap();
    sessions
        .anchor_presentation(g, MediaPosition::ZERO, at(0), DurationKnowledge::Unknown)
        .unwrap();
    sessions
        .start_presentation(g, at(0), MediaPosition::from_millis(100000))
        .unwrap();
    let mut identity = SourceIdentity {
        canonical: [1; 16],
        queue_entry: [2; 16],
        selected: [3; 32],
        representation: [4; 32],
    };
    let mut revision = 1;
    let mut model = PreparedLifecycle::default();
    let mut selector = PcmSourceSelector::new(ring(0.));
    let mut output = [0.; 1024];
    selector.fill_or_silence(&mut output).unwrap();
    assert!(selector.accept().unwrap().is_none());
    for i in 1..=3000_u64 {
        let current = sessions.current().unwrap();
        let active = ActiveAuthority {
            generation: current.generation(),
            media_epoch: current.media_epoch(),
            source_revision: revision,
            identity,
        };
        let successor = i % 2 == 0;
        let mut target = identity;
        target.selected[..8].copy_from_slice(&i.to_le_bytes());
        if successor {
            target.canonical[..8].copy_from_slice(&(i + 100).to_le_bytes());
            target.queue_entry[..8].copy_from_slice(&(i + 1000).to_le_bytes());
        }
        // The synthetic source contract grants exactly one nonempty finite512-frame
        // segment. This tests lifecycle authority, not AAC/whole-recording alignment.
        let spec = PreparationSpec {
            expected: active,
            target,
            semantics: if successor {
                PreparationTarget::Successor
            } else {
                PreparationTarget::Continuation {
                    canonical_frame: 512,
                }
            },
            alignment: AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        };
        let source = model.begin(spec).unwrap();
        model
            .ready(source, active, if successor { 0 } else { 512 }, 512, true)
            .unwrap();
        let plan = model
            .arm(
                source,
                active,
                if successor {
                    HandoffBoundary::ActiveTerminal
                } else {
                    HandoffBoundary::CanonicalFrame(512)
                },
            )
            .unwrap();
        model.check_commit(plan, active).unwrap();
        let boundary = selector.accepted_media_frames();
        assert!(
            selector
                .arm(ring(i as f32), plan.id.get(), boundary, Some(512))
                .is_ok()
        );
        let fill = selector.fill_or_silence(&mut output).unwrap();
        assert_eq!(fill.silent_frames, 0);
        assert!(output.iter().all(|&v| v == i as f32));
        assert_eq!(selector.accept().unwrap().unwrap().plan, plan.id.get());
        selector.take_commit().unwrap();
        drop(selector.retire());
        let before = sessions
            .presentation_at(at(u128::from(i)))
            .unwrap()
            .unwrap()
            .media;
        let mut retired = sessions
            .commit_handoff(
                CommittedSourceHandoff {
                    expected_generation: active.generation,
                    expected_epoch: active.media_epoch,
                    successor,
                    source: SourceId::new(i + 1),
                    token: CancellationToken::new(),
                    resources: Empty,
                    native_epoch: native,
                    duration: DurationKnowledge::Unknown,
                    horizon: MediaPosition::from_millis(100000),
                    paused: false,
                },
                at(u128::from(i)),
            )
            .unwrap();
        model.committed(plan, active).unwrap();
        assert!(model.committed(plan, active).is_err());
        retired.quiesce_handoff().unwrap();
        let now = sessions.current().unwrap();
        assert_eq!(
            now.generation().get(),
            active.generation.get() + u64::from(successor)
        );
        assert!(now.media_epoch() > active.media_epoch);
        assert_eq!(
            sessions
                .presentation_at(at(u128::from(i)))
                .unwrap()
                .unwrap()
                .media,
            if successor {
                MediaPosition::ZERO
            } else {
                before
            }
        );
        revision = if successor { 1 } else { revision + 1 };
        identity = target;
        model.retired();
    }
    assert_eq!(model.counters().committed, 3000);
    println!(
        "AE30_AUTHORITY_STRESS {{\"handoffs\":3000,\"continuations\":1500,\"successors\":1500,\"duplicate_commits\":0,\"wrong_frames\":0,\"retirements\":3000,\"output_epoch\":1}}"
    );
}
