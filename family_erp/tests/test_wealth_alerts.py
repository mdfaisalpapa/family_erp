# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Unit tests for instant email alert parser, XIRR solver, and FIFO STCG/LTCG calculations."""

import datetime
import unittest

from family_erp.api.wealth_alerts import compute_fifo_gains, compute_xirr
from family_erp.tasks.parsers.tx_alerts import parse_tx_alert_email


class TestWealthAndAlerts(unittest.TestCase):
	def test_parse_upi_debit_alert(self):
		out = parse_tx_alert_email(
			subject="HDFC Bank: UPI txn alert",
			body="Rs. 450.00 debited from a/c ending 1234 to SWIGGY on 19-12-2026. UPI Ref No: 435412345678. Avl Bal: Rs. 55,000.00.",
		)
		self.assertIsNotNone(out)
		self.assertEqual(out["tx_type"], "Expense")
		self.assertEqual(out["amount"], 450.0)
		self.assertEqual(out["reference_no"], "435412345678")
		self.assertEqual(out["account_suffix"], "1234")
		self.assertEqual(out["tx_date"], "2026-12-19")

	def test_parse_upi_reference_number_wording(self):
		out = parse_tx_alert_email(
			subject="HDFC Bank Alert: Rs. 450.00 debited",
			body="Rs. 450.00 has been debited from account **1234 to VPA zomato@icici on 19-12-26. Your UPI transaction reference number is 635312345678. Avl Bal: Rs. 50000.00",
		)
		self.assertIsNotNone(out)
		self.assertEqual(out["amount"], 450.0)
		self.assertEqual(out["reference_no"], "635312345678")
		self.assertEqual(out["account_suffix"], "1234")
		self.assertEqual(out["tx_date"], "2026-12-19")

	def test_parse_credit_alert_ignores_otp_and_statements(self):
		self.assertIsNone(parse_tx_alert_email(subject="Your OTP for login is 123456", body="Rs 1000"))
		self.assertIsNone(parse_tx_alert_email(subject="Your HDFC Credit Card e-Statement is ready", body="Total due Rs 5000"))
		cr = parse_tx_alert_email(
			subject="ICICI Credit Alert",
			body="INR 24,500.00 credited to account XX9876 on 05/12/2026. Ref# IMPS987654321.",
		)
		self.assertEqual(cr["tx_type"], "Income")
		self.assertEqual(cr["amount"], 24500.0)
		self.assertEqual(cr["reference_no"], "IMPS987654321")

	def test_compute_xirr(self):
		cfs = [
			(datetime.date(2025, 1, 1), -100000.0),
			(datetime.date(2026, 1, 1), 112000.0),
		]
		self.assertAlmostEqual(compute_xirr(cfs), 12.0, places=1)
		# Same-date cashflows should return None rather than a bogus 12.0%
		self.assertIsNone(compute_xirr([
			(datetime.date(2025, 1, 1), -100000.0),
			(datetime.date(2025, 1, 1), 112000.0),
		]))
		# Negative return scenario (tests bisection fallback if Newton steps out of bounds)
		self.assertAlmostEqual(compute_xirr([
			(datetime.date(2025, 1, 1), -100000.0),
			(datetime.date(2026, 1, 1), 60000.0),
		]), -40.0, places=1)

	def test_compute_fifo_gains_stcg_and_ltcg(self):
		lots = [
			{"symbol": "INFY", "lot_type": "Buy", "date": "2024-01-01", "units": 10, "price": 1000},
			{"symbol": "INFY", "lot_type": "Buy", "date": "2026-06-01", "units": 5, "price": 1400},
			{"symbol": "INFY", "lot_type": "Sell", "date": "2026-10-01", "units": 12, "price": 1600},
			{"symbol": "INFY", "lot_type": "Dividend", "date": "2026-08-01", "units": 0, "price": 0, "amount": 500},
		]
		res = compute_fifo_gains(lots)
		# First 10 units held > 365d -> LTCG = 10*(1600-1000) = 6000
		# Next 2 units held < 365d -> STCG = 2*(1600-1400) = 400
		self.assertEqual(res["ltcg"], 6000.0)
		self.assertEqual(res["stcg"], 400.0)
		self.assertEqual(res["dividends"], 500.0)

		# Same-day Sell listed before Buy should still pair with Buy
		same_day = compute_fifo_gains([
			{"symbol": "TCS", "lot_type": "Sell", "date": "2026-06-01", "units": 5, "price": 4000},
			{"symbol": "TCS", "lot_type": "Buy", "date": "2026-06-01", "units": 5, "price": 3800},
		])
		self.assertEqual(same_day["stcg"], 1000.0)


if __name__ == "__main__":
	unittest.main()
