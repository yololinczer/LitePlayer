//! Per-runtime graph connection. All access is confined to the loop owner.
use super::sys;
use crate::{OutputEndpoint, OutputError, OutputRouteAuthority, OutputRouteSnapshot};
use std::{
    ffi::{CStr, c_char, c_void},
    marker::PhantomData,
    ptr::NonNull,
    rc::Rc,
};

unsafe extern "C" {
    fn lp_route_new(
        context: *mut sys::pw_context,
        audio: *mut sys::pw_core,
        loop_: *mut sys::pw_loop,
    ) -> *mut c_void;
    fn lp_route_destroy(owner: *mut c_void);
    fn lp_route_properties(properties: *mut sys::pw_properties, epoch: u64);
    fn lp_route_attach(owner: *mut c_void, stream: *mut sys::pw_stream, epoch: u64);
    fn lp_route_detach(owner: *mut c_void);
    fn lp_route_bind(owner: *mut c_void, generation: u64, media: u64, source: u64);
    fn lp_route_progress(owner: *mut c_void);
    fn lp_route_active(owner: *mut c_void, active: bool) -> i32;
    fn lp_route_request(owner: *mut c_void, serial: u64, cookie: u64, request: u64) -> i32;
    fn lp_route_revoke(owner: *mut c_void, authority: *const OutputRouteAuthority) -> i32;
    fn lp_route_snapshot(owner: *mut c_void, snapshot: *mut OutputRouteSnapshot);
    fn lp_route_endpoints(owner: *mut c_void, endpoints: *mut Endpoint, capacity: u32) -> u32;
    fn lp_route_connection_generation(owner: *mut c_void, generation: u64);
    fn lp_route_error_flags(owner: *mut c_void) -> u32;
    fn lp_route_error(owner: *mut c_void, kind: u32, error: *mut crate::CoreErrorFact) -> i32;
}
#[repr(C)]
#[derive(Clone, Copy)]
struct Endpoint {
    serial: u64,
    server_cookie: u64,
    name: [c_char; 256],
    description: [c_char; 256],
}
pub(super) struct RouteOwner {
    ptr: NonNull<c_void>,
    _thread: PhantomData<Rc<()>>,
}
impl RouteOwner {
    pub(super) fn connection_generation(&self, generation: u64) {
        // SAFETY: Native owner thread, before the first native dispatch.
        unsafe { lp_route_connection_generation(self.ptr.as_ptr(), generation) };
    }
    pub(super) fn capture_errors(&self, observer: &crate::CoreErrorObserver) {
        // SAFETY: C diagnostic storage is read only on its owning thread.
        let flags = unsafe { lp_route_error_flags(self.ptr.as_ptr()) };
        for (kind, needed) in [(1, !observer.has_first()), (2, !observer.has_loss())] {
            if flags & kind == 0 || !needed {
                continue;
            }
            let mut fact = std::mem::MaybeUninit::<crate::CoreErrorFact>::uninit();
            // SAFETY: repr(C) POD matches lp_core_error; a successful return
            // initializes every byte from zero-initialized Native storage.
            if unsafe { lp_route_error(self.ptr.as_ptr(), kind, fact.as_mut_ptr()) } == 1 {
                // SAFETY: successful native copy initialized the complete POD.
                let fact = unsafe { fact.assume_init() };
                if kind == 1 {
                    observer.capture_first(fact);
                } else {
                    observer.capture_loss(fact);
                }
            }
        }
    }
    pub(super) fn new(
        context: NonNull<sys::pw_context>,
        audio: NonNull<sys::pw_core>,
        loop_: NonNull<sys::pw_loop>,
    ) -> Result<Self, OutputError> {
        // SAFETY: all three parents live on this thread and outlive this owner.
        let ptr =
            NonNull::new(unsafe { lp_route_new(context.as_ptr(), audio.as_ptr(), loop_.as_ptr()) })
                .ok_or(OutputError::CoreConnection)?;
        Ok(Self {
            ptr,
            _thread: PhantomData,
        })
    }
    pub(super) fn properties(properties: NonNull<sys::pw_properties>, epoch: u64) {
        // SAFETY: owned mutable properties, before transfer to pw_stream_new.
        unsafe { lp_route_properties(properties.as_ptr(), epoch) };
    }
    pub(super) fn attach(&self, stream: NonNull<sys::pw_stream>, epoch: u64) {
        // SAFETY: sole output lifetime; detach runs before stream destruction.
        unsafe { lp_route_attach(self.ptr.as_ptr(), stream.as_ptr(), epoch) };
    }
    pub(super) fn detach(&self) {
        // SAFETY: owner thread; callback hooks and link proxies are retired synchronously.
        unsafe { lp_route_detach(self.ptr.as_ptr()) };
    }
    pub(super) fn bind(&self, generation: u64, media: u64, source: u64) {
        // SAFETY: direct session facts on the owner, no dispatch or borrowed callback state.
        unsafe { lp_route_bind(self.ptr.as_ptr(), generation, media, source) };
    }
    pub(super) fn progress(&self) {
        // SAFETY: existing owner loop; no Rust callback borrows held across this call.
        unsafe { lp_route_progress(self.ptr.as_ptr()) };
    }
    pub(super) fn active(&self, active: bool) -> i32 {
        // SAFETY: attached live stream, same owner thread; preserves the native graph gate.
        unsafe { lp_route_active(self.ptr.as_ptr(), active) }
    }
    pub(super) fn request(&self, serial: u64, cookie: u64, request: u64) -> i32 {
        // SAFETY: copies only; C revalidates live topology and creates its own authority.
        unsafe { lp_route_request(self.ptr.as_ptr(), serial, cookie, request) }
    }
    pub(super) fn revoke(&self, authority: OutputRouteAuthority) -> i32 {
        // SAFETY: immutable initialized ABI copy; C compares the entire binding.
        unsafe { lp_route_revoke(self.ptr.as_ptr(), &authority) }
    }
    pub(super) fn snapshot(&self) -> OutputRouteSnapshot {
        let mut snapshot = OutputRouteSnapshot::default();
        // SAFETY: initialized out storage; C writes exactly the shared repr(C) POD.
        unsafe { lp_route_snapshot(self.ptr.as_ptr(), &mut snapshot) };
        snapshot
    }
    pub(super) fn endpoints(&self) -> Vec<OutputEndpoint> {
        // Inventory is non-RT, bounded by the registry's fixed 768 slots.
        let mut entries = vec![
            Endpoint {
                serial: 0,
                server_cookie: 0,
                name: [0; 256],
                description: [0; 256]
            };
            768
        ];
        // SAFETY: writable array of the shared ABI type; capacity matches allocation.
        let count = unsafe {
            lp_route_endpoints(
                self.ptr.as_ptr(),
                entries.as_mut_ptr(),
                entries.len() as u32,
            )
        } as usize;
        entries[..count]
            .iter()
            .map(|e| {
                // SAFETY: C always terminates both fixed-size strings with snprintf.
                let name = unsafe { CStr::from_ptr(e.name.as_ptr()) }
                    .to_string_lossy()
                    .into_owned();
                // SAFETY: same bounded NUL-termination contract as name.
                let description = unsafe { CStr::from_ptr(e.description.as_ptr()) }
                    .to_string_lossy()
                    .into_owned();
                OutputEndpoint {
                    serial: e.serial,
                    server_cookie: e.server_cookie,
                    name,
                    description,
                }
            })
            .collect()
    }
}
impl Drop for RouteOwner {
    fn drop(&mut self) {
        // SAFETY: child streams gone; all listeners removed before parent core/context teardown.
        unsafe { lp_route_destroy(self.ptr.as_ptr()) };
    }
}
