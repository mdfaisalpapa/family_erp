# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Parser for GyFTR gift-card / voucher order confirmation emails (gifts@gyftr.com)."""

import hashlib
import re
from html import unescape
from frappe.utils import flt

_ORDER_ID_RE = re.compile(r"(?:Order\s*(?:ID|No\.?|#)|Transaction\s*ID)\s*[:#.\-]?\s*([A-Z0-9-]{6,40})", re.I)
_BRAND_RE = re.compile(
	r"(?:Brand|Voucher|Gift\s*Card)(?:\s*[:\-]\s*|\s+)(?!(?:Order\s+Confirmation|Confirmation|Details|Summary|Receipt|Invoice|Delivered|Statement)\b)([A-Za-z0-9][A-Za-z0-9 &.+/'()-]{1,59})",
	re.I,
)
_AMOUNT_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_FACE_VAL_RE = re.compile(r"(?:Denomination|Voucher\s*Value|Face\s*Value|MRP)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_DISCOUNT_RE = re.compile(
	r"(?:Discount|Instant\s*Discount|Cashback|Savings?)\s*[:\-]?\s*(?!up\s+to\b)(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)\b(?!\s*%)",
	re.I,
)
_PAID_RE = re.compile(
	r"(?:(?:Amount\s*Paid|Total\s*Paid|Net\s*Payable|Total\s*Amount)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?|Paid\s*[:\-]?\s*(?:₹|Rs\.?|INR))\s*([\d,]+(?:\.\d{1,2})?)",
	re.I,
)
_MULTI_VOUCHER_RE = re.compile(
	r"([A-Za-z0-9 &.+/\-'()]{1,120}?)\s+Code\s+(\S+)\s+Value\s+(?:Rs\.?|₹|INR)?\s*([\d,]+(?:\.\d{1,2})?)"
	r"(?:\s+(PIN|Reference\s*ID|Voucher\s*ID|GCID)\s+([A-Za-z0-9]{6,32}))?"
	r"(?:\s+(Reference\s*ID|Voucher\s*ID|GCID)\s+([A-Za-z0-9]{6,32}))?"
	r"(?:\s+Valid\s*Till\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}))?",
	re.I,
)


def _to_float(val):
	return round(flt(str(val or "0").replace(",", "").strip()), 2)


def _strip_html(text):
	clean = re.sub(r"<style[^>]*>.*?</style>", " ", text or "", flags=re.S | re.I)
	clean = re.sub(r"<script[^>]*>.*?</script>", " ", clean, flags=re.S | re.I)
	clean = re.sub(r"<[^>]+>", " ", clean)
	return re.sub(r"\s+", " ", unescape(clean)).strip()


def _clean_brand(raw_brand):
	b = re.sub(r"^.*?(?:details below:|voucher details\.|Instant Voucher details|Voucher Details)\s*", "", (raw_brand or "").strip(), flags=re.I)
	b = re.sub(r"^.*?Click Here\s*", "", b, flags=re.I)
	b = re.sub(r"^.*?(?:Reference\s*ID|Voucher\s*ID|GCID)\s+\S+\s+Valid\s*Till\s+\d+\s+\w+\s+\d{4}\s*", "", b, flags=re.I)
	b = re.sub(r"^.*?Valid\s*Till\s+\d+\s+\w+\s+\d{4}\s*", "", b, flags=re.I)
	return b.strip(" ,.-:")[:60] or "GyFTR Voucher"


