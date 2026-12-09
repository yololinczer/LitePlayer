use std::{io, os::unix::net::UnixDatagram, sync::Arc};
#[derive(Clone)]
pub(crate) struct Wake(Arc<UnixDatagram>);
pub(crate) fn pair() -> io::Result<(Wake, UnixDatagram)> {
    let (a, b) = UnixDatagram::pair()?;
    a.set_nonblocking(true)?;
    b.set_nonblocking(true)?;
    Ok((Wake(Arc::new(a)), b))
}
impl Wake {
    pub(crate) fn notify(&self) {
        // Queue storage is kernel bounded. WouldBlock means the peer is already
        // readable: notification coalesces, payload remains in its owning slot.
        // A disconnected reader means control is exiting; never block a worker.
        loop {
            match self.0.send(&[1]) {
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                _ => break,
            }
        }
    }
}
pub(crate) fn drain(reader: &UnixDatagram) {
    let mut b = [0u8; 64];
    loop {
        match reader.recv(&mut b) {
            Ok(_) => {}
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(_) => break,
        }
    }
}
