"""The dispatcher stress test (bot/tests/test_dispatch_stress.py) at a size too slow for CI.

    python -m bot.bench.dispatch_stress --messages 3000 --batches 30 --runs 5

No live model and no network: a fake Discord, a fake model, a temporary copy of the example company.
"""
from __future__ import annotations

import argparse
import sys
import unittest

from bot.tests.test_dispatch_stress import Stress


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--messages", type=int, default=3000)
    parser.add_argument("--batches", type=int, default=30, help="the bot is killed after every batch but the last")
    parser.add_argument("--threads", type=int, default=40)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--seed", type=int, default=1, help="seed of the first run; each next run adds 1")
    args = parser.parse_args()

    class Heavy(Stress):
        def test_heavy(self):
            self.run_stress(seed=self.seed, messages=args.messages, batches=args.batches, threads=args.threads)

    failed = 0
    for seed in range(args.seed, args.seed + args.runs):
        Heavy.seed = seed
        print(f"seed {seed}: {args.messages} messages, {args.batches - 1} kills", flush=True)
        failed += not unittest.TextTestRunner().run(Heavy("test_heavy")).wasSuccessful()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
