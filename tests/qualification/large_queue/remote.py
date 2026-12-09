#!/usr/bin/env python3
"""Unchanged eight remote regressions, new isolated evidence namespace."""
import sys,shutil,uuid,argparse
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_remote_session as r
root=Path(__file__).resolve().parents[3];parser=argparse.ArgumentParser(add_help=False);parser.add_argument('--out',type=Path,default=root/'reports/rust_core/nui02d3q0');args,remaining=parser.parse_known_args();sys.argv=[sys.argv[0],*remaining];e=args.out.resolve();e.mkdir(parents=True,exist_ok=True)
r.REPORT=e/'remote-orchestration';r.q.RUNS_ROOT=root/'reports/rust_core_migration_gate_review/rcg01/runs'/('nui02d3q0-remote-'+uuid.uuid4().hex);r.q.RUNS_ROOT.mkdir(exist_ok=False)
r.main()
run=next(r.q.RUNS_ROOT.glob('*/result.json')).parent
shutil.copytree(run,e/'remote-regression')
