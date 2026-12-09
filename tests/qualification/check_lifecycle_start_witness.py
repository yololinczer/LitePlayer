#!/usr/bin/env python3
"""Replay the former runner predicate against a real captured failure witness."""
import argparse
import json
from pathlib import Path
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('trace', type=Path, nargs='?',
                    default=Path(__file__).parent / 'ui1b-lifecycle/ui0-x11.events.jsonl')
p = parser.parse_args().trace
rows=[json.loads(l) for l in p.read_text().splitlines()]
first=next(x['result'] for x in rows if x['result']['transport']=='Playing')
assert first['occurrence'] is None, 'witness must reach the old predicate before acceptance is projected'
assert first['authority']['occurrence'] is not None
hide=next(i for i,x in enumerate(rows) if x['command']=='hide' and x['result']['authority'] and x['result']['authority']['transport']=='Playing')
restored=next(x['result'] for x in rows[hide+1:] if x['result']['visible'])
assert restored['occurrence'] != first['occurrence'], 'old runner would fail occurrence comparison'
assert restored['authority']['occurrence']==first['authority']['occurrence'], 'authority did not change'
assert restored['authority']['generation']==first['authority']['generation']
print('PASS: real trace reproduces old predicate failure while authoritative occurrence/generation remain unchanged')
