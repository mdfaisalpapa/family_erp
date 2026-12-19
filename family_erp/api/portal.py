# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import ipaddress
import json
import re
import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import add_days, cint, flt, get_first_day, get_last_day, getdate, nowdate, today
from family_erp.utils.rules_engine import (
	clear_rules_cache,
	compute_all_rule_conflicts,
	evaluate_rules,
	find_rule_conflicts,
	serialize_rule_doc,
)
from family_erp.api.portal_common import (
	classify_account_group as _classify_account_group,
	is_liquid_account as _is_liquid_account,
	normalize_tx_type as _normalize_tx_type,
	parse_csv_list as _parse_csv_list,
	resolve_portal_company as _resolve_portal_company,
)


CREDIT_CARD_SQL = "(acc.account_name LIKE 'Credit Card%%' OR acc.parent_account LIKE '%%Credit Card%%')"


def _infer_je_details(je, jea_rows, attachments_count, family_tx=None):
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
		"description": je.user_remark or je.remark or "",
		"attachments_count": attachments_count,
		"tags": _parse_csv_list(je.get("_user_tags")),
		"is_family_tx": bool(family_tx),
		"is_family_primary": bool(family_tx and family_tx.get("primary_journal_entry") == je.name),
		"family_transaction": family_tx.get("name") if family_tx else "",
		"family_company": family_tx.get("family_company") if family_tx else "",
		"family_tx_type": family_tx.get("transaction_type") if family_tx else "",
		"family_funding_account": family_tx.get("funding_account") if family_tx else "",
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

	return [
		_infer_je_details(je, jea_by_parent.get(je.name, []), att_map.get(je.name, 0), ft_map.get(je.name))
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
	bs_rows = frappe.db.sql(
		"""
		SELECT
			acc.root_type,
			COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr,
			COALESCE(SUM(CASE WHEN acc.account_type IN ('Bank', 'Cash') THEN gle.debit - gle.credit ELSE 0 END), 0) AS bank_cash_bal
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
		acc["balance"] = flt(acc["balance"], 2)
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

	# 5b. Full Income & Expenditure category breakdown for interactive pie charts
	company_abbr = frappe.db.get_value("Company", company, "abbr") or ""
	abbr_suffix = f" - {company_abbr}" if company_abbr else ""
	cat_rows = frappe.db.sql(
		'''
		SELECT
			acc.name AS account,
			acc.account_name,
			acc.root_type,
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
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type IN ('Income', 'Expense')
			AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s
			AND gle.posting_date <= %(today_str)s
		GROUP BY acc.name, acc.account_name, acc.root_type
		HAVING amount > 0.01
		ORDER BY amount DESC, acc.account_name ASC
		''',
		{"company": company, "from_date": from_date, "to_date": to_date, "today_str": today_str},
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
			like_clauses.append(f"CONCAT(',', COALESCE(je._user_tags, ''), ',') LIKE CONCAT('%,', %({key})s, ',%')")
			todo_params[key] = t_name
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


@frappe.whitelist()
def get_transactions(search="", account="", tx_type="", tag="", tags="", from_date=None, to_date=None, limit=50, offset=0):
	"""
	Queries non-cancelled Journal Entries for the locked company and returns structured transactions with tags.
	"""
	company, can_write = _resolve_portal_company()

	limit = min(max(cint(limit) or 50, 1), 200)
	offset = max(cint(offset) or 0, 0)
	search = (search or "").strip()
	account = (account or "").strip()
	tx_type = _normalize_tx_type(tx_type)
	tag = (tag or "").strip()
	selected_tags = []
	if tags:
		if isinstance(tags, (list, tuple)):
			raw_tags = list(tags)
		else:
			raw_str = str(tags).strip()
			if raw_str.startswith("["):
				try:
					parsed = frappe.parse_json(raw_str)
					raw_tags = parsed if isinstance(parsed, list) else [raw_str]
				except Exception:
					raw_tags = raw_str.split(",")
			else:
				raw_tags = raw_str.split(",")
		for item in raw_tags:
			cleaned = str(item or "").strip()
			if cleaned and cleaned not in selected_tags:
				selected_tags.append(cleaned)
	elif tag and tag not in selected_tags:
		selected_tags.append(tag)

	conds = ["je.company = %(company)s", "je.docstatus = 1"]
	params = {"company": company}

	if from_date:
		conds.append("je.posting_date >= %(from_date)s")
		params["from_date"] = str(getdate(from_date))
	conds.append("je.posting_date <= %(to_date)s")
	params["to_date"] = str(getdate(to_date)) if to_date else today()
	if account:
		conds.append(
			"EXISTS (SELECT 1 FROM `tabJournal Entry Account` j WHERE j.parent = je.name AND j.account = %(account)s)"
		)
		params["account"] = account
	if selected_tags:
		tag_clauses = []
		for idx, t_name in enumerate(selected_tags):
			t_key = f"filter_tag_{idx}"
			tag_clauses.append(f"CONCAT(',', COALESCE(je._user_tags, ''), ',') LIKE CONCAT('%%,', %({t_key})s, ',%%')")
			params[t_key] = t_name
		conds.append("(" + " OR ".join(tag_clauses) + ")")
	if search:
		conds.append(
			"""(
				je.name LIKE %(search)s
				OR COALESCE(je.user_remark, '') LIKE %(search)s
				OR COALESCE(je.remark, '') LIKE %(search)s
				OR COALESCE(je._user_tags, '') LIKE %(search)s
				OR EXISTS (
					SELECT 1 FROM `tabJournal Entry Account` j
					WHERE j.parent = je.name AND j.account LIKE %(search)s
				)
			)"""
		)
		params["search"] = f"%{search}%"

	where_sql = " AND ".join(conds)

	if tx_type:
		je_rows = frappe.db.sql(
			f"""
			SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
			FROM `tabJournal Entry` je
			WHERE {where_sql}
			ORDER BY je.posting_date DESC, je.creation DESC
			""",
			params,
			as_dict=True,
		)
		hydrated = _hydrate_je_list(je_rows)
		filtered = [item for item in hydrated if item["tx_type"] == tx_type]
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

	settings = frappe.get_single("Family Accounting Settings")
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
	settings = frappe.get_single("Family Accounting Settings")
	if company != settings.primary_company:
		return None
	for m in (settings.company_mappings or []):
		if m.family_company and m.primary_clearing_account == account:
			return m
	return None


def _validate_account_belongs_to(account, expected_company, label):
	if not account:
		frappe.throw(_("{0} is required.").format(label))
	row = frappe.db.get_value(
		"Account",
		account,
		["name", "company", "is_group", "root_type"],
		as_dict=True,
	)
	if not row:
		frappe.throw(_("{0} '{1}' does not exist.").format(label, account))
	if row.is_group:
		frappe.throw(_("{0} '{1}' cannot be a group account.").format(label, account))
	if row.company != expected_company:
		frappe.throw(
			_("{0} '{1}' does not belong to Company '{2}'.").format(label, account, expected_company),
			frappe.PermissionError,
		)
	return row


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
):
	"""
	Creates and submits a Family Transaction, Quick Expense, or Journal Entry
	strictly scoped to the user's locked Company, and applies optional tags.
	"""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	tx_type = _normalize_tx_type(tx_type)
	if tx_type not in ("Expense", "Income", "Transfer", "Family"):
		frappe.throw(_("Invalid transaction type: {0}").format(tx_type))

	amt = flt(amount)
	if amt <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	posting_date = str(getdate(posting_date))
	description = (description or "").strip()
	tags_list = _parse_csv_list(tags)

	if splits:
		import json
		split_rows = json.loads(splits) if isinstance(splits, str) else splits
		if isinstance(split_rows, list) and len(split_rows) > 0:
			clean_splits = []
			for s in split_rows:
				s_acc = (s.get("account") or "").strip()
				s_amt = flt(s.get("amount"))
				if not s_acc or s_amt <= 0:
					frappe.throw(_("Each split row requires an account and amount > 0."))
				_validate_account_company(s_acc, company)
				clean_splits.append({"account": s_acc, "amount": s_amt})
			if abs(sum(s["amount"] for s in clean_splits) - amt) > 0.01:
				frappe.throw(_("Split amounts must equal total amount ({0}).").format(amt))
			je = frappe.new_doc("Journal Entry")
			je.voucher_type = "Journal Entry"
			je.company = company
			je.posting_date = posting_date
			je.user_remark = description
			if tx_type == "Income":
				_validate_account_company(to_account, company)
				je.append("accounts", {"account": to_account, "debit_in_account_currency": amt})
				for s in clean_splits:
					je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
			else:
				_validate_account_company(from_account, company)
				je.append("accounts", {"account": from_account, "credit_in_account_currency": amt})
				for s in clean_splits:
					je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
			je.insert(ignore_permissions=True)
			je.submit()
			for t in tags_list:
				DocTags("Journal Entry").add(je.name, t)
			return {"voucher_type": "Journal Entry", "voucher_no": je.name}

	if tx_type != "Family":
		from_fam = _resolve_family_mapping_for_account(company, from_account)
		to_fam = _resolve_family_mapping_for_account(company, to_account)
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

	if tx_type == "Family" and family_company:
		settings = frappe.get_single("Family Accounting Settings")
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
		frappe.db.commit()

		return {
			"doctype": "Family Transaction",
			"name": ft.name,
			"journal_entry": ft.primary_journal_entry,
			"counterparty_journal_entry": ft.counterparty_journal_entry,
			"tags": applied_tags,
		}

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
		frappe.db.commit()

		return {
			"doctype": "Quick Expense",
			"name": qe.name,
			"journal_entry": qe.journal_entry,
			"tags": applied_tags,
		}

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
	frappe.db.commit()

	return {
		"doctype": "Journal Entry",
		"name": je.name,
		"journal_entry": je.name,
		"tags": applied_tags,
	}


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

	if splits:
		import json
		split_rows = json.loads(splits) if isinstance(splits, str) else splits
		if isinstance(split_rows, list) and len(split_rows) > 0:
			amt = flt(amount) if amount is not None else flt(old_je.total_debit)
			if amt <= 0:
				frappe.throw(_("Amount must be greater than zero."))
			clean_splits = []
			for s in split_rows:
				s_acc = (s.get("account") or "").strip()
				s_amt = flt(s.get("amount"))
				if not s_acc or s_amt <= 0:
					frappe.throw(_("Each split row requires an account and amount > 0."))
				_validate_account_company(s_acc, company)
				clean_splits.append({"account": s_acc, "amount": s_amt})
			if abs(sum(s["amount"] for s in clean_splits) - amt) > 0.01:
				frappe.throw(_("Split amounts must equal total amount ({0}).").format(amt))
			post_dt = str(getdate(posting_date)) if posting_date else str(old_je.posting_date)
			desc_val = (description if description is not None else old_je.user_remark) or ""
			eff_type = _normalize_tx_type(tx_type) if tx_type else "Expense"
			old_je.cancel()
			new_je = frappe.new_doc("Journal Entry")
			new_je.voucher_type = "Journal Entry"
			new_je.company = company
			new_je.posting_date = post_dt
			new_je.user_remark = desc_val
			if eff_type == "Income":
				dep_acc = (destination_account or "").strip()
				_validate_account_company(dep_acc, company)
				new_je.append("accounts", {"account": dep_acc, "debit_in_account_currency": amt})
				for s in clean_splits:
					new_je.append("accounts", {"account": s["account"], "credit_in_account_currency": s["amount"]})
			else:
				src_acc = (source_account or "").strip()
				_validate_account_company(src_acc, company)
				new_je.append("accounts", {"account": src_acc, "credit_in_account_currency": amt})
				for s in clean_splits:
					new_je.append("accounts", {"account": s["account"], "debit_in_account_currency": s["amount"]})
			new_je.insert(ignore_permissions=True)
			new_je.submit()
			if tags is not None:
				for t in _parse_csv_list(tags):
					DocTags("Journal Entry").add(new_je.name, t)
			return {"ok": True, "voucher": new_je.name}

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

	hydrated_old = _hydrate_je_list([old_je])[0]
	new_date = str(getdate(posting_date)) if posting_date else str(old_je.posting_date)
	new_amt = flt(amount) if amount is not None and str(amount).strip() != "" else flt(hydrated_old.get("amount"))
	if new_amt <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	new_desc = (old_je.user_remark or old_je.remark or "") if description is None else str(description).strip()
	tags_list = hydrated_old.get("tags", []) if tags is None else _parse_csv_list(tags)
	raw_tx_type = (tx_type or "").strip()
	if raw_tx_type.lower() == "regular":
		norm_type = "Regular"
	elif raw_tx_type:
		norm_type = _normalize_tx_type(raw_tx_type)
	else:
		norm_type = "Family" if ft_existing else ""
	family_company = (family_company or "").strip()
	family_tx_type = (family_tx_type or "").strip()

	if norm_type != "Family":
		chk_src = (source_account or hydrated_old.get("from_account") or "").strip()
		chk_dst = (destination_account or hydrated_old.get("to_account") or "").strip()
		src_fam = _resolve_family_mapping_for_account(company, chk_src)
		dst_fam = _resolve_family_mapping_for_account(company, chk_dst)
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
		settings = frappe.get_single("Family Accounting Settings")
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
		_validate_account_belongs_to(new_src, company, "Funding Account")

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
				old_je.flags.ignore_permissions = True
				old_je.cancel()

		new_ft = frappe.new_doc("Family Transaction")
		new_ft.posting_date = new_date
		new_ft.transaction_type = family_tx_type or "Expense Paid on Behalf"
		new_ft.primary_company = company
		new_ft.funding_account = new_src
		new_ft.family_company = family_company
		new_ft.amount = new_amt
		new_ft.description = new_desc
		new_ft.flags.ignore_permissions = True
		new_ft.insert()
		new_ft.submit()

		_apply_tags_to_je(new_ft.primary_journal_entry, tags_list)
		frappe.db.commit()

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

	_apply_tags_to_je(new_je.name, tags_list)
	frappe.db.commit()

	updated_tx = _hydrate_je_list([new_je])[0]
	return {
		"ok": True,
		"old_voucher": voucher,
		"voucher": new_je.name,
		"transaction": updated_tx,
	}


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

	qe_name = frappe.db.get_value(
		"Quick Expense",
		{"journal_entry": voucher_no, "docstatus": 1, "company": company},
		"name",
	)
	if qe_name:
		qe = frappe.get_doc("Quick Expense", qe_name)
		qe.flags.ignore_permissions = True
		qe.cancel()
		frappe.db.commit()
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
		frappe.db.commit()
		return {
			"ok": True,
			"status": "cancelled",
			"doctype": "Family Transaction",
			"name": ft.name,
			"voucher": voucher_no,
			"voucher_no": voucher_no,
		}

	je.flags.ignore_permissions = True
	je.cancel()
	frappe.db.commit()
	return {
		"ok": True,
		"status": "cancelled",
		"doctype": "Journal Entry",
		"name": je.name,
		"voucher": voucher_no,
		"voucher_no": voucher_no,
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

	if from_account:
		_validate_account_belongs_to(from_account, company, "From Account")
	if to_account:
		target_company = family_company if (tx_type == "Family" and family_company) else company
		_validate_account_belongs_to(to_account, target_company, "To Account")

	if family_company:
		settings = frappe.get_single("Family Accounting Settings")
		mapped = [m.family_company for m in settings.company_mappings if m.family_company]
		if family_company not in mapped:
			frappe.throw(_("Invalid Family Company '{0}'.").format(family_company))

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
	frappe.db.commit()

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
	frappe.db.commit()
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
	frappe.db.commit()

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
	frappe.db.commit()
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
		doc_tags.remove(voucher_no, tag_name)

	frappe.db.commit()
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
	except Exception:
		pass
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
		except Exception:
			pass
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
			{"company": company, "account_name": acc_name, "is_group": 0, "name": ["!=", exclude_account]},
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
		out.append({
			"account": r.account,
			"label": raw_label,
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
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 0
			AND gle.voucher_type != 'Period Closing Voucher'
			AND acc.root_type IN ('Income', 'Expense')
			AND gle.posting_date BETWEEN %(trend_start)s AND %(today)s
		GROUP BY DATE_FORMAT(gle.posting_date, '%%Y-%%m'), acc.root_type, gle.account, acc.account_name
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
		fields=["name", "budget_name", "expense_account", "period_type", "limit_amount", "is_active"],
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

	out = []
	for b in budgets:
		limit_amt = flt(b.limit_amount, 2)
		spent = yearly_spent.get(b.expense_account, 0.0) if b.period_type == "Yearly" else monthly_spent.get(b.expense_account, 0.0)
		remaining = flt(limit_amt - spent, 2)
		pct = round((spent / limit_amt) * 100, 1) if limit_amt > 0 else 0.0
		if spent > limit_amt:
			status = "over"
		elif pct >= 80.0:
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
			"spent": spent,
			"remaining": remaining,
			"percent_used": pct,
			"status": status,
			"month": target_month,
			"is_active": cint(b.is_active),
		})
	return out


@frappe.whitelist()
def get_accounts_overview():
	"""Returns non-group accounts with live balances (Dr-Cr for Asset, Cr-Dr for Liability/Equity) and pin status."""
	company, can_write = _resolve_portal_company()
	prefs = _get_user_preferences(frappe.session.user, company)
	pinned_set = set(prefs["pinned_accounts"])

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
			AND gle.posting_date <= %(today)s
		WHERE acc.company = %(company)s
			AND acc.is_group = 0
			AND (
				acc.account_type IN ('Bank', 'Cash', 'Receivable', 'Payable')
				OR {CREDIT_CARD_SQL}
				OR acc.root_type IN ('Asset', 'Liability')
			)
		GROUP BY acc.name, acc.account_name, acc.account_type, acc.root_type, acc.parent_account, acc.disabled
		HAVING acc.disabled = 0 OR ABS(raw_dr_cr) >= 0.01
		ORDER BY acc.root_type ASC, acc.account_type DESC, acc.account_name ASC
		""",
		{"company": company, "today": today()},
		as_dict=True,
	)

	items = []
	for r in rows:
		raw_val = flt(r.raw_dr_cr, 2)
		bal = flt(-raw_val, 2) if r.root_type in ("Liability", "Equity") else raw_val
		# Skip inactive/unused non-liquid zero accounts with 0 transactions
		if not _is_liquid_account(r) and r.tx_count == 0 and abs(bal) < 0.01:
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
		})

	items.sort(key=lambda x: (0 if x["is_pinned"] else 1, x["group_label"], x["account_name"]))
	return {"items": items, "can_write": can_write, "company": company}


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
	frappe.db.commit()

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
def save_budget(budget_name, expense_account, limit_amount, period_type="Monthly", is_active=1, name=None):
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
	doc.is_active = 1 if cint(is_active) else 0
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()

	return {
		"name": doc.name,
		"company": doc.company,
		"budget_name": doc.budget_name,
		"expense_account": doc.expense_account,
		"period_type": doc.period_type,
		"limit_amount": flt(doc.limit_amount, 2),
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
	frappe.db.commit()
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
	frappe.db.commit()
	return _get_user_preferences(user, company)


@frappe.whitelist()
def get_automation_rules():
	"""
	Returns all Family Rule Groups (ordered by sort_order ASC, title ASC) with their nested
	Family Automation Rules (ordered by sort_order ASC, title ASC), triggers, and actions.
	"""
	_company, can_write = _resolve_portal_company()

	groups = frappe.get_all(
		"Family Rule Group",
		fields=["name", "title", "sort_order", "is_active", "description"],
		order_by="sort_order asc, title asc",
	)
	rules = frappe.get_all(
		"Family Automation Rule",
		fields=["name", "title", "rule_group", "sort_order", "is_active", "match_all", "stop_processing"],
		order_by="sort_order asc, title asc",
	)

	rule_names = [r.name for r in rules]
	trig_by_rule = {}
	act_by_rule = {}
	if rule_names:
		for t in frappe.get_all(
			"Family Rule Trigger",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "trigger_type", "trigger_value", "negated"],
			order_by="idx asc",
		):
			trig_by_rule.setdefault(t.parent, []).append(
				{
					"trigger_type": t.trigger_type or "",
					"trigger_value": t.trigger_value or "",
					"negated": cint(t.negated),
				}
			)
		for a in frappe.get_all(
			"Family Rule Action",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "action_type", "action_value"],
			order_by="idx asc",
		):
			act_by_rule.setdefault(a.parent, []).append(
				{
					"action_type": a.action_type or "",
					"action_value": a.action_value or "",
				}
			)

	serialized_rules = []
	rules_by_group = {}
	for r in rules:
		item = {
			"name": r.name,
			"title": r.title or "",
			"rule_group": r.rule_group or "",
			"sort_order": cint(r.sort_order),
			"is_active": cint(r.is_active),
			"match_all": cint(r.match_all),
			"stop_processing": cint(r.stop_processing),
			"triggers": trig_by_rule.get(r.name, []),
			"actions": act_by_rule.get(r.name, []),
		}
		serialized_rules.append(item)
		rules_by_group.setdefault(r.rule_group, []).append(item)

	conflicts_map = compute_all_rule_conflicts(serialized_rules)
	conflict_count = 0
	active_conflict_count = 0
	for item in serialized_rules:
		item_conflicts = conflicts_map.get(item["name"], [])
		item["conflicts"] = item_conflicts
		if item_conflicts:
			conflict_count += 1
			if item["is_active"] == 1 and any(c.get("is_active") == 1 for c in item_conflicts):
				active_conflict_count += 1

	groups_out = []
	for g in groups:
		grules = rules_by_group.get(g.name, [])
		groups_out.append(
			{
				"name": g.name,
				"title": g.title or g.name,
				"sort_order": cint(g.sort_order),
				"is_active": cint(g.is_active),
				"description": g.description or "",
				"active_count": sum(1 for r in grules if r["is_active"] == 1),
				"total_count": len(grules),
				"rules": grules,
			}
		)

	return {
		"groups": groups_out,
		"total_rules": len(rules),
		"active_rules": sum(1 for r in rules if cint(r.is_active) == 1),
		"conflict_count": conflict_count,
		"active_conflict_count": active_conflict_count,
		"can_write": can_write,
	}


