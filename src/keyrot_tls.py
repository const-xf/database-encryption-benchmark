#!/usr/bin/env python3
"""C1 (TLS in transit): cost of rotating the server certificate, by restart and without restart.

Run from the repo folder with (.venv) active and /mnt/plaindb
mounted. It starts and stops the database containers itself, so no benchmark may be running.

    python src/keyrot_tls.py --db pg --reps 1      # quick first try (about 2 minutes)
    python src/keyrot_tls.py                       # both databases, 5 repetitions

Per database and repetition it records (results/keyrot_tls.csv):
  start_plain     container start to ready, TLS off
  start_tls       container start to ready, TLS on
  rotate_reload   new certificate deployed and picked up WITHOUT a restart
                  (PostgreSQL: pg_reload_conf(); MongoDB: the rotateCertificates command)
  rotate_restart  new certificate deployed and picked up by restarting the container
For both rotations `seconds` runs from the start of deploying the new files until a new
connection that trusts only the new certificate succeeds. gen_s (creating the certificate) is
reported separately. old_conn_survived says whether a connection opened before the rotation
still worked afterwards; old_cert_rejected says a client trusting only the old certificate now
fails. The new certificates copy the old one's subject, SAN (localhost, 127.0.0.1) and key type.

Your real certs/ folder is backed up first and restored at the end (also after an error).
"""
import argparse
import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import run_bench as rb

FIELDS = ["db", "rep", "operation", "seconds", "gen_s", "deploy_s", "install_s", "signal_s",
          "old_conn_survived", "old_cert_rejected", "commit", "timestamp"]
OUT = "results/keyrot_tls.csv"
CERT_MODES = {"server.crt": 0o664, "server.key": 0o600, "server.pem": 0o600}
SERVICE = {"pg": "postgres", "mongo": "mongo"}
pc = time.perf_counter


def dc(env, db, *args):
    """docker compose with the TLS override; same environment as run_bench."""
    cmd = ["docker", "compose", "-f", "docker-compose.yml", "-f", rb.TLS_FILE, "--profile", db, *args]
    e = dict(os.environ)
    e.update({"DATA_DIR": rb.VOLUMES["plain"], "PG_PASSWORD": env["PG_PASSWORD"],
              "MONGO_PASSWORD": env["MONGO_PASSWORD"]})
    return subprocess.run(cmd, check=True, env=e, capture_output=True, text=True)


def newkey_args(cert_path):
    text = subprocess.run(["openssl", "x509", "-in", cert_path, "-noout", "-text"],
                          check=True, capture_output=True, text=True).stdout
    if "id-ecPublicKey" in text:
        return ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
    m = re.search(r"Public-Key: \((\d+) bit\)", text)
    return [f"rsa:{m.group(1) if m else 3072}"]


def make_cert(dest, key_args):
    """Create server.crt, server.key and server.pem (cert + key) in dest; returns seconds."""
    t0 = pc()
    subprocess.run(["openssl", "req", "-x509", "-newkey", *key_args, "-nodes",
                    "-keyout", f"{dest}/server.key", "-out", f"{dest}/server.crt", "-days", "365",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)
    Path(dest, "server.pem").write_bytes(Path(dest, "server.crt").read_bytes()
                                         + Path(dest, "server.key").read_bytes())
    for name, mode in CERT_MODES.items():
        os.chmod(Path(dest, name), mode)
    return pc() - t0


def deploy(src_dir):
    """Copy the three files into certs/ (what an operator would do on the host)."""
    t0 = pc()
    for name, mode in CERT_MODES.items():
        shutil.copyfile(Path(src_dir, name), Path("certs", name))
        os.chmod(Path("certs", name), mode)
    return pc() - t0


def install_in_container(env, db):
    """Copy the new files to the paths the server reads (the compose file does this at start-up)."""
    if db == "pg":
        script = ("install -o postgres -g postgres -m 600 /certs/server.key /tmp/server.key && "
                  "install -o postgres -g postgres -m 644 /certs/server.crt /tmp/server.crt")
    else:
        script = ("install -o mongodb -g mongodb -m 600 /certs/server.pem /tmp/server.pem && "
                  "install -o mongodb -g mongodb -m 644 /certs/server.crt /tmp/ca.crt")
    t0 = pc()
    dc(env, db, "exec", "-T", SERVICE[db], "bash", "-c", script)
    return pc() - t0


def connect_verified(env, db, trusted_crt, timeout=2):
    """Connect over TLS trusting only trusted_crt; fails unless the server presents that certificate."""
    if db == "pg":
        import psycopg
        return psycopg.connect(host=rb.HOST, port=rb.PORT["pg"], user="postgres",
                               password=env["PG_PASSWORD"], dbname="postgres", sslmode="verify-full",
                               sslrootcert=str(trusted_crt), connect_timeout=timeout, autocommit=True)
    import pymongo
    c = pymongo.MongoClient(rb.HOST, rb.PORT["mongo"], username="bench", password=env["MONGO_PASSWORD"],
                            authSource="admin", tls=True, tlsCAFile=str(trusted_crt),
                            serverSelectionTimeoutMS=int(timeout * 1000), directConnection=True, maxPoolSize=1)
    try:
        c.admin.command("ping")
    except Exception:
        c.close()
        raise
    return c


def close(conn):
    try:
        conn.close()
    except Exception:
        pass


def alive(db, conn):
    try:
        if db == "pg":
            conn.execute("SELECT 1")
        else:
            conn.admin.command("ping")
        return 1
    except Exception:
        return 0


def rejected(env, db, crt):
    try:
        close(connect_verified(env, db, crt, timeout=1))
        return 0
    except Exception:
        return 1


def wait_visible(env, db, new_crt, limit=60):
    t0 = pc()
    while pc() - t0 < limit:
        try:
            close(connect_verified(env, db, new_crt, timeout=1))
            return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"{db}: the new certificate was not served within {limit} s")


