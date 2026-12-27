# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Tier-1 bundle APIs: Safe to Spend, Reviewed sign-off, Since Last Run due items, side-by-side Pending Inbox JE match & link, and Credit Card cycle settings."""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company
from family_erp.setup.permissions import has_cross_company_property_access


def _reviewed_key(company):
	return f"family_reviewed_jes::{company}"


def _read_reviewed_set(company):
	raw = frappe.db.get_default(_reviewed_key(company)) or "[]"
	try:
		items = json.loads(raw)
		return set(items) if isinstance(items, list) else set()
	except Exception:
		return set()


def _write_reviewed_set(company, rev_set):
	# Keep last 2000 voucher IDs to fit comfortably inside DefaultValue text
	trimmed = sorted(rev_set)[-2000:]
	frappe.db.set_default(_reviewed_key(company), json.dumps(trimmed))


# ---------- 1. Safe to Spend & Reviewed Sign-Off ----------
@frappe.whitelist()
def get_safe_to_spend():
	"""Compute Safe to Spend = Liquid Cash - Remaining Monthly Budget - Upcoming Due (30d) - Unfunded Savings Goals, plus Needs Review count."""
	company, can_write = _resolve_portal_company()
	now_dt = getdate(today())
	d30_end = str(add_days(now_dt, 30))
	d30_start = str(add_days(now_dt, -30))

	# Liquid Bank + Cash balance
	liq = frappe.db.sql(
		"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0) AS bal
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0""",
		(company,),
		as_dict=True,
	)
	liquid_cash = round(flt(liq[0].bal if liq else 0), 2)

	# Remaining monthly budgets
	rem_budget = 0.0
	try:
		from family_erp.api.portal import _compute_budgets
		month_str = str(today())[:7]
		for b in _compute_budgets(company, month_str):
			if b.get("period_type") == "Monthly" and flt(b.get("remaining")) > 0:
				rem_budget += flt(b.get("remaining"))
	except Exception:
		rem_budget = 0.0
	rem_budget = round(rem_budget, 2)

	# Upcoming Due (next 30 days) from Planned Transaction
	planned = frappe.db.sql(
		"""SELECT COALESCE(SUM(amount), 0) AS tot
		   FROM `tabPlanned Transaction`
		   WHERE company = %s AND status IN ('Planned', 'Pending', 'Overdue')
		     AND transaction_type != 'Income'
		     AND due_date <= %s""",
		(company, d30_end),
		as_dict=True,
	)
	upcoming_due = round(flt(planned[0].tot if planned else 0), 2)

	# Savings goals currently allocated inside Bank/Cash accounts
	goals = frappe.db.sql(
		"""SELECT COALESCE(SUM(current_amount), 0) AS allocated
		   FROM `tabFamily Savings Goal`
		   WHERE company = %s AND is_active = 1""",
		(company,),
		as_dict=True,
	)
	goals_allocated = round(flt(goals[0].allocated if goals else 0), 2)

	safe_to_spend = round(liquid_cash - rem_budget - upcoming_due - goals_allocated, 2)

	# Needs Review count (last 30 days submitted JEs not yet marked reviewed)
	recent_jes = frappe.get_all(
		"Journal Entry",
		filters={"company": company, "docstatus": 1, "posting_date": [">=", d30_start]},
		pluck="name",
		limit_page_length=500,
	)
	rev_set = _read_reviewed_set(company)
	needs_review = sum(1 for jn in recent_jes if jn not in rev_set)

	return {
		"ok": True,
		"can_write": can_write,
		"liquid_cash": liquid_cash,
		"remaining_budget": rem_budget,
		"upcoming_due_30d": upcoming_due,
		"goals_reserved": goals_allocated,
		"safe_to_spend": safe_to_spend,
		"recent_tx_count": len(recent_jes),
		"needs_review_count": needs_review,
	}


@frappe.whitelist()
def get_reviewed_jes():
	"""Return the list of reviewed Journal Entry voucher names for the locked company."""
	company, _can_write = _resolve_portal_company()
	return {"ok": True, "reviewed": sorted(_read_reviewed_set(company))}


@frappe.whitelist(methods=["POST"])
def toggle_je_reviewed(voucher_no, reviewed=1):
	"""Mark or unmark a Journal Entry as Reviewed inside the locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	je_company = frappe.db.get_value("Journal Entry", voucher_no, "company")
	if not je_company or je_company != company:
		frappe.throw(_("Journal Entry does not belong to your company."), frappe.PermissionError)
	rev_set = _read_reviewed_set(company)
	if cint(reviewed):
		rev_set.add(str(voucher_no))
	else:
		rev_set.discard(str(voucher_no))
	_write_reviewed_set(company, rev_set)
	return {"ok": True, "voucher_no": voucher_no, "reviewed": bool(cint(reviewed))}


# ---------- 2. "Since Last Run" Due Items Banner ----------
@frappe.whitelist()
def get_due_review_items():
	"""Return overdue/due-today recurring rules and active leases missing a bill for the current month."""
	company, _can_write = _resolve_portal_company()
	today_str = str(today())
	cur_month = today_str[:7]

	due_rules_all = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1, "next_run_date": ["<=", today_str]},
		fields=["name", "rule_name", "tx_type", "amount", "next_run_date", "frequency"],
		order_by="next_run_date asc",
		ignore_permissions=True,
	)
	try:
		fo_set = set(json.loads(frappe.db.get_default(f"family_forecast_only_rules::{company}") or "[]"))
	except Exception:
		fo_set = set()
	due_rules = [r for r in due_rules_all if r.name not in fo_set]

	lease_filters = {"status": "Active"}
	if not has_cross_company_property_access():
		lease_filters["owner_company"] = company
	active_leases = frappe.get_list(
		"Lease Agreement",
		filters=lease_filters,
		fields=["name", "property", "tenant", "monthly_rent", "owner_company"],
		limit_page_length=200,
	)
	unbilled_leases = []
	if active_leases:
		lease_names = [l.name for l in active_leases]
		billed = set(
			frappe.get_all(
				"Tenant Monthly Bill",
				filters={"lease_agreement": ["in", lease_names], "billing_month": cur_month, "docstatus": ["!=", 2]},
				pluck="lease_agreement",
				ignore_permissions=True,
			)
		)
		for l in active_leases:
			if l.name not in billed:
				unbilled_leases.append(l)

	return {
		"ok": True,
		"current_month": cur_month,
		"due_rules": due_rules,
		"unbilled_leases": unbilled_leases,
		"total_due": len(due_rules) + len(unbilled_leases),
	}


