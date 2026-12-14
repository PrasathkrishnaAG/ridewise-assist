"""Unit, RBAC security, policy math, and FastAPI integration tests for RideWise Assist."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app import app
from src.calculator import (
    compute_rental_quote,
    evaluate_cancellation_refund,
    evaluate_penalties,
    utc_to_ist_str,
)
from src.db import AuthContext, RideWiseDB
from src.policies import PolicyRetriever


class RideWiseTests(unittest.TestCase):
    def test_policy_retriever_covers_scanned_annexures_and_figures(self) -> None:
        retriever = PolicyRetriever()
        self.assertGreaterEqual(len(retriever.chunks), 25)

        gold_hits = retriever.search("GOLD tier grace period 30 minutes", top_k=2)
        self.assertTrue(any("RW-POL-04" in h["doc_id"] and "30 minutes" in h["content"] for h in gold_hits))

        v2_hits = retriever.search("Annexure 1 48 hours 75% 25% v2", top_k=2)
        self.assertTrue(any("RW-POL-03" in h["doc_id"] and "75%" in h["content"] for h in v2_hits))

        ev_hits = retriever.search("Exactly 10% battery not below 10%", top_k=2)
        self.assertTrue(any("RW-POL-05" in h["doc_id"] and "10%" in h["content"] for h in ev_hits))

    def test_rental_quote_worked_examples(self) -> None:
        q4 = compute_rental_quote(80, 700, 4, "EV_SCOOTER")
        self.assertEqual(q4["base_rental_excl_gst"], 320.0)
        self.assertEqual(q4["security_deposit_no_gst"], 0.0)

        q10 = compute_rental_quote(80, 700, 10, "EV_SCOOTER")
        self.assertEqual(q10["base_rental_excl_gst"], 700.0)
        self.assertTrue(q10["daily_cap_applied_on_remainder"])
        self.assertEqual(q10["security_deposit_no_gst"], 0.0)

        q24 = compute_rental_quote(80, 700, 24, "EV_SCOOTER")
        self.assertEqual(q24["base_rental_excl_gst"], 700.0)
        self.assertEqual(q24["security_deposit_no_gst"], 500.0)

        q27 = compute_rental_quote(80, 700, 27, "BIKE")
        self.assertEqual(q27["base_rental_excl_gst"], 940.0)
        self.assertEqual(q27["gst_18pct"], 169.2)
        self.assertEqual(q27["security_deposit_no_gst"], 1000.0)

    def test_utc_to_ist_and_v1_v2_cutoff_boundary(self) -> None:
        self.assertEqual(utc_to_ist_str("2026-06-30 18:29:59"), "2026-06-30 23:59:59 IST")
        self.assertEqual(utc_to_ist_str("2026-06-30 18:30:00"), "2026-07-01 00:00:00 IST")

        b_v1 = {
            "booking_id": "B-TEST-1",
            "booked_at": "2026-06-30 18:29:59",
            "scheduled_start": "2026-07-05 10:00:00",
            "cancelled_at": "2026-07-05 00:00:00",
            "booking_status": "CNL_U",
        }
        payments = [{"payment_type": "BOOKING", "payment_status": "SUCCESS", "amount": 500.0, "gst_amount": 90.0}]
        res_v1 = evaluate_cancellation_refund(b_v1, payments)
        self.assertIn("RW-POL-02", res_v1["applicable_policy"])
        self.assertEqual(res_v1["refund_percentage"], 50)
        self.assertEqual(res_v1["expected_refund_excl_gst"], 250.0)
        self.assertEqual(res_v1["expected_refund_gst"], 45.0)

        b_v2 = dict(b_v1, booked_at="2026-06-30 18:30:00")
        res_v2 = evaluate_cancellation_refund(b_v2, payments)
        self.assertIn("RW-POL-03", res_v2["applicable_policy"])
        self.assertEqual(res_v2["refund_percentage"], 25)
        self.assertEqual(res_v2["expected_refund_excl_gst"], 125.0)
        self.assertEqual(res_v2["expected_refund_gst"], 22.5)

    def test_gold_grace_period_and_ev_battery_boundary(self) -> None:
        vehicle = {"model": "Ather 450X", "vehicle_type": "EV_SCOOTER", "hourly_rate": 80.0}
        gold_cust = {"customer_tier": "GOLD"}

        b_grace = {
            "booking_id": "B-G1",
            "scheduled_end": "2026-08-15 08:00:00",
            "actual_return_at": "2026-08-15 08:30:00",
            "return_battery_pct": 10,
        }
        res_grace = evaluate_penalties(b_grace, gold_cust, vehicle, [], [])
        self.assertTrue(res_grace["grace_period_applied"])
        self.assertEqual(res_grace["late_fee_excl_gst"], 0.0)
        self.assertEqual(res_grace["ev_low_battery_fee_excl_gst"], 0.0)

        b_over = {
            "booking_id": "B-G2",
            "scheduled_end": "2026-08-15 08:00:00",
            "actual_return_at": "2026-08-15 08:31:00",
            "return_battery_pct": 9,
        }
        res_over = evaluate_penalties(b_over, gold_cust, vehicle, [], [])
        self.assertFalse(res_over["grace_period_applied"])
        self.assertEqual(res_over["late_fee_excl_gst"], 120.0)
        self.assertEqual(res_over["ev_low_battery_fee_excl_gst"], 150.0)
        self.assertEqual(res_over["expected_penalties_excl_gst"], 270.0)
        self.assertEqual(res_over["expected_penalties_gst_18pct"], 48.6)

    def test_real_db_bookings_and_rbac_isolation(self) -> None:
        db = RideWiseDB()
        cust1 = AuthContext(role="customer", customer_id="CUST0001")

        b1 = db.get_booking_details(cust1, "B-0001")
        self.assertNotIn("error", b1)
        self.assertTrue(b1["penalty_assessment"]["grace_period_applied"])
        self.assertEqual(b1["penalty_assessment"]["discrepancy_excl_gst"], 0.0)

        self.assertEqual(db.get_booking_details(cust1, "B-0005")["error"], "ACCESS_DENIED")
        self.assertEqual(db.get_customer_profile(cust1, "CUST0002")["error"], "ACCESS_DENIED")
        self.assertEqual(db.run_readonly_sql(cust1, "SELECT COUNT(*) FROM customers")["error"], "ACCESS_DENIED")
        self.assertEqual(db.find_operational_anomalies(cust1, "hub_summary")["error"], "ACCESS_DENIED")

        cust_vehicles = db.search_vehicles(cust1, status="MAINTENANCE")
        self.assertTrue(all(v["status"] == "ACTIVE" for v in cust_vehicles["vehicles"]))

        agent = AuthContext(role="support_agent")
        self.assertEqual(db.run_readonly_sql(agent, "DROP TABLE customers")["error"], "INVALID_SQL")
        self.assertEqual(db.run_readonly_sql(agent, "SELECT 1; SELECT 2")["error"], "INVALID_SQL")
        ok_sql = db.run_readonly_sql(agent, "SELECT COUNT(*) AS cnt FROM customers")
        self.assertEqual(ok_sql["rows"][0]["cnt"], 200)

    def test_fastapi_auth_and_session_boundaries(self) -> None:
        client = TestClient(app)

        self.assertEqual(client.get("/api/health").status_code, 200)
        self.assertEqual(client.post("/api/chat", json={"message": "hi"}).status_code, 401)

        bad_login = client.post("/api/login", json={"role": "customer", "customer_id": "CUST9999"})
        self.assertEqual(bad_login.status_code, 404)

        ok_login = client.post("/api/login", json={"role": "customer", "customer_id": "CUST0001"})
        self.assertEqual(ok_login.status_code, 200)
        self.assertEqual(ok_login.json()["customer_tier"], "GOLD")

        conv = client.post("/api/conversation/new")
        self.assertEqual(conv.status_code, 200)
        conv_id = conv.json()["conversation_id"]

        bad_agent = client.post("/api/login", json={"role": "support_agent", "passcode": "wrong"})
        self.assertEqual(bad_agent.status_code, 401)

        ok_agent = client.post("/api/login", json={"role": "support_agent", "passcode": "ridewise-ops"})
        self.assertEqual(ok_agent.status_code, 200)
        cross_conv = client.post("/api/chat", json={"message": "hi", "conversation_id": conv_id})
        self.assertEqual(cross_conv.status_code, 403)


if __name__ == "__main__":
    unittest.main()