def _load_all_serialized_rules():
	rules = frappe.get_all(
		"Family Automation Rule",
		fields=["name", "title", "rule_group", "sort_order", "is_active", "match_all", "stop_processing"],
	)
	rule_names = [r.name for r in rules]
	trig_by_rule = {}
	act_by_rule = {}
	if rule_names:
		for t in frappe.get_all(
			"Family Rule Trigger",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "trigger_type", "trigger_value", "negated"],
			order_by="idx asc",
		):
			trig_by_rule.setdefault(t.parent, []).append(
				{
					"trigger_type": t.trigger_type or "",
					"trigger_value": t.trigger_value or "",
					"negated": cint(t.negated),
				}
			)
		for a in frappe.get_all(
			"Family Rule Action",
			filters={"parenttype": "Family Automation Rule", "parent": ["in", rule_names]},
			fields=["parent", "action_type", "action_value"],
			order_by="idx asc",
		):
			act_by_rule.setdefault(a.parent, []).append(
				{
					"action_type": a.action_type or "",
					"action_value": a.action_value or "",
				}
			)
	return [
		{
			"name": r.name,
			"title": r.title or "",
			"rule_group": r.rule_group or "",
			"sort_order": cint(r.sort_order),
			"is_active": cint(r.is_active),
			"match_all": cint(r.match_all),
			"stop_processing": cint(r.stop_processing),
			"triggers": trig_by_rule.get(r.name, []),
			"actions": act_by_rule.get(r.name, []),
		}
		for r in rules
	]


def _parse_json_dict(raw):
	if raw is None:
		return {}
	if isinstance(raw, str):
		return frappe.parse_json(raw) or {}
	if isinstance(raw, dict):
		return raw
	return {}


def _doctype_select_options(doctype, fieldname):
	meta = frappe.get_meta(doctype)
	df = meta.get_field(fieldname)
	if not df or not df.options:
		return set()
	return {opt.strip() for opt in df.options.split("\n") if opt.strip()}


@frappe.whitelist(methods=["POST"])
def check_automation_rule_conflicts(rule_data=None, exclude_name=None):
	"""Checks candidate rule_data against all existing Family Automation Rules for duplicates/conflicts."""
	_resolve_portal_company()
	data = _parse_json_dict(rule_data)
	excl = (exclude_name or data.get("name") or "").strip() or None
	existing = _load_all_serialized_rules()
	conflicts = find_rule_conflicts(data, existing, exclude_name=excl)
	return {"conflicts": conflicts}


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
	if log.company and log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	if log.status == "Imported":
		frappe.throw(_("Cannot delete an already imported statement log."))
	frappe.delete_doc("Email Statement Log", log_name, ignore_permissions=True)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def set_staged_row_splits(log_name, row_name, splits_json=""):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)
	log = frappe.get_doc("Email Statement Log", log_name)
	if log.company and log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	target_row = next((r for r in (log.staged_rows or []) if r.name == row_name), None)
	if not target_row:
		frappe.throw(_("Staged row not found."))
	if target_row.stage_status == "Imported":
		frappe.throw(_("Imported rows cannot be modified."))
	target_row.splits_json = (splits_json or "").strip()
	log.save(ignore_permissions=True)
	return {"ok": True, "splits_json": target_row.splits_json}


@frappe.whitelist(methods=["POST"])
def toggle_staged_row_skip(log_name, row_name):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)
	log = frappe.get_doc("Email Statement Log", log_name)
	if log.company and log.company != company:
		frappe.throw(_("Statement log belongs to another company."), frappe.PermissionError)
	target_row = next((r for r in (log.staged_rows or []) if r.name == row_name), None)
	if not target_row:
		frappe.throw(_("Staged row not found."))
	if target_row.stage_status == "Imported":
		frappe.throw(_("Imported rows cannot be skipped."))
	target_row.stage_status = "Pending" if target_row.stage_status == "Skipped" else "Skipped"
	log.save(ignore_permissions=True)
	return {"ok": True, "stage_status": target_row.stage_status}