# ---------- 3. Side-by-Side Pending Inbox Possible Match & Link ----------
@frappe.whitelist()
def get_pending_possible_matches(limit=30):
	"""Find Pending Statement Staged Rows that closely match an existing submitted Journal Entry (±4 days, same amount)."""
	company, _can_write = _resolve_portal_company()
	rows = frappe.db.sql(
		"""SELECT sr.name, sr.parent AS log_name, sr.tx_date, sr.tx_type, sr.amount,
		          sr.narration, sr.target_account, sr.suggested_account
		   FROM `tabStatement Staged Row` sr
		   INNER JOIN `tabEmail Statement Log` log ON log.name = sr.parent
		   WHERE log.company = %s AND sr.stage_status = 'Pending'
		     AND sr.tx_date IS NOT NULL AND sr.amount > 0
		   ORDER BY sr.tx_date DESC
		   LIMIT 150""",
		(company,),
		as_dict=True,
	)
	matches = []
	dismissed = _read_dismissed_matches(company)
	for r in rows:
		if len(matches) >= cint(limit or 30):
			break
		d_lo = str(add_days(getdate(r.tx_date), -4))
		d_hi = str(add_days(getdate(r.tx_date), 4))
		amt = flt(r.amount)
		if r.target_account:
			tx_tp = (r.tx_type or "").strip()
			if tx_tp == "Expense":
				side_expr = "jea.credit_in_account_currency"
				side_cond = "jea.credit_in_account_currency > 0"
			elif tx_tp == "Income":
				side_expr = "jea.debit_in_account_currency"
				side_cond = "jea.debit_in_account_currency > 0"
			else:
				side_expr = "GREATEST(jea.debit_in_account_currency, jea.credit_in_account_currency)"
				side_cond = "(jea.debit_in_account_currency > 0 OR jea.credit_in_account_currency > 0)"
			candidates = frappe.db.sql(
				f"""SELECT je.name AS voucher_no, je.posting_date, COALESCE(je.user_remark, '') AS remark,
				          je.cheque_no, ROUND(SUM({side_expr}), 2) AS amount
				   FROM `tabJournal Entry` je
				   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
				   WHERE je.company = %s AND je.docstatus = 1
				     AND je.posting_date BETWEEN %s AND %s
				     AND jea.account = %s AND {side_cond}
				   GROUP BY je.name, je.posting_date, je.user_remark, je.cheque_no
				   HAVING ABS(amount - %s) <= 0.50
				   ORDER BY ABS(DATEDIFF(je.posting_date, %s)) ASC
				   LIMIT 1""",
				(company, d_lo, d_hi, r.target_account, amt, str(r.tx_date)),
				as_dict=True,
			)
		else:
			candidates = frappe.db.sql(
				"""SELECT je.name AS voucher_no, je.posting_date, COALESCE(je.user_remark, '') AS remark,
				          je.cheque_no, ROUND(SUM(jea.debit_in_account_currency), 2) AS amount
				   FROM `tabJournal Entry` je
				   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
				   WHERE je.company = %s AND je.docstatus = 1
				     AND je.posting_date BETWEEN %s AND %s
				   GROUP BY je.name, je.posting_date, je.user_remark, je.cheque_no
				   HAVING ABS(amount - %s) <= 0.50
				   ORDER BY ABS(DATEDIFF(je.posting_date, %s)) ASC
				   LIMIT 1""",
				(company, d_lo, d_hi, amt, str(r.tx_date)),
				as_dict=True,
			)
		if candidates:
			je = candidates[0]
			if f"{r.name}::{je.voucher_no}" in dismissed:
				continue
			matches.append({
				"row_name": r.name,
				"log_name": r.log_name,
				"tx_date": str(r.tx_date),
				"tx_type": r.tx_type,
				"amount": round(amt, 2),
				"narration": r.narration or "",
				"target_account": r.target_account or "",
				"je_name": je.voucher_no,
				"je_date": str(je.posting_date),
				"je_amount": round(flt(je.amount), 2),
				"je_remark": je.remark or "",
				"je_ref": je.cheque_no or "",
			})
	return {"ok": True, "matches": matches}


