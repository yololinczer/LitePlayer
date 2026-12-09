"""Exec barrier: no worker imports or measured code until runner releases gate."""
import os
import sys

ready, gate = int(sys.argv[1]), int(sys.argv[2])
os.write(ready, b'R')
os.close(ready)
permission = os.read(gate, 1)
os.close(gate)
if permission != b'G':
    raise SystemExit(71)
os.execv(sys.argv[3], sys.argv[3:])
