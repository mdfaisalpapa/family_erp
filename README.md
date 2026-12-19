# Family ERP

Multi-company family accounting, reimbursements, savings goals, TNEB meter tracking, and rental property management built on **Frappe v16 / ERPNext v16** (inspired by Firefly III and Pico).

## Architecture

- **`/family` Portal (`family_erp/www/family/`)**: Responsive PWA backed by `portal.css` and `portal_extras.js`. Service Worker (`sw.js`) caches only public static assets (`/family/manifest.json`, `/family/icon.svg`) — never authenticated HTML or API data.
- **Modular APIs (`family_erp/api/`)**:
  - `portal.py` — core ledger, transactions, rules, budgets, recurring, and re-exports of domain modules (`family_erp.api.portal.*` routes remain stable).
  - `pending_inbox.py` — cross-log Pending Statements Inbox, bulk import/skip, re-run rules, and Transfer Pair / JE matching.
  - `leases.py` — `Lease Agreement` & `Tenant Monthly Bill` CRUD, shared TNEB meter splitting (`Individual`, `Sub-meter`, `Equal Split`, `Percentage`), and `Mark Rent Paid` (`Payment Entry`).
  - `savings.py` — `Family Savings Goal` (Piggy Banks) with live Bank/Cash available balances.
  - `insights.py` — Upcoming Due widget, 12-month Net Worth & Savings Rate trend, Smart Budget suggestions, and `Ctrl+K` Command Palette index.
  - `amazon.py` / `tneb.py` — Tampermonkey sync endpoints (role & company locked).
- **Statement Parsers (`family_erp/tasks/parsers/`)**:
  - `indian_banks.py` — HDFC CC, SBI CC, AU CC, Kotak CC, HDFC Bank, Canara Bank PDF parsers.
  - `gyftr.py` — GyFTR gift-card / voucher order email parser (`gifts@gyftr.com`).

## Permissions & Roles

- **`Family Viewer`**: Read-only portal user locked to a single `Company` (`User Permission`, `apply_to_all_doctypes = 1`).
- **`Family Portal User`**: Read + portal write access locked to a single `Company`.
- **`Property Manager`**: Cross-company access **only** to `Property`, `Lease Agreement`, `Tenant Monthly Bill`, and `TNEB Meter Reading` via scoped `User Permission` rows (`applicable_for`). Accounting doctypes remain strictly locked to the user's primary company.
  - Grant to a user:
    ```bash
    bench --site family.local execute family_erp.setup.permissions.grant_cross_company_property_access --args '["user@example.com"]'
    ```
  - New companies automatically grant the 4 scoped rows to enabled `Property Manager` users via `Company.after_insert`.

## Statement Email Forwarders

Configure trusted outer senders under **Family Accounting Settings → Statement Forwarders** (per company). Because Gmail auto-forwarding preserves the original bank `From:` header, include both family Gmail forwarders and direct bank statement senders (e.g. `canarabank@canarabank.com`, `statements@sbicard.com`, `hdfcbanksmartstatement@hdfcbank.bank.in`, `gifts@gyftr.com`).

## Shared TNEB Meters Across Multiple Portions

When one TNEB service number serves multiple portions/tenants on a `Property`, create one `Lease Agreement` per portion with:
- **Portion / Unit** (e.g., `Ground Floor`, `1st Floor`)
- **TNEB Service No** (same `service_no` on each lease sharing the meter)
- **EB Split Mode**:
  - `Sub-meter` (recommended): Tenant pays `(curr - prev) × eb_rate_per_unit`; main meter bill is shown for owner reconciliation.
  - `Equal Split`: Divides the main meter bill equally among active leases sharing that `service_no`.
  - `Percentage`: Splits by `EB Share %` (warns if active shares don't sum to `100%`).
  - `Individual`: Full meter bill belongs to a single tenant.

## Userscripts

- `family_erp/scripts/amazon_pay_sync.user.js`
- `family_erp/scripts/tneb_sync.user.js` (also downloadable from `/api/method/family_erp.api.portal.download_tneb_userscript`)

## Installation

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch version-16
bench install-app family_erp
```

## License

MIT
