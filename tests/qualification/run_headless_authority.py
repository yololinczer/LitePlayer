#!/usr/bin/env python3
"""RCG-02 process orchestration; PCM/product decisions remain in Rust owner."""

import argparse
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

import run_local_prepared as rcg01

TEST = "qualification::application_tests::headless_authority"
CASES = [
    "nui-undo-playing",
    "nui-undo-budget",
    "nui-undo-detached",
    "nui-origin-playnow",
    "nui-undo-bound",
    "nui-undo-previous",
    "nui-undo-replay",
    "nui-undo-commit",
    "nui-origin-gapless",
    "nui-undo-remove",
    "nui-undo-reorder",
    "nui-undo-group",
    "nui-undo-multiple",
    "nui-undo-duplicate",
    "nui-undo-eof",
    "nui-undo-next",
    "nui-undo-pause",
    "nui-undo-seek",
    "nui-undo-stale",
    "nui-undo-playnow",
    "nui-undo-stop",
    "nui-undo-missing-source",
    "nui-undo-prepared",
    "ordinary",
    "pause-failure",
    "resume-failure",
    "counter-terminal",
    "shutdown-command",
    "natural",
    "ended-pause",
    "ended-replay",
    "ended-history",
    "ended-add",
    "ended-next",
    "ended-play-now",
    "terminal-pause",
    "terminal-resume",
    "tiny-terminal",
    "missing-source",
    "duplicates-remove-reorder",
    "pending-remove",
    "pending-reorder",
    "rapid",
    "prepared",
    "commit-next",
    "commit-mutation",
    "revoke-next",
    "revoke-mutation",
    "lost-commit",
    "lost-revoke",
    "full-ingress",
    "subscriber",
    "stop-opening",
    "shutdown-opening",
    *[f"{op}-{stage}" for op in ("stop", "shutdown") for stage in rcg01.STAGES],
]
REPORT = rcg01.ROOT / "reports/rust_core_migration_gate_review/rcg02"


def validate(directory, _name):
    pcm = json.loads((directory / "pcm-result.json").read_text())
    actual = (directory / "accepted.f32le").read_bytes()
    assert actual and actual == (directory / "reference.f32le").read_bytes()
    resource = json.loads((directory / "resource-result.json").read_text())
    assert resource["before_fds"] == resource["after_fds"]
    assert resource["before_tasks"] == resource["after_tasks"]
    assert resource["shutdown_ms"] < 15000
    assert pcm["native_acceptance"] and not pcm["overflow"]
    return {**pcm, **resource, "accepted_sha256": rcg01.sha(directory / "accepted.f32le")}


def observed_case(binary, case):
    """Read only our direct Native child's file mappings; no playback control."""
    stop = threading.Event()
    observed = {}

    def watch():
        children = Path(f"/proc/self/task/{os.getpid()}/children")
        while not stop.wait(0.01):
            for pid in children.read_text().split():
                process = Path("/proc") / pid
                try:
                    if (process / "exe").resolve() != binary.resolve():
                        continue
                    maps = (process / "maps").read_text()
                    if "libavcodec" in maps and "libpipewire" in maps:
                        observed.update(pid=int(pid), maps=maps)
                except (OSError, RuntimeError):
                    continue

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()
    try:
        row = rcg01.one_case(binary, case, "a-48000.m4a", "b-44100.m4a")
    finally:
        stop.set()
        monitor.join(timeout=2)
        assert not monitor.is_alive()
        if observed:
            directory = rcg01.OUT / case
            (directory / "actual-process-maps.txt").write_text(observed["maps"])
            files = {}
            for line in observed["maps"].splitlines():
                parts = line.split(maxsplit=5)
                if len(parts) == 6 and parts[5].startswith("/"):
                    path = Path(parts[5])
                    if path.is_file() and str(path) not in files:
                        files[str(path)] = rcg01.sha(path)
            (directory / "actual-loaded-files.json").write_text(
                json.dumps({"pid": observed["pid"], "files": files}, indent=2) + "\n"
            )
    assert observed, "missing actual Native process mapping evidence"
    return row


