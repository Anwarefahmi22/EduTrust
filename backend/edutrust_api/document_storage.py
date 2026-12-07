"""Verification document storage (readiness §3.4).

Before this module, `POST /teachers/verifications` accepted and stored only a
synthetic `upload_token` string: there was no upload endpoint, no file storage,
and no way for an operator to open the document they were approving. An operator
clicking "identity verified" was attesting to a row in a table.

What this adds
--------------
* **A real file store** — files on disk under a configurable root. Bytes are
  written to a temp file and renamed into place, so a crashed upload never
  leaves a half-written object under a real key.
* **Encryption at rest** — verification documents are national IDs and degree
  certificates, and are attacker-targeted if leaked, so they are encrypted on
  disk rather than relying on filesystem permissions alone. The key comes from
  `DOCUMENT_STORAGE_KEY`.

  **AES-256-GCM** (via `cryptography`'s `AESGCM`), with a per-file random nonce:

      EDG1 || nonce(12) || ciphertext+tag

  The header byte string is a *version tag*, not a crypto parameter: it is what
  lets a reader tell this envelope from the predecessor. The associated data
  binds the envelope tag to the document's storage key, so a ciphertext cannot be
  transplanted onto a different document — the tag check fails instead of
  serving someone else's file. The binding is *optional* in the function
  signature: `encrypt_document(bytes)` / `decrypt_document(bytes)` still round-trip
  on their own, which is what keeps this a drop-in replacement.

  This replaced a bespoke HMAC-SHA256-keystream construction (`EDD1`) that had
  never been audited. `EDD1` files already on disk are still readable and are
  re-encrypted in place by `migrate_storage_envelopes()` (see
  `manage.py migrate_documents`), so the swap needs no manual step and no
  downtime:
  * no dependence on a self-invented construction for confidentiality;
  * the tag is GCM's, verified before any plaintext is released;
  * migrating a file is atomic (write temp, fsync, `os.replace`), and the
    plaintext sha256 is re-verified before it is rewritten — a file that cannot
    be decrypted is left alone and reported, never silently replaced.
* **Integrity** — sha256 of the plaintext is computed on upload and verified at
  every read, so silent corruption or tampering is detected rather than served.
* **Signed-URL access** — time-limited, single-purpose HMAC tokens bound to a
  specific document id, teacher id, purpose and expiry. The content endpoint
  validates the signature (or an owning-teacher token) and audits every access
  (`DOCUMENT_ACCESS`, a security-event type the schema already defined but
  nothing emitted).
* **Serve-mediated decryption** — the app decrypts and streams; no plaintext is
  ever written to disk in the storage root.

Design notes / recorded decisions
---------------------------------
* `DOCUMENT_STORAGE_ROOT` outside the repo, never served by the web tier and
  never inside the static directory.
* Keys are **random per document**, not content-derived. Content addressing
  would let anyone with storage access learn that two teachers uploaded the same
  document, which is a privacy leak in this domain.
* Max size and mime allowlist are enforced at upload; the mime is sniffed from
  the bytes (magic numbers), not trusted from the client.
* `DOCUMENT_STORAGE_DRIVER=s3` is deliberately **not** implemented. The S3 client
  would be a new dependency and no bucket exists to test against; pretending
  otherwise is how a "real storage" claim becomes a mock with better marketing.
  Set the driver to `local` (the default) and see the readiness doc.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import uuid
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings

from .db import execute, fetchall, fetchone
from .errors import ApiError

# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
ALLOWED_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
MAX_UPLOAD_BYTES = int(getattr(settings, "DOCUMENT_MAX_BYTES", 8 * 1024 * 1024))
SIGNED_URL_TTL_SECONDS = int(getattr(settings, "DOCUMENT_URL_TTL_SECONDS", 300))


def storage_root() -> Path:
    root = Path(getattr(settings, "DOCUMENT_STORAGE_ROOT", ".documents"))
    if not root.is_absolute():
        root = Path(settings.PROJECT_ROOT) / root
    return root


# ---------------------------------------------------------------------------
# encryption at rest (AES-256-GCM)
# ---------------------------------------------------------------------------
# Layout:  EDG1 || nonce(12) || ciphertext+tag(16)
#
# AES-256-GCM is an AEAD: confidentiality, integrity and authenticity in one
# standard construction, with the tag verified by the library before any
# plaintext is returned. The 96-bit nonce is the GCM-recommended size, drawn
# fresh from `secrets.token_bytes` for every write, so no nonce is ever reused
# under a key (reuse would be catastrophic for GCM — it leaks the XOR of
# plaintexts and breaks the authenticator).
#
# Associated data binds the file to its identity: the envelope tag plus the
# document's storage key (UNIQUE in the table). Without it, ciphertext from
# document A could be copied over document B's storage key and B would decrypt to
# A's document. With it, the tag check fails.
#
# The binding is passed in, not derived, because the storage key is chosen by the
# caller at write time. Both encrypt_document and decrypt_document accept it as
# an optional argument, so the one-argument round trip still works — that is what
# makes this a drop-in replacement for the retired construction rather than a
# change rippling through every call site.
_ENVELOPE_V1 = b"EDG1"          # current: AES-256-GCM
_ENVELOPE_LEGACY = b"EDD1"      # retired: bespoke HMAC-keystream, read-only
_NONCE_BYTES = 12
_LEGACY_NONCE_BYTES = 16
_LEGACY_TAG_BYTES = 32


def _master_key() -> bytes:
    raw = getattr(settings, "DOCUMENT_STORAGE_KEY", "") or ""
    if not raw:
        if getattr(settings, "IS_DEPLOYED", False):
            raise ApiError(
                "CONFIGURATION_ERROR",
                "DOCUMENT_STORAGE_KEY must be set in a deployed environment.",
                500,
            )
        # DEV: derive a stable key from the (dev-only) SECRET_KEY so local
        # restarts can still read previously uploaded documents.
        raw = "dev-document-key:" + settings.SECRET_KEY
    # SHA-256 of the configured secret gives a fixed 32-byte AES-256 key for any
    # input length, and keeps the config value out of the cipher directly.
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _aad(context: str | None) -> bytes:
    """Associated data binding an envelope to a document identity.

    `context` is the document's storage key. It is empty when the caller does not
    supply one, which is the plain one-argument round trip.
    """
    return _ENVELOPE_V1 + b"|ctx|" + (context or "").encode("utf-8", "surrogatepass")


def encrypt_document(plaintext: bytes, context: str | None = None) -> bytes:
    key = _master_key()
    nonce = secrets.token_bytes(_NONCE_BYTES)
    blob = AESGCM(key).encrypt(nonce, plaintext, _aad(context))
    return _ENVELOPE_V1 + nonce + blob


def decrypt_document(blob: bytes, context: str | None = None) -> bytes:
    """Decrypt either envelope. New files are always written as EDG1/AES-GCM.

    Accepting the legacy format here is what makes the migration a background
    operation rather than a flag day: a file is readable before and after it is
    rewritten. The legacy envelope had no associated data, so `context` is
    ignored for it.
    """
    if blob.startswith(_ENVELOPE_V1):
        return _decrypt_gcm(blob, context)
    if blob.startswith(_ENVELOPE_LEGACY):
        return _decrypt_legacy(blob)
    raise ApiError("DOCUMENT_CORRUPT", "Stored document envelope is invalid.", 500)


def _decrypt_gcm(blob: bytes, context: str | None) -> bytes:
    if len(blob) < len(_ENVELOPE_V1) + _NONCE_BYTES + 16:
        raise ApiError("DOCUMENT_CORRUPT", "Stored document envelope is truncated.", 500)
    body = blob[len(_ENVELOPE_V1):]
    nonce, sealed = body[:_NONCE_BYTES], body[_NONCE_BYTES:]
    try:
        return AESGCM(_master_key()).decrypt(nonce, sealed, _aad(context))
    except InvalidTag:
        # tampering, a wrong binding context, or a rotated DOCUMENT_STORAGE_KEY
        raise ApiError("DOCUMENT_CORRUPT", "Stored document failed its integrity check.", 500)


def _legacy_keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def _decrypt_legacy(blob: bytes) -> bytes:
    """Read a retired EDD1 file. Kept only so migration needs no downtime."""
    if len(blob) < len(_ENVELOPE_LEGACY) + _LEGACY_NONCE_BYTES + _LEGACY_TAG_BYTES:
        raise ApiError("DOCUMENT_CORRUPT", "Stored document envelope is invalid.", 500)
    key = _master_key()
    body = blob[len(_ENVELOPE_LEGACY):]
    nonce = body[:_LEGACY_NONCE_BYTES]
    ciphertext = body[_LEGACY_NONCE_BYTES:-_LEGACY_TAG_BYTES]
    tag = body[-_LEGACY_TAG_BYTES:]
    expected = hmac.new(key, _ENVELOPE_LEGACY + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ApiError("DOCUMENT_CORRUPT", "Stored document failed its integrity check.", 500)
    return bytes(a ^ b for a, b in zip(ciphertext, _legacy_keystream(key, nonce, len(ciphertext))))


def envelope_version(blob: bytes) -> str:
    """Which envelope a stored file uses: 'aes-256-gcm', 'legacy-edd1' or 'unknown'."""
    if blob.startswith(_ENVELOPE_V1):
        return "aes-256-gcm"
    if blob.startswith(_ENVELOPE_LEGACY):
        return "legacy-edd1"
    return "unknown"


# ---------------------------------------------------------------------------
# mime sniffing — never trust the client's Content-Type
# ---------------------------------------------------------------------------
def sniff_mime(blob: bytes) -> str | None:
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    if blob.startswith(b"%PDF-"):
        return "application/pdf"
    return None


# ---------------------------------------------------------------------------
# write / read
# ---------------------------------------------------------------------------
def store_upload(plaintext: bytes) -> tuple[str, str, int]:
    """Persist bytes and return (storage_key, sha256_hex, size)."""
    if not plaintext:
        raise ApiError("VALIDATION_ERROR", "The uploaded file is empty.", 400)
    if len(plaintext) > MAX_UPLOAD_BYTES:
        raise ApiError(
            "VALIDATION_ERROR",
            f"The uploaded file exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
            400,
            {"max_bytes": MAX_UPLOAD_BYTES},
        )
    mime = sniff_mime(plaintext)
    if mime not in ALLOWED_MIME:
        raise ApiError(
            "VALIDATION_ERROR",
            "Unsupported file type. Upload a JPEG, PNG, WebP or PDF.",
            400,
            {"allowed": sorted(ALLOWED_MIME)},
        )

    digest = hashlib.sha256(plaintext).hexdigest()
    # random key: content-derived keys would leak "two teachers uploaded the same
    # document" to anyone with storage access
    key = f"verifications/{uuid.uuid4().hex[:2]}/{uuid.uuid4().hex}{ALLOWED_MIME[mime]}"
    target = storage_root() / key
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    # bind the envelope to this document's storage key, so a ciphertext copied
    # onto another key fails the tag check instead of decrypting
    tmp.write_bytes(encrypt_document(plaintext, key))
    os.replace(tmp, target)  # atomic: no partial object under a live key
    return key, digest, len(plaintext)


def read_document(storage_key: str, expected_sha256: str | None) -> bytes:
    path = storage_root() / storage_key
    if not path.is_file():
        raise ApiError("DOCUMENT_MISSING", "The stored document is no longer available.", 410)
    plaintext = decrypt_document(path.read_bytes(), storage_key)
    # GCM proves the bytes are intact and are the ones written for THIS key; it
    # cannot prove the writer encrypted the bytes the row says it did. The
    # recorded hash closes that gap.
    if expected_sha256:
        if hashlib.sha256(plaintext).hexdigest() != expected_sha256:
            raise ApiError("DOCUMENT_CORRUPT", "Stored document does not match its recorded hash.", 500)
    return plaintext


def delete_document_file(storage_key: str) -> None:
    """Best-effort physical delete (used when a document row is soft-deleted)."""
    try:
        (storage_root() / storage_key).unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# envelope migration (EDD1 → AES-256-GCM)
# ---------------------------------------------------------------------------
def _write_atomically(target: Path, blob: bytes) -> None:
    """Write + fsync + rename, so a crash never leaves a truncated live file."""
    tmp = target.with_suffix(target.suffix + ".part")
    with open(tmp, "wb") as handle:
        handle.write(blob)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)


def migrate_legacy_document(storage_key: str, expected_sha256: str | None) -> dict:
    """Re-encrypt one stored file from the legacy envelope to AES-256-GCM.

    Returns a small report rather than raising: a migration pass over thousands
    of files must not stop at the first undecryptable one. The caller decides
    what a failure means; this function is explicit about which happened.

    Safety properties, in the order they matter:
      1. the legacy file is decrypted and its plaintext hash re-verified against
         the hash recorded at upload — a file that fails here is NOT rewritten,
         because rewriting it would launder a corrupt document into a
         freshly-signed one;
      2. the replacement is written to a temp file and fsynced before the
         rename, so the live file is either the old envelope or the new one;
      3. the rename is atomic, so a reader never sees a half-written file.
    """
    path = storage_root() / storage_key
    if not path.is_file():
        return {"status": "missing", "storage_key": storage_key}

    blob = path.read_bytes()
    version = envelope_version(blob)
    if version == "aes-256-gcm":
        return {"status": "already_migrated", "storage_key": storage_key}
    if version != "legacy-edd1":
        return {"status": "unknown_envelope", "storage_key": storage_key}

    try:
        plaintext = _decrypt_legacy(blob)
    except ApiError:
        # wrong key, or the file is corrupt. Do not touch it.
        return {"status": "undecryptable", "storage_key": storage_key}

    if expected_sha256 and hashlib.sha256(plaintext).hexdigest() != expected_sha256:
        return {"status": "hash_mismatch", "storage_key": storage_key}

    _write_atomically(path, encrypt_document(plaintext, storage_key))
    return {"status": "migrated", "storage_key": storage_key,
            "bytes_before": len(blob), "bytes_after": (storage_root() / storage_key).stat().st_size}


def migrate_storage_envelopes(dry_run: bool = False, limit: int | None = None) -> dict:
    """Re-encrypt every legacy file recorded in the documents table.

    Walks the DB rather than the filesystem: rows are the source of truth for
    which files are real and what their plaintext hash is, and a stray file with
    no row is not something to rewrite. Soft-deleted rows are included — they are
    still on disk and still encrypted with the retired construction.
    """
    rows = fetchall(
        """
        SELECT storage_key, sha256_hash
        FROM edutrust.verification_documents
        WHERE storage_key IS NOT NULL
        ORDER BY created_at
        """
    )
    if limit:
        rows = rows[:limit]

    summary = {"total": len(rows), "migrated": 0, "already_migrated": 0,
               "missing": 0, "undecryptable": 0, "hash_mismatch": 0,
               "unknown_envelope": 0, "dry_run": dry_run, "failures": []}
    for row in rows:
        if dry_run:
            path = storage_root() / row["storage_key"]
            status = "missing" if not path.is_file() else (
                "already_migrated" if envelope_version(path.read_bytes()) == "aes-256-gcm"
                else "would_migrate")
            if status == "would_migrate":
                summary["migrated"] += 1
            else:
                summary[status if status in summary else "missing"] += 1
            continue
        result = migrate_legacy_document(row["storage_key"], row["sha256_hash"])
        status = result["status"]
        if status in summary:
            summary[status] += 1
        else:
            summary["failures"].append(result)
        if status in ("undecryptable", "hash_mismatch", "unknown_envelope", "missing"):
            summary["failures"].append(result)
    return summary


# ---------------------------------------------------------------------------
# signed URLs
# ---------------------------------------------------------------------------
def _url_secret() -> bytes:
    # Never reuse SECRET_KEY for a second purpose: derive a domain-separated key
    # so a leaked signing key for URLs cannot be used to forge JWTs.
    return hashlib.sha256(
        (getattr(settings, "DOCUMENT_URL_SECRET", "") or settings.SECRET_KEY).encode()
        + b"|edutrust.document-url.v1"
    ).digest()


def _sign(document_id: str, teacher_id: str, purpose: str, expires_at: int) -> str:
    msg = f"v1|{document_id}|{teacher_id}|{purpose}|{expires_at}".encode()
    return hmac.new(_url_secret(), msg, hashlib.sha256).hexdigest()


def sign_document_url(document_id: str, teacher_id: str, purpose: str = "download",
                      ttl_seconds: int | None = None) -> dict:
    ttl = int(ttl_seconds or SIGNED_URL_TTL_SECONDS)
    expires_at = int(time.time()) + ttl
    sig = _sign(document_id, teacher_id, purpose, expires_at)
    path = f"/api/v1/documents/{document_id}/content?expires={expires_at}&sig={sig}"
    return {
        "url": path,
        "expires_at": expires_at,
        "ttl_seconds": ttl,
        # the UI shows the countdown; the URL itself stays opaque
        "purpose": purpose,
    }


def verify_signed_url(document_id: str, teacher_id: str, purpose: str,
                      expires_at: str | None, sig: str | None) -> None:
    if not expires_at or not sig:
        raise ApiError("AUTH_REQUIRED", "This document link is missing its signature.", 401)
    try:
        expires = int(expires_at)
    except (TypeError, ValueError):
        raise ApiError("AUTH_REQUIRED", "This document link is malformed.", 401)
    if expires < int(time.time()):
        raise ApiError(
            "LINK_EXPIRED",
            "This document link has expired. Request a new one.",
            401,
            {"reason": "expired"},
        )
    expected = _sign(document_id, teacher_id, purpose, expires)
    if not hmac.compare_digest(expected, sig):
        raise ApiError("AUTH_REQUIRED", "This document link is not valid for this document.", 401)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------
def document_row(document_id: str, for_update: bool = False) -> dict | None:
    return fetchone(
        f"""
        SELECT d.id::text, d.verification_id::text, d.teacher_id::text, d.document_type,
               d.storage_key, d.sha256_hash, d.file_mime_type, d.file_size_bytes, d.encrypted,
               d.status::text, d.created_at, d.deleted_at
        FROM edutrust.verification_documents d
        WHERE d.id = %s
        {"FOR UPDATE" if for_update else ""}
        """,
        [document_id],
    )


def teacher_user_id_for_document(teacher_id: str) -> str | None:
    row = fetchone("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_id])
    return row["user_id"] if row else None
