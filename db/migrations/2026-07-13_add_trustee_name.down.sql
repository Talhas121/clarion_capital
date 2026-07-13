-- ===========================================================================
-- Migration (DOWN): remove ONLY the "Trustee Name" column added by
-- 2026-07-13_add_trustee_name.up.sql.
--
-- This reverses the forward migration and NOTHING else: it drops only the
-- newly added "Trustee Name" column from the same business destination tables.
-- No other column, constraint, index, key, table, or data is touched.
--
-- DROP COLUMN IF EXISTS makes this safe to run repeatedly and safe to run even
-- if the forward migration was only partially applied.
-- ===========================================================================

ALTER TABLE brz_webtrustee.party DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.deal DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.obligor DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.security DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.tranche DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.deal_account DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.deal_party_role DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.compliance_test_definition DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.note_distribution DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.collateral_holding DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.security_rating DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.interest_accrual DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.amortization_cashflow DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.trade DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.compliance_test_result DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.account_balance DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.interest_coverage_detail DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.waterfall_execution DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.rating_action DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.deal_date DROP COLUMN IF EXISTS "Trustee Name";
ALTER TABLE brz_webtrustee.deal_parameter DROP COLUMN IF EXISTS "Trustee Name";
