# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import ipaddress
import json
import re
import socket
import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import add_days, cint, flt, get_first_day, get_last_day, getdate, nowdate, today
from family_erp.api.portal_common import (
	classify_account_group as _classify_account_group,
	escape_like as _escape_like,
	is_clearing_account_name as _is_clearing_account_name,
	is_liquid_account as _is_liquid_account,
	normalize_tx_type as _normalize_tx_type,
	parse_csv_list as _parse_csv_list,
	resolve_portal_company as _resolve_portal_company,
	validate_account_belongs_to as _validate_account_belongs_to,
)


CREDIT_CARD_SQL = "(acc.account_name LIKE 'Credit Card%%' OR acc.parent_account LIKE '%%Credit Card%%')"


_REFUND_OF_RE = re.compile(r"\[Refund of:\s*([A-Za-z0-9._-]+)\]", re.IGNORECASE)
_FIREFLY_PREFIX_RE = re.compile(r"^\s*\[Firefly\s*#?\d+\]\s*", re.IGNORECASE)
_CAT_TAGS_SUFFIX_RE = re.compile(r"\s*\|\s*Cat:.*$", re.IGNORECASE)


def _extract_refund_of_voucher(text):
	if not text:
		return ""
	m = _REFUND_OF_RE.search(str(text))
	return m.group(1).strip() if m else ""


def _strip_refund_of_marker(text):
	if not text:
		return ""
	return re.sub(r"\s*\[Refund of:\s*[A-Za-z0-9._-]+\]\s*", " ", str(text), flags=re.IGNORECASE).strip()


def _normalize_narration_for_match(text):
	s = _strip_refund_of_marker(text or "")
	s = _FIREFLY_PREFIX_RE.sub("", s)
	s = _CAT_TAGS_SUFFIX_RE.sub("", s)
	s = re.sub(r"\[Ref[^\]]*\]", " ", s, flags=re.IGNORECASE)
	s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
	return re.sub(r"\s+", " ", s).strip()


_ID_TOKEN_RE = re.compile(r"\b\d[\d-]{6,}\d\b")
_BRACKET_PROP_RE = re.compile(r"\[([^\[\]|]+)(?:\|[^\]]*)?\]")
_FIREFLY_TAGS_RE = re.compile(r"\|\s*Tags:\s*([^|]+)", re.IGNORECASE)

_PROPERTY_EXP_PATTERNS = (
	(re.compile(r"\bmunicipal\s+tax\b", re.IGNORECASE), "Municipal Tax"),
	(re.compile(r"\bwater\s+tax\b|\bcmwssb\b|\bmetro\s+water\b|\bwater\s+(?:bill|charges?|supply)\b", re.IGNORECASE), "Water Tax"),
	(re.compile(r"\bproperty\s+tax\b|\bprop\.?\s+tax\b", re.IGNORECASE), "Property Tax"),
	(re.compile(r"\btneb\b|\btnpdcl\b|\belectricity\b|\beb\s+(?:bill|charges?)\b", re.IGNORECASE), "TNEB"),
	(re.compile(r"\bmaintenance\b|\bcam\b|\bassociation\b", re.IGNORECASE), "Maintenance"),
	(re.compile(r"\brepairs?\b|\bplumbing\b|\belectrical\b|\bpainting\b|\bextra\s+work\b", re.IGNORECASE), "Repairs"),
	(re.compile(r"\barrear\s+rent\b|\brent\b", re.IGNORECASE), "Rent"),
	(re.compile(r"\binsurance\b", re.IGNORECASE), "Insurance"),
	(re.compile(r"\b(?:taxes?|tax)\b", re.IGNORECASE), "Tax"),
)


def _get_property_match_index(company=None, companies=None):
	cc_map = {}
	name_map = {}
	id_map = {}
	if companies:
		clean_cos = [c for c in companies if c]
		prop_filters = {"owner_company": ["in", clean_cos]} if clean_cos else {}
	elif company:
		prop_filters = {"owner_company": company}
	else:
		prop_filters = {}
	try:
		props = frappe.get_all(
			"Property",
			filters=prop_filters,
			fields=[
				"name",
				"property_name",
				"cost_center",
				"eb_consumer_no",
				"water_consumer_no",
				"property_tax_assessment_no",
				"water_tax_assessment_no",
			],
			limit_page_length=200,
		)
	except Exception:
		return {"cc_map": cc_map, "name_map": name_map, "id_map": id_map}

	def _register_ids(raw_val, prop_label):
		if not raw_val:
			return
		for tok in re.split(r"[,;/\s]+", str(raw_val)):
			digits = re.sub(r"\D", "", tok)
			if len(digits) >= 8:
				id_map.setdefault(digits, prop_label)

	for p in props:
		label = (p.get("property_name") or p.get("name") or "").strip()
		if not label:
			continue
		name_map[label.lower()] = label
		if p.get("name"):
			name_map[str(p.get("name")).strip().lower()] = label
		if p.get("cost_center"):
			cc_map[str(p.get("cost_center")).strip()] = label
		for f_key in ("eb_consumer_no", "water_consumer_no", "property_tax_assessment_no", "water_tax_assessment_no"):
			_register_ids(p.get(f_key), label)

	try:
		prop_names = [str(p.get("name") or "").strip() for p in props if p.get("name")]
		if prop_names:
			eb_rows = frappe.get_all(
				"Property EB Service",
				filters={"parent": ["in", prop_names]},
				fields=["parent", "service_no"],
				limit_page_length=500,
			)
			for er in eb_rows:
				parent_key = str(er.get("parent") or "").strip().lower()
				label = name_map.get(parent_key)
				if label:
					_register_ids(er.get("service_no"), label)
	except Exception:
		pass

	return {"cc_map": cc_map, "name_map": name_map, "id_map": id_map}


def _detect_property_name(jea_rows, desc_text, tags_list, prop_idx):
	if not prop_idx:
		return ""
	cc_map = prop_idx.get("cc_map") or {}
	id_map = prop_idx.get("id_map") or {}
	name_map = prop_idx.get("name_map") or {}

	# 1. Exact Cost Center match on JE lines
	for r in jea_rows or ():
		cc = str(r.get("cost_center") or "").strip() if hasattr(r, "get") else ""
		if cc and cc in cc_map:
			return cc_map[cc]

	# 2. Assessment / TNEB / Water consumer ID match inside narration
	if desc_text and id_map:
		for tok in _ID_TOKEN_RE.findall(str(desc_text)):
			digits = re.sub(r"\D", "", tok)
			if digits in id_map:
				return id_map[digits]

	# 3. Exact tag or bracket token match (e.g. [PC ST1 | TNEB: ...] or | Tags: ...,Elements,...)
	if name_map:
		candidates = [str(t or "").strip().lower() for t in (tags_list or ()) if t]
		if desc_text:
			for bm in _BRACKET_PROP_RE.findall(str(desc_text)):
				candidates.append(bm.strip().lower())
			for tm in _FIREFLY_TAGS_RE.findall(str(desc_text)):
				for part in tm.split(","):
					candidates.append(part.strip().lower())
		for cand in candidates:
			if cand and cand in name_map:
				return name_map[cand]

	return ""


def _detect_property_tx_label(desc_text, tags_list, to_account_name, property_name):
	if not property_name:
		return ""

	def _match_type(text):
		if not text:
			return ""
		for pat, lbl in _PROPERTY_EXP_PATTERNS:
			if pat.search(text):
				if lbl == "Tax" and re.search(r"\b(?:prof(?:essional)?|income)\s+tax\b", text, re.IGNORECASE):
					continue
				return lbl
		return ""

	exp_type = _match_type(str(desc_text or ""))
	if not exp_type and tags_list:
		exp_type = _match_type(" , ".join(str(t or "") for t in tags_list))
	if not exp_type and to_account_name:
		exp_type = _match_type(str(to_account_name))

	if not exp_type:
		return ""
	return f"{exp_type} for {property_name}"


def _infer_je_details(je, jea_rows, attachments_count, family_tx=None, prop_idx=None):
	debits = [r for r in jea_rows if flt(r.debit) > 0]
	credits = [r for r in jea_rows if flt(r.credit) > 0]

	from_account = credits[0].account if credits else ""
	from_account_name = credits[0].account_name if credits else ""
	to_account = debits[0].account if debits else ""
	to_account_name = debits[0].account_name if debits else ""

	if len(credits) > 1:
		from_account_name = f"{from_account_name} (+{len(credits) - 1})"
	if len(debits) > 1:
		to_account_name = f"{to_account_name} (+{len(debits) - 1})"

	amount = round(sum(flt(r.debit) for r in debits) or sum(flt(r.credit) for r in credits), 2)

	debit_roots = {r.root_type for r in debits}
	credit_roots = {r.root_type for r in credits}
	debit_liquid = bool(debits) and all(_is_liquid_account(r) for r in debits)
	credit_liquid = bool(credits) and all(_is_liquid_account(r) for r in credits)
	bs_roots = {"Asset", "Liability", "Equity"}
	all_balance_sheet = (
		bool(debits and credits)
		and debit_roots.issubset(bs_roots)
		and credit_roots.issubset(bs_roots)
	)

	if family_tx:
		if family_tx.get("primary_journal_entry") == je.name:
			inferred_type = "Transfer"
		elif family_tx.get("transaction_type") == "Expense Paid on Behalf" or "Expense" in debit_roots:
			inferred_type = "Expense"
		else:
			inferred_type = "Transfer"
	elif "Expense" in debit_roots:
		inferred_type = "Expense"
	elif "Income" in credit_roots:
		inferred_type = "Income"
	elif all_balance_sheet or (debit_liquid and credit_liquid):
		inferred_type = "Transfer"
	elif credit_liquid and not debit_liquid:
		inferred_type = "Expense"
	elif debit_liquid and not credit_liquid:
		inferred_type = "Income"
	else:
		inferred_type = "Transfer"

	desc_text = je.user_remark or je.remark or ""
	tags_list = _parse_csv_list(je.get("_user_tags"))
	refund_of_voucher = _extract_refund_of_voucher(desc_text)
	has_refund_tag = any(t.lower() == "refund" for t in tags_list)
	credits_expense = (
		not family_tx
		and ("Expense" in credit_roots)
		and ("Expense" not in debit_roots)
		and ("Income" not in credit_roots)
		and bool(debits)
		and debit_roots.issubset({"Asset", "Liability"})
	)
	is_refund = bool(has_refund_tag or refund_of_voucher or credits_expense)

	is_split = len(debits) > 1 or len(credits) > 1
	splits = []
	split_type_by_acct = {}
	if len(debits) > 1 and len(credits) == 1:
		for r in debits:
			if r.root_type == "Expense":
				leg_type = "Expense"
			elif r.root_type in bs_roots and credit_roots.issubset(bs_roots):
				leg_type = "Transfer"
			elif "Income" in credit_roots:
				leg_type = "Income"
			else:
				leg_type = "Transfer"
			splits.append(
				{
					"account": r.account,
					"account_name": r.account_name or r.account,
					"amount": round(flt(r.debit), 2),
					"dr_cr": "Dr",
					"tx_type": leg_type,
				}
			)
			split_type_by_acct[r.account] = leg_type
	elif len(credits) > 1 and len(debits) == 1:
		for r in credits:
			if r.root_type == "Income":
				leg_type = "Income"
			elif r.root_type in bs_roots and debit_roots.issubset(bs_roots):
				leg_type = "Transfer"
			elif "Expense" in debit_roots:
				leg_type = "Expense"
			else:
				leg_type = "Transfer"
			splits.append(
				{
					"account": r.account,
					"account_name": r.account_name or r.account,
					"amount": round(flt(r.credit), 2),
					"dr_cr": "Cr",
					"tx_type": leg_type,
				}
			)
			split_type_by_acct[r.account] = leg_type

	if splits and not family_tx:
		totals_by_type = {}
		for s in splits:
			totals_by_type[s["tx_type"]] = totals_by_type.get(s["tx_type"], 0.0) + flt(s["amount"])
		inferred_type = max(totals_by_type.items(), key=lambda kv: kv[1])[0]

	je_lines = [
		{
			"account": r.account,
			"account_name": r.account_name or r.account,
			"root_type": r.root_type or "",
			"debit": round(flt(r.debit), 2),
			"credit": round(flt(r.credit), 2),
			"tx_type": split_type_by_acct.get(r.account, inferred_type),
		}
		for r in jea_rows
		if flt(r.debit) > 0 or flt(r.credit) > 0
	]

	property_name = _detect_property_name(jea_rows, desc_text, tags_list, prop_idx)
	property_tx_label = _detect_property_tx_label(desc_text, tags_list, to_account_name, property_name)

	return {
		"name": je.name,
		"voucher": je.name,
		"posting_date": str(je.posting_date),
		"tx_type": inferred_type,
		"type": inferred_type,
		"amount": amount,
		"from_account": from_account,
		"source_account": from_account,
		"from_account_name": from_account_name,
		"to_account": to_account,
		"destination_account": to_account,
		"to_account_name": to_account_name,
		"description": desc_text,
		"attachments_count": attachments_count,
		"tags": tags_list,
		"property_name": property_name,
		"property_tx_label": property_tx_label,
		"is_refund": is_refund,
		"refund_of_voucher": refund_of_voucher,
		"is_family_tx": bool(family_tx),
		"is_family_primary": bool(family_tx and family_tx.get("primary_journal_entry") == je.name),
		"family_transaction": family_tx.get("name") if family_tx else "",
		"family_company": family_tx.get("family_company") if family_tx else "",
		"family_tx_type": family_tx.get("transaction_type") if family_tx else "",
		"family_funding_account": family_tx.get("funding_account") if family_tx else "",
		"is_split": is_split,
		"splits": splits,
		"je_lines": je_lines,
	}


def _hydrate_je_list(je_rows):
	if not je_rows:
		return []

	je_names = tuple(r.name for r in je_rows)
	jea_all = frappe.db.sql(
		"""
		SELECT
			jea.parent,
			jea.account,
			jea.cost_center,
			jea.debit,
			jea.credit,
			acc.account_name,
			acc.account_type,
			acc.root_type,
			acc.parent_account
		FROM `tabJournal Entry Account` jea
		LEFT JOIN `tabAccount` acc ON jea.account = acc.name
		WHERE jea.parent IN %(je_names)s
		ORDER BY jea.idx ASC
		""",
		{"je_names": je_names},
		as_dict=True,
	)
	jea_by_parent = {}
	for r in jea_all:
		jea_by_parent.setdefault(r.parent, []).append(r)

	att_rows = frappe.db.sql(
		"""
		SELECT attached_to_name, COUNT(*) AS cnt
		FROM `tabFile`
		WHERE attached_to_doctype = 'Journal Entry'
			AND attached_to_name IN %(je_names)s
		GROUP BY attached_to_name
		""",
		{"je_names": je_names},
		as_dict=True,
	)
	att_map = {r.attached_to_name: int(r.cnt) for r in att_rows}

	ft_rows = frappe.db.sql(
		"""
		SELECT name, primary_journal_entry, counterparty_journal_entry,
			family_company, transaction_type, funding_account
		FROM `tabFamily Transaction`
		WHERE docstatus = 1
			AND (primary_journal_entry IN %(je_names)s OR counterparty_journal_entry IN %(je_names)s)
		""",
		{"je_names": je_names},
		as_dict=True,
	)
	ft_map = {}
	for ft in ft_rows:
		if ft.primary_journal_entry:
			ft_map[ft.primary_journal_entry] = ft
		if ft.counterparty_journal_entry:
			ft_map[ft.counterparty_journal_entry] = ft

	je_companies = {
		(je.get("company") if isinstance(je, dict) else getattr(je, "company", None))
		for je in je_rows
	}
	je_companies.discard(None)
	je_companies.discard("")
	if not je_companies and je_names:
		try:
			je_companies = set(
				frappe.get_all(
					"Journal Entry",
					filters={"name": ["in", je_names]},
					pluck="company",
					distinct=True,
				)
			)
		except Exception:
			je_companies = set()
	prop_idx = _get_property_match_index(companies=list(je_companies) if je_companies else None)

	return [
		_infer_je_details(je, jea_by_parent.get(je.name, []), att_map.get(je.name, 0), ft_map.get(je.name), prop_idx=prop_idx)
		for je in je_rows
	]


def _apply_tags_to_je(voucher_no, tags_list):
	if not voucher_no or not tags_list:
		return []
	doc_tags = DocTags("Journal Entry")
	for tag in tags_list:
		clean = tag.strip()
		if clean:
			doc_tags.add(voucher_no, clean)
	return _parse_csv_list(doc_tags.get_tags(voucher_no))


