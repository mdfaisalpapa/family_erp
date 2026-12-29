# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import calendar
import re
import frappe
from frappe import _
from frappe.utils import cint, flt, today

from family_erp.api.portal_common import (
	parse_json_dict as _parse_json_dict,
	resolve_portal_company as _resolve_portal_company,
)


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
	from family_erp.setup.tenant_permissions import get_property_accessible_companies

	portal_company, _can_write = _resolve_portal_company()
	allowed_prop_cos = get_property_accessible_companies()
	can_manage = has_cross_company_property_access()

	prop_filters = {}
	lease_filters = {}
	bill_filters = {}
	if not can_manage and portal_company:
		prop_filters["owner_company"] = portal_company
		lease_filters["owner_company"] = portal_company
		bill_filters["owner_company"] = portal_company
	elif company and str(company).strip():
		c_list = [c.strip() for c in str(company).split(",") if c.strip()]
		if allowed_prop_cos is not None:
			c_list = [c for c in c_list if c in allowed_prop_cos]
			if not c_list:
				return {"ok": True, "properties": [], "leases": [], "bills": [], "can_manage": can_manage}
		c_flt = c_list[0] if len(c_list) == 1 else ["in", c_list]
		prop_filters["owner_company"] = c_flt
		lease_filters["owner_company"] = c_flt
		bill_filters["owner_company"] = c_flt
	elif allowed_prop_cos is not None:
		c_flt = allowed_prop_cos[0] if len(allowed_prop_cos) == 1 else (["in", allowed_prop_cos] if allowed_prop_cos else portal_company)
		prop_filters["owner_company"] = c_flt
		lease_filters["owner_company"] = c_flt
		bill_filters["owner_company"] = c_flt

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
			"portion_label",
			"owner_company",
			"tenant",
			"status",
			"start_date",
			"end_date",
			"monthly_rent",
			"security_deposit",
			"eb_service_no",
			"eb_split_mode",
			"eb_share_pct",
			"eb_rate_per_unit",
			"water_charge_type",
			"fixed_water_charge",
		],
		order_by="status asc, creation desc",
		limit_page_length=200,
	)

	prop_names = [p["name"] for p in properties]
	eb_services_by_property = {}
	portions_by_property = {}
	if prop_names:
		for eb in frappe.get_all(
			"Property EB Service",
			filters={"parent": ["in", prop_names], "is_active": 1},
			fields=["parent", "service_no", "meter_label", "consumer_name"],
			order_by="idx asc",
			ignore_permissions=True,
		):
			eb_services_by_property.setdefault(eb.parent, []).append(eb)
		for pt in frappe.get_all(
			"Property Portion",
			filters={"parent": ["in", prop_names], "is_active": 1},
			fields=["parent", "portion_label", "portion_type", "eb_service_no", "eb_split_mode", "eb_share_pct"],
			order_by="idx asc",
			ignore_permissions=True,
		):
			portions_by_property.setdefault(pt.parent, []).append(pt)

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

	# Map latest EB current reading per lease from unbounded query (not the 150-row display slice)
	last_eb_by_lease = {}
	lease_names = [l["name"] for l in leases]
	if lease_names:
		eb_rows = frappe.db.sql(
			"""SELECT b.lease_agreement, b.eb_curr_reading
			   FROM `tabTenant Monthly Bill` b
			   INNER JOIN (
			     SELECT lease_agreement, MAX(CONCAT(billing_month, '|', posting_date, '|', creation)) AS max_k
			     FROM `tabTenant Monthly Bill`
			     WHERE docstatus != 2 AND lease_agreement IN %s AND COALESCE(eb_curr_reading, 0) > 0
			     GROUP BY lease_agreement
			   ) m ON m.lease_agreement = b.lease_agreement
			      AND CONCAT(b.billing_month, '|', b.posting_date, '|', b.creation) = m.max_k""",
			(tuple(lease_names),),
			as_dict=True,
		)
		for er in eb_rows:
			last_eb_by_lease[er.lease_agreement] = flt(er.eb_curr_reading)

	# Fetch live Sales Invoice status/outstanding for submitted bills
	si_names = list({b.sales_invoice for b in bills if b.sales_invoice})
	si_map = {}
	if si_names:
		for si in frappe.get_all(
			"Sales Invoice",
			filters={"name": ["in", si_names]},
			fields=["name", "status", "outstanding_amount", "docstatus"],
			ignore_permissions=True,
		):
			si_map[si.name] = si

	for l in leases:
		l["start_date"] = str(l["start_date"]) if l.get("start_date") else ""
		l["end_date"] = str(l["end_date"]) if l.get("end_date") else ""
		l["monthly_rent"] = flt(l.get("monthly_rent") or 0)
		l["security_deposit"] = flt(l.get("security_deposit") or 0)
		l["eb_share_pct"] = flt(l.get("eb_share_pct") or 0)
		l["eb_rate_per_unit"] = flt(l.get("eb_rate_per_unit") or 0)
		l["fixed_water_charge"] = flt(l.get("fixed_water_charge") or 0)
		l["last_eb_reading"] = last_eb_by_lease.get(l["name"], 0.0)

	for b in bills:
		b["posting_date"] = str(b["posting_date"]) if b.get("posting_date") else ""
		for fld in ("rent_amount", "eb_prev_reading", "eb_curr_reading", "eb_units", "eb_rate", "eb_amount", "water_amount", "other_charges", "total_amount"):
			b[fld] = flt(b.get(fld) or 0)
		si_info = si_map.get(b.sales_invoice) if b.sales_invoice else None
		b["invoice_status"] = si_info.status if si_info else ""
		b["outstanding_amount"] = flt(si_info.outstanding_amount) if si_info else 0.0

	target_month = (month or str(today())[:7]).strip()
	active_leases = [l for l in leases if l.get("status") == "Active"]
	month_summary_filters = {**bill_filters, "billing_month": target_month, "docstatus": ["!=", 2]}
	month_summary_bills = frappe.get_list(
		"Tenant Monthly Bill",
		filters=month_summary_filters,
		fields=["total_amount"],
		limit_page_length=0,
	)
	tenants = sorted({l.get("tenant") for l in leases if l.get("tenant")})
	if can_manage and not properties:
		tenants = []
	elif can_manage:
		allowed_owners = sorted({p["owner_company"] for p in properties if p.get("owner_company")})
		if allowed_owners:
			lease_tenants = frappe.get_all(
				"Lease Agreement",
				filters={"owner_company": ["in", allowed_owners]},
				pluck="tenant",
				ignore_permissions=True,
			)
			tenants = sorted({t for t in lease_tenants if t} | set(tenants))
	companies = sorted({p["owner_company"] for p in properties if p.get("owner_company")})

	return {
		"ok": True,
		"can_manage": can_manage,
		"portal_company": portal_company,
		"current_month": target_month,
		"companies": companies,
		"properties": properties,
		"eb_services_by_property": eb_services_by_property,
		"portions_by_property": portions_by_property,
		"tenants": tenants,
		"leases": leases,
		"bills": bills,
		"summary": {
			"active_leases": len(active_leases),
			"expected_monthly_rent": round(sum(flt(l["monthly_rent"]) for l in active_leases), 2),
			"billed_this_month": round(sum(flt(b.get("total_amount") or 0) for b in month_summary_bills), 2),
			"bills_this_month": len(month_summary_bills),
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
		if not has_cross_company_property_access(company=doc.owner_company):
			frappe.throw(_("Not permitted to edit leases for another Family Group."), frappe.PermissionError)
	else:
		doc = frappe.new_doc("Lease Agreement")

	doc.property = prop_name
	doc.portion_label = (data.get("portion_label") or "").strip()
	target_owner_co = frappe.db.get_value("Property", prop_name, "owner_company")
	if not has_cross_company_property_access(company=target_owner_co):
		frappe.throw(_("Not permitted to manage leases for '{0}'.").format(target_owner_co), frappe.PermissionError)
	doc.owner_company = target_owner_co
	doc.tenant = tenant
	doc.status = status
	doc.start_date = start_date
	doc.end_date = (data.get("end_date") or "").strip() or None
	doc.monthly_rent = flt(data.get("monthly_rent") or 0)
	doc.security_deposit = flt(data.get("security_deposit") or 0)
	doc.eb_service_no = (data.get("eb_service_no") or "").strip()
	split_mode = (data.get("eb_split_mode") or "Individual").strip()
	if split_mode not in ("Individual", "Sub-meter", "Equal Split", "Percentage"):
		split_mode = "Individual"
	doc.eb_split_mode = split_mode
	doc.eb_share_pct = flt(data.get("eb_share_pct") or 0)
	doc.eb_rate_per_unit = flt(data.get("eb_rate_per_unit") or 0)
	doc.water_charge_type = water_type
	doc.fixed_water_charge = flt(data.get("fixed_water_charge") or 0)

	if lease_name:
		doc.save()
	else:
		doc.insert()
	return {"ok": True, "name": doc.name, "tenant": doc.tenant, "owner_company": doc.owner_company}


@frappe.whitelist(methods=["POST"])
def create_tenant_monthly_bill(bill_data, submit=1):
	"""Create or update a draft (and optionally submit) Tenant Monthly Bill for a Lease Agreement."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can generate rent bills."), frappe.PermissionError)

	data = _parse_json_dict(bill_data)
	bill_name = (data.get("name") or "").strip()
	lease_name = (data.get("lease_agreement") or "").strip()
	billing_month = (data.get("billing_month") or "").strip()
	if not lease_name or not frappe.db.exists("Lease Agreement", lease_name):
		frappe.throw(_("Please select a valid Lease Agreement."))
	if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", billing_month):
		frappe.throw(_("Billing Month must be in YYYY-MM format (e.g. 2026-04)."), frappe.ValidationError)

	lease_owner_co = frappe.db.get_value("Lease Agreement", lease_name, "owner_company")
	if not lease_owner_co:
		frappe.throw(_("Lease Agreement '{0}' not found.").format(lease_name), frappe.DoesNotExistError)
	if not has_cross_company_property_access(company=lease_owner_co):
		frappe.throw(_("Not permitted to manage bills for '{0}'.").format(lease_owner_co), frappe.PermissionError)

	# Lock parent Lease Agreement row to prevent concurrent duplicate bill creation
	frappe.db.sql("SELECT name FROM `tabLease Agreement` WHERE name = %s FOR UPDATE", (lease_name,))

	if bill_name:
		if not frappe.db.exists("Tenant Monthly Bill", bill_name):
			frappe.throw(_("Tenant Monthly Bill '{0}' not found.").format(bill_name), frappe.DoesNotExistError)
		doc = frappe.get_doc("Tenant Monthly Bill", bill_name)
		if not has_cross_company_property_access(company=doc.owner_company):
			frappe.throw(_("Not permitted to edit bills for another Family Group."), frappe.PermissionError)
		if doc.docstatus != 0:
			frappe.throw(_("Only draft bills can be edited."))
		dup_filters = {"lease_agreement": lease_name, "billing_month": billing_month, "docstatus": ["!=", 2], "name": ["!=", doc.name]}
		existing = frappe.db.get_value("Tenant Monthly Bill", dup_filters, "name")
		if existing:
			frappe.throw(_("A bill ({0}) already exists for {1} in {2}.").format(existing, lease_name, billing_month))
	else:
		existing = frappe.db.get_value(
			"Tenant Monthly Bill",
			{"lease_agreement": lease_name, "billing_month": billing_month, "docstatus": ["!=", 2]},
			"name",
		)
		if existing:
			frappe.throw(_("A bill ({0}) already exists for {1} in {2}.").format(existing, lease_name, billing_month))
		doc = frappe.new_doc("Tenant Monthly Bill")

	lease = frappe.get_doc("Lease Agreement", lease_name)
	doc.lease_agreement = lease.name
	doc.property = lease.property
	doc.owner_company = lease.owner_company
	doc.tenant = lease.tenant
	doc.posting_date = (data.get("posting_date") or str(today())).strip()
	doc.billing_month = billing_month
	rent_raw = data.get("rent_amount")
	eb_rate_raw = data.get("eb_rate")
	water_raw = data.get("water_amount")
	doc.rent_amount = flt(rent_raw if rent_raw not in (None, "") else lease.monthly_rent)
	doc.eb_prev_reading = flt(data.get("eb_prev_reading") or 0)
	doc.eb_curr_reading = flt(data.get("eb_curr_reading") or 0)
	doc.eb_rate = flt(eb_rate_raw if eb_rate_raw not in (None, "") else lease.eb_rate_per_unit)
	doc.eb_amount = flt(data.get("eb_amount") or 0)
	doc.water_amount = flt(water_raw if water_raw not in (None, "") else lease.fixed_water_charge)
	doc.other_charges = flt(data.get("other_charges") or 0)
	doc.other_charges_note = (data.get("other_charges_note") or "").strip()

	if bill_name:
		doc.save()
	else:
		doc.insert()
	if cint(submit):
		doc.submit()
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
	if not has_cross_company_property_access(company=doc.owner_company):
		frappe.throw(_("Not permitted to update bills for another Family Group."), frappe.PermissionError)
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

	return {"ok": True, "name": doc.name, "docstatus": doc.docstatus, "sales_invoice": doc.sales_invoice or ""}


@frappe.whitelist()
def get_tneb_share_for_lease(lease_name):
	"""Compute the latest TNEB bill share for a Lease Agreement, supporting shared meters across multiple portions."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not lease_name or not frappe.db.exists("Lease Agreement", lease_name):
		frappe.throw(_("Lease Agreement not found."), frappe.DoesNotExistError)
	lease = frappe.get_doc("Lease Agreement", lease_name)
	if not has_cross_company_property_access(company=lease.owner_company):
		portal_co, _ = _resolve_portal_company()
		if lease.owner_company != portal_co:
			frappe.throw(_("Lease Agreement belongs to another company."), frappe.PermissionError)

	service_no = (lease.eb_service_no or "").strip()
	if not service_no:
		service_no = (
			frappe.db.get_value(
				"Property EB Service",
				{"parent": lease.property, "is_active": 1},
				"service_no",
				order_by="idx asc",
			)
			or ""
		).strip()
	if not service_no:
		return {"ok": True, "has_reading": False, "reason": "No active TNEB service number linked."}

	reading = frappe.get_all(
		"TNEB Meter Reading",
		filters={"service_no": service_no},
		fields=[
			"name", "service_no", "assessment_date", "due_date", "kwh_reading",
			"units_consumed", "amount_to_be_paid", "total_charges", "payment_status",
		],
		order_by="assessment_date desc",
		limit_page_length=1,
		ignore_permissions=True,
	)
	if not reading:
		return {"ok": True, "has_reading": False, "service_no": service_no, "reason": "No TNEB readings synced for this meter yet."}

	r = reading[0]
	main_amount = round(flt(r.amount_to_be_paid or r.total_charges or 0), 2)
	main_units = round(flt(r.units_consumed or 0), 2)
	mode = (lease.eb_split_mode or "Individual").strip()

	# Find active peer leases sharing this same meter on the property
	peers = frappe.get_all(
		"Lease Agreement",
		filters={"property": lease.property, "status": "Active"},
		fields=["name", "portion_label", "eb_service_no", "eb_split_mode", "eb_share_pct"],
		ignore_permissions=True,
	)
	default_service_no = (
		frappe.db.get_value(
			"Property EB Service",
			{"parent": lease.property, "is_active": 1},
			"service_no",
			order_by="idx asc",
		)
		or ""
	).strip()
	sharing_peers = [
		p for p in peers
		if ((p.eb_service_no or "").strip() or default_service_no) == service_no
	]
	if lease.name not in {p.name for p in sharing_peers}:
		sharing_peers.append(lease)

	warning = ""
	share_units = main_units
	share_amount = main_amount
	if mode == "Equal Split":
		eq_peers = [p for p in sharing_peers if (p.eb_split_mode or "Individual").strip() == "Equal Split"]
		other_peers = [p for p in sharing_peers if (p.eb_split_mode or "Individual").strip() != "Equal Split"]
		if len(eq_peers) > 1:
			share_units = round(main_units / len(eq_peers), 2)
			share_amount = round(main_amount / len(eq_peers), 2)
		if other_peers:
			modes_str = ", ".join(sorted({(p.eb_split_mode or "Individual").strip() for p in other_peers}))
			warning = f"Meter {service_no} has mixed split modes ({modes_str}); verify Equal Split share manually."
	elif mode == "Percentage":
		pct = flt(lease.eb_share_pct or 0)
		total_pct = round(sum(flt(p.eb_share_pct or 0) for p in sharing_peers if p.eb_split_mode == "Percentage"), 2)
		if pct <= 0:
			warning = "EB Share % is 0; set a percentage on the lease."
		elif abs(total_pct - 100.0) > 0.5:
			warning = f"Percentage shares on meter {service_no} sum to {total_pct}% (expected 100%)."
		share_units = round(main_units * pct / 100.0, 2)
		share_amount = round(main_amount * pct / 100.0, 2)
	elif mode == "Sub-meter":
		# Sub-meter uses tenant's own prev/curr kWh reading; keep main meter info visible for owner reconciliation
		share_amount = 0.0
		share_units = 0.0

	return {
		"ok": True,
		"has_reading": True,
		"service_no": service_no,
		"assessment_date": str(r.assessment_date or ""),
		"due_date": str(r.due_date or ""),
		"payment_status": r.payment_status or "",
		"main_kwh": round(flt(r.kwh_reading or 0), 2),
		"main_units": main_units,
		"main_amount": main_amount,
		"split_mode": mode,
		"shared_count": len(sharing_peers),
		"share_pct": flt(lease.eb_share_pct or 0),
		"share_units": share_units,
		"share_amount": share_amount,
		"warning": warning,
	}


def _ensure_intercompany_clearing_accounts(owner_company, manager_company):
	"""Ensure direct clearing accounts exist for Option 2 managed-rent accounting:
	- Asset in owner_company:   'Due from <manager_company> - <owner_abbr>'
	- Liability in manager_company: 'Due to <owner_company> - <manager_abbr>'
	Returns (owner_receivable_acct, manager_payable_acct).
	"""
	owner_abbr = frappe.db.get_value("Company", owner_company, "abbr") or ""
	mgr_abbr = frappe.db.get_value("Company", manager_company, "abbr") or ""

	recv_name = f"Due from {manager_company}"
	recv_full = f"{recv_name} - {owner_abbr}"
	if not frappe.db.exists("Account", recv_full):
		parent = (
			frappe.db.get_value("Account", {"company": owner_company, "is_group": 1, "account_name": "Family Receivables"}, "name")
			or frappe.db.get_value("Account", {"company": owner_company, "is_group": 1, "account_name": "Loans and Advances (Assets)"}, "name")
			or frappe.db.get_value("Account", {"company": owner_company, "is_group": 1, "account_name": "Current Assets"}, "name")
		)
		acc = frappe.get_doc({
			"doctype": "Account",
			"account_name": recv_name,
			"company": owner_company,
			"parent_account": parent,
			"root_type": "Asset",
			"report_type": "Balance Sheet",
			"is_group": 0,
			# Kept as 'Bank' so ERPNext Payment Entry accepts it as paid_to; liquid-cash queries exclude clearing accounts via LIQUID_ACCOUNT_NOT_CLEARING_SQL.
			"account_type": "Bank",
		})
		acc.flags.ignore_permissions = True
		acc.insert()
		recv_full = acc.name

	pay_name = f"Due to {owner_company}"
	pay_full = f"{pay_name} - {mgr_abbr}"
	if not frappe.db.exists("Account", pay_full):
		parent = (
			frappe.db.get_value("Account", {"company": manager_company, "is_group": 1, "account_name": "Current Liabilities"}, "name")
			or frappe.db.get_value("Account", {"company": manager_company, "is_group": 1, "root_type": "Liability", "parent_account": ("is", "set")}, "name")
		)
		acc = frappe.get_doc({
			"doctype": "Account",
			"account_name": pay_name,
			"company": manager_company,
			"parent_account": parent,
			"root_type": "Liability",
			"report_type": "Balance Sheet",
			"is_group": 0,
		})
		acc.flags.ignore_permissions = True
		acc.insert()
		pay_full = acc.name

	return recv_full, pay_full


@frappe.whitelist(methods=["POST"])
def mark_tenant_bill_paid(bill_name, posting_date=None, reference_no=None, received_in_account=None):
	"""Record payment settling a submitted Tenant Monthly Bill's Sales Invoice.

	For managed properties (Property.managed_by_company != owner_company), uses Option 2 direct
	inter-company clearing accounts:
	  - Owner company:   Payment Entry settles Sales Invoice into 'Due from <manager>'
	  - Manager company: Journal Entry records Dr Bank/Cash, Cr 'Due to <owner>'
	"""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can mark rent bills paid."), frappe.PermissionError)

	clean_name = (bill_name or "").strip()
	if not clean_name or not frappe.db.exists("Tenant Monthly Bill", clean_name):
		frappe.throw(_("Tenant Monthly Bill not found."), frappe.DoesNotExistError)

	bill = frappe.get_doc("Tenant Monthly Bill", clean_name)
	if not has_cross_company_property_access(company=bill.owner_company):
		frappe.throw(_("Not permitted to mark bills paid for another Family Group."), frappe.PermissionError)
	if bill.docstatus != 1 or not bill.sales_invoice:
		frappe.throw(_("Only submitted bills with a linked Sales Invoice can be marked paid."))

	prop_meta = frappe.db.get_value(
		"Property", bill.property, ["owner_company", "managed_by_company", "cost_center"], as_dict=True
	) or {}
	owner_co = prop_meta.get("owner_company") or bill.owner_company
	manager_co = (prop_meta.get("managed_by_company") or "").strip()
	is_managed = bool(manager_co and owner_co and manager_co != owner_co)

	prev_user = frappe.session.user
	sp_name = "mark_tenant_bill_paid_sp"
	try:
		frappe.set_user("Administrator")
		frappe.db.savepoint(sp_name)
		si_rows = frappe.db.sql(
			"SELECT docstatus, status, outstanding_amount FROM `tabSales Invoice` WHERE name = %s FOR UPDATE",
			(bill.sales_invoice,),
			as_dict=True,
		)
		si_status = si_rows[0] if si_rows else None
		if not si_status or cint(si_status.docstatus) != 1:
			frappe.throw(_("Linked Sales Invoice '{0}' is not submitted.").format(bill.sales_invoice))
		if flt(si_status.outstanding_amount) <= 0:
			return {"ok": True, "already_paid": True, "sales_invoice": bill.sales_invoice}

		post_dt = (posting_date or str(today())).strip()
		ref_val = (reference_no or f"RENT-{bill.billing_month}-{bill.name}").strip()[:140]
		pe = get_payment_entry("Sales Invoice", bill.sales_invoice)
		pe.posting_date = post_dt
		pe.reference_no = ref_val
		pe.reference_date = post_dt

		manager_je_name = None
		if is_managed:
			owner_recv_acct, manager_pay_acct = _ensure_intercompany_clearing_accounts(owner_co, manager_co)
			pe.paid_to = owner_recv_acct
			pe.paid_to_account_type = frappe.db.get_value("Account", owner_recv_acct, "account_type") or "Bank"

		pe.flags.ignore_permissions = True
		pe.insert()
		pe.submit()

		if is_managed:
			from family_erp.api.portal_common import is_clearing_account_name

			mgr_bank = (received_in_account or "").strip()
			if mgr_bank:
				mb_info = frappe.db.get_value(
					"Account",
					mgr_bank,
					["company", "is_group", "disabled", "account_type", "account_name"],
					as_dict=True,
				)
				if (
					not mb_info
					or mb_info.company != manager_co
					or mb_info.is_group
					or mb_info.disabled
					or mb_info.account_type not in ("Bank", "Cash")
					or is_clearing_account_name(mb_info.account_name or mgr_bank)
				):
					frappe.throw(_("Invalid received-in account '{0}' for managing company '{1}'.").format(mgr_bank, manager_co), frappe.ValidationError)
			if not mgr_bank:
				mgr_bank = (
					frappe.db.get_value("Company", manager_co, "default_bank_account")
					or frappe.db.get_value("Company", manager_co, "default_cash_account")
					or frappe.db.get_value("Account", {"company": manager_co, "is_group": 0, "disabled": 0, "account_type": "Bank"}, "name")
					or frappe.db.get_value("Account", {"company": manager_co, "is_group": 0, "disabled": 0, "account_type": "Cash"}, "name")
				)
			if not mgr_bank:
				frappe.throw(_("No Bank/Cash account found for managing company '{0}'.").format(manager_co))
			paid_amt = flt(pe.paid_amount)
			m_je = frappe.new_doc("Journal Entry")
			m_je.voucher_type = "Journal Entry"
			m_je.company = manager_co
			m_je.posting_date = post_dt
			m_je.cheque_no = ref_val
			m_je.cheque_date = post_dt
			m_je.user_remark = (
				f"Managed rent received for {owner_co} ({bill.property} - {bill.tenant} - {bill.billing_month}) "
				f"[Bill: {bill.name}, SI: {bill.sales_invoice}, PE: {pe.name}]"
			)
			m_je.append("accounts", {"account": mgr_bank, "debit_in_account_currency": paid_amt, "credit_in_account_currency": 0})
			m_je.append("accounts", {"account": manager_pay_acct, "debit_in_account_currency": 0, "credit_in_account_currency": paid_amt})
			m_je.flags.ignore_permissions = True
			m_je.insert()
			m_je.submit()
			manager_je_name = m_je.name

		out = {
			"ok": True,
			"payment_entry": pe.name,
			"sales_invoice": bill.sales_invoice,
			"paid_amount": flt(pe.paid_amount),
		}
		if is_managed:
			out["managed_by_company"] = manager_co
			out["manager_journal_entry"] = manager_je_name
		return out
	except Exception:
		frappe.db.rollback(save_point=sp_name)
		raise
	finally:
		frappe.set_user(prev_user)


@frappe.whitelist()
def get_property_details(property_name):
	"""Return editable Property fields including TNEB meters and Portions."""
	_resolve_portal_company()
	clean_name = (property_name or "").strip()
	if not clean_name or not frappe.db.exists("Property", clean_name):
		frappe.throw(_("Property '{0}' not found.").format(clean_name), frappe.DoesNotExistError)
	doc = frappe.get_doc("Property", clean_name)
	doc.check_permission("read")
	return {
		"ok": True,
		"property": {
			"name": doc.name,
			"property_name": doc.property_name,
			"owner_company": doc.owner_company,
			"managed_by_company": getattr(doc, "managed_by_company", None) or "",
			"tneb_payer_company": getattr(doc, "tneb_payer_company", None) or "",
			"cost_center": doc.cost_center or "",
			"property_type": doc.property_type or "Independent House",
			"is_active": cint(doc.is_active),
			"eb_consumer_no": doc.eb_consumer_no or "",
			"water_consumer_no": doc.water_consumer_no or "",
			"property_tax_assessment_no": doc.property_tax_assessment_no or "",
			"water_tax_assessment_no": doc.water_tax_assessment_no or "",
			"address": doc.address or "",
			"eb_services": [
				{
					"service_no": r.service_no or "",
					"consumer_name": r.consumer_name or "",
					"meter_label": r.meter_label or "",
					"is_active": cint(r.is_active),
				}
				for r in (doc.eb_services or [])
			],
			"portions": [
				{
					"portion_label": p.portion_label or "",
					"portion_type": p.portion_type or "Residential",
					"eb_service_no": p.eb_service_no or "",
					"eb_split_mode": p.eb_split_mode or "Individual",
					"eb_share_pct": flt(p.eb_share_pct or 0),
					"is_active": cint(p.is_active),
				}
				for p in (doc.portions or [])
			],
		},
	}


@frappe.whitelist(methods=["POST"])
def save_property_details(property_data):
	"""Update Property metadata, TNEB meters, and Portions (enforces Option B Property Manager permissions)."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can edit properties."), frappe.PermissionError)

	data = _parse_json_dict(property_data)
	clean_name = (data.get("name") or "").strip()
	if clean_name:
		doc = frappe.get_doc("Property", clean_name)
		doc.check_permission("write")
	else:
		prop_name = (data.get("property_name") or "").strip()
		owner_company = (data.get("owner_company") or "").strip()
		if not prop_name:
			frappe.throw(_("Property Name is required."))
		if not owner_company or not frappe.db.exists("Company", owner_company):
			frappe.throw(_("Please select a valid Owner Company."))
		if not has_cross_company_property_access(company=owner_company):
			frappe.throw(_("Not permitted to create properties for '{0}'.").format(owner_company), frappe.PermissionError)
		if frappe.db.exists("Property", prop_name):
			frappe.throw(_("Property '{0}' already exists.").format(prop_name))
		doc = frappe.new_doc("Property")
		doc.property_name = prop_name
		doc.owner_company = owner_company

	if "managed_by_company" in data:
		mgr_co = (data.get("managed_by_company") or "").strip()
		if mgr_co:
			if not frappe.db.exists("Company", mgr_co):
				frappe.throw(_("Invalid Managed By Company: {0}").format(mgr_co))
			if not has_cross_company_property_access(company=mgr_co):
				frappe.throw(_("Not permitted to assign Managed By Company '{0}' from another Family Group.").format(mgr_co), frappe.PermissionError)
		doc.managed_by_company = mgr_co
	if "tneb_payer_company" in data:
		eb_co = (data.get("tneb_payer_company") or "").strip()
		if eb_co:
			if not frappe.db.exists("Company", eb_co):
				frappe.throw(_("Invalid TNEB Payer Company: {0}").format(eb_co))
			if not has_cross_company_property_access(company=eb_co):
				frappe.throw(_("Not permitted to assign TNEB Payer Company '{0}' from another Family Group.").format(eb_co), frappe.PermissionError)
		doc.tneb_payer_company = eb_co

	if "property_type" in data:
		prop_type = (data.get("property_type") or "").strip()
		if prop_type in ("Flat", "Independent House", "Commercial", "Plot", ""):
			doc.property_type = prop_type
	if "is_active" in data or not clean_name:
		doc.is_active = 1 if cint(data.get("is_active", 1)) else 0
	for field in ("water_consumer_no", "property_tax_assessment_no", "water_tax_assessment_no", "address"):
		if field in data:
			doc.set(field, (data.get(field) or "").strip())

	if isinstance(data.get("eb_services"), list):
		doc.set("eb_services", [])
		for r in data["eb_services"]:
			sn = (r.get("service_no") or "").strip()
			if not sn:
				continue
			doc.append(
				"eb_services",
				{
					"service_no": sn,
					"consumer_name": (r.get("consumer_name") or "").strip(),
					"meter_label": (r.get("meter_label") or "").strip(),
					"is_active": 1 if cint(r.get("is_active", 1)) else 0,
				},
			)
		active_sns = [r.service_no for r in doc.eb_services if r.is_active]
		if active_sns:
			doc.eb_consumer_no = ", ".join(active_sns)[:255]

	if isinstance(data.get("portions"), list):
		doc.set("portions", [])
		for p in data["portions"]:
			lbl = (p.get("portion_label") or "").strip()
			if not lbl:
				continue
			ptype = (p.get("portion_type") or "Residential").strip()
			if ptype not in ("Residential", "Commercial", "Parking", "Other"):
				ptype = "Residential"
			mode = (p.get("eb_split_mode") or "Individual").strip()
			if mode not in ("Individual", "Sub-meter", "Equal Split", "Percentage"):
				mode = "Individual"
			doc.append(
				"portions",
				{
					"portion_label": lbl,
					"portion_type": ptype,
					"eb_service_no": (p.get("eb_service_no") or "").strip(),
					"eb_split_mode": mode,
					"eb_share_pct": flt(p.get("eb_share_pct") or 0),
					"is_active": 1 if cint(p.get("is_active", 1)) else 0,
				},
			)

	if clean_name:
		doc.save()
	else:
		doc.insert()
	return {
		"ok": True,
		"name": doc.name,
		"meters_count": len(doc.eb_services or []),
		"portions_count": len(doc.portions or []),
	}


@frappe.whitelist(methods=["POST"])
def bulk_generate_monthly_rent_bills(billing_month, submit=0):
	"""Create Draft (or Submitted) Tenant Monthly Bills for all Active leases not yet billed for billing_month."""
	from family_erp.setup.permissions import has_cross_company_property_access

	_resolve_portal_company()
	if not has_cross_company_property_access():
		frappe.throw(_("Only Property Manager or System Manager can generate rent bills."), frappe.PermissionError)

	bm = (billing_month or "").strip()
	if not bm:
		bm = str(today())[:7]
	if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", bm):
		frappe.throw(_("Billing Month must be in YYYY-MM format (e.g. 2026-04)."), frappe.ValidationError)

	yr, mo = int(bm[:4]), int(bm[5:7])
	month_start = f"{yr:04d}-{mo:02d}-01"
	month_end = f"{yr:04d}-{mo:02d}-{calendar.monthrange(yr, mo)[1]:02d}"

	active_leases = frappe.get_list(
		"Lease Agreement",
		filters={"status": "Active"},
		fields=["name", "property", "tenant", "start_date", "end_date", "monthly_rent", "fixed_water_charge", "eb_rate_per_unit"],
		limit_page_length=200,
	)
	created = []
	skipped = 0
	errors = []
	for l in active_leases:
		if l.start_date and str(l.start_date) > month_end:
			skipped += 1
			continue
		if l.end_date and str(l.end_date) < month_start:
			skipped += 1
			continue
		exists = frappe.db.get_value(
			"Tenant Monthly Bill",
			{"lease_agreement": l.name, "billing_month": bm, "docstatus": ["!=", 2]},
			"name",
		)
		if exists:
			skipped += 1
			continue
		sp_name = f"bulk_rent_{frappe.scrub(l.name)[:24]}"
		try:
			frappe.db.savepoint(sp_name)
			res = create_tenant_monthly_bill(
				{
					"lease_agreement": l.name,
					"billing_month": bm,
					"posting_date": str(today()),
					"rent_amount": flt(l.monthly_rent or 0),
					"water_amount": flt(l.fixed_water_charge or 0),
					"eb_rate": flt(l.eb_rate_per_unit or 0),
				},
				submit=cint(submit),
			)
			created.append(res["name"])
		except Exception as exc:
			frappe.db.rollback(save_point=sp_name)
			errors.append({"lease": l.name, "error": str(exc)[:300]})
			frappe.log_error(
				title=f"Bulk rent bill failed for {l.name} ({bm})",
				message=frappe.get_traceback(),
			)

	return {
		"ok": True,
		"billing_month": bm,
		"created_count": len(created),
		"created": created,
		"skipped": skipped,
		"error_count": len(errors),
		"errors": errors,
	}


@frappe.whitelist()
def get_rent_receipt_data(bill_name):
	"""Return formatted receipt text & WhatsApp share link for a Tenant Monthly Bill."""
	from urllib.parse import quote
	from family_erp.setup.permissions import has_cross_company_property_access

	portal_company, _can_write = _resolve_portal_company()
	clean = (bill_name or "").strip()
	if not clean or not frappe.db.exists("Tenant Monthly Bill", clean):
		frappe.throw(_("Bill not found."), frappe.DoesNotExistError)
	bill = frappe.get_doc("Tenant Monthly Bill", clean)
	if not has_cross_company_property_access(company=bill.owner_company) and bill.owner_company != portal_company:
		frappe.throw(_("Bill belongs to another company."), frappe.PermissionError)

	si_status = (
		frappe.db.get_value("Sales Invoice", bill.sales_invoice, "status") if bill.sales_invoice else "Draft"
	)
	lines = [
		f"RENT RECEIPT — {bill.billing_month}",
		f"Property: {bill.property}",
		f"Owner: {bill.owner_company}",
		f"Tenant: {bill.tenant}",
		f"Bill Ref: {bill.name}" + (f" (Invoice: {bill.sales_invoice})" if bill.sales_invoice else ""),
		f"Rent: ₹{flt(bill.rent_amount):,.2f}",
	]
	if flt(bill.eb_amount) > 0:
		lines.append(f"EB ({bill.eb_units}u): ₹{flt(bill.eb_amount):,.2f}")
	if flt(bill.water_amount) > 0:
		lines.append(f"Water: ₹{flt(bill.water_amount):,.2f}")
	if flt(bill.other_charges) > 0:
		lines.append(f"Other ({bill.other_charges_note or 'Charges'}): ₹{flt(bill.other_charges):,.2f}")
	lines.append(f"Total: ₹{flt(bill.total_amount):,.2f} — Status: {si_status}")
	text = "\n".join(lines)
	return {
		"ok": True,
		"bill": clean,
		"status": si_status,
		"receipt_text": text,
		"whatsapp_url": f"https://wa.me/?text={quote(text)}",
	}
