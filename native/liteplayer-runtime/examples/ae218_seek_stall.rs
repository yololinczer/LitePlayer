#[cfg(feature = "diagnostics")]
fn main() {
    use liteplayer_core::MediaPosition;
    use liteplayer_runtime::*;
    use std::time::Duration;
    let a: Vec<_> = std::env::args().collect();
    let mut r = PlaybackRuntime::new().unwrap();
    let h = r.handle();
    let cmd = |c| {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(30))
            .unwrap()
    };
    println!(
        "OPEN {:?}",
        cmd(RuntimeCommand::Open(SourceSpec::Http(Box::new(
            liteplayer_http::HttpSourceRequest::new(&a[1]).unwrap()
        ))))
    );
    let mut position = 0;
    for _ in 0..3000 {
        let s = cmd(RuntimeCommand::Snapshot).unwrap();
        if s.execution == ExecutionState::Rebuffering
            && s.presentation
                .is_some_and(|p| p.media.as_nanos() > 2_000_000_000)
        {
            position = s.presentation.unwrap().media.as_nanos();
            println!("BUFFER {s:?}");
            break;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!(position > 0);
    println!(
        "SEEK {:?}",
        cmd(RuntimeCommand::Seek {
            position: MediaPosition::from_millis(20000)
        })
    );
    println!("FINAL {:?}", cmd(RuntimeCommand::Snapshot));
    r.shutdown().unwrap();
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