@frappe.whitelist()
def get_dashboard_data(from_date=None, to_date=None, month=None):
	"""
	Returns portal dashboard summary, account balances, last-7-days expense bars,
	monthly calendar income/expense totals, top 10 expense categories, todo_transactions, and tag_totals.
	"""
	company, can_write = _resolve_portal_company()

	today_str = today()
	from_date = str(getdate(from_date)) if from_date else "2022-04-01"
	to_date = str(min(getdate(to_date), getdate(today_str))) if to_date else today_str
	target_month = (month or today_str[:7]).strip()
	try:
		month_anchor = getdate(f"{target_month}-01")
	except Exception:
		month_anchor = getdate(today_str)
		target_month = today_str[:7]
	month_start = str(get_first_day(month_anchor))
	month_end = str(get_last_day(month_anchor))

	# 1. Summary totals
	# Exclude Wallets & Vouchers (classified as "Wallet") and inter-company clearing accounts
	# so Home "Bank & Cash" reconciles with Balance Sheet (Bank Accounts + Cash In Hand).
	bs_rows = frappe.db.sql(
		"""
		SELECT
			acc.root_type,
			COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr,
			COALESCE(SUM(
				CASE
					WHEN acc.account_type IN ('Bank', 'Cash')
						AND COALESCE(acc.parent_account, '') NOT LIKE '%%Wallets & Vouchers%%'
						AND acc.account_name NOT LIKE 'Due from %%'
						AND acc.account_name NOT LIKE 'Due to %%'
					THEN gle.debit - gle.credit
					ELSE 0
				END
			), 0) AS bank_cash_bal
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.posting_date <= %(to_date)s
			AND acc.root_type IN ('Asset', 'Liability')
		GROUP BY acc.root_type
		""",
		{"company": company, "to_date": to_date},
		as_dict=True,
	)

	total_assets = 0.0
	total_liabilities = 0.0
	bank_cash_balance = 0.0
	for r in bs_rows:
		if r.root_type == "Asset":
			total_assets = flt(r.net_dr, 2)
			bank_cash_balance = flt(r.bank_cash_bal, 2)
		elif r.root_type == "Liability":
			total_liabilities = flt(-r.net_dr, 2)

	ie_rows = frappe.db.sql(
		"""
		SELECT
			acc.root_type,
			COALESCE(SUM(gle.credit - gle.debit), 0) AS net_cr
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s
			AND acc.root_type IN ('Income', 'Expense')
		GROUP BY acc.root_type
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
		as_dict=True,
	)

	period_income = 0.0
	period_expense = 0.0
	for r in ie_rows:
		if r.root_type == "Income":
			period_income = flt(r.net_cr, 2)
		elif r.root_type == "Expense":
			period_expense = flt(-r.net_cr, 2)

	# FY-to-date (from Indian FY start Apr 1 within a single FY up to fy_to)
	fy_anchor = min(month_anchor, getdate(to_date))
	fy_start_year = fy_anchor.year if fy_anchor.month >= 4 else (fy_anchor.year - 1)
	fy_start = f"{fy_start_year}-04-01"
	fy_end = f"{fy_start_year + 1}-03-31"
	fy_to = str(min(getdate(to_date), getdate(fy_end)))
	ytd_ie_rows = frappe.db.sql(
		"""
		SELECT
			acc.root_type,
			COALESCE(SUM(gle.credit - gle.debit), 0) AS net_cr
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND gle.posting_date BETWEEN %(fy_start)s AND %(fy_to)s
			AND acc.root_type IN ('Income', 'Expense')
		GROUP BY acc.root_type
		""",
		{"company": company, "fy_start": fy_start, "fy_to": fy_to},
		as_dict=True,
	)
	fy_income = 0.0
	fy_expense = 0.0
	for r in ytd_ie_rows:
		if r.root_type == "Income":
			fy_income = flt(r.net_cr, 2)
		elif r.root_type == "Expense":
			fy_expense = flt(-r.net_cr, 2)

	summary = {
		"company": company,
		"can_write": can_write,
		"from_date": from_date,
		"to_date": to_date,
		"month": target_month,
		"net_worth": flt(total_assets - total_liabilities, 2),
		"total_assets": total_assets,
		"total_liabilities": total_liabilities,
		"bank_cash_balance": bank_cash_balance,
		"period_income": period_income,
		"period_expense": period_expense,
		"net_surplus": flt(period_income - period_expense, 2),
		"fy_start": fy_start,
		"fy_income": fy_income,
		"fy_expense": fy_expense,
		"fy_surplus": flt(fy_income - fy_expense, 2),
	}

	# 2. Active Bank, Cash, Credit Card, and Due from/to accounts with live balances
	accounts = frappe.db.sql(
		f"""
		SELECT
			acc.name,
			acc.account_name,
			acc.account_type,
			acc.root_type,
			acc.parent_account,
			ROUND(COALESCE(SUM(gle.debit - gle.credit), 0), 2) AS balance,
			COUNT(gle.name) AS tx_count,
			MAX(gle.posting_date) AS last_date
		FROM `tabAccount` acc
		LEFT JOIN `tabGL Entry` gle
			ON gle.account = acc.name
			AND gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.posting_date <= %(to_date)s
		WHERE acc.company = %(company)s
			AND acc.is_group = 0
			AND acc.disabled = 0
			AND (
				acc.account_type IN ('Bank', 'Cash')
				OR {CREDIT_CARD_SQL}
				OR acc.account_name LIKE 'Due from%%'
				OR acc.account_name LIKE 'Due to%%'
			)
		GROUP BY acc.name, acc.account_name, acc.account_type, acc.root_type, acc.parent_account
		ORDER BY acc.account_type DESC, acc.account_name ASC
		""",
		{"company": company, "to_date": to_date},
		as_dict=True,
	)

	for acc in accounts:
		acc["group_label"] = _classify_account_group(acc)
		raw_bal = flt(acc["balance"], 2)
		acc["balance"] = flt(-raw_bal, 2) if acc.get("root_type") in ("Liability", "Equity", "Income") else raw_bal
		acc["last_date"] = str(acc["last_date"]) if acc.get("last_date") else None

	# 3. Last 7 days daily expense totals (zero-filled)
	week_start = str(add_days(today_str, -6))
	weekly_raw = frappe.db.sql(
		"""
		SELECT
			gle.posting_date,
			ROUND(COALESCE(SUM(gle.debit - gle.credit), 0), 2) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type = 'Expense'
			AND gle.posting_date BETWEEN %(week_start)s AND %(today)s
		GROUP BY gle.posting_date
		ORDER BY gle.posting_date ASC
		""",
		{"company": company, "week_start": week_start, "today": today_str},
		as_dict=True,
	)
	weekly_map = {str(r.posting_date): flt(r.amount, 2) for r in weekly_raw}
	weekly_expenses = [
		{"date": str(add_days(week_start, d)), "amount": weekly_map.get(str(add_days(week_start, d)), 0.0)}
		for d in range(7)
	]

	# 4. Calendar days (daily income & expense for target month, capped to today)
	cal_end = str(min(getdate(month_end), getdate(today_str)))
	cal_raw = []
	if getdate(month_start) <= getdate(cal_end):
		cal_raw = frappe.db.sql(
			"""
			SELECT
				gle.posting_date,
				ROUND(COALESCE(SUM(CASE WHEN acc.root_type = 'Income' THEN gle.credit - gle.debit ELSE 0 END), 0), 2) AS income,
				ROUND(COALESCE(SUM(CASE WHEN acc.root_type = 'Expense' THEN gle.debit - gle.credit ELSE 0 END), 0), 2) AS expense
			FROM `tabGL Entry` gle
			INNER JOIN `tabAccount` acc ON gle.account = acc.name
			WHERE gle.company = %(company)s
				AND gle.is_cancelled = 0
				AND gle.voucher_type != 'Period Closing Voucher'
				AND acc.root_type IN ('Income', 'Expense')
				AND gle.posting_date BETWEEN %(month_start)s AND %(month_end)s
			GROUP BY gle.posting_date
			ORDER BY gle.posting_date ASC
			""",
			{"company": company, "month_start": month_start, "month_end": cal_end},
			as_dict=True,
		)
	calendar_days = [
		{"date": str(r.posting_date), "income": flt(r.income, 2), "expense": flt(r.expense, 2)}
		for r in cal_raw
	]

	# 5. Top 10 expense categories for [from_date, to_date]
	top_categories = frappe.db.sql(
		"""
		SELECT
			acc.name AS account,
			acc.account_name,
			ROUND(SUM(gle.debit - gle.credit), 2) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type = 'Expense'
			AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s
		GROUP BY acc.name, acc.account_name
		HAVING amount > 0.01
		ORDER BY amount DESC
		LIMIT 10
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
		as_dict=True,
	)
	for cat in top_categories:
		cat["amount"] = flt(cat["amount"], 2)

	# 5b. Full Income & Expenditure category breakdown for interactive pie charts ("All Period")
	company_abbr = frappe.db.get_value("Company", company, "abbr") or ""
	abbr_suffix = f" - {company_abbr}" if company_abbr else ""
	cat_rows = frappe.db.sql(
		'''
		SELECT
			acc.name AS account,
			acc.account_name,
			acc.root_type,
			acc.parent_account,
			COALESCE(pacc.account_name, '') AS parent_label,
			ROUND(
				SUM(
					CASE
						WHEN acc.root_type = 'Income' THEN gle.credit - gle.debit
						ELSE gle.debit - gle.credit
					END
				),
				2
			) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		LEFT JOIN `tabAccount` pacc ON acc.parent_account = pacc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type IN ('Income', 'Expense')
			AND gle.posting_date <= %(today_str)s
		GROUP BY acc.name, acc.account_name, acc.root_type, acc.parent_account, pacc.account_name
		HAVING amount > 0.01
		ORDER BY amount DESC, acc.account_name ASC
		''',
		{"company": company, "today_str": today_str},
		as_dict=True,
	)

	income_categories = _format_category_rows([r for r in cat_rows if r.root_type == "Income"], abbr_suffix)
	expense_categories = _format_category_rows([r for r in cat_rows if r.root_type == "Expense"], abbr_suffix)
	monthly_categories = _compute_monthly_categories(company, today_str, abbr_suffix)

	# 6. Portal Tag metadata, To-Do transactions, and period tag_totals
	portal_tags = frappe.get_all(
		"Family Portal Tag",
		filters={"company": company},
		fields=["name", "tag_name", "is_todo", "color"],
		order_by="is_todo desc, tag_name asc",
	)
	tag_meta = {t.tag_name: t for t in portal_tags}
	todo_tag_names = [t.tag_name for t in portal_tags if cint(t.is_todo) == 1]

	todo_transactions = []
	if todo_tag_names:
		like_clauses = []
		todo_params = {"company": company, "to_date": to_date}
		for idx, t_name in enumerate(todo_tag_names):
			key = f"t{idx}"
			like_clauses.append(
				f"CONCAT(',', COALESCE(je._user_tags, ''), ',') LIKE CONCAT('%%,', %({key})s, ',%%') ESCAPE '\\\\'"
			)
			todo_params[key] = _escape_like(t_name)
		todo_je_rows = frappe.db.sql(
			f"""
			SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
			FROM `tabJournal Entry` je
			WHERE je.company = %(company)s
				AND je.docstatus = 1
				AND je.posting_date <= %(to_date)s
				AND ({' OR '.join(like_clauses)})
			ORDER BY je.posting_date DESC, je.creation DESC
			LIMIT 20
			""",
			todo_params,
			as_dict=True,
		)
		todo_transactions = _hydrate_je_list(todo_je_rows)

	tagged_period_rows = frappe.db.sql(
		"""
		SELECT
			je.name,
			je._user_tags,
			COALESCE(SUM(jea.debit), 0) AS je_amount
		FROM `tabJournal Entry` je
		INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		WHERE je.company = %(company)s
			AND je.docstatus = 1
			AND je.posting_date BETWEEN %(from_date)s AND %(to_date)s
			AND COALESCE(je._user_tags, '') != ''
		GROUP BY je.name, je._user_tags
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
		as_dict=True,
	)

	tag_agg = {}
	for row in tagged_period_rows:
		amt = flt(row.je_amount, 2)
		for t_name in _parse_csv_list(row.get("_user_tags")):
			entry = tag_agg.setdefault(
				t_name,
				{
					"tag_name": t_name,
					"amount": 0.0,
					"tx_count": 0,
					"is_todo": cint(tag_meta[t_name].is_todo) if t_name in tag_meta else 0,
					"color": tag_meta[t_name].color if t_name in tag_meta else "#2563eb",
				},
			)
			entry["amount"] = flt(entry["amount"] + amt, 2)
			entry["tx_count"] += 1

	tag_totals = sorted(tag_agg.values(), key=lambda x: (-x["amount"], x["tag_name"]))

	monthly_trend = _compute_monthly_trend(company, today_str)
	budgets = _compute_budgets(company, target_month)
	preferences = _get_user_preferences(frappe.session.user, company)

	return {
		"summary": summary,
		"accounts": accounts,
		"weekly_expenses": weekly_expenses,
		"monthly_trend": monthly_trend,
		"calendar_days": calendar_days,
		"top_categories": top_categories,
		"income_categories": income_categories,
		"expense_categories": expense_categories,
		"monthly_categories": monthly_categories,
		"todo_transactions": todo_transactions,
		"tag_totals": tag_totals,
		"budgets": budgets,
		"preferences": preferences,
	}


def _parse_multi_param(raw_value, fallback=""):
	"""Parse a list/tuple, JSON array string, or comma-separated string into unique stripped items."""
	selected = []
	if raw_value:
		if isinstance(raw_value, (list, tuple)):
			raw_items = list(raw_value)
		else:
			raw_str = str(raw_value).strip()
			if raw_str.startswith("["):
				try:
					parsed = frappe.parse_json(raw_str)
					raw_items = parsed if isinstance(parsed, list) else [raw_str]
				except Exception:
					raw_items = raw_str.split(",")
			else:
				raw_items = raw_str.split(",")
		for item in raw_items:
			cleaned = str(item or "").strip()
			if cleaned and cleaned not in selected:
				selected.append(cleaned)
	elif fallback:
		cleaned = str(fallback or "").strip()
		if cleaned and cleaned not in selected:
			selected.append(cleaned)
	return selected


@frappe.whitelist()
def get_transactions(search="", search_mode="or", account="", accounts="", tx_type="", tx_types="", tag="", tags="", tag_mode="or", needs_review=0, from_date=None, to_date=None, limit=50, offset=0):
	"""
	Queries non-cancelled Journal Entries for the locked company and returns structured transactions with tags.
	"""
	company, can_write = _resolve_portal_company()

	limit = min(max(cint(limit) or 50, 1), 200)
	offset = max(cint(offset) or 0, 0)
	search = (search or "").strip()
	account = (account or "").strip()
	selected_accounts = _parse_multi_param(accounts, account)
	if account and account not in selected_accounts:
		selected_accounts.insert(0, account)

	tx_type = _normalize_tx_type(tx_type)
	raw_tx_types = _parse_multi_param(tx_types, tx_type)
	selected_tx_types = []
	for t_val in raw_tx_types:
		norm_t = _normalize_tx_type(t_val)
		if norm_t and norm_t not in selected_tx_types:
			selected_tx_types.append(norm_t)

	tag = (tag or "").strip()
	selected_tags = _parse_multi_param(tags, tag)

	conds = ["je.company = %(company)s", "je.docstatus = 1"]
	params = {"company": company}

	if from_date:
		conds.append("je.posting_date >= %(from_date)s")
		params["from_date"] = str(getdate(from_date))
	conds.append("je.posting_date <= %(to_date)s")
	params["to_date"] = str(getdate(to_date)) if to_date else today()
	if cint(needs_review):
		conds.append(
			"""(
				CONCAT(',', COALESCE(je._user_tags, ''), ',') LIKE '%%,Needs Categorization,%%'
				OR EXISTS (
					SELECT 1 FROM `tabJournal Entry Account` j_nr
					INNER JOIN `tabAccount` a_nr ON a_nr.name = j_nr.account
					WHERE j_nr.parent = je.name
						AND a_nr.account_name IN ('Uncategorized Expense', 'Uncategorized Income')
				)
			)"""
		)
		try:
			from family_erp.api.tier1 import _read_reviewed_set
			rev_list = sorted(_read_reviewed_set(company))
			if rev_list:
				params["nr_reviewed"] = tuple(rev_list)
				conds.append("je.name NOT IN %(nr_reviewed)s")
		except Exception:
			pass
	if selected_accounts:
		acct_placeholders = []
		for idx, acct_name in enumerate(selected_accounts):
			a_key = f"filter_acct_{idx}"
			acct_placeholders.append(f"%({a_key})s")
			params[a_key] = acct_name
		conds.append(
			"EXISTS (SELECT 1 FROM `tabJournal Entry Account` j WHERE j.parent = je.name AND j.account IN ("
			+ ", ".join(acct_placeholders)
			+ "))"
		)
	if selected_tags:
		tag_clauses = []
		for idx, t_name in enumerate(selected_tags):
			if t_name == "__untagged__":
				tag_clauses.append("TRIM(COALESCE(je._user_tags, '')) = ''")
			else:
				t_key = f"filter_tag_{idx}"
				tag_clauses.append(
					f"CONCAT(',', COALESCE(je._user_tags, ''), ',') LIKE CONCAT('%%,', %({t_key})s, ',%%') ESCAPE '\\\\'"
				)
				params[t_key] = _escape_like(t_name)
		tag_joiner = " AND " if (tag_mode or "").strip().lower() == "and" else " OR "
		conds.append("(" + tag_joiner.join(tag_clauses) + ")")
	search_terms = [t.strip() for t in search.split(",") if t.strip()]
	if search_terms:
		joiner = " AND " if str(search_mode or "or").strip().lower() == "and" else " OR "
		term_clauses = []
		for idx, term in enumerate(search_terms):
			s_key = f"search_{idx}"
			term_clauses.append(
				f"""(
					je.name LIKE %({s_key})s ESCAPE '\\\\'
					OR COALESCE(je.user_remark, '') LIKE %({s_key})s ESCAPE '\\\\'
					OR COALESCE(je.remark, '') LIKE %({s_key})s ESCAPE '\\\\'
					OR COALESCE(je._user_tags, '') LIKE %({s_key})s ESCAPE '\\\\'
					OR EXISTS (
						SELECT 1 FROM `tabJournal Entry Account` j
						WHERE j.parent = je.name AND j.account LIKE %({s_key})s ESCAPE '\\\\'
					)
				)"""
			)
			params[s_key] = f"%{_escape_like(term)}%"
		conds.append("(" + joiner.join(term_clauses) + ")")

	where_sql = " AND ".join(conds)

	if selected_tx_types:
		tx_type_set = set(selected_tx_types)
		selected_acct_set = set(selected_accounts)
		scan_limit = min(max(offset + limit + 500, 2000), 10000)
		params_scan = dict(params, scan_limit=scan_limit)
		je_rows = frappe.db.sql(
			f"""
			SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
			FROM `tabJournal Entry` je
			WHERE {where_sql}
			ORDER BY je.posting_date DESC, je.creation DESC
			LIMIT %(scan_limit)s
			""",
			params_scan,
			as_dict=True,
		)
		hydrated = _hydrate_je_list(je_rows)

		def _matches_tx_types(item):
			want_roots = {t for t in tx_type_set if t in ("Expense", "Income")}
			if want_roots:
				for ln in item.get("je_lines") or []:
					if ln.get("root_type") in want_roots and (
						not selected_acct_set or ln.get("account") in selected_acct_set
					):
						return True
			if item["tx_type"] in tx_type_set:
				# When a specific account + Income/Expense filter are both set, avoid pulling in
				# unrelated legs (e.g. a Bank/Transfer line sharing a JE with an Income/Expense leg).
				if want_roots and selected_acct_set and not (tx_type_set - want_roots):
					return False
				return True
			return False

		filtered = [item for item in hydrated if _matches_tx_types(item)]
		total_count = len(filtered)
		items = filtered[offset : offset + limit]
	else:
		total_count = frappe.db.sql(
			f"SELECT COUNT(*) FROM `tabJournal Entry` je WHERE {where_sql}",
			params,
		)[0][0]
		params_page = dict(params, limit=limit, offset=offset)
		je_rows = frappe.db.sql(
			f"""
			SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
			FROM `tabJournal Entry` je
			WHERE {where_sql}
			ORDER BY je.posting_date DESC, je.creation DESC
			LIMIT %(limit)s OFFSET %(offset)s
			""",
			params_page,
			as_dict=True,
		)
		items = _hydrate_je_list(je_rows)

	return {
		"items": items,
		"total": int(total_count),
		"limit": limit,
		"offset": offset,
		"can_write": can_write,
	}


@frappe.whitelist()
def get_category_tag_breakdown(account="", accounts="", tx_type="Expense", from_date=None, to_date=None):
	"""
	Returns tag-wise breakdown of GL Income/Expense totals for one or more category accounts
	within [from_date, to_date]. Multi-tagged Journal Entries contribute to each of their tags;
	the response also reports true category GL total and whether multi-tag overlap occurred.
	"""
	company, _can_write = _resolve_portal_company()
	selected_accounts = _parse_multi_param(accounts, (account or "").strip())
	if account and account.strip() not in selected_accounts:
		selected_accounts.insert(0, account.strip())
	if not selected_accounts:
		return {"total": 0.0, "allocated_total": 0.0, "has_multi_tag_overlap": False, "items": []}

	norm_type = _normalize_tx_type(tx_type)
	root_type = "Income" if norm_type == "Income" else "Expense"
	params = {
		"company": company,
		"root_type": root_type,
		"accounts": tuple(selected_accounts),
		"to_date": str(getdate(to_date)) if to_date else today(),
	}
	date_sql = "AND gle.posting_date <= %(to_date)s"
	if from_date:
		params["from_date"] = str(getdate(from_date))
		date_sql = "AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s"

	amt_expr = "gle.credit - gle.debit" if root_type == "Income" else "gle.debit - gle.credit"
	rows = frappe.db.sql(
		f"""
		SELECT
			gle.voucher_no,
			COALESCE(je._user_tags, '') AS user_tags,
			SUM({amt_expr}) AS net_amt
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		LEFT JOIN `tabJournal Entry` je ON je.name = gle.voucher_no AND gle.voucher_type = 'Journal Entry'
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type = %(root_type)s
			AND gle.account IN %(accounts)s
			{date_sql}
		GROUP BY gle.voucher_no, je._user_tags
		""",
		params,
		as_dict=True,
	)

	true_total = 0.0
	combo_totals = {}
	combo_counts = {}
	combo_labels = {}
	combo_tags = {}
	tag_totals = {}
	tag_counts = {}
	tag_labels = {}
	has_multi = False

	for r in rows:
		amt = flt(r.net_amt)
		true_total += amt
		raw_tags = [t for t in _parse_csv_list(r.user_tags) if t]
		# Deduplicate case-insensitively within a single voucher
		dedup = []
		seen_lower = set()
		for t in raw_tags:
			kl = t.lower()
			if kl in seen_lower:
				continue
			seen_lower.add(kl)
			tag_labels.setdefault(kl, t)
			dedup.append((kl, tag_labels[kl]))

		if not dedup:
			ck = ("__untagged__",)
			combo_labels.setdefault(ck, "Untagged")
			combo_tags.setdefault(ck, ["__untagged__"])
			combo_totals[ck] = combo_totals.get(ck, 0.0) + amt
			combo_counts[ck] = combo_counts.get(ck, 0) + 1

			tag_labels.setdefault("__untagged__", "Untagged")
			tag_totals["__untagged__"] = tag_totals.get("__untagged__", 0.0) + amt
			tag_counts["__untagged__"] = tag_counts.get("__untagged__", 0) + 1
		else:
			if len(dedup) > 1:
				has_multi = True
			sorted_pair = sorted(dedup, key=lambda pair: pair[0])
			ck = tuple(k for k, _ in sorted_pair)
			combo_labels.setdefault(ck, " + ".join(lbl for _, lbl in sorted_pair))
			combo_tags.setdefault(ck, [lbl for _, lbl in sorted_pair])
			combo_totals[ck] = combo_totals.get(ck, 0.0) + amt
			combo_counts[ck] = combo_counts.get(ck, 0) + 1

			for kl, _lbl in dedup:
				tag_totals[kl] = tag_totals.get(kl, 0.0) + amt
				tag_counts[kl] = tag_counts.get(kl, 0) + 1

	true_total = round(true_total, 2)
	true_denom = true_total if true_total > 0 else 1.0

	# Mutually-exclusive exact tag-combination slices (sum to 100% of true_total — never double-counts)
	pos_combos = [(ck, round(v, 2)) for ck, v in combo_totals.items() if v > 0.005]
	pos_combos.sort(key=lambda kv: (-kv[1], 1 if kv[0] == ("__untagged__",) else 0, combo_labels[kv[0]].lower()))
	combo_sum = round(sum(v for _, v in pos_combos), 2)
	combo_denom = combo_sum if combo_sum > 0 else 1.0

	items = [
		{
			"tag": combo_tags[ck][0],
			"tags": combo_tags[ck],
			"label": combo_labels[ck],
			"amount": v,
			"pct": round((v / combo_denom) * 100.0, 1),
			"count": combo_counts.get(ck, 0),
			"is_untagged": ck == ("__untagged__",),
			"is_combo": len(ck) > 1,
		}
		for ck, v in pos_combos
	]

	# Individual per-tag totals (for horizontal bar view — % of true category total)
	pos_ind = [(k, round(v, 2)) for k, v in tag_totals.items() if v > 0.005]
	pos_ind.sort(key=lambda kv: (-kv[1], 1 if kv[0] == "__untagged__" else 0, tag_labels[kv[0]].lower()))
	individual_items = [
		{
			"tag": "__untagged__" if k == "__untagged__" else tag_labels[k],
			"tags": ["__untagged__" if k == "__untagged__" else tag_labels[k]],
			"label": tag_labels[k],
			"amount": v,
			"pct": round((v / true_denom) * 100.0, 1),
			"count": tag_counts.get(k, 0),
			"is_untagged": k == "__untagged__",
		}
		for k, v in pos_ind
	]

	return {
		"total": true_total,
		"allocated_total": combo_sum,
		"has_multi_tag_overlap": has_multi,
		"items": items,
		"individual_items": individual_items,
	}


@frappe.whitelist()
def get_auto_import_settings():
	"""Returns Hybrid Auto-Import configuration for the caller's locked company."""
	from family_erp.tasks.email_statements import get_auto_import_settings_for_company

	company, can_write = _resolve_portal_company()
	cfg = get_auto_import_settings_for_company(company)
	return {"ok": True, "can_write": can_write, "settings": cfg}


@frappe.whitelist(methods=["POST"])
def save_auto_import_settings(
	enabled=0,
	fallback_uncategorized=1,
	hold_transfers=1,
	hold_possible_matches=1,
	uncategorized_expense="",
	uncategorized_income="",
):
	"""Save per-company Hybrid Auto-Import settings."""
	from family_erp.api.portal_common import locked_update_default_json
	from family_erp.tasks.email_statements import _auto_import_key, _ensure_uncategorized_account

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	exp_acc = (uncategorized_expense or "").strip()
	inc_acc = (uncategorized_income or "").strip()
	if exp_acc:
		_validate_account_belongs_to(exp_acc, company, "Uncategorized Expense Account")
	if inc_acc:
		_validate_account_belongs_to(inc_acc, company, "Uncategorized Income Account")

	if cint(fallback_uncategorized):
		if not exp_acc:
			exp_acc = _ensure_uncategorized_account(company, "Expense") or ""
		if not inc_acc:
			inc_acc = _ensure_uncategorized_account(company, "Income") or ""

	payload = {
		"enabled": bool(cint(enabled)),
		"fallback_uncategorized": bool(cint(fallback_uncategorized)),
		"hold_transfers": bool(cint(hold_transfers)),
		"hold_possible_matches": bool(cint(hold_possible_matches)),
		"uncategorized_expense": exp_acc,
		"uncategorized_income": inc_acc,
	}
	locked_update_default_json(_auto_import_key(company), lambda _cur: payload, default={})
	return {"ok": True, "settings": payload}


@frappe.whitelist(methods=["POST"])
def run_hybrid_auto_import_now(dry_run=0):
	"""Run Hybrid Auto-Import sweep on currently Pending statement rows (or preview when dry_run=1)."""
	from family_erp.tasks.email_statements import run_hybrid_auto_import

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	return run_hybrid_auto_import(company, dry_run=bool(cint(dry_run)), force=True)


@frappe.whitelist()
def get_form_options():
	"""
	Returns non-group accounts for company grouped by category, plus family_companies if primary.
	"""
	company, can_write = _resolve_portal_company()

	rows = frappe.db.sql(
		"""
		SELECT name, account_name, account_type, root_type, parent_account
		FROM `tabAccount`
		WHERE company = %(company)s
			AND is_group = 0
			AND disabled = 0
		ORDER BY account_name ASC
		""",
		{"company": company},
		as_dict=True,
	)

	bank_cash = []
	expense = []
	income = []
	other_assets_liabilities = []

	for acc in rows:
		item = {
			"name": acc.name,
			"account_name": acc.account_name,
			"account_type": acc.account_type or "",
			"root_type": acc.root_type or "",
		}
		if _is_liquid_account(acc):
			bank_cash.append(item)
		elif acc.root_type == "Expense":
			expense.append(item)
		elif acc.root_type == "Income":
			income.append(item)
		elif acc.root_type in ("Asset", "Liability", "Equity"):
			other_assets_liabilities.append(item)

	from family_erp.utils.family_group import get_group_settings_for_company

	settings = get_group_settings_for_company(company)
	family_companies = []
	if company == settings.primary_company:
		for m in settings.company_mappings:
			if not m.family_company:
				continue
			family_companies.append({
				"family_company": m.family_company,
				"primary_clearing_account": m.primary_clearing_account,
				"counterparty_clearing_account": m.counterparty_clearing_account,
				"default_expense_account": m.default_expense_account,
				"default_settlement_account": m.default_settlement_account,
			})

	return {
		"company": company,
		"can_write": can_write,
		"bank_cash": bank_cash,
		"expense": expense,
		"income": income,
		"other_assets_liabilities": other_assets_liabilities,
		"family_companies": family_companies,
	}


def _resolve_family_mapping_for_account(company, account):
	if not company or not account:
		return None
	from family_erp.utils.family_group import get_group_settings_for_company

	settings = get_group_settings_for_company(company)
	if company != settings.primary_company:
		return None
	for m in (settings.company_mappings or []):
		if m.family_company and m.primary_clearing_account == account:
			return m
	return None


def _normalize_split_rows(split_rows, main_side, main_amt, company=None):
	"""Validate and normalize Dr/Cr-aware split rows.

	Each row accepts {account, amount, dr_cr?}. If dr_cr is omitted it defaults to the
	opposite of main_side (backward-compatible with single-sided splits).
	Checks that total Debits == total Credits within 0.01.
	"""
	default_side = "Cr" if main_side == "Dr" else "Dr"
	clean_splits = []
	for s in split_rows:
		if not isinstance(s, dict):
			frappe.throw(_("Each split row must be an object."), frappe.ValidationError)
		s_acc = (s.get("account") or "").strip()
		s_amt = flt(s.get("amount"), 2)
		raw_side = str(s.get("dr_cr") or s.get("side") or "").strip().lower()
		if raw_side in ("dr", "debit"):
			s_side = "Dr"
		elif raw_side in ("cr", "credit"):
			s_side = "Cr"
		else:
			s_side = default_side
		if not s_acc or s_amt <= 0:
			frappe.throw(_("Each split row requires an account and amount > 0."))
		if company:
			_validate_account_belongs_to(s_acc, company, _("Split Account"))
		clean_splits.append({"account": s_acc, "amount": s_amt, "dr_cr": s_side})
	total_dr = (flt(main_amt) if main_side == "Dr" else 0.0) + sum(
		s["amount"] for s in clean_splits if s["dr_cr"] == "Dr"
	)
	total_cr = (flt(main_amt) if main_side == "Cr" else 0.0) + sum(
		s["amount"] for s in clean_splits if s["dr_cr"] == "Cr"
	)
	if abs(total_dr - total_cr) > 0.01:
		frappe.throw(
			_("Split entries are unbalanced: Total Dr ({0}) must equal Total Cr ({1}).").format(
				round(total_dr, 2), round(total_cr, 2)
			)
		)
	return clean_splits


def _plan_mirrored_split_entries(company, tx_type, clean_splits):
	if not company or not clean_splits:
		return []
	from family_erp.utils.family_group import get_group_settings_for_company

	settings = get_group_settings_for_company(company)
	if company != settings.primary_company:
		return []
	mapping_by_acct = {
		m.primary_clearing_account: m
		for m in (settings.company_mappings or [])
		if m.family_company and m.primary_clearing_account
	}
	planned = []
	for s in clean_splits:
		m = mapping_by_acct.get(s["account"])
		if not m:
			continue
		_validate_account_belongs_to(
			m.counterparty_clearing_account,
			m.family_company,
			_("Counterparty Clearing Account"),
		)
		s_side = s.get("dr_cr")
		is_inflow = (s_side == "Cr") if s_side in ("Dr", "Cr") else (tx_type == "Income")
		if is_inflow:
			cp_acct = m.default_settlement_account
			if not cp_acct:
				frappe.throw(
					_(
						"Configure Default Bank/Cash Account in Family Group (or Family Accounting Settings) for '{0}' before splitting Income into '{1}'."
					).format(m.family_company, s["account"])
				)
			_validate_account_belongs_to(cp_acct, m.family_company, _("Counterparty Account"))
			direction = "credit_counterparty"
		else:
			cp_acct = m.default_expense_account
			if not cp_acct:
				frappe.throw(
					_(
						"Configure Default Expense Account in Family Group (or Family Accounting Settings) for '{0}' before splitting into '{1}'."
					).format(m.family_company, s["account"])
				)
			_validate_account_belongs_to(cp_acct, m.family_company, _("Counterparty Account"))
			direction = "debit_counterparty"
		planned.append(
			{
				"family_company": m.family_company,
				"primary_clearing_account": s["account"],
				"counterparty_clearing_account": m.counterparty_clearing_account,
				"counterparty_account": cp_acct,
				"amount": flt(s["amount"]),
				"direction": direction,
			}
		)
	return planned


def _create_mirrored_split_entries(primary_je, planned_mirrors, posting_date, description):
	if not planned_mirrors:
		return []
	remark = (
		f"{primary_je.name}: {description}".strip()
		if description
		else f"{primary_je.name} (Split mirror)"
	)
	created = []
	for item in planned_mirrors:
		mje = frappe.new_doc("Journal Entry")
		mje.voucher_type = "Journal Entry"
		mje.company = item["family_company"]
		mje.posting_date = posting_date
		mje.user_remark = remark
		mje.inter_company_journal_entry_reference = primary_je.name
		m_amt = item["amount"]
		if item["direction"] == "credit_counterparty":
			mje.append(
				"accounts",
				{
					"account": item["counterparty_clearing_account"],
					"debit_in_account_currency": m_amt,
					"credit_in_account_currency": 0,
				},
			)
			mje.append(
				"accounts",
				{
					"account": item["counterparty_account"],
					"debit_in_account_currency": 0,
					"credit_in_account_currency": m_amt,
				},
			)
		else:
			mje.append(
				"accounts",
				{
					"account": item["counterparty_account"],
					"debit_in_account_currency": m_amt,
					"credit_in_account_currency": 0,
				},
			)
			mje.append(
				"accounts",
				{
					"account": item["counterparty_clearing_account"],
					"debit_in_account_currency": 0,
					"credit_in_account_currency": m_amt,
				},
			)
		mje.flags.ignore_permissions = True
		mje.insert()
		mje.submit()
		created.append(
			{
				"name": mje.name,
				"company": item["family_company"],
				"amount": m_amt,
				"counterparty_account": item["counterparty_account"],
			}
		)
	return created


def _cancel_mirrored_split_entries(primary_voucher):
	if not primary_voucher:
		return []
	mirror_names = frappe.get_all(
		"Journal Entry",
		filters={"inter_company_journal_entry_reference": primary_voucher, "docstatus": 1},
		pluck="name",
	)
	cancelled = []
	for m_name in mirror_names:
		m_doc = frappe.get_doc("Journal Entry", m_name)
		m_doc.ignore_linked_doctypes = ("Journal Entry",)
		m_doc.flags.ignore_permissions = True
		m_doc.cancel()
		cancelled.append({"name": m_name, "company": m_doc.company})
	return cancelled


def _parse_splits_payload(splits):
	if not splits:
		return None
	if isinstance(splits, str):
		try:
			split_rows = frappe.parse_json(splits)
		except (ValueError, TypeError):
			frappe.throw(_("Invalid splits JSON payload."), frappe.ValidationError)
	else:
		split_rows = splits
	if split_rows is None:
		return None
	if not isinstance(split_rows, list):
		frappe.throw(_("Splits must be a JSON array."), frappe.ValidationError)
	for row in split_rows:
		if not isinstance(row, dict):
			frappe.throw(_("Each split row must be an object."), frappe.ValidationError)
	return split_rows


def _relink_je_attachments(old_voucher, new_voucher):
	if not old_voucher or not new_voucher or old_voucher == new_voucher:
		return
	frappe.db.sql(
		"""UPDATE `tabFile`
		   SET attached_to_name = %s
		   WHERE attached_to_doctype = 'Journal Entry'
		     AND attached_to_name = %s""",
		(new_voucher, old_voucher),
	)


@frappe.whitelist(methods=["POST"])
def create_transaction(
	tx_type,
	posting_date,
	amount,
	from_account,
	to_account=None,
	description="",
	family_company=None,
	family_tx_type=None,
	tags="",
	splits=None,
	client_request_id=None,
):
	"""
	Creates and submits a Family Transaction, Quick Expense, or Journal Entry
	strictly scoped to the user's locked Company, and applies optional tags.
	"""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	clean_req_id = re.sub(r"[^A-Za-z0-9_\-]", "", str(client_request_id or "")).strip()[:64]
	req_key = f"family_client_req::{company}::{clean_req_id}" if clean_req_id else None
	if req_key:
		prev_raw = frappe.db.get_default(req_key)
		if prev_raw:
			try:
				prev_res = json.loads(prev_raw)
				if isinstance(prev_res, dict):
					prev_res["duplicate"] = True
					return prev_res
			except Exception:
				pass

	tx_type = _normalize_tx_type(tx_type)
	if tx_type not in ("Expense", "Income", "Transfer", "Family"):
		frappe.throw(_("Invalid transaction type: {0}").format(tx_type))

	amt = flt(amount, 2)
	if amt <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	posting_date = str(getdate(posting_date))
	description = (description or "").strip()
	tags_list = _parse_csv_list(tags)

	if splits:
		split_rows = _parse_splits_payload(splits)
		if split_rows and len(split_rows) > 0:
			main_side = "Dr" if tx_type == "Income" else "Cr"
			clean_splits = _normalize_split_rows(split_rows, main_side, amt, company=company)
			if tx_type == "Income":
				_validate_account_belongs_to(to_account, company, _("Deposit To Account"))
			else:
				_validate_account_belongs_to(from_account, company, _("Paid From Account"))
			planned_mirrors = _plan_mirrored_split_entries(company, tx_type, clean_splits)
			je = frappe.new_doc("Journal Entry")
			je.voucher_type = "Journal Entry"
			je.company = company
			je.posting_date = posting_date
			je.user_remark = description
			if main_side == "Dr":
				je.append("accounts", {"account": to_account, "debit_in_account_currency": amt})
			else:
				je.append("accounts", {"account": from_account, "credit_in_account_currency": amt})
			for s in clean_splits:
				if s["dr_cr"] == "Dr":
					je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
				else:
					je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
			je.flags.ignore_permissions = True
			je.insert()
			je.submit()
			mirrored_entries = _create_mirrored_split_entries(
				je, planned_mirrors, posting_date, description
			)
			applied_tags = _apply_tags_to_je(je.name, tags_list)
			res = {
				"doctype": "Journal Entry",
				"name": je.name,
				"journal_entry": je.name,
				"voucher_type": "Journal Entry",
				"voucher_no": je.name,
				"tags": applied_tags,
				"mirrored_entries": mirrored_entries,
			}
			if req_key:
				frappe.db.set_default(req_key, json.dumps(res))
			return res

	if tx_type != "Family":
		from_fam = _resolve_family_mapping_for_account(company, from_account)
		to_fam = _resolve_family_mapping_for_account(company, to_account)
		if from_fam and to_fam and from_fam.family_company != to_fam.family_company:
			frappe.throw(
				_("Direct transfers between two family clearing accounts ({0} and {1}) are not supported. Record each family company transaction separately.").format(
					from_fam.family_company, to_fam.family_company
				)
			)
		if to_fam:
			tx_type = "Family"
			family_company = to_fam.family_company
			family_tx_type = family_tx_type or "Expense Paid on Behalf"
			to_account = None
		elif from_fam:
			tx_type = "Family"
			family_company = from_fam.family_company
			family_tx_type = family_tx_type or "Settlement Received"
			from_account = to_account
			to_account = None

	if tx_type == "Family":
		if not family_company:
			frappe.throw(_("Please select a Family Company for Family transactions."))
		from family_erp.utils.family_group import get_group_settings_for_company

		settings = get_group_settings_for_company(company)
		if company != settings.primary_company:
			frappe.throw(
				_("Inter-company Family Transactions can only be created from {0}.").format(
					settings.primary_company
				),
				frappe.PermissionError,
			)
		mapped = [m.family_company for m in settings.company_mappings if m.family_company]
		if family_company not in mapped:
			frappe.throw(_("Invalid Family Company '{0}'.").format(family_company))

		_validate_account_belongs_to(from_account, company, "Funding Account")
		if to_account:
			_validate_account_belongs_to(to_account, family_company, "Counterparty Account")

		ft = frappe.new_doc("Family Transaction")
		ft.posting_date = posting_date
		ft.transaction_type = family_tx_type or "Expense Paid on Behalf"
		ft.primary_company = company
		ft.funding_account = from_account
		ft.family_company = family_company
		if to_account:
			ft.counterparty_account = to_account
		ft.amount = amt
		ft.description = description
		ft.flags.ignore_permissions = True
		ft.insert()
		ft.submit()

		applied_tags = _apply_tags_to_je(ft.primary_journal_entry, tags_list)

		res = {
			"doctype": "Family Transaction",
			"name": ft.name,
			"journal_entry": ft.primary_journal_entry,
			"counterparty_journal_entry": ft.counterparty_journal_entry,
			"tags": applied_tags,
		}
		if req_key:
			frappe.db.set_default(req_key, json.dumps(res))
		return res

	_validate_account_belongs_to(from_account, company, "From Account")
	to_acc_doc = _validate_account_belongs_to(to_account, company, "To Account")

	if from_account == to_account:
		frappe.throw(_("From Account and To Account cannot be the same."))

	if tx_type == "Expense" and to_acc_doc.root_type == "Expense":
		qe = frappe.new_doc("Quick Expense")
		qe.posting_date = posting_date
		qe.company = company
		qe.paid_from = from_account
		qe.expense_account = to_account
		qe.amount = amt
		qe.description = description or to_account
		qe.flags.ignore_permissions = True
		qe.insert()
		qe.submit()

		applied_tags = _apply_tags_to_je(qe.journal_entry, tags_list)

		res = {
			"doctype": "Quick Expense",
			"name": qe.name,
			"journal_entry": qe.journal_entry,
			"tags": applied_tags,
		}
		if req_key:
			frappe.db.set_default(req_key, json.dumps(res))
		return res

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = company
	je.posting_date = posting_date
	je.user_remark = description or f"{tx_type}: {from_account} -> {to_account}"
	je.append(
		"accounts",
		{
			"account": to_account,
			"debit_in_account_currency": amt,
			"credit_in_account_currency": 0,
		},
	)
	je.append(
		"accounts",
		{
			"account": from_account,
			"debit_in_account_currency": 0,
			"credit_in_account_currency": amt,
		},
	)
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()

	applied_tags = _apply_tags_to_je(je.name, tags_list)

	res = {
		"doctype": "Journal Entry",
		"name": je.name,
		"journal_entry": je.name,
		"tags": applied_tags,
	}
	if req_key:
		frappe.db.set_default(req_key, json.dumps(res))
	return res


@frappe.whitelist()
def find_refund_expense_candidates(account="", narration="", before_date=None, exclude_voucher="", limit=15):
	"""
	Find previous submitted Expense Journal Entries from the same payment account
	matching the given narration, ranked by similarity for linking a refund.
	"""
	company, _can_write = _resolve_portal_company()
	account = (account or "").strip()
	exclude_voucher = (exclude_voucher or "").strip()
	limit = min(max(cint(limit) or 15, 1), 50)

	conds = ["je.company = %(company)s", "je.docstatus = 1"]
	params = {"company": company}
	if exclude_voucher:
		conds.append("je.name != %(exclude_voucher)s")
		params["exclude_voucher"] = exclude_voucher
	if before_date:
		conds.append("je.posting_date <= %(before_date)s")
		params["before_date"] = str(getdate(before_date))
	if account:
		conds.append(
			"""EXISTS (
				SELECT 1 FROM `tabJournal Entry Account` j
				WHERE j.parent = je.name AND j.account = %(account)s AND j.credit > 0
			)"""
		)
		params["account"] = account

	je_rows = frappe.db.sql(
		f"""
		SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
		FROM `tabJournal Entry` je
		WHERE {' AND '.join(conds)}
		ORDER BY je.posting_date DESC, je.creation DESC
		LIMIT 250
		""",
		params,
		as_dict=True,
	)
	hydrated = _hydrate_je_list(je_rows)
	expenses = [item for item in hydrated if item.get("tx_type") == "Expense"]

	norm_query = _normalize_narration_for_match(narration)
	query_tokens = {w for w in norm_query.split() if len(w) >= 3}

	scored = []
	for item in expenses:
		norm_desc = _normalize_narration_for_match(item.get("description") or "")
		score = 0
		match_kind = "same_account"
		if norm_query and norm_desc:
			if norm_query == norm_desc:
				score = 100
				match_kind = "exact"
			elif norm_query in norm_desc or norm_desc in norm_query:
				score = 80
				match_kind = "exact"
			elif query_tokens:
				desc_tokens = {w for w in norm_desc.split() if len(w) >= 3}
				overlap = query_tokens & desc_tokens
				if overlap:
					score = int(round(60 * len(overlap) / max(len(query_tokens), 1)))
					match_kind = "similar"
		scored.append({
			"name": item["name"],
			"posting_date": item["posting_date"],
			"amount": item["amount"],
			"from_account": item["from_account"],
			"from_account_name": item["from_account_name"],
			"to_account": item["to_account"],
			"to_account_name": item["to_account_name"],
			"description": item["description"],
			"match_score": score,
			"match_kind": match_kind,
		})

	scored.sort(key=lambda x: (-x["match_score"], x["posting_date"] or ""), reverse=False)
	# Ensure descending date within same score bucket
	scored.sort(key=lambda x: (x["match_score"], x["posting_date"] or ""), reverse=True)
	return {"items": scored[:limit], "query": norm_query}


@frappe.whitelist(methods=["POST"])
def update_transaction(
	voucher,
	posting_date=None,
	amount=None,
	source_account=None,
	destination_account=None,
	description=None,
	tags=None,
	tx_type=None,
	family_company=None,
	family_tx_type=None,
	splits=None,
	is_refund=0,
	refund_of_voucher=None,
):
	"""
	Updates a submitted Journal Entry by cancelling it and creating/submitting an updated
	(amended) Journal Entry with the revised posting_date, amount, accounts, description, and tags.
	"""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	voucher = (voucher or "").strip()
	if not voucher or not frappe.db.exists("Journal Entry", voucher):
		frappe.throw(_("Journal Entry '{0}' does not exist.").format(voucher))

	old_je = frappe.get_doc("Journal Entry", voucher)
	if old_je.company != company:
		frappe.throw(
			_("Journal Entry '{0}' does not belong to Company '{1}'.").format(voucher, company),
			frappe.PermissionError,
		)
	if old_je.docstatus != 1:
		frappe.throw(_("Journal Entry '{0}' is not submitted.").format(voucher))
	if old_je.get("inter_company_journal_entry_reference"):
		frappe.throw(
			_("Mirrored split entry linked to {0} can only be edited from the primary company.").format(
				old_je.inter_company_journal_entry_reference
			)
		)

	ft_hit = frappe.db.sql(
		"""
		SELECT name, primary_journal_entry, counterparty_journal_entry
		FROM `tabFamily Transaction`
		WHERE docstatus = 1 AND (primary_journal_entry = %(v)s OR counterparty_journal_entry = %(v)s)
		LIMIT 1
		""",
		{"v": voucher},
		as_dict=True,
	)
	ft_existing = ft_hit[0] if ft_hit else None
	if ft_existing and ft_existing.primary_journal_entry != voucher:
		frappe.throw(_("Family Transactions can only be edited from the primary company."))

	prev_skip_rules = getattr(frappe.flags, "skip_family_automation_rules", False)
	frappe.flags.skip_family_automation_rules = True
	try:
		if splits:
			split_rows = _parse_splits_payload(splits)
			if split_rows and len(split_rows) > 0:
				hydrated_for_split = _hydrate_je_list([old_je])[0]
				amt = flt(amount, 2) if amount is not None and str(amount).strip() != "" else flt(old_je.total_debit, 2)
				if amt <= 0:
					frappe.throw(_("Amount must be greater than zero."))
				post_dt = str(getdate(posting_date)) if posting_date else str(old_je.posting_date)
				desc_val = (description if description is not None else old_je.user_remark) or ""
				inferred_old_type = _normalize_tx_type(hydrated_for_split.get("tx_type") or "Expense")
				eff_type = _normalize_tx_type(tx_type) if tx_type else (inferred_old_type or "Expense")
				main_side = "Dr" if eff_type == "Income" else "Cr"
				clean_splits = _normalize_split_rows(split_rows, main_side, amt, company=company)
				if eff_type == "Income":
					dep_acc = (destination_account or "").strip()
					_validate_account_belongs_to(dep_acc, company, _("Deposit To Account"))
				else:
					src_acc = (source_account or "").strip()
					_validate_account_belongs_to(src_acc, company, _("Paid From Account"))
				planned_mirrors = _plan_mirrored_split_entries(company, eff_type, clean_splits)
				qe_name = None
				if ft_existing:
					old_ft = frappe.get_doc("Family Transaction", ft_existing.name)
					old_ft.flags.ignore_permissions = True
					old_ft.cancel()
				else:
					_cancel_mirrored_split_entries(voucher)
					qe_name = frappe.db.get_value(
						"Quick Expense",
						{"journal_entry": voucher, "docstatus": 1, "company": company},
						"name",
					)
					if qe_name:
						qe = frappe.get_doc("Quick Expense", qe_name)
						qe.flags.ignore_permissions = True
						qe.cancel()
					else:
						old_je.ignore_linked_doctypes = ("Journal Entry",)
						old_je.flags.ignore_permissions = True
						old_je.cancel()
				new_je = frappe.new_doc("Journal Entry")
				new_je.voucher_type = "Journal Entry"
				new_je.company = company
				new_je.posting_date = post_dt
				new_je.user_remark = desc_val
				if not qe_name and not ft_existing:
					new_je.amended_from = old_je.name
				if main_side == "Dr":
					new_je.append("accounts", {"account": dep_acc, "debit_in_account_currency": amt})
				else:
					new_je.append("accounts", {"account": src_acc, "credit_in_account_currency": amt})
				for s in clean_splits:
					if s["dr_cr"] == "Dr":
						new_je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
					else:
						new_je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
				new_je.flags.ignore_permissions = True
				new_je.insert()
				new_je.submit()
				_relink_je_attachments(old_je.name, new_je.name)
				mirrored_entries = _create_mirrored_split_entries(
					new_je, planned_mirrors, post_dt, desc_val
				)
				if tags is not None:
					_apply_tags_to_je(new_je.name, _parse_csv_list(tags))
				else:
					existing_tags = _parse_csv_list(DocTags("Journal Entry").get_tags(old_je.name))
					if existing_tags:
						_apply_tags_to_je(new_je.name, existing_tags)
				updated_tx = _hydrate_je_list([new_je])[0]
				return {
					"ok": True,
					"old_voucher": voucher,
					"voucher": new_je.name,
					"transaction": updated_tx,
					"mirrored_entries": mirrored_entries,
				}

		hydrated_old = _hydrate_je_list([old_je])[0]
		new_date = str(getdate(posting_date)) if posting_date else str(old_je.posting_date)
		new_amt = flt(amount) if amount is not None and str(amount).strip() != "" else flt(hydrated_old.get("amount"))
		if new_amt <= 0:
			frappe.throw(_("Amount must be greater than zero."))

		new_desc = (old_je.user_remark or old_je.remark or "") if description is None else str(description).strip()
		tags_list = hydrated_old.get("tags", []) if tags is None else _parse_csv_list(tags)

		refund_flag = cint(is_refund)
		refund_ref = (refund_of_voucher or "").strip()
		if refund_flag:
			if refund_ref:
				if refund_ref == voucher:
					frappe.throw(_("A transaction cannot be marked as a refund of itself."))
				if not frappe.db.exists("Journal Entry", {"name": refund_ref, "company": company, "docstatus": 1}):
					frappe.throw(_("Linked Expense Journal Entry '{0}' was not found in '{1}'.").format(refund_ref, company))
				new_desc = _strip_refund_of_marker(new_desc)
				new_desc = f"{new_desc} [Refund of: {refund_ref}]".strip()
			if not any(t.lower() == "refund" for t in tags_list):
				tags_list.append("Refund")
		elif refund_of_voucher is not None:
			new_desc = _strip_refund_of_marker(new_desc)

		# Preserve multi-leg split accounts when editing metadata without passing replacement splits
		splits_is_empty_list = isinstance(splits, (list, tuple)) and len(splits) == 0
		if isinstance(splits, str):
			s_trim = splits.strip()
			if s_trim == "[]":
				splits_is_empty_list = True
		if (not splits or splits_is_empty_list) and hydrated_old.get("is_split") and not ft_existing:
			if amount is not None and str(amount).strip() != "" and abs(new_amt - flt(old_je.total_debit, 2)) > 0.01:
				frappe.throw(_("To change the amount of a split transaction, please provide updated split rows."))
			old_mirrors = frappe.get_all(
				"Journal Entry",
				filters={"inter_company_journal_entry_reference": old_je.name, "docstatus": 1},
				fields=["name", "company", "posting_date", "user_remark"],
				ignore_permissions=True,
			)
			old_je.ignore_linked_doctypes = ("Journal Entry",)
			old_je.flags.ignore_permissions = True
			old_je.cancel()
			new_je = frappe.new_doc("Journal Entry")
			new_je.voucher_type = old_je.voucher_type or "Journal Entry"
			new_je.company = company
			new_je.posting_date = new_date
			new_je.user_remark = new_desc
			new_je.amended_from = old_je.name
			for ln in (old_je.accounts or []):
				new_je.append(
					"accounts",
					{
						"account": ln.account,
						"debit_in_account_currency": flt(ln.debit_in_account_currency),
						"credit_in_account_currency": flt(ln.credit_in_account_currency),
						"party_type": ln.party_type,
						"party": ln.party,
						"cost_center": ln.cost_center,
						"user_remark": ln.user_remark,
					},
				)
			new_je.flags.ignore_permissions = True
			new_je.insert()
			new_je.submit()
			_relink_je_attachments(old_je.name, new_je.name)
			_apply_tags_to_je(new_je.name, tags_list)
			relinked_mirrors = []
			for om in old_mirrors:
				om_doc = frappe.get_doc("Journal Entry", om.name)
				om_doc.ignore_linked_doctypes = ("Journal Entry",)
				om_doc.flags.ignore_permissions = True
				om_doc.cancel()
				nm_doc = frappe.new_doc("Journal Entry")
				nm_doc.voucher_type = om_doc.voucher_type or "Journal Entry"
				nm_doc.company = om_doc.company
				nm_doc.posting_date = new_date
				nm_doc.user_remark = new_desc
				nm_doc.inter_company_journal_entry_reference = new_je.name
				nm_doc.amended_from = om_doc.name
				for ln in (om_doc.accounts or []):
					nm_doc.append(
						"accounts",
						{
							"account": ln.account,
							"debit_in_account_currency": flt(ln.debit_in_account_currency),
							"credit_in_account_currency": flt(ln.credit_in_account_currency),
							"party_type": ln.party_type,
							"party": ln.party,
							"cost_center": ln.cost_center,
							"user_remark": ln.user_remark,
						},
					)
				nm_doc.flags.ignore_permissions = True
				nm_doc.insert()
				nm_doc.submit()
				relinked_mirrors.append(nm_doc.name)
			updated_tx = _hydrate_je_list([new_je])[0]
			return {
				"ok": True,
				"old_voucher": voucher,
				"voucher": new_je.name,
				"transaction": updated_tx,
				"mirrored_entries": relinked_mirrors,
			}

		raw_tx_type = (tx_type or "").strip()
		if raw_tx_type.lower() == "regular":
			norm_type = "Regular"
		elif raw_tx_type:
			norm_type = _normalize_tx_type(raw_tx_type)
		else:
			norm_type = "Family" if ft_existing else ""
		family_company = (family_company or "").strip()
		family_tx_type = (family_tx_type or "").strip()

		if norm_type not in ("Family", "Regular"):
			chk_src = (source_account or hydrated_old.get("from_account") or "").strip()
			chk_dst = (destination_account or hydrated_old.get("to_account") or "").strip()
			src_fam = _resolve_family_mapping_for_account(company, chk_src)
			dst_fam = _resolve_family_mapping_for_account(company, chk_dst)
			if src_fam and dst_fam and src_fam.family_company != dst_fam.family_company:
				frappe.throw(
					_("Direct transfers between two family clearing accounts ({0} and {1}) are not supported. Record each family company transaction separately.").format(
						src_fam.family_company, dst_fam.family_company
					)
				)
			if dst_fam:
				norm_type = "Family"
				family_company = dst_fam.family_company
				family_tx_type = family_tx_type or "Expense Paid on Behalf"
				source_account = chk_src
			elif src_fam:
				norm_type = "Family"
				family_company = src_fam.family_company
				family_tx_type = family_tx_type or "Settlement Received"
				source_account = chk_dst

		if norm_type == "Family":
			from family_erp.utils.family_group import get_group_settings_for_company

			settings = get_group_settings_for_company(company)
			if company != settings.primary_company:
				frappe.throw(
					_("Inter-company Family Transactions can only be created from {0}.").format(
						settings.primary_company
					),
					frappe.PermissionError,
				)
			mapped = [m.family_company for m in settings.company_mappings if m.family_company]
			if not family_company or family_company not in mapped:
				frappe.throw(_("Invalid Family Company '{0}'.").format(family_company))
			new_src = (source_account or hydrated_old.get("family_funding_account") or hydrated_old.get("from_account") or "").strip()
			if _is_clearing_account_name(new_src):
				alt_src = (hydrated_old.get("family_funding_account") or "").strip()
				if alt_src and not _is_clearing_account_name(alt_src):
					new_src = alt_src
				else:
					frappe.throw(_("Funding Account '{0}' cannot be an inter-company clearing account (Due from/to).").format(new_src))
			_validate_account_belongs_to(new_src, company, "Funding Account")

			old_ft_tx_type = None
			old_ft_counterparty = None
			if ft_existing:
				old_ft = frappe.get_doc("Family Transaction", ft_existing.name)
				if family_company == old_ft.family_company:
					old_ft_tx_type = old_ft.transaction_type
					old_ft_counterparty = old_ft.counterparty_account
				old_ft.flags.ignore_permissions = True
				old_ft.cancel()
			else:
				qe_name = frappe.db.get_value(
					"Quick Expense",
					{"journal_entry": voucher, "docstatus": 1, "company": company},
					"name",
				)
				if qe_name:
					qe = frappe.get_doc("Quick Expense", qe_name)
					qe.flags.ignore_permissions = True
					qe.cancel()
				else:
					_cancel_mirrored_split_entries(voucher)
					old_je.ignore_linked_doctypes = ("Journal Entry",)
					old_je.flags.ignore_permissions = True
					old_je.cancel()

			new_dst_fam = (destination_account or "").strip()
			if new_dst_fam and frappe.db.get_value("Account", new_dst_fam, "company") != family_company:
				new_dst_fam = ""

			new_ft = frappe.new_doc("Family Transaction")
			new_ft.posting_date = new_date
			effective_ft_type = family_tx_type or old_ft_tx_type or "Expense Paid on Behalf"
			new_ft.transaction_type = effective_ft_type
			new_ft.primary_company = company
			new_ft.funding_account = new_src
			new_ft.family_company = family_company
			preserve_cp = old_ft_counterparty if (old_ft_tx_type and effective_ft_type == old_ft_tx_type) else None
			new_ft.counterparty_account = new_dst_fam or preserve_cp or None
			new_ft.amount = new_amt
			new_ft.description = new_desc
			new_ft.flags.ignore_permissions = True
			new_ft.insert()
			new_ft.submit()

			_relink_je_attachments(old_je.name, new_ft.primary_journal_entry)
			_apply_tags_to_je(new_ft.primary_journal_entry, tags_list)

			new_je = frappe.get_doc("Journal Entry", new_ft.primary_journal_entry)
			updated_tx = _hydrate_je_list([new_je])[0]
			return {
				"ok": True,
				"old_voucher": voucher,
				"voucher": new_je.name,
				"transaction": updated_tx,
			}

		new_src = (source_account or hydrated_old.get("from_account") or "").strip()
		new_dst = (destination_account or hydrated_old.get("to_account") or "").strip()
		_validate_account_belongs_to(new_src, company, "Source Account")
		_validate_account_belongs_to(new_dst, company, "Destination Account")
		if new_src == new_dst:
			frappe.throw(_("Source Account and Destination Account cannot be the same."))

		qe_name = None
		if ft_existing:
			old_ft = frappe.get_doc("Family Transaction", ft_existing.name)
			old_ft.flags.ignore_permissions = True
			old_ft.cancel()
		else:
			qe_name = frappe.db.get_value(
				"Quick Expense",
				{"journal_entry": voucher, "docstatus": 1, "company": company},
				"name",
			)
			if qe_name:
				qe = frappe.get_doc("Quick Expense", qe_name)
				qe.flags.ignore_permissions = True
				qe.cancel()
			else:
				_cancel_mirrored_split_entries(voucher)
				old_je.ignore_linked_doctypes = ("Journal Entry",)
				old_je.flags.ignore_permissions = True
				old_je.cancel()

		new_je = frappe.new_doc("Journal Entry")
		new_je.voucher_type = old_je.voucher_type or "Journal Entry"
		new_je.company = company
		new_je.posting_date = new_date
		new_je.user_remark = new_desc or f"{new_src} -> {new_dst}"
		if not qe_name and not ft_existing:
			new_je.amended_from = old_je.name
		new_je.append(
			"accounts",
			{
				"account": new_dst,
				"debit_in_account_currency": new_amt,
				"credit_in_account_currency": 0,
			},
		)
		new_je.append(
			"accounts",
			{
				"account": new_src,
				"debit_in_account_currency": 0,
				"credit_in_account_currency": new_amt,
			},
		)
		new_je.flags.ignore_permissions = True
		new_je.insert()
		new_je.submit()

		_relink_je_attachments(old_je.name, new_je.name)
		# Auto-clear 'Needs Categorization' once recategorized away from Uncategorized accounts
		_final_tags = list(tags_list or [])
		if any(t.lower() == "needs categorization" for t in _final_tags):
			_is_still_uncat = any(
				(frappe.db.get_value("Account", acc_name, "account_name") or "")
				in ("Uncategorized Expense", "Uncategorized Income")
				for acc_name in (new_src, new_dst)
				if acc_name
			)
			if not _is_still_uncat:
				_final_tags = [t for t in _final_tags if t.lower() != "needs categorization"]
		_apply_tags_to_je(new_je.name, _final_tags)

		updated_tx = _hydrate_je_list([new_je])[0]
		return {
			"ok": True,
			"old_voucher": voucher,
			"voucher": new_je.name,
			"transaction": updated_tx,
		}
	finally:
		frappe.flags.skip_family_automation_rules = prev_skip_rules


@frappe.whitelist(methods=["POST"])
def delete_transaction(voucher=None, voucher_no=None):
	"""
	Cancels a submitted Journal Entry (or its linked Quick Expense / Family Transaction)
	strictly scoped to the user's locked Company. Requires Family Portal User or System Manager.
	"""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	voucher_no = (voucher or voucher_no or "").strip()
	if not voucher_no or not frappe.db.exists("Journal Entry", voucher_no):
		frappe.throw(_("Journal Entry '{0}' does not exist.").format(voucher_no))

	je = frappe.get_doc("Journal Entry", voucher_no)
	if je.company != company:
		frappe.throw(
			_("Journal Entry '{0}' does not belong to Company '{1}'.").format(voucher_no, company),
			frappe.PermissionError,
		)
	if je.docstatus != 1:
		frappe.throw(_("Journal Entry '{0}' is not submitted.").format(voucher_no))
	if je.get("inter_company_journal_entry_reference"):
		frappe.throw(
			_("Mirrored split entry linked to {0} can only be cancelled from the primary company.").format(
				je.inter_company_journal_entry_reference
			),
			frappe.PermissionError,
		)

	qe_name = frappe.db.get_value(
		"Quick Expense",
		{"journal_entry": voucher_no, "docstatus": 1, "company": company},
		"name",
	)
	if qe_name:
		qe = frappe.get_doc("Quick Expense", qe_name)
		qe.flags.ignore_permissions = True
		qe.cancel()
		return {
			"ok": True,
			"status": "cancelled",
			"doctype": "Quick Expense",
			"name": qe.name,
			"voucher": voucher_no,
			"voucher_no": voucher_no,
		}

	ft_name = frappe.db.sql(
		"""
		SELECT name, primary_company
		FROM `tabFamily Transaction`
		WHERE docstatus = 1
			AND (primary_journal_entry = %(v)s OR counterparty_journal_entry = %(v)s)
		LIMIT 1
		""",
		{"v": voucher_no},
		as_dict=True,
	)
	if ft_name:
		if ft_name[0].primary_company != company:
			frappe.throw(
				_("Only the primary company ({0}) can cancel inter-company transaction {1}.").format(
					ft_name[0].primary_company, ft_name[0].name
				),
				frappe.PermissionError,
			)
		ft = frappe.get_doc("Family Transaction", ft_name[0].name)
		ft.flags.ignore_permissions = True
		ft.cancel()
		return {
			"ok": True,
			"status": "cancelled",
			"doctype": "Family Transaction",
			"name": ft.name,
			"voucher": voucher_no,
			"voucher_no": voucher_no,
		}

	cancelled_mirrored = _cancel_mirrored_split_entries(voucher_no)
	if cancelled_mirrored:
		je.ignore_linked_doctypes = ("Journal Entry",)
	je.flags.ignore_permissions = True
	je.cancel()
	return {
		"ok": True,
		"status": "cancelled",
		"doctype": "Journal Entry",
		"name": je.name,
		"voucher": voucher_no,
		"voucher_no": voucher_no,
		"cancelled_mirrored": cancelled_mirrored,
	}


# --- Templates ---

def _serialize_template(row):
	d = dict(row)
	d["tx_type"] = _normalize_tx_type(d.get("tx_type") or "Expense")
	d["default_amount"] = flt(d.get("default_amount"), 2)
	d["tags_list"] = _parse_csv_list(d.get("default_tags"))
	d["aliases_list"] = _parse_csv_list(d.get("audio_aliases"), split_newlines=True)
	return d


@frappe.whitelist()
def get_templates():
	"""Returns all Family Transaction Template records for the user's locked Company."""
	company, can_write = _resolve_portal_company()
	rows = frappe.get_all(
		"Family Transaction Template",
		filters={"company": company},
		fields=[
			"name",
			"company",
			"template_name",
			"tx_type",
			"from_account",
			"to_account",
			"family_company",
			"family_tx_type",
			"default_amount",
			"description",
			"default_tags",
			"audio_aliases",
		],
		order_by="template_name asc",
	)
	return {
		"items": [_serialize_template(r) for r in rows],
		"can_write": can_write,
	}


@frappe.whitelist(methods=["POST"])
def save_template(
	template_name,
	tx_type="Withdrawal",
	from_account=None,
	to_account=None,
	family_company=None,
	family_tx_type=None,
	default_amount=0,
	description="",
	default_tags="",
	audio_aliases="",
	name=None,
):
	"""Creates or updates a Family Transaction Template strictly scoped to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	template_name = (template_name or "").strip()
	if not template_name:
		frappe.throw(_("Template Name is required."))

	tx_type = _normalize_tx_type(tx_type or "Expense")
	if tx_type not in ("Expense", "Income", "Transfer", "Family"):
		frappe.throw(_("Invalid transaction type: {0}").format(tx_type))

	if tx_type == "Family" or family_company:
		from family_erp.utils.family_group import get_group_settings_for_company

		settings = get_group_settings_for_company(company)
		if company != settings.primary_company:
			frappe.throw(
				_("Family templates can only be created from {0}.").format(settings.primary_company),
				frappe.PermissionError,
			)
		if family_company:
			mapped = [m.family_company for m in settings.company_mappings if m.family_company]
			if family_company not in mapped:
				frappe.throw(_("Invalid Family Company '{0}'.").format(family_company))

	if from_account:
		_validate_account_belongs_to(from_account, company, "From Account")
	if to_account:
		target_company = family_company if (tx_type == "Family" and family_company) else company
		_validate_account_belongs_to(to_account, target_company, "To Account")

	if name:
		if not frappe.db.exists("Family Transaction Template", name):
			frappe.throw(_("Template '{0}' does not exist.").format(name))
		doc = frappe.get_doc("Family Transaction Template", name)
		if doc.company != company:
			frappe.throw(_("Template does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Family Transaction Template")
		doc.company = company

	doc.template_name = template_name
	doc.tx_type = tx_type
	doc.from_account = from_account or None
	doc.to_account = to_account or None
	doc.family_company = family_company or None
	doc.family_tx_type = family_tx_type or None
	doc.default_amount = flt(default_amount)
	doc.description = (description or "").strip()
	doc.default_tags = ", ".join(_parse_csv_list(default_tags))
	doc.audio_aliases = (audio_aliases or "").strip()
	doc.flags.ignore_permissions = True
	doc.save()

	return _serialize_template(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def delete_template(name):
	"""Deletes a Family Transaction Template belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if not name or not frappe.db.exists("Family Transaction Template", name):
		frappe.throw(_("Template '{0}' does not exist.").format(name))
	doc_company = frappe.db.get_value("Family Transaction Template", name, "company")
	if doc_company != company:
		frappe.throw(_("Template does not belong to Company '{0}'.").format(company), frappe.PermissionError)

	frappe.delete_doc("Family Transaction Template", name, ignore_permissions=True)
	return {"status": "deleted", "name": name}


# --- Tags & To-Do ---

@frappe.whitelist()
def get_tags():
	"""Returns all Family Portal Tag records for the user's locked Company."""
	company, can_write = _resolve_portal_company()
	rows = frappe.get_all(
		"Family Portal Tag",
		filters={"company": company},
		fields=["name", "company", "tag_name", "is_todo", "color"],
		order_by="is_todo desc, tag_name asc",
	)
	for r in rows:
		r["is_todo"] = cint(r.get("is_todo"))
	return {"items": rows, "can_write": can_write}


@frappe.whitelist(methods=["POST"])
def save_tag(tag_name, is_todo=0, color="#2563eb", name=None):
	"""Creates or updates a Family Portal Tag (unique per company + tag_name)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	tag_name = (tag_name or "").strip()
	if not tag_name or "," in tag_name:
		frappe.throw(_("Tag Name is required and cannot contain commas."))

	dup_filters = {"company": company, "tag_name": tag_name}
	if name:
		dup_filters["name"] = ["!=", name]
	if frappe.db.exists("Family Portal Tag", dup_filters):
		frappe.throw(_("Tag '{0}' already exists for {1}.").format(tag_name, company))

	if name:
		if not frappe.db.exists("Family Portal Tag", name):
			frappe.throw(_("Tag '{0}' does not exist.").format(name))
		doc = frappe.get_doc("Family Portal Tag", name)
		if doc.company != company:
			frappe.throw(_("Tag does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Family Portal Tag")
		doc.company = company

	doc.tag_name = tag_name
	doc.is_todo = 1 if cint(is_todo) else 0
	doc.color = (color or "#2563eb").strip()
	doc.flags.ignore_permissions = True
	doc.save()

	return {
		"name": doc.name,
		"company": doc.company,
		"tag_name": doc.tag_name,
		"is_todo": cint(doc.is_todo),
		"color": doc.color,
	}


@frappe.whitelist(methods=["POST"])
def delete_tag(name):
	"""Deletes a Family Portal Tag belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if not name or not frappe.db.exists("Family Portal Tag", name):
		frappe.throw(_("Tag '{0}' does not exist.").format(name))
	doc_company = frappe.db.get_value("Family Portal Tag", name, "company")
	if doc_company != company:
		frappe.throw(_("Tag does not belong to Company '{0}'.").format(company), frappe.PermissionError)

	frappe.delete_doc("Family Portal Tag", name, ignore_permissions=True)
	return {"status": "deleted", "name": name}


@frappe.whitelist(methods=["POST"])
def toggle_transaction_tag(voucher_no, tag_name, action="toggle"):
	"""Adds or removes tag_name on Journal Entry._user_tags for a JE in the locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	voucher_no = (voucher_no or "").strip()
	tag_name = (tag_name or "").strip()
	action = (action or "toggle").strip().lower()

	if not tag_name or "," in tag_name:
		frappe.throw(_("Valid tag_name without commas is required."))
	if action not in ("toggle", "add", "remove"):
		frappe.throw(_("Invalid action: {0}").format(action))
	if not voucher_no or not frappe.db.exists("Journal Entry", voucher_no):
		frappe.throw(_("Journal Entry '{0}' does not exist.").format(voucher_no))

	je_company, docstatus = frappe.db.get_value("Journal Entry", voucher_no, ["company", "docstatus"])
	if je_company != company:
		frappe.throw(
			_("Journal Entry '{0}' does not belong to Company '{1}'.").format(voucher_no, company),
			frappe.PermissionError,
		)
	if docstatus != 1:
		frappe.throw(_("Journal Entry '{0}' is not submitted.").format(voucher_no))

	doc_tags = DocTags("Journal Entry")
	current = _parse_csv_list(doc_tags.get_tags(voucher_no))
	has_tag = any(t.lower() == tag_name.lower() for t in current)

	if action == "add" or (action == "toggle" and not has_tag):
		doc_tags.add(voucher_no, tag_name)
	elif action == "remove" or (action == "toggle" and has_tag):
		for existing in [t for t in current if t.lower() == tag_name.lower()]:
			doc_tags.remove(voucher_no, existing)

	updated = _parse_csv_list(doc_tags.get_tags(voucher_no))
	return {"voucher_no": voucher_no, "tags": updated}


# --- Phase 3A: Accounts Overview, Balance Adjust, Budgets & Preferences ---

DEFAULT_QUICK_AMOUNTS = "100,250,500,1000,2000,5000"


def _parse_json_list(val):
	if not val:
		return []
	if isinstance(val, list):
		return [str(x).strip() for x in val if str(x).strip()]
	try:
		parsed = json.loads(val)
		if isinstance(parsed, list):
			return [str(x).strip() for x in parsed if str(x).strip()]
	except Exception as exc:
		frappe.logger("family_erp").warning(f"Failed to parse JSON list preference: {exc}")
	return [x.strip() for x in str(val).split(",") if x.strip()]


def _get_user_preferences(user, company):
	row = frappe.db.get_value(
		"Family Portal Preference",
		{"user": user, "company": company},
		["name", "quick_amounts", "default_from_account", "pinned_accounts", "hidden_cards"],
		as_dict=True,
	)
	quick_str = (row.quick_amounts if row and row.quick_amounts else DEFAULT_QUICK_AMOUNTS).strip()
	quick_list = []
	for part in quick_str.split(","):
		try:
			num = flt(part.strip())
			if num > 0:
				quick_list.append(num)
		except Exception as exc:
			frappe.logger("family_erp").warning(f"Skipping invalid quick_amount '{part}': {exc}")
	if not quick_list:
		quick_list = [100, 250, 500, 1000, 2000, 5000]

	return {
		"name": row.name if row else None,
		"user": user,
		"company": company,
		"quick_amounts": quick_str,
		"quick_amounts_list": quick_list,
		"default_from_account": (row.default_from_account if row else None) or "",
		"pinned_accounts": _parse_json_list(row.pinned_accounts if row else None),
		"hidden_cards": _parse_json_list(row.hidden_cards if row else None),
	}


def _find_adjustment_account(company, exclude_account):
	preferred = [
		"Reconciliation Adjustments",
		"Temporary Opening",
		"Opening Balance Equity",
		"Round Off",
		"Miscellaneous Expenses",
	]
	for acc_name in preferred:
		match = frappe.db.get_value(
			"Account",
			{"company": company, "account_name": acc_name, "is_group": 0, "disabled": 0, "name": ["!=", exclude_account]},
			"name",
		)
		if match:
			return match
	fallback = frappe.db.sql(
		"""
		SELECT name FROM `tabAccount`
		WHERE company = %(company)s
			AND is_group = 0
			AND disabled = 0
			AND name != %(excl)s
			AND root_type IN ('Equity', 'Expense')
		ORDER BY FIELD(root_type, 'Equity', 'Expense'), account_name ASC
		LIMIT 1
		""",
		{"company": company, "excl": exclude_account},
	)
	if fallback:
		return fallback[0][0]
	frappe.throw(_("No adjustment / offset account found in Company '{0}'.").format(company))


MONTH_ABBR = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _compute_monthly_trend(company, today_str):
	"""Computes last 12 calendar months ending in today_str's month, capped at posting_date <= today_str."""
	today_d = getdate(today_str)
	end_year, end_month = today_d.year, today_d.month

	months_12 = []
	for back in range(11, -1, -1):
		total_m = (end_year * 12 + (end_month - 1)) - back
		y, m0 = divmod(total_m, 12)
		m = m0 + 1
		months_12.append((y, m, f"{y:04d}-{m:02d}"))

	trend_start = f"{months_12[0][0]:04d}-{months_12[0][1]:02d}-01"
	rows = frappe.db.sql(
		"""
		SELECT
			DATE_FORMAT(gle.posting_date, '%%Y-%%m') AS ym,
			acc.root_type,
			COALESCE(SUM(CASE WHEN acc.root_type = 'Income' THEN gle.credit - gle.debit ELSE gle.debit - gle.credit END), 0) AS amt
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type IN ('Income', 'Expense')
			AND gle.posting_date BETWEEN %(trend_start)s AND %(today)s
		GROUP BY DATE_FORMAT(gle.posting_date, '%%Y-%%m'), acc.root_type
		""",
		{"company": company, "trend_start": trend_start, "today": today_str},
		as_dict=True,
	)

	agg = {}
	for r in rows:
		ym = r.get("ym")
		if not ym:
			continue
		entry = agg.setdefault(ym, {"Income": 0.0, "Expense": 0.0})
		if r.get("root_type") in ("Income", "Expense"):
			entry[r["root_type"]] = flt(r.get("amt"), 2)

	trend = []
	for y, m, ym in months_12:
		inc = round(agg.get(ym, {}).get("Income", 0.0), 2)
		exp = round(agg.get(ym, {}).get("Expense", 0.0), 2)
		surplus = round(inc - exp, 2)
		trend.append({
			"month": ym,
			"short_label": MONTH_ABBR[m],
			"label": f"{MONTH_ABBR[m]} '{str(y)[2:]}",
			"income": inc,
			"expense": exp,
			"surplus": surplus,
		})
	return trend


def _format_category_rows(rows_subset, abbr_suffix=""):
	total = sum(flt(r.amount) for r in rows_subset if flt(r.amount) > 0)
	out = []
	for r in rows_subset:
		amt = flt(r.amount, 2)
		if amt <= 0:
			continue
		raw_label = (r.get("account_name") or r.get("account") or "").strip()
		if abbr_suffix and raw_label.endswith(abbr_suffix):
			raw_label = raw_label[: -len(abbr_suffix)].strip()
		parent_acct = (r.get("parent_account") or "").strip()
		parent_lbl = (r.get("parent_label") or "").strip()
		if abbr_suffix and parent_lbl.endswith(abbr_suffix):
			parent_lbl = parent_lbl[: -len(abbr_suffix)].strip()
		out.append({
			"account": r.account,
			"label": raw_label,
			"parent_account": parent_acct,
			"parent_label": parent_lbl or raw_label,
			"amount": amt,
			"pct": round((amt / total) * 100, 1) if total > 0 else 0.0,
		})
	out.sort(key=lambda x: (-x["amount"], x["label"]))
	return out


def _compute_monthly_categories(company, today_str, abbr_suffix=""):
	'''Computes 12-month Income & Expenditure category breakdowns ending in today_str's month.'''
	today_d = getdate(today_str)
	end_year, end_month = today_d.year, today_d.month

	months_12 = []
	for back in range(11, -1, -1):
		total_m = (end_year * 12 + (end_month - 1)) - back
		y, m0 = divmod(total_m, 12)
		months_12.append(f"{y:04d}-{m0 + 1:02d}")

	trend_start = f"{months_12[0]}-01"
	rows = frappe.db.sql(
		'''
		SELECT
			DATE_FORMAT(gle.posting_date, '%%Y-%%m') AS ym,
			acc.root_type,
			gle.account AS account,
			acc.account_name,
			acc.parent_account,
			COALESCE(pacc.account_name, '') AS parent_label,
			ROUND(
				SUM(
					CASE
						WHEN acc.root_type = 'Income' THEN gle.credit - gle.debit
						ELSE gle.debit - gle.credit
					END
				),
				2
			) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON gle.account = acc.name
		LEFT JOIN `tabAccount` pacc ON acc.parent_account = pacc.name
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type IN ('Income', 'Expense')
			AND gle.posting_date BETWEEN %(trend_start)s AND %(today)s
		GROUP BY DATE_FORMAT(gle.posting_date, '%%Y-%%m'), acc.root_type, gle.account, acc.account_name, acc.parent_account, pacc.account_name
		HAVING amount > 0
		ORDER BY ym ASC, acc.root_type ASC, amount DESC, acc.account_name ASC
		''',
		{"company": company, "trend_start": trend_start, "today": today_str},
		as_dict=True,
	)

	grouped = {ym: {"Income": [], "Expense": []} for ym in months_12}
	for r in rows:
		ym = r.get("ym")
		rt = r.get("root_type")
		if ym in grouped and rt in ("Income", "Expense"):
			grouped[ym][rt].append(r)

	monthly_categories = {}
	for ym in months_12:
		monthly_categories[ym] = {
			"income": _format_category_rows(grouped[ym]["Income"], abbr_suffix),
			"expense": _format_category_rows(grouped[ym]["Expense"], abbr_suffix),
		}
	return monthly_categories


def _resolve_month_and_fy(month=None):
	today_str = nowdate()
	target_month = (month or today_str[:7]).strip()
	try:
		anchor = getdate(f"{target_month}-01")
	except Exception:
		anchor = getdate(today_str)
		target_month = today_str[:7]
	month_start = str(get_first_day(anchor))
	month_end = str(get_last_day(anchor))
	fy_start_year = anchor.year if anchor.month >= 4 else anchor.year - 1
	fy_start = f"{fy_start_year}-04-01"
	fy_end = f"{fy_start_year + 1}-03-31"
	return target_month, month_start, month_end, fy_start, fy_end


def _compute_budgets(company, month=None):
	target_month, m_start, m_end, fy_start, fy_end = _resolve_month_and_fy(month)
	budgets = frappe.get_all(
		"Family Budget Limit",
		filters={"company": company, "is_active": 1},
		fields=["name", "budget_name", "expense_account", "period_type", "limit_amount", "alert_pct", "rollover_enabled", "is_active"],
		order_by="budget_name asc",
	)
	if not budgets:
		return []

	acc_names = tuple({b.expense_account for b in budgets if b.expense_account})
	acc_labels = {}
	if acc_names:
		for r in frappe.get_all(
			"Account",
			filters={"name": ["in", list(acc_names)]},
			fields=["name", "account_name"],
		):
			acc_labels[r.name] = r.account_name

	today_d = getdate(today())

	def _spent_map(start_d, end_d):
		capped_end = min(getdate(end_d), today_d)
		if getdate(start_d) > capped_end:
			return {}
		rows = frappe.db.sql(
			"""
			SELECT account, COALESCE(SUM(debit - credit), 0) AS spent
			FROM `tabGL Entry`
			WHERE company = %(company)s
				AND is_cancelled = 0
				AND voucher_type != 'Period Closing Voucher'
				AND account IN %(accounts)s
				AND posting_date BETWEEN %(s)s AND %(e)s
			GROUP BY account
			""",
			{"company": company, "accounts": acc_names, "s": start_d, "e": str(capped_end)},
			as_dict=True,
		)
		return {r.account: flt(r.spent, 2) for r in rows}

	monthly_spent = _spent_map(m_start, m_end) if acc_names else {}
	yearly_spent = _spent_map(fy_start, fy_end) if acc_names else {}
	has_rollover = any(cint(b.rollover_enabled) and b.period_type == "Monthly" for b in budgets)
	if has_rollover and acc_names:
		prev_end = add_days(getdate(m_start), -1)
		prev_start = get_first_day(prev_end)
		prev_monthly_spent = _spent_map(str(prev_start), str(prev_end))
	else:
		prev_monthly_spent = {}

	out = []
	for b in budgets:
		limit_amt = flt(b.limit_amount, 2)
		alert_pct = flt(b.alert_pct) if flt(b.alert_pct) > 0 else 80.0
		rollover_enabled = bool(cint(b.rollover_enabled))
		rollover_carry = 0.0
		if rollover_enabled and b.period_type == "Monthly":
			prev_sp = prev_monthly_spent.get(b.expense_account, 0.0)
			rollover_carry = round(max(0.0, limit_amt - prev_sp), 2)
		effective_limit = round(limit_amt + rollover_carry, 2)
		spent = yearly_spent.get(b.expense_account, 0.0) if b.period_type == "Yearly" else monthly_spent.get(b.expense_account, 0.0)
		remaining = flt(effective_limit - spent, 2)
		pct = round((spent / effective_limit) * 100, 1) if effective_limit > 0 else 0.0
		if spent > effective_limit:
			status = "over"
		elif pct >= alert_pct:
			status = "warning"
		else:
			status = "ok"

		out.append({
			"name": b.name,
			"budget_name": b.budget_name,
			"expense_account": b.expense_account,
			"expense_account_name": acc_labels.get(b.expense_account, b.expense_account),
			"period_type": b.period_type,
			"limit_amount": limit_amt,
			"effective_limit": effective_limit,
			"rollover_carry": rollover_carry,
			"alert_pct": alert_pct,
			"rollover_enabled": 1 if rollover_enabled else 0,
			"spent": spent,
			"remaining": remaining,
			"percent_used": pct,
			"status": status,
			"month": target_month,
			"is_active": cint(b.is_active),
		})
	return out


@frappe.whitelist()
def get_accounts_overview(as_on_date=None, include_archived=0):
	"""Returns non-group accounts with live balances (Dr-Cr for Asset, Cr-Dr for Liability/Equity) and pin status."""
	company, can_write = _resolve_portal_company()
	prefs = _get_user_preferences(frappe.session.user, company)
	pinned_set = set(prefs["pinned_accounts"])
	effective_as_on = str(getdate(as_on_date)) if as_on_date else today()
	show_archived = bool(cint(include_archived))
	having_clause = "" if show_archived else "HAVING acc.disabled = 0 OR ABS(raw_dr_cr) >= 0.01"

	rows = frappe.db.sql(
		f"""
		SELECT
			acc.name,
			acc.account_name,
			acc.account_type,
			acc.root_type,
			acc.parent_account,
			acc.disabled,
			ROUND(COALESCE(SUM(gle.debit - gle.credit), 0), 2) AS raw_dr_cr,
			COUNT(gle.name) AS tx_count,
			MAX(gle.posting_date) AS last_date
		FROM `tabAccount` acc
		LEFT JOIN `tabGL Entry` gle
			ON gle.account = acc.name
			AND gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.posting_date <= %(as_on_date)s
		WHERE acc.company = %(company)s
			AND acc.is_group = 0
			AND (
				acc.account_type IN ('Bank', 'Cash', 'Receivable', 'Payable')
				OR {CREDIT_CARD_SQL}
				OR acc.root_type IN ('Asset', 'Liability', 'Income', 'Expense', 'Equity')
			)
		GROUP BY acc.name, acc.account_name, acc.account_type, acc.root_type, acc.parent_account, acc.disabled
		{having_clause}
		ORDER BY acc.root_type ASC, acc.account_type DESC, acc.account_name ASC
		""",
		{"company": company, "as_on_date": effective_as_on},
		as_dict=True,
	)

	items = []
	for r in rows:
		raw_val = flt(r.raw_dr_cr, 2)
		bal = flt(-raw_val, 2) if r.root_type in ("Liability", "Equity", "Income") else raw_val
		is_archived = bool(cint(r.disabled))
		# Skip inactive/unused non-liquid zero accounts with 0 transactions (unless archived)
		if not is_archived and not _is_liquid_account(r) and r.tx_count == 0 and abs(bal) < 0.01:
			continue
		items.append({
			"name": r.name,
			"account_name": r.account_name,
			"account_type": r.account_type or "",
			"root_type": r.root_type or "",
			"parent_account": r.parent_account or "",
			"group_label": _classify_account_group(r),
			"balance": bal,
			"tx_count": int(r.tx_count),
			"last_date": str(r.last_date) if r.last_date else None,
			"is_pinned": r.name in pinned_set,
			"disabled": int(is_archived),
			"is_archived": is_archived,
		})

	items.sort(key=lambda x: (0 if x["is_pinned"] else 1, 1 if x["is_archived"] else 0, x["group_label"], x["account_name"]))
	return {"items": items, "can_write": can_write, "company": company}


@frappe.whitelist(methods=["POST"])
def toggle_account_archive(account, archive=1):
	"""Archive (disable) a zero-balance leaf Account, or unarchive (re-enable) an archived Account."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	acc_doc = _validate_account_belongs_to(account, company, "Account")
	doc = frappe.get_doc("Account", acc_doc.name)
	if cint(doc.is_group):
		frappe.throw(_("Group accounts cannot be archived."))

	do_archive = bool(cint(archive))
	raw_res = frappe.db.sql(
		"""
		SELECT ROUND(COALESCE(SUM(debit - credit), 0), 2)
		FROM `tabGL Entry`
		WHERE account = %s AND company = %s AND is_cancelled = 0
		""",
		(doc.name, company),
	)
	raw_bal = flt(raw_res[0][0] if raw_res else 0, 2)
	live_bal = flt(-raw_bal, 2) if doc.root_type in ("Liability", "Equity", "Income") else raw_bal

	if do_archive and abs(raw_bal) >= 0.01:
		frappe.throw(
			_("Only zero-balance accounts can be archived. Current balance for {0} is ₹{1:,.2f}.").format(
				doc.account_name or doc.name, live_bal
			)
		)

	prev_ignore = frappe.flags.ignore_permissions
	try:
		frappe.flags.ignore_permissions = True
		doc.disabled = 1 if do_archive else 0
		doc.flags.ignore_permissions = True
		doc.save()
	finally:
		frappe.flags.ignore_permissions = prev_ignore

	prefs = _get_user_preferences(frappe.session.user, company)
	pinned = list(prefs["pinned_accounts"])
	if do_archive and doc.name in pinned:
		pinned = [p for p in pinned if p != doc.name]
		save_preferences(pinned_accounts=pinned)

	return {
		"ok": True,
		"account": doc.name,
		"account_name": doc.account_name or doc.name,
		"is_archived": do_archive,
		"balance": live_bal,
		"pinned_accounts": pinned,
	}


@frappe.whitelist(methods=["POST"])
def adjust_account_balance(account, target_balance, posting_date=None, description="Balance Adjustment"):
	"""Creates and submits a balancing Journal Entry to bring account to target_balance."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	acc_doc = _validate_account_belongs_to(account, company, "Account")
	target_val = flt(target_balance, 2)
	posting_date = str(getdate(posting_date)) if posting_date else today()
	description = (description or "Balance Adjustment").strip()

	raw_res = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(debit - credit), 0)
		FROM `tabGL Entry`
		WHERE company = %(company)s
			AND account = %(account)s
			AND is_cancelled = 0
			AND posting_date <= %(posting_date)s
		""",
		{"company": company, "account": account, "posting_date": posting_date},
	)
	raw_dr_cr = flt(raw_res[0][0], 2) if raw_res else 0.0
	is_credit_normal = acc_doc.root_type in ("Liability", "Equity", "Income")
	current_balance = flt(-raw_dr_cr, 2) if is_credit_normal else raw_dr_cr
	diff = flt(target_val - current_balance, 2)

	if abs(diff) < 0.01:
		return {
			"adjusted": False,
			"message": "Balance already matches",
			"previous_balance": current_balance,
			"new_balance": current_balance,
		}

	offset_account = _find_adjustment_account(company, account)
	abs_diff = abs(diff)

	# Determine debit/credit direction based on normal balance side
	increase_debit_side = (diff > 0 and not is_credit_normal) or (diff < 0 and is_credit_normal)

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = company
	je.posting_date = posting_date
	je.user_remark = f"{description}: {acc_doc.name} ({current_balance} -> {target_val})"
	if increase_debit_side:
		je.append("accounts", {"account": account, "debit_in_account_currency": abs_diff, "credit_in_account_currency": 0})
		je.append("accounts", {"account": offset_account, "debit_in_account_currency": 0, "credit_in_account_currency": abs_diff})
	else:
		je.append("accounts", {"account": offset_account, "debit_in_account_currency": abs_diff, "credit_in_account_currency": 0})
		je.append("accounts", {"account": account, "debit_in_account_currency": 0, "credit_in_account_currency": abs_diff})

	je.flags.ignore_permissions = True
	je.insert()
	je.submit()

	return {
		"adjusted": True,
		"journal_entry": je.name,
		"offset_account": offset_account,
		"previous_balance": current_balance,
		"new_balance": target_val,
		"diff": diff,
	}


@frappe.whitelist()
def get_budgets(month=None):
	"""Returns active Family Budget Limit rows with live spent/remaining/status for month or FY."""
	company, can_write = _resolve_portal_company()
	target_month = _resolve_month_and_fy(month)[0]
	return {
		"items": _compute_budgets(company, target_month),
		"month": target_month,
		"can_write": can_write,
	}


@frappe.whitelist(methods=["POST"])
def save_budget(budget_name, expense_account, limit_amount, period_type="Monthly", is_active=1, name=None, alert_pct=80, rollover_enabled=0):
	"""Creates or updates a Family Budget Limit strictly scoped to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	budget_name = (budget_name or "").strip()
	if not budget_name:
		frappe.throw(_("Budget Name is required."))

	limit_val = flt(limit_amount)
	if limit_val <= 0:
		frappe.throw(_("Limit Amount must be greater than zero."))

	period_type = (period_type or "Monthly").strip()
	if period_type not in ("Monthly", "Yearly"):
		frappe.throw(_("Period Type must be Monthly or Yearly."))

	row = _validate_account_belongs_to(expense_account, company, "Expense Account")
	if row.root_type != "Expense":
		frappe.throw(_("Expense Account '{0}' must have root type Expense.").format(expense_account))

	if name:
		if not frappe.db.exists("Family Budget Limit", name):
			frappe.throw(_("Budget '{0}' does not exist.").format(name))
		doc = frappe.get_doc("Family Budget Limit", name)
		if doc.company != company:
			frappe.throw(_("Budget does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Family Budget Limit")
		doc.company = company

	doc.budget_name = budget_name
	doc.expense_account = expense_account
	doc.period_type = period_type
	doc.limit_amount = limit_val
	doc.alert_pct = max(1.0, min(flt(alert_pct if alert_pct not in (None, "") else 80.0), 100.0))
	doc.rollover_enabled = 1 if cint(rollover_enabled) else 0
	doc.is_active = 1 if cint(is_active) else 0
	doc.flags.ignore_permissions = True
	doc.save()

	return {
		"name": doc.name,
		"company": doc.company,
		"budget_name": doc.budget_name,
		"expense_account": doc.expense_account,
		"period_type": doc.period_type,
		"limit_amount": flt(doc.limit_amount, 2),
		"alert_pct": flt(doc.alert_pct, 1),
		"rollover_enabled": cint(doc.rollover_enabled),
		"is_active": cint(doc.is_active),
	}


@frappe.whitelist(methods=["POST"])
def delete_budget(name):
	"""Deletes a Family Budget Limit belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if not name or not frappe.db.exists("Family Budget Limit", name):
		frappe.throw(_("Budget '{0}' does not exist.").format(name))
	doc_company = frappe.db.get_value("Family Budget Limit", name, "company")
	if doc_company != company:
		frappe.throw(_("Budget does not belong to Company '{0}'.").format(company), frappe.PermissionError)

	frappe.delete_doc("Family Budget Limit", name, ignore_permissions=True)
	return {"status": "deleted", "name": name}


@frappe.whitelist()
def get_preferences():
	"""Returns portal UI preferences for (user, company), or defaults if none exists."""
	company, _can_write = _resolve_portal_company()
	return _get_user_preferences(frappe.session.user, company)


@frappe.whitelist(methods=["POST"])
def save_preferences(quick_amounts=None, default_from_account=None, pinned_accounts=None, hidden_cards=None):
	"""Upserts Family Portal Preference for (frappe.session.user, company)."""
	company, _can_write = _resolve_portal_company()
	user = frappe.session.user

	existing_name = frappe.db.get_value(
		"Family Portal Preference",
		{"user": user, "company": company},
		"name",
	)
	if existing_name:
		doc = frappe.get_doc("Family Portal Preference", existing_name)
	else:
		doc = frappe.new_doc("Family Portal Preference")
		doc.user = user
		doc.company = company
		doc.quick_amounts = DEFAULT_QUICK_AMOUNTS

	if quick_amounts is not None:
		clean_nums = []
		for part in str(quick_amounts).split(","):
			val = flt(part.strip())
			if val > 0:
				clean_nums.append(str(int(val) if val == int(val) else val))
		doc.quick_amounts = ",".join(clean_nums) if clean_nums else DEFAULT_QUICK_AMOUNTS

	if default_from_account is not None:
		if default_from_account:
			_validate_account_belongs_to(default_from_account, company, "Default From Account")
			doc.default_from_account = default_from_account
		else:
			doc.default_from_account = None

	if pinned_accounts is not None:
		doc.pinned_accounts = json.dumps(_parse_json_list(pinned_accounts))

	if hidden_cards is not None:
		doc.hidden_cards = json.dumps(_parse_json_list(hidden_cards))

	doc.flags.ignore_permissions = True
	doc.save()
	return _get_user_preferences(user, company)


# --- Global Automation Rules & Rule Groups (extracted to portal_rules.py) ---

from family_erp.api.portal_rules import (  # noqa: F401
	_doctype_select_options,
	_load_all_serialized_rules,
	_parse_json_dict,
	_toggle_rule_doc,
	apply_automation_rules_to_existing,
	apply_rule_to_existing_transactions,
	check_automation_rule_conflicts,
	delete_automation_rule,
	delete_rule_group,
	get_automation_rules,
	preview_automation_rule,
	save_automation_rule,
	save_rule_group,
	test_automation_rule,
	toggle_automation_rule,
	toggle_rule_group,
)

@frappe.whitelist()
def get_all_accounts():
	company, _can_write = _resolve_portal_company()
	filters = {"is_group": 0, "disabled": 0}
	if company:
		filters["company"] = company
	rows = frappe.get_all(
		"Account",
		filters=filters,
		fields=["name", "account_name", "root_type"],
		order_by="name asc",
		limit_page_length=0,
	)
	return {"accounts": rows}


@frappe.whitelist(methods=["POST"])
def delete_statement_log(log_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)
	log = frappe.get_doc("Email Statement Log", log_name)
	if log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	if log.status in ("Imported", "Partial") or any(r.stage_status == "Imported" for r in (log.staged_rows or [])):
		frappe.throw(_("Cannot delete an imported or partially imported statement log."))
	frappe.delete_doc("Email Statement Log", log_name, ignore_permissions=True)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def set_staged_row_splits(log_name, row_name, splits_json=""):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)
	log = frappe.get_doc("Email Statement Log", log_name)
	if log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	target_row = next((r for r in (log.staged_rows or []) if r.name == row_name), None)
	if not target_row:
		frappe.throw(_("Staged row not found."))
	if target_row.stage_status in ("Imported", "Duplicate"):
		frappe.throw(_("Imported or Duplicate rows cannot be modified."))
	raw_splits = (splits_json or "").strip()
	if raw_splits:
		parsed_splits = _parse_splits_payload(raw_splits)
		if parsed_splits:
			eff_type = _normalize_tx_type(getattr(target_row, "orig_tx_type", None) or target_row.tx_type or "Expense")
			main_side = "Dr" if eff_type == "Income" else "Cr"
			clean_splits = _normalize_split_rows(parsed_splits, main_side, flt(target_row.amount, 2), company=company)
			raw_splits = json.dumps(clean_splits)
		else:
			raw_splits = ""
	target_row.splits_json = raw_splits
	log.save(ignore_permissions=True)
	return {"ok": True, "splits_json": target_row.splits_json}


@frappe.whitelist(methods=["POST"])
def toggle_staged_row_skip(log_name, row_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)
	log = frappe.get_doc("Email Statement Log", log_name)
	if log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	target_row = next((r for r in (log.staged_rows or []) if r.name == row_name), None)
	if not target_row:
		frappe.throw(_("Staged row not found."))
	if target_row.stage_status in ("Imported", "Duplicate"):
		frappe.throw(_("Imported or Duplicate rows cannot be skipped."))
	target_row.stage_status = "Pending" if target_row.stage_status == "Skipped" else "Skipped"
	_sync_statement_log_counters(log)
	log.save(ignore_permissions=True)
	return {"ok": True, "stage_status": target_row.stage_status}



# --- Recurring Rules ---

from family_erp.api.recurring_api import (  # noqa: F401
	RECURRING_RULE_FIELDS,
	RECURRING_EDITABLE_FIELDS,
	_serialize_recurring_rule,
	_validate_recurring_payload,
	_get_company_recurring_rule,
	list_recurring_rules,
	create_recurring_rule,
	update_recurring_rule,
	toggle_recurring_rule,
	preview_recurring_rule,
	run_recurring_rule_now,
	skip_recurring_rule,
	delete_recurring_rule,
)

@frappe.whitelist()
def get_fund_flow(monthly_expense=50000, inflation=0, years=2):
	"""
	Projects liquid (Bank + Cash) funds availability over the requested horizon
	using the shared `build_liquid_cashflow_events` engine (exact parity with Cash Flow Forecast).
	"""
	import calendar
	import datetime
	from family_erp.api.planning import build_liquid_cashflow_events

	company, _can_write = _resolve_portal_company()
	horizon_years = min(max(cint(years) or 2, 1), 10)
	today_d = getdate(today())
	forecast_end_d = datetime.date(
		today_d.year + horizon_years,
		today_d.month,
		min(today_d.day, calendar.monthrange(today_d.year + horizon_years, today_d.month)[1]),
	)

	built = build_liquid_cashflow_events(
		company,
		forecast_end_d,
		monthly_expense=monthly_expense,
		inflation=inflation,
	)
	opening_bal = built["opening_balance"]
	today_str = built["from_date"]
	forecast_end_str = built["to_date"]

	rows = [
		{
			"date": today_str,
			"description": "Current Liquid Balance (Bank & Cash)",
			"source": "Opening",
			"net_impact": opening_bal,
			"sort_priority": 0,
		}
	]
	for ev in built["events"]:
		rows.append(
			{
				"date": ev["date"],
				"description": ev["title"],
				"source": ev["source"],
				"net_impact": ev["amount"],
				"sort_priority": ev["sort_priority"],
			}
		)

	running = 0.0
	min_bal = None
	min_date = today_str
	total_in = 0.0
	total_out = 0.0

	for row in rows:
		imp = flt(row["net_impact"], 2)
		running = flt(running + imp, 2)
		row["balance"] = running
		if row["sort_priority"] > 0:
			if imp >= 0:
				total_in = flt(total_in + imp, 2)
			else:
				total_out = flt(total_out + abs(imp), 2)
		if min_bal is None or running < min_bal:
			min_bal = running
			min_date = row["date"]

	return {
		"company": company,
		"from_date": today_str,
		"to_date": forecast_end_str,
		"opening_balance": opening_bal,
		"projected_end_balance": running,
		"min_balance": min_bal if min_bal is not None else opening_bal,
		"min_balance_date": min_date,
		"total_inflow": total_in,
		"total_outflow": total_out,
		"rows": rows,
	}

ALLOWED_ATTACHMENT_EXTS = {
	".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".pdf", ".txt", ".csv", ".doc", ".docx", ".xls", ".xlsx"
}
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024


def _validate_je_in_company(voucher_no, company):
	voucher_no = (voucher_no or "").strip()
	if not voucher_no:
		frappe.throw(_("Voucher number is required."))
	je_company = frappe.db.get_value("Journal Entry", voucher_no, "company")
	if not je_company:
		frappe.throw(_("Transaction {0} not found.").format(voucher_no), frappe.DoesNotExistError)
	if je_company != company:
		frappe.throw(_("Transaction does not belong to your company."), frappe.PermissionError)
	return voucher_no


@frappe.whitelist()
def get_transaction_attachments(voucher_no):
	"""Return all File attachments linked to a Journal Entry in the user's locked Company."""
	company, _can_write = _resolve_portal_company()
	voucher_no = _validate_je_in_company(voucher_no, company)
	files = frappe.get_all(
		"File",
		filters={
			"attached_to_doctype": "Journal Entry",
			"attached_to_name": voucher_no,
		},
		fields=["name", "file_name", "file_url", "file_size", "is_private", "creation"],
		order_by="creation desc",
	)
	return {"voucher_no": voucher_no, "items": files}


@frappe.whitelist(methods=["POST"])
def upload_transaction_attachment(voucher_no=None):
	"""Upload a receipt/attachment and link it to a Journal Entry in the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	voucher_no = _validate_je_in_company(voucher_no or frappe.form_dict.get("voucher_no"), company)
	uploaded = frappe.request.files.get("file")
	if not uploaded:
		frappe.throw(_("No file uploaded."))

	import os
	filename = os.path.basename((uploaded.filename or "receipt").strip()) or "receipt"
	ext = os.path.splitext(filename)[1].lower()
	if not ext or ext not in ALLOWED_ATTACHMENT_EXTS:
		frappe.throw(_("Unsupported file type: {0}").format(ext or "(none)"))

	content = uploaded.stream.read(MAX_ATTACHMENT_BYTES + 1)
	if not content:
		frappe.throw(_("Uploaded file is empty."))
	if len(content) > MAX_ATTACHMENT_BYTES:
		frappe.throw(_("File exceeds maximum size of 10 MB."))

	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"attached_to_doctype": "Journal Entry",
			"attached_to_name": voucher_no,
			"is_private": 1,
			"content": content,
		}
	)
	file_doc.flags.ignore_permissions = True
	file_doc.save()

	return {
		"ok": True,
		"file": {
			"name": file_doc.name,
			"file_name": file_doc.file_name,
			"file_url": file_doc.file_url,
			"file_size": file_doc.file_size,
			"is_private": file_doc.is_private,
			"creation": str(file_doc.creation),
		},
	}


@frappe.whitelist(methods=["POST"])
def delete_transaction_attachment(file_name):
	"""Delete a File attachment belonging to a Journal Entry in the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	file_name = (file_name or "").strip()
	if not file_name:
		frappe.throw(_("File ID is required."))

	file_row = frappe.db.get_value(
		"File",
		file_name,
		["name", "attached_to_doctype", "attached_to_name"],
		as_dict=True,
	)
	if not file_row:
		frappe.throw(_("Attachment not found."), frappe.DoesNotExistError)
	if file_row.attached_to_doctype != "Journal Entry" or not file_row.attached_to_name:
		frappe.throw(_("Attachment is not linked to a transaction."), frappe.PermissionError)

	_validate_je_in_company(file_row.attached_to_name, company)
	frappe.delete_doc("File", file_name, ignore_permissions=True)

	return {"ok": True, "deleted": file_name, "voucher_no": file_row.attached_to_name}


def _validate_account_in_company(account: str | None, company: str, label: str = "Account"):
	if not account:
		return
	_validate_account_belongs_to(account, company, label)


def _serialize_statement_rule(rule_doc) -> dict:
	return {
		"name": rule_doc.name,
		"rule_name": rule_doc.rule_name,
		"enabled": int(rule_doc.enabled or 0),
		"priority": int(rule_doc.priority or 100),
		"company": rule_doc.company,
		"target_account": rule_doc.target_account,
		"auto_import": int(rule_doc.auto_import or 0),
		"from_pattern": rule_doc.from_pattern or "",
		"subject_pattern": rule_doc.subject_pattern or "",
		"filename_pattern": rule_doc.filename_pattern or "*.pdf,*.xlsx,*.xls,*.csv",
		"parser_key": rule_doc.parser_key or "auto",
		"date_format": rule_doc.date_format or "auto",
		"debit_tx_type": rule_doc.debit_tx_type or "Expense",
		"credit_tx_type": rule_doc.credit_tx_type or "Income",
		"section_filter": getattr(rule_doc, "section_filter", None) or "Auto",
		"default_counter_account": rule_doc.default_counter_account or "",
		"account_mappings": getattr(rule_doc, "account_mappings", None) or "",
		"has_pdf_password": 1 if bool(rule_doc.get_password("pdf_password", raise_exception=False)) else 0,
	}


def _fetch_account_balances_map(company: str, acct_names: set[str]) -> dict[str, float]:
	"""Fetch GL balances for a set of accounts in a single grouped query."""
	if not company or not acct_names:
		return {}
	rows = frappe.db.sql(
		"""SELECT acc.name, acc.root_type, COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr
		   FROM `tabAccount` acc
		   LEFT JOIN `tabGL Entry` gle
		     ON gle.account = acc.name
		    AND gle.company = %(company)s
		    AND gle.is_cancelled = 0
		   WHERE acc.company = %(company)s
		     AND acc.name IN %(accounts)s
		   GROUP BY acc.name, acc.root_type""",
		{"company": company, "accounts": tuple(acct_names)},
		as_dict=True,
	)
	out = {}
	for row in rows:
		sign = -1 if (row.root_type or "Asset") == "Liability" else 1
		out[row.name] = round(float(row.net_dr or 0) * sign, 2)
	return out


def _serialize_statement_log(log_doc, balances_map: dict[str, float] | None = None) -> dict:
	staged = [
		{
			"name": r.name,
			"line_no": r.line_no,
			"tx_date": str(r.tx_date) if r.tx_date else "",
			"value_date": str(r.value_date) if r.value_date else "",
			"tx_type": r.tx_type,
			"orig_tx_type": getattr(r, "orig_tx_type", None) or r.tx_type,
			"amount": float(r.amount or 0),
			"narration": r.narration or "",
			"reference_no": r.reference_no or "",
			"balance_after": float(r.balance_after) if r.balance_after is not None else None,
			"target_account": getattr(r, "target_account", None) or log_doc.target_account or "",
			"suggested_account": r.suggested_account or "",
			"family_company": getattr(r, "family_company", None) or "",
			"family_tx_type": getattr(r, "family_tx_type", None) or ("Refund on Behalf" if (getattr(r, "orig_tx_type", None) or r.tx_type) == "Income" else "Expense Paid on Behalf"),
			"splits_json": getattr(r, "splits_json", None) or "",
			"stage_status": r.stage_status or "Pending",
			"imported_reference": r.imported_reference or "",
			"notes": r.notes or "",
		}
		for r in (log_doc.staged_rows or [])
	]
	ledger_balance = None
	target_account_balances = {}
	acct_set = {r["target_account"] for r in staged if r["target_account"]}
	if log_doc.target_account:
		acct_set.add(log_doc.target_account)
	if balances_map is None:
		balances_map = _fetch_account_balances_map(log_doc.company, acct_set)
	for acct_name in acct_set:
		if acct_name in balances_map:
			target_account_balances[acct_name] = balances_map[acct_name]
	if log_doc.target_account and log_doc.target_account in target_account_balances:
		ledger_balance = target_account_balances[log_doc.target_account]

	live_balance = None
	live_balance_breakdown = {}
	raw_lb = frappe.db.get_default(f"family_stmt_live_bal::{log_doc.name}")
	if raw_lb:
		try:
			lb_obj = json.loads(raw_lb)
			if isinstance(lb_obj, dict) and lb_obj.get("live_balance") is not None:
				live_balance = round(float(lb_obj["live_balance"]), 2)
				if isinstance(lb_obj.get("breakdown"), dict):
					live_balance_breakdown = lb_obj["breakdown"]
		except Exception as exc:
			frappe.logger("family_erp").warning(f"Failed to parse live_balance metadata for {log_doc.name}: {exc}")

	return {
		"name": log_doc.name,
		"message_id": log_doc.message_id,
		"received_on": str(log_doc.received_on) if log_doc.received_on else "",
		"status": log_doc.status,
		"from_address": log_doc.from_address or "",
		"subject": log_doc.subject or "",
		"statement_rule": log_doc.statement_rule or "",
		"company": log_doc.company or "",
		"target_account": log_doc.target_account or "",
		"attachment_file": log_doc.attachment_file or "",
		"rows_parsed": int(log_doc.rows_parsed or 0),
		"rows_imported": int(log_doc.rows_imported or 0),
		"rows_skipped": int(log_doc.rows_skipped or 0),
		"error_log": log_doc.error_log or "",
		"ledger_balance": ledger_balance,
		"target_account_balances": target_account_balances,
		"live_balance": live_balance,
		"live_balance_breakdown": live_balance_breakdown,
		"staged_rows": staged,
	}


@frappe.whitelist()
def get_statement_rules():
	company, can_write = _resolve_portal_company()
	rule_names = frappe.get_all(
		"Statement Email Rule",
		filters={"company": company},
		pluck="name",
		order_by="priority asc, rule_name asc",
	)
	rules = [_serialize_statement_rule(frappe.get_doc("Statement Email Rule", n)) for n in rule_names]
	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0},
		fields=["name", "account_name", "account_type", "root_type"],
		order_by="account_name asc",
	)
	return {
		"company": company,
		"can_write": can_write,
		"rules": rules,
		"accounts": accounts,
	}


