#![forbid(unsafe_code)]
use liteplayer_ffmpeg::{InputContext, Packet, ReadPacket, header_versions, linked_versions};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or("expected a local file path")?;
    let mut input = InputContext::open_local(std::path::Path::new(&path))?;
    println!(
        "headers={:?} runtime={:?}",
        header_versions(),
        linked_versions()
    );
    println!("{:?}", input.media_info());
    let mut packet = Packet::new()?;
    let mut count = 0;
    while input.read_packet(&mut packet)? == ReadPacket::Available {
        count += 1;
    }
    println!("packets={count} EOF");
    Ok(())
}
