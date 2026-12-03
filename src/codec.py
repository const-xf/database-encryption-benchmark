"""Turns generated records into database rows and back, for plain or encrypted storage.

    PlainCodec      -> C0, C1, C2 (nothing is encrypted in the client)
    EncryptedCodec  -> C3 (with_index=False) and C4 (with_index=True)

The database adapters only store and return rows. All encryption and decryption
happens here, so it is part of the client path that the benchmark times.
Both the PostgreSQL and the MongoDB adapter use these same codecs.
"""


class Unsupported(Exception):
    """Raised when a configuration cannot do an operation on the server."""


class PlainCodec:
    variant = "plain"

    def to_row(self, record):
        return dict(record)

    def from_row(self, row):
        out = dict(row)
        out["balance"] = float(out["balance"])   # NUMERIC comes back as Decimal
        return out

    def email_key(self, email):
        """Value to search the email column for."""
        return email

    def balance_value(self, record_id, balance):
        """Value to store in the balance column when updating it."""
        return balance


class EncryptedCodec:
    def __init__(self, crypto, with_index):
        self.crypto = crypto
        self.with_index = with_index
        self.variant = "enc_idx" if with_index else "enc"

    def to_row(self, record):
        return self.crypto.encrypt_record(record, with_index=self.with_index)

    def from_row(self, row):
        return self.crypto.decrypt_record(row)

    def email_key(self, email):
        if not self.with_index:
            raise Unsupported("equality search on email is not possible in C3 (no blind index)")
        return self.crypto.blind_index("email", email)

    def balance_value(self, record_id, balance):
        return self.crypto.encrypt_field(f"{balance:.2f}", record_id, "balance")
