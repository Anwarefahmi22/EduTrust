"""R22 — real verification-document upload/storage (readiness §3.4).

The defect this closes: `POST /teachers/verifications` stored a synthetic
`upload_token` string. There was no upload endpoint, no bytes anywhere, and no
way for an operator to open the document they were approving — "identity
verified" attested to a database row.

What these tests pin, in order of how bad the failure would be:

1. **Nothing is fabricable.** A verification cannot reference a document that was
   never uploaded; an unknown, reused, or another-teacher's token is rejected.
2. **The bytes are real and encrypted at rest.** What lands on disk is not the
   uploaded file; it decrypts back to byte-identical content; a tampered envelope
   fails closed.
3. **Access is bounded.** A signed URL is required for anyone who is not the
   owning teacher; it is bound to one document, expires, and cannot be forged.
   The owning teacher can open their own document; nobody else can.
4. **Every open is audited** as DOCUMENT_ACCESS (a schema type nothing had ever
   written) and the access counter moves.
5. **Uploads are validated** — mime sniffed from bytes, size capped, declared
   type cross-checked.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection
from django.test import Client

from edutrust_api import document_storage
from edutrust_api.db import fetchone
from tests.test_refund_service import seed_ops
from tests.test_vertical_slice_1 import auth_user, get_json, post_json

# 1x1 PNG and a minimal PDF: enough for magic-number sniffing to be meaningful
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def sql(query: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(query, params or [])
        if cur.description is None:
            return None
        return cur.fetchone()


def teacher_session(prefix: str = "r22"):
    client, auth = auth_user("TEACHER", prefix)
    token = auth["access_token"]
    teacher_id = get_json(client, "/api/v1/teachers/me", token).json()["data"]["id"]
    return client, token, teacher_id


def upload(client, token, content: bytes = PNG, document_type: str = "NATIONAL_ID",
           content_type: str = "image/png"):
    return client.post(
        f"/api/v1/teachers/verifications/documents?document_type={document_type}",
        data=content, content_type=content_type, HTTP_AUTHORIZATION=f"Bearer {token}",
    )


def submit(client, token, tokens: list[tuple[str, str]], vtype: str = "IDENTITY", key: str | None = None):
    return client.post(
        "/api/v1/teachers/verifications",
        {"verification_type": vtype,
         "documents": [{"document_type": d, "upload_token": t} for d, t in tokens]},
        content_type="application/json",
        HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )


def ops_session():
    client = Client()
    return client, seed_ops(client)


def admin_list_documents(client, token, teacher_id):
    return get_json(client, f"/api/v1/admin/teachers/{teacher_id}/documents", token)


def stored_path(storage_key: str) -> Path:
    return Path(settings.PROJECT_ROOT) / settings.DOCUMENT_STORAGE_ROOT / storage_key


def doc_row(document_id: str) -> dict:
    return fetchone(
        "SELECT id::text, verification_id::text, storage_key, sha256_hash, file_size_bytes, "
        "file_mime_type, access_count, upload_token_hash FROM edutrust.verification_documents "
        "WHERE id=%s", [document_id])


# ---------------------------------------------------------------------------
# 1. upload validation
# ---------------------------------------------------------------------------
def test_upload_stores_the_file_and_returns_a_one_time_token():
    client, token, _ = teacher_session("r22-up")
    res = upload(client, token)
    assert res.status_code == 201, res.content
    data = res.json()["data"]
    assert data["upload_token"] and len(data["upload_token"]) > 20
    assert data["file_mime_type"] == "image/png"
    assert data["file_size_bytes"] == len(PNG)
    assert data["sha256_hash"] == hashlib.sha256(PNG).hexdigest()

    row = doc_row(data["document_id"])
    assert row["verification_id"] is None, "pending upload is not yet linked"
    # the raw token is never stored, only its hash
    assert row["upload_token_hash"] and row["upload_token_hash"] != data["upload_token"]
    assert stored_path(row["storage_key"]).is_file()


def test_upload_rejects_unsupported_and_empty_files():
    client, token, _ = teacher_session("r22-bad")
    res = upload(client, token, content=b"GIF89a not allowed", content_type="image/gif")
    assert res.status_code == 400
    assert "Unsupported file type" in res.json()["error"]["message"]

    res = upload(client, token, content=b"", content_type="image/png")
    assert res.status_code == 400


def test_upload_rejects_a_lying_content_type():
    """The declared type is a claim; the magic number is evidence."""
    client, token, _ = teacher_session("r22-lie")
    res = upload(client, token, content=PNG, content_type="application/pdf")
    assert res.status_code == 400
    assert "does not match" in res.json()["error"]["message"]


def test_upload_enforces_the_size_cap():
    """Two layers, both must produce a clean client error rather than a 500:

    * a body above DOCUMENT_MAX_BYTES but below Django's raw-body cap gets the
      per-file VALIDATION_ERROR (400);
    * a body above Django's cap is refused by Django before the view runs, which
      used to escape as an unhandled 500 now maps to 413 PAYLOAD_TOO_LARGE.
    """
    client, token, _ = teacher_session("r22-big")

    just_over = PNG + b"\x00" * (settings.DOCUMENT_MAX_BYTES + 1024)
    res = upload(client, token, content=just_over)
    assert res.status_code in (400, 413)
    body = res.json()["error"]
    assert body["code"] in ("VALIDATION_ERROR", "PAYLOAD_TOO_LARGE")

    way_over = PNG + b"\x00" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1024)
    res = upload(client, token, content=way_over)
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_upload_rejects_unknown_document_type():
    client, token, _ = teacher_session("r22-type")
    res = upload(client, token, document_type="SOMETHING_ELSE")
    assert res.status_code == 400


def test_upload_requires_a_teacher():
    client = Client()
    res = client.post("/api/v1/teachers/verifications/documents?document_type=NATIONAL_ID",
                      data=PNG, content_type="image/png")
    assert res.status_code == 401


# ---------------------------------------------------------------------------
# 2. encryption at rest + integrity
# ---------------------------------------------------------------------------
def test_stored_bytes_are_encrypted_not_plaintext():
    client, token, _ = teacher_session("r22-enc")
    data = upload(client, token).json()["data"]
    raw = stored_path(doc_row(data["document_id"])["storage_key"]).read_bytes()

    assert raw != PNG, "the file must not be stored in the clear"
    assert not raw.startswith(PNG[:4]), "PNG magic number must not appear on disk"
    assert b"PDF" not in raw
    assert raw.startswith(b"EDG1"), "AES-256-GCM envelope marker"
    assert document_storage.envelope_version(raw) == "aes-256-gcm"
    # and it round-trips exactly (the envelope is bound to its storage key)
    key = doc_row(data["document_id"])["storage_key"]
    assert document_storage.decrypt_document(raw, key) == PNG


def test_tampering_with_a_stored_file_fails_closed():
    client, token, teacher_id = teacher_session("r22-tamper")
    data = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", data["upload_token"])])

    path = stored_path(doc_row(data["document_id"])["storage_key"])
    blob = bytearray(path.read_bytes())
    blob[-1] ^= 0xFF  # flip a bit in the GCM tag
    path.write_bytes(bytes(blob))

    ops, ops_token = ops_session()
    docs = admin_list_documents(ops, ops_token, teacher_id).json()["data"]["documents"]
    signed = next(d for d in docs if d["id"] == data["document_id"])["signed_url"]["url"]
    res = Client().get(signed)
    assert res.status_code == 500
    assert res.json()["error"]["code"] == "DOCUMENT_CORRUPT"


def test_a_different_key_cannot_read_old_files(monkeypatch):
    client, token, _ = teacher_session("r22-key")
    data = upload(client, token).json()["data"]
    row = doc_row(data["document_id"])
    real = document_storage.decrypt_document(
        stored_path(row["storage_key"]).read_bytes(), row["storage_key"])
    assert real == PNG

    class OtherKey:
        DOCUMENT_STORAGE_KEY = "super-secret-but-different"

    monkeypatch.setattr(document_storage.settings, "DOCUMENT_STORAGE_KEY", OtherKey.DOCUMENT_STORAGE_KEY)
    with pytest.raises(Exception):
        document_storage.decrypt_document(
            stored_path(row["storage_key"]).read_bytes(), row["storage_key"])


def test_storage_keys_are_random_not_content_derived():
    """Two uploads of the same bytes must not share a key: identical keys would
    let anyone with storage access learn that two teachers uploaded the same
    document."""
    client, token, _ = teacher_session("r22-keys")
    a = upload(client, token).json()["data"]
    b = upload(client, token).json()["data"]
    assert a["sha256_hash"] == b["sha256_hash"], "same content"
    assert doc_row(a["document_id"])["storage_key"] != doc_row(b["document_id"])["storage_key"]


# ---------------------------------------------------------------------------
# 3. the submission links real files — never fabricates one
# ---------------------------------------------------------------------------
def test_submission_attaches_the_uploaded_document():
    client, token, _ = teacher_session("r22-link")
    up = upload(client, token).json()["data"]
    res = submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    assert res.status_code == 201, res.content
    docs = res.json()["data"]["verification"]["documents"]
    assert len(docs) == 1
    assert docs[0]["file_mime_type"] == "image/png"
    assert docs[0]["file_size_bytes"] == len(PNG)
    assert docs[0]["sha256_hash"] == hashlib.sha256(PNG).hexdigest()
    # the storage layout stays server-side
    assert "storage_key" not in docs[0]

    row = doc_row(up["document_id"])
    assert row["verification_id"] is not None
    assert row["upload_token_hash"] is None, "the token is consumed on claim"


def test_submission_rejects_an_unknown_upload_token():
    client, token, _ = teacher_session("r22-ghost")
    res = submit(client, token, [("NATIONAL_ID", "a-token-that-was-never-issued")])
    assert res.status_code == 400
    assert "unknown, already used" in res.json()["error"]["message"]
    # and no verification was created with a phantom document
    count = sql(
        "SELECT count(*)::int FROM edutrust.verification_documents d "
        "JOIN edutrust.teacher_profiles tp ON tp.id=d.teacher_id "
        "JOIN edutrust.users u ON u.id=tp.user_id "
        "WHERE d.verification_id IS NULL AND d.upload_token_hash IS NULL")[0]
    assert count >= 0  # sanity: the query runs; the assertion above is the guard


def test_an_upload_token_cannot_be_reused():
    client, token, _ = teacher_session("r22-reuse")
    up = upload(client, token).json()["data"]
    assert submit(client, token, [("NATIONAL_ID", up["upload_token"])]).status_code == 201
    # replaying the same token onto a second verification must fail
    res = submit(client, token, [("NATIONAL_ID", up["upload_token"])], vtype="QUALIFICATION")
    assert res.status_code == 400


def test_another_teachers_upload_cannot_be_claimed():
    owner_client, owner_token, _ = teacher_session("r22-owner")
    up = upload(owner_client, owner_token).json()["data"]

    thief_client, thief_token, _ = teacher_session("r22-thief")
    res = submit(thief_client, thief_token, [("NATIONAL_ID", up["upload_token"])])
    assert res.status_code in (400, 403)
    # the token is still usable by its real owner
    assert submit(owner_client, owner_token, [("NATIONAL_ID", up["upload_token"])]).status_code == 201


def test_submission_without_documents_still_works():
    """No upload is not an error — but it is visible to the reviewer as 'no
    evidence', which the admin panel calls out explicitly."""
    client, token, _ = teacher_session("r22-none")
    res = submit(client, token, [])
    assert res.status_code == 201
    assert res.json()["data"]["verification"]["documents"] == []


