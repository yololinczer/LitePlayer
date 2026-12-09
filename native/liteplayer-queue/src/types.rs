use std::path::PathBuf;
pub const MAX_QUEUE: usize = 256;
macro_rules! id {
    ($name:ident,$n:expr) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
        pub struct $name([u8; $n]);
        impl $name {
            pub fn new(value: [u8; $n]) -> Result<Self, QueueError> {
                if value == [0; $n] {
                    Err(QueueError::InvalidIdentity)
                } else {
                    Ok(Self(value))
                }
            }
            pub fn bytes(self) -> [u8; $n] {
                self.0
            }
        }
    };
}
id!(QueueEntryId, 16);
id!(CanonicalId, 16);
id!(SelectedSourceId, 32);
id!(RepresentationId, 32);
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct CommandId(pub u64);
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueueEntry {
    pub id: QueueEntryId,
    pub canonical: CanonicalId,
    pub selected: SelectedSourceId,
    pub representation: RepresentationId,
    local: Option<PathBuf>,
    remote_revision: Option<u64>,
}
impl QueueEntry {
    pub fn new(
        id: QueueEntryId,
        canonical: CanonicalId,
        selected: SelectedSourceId,
        representation: RepresentationId,
        local: PathBuf,
    ) -> Result<Self, QueueError> {
        if !local.is_absolute()
            || local.as_os_str().len() > 1024
            || local.as_os_str().as_encoded_bytes().contains(&0)
        {
            return Err(QueueError::InvalidSource);
        }
        Ok(Self {
            id,
            canonical,
            selected,
            representation,
            local: Some(local),
            remote_revision: None,
        })
    }
    pub fn local_path(&self) -> &std::path::Path {
        self.local
            .as_deref()
            .expect("local_path requires a local QueueEntry")
    }
    pub fn local_path_if_any(&self) -> Option<&std::path::Path> {
        self.local.as_deref()
    }
    pub fn remote_revision(&self) -> Option<u64> {
        self.remote_revision
    }
    pub fn remote(
        id: QueueEntryId,
        canonical: CanonicalId,
        selected: SelectedSourceId,
        representation: RepresentationId,
        revision: u64,
    ) -> Result<Self, QueueError> {
        if revision == 0 {
            return Err(QueueError::InvalidSource);
        }
        Ok(Self {
            id,
            canonical,
            selected,
            representation,
            local: None,
            remote_revision: Some(revision),
        })
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum QueueError {
    InvalidIdentity,
    InvalidSource,
    DuplicateOccurrence,
    IdentityReuse,
    Capacity,
    StaleRevision,
    MissingOccurrence,
    InvalidOrder,
    NoNext,
    NoPrevious,
    Closed,
    CounterExhausted,
    Unknown,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum RepeatMode {
    #[default]
    Off,
    All,
    One,
}

#[derive(Clone, Debug)]
pub enum SessionCommand {
    ReplaceQueue {
        expected_revision: u64,
        entries: Vec<QueueEntry>,
    },
    PlayOccurrence {
        expected_revision: u64,
        occurrence: QueueEntryId,
    },
    Next,
    SetRepeat(RepeatMode),
    /// UX-Q01: return to the most recent history entry that still exists as a
    /// live queue occurrence. History is owned by this reducer; nothing else
    /// models "previous". Rejected atomically with `NoPrevious` when empty.
    Previous,
    RemoveOccurrence {
        expected_revision: u64,
        occurrence: QueueEntryId,
    },
    Reorder {
        expected_revision: u64,
        order: Vec<QueueEntryId>,
    },
    /// Product Pause is harmless after natural Ended. During native terminal
    /// commitment the endpoint wins; the owner never pauses a draining output.
    Pause,
    /// Product Play: resume an active instance, or open the next queued
    /// occurrence from Closed/Ended (replay the live final occurrence if ended).
    Resume,
    Stop,
    Shutdown,
}
impl SessionCommand {
    pub fn resources_bounded(&self) -> bool {
        match self {
            Self::ReplaceQueue { entries, .. } => entries.len() <= MAX_QUEUE,
            Self::Reorder { order, .. } => order.len() <= MAX_QUEUE,
            _ => true,
        }
    }
    pub fn is_terminal(&self) -> bool {
        matches!(self, Self::Stop | Self::Shutdown)
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UnknownReason {
    LostNativeEvidence,
    OwnerFailed,
    RetirementUnconfirmed,
    ContractMismatch,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AcceptedOccurrence {
    pub entry: QueueEntry,
    pub generation: u64,
    pub media_epoch: u64,
    pub source_revision: u64,
    pub detached: bool,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PendingOccurrence {
    pub entry: QueueEntry,
    pub command: Option<CommandId>,
    pub intent: u64,
    pub generation: Option<u64>,
}
