//! Pure queue/occurrence contracts. No audio, threads, GUI or external dependencies.
#![forbid(unsafe_code)]
mod reducer;
mod types;
pub use reducer::{Effect, QueueReducer, Reduction};
pub use types::*;
