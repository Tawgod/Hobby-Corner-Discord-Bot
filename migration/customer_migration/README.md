# Customer & Rewards migration review — M2 (2026-12-07)

Standalone restricted-workstation review utilities extending the original preflight. Standard-library Python only. No application startup, DB, credential, network, write, migration, or provider transaction execution. Never upload actual CSVs or evidence JSON to GitHub, public website, or chat. Do not use these utilities as authorization or a transaction instruction. Existing rewards_service.py, main.py, bridge, legacy import scripts, and product migration unchanged.

## Run

From migration/customer_migration:
```
python -m unittest -v
python review_bundle.py /restricted/export-folder --source SOURCE_ID --cutoff OFFSET_TIMESTAMP --as-of OFFSET_TIMESTAMP --source-only
```
Use actual source identifier and ISO 8601 offset timestamps, not the literal placeholders. The review-only source mode needs no destination evidence. For destination comparison, omit --source-only and supply restricted evidence.json derived from admitted authoritative observations. The CLI produces aggregate JSON only, no names, contact details, customer IDs, voucher numbers, or receipts; apply_allowed is always false. Source-only history total is explicitly provisional; cross-provider total is unavailable until overlap/completeness evidence. Keep underlying reports local. Error code 2 is a stop, not an invitation to alter source counts or fabricate evidence.

## Proposed input bundle (RMS owner to verify actual columns and semantics)

- customers.csv: RMSCustomerID, AccountBalance, Employee (0 or 1), LegacyDiscount (numeric percentage); retain other full existing customer export fields in original source.
- history.csv: RMSCustomerID, StoreID, BatchNumber, TransactionNumber, SaleDate (ISO timestamp with offset), GrossTotal, SalesTax. Eligible closed/void/refund and employee semantics require source proof. No inferred timezone or short legacy key crosswalk.
- vouchers.csv: VoucherID, VoucherNumber (string, preserve zeros), Balance, ExpirationDate. Actual RMS voucher table/report and expiration/provider policy not yet verified. Candidate normalization follows prior script (KCII exception, strip nondigits otherwise, right-pad to eight); flag source collisions even when another row has zero balance. Existing destination gift card receipts/format/expiry require separate reconciliation.
- Each CSV has <dataset>.manifest.json: dataset (customers/history/vouchers), source, cutoff, exported_at, sha256 (hash of exact bytes), row_count, source_count (independent authorized source count for exact cohort). All same source/cutoff, UTF-8 with optional BOM, unique headers, no ragged rows, explicit timezone, actual local freshness <=6 hours (developer review default, not final cutover policy). Matching bytes/count do not prove transactionally consistent SQL snapshot or source authenticity. Actual read-only exporter and source proof remain RMS-owned.
- Restricted evidence.json: source, cutoff, observed_at (equals --as-of, <=6 hours for full mode), mappings {RMS ID: LS UUID}, destination [{uuid,rms_id}] with exact readback, customers_complete boolean. credit {RMS ID: {source_key,target_id,complete,unknown_effect,receipts:[{receipt_id,source_key,target_id,verified,signed_migration_amount}]}}. Receipt IDs must be unique across bundle; receipts must refer to same source/target. Complete is an independently supported observation, not a user toggle or authorization. Empty receipts do not establish absence unless actual complete prior-effect evidence exists. Signed receipt comparison is candidate migration liability reconciliation, not current spendable balance or authorized adjustment. Keep positive and negative differences separate; reconcile actual prior redemption and outstanding liability before any effect. history [{ref:[store,batch,transaction],customer,date,employee,pretax}] uses admitted exact composite keys, explicit boolean employee; history_complete and overlap_verified booleans require evidence. Existing unmatched history or old short keys block parity. Input is a proposed restricted evidence projection, not a new operational API or datastore.

## Rewards

rewards_preview accepts explicit tier thresholds and observed configured special/exclusion/override/legacy policy, no guessed live configuration. Historical source precedence special > exclusion > override > automatic, legacy fallback only with explicit approval and zero legacy/rolling spend. 90*24h UTC half-open RMS cutoff is a proposed rehearsal rule, not yet accepted calendar-day/timezone/eligibility policy. Full bundle intentionally reports BLOCK_ACTUAL_PROVIDER_AND_POLICY_PARITY until real Lightspeed history, actual settings and register behavior are verified. No direct customer field writes, history imports or receipt application.

## Verification

Native Python 3.13.5 58/58 fictional regression tests; three additional local CLI smoke checks (source-only without evidence, full fictional evidence with redacted aggregate, tampered export denied). No production data, network, SQL, register, provider receipt or actual authority tested. Exact source hashes verified against local Git blob hashes. Existing initial 14 tests retained. Use source-only for first fresh RMS rehearsal; supply actual independently admitted observations later. No application deployment. No PR139 replay. Rollback is simply not using this isolated branch; no runtime/DB state to restore.

## Dependencies

Coordinate RMS actual consistent export/manifest and voucher schema; Customer/Sales and Core complete current authorized customer/history/credit/gift-card read evidence; Rewards restricted actual mapping/settings/history/run aggregates; Admin actual policy, historical fallback and voucher expiry; Bot migration-first association; Operations OA-08/18 and cutover/backup. Actual customer creation, credit/gift card/history/discount writes and migration remain separately authorized only. Existing public shell remains disconnected; do not expose this restricted review bundle or its data through static route.