def record(args, db, rep, operation, seconds, **extra):
    row = {"db": db, "rep": rep, "operation": operation, "seconds": f"{seconds:.3f}",
           "commit": rb.git_commit(), "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")}
    row.update({k: (f"{v:.3f}" if isinstance(v, float) else v) for k, v in extra.items()})
    rb.append_csv(args.out, FIELDS, row)


def one_rep(args, env, db, rep, orig_dir, key_args):
    rb.stop_all(env)
    deploy(orig_dir)

    t0 = pc()
    rb.start_db(env, db, "plain", False)
    rb.wait_ready(env, db, False)
    plain_s = pc() - t0
    record(args, db, rep, "start_plain", plain_s)
    rb.stop_all(env)

    t0 = pc()
    rb.start_db(env, db, "plain", True)
    rb.wait_ready(env, db, True)
    tls_s = pc() - t0
    record(args, db, rep, "start_tls", tls_s)

    tmps = []
    try:
        # ---- rotation without a restart -------------------------------------------------
        prev_crt = Path(orig_dir, "server.crt")
        old = connect_verified(env, db, prev_crt)
        new_dir = tempfile.mkdtemp(prefix="cert_new_")
        tmps.append(new_dir)
        gen_s = make_cert(new_dir, key_args)
        t0 = pc()
        deploy_s = deploy(new_dir)
        install_s = install_in_container(env, db)
        t1 = pc()
        if db == "pg":
            old.execute("SELECT pg_reload_conf()")
        else:
            old.admin.command("rotateCertificates")
        signal_s = pc() - t1
        wait_visible(env, db, Path(new_dir, "server.crt"))
        total = pc() - t0
        survived = alive(db, old)
        rej = rejected(env, db, prev_crt)
        close(old)
        record(args, db, rep, "rotate_reload", total, gen_s=gen_s, deploy_s=deploy_s, install_s=install_s,
               signal_s=signal_s, old_conn_survived=survived, old_cert_rejected=rej)

        # ---- rotation by restarting the container --------------------------------------
        prev_crt = Path(new_dir, "server.crt")
        old = connect_verified(env, db, prev_crt)
        new_dir2 = tempfile.mkdtemp(prefix="cert_new_")
        tmps.append(new_dir2)
        gen_s = make_cert(new_dir2, key_args)
        t0 = pc()
        deploy_s = deploy(new_dir2)
        t1 = pc()
        dc(env, db, "restart", SERVICE[db])
        signal_s = pc() - t1
        wait_visible(env, db, Path(new_dir2, "server.crt"))
        total = pc() - t0
        survived = alive(db, old)
        rej = rejected(env, db, prev_crt)
        close(old)
        record(args, db, rep, "rotate_restart", total, gen_s=gen_s, deploy_s=deploy_s,
               signal_s=signal_s, old_conn_survived=survived, old_cert_rejected=rej)
    finally:
        for t in tmps:
            shutil.rmtree(t, ignore_errors=True)
    print(f"  {db} rep {rep}: start {plain_s:.1f} s plain / {tls_s:.1f} s TLS; "
          f"reload rotation done, restart rotation done")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", choices=["pg", "mongo", "both"], default="both")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    dbs = ["pg", "mongo"] if args.db == "both" else [args.db]

    if not os.path.exists("docker-compose.yml") or not os.path.exists(rb.TLS_FILE):
        sys.exit("Run this from the repo folder (docker-compose.yml and docker-compose.tls.yml needed)")
    if not os.path.ismount(rb.VOLUMES["plain"]):
        sys.exit("/mnt/plaindb is not mounted: run ./mount_volumes.sh first")
    if shutil.which("openssl") is None:
        sys.exit("openssl not found")
    for name in CERT_MODES:
        if not Path("certs", name).exists():
            sys.exit(f"certs/{name} is missing")

    env = rb.load_env()
    key_args = newkey_args("certs/server.crt")
    orig_dir = tempfile.mkdtemp(prefix="certs_orig_")
    for name in CERT_MODES:
        shutil.copy2(Path("certs", name), Path(orig_dir, name))
    print(f"Backup of certs/ in {orig_dir} (restored automatically at the end)")

    try:
        for db in dbs:
            print(f"[{db}] key type for new certificates: {' '.join(key_args)}")
            for rep in range(1, args.reps + 1):
                one_rep(args, env, db, rep, orig_dir, key_args)
    finally:
        try:
            rb.stop_all(env)
        finally:
            deploy(orig_dir)
            same = all(filecmp.cmp(Path("certs", n), Path(orig_dir, n), shallow=False) for n in CERT_MODES)
            if same:
                shutil.rmtree(orig_dir, ignore_errors=True)
                print("certs/ restored to the original files")
            else:
                print(f"WARNING: certs/ differs from the backup in {orig_dir}; restore it by hand")
    print(f"done -> {args.out}")


if __name__ == "__main__":
    main()