@frappe.whitelist(methods=["POST"])
def save_automation_rule(rule_data, allow_conflicts=0):
	"""Creates or updates a Family Automation Rule with validation and conflict detection."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission to modify automation rules."), frappe.PermissionError)

	data = _parse_json_dict(rule_data)
	rule_name = (data.get("name") or data.get("rule_name") or "").strip()
	title = (data.get("title") or "").strip()
	rule_group = (data.get("rule_group") or "").strip()
	triggers = data.get("triggers") or []
	actions = data.get("actions") or []

	if not title:
		frappe.throw(_("Rule title is required."))
	if not rule_group or not frappe.db.exists("Family Rule Group", rule_group):
		frappe.throw(_("A valid Rule Group is required."))
	if not triggers:
		frappe.throw(_("At least one trigger is required."))
	if not actions:
		frappe.throw(_("At least one action is required."))

	valid_triggers = _doctype_select_options("Family Rule Trigger", "trigger_type")
	valid_actions = _doctype_select_options("Family Rule Action", "action_type")

	clean_triggers = []
	for t in triggers:
		t_type = (t.get("trigger_type") or "").strip()
		if valid_triggers and t_type not in valid_triggers:
			frappe.throw(_("Invalid trigger type: {0}").format(t_type))
		clean_triggers.append(
			{
				"trigger_type": t_type,
				"trigger_value": "" if t.get("trigger_value") is None else str(t.get("trigger_value")),
				"negated": cint(t.get("negated") if t.get("negated") is not None else t.get("invert")),
			}
		)

	clean_actions = []
	for a in actions:
		a_type = (a.get("action_type") or "").strip()
		if valid_actions and a_type not in valid_actions:
			frappe.throw(_("Invalid action type: {0}").format(a_type))
		clean_actions.append(
			{
				"action_type": a_type,
				"action_value": "" if a.get("action_value") is None else str(a.get("action_value")),
			}
		)

	candidate = {
		"name": rule_name or None,
		"title": title,
		"rule_group": rule_group,
		"match_all": cint(data.get("match_all", 1)),
		"stop_processing": cint(data.get("stop_processing", 0)),
		"is_active": cint(data.get("is_active", 1)),
		"triggers": clean_triggers,
		"actions": clean_actions,
	}

	existing = _load_all_serialized_rules()
	conflicts = find_rule_conflicts(candidate, existing, exclude_name=rule_name or None)
	if conflicts and not cint(allow_conflicts):
		return {
			"ok": False,
			"needs_confirmation": True,
			"conflicts": conflicts,
			"message": _("Found {0} potential duplicate or conflicting rule(s).").format(len(conflicts)),
		}

	if rule_name:
		if not frappe.db.exists("Family Automation Rule", rule_name):
			frappe.throw(_("Family Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)
		doc = frappe.get_doc("Family Automation Rule", rule_name)
	else:
		doc = frappe.new_doc("Family Automation Rule")

	doc.title = title
	doc.rule_group = rule_group
	doc.sort_order = cint(data.get("sort_order", 10))
	doc.is_active = cint(data.get("is_active", 1))
	doc.match_all = cint(data.get("match_all", 1))
	doc.stop_processing = cint(data.get("stop_processing", 0))
	doc.set("triggers", clean_triggers)
	doc.set("actions", clean_actions)
	doc.flags.ignore_permissions = True
	doc.save() if rule_name else doc.insert()

	clear_rules_cache()
	frappe.db.commit()
	return {"ok": True, "rule_name": doc.name, "conflicts": conflicts}


@frappe.whitelist(methods=["POST"])
def delete_automation_rule(rule_name):
	"""Deletes a Family Automation Rule and clears the rules cache."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission to modify automation rules."), frappe.PermissionError)
	if not rule_name or not frappe.db.exists("Family Automation Rule", rule_name):
		frappe.throw(_("Family Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)

	frappe.delete_doc("Family Automation Rule", rule_name, ignore_permissions=True)
	clear_rules_cache()
	frappe.db.commit()
	return {"ok": True, "deleted": rule_name}


def _toggle_rule_doc(doctype, docname, is_active):
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission to modify automation rules."), frappe.PermissionError)
	if not docname or not frappe.db.exists(doctype, docname):
		frappe.throw(_("{0} '{1}' does not exist.").format(doctype, docname), frappe.DoesNotExistError)

	doc = frappe.get_doc(doctype, docname)
	doc.is_active = 1 if cint(is_active) else 0
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
	return {"ok": True, "name": doc.name, "is_active": cint(doc.is_active)}


@frappe.whitelist(methods=["POST"])
def toggle_automation_rule(rule_name, is_active):
	"""Enables or disables a Family Automation Rule and clears the rules cache."""
	return _toggle_rule_doc("Family Automation Rule", rule_name, is_active)


@frappe.whitelist(methods=["POST"])
def toggle_rule_group(group_name, is_active):
	"""Enables or disables a Family Rule Group and clears the rules cache."""
	return _toggle_rule_doc("Family Rule Group", group_name, is_active)


@frappe.whitelist(methods=["POST"])
def save_rule_group(group_data):
	"""Creates or updates a Family Rule Group from the portal and clears the rules cache."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have permission to modify rule groups."), frappe.PermissionError)

	data = _parse_json_dict(group_data)
	name = (data.get("name") or "").strip()
	title = (data.get("title") or "").strip()
	if not title:
		frappe.throw(_("Rule Group title is required."))

	sort_order = cint(data.get("sort_order")) if data.get("sort_order") is not None else 10
	is_active = 1 if cint(data.get("is_active", 1)) else 0
	description = (data.get("description") or "").strip()

	if name and frappe.db.exists("Family Rule Group", name):
		doc = frappe.get_doc("Family Rule Group", name)
		doc.sort_order = sort_order
		doc.is_active = is_active
		doc.description = description
		doc.flags.ignore_permissions = True
		doc.save()
		if title != doc.name:
			if frappe.db.exists("Family Rule Group", title):
				frappe.throw(_("A Rule Group with this title already exists."))
			frappe.rename_doc("Family Rule Group", doc.name, title, force=True)
			doc = frappe.get_doc("Family Rule Group", title)
	else:
		if frappe.db.exists("Family Rule Group", title):
			frappe.throw(_("A Rule Group with this title already exists."))
		doc = frappe.new_doc("Family Rule Group")
		doc.title = title
		doc.sort_order = sort_order
		doc.is_active = is_active
		doc.description = description
		doc.flags.ignore_permissions = True
		doc.insert()

	clear_rules_cache()
	frappe.db.commit()
	return {"ok": True, "group_name": doc.name}


@frappe.whitelist(methods=["POST"])
def delete_rule_group(group_name):
	"""Deletes an empty Family Rule Group from the portal and clears the rules cache."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have permission to delete rule groups."), frappe.PermissionError)

	group_name = (group_name or "").strip()
	if not group_name or not frappe.db.exists("Family Rule Group", group_name):
		frappe.throw(_("Rule Group '{0}' does not exist.").format(group_name), frappe.DoesNotExistError)

	count = frappe.db.count("Family Automation Rule", {"rule_group": group_name})
	if count > 0:
		frappe.throw(
			_("Cannot delete group '{0}' because it still contains {1} rule(s). Move or delete those rules first.").format(
				group_name, count
			)
		)

	frappe.delete_doc("Family Rule Group", group_name, ignore_permissions=True)
	clear_rules_cache()
	frappe.db.commit()
	return {"ok": True}


@frappe.whitelist()
def test_automation_rule(rule_name, limit=25):
	"""
	Dry-run evaluates a Family Automation Rule against recent submitted Journal Entry records
	(capped at today()) without modifying any ledger entries.
	"""
	company, _can_write = _resolve_portal_company()
	if not rule_name or not frappe.db.exists("Family Automation Rule", rule_name):
		frappe.throw(_("Automation Rule '{0}' does not exist.").format(rule_name), frappe.DoesNotExistError)

	rule_doc = frappe.get_doc("Family Automation Rule", rule_name)
	rule_dict = serialize_rule_doc(rule_doc)

	limit = min(max(cint(limit) or 25, 1), 100)
	je_rows = frappe.db.sql(
		"""
		SELECT je.name, je.posting_date, je.user_remark, je.remark, je._user_tags
		FROM `tabJournal Entry` je
		WHERE je.company = %(company)s
			AND je.docstatus = 1
			AND je.posting_date <= %(today)s
		ORDER BY je.posting_date DESC, je.creation DESC
		LIMIT %(limit)s
		""",
		{"company": company, "today": today(), "limit": limit},
		as_dict=True,
	)
	raw_notes = {r.name: (r.remark or r.user_remark or "") for r in je_rows}
	hydrated = _hydrate_je_list(je_rows)

	matches = []
	for item in hydrated:
		tx_payload = {
			"transaction_type": item.get("tx_type") or "",
			"description": item.get("description") or "",
			"source_account": item.get("from_account") or "",
			"destination_account": item.get("to_account") or "",
			"notes": raw_notes.get(item.get("name"), ""),
			"amount": item.get("amount") or 0.0,
			"tags": item.get("tags") or [],
		}
		res = evaluate_rules(tx_payload, company=company, rules=[rule_dict])
		if res["matched_rules"]:
			acts = res["matched_rules"][0]["actions"]
			matches.append(
				{
					"name": item.get("name"),
					"voucher": item.get("name"),
					"posting_date": item.get("posting_date"),
					"tx_type": item.get("tx_type"),
					"amount": item.get("amount"),
					"source_account": item.get("from_account") or "",
					"destination_account": item.get("to_account") or "",
					"from_account": item.get("from_account") or "",
					"to_account": item.get("to_account") or "",
					"description": item.get("description") or "",
					"preview_actions": acts,
					"previewed_actions": acts,
					"previewed_payload": res["payload"],
					"skipped": res["skipped"],
				}
			)

	return {
		"rule": {
			"name": rule_doc.name,
			"title": rule_doc.title,
			"rule_group": rule_doc.rule_group,
		},
		"tested_count": len(hydrated),
		"matched_count": len(matches),
		"matches": matches,
	}


# --- Recurring Rules ---

RECURRING_RULE_FIELDS = [
	"name",
	"company",
	"rule_name",
	"is_active",
	"tx_type",
	"amount",
	"from_account",
	"to_account",
	"family_company",
	"family_tx_type",
	"description",
	"tags",
	"frequency",
	"repeat_interval",
	"day_of_month",
	"max_occurrences",
	"repetitions_done",
	"start_date",
	"end_date",
	"next_run_date",
	"last_run_date",
	"last_created_doctype",
	"last_created_docname",
]

RECURRING_EDITABLE_FIELDS = {
	"rule_name",
	"tx_type",
	"amount",
	"from_account",
	"to_account",
	"family_company",
	"family_tx_type",
	"description",
	"tags",
	"frequency",
	"repeat_interval",
	"day_of_month",
	"max_occurrences",
	"start_date",
	"end_date",
	"next_run_date",
	"is_active",
}


def _serialize_recurring_rule(row):
	return {
		"name": row.get("name"),
		"company": row.get("company"),
		"rule_name": row.get("rule_name") or "",
		"is_active": cint(row.get("is_active")),
		"tx_type": row.get("tx_type") or "Expense",
		"amount": flt(row.get("amount")),
		"from_account": row.get("from_account") or "",
		"to_account": row.get("to_account") or "",
		"family_company": row.get("family_company") or "",
		"family_tx_type": row.get("family_tx_type") or "",
		"description": row.get("description") or "",
		"tags": _parse_csv_list(row.get("tags")),
		"frequency": row.get("frequency") or "Monthly",
		"repeat_interval": max(cint(row.get("repeat_interval") or 1), 1),
		"day_of_month": cint(row.get("day_of_month")) or None,
		"max_occurrences": cint(row.get("max_occurrences")) or None,
		"repetitions_done": cint(row.get("repetitions_done")),
		"start_date": str(row.get("start_date")) if row.get("start_date") else "",
		"end_date": str(row.get("end_date")) if row.get("end_date") else "",
		"next_run_date": str(row.get("next_run_date")) if row.get("next_run_date") else "",
		"last_run_date": str(row.get("last_run_date")) if row.get("last_run_date") else "",
		"last_created_doctype": row.get("last_created_doctype") or "",
		"last_created_docname": row.get("last_created_docname") or "",
	}


def _validate_recurring_payload(company, tx_type, amount, from_account, to_account, family_company):
	if flt(amount) <= 0:
		frappe.throw(_("Amount must be greater than zero."))

	_validate_account_belongs_to(from_account, company, "From Account")
	if tx_type == "Family":
		settings = frappe.get_single("Family Accounting Settings")
		if company != settings.primary_company:
			frappe.throw(
				_("Inter-company Family Rules can only be created from {0}.").format(
					settings.primary_company
				),
				frappe.PermissionError,
			)
		mapped = [m.family_company for m in settings.company_mappings if m.family_company]
		if not family_company or family_company not in mapped:
			frappe.throw(_("Invalid Family Company '{0}'.").format(family_company or ""))
		if to_account:
			_validate_account_belongs_to(to_account, family_company, "Counterparty Account")
	else:
		if not to_account:
			frappe.throw(_("To Account is required."))
		_validate_account_belongs_to(to_account, company, "To Account")
		if from_account == to_account:
			frappe.throw(_("From Account and To Account cannot be the same."))


@frappe.whitelist()
def list_recurring_rules():
	"""Returns all Family Recurring Rule records for the user's locked Company."""
	company, can_write = _resolve_portal_company()
	rows = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company},
		fields=RECURRING_RULE_FIELDS,
		order_by="is_active desc, next_run_date asc, rule_name asc",
	)
	return {
		"items": [_serialize_recurring_rule(r) for r in rows],
		"can_write": can_write,
	}


