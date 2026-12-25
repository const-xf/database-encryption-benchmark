#!/usr/bin/env python3
"""Field-level encryption for configurations C3 and C4.

Design
------
* Each sensitive field is encrypted individually using AES-256-GCM with a random
  96-bit nonce (stored format: nonce || ciphertext || tag, 28 bytes overhead).
* Record ID and field name are bound as associated data (AAD) to prevent cross-row
  or cross-column ciphertext swapping.
* Envelope encryption: a random DEK encrypts field values, while the DEK itself is
  wrapped under an external KEK (keys/kek.key) using AES Key Wrap.
* C4 blind index: HMAC-SHA256 tag of normalized field values, keyed via an HKDF
  subkey derived from the DEK.
  
Usage (run from the repository folder with the virtual environment active):
    python src/crypto.py init        # creates keys/kek.key and keys/dek.wrapped
"""
import argparse
import hashlib
import hmac
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.keywrap import aes_key_unwrap, aes_key_wrap

NONCE_BYTES = 12
TAG_BYTES = 16
OVERHEAD_BYTES = NONCE_BYTES + TAG_BYTES   # 28 bytes added to every encrypted value
KEY_BYTES = 32                             # 256-bit keys

# Fields that are encrypted. id and created_at stay in plaintext because they are
# the point-lookup and range-query fields.
SENSITIVE_FIELDS = ("name", "email", "phone", "national_id", "address", "balance")
# Fields that also get a blind index in C4 (equality search).
BLIND_INDEX_FIELDS = ("email",)

KEK_FILE = "kek.key"
WRAPPED_DEK_FILE = "dek.wrapped"


class FieldCrypto:
    """Encrypts and decrypts individual fields and whole records."""

    def __init__(self, kek, wrapped_dek=None):
        if len(kek) != KEY_BYTES:
            raise ValueError("master key (KEK) must be 32 bytes")
        self._kek = bytes(kek)

        if wrapped_dek is None:
            dek = AESGCM.generate_key(bit_length=256)
            wrapped_dek = aes_key_wrap(self._kek, dek)
        else:
            # Raises InvalidUnwrap if the master key is wrong or the data was altered.
            dek = aes_key_unwrap(self._kek, bytes(wrapped_dek))

        self.wrapped_dek = wrapped_dek
        self._aead = AESGCM(dek)
        self._index_key = HKDF(
            algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=b"blind-index-key"
        ).derive(dek)

    # ---- single fields -------------------------------------------------------

    @staticmethod
    def _aad(record_id, field):
        # Field names never contain ':', so this is unambiguous.
        return f"{field}:{record_id}".encode("utf-8")

    def encrypt_field(self, plaintext, record_id, field):
        """Return nonce + ciphertext + tag for one field value."""
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(
            nonce, plaintext.encode("utf-8"), self._aad(record_id, field)
        )

    def decrypt_field(self, blob, record_id, field):
        """Return the plaintext, or raise InvalidTag if the blob, id, or field is wrong."""
        blob = bytes(blob)
        if len(blob) < OVERHEAD_BYTES:
            raise ValueError("ciphertext is too short")
        nonce, body = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
        return self._aead.decrypt(nonce, body, self._aad(record_id, field)).decode("utf-8")

    # ---- blind index (C4) ----------------------------------------------------

    def blind_index(self, field, value):
        """32-byte keyed tag of the normalised value, for equality search."""
        message = f"{field}:".encode("utf-8") + value.strip().lower().encode("utf-8")
        return hmac.new(self._index_key, message, hashlib.sha256).digest()

    # ---- whole records -------------------------------------------------------

    def encrypt_record(self, record, with_index=False):
        """Encrypt the sensitive fields of a record. id and created_at stay as they are."""
        out = {"id": record["id"], "created_at": record["created_at"]}
        for field in SENSITIVE_FIELDS:
            value = record[field]
            text = f"{value:.2f}" if field == "balance" else str(value)
            out[field] = self.encrypt_field(text, record["id"], field)
        if with_index:
            for field in BLIND_INDEX_FIELDS:
                out[f"{field}_idx"] = self.blind_index(field, str(record[field]))
        return out

    def decrypt_record(self, row):
        """Reverse of encrypt_record. balance is returned as a float."""
        out = {"id": row["id"], "created_at": row["created_at"]}
        for field in SENSITIVE_FIELDS:
            text = self.decrypt_field(row[field], row["id"], field)
            out[field] = float(text) if field == "balance" else text
        return out

    # ---- key rotation --------------------------------------------------------

    def rewrap(self, new_kek):
        """Rotate the master key: re-encrypt only the data key. Stored data is untouched."""
        if len(new_kek) != KEY_BYTES:
            raise ValueError("master key (KEK) must be 32 bytes")
        dek = aes_key_unwrap(self._kek, self.wrapped_dek)
        self.wrapped_dek = aes_key_wrap(bytes(new_kek), dek)
        self._kek = bytes(new_kek)


# ---- key files ---------------------------------------------------------------

def _write_new(path, data):
    """Create a file readable only by the owner. Refuses to overwrite an existing file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def load_or_create(keys_dir="keys"):
    """Load the key files, or create new keys on the first run.

    Keep the keys/ folder out of Git (it is listed in .gitignore) and out of the database.
    """
    folder = Path(keys_dir)
    folder.mkdir(mode=0o700, exist_ok=True)
    kek_path = folder / KEK_FILE
    dek_path = folder / WRAPPED_DEK_FILE

    if kek_path.exists() != dek_path.exists():
        raise RuntimeError(
            f"only one of {kek_path} and {dek_path} exists; restore both or remove both"
        )

    if not kek_path.exists():
        crypto = FieldCrypto(os.urandom(KEY_BYTES))
        _write_new(kek_path, crypto._kek)
        _write_new(dek_path, crypto.wrapped_dek)
        return crypto

    return FieldCrypto(kek_path.read_bytes(), dek_path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description="Key setup for the field encryption layer.")
    parser.add_argument("command", choices=["init"], help="init: create the key files if missing")
    parser.add_argument("--keys-dir", default="keys", help="folder for the key files (default keys)")
    args = parser.parse_args()
    load_or_create(args.keys_dir)
    print(f"Keys ready in {args.keys_dir}/ (files: {KEK_FILE}, {WRAPPED_DEK_FILE})")


if __name__ == "__main__":
    main()
