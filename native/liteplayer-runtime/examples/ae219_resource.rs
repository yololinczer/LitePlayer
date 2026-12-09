#![forbid(unsafe_code)]
#[cfg(not(feature = "diagnostics"))]
fn main() {}
#[cfg(feature = "diagnostics")]
fn main() {
    use liteplayer_pipewire::diagnostics as d;
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};
    let args: Vec<_> = std::env::args().collect();
    let source = &args[1];
    let count: u64 = args[2].parse().unwrap();
    let mut runtime = PlaybackRuntime::new().unwrap();
    let handle = runtime.handle();
    let cmd = |c| handle.try_command(c).unwrap().wait().unwrap();
    let until = |predicate: &dyn Fn(&Snapshot) -> bool| {
        let start = Instant::now();
        loop {
            let s = cmd(RuntimeCommand::Snapshot);
            assert!(s.failure.is_none(), "{:?}", s.failure);
            if predicate(&s) {
                break s;
            }
            assert!(start.elapsed() < Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    for cycle in 1..=count {
        let uri = format!("{source}&nonce={cycle}");
        let id = LogicalSourceId([7; 32]);
        cmd(RuntimeCommand::Open(SourceSpec::RefreshableHttp {
            identity: id,
            request: Box::new(liteplayer_http::HttpSourceRequest::new(&uri).unwrap()),
        }));
        let s = until(&|s| s.execution == ExecutionState::Running && s.capabilities.can_seek);
        cmd(RuntimeCommand::ExpireSource {
            generation: s.generation.unwrap(),
            revision: 1,
        });
        let s = until(&|s| s.refresh.request.is_some());
        cmd(RuntimeCommand::ApplyRefreshedSource {
            authority: s.refresh.request.unwrap(),
            identity: id,
            request: Box::new(liteplayer_http::HttpSourceRequest::new(&uri).unwrap()),
        });
        until(&|s| s.refresh.successes == 1 && s.execution == ExecutionState::Running);
        cmd(RuntimeCommand::Stop);
        until(&|s| s.worker_done && s.state == liteplayer_core::PlaybackState::Closed);
        drop(uri);
        if cycle <= 10 || cycle % 100 == 0 {
            let x = d::snapshot();
            println!(
                "AE219_RESOURCE {{\"cycle\":{cycle},\"rust_live\":{},\"uordblks\":{}}}",
                x.rust_live_bytes, x.allocator_in_use
            );
        }
    }
    runtime.shutdown().unwrap();
    let x = d::snapshot();
    println!(
        "AE219_RESOURCE_FINAL {{\"rust_live\":{},\"uordblks\":{}}}",
        x.rust_live_bytes, x.allocator_in_use
    );
}
