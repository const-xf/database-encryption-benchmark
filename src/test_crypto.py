"""Tests for crypto.py. Run from the repository folder with the virtual environment active:

    pytest -v src/test_crypto.py
"""
import os
import stat

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap

from crypto import (
    BLIND_INDEX_FIELDS,
    OVERHEAD_BYTES,
    SENSITIVE_FIELDS,
    FieldCrypto,
    load_or_create,
)

SAMPLE = {
    "id": 7,
    "name": "Ada Lovelace",
    "email": "ada7@example.com",
    "phone": "+1-555-0100",
    "national_id": "123456789012",
    "address": "1 Main St, Springfield",
    "balance": 1234.56,
    "created_at": "2025-06-01T12:00:00+00:00",
}


@pytest.fixture
def kek():
    return os.urandom(32)


@pytest.fixture
def fc(kek):
    return FieldCrypto(kek)


# ---- single fields ---------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "a", "Ada Lovelace", "Zoë Müller 北京", "x" * 5000])
def test_round_trip(fc, text):
    blob = fc.encrypt_field(text, 1, "name")
    assert fc.decrypt_field(blob, 1, "name") == text


def test_same_value_gives_different_ciphertexts(fc):
    a = fc.encrypt_field("same", 1, "name")
    b = fc.encrypt_field("same", 1, "name")
    assert a != b
    assert fc.decrypt_field(a, 1, "name") == fc.decrypt_field(b, 1, "name") == "same"


@pytest.mark.parametrize("text", ["", "a", "Ada Lovelace", "Zoë Müller 北京"])
def test_overhead_is_28_bytes(fc, text):
    blob = fc.encrypt_field(text, 1, "name")
    assert len(blob) == len(text.encode("utf-8")) + OVERHEAD_BYTES == len(text.encode("utf-8")) + 28


@pytest.mark.parametrize("position", [0, 12, 20, -1])   # nonce, ciphertext, tag
def test_tampering_is_detected(fc, position):
    blob = bytearray(fc.encrypt_field("Ada Lovelace", 1, "name"))
    blob[position] ^= 0x01
    with pytest.raises(InvalidTag):
        fc.decrypt_field(bytes(blob), 1, "name")


def test_wrong_record_id_fails(fc):
    blob = fc.encrypt_field("secret", 1, "name")
    with pytest.raises(InvalidTag):
        fc.decrypt_field(blob, 2, "name")


def test_wrong_field_name_fails(fc):
    blob = fc.encrypt_field("secret", 1, "name")
    with pytest.raises(InvalidTag):
        fc.decrypt_field(blob, 1, "phone")


def test_truncated_blob_is_rejected(fc):
    with pytest.raises(ValueError):
        fc.decrypt_field(b"too short", 1, "name")


def test_other_key_cannot_decrypt(fc):
    blob = fc.encrypt_field("secret", 1, "name")
    other = FieldCrypto(os.urandom(32))
    with pytest.raises(InvalidTag):
        other.decrypt_field(blob, 1, "name")


# ---- blind index -----------------------------------------------------------------

def test_blind_index_is_stable_and_normalised(fc):
    tag = fc.blind_index("email", "ada@example.com")
    assert len(tag) == 32
    assert fc.blind_index("email", "ada@example.com") == tag
    assert fc.blind_index("email", "  ADA@Example.COM ") == tag


def test_blind_index_differs_for_other_values_fields_and_keys(fc):
    tag = fc.blind_index("email", "ada@example.com")
    assert fc.blind_index("email", "bob@example.com") != tag
    assert fc.blind_index("phone", "ada@example.com") != tag
    assert FieldCrypto(os.urandom(32)).blind_index("email", "ada@example.com") != tag


# ---- whole records ---------------------------------------------------------------

def test_record_round_trip(fc):
    assert fc.decrypt_record(fc.encrypt_record(SAMPLE)) == SAMPLE


def test_balance_round_trip_for_many_values(fc):
    import random
    rng = random.Random(1)
    for i in range(500):
        record = dict(SAMPLE, id=i, balance=round(rng.uniform(0, 100000), 2))
        assert fc.decrypt_record(fc.encrypt_record(record))["balance"] == record["balance"]


def test_encrypted_record_hides_sensitive_fields(fc):
    row = fc.encrypt_record(SAMPLE)
    assert row["id"] == SAMPLE["id"]
    assert row["created_at"] == SAMPLE["created_at"]
    for field in SENSITIVE_FIELDS:
        assert isinstance(row[field], bytes)
        plain = f"{SAMPLE[field]:.2f}" if field == "balance" else str(SAMPLE[field])
        assert plain.encode() not in row[field]


def test_blind_index_columns_only_with_index_flag(fc):
    assert "email_idx" not in fc.encrypt_record(SAMPLE)
    row = fc.encrypt_record(SAMPLE, with_index=True)
    for field in BLIND_INDEX_FIELDS:
        assert row[f"{field}_idx"] == fc.blind_index(field, SAMPLE[field])


def test_decrypt_record_accepts_memoryview(fc):
    # psycopg returns BYTEA as memoryview
    row = fc.encrypt_record(SAMPLE)
    row = {k: (memoryview(v) if isinstance(v, bytes) else v) for k, v in row.items()}
    assert fc.decrypt_record(row) == SAMPLE


# ---- key management --------------------------------------------------------------

def test_bad_kek_length_is_rejected():
    with pytest.raises(ValueError):
        FieldCrypto(b"short")


def test_wrong_master_key_cannot_unwrap(fc):
    with pytest.raises(InvalidUnwrap):
        FieldCrypto(os.urandom(32), fc.wrapped_dek)


def test_rewrap_keeps_data_readable_and_retires_old_master_key(kek):
    fc = FieldCrypto(kek)
    blob = fc.encrypt_field("secret", 1, "name")
    tag = fc.blind_index("email", "x@y.z")

    new_kek = os.urandom(32)
    fc.rewrap(new_kek)

    reloaded = FieldCrypto(new_kek, fc.wrapped_dek)
    assert reloaded.decrypt_field(blob, 1, "name") == "secret"
    assert reloaded.blind_index("email", "x@y.z") == tag
    with pytest.raises(InvalidUnwrap):
        FieldCrypto(kek, fc.wrapped_dek)


def test_key_files_are_created_private_and_reloadable(tmp_path):
    keys = tmp_path / "keys"
    first = load_or_create(keys)
    blob = first.encrypt_field("secret", 1, "name")

    for name in ("kek.key", "dek.wrapped"):
        mode = stat.S_IMODE(os.stat(keys / name).st_mode)
        assert mode == 0o600

    second = load_or_create(keys)
    assert second.decrypt_field(blob, 1, "name") == "secret"


def test_missing_key_file_is_an_error(tmp_path):
    keys = tmp_path / "keys"
    load_or_create(keys)
    os.remove(keys / "dek.wrapped")
    with pytest.raises(RuntimeError):
        load_or_create(keys)
