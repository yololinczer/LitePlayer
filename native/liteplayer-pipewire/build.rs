#![forbid(unsafe_code)]
fn main() {
    let sdk = pkg_config::Config::new()
        .atleast_version("1.0")
        .probe("libpipewire-0.3")
        .expect("system PipeWire SDK required for native diagnostic build");
    let spa = pkg_config::Config::new()
        .probe("libspa-0.2")
        .expect("system SPA SDK required");
    println!("cargo:rerun-if-changed=src/ffi/helpers.c");
    println!("cargo:rerun-if-changed=src/ffi/route.c");
    println!("cargo:rerun-if-changed=src/ffi/route.h");
    println!("cargo:rerun-if-changed=src/ffi/resource.c");
    println!("cargo:rustc-env=LITEPLAYER_PW_HEADERS={}", sdk.version);
    let mut build = cc::Build::new();
    build
        .file("src/ffi/helpers.c")
        .file("src/ffi/route.c")
        .warnings(true)
        .extra_warnings(true);
    build
        .includes(sdk.include_paths)
        .includes(spa.include_paths);
    build.flag_if_supported("-fno-strict-aliasing");
    if std::env::var_os("CARGO_FEATURE_DIAGNOSTICS").is_some() {
        build.define("LITEPLAYER_PW_RESOURCE_DIAG", None);
        build.file("src/ffi/resource.c");
    }
    build.compile("liteplayer-pw-inline");
}
