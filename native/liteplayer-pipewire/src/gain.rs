//! Owner-thread target, bounded in-place output gain. No atomics are needed:
//! PipeWire dispatch and commands are serialized on the same owning thread.
#![forbid(unsafe_code)]
const RAMP_FRAMES: u32 = 480; // output is fixed 48k stereo: 10ms
pub(crate) struct OutputGain {
    current: f32,
    target: f32,
    remaining: u32,
}
impl OutputGain {
    pub(crate) fn new() -> Self {
        Self {
            current: 1.,
            target: 1.,
            remaining: 0,
        }
    }
    pub(crate) fn set(&mut self, volume: f32, muted: bool, running: bool) {
        let target = if muted { 0. } else { volume };
        if !running {
            self.current = target;
            self.target = target;
            self.remaining = 0;
        } else if target != self.target {
            self.target = target;
            self.remaining = RAMP_FRAMES;
        }
    }
    pub(crate) fn apply(&mut self, samples: &mut [f32]) {
        if self.remaining == 0 && self.current == 1. {
            return;
        }
        for pair in samples.as_chunks_mut::<2>().0 {
            if self.remaining > 0 {
                self.current += (self.target - self.current) / self.remaining as f32;
                self.remaining -= 1;
                if self.remaining == 0 {
                    self.current = self.target;
                }
            }
            pair[0] *= self.current;
            pair[1] *= self.current;
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn known_amplitudes_mute_and_before_activation_are_exact() {
        let mut g = OutputGain::new();
        let mut pcm = [0.2_f32, -0.4];
        g.set(0.5, false, false);
        g.apply(&mut pcm);
        assert_eq!(pcm, [0.1, -0.2]);
        g.set(0.7, true, false);
        g.apply(&mut pcm);
        assert_eq!(pcm, [0., 0.]);
        g.set(0.7, false, false);
        let mut pcm = [1., -1.];
        g.apply(&mut pcm);
        assert_eq!(pcm, [0.7, -0.7]);
    }
    #[test]
    fn each_transition_is_bounded_monotonic_and_retargetable_without_step() {
        for (start, end) in [(1., 0.), (0., 1.), (0.2, 0.8)] {
            let mut g = OutputGain::new();
            g.set(start, false, false);
            g.set(end, false, true);
            let mut pcm = [1_f32; 960];
            g.apply(&mut pcm);
            let mut last = start;
            for pair in pcm.as_chunks::<2>().0 {
                assert_eq!(pair[0], pair[1]);
                assert!((pair[0] - last).abs() < 0.0021);
                assert!((pair[0] - last) * (end - start) >= 0.);
                last = pair[0];
            }
            assert_eq!(last, end);
            assert_eq!(g.remaining, 0);
            g.set(start, false, true);
            g.apply(&mut pcm[..32]);
            let before = g.current;
            g.set(end, false, true);
            let mut next = [1., 1.];
            g.apply(&mut next);
            assert!((next[0] - before).abs() < 0.0021);
            // A paused target replaces an unfinished ramp before reactivation.
            g.set(0.42, false, false);
            g.apply(&mut next);
            assert_eq!(g.remaining, 0);
            assert_eq!(g.current, 0.42);
        }
    }
    #[test]
    fn callback_partition_does_not_change_envelope_and_silence_stays_zero() {
        let mut a = OutputGain::new();
        let mut b = OutputGain::new();
        a.set(0., false, true);
        b.set(0., false, true);
        let mut whole = [1_f32; 1200];
        let mut split = whole;
        a.apply(&mut whole);
        for chunk in split.chunks_mut(74) {
            b.apply(chunk);
        }
        assert_eq!(whole, split);
        let mut silence = [0_f32; 100];
        b.set(1., false, true);
        b.apply(&mut silence);
        assert_eq!(silence, [0.; 100]);
    }
}
