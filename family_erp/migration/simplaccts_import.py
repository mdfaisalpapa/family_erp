# Copyright (c) 2027, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Dry-run-first importer for legacy PHPRunner `simplaccts` (`kiteindi_simplaccount`) history.

Filters strictly to:
  - Primary owner (`OwnerID == 2`, `mdfaisalpapa`) — eliminates 100% of cross-user shadow mirrors
  - `DATE(transaction_date) <= cutoff_date` (default `2025-12-31`) — excludes 2026–2037 future rows

Usage (inside `bench --site family.archive execute`):
    # 1. Dry run (no DB writes):
    bench --site family.local execute family_erp.migration.simplaccts_import.run_import \
        --kwargs '{"json_path": "/path/to/simplaccts_export.json", "dry_run": true}'

    # 2. Compare simplaccts 2025-12-31 closing balances vs Firefly Opening Entries (read-only):
    bench --site family.local execute family_erp.migration.simplaccts_import.compare_with_openings \
        --kwargs '{"json_path": "/path/to/simplaccts_export.json"}'

    # 3. Live import into family.archive first, verify closing balances match Firefly:
    bench --site family.archive execute family_erp.migration.simplaccts_import.run_import \
        --kwargs '{"json_path": "/path/to/simplaccts_export.json", "dry_run": false, "create_missing": true}'
