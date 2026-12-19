# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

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
