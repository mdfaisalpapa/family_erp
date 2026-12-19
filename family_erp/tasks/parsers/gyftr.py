# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser for GyFTR gift-card / voucher order confirmation emails (gifts@gyftr.com)."""

import re
from frappe.utils import flt

_ORDER_ID_RE = re.compile(r"(?:Order\s*(?:ID|No|#)|Transaction\s*ID)\s*[:#-]?\s*([A-Z0-9-]{6,40})", re.I)
_BRAND_RE = re.compile(r"(?:Brand|Voucher|Gift\s*Card)\s*[:\-]?\s*([A-Za-z0-9 &.+/'()-]{2,60})", re.I)
_AMOUNT_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_FACE_VAL_RE = re.compile(r"(?:Denomination|Voucher\s*Value|Face\s*Value|MRP)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_DISCOUNT_RE = re.compile(r"(?:Discount|Instant\s*Discount|Cashback|Savings?)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_PAID_RE = re.compile(r"(?:Amount\s*Paid|Total\s*Paid|Net\s*Payable|Total\s*Amount|Paid)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)


def _to_float(val):
	return round(flt(str(val or "0").replace(",", "").strip()), 2)


def _strip_html(text):
	clean = re.sub(r"<style[^>]*>.*?</style>", " ", text or "", flags=re.S | re.I)
	clean = re.sub(r"<script[^>]*>.*?</script>", " ", clean, flags=re.S | re.I)
	clean = re.sub(r"<[^>]+>", " ", clean)
	return re.sub(r"\s+", " ", clean).strip()


def parse_gyftr_email(subject="", body="", tx_date=""):
	"""Extract structured voucher purchase info from a GyFTR email.

	Returns a dict with: order_id, brand, face_value, discount, amount_paid, narration, tx_date,
	or None when no positive amount can be parsed.
	"""
	text = f"{subject or ''}\n{_strip_html(body or '')}"
	order_m = _ORDER_ID_RE.search(text)
	brand_m = _BRAND_RE.search(subject or "") or _BRAND_RE.search(text)
	face_m = _FACE_VAL_RE.search(text)
	disc_m = _DISCOUNT_RE.search(text)
	paid_m = _PAID_RE.search(text)

	face_value = _to_float(face_m.group(1)) if face_m else 0.0
	discount = _to_float(disc_m.group(1)) if disc_m else 0.0
	amount_paid = _to_float(paid_m.group(1)) if paid_m else 0.0

	all_amts = [a for a in (_to_float(x) for x in _AMOUNT_RE.findall(text)) if a > 0]
	if amount_paid <= 0 and face_value <= 0:
		if not all_amts:
			return None
		face_value = max(all_amts)
		amount_paid = min(all_amts) if len(all_amts) > 1 and min(all_amts) <= face_value else face_value

	if face_value <= 0:
		candidate_max = max(all_amts) if all_amts else 0.0
		face_value = round(max(amount_paid + discount, candidate_max), 2)
	if amount_paid <= 0:
		amount_paid = round(max(0.0, face_value - discount), 2)
	if discount <= 0 and face_value > amount_paid:
		discount = round(face_value - amount_paid, 2)

	brand = (brand_m.group(1).strip() if brand_m else "GyFTR Voucher")[:60]
	order_id = order_m.group(1).strip() if order_m else ""
	narr = f"GyFTR {brand} Voucher (Face ₹{face_value:g}"
	if discount > 0:
		narr += f", Disc ₹{discount:g}"
	narr += ")"

	return {
		"tx_date": str(tx_date or "").strip(),
		"tx_type": "Expense",
		"order_id": order_id,
		"reference_no": order_id,
		"brand": brand,
		"face_value": face_value,
		"discount": discount,
		"amount": amount_paid,
		"amount_paid": amount_paid,
		"narration": narr,
	}
