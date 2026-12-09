#!/usr/bin/env python3
"""Optional privileged cache drop. Affects the whole machine; never called implicitly."""
import json
import os
from pathlib import Path
import time


def drop():
    if os.geteuid() != 0:
        raise PermissionError('COLD_OS requires explicit root execution; no automatic sudo')
    before = time.monotonic_ns()
    os.sync()
    Path('/proc/sys/vm/drop_caches').write_text('3\n')
    return dict(cache_mode='COLD_OS', value=3, uid=os.geteuid(),
                before_ns=before, completed_ns=time.monotonic_ns(),
                influence='system-wide clean page/dentry/inode caches; unrelated workloads affected')


if __name__ == '__main__':
    print(json.dumps(drop()))
