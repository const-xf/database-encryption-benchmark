"""MongoDB adapter mirroring PgAdapter (db_pg.py).

Variants:
    plain    C0-C2        fields stored as they are, index on email
    enc      C3           sensitive fields stored as binary, no email index
    enc_idx  C4           as enc, plus an indexed email_idx field (blind index)

Mapping between a row (dict, same shape as the PostgreSQL rows) and a document:
    id          <->  _id         (MongoDB's built-in unique primary key)
    created_at  <->  BSON date   (ISO string in the row, so range queries work on dates)

Durability: the collection uses write concern w=1, j=True to match PostgreSQL's default synchronous commit.

Use one adapter (one client) per client thread or process.
"""
from datetime import datetime

from pymongo import ASCENDING, MongoClient
from pymongo.write_concern import WriteConcern

from codec import Unsupported


class MongoAdapter:
    def __init__(self, variant="plain", host="localhost", port=27017, user="bench",
                 password=None, dbname="bench", tls=False, tls_ca_file=None):
        if variant not in ("plain", "enc", "enc_idx"):
            raise ValueError("variant must be plain, enc or enc_idx")
        self.variant = variant
        self._client_args = dict(host=host, port=port, username=user, password=password,
                                 authSource="admin", tz_aware=True)
        if tls:                                   # C1: TLS in transit
            self._client_args["tls"] = True
            if tls_ca_file:
                self._client_args["tlsCAFile"] = tls_ca_file
        self._dbname = dbname
        self.client = None
        self.coll = None

    # ---- connection ------------------------------------------------------
    def connect(self):
        self.client = MongoClient(**self._client_args)
        self.client.admin.command("ping")         # fail early if the server is not reachable
        self.coll = self.client[self._dbname].get_collection(
            "users", write_concern=WriteConcern(w=1, j=True))

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
            self.coll = None

    # ---- schema and loading ----------------------------------------------
    def create_schema(self):
        """Drop the users collection (MongoDB creates it again on the first insert)."""
        self.coll.drop()

    def create_indexes(self):
        self.coll.create_index([("created_at", ASCENDING)], name="idx_users_created")
        if self.variant == "plain":
            self.coll.create_index([("email", ASCENDING)], name="idx_users_email")
        elif self.variant == "enc_idx":
            self.coll.create_index([("email_idx", ASCENDING)], name="idx_users_email_idx")

    def bulk_load(self, rows, batch_size=5000):
        """Initial load in batches. rows is an iterable of dicts."""
        batch = []
        for row in rows:
            batch.append(self._to_doc(row))
            if len(batch) == batch_size:
                self.coll.insert_many(batch, ordered=False)
                batch = []
        if batch:
            self.coll.insert_many(batch, ordered=False)

    def analyze(self):
        """No-op: MongoDB keeps no planner statistics to refresh (PostgreSQL runs VACUUM ANALYZE)."""

    # ---- operations used by the workloads --------------------------------
    def get_by_id(self, record_id):                              # W1
        return self._from_doc(self.coll.find_one({"_id": record_id}))

    def find_by_email(self, key):                                # W2
        if self.variant == "enc":
            raise Unsupported("equality search on email is not possible in C3")
        field = "email" if self.variant == "plain" else "email_idx"
        return [self._from_doc(d) for d in self.coll.find({field: key})]

    def range_by_created_at(self, start, end, limit=1000):      # W3
        """Rows with start <= created_at < end (ISO strings), oldest first."""
        query = {"created_at": {"$gte": datetime.fromisoformat(start),
                                "$lt": datetime.fromisoformat(end)}}
        cursor = self.coll.find(query).sort("created_at", ASCENDING).limit(limit)
        return [self._from_doc(d) for d in cursor]

    def insert(self, row):                                       # W4
        self.coll.insert_one(self._to_doc(row))

    def insert_many(self, rows):                                 # W5 (batches)
        self.coll.insert_many([self._to_doc(r) for r in rows], ordered=False)

    def update_balance(self, record_id, value):                  # W6
        """value must already be in field form (see codec.balance_value)."""
        self.coll.update_one({"_id": record_id}, {"$set": {"balance": value}})

    def average_balance(self):                                   # W7 (plain only)
        if self.variant != "plain":
            raise Unsupported("the server cannot average encrypted balances")
        result = list(self.coll.aggregate([{"$group": {"_id": None, "avg": {"$avg": "$balance"}}}]))
        return float(result[0]["avg"])

    def iter_rows(self, batch_size=10000):
        """Stream every row (client-side fallback for W7 in C3 and C4)."""
        for doc in self.coll.find(batch_size=batch_size):
            yield self._from_doc(doc)

    # ---- information -------------------------------------------------------
    def count(self):
        return self.coll.count_documents({})

    def storage_report(self):
        """Same keys as PgAdapter.storage_report (sizes in bytes)."""
        stats = next(self.coll.aggregate([{"$collStats": {"storageStats": {}}}]))["storageStats"]
        return {
            "total_bytes": stats["storageSize"] + stats["totalIndexSize"],
            "table_bytes": stats["storageSize"],
            "index_bytes": stats["totalIndexSize"],
        }

    # ---- helpers ---------------------------------------------------------
    @staticmethod
    def _to_doc(row):
        doc = dict(row)
        doc["_id"] = doc.pop("id")
        doc["created_at"] = datetime.fromisoformat(doc["created_at"])
        return doc

    @staticmethod
    def _from_doc(doc):
        if doc is None:
            return None
        row = dict(doc)
        row["id"] = row.pop("_id")
        row["created_at"] = row["created_at"].isoformat()
        return row
