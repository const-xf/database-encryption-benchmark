import datetime as dt
import json
import random
import time
import zlib
from collections import Counter

ID_STRIDE = 10_000_000          # id block per client for inserted rows
BATCH_SIZE = 1000               # W5 batch size
UTC = dt.timezone.utc

FIRST = ["Ada", "Aisha", "Ben", "Chen", "Dewi", "Eli", "Farah", "Gita", "Hana", "Ivan",
         "Jia", "Kofi", "Lena", "Mei", "Nadia", "Omar", "Priya", "Quinn", "Raj", "Siti"]
LAST = ["Tan", "Lee", "Wong", "Kumar", "Ali", "Lim", "Chong", "Singh", "Ng", "Rahman",
        "Mohd", "Lopez", "Smith", "Muller", "Sato", "Kim", "Park", "Ong", "Teo", "Yap"]
CITIES = ["Kuala Lumpur", "Petaling Jaya", "Shah Alam", "Penang", "Johor Bahru", "Ipoh"]
EPOCH_END = dt.datetime(2026, 1, 1, tzinfo=UTC)
THREE_YEARS_S = 3 * 365 * 86400

READ_ONLY = {"W1", "W2", "W3", "W7"}
WRITES = {"W4", "W5", "W6", "W8"}
INSERTS = {"W4", "W5", "W8"}     


def supported(workload, variant):
    """W2 (equality search on email) cannot run server-side in C3 (variant 'enc')."""
    return not (workload == "W2" and variant == "enc")


def make_record(rid, rng):
    first, last = rng.choice(FIRST), rng.choice(LAST)
    created = EPOCH_END - dt.timedelta(seconds=rng.randint(0, THREE_YEARS_S))
    return {
        "id": rid,
        "name": f"{first} {last}",
        "email": f"{(first + last).lower()}{rid}@example.com",
        "phone": f"+601{rng.randint(0, 99999999):08d}",
        "national_id": f"{rng.randint(0, 10**12 - 1):012d}",
        "address": f"{rng.randint(1, 999)} Jalan {last}, {rng.choice(CITIES)}",
        "balance": round(rng.uniform(0, 100000), 2),
        "created_at": created.isoformat(),
    }


def make_codec(variant, keys_dir):
    from codec import PlainCodec, EncryptedCodec
    if variant == "plain":
        return PlainCodec()
    from crypto import load_or_create
    crypto = load_or_create(keys_dir)
    if isinstance(crypto, tuple):
        crypto = crypto[0]
    return EncryptedCodec(crypto, with_index=(variant == "enc_idx"))


def make_adapter(conn):
    if conn["db"] == "pg":
        from db_pg import PgAdapter
        return PgAdapter(variant=conn["variant"], host=conn["host"], port=conn["port"],
                         user="postgres", password=conn["password"],
                         dbname=conn["dbname"], sslmode=conn["sslmode"])
    from db_mongo import MongoAdapter
    return MongoAdapter(variant=conn["variant"], host=conn["host"], port=conn["port"],
                        user="bench", password=conn["password"], dbname=conn["dbname"],
                        tls=conn["tls"], tls_ca_file=conn["tls_ca_file"])


def load_emails(path, n):
    emails = [None] * (n + 1)
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            emails[rec["id"]] = rec["email"]
    return emails


class Ctx:
    def __init__(self, adapter, codec, rng, n, variant, client_id):
        self.adapter, self.codec, self.rng = adapter, codec, rng
        self.n, self.variant, self.client_id = n, variant, client_id
        self.next_id = n + client_id * ID_STRIDE   # take_id() pre-increments
        self.emails = None

    def take_id(self):
        self.next_id += 1
        return self.next_id


def build(name, ctx):
    """Return (prep, op) for a timed workload. prep() draws inputs, op(payload) is timed."""
    a, c, rng, n = ctx.adapter, ctx.codec, ctx.rng, ctx.n

    def read_op(rid):
        c.from_row(a.get_by_id(rid))

    def update_op(p):
        rid, bal = p
        a.update_balance(rid, c.balance_value(rid, bal))

    def insert_op(rec):
        a.insert(c.to_row(rec))

    if name == "W1":
        return (lambda: rng.randint(1, n)), read_op
    if name == "W2":
        def prep():
            return c.email_key(ctx.emails[rng.randint(1, n)])

        def op(key):
            for r in a.find_by_email(key):
                c.from_row(r)
        return prep, op
    if name == "W3":
        span = THREE_YEARS_S - 86400 - 1

        def prep():
            start = EPOCH_END - dt.timedelta(seconds=THREE_YEARS_S) + dt.timedelta(seconds=rng.randint(0, span))
            return start.isoformat(), (start + dt.timedelta(days=1)).isoformat()

        def op(p):
            for r in a.range_by_created_at(p[0], p[1], limit=1000):
                c.from_row(r)
        return prep, op
    if name == "W4":
        return (lambda: make_record(ctx.take_id(), rng)), insert_op
    if name == "W6":
        return (lambda: (rng.randint(1, n), round(rng.uniform(0, 100000), 2))), update_op
    if name == "W8":
        def prep():
            x = rng.random()
            if x < 0.7:
                return "r", rng.randint(1, n)
            if x < 0.9:
                return "u", (rng.randint(1, n), round(rng.uniform(0, 100000), 2))
            return "i", make_record(ctx.take_id(), rng)

        def op(p):
            kind, data = p
            if kind == "r":
                read_op(data)
            elif kind == "u":
                update_op(data)
            else:
                insert_op(data)
        return prep, op
    raise ValueError(f"not a timed workload: {name}")


