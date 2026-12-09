#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
fn main() {
    liteplayer_runtime::resource_probe::run();
}
#[cfg(not(feature = "diagnostics"))]
fn main() {
    eprintln!("enable diagnostics");
}
