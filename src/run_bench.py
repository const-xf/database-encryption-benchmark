#!/usr/bin/env python3
"""Experiment runner. Run from the repository folder with (.venv) active.

  python src/run_bench.py prepare [--quick]          load the datasets once (resumable)
  python src/run_bench.py run     [--quick] [...]    run the matrix, one CSV row per run (resumable)

Both volumes must be mounted (./mount_volumes.sh) and the cache-drop helper
installed before `run`. Passwords are read from .env; DATA_DIR is set per run from VOLUMES;
"""
import argparse
import csv
import math
import multiprocessing as mp
import os
import random
import subprocess
import sys
import threading
import time
from collections import Counter

import workloads as wl

try:
    import psutil
except ImportError:
    sys.exit("psutil is missing: pip install psutil")

ROOT = os.getcwd()
SIZES = {"1k": 1000, "100k": 100_000, "1m": 1_000_000}
VOLUMES = {"plain": "/mnt/plaindb", "enc": "/mnt/encdb"}
CONFIGS = {  # same on both databases
    "C0": dict(volume="plain", variant="plain", tls=False),
    "C1": dict(volume="plain", variant="plain", tls=True),
    "C2": dict(volume="enc", variant="plain", tls=False),
    "C3": dict(volume="plain", variant="enc", tls=False),
    "C4": dict(volume="plain", variant="enc_idx", tls=False),
}
SERVICE = {"pg": "postgres", "mongo": "mongo"}
PORT = {"pg": 5432, "mongo": 27017}
HOST = "127.0.0.1"
TLS_FILE = "docker-compose.tls.yml"
DROP_CMD = ["sudo", "-n", "/usr/local/bin/dropcaches"]
RESULT_FIELDS = [
    "db", "config", "workload", "size", "clients", "rep", "ops", "errors", "duration_s",
    "throughput", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms",
    "cpu_db_pct", "mem_db_mb", "cpu_client_pct", "mem_client_mb",
    "unsupported", "latency_unit", "cache_dropped", "settle_s", "commit", "timestamp", "note"]
LOAD_FIELDS = ["db", "volume", "variant", "size", "rows", "bulk_s", "load_s",
               "total_bytes", "table_bytes", "index_bytes", "commit", "timestamp"]


# ----------------------------------------------------------------- helpers
def load_env(path=".env"):
    env = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("'\"")
    return env


def git_commit():
    try:
        c = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "src"], capture_output=True, text=True).stdout.strip()
        return c + ("+dirty" if dirty else "")
    except Exception: 
        return "unknown"


def append_csv(path, fields, row):
    new = not os.path.exists(path)
    if not new:
        with open(path, newline="") as f:
            header = next(csv.reader(f), [])
        if header != fields:
            sys.exit(f"{path} has different columns from this version of the runner; use a new --out file")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


def dbname_for(variant, size):
    return f"bench_{variant}_{size}"


def conn_for(env, db, variant, size, tls):
    return {
        "db": db, "variant": variant, "host": HOST, "port": PORT[db],
        "password": env["PG_PASSWORD"] if db == "pg" else env["MONGO_PASSWORD"],
        "dbname": dbname_for(variant, size),
        "sslmode": "verify-full" if tls else "disable",
        "tls": bool(tls),
        "tls_ca_file": os.path.join(ROOT, "certs", "server.crt") if tls else None,
    }


# ----------------------------------------------------------------- docker
def compose(env, db, volume, tls, *extra):
    cmd = ["docker", "compose", "-f", "docker-compose.yml"]
    if tls:
        cmd += ["-f", TLS_FILE]
    cmd += ["--profile", db] + list(extra)
    e = dict(os.environ)
    e.update({"DATA_DIR": VOLUMES[volume], "PG_PASSWORD": env["PG_PASSWORD"],
              "MONGO_PASSWORD": env["MONGO_PASSWORD"]})
    subprocess.run(cmd, check=True, env=e, capture_output=True, text=True)


def stop_all(env):
    cmd = ["docker", "compose", "-f", "docker-compose.yml", "--profile", "pg", "--profile", "mongo",
           "down", "--timeout", "60"]
    e = dict(os.environ)
    e.update({"DATA_DIR": VOLUMES["plain"], "PG_PASSWORD": env["PG_PASSWORD"],
              "MONGO_PASSWORD": env["MONGO_PASSWORD"]})
    subprocess.run(cmd, check=True, env=e, capture_output=True, text=True)


