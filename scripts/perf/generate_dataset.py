#!/usr/bin/env python3
"""Create a deterministic performance fixture in an empty directory."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from perf.datasets import generate_dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--count', type=int, required=True)
    parser.add_argument('--seed', type=int, default=1701)
    parser.add_argument('--playback-seconds', type=float, default=120)
    args = parser.parse_args()
    result = generate_dataset(args.output, args.count, args.seed, playback_seconds=args.playback_seconds)
    print(f"Generated {result['count']} library files in {args.output}")


if __name__ == '__main__':
    main()
