#![forbid(unsafe_code)]
use liteplayer_core::PcmBlock;
pub struct Sine {
    phase: f64,
    step: f64,
    amplitude: f32,
}
impl Sine {
    pub fn new(frequency: f64, amplitude: f32) -> Self {
        Self {
            phase: 0.,
            step: std::f64::consts::TAU * frequency / 48000.,
            amplitude,
        }
    }
    pub fn fill(&mut self, block: &mut PcmBlock, frames: usize) {
        block
            .resize_frames(frames)
            .expect("diagnostic reusable block capacity");
        for lr in block.samples_mut().as_chunks_mut::<2>().0 {
            let sample = self.phase.sin() as f32 * self.amplitude;
            lr.fill(sample);
            self.phase += self.step;
            if self.phase >= std::f64::consts::TAU {
                self.phase -= std::f64::consts::TAU;
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_core::{PcmChannelLayout, PcmFormat};
    #[test]
    fn reusable_chunks_are_deterministic_and_phase_continuous() {
        let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let mut whole = PcmBlock::with_capacity(f, 1024).unwrap();
        Sine::new(440., 0.1).fill(&mut whole, 1024);
        let mut split = PcmBlock::with_capacity(f, 1024).unwrap();
        let mut sine = Sine::new(440., 0.1);
        sine.fill(&mut split, 513);
        assert_eq!(split.samples(), &whole.samples()[..1026]);
        sine.fill(&mut split, 511);
        assert_eq!(split.samples(), &whole.samples()[1026..]);
        assert!(
            whole
                .samples()
                .iter()
                .all(|x| x.is_finite() && x.abs() <= 0.1)
        );
    }
}