@frappe.whitelist(methods=["POST"])
def create_recurring_rule(
	rule_name,
	tx_type,
	amount,
	from_account,
	frequency,
	start_date,
	to_account=None,
	family_company=None,
	family_tx_type=None,
	description=None,
	tags=None,
	end_date=None,
	repeat_interval=1,
	day_of_month=None,
	max_occurrences=None,
	is_active=1,
):
	"""Creates a Family Recurring Rule strictly scoped to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	rule_name = (rule_name or "").strip()
	if not rule_name:
		frappe.throw(_("Rule Name is required."))

	tx_type = _normalize_tx_type(tx_type)
	if tx_type not in ("Expense", "Income", "Transfer", "Family"):
		frappe.throw(_("Invalid transaction type: {0}").format(tx_type))

	if frequency not in ("Daily", "Weekly", "Monthly", "Yearly"):
		frappe.throw(_("Invalid frequency: {0}").format(frequency))

	_validate_recurring_payload(company, tx_type, amount, from_account, to_account, family_company)

	start_str = str(getdate(start_date))
	end_str = str(getdate(end_date)) if end_date else None

	doc = frappe.new_doc("Family Recurring Rule")
	doc.company = company
	doc.rule_name = rule_name
	doc.is_active = cint(is_active)
	doc.tx_type = tx_type
	doc.amount = flt(amount)
	doc.from_account = from_account
	doc.to_account = to_account or None
	doc.family_company = family_company or None
	doc.family_tx_type = family_tx_type or None
	doc.description = (description or "").strip()
	doc.tags = ", ".join(_parse_csv_list(tags))
	doc.frequency = frequency
	doc.repeat_interval = max(cint(repeat_interval or 1), 1)
	doc.day_of_month = cint(day_of_month) or None
	doc.max_occurrences = cint(max_occurrences) or None
	doc.repetitions_done = 0
	doc.start_date = start_str
	doc.end_date = end_str
	doc.next_run_date = start_str
	doc.flags.ignore_permissions = True
	doc.insert()
	frappe.db.commit()

	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def update_recurring_rule(name, **kwargs):
	"""Updates allowed fields on a Family Recurring Rule belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if not name or not frappe.db.exists("Family Recurring Rule", name):
		frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))

	doc = frappe.get_doc("Family Recurring Rule", name)
	if doc.company != company:
		frappe.throw(_("Recurring Rule does not belong to Company '{0}'.").format(company), frappe.PermissionError)

	for key, val in kwargs.items():
		if key not in RECURRING_EDITABLE_FIELDS:
			continue
		if key == "rule_name":
			val = (val or "").strip()
			if not val:
				frappe.throw(_("Rule Name is required."))
		elif key == "tx_type":
			val = _normalize_tx_type(val)
			if val not in ("Expense", "Income", "Transfer", "Family"):
				frappe.throw(_("Invalid transaction type: {0}").format(val))
		elif key == "frequency":
			if val not in ("Daily", "Weekly", "Monthly", "Yearly"):
				frappe.throw(_("Invalid frequency: {0}").format(val))
		elif key == "amount":
			val = flt(val)
		elif key == "is_active":
			val = cint(val)
		elif key == "repeat_interval":
			val = max(cint(val or 1), 1)
		elif key in ("day_of_month", "max_occurrences"):
			val = cint(val) or None
		elif key == "tags":
			val = ", ".join(_parse_csv_list(val))
		elif key == "description":
			val = (val or "").strip()
		elif key in ("start_date", "end_date", "next_run_date"):
			val = str(getdate(val)) if val else None
		elif key in ("to_account", "family_company", "family_tx_type"):
			val = val or None
		doc.set(key, val)

	_validate_recurring_payload(
		company,
		doc.tx_type,
		doc.amount,
		doc.from_account,
		doc.to_account,
		doc.family_company,
	)

	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()

	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def toggle_recurring_rule(name, is_active=None):
	"""Toggles or sets is_active on a Family Recurring Rule belonging to the user's locked Company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if not name or not frappe.db.exists("Family Recurring Rule", name):
		frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))

	doc = frappe.get_doc("Family Recurring Rule", name)
	if doc.company != company:
		frappe.throw(_("Recurring Rule does not belong to Company '{0}'.").format(company), frappe.PermissionError)

	doc.is_active = (0 if cint(doc.is_active) else 1) if is_active is None else cint(is_active)
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()

	return _serialize_recurring_rule(doc.as_dict())


def _get_company_recurring_rule(name, require_write=False):
	company, can_write = _resolve_portal_company()
	if require_write and not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not name or not frappe.db.exists("Family Recurring Rule", name):
		frappe.throw(_("Recurring Rule '{0}' does not exist.").format(name))
	doc = frappe.get_doc("Family Recurring Rule", name)
	if doc.company != company:
		frappe.throw(_("Recurring Rule does not belong to Company '{0}'.").format(company), frappe.PermissionError)
	return doc


@frappe.whitelist()
def preview_recurring_rule(name, count=5):
	"""Dry-run preview of upcoming schedule dates and target transaction for a Family Recurring Rule."""
	from family_erp.recurring import preview_rule_schedule

	doc = _get_company_recurring_rule(name, require_write=False)
	return preview_rule_schedule(doc, count=count)


@frappe.whitelist(methods=["POST"])
def run_recurring_rule_now(name):
	"""Executes a Family Recurring Rule immediately for today and updates run tracking."""
	from family_erp.recurring import _should_deactivate, advance_run_date, execute_recurring_rule

	doc = _get_company_recurring_rule(name, require_write=True)
	run_dt = today()
	created_doctype, created_name = execute_recurring_rule(doc, posting_date=run_dt)
	doc.last_run_date = run_dt
	doc.last_created_doctype = created_doctype
	doc.last_created_docname = created_name
	doc.repetitions_done = cint(doc.repetitions_done) + 1
	if not doc.next_run_date or getdate(doc.next_run_date) <= getdate(run_dt):
		doc.next_run_date = advance_run_date(
			doc.next_run_date or run_dt,
			doc.frequency,
			interval=doc.repeat_interval,
			day_of_month=doc.day_of_month,
		)
	if _should_deactivate(doc, doc.next_run_date):
		doc.is_active = 0
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
	return {
		"rule": _serialize_recurring_rule(doc.as_dict()),
		"created_doctype": created_doctype,
		"created_name": created_name,
	}


@frappe.whitelist(methods=["POST"])
def skip_recurring_rule(name):
	"""Skips the current next_run_date and advances to the following scheduled date without posting."""
	from family_erp.recurring import _should_deactivate, advance_run_date

	doc = _get_company_recurring_rule(name, require_write=True)
	next_date = advance_run_date(
		doc.next_run_date or doc.start_date or today(),
		doc.frequency,
		interval=doc.repeat_interval,
		day_of_month=doc.day_of_month,
	)
	doc.next_run_date = next_date
	if _should_deactivate(doc, next_date):
		doc.is_active = 0
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
	return _serialize_recurring_rule(doc.as_dict())


@frappe.whitelist(methods=["POST"])
def delete_recurring_rule(name):
	"""Deletes a Family Recurring Rule belonging to the user's locked Company."""
	doc = _get_company_recurring_rule(name, require_write=True)
	frappe.delete_doc("Family Recurring Rule", doc.name, ignore_permissions=True)
	frappe.db.commit()
	return {"status": "deleted", "name": name}


@frappe.whitelist()
def get_fund_flow(monthly_expense=50000, inflation=0, years=2):
	"""
	Projects liquid (Bank + Cash) funds availability over the requested horizon,
	combining current liquid balance, future-dated submitted JEs, active Family Recurring Rules,
	and an optional assumed monthly expenditure (with optional annual inflation).
	"""
	import calendar
	import datetime
	from family_erp.recurring import advance_run_date

	company, can_write = _resolve_portal_company()
	monthly_exp = abs(flt(monthly_expense))
	infl_rate = max(flt(inflation), 0.0)
	horizon_years = min(max(cint(years) or 2, 1), 10)

	today_str = today()
	today_d = getdate(today_str)
	forecast_end_d = datetime.date(today_d.year + horizon_years, today_d.month, min(today_d.day, calendar.monthrange(today_d.year + horizon_years, today_d.month)[1]))
	forecast_end_str = str(forecast_end_d)

	liquid_accounts = set(
		frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Bank", "Cash"]]},
			pluck="name",
		)
	)

	# 1. Opening Liquid Balance as of today()
	opening_bal = 0.0
	if liquid_accounts:
		opening_bal = flt(
			frappe.db.sql(
				"""
				SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
				FROM `tabGL Entry` gle
				WHERE gle.company = %(company)s
					AND gle.is_cancelled = 0
					AND gle.posting_date <= %(today)s
					AND gle.account IN %(accounts)s
				""",
				{"company": company, "today": today_str, "accounts": tuple(liquid_accounts)},
			)[0][0],
			2,
		)

	rows = [
		{
			"date": today_str,
			"description": "Current Liquid Balance (Bank & Cash)",
			"source": "Opening",
			"net_impact": opening_bal,
			"sort_priority": 0,
		}
	]

	# 2. Future-dated submitted Journal Entries affecting liquid accounts
	if liquid_accounts:
		future_jes = frappe.db.sql(
			"""
			SELECT
				je.name,
				je.posting_date,
				COALESCE(NULLIF(je.user_remark, ''), je.remark, je.name) AS description,
				ROUND(COALESCE(SUM(jea.debit - jea.credit), 0), 2) AS net_impact
			FROM `tabJournal Entry` je
			INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			WHERE je.company = %(company)s
				AND je.docstatus = 1
				AND je.posting_date > %(today)s
				AND je.posting_date <= %(end_date)s
				AND jea.account IN %(accounts)s
			GROUP BY je.name, je.posting_date, description
			HAVING ABS(net_impact) >= 0.01
			ORDER BY je.posting_date ASC
			""",
			{"company": company, "today": today_str, "end_date": forecast_end_str, "accounts": tuple(liquid_accounts)},
			as_dict=True,
		)
		for j in future_jes:
			rows.append(
				{
					"date": str(j.posting_date),
					"description": j.description[:120],
					"source": "Scheduled",
					"net_impact": flt(j.net_impact, 2),
					"sort_priority": 1,
				}
			)

	# 3. Active Family Recurring Rules forecast
	rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1},
		fields=[
			"name", "rule_name", "tx_type", "amount", "from_account", "to_account",
			"frequency", "repeat_interval", "day_of_month", "max_occurrences", "repetitions_done",
			"start_date", "end_date", "next_run_date",
		],
	)
	for r in rules:
		from_liq = r.from_account in liquid_accounts
		to_liq = (r.to_account in liquid_accounts) if r.to_account else False
		if from_liq and to_liq:
			continue
		if not from_liq and not to_liq:
			continue
		impact = flt(r.amount, 2) if to_liq else -flt(r.amount, 2)
		if abs(impact) < 0.01:
			continue

		cur = getdate(r.next_run_date or r.start_date or today_d)
		while cur <= today_d:
			cur = advance_run_date(cur, r.frequency, interval=r.repeat_interval, day_of_month=r.day_of_month)

		done = cint(r.repetitions_done)
		max_occ = cint(r.max_occurrences)
		guard = 0
		while cur <= forecast_end_d and guard < 4000:
			guard += 1
			if r.end_date and cur > getdate(r.end_date):
				break
			if max_occ > 0 and done >= max_occ:
				break
			rows.append(
				{
					"date": str(cur),
					"description": f"{r.rule_name} ({r.frequency})",
					"source": "Recurring",
					"net_impact": impact,
					"sort_priority": 2,
				}
			)
			done += 1
			cur = advance_run_date(cur, r.frequency, interval=r.repeat_interval, day_of_month=r.day_of_month)

	# 3b. Planned Transactions (all open Planned items, whether due_date is past or future)
	planned_txs = frappe.get_all(
		"Planned Transaction",
		filters={"company": company, "status": "Planned"},
		fields=[
			"name", "title", "transaction_type", "due_date", "amount",
			"target_account", "preferred_payment_account",
		],
		order_by="due_date asc",
	)
	for pt in planned_txs:
		amt = flt(pt.amount, 2)
		if amt <= 0:
			continue
		tx_tp = (pt.transaction_type or "Expense").strip()
		pay_acc = pt.preferred_payment_account
		tgt_acc = pt.target_account
		impact = None
		if tx_tp == "Income":
			if tgt_acc in liquid_accounts or pay_acc in liquid_accounts:
				impact = amt
		elif tx_tp == "Expense":
			if pay_acc in liquid_accounts or tgt_acc in liquid_accounts:
				impact = -amt
		else:
			pay_liq = pay_acc in liquid_accounts if pay_acc else False
			tgt_liq = tgt_acc in liquid_accounts if tgt_acc else False
			if pay_liq and not tgt_liq:
				impact = -amt
			elif tgt_liq and not pay_liq:
				impact = amt
		if impact is None or abs(impact) < 0.01:
			continue
		due_d = getdate(pt.due_date) if pt.due_date else today_d
		if due_d > forecast_end_d:
			continue
		eff_date_str = today_str if due_d < today_d else str(due_d)
		due_tag = " [Overdue]" if due_d < today_d else ""
		rows.append(
			{
				"date": eff_date_str,
				"description": f"{pt.title or pt.name}{due_tag}"[:120],
				"source": "Planned",
				"net_impact": impact,
				"sort_priority": 1,
			}
		)

	# 4. Assumed Monthly Expenditure (with optional annual inflation)
	if monthly_exp > 0:
		m_year, m_month = today_d.year, today_d.month
		while True:
			last_day = calendar.monthrange(m_year, m_month)[1]
			occ_d = datetime.date(m_year, m_month, last_day)
			if occ_d > forecast_end_d:
				break
			if occ_d > today_d:
				yrs_elapsed = (occ_d - today_d).days / 365.25
				adj_exp = round(monthly_exp * ((1.0 + infl_rate / 100.0) ** yrs_elapsed), 2)
				rows.append(
					{
						"date": str(occ_d),
						"description": "Assumed Monthly Expenditure",
						"source": "Budget",
						"net_impact": -adj_exp,
						"sort_priority": 3,
					}
				)
			m_month += 1
			if m_month > 12:
				m_month = 1
				m_year += 1

	# 5. Sort & compute running balance
	rows.sort(key=lambda x: (x["date"], x["sort_priority"], x["description"]))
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

	filename = (uploaded.filename or "receipt").strip()
	import os
	ext = os.path.splitext(filename)[1].lower()
	if ext and ext not in ALLOWED_ATTACHMENT_EXTS:
		frappe.throw(_("Unsupported file type: {0}").format(ext))

	content = uploaded.stream.read()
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
	frappe.db.commit()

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
	frappe.db.commit()

	return {"ok": True, "deleted": file_name, "voucher_no": file_row.attached_to_name}


def _validate_account_in_company(account: str | None, company: str, label: str = "Account"):
	if not account:
		return
	acc_company = frappe.db.get_value("Account", account, "company")
	if not acc_company:
		frappe.throw(_("{0} '{1}' does not exist.").format(label, account))
	if acc_company != company:
		frappe.throw(_("{0} '{1}' does not belong to company '{2}'.").format(label, account, company), frappe.PermissionError)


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


def _serialize_statement_log(log_doc) -> dict:
	staged = [
		{
			"name": r.name,
			"line_no": r.line_no,
			"tx_date": str(r.tx_date) if r.tx_date else "",
			"value_date": str(r.value_date) if r.value_date else "",
			"tx_type": r.tx_type,
			"amount": float(r.amount or 0),
			"narration": r.narration or "",
			"reference_no": r.reference_no or "",
			"balance_after": float(r.balance_after) if r.balance_after is not None else None,
			"target_account": getattr(r, "target_account", None) or log_doc.target_account or "",
			"suggested_account": r.suggested_account or "",
			"family_company": getattr(r, "family_company", None) or "",
			"family_tx_type": getattr(r, "family_tx_type", None) or "Expense Paid on Behalf",
			"stage_status": r.stage_status or "Pending",
			"imported_reference": r.imported_reference or "",
			"notes": r.notes or "",
		}
		for r in (log_doc.staged_rows or [])
	]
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


@frappe.whitelist()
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
			frappe.rename_doc("Statement Email Rule", original_rule_name, rule_name, force=True)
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

	doc.enabled = 1 if int(enabled or 0) else 0
	doc.priority = int(priority or 100)
	doc.target_account = target_account
	doc.auto_import = 1 if int(auto_import or 0) else 0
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
		doc.account_mappings = (account_mappings or "").strip()
	doc.save(ignore_permissions=True)

	matched_logs = []
	if doc.enabled:
		from family_erp.tasks.email_statements import _match_rule, parse_statement_log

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
				parse_statement_log(log_doc.name)
				matched_logs.append(log_doc.name)

	frappe.db.commit()

	return {
		"ok": True,
		"rule": _serialize_statement_rule(doc),
		"auto_parsed_logs": matched_logs,
	}


@frappe.whitelist()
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
	frappe.db.commit()
	return {"status": "deleted", "rule_name": rule_name}


@frappe.whitelist()
def get_statement_logs(limit=100, offset=0):
	company, can_write = _resolve_portal_company()
	lim = max(1, min(int(limit or 100), 200))
	off = max(0, int(offset or 0))
	total_count = frappe.db.count("Email Statement Log", filters={"company": company})
	log_names = frappe.get_all(
		"Email Statement Log",
		filters={"company": company},
		pluck="name",
		order_by="received_on desc, creation desc",
		limit_start=off,
		limit_page_length=lim,
	)
	logs = [_serialize_statement_log(frappe.get_doc("Email Statement Log", n)) for n in log_names]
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
	frappe.db.commit()
	doc = frappe.get_doc("Email Statement Log", log_name)
	return {"ok": True, "log": _serialize_statement_log(doc)}