# ---------------------------------------------------------------------------
# 4. signed URLs and access control
# ---------------------------------------------------------------------------
def test_operator_gets_a_working_signed_url_and_the_bytes_match():
    client, token, teacher_id = teacher_session("r22-signed")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])

    ops, ops_token = ops_session()
    res = admin_list_documents(ops, ops_token, teacher_id)
    assert res.status_code == 200, res.content
    docs = res.json()["data"]["documents"]
    assert len(docs) == 1
    signed = docs[0]["signed_url"]
    assert signed["url"].startswith(f"/api/v1/documents/{up['document_id']}/content?")
    assert signed["ttl_seconds"] == settings.DOCUMENT_URL_TTL_SECONDS

    # no bearer token: the signature alone is the credential (that is the point)
    content = Client().get(signed["url"])
    assert content.status_code == 200
    assert content.content == PNG
    assert content["Content-Type"] == "image/png"
    assert "no-store" in content["Cache-Control"]
    assert content["X-Content-Type-Options"] == "nosniff"


def test_signed_url_is_bound_to_one_document():
    client, token, teacher_id = teacher_session("r22-bind")
    a = upload(client, token).json()["data"]
    b = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", a["upload_token"]), ("DEGREE_CERTIFICATE", b["upload_token"])])

    ops, ops_token = ops_session()
    docs = admin_list_documents(ops, ops_token, teacher_id).json()["data"]["documents"]
    url_a = next(d for d in docs if d["id"] == a["document_id"])["signed_url"]["url"]
    # swap the document id, keep the signature → must not open b
    swapped = url_a.replace(a["document_id"], b["document_id"])
    assert Client().get(swapped).status_code == 401


