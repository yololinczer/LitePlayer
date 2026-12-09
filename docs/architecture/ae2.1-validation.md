# AE2.1 validation — 2026-10-13

## Phase AE2.1 goal

Добавлен native orchestration owner `liteplayer-engine` и pure Rust playback
contracts/state model. Production VLC/Qt playback не изменён; media не реализовано.

## Baseline

Последний подтверждённый полный AE2.0 gate: **7628 passed / 0 failed,
14 subtests**, 704.36 с. Новый before full pytest не запускался: согласно AE2.1
policy, полный pytest выполнен ровно один раз в конце. Before snapshot сохранён;
AE2.0 Cargo gate и before packaging выполнены до изменений.

## Environment

```text
OS: Fedora Linux 44 (Workstation Edition)
Python: 3.14.7
Rust: rustc 1.99.0 (b940084d7 2026-09-28)
Cargo: cargo 1.99.0 (5f94df478 2026-08-27)
target: x86_64-unknown-linux-gnu
edition: 2024
resolver: 3
MSRV: not established
rustup/system Rust: not installed
```

Переиспользован официальный временный toolchain AE2.0 из
`/tmp/liteplayer-ae20-4kscka0h/toolchain`. Системное окружение не изменено.
Cargo checks выполнены с temporary PATH/CARGO_HOME и offline mode.

## AE2.0 regression gate

```text
workspace: PASS — original 4 smoke tests retained
ADR: PASS — ownership/graphs/unsafe revised; invariants preserved
Python production isolation: PASS — before/after hashes unchanged
```

Исторический ae2.0-validation.md сохранён без изменений.

## New crate

```text
liteplayer-engine
├── Cargo.toml
├── src/lib.rs
└── tests/state_machine.rs
```

Player владеет state, active source/generation, identity high-water marks,
pending seek и shutdown context. No decoder/audio resources exist yet.
`apply(command)` и `observe(fact)` возвращают Result<Transition, PlaybackError>.
Transition содержит state и максимум одно optional outward event; нет queue,
callbacks/event loop. Public domain contracts доступны через engine re-exports.

## Actual dependency graph

```text
liteplayer-engine → liteplayer-core
liteplayer-ffmpeg: no dependencies
liteplayer-audio: no dependencies
liteplayer-python: no dependencies
liteplayer-core: no dependencies
```

Пять crate, один local edge, ноль cycles. No fake backend coupling.

## Approved future dependency graph

```text
python → engine → core
                → ffmpeg → core
                → audio  → core
```

Core не зависит от engine/backends/Python/Qt/network implementation.
Backend → engine/python и engine → python запрещены. Python state machine
не владеет. Сейчас python → engine edge также не добавлен, потому что adapter
ещё не использует engine; его marker API не изменён.

## Unsafe policy

Unsafe запрещён по умолчанию. Будущие exceptions разрешены только в явно
выделенных приватных и отдельно reviewed FFI/platform modules:
FFmpeg C FFI в liteplayer-ffmpeg; native audio FFI в liteplayer-audio only if needed.
Core, engine и python остаются safe. Сегодня все пять библиотек и все external
tests используют forbid(unsafe_code); raw pointers/handles наружу не выходят.

## Core types

PlaybackGeneration, SourceId, MediaPosition, SeekRequestId, PlaybackState,
PlaybackCommand, CommandKind, BackendFailure, BackendEvent, BackendEventKind,
PlaybackEvent, PlaybackError. Engine types: Player, Transition; PendingSeek private.
No trait hierarchy, framework or FFmpeg taxonomy introduced.

## Playback states

```text
Closed, Opening, Ready, Playing, Paused, Seeking,
Ended, Failed, ShuttingDown, Shutdown
```

Playing/Paused — logical control modes, не certification audible output.
Buffering/Draining/Starved/Recovering отсутствуют.

## Commands

```text
Open { source: SourceId }, Play, Pause, Resume,
Seek { position: MediaPosition }, Stop, Shutdown
```