@frappe.whitelist()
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
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	pattern = (match_pattern or "").strip()
	if not pattern:
		frappe.throw(_("Match pattern is required."))

	act_type = (action_type or "").strip() or "set_destination_account"
	act_val = "" if act_type == "skip_transaction" else (action_value or "").strip()
	if act_type != "skip_transaction" and not act_val:
		frappe.throw(_("Action account is required."))

	grp = frappe.db.get_value("Family Rule Group", {"is_active": 1}, "name") or frappe.db.get_value(
		"Family Rule Group", {}, "name"
	)
	if not grp:
		grp_doc = frappe.new_doc("Family Rule Group")
		grp_doc.title = "Portal Rules"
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
		name=None,
		rule_group=grp,
		title=(title or "").strip() or pattern[:50] or "Statement Rule",
		sort_order=10,
		match_all=1,
		is_active=1,
		stop_processing=0,
		triggers=triggers,
		actions=[{"action_type": act_type, "action_value": act_val}],
		allow_conflicts=1,
	)

	reparsed = False
	if cint(reparse) and log_name:
		if frappe.db.exists("Email Statement Log", log_name):
			log_company = frappe.db.get_value("Email Statement Log", log_name, "company")
			if log_company == company:
				from family_erp.tasks.email_statements import parse_statement_log

				parse_statement_log(log_name)
				frappe.db.commit()
				reparsed = True

	return {"ok": True, "rule_name": res.get("name"), "reparsed": bool(reparsed)}


@frappe.whitelist()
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
	frappe.db.commit()
	doc = frappe.get_doc("Email Statement Log", log_name)
	return {
		"ok": True,
		"imported": result.get("imported", 0),
		"skipped": result.get("skipped", 0),
		"errors": result.get("errors", 0),
		"error_messages": result.get("error_messages", []),
		"log": _serialize_statement_log(doc),
	}


@frappe.whitelist()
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
	frappe.db.commit()
	return {"ok": True, "log": _serialize_statement_log(log_doc)}


def _sync_statement_log_counters(log_doc):
	"""Recalculates rows_imported, rows_skipped, and log status from staged_rows."""
	rows = list(log_doc.staged_rows or [])
	total_imported = sum(1 for r in rows if r.stage_status == "Imported")
	total_skipped = sum(1 for r in rows if r.stage_status in ("Duplicate", "Skipped"))
	has_pending = any((r.stage_status or "Pending") == "Pending" for r in rows)
	has_error = any(r.stage_status == "Error" for r in rows)

	log_doc.rows_imported = total_imported
	log_doc.rows_skipped = total_skipped
	if total_imported and (has_pending or has_error):
		log_doc.status = "Partial"
	elif total_imported:
		log_doc.status = "Imported"
	elif has_error:
		log_doc.status = "Failed"
	elif rows:
		log_doc.status = "Parsed"
	else:
		log_doc.status = "Fetched"


@frappe.whitelist()
def get_pending_staged_rows(limit=300, status_filter="all", target_account=None, search=None):
	"""Return Pending/Error staged rows across all Email Statement Logs for the locked company."""
	company, can_write = _resolve_portal_company()
	lim = max(1, min(int(limit or 300), 500))

	summary_row = frappe.db.sql(
		"""SELECT
				COUNT(*) AS total,
				SUM(CASE WHEN r.stage_status = 'Error' THEN 1 ELSE 0 END) AS error_count,
				SUM(CASE WHEN r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') != '' THEN 1 ELSE 0 END) AS ready_count,
				SUM(CASE WHEN r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') = '' THEN 1 ELSE 0 END) AS unmatched_count,
				COUNT(DISTINCT r.parent) AS log_count
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status IN ('Pending', 'Error')""",
		(company,),
		as_dict=True,
	)[0]

	target_accounts = frappe.db.sql(
		"""SELECT r.target_account AS account, COUNT(*) AS count
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status IN ('Pending', 'Error')
			  AND COALESCE(r.target_account, '') != ''
			GROUP BY r.target_account
			ORDER BY count DESC, r.target_account ASC""",
		(company,),
		as_dict=True,
	)

	where_parts = ["l.company = %s", "r.stage_status IN ('Pending', 'Error')"]
	params = [company]

	sf = (status_filter or "all").strip().lower()
	if sf == "ready":
		where_parts.append("r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') != ''")
	elif sf == "unmatched":
		where_parts.append("r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') = ''")
	elif sf == "error":
		where_parts.append("r.stage_status = 'Error'")

	if target_account and str(target_account).strip():
		where_parts.append("r.target_account = %s")
		params.append(str(target_account).strip())

	if search and str(search).strip():
		like = f"%{str(search).strip()}%"
		where_parts.append(
			"(r.narration LIKE %s OR COALESCE(r.reference_no, '') LIKE %s OR COALESCE(l.subject, '') LIKE %s OR COALESCE(r.suggested_account, '') LIKE %s)"
		)
		params.extend([like, like, like, like])

	params.append(lim)
	rows = frappe.db.sql(
		f"""SELECT
				r.name,
				r.parent AS log_name,
				l.subject AS log_subject,
				l.received_on AS log_received_on,
				r.line_no,
				r.tx_date,
				r.tx_type,
				r.orig_tx_type,
				r.amount,
				r.narration,
				r.reference_no,
				r.target_account,
				r.suggested_account,
				r.stage_status,
				r.notes,
				r.family_company,
				r.family_tx_type,
				r.splits_json
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE {' AND '.join(where_parts)}
			ORDER BY r.tx_date DESC, r.parent DESC, r.line_no ASC
			LIMIT %s""",
		tuple(params),
		as_dict=True,
	)

	for r in rows:
		r["tx_date"] = str(r["tx_date"]) if r.get("tx_date") else ""
		r["log_received_on"] = str(r["log_received_on"]) if r.get("log_received_on") else ""
		r["amount"] = flt(r.get("amount") or 0)

	return {
		"ok": True,
		"company": company,
		"can_write": can_write,
		"summary": {
			"total": cint(summary_row.get("total") or 0),
			"ready": cint(summary_row.get("ready_count") or 0),
			"unmatched": cint(summary_row.get("unmatched_count") or 0),
			"error": cint(summary_row.get("error_count") or 0),
			"log_count": cint(summary_row.get("log_count") or 0),
		},
		"target_accounts": target_accounts,
		"rows": rows,
	}


@frappe.whitelist(methods=["POST"])
def bulk_import_pending_rows(row_names):
	"""Import selected Pending/Error staged rows across multiple Email Statement Logs."""
	from family_erp.tasks.email_statements import _create_ledger_entry_for_row, _strip_html

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(row_names, str):
		row_names = json.loads(row_names)
	if not isinstance(row_names, list) or not row_names:
		frappe.throw(_("Select at least one staged row to import."))

	clean_names = list(dict.fromkeys(str(n).strip() for n in row_names if str(n).strip()))
	if not clean_names:
		frappe.throw(_("Select at least one staged row to import."))

	row_meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", clean_names], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
		limit_page_length=len(clean_names),
	)
	if not row_meta:
		return {"ok": True, "imported": 0, "skipped": 0, "unmatched": 0, "errors": 0, "error_messages": []}

	by_log = {}
	for rm in row_meta:
		by_log.setdefault(rm.parent, set()).add(rm.name)

	imported = 0
	skipped = 0
	unmatched = 0
	errors = 0
	error_messages = []

	for log_name, target_row_names in by_log.items():
		log_doc = frappe.get_doc("Email Statement Log", log_name)
		if log_doc.company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		touched = False
		for idx, row in enumerate(log_doc.staged_rows, start=1):
			if row.name not in target_row_names or row.stage_status not in ("Pending", "Error"):
				continue
			touched = True
			sp_name = f"bulk_imp_{frappe.scrub(log_name)[:18]}_{idx}"
			try:
				frappe.db.savepoint(sp_name)
				ref_doctype, ref_name = _create_ledger_entry_for_row(log_doc, row)
				if ref_doctype == "Skipped":
					row.stage_status = "Skipped"
					row.notes = ref_name or "Skipped by rule"
					row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
					skipped += 1
					continue
				if ref_doctype == "Unmatched":
					row.notes = ref_name or "No counter account resolved"
					row.db_set({"notes": row.notes}, update_modified=False)
					unmatched += 1
					continue
				row.stage_status = "Imported"
				row.imported_reference = f"{ref_doctype}: {ref_name}"
				row.notes = ""
				row.db_set(
					{
						"stage_status": row.stage_status,
						"imported_reference": row.imported_reference,
						"notes": row.notes,
					},
					update_modified=False,
				)
				imported += 1
			except Exception as exc:
				frappe.db.rollback(save_point=sp_name)
				row.stage_status = "Error"
				row.notes = str(exc)[:500]
				row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
				errors += 1
				clean_err = " ".join(_strip_html(str(exc)).split())[:200]
				if clean_err and clean_err not in error_messages and len(error_messages) < 5:
					error_messages.append(clean_err)
				frappe.log_error(
					title=f"Bulk statement row import failed: {log_name} row {idx}",
					message=f"{exc}\n{frappe.get_traceback()}",
				)

		if touched:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

	frappe.db.commit()
	return {
		"ok": True,
		"imported": imported,
		"skipped": skipped,
		"unmatched": unmatched,
		"errors": errors,
		"error_messages": error_messages,
	}


