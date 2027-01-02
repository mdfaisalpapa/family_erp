# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Medium-batch planning & reconciliation APIs: BRS, Credit Card cycles, 30/60/90-day Cash Flow Forecast, and Merchant Normalization / Price-Hike Detector."""

import re
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, getdate, today

from family_erp.api.portal_common import (
	LIQUID_ACCOUNT_NOT_CLEARING_SQL,
	is_clearing_account_name as _is_clearing_account_name,
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)


# ---------- 1. Bank Reconciliation (BRS) using built-in Journal Entry.clearance_date ----------
@frappe.whitelist()
def get_brs_entries(account, from_date=None, to_date=None, status="all"):
	"""Return bank/card Journal Entries with ERPNext clearance_date and Book vs Cleared Bank balance."""
	company, can_write = _resolve_portal_company()
	acc = frappe.db.get_value(
		"Account", account, ["name", "account_name", "company", "root_type", "account_type"], as_dict=True
	)
	if not acc or acc.company != company:
		frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)

	to_dt = str(to_date or today())
	from_dt = str(from_date) if from_date else str(add_days(getdate(to_dt), -90))
	is_liab = acc.root_type == "Liability"
	sign = -1.0 if is_liab else 1.0

	# Book balance as of to_dt
	book_raw = frappe.db.sql(
		"""SELECT COALESCE(SUM(debit - credit), 0) AS net
		   FROM `tabGL Entry`
		   WHERE company = %s AND account = %s AND is_cancelled = 0 AND posting_date <= %s""",
		(company, account, to_dt),
		as_dict=True,
	)
	book_balance = round(sign * flt(book_raw[0].net if book_raw else 0), 2)

	# Cleared balance (all submitted JEs + Payment Entries where clearance_date <= to_dt)
	clr_je = frappe.db.sql(
		"""SELECT COALESCE(SUM(jea.debit - jea.credit), 0) AS net
		   FROM `tabJournal Entry Account` jea
		   INNER JOIN `tabJournal Entry` je ON je.name = jea.parent
		   WHERE je.company = %s AND je.docstatus = 1 AND jea.account = %s
		     AND je.clearance_date IS NOT NULL AND je.clearance_date <= %s""",
		(company, account, to_dt),
		as_dict=True,
	)
	clr_pe_in = frappe.db.sql(
		"""SELECT COALESCE(SUM(base_received_amount), 0) AS amt
		   FROM `tabPayment Entry`
		   WHERE company = %s AND docstatus = 1 AND paid_to = %s
		     AND clearance_date IS NOT NULL AND clearance_date <= %s""",
		(company, account, to_dt),
		as_dict=True,
	)
	clr_pe_out = frappe.db.sql(
		"""SELECT COALESCE(SUM(base_paid_amount), 0) AS amt
		   FROM `tabPayment Entry`
		   WHERE company = %s AND docstatus = 1 AND paid_from = %s
		     AND clearance_date IS NOT NULL AND clearance_date <= %s""",
		(company, account, to_dt),
		as_dict=True,
	)
	clr_net = (
		flt(clr_je[0].net if clr_je else 0)
		+ flt(clr_pe_in[0].amt if clr_pe_in else 0)
		- flt(clr_pe_out[0].amt if clr_pe_out else 0)
	)
	bank_balance = round(sign * clr_net, 2)

	je_where = ["je.company = %s", "je.docstatus = 1", "jea.account = %s", "je.posting_date >= %s", "je.posting_date <= %s"]
	je_params = [company, account, from_dt, to_dt]
	pe_clr_cond = ""
	if status == "uncleared":
		je_where.append("je.clearance_date IS NULL")
		pe_clr_cond = "AND pe.clearance_date IS NULL"
	elif status == "cleared":
		je_where.append("je.clearance_date IS NOT NULL")
		pe_clr_cond = "AND pe.clearance_date IS NOT NULL"

	# Compute uncleared_in / uncleared_out via unbounded SQL aggregate (not the LIMIT 300 slice)
	unclr_je_rows = frappe.db.sql(
		"""SELECT SUM(jea.debit) - SUM(jea.credit) AS net_dr
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   WHERE je.company = %s AND je.docstatus = 1 AND jea.account = %s
		     AND je.posting_date >= %s AND je.posting_date <= %s
		     AND je.clearance_date IS NULL
		   GROUP BY je.name""",
		(company, account, from_dt, to_dt),
		as_dict=True,
	)
	unclr_pe_rows = frappe.db.sql(
		"""SELECT
		     CASE WHEN pe.paid_to = %s THEN pe.base_received_amount ELSE 0 END -
		     CASE WHEN pe.paid_from = %s THEN pe.base_paid_amount ELSE 0 END AS net_dr
		   FROM `tabPayment Entry` pe
		   WHERE pe.company = %s AND pe.docstatus = 1
		     AND (pe.paid_to = %s OR pe.paid_from = %s)
		     AND pe.posting_date >= %s AND pe.posting_date <= %s
		     AND pe.clearance_date IS NULL""",
		(account, account, company, account, account, from_dt, to_dt),
		as_dict=True,
	)
	uncleared_in = 0.0
	uncleared_out = 0.0
	for ur in (unclr_je_rows + unclr_pe_rows):
		u_net = round(sign * flt(ur.net_dr), 2)
		if u_net >= 0:
			uncleared_in += u_net
		else:
			uncleared_out += abs(u_net)

	je_rows = frappe.db.sql(
		f"""SELECT je.name AS voucher_no, 'Journal Entry' AS voucher_type, je.posting_date, je.clearance_date,
		           je.cheque_no, COALESCE(je.user_remark, '') AS description,
		           SUM(jea.debit) AS debit,
		           SUM(jea.credit) AS credit
		    FROM `tabJournal Entry` je
		    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		    WHERE {' AND '.join(je_where)}
		    GROUP BY je.name, je.posting_date, je.clearance_date, je.cheque_no, je.user_remark
		    ORDER BY je.posting_date DESC, je.creation DESC
		    LIMIT 300""",
		tuple(je_params),
		as_dict=True,
	)
	pe_rows = frappe.db.sql(
		f"""SELECT pe.name AS voucher_no, 'Payment Entry' AS voucher_type, pe.posting_date, pe.clearance_date,
		           pe.reference_no AS cheque_no,
		           COALESCE(NULLIF(pe.remarks, ''), CONCAT(pe.payment_type, ' - ', COALESCE(pe.party, ''))) AS description,
		           CASE WHEN pe.paid_to = %s THEN pe.base_received_amount ELSE 0 END AS debit,
		           CASE WHEN pe.paid_from = %s THEN pe.base_paid_amount ELSE 0 END AS credit
		    FROM `tabPayment Entry` pe
		    WHERE pe.company = %s AND pe.docstatus = 1
		      AND (pe.paid_to = %s OR pe.paid_from = %s)
		      AND pe.posting_date >= %s AND pe.posting_date <= %s
		      {pe_clr_cond}
		    ORDER BY pe.posting_date DESC, pe.creation DESC
		    LIMIT 300""",
		(account, account, company, account, account, from_dt, to_dt),
		as_dict=True,
	)

	combined = sorted(
		list(je_rows) + list(pe_rows),
		key=lambda x: (str(x.posting_date), x.voucher_no),
		reverse=True,
	)[:300]

	items = []
	for r in combined:
		net = round(sign * (flt(r.debit) - flt(r.credit)), 2)
		is_clr = bool(r.clearance_date)
		items.append({
			"voucher_no": r.voucher_no,
			"voucher_type": r.voucher_type,
			"posting_date": str(r.posting_date),
			"clearance_date": str(r.clearance_date) if r.clearance_date else "",
			"cheque_no": r.cheque_no or "",
			"description": r.description,
			"debit": round(flt(r.debit), 2),
			"credit": round(flt(r.credit), 2),
			"net": net,
			"is_cleared": is_clr,
		})

	return {
		"ok": True,
		"can_write": can_write,
		"account": account,
		"account_name": acc.account_name or account,
		"root_type": acc.root_type,
		"from_date": from_dt,
		"to_date": to_dt,
		"book_balance": book_balance,
		"bank_balance": bank_balance,
		"diff": round(book_balance - bank_balance, 2),
		"uncleared_in": round(uncleared_in, 2),
		"uncleared_out": round(uncleared_out, 2),
		"rows": items,
	}