SourceId — opaque u64 logical handle; URL/provider data отсутствуют.
MediaPosition — nonnegative milliseconds on media timeline, не wall-clock time.

## Backend/internal events

```text
OpenSucceeded, OpenFailed, SeekSucceeded, SeekFailed,
EndReached, BackendError, ShutdownComplete
```

Instance facts содержат generation. Seek facts дополнительно содержат request ID;
успешный seek сообщает observed position. ShutdownComplete — Player-wide teardown
fact и не требует playback generation. AE2.1 не генерирует backend facts сама.

## Outward playback events

```text
Opening, Opened, Playing, Paused, SeekStarted, SeekCompleted,
Stopped, Ended, Failed, ShutdownStarted, ShutdownComplete
```

Все instance events generation-bearing. Shutdown notifications содержат optional
generation: None при shutdown без active source. No-op/error не emits events.

## Generation semantics

```text
created when: every accepted Open, including the same SourceId
invalidated when: replacement, Stop, Shutdown
stale event behavior: typed StaleGeneration; no mutation, no outward event
```

Nonzero strong type, Copy/Clone/Eq/Ord/Debug. Pause/Resume/Seek не меняют generation.
High-water mark сохраняется после cancellation. Checked exhaustion даёт typed
error, без wrapping/reuse и без изменения state.

SeekRequestId защищает отдельные completion внутри одной generation. Duplicate
или старый request даёт StaleSeek; новый seek не может завершиться/упасть от старого
completion. Seek epoch/generation не введены. Correlation будущих same-generation
media observations при реальном seek остаётся задачей последующих phases.

## Stop semantics

Stop закрывает logical source и переводит в Closed, отменяя active generation
и pending seek. Stopped event содержит отменённую generation. Stop в Closed —
no-op. Новый playback требует Open; никакое hardware/resource close не выполняется.

## EOF semantics

EndReached допустим только из Playing и переводит в Ended. Source/generation
остаются inspectable. Play после EOF — typed error; restart требует нового Open.
EOF observation не моделируется внутри Player.

## Failed semantics

OpenFailed, SeekFailed и BackendError переводят в Failed. Pending seek отменяется;
source/generation сохраняются для inspection. State terminal для этого logical
playback; новый Open либо Stop/Shutdown допустимы. Seek failure не возвращает
Playing/Paused без подтверждённой recovery.

## Shutdown semantics

Shutdown отменяет playback и переводит в ShuttingDown; отдельный backend
ShutdownComplete переводит в terminal Shutdown. Playback commands после начала
shutdown дают Shutdown error. Повторный Shutdown — no-op в обоих shutdown states.
Completion notifications сохраняют generation отменённого instance, если он был.

## Transition table

Command table: N=NoSource, I=InvalidCommand, X=Shutdown error, = no-op/no event.
Open/Seek также могут вернуть checked identity exhaustion error без изменения
состояния. Public ownership invariants не нарушаются через API.

| State | Open | Play | Pause | Resume | Seek | Stop | Shutdown |
|---|---|---|---|---|---|---|---|
| Closed | Opening | N | N | N | N | =Closed | ShuttingDown |
| Opening | Opening | I | I | I | I | Closed | ShuttingDown |
| Ready | Opening | Playing | I | I | Seeking | Closed | ShuttingDown |
| Playing | Opening | I | Paused | I | Seeking | Closed | ShuttingDown |
| Paused | Opening | I | I | Playing | Seeking | Closed | ShuttingDown |
| Seeking | Opening | I | I | I | I | Closed | ShuttingDown |
| Ended | Opening | I | I | I | I | Closed | ShuttingDown |
| Failed | Opening | I | I | I | I | Closed | ShuttingDown |
| ShuttingDown | X | X | X | X | X | X | =ShuttingDown |
| Shutdown | X | X | X | X | X | X | =Shutdown |

Backend table: generation validation comes first; any mismatch => StaleGeneration.
G=no active generation; I=InvalidBackendEvent; Q=StaleSeek. Seek completion requires
matching pending request. Restore= saved Ready/Playing/Paused mode.