@frappe.whitelist(methods=["POST"])
def bulk_skip_pending_rows(row_names, skip=1):
	"""Skip or unskip selected staged rows across multiple Email Statement Logs."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(row_names, str):
		row_names = json.loads(row_names)
	if not isinstance(row_names, list) or not row_names:
		frappe.throw(_("Select at least one staged row."))

	clean_names = list(dict.fromkeys(str(n).strip() for n in row_names if str(n).strip()))
	mark_skip = bool(cint(skip))
	row_meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", clean_names], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
		limit_page_length=len(clean_names),
	)
	by_log = {}
	for rm in row_meta:
		by_log.setdefault(rm.parent, set()).add(rm.name)

	updated = 0
	for log_name, target_row_names in by_log.items():
		log_doc = frappe.get_doc("Email Statement Log", log_name)
		if log_doc.company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		changed = False
		for row in log_doc.staged_rows:
			if row.name not in target_row_names:
				continue
			if row.stage_status in ("Imported", "Duplicate"):
				continue
			if mark_skip and row.stage_status != "Skipped":
				row.stage_status = "Skipped"
				row.notes = "Skipped from Pending Inbox"
				changed = True
				updated += 1
			elif not mark_skip and row.stage_status == "Skipped":
				row.stage_status = "Pending"
				if (row.notes or "").strip() == "Skipped from Pending Inbox":
					row.notes = ""
				changed = True
				updated += 1

		if changed:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

	frappe.db.commit()
	return {"ok": True, "updated": updated}


@frappe.whitelist(methods=["POST"])
def preview_automation_rule(rule_data, limit=150):
	"""Dry-run an unsaved or edited automation rule against recent pending staged rows and Journal Entries."""
	from family_erp.utils.rules_engine import evaluate_rules

	company, _can_write = _resolve_portal_company()
	data = _parse_json_dict(rule_data)
	triggers = [t for t in (data.get("triggers") or []) if (t.get("trigger_value") or "").strip()]
	if not triggers:
		frappe.throw(_("Add at least one trigger with a value to preview matches."))

	synthetic_rule = {
		"name": data.get("rule_name") or "__PREVIEW__",
		"title": (data.get("title") or "Draft Rule").strip(),
		"rule_group": data.get("rule_group") or "",
		"match_all": 1 if cint(data.get("match_all", 1)) else 0,
		"stop_processing": 0,
		"triggers": [
			{
				"trigger_type": (t.get("trigger_type") or "description_contains").strip(),
				"trigger_value": str(t.get("trigger_value") or "").strip(),
				"invert": 1 if cint(t.get("invert")) else 0,
			}
			for t in triggers
		],
		"actions": [
			{
				"action_type": (a.get("action_type") or "").strip(),
				"action_value": "" if a.get("action_value") is None else str(a.get("action_value") or "").strip(),
			}
			for a in (data.get("actions") or [])
			if (a.get("action_type") or "").strip()
		],
	}

	lim = max(10, min(cint(limit or 150), 300))
	matches = []
	matched_staged = 0
	matched_jes = 0

	# 1. Scan recent Pending/Error staged statement rows
	staged_rows = frappe.db.sql(
		"""SELECT r.tx_date, r.tx_type, r.orig_tx_type, r.amount, r.narration,
		          r.target_account, r.suggested_account, r.stage_status
		   FROM `tabStatement Staged Row` r
		   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
		   WHERE l.company = %s AND r.stage_status IN ('Pending', 'Error')
		   ORDER BY r.tx_date DESC, r.creation DESC
		   LIMIT %s""",
		(company, lim),
		as_dict=True,
	)
	for r in staged_rows:
		eff_type = (r.get("orig_tx_type") or r.get("tx_type") or "Expense").strip()
		src_acc = r.get("target_account") if eff_type != "Income" else (r.get("suggested_account") or "")
		dst_acc = (r.get("suggested_account") or "") if eff_type != "Income" else r.get("target_account")
		payload = {
			"company": company,
			"transaction_type": r.get("tx_type") or "Expense",
			"description": r.get("narration") or "",
			"amount": flt(r.get("amount") or 0),
			"source_account": src_acc or "",
			"destination_account": dst_acc or "",
			"notes": "",
			"tags": [],
		}
		res = evaluate_rules(payload, company=company, rules=[synthetic_rule])
		if res.get("matched_rules"):
			matched_staged += 1
			if len(matches) < 30:
				after = res.get("payload") or {}
				matches.append(
					{
						"source": "Staged Row",
						"date": str(r.get("tx_date") or ""),
						"amount": flt(r.get("amount") or 0),
						"tx_type": r.get("tx_type") or "",
						"after_type": after.get("transaction_type") or "",
						"description": (r.get("narration") or "")[:90],
						"after_account": (
							after.get("destination_account")
							if (after.get("transaction_type") or "") != "Income"
							else after.get("source_account")
						)
						or "",
						"tags": after.get("tags") or [],
						"skipped": bool(res.get("skipped")),
					}
				)

	# 2. Scan recent submitted Journal Entries
	je_rows = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1},
		fields=["name", "posting_date", "user_remark", "total_debit"],
		order_by="posting_date desc, creation desc",
		limit_page_length=lim,
	)
	if je_rows:
		je_names = [j.name for j in je_rows]
		je_accts_map = {}
		for row in frappe.get_all(
			"Journal Entry Account",
			filters={"parent": ["in", je_names]},
			fields=["parent", "account", "debit_in_account_currency", "credit_in_account_currency"],
			limit_page_length=0,
		):
			je_accts_map.setdefault(row.parent, []).append(row)

		for j in je_rows:
			lines = je_accts_map.get(j.name) or []
			src_acc = ""
			dst_acc = ""
			for ln in lines:
				if flt(ln.credit_in_account_currency) > 0 and not src_acc:
					src_acc = ln.account
				if flt(ln.debit_in_account_currency) > 0 and not dst_acc:
					dst_acc = ln.account
			payload = {
				"company": company,
				"transaction_type": "",
				"description": (j.user_remark or j.name).strip(),
				"amount": flt(j.total_debit or 0),
				"source_account": src_acc,
				"destination_account": dst_acc,
				"notes": (j.user_remark or "").strip(),
				"tags": [],
			}
			res = evaluate_rules(payload, company=company, rules=[synthetic_rule])
			if res.get("matched_rules"):
				matched_jes += 1
				if len(matches) < 30:
					after = res.get("payload") or {}
					matches.append(
						{
							"source": j.name,
							"date": str(j.posting_date or ""),
							"amount": flt(j.total_debit or 0),
							"tx_type": "",
							"after_type": after.get("transaction_type") or "",
							"description": (j.user_remark or j.name)[:90],
							"after_account": after.get("destination_account") or "",
							"tags": after.get("tags") or [],
							"skipped": bool(res.get("skipped")),
						}
					)

	return {
		"ok": True,
		"scanned_staged": len(staged_rows),
		"scanned_jes": len(je_rows),
		"matched_staged": matched_staged,
		"matched_jes": matched_jes,
		"matches": matches,
	}


def _ensure_tenant_customer(tenant_name):
	"""Return an existing Customer name or create an Individual Customer for the tenant."""
	clean = str(tenant_name or "").strip()
	if not clean:
		frappe.throw(_("Tenant name is required."))
	if frappe.db.exists("Customer", clean):
		return clean
	by_name = frappe.db.get_value("Customer", {"customer_name": clean}, "name")
	if by_name:
		return by_name

	customer_group = (
		frappe.db.get_value("Customer Group", {"name": "Individual", "is_group": 0}, "name")
		or frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
	)
	territory = (
		frappe.db.get_value("Territory", {"name": "India", "is_group": 0}, "name")
		or frappe.db.get_value("Territory", {"is_group": 0}, "name")
	)
	cust = frappe.new_doc("Customer")
	cust.customer_name = clean
	cust.customer_type = "Individual"
	if customer_group:
		cust.customer_group = customer_group
	if territory:
		cust.territory = territory
	cust.flags.ignore_permissions = True
	cust.insert()
	return cust.name


@frappe.whitelist()
def get_leases_and_bills(company=None, property_name=None, month=None):
	"""Return Lease Agreements and Tenant Monthly Bills scoped by role and User Permissions."""
	from family_erp.setup.permissions import has_cross_company_property_access

	portal_company, _can_write = _resolve_portal_company()
	can_manage = has_cross_company_property_access()

	prop_filters = {}
	lease_filters = {}
	bill_filters = {}
	if not can_manage and portal_company:
		prop_filters["owner_company"] = portal_company
		lease_filters["owner_company"] = portal_company
		bill_filters["owner_company"] = portal_company
	elif company and str(company).strip():
		c_val = str(company).strip()
		prop_filters["owner_company"] = c_val
		lease_filters["owner_company"] = c_val
		bill_filters["owner_company"] = c_val

	if property_name and str(property_name).strip():
		p_val = str(property_name).strip()
		lease_filters["property"] = p_val
		bill_filters["property"] = p_val

	properties = frappe.get_list(
		"Property",
		filters=prop_filters,
		fields=["name", "property_name", "owner_company", "property_type"],
		order_by="owner_company asc, property_name asc",
		limit_page_length=0,
	)

	leases = frappe.get_list(
		"Lease Agreement",
		filters=lease_filters,
		fields=[
			"name",
			"property",
			"owner_company",
			"tenant",
			"status",
			"start_date",
			"end_date",
			"monthly_rent",
			"security_deposit",
			"eb_rate_per_unit",
			"water_charge_type",
			"fixed_water_charge",
		],
		order_by="status asc, creation desc",
		limit_page_length=200,
	)

	bills = frappe.get_list(
		"Tenant Monthly Bill",
		filters=bill_filters,
		fields=[
			"name",
			"docstatus",
			"lease_agreement",
			"property",
			"owner_company",
			"tenant",
			"posting_date",
			"billing_month",
			"rent_amount",
			"eb_prev_reading",
			"eb_curr_reading",
			"eb_units",
			"eb_rate",
			"eb_amount",
			"water_amount",
			"other_charges",
			"other_charges_note",
			"total_amount",
			"sales_invoice",
		],
		order_by="billing_month desc, posting_date desc, creation desc",
		limit_page_length=150,
	)

	# Map latest EB current reading per lease to auto-fill next bill's prev reading
	last_eb_by_lease = {}
	for b in bills:
		if b.docstatus == 2:
			continue
		if b.lease_agreement not in last_eb_by_lease and b.eb_curr_reading is not None:
			last_eb_by_lease[b.lease_agreement] = flt(b.eb_curr_reading)

	for l in leases:
		l["start_date"] = str(l["start_date"]) if l.get("start_date") else ""
		l["end_date"] = str(l["end_date"]) if l.get("end_date") else ""
		l["monthly_rent"] = flt(l.get("monthly_rent") or 0)
		l["security_deposit"] = flt(l.get("security_deposit") or 0)
		l["eb_rate_per_unit"] = flt(l.get("eb_rate_per_unit") or 0)
		l["fixed_water_charge"] = flt(l.get("fixed_water_charge") or 0)
		l["last_eb_reading"] = last_eb_by_lease.get(l["name"], 0.0)

	for b in bills:
		b["posting_date"] = str(b["posting_date"]) if b.get("posting_date") else ""
		for fld in ("rent_amount", "eb_prev_reading", "eb_curr_reading", "eb_units", "eb_rate", "eb_amount", "water_amount", "other_charges", "total_amount"):
			b[fld] = flt(b.get(fld) or 0)

	target_month = (month or str(today())[:7]).strip()
	active_leases = [l for l in leases if l.get("status") == "Active"]
	month_bills = [b for b in bills if b.get("billing_month") == target_month and b.get("docstatus") != 2]
	tenants = frappe.get_all("Customer", filters={"disabled": 0}, pluck="name", order_by="name asc", limit_page_length=200)
	companies = sorted({p["owner_company"] for p in properties if p.get("owner_company")})

	return {
		"ok": True,
		"can_manage": can_manage,
		"portal_company": portal_company,
		"current_month": target_month,
		"companies": companies,
		"properties": properties,
		"tenants": tenants,
		"leases": leases,
		"bills": bills,
		"summary": {
			"active_leases": len(active_leases),
			"expected_monthly_rent": round(sum(flt(l["monthly_rent"]) for l in active_leases), 2),
			"billed_this_month": round(sum(flt(b["total_amount"]) for b in month_bills), 2),
			"bills_this_month": len(month_bills),
		},
	}


@frappe.whitelist(methods=["POST"])
def save_lease_agreement(lease_data):
	"""Create or update a Lease Agreement (auto-creating Customer if new tenant name is entered)."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can manage lease agreements."), frappe.PermissionError)

	data = _parse_json_dict(lease_data)
	lease_name = (data.get("name") or "").strip()
	prop_name = (data.get("property") or "").strip()
	if not prop_name or not frappe.db.exists("Property", prop_name):
		frappe.throw(_("Please select a valid Property."))

	tenant = _ensure_tenant_customer(data.get("tenant"))
	start_date = (data.get("start_date") or "").strip()
	if not start_date:
		frappe.throw(_("Start Date is required."))

	status = (data.get("status") or "Active").strip()
	if status not in ("Active", "Expired", "Terminated"):
		status = "Active"
	water_type = (data.get("water_charge_type") or "Fixed").strip()
	if water_type not in ("Fixed", "Metered"):
		water_type = "Fixed"

	if lease_name:
		if not frappe.db.exists("Lease Agreement", lease_name):
			frappe.throw(_("Lease Agreement '{0}' not found.").format(lease_name), frappe.DoesNotExistError)
		doc = frappe.get_doc("Lease Agreement", lease_name)
	else:
		doc = frappe.new_doc("Lease Agreement")

	doc.property = prop_name
	doc.owner_company = frappe.db.get_value("Property", prop_name, "owner_company")
	doc.tenant = tenant
	doc.status = status
	doc.start_date = start_date
	doc.end_date = (data.get("end_date") or "").strip() or None
	doc.monthly_rent = flt(data.get("monthly_rent") or 0)
	doc.security_deposit = flt(data.get("security_deposit") or 0)
	doc.eb_rate_per_unit = flt(data.get("eb_rate_per_unit") or 0)
	doc.water_charge_type = water_type
	doc.fixed_water_charge = flt(data.get("fixed_water_charge") or 0)

	if lease_name:
		doc.save()
	else:
		doc.insert()
	frappe.db.commit()
	return {"ok": True, "name": doc.name, "tenant": doc.tenant, "owner_company": doc.owner_company}


@frappe.whitelist(methods=["POST"])
def create_tenant_monthly_bill(bill_data, submit=1):
	"""Create (and optionally submit) a Tenant Monthly Bill for a Lease Agreement."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can generate rent bills."), frappe.PermissionError)

	data = _parse_json_dict(bill_data)
	lease_name = (data.get("lease_agreement") or "").strip()
	billing_month = (data.get("billing_month") or "").strip()
	if not lease_name or not frappe.db.exists("Lease Agreement", lease_name):
		frappe.throw(_("Please select a valid Lease Agreement."))
	if not billing_month:
		frappe.throw(_("Billing Month (YYYY-MM) is required."))

	existing = frappe.db.get_value(
		"Tenant Monthly Bill",
		{"lease_agreement": lease_name, "billing_month": billing_month, "docstatus": ["!=", 2]},
		"name",
	)
	if existing:
		frappe.throw(_("A bill ({0}) already exists for {1} in {2}.").format(existing, lease_name, billing_month))

	lease = frappe.get_doc("Lease Agreement", lease_name)
	doc = frappe.new_doc("Tenant Monthly Bill")
	doc.lease_agreement = lease.name
	doc.property = lease.property
	doc.owner_company = lease.owner_company
	doc.tenant = lease.tenant
	doc.posting_date = (data.get("posting_date") or str(today())).strip()
	doc.billing_month = billing_month
	doc.rent_amount = flt(data.get("rent_amount") if data.get("rent_amount") is not None else lease.monthly_rent)
	doc.eb_prev_reading = flt(data.get("eb_prev_reading") or 0)
	doc.eb_curr_reading = flt(data.get("eb_curr_reading") or 0)
	doc.eb_rate = flt(data.get("eb_rate") if data.get("eb_rate") is not None else lease.eb_rate_per_unit)
	doc.eb_amount = flt(data.get("eb_amount") or 0)
	doc.water_amount = flt(data.get("water_amount") if data.get("water_amount") is not None else lease.fixed_water_charge)
	doc.other_charges = flt(data.get("other_charges") or 0)
	doc.other_charges_note = (data.get("other_charges_note") or "").strip()

	doc.insert()
	if cint(submit):
		doc.submit()
	frappe.db.commit()
	return {
		"ok": True,
		"name": doc.name,
		"docstatus": doc.docstatus,
		"total_amount": flt(doc.total_amount),
		"sales_invoice": doc.sales_invoice or "",
	}


@frappe.whitelist(methods=["POST"])
def submit_or_cancel_tenant_bill(bill_name, action="submit"):
	"""Submit a draft Tenant Monthly Bill or cancel a submitted one (cascading to Sales Invoice)."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can update rent bills."), frappe.PermissionError)

	clean_name = (bill_name or "").strip()
	if not clean_name or not frappe.db.exists("Tenant Monthly Bill", clean_name):
		frappe.throw(_("Tenant Monthly Bill '{0}' not found.").format(clean_name), frappe.DoesNotExistError)

	doc = frappe.get_doc("Tenant Monthly Bill", clean_name)
	act = (action or "submit").strip().lower()
	if act == "submit":
		if doc.docstatus != 0:
			frappe.throw(_("Only draft bills can be submitted."))
		doc.submit()
	elif act == "cancel":
		if doc.docstatus != 1:
			frappe.throw(_("Only submitted bills can be cancelled."))
		doc.cancel()
	else:
		frappe.throw(_("Unsupported action '{0}'.").format(action))

	frappe.db.commit()
	return {"ok": True, "name": doc.name, "docstatus": doc.docstatus, "sales_invoice": doc.sales_invoice or ""}


