//! User-facing wording for runtime and queue failures. Debug names of the
//! internal enums never reach the window; they go to stderr for diagnosis.
use liteplayer_runtime::{
    LocalSourceFailure, OutputError, RuntimeError,
    application::{CommandOutcome, CommandRejection, EditRejection, QueueError, SubmitError},
};

pub(crate) fn queue(error: QueueError) -> &'static str {
    match error {
        QueueError::NoNext => "This is the last track in the queue.",
        QueueError::NoPrevious => "No previous track in playback history.",
        QueueError::Capacity => "The queue is full.",
        QueueError::StaleRevision | QueueError::MissingOccurrence | QueueError::InvalidOrder => {
            "The queue changed meanwhile. Try again."
        }
        QueueError::InvalidSource | QueueError::InvalidIdentity => "This track cannot be queued.",
        QueueError::Closed => "Playback has stopped. Restart LitePlayer to continue.",
        QueueError::DuplicateOccurrence
        | QueueError::IdentityReuse
        | QueueError::CounterExhausted
        | QueueError::Unknown => "The queue could not be updated.",
    }
}

pub(crate) fn local(failure: LocalSourceFailure) -> &'static str {
    match failure {
        LocalSourceFailure::UnsupportedFormat | LocalSourceFailure::UnsupportedStreamLayout => {
            "This file's audio format is not supported."
        }
        LocalSourceFailure::InvalidOrCorrupt => "This file is damaged and cannot be played to the end.",
        LocalSourceFailure::DecoderInitialization => "This file could not be decoded.",
        LocalSourceFailure::ResourceBudget => "Not enough resources to play this file. Try again.",
        LocalSourceFailure::SourceChanged => {
            "The file was moved, renamed or changed. Rescan the music folder."
        }
        LocalSourceFailure::Io(std::io::ErrorKind::NotFound) => {
            "The file is missing. Check the music folder or drive, then rescan."
        }
        LocalSourceFailure::Io(std::io::ErrorKind::PermissionDenied) => {
            "LitePlayer has no permission to read this file."
        }
        LocalSourceFailure::Io(_) => "The file could not be read. Check the drive.",
    }
}

fn output(error: OutputError) -> &'static str {
    match error {
        OutputError::PipeWireServerLost { .. } => {
            "The audio server restarted. Press Play to continue."
        }
        OutputError::CoreConnection | OutputError::ContextCreation | OutputError::Initialization => {
            "Cannot connect to the audio server (PipeWire)."
        }
        _ => "The audio output failed.",
    }
}

pub(crate) fn runtime(error: RuntimeError) -> &'static str {
    match error {
        RuntimeError::OutputLost => {
            "No usable audio output. Select a stereo output device, then press Play."
        }
        RuntimeError::LocalSource(failure) => local(failure),
        RuntimeError::RemoteSource(failure) => crate::providers::transport_message(failure),
        RuntimeError::Native(e)
        | RuntimeError::NativePauseFailed(e)
        | RuntimeError::NativeResumeFailed(e)
        | RuntimeError::NativeVolumeFailed(e) => output(e),
        RuntimeError::QueueFull => "The queue is full.",
        RuntimeError::NoPlayableAudio => "This file contains no playable audio.",
        RuntimeError::RemoteSeekUnsupported
        | RuntimeError::RemoteExtentRequired
        | RuntimeError::RemoteSeekCostExceeded => "This stream cannot be seeked.",
        RuntimeError::SeekMappingUnavailable
        | RuntimeError::SeekOutputUnrealizable
        | RuntimeError::SeekTargetOutOfRange
        | RuntimeError::SeekArithmeticOverflow
        | RuntimeError::SeekFailed => "Cannot seek to this position.",
        RuntimeError::RouteBusy | RuntimeError::Superseded | RuntimeError::InvalidPlaybackState => {
            "Playback is busy. Try again."
        }
        RuntimeError::Closed | RuntimeError::Shutdown => {
            "Playback has stopped. Restart LitePlayer to continue."
        }
        _ => "Playback failed.",
    }
}

fn edit(error: EditRejection) -> &'static str {
    match error {
        EditRejection::NoUndo | EditRejection::TokenNotCurrent | EditRejection::NotUndoableEdit => {
            "Nothing to undo."
        }
        EditRejection::Capacity => "The queue is full.",
        EditRejection::NotWaiting => "The playing track cannot be moved or removed.",
        _ => "The queue changed meanwhile. Try again.",
    }
}

pub(crate) fn rejection(rejection: CommandRejection) -> &'static str {
    match rejection {
        CommandRejection::Queue(e) => queue(e),
        CommandRejection::Native(e) => runtime(e),
        CommandRejection::Edit(e) => edit(e),
    }
}

/// None for outcomes the user does not need to hear about.
pub(crate) fn outcome(outcome: CommandOutcome) -> Option<&'static str> {
    match outcome {
        CommandOutcome::Completed | CommandOutcome::Superseded { .. } => None,
        CommandOutcome::Rejected(r) => Some(rejection(r)),
        CommandOutcome::Unknown(_) => Some("Playback state is unknown. Restart LitePlayer."),
    }
}

pub(crate) fn submit(error: SubmitError) -> &'static str {
    match error {
        SubmitError::Full => "LitePlayer is busy. Try again.",
        SubmitError::Capacity => "The selection is too large for the queue.",
        SubmitError::Closed | SubmitError::CounterExhausted => {
            "Playback has stopped. Restart LitePlayer to continue."
        }
    }
}

pub(crate) fn library(error: &liteplayer_library::Error) -> &'static str {
    use liteplayer_library::Error as E;
    match error {
        E::StaleRevision => "The library changed. Try again after the list refreshes.",
        E::SourceChanged | E::Unavailable | E::Io(_) => {
            "Check the music folder or drive, then rescan the folder."
        }
        E::Unsupported => "This file's audio format is not supported.",
        E::Cancelled => "Cancelled.",
        E::Busy => "The library is busy. Try again in a moment.",
        E::Corrupt | E::Migration => "The library database is damaged or from another version.",
        E::Exhausted => "The library reached an internal limit.",
        E::Sql(_) | E::Invalid(_) => "The library could not complete this request.",
    }
}

/// Wording plus a stderr diagnostic carrying the internal value.
pub(crate) fn logged(context: &str, debug: impl std::fmt::Debug, text: &str) -> String {
    eprintln!("liteplayer: {context}: {debug:?}");
    text.to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn user_text_never_shows_debug_names() {
        let samples = [
            rejection(CommandRejection::Queue(QueueError::NoNext)),
            rejection(CommandRejection::Native(RuntimeError::OutputLost)),
            rejection(CommandRejection::Native(RuntimeError::InvalidPlaybackState)),
            rejection(CommandRejection::Native(RuntimeError::LocalSource(
                LocalSourceFailure::SourceChanged,
            ))),
            runtime(RuntimeError::Native(OutputError::PipeWireServerLost {
                server_cookie: 1,
                connection_generation: 1,
            })),
            submit(SubmitError::Closed),
        ];
        for text in samples {
            assert!(!text.contains('(') && !text.contains("::"), "{text}");
            assert!(text.ends_with('.'), "{text}");
        }
    }
}
