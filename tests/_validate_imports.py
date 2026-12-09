"""Script to validate all top-level module imports without ImportError."""
from __future__ import annotations

import importlib
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MODULES = [
    "audio.engine",
    "audio.equalizer",
    "core.cache",
    "core.database",
    "core.player",
    "integrations.discord_rpc",
    "integrations.global_hotkeys",
    "integrations.lyrics_manager",
    "integrations.playlist_manager",
    "integrations.search_integration",
    "services.streamer",
    "utils.config",
    "utils.cover_loader",
    "utils.logging_setup",
    "utils.paths",
    "cache_manager",
]

failures: list[tuple[str, str]] = []
for name in MODULES:
    try:
        importlib.import_module(name)
        print(f"  OK  {name}")
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        failures.append((name, tb))
        print(f"  FAIL {name}: {exc!r}")

print()
if failures:
    print("=" * 60)
    print(f"IMPORT FAILURES: {len(failures)}")
    print("=" * 60)
    for name, tb in failures:
        print(f"\n--- {name} ---")
        print(tb)
    sys.exit(1)
else:
    print(f"All {len(MODULES)} modules imported successfully.")
    sys.exit(0)
