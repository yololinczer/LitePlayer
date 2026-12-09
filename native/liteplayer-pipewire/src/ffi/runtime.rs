//! Application/session lifetime, distinct from replaceable output-stream lifetime.
use super::{Init, count, injected, sys};
use crate::OutputError;
use std::{cell::Cell, marker::PhantomData, ptr::NonNull, rc::Rc};
static NEXT_CONNECTION: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
pub(crate) struct RuntimeOwner {
    init: Option<Init>,
    pub(super) main: Option<NonNull<sys::pw_main_loop>>,
    pub(super) loop_: Option<NonNull<sys::pw_loop>>,
    context: Option<NonNull<sys::pw_context>>,
    pub(super) route: Option<super::route::RouteOwner>,
    pub(super) core: Option<NonNull<sys::pw_core>>,
    pub(super) running: Cell<bool>,
    pub(super) core_error: Cell<Option<OutputError>>,
    pub(crate) errors: crate::CoreErrorObserver,
    loop_entered: bool,
    _thread: PhantomData<Rc<()>>,
}
impl RuntimeOwner {
    pub(crate) fn new() -> Result<Self, OutputError> {
        let mut runtime = Self {
            init: Some(Init::new()?),
            main: None,
            loop_: None,
            context: None,
            route: None,
            core: None,
            running: Cell::new(false),
            core_error: Cell::new(None),
            errors: crate::CoreErrorObserver::default(),
            loop_entered: false,
            _thread: PhantomData,
        };
        // SAFETY: default loop; optional owned fields provide cleanup on any construction exit.
        let main = NonNull::new(unsafe { sys::pw_main_loop_new(std::ptr::null()) })
            .ok_or(OutputError::LoopCreation)?;
        runtime.main = Some(main);
        count(1, 1);
        injected(1)?;
        // SAFETY: borrowed loop remains live until after every child/context is destroyed.
        let loop_ = NonNull::new(unsafe { sys::pw_main_loop_get_loop(main.as_ptr()) })
            .ok_or(OutputError::LoopCreation)?;
        runtime.loop_ = Some(loop_);
        // SAFETY: context borrows the owned main loop; default config, no system mutation.
        let context =
            NonNull::new(unsafe { sys::pw_context_new(loop_.as_ptr(), std::ptr::null_mut(), 0) })
                .ok_or(OutputError::ContextCreation)?;
        runtime.context = Some(context);
        count(2, 1);
        injected(2)?;
        // SAFETY: one core connection owned for the whole native session, default desktop route.
        let core = NonNull::new(unsafe {
            sys::pw_context_connect(context.as_ptr(), std::ptr::null_mut(), 0)
        })
        .ok_or(OutputError::CoreConnection)?;
        runtime.core = Some(core);
        count(3, 1);
        injected(3)?;
        // SAFETY: construction thread, no Rust output callbacks exist yet. Keep
        // the native owner identity until every output is destroyed. Without
        // this lease loop_thread==0 lets foreign invoke() flush callbacks there.
        unsafe {
            lp_pw_enter(loop_.as_ptr());
        }
        runtime.loop_entered = true;
        runtime.route = Some(super::route::RouteOwner::new(context, core, loop_)?);
        let generation = NEXT_CONNECTION
            .try_update(
                std::sync::atomic::Ordering::Relaxed,
                std::sync::atomic::Ordering::Relaxed,
                |n| n.checked_add(1),
            )
            .map_err(|_| OutputError::FrameOverflow)?;
        runtime
            .route
            .as_ref()
            .expect("route constructed")
            .connection_generation(generation);
        Ok(runtime)
    }
    pub(super) fn capture_errors(&self) {
        if let Some(route) = &self.route {
            route.capture_errors(&self.errors);
        }
    }
    pub(super) fn error(&self, local: Option<OutputError>) -> Option<OutputError> {
        // Called only by non-callback owner APIs. Cover errors delivered during
        // a synchronous native operation before selecting its return type.
        self.capture_errors();
        self.errors
            .server_loss_error()
            .or(local)
            .or(self.core_error.get())
    }
    /// Dispatch only on the owner thread. The borrowed wake descriptor stays live
    /// throughout poll; no pointer/loop handle leaves this module or thread.
    pub(crate) fn dispatch(&self, wake: std::os::fd::BorrowedFd<'_>) -> Result<(), OutputError> {
        use std::os::fd::AsRawFd;
        if !self.loop_entered {
            return Err(OutputError::Closed);
        }
        unsafe extern "C" {
            fn lp_pw_dispatch(loop_: *mut sys::pw_loop, wake: i32) -> i32;
        }
        if self.running.replace(true) {
            return Err(OutputError::InvalidState);
        }
        let _running = RunGuard(&self.running);
        let loop_ = self.loop_.ok_or(OutputError::Closed)?;
        // SAFETY: sole loop owner thread; BorrowedFd cannot be closed during call.
        // C installs a temporary wake source and iterates the already-entered
        // loop. Native wait releases its mutex without clearing owner identity.
        // Source/fd are never retained when returning to Rust.
        let result = unsafe { lp_pw_dispatch(loop_.as_ptr(), wake.as_raw_fd()) };
        self.capture_errors();
        if let Some(error) = self.errors.server_loss_error() {
            return Err(error);
        }
        if result < 0 {
            return Err(OutputError::NativeLoop(result));
        }
        if let Some(error) = self.core_error.get() {
            return Err(error);
        }
        Ok(())
    }
    /// Like dispatch, for an owner whose server connection is already lost:
    /// the local loop and wake source still work, so the owner can keep
    /// serving commands until it reconnects. The loss is not reported again.
    pub(crate) fn wait_local(&self, wake: std::os::fd::BorrowedFd<'_>) -> Result<(), OutputError> {
        use std::os::fd::AsRawFd;
        if !self.loop_entered {
            return Err(OutputError::Closed);
        }
        unsafe extern "C" {
            fn lp_pw_dispatch(loop_: *mut sys::pw_loop, wake: i32) -> i32;
        }
        if self.running.replace(true) {
            return Err(OutputError::InvalidState);
        }
        let _running = RunGuard(&self.running);
        let loop_ = self.loop_.ok_or(OutputError::Closed)?;
        // SAFETY: as in dispatch: sole loop owner thread, live borrowed fd.
        let result = unsafe { lp_pw_dispatch(loop_.as_ptr(), wake.as_raw_fd()) };
        self.capture_errors();
        if result < 0 {
            return Err(OutputError::NativeLoop(result));
        }
        Ok(())
    }
    pub(crate) fn progress_invocations(&self) -> Result<(), OutputError> {
        unsafe extern "C" {
            fn lp_pw_progress_invocations(loop_: *mut sys::pw_loop) -> i32;
        }
        if !self.loop_entered {
            return Err(OutputError::Closed);
        }
        // SAFETY: owner thread, permanent loop lease; SDK invoke on its owner
        // progresses queued native calls synchronously without clearing identity.
        let code =
            unsafe { lp_pw_progress_invocations(self.loop_.ok_or(OutputError::Closed)?.as_ptr()) };
        self.capture_errors();
        if code < 0 {
            return Err(OutputError::NativeLoop(code));
        }
        Ok(())
    }
    #[cfg(feature = "diagnostics")]
    pub(crate) fn settle(&mut self) -> Result<(), OutputError> {
        self.settle_borrowed()
    }
    /// Diagnostic roundtrip with a live output, owner thread and no callback
    /// borrow. Reentrancy guard serializes every callback before returning.
    #[cfg(feature = "diagnostics")]
    pub(super) fn settle_borrowed(&self) -> Result<(), OutputError> {
        unsafe extern "C" {
            fn lp_pw_diagnostic_settle(
                main: *mut sys::pw_main_loop,
                core: *mut sys::pw_core,
            ) -> i32;
        }
        if self.running.replace(true) {
            return Err(OutputError::InvalidState);
        }
        let _running = RunGuard(&self.running);
        // SAFETY: serialized owner, no callback borrow; C removes temporary
        // stack hook/timer before returning, including error/deadline exits.
        let code = unsafe {
            lp_pw_diagnostic_settle(
                self.main.ok_or(OutputError::Closed)?.as_ptr(),
                self.core.ok_or(OutputError::Closed)?.as_ptr(),
            )
        };
        if code < 0 {
            return Err(OutputError::NativeLoop(code));
        }
        Ok(())
    }
    #[cfg(test)]
    pub(crate) fn verify_owner(&mut self) -> Result<(), OutputError> {
        unsafe extern "C" {
            fn lp_pw_check_owner_foreign(loop_: *mut sys::pw_loop) -> i32;
        }
        // SAFETY: live owned loop; C joins its temporary diagnostic thread before
        // returning. It uses only the native thread-safe check API, no Rust data.
        let code =
            unsafe { lp_pw_check_owner_foreign(self.loop_.ok_or(OutputError::Closed)?.as_ptr()) };
        if code != 0 {
            return Err(OutputError::NativeLoop(code));
        }
        Ok(())
    }
    pub(crate) fn prepare_close(&mut self) {
        // Safe API's borrowed output lifetime prevents this call while a child is alive.
        self.core_error.set(Some(OutputError::Closed));
        if self.loop_entered {
            self.loop_entered = false;
            if let Some(loop_) = self.loop_ {
                // SAFETY: exclusive runtime owner; borrowed output is gone.
                // Release native loop lock before SDK context/data-loop join.
                unsafe {
                    lp_pw_leave(loop_.as_ptr());
                }
            }
        }
    }
    pub(crate) fn close(&mut self) {
        if self.loop_entered {
            self.capture_errors();
        }
        self.route.take();
        self.prepare_close();
        if let Some(core) = self.core.take() {
            // SAFETY: all borrowed output owners (streams/listeners/callback data) already dropped.
            unsafe {
                sys::pw_core_disconnect(core.as_ptr());
            }
            count(3, -1);
        }
        if let Some(context) = self.context.take() {
            // SAFETY: sole context owner; disconnected core, no child/slice references; joins data loop.
            unsafe {
                sys::pw_context_destroy(context.as_ptr());
            }
            count(2, -1);
        }
        if let Some(main) = self.main.take() {
            // SAFETY: contexts, listeners and output event/timer sources have been destroyed.
            unsafe {
                sys::pw_main_loop_destroy(main.as_ptr());
            }
            count(1, -1);
        }
        self.loop_ = None;
        self.init.take();
    }
}
impl Drop for RuntimeOwner {
    fn drop(&mut self) {
        self.close();
    }
}
pub(super) struct RunGuard<'a>(pub(super) &'a Cell<bool>);
impl Drop for RunGuard<'_> {
    fn drop(&mut self) {
        self.0.set(false);
    }
}

unsafe extern "C" {
    fn lp_pw_enter(loop_: *mut sys::pw_loop);
    fn lp_pw_leave(loop_: *mut sys::pw_loop);
}
