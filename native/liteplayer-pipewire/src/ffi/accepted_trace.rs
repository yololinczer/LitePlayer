//! Bounded optional audit of successful native queue publication, not fill.
use liteplayer_audio::{OutputFill, handoff::HandoffAcceptance};
use std::{cell::RefCell, time::Instant};

#[derive(Clone, Copy, Debug, Default)]
pub struct AcceptedSpan {
    pub epoch: u64,
    pub first_frame: usize,
    pub frames: usize,
    pub media: usize,
    pub silence: usize,
    pub plan: u64,
    pub old_prefix: usize,
    pub new_media: usize,
    pub filled_at: Option<Instant>,
    pub accepted_at: Option<Instant>,
    pub callback_ns: u64,
}
pub struct AcceptedTrace {
    pub samples: Box<[f32]>,
    pub spans: Box<[AcceptedSpan]>,
    pub sample_count: usize,
    pub span_count: usize,
    pub rejected_buffers: u64,
    pub overflow: bool,
    staged: Box<[f32]>,
    fill: Option<OutputFill>,
    callback_start: Option<Instant>,
    filled_at: Option<Instant>,
}
thread_local! {
    static TRACE: RefCell<Option<AcceptedTrace>> = const { RefCell::new(None) };
}
pub fn begin_accepted_trace(frames: usize, buffers: usize) {
    assert!(!super::diagnostics::callback_active());
    assert!(frames <= 3_000_000 && buffers <= 32_768);
    TRACE.with(|s| {
        let mut s = s.borrow_mut();
        assert!(s.is_none());
        *s = Some(AcceptedTrace {
            samples: vec![0.0; frames * 2].into_boxed_slice(),
            spans: vec![AcceptedSpan::default(); buffers].into_boxed_slice(),
            sample_count: 0,
            span_count: 0,
            rejected_buffers: 0,
            overflow: false,
            staged: vec![0.0; 32_768 * 2].into_boxed_slice(),
            fill: None,
            callback_start: None,
            filled_at: None,
        });
    });
}
pub fn take_accepted_trace() -> Option<AcceptedTrace> {
    assert!(!super::diagnostics::callback_active());
    TRACE.with(|s| s.borrow_mut().take())
}
pub fn accepted_handoffs() -> usize {
    TRACE.with(|s| {
        s.borrow().as_ref().map_or(0, |t| {
            t.spans[..t.span_count]
                .iter()
                .filter(|s| s.plan != 0)
                .count()
        })
    })
}
pub(super) fn callback_start() {
    TRACE.with(|s| {
        if let Some(t) = s.borrow_mut().as_mut() {
            t.callback_start = Some(Instant::now());
        }
    });
}
pub(super) fn stage(samples: &[f32], fill: OutputFill) {
    TRACE.with(|s| {
        if let Some(t) = s.borrow_mut().as_mut() {
            t.fill = None;
            if samples.len() > t.staged.len() {
                t.overflow = true;
                return;
            }
            t.staged[..samples.len()].copy_from_slice(samples);
            t.fill = Some(fill);
            t.filled_at = Some(Instant::now());
        }
    });
}
pub(super) fn publish(accepted: bool, epoch: u64) {
    TRACE.with(|s| {
        if let Some(t) = s.borrow_mut().as_mut() {
            let Some(fill) = t.fill.take() else {
                t.overflow = true;
                return;
            };
            if !accepted {
                t.rejected_buffers += 1;
                return;
            }
            let n = fill.requested_frames * 2;
            if t.sample_count + n > t.samples.len() || t.span_count == t.spans.len() {
                t.overflow = true;
                return;
            }
            t.samples[t.sample_count..t.sample_count + n].copy_from_slice(&t.staged[..n]);
            let accepted_at = Instant::now();
            t.spans[t.span_count] = AcceptedSpan {
                filled_at: t.filled_at,
                accepted_at: Some(accepted_at),
                callback_ns: t.callback_start.map_or(0, |s| {
                    accepted_at
                        .duration_since(s)
                        .as_nanos()
                        .min(u64::MAX as u128) as u64
                }),
                epoch,
                first_frame: t.sample_count / 2,
                frames: fill.requested_frames,
                media: fill.media_frames,
                silence: fill.silent_frames,
                ..AcceptedSpan::default()
            };
            t.sample_count += n;
            t.span_count += 1;
        }
    });
}
pub(super) fn handoff(notice: HandoffAcceptance) {
    TRACE.with(|s| {
        if let Some(t) = s.borrow_mut().as_mut() {
            if t.span_count == 0 {
                t.overflow = true;
                return;
            }
            let span = &mut t.spans[t.span_count - 1];
            span.plan = notice.plan;
            span.old_prefix = notice.old_prefix_frames;
            span.new_media = notice.new_media_frames;
        }
    });
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejected_native_publication_never_enters_accepted_pcm() {
        begin_accepted_trace(4, 2);
        let fill = OutputFill {
            requested_frames: 2,
            media_frames: 2,
            silent_frames: 0,
        };
        stage(&[1., 2., 3., 4.], fill);
        publish(false, 9);
        stage(&[5., 6., 7., 8.], fill);
        publish(true, 9);
        let t = take_accepted_trace().unwrap();
        assert_eq!(t.rejected_buffers, 1);
        assert_eq!(t.span_count, 1);
        assert_eq!(&t.samples[..t.sample_count], &[5., 6., 7., 8.]);
        assert!(!t.overflow);
    }
}
