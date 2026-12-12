#!/usr/bin/env python3
"""Key-rotation cost for C3 and C4: master key (KEK) rewrap vs re-encrypting all records.

Run from the repo folder with (.venv) active and the volumes
mounted (the datasets live on /mnt/plaindb). It starts and stops the database containers
itself, so no benchmark may be running.

    python src/keyrot_app.py                          # both DBs, C3 and C4, 100k and 1m, 3 reps
    python src/keyrot_app.py --db pg --sizes 100k --reps 1     # quick first try

What is measured (per database, variant, size and repetition):
  kek_rewrap     rotate the master key: unwrap the data key (DEK) and wrap it under a new KEK,
                 write the two small key files, then read 1,000 rows back with the rewrapped key
                 to prove the stored data is still readable. No data row is rewritten.
  dek_reencrypt  change the data key: stream every row out of the database, decrypt it with the
                 old key, encrypt it with a new random DEK and load it into a fresh database
                 (create schema, bulk load, indexes, analyse). In C4 the blind index key is
                 derived from the DEK, so every email_idx value changes and its index is rebuilt.
                 Afterwards a sample is compared with the original and the old key is shown to
                 fail on the new rows.
The real key files in keys/ are only read and not changed. Copies deleted afterwards.
"""
import argparse
import os
import random
import sys
import tempfile
import time
from pathlib import Path

import run_bench as rb
import workloads as wl
from codec import EncryptedCodec
from crypto import FieldCrypto, KEK_FILE, WRAPPED_DEK_FILE, KEY_BYTES
from cryptography.exceptions import InvalidTag

FIELDS = ["db", "variant", "size", "rep", "operation", "seconds", "rows_rewritten",
          "read_s", "transform_s", "write_s", "index_s", "verified_rows", "commit", "timestamp"]
OUT = "results/keyrot_app.csv"
CHUNK = 50_000
SAMPLE = 1000
pc = time.perf_counter


def read_keys(keys_dir):
    kek = Path(keys_dir, KEK_FILE).read_bytes()
    wrapped = Path(keys_dir, WRAPPED_DEK_FILE).read_bytes()
    return kek, wrapped


def sample_ids(n, seed):
    return random.Random(seed).sample(range(1, n + 1), SAMPLE)


