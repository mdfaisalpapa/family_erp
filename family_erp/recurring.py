# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import add_days, add_months, add_years, flt, getdate, today


def advance_run_date(current_date, frequency):
	d = getdate(current_date)
	if frequency == "Daily":
		return add_days(d, 1)
	if frequency == "Weekly":
		return add_days(d, 7)
	if frequency == "Monthly":
		return add_months(d, 1)
	if frequency == "Yearly":
		return add_years(d, 1)
	frappe.throw(f"Unsupported recurring frequency: {frequency}")


def _apply_tags(je_name, tags_raw):
	if not je_name or not tags_raw:
		return
	tagger = DocTags("Journal Entry")
	for tag in [t.strip() for t in tags_raw.split(",") if t.strip()]:
		tagger.add(je_name, tag)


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
		rule = frappe.get_doc("Family Recurring Rule", name)
		if rule.end_date and getdate(rule.next_run_date) > getdate(rule.end_date):
			rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
			continue

		try:
			created_doctype, created_name = execute_recurring_rule(rule, posting_date=rule.next_run_date)
			next_date = advance_run_date(rule.next_run_date, rule.frequency)
			rule.last_run_date = rule.next_run_date
			rule.next_run_date = next_date
			rule.last_created_doctype = created_doctype
			rule.last_created_docname = created_name
			if rule.end_date and getdate(next_date) > getdate(rule.end_date):
				rule.is_active = 0
			rule.save(ignore_permissions=True)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=f"Family Recurring Rule {name} failed",
				message=frappe.get_traceback(),
			)
