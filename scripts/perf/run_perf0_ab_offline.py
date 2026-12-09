#!/usr/bin/env python3
"""User-operated offline A/B orchestration; no Codex or service dependency."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from perf.offline_ab import main

if __name__ == '__main__':
    raise SystemExit(main())
