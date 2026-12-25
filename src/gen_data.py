#!/usr/bin/env python3
"""Generate a seeded synthetic user dataset (JSON Lines) for encryption experiments.

The same seed and arguments always produce the same file, so every configuration
and both databases load identical data.

Examples (run from the repository folder with the virtual environment active):
    python src/gen_data.py --n 1000 --out data/users_1k.jsonl     # quick test
    python src/gen_data.py --n 100000                              # data/users_100000.jsonl
    python src/gen_data.py --n 1000000                             # data/users_1000000.jsonl
"""
import argparse
import hashlib
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from itertools import accumulate
from pathlib import Path

from faker import Faker

# Fixed reference time so that created_at values remain reproducible across runs.
REFERENCE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)
SPAN_SECONDS = 3 * 365 * 24 * 3600   # created_at spreads over the 3 years before the reference time
POOL_SIZE = 1000                     # shared emails used when --dup-fraction > 0


def slug(text):
    """Lowercase letters and digits only, for building email names."""
    return re.sub(r"[^a-z0-9]", "", text.lower()) or "user"


def generate(n, seed, dup_fraction):
    """Yield n records as dicts. Emails are unique unless dup_fraction > 0."""
    rng = random.Random(seed)
    Faker.seed(seed)
    fake = Faker()

    # Skewed pool of repeated emails (weight 1/rank), used only to study
    # frequency leakage of the blind index in C4.
    pool = [f"popular{i}@example.com" for i in range(POOL_SIZE)]
    cum_weights = list(accumulate(1 / (i + 1) for i in range(POOL_SIZE)))

    for i in range(1, n + 1):
        name = fake.name()
        if dup_fraction > 0 and rng.random() < dup_fraction:
            email = rng.choices(pool, cum_weights=cum_weights, k=1)[0]
        else:
            email = f"{slug(name)}{i}@example.com" 

        created_at = REFERENCE_TIME - timedelta(seconds=rng.randrange(SPAN_SECONDS))

        yield {
            "id": i,
            "name": name,
            "email": email,
            "phone": fake.phone_number(),
            "national_id": "".join(rng.choices("0123456789", k=12)),
            "address": fake.address().replace("\n", ", "),
            "balance": round(rng.uniform(0, 100000), 2),
            "created_at": created_at.isoformat(),
        }


def main():
    parser = argparse.ArgumentParser(description="Generate a synthetic user dataset (JSON Lines).")
    parser.add_argument("--n", type=int, required=True, help="number of records")
    parser.add_argument("--seed", type=int, default=42, help="random seed (default 42)")
    parser.add_argument("--out", type=Path, default=None,
                        help="output file (default data/users_<n>.jsonl)")
    parser.add_argument("--dup-fraction", type=float, default=0.0,
                        help="fraction of records that reuse a shared email (default 0 = all unique)")
    args = parser.parse_args()

    if args.n < 1:
        sys.exit("--n must be at least 1")
    if not 0.0 <= args.dup_fraction <= 1.0:
        sys.exit("--dup-fraction must be between 0 and 1")

    out = args.out or Path("data") / f"users_{args.n}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    sha = hashlib.sha256()
    start = time.time()
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for count, record in enumerate(generate(args.n, args.seed, args.dup_fraction), start=1):
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            f.write(line)
            sha.update(line.encode("utf-8"))
            if count % 100000 == 0:
                print(f"  {count:,} records written ({time.time() - start:.0f}s)", file=sys.stderr)

    print(f"Wrote {args.n:,} records to {out} in {time.time() - start:.1f}s")
    print(f"seed={args.seed} dup_fraction={args.dup_fraction}")
    print(f"sha256={sha.hexdigest()}")


if __name__ == "__main__":
    main()