def run_timed(prep, op, start_at, warmup, measure):
    now = time.time()
    if start_at > now:
        time.sleep(start_at - now)
    warm_end = start_at + warmup
    first_errors = []
    while time.time() < warm_end:
        try:
            op(prep())
        except Exception as e:  
            first_errors.append(repr(e))
            if len(first_errors) > 50:
                raise RuntimeError(f"too many errors during warm-up: {first_errors[:3]}")
    lat, ops, errs, excl = Counter(), 0, 0, 0
    t_epoch0 = time.time()
    t_start = time.perf_counter_ns()
    deadline = t_start + int(measure * 1e9)
    pc = time.perf_counter_ns
    while True:
        p0 = pc()
        payload = prep()
        t0 = pc()
        excl += t0 - p0
        try:
            op(payload)
            t1 = pc()
            lat[(t1 - t0 + 500) // 1000] += 1
            ops += 1
        except Exception as e:  
            t1 = pc()
            errs += 1
            if len(first_errors) < 3:
                first_errors.append(repr(e))
        if t1 >= deadline:
            break
    t_end = pc()
    return {"lat": lat, "ops": ops, "errors": errs, "first_errors": first_errors,
            "elapsed": (t_end - t_start - excl) / 1e9, "t0": t_epoch0, "t1": time.time()}


def run_w5(ctx, batches):
    # First batch is warm-up and gets discarded
    a, c, rng = ctx.adapter, ctx.codec, ctx.rng
    data = [[make_record(ctx.take_id(), rng) for _ in range(BATCH_SIZE)] for _ in range(batches + 1)]
    lat, errs, done, first_errors = Counter(), 0, 0, []
    t_epoch0 = None
    total = 0
    pc = time.perf_counter_ns
    for i, batch in enumerate(data):
        t0 = pc()
        try:
            a.insert_many([c.to_row(r) for r in batch])
        except Exception as e:  
            errs += 1
            first_errors.append(repr(e))
            continue
        t1 = pc()
        if i == 0:
            t_epoch0 = time.time()
            continue
        lat[(t1 - t0 + 500) // 1000] += 1
        total += t1 - t0
        done += 1
    return {"lat": lat, "ops": done * BATCH_SIZE, "errors": errs, "first_errors": first_errors[:3],
            "elapsed": total / 1e9, "t0": t_epoch0 or time.time(), "t1": time.time(),
            "latency_unit": f"per batch of {BATCH_SIZE}"}


def scan_once(ctx):
    if ctx.variant == "plain":
        return ctx.adapter.average_balance()
    total, cnt = 0.0, 0
    for item in ctx.adapter.iter_rows(10000):
        for row in (item if isinstance(item, list) else [item]):
            total += float(ctx.codec.from_row(row)["balance"])
            cnt += 1
    return total / cnt


def run_w7(ctx, scans):
    # Warm-up scan
    scan_once(ctx)
    lat, total, errs, first_errors = Counter(), 0, 0, []
    t_epoch0 = time.time()
    pc = time.perf_counter_ns
    for _ in range(scans):
        t0 = pc()
        try:
            scan_once(ctx)
        except Exception as e:  
            errs += 1
            first_errors.append(repr(e))
            continue
        t1 = pc()
        lat[(t1 - t0 + 500) // 1000] += 1
        total += t1 - t0
    return {"lat": lat, "ops": scans - errs, "errors": errs, "first_errors": first_errors[:3],
            "elapsed": total / 1e9, "t0": t_epoch0, "t1": time.time(),
            "latency_unit": "per full scan"}


def client_main(a):
    """Runs in the main process (1 client) or in a spawned worker (16 clients)."""
    codec = make_codec(a["conn"]["variant"], a["keys_dir"])
    adapter = make_adapter(a["conn"])
    adapter.connect()
    try:
        seed = zlib.crc32(f"{a['workload']}|{a['n']}|{a['client_id']}|{a['rep']}".encode())
        ctx = Ctx(adapter, codec, random.Random(seed), a["n"], a["conn"]["variant"], a["client_id"])
        w = a["workload"]
        if w == "W5":
            return run_w5(ctx, a["w5_batches"])
        if w == "W7":
            return run_w7(ctx, a["w7_scans"])
        if w == "W2":
            ctx.emails = load_emails(a["data_path"], a["n"])
        prep, op = build(w, ctx)
        return run_timed(prep, op, a["start_at"], a["warmup"], a["measure"])
    finally:
        adapter.close()