def start_db(env, db, volume, tls):
    compose(env, db, volume, tls, "up", "-d")


def wait_ready(env, db, tls=False, timeout=240):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            if db == "pg":
                import psycopg
                psycopg.connect(host=HOST, port=PORT["pg"], user="postgres", password=env["PG_PASSWORD"],
                                dbname="postgres", connect_timeout=2).close()
            else:
                import pymongo
                kw = {"tls": True, "tlsCAFile": os.path.join(ROOT, "certs", "server.crt")} if tls else {}
                c = pymongo.MongoClient(HOST, PORT["mongo"], username="bench", password=env["MONGO_PASSWORD"],
                                        authSource="admin", serverSelectionTimeoutMS=2000, **kw)
                c.admin.command("ping")
                c.close()
            return
        except Exception as e:  
            last = e
            time.sleep(1)
    raise RuntimeError(f"{db} not ready after {timeout}s: {last!r}")


def drop_caches():
    subprocess.run(DROP_CMD, check=True, capture_output=True)


def settle_disk(min_wait, quiet_bytes=2 * 1024 * 1024, window=3.0, max_wait=120.0):
    """Flush pending writes, then wait until the disks are quiet before the next run.

    Write-heavy runs (W4-W6, W8, cleanup VACUUM) can leave the disk busy with
    write-back after the containers stop, which slows the fsyncs of the next run.
    Waits at least min_wait seconds, then until fewer than quiet_bytes are written
    in one window, up to max_wait. Returns the seconds waited.
    """
    t0 = time.time()
    os.sync()
    while True:
        before = psutil.disk_io_counters().write_bytes
        time.sleep(window)
        written = psutil.disk_io_counters().write_bytes - before
        waited = time.time() - t0
        if (waited >= min_wait and written < quiet_bytes) or waited >= max_wait:
            return round(waited, 1)


def container_cgroup(env, db, volume, tls):
    cmd = ["docker", "compose", "-f", "docker-compose.yml"] + (["-f", TLS_FILE] if tls else []) + \
          ["--profile", db, "ps", "-q", SERVICE[db]]
    e = dict(os.environ)
    e.update({"DATA_DIR": VOLUMES[volume], "PG_PASSWORD": env["PG_PASSWORD"], "MONGO_PASSWORD": env["MONGO_PASSWORD"]})
    cid = subprocess.run(cmd, capture_output=True, text=True, env=e).stdout.strip()
    for p in (f"/sys/fs/cgroup/system.slice/docker-{cid}.scope", f"/sys/fs/cgroup/docker/{cid}"):
        if cid and os.path.exists(os.path.join(p, "cpu.stat")):
            return p
    return None


def read_cgroup(path):
    if not path:
        return None
    try:
        usage = None
        with open(os.path.join(path, "cpu.stat")) as f:
            for line in f:
                if line.startswith("usage_usec"):
                    usage = int(line.split()[1])
        anon = shmem = 0
        with open(os.path.join(path, "memory.stat")) as f:
            for line in f:
                k, v = line.split()
                if k == "anon":
                    anon = int(v)
                elif k == "shmem":
                    shmem = int(v)
        return usage, anon + shmem          # memory excludes page cache
    except Exception:  
        return None


# ----------------------------------------------------------------- sampler
class Sampler(threading.Thread):
    """1 Hz samples of DB container (cgroup) and client (this process + children)."""

    def __init__(self, cgroup):
        super().__init__(daemon=True)
        self.cgroup, self.stop_evt, self.samples = cgroup, threading.Event(), []
        self.me = psutil.Process()

    def _client(self):
        procs = [self.me] + self.me.children(recursive=True)
        cpu = mem = 0.0
        for p in procs:
            try:
                t = p.cpu_times()
                cpu += t.user + t.system
                mem += p.memory_info().rss
            except psutil.Error:
                pass
        return cpu, mem

    def run(self):
        prev_t = time.time()
        prev_db = read_cgroup(self.cgroup)
        prev_cl, _ = self._client()
        while not self.stop_evt.wait(1.0):
            now = time.time()
            dt_ = now - prev_t
            cur_db = read_cgroup(self.cgroup)
            cl_cpu, cl_mem = self._client()
            row = {"ts": now, "cl_cpu": max(0.0, (cl_cpu - prev_cl) / dt_ * 100), "cl_mem": cl_mem / 2**20,
                   "db_cpu": None, "db_mem": None}
            if cur_db and prev_db:
                row["db_cpu"] = max(0.0, (cur_db[0] - prev_db[0]) / 1e6 / dt_ * 100)
                row["db_mem"] = cur_db[1] / 2**20
            self.samples.append(row)
            prev_t, prev_db, prev_cl = now, cur_db, cl_cpu

    def means(self, t0, t1):
        rows = [r for r in self.samples if t0 <= r["ts"] <= t1]   # blank if the window was shorter than 1 s

        def m(k):
            v = [r[k] for r in rows if r[k] is not None]
            return round(sum(v) / len(v), 2) if v else ""
        return {"cpu_db_pct": m("db_cpu"), "mem_db_mb": m("db_mem"),
                "cpu_client_pct": m("cl_cpu"), "mem_client_mb": m("cl_mem")}