def parse_gyftr_email_vouchers(subject="", body="", tx_date=""):
	"""Extract one or more structured vouchers from a GyFTR email.

	Supports both real multi-voucher SmartBuy/PayZapp templates (`<Brand> Code ... Value 2000 PIN 6014...`)
	and single-voucher order confirmation summaries (`Order ID`, `Denomination`, `Discount`, `Amount Paid`).
	Always prefers the voucher PIN / Reference ID / Voucher ID / GCID as `reference_no` when available.
	"""
	plain_body = _strip_html(body or "")
	text = f"{subject or ''}\n{plain_body}"
	order_m = _ORDER_ID_RE.search(text)
	outer_order_id = order_m.group(1).strip() if order_m else ""

	# 1. Real GyFTR multi-voucher format
	multi_hits = _MULTI_VOUCHER_RE.findall(plain_body)
	vouchers = []
	for raw_brand, raw_code, raw_val, first_label, first_ref, alt_label, alt_ref, raw_valid_till in multi_hits:
		amt = _to_float(raw_val)
		if amt <= 0:
			continue
		brand = _clean_brand(raw_brand)
		voucher_code = (raw_code or "").strip()
		first_label_up = (first_label or "").strip().upper()
		first_ref_clean = (first_ref or "").strip()
		alt_ref_clean = (alt_ref or "").strip()
		valid_till = (raw_valid_till or "").strip()
		voucher_pin = first_ref_clean if first_label_up == "PIN" else ""
		if alt_ref_clean:
			ref_id = alt_ref_clean
		elif first_ref_clean:
			if first_label_up == "PIN":
				digest = hashlib.sha256(first_ref_clean.encode("utf-8")).hexdigest()[:16]
				ref_id = f"PINSHA:{digest}"
			else:
				ref_id = first_ref_clean
		else:
			ref_id = ""
		voucher_ref = ref_id or outer_order_id
		detail_parts = []
		if voucher_code:
			detail_parts.append(f"Code: {voucher_code}")
		if voucher_pin:
			detail_parts.append(f"PIN: {voucher_pin}")
		if valid_till:
			detail_parts.append(f"Valid Till: {valid_till}")
		detail_tag = f" [{' | '.join(detail_parts)}]" if detail_parts else ""
		vouchers.append({
			"tx_date": str(tx_date or "").strip(),
			"tx_type": "Expense",
			"order_id": outer_order_id,
			"voucher_ref_id": ref_id,
			"reference_no": voucher_ref,
			"voucher_code": voucher_code,
			"voucher_pin": voucher_pin,
			"valid_till": valid_till,
			"brand": brand,
			"face_value": amt,
			"discount": 0.0,
			"amount": amt,
			"amount_paid": amt,
			"narration": f"GyFTR {brand} (Face ₹{amt:g}){detail_tag}",
		})
	if vouchers:
		disc_m = _DISCOUNT_RE.search(text)
		paid_m = _PAID_RE.search(text)
		total_face = round(sum(v["face_value"] for v in vouchers), 2)
		total_disc = _to_float(disc_m.group(1)) if disc_m else 0.0
		total_paid = _to_float(paid_m.group(1)) if paid_m else 0.0
		if total_paid > 0 and total_paid < total_face:
			if total_disc <= 0 or abs((total_face - total_disc) - total_paid) > 0.01:
				total_disc = round(total_face - total_paid, 2)
		elif total_disc > 0 and total_disc < total_face:
			total_paid = round(total_face - total_disc, 2)
		else:
			total_disc = 0.0
			total_paid = total_face
		if total_disc > 0 and total_face > 0:
			disc_left = total_disc
			paid_left = total_paid
			for i, v in enumerate(vouchers):
				if i == len(vouchers) - 1:
					v_disc = round(disc_left, 2)
					v_paid = round(paid_left, 2)
				else:
					ratio = v["face_value"] / total_face
					v_disc = round(total_disc * ratio, 2)
					v_paid = round(v["face_value"] - v_disc, 2)
					disc_left -= v_disc
					paid_left -= v_paid
				v["discount"] = v_disc
				v["amount"] = v_paid
				v["amount_paid"] = v_paid
				if v_disc > 0:
					suffix = f" [Code: {v['voucher_code']}" if v.get("voucher_code") else ""
					if suffix:
						if v.get("voucher_pin"):
							suffix += f" | PIN: {v['voucher_pin']}"
						if v.get("valid_till"):
							suffix += f" | Valid Till: {v['valid_till']}"
						suffix += "]"
					elif v.get("voucher_pin") or v.get("valid_till"):
						parts = []
						if v.get("voucher_pin"):
							parts.append(f"PIN: {v['voucher_pin']}")
						if v.get("valid_till"):
							parts.append(f"Valid Till: {v['valid_till']}")
						suffix = f" [{' | '.join(parts)}]"
					v["narration"] = f"GyFTR {v['brand']} (Face ₹{v['face_value']:.2f}".rstrip("0").rstrip(".") + f", Disc ₹{v_disc:.2f}".rstrip("0").rstrip(".") + f"){suffix}"
		return vouchers

	# 2. Fallback: single-voucher order confirmation summary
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
			return []
		face_value = max(all_amts)
		amount_paid = min(all_amts) if len(all_amts) > 1 and min(all_amts) <= face_value else face_value

	if face_value <= 0:
		if amount_paid > 0 and discount > 0:
			face_value = round(amount_paid + discount, 2)
		else:
			candidate_max = max(all_amts) if all_amts else 0.0
			face_value = round(max(amount_paid + discount, candidate_max), 2)
	if discount >= face_value:
		# Avoid promotional blurbs (e.g. "Save/Discount up to Rs. 5,000") clamping amount_paid to 0
		discount = 0.0
	if paid_m and face_m and discount > 0 and abs((face_value - discount) - amount_paid) > 0.01:
		discount = round(max(0.0, face_value - amount_paid), 2)
	if amount_paid <= 0:
		amount_paid = round(max(0.0, face_value - discount), 2)
	if discount <= 0 and face_value > amount_paid:
		discount = round(face_value - amount_paid, 2)

	brand = (brand_m.group(1).strip() if brand_m else "GyFTR Voucher")[:60]
	fv_s = f"{face_value:.2f}".rstrip("0").rstrip(".")
	narr = f"GyFTR {brand} Voucher (Face ₹{fv_s}"
	if discount > 0:
		dc_s = f"{discount:.2f}".rstrip("0").rstrip(".")
		narr += f", Disc ₹{dc_s}"
	narr += ")"

	return [{
		"tx_date": str(tx_date or "").strip(),
		"tx_type": "Expense",
		"order_id": outer_order_id,
		"voucher_ref_id": "",
		"reference_no": outer_order_id,
		"brand": brand,
		"face_value": face_value,
		"discount": discount,
		"amount": amount_paid,
		"amount_paid": amount_paid,
		"narration": narr,
	}]


def parse_gyftr_email(subject="", body="", tx_date=""):
	"""Backward-compatible helper returning the first parsed voucher dict (or None)."""
	vouchers = parse_gyftr_email_vouchers(subject=subject, body=body, tx_date=tx_date)
	return vouchers[0] if vouchers else None