| State | OpenSucceeded | OpenFailed | SeekSucceeded | SeekFailed | EndReached | BackendError | ShutdownComplete |
|---|---|---|---|---|---|---|---|
| Closed | G | G | G | G | G | G | I |
| Opening | Ready | Failed | Q | Q | I | Failed | I |
| Ready | I | I | Q | Q | I | Failed | I |
| Playing | I | I | Q | Q | Ended | Failed | I |
| Paused | I | I | Q | Q | I | Failed | I |
| Seeking | I | I | Restore | Failed | I | Failed | I |
| Ended | I | I | Q | Q | I | I | I |
| Failed | I | I | Q | Q | I | I | I |
| ShuttingDown | G | G | G | G | G | G | Shutdown |
| Shutdown | G | G | G | G | G | G | I |

## Invalid transition policy

Typed domain error; no panic, mutation or outward event. Invalid intents and
invalid facts различаются. Stale identity checks precede state mutation. Errors
have sanitized Display/std::error::Error, без free-form backend buffers/credentials.

## Idempotency policy

Stop in Closed и repeated Shutdown in ShuttingDown/Shutdown — единственные no-ops.
Other duplicate transport commands — typed errors. Open всегда новый logical
playback, включая повторный identical source. Seek while Seeking — typed error.

## Replacement behavior

Open B заменяет A из любого non-shutdown state, atomically отменяет A/pending seek
и создаёт generation B. B остаётся Opening до своего OpenSucceeded. Late A success,
failure, EOF, seek completion или backend error не влияют на B.

## Stale event certification

PASS:

- replacing_opening_source_rejects_late_success_and_only_opens_b
- replacement_rejects_all_old_facts_from_every_loaded_state (7 states × 6 facts)
- stale_eof_never_ends_replacement_source (while B Opening and Playing)
- unknown_generation_is_rejected_in_every_state_before_mutation (10 × 6)
- late_seek_completion_cannot_complete_or_fail_a_new_seek_in_same_generation
- stop_cancels_pending_seek_and_never_reuses_generation

Rejected inputs compare complete Player snapshots, including private identity
high-water marks. Result Err contains no outward notification.

## Tests added

```text
Rust tests: 27 added
core contract tests: 7
engine external tests: 18
engine internal exhaustion tests: 2
original foundation smoke tests retained: 4
total: 31 passed / 0 failed
```

Two exhaustive explicit tables cover 70 command/state and 70 fact/state pairs,
all states, valid transitions and rejection classes. Additional tests cover
happy path, EOF, seek restoration in Ready/Playing/Paused, failures, replacement,
shutdown from all non-shutdown states, idempotency and independent Players.
No proptest or other testing dependency added.

## Cargo check

PASS — cargo check --workspace --all-targets.

## Cargo test

PASS — cargo test --workspace, 31 tests; all five crates participate.

## Cargo fmt

PASS — cargo fmt --all -- --check.

## Cargo clippy

PASS — cargo clippy --workspace --all-targets --all-features -- -D warnings.

## Cargo metadata

PASS — cargo metadata --no-deps --format-version 1; five packages, only engine→core,
no cycles. Cargo.lock regenerated by Cargo with the local dependency, not ignored.
It remains a new untracked file intended for application version control;
no staging/commit performed.

## Unsafe occurrences

```text
0 unsafe operations/functions/FFI
```

forbid(unsafe_code) enforced in all source/external test files. Runtime source audit
also found no global static mutable state, wall-clock dependency, panic/unwrap,
thread/runtime/network/Python integration.

## Third-party dependencies

```text
0
```

Only one local path dependency exists. No FFmpeg, OS audio, PyO3, Tokio or network
library is linked by this workspace.

## Python targeted validation

```text
325 passed, 8 subtests passed in 69.24s (0:01:09)
```

