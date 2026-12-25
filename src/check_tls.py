#!/usr/bin/env python3
"""Check that C1 TLS works. Run from the repository folder with (.venv) active while the TLS container is up.

  python src/check_tls.py --db pg
  python src/check_tls.py --db mongo
"""
import argparse
import os
import socket
import ssl
import sys

CA = os.path.join(os.getcwd(), "certs", "server.crt")


def load_env(path=".env"):
    env = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("'\"")
    return env


def check_pg(env):
    import psycopg
    os.environ["PGSSLROOTCERT"] = CA
    c = psycopg.connect(host="127.0.0.1", port=5432, user="postgres", password=env["PG_PASSWORD"],
                        dbname="postgres", sslmode="verify-full", connect_timeout=5)
    row = c.execute("SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()
    print("PostgreSQL: ssl in use =", row[0])
    print("PostgreSQL: protocol   =", row[1])
    print("PostgreSQL: cipher     =", row[2])
    c.close()
    print("PostgreSQL: certificate verified (verify-full) OK")


def check_mongo(env):
    import pymongo
    ctx = ssl.create_default_context(cafile=CA)
    with socket.create_connection(("127.0.0.1", 27017), 5) as s:
        with ctx.wrap_socket(s, server_hostname="127.0.0.1") as t:
            print("MongoDB: protocol =", t.version())
            print("MongoDB: cipher   =", t.cipher()[0])
    c = pymongo.MongoClient("127.0.0.1", 27017, username="bench", password=env["MONGO_PASSWORD"],
                            authSource="admin", tls=True, tlsCAFile=CA, serverSelectionTimeoutMS=4000)
    c.admin.command("ping")
    print("MongoDB: pymongo ping over TLS OK (certificate verified)")
    c.close()
    plain = pymongo.MongoClient("127.0.0.1", 27017, username="bench", password=env["MONGO_PASSWORD"],
                                authSource="admin", serverSelectionTimeoutMS=2000)
    try:
        plain.admin.command("ping")
        print("MongoDB: WARNING plain (non-TLS) connection was accepted")
    except Exception:  # noqa: BLE001
        print("MongoDB: plain (non-TLS) connection refused, as expected")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", choices=["pg", "mongo"], required=True)
    a = ap.parse_args()
    if not os.path.exists(CA):
        sys.exit("certs/server.crt not found: run from ~/dbenc-paper")
    env = load_env()
    (check_pg if a.db == "pg" else check_mongo)(env)
