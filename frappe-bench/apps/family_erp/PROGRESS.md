# family_erp Progress Log

## Completed (2026-12-14)
- Created the `Planned Transaction` DocType (`PT-.YYYY.-.#####`) and migrated future-dated Journal Entries (`ACC-JV-2026-02587`, `ACC-JV-2026-02588`, `ACC-JV-2026-02589`) into `PT-2026-00003`, `PT-2026-00004`, and `PT-2026-00005`.
- Added `orig_tx_type` to `Statement Staged Row` and patched `family_erp/tasks/email_statements.py` so Income-originated `Transfer` rows (such as `BPPY PYMT` credit card bill payments) debit the target account and credit the funding/bank account.
- Updated `_compute_row_hash` and `_duplicate_reason` in `family_erp/tasks/email_statements.py` with occurrence-aware hashing (`#occurrence`) and `COUNT(*)` GL entry comparison so identical same-day rows (such as repeated Gyftr SmartBuy purchases) are not falsely marked as duplicates.
- Ran `bench --site family.local migrate` and verified all statement importer fixes with regression tests (rolled back cleanly).
- Updated `get_fund_flow` in `family_erp/api/portal.py` to include all open `Planned Transaction` records (`status == "Planned"`) for the active company regardless of whether `due_date` is past (`[Overdue]`, anchored to `today`) or future, and verified with a test.

## Remaining / Next Steps
- Remove the 19 temporary `probe_*.py` and `fix_hdfc_*.py` scripts in `frappe-bench` (keeping `fix_db.py`).
- Review `git status` and commit/push changes in `frappe-bench/apps/family_erp`.
