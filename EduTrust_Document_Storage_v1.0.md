# EduTrust — Verification Document Storage v1.0

**Date:** 2026-12-05
**Branch:** `arena/c8a36c74-edutrust` (base `main` @ `6597a56`)
**Closes:** readiness doc §3.4 — *"metadata only — an operator approves a claim
they cannot open"*
**Status:** implemented, tested, **not merged**

---

## 1. The defect

`POST /teachers/verifications` accepted `[{document_type, upload_token}]` and
inserted a row whose `storage_key` was `dev-synthetic-<uuid>`. There was no
upload endpoint, no file anywhere, and no way to read anything back.

The consequence was not cosmetic. `/admin/teachers/:id/verifications` showed a
list of `document_type` strings, and the operator's Approve button next to them
recorded "identity verified" against a teacher nobody had actually checked. That
is the platform's central trust claim, unbacked.

## 2. What was built

### Two-phase upload (upload → claim)

```
teacher                         API                              storage
   │  POST /teachers/verifications/documents?document_type=…       │
   │  (raw bytes, Content-Type: image/png)                         │
   ├──────────────────────────────►│ sniff mime from magic bytes   │
   │                               │ sha256(plaintext)             │
   │                               │ encrypt + atomic write ──────►│ .documents/verifications/ab/<uuid>.png
   │◄──────────────────────────────┤ 201 {document_id, upload_token}│
   │                               │  (token stored only as sha256)│
   │  POST /teachers/verifications                                 │
   │  {documents:[{document_type, upload_token}]}                  │
   ├──────────────────────────────►│ claim by token hash, FOR UPDATE
   │                               │ consume token (set NULL)      │
   │◄──────────────────────────────┤ 201 verification + documents  │
```

**Why two phases:** a teacher filling the form may upload three documents and
abandon it. A single-phase design would either create a verification row
referencing files that were never stored (the old bug), or force the client to
hold bytes in memory until submit. Here, uploads are unlinked
(`verification_id IS NULL`) until a submission claims them, and the cleanup job
sweeps whatever is never claimed.

**Why claim-by-token and not by document id:** the token is a server-issued
secret returned exactly once and stored only as a SHA-256 hash. A client cannot
guess another teacher's document id *or* token, so it cannot attach someone
else's file to its own verification. The token is consumed on claim, which means
one file can never appear on two verifications — otherwise "what was approved"
would become ambiguous in the audit trail.

### Storage

| Concern | Implementation |
|---|---|
| Location | `DOCUMENT_STORAGE_ROOT` (default `.documents`), resolved against the project root, **outside** the repo's tracked tree and outside `frontend/` |
| Atomicity | write to `<key>.part`, then `os.replace` — a crash never leaves a truncated object under a live key |
| Keys | random per upload (`verifications/<2 hex>/<uuid><ext>`), **not** content-derived: identical keys would let anyone with storage access learn two teachers uploaded the same document |
| Encryption | `EDG1` envelope: **AES-256-GCM** (`cryptography`), fresh 96-bit nonce per write, associated data bound to the storage key |
| Integrity | sha256 of plaintext stored on the row, re-verified on every read |
| Serving | the app decrypts and streams; no plaintext ever lands on disk |

### Validation

- **Mime sniffed from bytes**, not the client header: JPEG (`ff d8 ff`), PNG
  (`89 50 4e 47 0d 0a 1a 0a`), WebP (`RIFF…WEBP`), PDF (`%PDF-`).
- A declared `Content-Type` that disagrees with the sniffed type is a **400**,
  not a silent correction.
