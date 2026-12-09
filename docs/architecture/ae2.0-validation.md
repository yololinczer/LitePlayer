# Phase AE2.0 validation — 2026-10-13

## Phase AE2.0 goal

Создан изолированный Rust foundation Audio Engine v2 и ADR. Playback не реализован.

## Baseline

```text
pytest before: 7628 passed, 2 warnings, 14 subtests passed in 710.85s (0:11:50)
failures: 0
subtests: 14 passed
```

## Environment

```text
OS: Fedora Linux 44 (Workstation Edition)
Python: 3.14.7
Rust: rustc 1.99.0 (b940084d7 2026-09-28)
Cargo: cargo 1.99.0 (5f94df478 2026-08-27)
target: x86_64-unknown-linux-gnu
edition: 2024
resolver: 3
rustup: not installed
MSRV: not established in AE2.0
```

Системный Rust отсутствовал. Для обязательных проверок использован временный
официальный stable toolchain в `/tmp/liteplayer-ae20-4kscka0h/toolchain`. Пять компонентов
(rustc, Cargo, std, Clippy, rustfmt) проверены по SHA-256 официального
[stable manifest](https://static.rust-lang.org/dist/channel-rust-stable.toml),
датированного 2026-10-01; копия manifest сохранена с evidence. Системные
компоненты, PATH пользователя и Python-окружение не изменены. В native-проверках
использовались временные PATH/CARGO_HOME и offline mode. Toolchain pin не добавлен:
существующей native policy нет; edition/resolver проверены на указанном stable.

## Repository audit

```text
existing build system: setuptools.build_meta
existing packaging: explicit Python packages/modules + MANIFEST.in; GUI entrypoint
existing CI: none
existing native code/workspace: none
```

Рабочая директория изначально содержала изменения прошлых фаз. Они сохранены;
production footprint AE2.0 определён относительно снимка до этой фазы.

## Workspace created

```text
native/
├── Cargo.toml
├── Cargo.lock
├── README.md
├── liteplayer-core/
├── liteplayer-ffmpeg/
├── liteplayer-audio/
└── liteplayer-python/
    # Each crate: Cargo.toml, src/lib.rs, tests/foundation.rs

docs/architecture/
├── audio-engine-v2.md
└── ae2.0-validation.md
```

## Crates

| Crate | Responsibility | Dependencies |
|---|---|---|
| liteplayer-core | Future pure domain contracts | 0 |
| liteplayer-ffmpeg | Future safe FFmpeg / FFI boundary | 0 |
| liteplayer-audio | Future bounded PCM / output / clock | 0 |
| liteplayer-python | Future outer Python facade | 0 |

Каждый crate сейчас экспортирует только `ENGINE_GENERATION` и имеет внешний
smoke-тест видимости. Player/Decoder/AudioClock API, state machine и traits не добавлены.

## Dependency graph

Фактический Cargo metadata graph: четыре независимых crate, **0 edges, 0 cycles**.
ADR разрешает будущие зависимости python → ffmpeg/audio/core и ffmpeg/audio → core;
обратные зависимости запрещены. Сегодня local dependencies тоже отсутствуют.

## Unsafe policy

```text
unsafe occurrences (blocks/functions/FFI): 0
forbid(unsafe_code): all 4 libraries and 4 external smoke tests
```

Будущий unsafe разрешён только в узком приватном FFI/platform слое
liteplayer-ffmpeg после отдельного пересмотра его crate-wide forbid.
Raw FFmpeg pointers не пересекают эту границу.

## Third-party Rust dependencies

```text
new Rust crates: 4
third-party Rust dependencies: 0
```

## Architecture invariants

1. Rust owns playback hot path.
2. PCM MUST NOT cross the Python boundary during normal playback.
3. Unsafe isolated to the native FFI/platform boundary in liteplayer-ffmpeg.
4. Decoder never knows UI/provider logic.
5. Audio output never knows network/provider logic.
6. Every audio/media buffer has explicit bounded capacity.
7. VLC remains production default until explicit v2 parity certification.
8. State derives from observable state, not timeout-only guesses where stronger state exists.
9. Cancellation and generation ownership are explicit.
10. No native backend becomes default through implicit fallback.

Дополнительно: Player владеет playback resources; нет global mutable singleton.
Python владеет product orchestration. Callback не выполняет network/resolver,
Python/Qt calls, database, blocking logging/mutex waits или allocation-heavy work.
Transport не знает audio device. Async/network runtime отделён от real-time path.
Typed internal errors преобразуются в sanitized external events; signed URLs,
cookies, Authorization и tokens не логируются. Метрики и logging stack отложены.

## Production integration

```text
Rust loaded by LitePlayer: NO
FFmpeg linked: NO (new workspace)
PyO3 linked: NO
Python extension built: NO
audio device opened: NO (new workspace)
backend selector / experimental UI setting: NO
Cargo required for ordinary Python build/install/launch: NO
```

## Production Python changes

```text
files: 0
behavior change: NO
runtime dependencies changed: NO
```

SHA-256 всех существующих исходников, тестов, scripts и Python packaging inputs
совпали с before snapshot. Единственное изменение существующего файла этой фазы —
append `native/target/` в .gitignore с сохранением исходных байтов.

## Cargo validation

```text
cargo check --workspace --all-targets: PASS
cargo test --workspace: PASS (4 external smoke tests; all crates participate)
cargo fmt --all -- --check: PASS
cargo clippy --workspace --all-targets --all-features -- -D warnings: PASS
cargo metadata --no-deps --format-version 1: PASS
```

Проверки выполнены в итоговом `native/`; third-party resolution не требовался.

## Python targeted validation

```text
325 passed, 8 subtests passed in 60.25s (0:01:00)
```

Suites: test_critical_scenarios.py, test_playback_scenarios.py,
test_remote_recovery.py, test_remote_recovery_rearm.py, test_playback_fast_start.py,
test_playback_orchestration.py, test_queue_ux_scenarios.py,
test_keyboard_media_integration.py, test_release_scenarios.py,
test_cover_lifecycle.py, test_memory_lifetime.py, test_qt_application_lifetime.py.
Они покрывают AudioEngine, recovery/re-arm, Fast Start, queue/playback,
MPRIS/media integration, shutdown, cover lifecycle и Qt application lifetime.

## Full pytest

```text
7628 passed, 2 warnings, 14 subtests passed in 704.36s (0:11:44)
failures: 0
```

Два предупреждения multiprocessing fork уже присутствовали в baseline.

## Subtests

```text
before: 14 passed
after: 14 passed
targeted: 8 passed
```

## Qt lifetime regression

Phase 15.0.9A lifetime regression: **PASS**.
`tests/test_qt_application_lifetime.py::test_dispatch_and_gui_share_one_session_application`
прошёл в targeted suite; JUnit подтверждает отсутствие failure/error/skip.

## Compileall

**PASS**: main.py, cache_manager.py, audio, core, integrations, services, ui,
utils, assets, tests, scripts; `.venv/bin/python -m compileall -q`.

## git diff --check

**PASS**. Новые source/docs отдельно проверены на whitespace и конечный newline.

## Packaging

Wheel и sdist: **PASS**. Их состав и SHA-256 каждого включённого файла полностью
совпадают с дофазными artifacts. `native/`, Cargo.lock, target и специально
созданный target probe в distributions отсутствуют. Python packaging metadata
не менялись.

Cargo.lock: **untracked (new file), intended for version control**, не ignored.
Создан самим Cargo; policy — хранить application lockfile для reproducibility.
Коммит и staging в этой фазе не выполнялись. Игнорируется только native/target/.

## Installed smoke

**PASS** для свежих wheel/sdist installs в отдельных venv. Existing dependencies
переиспользованы через symlinks, application установлен заново, без сети и без
Rust. Проверены installed imports, resources, storage, orchestration/search,
GUI entrypoint, PlayerBar и shutdown. GUI smoke использует silent engine и mocked
providers; оно не заявляет native audio/live-provider certification.
`liteplayer_native` недоступен в установленных окружениях, как и требуется.

## Read-only package

**PASS** для wheel и sdist. Application files/directories read-only;
хеши до/после installed smoke совпали, данные вынесены в disposable profile.

## Multi-CWD

**PASS**, четыре CWD для каждого artifact: repository, /tmp, home и произвольный
каталог. Installed smoke, GUI entrypoint и PlayerBar пройдены в каждом.

## Runtime footprint

```text
new runtime threads: 0
new timers: 0
new processes: 0
new runtime RAM overhead from Rust integration: 0
```

Это свойство отсутствия runtime integration; ресурсы tooling/build/test не относятся
к production process.

## Diff review

Только native workspace, docs/architecture и .gitignore append. Production
Python, playback, UI, requirements и packaging metadata не менялись этой фазой.
No CI platform / rust-toolchain.toml introduced. Evidence сохранено в `/tmp/liteplayer-ae20-4kscka0h`:
environment.json, before-hashes.json, baseline-pytest.log, cargo-*.log,
cargo-validation.json, targeted.xml, targeted-pytest.log, final-pytest.log,
compileall.log, diff-check.log, before/after-contents.json, packages.json,
packaging-audit.py, before/after-packaging.log, rust-stable-manifest.toml.

## Remaining limitations

```text
No playback functionality exists yet.
No FFmpeg integration exists yet.
No audio output exists yet.
No Python/native bridge exists yet.
```

Validated target only: Linux x86_64. Crate graph is platform-independent;
Windows/macOS backends and MSRV certification remain deferred.

## Next phase

```text
AE2.1 — Core Playback Contracts & State Model
```

Не выполнялась. Дальнейшие AE2.2–AE2.7 границы перечислены в ADR.

**PHASE AE2.0 COMPLETE — RUST AUDIO ENGINE V2 FOUNDATION ESTABLISHED**

После AE2.0 существующий LitePlayer не зависит от нового Rust core, потому что
Python не импортирует и не загружает Rust, а его build/install/launch остаются
на прежнем setuptools и VLC/Qt пути.

Граница будущего ядра зафиксирована так: Python отвечает за UI, queue, providers,
resolver, library, playlists и product policy, Rust отвечает за bytes, packets,
frames, PCM, clocks, device и low-level recovery, а unsafe разрешён только
в узком FFI/platform слое liteplayer-ffmpeg после отдельной integration review.