"""

import html
import json
import re
from collections import Counter, defaultdict

import frappe
from frappe.utils import flt, getdate

PRIMARY_OWNER_ID = "2"
DEFAULT_CUTOFF = "2025-12-31"

# Map simplaccts account_type_id -> (ERPNext root_type, parent_account suffix)
_TYPE_TO_PARENT = {
	"BK": ("Asset", "Bank Accounts"),
	"CH": ("Asset", "Cash In Hand"),
	"WL": ("Asset", "Wallets & Vouchers"),
	"ES": ("Asset", "Investments"),
	"MF": ("Asset", "Investments"),
	"LB": ("Asset", "Fixed Assets"),
	"RV": ("Asset", "Family Receivables"),
	"CC": ("Liability", "Credit Cards"),
	"LL": ("Liability", "Loans & Mortgages"),
	"LS": ("Liability", "Loans & Mortgages"),
	"PA": ("Liability", "Current Liabilities"),
}

# Explicit mapping for legacy account IDs -> ERPNext Account base name (suffix ` - <abbr>` auto-appended if needed)
DEFAULT_ACCOUNT_MAP = {
	# --- Active & existing ERPNext Bank Accounts ---
	"2": "Bank - HDFC Saba - FH",
	"13": "Bank - SBI Faisal - FH",
	"41": "Bank - HDFC Ibbu - FH",
	"56": "Bank - Dummy - FH",
	"119": "Bank - HDFC Faisal - FH",
	"122": "Bank - RBL - FH",
	"123": "Bank - Kotak - FH",
	"152": "Bank - HDFC Umar - FH",
	"156": "Bank - HDFC Yunus - FH",
	"157": "Bank - Indie - FH",
	"163": "Bank - SBI Saba - FH",
	"174": "Bank - Fi Money Faisal - FH",
	"177": "Bank - Fi Money Saba - FH",
	"187": "Bank - SBI Ibbu - FH",
	"188": "Bank - Canara Faisal - FH",
	"189": "Bank - Canara Ibbu - FH",
	"193": "Bank - Union Bank of India - FH",
	# --- Active & existing Cash ---
	"1": "Cash - Faisal - FH",
	"3": "Cash - Saba - FH",
	"40": "Cash - Ramesh - FH",
	"99": "Cash - with Kids - FH",
	"149": "Cash - with Kids - FH",
	"150": "Cash - with Kids - FH",
	"110": "Cash - Almirah - FH",
	"124": "Cash - FH",
	# --- Active & existing Wallets & Vouchers ---
	"5": "Amazon Pay - Faisal - FH",
	"9": "Wallet - Payzapp Faisal - FH",
	"92": "Big Basket : Faisal - FH",
	"102": "Amazon Pay - Saba - FH",
	"111": "Amazon Pay - Saba Ammi - FH",
	"120": "Amazon Pay - A. Raasheeda Fathima - FH",
	"125": "Swiggy : Saba - FH",
	"126": "Amazon Voucher - A. Raasheeda Fathima - FH",
	"127": "Reward Points - HDFC Infinia - FH",
	"128": "Gyftr Vouchers - FH",
	"132": "Flipkart : Faisal - FH",
	"134": "Myntra : Saba Ammi - FH",
	"139": "Big Basket : Saba - FH",
	"146": "Zomato : Saba - FH",
	"155": "Amazon Voucher - Faisal - FH",
	"184": "Amazon Voucher - Saba - FH",
	# --- Active & existing Receivables ---
	"69": "Due from Farida Begum - FH",
	"71": "Due from Ikram Mohammed Shah - FH",
	"73": "Due from Saad Adil Shah - FH",
	"77": "Due from Saira Banu - FH",
	"116": "Due from Sakina Sadiqa - FH",
	"197": "Receivable - Maid Loan - FH",
	# --- Active & existing Properties ---
	"33": "Property - Ambattur - FH",
	"34": "Property - Paratipattu - FH",
	"35": "Property - Tambaram - FH",
	"48": "Property - TAISHA - FH",
	# --- Active & existing Investments ---
	"21": "Investment - Faisal MFs - FH",
	"22": "Investment - Saba MF (Groww) - FH",
	"61": "Investment - Saba MF (Groww) - FH",  # Saba Karvy MF merged into Groww in Firefly
	"23": "Investment - Faisal Demat - FH",
	"24": "Investment - Saba Reliance Money - FH",
	"58": "Investment - Provident Fund - FH",
	"93": "Investment - Faisal Groww - FH",
	"97": "Investment - Saba Gold Coins - FH",
	"151": "Investment - Faisal Karvy - FH",
	# --- Active & existing Credit Cards ---
	"19": "Credit Card - Axis Airtel - FH",
	"25": "Credit Card - Hdfc Infinia - FH",
	"27": "ICICI AMAZON PAY - FH",
	"28": "ICICI Rubyx Card - FH",
	"36": "Credit Card - SBI Simply Click - FH",
	"37": "Credit Card - Standard Charted - FH",
	"107": "Credit Card - SBI CB - FH",
	"121": "Credit Card - Axis MyZone - FH",
	"135": "Credit Card - HDFC TATA Neu - FH",
	"158": "Credit Card - DBS Spark - FH",
	"159": "HDFC RUPAY UPI - FH",
	"176": "Credit Card - HDFC Pixel Play - FH",
	# --- Active & existing Loans ---
	"31": "Loan - SBI Home Paratipattu - FH",
	"103": "Loan - Saba Abba - FH",
	"167": "Loan - SBI Home Loan - TAISHA - FH",
	"182": "Security Deposit Advance From Tenants - FH",
	"183": "Loan - Farida Begum - Asset - FH",
	"192": "Loan - Canara Bank Educational - FH",
	"194": "Security Deposit Advance From Tenants - FH",
}

# Explicit mapping for all 68 used legacy category IDs -> ERPNext Account
DEFAULT_CATEGORY_MAP = {
	"1": "Family & Personal - FH" if False else "Home Needs - FH",  # Monthly Expenses
	"2": "Railway Salary - FH",  # SALARY
	"3": "Eating Out - FH",  # Eating Out
	"4": "Dividend Income - FH",  # DIVIDEND
	"5": "Cashback - FH",  # GIFT VOUCHER (income)
	"6": "Groceries - FH",  # GROCERIES
	"7": "Interest Expense - FH",  # INTEREST (expense)
	"8": "Cashback - FH",  # CASHBACK
	"9": "Rental Income - FH",  # RENT
	"10": "LPG Gas - FH",  # LPG GAS
	"11": "Gifts Given - FH",  # GIFTS OUT
	"12": "Uncategorized Expense - FH",  # ADJUSTMENT (reclassified off Equity into P&L)
	"13": "Mobile - FH",  # MOBILE BILL
	"14": "Education Expenses - FH",  # EDUCATION
	"15": "Self Care - Faisal - FH",  # PERSONAL CARE
	"16": "Groceries - FH",  # NON VEG
	"17": "Clothes - FH",  # CLOTHING
	"18": "Cycle Repair - FH",  # CYCLE EXPENSES
	"19": "Purchases - FH",  # TOYS
	"20": "Rental Income - FH",  # SABA RENT
	"21": "Bank Charges - FH",  # BANK CHARGES
	"22": "Opening Net Worth - FH",  # OPENING BALANCE (income)
	"23": "Opening Net Worth - FH",  # OPENING BALANCE (expense)
	"24": "Subscription - FH",  # SUBSCRIPTIONS
	"25": "Investment Income / Expense - FH",  # INVESTMENT INCOME
	"26": "Rental Income - FH",  # PROPERTY INCOME
	"27": "Gifts Received - FH",  # GIFTS (income)
	"28": "Bank Charges - FH",  # FINANCE CHARGES
	"29": "Purchases - FH",  # PURCHASES
	"30": "Investment Revaluation - FH",  # NOTIONAL LOSS
	"31": "Investment Revaluation - FH",  # NOTIONAL GAIN
	"32": "Maruti Alto - FH",  # PETROL
	"33": "Uncategorized Expense - FH",  # TEST
	"34": "Taxes - FH",  # Income Tax
	"35": "Interest Income - FH",  # Interest (income)
	"36": "Medicine - FH",  # Medical Expenses
	"37": "Maruti Alto - FH",  # Car Expenses
	"38": "Ibbu Pocket Money - FH",  # IBBU CASH (income)
	"39": "Cash - with Kids - FH",  # UMAR CASH (income)
	"40": "Cash - with Kids - FH",  # YUNUS CASH (income)
	"41": "Groceries - FH",  # Fruits & Vegitables
	"42": "Miscellaneous Expenses - FH",  # For Others
	"43": "Uncategorized Expense - FH",  # Cat
	"44": "Railway Salary - FH",  # Visiting Faculty
	"45": "Investment Income / Expense - FH",  # Capital Gain - No Tax
	"47": "Home Needs - FH",  # TAMBARAM HOME IMPROVEMENT
	"48": "Travel Expenses - FH",  # Transport
	"50": "Ibbu Pocket Money - FH",  # Ibbu cash
	"51": "Miscellaneous Expenses - FH",  # Umar cash
	"52": "Miscellaneous Expenses - FH",  # Yunus cash
	"94": "Zakaath - FH",  # ZAKAAT
	"95": "Sadaqa - FH",  # Charity
	"96": "Equipment Repairs - FH",  # Repairs
	"97": "Investment Income / Expense - FH",  # SHORT TERM CAPITAL GAIN
	"98": "Travel Expenses - FH",  # Travel
	"99": "Insurance - FH",  # Insurance premium
	"100": "Sightseeing - FH",  # Sightseeing
	"101": "Taxes - FH",  # INCOME TAX REFUND
	"105": "Taxes - FH",  # PROPERTY TAX
	"106": "Utility Expenses - FH",  # WATER TAX
	"107": "Taxes - FH",  # TAX
	"110": "Entertainment Expenses - FH",  # Entertainment
	"111": "Reward Points Earned - FH",  # REWARD POINTS
	"125": "TADK Salary - FH",  # TADK Salary
	"126": "Miscellaneous Expenses - FH",  # TADK Expenses
	"128": "Legal Expenses - FH",  # LEGAL EXPENSES
	"130": "Education Expenses - FH",  # IBBU IIITH EXPENSES
	"NULL": "Uncategorized Expense - FH",
	"": "Uncategorized Expense - FH",
}


# Explicit per-transaction account overrides for named legacy ADJUSTMENT entries (legacy_id -> ERPNext target account)
TX_CATEGORY_OVERRIDES = {
	"7875": "Reward Points Passed - FH",  # Reward points Adjusted (7,350)
	"7956": "Interest Expense - FH",  # Legacy Credit card EMI (4,586.83)
	"16643": "Gifts Given - FH",  # VENKAT FAREWELL (1,979)
	"11933": "Gifts Given - FH",  # IRAS BDAY Celebrations (989)
	"19652": "Write Off - FH",  # Due from Others - ADJUSTED 2000 (2,000)
	"22720": "Write Off - FH",  # Eat Sure - Seems to be expired (1,250)
	"19270": "Utility Expenses - FH",  # WRONG PAYMENT TO TNEB (926)
}


def _clean_desc(text, max_len=240):
	raw = html.unescape(str(text or ""))
	raw = re.sub(r"<[^>]+>", " ", raw)
	raw = re.sub(r"\s+", " ", raw).strip()
	return raw[:max_len]


def _sanitize_acct_name(raw_name):
	name = re.sub(r"\[uid:[^\]]+\]", "", str(raw_name or "")).strip()
	name = re.sub(r"\s+", " ", name)
	name = name.replace(" - ", " ").replace("/", " ")
	name = re.sub(r"[^A-Za-z0-9 &().,_-]+", "", name).strip()
	return (name[:80] or "Legacy Account").strip()


def _norm(s):
	s = str(s or "").lower().strip()
	s = re.sub(r"\s*-\s*fh$", "", s)
	s = re.sub(r"[^a-z0-9]+", " ", s)
	return re.sub(r"\s+", " ", s).strip()


def _build_erp_account_index(company):
	rows = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0},
		fields=["name", "account_name", "root_type", "account_type", "parent_account", "disabled"],
	)
	by_name = {r.name: r for r in rows}
	by_norm = {}
	for r in rows:
		by_norm[_norm(r.account_name)] = r
		by_norm[_norm(r.name)] = r
	return rows, by_name, by_norm


def _get_company_abbr(company):
	return frappe.db.get_value("Company", company, "abbr") or "FH"


def _parent_for_legacy(company, legacy_acct, abbr):
	t = str(legacy_acct.get("account_type_id") or "").upper()
	root_type, group_base = _TYPE_TO_PARENT.get(t, ("Asset", "Current Assets"))
	candidate = f"{group_base} - {abbr}"
	if frappe.db.exists("Account", candidate):
		return root_type, candidate
	fallback = f"Current Assets - {abbr}" if root_type == "Asset" else f"Current Liabilities - {abbr}"
	return root_type, fallback


def _resolve_mapped_name(mapped, company, by_name, abbr):
	if not mapped:
		return None
	if mapped in by_name:
		return mapped
	# Adapt - FH suffix if target company uses a different abbr
	if mapped.endswith(" - FH") and abbr != "FH":
		alt = mapped[:-5] + f" - {abbr}"
		if alt in by_name:
			return alt
	return None


def _ensure_legacy_account(company, legacy_acct, abbr, by_name):
	raw = legacy_acct.get("account_name") or f"Account {legacy_acct.get('id')}"
	base = f"Legacy - {_sanitize_acct_name(raw)}"
	full = f"{base} - {abbr}"
	if full in by_name or frappe.db.exists("Account", full):
		return full
	root_type, parent_account = _parent_for_legacy(company, legacy_acct, abbr)
	doc = frappe.new_doc("Account")
	doc.account_name = base
	doc.company = company
	doc.parent_account = parent_account
	doc.root_type = root_type
	doc.is_group = 0
	doc.disabled = 0
	if parent_account.startswith("Bank Accounts"):
		doc.account_type = "Bank"
	elif parent_account.startswith("Cash In Hand"):
		doc.account_type = "Cash"
	doc.flags.ignore_permissions = True
	doc.insert()
	by_name[doc.name] = frappe._dict(
		name=doc.name, account_name=doc.account_name, root_type=doc.root_type, disabled=0
	)
	return doc.name


def load_dump(json_path):
	with open(json_path, "r", encoding="utf-8") as fh:
		return json.load(fh)


def _plan_transactions(
	data,
	company,
	cutoff_date=DEFAULT_CUTOFF,
	owner_id=PRIMARY_OWNER_ID,
	account_overrides=None,
	category_overrides=None,
	create_missing=False,
	dry_run=True,
	limit=None,
):
	accts_by_id = {str(a["id"]): a for a in (data.get("account_list") or [])}
	cats_by_id = {str(c["id"]): c for c in (data.get("categories") or [])}
	txs = data.get("transactions") or []

	abbr = _get_company_abbr(company)
	cutoff = getdate(cutoff_date)
	_, by_name, by_norm = _build_erp_account_index(company)

	acct_ov = dict(DEFAULT_ACCOUNT_MAP)
	if account_overrides:
		acct_ov.update({str(k): v for k, v in account_overrides.items()})

	cat_ov = dict(DEFAULT_CATEGORY_MAP)
	if category_overrides:
		cat_ov.update({str(k): v for k, v in category_overrides.items()})

	acct_map = {}
	planned_legacy_accts = set()
	cat_map = {}

	for aid, a in accts_by_id.items():
		if str(a.get("OwnerID") or "") != str(owner_id):
			continue
		if aid in acct_ov:
			target = _resolve_mapped_name(acct_ov[aid], company, by_name, abbr)
			if target:
				acct_map[aid] = target
				continue
		# Exact normalized match fallback
		nk = _norm(a.get("account_name"))
		if nk in by_norm:
			acct_map[aid] = by_norm[nk].name
		elif create_missing and not dry_run:
			acct_map[aid] = _ensure_legacy_account(company, a, abbr, by_name)
		else:
			planned_legacy_accts.add(aid)

	for cid, c in cats_by_id.items():
		if cid in cat_ov:
			target = _resolve_mapped_name(cat_ov[cid], company, by_name, abbr)
			if target:
				cat_map[cid] = target
				continue
		if str(c.get("OwnerID") or "") not in (str(owner_id), "", "None", "NULL"):
			continue
		nk = _norm(c.get("category_name"))
		if nk in by_norm:
			cat_map[cid] = by_norm[nk].name

	# Also resolve blank/NULL category
	null_cat = _resolve_mapped_name(cat_ov.get("NULL"), company, by_name, abbr)
	if null_cat:
		cat_map["NULL"] = null_cat
		cat_map[""] = null_cat

	stats = Counter()
	closing_deltas = defaultdict(float)
	by_year = Counter()
	unmapped_accts = Counter()
	unmapped_cats = Counter()
	created_legacy = []
	plan = []

	def _resolve_acct(aid):
		if aid in acct_map:
			return acct_map[aid]
		a = accts_by_id.get(aid)
		if not a:
			return None
		if create_missing:
			if dry_run:
				virtual = f"Legacy - {_sanitize_acct_name(a.get('account_name'))} - {abbr}"
				acct_map[aid] = virtual
				created_legacy.append(virtual)
				return virtual
			real = _ensure_legacy_account(company, a, abbr, by_name)
			acct_map[aid] = real
			created_legacy.append(real)
			return real
		return None

	for tx in txs:
		if str(tx.get("OwnerID") or "") != str(owner_id):
			stats["skip_non_primary_owner"] += 1
			continue
		dt_raw = str(tx.get("transaction_date") or "")[:10]
		if not dt_raw or dt_raw == "NULL":
			stats["skip_bad_date"] += 1
			continue
		try:
			dt = getdate(dt_raw)
		except Exception:
			stats["skip_bad_date"] += 1
			continue
		if dt > cutoff:
			stats["skip_after_cutoff"] += 1
			continue

		amt = round(flt(tx.get("transaction_amount")), 2)
		if amt == 0:
			stats["skip_zero_amt"] += 1
			continue
		is_negative = amt < 0
		if is_negative:
			amt = abs(amt)
			stats["negative_reversals"] += 1

		tx_type = str(tx.get("transaction_type") or "").strip().upper()
		from_id = str(tx.get("transaction_from_account") or "")
		to_id = str(tx.get("transaction_to_account") or "")
		cat_id = str(tx.get("transaction_category_id") or "")

		tx_id = str(tx.get("id") or "")
		if tx_type == "E":
			src_erp = _resolve_acct(from_id)
			dst_erp = _resolve_mapped_name(TX_CATEGORY_OVERRIDES.get(tx_id), company, by_name, abbr) or cat_map.get(cat_id)
			if not src_erp:
				unmapped_accts[f"{from_id}:{accts_by_id.get(from_id, {}).get('account_name', '?')}"] += 1
			if not dst_erp:
				unmapped_cats[f"{cat_id}:{cats_by_id.get(cat_id, {}).get('category_name', '?')}"] += 1
		elif tx_type == "I":
			src_erp = cat_map.get(cat_id)
			dst_erp = _resolve_acct(from_id) or _resolve_acct(to_id)
			if not src_erp:
				unmapped_cats[f"{cat_id}:{cats_by_id.get(cat_id, {}).get('category_name', '?')}"] += 1
			if not dst_erp:
				unmapped_accts[f"{from_id}:{accts_by_id.get(from_id, {}).get('account_name', '?')}"] += 1
		elif tx_type == "T":
			src_erp = _resolve_acct(from_id)
			dst_erp = _resolve_acct(to_id)
			if not src_erp:
				unmapped_accts[f"{from_id}:{accts_by_id.get(from_id, {}).get('account_name', '?')}"] += 1
			if not dst_erp:
				unmapped_accts[f"{to_id}:{accts_by_id.get(to_id, {}).get('account_name', '?')}"] += 1
		else:
			stats["skip_unknown_type"] += 1
			continue

		if not src_erp or not dst_erp:
			stats["unmapped"] += 1
			continue
		if src_erp == dst_erp:
			stats["skip_self_transfer"] += 1
			continue

		if is_negative:
			src_erp, dst_erp = dst_erp, src_erp

		stats["eligible"] += 1
		by_year[str(dt.year)] += 1
		closing_deltas[dst_erp] = round(closing_deltas[dst_erp] + amt, 2)
		closing_deltas[src_erp] = round(closing_deltas[src_erp] - amt, 2)
		plan.append({
			"legacy_id": str(tx["id"]),
			"posting_date": str(dt),
			"tx_type": tx_type,
			"amount": amt,
			"src": src_erp,
			"dst": dst_erp,
			"description": _clean_desc(tx.get("transaction_description")),
		})
		if limit and len(plan) >= int(limit):
			break

	return {
		"stats": dict(stats),
		"by_year": dict(sorted(by_year.items())),
		"closing_deltas": dict(closing_deltas),
		"mapped_accounts": len(acct_map),
		"created_legacy_accounts": sorted(set(created_legacy)),
		"unmapped_accounts": unmapped_accts.most_common(50),
		"mapped_categories": len(cat_map),
		"unmapped_categories": unmapped_cats.most_common(50),
		"plan": plan,
		"by_name": by_name,
	}


def compare_with_openings(json_path, company="Faisal Household", cutoff_date=DEFAULT_CUTOFF):
	"""Read-only comparison of simplaccts 2025-12-31 closing balances vs ERP Opening Entries."""
	data = load_dump(json_path)
	p = _plan_transactions(
		data, company=company, cutoff_date=cutoff_date, create_missing=True, dry_run=True
	)
	closing = p["closing_deltas"]

	openings = frappe.db.sql(
		"""
		SELECT a.account, SUM(a.debit - a.credit) AS net_bal, MIN(j.posting_date) AS dt
		FROM `tabJournal Entry` j
		JOIN `tabJournal Entry Account` a ON a.parent = j.name
		WHERE j.company = %s AND j.docstatus = 1 AND j.voucher_type = 'Opening Entry'
		  AND a.account NOT IN ('Temporary Opening - FH', 'Opening Net Worth - FH')
		  AND a.account NOT LIKE 'Initial balance for %%'
		GROUP BY a.account
		ORDER BY a.account
		""",
		(company,),
		as_dict=True,
	)

	rows = []
	exact_matches = 0
	for op in openings:
		erp_bal = round(flt(op.net_bal), 2)
		leg_bal = round(flt(closing.get(op.account, 0.0)), 2)
		diff = round(leg_bal - erp_bal, 2)
		if abs(diff) <= 1.0:
			exact_matches += 1
		rows.append({
			"account": op.account,
			"opening_date": str(op.dt),
			"firefly_opening": erp_bal,
			"simplaccts_closing": leg_bal,
			"diff": diff,
		})

	return {
		"eligible_txs": p["stats"].get("eligible", 0),
		"unmapped_accounts": len(p["unmapped_accounts"]),
		"unmapped_categories": len(p["unmapped_categories"]),
		"compared_accounts": len(rows),
		"exact_matches_within_1_inr": exact_matches,
		"comparison": sorted(rows, key=lambda r: abs(r["diff"]), reverse=True),
	}


def _ensure_fiscal_years(plan, company):
	"""Create missing April-March Fiscal Year records covering all posting dates in plan."""
	needed = set()
	for item in plan:
		dt = getdate(item["posting_date"])
		start_yr = dt.year if dt.month >= 4 else dt.year - 1
		needed.add(start_yr)
	for sy in sorted(needed):
		fy_name = f"{sy}-{sy + 1}"
		if frappe.db.exists("Fiscal Year", fy_name):
			continue
		fy = frappe.new_doc("Fiscal Year")
		fy.year = fy_name
		fy.year_start_date = f"{sy}-04-01"
		fy.year_end_date = f"{sy + 1}-03-31"
		fy.flags.ignore_permissions = True
		fy.insert()
	frappe.db.commit()


def run_import(
	json_path,
	company="Faisal Household",
	cutoff_date=DEFAULT_CUTOFF,
	owner_id=PRIMARY_OWNER_ID,
	account_overrides=None,
	category_overrides=None,
	create_missing=True,
	dry_run=True,
	limit=None,
):
	"""Dry-run or execute idempotent import of legacy simplaccts transactions into `company`."""
	data = load_dump(json_path)
	p = _plan_transactions(
		data,
		company=company,
		cutoff_date=cutoff_date,
		owner_id=owner_id,
		account_overrides=account_overrides,
		category_overrides=category_overrides,
		create_missing=create_missing,
		dry_run=dry_run,
		limit=limit,
	)

	result = {
		"dry_run": bool(dry_run),
		"company": company,
		"cutoff_date": str(cutoff_date),
		"stats": p["stats"],
		"by_year": p["by_year"],
		"mapped_accounts": p["mapped_accounts"],
		"created_legacy_accounts_count": len(p["created_legacy_accounts"]),
		"unmapped_accounts": p["unmapped_accounts"],
		"mapped_categories": p["mapped_categories"],
		"unmapped_categories": p["unmapped_categories"],
		"imported": 0,
		"already_exists": 0,
	}

	if dry_run:
		return result

	_ensure_fiscal_years(p["plan"], company)

	# Temporarily enable any disabled accounts referenced in the plan
	referenced = {item["src"] for item in p["plan"]} | {item["dst"] for item in p["plan"]}
	re_disable = []
	for acc in sorted(referenced):
		row = p["by_name"].get(acc)
		if row and int(row.get("disabled") or 0) == 1:
			frappe.db.set_value("Account", acc, "disabled", 0, update_modified=False)
			re_disable.append(acc)
	frappe.db.commit()

	total = len(p["plan"])
	try:
		for idx, item in enumerate(p["plan"], 1):
			ref = f"SIMPLACCTS-{item['legacy_id']}"
			if frappe.db.exists("Journal Entry", {"company": company, "cheque_no": ref, "docstatus": ["!=", 2]}):
				result["already_exists"] += 1
				continue
			je = frappe.new_doc("Journal Entry")
			je.voucher_type = "Journal Entry"
			je.company = company
			je.posting_date = item["posting_date"]
			je.cheque_no = ref
			je.cheque_date = item["posting_date"]
			je.user_remark = item["description"] or f"Legacy simplaccts #{item['legacy_id']} ({item['tx_type']})"
			je.append("accounts", {"account": item["dst"], "debit_in_account_currency": item["amount"], "credit_in_account_currency": 0})
			je.append("accounts", {"account": item["src"], "debit_in_account_currency": 0, "credit_in_account_currency": item["amount"]})
			je.flags.ignore_permissions = True
			je.insert()
			je.submit()
			result["imported"] += 1
			if result["imported"] % 500 == 0:
				frappe.db.commit()
				print(f"[simplaccts_import] {idx}/{total} processed, {result['imported']} imported, {result['already_exists']} skipped", flush=True)
	finally:
		for acc in re_disable:
			frappe.db.set_value("Account", acc, "disabled", 1, update_modified=False)
		frappe.db.commit()

	return result
