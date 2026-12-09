//! Test-only independent streaming PCM reference; never enters PreparedSource.
#![forbid(unsafe_code)]
#[path = "ae30/reference.rs"]
mod reference;
fn main() {
    let mut frames = 0;
    let mut hash = 14695981039346656037;
    for path in std::env::args().skip(1) {
        let (n, h) = reference::reference(&path, hash).unwrap();
        frames += n;
        hash = h;
    }
    println!("{{\"frames\":{frames},\"hash\":{hash}}}");
}