def write_key_files(folder, kek, wrapped_dek):
    for name, data in ((KEK_FILE, kek), (WRAPPED_DEK_FILE, wrapped_dek)):
        fd = os.open(os.path.join(folder, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())


def test_kek_rewrap(src, variant, n, kek, wrapped, old_codec):
    crypto = FieldCrypto(kek, wrapped)                    # a copy; the key files are not touched
    new_kek = os.urandom(KEY_BYTES)
    with tempfile.TemporaryDirectory() as tmp:
        t0 = pc()
        crypto.rewrap(new_kek)
        write_key_files(tmp, new_kek, crypto.wrapped_dek)
        secs = pc() - t0
    new_codec = EncryptedCodec(crypto, with_index=(variant == "enc_idx"))
    for rid in sample_ids(n, 1):
        row = src.get_by_id(rid)
        if new_codec.from_row(row) != old_codec.from_row(row):
            raise RuntimeError(f"row {rid} unreadable after rewrap")
    return {"operation": "kek_rewrap", "seconds": f"{secs:.6f}", "rows_rewritten": 0,
            "verified_rows": SAMPLE}


def flatten(batch):
    for item in batch:
        if isinstance(item, list):
            yield from item
        else:
            yield item


def test_dek_reencrypt(src, dst, variant, n, kek, old_codec):
    new_crypto = FieldCrypto(kek)                         # same KEK, fresh random DEK
    with_index = variant == "enc_idx"
    new_codec = EncryptedCodec(new_crypto, with_index=with_index)

    t_read = t_xform = t_write = 0.0
    rows = 0
    total0 = pc()
    dst.create_schema()
    it = src.iter_rows(10_000)
    done = False
    while not done:
        t = pc()
        batch = []
        for item in it:
            batch.append(item)
            if len(batch) >= CHUNK:
                break
        else:
            done = True
        t_read += pc() - t
        batch = list(flatten(batch))
        if not batch:
            break
        t = pc()
        new_rows = [new_codec.to_row(old_codec.from_row(r)) for r in batch]
        t_xform += pc() - t
        t = pc()
        dst.bulk_load(new_rows)
        t_write += pc() - t
        rows += len(new_rows)
    t = pc()
    dst.create_indexes()
    dst.analyze()
    t_index = pc() - t
    total = pc() - total0

    if rows != n or dst.count() != n:
        raise RuntimeError(f"row count mismatch: moved {rows}, target has {dst.count()}, expected {n}")

    # correctness: same plaintext, old key cannot read the new rows, blind index changed
    for rid in sample_ids(n, 2):
        old_row, new_row = src.get_by_id(rid), dst.get_by_id(rid)
        if new_codec.from_row(new_row) != old_codec.from_row(old_row):
            raise RuntimeError(f"row {rid} differs after re-encryption")
        try:
            old_codec.from_row(new_row)
            raise RuntimeError(f"row {rid}: old key still decrypts the new row")
        except InvalidTag:
            pass
        if with_index and new_row["email_idx"] == old_row["email_idx"]:
            raise RuntimeError(f"row {rid}: blind index did not change")

    return {"operation": "dek_reencrypt", "seconds": f"{total:.3f}", "rows_rewritten": rows,
            "read_s": f"{t_read:.3f}", "transform_s": f"{t_xform:.3f}", "write_s": f"{t_write:.3f}",
            "index_s": f"{t_index:.3f}", "verified_rows": SAMPLE}


def drop_target(env, db, dbname):
    if db == "pg":
        import psycopg
        with psycopg.connect(host=rb.HOST, port=rb.PORT["pg"], user="postgres",
                             password=env["PG_PASSWORD"], dbname="postgres", autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
    else:
        import pymongo
        c = pymongo.MongoClient(rb.HOST, rb.PORT["mongo"], username="bench",
                                password=env["MONGO_PASSWORD"], authSource="admin")
        c.drop_database(dbname)
        c.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", choices=["pg", "mongo", "both"], default="both")
    ap.add_argument("--variants", nargs="*", choices=["enc", "enc_idx"], default=["enc", "enc_idx"])
    ap.add_argument("--sizes", nargs="*", choices=["100k", "1m"], default=["100k", "1m"])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    dbs = ["pg", "mongo"] if args.db == "both" else [args.db]

    if not os.path.exists("docker-compose.yml"):
        sys.exit("Run this from the repo folder (docker-compose.yml not found here)")
    if not os.path.ismount(rb.VOLUMES["plain"]):
        sys.exit("/mnt/plaindb is not mounted: run ./mount_volumes.sh first")
    keys_dir = os.path.join(rb.ROOT, "keys")
    kek, wrapped = read_keys(keys_dir)
    env = rb.load_env()

    for db in dbs:
        print(f"[{db}] starting container")
        rb.stop_all(env)
        rb.start_db(env, db, "plain", tls=False)
        rb.wait_ready(env, db)
        try:
            for variant in args.variants:
                old_codec = wl.make_codec(variant, keys_dir)
                for size in args.sizes:
                    n = rb.SIZES[size]
                    src_conn = rb.conn_for(env, db, variant, size, tls=False)
                    if not rb.is_prepared(src_conn, n):
                        sys.exit(f"{db}/{variant}/{size} is not loaded: run prepare first")
                    dst_conn = dict(src_conn, dbname=f"bench_rot_{variant}_{size}")
                    for rep in range(1, args.reps + 1):
                        src = wl.make_adapter(src_conn)
                        src.connect()
                        try:
                            res = [test_kek_rewrap(src, variant, n, kek, wrapped, old_codec)]
                            if db == "pg":
                                rb.ensure_pg_database(env, dst_conn["dbname"])
                            dst = wl.make_adapter(dst_conn)
                            dst.connect()
                            try:
                                res.append(test_dek_reencrypt(src, dst, variant, n, kek, old_codec))
                            finally:
                                dst.close()
                        finally:
                            src.close()
                            drop_target(env, db, dst_conn["dbname"])
                        for r in res:
                            rb.append_csv(args.out, FIELDS, {
                                "db": db, "variant": variant, "size": size, "rep": rep, **r,
                                "commit": rb.git_commit(), "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")})
                        print(f"  {db}/{variant}/{size} rep {rep}: rewrap {float(res[0]['seconds']) * 1000:.2f} ms, "
                              f"re-encrypt {res[1]['seconds']} s (read {res[1]['read_s']}, transform "
                              f"{res[1]['transform_s']}, write {res[1]['write_s']}, index {res[1]['index_s']})")
        finally:
            rb.stop_all(env)
    print(f"done -> {args.out}")


if __name__ == "__main__":
    main()
