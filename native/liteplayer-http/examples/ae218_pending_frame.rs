//! Test-only forced reset while the sole worker is parked on a partially copied
//! large client frame. No diagnostic code is linked into the product wheel.
#[cfg(feature = "diagnostics")]
fn main() {
    use liteplayer_ffmpeg::{MediaByteSource, SourceRead};
    use liteplayer_http::*;
    use std::{
        io::{Read, Write},
        net::TcpStream,
        time::{Duration, Instant},
    };
    fn byte(p: u64) -> u8 {
        let i = p % 256;
        let marker = (p / 256)
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        if i < 8 {
            (marker >> (i * 8)) as u8
        } else {
            (i % 251) as u8
        }
    }
    fn check(s: &mut HttpByteSource, b: &mut [u8], pos: &mut u64) {
        let SourceRead::Data(n) = s.read(b) else {
            panic!("missing data: {:?}", s.monitor().snapshot())
        };
        for (i, &v) in b[..n].iter().enumerate() {
            assert_eq!(v, byte(*pos + i as u64));
        }
        *pos += n as u64;
        assert_eq!(s.position(), *pos);
    }
    let a: Vec<_> = std::env::args().collect();
    let mut source = HttpByteSource::open(HttpSourceRequest::new(&a[1]).unwrap()).unwrap();
    let monitor = source.monitor();
    let mut b = [0u8; 65536];
    let mut pos = 0;
    let start = Instant::now();
    let before = loop {
        let old = monitor.snapshot();
        check(&mut source, &mut b, &mut pos);
        let new = monitor.snapshot();
        if new.max_body_frame > 2 * new.capacity && new.max_body_frame > old.max_body_frame {
            break new;
        }
        assert!(start.elapsed() < Duration::from_secs(10));
    };
    std::thread::sleep(Duration::from_millis(100));
    let parked = monitor.snapshot();
    assert_eq!(parked.buffered_bytes, parked.capacity);
    assert!(parked.producer_waits > 0);
    // The frame first appeared across at most one 64KiB consumer read. Its size
    // exceeds twice the entire ring: it cannot have been fully copied. No reads
    // occur between this observation, the forced server reset and the next sample.
    let mut control = TcpStream::connect(&a[2]).unwrap();
    control
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    write!(control,"GET /control?fixture=logical&action=reset-live HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n",a[2]).unwrap();
    let mut response = [0; 512];
    let n = control.read(&mut response).unwrap();
    assert!(String::from_utf8_lossy(&response[..n]).contains("200"));
    drop(control);
    std::thread::sleep(Duration::from_millis(100));
    let after_reset = monitor.snapshot();
    assert_eq!(parked.bytes_received, after_reset.bytes_received);
    assert_eq!(parked.producer_waits, after_reset.producer_waits);
    assert_eq!(parked.producer_wait_ns, after_reset.producer_wait_ns);
    while monitor.snapshot().successful_recoveries == 0 {
        check(&mut source, &mut b, &mut pos);
        assert!(start.elapsed() < Duration::from_secs(15));
    }
    drop(source);
    let final_stats = monitor.snapshot();
    assert_eq!(final_stats.transport_epoch, 1);
    assert_eq!(final_stats.workers_created, 1);
    assert_eq!(final_stats.workers_joined, 1);
    assert!(final_stats.failure.is_none());
    println!("AE218_PENDING_BEFORE {before:?}");
    println!("AE218_PENDING_PARKED {parked:?}");
    println!("AE218_PENDING_RESET {after_reset:?}");
    println!("AE218_STATS {final_stats:?}");
    println!(
        "AE218_PENDING {{\"checked\":{pos},\"duplicates\":0,\"gaps\":0,\"wrong\":0,\"partial_frame_minimum_bytes\":{},\"forced_reset_while_pending\":true}}",
        before.max_body_frame
    );
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