def isolation():
    """The public application surface cannot mint or inject Native facts."""
    rows = []
    for label, features in (("normal", []), ("all-features", ["--all-features"])):
        log = rcg01.OUT / f"application-library-{label}.txt"
        command = [
            "cargo",
            "build",
            "--manifest-path",
            "native/Cargo.toml",
            "--locked",
            "--offline",
            "-p",
            "liteplayer-runtime",
            *features,
            "--message-format=json",
        ]
        assert rcg01.record_command(command, rcg01.ROOT, rcg01.BUILD_ENV, log) == 0
        artifacts = [
            json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")
        ]
        artifact = next(
            a
            for a in reversed(artifacts)
            if a.get("reason") == "compiler-artifact"
            and a.get("target", {}).get("name") == "liteplayer_runtime"
        )
        library = next(Path(p) for p in artifact["filenames"] if p.endswith(".rlib"))
        for name, symbol in (
            ("qualification-message", "application::SessionHandle::qualification_message"),
            ("native-handle", "application::SessionHost::native_handle"),
        ):
            probe = rcg01.OUT / f"probe-{name}.rs"
            probe.write_text(f"fn main() {{ let _ = liteplayer_runtime::{symbol}; }}\n")
            log = rcg01.OUT / f"denial-{name}-{label}.txt"
            command = [
                "rustc",
                "--edition=2024",
                "--crate-name",
                "rcg02_denial",
                str(probe),
                "--extern",
                f"liteplayer_runtime={library}",
                "-L",
                f"dependency={Path(rcg01.BUILD_ENV['CARGO_TARGET_DIR']) / 'debug/deps'}",
                "--emit=metadata",
                "-o",
                str(rcg01.OUT / f"{name}-{label}.rmeta"),
            ]
            code = rcg01.record_command(command, rcg01.ROOT, rcg01.BUILD_ENV, log)
            assert (
                code != 0
                and "E0599" in log.read_text()
                and symbol.split("::")[-1] in log.read_text()
            )
            rows.append(
                {
                    "build": label,
                    "denied": symbol,
                    "compile_exit": code,
                    "library_sha256": rcg01.sha(library),
                }
            )
    (rcg01.OUT / "application-isolation.json").write_text(json.dumps(rows, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=",".join(CASES))
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    chosen = args.cases.split(",")
    assert len(set(chosen)) == len(chosen) and set(chosen) <= set(CASES)
    # Keep RCG-01's strict output-root authorization unchanged.
    rcg01.OUT = (
        rcg01.OUT
        / "runs"
        / ("rcg02-" + time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6])
    )
    rcg01.OUT.mkdir(parents=True)
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / "latest-run.json").write_text(
        json.dumps({"directory": str(rcg01.OUT)}, indent=2) + "\n"
    )
    rcg01.TEST = TEST
    rcg01.validate_case = validate
    binary = args.binary or rcg01.build()
    digest = rcg01.sha(binary)
    pinned = Path.home() / ".cache/liteplayer-rcg02-qualified" / digest / "runtime-unit-test"
    pinned.parent.mkdir(parents=True, exist_ok=True)
    if pinned.exists():
        assert rcg01.sha(pinned) == digest
    else:
        shutil.copy2(binary, pinned)
    binary = pinned
    rcg01.identity(binary)
    rows = []
    try:
        for case in chosen:
            rows.append(observed_case(binary, case))
            print("completed", case, flush=True)
        if set(chosen) == set(CASES) and not args.binary:
            isolation()
        assert (
            rcg01.source_hashes()
            == json.loads((rcg01.OUT / "build-source-hashes.json").read_text())
            if not args.binary
            else True
        )
        result = {
            "status": "PASS_CASES"
            if set(chosen) == set(CASES) and not args.binary
            else "PARTIAL_DEVELOPMENT_RUN",
            "cases": len(rows),
            "required_cases": CASES,
            "binary_sha256": rcg01.sha(binary),
            "production_certificate": False,
            "rcg01_regression_required": True,
        }
    except Exception as exc:
        result = {"status": "FAIL_CONTRACT", "error": str(exc), "production_certificate": False}
        raise
    finally:
        (rcg01.OUT / "executions.json").write_text(json.dumps(rows, indent=2) + "\n")
        (rcg01.OUT / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        files = {
            str(p.relative_to(rcg01.OUT)): rcg01.sha(p)
            for p in sorted(rcg01.OUT.rglob("*"))
            if p.is_file()
        }
        (rcg01.OUT / "evidence-sha256.json").write_text(json.dumps(files, indent=2) + "\n")
        print(result["status"], rcg01.OUT, flush=True)


if __name__ == "__main__":
    main()