@frappe.whitelist(methods=["POST"])
def save_statement_account_mappings(rule_name, account_mappings, log_name=None, reparse=0):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	rule_name = (rule_name or "").strip()
	if not rule_name or not frappe.db.exists("Statement Email Rule", rule_name):
		frappe.throw(_("Statement Email Rule '{0}' not found.").format(rule_name))

	doc = frappe.get_doc("Statement Email Rule", rule_name)
	if doc.company != company:
		frappe.throw(_("Rule does not belong to your company."), frappe.PermissionError)

	if not isinstance(account_mappings, str):
		frappe.throw(_("account_mappings must be a newline-delimited string ('suffix = target | counter | filter')."))
	cleaned_mappings = account_mappings.strip()
	for raw_line in cleaned_mappings.splitlines():
		line = raw_line.strip()
		if not line or line.startswith("#") or "=" not in line:
			continue
		_suffix, rhs = line.split("=", 1)
		parts = [p.strip() for p in rhs.split("|")]
		for acct in parts[:2]:
			if not acct or acct.upper() == "SKIP":
				continue
			_validate_account_belongs_to(acct, company, "Mapped Account")
	doc.account_mappings = cleaned_mappings
	doc.save(ignore_permissions=True)

	reparsed = False
	clean_log = (log_name or "").strip()
	if cint(reparse) and clean_log:
		if not frappe.db.exists("Email Statement Log", clean_log):
			frappe.throw(_("Statement Log '{0}' not found.").format(clean_log))
		log_company = frappe.db.get_value("Email Statement Log", clean_log, "company")
		if log_company != company:
			frappe.throw(_("Statement Log does not belong to your company."), frappe.PermissionError)
		from family_erp.tasks.email_statements import parse_statement_log

		parse_statement_log(clean_log)
		reparsed = True

	return {"ok": True, "rule_name": rule_name, "reparsed": bool(reparsed)}


