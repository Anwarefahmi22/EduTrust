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

  **The cipher is custom, NOT AES-GCM and NOT Fernet.** This project has no
  `cryptography` dependency, so the envelope is built from hashlib/hmac:

      EDD1 || nonce(16) || ciphertext || tag(32)

  where the keystream is HMAC-SHA256(key, nonce || counter) concatenated to the
  plaintext length and XORed in, and the tag is HMAC-SHA256 over
  magic||nonce||ciphertext (encrypt-then-MAC). Security properties: confidential
  against someone who obtains the files but not the key, and tamper-evident —
  a modified byte anywhere fails closed rather than being served.

  Honest limits: this is bespoke crypto and has not been audited. The keystream
  is deterministic per (key, nonce), so nonce uniqueness — provided by
  `secrets.token_bytes(16)` per write — is what keeps it safe; there is no
  additional per-message binding (no associated data). It is a meaningful
  improvement over plaintext on disk, not a substitute for AES-256-GCM. The
  whole scheme sits behind `encrypt_document` / `decrypt_document`, so replacing
  it with `cryptography`'s `AESGCM` is a two-function change. See
  `EduTrust_Document_Storage_v1.0.md` §8 — a security review should require that
  swap before launch.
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

from django.conf import settings

from .db import execute, fetchone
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
# encryption at rest (custom EDD1 envelope — NOT AES-GCM, see module docstring)
# ---------------------------------------------------------------------------
# Layout:  EDD1 || nonce(16) || ciphertext || tag(32)
#
# The project deliberately keeps dependencies minimal (no `cryptography` wheel),
# so this is a small, explicit encrypt-then-MAC construction built on
# hashlib+hmac — it is NOT AES and NOT Fernet:
#   * keystream = HMAC-SHA256(key, nonce || counter) for counter = 0,1,2,…
#     truncated to the plaintext length, XORed over the plaintext;
#   * tag       = HMAC-SHA256(key, magic || nonce || ciphertext), verified with
#     hmac.compare_digest before any plaintext is released.
#
# What this buys: a stolen disk image or a misconfigured static mount yields no
# readable document, and any flipped byte fails closed. What it does not buy:
# an audited, standard AEAD. Safety rests on nonce uniqueness (one fresh
# `secrets.token_bytes(16)` per write) and there is no associated-data binding.
# AES-256-GCM is what a security review should require before launch; the scheme
# is isolated behind encrypt_document/decrypt_document so swapping in
# `cryptography`'s AESGCM touches nothing else.
_ENVELOPE_MAGIC = b"EDD1"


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
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt_document(plaintext: bytes) -> bytes:
    key = _master_key()
    nonce = secrets.token_bytes(16)
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, _keystream(key, nonce, len(plaintext))))
    tag = hmac.new(key, _ENVELOPE_MAGIC + nonce + ciphertext, hashlib.sha256).digest()
    return _ENVELOPE_MAGIC + nonce + ciphertext + tag


def decrypt_document(blob: bytes) -> bytes:
    if not blob.startswith(_ENVELOPE_MAGIC) or len(blob) < len(_ENVELOPE_MAGIC) + 16 + 32:
        raise ApiError("DOCUMENT_CORRUPT", "Stored document envelope is invalid.", 500)
    key = _master_key()
    body = blob[len(_ENVELOPE_MAGIC):]
    nonce, ciphertext, tag = body[:16], body[16:-32], body[-32:]
    expected = hmac.new(key, _ENVELOPE_MAGIC + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        # tampering OR a rotated DOCUMENT_STORAGE_KEY; both must fail closed
        raise ApiError("DOCUMENT_CORRUPT", "Stored document failed its integrity check.", 500)
    return bytes(a ^ b for a, b in zip(ciphertext, _keystream(key, nonce, len(ciphertext))))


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
    tmp.write_bytes(encrypt_document(plaintext))
    os.replace(tmp, target)  # atomic: no partial object under a live key
    return key, digest, len(plaintext)


def read_document(storage_key: str, expected_sha256: str | None) -> bytes:
    path = storage_root() / storage_key
    if not path.is_file():
        raise ApiError("DOCUMENT_MISSING", "The stored document is no longer available.", 410)
    plaintext = decrypt_document(path.read_bytes())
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
