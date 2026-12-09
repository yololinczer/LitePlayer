//! Sole raw native boundary. All callbacks run on the owner main loop, never RT_PROCESS.
use crate::{
    BackendState, BatchResult, BatchSpec, OutputError, OutputStats, TerminalBatch, TerminalDrain,
    TerminalState,
};
use libspa_sys as spa;
use liteplayer_audio::handoff::{HandoffAcceptance, PcmSourceSelector};
use liteplayer_audio::{OutputFill, PcmConsumer};
use pipewire_sys as sys;
use std::{
    cell::{Cell, RefCell},
    ffi::{CStr, c_char, c_void},
    marker::PhantomData,
    panic::{AssertUnwindSafe, catch_unwind},
    ptr::NonNull,
    rc::Rc,
    time::Duration,
};
#[cfg(feature = "diagnostics")]
pub(crate) mod accepted_trace;
#[cfg(any(test, feature = "diagnostics"))]
mod audit;
mod bounds;
mod buffer;
#[cfg(feature = "diagnostics")]
pub(crate) mod diagnostics;
mod route;
mod runtime;
pub(crate) use runtime::RuntimeOwner;
#[cfg(test)]
mod tests;
unsafe extern "C" {
    fn lp_pw_headers() -> *const c_char;
    fn lp_pw_core_listen(
        core: *mut sys::pw_core,
        hook: *mut spa::spa_hook,
        events: *const sys::pw_core_events,
        data: *mut c_void,
    ) -> i32;
    fn lp_pw_hook_remove(hook: *mut spa::spa_hook);
    fn lp_pw_format(memory: *mut c_void, size: u32) -> *const spa::spa_pod;
    fn lp_pw_check_format(pod: *const spa::spa_pod) -> i32;
    fn lp_pw_event(
        loop_: *mut sys::pw_loop,
        callback: Option<unsafe extern "C" fn(*mut c_void, u64)>,
        data: *mut c_void,
    ) -> *mut spa::spa_source;
    fn lp_pw_signal(loop_: *mut sys::pw_loop, source: *mut spa::spa_source) -> i32;
    fn lp_pw_timer(
        loop_: *mut sys::pw_loop,
        callback: Option<unsafe extern "C" fn(*mut c_void, u64)>,
        data: *mut c_void,
    ) -> *mut spa::spa_source;
    fn lp_pw_set_timer(loop_: *mut sys::pw_loop, source: *mut spa::spa_source, ns: u64) -> i32;
    fn lp_pw_destroy_source(loop_: *mut sys::pw_loop, source: *mut spa::spa_source);
}
static NEXT_EPOCH: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
struct Init;
impl Init {
    fn new() -> Result<Self, OutputError> {
        // SAFETY: both functions return static NUL-terminated version strings; no init required.
        let matched = unsafe {
            CStr::from_ptr(lp_pw_headers()) == CStr::from_ptr(sys::pw_get_library_version())
                && CStr::from_ptr(lp_pw_headers()).to_bytes()
                    == env!("LITEPLAYER_PW_HEADERS").as_bytes()
        };
        if !matched {
            return Err(OutputError::SdkVersionMismatch);
        }
        // SAFETY: null argc/argv valid. Native1.6.9 init/deinit are locked/refcounted;
        // every guard keeps global support alive until its resources have been destroyed.
        unsafe {
            sys::pw_init(std::ptr::null_mut(), std::ptr::null_mut());
        }
        count(0, 1);
        Ok(Self)
    }
}
impl Drop for Init {
    fn drop(&mut self) {
        // SAFETY: one balanced init reference, all resources for this guard already freed.
        unsafe {
            sys::pw_deinit();
        }
        count(0, -1);
    }
}
#[derive(Clone, Copy)]
struct Batch {
    spec: BatchSpec,
    begin: u64,
    media_begin: u64,
    /// Physical uninterrupted stream span; logical source batches may change
    /// within it without claiming that a native drain already happened.
    drain_begin: u64,
    id: u64,
    sealed: Option<u64>,
    flush_ok: bool,
}
struct State {
    consumer: PcmSourceSelector,
    gain: crate::gain::OutputGain,
    stats: OutputStats,
    phase: BackendState,
    negotiated: bool,
    native_state: i32,
    batch: Option<Batch>,
    last_terminal: u64,
    result: Option<TerminalDrain>,
    batch_id: u64,
    source_begin: [u64; 2],
}
struct Callback<'runtime> {
    runtime_error: &'runtime Cell<Option<OutputError>>,
    epoch: u64,
    state: RefCell<State>,
    fatal: Cell<Option<OutputError>>,
    valid: Cell<bool>,
    main: Cell<*mut sys::pw_main_loop>,
    loop_: Cell<*mut sys::pw_loop>,
    stream: Cell<*mut sys::pw_stream>,
    action: Cell<*mut spa::spa_source>,
    commit_policy: Cell<CommitPolicy>,
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum CommitPolicy {
    BlockingBatch,
    OwnerManaged,
}
impl Callback<'_> {
    fn fail(&self, error: OutputError) {
        if self.fatal.get().is_none() {
            self.fatal.set(Some(error));
        }
        if let Ok(mut state) = self.state.try_borrow_mut() {
            state.phase = BackendState::Failed;
            state.stats.native_errors = state.stats.native_errors.saturating_add(1);
        }
        self.quit();
    }
    fn quit(&self) {
        if !self.main.get().is_null() {
            // SAFETY: callback context outlives its owned main loop; called on its owner thread.
            unsafe {
                sys::pw_main_loop_quit(self.main.get());
            }
        }
    }
    fn signal(&self) {
        // SAFETY: registered source and loop both outlive callback; native event notification.
        let code = unsafe { lp_pw_signal(self.loop_.get(), self.action.get()) };
        if code < 0 {
            self.fail(OutputError::NativeLoop(code));
        }
    }
}
impl Drop for Callback<'_> {
    fn drop(&mut self) {
        count(6, -1);
    }
}
/// All pointers and native ownership are private. Stable boxed hooks/context, no Clone/Send/Sync.
pub(crate) struct Owner<'runtime> {
    runtime: &'runtime RuntimeOwner,
    stream: Option<NonNull<sys::pw_stream>>,
    action: Option<NonNull<spa::spa_source>>,
    timer: Option<NonNull<spa::spa_source>>,
    stream_hook: Box<spa::spa_hook>,
    core_hook: Box<spa::spa_hook>,
    stream_hook_live: bool,
    core_hook_live: bool,
    callback: Box<Callback<'runtime>>,
    _thread: PhantomData<Rc<()>>,
}
fn hook() -> Box<spa::spa_hook> {
    // SAFETY: C spa_hook has only integer/function/pointer fields; zero is its native initial state.
    Box::new(unsafe { std::mem::zeroed() })
}
impl<'runtime> Owner<'runtime> {
    pub(crate) fn new(
        runtime: &'runtime RuntimeOwner,
        consumer: PcmConsumer,
    ) -> Result<Self, OutputError> {
        if let Some(error) = runtime.error(None) {
            return Err(error);
        }
        let main = runtime.main.ok_or(OutputError::Closed)?;
        let loop_ = runtime.loop_.ok_or(OutputError::Closed)?;
        let core = runtime.core.ok_or(OutputError::Closed)?;
        let epoch = NEXT_EPOCH
            .try_update(
                std::sync::atomic::Ordering::Relaxed,
                std::sync::atomic::Ordering::Relaxed,
                |n| n.checked_add(1),
            )
            .map_err(|_| OutputError::FrameOverflow)?;
        count(6, 1);
        let mut owner = Self {
            runtime,
            stream: None,
            action: None,
            timer: None,
            stream_hook: hook(),
            core_hook: hook(),
            stream_hook_live: false,
            core_hook_live: false,
            callback: Box::new(Callback {
                runtime_error: &runtime.core_error,
                epoch,
                state: RefCell::new(State {
                    consumer: PcmSourceSelector::new(consumer),
                    stats: OutputStats::default(),
                    phase: BackendState::Created,
                    negotiated: false,
                    native_state: 0,
                    gain: crate::gain::OutputGain::new(),
                    batch: None,
                    last_terminal: 0,
                    result: None,
                    batch_id: 0,
                    source_begin: [0; 2],
                }),
                fatal: Cell::new(None),
                valid: Cell::new(true),
                main: Cell::new(std::ptr::null_mut()),
                loop_: Cell::new(std::ptr::null_mut()),
                stream: Cell::new(std::ptr::null_mut()),
                action: Cell::new(std::ptr::null_mut()),
                commit_policy: Cell::new(CommitPolicy::BlockingBatch),
            }),
            _thread: PhantomData,
        };
        owner.callback.main.set(main.as_ptr());
        owner.callback.loop_.set(loop_.as_ptr());
        let data = (&*owner.callback as *const Callback)
            .cast_mut()
            .cast::<c_void>();
        // SAFETY: boxed hook/data remain at stable addresses; static events outlive the core.
        let code =
            unsafe { lp_pw_core_listen(core.as_ptr(), &mut *owner.core_hook, &CORE_EVENTS, data) };
        if code < 0 {
            return Err(OutputError::ListenerRegistration);
        }
        owner.core_hook_live = true;
        count(5, 1);
        // SAFETY: native copies these static strings; returned properties transfer to pw_stream_new.
        let properties = unsafe {
            sys::pw_properties_new(
                c"application.name".as_ptr(),
                c"LitePlayer-AE27A".as_ptr(),
                c"node.name".as_ptr(),
                c"LitePlayer-AE27A".as_ptr(),
                c"media.type".as_ptr(),
                c"Audio".as_ptr(),
                c"media.category".as_ptr(),
                c"Playback".as_ptr(),
                c"media.role".as_ptr(),
                c"Music".as_ptr(),
                std::ptr::null::<c_char>(),
            )
        };
        if properties.is_null() {
            return Err(OutputError::StreamCreation);
        }
        route::RouteOwner::properties(NonNull::new(properties).expect("properties checked"), epoch);
        // SAFETY: live core; factory consumes properties even on failure (audited native factory).
        let stream = NonNull::new(unsafe {
            sys::pw_stream_new(core.as_ptr(), c"LitePlayer-AE27A".as_ptr(), properties)
        })
        .ok_or(OutputError::StreamCreation)?;
        owner.stream = Some(stream);
        runtime
            .route
            .as_ref()
            .ok_or(OutputError::Closed)?
            .attach(stream, epoch);
        owner.callback.stream.set(stream.as_ptr());
        count(4, 1);
        injected(4)?;
        // SAFETY: stable boxed hook/context; callbacks delivered on main loop, no RT_PROCESS.
        unsafe {
            sys::pw_stream_add_listener(
                stream.as_ptr(),
                &mut *owner.stream_hook,
                &STREAM_EVENTS,
                data,
            );
        }
        owner.stream_hook_live = true;
        count(5, 1);
        injected(5)?;
        // SAFETY: live loop and stable callback data; sources removed before loop/context drop.
        let action = NonNull::new(unsafe { lp_pw_event(loop_.as_ptr(), Some(on_action), data) })
            .ok_or(OutputError::LoopSourceCreation)?;
        owner.action = Some(action);
        owner.callback.action.set(action.as_ptr());
        // SAFETY: same loop/source/data ownership; timer armed only by diagnostic deadline.
        owner.timer = NonNull::new(unsafe { lp_pw_timer(loop_.as_ptr(), Some(on_timeout), data) });
        if owner.timer.is_none() {
            return Err(OutputError::LoopSourceCreation);
        }
        let mut pod_memory = [0u64; 128];
        // SAFETY: 1024 initialized bytes aligned to8; builder returns pod borrowed from this storage.
        let pod = unsafe { lp_pw_format(pod_memory.as_mut_ptr().cast(), 1024) };
        if pod.is_null() {
            return Err(OutputError::NegotiatedFormatMismatch);
        }
        let mut params = [pod];
        owner.callback.state.borrow_mut().phase = BackendState::Connecting;
        // SAFETY: native connect copies format description before return; parameters remain valid.
        // No RT_PROCESS: Rust callbacks are serialized on the owner main loop. No reconnect/driver.
        let code = unsafe {
            sys::pw_stream_connect(
                stream.as_ptr(),
                spa::SPA_DIRECTION_OUTPUT,
                sys::PW_ID_ANY,
                sys::pw_stream_flags_PW_STREAM_FLAG_INACTIVE
                    | sys::pw_stream_flags_PW_STREAM_FLAG_MAP_BUFFERS
                    | sys::pw_stream_flags_PW_STREAM_FLAG_DONT_RECONNECT,
                params.as_mut_ptr(),
                1,
            )
        };
        if code < 0 {
            return Err(OutputError::StreamConnect(code));
        }
        injected(6)?;
        Ok(owner)
    }
    fn route_owner(&self) -> Result<&route::RouteOwner, OutputError> {
        self.runtime.route.as_ref().ok_or(OutputError::Closed)
    }
    pub(crate) fn bind_route(&self, generation: u64, media: u64, source: u64) {
        if let Ok(route) = self.route_owner() {
            route.bind(generation, media, source);
            route.progress();
        }
    }
    pub(crate) fn route_snapshot(&self) -> crate::OutputRouteSnapshot {
        self.runtime.route.as_ref().map_or_default(|r| r.snapshot())
    }
    pub(crate) fn route_endpoints(&self) -> Vec<crate::OutputEndpoint> {
        self.runtime
            .route
            .as_ref()
            .map_or_else(Vec::new, |r| r.endpoints())
    }
    pub(crate) fn request_route(&self, serial: u64, cookie: u64, request: u64) -> i32 {
        self.runtime
            .route
            .as_ref()
            .map_or(-1, |r| r.request(serial, cookie, request))
    }
    pub(crate) fn revoke_route(&self, authority: crate::OutputRouteAuthority) -> i32 {
        self.runtime
            .route
            .as_ref()
            .map_or(-1, |r| r.revoke(authority))
    }
    pub(crate) fn set_levels(&mut self, volume: f32, muted: bool) -> Result<(), OutputError> {
        if !volume.is_finite() || !(0.0..=1.0).contains(&volume) {
            return Err(OutputError::InvalidVolume);
        }
        if self.runtime.running.get() {
            return Err(OutputError::InvalidState);
        }
        if self.stream.is_none() {
            return Err(OutputError::Closed);
        }
        let mut s = self
            .callback
            .state
            .try_borrow_mut()
            .map_err(|_| OutputError::ReentrantCallback)?;
        let running = s.phase == BackendState::Running;
        s.gain.set(volume, muted, running);
        Ok(())
    }
    pub(crate) fn stats(&self) -> OutputStats {
        self.callback.state.borrow().stats
    }
    pub(crate) fn source_stats(&self) -> OutputStats {
        let s = self.callback.state.borrow();
        let mut stats = s.stats;
        stats.accepted_application_frames -= s.source_begin[0];
        stats.accepted_media_frames -= s.source_begin[1];
        stats.accepted_silent_frames =
            stats.accepted_application_frames - stats.accepted_media_frames;
        stats
    }
    pub(crate) fn arm_handoff(
        &mut self,
        consumer: PcmConsumer,
        plan: u64,
        at: Option<u64>,
        finite: Option<u64>,
    ) -> Result<(), OutputError> {
        let mut s = self.callback.state.borrow_mut();
        if !self.callback.valid.get()
            || !matches!(
                s.phase,
                BackendState::Running | BackendState::Paused | BackendState::Draining
            )
        {
            return Err(OutputError::InvalidState);
        }
        let b = s.batch.ok_or(OutputError::InvalidState)?;
        if b.flush_ok || s.result.is_some() {
            return Err(OutputError::TerminalCompletionCommitted);
        }
        s.batch_id
            .checked_add(1)
            .ok_or(OutputError::FrameOverflow)?;
        let armed = if let Some(at) = at {
            s.consumer.arm(consumer, plan, at, finite)
        } else {
            s.consumer.arm_terminal(consumer, plan, finite)
        };
        armed.map_err(|(e, _)| OutputError::Handoff(e))?;
        if let BatchSpec::MediaFrames { media_frames, .. } = b.spec {
            s.consumer
                .bind_terminal(media_frames)
                .map_err(OutputError::Handoff)?;
            if s.consumer.replaces_terminal(media_frames) {
                s.batch.as_mut().ok_or(OutputError::InvalidState)?.sealed = None;
                if s.phase == BackendState::Draining {
                    s.phase = BackendState::Running;
                }
            }
        }
        Ok(())
    }
    pub(crate) fn cancel_handoff(&mut self, plan: u64) -> Result<(), OutputError> {
        // Serialized owner loop: dropping the returned consumer is never in process().
        let mut s = self.callback.state.borrow_mut();
        let consumer = s.consumer.cancel(plan).map_err(OutputError::Handoff)?;
        if let Some(b) = s.batch
            && b.spec.remaining(
                s.stats.accepted_application_frames - b.begin,
                s.stats.accepted_media_frames - b.media_begin,
            )? == 0
        {
            let watermark = s.stats.accepted_application_frames;
            s.batch.as_mut().ok_or(OutputError::InvalidState)?.sealed = Some(watermark);
            if s.phase != BackendState::Paused {
                s.phase = BackendState::Draining;
            }
        }
        drop(s);
        drop(consumer);
        Ok(())
    }
    pub(crate) fn take_handoff_commit(&mut self) -> Option<HandoffAcceptance> {
        self.callback.state.borrow_mut().consumer.take_commit()
    }
    pub(crate) fn retire_handoff(&mut self) {
        let consumer = self.callback.state.borrow_mut().consumer.retire();
        drop(consumer);
    }
    pub(crate) fn commit_paused_handoff(
        &mut self,
        plan: u64,
    ) -> Result<HandoffAcceptance, OutputError> {
        let mut s = self.callback.state.borrow_mut();
        if s.phase != BackendState::Paused {
            return Err(OutputError::InvalidState);
        }
        let notice = s
            .consumer
            .commit_paused(plan)
            .map_err(OutputError::Handoff)?;
        handoff_batch(&mut s, notice)?;
        Ok(notice)
    }
    pub(crate) fn state(&self) -> BackendState {
        self.callback.state.borrow().phase
    }
    pub(crate) fn terminal_state(&self) -> TerminalState {
        terminal_state(&self.callback)
    }
    pub(crate) fn seal_media(&mut self, frames: u64) -> Result<(), OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        let mut s = self.callback.state.borrow_mut();
        let b = s.batch.ok_or(OutputError::InvalidState)?;
        if frames == 0 || b.flush_ok || s.result.is_some() {
            return Err(OutputError::InvalidState);
        }
        let accepted = s.stats.accepted_media_frames - b.media_begin;
        if accepted > frames {
            return Err(OutputError::FrameOverflow);
        }
        if frames - accepted != s.consumer.queued_frames() as u64 {
            return Err(OutputError::InvalidBatch);
        }
        if let BatchSpec::MediaFrames { media_frames, .. } = b.spec
            && media_frames != frames
        {
            return Err(OutputError::InvalidBatch);
        }
        s.consumer
            .bind_terminal(frames)
            .map_err(OutputError::Handoff)?;
        let replacing = s.consumer.replaces_terminal(frames);
        let watermark = s.stats.accepted_application_frames;
        let batch = s.batch.as_mut().ok_or(OutputError::InvalidState)?;
        batch.spec = BatchSpec::MediaFrames {
            media_frames: frames,
            max_output_frames: u64::MAX,
        };
        if accepted == frames && !replacing {
            batch.sealed = Some(watermark);
            // Preserve a precommit pause. Resume restores Draining for a sealed
            // batch, so a user can still Seek/Stop before successful flush.
            if s.phase != BackendState::Paused {
                s.phase = BackendState::Draining;
            }
        }
        Ok(())
    }
    pub(crate) fn commit_terminal(&mut self) -> Result<TerminalBatch, OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        if let Some(e) = self.runtime.error(self.callback.fatal.get()) {
            return Err(e);
        }
        commit_terminal(&self.callback)
    }
    pub(crate) fn diagnostic_timing_snapshot(
        &self,
    ) -> Result<crate::NativeTimingSnapshot, OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        if self.runtime.running.get() {
            return Err(OutputError::InvalidState);
        }
        if let Some(error) = self.runtime.error(self.callback.fatal.get()) {
            return Err(error);
        }
        let stream = self.stream.ok_or(OutputError::Closed)?;
        let stats = self.callback.state.borrow().stats;
        // SAFETY: initialized native POD with integer/fraction fields; no borrowed memory.
        let mut time: sys::pw_time = unsafe { std::mem::zeroed() };
        // SAFETY: live uniquely owned stream, owner thread outside process/run callback.
        // get_time_n copies its internal seqlock snapshot; it does not emit callbacks.
        // Error-state contents are discarded, per STREAMING-only1.6.9 contract.
        let code = unsafe {
            sys::pw_stream_get_time_n(stream.as_ptr(), &mut time, size_of::<sys::pw_time>())
        };
        if code < 0 {
            return Err(OutputError::NativeTimingUnavailable(code));
        }
        Ok(crate::NativeTimingSnapshot {
            epoch: crate::NativeOutputEpoch::new(self.callback.epoch)
                .ok_or(OutputError::FrameOverflow)?,
            accepted_frames: stats.accepted_application_frames,
            process_callbacks: stats.process_callbacks,
            native_now_ns: time.now,
            ticks: time.ticks,
            rate_num: time.rate.num,
            rate_denom: time.rate.denom,
            delay: time.delay,
            queued: time.queued,
            buffered: time.buffered,
            queued_buffers: time.queued_buffers,
            avail_buffers: time.avail_buffers,
            requested_frames: time.size,
            state: crate::NativeTimingState::Streaming,
        })
    }
    pub(crate) fn start(&mut self, spec: BatchSpec) -> Result<(), OutputError> {
        self.start_with_policy(spec, CommitPolicy::BlockingBatch, true)
    }
    pub(crate) fn start_managed(&mut self, spec: BatchSpec) -> Result<(), OutputError> {
        self.start_with_policy(spec, CommitPolicy::OwnerManaged, true)
    }
    pub(crate) fn prepare_managed(&mut self, spec: BatchSpec) -> Result<(), OutputError> {
        self.start_with_policy(spec, CommitPolicy::OwnerManaged, false)
    }
    fn start_with_policy(
        &mut self,
        spec: BatchSpec,
        policy: CommitPolicy,
        activate: bool,
    ) -> Result<(), OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        if let Some(error) = self.callback.fatal.get() {
            return Err(error);
        }
        if let Some(error) = self.runtime.core_error.get() {
            return Err(error);
        }
        if self.runtime.running.get() {
            return Err(OutputError::InvalidState);
        }
        {
            let mut state = self.callback.state.borrow_mut();
            if !matches!(
                state.phase,
                BackendState::Connecting | BackendState::Ready | BackendState::Stopped
            ) {
                return Err(OutputError::InvalidState);
            }
            state.batch_id = state
                .batch_id
                .checked_add(1)
                .ok_or(OutputError::FrameOverflow)?;
            state.batch = Some(Batch {
                spec,
                begin: state.stats.accepted_application_frames,
                media_begin: state.stats.accepted_media_frames,
                drain_begin: state.stats.accepted_application_frames,
                id: state.batch_id,
                sealed: None,
                flush_ok: false,
            });
            state.source_begin = [
                state.stats.accepted_application_frames,
                state.stats.accepted_media_frames,
            ];
            state.result = None;
            self.callback.commit_policy.set(policy);
            if state.negotiated {
                state.phase = BackendState::Running;
            }
            if !activate {
                state.phase = BackendState::Paused;
            }
        }
        if !activate {
            return Ok(());
        }
        // SAFETY: live owner-thread stream, borrows released before callbacks.
        let code = self
            .runtime
            .route
            .as_ref()
            .ok_or(OutputError::Closed)?
            .active(true);
        if code < 0 {
            return Err(OutputError::StreamState(code));
        }
        Ok(())
    }
    pub(crate) fn epoch(&self) -> u64 {
        self.callback.epoch
    }
    pub(crate) fn queued_frames(&self) -> usize {
        self.callback.state.borrow().consumer.queued_frames()
    }
    #[cfg(feature = "diagnostics")]
    pub(crate) fn settle_for_diagnostics(&mut self) -> Result<(), OutputError> {
        self.runtime.progress_invocations()?;
        self.runtime.settle_borrowed()?;
        self.runtime.progress_invocations()?;
        if let Some(e) = self.callback.fatal.get() {
            return Err(e);
        }
        Ok(())
    }
    pub(crate) fn set_active(&mut self, active: bool) -> Result<(), OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        if let Some(e) = self.runtime.error(self.callback.fatal.get()) {
            return Err(e);
        }
        let phase = self.state();
        if matches!(self.terminal_state(), TerminalState::Committed(_)) {
            return Err(if active {
                OutputError::InvalidState
            } else {
                OutputError::TerminalCompletionCommitted
            });
        }
        let sealed = self
            .callback
            .state
            .borrow()
            .batch
            .is_some_and(|b| b.sealed.is_some());
        let target = if active && sealed {
            BackendState::Draining
        } else if active {
            BackendState::Running
        } else {
            BackendState::Paused
        };
        if phase == target {
            return Ok(());
        }
        if !matches!(
            (phase, active),
            (BackendState::Running | BackendState::Draining, false) | (BackendState::Paused, true)
        ) && !(phase == BackendState::Connecting
            && !active
            && self.callback.state.borrow().batch.is_some())
        {
            return Err(OutputError::InvalidState);
        }
        // SAFETY: live, exclusively borrowed owner-thread stream under permanent
        // native owner lease. No Rust borrow held over native calls. In1.6.9
        // set_active resets drain state, so Committed is rejected above. It does
        // not flush application queues. Owner serializes entered callbacks.
        #[cfg(all(test, feature = "diagnostics"))]
        tests::terminal::set_active_called();
        // SAFETY: sole owner-thread stream, with every Rust callback borrow released.
        let code = self
            .runtime
            .route
            .as_ref()
            .ok_or(OutputError::Closed)?
            .active(active);
        if code < 0 {
            return Err(OutputError::StreamState(code));
        }
        // Existing process phase guard refuses all publication while Paused,
        // including an already queued native process notification. No new flag,
        // mutex, atomics, channels or syscalls are added to process().
        self.callback.state.borrow_mut().phase = target;
        if active && sealed {
            self.callback.signal();
        }
        Ok(())
    }
    pub(crate) fn dispatch(
        &mut self,
        wake: std::os::fd::BorrowedFd<'_>,
    ) -> Result<(), OutputError> {
        if !self.callback.valid.get() {
            return Err(OutputError::Closed);
        }
        self.route_owner()?.progress();
        self.runtime.dispatch(wake)?;
        self.route_owner()?.progress();
        if let Some(e) = self.runtime.error(self.callback.fatal.get()) {
            return Err(e);
        }
        Ok(())
    }
    pub(crate) fn run(
        &mut self,
        spec: BatchSpec,
        deadline: Option<Duration>,
    ) -> Result<BatchResult, OutputError> {
        self.start(spec)?;
        if self.runtime.running.replace(true) {
            return Err(OutputError::InvalidState);
        }
        let _running = runtime::RunGuard(&self.runtime.running);
        let main = self.runtime.main.ok_or(OutputError::Closed)?;
        let ns = deadline.map_or(0, |d| d.as_nanos() as u64);
        // SAFETY: owned live loop/timer; zero disarms prior deadline. Not consumption evidence.
        let code = unsafe {
            lp_pw_set_timer(
                self.runtime.loop_.ok_or(OutputError::Closed)?.as_ptr(),
                self.timer.ok_or(OutputError::Closed)?.as_ptr(),
                ns,
            )
        };
        if code < 0 {
            self.callback.fail(OutputError::NativeLoop(code));
            return Err(OutputError::NativeLoop(code));
        }
        // SAFETY: owner remains alive and uniquely borrowed throughout blocking main loop execution.
        let code = unsafe { sys::pw_main_loop_run(main.as_ptr()) };
        self.runtime.progress_invocations()?;
        if let Some(error) = self.runtime.error(self.callback.fatal.get()) {
            return Err(error);
        }
        if code < 0 {
            self.callback.fail(OutputError::NativeLoop(code));
            return Err(OutputError::NativeLoop(code));
        }
        let state = self.callback.state.borrow();
        let drain = state.result.ok_or(OutputError::UnmatchedDrain)?;
        Ok(BatchResult {
            stats: state.stats,
            drain,
        })
    }
    pub(crate) fn close(&mut self) {
        if !self.callback.valid.replace(false) {
            return;
        }
        self.callback.state.get_mut().phase = BackendState::Closed;
        if let Some(route) = &self.runtime.route {
            route.detach();
        }
        if let Some(stream) = self.stream.take() {
            // SAFETY: loop stopped, epoch invalidated; synchronous disconnect callbacks see valid=false.
            unsafe {
                sys::pw_stream_disconnect(stream.as_ptr());
            }
            if self.stream_hook_live {
                // SAFETY: registered stable hook belongs to still-live stream, removed exactly once.
                unsafe {
                    lp_pw_hook_remove(&mut *self.stream_hook);
                }
                self.stream_hook_live = false;
                count(5, -1);
            }
            // SAFETY: sole stream owner; listener removed, no borrowed native lease/slice exists.
            unsafe {
                sys::pw_stream_destroy(stream.as_ptr());
            }
            count(4, -1);
        }
        if let Some(loop_) = self.runtime.loop_ {
            for source in [self.action.take(), self.timer.take()]
                .into_iter()
                .flatten()
            {
                // SAFETY: registered source belongs to this live loop; loop is no longer running.
                unsafe {
                    lp_pw_destroy_source(loop_.as_ptr(), source.as_ptr());
                }
            }
        }
        if self.core_hook_live {
            // SAFETY: the borrowed runtime core still lives; remove this output's hook before callback data drop.
            unsafe {
                lp_pw_hook_remove(&mut *self.core_hook);
            }
            self.core_hook_live = false;
            count(5, -1);
        }
        // No listeners remain; progress queued native cleanup on this owner,
        // rather than permitting loop_thread==0 foreign invocation flushing.
        if let Err(error) = self.runtime.progress_invocations()
            && self.runtime.core_error.get().is_none()
        {
            self.runtime.core_error.set(Some(error));
        }
    }
}
impl Drop for Owner<'_> {
    fn drop(&mut self) {
        self.close();
    }
}
#[cfg(all(test, feature = "diagnostics"))]
impl Owner<'_> {
    /// Deliberately bypass the safe commitment barrier in the native experiment.
    fn probe_native_active(&mut self, active: bool) -> Result<(), OutputError> {
        // SAFETY: test-only sole owner of a live stream, no callback borrow held.
        let code = unsafe { sys::pw_stream_set_active(self.stream.unwrap().as_ptr(), active) };
        if code < 0 {
            Err(OutputError::StreamState(code))
        } else {
            Ok(())
        }
    }
    fn probe_native_reflush(&mut self) -> Result<(), OutputError> {
        // SAFETY: test-only extra flush on the same owned stream; never a policy.
        let code = unsafe { sys::pw_stream_flush(self.stream.unwrap().as_ptr(), true) };
        if code < 0 {
            Err(OutputError::Drain(code))
        } else {
            Ok(())
        }
    }
    fn probe_duplicate_drained(&self) {
        let data = (&*self.callback as *const Callback)
            .cast_mut()
            .cast::<c_void>();
        // SAFETY: diagnostic callback injection while the stable owner is live.
        unsafe {
            on_drained(data);
        }
    }
}
fn with_callback(data: *mut c_void, f: impl FnOnce(&Callback<'_>)) {
    if data.is_null() {
        return;
    }
    // SAFETY: every native registration uses this stable Box address; hooks/sources removed
    // before box drop. Shared reference only; RefCell borrows never span native calls.
    let ctx = unsafe { &*data.cast::<Callback>() };
    #[cfg(test)]
    if tests::cancelled() {
        return;
    }
    if !ctx.valid.get() || ctx.fatal.get().is_some() {
        return;
    }
    if let Some(error) = ctx.runtime_error.get() {
        ctx.fail(error);
        return;
    }
    if catch_unwind(AssertUnwindSafe(|| f(ctx))).is_err() {
        ctx.fail(OutputError::CallbackPanic);
    }
}
unsafe extern "C" fn on_process(data: *mut c_void) {
    #[cfg(any(test, feature = "diagnostics"))]
    let _audit = audit::Scope::enter();
    with_callback(data, |ctx| {
        if let Err(error) = process(ctx) {
            ctx.fail(error);
        }
    });
}
fn process(ctx: &Callback<'_>) -> Result<(), OutputError> {
    #[cfg(feature = "diagnostics")]
    accepted_trace::callback_start();
    let remaining = {
        let mut s = ctx
            .state
            .try_borrow_mut()
            .map_err(|_| OutputError::ReentrantCallback)?;
        s.stats.process_callbacks = s.stats.process_callbacks.saturating_add(1);
        if !s.negotiated || s.phase != BackendState::Running {
            return Ok(());
        }
        let batch = s.batch.ok_or(OutputError::InvalidState)?;
        let ordinary = batch.spec.remaining(
            s.stats.accepted_application_frames - batch.begin,
            s.stats.accepted_media_frames - batch.media_begin,
        )?;
        s.consumer
            .request_limit(ordinary)
            .map_err(OutputError::Handoff)?
    };
    if remaining == 0 {
        return Err(OutputError::InvalidState);
    }
    let stream = NonNull::new(ctx.stream.get()).ok_or(OutputError::Closed)?;
    let Some(mut lease) = buffer::Lease::dequeue(stream)? else {
        return Ok(());
    };
    let frames = lease.frames(remaining)?;
    let capacity = lease.capacity_bytes() as u64;
    let fill = {
        let samples = lease.samples(frames)?;
        let mut s = ctx
            .state
            .try_borrow_mut()
            .map_err(|_| OutputError::ReentrantCallback)?;
        s.stats
            .accepted_application_frames
            .checked_add(frames as u64)
            .ok_or(OutputError::FrameOverflow)?;
        s.stats
            .accepted_media_frames
            .checked_add(frames as u64)
            .ok_or(OutputError::FrameOverflow)?;
        s.stats
            .accepted_silent_frames
            .checked_add(frames as u64)
            .ok_or(OutputError::FrameOverflow)?;
        let fill = s
            .consumer
            .fill_or_silence(samples)
            .map_err(OutputError::Ring)?;
        s.gain.apply(samples);
        #[cfg(feature = "diagnostics")]
        accepted_trace::stage(samples, fill);
        #[cfg(any(test, feature = "diagnostics"))]
        audit::observe(samples, fill);
        record_fill(&mut s.stats, fill, capacity);
        fill
    };
    let committed = lease.commit(frames);
    #[cfg(feature = "diagnostics")]
    accepted_trace::publish(committed.is_ok(), ctx.epoch);
    let seal = {
        let mut s = ctx
            .state
            .try_borrow_mut()
            .map_err(|_| OutputError::ReentrantCallback)?;
        record_accept(&mut s.stats, fill, committed)?;
        if let Some(notice) = s.consumer.accept().map_err(OutputError::Handoff)? {
            #[cfg(feature = "diagnostics")]
            accepted_trace::handoff(notice);
            handoff_batch(&mut s, notice)?;
        }
        let batch = s.batch.ok_or(OutputError::InvalidState)?;
        let done = batch.spec.remaining(
            s.stats.accepted_application_frames - batch.begin,
            s.stats.accepted_media_frames - batch.media_begin,
        )? == 0;
        if done && !s.consumer.armed() {
            let watermark = s.stats.accepted_application_frames;
            if let Some(b) = s.batch.as_mut() {
                b.sealed = Some(watermark);
            }
            s.phase = BackendState::Draining;
        }
        done && !s.consumer.armed()
    };
    #[cfg(test)]
    if tests::cancel_checkpoint(ctx, 1) {
        return Ok(());
    }
    if seal {
        ctx.signal();
    }
    Ok(())
}
/// Fixed metadata only. No ring/Arc/native owner is destroyed here.
fn handoff_batch(s: &mut State, notice: HandoffAcceptance) -> Result<(), OutputError> {
    s.batch_id = s
        .batch_id
        .checked_add(1)
        .ok_or(OutputError::FrameOverflow)?;
    let drain_begin = s.batch.ok_or(OutputError::InvalidState)?.drain_begin;
    s.batch = Some(Batch {
        spec: notice
            .new_finite_frames
            .map_or(BatchSpec::OutputFrames(u64::MAX), |frames| {
                BatchSpec::MediaFrames {
                    media_frames: frames,
                    max_output_frames: u64::MAX,
                }
            }),
        begin: s
            .stats
            .accepted_application_frames
            .checked_sub(notice.new_output_frames as u64)
            .ok_or(OutputError::FrameOverflow)?,
        media_begin: s
            .stats
            .accepted_media_frames
            .checked_sub(notice.new_media_frames as u64)
            .ok_or(OutputError::FrameOverflow)?,
        drain_begin,
        id: s.batch_id,
        sealed: None,
        flush_ok: false,
    });
    let b = s.batch.ok_or(OutputError::InvalidState)?;
    s.source_begin = [b.begin, b.media_begin];
    s.result = None;
    Ok(())
}
fn record_fill(stats: &mut OutputStats, fill: OutputFill, capacity: u64) {
    stats.buffers_dequeued = stats.buffers_dequeued.saturating_add(1);
    stats.requested_frames = stats
        .requested_frames
        .saturating_add(fill.requested_frames as u64);
    stats.media_frames_filled = stats
        .media_frames_filled
        .saturating_add(fill.media_frames as u64);
    stats.silent_frames_filled = stats
        .silent_frames_filled
        .saturating_add(fill.silent_frames as u64);
    if fill.silent_frames != 0 {
        stats.underrun_events = stats.underrun_events.saturating_add(1);
        stats.underrun_frames = stats
            .underrun_frames
            .saturating_add(fill.silent_frames as u64);
    }
    let frames = fill.requested_frames as u64;
    stats.min_requested_frames = if stats.min_requested_frames == 0 {
        frames
    } else {
        stats.min_requested_frames.min(frames)
    };
    stats.max_requested_frames = stats.max_requested_frames.max(frames);
    stats.min_capacity_bytes = if stats.min_capacity_bytes == 0 {
        capacity
    } else {
        stats.min_capacity_bytes.min(capacity)
    };
    stats.max_capacity_bytes = stats.max_capacity_bytes.max(capacity);
}
fn record_accept(
    stats: &mut OutputStats,
    fill: OutputFill,
    committed: Result<(), OutputError>,
) -> Result<(), OutputError> {
    committed?;
    // Preflight is performed before queue in the actual callback; keep helper atomic too.
    let total = stats
        .accepted_application_frames
        .checked_add(fill.requested_frames as u64)
        .ok_or(OutputError::FrameOverflow)?;
    let media = stats
        .accepted_media_frames
        .checked_add(fill.media_frames as u64)
        .ok_or(OutputError::FrameOverflow)?;
    let silence = stats
        .accepted_silent_frames
        .checked_add(fill.silent_frames as u64)
        .ok_or(OutputError::FrameOverflow)?;
    stats.accepted_application_frames = total;
    stats.accepted_media_frames = media;
    stats.accepted_silent_frames = silence;
    stats.buffers_queued = stats.buffers_queued.saturating_add(1);
    Ok(())
}
fn terminal_state(ctx: &Callback<'_>) -> TerminalState {
    if !ctx.valid.get() {
        return TerminalState::Closed;
    }
    let s = ctx.state.borrow();
    if let Some(result) = s.result {
        return TerminalState::Completed(result);
    }
    let Some(b) = s.batch else {
        return TerminalState::Open;
    };
    let Some(sealed_watermark) = b.sealed else {
        return TerminalState::Open;
    };
    let identity = TerminalBatch {
        native_epoch: std::num::NonZeroU64::new(ctx.epoch).expect("checked native epoch"),
        batch: std::num::NonZeroU64::new(b.id).expect("checked batch counter"),
        sealed_watermark,
    };
    if b.flush_ok {
        TerminalState::Committed(identity)
    } else {
        TerminalState::Ready(identity)
    }
}
fn commit_terminal(ctx: &Callback<'_>) -> Result<TerminalBatch, OutputError> {
    let identity = match terminal_state(ctx) {
        TerminalState::Ready(id) if ctx.state.borrow().phase == BackendState::Draining => id,
        TerminalState::Committed(_) => return Err(OutputError::TerminalCompletionCommitted),
        _ => return Err(OutputError::InvalidState),
    };
    // SAFETY: sealed live stream on its sole owner, outside process; no Rust borrow
    // spans flush. Native drained is dispatched on this owner only after return.
    let code = unsafe { sys::pw_stream_flush(ctx.stream.get(), true) };
    if code < 0 {
        return Err(OutputError::Drain(code));
    }
    ctx.state
        .borrow_mut()
        .batch
        .as_mut()
        .ok_or(OutputError::InvalidState)?
        .flush_ok = true;
    #[cfg(all(test, feature = "diagnostics"))]
    tests::terminal::flush_committed();
    Ok(identity)
}
unsafe extern "C" fn on_action(data: *mut c_void, _count: u64) {
    with_callback(data, |ctx| {
        // Asynchronous control uses explicit owner commit. The legacy blocking
        // finite-batch runner has no command plane and retains its owner action.
        if ctx.commit_policy.get() != CommitPolicy::BlockingBatch
            || ctx.state.borrow().phase != BackendState::Draining
            || !matches!(terminal_state(ctx), TerminalState::Ready(_))
        {
            return;
        }
        #[cfg(test)]
        if tests::cancel_checkpoint(ctx, 2) {
            return;
        }
        match commit_terminal(ctx) {
            Ok(_) => {
                #[cfg(test)]
                tests::cancel_checkpoint(ctx, 3);
            }
            Err(e) => ctx.fail(e),
        }
    });
}
unsafe extern "C" fn on_drained(data: *mut c_void) {
    #[cfg(all(test, feature = "diagnostics"))]
    tests::terminal::drained_observed();
    with_callback(data, |ctx| {
        // Ignore stale/duplicate events outside the committed owner batch.
        // Native callbacks carry no batch token; session adapters additionally
        // validate generation+epoch+batch before publishing terminal completion.
        if !matches!(terminal_state(ctx), TerminalState::Committed(_)) {
            return;
        }
        let matched = (|| {
            let mut s = ctx
                .state
                .try_borrow_mut()
                .map_err(|_| OutputError::ReentrantCallback)?;
            let b = s.batch.ok_or(OutputError::UnmatchedDrain)?;
            let watermark = b.sealed.ok_or(OutputError::UnmatchedDrain)?;
            if s.phase != BackendState::Draining
                || !b.flush_ok
                || watermark != s.stats.accepted_application_frames
                || b.drain_begin != s.last_terminal
            {
                return Err(OutputError::UnmatchedDrain);
            }
            s.result = Some(TerminalDrain {
                stream_epoch: ctx.epoch,
                batch: b.id,
                sealed_watermark: watermark,
                terminal_watermark: watermark,
                terminal_delta: watermark - b.drain_begin,
            });
            s.last_terminal = watermark;
            s.batch = None;
            s.phase = BackendState::Stopped;
            s.stats.matched_drains = s.stats.matched_drains.saturating_add(1);
            Ok(())
        })();
        if let Err(error) = matched {
            ctx.fail(error);
        } else {
            ctx.quit();
        }
    });
}
unsafe extern "C" fn on_timeout(data: *mut c_void, _count: u64) {
    with_callback(data, |ctx| ctx.fail(OutputError::TestTimeout));
}
unsafe extern "C" fn on_state(data: *mut c_void, _old: i32, new: i32, _message: *const c_char) {
    #[cfg(all(test, feature = "diagnostics"))]
    tests::terminal::state_observed(new);
    with_callback(data, |ctx| {
        if new == sys::pw_stream_state_PW_STREAM_STATE_ERROR
            || new == sys::pw_stream_state_PW_STREAM_STATE_UNCONNECTED
        {
            ctx.fail(OutputError::StreamState(new));
            return;
        }
        if let Ok(mut s) = ctx.state.try_borrow_mut() {
            s.native_state = new;
            s.stats.state_transitions = s.stats.state_transitions.saturating_add(1);
        } else {
            ctx.fail(OutputError::ReentrantCallback);
        }
    });
}
unsafe extern "C" fn on_format(data: *mut c_void, id: u32, param: *const spa::spa_pod) {
    if id != spa::SPA_PARAM_Format || param.is_null() {
        return;
    }
    with_callback(data, |ctx| {
        // SAFETY: native format callback supplies a valid pod for duration of callback; no retention.
        if unsafe { lp_pw_check_format(param) } != 0 {
            ctx.fail(OutputError::NegotiatedFormatMismatch);
            return;
        }
        if let Ok(mut s) = ctx.state.try_borrow_mut() {
            s.negotiated = true;
            if matches!(
                s.phase,
                BackendState::Created | BackendState::Connecting | BackendState::Ready
            ) {
                s.phase = if s.batch.is_some() {
                    BackendState::Running
                } else {
                    BackendState::Ready
                };
            }
        } else {
            ctx.fail(OutputError::ReentrantCallback);
        }
    });
}
unsafe extern "C" fn on_core_error(
    data: *mut c_void,
    id: u32,
    _seq: i32,
    code: i32,
    _message: *const c_char,
) {
    with_callback(data, |ctx| {
        if id == sys::PW_ID_CORE {
            ctx.runtime_error.set(Some(OutputError::CoreError(code)));
        }
        ctx.fail(OutputError::CoreError(code));
    });
}
static STREAM_EVENTS: sys::pw_stream_events = sys::pw_stream_events {
    version: sys::PW_VERSION_STREAM_EVENTS,
    destroy: None,
    state_changed: Some(on_state),
    control_info: None,
    io_changed: None,
    param_changed: Some(on_format),
    add_buffer: None,
    remove_buffer: None,
    process: Some(on_process),
    drained: Some(on_drained),
    command: None,
    trigger_done: None,
};
static CORE_EVENTS: sys::pw_core_events = sys::pw_core_events {
    version: sys::PW_VERSION_CORE_EVENTS,
    info: None,
    done: None,
    ping: None,
    error: Some(on_core_error),
    remove_id: None,
    bound_id: None,
    add_mem: None,
    remove_mem: None,
    bound_props: None,
};
fn count(index: usize, delta: i64) {
    #[cfg(feature = "diagnostics")]
    diagnostics::count(index, delta);
    #[cfg(test)]
    tests::count(index, delta);
    #[cfg(not(test))]
    let _ = (index, delta);
}
fn injected(step: u8) -> Result<(), OutputError> {
    #[cfg(test)]
    if tests::fault(step) {
        return Err(OutputError::Initialization);
    }
    #[cfg(not(test))]
    let _ = step;
    Ok(())
}