# ----------------------------------------------------------------- stats
def percentiles(counter, ps=(0.5, 0.95, 0.99)):
    total = sum(counter.values())
    if not total:
        return {p: "" for p in ps}, "", ""
    keys = sorted(counter)
    out, cum, i = {}, 0, 0
    targets = [math.ceil(p * total) for p in ps]
    for k in keys:
        cum += counter[k]
        while i < len(ps) and cum >= targets[i]:
            out[ps[i]] = round(k / 1000, 4)
            i += 1
    mean = sum(k * v for k, v in counter.items()) / total / 1000
    return out, round(mean, 4), round(keys[-1] / 1000, 4)


# ----------------------------------------------------------------- admin
def ensure_pg_database(env, name):
    import psycopg
    with psycopg.connect(host=HOST, port=PORT["pg"], user="postgres", password=env["PG_PASSWORD"],
                         dbname="postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone():
            c.execute(f'CREATE DATABASE "{name}"')


def delete_inserted(conn, n):
    """Remove rows added by insert workloads (id > n) and vacuum, so every run starts from the same rows."""
    if conn["db"] == "pg":
        import psycopg
        with psycopg.connect(host=HOST, port=PORT["pg"], user="postgres", password=conn["password"],
                             dbname=conn["dbname"], autocommit=True, sslmode=conn["sslmode"]) as c:
            c.execute("DELETE FROM users WHERE id > %s", (n,))
            c.execute("VACUUM ANALYZE users")
    else:
        import pymongo
        kw = {"tls": True, "tlsCAFile": conn["tls_ca_file"]} if conn["tls"] else {}
        c = pymongo.MongoClient(HOST, PORT["mongo"], username="bench", password=conn["password"],
                                authSource="admin", **kw)
        c[conn["dbname"]]["users"].delete_many({"_id": {"$gt": n}})
        c.close()


def is_prepared(conn, n):
    try:
        ad = wl.make_adapter(conn)
        ad.connect()
        try:
            return ad.count() == n
        finally:
            ad.close()
    except Exception:  
        return False


# ----------------------------------------------------------------- prepare
def chunks(it, size):
    buf = []
    for x in it:
        buf.append(x)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf


def read_jsonl(path):
    import json
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def load_dataset(env, db, volume, variant, size, keys_dir):
    n = SIZES[size]
    conn = conn_for(env, db, variant, size, tls=False)
    if db == "pg":
        ensure_pg_database(env, conn["dbname"])
    codec = wl.make_codec(variant, keys_dir)
    ad = wl.make_adapter(conn)
    ad.connect()
    try:
        t0 = time.time()
        ad.create_schema()
        b0 = time.time()
        for chunk in chunks(read_jsonl(f"data/users_{size}.jsonl"), 50_000):
            ad.bulk_load([codec.to_row(r) for r in chunk])
        bulk_s = time.time() - b0
        ad.create_indexes()
        ad.analyze()
        load_s = time.time() - t0
        if ad.count() != n:
            raise RuntimeError(f"row count {ad.count()} != {n} after load")
        st = ad.storage_report()
    finally:
        ad.close()
    append_csv("results/loads.csv", LOAD_FIELDS, {
        "db": db, "volume": volume, "variant": variant, "size": size, "rows": n,
        "bulk_s": round(bulk_s, 2), "load_s": round(load_s, 2), **st,
        "commit": git_commit(), "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")})
    print(f"  loaded {db}/{volume}/{variant}/{size} in {load_s:.0f}s  storage={st}")