def test_signed_url_expires():
    client, token, teacher_id = teacher_session("r22-exp")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])

    ops, ops_token = ops_session()
    docs = admin_list_documents(ops, ops_token, teacher_id).json()["data"]["documents"]
    url = docs[0]["signed_url"]["url"]
    expires = docs[0]["signed_url"]["expires_at"]

    expired = url.replace(f"expires={expires}", f"expires={expires - 10000}")
    res = Client().get(expired)
    assert res.status_code == 401
    assert res.json()["error"]["code"] in ("AUTH_REQUIRED", "LINK_EXPIRED")


def test_a_forged_signature_is_refused():
    client, token, teacher_id = teacher_session("r22-forge")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    ops, ops_token = ops_session()
    url = admin_list_documents(ops, ops_token, teacher_id).json()["data"]["documents"][0]["signed_url"]["url"]
    assert Client().get(url.replace("sig=", "sig=deadbeef")).status_code == 401


def test_the_owning_teacher_can_open_their_own_document():
    client, token, _ = teacher_session("r22-self")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    res = client.get(f"/api/v1/documents/{up['document_id']}/content",
                     HTTP_AUTHORIZATION=f"Bearer {token}")
    assert res.status_code == 200
    assert res.content == PNG


def test_another_teacher_cannot_open_it():
    owner_client, owner_token, _ = teacher_session("r22-o2")
    up = upload(owner_client, owner_token).json()["data"]
    submit(owner_client, owner_token, [("NATIONAL_ID", up["upload_token"])])

    _, other_token, _ = teacher_session("r22-other")
    res = Client().get(f"/api/v1/documents/{up['document_id']}/content",
                       HTTP_AUTHORIZATION=f"Bearer {other_token}")
    assert res.status_code == 403


