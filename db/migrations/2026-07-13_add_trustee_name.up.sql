-- ===========================================================================
-- Migration (UP): add the "Trustee Name" column to Web Trustee business tables
-- Date: 2026-07-13
--
-- WHAT: adds a nullable, quoted "Trustee Name" TEXT column to every BUSINESS
--       DESTINATION table that stores per-record Web Trustee report data (rows
--       originating from the raw Web Trustee prefix). The value is the trustee/
--       bank folder name derived from the S3 key (first folder after the prefix).
--
-- WHY QUOTED: the column name contains a space and must be created as the exact
--       quoted identifier "Trustee Name" (per requirement). It is distinct from
--       the snake_case operational columns and is populated by the loader.
--
-- SAFETY:
--   * ADDITIVE ONLY -- ADD COLUMN IF NOT EXISTS. Safe to run repeatedly.
--   * Nullable TEXT with no DEFAULT: existing rows keep NULL, nothing is
--     backfilled, changed, dropped, renamed, or truncated.
--   * NOT applied to file_ingestion_log / load_control (file-/run-level) or
--     rejected_record (reject audit) -- those are not trustee-level destinations.
--
-- Downgrade: see 2026-07-13_add_trustee_name.down.sql (drops ONLY this column).
-- ===========================================================================

ALTER TABLE brz_webtrustee.party ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.deal ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.obligor ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.security ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.tranche ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.deal_account ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.deal_party_role ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.compliance_test_definition ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.note_distribution ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.collateral_holding ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.security_rating ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.interest_accrual ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.amortization_cashflow ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.trade ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.compliance_test_result ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.account_balance ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.interest_coverage_detail ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.waterfall_execution ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.rating_action ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.deal_date ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
ALTER TABLE brz_webtrustee.deal_parameter ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
