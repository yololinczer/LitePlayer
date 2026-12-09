#!/usr/bin/env python3
"""Run the existing eight remote regressions in a new evidence namespace."""
import sys,shutil,uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_remote_session as r
root=Path(__file__).resolve().parents[3];e=root/'reports/rust_core/nui02d21'
r.REPORT=e/'remote-orchestration';r.q.RUNS_ROOT=root/'reports/rust_core_migration_gate_review/rcg01/runs'/('nui02d21-remote-'+uuid.uuid4().hex);r.q.RUNS_ROOT.mkdir(exist_ok=False)
r.main()
run=next(r.q.RUNS_ROOT.glob('*/result.json')).parent
shutil.copytree(run,e/'remote-regression')
