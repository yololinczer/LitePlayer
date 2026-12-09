//! Private execution authority in the runtime UNIT TEST binary only.
//! No issued profile, public API, feature-only switch, URL or caller-supplied certificate.
use crate::{PreparationError as Error, SourceSpec};
use liteplayer_pipewire::diagnostics::{self, AcceptedTrace};
use std::{
    fs,
    os::unix::fs::{FileTypeExt, MetadataExt, PermissionsExt},
    path::PathBuf,
    sync::{
        Arc, Condvar, Mutex,
        atomic::{AtomicBool, AtomicU8, AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};
#[path = "cre/digest.rs"]
mod digest;
const FIXTURES: &str =
    include_str!("../../../tests/qualification/fixtures/local-prepared/manifest.tsv");

pub(crate) struct QualificationRun {
    runtime: PathBuf,
    pub fixtures: PathBuf,
    pub out: PathBuf,
    pid: u32,
    start: u64,
    cookie: u64,
    deadline: Instant,
    alive: AtomicBool,
    occupied: AtomicBool,
    nonce: AtomicU64,
    pub hold_checkpoint: AtomicU8,
    pub reached_checkpoint: AtomicU8,
    pub hold_promotion: AtomicBool,
    pub accepted_before_promotion: AtomicBool,
    pub native_arms: AtomicU64,
    pub hold_owner_state: AtomicU8,
    pub hold_before_arm: AtomicBool,
    lock: Mutex<()>,
    changed: Condvar,
    pub trace: Mutex<Option<AcceptedTrace>>,
    pub events: Mutex<Vec<String>>,
}
impl QualificationRun {
    pub fn load() -> Result<Arc<Self>, Error> {
        let path =
            std::env::var_os("RCG01_RUN_MANIFEST").ok_or(Error::PreparedAdmissionCancelled)?;
        let text = fs::read_to_string(path).map_err(|_| Error::PreparedAdmissionCancelled)?;
        if text.len() > 8192 {
            return Err(Error::PreparedAdmissionCancelled);
        }
        let fields: std::collections::BTreeMap<_, _> =
            text.lines().filter_map(|s| s.split_once('\t')).collect();
        let field = |s| {
            fields
                .get(s)
                .copied()
                .ok_or(Error::PreparedAdmissionCancelled)
        };
        let run = Arc::new(Self {
            runtime: PathBuf::from(field("runtime")?),
            fixtures: PathBuf::from(field("fixtures")?),
            out: PathBuf::from(field("out")?),
            pid: field("pid")?
                .parse()
                .map_err(|_| Error::PreparedAdmissionCancelled)?,
            start: field("start_ticks")?
                .parse()
                .map_err(|_| Error::PreparedAdmissionCancelled)?,
            cookie: field("cookie")?
                .parse()
                .map_err(|_| Error::PreparedAdmissionCancelled)?,
            deadline: Instant::now() + Duration::from_secs(120),
            alive: AtomicBool::new(true),
            occupied: AtomicBool::new(false),
            nonce: AtomicU64::new(0),
            hold_checkpoint: AtomicU8::new(0),
            reached_checkpoint: AtomicU8::new(0),
            hold_promotion: AtomicBool::new(false),
            accepted_before_promotion: AtomicBool::new(false),
            native_arms: AtomicU64::new(0),
            hold_owner_state: AtomicU8::new(0),
            hold_before_arm: AtomicBool::new(false),
            lock: Mutex::new(()),
            changed: Condvar::new(),
            trace: Mutex::new(None),
            events: Mutex::new(Vec::with_capacity(2048)),
        });
        run.verify_private_environment()?;
        if std::env::var("RCG05_TRACE").as_deref() == Ok("1") {
            latency::begin();
        }
        Ok(run)
    }
    fn verify_private_environment(&self) -> Result<(), Error> {
        let denied = Error::PreparedAdmissionCancelled;
        if !self.alive.load(Ordering::Acquire) || Instant::now() >= self.deadline {
            return Err(denied);
        }
        let m = fs::symlink_metadata(&self.runtime).map_err(|_| denied)?;
        let uid = fs::metadata("/proc/self").map_err(|_| denied)?.uid();
        if !m.is_dir()
            || m.permissions().mode() & 0o777 != 0o700
            || m.uid() != uid
            || self.runtime.parent() != Some(std::path::Path::new("/tmp"))
            || !self
                .runtime
                .file_name()
                .is_some_and(|n| n.to_string_lossy().starts_with("rcg01-pw-"))
            || self.fixtures != self.runtime.join("fixtures")
        {
            return Err(denied);
        }
        let fixtures = fs::symlink_metadata(&self.fixtures).map_err(|_| denied)?;
        let base = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let out = self.out.canonicalize().map_err(|_| denied)?;
        let authorized = [
            "../../reports/rust_core_migration_gate_review/rcg01/runs",
            "../../reports/rust_core/rcg06-native-library/raw-native",
            "../../reports/rust_core/rcg07-native-slint/raw-native",
        ]
        .iter()
        .filter_map(|p| base.join(p).canonicalize().ok())
        .any(|p| out.starts_with(p));
        if !fixtures.is_dir() || fixtures.uid() != uid || !authorized {
            return Err(denied);
        }
        for key in ["PIPEWIRE_RUNTIME_DIR", "XDG_RUNTIME_DIR"] {
            if std::env::var_os(key).as_deref() != Some(self.runtime.as_os_str()) {
                return Err(denied);
            }
        }
        if std::env::var("PIPEWIRE_REMOTE").as_deref() != Ok("b1-owned") {
            return Err(denied);
        }
        let socket = self.runtime.join("b1-owned");
        let s = fs::symlink_metadata(&socket).map_err(|_| denied)?;
        if !s.file_type().is_socket() || s.uid() != uid {
            return Err(denied);
        }
        let proc = PathBuf::from(format!("/proc/{}", self.pid));
        if fs::metadata(&proc).map_err(|_| denied)?.uid() != uid {
            return Err(denied);
        }
        let stat = fs::read_to_string(proc.join("stat")).map_err(|_| denied)?;
        let ticks = stat
            .rsplit_once(')')
            .ok_or(denied)?
            .1
            .split_whitespace()
            .nth(19)
            .and_then(|v| v.parse::<u64>().ok())
            .ok_or(denied)?;
        if ticks != self.start {
            return Err(denied);
        }
        let unix = fs::read_to_string("/proc/net/unix").map_err(|_| denied)?;
        let inode = unix
            .lines()
            .find_map(|l| {
                let f: Vec<_> = l.split_whitespace().collect();
                (f.len() == 8 && f[7] == socket.to_string_lossy()).then(|| f[6].to_owned())
            })
            .ok_or(denied)?;
        let owned = fs::read_dir(proc.join("fd"))
            .map_err(|_| denied)?
            .flatten()
            .any(|f| {
                fs::read_link(f.path())
                    .is_ok_and(|p| p.to_string_lossy() == format!("socket:[{inode}]"))
            });
        if !owned {
            return Err(denied);
        }
        Ok(())
    }
    fn fixture(&self, source: &SourceSpec) -> Result<(PathBuf, String), Error> {
        let SourceSpec::AutomaticLocal(path) = source else {
            return Err(Error::InvalidSource);
        };
        let p = fs::canonicalize(path).map_err(|_| Error::InvalidSource)?;
        if p.parent() != Some(self.fixtures.as_path()) {
            return Err(Error::InvalidSource);
        }
        let name = p
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or(Error::InvalidSource)?;
        let expected = FIXTURES
            .lines()
            .find_map(|l| {
                let f: Vec<_> = l.split('\t').collect();
                (f[0] == name).then(|| f[1].to_owned())
            })
            .ok_or(Error::InvalidSource)?;
        if digest::file(&p).map_err(|_| Error::InvalidSource)? != expected {
            return Err(Error::PreparedMetadataChanged);
        }
        Ok((p, expected))
    }
    pub fn grant_local(
        self: &Arc<Self>,
        source: &SourceSpec,
        actual_cookie: u64,
    ) -> Result<ExperimentPermit, Error> {
        self.verify_private_environment()?;
        if actual_cookie == 0 || actual_cookie != self.cookie {
            return Err(Error::PreparedAdmissionCancelled);
        }
        let (path, hash) = self.fixture(source)?;
        if self
            .occupied
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return Err(Error::NotReady);
        }
        let nonce = match self
            .nonce
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |v| v.checked_add(1))
        {
            Ok(old) => old + 1,
            Err(_) => {
                self.occupied.store(false, Ordering::Release);
                return Err(Error::CounterExhausted);
            }
        };
        self.note(format!(
            "permit_granted nonce={nonce} cookie={actual_cookie} source={}",
            path.display()
        ));
        Ok(ExperimentPermit {
            run: self.clone(),
            path,
            hash,
            nonce,
            next: 0,
            released: false,
        })
    }
    pub fn release(&self) {
        let _guard = self.lock.lock().unwrap();
        self.hold_checkpoint.store(0, Ordering::Release);
        self.hold_promotion.store(false, Ordering::Release);
        self.hold_owner_state.store(0, Ordering::Release);
        self.hold_before_arm.store(false, Ordering::Release);
        self.changed.notify_all();
    }
    pub fn note(&self, event: String) {
        let mut events = self.events.lock().unwrap();
        assert!(
            events.len() < 2048,
            "bounded qualification event trace exhausted"
        );
        events.push(event);
    }
    pub fn control_start(&self) -> Result<(), Error> {
        self.verify_private_environment()?;
        diagnostics::begin_accepted_trace(3_000_000, 32_768);
        self.note("control_started authority_kind=qualification_local profile_issued=false resource_model_qualified=false".into());
        Ok(())
    }
    pub fn after_dispatch(&self) {
        if self.hold_promotion.load(Ordering::Acquire) && diagnostics::accepted_handoffs() > 0 {
            self.accepted_before_promotion
                .store(true, Ordering::Release);
            let mut guard = self.lock.lock().unwrap();
            while self.hold_promotion.load(Ordering::Acquire) && self.alive.load(Ordering::Acquire)
            {
                guard = self
                    .changed
                    .wait_timeout(guard, Duration::from_millis(20))
                    .unwrap()
                    .0;
                assert!(
                    Instant::now() < self.deadline,
                    "qualification barrier deadline"
                );
            }
        }
    }
    pub fn control_finish(&self) {
        self.alive.store(false, Ordering::Release);
        self.release();
        self.note("control_finished".into());
        let trace = diagnostics::take_accepted_trace();
        // Preserve actual acceptance evidence even if the test thread unwinds.
        if let Some(t) = trace.as_ref() {
            latency::save_spans(t, &self.out);
            latency::finish(&self.out);
            use std::io::Write;
            if let Ok(file) = fs::File::create(self.out.join("accepted-owner.f32le")) {
                let mut file = std::io::BufWriter::with_capacity(256 * 1024, file);
                for sample in &t.samples[..t.sample_count] {
                    let _ = file.write_all(&sample.to_le_bytes());
                }
            }
            let _ = fs::write(
                self.out.join("accepted-owner-spans.txt"),
                format!("{:?}", &t.spans[..t.span_count]),
            );
        }
        let _ = fs::write(
            self.out.join("owner-lifecycle.txt"),
            format!("{:#?}", self.events.lock().unwrap()),
        );
        *self.trace.lock().unwrap() = trace;
    }
}
pub(crate) struct ControlTraceGuard(pub Arc<QualificationRun>);
impl Drop for ControlTraceGuard {
    fn drop(&mut self) {
        self.0.control_finish();
    }
}
// Non-Clone, moved to exactly one media worker. Cannot be constructed outside this module.
pub(crate) struct ExperimentPermit {
    run: Arc<QualificationRun>,
    path: PathBuf,
    hash: String,
    nonce: u64,
    next: u8,
    released: bool,
}
impl ExperimentPermit {
    pub fn before_open_verification(&self) {
        self.run.reached_checkpoint.store(2, Ordering::Release);
        let mut guard = self.run.lock.lock().unwrap();
        while self.run.hold_checkpoint.load(Ordering::Acquire) == 2 {
            guard = self
                .run
                .changed
                .wait_timeout(guard, Duration::from_millis(20))
                .unwrap()
                .0;
            assert!(
                Instant::now() < self.run.deadline,
                "before-open verification watchdog"
            );
        }
    }
    pub fn worker_finished(
        &self,
        result: &Result<crate::MediaReport, crate::RuntimeError>,
        facts: crate::WorkerFacts,
    ) {
        self.run.note(format!(
            "candidate_worker_finished nonce={} result={result:?} facts={facts:?}",
            self.nonce
        ));
    }
    pub fn checkpoint(&mut self, stage: u8) -> Result<crate::cre::Policy, Error> {
        if stage > 1 || self.next != stage {
            return Err(Error::PreparedAdmissionCancelled);
        }
        self.run
            .reached_checkpoint
            .store(stage + 1, Ordering::Release);
        let mut guard = self.run.lock.lock().unwrap();
        while self.run.hold_checkpoint.load(Ordering::Acquire) == stage + 1 {
            guard = self
                .run
                .changed
                .wait_timeout(guard, Duration::from_millis(20))
                .unwrap()
                .0;
            if Instant::now() >= self.run.deadline {
                return Err(Error::Timeout);
            }
        }
        drop(guard);
        self.run.verify_private_environment()?;
        if digest::file(&self.path).map_err(|_| Error::PreparedMetadataChanged)? != self.hash {
            return Err(Error::PreparedMetadataChanged);
        }
        let policy = crate::cre::Policy::proposed();
        if policy.revision != 2 || policy.budget_revision != 2 {
            return Err(Error::PreparedAdmissionCancelled);
        }
        self.next += 1;
        self.run.note(format!(
            "checkpoint nonce={} stage={stage} experimental_revision={}",
            self.nonce, policy.revision
        ));
        if stage == 1 {
            self.run.occupied.store(false, Ordering::Release);
            self.released = true;
        }
        Ok(policy)
    }
}
impl Drop for ExperimentPermit {
    fn drop(&mut self) {
        if !self.released {
            self.run.occupied.store(false, Ordering::Release);
        }
    }
}

mod application_tests;
mod codec_tests;
mod local_prepared_tests;

pub(crate) mod latency;
mod latency_tests;
mod remote_tests;

mod library_tests;
#[cfg(feature = "slint-qualification")]
mod slint_tests;
