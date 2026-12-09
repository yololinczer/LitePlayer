// Test-only empty owner wire. No native runtime or UI security decision.
#[cfg(test)]
pub(crate) fn d1_empty_wire() -> Wire {
    let (_, rx) = mpsc::sync_channel(INGRESS_CAPACITY);
    Wire {
        shared: Arc::new(Shared {
            hub: Mutex::new(Hub {
                snapshot: SessionSnapshot::default(),
                events: VecDeque::with_capacity(EVENT_CAPACITY),
                live: BTreeMap::new(), next_command: 0, sequence: 0,
                exhausted: false, shutdown: None, finished: false,
                #[cfg(feature = "diagnostics")] audit: Vec::new(),
                #[cfg(feature = "diagnostics")] audit_overflow: false,
            }),
            native: Mutex::new(None),
        }),
        rx,
    }
}