@frappe.whitelist(methods=["POST"])
def save_statement_rule(
	rule_name=None,
	original_rule_name=None,
	enabled=1,
	priority=100,
	target_account=None,
	auto_import=0,
	from_pattern="",
	subject_pattern="",
	filename_pattern="*.pdf,*.xlsx,*.xls,*.csv",
	parser_key="auto",
	date_format="auto",
	pdf_password="",
	debit_tx_type="Expense",
	credit_tx_type="Income",
	default_counter_account=None,
	section_filter="Auto",
	account_mappings=None,
):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	rule_name = (rule_name or "").strip()
	if not rule_name:
		frappe.throw(_("Rule Name is required."))
	if not target_account:
		frappe.throw(_("Target Account is required."))
	if not (from_pattern or "").strip():
		frappe.throw(_("From Pattern is required."))

	_validate_account_in_company(target_account, company, "Target Account")
	_validate_account_in_company(default_counter_account, company, "Default Counter Account")

	original_rule_name = (original_rule_name or "").strip()
	if original_rule_name and frappe.db.exists("Statement Email Rule", original_rule_name):
		existing = frappe.get_doc("Statement Email Rule", original_rule_name)
		if existing.company != company:
			frappe.throw(_("Rule does not belong to your company."), frappe.PermissionError)
		if original_rule_name != rule_name:
			if frappe.db.exists("Statement Email Rule", rule_name):
				frappe.throw(_("A Statement Email Rule named '{0}' already exists.").format(rule_name))
			frappe.rename_doc("Statement Email Rule", original_rule_name, rule_name, force=True, ignore_permissions=True)
		doc = frappe.get_doc("Statement Email Rule", rule_name)
		doc.rule_name = rule_name
	elif frappe.db.exists("Statement Email Rule", rule_name):
		doc = frappe.get_doc("Statement Email Rule", rule_name)
		if doc.company != company:
			frappe.throw(_("Rule does not belong to your company."), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Statement Email Rule")
		doc.rule_name = rule_name
		doc.company = company

	doc.enabled = 1 if cint(enabled) else 0
	doc.priority = cint(priority) or 100
	doc.target_account = target_account
	doc.auto_import = 1 if cint(auto_import) else 0
	doc.from_pattern = (from_pattern or "").strip()
	doc.subject_pattern = (subject_pattern or "").strip()
	doc.filename_pattern = (filename_pattern or "*.pdf,*.xlsx,*.xls,*.csv").strip()
	doc.parser_key = parser_key or "auto"
	doc.date_format = date_format or "auto"
	if pdf_password:
		doc.pdf_password = pdf_password
	doc.debit_tx_type = debit_tx_type or "Expense"
	doc.credit_tx_type = credit_tx_type or "Income"
	doc.default_counter_account = default_counter_account or None
	doc.section_filter = section_filter if section_filter in ("Auto", "Interest & Charges Only", "All Rows") else "Auto"
	if account_mappings is not None:
		cleaned_mappings = (account_mappings or "").strip()
		for raw_line in cleaned_mappings.splitlines():
			line = raw_line.strip()
			if not line or line.startswith("#") or "=" not in line:
				continue
			_suffix, rhs = line.split("=", 1)
			parts = [p.strip() for p in rhs.split("|")]
			for acct in parts[:2]:
				if not acct or acct.upper() == "SKIP":
					continue
				_validate_account_in_company(acct, company, "Mapped Account")
		doc.account_mappings = cleaned_mappings
	doc.save(ignore_permissions=True)

	matched_logs = []
	if doc.enabled:
		from family_erp.tasks.email_statements import _match_rule

		rule_rows = frappe.get_all(
			"Statement Email Rule",
			filters={"company": company, "enabled": 1},
			fields=[
				"name",
				"rule_name",
				"enabled",
				"priority",
				"target_account",
				"auto_import",
				"from_pattern",
				"subject_pattern",
				"filename_pattern",
				"parser_key",
				"date_format",
				"debit_tx_type",
				"credit_tx_type",
				"default_counter_account",
				"section_filter",
				"account_mappings",
			],
			order_by="priority asc, creation asc",
		)
		unmatched_logs = frappe.get_all(
			"Email Statement Log",
			filters={
				"company": company,
				"status": "Unmatched",
				"attachment_file": ["is", "set"],
			},
			fields=["name", "from_address", "subject", "attachment_file", "message_id"],
			order_by="received_on asc, creation asc",
		)
		for ulog in unmatched_logs:
			body = ""
			if ulog.get("message_id"):
				body = (
					frappe.db.get_value(
						"Communication",
						{"message_id": ulog.get("message_id")},
						"content",
					)
					or ""
				)
			att_raw = (ulog.get("attachment_file") or "").split(",")[0].strip()
			att_name = att_raw.split("/")[-1].split("\\")[-1]
			msg = {
				"from_address": ulog.get("from_address") or "",
				"subject": ulog.get("subject") or "",
				"body": body,
				"attachments": ([{"filename": att_name}] if att_name else []),
			}
			matched = _match_rule(rule_rows, msg)
			if matched and matched.get("name") == doc.name:
				log_doc = frappe.get_doc("Email Statement Log", ulog.name)
				log_doc.statement_rule = matched.get("name")
				log_doc.target_account = matched.get("target_account") or log_doc.target_account
				log_doc.status = "Parsed"
				log_doc.save(ignore_permissions=True)
				frappe.enqueue(
					"family_erp.tasks.email_statements.parse_statement_log",
					log_name=log_doc.name,
					queue="long",
					timeout=300,
					enqueue_after_commit=True,
				)
				matched_logs.append(log_doc.name)

	return {
		"ok": True,
		"rule": _serialize_statement_rule(doc),
		"auto_parsed_logs": matched_logs,
	}


@frappe.whitelist(methods=["POST"])
def delete_statement_rule(rule_name=None):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	rule_name = (rule_name or "").strip()
	if not rule_name or not frappe.db.exists("Statement Email Rule", rule_name):
		frappe.throw(_("Statement Email Rule not found."))
	doc = frappe.get_doc("Statement Email Rule", rule_name)
	if doc.company != company:
		frappe.throw(_("Rule does not belong to your company."), frappe.PermissionError)
	frappe.db.sql(
		"UPDATE `tabEmail Statement Log` SET statement_rule = NULL WHERE statement_rule = %s AND company = %s",
		(rule_name, company),
	)
	frappe.delete_doc("Statement Email Rule", rule_name, ignore_permissions=True)
	return {"status": "deleted", "rule_name": rule_name}


@frappe.whitelist()
def get_statement_logs(limit=100, offset=0):
	company, can_write = _resolve_portal_company()
	lim = max(1, min(cint(limit) or 100, 200))
	off = max(0, cint(offset))
	total_count = frappe.db.count("Email Statement Log", filters={"company": company})
	log_names = frappe.get_all(
		"Email Statement Log",
		filters={"company": company},
		pluck="name",
		order_by="received_on desc, creation desc",
		limit_start=off,
		limit_page_length=lim,
	)
	log_docs = [frappe.get_doc("Email Statement Log", n) for n in log_names]
	all_accts = set()
	for ld in log_docs:
		if ld.target_account:
			all_accts.add(ld.target_account)
		for sr in (ld.staged_rows or []):
			ta = getattr(sr, "target_account", None)
			if ta:
				all_accts.add(ta)
	balances_map = _fetch_account_balances_map(company, all_accts)
	logs = [_serialize_statement_log(ld, balances_map=balances_map) for ld in log_docs]
	return {
		"company": company,
		"can_write": can_write,
		"logs": logs,
		"total_count": total_count,
		"offset": off,
		"limit": lim,
		"has_more": (off + len(logs)) < total_count,
	}


@frappe.whitelist()
def refetch_statement_pdf(log_name):
	"""Re-fetch a pruned PDF statement attachment from Gmail IMAP for an Email Statement Log."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("Write access required."), frappe.PermissionError)
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)
	log_doc = frappe.get_doc("Email Statement Log", log_name)
	if log_doc.company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)

	from family_erp.tasks.email_statements import refetch_statement_pdf_from_email

	return refetch_statement_pdf_from_email(log_name)


@frappe.whitelist()
def get_statement_log_email(log_name):
	"""Return the full original email (HTML/text + attachments) for an Email Statement Log."""
	company, _can_write = _resolve_portal_company()
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)
	log_doc = frappe.get_doc("Email Statement Log", log_name)
	if log_doc.company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)

	mid = (log_doc.message_id or "").strip()
	comm_name = None
	if mid:
		from family_erp.utils.family_group import get_group_settings_for_company

		settings = get_group_settings_for_company(company)
		allowed_ea = getattr(settings, "statement_email_account", None) if settings else None
		comm_filters = {"message_id": mid}
		if allowed_ea:
			comm_filters["email_account"] = allowed_ea
		comm_name = frappe.db.get_value("Communication", comm_filters, "name")
		if not comm_name and allowed_ea and frappe.db.exists("Communication", {"name": mid, "email_account": allowed_ea}):
			comm_name = mid
		elif not comm_name and not allowed_ea and frappe.db.exists("Communication", {"name": mid, "sent_or_received": "Received"}):
			# Defense-in-depth: only allow fallback if caller has explicit read permission on that Communication
			cand = frappe.get_doc("Communication", mid)
			if frappe.has_permission("Communication", "read", doc=cand):
				comm_name = mid
		if comm_name and not allowed_ea:
			cand = frappe.get_doc("Communication", comm_name)
			if not frappe.has_permission("Communication", "read", doc=cand):
				comm_name = None

	if not comm_name:
		atts = []
		if log_doc.attachment_file:
			atts.append({
				"file_name": log_doc.attachment_file.split("/")[-1],
				"file_url": log_doc.attachment_file,
			})
		return {
			"found": False,
			"log_name": log_doc.name,
			"subject": log_doc.subject or "",
			"sender": log_doc.from_address or "",
			"communication_date": str(log_doc.received_on) if log_doc.received_on else "",
			"content": "",
			"text_content": log_doc.error_log or "",
			"attachments": atts,
		}

	comm = frappe.get_doc("Communication", comm_name)
	files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Communication", "attached_to_name": comm.name},
		fields=["name", "file_name", "file_url", "file_size"],
		order_by="creation asc",
	)
	attachments = []
	seen_urls = set()
	for f in files:
		if f.file_url:
			seen_urls.add(f.file_url)
			attachments.append({
				"name": f.name,
				"file_name": f.file_name or f.file_url.split("/")[-1],
				"file_url": f.file_url,
				"file_size": int(f.file_size or 0),
			})
	if log_doc.attachment_file and log_doc.attachment_file not in seen_urls:
		attachments.insert(0, {
			"file_name": log_doc.attachment_file.split("/")[-1],
			"file_url": log_doc.attachment_file,
			"file_size": 0,
		})

	return {
		"found": True,
		"log_name": log_doc.name,
		"comm_name": comm.name,
		"subject": comm.subject or log_doc.subject or "",
		"sender": comm.sender or log_doc.from_address or "",
		"recipients": comm.recipients or "",
		"cc": comm.cc or "",
		"communication_date": str(comm.communication_date or log_doc.received_on or ""),
		"content": comm.content or "",
		"text_content": comm.text_content or "",
		"attachments": attachments,
	}


@frappe.whitelist(methods=["POST"])
def parse_statement_log_portal(log_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)
	log_company = frappe.db.get_value("Email Statement Log", log_name, "company")
	if log_company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)

	from family_erp.tasks.email_statements import parse_statement_log

	parse_statement_log(log_name)
	doc = frappe.get_doc("Email Statement Log", log_name)
	return {"ok": True, "log": _serialize_statement_log(doc)}


@frappe.whitelist(methods=["POST"])
def create_automation_rule_from_row(
	title=None,
	trigger_type="description_contains",
	negated=0,
	match_pattern="",
	tx_type="Expense",
	action_type="set_destination_account",
	action_value="",
	account_filter="",
	log_name="",
	reparse=0,
):
	from family_erp.api.portal_common import require_system_manager

	company, _can_write = _resolve_portal_company()
	require_system_manager()

	pattern = (match_pattern or "").strip()
	if not pattern:
		frappe.throw(_("Match pattern is required."))

	act_type = (action_type or "").strip() or "set_destination_account"
	act_val = "" if act_type == "skip_transaction" else (action_value or "").strip()
	if act_type != "skip_transaction" and not act_val:
		frappe.throw(_("Action account is required."))

	from family_erp.utils.family_group import get_family_group_for_company

	fg = get_family_group_for_company(company)
	fg_name = fg.name if fg else None
	grp_flt = {"family_group": fg_name} if fg_name else {}
	grp = frappe.db.get_value("Family Rule Group", {**grp_flt, "is_active": 1}, "name") or frappe.db.get_value(
		"Family Rule Group", grp_flt, "name"
	)
	if not grp:
		grp_doc = frappe.new_doc("Family Rule Group")
		grp_doc.title = f"Portal Rules - {fg_name}" if fg_name else "Portal Rules"
		if fg_name and hasattr(grp_doc, "family_group"):
			grp_doc.family_group = fg_name
		grp_doc.is_active = 1
		grp_doc.flags.ignore_permissions = True
		grp_doc.insert()
		grp = grp_doc.name

	triggers = []
	t_type = (tx_type or "").strip()
	if t_type:
		triggers.append({"trigger_type": "transaction_type", "trigger_value": t_type, "invert": 0})
	triggers.append(
		{
			"trigger_type": (trigger_type or "").strip() or "description_contains",
			"trigger_value": pattern,
			"invert": 1 if cint(negated) else 0,
		}
	)
	acct_filter = (account_filter or "").strip()
	if acct_filter:
		acct_trigger = "destination_account_is" if t_type == "Income" else "source_account_is"
		triggers.append({"trigger_type": acct_trigger, "trigger_value": acct_filter, "invert": 0})

	res = save_automation_rule(
		{
			"name": None,
			"rule_group": grp,
			"title": (title or "").strip() or pattern[:50] or "Statement Rule",
			"sort_order": 10,
			"match_all": 1,
			"is_active": 1,
			"stop_processing": 0,
			"triggers": triggers,
			"actions": [{"action_type": act_type, "action_value": act_val}],
		},
		allow_conflicts=1,
	)

	reparsed = False
	if cint(reparse) and log_name:
		if frappe.db.exists("Email Statement Log", log_name):
			log_company = frappe.db.get_value("Email Statement Log", log_name, "company")
			if log_company == company:
				from family_erp.tasks.email_statements import parse_statement_log

				parse_statement_log(log_name)
				reparsed = True

	return {"ok": True, "rule_name": res.get("rule_name"), "reparsed": bool(reparsed)}


@frappe.whitelist(methods=["POST"])
def import_statement_log_portal(log_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)
	log_company = frappe.db.get_value("Email Statement Log", log_name, "company")
	if log_company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)

	from family_erp.tasks.email_statements import import_staged_rows

	result = import_staged_rows(log_name)
	doc = frappe.get_doc("Email Statement Log", log_name)
	return {
		"ok": True,
		"imported": result.get("imported", 0),
		"skipped": result.get("skipped", 0),
		"errors": result.get("errors", 0),
		"error_messages": result.get("error_messages", []),
		"log": _serialize_statement_log(doc),
	}


@frappe.whitelist(methods=["POST"])
def toggle_statement_log_imported_portal(log_name, mark_imported=1):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	log_name = (log_name or "").strip()
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)

	log_doc = frappe.get_doc("Email Statement Log", log_name)
	if log_doc.company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)

	mark_flag = bool(frappe.utils.cint(mark_imported))
	marked_note = "Marked as already imported"
	rows = list(log_doc.staged_rows or [])

	if mark_flag:
		for r in rows:
			if (r.stage_status or "Pending") == "Pending":
				r.stage_status = "Skipped"
				if not (r.notes or "").strip():
					r.notes = marked_note
		log_doc.status = "Imported"
	else:
		for r in rows:
			if r.stage_status == "Skipped" and (r.notes or "").strip() == marked_note:
				r.stage_status = "Pending"
				r.notes = ""
		has_imported = any(r.stage_status == "Imported" for r in rows)
		has_pending = any((r.stage_status or "Pending") == "Pending" for r in rows)
		if has_imported and has_pending:
			log_doc.status = "Partial"
		elif has_imported:
			log_doc.status = "Imported"
		elif rows:
			log_doc.status = "Parsed"
		else:
			log_doc.status = "Fetched"

	log_doc.rows_imported = sum(1 for r in rows if r.stage_status == "Imported")
	log_doc.rows_skipped = sum(1 for r in rows if r.stage_status in ("Duplicate", "Skipped"))
	log_doc.flags.ignore_permissions = True
	log_doc.save()
	return {"ok": True, "log": _serialize_statement_log(log_doc)}



def _validate_imap_hostname(email_server):
	server = (email_server or "").strip()
	if (
		not server
		or len(server) > 253
		or not re.match(r"^[A-Za-z0-9.-]+$", server)
		or server.startswith(".")
		or server.endswith(".")
		or ".." in server
	):
		frappe.throw(_("Please enter a valid IMAP server hostname (e.g. imap.example.com)."))
	lower = server.lower()
	if lower == "localhost" or lower.endswith(".localhost"):
		frappe.throw(_("Localhost is not allowed as an IMAP server."))
	# Reject all-numeric / alternate IPv4 encodings (decimal, hex, octal, short dotted)
	labels = server.split(".")
	if all(re.match(r"^(0x[0-9a-fA-F]+|[0-9]+)$", lbl) for lbl in labels):
		frappe.throw(_("Raw or alternate IP addresses are not allowed as an IMAP server."))
	try:
		ip = ipaddress.ip_address(server)
		if (
			ip.is_private
			or ip.is_loopback
			or ip.is_link_local
			or ip.is_reserved
			or ip.is_multicast
			or ip.is_unspecified
			or not ip.is_global
		):
			frappe.throw(_("Private, loopback, or non-routable IP addresses are not allowed as an IMAP server."))
	except ValueError:
		pass
	try:
		addr_infos = socket.getaddrinfo(server, None, type=socket.SOCK_STREAM)
	except socket.gaierror:
		frappe.throw(_("Could not resolve IMAP server hostname '{0}'.").format(server))
	if not addr_infos:
		frappe.throw(_("IMAP server hostname '{0}' did not resolve to any IP address.").format(server))
	for info in addr_infos:
		raw_ip = info[4][0]
		try:
			resolved_ip = ipaddress.ip_address(raw_ip)
		except ValueError:
			frappe.throw(_("IMAP server hostname '{0}' resolved to an invalid IP address.").format(server))
		if (
			resolved_ip.is_private
			or resolved_ip.is_loopback
			or resolved_ip.is_link_local
			or resolved_ip.is_reserved
			or resolved_ip.is_multicast
			or resolved_ip.is_unspecified
			or not resolved_ip.is_global
		):
			frappe.throw(_("IMAP server hostname '{0}' resolves to a private or non-routable IP address.").format(server))
	return server


@frappe.whitelist()
def get_statement_inbox():
	company, can_write = _resolve_portal_company()
	from family_erp.tasks.email_statements import get_company_inbox_name
	from family_erp.utils.family_group import get_group_settings_for_company

	settings = get_group_settings_for_company(company)
	forwarders = [
		(r.email or "").strip().lower()
		for r in (getattr(settings, "statement_forwarders", None) or [])
		if r.company == company and (r.email or "").strip()
	]

	inbox_name = get_company_inbox_name(company)
	shared_ea = getattr(settings, "statement_email_account", None) if settings else None
	target_ea = inbox_name if frappe.db.exists("Email Account", inbox_name) else shared_ea
	is_shared = bool(target_ea and target_ea != inbox_name)
	if target_ea and frappe.db.exists("Email Account", target_ea):
		ea = frappe.get_doc("Email Account", target_ea)
		return {
			"company": company,
			"can_write": can_write,
			"configured": True,
			"is_shared": is_shared,
			"email_account": ea.name,
			"email_id": ea.email_id or "",
			"service": ea.service or "GMail",
			"email_server": ea.email_server or "",
			"enable_incoming": int(ea.enable_incoming or 0),
			"forwarders": forwarders,
		}
	return {
		"company": company,
		"can_write": can_write,
		"configured": False,
		"is_shared": False,
		"email_account": inbox_name,
		"email_id": "",
		"service": "GMail",
		"email_server": "",
		"enable_incoming": 0,
		"forwarders": forwarders,
	}


@frappe.whitelist(methods=["POST"])
def save_statement_inbox(email_id, password=None, service="GMail", email_server=None, forwarder_emails=None, incoming_port=None):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	from family_erp.tasks.email_statements import get_company_inbox_name
	from family_erp.utils.family_group import get_group_settings_for_company

	inbox_name = get_company_inbox_name(company)
	settings = get_group_settings_for_company(company)
	shared_ea = getattr(settings, "statement_email_account", None) if settings else None
	using_shared = bool(not frappe.db.exists("Email Account", inbox_name) and shared_ea and frappe.db.exists("Email Account", shared_ea))
	is_sys_mgr = "System Manager" in set(frappe.get_roles())

	prev_ignore = frappe.flags.ignore_permissions
	try:
		frappe.flags.ignore_permissions = True
		if using_shared:
			# On a shared inbox, only System Manager may edit IMAP credentials; regular users update forwarders only.
			if (password or "").strip() or (email_server or "").strip():
				if not is_sys_mgr:
					frappe.throw(_("Only System Managers can modify the shared Statement Inbox credentials."), frappe.PermissionError)
		else:
			email_id = (email_id or "").strip()
			if not email_id or "@" not in email_id:
				frappe.throw(_("Please enter a valid email address."))

			clean_service = (service or "GMail").strip()
			if clean_service != "GMail" and not is_sys_mgr:
				frappe.throw(_("Only System Managers can configure custom IMAP servers."), frappe.PermissionError)

			exists = frappe.db.exists("Email Account", inbox_name)
			if exists:
				ea = frappe.get_doc("Email Account", inbox_name)
			else:
				if not (password or "").strip():
					frappe.throw(_("App Password is required when configuring a new Statement Inbox."))
				ea = frappe.new_doc("Email Account")
				ea.email_account_name = inbox_name

			ea.email_id = email_id
			ea.service = clean_service
			if ea.service == "GMail":
				ea.email_server = "imap.gmail.com"
				ea.incoming_port = 993
				ea.use_imap = 1
				ea.use_ssl = 1
			else:
				ea.email_server = _validate_imap_hostname(email_server)
				port_val = cint(incoming_port) if incoming_port is not None else 993
				if port_val < 1 or port_val > 65535:
					frappe.throw(_("Incoming port must be between 1 and 65535."))
				ea.incoming_port = port_val
				ea.use_imap = 1
				ea.use_ssl = 1
			ea.enable_incoming = 1
			ea.default_incoming = 0
			ea.enable_outgoing = 0
			ea.append_to = ""
			if not ea.get("imap_folder"):
				ea.append("imap_folder", {"folder_name": "INBOX", "append_to": ""})
			if (password or "").strip():
				ea.password = password.strip()
			ea.flags.ignore_permissions = True
			ea.save(ignore_permissions=True)

		if forwarder_emails is not None:
			parsed_forwarders = []
			for e in _parse_csv_list(forwarder_emails, split_newlines=True):
				addr = e.lower()
				if addr not in parsed_forwarders:
					parsed_forwarders.append(addr)
			for addr in parsed_forwarders:
				frappe.utils.validate_email_address(addr, throw=True)
				for r in (getattr(settings, "statement_forwarders", None) or []):
					if (r.company or "") != company and (r.email or "").strip().lower() == addr:
						frappe.throw(
							_("Forwarder email '{0}' is already linked to company '{1}'. Each forwarder email can only map to one company.").format(
								addr, r.company
							)
						)
			kept = [r for r in (getattr(settings, "statement_forwarders", None) or []) if r.company != company]
			settings.set("statement_forwarders", [])
			for r in kept:
				settings.append("statement_forwarders", {"company": r.company, "email": r.email})
			for addr in parsed_forwarders:
				settings.append("statement_forwarders", {"company": company, "email": addr})
			settings.flags.ignore_permissions = True
			settings.save(ignore_permissions=True)

	finally:
		frappe.flags.ignore_permissions = prev_ignore
	return {"ok": True, "inbox": get_statement_inbox()}


@frappe.whitelist(methods=["POST"])
def retry_statement_error_rows_portal(log_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	log_name = (log_name or "").strip()
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Email Statement Log not found."), frappe.DoesNotExistError)
	log_doc = frappe.get_doc("Email Statement Log", log_name)
	if log_doc.company != company:
		frappe.throw(_("Log does not belong to your company."), frappe.PermissionError)
	from family_erp.tasks.email_statements import retry_error_rows
	return retry_error_rows(log_name)


@frappe.whitelist(methods=["POST"])
def poll_statement_inbox_portal():
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	from family_erp.tasks.email_statements import get_company_inbox_name, poll_and_import_statements
	from family_erp.utils.family_group import get_group_settings_for_company

	inbox_name = get_company_inbox_name(company)
	target_ea = inbox_name if frappe.db.exists("Email Account", inbox_name) else None
	if not target_ea:
		settings = get_group_settings_for_company(company)
		shared_ea = getattr(settings, "statement_email_account", None) if settings else None
		if shared_ea and frappe.db.exists("Email Account", shared_ea):
			target_ea = shared_ea
	if not target_ea:
		frappe.throw(_("Please configure your Statement Inbox first."))

	prev_ignore = frappe.flags.ignore_permissions
	try:
		frappe.flags.ignore_permissions = True
		ea = frappe.get_doc("Email Account", target_ea)
		ea.receive()
		processed = poll_and_import_statements(company=company)
	finally:
		frappe.flags.ignore_permissions = prev_ignore
	return {"ok": True, "processed": processed}


@frappe.whitelist(methods=["POST"])
def update_staged_row_fields(
	log_name,
	row_name,
	tx_type=None,
	suggested_account=None,
	narration=None,
	family_company=None,
	family_tx_type=None,
	splits=None,
):
	"""Inline-update a Pending staged statement row's tx_type, suggested_account, narration,
	and Family Transaction fields. When suggested_account matches a mapped Family clearing
	account, automatically categorizes the row as Family with the mapped company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	log_name = (log_name or "").strip()
	row_name = (row_name or "").strip()
	if not log_name or not frappe.db.exists("Email Statement Log", log_name):
		frappe.throw(_("Statement Log '{0}' not found.").format(log_name))

	log_doc = frappe.get_doc("Email Statement Log", log_name)
	if log_doc.company != company:
		frappe.throw(_("Statement Log does not belong to your company."), frappe.PermissionError)

	target_row = next((r for r in (log_doc.staged_rows or []) if r.name == row_name), None)
	if not target_row:
		frappe.throw(_("Staged row '{0}' not found.").format(row_name))
	row_status = (target_row.stage_status or "Pending").strip()
	if row_status in ("Duplicate", "Imported"):
		frappe.throw(_("Duplicate or Imported staged rows cannot be edited."))
	status_changed = False
	if row_status == "Skipped":
		target_row.stage_status = "Pending"
		status_changed = True
		if (target_row.notes or "").strip() == "Marked as already imported":
			target_row.notes = ""

	prev_type = (target_row.tx_type or "Expense").strip()
	old_acct = (target_row.suggested_account or "").strip()
	new_acct = old_acct if suggested_account is None else str(suggested_account).strip()
	acc_doc = None
	if new_acct:
		acc_doc = _validate_account_belongs_to(new_acct, company, "Counterparty Account")
	target_row.suggested_account = new_acct

	if narration is not None:
		clean_narr = str(narration).strip()
		if clean_narr:
			target_row.narration = clean_narr

	orig_type = (getattr(target_row, "orig_tx_type", None) or prev_type).strip()
	is_income_row = orig_type == "Income"
	valid_fam_types = (
		"Expense Paid on Behalf",
		"Settlement Received",
		"Advance Given",
		"Refund on Behalf",
	)
	req_fam_type = str(family_tx_type or "").strip() if family_tx_type else ""

	fam_map = _resolve_family_mapping_for_account(company, new_acct)
	if fam_map:
		target_row.tx_type = "Family"
		target_row.family_company = fam_map.family_company
		if req_fam_type in valid_fam_types and not (is_income_row and prev_type != "Family" and req_fam_type == "Expense Paid on Behalf"):
			target_row.family_tx_type = req_fam_type
		elif new_acct != old_acct or prev_type != "Family" or not getattr(target_row, "family_tx_type", None) or (is_income_row and target_row.family_tx_type == "Expense Paid on Behalf"):
			target_row.family_tx_type = "Refund on Behalf" if is_income_row else "Expense Paid on Behalf"
	elif new_acct and new_acct != old_acct and acc_doc:
		root = (acc_doc.root_type or "").strip()
		if root == "Expense":
			if prev_type != "Income":
				target_row.tx_type = "Expense"
		elif root == "Income":
			target_row.tx_type = "Income"
		else:
			target_row.tx_type = "Transfer"
		target_row.family_company = ""
	elif tx_type is not None:
		clean_type = str(tx_type).strip()
		if clean_type not in ("Expense", "Income", "Transfer", "Family"):
			frappe.throw(_("Invalid row type '{0}'.").format(clean_type))
		target_row.tx_type = clean_type
		if clean_type == "Family":
			from family_erp.utils.family_group import get_group_settings_for_company

			settings = get_group_settings_for_company(company)
			if company != settings.primary_company:
				frappe.throw(
					_("Family transactions can only be created from {0}.").format(settings.primary_company),
					frappe.PermissionError,
				)
			mappings = [m for m in (settings.company_mappings or []) if m.family_company]
			chosen_fc = (family_company or getattr(target_row, "family_company", None) or "").strip()
			matched = next((m for m in mappings if m.family_company == chosen_fc), None)
			if not matched and mappings:
				matched = mappings[0]
			if matched:
				target_row.family_company = matched.family_company
				if matched.primary_clearing_account:
					target_row.suggested_account = matched.primary_clearing_account
			if req_fam_type in valid_fam_types and not (is_income_row and prev_type != "Family" and req_fam_type == "Expense Paid on Behalf"):
				target_row.family_tx_type = req_fam_type
			elif prev_type != "Family" or not getattr(target_row, "family_tx_type", None) or (is_income_row and target_row.family_tx_type == "Expense Paid on Behalf"):
				target_row.family_tx_type = "Refund on Behalf" if is_income_row else "Expense Paid on Behalf"
		else:
			target_row.family_company = ""

	if status_changed:
		_sync_statement_log_counters(log_doc)
	log_doc.flags.ignore_permissions = True
	log_doc.save()
	if splits is not None:
		splits_str = json.dumps(splits) if isinstance(splits, (list, dict)) else str(splits)
		set_staged_row_splits(log_name, row_name, splits_str)
		log_doc.reload()
	return {"ok": True, "log": _serialize_statement_log(log_doc)}


# Re-exported domain API endpoints (preserves family_erp.api.portal.* routes)
from family_erp.api.pending_inbox import (  # noqa: F401
	_sync_statement_log_counters,
	get_pending_staged_rows,
	bulk_import_pending_rows,
	bulk_skip_pending_rows,
	find_transfer_pair_candidates,
	link_and_import_transfer_pair,
	rerun_rules_on_pending,
	find_transfer_je_matches,
)

from family_erp.api.leases import (  # noqa: F401
	_ensure_tenant_customer,
	get_leases_and_bills,
	save_lease_agreement,
	create_tenant_monthly_bill,
	submit_or_cancel_tenant_bill,
	get_tneb_share_for_lease,
	mark_tenant_bill_paid,
	get_property_details,
	save_property_details,
	bulk_generate_monthly_rent_bills,
	get_rent_receipt_data,
)

from family_erp.api.tools import (  # noqa: F401
	export_transactions_csv,
	export_account_statement_csv,
	export_account_statement_pdf,
	export_tneb_csv,
	export_rent_bills_csv,
	get_fy_tax_summary,
	get_family_dues_summary,
	scan_duplicate_journal_entries,
	get_tneb_anomalies,
	upload_statement_file,
	bulk_tag_journal_entries,
	bulk_apply_rules_to_jes,
	get_doc_history,
	suggest_payee_defaults,
	move_budget_amount,
	get_statement_balance_check,
)

from family_erp.api.planning import (  # noqa: F401
	get_brs_entries,
	set_je_clearance_date,
	get_credit_card_cycles,
	flag_cc_statement_cashback,
	clear_cc_statement_cashback,
	get_cashflow_forecast,
	predict_monthly_expense,
	toggle_predict_exclusion,
	get_forecast_only_rules,
	toggle_forecast_only_rule,
	get_merchant_insights,
)

from family_erp.api.strategic import (  # noqa: F401
	get_indian_tax_pack,
	download_ca_export_zip,
	get_manual_holdings,
	save_manual_holding,
	delete_manual_holding,
)

from family_erp.api.portfolio_perf import (  # noqa: F401
	get_holdings_performance,
	refresh_holdings_performance,
	get_holdings_history,
	get_allocation_targets,
	save_allocation_targets,
	get_dividend_summary,
	import_stock_cost_basis,
)

from family_erp.api.tier1 import (  # noqa: F401
	get_safe_to_spend,
	get_reviewed_jes,
	toggle_je_reviewed,
	get_due_review_items,
	get_pending_possible_matches,
	link_pending_row_to_je,
	get_cc_settings,
	save_cc_setting,
	dismiss_pending_match,
	mark_all_jes_reviewed,
	get_tx_comments,
	add_tx_comment,
	link_all_safe_pending_matches,
)

from family_erp.api.tier2 import (  # noqa: F401
	get_consolidated_family_overview,
	get_loans,
	save_loan,
	delete_loan,
	simulate_loan_prepayment,
	search_mf_schemes,
	refresh_mf_navs,
	get_fx_rates,
	refresh_fx_rates,
	save_fx_rate,
)

from family_erp.api.tier3 import (  # noqa: F401
	get_yoy_variance,
	scan_receipt_for_autofill,
	simulate_rule_replay_90d,
	preview_monthly_snapshot,
	send_monthly_snapshot_now,
)

from family_erp.api.extras import (  # noqa: F401
	get_financial_ratios,
	import_holdings_csv,
	get_email_digest_status,
	get_gyftr_config,
	save_gyftr_config,
	preview_gyftr_email_parse,
	seed_budgets_from_median,
	clear_noise_unmatched_logs,
	get_property_yield_summary,
)

from family_erp.api.household_ops import (  # noqa: F401
	get_compliance_items,
	save_compliance_item,
	delete_compliance_item,
	advance_compliance_item,
	get_tneb_paid_status,
	toggle_tneb_paid,
	auto_match_tneb_payments,
	get_tenant_statement,
	get_vault_items,
	save_vault_item,
	delete_vault_item,
	upload_vault_file,
	quick_learn_rule,
	get_income_stability_report,
	get_fire_projection,
	run_health_check,
	global_deep_search,
)

from family_erp.api.wealth_alerts import (  # noqa: F401
	get_reward_cards,
	save_reward_card,
	log_reward_points,
	delete_reward_card,
	get_portfolio_analytics,
	save_investment_lot,
	delete_investment_lot,
	preview_tx_alert_parse,
	get_alert_vs_statement_stats,
	record_on_behalf_family_due,
)

from family_erp.api.insights import (  # noqa: F401
	get_upcoming_due,
	get_net_worth_and_savings_trend,
	suggest_budget_limits,
	get_command_palette_index,
)


@frappe.whitelist()
def get_account_groups_for_create():
	"""Return group Accounts for creating a new leaf Account in the locked company."""
	company, can_write = _resolve_portal_company()
	groups = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 1},
		fields=["name", "account_name", "root_type", "account_type"],
		order_by="root_type asc, account_name asc",
		limit_page_length=200,
	)
	return {"ok": True, "company": company, "can_write": can_write, "groups": groups}


