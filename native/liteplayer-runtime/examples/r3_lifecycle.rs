//! Frozen diagnostic lifecycle arms, never used by product playback.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_pipewire::{PipeWireRuntime, diagnostics as d};
    use liteplayer_runtime::PlaybackRuntime;
    fn tasks() -> String {
        let mut rows = Vec::new();
        for ent in std::fs::read_dir("/proc/self/task").unwrap().flatten() {
            let path = ent.path();
            let tid = ent.file_name().to_string_lossy().into_owned();
            if let (Ok(name), Ok(stat)) = (
                std::fs::read_to_string(path.join("comm")),
                std::fs::read_to_string(path.join("stat")),
            ) {
                let state = stat
                    .rsplit_once(") ")
                    .and_then(|v| v.1.chars().next())
                    .unwrap_or('?');
                rows.push(format!(
                    "{{\"tid\":{tid},\"name\":\"{}\",\"state\":\"{state}\"}}",
                    name.trim()
                ));
            }
        }
        format!("[{}]", rows.join(","))
    }
    fn sample(arm: &str, n: u64, tag: &str) {
        let m = d::memory();
        let rust = d::snapshot().rust_live_bytes;
        let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
        let t = tasks();
        let smaps = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        let val = |key: &str| {
            smaps
                .lines()
                .find_map(|l| {
                    l.strip_prefix(key)
                        .and_then(|s| s.split_whitespace().next())
                        .and_then(|s| s.parse::<u64>().ok())
                })
                .unwrap_or(0)
        };
        println!(
            "R3_LIFE {{\"pid\":{},\"arm\":\"{arm}\",\"cycle\":{n},\"tag\":\"{tag}\",\"rust_live\":{rust},\"mallinfo2\":{m:?},\"RSS\":{},\"Anonymous\":{},\"FD\":{fd},\"tasks\":{t}}}",
            std::process::id(),
            val("Rss:"),
            val("Anonymous:")
        );
    }
    fn infrastructure() {
        let (_wake, _reader) = std::os::unix::net::UnixDatagram::pair().unwrap();
        let (_tx, _rx) = std::sync::mpsc::sync_channel::<u64>(32);
    }
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let arm = &args[1];
        let count = args[2].parse::<u64>().unwrap();
        sample(arm, 0, "cold");
        for n in 1..=count {
            match arm.as_str() {
                "A" => infrastructure(),
                "Athread" => std::thread::Builder::new()
                    .name("r3-infra".into())
                    .spawn(infrastructure)
                    .unwrap()
                    .join()
                    .unwrap(),
                "B" | "trace" => {
                    let mut rt = PlaybackRuntime::new().unwrap();
                    if n == 1 {
                        sample(arm, n, "active");
                    }
                    let s = rt.shutdown().unwrap();
                    assert_eq!(s.diagnostic.owners, [0; 7]);
                    drop(rt);
                    if arm == "trace" {
                        sample(arm, n, "immediate-after-join");
                    }
                }
                "C" => {
                    let mut rt = PipeWireRuntime::new().unwrap();
                    if n == 1 {
                        sample(arm, n, "active");
                    }
                    rt.close();
                    drop(rt);
                    assert_eq!(d::snapshot().owners, [0; 7]);
                }
                "Cthread" => {
                    let s = std::thread::Builder::new()
                        .name("r3-pw".into())
                        .spawn(|| {
                            let mut rt = PipeWireRuntime::new().unwrap();
                            rt.close();
                            drop(rt);
                            d::snapshot()
                        })
                        .unwrap()
                        .join()
                        .unwrap();
                    assert_eq!(s.owners, [0; 7]);
                }
                _ => panic!("unknown arm"),
            }
            if [1, 2, 10, 100, 500, 1000, 2000, 5000, 10000].contains(&n) || n == count {
                sample(arm, n, "after-drop");
            }
        }
        sample(arm, count, "final");
    }
}
fn main() {
    #[cfg(feature = "diagnostics")]
    probe::run();
    #[cfg(not(feature = "diagnostics"))]
    panic!("diagnostics required");
}
