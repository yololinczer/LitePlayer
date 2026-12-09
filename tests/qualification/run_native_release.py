#!/usr/bin/env python3
"""Measure the installed native GUI on private 1k, 10k or 100k catalogs."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

from isolated_pipewire import Server
from run_slint_application import desktop_env, sha
from run_ui0_lifecycle import App, NATIVE_PROFILE_PATH, resources


def copy_catalog(source, target, size):
    source = source.resolve(strict=True)
    for suffix in ("-wal", "-journal"):
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError(f"Catalog must be a checkpointed snapshot: {sidecar}")
    # Archived WAL-mode databases may live in a directory we cannot write to.
    # This input is a static snapshot, so no shared-memory sidecar is needed.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as original:
        with closing(sqlite3.connect(target)) as copy:
            original.backup(copy)
            count = copy.execute("SELECT COUNT(*) FROM nl_items").fetchone()[0]
            assert count == size, (source, count, size)


def await_page(app, predicate):
    return app.until(lambda s: (
        s["visible"] and s["ui_query_versions"]
        and s["ui_query_versions"][0] == s["search_generation"] == s["ui_query_versions"][1]
        and predicate(s)
    ))


def time_action(app, command, predicate):
    generation = app.request()["search_generation"]
    start = time.monotonic_ns()
    app.request(command)
    snapshot = await_page(app, lambda s: s["search_generation"] > generation and predicate(s))
    return snapshot, (time.monotonic_ns() - start) / 1e6


def run_catalog(binary, platform, out, dataset, scan, size, query, scan_timeout):
    out.mkdir(parents=True)
    with Server(out / "server") as server:
        env = desktop_env(server, platform)
        env["XDG_DATA_HOME"] = str(server.runtime / "profile")
        database = Path(env["XDG_DATA_HOME"]) / NATIVE_PROFILE_PATH
        database.parent.mkdir(parents=True)
        if not scan:
            copy_catalog(dataset, database, size)
        app = App(binary, env, out / "app")
        try:
            scan_ms = None
            if scan:
                start = time.monotonic_ns()
                app.request("add-folder " + str(dataset.resolve(strict=True)))
                finished = app.until(
                    lambda s: (s["setup_status"] or "").startswith(("READY:", "SCAN_ERROR:", "PERMISSION_ERROR:")),
                    timeout=scan_timeout,
                )
                scan_ms = (time.monotonic_ns() - start) / 1e6
                assert finished["setup_status"].startswith("READY:"), finished["setup_status"]
                with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:
                    assert db.execute("SELECT COUNT(*) FROM nl_items").fetchone()[0] == size
            first = await_page(app, lambda s: s["model_rows"] == len(s["rows"]) == 100)
            startup_ms = None if scan else (time.monotonic_ns() - app.started_ns) / 1e6
            assert first["view"] == "Tracks" and first["has_next"]
            # Frame readback verifies the renderer separately from page publication.
            start = time.monotonic_ns()
            assert min(app.request("frame")["raster_size"]) > 0
            frame_ipc_ms = (time.monotonic_ns() - start) / 1e6
            second, page_ms = time_action(app, "page next", lambda s: s["page_continued"])
            assert len(second["rows"]) == 100
            assert not {r["id"] for r in first["rows"]} & {r["id"] for r in second["rows"]}
            albums, albums_ms = time_action(app, "browse albums", lambda s: s["view"] == "Albums")
            assert 0 < len(albums["entities"]) <= 100

            _, _ = time_action(app, "browse tracks", lambda s: s["model_rows"] == 100)
            app.request("key Ctrl+K")
            app.until(lambda s: s["search_focused"])
            search, search_ms = time_action(app, "search " + query, lambda s: s["model_rows"] == len(s["rows"]) > 0)
            assert search["heading"].startswith("Search")
            missing, _ = time_action(app, "search zzqnonexistent97429", lambda s: not s["rows"])
            assert missing["library_status"] == "No matching tracks"
            app.request("key Down")
            assert app.request()["selected"] == -1
            app.request("key Escape")
            await_page(app, lambda s: s["model_rows"] == 100 and not s["search_focused"])

            app.request("resize 900x600")
            frame = app.request("frame")
            assert min(frame["raster_size"]) > 0
            action = frame["ui_library"]["action_first"]
            assert min(action[2:]) > 0
            readings = [resources(app, "visible-idle")]
            app.request("hide")
            readings.append(resources(app, "hidden-idle"))
            app.relaunch()
            app.request("release")
            readings.append(resources(app, "released-idle"))
            restored = app.relaunch()
            assert restored["view"] == "Tracks" and restored["process_id"] == first["process_id"]
            return dict(
                tracks=size, scanned=scan, scan_ms=scan_ms,
                startup_to_page_ms=startup_ms, frame_readback_ipc_ms=frame_ipc_ms,
                next_page_ms=page_ms, albums_ms=albums_ms, search_ms=search_ms,
                resources=readings,
            )
        finally:
            app.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--platform", choices=("x11", "wayland"), required=True)
    sizes = (("1k", 1_000), ("10k", 10_000), ("100k", 100_000))
    for label, _ in sizes:
        dataset = parser.add_mutually_exclusive_group()
        dataset.add_argument(f"--catalog-{label}", type=Path, help="Checkpointed native SQLite snapshot")
        dataset.add_argument(f"--music-{label}", type=Path, help="Folder to scan into a new catalog")
    parser.add_argument("--scan-timeout", type=float, default=1800, help="Maximum seconds per scan")
    parser.add_argument("--query", required=True, help="Search term with hits in both catalogs")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    if not os.access(binary, os.X_OK):
        parser.error("--binary must be executable")
    datasets = []
    for label, size in sizes:
        music = getattr(args, f"music_{label}")
        catalog = getattr(args, f"catalog_{label}")
        if music or catalog:
            datasets.append((size, music or catalog, music is not None))
    if not datasets:
        parser.error("provide at least one catalog or music folder")
    out = args.out.resolve()
    out.mkdir(parents=True)
    result = dict(platform=args.platform, binary_sha256=sha(binary), cases=[])
    for size, dataset, scan in datasets:
        result["cases"].append(run_catalog(
            binary, args.platform, out / str(size), dataset, scan, size, args.query, args.scan_timeout,
        ))
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
