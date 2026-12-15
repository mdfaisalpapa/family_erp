# Session Handoff — family_erp Reconciliation & Importer Fixes

- **Date:** 2026-12-14 / 2026-12-15
- **Site & App:** `family.local` in `/home/mdfaisal/frappe-bench`, app `family_erp` (`/home/mdfaisal/frappe-bench/apps/family_erp`)

## Current State
1. **Planned Transaction DocType & Migration:** Created `Planned Transaction` (`is_submittable: 0`, statuses `Planned`, `Paid`, `Skipped`) and moved future-dated JVs (`ACC-JV-2026-02587`, `02588`, `02589`) to `PT-2026-00003..00005`.
2. **Statement Importer (`email_statements.py` & `Statement Staged Row`):**
   - Added `orig_tx_type` to `Statement Staged Row`.
   - Fixed `Transfer` debit/credit sign reversal when `orig_tx_type == "Income"` (`is_inflow_transfer`).
   - Fixed same-day identical transaction deduplication via per-statement occurrence index in `_compute_row_hash` and `COUNT(*)` GL check in `_duplicate_reason`.
   - Migrated `family.local` and passed regression tests.
3. **Fund Flow (`get_fund_flow` in `api/portal.py`):** Includes all `Planned` transactions regardless of whether `due_date` is past (tagged `[Overdue]`, dated `today`) or future; verified via test.

## Pending Actions for Next Turn
- Clean up temporary `probe_*.py` and `fix_hdfc_*.py` files in `/home/mdfaisal/frappe-bench`.
- Stage, commit, and push changes in `/home/mdfaisal/frappe-bench/apps/family_erp`.