def cmd_prepare(args, env):
    keys_dir = os.path.join(ROOT, "keys")
    sizes = ["1k"] if args.quick else (args.sizes or ["100k", "1m"])
    for db in args.dbs:
        for volume in ("plain", "enc"):
            variants = ["plain", "enc", "enc_idx"] if volume == "plain" else ["plain"]
            print(f"[prepare] {db} on {volume} volume")
            stop_all(env)
            start_db(env, db, volume, tls=False)
            wait_ready(env, db)
            for variant in variants:
                for size in sizes:
                    if is_prepared(conn_for(env, db, variant, size, False), SIZES[size]):
                        print(f"  already prepared: {db}/{volume}/{variant}/{size}")
                        continue
                    load_dataset(env, db, volume, variant, size, keys_dir)
            stop_all(env)
    print("prepare finished")


# ----------------------------------------------------------------- run
def build_plan(args):
    small, large = ("1k", None) if args.quick else ("100k", "1m")
    cells = [(small, w, 1) for w in ("W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8")]
    if large:
        cells += [(large, w, 1) for w in ("W1", "W2", "W4", "W8")]
    cells += [(small, w, 16) for w in ("W1", "W8")]
    if args.sizes:
        cells = [c for c in cells if c[0] in args.sizes]
    if args.workloads:
        cells = [c for c in cells if c[1] in args.workloads]
    runs = [(db, cfg, cell, rep) for db in args.dbs for cfg in args.configs
            for cell in cells for rep in range(1, args.reps + 1)]
    random.Random(args.seed).shuffle(runs)       # randomised and reproducible order
    return runs


def done_keys(path):
    keys = set()
    if os.path.exists(path):
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                keys.add((r["db"], r["config"], r["workload"], r["size"], int(r["clients"]), int(r["rep"])))
    return keys


def execute(args, env, run, cg_cache):
    db, cfg, (size, w, clients), rep = run
    conf, n = CONFIGS[cfg], SIZES[size]
    base = {"db": db, "config": cfg, "workload": w, "size": size, "clients": clients, "rep": rep,
            "commit": git_commit(), "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")}
    if not wl.supported(w, conf["variant"]):
        return {**base, "unsupported": 1, "note": "not supported natively in this configuration"}

    stop_all(env)
    settle_s = settle_disk(args.settle) if args.settle > 0 else 0
    dropped = 0
    if not args.no_dropcache:
        drop_caches()
        dropped = 1
    start_db(env, db, conf["volume"], conf["tls"])
    wait_ready(env, db, conf["tls"])
    conn = conn_for(env, db, conf["variant"], size, conf["tls"])
    cg = container_cgroup(env, db, conf["volume"], conf["tls"])
    if cg is None and not cg_cache.get("warned"):
        print("  WARNING: could not find the container cgroup; DB CPU/memory will be blank")
        cg_cache["warned"] = True

    start_at = time.time() + (10 if clients > 1 else 3)
    common = {"conn": conn, "keys_dir": os.path.join(ROOT, "keys"), "workload": w, "n": n, "rep": rep,
              "start_at": start_at, "warmup": args.warmup, "measure": args.measure,
              "w5_batches": args.w5_batches, "w7_scans": args.w7_scans,
              "data_path": f"data/users_{size}.jsonl"}
    sampler = Sampler(cg)
    sampler.start()
    try:
        if clients == 1:
            results = [wl.client_main({**common, "client_id": 0})]
        else:
            ctx = mp.get_context("spawn")
            with ctx.Pool(clients) as pool:
                results = pool.map(wl.client_main, [{**common, "client_id": i} for i in range(clients)], chunksize=1)
    finally:
        sampler.stop_evt.set()
        sampler.join(timeout=3)
        if w in wl.INSERTS:
            try:
                delete_inserted(conn, n)
            except Exception as e:  # noqa: BLE001
                print(f"  WARNING: cleanup failed ({e!r}); rerun `prepare` before continuing")

    lat = Counter()
    for r in results:
        lat.update(r["lat"])
    ps, mean, mx = percentiles(lat)
    ops = sum(r["ops"] for r in results)
    errors = sum(r["errors"] for r in results)
    thr = sum(r["ops"] / r["elapsed"] for r in results if r["elapsed"] > 0)
    t0, t1 = min(r["t0"] for r in results), max(r["t1"] for r in results)
    note = ""
    if errors:
        note = "; ".join(sorted({e for r in results for e in r["first_errors"]}))[:200]
    return {**base, "ops": ops, "errors": errors, "duration_s": round(max(r["elapsed"] for r in results), 3),
            "throughput": round(thr, 2), "mean_ms": mean, "p50_ms": ps[0.5], "p95_ms": ps[0.95],
            "p99_ms": ps[0.99], "max_ms": mx, **sampler.means(t0, t1), "unsupported": 0,
            "latency_unit": results[0].get("latency_unit", "per operation"),
            "cache_dropped": dropped, "settle_s": settle_s, "note": note}