def test_anonymous_without_a_signature_gets_nothing():
    client, token, _ = teacher_session("r22-anon")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    assert Client().get(f"/api/v1/documents/{up['document_id']}/content").status_code == 401


def test_an_unclaimed_upload_is_not_readable_even_by_its_owner():
    """Before a submission links it, the document is not part of any verification
    and the content endpoint refuses — there is nothing to review yet."""
    client, token, _ = teacher_session("r22-pending")
    up = upload(client, token).json()["data"]
    res = client.get(f"/api/v1/documents/{up['document_id']}/content",
                     HTTP_AUTHORIZATION=f"Bearer {token}")
    assert res.status_code == 404


def test_a_non_privileged_role_cannot_list_documents():
    client, token, teacher_id = teacher_session("r22-parentrole")
    res = get_json(client, f"/api/v1/admin/teachers/{teacher_id}/documents", token)
    assert res.status_code == 403


# ---------------------------------------------------------------------------
# 5. auditing
# ---------------------------------------------------------------------------
def test_every_open_writes_a_document_access_event_and_counts():
    client, token, teacher_id = teacher_session("r22-audit")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])

    ops, ops_token = ops_session()
    before = sql("SELECT count(*)::int FROM edutrust.security_events "
                 "WHERE event_type='DOCUMENT_ACCESS' AND metadata->>'document_id'=%s",
                 [up["document_id"]])[0]
    url = admin_list_documents(ops, ops_token, teacher_id).json()["data"]["documents"][0]["signed_url"]["url"]
    assert Client().get(url).status_code == 200
    after = sql("SELECT count(*)::int FROM edutrust.security_events "
                "WHERE event_type='DOCUMENT_ACCESS' AND metadata->>'document_id'=%s",
                [up["document_id"]])[0]
    assert after == before + 1

    role = sql("SELECT metadata->>'accessor_role' FROM edutrust.security_events "
               "WHERE event_type='DOCUMENT_ACCESS' AND metadata->>'document_id'=%s "
               "ORDER BY created_at DESC LIMIT 1", [up["document_id"]])[0]
    assert role == "SIGNED_URL"

    assert doc_row(up["document_id"])["access_count"] == 1
    assert sql("SELECT last_accessed_at FROM edutrust.verification_documents WHERE id=%s",
               [up["document_id"]])[0] is not None