@frappe.whitelist(methods=["POST"])
def create_portal_account(account_data):
	"""Create a new leaf Account strictly inside the user's locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	data = _parse_json_dict(account_data)
	account_name = (data.get("account_name") or "").strip()
	parent_account = (data.get("parent_account") or "").strip()
	account_type = (data.get("account_type") or "").strip()
	if not account_name:
		frappe.throw(_("Account Name is required."))
	if not parent_account:
		frappe.throw(_("Parent Group Account is required."))
	parent_info = frappe.db.get_value("Account", parent_account, ["company", "is_group", "root_type"], as_dict=True)
	if not parent_info or not parent_info.is_group:
		frappe.throw(_("Select a valid group account."))
	if parent_info.company != company:
		frappe.throw(_("Parent account belongs to another company."), frappe.PermissionError)

	prev_ignore = frappe.flags.ignore_permissions
	try:
		frappe.flags.ignore_permissions = True
		doc = frappe.new_doc("Account")
		doc.account_name = account_name
		doc.parent_account = parent_account
		doc.company = company
		doc.is_group = 0
		if account_type:
			doc.account_type = account_type
		doc.flags.ignore_permissions = True
		doc.insert()
		return {"ok": True, "name": doc.name, "account_name": doc.account_name, "root_type": doc.root_type}
	finally:
		frappe.flags.ignore_permissions = prev_ignore

from family_erp.api.savings import (  # noqa: F401
	get_savings_goals,
	save_savings_goal,
	adjust_savings_goal,
	delete_savings_goal,
)

from family_erp.api.amazon import (  # noqa: F401
	get_amazon_last_tx_date,
	ingest_amazon_pay_transactions,
)

from family_erp.api.tneb import (  # noqa: F401
	download_tneb_userscript,
	ingest_tneb_readings,
	get_tneb_readings,
)

from family_erp.api.advisory import (  # noqa: F401
	get_home_advisories,
	dismiss_home_advisory,
	restore_home_advisories,
	set_advisory_tax_regime,
	get_advisory_settings,
	save_advisory_settings,
	get_zakaath_profile,
	save_zakaath_profile,
	fetch_metal_market_rates,
	get_jewellery_tx_options,
	record_jewellery_transaction,
	get_jewellery_accounts_list,
	get_jewellery_tx_history,
	get_jewellery_tx_detail,
	get_household_members,
	save_household_members,
	get_portal_account_meta,
	update_portal_account,
)

from family_erp.api.financial_insights import (  # noqa: F401
	get_financial_insights,
	save_insight_preference,
)

from family_erp.api.groups import (  # noqa: F401
	get_my_family_group,
	get_group_manageable_companies,
	create_family_group,
	join_family_group,
	regenerate_group_invite_code,
	set_member_consent,
	remove_group_member,
	update_family_group_settings,
	install_starter_rule_pack,
)

from family_erp.api.parser_templates import (  # noqa: F401
	list_parser_templates,
	save_parser_template,
	delete_parser_template,
	test_parser_config,
)


@frappe.whitelist()
def get_ledger_version():
	"""Return lightweight cache-backed ledger mutation token for the resolved portal company."""
	from family_erp.utils.ledger_events import get_ledger_version_token

	company, _can_write = _resolve_portal_company()
	return {"ok": True, "company": company, "version": get_ledger_version_token(company)}


@frappe.whitelist()
def get_balance_sheet_data(as_on_date=None):
	"""Return grouped Balance Sheet snapshot as of `as_on_date` (defaults to today)."""
	from family_erp.www.family.index import _populate_balance_sheet

	company, _can_write = _resolve_portal_company()
	effective_as_on = str(getdate(as_on_date)) if as_on_date else today()
	ctx = {}
	_populate_balance_sheet(ctx, company, effective_as_on)
	ctx["bs_as_on_date"] = effective_as_on
	ctx["company"] = company
	return ctx