@frappe.whitelist(methods=["POST"])
def link_pending_row_to_je(row_name, je_name):
	"""Link a Pending Statement Staged Row to an existing Journal Entry and mark the row Imported."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	sr = frappe.db.get_value("Statement Staged Row", row_name, ["name", "parent", "stage_status"], as_dict=True)
	if not sr:
		frappe.throw(_("Staged row not found."), frappe.DoesNotExistError)
	log_company = frappe.db.get_value("Email Statement Log", sr.parent, "company")
	if log_company != company:
		frappe.throw(_("Staged row belongs to another company."), frappe.PermissionError)
	je_meta = frappe.db.get_value("Journal Entry", je_name, ["company", "docstatus"], as_dict=True)
	if not je_meta or je_meta.company != company:
		frappe.throw(_("Journal Entry belongs to another company."), frappe.PermissionError)
	if cint(je_meta.docstatus) != 1:
		frappe.throw(_("Only submitted Journal Entries can be linked."))

	if sr.stage_status not in ("Pending", "Error"):
		frappe.throw(_("Only Pending or Error rows can be linked."))

	frappe.db.set_value(
		"Statement Staged Row",
		row_name,
		{
			"stage_status": "Imported",
			"imported_reference": f"Journal Entry: {je_name}",
			"notes": f"Matched to existing JE {je_name}",
		},
		update_modified=True,
	)
	# Recompute parent counters and status
	counts = frappe.db.sql(
		"""SELECT
		     SUM(CASE WHEN stage_status = 'Imported' THEN 1 ELSE 0 END) AS imp,
		     SUM(CASE WHEN stage_status IN ('Skipped', 'Duplicate') THEN 1 ELSE 0 END) AS skp,
		     SUM(CASE WHEN stage_status = 'Pending' THEN 1 ELSE 0 END) AS pnd,
		     SUM(CASE WHEN stage_status = 'Error' THEN 1 ELSE 0 END) AS err
		   FROM `tabStatement Staged Row`
		   WHERE parent = %s""",
		(sr.parent,),
		as_dict=True,
	)[0]
	imp_cnt = cint(counts.imp)
	pnd_cnt = cint(counts.pnd)
	err_cnt = cint(counts.err)
	if imp_cnt and (pnd_cnt or err_cnt):
		new_status = "Partial"
	elif imp_cnt:
		new_status = "Imported"
	elif err_cnt:
		new_status = "Failed"
	else:
		new_status = "Parsed"
	frappe.db.set_value(
		"Email Statement Log",
		sr.parent,
		{"rows_imported": imp_cnt, "rows_skipped": cint(counts.skp), "status": new_status},
		update_modified=True,
	)
	return {"ok": True, "row_name": row_name, "je_name": je_name}


# ---------- 4. Credit Card Statement / Due-Date Settings ----------
def _cc_settings_key(company):
	return f"family_cc_settings::{company}"


@frappe.whitelist()
def get_cc_settings():
	"""Return saved credit limit, statement day & due day per credit card account."""
	company, can_write = _resolve_portal_company()
	raw = frappe.db.get_default(_cc_settings_key(company)) or "{}"
	try:
		data = json.loads(raw)
		if not isinstance(data, dict):
			data = {}
	except Exception:
		data = {}
	return {"ok": True, "can_write": can_write, "settings": data}


@frappe.whitelist(methods=["POST"])
def save_cc_setting(account, limit=0, stmt_day=None, due_day=None):
	"""Persist credit card limit, statement generation day, and due day for the locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	acc_company = frappe.db.get_value("Account", account, "company")
	if not acc_company or acc_company != company:
		frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)

	raw = frappe.db.get_default(_cc_settings_key(company)) or "{}"
	try:
		data = json.loads(raw) if isinstance(raw, str) else {}
	except Exception:
		data = {}

	entry = {}
	if flt(limit) > 0:
		entry["limit"] = round(flt(limit), 2)
	if stmt_day not in (None, "") and 1 <= cint(stmt_day) <= 31:
		entry["stmt_day"] = cint(stmt_day)
	if due_day not in (None, "") and 1 <= cint(due_day) <= 31:
		entry["due_day"] = cint(due_day)
	if entry:
		data[account] = entry
	else:
		data.pop(account, None)
	frappe.db.set_default(_cc_settings_key(company), json.dumps(data))
	return {"ok": True, "account": account, "setting": entry}


