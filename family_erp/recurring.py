# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import calendar
import datetime
import frappe
from frappe.utils import add_days, add_months, add_years, cint, flt, getdate, today
from family_erp.utils.tags import apply_tags_to_doc


def _clamp_day(dt, day_of_month):
	if not day_of_month or cint(day_of_month) <= 0:
		return dt
	d = getdate(dt)
	max_day = calendar.monthrange(d.year, d.month)[1]
	return datetime.date(d.year, d.month, min(cint(day_of_month), max_day))


def advance_run_date(current_date, frequency, interval=1, day_of_month=None):
	d = getdate(current_date)
	step = max(cint(interval or 1), 1)
	if frequency == "Daily":
		return add_days(d, step)
	if frequency == "Weekly":
		return add_days(d, 7 * step)
	if frequency == "Monthly":
		return _clamp_day(add_months(d, step), day_of_month)
	if frequency == "Yearly":
		return _clamp_day(add_years(d, step), day_of_month)
	frappe.throw(f"Unsupported recurring frequency: {frequency}")


def _apply_tags(je_name, tags_raw):
	apply_tags_to_doc("Journal Entry", je_name, tags_raw)


def _should_deactivate(rule, next_date):
	if rule.end_date and getdate(next_date) > getdate(rule.end_date):
		return True
	if cint(rule.max_occurrences) > 0 and cint(rule.repetitions_done) >= cint(rule.max_occurrences):
		return True
	return False


def preview_rule_schedule(rule, count=5):
	"""Dry-run simulator: computes upcoming dates and target transaction info without posting."""
	count = min(max(cint(count) or 5, 1), 12)
	dates = []
	cur = getdate(rule.next_run_date or rule.start_date or today())
	done = cint(rule.repetitions_done)
	max_occ = cint(rule.max_occurrences)
	interval = max(cint(rule.repeat_interval or 1), 1)
	dom = cint(rule.day_of_month) or None

	for _ in range(count):
		if rule.end_date and cur > getdate(rule.end_date):
			break
		if max_occ > 0 and done >= max_occ:
			break
		dates.append(str(cur))
		done += 1
		cur = advance_run_date(cur, rule.frequency, interval=interval, day_of_month=dom)

	target_doctype = "Journal Entry"
	if rule.tx_type == "Family":
		target_doctype = "Family Transaction"
	elif rule.tx_type == "Expense" and rule.to_account:
		if frappe.db.get_value("Account", rule.to_account, "root_type") == "Expense":
			target_doctype = "Quick Expense"

	return {
		"rule": rule.name,
		"rule_name": rule.rule_name,
		"target_doctype": target_doctype,
		"tx_type": rule.tx_type,
		"amount": flt(rule.amount),
		"from_account": rule.from_account,
		"to_account": rule.to_account or "",
		"family_company": rule.family_company or "",
		"upcoming_dates": dates,
		"remaining_repetitions": (max_occ - cint(rule.repetitions_done)) if max_occ > 0 else None,
	}


def execute_recurring_rule(rule, posting_date=None):
	"""Creates and submits the target transaction for a Family Recurring Rule."""
	post_date = str(getdate(posting_date or rule.next_run_date or today()))
	amt = flt(rule.amount)
	description = (rule.description or rule.rule_name or "").strip()

	if rule.tx_type == "Family":
		ft = frappe.new_doc("Family Transaction")
		ft.posting_date = post_date
		ft.transaction_type = rule.family_tx_type or "Expense Paid on Behalf"
		ft.primary_company = rule.company
		ft.funding_account = rule.from_account
		ft.family_company = rule.family_company
		if rule.to_account:
			ft.counterparty_account = rule.to_account
		ft.amount = amt
		ft.description = description or rule.rule_name
		ft.flags.ignore_permissions = True
		ft.insert()
		ft.submit()
		_apply_tags(ft.primary_journal_entry, rule.tags)
		return "Family Transaction", ft.name

	to_root_type = frappe.db.get_value("Account", rule.to_account, "root_type")
	if rule.tx_type == "Expense" and to_root_type == "Expense":
		qe = frappe.new_doc("Quick Expense")
		qe.posting_date = post_date
		qe.company = rule.company
		qe.paid_from = rule.from_account
		qe.expense_account = rule.to_account
		qe.amount = amt
		qe.description = description or rule.to_account
		qe.flags.ignore_permissions = True
		qe.insert()
		qe.submit()
		_apply_tags(qe.journal_entry, rule.tags)
		return "Quick Expense", qe.name

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = rule.company
	je.posting_date = post_date
	je.user_remark = description or f"{rule.tx_type}: {rule.from_account} -> {rule.to_account}"
	je.append(
		"accounts",
		{
			"account": rule.to_account,
			"debit_in_account_currency": amt,
			"credit_in_account_currency": 0,
		},
	)
	je.append(
		"accounts",
		{
			"account": rule.from_account,
			"debit_in_account_currency": 0,
			"credit_in_account_currency": amt,
		},
	)
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	_apply_tags(je.name, rule.tags)
	return "Journal Entry", je.name


def run_daily_recurring_transactions(target_date=None):
	"""Scheduler entry point: executes active Family Recurring Rules due on or before target_date."""
	run_date = getdate(target_date or today())
	due_rules = frappe.get_all(
		"Family Recurring Rule",
		filters={"is_active": 1, "next_run_date": ["<=", str(run_date)]},
		pluck="name",
		order_by="next_run_date asc, creation asc",
	)

	for name in due_rules:
		locked = frappe.db.sql(
			"""SELECT name, is_active, next_run_date
			   FROM `tabFamily Recurring Rule`
			   WHERE name = %s FOR UPDATE""",
			(name,),
			as_dict=True,
		)
		if not locked or not cint(locked[0].is_active):
			continue
		if not locked[0].next_run_date or getdate(locked[0].next_run_date) > run_date:
			continue

		rule = frappe.get_doc("Family Recurring Rule", name)
		if _should_deactivate(rule, rule.next_run_date):
			rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		# Forecast-Only rules drive Cash Flow / Fund Flow without auto-posting duplicate JEs
		try:
			import json
			fo_raw = frappe.db.get_default(f"family_forecast_only_rules::{rule.company}") or "[]"
			fo_set = set(json.loads(fo_raw)) if isinstance(fo_raw, str) else set()
		except Exception:
			fo_set = set()
		if rule.name in fo_set:
			next_date = advance_run_date(
				rule.next_run_date,
				rule.frequency,
				interval=rule.repeat_interval,
				day_of_month=rule.day_of_month,
			)
			rule.next_run_date = next_date
			rule.repetitions_done = cint(rule.repetitions_done) + 1
			if _should_deactivate(rule, next_date):
				rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		try:
			created_doctype, created_name = execute_recurring_rule(rule, posting_date=rule.next_run_date)
			next_date = advance_run_date(
				rule.next_run_date,
				rule.frequency,
				interval=rule.repeat_interval,
				day_of_month=rule.day_of_month,
			)
			rule.last_run_date = rule.next_run_date
			rule.next_run_date = next_date
			rule.last_created_doctype = created_doctype
			rule.last_created_docname = created_name
			rule.repetitions_done = cint(rule.repetitions_done) + 1
			if _should_deactivate(rule, next_date):
				rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=f"Family Recurring Rule {name} failed",
				message=frappe.get_traceback(),
			)
