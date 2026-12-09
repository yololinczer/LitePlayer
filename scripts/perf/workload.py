"""Optional deterministic synthetic background workload; terminated with its group."""
from pathlib import Path
import hashlib
import json
import multiprocessing
import os
import signal
import sys
import time


def burn(size, seed):
    data = bytearray(size)
    for offset in range(0, size, 4096):
        data[offset] = seed % 251
    block = bytes(range(256))*256
    while True:
        block = hashlib.sha256(block).digest()*2048
        # Touch a deterministic rotating page while retaining the allocated set.
        seed = (1664525*seed+1013904223) & 0xffffffff
        data[(seed % max(1, size//4096))*4096] ^= 1


if __name__ == '__main__':
    config = json.loads(Path(sys.argv[1]).read_text())
    children = [multiprocessing.Process(target=burn, args=(config['memory_bytes_per_worker'], config['seed']+i))
                for i in range(config['workers'])]
    for child in children:
        child.start()
    print(json.dumps(dict(status='READY', config=config, pids=[c.pid for c in children])), flush=True)
    try:
        while all(child.is_alive() for child in children):
            time.sleep(1)
    finally:
        for child in children:
            child.terminate()
        for child in children:
            child.join()