@frappe.whitelist()
def find_transfer_pair_candidates(days_window=3):
	"""Detect opposite-direction Pending staged rows across different accounts matching amount within +/- days_window."""
	from frappe.utils import getdate

	company, can_write = _resolve_portal_company()
	window = max(0, min(cint(days_window if days_window is not None else 3), 14))

	rows = frappe.db.sql(
		"""SELECT
				r.name, r.parent AS log_name, l.subject AS log_subject,
				r.tx_date, r.tx_type, r.orig_tx_type, r.amount,
				r.narration, r.reference_no, r.target_account, r.suggested_account
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status = 'Pending'
			  AND COALESCE(r.target_account, '') != ''
			  AND r.amount > 0
			ORDER BY r.tx_date ASC, r.creation ASC""",
		(company,),
		as_dict=True,
	)

	outflows = []
	inflows = []
	for r in rows:
		r["tx_date_str"] = str(r["tx_date"]) if r.get("tx_date") else ""
		r["tx_date_obj"] = getdate(r["tx_date"]) if r.get("tx_date") else None
		r["amount"] = round(flt(r.get("amount") or 0), 2)
		direction = (r.get("orig_tx_type") or r.get("tx_type") or "").strip()
		if direction == "Expense":
			outflows.append(r)
		elif direction == "Income":
			inflows.append(r)

	used_in = set()
	pairs = []
	for o in outflows:
		if not o["tx_date_obj"]:
			continue
		best = None
		best_score = None
		o_ref = (o.get("reference_no") or "").strip().lower()
		for i in inflows:
			if i["name"] in used_in or not i["tx_date_obj"]:
				continue
			if i["target_account"] == o["target_account"]:
				continue
			if abs(i["amount"] - o["amount"]) >= 0.01:
				continue
			diff_days = abs((o["tx_date_obj"] - i["tx_date_obj"]).days)
			if diff_days > window:
				continue
			i_ref = (i.get("reference_no") or "").strip().lower()
			ref_match = bool(o_ref and i_ref and o_ref == i_ref)
			# Lower score is better: prioritize exact ref match, then closest date
			score = (0 if ref_match else 1, diff_days)
			if best_score is None or score < best_score:
				best = (i, diff_days, ref_match)
				best_score = score
		if best:
			in_row, diff_days, ref_match = best
			used_in.add(in_row["name"])
			pairs.append(
				{
					"amount": o["amount"],
					"date_diff": diff_days,
					"ref_match": ref_match,
					"confidence": "High" if (ref_match or diff_days == 0) else "Medium",
					"out_row": {
						"name": o["name"],
						"log_name": o["log_name"],
						"tx_date": o["tx_date_str"],
						"target_account": o["target_account"],
						"narration": (o.get("narration") or "")[:90],
						"reference_no": o.get("reference_no") or "",
					},
					"in_row": {
						"name": in_row["name"],
						"log_name": in_row["log_name"],
						"tx_date": in_row["tx_date_str"],
						"target_account": in_row["target_account"],
						"narration": (in_row.get("narration") or "")[:90],
						"reference_no": in_row.get("reference_no") or "",
					},
				}
			)

	return {"ok": True, "can_write": can_write, "days_window": window, "pairs": pairs}


@frappe.whitelist(methods=["POST"])
def link_and_import_transfer_pair(out_row_name, in_row_name):
	"""Create a single Transfer Journal Entry matching two opposite Pending staged rows and mark both resolved."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	out_name = (out_row_name or "").strip()
	in_name = (in_row_name or "").strip()
	if not out_name or not in_name or out_name == in_name:
		frappe.throw(_("Select two distinct staged rows to link."))

	meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", [out_name, in_name]], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
	)
	meta_map = {m.name: m.parent for m in meta}
	if out_name not in meta_map or in_name not in meta_map:
		frappe.throw(_("One or both staged rows were not found."), frappe.DoesNotExistError)

	out_log_name = meta_map[out_name]
	in_log_name = meta_map[in_name]
	out_log = frappe.get_doc("Email Statement Log", out_log_name)
	in_log = out_log if in_log_name == out_log_name else frappe.get_doc("Email Statement Log", in_log_name)
	if out_log.company != company or in_log.company != company:
		frappe.throw(_("Statement rows belong to another company."), frappe.PermissionError)

	out_row = next((r for r in out_log.staged_rows if r.name == out_name), None)
	in_row = next((r for r in in_log.staged_rows if r.name == in_name), None)
	if not out_row or not in_row:
		frappe.throw(_("Staged row missing on parent log."), frappe.DoesNotExistError)
	if out_row.stage_status != "Pending" or in_row.stage_status != "Pending":
		frappe.throw(_("Both staged rows must be Pending to link as a transfer."))

	src_acc = (out_row.target_account or out_log.target_account or "").strip()
	dst_acc = (in_row.target_account or in_log.target_account or "").strip()
	if not src_acc or not dst_acc or src_acc == dst_acc:
		frappe.throw(_("Transfer pair must involve two different accounts."))

	amt = round(flt(out_row.amount or 0), 2)
	if amt <= 0 or abs(amt - round(flt(in_row.amount or 0), 2)) >= 0.01:
		frappe.throw(_("Transfer pair amounts do not match."))

	post_date = str(out_row.tx_date or in_row.tx_date)
	ref_no = ((out_row.reference_no or "").strip() or (in_row.reference_no or "").strip())[:140]
	remark = f"Transfer Pair: {src_acc} -> {dst_acc}"
	narr = (out_row.narration or in_row.narration or "").strip()
	if narr:
		remark = f"{remark} | {narr[:120]}"

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = company
	je.posting_date = post_date
	je.user_remark = remark
	if ref_no:
		je.cheque_no = ref_no
		je.cheque_date = post_date
	je.append("accounts", {"account": dst_acc, "debit_in_account_currency": amt, "credit_in_account_currency": 0})
	je.append("accounts", {"account": src_acc, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()

	out_row.stage_status = "Imported"
	out_row.tx_type = "Transfer"
	out_row.suggested_account = dst_acc
	out_row.imported_reference = f"Journal Entry: {je.name}"
	out_row.notes = f"Transfer pair matched with {in_log_name}"

	in_row.stage_status = "Skipped"
	in_row.tx_type = "Transfer"
	in_row.suggested_account = src_acc
	in_row.imported_reference = f"Journal Entry: {je.name}"
	in_row.notes = f"Matched transfer pair ({je.name})"

	_sync_statement_log_counters(out_log)
	out_log.flags.ignore_permissions = True
	out_log.save()
	if in_log is not out_log:
		_sync_statement_log_counters(in_log)
		in_log.flags.ignore_permissions = True
		in_log.save()

	frappe.db.commit()
	return {"ok": True, "journal_entry": je.name, "amount": amt, "from_account": src_acc, "to_account": dst_acc}


@frappe.whitelist()
def get_savings_goals():
	"""Return active Family Savings Goals (Piggy Banks) with live linked account balances and available funds."""
	company, can_write = _resolve_portal_company()

	goals = frappe.get_list(
		"Family Savings Goal",
		filters={"company": company, "is_active": 1},
		fields=[
			"name",
			"goal_name",
			"linked_account",
			"target_amount",
			"current_amount",
			"target_date",
			"notes",
		],
		order_by="target_date asc, goal_name asc",
		limit_page_length=100,
	)

	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "account_type": ["in", ["Bank", "Cash"]]},
		fields=["name", "account_name", "account_type"],
		order_by="account_name asc",
		limit_page_length=200,
	)

	acct_names = list({g.linked_account for g in goals if g.linked_account} | {a.name for a in accounts})
	balances = {}
	if acct_names:
		for row in frappe.db.sql(
			"""SELECT account, COALESCE(SUM(debit - credit), 0) AS bal
			   FROM `tabGL Entry`
			   WHERE company = %s AND is_cancelled = 0 AND account IN %s
			   GROUP BY account""",
			(company, tuple(acct_names)),
			as_dict=True,
		):
			balances[row.account] = round(flt(row.bal or 0), 2)

	allocated_by_acct = {}
	for g in goals:
		allocated_by_acct[g.linked_account] = round(
			allocated_by_acct.get(g.linked_account, 0.0) + flt(g.current_amount or 0), 2
		)

	out_goals = []
	total_saved = 0.0
	total_target = 0.0
	for g in goals:
		cur = round(flt(g.current_amount or 0), 2)
		tgt = round(flt(g.target_amount or 0), 2)
		acct_bal = balances.get(g.linked_account, 0.0)
		acct_alloc = allocated_by_acct.get(g.linked_account, 0.0)
		total_saved += cur
		total_target += tgt
		out_goals.append(
			{
				"name": g.name,
				"goal_name": g.goal_name,
				"linked_account": g.linked_account,
				"target_amount": tgt,
				"current_amount": cur,
				"remaining_amount": round(max(0.0, tgt - cur), 2),
				"pct": round(min(100.0, (cur / tgt * 100.0) if tgt > 0 else 0.0), 1),
				"target_date": str(g.target_date) if g.target_date else "",
				"notes": g.notes or "",
				"account_balance": acct_bal,
				"account_available": round(acct_bal - acct_alloc, 2),
			}
		)

	for a in accounts:
		bal = balances.get(a.name, 0.0)
		a["balance"] = bal
		a["available"] = round(bal - allocated_by_acct.get(a.name, 0.0), 2)

	return {
		"ok": True,
		"company": company,
		"can_write": can_write,
		"goals": out_goals,
		"accounts": accounts,
		"summary": {
			"count": len(out_goals),
			"total_saved": round(total_saved, 2),
			"total_target": round(total_target, 2),
		},
	}


@frappe.whitelist(methods=["POST"])
def save_savings_goal(goal_data):
	"""Create or update a Family Savings Goal strictly scoped to the user's locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	data = _parse_json_dict(goal_data)
	goal_name_id = (data.get("name") or "").strip()
	title = (data.get("goal_name") or "").strip()
	linked_account = (data.get("linked_account") or "").strip()
	target_amount = flt(data.get("target_amount") or 0)
	current_amount = flt(data.get("current_amount") or 0)

	if not title:
		frappe.throw(_("Goal name is required."))
	if not linked_account:
		frappe.throw(_("Linked bank/cash account is required."))
	_validate_account_belongs_to(linked_account, company, "Linked Account")

	if goal_name_id:
		if not frappe.db.exists("Family Savings Goal", goal_name_id):
			frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
		doc = frappe.get_doc("Family Savings Goal", goal_name_id)
		if doc.company != company:
			frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Family Savings Goal")
		doc.company = company

	doc.goal_name = title
	doc.linked_account = linked_account
	doc.target_amount = target_amount
	doc.current_amount = max(0.0, current_amount)
	doc.target_date = (data.get("target_date") or "").strip() or None
	doc.notes = (data.get("notes") or "").strip()
	doc.is_active = 1
	doc.save()
	frappe.db.commit()
	return {"ok": True, "name": doc.name}


@frappe.whitelist(methods=["POST"])
def adjust_savings_goal(name, delta):
	"""Add (positive delta) or withdraw (negative delta) virtual funds on a Family Savings Goal."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	clean_name = (name or "").strip()
	if not clean_name or not frappe.db.exists("Family Savings Goal", clean_name):
		frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
	doc = frappe.get_doc("Family Savings Goal", clean_name)
	if doc.company != company:
		frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)

	new_amt = round(max(0.0, flt(doc.current_amount or 0) + flt(delta or 0)), 2)
	doc.current_amount = new_amt
	doc.save()
	frappe.db.commit()
	return {"ok": True, "name": doc.name, "current_amount": new_amt}


@frappe.whitelist(methods=["POST"])
def delete_savings_goal(name):
	"""Delete a Family Savings Goal belonging to the user's locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	clean_name = (name or "").strip()
	if not clean_name or not frappe.db.exists("Family Savings Goal", clean_name):
		frappe.throw(_("Savings Goal not found."), frappe.DoesNotExistError)
	if frappe.db.get_value("Family Savings Goal", clean_name, "company") != company:
		frappe.throw(_("Savings Goal belongs to another company."), frappe.PermissionError)
	frappe.delete_doc("Family Savings Goal", clean_name)
	frappe.db.commit()
	return {"ok": True}


@frappe.whitelist()
def get_amazon_last_tx_date(account_holder=None):
	"""Return the latest posting_date for the matching Amazon Pay account in the locked company."""
	company, _can_write = _resolve_portal_company()
	holder = str(account_holder or "").strip()
	acct = (
		holder
		and frappe.db.get_value(
			"Account",
			{"company": company, "account_name": ["like", f"%Amazon Pay%{holder}%"], "is_group": 0},
			"name",
		)
	) or frappe.db.get_value(
		"Account",
		{"company": company, "account_name": ["like", "%Amazon Pay%"], "is_group": 0},
		"name",
	)
	if not acct:
		return {"last_date": None, "account": None}

	last_date = frappe.db.get_value(
		"GL Entry",
		{"account": acct, "is_cancelled": 0},
		"posting_date",
		order_by="posting_date desc",
	)
	return {"last_date": str(last_date) if last_date else None, "account": acct}