def cmd_run(args, env):
    os.environ["PGSSLROOTCERT"] = os.path.join(ROOT, "certs", "server.crt")   # used by libpq for verify-full
    if "C1" in args.configs and not os.path.exists(TLS_FILE):
        sys.exit(f"C1 needs {TLS_FILE} (TLS settings not set up yet). Run with --configs C0 C2 C3 C4 for now.")
    for v in VOLUMES.values():
        if not os.path.ismount(v):
            sys.exit(f"{v} is not mounted: run ./mount_volumes.sh first")
    if not args.no_dropcache:
        try:
            drop_caches()
        except Exception: 
            sys.exit("Cannot run `sudo -n /usr/local/bin/dropcaches`: set up the sudoers helper first.")
    out = args.out or ("results/quick.csv" if args.quick else "results/results.csv")
    runs = build_plan(args)
    done = done_keys(out)
    todo = [r for r in runs if (r[0], r[1], r[2][1], r[2][0], r[2][2], r[3]) not in done]
    print(f"{len(runs)} runs planned, {len(runs) - len(todo)} already in {out}, {len(todo)} to do")
    cg_cache, t_start, durations = {}, time.time(), []
    try:
        for i, run in enumerate(todo, 1):
            t0 = time.time()
            row = execute(args, env, run, cg_cache)
            append_csv(out, RESULT_FIELDS, row)
            durations.append(time.time() - t0)
            avg = sum(durations[-20:]) / len(durations[-20:])
            eta_h = avg * (len(todo) - i) / 3600
            print(f"[{i}/{len(todo)}] {run[0]} {run[1]} {run[2][1]} {run[2][0]} x{run[2][2]} rep{run[3]}: "
                  f"{row.get('throughput', 'unsupported')} ops/s p95={row.get('p95_ms', '')} ms "
                  f"err={row.get('errors', '')} (ETA {eta_h:.1f} h)", flush=True)
    finally:
        stop_all(env)
    print(f"finished in {(time.time() - t_start) / 3600:.2f} h -> {out}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "run"):
        p = sub.add_parser(name)
        p.add_argument("--quick", action="store_true", help="1k-record smoke run with short windows")
        p.add_argument("--db", choices=["pg", "mongo", "both"], default="both")
        p.add_argument("--sizes", nargs="*", choices=list(SIZES))
        if name == "run":
            p.add_argument("--configs", nargs="*", choices=list(CONFIGS), default=list(CONFIGS))
            p.add_argument("--workloads", nargs="*", choices=[f"W{i}" for i in range(1, 9)])
            p.add_argument("--reps", type=int, default=None)
            p.add_argument("--warmup", type=float, default=None)
            p.add_argument("--measure", type=float, default=None)
            p.add_argument("--w5-batches", type=int, default=None)
            p.add_argument("--w7-scans", type=int, default=10)
            p.add_argument("--no-dropcache", action="store_true")
            p.add_argument("--settle", type=float, default=None,
                           help="minimum seconds to let the disks go quiet before each run (default 10, quick 0)")
            p.add_argument("--out")
            p.add_argument("--seed", type=int, default=2026)
    args = ap.parse_args()
    args.dbs = ["pg", "mongo"] if args.db == "both" else [args.db]
    if args.cmd == "run":
        q = args.quick
        args.reps = args.reps or (1 if q else 5)
        args.warmup = args.warmup if args.warmup is not None else (1 if q else 15)
        args.measure = args.measure if args.measure is not None else (3 if q else 60)
        args.w5_batches = args.w5_batches or (2 if q else 20)
        args.settle = args.settle if args.settle is not None else (0 if q else 10)
        if q:
            args.w7_scans = 2 if args.w7_scans == 10 else args.w7_scans
            args.no_dropcache = True      # quick runs do not need the sudoers helper
    if not os.path.exists("docker-compose.yml"):
        sys.exit("Run this from the repository folder (docker-compose.yml not found here)")
    env = load_env()
    (cmd_prepare if args.cmd == "prepare" else cmd_run)(args, env)


if __name__ == "__main__":
    main()
