#!/usr/bin/env python3
"""RCG-01: build a test binary; use only a Popen-owned private audio daemon.

Python is process orchestration, never part of decode, playback or PCM authority.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

from isolated_pipewire import Server

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/qualification/fixtures/local-prepared"
OUT = ROOT / "reports/rust_core_migration_gate_review/rcg01"
RUNS_ROOT = Path(os.environ.get("LITEPLAYER_QUALIFICATION_ROOT", str(OUT / "runs")))
BUILD_ENV = {
    **os.environ,
    "CARGO_HOME": os.path.expanduser("~/.cache/liteplayer-ae2-validation/cargo-home"),
    "CARGO_TARGET_DIR": "/tmp/liteplayer-rcg01-target",
    "LIBCLANG_PATH": os.path.expanduser("~/.cache/liteplayer-ae33-validation/libclang/clang/native"),
    "BINDGEN_EXTRA_CLANG_ARGS": "-I/usr/lib/gcc/x86_64-redhat-linux/16/include",
}
TEST = "qualification::local_prepared_tests::qualified_local_pipeline"
STAGES = ("inspecting", "admitted", "preparing", "ready", "armed", "commit-request", "native-armed")
SCENARIOS = [f"pair-{a}-{b}" for a in (48000, 44100) for b in (48000, 44100)] + [
    "tiny-48000",
    "tiny-44100",
    "commit-wins",
    "stale-duplicate",
    "supersede",
    "paused-progress",
    *[f"{op}-{stage}" for op in ("revoke", "stop", "shutdown") for stage in STAGES],
    "metadata-change",
    "decode-failure",
    "budget-refusal",
    "negative-cookie",
    "negative-outside",
    "negative-env",
    "negative-pid",
    "negative-expired",
    "negative-permit",
    "stress-100",
]


def source_hashes():
    paths = []
    for base in (
        "native",
        "audio",
        "core",
        "ui",
        "services",
        "integrations",
        "utils",
        "assets",
        "tests/qualification",
    ):
        paths += [
            p
            for p in (ROOT / base).rglob("*")
            if p.is_file()
            and "target" not in p.parts
            and "__pycache__" not in p.parts
            and p.suffix in (".rs", ".c", ".h", ".py", ".toml", ".lock", ".sql", ".profile", ".m4a", ".tsv")
        ]
    return {str(p.relative_to(ROOT)): sha(p) for p in sorted(paths)}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def record_command(args, cwd, env, output, timeout=240):
    started = time.monotonic()
    with output.open("w") as f:
        p = subprocess.run(
            args, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=timeout
        )
    row = dict(
        command=args,
        cwd=str(cwd),
        returncode=p.returncode,
        elapsed_s=time.monotonic() - started,
        log=str(output.relative_to(OUT)),
        build_env={k: env[k] for k in BUILD_ENV if k.startswith(("CARGO_", "LIBCLANG", "BINDGEN"))},
    )
    with (OUT / "commands.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    return p.returncode


def build():
    before = source_hashes()
    (OUT / "build-source-hashes.json").write_text(json.dumps(before, indent=2) + "\n")
    args = [
        "cargo",
        "test",
        "--manifest-path",
        "native/Cargo.toml",
        "--locked",
        "--offline",
        "-p",
        "liteplayer-runtime",
        "--features",
        "diagnostics",
        "--lib",
        "--no-run",
        "--message-format=json",
    ]
    log = OUT / "build.txt"
    if record_command(args, ROOT, BUILD_ENV, log):
        raise RuntimeError("BLOCKED_ENV: build, see build.txt")
    artifacts = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
    binary = next(
        Path(a["executable"])
        for a in artifacts
        if a.get("reason") == "compiler-artifact"
        and a.get("target", {}).get("name") == "liteplayer_runtime"
        and a.get("executable")
    )
    if source_hashes() != before:
        raise RuntimeError("BLOCKED_ENV: source changed during build")
    return binary


def identity(binary):
    data = dict(
        binary=str(binary),
        binary_sha256=sha(binary),
        kernel=subprocess.check_output(["uname", "-r"], text=True).strip(),
        rustc=subprocess.check_output(["rustc", "-Vv"], text=True),
        fixtures={p.name: sha(p) for p in FIXTURES.iterdir() if p.is_file()},
        legacy_profile_sha256=sha(ROOT / "assets/prepared-cre.profile"),
    )
    data["linked_dependencies"] = subprocess.check_output(["ldd", str(binary)], text=True)
    data["libraries"] = {}
    for line in data["linked_dependencies"].splitlines():
        paths = [s for s in line.split() if s.startswith("/")]
        for p in paths:
            if Path(p).is_file():
                data["libraries"][str(Path(p).resolve())] = sha(p)
    (OUT / "runtime-identity.json").write_text(json.dumps(data, indent=2) + "\n")


def validate_case(directory, name):
    if name in ("negative-env", "negative-pid", "negative-expired"):
        assert not (directory / "accepted-owner.f32le").exists(), "unowned run constructed a host"
        return dict(native_host_constructed=False, authority_refused=True)
    pcm = json.loads((directory / "pcm-result.json").read_text())
    actual = (directory / "accepted.f32le").read_bytes()
    reference = (directory / "reference.f32le").read_bytes()
    assert actual and len(actual) % 8 == 0, "no actual Native acceptance"
    assert actual == reference[: len(actual)], "accepted PCM differs from reference"
    if not name.startswith(("stop-", "shutdown-")):
        assert len(actual) == len(reference)
    assert pcm["actual_frames"] == len(actual) // 8 and not pcm["overflow"]
    assert pcm["different_frames"] == pcm["accepted_silence"] == pcm["rejected_buffers"] == 0
    assert not pcm["profile_issued"] and not pcm["resource_model_qualified"]
    resource = json.loads((directory / "resource-result.json").read_text())
    assert resource["before_fds"] == resource["after_fds"]
    assert resource["before_tasks"] == resource["after_tasks"]
    assert resource["shutdown_ms"] < 15000
    assert (directory / "shutdown.finished").exists()
    spans = (directory / "accepted-spans.tsv").read_text().splitlines()[1:]
    assert sum(int(s.split("\t")[2]) for s in spans) == len(actual) // 8
    return dict(
        native_host_constructed=True,
        **pcm,
        **resource,
        accepted_sha256=sha(directory / "accepted.f32le"),
        reference_sha256=sha(directory / "reference.f32le"),
    )


def isolation_and_regressions(binary):
    evidence = []
    probe = OUT / "external-capability.rs"
    probe.write_text(
        "fn main() { let _ = liteplayer_runtime::qualification::QualificationRun::load(); }\n"
    )
    for label, features in (("normal", []), ("all-features", ["--all-features"])):
        args = [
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
        log = OUT / f"library-{label}.txt"
        if record_command(args, ROOT, BUILD_ENV, log):
            raise RuntimeError("BLOCKED_ENV: library build")
        artifacts = [json.loads(l) for l in log.read_text().splitlines() if l.startswith("{")]
        artifact = next(
            a
            for a in reversed(artifacts)
            if a.get("reason") == "compiler-artifact"
            and a.get("target", {}).get("name") == "liteplayer_runtime"
        )
        lib = next(Path(p) for p in artifact["filenames"] if p.endswith(".rlib"))
        args = [
            "rustc",
            "--edition=2024",
            "--crate-name",
            "rcg01_external",
            str(probe),
            "--extern",
            f"liteplayer_runtime={lib}",
            "-L",
            f"dependency={lib.parent}/deps",
            "--emit=metadata",
            "-o",
            str(OUT / f"probe-{label}.rmeta"),
        ]
        # Cargo normally reports a deps/ rlib; support either artifact location.
        args[args.index("-L") + 1] = (
            f"dependency={Path(BUILD_ENV['CARGO_TARGET_DIR']) / 'debug/deps'}"
        )
        deny = OUT / f"external-denial-{label}.txt"
        code = record_command(args, ROOT, BUILD_ENV, deny)
        text = deny.read_text()
        if code == 0 or "qualification" not in text or "E0433" not in text:
            raise RuntimeError(f"FAIL_ISOLATION: external capability {label}")
        symbols = subprocess.check_output(
            ["nm", "-C", "--defined-only", str(lib)], text=True, stderr=subprocess.DEVNULL
        )
        unexpected = [
            line
            for line in symbols.splitlines()
            if "qualification::" in line or "ExperimentPermit" in line
        ]
        if unexpected:
            raise RuntimeError(f"FAIL_ISOLATION: qualification symbols in {label} library")
        (OUT / f"symbols-{label}.txt").write_text(symbols)
        evidence.append(
            dict(
                build=label,
                rlib=str(lib),
                sha256=sha(lib),
                external_compile_exit=code,
                qualification_symbols=unexpected,
            )
        )
    args = [
        "cargo",
        "check",
        "--manifest-path",
        "native/Cargo.toml",
        "--locked",
        "--offline",
        "-p",
        "liteplayer-python",
        "--all-features",
    ]
    if record_command(args, ROOT, BUILD_ENV, OUT / "pyo3-all-features-check.txt"):
        raise RuntimeError("BLOCKED_ENV: PyO3 dependency build")
    # The module declaration and every authority injection seam are cfg(test),
    # unlike the observation-only diagnostics trace API.
    assert (
        '#[cfg(all(test, feature = "diagnostics"))]\nmod qualification;'
        in (ROOT / "native/liteplayer-runtime/src/lib.rs").read_text()
    )
    (OUT / "isolation.json").write_text(
        json.dumps(
            dict(
                status="PASS_ISOLATION_CHECKS",
                builds=evidence,
                pyo3="all-features cargo check passed; dependency runtime has no cfg(test)",
                existing_ffi_and_profile_changes=False,
            ),
            indent=2,
        )
        + "\n"
    )
    commands = [
        (
            "rust-portable",
            [
                "cargo",
                "test",
                "--manifest-path",
                "native/Cargo.toml",
                "--locked",
                "--offline",
                "-p",
                "liteplayer-core",
                "-p",
                "liteplayer-audio",
                "-p",
                "liteplayer-engine",
            ],
        ),
        (
            "rust-runtime",
            [
                "cargo",
                "test",
                "--manifest-path",
                "native/Cargo.toml",
                "--locked",
                "--offline",
                "-p",
                "liteplayer-runtime",
                "--lib",
                "--features",
                "diagnostics",
            ],
        ),
        (
            "rust-pipewire",
            [
                "cargo",
                "test",
                "--manifest-path",
                "native/Cargo.toml",
                "--locked",
                "--offline",
                "-p",
                "liteplayer-pipewire",
                "--lib",
                "--features",
                "diagnostics",
            ],
        ),
        (
            "rust-decode",
            [
                "cargo",
                "test",
                "--manifest-path",
                "native/Cargo.toml",
                "--locked",
                "--offline",
                "-p",
                "liteplayer-ffmpeg",
                "--features",
                "diagnostics",
                "--test",
                "automatic_timeline",
                "--test",
                "conversion",
                "--test",
                "bounded_preroll",
                "--test",
                "byte_source",
            ],
        ),
    ]
    py = ROOT / ".venv/bin/python"
    pyenv = {**BUILD_ENV, "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1"}
    commands += [
        (
            "python-contracts",
            [
                str(py),
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "tests/test_gapless_authority.py",
                "tests/test_gapless_policy.py",
                "tests/test_prepared_playback.py",
                "tests/test_terminal_retirement.py",
                "-k",
                "not full_product and not existing_product_close",
            ],
        ),
        (
            "python-bridge",
            [
                str(py),
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "tests/test_native_bridge.py",
            ],
        ),
    ]
    for name, args in commands:
        env = pyenv if name.startswith("python") else BUILD_ENV
        if record_command(args, ROOT, env, OUT / f"{name}.txt", timeout=240):
            raise RuntimeError(f"FAIL_MECHANISM: regression {name}")
    if record_command([str(binary), "--list"], ROOT, BUILD_ENV, OUT / "runtime-full-test-list.txt"):
        raise RuntimeError("BLOCKED_ENV: test inventory")


def one_case(binary, name, a, b):
    directory = OUT / name
    directory.mkdir(exist_ok=True)
    with Server(directory / "server") as server:
        fixtures = server.runtime / "fixtures"
        fixtures.mkdir(mode=0o700)
        for p in FIXTURES.glob("*.m4a"):
            shutil.copy2(p, fixtures / p.name)
        owned = server.identity()
        if name == "negative-cookie":
            owned["cookie"] += 1
        if name == "negative-pid":
            owned["start_ticks"] += 1
        manifest = server.runtime / "run.tsv"
        manifest.write_text(
            "".join(
                f"{k}\t{v}\n"
                for k, v in dict(
                    runtime=server.runtime, fixtures=fixtures, out=directory, **owned
                ).items()
            )
        )
        (directory / "run-identity.json").write_text(json.dumps(owned, indent=2) + "\n")
        env = {
            **server.env,
            "RCG01_RUN_MANIFEST": str(manifest),
            "RCG01_A": a,
            "RCG01_B": b,
            "RCG01_CASE": name,
        }
        if name == "negative-env":
            env["XDG_RUNTIME_DIR"] = "/tmp/rcg01-missing-private-fixture"
        args = [str(binary), "--exact", TEST, "--ignored", "--nocapture", "--test-threads=1"]
        start = time.monotonic()
        watchdog = None
        with (directory / "native.txt").open("w") as log:
            child = subprocess.Popen(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                while child.poll() is None:
                    marker = directory / "shutdown.started"
                    if (
                        marker.exists()
                        and not (directory / "shutdown.finished").exists()
                        and time.time() - marker.stat().st_mtime > 15
                    ):
                        child.kill()
                        watchdog = "shutdown watchdog"
                        break
                    if time.monotonic() - start > 150:
                        child.kill()
                        watchdog = "case watchdog"
                        break
                    time.sleep(0.02)
                result = child.wait()
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)
        row = dict(
            case=name,
            command=args,
            returncode=result,
            elapsed_s=time.monotonic() - start,
            binary_sha256=sha(binary),
            fixture_identity=owned,
            child_env={
                k: v for k, v in env.items() if k.startswith(("RCG01_", "PIPEWIRE_", "XDG_"))
            },
        )
        (directory / "execution.json").write_text(json.dumps(row, indent=2) + "\n")
        if result:
            status = (
                "BLOCKED_ENV"
                if "BLOCKED_ENV" in (directory / "native.txt").read_text()
                else "FAIL_MECHANISM"
            )
            row["status"] = status
            row["watchdog"] = watchdog
            (directory / "execution.json").write_text(json.dumps(row, indent=2) + "\n")
            raise RuntimeError(f"{status}: {name}, see native.txt; {watchdog}")
        row["validation"] = validate_case(directory, name)
        row["status"] = "PASS_CASE"
        (directory / "execution.json").write_text(json.dumps(row, indent=2) + "\n")
        return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=",".join(SCENARIOS))
    parser.add_argument(
        "--skip-isolation",
        action="store_true",
        help="development subsets only; cannot issue gate PASS",
    )
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    global OUT
    OUT = OUT / "runs" / (time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6])
    OUT.mkdir(exist_ok=True, parents=True)
    (OUT.parents[1] / "latest-run.json").write_text(
        json.dumps({"directory": str(OUT)}, indent=2) + "\n"
    )
    binary = args.binary or build()
    identity(binary)
    selected = args.cases.split(",")
    assert len(set(selected)) == len(selected) and set(selected) <= set(SCENARIOS), (
        "unknown/duplicate case"
    )
    rows = []
    for case in selected:
        if case.startswith("pair-"):
            _, a, b = case.split("-")
            a = f"a-{a}.m4a"
            b = f"b-{b}.m4a"
        elif case.startswith("tiny-"):
            a = "a-48000.m4a"
            b = f"{case}.m4a"
        else:
            a = "a-48000.m4a"
            b = "b-48000.m4a"
        rows.append(one_case(binary, case, a, b))
        print("completed", case, flush=True)
    (OUT / "executions.json").write_text(json.dumps(rows, indent=2) + "\n")
    complete = set(selected) == set(SCENARIOS) and not args.skip_isolation and args.binary is None
    if complete:
        isolation_and_regressions(binary)
        built = json.loads((OUT / "build-source-hashes.json").read_text())
        if source_hashes() != built:
            raise RuntimeError("BLOCKED_ENV: source changed after qualification build")
    status = "PASS_SOFTWARE_LOCAL_EXPERIMENT" if complete else "PARTIAL_DEVELOPMENT_RUN"
    files = {str(p.relative_to(OUT)): sha(p) for p in sorted(OUT.rglob("*")) if p.is_file()}
    (OUT / "evidence-sha256.json").write_text(json.dumps(files, indent=2) + "\n")
    result = dict(
        status=status,
        gate_complete=complete,
        cases=len(rows),
        required_cases=SCENARIOS,
        binary_sha256=sha(binary),
        production_certificate=False,
        legacy_prepared="NOT QUALIFIED",
        next_gate="RCG-02 single Rust queue/product authority; not implemented",
    )
    (OUT / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(status, str(OUT), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        message = str(error)
        status = next(
            (s for s in ("FAIL_ISOLATION", "BLOCKED_ENV", "FAIL_MECHANISM") if s in message),
            "FAIL_MECHANISM",
        )
        if OUT.is_dir():
            (OUT / "result.json").write_text(
                json.dumps(
                    dict(status=status, error=message, production_certificate=False), indent=2
                )
                + "\n"
            )
        raise