- Size cap `DOCUMENT_MAX_BYTES` (8 MB). Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`
  is raised above it so an oversized body reaches the handler; a body above
  *that* is now mapped to **413 `PAYLOAD_TOO_LARGE`** instead of escaping as an
  unhandled 500 (`RequestDataTooBig` had no handler).
- `document_type` restricted to a known set (`NATIONAL_ID`, `PASSPORT`,
  `DEGREE_CERTIFICATE`, `TEACHING_LICENSE`, `EXPERIENCE_LETTER`,
  `BACKGROUND_CHECK`, `SELFIE`).

### Access: signed URLs

`GET /admin/teachers/:id/documents` returns each document with a signed URL:

```
/api/v1/documents/<id>/content?expires=<unix>&sig=<hmac>
```

- Signed over `v1|<document_id>|<teacher_id>|download|<expires>` with a
  **domain-separated** key derived from `DOCUMENT_URL_SECRET` (or `SECRET_KEY`).
  A leaked URL key cannot forge a JWT, because the derivation is distinct.
- Default TTL 300 s (`DOCUMENT_URL_TTL_SECONDS`).
- **The signature is the credential.** The content endpoint allows anonymous
  requests when the signature is valid, which is the entire point: an operator
  opens the link in a new tab where no bearer token travels. Entitlement is
  decided in the service, not by the DRF auth layer.
- The **owning teacher** may open their own document with a bearer token and no
  signature. Nobody else can: another teacher gets 403, an anonymous caller
  without a signature gets 401, a swapped document id gets 401 (the signature
  binds the id), a tampered signature gets 401, an expired one gets 401.
- Responses are `Cache-Control: no-store, no-cache, must-revalidate, private`
  and `X-Content-Type-Options: nosniff`. Identity documents must never sit in a
  shared cache.

### Audit

- Every open writes **`DOCUMENT_ACCESS`** (severity 2) with document id, teacher
  id, verification id, accessor role and whether it was signature-based. This
  event type existed in the schema and **nothing had ever emitted it**.
- The row's `access_count` and `last_accessed_at` move on each read, so the
  admin panel can show "opened 3×".
- The listing itself writes `ADMIN_ACTION READ_VERIFICATION_DOCUMENTS` +
  `ADMIN_ACCESS`, because minting a URL is the moment access is granted.

### Retention

`purge_stale_document_uploads(older_than_hours=48)` deletes unclaimed uploads
**and their files**, and is wired into the existing cleanup job (so it runs on
the scheduler's cadence). Attached documents are never touched by it — an
approved verification keeps its evidence.

## 3. Schema (migration 008, `edutrust_schema_patch_v1_7.sql`)

- `verification_documents.upload_token_hash` (unique where present),
  `verified_at`, `access_count`, `last_accessed_at`.
- `verification_id` becomes nullable: a pending upload exists before any
  verification does.
- Partial index on pending uploads for the sweep; index on
  `security_events.metadata->>'document_id'` for the per-document audit trail.

## 4. API surface

| Method | Path | Role |
|---|---|---|
| POST | `/teachers/verifications/documents?document_type=…` | TEACHER (raw body) |
| GET | `/admin/teachers/:id/documents` | ADMIN, OPS, SUPPORT |
| GET | `/documents/:id/content?expires=&sig=` | signed URL, or owning teacher |

The verification detail response **no longer exposes `storage_key`** to anyone.
Clients address a document by id + signed URL, so the storage layout stays
server-side.

## 5. UI

- **Teacher console:** the document field is a real file picker (JPEG/PNG/WebP/
  PDF), uploads show size and type, can be removed before submit, and cannot be
  faked — submitting sends only the real tokens. The "metadata-only in DEV"
  copy is gone.
- **Admin console:** the review panel loads the documents with an **Open** link
  per document (new tab), showing type, size, verification type and open count.
  If a submission has **no** document, it shows an explicit warning: *"You are
  approving a claim with no evidence."*

## 6. Verification

| Check | Result |
|---|---|
| `tests/test_document_storage_r22.py` | **29 passed** |
| `tests/test_vertical_slice_7.py` (updated to upload for real) | **20 passed** |
| Full backend suite | see below |
| `npx tsc --noEmit` / `npm run build` | clean / green |
| `scripts/flow_smoke.py` | **104 passed** (was 91) — FLOW_SMOKE=PASS |
| Live: anonymous signed fetch | 200, bytes byte-identical, `no-store` |
| Live: on-disk bytes | start `EDG1`, **no PNG magic**, decrypt to the original |
| Live: production without `DOCUMENT_STORAGE_KEY` | refuses with `DOCUMENT_STORAGE_KEY must be set` |

FLOW_SMOKE additions: real upload with sniffed type, token issued, submission
linked to the stored file, `storage_key` absent from responses, operator listing,
signed URL opened **without a bearer token**, byte-equality, `no-store`, access
count incremented, tampered signature refused.

## 7. Bugs found while building

1. **`@authentication_classes([])` disabled the JWT authenticator**, so the
   owning teacher's bearer token was ignored and their own-document path 401'd.
   Removed; authentication is now optional at the view and entitlement is
   enforced in the service.
2. **`RequestDataTooBig` had no exception handler**, so an oversized upload
   produced a 500 with an empty body instead of a client error. Now 413.
3. **Django's default 2.5 MB body cap was below the advertised 8 MB limit**, so
   valid uploads between 2.5 and 8 MB would have failed. `DATA_UPLOAD_MAX_MEMORY_SIZE`
   now tracks `DOCUMENT_MAX_BYTES` + 1 MB.

## 8. Remaining work (honest)

- ~~The encryption is bespoke.~~ **Done — this is now AES-256-GCM.** See §9.
  The retired `EDD1` construction (HMAC-SHA256 keystream + encrypt-then-MAC) is
  no longer written; files still in it are re-encrypted in place by
  `manage.py migrate_documents`.
- **No malware scanning.** Type + size only. Add ClamAV or a scanning service.
- **No EXIF stripping.** A phone photo of an ID may carry GPS coordinates;
  strip metadata on upload.
- **Local driver only.** `DOCUMENT_STORAGE_DRIVER=s3` is not implemented — that
  would need a client dependency and a bucket to test against, and shipping an
  untested code path labelled "S3" is exactly the kind of claim this project is
  trying to stop making. The storage root must be durable and backed up.
- **No document-level review decision.** Approving a verification does not mark
  individual documents `APPROVED`/`REJECTED` (the enum exists). Worth adding so
  a rejected degree certificate is visibly rejected rather than implied.
- Retention after approval is unbounded: documents live as long as the
  verification. A deletion/retention policy is still needed.

## 9. AES-256-GCM replacement (v1.1)

### What changed

The `EDD1` envelope was replaced by **AES-256-GCM** from `cryptography`'s
`AESGCM`. The public API is unchanged:

| Function | Before | After |
|---|---|---|
| `encrypt_document(plaintext)` | `bytes` → `EDD1` blob | `bytes` → `EDG1` blob |
| `decrypt_document(blob)` | `EDD1` → `bytes` | `EDG1` **or** `EDD1` → `bytes` |
| `store_upload(plaintext)` | unchanged signature | unchanged signature |
| `read_document(key, sha256)` | unchanged signature | unchanged signature |

### The envelope

```
EDG1 || nonce(12) || ciphertext+tag(16)
```

- **Nonce** — 96 bits (the GCM-recommended size), drawn fresh from
  `secrets.token_bytes` on every write. Nonce reuse under one key is
  catastrophic for GCM, so this is not a detail.
- **Associated data** — `EDG1|ctx|<storage_key>`. The storage key is `UNIQUE` in
  `verification_documents`, so binding to it means a ciphertext copied onto
  another document's key fails the tag check instead of decrypting. The binding
  is an *optional* argument, which is why the one-argument round trip still
  works and no call site had to change.
- **Tag** — GCM's own, verified by the library before any plaintext is released.
- **Integrity** — the plaintext sha256 on the row is still re-verified after
  decryption. GCM proves the bytes are intact; it cannot prove the writer
  encrypted the bytes the row attests to. The two are complementary.

### Migration path for existing files

Reads accept both envelopes, so deploying the change breaks nothing. Files are
rewritten in place by:

```bash
python manage.py migrate_documents --dry-run   # report only
python manage.py migrate_documents             # rewrite in place
python manage.py migrate_documents --limit 500 # bounded batches
```

It walks the **documents table**, not the filesystem: rows are the source of
truth for which files are real and what their plaintext hash is. Soft-deleted
rows are included — they are still on disk, still in the old envelope.

Each file: decrypt legacy → **re-verify the plaintext sha256** → write temp with
`fsync` → `os.replace`. So a reader sees the old envelope or the new one, never
half a file, and a crash leaves no truncated live object.

Failure modes are reported, not papered over. In each the file is left byte-for-
byte as found:

| Status | Meaning |
|---|---|
| `undecryptable` | the legacy tag fails — wrong `DOCUMENT_STORAGE_KEY`, or corruption |
| `hash_mismatch` | decrypts, but not to the bytes the row attests to |
| `missing` | the row points at a file that is not there |
| `unknown_envelope` | neither `EDG1` nor `EDD1` |

A file is **never** rewritten when its plaintext hash does not match: doing so
would launder a corrupt document into a freshly-signed one. The command exits
non-zero if anything was left behind, so a deploy script notices rather than
reporting success over a partial migration.

### Verification

| Check | Result |
|---|---|
| `tests/test_document_crypto_aesgcm.py` | **18 passed** |
| `tests/test_document_storage_r22.py` | **29 passed** (updated envelope assertions) |
| Legacy `EDD1` file readable through the current module | yes |
| Migration rewrites `EDD1` → `EDG1`, bytes survive | yes |
| Second migration pass | `already_migrated` — no rewrite |
| Tampered byte at 3 offsets | fails closed, `DOCUMENT_CORRUPT` |
| Ciphertext transplanted to another key | fails closed |
| 500 writes under one key | 500 distinct nonces |
| Deployed without `DOCUMENT_STORAGE_KEY` | refuses, `CONFIGURATION_ERROR` |
| `readiness_check` on a store containing `EDD1` files | warns, naming the command |

### What is still missing

AES-GCM does not address the other two document gaps: **no malware scanning**
and **no EXIF stripping**. A phone photo of an ID still carries GPS coordinates
until that is added. Both are separate from the cipher and are listed in §8.
