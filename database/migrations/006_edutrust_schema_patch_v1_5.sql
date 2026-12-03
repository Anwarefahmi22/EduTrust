-- EduTrust Algeria — Schema Patch v1.5
-- Purpose:
--   R14: teacher report correction workflow (PATCH /sessions/:id/report).
--   Adds the REPORT_UPDATED event type (the dispute 'edit' action
--   REPORT_CORRECTION_REQUIRED closes with a REPORT_UPDATED ledger entry —
--   see Architecture API §17.4 / dispute P2 note).
-- Applies on top of:
--   edutrust_schema_v1.sql
--   edutrust_schema_patch_v1_1.sql
--   edutrust_schema_patch_v1_2_RECONSTRUCTED_DRAFT.sql
--   edutrust_schema_patch_v1_3.sql
--   edutrust_schema_patch_v1_4.sql
-- Target: PostgreSQL 14+
-- No architecture, state-machine, API, or MVP-scope changes.

BEGIN;

SET search_path TO edutrust, public;

ALTER TYPE event_type ADD VALUE IF NOT EXISTS 'REPORT_UPDATED';

COMMIT;