# ---------- 5. Tier-1 Polish APIs: Bulk Review, Dismiss Match, Family Notes (Comments) ----------
def _dismissed_matches_key(company):
	return f"family_dismissed_matches::{company}"


def _read_dismissed_matches(company):
	raw = frappe.db.get_default(_dismissed_matches_key(company)) or "[]"
	try:
		items = json.loads(raw)
		return set(items) if isinstance(items, list) else set()
	except Exception:
		return set()


@frappe.whitelist(methods=["POST"])
def dismiss_pending_match(row_name, je_name):
	"""Persist a dismissed (false-positive) Pending Inbox match pair so it stops appearing."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	dis = _read_dismissed_matches(company)
	dis.add(f"{row_name}::{je_name}")
	frappe.db.set_default(_dismissed_matches_key(company), json.dumps(sorted(dis)[-1000:]))
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def mark_all_jes_reviewed(voucher_nos):
	"""Bulk-mark a list of Journal Entry voucher names as Reviewed for the locked company."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if isinstance(voucher_nos, str):
		voucher_nos = json.loads(voucher_nos)
	if not isinstance(voucher_nos, list) or not voucher_nos:
		return {"ok": True, "count": 0}
	valid = frappe.get_all(
		"Journal Entry",
		filters={"name": ["in", [str(v) for v in voucher_nos if v]], "company": company, "docstatus": 1},
		pluck="name",
	)
	rev_set = _read_reviewed_set(company)
	rev_set.update(valid)
	_write_reviewed_set(company, rev_set)
	return {"ok": True, "count": len(valid)}


@frappe.whitelist()
def get_tx_comments(voucher_no):
	"""Return family note/comment thread stored in Frappe's built-in Comment table."""
	company, _can_write = _resolve_portal_company()
	je_company = frappe.db.get_value("Journal Entry", voucher_no, "company")
	if not je_company or je_company != company:
		frappe.throw(_("Journal Entry does not belong to your company."), frappe.PermissionError)
	rows = frappe.get_all(
		"Comment",
		filters={"reference_doctype": "Journal Entry", "reference_name": voucher_no, "comment_type": "Comment"},
		fields=["name", "owner", "creation", "content"],
		order_by="creation asc",
		limit_page_length=50,
		ignore_permissions=True,
	)
	return {
		"ok": True,
		"comments": [
			{"name": r.name, "by": r.owner, "at": str(r.creation), "content": frappe.utils.strip_html(r.content or "")}
			for r in rows
		],
	}


@frappe.whitelist(methods=["POST"])
def add_tx_comment(voucher_no, comment):
	"""Add a family note/comment to a Journal Entry using Frappe's built-in Comment doctype."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	text = str(comment or "").strip()
	if not text:
		frappe.throw(_("Comment cannot be empty."))
	je_company = frappe.db.get_value("Journal Entry", voucher_no, "company")
	if not je_company or je_company != company:
		frappe.throw(_("Journal Entry does not belong to your company."), frappe.PermissionError)
	c = frappe.get_doc({
		"doctype": "Comment",
		"comment_type": "Comment",
		"reference_doctype": "Journal Entry",
		"reference_name": voucher_no,
		"content": frappe.utils.escape_html(text[:500]),
		"comment_email": frappe.session.user,
	})
	c.flags.ignore_permissions = True
	c.insert()
	return {"ok": True, "name": c.name, "by": c.owner, "at": str(c.creation), "content": text[:500]}


@frappe.whitelist(methods=["POST"])
def link_all_safe_pending_matches(max_days_diff=2):
	"""Bulk-link Pending Statement Staged Rows whose amount matches an existing JE within ±max_days_diff days."""
	_company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	diff_limit = 2 if max_days_diff in (None, "") else max(0, cint(max_days_diff))
	res = get_pending_possible_matches(limit=100)
	linked = 0
	for m in res.get("matches") or []:
		try:
			dd = abs((getdate(m["tx_date"]) - getdate(m["je_date"])).days)
			if dd <= diff_limit:
				link_pending_row_to_je(m["row_name"], m["je_name"])
				linked += 1
		except Exception:
			continue
	return {"ok": True, "linked": linked}