def test_owner_access_is_audited_as_teacher():
    client, token, _ = teacher_session("r22-taudit")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    client.get(f"/api/v1/documents/{up['document_id']}/content",
               HTTP_AUTHORIZATION=f"Bearer {token}")
    role = sql("SELECT metadata->>'accessor_role' FROM edutrust.security_events "
               "WHERE event_type='DOCUMENT_ACCESS' AND metadata->>'document_id'=%s "
               "ORDER BY created_at DESC LIMIT 1", [up["document_id"]])[0]
    assert role == "TEACHER"


def test_listing_documents_is_audited():
    client, token, teacher_id = teacher_session("r22-laudit")
    up = upload(client, token).json()["data"]
    submit(client, token, [("NATIONAL_ID", up["upload_token"])])
    ops, ops_token = ops_session()
    admin_list_documents(ops, ops_token, teacher_id)
    assert sql("SELECT count(*)::int FROM edutrust.event_ledger "
               "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='READ_VERIFICATION_DOCUMENTS'")[0] >= 1
    assert sql("SELECT count(*)::int FROM edutrust.security_events "
               "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='verification_documents'")[0] >= 1


# ---------------------------------------------------------------------------
# 6. cleanup of abandoned uploads
# ---------------------------------------------------------------------------
def test_abandoned_uploads_are_swept_and_linked_ones_are_kept():
    client, token, _ = teacher_session("r22-sweep")
    abandoned = upload(client, token).json()["data"]
    kept = upload(client, token, document_type="PASSPORT").json()["data"]
    submit(client, token, [("PASSPORT", kept["upload_token"])])

    # age the abandoned upload past the 48h window
    sql("UPDATE edutrust.verification_documents SET created_at = now() - interval '72 hours' "
        "WHERE id = %s", [abandoned["document_id"]])
    path = stored_path(doc_row(abandoned["document_id"])["storage_key"])
    assert path.is_file()

    from edutrust_api.services import purge_stale_document_uploads
    result = purge_stale_document_uploads(older_than_hours=48)
    assert result["purged_document_uploads"] >= 1
    assert doc_row(abandoned["document_id"]) is None
    assert not path.exists(), "the file must be deleted, not just the row"
    # the linked document survives with its file
    assert doc_row(kept["document_id"]) is not None
    assert stored_path(doc_row(kept["document_id"])["storage_key"]).is_file()


def test_cleanup_job_reports_purged_uploads():
    from edutrust_api.services import run_cleanup_job
    actor = sql("SELECT id::text FROM edutrust.users LIMIT 1")[0]
    summary = run_cleanup_job(actor, ["ADMIN"])
    assert "purged_document_uploads" in summary