@frappe.whitelist(methods=["POST"])
def set_je_clearance_date(voucher_no, clearance_date=None, voucher_type="Journal Entry"):
	"""Set or clear ERPNext Journal Entry / Payment Entry clearance_date for BRS reconciliation."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	vt = (voucher_type or "Journal Entry").strip()
	if vt not in ("Journal Entry", "Payment Entry"):
		frappe.throw(_("Unsupported voucher type for reconciliation: {0}").format(vt))

	doc_company, docstatus = frappe.db.get_value(vt, voucher_no, ["company", "docstatus"]) or (None, None)
	if not doc_company or doc_company != company:
		frappe.throw(_("{0} does not belong to your company.").format(vt), frappe.PermissionError)
	if docstatus != 1:
		frappe.throw(_("Only submitted {0} documents can be reconciled.").format(vt))

	clr_val = str(clearance_date).strip() if clearance_date else None
	if clr_val:
		getdate(clr_val)  # validate format

	frappe.db.set_value(vt, voucher_no, "clearance_date", clr_val, update_modified=True)
	return {"ok": True, "voucher_type": vt, "voucher_no": voucher_no, "clearance_date": clr_val or ""}


# ---------- 2. Credit Card Statement Cycle View ----------
def _cc_cb_key(company):
	return f"family_cc_cashback_pending::{company}"


def _load_cc_cb_map(company):
	import json as _json
	try:
		raw = frappe.db.get_default(_cc_cb_key(company)) or "{}"
		data = _json.loads(raw)
		return data if isinstance(data, dict) else {}
	except Exception:
		return {}


def _save_cc_cb_map(company, data):
	import json as _json
	frappe.db.set_default(_cc_cb_key(company), _json.dumps(data or {}))


@frappe.whitelist(methods=["POST"])
def flag_cc_statement_cashback(account, amount=None, statement_date=None, note=""):
	"""Flag part or all of a credit card's statement due as settled by cashback until the next statement arrives."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(frappe._("You do not have write permission."), frappe.PermissionError)
	if not account or not frappe.db.exists("Account", {"name": account, "company": company, "is_group": 0}):
		frappe.throw(frappe._("Invalid credit card account."))

	import json as _json
	try:
		stmt_meta_map = _json.loads(frappe.db.get_default(f"family_cc_stmt_meta::{company}") or "{}")
	except Exception:
		stmt_meta_map = {}
	smeta = stmt_meta_map.get(account) or {}
	stmt_date = str(statement_date or smeta.get("statement_date") or today())[:10]

	if amount is None or str(amount).strip() == "":
		cycles = get_credit_card_cycles(company=company).get("cards") or []
		card = next((c for c in cycles if c.get("account") == account), None)
		cb_amt = round(max(0.0, flt((card or {}).get("statement_due_remaining") or 0)), 2)
	else:
		cb_amt = round(max(0.0, flt(amount)), 2)

	if cb_amt <= 0:
		frappe.throw(frappe._("Cashback amount must be greater than zero."))

	cb_map = _load_cc_cb_map(company)
	cb_map[account] = {
		"amount": cb_amt,
		"statement_date": stmt_date,
		"flagged_on": today(),
		"note": (note or "").strip()[:160],
	}
	_save_cc_cb_map(company, cb_map)
	frappe.db.commit()
	return {"ok": True, "account": account, "cashback": cb_map[account]}


