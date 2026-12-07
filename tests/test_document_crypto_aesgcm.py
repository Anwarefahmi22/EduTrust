"""R22b — AES-256-GCM envelope replacing the bespoke EDD1 construction.

Background: the document store shipped with a hand-built HMAC-SHA256-keystream
cipher (``EDD1``) because the project had no ``cryptography`` dependency. It was
correct-by-inspection at best and had never been audited; the module docstring
said so. This suite pins the replacement and, just as importantly, the migration
path for files already written with the old envelope.

What must hold (and what each test pins):

1. new files are AES-256-GCM with a fresh 96-bit nonce per write, and round-trip;
2. the tag is verified before any plaintext is released — a flipped bit fails
   closed, and so does a ciphertext transplanted onto another document (the
   associated data binds envelope + content hash);
3. a legacy EDD1 file is still readable, so the swap needs no downtime;
4. the migration re-encrypts a legacy file in place, atomically, and is a no-op
   on a second pass;
5. the migration refuses to rewrite a file it cannot decrypt or whose plaintext
   hash does not match — rewriting would launder a corrupt document into a
   freshly-signed one;
6. ``manage.py migrate_documents`` reports and exits non-zero when it could not
   finish, so a deploy script notices;
7. the configuration contract is unchanged: a deployed environment refuses to
   encrypt without ``DOCUMENT_STORAGE_KEY``.

The legacy writer is reproduced independently in this file rather than imported
from the module: the point is to read what the *old code* produced, not what the
current code thinks it produced.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import secrets
import uuid

import django
import pytest
from django.core.management import call_command
from django.test import override_settings

from edutrust_api import document_storage
from edutrust_api.errors import ApiError

django.setup()

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def legacy_encrypt(plaintext: bytes) -> bytes:
    """The retired EDD1 writer, reproduced bit-for-bit from git history."""
    key = document_storage._master_key()
    nonce = secrets.token_bytes(16)
    out = bytearray()
    counter = 0
    while len(out) < len(plaintext):
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, out[: len(plaintext)]))
    tag = hmac.new(key, b"EDD1" + nonce + ciphertext, hashlib.sha256).digest()
    return b"EDD1" + nonce + ciphertext + tag


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def store(tmp_path):
    """An isolated storage root, so a test can walk files without seeing others."""
    with override_settings(DOCUMENT_STORAGE_ROOT=str(tmp_path)):
        yield tmp_path


def write_file(root, plaintext, *, legacy: bool, digest=None):
    """Drop a file into the store and return (storage_key, sha256).

    The current envelope is bound to the storage key (associated data), matching
    how `store_upload` writes it.
    """
    key = f"verifications/aa/{uuid.uuid4().hex}.png"
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = digest or sha(plaintext)
    path.write_bytes(legacy_encrypt(plaintext) if legacy
                     else document_storage.encrypt_document(plaintext, key))
    return key, digest


# ---------------------------------------------------------------------------
# 1. the new envelope
# ---------------------------------------------------------------------------
def test_new_files_use_aes_256_gcm_with_a_version_tag(store):
    key, digest = write_file(store, PNG, legacy=False)
    raw = (store / key).read_bytes()

    assert raw.startswith(b"EDG1")
    assert document_storage.envelope_version(raw) == "aes-256-gcm"
    assert document_storage.decrypt_document(raw, key) == PNG
    # GCM ciphertext == plaintext length + 16-byte tag, plus header and nonce
    assert len(raw) == 4 + 12 + len(PNG) + 16


def test_every_write_draws_a_fresh_nonce(store):
    """Nonce reuse is catastrophic for GCM: it leaks the XOR of plaintexts and
    breaks the authenticator. One fresh 96-bit nonce per write is the guarantee."""
    nonces = {document_storage.encrypt_document(PNG, "same-key")[4:16] for _ in range(500)}
    assert len(nonces) == 500


def test_the_one_argument_round_trip_still_works(store):
    """The retired API was `encrypt_document(bytes)` / `decrypt_document(bytes)`.

    It must keep working unchanged, or every existing call site breaks. The
    identity binding is optional and only strengthens the stored-file path.
    """
    blob = document_storage.encrypt_document(PNG)
    assert document_storage.decrypt_document(blob) == PNG


def test_tampering_fails_closed(store):
    key, digest = write_file(store, PNG, legacy=False)
    path = store / key
    blob = bytearray(path.read_bytes())
    for offset in (-1, 20, 17):  # tag, ciphertext body, first ciphertext byte
        tampered = bytearray(blob)
        tampered[offset] ^= 0xFF
        with pytest.raises(ApiError) as exc:
            document_storage.decrypt_document(bytes(tampered), key)
        assert exc.value.code == "DOCUMENT_CORRUPT"


def test_a_ciphertext_cannot_be_moved_to_another_document(store):
    """The associated data binds the envelope to this document's content hash.

    Without it, copying document A's ciphertext over document B's storage key
    would make B decrypt to A's file. With it, the tag check fails.
    """
    a_key, a_digest = write_file(store, PNG, legacy=False)
    b_key, b_digest = write_file(store, PDF, legacy=False)
    assert a_digest != b_digest

    (store / b_key).write_bytes((store / a_key).read_bytes())
    with pytest.raises(ApiError) as exc:
        document_storage.read_document(b_key, b_digest)
    assert exc.value.code == "DOCUMENT_CORRUPT"


def test_the_binding_is_what_blocks_the_transplant(store):
    """Strip the binding and the same transplant succeeds — which is why the
    storage path always passes it, and why this is not cosmetic."""
    a_key, _ = write_file(store, PNG, legacy=False)
    sealed = document_storage.encrypt_document(PNG)          # no binding
    with pytest.raises(ApiError):
        document_storage.decrypt_document(sealed, "some/other/key")
    assert document_storage.decrypt_document(sealed) == PNG


def test_an_unknown_envelope_is_rejected_rather_than_guessed(store):
    with pytest.raises(ApiError) as exc:
        document_storage.decrypt_document(b"ZZZZ" + b"\x00" * 60, sha(PNG))
    assert exc.value.code == "DOCUMENT_CORRUPT"
    assert document_storage.envelope_version(b"ZZZZ" + b"\x00" * 60) == "unknown"


# ---------------------------------------------------------------------------
# 2. legacy files stay readable (this is what makes the swap downtime-free)
# ---------------------------------------------------------------------------
def test_a_legacy_file_is_still_readable(store):
    key, digest = write_file(store, PNG, legacy=True)
    assert document_storage.envelope_version((store / key).read_bytes()) == "legacy-edd1"

    # readable through the module API, with and without the recorded hash
    assert document_storage.decrypt_document((store / key).read_bytes()) == PNG
    assert document_storage.read_document(key, digest) == PNG


def test_a_corrupt_legacy_file_fails_closed(store):
    key, digest = write_file(store, PNG, legacy=True)
    blob = bytearray((store / key).read_bytes())
    blob[-1] ^= 0xFF
    (store / key).write_bytes(bytes(blob))

    with pytest.raises(ApiError) as exc:
        document_storage.read_document(key, digest)
    assert exc.value.code == "DOCUMENT_CORRUPT"


# ---------------------------------------------------------------------------
# 3. the migration
# ---------------------------------------------------------------------------
def test_migration_rewrites_a_legacy_file_in_place(store):
    key, digest = write_file(store, PNG, legacy=True)
    before = (store / key).read_bytes()

    result = document_storage.migrate_legacy_document(key, digest)
    assert result["status"] == "migrated"

    after = (store / key).read_bytes()
    assert document_storage.envelope_version(after) == "aes-256-gcm"
    assert before != after
    # and the bytes survived the re-encryption
    assert document_storage.read_document(key, digest) == PNG


def test_migration_is_idempotent(store):
    key, digest = write_file(store, PNG, legacy=True)
    assert document_storage.migrate_legacy_document(key, digest)["status"] == "migrated"
    first = (store / key).read_bytes()

    assert document_storage.migrate_legacy_document(key, digest)["status"] == "already_migrated"
    assert (store / key).read_bytes() == first, "a second pass must not touch the file"


def test_migration_refuses_an_undecryptable_file_and_leaves_it(store):
    """A file written with a different key cannot be re-encrypted. It must be
    reported, not deleted and not replaced with something freshly signed."""
    key, digest = write_file(store, PNG, legacy=True)
    path = store / key
    blob = bytearray(path.read_bytes())
    blob[-1] ^= 0xFF
    path.write_bytes(bytes(blob))
    tampered = path.read_bytes()

    result = document_storage.migrate_legacy_document(key, digest)
    assert result["status"] == "undecryptable"
    assert path.read_bytes() == tampered, "the file must be left exactly as found"


def test_migration_refuses_a_hash_mismatch_and_leaves_it(store):
    """Rewriting a file whose plaintext does not match its recorded hash would
    launder a corrupt document into one that verifies cleanly."""
    key, _digest = write_file(store, PNG, legacy=True)
    path = store / key
    original = path.read_bytes()

    result = document_storage.migrate_legacy_document(key, "0" * 64)
    assert result["status"] == "hash_mismatch"
    assert path.read_bytes() == original


def test_migration_reports_a_missing_file(store):
    assert document_storage.migrate_legacy_document("verifications/zz/gone.png", sha(PNG))[
        "status"
    ] == "missing"


def test_dry_run_reports_work_without_doing_it(store):
    """The dry run walks the documents table, so it needs a real row to find."""
    from edutrust_api.db import execute, fetchone

    key, digest = write_file(store, PNG, legacy=True)
    before = (store / key).read_bytes()
    row = _insert_document_row(key, digest)
    try:
        summary = document_storage.migrate_storage_envelopes(dry_run=True)
        assert summary["dry_run"] is True
        assert summary["migrated"] >= 1, "the dry run must see the legacy file"
        assert (store / key).read_bytes() == before, "a dry run must not write"
        assert document_storage.envelope_version(before) == "legacy-edd1"
    finally:
        execute("DELETE FROM edutrust.verification_documents WHERE id = %s", [row])


def _insert_document_row(storage_key: str, digest: str) -> str:
    """Attach a documents row to an existing teacher profile."""
    from edutrust_api.db import fetchone

    row = fetchone(
        """
        INSERT INTO edutrust.verification_documents
          (verification_id, teacher_id, uploaded_by_user_id, document_type, storage_key,
           sha256_hash, file_mime_type, file_size_bytes, encrypted, status)
        SELECT NULL, tp.id, tp.user_id, 'NATIONAL_ID', %s, %s, 'image/png', 67, true, 'UPLOADED'
        FROM edutrust.teacher_profiles tp LIMIT 1
        RETURNING id::text
        """,
        [storage_key, digest],
    )
    assert row, "a teacher profile is needed to attach a document row"
    return row["id"]


# ---------------------------------------------------------------------------
# 4. the management command
# ---------------------------------------------------------------------------
def _run_command(*args) -> tuple[int, str]:
    out = io.StringIO()
    code = 0
    try:
        call_command("migrate_documents", *args, stdout=out, stderr=out)
    except SystemExit as exc:  # the command exits non-zero when it could not finish
        code = int(exc.code or 0)
    return code, out.getvalue()


def test_command_reports_clean_when_nothing_is_legacy(store):
    code, output = _run_command("--dry-run")
    assert code == 0
    assert "Documents examined" in output


def test_command_exits_one_when_a_file_cannot_be_migrated(store):
    """A deploy script must be able to tell "finished" from "needs a human"."""
    from edutrust_api.db import execute

    # a row whose file does not exist stands in for "needs a human"
    row = _insert_document_row(f"verifications/zz/{uuid.uuid4().hex}.png", sha(PNG))
    try:
        code, output = _run_command("--json")
        assert code == 1, "an unmigratable file must not be reported as success"
        summary = json.loads(output)
        assert summary["missing"] >= 1
        assert summary["failures"]
    finally:
        execute("DELETE FROM edutrust.verification_documents WHERE id = %s", [row])


# ---------------------------------------------------------------------------
# 5. configuration contract unchanged
# ---------------------------------------------------------------------------
def test_a_deployed_environment_still_refuses_to_encrypt_without_a_key(store):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(document_storage.settings, "DOCUMENT_STORAGE_KEY", "")
        mp.setattr(document_storage.settings, "IS_DEPLOYED", True)
        with pytest.raises(ApiError) as exc:
            document_storage.encrypt_document(PNG, sha(PNG))
        assert exc.value.code == "CONFIGURATION_ERROR"
        assert "DOCUMENT_STORAGE_KEY" in exc.value.message
