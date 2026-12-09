//! Session-end signals request the same orderly Quit as the window's close
//! button: owners join and the final queue is written. SIGTERM arrives on
//! logout or shutdown, SIGHUP when a terminal closes, SIGINT on Ctrl+C.
use std::sync::atomic::{AtomicBool, Ordering};

static REQUESTED: AtomicBool = AtomicBool::new(false);

extern "C" fn note(_: libc::c_int) {
    REQUESTED.store(true, Ordering::Release);
}

/// SA_RESETHAND restores the default action, so a second signal still ends
/// a process whose orderly Quit does not finish.
#[allow(unsafe_code)]
pub fn install() -> std::io::Result<()> {
    for signal in [libc::SIGTERM, libc::SIGINT, libc::SIGHUP] {
        // SAFETY: the handler only stores to a static atomic, which is
        // async-signal-safe; sigaction copies a fully initialised struct.
        let result = unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = note as extern "C" fn(libc::c_int) as libc::sighandler_t;
            action.sa_flags = libc::SA_RESTART | libc::SA_RESETHAND;
            libc::sigemptyset(&mut action.sa_mask);
            libc::sigaction(signal, &action, std::ptr::null_mut())
        };
        if result != 0 {
            return Err(std::io::Error::last_os_error());
        }
    }
    Ok(())
}

/// True once any session-end signal has arrived.
pub fn requested() -> bool {
    REQUESTED.load(Ordering::Acquire)
}
