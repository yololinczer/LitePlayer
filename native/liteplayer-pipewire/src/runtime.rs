#![forbid(unsafe_code)]
use crate::{OutputConfig, OutputError, PipeWireOutput, ffi};
use liteplayer_audio::PcmConsumer;
/// One native session context/core. Replace outputs, not this runtime, per track.
/// No implicit worker, Clone, Send or Sync; final threading orchestration is deferred.
/// ```compile_fail
/// fn send<T:Send>(){}
/// send::<liteplayer_pipewire::PipeWireRuntime>();
/// ```
/// ```compile_fail
/// fn sync<T:Sync>(){}
/// sync::<liteplayer_pipewire::PipeWireRuntime>();
/// ```
/// ```compile_fail
/// fn clone<T:Clone>(){}
/// clone::<liteplayer_pipewire::PipeWireRuntime>();
/// ```
/// ```compile_fail
/// use liteplayer_pipewire::*;
/// use liteplayer_audio::PcmRingBuffer;
/// use liteplayer_core::{PcmFormat,PcmChannelLayout};
/// let format=PcmFormat::new(48000,PcmChannelLayout::Stereo).unwrap();
/// let (_,consumer)=PcmRingBuffer::new(format,4096).unwrap().split();
/// let mut runtime=PipeWireRuntime::new().unwrap();
/// let output=runtime.output(OutputConfig::new(format).unwrap(),consumer).unwrap();
/// drop(runtime); // forbidden: native children cannot outlive context/core
/// drop(output);
/// ```
/// ```compile_fail
/// use liteplayer_pipewire::*;
/// use liteplayer_audio::PcmRingBuffer;
/// use liteplayer_core::{PcmFormat,PcmChannelLayout};
/// let f=PcmFormat::new(48000,PcmChannelLayout::Stereo).unwrap();
/// let (_,a)=PcmRingBuffer::new(f,4096).unwrap().split();
/// let (_,b)=PcmRingBuffer::new(f,4096).unwrap().split();
/// let mut rt=PipeWireRuntime::new().unwrap();
/// let first=rt.output(OutputConfig::new(f).unwrap(),a).unwrap();
/// let second=rt.output(OutputConfig::new(f).unwrap(),b).unwrap(); // exclusive runtime loan
/// drop(first);drop(second);
/// ```
pub struct PipeWireRuntime {
    pub(crate) owner: ffi::RuntimeOwner,
}
impl PipeWireRuntime {
    /// Read-only diagnostic copies remain valid after this runtime is destroyed.
    pub fn core_errors(&self) -> crate::CoreErrorObserver {
        self.owner.errors.clone()
    }
    pub fn new() -> Result<Self, OutputError> {
        Ok(Self {
            owner: ffi::RuntimeOwner::new()?,
        })
    }
    pub fn output(
        &mut self,
        config: OutputConfig,
        consumer: PcmConsumer,
    ) -> Result<PipeWireOutput<'_>, OutputError> {
        PipeWireOutput::new(self, config, consumer)
    }
    /// Owner-thread idle dispatch. Blocks until native work or an external wake;
    /// the wake descriptor is borrowed for this call and never retained.
    pub fn dispatch(&mut self, wake: std::os::fd::BorrowedFd<'_>) -> Result<(), OutputError> {
        self.owner.dispatch(wake)
    }
    /// Wait for the wake descriptor after PipeWireServerLost was reported.
    pub fn wait_local(&mut self, wake: std::os::fd::BorrowedFd<'_>) -> Result<(), OutputError> {
        self.owner.wait_local(wake)
    }
    /// Measurement barrier only, outside playback. A core roundtrip settles
    /// deferred native proxy/buffer destruction, not physical playback.
    #[cfg(feature = "diagnostics")]
    pub fn settle_for_diagnostics(&mut self) -> Result<(), OutputError> {
        self.owner.settle()
    }
    /// Irrevocably retire dispatch/output creation and release the native loop
    /// owner lock before joining independent workers. Context destruction can
    /// follow via close(). Exclusive access proves no borrowed output exists.
    pub fn prepare_shutdown(&mut self) {
        self.owner.prepare_close();
    }
    /// Requires exclusive access, so Rust prevents closing while a borrowed output exists.
    pub fn close(&mut self) {
        self.owner.close();
    }
}