@frappe.whitelist(methods=["POST"])
def ingest_amazon_pay_transactions(transactions, target_account=None, account_holder=None):
	"""Stage scraped Amazon Pay transactions into an Email Statement Log for review."""
	from family_erp.tasks.email_statements import _compute_row_hash, _duplicate_reason
	from family_erp.utils.rules_engine import evaluate_rules

	if isinstance(transactions, str):
		transactions = json.loads(transactions)
	if not isinstance(transactions, list) or not transactions:
		frappe.throw(_("transactions must be a non-empty list"))

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission."), frappe.PermissionError)

	if target_account:
		target_company = frappe.db.get_value("Account", target_account, "company")
		if not target_company:
			frappe.throw(_("Target account '{0}' does not exist.").format(target_account), frappe.ValidationError)
		if target_company != company:
			frappe.throw(_("Target account belongs to another company."), frappe.PermissionError)

	holder = str(account_holder or "").strip()
	pay_account = target_account or (
		holder
		and frappe.db.get_value(
			"Account",
			{"company": company, "account_name": ["like", f"%Amazon Pay%{holder}%"], "is_group": 0},
			"name",
		)
	) or frappe.db.get_value(
		"Account",
		{"company": company, "account_name": ["like", "%Amazon Pay%"], "is_group": 0},
		"name",
	)
	voucher_account = (
		(
			holder
			and frappe.db.get_value(
				"Account",
				{"company": company, "account_name": ["like", f"%Amazon Voucher%{holder}%"], "is_group": 0},
				"name",
			)
		)
		or frappe.db.get_value(
			"Account",
			{"company": company, "account_name": ["like", "%Amazon Voucher%"], "is_group": 0},
			"name",
		)
		or frappe.db.get_value(
			"Account",
			{"company": company, "account_name": ["like", "%Gift%"], "is_group": 0},
			"name",
		)
		or pay_account
	)

	streams = {"Amazon Pay": [], "Voucher": []}
	skipped = 0
	skipped_details = []
	seen_hashes = {}

	for idx, tx in enumerate(transactions, start=1):
		tx_date = str(tx.get("tx_date") or "").strip()
		amount = flt(tx.get("amount") or 0)
		narration = str(tx.get("narration") or "").strip()
		if not tx_date or amount <= 0 or not narration:
			skipped += 1
			skipped_details.append({"tx_date": tx_date, "amount": amount, "narration": narration, "reason": "Missing date/amount/narration"})
			continue

		tx_type = str(tx.get("tx_type") or "Expense").strip()
		if tx_type not in ("Expense", "Income", "Transfer"):
			tx_type = "Expense"

		mode = "Voucher" if str(tx.get("payment_mode") or "").strip().lower() == "voucher" else "Amazon Pay"
		row_target_account = voucher_account if mode == "Voucher" else pay_account

		item = {
			"tx_date": tx_date,
			"tx_type": tx_type,
			"amount": amount,
			"narration": narration,
			"reference_no": str(tx.get("reference_no") or "").strip(),
		}
		account_key = row_target_account or mode
		base_hash = _compute_row_hash(account_key, item, occurrence=1)
		occ = seen_hashes.get(base_hash, 0) + 1
		seen_hashes[base_hash] = occ
		row_hash = _compute_row_hash(account_key, item, occurrence=occ)

		dup_reason = _duplicate_reason(account_key, item, row_hash, occurrence=occ)
		if dup_reason:
			skipped += 1
			skipped_details.append({"tx_date": tx_date, "amount": amount, "narration": narration[:60], "reason": str(dup_reason)})
			continue

		matched_rule = None
		try:
			matched_rule = evaluate_rules(
				{
					"description": narration,
					"tx_type": tx_type,
					"amount": amount,
					"source_account": row_target_account,
				},
				company=company,
			)
		except Exception:
			matched_rule = None

		matched_payload = (matched_rule or {}).get("payload") or {}
		counter_acct = (
			matched_payload.get("counter_account")
			or matched_payload.get("destination_account")
			or matched_payload.get("to_account")
			or ""
		)
		if counter_acct == row_target_account:
			counter_acct = matched_payload.get("source_account") or ""
		stage_status = "Pending"

		streams[mode].append(
			{
				"line_no": len(streams[mode]) + 1,
				"tx_date": tx_date,
				"tx_type": tx_type,
				"orig_tx_type": tx_type,
				"amount": amount,
				"narration": narration,
				"reference_no": item["reference_no"],
				"target_account": row_target_account,
				"suggested_account": counter_acct,
				"stage_status": stage_status,
				"row_hash": row_hash,
			}
		)

	# Clear any previous unimported Amazon Tampermonkey logs for this company before staging fresh ones
	old_logs = frappe.get_all(
		"Email Statement Log",
		filters={"company": company, "from_address": "tampermonkey@amazon.in", "status": ["!=", "Imported"]},
		pluck="name",
	)
	for old_name in old_logs:
		frappe.delete_doc("Email Statement Log", old_name, ignore_permissions=True)

	total_added = sum(len(v) for v in streams.values())
	if not total_added:
		frappe.db.commit()
		return {"ok": True, "log_name": None, "added": 0, "skipped": skipped}

	log_names = []
	for mode, rows in streams.items():
		if not rows:
			continue
		acct = voucher_account if mode == "Voucher" else pay_account
		log_doc = frappe.get_doc(
			{
				"doctype": "Email Statement Log",
				"message_id": f"amazon-{mode.lower().replace(' ', '-')}-{frappe.utils.now_datetime().strftime('%Y%m%d%H%M%S')}-{frappe.generate_hash(length=6)}",
				"received_on": frappe.utils.now_datetime(),
				"status": "Parsed",
				"from_address": "tampermonkey@amazon.in",
				"subject": f"Amazon {mode} Sync ({len(rows)} transactions)",
				"company": company,
				"target_account": acct,
				"rows_parsed": len(rows),
				"staged_rows": rows,
			}
		)
		log_doc.flags.ignore_permissions = True
		log_doc.insert()
		log_names.append(log_doc.name)

	frappe.db.commit()

	return {
		"ok": True,
		"log_name": log_names[0] if log_names else None,
		"log_names": log_names,
		"added": total_added,
		"skipped": skipped,
		"skipped_details": skipped_details,
	}


@frappe.whitelist()
def download_tneb_userscript():
	"""Serve the TNEB Tampermonkey userscript configured for the current site."""
	import os
	from urllib.parse import urlparse

	script_path = frappe.get_app_path("family_erp", "scripts", "tneb_sync.user.js")
	if not os.path.exists(script_path):
		frappe.throw(_("TNEB userscript file not found."), frappe.DoesNotExistError)

	with open(script_path, "r", encoding="utf-8") as f:
		content = f.read()

	site_url = frappe.utils.get_url().rstrip("/")
	site_host = urlparse(site_url).hostname or "family.local"
	content = (
		content.replace("http://family.local:8000", site_url)
		.replace("// @connect      family.local", f"// @connect      {site_host}")
		.replace("// @namespace    http://family.local/", f"// @namespace    {site_url}/")
	)

	frappe.local.response.filename = "tneb_sync.user.js"
	frappe.local.response.filecontent = content.encode("utf-8")
	frappe.local.response.type = "download"


@frappe.whitelist(methods=["POST"])
def ingest_tneb_readings(readings):
	"""Save scraped TNEB bimonthly meter readings into TNEB Meter Reading."""
	from family_erp.setup.permissions import has_cross_company_property_access

	if not has_cross_company_property_access():
		frappe.throw(
			_("Only Property Manager or System Manager can ingest TNEB readings."),
			frappe.PermissionError,
		)

	if isinstance(readings, str):
		readings = json.loads(readings)
	if not isinstance(readings, list) or not readings:
		frappe.throw(_("readings must be a non-empty list"))

	eb_services = frappe.get_all(
		"Property EB Service",
		filters={"is_active": 1, "parenttype": "Property"},
		fields=["service_no", "meter_label", "parent"],
		ignore_permissions=True,
	)
	prop_names = list({r.parent for r in eb_services if r.parent})
	prop_map = {}
	if prop_names:
		for p in frappe.get_list(
			"Property",
			filters={"name": ["in", prop_names]},
			fields=["name", "owner_company"],
			limit_page_length=0,
		):
			prop_map[p.name] = p.owner_company

	service_map = {}
	for row in eb_services:
		sn = str(row.service_no or "").strip()
		comp = prop_map.get(row.parent)
		if sn and comp:
			service_map[sn] = {
				"property": row.parent,
				"owner_company": comp,
				"meter_label": row.meter_label or "",
			}

	added = 0
	skipped = 0
	unmatched = []

	for item in readings:
		service_no = str(item.get("service_no") or "").strip()
		assessment_date = str(item.get("assessment_date") or item.get("bill_date") or "").strip()
		if not service_no or not assessment_date:
			skipped += 1
			continue

		info = service_map.get(service_no)
		if not info:
			unmatched.append(service_no)

		reading_key = f"{service_no}-{assessment_date}"
		if frappe.db.exists("TNEB Meter Reading", {"reading_key": reading_key}):
			skipped += 1
			continue

		amount_to_be_paid = flt(item.get("amount_to_be_paid") or item.get("amount") or 0)
		amount_paid = flt(item.get("amount_paid") or 0)
		payment_status = "Paid" if (amount_paid > 0 and amount_paid >= amount_to_be_paid) else "Unpaid"

		doc = frappe.get_doc(
			{
				"doctype": "TNEB Meter Reading",
				"reading_key": reading_key,
				"property": info["property"] if info else None,
				"owner_company": info["owner_company"] if info else None,
				"service_no": service_no,
				"meter_label": info["meter_label"] if info else "",
				"consumer_name": str(item.get("consumer_name") or "").strip(),
				"meter_no": str(item.get("meter_no") or "").strip(),
				"assessment_date": assessment_date,
				"reading_status": str(item.get("reading_status") or "").strip(),
				"kwh_reading": flt(item.get("kwh_reading") or 0),
				"kvah_reading": flt(item.get("kvah_reading") or 0),
				"recorded_demand": flt(item.get("recorded_demand") or 0),
				"units_consumed": flt(item.get("units_consumed") or 0),
				"cc_charges": flt(item.get("cc_charges") or 0),
				"total_charges": flt(item.get("total_charges") or 0),
				"amount_to_be_paid": amount_to_be_paid,
				"due_date": str(item.get("due_date") or "").strip() or None,
				"amount_paid": amount_paid,
				"receipt_no": str(item.get("receipt_no") or "").strip(),
				"payment_date": str(item.get("payment_date") or "").strip() or None,
				"payment_status": payment_status,
			}
		)
		doc.insert()
		added += 1

	if added:
		frappe.db.commit()

	return {
		"ok": True,
		"added": added,
		"skipped": skipped,
		"unmatched_services": list(dict.fromkeys(unmatched)),
	}


@frappe.whitelist()
def get_tneb_readings(limit=500, month=None, company=None):
	"""Return TNEB Meter Readings scoped by role and Frappe User Permissions."""
	from family_erp.setup.permissions import has_cross_company_property_access

	portal_company, _can_write = _resolve_portal_company()
	filters = {}
	if has_cross_company_property_access():
		if company:
			filters["owner_company"] = str(company).strip()
	elif portal_company:
		filters["owner_company"] = portal_company

	if month:
		month = str(month).strip()
		if len(month) == 7 and "-" in month:
			start_date = f"{month}-01"
			end_date = frappe.utils.get_last_day(start_date)
			filters["due_date"] = ["between", [start_date, str(end_date)]]

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=[
			"name",
			"property",
			"owner_company",
			"service_no",
			"meter_label",
			"consumer_name",
			"assessment_date",
			"kwh_reading",
			"units_consumed",
			"amount_to_be_paid",
			"due_date",
			"amount_paid",
			"payment_status",
			"receipt_no",
		],
		order_by="assessment_date desc, service_no asc",
		limit_page_length=int(limit or 500),
	)
	return {"ok": True, "company": portal_company, "readings": rows}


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
	try:
		ip = ipaddress.ip_address(server)
		if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
			frappe.throw(_("Private or loopback IP addresses are not allowed as an IMAP server."))
	except ValueError:
		pass
	return server


@frappe.whitelist()
def get_statement_inbox():
	company, can_write = _resolve_portal_company()
	from family_erp.tasks.email_statements import get_company_inbox_name

	settings = frappe.get_single("Family Accounting Settings")
	forwarders = [
		(r.email or "").strip().lower()
		for r in (getattr(settings, "statement_forwarders", None) or [])
		if r.company == company and (r.email or "").strip()
	]

	inbox_name = get_company_inbox_name(company)
	if frappe.db.exists("Email Account", inbox_name):
		ea = frappe.get_doc("Email Account", inbox_name)
		return {
			"company": company,
			"can_write": can_write,
			"configured": True,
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
		"email_account": inbox_name,
		"email_id": "",
		"service": "GMail",
		"email_server": "",
		"enable_incoming": 0,
		"forwarders": forwarders,
	}


@frappe.whitelist(methods=["POST"])
def save_statement_inbox(email_id, password=None, service="GMail", email_server=None, forwarder_emails=None):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	email_id = (email_id or "").strip()
	if not email_id or "@" not in email_id:
		frappe.throw(_("Please enter a valid email address."))

	from family_erp.tasks.email_statements import get_company_inbox_name

	inbox_name = get_company_inbox_name(company)
	orig_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		exists = frappe.db.exists("Email Account", inbox_name)
		if exists:
			ea = frappe.get_doc("Email Account", inbox_name)
		else:
			if not (password or "").strip():
				frappe.throw(_("App Password is required when configuring a new Statement Inbox."))
			ea = frappe.new_doc("Email Account")
			ea.email_account_name = inbox_name

		ea.email_id = email_id
		ea.service = (service or "GMail").strip()
		if ea.service == "GMail":
			ea.email_server = "imap.gmail.com"
			ea.incoming_port = 993
			ea.use_imap = 1
			ea.use_ssl = 1
		else:
			ea.email_server = _validate_imap_hostname(email_server)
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
			parsed_forwarders = [e.lower() for e in _parse_csv_list(forwarder_emails, split_newlines=True)]
			for addr in parsed_forwarders:
				frappe.utils.validate_email_address(addr, throw=True)
			settings = frappe.get_single("Family Accounting Settings")
			kept = [r for r in (getattr(settings, "statement_forwarders", None) or []) if r.company != company]
			settings.set("statement_forwarders", [])
			for r in kept:
				settings.append("statement_forwarders", {"company": r.company, "email": r.email})
			for addr in parsed_forwarders:
				settings.append("statement_forwarders", {"company": company, "email": addr})
			settings.flags.ignore_permissions = True
			settings.save(ignore_permissions=True)

		frappe.db.commit()
	finally:
		frappe.set_user(orig_user)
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

	inbox_name = get_company_inbox_name(company)
	if not frappe.db.exists("Email Account", inbox_name):
		frappe.throw(_("Please configure your Statement Inbox first."))

	orig_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		ea = frappe.get_doc("Email Account", inbox_name)
		ea.receive()
		frappe.db.commit()
		processed = poll_and_import_statements(company=company)
		frappe.db.commit()
	finally:
		frappe.set_user(orig_user)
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
	if row_status == "Skipped":
		target_row.stage_status = "Pending"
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

	fam_map = _resolve_family_mapping_for_account(company, new_acct)
	if fam_map:
		target_row.tx_type = "Family"
		target_row.family_company = fam_map.family_company
		if family_tx_type and str(family_tx_type).strip() in (
			"Expense Paid on Behalf",
			"Settlement Received",
			"Advance Given",
			"Refund on Behalf",
		):
			target_row.family_tx_type = str(family_tx_type).strip()
		elif new_acct != old_acct or not getattr(target_row, "family_tx_type", None):
			target_row.family_tx_type = "Settlement Received" if prev_type == "Income" else "Expense Paid on Behalf"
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
			settings = frappe.get_single("Family Accounting Settings")
			mappings = [m for m in (settings.company_mappings or []) if m.family_company]
			chosen_fc = (family_company or getattr(target_row, "family_company", None) or "").strip()
			matched = next((m for m in mappings if m.family_company == chosen_fc), None)
			if not matched and mappings:
				matched = mappings[0]
			if matched:
				target_row.family_company = matched.family_company
				if matched.primary_clearing_account:
					target_row.suggested_account = matched.primary_clearing_account
			if family_tx_type and str(family_tx_type).strip() in (
				"Expense Paid on Behalf",
				"Settlement Received",
				"Advance Given",
				"Refund on Behalf",
			):
				target_row.family_tx_type = str(family_tx_type).strip()
			elif not getattr(target_row, "family_tx_type", None):
				target_row.family_tx_type = "Settlement Received" if prev_type == "Income" else "Expense Paid on Behalf"
		else:
			target_row.family_company = ""

	log_doc.flags.ignore_permissions = True
	log_doc.save()
	frappe.db.commit()
	return {"ok": True, "log": _serialize_statement_log(log_doc)}
