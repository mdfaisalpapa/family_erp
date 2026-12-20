# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Medium-batch planning & reconciliation APIs: BRS, Credit Card cycles, 30/60/90-day Cash Flow Forecast, and Merchant Normalization / Price-Hike Detector."""

import re
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, getdate, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company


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

	# Cleared balance (all submitted JEs where clearance_date <= to_dt)
	clr_raw = frappe.db.sql(
		"""SELECT COALESCE(SUM(jea.debit_in_account_currency - jea.credit_in_account_currency), 0) AS net
		   FROM `tabJournal Entry Account` jea
		   INNER JOIN `tabJournal Entry` je ON je.name = jea.parent
		   WHERE je.company = %s AND je.docstatus = 1 AND jea.account = %s
		     AND je.clearance_date IS NOT NULL AND je.clearance_date <= %s""",
		(company, account, to_dt),
		as_dict=True,
	)
	bank_balance = round(sign * flt(clr_raw[0].net if clr_raw else 0), 2)

	where = ["je.company = %s", "je.docstatus = 1", "jea.account = %s", "je.posting_date >= %s", "je.posting_date <= %s"]
	params = [company, account, from_dt, to_dt]
	if status == "uncleared":
		where.append("je.clearance_date IS NULL")
	elif status == "cleared":
		where.append("je.clearance_date IS NOT NULL")

	rows = frappe.db.sql(
		f"""SELECT je.name AS voucher_no, je.posting_date, je.clearance_date,
		           je.cheque_no, COALESCE(je.user_remark, '') AS description,
		           SUM(jea.debit_in_account_currency) AS debit,
		           SUM(jea.credit_in_account_currency) AS credit
		    FROM `tabJournal Entry` je
		    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		    WHERE {' AND '.join(where)}
		    GROUP BY je.name, je.posting_date, je.clearance_date, je.cheque_no, je.user_remark
		    ORDER BY je.posting_date DESC, je.creation DESC
		    LIMIT 300""",
		tuple(params),
		as_dict=True,
	)

	uncleared_in = 0.0
	uncleared_out = 0.0
	items = []
	for r in rows:
		net = round(sign * (flt(r.debit) - flt(r.credit)), 2)
		is_clr = bool(r.clearance_date)
		if not is_clr:
			if net >= 0:
				uncleared_in += net
			else:
				uncleared_out += abs(net)
		items.append({
			"voucher_no": r.voucher_no,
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
def set_je_clearance_date(voucher_no, clearance_date=None):
	"""Set or clear ERPNext Journal Entry.clearance_date for BRS reconciliation."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	je_company, docstatus = frappe.db.get_value("Journal Entry", voucher_no, ["company", "docstatus"]) or (None, None)
	if not je_company or je_company != company:
		frappe.throw(_("Journal Entry does not belong to your company."), frappe.PermissionError)
	if docstatus != 1:
		frappe.throw(_("Only submitted Journal Entries can be reconciled."))

	clr_val = str(clearance_date).strip() if clearance_date else None
	if clr_val:
		getdate(clr_val)  # validate format

	frappe.db.set_value("Journal Entry", voucher_no, "clearance_date", clr_val, update_modified=True)
	frappe.db.commit()
	return {"ok": True, "voucher_no": voucher_no, "clearance_date": clr_val or ""}


# ---------- 2. Credit Card Statement Cycle View ----------
@frappe.whitelist()
def get_credit_card_cycles():
	"""Return summary metrics for credit card liability accounts: balance owed, last statement, unbilled spend, 30d payments."""
	company, _can_write = _resolve_portal_company()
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
	for acc in accounts:
		bal_raw = frappe.db.sql(
			"""SELECT COALESCE(SUM(credit - debit), 0) AS owed
			   FROM `tabGL Entry`
			   WHERE company = %s AND account = %s AND is_cancelled = 0""",
			(company, acc.name),
			as_dict=True,
		)
		current_owed = round(flt(bal_raw[0].owed if bal_raw else 0), 2)

		last_log = frappe.db.sql(
			"""SELECT name, received_on, rows_parsed, rows_imported
			   FROM `tabEmail Statement Log`
			   WHERE company = %s AND target_account = %s AND status != 'Unmatched'
			   ORDER BY received_on DESC
			   LIMIT 1""",
			(company, acc.name),
			as_dict=True,
		)
		last_stmt_date = None
		if last_log:
			max_dt = frappe.db.sql(
				"""SELECT MAX(tx_date) AS mx FROM `tabStatement Staged Row` WHERE parent = %s""",
				(last_log[0].name,),
				as_dict=True,
			)
			last_stmt_date = str(max_dt[0].mx) if (max_dt and max_dt[0].mx) else str(last_log[0].received_on)[:10]

		unbilled_since = last_stmt_date or d30
		cyc = frappe.db.sql(
			"""SELECT COALESCE(SUM(credit), 0) AS spend, COALESCE(SUM(debit), 0) AS paid
			   FROM `tabGL Entry`
			   WHERE company = %s AND account = %s AND is_cancelled = 0 AND posting_date > %s""",
			(company, acc.name, unbilled_since),
			as_dict=True,
		)
		unbilled_spend = round(flt(cyc[0].spend if cyc else 0), 2)
		payments_since = round(flt(cyc[0].paid if cyc else 0), 2)

		m30 = frappe.db.sql(
			"""SELECT COALESCE(SUM(credit), 0) AS spend, COALESCE(SUM(debit), 0) AS paid
			   FROM `tabGL Entry`
			   WHERE company = %s AND account = %s AND is_cancelled = 0 AND posting_date >= %s""",
			(company, acc.name, d30),
			as_dict=True,
		)
		spend_30d = round(flt(m30[0].spend if m30 else 0), 2)
		paid_30d = round(flt(m30[0].paid if m30 else 0), 2)

		cards.append({
			"account": acc.name,
			"account_name": acc.account_name or acc.name,
			"current_owed": current_owed,
			"last_stmt_date": last_stmt_date or "",
			"unbilled_spend": unbilled_spend,
			"payments_since": payments_since,
			"spend_30d": spend_30d,
			"paid_30d": paid_30d,
		})

	return {
		"ok": True,
		"cards": cards,
		"total_owed": round(sum(c["current_owed"] for c in cards if c["current_owed"] > 0), 2),
	}


# ---------- 3. 30 / 60 / 90-day Cash Flow Forecast & Calendar ----------
def _step_date(dt, frequency, interval=1):
	iv = max(1, cint(interval or 1))
	f = str(frequency or "Monthly").strip().lower()
	if f == "daily":
		return add_days(dt, iv)
	if f == "weekly":
		return add_days(dt, 7 * iv)
	if f == "bi-weekly":
		return add_days(dt, 14 * iv)
	if f == "quarterly":
		return add_months(dt, 3 * iv)
	if f == "yearly":
		return add_months(dt, 12 * iv)
	return add_months(dt, iv)


@frappe.whitelist()
def get_cashflow_forecast(days=60):
	"""Project daily liquid balance across 30/60/90 days using recurring rules, planned tx, and active leases."""
	company, _can_write = _resolve_portal_company()
	horizon = max(7, min(120, cint(days or 60)))
	start_dt = getdate(today())
	end_dt = add_days(start_dt, horizon)

	# Starting liquid Bank + Cash balance
	liq = frappe.db.sql(
		"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0) AS bal
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` acc ON acc.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0""",
		(company,),
		as_dict=True,
	)
	starting_balance = round(flt(liq[0].bal if liq else 0), 2)

	events = []

	# 1) Recurring Rules
	rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"company": company, "is_active": 1},
		fields=["name", "rule_name", "tx_type", "amount", "frequency", "repeat_interval", "next_run_date", "start_date", "end_date"],
		ignore_permissions=True,
	)
	for r in rules:
		amt = flt(r.amount)
		if amt <= 0 or r.tx_type == "Transfer":
			continue
		cur = getdate(r.next_run_date or r.start_date or start_dt)
		rule_end = getdate(r.end_date) if r.end_date else end_dt
		safety = 0
		while cur < start_dt and safety < 60:
			cur = _step_date(cur, r.frequency, r.repeat_interval)
			safety += 1
		while cur <= end_dt and cur <= rule_end and safety < 120:
			delta = amt if r.tx_type == "Income" else -amt
			events.append({
				"date": str(cur),
				"title": r.rule_name or r.name,
				"source": "Recurring",
				"kind": "inflow" if delta > 0 else "outflow",
				"amount": round(delta, 2),
			})
			cur = _step_date(cur, r.frequency, r.repeat_interval)
			safety += 1

	# 2) Planned Transactions
	planned = frappe.get_all(
		"Planned Transaction",
		filters={
			"company": company,
			"status": ["in", ["Planned", "Pending", "Overdue"]],
			"due_date": ["between", [str(start_dt), str(end_dt)]],
		},
		fields=["name", "title", "transaction_type", "amount", "due_date"],
		ignore_permissions=True,
	)
	for p in planned:
		amt = flt(p.amount)
		if amt <= 0:
			continue
		delta = amt if p.transaction_type == "Income" else -amt
		events.append({
			"date": str(p.due_date),
			"title": p.title or p.name,
			"source": "Planned",
			"kind": "inflow" if delta > 0 else "outflow",
			"amount": round(delta, 2),
		})

	# 3) Active Lease Agreements (expected rent inflow on day 5 of each upcoming month)
	leases = frappe.get_all(
		"Lease Agreement",
		filters={"owner_company": company, "status": "Active"},
		fields=["name", "property", "tenant", "monthly_rent", "end_date"],
		ignore_permissions=True,
	)
	for l in leases:
		rent = flt(l.monthly_rent)
		if rent <= 0:
			continue
		l_end = getdate(l.end_date) if l.end_date else end_dt
		m_cur = date(start_dt.year, start_dt.month, min(5, 28))
		if m_cur < start_dt:
			m_cur = add_months(m_cur, 1)
		while m_cur <= end_dt and m_cur <= l_end:
			events.append({
				"date": str(m_cur),
				"title": f"Rent: {l.property} ({l.tenant})",
				"source": "Lease",
				"kind": "inflow",
				"amount": round(rent, 2),
			})
			m_cur = add_months(m_cur, 1)

	events.sort(key=lambda e: (e["date"], e["source"], e["title"]))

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
		          SUM(jea.debit_in_account_currency) AS amount,
		          MIN(acc.account_name) AS account_name
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   INNER JOIN `tabAccount` acc ON acc.name = jea.account
		   WHERE je.company = %s AND je.docstatus = 1
		     AND je.posting_date >= %s
		     AND acc.root_type = 'Expense'
		     AND jea.debit_in_account_currency > 0
		   GROUP BY je.name, je.posting_date, je.user_remark
		   ORDER BY je.posting_date DESC
		   LIMIT 3000""",
		(company, since_dt),
		as_dict=True,
	)

	merchants = {}
	for r in rows:
		name = normalize_merchant(r.remark or r.account_name)
		amt = flt(r.amount)
		if amt <= 0:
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
		m["count"] += 1
		m["txs"].append({"date": str(r.posting_date), "amount": amt})

	top_list = []
	hikes = []
	for m in merchants.values():
		txs = sorted(m["txs"], key=lambda x: x["date"])
		distinct_months = {t["date"][:7] for t in txs}
		avg_amt = m["total"] / m["count"] if m["count"] else 0.0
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
