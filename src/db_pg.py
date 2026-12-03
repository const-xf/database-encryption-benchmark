"""PostgreSQL adapter.

Offers simple operations (load, read by id, search by email, range query, insert,
update, scan, sizes) so the workloads never contain SQL. The MongoDB adapter will
offer the same operations, so one workload definition runs on both databases.

The adapter stores and returns rows exactly as given. Encryption lives in codec.py.

Variants (schema):
    plain    C0, C1, C2   TEXT / NUMERIC columns, index on email
    enc      C3           BYTEA columns for sensitive fields, no email index
    enc_idx  C4           as enc, plus an indexed email_idx column (blind index)

Typical load order: create_schema -> bulk_load -> create_indexes -> analyze.
Use one adapter (one connection) per client thread.
"""
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from codec import Unsupported

SENSITIVE = ("name", "email", "phone", "national_id", "address", "balance")


def _columns(variant):
    """(name, type) pairs of the users table for a variant, in storage order."""
    if variant == "plain":
        types = {"name": "TEXT", "email": "TEXT", "phone": "TEXT",
                 "national_id": "TEXT", "address": "TEXT", "balance": "NUMERIC(12,2)"}
    else:
        types = {field: "BYTEA" for field in SENSITIVE}
    cols = [("id", "BIGINT PRIMARY KEY")]
    cols += [(field, types[field]) for field in SENSITIVE]
    cols.append(("created_at", "TIMESTAMPTZ NOT NULL"))
    if variant == "enc_idx":
        cols.append(("email_idx", "BYTEA"))
    return cols


class PgAdapter:
    def __init__(self, variant="plain", host="localhost", port=5432, user="postgres",
                 password=None, dbname="bench", sslmode="disable"):
        if variant not in ("plain", "enc", "enc_idx"):
            raise ValueError("variant must be plain, enc or enc_idx")
        self.variant = variant
        self._conn_args = dict(host=host, port=port, user=user, password=password,
                               dbname=dbname, sslmode=sslmode)
        self.columns = [name for name, _ in _columns(variant)]
        self._select = ", ".join(self.columns)
        self._insert_sql = "INSERT INTO users ({}) VALUES ({})".format(
            ", ".join(self.columns), ", ".join(["%s"] * len(self.columns)))
        self.conn = None

    # ---- connection ------------------------------------------------------
    def connect(self):
        # autocommit: every single insert/update commits on its own, as an application would
        self.conn = psycopg.connect(**self._conn_args, autocommit=True, row_factory=dict_row)
        self.conn.execute("SET TIME ZONE 'UTC'")

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    # ---- schema and loading ----------------------------------------------
    def create_schema(self):
        """Drop and recreate the users table (no secondary indexes yet)."""
        ddl = ", ".join(f"{name} {typ}" for name, typ in _columns(self.variant))
        self.conn.execute("DROP TABLE IF EXISTS users")
        self.conn.execute(f"CREATE TABLE users ({ddl})")

    def create_indexes(self):
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_users_created ON users (created_at)")
        if self.variant == "plain":
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users (email)")
        elif self.variant == "enc_idx":
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_users_email_idx ON users (email_idx)")

    def bulk_load(self, rows):
        """Fast initial load with COPY. rows is an iterable of dicts."""
        cols = ", ".join(self.columns)
        with self.conn.transaction():
            with self.conn.cursor() as cur:
                with cur.copy(f"COPY users ({cols}) FROM STDIN") as copy:
                    for row in rows:
                        copy.write_row([row[c] for c in self.columns])

    def analyze(self):
        """Refresh planner statistics so every run starts from the same state."""
        self.conn.execute("VACUUM ANALYZE users")

    # ---- operations used by the workloads --------------------------------
    def get_by_id(self, record_id):                              # W1
        cur = self.conn.execute(f"SELECT {self._select} FROM users WHERE id = %s", (record_id,))
        return self._clean(cur.fetchone())

    def find_by_email(self, key):                                # W2
        if self.variant == "enc":
            raise Unsupported("equality search on email is not possible in C3")
        column = "email" if self.variant == "plain" else "email_idx"
        cur = self.conn.execute(f"SELECT {self._select} FROM users WHERE {column} = %s", (key,))
        return [self._clean(r) for r in cur.fetchall()]

    def range_by_created_at(self, start, end, limit=1000):      # W3
        """Rows with start <= created_at < end (ISO strings), oldest first."""
        cur = self.conn.execute(
            f"SELECT {self._select} FROM users "
            "WHERE created_at >= %s::timestamptz AND created_at < %s::timestamptz "
            "ORDER BY created_at LIMIT %s", (start, end, limit))
        return [self._clean(r) for r in cur.fetchall()]

    def insert(self, row):                                       # W4
        self.conn.execute(self._insert_sql, [row[c] for c in self.columns])

    def insert_many(self, rows):                                 # W5 (batches)
        with self.conn.transaction():
            with self.conn.cursor() as cur:
                cur.executemany(self._insert_sql, [[row[c] for c in self.columns] for row in rows])

    def update_balance(self, record_id, value):                  # W6
        """value must already be in column form (see codec.balance_value)."""
        self.conn.execute("UPDATE users SET balance = %s WHERE id = %s", (value, record_id))

    def average_balance(self):                                   # W7 (plain only)
        if self.variant != "plain":
            raise Unsupported("the server cannot average encrypted balances")
        return float(self.conn.execute("SELECT avg(balance) AS avg FROM users").fetchone()["avg"])

    def iter_rows(self, batch_size=10000):
        """Stream every row (client-side fallback for W7 in C3 and C4)."""
        with self.conn.transaction():
            with self.conn.cursor(name="scan") as cur:
                cur.itersize = batch_size
                cur.execute(f"SELECT {self._select} FROM users")
                for row in cur:
                    yield self._clean(row)

    # ---- information -------------------------------------------------------
    def count(self):
        return self.conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]

    def storage_report(self):
        row = self.conn.execute(
            "SELECT pg_total_relation_size('users') AS total_bytes, "
            "pg_relation_size('users') AS table_bytes, "
            "pg_indexes_size('users') AS index_bytes").fetchone()
        return dict(row)

    # ---- helpers ---------------------------------------------------------
    @staticmethod
    def _clean(row):
        """Return created_at as an ISO string, the same format the generator writes."""
        if row is None:
            return None
        row = dict(row)
        if isinstance(row["created_at"], datetime):
            row["created_at"] = row["created_at"].isoformat()
        return row
