#!/usr/bin/env python3
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from perf.reporting import generate

parser = argparse.ArgumentParser()
parser.add_argument('--results', type=Path, default=Path('perf/results/audit'))
parser.add_argument('--docs', type=Path, default=Path('docs/perf'))
args = parser.parse_args()
print(json.dumps(generate(args.results, args.docs), ensure_ascii=False))