@frappe.whitelist(methods=["POST"])
def clear_cc_statement_cashback(account):
	"""Remove a pending cashback flag for a credit card account."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(frappe._("You do not have write permission."), frappe.PermissionError)
	cb_map = _load_cc_cb_map(company)
	if account in cb_map:
		cb_map.pop(account, None)
		_save_cc_cb_map(company, cb_map)
		frappe.db.commit()
	return {"ok": True, "account": account}


@frappe.whitelist()
def get_credit_card_cycles(company=None):
	"""Return summary metrics for credit card liability accounts: balance owed, last statement, unbilled spend, 30d payments."""
	resolved_company, _can_write = _resolve_portal_company()
	if company and company != resolved_company:
		if frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles():
			resolved_company = company
		else:
			frappe.throw(frappe._("You do not have permission to view another company."), frappe.PermissionError)
	company = resolved_company
	accounts = frappe.db.sql(
		"""SELECT name, account_name, parent_account, account_type, root_type
		   FROM `tabAccount`
		   WHERE company = %s AND is_group = 0 AND disabled = 0
		     AND (
		       account_type = 'Credit Card'
		       OR (root_type = 'Liability' AND (
		         LOWER(account_name) LIKE '%%credit card%%'
		         OR LOWER(account_name) LIKE '%%card%%'
		         OR LOWER(COALESCE(parent_account, '')) LIKE '%%credit card%%'
		       ))
		     )
		   ORDER BY account_name ASC""",
		(company,),
		as_dict=True,
	)

	d30 = str(add_days(getdate(today()), -30))
	cards = []
	if accounts:
		acct_names = tuple(a.name for a in accounts)
		bal_map = {
			r.account: round(flt(r.owed), 2)
			for r in frappe.db.sql(
				"""SELECT account, COALESCE(SUM(credit - debit), 0) AS owed
				   FROM `tabGL Entry`
				   WHERE company = %s AND account IN %s AND is_cancelled = 0
				   GROUP BY account""",
				(company, acct_names),
				as_dict=True,
			)
		}
		m30_map = {
			r.account: r
			for r in frappe.db.sql(
				"""SELECT account, COALESCE(SUM(credit), 0) AS spend, COALESCE(SUM(debit), 0) AS paid
				   FROM `tabGL Entry`
				   WHERE company = %s AND account IN %s AND is_cancelled = 0 AND posting_date >= %s
				   GROUP BY account""",
				(company, acct_names, d30),
				as_dict=True,
			)
		}
		# Use MAX(sr.tx_date) across all matched logs for each card so bulk uploads sharing the same received_on
		# never pick an older statement PDF arbitrarily; fall back to MAX(l.received_on) if no staged rows exist.
		latest_stmt_rows = frappe.db.sql(
			"""SELECT COALESCE(NULLIF(sr.target_account, ''), l.target_account) AS acct,
			          MAX(sr.tx_date) AS max_tx_date
			   FROM `tabStatement Staged Row` sr
			   INNER JOIN `tabEmail Statement Log` l ON l.name = sr.parent
			   WHERE l.company = %s AND l.status != 'Unmatched'
			     AND COALESCE(NULLIF(sr.target_account, ''), l.target_account) IN %s
			   GROUP BY acct""",
			(company, acct_names),
			as_dict=True,
		)
		last_stmt_map = {
			r.acct: str(r.max_tx_date)
			for r in latest_stmt_rows
			if r.max_tx_date
		}
		fallback_logs = frappe.db.sql(
			"""SELECT target_account, MAX(received_on) AS max_rec
			   FROM `tabEmail Statement Log`
			   WHERE company = %s AND target_account IN %s AND status != 'Unmatched'
			   GROUP BY target_account""",
			(company, acct_names),
			as_dict=True,
		)
		for fl in fallback_logs:
			if fl.target_account not in last_stmt_map and fl.max_rec:
				last_stmt_map[fl.target_account] = str(fl.max_rec)[:10]

		try:
			import json as _json
			stmt_meta_map = _json.loads(frappe.db.get_default(f"family_cc_stmt_meta::{company}") or "{}")
		except Exception:
			stmt_meta_map = {}

		effective_stmt_map = {
			a.name: ((stmt_meta_map.get(a.name) or {}).get("statement_date") or last_stmt_map.get(a.name) or d30)
			for a in accounts
		}
		min_since = min(effective_stmt_map.values())
		unbilled_rows = frappe.db.sql(
			"""SELECT account, posting_date, credit, debit
			   FROM `tabGL Entry`
			   WHERE company = %s AND account IN %s AND is_cancelled = 0 AND posting_date > %s""",
			(company, acct_names, min_since),
			as_dict=True,
		)
		unbilled_map = {}
		for ur in unbilled_rows:
			since_dt = effective_stmt_map.get(ur.account) or d30
			if str(ur.posting_date) > since_dt:
				slot = unbilled_map.setdefault(ur.account, {"spend": 0.0, "paid": 0.0})
				slot["spend"] += flt(ur.credit)
				slot["paid"] += flt(ur.debit)

		cb_map = _load_cc_cb_map(company)
		cb_dirty = False
		for acc in accounts:
			m30 = m30_map.get(acc.name)
			ub = unbilled_map.get(acc.name) or {"spend": 0.0, "paid": 0.0}
			smeta = stmt_meta_map.get(acc.name) or {}
			cur_stmt_date = smeta.get("statement_date") or last_stmt_map.get(acc.name, "")
			cb_entry = cb_map.get(acc.name) or {}
			flagged_stmt_date = str(cb_entry.get("statement_date") or "")[:10]
			if cb_entry and flagged_stmt_date and cur_stmt_date and cur_stmt_date > flagged_stmt_date:
				# A newer statement has arrived: auto-clear the temporary cashback flag
				cb_map.pop(acc.name, None)
				cb_entry = {}
				cb_dirty = True
			pending_cb = round(max(0.0, flt(cb_entry.get("amount") or 0)), 2) if cb_entry else 0.0
			raw_stmt_amt = smeta.get("total_amount_due")
			stmt_amt = round(max(0.0, flt(raw_stmt_amt)), 2) if raw_stmt_amt is not None else None
			paid_since = round(ub["paid"], 2)
			stmt_due_rem = round(max(0.0, stmt_amt - paid_since - pending_cb), 2) if stmt_amt is not None else None
			cards.append({
				"account": acc.name,
				"account_name": acc.account_name or acc.name,
				"current_owed": bal_map.get(acc.name, 0.0),
				"last_stmt_date": cur_stmt_date,
				"statement_due_date": smeta.get("due_date") or "",
				"statement_amount_due": stmt_amt,
				"statement_due_remaining": stmt_due_rem,
				"pending_cashback": pending_cb,
				"pending_cashback_stmt_date": flagged_stmt_date if pending_cb > 0 else "",
				"pending_cashback_note": (cb_entry.get("note") or "") if pending_cb > 0 else "",
				"unbilled_spend": round(ub["spend"], 2),
				"payments_since": paid_since,
				"spend_30d": round(flt(m30.spend if m30 else 0), 2),
				"paid_30d": round(flt(m30.paid if m30 else 0), 2),
			})
		if cb_dirty:
			_save_cc_cb_map(company, cb_map)
			frappe.db.commit()

	return {
		"ok": True,
		"cards": cards,
		"total_owed": round(sum(c["current_owed"] for c in cards if c["current_owed"] > 0), 2),
		"total_statement_due": round(
			sum(c["statement_due_remaining"] for c in cards if (c.get("statement_due_remaining") or 0) > 0),
			2,
		),
	}


# ---------- 3. Unified Liquid Cash Flow / Fund Flow Event Builder ----------
def build_liquid_cashflow_events(company, forecast_end_d, monthly_expense=0.0, inflation=0.0):
	"""
	Single source of truth for short-term Cash Flow Forecast AND long-term Fund Flow Runway.
	Combines:
	  1. Active Bank + Cash opening balance as of today()
	  2. Future-dated submitted Journal Entries affecting liquid accounts
	  3. Active Family Recurring Rules (using advance_run_date, honoring day_of_month & max_occurrences)
	  4. Open Planned Transactions (Planned/Pending/Overdue, clamping past-due to today())
	  5. Active Lease Agreement expected rent inflows (5th of each upcoming month)
	  6. Optional assumed monthly expenditure with annual inflation %
	"""
	import calendar
	import datetime
	from family_erp.recurring import advance_run_date

	today_str = today()
	today_d = getdate(today_str)
	end_d = getdate(forecast_end_d)
	end_str = str(end_d)
	monthly_exp = abs(flt(monthly_expense))
	infl_rate = max(flt(inflation), 0.0)

	liquid_accounts = {
		a.name for a in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Bank", "Cash"]]},
			fields=["name", "account_name"],
		)
		if not _is_clearing_account_name(a.account_name)
	}
	cc_accounts = set(
		frappe.db.sql(
			"""SELECT name FROM `tabAccount`
			   WHERE company = %s AND is_group = 0 AND disabled = 0
			     AND (account_type = 'Credit Card'
			       OR (root_type = 'Liability' AND (
			         LOWER(account_name) LIKE '%%credit card%%'
			         OR LOWER(account_name) LIKE '%%card%%'
			         OR LOWER(COALESCE(parent_account, '')) LIKE '%%credit card%%'
			       )))""",
			(company,),
			pluck=True,
		)
	)

	opening_bal = 0.0
	if liquid_accounts:
		opening_bal = flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
				   FROM `tabGL Entry` gle
				   WHERE gle.company = %s AND gle.is_cancelled = 0
				     AND gle.posting_date <= %s AND gle.account IN %s""",
				(company, today_str, tuple(liquid_accounts)),
			)[0][0],
			2,
		)

	events = []

	# 1. Future-dated submitted Journal Entries affecting liquid accounts
	if liquid_accounts:
		future_jes = frappe.db.sql(
			"""SELECT je.name, je.posting_date,
			          COALESCE(NULLIF(je.user_remark, ''), je.remark, je.name) AS description,
			          ROUND(COALESCE(SUM(jea.debit - jea.credit), 0), 2) AS net_impact
			   FROM `tabJournal Entry` je
			   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			   WHERE je.company = %s AND je.docstatus = 1
			     AND je.posting_date > %s AND je.posting_date <= %s
			     AND jea.account IN %s
			   GROUP BY je.name, je.posting_date, description
			   HAVING ABS(net_impact) >= 0.01
			   ORDER BY je.posting_date ASC""",
			(company, today_str, end_str, tuple(liquid_accounts)),
			as_dict=True,
		)
		for j in future_jes:
			events.append({
				"date": str(j.posting_date),
				"title": (j.description or j.name)[:120],
				"source": "Scheduled",
				"amount": round(flt(j.net_impact), 2),
				"sort_priority": 1,
			})

	# 2. Active Family Recurring Rules (liquid impact check + day_of_month / max_occurrences)
	rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1},
		fields=[
			"name", "rule_name", "tx_type", "family_tx_type", "amount", "from_account", "to_account",
			"frequency", "repeat_interval", "day_of_month", "max_occurrences", "repetitions_done",
			"start_date", "end_date", "next_run_date",
		],
		ignore_permissions=True,
	)
	cc_accounts = set(
		frappe.db.sql_list(
			"""SELECT name FROM `tabAccount`
			   WHERE company = %s AND is_group = 0
			     AND (account_type = 'Credit Card' OR parent_account LIKE 'Credit Cards%%')""",
			(company,),
		)
	)
	for r in rules:
		from_liq = r.from_account in liquid_accounts
		to_liq = (r.to_account in liquid_accounts) if r.to_account else False
		is_cc_expense = (r.tx_type or "") == "Expense" and (r.from_account in cc_accounts)
		if from_liq and to_liq:
			continue
		if not from_liq and not to_liq and not is_cc_expense:
			continue
		is_family_inflow = (
			(r.tx_type or "") == "Family"
			and (r.family_tx_type or "") in ("Settlement Received", "Refund on Behalf")
		)
		if to_liq or (from_liq and is_family_inflow):
			impact = round(flt(r.amount), 2)
		else:
			impact = round(-flt(r.amount), 2)
		if abs(impact) < 0.01:
			continue

		cur = getdate(r.next_run_date or r.start_date or today_d)
		anchor_day = getdate(r.start_date).day if r.start_date else None
		done = cint(r.repetitions_done)
		max_occ = cint(r.max_occurrences)
		rule_end = getdate(r.end_date) if r.end_date else None

		# Include overdue / due-today unposted occurrences clamped to today_str
		guard = 0
		while cur <= end_d and guard < 4000:
			guard += 1
			if rule_end and cur > rule_end:
				break
			if max_occ > 0 and done >= max_occ:
				break
			eff_date_str = today_str if cur < today_d else str(cur)
			due_tag = " [Overdue]" if cur < today_d else ""
			events.append({
				"date": eff_date_str,
				"title": f"{r.rule_name or r.name} ({r.frequency}){due_tag}",
				"source": "Recurring",
				"amount": impact,
				"sort_priority": 2,
			})
			done += 1
			cur = advance_run_date(cur, r.frequency, interval=r.repeat_interval, day_of_month=r.day_of_month, anchor_day=anchor_day)

	# 3. Open Planned Transactions (Planned / Pending / Overdue)
	planned_txs = frappe.get_all(
		"Planned Transaction",
		filters={"company": company, "status": ["in", ["Planned", "Pending", "Overdue"]]},
		fields=["name", "title", "transaction_type", "due_date", "amount", "target_account", "preferred_payment_account"],
		order_by="due_date asc",
		ignore_permissions=True,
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
			if not liquid_accounts or tgt_acc in liquid_accounts or pay_acc in liquid_accounts:
				impact = amt
		elif tx_tp == "Expense":
			if not liquid_accounts or not pay_acc or pay_acc in liquid_accounts or pay_acc in cc_accounts or tgt_acc in liquid_accounts:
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
		if due_d > end_d:
			continue
		eff_date_str = today_str if due_d < today_d else str(due_d)
		due_tag = " [Overdue]" if due_d < today_d else ""
		events.append({
			"date": eff_date_str,
			"title": f"{pt.title or pt.name}{due_tag}"[:120],
			"source": "Planned",
			"amount": round(impact, 2),
			"sort_priority": 1,
		})

	# 4. Active Lease Agreements (skip synthetic rent inflow only if an active Income recurring rule references this property/lease)
	income_rules_meta = [
		(str(r.rule_name or "").lower(), str(r.name or "").lower())
		for r in rules
		if (r.tx_type or "") == "Income"
	]
	leases = frappe.get_all(
		"Lease Agreement",
		filters={"owner_company": company, "status": "Active"},
		fields=["name", "property", "tenant", "monthly_rent", "start_date", "end_date"],
		ignore_permissions=True,
	)
	for l in leases:
		rent = flt(l.monthly_rent)
		if rent <= 0:
			continue
		prop_low = str(l.property or "").strip().lower()
		lease_low = str(l.name or "").strip().lower()
		already_in_recurring = any(
			(lease_low and (lease_low in rname or lease_low == rid))
			or ("rent" in rname and prop_low and prop_low in rname)
			for rname, rid in income_rules_meta
		)
		if already_in_recurring:
			continue
		l_start = getdate(l.start_date) if l.start_date else today_d
		l_end = getdate(l.end_date) if l.end_date else end_d
		m_cur = date(today_d.year, today_d.month, min(5, 28))
		if m_cur <= today_d:
			m_cur = add_months(m_cur, 1)
		while m_cur <= end_d and m_cur <= l_end:
			if m_cur >= l_start:
				events.append({
					"date": str(m_cur),
					"title": f"Rent: {l.property} ({l.tenant})",
					"source": "Lease",
					"amount": round(rent, 2),
					"sort_priority": 2,
				})
			m_cur = add_months(m_cur, 1)

	# 5. Optional Assumed Monthly Expenditure (with annual inflation %)
	if monthly_exp > 0:
		m_year, m_month = today_d.year, today_d.month
		while True:
			last_day = calendar.monthrange(m_year, m_month)[1]
			occ_d = datetime.date(m_year, m_month, last_day)
			if occ_d > end_d:
				break
			if occ_d > today_d:
				yrs_elapsed = (occ_d - today_d).days / 365.25
				adj_exp = round(monthly_exp * ((1.0 + infl_rate / 100.0) ** yrs_elapsed), 2)
				events.append({
					"date": str(occ_d),
					"title": "Assumed Monthly Expenditure",
					"source": "Budget",
					"amount": -adj_exp,
					"sort_priority": 3,
				})
			m_month += 1
			if m_month > 12:
				m_month = 1
				m_year += 1

	events.sort(key=lambda e: (e["date"], e["sort_priority"], e["title"]))
	return {
		"from_date": today_str,
		"to_date": end_str,
		"opening_balance": round(opening_bal, 2),
		"events": events,
	}


def _forecast_only_key(company):
	return f"family_forecast_only_rules::{company}"


@frappe.whitelist()
def get_forecast_only_rules():
	"""Return list of rule names marked Forecast-Only (excluded from auto-posting, kept in Cash Flow)."""
	import json
	company, can_write = _resolve_portal_company()
	raw = frappe.db.get_default(_forecast_only_key(company)) or "[]"
	try:
		items = json.loads(raw) if isinstance(raw, str) else []
	except Exception:
		items = []
	return {"ok": True, "can_write": can_write, "rules": sorted(set(items))}


@frappe.whitelist(methods=["POST"])
def toggle_forecast_only_rule(rule_name, forecast_only=1):
	"""Toggle whether a Family Recurring Rule is Forecast-Only (no ledger auto-post)."""
	import json
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not frappe.db.exists("Family Recurring Rule", {"name": rule_name, "company": company}):
		frappe.throw(_("Recurring rule not found."), frappe.DoesNotExistError)

	def _updater(cur):
		s = set(cur) if isinstance(cur, list) else set()
		if cint(forecast_only):
			s.add(str(rule_name))
		else:
			s.discard(str(rule_name))
		return sorted(s)

	updated = _locked_update_default_json(_forecast_only_key(company), _updater, default=[])
	return {"ok": True, "rule_name": rule_name, "forecast_only": bool(cint(forecast_only)), "rules": updated}


def _predict_excl_key(company):
	return f"family_predict_exclusions::{company}"


def _read_predict_exclusions(company):
	import json
	raw = frappe.db.get_default(_predict_excl_key(company)) or "{}"
	try:
		d = json.loads(raw)
		return {
			"accounts": set(d.get("accounts") or []),
			"vouchers": set(d.get("vouchers") or []),
			"rules": set(d.get("rules") or []),
		}
	except Exception:
		return {"accounts": set(), "vouchers": set(), "rules": set()}


def _write_predict_exclusions(company, excl):
	import json
	payload = {
		"accounts": sorted(excl["accounts"])[:500],
		"vouchers": sorted(excl["vouchers"])[:1000],
		"rules": sorted(excl.get("rules") or set())[:200],
	}
	frappe.db.set_default(_predict_excl_key(company), json.dumps(payload))


@frappe.whitelist(methods=["POST"])
def toggle_predict_exclusion(kind, ref_id, excluded=1, reset=0):
	"""Include/exclude a category account, one-off voucher, or recurring rule from Auto-Predict, and return updated prediction."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if cint(reset):
		_write_predict_exclusions(company, {"accounts": set(), "vouchers": set(), "rules": set()})
		return predict_monthly_expense(6)
	kind = str(kind or "").strip()
	ref_id = str(ref_id or "").strip()
	if kind not in ("account", "voucher", "rule") or not ref_id:
		frappe.throw(_("Invalid exclusion parameters."))
	bucket = {"account": "accounts", "voucher": "vouchers", "rule": "rules"}[kind]
	limits = {"accounts": 500, "vouchers": 1000, "rules": 200}

	def _updater(cur):
		d = cur if isinstance(cur, dict) else {}
		for k in ("accounts", "vouchers", "rules"):
			d[k] = list(d.get(k) or [])
		s = set(d[bucket])
		if cint(excluded):
			s.add(ref_id)
		else:
			s.discard(ref_id)
		d[bucket] = sorted(s)[:limits[bucket]]
		return d

	_locked_update_default_json(
		_predict_excl_key(company),
		_updater,
		default={"accounts": [], "vouchers": [], "rules": []},
	)
	return predict_monthly_expense(6)


@frappe.whitelist()
def predict_monthly_expense(months=6):
	"""Predict typical monthly non-recurring expense from historical completed-month Expense GL trends, supporting category & one-off voucher exclusions."""
	company, can_write = _resolve_portal_company()
	m_count = max(2, min(12, cint(months or 6)))
	today_d = getdate(today())
	# Exclude current partial month so averages aren't artificially low
	cur_month_start = date(today_d.year, today_d.month, 1)
	start_dt = add_months(cur_month_start, -m_count)

	excl = _read_predict_exclusions(company)
	excl_accts = excl["accounts"]
	excl_vouchers = excl["vouchers"]
	excl_rules = excl["rules"]

	gl_rows = frappe.db.sql(
		"""SELECT gle.posting_date,
		          DATE_FORMAT(gle.posting_date, '%%Y-%%m') AS ym,
		          gle.voucher_no AS voucher,
		          gle.account,
		          acc.account_name,
		          COALESCE(NULLIF(je.user_remark, ''), gle.remarks, '') AS remark,
		          ROUND(gle.debit - gle.credit, 2) AS amount
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   LEFT JOIN `tabJournal Entry` je ON gle.voucher_type = 'Journal Entry' AND je.name = gle.voucher_no
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND gle.voucher_type != 'Period Closing Voucher'
		     AND acc.root_type = 'Expense'
		     AND gle.posting_date >= %s AND gle.posting_date < %s
		   ORDER BY gle.posting_date DESC""",
		(company, str(start_dt), str(cur_month_start)),
		as_dict=True,
	)

	if not gl_rows:
		return {
			"ok": True,
			"can_write": can_write,
			"months_analyzed": 0,
			"monthly_series": [],
			"avg_monthly": 0.0,
			"median_monthly": 0.0,
			"unfiltered_median": 0.0,
			"weighted_recent": 0.0,
			"recurring_monthly_exp": 0.0,
			"recommended": 0.0,
			"raw_recommended": 0.0,
			"excluded_total": 0.0,
			"excluded_accounts_count": len(excl_accts),
			"excluded_vouchers_count": len(excl_vouchers),
			"categories": [],
		}

	raw_by_month = {}
	filt_by_month = {}
	cats = {}
	excluded_total = 0.0

	for r in gl_rows:
		amt = flt(r.amount)
		if amt == 0:
			continue
		ym = r.ym
		raw_by_month[ym] = raw_by_month.get(ym, 0.0) + amt

		acct_excl = r.account in excl_accts
		vch_excl = r.voucher in excl_vouchers
		is_excl = acct_excl or vch_excl
		if is_excl:
			excluded_total += amt
		else:
			filt_by_month[ym] = filt_by_month.get(ym, 0.0) + amt

		c = cats.setdefault(r.account, {
			"account": r.account,
			"account_name": r.account_name or r.account,
			"total": 0.0,
			"included_total": 0.0,
			"count": 0,
			"excluded": acct_excl,
			"txs": [],
		})
		c["total"] += amt
		if not is_excl:
			c["included_total"] += amt
		c["count"] += 1
		c["txs"].append({
			"voucher": r.voucher,
			"date": str(r.posting_date),
			"remark": (r.remark or "")[:90],
			"amount": round(amt, 2),
			"excluded": vch_excl,
			"account_excluded": acct_excl,
		})

	def _median(vals):
		if not vals:
			return 0.0
		sv = sorted(vals)
		mid = len(sv) // 2
		return sv[mid] if len(sv) % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0

	# Preserve all months that had raw expense activity (so fully-excluded months stay visible as 0 or positive)
	all_months = sorted(raw_by_month.keys())
	raw_totals = [max(0.0, raw_by_month[m]) for m in all_months]
	filt_totals = [max(0.0, filt_by_month.get(m, 0.0)) for m in all_months]
	monthly_series = [{"month": m, "total": round(max(0.0, filt_by_month.get(m, 0.0)), 2), "raw_total": round(max(0.0, raw_by_month[m]), 2)} for m in all_months]

	avg_monthly = round(sum(filt_totals) / len(filt_totals), 2) if filt_totals else 0.0
	median_monthly = round(_median(filt_totals), 2)
	unfiltered_median = round(_median(raw_totals), 2)
	weights = list(range(1, len(filt_totals) + 1))
	weighted_recent = round(sum(v * w for v, w in zip(filt_totals, weights)) / sum(weights), 2) if filt_totals else 0.0

	# Subtract monthly equivalent of included active liquid recurring expense rules to prevent double-counting.
	# Rules whose target expense account is already excluded, or that don't hit a liquid Bank/Cash account
	# (and therefore aren't emitted by build_liquid_cashflow_events), must NOT be subtracted.
	liquid_accounts = {
		a.name for a in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Bank", "Cash"]]},
			fields=["name", "account_name"],
		)
		if not _is_clearing_account_name(a.account_name)
	}
	rec_rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1, "tx_type": "Expense"},
		fields=["name", "rule_name", "amount", "frequency", "repeat_interval", "from_account", "to_account", "start_date", "max_occurrences"],
		ignore_permissions=True,
	)
	n_months = max(1, len(all_months))
	cat_mo_avg = {acc: max(0.0, flt(c.get("included_total")) / n_months) for acc, c in cats.items()}
	today_d_pred = getdate(today())
	rec_monthly = 0.0
	rec_rules_list = []
	for rr in rec_rules:
		amt = flt(rr.amount)
		iv = max(1, cint(rr.repeat_interval or 1))
		f = str(rr.frequency or "Monthly").strip().lower()
		if f == "daily":
			mo_eq = (amt * 30.0) / iv
		elif f == "weekly":
			mo_eq = (amt * 4.33) / iv
		elif f == "bi-weekly":
			mo_eq = (amt * 2.16) / iv
		elif f == "quarterly":
			mo_eq = amt / (3.0 * iv)
		elif f == "yearly":
			mo_eq = amt / (12.0 * iv)
		else:
			mo_eq = amt / iv
		user_excl = rr.name in excl_rules
		acct_excl = bool(rr.to_account and rr.to_account in excl_accts)
		from_liq = rr.from_account in liquid_accounts
		to_liq = bool(rr.to_account and rr.to_account in liquid_accounts)
		non_liquid = not (from_liq or to_liq)
		is_future = bool(rr.start_date and getdate(rr.start_date) > today_d_pred)
		is_onetime = cint(rr.max_occurrences or 0) == 1
		skip_reason = ""
		if acct_excl:
			skip_reason = "category excluded"
		elif non_liquid:
			skip_reason = "non-liquid"
		elif is_future:
			skip_reason = "future rule"
		elif is_onetime:
			skip_reason = "one-time rule"
		is_r_excl = user_excl or acct_excl or non_liquid or is_future or is_onetime
		if not is_r_excl:
			# Never subtract more than the category's actual monthly average in the analyzed window
			cap = cat_mo_avg.get(rr.to_account, 0.0) if rr.to_account else mo_eq
			ded_amt = min(mo_eq, cap)
			if ded_amt <= 0.01:
				skip_reason = "not in analyzed months"
			rec_monthly += ded_amt
		rec_rules_list.append({
			"name": rr.name,
			"rule_name": rr.rule_name or rr.name,
			"frequency": rr.frequency,
			"amount": round(amt, 2),
			"monthly_equiv": round(mo_eq, 2),
			"excluded": is_r_excl,
			"user_excluded": user_excl,
			"account_excluded": acct_excl,
			"non_liquid": non_liquid,
			"skip_reason": skip_reason,
		})
	rec_monthly = round(rec_monthly, 2)
	rec_rules_list.sort(key=lambda x: -x["monthly_equiv"])

	cat_list = []
	for c in cats.values():
		# Sort transactions largest-first so one-off spikes surface at the top!
		c_txs = sorted(c["txs"], key=lambda x: -abs(x["amount"]))[:30]
		cat_list.append({
			"account": c["account"],
			"account_name": c["account_name"],
			"total": round(c["total"], 2),
			"included_total": round(c["included_total"], 2),
			"count": c["count"],
			"excluded": c["excluded"],
			"txs": c_txs,
		})
	cat_list.sort(key=lambda x: -abs(x["total"]))

	raw_rec = round(median_monthly, 0)
	net_rec = round(max(0.0, median_monthly - rec_monthly), 0)
	return {
		"ok": True,
		"can_write": can_write,
		"months_analyzed": len(all_months),
		"monthly_series": monthly_series,
		"avg_monthly": avg_monthly,
		"median_monthly": median_monthly,
		"unfiltered_median": unfiltered_median,
		"weighted_recent": weighted_recent,
		"recurring_monthly_exp": rec_monthly,
		"raw_recommended": raw_rec,
		"recommended": net_rec,
		"excluded_total": round(excluded_total, 2),
		"excluded_accounts_count": len(excl_accts),
		"excluded_vouchers_count": len(excl_vouchers),
		"excluded_rules_count": len(excl_rules),
		"recurring_rules": rec_rules_list,
		"categories": cat_list,
	}


@frappe.whitelist()
def get_cashflow_forecast(days=60, monthly_expense=0):
	"""Project daily liquid balance across 30/60/90 days using the shared cash flow event builder."""
	company, _can_write = _resolve_portal_company()
	horizon = max(7, min(120, cint(days or 60)))
	m_exp = abs(flt(monthly_expense or 0))
	start_dt = getdate(today())
	end_dt = add_days(start_dt, horizon)

	built = build_liquid_cashflow_events(company, end_dt, monthly_expense=m_exp)
	starting_balance = built["opening_balance"]
	events = [
		{
			"date": e["date"],
			"title": e["title"],
			"source": e["source"],
			"kind": "inflow" if e["amount"] > 0 else "outflow",
			"amount": e["amount"],
		}
		for e in built["events"]
	]

	by_date = {}
	for ev in events:
		by_date[ev["date"]] = round(by_date.get(ev["date"], 0.0) + ev["amount"], 2)

	series = []
	bal = starting_balance
	min_bal = starting_balance
	min_bal_date = str(start_dt)
	for i in range(horizon + 1):
		d = add_days(start_dt, i)
		ds = str(d)
		delta = by_date.get(ds, 0.0)
		bal = round(bal + delta, 2)
		if bal < min_bal:
			min_bal = bal
			min_bal_date = ds
		series.append({"date": ds, "balance": bal, "delta": delta})

	total_in = round(sum(e["amount"] for e in events if e["amount"] > 0), 2)
	total_out = round(sum(abs(e["amount"]) for e in events if e["amount"] < 0), 2)
	return {
		"ok": True,
		"horizon": horizon,
		"starting_balance": starting_balance,
		"ending_balance": bal,
		"min_balance": min_bal,
		"min_balance_date": min_bal_date,
		"total_inflows": total_in,
		"total_outflows": total_out,
		"monthly_expense": round(m_exp, 2),
		"series": series,
		"events": events,
	}


# ---------- 4. Merchant Normalization & Recurring Price-Hike Detector ----------
_KNOWN_MERCHANTS = [
	(r"\bSWIGGY\b", "Swiggy"),
	(r"\bZOMATO\b", "Zomato"),
	(r"\bBLINKIT\b", "Blinkit"),
	(r"\bZEPTO\b", "Zepto"),
	(r"\bBIGBASKET\b|\bBBDAILY\b", "BigBasket"),
	(r"\bAMAZON\b|\bAMZN\b", "Amazon"),
	(r"\bFLIPKART\b", "Flipkart"),
	(r"\bMYNTRA\b", "Myntra"),
	(r"\bUBER\b", "Uber"),
	(r"\bOLA\b", "Ola"),
	(r"\bRAPIDO\b", "Rapido"),
	(r"\bJIO\s*FIBER\b|\bJIOFIBER\b", "JioFiber"),
	(r"\bAIRTEL\b", "Airtel"),
	(r"\bJIO\b", "Jio"),
	(r"\bACT\s*FIBER\b", "ACT Fibernet"),
	(r"\bNETFLIX\b", "Netflix"),
	(r"\bHOTSTAR\b|\bDISNEY\b", "JioHotstar"),
	(r"\bSPOTIFY\b", "Spotify"),
	(r"\bYOUTUBE\b", "YouTube"),
	(r"\bTNEB\b|\bTANGEDCO\b", "TNEB"),
	(r"\bCMWSSB\b", "CMWSSB Water"),
	(r"\bGYFTR\b", "GyFTR"),
	(r"\bAPOLLO\b", "Apollo Pharmacy"),
	(r"\bMEDPLUS\b", "MedPlus"),
	(r"\bDMART\b", "DMart"),
	(r"\bHPCL\b|\bIOCL\b|\bBPCL\b|\bPETROL\b", "Fuel Station"),
]


def normalize_merchant(raw):
	"""Clean messy Indian UPI/IMPS/NEFT/card descriptions into a readable merchant label."""
	txt = str(raw or "").strip()
	if not txt:
		return "Unspecified"
	upper = txt.upper()
	for pat, label in _KNOWN_MERCHANTS:
		if re.search(pat, upper):
			return label

	# Strip common banking prefixes and UPI handles
	cleaned = re.sub(r"^(UPI|IMPS|NEFT|RTGS|POS|ECOM|CARD|BIL|ACH|NACH|WDL|DEP)[-/\s:]*", "", txt, flags=re.I)
	cleaned = re.sub(r"\b\d{6,}\b", " ", cleaned)
	cleaned = re.sub(r"@\w+", " ", cleaned)
	cleaned = re.sub(r"\b(DR|CR|OKAXIS|OKHDFCBANK|OKICICI|OKSBI|YBL|IBL|AXL|PAYTM)\b", " ", cleaned, flags=re.I)
	cleaned = re.split(r"[/|]", cleaned)[0]
	cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_.,:")
	if len(cleaned) < 2:
		return txt[:30].strip()
	return cleaned[:32].title() if cleaned.isupper() or cleaned.islower() else cleaned[:32]


@frappe.whitelist()
def get_merchant_insights(months=6):
	"""Aggregate normalized top merchants and detect recurring bill/subscription price hikes."""
	company, _can_write = _resolve_portal_company()
	m_count = max(1, min(24, cint(months or 6)))
	since_dt = str(add_months(getdate(today()), -m_count))

	rows = frappe.db.sql(
		"""SELECT je.name, je.posting_date, COALESCE(je.user_remark, '') AS remark,
		          SUM(jea.debit - jea.credit) AS amount,
		          MIN(acc.account_name) AS account_name
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   INNER JOIN `tabAccount` acc ON acc.name = jea.account
		   WHERE je.company = %s AND je.docstatus = 1
		     AND je.posting_date >= %s
		     AND acc.root_type = 'Expense'
		   GROUP BY je.name, je.posting_date, je.user_remark
		   HAVING ABS(SUM(jea.debit - jea.credit)) >= 0.01
		   ORDER BY je.posting_date DESC
		   LIMIT 3000""",
		(company, since_dt),
		as_dict=True,
	)

	merchants = {}
	for r in rows:
		name = normalize_merchant(r.remark or r.account_name)
		amt = flt(r.amount)
		if abs(amt) < 0.01:
			continue
		m = merchants.setdefault(name, {
			"merchant": name,
			"total": 0.0,
			"count": 0,
			"last_date": str(r.posting_date),
			"last_account": r.account_name or "",
			"txs": [],
		})
		m["total"] += amt
		if amt > 0:
			m["count"] += 1
			m["txs"].append({"date": str(r.posting_date), "amount": amt})

	top_list = []
	hikes = []
	for m in merchants.values():
		txs = sorted(m["txs"], key=lambda x: x["date"])
		distinct_months = {t["date"][:7] for t in txs}
		gross_total = sum(t["amount"] for t in txs)
		avg_amt = gross_total / m["count"] if m["count"] else 0.0
		top_list.append({
			"merchant": m["merchant"],
			"total": round(m["total"], 2),
			"count": m["count"],
			"avg_amount": round(avg_amt, 2),
			"last_date": m["last_date"],
			"last_amount": round(txs[-1]["amount"], 2) if txs else 0.0,
			"last_account": m["last_account"],
		})
		# Price-hike detector: >=3 entries across >=2 distinct months, latest >= prior_avg * 1.10 and +>=50
		if len(txs) >= 3 and len(distinct_months) >= 2:
			prev_txs = txs[:-1]
			prev_avg = sum(t["amount"] for t in prev_txs) / len(prev_txs)
			latest = txs[-1]["amount"]
			diff = latest - prev_avg
			if prev_avg > 0 and diff >= 50 and latest >= prev_avg * 1.10:
				hikes.append({
					"merchant": m["merchant"],
					"prev_avg": round(prev_avg, 2),
					"latest_amount": round(latest, 2),
					"latest_date": txs[-1]["date"],
					"pct_change": round((diff / prev_avg) * 100, 1),
					"count": len(txs),
				})

	top_list.sort(key=lambda x: -x["total"])
	hikes.sort(key=lambda x: -x["pct_change"])
	return {
		"ok": True,
		"months": m_count,
		"top_merchants": top_list[:25],
		"price_hikes": hikes[:15],
		"total_expense": round(sum(x["total"] for x in top_list), 2),
	}
