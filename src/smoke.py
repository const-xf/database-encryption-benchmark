"""Smoke test for a database adapter and the codecs (run from the repository folder).

    set -a; source .env; set +a                  # loads PG_PASSWORD and MONGO_PASSWORD
    python src/smoke.py --db pg    --variant plain      # also enc, enc_idx
    python src/smoke.py --db mongo --variant plain      # also enc, enc_idx

Start only the database you are testing first (docker compose --profile pg|mongo up -d).
Needs a small dataset, e.g.  python src/gen_data.py --n 1000 --out data/users_1k.jsonl
WARNING: drops and recreates the users table / collection in the 'bench' database.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

from codec import EncryptedCodec, PlainCodec, Unsupported
from crypto import load_or_create

failures = 0


def check(label, ok, detail=""):
    global failures
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures += 1


def make_adapter(args):
    if args.db == "pg":
        from db_pg import PgAdapter
        password = os.environ.get("PG_PASSWORD")
        if not password:
            sys.exit("PG_PASSWORD is not set. Run:  set -a; source .env; set +a")
        return PgAdapter(variant=args.variant, host=args.host, port=args.port or 5432,
                         password=password, sslmode=args.sslmode)
    from db_mongo import MongoAdapter
    password = os.environ.get("MONGO_PASSWORD")
    if not password:
        sys.exit("MONGO_PASSWORD is not set. Run:  set -a; source .env; set +a")
    return MongoAdapter(variant=args.variant, host=args.host, port=args.port or 27017,
                        password=password)


def main():
    parser = argparse.ArgumentParser(description="Smoke test for a database adapter.")
    parser.add_argument("--db", choices=["pg", "mongo"], required=True)
    parser.add_argument("--variant", choices=["plain", "enc", "enc_idx"], required=True)
    parser.add_argument("--data", default="data/users_1k.jsonl")
    parser.add_argument("--n", type=int, default=1000, help="records to load from the data file")
    parser.add_argument("--keys-dir", default="keys")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=None, help="default 5432 (pg) or 27017 (mongo)")
    parser.add_argument("--sslmode", default="disable", help="PostgreSQL only")
    args = parser.parse_args()

    records = []
    with open(args.data, encoding="utf-8") as f:
        for line in f:
            records.append(json.loads(line))
            if len(records) == args.n:
                break
    n = len(records)
    print(f"Loaded {n} records from {args.data}; db = {args.db}, variant = {args.variant}")

    if args.variant == "plain":
        codec = PlainCodec()
    else:
        codec = EncryptedCodec(load_or_create(args.keys_dir), with_index=(args.variant == "enc_idx"))

    db = make_adapter(args)
    db.connect()
    try:
        db.create_schema()
        db.bulk_load(codec.to_row(r) for r in records)
        db.create_indexes()
        db.analyze()

        check("row count matches the file", db.count() == n, f"{db.count()} rows")

        rec = records[n // 2]
        raw = db.get_by_id(rec["id"])
        check("get_by_id round trip", codec.from_row(raw) == rec)
        check("get_by_id of a missing id returns None", db.get_by_id(10**9) is None)

        print("      stored email field starts with:", repr(raw["email"])[:60])
        if args.variant != "plain":
            check("stored email is ciphertext, not plaintext",
                  isinstance(raw["email"], bytes) and rec["email"].encode() not in raw["email"])
        
        if args.variant == "enc":
            try:
                codec.email_key(rec["email"])
                check("C3 refuses email search (expected)", False)
            except Unsupported:
                check("C3 refuses email search (expected)", True)
        else:
            found = db.find_by_email(codec.email_key(rec["email"]))
            check("find_by_email finds the record", rec["id"] in [r["id"] for r in found],
                  f"{len(found)} match")
      
        start = rec["created_at"]
        end = (datetime.fromisoformat(start) + timedelta(days=30)).isoformat()
        rows = db.range_by_created_at(start, end)
        check("range query returns rows inside the window",
              len(rows) >= 1 and all(start <= r["created_at"] < end for r in rows),
              f"{len(rows)} rows")

        expected = sum(r["balance"] for r in records) / n
        client_avg = sum(codec.from_row(r)["balance"] for r in db.iter_rows()) / db.count()
        check("client-side average matches", abs(client_avg - expected) < 0.01,
              f"{client_avg:.2f} vs {expected:.2f}")
        if args.variant == "plain":
            check("server-side average matches", abs(db.average_balance() - expected) < 0.01)
        else:
            try:
                db.average_balance()
                check("server-side average refused (expected)", False)
            except Unsupported:
                check("server-side average refused (expected)", True)

        
        new = dict(records[0], id=max(r["id"] for r in records) + 1, email="smoke.test@example.com")
        db.insert(codec.to_row(new))
        check("insert then read back", codec.from_row(db.get_by_id(new["id"])) == new)
        batch = [dict(new, id=new["id"] + i, email=f"smoke{i}@example.com") for i in range(1, 6)]
        db.insert_many([codec.to_row(r) for r in batch])
        check("insert_many adds 5 rows", db.count() == n + 6, f"{db.count()} rows")

        db.update_balance(rec["id"], codec.balance_value(rec["id"], 4242.42))
        check("update_balance then read back",
              codec.from_row(db.get_by_id(rec["id"]))["balance"] == 4242.42)

        print("      storage:", db.storage_report())
    finally:
        db.close()

    print("\nAll checks passed." if failures == 0 else f"\n{failures} check(s) FAILED.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
