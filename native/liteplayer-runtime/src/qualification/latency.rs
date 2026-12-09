//! Observation only, private test binary. Never called by the audio callback.
use super::*;
use std::sync::OnceLock;
struct Trace {
    origin: Instant,
    events: Vec<(Instant, &'static str, u64, u64)>,
}
static ENABLED: AtomicBool = AtomicBool::new(false);
static TRACE: OnceLock<Mutex<Trace>> = OnceLock::new();
pub(crate) fn begin() {
    assert!(!ENABLED.swap(true, Ordering::AcqRel));
    assert!(
        TRACE
            .set(Mutex::new(Trace {
                origin: Instant::now(),
                events: Vec::with_capacity(16384)
            }))
            .is_ok()
    );
}
pub(crate) fn note(kind: &'static str, command: u64, generation: u64) {
    if !ENABLED.load(Ordering::Acquire) {
        return;
    }
    let at = Instant::now();
    let mut t = TRACE.get().unwrap().lock().unwrap();
    assert!(t.events.len() < 16384, "latency trace bound");
    t.events.push((at, kind, command, generation));
}
pub(crate) fn save_spans(trace: &AcceptedTrace, out: &std::path::Path) {
    if !ENABLED.load(Ordering::Acquire) {
        return;
    }
    use std::io::Write;
    let t = TRACE.get().unwrap().lock().unwrap();
    let mut f = fs::File::create(out.join("callback-timing.tsv")).unwrap();
    writeln!(f,"epoch\tfirst_frame\tframes\tmedia\tplan\told_prefix\tnew_media\tfilled_ns\taccepted_ns\tcallback_ns").unwrap();
    for s in &trace.spans[..trace.span_count] {
        writeln!(
            f,
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
            s.epoch,
            s.first_frame,
            s.frames,
            s.media,
            s.plan,
            s.old_prefix,
            s.new_media,
            s.filled_at.unwrap().duration_since(t.origin).as_nanos(),
            s.accepted_at.unwrap().duration_since(t.origin).as_nanos(),
            s.callback_ns
        )
        .unwrap();
    }
}
pub(crate) fn finish(out: &std::path::Path) {
    if !ENABLED.load(Ordering::Acquire) {
        return;
    }
    use std::io::Write;
    ENABLED.store(false, Ordering::Release);
    let mut t = TRACE.get().unwrap().lock().unwrap();
    t.events.sort_by_key(|e| e.0);
    let mut f = fs::File::create(out.join("latency-events.tsv")).unwrap();
    writeln!(f, "ns\tevent\tcommand\tgeneration").unwrap();
    for (at, kind, command, generation) in &t.events {
        writeln!(
            f,
            "{}\t{kind}\t{command}\t{generation}",
            at.duration_since(t.origin).as_nanos()
        )
        .unwrap();
    }
}
