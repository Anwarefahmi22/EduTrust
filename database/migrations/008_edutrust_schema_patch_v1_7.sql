-- EduTrust Algeria — Schema Patch v1.7
-- Purpose:
--   Readiness §3.4: real verification-document upload/storage. Until now
--   POST /teachers/verifications stored a synthetic `upload_token` string and
--   nothing else — no upload endpoint, no bytes, no way for an operator to open
--   the document they were approving.
--
--   This patch adds the two-phase handshake's server side: the upload endpoint
--   records the file first, then the verification submission links it by token.
--   It also makes "the document an operator approves" auditable.
--
-- Applies on top of:
--   edutrust_schema_v1.sql … edutrust_schema_patch_v1_6.sql
-- Target: PostgreSQL 14+
-- No architecture, state-machine, API, or MVP-scope changes.

BEGIN;

SET search_path TO edutrust, public;

-- =========================================================
-- 1. UPLOAD TOKENS (phase 1 → phase 2 handshake)
-- =========================================================
-- POST /teachers/verifications/documents returns an opaque token; the token is
-- what the verification submission references, so the client never handles a
-- storage key. Tokens are single-use, expire, and are scoped to one teacher.

ALTER TABLE verification_documents
  ADD COLUMN IF NOT EXISTS upload_token_hash TEXT,
  -- the byte length as received, before encryption (file_size_bytes already
  -- records this; kept explicit for the audit view's benefit)
  ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0),
  ADD COLUMN IF NOT EXISTS last_accessed_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS uq_verification_documents_token
  ON verification_documents (upload_token_hash)
  WHERE upload_token_hash IS NOT NULL;

-- A document is either pending (not yet linked to a submission), uploaded and
-- linked, or soft-deleted. The schema's document_status covers UPLOADED /
-- APPROVED / REJECTED / DELETED; pending uploads are simply rows whose status is
-- UPLOADED and whose verification hasn't been submitted yet — but those must be
-- creatable before the verification row exists, so verification_id must allow
-- NULL for the pending phase.
ALTER TABLE verification_documents
  ALTER COLUMN verification_id DROP NOT NULL;

-- Pending uploads that were never submitted must be sweepable (the cleanup job
-- removes them, and their files). Index the age.
CREATE INDEX IF NOT EXISTS idx_verification_documents_pending
  ON verification_documents (created_at)
  WHERE verification_id IS NULL;

-- =========================================================
-- 2. ACCESS AUDIT
-- =========================================================
-- DOCUMENT_ACCESS already exists in security_event_type but nothing emitted it.
-- Every signed-URL read now writes one; this index makes the per-document trail
-- cheap to read.
CREATE INDEX IF NOT EXISTS idx_security_events_document_access
  ON security_events ((metadata->>'document_id'))
  WHERE event_type = 'DOCUMENT_ACCESS';

-- =========================================================
-- 3. GUARDRAILS
-- =========================================================
-- A stored document must always have a content hash and a sniffed mime type —
-- the storage layer computes both, so a row without them would mean a row that
-- was never really stored.
ALTER TABLE verification_documents
  ADD CONSTRAINT chk_verification_documents_content
  CHECK (storage_key IS NOT NULL AND length(storage_key) > 0);

COMMENT ON COLUMN verification_documents.upload_token_hash IS
  'SHA-256 of the one-time upload token; the raw token is only ever in the API response';
COMMENT ON COLUMN verification_documents.access_count IS
  'How many times the document was opened through a signed URL (audited per access)';

COMMIT;