Real suites: test_critical_scenarios.py, test_playback_scenarios.py,
test_remote_recovery.py, test_remote_recovery_rearm.py, test_playback_fast_start.py,
test_playback_orchestration.py, test_queue_ux_scenarios.py,
test_keyboard_media_integration.py, test_release_scenarios.py,
test_cover_lifecycle.py, test_memory_lifetime.py, test_qt_application_lifetime.py.

## Full pytest

```text
7628 passed, 2 warnings, 14 subtests passed in 793.69s (0:13:13)
failures: 0
full pytest runs during AE2.1: 1 (final gate only)
```

Two multiprocessing fork warnings, already present in AE2.0, remain unchanged.

## Subtests

```text
baseline: 14 passed
full after: 14 passed
targeted: 8 passed
```

## Qt lifetime regression

Phase 15.0.9A lifetime regression PASS.
`test_dispatch_and_gui_share_one_session_application` passed; targeted JUnit
confirms no failure/error/skip.

## Compileall

PASS — main.py, cache_manager.py, audio, core, integrations, services, ui, utils,
assets, tests and scripts, using the existing .venv Python convention.

## git diff --check

PASS. Native source/docs checked separately for trailing whitespace/final newline.

## Packaging

Wheel and sdist PASS. Distribution members and SHA-256 for every included file
are identical to AE2.0 before snapshot. Native/Cargo/target sources/artifacts,
including an explicit target exclusion probe, do not ship. Python packaging inputs
and release semantics unchanged.

## Installed smoke

PASS for fresh wheel/sdist installs in independent venv; application installed
fresh, existing dependencies reused through symlinks. Full cheap harness completed:
imports/resources/storage/entrypoint, orchestration/search, PlayerBar and GUI
shutdown; read-only application files retain hashes; four CWDs per artifact
(repository, /tmp, home, arbitrary directory). No network or Rust required.
GUI uses the existing silent engine and fake providers, not live audio certification.
`liteplayer_native` remains unavailable, as intended.

## Runtime footprint

```text
Rust loaded by Python: NO
threads: 0 new
timers: 0 new
processes: 0 new
RAM overhead from native integration: 0
```

These refer to product runtime; build/test tooling is separate.

## Production changes

```text
Python production files: 0 changed
playback behavior: unchanged
runtime dependencies: unchanged
```

All existing application/test/script/packaging files and .gitignore retain their
before SHA-256. Preexisting user changes preserved.

## Diff review

Only native Rust source/manifests/lock/README and architecture documents changed.
ffmpeg/audio/python API and dependency manifests unchanged; source updates there
are documentation only. AE2.0 historical report unchanged. No production playback,
UI, backend selector, CI platform, Python packaging change or toolchain pin.
Evidence retained in `/tmp/liteplayer-ae21-hoglu8i8`: before-hashes.json, ae20-gate-*.log,
cargo-*.log, cargo-validation.json, targeted.xml, targeted-pytest.log,
full-pytest.log, compileall.log, diff-check.log, validation-complete.json,
before/after-contents.json, packages.json, packaging-audit.py and packaging logs.

## Remaining limitations

```text
No FFmpeg integration.
No PCM.
No audio output.
No Python/native bridge.
No network.
```

No real media seek, decoder, output observation or worker/thread model. Only
current Linux x86_64 toolchain validated; no MSRV/cross-platform certification.

## Next phase

```text
AE2.2 — FFmpeg Safe Wrapper
```

Не выполнялась; FFmpeg FFI не начинался.

**PHASE AE2.1 COMPLETE — NATIVE PLAYBACK CONTRACTS AND STATE MODEL ESTABLISHED**

`liteplayer-engine` владеет playback lifecycle, а `liteplayer-python` остаётся
thin adapter, потому что Player, transitions, generations и cancellation находятся
в engine, а Python crate не содержит state machine или backend composition.

Late event старой generation не может изменить текущий playback state, потому что
Player проверяет его generation до любой mutation/notification и возвращает typed
StaleGeneration при mismatch, а seek completion дополнительно проверяет request ID.
